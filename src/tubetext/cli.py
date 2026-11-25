"""Command-line front-end. With no arguments it opens the desktop window."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from tubetext import __version__, gui
from tubetext.core.formatters import FORMATS
from tubetext.core.models import Event, Status, VideoFinished
from tubetext.core.pipeline import BatchOptions, default_services, process_batch
from tubetext.core.urls import parse_links


def build_parser() -> argparse.ArgumentParser:
    """Return the command-line argument parser."""
    parser = argparse.ArgumentParser(
        prog="tubetext", description="Save YouTube transcripts as Markdown or text files."
    )
    parser.add_argument("links", nargs="*", metavar="URL", help="YouTube video link")
    parser.add_argument("-o", "--out", type=Path, default=Path(), help="output folder")
    parser.add_argument("-f", "--format", choices=FORMATS, default="md", help="file format")
    parser.add_argument("--version", action="version", version=__version__)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and return the exit code."""
    arguments = build_parser().parse_args(argv)
    if not arguments.links:
        return gui.main()
    parsed = parse_links(" ".join(arguments.links))
    for error in parsed.errors:
        print(error, file=sys.stderr)
    if not parsed.video_ids:
        return 2
    services = default_services()
    try:
        options = BatchOptions(arguments.out, arguments.format)
        batch = process_batch(parsed.video_ids, options, services, _show)
    finally:
        services.close()
    failed = any(result.status is Status.FAILED for result in batch.results)
    return 1 if failed or parsed.errors else 0


def _show(event: Event) -> None:
    if isinstance(event, VideoFinished):
        names = ", ".join(path.name for path in event.result.files)
        print(f"{event.result.status.value}: {names or event.result.message}")
