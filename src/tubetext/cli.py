"""Command-line front-end. With no arguments it opens the desktop window."""

import argparse
from collections.abc import Sequence

from tubetext import __version__, gui


def build_parser() -> argparse.ArgumentParser:
    """Return the command-line argument parser."""
    parser = argparse.ArgumentParser(
        prog="tubetext", description="Save YouTube transcripts as Markdown or text files."
    )
    parser.add_argument("--version", action="version", version=__version__)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and return the exit code."""
    build_parser().parse_args(argv)
    return gui.main()
