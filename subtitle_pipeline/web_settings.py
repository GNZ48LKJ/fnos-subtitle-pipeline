from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping

from .config import Config, parse_model_chain
from .utils import atomic_write_text


_TEXT_FIELDS = {
    "asr_base_url": "ASR_BASE_URL",
    "asr_model": "ASR_MODEL",
    "asr_provider": "ASR_PROVIDER",
    "asr_language": "ASR_LANGUAGE",
    "asr_prompt": "ASR_PROMPT",
    "aliyun_upload_base_url": "ALIYUN_UPLOAD_BASE_URL",
    "llm_base_url": "LLM_BASE_URL",
    "llm_model": "LLM_MODEL",
    "llm_fallback_base_url": "LLM_FALLBACK_BASE_URL",
    "llm_fallback_model": "LLM_FALLBACK_MODEL",
    "target_language": "TARGET_LANGUAGE",
    "target_suffix": "TARGET_SUFFIX",
    "output_mode": "OUTPUT_MODE",
    "source_language": "SOURCE_LANGUAGE",
    "bilingual_order": "BILINGUAL_ORDER",
    "translation_glossary": "TRANSLATION_GLOSSARY",
    "delete_mode": "DELETE_MODE",
    "log_level": "LOG_LEVEL",
}

_PATH_FIELDS = {
    "watch_dir": "WATCH_DIR",
    "output_dir": "OUTPUT_DIR",
    "cloud_mount_root": "CLOUD_MOUNT_ROOT",
}

_INT_FIELDS = {
    "asr_chunk_seconds": "ASR_CHUNK_SECONDS",
    "audio_bitrate_kbps": "AUDIO_BITRATE_KBPS",
    "llm_max_tokens": "LLM_MAX_TOKENS",
    "translation_batch_chars": "TRANSLATION_BATCH_CHARS",
    "translation_batch_segments": "TRANSLATION_BATCH_SEGMENTS",
    "max_skipped_segments": "MAX_SKIPPED_SEGMENTS",
    "wrap_translation_chars": "WRAP_TRANSLATION_CHARS",
    "wrap_source_chars": "WRAP_SOURCE_CHARS",
    "stable_seconds": "STABLE_SECONDS",
    "scan_interval": "SCAN_INTERVAL",
    "failed_retry_seconds": "FAILED_RETRY_SECONDS",
    "max_failure_retries": "MAX_FAILURE_RETRIES",
    "api_timeout": "API_TIMEOUT",
    "api_retries": "API_RETRIES",
    "aliyun_poll_timeout": "ALIYUN_POLL_TIMEOUT",
    "aliyun_poll_interval": "ALIYUN_POLL_INTERVAL",
    "resegment_max_chars": "RESEGMENT_MAX_CHARS",
    "asr_cache_keep_days": "ASR_CACHE_KEEP_DAYS",
}

_FLOAT_FIELDS = {
    "asr_max_chunk_mb": "ASR_MAX_CHUNK_MB",
    "llm_temperature": "LLM_TEMPERATURE",
}

_BOOL_FIELDS = {
    "llm_json_mode": "LLM_JSON_MODE",
    "process_existing": "PROCESS_EXISTING",
    "delete_source": "DELETE_SOURCE",
    "llm_fallback_enabled": "LLM_FALLBACK_ENABLED",
    "llm_resegment": "LLM_RESEGMENT",
    "llm_correct_source": "LLM_CORRECT_SOURCE",
    "prefetch_next": "PREFETCH_NEXT",
    "asr_cache_enabled": "ASR_CACHE_ENABLED",
}

_SECRET_FIELDS = {
    "asr_api_key": "ASR_API_KEY",
    "llm_api_key": "LLM_API_KEY",
    "llm_fallback_api_key": "LLM_FALLBACK_API_KEY",
}


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


class SettingsStore:
    def __init__(self, state_dir: Path, fallback_config: Config | None = None) -> None:
        self.path = state_dir / "web-settings.json"
        self.base_config = fallback_config or Config.from_env()
        self.overrides: dict[str, str] = {}
        self.last_error = ""
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                self.overrides = {
                    str(key): str(value)
                    for key, value in payload.items()
                    if isinstance(key, str)
                }
        except (OSError, json.JSONDecodeError):
            self.last_error = "Web 设置文件无法读取，暂时使用环境变量配置。"

    def effective_config(self) -> Config:
        changes: dict[str, Any] = {}

        for field, env_name in _TEXT_FIELDS.items():
            if env_name not in self.overrides:
                continue
            value = self.overrides[env_name].strip()
            if field == "asr_language":
                value = "" if value.lower() == "auto" else value
            elif field == "asr_provider":
                value = value.lower() or "openai"
            elif field == "source_language":
                value = (
                    "the source language detected from the subtitles"
                    if value.lower() in {"", "auto"}
                    else value
                )
            elif field == "target_suffix":
                value = value.strip(".") or "zh"
            elif field == "output_mode":
                value = value.lower()
                if value in {"target", "translate_only", "only_target"}:
                    value = "target_only"
                elif value in {"bilingual_only", "only_bilingual"}:
                    value = "bilingual"
            elif field == "bilingual_order":
                value = value.lower()
                if value in {"zh_first", "target_first", "translation-first"}:
                    value = "translation_first"
                elif value in {"source-first"}:
                    value = "source_first"
            elif field == "delete_mode":
                value = value.lower()
            elif field == "log_level":
                value = value.upper()
            changes[field] = value

        if "LLM_MODELS" in self.overrides:
            models = parse_model_chain(self.overrides["LLM_MODELS"])
            if models:
                changes["llm_models"] = models
                changes["llm_model"] = models[0]
        elif "LLM_MODEL" in self.overrides:
            models = parse_model_chain(self.overrides["LLM_MODEL"])
            if models:
                changes["llm_models"] = models
                changes["llm_model"] = models[0]

        for field, env_name in _PATH_FIELDS.items():
            if env_name not in self.overrides:
                continue
            value = self.overrides[env_name].strip()
            if not value:
                continue
            changes[field] = Path(value).expanduser()

        if "watch_dir" in changes and "TRASH_DIR" not in self.overrides:
            changes["trash_dir"] = changes["watch_dir"] / ".trash"
        if "CLOUD_MOUNT_ROOT" not in self.overrides and "CLOUD115_ROOT" in self.overrides:
            changes["cloud_mount_root"] = Path(self.overrides["CLOUD115_ROOT"]).expanduser()
        if "OUTPUT_MODE" not in self.overrides and "OUTPUT_TARGET_ONLY" in self.overrides:
            changes["output_mode"] = (
                "both"
                if _as_bool(self.overrides["OUTPUT_TARGET_ONLY"])
                else "bilingual"
            )

        for field, env_name in _INT_FIELDS.items():
            if env_name in self.overrides:
                changes[field] = int(self.overrides[env_name])
        for field, env_name in _FLOAT_FIELDS.items():
            if env_name in self.overrides:
                changes[field] = float(self.overrides[env_name])
        for field, env_name in _BOOL_FIELDS.items():
            if env_name in self.overrides:
                changes[field] = _as_bool(self.overrides[env_name])
        for field, env_name in _SECRET_FIELDS.items():
            if env_name in self.overrides:
                changes[field] = self.overrides[env_name]

        if (
            "LLM_FALLBACK_API_KEY" not in self.overrides
            and not os.environ.get("LLM_FALLBACK_API_KEY")
        ):
            changes["llm_fallback_api_key"] = changes.get(
                "llm_api_key", self.base_config.llm_fallback_api_key
            )
        if (
            "LLM_FALLBACK_BASE_URL" not in self.overrides
            and not os.environ.get("LLM_FALLBACK_BASE_URL")
        ):
            changes["llm_fallback_base_url"] = changes.get(
                "llm_base_url", self.base_config.llm_fallback_base_url
            )

        return replace(self.base_config, **changes)

    def save(self, payload: Mapping[str, Any]) -> Config:
        overrides = dict(self.overrides)
        payload = dict(payload)

        if "llm_models_text" in payload or "llm_models" in payload:
            raw_models = payload.get("llm_models_text", payload.get("llm_models"))
            if isinstance(raw_models, list):
                models = parse_model_chain("\n".join(str(item) for item in raw_models))
            else:
                models = parse_model_chain(str(raw_models or ""))
            if not models:
                raise ValueError("主模型顺序至少需要一个模型")
            overrides["LLM_MODELS"] = "\n".join(models)
            overrides["LLM_MODEL"] = models[0]
            payload.pop("llm_model", None)
        elif "llm_model" in payload:
            models = parse_model_chain(str(payload.get("llm_model") or ""))
            if not models:
                raise ValueError("LLM_MODEL 不能为空")
            overrides["LLM_MODELS"] = models[0]
            overrides["LLM_MODEL"] = models[0]
            payload["llm_model"] = models[0]

        for field, env_name in _TEXT_FIELDS.items():
            if field in payload:
                overrides[env_name] = str(payload.get(field) or "").strip()

        for field, env_name in _PATH_FIELDS.items():
            if field in payload:
                value = str(payload.get(field) or "").strip()
                if not value:
                    if field == "cloud_mount_root":
                        overrides[env_name] = ""
                        continue
                    raise ValueError(f"{field} 不能为空")
                path = Path(value).expanduser()
                if not path.is_absolute():
                    raise ValueError(f"{field} 必须是绝对路径")
                overrides[env_name] = str(path)

        for field, env_name in _INT_FIELDS.items():
            if field in payload:
                try:
                    overrides[env_name] = str(int(str(payload.get(field)).strip()))
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{field} 必须是整数") from exc

        for field, env_name in _FLOAT_FIELDS.items():
            if field in payload:
                try:
                    overrides[env_name] = str(float(str(payload.get(field)).strip()))
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{field} 必须是数字") from exc

        for field, env_name in _BOOL_FIELDS.items():
            if field in payload:
                overrides[env_name] = "true" if _as_bool(payload.get(field)) else "false"

        if "output_mode" not in payload and "output_target_only" in payload:
            overrides["OUTPUT_MODE"] = (
                "both" if _as_bool(payload.get("output_target_only")) else "bilingual"
            )

        for field, env_name in _SECRET_FIELDS.items():
            if _as_bool(payload.get(f"clear_{field}")):
                overrides[env_name] = ""
                continue
            value = str(payload.get(field) or "").strip()
            if value:
                overrides[env_name] = value

        if overrides.get("ASR_LANGUAGE", "").strip().lower() == "":
            overrides["ASR_LANGUAGE"] = "auto"
        if overrides.get("ASR_PROVIDER", "").strip().lower() == "":
            overrides["ASR_PROVIDER"] = "openai"
        if overrides.get("SOURCE_LANGUAGE", "").strip().lower() == "":
            overrides["SOURCE_LANGUAGE"] = "auto"
        if not overrides.get("TARGET_SUFFIX", "").strip():
            overrides["TARGET_SUFFIX"] = "zh"

        previous = self.overrides
        self.overrides = overrides
        try:
            config = self.effective_config()
            config.validate()
            if "WATCH_DIR" in overrides and not config.watch_dir.is_dir():
                raise ValueError(f"监听目录不存在或不是目录：{config.watch_dir}")
            if "OUTPUT_DIR" in overrides:
                config.output_dir.mkdir(parents=True, exist_ok=True)
                if not config.output_dir.is_dir():
                    raise ValueError(f"输出目录不可用：{config.output_dir}")
        except Exception:
            self.overrides = previous
            raise

        atomic_write_text(
            self.path,
            json.dumps(self.overrides, ensure_ascii=False, indent=2, sort_keys=True),
        )
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        self.last_error = ""
        return config

    def public(self) -> dict[str, Any]:
        try:
            config = self.effective_config()
            self.last_error = ""
        except Exception as exc:
            config = self.base_config
            self.last_error = str(exc)
        return {
            "asr_base_url": config.asr_base_url,
            "asr_api_key_set": bool(config.asr_api_key),
            "asr_model": config.asr_model,
            "asr_provider": config.asr_provider,
            "asr_language": config.asr_language or "auto",
            "asr_prompt": config.asr_prompt,
            "aliyun_upload_base_url": config.aliyun_upload_base_url,
            "asr_chunk_seconds": config.asr_chunk_seconds,
            "asr_max_chunk_mb": config.asr_max_chunk_mb,
            "audio_bitrate_kbps": config.audio_bitrate_kbps,
            "aliyun_poll_timeout": config.aliyun_poll_timeout,
            "aliyun_poll_interval": config.aliyun_poll_interval,
            "llm_base_url": config.llm_base_url,
            "llm_api_key_set": bool(config.llm_api_key),
            "llm_model": config.llm_model,
            "llm_models": list(config.llm_models),
            "llm_models_text": "\n".join(config.llm_models),
            "llm_fallback_enabled": config.llm_fallback_enabled,
            "llm_fallback_base_url": config.llm_fallback_base_url,
            "llm_fallback_api_key_set": bool(config.llm_fallback_api_key),
            "llm_fallback_model": config.llm_fallback_model,
            "llm_resegment": config.llm_resegment,
            "llm_correct_source": config.llm_correct_source,
            "resegment_max_chars": config.resegment_max_chars,
            "prefetch_next": config.prefetch_next,
            "asr_cache_enabled": config.asr_cache_enabled,
            "asr_cache_keep_days": config.asr_cache_keep_days,
            "cloud_mount_root": (
                str(config.cloud_mount_root)
                if str(config.cloud_mount_root) not in {"", "."}
                else ""
            ),
            "llm_temperature": config.llm_temperature,
            "llm_max_tokens": config.llm_max_tokens,
            "llm_json_mode": config.llm_json_mode,
            "target_language": config.target_language,
            "target_suffix": config.target_suffix,
            "source_language": (
                "auto"
                if config.source_language.startswith("the source language")
                else config.source_language
            ),
            "bilingual_order": config.bilingual_order,
            "output_mode": config.output_mode,
            "translation_batch_chars": config.translation_batch_chars,
            "translation_batch_segments": config.translation_batch_segments,
            "max_skipped_segments": config.max_skipped_segments,
            "translation_glossary": config.translation_glossary,
            "wrap_translation_chars": config.wrap_translation_chars,
            "wrap_source_chars": config.wrap_source_chars,
            "delete_source": config.delete_source,
            "delete_mode": config.delete_mode,
            "stable_seconds": config.stable_seconds,
            "scan_interval": config.scan_interval,
            "process_existing": config.process_existing,
            "failed_retry_seconds": config.failed_retry_seconds,
            "max_failure_retries": config.max_failure_retries,
            "api_timeout": config.api_timeout,
            "api_retries": config.api_retries,
            "log_level": config.log_level,
            "watch_dir": str(config.watch_dir),
            "output_dir": str(config.output_dir),
            "state_dir": str(config.state_dir),
            "last_error": self.last_error,
            "saved_at": self.path.stat().st_mtime if self.path.exists() else None,
            "server_time": time.time(),
        }
