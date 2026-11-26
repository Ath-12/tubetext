"""Command-line front-end. With no arguments it opens the desktop window."""

import argparse
import io
import sys
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path

from tubetext import __version__, gui, services
from tubetext.core.config import Settings, config_path, load_settings, log_path, start_logging
from tubetext.core.formatters import FORMATS
from tubetext.core.models import BatchResult, BatchStopped, Event, Result, Status, VideoFinished
from tubetext.core.pipeline import BatchOptions, Services, process_batch
from tubetext.core.urls import parse_links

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
    parser.add_argument("links", nargs="*", metavar="URL", help="YouTube video link")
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
    parser.add_argument("--version", action="version", version=__version__)
    return parser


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
        video_ids, errors = _read_links(arguments, settings.max_batch)
    except InputError as error:
        _complain(str(error))
        return EXIT_BAD_INPUT
    for message in errors:
        _complain(message)
    if not video_ids:
        return EXIT_BAD_INPUT
    options = _options(arguments, settings)
    if services.demo_enabled():
        options = replace(options, folder=services.output_folder(options.folder, demo=True))
        _complain(f"DEMO MODE: made-up videos, nothing is downloaded. Files go to {options.folder}")
    batch = _run(video_ids, options, make_services(settings))
    _print_summary(batch, len(errors))
    all_saved = all(result.status is not Status.FAILED for result in batch.results)
    complete = all_saved and not batch.not_processed and not errors
    return EXIT_OK if complete else EXIT_SOME_FAILED


def _read_links(
    arguments: argparse.Namespace, max_batch: int
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return the video IDs and the messages for bad links."""
    text = "\n".join(arguments.links)
    if arguments.file is not None:
        text += "\n" + _read_link_file(arguments.file)
    parsed = parse_links(text)
    if not parsed.video_ids and not parsed.errors:
        raise InputError("No links found.")
    if len(parsed.video_ids) > max_batch:
        raise InputError(
            f"That's {len(parsed.video_ids)} videos. The limit is {max_batch} per run, "
            "so please split them up."
        )
    return parsed.video_ids, parsed.errors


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


def _run(video_ids: Sequence[str], options: BatchOptions, services: Services) -> BatchResult:
    """Process the batch. Ctrl+C ends it with a short message."""
    results: list[Result] = []

    def on_event(event: Event) -> None:
        if isinstance(event, VideoFinished):
            results.append(event.result)
        _print_event(event)

    try:
        return process_batch(video_ids, options, services, on_event)
    except KeyboardInterrupt:
        print("Stopped.")
        return BatchResult(tuple(results), tuple(video_ids[len(results) :]))
    finally:
        services.close()


def _print_event(event: Event) -> None:
    if isinstance(event, VideoFinished):
        result = event.result
        names = ", ".join(path.name for path in result.files)
        details = " - ".join(part for part in (names or result.video_id, result.message) if part)
        print(f"[{event.index}/{event.total}] {_LABELS[result.status]}: {details}")
    elif isinstance(event, BatchStopped):
        print(event.message)


def _print_summary(batch: BatchResult, bad_links: int) -> None:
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
    folder = next((result.files[0].parent for result in batch.results if result.files), None)
    if folder is not None:
        print(f"Folder: {folder}")


def _complain(message: str) -> None:
    print(message, file=sys.stderr)


def _allow_any_character() -> None:
    """Keep Hindi or emoji from crashing an old Windows console."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")
