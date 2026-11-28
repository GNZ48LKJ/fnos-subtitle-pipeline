from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any

from .config import Config
from .srt import Cue
from .utils import atomic_write_text

log = logging.getLogger(__name__)


class AsrCache:
    """Persist merged ASR cues so translation retries do not re-bill ASR."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.root = config.state_dir / "asr-cache"
        self.root.mkdir(parents=True, exist_ok=True)
        self._cleanup()

    def _key(self, source: Path) -> str:
        stat = source.stat()
        raw = (
            f"{source.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|"
            f"{self.config.asr_provider}|{self.config.asr_model}|"
            f"{self.config.asr_language}|{self.config.asr_chunk_seconds}|"
            f"{self.config.asr_prompt}"
        )
        return hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()[:20]

    def load(self, source: Path) -> list[Cue] | None:
        if not self.config.asr_cache_enabled:
            return None
        try:
            key = self._key(source)
        except OSError:
            return None
        path = self.root / f"{key}.json"
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if (
                payload.get("source") != str(source.resolve())
                or payload.get("provider") != self.config.asr_provider
                or payload.get("model") != self.config.asr_model
                or payload.get("language") != self.config.asr_language
                or int(payload.get("chunk_seconds", 0)) != self.config.asr_chunk_seconds
            ):
                return None
            cues = [
                Cue(
                    start=float(item["start"]),
                    end=float(item["end"]),
                    text=str(item["text"]),
                )
                for item in payload.get("cues", [])
                if item.get("text")
            ]
            if cues:
                log.info("Using cached ASR result for %s (%d cues)", source.name, len(cues))
                return cues
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            log.warning("Could not read ASR cache %s: %s", path, exc)
        return None

    def save(self, source: Path, cues: list[Cue]) -> None:
        if not self.config.asr_cache_enabled or not cues:
            return
        try:
            key = self._key(source)
            payload: dict[str, Any] = {
                "version": 1,
                "source": str(source.resolve()),
                "provider": self.config.asr_provider,
                "model": self.config.asr_model,
                "language": self.config.asr_language,
                "chunk_seconds": self.config.asr_chunk_seconds,
                "created_at": time.time(),
                "cues": [
                    {"start": cue.start, "end": cue.end, "text": cue.text}
                    for cue in cues
                ],
            }
            atomic_write_text(
                self.root / f"{key}.json",
                json.dumps(payload, ensure_ascii=False),
            )
            log.info("Saved ASR cache for %s (%d cues)", source.name, len(cues))
        except OSError as exc:
            log.warning("Could not save ASR cache for %s: %s", source.name, exc)

    def _cleanup(self) -> None:
        cutoff = time.time() - self.config.asr_cache_keep_days * 86400
        for path in self.root.glob("*.json"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                continue
