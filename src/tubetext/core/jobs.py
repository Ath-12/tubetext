"""Fetching for programs that can't wait: a job runs in a thread and is remembered on disk.

A program that uses TubeText, such as an AI agent, gets the number of a job at once and asks
later how far it is. The limits are here and in the ledger, and nobody who starts a job can
change them. A job that was cut off can go on: what is saved is not fetched again.
"""

import contextlib
import json
import logging
import re
import secrets
import threading
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tubetext.core.config import read_patiently, write_json
from tubetext.core.errors import ENGLISH_REFUSED_MESSAGE, ErrorKind, FetchError, explain
from tubetext.core.files import (
    FileSafetyError,
    check_below,
    check_writable,
    ensure_folder,
    sanitize_title,
)
from tubetext.core.history import History
from tubetext.core.inbox import Inbox, InboxError, plan_text, sync
from tubetext.core.ledger import Ledger
from tubetext.core.locks import file_lock
from tubetext.core.models import (
    BatchResult,
    Event,
    Playlist,
    Result,
    Status,
    VideoFinished,
    VideoJob,
)
from tubetext.core.pipeline import BatchOptions, Services, is_complete
from tubetext.core.playlists import MAX_FOLDER_NAME, first_jobs, plan_run
from tubetext.core.reader import find_videos
from tubetext.core.runner import BusyError, fetch_lock, list_playlists, run_batch
from tubetext.core.urls import parse_links

_log = logging.getLogger("tubetext.jobs")
FOLDER = "jobs"
MOST_KEPT = 50
MOST_LINKS = 50
MOST_PLAYLISTS = 5
LONGEST_REQUEST = 20_000  # characters
SAVE, SYNC = "save", "sync"
RUNNING, DONE, PAUSED, FAILED, INTERRUPTED = "running", "done", "paused", "failed", "interrupted"
CLOSE_SECONDS = 90.0
_JOB_ID = re.compile(r"[0-9a-f]{8}")
# Asking again on the same day would give the same answer.
_NOT_TODAY = {
    ErrorKind.NO_CAPTIONS.value,
    ErrorKind.NO_WORDS.value,
    ErrorKind.PRIVATE.value,
    ErrorKind.UNAVAILABLE.value,
    ErrorKind.AGE_RESTRICTED.value,
    ErrorKind.MEMBERS_ONLY.value,
}
_FINAL = {ErrorKind.NO_PLAYLIST, ErrorKind.EMPTY_PLAYLIST}
_A_DAY = timedelta(hours=20)
_LATER = timedelta(minutes=15)
_MUCH_LATER = timedelta(hours=1)  # YouTube refuses translations for longer
BLOCKED = (
    "YouTube blocked this internet connection. Asking earlier makes the block longer. Switching "
    "the network can help."
)
MAY_PASS = "Something failed for a reason that may pass, so the job can be tried again."  # noqa: S105
CANNOT_SAVE = "A file could not be saved, so nothing more is fetched. Tell the user."
SYNC_LATER = "Playlists and videos that failed are tried again by a later sync."


class JobError(Exception):
    """A job can't be started or found. The message is safe to show, and says what to do."""


@dataclass(frozen=True)
class Outcome:
    """What happened to one video. ``files`` are relative to the library folder."""

    video_id: str
    status: str
    message: str = ""
    files: tuple[str, ...] = ()
    may_pass: bool = False  # it, or its English version, failed for a reason that can be gone


@dataclass(frozen=True)
class Job:
    """One request and how far it is. Times are in UTC, as ISO text."""

    job_id: str
    kind: str
    created: str
    status: str = RUNNING
    video_ids: tuple[str, ...] = ()
    playlist_ids: tuple[str, ...] = ()
    subfolder: str = ""
    total: int = 0
    left: int = 0  # not in ``total``: for a later run
    outcomes: tuple[Outcome, ...] = ()
    messages: tuple[str, ...] = ()
    quoted: tuple[str, ...] = ()  # messages with a title in them: not our own words
    again: str = ""  # when it makes sense to go on
    updated: str = ""


@dataclass(frozen=True)
class Setup:
    """How to fetch: the user's own choices, read again for every job."""

    options: BatchOptions
    make_services: Callable[[], Services]
    limit: int


class Jobs:
    """The jobs of this computer. One can run at a time, here or in any other TubeText."""

    def __init__(self, state: Path, setup: Callable[[], Setup]) -> None:
        """Keep the jobs in ``state``."""
        self._state = state
        self._folder = state / FOLDER
        self._setup = setup
        self._mutex = threading.Lock()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._current: Job | None = None
        self._closing = False
        self._root = Path()  # the library folder of the running job; the setting can change
        self._halt = ""  # why the running job stops by itself

    # ---- starting

    def save(self, links: str, *, whole_playlists: bool = False, subfolder: str = "") -> Job:
        """Start saving videos and playlists."""
        if len(links) > LONGEST_REQUEST:
            raise JobError(f"That is too much at once. Give at most {MOST_LINKS} links.")
        parsed = parse_links(links, whole_playlists)
        if not parsed.video_ids and not parsed.playlist_ids:
            raise JobError(" ".join(parsed.errors[:3]) or "Give at least one YouTube link.")
        if len(parsed.video_ids) > MOST_LINKS or len(parsed.playlist_ids) > MOST_PLAYLISTS:
            raise JobError(
                f"One job takes at most {MOST_LINKS} videos and {MOST_PLAYLISTS} playlists. "
                "Start with a part of them."
            )
        messages = []
        if wrong := len(parsed.errors):
            links_are = "1 link is" if wrong == 1 else f"{wrong} links are"
            messages.append(f"{links_are} no link to a YouTube video or playlist and left out.")
        if parsed.offered:
            messages.append(
                "A link to a video is also part of a playlist. Only the video is saved. For all "
                "of it use whole_playlist."
            )
        job = self._new(SAVE, messages)
        job = replace(
            job,
            video_ids=parsed.video_ids,
            playlist_ids=parsed.playlist_ids,
            subfolder=subfolder.strip(),
        )
        return self._start(job)

    def sync(self) -> Job:
        """Start getting what is new in the user's inbox."""
        return self._start(self._new(SYNC, []))

    def resume(self, job_id: str) -> Job:
        """Go on with a job that is not finished."""
        job = self.get(job_id)
        if job.status == RUNNING:
            raise JobError(f"Job {job_id} is running already.")
        if job.status == DONE:
            raise JobError(f"Job {job_id} is finished. There is nothing left to do.")
        finished = tuple(
            o for o in job.outcomes if o.status != Status.FAILED.value and not o.may_pass
        )
        return self._start(
            replace(
                job, status=RUNNING, outcomes=finished, messages=(), quoted=(), again="", left=0
            )
        )

    def _new(self, kind: str, messages: Iterable[str]) -> Job:
        return Job(secrets.token_hex(4), kind, _now(), messages=tuple(messages))

    def _start(self, job: Job) -> Job:
        with self._mutex:
            if self._closing:
                raise JobError("TubeText is closing.")
            current, worker = self._current, self._worker
            if current is not None and worker is not None and worker.is_alive():
                if current.status != RUNNING:
                    worker.join(CLOSE_SECONDS)  # it is only tidying up
                if worker.is_alive():
                    raise JobError(
                        f"Job {current.job_id} is still running, and only one can run at a time. "
                        "Look at its progress, and start the next one when it is done."
                    )
            setup = self._setup()
            root = setup.options.folder
            if job.kind == SAVE:
                folder = _subfolder(setup.options.folder, job.subfolder)
                setup = replace(setup, options=replace(setup.options, folder=folder))
                job, missing = _without_saved(job, setup.options, root)
                if not missing and not job.playlist_ids:
                    return self._write(replace(job, status=DONE), must=True)
            self._check_limits(job)
            check_writable(root)  # before anything is fetched
            if setup.options.folder.is_file():
                raise FileSafetyError(
                    "There is a file with the name of this subfolder. Choose another."
                )
            job = self._write(job, must=True)
            self._stop.clear()
            self._halt = ""
            self._root = root
            self._current = job
            self._worker = threading.Thread(
                target=self._work, args=(job, setup), name=f"tubetext-job-{job.job_id}", daemon=True
            )
            self._worker.start()
        return job

    def _check_limits(self, job: Job) -> None:
        try:
            with fetch_lock(self._state):
                ledger = self._ledger()
                if not ledger.can_be_kept():
                    raise JobError(
                        "TubeText can't write its own files just now, so it can't count what is "
                        "asked for, and nothing is fetched. The user can run: tubetext doctor"
                    )
        except BusyError as error:
            raise JobError(f"{error} Nothing was started.") from error
        if until := ledger.blocked_until():
            raise JobError(
                "YouTube blocked this internet connection a short while ago. Stop asking, tell "
                f"the user, and try again {when(until)}. Asking earlier makes the block longer."
            )
        lists = len(job.playlist_ids)
        if job.kind == SYNC:
            lists = len(Inbox(self._state).playlists)
            if not lists:
                raise JobError(
                    "The inbox is empty. The user can add playlists in the TubeText window or "
                    "with: tubetext inbox add URL"
                )
        if not ledger.videos_left():
            raise JobError(_limit_reached(ledger.videos_at(10)))
        if lists > ledger.playlists_left():
            raise JobError(_limit_reached(ledger.playlists_at(lists), PLAYLIST_LIMIT))

    def _ledger(self) -> Ledger:
        ledger = Ledger(self._state)
        if not ledger.is_known:
            raise JobError(
                "Another program holds TubeText's own files just now, so nothing is fetched. "
                "Try again in a minute."
            )
        return ledger

    # ---- working, in the thread

    def _work(self, job: Job, setup: Setup) -> None:
        # Another program that asks how the job is takes the lock for a moment.
        with file_lock(self._lock(job.job_id), 2.0) as free:
            if not free:  # another program went on with the same job in this moment
                self._current = None
                return
            try:
                services = setup.make_services()
                try:
                    run = self._run_sync if job.kind == SYNC else self._run_save
                    run(setup, services)
                finally:
                    services.close()
            except (BusyError, FileSafetyError, InboxError, JobError) as error:
                self._end(PAUSED, str(error))
            except Exception:
                _log.exception("a job crashed")
                self._end(FAILED, FetchError(ErrorKind.UNKNOWN).message)

    def _run_save(self, setup: Setup, services: Services) -> None:
        job, options = self._job(), setup.options
        playlists, errors = list_playlists(
            job.playlist_ids, services, options.delay_seconds, self._state, self._stop
        )
        self._update(messages=(*job.messages, *map(str, errors)))
        if self._stop.is_set():
            self._end(PAUSED, *self._why_stopped())
            return
        if self._ledger().blocked_until():
            self._pause_for_limit()
            return
        try_lists_again = any(error.kind not in _FINAL for error in errors)
        finished = {outcome.video_id for outcome in job.outcomes}
        singles = [video_id for video_id in job.video_ids if video_id not in finished]
        history = History(self._state)
        links, plans = plan_run(playlists, singles, options, history)
        everything, _none = first_jobs(links, plans, limit=1_000_000)
        # The files of a video may lie outside the subfolder, but never outside the library.
        root = self._root
        setup = replace(setup, options=replace(options, folder=root))
        files = find_videos(root)
        saved = {
            video_id
            for video_id, languages in files.items()
            if is_complete(languages, options.save_english)
        }
        jobs = [
            _with_folder(one, files.get(one.video_id, {}), options.folder)
            for one in everything
            if one.video_id not in saved | finished
        ]
        self._update(messages=(*self._job().messages, *_not_listed(playlists)))
        if (there := sum(one.video_id in saved for one in everything if one.playlist)) > 0:
            text = f"{there} of the playlist videos are saved already."
            self._update(messages=(*self._job().messages, text))
        known = [
            outcome
            for one in jobs
            if (outcome := _known_failure(one.video_id, history)) is not None
        ]
        skip = {outcome.video_id for outcome in known}
        jobs = [one for one in jobs if one.video_id not in skip]
        self._update(outcomes=(*self._job().outcomes, *known))
        if not jobs:
            failed = bool(errors) and not playlists and not job.outcomes and not known
            if try_lists_again:
                self._pause_to_try_again()
            else:
                self._end(FAILED if failed else DONE)
            return
        ensure_folder(options.folder)  # only now, so that no empty folders are left behind
        batch, left = self._run_jobs(jobs, setup, services, pause_first=bool(job.playlist_ids))
        self._finish(batch, left, try_again=try_lists_again)

    def _run_jobs(
        self, jobs: list[VideoJob], setup: Setup, services: Services, *, pause_first: bool
    ) -> tuple[BatchResult, int]:
        ledger = self._ledger()
        chosen = jobs[: min(setup.limit, ledger.videos_left())]
        left = len(jobs) - len(chosen)
        self._update(total=len(self._job().outcomes) + len(chosen), left=left)
        if not chosen:
            return BatchResult(), left
        batch = run_batch(
            chosen,
            setup.options,
            services,
            self._on_event,
            self._state,
            self._stop,
            pause_first=pause_first,
        )
        return batch, left

    def _run_sync(self, setup: Setup, services: Services) -> None:
        limit = min(setup.limit, self._ledger().videos_left())
        report = sync(
            Inbox(self._state),
            setup.options,
            services,
            self._on_event,
            self._state,
            limit,
            stop=self._stop,
            on_plan=lambda plan: self._update(
                total=len(self._job().outcomes) + len(plan.jobs), left=plan.left
            ),
        )
        self._update(quoted=report.errors)
        failed = any(outcome.may_pass for outcome in self._job().outcomes)
        if report.errors or failed:
            self._update(messages=(*self._job().messages, SYNC_LATER))
        if report.plan is None:
            if self._stop.is_set():
                self._end(PAUSED, *self._why_stopped())
            elif self._ledger().blocked_until():
                self._pause_for_limit()
            else:
                self._end(FAILED)
            return
        if text := plan_text(report.plan):
            self._update(messages=(*self._job().messages, text))
        self._finish(report.batch, report.plan.left)

    def _on_event(self, event: Event) -> None:
        if isinstance(event, VideoFinished):
            outcomes = (*self._job().outcomes, _outcome(event.result, self._root))
            self._update(outcomes=outcomes)
            result = event.result
            if result.blocked:  # a person may try the next video, a program may not
                self._halt = BLOCKED
            elif result.status is Status.FAILED and result.error is None:
                self._halt = CANNOT_SAVE
            if self._halt:
                self._stop.set()

    def _finish(self, batch: BatchResult, left: int, *, try_again: bool = False) -> None:
        job = self._job()
        if self._halt == BLOCKED:
            self._pause_for_limit()
        elif self._stop.is_set() and (batch.not_processed or self._halt):
            self._end(PAUSED, *self._why_stopped())
        elif left or batch.not_processed:
            self._pause_for_limit()
        elif job.kind == SAVE and (try_again or any(one.may_pass for one in job.outcomes)):
            self._pause_to_try_again()
        else:
            self._end(DONE)

    def _pause_for_limit(self) -> None:
        """Say when the rest may be fetched."""
        ledger, job = self._ledger(), self._job()
        rest = job.left + job.total - len(job.outcomes)
        blocked = ledger.blocked_until()
        if not blocked and ledger.videos_left():
            self._end(PAUSED, JOB_LIMIT)
            return
        until = blocked or ledger.videos_at(min(rest, 50))
        self._update(again=until.isoformat(timespec="seconds"))
        self._end(PAUSED, BLOCKED if blocked else VIDEO_LIMIT)

    def _pause_to_try_again(self) -> None:
        refused = any(
            one.may_pass and ENGLISH_REFUSED_MESSAGE in one.message for one in self._job().outcomes
        )
        later = datetime.now(UTC) + (_MUCH_LATER if refused else _LATER)
        self._update(again=later.isoformat(timespec="seconds"))
        self._end(PAUSED, MAY_PASS)

    def _why_stopped(self) -> tuple[str, ...]:
        if self._halt:
            return (self._halt,)
        if not self._stop.is_set():
            return ()
        return ("TubeText was closed." if self._closing else "It was stopped.",)

    def _job(self) -> Job:
        if self._current is None:
            raise RuntimeError("no job is running")
        return self._current

    def _update(self, **changes: object) -> None:
        # First the one in the memory: it is right even if the file can't be written.
        self._current = replace(self._job(), **changes, updated=_now())  # type: ignore[arg-type]
        self._write(self._current)

    def _end(self, status: str, *messages: str) -> None:
        self._update(status=status, messages=(*self._job().messages, *messages))
        _log.info("job %s: %s", self._job().job_id, status)

    # ---- asking and stopping

    def get(self, job_id: str) -> Job:
        """Return a job. One that says it runs, but doesn't, was interrupted."""
        if not _JOB_ID.fullmatch(job_id):
            raise JobError("A job number has 8 signs, for example 1a2b3c4d.")
        current, worker = self._current, self._worker
        is_mine = current is not None and current.job_id == job_id
        if is_mine and worker is not None and worker.is_alive():
            return current  # type: ignore[return-value]  # the file can be a little older
        # Another program may have gone on with it since then.
        job = _read(self._folder / f"{job_id}.json") or (current if is_mine else None)
        if job is None or job.job_id != job_id:
            raise JobError(f"There is no job {job_id}.")
        if job.status == RUNNING and not self._runs(job_id):
            again = _read(self._folder / f"{job_id}.json")  # it may have ended just now
            job = again or job
            if job.status == RUNNING:
                return replace(job, status=INTERRUPTED)
        return job

    def recent(self, count: int = 5) -> list[Job]:
        """Return the newest jobs, the latest first."""
        found = []
        for path in self._files()[:count]:
            with contextlib.suppress(JobError):
                found.append(self.get(path.stem))
        return found

    def stop(self, job_id: str) -> Job:
        """Stop a job of this program after the video it is working on."""
        job = self.get(job_id)
        with self._mutex:
            is_mine = self._current is not None and self._current.job_id == job_id
            if job.status != RUNNING:
                raise JobError(f"Job {job_id} is not running.")
            if not is_mine:
                raise JobError(f"Job {job_id} runs in another program and can't be stopped here.")
            self._stop.set()
        return job

    def close(self, seconds: float = CLOSE_SECONDS) -> None:
        """Stop the running job and wait until the current video is finished."""
        with self._mutex:
            self._closing = True
            self._stop.set()
            worker = self._worker
        if worker is not None:
            worker.join(seconds)

    def _runs(self, job_id: str) -> bool:
        lock = self._lock(job_id)
        if not lock.exists():
            return False
        with file_lock(lock) as free:
            return not free

    # ---- the files

    def _lock(self, job_id: str) -> Path:
        return self._folder / f"{job_id}.lock"

    def _files(self) -> list[Path]:
        try:
            paths = [p for p in self._folder.glob("*.json") if _JOB_ID.fullmatch(p.stem)]
            return sorted(paths, key=lambda path: path.stat().st_mtime, reverse=True)
        except OSError:
            return []

    def _write(self, job: Job, *, must: bool = False) -> Job:
        """Store a job, and return it with the time at which it was stored."""
        is_new = must and not (self._folder / f"{job.job_id}.json").exists()
        if must:
            job = replace(job, updated=_now())
        saved = write_json(self._folder / f"{job.job_id}.json", {"version": 1, **asdict(job)})
        if must and not saved:
            raise JobError(f"TubeText can't save anything in its own folder: {self._folder}")
        if is_new:
            for old in self._files()[MOST_KEPT:]:
                with contextlib.suppress(OSError):
                    old.with_suffix(".lock").unlink(missing_ok=True)  # refused while it runs
                    old.unlink()
        return job


def when(time: datetime) -> str:
    """Say when, for a person and for a program that has no clock."""
    minutes = max(1, round((time - datetime.now(UTC)).total_seconds() / 60))
    much = f"{minutes} minutes" if minutes < 100 else f"{round(minutes / 60)} hours"
    return f"in about {'1 minute' if minutes == 1 else much} (at {time.astimezone():%H:%M})"


VIDEO_LIMIT = (
    "The limit for programs is reached: at most 50 videos an hour and 150 a day, so that YouTube "
    "doesn't block the user. It can't be changed."
)
JOB_LIMIT = "One job takes only so many videos. The rest can follow now."
PLAYLIST_LIMIT = (
    "The limit for programs is reached: at most 40 playlists an hour, so that YouTube doesn't "
    "block the user. It can't be changed."
)


def _limit_reached(until: datetime, limit: str = VIDEO_LIMIT) -> str:
    return f"{limit} Stop asking, tell the user, and try again {when(until)}."


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _subfolder(root: Path, name: str) -> Path:
    """Return a folder directly inside the library. Anything but a plain name is refused."""
    if not name:
        return ensure_folder(root)
    plain = sanitize_title(name, "x", MAX_FOLDER_NAME)
    if plain != name or name.startswith((".", "_")):
        raise JobError(
            "The subfolder must be one plain folder name of at most "
            f'{MAX_FOLDER_NAME} letters, without \\ / : * ? " < > | and not beginning with . or _'
        )
    folder = root / name
    check_below(folder, root)
    return folder


def _with_folder(job: VideoJob, files: Mapping[str, Path], folder: Path) -> VideoJob:
    """Say where a video goes: what is missing goes next to the files that are saved already."""
    if not files or job.saved:
        return replace(job, folder=job.folder or folder)
    return replace(job, folder=next(iter(files.values())).parent, saved=tuple(files.items()))


def _not_listed(playlists: Iterable[Playlist]) -> list[str]:
    """Say what of the playlists can't be saved, without their titles."""
    messages = []
    if bad := sum(video.problem is not None for one in playlists for video in one.videos):
        messages.append(
            f"{bad} of the playlist videos can't be saved: private, deleted, live or restricted."
        )
    if missing := sum(playlist.missing for playlist in playlists):
        messages.append(f"YouTube counts {missing} more playlist videos that it doesn't show.")
    if any(playlist.cut_short for playlist in playlists):
        messages.append("YouTube may not have shown a whole playlist. Try again another day.")
    return messages


def _without_saved(job: Job, options: BatchOptions, root: Path) -> tuple[Job, Collection[str]]:
    """Note the single videos that are saved already. Returns the job and the missing ones."""
    files = find_videos(root)
    noted = {outcome.video_id for outcome in job.outcomes}
    saved = [
        Outcome(video_id, Status.SKIPPED.value, "", _relative(files[video_id].values(), root))
        for video_id in job.video_ids
        if video_id not in noted
        and video_id in files
        and is_complete(files[video_id], options.save_english)
    ]
    outcomes = (*job.outcomes, *saved)
    known = {outcome.video_id for outcome in outcomes}
    missing = [video_id for video_id in job.video_ids if video_id not in known]
    return replace(job, outcomes=outcomes, total=len(outcomes) + len(missing)), missing


def _known_failure(video_id: str, history: History) -> Outcome | None:
    """Return why it makes no sense to ask for a video again today."""
    failure = history.failure(video_id)
    if failure is None or failure.kind not in _NOT_TODAY:
        return None
    try:
        ago = datetime.now(UTC) - datetime.fromisoformat(failure.last)
    except (ValueError, TypeError):
        return None
    if not timedelta(0) <= ago < _A_DAY:
        return None
    message = f"{explain(failure.kind)} That was the answer today, so it was not asked again."
    return Outcome(video_id, Status.FAILED.value, message)


def _outcome(result: Result, root: Path) -> Outcome:
    files = _relative(result.files, root)
    may_pass = (
        result.status is Status.FAILED
        and (result.error is None or result.error.value not in _NOT_TODAY)
    ) or (
        result.status is Status.PARTIAL
        and (
            result.blocked
            or result.english_refused
            or result.google_refused
            or result.english_postponed
        )
    )
    return Outcome(result.video_id, result.status.value, result.message, files, may_pass)


def _relative(files: Iterable[Path], root: Path) -> tuple[str, ...]:
    root = root.resolve()
    names = []
    for file in files:
        try:
            names.append(file.resolve().relative_to(root).as_posix())
        except (OSError, ValueError):
            names.append(file.name)
    return tuple(names)


def _read(path: Path) -> Job | None:
    try:
        data = json.loads(read_patiently(path))
        known = {key: data[key] for key in Job.__dataclass_fields__ if key in data}
        for key in ("video_ids", "playlist_ids", "messages", "quoted"):
            known[key] = tuple(map(str, known.get(key, ())))
        known["outcomes"] = tuple(
            Outcome(
                str(o["video_id"]),
                str(o["status"]),
                str(o["message"]),
                tuple(map(str, o["files"])),
                o.get("may_pass") is True,
            )
            for o in known.get("outcomes", ())
        )
        return Job(**known)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        _log.warning("a job can't be read", exc_info=True)
        return None
