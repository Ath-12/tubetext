"""Render transcripts as Markdown or plain text.

Titles, channel names and captions are untrusted: everything is cleaned and
escaped here so it can't create front matter, headings, HTML or images (S5).
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from urllib.parse import quote, urlsplit

from tubetext import __version__
from tubetext.core.clean import clean_lines, sections
from tubetext.core.languages import short_code
from tubetext.core.models import (
    UNKNOWN,
    PlaylistPlace,
    Section,
    Segment,
    Source,
    Transcript,
    VideoMeta,
)
from tubetext.core.subtitles import SRT_EDGE, json_values, render_json, render_srt, render_vtt
from tubetext.core.text import clean_text, paragraphs, single_line, strip_controls
from tubetext.core.urls import moment_link, page_link, playlist_url

FORMATS = ("md", "txt", "srt", "vtt", "json")
STANDARD, CLEAN = "standard", "clean"
SPEECH_NOTE = "speech recognition on this computer, may have mistakes"
STYLES = (STANDARD, CLEAN)
SIDE_BY_SIDE = "side-by-side"  # not a style to choose, but a file of its own
TOOL = f"tubetext {__version__}"
TEXT_RULE = "-" * 40
HEADING = "## Transcript"

_LINE_START = re.compile(r"^([#>\-+*=~|_`\[])")
_NUMBERED = re.compile(r"^(\d+)([.)])")
_ESCAPED_START = re.compile(r"^\\([#>\-+*=~|_`\[])")
_ESCAPED_NUMBER = re.compile(r"^(\d+)\\([.)])")
_YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com"}


@dataclass(frozen=True)
class Document:
    """Everything needed to render one output file."""

    meta: VideoMeta
    transcript: Transcript
    companion: str | None
    fetched_at: datetime
    timestamps: bool = True
    paragraph_seconds: int = 30
    playlist: PlaylistPlace | None = None
    style: str = STANDARD


def render(document: Document, file_format: str) -> bytes:
    """Return the file content. Text files get a BOM so old Notepad shows Hindi."""
    if file_format == "md":
        return render_markdown(document).encode("utf-8")
    if file_format == "txt":
        return render_text(document).encode("utf-8-sig")
    segments, meta = lines_of(document), document.meta
    if file_format == "srt":
        return render_srt(segments, _srt_notes(document)).encode("utf-8")
    if file_format == "vtt":
        language = single_line(document.transcript.language)
        return render_vtt(segments, language, _text_header(document)).encode("utf-8")
    if file_format == "json":
        chapters = [(chapter.start, single_line(chapter.title)) for chapter in meta.chapters]
        return render_json(header_values(document), chapters, segments).encode("utf-8")
    raise ValueError(f"unknown format: {file_format}")


def lines_of(document: Document) -> list[Segment]:
    """Return the caption lines without paragraphs, tidied. In clean style nothing is doubled."""
    segments = document.transcript.segments
    if document.style == CLEAN:
        return clean_lines(segments)
    tidy = (replace(segment, text=clean_text(segment.text)) for segment in segments)
    return [segment for segment in tidy if segment.text]


def render_markdown(document: Document) -> str:
    """Return the Markdown file as text."""
    meta, transcript = document.meta, document.transcript
    lines = [
        front_matter(header_values(document)),
        "",
        f"# {escape_markdown(_title(meta))}",
        "",
        *_markdown_source(meta),
        f"{_uploaded(meta, '**Uploaded:** ', ' · ')}**Length:** {_length(meta)} · "
        f"**Language:** {escape_markdown(_language_label(transcript))}",
        "",
    ]
    if transcript.translated_from is not None:
        original = f" The original is in {_code(document.companion)}." if document.companion else ""
        lines += [
            f"> Note: {escape_markdown(_what_this_is(transcript))}{original} "
            "Where meaning differs, trust the original.",
            "",
        ]
    lines += [HEADING, ""]
    lines += markdown_body(document_sections(document), _body_style(document))
    return "\n".join(lines).rstrip("\n") + "\n"


def render_text(document: Document) -> str:
    """Return the plain text file as text."""
    lines = [*_text_header(document), TEXT_RULE, ""]
    lines += text_body(document_sections(document), _body_style(document))
    return "\n".join(lines).rstrip("\n") + "\n"


def _markdown_source(meta: VideoMeta) -> list[str]:
    if meta.recording is not None:
        return [f"**Recording:** {_code(single_line(meta.recording))}"]
    return [f"**Channel:** {_channel_link(meta)}", f"**Video:** {page_link(meta.video_id)}"]


def _text_source(meta: VideoMeta) -> list[str]:
    if meta.recording is not None:
        return [f"Recording: {single_line(meta.recording)} [{meta.video_id}]"]
    channel = single_line(meta.channel or UNKNOWN)
    channel_url = safe_channel_url(meta.channel_url)
    return [
        f"Channel: {channel} ({channel_url})" if channel_url else f"Channel: {channel}",
        f"Video: {page_link(meta.video_id)}",
    ]


def _uploaded(meta: VideoMeta, before: str, after: str) -> str:
    """Nobody uploaded a recording."""
    return "" if meta.recording is not None else f"{before}{meta.upload_date or UNKNOWN}{after}"


def _srt_notes(document: Document) -> list[str]:
    video_id = document.meta.video_id
    return [
        f"Source: {page_link(video_id) or f'recording {video_id}'}",
        f"Language: {_language_label(document.transcript)}",
        *_playlist_line(document.playlist),
        *([f"Companion file: {document.companion}"] if document.companion else []),
    ]


def _text_header(document: Document) -> list[str]:
    meta, transcript = document.meta, document.transcript
    lines = [
        f"Title: {_title(meta)}",
        *_text_source(meta),
        *_playlist_line(document.playlist),
        f"{_uploaded(meta, 'Uploaded: ', '   ')}Length: {_length(meta)}",
        f"Language: {_language_label(transcript)}",
        *([f"Style: {document.style}"] if document.style != STANDARD else []),
        f"Fetched: {document.fetched_at:%Y-%m-%d %H:%M} by {TOOL}",
    ]
    if transcript.translated_from is not None:
        original = f" The original is in: {document.companion}." if document.companion else ""
        trust = "Where meaning differs, trust the original."
        lines.append(f"Note: {_what_this_is(transcript)}{original} {trust}")
    elif document.companion:
        lines.append(f"Companion file: {document.companion}")
    return lines


@dataclass(frozen=True)
class BodyStyle:
    """How to write the text itself."""

    video_id: str
    timestamps: bool
    hours: bool
    short_links: bool = False  # youtu.be instead of the full address


def _body_style(document: Document) -> BodyStyle:
    return BodyStyle(
        document.meta.video_id, document.timestamps, _needs_hours(document), document.style == CLEAN
    )


def document_sections(document: Document) -> list[Section]:
    """Return the text of a document in the chosen style."""
    segments = document.transcript.segments
    if document.style == CLEAN:
        return sections(clean_lines(segments), document.meta.chapters)
    return [Section(None, tuple(paragraphs(segments, document.paragraph_seconds)))]


def markdown_body(parts: Sequence[Section], style: BodyStyle) -> list[str]:
    """Return the lines of the text: chapter headings, and paragraphs with a link in time."""
    lines: list[str] = []
    for part in parts:
        if part.chapter is not None:
            lines += [f"### {escape_markdown(single_line(part.chapter.title))}", ""]
        for paragraph in part.paragraphs:
            text = escape_markdown(paragraph.text)
            if style.timestamps:
                seconds = int(paragraph.start)
                link = moment_link(style.video_id, seconds, short=style.short_links)
                target = f"({link})" if link else ""
                text = f"[{timestamp(seconds, style.hours)}]{target} {text}"
            lines += [text, ""]
    return lines


def text_body(parts: Sequence[Section], style: BodyStyle) -> list[str]:
    """Return the lines of the text for a plain text file."""
    lines: list[str] = []
    for part in parts:
        if part.chapter is not None:
            lines += [f"=== {single_line(part.chapter.title)} ===", ""]
        for paragraph in part.paragraphs:
            stamp = timestamp(int(paragraph.start), style.hours)
            lines += [f"[{stamp}] {paragraph.text}" if style.timestamps else paragraph.text, ""]
    return lines


def _header_lines(content: str) -> tuple[bool, list[str]] | None:
    """Return the lines at the top of a saved file, and whether they are ``key: "value"``."""
    lines = content.split("\n")
    if lines[0] == "---" and "---" in lines[1:]:
        return True, lines[1 : lines.index("---", 1)]
    if content.lstrip().startswith("{"):
        return True, [f"{key}: {value}" for key, value in json_values(content).items()]
    if lines[0].startswith("Title: ") and TEXT_RULE in lines:
        return False, lines[: lines.index(TEXT_RULE)]
    if lines[0] == "WEBVTT" and "NOTE" in lines:
        return False, content.partition("\nNOTE\n")[2].partition("\n\n")[0].split("\n")
    return (False, lines[1:]) if lines[0] == SRT_EDGE else None


def names_companion(content: str) -> bool | None:
    """Tell from what a saved file says about itself whether it belongs to a pair.

    Returns None if that is unclear. ``content`` is what ``files.read_edge`` returns.
    """
    header = _header_lines(content)
    if header is None:
        return None
    is_data, lines = header
    if not is_data:
        return any(line.startswith(("Companion file: ", "Note: ")) for line in lines)
    for key in ("companion_file", "translated_from"):  # a notes program may have removed one
        found = next((line for line in lines if line.startswith(f"{key}:")), None)
        if found is not None:
            return re.fullmatch(rf"{key}:\s*(null|Null|NULL|~|\"\"|'')?\s*", found) is None
    return None


def playlist_of(content: str) -> str | None:
    """Return the ID of the playlist a saved file came from, or None."""
    header = _header_lines(content)
    if header is None:
        return None
    pattern = r"Playlist: .*\(https://www\.youtube\.com/playlist\?list=([\w-]+)\), video \d+"
    if header[0]:
        pattern = r'playlist_id: "?([\w-]+)"?\s*'
    found = (re.fullmatch(pattern, line) for line in header[1])
    return next((match[1] for match in found if match), None)


def escape_markdown(line: str) -> str:
    """Escape one line so it shows as plain words in Markdown."""
    line = line.replace("<", "&lt;").replace("![", "!\\[").replace("](", "]\\(")
    line = _NUMBERED.sub(r"\1\\\2", line)
    return _LINE_START.sub(r"\\\1", line)


def unescape_markdown(line: str) -> str:
    """Undo ``escape_markdown``."""
    line = _ESCAPED_START.sub(r"\1", line)
    line = _ESCAPED_NUMBER.sub(r"\1\2", line)
    return line.replace("]\\(", "](").replace("!\\[", "![").replace("&lt;", "<")


def timestamp(seconds: int, hours: bool) -> str:
    """Return ``mm:ss``, or ``h:mm:ss`` for long videos."""
    minutes, rest = divmod(seconds, 60)
    if not hours:
        return f"{minutes:02}:{rest:02}"
    hour, minutes = divmod(minutes, 60)
    return f"{hour}:{minutes:02}:{rest:02}"


def safe_channel_url(url: str | None) -> str | None:
    """Return a YouTube channel address, rebuilt, or None if it isn't one."""
    if not url:
        return None
    try:
        parts = urlsplit(url)
        host, path = parts.hostname or "", parts.path
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or host not in _YOUTUBE_HOSTS or len(path) < 2:
        return None
    return f"https://www.youtube.com{quote(strip_controls(path), safe='/@%-_.~')}"


def _title(meta: VideoMeta) -> str:
    return single_line(meta.title) or meta.video_id


def front_matter(values: Sequence[tuple[str, str | None]]) -> str:
    """Return YAML front matter. JSON strings are valid YAML, so no value can break out."""
    lines = [f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in values]
    return "\n".join(["---", *lines, "---"])


def header_values(document: Document) -> list[tuple[str, str | None]]:
    """Return what is known about a file, in the order of the front matter."""
    meta, transcript = document.meta, document.transcript
    return [
        ("title", _title(meta)),
        *_source_values(meta),
        ("duration", _length(meta)),
        *_playlist_values(document.playlist),
        ("language", single_line(short_code(transcript.language))),
        ("language_code", single_line(transcript.language)),
        ("language_name", single_line(transcript.language_name)),
        ("transcript_source", transcript.source.value),
        *([("speech_model", transcript.speech_model)] if transcript.speech_model else []),
        ("translated_from", transcript.translated_from),
        ("translated_by", _translated_by(transcript)),
        ("companion_file", document.companion),
        *([("text_style", document.style)] if document.style != STANDARD else []),
        ("fetched_at", document.fetched_at.isoformat(timespec="seconds")),
        ("tool", TOOL),
    ]


def _source_values(meta: VideoMeta) -> list[tuple[str, str | None]]:
    if meta.recording is not None:
        return [("recording_file", single_line(meta.recording)), ("recording_id", meta.video_id)]
    return [
        ("video_url", page_link(meta.video_id)),
        ("video_id", meta.video_id),
        ("channel", single_line(meta.channel or UNKNOWN)),
        ("channel_url", safe_channel_url(meta.channel_url)),
        ("upload_date", meta.upload_date or UNKNOWN),
    ]


def _playlist_values(place: PlaylistPlace | None) -> list[tuple[str, str | None]]:
    if place is None:
        return []
    return [
        ("playlist", single_line(place.title) or place.playlist_id),
        ("playlist_id", place.playlist_id),
        ("playlist_position", str(place.position)),
    ]


def _playlist_line(place: PlaylistPlace | None) -> list[str]:
    if place is None:
        return []
    title = single_line(place.title) or place.playlist_id
    return [f"Playlist: {title} ({playlist_url(place.playlist_id)}), video {place.position}"]


def _channel_link(meta: VideoMeta) -> str:
    name = single_line(meta.channel or UNKNOWN)
    url = safe_channel_url(meta.channel_url)
    if url is None:
        return escape_markdown(name)
    label = re.sub(r"([\\\[\]`])", r"\\\1", name).replace("<", "&lt;")
    return f"[{label}]({url})"


def _code(text: str) -> str:
    """Return text as inline code, even if it contains backticks."""
    fence = "`" * (max((len(run) for run in re.findall("`+", text)), default=0) + 1)
    space = " " if "`" in text else ""
    return f"{fence}{space}{text}{space}{fence}"


def _length(meta: VideoMeta) -> str:
    if meta.duration is None:
        return UNKNOWN
    return timestamp(meta.duration, meta.duration >= 3600)


def _needs_hours(document: Document) -> bool:
    last = max((segment.start for segment in document.transcript.segments), default=0.0)
    return max(document.meta.duration or 0, last) >= 3600


def _original_name(transcript: Transcript) -> str:
    return single_line(transcript.translated_from_name or transcript.translated_from or UNKNOWN)


def _translated_by(transcript: Transcript) -> str | None:
    """Who made the English text: "youtube", "google", or None for an original."""
    if transcript.source is Source.MACHINE_TRANSLATED:
        return "google"
    if transcript.source in {Source.YOUTUBE_TRANSLATED, Source.AUTO_DUBBED}:
        return "youtube"
    return None


def _what_this_is(transcript: Transcript) -> str:
    """Say in one sentence what a translated file is."""
    original = _original_name(transcript)
    if transcript.source is Source.AUTO_DUBBED:
        return (
            f"these are the automatic captions of YouTube's English auto-dub of the {original} "
            "video. YouTube translated the speech and generated a new voice, so this is a "
            "machine translation."
        )
    return f"this is an English translation of the {original} captions."


def _language_label(transcript: Transcript) -> str:
    notes = {
        Source.MANUAL: "manual captions",
        Source.AUTO: "auto-generated captions",
        Source.YOUTUBE_TRANSLATED: f"translated by YouTube from {_original_name(transcript)}",
        Source.AUTO_DUBBED: (
            f"captions of YouTube's auto-dub, translated from {_original_name(transcript)}"
        ),
        Source.MACHINE_TRANSLATED: (
            f"translated by Google Translate from {_original_name(transcript)}"
        ),
        Source.SPEECH: SPEECH_NOTE,
    }
    return f"{single_line(transcript.language_name)} ({notes[transcript.source]})"
