"""Remember which videos failed, and when, so other videos get their turn first.

Only video IDs, the kind of error and times are kept, no titles and no text.
Losing this file loses nothing but the order.
"""

import json
import logging
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from tubetext.core.config import write_json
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
        self._failures = _read(self._path)

    def failure(self, video_id: str) -> Failure | None:
        """Return the latest failure of a video, or None if it never failed or was saved since."""
        return self._failures.get(video_id)

    def record(self, result: Result, now: datetime | None = None) -> None:
        """Remember the outcome of one video and save the file."""
        old = self._failures.pop(result.video_id, None)
        if result.status in {Status.FAILED, Status.PARTIAL}:
            kind = result.error.value if result.error else "no-english"
            when = (now or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")
            self._failures[result.video_id] = Failure(kind, old.tries + 1 if old else 1, when)
        elif old is None:
            return
        for video_id in list(self._failures)[:-MAX_ENTRIES]:
            del self._failures[video_id]
        videos = {video_id: asdict(failure) for video_id, failure in self._failures.items()}
        write_json(self._path, {"version": 1, "videos": videos})


def _read(path: Path) -> dict[str, Failure]:
    try:
        videos = json.loads(path.read_text("utf-8"))["videos"]
        return {
            video_id: Failure(str(item["kind"]), int(item["tries"]), str(item["last"]))
            for video_id, item in videos.items()
            if is_video_id(video_id)
        }
    except FileNotFoundError:
        return {}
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
        return {}
