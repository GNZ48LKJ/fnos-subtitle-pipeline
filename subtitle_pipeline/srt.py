from __future__ import annotations

import math
import re
import textwrap
from dataclasses import dataclass

from .utils import normalize_text


@dataclass
class Cue:
    start: float
    end: float
    text: str
    translation: str = ""


_TIME_RE = re.compile(r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})")
_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")


def format_timestamp(seconds: float) -> str:
    if not math.isfinite(seconds):
        seconds = 0.0
    total_ms = max(0, int(round(seconds * 1000)))
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def parse_timestamp(value: str) -> float:
    match = _TIME_RE.fullmatch(value.strip())
    if not match:
        raise ValueError(f"Invalid SRT timestamp: {value!r}")
    hours, minutes, seconds, millis = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(millis.ljust(3, "0")) / 1000


def parse_srt(text: str) -> list[Cue]:
    text = text.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []

    cues: list[Cue] = []
    blocks = re.split(r"\n\s*\n", text)
    for block in blocks:
        lines = [line for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        timing_index = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if timing_index is None:
            continue
        timing = lines[timing_index]
        match = re.match(
            r"\s*(\d+:\d{2}:\d{2}[,.]\d{1,3})\s*-->\s*(\d+:\d{2}:\d{2}[,.]\d{1,3})",
            timing,
        )
        if not match:
            continue
        try:
            start = parse_timestamp(match.group(1))
            end = parse_timestamp(match.group(2))
        except ValueError:
            continue
        content = normalize_text("\n".join(lines[timing_index + 1 :]))
        if not content:
            continue
        cues.append(Cue(start=start, end=max(start, end), text=content))
    return cues


def _is_cjk(text: str) -> bool:
    cjk = len(_CJK_RE.findall(text))
    visible = len(re.sub(r"\s", "", text))
    return visible > 0 and cjk / visible >= 0.25


def wrap_subtitle(text: str, max_chars: int) -> str:
    text = normalize_text(text)
    if not text or max_chars < 1:
        return text
    if _is_cjk(text):
        lines: list[str] = []
        current = ""
        for char in text:
            current += char
            if len(current) >= max_chars and char not in "，。！？；：、,.!?;:":
                lines.append(current.strip())
                current = ""
        if current.strip():
            lines.append(current.strip())
        return "\n".join(lines)
    return "\n".join(
        textwrap.wrap(
            text,
            width=max_chars,
            break_long_words=False,
            break_on_hyphens=False,
        )
    ) or text


def build_srt(
    cues: list[Cue],
    *,
    bilingual: bool,
    translation_first: bool,
    wrap_source_chars: int,
    wrap_translation_chars: int,
) -> str:
    blocks: list[str] = []
    valid = [cue for cue in cues if normalize_text(cue.text)]
    for index, cue in enumerate(valid, start=1):
        start = max(0.0, float(cue.start))
        end = max(start, float(cue.end))
        source = wrap_subtitle(cue.text, wrap_source_chars)
        target = wrap_subtitle(cue.translation, wrap_translation_chars) if cue.translation else ""

        if bilingual and target:
            content = (
                f"{target}\n{source}"
                if translation_first
                else f"{source}\n{target}"
            )
        elif target:
            content = target
        else:
            content = source

        blocks.append(
            f"{index}\n{format_timestamp(start)} --> {format_timestamp(end)}\n{content}"
        )
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def count_srt_cues(text: str) -> int:
    return len(parse_srt(text))
