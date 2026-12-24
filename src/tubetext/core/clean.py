"""Turn caption lines into text that reads well: chapters, paragraphs, no rolling repeats.

Nothing that was said may change. Words are only regrouped; the only thing taken out
are the repeats of rolling captions, and only if the whole track is made that way.
"""

import re
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace

from tubetext.core.models import Chapter, Paragraph, Section, Segment
from tubetext.core.text import clean_text

# A paragraph ends at the first good place after ENOUGH characters, and at any line after
# TOO_MUCH. A good place is the end of a sentence or, in text without punctuation, a pause.
ENOUGH = 500
TOO_MUCH = 1000
PAUSE_SECONDS = 1.2
SILENCE_SECONDS = 30  # always ends a paragraph, so that the time of the next words is right
LONG_SECONDS = 12  # a longer line is split into sentences, so their times can be estimated
SLOW_SPEECH = 8  # characters per second

_SENTENCE_END = re.compile(
    "[.!?\u2026\u0964\u0965\u061f\u06d4\u3002\uff01\uff1f\uff0e]"  # also Hindi, Arabic, Chinese
    "[\"'\u201d\u2019)\\]\u300d\u300f]*$"
)
_NOT_AN_END = re.compile(
    r"(?:Mr|Mrs|Ms|Dr|Prof|St|vs|No|e\.g|i\.e)\.|(?:\w\.)+|\d+\.", re.IGNORECASE
)
# Scripts written without spaces between words.
UNSPACED_RANGES = (
    "\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3000-\u30ff\u31f0-\u31ff\u3400-\u4dbf"
    "\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef"
)
_UNSPACED = re.compile(f"[{UNSPACED_RANGES}]")
# What is compared to find repeats: a word, or one character of an unspaced script.
_UNIT = re.compile(rf"[{UNSPACED_RANGES}]|[^\s{UNSPACED_RANGES}]+")
# Chinese and Japanese have no space after a sentence. No cut before a closing sign or
# another script, because joining the two again would add a space.
_AFTER_FULL_STOP = re.compile(
    rf"(?<=[\u3002\uff01\uff1f])(?=[{UNSPACED_RANGES}])"
    "(?![\u3001-\u3003\u3009\u300b\u300d\u300f\u3011\u3015\u3017\u3019\u301b\u301e\u301f"
    "\uff01\uff09\uff0c-\uff0e\uff1a\uff1b\uff1f\uff3d\uff5d])"
)
_MIN_MOVING_LINES = 8  # fewer could be a verse
_MOST_UNITS = 100  # rolling captions show two or three short lines
FLASH_SECONDS = 0.1
_MOSTLY = 0.7


@dataclass(frozen=True)
class _Piece:
    """A run of text without white space. ``new_line`` is True for the first of a line."""

    text: str
    new_line: bool
    start: float
    chapter: int
    line_ends: bool
    pause_after: bool
    silence_after: bool


def sections(segments: Sequence[Segment], chapters: Sequence[Chapter] = ()) -> list[Section]:
    """Return cleaned lines in paragraphs, in one section per chapter."""
    chapters = sorted(chapters, key=lambda chapter: chapter.start)
    pieces = list(_pieces(list(short_lines(segments)), chapters))
    result = []
    for number in range(-1, len(chapters)):
        own = [piece for piece in pieces if piece.chapter == number]
        chapter = chapters[number] if number >= 0 else None
        if own or chapter is not None:
            result.append(Section(chapter, tuple(_paragraphs(own))))
    return result


def clean_lines(segments: Sequence[Segment]) -> list[Segment]:
    """Tidy raw caption lines, drop tags such as ``[Music]`` and the repeats of rolling captions."""
    cleaned = (replace(segment, text=clean_text(segment.text)) for segment in segments)
    return without_rolling([segment for segment in cleaned if segment.text])


# ---- rolling captions


def without_rolling(segments: Sequence[Segment]) -> list[Segment]:
    """Remove what rolling captions show twice.

    In such a track most lines start with the end of the line before, and the start of
    that line is gone: "we go home", "go home and", "home and eat". Any other track stays
    as it is, because there the words were probably said twice, as in a song.
    """
    units = [[unit.group() for unit in _UNIT.finditer(segment.text)] for segment in segments]
    overlaps = [
        _repeated(before, after, brief=min(_seconds(first), _seconds(second)) <= FLASH_SECONDS)
        for first, second, before, after in zip(
            segments, segments[1:], units, units[1:], strict=False
        )
    ]
    moving = sum(0 < size < len(before) for size, before in zip(overlaps, units, strict=False))
    if moving < _MIN_MOVING_LINES or sum(map(bool, overlaps)) < len(overlaps) * _MOSTLY:
        return list(segments)
    result = list(segments[:1])
    for segment, unit, overlap in zip(segments[1:], units[1:], overlaps, strict=True):
        if overlap < len(unit):
            new = list(_UNIT.finditer(segment.text))[overlap].start()
            result.append(replace(segment, text=segment.text[new:]))
    return result


def _seconds(segment: Segment) -> float:
    return float("inf") if segment.duration is None else segment.duration


def _repeated(before: Sequence[str], after: Sequence[str], *, brief: bool) -> int:
    """Return how many units at the start of ``after`` are shown again, not said again.

    The same line twice counts only if one of them just flashes by, as in some downloaded
    tracks. One word in common, or "la la la", is no sign of rolling captions.
    """
    if before == after:
        return len(after) if brief else 0
    size = _overlap(before, after)
    return size if size == len(before) or len(set(after[:size])) > 1 else 0


def _overlap(before: Sequence[str], after: Sequence[str]) -> int:
    """Return how many units at the start of ``after`` are the end of ``before``."""
    for size in range(min(len(before), len(after), _MOST_UNITS), 0, -1):
        if before[-size:] == after[:size]:
            return size
    return 0


# ---- paragraphs


def join(before: str, after: str) -> str:
    """Join two pieces of text, with a space only where the script uses spaces."""
    if not before or not after:
        return before or after
    if _UNSPACED.match(before[-1]) and _UNSPACED.match(after[0]):
        return before + after
    return f"{before} {after}"


def short_lines(segments: Sequence[Segment]) -> Iterator[Segment]:
    """Split long lines into sentences.

    Translated text and saved files come in blocks of half a minute. The time of a sentence
    in a block is estimated from its place in it. Text without sentences is only cut,
    between two words, if it would be too much for a paragraph.
    """
    for position, segment in enumerate(segments):
        longest = _width(segment.text) / SLOW_SPEECH
        if position + 1 < len(segments):
            longest = min(longest, segments[position + 1].start - segment.start)
        seconds = max(min(longest, segment.duration or longest), 0.0)
        parts = [segment.text]
        if seconds > LONG_SECONDS or _width(segment.text) > TOO_MUCH:
            parts = [part for text in _sentences(segment.text) for part in _portions(text)]
        whole = sum(map(_width, parts))
        passed = 0.0
        for part in parts:
            share = seconds * _width(part) / whole if len(parts) > 1 else 0.0
            length = share if len(parts) > 1 and segment.duration is not None else segment.duration
            yield Segment(segment.start + passed, part, length)
            passed += share


def _sentences(text: str) -> list[str]:
    sentences: list[str] = []
    words: list[str] = []
    for word in _AFTER_FULL_STOP.sub(" ", text).split():
        words.append(word)
        if ends_sentence(word):
            sentences.append(" ".join(words))
            words = []
    return [*sentences, " ".join(words)] if words else sentences


def _portions(text: str) -> list[str]:
    """Cut text that is too much for one paragraph between words."""
    if _width(text) <= TOO_MUCH:
        return [text]
    portions: list[str] = []
    words: list[str] = []
    size = 0
    for word in text.split():
        # Two Chinese words with a space between them stay together: see ``join``.
        if size >= ENOUGH and join(words[-1], word) != words[-1] + word:
            portions.append(" ".join(words))
            words, size = [], 0
        words.append(word)
        size += _width(word) + 1
    return [*portions, " ".join(words)]


def _pieces(segments: Sequence[Segment], chapters: Sequence[Chapter]) -> Iterator[_Piece]:
    chapter = -1
    for position, segment in enumerate(segments):
        following = segments[position + 1] if position + 1 < len(segments) else None
        # A line belongs to the chapter in which most of it is spoken.
        middle = segment.start + min(segment.duration or 0.0, 10.0) / 2
        while chapter + 1 < len(chapters) and chapters[chapter + 1].start <= middle:
            chapter += 1
        silence = (
            following.start - segment.start - segment.duration
            if following is not None and segment.duration is not None
            else 0.0
        )
        quiet = silence  # if the length isn't known, slow speech is assumed
        if following is not None and segment.duration is None:
            quiet = following.start - segment.start - _width(segment.text) / SLOW_SPEECH
        words = segment.text.split()
        for number, word in enumerate(words, start=1):
            last = number == len(words)
            yield _Piece(
                text=word,
                new_line=number == 1,
                start=max(segment.start, 0.0),
                chapter=chapter,
                line_ends=last,
                pause_after=last and silence >= PAUSE_SECONDS,
                silence_after=last and quiet >= SILENCE_SECONDS,
            )


def _paragraphs(pieces: Sequence[_Piece]) -> Iterator[Paragraph]:
    # A pause only counts in text without full stops; else it could split a sentence.
    stops = sum(ends_sentence(piece.text) for piece in pieces)
    has_stops = stops * TOO_MUCH >= sum(_width(piece.text) + 1 for piece in pieces)
    words: list[str] = []  # with the space before each; joined once, as this can be long
    start, size = 0.0, 0
    for piece in pieces:
        if not words:
            start = piece.start
            words.append(piece.text)
        elif piece.new_line:
            words.append(join(words[-1], piece.text)[len(words[-1]) :])
        else:
            words.append(f" {piece.text}")
        size += _width(piece.text) + 1
        good_place = ends_sentence(piece.text) if has_stops else piece.pause_after
        enough = size >= ENOUGH and good_place
        if enough or piece.silence_after or (size >= TOO_MUCH and piece.line_ends):
            yield Paragraph(start, "".join(words))
            words, size = [], 0
    if words:
        yield Paragraph(start, "".join(words))


def is_unspaced(text: str) -> bool:
    """Tell whether a text has letters of a script written without spaces."""
    return bool(_UNSPACED.search(text))


def ends_sentence(word: str) -> bool:
    """Tell whether a word ends a sentence, in any of the usual scripts."""
    return bool(_SENTENCE_END.search(word)) and not _NOT_AN_END.fullmatch(word)


def _width(text: str) -> int:
    """Count characters; a Chinese or Japanese one says about as much as three letters."""
    return sum(3 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)
