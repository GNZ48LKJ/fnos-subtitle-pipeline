from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .config import Config
from .utils import stable_key

log = logging.getLogger(__name__)


class AudioPrefetcher:
    """Extract audio for the next episode while the current episode is transcribed."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.root = config.state_dir / "prefetch"
        self.root.mkdir(parents=True, exist_ok=True)
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()
        self._cleanup_old()

    def take(self, source: Path) -> Path | None:
        key = self._key(source)
        if not key:
            return None
        with self._lock:
            thread = self._threads.get(key)
        if thread:
            thread.join(timeout=900)
        audio = self.root / key / "audio.mp3"
        if audio.exists() and audio.stat().st_size > 0:
            log.info("Using prefetched audio for %s", source.name)
            return audio
        return None

    def start(self, source: Path | None) -> None:
        if not self.config.prefetch_next or source is None:
            return
        key = self._key(source)
        if not key:
            return
        target = self.root / key / "audio.mp3"
        if target.exists() and target.stat().st_size > 0:
            return
        with self._lock:
            existing = self._threads.get(key)
            if existing and existing.is_alive():
                return
            thread = threading.Thread(
                target=self._extract,
                args=(source, key, target),
                name=f"prefetch-{key}",
                daemon=True,
            )
            self._threads[key] = thread
            thread.start()
        log.info("Prefetching next episode audio: %s", source.name)

    def close(self) -> None:
        with self._lock:
            threads = list(self._threads.values())
        for thread in threads:
            thread.join(timeout=10)

    def _key(self, source: Path) -> str:
        try:
            stat = source.stat()
        except OSError:
            return ""
        return stable_key(source, stat.st_size, stat.st_mtime_ns)

    def _extract(self, source: Path, key: str, target: Path) -> None:
        work_dir = self.root / key
        work_dir.mkdir(parents=True, exist_ok=True)
        temp = work_dir / "audio.tmp.mp3"
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-vn",
            "-sn",
            "-dn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "libmp3lame",
            "-b:a",
            f"{self.config.audio_bitrate_kbps}k",
            "-f",
            "mp3",
            str(temp),
        ]
        try:
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            if result.returncode != 0 or not temp.exists() or temp.stat().st_size == 0:
                detail = (result.stderr or result.stdout or "ffmpeg failed").strip()[-1000:]
                log.warning("Next episode prefetch failed for %s: %s", source.name, detail)
                return
            temp.replace(target)
            log.info("Prefetched next episode audio: %s", source.name)
        except OSError as exc:
            log.warning("Next episode prefetch error for %s: %s", source.name, exc)
        finally:
            try:
                temp.unlink()
            except OSError:
                pass
            with self._lock:
                self._threads.pop(key, None)

    def _cleanup_old(self) -> None:
        cutoff = time.time() - 24 * 3600
        for child in self.root.iterdir():
            if not child.is_dir():
                continue
            try:
                if child.stat().st_mtime < cutoff:
                    shutil.rmtree(child, ignore_errors=True)
            except OSError:
                continue
