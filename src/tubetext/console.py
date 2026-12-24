"""What the commands print, and their exit codes."""

import io
import sys
from pathlib import Path

from tubetext.core.models import BatchResult, BatchStopped, Event, Status, VideoFinished

EXIT_OK = 0
EXIT_SOME_FAILED = 1
EXIT_BAD_INPUT = 2

LABELS = {
    Status.SAVED: "SAVED",
    Status.SKIPPED: "ALREADY SAVED",
    Status.PARTIAL: "WARNING",
    Status.FAILED: "FAILED",
}


def print_event(event: Event) -> None:
    """Print a line for a finished video, or why the run stopped."""
    if isinstance(event, VideoFinished):
        result = event.result
        names = ", ".join(path.name for path in result.files)
        details = " - ".join(part for part in (names or result.video_id, result.message) if part)
        print(f"[{event.index}/{event.total}] {LABELS[result.status]}: {details}")
    elif isinstance(event, BatchStopped):
        print(event.message)


def print_summary(batch: BatchResult, bad_links: int, root: Path) -> None:
    """Print the last lines: how many videos of each outcome, and where the files are."""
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


def complain(message: str) -> None:
    """Print to the error output."""
    print(message, file=sys.stderr)


def allow_any_character() -> None:
    """Keep Hindi or emoji from crashing an old Windows console."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")
