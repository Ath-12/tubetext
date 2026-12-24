"""Tests for the commands that start with a word: sync and inbox."""

import logging
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from tests.conftest import NOW, FakeEngine, make_meta, make_track
from tubetext import cli, gui, services
from tubetext.core import config
from tubetext.core.config import Settings, save_settings
from tubetext.core.doctor import Check, State
from tubetext.core.errors import ErrorKind, FetchError, explain
from tubetext.core.inbox import Inbox
from tubetext.core.models import ListedVideo, Playlist, Track
from tubetext.core.pipeline import Services
from tubetext.core.runner import fetch_lock

LIST = "PLaaaaaaaaaaaaaaaa"
LINK = f"https://www.youtube.com/playlist?list={LIST}"


class Commands(FakeEngine):
    """Runs commands against a made-up YouTube with one playlist."""

    def __init__(self, folder: Path, state: Path) -> None:
        super().__init__([make_track("en", "English")])
        self.folder, self.state = folder, state
        self.count = 3
        self.failing: ErrorKind | None = None
        self.no_list = False
        self.closed = 0
        save_settings(Settings(default_folder=str(folder)), state / "config.json")

    def list_tracks(self, video_id: str) -> tuple[Track, ...]:
        if self.failing:
            raise FetchError(self.failing)
        return super().list_tracks(video_id)

    def playlist(self, playlist_id: str) -> Playlist:
        if self.no_list:
            raise FetchError(ErrorKind.NO_PLAYLIST)
        videos = tuple(ListedVideo(f"video{n:06}", f"T{n}", n) for n in range(1, self.count + 1))
        return Playlist(playlist_id, "My list", videos)

    def close(self) -> None:
        self.closed += 1

    def services(self, _settings: Settings) -> Services:
        return Services(
            make_meta,
            (self,),
            lambda: NOW,
            playlist=self.playlist,
            close=self.close,
            wait=lambda *_: None,
        )

    def __call__(self, *arguments: str) -> int:
        return cli.main(list(arguments), self.services)


@pytest.fixture
def run(tmp_path: Path, own_state: Path) -> Iterator[Commands]:
    yield Commands(tmp_path / "out", own_state)
    logger = logging.getLogger("tubetext")
    for handler in logger.handlers[:]:
        handler.close()
        logger.removeHandler(handler)
    logger.propagate = True


def test_sync_from_start_to_finish(run: Commands, capsys: pytest.CaptureFixture[str]) -> None:
    assert run("sync") == 2
    assert "Your inbox is empty" in capsys.readouterr().err
    assert run("inbox", "add", LINK) == 0
    assert capsys.readouterr().out == f"Added: {LIST}\n"
    assert run("sync") == 0
    output = capsys.readouterr().out
    assert output.startswith("3 videos to get.\n[1/3] SAVED: ")
    assert "Done: 3 saved.\nFolder: " in output
    assert len(list((run.folder / "My list").iterdir())) == 3
    assert run("sync") == 0
    assert capsys.readouterr().out == "Nothing new.\n"
    assert run.closed == 2
    assert run("inbox") == 0
    output = capsys.readouterr().out
    assert output.startswith(f"My list\n  {LINK}\n  Last sync: 2")


def test_failures_are_reported_and_retried_on_request(
    run: Commands, capsys: pytest.CaptureFixture[str]
) -> None:
    run("inbox", "add", LINK)
    run.failing = ErrorKind.NO_CAPTIONS
    assert run("sync") == 1
    assert "[3/3] FAILED: video000003 - This video has no captions" in capsys.readouterr().out
    run.failing = None
    assert run("sync") == 0
    assert "3 videos not complete yet, tried again later." in capsys.readouterr().out
    assert run("sync", "--retry") == 0
    assert "Done: 3 saved." in capsys.readouterr().out


def test_playlist_that_is_gone(run: Commands, capsys: pytest.CaptureFixture[str]) -> None:
    run("inbox", "add", LINK)
    run.no_list = True
    assert run("sync") == 1
    captured = capsys.readouterr()
    assert f"{LIST}: YouTube doesn't show this playlist" in captured.err
    assert "Nothing new" not in captured.out


def test_sync_while_another_one_runs(run: Commands, capsys: pytest.CaptureFixture[str]) -> None:
    run("inbox", "add", LINK)
    with fetch_lock(run.state):
        assert run("sync") == 1
    assert "already fetching" in capsys.readouterr().err
    assert run.calls == []


def test_inbox_add_and_remove(run: Commands, capsys: pytest.CaptureFixture[str]) -> None:
    assert run("inbox") == 0
    assert "Your inbox is empty" in capsys.readouterr().out
    assert run("inbox", "add", "https://youtu.be/video000001", "https://evil.com", LINK) == 2
    captured = capsys.readouterr()
    assert captured.out == f"Added: {LIST}\n"
    assert captured.err.splitlines() == [
        "Not a YouTube video link: https://evil.com",
        "Not a playlist: video000001",
    ]
    assert run("inbox", "add", LINK) == 2
    assert "already" in capsys.readouterr().err
    assert run("inbox", "remove", LINK) == 0
    assert "Its files were kept." in capsys.readouterr().out
    assert Inbox(run.state).playlists == ()


def test_damaged_inbox_is_mentioned(run: Commands, capsys: pytest.CaptureFixture[str]) -> None:
    (run.state / "inbox.json").write_text("{", "utf-8")
    assert run("sync") == 2
    assert "A copy was kept" in capsys.readouterr().err


def test_sync_uses_the_saved_choices(run: Commands) -> None:
    settings = Settings(default_folder=str(run.folder), format="txt", max_batch=2)
    save_settings(replace(settings, timestamps=False), run.state / "config.json")
    run("inbox", "add", LINK)
    assert run("sync") == 0
    files = list((run.folder / "My list").iterdir())
    assert [path.suffix for path in files] == [".txt", ".txt"]


def test_help_mentions_the_commands(capsys: pytest.CaptureFixture[str]) -> None:
    for arguments in (["--help"], ["sync", "--help"], ["inbox", "--help"]):
        with pytest.raises(SystemExit) as exit_info:
            cli.main(arguments)
        assert exit_info.value.code == 0
    output = capsys.readouterr().out
    assert "tubetext sync" in output and "--retry" in output


def test_window_program_runs_commands_too(run: Commands, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gui, "main", lambda: 7)
    monkeypatch.setattr(sys, "argv", ["tubetext-gui"])
    assert cli.window_main() == 7
    monkeypatch.setattr(sys, "argv", ["tubetext-gui", "some file.txt"])
    assert cli.window_main() == 7  # a file dropped on the shortcut still opens the window
    monkeypatch.setattr(sys, "argv", ["tubetext-gui", "sync"])
    assert cli.window_main() == 2


def test_sync_without_a_console(tmp_path: Path) -> None:
    """Windows Task Scheduler runs pythonw, where there is nothing to print to."""
    script = (
        "import sys; sys.stdout = sys.stderr = None\n"
        "from pathlib import Path\n"
        "from tubetext import cli\n"
        "from tubetext.core import config\n"
        f"folder = Path({str(tmp_path)!r})\n"
        "config.config_path = lambda: folder / 'config.json'\n"
        "config.log_path = lambda: folder / 'log' / 'tubetext.log'\n"
        "sys.exit(cli.main(['sync']) + 40)\n"
    )
    result = subprocess.run(  # noqa: S603 - our own script
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60, check=False
    )
    assert (result.returncode, result.stderr) == (42, "")


def test_sync_does_not_guess_when_the_settings_are_damaged(
    run: Commands, capsys: pytest.CaptureFixture[str]
) -> None:
    """The defaults would save into another folder and allow Google again."""
    assert run("inbox", "add", LINK) == 0
    (run.state / "config.json").write_text("{")
    assert run("sync") == 2
    assert "settings file was damaged" in capsys.readouterr().err
    assert run.calls == []


def test_the_log_says_how_a_sync_ended(run: Commands) -> None:
    """A scheduled sync has no console."""

    def log() -> str:
        return config.log_path().read_text("utf-8")

    assert run("sync") == 2
    assert "Your inbox is empty" in log()
    run("inbox", "add", LINK)
    with fetch_lock(run.state):
        assert run("sync") == 1
    assert "already fetching" in log()
    run("sync")
    assert "sync: 3 saved." in log()
    run("sync")
    assert "sync: 0 saved. Nothing new." in log()


def test_clean_copies_from_the_command_line(
    run: Commands, capsys: pytest.CaptureFixture[str]
) -> None:
    run("inbox", "add", LINK)
    run("sync")
    run.calls.clear()
    capsys.readouterr()
    assert run("clean", str(run.folder)) == 0
    output = capsys.readouterr().out
    assert output.count("Saved: ") == 3
    assert "3 clean copies made." in output
    assert run("clean", str(run.folder)) == 0
    output = capsys.readouterr().out
    assert "0 clean copies made.\n6 already in clean style or with a clean copy." in output
    first = sorted(run.folder.rglob("*.md"))[1]
    assert run("clean", str(first), "--force") == 0
    assert "(2).md" in capsys.readouterr().out
    assert run("clean", str(run.state / "config.json"), str(run.folder / "missing.md")) == 1
    errors = capsys.readouterr().err
    assert "Not a transcript saved by TubeText." in errors
    assert "missing.md: There is no such file or folder." in errors
    assert run("clean", str(run.folder / "missing")) == 2
    assert "missing: There is no such file or folder." in capsys.readouterr().err
    (run.folder / "empty").mkdir()
    assert run("clean", str(run.folder / "empty")) == 2
    assert "No transcripts saved by TubeText were found" in capsys.readouterr().err
    assert run.calls == []  # YouTube was not asked for anything


def test_side_by_side_from_the_command_line(
    run: Commands, capsys: pytest.CaptureFixture[str]
) -> None:
    run.tracks = (make_track("hi", "Hindi", generated=True, english="Hello"),)
    run("inbox", "add", LINK)
    run("sync")
    run.calls.clear()
    capsys.readouterr()
    assert run("pair", str(run.folder)) == 0
    assert "3 side-by-side files made." in capsys.readouterr().out
    assert run("pair", str(run.folder)) == 0
    assert "0 side-by-side files made.\n3 there already." in capsys.readouterr().out
    assert run("clean", str(run.folder)) == 0  # these files are passed over
    assert "6 clean copies made." in capsys.readouterr().out
    assert run("pair", str(run.state)) == 2
    assert "No video with an original and an English" in capsys.readouterr().err
    assert run("pair", str(run.folder / "missing")) == 2
    assert "missing: There is no such file or folder." in capsys.readouterr().err
    assert run("pair", str(run.folder), str(run.folder / "missing")) == 1
    assert run.calls == []


def test_pack_from_the_command_line(run: Commands, capsys: pytest.CaptureFixture[str]) -> None:
    run("inbox", "add", LINK)
    run("sync")
    run.calls.clear()
    capsys.readouterr()
    out = run.folder / "packs"
    assert run("pack", str(run.folder), "--name", "Course: one", "-o", str(out)) == 0
    text = capsys.readouterr().out
    assert "3 transcripts packed." in text
    assert [path.name for path in out.iterdir()] == ["Course one - AI pack.md"]
    assert run("pack", str(run.folder), "--size", "5k", "--language", "original") == 0
    assert run("pack", str(run.state)) == 2
    assert "No transcripts saved by TubeText" in capsys.readouterr().err
    assert run("pack", str(run.folder / "missing")) == 2
    assert "no such file" in capsys.readouterr().err
    assert run.calls == []


@pytest.mark.parametrize("size", ["12", "-1", "many", "4999", "1k"])
def test_pack_sizes_that_make_no_sense(run: Commands, size: str) -> None:
    with pytest.raises(SystemExit):
        run("pack", str(run.folder), "--size", size)


def test_search_from_the_command_line(
    run: Commands, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    run("inbox", "add", LINK)
    run("sync")
    run.calls.clear()
    capsys.readouterr()
    assert run("search", "transformers", "-n", "1") == 0
    text = capsys.readouterr().out
    assert "1. How Transformers Work (English)" in text
    assert "https://www.youtube.com/watch?v=video000001" in text
    assert "The best 1 of 3 places in 3 videos." in text
    assert run("search", "nowhere", "at", "all") == 1
    assert "Nothing found in 3 videos." in capsys.readouterr().out
    assert run("search", "--rebuild") == 0
    assert "3 videos can be searched." in capsys.readouterr().out
    assert run("search") == 2
    assert run("search", '"') == 2
    assert run("search", "x", "-o", str(tmp_path / "missing")) == 2
    assert "no such folder" in capsys.readouterr().err
    assert run.calls == []


def test_quoted_words_arrive_without_quotes(
    run: Commands, capsys: pytest.CaptureFixture[str]
) -> None:
    run("inbox", "add", LINK)
    run("sync")
    capsys.readouterr()
    assert run("search", "transformers work") == 0
    for phrase in ("work transformers", '"work transformers"', "\u201cwork transformers\u201d"):
        assert run("search", phrase) == 1
        assert "Without quotes they can stand anywhere." in capsys.readouterr().out
    assert run("search", "work", "transformers") == 0
    assert run("search", "\u201cwork", "transformers\u201d") == 1


def test_doctor(run: Commands, capsys: pytest.CaptureFixture[str]) -> None:
    run.folder.mkdir()
    assert run("doctor") == 0
    text = capsys.readouterr().out
    assert "ok       Your folder: Files can be saved in" in text
    assert "No request was sent." in text
    run("inbox", "add", LINK)
    run.failing = ErrorKind.PO_TOKEN
    run("sync")
    capsys.readouterr()
    assert run("doctor") == 0
    text = capsys.readouterr().out
    assert "note     Last failures: 3 \u00d7 YouTube gives out the captions" in text
    run.no_list = True
    run("sync")
    capsys.readouterr()
    run("doctor")
    assert explain("no-playlist") in capsys.readouterr().out


def test_doctor_with_damaged_settings(run: Commands, capsys: pytest.CaptureFixture[str]) -> None:
    file = run.state / "config.json"
    file.write_text("{", "utf-8")
    assert run("doctor") == 1
    assert "PROBLEM  Settings:" in capsys.readouterr().out
    assert file.read_text("utf-8") == "{"  # looked at, not repaired


def test_doctor_asks_youtube_only_if_told_to(
    run: Commands, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[bool] = []

    def ask(demo: bool) -> Check:
        asked.append(demo)
        return Check("YouTube", State.PROBLEM, "No.")

    monkeypatch.setattr(services, "ask_youtube", ask)
    run("doctor")
    assert asked == []
    assert run("doctor", "--online") == 1
    assert asked == [False]
    assert "PROBLEM  YouTube: No." in capsys.readouterr().out


@pytest.mark.parametrize("number", ["0", "-1", "201", "x"])
def test_search_with_a_wrong_number(run: Commands, number: str) -> None:
    with pytest.raises(SystemExit):
        run("search", "x", "-n", number)
