"""Tests for the inbox: remembered playlists, syncing, retries and interruptions."""

import json
import os
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import pytest

from tests.conftest import FakeEngine, make_meta, make_track
from tubetext.core import config
from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.files import FileSafetyError
from tubetext.core.inbox import (
    Inbox,
    InboxError,
    SyncReport,
    VideoState,
    _next_state,
    next_try,
    sync,
)
from tubetext.core.languages import Translator
from tubetext.core.ledger import Ledger
from tubetext.core.locks import file_lock
from tubetext.core.models import (
    Event,
    ListedVideo,
    Playlist,
    Result,
    Segment,
    Status,
    Track,
    VideoFinished,
)
from tubetext.core.pipeline import BatchOptions, Services
from tubetext.core.reader import find_saved
from tubetext.core.urls import LinkError

LIST = "PLaaaaaaaaaaaaaaaa"
OTHER = "PLbbbbbbbbbbbbbbbb"
# Long ago, because the count of requests is kept with the real clock: the two must not meet.
START = datetime(2025, 1, 24, 8, 0, tzinfo=UTC)
ENGLISH = make_track("en", "English")
HINDI = make_track("hi", "Hindi", generated=True, english="Hello")
HINDI_ONLY = make_track("hi", "Hindi", generated=True)


def video_id(number: int) -> str:
    return f"video{number:06}"


class World(FakeEngine):
    """A made-up YouTube with playlists, a clock and one folder."""

    def __init__(self, root: Path) -> None:
        super().__init__([ENGLISH])
        self.folder, self.state = root / "out", root / "state"
        self.now = START
        self.lists: dict[str, list[int]] = {LIST: [1, 2, 3]}
        self.titles = {LIST: "Watch these", OTHER: "Other"}
        self.failing: dict[str, ErrorKind] = {}
        self.special: dict[str, Track] = {}
        self.listed: list[str] = []
        self.blocked_lists = False
        self.translator: Translator | None = None
        self.inbox = Inbox(self.state)

    def list_tracks(self, video_id: str) -> tuple[Track, ...]:
        super().list_tracks(video_id)
        if video_id in self.failing:
            raise FetchError(self.failing[video_id])
        return (self.special.get(video_id, ENGLISH),)

    def playlist(self, playlist_id: str) -> Playlist:
        self.listed.append(playlist_id)
        if self.blocked_lists:
            raise FetchError(ErrorKind.BLOCKED)
        if playlist_id not in self.lists:
            raise FetchError(ErrorKind.NO_PLAYLIST)
        numbers = self.lists[playlist_id]
        if not numbers:
            raise FetchError(ErrorKind.EMPTY_PLAYLIST)
        videos = tuple(
            ListedVideo(video_id(n), f"Title {n}", place) for place, n in enumerate(numbers, 1)
        )
        return Playlist(playlist_id, self.titles[playlist_id], videos)

    def services(self) -> Services:
        return Services(
            make_meta,
            (self,),
            lambda: self.now,
            self.translator,
            playlist=self.playlist,
            wait=lambda *_: None,
        )

    def sync(
        self,
        on_event: Callable[[Event], None] = lambda _event: None,
        *,
        limit: int = 50,
        retry: bool = False,
        after_block: bool = False,
        stop: threading.Event | None = None,
        **options: object,
    ) -> list[str]:
        """Sync with a freshly read inbox, as a new program would. Returns what was asked for."""
        self.calls.clear()
        self.inbox = Inbox(self.state)
        self.report: SyncReport = sync(
            self.inbox,
            replace(BatchOptions(self.folder), **options),  # type: ignore[arg-type]
            self.services(),
            on_event,
            self.state,
            limit,
            stop=stop,
            retry=retry,
            after_block=after_block,
        )
        return list(self.calls)


@pytest.fixture
def world(tmp_path: Path) -> World:
    world = World(tmp_path)
    world.inbox.add(LIST, START)
    return world


def ids(*numbers: int) -> list[str]:
    return [video_id(number) for number in numbers]


def test_only_new_videos_are_fetched(world: World) -> None:
    assert world.sync() == ids(1, 2, 3)
    assert len(list((world.folder / "Watch these").iterdir())) == 3
    assert world.sync() == []
    world.lists[LIST] = [4, 1, 2, 3]
    assert world.sync() == ids(4)
    assert world.inbox.playlists[0].title == "Watch these"
    assert world.inbox.playlists[0].synced == "2025-01-24T08:00:00+00:00"


def test_removing_a_video_from_the_playlist_keeps_its_file(world: World) -> None:
    world.sync()
    world.lists[LIST] = [2]
    assert world.sync() == []
    world.lists[LIST] = []
    assert world.sync() == []
    assert world.report.errors == ()  # an empty inbox playlist is normal
    assert len(list((world.folder / "Watch these").iterdir())) == 3
    world.lists[LIST] = [1, 2, 3]
    assert world.sync() == []


def test_moved_renamed_or_deleted_files_are_not_fetched_again(world: World) -> None:
    world.sync()
    home = world.folder / "Watch these"
    files = sorted(home.iterdir())
    (world.folder / "Course").mkdir()
    files[0].rename(world.folder / "Course" / "lesson.md")
    files[1].rename(home / "my name.md")
    files[2].unlink()
    assert world.sync() == []


def test_a_lost_inbox_file_does_not_fetch_everything_again(world: World) -> None:
    world.sync()
    home = world.folder / "Watch these"
    sorted(home.iterdir())[0].rename(world.folder / "lesson.md")
    (world.state / "inbox.json").unlink()
    Inbox(world.state).add(LIST)
    assert world.sync() == []
    state = world.inbox.state(video_id(1))
    assert state is not None and state.state == "done"


def test_closed_halfway(world: World) -> None:
    def crash(event: Event) -> None:
        if isinstance(event, VideoFinished) and event.index == 2:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        world.sync(crash)
    assert world.sync() == ids(3)


def test_closed_between_the_file_and_the_note(world: World) -> None:
    """The file was written, but TubeText was killed before it noted that."""
    world.sync(limit=1)
    data = json.loads((world.state / "inbox.json").read_text("utf-8"))
    data["videos"] = {}
    (world.state / "inbox.json").write_text(json.dumps(data), "utf-8")
    assert world.sync() == ids(2, 3)


def test_stop_and_go_on(world: World) -> None:
    stop = threading.Event()
    assert world.sync(lambda _event: stop.set(), stop=stop) == ids(1)
    assert world.report.batch.not_processed == tuple(ids(2, 3))
    assert world.sync() == ids(2, 3)


def test_long_playlist_goes_on_next_time(world: World) -> None:
    world.lists[LIST] = list(range(1, 8))
    assert world.sync(limit=3) == ids(1, 2, 3)
    assert world.report.plan.left == 4
    assert world.sync(limit=3) == ids(4, 5, 6)
    assert world.sync(limit=3) == ids(7)


def test_videos_without_captions_are_tried_rarely_then_given_up(world: World) -> None:
    world.failing = {video_id(1): ErrorKind.NO_CAPTIONS}
    tries = 0
    for _hour in range(24 * 60):
        tries += len(world.sync()) if _hour else len(world.sync()) - 2
        world.now += timedelta(hours=1)
    assert tries == 5
    assert world.report.plan.given_up == 1
    assert world.sync(retry=True) == ids(1)  # unless the user asks


def test_a_clock_that_was_wrong_does_not_block_a_video(world: World) -> None:
    world.failing = {video_id(1): ErrorKind.NO_CAPTIONS}
    world.now = START + timedelta(days=3650)
    world.sync()
    world.now = START
    assert world.sync() == ids(1)


def test_captions_that_appear_later_are_saved(world: World) -> None:
    world.failing = {video_id(2): ErrorKind.NO_CAPTIONS}
    world.sync()
    world.failing.clear()
    assert world.sync() == []
    assert world.report.plan.waiting == 1
    world.now += timedelta(hours=25)
    assert world.sync() == ids(2)
    assert world.sync() == []


def test_a_lost_connection_is_not_the_videos_fault(world: World) -> None:
    world.failing = dict.fromkeys(ids(1, 2, 3), ErrorKind.NETWORK)
    for _try in range(12):
        assert world.sync() == ids(1, 2, 3)
    world.failing.clear()
    assert world.sync() == ids(1, 2, 3)


def test_a_block_stops_and_is_not_counted(world: World) -> None:
    world.lists[LIST] = [1, 2, 3, 4, 5]
    world.failing = dict.fromkeys(ids(1, 2, 3, 4, 5), ErrorKind.BLOCKED)
    assert world.sync() == ids(1, 2, 3)
    world.failing.clear()
    world.listed.clear()
    world.now += timedelta(minutes=29)
    assert world.sync() == []  # a sync scheduled every few minutes makes a block worse
    assert world.listed == []
    assert "Sync again after" in world.report.errors[0]
    world.now += timedelta(minutes=1)
    assert world.sync() == ids(4, 5, 1, 2, 3)


def test_a_person_can_sync_during_the_pause_after_a_block(world: World) -> None:
    world.failing = dict.fromkeys(ids(1, 2, 3), ErrorKind.BLOCKED)
    world.sync()
    world.now += timedelta(minutes=5)
    assert world.sync(after_block=True) == ids(1, 2, 3)
    assert world.sync(retry=True) == ids(1, 2, 3)


def test_a_blocked_playlist_list_starts_the_pause(world: World) -> None:
    world.blocked_lists = True
    world.sync()
    world.blocked_lists = False
    assert world.sync() == []
    world.now += timedelta(minutes=30)
    assert world.sync() == ids(1, 2, 3)


def test_an_original_without_english_is_not_fetched_again_after_deleting_it(world: World) -> None:
    world.lists[LIST] = [1]
    world.special[video_id(1)] = HINDI_ONLY
    world.sync()
    next((world.folder / "Watch these").iterdir()).unlink()
    world.now += timedelta(hours=2)
    assert world.sync() == []
    assert world.sync(save_english=False) == []


def test_every_kind_of_failure_has_its_own_tries(world: World) -> None:
    world.lists[LIST] = [1]
    world.failing = {video_id(1): ErrorKind.LIVE}
    for _day in range(5):
        world.sync()
        world.now += timedelta(days=1)
    world.failing = {video_id(1): ErrorKind.NO_CAPTIONS}
    world.sync()
    state = world.inbox.state(video_id(1))
    assert state == VideoState("no-captions", 1, world.now.isoformat(timespec="seconds"), 6)
    assert world.sync() == []
    assert (world.report.plan.waiting, world.report.plan.given_up) == (1, 0)


def test_a_reason_that_keeps_changing_also_ends(world: World) -> None:
    world.lists[LIST] = [1]
    tries = 0
    for hour in range(24 * 30):
        kind = ErrorKind.EMPTY if hour % 2 else ErrorKind.UNKNOWN
        world.failing = {video_id(1): kind}
        tries += len(world.sync())
        world.now += timedelta(hours=1)
    assert tries == 20
    assert world.report.plan.given_up == 1


def test_google_refused_for_one_video(world: World) -> None:
    """YouTube offers no translation here, so Google was the last hope for all of them."""
    calls = 0

    def google(_segments: object, _language: str) -> tuple[Segment, ...]:
        nonlocal calls
        calls += 1
        raise FetchError(ErrorKind.TRANSLATOR)

    world.translator = google
    for number in (1, 2, 3):
        world.special[video_id(number)] = HINDI_ONLY
    world.sync()
    world.now += timedelta(hours=1)
    assert world.sync() == ids(1)
    world.now += timedelta(hours=1)
    assert world.sync() == ids(2)
    assert calls == 3


def test_translation_refused_for_one_video_is_not_held_against_the_others(world: World) -> None:
    """After a refusal the other videos are not even asked for, and keep their tries."""
    asked: list[str] = []

    def refuse(video: str) -> tuple[Segment, ...]:
        asked.append(video)
        raise FetchError(ErrorKind.BLOCKED, "HTTP 429")

    for number in (1, 2, 3):
        track = replace(HINDI_ONLY, fetch_english=partial(refuse, video_id(number)))
        world.special[video_id(number)] = track
    assert world.sync() == ids(1, 2, 3)
    assert asked == ids(1)
    world.now += timedelta(hours=1)
    assert world.sync() == ids(1)
    assert [result.status for result in world.report.batch.results] == [Status.PARTIAL] * 3
    assert asked == ids(1, 1)
    world.now += timedelta(hours=1)
    assert world.sync() == ids(2)  # video 1 has to wait longer now
    assert asked == ids(1, 1, 2)
    third = world.inbox.state(video_id(3))
    assert third is not None and third.tries == 0


def test_a_folder_that_cannot_be_used_costs_no_requests(world: World) -> None:
    world.folder.write_text("a file is in the way")
    with pytest.raises(FileSafetyError):
        world.sync()
    assert world.listed == []
    world.folder.unlink()
    assert world.sync() == ids(1, 2, 3)


def test_a_file_that_cannot_be_written_is_never_given_up() -> None:
    result = Result(video_id(1), Status.FAILED, message="The folder path is too long.")
    state = None
    for _try in range(30):
        state = _next_state(result, state, START.isoformat())
    assert state is not None
    assert next_try(state) == START + timedelta(hours=168)


def test_a_note_about_a_video_is_not_its_transcript(world: World) -> None:
    world.folder.mkdir()
    header = f'---\nvideo_url: "https://youtu.be/{video_id(1)}"\nlanguage: "en"\n'
    (world.folder / "My thoughts.md").write_text(header + "companion_file: null\n---\nGood.\n")
    for name in ("notes.md", "old.md", "ai.txt", "my-notes.md"):
        (world.folder / f"Talk [{video_id(2)}].{name}").write_text("My own notes")
    assert world.sync(save_english=False) == ids(1, 2, 3)


def test_a_renamed_text_original_is_not_saved_twice(world: World) -> None:
    world.lists[LIST] = [1]
    world.special[video_id(1)] = HINDI_ONLY
    world.sync(file_format="txt")
    folder = world.folder / "Watch these"
    next(folder.iterdir()).rename(folder / "my note.txt")
    world.special[video_id(1)] = HINDI
    world.now += timedelta(hours=2)
    assert world.sync(file_format="txt") == ids(1)
    assert sorted(path.name[-7:] for path in folder.iterdir()) == [".en.txt", "ote.txt"]


def test_missing_english_is_fetched_later_next_to_the_moved_original(world: World) -> None:
    world.lists[LIST] = [1]
    world.special[video_id(1)] = HINDI_ONLY
    world.sync()
    (original,) = (world.folder / "Watch these").iterdir()
    before = original.read_bytes()
    course = world.folder / "Course"
    course.mkdir()
    moved = original.rename(course / "lesson.md")
    world.special[video_id(1)] = HINDI
    assert world.sync() == []
    world.now += timedelta(hours=2)
    assert world.sync() == ids(1)
    assert moved.read_bytes() == before
    english = find_saved(course, video_id(1), "md")
    assert list(english) == ["en"]
    assert 'companion_file: "lesson.md"' in english["en"].read_text("utf-8")
    assert len(list(course.iterdir())) == 2


def test_files_saved_before_the_playlist_was_remembered(world: World) -> None:
    """Someone upgrading from 0.1.1 has the videos in the main folder already."""
    from tubetext.core.pipeline import process_video

    process_video(video_id(2), BatchOptions(world.folder, "txt"), world.services())
    assert world.sync() == ids(1, 3)


def test_two_playlists_share_a_video(world: World) -> None:
    world.lists[OTHER] = [2, 9]
    Inbox(world.state).add(OTHER)
    assert world.sync() == ids(1, 2, 3, 9)
    assert [path.name[-18:-7] for path in (world.folder / "Other").iterdir()] == ids(9)


def test_one_bad_playlist_does_not_stop_the_others(world: World) -> None:
    del world.lists[LIST]
    world.lists[OTHER] = [9]
    Inbox(world.state).add(OTHER)
    assert world.sync() == ids(9)
    assert world.report.errors[0].startswith(f"{LIST}: YouTube doesn't show this playlist")
    assert world.listed == [LIST, OTHER]


def test_renamed_playlist_uses_its_old_folder(world: World) -> None:
    world.sync()
    world.titles[LIST] = "New name"
    world.lists[LIST].append(4)
    world.sync()
    assert [path.name for path in world.folder.iterdir()] == ["Watch these"]
    assert world.inbox.playlists[0].title == "New name"


# ---- the inbox file


def test_add_and_remove(tmp_path: Path) -> None:
    inbox = Inbox(tmp_path)
    inbox.add(LIST)
    with pytest.raises(InboxError, match="already"):
        inbox.add(LIST)
    with pytest.raises(LinkError):
        inbox.add("RDdQw4w9WgXcQ")
    with pytest.raises(InboxError, match="not in your inbox"):
        inbox.remove(OTHER)
    assert [item.playlist_id for item in Inbox(tmp_path).playlists] == [LIST]
    inbox.remove(LIST)
    assert Inbox(tmp_path).playlists == ()


def test_changes_of_two_programs_are_both_kept(world: World) -> None:
    """The window is open while a scheduled sync runs."""
    window = Inbox(world.state)

    def add(event: Event) -> None:
        if isinstance(event, VideoFinished) and event.index == 1:
            window.add(OTHER)

    world.sync(add)
    window.remove(LIST)
    inbox = Inbox(world.state)
    assert [item.playlist_id for item in inbox.playlists] == [OTHER]
    assert all(inbox.state(video) is not None for video in ids(1, 2, 3))


def test_inbox_in_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tubetext.core.inbox.LOCK_SECONDS", 0.1)
    with file_lock(tmp_path / "inbox.lock") as free:
        assert free
        with pytest.raises(InboxError, match="used by another TubeText"):
            Inbox(tmp_path).add(LIST)
    Inbox(tmp_path).add(LIST)


def test_unreadable_inbox_is_not_called_damaged(tmp_path: Path) -> None:
    (tmp_path / "inbox.json").mkdir()
    with pytest.raises(InboxError, match="can't be read"):
        Inbox(tmp_path)
    assert (tmp_path / "inbox.json").is_dir()


def test_the_inbox_has_a_limit(tmp_path: Path) -> None:
    inbox = Inbox(tmp_path)
    for number in range(20):
        inbox.add(f"PL{number:016}")
    with pytest.raises(InboxError, match="at most 20"):
        inbox.add(LIST)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{",
        "[]",
        '{"playlists": [], "videos": 5}',
        '{"playlists": [{"playlist_id": "../../x"}], "videos": {}}',
    ],
)
def test_damaged_inbox_is_kept_as_a_copy(tmp_path: Path, text: str) -> None:
    (tmp_path / "inbox.json").write_text(text, "utf-8")
    inbox = Inbox(tmp_path)
    assert inbox.playlists == ()
    assert inbox.notice is not None and "A copy was kept" in inbox.notice
    assert (tmp_path / "inbox.json.bak").read_text("utf-8") == text


def test_inbox_that_cannot_be_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Inbox(tmp_path).add(LIST)
    before = (tmp_path / "inbox.json").read_bytes()

    def held(self: Path, target: Path) -> Path:
        raise PermissionError(13, "in use", str(target))

    monkeypatch.setattr(config, "PATIENT_PAUSE", 0)
    monkeypatch.setattr(Path, "replace", held)
    with pytest.raises(InboxError, match="can't be saved"):
        Inbox(tmp_path).add(OTHER)
    assert (tmp_path / "inbox.json").read_bytes() == before
    assert list(tmp_path.glob("*.tmp")) == []


def test_inbox_in_a_folder_that_is_a_file(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x")
    # Windows says that there is no inbox yet, Linux that there can't be one.
    problem = "can't be saved" if os.name == "nt" else "can't be read"
    with pytest.raises(InboxError, match=problem):
        Inbox(tmp_path / "file").add(LIST)
    assert (tmp_path / "file").read_text() == "x"


@pytest.mark.parametrize("last", ["", "yesterday", "2025-01-24T07:30:00", "9999-12-31T23:59:59"])
def test_odd_times_in_the_file_never_block_a_video(last: str) -> None:
    due = next_try(VideoState("no-captions", 1, last))
    assert due is not None and due.tzinfo is not None


@pytest.mark.parametrize("kind", list(ErrorKind))
def test_every_failure_is_given_up_or_retried_with_growing_pauses(kind: ErrorKind) -> None:
    times = []
    for tries in range(1, 20):
        due = next_try(VideoState(kind.value, tries, START.isoformat()))
        if due is None:
            return
        times.append(due)
    assert kind in {ErrorKind.NETWORK, ErrorKind.BLOCKED}
    assert max(times) < START


def test_status_after_sync(world: World) -> None:
    world.sync()
    assert {result.status for result in world.report.batch.results} == {Status.SAVED}


def test_a_block_found_by_another_run_counts_too(world: World) -> None:
    Ledger(world.state).add_video(world.now, blocked=True)
    world.now += timedelta(minutes=10)
    assert world.sync() == []
    assert world.listed == []
    (error,) = world.report.errors
    assert "Sync again after" in error
    assert world.sync(after_block=True) == ids(1, 2, 3)
    world.now += timedelta(minutes=21)
    world.lists[LIST].append(4)
    assert world.sync() == ids(4)
