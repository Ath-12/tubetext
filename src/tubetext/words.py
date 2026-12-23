"""Short pieces of text that the window and the command line share."""


def videos(count: int) -> str:
    """Return ``1 video`` or ``3 videos``."""
    return f"{count} video" if count == 1 else f"{count} videos"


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
