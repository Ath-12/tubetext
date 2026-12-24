"""Look at what can go wrong on this computer, and say in plain words what to do.

Nothing is sent over the network, except one single request if the user asks for it.
"""

import contextlib
import importlib.metadata
import logging
import platform
import re
import secrets
import shutil
import sys
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import Enum
from pathlib import Path

import requests

from tubetext import __version__
from tubetext.core.config import patiently
from tubetext.core.errors import BLOCKED_MESSAGE, ErrorKind, FetchError, classify_text, explain
from tubetext.core.history import Failure, History
from tubetext.core.ledger import Ledger
from tubetext.core.library import LibraryError, check_index
from tubetext.core.locks import file_lock
from tubetext.core.runner import LOCK_NAME, BusyError, fetch_lock
from tubetext.core.urls import canonical_url

_log = logging.getLogger("tubetext.doctor")
LIBRARIES = ("yt-dlp", "youtube-transcript-api")
OLD_AFTER = timedelta(days=60)
ENOUGH_SPACE = 100_000_000  # bytes
RECENT = timedelta(days=7)
# "Me at the zoo", the first video on YouTube. Only its page is asked for.
TEST_VIDEO = "jNQXAC9IVRw"
_OTHER_KINDS = {
    ErrorKind.OUTDATED.value: "TubeText's libraries didn't understand YouTube's answer.",
    "no-english": "The original was saved, but there was no English version.",
    "not-saved": "The file could not be saved.",
}
# What YouTube's page says about whether the video can be played.
_PLAYABLE = re.compile(r'"playabilityStatus":\{.{0,500}')
MCP_PART = "MCP server for AI programs"
SPEECH_PART = "Transcribing recordings"
OPTIONAL = {
    MCP_PART: "mcp",
    SPEECH_PART: "faster-whisper",
}  # a part of TubeText and the package it needs
_LOG_LINE = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d):\d\d,\d+ (?:ERROR|CRITICAL) .*")


class State(Enum):
    """How a check ended."""

    OK = "ok"
    NOTE = "note"  # worth knowing, nothing is broken
    PROBLEM = "problem"


@dataclass(frozen=True)
class Check:
    """One thing that was looked at. ``advice`` says what to do next."""

    name: str
    state: State
    text: str
    advice: str = ""


@dataclass(frozen=True)
class Place:
    """Where this TubeText keeps its things. ``settings_problem`` is empty if they are fine.

    ``chosen`` is another folder that is chosen in the window just now.
    """

    folder: Path
    state: Path
    log: Path
    settings_problem: str = ""
    chosen: Path | None = None


def examine(place: Place, now: datetime | None = None) -> Iterator[Check]:
    """Do all checks that need no network, one after the other."""
    now = now or datetime.now(UTC)
    chosen = place.chosen
    checks: tuple[tuple[str, Callable[[], Check]], ...] = (
        ("Versions", lambda: _versions(now.date())),
        ("Optional parts", _optional_parts),
        ("Settings", lambda: _settings(place)),
        ("Your folder", lambda: _folder("Your folder", place.folder)),
        *(
            [("Folder on the Save page", lambda: _folder("Folder on the Save page", chosen))]
            if chosen is not None and chosen != place.folder
            else []
        ),
        ("TubeText's own folder", lambda: _own_folder(place.state)),
        ("Search index", lambda: _index(place)),
        ("Fetching", lambda: _fetching(place.state)),
        ("Last failures", lambda: _failures(place.state, now)),
        ("Log file", lambda: _crashes(place.log, now)),
    )
    for name, check in checks:
        try:
            yield check()
        except Exception:  # a check must never be the problem
            _log.exception("a check failed")
            yield Check(name, State.PROBLEM, "This could not be checked.", _see(place.log))


_SIGNS = {State.OK: "ok", State.NOTE: "note", State.PROBLEM: "PROBLEM"}


def report(checks: Iterable[Check]) -> str:
    """Return the result as text, for the console or to send to somebody."""
    lines = []
    for check in checks:
        first, *more = check.text.split("\n")
        lines.append(f"{_SIGNS[check.state]:<8} {check.name}: {first}")
        lines += [f"{'':<8} {line}" for line in more]
        if check.advice:
            lines.append(f"{'':<8} -> {check.advice}")
    return "\n".join(lines)


def ask_youtube(session: requests.Session, state: Path) -> Check:
    """Send one single request to YouTube and say what came back."""
    name = "YouTube"
    try:
        with fetch_lock(state):  # never next to a running download
            answer = session.get(canonical_url(TEST_VIDEO), allow_redirects=False)
    except BusyError:
        text = "Not asked, because transcripts are being fetched right now."
        return Check(name, State.NOTE, text, "Try again when that is done.")
    except (FetchError, requests.RequestException) as error:
        _log.warning("YouTube can't be reached", exc_info=True)
        kind = error.kind if isinstance(error, FetchError) else ErrorKind.NETWORK
        return Check(name, State.PROBLEM, explain(kind.value))
    blocked = (
        answer.status_code == 429
        or "/sorry" in answer.headers.get("Location", "")
        or 'class="g-recaptcha"' in answer.text
        or any(classify_text(part) is ErrorKind.BLOCKED for part in _PLAYABLE.findall(answer.text))
    )
    if blocked:
        with contextlib.suppress(BusyError), fetch_lock(state):
            Ledger(state).add_block()  # a sync and AI programs then wait
        return Check(name, State.PROBLEM, BLOCKED_MESSAGE)
    if answer.status_code >= 400:
        _log.warning("YouTube answered with HTTP %d", answer.status_code)
        kind = classify_text(f"HTTP Error {answer.status_code}")
        return Check(name, State.PROBLEM, f"{explain(kind.value)} (error {answer.status_code})")
    return Check(
        name,
        State.OK,
        "YouTube can be reached and answers. Captions can still be refused: only fetching a "
        "video shows that.",
    )


# ---- the checks


def _versions(today: date) -> Check:
    found = {name: _version(name) for name in LIBRARIES}
    text = ", ".join(
        [
            f"TubeText {__version__}",
            f"Python {platform.python_version()}",
            *(f"{name} {version or 'missing'}" for name, version in found.items()),
        ]
    )
    if None in found.values():
        return Check("Versions", State.PROBLEM, text, how_to_update())
    age = _age(found["yt-dlp"] or "", today)
    if age is not None and age > OLD_AFTER:
        text += f". yt-dlp is {age.days} days old, and YouTube changes often"
        return Check("Versions", State.NOTE, text, how_to_update())
    return Check("Versions", State.OK, text)


def _optional_parts() -> Check:
    name = "Optional parts"
    there = {part: _version(package) for part, package in OPTIONAL.items()}
    text = ", ".join(f"{part}: {version or 'not installed'}" for part, version in there.items())
    if version := there[MCP_PART]:
        major = version.split(".")[0]
        if major != "2":
            return Check(
                name,
                State.PROBLEM,
                f"{text}. TubeText needs version 2 of the mcp library.",
                'Install it again: pipx install --force "tubetext[mcp]"',
            )
    return Check(name, State.OK, text)


def _version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _age(version: str, today: date) -> timedelta | None:
    """Return the age of a version that is a date, such as 2026.11.23."""
    match = re.match(r"(\d{4})\.(\d{1,2})\.(\d{1,2})", version)
    try:
        return today - date(*map(int, match.groups())) if match else None
    except ValueError:
        return None


def how_to_update() -> str:
    """Return the command that updates the libraries, for the way TubeText was installed."""
    if "pipx" in Path(sys.prefix).parts:
        return f"Update: pipx runpip tubetext install -U {' '.join(LIBRARIES)}"
    return (
        "Update, in the Python environment that TubeText is installed in: "
        f"python -m pip install -U {' '.join(LIBRARIES)}"
    )


def _settings(place: Place) -> Check:
    if place.settings_problem:
        return Check(
            "Settings",
            State.PROBLEM,
            place.settings_problem,
            "Until this is solved, TubeText uses its usual settings.",
        )
    return Check("Settings", State.OK, "Can be read.")


def _folder(name: str, folder: Path) -> Check:
    place = next((path for path in (folder, *folder.parents) if path.exists()), None)
    if place is None:
        return Check(
            name,
            State.PROBLEM,
            f"{plain(folder)} is on a drive that isn't there.",
            "Connect the drive, or choose another folder.",
        )
    if not place.is_dir():
        return Check(
            name, State.PROBLEM, f"{plain(place)} is not a folder.", "Choose another folder."
        )
    if problem := _cannot_write(place, in_new_folder=place != folder):
        return Check(
            name,
            State.PROBLEM,
            problem,
            "Choose another folder. Windows' ransomware protection can also be the reason: it has "
            "a list of apps that may change protected folders.",
        )
    free = shutil.disk_usage(place).free
    if free < ENOUGH_SPACE:
        text = f"{plain(folder)}: only {free // 1_000_000} MB are free on this drive."
        return Check(name, State.PROBLEM, text, "Make some room or choose another drive.")
    if place != folder:
        return Check(name, State.OK, f"{plain(folder)} doesn't exist yet. It is made when needed.")
    return Check(name, State.OK, f"Files can be saved in {plain(folder)}")


def _own_folder(state: Path) -> Check:
    name = "TubeText's own folder"
    if state.is_dir() and (problem := _cannot_write(state)):
        return Check(
            name,
            State.PROBLEM,
            f"{problem.rstrip('.')}. So settings and the inbox are lost.",
            "Check the permissions of this folder.",
        )
    return Check(name, State.OK, f"Settings, inbox and search index are in {plain(state)}")


def _cannot_write(folder: Path, *, in_new_folder: bool = False) -> str:
    """Make an empty file with a name of its own, and remove it. Returns what went wrong.

    ``in_new_folder`` first makes a folder for it: on C:, Windows allows folders but no files.
    Python's ``tempfile`` tries again nearly forever if Windows denies access to a folder.
    """
    own = folder / f".tubetext-{secrets.token_hex(8)}.tmp"
    file = own / "empty.tmp" if in_new_folder else own
    try:
        if in_new_folder:
            own.mkdir()
        file.open("xb").close()
    except OSError:
        _log.warning("no file can be made", exc_info=True)
        if in_new_folder and own.is_dir():
            with contextlib.suppress(OSError):
                own.rmdir()
        return f"No files can be saved in {plain(folder)}."
    try:
        patiently(file.unlink)  # a virus scanner may look at it for a moment
        if in_new_folder:
            patiently(own.rmdir)
    except OSError:
        _log.warning("what was made for the test can't be removed", exc_info=True)
        return (
            f"Files can be made in {plain(folder)}, but not renamed or deleted, and saving needs "
            f"that. This was left there: {own.name}"
        )
    return ""


def _index(place: Place) -> Check:
    name = "Search index"
    try:
        count = check_index(place.state, place.folder)
    except LibraryError as error:
        return Check(name, State.PROBLEM, str(error), "Make a new one: tubetext search --rebuild")
    if count is None:
        return Check(name, State.OK, "Not there yet. The first search makes it.")
    return Check(name, State.OK, f"Fine. Videos in it at the last search: {count}")


def _fetching(state: Path) -> Check:
    if not (state / LOCK_NAME).exists():
        return Check("Fetching", State.OK, "Nothing is being fetched.")
    with file_lock(state / LOCK_NAME) as free:
        if free:
            return Check("Fetching", State.OK, "Nothing is being fetched.")
    return Check(
        "Fetching",
        State.NOTE,
        "Transcripts are being fetched right now, here or in another TubeText. Only one can do "
        "that at a time.",
    )


def _failures(state: Path, now: datetime) -> Check:
    name = "Last failures"
    kinds: dict[str, list[Failure]] = {}
    for failure in History(state).failures:
        if now - _time(failure.last) <= RECENT:
            kinds.setdefault(failure.kind, []).append(failure)
    if not kinds:
        return Check(name, State.OK, "Nothing failed in the last 7 days.")
    lines = []
    for kind, failures in kinds.items():
        latest = f"{_time(failures[0].last).astimezone():%d %b, %H:%M}"
        lines.append(f"{len(failures)} \u00d7 {_OTHER_KINDS.get(kind) or explain(kind)} ({latest})")
    outdated = ErrorKind.OUTDATED.value in kinds
    return Check(name, State.NOTE, "\n".join(lines), how_to_update() if outdated else "")


def _time(text: str) -> datetime:
    try:
        found = datetime.fromisoformat(text)
        return found if found.tzinfo else found.replace(tzinfo=UTC)
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)


def _crashes(log: Path, now: datetime) -> Check:
    name = "Log file"
    if not log.is_file():
        return Check(name, State.OK, "There is none yet.")
    lines: list[str] = []
    for path in (log.with_name(f"{log.name}.2"), log.with_name(f"{log.name}.1"), log):
        if path.is_file():
            lines += path.read_text("utf-8", "replace").splitlines()
    since = f"{(now - RECENT).astimezone():%Y-%m-%d %H:%M}"
    errors = [match for line in lines if (match := _LOG_LINE.fullmatch(line)) and match[1] >= since]
    if not errors:
        return Check(name, State.OK, f"No unexpected errors in the last 7 days. {plain(log)}")
    text = f"Unexpected errors in the last 7 days: {len(errors)}, the latest on {errors[-1][1]}."
    return Check(name, State.NOTE, text, _see(log))


def _see(log: Path) -> str:
    return f"The details are in {plain(log)}"


def plain(path: Path) -> str:
    """Return a path without the user's name in it, so that the report can be shared."""
    try:
        return str(Path("~") / path.relative_to(Path.home()))
    except (ValueError, RuntimeError):
        return str(path)
