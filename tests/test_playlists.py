"""Tests for playlists: links, listing, planning and long playlists over several runs."""

import json
import re
import subprocess
import sys
import threading
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.conftest import ID, NOW, FakeEngine, make_meta, make_track
from tubetext.core import runner, ytdlp
from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.formatters import playlist_of
from tubetext.core.history import History
from tubetext.core.metadata import read_playlist
from tubetext.core.models import (
    BatchStopped,
    Event,
    ListedVideo,
    Playlist,
    PlaylistPlace,
    Result,
    Status,
    Track,
    VideoFinished,
    VideoJob,
)
from tubetext.core.pipeline import BatchOptions, Services, process_video
from tubetext.core.playlists import (
    first_jobs,
    only,
    parse_positions,
    plan_playlist,
    playlist_folder,
)
from tubetext.core.runner import BusyError, fetch_lock, list_playlists, run_batch
from tubetext.core.urls import (
    LOGIN_MESSAGE,
    MIX_MESSAGE,
    LinkError,
    check_playlist_id,
    parse_links,
    playlist_url,
)

LIST = "PLaaaaaaaaaaaaaaaa"
OTHER = "PLbbbbbbbbbbbbbbbb"
FIXTURE = Path(__file__).parent / "fixtures" / "playlist.json"
ENGLISH = make_track("en", "English")


def video_id(number: int) -> str:
    return f"video{number:06}"


def make_playlist(count: int = 3, title: str = "My list", list_id: str = LIST) -> Playlist:
    videos = tuple(ListedVideo(video_id(n), f"Title {n}", n) for n in range(1, count + 1))
    return Playlist(list_id, title, videos)


def services(engine: FakeEngine | None = None, **changes: Any) -> Services:
    engine = engine or FakeEngine([ENGLISH])
    return Services(make_meta, (engine,), lambda: NOW, wait=lambda *_: None, **changes)


# ---- links


@pytest.mark.parametrize(
    "link",
    [
        f"https://www.youtube.com/playlist?list={LIST}",
        f"youtube.com/playlist?list={LIST}&si=abc",
        f"https://m.youtube.com/playlist?list={LIST}",
        f"https://music.youtube.com/playlist?list={LIST}",
        f"https://www.youtube.com/watch?list={LIST}",
        f"https://www.youtube.com/embed/videoseries?list={LIST}",
        LIST,
    ],
)
def test_playlist_links(link: str) -> None:
    parsed = parse_links(link)
    assert (parsed.playlist_ids, parsed.video_ids, parsed.errors) == ((LIST,), (), ())


@pytest.mark.parametrize(
    "link",
    [f"https://www.youtube.com/watch?v={ID}&list={LIST}&index=4", f"youtu.be/{ID}?list={LIST}"],
)
def test_a_video_in_a_playlist_means_the_video_unless_asked(link: str) -> None:
    parsed = parse_links(link)
    assert (parsed.video_ids, parsed.playlist_ids, parsed.offered) == ((ID,), (), (LIST,))
    parsed = parse_links(link, whole_playlists=True)
    assert (parsed.video_ids, parsed.playlist_ids, parsed.offered) == ((), (LIST,), ())


@pytest.mark.parametrize(
    ("list_id", "message"),
    [
        ("RDdQw4w9WgXcQ", MIX_MESSAGE),
        ("RDMM", MIX_MESSAGE),
        ("ULdQw4w9WgXcQ", MIX_MESSAGE),
        ("WL", LOGIN_MESSAGE),
        ("LL", LOGIN_MESSAGE),
        ("LM", LOGIN_MESSAGE),
        ("PLshort", "Not a YouTube playlist link: PLshort"),
        ("PL../../../../etc", "Not a YouTube playlist link: PL../../../../etc"),
        (LIST + "%0A", f"Not a YouTube playlist link: {LIST}?"),
    ],
)
def test_lists_that_cannot_be_saved(list_id: str, message: str) -> None:
    parsed = parse_links(f"https://www.youtube.com/playlist?list={list_id}")
    assert (parsed.playlist_ids, parsed.errors) == ((), (message,))
    with_video = parse_links(f"https://www.youtube.com/watch?v={ID}&list={list_id}")
    assert (with_video.video_ids, with_video.offered, with_video.errors) == ((ID,), (), ())


def test_only_checked_playlist_ids_make_an_address() -> None:
    assert playlist_url(LIST) == f"https://www.youtube.com/playlist?list={LIST}"
    for bad in ("", "x", f"{LIST}&v=1", f"{LIST}\n", "https://evil.com", "PL" + "a" * 100):
        with pytest.raises(LinkError):
            check_playlist_id(bad)


# ---- reading the list


def test_real_listing() -> None:
    info = json.loads(FIXTURE.read_text("utf-8"))
    playlist = read_playlist(info["id"], info)
    assert playlist.title == "Example playlist"
    assert playlist.channel == "Example Channel 1"
    assert [video.position for video in playlist.videos] == list(range(1, 10))
    assert playlist.videos[0] == ListedVideo("FAKEvid0001", "Example video 001", 1, 97)
    assert (playlist.total, playlist.missing, playlist.duplicates) == (9, 0, 0)


def test_odd_entries() -> None:
    entries: list[Any] = [
        {"id": video_id(1), "title": "One\n---\x00", "duration": 10.5},
        {"id": video_id(1), "title": "One again"},
        None,
        {"id": "../../evil", "title": "x"},
        {"id": video_id(2), "title": "[Private video]"},
        {"id": video_id(3), "title": "[Deleted video]"},
        {"id": video_id(4), "title": "Soon", "live_status": "is_upcoming"},
        {"id": video_id(5), "title": None, "duration": float("inf")},
        {"id": video_id(6), "title": "For members", "availability": "subscriber_only"},
        {"id": video_id(7), "title": "Was live", "live_status": "was_live"},
    ]
    playlist = read_playlist(LIST, {"title": None, "entries": entries, "playlist_count": 12})
    assert playlist.title == LIST
    assert [(video.video_id, video.position, video.problem) for video in playlist.videos] == [
        (video_id(1), 1, None),
        (video_id(2), 5, ErrorKind.PRIVATE),
        (video_id(3), 6, ErrorKind.UNAVAILABLE),
        (video_id(4), 7, ErrorKind.LIVE),
        (video_id(5), 8, None),
        (video_id(6), 9, ErrorKind.MEMBERS_ONLY),
        (video_id(7), 10, None),
    ]
    assert playlist.videos[0].title == "One ---"
    assert playlist.videos[4].title == video_id(5)
    assert (playlist.duplicates, playlist.missing) == (1, 4)


@pytest.mark.parametrize("info", [{}, {"entries": []}, {"entries": "abc"}, {"entries": [None]}])
def test_empty_playlist(info: dict[str, Any]) -> None:
    with pytest.raises(FetchError) as error:
        read_playlist(LIST, info)
    assert error.value.kind is ErrorKind.EMPTY_PLAYLIST


class FakeYdl:
    """Stands in for yt-dlp and records what it was asked for."""

    answer: Any = None
    requests: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    seen: list[Any]

    def __init__(self, options: dict[str, Any]) -> None:
        FakeYdl.seen = [options]

    def urlopen(self, request: Any) -> str:
        FakeYdl.seen.append(request)
        return "answer"

    def extract_info(self, url: str, download: bool) -> Any:
        FakeYdl.seen.append((url, download))
        for request in self.requests:
            self.urlopen(request)
        for warning in self.warnings:
            FakeYdl.seen[0]["logger"].warning(warning)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def close(self) -> None:
        FakeYdl.seen.append("closed")


GOOD = {"_type": "playlist", "extractor_key": "YoutubeTab", "id": LIST, "entries": []}


@pytest.fixture
def fake_ydl(monkeypatch: pytest.MonkeyPatch) -> type[FakeYdl]:
    fake = type("Fake", (FakeYdl,), {"answer": GOOD})
    monkeypatch.setattr(ytdlp.yt_dlp, "YoutubeDL", fake)
    return fake


def test_listing_opens_no_video(fake_ydl: type[FakeYdl]) -> None:
    assert ytdlp.list_playlist(LIST) == GOOD
    options, asked, closed = FakeYdl.seen
    assert asked == (f"https://www.youtube.com/playlist?list={LIST}", False)
    assert closed == "closed"
    assert options["allowed_extractors"] == ["youtube:tab"]
    assert options["extract_flat"] is True
    assert options["playlist_items"] == "1:1000"
    assert options["cookiefile"] is None and options["js_runtimes"] == {}


@pytest.mark.parametrize("bad", ["", "https://evil.com", ID, "RDdQw4w9WgXcQ"])
def test_listing_refuses_anything_but_a_playlist_id(fake_ydl: type[FakeYdl], bad: str) -> None:
    FakeYdl.seen = []
    with pytest.raises(LinkError):
        ytdlp.list_playlist(bad)
    assert FakeYdl.seen == []


@pytest.mark.parametrize(
    ("answer", "warnings", "kind"),
    [
        ("The playlist does not exist.", (), ErrorKind.NO_PLAYLIST),
        ("YouTube said: This playlist is private", (), ErrorKind.NO_PLAYLIST),
        ("HTTP Error 429: Too Many Requests", (), ErrorKind.BLOCKED),
        ("getaddrinfo failed", (), ErrorKind.NETWORK),
        ("something new", (), ErrorKind.UNKNOWN),
        (GOOD, ("page 3: HTTP Error 429: Too Many Requests",), ErrorKind.BLOCKED),
        (GOOD, ("page 3: timed out",), ErrorKind.NETWORK),
        ({**GOOD, "_type": "url"}, (), ErrorKind.NO_PLAYLIST),
        ({**GOOD, "id": OTHER}, (), ErrorKind.UNKNOWN),
        ({**GOOD, "extractor_key": "Generic"}, (), ErrorKind.UNKNOWN),
        (None, (), ErrorKind.NO_PLAYLIST),
    ],
)
def test_listing_failures(
    fake_ydl: type[FakeYdl], answer: Any, warnings: tuple[str, ...], kind: ErrorKind
) -> None:
    fake_ydl.answer = ytdlp.YoutubeDLError(answer) if isinstance(answer, str) else answer
    fake_ydl.warnings = warnings
    with pytest.raises(FetchError) as error:
        ytdlp.list_playlist(LIST)
    assert error.value.kind is kind
    assert FakeYdl.seen[-1] == "closed"


def test_listing_only_talks_to_youtube(fake_ydl: type[FakeYdl]) -> None:
    fake_ydl.requests = ("https://evil.com/page",)
    with pytest.raises(FetchError, match="address not allowed"):
        ytdlp.list_playlist(LIST)
    assert "https://evil.com/page" not in FakeYdl.seen


def test_listing_requests_are_limited(fake_ydl: type[FakeYdl]) -> None:
    page = SimpleNamespace(url="https://www.youtube.com/youtubei/v1/browse")
    fake_ydl.requests = (page,) * 100  # type: ignore[assignment]
    with pytest.raises(FetchError):
        ytdlp.list_playlist(LIST)
    assert FakeYdl.seen.count(page) == ytdlp.MAX_LIST_REQUESTS


def test_the_real_ytdlp_accepts_the_options() -> None:
    client = ytdlp.yt_dlp.YoutubeDL(ytdlp.playlist_options(ytdlp.YtDlpLog()))
    names = [extractor.IE_NAME for extractor in client._ies.values()]
    client.close()
    assert "youtube:tab" in names
    assert "generic" not in names and "youtube" not in names


# ---- folders


@pytest.mark.parametrize(
    "title", ["../../evil", "CON", "a" * 500, "...", "C:\\Windows", "कविता: भाग १", "\x00", ".git"]
)
def test_folder_is_inside_the_chosen_one(tmp_path: Path, title: str) -> None:
    folder = playlist_folder(tmp_path, make_playlist(title=title))
    assert folder.parent == tmp_path
    assert len(folder.name) <= 60
    folder.mkdir()
    assert folder.resolve().parent == tmp_path.resolve()


@pytest.mark.parametrize("file_format", ["md", "txt"])
def test_renamed_playlist_keeps_its_folder(tmp_path: Path, file_format: str) -> None:
    old = make_playlist(title="Old name")
    plan = plan_playlist(old, tmp_path, file_format, True, History(tmp_path / "state"))
    options = BatchOptions(tmp_path, file_format)
    process_video(plan.jobs[0], options, services())
    renamed = replace(old, title="New name (https://www.youtube.com/playlist?list=PLx), video 1")
    assert playlist_folder(tmp_path, renamed) == tmp_path / "Old name"
    # Another playlist that has the same name must not end up in the same folder.
    same_name = make_playlist(title="Old name", list_id=OTHER)
    assert playlist_folder(tmp_path, same_name) == tmp_path / "Old name (2)"


def test_place_in_the_playlist_is_saved(tmp_path: Path) -> None:
    place = PlaylistPlace(LIST, 'Evil"\n---\nplaylist_id: "x', 7)
    for file_format in ("md", "txt"):
        job = VideoJob(ID, tmp_path / "x", place)
        result = process_video(job, BatchOptions(tmp_path, file_format), services())
        text = result.files[0].read_text("utf-8-sig")
        assert playlist_of(text) == LIST
        if file_format == "md":
            assert text.split("\n").count("---") == 2
            assert 'playlist_position: "7"\n' in text
        else:
            assert text.count(f"(https://www.youtube.com/playlist?list={LIST}), video 7\n") == 1


@pytest.mark.parametrize("text", ["", "notes", "---\nx", "---\n---\n", "Title: x\nPlaylist: y\n"])
def test_files_without_a_playlist(text: str) -> None:
    assert playlist_of(text) is None


# ---- planning


@pytest.mark.parametrize(
    ("text", "expected"),
    [("1-3,5", [1, 2, 3, 5]), ("8-", [8, 9]), ("-2", [1, 2]), ("4", [4]), (" 1 , 9 ", [1, 9])],
)
def test_positions(text: str, expected: list[int]) -> None:
    assert [number for number in range(1, 10) if parse_positions(text)(number)] == expected


@pytest.mark.parametrize("text", ["", "a", "3-1", "0", "1-2-3", "-", "1,,2", "१"])
def test_bad_positions(text: str) -> None:
    with pytest.raises(ValueError, match="Can't read this choice"):
        parse_positions(text)


def test_plan_puts_failures_last_and_skips_what_is_saved(tmp_path: Path) -> None:
    playlist = make_playlist(6)
    history = History(tmp_path / "state")
    for number, minute in ((1, 30), (2, 10)):
        failed = Result(video_id(number), Status.FAILED, error=ErrorKind.NO_CAPTIONS)
        history.record(failed, datetime(2026, 12, 1, 10, minute, tzinfo=UTC))
    process_video(VideoJob(video_id(3), tmp_path / "My list"), BatchOptions(tmp_path), services())
    bad = replace(playlist.videos[4], problem=ErrorKind.PRIVATE)
    playlist = replace(playlist, videos=(*playlist.videos[:4], bad, playlist.videos[5]))
    plan = plan_playlist(playlist, tmp_path, "md", True, history)
    assert plan.complete == {video_id(3)}
    assert [job.video_id for job in plan.jobs] == [video_id(n) for n in (4, 6, 2, 1)]
    assert plan.jobs[0].playlist == PlaylistPlace(LIST, "My list", 4)
    forced = plan_playlist(playlist, tmp_path, "md", True, history, force=True)
    assert [job.video_id for job in forced.jobs] == [video_id(n) for n in (1, 2, 3, 4, 6)]
    chosen = plan_playlist(
        playlist, tmp_path, "md", True, history, positions=parse_positions("1-4")
    )
    assert [job.video_id for job in chosen.jobs] == [video_id(n) for n in (4, 2, 1)]


def test_first_jobs_keeps_every_video_once(tmp_path: Path) -> None:
    history = History(tmp_path / "state")
    plans = [
        plan_playlist(make_playlist(4), tmp_path, "md", True, history),
        plan_playlist(make_playlist(6, "Other", OTHER), tmp_path, "md", True, history),
    ]
    jobs, left = first_jobs([video_id(2), ID], plans, 5)
    assert [job.video_id for job in jobs] == [video_id(2), ID, *map(video_id, (1, 3, 4))]
    assert jobs[0].folder is None
    assert left == 2
    assert [job.video_id for job in only(plans[0], {video_id(3)}).jobs] == [video_id(3)]


class Picky(FakeEngine):
    """An engine for which some videos never have captions."""

    def __init__(self, bad: set[str]) -> None:
        super().__init__([ENGLISH])
        self.bad = bad

    def list_tracks(self, video_id: str) -> tuple[Track, ...]:
        super().list_tracks(video_id)
        if video_id in self.bad:
            raise FetchError(ErrorKind.NO_CAPTIONS)
        return self.tracks


def test_a_long_playlist_goes_on_even_if_many_videos_never_work(tmp_path: Path) -> None:
    """60 videos without captions must not block the 30 behind them."""
    playlist = make_playlist(90)
    engine = Picky({video_id(n) for n in range(1, 61)})
    state = tmp_path / "state"
    for _run in range(2):
        plan = plan_playlist(playlist, tmp_path, "md", True, History(state))
        jobs, _left = first_jobs((), [plan], 50)
        run_batch(jobs, BatchOptions(tmp_path), services(engine), lambda _event: None, state)
    assert len(engine.calls) == 100
    assert len(set(engine.calls)) == 90
    assert len(list((tmp_path / "My list").iterdir())) == 30


def test_a_playlist_that_changed_only_fetches_what_is_new(tmp_path: Path) -> None:
    state, engine = tmp_path / "state", FakeEngine([ENGLISH])

    def run(playlist: Playlist) -> list[str]:
        engine.calls.clear()
        plan = plan_playlist(playlist, tmp_path, "md", True, History(state))
        run_batch(plan.jobs, BatchOptions(tmp_path), services(engine), lambda _e: None, state)
        return list(engine.calls)

    playlist = make_playlist(3)
    assert len(run(playlist)) == 3
    videos = (ListedVideo(video_id(9), "New first", 1), *playlist.videos[1:])
    assert run(replace(playlist, videos=videos, title="Renamed")) == [video_id(9)]
    assert len(list((tmp_path / "My list").iterdir())) == 4  # nothing was deleted


# ---- history


def test_history_survives_and_forgets_success(tmp_path: Path) -> None:
    history = History(tmp_path)
    failed = Result(ID, Status.FAILED, error=ErrorKind.NETWORK)
    history.record(failed)
    history.record(failed)
    history.record(Result(video_id(1), Status.PARTIAL))
    history.record(Result(video_id(2), Status.SAVED))
    again = History(tmp_path)
    failure = again.failure(ID)
    assert failure is not None and (failure.kind, failure.tries) == ("network", 2)
    partial = again.failure(video_id(1))
    assert partial is not None and partial.kind == "no-english"
    assert again.failure(video_id(2)) is None
    again.record(Result(ID, Status.SAVED))
    assert History(tmp_path).failure(ID) is None


@pytest.mark.parametrize("text", ["", "[]", "{", '{"videos": 5}', '{"videos": {"x": 1}}', "\x00"])
def test_damaged_history_starts_again(tmp_path: Path, text: str) -> None:
    (tmp_path / "history.json").write_text(text, "utf-8")
    history = History(tmp_path)
    assert history.failure(ID) is None
    history.record(Result(ID, Status.FAILED, error=ErrorKind.EMPTY))
    assert History(tmp_path).failure(ID) is not None


def test_history_has_a_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tubetext.core.history.MAX_ENTRIES", 3)
    history = History(tmp_path)
    for number in range(5):
        history.record(Result(video_id(number), Status.FAILED, error=ErrorKind.LIVE))
    kept = History(tmp_path)
    assert [kept.failure(video_id(number)) is not None for number in range(5)] == [
        False,
        False,
        True,
        True,
        True,
    ]


# ---- one fetch at a time


def test_only_one_fetch_at_a_time(tmp_path: Path) -> None:
    with fetch_lock(tmp_path):
        with pytest.raises(BusyError, match="already fetching"), fetch_lock(tmp_path):
            pytest.fail("got the lock twice")
        with pytest.raises(BusyError):
            run_batch([ID], BatchOptions(tmp_path), services(), lambda _event: None, tmp_path)
    with fetch_lock(tmp_path):
        pass  # free again


def test_a_program_that_was_killed_frees_the_lock(tmp_path: Path) -> None:
    code = (
        "import sys, time\nfrom pathlib import Path\n"
        "from tubetext.core.runner import fetch_lock\n"
        "with fetch_lock(Path(sys.argv[1])):\n    print('locked', flush=True)\n    time.sleep(60)\n"
    )
    process = subprocess.Popen(  # noqa: S603 - our own script
        [sys.executable, "-c", code, str(tmp_path)], stdout=subprocess.PIPE, text=True
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "locked"
        with pytest.raises(BusyError), fetch_lock(tmp_path):
            pytest.fail("got the lock while the other program holds it")
    finally:
        process.kill()
        process.communicate()
    with fetch_lock(tmp_path):
        pass


def test_without_a_state_folder_fetching_still_works(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    batch = run_batch([ID], BatchOptions(tmp_path), services(), lambda _event: None, blocker)
    assert batch.results[0].status is Status.SAVED


# ---- running


def test_listing_pauses_and_stops_at_a_block(tmp_path: Path) -> None:
    waits: list[float] = []
    asked: list[str] = []

    def answer(playlist_id: str) -> Playlist:
        asked.append(playlist_id)
        if len(asked) == 2:
            raise FetchError(ErrorKind.NO_PLAYLIST)
        if len(asked) == 3:
            raise FetchError(ErrorKind.BLOCKED)
        return make_playlist()

    fake = replace(services(playlist=answer), wait=lambda _stop, seconds: waits.append(seconds))
    ids = [f"PL{number:016}" for number in range(5)]
    playlists, errors = list_playlists(ids, fake, (2, 4), tmp_path)
    assert (len(playlists), asked) == (1, ids[:3])
    assert len(waits) == 2 and all(2 <= seconds <= 4 for seconds in waits)
    assert errors[0].startswith(f"Playlist {ids[1]}: YouTube doesn't show this playlist")
    assert "temporarily blocking" in errors[1]


def test_stop_during_the_first_pause(tmp_path: Path) -> None:
    stop = threading.Event()
    events: list[Event] = []
    engine = FakeEngine([ENGLISH])
    fake = replace(services(engine), wait=lambda event, _seconds: event.set())
    batch = run_batch(
        [ID], BatchOptions(tmp_path), fake, events.append, tmp_path, stop, pause_first=True
    )
    assert batch.not_processed == (ID,)
    assert events == [BatchStopped("Stopped.", (ID,))]
    assert engine.calls == []


def test_skipped_videos_leave_the_history_alone(tmp_path: Path) -> None:
    options = BatchOptions(tmp_path / "out")
    events: list[Event] = []
    for _run in range(2):
        run_batch([ID], options, services(), events.append, tmp_path)
    results = [event.result.status for event in events if isinstance(event, VideoFinished)]
    assert results == [Status.SAVED, Status.SKIPPED]
    assert not (tmp_path / "history.json").exists()


def test_playlists_must_be_set_up(tmp_path: Path) -> None:
    playlists, errors = list_playlists([LIST], services(), (2, 4), tmp_path)
    assert playlists == []
    assert re.match(f"Playlist {LIST}: Something unexpected", errors[0])


def test_lock_file_name_is_fixed(tmp_path: Path) -> None:
    with fetch_lock(tmp_path):
        assert [path.name for path in tmp_path.iterdir()] == [runner.LOCK_NAME]
