"""Command-line front-end. With no arguments it opens the desktop window."""

import argparse
import io
import sys
from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from pathlib import Path

from tubetext import __version__, gui, services
from tubetext.core.config import Settings, config_path, load_settings, log_path, start_logging
from tubetext.core.errors import FetchError
from tubetext.core.files import FileSafetyError
from tubetext.core.formatters import FORMATS, timestamp
from tubetext.core.history import History
from tubetext.core.models import (
    BatchResult,
    BatchStopped,
    Event,
    Result,
    Status,
    VideoFinished,
    VideoJob,
)
from tubetext.core.pipeline import BatchOptions, Services
from tubetext.core.playlists import Links, Plan, first_jobs, parse_positions, plan_run
from tubetext.core.runner import BusyError, list_playlists, run_batch
from tubetext.core.urls import ParsedLinks, parse_links
from tubetext.core.ytdlp import MAX_LISTED
from tubetext.words import left_over, videos

EXIT_OK = 0
EXIT_SOME_FAILED = 1
EXIT_BAD_INPUT = 2

_LABELS = {
    Status.SAVED: "SAVED",
    Status.SKIPPED: "ALREADY SAVED",
    Status.PARTIAL: "WARNING",
    Status.FAILED: "FAILED",
}

ServicesFactory = Callable[[Settings], Services]


class InputError(Exception):
    """The user's input can't be used. The message is shown as is."""


def build_parser() -> argparse.ArgumentParser:
    """Return the command-line argument parser."""
    parser = argparse.ArgumentParser(
        prog="tubetext",
        description="Save YouTube transcripts as Markdown or text files.",
        epilog="Without any arguments, the window opens.",
    )
    parser.add_argument(
        "links", nargs="*", metavar="URL", help="link to a YouTube video or playlist"
    )
    parser.add_argument("--file", type=Path, metavar="FILE", help="text file, one link per line")
    parser.add_argument("-o", "--out", type=Path, metavar="DIR", help="output folder")
    parser.add_argument("-f", "--format", choices=FORMATS, default="md", help="default: md")
    parser.add_argument("--no-timestamps", action="store_true", help="leave out the timestamps")
    parser.add_argument("--no-english", action="store_true", help="don't create an English version")
    parser.add_argument(
        "--no-google",
        action="store_true",
        help="don't send captions to Google Translate when YouTube has no English",
    )
    parser.add_argument(
        "--force", action="store_true", help="save again even if the file already exists"
    )
    group = parser.add_argument_group("playlists")
    group.add_argument(
        "--playlist",
        action="store_true",
        help="when a link names a video and a playlist, save the whole playlist",
    )
    group.add_argument(
        "--preview", action="store_true", help="only show the videos of a playlist, save nothing"
    )
    group.add_argument(
        "--items",
        type=_positions,
        metavar="RANGE",
        help="only these videos of a playlist, e.g. 1-20,25",
    )
    parser.add_argument("--version", action="version", version=__version__)
    return parser


def _positions(text: str) -> Callable[[int], bool]:
    try:
        return parse_positions(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def main(
    argv: Sequence[str] | None = None, make_services: ServicesFactory = services.make_services
) -> int:
    """Run the command line and return the exit code."""
    arguments = build_parser().parse_args(argv)
    if not arguments.links and arguments.file is None:
        return gui.main()
    _allow_any_character()
    start_logging(log_path())
    settings, notice = load_settings(config_path())
    if arguments.no_google:
        settings = replace(settings, use_google_translate=False)
    if notice:
        _complain(notice)
    try:
        parsed = _read_links(arguments, settings.max_batch)
    except InputError as error:
        _complain(str(error))
        return EXIT_BAD_INPUT
    for message in parsed.errors:
        _complain(message)
    if not parsed.video_ids and not parsed.playlist_ids:
        return EXIT_BAD_INPUT
    options = _options(arguments, settings)
    if services.demo_enabled():
        options = replace(options, folder=services.output_folder(options.folder, demo=True))
        _complain(f"DEMO MODE: made-up videos, nothing is downloaded. Files go to {options.folder}")
    batch_services = make_services(settings)
    try:
        return _fetch(parsed, arguments, options, settings.max_batch, batch_services)
    except BusyError as error:
        _complain(str(error))
        return EXIT_SOME_FAILED
    except FileSafetyError as error:
        _complain(str(error))
        return EXIT_BAD_INPUT
    except KeyboardInterrupt:
        print("Stopped.")
        return EXIT_SOME_FAILED
    finally:
        batch_services.close()


def _fetch(
    parsed: ParsedLinks,
    arguments: argparse.Namespace,
    options: BatchOptions,
    max_batch: int,
    batch_services: Services,
) -> int:
    """List the playlists, then save the videos."""
    state = services.state_folder(services.demo_enabled())
    playlists, errors = list_playlists(
        parsed.playlist_ids, batch_services, options.delay_seconds, state
    )
    for message in errors:
        _complain(message)
    history = History(state)
    positions = arguments.items or (lambda _position: True)
    links, plans = plan_run(playlists, parsed.video_ids, options, history, positions)
    if not plans:  # single videos only: in the order they were given, saved ones are named
        links = Links(tuple(map(VideoJob, parsed.video_ids)))
    jobs, left = first_jobs(links, plans, max_batch)
    for plan in plans:
        _print_plan(plan, {job.video_id for job in jobs}, everything=arguments.preview)
    if links.saved:
        print(f"{videos(links.saved)} from single links already saved.")
    if parsed.offered:
        print("A link is also part of a playlist. Add --playlist to save the whole playlist.")
    problems = len(parsed.errors) + len(errors)
    if arguments.preview:
        return EXIT_SOME_FAILED if problems else EXIT_OK
    if plans and not jobs:
        print("Nothing new to save.")
        return EXIT_SOME_FAILED if problems else EXIT_OK
    if not jobs:
        return EXIT_SOME_FAILED
    batch = _run(jobs, options, batch_services, state, pause_first=bool(parsed.playlist_ids))
    _print_summary(batch, problems, options.folder)
    if left:
        left += len(batch.not_processed)
        again = "Run the same command again"
        halted = bool(batch.not_processed)
        print(left_over(left, again, max_batch, halted=halted, force=options.force))
    all_saved = all(result.status is not Status.FAILED for result in batch.results)
    complete = all_saved and not batch.not_processed and not problems
    return EXIT_OK if complete else EXIT_SOME_FAILED


def _print_plan(plan: Plan, chosen: Collection[str], *, everything: bool) -> None:
    """Show a playlist: its name and the videos of this run, or every video."""
    playlist = plan.playlist
    by = f", by {playlist.channel}" if playlist.channel else ""
    print(f"Playlist: {playlist.title} ({videos(len(playlist.videos))}{by})")
    print(f"Folder: {plan.folder}")
    planned = {job.video_id for job in plan.jobs}
    for video in playlist.videos:
        if video.problem is not None:
            state = f"can't be saved: {FetchError(video.problem).message}"
        elif video.video_id in chosen:
            state = "will be saved"
        elif video.video_id in planned:
            state = "left for the next run"
        elif video.video_id in plan.complete:
            state = "already saved"
        else:
            state = "not chosen"
        if everything or video.video_id in chosen or video.problem is not None:
            length = ""
            if video.duration:
                length = f" ({timestamp(video.duration, video.duration >= 3600)})"
            print(f"  {video.position:>4}. {video.title}{length} - {state}")
    notes = []
    if plan.complete:
        notes.append(f"{videos(len(plan.complete))} already saved")
    if playlist.duplicates:
        notes.append(f"{playlist.duplicates} listed twice")
    if len(playlist.videos) + playlist.duplicates >= MAX_LISTED:
        notes.append(f"only the first {MAX_LISTED} videos are looked at")
    elif playlist.cut_short:
        notes.append("YouTube may not have shown all videos, try again later")
    elif playlist.missing:
        notes.append(f"{playlist.missing} not shown by YouTube, probably private or deleted")
    if notes:
        print("  (" + "; ".join(notes) + ")")


def _read_links(arguments: argparse.Namespace, max_batch: int) -> ParsedLinks:
    """Return the videos and playlists, and the messages for bad links."""
    text = "\n".join(arguments.links)
    if arguments.file is not None:
        text += "\n" + _read_link_file(arguments.file)
    parsed = parse_links(text, whole_playlists=arguments.playlist)
    if not parsed.video_ids and not parsed.playlist_ids and not parsed.errors:
        raise InputError("No links found.")
    if (arguments.items or arguments.preview) and not parsed.playlist_ids:
        hint = " Add --playlist for the playlist in the link." if parsed.offered else ""
        raise InputError(f"--items and --preview need a link to a playlist.{hint}")
    if len(parsed.video_ids) > max_batch:
        raise InputError(
            f"That's {len(parsed.video_ids)} videos. The limit is {max_batch} per run, "
            "so please split them up."
        )
    return parsed


def _read_link_file(path: Path) -> str:
    """Return the links in a file. Lines starting with # are ignored."""
    try:
        lines = path.read_text("utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        raise InputError(f"The link file can't be read: {path}") from None
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


def _options(arguments: argparse.Namespace, settings: Settings) -> BatchOptions:
    return BatchOptions(
        folder=arguments.out or Path(settings.default_folder),
        file_format=arguments.format,
        timestamps=not arguments.no_timestamps,
        save_english=not arguments.no_english,
        paragraph_seconds=settings.paragraph_seconds,
        delay_seconds=settings.delay_seconds,
        force=arguments.force,
    )


def _run(
    jobs: Sequence[VideoJob],
    options: BatchOptions,
    batch_services: Services,
    state: Path,
    *,
    pause_first: bool,
) -> BatchResult:
    """Process the batch. Ctrl+C ends it with a short message."""
    results: list[Result] = []

    def on_event(event: Event) -> None:
        if isinstance(event, VideoFinished):
            results.append(event.result)
        _print_event(event)

    try:
        return run_batch(jobs, options, batch_services, on_event, state, pause_first=pause_first)
    except KeyboardInterrupt:
        print("Stopped.")
        left = tuple(job.video_id for job in jobs[len(results) :])
        return BatchResult(tuple(results), left)


def _print_event(event: Event) -> None:
    if isinstance(event, VideoFinished):
        result = event.result
        names = ", ".join(path.name for path in result.files)
        details = " - ".join(part for part in (names or result.video_id, result.message) if part)
        print(f"[{event.index}/{event.total}] {_LABELS[result.status]}: {details}")
    elif isinstance(event, BatchStopped):
        print(event.message)


def _print_summary(batch: BatchResult, bad_links: int, root: Path) -> None:
    statuses = [result.status for result in batch.results]
    parts = [f"{statuses.count(Status.SAVED)} saved"]
    for count, label in (
        (statuses.count(Status.SKIPPED), "already saved"),
        (statuses.count(Status.PARTIAL), "without English"),
        (statuses.count(Status.FAILED), "failed"),
        (len(batch.not_processed), "not processed"),
        (bad_links, "bad links"),
    ):
        if count:
            parts.append(f"{count} {label}")
    print("Done: " + ", ".join(parts) + ".")
    folders = {path.parent for result in batch.results for path in result.files}
    if folders:
        print(f"Folder: {folders.pop() if len(folders) == 1 else root.resolve()}")


def _complain(message: str) -> None:
    print(message, file=sys.stderr)


def _allow_any_character() -> None:
    """Keep Hindi or emoji from crashing an old Windows console."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")
