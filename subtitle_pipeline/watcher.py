from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .pipeline import PipelineError, SubtitlePipeline
from .utils import atomic_write_text, is_relative_to

log = logging.getLogger(__name__)


@dataclass
class Observation:
    size: int
    mtime_ns: int
    first_seen: float


class FileScanner:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.started_at = time.time()
        self.observations: dict[str, Observation] = {}
        self.ignored_roots = [
            root
            for root in (config.output_dir, config.state_dir, config.trash_dir)
            if root.resolve() != config.watch_dir.resolve()
            and is_relative_to(root, config.watch_dir)
        ]

    def collect(
        self,
        *,
        force: bool = False,
        mtime_only: bool = False,
        now: float | None = None,
    ) -> list[Path]:
        now = time.time() if now is None else now
        stable_seconds = self.config.stable_seconds
        stable: list[Path] = []
        seen: set[str] = set()

        for path in self.config.watch_dir.rglob("*"):
            try:
                if not path.is_file():
                    continue
            except OSError:
                continue
            if self._is_ignored(path):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size < int(self.config.min_file_mb * 1024 * 1024):
                continue
            if not self.config.process_existing and stat.st_mtime < self.started_at:
                continue

            resolved = str(path.resolve())
            seen.add(resolved)
            if force:
                stable.append(path)
                continue

            if mtime_only:
                if now - stat.st_mtime >= stable_seconds:
                    stable.append(path)
                continue

            observation = self.observations.get(resolved)
            if (
                observation is None
                or observation.size != stat.st_size
                or observation.mtime_ns != stat.st_mtime_ns
            ):
                self.observations[resolved] = Observation(
                    size=stat.st_size,
                    mtime_ns=stat.st_mtime_ns,
                    first_seen=now,
                )
                log.info("New/updated file detected, waiting for download to settle: %s", path)
                continue

            if (
                now - observation.first_seen >= stable_seconds
                and now - stat.st_mtime >= stable_seconds
            ):
                stable.append(path)

        for key in set(self.observations) - seen:
            self.observations.pop(key, None)
        return sorted(stable, key=lambda item: item.stat().st_mtime)

    def _is_ignored(self, path: Path) -> bool:
        name = path.name
        if name.startswith("."):
            return True
        lower_name = name.lower()
        if lower_name.endswith(self.config.temp_suffixes):
            return True
        if path.suffix.lower() not in self.config.video_extensions:
            return True
        for root in self.ignored_roots:
            if is_relative_to(path, root):
                return True
        return False


def _write_heartbeat(config: Config) -> None:
    try:
        atomic_write_text(config.state_dir / "heartbeat", str(int(time.time())))
    except OSError as exc:
        log.debug("Could not write heartbeat: %s", exc)


def run_watch(config: Config) -> None:
    pipeline = SubtitlePipeline(config)
    scanner = FileScanner(config)
    log.info("Watching %s every %ss", config.watch_dir, config.scan_interval)
    try:
        while True:
            _write_heartbeat(config)
            try:
                candidates = scanner.collect()
            except Exception:
                log.exception("Could not scan watch directory")
                candidates = []
            for path in candidates:
                try:
                    pipeline.process_file(path)
                except PipelineError as exc:
                    log.error("Pipeline failed for %s: %s", path, exc)
                except Exception:
                    log.exception("Unexpected pipeline failure for %s", path)
            time.sleep(config.scan_interval)
    except KeyboardInterrupt:
        log.info("Stopping watcher")
    finally:
        pipeline.close()


def run_once(config: Config, *, force: bool = False) -> int:
    pipeline = SubtitlePipeline(config)
    scanner = FileScanner(config)
    failures = 0
    try:
        candidates = scanner.collect(force=force, mtime_only=not force)
        log.info("Found %d candidate file(s)", len(candidates))
        for path in candidates:
            try:
                pipeline.process_file(path, force=force)
            except PipelineError as exc:
                failures += 1
                log.error("Pipeline failed for %s: %s", path, exc)
            except Exception:
                failures += 1
                log.exception("Unexpected pipeline failure for %s", path)
    finally:
        pipeline.close()
    return failures
