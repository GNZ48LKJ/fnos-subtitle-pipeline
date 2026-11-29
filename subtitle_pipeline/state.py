from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from .utils import atomic_write_text

log = logging.getLogger(__name__)


class StateStore:
    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.path = state_dir / "processed.json"
        self.data: dict[str, Any] = {"version": 1, "files": {}}
        self._load()

    def _load(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            backup = self.path.with_suffix(f".corrupt.{int(time.time())}.json")
            log.warning("State file is unreadable, moving it to %s: %s", backup, exc)
            try:
                self.path.replace(backup)
            except OSError:
                pass
            return
        if isinstance(loaded, dict) and isinstance(loaded.get("files"), dict):
            self.data = loaded
        migrated = False
        for record in self.data.get("files", {}).values():
            if (
                isinstance(record, dict)
                and record.get("status") == "failed"
                and "failure_count" not in record
            ):
                record["failure_count"] = 1
                migrated = True
        if migrated:
            self._save()

    def _save(self) -> None:
        atomic_write_text(
            self.path,
            json.dumps(self.data, ensure_ascii=False, indent=2, sort_keys=True),
        )

    def get(self, file_path: Path) -> dict[str, Any] | None:
        record = self.data.get("files", {}).get(str(file_path.resolve()))
        return record if isinstance(record, dict) else None

    def is_success(
        self,
        file_path: Path,
        size: int,
        mtime_ns: int,
    ) -> bool:
        record = self.get(file_path)
        return bool(
            record
            and record.get("status") == "success"
            and record.get("size") == size
            and record.get("mtime_ns") == mtime_ns
        )

    def should_wait_after_failure(
        self,
        file_path: Path,
        retry_seconds: int,
    ) -> bool:
        record = self.get(file_path)
        if not record or record.get("status") != "failed":
            return False
        updated = record.get("updated_at", 0)
        try:
            return time.time() - float(updated) < retry_seconds
        except (TypeError, ValueError):
            return False

    def retries_exhausted(self, file_path: Path, max_retries: int) -> bool:
        record = self.get(file_path)
        if not record or record.get("status") != "failed":
            return False
        try:
            failure_count = int(record.get("failure_count", 1))
        except (TypeError, ValueError):
            failure_count = 1
        return failure_count > max(0, max_retries)

    def mark_processing(self, file_path: Path, size: int, mtime_ns: int) -> None:
        previous = self.get(file_path)
        failure_count = 0
        if (
            previous
            and previous.get("size") == size
            and previous.get("mtime_ns") == mtime_ns
        ):
            try:
                failure_count = int(previous.get("failure_count", 0))
            except (TypeError, ValueError):
                failure_count = 0
        self._set(
            file_path,
            {
                "size": size,
                "mtime_ns": mtime_ns,
                "status": "processing",
                "updated_at": time.time(),
                "error": "",
                "failure_count": failure_count,
            },
        )

    def mark_success(
        self,
        file_path: Path,
        size: int,
        mtime_ns: int,
        outputs: list[Path],
    ) -> None:
        self._set(
            file_path,
            {
                "size": size,
                "mtime_ns": mtime_ns,
                "status": "success",
                "outputs": [str(output) for output in outputs],
                "updated_at": time.time(),
                "error": "",
            },
        )

    def mark_failed(
        self,
        file_path: Path,
        size: int,
        mtime_ns: int,
        error: str,
    ) -> None:
        previous = self.get(file_path)
        failure_count = 1
        if (
            previous
            and previous.get("size") == size
            and previous.get("mtime_ns") == mtime_ns
        ):
            try:
                failure_count = int(previous.get("failure_count", 0)) + 1
            except (TypeError, ValueError):
                failure_count = 1
        self._set(
            file_path,
            {
                "size": size,
                "mtime_ns": mtime_ns,
                "status": "failed",
                "updated_at": time.time(),
                "error": error[:4000],
                "failure_count": failure_count,
            },
        )

    def _set(self, file_path: Path, value: dict[str, Any]) -> None:
        self.data.setdefault("files", {})[str(file_path.resolve())] = value
        self._save()
