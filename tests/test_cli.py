"""Tests for the command line and whole batches."""

import logging
import re
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest

from tests.conftest import NOW, FakeEngine, make_meta, make_track
from tubetext import __version__, cli, gui
from tubetext.core.config import Settings, save_settings
from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.models import (
    BatchStopped,
    Event,
    ListedVideo,
    Playlist,
    Track,
    VideoFinished,
)
from tubetext.core.pipeline import STOPPED_MESSAGE, BatchOptions, Services, process_batch
from tubetext.core.runner import fetch_lock

VIDEO_IDS = [f"video{number:06}" for number in range(5)]


class FailingEngine(FakeEngine):
    """An engine where chosen videos have no captions."""

    def __init__(self, failing: set[str] | None = None, interrupt: str = "") -> None:
        super().__init__([make_track("en", "English")])
        self.failing = failing or set()
        self.interrupt = interrupt

    def list_tracks(self, video_id: str) -> tuple[Track, ...]:
        if video_id == self.interrupt:
            raise KeyboardInterrupt
        self.error = ErrorKind.NO_CAPTIONS if video_id in self.failing else None
        return super().list_tracks(video_id)


class Runner:
    """Runs the command line with fake services and settings."""

    def __init__(self, root: Path) -> None:
        self.out = root / "out"
        self.config = root / "config.json"
        self.engine: FakeEngine = FailingEngine()
        self.waits: list[float] = []
        self.closed = 0

    def __call__(self, *arguments: str) -> int:
        return cli.main(list(arguments), self._services)

    def files(self) -> list[str]:
        return sorted(path.name for path in self.out.iterdir()) if self.out.exists() else []

    def _services(self, _settings: Settings) -> Services:
        return Services(
            metadata=make_meta,
            engines=(self.engine,),
            now=lambda: NOW,
            close=self._close,
            wait=lambda _stop, seconds: self.waits.append(seconds),
        )

    def _close(self) -> None:
        self.closed += 1


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Runner]:
    runner = Runner(tmp_path)
    monkeypatch.setattr(cli, "config_path", lambda: runner.config)
    monkeypatch.setattr(cli, "log_path", lambda: tmp_path / "log" / "tubetext.log")
    logger = logging.getLogger("tubetext")
    yield runner
    for handler in logger.handlers[:]:
        handler.close()
        logger.removeHandler(handler)
    logger.propagate = True


def test_version_prints_number_only(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out == f"{__version__}\n"
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)


def test_unknown_option_exits_with_bad_input_code() -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--no-such-option"])
    assert exit_info.value.code == 2


def test_no_arguments_opens_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gui, "main", lambda: 7)
    assert cli.main([]) == 7


def test_batch_of_five_with_one_failure(run: Runner, capsys: pytest.CaptureFixture[str]) -> None:
    run.engine = FailingEngine({VIDEO_IDS[2]})
    assert run(*VIDEO_IDS, "-o", str(run.out)) == 1
    assert len(run.files()) == 4
    output = capsys.readouterr().out.splitlines()
    assert output[0] == "[1/5] SAVED: How Transformers Work [video000000].en.md"
    assert output[2] == "[3/5] FAILED: video000002 - This video has no captions."
    assert output[5] == "Done: 4 saved, 1 failed."
    assert output[6] == f"Folder: {run.out.resolve()}"
    assert len(run.waits) == 4
    assert all(2 <= seconds <= 4 for seconds in run.waits)
    assert run.closed == 1


def test_all_saved(run: Runner) -> None:
    assert run(VIDEO_IDS[0], VIDEO_IDS[0], "-o", str(run.out)) == 0
    assert len(run.files()) == 1
    assert run.waits == []


def test_settings_give_the_folder(run: Runner) -> None:
    save_settings(Settings(default_folder=str(run.out), delay_seconds=(7, 7)), run.config)
    assert run(*VIDEO_IDS[:2]) == 0
    assert len(run.files()) == 2
    assert run.waits == [7]


def test_format_and_switches(run: Runner) -> None:
    run.engine = FakeEngine([make_track("hi", "Hindi", generated=True, english="Hello")])
    switches = ["-f", "txt", "--no-timestamps", "--no-english"]
    assert run(VIDEO_IDS[0], "-o", str(run.out), *switches) == 0
    assert run.files() == ["How Transformers Work [video000000].hi.txt"]
    assert "[00:00]" not in (run.out / run.files()[0]).read_text("utf-8-sig")


def test_missing_english_is_a_warning_not_a_failure(
    run: Runner, capsys: pytest.CaptureFixture[str]
) -> None:
    run.engine = FakeEngine([make_track("hi", "Hindi")])
    assert run(VIDEO_IDS[0], "-o", str(run.out)) == 0
    output = capsys.readouterr().out
    assert "WARNING: How Transformers Work [video000000].hi.md - English translation not" in output
    assert "Done: 0 saved, 1 without English." in output


def test_link_file(run: Runner, tmp_path: Path) -> None:
    links = tmp_path / "links.txt"
    text = f"# my links\n{VIDEO_IDS[0]}\n\n  # {VIDEO_IDS[4]}\nhttps://youtu.be/{VIDEO_IDS[1]}\n"
    links.write_text(text, "utf-8-sig")
    assert run("--file", str(links), "-o", str(run.out)) == 0
    assert run.engine.calls == VIDEO_IDS[:2]


@pytest.mark.parametrize("content", [None, b"\xff\xfe\xff"])
def test_link_file_that_cannot_be_read(
    run: Runner, tmp_path: Path, content: bytes | None, capsys: pytest.CaptureFixture[str]
) -> None:
    links = tmp_path / "links.txt"
    if content is not None:
        links.write_bytes(content)
    assert run("--file", str(links)) == 2
    assert "can't be read" in capsys.readouterr().err


def test_bad_links(run: Runner, capsys: pytest.CaptureFixture[str]) -> None:
    assert run("https://evil.com/x") == 2
    assert capsys.readouterr().err.splitlines()[0] == "Not a YouTube video link: https://evil.com/x"
    assert run(VIDEO_IDS[0], "https://evil.com/x", "-o", str(run.out)) == 1
    assert len(run.files()) == 1
    assert "1 saved, 1 bad links" in capsys.readouterr().out


def test_empty_input(run: Runner, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(" , ") == 2
    assert "No links found." in capsys.readouterr().err


def test_too_many_videos(run: Runner, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(*(f"video{number:06}" for number in range(51))) == 2
    assert "51 videos. The limit is 50" in capsys.readouterr().err
    assert run.engine.calls == []


def test_damaged_settings_give_a_notice(run: Runner, capsys: pytest.CaptureFixture[str]) -> None:
    run.config.write_text("{")
    assert run(VIDEO_IDS[0], "-o", str(run.out)) == 0
    assert "settings file was damaged" in capsys.readouterr().err


@pytest.mark.parametrize("damaged", [True, False])
def test_google_stays_off_if_the_settings_cannot_be_read(
    run: Runner, capsys: pytest.CaptureFixture[str], damaged: bool
) -> None:
    if damaged:
        run.config.write_text('{"use_google_translate": false, "format": 5}')
    else:
        run.config.mkdir()  # so it can't be read
    seen: list[Settings] = []

    def factory(settings: Settings) -> Services:
        seen.append(settings)
        return Services(make_meta, (run.engine,), lambda: NOW, wait=lambda *_: None)

    for _run in range(2):  # the damaged file is gone the second time
        assert cli.main([VIDEO_IDS[0], "-o", str(run.out)], factory) == 0
        assert "without Google Translate" in capsys.readouterr().err
    assert [settings.use_google_translate for settings in seen] == [False, False]


def test_ctrl_c(run: Runner, capsys: pytest.CaptureFixture[str]) -> None:
    run.engine = FailingEngine(interrupt=VIDEO_IDS[1])
    assert run(*VIDEO_IDS, "-o", str(run.out)) == 1
    assert "Done: 1 saved, 4 not processed." in capsys.readouterr().out
    assert run.closed == 1


def test_blocked_batch_is_reported(run: Runner, capsys: pytest.CaptureFixture[str]) -> None:
    run.engine = FakeEngine(error=ErrorKind.BLOCKED)
    assert run(*VIDEO_IDS, "-o", str(run.out)) == 1
    output = capsys.readouterr().out
    assert "Done: 0 saved, 3 failed, 2 not processed." in output
    assert "Folder:" not in output


def test_log_has_no_transcript_text(run: Runner, tmp_path: Path) -> None:
    run.engine = FakeEngine([make_track("en", "English", text="private words")])
    assert run(VIDEO_IDS[0], "-o", str(run.out)) == 0
    log = (tmp_path / "log" / "tubetext.log").read_text("utf-8")
    assert "video000000: saved" in log
    assert "private words" not in log


def test_stop_finishes_the_current_video(tmp_path: Path) -> None:
    stop = threading.Event()
    events: list[Event] = []

    def on_event(event: Event) -> None:
        events.append(event)
        if isinstance(event, VideoFinished):
            stop.set()

    services = Services(make_meta, (FailingEngine(),), lambda: NOW)
    batch = process_batch(VIDEO_IDS, BatchOptions(tmp_path), services, on_event, stop)
    assert len(batch.results) == 1
    assert events[-1] == BatchStopped(STOPPED_MESSAGE, tuple(VIDEO_IDS[1:]))


def test_stop_during_the_pause(tmp_path: Path) -> None:
    services = Services(
        make_meta, (FailingEngine(),), lambda: NOW, wait=lambda stop, _seconds: stop.set()
    )
    batch = process_batch(VIDEO_IDS, BatchOptions(tmp_path), services, lambda _event: None)
    assert len(batch.results) == 1


def test_core_refuses_more_than_fifty(tmp_path: Path) -> None:
    services = Services(make_meta, (FailingEngine(),), lambda: NOW)
    with pytest.raises(ValueError, match="more than 50"):
        process_batch(["x"] * 51, BatchOptions(tmp_path), services, lambda _event: None)


def test_second_run_skips_and_force_saves_again(
    run: Runner, capsys: pytest.CaptureFixture[str]
) -> None:
    arguments = (*VIDEO_IDS[:2], "-o", str(run.out))
    assert run(*arguments) == 0
    capsys.readouterr()
    run.waits.clear()
    assert run(*arguments) == 0
    output = capsys.readouterr().out
    assert "[1/2] ALREADY SAVED: How Transformers Work [video000000].en.md" in output
    assert "Done: 0 saved, 2 already saved." in output
    assert run.waits == []
    assert run(*arguments, "--force") == 0
    assert len(run.files()) == 4


def test_no_google_switch(run: Runner, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bool] = []
    real = run._services

    def spy(settings: Settings) -> Services:
        seen.append(settings.use_google_translate)
        return real(settings)

    monkeypatch.setattr(run, "_services", spy)
    run(VIDEO_IDS[0], "-o", str(run.out))
    run(VIDEO_IDS[1], "-o", str(run.out), "--no-google")
    assert seen == [True, False]


# ---- playlists

LIST = "PLaaaaaaaaaaaaaaaa"
LIST_LINK = f"https://www.youtube.com/playlist?list={LIST}"


def playlist_services(count: int, calls: list[str]) -> Callable[[Settings], Services]:
    videos = tuple(
        ListedVideo(f"video{n:06}", f"Title {n}", n, 60, ErrorKind.PRIVATE if n == 2 else None)
        for n in range(1, count + 1)
    )

    def listing(playlist_id: str) -> Playlist:
        calls.append(playlist_id)
        if playlist_id != LIST:
            raise FetchError(ErrorKind.NO_PLAYLIST)
        return Playlist(LIST, "My list", videos, "Someone", count + 1)

    engine = FakeEngine([make_track("en", "English")])
    return lambda _settings: Services(
        make_meta, (engine,), lambda: NOW, playlist=listing, wait=lambda *_: None
    )


@pytest.fixture
def playlist_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., tuple[int, list[str]]]]:
    monkeypatch.setattr(cli, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(cli, "log_path", lambda: tmp_path / "log" / "tubetext.log")

    def run(*arguments: str, count: int = 5) -> tuple[int, list[str]]:
        calls: list[str] = []
        code = cli.main([*arguments, "-o", str(tmp_path / "out")], playlist_services(count, calls))
        return code, calls

    yield run
    logger = logging.getLogger("tubetext")
    for handler in logger.handlers[:]:
        handler.close()
        logger.removeHandler(handler)
    logger.propagate = True


def test_playlist_is_saved_into_its_folder(
    playlist_cli: Callable[..., tuple[int, list[str]]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, _calls = playlist_cli(LIST_LINK)
    output = capsys.readouterr().out
    assert code == 0
    assert "Playlist: My list (5 videos, by Someone)" in output
    assert output.index("   1. Title 1 (01:00) - will be saved") < output.index("[1/4] SAVED")
    assert "   2. Title 2 (01:00) - can't be saved: This video is private." in output
    assert "1 not shown by YouTube" in output
    files = list((tmp_path / "out" / "My list").iterdir())
    assert len(files) == 4
    assert playlist_cli(LIST_LINK)[0] == 0
    assert "Nothing new to save." in capsys.readouterr().out


def test_long_playlist_goes_on_in_the_next_run(
    playlist_cli: Callable[..., tuple[int, list[str]]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "out" / "My list"
    for saved, left in ((50, "61 videos left."), (100, "11 videos left."), (111, "")):
        assert playlist_cli(LIST_LINK, count=112)[0] == 0
        assert len(list(folder.iterdir())) == saved
        output = capsys.readouterr().out
        assert left in output
        assert ("left. Run the same command again" in output) is bool(left)


def test_force_does_not_promise_to_go_on(
    playlist_cli: Callable[..., tuple[int, list[str]]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert playlist_cli(LIST_LINK, "--force", count=60)[0] == 0
    output = capsys.readouterr().out
    assert "9 videos left. One run saves at most 50" in output
    assert "Run the same command again" not in output


def test_saved_links_do_not_stop_the_playlist(
    playlist_cli: Callable[..., tuple[int, list[str]]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pasted = [f"single{number:05}" for number in range(50)]
    assert playlist_cli(*pasted)[0] == 0
    capsys.readouterr()
    assert playlist_cli(*pasted, LIST_LINK, count=3)[0] == 0
    assert "50 videos from single links already saved." in capsys.readouterr().out
    assert len(list((tmp_path / "out" / "My list").iterdir())) == 2


def test_a_list_that_may_be_cut_off_is_mentioned(
    playlist_cli: Callable[..., tuple[int, list[str]]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "Playlist", partial(Playlist, cut_short=True))
    assert playlist_cli(LIST_LINK, "--preview")[0] == 0
    output = capsys.readouterr().out
    assert "YouTube may not have shown all videos, try again later" in output
    assert "probably private" not in output


def test_preview_saves_nothing(
    playlist_cli: Callable[..., tuple[int, list[str]]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, calls = playlist_cli(LIST_LINK, "--preview", "--items", "3-", count=60)
    output = capsys.readouterr().out
    assert (code, calls) == (0, [LIST])
    assert "   1. Title 1 (01:00) - not chosen" in output
    assert "  60. Title 60 (01:00) - left for the next run" in output
    assert not (tmp_path / "out").exists()


def test_items_choose_videos(
    playlist_cli: Callable[..., tuple[int, list[str]]], tmp_path: Path
) -> None:
    assert playlist_cli(LIST_LINK, "--items", "1,4-5")[0] == 0
    names = sorted(path.name for path in (tmp_path / "out" / "My list").iterdir())
    assert [name[-18:-7] for name in names] == ["video000001", "video000004", "video000005"]


def test_video_in_a_playlist_saves_one_video_by_default(
    playlist_cli: Callable[..., tuple[int, list[str]]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    link = f"https://www.youtube.com/watch?v=video000001&list={LIST}"
    code, calls = playlist_cli(link)
    assert (code, calls) == (0, [])
    assert "Add --playlist to save the whole playlist." in capsys.readouterr().out
    assert len(list((tmp_path / "out").iterdir())) == 1
    assert playlist_cli(link, "--playlist") == (0, [LIST])
    assert len(list((tmp_path / "out" / "My list").iterdir())) == 4


def test_playlist_that_cannot_be_seen(
    playlist_cli: Callable[..., tuple[int, list[str]]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    hidden = "https://www.youtube.com/playlist?list=PLhiddenhiddenhidden"
    assert playlist_cli(hidden)[0] == 1
    assert "doesn't show this playlist" in capsys.readouterr().err
    assert playlist_cli(hidden, "video000001")[0] == 1  # the video is saved all the same
    assert len(list((tmp_path / "out").iterdir())) == 1


@pytest.mark.parametrize(
    "arguments",
    [
        ["video000001", "--items", "1"],
        ["video000001", "--preview"],
        ["https://www.youtube.com/playlist?list=RDvideo000001"],
        ["https://www.youtube.com/playlist?list=WL"],
    ],
)
def test_bad_playlist_input(
    playlist_cli: Callable[..., tuple[int, list[str]]], arguments: list[str], tmp_path: Path
) -> None:
    assert playlist_cli(*arguments) == (2, [])
    assert not (tmp_path / "out").exists()


def test_bad_items_are_explained(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main([LIST_LINK, "--items", "3-1"])
    assert exit_info.value.code == 2
    assert "Can't read this choice of videos: 3-1" in capsys.readouterr().err


def test_second_fetch_is_refused(
    playlist_cli: Callable[..., tuple[int, list[str]]],
    own_state: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with fetch_lock(own_state):
        assert playlist_cli("video000001")[0] == 1
    assert "already fetching" in capsys.readouterr().err


def test_style_switch_and_remembered_style(run: Runner) -> None:
    def style() -> bool:
        return 'text_style: "clean"' in (run.out / run.files()[-1]).read_text("utf-8")

    assert run(VIDEO_IDS[0], "-o", str(run.out)) == 0
    assert not style()
    assert run(VIDEO_IDS[1], "-o", str(run.out), "--style", "clean") == 0
    assert style()
    save_settings(replace(Settings(), text_style="clean"), run.config)
    assert run(VIDEO_IDS[2], "-o", str(run.out)) == 0
    assert style()
    assert run(VIDEO_IDS[3], "-o", str(run.out), "--style", "standard") == 0
    assert not style()


def test_side_by_side_switch(run: Runner) -> None:
    run.engine = FakeEngine([make_track("hi", "Hindi", generated=True, english="Hello")])
    assert run(VIDEO_IDS[0], "-o", str(run.out), "--side-by-side", "-f", "srt") == 0
    assert [name.partition("].")[2] for name in run.files()] == ["en.srt", "hi+en.md", "hi.srt"]
    save_settings(replace(Settings(), side_by_side=True), run.config)
    assert run(VIDEO_IDS[1], "-o", str(run.out), "--no-side-by-side") == 0
    assert len(run.files()) == 5
    assert run(VIDEO_IDS[2], "-o", str(run.out)) == 0
    assert len(run.files()) == 8
