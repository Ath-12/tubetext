"""Process a batch of videos and emit progress events."""

import logging
import random
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path

from tubetext.core import formatters
from tubetext.core.config import MAX_BATCH, Settings
from tubetext.core.engines import Engine, EngineA, EngineB
from tubetext.core.errors import BLOCKED_MESSAGE, NO_ENGLISH_MESSAGE, ErrorKind, FetchError
from tubetext.core.files import FileSafetyError, write_files
from tubetext.core.languages import (
    Translator,
    choose_original,
    get_english,
    google_translator,
    is_english,
)
from tubetext.core.metadata import get_metadata
from tubetext.core.models import (
    BatchResult,
    BatchStopped,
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

MAX_BLOCKED_IN_A_ROW = 3
STOPPED_MESSAGE = "Stopped."

EventHandler = Callable[[Event], None]


@dataclass(frozen=True)
class BatchOptions:
    """What the user chose for this batch."""

    folder: Path
    file_format: str = "md"
    timestamps: bool = True
    save_english: bool = True
    paragraph_seconds: int = 30
    delay_seconds: tuple[float, float] = (2.0, 4.0)


@dataclass(frozen=True)
class Services:
    """Everything that touches the outside world, so tests can replace it."""

    metadata: Callable[[str], VideoMeta]
    engines: tuple[Engine, ...]
    now: Callable[[], datetime]
    translator: Translator | None = None
    close: Callable[[], None] = lambda: None
    wait: Callable[[threading.Event, float], object] = threading.Event.wait


@dataclass(frozen=True)
class _Original:
    """The original track with its text, and the engines not used yet."""

    tracks: tuple[Track, ...]
    track: Track
    segments: tuple[Segment, ...]
    other_engines: tuple[Engine, ...]


def default_services(settings: Settings) -> Services:
    """Return the services that talk to the real YouTube."""
    session, ytdlp = YouTubeSession(), YtDlpClient()
    use_google = settings.use_google_translate_fallback

    def close() -> None:
        session.close()
        ytdlp.close()

    return Services(
        metadata=lambda video_id: get_metadata(video_id, ytdlp, session),
        engines=(EngineA(session), EngineB(ytdlp)),
        now=lambda: datetime.now().astimezone(),
        translator=google_translator(time.sleep) if use_google else None,
        close=close,
    )


def process_batch(
    video_ids: Sequence[str],
    options: BatchOptions,
    services: Services,
    on_event: EventHandler,
    stop: threading.Event | None = None,
) -> BatchResult:
    """Save the transcripts of all videos, one after the other.

    Setting ``stop`` ends the batch after the current video.
    """
    if len(video_ids) > MAX_BATCH:
        raise ValueError(f"more than {MAX_BATCH} videos")
    stop = stop or threading.Event()
    results: list[Result] = []
    blocked_in_a_row = 0
    total = len(video_ids)
    for index, video_id in enumerate(video_ids, start=1):
        on_event(VideoStarted(index, total, video_id))
        result = process_video(video_id, options, services)
        results.append(result)
        on_event(VideoFinished(index, total, result))
        blocked_in_a_row = blocked_in_a_row + 1 if result.blocked else 0
        left = tuple(video_ids[index:])
        if not left:
            break
        reason = BLOCKED_MESSAGE if blocked_in_a_row >= MAX_BLOCKED_IN_A_ROW else None
        if reason is None:
            if not stop.is_set():
                services.wait(stop, _delay(options.delay_seconds))
            reason = STOPPED_MESSAGE if stop.is_set() else None
        if reason is not None:
            on_event(BatchStopped(reason, left))
            return BatchResult(tuple(results), left)
    return BatchResult(tuple(results))


def _delay(limits: tuple[float, float]) -> float:
    """Return a random pause, so requests don't look like an attack (SECURITY S6)."""
    return random.uniform(*limits)  # noqa: S311 - not used for security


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
    if not options.save_english or is_english(original.track.language):
        files = _save(meta, [transcript], options, services.now())
        return Result(video_id, Status.SAVED, files)
    english, blocked = _fetch_english(video_id, original, services)
    if english is not None:
        files = _save(meta, [transcript, english], options, services.now())
        return Result(video_id, Status.SAVED, files)
    files = _save(meta, [transcript], options, services.now())
    message = f"No English version: {BLOCKED_MESSAGE}" if blocked else NO_ENGLISH_MESSAGE
    return Result(video_id, Status.PARTIAL, files, message, blocked)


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
            _log.warning("%s: %s failed: %s", video_id, engine.name, error, exc_info=True)
        else:
            _log.info("%s: captions from %s", video_id, engine.name)
            return _Original(tracks, track, segments, tuple(engines[position:]))
    raise FetchError(ErrorKind.UNKNOWN, "no engines")


def _fetch_english(
    video_id: str, original: _Original, services: Services
) -> tuple[Transcript | None, bool]:
    """Return the English version, if any, and whether YouTube blocked the request."""
    loaders: list[Callable[[], tuple[Track, ...]]] = [lambda: original.tracks]
    loaders += [partial(engine.list_tracks, video_id) for engine in original.other_engines]
    try:
        english = get_english(original.track, original.segments, loaders, services.translator)
    except FetchError:
        _log.warning("%s: blocked while fetching English", video_id, exc_info=True)
        return None, True
    return english, False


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
