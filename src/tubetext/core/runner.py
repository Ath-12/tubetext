"""Run fetches for every front-end: one at a time on this computer, with a history.

The window, the command line and scheduled runs could otherwise fetch at the same
time and together break the pauses that keep YouTube from blocking the user.
"""

import contextlib
import logging
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.history import History
from tubetext.core.ledger import Ledger
from tubetext.core.locks import file_lock
from tubetext.core.models import (
    BatchResult,
    BatchStopped,
    Event,
    Playlist,
    VideoFinished,
    VideoJob,
    VideoMeta,
)
from tubetext.core.pipeline import (
    STOPPED_MESSAGE,
    BatchOptions,
    EventHandler,
    NotAskedError,
    Services,
    as_job,
    pause_seconds,
    process_batch,
)

_log = logging.getLogger("tubetext.runner")
LOCK_NAME = "fetching.lock"
MAX_PLAYLISTS = 20  # per run; every playlist takes at least one request


class BusyError(Exception):
    """Another TubeText is fetching. The message is safe to show to the user."""

    def __init__(self) -> None:
        """Use the one message there is."""
        super().__init__(
            "TubeText is already fetching in another window or program. "
            "Wait until it is done, then try again."
        )


@contextlib.contextmanager
def fetch_lock(folder: Path) -> Iterator[None]:
    """Hold the only right to fetch on this computer, or raise BusyError."""
    with file_lock(folder / LOCK_NAME) as free:
        if not free:
            raise BusyError
        yield


@dataclass(frozen=True)
class ListingError:
    """A playlist that could not be listed, or links that were left out."""

    playlist_id: str
    kind: ErrorKind
    message: str

    def __str__(self) -> str:
        """Return the sentence for the user."""
        return f"Playlist {self.playlist_id}: {self.message}" if self.playlist_id else self.message


def list_playlists(
    playlist_ids: Sequence[str],
    services: Services,
    delay_seconds: tuple[float, float],
    state: Path,
    stop: threading.Event | None = None,
) -> tuple[list[Playlist], list[ListingError]]:
    """List playlists one after the other. Returns them and every failure.

    At most MAX_PLAYLISTS are asked for, however many links there are (SECURITY S6).
    """
    stop = stop or threading.Event()
    playlists: list[Playlist] = []
    errors: list[ListingError] = []
    if len(playlist_ids) > MAX_PLAYLISTS:
        message = (
            f"That's {len(playlist_ids)} playlists. Only the first {MAX_PLAYLISTS} are looked "
            "up in one run."
        )
        errors.append(ListingError("", ErrorKind.UNKNOWN, message))
    with fetch_lock(state):
        history, ledger = History(state), Ledger(state)
        for number, playlist_id in enumerate(playlist_ids[:MAX_PLAYLISTS]):
            if number:
                services.wait(stop, pause_seconds(delay_seconds))
            else:
                _keep_distance(services, ledger, delay_seconds, stop)
            if stop.is_set():
                break
            try:
                playlists.append(services.playlist(playlist_id))
                history.record_playlist(playlist_id, None)
                ledger.add_playlist()
            except FetchError as error:
                _log.warning("%s: %s", playlist_id, error, exc_info=True)
                errors.append(ListingError(playlist_id, error.kind, error.message))
                history.record_playlist(playlist_id, error.kind)
                ledger.add_playlist(blocked=error.kind is ErrorKind.BLOCKED)
                if error.kind is ErrorKind.BLOCKED:
                    break
            except Exception:  # it was asked for, so it counts
                _log.exception("%s: unexpected error", playlist_id)
                unknown = FetchError(ErrorKind.UNKNOWN)
                errors.append(ListingError(playlist_id, unknown.kind, unknown.message))
                history.record_playlist(playlist_id, unknown.kind)
                ledger.add_playlist()
    return playlists, errors


def run_batch(
    videos: Sequence[str | VideoJob],
    options: BatchOptions,
    services: Services,
    on_event: EventHandler,
    state: Path,
    stop: threading.Event | None = None,
    *,
    pause_first: bool = False,
) -> BatchResult:
    """Save a batch and remember failures. Raises BusyError if another fetch is running.

    ``pause_first`` waits before the first video, because a playlist was just listed.
    """
    stop = stop or threading.Event()
    with fetch_lock(state):
        # Read now, so nothing written by another run gets lost.
        history, ledger = History(state), Ledger(state)

        def record(event: Event) -> None:
            if isinstance(event, VideoFinished) and event.result.used_network:
                history.record(event.result)
                ledger.add_video(blocked=event.result.blocked)
            on_event(event)

        if pause_first and videos:
            services.wait(stop, pause_seconds(options.delay_seconds))
            if stop.is_set():
                left = tuple(as_job(video).video_id for video in videos)
                on_event(BatchStopped(STOPPED_MESSAGE, left))
                return BatchResult((), left)
        elif videos:
            services = _with_distance(services, ledger, options.delay_seconds, stop)
        return process_batch(videos, options, services, record, stop)


def _keep_distance(
    services: Services, ledger: Ledger, delay_seconds: tuple[float, float], stop: threading.Event
) -> bool:
    """Wait if the last request of any run on this computer was only a moment ago.

    Many short runs, for example of an AI program, would otherwise go without pauses.
    Returns whether there was a pause.
    """
    seconds = ledger.seconds_to_wait(pause_seconds(delay_seconds))
    if seconds:
        services.wait(stop, seconds)
    return seconds > 0


def _with_distance(
    services: Services, ledger: Ledger, delay_seconds: tuple[float, float], stop: threading.Event
) -> Services:
    """Keep the distance before the first request, if there is one: files may all be there."""
    waited = False

    def metadata(video_id: str) -> VideoMeta:
        nonlocal waited
        if not waited:
            waited = True
            if _keep_distance(services, ledger, delay_seconds, stop) and stop.is_set():
                raise NotAskedError
        return services.metadata(video_id)

    return replace(services, metadata=metadata)
