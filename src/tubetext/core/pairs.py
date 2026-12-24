"""Side-by-side files: the original and its English version in one new file.

They are always made from two saved files, so files from earlier versions work too.
Nothing is fetched.
"""

import json
import logging
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from tubetext.core.bilingual import Row, side_by_side
from tubetext.core.clean import clean_lines
from tubetext.core.files import FileSafetyError, write_beside
from tubetext.core.formatters import (
    SIDE_BY_SIDE,
    TEXT_RULE,
    TOOL,
    escape_markdown,
    front_matter,
    timestamp,
)
from tubetext.core.models import UNKNOWN, Segment
from tubetext.core.reader import Header, SavedFile, list_saved, read_saved
from tubetext.core.text import single_line
from tubetext.core.urls import canonical_url, is_recording_id, moment_url

_log = logging.getLogger("tubetext.pairs")
ENDING = "+en"
NO_TIMES = "Has no timestamps, so the lines can't be matched."
UNREADABLE = "The saved files can't be read."
HAS_PAIR = "Has a side-by-side file already."


@dataclass(frozen=True)
class Paired:
    """What happened to one video. ``file`` is the new file; otherwise ``reason`` says why not."""

    original: Path
    file: Path | None = None
    reason: str = ""
    failed: bool = False


@dataclass(frozen=True)
class _Pair:
    """Everything that goes into one file."""

    header: Header
    names: tuple[str, str]
    files: tuple[str, str]
    english_source: str
    rows: list[Row]
    timestamps: bool


def pair_file(original: Path, file_format: str = "md") -> Path:
    """Return the name of the side-by-side file for an original."""
    suffix = ".txt" if file_format == "txt" else ".md"
    return original.with_name(f"{original.stem}{ENDING}{suffix}")


def make_pair(
    original: Path,
    english: Path,
    file_format: str = "md",
    segments: tuple[Sequence[Segment], Sequence[Segment]] | None = None,
    *,
    timestamps: bool = True,
    another: bool = False,
) -> Paired:
    """Write a side-by-side file next to the original.

    ``segments`` are the caption lines of both, if they were fetched a moment ago. They
    match better than the paragraphs in the files.
    """
    target = pair_file(original, file_format)
    if target.exists() and not another:
        return Paired(original, reason=HAS_PAIR)
    try:
        first, second = read_saved(original), read_saved(english)
    except Exception:  # the transcripts are saved, so nothing here may stop a run
        _log.warning("a saved file can't be read", exc_info=True)
        return Paired(original, reason=UNREADABLE, failed=True)
    if first is None or second is None:
        return Paired(original, reason=UNREADABLE, failed=True)
    if segments is None:
        if not (first.timestamps and second.timestamps):
            return Paired(original, reason=NO_TIMES, failed=True)
        segments = (first.segments, second.segments)
    else:
        segments = (clean_lines(segments[0]), clean_lines(segments[1]))
    pair = _Pair(
        header=first.header,
        names=(_language_name(first.header), "English"),
        files=(original.name, english.name),
        english_source=_source(second.header),
        rows=side_by_side(*segments),
        timestamps=timestamps,
    )
    is_text = target.suffix == ".txt"
    content = _text(pair).encode("utf-8-sig") if is_text else _markdown(pair).encode("utf-8")
    try:
        written = write_beside(target, content, another=another)
    except FileSafetyError as error:
        return Paired(original, reason=str(error), failed=True)
    return Paired(original, written, "" if written else HAS_PAIR)


def make_pairs(
    folders: Iterable[Path], file_format: str = "md", *, another: bool = False
) -> Iterator[Paired]:
    """Write a side-by-side file for every saved video that has an English version."""
    done: set[str] = set()
    for folder in folders:
        videos: dict[str, list[SavedFile]] = {}
        for file in list_saved(folder):
            if not is_recording_id(file.video_id):  # nothing translates them
                videos.setdefault(file.video_id, []).append(file)
        for video_id, files in videos.items():
            choices = _choices(files)
            if video_id not in done and choices:
                done.add(video_id)
                for originals in choices.values():
                    yield _first_that_works(originals, file_format, another=another)


def _choices(files: Sequence[SavedFile]) -> dict[str, list[tuple[Path, Path]]]:
    """Return the possible pairs for every original language, the best first.

    Two files that were saved together, with the same format and number, belong together.
    """
    english = [file for file in files if file.language == "en"]
    choices: dict[str, list[tuple[Path, Path]]] = {}
    if english:
        for file in files:
            if file.language != "en":
                together = [other for other in english if _together(file, other)]
                match = (together or english)[0]
                choices.setdefault(file.language, []).append((file.path, match.path))
    return choices


def _together(one: SavedFile, other: SavedFile) -> bool:
    return (one.path.parent, one.rank) == (other.path.parent, other.rank)


def _first_that_works(
    choices: Sequence[tuple[Path, Path]], file_format: str, *, another: bool
) -> Paired:
    """Try the files of a video until two have timestamps. Report the best ones otherwise."""
    first: Paired | None = None
    for original, english in choices:
        try:
            result = make_pair(original, english, file_format, another=another)
        except Exception:  # one odd file never stops the others
            _log.exception("a side-by-side file can't be made")
            result = Paired(original, reason=UNREADABLE, failed=True)
        if not result.failed:
            return result
        first = first or result
    return first or Paired(Path(), reason=UNREADABLE, failed=True)


def _language_name(header: Header) -> str:
    name = header.get("language_name") or header.get("language") or UNKNOWN
    return single_line(name) if name != "und" else "Original"


def _source(header: Header) -> str:
    """Say how the English was made, or nothing if the file doesn't tell."""
    by = {"google": "translated by Google Translate", "youtube": "translated by YouTube"}
    notes = {
        "manual": "manual captions",
        "auto-generated": "auto-generated captions",
        "auto-dubbed": "captions of YouTube's auto-dub, a machine translation",
    }
    source = notes.get(header.get("transcript_source") or "")
    made = source or by.get(header.get("translated_by") or "")
    return made or single_line(header.get("language_note") or "")


def _markdown(pair: _Pair) -> str:
    header, video_id = pair.header, pair.header["video_id"] or ""
    title = single_line(header.get("title") or "") or video_id
    keys = ("channel", "channel_url", "upload_date", "duration")
    values: list[tuple[str, str | None]] = [
        ("title", title),
        ("video_url", canonical_url(video_id)),
        ("video_id", video_id),
        *((key, header.get(key)) for key in keys),
        ("text_style", SIDE_BY_SIDE),
        ("original_file", pair.files[0]),
        ("english_file", pair.files[1]),
        ("tool", TOOL),
    ]
    lines = [
        front_matter(values),
        "",
        f"# {escape_markdown(title)}",
        "",
        f"**Video:** {canonical_url(video_id)}",
        "",
        f"> {escape_markdown(_note(pair))}",
        "",
    ]
    names = [_cell(name) for name in pair.names]
    columns = ["Time", *names] if pair.timestamps else names
    lines += [_table_row(columns), _table_row(["---"] * len(columns))]
    hours = bool(pair.rows) and pair.rows[-1].start >= 3600
    for row in pair.rows:
        cells = [_cell(row.original), _cell(row.english)]
        if pair.timestamps:
            seconds = int(row.start)
            link = moment_url(video_id, seconds, short=True)
            cells.insert(0, f"[{timestamp(seconds, hours)}]({link})")
        lines.append(_table_row(cells))
    return "\n".join(lines) + "\n"


def _text(pair: _Pair) -> str:
    header, video_id = pair.header, pair.header["video_id"] or ""
    lines = [
        f"Title: {single_line(header.get('title') or '') or video_id}",
        f"Video: {canonical_url(video_id)}",
        f"Style: {SIDE_BY_SIDE}",
        f"Files: {json.dumps(pair.files, ensure_ascii=False)}",
        f"Note: {_note(pair)}",
        TEXT_RULE,
        "",
    ]
    hours = bool(pair.rows) and pair.rows[-1].start >= 3600
    for row in pair.rows:
        if pair.timestamps:
            lines.append(f"[{timestamp(int(row.start), hours)}]")
        texts = (row.original, row.english)
        lines += [f"{name}: {text}" for name, text in zip(pair.names, texts, strict=True) if text]
        lines.append("")
    return "\n".join(lines)


def _note(pair: _Pair) -> str:
    made = f" ({pair.english_source})" if pair.english_source else ""
    return (
        f"{pair.names[0]} and English{made}, matched by time, so a sentence can be one row off. "
        "Where meaning differs, trust the original."
    )


def _cell(text: str) -> str:
    return escape_markdown(text).replace("|", "\\|")


def _table_row(cells: Sequence[str]) -> str:
    return "| " + " | ".join(cells) + " |"
