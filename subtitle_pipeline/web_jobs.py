from __future__ import annotations

import json
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .utils import atomic_write_text


@dataclass
class Job:
    id: str
    path: str
    filename: str
    size: int
    status: str = "queued"
    stage: str = "queued"
    detail: str = ""
    error: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class JobManager:
    def __init__(
        self,
        state_dir: Path,
        *,
        max_jobs: int = 200,
        success_retention_days: int = 7,
    ) -> None:
        self.path = state_dir / "web-jobs.json"
        self.max_jobs = max_jobs
        self.success_retention_seconds = max(1, success_retention_days) * 86400
        self.lock = threading.RLock()
        self.jobs: OrderedDict[str, Job] = OrderedDict()
        self._load()
        self._prune_success_history()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(payload, list):
            return
        for item in payload:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            try:
                job = Job(**item)
            except TypeError:
                continue
            if job.status == "processing":
                job.status = "failed"
                job.stage = "failed"
                job.error = "服务重启，任务被中断"
                job.finished_at = time.time()
            self.jobs[job.id] = job
        self._trim()

    def _save(self) -> None:
        atomic_write_text(
            self.path,
            json.dumps(
                [job.as_dict() for job in self.jobs.values()],
                ensure_ascii=False,
                indent=2,
            ),
        )
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    def create(self, path: Path, size: int) -> Job:
        with self.lock:
            self._prune_success_history()
            job = Job(
                id=uuid.uuid4().hex[:12],
                path=str(path),
                filename=path.name,
                size=size,
            )
            self.jobs[job.id] = job
            self._trim()
            self._save()
            return job

    def update(self, job_id: str, **changes: Any) -> Job | None:
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                return None
            for key, value in changes.items():
                if hasattr(job, key):
                    setattr(job, key, value)
            self._save()
            return job

    def start(self, job_id: str) -> Job | None:
        return self.update(
            job_id,
            status="processing",
            stage="starting",
            started_at=time.time(),
            error="",
        )

    def finish(self, job_id: str, *, status: str, error: str = "", detail: str = "") -> Job | None:
        return self.update(
            job_id,
            status=status,
            stage="done" if status == "success" else "failed",
            detail=detail,
            error=error,
            finished_at=time.time(),
        )

    def get(self, job_id: str | None) -> Job | None:
        if not job_id:
            return None
        with self.lock:
            return self.jobs.get(job_id)

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.lock:
            self._prune_success_history()
            jobs = sorted(self.jobs.values(), key=lambda job: job.created_at, reverse=True)
            return [job.as_dict() for job in jobs[:limit]]

    def current(self) -> Job | None:
        with self.lock:
            for job in self.jobs.values():
                if job.status == "processing":
                    return job
            return None

    def counts(self) -> dict[str, int]:
        with self.lock:
            self._prune_success_history()
            result = {"queued": 0, "processing": 0, "success": 0, "failed": 0, "skipped": 0}
            for job in self.jobs.values():
                result[job.status] = result.get(job.status, 0) + 1
            return result

    def _trim(self) -> None:
        while len(self.jobs) > self.max_jobs:
            oldest_id = next(iter(self.jobs))
            if self.jobs[oldest_id].status == "processing":
                break
            self.jobs.pop(oldest_id, None)

    def _prune_success_history(self) -> None:
        cutoff = time.time() - self.success_retention_seconds
        expired = [
            job_id
            for job_id, job in self.jobs.items()
            if job.status == "success"
            and (job.finished_at or job.created_at) < cutoff
        ]
        if not expired:
            return
        for job_id in expired:
            self.jobs.pop(job_id, None)
        self._save()
