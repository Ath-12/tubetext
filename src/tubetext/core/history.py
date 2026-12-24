"""Remember which videos and playlists failed, and when.

Other videos get their turn first, and ``tubetext doctor`` shows what went wrong lately.
Only IDs, the kind of error and times are kept, no titles and no text.
Losing this file loses nothing but the order.
"""

import json
import logging
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from tubetext.core.config import write_json
from tubetext.core.errors import ErrorKind
from tubetext.core.models import Result, Status
from tubetext.core.urls import is_video_id

_log = logging.getLogger("tubetext.history")
FILE_NAME = "history.json"
MAX_ENTRIES = 5000


@dataclass(frozen=True)
class Failure:
    """The latest failure of one video. ``last`` is the time in UTC, as ISO text."""

    kind: str
    tries: int
    last: str


class History:
    """The failures so far. Reading never fails: a damaged file counts as empty."""

    def __init__(self, folder: Path) -> None:
        """Read the history kept in ``folder``."""
        self._path = folder / FILE_NAME
        self._failures, self._playlists = _read(self._path)

    def failure(self, video_id: str) -> Failure | None:
        """Return the latest failure of a video, or None if it never failed or was saved since."""
        return self._failures.get(video_id)

    @property
    def failures(self) -> tuple[Failure, ...]:
        """All failures of videos and playlists, the latest first."""
        every = (*self._failures.values(), *self._playlists.values())
        return tuple(sorted(every, key=lambda failure: failure.last, reverse=True))

    def record(self, result: Result, now: datetime | None = None) -> None:
        """Remember the outcome of one video and save the file."""
        kind = None
        if result.status is Status.PARTIAL:
            kind = "no-english"
        elif result.status is Status.FAILED:
            kind = result.error.value if result.error else "not-saved"
        self._note(self._failures, result.video_id, kind, now)

    def record_playlist(
        self, playlist_id: str, error: ErrorKind | None, now: datetime | None = None
    ) -> None:
        """Remember whether a playlist could be listed, and save the file."""
        self._note(self._playlists, playlist_id, error.value if error else None, now)

    def _note(
        self, failures: dict[str, Failure], number: str, kind: str | None, now: datetime | None
    ) -> None:
        old = failures.pop(number, None)
        if kind is not None:
            when = (now or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")
            failures[number] = Failure(kind, old.tries + 1 if old else 1, when)
        elif old is None:
            return
        for oldest in list(failures)[:-MAX_ENTRIES]:
            del failures[oldest]
        data = {
            "version": 1,
            "videos": {key: asdict(failure) for key, failure in self._failures.items()},
            "playlists": {key: asdict(failure) for key, failure in self._playlists.items()},
        }
        write_json(self._path, data)


def _read(path: Path) -> tuple[dict[str, Failure], dict[str, Failure]]:
    try:
        data = json.loads(path.read_text("utf-8"))
        videos, playlists = (
            {
                str(key): Failure(str(item["kind"]), int(item["tries"]), str(item["last"]))
                for key, item in items.items()
            }
            for items in (data["videos"], data.get("playlists", {}))  # added in 0.2
        )
    except FileNotFoundError:
        return {}, {}
    except (
        OSError,
        ValueError,
        OverflowError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
    ):
        _log.warning("the history can't be read and starts again", exc_info=True)
        return {}, {}
    return {key: failure for key, failure in videos.items() if is_video_id(key)}, playlists
