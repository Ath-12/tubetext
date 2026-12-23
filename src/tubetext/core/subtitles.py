"""Subtitle files (SRT, WebVTT) and JSON, written and read back.

Captions are untrusted here too: a line of text must not be able to look like the start
of another cue, or put tags into a page that shows the subtitles.
"""

import html
import json
import math
import re
import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from tubetext.core.clean import is_unspaced
from tubetext.core.models import Chapter, Segment
from tubetext.core.text import clean_text, single_line

MAX_CUE = 84  # characters on the screen at once: two lines of 42
SLOW_SPEECH = 8  # characters per second; used where YouTube gives no length
SHORTEST = 0.3  # seconds
LAST_CUE_SECONDS = 2.0
BLINK = 0.01  # no part of a line is shown for less
JSON_KIND = "tubetext-transcript"
JSON_VERSION = 1
SRT_EDGE = "\0srt"  # no text file begins like this

_TAG_START = re.compile(r"<(?=[/!?a-zA-Z])")
_TIME = r"(?:(\d{1,4}):)?(\d{1,2}):(\d{2})[,.](\d{3})"
_TIMES = re.compile(rf"\s*{_TIME}\s*-->\s*{_TIME}(?:\s.*)?")
_SOURCE = re.compile(
    r"Source: (?:https://www\.youtube\.com/watch\?v=[\w-]{11}|recording rec-[0-9a-f]{12})"
)
_OWN_CUE = re.compile(rf"{_SOURCE.pattern} Language: ")
_JSON_START = re.compile(rf'\s*\{{\s*"kind"\s*:\s*"{JSON_KIND}"')
_JSON_LISTS = re.compile(r'"(?:chapters|segments)"\s*:\s*\[')
_JSON_VALUE = re.compile(r'"([a-z_]+)"\s*:\s*(null|"(?:[^"\\]|\\.)*")')
_CUE_TAG = re.compile(r"<[^<>]*>")


@dataclass(frozen=True)
class Cue:
    """Some text and when it is on the screen, in seconds."""

    start: float
    end: float
    text: str


def cues(segments: Sequence[Segment]) -> list[Cue]:
    """Return what is shown when: in order, one after the other, never too long to read.

    Lines that start at nearly the same time, such as two speakers, are shown together.
    """
    groups: list[tuple[float, float, list[str]]] = []  # start, end, texts
    for line in sorted(
        (item for item in segments if item.text and math.isfinite(item.start)),
        key=lambda item: item.start,
    ):
        start = max(line.start, 0.0)
        end = start + (line.duration or max(len(line.text) / SLOW_SPEECH, 1.0))
        if groups and start - groups[-1][0] < SHORTEST:
            first, before, texts = groups[-1]
            texts.append(line.text)
            groups[-1] = (first, max(before, end), texts)
        else:
            groups.append((start, end, [line.text]))
    result: list[Cue] = []
    for position, (start, end, texts) in enumerate(groups):
        if position + 1 < len(groups):  # YouTube's automatic captions overlap
            end = min(end, groups[position + 1][0])  # noqa: PLW2901
        length = max(end - start, SHORTEST)
        # The letters of scripts without spaces are wider.
        parts = [
            part
            for text in texts
            for part in split_text(text, MAX_CUE // 2 if is_unspaced(text) else MAX_CUE)
        ]
        result += _share_time(start, length, parts)
    return result


def _share_time(start: float, length: float, parts: Sequence[str]) -> Iterator[Cue]:
    """Show the parts one after the other, each for a time that fits its length."""
    most = max(int(length / BLINK), 1)
    size = -(-len(parts) // most)  # far too much text for the time: more of it at once
    parts = ["\n".join(parts[n : n + size]) for n in range(0, len(parts), size)] if size else []
    whole = sum(map(len, parts))
    shares = [len(part) / whole for part in parts]
    if shares and min(shares) * length < BLINK:
        shares = [1 / len(parts)] * len(parts)
    passed = 0.0
    for part, share in zip(parts, shares, strict=True):
        yield Cue(start + passed * length, start + (passed + share) * length, part)
        passed += share


def split_text(text: str, limit: int) -> list[str]:
    """Split text between words into parts of at most ``limit`` characters."""
    parts: list[str] = []
    first = 0
    while len(text) - first > limit:
        cut = text.rfind(" ", first + 1, first + limit + 1)
        if cut < 0:
            cut = first + limit
            while cut > first + 1 and _belongs(text[cut - 1], text[cut]):
                cut -= 1
            if cut == first + 1:
                cut = first + limit
        parts.append(text[first:cut].strip())
        first = cut
    parts.append(text[first:].strip())
    return [part for part in parts if part]


def _belongs(before: str, after: str) -> bool:
    """Tell a vowel sign that belongs to its letter, and the inside of a number or a word."""
    is_word = before.isascii() and after.isascii() and before.isalnum() and after.isalnum()
    return is_word or unicodedata.category(after)[0] == "M"


# ---- writing


def render_srt(segments: Sequence[Segment], notes: Sequence[str]) -> str:
    """Return an SRT file. It has no place for notes, so they are the last cue."""
    shown = cues(segments)
    end = shown[-1].end if shown else 0.0
    blocks = [(cue, _srt_text(cue.text)) for cue in shown]
    last = Cue(end, end + LAST_CUE_SECONDS, "")
    blocks.append((last, "\n".join(map(_srt_text, notes))))
    return "\n".join(
        f"{number}\n{_stamp(cue.start, ',')} --> {_stamp(cue.end, ',')}\n{text}\n"
        for number, (cue, text) in enumerate(blocks, start=1)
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
    """SRT has no way to escape: players read ``<b>`` and ``{\\b1}`` as a tag."""
    return _TAG_START.sub("\u2039", _no_arrow(text)).replace("{\\", "{ \\")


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
    # Our own notes at the end, also if somebody added cues after them.
    return [item for item in found if item.text and (is_vtt or not _OWN_CUE.match(item.text))]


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


def srt_notes(content: str) -> list[str]:
    """Return the notes in the last cue of an SRT file of ours, or nothing."""
    before, _source, rest = content.replace("\r\n", "\n").rpartition("\nSource: ")
    notes = f"Source: {rest}".partition("\n\n")[0].strip().split("\n")
    # Other people credit a video with the same line, but the language is only added by us.
    is_ours = before and _SOURCE.fullmatch(notes[0]) and notes[1:2]
    return notes if is_ours and notes[1].startswith("Language: ") else []


def json_values(content: str) -> dict[str, str]:
    """Return the values at the top of a JSON transcript as JSON, also if the end is missing."""
    top = _JSON_LISTS.split(content, maxsplit=1)[0]
    return {match[1]: match[2] for match in _JSON_VALUE.finditer(top)}


def has_json_top(content: str) -> bool:
    """Tell whether this is the start of a JSON transcript as TubeText writes it."""
    return _JSON_START.match(content) is not None


def json_top(content: str) -> str:
    """Return a JSON transcript without its lists, for one with its keys in another order."""
    data = read_json(content) or {}
    return json.dumps(
        {key: value for key, value in data.items() if not isinstance(value, list | dict)}
    )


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
