"""Read files that TubeText saved earlier, also after the user edited them by hand."""

import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from tubetext.core.files import UNKNOWN_LANGUAGE, file_language, parse_name
from tubetext.core.formatters import HEADING, TEXT_RULE
from tubetext.core.languages import ENGLISH_NAME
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
}

Header = dict[str, str | None]


@dataclass(frozen=True)
class SavedFile:
    """One transcript on disk."""

    video_id: str
    language: str
    path: Path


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
        return SavedFile(parts.video_id, parts.language, path)
    try:
        with path.open(encoding="utf-8-sig") as stream:
            start = stream.read(HEADER_CHARACTERS)
    except (OSError, UnicodeError):
        return None
    header = read_header(start)
    if header is None or not _is_transcript(header, start):
        return None
    language = header.get("language") or header.get("language_code") or UNKNOWN_LANGUAGE
    return SavedFile(header["video_id"] or "", file_language(language), path)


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
    """Return every saved video below ``root``: video ID, then language, then file."""
    videos: dict[str, dict[str, Path]] = {}
    for path in saved_files(root):
        found = identify(path)
        if found is not None:
            videos.setdefault(found.video_id, {}).setdefault(found.language, path)
    return videos
