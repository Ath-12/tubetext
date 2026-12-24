"""The inbox: remembered playlists, and fetching only what is new in them.

``inbox.json`` next to the settings keeps the playlists and what happened to each
video. It is written after every video, so a sync can be closed at any time. A video
that is done stays done, wherever its file is moved and whatever it is called.
"""

import contextlib
import json
import logging
import threading
from collections.abc import Callable, Collection, Iterator
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tubetext.core.config import read_patiently, write_json
from tubetext.core.errors import ErrorKind
from tubetext.core.files import ensure_folder
from tubetext.core.ledger import Ledger
from tubetext.core.locks import file_lock
from tubetext.core.models import (
    BatchResult,
    Event,
    Playlist,
    PlaylistPlace,
    Result,
    Status,
    VideoFinished,
    VideoJob,
)
from tubetext.core.pipeline import BatchOptions, EventHandler, Services, is_complete
from tubetext.core.playlists import PlaylistFolders
from tubetext.core.reader import find_videos
from tubetext.core.runner import MAX_PLAYLISTS, ListingError, list_playlists, run_batch
from tubetext.core.urls import LinkError, check_playlist_id, is_video_id

_log = logging.getLogger("tubetext.inbox")
FILE_NAME = "inbox.json"
LOCK_NAME = "inbox.lock"
LOCK_SECONDS = 5

DONE = "done"
NO_ENGLISH = "no-english"  # the original is saved, only the English version is missing
NOT_SAVED = "not-saved"  # the file could not be written
BLOCK_PAUSE = timedelta(minutes=30)

# Hours to wait after the 1st, 2nd, … failure. After the last one TubeText gives up.
_SOON = (1, 6, 24, 72, 168, 168, 168, 168)
_RARELY = (24, 72, 168, 336)  # captions of a new upload can take a day to appear
_ONCE_MORE = (168,)
_WAITS: dict[str, tuple[int, ...]] = {
    NO_ENGLISH: _SOON,
    ErrorKind.NO_CAPTIONS.value: _RARELY,
    ErrorKind.NO_WORDS.value: _RARELY,
    ErrorKind.LIVE.value: (3, 6, 12, 24, 24, 24, 24, 72, 168),
    ErrorKind.PRIVATE.value: _ONCE_MORE,
    ErrorKind.UNAVAILABLE.value: _ONCE_MORE,
    ErrorKind.AGE_RESTRICTED.value: _ONCE_MORE,
    ErrorKind.MEMBERS_ONLY.value: _ONCE_MORE,
}
MAX_TRIES = 20
_LONGEST_WAIT = timedelta(hours=336)
_ANY_TIME = datetime.min.replace(tzinfo=UTC)
# Not the video's fault: tried again at the next sync, and not counted.
_NOT_COUNTED = {ErrorKind.NETWORK.value, ErrorKind.BLOCKED.value}


class InboxError(Exception):
    """The inbox can't do that. The message is safe to show to the user."""


@dataclass(frozen=True)
class Remembered:
    """One playlist of the inbox. Times are in UTC, as ISO text."""

    playlist_id: str
    title: str = ""
    added: str = ""
    synced: str | None = None


@dataclass(frozen=True)
class VideoState:
    """What happened to one video: ``done``, or the kind of failure and when it was."""

    state: str
    tries: int = 0
    last: str = ""
    total: int = 0  # tries for any reason; a video whose reason keeps changing also ends


@dataclass(frozen=True)
class SyncPlan:
    """What a sync will do. ``waiting`` and ``given_up`` are videos not tried this time."""

    jobs: tuple[VideoJob, ...]
    left: int = 0
    waiting: int = 0
    given_up: int = 0
    titles: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SyncReport:
    """The outcome of a sync."""

    batch: BatchResult
    plan: SyncPlan | None  # None if no playlist could be looked at
    errors: tuple[str, ...] = ()


class Inbox:
    """The remembered playlists and the videos handled so far.

    The window and a scheduled sync can both be open. So every change first reads the
    file again, and nothing that the other one wrote gets lost.
    """

    def __init__(self, folder: Path) -> None:
        """Read the inbox kept in ``folder``. A damaged file is kept as a copy."""
        self._path = folder / FILE_NAME
        self.notice: str | None = None
        self.playlists: tuple[Remembered, ...] = ()
        self._videos: dict[str, VideoState] = {}
        self._blocked: str | None = None
        self._read()

    def state(self, video_id: str) -> VideoState | None:
        """Return what is known about a video."""
        return self._videos.get(video_id)

    def add(self, playlist_id: str, now: datetime | None = None) -> None:
        """Remember a playlist."""
        check_playlist_id(playlist_id)
        with self._change():
            if any(item.playlist_id == playlist_id for item in self.playlists):
                raise InboxError("This playlist is in your inbox already.")
            if len(self.playlists) >= MAX_PLAYLISTS:
                raise InboxError(f"The inbox holds at most {MAX_PLAYLISTS} playlists.")
            self.playlists = (*self.playlists, Remembered(playlist_id, added=_stamp(now)))

    def remove(self, playlist_id: str) -> None:
        """Forget a playlist. Its files, and which videos are done, are kept."""
        with self._change():
            left = tuple(item for item in self.playlists if item.playlist_id != playlist_id)
            if len(left) == len(self.playlists):
                raise InboxError("This playlist is not in your inbox.")
            self.playlists = left

    def listed(self, playlist: Playlist, now: datetime | None = None) -> None:
        """Note the current name of a playlist and that it was looked at."""
        with self._change():
            self.playlists = tuple(
                replace(item, title=playlist.title, synced=_stamp(now))
                if item.playlist_id == playlist.playlist_id
                else item
                for item in self.playlists
            )

    def record(self, result: Result, now: datetime | None = None) -> None:
        """Note what happened to a video."""
        with self._change():
            old = self._videos.get(result.video_id)
            self._videos[result.video_id] = _next_state(result, old, _stamp(now))

    def record_block(self, now: datetime | None = None) -> None:
        """Note that YouTube blocks this connection right now."""
        with self._change():
            self._blocked = _stamp(now)

    def paused_until(self, now: datetime) -> datetime | None:
        """Return when a sync may ask YouTube again after a block, or None if it may now."""
        blocked = _time(self._blocked or "")
        if blocked is None or not blocked <= now < blocked + BLOCK_PAUSE:
            return None
        return blocked + BLOCK_PAUSE

    def mark_done(self, video_ids: Collection[str], now: datetime | None = None) -> None:
        """Note videos whose files are there already."""
        if video_ids:
            with self._change():
                self._videos |= dict.fromkeys(video_ids, VideoState(DONE, last=_stamp(now)))

    # ---- the file

    @contextlib.contextmanager
    def _change(self) -> Iterator[None]:
        with file_lock(self._path.with_name(LOCK_NAME), LOCK_SECONDS) as free:
            if not free:
                raise InboxError("The inbox is used by another TubeText right now. Try again.")
            self._read()
            yield
            self._write()

    def _read(self) -> None:
        try:
            data = json.loads(read_patiently(self._path))
            self.playlists = tuple(_remembered(item) for item in data["playlists"])
            self._videos = {
                video_id: VideoState(
                    str(item["state"]),
                    int(item["tries"]),
                    str(item["last"]),
                    int(item.get("total", 0)),
                )
                for video_id, item in data["videos"].items()
                if is_video_id(video_id)
            }
            self._blocked = str(data.get("blocked") or "") or None
        except FileNotFoundError:
            self.playlists, self._videos = (), {}
        except OSError as error:
            # Another program holds it, or the disk is gone. The file itself may be fine.
            raise InboxError(f"The inbox can't be read: {self._path}") from error
        except (
            ValueError,
            OverflowError,
            TypeError,
            KeyError,
            AttributeError,
            RecursionError,
        ):
            _log.warning("the inbox is damaged", exc_info=True)
            self.playlists, self._videos = (), {}
            self.notice = (
                "Your inbox file was damaged, so the inbox is empty. A copy was kept. "
                "Add your playlists again: files you already have are not fetched again."
            )
            try:
                self._path.replace(self._path.with_name(FILE_NAME + ".bak"))
            except OSError:
                _log.warning("the damaged inbox can't be renamed", exc_info=True)

    def _write(self) -> None:
        data = {
            "version": 1,
            "blocked": self._blocked,
            "playlists": [asdict(item) for item in self.playlists],
            "videos": {video_id: asdict(state) for video_id, state in self._videos.items()},
        }
        if not write_json(self._path, data):
            raise InboxError(
                "The inbox can't be saved. Check that the disk has space and that no other "
                f"program is using this file: {self._path}"
            )


def _remembered(item: dict[str, object]) -> Remembered:
    try:
        playlist_id = check_playlist_id(str(item["playlist_id"]))
    except LinkError as error:
        raise ValueError(str(error)) from None
    synced = item.get("synced")
    return Remembered(
        playlist_id,
        str(item.get("title") or ""),
        str(item.get("added") or ""),
        str(synced) if synced else None,
    )


def _next_state(result: Result, old: VideoState | None, stamp: str) -> VideoState:
    if result.status in {Status.SAVED, Status.SKIPPED}:
        return VideoState(DONE, last=stamp)
    if result.status is Status.PARTIAL:
        kind = NO_ENGLISH
    else:
        kind = result.error.value if result.error else NOT_SAVED
    known = old if old and old.state != DONE else None
    if known and (kind in _NOT_COUNTED or not result.used_network):
        return known
    # Every kind of failure has its own number of tries: a video that was live yesterday
    # and has no captions today is at the start of the second wait.
    tries = known.tries if known and known.state == kind else 0
    total = known.total if known else 0
    counted = not (result.blocked or result.english_postponed or kind in _NOT_COUNTED)
    return VideoState(kind, tries + counted, stamp, total + counted)


def _stamp(now: datetime | None) -> str:
    return (now or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")


def next_try(state: VideoState) -> datetime | None:
    """Return when a failed video may be tried again, or None if TubeText gave up."""
    waits = _WAITS.get(state.state, _SOON)
    too_many = state.tries > len(waits) or state.total >= MAX_TRIES
    if too_many and state.state not in {NOT_SAVED, *_NOT_COUNTED}:
        return None
    last = _time(state.last)
    if last is None or state.state in _NOT_COUNTED:
        return _ANY_TIME
    try:
        return last + timedelta(hours=waits[min(max(state.tries, 1), len(waits)) - 1])
    except OverflowError:
        return _ANY_TIME


def _time(stamp: str) -> datetime | None:
    try:
        time = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return time if time.tzinfo else time.replace(tzinfo=UTC)


def plan_sync(
    inbox: Inbox,
    playlists: Collection[Playlist],
    options: BatchOptions,
    limit: int,
    now: datetime,
    *,
    retry: bool = False,
) -> SyncPlan:
    """Choose what to fetch: new videos first, then failures whose time has come.

    Videos that are saved already, anywhere in the folder and under any name, are
    noted as done and not fetched. With ``retry``, every failure is tried again now.
    """
    saved = find_videos(options.folder)
    new: list[VideoJob] = []
    again: list[tuple[str, VideoJob]] = []
    done: list[str] = []
    titles: dict[str, str] = {}
    waiting = given_up = 0
    folders = PlaylistFolders(options.folder)
    for playlist in playlists:
        folder = folders.folder(playlist)
        for video in playlist.videos:
            state = inbox.state(video.video_id)
            if video.problem is not None or video.video_id in titles:
                continue
            titles[video.video_id] = video.title
            if state is not None and state.state == DONE:
                continue
            files = saved.get(video.video_id, {})
            if files and is_complete(files, options.save_english):
                done.append(video.video_id)
                continue
            missing_english = state is not None and state.state == NO_ENGLISH
            if missing_english and not files:
                continue  # the original was saved, and then moved elsewhere or deleted
            place = PlaylistPlace(playlist.playlist_id, playlist.title, video.position)
            home = next(iter(files.values())).parent if files else folder
            job = VideoJob(
                video.video_id, home, place, tuple(files.items()), only_translation=missing_english
            )
            due = _ANY_TIME if state is None else next_try(state)
            if state is None:
                new.append(job)
            elif retry or (due is not None and not now < due <= now + _LONGEST_WAIT):
                again.append((state.last, job))
            elif due is None:
                given_up += 1
            else:
                waiting += 1
    inbox.mark_done(done, now)
    jobs = new + [job for _last, job in sorted(again, key=lambda item: item[0])]
    return SyncPlan(tuple(jobs[:limit]), max(0, len(jobs) - limit), waiting, given_up, titles)


def sync(
    inbox: Inbox,
    options: BatchOptions,
    services: Services,
    on_event: EventHandler,
    state: Path,
    limit: int,
    *,
    stop: threading.Event | None = None,
    on_plan: Callable[[SyncPlan], None] = lambda _plan: None,
    retry: bool = False,
    after_block: bool = False,
) -> SyncReport:
    """Look at every remembered playlist and save what is new.

    After a block nothing is asked for half an hour, so that a scheduled sync doesn't make it
    worse. ``retry`` and ``after_block`` ignore that, because a person decided.
    """
    stop = stop or threading.Event()
    ensure_folder(options.folder)  # before YouTube is asked for something that can't be saved
    now = services.now()
    # The block may have been found by a sync, or by any other run on this computer.
    pauses = (inbox.paused_until(now), Ledger(state).blocked_until(now, BLOCK_PAUSE))
    pause = None if retry or after_block else max(filter(None, pauses), default=None)
    if pause is not None:
        message = (
            "YouTube blocked this connection a short while ago. "
            f"Sync again after {pause.astimezone():%H:%M}."
        )
        return SyncReport(BatchResult(), None, (message,))
    ids = [item.playlist_id for item in inbox.playlists]
    playlists, failures = list_playlists(ids, services, options.delay_seconds, state, stop)
    for playlist in playlists:
        inbox.listed(playlist, services.now())
    errors = tuple(_message(inbox, failure) for failure in failures if not _is_empty(failure))
    blocked = any(failure.kind is ErrorKind.BLOCKED for failure in failures)
    if blocked:
        inbox.record_block(services.now())
    if stop.is_set() or blocked:
        return SyncReport(BatchResult(), None, errors)
    plan = plan_sync(inbox, playlists, options, limit, services.now(), retry=retry)
    on_plan(plan)
    if not plan.jobs:
        return SyncReport(BatchResult(), plan, errors)

    def record(event: Event) -> None:
        if isinstance(event, VideoFinished):
            inbox.record(event.result, services.now())
        on_event(event)

    batch = run_batch(plan.jobs, options, services, record, state, stop, pause_first=True)
    if any(result.blocked for result in batch.results[-1:]):
        inbox.record_block(services.now())
    return SyncReport(batch, plan, errors)


def summary(report: SyncReport) -> str:
    """Say in a few short sentences what a sync did."""
    plan = report.plan
    if plan is None:
        return ""  # the errors say why nothing was looked at
    parts = [] if plan.jobs or report.errors else ["Nothing new."]
    if plan.left:
        parts.append(f"{_videos(plan.left)} left. Sync again to go on.")
    return " ".join(filter(None, (*parts, plan_text(plan))))


def plan_text(plan: SyncPlan) -> str:
    """Say which videos are not asked for now."""
    parts = []
    if plan.waiting:
        parts.append(f"{_videos(plan.waiting)} not complete yet, tried again later.")
    if plan.given_up:
        parts.append(f"{_videos(plan.given_up)} not complete after many tries, not tried again.")
    return " ".join(parts)


def _videos(count: int) -> str:
    return f"{count} video" if count == 1 else f"{count} videos"


def _is_empty(failure: ListingError) -> bool:
    """An inbox playlist without videos is normal: nothing was added yet."""
    return failure.kind is ErrorKind.EMPTY_PLAYLIST


def _message(inbox: Inbox, failure: ListingError) -> str:
    title = next((p.title for p in inbox.playlists if p.playlist_id == failure.playlist_id), "")
    return f"{title or failure.playlist_id}: {failure.message}"
