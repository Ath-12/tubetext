"""Desktop window front-end (tkinter)."""

import sys


def main() -> int:
    """Open the desktop window and return the exit code."""
    if sys.stderr is not None:  # None when started without a console
        sys.stderr.write("The TubeText window is not available yet.\n")
    return 1
