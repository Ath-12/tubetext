"""Process a batch of videos and emit progress events."""

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from tubetext.core import formatters
from tubetext.core.engines import Engine, EngineA
from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.files import FileSafetyError, write_files
from tubetext.core.languages import choose_original
from tubetext.core.metadata import get_metadata
from tubetext.core.models import (
    BatchResult,
    Event,
    Result,
    Segment,
    Source,
    Status,
    Track,
    Transcript,
    VideoFinished,
    VideoMeta,
    VideoStarted,
)
from tubetext.core.network import YouTubeSession
from tubetext.core.ytdlp import YtDlpClient

_log = logging.getLogger("tubetext.pipeline")

EventHandler = Callable[[Event], None]


@dataclass(frozen=True)
class BatchOptions:
    """What the user chose for this batch."""

    folder: Path
    file_format: str = "md"
    timestamps: bool = True
    save_english: bool = True
    paragraph_seconds: int = 30


@dataclass(frozen=True)
class Services:
    """Everything that touches the outside world, so tests can replace it."""

    metadata: Callable[[str], VideoMeta]
    engines: tuple[Engine, ...]
    now: Callable[[], datetime]
    close: Callable[[], None] = lambda: None


@dataclass(frozen=True)
class _Original:
    """The original track with its text."""

    tracks: tuple[Track, ...]
    track: Track
    segments: tuple[Segment, ...]


def default_services() -> Services:
    """Return the services that talk to the real YouTube."""
    session, ytdlp = YouTubeSession(), YtDlpClient()

    def close() -> None:
        session.close()
        ytdlp.close()

    return Services(
        metadata=lambda video_id: get_metadata(video_id, ytdlp, session),
        engines=(EngineA(session),),
        now=lambda: datetime.now().astimezone(),
        close=close,
    )


def process_batch(
    video_ids: Sequence[str], options: BatchOptions, services: Services, on_event: EventHandler
) -> BatchResult:
    """Save the transcripts of all videos, one after the other."""
    results: list[Result] = []
    total = len(video_ids)
    for index, video_id in enumerate(video_ids, start=1):
        on_event(VideoStarted(index, total, video_id))
        result = process_video(video_id, options, services)
        results.append(result)
        on_event(VideoFinished(index, total, result))
    return BatchResult(tuple(results))


def process_video(video_id: str, options: BatchOptions, services: Services) -> Result:
    """Save the transcript of one video. Every failure becomes a Result."""
    started = time.monotonic()
    try:
        result = _process(video_id, options, services)
    except FetchError as error:
        _log.warning("%s: %s", video_id, error, exc_info=True)
        blocked = error.kind is ErrorKind.BLOCKED
        result = Result(video_id, Status.FAILED, message=error.message, blocked=blocked)
    except FileSafetyError as error:
        _log.warning("%s: %s", video_id, error, exc_info=True)
        result = Result(video_id, Status.FAILED, message=str(error))
    except Exception:
        _log.exception("%s: unexpected error", video_id)
        message = FetchError(ErrorKind.UNKNOWN).message
        result = Result(video_id, Status.FAILED, message=message)
    _log.info("%s: %s in %.1f s", video_id, result.status.value, time.monotonic() - started)
    return result


def _process(video_id: str, options: BatchOptions, services: Services) -> Result:
    meta = services.metadata(video_id)
    if meta.is_live:
        raise FetchError(ErrorKind.LIVE)
    original = _fetch_original(video_id, meta, services.engines)
    transcript = Transcript(
        language=original.track.language,
        language_name=original.track.language_name,
        source=Source.AUTO if original.track.is_generated else Source.MANUAL,
        segments=original.segments,
    )
    files = _save(meta, [transcript], options, services.now())
    return Result(video_id, Status.SAVED, files)


def _fetch_original(video_id: str, meta: VideoMeta, engines: Sequence[Engine]) -> _Original:
    """Try the engines in order until one gives the original text."""
    for position, engine in enumerate(engines, start=1):
        try:
            tracks = engine.list_tracks(video_id)
            track = choose_original(tracks, meta.spoken_language)
            segments = track.fetch()
        except FetchError as error:
            if position == len(engines) or not error.can_fall_back:
                raise
            _log.warning("%s: %s failed, trying the next engine", video_id, engine.name)
            _log.debug("details", exc_info=True)
        else:
            _log.info("%s: captions from %s", video_id, engine.name)
            return _Original(tracks, track, segments)
    raise FetchError(ErrorKind.UNKNOWN, "no engines")


def _save(
    meta: VideoMeta, transcripts: Sequence[Transcript], options: BatchOptions, now: datetime
) -> tuple[Path, ...]:
    """Write one file per transcript, each naming the other as its companion."""

    def render(names: tuple[str, ...]) -> list[bytes]:
        companions = [None] if len(names) == 1 else list(reversed(names))
        return [
            formatters.render(
                formatters.Document(
                    meta=meta,
                    transcript=transcript,
                    companion=companion,
                    fetched_at=now,
                    timestamps=options.timestamps,
                    paragraph_seconds=options.paragraph_seconds,
                ),
                options.file_format,
            )
            for transcript, companion in zip(transcripts, companions, strict=True)
        ]

    languages = [transcript.language for transcript in transcripts]
    return write_files(
        options.folder, meta.title, meta.video_id, languages, options.file_format, render
    )
