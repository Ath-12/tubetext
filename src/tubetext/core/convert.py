"""Make clean copies of files that are saved already. Nothing is fetched, nothing replaced."""

import json
import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path

from tubetext.core.clean import sections
from tubetext.core.files import MAX_FILE_BYTES, FileSafetyError, parse_name, write_beside
from tubetext.core.formatters import (
    CLEAN,
    SIDE_BY_SIDE,
    BodyStyle,
    markdown_body,
    text_body,
)
from tubetext.core.models import Chapter, Paragraph, Section, Segment
from tubetext.core.reader import (
    FRONT_MATTER_END,
    Body,
    Kept,
    read_body,
    read_header,
    saved_files,
)
from tubetext.core.text import single_line

_log = logging.getLogger("tubetext.convert")
TAG = "clean"
NOT_OURS = "Not a transcript saved by TubeText."
ONLY_TEXT = "Only Markdown and text files have a clean style."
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
            yield _try_copy(path, another=another)
            continue
        for file in list(saved_files(path)):
            result = _try_copy(file, another=another)
            if result.reason not in {NOT_OURS, ONLY_TEXT}:
                yield result


def _try_copy(path: Path, *, another: bool) -> Converted:
    try:
        return clean_copy(path, another=another)
    except Exception:  # one odd file never stops the others
        _log.exception("a file can't be converted")
        return Converted(path, reason=NO_TEXT, failed=True)


def clean_copy(path: Path, *, another: bool = False) -> Converted:
    """Write a clean copy of one saved file next to it."""
    kind = path.suffix.lower()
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
    if header is None or header.get("text_style") == SIDE_BY_SIDE:
        return Converted(path, reason=ONLY_TEXT if kind == ".srt" else NOT_OURS)
    if kind in {".vtt", ".json"}:
        return Converted(path, reason=ONLY_TEXT)
    name = parse_name(path.name)
    if (header.get("text_style") or "").startswith(CLEAN) or (
        name is not None and name.is_clean_copy
    ):
        return Converted(path, reason=CLEAN_ALREADY)
    body = read_body(content)
    if body is None or not any(isinstance(block, Paragraph) for block in body.blocks):
        return Converted(path, reason=NO_TEXT, failed=True)
    text = _rebuild(body, header["video_id"] or "", path.name)
    try:
        data = text.encode("utf-8-sig" if body.is_text else "utf-8")
        target = path.with_name(f"{path.stem}.{TAG}{path.suffix}")
        copy = write_beside(target, data, another=another)
    except FileSafetyError as error:
        return Converted(path, reason=str(error), failed=True)
    return Converted(path, copy, "" if copy else HAS_COPY)


def _rebuild(body: Body, video_id: str, name: str) -> str:
    """Return the file with the same header and new paragraphs."""
    style = BodyStyle(video_id, body.timestamps, body.hours, short_links=True)
    if body.is_text:
        note = f"Style: {CLEAN} (made from: {single_line(name)})"
        before = [*body.before[:-1], note, body.before[-1]]
    else:
        end = next(
            n for n, line in enumerate(body.before[1:], 1) if line.rstrip() in FRONT_MATTER_END
        )
        kept = [line for line in body.before[:end] if not line.startswith(_OWN_KEYS)]
        own = [
            f'text_style: "{CLEAN}"',
            f"converted_from: {json.dumps(name, ensure_ascii=False)}",
        ]
        before = [*kept, *own, *body.before[end:]]
    write = text_body if body.is_text else markdown_body
    lines: list[str] = []
    for is_ours, blocks in groupby(body.blocks, lambda block: isinstance(block, Paragraph)):
        if is_ours:
            said = [Segment(b.start, b.text) for b in blocks if isinstance(b, Paragraph)]
            lines += write(sections(said), style)
        else:
            for block in blocks:
                if isinstance(block, Chapter):
                    lines += write([Section(block, ())], style)
                else:
                    lines += [*(block.lines if isinstance(block, Kept) else ()), ""]
    whole = [*before, "", *lines, *body.after]
    return "\n".join(whole).rstrip("\n") + "\n"


_OWN_KEYS = ("text_style:", "converted_from:")
