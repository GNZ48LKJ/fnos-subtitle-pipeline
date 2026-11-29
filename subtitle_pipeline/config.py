from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Mapping


def _text(env: Mapping[str, str], key: str, default: str = "") -> str:
    value = env.get(key)
    return default if value is None else value.strip()


def _bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    value = env.get(key)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def _int(env: Mapping[str, str], key: str, default: int) -> int:
    value = env.get(key)
    if value is None or value.strip() == "":
        return default
    return int(value.strip())


def _float(env: Mapping[str, str], key: str, default: float) -> float:
    value = env.get(key)
    if value is None or value.strip() == "":
        return default
    return float(value.strip())


def _path(env: Mapping[str, str], key: str, default: str) -> Path:
    value = _text(env, key, default)
    return Path(value).expanduser()


def _extensions(env: Mapping[str, str], key: str, default: str) -> tuple[str, ...]:
    values = []
    for item in _text(env, key, default).split(","):
        item = item.strip().lower()
        if not item:
            continue
        if not item.startswith("."):
            item = "." + item
        values.append(item)
    return tuple(dict.fromkeys(values))


def parse_model_chain(value: str) -> tuple[str, ...]:
    normalized = value.replace("\r", "\n").replace(",", "\n").replace(";", "\n")
    return tuple(
        dict.fromkeys(
            item.strip()
            for item in normalized.split("\n")
            if item.strip()
        )
    )


@dataclass(frozen=True)
class Config:
    watch_dir: Path
    output_dir: Path
    state_dir: Path
    trash_dir: Path
    video_extensions: tuple[str, ...]
    temp_suffixes: tuple[str, ...]
    min_file_mb: float
    stable_seconds: int
    scan_interval: int
    process_existing: bool
    failed_retry_seconds: int
    max_failure_retries: int
    delete_source: bool
    delete_mode: str
    keep_workdir: bool

    asr_base_url: str
    asr_api_key: str
    asr_model: str
    asr_provider: str
    asr_language: str
    asr_prompt: str
    asr_chunk_seconds: int
    asr_max_chunk_mb: float
    audio_bitrate_kbps: int
    aliyun_upload_base_url: str
    aliyun_poll_timeout: int
    aliyun_poll_interval: int

    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_models: tuple[str, ...]
    llm_temperature: float
    llm_max_tokens: int
    llm_json_mode: bool
    llm_fallback_enabled: bool
    llm_fallback_base_url: str
    llm_fallback_api_key: str
    llm_fallback_model: str
    llm_resegment: bool
    llm_correct_source: bool
    resegment_max_chars: int
    prefetch_next: bool
    cloud_mount_root: Path
    asr_cache_enabled: bool
    asr_cache_keep_days: int

    target_language: str
    target_suffix: str
    source_language: str
    bilingual_order: str
    output_mode: str
    translation_batch_chars: int
    translation_batch_segments: int
    max_skipped_segments: int
    translation_glossary: str
    wrap_translation_chars: int
    wrap_source_chars: int

    api_timeout: int
    api_retries: int
    log_level: str

    web_host: str
    web_port: int
    web_username: str
    web_password: str
    web_secret_key: str
    web_cookie_secure: bool
    web_session_hours: int

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Config":
        env = os.environ if env is None else env

        watch_dir = _path(env, "WATCH_DIR", "./data/in")
        output_dir = _path(env, "OUTPUT_DIR", "./data/out")
        state_dir = _path(env, "STATE_DIR", "./data/state")
        trash_dir = _path(env, "TRASH_DIR", str(watch_dir / ".trash"))

        openai_base_url = _text(env, "OPENAI_BASE_URL")
        openai_api_key = _text(env, "OPENAI_API_KEY")
        default_base_url = openai_base_url or "http://127.0.0.1:3000/v1"

        asr_language = _text(env, "ASR_LANGUAGE", "auto")
        source_language = _text(env, "SOURCE_LANGUAGE", "auto")
        if asr_language.lower() == "auto":
            asr_language = ""
        if source_language.lower() == "auto":
            source_language = "the source language detected from the subtitles"

        bilingual_order = _text(env, "BILINGUAL_ORDER", "translation_first").lower()
        if bilingual_order in {"zh_first", "target_first", "translation-first"}:
            bilingual_order = "translation_first"
        if bilingual_order in {"source_first", "source-first"}:
            bilingual_order = "source_first"

        config = cls(
            watch_dir=watch_dir,
            output_dir=output_dir,
            state_dir=state_dir,
            trash_dir=trash_dir,
            video_extensions=_extensions(
                env,
                "VIDEO_EXTENSIONS",
                ".mp4,.mkv,.avi,.mov,.m4v,.webm,.flv,.wmv,.ts,.m2ts,.mts,.mpg,.mpeg,.rmvb,.3gp,.ogv,.vob",
            ),
            temp_suffixes=(
                ".part",
                ".partial",
                ".tmp",
                ".temp",
                ".download",
                ".downloading",
                ".crdownload",
                ".aria2",
                ".!qb",
                ".td",
                ".xltd",
            ),
            min_file_mb=_float(env, "MIN_FILE_MB", 1.0),
            stable_seconds=_int(env, "STABLE_SECONDS", 120),
            scan_interval=_int(env, "SCAN_INTERVAL", 30),
            process_existing=_bool(env, "PROCESS_EXISTING", True),
            failed_retry_seconds=_int(env, "FAILED_RETRY_SECONDS", 3600),
            max_failure_retries=_int(env, "MAX_FAILURE_RETRIES", 1),
            delete_source=_bool(env, "DELETE_SOURCE", False),
            delete_mode=_text(env, "DELETE_MODE", "delete").lower(),
            keep_workdir=_bool(env, "KEEP_WORKDIR", False),
            asr_base_url=(_text(env, "ASR_BASE_URL") or default_base_url).rstrip("/"),
            asr_api_key=_text(env, "ASR_API_KEY") or openai_api_key,
            asr_model=_text(env, "ASR_MODEL", "whisper-1"),
            asr_provider=_text(env, "ASR_PROVIDER", "openai").lower(),
            asr_language=asr_language,
            asr_prompt=_text(env, "ASR_PROMPT"),
            asr_chunk_seconds=_int(env, "ASR_CHUNK_SECONDS", 1200),
            asr_max_chunk_mb=_float(env, "ASR_MAX_CHUNK_MB", 24.0),
            audio_bitrate_kbps=_int(env, "AUDIO_BITRATE_KBPS", 64),
            aliyun_upload_base_url=_text(
                env,
                "ALIYUN_UPLOAD_BASE_URL",
                "https://dashscope.aliyuncs.com/api/v1",
            ).rstrip("/"),
            aliyun_poll_timeout=_int(env, "ALIYUN_POLL_TIMEOUT", 1800),
            aliyun_poll_interval=_int(env, "ALIYUN_POLL_INTERVAL", 3),
            llm_base_url=(_text(env, "LLM_BASE_URL") or default_base_url).rstrip("/"),
            llm_api_key=_text(env, "LLM_API_KEY") or openai_api_key,
            llm_model=(
                llm_models := (
                    parse_model_chain(_text(env, "LLM_MODELS"))
                    or parse_model_chain(_text(env, "LLM_MODEL", "deepseek-chat"))
                    or ("deepseek-chat",)
                )
            )[0],
            llm_models=llm_models,
            llm_temperature=_float(env, "LLM_TEMPERATURE", 0.2),
            llm_max_tokens=_int(env, "LLM_MAX_TOKENS", 4096),
            llm_json_mode=_bool(env, "LLM_JSON_MODE", True),
            llm_fallback_enabled=_bool(env, "LLM_FALLBACK_ENABLED", True),
            llm_fallback_base_url=(
                _text(env, "LLM_FALLBACK_BASE_URL")
                or _text(env, "LLM_BASE_URL")
                or default_base_url
            ).rstrip("/"),
            llm_fallback_api_key=(
                _text(env, "LLM_FALLBACK_API_KEY")
                or _text(env, "LLM_API_KEY")
                or openai_api_key
            ),
            llm_fallback_model=_text(env, "LLM_FALLBACK_MODEL"),
            llm_resegment=_bool(env, "LLM_RESEGMENT", False),
            llm_correct_source=_bool(env, "LLM_CORRECT_SOURCE", False),
            resegment_max_chars=_int(env, "RESEGMENT_MAX_CHARS", 80),
            prefetch_next=_bool(env, "PREFETCH_NEXT", True),
            cloud_mount_root=(
                Path(
                    _text(env, "CLOUD_MOUNT_ROOT")
                    or _text(env, "CLOUD115_ROOT")
                ).expanduser()
                if _text(env, "CLOUD_MOUNT_ROOT") or _text(env, "CLOUD115_ROOT")
                else Path("")
            ),
            asr_cache_enabled=_bool(env, "ASR_CACHE_ENABLED", True),
            asr_cache_keep_days=_int(env, "ASR_CACHE_KEEP_DAYS", 7),
            target_language=_text(env, "TARGET_LANGUAGE", "简体中文"),
            target_suffix=_text(env, "TARGET_SUFFIX", "zh").strip("."),
            source_language=source_language,
            bilingual_order=bilingual_order,
            output_mode=_text(env, "OUTPUT_MODE", "").lower()
            or (
                "bilingual"
                if "OUTPUT_TARGET_ONLY" in env
                and not _bool(env, "OUTPUT_TARGET_ONLY", True)
                else "both"
            ),
            translation_batch_chars=_int(env, "TRANSLATION_BATCH_CHARS", 2500),
            translation_batch_segments=_int(env, "TRANSLATION_BATCH_SEGMENTS", 80),
            max_skipped_segments=_int(env, "MAX_SKIPPED_SEGMENTS", 5),
            translation_glossary=_text(env, "TRANSLATION_GLOSSARY"),
            wrap_translation_chars=_int(env, "WRAP_TRANSLATION_CHARS", 24),
            wrap_source_chars=_int(env, "WRAP_SOURCE_CHARS", 42),
            api_timeout=_int(env, "API_TIMEOUT", 900),
            api_retries=_int(env, "API_RETRIES", 3),
            log_level=_text(env, "LOG_LEVEL", "INFO").upper(),
            web_host=_text(env, "WEB_HOST", "0.0.0.0"),
            web_port=_int(env, "WEB_PORT", 8787),
            web_username=_text(env, "WEB_USERNAME", "admin"),
            web_password=_text(env, "WEB_PASSWORD"),
            web_secret_key=_text(env, "WEB_SECRET_KEY"),
            web_cookie_secure=_bool(env, "WEB_COOKIE_SECURE", False),
            web_session_hours=_int(env, "WEB_SESSION_HOURS", 72),
        )
        config.validate()
        return config

    def validate(self) -> None:
        if self.watch_dir == Path("/"):
            raise ValueError("WATCH_DIR cannot be the filesystem root")
        if not self.video_extensions:
            raise ValueError("VIDEO_EXTENSIONS cannot be empty")
        if self.delete_mode not in {"delete", "trash"}:
            raise ValueError("DELETE_MODE must be 'delete' or 'trash'")
        if self.bilingual_order not in {"translation_first", "source_first"}:
            raise ValueError("BILINGUAL_ORDER must be 'translation_first' or 'source_first'")
        if not self.asr_base_url.startswith(("http://", "https://")):
            raise ValueError("ASR_BASE_URL must start with http:// or https://")
        if not self.llm_base_url.startswith(("http://", "https://")):
            raise ValueError("LLM_BASE_URL must start with http:// or https://")
        if not self.asr_model:
            raise ValueError("ASR_MODEL cannot be empty")
        if self.asr_provider not in {"openai", "aliyun"}:
            raise ValueError("ASR_PROVIDER must be 'openai' or 'aliyun'")
        if not self.llm_model:
            raise ValueError("LLM_MODEL cannot be empty")
        if not self.llm_models:
            raise ValueError("LLM_MODELS cannot be empty")
        if not self.llm_fallback_base_url.startswith(("http://", "https://")):
            raise ValueError("LLM_FALLBACK_BASE_URL must start with http:// or https://")
        if self.resegment_max_chars < 20:
            raise ValueError("RESEGMENT_MAX_CHARS must be at least 20")
        if self.asr_cache_keep_days < 1:
            raise ValueError("ASR_CACHE_KEEP_DAYS must be at least 1")
        if not self.target_language:
            raise ValueError("TARGET_LANGUAGE cannot be empty")
        if not self.target_suffix:
            raise ValueError("TARGET_SUFFIX cannot be empty")
        if self.output_mode not in {"both", "bilingual", "target_only"}:
            raise ValueError("OUTPUT_MODE must be 'both', 'bilingual' or 'target_only'")
        if self.stable_seconds < 0:
            raise ValueError("STABLE_SECONDS cannot be negative")
        if self.scan_interval < 5:
            raise ValueError("SCAN_INTERVAL must be at least 5 seconds")
        if self.asr_chunk_seconds < 30:
            raise ValueError("ASR_CHUNK_SECONDS must be at least 30")
        if self.asr_max_chunk_mb < 1:
            raise ValueError("ASR_MAX_CHUNK_MB must be at least 1")
        if self.audio_bitrate_kbps < 16:
            raise ValueError("AUDIO_BITRATE_KBPS must be at least 16")
        if not self.aliyun_upload_base_url.startswith(("http://", "https://")):
            raise ValueError("ALIYUN_UPLOAD_BASE_URL must start with http:// or https://")
        if self.aliyun_poll_timeout < 30:
            raise ValueError("ALIYUN_POLL_TIMEOUT must be at least 30")
        if self.aliyun_poll_interval < 1:
            raise ValueError("ALIYUN_POLL_INTERVAL must be at least 1")
        if self.translation_batch_chars < 200:
            raise ValueError("TRANSLATION_BATCH_CHARS must be at least 200")
        if self.translation_batch_segments < 1:
            raise ValueError("TRANSLATION_BATCH_SEGMENTS must be at least 1")
        if self.max_skipped_segments < 0:
            raise ValueError("MAX_SKIPPED_SEGMENTS cannot be negative")
        if self.llm_max_tokens < 256:
            raise ValueError("LLM_MAX_TOKENS must be at least 256")
        if self.wrap_translation_chars < 8 or self.wrap_source_chars < 8:
            raise ValueError("subtitle wrap widths must be at least 8")
        if self.api_timeout < 30:
            raise ValueError("API_TIMEOUT must be at least 30")
        if self.api_retries < 0:
            raise ValueError("API_RETRIES cannot be negative")
        if self.max_failure_retries < 0:
            raise ValueError("MAX_FAILURE_RETRIES cannot be negative")
        if not self.web_host:
            raise ValueError("WEB_HOST cannot be empty")
        if not 1 <= self.web_port <= 65535:
            raise ValueError("WEB_PORT must be between 1 and 65535")
        if not self.web_username:
            raise ValueError("WEB_USERNAME cannot be empty")
        if self.web_session_hours < 1:
            raise ValueError("WEB_SESSION_HOURS must be at least 1")

    def with_delete_source(self, enabled: bool) -> "Config":
        return replace(self, delete_source=enabled)

    def summary(self) -> str:
        return (
            f"watch={self.watch_dir} output={self.output_dir} state={self.state_dir} "
            f"asr={self.asr_provider} {self.asr_base_url} ({self.asr_model}) "
            f"llm={self.llm_base_url} ({' -> '.join(self.llm_models)}) "
            f"fallback={self.llm_fallback_model or 'off'} "
            f"resegment={self.llm_resegment} prefetch={self.prefetch_next} "
            f"target={self.target_language} delete_source={self.delete_source} "
            f"output_mode={self.output_mode} delete_mode={self.delete_mode} "
            f"web={self.web_host}:{self.web_port}"
        )
