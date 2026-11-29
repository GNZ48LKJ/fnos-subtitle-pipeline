from __future__ import annotations

import logging
import queue
import threading
import time
from pathlib import Path
from typing import Any

from .config import Config
from .pipeline import SubtitlePipeline
from .utils import atomic_write_text, human_size, is_relative_to
from .watcher import FileScanner
from .web_jobs import JobManager

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, config: Config, jobs: JobManager) -> None:
        self.lock = threading.RLock()
        self.config = config
        self.jobs = jobs
        self._pipeline: SubtitlePipeline | None = None
        self._scanner: FileScanner | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._manual_queue: queue.Queue[tuple[str, Path, bool]] = queue.Queue()
        self._paused = False
        self._current_job_id: str | None = None
        self._last_scan = 0.0
        self._scan_requested = True
        self._scan_pending = 0
        self._pending_config: Config | None = None
        self._config_error = ""

    def start(self) -> None:
        with self.lock:
            if self._thread and self._thread.is_alive():
                return
            try:
                self._rebuild(self.config)
            except Exception as exc:
                self._config_error = str(exc)
                log.exception("Could not initialize worker configuration")
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._loop, name="subtitle-worker", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        thread = self._thread
        if thread:
            thread.join(timeout=15)
        with self.lock:
            if self._pipeline:
                self._pipeline.close()
                self._pipeline = None

    def reload(self, config: Config) -> None:
        with self.lock:
            if (
                self._thread
                and self._thread.is_alive()
                and self._current_job_id is None
            ):
                try:
                    self._rebuild(config)
                    self._wake_event.set()
                    return
                except Exception as exc:
                    self._config_error = str(exc)
                    log.exception("Could not apply new worker configuration")
                    self._wake_event.set()
                    return
            self._pending_config = config
        self._wake_event.set()

    def pause(self) -> None:
        with self.lock:
            self._paused = True
        self._wake_event.set()

    def resume(self) -> None:
        with self.lock:
            self._paused = False
        self._wake_event.set()

    def request_scan(self) -> None:
        with self.lock:
            self._scan_requested = True
        self._wake_event.set()

    def enqueue(self, path: Path) -> dict[str, Any]:
        resolved = path.resolve()
        with self.lock:
            config = self.config
        if not is_relative_to(resolved, config.watch_dir):
            raise ValueError("文件不在监听目录内")
        if not resolved.is_file():
            raise ValueError("文件不存在")
        if resolved.suffix.lower() not in config.video_extensions:
            raise ValueError("不是受支持的视频扩展名")
        job = self.jobs.create(resolved, resolved.stat().st_size)
        self._manual_queue.put((job.id, resolved, True))
        self._wake_event.set()
        return job.as_dict()

    def file_record(self, path: Path) -> dict[str, Any] | None:
        with self.lock:
            pipeline = self._pipeline
        if pipeline is None:
            return None
        return pipeline.state.get(path)

    def status(self) -> dict[str, Any]:
        with self.lock:
            current = self.jobs.get(self._current_job_id)
            thread_alive = bool(self._thread and self._thread.is_alive())
            counts = self.jobs.counts()
            pending = self._scan_pending
            counts["queued"] = counts.get("queued", 0) + pending
            return {
                "running": thread_alive,
                "paused": self._paused,
                "current_job": current.as_dict() if current else None,
                "last_scan": self._last_scan,
                "scan_interval": self.config.scan_interval,
                "watch_dir": str(self.config.watch_dir),
                "output_dir": str(self.config.output_dir),
                "delete_source": self.config.delete_source,
                "queue_size": self._manual_queue.qsize() + pending,
                "scan_pending": pending,
                "counts": counts,
                "config_error": self._config_error,
                "server_time": time.time(),
            }

    def _rebuild(self, config: Config) -> None:
        new_pipeline = SubtitlePipeline(config, event_callback=self._on_event)
        new_scanner = FileScanner(config)
        old_pipeline = self._pipeline
        self.config = config
        self._pipeline = new_pipeline
        self._scanner = new_scanner
        self._config_error = ""
        if old_pipeline:
            old_pipeline.close()
        self._last_scan = 0.0
        self._scan_requested = True
        self._scan_pending = 0
        log.info("Worker loaded configuration for %s", config.watch_dir)

    def _loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                pending_config: Config | None
                with self.lock:
                    pending_config = self._pending_config
                    can_reload = self._current_job_id is None
                if pending_config and can_reload:
                    with self.lock:
                        if self._pending_config is pending_config:
                            self._pending_config = None
                    try:
                        self._rebuild(pending_config)
                    except Exception as exc:
                        self._config_error = str(exc)
                        log.exception("Could not apply new worker configuration")

                with self.lock:
                    paused = self._paused
                if paused:
                    self._wake_event.wait(2.0)
                    self._wake_event.clear()
                    continue

                try:
                    job_id, path, force = self._manual_queue.get_nowait()
                except queue.Empty:
                    job_id, path, force = "", None, False
                if path is not None:
                    self._process(path, job_id or None, force=force)
                    continue

                with self.lock:
                    scan_requested = self._scan_requested
                    last_scan = self._last_scan
                    scanner = self._scanner
                now = time.time()
                if scanner and (scan_requested or now - last_scan >= self.config.scan_interval):
                    with self.lock:
                        self._scan_requested = False
                        self._last_scan = now
                    self._write_heartbeat()
                    try:
                        candidates = scanner.collect()
                    except Exception:
                        log.exception("Web worker scan failed")
                        candidates = []
                    work_candidates = []
                    for candidate in candidates:
                        with self.lock:
                            paused = self._paused
                            pipeline = self._pipeline
                        if self._stop_event.is_set() or paused:
                            break
                        try:
                            if pipeline and pipeline.needs_work(candidate):
                                work_candidates.append(candidate)
                        except Exception:
                            log.exception("Could not evaluate %s", candidate)
                    with self.lock:
                        self._scan_pending = len(work_candidates)
                    if work_candidates:
                        log.info("Scan queued %d file(s) for processing", len(work_candidates))
                    try:
                        for index, candidate in enumerate(work_candidates):
                            with self.lock:
                                paused = self._paused
                                self._scan_pending = len(work_candidates) - index - 1
                            if self._stop_event.is_set() or paused:
                                break
                            next_path = (
                                work_candidates[index + 1]
                                if index + 1 < len(work_candidates)
                                else None
                            )
                            self._process(
                                candidate,
                                None,
                                force=False,
                                prefetch_path=next_path,
                            )
                    finally:
                        with self.lock:
                            self._scan_pending = 0
                    continue

                self._wake_event.wait(1.0)
                self._wake_event.clear()
        finally:
            log.info("Web worker stopped")

    def _process(
        self,
        path: Path,
        job_id: str | None,
        *,
        force: bool = False,
        prefetch_path: Path | None = None,
    ) -> None:
        with self.lock:
            if self._current_job_id is not None:
                log.warning("Worker already processing %s", path)
                return
            pipeline = self._pipeline
            if pipeline is None:
                log.error("No pipeline available")
                return
            if job_id is None:
                try:
                    stat = path.stat()
                except OSError as exc:
                    log.error("Cannot stat %s: %s", path, exc)
                    return
                job = self.jobs.create(path, stat.st_size)
                job_id = job.id
            self._current_job_id = job_id
            self.jobs.start(job_id)

        try:
            processed = pipeline.process_file(
                path,
                force=force,
                prefetch_path=prefetch_path,
            )
            self.jobs.finish(
                job_id,
                status="success",
                detail="完成" if processed else "已是最新状态，无需重复处理",
            )
        except Exception as exc:
            log.exception("Web worker job failed: %s", path)
            self.jobs.finish(job_id, status="failed", error=str(exc))
        finally:
            with self.lock:
                self._current_job_id = None
            self._wake_event.set()

    def _on_event(self, stage: str, detail: dict[str, Any]) -> None:
        with self.lock:
            job_id = self._current_job_id
        if not job_id:
            return

        stage_label = stage
        text = ""
        if stage == "processing":
            stage_label = "starting"
            text = f"开始处理 {detail.get('filename', '')}"
        elif stage == "audio_extracted":
            stage_label = "extracting"
            text = (
                f"音频 {human_size(detail.get('size', 0))} / "
                f"{detail.get('duration', 0):.0f}s"
            )
        elif stage == "asr_chunk":
            stage_label = "asr"
            text = f"ASR {detail.get('chunk', 0)}/{detail.get('chunks', 0)}"
        elif stage == "asr_done":
            stage_label = "asr"
            text = f"识别 {detail.get('cues', 0)} 条"
        elif stage == "asr_cached":
            stage_label = "asr"
            text = f"复用 ASR 缓存 {detail.get('cues', 0)} 条"
        elif stage == "resegmenting":
            stage_label = "resegmenting"
            text = f"断句重排 {detail.get('cues', 0)} 条"
        elif stage == "translating":
            stage_label = "translating"
            text = f"翻译 {detail.get('cues', 0)} 条"
        elif stage == "writing":
            stage_label = "writing"
            text = f"写入 {detail.get('outputs', 0)} 个 SRT"
        elif stage == "deleting":
            stage_label = "deleting"
            text = "删除源视频"
        elif stage == "done":
            stage_label = "done"
            text = "完成"
        elif stage == "failed":
            stage_label = "failed"
            text = str(detail.get("error", "失败"))
        self.jobs.update(job_id, stage=stage_label, detail=text)

    def _write_heartbeat(self) -> None:
        try:
            atomic_write_text(self.config.state_dir / "heartbeat", str(int(time.time())))
        except OSError:
            pass
