from __future__ import annotations

import logging
import os
import queue
import shutil
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .config import Config
from .utils import human_size, is_relative_to

log = logging.getLogger(__name__)


@dataclass
class CloudJob:
    id: str
    source: str
    filename: str
    size: int
    status: str = "queued"
    detail: str = "等待下载"
    error: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class Cloud115Manager:
    """Browse a NAS-mounted cloud directory and copy selected videos into WATCH_DIR.

    The NAS is responsible for cloud authentication, remote access and cache/download.
    This manager only initiates a local copy from the mounted source.
    """

    def __init__(self, config: Config) -> None:
        self.lock = threading.RLock()
        self.config = config
        self.jobs: dict[str, CloudJob] = {}
        self._queue: queue.Queue[tuple[str, Path, Path]] = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self.lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._loop,
                name="cloud115-downloader",
                daemon=True,
            )
            self._thread.start()

    def update_config(self, config: Config) -> None:
        with self.lock:
            self.config = config

    def list_dir(self, relative: str = "") -> dict[str, Any]:
        with self.lock:
            root = self.config.cloud_mount_root
        if not str(root) or str(root) in {"", "."}:
            raise ValueError("未配置网盘挂载目录，请先在设置里填写 CLOUD_MOUNT_ROOT")
        root = root.resolve()
        if not root.is_dir():
            raise ValueError(f"网盘挂载目录不存在：{root}")
        current = (root / relative).resolve() if relative else root
        if not is_relative_to(current, root):
            raise ValueError("路径越界")
        if not current.is_dir():
            raise ValueError("不是目录")
        parent: str | None = None
        if current != root:
            parent = str(current.parent.relative_to(root)).replace("\\", "/")
            if parent == ".":
                parent = ""
        entries: list[dict[str, Any]] = []
        try:
            children = sorted(current.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
        except OSError as exc:
            raise ValueError(f"无法读取网盘目录：{exc}") from exc
        for child in children:
            if child.name.startswith("."):
                continue
            try:
                if child.is_dir():
                    entries.append(
                        {
                            "name": child.name,
                            "path": str(child.relative_to(root)).replace("\\", "/"),
                            "type": "dir",
                        }
                    )
                elif child.suffix.lower() in self.config.video_extensions:
                    stat = child.stat()
                    entries.append(
                        {
                            "name": child.name,
                            "path": str(child.relative_to(root)).replace("\\", "/"),
                            "type": "file",
                            "size": stat.st_size,
                            "modified": stat.st_mtime,
                        }
                    )
            except OSError:
                continue
        return {
            "root": str(root),
            "path": str(current.relative_to(root)).replace("\\", "/") if current != root else "",
            "parent": parent,
            "entries": entries[:1000],
            "mock": False,
        }

    def enqueue(self, relative_paths: list[str], watch_dir: Path) -> list[dict[str, Any]]:
        with self.lock:
            root = self.config.cloud_mount_root
        if not str(root) or str(root) in {"", "."}:
            raise ValueError("未配置网盘挂载目录")
        root = root.resolve()
        watch_dir = watch_dir.resolve()
        jobs: list[CloudJob] = []
        for relative in relative_paths:
            source = (root / relative).resolve()
            if not is_relative_to(source, root) or not source.is_file():
                raise ValueError(f"文件不存在或路径越界：{relative}")
            if source.suffix.lower() not in self.config.video_extensions:
                continue
            stat = source.stat()
            job = CloudJob(
                id=uuid.uuid4().hex[:12],
                source=str(source),
                filename=source.name,
                size=stat.st_size,
                detail="等待下载到监听目录",
            )
            with self.lock:
                self.jobs[job.id] = job
            self._queue.put((job.id, source, watch_dir))
            jobs.append(job)
        return [job.as_dict() for job in jobs]

    def status(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.lock:
            jobs = sorted(self.jobs.values(), key=lambda item: item.created_at, reverse=True)
            return [job.as_dict() for job in jobs[:limit]]

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                job_id, source, watch_dir = self._queue.get(timeout=1)
            except queue.Empty:
                continue
            with self.lock:
                job = self.jobs.get(job_id)
                if job is None:
                    continue
                job.status = "downloading"
                job.started_at = time.time()
                job.detail = "NAS 正在下载并复制到监听目录"
            try:
                self._copy(source, watch_dir, job)
                with self.lock:
                    job.status = "success"
                    job.detail = "已放入监听目录，等待字幕流水线处理"
                    job.finished_at = time.time()
            except Exception as exc:
                log.exception("115 copy failed: %s", source)
                with self.lock:
                    job.status = "failed"
                    job.error = str(exc)
                    job.detail = "下载失败"
                    job.finished_at = time.time()

    def _copy(self, source: Path, watch_dir: Path, job: CloudJob) -> None:
        destination = (watch_dir / source.name).resolve()
        if not is_relative_to(destination, watch_dir):
            raise ValueError("目标路径越界")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if destination.stat().st_size == source.stat().st_size:
                with self.lock:
                    job.detail = "监听目录已有同名同大小文件，跳过复制"
                return
            destination = destination.with_name(
                f"{destination.stem}.{job.id}{destination.suffix}"
            )
        temp = destination.with_name(f".{destination.name}.{job.id}.part")
        try:
            with source.open("rb") as src, temp.open("wb") as dst:
                copied = 0
                while True:
                    chunk = src.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
                    copied += len(chunk)
                    if copied // (64 * 1024 * 1024) != (copied - len(chunk)) // (64 * 1024 * 1024):
                        with self.lock:
                            job.detail = f"已复制 {human_size(copied)} / {human_size(job.size)}"
            if temp.stat().st_size != source.stat().st_size:
                raise OSError("复制后大小不一致")
            os.replace(temp, destination)
            log.info("115 file copied to watch dir: %s", destination)
        finally:
            try:
                temp.unlink()
            except OSError:
                pass
