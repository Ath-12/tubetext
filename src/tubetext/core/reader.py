"""Read files that TubeText saved earlier, also after the user edited them by hand."""

import json
import os
import re
from collections.abc import Container, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import takewhile
from pathlib import Path

from tubetext.core.clean import sections
from tubetext.core.files import (
    MAX_FILE_BYTES,
    UNKNOWN_LANGUAGE,
    SavedName,
    file_language,
    made_here,
    parse_name,
    read_edge,
)
from tubetext.core.formatters import (
    CLEAN,
    HEADING,
    SPEECH_NOTE,
    TEXT_RULE,
    escape_markdown,
    unescape_markdown,
)
from tubetext.core.languages import ENGLISH_NAME
from tubetext.core.models import Chapter, Paragraph, Section, Segment, Source
from tubetext.core.subtitles import (
    JSON_KIND,
    SRT_EDGE,
    json_chapters,
    json_segments,
    json_values,
    read_cues,
    read_json,
)
from tubetext.core.text import single_line
from tubetext.core.urls import LinkError, is_recording_id, is_video_id, moment_link, parse_video_id

READABLE = frozenset({".md", ".txt", ".srt", ".vtt", ".json"})
_BY_RANK = (".md", ".txt", ".json", ".vtt", ".srt")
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
    "Source": "video_url",
    "Recording": "recording_file",
    "Playlist": "playlist",
    "Language": "language_name",
    "Style": "text_style",
}

Header = dict[str, str | None]

_STAMP = re.compile(r"\[(?:(\d{1,3}):)?(\d{1,3}):(\d{2})\](?:\(([^()\s]*)\))?(?:\s+(.*))?")
_OTHER_PART = re.compile(r"#{1,2}\s")
_CHAPTER = re.compile(r"#{3,6}\s+(.*)")
_MADE_FROM = re.compile(r"\(made from: (.*)\)")
_RECORDING = re.compile(r"(?:(.*) \[|recording )(rec-[0-9a-f]{12})\]?")  # text files and SRT
_FENCE = re.compile(r"\s{0,3}(`{3,}|~{3,})")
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
    link: str | None  # how links to a moment begin in Markdown; None in a text file

    @property
    def is_text(self) -> bool:
        """Tell a text file from a Markdown file."""
        return self.link is None

    @property
    def sections(self) -> tuple[Section, ...]:
        """Everything as text. What the user wrote in between counts too."""
        found: list[Section] = []
        chapter: Chapter | None = None
        paragraphs: list[Paragraph] = []

        def close() -> None:
            if chapter and paragraphs:  # the heading itself has no time in the file
                found.append(Section(Chapter(paragraphs[0].start, chapter.title), (*paragraphs,)))
            elif chapter or paragraphs:
                found.append(Section(chapter, (*paragraphs,)))

        for block in _as_text(self.blocks, self.link):
            if isinstance(block, Paragraph):
                paragraphs.append(block)
                continue
            close()
            chapter, paragraphs = block, []
        close()
        return tuple(found)


@dataclass(frozen=True)
class SavedFile:
    """One transcript on disk."""

    video_id: str
    language: str
    path: Path
    is_clean_copy: bool = False
    copy: int = 1

    @property
    def rank(self) -> tuple[bool, int, int]:
        """The best of several files of one video and language sorts first.

        The user may have worked on Markdown and text files, so they come first.
        """
        return self.is_clean_copy, _BY_RANK.index(self.path.suffix.lower()), self.copy


def read_header(content: str) -> Header | None:
    """Return the values at the top of a saved file, or None if it isn't one of ours.

    Other programs may have rewritten the front matter: other quotes, another order,
    more keys, Windows line endings. Everything that can still be read is returned.
    ``content`` can be the whole file or its ``read_edge``.
    """
    header = _any_header(content)
    if header is None:
        return None
    recording = header.get("recording_id") or ""
    if is_recording_id(recording):
        header["video_id"] = recording
    elif not is_video_id(header.get("video_id") or ""):
        try:
            header["video_id"] = parse_video_id(header.get("video_url") or "")
        except LinkError:
            return None
    return header


def names_recording(header: Header) -> bool:
    """Tell whether a header has any sign of the user's own recording. One is enough."""
    signs = ("recording_id", "recording_file", "speech_model")
    return (
        any(header.get(sign) for sign in signs)
        or header.get("transcript_source") == Source.SPEECH.value
        or header.get("language_note") == SPEECH_NOTE  # in text files
        or is_recording_id(header.get("video_id") or "")
    )


def is_surely_video(path: Path) -> bool:
    """Tell whether the header of a saved file is there and has no sign of a recording.

    Raises OSError or UnicodeError if it can't be read.
    """
    header = _any_header(read_edge(path))
    return header is not None and not names_recording(header)


def _any_header(content: str) -> Header | None:
    lines = content.removeprefix("\ufeff").splitlines()
    if lines and lines[0].rstrip() == "---":
        header = _front_matter(lines[1:])
    elif lines and lines[0].startswith("Title: ") and TEXT_RULE in lines:
        header = _text_header(lines[: lines.index(TEXT_RULE)])
    elif lines and lines[0] == "WEBVTT" and "NOTE" in lines:
        header = _text_header(list(takewhile(str.strip, lines[lines.index("NOTE") + 1 :])))
    elif content.lstrip("\ufeff \t\r\n").startswith("{"):
        header = _json_header(content)
    elif content.startswith(SRT_EDGE):
        header = _text_header(content.split("\n"))
    else:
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
    header = read_header(content) or {}
    fences = {} if is_text else _code_blocks(lines, first)
    end = len(lines) if is_text else _user_part(lines, first, fences)
    has_chapters = (header.get("text_style") or "").startswith(CLEAN)
    groups = list(_groups(lines, first, end, fences))
    link = None if is_text else _link_start(header.get("video_id") or "", short=has_chapters)
    stamps = [_stamp(group[0], link) for group in groups]
    if link is not None and not any(stamps):  # the user may have deleted the style
        other = _link_start(header.get("video_id") or "", short=not has_chapters)
        others = [_stamp(group[0], other) for group in groups]
        if 2 * sum(map(bool, others)) > len(others):
            link, stamps = other, others
    stamped = _has_timestamps(stamps) if is_text else any(stamps)
    blocks: list[Paragraph | Chapter | Kept] = []
    start = 0.0
    for group in groups:
        found = _own_blocks(group, start, link, stamped=stamped, chapters=has_chapters)
        blocks += found or [Kept(start, tuple(group))]
        start = max(start, *(b.start for b in found)) if found else start
    hours = stamped and any(stamp is not None and stamp[1] is not None for stamp in stamps)
    return Body(tuple(lines[:first]), tuple(blocks), tuple(lines[end:]), stamped, hours, link)


def _has_timestamps(stamps: Sequence[re.Match[str] | None]) -> bool:
    """A text file doesn't say whether it has timestamps, and "[12:34]" can be spoken text."""
    times = [_seconds(stamp) for stamp in stamps if stamp]
    if stamps and 2 * len(times) >= len(stamps):
        return True
    return len(times) > 1 and times == sorted(times) and times[0] < 60


def _find(lines: list[str], wanted: Container[str], first: int = 0) -> int | None:
    """Return the number of the line after the first one that is wanted."""
    places = (n for n, line in enumerate(lines[first:], first + 1) if line.rstrip() in wanted)
    return next(places, None)


def _after_front_matter(lines: list[str]) -> int | None:
    end = _find(lines, FRONT_MATTER_END, 1)
    return None if end is None else _find(lines, {HEADING}, end)


def _code_blocks(lines: list[str], first: int) -> dict[int, int]:
    """Return where every closed code block starts, and the line after its end."""
    found: dict[int, int] = {}
    never_closed: dict[str, int] = {}
    position = first
    while position < len(lines):
        fence = _FENCE.match(lines[position])
        position += 1
        if fence is None or len(fence[1]) >= never_closed.get(fence[1][0], len(fence[1]) + 1):
            continue
        closed = re.compile(rf"\s*{re.escape(fence[1])}{re.escape(fence[1][0])}*\s*")
        end = next((n for n in range(position, len(lines)) if closed.fullmatch(lines[n])), None)
        if end is None:
            never_closed[fence[1][0]] = len(fence[1])
        else:
            found[position - 1] = position = end + 1
    return found


def _user_part(lines: list[str], first: int, fences: Mapping[int, int]) -> int:
    """Return where the first big heading of the user is, but not one inside a code block."""
    position = first
    while position < len(lines) and not _OTHER_PART.match(lines[position]):
        position = fences.get(position, position + 1)
    return position


def _groups(
    lines: list[str], first: int, end: int, fences: Mapping[int, int]
) -> Iterator[list[str]]:
    """Yield the lines between empty lines. A code block is never cut."""
    group: list[str] = []
    position = first
    while position < end:
        following = fences.get(position, position + 1)
        if position not in fences and not lines[position].strip():
            if group:
                yield group
            group = []
        else:
            group += lines[position:following]
        position = following
    if group:
        yield group


def _own_blocks(
    group: list[str], start: float, link: str | None, *, stamped: bool, chapters: bool
) -> list[Paragraph | Chapter]:
    """Read lines that TubeText wrote. Returns nothing if one of them isn't."""
    is_text = link is None
    found: list[Paragraph | Chapter] = []
    for line in map(str.rstrip, group):
        title = (_TEXT_CHAPTER if is_text else _CHAPTER).fullmatch(line) if chapters else None
        stamp = _stamp(line, link) if stamped else None
        text = title[1] if title else stamp[5] or "" if stamp else line
        if title:
            found.append(Chapter(start, _plain(text, is_text)))
        elif text and (stamp or not stamped):
            start = float(_seconds(stamp)) if stamp else start
            found.append(Paragraph(start, _plain(text, is_text)))
        else:
            return []
        if not is_text and escape_markdown(_plain(text, is_text)) != text:
            return []  # with a link or a list, for example
    # Without times, only a line on its own is certainly a paragraph of ours.
    return found if stamped or len(found) == 1 else []


def _stamp(line: str, link: str | None) -> re.Match[str] | None:
    """Read the time at the start of a line. ``link`` is None in a text file.

    In Markdown it must be the link that TubeText writes: any other one is the user's.
    In the Markdown file of a recording, ``link`` is empty and no time has one.
    """
    stamp = _STAMP.fullmatch(line.strip())
    if stamp is None or not link:
        return None if stamp is None or stamp[4] else stamp
    return stamp if stamp[4] in {f"{link}{_seconds(stamp)}", f"{link}{_seconds(stamp)}s"} else None


def _link_start(video_id: str, *, short: bool) -> str:
    """Return the links of a file up to the number of seconds. Empty for a recording."""
    return (moment_link(video_id, 0, short=short) or "").removesuffix("s").removesuffix("0")


def _as_text(
    blocks: Iterable[Paragraph | Chapter | Kept], link: str | None
) -> Iterator[Paragraph | Chapter]:
    blocks = tuple(blocks)
    below: float | None = None  # the time of notes between a heading and its first paragraph
    for position, block in enumerate(blocks):
        if not isinstance(block, Kept):
            below = None
            if isinstance(block, Chapter):
                below = _first_time(blocks, position + 1, link)
            yield block
            continue
        is_text, start = link is None, block.start if below is None else below
        for line in map(str.strip, block.lines):
            heading = None if is_text else _CHAPTER.fullmatch(line)
            stamp = None if is_text else _stamp(line, link)
            if heading:
                yield Chapter(start, _plain(heading[1], is_text))
                continue
            if stamp:
                start = float(_seconds(stamp))
            text = (stamp[5] or "") if stamp else line
            if text:
                yield Paragraph(start, _plain(text, is_text))


def _first_time(
    blocks: Sequence[Paragraph | Chapter | Kept], place: int, link: str | None
) -> float | None:
    """Return the first time below a heading, also in a paragraph that the user edited."""
    for number in range(place, len(blocks)):
        block = blocks[number]
        if isinstance(block, Paragraph):
            return block.start
        if isinstance(block, Chapter):
            break
        for line in block.lines if link is not None else ():
            if stamp := _stamp(line.strip(), link):
                return float(_seconds(stamp))
    return None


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


def _json_header(content: str) -> Header | None:
    header = {key: _value(value) for key, value in json_values(content).items()}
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
        return str(value).encode("utf-8", "replace").decode("utf-8")  # half an emoji: "?"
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
    for key in ("recording_file", "video_url"):
        if recording := _RECORDING.fullmatch(header.get(key) or ""):
            header[key] = recording[1]
            header["recording_id"] = recording[2]
            break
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


def folders_in(folder: Path) -> list[Path]:
    """Return the folders directly inside a folder. Links are left out, hidden ones too."""
    try:
        return sorted(
            path
            for path in folder.iterdir()
            if path.is_dir()
            and path.name != DEMO_FOLDER
            and not path.name.startswith(".")
            and not _is_link(path)
        )
    except OSError:
        return []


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
    if (
        parts is not None
        and _LANGUAGE_CODE.fullmatch(parts.language)
        and _is_what_it_says(path, parts)
    ):
        return SavedFile(parts.video_id, parts.language, path, parts.is_clean_copy, parts.copy)
    try:
        start = read_edge(path)
    except (OSError, UnicodeError):
        return None
    header = read_header(start)
    if header is None or not _is_transcript(header, start):
        return None
    language = header.get("language") or header.get("language_code")
    if language is None and parts is not None:
        language = parts.language
    is_copy = "converted_from" in header
    return SavedFile(
        header["video_id"] or "",
        file_language(language or UNKNOWN_LANGUAGE),
        path,
        is_copy,
        parts.copy if parts else 1,
    )


def _is_what_it_says(path: Path, name: SavedName) -> bool:
    """Tell whether a file is ours and its name is right.

    A renamed recording can look like a video: "Interview [Anna-Miller].en.md". So the header
    has the last word on that.
    """
    if not made_here(path):
        return False
    if is_recording_id(name.video_id):
        return True
    try:
        return not names_recording(_any_header(read_edge(path)) or {})
    except (OSError, UnicodeError):
        return True  # in use right now; the name is all there is


def _is_transcript(header: Header, start: str) -> bool:
    """Tell a renamed transcript from a note about a video with a similar header."""
    if header.get("kind") == JSON_KIND or start.startswith(SRT_EDGE):
        return True
    if start.startswith(("Title: ", "WEBVTT")):  # read_header found the end of the header
        return any(
            line.startswith("Fetched: ") and " by tubetext" in line for line in start.splitlines()
        )
    source = header.get("transcript_source")
    by_us = (header.get("tool") or "").startswith("tubetext")
    has_heading = any(line.rstrip() == HEADING for line in start.splitlines())
    return bool(source and by_us) or (bool(source or by_us) and has_heading)


def find_saved(folder: Path, video_id: str, extension: str) -> dict[str, Path]:
    """Return the files already saved for a video, by language.

    The title is ignored, because it can change. Of several copies, the one
    with the lowest number counts, and a clean copy only if there is nothing else.
    """
    return _find_all_saved(folder, extension, video_id).get(video_id, {})


def find_all_saved(folder: Path, extension: str) -> dict[str, dict[str, Path]]:
    """Return the saved files of every video in a folder: video ID, then language."""
    return _find_all_saved(folder, extension, None)


def _find_all_saved(
    folder: Path, extension: str, video_id: str | None
) -> dict[str, dict[str, Path]]:
    found: dict[str, dict[str, tuple[tuple[bool, int], Path]]] = {}
    try:
        paths = sorted(path for path in folder.iterdir() if path.is_file())
    except OSError:
        return {}
    for path in paths:
        name = parse_name(path.name)
        if name is None or name.extension != extension or video_id not in {None, name.video_id}:
            continue
        files = found.setdefault(name.video_id, {})
        rank = (name.is_clean_copy, name.copy)
        better = name.language not in files or rank < files[name.language][0]
        if better and _is_what_it_says(path, name):
            files[name.language] = (rank, path)
    return {
        video_id: {language: path for language, (_rank, path) in files.items()}
        for video_id, files in found.items()
    }


def list_saved(root: Path) -> list[SavedFile]:
    """Return every saved transcript below ``root``, the best file of a video first."""
    found = (identify(path) for path in saved_files(root))
    return sorted((file for file in found if file is not None), key=lambda file: file.rank)


def find_videos(root: Path) -> dict[str, dict[str, Path]]:
    """Return every saved video below ``root``: video ID, then language, then file.

    A clean copy only counts if the file it was made from is gone.
    """
    videos: dict[str, dict[str, Path]] = {}
    for found in list_saved(root):
        videos.setdefault(found.video_id, {}).setdefault(found.language, found.path)
    return videos


def plain_name(value: str | None) -> str:
    """Return a channel or a playlist without the address that text files show after it."""
    return single_line(value or "").split(" (https://")[0]


def playlist_place(path: Path) -> tuple[str, int] | None:
    """Return the playlist (name and ID) and the position in it that a saved file names."""
    try:
        header = read_header(read_edge(path)) or {}
    except (OSError, UnicodeError):
        return None
    position = position_in(header)
    if position is None:
        return None
    playlist = header.get("playlist") or ""
    in_text = re.search(r"[?&]list=([\w-]+)", playlist)
    number = header.get("playlist_id") or (in_text[1] if in_text else "")
    return f"{plain_name(playlist)} {number}", position


def position_in(header: Header) -> int | None:
    """Return the position in the playlist that a header names."""
    found = re.fullmatch(r"(\d{1,6})", header.get("playlist_position") or "") or re.search(
        r"\), video (\d{1,6})$", header.get("playlist") or ""
    )
    return int(found[1]) if found else None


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
    edge = read_edge(path) if kind in {".srt", ".json"} else content
    header = read_header(edge)
    if header is None or not _is_transcript(header, edge):
        return None
    name = parse_name(path.name)
    if not header.get("title"):  # SRT
        header["title"] = path.stem.partition(f" [{header['video_id']}]")[0]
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
