"""Make clean copies of files that are saved already. Nothing is fetched, nothing replaced."""

import json
import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from tubetext.core.clean import sections
from tubetext.core.files import FileSafetyError, parse_name, write_beside
from tubetext.core.formatters import (
    CLEAN,
    BodyStyle,
    markdown_body,
    text_body,
)
from tubetext.core.models import Section, Segment
from tubetext.core.reader import Body, read_body, read_header, saved_files
from tubetext.core.text import single_line

_log = logging.getLogger("tubetext.convert")
TAG = "clean"
MAX_FILE_BYTES = 50_000_000
NOT_OURS = "Not a transcript saved by TubeText."
NO_TEXT = "The transcript text can't be found in this file."
CLEAN_ALREADY = "Is in clean style already."
HAS_COPY = "Has a clean copy already."


@dataclass(frozen=True)
class Converted:
    """What happened to one file. ``copy`` is the new file; otherwise ``reason`` says why not."""

    source: Path
    copy: Path | None = None
    reason: str = ""
    failed: bool = False


def clean_copies(paths: Iterable[Path], *, another: bool = False) -> Iterator[Converted]:
    """Write a clean copy next to every transcript in ``paths``: files, or folders with files.

    In a folder, other notes are passed over in silence. ``another`` makes a new numbered
    copy even if there is one.
    """
    for path in paths:
        if not path.is_dir():
            yield clean_copy(path, another=another)
            continue
        for file in list(saved_files(path)):
            result = clean_copy(file, another=another)
            if result.reason != NOT_OURS:
                yield result


def clean_copy(path: Path, *, another: bool = False) -> Converted:
    """Write a clean copy of one saved file next to it."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return Converted(path, reason=NOT_OURS)
        content = path.read_text("utf-8-sig")
    except UnicodeError:
        return Converted(path, reason=NOT_OURS)
    except OSError:
        _log.warning("a file can't be read", exc_info=True)
        return Converted(path, reason="The file can't be read.", failed=True)
    header = read_header(content)
    if header is None:
        return Converted(path, reason=NOT_OURS)
    name = parse_name(path.name)
    if (header.get("text_style") or "").startswith(CLEAN) or (
        name is not None and name.is_clean_copy
    ):
        return Converted(path, reason=CLEAN_ALREADY)
    body = read_body(content)
    if body is None or not body.sections:
        return Converted(path, reason=NO_TEXT, failed=True)
    is_text = body.before[0].startswith("Title: ")
    text = _rebuild(body, header["video_id"] or "", path.name, is_text=is_text)
    try:
        copy = write_beside(
            path, TAG, text.encode("utf-8-sig" if is_text else "utf-8"), another=another
        )
    except FileSafetyError as error:
        return Converted(path, reason=str(error), failed=True)
    return Converted(path, copy, "" if copy else HAS_COPY)


def _rebuild(body: Body, video_id: str, name: str, *, is_text: bool) -> str:
    """Return the file with the same header and new paragraphs."""
    parts = [_regrouped(section) for section in body.sections]
    style = BodyStyle(video_id, body.timestamps, body.hours, short_links=True)
    if is_text:
        note = f"Style: {CLEAN} (made from: {single_line(name)})"
        before = [*body.before[:-1], note, body.before[-1]]
        lines = text_body(parts, style)
    else:
        end = next(n for n, line in enumerate(body.before[1:], 1) if line.rstrip() in _HEADER_END)
        kept = [line for line in body.before[:end] if not line.startswith(_OWN_KEYS)]
        own = [
            f'text_style: "{CLEAN}"',
            f"converted_from: {json.dumps(name, ensure_ascii=False)}",
        ]
        before = [*kept, *own, *body.before[end:]]
        lines = markdown_body(parts, style)
    whole = [*before, "", *lines, *body.after]
    return "\n".join(whole).rstrip("\n") + "\n"


_HEADER_END = {"---", "..."}
_OWN_KEYS = ("text_style:", "converted_from:")


def _regrouped(section: Section) -> Section:
    lines = [Segment(paragraph.start, paragraph.text) for paragraph in section.paragraphs]
    (new,) = sections(lines) or (section,)
    return replace(section, paragraphs=new.paragraphs)
