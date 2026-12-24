"""Tests for the desktop window. Skipped where no window can be opened."""

import contextlib
import ctypes
import gc
import os
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from tkinter import ttk
from typing import Any

import pytest

from tests.conftest import NOW, FakeEngine, make_meta, make_track
from tubetext import (
    check_window,
    gui,
    inbox_page,
    library_page,
    look,
    recording_window,
    services,
    settings_page,
)
from tubetext.background import CRASH_MESSAGE
from tubetext.core.config import (
    NOTICE,
    UNREADABLE,
    Settings,
    load_settings,
    read_settings,
    save_settings,
)
from tubetext.core.doctor import Check, Place, State
from tubetext.core.errors import BLOCKED_MESSAGE, ErrorKind, FetchError
from tubetext.core.files import FileSafetyError
from tubetext.core.history import History
from tubetext.core.models import ListedVideo, Playlist, Result, Status, Track
from tubetext.core.pack import PackOptions
from tubetext.core.pipeline import Services
from tubetext.core.recordings import CONSENT
from tubetext.core.runner import fetch_lock
from tubetext.core.speech_models import SpeechError, SpeechModel, StoppedError
from tubetext.dialog import jump
from tubetext.gui import HINT, App
from tubetext.panel import describe
from tubetext.picker import PlaylistPicker
from tubetext.services import DemoRecognizer
from tubetext.words import when

VIDEO_IDS = [f"video{number:06}" for number in range(3)]


class SlowEngine(FakeEngine):
    """An engine that waits until it may answer, so tests can act mid-run."""

    def __init__(self) -> None:
        super().__init__([make_track("en", "English")])
        self.go = threading.Event()

    def list_tracks(self, video_id: str) -> tuple[Track, ...]:
        self.go.wait(5)
        return super().list_tracks(video_id)


@pytest.fixture(scope="module")
def main_window() -> Iterator[tk.Tk]:
    """One hidden main window: Windows' Tk dislikes creating many in a row."""
    try:
        window = tk.Tk()
    except tk.TclError as error:
        pytest.skip(f"no display: {error}")
    window.withdraw()
    yield window
    gc.collect()
    window.destroy()


@pytest.fixture
def root(main_window: tk.Tk) -> Iterator[tk.Toplevel]:
    window = tk.Toplevel(main_window)
    window.withdraw()
    yield window
    with contextlib.suppress(tk.TclError):
        window.destroy()


@pytest.fixture
def make_app(root: tk.Tk, tmp_path: Path) -> Iterator[Callable[..., App]]:
    apps: list[App] = []

    def build(engine: FakeEngine | None = None, demo: bool = False, **settings: object) -> App:
        engine = engine or FakeEngine([make_track("en", "English")])

        def factory(_settings: Settings) -> Services:
            return Services(make_meta, (engine,), lambda: NOW, wait=lambda *_: None)

        chosen = Settings(default_folder=str(tmp_path / "out"), **settings)  # type: ignore[arg-type]
        app = App(root, chosen, None, factory, tmp_path / "config.json", demo=demo)
        apps.append(app)
        return app

    yield build
    for app in apps:
        for background in (app.background, app.library.background):
            background.stop.set()
            if background.worker is not None:
                background.worker.join(5)
    apps.clear()
    gc.collect()  # free tkinter objects here, in the window's thread


def type_links(app: App, text: str) -> None:
    app.links.focus_force()
    app._hide_hint()
    app.links.insert("1.0", text)


def wait_until(app: App, done: Callable[[], bool], seconds: float = 10) -> None:
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "the window did not finish in time"
        app.root.update()
        time.sleep(0.01)


def rows(app: App) -> list[tuple[str, str]]:
    return [tuple(app.results.item(row, "values")) for row in app.results.get_children()]  # type: ignore[misc]


def test_hint_when_empty(make_app: Callable[..., App]) -> None:
    app = make_app()
    assert app.links.get("1.0", "end").strip() == HINT
    assert app.link_text() == ""
    app.start()
    assert app.message.get() == "Paste at least one YouTube video link."
    assert not app.running


def test_batch_saves_files_and_shows_progress(make_app: Callable[..., App], tmp_path: Path) -> None:
    app = make_app()
    type_links(app, "\n".join(VIDEO_IDS) + "\nhttps://evil.com/x")
    app.start()
    assert app.run_button.cget("text") == "Stop"
    wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    found = rows(app)
    assert found[0] == ("", "Not a YouTube video link: https://evil.com/x")
    assert all(text.startswith("Saved: How Transformers Work [video") for _, text in found[1:])
    assert app.counter.get() == "3 of 3"
    assert len(list((tmp_path / "out").iterdir())) == 3
    assert "disabled" not in app.open_button.state()
    app.results.selection_set(app.results.get_children()[1])
    app.root.update()
    assert app.message.get().startswith("video000000: Saved: How Transformers Work")
    assert app.run_button.cget("text") == "Get transcripts"


def test_second_run_says_already_saved_and_force_saves_again(
    make_app: Callable[..., App], tmp_path: Path
) -> None:
    app = make_app()
    type_links(app, VIDEO_IDS[0])
    expected = {False: "Already saved", True: "Saved"}
    for number, force in enumerate((False, False, True)):
        app.force.set(force)
        app.start()
        wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
        if number:
            assert rows(app)[0][1].startswith(expected[force] + ":")
    assert len(list((tmp_path / "out").iterdir())) == 2


def test_stop_finishes_the_current_video(make_app: Callable[..., App]) -> None:
    engine = SlowEngine()
    app = make_app(engine)
    type_links(app, "\n".join(VIDEO_IDS))
    app.start()
    app.start()  # the same button now means Stop
    assert app.run_button.cget("text") == "Stopping…"
    engine.go.set()
    wait_until(app, lambda: not app.running and app.run_button.cget("text") == "Get transcripts")
    assert [text for _, text in rows(app)].count("Not processed") == 2
    assert app.message.get() == "Stopped."
    assert engine.calls == VIDEO_IDS[:1]


def test_closing_mid_run_waits_for_the_current_video(
    make_app: Callable[..., App], root: tk.Toplevel
) -> None:
    engine = SlowEngine()
    app = make_app(engine)
    type_links(app, "\n".join(VIDEO_IDS))
    app.start()
    app.close()
    assert root.state() == "withdrawn"
    engine.go.set()
    end = time.monotonic() + 10
    while root.winfo_exists():  # destroyed means closed cleanly
        assert time.monotonic() < end
        root.update()
        time.sleep(0.01)
    assert engine.calls == VIDEO_IDS[:1]


def test_settings_are_remembered(make_app: Callable[..., App], tmp_path: Path) -> None:
    app = make_app()
    app.file_format.set("txt")
    app.timestamps.set(False)
    app.clean.set(True)
    app.save_english.set(False)
    app.force.set(True)
    app.folder.set(str(tmp_path / "chosen"))
    app.make_default.set(True)
    type_links(app, VIDEO_IDS[0])
    app.start()
    wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    saved, notice = load_settings(tmp_path / "config.json")
    assert notice is None
    assert saved == replace(
        Settings(),
        default_folder=str(tmp_path / "chosen"),
        format="txt",
        timestamps=False,
        save_english=False,
        text_style="clean",
    )
    assert [path.suffix for path in (tmp_path / "chosen").iterdir()] == [".txt"]


def test_folder_is_not_made_default_unless_asked(
    make_app: Callable[..., App], tmp_path: Path
) -> None:
    app = make_app()
    app.folder.set(str(tmp_path / "once"))
    type_links(app, VIDEO_IDS[0])
    app.start()
    wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    assert not (tmp_path / "config.json").exists()


def test_too_many_links(make_app: Callable[..., App]) -> None:
    app = make_app(max_batch=2)
    type_links(app, "\n".join(VIDEO_IDS))
    app.start()
    assert "That's 3 videos. The limit is 2" in app.message.get()
    assert not app.running


def test_paste(make_app: Callable[..., App], root: tk.Toplevel) -> None:
    app = make_app()
    root.clipboard_clear()
    root.clipboard_append(f"https://youtu.be/{VIDEO_IDS[0]}")
    app.paste()
    app.paste()
    assert app.link_text().split() == [f"https://youtu.be/{VIDEO_IDS[0]}"] * 2
    root.clipboard_clear()
    app.paste()
    assert app.message.get() == "The clipboard has no text."


def test_browse(make_app: Callable[..., App], monkeypatch: pytest.MonkeyPatch) -> None:
    app = make_app()
    before = app.folder.get()
    monkeypatch.setattr(gui.filedialog, "askdirectory", lambda **_kwargs: "")
    app.browse()
    assert app.folder.get() == before
    monkeypatch.setattr(gui.filedialog, "askdirectory", lambda **_kwargs: "D:/Notes/Videos")
    app.browse()
    assert app.folder.get() == str(Path("D:/Notes/Videos"))


def test_open_folder(make_app: Callable[..., App], monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    app = make_app()
    app.open_folder()
    assert app.message.get() == "The folder can't be opened."
    type_links(app, VIDEO_IDS[0])
    app.start()
    wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    app.open_folder()
    assert opened == [app.folder.get()]


def test_crash_in_the_batch_is_a_plain_message(make_app: Callable[..., App]) -> None:
    app = make_app()

    def broken(_settings: Settings) -> Services:
        raise RuntimeError("secret detail")

    app._make_services = broken
    type_links(app, VIDEO_IDS[0])
    app.start()
    wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    assert app.message.get() == gui.CRASH_MESSAGE


def test_crash_in_a_button_is_a_plain_message(make_app: Callable[..., App]) -> None:
    app = make_app()
    try:
        raise ValueError("secret")
    except ValueError:
        app._report_crash()
    assert app.message.get() == gui.CRASH_MESSAGE


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (Result("x", Status.SAVED, (Path("a.md"), Path("b.md"))), "Saved: a.md, b.md"),
        (Result("x", Status.SKIPPED, (Path("a.md"),)), "Already saved: a.md"),
        (Result("x", Status.PARTIAL, (Path("a.md"),), "why"), "Saved original only: a.md — why"),
        (Result("x", Status.FAILED, message="why"), "Failed: why"),
    ],
)
def test_describe(result: Result, expected: str) -> None:
    assert describe(result) == expected


def test_demo_engine_needs_no_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(services.FAKE_ENGINE_VARIABLE, "1")
    demo = services.make_services(Settings())
    fast = replace(services.demo_services(0), wait=lambda *_: None)
    assert demo.engines[0].name == "demo"
    from tubetext.core.pipeline import BatchOptions, process_batch

    ids = [f"demo{number:07}" for number in range(8)]
    batch = process_batch(ids, BatchOptions(tmp_path), fast, lambda _event: None)
    statuses = {result.status for result in batch.results}
    assert statuses == {Status.SAVED, Status.PARTIAL, Status.FAILED}
    monkeypatch.delenv(services.FAKE_ENGINE_VARIABLE)
    assert services.make_services(Settings()).engines[0].name == "youtube-transcript-api"


def test_window_title_and_icons(make_app: Callable[..., App], root: tk.Toplevel) -> None:
    app = make_app()
    assert root.title() == "TubeText"
    assert not hasattr(app, "banner")
    size = round(16 * look.ui_scale(root))
    assert {icon.width() for icon in app.ui.icons.values()} == {size}
    assert [icon.width() for icon in app.app_icons] == [64, 48, 32, 24, 16]
    assert str(app.run_button.cget("style")) == "Accent.TButton"


def test_demo_mode_has_a_banner_and_its_own_folder(
    make_app: Callable[..., App], tmp_path: Path
) -> None:
    app = make_app(demo=True)
    assert "DEMO MODE" in app.banner.cget("text")
    type_links(app, VIDEO_IDS[0])
    app.start()
    wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    assert [path.name for path in (tmp_path / "out").iterdir()] == ["_demo"]
    assert len(list((tmp_path / "out" / "_demo").iterdir())) == 1
    assert app.panel.folder == tmp_path / "out" / "_demo"


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_both_themes(root: tk.Toplevel, tmp_path: Path, theme: str) -> None:
    app = App(root, Settings(default_folder=str(tmp_path)), None, theme=theme, demo=False)
    assert app.palette.name == theme
    assert app.links.cget("background") == app.palette.field
    assert ttk.Style(root).theme_use() == f"sun-valley-{theme}"
    root.destroy()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_system_theme_reads_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    import winreg

    for value, expected in ((1, "light"), (0, "dark")):
        monkeypatch.setattr(winreg, "QueryValueEx", lambda _key, _name, v=value: (v, 4))
        assert look.system_theme() == expected

    def missing(*_args: object) -> object:
        raise OSError("no such key")

    monkeypatch.setattr(winreg, "OpenKey", missing)
    assert look.system_theme() == "light"


def test_cli_demo_mode_uses_the_demo_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tubetext import cli

    monkeypatch.setenv(services.FAKE_ENGINE_VARIABLE, "1")
    monkeypatch.setattr(cli, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(cli, "log_path", lambda: tmp_path / "log" / "tubetext.log")
    fast = replace(services.demo_services(0), wait=lambda *_: None)
    assert cli.main(["demo0000000", "-o", str(tmp_path / "out")], lambda _s: fast) == 0
    assert "DEMO MODE" in capsys.readouterr().err
    assert [path.name for path in (tmp_path / "out").iterdir()] == ["_demo"]
    logger = __import__("logging").getLogger("tubetext")
    for handler in logger.handlers[:]:
        handler.close()
        logger.removeHandler(handler)
    logger.propagate = True


def test_theme_files_are_read_again_after_a_failed_read(
    main_window: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    real = look.sv_ttk.set_theme

    def flaky(theme: str, root: tk.Tk) -> None:
        calls.append(theme)
        if len(calls) == 1:
            raise tk.TclError('couldn\'t read file "sv.tcl": no such file or directory')
        real(theme, root)

    monkeypatch.setattr(look.sv_ttk, "set_theme", flaky)
    assert look.apply_theme(main_window, "dark").name == "dark"
    assert calls == ["light", "light", "dark"]
    real("light", main_window)


def test_plain_look_when_theme_files_cannot_be_read(
    main_window: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_theme: str, _root: tk.Tk) -> None:
        raise tk.TclError('couldn\'t read file "sv.tcl": no error')

    monkeypatch.setattr(look.sv_ttk, "set_theme", broken)
    assert look.apply_theme(main_window, "dark") is look.LIGHT


def test_other_theme_errors_are_not_hidden(
    main_window: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_theme: str, _root: tk.Tk) -> None:
        raise tk.TclError("something else")

    monkeypatch.setattr(look.sv_ttk, "set_theme", broken)
    with pytest.raises(tk.TclError):
        look.apply_theme(main_window, "light")


def test_google_checkbox_is_remembered(make_app: Callable[..., App], tmp_path: Path) -> None:
    app = make_app()
    assert app.use_google.get() is True
    texts = [str(child.cget("text")) for child in _all_children(app.root)]
    name, about = settings_page.OPTIONS["use_google"]
    assert "sends the captions of the video to Google" in about
    assert {name, about} <= set(texts)
    assert app.about_english.get() == gui.WITH_GOOGLE  # said where the videos are saved, too
    assert "sent to Google" in gui.WITH_GOOGLE
    press(app, name)
    assert app.about_english.get() == gui.WITHOUT_GOOGLE
    saved, _notice = load_settings(tmp_path / "config.json")
    assert saved.use_google_translate is False
    assert app.open_services().args[0].use_google_translate is False


def press(app: App, text: str, window: tk.Misc | None = None) -> None:
    """Click the button or checkbox with this text."""
    (widget,) = [w for w in _all_children(window or app.root) if w.cget("text") == text]
    widget.invoke()


def _boxes(widget: tk.Misc) -> list[ttk.Combobox]:
    inner = [box for child in widget.winfo_children() for box in _boxes(child)]
    return [widget, *inner] if isinstance(widget, ttk.Combobox) else inner


def _all_children(widget: tk.Misc) -> list[tk.Misc]:
    found = []
    for child in widget.winfo_children():
        if "text" in child.keys():  # noqa: SIM118 - a Tk widget, not a dict
            found.append(child)
        found += _all_children(child)
    return found


HALFWAY = """
import tkinter as tk
from tkinter import ttk
from tubetext import look

window = tk.Tk()
window.withdraw()
themes = look.sv_ttk.TCL_THEME_FILE_PATH.parent / "theme"
real, calls = look.sv_ttk.set_theme, []

def halfway(theme, root):
    calls.append(theme)
    if len(calls) == 1:
        root.tk.call("source", str(themes / "light.tcl"))
        raise tk.TclError('couldn\\'t read file "dark.tcl": no such file or directory')
    real(theme, root)

look.sv_ttk.set_theme = halfway
assert look.apply_theme(window, "dark").name == "dark"
assert ttk.Style(window).theme_use() == "sun-valley-dark"
assert {"sun-valley-light", "sun-valley-dark"} <= set(look._themes(window))
print("theme completed")
"""


def test_theme_read_that_failed_halfway_is_completed(main_window: tk.Tk) -> None:
    """The first theme exists already when the second file can't be read.

    Runs in its own process: a theme can't be unloaded again.
    """
    result = subprocess.run(  # noqa: S603 - our own script
        [sys.executable, "-c", HALFWAY], capture_output=True, text=True, timeout=60, check=False
    )
    assert "theme completed" in result.stdout, result.stderr


# ---- playlists

LIST = "PLaaaaaaaaaaaaaaaa"
LIST_LINK = f"https://www.youtube.com/playlist?list={LIST}"


@pytest.fixture
def playlist_app(make_app: Callable[..., App], monkeypatch: pytest.MonkeyPatch) -> App:
    """An app whose playlist has 60 videos; the second one is private."""
    listed = tuple(
        ListedVideo(f"video{n:06}", f"Title {n}", n, 60, ErrorKind.PRIVATE if n == 2 else None)
        for n in range(1, 61)
    )
    app = make_app()
    factory = app._make_services
    playlist = Playlist(LIST, "My list", listed)
    app._make_services = lambda settings: replace(
        factory(settings), playlist=lambda _playlist_id: playlist
    )
    monkeypatch.setattr(PlaylistPicker, "show", lambda _self: None)  # no pop-ups in tests
    return app


def open_picker(app: App, text: str = LIST_LINK) -> PlaylistPicker:
    type_links(app, text)
    app.start()
    assert app.message.get() == "Looking up the playlist…"
    wait_until(app, lambda: app.picker is not None)
    assert app.picker is not None
    return app.picker


def test_playlist_is_shown_before_anything_is_saved(playlist_app: App, tmp_path: Path) -> None:
    picker = open_picker(playlist_app)
    assert not (tmp_path / "out").exists()
    assert picker.save_button.cget("text") == "Save 50 videos"
    assert "50 videos will be saved now, 9 left" in picker.summary.get()
    lines = picker.list.get_children()
    assert picker.list.item(lines[1], "values")[2] == "Private"
    picker.toggle(lines[1])  # can't be ticked
    assert len(picker.chosen) == 59
    picker.select_none()
    assert "disabled" in picker.save_button.state()
    picker.accept()
    assert playlist_app.picker is picker  # nothing chosen, so nothing happens
    picker.toggle(lines[0])
    picker.toggle(lines[2])
    assert picker.save_button.cget("text") == "Save 2 videos"
    picker.accept()
    app = playlist_app
    wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    assert [name for name, _text in rows(app)] == ["Title 1", "Title 3"]
    folder = tmp_path / "out" / "My list"
    assert len(list(folder.iterdir())) == 2
    assert app.panel.folder == folder


def test_long_playlist_goes_on_in_the_window(playlist_app: App, tmp_path: Path) -> None:
    app = playlist_app
    open_picker(app).accept()
    wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    assert app.message.get() == ("9 videos left. Click Get transcripts again to go on.")
    app.start()
    wait_until(app, lambda: app.picker is not None)
    assert app.picker is not None
    assert app.picker.save_button.cget("text") == "Save 9 videos"
    app.picker.accept()
    wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    assert len(list((tmp_path / "out" / "My list").iterdir())) == 59
    assert app.message.get() == ""


def test_a_block_is_not_hidden_by_what_is_left(playlist_app: App) -> None:
    app = playlist_app
    app.settings = replace(app.settings, max_batch=10)
    factory = app._make_services

    class Blocked(FakeEngine):
        def list_tracks(self, video_id: str) -> tuple[Track, ...]:
            raise FetchError(ErrorKind.BLOCKED)

    app._make_services = lambda settings: replace(factory(settings), engines=(Blocked([]),))
    open_picker(app).accept()
    wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    assert app.message.get() == (
        f"{BLOCKED_MESSAGE} 56 videos left. Click Get transcripts again later to go on."
    )


def test_pasted_videos_and_a_playlist(playlist_app: App, tmp_path: Path) -> None:
    """The videos of single links are saved even if nothing in the playlist is chosen."""
    app = playlist_app
    picker = open_picker(app, f"{LIST_LINK}\n{VIDEO_IDS[0]}")
    assert "This includes 1 video from single links." in picker.summary.get()
    picker.select_none()
    assert picker.save_button.cget("text") == "Save 1 video"
    picker.accept()
    wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    assert [path.name[-18:-7] for path in (tmp_path / "out").iterdir()] == [VIDEO_IDS[0]]
    picker = open_picker(app, f"{LIST_LINK}\n{VIDEO_IDS[0]}")
    assert "1 video from single links already saved." in picker.summary.get()
    assert picker.save_button.cget("text") == "Save 50 videos"
    picker.cancel()


def test_choices_changed_during_the_lookup_count_for_the_next_run(
    playlist_app: App, tmp_path: Path
) -> None:
    app = playlist_app
    app.settings = replace(app.settings, max_batch=2)
    picker = open_picker(app)
    app.folder.set(str(tmp_path / "elsewhere"))
    app.file_format.set("txt")
    picker.accept()
    wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    assert [path.suffix for path in (tmp_path / "out" / "My list").iterdir()] == [".md", ".md"]
    assert not (tmp_path / "elsewhere").exists()


def test_a_link_that_must_wait_is_not_announced(playlist_app: App, own_state: Path) -> None:
    app = playlist_app
    failed = Result(VIDEO_IDS[0], Status.FAILED, error=ErrorKind.NO_CAPTIONS)
    History(app.state_folder).record(failed)
    picker = open_picker(app, f"{LIST_LINK}\n{VIDEO_IDS[0]}")
    assert "50 videos will be saved now, 10 left" in picker.summary.get()
    assert "single links" not in picker.summary.get()
    picker.cancel()


def test_saving_a_long_playlist_again(playlist_app: App) -> None:
    app = playlist_app
    app.settings = replace(app.settings, max_batch=3)
    app.force.set(True)
    picker = open_picker(app)
    assert "one run saves at most 3" in picker.summary.get()
    picker.accept()
    wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    assert "One run saves at most 3, and saving again always starts" in app.message.get()


def test_cancelled_playlist_saves_nothing(playlist_app: App, tmp_path: Path) -> None:
    open_picker(playlist_app).cancel()
    assert playlist_app.picker is None
    assert playlist_app.message.get() == "Nothing was saved."
    assert not playlist_app.running
    assert not (tmp_path / "out").exists()


def test_whole_playlist_is_offered_for_a_video_link(playlist_app: App) -> None:
    app = playlist_app
    type_links(app, f"https://www.youtube.com/watch?v={VIDEO_IDS[0]}&list={LIST}")
    app.root.update()
    assert app.offer.winfo_manager() == "grid"
    app.whole_playlist.set(True)
    app.start()
    wait_until(app, lambda: app.picker is not None)
    assert app.picker is not None
    app.picker.cancel()
    app.links.delete("1.0", "end")
    app.links.insert("1.0", VIDEO_IDS[0])
    app.root.update()
    assert app.offer.winfo_manager() == ""
    assert app.whole_playlist.get() is False


def test_busy_message_in_the_window(make_app: Callable[..., App], own_state: Path) -> None:
    app = make_app()
    type_links(app, VIDEO_IDS[0])
    with fetch_lock(own_state):
        app.start()
        wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    assert "already fetching" in app.message.get()


def test_playlist_that_cannot_be_listed(playlist_app: App) -> None:
    app = playlist_app
    factory = app._make_services

    def hidden(_playlist_id: str) -> Playlist:
        raise FetchError(ErrorKind.NO_PLAYLIST)

    app._make_services = lambda settings: replace(factory(settings), playlist=hidden)
    type_links(app, LIST_LINK)
    app.start()
    wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    assert app.picker is None
    assert "doesn't show this playlist" in rows(app)[0][1]
    assert app.message.get() == ""


# ---- the inbox page


@pytest.fixture
def inbox_app(playlist_app: App) -> App:
    playlist_app.settings = replace(playlist_app.settings, max_batch=3)
    playlist_app.tabs.select(1)
    playlist_app.root.update()
    return playlist_app


def add_to_inbox(app: App, text: str = LIST_LINK) -> str:
    app.inbox.link.set(text)
    app.inbox.add()
    return app.inbox.panel.message.get()


def inbox_lines(app: App) -> list[tuple[str, str]]:
    lines = app.inbox.panel.results
    return [tuple(lines.item(row, "values")) for row in lines.get_children()]  # type: ignore[misc]


def sync_done(app: App) -> Callable[[], bool]:
    return lambda: not app.running and app.inbox.panel.button.cget("text") == "Sync now"


def test_empty_inbox_explains_itself(inbox_app: App) -> None:
    assert "No playlist yet" in inbox_app.inbox.panel.message.get()
    assert "disabled" in inbox_app.inbox.panel.button.state()
    assert "disabled" in inbox_app.inbox.remove_button.state()


def test_sync_in_the_window(inbox_app: App, tmp_path: Path) -> None:
    app = inbox_app
    assert add_to_inbox(app) == "Added. Click Sync now to fetch its videos."
    assert app.inbox.link.get() == ""
    app.folder.set(str(tmp_path / "just this once"))  # the Save page has its own folder
    app.inbox.start()
    assert "disabled" in app.run_button.state()  # one run at a time
    wait_until(app, sync_done(app))
    assert "disabled" not in app.run_button.state()
    names = [path.name for path in (tmp_path / "out" / "My list").iterdir()]
    assert len(names) == 3
    assert [name for name, _text in inbox_lines(app)] == ["Title 1", "Title 3", "Title 4"]
    assert app.inbox.panel.message.get() == "56 videos left. Sync again to go on."
    assert app.inbox.list.item(LIST, "values")[0] == "My list"
    assert app.inbox.panel.counter.get() == "3 of 3"


def test_nothing_new(inbox_app: App) -> None:
    app = inbox_app
    app.settings = replace(app.settings, max_batch=50)
    add_to_inbox(app)
    for text in ("9 videos left. Sync again to go on.", "", "Nothing new."):
        app.inbox.start()
        wait_until(app, sync_done(app), 20)
        assert app.inbox.panel.message.get() == text


def test_stop_a_sync(make_app: Callable[..., App], tmp_path: Path) -> None:
    engine = SlowEngine()
    app = make_app(engine)
    factory = app._make_services
    listed = tuple(ListedVideo(name, name, n) for n, name in enumerate(VIDEO_IDS, 1))
    app._make_services = lambda settings: replace(
        factory(settings), playlist=lambda _id: Playlist(LIST, "My list", listed)
    )
    app.tabs.select(1)
    add_to_inbox(app)
    app.inbox.start()
    wait_until(app, lambda: len(inbox_lines(app)) == 3)
    app.inbox.start()
    assert app.inbox.panel.button.cget("text") == "Stopping…"
    engine.go.set()
    wait_until(app, sync_done(app))
    assert app.inbox.panel.message.get() == "Stopped."
    assert [text for _name, text in inbox_lines(app)][1:] == ["Not processed"] * 2
    assert len(list((tmp_path / "out" / "My list").iterdir())) == 1


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "Paste a playlist link first."),
        ("https://youtu.be/video000001", "This is a link to a video"),
        ("https://www.youtube.com/playlist?list=WL", "never signs in"),
        ("https://evil.com", "Not a YouTube video link"),
    ],
)
def test_links_that_cannot_be_remembered(inbox_app: App, text: str, message: str) -> None:
    assert message in add_to_inbox(inbox_app, text)
    assert inbox_app.inbox.list.get_children() == ()


def test_remove_from_the_inbox(inbox_app: App) -> None:
    app = inbox_app
    add_to_inbox(app)
    assert "already" in add_to_inbox(app)
    app.inbox.list.selection_set(LIST)
    app.root.update()
    assert "disabled" not in app.inbox.remove_button.state()
    app.inbox.remove()
    assert app.inbox.panel.message.get() == "Removed from the inbox. Its files were kept."
    assert app.inbox.list.get_children() == ()


def test_playlist_that_disappeared(inbox_app: App) -> None:
    app = inbox_app
    factory = app._make_services

    def hidden(_playlist_id: str) -> Playlist:
        raise FetchError(ErrorKind.NO_PLAYLIST)

    app._make_services = lambda settings: replace(factory(settings), playlist=hidden)
    add_to_inbox(app)
    app.inbox.start()
    wait_until(app, sync_done(app))
    assert "doesn't show this playlist" in inbox_lines(app)[0][1]


def test_closing_during_a_sync(make_app: Callable[..., App]) -> None:
    engine = SlowEngine()
    app = make_app(engine)
    factory = app._make_services
    listed = (ListedVideo(VIDEO_IDS[0], "One", 1),)
    app._make_services = lambda settings: replace(
        factory(settings), playlist=lambda _id: Playlist(LIST, "My list", listed)
    )
    add_to_inbox(app)
    app.inbox.start()
    app.close()
    engine.go.set()
    end = time.monotonic() + 5
    while app.background.running and time.monotonic() < end:
        app.root.master.update()
        time.sleep(0.01)
    assert not app.background.running
    with pytest.raises(tk.TclError):
        app.root.winfo_width()  # the window is gone


def test_inbox_file_that_cannot_be_read(inbox_app: App) -> None:
    inbox_app.state_folder.mkdir(exist_ok=True)
    (inbox_app.state_folder / "inbox.json").mkdir()
    inbox_app.inbox.refresh()
    assert "can't be read" in inbox_app.inbox.panel.message.get()


def test_the_page_shows_the_folder_that_will_be_used(inbox_app: App, tmp_path: Path) -> None:
    app = inbox_app
    app.folder.set(str(tmp_path / "new home"))
    app.make_default.set(True)
    app.inbox.refresh()
    assert app.inbox.saves_to.get().endswith("new home")
    add_to_inbox(app)
    app.inbox.start()
    wait_until(app, sync_done(app))
    assert (tmp_path / "new home" / "My list").is_dir()
    app.folder.set("nonsense")  # a half-typed folder is not a default
    app.inbox.refresh()
    assert app.inbox.saves_to.get().endswith("new home")
    app.options()


def test_the_page_during_a_sync(inbox_app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    app = inbox_app
    add_to_inbox(app)
    app.inbox.start()
    before = app.inbox.panel.message.get()
    app.inbox.link.set("https://www.youtube.com/playlist?list=PLzzzzzzzzzzzzzzzz")
    app.inbox.add()
    assert app.inbox.panel.message.get() == before
    real, window = inbox_page.Inbox, threading.current_thread()

    def held(folder: Path) -> inbox_page.Inbox:
        if threading.current_thread() is window:
            raise inbox_page.InboxError("held")
        return real(folder)

    with monkeypatch.context() as patch:
        patch.setattr(inbox_page, "Inbox", held)
        app.inbox.refresh()
    assert "disabled" not in app.inbox.panel.button.state()  # Stop still works
    wait_until(app, sync_done(app))


@pytest.mark.parametrize(("notice", "saved"), [(UNREADABLE, False), (NOTICE, True), (None, False)])
def test_when_the_settings_are_stored(inbox_app: App, notice: str | None, saved: bool) -> None:
    """Not after a failed read; and always after a damaged file, also without a change."""
    app = inbox_app
    app._may_save = notice != UNREADABLE
    app._must_save = notice == NOTICE
    app._settings_file.unlink(missing_ok=True)
    app.options()
    assert app._settings_file.exists() is saved
    app.timestamps.set(not app.timestamps.get())
    app.options()
    assert app._settings_file.exists() is (notice != UNREADABLE)


def test_add_while_the_save_page_works(inbox_app: App) -> None:
    inbox_app.background.worker = threading.current_thread()
    try:
        assert "Added." in add_to_inbox(inbox_app)
    finally:
        inbox_app.background.worker = None


def test_format_list(make_app: Callable[..., App], tmp_path: Path) -> None:
    app = make_app()
    (choice,) = [w for w in _widgets(app.root) if isinstance(w, ttk.Combobox)]
    assert choice.get() == "Markdown (.md)"
    choice.current(2)
    choice.event_generate("<<ComboboxSelected>>")
    app.root.update()
    assert app.file_format.get() == "srt"
    app.side_by_side.set(True)
    app.options()
    saved, _notice = load_settings(tmp_path / "config.json")
    assert (saved.format, saved.side_by_side) == ("srt", True)


def _widgets(widget: tk.Misc) -> list[tk.Misc]:
    children = widget.winfo_children()
    return [*children, *(found for child in children for found in _widgets(child))]


# ---- the library page


@pytest.fixture
def library_app(make_app: Callable[..., App], tmp_path: Path) -> App:
    """A window with three saved videos."""
    app = make_app()
    type_links(app, "\n".join(VIDEO_IDS))
    app.start()
    wait_until(app, lambda: not app.running and app.run_button.cget("text") != "Stop")
    return app


def open_library(app: App) -> None:
    app.tabs.select(2)
    app.root.update()
    library_done(app)


def library_done(app: App) -> None:
    wait_until(app, lambda: not app.library.background.running)


def library_lines(app: App) -> list[tuple[str, ...]]:
    lines = app.library.list
    return [tuple(map(str, lines.item(row, "values"))) for row in lines.get_children()]


def ask(app: App, question: str) -> str:
    app.library.question.set(question)
    app.library.refresh()
    library_done(app)
    return app.library.message.get()


def test_library_without_files(make_app: Callable[..., App], tmp_path: Path) -> None:
    app = make_app()
    open_library(app)
    assert app.library.message.get() == f"Nothing saved yet in {tmp_path / 'out'}"
    (tmp_path / "out").mkdir()
    assert ask(app, "") == library_page.EMPTY
    assert "disabled" in app.library.copy_button.state()


def test_library_shows_and_finds(library_app: App, own_state: Path) -> None:
    app = library_app
    open_library(app)
    assert app.library.message.get() == "3 videos saved."
    assert [line[0] for line in library_lines(app)] == ["How Transformers Work"] * 3
    assert "English" in library_lines(app)[0][2]
    assert ask(app, "transformers") == "Found in 3 places in 3 videos."
    assert ask(app, "zebra") == "Nothing found in 3 videos."
    assert library_lines(app) == []
    app.library._clear()
    library_done(app)
    assert len(library_lines(app)) == 3


def test_a_found_passage_and_its_link(library_app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    app = library_app
    opened: list[str] = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    open_library(app)
    ask(app, "text")
    page = app.library
    page.list.selection_set(page.list.get_children()[0])
    app.root.update()
    shown = page.passage.get("1.0", "end")
    assert "How Transformers Work" in shown
    first, last = page.passage.tag_ranges("found")[:2]
    assert page.passage.get(first, last).startswith("text")
    page.copy_link()
    assert app.root.clipboard_get().startswith("https://www.youtube.com/watch?v=video0000")
    page.open_folder()
    assert opened == [str(Path(app.settings.default_folder))]


def test_asking_again_while_it_searches(library_app: App) -> None:
    app = library_app
    app.library.question.set("transformers")
    app.library.refresh()
    app.library.question.set("zebra")
    app.library.refresh()
    wait_until(app, lambda: app.library.message.get() == "Nothing found in 3 videos.")


@pytest.mark.parametrize(
    ("tool", "message", "count"),
    [
        (library_page.make_one, "Made out - AI pack.md from 3 transcripts: about ", 4),
        (library_page.make_clean, "Made 3 clean copies.", 6),
        (library_page.make_sides, library_page.NOTHING_THERE, 3),
    ],
)
def test_tools_for_a_folder(
    library_app: App,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tool: Callable[[Path], str],
    message: str,
    count: int,
) -> None:
    app = library_app
    monkeypatch.setattr(
        library_page.filedialog, "askdirectory", lambda **_options: str(tmp_path / "out")
    )
    app.library.make(tool)
    if tool is library_page.make_one:
        assert app.library.dialog is not None
        app.library.dialog.accept()
    library_done(app)
    assert app.library.message.get().startswith(message)
    assert len(list((tmp_path / "out").iterdir())) == count


@pytest.mark.parametrize("fails", [False, True])
def test_the_result_of_a_tool_stays_when_the_page_is_shown_again(
    library_app: App, monkeypatch: pytest.MonkeyPatch, *, fails: bool
) -> None:
    app = library_app

    def tool(_folder: Path) -> str:
        if fails:
            raise FileSafetyError("The disk is full.")
        return "Made 1 clean copy."

    monkeypatch.setattr(
        library_page.filedialog, "askdirectory", lambda **_options: app.settings.default_folder
    )
    app.library.make(tool)
    app.library.refresh()
    library_done(app)
    result = "The disk is full." if fails else "Made 1 clean copy."
    assert app.library.message.get() == f"{result}\n3 videos saved."
    app.library.make(tool)
    app.library.refresh()
    wait_until(app, lambda: not app.library._tool_runs)
    app.library.refresh()  # once more, while the search after it runs
    library_done(app)
    assert app.library.message.get() == f"{result}\n3 videos saved."
    assert ask(app, "") == "3 videos saved."


def test_something_that_cannot_be_shown_does_not_stop_the_page(
    library_app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_answer: object) -> None:
        raise OverflowError

    monkeypatch.setattr(library_app.library, "_show", broken)
    assert ask(library_app, "") == CRASH_MESSAGE
    monkeypatch.undo()
    assert ask(library_app, "") == "3 videos saved."


@pytest.mark.parametrize("stamp", ["0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-12:00", "x"])
def test_odd_times(stamp: str) -> None:
    assert when(stamp) == "Unknown"


def test_no_folder_chosen(library_app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(library_page.filedialog, "askdirectory", lambda **_options: "")
    library_app.library.make(library_page.make_one)
    assert not library_app.library.background.running


def test_closing_while_the_library_reads(library_app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    app = library_app
    go = threading.Event()

    def slow(_folder: Path) -> str:
        go.wait(5)
        return "done"

    monkeypatch.setattr(
        library_page.filedialog, "askdirectory", lambda **_options: app.settings.default_folder
    )
    app.library.make(slow)
    app.close()
    assert app.root.winfo_exists()  # the files are finished first
    go.set()
    end = time.monotonic() + 5
    with contextlib.suppress(tk.TclError):
        while app.root.winfo_exists():
            assert time.monotonic() < end
            app.root.update()


# ---- the check window


def checked(app: App) -> str:
    app.check()
    assert app.checks is not None
    checks = app.checks
    wait_until(app, lambda: not checks.background.running)
    return checks.text.get("1.0", "end")


def test_check_window_looks_at_the_folder_that_is_chosen(library_app: App, tmp_path: Path) -> None:
    (tmp_path / "a file").write_text("x", "utf-8")
    library_app.folder.set(str(tmp_path / "a file"))
    text = checked(library_app)
    assert "Folder on the Save page" in text
    assert "is not a folder" in text


def test_check_window(library_app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    app = library_app
    asked: list[bool] = []

    def ask(demo: bool) -> Check:
        asked.append(demo)
        return Check("YouTube", State.PROBLEM, "It says no.", "Wait.")

    monkeypatch.setattr(services, "ask_youtube", ask)
    text = checked(app)
    assert "Files can be saved in" in text
    assert asked == []
    window = app.checks
    assert window is not None
    assert window.message.get() == "No problem found."
    window.ask()
    wait_until(app, lambda: not window.background.running)
    assert asked == [False]
    assert "It says no." in window.text.get("1.0", "end")
    assert window.message.get() == "One problem found."
    window.copy()
    assert "PROBLEM  YouTube: It says no." in app.root.clipboard_get()
    app.folder.set(str(Path(app.folder.get()) / "file.txt"))
    Path(app.folder.get()).write_text("x", "utf-8")
    text = checked(app)
    assert app.checks is window  # not a second one, but new results
    assert "It says no." not in text
    assert "is not a folder" in text
    window.close()
    assert not window.window.winfo_exists()


def test_check_window_closed_too_early(library_app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    app, go = library_app, threading.Event()

    seen: list[Place] = []

    def slow(place: Place) -> Iterator[Check]:
        seen.append(place)
        go.wait(5)
        yield Check("One", State.OK, "Fine.")

    monkeypatch.setattr(check_window, "examine", slow)
    app.check()
    window = app.checks
    assert window is not None
    window.close()
    assert window.window.state() == "withdrawn"
    app.folder.set("Q:\\another")
    app.check()  # changed their mind
    assert app.checks is window
    assert not window._closing
    go.set()
    wait_until(app, lambda: not window.background.running)
    assert len(seen) == 2  # the folder was changed, so everything is checked again
    assert seen[-1].chosen == Path("Q:\\another")
    assert window.text.get("1.0", "end").count("Fine.") == 1
    go.clear()
    app.check()
    window.close()
    go.set()
    wait_until(app, lambda: not window.background.running)
    assert not window.window.winfo_exists()


def test_check_window_while_fetching_and_in_the_demo(
    make_app: Callable[..., App], own_state: Path
) -> None:
    app = make_app(demo=True)
    with fetch_lock(app.state_folder):
        assert "being fetched right now" in checked(app)
    assert app.checks is not None
    app.checks.ask()
    checks = app.checks
    wait_until(app, lambda: not checks.background.running)
    assert "nothing was sent" in checks.text.get("1.0", "end")
    checks.close()


# ---- settings, dialogs, recordings, keys


def test_settings_page(
    make_app: Callable[..., App], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, stored = make_app(), tmp_path / "config.json"
    page = app.choices
    app.tabs.select(3)
    for name in ("timestamps", "clean", "side_by_side"):
        press(app, settings_page.OPTIONS[name][0])
    saved, _notice = load_settings(stored)
    assert (saved.timestamps, saved.text_style, saved.side_by_side) == (False, "clean", True)
    monkeypatch.setattr(settings_page.filedialog, "askdirectory", lambda **_options: "")
    page.change()
    app.make_default.set(True)
    monkeypatch.setattr(
        settings_page.filedialog, "askdirectory", lambda **_options: str(tmp_path / "नया")
    )
    page.change()
    assert load_settings(stored)[0].default_folder == str(tmp_path / "नया")
    assert page.folder.get() == app.folder.get() == str(tmp_path / "नया")
    assert app.make_default.get() is False
    app.folder.set(str(tmp_path / "once"))  # chosen for this run, so it stays
    monkeypatch.setattr(
        settings_page.filedialog, "askdirectory", lambda **_options: str(tmp_path / "third")
    )
    page.change()
    assert (page.folder.get(), app.folder.get()) == (
        str(tmp_path / "third"),
        str(tmp_path / "once"),
    )
    assert page.message.get() == ""


def test_settings_that_cannot_be_stored(
    make_app: Callable[..., App], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, stored = make_app(), tmp_path / "config.json"
    with monkeypatch.context() as patch:
        patch.setattr(gui, "save_settings", lambda *_: False)
        press(app, "Clean text")
    assert app.choices.message.get() == settings_page.NOT_STORED
    assert app.options().style == "clean"  # but it counts
    assert load_settings(stored)[0].text_style == "clean"  # stored as soon as it works
    press(app, "Include timestamps")
    assert app.choices.message.get() == ""


def test_what_another_program_stored_is_kept(make_app: Callable[..., App], tmp_path: Path) -> None:
    app, stored = make_app(), tmp_path / "config.json"
    save_settings(replace(Settings(), speech_model="base", max_batch=7), stored)
    press(app, "Clean text")
    saved, _notice = load_settings(stored)
    assert (saved.speech_model, saved.max_batch, saved.text_style) == ("base", 7, "clean")
    stored.write_text("{", "utf-8")
    press(app, "Clean text")
    assert load_settings(stored)[0] == app.settings


def test_pack_dialog(library_app: App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, out = library_app, tmp_path / "out"
    app.root.deiconify()  # a hidden window's dialogs get no keys
    monkeypatch.setattr(library_page.filedialog, "askdirectory", lambda **_options: str(out))
    app.library.make(library_page.make_one)
    dialog = app.library.dialog
    assert dialog is not None
    dialog.window.focus_force()
    dialog.window.update()
    dialog.window.event_generate("<Escape>")
    assert app.library.dialog is None
    assert len(list(out.iterdir())) == 3  # nothing was made
    app.library.make(library_page.make_one)
    dialog = app.library.dialog
    assert dialog is not None
    jump(dialog.size_list, "e")
    assert dialog.size.get() == "Everything in one file"
    dialog.language.set("Both")
    assert dialog.answer() == PackOptions("out", 0, "both")
    app.library.background.worker = threading.current_thread()  # it began meanwhile
    dialog.accept()
    app.library.background.worker = None
    assert "Try again" in app.library.message.get()


@pytest.fixture
def recordings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Two recordings that the user picks in the file dialog. The second is gone by then."""
    files = [tmp_path / "मुलाखत.m4a", tmp_path / "gone.mp3"]
    files[0].write_bytes(b"made up")
    monkeypatch.setattr(gui, "is_installed", lambda: True)
    monkeypatch.setattr(
        gui.filedialog, "askopenfilenames", lambda **_options: tuple(map(str, files))
    )
    return files


def chosen_recordings(app: App) -> recording_window.RecordingDialog:
    app.choose_recordings()
    assert app.recording_dialog is not None
    return app.recording_dialog


def done(app: App) -> Callable[[], bool]:
    return lambda: not app.running and app.run_button.cget("text") == "Get transcripts"


def test_recordings_in_the_demo(
    make_app: Callable[..., App],
    recordings: list[Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TUBETEXT_FAKE_ENGINE", "1")
    app = make_app(demo=True)
    dialog = chosen_recordings(app)
    assert not dialog.missing
    texts = " ".join(str(child.cget("text")) for child in _all_children(dialog.window))
    assert CONSENT in texts
    assert "मुलाखत.m4a, gone.mp3" in texts
    dialog.language.set("Marathi")
    dialog.accept()
    assert app.running
    app.choose_recordings()
    assert app.recording_dialog is None  # one thing after another
    wait_until(app, done(app))
    (name, text), (gone, failed) = rows(app)
    assert (name, gone) == ("मुलाखत.m4a", "gone.mp3")
    assert text.startswith("Saved: मुलाखत [rec-")
    assert failed == "Failed: This file can't be read."
    (saved,) = (tmp_path / "out" / "_demo").glob("*.md")
    assert saved.name.endswith(".mr.md")
    assert app.counter.get() == "2 of 2"


def test_a_model_is_downloaded_only_after_a_yes(
    make_app: Callable[..., App],
    recordings: list[Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[Path, str]] = []

    def loading(
        root: Path, model: SpeechModel, _session: object, report: Callable[..., None], *_: object
    ) -> None:
        asked.append((root, model.name))
        report(1_000_000, 145_000_000)

    monkeypatch.setattr(recording_window, "download", loading)
    monkeypatch.setattr(services, "make_recognizer", lambda _settings: DemoRecognizer())
    app = make_app()
    chosen_recordings(app).cancel()
    assert (app.recording_dialog, app.running, asked) == (None, False, [])
    dialog = chosen_recordings(app)
    jump(dialog.model_list, "b")
    monkeypatch.setattr(
        recording_window.filedialog, "askdirectory", lambda **_options: str(tmp_path / "models")
    )
    dialog.choose_folder()
    about = dialog.about.get()
    assert "148 MB will be downloaded once" in about
    assert "From: huggingface.co/Systran/faster-whisper-base" in about.splitlines()
    assert str(tmp_path / "models" / "whisper-base") in about
    assert dialog.accept_button.cget("text") == "Download and transcribe"
    seen: list[str] = []
    app.message.trace_add("write", lambda *_: seen.append(app.message.get()))
    dialog.accept()
    wait_until(app, done(app))
    assert asked == [(tmp_path / "models", "base")]
    assert "Downloading the speech model: 1 MB of 145 MB" in seen
    assert rows(app)[0][1].startswith("Saved: ")
    saved, _notice = load_settings(tmp_path / "config.json")
    assert (saved.speech_model, saved.speech_model_folder) == ("base", str(tmp_path / "models"))


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (SpeechError("Not enough space."), "Not enough space."),
        (StoppedError(), recording_window.STOPPED_LOADING),
    ],
)
def test_a_download_that_does_not_end(
    make_app: Callable[..., App],
    recordings: list[Path],
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    message: str,
) -> None:
    def fails(*_: object) -> None:
        raise error

    monkeypatch.setattr(recording_window, "download", fails)
    app = make_app()
    chosen_recordings(app).accept()
    wait_until(app, done(app))
    assert app.message.get() == message
    assert [text for _name, text in rows(app)] == ["Not processed", "Not processed"]
    assert not app._settings_file.exists()  # a refused folder is not remembered
    type_links(app, VIDEO_IDS[0])
    app.start()
    wait_until(app, done(app))
    assert load_settings(app._settings_file)[0].speech_model == Settings().speech_model


def test_recordings_without_the_optional_part(
    make_app: Callable[..., App], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gui, "is_installed", lambda: False)
    app = make_app()
    app.choose_recordings()
    assert "tubetext[speech]" in app.message.get()
    monkeypatch.setattr(gui, "is_installed", lambda: True)
    monkeypatch.setattr(gui.filedialog, "askopenfilenames", lambda **_options: "")
    app.choose_recordings()
    assert app.recording_dialog is None


@pytest.mark.parametrize(
    ("done_seconds", "whole", "text", "share"),
    [
        (30, 120, "Listening: 00:30 of 02:00", 1.25),
        (3700, 7200, "Listening: 1:01:40 of 2:00:00", 1 + 3700 / 7200),
        (130, 120, "Listening: 02:10 of 02:10", 2),  # the file said something wrong
        (30, None, "Listening: 00:30", 1),
        (0, 0.0, "Listening: 00:00", 1),
    ],
)
def test_how_far_a_recording_is(
    done_seconds: float, whole: float | None, text: str, share: float
) -> None:
    told = recording_window.heard(recording_window.Listening(2, "x", done_seconds, whole))
    assert told == (text, pytest.approx(share))


def test_keys(make_app: Callable[..., App], root: tk.Toplevel) -> None:
    app = make_app()
    root.deiconify()
    app.links.focus_force()
    app.root.update()
    app.links.event_generate("<Tab>")
    app.root.update()
    assert app.root.focus_get() is not app.links
    assert "\t" not in app.links.get("1.0", "end")
    app.links.focus_force()
    app.root.update()
    app.links.event_generate("<Control-Return>")
    app.root.update()
    assert app.message.get() == "Paste at least one YouTube video link."
    app.message.set("")
    app.run_button.focus_force()
    app.root.update()
    app.run_button.event_generate("<Return>")
    app.root.update()
    assert app.message.get() == "Paste at least one YouTube video link."
    root.withdraw()


def test_the_icon_is_the_logo() -> None:
    """The numbers in the code are those of the logo file."""
    logo = (Path(__file__).parent.parent / "docs" / "assets" / "logo.svg").read_text("utf-8")
    boxes = re.findall(
        r'<rect x="(\d+)" y="(\d+)" width="(\d+)" height="(\d+)" rx="(\d+)" fill="(.*?)"', logo
    )
    lines = [(tuple(map(int, numbers)), color.lower()) for *numbers, color in boxes]
    assert lines == [(look.LOGO_TILE, look.LOGO_BLUE), *look.LOGO_LINES]
    assert 'd="M38 30h52a12 12 0 0 1 12 12v32a12 12 0 0 1-12 12H58l-16 14v-14h-4a' in logo
    assert look.logo_color(1, 1) is None
    assert look.logo_color(12, 64) == look.LOGO_BLUE
    assert look.logo_color(45, 92) == "#ffffff"
    assert look.logo_color(45, 47) == "#f59e0b"


def test_grey_text_is_grey(make_app: Callable[..., App]) -> None:
    """The theme gives labels a colour of its own, which would win over a style."""
    app = make_app()
    app.root.update()
    texts = {str(w.cget("text")): w for w in _all_children(app.root) if isinstance(w, ttk.Label)}
    for text in (gui.SUBTITLE, inbox_page.INTRO, settings_page.INTRO):
        assert str(texts[text].cget("foreground")) == app.palette.subtle


def test_the_window_fits_on_the_screen(make_app: Callable[..., App], root: tk.Toplevel) -> None:
    app = make_app()
    app.show()
    root.update()
    assert root.winfo_height() <= root.winfo_screenheight()
    assert root.minsize()[1] <= root.winfo_screenheight()
    root.withdraw()


def _cloaked(window: tk.Misc) -> int | None:
    """Ask Windows whether it hides a window that counts as shown. None: it can't say."""
    value = ctypes.c_int(-1)
    handle = ctypes.windll.user32.GetParent(window.winfo_id())
    where = ctypes.byref(value)
    failed = ctypes.windll.dwmapi.DwmGetWindowAttribute(handle, 14, where, ctypes.sizeof(value))
    return None if failed else value.value


def test_the_window_appears_when_it_is_drawn(
    make_app: Callable[..., App], root: tk.Toplevel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It used to appear empty, and its parts were drawn one after another."""
    app = make_app()
    steps: list[str] = []
    cover, show, update = look._cover, root.deiconify, root.update
    monkeypatch.setattr(
        look, "_cover", lambda window, hidden: (steps.append(f"{hidden}"), cover(window, hidden))
    )
    monkeypatch.setattr(root, "deiconify", lambda: (steps.append("shown"), show()))
    monkeypatch.setattr(root, "update", lambda: (steps.append("drawn"), update()))
    app.show()
    assert steps == ["True", "shown", "drawn", "False"]
    assert root.winfo_viewable()
    root.withdraw()


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows can cover a window")
def test_a_window_never_stays_covered(root: tk.Toplevel) -> None:
    root.deiconify()
    root.update()
    before = _cloaked(root)
    with pytest.raises(RuntimeError), look.covered(root):
        assert before is None or _cloaked(root)
        raise RuntimeError("while it is drawn")
    assert _cloaked(root) == before
    root.withdraw()


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_the_area_behind_the_pages_looks_like_the_theme(main_window: tk.Tk, theme: str) -> None:
    """It is filled with larger pictures, only for speed."""
    look.apply_theme(main_window, theme)
    call = main_window.tk.call
    assert look.TILE_NAME in str(call("ttk::style", "layout", "TNotebook"))
    small = call("set", f"::ttk::theme::sv_{theme}::I(notebook-border)")
    (large,) = (
        name
        for name in main_window.image_names()
        if call("image", "type", name) == "photo"
        and call("image", "width", name) == look.TILE_SIZE
        and call(name, "get", 80, 80) == call(small, "get", 20, 20)
    )

    def pixel(picture: str, x: int, y: int) -> tuple[object, object]:
        return call(picture, "get", x, y), call(picture, "transparency", "get", x, y)

    end, small_end = look.TILE_SIZE - 1, int(call("image", "width", small)) - 1
    for x in range(look.TILE_EDGE):
        for y in range(look.TILE_EDGE):
            assert pixel(large, x, y) == pixel(small, x, y)
            assert pixel(large, end - x, end - y) == pixel(small, small_end - x, small_end - y)
        assert pixel(large, 80, x) == pixel(small, 20, x)
        assert pixel(large, end - x, 80) == pixel(small, small_end - x, 20)


def test_a_theme_without_that_picture_still_works(
    main_window: tk.Tk, monkeypatch: pytest.MonkeyPatch
) -> None:
    def gone(_root: tk.Tk, _theme: str) -> None:
        raise tk.TclError("no such element in array")

    monkeypatch.setattr(look, "_large_tiles", gone)
    assert look.apply_theme(main_window, "dark").name == "dark"


def test_low_windows_can_be_scrolled(make_app: Callable[..., App], root: tk.Toplevel) -> None:
    app = make_app()
    root.minsize(1, 1)
    root.geometry(f"{app._px(660)}x{app._px(350)}")
    root.deiconify()
    root.update()
    for number, page in enumerate(app.pages):
        app.tabs.select(number)
        root.update()
        assert page.scrolls, number
    page = app.pages[3]
    box = next(w for w in _all_children(page.page) if w.cget("text").startswith("Use Google"))

    def seen() -> bool:
        top = box.winfo_rooty() - page.outer.winfo_rooty()
        return 0 <= top <= page.outer.winfo_height() - box.winfo_height()

    assert not seen()
    box.focus_force()  # with Tab
    root.update()
    assert seen()
    page._view.yview_moveto(0)
    root.update()
    for _turn in range(20):
        box.event_generate("<MouseWheel>", delta=-120)
    root.update()
    assert page._view.yview()[1] == 1
    root.geometry(f"{app._px(660)}x{app._px(800)}")
    root.update()
    root.update()
    assert not page.scrolls
    assert page._view.yview() == (0, 1)
    box.event_generate("<MouseWheel>", delta=-120)
    root.update()
    assert page._view.yview() == (0, 1)
    app.tabs.select(0)
    root.geometry(f"{app._px(660)}x{app._px(350)}")
    root.update()
    root.update()
    page, before = app.pages[0], app.file_format.get()
    (choice,) = _boxes(page.page)
    choice.event_generate("<MouseWheel>", delta=-120)  # the page moves, not the choice
    root.update()
    assert app.file_format.get() == before
    assert page._view.yview()[0] > 0
    root.withdraw()


def test_changing_the_page_with_the_keyboard(
    make_app: Callable[..., App], root: tk.Toplevel
) -> None:
    app = make_app()
    root.deiconify()
    root.update()
    for key, number in (("<Control-Tab>", 1), ("<Control-Shift-Tab>", 3)):
        app.tabs.select(0)
        app.links.focus_force()
        root.update()
        app.links.event_generate(key)
        root.update()
        assert app.tabs.index("current") == number
    root.withdraw()


def test_a_locked_settings_file_does_not_stop_the_window(
    make_app: Callable[..., App], recordings: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Saving takes a moment then, so it is tried once per run and not with every report."""
    tried: list[Settings] = []

    def held(settings: Settings, _path: Path) -> bool:
        tried.append(settings)
        return False

    def loading(*arguments: Any) -> None:  # noqa: ANN401
        for number in range(50):
            arguments[3](number, 50)

    monkeypatch.setattr(gui, "save_settings", held)
    monkeypatch.setattr(recording_window, "REPORT_SECONDS", 0)
    monkeypatch.setattr(recording_window, "download", loading)
    monkeypatch.setattr(services, "make_recognizer", lambda _settings: DemoRecognizer(0))
    app = make_app()
    dialog = chosen_recordings(app)
    jump(dialog.model_list, "b")
    dialog.accept()
    wait_until(app, done(app))
    assert [settings.speech_model for settings in tried] == ["base"]


def test_settings_changed_during_a_run(make_app: Callable[..., App]) -> None:
    """The run goes on with Google Translate, so the Save page must not say otherwise."""
    engine = SlowEngine()
    app = make_app(engine)
    type_links(app, VIDEO_IDS[0])
    app.start()
    assert "disabled" in app.recording_button.state()
    press(app, settings_page.OPTIONS["use_google"][0])
    assert app.choices.message.get() == settings_page.NEXT_RUN
    assert app.about_english.get() == gui.WITH_GOOGLE
    engine.go.set()
    wait_until(app, done(app))
    assert app.about_english.get() == gui.WITHOUT_GOOGLE
    assert "disabled" not in app.recording_button.state()


def test_settings_changed_while_a_playlist_is_looked_up(playlist_app: App) -> None:
    app, used = playlist_app, []
    factory = app._make_services

    def noting(settings: Settings) -> Services:
        used.append(settings.use_google_translate)
        return factory(settings)

    app._make_services = noting
    type_links(app, LIST_LINK)
    app.start()
    press(app, settings_page.OPTIONS["use_google"][0])
    assert app.choices.message.get() == settings_page.NEXT_RUN
    wait_until(app, lambda: app.picker is not None)
    assert app.picker is not None
    assert app.about_english.get() == gui.WITH_GOOGLE  # when the user decides
    app.picker.accept()
    assert app.about_english.get() == gui.WITH_GOOGLE
    wait_until(app, done(app))
    assert used == [True, True]  # as it began, and as both pages say
    assert app.about_english.get() == gui.WITHOUT_GOOGLE


@pytest.mark.parametrize(("top", "expected"), [(100, 160), (500, 210), (900, 960), (-700, -640)])
def test_place_of_a_dialog(
    make_app: Callable[..., App], root: tk.Toplevel, top: int, expected: int
) -> None:
    """It stays on a low screen, and with its window if that is on another one."""
    app = make_app()
    dialog = recording_window.RecordingDialog(
        root, app.ui, app.settings, [Path("a.mp3")], lambda _choice: None
    )
    window: Any = dialog.window
    placed: list[str] = []
    dialog.ui = replace(app.ui, scale=1.0)
    window.winfo_screenheight, window.winfo_reqheight = lambda: 800, lambda: 500
    window.geometry, window.deiconify = placed.append, lambda: None
    root.winfo_rooty = lambda: top  # type: ignore[method-assign]
    dialog.show(dialog.language_list)
    assert placed[0].split("+")[-1] == str(expected)
    dialog.cancel()


def test_only_a_download_that_was_shown_is_done(
    make_app: Callable[..., App], recordings: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recording_window, "is_there", lambda *_: True)
    dialog = chosen_recordings(make_app())
    assert dialog.accept_button.cget("text") == "Transcribe"
    monkeypatch.setattr(recording_window, "is_there", lambda *_: False)  # deleted meanwhile
    assert dialog.answer().download is False
    dialog.cancel()


def test_my_default_counts_even_if_another_program_stored_one(
    make_app: Callable[..., App], tmp_path: Path
) -> None:
    app, stored = make_app(), tmp_path / "config.json"
    save_settings(replace(Settings(), default_folder=str(tmp_path / "theirs")), stored)
    app.make_default.set(True)
    app.options()
    assert load_settings(stored)[0].default_folder == app.folder.get()


def test_a_settings_file_that_is_damaged_later(
    make_app: Callable[..., App], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, stored = make_app(), tmp_path / "config.json"
    stored.write_text('{"max_batch": 7,,}', "utf-8")
    press(app, "Clean text")
    assert load_settings(stored)[0].text_style == "clean"
    assert "7,," in (tmp_path / "config.json.bak").read_text("utf-8")
    assert app.choices.message.get() == settings_page.REPLACED
    press(app, "Clean text")
    assert app.choices.message.get() == ""
    monkeypatch.setattr(gui, "load_settings", lambda _path: (Settings(), f"x {UNREADABLE}"))
    before = stored.read_bytes()
    press(app, "Clean text")
    assert stored.read_bytes() == before  # it may hold something else, so it is left alone
    assert app.choices.message.get() == settings_page.NOT_STORED


def test_a_run_tells_about_a_damaged_settings_file(
    make_app: Callable[..., App], tmp_path: Path
) -> None:
    app = make_app()
    (tmp_path / "config.json").write_text("{", "utf-8")
    app.timestamps.set(False)
    type_links(app, VIDEO_IDS[0])
    app.start()
    wait_until(app, done(app))
    assert app.message.get() == settings_page.REPLACED
    app.start()
    wait_until(app, done(app))
    assert app.message.get() == ""


@pytest.mark.parametrize(("left", "expected"), [(-300, 0), (-1000, -950)])
def test_a_dialog_at_the_left_edge(
    make_app: Callable[..., App], root: tk.Toplevel, left: int, expected: int
) -> None:
    app = make_app()
    dialog = recording_window.RecordingDialog(
        root, app.ui, app.settings, [Path("a.mp3")], lambda _choice: None
    )
    window: Any = dialog.window
    placed: list[str] = []
    window.winfo_reqwidth, window.deiconify = lambda: 500, lambda: None
    window.geometry = placed.append
    root.winfo_rootx, root.winfo_width = lambda: left, lambda: 600  # type: ignore[method-assign]
    dialog.show(dialog.language_list)
    assert placed[0].split("+")[1] == str(expected)
    dialog.cancel()


def test_long_names_of_recordings(make_app: Callable[..., App], root: tk.Toplevel) -> None:
    long = "a very long name " * 12 + "part 2.m4a"
    assert recording_window.shorten(long).endswith("\u2026 part 2.m4a")
    assert len(recording_window.shorten(long)) == recording_window.LONG_NAME
    app = make_app()
    dialog = recording_window.RecordingDialog(
        root, app.ui, app.settings, [Path(long)] * 3, lambda _choice: None
    )
    dialog.show(dialog.language_list)
    dialog.window.update()
    bottom = dialog.window.winfo_rooty() + dialog.window.winfo_height()
    assert bottom <= dialog.window.winfo_screenheight()
    dialog.cancel()


def test_the_list_stays_where_the_user_scrolled(make_app: Callable[..., App]) -> None:
    app = make_app()
    app.panel.expect([(str(number), str(number)) for number in range(60)], Path())
    seen: list[str] = []
    app.results.see = seen.append  # type: ignore[method-assign, assignment]
    app.panel.progressed("0", "Listening", 0.5)
    assert seen == []
    assert rows(app)[0] == ("0", "Listening")


def test_the_demo_does_not_touch_the_real_settings(
    make_app: Callable[..., App], tmp_path: Path
) -> None:
    stored = tmp_path / "config.json"
    save_settings(Settings(default_folder=str(tmp_path / "out"), format="txt"), stored)
    before = stored.read_bytes()
    app = make_app(demo=True, format="txt")
    app.file_format.set("srt")
    app.use_google.set(False)
    press(app, "Clean text")
    assert app.choices.message.get() == settings_page.DEMO_ONLY
    assert app.options().style == "clean"  # it counts in this window
    assert app.set_default_folder(tmp_path / "other") == settings_page.DEMO_ONLY
    assert stored.read_bytes() == before


def test_a_sync_tells_about_a_damaged_settings_file(inbox_app: App, tmp_path: Path) -> None:
    app = inbox_app
    add_to_inbox(app)
    (tmp_path / "config.json").write_text("{", "utf-8")
    app.timestamps.set(False)
    app.inbox.start()
    assert app.set_default_folder(tmp_path / "other") == ""  # has nothing to tell itself
    wait_until(app, sync_done(app))
    assert settings_page.REPLACED in app.inbox.panel.message.get()
    assert app._notice == ""


AI_CHOICE = settings_page.OPTIONS["ai_recordings"][0]


def ai_may_read(stored: Path) -> bool:
    return read_settings(stored).ai_can_read_recordings


def test_what_ai_programs_may_read(
    make_app: Callable[..., App], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, stored = make_app(), tmp_path / "config.json"
    app.tabs.select(3)
    app.root.update()
    assert app.ai_recordings.get() is False
    press(app, AI_CHOICE)
    assert ai_may_read(stored) is True
    assert app.choices.message.get() == ""
    press(app, "Clean text")  # leaves it alone
    assert ai_may_read(stored) is True
    with monkeypatch.context() as patch:
        patch.setattr(gui, "save_settings", lambda *_: False)
        press(app, AI_CHOICE)
        assert app.choices.message.get() == settings_page.AI_NOT_STORED
        assert app.ai_recordings.get() is True  # what still counts
    press(app, "Clean text")  # and it isn't changed behind the user's back
    assert ai_may_read(stored) is True
    press(app, AI_CHOICE)
    assert ai_may_read(stored) is False


def test_two_windows_show_what_ai_programs_may_read(
    make_app: Callable[..., App], tmp_path: Path
) -> None:
    app, stored = make_app(ai_can_read_recordings=True), tmp_path / "config.json"
    save_settings(Settings(ai_can_read_recordings=False), stored)  # by another window
    app.choices.refresh()
    assert app.ai_recordings.get() is False
    save_settings(Settings(ai_can_read_recordings=True), stored)
    app._focused(focus_on(app.root))
    assert app.ai_recordings.get() is True
    press(app, AI_CHOICE)
    assert ai_may_read(stored) is False


def focus_on(widget: tk.Misc) -> "tk.Event[tk.Misc]":
    event: tk.Event[tk.Misc] = tk.Event()
    event.widget = widget
    return event


@pytest.mark.parametrize("damage", ["damaged", "gone"])
def test_a_lost_settings_file_never_allows_recordings(
    make_app: Callable[..., App], tmp_path: Path, damage: str
) -> None:
    app, stored = make_app(ai_can_read_recordings=True), tmp_path / "config.json"
    if damage == "damaged":
        stored.write_text("{", "utf-8")
    press(app, "Clean text")
    assert ai_may_read(stored) is False
    assert app.ai_recordings.get() is False
    if damage == "damaged":
        stored.write_text("{", "utf-8")
        assert app.ai_may_read_recordings() is False
        press(app, AI_CHOICE)  # now the user asks for it
        assert ai_may_read(stored) is True
        assert app.choices.message.get() == settings_page.REPLACED


def test_a_window_that_could_not_read_the_settings(
    make_app: Callable[..., App], tmp_path: Path
) -> None:
    app, stored = make_app(), tmp_path / "config.json"
    app._may_save = False
    save_settings(Settings(ai_can_read_recordings=True), stored)
    app.choices.refresh()
    assert app.ai_recordings.get() is True
    press(app, AI_CHOICE)
    assert (app.ai_recordings.get(), ai_may_read(stored)) == (True, True)
    assert app.choices.message.get() == settings_page.AI_NOT_STORED


def test_the_demo_changes_nothing_for_ai_programs(
    make_app: Callable[..., App], tmp_path: Path
) -> None:
    app = make_app(demo=True)
    press(app, AI_CHOICE)
    assert app.choices.message.get() == settings_page.AI_IN_DEMO
    assert app.ai_recordings.get() is False
    assert not (tmp_path / "config.json").exists()
