"""Render transcripts as Markdown or plain text.

Titles, channel names and captions are untrusted: everything is cleaned and
escaped here so it can't create front matter, headings, HTML or images (S5).
"""

import html
import json
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote, urlsplit

from tubetext import __version__
from tubetext.core.languages import short_code
from tubetext.core.models import UNKNOWN, PlaylistPlace, Segment, Source, Transcript, VideoMeta
from tubetext.core.urls import canonical_url, playlist_url

FORMATS = ("md", "txt")
TOOL = f"tubetext {__version__}"
TEXT_RULE = "-" * 40
HEADING = "## Transcript"

_NOISE = re.compile(r"\[[^\[\]]*\]")
_BIDI_OVERRIDES = re.compile("[‪-‮⁦-⁩]")
_LINE_START = re.compile(r"^([#>\-+*=~|_`\[])")
_NUMBERED = re.compile(r"^(\d+)([.)])")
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


@dataclass(frozen=True)
class Paragraph:
    """About half a minute of text."""

    start: float
    text: str


def render(document: Document, file_format: str) -> bytes:
    """Return the file content. Text files get a BOM so old Notepad shows Hindi."""
    if file_format == "md":
        return render_markdown(document).encode("utf-8")
    if file_format == "txt":
        return render_text(document).encode("utf-8-sig")
    raise ValueError(f"unknown format: {file_format}")


def render_markdown(document: Document) -> str:
    """Return the Markdown file as text."""
    meta, transcript = document.meta, document.transcript
    url = canonical_url(meta.video_id)
    lines = [
        _front_matter(document),
        "",
        f"# {escape_markdown(_title(meta))}",
        "",
        f"**Channel:** {_channel_link(meta)}",
        f"**Video:** {url}",
        f"**Uploaded:** {meta.upload_date or UNKNOWN} · **Length:** {_length(meta)} · "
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
    hours = _needs_hours(document)
    for paragraph in paragraphs(transcript.segments, document.paragraph_seconds):
        text = escape_markdown(paragraph.text)
        if document.timestamps:
            seconds = int(paragraph.start)
            text = f"[{timestamp(seconds, hours)}]({url}&t={seconds}s) {text}"
        lines += [text, ""]
    return "\n".join(lines).rstrip("\n") + "\n"


def render_text(document: Document) -> str:
    """Return the plain text file as text."""
    meta, transcript = document.meta, document.transcript
    channel = single_line(meta.channel or UNKNOWN)
    channel_url = safe_channel_url(meta.channel_url)
    lines = [
        f"Title: {_title(meta)}",
        f"Channel: {channel} ({channel_url})" if channel_url else f"Channel: {channel}",
        f"Video: {canonical_url(meta.video_id)}",
        *_playlist_line(document.playlist),
        f"Uploaded: {meta.upload_date or UNKNOWN}   Length: {_length(meta)}",
        f"Language: {_language_label(transcript)}",
        f"Fetched: {document.fetched_at:%Y-%m-%d %H:%M} by {TOOL}",
    ]
    if transcript.translated_from is not None:
        original = f" The original is in: {document.companion}." if document.companion else ""
        trust = "Where meaning differs, trust the original."
        lines.append(f"Note: {_what_this_is(transcript)}{original} {trust}")
    elif document.companion:
        lines.append(f"Companion file: {document.companion}")
    lines += [TEXT_RULE, ""]
    hours = _needs_hours(document)
    for paragraph in paragraphs(transcript.segments, document.paragraph_seconds):
        prefix = f"[{timestamp(int(paragraph.start), hours)}] " if document.timestamps else ""
        lines += [prefix + paragraph.text, ""]
    return "\n".join(lines).rstrip("\n") + "\n"


def names_companion(content: str) -> bool | None:
    """Tell from a saved file whether it belongs to a pair; None if unclear."""
    lines = content.split("\n")
    if lines[0] == "---" and "---" in lines[1:]:
        header = lines[1 : lines.index("---", 1)]
        if "companion_file: null" in header:
            return False
        return True if any(line.startswith("companion_file: ") for line in header) else None
    if lines[0].startswith("Title: ") and TEXT_RULE in lines:
        header = lines[: lines.index(TEXT_RULE)]
        return any(line.startswith(("Companion file: ", "Note: ")) for line in header)
    return None


def playlist_of(content: str) -> str | None:
    """Return the ID of the playlist a saved file came from, or None."""
    lines = content.split("\n")
    if lines[0] == "---" and "---" in lines[1:]:
        header, pattern = lines[1 : lines.index("---", 1)], r'playlist_id: "?([\w-]+)"?\s*'
    elif lines[0].startswith("Title: ") and TEXT_RULE in lines:
        header = lines[: lines.index(TEXT_RULE)]
        pattern = r"Playlist: .*\(https://www\.youtube\.com/playlist\?list=([\w-]+)\), video \d+"
    else:
        return None
    found = (re.fullmatch(pattern, line) for line in header)
    return next((match[1] for match in found if match), None)


def paragraphs(segments: Sequence[Segment], seconds: int) -> list[Paragraph]:
    """Group segments; a new paragraph starts once ``seconds`` have passed."""
    result: list[Paragraph] = []
    words: list[str] = []
    start = 0.0
    for segment in segments:
        text = clean_text(segment.text)
        if not text:
            continue
        if words and segment.start - start >= seconds:
            result.append(Paragraph(start, " ".join(words)))
            words = []
        if not words:
            start = max(segment.start, 0.0)
        words.append(text)
    if words:
        result.append(Paragraph(start, " ".join(words)))
    return result


def clean_text(text: str) -> str:
    """Decode entities, drop whole-segment tags such as ``[Music]``, tidy white space."""
    cleaned = " ".join(strip_controls(html.unescape(text)).split())
    return "" if _NOISE.fullmatch(cleaned) else cleaned


def strip_controls(text: str) -> str:
    """Remove control characters and broken characters, but keep white space."""
    return "".join(
        char
        for char in text
        if char.isspace() or unicodedata.category(char) not in {"Cc", "Cs", "Cn"}
    )


def single_line(text: str) -> str:
    """Return text that is safe as a one-line value."""
    return " ".join(_BIDI_OVERRIDES.sub("", strip_controls(text)).split())


def escape_markdown(line: str) -> str:
    """Escape one line so it shows as plain words in Markdown."""
    line = line.replace("<", "&lt;").replace("![", "!\\[").replace("](", "]\\(")
    line = _NUMBERED.sub(r"\1\\\2", line)
    return _LINE_START.sub(r"\\\1", line)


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


def _front_matter(document: Document) -> str:
    meta, transcript = document.meta, document.transcript
    values: list[tuple[str, str | None]] = [
        ("title", _title(meta)),
        ("video_url", canonical_url(meta.video_id)),
        ("video_id", meta.video_id),
        ("channel", single_line(meta.channel or UNKNOWN)),
        ("channel_url", safe_channel_url(meta.channel_url)),
        ("upload_date", meta.upload_date or UNKNOWN),
        ("duration", _length(meta)),
        *_playlist_values(document.playlist),
        ("language", single_line(short_code(transcript.language))),
        ("language_code", single_line(transcript.language)),
        ("language_name", single_line(transcript.language_name)),
        ("transcript_source", transcript.source.value),
        ("translated_from", transcript.translated_from),
        ("translated_by", _translated_by(transcript)),
        ("companion_file", document.companion),
        ("fetched_at", document.fetched_at.isoformat(timespec="seconds")),
        ("tool", TOOL),
    ]
    lines = [f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in values]
    return "\n".join(["---", *lines, "---"])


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
    }
    return f"{single_line(transcript.language_name)} ({notes[transcript.source]})"
