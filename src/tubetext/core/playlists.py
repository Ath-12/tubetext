"""Turn a playlist into videos to save.

A playlist is saved into a folder with its name. Every run takes the videos that
are not saved yet, so a long playlist goes on where the last run stopped.
"""

import re
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from tubetext.core.files import FileSafetyError, find_all_saved, sanitize_title
from tubetext.core.formatters import playlist_of, single_line
from tubetext.core.history import History
from tubetext.core.models import ListedVideo, Playlist, PlaylistPlace, VideoJob
from tubetext.core.pipeline import HEADER_CHARACTERS, is_complete

MAX_FOLDER_NAME = 60
_FILES_TO_CHECK = 50
_READABLE = {".md", ".txt"}


@dataclass(frozen=True)
class Plan:
    """What to do for one playlist. ``jobs`` is in the order they should be fetched."""

    playlist: Playlist
    folder: Path
    jobs: tuple[VideoJob, ...]
    complete: frozenset[str]


def plan_playlist(
    playlist: Playlist,
    root: Path,
    extension: str,
    save_english: bool,
    history: History,
    *,
    force: bool = False,
    positions: Callable[[int], bool] = lambda _position: True,
) -> Plan:
    """Choose what to fetch: first what was never tried, then earlier failures, oldest first.

    Failures come last so that videos without captions can't keep a long playlist
    from going on.
    """
    folder = playlist_folder(root, playlist)
    saved = find_all_saved(folder, extension)
    complete = {
        video_id for video_id, files in saved.items() if is_complete(files, save_english)
    } & {video.video_id for video in playlist.videos}
    wanted = [
        video
        for video in playlist.videos
        if video.problem is None
        and positions(video.position)
        and (force or video.video_id not in complete)
    ]

    def order(video: ListedVideo) -> tuple[bool, str, int]:
        failure = history.failure(video.video_id)
        tried = not force and (failure is not None or video.video_id in saved)
        return tried, failure.last if failure and tried else "", video.position

    jobs = tuple(
        VideoJob(
            video.video_id,
            folder,
            PlaylistPlace(playlist.playlist_id, playlist.title, video.position),
        )
        for video in sorted(wanted, key=order)
    )
    return Plan(playlist, folder, jobs, frozenset(complete))


def only(plan: Plan, video_ids: Collection[str]) -> Plan:
    """Return the plan with only the chosen videos."""
    return replace(plan, jobs=tuple(job for job in plan.jobs if job.video_id in video_ids))


def first_jobs(
    video_ids: Iterable[str], plans: Iterable[Plan], limit: int
) -> tuple[tuple[VideoJob, ...], int]:
    """Return the jobs for one run, each video once, and how many are left for later."""
    jobs = {video_id: VideoJob(video_id) for video_id in video_ids}
    for plan in plans:
        for job in plan.jobs:
            jobs.setdefault(job.video_id, job)
    return tuple(jobs.values())[:limit], max(0, len(jobs) - limit)


def playlist_folder(root: Path, playlist: Playlist) -> Path:
    """Return the folder of a playlist inside ``root``.

    The folder is found again after the playlist is renamed on YouTube, because the
    saved files say which playlist they came from. Another playlist with the same
    name gets a numbered folder.
    """
    name = sanitize_title(playlist.title, playlist.playlist_id, MAX_FOLDER_NAME)
    named = root / name
    if _holds(named, playlist.playlist_id):
        return named
    try:
        others = sorted(path for path in root.iterdir() if path.is_dir())
    except OSError:
        others = []
    for folder in others:
        if _holds(folder, playlist.playlist_id):
            return folder
    for number in range(1, 100):
        folder = named if number == 1 else root / f"{name} ({number})"
        if not folder.is_file() and _holds(folder, playlist.playlist_id) is None:
            return folder
    raise FileSafetyError("There are too many folders with the name of this playlist already.")


def _holds(folder: Path, playlist_id: str) -> bool | None:
    """Say whether a folder has files of this playlist; None if it has none of any playlist."""
    others = False
    try:
        paths = sorted(path for path in folder.iterdir() if path.suffix in _READABLE)
    except OSError:
        return None
    for path in paths[:_FILES_TO_CHECK]:
        try:
            with path.open(encoding="utf-8-sig") as stream:
                found = playlist_of(stream.read(HEADER_CHARACTERS))
        except (OSError, UnicodeError):
            continue
        if found == playlist_id:
            return True
        others = others or found is not None
    return False if others else None


def parse_positions(text: str) -> Callable[[int], bool]:
    """Read a choice such as ``1-20,25,40-`` and return a test for one position."""
    ranges: list[tuple[int, float]] = []
    for part in text.replace(" ", "").split(","):
        match = re.fullmatch(r"([0-9]{1,6})?(-)?([0-9]{1,6})?", part)
        if match is None or not (match[1] or match[3]):
            raise ValueError(f"Can't read this choice of videos: {single_line(text)[:50]}")
        first = int(match[1] or 1)
        last: float = int(match[3]) if match[3] else (float("inf") if match[2] else first)
        if not 1 <= first <= last:
            raise ValueError(f"Can't read this choice of videos: {single_line(text)[:50]}")
        ranges.append((first, last))
    return lambda position: any(first <= position <= last for first, last in ranges)
