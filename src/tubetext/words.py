"""Short pieces of text that the window and the command line share."""

from datetime import datetime

from tubetext.core.library import Found

BEING_UPDATED = "Another TubeText is reading your files now, so something may be missing here."


def videos(count: int) -> str:
    """Return ``1 video`` or ``3 videos``."""
    return f"{count} video" if count == 1 else f"{count} videos"


def files(count: int) -> str:
    """Return ``1 file`` or ``3 files``."""
    return f"{count} file" if count == 1 else f"{count} files"


def answer(found: Found, saved: int) -> str:
    """Say how much a search found. ``saved`` is how many videos were searched."""
    if not found.hits:
        return f"Nothing found in {videos(saved)}."
    places = f"{found.passages} place" if found.passages == 1 else f"{found.passages} places"
    text = f"Found in {places} in {videos(found.videos)}."
    if len(found.hits) < found.passages:
        text = f"The best {len(found.hits)} of {places} in {videos(found.videos)}."
    return text if found.every_word else f"No place has all the words. {text}"


def left_over(
    count: int, again: str, limit: int, *, halted: bool = False, force: bool = False
) -> str:
    """Say what to do about videos that this run did not get to.

    ``again`` tells how to repeat the run. ``halted`` means that the run ended early,
    so the reason was shown already. ``limit`` is how many videos one run saves.
    """
    if force:
        return (
            f"{videos(count)} left. One run saves at most {limit}, and saving again always starts "
            "from the first video, so choose the others yourself next time."
        )
    return f"{videos(count)} left. {again} {'later ' if halted else ''}to go on."


def when(stamp: str | None) -> str:
    """Return a stored UTC time in local time, short."""
    if stamp is None:
        return "Never"
    try:
        return f"{datetime.fromisoformat(stamp).astimezone():%d %b %Y, %H:%M}"
    except (ValueError, OSError, OverflowError):
        return "Unknown"
