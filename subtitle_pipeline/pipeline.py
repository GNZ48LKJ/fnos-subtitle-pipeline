from __future__ import annotations

import logging
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from .api import ApiError, OpenAICompatibleClient
from .asr import create_asr_client
from .asr_cache import AsrCache
from .config import Config
from .prefetch import AudioPrefetcher
from .resegment import Resegmenter
from .srt import Cue, build_srt, count_srt_cues
from .state import StateStore
from .translation import Translator, TranslationError
from .utils import atomic_write_text, human_size, is_relative_to, normalize_text, stable_key

log = logging.getLogger(__name__)


class PipelineError(RuntimeError):
    pass


class SubtitlePipeline:
    def __init__(
        self,
        config: Config,
        *,
        event_callback: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.config = config
        self.event_callback = event_callback
        for directory in (config.watch_dir, config.output_dir, config.state_dir):
            directory.mkdir(parents=True, exist_ok=True)
        self.work_root = config.state_dir / "work"
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.asr_client = create_asr_client(config)
        self.llm_client = OpenAICompatibleClient(
            base_url=config.llm_base_url,
            api_key=config.llm_api_key,
            timeout=config.api_timeout,
            retries=config.api_retries,
        )
        self.llm_fallback_client: OpenAICompatibleClient | None = None
        if config.llm_fallback_enabled and config.llm_fallback_model:
            self.llm_fallback_client = OpenAICompatibleClient(
                base_url=config.llm_fallback_base_url,
                api_key=config.llm_fallback_api_key,
                timeout=config.api_timeout,
                retries=config.api_retries,
            )
        self.translator = Translator(
            self.llm_client,
            model=config.llm_model,
            models=list(config.llm_models),
            target_language=config.target_language,
            source_language=config.source_language,
            temperature=config.llm_temperature,
            max_tokens=config.llm_max_tokens,
            json_mode=config.llm_json_mode,
            batch_chars=config.translation_batch_chars,
            batch_segments=config.translation_batch_segments,
            glossary=config.translation_glossary,
            max_skipped_segments=config.max_skipped_segments,
            fallback_client=self.llm_fallback_client,
            fallback_model=config.llm_fallback_model,
        )
        self.resegmenter: Resegmenter | None = None
        if config.llm_resegment or config.llm_correct_source:
            self.resegmenter = Resegmenter(
                self.llm_client,
                model=config.llm_model,
                models=list(config.llm_models),
                max_chars=config.resegment_max_chars,
                correct_source=config.llm_correct_source,
                batch_chars=config.translation_batch_chars,
                fallback_client=self.llm_fallback_client,
                fallback_model=config.llm_fallback_model,
            )
        self.state = StateStore(config.state_dir)
        self._cleanup_stale_workdirs()
        self.prefetcher = AudioPrefetcher(config) if config.prefetch_next else None
        self.asr_cache = AsrCache(config) if config.asr_cache_enabled else None

    def close(self) -> None:
        self.asr_client.close()
        self.llm_client.close()
        if self.llm_fallback_client:
            self.llm_fallback_client.close()
        if self.prefetcher:
            self.prefetcher.close()

    def _emit(self, stage: str, **detail: Any) -> None:
        if self.event_callback is None:
            return
        try:
            self.event_callback(stage, detail)
        except Exception:
            log.debug("Event callback failed at stage %s", stage, exc_info=True)

    def needs_work(self, file_path: Path) -> bool:
        path = file_path.resolve()
        if not is_relative_to(path, self.config.watch_dir) or not path.is_file():
            return False
        try:
            stat = path.stat()
        except OSError:
            return False
        if stat.st_size < int(self.config.min_file_mb * 1024 * 1024):
            return False
        outputs = self._output_paths(path)
        outputs_valid = self._outputs_are_valid(outputs)
        if outputs_valid:
            if not self.state.is_success(path, stat.st_size, stat.st_mtime_ns):
                log.info("Recovering success state from existing outputs: %s", path)
                self.state.mark_success(path, stat.st_size, stat.st_mtime_ns, outputs)
            return bool(self.config.delete_source and path.exists())
        if self.state.is_success(path, stat.st_size, stat.st_mtime_ns):
            log.info(
                "State is already successful; skipping automatic reprocess: %s",
                path,
            )
            return False
        if self.state.retries_exhausted(path, self.config.max_failure_retries):
            return False
        if self.state.should_wait_after_failure(path, self.config.failed_retry_seconds):
            return False
        return True

    def process_file(
        self,
        file_path: Path,
        *,
        force: bool = False,
        prefetch_path: Path | None = None,
    ) -> bool:
        path = file_path.resolve()
        if not is_relative_to(path, self.config.watch_dir):
            raise PipelineError(f"Refusing to process a file outside WATCH_DIR: {path}")
        if not path.exists():
            raise PipelineError(f"File no longer exists: {path}")
        if not path.is_file():
            raise PipelineError(f"Not a regular file: {path}")

        stat = path.stat()
        if stat.st_size < int(self.config.min_file_mb * 1024 * 1024):
            log.debug("Skipping small file: %s (%s)", path, human_size(stat.st_size))
            return False

        outputs = self._output_paths(path)
        if not force:
            if (
                self.state.is_success(path, stat.st_size, stat.st_mtime_ns)
                and self._outputs_are_valid(outputs)
            ):
                if self.config.delete_source:
                    self._delete_source(path)
                log.debug("Already processed: %s", path)
                return False
            if self._outputs_are_valid(outputs):
                log.info("Subtitle outputs already exist, skipping ASR/translation: %s", path)
                if self.config.delete_source:
                    self._delete_source(path)
                self.state.mark_success(path, stat.st_size, stat.st_mtime_ns, outputs)
                return False
            if self.state.is_success(path, stat.st_size, stat.st_mtime_ns):
                log.info(
                    "Successful state exists with missing/invalid outputs; "
                    "skip automatic reprocess (manual processing can force it): %s",
                    path,
                )
                return False
            if self.state.retries_exhausted(path, self.config.max_failure_retries):
                log.debug("Failure retry limit reached: %s", path)
                return False
            if self.state.should_wait_after_failure(path, self.config.failed_retry_seconds):
                log.debug("Recent failure, retry cooldown active: %s", path)
                return False

        work_key = stable_key(path, stat.st_size, stat.st_mtime_ns)
        work_dir = self.work_root / work_key
        if work_dir.exists():
            shutil.rmtree(work_dir, ignore_errors=True)
        work_dir.mkdir(parents=True, exist_ok=True)

        log.info("Processing: %s (%s)", path, human_size(stat.st_size))
        self.state.mark_processing(path, stat.st_size, stat.st_mtime_ns)
        self._emit("processing", filename=path.name, size=stat.st_size)
        try:
            cues = self.asr_cache.load(path) if self.asr_cache else None
            if cues:
                self._emit("asr_cached", cues=len(cues))
                if self.prefetcher:
                    self.prefetcher.start(prefetch_path)
            else:
                audio_path = self.prefetcher.take(path) if self.prefetcher else None
                if audio_path is None:
                    audio_path = self._extract_audio(path, work_dir)
                if self.prefetcher:
                    self.prefetcher.start(prefetch_path)
                duration = self._probe_duration(audio_path)
                self._emit(
                    "audio_extracted",
                    filename=path.name,
                    size=audio_path.stat().st_size,
                    duration=duration,
                )
                log.info(
                    "Audio extracted: %s, duration %s",
                    human_size(audio_path.stat().st_size),
                    self._format_duration(duration),
                )

                chunks = self._split_audio(audio_path, duration, work_dir)
                log.info("ASR chunks: %d", len(chunks))
                cues = []
                offset = 0.0
                for index, (chunk_path, chunk_duration) in enumerate(chunks, start=1):
                    log.info(
                        "ASR chunk %d/%d: %s, %.1fs",
                        index,
                        len(chunks),
                        chunk_path.name,
                        chunk_duration,
                    )
                    self._emit(
                        "asr_chunk",
                        chunk=index,
                        chunks=len(chunks),
                        duration=chunk_duration,
                    )
                    chunk_cues = self.asr_client.transcribe(
                        chunk_path,
                        model=self.config.asr_model,
                        language=self.config.asr_language,
                        prompt=self.config.asr_prompt,
                    )
                    cues.extend(self._shift_cues(chunk_cues, offset))
                    offset += chunk_duration

                cues = self._clean_cues(cues)
                if not cues:
                    raise PipelineError("ASR returned no usable subtitle cues")
                if self.asr_cache:
                    self.asr_cache.save(path, cues)
                log.info("ASR complete: %d cues", len(cues))
                self._emit("asr_done", cues=len(cues))

            if self.resegmenter is not None:
                self._emit("resegmenting", cues=len(cues))
                cues = self.resegmenter.resegment(cues)
                log.info("Resegmented/corrected: %d cues", len(cues))

            self._emit("translating", cues=len(cues))
            translations = self.translator.translate(cues)
            for cue, translated in zip(cues, translations):
                cue.translation = translated
            skipped = sum(1 for translated in translations if not translated.strip())
            if skipped:
                log.warning(
                    "Translated %d of %d cues; skipped %d rejected cue(s)",
                    len(cues) - skipped,
                    len(cues),
                    skipped,
                )
            translated_cues = [cue for cue in cues if cue.translation.strip()]
            if not translated_cues:
                raise PipelineError("No translated subtitle cues remained")

            self._emit("writing", outputs=len(outputs))
            self._write_outputs(translated_cues, path, outputs)
            log.info("Subtitles written: %s", ", ".join(str(output) for output in outputs))

            if self.config.delete_source:
                self._emit("deleting", filename=path.name)
                self._delete_source(path)

            self.state.mark_success(path, stat.st_size, stat.st_mtime_ns, outputs)
            self._emit("done", filename=path.name)
            log.info("Done: %s", path.name)
            return True
        except (ApiError, TranslationError, PipelineError, OSError, subprocess.SubprocessError) as exc:
            message = f"{type(exc).__name__}: {exc}"
            self.state.mark_failed(path, stat.st_size, stat.st_mtime_ns, message)
            self._emit("failed", error=message)
            log.error("Failed: %s: %s", path, message)
            raise PipelineError(message) from exc
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            self.state.mark_failed(path, stat.st_size, stat.st_mtime_ns, message)
            self._emit("failed", error=message)
            log.exception("Unexpected failure: %s", path)
            raise PipelineError(message) from exc
        finally:
            if not self.config.keep_workdir:
                shutil.rmtree(work_dir, ignore_errors=True)
            else:
                log.info("KEEP_WORKDIR enabled, keeping %s", work_dir)

    def _output_paths(self, source: Path) -> list[Path]:
        relative = source.relative_to(self.config.watch_dir)
        base = self.config.output_dir / relative.parent / relative.stem
        outputs: list[Path] = []
        if self.config.output_mode in {"both", "bilingual"}:
            outputs.append(base.with_name(f"{base.name}.bilingual.srt"))
        if self.config.output_mode in {"both", "target_only"}:
            outputs.append(base.with_name(f"{base.name}.{self.config.target_suffix}.srt"))
        return outputs

    def _outputs_are_valid(self, outputs: list[Path]) -> bool:
        for output in outputs:
            if not output.exists():
                return False
            try:
                content = output.read_text(encoding="utf-8")
            except OSError:
                return False
            if count_srt_cues(content) < 1:
                return False
        return True

    def _extract_audio(self, source: Path, work_dir: Path) -> Path:
        audio_path = work_dir / "audio.mp3"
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
            str(audio_path),
        ]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode != 0 or not audio_path.exists() or audio_path.stat().st_size == 0:
            detail = (result.stderr or result.stdout or "unknown ffmpeg error").strip()[-2000:]
            raise PipelineError(f"ffmpeg failed to extract audio: {detail}")
        return audio_path

    def _split_audio(
        self,
        audio_path: Path,
        duration: float,
        work_dir: Path,
    ) -> list[tuple[Path, float]]:
        max_bytes = self.config.asr_max_chunk_mb * 1024 * 1024
        if audio_path.stat().st_size <= max_bytes:
            return [(audio_path, duration)]

        bytes_per_second = max(1.0, self.config.audio_bitrate_kbps * 1000.0 / 8.0)
        max_seconds = int(max_bytes * 0.90 / bytes_per_second)
        chunk_seconds = max(60, min(self.config.asr_chunk_seconds, max_seconds))
        if chunk_seconds >= duration:
            return [(audio_path, duration)]

        chunk_pattern = work_dir / "chunk_%05d.mp3"
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-i",
            str(audio_path),
            "-f",
            "segment",
            "-segment_time",
            str(chunk_seconds),
            "-reset_timestamps",
            "1",
            "-c",
            "copy",
            str(chunk_pattern),
        ]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "unknown ffmpeg error").strip()[-2000:]
            raise PipelineError(f"ffmpeg failed to split audio: {detail}")

        chunks = sorted(work_dir.glob("chunk_*.mp3"))
        if not chunks:
            raise PipelineError("ffmpeg produced no audio chunks")
        result_chunks: list[tuple[Path, float]] = []
        for chunk in chunks:
            size = chunk.stat().st_size
            if size > max_bytes:
                raise PipelineError(
                    f"Audio chunk {chunk.name} is still {human_size(size)}, "
                    "above ASR_MAX_CHUNK_MB"
                )
            result_chunks.append((chunk, self._probe_duration(chunk)))
        return result_chunks

    def _probe_duration(self, media_path: Path) -> float:
        command = [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "unknown ffprobe error").strip()[-1000:]
            raise PipelineError(f"ffprobe failed: {detail}")
        try:
            duration = float(result.stdout.strip())
        except ValueError as exc:
            raise PipelineError(f"Invalid media duration: {result.stdout!r}") from exc
        if duration <= 0:
            raise PipelineError("Media duration is zero")
        return duration

    @staticmethod
    def _shift_cues(cues: list[Cue], offset: float) -> list[Cue]:
        shifted: list[Cue] = []
        for cue in cues:
            shifted.append(
                Cue(
                    start=max(0.0, cue.start + offset),
                    end=max(0.0, cue.end + offset),
                    text=normalize_text(cue.text),
                )
            )
        return shifted

    @staticmethod
    def _clean_cues(cues: list[Cue]) -> list[Cue]:
        cleaned: list[Cue] = []
        for cue in sorted(cues, key=lambda item: item.start):
            text = normalize_text(cue.text)
            if not text:
                continue
            start = max(0.0, cue.start)
            end = max(start, cue.end)
            if end <= start:
                end = start + 0.5
            if cleaned:
                previous = cleaned[-1]
                if text == previous.text and abs(start - previous.start) < 2.0:
                    continue
                if start < previous.end - 0.05:
                    start = previous.end
                    end = max(start, end)
            cleaned.append(Cue(start=start, end=end, text=text))
        return cleaned

    def _write_outputs(self, cues: list[Cue], source: Path, outputs: list[Path]) -> None:
        relative = source.relative_to(self.config.watch_dir)
        base = self.config.output_dir / relative.parent / relative.stem
        bilingual_path = base.with_name(f"{base.name}.bilingual.srt")
        target_path = base.with_name(f"{base.name}.{self.config.target_suffix}.srt")

        if bilingual_path in outputs:
            bilingual_text = build_srt(
                cues,
                bilingual=True,
                translation_first=self.config.bilingual_order == "translation_first",
                wrap_source_chars=self.config.wrap_source_chars,
                wrap_translation_chars=self.config.wrap_translation_chars,
            )
            if count_srt_cues(bilingual_text) != len([cue for cue in cues if cue.text.strip()]):
                raise PipelineError("Generated bilingual SRT failed validation")
            atomic_write_text(bilingual_path, bilingual_text)

        if target_path in outputs:
            target_text = build_srt(
                cues,
                bilingual=False,
                translation_first=False,
                wrap_source_chars=self.config.wrap_source_chars,
                wrap_translation_chars=self.config.wrap_translation_chars,
            )
            if count_srt_cues(target_text) < 1:
                raise PipelineError("Generated translated SRT failed validation")
            atomic_write_text(target_path, target_text)

    def _delete_source(self, path: Path) -> None:
        path = path.resolve()
        if not is_relative_to(path, self.config.watch_dir):
            raise PipelineError(f"Refusing to delete a file outside WATCH_DIR: {path}")
        if not path.exists():
            return
        try:
            if self.config.delete_mode == "trash":
                self.config.trash_dir.mkdir(parents=True, exist_ok=True)
                target = self.config.trash_dir / f"{path.stem}.{int(time.time())}{path.suffix}"
                counter = 1
                while target.exists():
                    target = self.config.trash_dir / (
                        f"{path.stem}.{int(time.time())}.{counter}{path.suffix}"
                    )
                    counter += 1
                shutil.move(str(path), str(target))
                log.info("Moved source to trash: %s", target)
            else:
                path.unlink()
                log.info("Deleted source video: %s", path)
        except OSError as exc:
            raise PipelineError(f"Could not remove source file {path}: {exc}") from exc

    def _cleanup_stale_workdirs(self) -> None:
        if self.config.keep_workdir:
            return
        cutoff = time.time() - 24 * 3600
        for child in self.work_root.iterdir():
            if not child.is_dir():
                continue
            try:
                if child.stat().st_mtime < cutoff:
                    shutil.rmtree(child, ignore_errors=True)
            except OSError:
                continue

    @staticmethod
    def _format_duration(seconds: float) -> str:
        total = max(0, int(round(seconds)))
        hours, remainder = divmod(total, 3600)
        minutes, secs = divmod(remainder, 60)
        if hours:
            return f"{hours}h{minutes:02d}m{secs:02d}s"
        return f"{minutes}m{secs:02d}s"
