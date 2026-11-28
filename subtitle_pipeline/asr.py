from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx

from .api import ApiError, OpenAICompatibleClient
from .config import Config
from .srt import Cue
from .utils import human_size, normalize_text

log = logging.getLogger(__name__)

_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


class AsrClient(Protocol):
    def transcribe(
        self,
        audio_path: Path,
        *,
        model: str,
        language: str = "",
        prompt: str = "",
    ) -> list[Cue]: ...

    def probe_transcription(self, audio_path: Path, *, model: str) -> dict[str, Any]: ...

    def close(self) -> None: ...


def _api_base(value: str) -> str:
    value = value.strip().rstrip("/")
    parsed = urlparse(value)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"Invalid Aliyun API base URL: {value!r}")
    if parsed.path in {"", "/"}:
        value += "/api/v1"
    return value


class AliyunFiletransClient:
    """Adapter for DashScope Qwen-Audio Filetrans asynchronous ASR."""

    def __init__(
        self,
        *,
        base_url: str,
        upload_base_url: str,
        api_key: str,
        poll_timeout: int,
        poll_interval: int,
        timeout: int,
        retries: int,
    ) -> None:
        self.base_url = _api_base(base_url)
        self.upload_base_url = _api_base(upload_base_url)
        self.api_key = api_key
        self.poll_timeout = max(30, poll_timeout)
        self.poll_interval = max(1, poll_interval)
        self.retries = max(0, retries)
        self.client = httpx.Client(
            timeout=httpx.Timeout(float(timeout), connect=30.0),
            follow_redirects=True,
            trust_env=True,
        )

    def close(self) -> None:
        self.client.close()

    def _headers(self) -> dict[str, str]:
        if not self.api_key:
            raise ApiError("阿里云百炼 API Key 未设置")
        return {"Authorization": f"Bearer {self.api_key}"}

    def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        description: str,
    ) -> httpx.Response:
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                response = self.client.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json=json_body,
                )
            except httpx.TransportError as exc:
                last_error = exc
                if attempt >= self.retries:
                    break
                delay = min(20.0, 2.0 ** attempt)
                log.warning("%s transport error, retrying in %.1fs: %s", description, delay, exc)
                time.sleep(delay)
                continue

            if response.status_code in _RETRYABLE_STATUS and attempt < self.retries:
                delay = min(20.0, 2.0 ** attempt)
                log.warning("%s returned HTTP %s, retrying in %.1fs", description, response.status_code, delay)
                time.sleep(delay)
                continue
            if response.status_code >= 400:
                raise ApiError(
                    f"{description} failed with HTTP {response.status_code}: "
                    f"{response.text[:800]}",
                    status_code=response.status_code,
                )
            return response
        raise ApiError(f"{description} failed after retries: {last_error}") from last_error

    def _get_policy(self, model: str) -> dict[str, Any]:
        response = self._request(
            "GET",
            f"{self.upload_base_url}/uploads",
            headers=self._headers(),
            params={"action": "getPolicy", "model": model},
            description="Aliyun get upload policy",
        )
        payload = response.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or not data.get("upload_host"):
            raise ApiError(f"阿里云上传凭证响应异常：{payload}")
        return data

    def _upload_file(self, audio_path: Path, model: str) -> str:
        policy = self._get_policy(model)
        upload_host = str(policy["upload_host"]).rstrip("/")
        upload_dir = str(policy.get("upload_dir") or "").rstrip("/")
        object_key = f"{upload_dir}/{audio_path.name}" if upload_dir else audio_path.name
        data = {
            "OSSAccessKeyId": policy.get("oss_access_key_id", ""),
            "Signature": policy.get("signature", ""),
            "policy": policy.get("policy", ""),
            "x-oss-object-acl": policy.get("x_oss_object_acl", "private"),
            "x-oss-forbid-overwrite": policy.get("x_oss_forbid_overwrite", "true"),
            "key": object_key,
            "success_action_status": "200",
        }
        mime = "audio/wav" if audio_path.suffix.lower() == ".wav" else "audio/mpeg"
        last_error: Exception | None = None
        response: httpx.Response | None = None
        for attempt in range(self.retries + 1):
            try:
                with audio_path.open("rb") as handle:
                    response = self.client.post(
                        upload_host,
                        data=data,
                        files={"file": (audio_path.name, handle, mime)},
                    )
            except httpx.TransportError as exc:
                last_error = exc
                if attempt >= self.retries:
                    break
                time.sleep(min(20.0, 2.0 ** attempt))
                continue
            if response.status_code in _RETRYABLE_STATUS and attempt < self.retries:
                time.sleep(min(20.0, 2.0 ** attempt))
                continue
            if response.status_code not in {200, 201, 204}:
                raise ApiError(
                    f"阿里云音频上传失败：HTTP {response.status_code} {response.text[:400]}",
                    status_code=response.status_code,
                )
            break
        if response is None:
            raise ApiError(f"阿里云音频上传失败：{last_error}") from last_error
        log.info("Uploaded %s to Aliyun temporary storage (%s)", audio_path.name, human_size(audio_path.stat().st_size))
        return f"oss://{object_key}"

    def _submit(self, oss_url: str, model: str, language: str) -> str:
        parameters: dict[str, Any] = {}
        if language and language.lower() not in {"auto", "zh", "zh-cn", "chinese"}:
            parameters["language_hints"] = [language]
        elif language and language.lower() in {"zh", "zh-cn", "chinese"}:
            parameters["language_hints"] = ["zh"]
        payload = {
            "model": model,
            "input": {"file_urls": [oss_url]},
            "parameters": parameters,
        }
        headers = {
            **self._headers(),
            "Content-Type": "application/json",
            "X-DashScope-Async": "enable",
            "X-DashScope-OssResourceResolve": "enable",
        }
        response = self._request(
            "POST",
            f"{self.base_url}/services/audio/asr/transcription",
            headers=headers,
            json_body=payload,
            description="Aliyun submit ASR task",
        )
        data = response.json()
        output = data.get("output") if isinstance(data, dict) else None
        task_id = output.get("task_id") if isinstance(output, dict) else None
        if not task_id:
            raise ApiError(f"阿里云任务提交未返回 task_id：{data}")
        log.info("Aliyun ASR task submitted: %s", task_id)
        return str(task_id)

    def _wait(self, task_id: str) -> list[str]:
        deadline = time.time() + self.poll_timeout
        url = f"{self.base_url}/tasks/{task_id}"
        no_words = False
        while time.time() < deadline:
            response = self._request(
                "GET",
                url,
                headers=self._headers(),
                description="Aliyun query ASR task",
            )
            data = response.json()
            output = data.get("output") if isinstance(data, dict) else {}
            status = str(output.get("task_status") or data.get("task_status") or "")
            if status == "SUCCEEDED":
                results = output.get("results") or []
                urls: list[str] = []
                for result in results:
                    if not isinstance(result, dict):
                        continue
                    sub_status = result.get("subtask_status")
                    if sub_status and sub_status != "SUCCEEDED":
                        code = str(result.get("code") or "")
                        message = str(result.get("message") or "")
                        if "NO_WORDS" in f"{code} {message}".upper():
                            no_words = True
                            log.info("Aliyun ASR returned no words for a silent/short chunk")
                            continue
                        raise ApiError(
                            f"阿里云子任务失败（{sub_status}）："
                            f"{code} {message}"
                        )
                    transcription_url = result.get("transcription_url")
                    if transcription_url:
                        urls.append(str(transcription_url))
                if not urls and no_words:
                    return []
                if not urls:
                    raise ApiError(f"阿里云任务成功但没有 transcription_url：{data}")
                return urls
            if status in {"FAILED", "CANCELED", "CANCELLED"}:
                code = str(output.get("code") or "")
                message = str(output.get("message") or "")
                if "NO_WORDS" in f"{code} {message}".upper():
                    log.info("Aliyun ASR task failed with no words; treating as empty result")
                    return []
                raise ApiError(
                    f"阿里云任务失败：{code} {message}"
                )
            log.info("Aliyun ASR task %s status=%s, waiting", task_id, status or "UNKNOWN")
            time.sleep(self.poll_interval)
        raise ApiError(f"阿里云 ASR 任务超时（>{self.poll_timeout}s）：{task_id}")

    def _parse_transcription(self, url: str) -> list[Cue]:
        response = self._request(
            "GET",
            url,
            description="Aliyun download transcription",
        )
        payload = response.json()
        if isinstance(payload, dict) and isinstance(payload.get("result"), dict):
            payload = payload["result"]
        transcripts = payload.get("transcripts") if isinstance(payload, dict) else None
        if not isinstance(transcripts, list):
            raise ApiError(f"阿里云转写结果缺少 transcripts：{payload}")
        cues: list[Cue] = []
        for transcript in transcripts:
            if not isinstance(transcript, dict):
                continue
            transcript_cues: list[Cue] = []
            sentences = transcript.get("sentences")
            if isinstance(sentences, list):
                for sentence in sentences:
                    if not isinstance(sentence, dict):
                        continue
                    text = normalize_text(str(sentence.get("text") or ""))
                    if not text:
                        continue
                    try:
                        begin = float(sentence.get("begin_time", 0)) / 1000.0
                        end = float(sentence.get("end_time", begin * 1000)) / 1000.0
                    except (TypeError, ValueError):
                        continue
                    transcript_cues.append(
                        Cue(start=max(0.0, begin), end=max(begin, end), text=text)
                    )
            if not transcript_cues:
                text = normalize_text(str(transcript.get("text") or ""))
                if text:
                    properties = payload.get("properties") if isinstance(payload, dict) else {}
                    duration_ms = 0.0
                    if isinstance(properties, dict):
                        try:
                            duration_ms = float(properties.get("original_duration_in_milliseconds", 0))
                        except (TypeError, ValueError):
                            duration_ms = 0.0
                    if duration_ms > 0:
                        transcript_cues.append(
                            Cue(start=0.0, end=duration_ms / 1000.0, text=text)
                        )
            cues.extend(transcript_cues)
        cues.sort(key=lambda cue: cue.start)
        return cues

    def transcribe(
        self,
        audio_path: Path,
        *,
        model: str,
        language: str = "",
        prompt: str = "",
    ) -> list[Cue]:
        if not model:
            raise ApiError("阿里云 ASR_MODEL 未设置")
        if prompt:
            log.debug("Aliyun filetrans ignores ASR_PROMPT")
        oss_url = self._upload_file(audio_path, model)
        task_id = self._submit(oss_url, model, language)
        urls = self._wait(task_id)
        cues: list[Cue] = []
        for url in urls:
            cues.extend(self._parse_transcription(url))
        log.info("Aliyun ASR returned %d cues for %s", len(cues), audio_path.name)
        return cues

    def probe_transcription(self, audio_path: Path, *, model: str) -> dict[str, Any]:
        cues = self.transcribe(audio_path, model=model, language="", prompt="")
        return {
            "supports_timestamps": True,
            "format": "aliyun-filetrans",
            "segments": len(cues),
            "text": "",
        }


def create_asr_client(config: Config) -> AsrClient:
    if config.asr_provider == "aliyun":
        return AliyunFiletransClient(
            base_url=config.asr_base_url,
            upload_base_url=config.aliyun_upload_base_url,
            api_key=config.asr_api_key,
            poll_timeout=config.aliyun_poll_timeout,
            poll_interval=config.aliyun_poll_interval,
            timeout=config.api_timeout,
            retries=config.api_retries,
        )
    return OpenAICompatibleClient(
        base_url=config.asr_base_url,
        api_key=config.asr_api_key,
        timeout=config.api_timeout,
        retries=config.api_retries,
    )
