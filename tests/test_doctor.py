"""Tests for the doctor: what it finds, what it says, and that it sends nothing by itself."""

import re
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import requests

from tubetext.core import config, doctor
from tubetext.core.doctor import Check, Place, State, ask_youtube, examine, plain, report
from tubetext.core.errors import BLOCKED_MESSAGE, ErrorKind, explain
from tubetext.core.history import History
from tubetext.core.ledger import Ledger
from tubetext.core.library import Library
from tubetext.core.models import Result, Status
from tubetext.core.network import YouTubeSession
from tubetext.core.runner import fetch_lock

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)


@pytest.fixture
def place(tmp_path: Path) -> Place:
    for name in ("saved", "state"):
        (tmp_path / name).mkdir()
    return Place(tmp_path / "saved", tmp_path / "state", tmp_path / "tubetext.log")


def look(place: Place) -> dict[str, Check]:
    return {check.name: check for check in examine(place, NOW)}


def test_all_is_well(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        doctor.importlib.metadata, "version", lambda name: "2.4.1" if name == "mcp" else "2026.12.1"
    )
    checks = look(place)
    assert {check.state for check in checks.values()} == {State.OK}
    assert "yt-dlp 2026.12.1" in checks["Versions"].text
    assert list(place.folder.iterdir()) == []  # the test file is gone again
    assert "PROBLEM" not in report(checks.values())


@pytest.mark.parametrize(
    ("version", "state", "text"),
    [(None, State.OK, "not installed"), ("2.9", State.OK, "2.9"), ("1.27.0", State.PROBLEM, "2")],
)
def test_the_optional_mcp_server(
    place: Place, monkeypatch: pytest.MonkeyPatch, version: str | None, state: State, text: str
) -> None:
    monkeypatch.setattr(doctor, "_version", lambda name: version if name == "mcp" else "1.0")
    check = look(place)["Optional parts"]
    assert check.state is state
    assert text in check.text


def test_a_first_start_makes_no_folders(tmp_path: Path) -> None:
    place = Place(tmp_path / "saved", tmp_path / "state", tmp_path / "logs" / "tubetext.log")
    checks = look(place)
    assert not [check for check in checks.values() if check.state is State.PROBLEM]
    assert "doesn't exist yet" in checks["Your folder"].text
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("version", "state", "text"),
    [
        ("2026.11.23", State.OK, ""),
        ("2026.08.01", State.NOTE, "145 days old"),
        ("2026.08.01.dev0", State.NOTE, "145 days old"),
        ("2026.99.99", State.OK, ""),
        ("nightly", State.OK, ""),
    ],
)
def test_old_libraries(
    place: Place, monkeypatch: pytest.MonkeyPatch, version: str, state: State, text: str
) -> None:
    monkeypatch.setattr(doctor.importlib.metadata, "version", lambda _name: version)
    check = look(place)["Versions"]
    assert check.state is state
    assert text in check.text
    assert ("yt-dlp" in check.advice) == (state is State.NOTE)


def test_a_missing_library(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    def version(_name: str) -> str:
        raise doctor.importlib.metadata.PackageNotFoundError

    monkeypatch.setattr(doctor.importlib.metadata, "version", version)
    check = look(place)["Versions"]
    assert check.state is State.PROBLEM
    assert "yt-dlp missing" in check.text


@pytest.mark.parametrize(
    ("prefix", "command"), [("pipx/venvs/tubetext", "pipx runpip tubetext"), ("venv", "python -m")]
)
def test_how_to_update(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, prefix: str, command: str
) -> None:
    monkeypatch.setattr(doctor.sys, "prefix", str(tmp_path / prefix))
    assert command in doctor.how_to_update()


def test_a_folder_that_denies_access(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path.open

    def deny(self: Path, mode: str = "r", *args: object, **kwargs: object) -> object:
        if mode == "xb":
            raise PermissionError
        return real(self, mode, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(Path, "open", deny)
    checks = look(place)
    assert checks["Your folder"].state is State.PROBLEM
    assert "Choose another folder" in checks["Your folder"].advice
    assert checks["TubeText's own folder"].state is State.PROBLEM


def test_a_folder_that_is_a_file(place: Place) -> None:
    file = place.folder / "file"
    file.touch()
    check = look(Place(file, place.state, place.log))["Your folder"]
    assert (check.state, "is not a folder" in check.text) == (State.PROBLEM, True)


def test_a_drive_that_is_not_there(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "exists", lambda _path: False)
    check = look(place)["Your folder"]
    assert (check.state, "drive that isn't there" in check.text) == (State.PROBLEM, True)


def test_a_full_drive(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor.shutil, "disk_usage", lambda _path: SimpleNamespace(free=5_000_000))
    check = look(place)["Your folder"]
    assert check.state is State.PROBLEM
    assert "only 5 MB" in check.text


def test_settings_that_cannot_be_used(place: Place) -> None:
    check = look(Place(place.folder, place.state, place.log, "They are damaged."))["Settings"]
    assert (check.state, check.text) == (State.PROBLEM, "They are damaged.")


def test_the_index(place: Place) -> None:
    assert "Not there yet" in look(place)["Search index"].text
    with Library(place.state, place.folder) as library:
        library.update()
    assert look(place)["Search index"].text.endswith("last search: 0")
    (file,) = (place.state / "index").glob("*.db")
    file.write_bytes(b"something else entirely" * 500)
    check = look(place)["Search index"]
    assert check.state is State.PROBLEM
    assert "tubetext search --rebuild" in check.advice
    assert file.read_bytes().startswith(b"something else")  # only looked at


def test_an_index_of_another_version(place: Place) -> None:
    with Library(place.state, place.folder) as library:
        library.update()
    (file,) = (place.state / "index").glob("*.db")
    base = sqlite3.connect(file)
    base.execute("PRAGMA user_version = 77")
    base.close()
    assert look(place)["Search index"].state is State.OK


def test_while_something_is_fetched(place: Place) -> None:
    with fetch_lock(place.state):
        assert look(place)["Fetching"].state is State.NOTE
    assert look(place)["Fetching"].state is State.OK


def test_last_failures(place: Place) -> None:
    history = History(place.state)
    for number, kind in enumerate(("OUTDATED", "BLOCKED", "BLOCKED", "NETWORK")):
        when = NOW - (timedelta(days=30) if kind == "NETWORK" else timedelta(hours=9 - number))
        result = Result(f"video{number:06}", Status.FAILED, error=ErrorKind[kind])
        history.record(result, when)
    history.record_playlist("PLsecret", ErrorKind.NO_PLAYLIST, NOW)
    history.record(Result("video000009", Status.PARTIAL), NOW)
    history.record(Result("video000010", Status.FAILED), NOW)
    check = look(place)["Last failures"]
    lines = check.text.splitlines()
    assert len(lines) == 5  # the one from last month is left out
    assert f"2 \u00d7 {BLOCKED_MESSAGE}" in check.text
    assert "no English version" in check.text
    assert "could not be saved" in check.text
    assert "doctor" not in check.text  # this is the doctor
    assert "Update" in check.advice
    assert "video0" not in check.text
    assert "PLsecret" not in check.text


def test_the_log(place: Place) -> None:
    lines = (
        "2026-11-01 10:00:00,001 ERROR tubetext.pipeline: long ago",
        "2026-12-24 10:00:00,001 WARNING tubetext.pipeline: no-captions",
        "2026-12-24 10:00:01,001 ERROR tubetext.pipeline: videosecret: unexpected error",
        "Traceback (most recent call last): 2026-12-24 10:00:00,001 ERROR x",
    )
    place.log.write_text("\n".join(lines), "utf-8")
    check = look(place)["Log file"]
    assert check.state is State.NOTE
    assert "7 days: 1, the latest on 2026-12-24 10:00" in check.text
    assert "secret" not in check.text
    place.log.write_bytes(b"\xff\xfe" * 300_000)
    assert look(place)["Log file"].state is State.OK


def test_the_log_is_read_to_the_start_and_in_its_older_files(place: Place) -> None:
    error = "2026-12-24 10:00:01,001 ERROR tubetext.pipeline: unexpected error\n"
    warning = "2026-12-24 10:00:02,001 WARNING tubetext.pipeline: no-captions\n"
    place.log.write_text(error + warning * 8_000, "utf-8")
    place.log.with_name("tubetext.log.1").write_text(error, "utf-8")
    assert "7 days: 2, the latest" in look(place)["Log file"].text


def test_a_new_folder_that_cannot_be_made(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    (place.folder / "file").write_text("x", "utf-8")
    below_a_file = replace(place, folder=place.folder / "file" / "new")
    assert "is not a folder" in look(below_a_file)["Your folder"].text
    new = replace(place, folder=place.folder / "a" / "b")
    assert look(new)["Your folder"].state is State.OK
    monkeypatch.setattr(doctor.shutil, "disk_usage", lambda _path: SimpleNamespace(free=5_000_000))
    assert "only 5 MB" in look(new)["Your folder"].text
    monkeypatch.setattr(doctor, "_cannot_write", lambda _folder, **_more: "No files.")
    assert look(new)["Your folder"].text == "No files."
    assert not (place.folder / "a").exists()


def test_the_folder_chosen_in_the_window(place: Place, tmp_path: Path) -> None:
    assert "Folder on the Save page" not in look(replace(place, chosen=place.folder))
    (tmp_path / "file").write_text("x", "utf-8")
    checks = look(replace(place, chosen=tmp_path / "file"))
    assert checks["Your folder"].state is State.OK
    assert checks["Folder on the Save page"].state is State.PROBLEM


def test_a_scanner_that_holds_the_test_file(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    real, tries = Path.unlink, []

    def held_once(path: Path, missing_ok: bool = False) -> None:
        tries.append(path)
        if len(tries) == 1:
            raise PermissionError("in use")
        real(path, missing_ok)

    monkeypatch.setattr(Path, "unlink", held_once)
    assert look(place)["Your folder"].state is State.OK
    assert list(place.folder.iterdir()) == []


def test_files_that_cannot_be_removed(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(_path: Path, missing_ok: bool = False) -> None:
        raise PermissionError

    monkeypatch.setattr(config, "PATIENT_PAUSE", 0)
    monkeypatch.setattr(Path, "unlink", denied)
    check = look(place)["Your folder"]
    (left,) = place.folder.iterdir()
    assert check.state is State.PROBLEM
    assert "not renamed or deleted" in check.text
    assert left.name in check.text


def test_a_place_that_allows_only_new_folders(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As directly on C:, for a user who is no administrator."""
    real = Path.open

    def no_files_there(path: Path, *arguments: Any, **more: Any) -> Any:
        if path.parent == place.folder:
            raise PermissionError
        return real(path, *arguments, **more)

    monkeypatch.setattr(Path, "open", no_files_there)
    assert look(place)["Your folder"].state is State.PROBLEM
    assert look(replace(place, folder=place.folder / "new"))["Your folder"].state is State.OK
    assert list(place.folder.iterdir()) == []


def test_a_new_folder_without_any_rights(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path.open

    def denied(path: Path, *arguments: Any, **more: Any) -> Any:
        if path.is_relative_to(place.folder):
            raise PermissionError
        return real(path, *arguments, **more)

    new = replace(place, folder=place.folder / "new")
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", denied)
        assert "No files can be saved" in look(new)["Your folder"].text
    assert list(place.folder.iterdir()) == []
    with monkeypatch.context() as patch:
        patch.setattr(Path, "mkdir", denied)
        assert "No files can be saved" in look(new)["Your folder"].text


def test_the_check_leaves_no_lock_file(place: Place) -> None:
    look(place)
    assert list(place.state.iterdir()) == []


def test_one_broken_check_does_not_hide_the_others(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(_state: Path) -> None:
        raise RuntimeError("inner detail")

    monkeypatch.setattr(doctor, "History", crash)
    checks = look(place)
    assert checks["Last failures"].state is State.PROBLEM
    assert "inner detail" not in report(checks.values())
    assert checks["Log file"].state is State.OK


def test_the_report_has_no_user_name(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "somebody")
    assert plain(tmp_path / "somebody" / "Documents" / "x") == str(Path("~/Documents/x"))
    assert plain(tmp_path / "other") == str(tmp_path / "other")
    place = Place(tmp_path / "somebody" / "a", tmp_path / "somebody" / "b", tmp_path / "somebody")
    assert "somebody" not in report(examine(place, NOW))


def test_the_report() -> None:
    checks = [
        Check("One", State.OK, "Fine."),
        Check("Two", State.PROBLEM, "Bad.\nWorse.", "Do this."),
    ]
    assert report(checks) == (
        "ok       One: Fine.\nPROBLEM  Two: Bad.\n         Worse.\n         -> Do this."
    )


def test_ages() -> None:
    assert doctor._age("2026.1.31", date(2026, 2, 1)) == timedelta(days=1)


# ---- the one request


def answered(status: int = 200, text: str = "<html>", location: str = "") -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = text.encode()
    response.headers["Location"] = location
    return response


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[str]]:
    """Make the session answer with something, and collect the addresses."""
    addresses: list[str] = []

    def prepare(answer: requests.Response | Exception) -> list[str]:
        def send(_self: object, request: requests.PreparedRequest, **_more: object) -> object:
            addresses.append(str(request.url))
            if isinstance(answer, Exception):
                raise answer
            answer.request, answer.url = request, str(request.url)
            return answer

        monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
        return addresses

    return prepare


@pytest.mark.parametrize(
    ("answer", "state", "text"),
    [
        (answered(), State.OK, "can be reached"),
        (answered(302, location="https://consent.youtube.com/m"), State.OK, "can be reached"),
        (answered(429), State.PROBLEM, BLOCKED_MESSAGE),
        (answered(302, location="https://www.google.com/sorry/index"), State.PROBLEM, "blocking"),
        (answered(text='<div class="g-recaptcha">'), State.PROBLEM, "blocking"),
        (
            answered(
                text='"playabilityStatus":{"status":"LOGIN_REQUIRED","reason":'
                '"Sign in to confirm you\u2019re not a bot"'
            ),
            State.PROBLEM,
            "blocking",
        ),
        (answered(text='"title":"I am not a bot"'), State.OK, "can be reached"),
        (answered(503), State.PROBLEM, "problem of its own"),
        (answered(418), State.PROBLEM, "error 418"),
        (requests.ConnectionError("x"), State.PROBLEM, explain("network")),
        (requests.Timeout("x"), State.PROBLEM, explain("network")),
    ],
)
def test_exactly_one_request(
    tmp_path: Path,
    sent: Callable[..., list[str]],
    answer: requests.Response | Exception,
    state: State,
    text: str,
) -> None:
    addresses = sent(answer)
    check = ask_youtube(YouTubeSession(), tmp_path)
    assert check.state is state
    assert text in check.text
    assert len(addresses) == 1
    # A block counts for a sync and for AI programs too.
    known = Ledger(tmp_path).blocked_until() is not None
    assert known == (text in {BLOCKED_MESSAGE, "blocking"})
    assert re.fullmatch(r"https://www\.youtube\.com/watch\?v=[\w-]{11}", addresses[0])


def test_no_request_next_to_a_running_fetch(tmp_path: Path, sent: Callable[..., list[str]]) -> None:
    addresses = sent(answered())
    with fetch_lock(tmp_path):
        check = ask_youtube(YouTubeSession(), tmp_path)
    assert check.state is State.NOTE
    assert addresses == []
