"""Transcript engines behind one common interface."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol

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

ENGLISH = "en"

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
    return not_empty(tuple(Segment(snippet.start, snippet.text) for snippet in fetched))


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
