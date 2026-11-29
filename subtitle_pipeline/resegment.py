from __future__ import annotations

import json
import logging
from typing import Any

from .api import OpenAICompatibleClient
from .srt import Cue
from .translation import _extract_json_object
from .utils import normalize_text

log = logging.getLogger(__name__)


class Resegmenter:
    def __init__(
        self,
        client: OpenAICompatibleClient,
        *,
        model: str,
        models: list[str] | None = None,
        max_chars: int,
        correct_source: bool,
        batch_chars: int,
        fallback_client: OpenAICompatibleClient | None = None,
        fallback_model: str = "",
    ) -> None:
        self.client = client
        self.models = list(
            dict.fromkeys(item.strip() for item in (models or [model]) if item.strip())
        )
        if not self.models:
            raise ValueError("At least one source correction model is required")
        self.model = self.models[0]
        self.max_chars = max_chars
        self.correct_source = correct_source
        self.batch_chars = batch_chars
        self.fallback_client = fallback_client
        self.fallback_model = fallback_model

    def resegment(self, cues: list[Cue]) -> list[Cue]:
        if not cues:
            return []
        targets = [
            index
            for index, cue in enumerate(cues)
            if self.correct_source or len(cue.text) > self.max_chars
        ]
        if not targets:
            return cues

        parts_by_index: dict[int, list[str]] = {}
        batches = self._make_batches(cues, targets)
        log.info(
            "Resegmenting/correcting %d of %d cues in %d batch(es)",
            len(targets),
            len(cues),
            len(batches),
        )
        for batch_number, indexes in enumerate(batches, start=1):
            mapping = self._call_batch(cues, indexes, batch_number)
            if mapping:
                parts_by_index.update(mapping)

        result: list[Cue] = []
        for index, cue in enumerate(cues):
            parts = parts_by_index.get(index)
            if not parts:
                result.append(cue)
                continue
            parts = [normalize_text(part) for part in parts if normalize_text(part)]
            if not parts:
                result.append(cue)
                continue
            if len(parts) == 1:
                result.append(Cue(start=cue.start, end=cue.end, text=parts[0]))
                continue
            result.extend(self._split_with_times(cue, parts))
        return result

    def _make_batches(self, cues: list[Cue], targets: list[int]) -> list[list[int]]:
        batches: list[list[int]] = []
        current: list[int] = []
        chars = 0
        for index in targets:
            length = len(cues[index].text)
            if current and (chars + length > self.batch_chars or len(current) >= 12):
                batches.append(current)
                current = []
                chars = 0
            current.append(index)
            chars += length
        if current:
            batches.append(current)
        return batches

    def _call_batch(
        self,
        cues: list[Cue],
        indexes: list[int],
        batch_number: int,
    ) -> dict[int, list[str]]:
        segments = [{"id": index, "text": cues[index].text} for index in indexes]
        instruction = (
            f"For each cue, split the text into natural subtitle lines of at most "
            f"{self.max_chars} characters per line. Do not omit, invent, or merge "
            "different cues. Keep chronological order. "
            + (
                "Also correct obvious ASR errors, punctuation, and names."
                if self.correct_source
                else "Do not rewrite the source text except for splitting."
            )
            + " Return ONLY a JSON object mapping each id to an array of strings, "
            'for example {"0": ["short line one", "short line two"]}.'
        )
        messages = [
            {
                "role": "system",
                "content": (
                    "You are an expert subtitle editor. You preserve every piece of "
                    "meaning while making lines readable on screen."
                ),
            },
            {
                "role": "user",
                "content": f"{instruction}\n\nCues:\n{json.dumps(segments, ensure_ascii=False)}",
            },
        ]

        for label, client, model in self._attempts():
            try:
                raw = client.chat(
                    messages,
                    model=model,
                    temperature=0.1,
                    max_tokens=min(4096, max(1024, self.batch_chars * 2)),
                    json_mode=True,
                )
                payload = _extract_json_object(raw)
                mapping: dict[int, list[str]] = {}
                if isinstance(payload, dict):
                    for key, value in payload.items():
                        try:
                            index = int(key)
                        except (TypeError, ValueError):
                            continue
                        if isinstance(value, str):
                            parts = [value]
                        elif isinstance(value, list):
                            parts = [str(part) for part in value if isinstance(part, str)]
                        else:
                            continue
                        if parts:
                            mapping[index] = parts
                if mapping:
                    return mapping
                log.warning("Resegment batch %d (%s) returned no usable mapping", batch_number, label)
            except Exception as exc:
                log.warning("Resegment batch %d (%s) failed: %s", batch_number, label, exc)
        return {}

    def _attempts(self):
        for index, model in enumerate(self.models, start=1):
            yield f"primary-{index}", self.client, model
        if self.fallback_client is not None and self.fallback_model:
            yield "fallback", self.fallback_client, self.fallback_model

    @staticmethod
    def _split_with_times(cue: Cue, parts: list[str]) -> list[Cue]:
        duration = max(0.1, cue.end - cue.start)
        weights = [max(1, len(part)) for part in parts]
        total = sum(weights)
        cursor = cue.start
        result: list[Cue] = []
        for index, (part, weight) in enumerate(zip(parts, weights)):
            if index == len(parts) - 1:
                end = cue.end
            else:
                end = cursor + duration * weight / total
            result.append(Cue(start=max(cue.start, cursor), end=max(cursor, end), text=part))
            cursor = end
        return result
