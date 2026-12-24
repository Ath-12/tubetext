"""Turn a playlist into videos to save.

A playlist is saved into a folder with its name. Every run takes the videos that
are not saved yet, so a long playlist goes on where the last run stopped.
"""

import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from tubetext.core.files import (
    FileSafetyError,
    find_all_saved,
    parse_name,
    read_edge,
    sanitize_title,
)
from tubetext.core.formatters import playlist_of
from tubetext.core.history import History
from tubetext.core.models import ListedVideo, Playlist, PlaylistPlace, VideoJob
from tubetext.core.pipeline import BatchOptions, is_complete
from tubetext.core.reader import folders_in
from tubetext.core.text import single_line

MAX_FOLDER_NAME = 60
_READABLE = {".md", ".txt", ".srt", ".vtt", ".json"}


@dataclass(frozen=True)
class Plan:
    """What to do for one playlist. ``tried`` has the last attempt of videos tried before."""

    playlist: Playlist
    folder: Path
    jobs: tuple[VideoJob, ...]
    complete: frozenset[str]
    tried: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Links:
    """The single videos the user pasted: those to fetch, and how many are saved already."""

    jobs: tuple[VideoJob, ...] = ()
    saved: int = 0
    tried: Mapping[str, str] = field(default_factory=dict)


def _any_position(_position: int) -> bool:
    return True


def plan_run(
    playlists: Iterable[Playlist],
    video_ids: Sequence[str],
    options: BatchOptions,
    history: History,
    positions: Callable[[int], bool] = _any_position,
) -> tuple[Links, tuple[Plan, ...]]:
    """Plan the playlists and the single videos of one run together."""
    folders = PlaylistFolders(options.folder)
    plans = [
        plan_playlist(playlist, folders.folder(playlist), options, history, positions)
        for playlist in playlists
    ]
    if options.force:
        return Links(tuple(map(VideoJob, video_ids))), tuple(plans)
    saved = find_all_saved(options.folder, options.file_format)
    done = _complete(saved, options).union(*(plan.complete for plan in plans))
    jobs = tuple(VideoJob(video_id) for video_id in video_ids if video_id not in done)
    tried = _tried([job.video_id for job in jobs], saved, history)
    return Links(jobs, len(video_ids) - len(jobs), tried), tuple(plans)


def _complete(saved: Mapping[str, Mapping[str, Path]], options: BatchOptions) -> set[str]:
    return {
        video_id for video_id, files in saved.items() if is_complete(files, options.save_english)
    }


def _tried(video_ids: Iterable[str], saved: Collection[str], history: History) -> dict[str, str]:
    """Return the time of the last attempt of every video that was tried but isn't complete."""
    tried = {}
    for video_id in video_ids:
        failure = history.failure(video_id)
        if failure is not None or video_id in saved:
            tried[video_id] = failure.last if failure else ""
    return tried


def plan_playlist(
    playlist: Playlist,
    folder: Path,
    options: BatchOptions,
    history: History,
    positions: Callable[[int], bool] = _any_position,
) -> Plan:
    """Choose what to fetch: first what was never tried, then earlier failures, oldest first.

    Failures come last so that videos without captions can't keep a long playlist
    from going on.
    """
    force = options.force
    saved = find_all_saved(folder, options.file_format)
    complete = _complete(saved, options) & {video.video_id for video in playlist.videos}
    wanted = [
        video
        for video in playlist.videos
        if video.problem is None
        and positions(video.position)
        and (force or video.video_id not in complete)
    ]
    tried = {} if force else _tried([video.video_id for video in wanted], saved, history)

    def order(video: ListedVideo) -> tuple[bool, str, int]:
        return video.video_id in tried, tried.get(video.video_id, ""), video.position

    jobs = tuple(
        VideoJob(
            video.video_id,
            folder,
            PlaylistPlace(playlist.playlist_id, playlist.title, video.position),
        )
        for video in sorted(wanted, key=order)
    )
    return Plan(playlist, folder, jobs, frozenset(complete), tried)


def only(plan: Plan, video_ids: Collection[str]) -> Plan:
    """Return the plan with only the chosen videos."""
    return replace(plan, jobs=tuple(job for job in plan.jobs if job.video_id in video_ids))


def first_jobs(links: Links, plans: Iterable[Plan], limit: int) -> tuple[tuple[VideoJob, ...], int]:
    """Return the jobs for one run, each video once, and how many are left for later.

    A pasted video that is also in a playlist goes into the folder of the playlist.
    """
    tried = dict(links.tried)
    listed: dict[str, VideoJob] = {}
    for plan in plans:
        tried.update(plan.tried)
        for job in plan.jobs:
            listed.setdefault(job.video_id, job)
    pasted = [listed.pop(job.video_id, job) for job in links.jobs]
    jobs = sorted(
        [*pasted, *listed.values()],
        key=lambda job: (job.video_id in tried, tried.get(job.video_id, "")),
    )
    return tuple(jobs[:limit]), max(0, len(jobs) - limit)


class PlaylistFolders:
    """Finds the folder of every playlist inside ``root``. The files are read only once.

    Folders inside these folders count too: an AI program can save a playlist into a course.

    The folder is found again after the playlist is renamed on YouTube, because the
    saved files say which playlist they came from. Another playlist with the same
    name gets a numbered folder.
    """

    def __init__(self, root: Path) -> None:
        """Look at the folders inside ``root``, two levels deep."""
        self._root = root
        self._taken: list[Path] = []
        try:
            folders = sorted(path for path in root.iterdir() if path.is_dir())
        except OSError:
            folders = []
        folders += [inner for folder in folders_in(root) for inner in folders_in(folder)]
        self._found = {folder: _playlists_in(folder) for folder in folders}

    def folder(self, playlist: Playlist) -> Path:
        """Return the folder for a playlist, different for every playlist asked about."""
        folder = self._choose(playlist)
        self._taken.append(folder)
        return folder

    def _choose(self, playlist: Playlist) -> Path:
        name = sanitize_title(playlist.title, playlist.playlist_id, MAX_FOLDER_NAME)
        named = self._root / name
        # Someone may have copied a file to another folder, so take the one with the most.
        counts = {
            folder: (found[playlist.playlist_id], folder == named)
            for folder, found in self._found.items()
            if playlist.playlist_id in found and folder not in self._taken
        }
        # A deeper one, which may be an archive, only counts if there is none directly in here.
        counts = {f: count for f, count in counts.items() if f.parent == self._root} or counts
        if counts:
            return max(counts, key=lambda folder: counts[folder])
        for number in range(1, 100):
            folder = named if number == 1 else self._root / f"{name} ({number})"
            if folder not in self._taken and not folder.is_file() and not self._in_use(folder):
                return folder
        raise FileSafetyError("There are too many folders with the name of this playlist already.")

    def _in_use(self, folder: Path) -> bool:
        """Whether a folder has files of any playlist."""
        return any(found for path, found in self._found.items() if path == folder)


def _playlists_in(folder: Path) -> Counter[str]:
    """Count the files of every playlist in a folder.

    Only files with a name that TubeText gave them are opened, so a big folder of notes
    doesn't take long.
    """
    found: Counter[str] = Counter()
    try:
        paths = [path for path in folder.iterdir() if path.suffix in _READABLE]
    except OSError:
        return found
    for path in paths:
        if parse_name(path.name) is None:
            continue
        try:
            playlist_id = playlist_of(read_edge(path))
        except (OSError, UnicodeError):
            continue
        if playlist_id is not None:
            found[playlist_id] += 1
    return found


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
