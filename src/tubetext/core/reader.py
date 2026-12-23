"""Read files that TubeText saved earlier, also after the user edited them by hand."""

import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from tubetext.core.files import UNKNOWN_LANGUAGE, file_language, parse_name
from tubetext.core.formatters import HEADING, TEXT_RULE, unescape_markdown
from tubetext.core.languages import ENGLISH_NAME
from tubetext.core.models import Chapter, Paragraph, Section
from tubetext.core.urls import LinkError, is_video_id, parse_video_id

READABLE = frozenset({".md", ".txt"})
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
_NEVER = re.compile(r"(?!)")
_TEXT_CHAPTER = re.compile(r"=== (.*) ===")


@dataclass(frozen=True)
class Body:
    """A saved file, split into its text and the lines before and after it.

    ``after`` holds what the user wrote under a heading of their own below the text.
    """

    before: tuple[str, ...]
    sections: tuple[Section, ...]
    after: tuple[str, ...]
    timestamps: bool
    hours: bool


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

    Lines the user wrote between the paragraphs are read as text too, so nothing is lost.
    """
    lines = content.removeprefix("\ufeff").splitlines()
    is_text = bool(lines) and lines[0].startswith("Title: ")
    first = next(
        (
            n
            for n, line in enumerate(lines, 1)
            if line.rstrip() == (TEXT_RULE if is_text else HEADING)
        ),
        None,
    )
    if first is None:
        return None
    end = len(lines)
    if not is_text:
        end = next((n for n in range(first, end) if _OTHER_PART.match(lines[n])), end)
    chapter_line = _TEXT_CHAPTER if is_text else _CHAPTER
    if is_text and not any(line.startswith("Style: ") for line in lines[:first]):
        chapter_line = _NEVER  # such a line is something that was said
    found: list[Section] = []
    chapter: Chapter | None = None
    paragraphs: list[Paragraph] = []
    stamped = hours = False
    start = 0.0
    for line in map(str.strip, lines[first:end]):
        title = chapter_line.fullmatch(line)
        stamp = _STAMP.fullmatch(line)
        if title:
            if paragraphs or chapter:
                found.append(Section(chapter, tuple(paragraphs)))
            chapter, paragraphs = Chapter(start, _plain(title[1], is_text)), []
            continue
        if stamp:
            stamped, hours = True, hours or stamp[1] is not None
            start = float(stamp[4] or _seconds(stamp))
            line = stamp[5] or ""  # noqa: PLW2901 - the rest of the line
        if line:
            paragraphs.append(Paragraph(start, _plain(line, is_text)))
    if paragraphs or chapter:
        found.append(Section(chapter, tuple(paragraphs)))
    return Body(tuple(lines[:first]), tuple(found), tuple(lines[end:]), stamped, hours)


def _plain(line: str, is_text: bool) -> str:
    return line if is_text else unescape_markdown(line)


def _seconds(stamp: re.Match[str]) -> int:
    return int(stamp[1] or 0) * 3600 + int(stamp[2]) * 60 + int(stamp[3])


def _front_matter(lines: list[str]) -> Header | None:
    header: Header = {}
    for line in lines:
        if line.rstrip() in {"---", "..."}:
            return header
        match = _KEY.fullmatch(line.rstrip())
        if match and match[1] not in header:
            header[match[1]] = _value(match[2] or "")
    return None  # the front matter never ends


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
    name = (header.get("language_name") or "").split(" (")[0]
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
    if start.startswith("Title: "):  # read_header found the line under a text header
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
