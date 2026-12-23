"""Locks between programs, freed by the operating system however a program ends."""

import contextlib
import logging
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path

_log = logging.getLogger("tubetext.locks")
_STEP_SECONDS = 0.05


@contextlib.contextmanager
def file_lock(path: Path, wait_seconds: float = 0) -> Iterator[bool]:
    """Try to lock ``path`` for this program, for up to ``wait_seconds``.

    Gives True if nobody else holds the lock. A crash can't leave it behind.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = path.open("ab")
    except OSError:
        # Without a usable folder nothing can be shared, so there is nobody to wait for.
        _log.warning("the lock file can't be used", exc_info=True)
        yield True
        return
    with stream:
        end = time.monotonic() + wait_seconds
        while not (locked := _try_lock(stream.fileno())) and time.monotonic() < end:
            time.sleep(_STEP_SECONDS)
        try:
            yield locked
        finally:
            if locked:
                _unlock(stream.fileno())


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
