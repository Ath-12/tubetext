"""One background thread for all work of the window.

The thread gets no reference to the window, only its inputs, a queue and a stop
flag: tkinter may only be used from the window's own thread (DECISIONS D43).
"""

import gc
import logging
import queue
import threading
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass, replace

from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.files import FileSafetyError
from tubetext.core.inbox import InboxError
from tubetext.core.library import LibraryError
from tubetext.core.runner import BusyError
from tubetext.core.speech_models import SpeechError

_log = logging.getLogger("tubetext.background")
POLL_MS = 100
CRASH_MESSAGE = FetchError(ErrorKind.UNKNOWN).message

Put = Callable[[object], None]
Work = Callable[[Put, threading.Event], None]


@dataclass(frozen=True)
class Outcome:
    """How the work ended. ``message`` is empty if all went well."""

    message: str = ""
    stopped: bool = False


class Background:
    """Runs one piece of work at a time and reports in the window's thread."""

    def __init__(self, window: tk.Tk | tk.Toplevel) -> None:
        """Use ``window`` for the timer that reads the queue."""
        self._window = window
        self._events: queue.Queue[object] = queue.Queue()
        self.stop = threading.Event()
        self.worker: threading.Thread | None = None
        self._failed = False

    @property
    def running(self) -> bool:
        """Whether work is being done."""
        return self.worker is not None

    def start(
        self, work: Work, on_event: Callable[[object], None], on_end: Callable[[Outcome], None]
    ) -> None:
        """Run ``work(put, stop)`` in the thread. ``work`` must not refer to the window.

        Everything it puts goes to ``on_event``, and the end to ``on_end``, both in the
        window's thread.
        """
        if self.running:
            raise RuntimeError("work is already being done")
        gc.collect()  # free old window objects here, never in the background thread (D43)
        self.stop.clear()
        self.worker = threading.Thread(
            target=_guarded,
            args=(work, self._events.put, self.stop),
            name="tubetext-batch",
            daemon=True,
        )
        self.worker.start()
        self._window.after(POLL_MS, self._poll, on_event, on_end)

    def _poll(self, on_event: Callable[[object], None], on_end: Callable[[Outcome], None]) -> None:
        """Hand over what the thread reported. Runs in the window's thread."""
        while True:
            try:
                event = self._events.get_nowait()
            except queue.Empty:
                break
            if isinstance(event, Outcome):
                self.worker = None
                failed, self._failed = self._failed, False
                on_end(replace(event, message=event.message or CRASH_MESSAGE) if failed else event)
                return
            try:
                on_event(event)
            except Exception:  # or nothing would ever be handed over again
                _log.exception("something can't be shown")
                self._failed = True
        self._window.after(POLL_MS, self._poll, on_event, on_end)


def _guarded(work: Work, put: Put, stop: threading.Event) -> None:
    """Do the work, and always report the end."""
    message = ""
    try:
        work(put, stop)
    except (BusyError, FileSafetyError, InboxError, LibraryError, SpeechError) as error:
        message = str(error)
    except Exception:
        _log.exception("the work crashed")
        message = CRASH_MESSAGE
    put(Outcome(message, stop.is_set()))
