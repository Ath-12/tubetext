"""Read files that TubeText saved earlier, also after the user edited them by hand."""

import json
import os
import re
from collections.abc import Container, Iterable, Iterator
from dataclasses import dataclass
from itertools import takewhile
from pathlib import Path

from tubetext.core.clean import sections
from tubetext.core.files import UNKNOWN_LANGUAGE, file_language, parse_name
from tubetext.core.formatters import (
    HEADING,
    JSON_LINE,
    TEXT_RULE,
    escape_markdown,
    unescape_markdown,
)
from tubetext.core.languages import ENGLISH_NAME
from tubetext.core.models import Chapter, Paragraph, Section, Segment
from tubetext.core.subtitles import (
    JSON_KIND,
    json_chapters,
    json_segments,
    read_cues,
    read_json,
    source_of,
)
from tubetext.core.urls import LinkError, canonical_url, is_video_id, parse_video_id

READABLE = frozenset({".md", ".txt", ".srt", ".vtt", ".json"})
MAX_FILE_BYTES = 50_000_000
HEADER_CHARACTERS = 16_000
DEMO_FOLDER = "_demo"
_JUNCTION = 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT

# "Title [ID].old.md" may be somebody's own note. If the last part isn't a common language
# code such as "hi", "pt-BR" or "zh-Hans", the content decides.
_LANGUAGES = (
    "aa|ab|af|ak|am|an|ar|as|ay|az|ba|be|bg|bn|bo|br|bs|ca|co|cs|cy|da|de|dz|ee|el|en|eo|es|et"
    "|eu|fa|fi|fo|fr|fy|ga|gd|gl|gn|gu|ha|he|hi|hr|ht|hu|hy|ia|id|ig|is|it|iu|iw|ja|jv|ka|kk|kl"
    "|km|kn|ko|ks|ku|ky|la|lb|lg|ln|lo|lt|lv|mg|mi|mk|ml|mn|mr|ms|mt|my|ne|nl|no|ny|oc|om|or|pa"
    "|pl|ps|pt|qu|rm|rn|ro|ru|rw|sa|sd|sg|si|sk|sl|sm|sn|so|sq|sr|ss|st|su|sv|sw|ta|te|tg|th|ti"
    "|tk|tn|to|tr|ts|tt|ug|uk|ur|uz|vi|vo|wo|xh|yi|yo|zh|zu"
)
_LANGUAGE_CODE = re.compile(
    rf"(?:{_LANGUAGES})(?:-[A-Z][a-z]{{3}})?(?:-(?:[A-Z]{{2}}|[0-9]{{3}}))?"
)
_KEY = re.compile(r"([A-Za-z_][\w-]*):(?:\s+(.*))?")
_TEXT_KEYS = {
    "Title": "title",
    "Channel": "channel",
    "Video": "video_url",
    "Playlist": "playlist",
    "Language": "language_name",
    "Style": "text_style",
}

Header = dict[str, str | None]

_STAMP = re.compile(
    r"\[(?:(\d{1,3}):)?(\d{1,3}):(\d{2})\](?:\([^()\s]*[?&]t=(\d{1,7})s?\))?(?:\s+(.*))?"
)
_OTHER_PART = re.compile(r"#{1,2}\s")
_CHAPTER = re.compile(r"#{3,6}\s+(.*)")
_MADE_FROM = re.compile(r"\(made from: (.*)\)")
_FENCE = re.compile(r"\s{0,3}(`{3,}|~{3,})")
_CLEAN_STYLE = re.compile(r'(?:Style: |text_style:\s*["\']?)clean')
_LINE_BREAK = re.compile(r"\r\n|\r|\n")
FRONT_MATTER_END = frozenset({"---", "..."})
_TEXT_CHAPTER = re.compile(r"=== (.*) ===")


@dataclass(frozen=True)
class Kept:
    """Lines in the text that TubeText didn't write like this, so the user did."""

    start: float
    lines: tuple[str, ...]


@dataclass(frozen=True)
class Body:
    """A saved file, split into its text and the lines before and after it.

    ``after`` holds what the user wrote under a heading of their own below the text.
    """

    before: tuple[str, ...]
    blocks: tuple[Paragraph | Chapter | Kept, ...]
    after: tuple[str, ...]
    timestamps: bool
    hours: bool
    is_text: bool

    @property
    def sections(self) -> tuple[Section, ...]:
        """Everything as text. What the user wrote in between counts too."""
        found: list[Section] = []
        chapter: Chapter | None = None
        paragraphs: list[Paragraph] = []
        for block in _as_text(self.blocks, is_text=self.is_text):
            if isinstance(block, Paragraph):
                paragraphs.append(block)
                continue
            if paragraphs or chapter:
                found.append(Section(chapter, tuple(paragraphs)))
            chapter, paragraphs = block, []
        if paragraphs or chapter:
            found.append(Section(chapter, tuple(paragraphs)))
        return tuple(found)


@dataclass(frozen=True)
class SavedFile:
    """One transcript on disk."""

    video_id: str
    language: str
    path: Path
    is_clean_copy: bool = False


def read_header(content: str) -> Header | None:
    """Return the values at the top of a saved file, or None if it isn't one of ours.

    Other programs may have rewritten the front matter: other quotes, another order,
    more keys, Windows line endings. Everything that can still be read is returned.
    """
    lines = content.removeprefix("\ufeff").splitlines()
    if lines and lines[0].rstrip() == "---":
        header = _front_matter(lines[1:])
    elif lines and lines[0].startswith("Title: ") and TEXT_RULE in lines:
        header = _text_header(lines[: lines.index(TEXT_RULE)])
    elif lines and lines[0] == "WEBVTT" and "NOTE" in lines:
        header = _text_header(list(takewhile(str.strip, lines[lines.index("NOTE") + 1 :])))
    elif lines and lines[0].rstrip() == "{":
        header = _json_header(lines[1:])
    else:
        return None
    if header is None:
        return None
    if not is_video_id(header.get("video_id") or ""):
        try:
            header["video_id"] = parse_video_id(header.get("video_url") or "")
        except LinkError:
            return None
    return header


def read_body(content: str) -> Body | None:
    """Read the text of a saved file, or return None if it can't be found.

    Paragraphs are only what TubeText wrote and nobody changed. All other lines are kept
    as they are, in their place.
    """
    lines = _LINE_BREAK.split(content.removeprefix("\ufeff"))
    is_text = lines[0].startswith("Title: ")
    first = _find(lines, {TEXT_RULE}) if is_text else _after_front_matter(lines)
    if first is None:
        return None
    end = len(lines) if is_text else _user_part(lines, first)
    has_chapters = any(_CLEAN_STYLE.match(line) for line in lines[:first])
    groups = list(_groups(lines[first:end], fences=not is_text))
    stamps = [_stamp(group[0], is_text=is_text) for group in groups]
    # A text file doesn't say whether it has timestamps, and "[12:34]" can be spoken text.
    stamped = 2 * sum(map(bool, stamps)) >= max(len(stamps), 1) if is_text else any(stamps)
    blocks: list[Paragraph | Chapter | Kept] = []
    start = 0.0
    for group in groups:
        found = _own_blocks(group, start, stamped=stamped, chapters=has_chapters, is_text=is_text)
        blocks += found or [Kept(start, tuple(group))]
        start = max(start, *(b.start for b in found)) if found else start
    hours = stamped and any(stamp is not None and stamp[1] is not None for stamp in stamps)
    return Body(tuple(lines[:first]), tuple(blocks), tuple(lines[end:]), stamped, hours, is_text)


def _find(lines: list[str], wanted: Container[str], first: int = 0) -> int | None:
    """Return the number of the line after the first one that is wanted."""
    places = (n for n, line in enumerate(lines[first:], first + 1) if line.rstrip() in wanted)
    return next(places, None)


def _after_front_matter(lines: list[str]) -> int | None:
    end = _find(lines, FRONT_MATTER_END, 1)
    return None if end is None else _find(lines, {HEADING}, end)


def _user_part(lines: list[str], first: int) -> int:
    """Return where the first big heading of the user is, but not one inside a code block."""
    position = first
    while position < len(lines):
        if _OTHER_PART.match(lines[position]):
            return position
        position = _fence_end(lines, position) or position + 1
    return position


def _fence_end(lines: list[str], position: int) -> int | None:
    """Return the line after a code block that starts here, or None if none does."""
    fence = _FENCE.match(lines[position])
    if fence is None:
        return None
    closed = re.compile(rf"\s*{re.escape(fence[1])}{re.escape(fence[1][0])}*\s*")
    ends = (n for n in range(position + 1, len(lines)) if closed.fullmatch(lines[n]))
    return next((n + 1 for n in ends), None)


def _groups(lines: list[str], *, fences: bool) -> Iterator[list[str]]:
    """Yield the lines between empty lines. A code block is never cut."""
    group: list[str] = []
    position = 0
    while position < len(lines):
        end = (_fence_end(lines, position) if fences else None) or position + 1
        if end == position + 1 and not lines[position].strip():
            if group:
                yield group
            group = []
        else:
            group += lines[position:end]
        position = end
    if group:
        yield group


def _own_blocks(
    group: list[str], start: float, *, stamped: bool, chapters: bool, is_text: bool
) -> list[Paragraph | Chapter]:
    """Read lines that TubeText wrote. Returns nothing if one of them isn't."""
    found: list[Paragraph | Chapter] = []
    for line in map(str.rstrip, group):
        title = (_TEXT_CHAPTER if is_text else _CHAPTER).fullmatch(line) if chapters else None
        stamp = _stamp(line, is_text=is_text) if stamped else None
        text = title[1] if title else stamp[5] or "" if stamp else line
        if title:
            found.append(Chapter(start, _plain(text, is_text)))
        elif text and (stamp or not stamped):
            start = float(stamp[4] or _seconds(stamp)) if stamp else start
            found.append(Paragraph(start, _plain(text, is_text)))
        else:
            return []
        if not is_text and escape_markdown(_plain(text, is_text)) != text:
            return []  # with a link or a list, for example
    # Without times, only a line on its own is certainly a paragraph of ours.
    return found if stamped or len(found) == 1 else []


def _stamp(line: str, *, is_text: bool) -> re.Match[str] | None:
    stamp = _STAMP.fullmatch(line.strip())
    return stamp if stamp is None or is_text or stamp[4] is not None else None


def _as_text(
    blocks: Iterable[Paragraph | Chapter | Kept], *, is_text: bool
) -> Iterator[Paragraph | Chapter]:
    for block in blocks:
        if not isinstance(block, Kept):
            yield block
            continue
        start = block.start
        for line in map(str.strip, block.lines):
            heading = None if is_text else _CHAPTER.fullmatch(line)
            if heading:
                yield Chapter(start, _plain(heading[1], is_text))
                continue
            stamp = _stamp(line, is_text=is_text)
            if stamp and not is_text:
                start = float(stamp[4])
            text = (stamp[5] or "") if stamp and not is_text else line
            if text:
                yield Paragraph(start, _plain(text, is_text))


def _plain(line: str, is_text: bool) -> str:
    return line if is_text else unescape_markdown(line)


def _seconds(stamp: re.Match[str]) -> int:
    return int(stamp[1] or 0) * 3600 + int(stamp[2]) * 60 + int(stamp[3])


def _front_matter(lines: list[str]) -> Header | None:
    header: Header = {}
    for line in lines:
        if line.rstrip() in FRONT_MATTER_END:
            return header
        match = _KEY.fullmatch(line.rstrip())
        if match and match[1] not in header:
            header[match[1]] = _value(match[2] or "")
    return None  # the front matter never ends


def _json_header(lines: list[str]) -> Header | None:
    """Read the values at the top of a JSON transcript, also if the end is cut off."""
    found = (JSON_LINE.fullmatch(line.rstrip()) for line in lines)
    header = {match[1]: _value(match[2]) for match in found if match}
    return header if header.get("kind") == JSON_KIND else None


def _value(text: str) -> str | None:
    """Read one YAML value, as TubeText or a notes program writes it."""
    text = text.strip()
    if text in {"", "null", "~"}:
        return None
    if text.startswith('"'):
        try:
            value = json.loads(text)
        except ValueError:
            return text.strip('"')
        return str(value)
    if len(text) > 1 and text[0] == text[-1] == "'":
        return text[1:-1].replace("''", "'")
    return text


def _text_header(lines: list[str]) -> Header:
    header: Header = {}
    for line in lines:
        name, _colon, value = line.partition(": ")
        key = _TEXT_KEYS.get(name)
        if key is not None and key not in header:
            header[key] = value.strip() or None
    name, _bracket, note = (header.get("language_name") or "").partition(" (")
    header["language_note"] = note.removesuffix(")") or None
    header["language_name"] = name or None
    header["language"] = "en" if name.startswith(ENGLISH_NAME) else None
    if made := _MADE_FROM.search(header.get("text_style") or ""):
        header["converted_from"] = made[1]
    return header


def saved_files(root: Path) -> Iterator[Path]:
    """Find files that may be transcripts, in all subfolders. Links are not followed."""
    for folder, names, files in os.walk(root):
        names[:] = sorted(
            name
            for name in names
            if name != DEMO_FOLDER and not name.startswith(".") and not _is_link(Path(folder, name))
        )
        for name in sorted(files):
            path = Path(folder, name)
            if path.suffix.lower() in READABLE and not path.is_symlink():
                yield path


def _is_link(path: Path) -> bool:
    """Tell links and Windows junctions, which could lead out of the folder or in a circle."""
    try:
        status = os.lstat(path)
    except OSError:
        return True
    return path.is_symlink() or getattr(status, "st_reparse_tag", 0) == _JUNCTION


def identify(path: Path) -> SavedFile | None:
    """Say which video and language a file belongs to: by its name, else by its header."""
    parts = parse_name(path.name)
    if parts is not None and _LANGUAGE_CODE.fullmatch(parts.language):
        return SavedFile(parts.video_id, parts.language, path, parts.is_clean_copy)
    try:
        with path.open(encoding="utf-8-sig") as stream:
            start = stream.read(HEADER_CHARACTERS)
    except (OSError, UnicodeError):
        return None
    header = read_header(start)
    if header is None or not _is_transcript(header, start):
        return None
    language = header.get("language") or header.get("language_code") or UNKNOWN_LANGUAGE
    is_copy = "converted_from" in header
    return SavedFile(header["video_id"] or "", file_language(language), path, is_copy)


def _is_transcript(header: Header, start: str) -> bool:
    """Tell a renamed transcript from a note about a video with a similar header."""
    if header.get("kind") == JSON_KIND:
        return True
    if start.startswith(("Title: ", "WEBVTT")):  # read_header found the end of the header
        return any(
            line.startswith("Fetched: ") and " by tubetext" in line for line in start.splitlines()
        )
    source = header.get("transcript_source")
    by_us = (header.get("tool") or "").startswith("tubetext")
    has_heading = any(line.rstrip() == HEADING for line in start.splitlines())
    return bool(source and by_us) or (bool(source or by_us) and has_heading)


def find_videos(root: Path) -> dict[str, dict[str, Path]]:
    """Return every saved video below ``root``: video ID, then language, then file.

    A clean copy only counts if the file it was made from is gone.
    """
    videos: dict[str, dict[str, Path]] = {}
    files = [found for path in saved_files(root) if (found := identify(path)) is not None]
    for found in sorted(files, key=lambda found: found.is_clean_copy):
        videos.setdefault(found.video_id, {}).setdefault(found.language, found.path)
    return videos


@dataclass(frozen=True)
class SavedText:
    """A saved file, read whole: what is known about it, its lines and its paragraphs."""

    header: Header
    segments: tuple[Segment, ...]
    sections: tuple[Section, ...]
    timestamps: bool


def read_saved(path: Path) -> SavedText | None:
    """Read a transcript of any format, or return None if it isn't one of ours.

    Raises OSError if the file can't be read.
    """
    if path.stat().st_size > MAX_FILE_BYTES:
        return None
    try:
        content = path.read_text("utf-8-sig")
    except UnicodeError:
        return None
    kind = path.suffix.lower()
    header = _srt_header(content, path) if kind == ".srt" else read_header(content)
    if header is None or not (kind == ".srt" or _is_transcript(header, content)):
        return None
    name = parse_name(path.name)
    if name is not None and not header.get("language"):
        header["language"] = name.language
    if kind in {".md", ".txt"}:
        body = read_body(content)
        if body is None:
            return None
        lines = [Segment(p.start, p.text) for part in body.sections for p in part.paragraphs]
        return SavedText(header, tuple(lines), body.sections, body.timestamps)
    chapters: list[Chapter] = []
    if kind == ".json":
        data = read_json(content) or {}
        lines, chapters = json_segments(data), json_chapters(data)
    else:
        lines = read_cues(content)
    return SavedText(header, tuple(lines), tuple(sections(lines, chapters)), timestamps=True)


def _srt_header(content: str, path: Path) -> Header | None:
    """SRT has no header: the last cue has the link, the file name the rest."""
    try:
        video_id = parse_video_id(source_of(content) or "")
    except LinkError:
        return None
    title = path.stem.partition(f" [{video_id}]")[0]
    return {"title": title, "video_id": video_id, "video_url": canonical_url(video_id)}
