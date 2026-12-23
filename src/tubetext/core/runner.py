"""Run fetches for every front-end: one at a time on this computer, with a history.

The window, the command line and scheduled runs could otherwise fetch at the same
time and together break the pauses that keep YouTube from blocking the user.
"""

import contextlib
import logging
import os
import sys
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path

from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.history import History
from tubetext.core.models import (
    BatchResult,
    BatchStopped,
    Event,
    Playlist,
    VideoFinished,
    VideoJob,
)
from tubetext.core.pipeline import (
    STOPPED_MESSAGE,
    BatchOptions,
    EventHandler,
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
    """Hold the only right to fetch on this computer, or raise BusyError.

    The operating system frees the lock when the program ends, however it ends,
    so a crash can't leave it behind.
    """
    try:
        folder.mkdir(parents=True, exist_ok=True)
        stream = (folder / LOCK_NAME).open("ab")
    except OSError:
        # Without a usable folder nothing can be shared, so there is nobody to wait for.
        _log.warning("the lock file can't be used", exc_info=True)
        yield
        return
    with stream:
        if not _try_lock(stream.fileno()):
            raise BusyError
        try:
            yield
        finally:
            _unlock(stream.fileno())


def list_playlists(
    playlist_ids: Sequence[str],
    services: Services,
    delay_seconds: tuple[float, float],
    state: Path,
    stop: threading.Event | None = None,
) -> tuple[list[Playlist], list[str]]:
    """List playlists one after the other. Returns them and a message for every failure.

    At most MAX_PLAYLISTS are asked for, however many links there are (SECURITY S6).
    """
    stop = stop or threading.Event()
    playlists: list[Playlist] = []
    errors: list[str] = []
    if len(playlist_ids) > MAX_PLAYLISTS:
        errors.append(
            f"That's {len(playlist_ids)} playlists. Only the first {MAX_PLAYLISTS} are looked "
            "up in one run."
        )
    with fetch_lock(state):
        for number, playlist_id in enumerate(playlist_ids[:MAX_PLAYLISTS]):
            if number:
                services.wait(stop, pause_seconds(delay_seconds))
            if stop.is_set():
                break
            try:
                playlists.append(services.playlist(playlist_id))
            except FetchError as error:
                _log.warning("%s: %s", playlist_id, error, exc_info=True)
                errors.append(f"Playlist {playlist_id}: {error.message}")
                if error.kind is ErrorKind.BLOCKED:
                    break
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
        history = History(state)  # read now, so nothing written by another run gets lost

        def record(event: Event) -> None:
            if isinstance(event, VideoFinished) and event.result.used_network:
                history.record(event.result)
            on_event(event)

        if pause_first and videos:
            services.wait(stop, pause_seconds(options.delay_seconds))
            if stop.is_set():
                left = tuple(as_job(video).video_id for video in videos)
                on_event(BatchStopped(STOPPED_MESSAGE, left))
                return BatchResult((), left)
        return process_batch(videos, options, services, record, stop)


if sys.platform == "win32":
    import msvcrt

    def _try_lock(handle: int) -> bool:
        try:
            os.lseek(handle, 0, os.SEEK_SET)
            msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(handle: int) -> None:
        with contextlib.suppress(OSError):
            os.lseek(handle, 0, os.SEEK_SET)
            msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(handle: int) -> bool:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def _unlock(handle: int) -> None:
        with contextlib.suppress(OSError):
            fcntl.flock(handle, fcntl.LOCK_UN)
