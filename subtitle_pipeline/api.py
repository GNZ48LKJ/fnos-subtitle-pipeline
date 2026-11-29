from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from .srt import Cue, parse_srt
from .utils import normalize_text

log = logging.getLogger(__name__)

_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}
_BAD_REQUEST_STATUS = {400, 422}


class ApiError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def normalize_base_url(value: str) -> str:
    value = value.strip().rstrip("/")
    parsed = urlparse(value)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"Invalid API base URL: {value!r}")
    if parsed.path in {"", "/"}:
        value += "/v1"
    return value


def _response_excerpt(response: httpx.Response) -> str:
    text = response.text.replace("\n", " ").strip()
    return text[:800]


def _mime_for(path: Path) -> str:
    suffix = path.suffix.lower()
    return {
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".mp4": "audio/mp4",
        ".wav": "audio/wav",
        ".flac": "audio/flac",
        ".ogg": "audio/ogg",
        ".webm": "audio/webm",
    }.get(suffix, "application/octet-stream")


class OpenAICompatibleClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout: int,
        retries: int,
    ) -> None:
        self.base_url = normalize_base_url(base_url)
        self.api_key = api_key
        self.retries = max(0, retries)
        self.client = httpx.Client(
            timeout=httpx.Timeout(float(timeout), connect=30.0),
            follow_redirects=True,
            trust_env=True,
        )

    def close(self) -> None:
        self.client.close()

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path if path.startswith('/') else '/' + path}"

    def _request(
        self,
        request_fn: Callable[[], httpx.Response],
        *,
        description: str,
    ) -> httpx.Response:
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                response = request_fn()
            except httpx.TransportError as exc:
                last_error = exc
                if attempt >= self.retries:
                    break
                delay = min(30.0, 2.0 ** attempt)
                log.warning("%s transport error, retrying in %.1fs: %s", description, delay, exc)
                time.sleep(delay)
                continue

            if response.status_code in _RETRYABLE_STATUS and attempt < self.retries:
                retry_after = response.headers.get("Retry-After")
                try:
                    delay = float(retry_after) if retry_after else 2.0 ** attempt
                except ValueError:
                    delay = 2.0 ** attempt
                delay = min(60.0, max(1.0, delay))
                log.warning(
                    "%s returned HTTP %s, retrying in %.1fs: %s",
                    description,
                    response.status_code,
                    delay,
                    _response_excerpt(response),
                )
                time.sleep(delay)
                continue

            if response.status_code >= 400:
                raise ApiError(
                    f"{description} failed with HTTP {response.status_code}: "
                    f"{_response_excerpt(response)}",
                    status_code=response.status_code,
                )
            return response

        raise ApiError(f"{description} failed after retries: {last_error}") from last_error

    def transcribe(
        self,
        audio_path: Path,
        *,
        model: str,
        language: str = "",
        prompt: str = "",
    ) -> list[Cue]:
        base_data: dict[str, str] = {
            "model": model,
            "response_format": "verbose_json",
        }
        if language:
            base_data["language"] = language
        if prompt:
            base_data["prompt"] = prompt

        def request_verbose() -> httpx.Response:
            with audio_path.open("rb") as handle:
                return self.client.post(
                    self._url("/audio/transcriptions"),
                    headers=self._headers(),
                    data=base_data,
                    files={"file": (audio_path.name, handle, _mime_for(audio_path))},
                )

        try:
            response = self._request(request_verbose, description=f"ASR {audio_path.name}")
        except ApiError as exc:
            if exc.status_code not in _BAD_REQUEST_STATUS:
                raise
            log.warning(
                "ASR endpoint rejected verbose_json for %s; retrying with SRT output: %s",
                audio_path.name,
                exc,
            )
        else:
            try:
                payload: Any = response.json()
            except ValueError as exc:
                raise ApiError(f"ASR returned non-JSON response for {audio_path.name}") from exc

            cues = self._cues_from_verbose_json(payload)
            if cues:
                return cues

        log.warning(
            "ASR response for %s has no timestamped segments; retrying with SRT output",
            audio_path.name,
        )
        srt_data = {
            "model": model,
            "response_format": "srt",
        }
        if language:
            srt_data["language"] = language
        if prompt:
            srt_data["prompt"] = prompt

        def request_srt() -> httpx.Response:
            with audio_path.open("rb") as handle:
                return self.client.post(
                    self._url("/audio/transcriptions"),
                    headers=self._headers(),
                    data=srt_data,
                    files={"file": (audio_path.name, handle, _mime_for(audio_path))},
                )

        try:
            srt_response = self._request(request_srt, description=f"ASR SRT {audio_path.name}")
        except ApiError as srt_error:
            log.warning("ASR SRT fallback failed: %s", srt_error)
        else:
            cues = parse_srt(srt_response.text)
            if cues:
                return cues

        json_data = {
            "model": model,
            "response_format": "json",
        }
        if language:
            json_data["language"] = language
        if prompt:
            json_data["prompt"] = prompt

        def request_json() -> httpx.Response:
            with audio_path.open("rb") as handle:
                return self.client.post(
                    self._url("/audio/transcriptions"),
                    headers=self._headers(),
                    data=json_data,
                    files={"file": (audio_path.name, handle, _mime_for(audio_path))},
                )

        try:
            json_response = self._request(
                request_json,
                description=f"ASR JSON {audio_path.name}",
            )
            payload = json_response.json()
            cues = self._cues_from_verbose_json(payload)
            if cues:
                return cues
            text = ""
            if isinstance(payload, dict):
                text = str(payload.get("text") or "").strip()
            if isinstance(payload, dict) and "text" in payload:
                raise ApiError(
                    "当前 ASR 的 JSON 只有 text 字段，没有 segments 时间戳，无法生成 SRT。"
                    f" 当前模型：{model}。请使用支持 verbose_json 时间戳的 Whisper 接口"
                    "（例如 whisper-1 / whisper-large-v3），聊天模型不能当 ASR 使用。"
                    " 如果刚才是静音测试，也可能只是没有识别结果；请用真实视频再验证。"
                )
        except ApiError:
            raise
        except ValueError as exc:
            raise ApiError("ASR JSON 响应无法解析") from exc

        raise ApiError(
            "ASR 没有返回可用的时间戳。请确认接口支持 verbose_json/segments；"
            f"当前模型：{model}。只支持 json/text 的网关无法生成 SRT。"
        )

    def probe_transcription(self, audio_path: Path, *, model: str) -> dict[str, Any]:
        verbose_data = {"model": model, "response_format": "verbose_json"}

        def request_verbose() -> httpx.Response:
            with audio_path.open("rb") as handle:
                return self.client.post(
                    self._url("/audio/transcriptions"),
                    headers=self._headers(),
                    data=verbose_data,
                    files={"file": (audio_path.name, handle, _mime_for(audio_path))},
                )

        try:
            response = self._request(
                request_verbose,
                description=f"ASR probe {audio_path.name}",
            )
            payload: Any = response.json()
            segments = payload.get("segments") if isinstance(payload, dict) else None
            return {
                "supports_timestamps": True,
                "format": "verbose_json",
                "segments": len(segments) if isinstance(segments, list) else 0,
                "text": str(payload.get("text") or "") if isinstance(payload, dict) else "",
            }
        except ApiError as exc:
            if exc.status_code not in _BAD_REQUEST_STATUS:
                raise
            verbose_error = exc

        json_data = {"model": model, "response_format": "json"}

        def request_json() -> httpx.Response:
            with audio_path.open("rb") as handle:
                return self.client.post(
                    self._url("/audio/transcriptions"),
                    headers=self._headers(),
                    data=json_data,
                    files={"file": (audio_path.name, handle, _mime_for(audio_path))},
                )

        try:
            response = self._request(
                request_json,
                description=f"ASR probe JSON {audio_path.name}",
            )
            payload = response.json()
        except (ApiError, ValueError) as exc:
            raise ApiError(
                "ASR 接口既不支持 verbose_json，也无法返回 JSON。"
                f"最初的 verbose_json 错误：{verbose_error}"
            ) from exc
        return {
            "supports_timestamps": False,
            "format": "json",
            "segments": 0,
            "text": str(payload.get("text") or "") if isinstance(payload, dict) else "",
        }

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        temperature: float,
        max_tokens: int,
        json_mode: bool,
    ) -> str:
        base_payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        variants: list[dict[str, Any]] = []
        if json_mode:
            variants.append({**base_payload, "response_format": {"type": "json_object"}})
        variants.append(base_payload)
        variants.append({key: value for key, value in base_payload.items() if key != "temperature"})
        variants.append(
            {
                key: value
                for key, value in base_payload.items()
                if key not in {"max_tokens", "temperature"}
            }
            | {"max_completion_tokens": max_tokens}
        )

        seen: set[str] = set()
        last_bad_request: ApiError | None = None
        for payload in variants:
            signature = repr(sorted(payload.keys()))
            if signature in seen:
                continue
            seen.add(signature)
            try:
                response = self._request(
                    lambda payload=payload: self.client.post(
                        self._url("/chat/completions"),
                        headers={**self._headers(), "Content-Type": "application/json"},
                        json=payload,
                    ),
                    description=f"LLM {model}",
                )
                return self._extract_chat_content(response)
            except ApiError as exc:
                if exc.status_code in _BAD_REQUEST_STATUS:
                    last_bad_request = exc
                    log.warning("LLM rejected payload variant, trying a simpler one: %s", exc)
                    continue
                raise

        raise last_bad_request or ApiError("LLM request failed")

    @staticmethod
    def _extract_chat_content(response: httpx.Response) -> str:
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError("LLM returned a non-JSON response") from exc
        choices = payload.get("choices") if isinstance(payload, dict) else None
        if not choices:
            raise ApiError("LLM response has no choices")
        choice = choices[0]
        message = choice.get("message") or {}
        finish_reason = choice.get("finish_reason")
        refusal = message.get("refusal")
        if finish_reason == "content_filter":
            raise ApiError("LLM refused content (finish_reason=content_filter)")
        if isinstance(refusal, str) and refusal.strip():
            raise ApiError(f"LLM refused content: {refusal.strip()[:240]}")
        content = message.get("content")
        if isinstance(content, list):
            parts: list[str] = []
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    parts.append(part["text"])
                elif isinstance(part, str):
                    parts.append(part)
            content = "".join(parts)
        if not isinstance(content, str) or not content.strip():
            reasoning = message.get("reasoning_content")
            details = []
            if finish_reason:
                details.append(f"finish_reason={finish_reason}")
            if isinstance(reasoning, str) and reasoning.strip():
                details.append("only reasoning_content returned")
            suffix = f" ({', '.join(details)})" if details else ""
            raise ApiError(f"LLM returned empty content{suffix}")
        return content.strip()

    @staticmethod
    def _cues_from_verbose_json(payload: Any) -> list[Cue]:
        if not isinstance(payload, dict):
            return []
        segments = payload.get("segments")
        if not isinstance(segments, list):
            return []
        cues: list[Cue] = []
        for index, segment in enumerate(segments):
            if not isinstance(segment, dict):
                continue
            text = normalize_text(str(segment.get("text") or ""))
            if not text:
                continue
            try:
                start = float(segment.get("start", 0.0))
                end = float(segment.get("end", start))
            except (TypeError, ValueError):
                continue
            if end < start:
                end = start
            cues.append(Cue(start=max(0.0, start), end=max(0.0, end), text=text))
        return cues
