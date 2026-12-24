"""Process a batch of videos and emit progress events."""

import logging
import random
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from pathlib import Path

from tubetext.core import formatters
from tubetext.core.clean import clean_lines
from tubetext.core.config import MAX_BATCH, Settings
from tubetext.core.engines import Engine, EngineA, EngineB
from tubetext.core.errors import (
    BLOCKED_MESSAGE,
    ENGLISH_REFUSED_MESSAGE,
    GOOGLE_REFUSED_MESSAGE,
    NO_ENGLISH_MESSAGE,
    ErrorKind,
    FetchError,
)
from tubetext.core.files import (
    UNKNOWN_LANGUAGE,
    FileSafetyError,
    check_below,
    file_language,
    read_edge,
    reason,
    write_files,
)
from tubetext.core.google import GoogleTranslator
from tubetext.core.languages import (
    Translator,
    choose_original,
    get_english,
    is_english,
)
from tubetext.core.metadata import get_metadata, read_playlist
from tubetext.core.models import (
    BatchResult,
    BatchStopped,
    Event,
    Playlist,
    PlaylistPlace,
    Result,
    Segment,
    SegmentLoader,
    Source,
    Status,
    Track,
    Transcript,
    VideoFinished,
    VideoJob,
    VideoMeta,
    VideoStarted,
)
from tubetext.core.network import YouTubeSession
from tubetext.core.pairs import make_pair, pair_file
from tubetext.core.reader import find_saved
from tubetext.core.ytdlp import YtDlpClient, list_playlist

_log = logging.getLogger("tubetext.pipeline")

MAX_BLOCKED_IN_A_ROW = 3
STOPPED_MESSAGE = "Stopped."
ENGLISH_FILE = "en"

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
    force: bool = False
    use_youtube_translation: bool = True
    use_google_translation: bool = True
    style: str = formatters.STANDARD
    side_by_side: bool = False


@dataclass(frozen=True)
class Services:
    """Everything that touches the outside world, so tests can replace it."""

    metadata: Callable[[str], VideoMeta]
    engines: tuple[Engine, ...]
    now: Callable[[], datetime]
    translator: Translator | None = None
    playlist: Callable[[str], Playlist] = lambda _playlist_id: _no_playlists()
    close: Callable[[], None] = lambda: None
    wait: Callable[[threading.Event, float], object] = threading.Event.wait


@dataclass(frozen=True)
class _Original:
    """The original track, how to get its text, and the engines not used yet."""

    tracks: tuple[Track, ...]
    track: Track
    load: SegmentLoader
    other_engines: tuple[Engine, ...]


@dataclass(frozen=True)
class _English:
    """The English version, or why there is none."""

    transcript: Transcript | None
    message: str = ""
    blocked: bool = False
    refused: bool = False
    google_refused: bool = False
    postponed: bool = False


def _no_playlists() -> Playlist:
    raise FetchError(ErrorKind.UNKNOWN, "playlists are not set up")


def default_services(settings: Settings) -> Services:
    """Return the services that talk to the real YouTube."""
    session, ytdlp = YouTubeSession(), YtDlpClient()
    translator = (
        GoogleTranslator(paragraph_seconds=settings.paragraph_seconds)
        if settings.use_google_translate
        else None
    )

    def close() -> None:
        session.close()
        ytdlp.close()
        if translator is not None:
            translator.close()

    return Services(
        metadata=lambda video_id: get_metadata(video_id, ytdlp, session),
        engines=(EngineA(session), EngineB(ytdlp)),
        now=lambda: datetime.now().astimezone(),
        translator=translator,
        playlist=lambda playlist_id: read_playlist(playlist_id, list_playlist(playlist_id)),
        close=close,
    )


class NotAskedError(Exception):
    """The run was stopped before YouTube was asked for this video."""


def process_batch(
    videos: Sequence[str | VideoJob],
    options: BatchOptions,
    services: Services,
    on_event: EventHandler,
    stop: threading.Event | None = None,
) -> BatchResult:
    """Save the transcripts of all videos, one after the other.

    Setting ``stop`` ends the batch after the current video. Once YouTube refuses a
    translation, no more are asked for in this batch; captions are still saved.
    """
    if len(videos) > MAX_BATCH:
        raise ValueError(f"more than {MAX_BATCH} videos")
    jobs = [as_job(video) for video in videos]
    stop = stop or threading.Event()
    results: list[Result] = []
    blocked_in_a_row = 0
    total = len(jobs)
    for index, job in enumerate(jobs, start=1):
        on_event(VideoStarted(index, total, job.video_id))
        try:
            result = process_video(job, options, services)
        except NotAskedError:
            left = tuple(job.video_id for job in jobs[index - 1 :])
            on_event(BatchStopped(STOPPED_MESSAGE, left))
            return BatchResult(tuple(results), left)
        results.append(result)
        on_event(VideoFinished(index, total, result))
        if result.english_refused:
            options = replace(options, use_youtube_translation=False)
        if result.google_refused:
            options = replace(options, use_google_translation=False)
        if result.used_network:
            blocked_in_a_row = blocked_in_a_row + 1 if result.blocked else 0
        left = tuple(job.video_id for job in jobs[index:])
        if not left:
            break
        reason = BLOCKED_MESSAGE if blocked_in_a_row >= MAX_BLOCKED_IN_A_ROW else None
        if reason is None:
            if result.used_network and not stop.is_set():
                services.wait(stop, pause_seconds(options.delay_seconds))
            reason = STOPPED_MESSAGE if stop.is_set() else None
        if reason is not None:
            on_event(BatchStopped(reason, left))
            return BatchResult(tuple(results), left)
    return BatchResult(tuple(results))


def pause_seconds(limits: tuple[float, float]) -> float:
    """Return a random pause, so requests don't look like an attack (SECURITY S6)."""
    return random.uniform(*limits)  # noqa: S311 - not used for security


def as_job(video: str | VideoJob) -> VideoJob:
    """Return the job for a video given as a job or as a bare ID."""
    return VideoJob(video) if isinstance(video, str) else video


def process_video(video: str | VideoJob, options: BatchOptions, services: Services) -> Result:
    """Save the transcript of one video. Every failure becomes a Result."""
    job = as_job(video)
    video_id = job.video_id
    started = time.monotonic()
    if job.folder is not None:
        try:
            check_below(job.folder, options.folder)
        except FileSafetyError as error:
            return Result(video_id, Status.FAILED, message=str(error), used_network=False)
        options = replace(options, folder=job.folder)
    try:
        result = _process(job, options, services)
    except FetchError as error:
        _log.warning("%s: %s", video_id, error, exc_info=True)
        blocked = error.kind is ErrorKind.BLOCKED
        result = Result(
            video_id, Status.FAILED, message=error.message, blocked=blocked, error=error.kind
        )
    except FileSafetyError as error:
        # Without the message: the folder in it can be the name of a playlist.
        _log.warning("%s: can't be saved: %s", video_id, reason(error.__cause__))
        result = Result(video_id, Status.FAILED, message=str(error))
    except NotAskedError:
        raise
    except Exception:
        _log.exception("%s: unexpected error", video_id)
        message = FetchError(ErrorKind.UNKNOWN).message
        result = Result(video_id, Status.FAILED, message=message, error=ErrorKind.UNKNOWN)
    _log.info("%s: %s in %.1f s", video_id, result.status.value, time.monotonic() - started)
    return result


def _process(job: VideoJob, options: BatchOptions, services: Services) -> Result:
    video_id = job.video_id
    folder, file_format = options.folder, options.file_format
    saved = dict(job.saved) or find_saved(folder, video_id, file_format)
    if options.force:
        saved = {}
    if is_complete(saved, options.save_english):
        pair, message = _side_by_side(saved, options)
        status = Status.SAVED if pair else Status.SKIPPED
        files = pair or tuple(saved.values())
        return Result(video_id, status, files, message, used_network=False)
    if job.only_translation and saved and _translation_paused(options, services):
        return Result(
            video_id,
            Status.PARTIAL,
            tuple(saved.values()),
            ENGLISH_REFUSED_MESSAGE,
            used_network=False,
            english_postponed=True,
        )
    meta = services.metadata(video_id)
    if meta.is_live:
        raise FetchError(ErrorKind.LIVE)
    original = _fetch_original(video_id, meta, services.engines, saved)
    track = original.track
    existing = _saved_original(saved, track)
    new: list[Transcript] = []
    if existing is None:
        source = Source.AUTO if track.is_generated else Source.MANUAL
        new.append(Transcript(track.language, track.language_name, source, original.load()))
    english = _English(None)
    if options.save_english and not is_english(track.language) and ENGLISH_FILE not in saved:
        english = _fetch_english(video_id, original, options, services)
        if english.transcript is not None:
            new.append(english.transcript)
    files, message = tuple(saved.values()), ""
    if new:
        companion = existing if existing is not None else saved.get(ENGLISH_FILE)
        files = _save(meta, new, options, services.now(), companion, job.playlist)
        languages = [file_language(transcript.language) for transcript in new]
        now_saved = saved | dict(zip(languages, files, strict=True))
        spoken = new[0].translated_from or new[0].language
        lines = (new[0].segments, new[1].segments) if len(new) == 2 else None
        pair, message = _side_by_side(now_saved, options, file_language(spoken), lines)
        files += pair
    status = Status.SAVED if new else Status.SKIPPED
    if english.message:
        status = Status.PARTIAL
    return Result(
        video_id,
        status,
        files,
        english.message or message,
        blocked=english.blocked,
        english_refused=english.refused,
        google_refused=english.google_refused,
        english_postponed=english.postponed,
    )


def _side_by_side(
    saved: Mapping[str, Path],
    options: BatchOptions,
    language: str | None = None,
    lines: tuple[tuple[Segment, ...], tuple[Segment, ...]] | None = None,
) -> tuple[tuple[Path, ...], str]:
    """Make the side-by-side file if it is wanted and missing. Returns it and any problem.

    ``language`` is the original that was fetched or translated, if several are saved.
    """
    originals = {language: path for language, path in saved.items() if language != ENGLISH_FILE}
    original = originals.get(language or "") or next(iter(originals.values()), None)
    english = saved.get(ENGLISH_FILE)
    if not options.side_by_side or original is None or english is None:
        return (), ""
    if not options.force and pair_file(original, options.file_format).exists():
        return (), ""
    result = make_pair(
        original,
        english,
        options.file_format,
        lines,
        timestamps=options.timestamps,
        another=options.force,
    )
    problem = f"No side-by-side file: {result.reason}" if result.failed else ""
    return (result.file,) if result.file else (), problem


def _translation_paused(options: BatchOptions, services: Services) -> bool:
    """Tell whether the last source for English refused an earlier video of this run."""
    if services.translator is not None:
        return not options.use_google_translation
    return not options.use_youtube_translation


def _saved_original(saved: Mapping[str, Path], track: Track) -> Path | None:
    """Return the saved file of a track. A renamed text file may not say its language."""
    file = saved.get(file_language(track.language))
    if file is None and not is_english(track.language):
        file = saved.get(UNKNOWN_LANGUAGE)
    return file


def is_complete(saved: Mapping[str, Path], save_english: bool) -> bool:
    """Tell, without asking YouTube, whether a video is completely saved."""
    others = [language for language in saved if language != ENGLISH_FILE]
    if others:
        return not save_english or ENGLISH_FILE in saved
    if ENGLISH_FILE not in saved:
        return False
    # Only English: complete if it was saved on its own, i.e. the video is in English.
    try:
        return formatters.names_companion(read_edge(saved[ENGLISH_FILE])) is False
    except (OSError, UnicodeError):
        return False


def _fetch_original(
    video_id: str, meta: VideoMeta, engines: Sequence[Engine], saved: Mapping[str, Path]
) -> _Original:
    """Try the engines in order until one gives the original.

    Its text is only downloaded if that file isn't saved yet.
    """
    refusal: FetchError | None = None
    for position, engine in enumerate(engines, start=1):
        try:
            tracks = engine.list_tracks(video_id)
            _log.info("%s: %s offers %s", video_id, engine.name, _describe(tracks, meta))
            track = choose_original(tracks, meta.original_audio)
            load = track.fetch
            if _saved_original(saved, track) is None:
                load = partial(_same, track.fetch())
        except FetchError as error:
            if refusal is not None and error.kind in {ErrorKind.NO_CAPTIONS, ErrorKind.UNKNOWN}:
                raise refusal from error  # it knew more: there are captions, or YouTube said no
            if position == len(engines) or not error.can_fall_back:
                raise
            if error.kind in {ErrorKind.PO_TOKEN, ErrorKind.EMPTY, ErrorKind.UNKNOWN}:
                refusal = error
            _log.warning("%s: %s failed: %s", video_id, engine.name, error, exc_info=True)
        else:
            _log.info("%s: captions from %s", video_id, engine.name)
            return _Original(tracks, track, load, tuple(engines[position:]))
    raise FetchError(ErrorKind.UNKNOWN, "no engines")


def _same(segments: tuple[Segment, ...]) -> tuple[Segment, ...]:
    return segments


def _describe(tracks: Sequence[Track], meta: VideoMeta) -> str:
    """List the caption languages for the log. No caption text."""
    kinds = [f"{track.language}{'(auto)' if track.is_generated else ''}" for track in tracks]
    return f"{', '.join(kinds)}; original audio: {meta.original_audio}"


def _fetch_english(
    video_id: str, original: _Original, options: BatchOptions, services: Services
) -> _English:
    """Return the English version, or why there is none."""
    loaders: list[Callable[[], tuple[Track, ...]]] = [lambda: original.tracks]
    loaders += [partial(engine.list_tracks, video_id) for engine in original.other_engines]
    use_youtube = options.use_youtube_translation
    try:
        found = get_english(
            original.track,
            original.load,
            loaders,
            _translator(options, services),
            use_youtube,
            options.use_google_translation,
        )
    except FetchError:
        _log.warning("%s: blocked while fetching English", video_id, exc_info=True)
        return _English(None, f"No English version: {BLOCKED_MESSAGE}", blocked=True)
    refused, google_refused = found.refused, found.google_refused
    if found.transcript is not None:
        return _English(found.transcript, refused=refused, google_refused=google_refused)
    google_paused = services.translator is not None and not options.use_google_translation
    if google_refused or google_paused:
        message = GOOGLE_REFUSED_MESSAGE
    elif refused or not use_youtube:
        message = ENGLISH_REFUSED_MESSAGE
    else:
        message = NO_ENGLISH_MESSAGE
    asked = refused or google_refused
    postponed = not asked and (google_paused or not use_youtube)
    return _English(
        None, message, refused=refused, google_refused=google_refused, postponed=postponed
    )


def _translator(options: BatchOptions, services: Services) -> Translator | None:
    """Return Google Translate. In clean style it gets text without rolling repeats."""
    translator = services.translator
    if translator is None or options.style != formatters.CLEAN:
        return translator
    return lambda segments, language: translator(tuple(clean_lines(segments)), language)


def _save(
    meta: VideoMeta,
    transcripts: Sequence[Transcript],
    options: BatchOptions,
    now: datetime,
    saved_companion: Path | None,
    playlist: PlaylistPlace | None = None,
) -> tuple[Path, ...]:
    """Write one file per transcript, each naming the other as its companion."""

    def render(names: tuple[str, ...]) -> list[bytes]:
        companions: list[str | None] = list(reversed(names))
        if len(names) == 1:
            companions = [saved_companion.name if saved_companion else None]
        return [
            formatters.render(
                formatters.Document(
                    meta=meta,
                    transcript=transcript,
                    companion=companion,
                    fetched_at=now,
                    timestamps=options.timestamps,
                    paragraph_seconds=options.paragraph_seconds,
                    playlist=playlist,
                    style=options.style,
                ),
                options.file_format,
            )
            for transcript, companion in zip(transcripts, companions, strict=True)
        ]

    languages = [transcript.language for transcript in transcripts]
    return write_files(
        options.folder, meta.title, meta.video_id, languages, options.file_format, render
    )
