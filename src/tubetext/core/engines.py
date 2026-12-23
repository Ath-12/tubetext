"""Transcript engines behind one common interface."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from typing import Protocol
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import requests
from youtube_transcript_api import (
    AgeRestricted,
    InvalidVideoId,
    NoTranscriptFound,
    PoTokenRequired,
    RequestBlocked,
    TranscriptsDisabled,
    VideoUnavailable,
    YouTubeTranscriptApi,
)
from youtube_transcript_api import Transcript as ApiTranscript

from tubetext.core.errors import ErrorKind, FetchError, classify_text
from tubetext.core.models import Segment, Track
from tubetext.core.ytdlp import Info, YtDlpClient

ENGLISH = "en"
MAX_DURATION = 86_400  # seconds; a caption line shown for longer is nonsense


@dataclass(frozen=True)
class _Caption:
    """One caption file yt-dlp found."""

    url: str
    language: str
    name: str
    is_generated: bool
    translated_to: str


_API_ERRORS: tuple[tuple[type[Exception], ErrorKind], ...] = (
    (RequestBlocked, ErrorKind.BLOCKED),
    (PoTokenRequired, ErrorKind.PO_TOKEN),
    (TranscriptsDisabled, ErrorKind.NO_CAPTIONS),
    (NoTranscriptFound, ErrorKind.NO_CAPTIONS),
    (AgeRestricted, ErrorKind.AGE_RESTRICTED),
    (VideoUnavailable, ErrorKind.UNAVAILABLE),
    (InvalidVideoId, ErrorKind.UNAVAILABLE),
    (requests.ConnectionError, ErrorKind.NETWORK),
    (requests.Timeout, ErrorKind.NETWORK),
)


class Engine(Protocol):
    """Something that can list the caption tracks of a video."""

    @property
    def name(self) -> str:
        """The name used in the log."""
        ...

    def list_tracks(self, video_id: str) -> tuple[Track, ...]:
        """Return the tracks, or raise FetchError."""
        ...


class EngineA:
    """The fast engine: youtube-transcript-api."""

    name = "youtube-transcript-api"

    def __init__(self, session: requests.Session) -> None:
        """Use the given, locked-down session for every request."""
        self._api = YouTubeTranscriptApi(http_client=session)

    def list_tracks(self, video_id: str) -> tuple[Track, ...]:
        """Return the tracks, or raise FetchError."""
        with _api_errors():
            transcripts = tuple(self._api.list(video_id))
        if not transcripts:
            raise FetchError(ErrorKind.NO_CAPTIONS)
        return tuple(_api_track(transcript) for transcript in transcripts)


def _api_track(transcript: ApiTranscript) -> Track:
    """Wrap one youtube-transcript-api track."""
    can_translate = any(
        language.language_code == ENGLISH for language in transcript.translation_languages
    )

    def fetch() -> tuple[Segment, ...]:
        return _api_fetch(transcript)

    def fetch_english() -> tuple[Segment, ...]:
        with _api_errors():
            english = transcript.translate(ENGLISH)
        return _api_fetch(english)

    return Track(
        language=transcript.language_code,
        language_name=plain_language_name(transcript.language),
        is_generated=transcript.is_generated,
        fetch=fetch,
        fetch_english=fetch_english if can_translate else None,
    )


def _api_fetch(transcript: ApiTranscript) -> tuple[Segment, ...]:
    with _api_errors():
        fetched = transcript.fetch()
    return not_empty(
        tuple(Segment(item.start, item.text, _duration(item.duration)) for item in fetched)
    )


def not_empty(segments: tuple[Segment, ...]) -> tuple[Segment, ...]:
    """Return the segments, or raise FetchError if there is no text in them."""
    if not any(segment.text.strip() for segment in segments):
        raise FetchError(ErrorKind.EMPTY)
    return segments


def plain_language_name(name: str) -> str:
    """Remove notes such as ``(auto-generated)`` from a language name."""
    for note in (" (auto-generated)", " (Original)"):
        name = name.removesuffix(note)
    return name


@contextmanager
def _api_errors() -> Iterator[None]:
    """Turn every engine A failure into a FetchError."""
    try:
        yield
    except FetchError:
        raise
    except Exception as error:
        for error_type, kind in _API_ERRORS:
            if isinstance(error, error_type):
                raise FetchError(kind, type(error).__name__) from error
        raise FetchError(classify_text(str(error)), type(error).__name__) from error


class EngineB:
    """The fallback engine: yt-dlp. Reads caption files only, never media."""

    name = "yt-dlp"

    def __init__(self, client: YtDlpClient) -> None:
        """Use the given, locked-down yt-dlp client."""
        self._client = client

    def list_tracks(self, video_id: str) -> tuple[Track, ...]:
        """Return the tracks, or raise FetchError."""
        info = self._client.info(video_id)
        tracks = tuple(self._tracks(info))
        if not tracks:
            raise FetchError(_why_no_tracks(self._client.problems))
        return tracks

    def _tracks(self, info: Info) -> Iterator[Track]:
        manual = list(_captions(info.get("subtitles")))
        automatic = list(_captions(info.get("automatic_captions")))
        english = {
            (caption.language, caption.is_generated)
            for caption in automatic
            if caption.translated_to.split("-")[0] == ENGLISH
        }
        originals = manual + [caption for caption in automatic if caption.is_generated]
        seen: set[tuple[str, bool, str]] = set()
        for caption in originals:
            key = (caption.language, caption.is_generated, caption.url)
            if caption.translated_to or key in seen:
                continue
            seen.add(key)
            yield self._track(caption, (caption.language, caption.is_generated) in english)

    def _track(self, caption: _Caption, can_translate: bool) -> Track:
        translated = _with_query(caption.url, "tlang", ENGLISH)
        return Track(
            language=caption.language,
            language_name=plain_language_name(caption.name),
            is_generated=caption.is_generated,
            fetch=partial(self._fetch, caption.url),
            fetch_english=partial(self._fetch, translated) if can_translate else None,
        )

    def _fetch(self, url: str) -> tuple[Segment, ...]:
        return not_empty(parse_json3(self._client.read_subtitle(url)))


def parse_json3(data: bytes) -> tuple[Segment, ...]:
    """Read YouTube's json3 caption format."""
    if not data.strip():
        raise FetchError(ErrorKind.EMPTY)
    try:
        events = json.loads(data).get("events", [])
        return tuple(
            Segment(
                float(event.get("tStartMs", 0)) / 1000,
                text,
                _duration(event.get("dDurationMs"), 1000),
            )
            for event in events
            if (text := "".join(str(seg.get("utf8", "")) for seg in event.get("segs", []))).strip()
        )
    except (ValueError, AttributeError, TypeError):
        # "from None": the error could carry caption text into the log.
        raise FetchError(ErrorKind.UNKNOWN, "unreadable caption file") from None


def _duration(value: object, per_second: int = 1) -> float | None:
    """Return a duration in seconds, or None if there is none that makes sense."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value / per_second if 0 < value < MAX_DURATION * per_second else None


def _captions(tracks: object) -> Iterator[_Caption]:
    """Read yt-dlp's caption lists, skipping anything that looks odd."""
    if not isinstance(tracks, dict):
        return
    for code, entries in tracks.items():
        for entry in entries or ():
            url = entry.get("url")
            if entry.get("ext") != "json3" or not isinstance(url, str):
                continue
            query = parse_qs(urlsplit(url).query)
            yield _Caption(
                url=url,
                language=query.get("lang", [str(code)])[0],
                name=str(entry.get("name") or code),
                is_generated=query.get("kind") == ["asr"],
                translated_to=query.get("tlang", [""])[0],
            )


def _with_query(url: str, key: str, value: str) -> str:
    """Return the address with one query value set."""
    parts = urlsplit(url)
    query = parse_qs(parts.query, keep_blank_values=True)
    query[key] = [value]
    return urlunsplit(parts._replace(query=urlencode(query, doseq=True)))


def _why_no_tracks(problems: str) -> ErrorKind:
    """Tell 'has no captions' apart from 'YouTube didn't hand them out'."""
    kind = classify_text(problems)
    if kind is not ErrorKind.UNKNOWN:
        return kind
    return ErrorKind.PO_TOKEN if "po token" in problems.lower() else ErrorKind.NO_CAPTIONS
