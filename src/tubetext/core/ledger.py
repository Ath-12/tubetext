"""Count what was asked of YouTube, so that a program can't ask for too much.

A person takes breaks; an AI agent may simply go on. Every fetch on this computer is counted
here, whoever started it. Only times are kept. The limits hold for agents (SECURITY S10).
"""

import json
import logging
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tubetext.core.config import read_patiently, write_json

_log = logging.getLogger("tubetext.ledger")
FILE_NAME = "requests.json"
HOUR, DAY = timedelta(hours=1), timedelta(days=1)
VIDEOS = ((HOUR, 50), (DAY, 150))
PLAYLISTS = ((HOUR, 40),)
AFTER_BLOCK = timedelta(hours=1)

_Limits = tuple[tuple[timedelta, int], ...]


class Ledger:
    """The fetches of the last day. Changed only while the fetch lock is held."""

    def __init__(self, folder: Path) -> None:
        """Read the ledger kept in ``folder``."""
        self._path = folder / FILE_NAME
        self._videos: list[datetime] = []
        self._playlists: list[datetime] = []
        self._blocked: datetime | None = None
        self.is_known = False  # False if another program holds the file: nothing may be assumed
        self._load()

    def add_video(self, now: datetime | None = None, *, blocked: bool = False) -> None:
        """Count a video that was asked for. ``blocked`` means that YouTube refused."""
        now = _utc(now)
        self._videos.append(now)
        if blocked:
            self._blocked = now
        self._write(now)

    def add_playlist(self, now: datetime | None = None, *, blocked: bool = False) -> None:
        """Count a playlist that was looked up."""
        now = _utc(now)
        self._playlists.append(now)
        if blocked:
            self._blocked = now
        self._write(now)

    def add_block(self, now: datetime | None = None) -> None:
        """Note that YouTube refuses this connection, found without a video or a playlist."""
        self._blocked = _utc(now)
        self._write(self._blocked)

    def can_be_kept(self) -> bool:
        """Whether the count can be saved. If not, programs could ask for more and more."""
        return self._write(_utc(None))

    def videos_left(self, now: datetime | None = None) -> int:
        """Return how many videos an agent may ask for now."""
        return _left(self._videos, VIDEOS, _utc(now))

    def playlists_left(self, now: datetime | None = None) -> int:
        """Return how many playlists an agent may look up now."""
        return _left(self._playlists, PLAYLISTS, _utc(now))

    def videos_at(self, count: int, now: datetime | None = None) -> datetime:
        """Return when an agent may ask for ``count`` videos, or for as many as ever at once."""
        return _free_at(self._videos, VIDEOS, count, _utc(now))

    def playlists_at(self, count: int, now: datetime | None = None) -> datetime:
        """Return when an agent may look up ``count`` playlists."""
        return _free_at(self._playlists, PLAYLISTS, count, _utc(now))

    def blocked_until(
        self, now: datetime | None = None, pause: timedelta = AFTER_BLOCK
    ) -> datetime | None:
        """Return when ``pause`` after the last block is over, or None if it is already."""
        now = _utc(now)
        if self._blocked is None or not self._blocked <= now < self._blocked + pause:
            return None
        return self._blocked + pause

    def seconds_to_wait(self, pause: float, now: datetime | None = None) -> float:
        """Return what is left of a pause of so many seconds after the last request."""
        now = _utc(now)
        past = [time for time in (*self._videos, *self._playlists) if time <= now]
        if not past:
            return 0.0
        return max(0.0, pause - (now - max(past)).total_seconds())

    def _load(self) -> None:
        """Read what is on disk, and add it to what was counted since."""
        try:
            videos, playlists, blocked = _read(self._path)
        except OSError:
            _log.warning("the count of requests can't be read just now", exc_info=True)
            return
        self._videos += videos
        self._playlists += playlists
        self._blocked = max(filter(None, (self._blocked, blocked)), default=None)
        self.is_known = True

    def _write(self, now: datetime) -> bool:
        if not self.is_known:
            self._load()
        if not self.is_known:  # writing now would forget what is there
            return False
        self._videos = _recent(self._videos, now, DAY)
        self._playlists = _recent(self._playlists, now, DAY)
        data = {
            "version": 1,
            "videos": [_text(time) for time in self._videos],
            "playlists": [_text(time) for time in self._playlists],
            "blocked": _text(self._blocked) if self._blocked else None,
        }
        return write_json(self._path, data)


def _utc(now: datetime | None) -> datetime:
    return (now or datetime.now(UTC)).astimezone(UTC)


def _text(time: datetime) -> str:
    return time.isoformat(timespec="milliseconds")


def _recent(times: Iterable[datetime], now: datetime, window: timedelta) -> list[datetime]:
    """Return the times inside the window. Times in the future come from a wrong clock."""
    return sorted(time for time in times if now - window < time <= now)


def _left(times: list[datetime], limits: _Limits, now: datetime) -> int:
    return max(0, min(most - len(_recent(times, now, window)) for window, most in limits))


def _free_at(times: list[datetime], limits: _Limits, count: int, now: datetime) -> datetime:
    at = now
    count = max(1, min(count, *(most for _window, most in limits)))
    for window, most in limits:
        recent = _recent(times, now, window)
        too_many = len(recent) + count - most
        if too_many > 0:
            at = max(at, recent[too_many - 1] + window)
    return at


def _read(path: Path) -> tuple[list[datetime], list[datetime], datetime | None]:
    """Return what the file says. Raises OSError if it is there but can't be read now."""
    try:
        data = json.loads(read_patiently(path))
        videos, playlists = (
            [_utc(datetime.fromisoformat(text)) for text in data[key]]
            for key in ("videos", "playlists")
        )
        blocked = data.get("blocked")
        return videos, playlists, _utc(datetime.fromisoformat(blocked)) if blocked else None
    except FileNotFoundError:
        return [], [], None
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        _log.warning("the count of requests is damaged and starts again", exc_info=True)
        # Nobody knows what was asked before that, so programs wait for an hour from then on.
        damaged = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        return [damaged] * VIDEOS[0][1], [], None
