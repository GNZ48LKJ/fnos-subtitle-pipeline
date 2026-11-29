from __future__ import annotations

import json
import logging
import re
from typing import Any

from .api import ApiError, OpenAICompatibleClient
from .srt import Cue
from .utils import normalize_text

log = logging.getLogger(__name__)


class TranslationError(RuntimeError):
    pass


def _refusal_excerpt(raw: str) -> str:
    markers = (
        "敏感内容",
        "无法响应",
        "无法提供",
        "抱歉",
        "content policy",
        "safety",
        "can't assist",
        "cannot assist",
        "unable to comply",
    )
    lowered = raw.lower()
    if any(marker.lower() in lowered for marker in markers):
        return raw.strip()[:240]
    return ""


def _extract_json_object(raw: str) -> Any:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            pass

    start = text.find("[")
    end = text.rfind("]")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            pass
    raise TranslationError("LLM response was not valid JSON")


def _translations_from_payload(payload: Any) -> dict[str, str]:
    if isinstance(payload, dict):
        nested = payload.get("translations")
        if isinstance(nested, dict):
            payload = nested
        result: dict[str, str] = {}
        for key, value in payload.items():
            if isinstance(value, str):
                result[str(key)] = value
            elif isinstance(value, dict):
                for field in ("text", "translation", "target", "zh"):
                    if isinstance(value.get(field), str):
                        result[str(key)] = value[field]
                        break
        return result
    if isinstance(payload, list):
        result = {}
        for item in payload:
            if not isinstance(item, dict):
                continue
            identifier = item.get("id")
            text = item.get("text") or item.get("translation") or item.get("target")
            if identifier is not None and isinstance(text, str):
                result[str(identifier)] = text
        return result
    return {}


class Translator:
    def __init__(
        self,
        client: OpenAICompatibleClient,
        *,
        model: str,
        models: list[str] | None = None,
        target_language: str,
        source_language: str,
        temperature: float,
        max_tokens: int,
        json_mode: bool,
        batch_chars: int,
        batch_segments: int,
        glossary: str,
        max_skipped_segments: int = 0,
        fallback_client: OpenAICompatibleClient | None = None,
        fallback_model: str = "",
    ) -> None:
        self.client = client
        self.models = list(
            dict.fromkeys(item.strip() for item in (models or [model]) if item.strip())
        )
        if not self.models:
            raise ValueError("At least one translation model is required")
        self.model = self.models[0]
        self.target_language = target_language
        self.source_language = source_language
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.json_mode = json_mode
        self.batch_chars = batch_chars
        self.batch_segments = batch_segments
        self.glossary = glossary
        self.max_skipped_segments = max(0, int(max_skipped_segments))
        self.fallback_client = fallback_client
        self.fallback_model = fallback_model

    def translate(self, cues: list[Cue]) -> list[str]:
        if not cues:
            return []
        batches = self._make_batches(cues)
        translations: list[str] = [""] * len(cues)
        available_models = list(self.models)
        skipped_indexes: list[int] = []
        log.info("Translating %d segments in %d batch(es)", len(cues), len(batches))
        for batch_number, batch in enumerate(batches, start=1):
            log.info(
                "Translation batch %d/%d: %d segments, %d characters",
                batch_number,
                len(batches),
                len(batch),
                sum(len(cues[index].text) for index in batch),
            )
            batch_translations = self._translate_with_split(
                cues,
                batch,
                batch_number,
                available_models,
                skipped_indexes,
            )
            for index, text in batch_translations.items():
                translations[index] = text

        missing = [
            index
            for index, text in enumerate(translations)
            if not text.strip() and index not in skipped_indexes
        ]
        if missing:
            raise TranslationError(f"Translation missing for {len(missing)} segment(s)")
        if skipped_indexes:
            log.warning(
                "Skipped %d subtitle segment(s) after all configured models refused them",
                len(skipped_indexes),
            )
        return translations

    def _translate_with_split(
        self,
        cues: list[Cue],
        indexes: list[int],
        batch_number: int,
        available_models: list[str],
        skipped_indexes: list[int],
        depth: int = 0,
    ) -> dict[int, str]:
        try:
            return self._translate_model_chain(
                cues,
                indexes,
                batch_number,
                available_models,
            )
        except (TranslationError, ApiError) as exc:
            if len(indexes) <= 1:
                index = indexes[0]
                if index not in skipped_indexes:
                    skipped_indexes.append(index)
                if len(skipped_indexes) > self.max_skipped_segments:
                    if self.max_skipped_segments == 0:
                        raise exc
                    raise TranslationError(
                        "Too many subtitle segments failed "
                        f"({len(skipped_indexes)} > {self.max_skipped_segments})"
                    ) from exc
                log.warning(
                    "Skipping segment %d after all models failed: %s",
                    index,
                    exc,
                )
                return {}
            if depth >= 5:
                raise
            midpoint = len(indexes) // 2
            left_indexes = indexes[:midpoint]
            right_indexes = indexes[midpoint:]
            log.warning(
                "Batch %d failed with %d segments; splitting into %d + %d and retrying: %s",
                batch_number,
                len(indexes),
                len(left_indexes),
                len(right_indexes),
                exc,
            )
            left = self._translate_with_split(
                cues,
                left_indexes,
                batch_number,
                available_models,
                skipped_indexes,
                depth + 1,
            )
            right = self._translate_with_split(
                cues,
                right_indexes,
                batch_number,
                available_models,
                skipped_indexes,
                depth + 1,
            )
            return {**left, **right}

    def _translate_model_chain(
        self,
        cues: list[Cue],
        indexes: list[int],
        batch_number: int,
        available_models: list[str],
    ) -> dict[int, str]:
        primary_errors: list[str] = []
        for model in list(available_models):
            try:
                return self._translate_batch(
                    cues,
                    indexes,
                    batch_number,
                    model=model,
                )
            except (TranslationError, ApiError) as exc:
                primary_errors.append(f"{model}: {exc}")
                log.warning(
                    "Translation batch %d failed with primary model %s: %s",
                    batch_number,
                    model,
                    exc,
                )
                if model in available_models:
                    available_models.remove(model)
                    log.warning(
                        "Model %s disabled for the remaining batches of this file",
                        model,
                    )

        if self.fallback_client is not None and self.fallback_model:
            log.warning(
                "All primary models failed for batch %d; retrying with fallback %s",
                batch_number,
                self.fallback_model,
            )
            try:
                return self._translate_batch(
                    cues,
                    indexes,
                    batch_number,
                    client=self.fallback_client,
                    model=self.fallback_model,
                )
            except (TranslationError, ApiError) as exc:
                primary_detail = (
                    "; ".join(primary_errors[:3])
                    if primary_errors
                    else "all primary models were disabled after earlier failures"
                )
                raise TranslationError(
                    "All primary models failed "
                    f"({primary_detail}); "
                    f"fallback {self.fallback_model} failed: {exc}"
                ) from exc

        primary_detail = (
            "; ".join(primary_errors[:3])
            if primary_errors
            else "all primary models were disabled after earlier failures"
        )
        raise TranslationError(f"All primary models failed: {primary_detail}")

    def _make_batches(self, cues: list[Cue]) -> list[list[int]]:
        batches: list[list[int]] = []
        current: list[int] = []
        current_chars = 0
        for index, cue in enumerate(cues):
            length = len(cue.text)
            if current and (
                current_chars + length > self.batch_chars
                or len(current) >= self.batch_segments
            ):
                batches.append(current)
                current = []
                current_chars = 0
            current.append(index)
            current_chars += length
        if current:
            batches.append(current)
        return batches

    def _translate_batch(
        self,
        cues: list[Cue],
        indexes: list[int],
        batch_number: int,
        *,
        client: OpenAICompatibleClient | None = None,
        model: str = "",
    ) -> dict[int, str]:
        client = client or self.client
        model = model or self.model
        remaining = list(indexes)
        result: dict[int, str] = {}
        for attempt in range(2):
            if not remaining:
                break
            prompt = self._build_prompt(cues, remaining, batch_number, attempt)
            raw = client.chat(
                [
                    {
                        "role": "system",
                        "content": (
                            "You are a professional audiovisual subtitle translator. "
                            "You translate subtitles accurately and concisely, preserving "
                            "names, numbers, terminology, and the speaker's tone."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
                model=model,
                temperature=self.temperature,
                max_tokens=self.max_tokens,
                json_mode=self.json_mode,
            )
            try:
                payload = _extract_json_object(raw)
            except TranslationError:
                refusal = _refusal_excerpt(raw)
                if refusal:
                    raise TranslationError(
                        "翻译模型拒绝翻译该批次（内容审核/安全限制）："
                        f"{refusal}"
                    )
                if attempt == 0:
                    log.warning("LLM returned invalid JSON; retrying batch %d", batch_number)
                    continue
                raise

            mapping = _translations_from_payload(payload)
            for index in remaining:
                text = normalize_text(mapping.get(str(index), ""))
                if text:
                    result[index] = text
            remaining = [index for index in remaining if index not in result]
            if remaining:
                log.warning(
                    "Batch %d missing %d translation(s); retrying only missing segments",
                    batch_number,
                    len(remaining),
                )

        if remaining:
            raise TranslationError(
                f"LLM did not translate segment ids: {', '.join(str(i) for i in remaining[:10])}"
            )
        return result

    def _build_prompt(
        self,
        cues: list[Cue],
        indexes: list[int],
        batch_number: int,
        attempt: int,
    ) -> str:
        context_start = max(0, indexes[0] - 3)
        context = [
            {"id": i, "text": cues[i].text}
            for i in range(context_start, indexes[0])
        ]
        segments = [{"id": index, "text": cues[index].text} for index in indexes]

        glossary = ""
        if self.glossary:
            glossary = f"\nGlossary / preferred translations:\n{self.glossary}\n"

        retry_note = ""
        if attempt > 0:
            retry_note = (
                "\nThe previous response was invalid or incomplete. "
                "Return a valid JSON object for every id below.\n"
            )

        return (
            f"Translate each subtitle segment into {self.target_language}.\n"
            f"Detect the source language from the text; it is {self.source_language}.\n"
            "Rules:\n"
            "- Translate meaning, not word-for-word.\n"
            "- Keep each segment separate; do not merge, split, or reorder segments.\n"
            "- Make the result natural and concise for on-screen subtitles.\n"
            "- Preserve names, numbers, units, and recurring terminology.\n"
            "- Do not add explanations, notes, or quotation marks around the translation.\n"
            "- Return ONLY a JSON object whose keys are the provided ids and whose values are translations.\n"
            f"{glossary}{retry_note}\n"
            f"Previous source context (do not translate):\n{json.dumps(context, ensure_ascii=False)}\n\n"
            f"Segments to translate:\n{json.dumps(segments, ensure_ascii=False)}"
        )
