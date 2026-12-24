"""Tests for playlists: links, listing, planning and long playlists over several runs."""

import io
import json
import re
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.conftest import ID, NOW, FakeEngine, make_meta, make_track
from tubetext.core import runner, ytdlp
from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.formatters import FORMATS, playlist_of
from tubetext.core.history import History
from tubetext.core.ledger import Ledger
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
from tubetext.core.pipeline import STOPPED_MESSAGE, BatchOptions, Services, process_video
from tubetext.core.playlists import (
    Links,
    Plan,
    PlaylistFolders,
    first_jobs,
    only,
    parse_positions,
    plan_playlist,
    plan_run,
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
    arrives_at: str = "https://www.youtube.com/"
    seen: list[Any]

    def __init__(self, options: dict[str, Any]) -> None:
        FakeYdl.seen = [options]

    def urlopen(self, request: Any) -> Any:
        FakeYdl.seen.append(request)
        return SimpleNamespace(url=self.arrives_at)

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
    assert ytdlp.list_playlist(LIST) == {**GOOD, ytdlp.CUT_SHORT: False}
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


@pytest.mark.parametrize(("listed", "cut_short"), [(9, False), (98, True), (200, True)])
def test_an_empty_page_is_only_suspicious_after_a_full_one(
    fake_ydl: type[FakeYdl], listed: int, cut_short: bool
) -> None:
    fake_ydl.answer = {**GOOD, "entries": [{}] * listed}
    fake_ydl.warnings = ("page 2: Incomplete data received",)
    assert ytdlp.list_playlist(LIST) == {**fake_ydl.answer, ytdlp.CUT_SHORT: cut_short}


def test_listing_only_talks_to_youtube(fake_ydl: type[FakeYdl]) -> None:
    fake_ydl.requests = ("https://evil.com/page",)
    with pytest.raises(FetchError, match="address not allowed"):
        ytdlp.list_playlist(LIST)
    assert "https://evil.com/page" not in FakeYdl.seen


@pytest.mark.parametrize(
    ("address", "kind"),
    [
        ("https://evil.com/", ErrorKind.UNKNOWN),
        ("https://www.google.com/sorry/index", ErrorKind.BLOCKED),
    ],
)
def test_listing_refuses_answers_from_elsewhere(
    fake_ydl: type[FakeYdl], address: str, kind: ErrorKind
) -> None:
    fake_ydl.requests = ("https://www.youtube.com/playlist",)
    fake_ydl.arrives_at = address
    with pytest.raises(FetchError) as error:
        ytdlp.list_playlist(LIST)
    assert error.value.kind is kind


def listed_page(ids: Sequence[int], more: bool) -> str:
    """Return a playlist page as YouTube sends it, shortened to what yt-dlp reads."""
    contents: list[Any] = [
        {
            "playlistVideoRenderer": {
                "videoId": video_id(number),
                "title": {"runs": [{"text": f"Title {number}"}]},
                "lengthSeconds": "60",
            }
        }
        for number in ids
    ]
    if more:
        token = {"token": "TOKEN", "request": "CONTINUATION_REQUEST_TYPE_BROWSE"}
        address = {"webCommandMetadata": {"apiUrl": "/youtubei/v1/browse"}}
        endpoint = {"continuationCommand": token, "commandMetadata": address}
        contents.append({"continuationItemRenderer": {"continuationEndpoint": endpoint}})
    items = [{"playlistVideoListRenderer": {"playlistId": LIST, "contents": contents}}]
    section = {"sectionListRenderer": {"contents": [{"itemSectionRenderer": {"contents": items}}]}}
    tabs = [{"tabRenderer": {"selected": True, "content": section}}]
    data = {
        "metadata": {"playlistMetadataRenderer": {"title": "My list"}},
        "contents": {"twoColumnBrowseResultsRenderer": {"tabs": tabs}},
    }
    return f"<html><script>var ytInitialData = {json.dumps(data)};</script></html>"


@pytest.mark.parametrize("more", [False, True])
def test_the_real_ytdlp_reads_a_page_and_notices_a_missing_one(
    monkeypatch: pytest.MonkeyPatch, more: bool
) -> None:
    """The second page answers, but without videos. A short list must not pass as complete."""

    def answer(_client: Any, request: Any) -> Any:
        url = request if isinstance(request, str) else request.url
        browse = "/browse" in url
        body = '{"responseContext": {}}' if browse else listed_page(range(1, 101), more)
        headers = {"Content-Type": "application/json" if browse else "text/html; charset=utf-8"}
        return ytdlp.yt_dlp.networking.Response(io.BytesIO(body.encode()), url, headers)

    monkeypatch.setattr(ytdlp.yt_dlp.YoutubeDL, "urlopen", answer)
    real = ytdlp.playlist_options
    monkeypatch.setattr(
        ytdlp, "playlist_options", lambda log: {**real(log), "sleep_interval_requests": 0}
    )
    playlist = read_playlist(LIST, ytdlp.list_playlist(LIST))
    assert (len(playlist.videos), playlist.cut_short) == (100, more)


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


def playlist_folder(root: Path, playlist: Playlist) -> Path:
    return PlaylistFolders(root).folder(playlist)


def make_plan(
    playlist: Playlist,
    options: BatchOptions,
    history: History,
    positions: Callable[[int], bool] = lambda _position: True,
) -> Plan:
    folder = playlist_folder(options.folder, playlist)
    return plan_playlist(playlist, folder, options, history, positions)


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


@pytest.mark.parametrize("file_format", FORMATS)
def test_renamed_playlist_keeps_its_folder(tmp_path: Path, file_format: str) -> None:
    old = make_playlist(title="Old name")
    plan = make_plan(old, BatchOptions(tmp_path, file_format), History(tmp_path / "state"))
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
    plan = make_plan(playlist, BatchOptions(tmp_path), history)
    assert plan.complete == {video_id(3)}
    assert [job.video_id for job in plan.jobs] == [video_id(n) for n in (4, 6, 2, 1)]
    assert plan.jobs[0].playlist == PlaylistPlace(LIST, "My list", 4)
    forced = make_plan(playlist, BatchOptions(tmp_path, force=True), history)
    assert [job.video_id for job in forced.jobs] == [video_id(n) for n in (1, 2, 3, 4, 6)]
    chosen = make_plan(playlist, BatchOptions(tmp_path), history, positions=parse_positions("1-4"))
    assert [job.video_id for job in chosen.jobs] == [video_id(n) for n in (4, 2, 1)]


def test_first_jobs_keeps_every_video_once(tmp_path: Path) -> None:
    history = History(tmp_path / "state")
    plans = [
        make_plan(make_playlist(4), BatchOptions(tmp_path), history),
        make_plan(make_playlist(6, "Other", OTHER), BatchOptions(tmp_path), history),
    ]
    jobs, left = first_jobs(Links((VideoJob(video_id(2)), VideoJob(ID))), plans, 5)
    assert [job.video_id for job in jobs] == [video_id(2), ID, *map(video_id, (1, 3, 4))]
    assert jobs[0].folder == tmp_path / "My list"  # it belongs to the playlist
    assert jobs[1].folder is None
    assert left == 2
    assert [job.video_id for job in only(plans[0], {video_id(3)}).jobs] == [video_id(3)]


def ids_of(jobs: Sequence[VideoJob]) -> list[str]:
    return [job.video_id for job in jobs]


def test_saved_links_leave_room_for_the_playlist(tmp_path: Path) -> None:
    """Fifty pasted links that are saved already must not use up every run."""
    options, history = BatchOptions(tmp_path), History(tmp_path / "state")
    pasted = [video_id(number) for number in (101, 102, 103)]
    for item in pasted[:2]:
        process_video(item, options, services())
    history.record(Result(pasted[2], Status.FAILED, error=ErrorKind.NO_CAPTIONS))
    links, plans = plan_run([make_playlist(3)], pasted, options, history)
    assert (ids_of(links.jobs), links.saved) == ([pasted[2]], 2)
    jobs, left = first_jobs(links, plans, 3)
    assert ids_of(jobs) == [video_id(1), video_id(2), video_id(3)]
    assert left == 1  # the one that failed before comes last
    again = replace(options, force=True)
    links, _plans = plan_run([make_playlist(3)], pasted, again, history)
    assert (ids_of(links.jobs), links.saved) == (pasted, 0)


def test_a_link_that_is_also_in_the_playlist_is_saved_once(tmp_path: Path) -> None:
    options, history = BatchOptions(tmp_path), History(tmp_path / "state")
    for expected in ([video_id(1)], []):
        links, plans = plan_run([make_playlist(1)], [video_id(1)], options, history)
        jobs, _left = first_jobs(links, plans, 50)
        assert ids_of(jobs) == expected
        for job in jobs:
            process_video(job, options, services())
    assert [path.name for path in tmp_path.iterdir()] == ["My list"]


def test_two_new_playlists_with_one_name_get_two_folders(tmp_path: Path) -> None:
    lists = [make_playlist(2), make_playlist(4, "My list", OTHER)]
    options, history = BatchOptions(tmp_path), History(tmp_path / "state")
    for _run in range(2):
        _links, plans = plan_run(lists, [], options, history)
        assert [plan.folder.name for plan in plans] == ["My list", "My list (2)"]
        for plan in plans:
            process_video(plan.jobs[-1], options, services())


def test_folder_is_found_among_many_other_files(tmp_path: Path) -> None:
    """A folder that already had many single videos from an earlier version."""
    home = tmp_path / "My list"
    home.mkdir()
    for number in range(70):
        (home / f"A [{video_id(100 + number)}].en.md").write_text("---\ntitle: x\n---\n", "utf-8")
    playlist = make_playlist(2)
    process_video(
        VideoJob(video_id(1), home, PlaylistPlace(LIST, "x", 1)), BatchOptions(tmp_path), services()
    )
    assert playlist_folder(tmp_path, replace(playlist, title="Renamed")) == home
    assert playlist_folder(tmp_path, make_playlist(2, "My list", OTHER)).name == "My list (2)"


def test_a_copied_file_does_not_move_the_playlist(tmp_path: Path) -> None:
    home, best = tmp_path / "My list", tmp_path / "Best of"
    for number in (1, 2):
        job = VideoJob(video_id(number), home, PlaylistPlace(LIST, "My list", number))
        (saved,) = process_video(job, BatchOptions(tmp_path), services()).files
    best.mkdir()
    (best / saved.name).write_bytes(saved.read_bytes())
    assert playlist_folder(tmp_path, make_playlist(2, "Renamed")) == home
    # Not even if the other folder has the name of the playlist.
    assert playlist_folder(tmp_path, make_playlist(2, "Best of")) == home


def test_only_our_files_are_opened_to_find_a_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chosen folder may be a big notes folder."""
    (tmp_path / "Notes").mkdir()
    for number in range(20):
        (tmp_path / "Notes" / f"note {number}.md").write_text("my note", "utf-8")
    monkeypatch.setattr(Path, "open", lambda *_args, **_options: pytest.fail("a note was opened"))
    assert playlist_folder(tmp_path, make_playlist()) == tmp_path / "My list"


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
        plan = make_plan(playlist, BatchOptions(tmp_path), History(state))
        jobs, _left = first_jobs(Links(), [plan], 50)
        run_batch(jobs, BatchOptions(tmp_path), services(engine), lambda _event: None, state)
    assert len(engine.calls) == 100
    assert len(set(engine.calls)) == 90
    assert len(list((tmp_path / "My list").iterdir())) == 30


def test_a_playlist_that_changed_only_fetches_what_is_new(tmp_path: Path) -> None:
    state, engine = tmp_path / "state", FakeEngine([ENGLISH])

    def run(playlist: Playlist) -> list[str]:
        engine.calls.clear()
        plan = make_plan(playlist, BatchOptions(tmp_path), History(state))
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


ENDLESS = f'{{"videos": {{"{ID}": {{"kind": "x", "tries": 1e999, "last": ""}}}}}}'


@pytest.mark.parametrize(
    "text", ["", "[]", "{", '{"videos": 5}', '{"videos": {"x": 1}}', "\x00", ENDLESS]
)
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
    assert str(errors[0]).startswith(f"Playlist {ids[1]}: YouTube doesn't show this playlist")
    assert "temporarily blocking" in str(errors[1])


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


def test_only_a_few_playlists_are_looked_up_in_one_run(tmp_path: Path) -> None:
    asked: list[str] = []

    def answer(playlist_id: str) -> Playlist:
        asked.append(playlist_id)
        return make_playlist()

    fake = replace(services(playlist=answer), wait=lambda _stop, _seconds: None)
    ids = [f"PL{number:016}" for number in range(500)]
    playlists, errors = list_playlists(ids, fake, (2, 4), tmp_path)
    assert (len(playlists), len(asked)) == (runner.MAX_PLAYLISTS, runner.MAX_PLAYLISTS)
    assert [str(error) for error in errors] == [
        "That's 500 playlists. Only the first 20 are looked up in one run."
    ]


def test_playlists_must_be_set_up(tmp_path: Path) -> None:
    playlists, errors = list_playlists([LIST], services(), (2, 4), tmp_path)
    assert playlists == []
    assert re.match(f"Playlist {LIST}: Something unexpected", str(errors[0]))


def test_lock_file_name_is_fixed(tmp_path: Path) -> None:
    with fetch_lock(tmp_path):
        assert [path.name for path in tmp_path.iterdir()] == [runner.LOCK_NAME]


# ---- runs one after another


def test_short_runs_keep_their_distance(tmp_path: Path) -> None:
    waits: list[float] = []
    engine = FakeEngine([make_track("en", "English")])
    services = Services(
        make_meta,
        (engine,),
        lambda: NOW,
        wait=lambda _stop, seconds: waits.append(seconds),
        playlist=lambda playlist_id: Playlist(playlist_id, "T", ()),
    )
    options = BatchOptions(tmp_path / "out", delay_seconds=(50, 60))
    state = tmp_path / "state"

    def run(*videos: str) -> None:
        run_batch(videos, options, services, lambda _event: None, state)

    run(video_id(1))
    assert waits == []  # nothing was asked for before
    run(video_id(2))
    assert len(waits) == 1
    assert 40 < waits[0] <= 60
    run(video_id(1), video_id(2))  # all there: nothing is asked for, so nobody waits
    assert len(waits) == 1
    list_playlists([LIST], services, options.delay_seconds, state)
    assert len(waits) == 2


def test_a_look_up_that_crashes_counts(tmp_path: Path) -> None:
    def crash(_playlist_id: str) -> Playlist:
        raise TypeError("yt-dlp stumbled")

    services = Services(make_meta, (), lambda: NOW, wait=lambda *_: None, playlist=crash)
    for left in (39, 38):
        playlists, errors = list_playlists([LIST], services, (0, 0), tmp_path)
        assert playlists == []
        assert "yt-dlp" not in str(errors[0])
        assert Ledger(tmp_path).playlists_left() == left


def test_a_playlist_inside_a_course_is_found_again(tmp_path: Path) -> None:
    services = Services(make_meta, (FakeEngine([make_track("en", "English")]),), lambda: NOW)
    video = ListedVideo(video_id(1), "One", 1)
    playlist = Playlist(LIST, "Lectures", (video,))
    course = tmp_path / "Course"
    folder = playlist_folder(course, playlist)
    assert folder == course / "Lectures"
    place = PlaylistPlace(LIST, "Lectures", 1)
    process_video(VideoJob(video.video_id, folder, place), BatchOptions(tmp_path), services)
    assert playlist_folder(tmp_path, playlist) == folder
    plan = make_plan(playlist, BatchOptions(tmp_path), History(tmp_path / "state"))
    assert plan.jobs == ()


def test_an_archive_does_not_win_over_the_folder_in_use(tmp_path: Path) -> None:
    services = Services(
        make_meta,
        (FakeEngine([make_track("en", "English")]),),
        lambda: NOW,
        wait=lambda *_: None,
    )
    place = PlaylistPlace(LIST, "Lectures", 1)
    playlist = Playlist(LIST, "Lectures", (ListedVideo(video_id(9), "Nine", 1),))
    archive, current = tmp_path / "Archive" / "Lectures", tmp_path / "Lectures"
    for number, folder in [(1, archive), (2, archive), (3, archive), (9, current)]:
        process_video(VideoJob(video_id(number), folder, place), BatchOptions(tmp_path), services)
    assert playlist_folder(tmp_path, playlist) == current


def test_stop_during_the_pause_before_the_first_video_asks_for_nothing(tmp_path: Path) -> None:
    engine, stop, events = FakeEngine([make_track("en", "English")]), threading.Event(), []
    stops = [False, True]

    def wait(_stop: threading.Event, _seconds: float) -> None:
        if stops.pop():
            stop.set()

    services = Services(make_meta, (engine,), lambda: NOW, wait=wait)
    options = BatchOptions(tmp_path / "out", delay_seconds=(50, 60))
    run_batch([video_id(1)], options, services, events.append, tmp_path)
    events.clear()
    videos = [video_id(1), video_id(2), video_id(3)]
    batch = run_batch(videos, options, services, events.append, tmp_path, stop)
    assert engine.calls == [video_id(1)]  # from the first run
    assert [result.status for result in batch.results] == [Status.SKIPPED]
    assert batch.not_processed == (video_id(2), video_id(3))
    assert events[-1] == BatchStopped(STOPPED_MESSAGE, batch.not_processed)
