"""Subtitle files (SRT, WebVTT) and JSON, written and read back.

Captions are untrusted here too: a line of text must not be able to look like the start
of another cue, or put tags into a page that shows the subtitles.
"""

import html
import json
import math
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from tubetext.core.clean import is_unspaced
from tubetext.core.models import Chapter, Segment
from tubetext.core.text import clean_text, single_line

MAX_CUE = 84  # characters on the screen at once: two lines of 42
SLOW_SPEECH = 8  # characters per second; used where YouTube gives no length
SHORTEST = 0.3  # seconds
LAST_CUE_SECONDS = 2.0
JSON_KIND = "tubetext-transcript"
JSON_VERSION = 1

_TAG_START = re.compile(r"<(?=[/!?a-zA-Z])")
_TIME = r"(?:(\d{1,4}):)?(\d{1,2}):(\d{2})[,.](\d{3})"
_TIMES = re.compile(rf"\s*{_TIME}\s*-->\s*{_TIME}(?:\s.*)?")
_SOURCE = re.compile(r"\nSource: (https://www\.youtube\.com/watch\?v=[\w-]{11})(?:\n.+)?\s*$")
_CUE_TAG = re.compile(r"<[^<>]*>")


@dataclass(frozen=True)
class Cue:
    """Some text and when it is on the screen, in seconds."""

    start: float
    end: float
    text: str


def cues(segments: Sequence[Segment]) -> list[Cue]:
    """Return what is shown when: in order, one after the other, never too long to read."""
    lines = sorted(
        (item for item in segments if item.text and math.isfinite(item.start)),
        key=lambda item: item.start,
    )
    result: list[Cue] = []
    for position, line in enumerate(lines):
        start = max(line.start, 0.0)
        length = line.duration or max(len(line.text) / SLOW_SPEECH, 1.0)
        if position + 1 < len(lines):  # YouTube's automatic captions overlap
            length = min(length, max(lines[position + 1].start, 0.0) - start)
        length = max(length, SHORTEST)
        limit = MAX_CUE // 2 if is_unspaced(line.text) else MAX_CUE  # those letters are wider
        parts = split_text(line.text, limit)
        whole = sum(map(len, parts))
        for part in parts:
            end = start + length * len(part) / whole
            result.append(Cue(start, end, part))
            start = end
    return result


def split_text(text: str, limit: int) -> list[str]:
    """Split text between words into parts of at most ``limit`` characters."""
    parts: list[str] = []
    first = 0
    while len(text) - first > limit:
        cut = text.rfind(" ", first + 1, first + limit + 1)
        if cut < 0:
            cut = first + limit
            while cut > first + 1 and unicodedata.category(text[cut])[0] == "M":
                cut -= 1  # never between a letter and its vowel sign
        parts.append(text[first:cut].strip())
        first = cut
    parts.append(text[first:].strip())
    return [part for part in parts if part]


# ---- writing


def render_srt(segments: Sequence[Segment], source: str, language: str) -> str:
    """Return an SRT file. SRT has no place for notes, so the last cue says what this is."""
    shown = cues(segments)
    end = shown[-1].end if shown else 0.0
    blocks = [*shown, Cue(end, end + LAST_CUE_SECONDS, f"Source: {source}\n{_srt_text(language)}")]
    return "\n".join(
        f"{number}\n{_stamp(cue.start, ',')} --> {_stamp(cue.end, ',')}\n{_srt_text(cue.text)}\n"
        for number, cue in enumerate(blocks, start=1)
    )


def render_vtt(segments: Sequence[Segment], language: str, notes: Sequence[str]) -> str:
    """Return a WebVTT file. ``notes`` are one-line comments at its start."""
    head = ["WEBVTT", f"Kind: captions\nLanguage: {language}"]
    head = [f"{head[0]}\n{head[1]}", "NOTE\n" + "\n".join(map(_no_arrow, notes))]
    blocks = [
        f"{_stamp(cue.start, '.')} --> {_stamp(cue.end, '.')}\n{html.escape(cue.text, quote=False)}"
        for cue in cues(segments)
    ]
    return "\n\n".join([*head, *blocks]) + "\n"


def render_json(
    header: Sequence[tuple[str, str | None]],
    chapters: Sequence[tuple[float, str]],
    segments: Sequence[Segment],
) -> str:
    """Return the transcript as data, with the same keys as the front matter."""
    data: dict[str, object] = {"kind": JSON_KIND, "version": JSON_VERSION, **dict(header)}
    data["chapters"] = [{"start": round(start, 3), "title": title} for start, title in chapters]
    data["segments"] = [
        {
            "start": round(item.start, 3),
            "duration": None if item.duration is None else round(item.duration, 3),
            "text": item.text,
        }
        for item in segments
    ]
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def _stamp(seconds: float, separator: str) -> str:
    milliseconds = round(seconds * 1000)
    rest, milliseconds = divmod(milliseconds, 1000)
    minutes, second = divmod(rest, 60)
    hour, minute = divmod(minutes, 60)
    return f"{hour:02}:{minute:02}:{second:02}{separator}{milliseconds:03}"


def _srt_text(text: str) -> str:
    """SRT has no way to escape: players read ``<b>`` as a tag."""
    return _TAG_START.sub("\u2039", _no_arrow(text))


def _no_arrow(text: str) -> str:
    while "-->" in text:
        text = text.replace("-->", "->")
    return text


# ---- reading


def read_cues(content: str) -> list[Segment]:
    """Read the lines of an SRT or WebVTT file, also one that another program changed."""
    is_vtt = content.removeprefix("\ufeff").startswith("WEBVTT")
    found: list[Segment] = []
    for block in re.split(r"\n\s*\n", content.replace("\r\n", "\n").replace("\r", "\n")):
        lines = block.strip("\n").split("\n")
        place = next((n for n, line in enumerate(lines[:2]) if _TIMES.fullmatch(line)), None)
        if place is None:
            continue
        times = _TIMES.fullmatch(lines[place])
        if times is None:  # not possible, but then there is nothing to read
            continue
        start, end = _seconds(times.groups()[:4]), _seconds(times.groups()[4:])
        text = " ".join(lines[place + 1 :])
        if is_vtt:
            text = html.unescape(_CUE_TAG.sub("", text))
        found.append(Segment(start, " ".join(text.split()), max(end - start, 0.0)))
    if found and not is_vtt and found[-1].text.startswith("Source: https://www.youtube.com/"):
        found.pop()
    return [item for item in found if item.text]


def _seconds(parts: Iterable[str | None]) -> float:
    hour, minute, second, thousandth = (int(part or 0) for part in parts)
    return hour * 3600 + minute * 60 + second + thousandth / 1000


def read_json(content: str) -> dict[str, Any] | None:
    """Return a JSON transcript of ours, or None for anything else."""
    try:
        data = json.loads(content.removeprefix("\ufeff"))
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) and data.get("kind") == JSON_KIND else None


def json_chapters(data: dict[str, Any]) -> list[Chapter]:
    """Return the chapters of a JSON transcript. Odd entries are left out."""
    chapters = []
    items = data.get("chapters")
    for item in items if isinstance(items, list) else ():
        start = _time(item.get("start")) if isinstance(item, dict) else None
        if start is not None and isinstance(item.get("title"), str):
            chapters.append(Chapter(start, single_line(item["title"])))
    return chapters


def source_of(content: str) -> str | None:
    """Return the link in the last cue of an SRT file of ours."""
    found = _SOURCE.search(content)
    return found[1] if found else None


def json_segments(data: dict[str, Any]) -> list[Segment]:
    """Return the lines of a JSON transcript. Odd entries are left out."""
    segments = []
    items = data.get("segments")
    for item in items if isinstance(items, list) else ():
        if not isinstance(item, dict):
            continue
        start, duration = _time(item.get("start")), _time(item.get("duration"))
        text = item.get("text")
        text = clean_text(text) if isinstance(text, str) else ""
        if start is not None and text:
            segments.append(Segment(start, text, duration))
    return segments


def _time(value: Any) -> float | None:  # noqa: ANN401 - untrusted input
    is_number = isinstance(value, int | float) and not isinstance(value, bool)
    return float(value) if is_number and 0 <= value < 10**7 else None
