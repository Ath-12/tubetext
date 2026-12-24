"""Cut a saved transcript into pages, so that nobody gets three hours of text at once."""

from collections.abc import Iterator
from dataclasses import dataclass

from tubetext.core.formatters import timestamp
from tubetext.core.reader import SavedText

PAGE_SIZE = 6_000  # characters
_HOUR = 3600


@dataclass(frozen=True)
class Page:
    """Some lines of a transcript. ``start`` is None if the file has no times."""

    start: float | None
    text: str
    chapters: tuple[tuple[float | None, str], ...]  # the ones that begin here
    times: tuple[float, ...] = ()  # of the paragraphs that begin here


@dataclass(frozen=True)
class _Line:
    start: float
    text: str
    chapter: str | None = None
    goes_on: bool = False


def pages(saved: SavedText, size: int = PAGE_SIZE) -> list[Page]:
    """Return the pages. A new one begins with a chapter where that wastes little room."""
    found: list[Page] = []
    lines: list[_Line] = []
    used = 0

    def close() -> None:
        nonlocal lines, used
        if lines:
            found.append(_page(lines, timed=saved.timestamps))
        lines, used = [], 0

    parts = [list(_lines(saved, number, size)) for number in range(len(saved.sections))]
    for part in parts:
        whole = sum(len(line.text) + 1 for line in part)
        if used > size // 2 and used + whole > size:
            close()
        for line in part:
            if used + len(line.text) + 1 > size:
                close()
            lines.append(line)
            used += len(line.text) + 1
    close()
    return found


def page_at(found: list[Page], seconds: float) -> int | None:
    """Return the number of the page with this moment, from 1, or None without times.

    In a paragraph that is longer than a page, that is the page on which it begins.
    """
    if not found or found[0].start is None:
        return None
    last = max((time for page in found for time in page.times if time <= seconds), default=None)
    return next((n for n, page in enumerate(found, 1) if last in page.times), 1)


def _page(lines: list[_Line], *, timed: bool) -> Page:
    chapters = tuple(
        (line.start if timed else None, line.chapter) for line in lines if line.chapter
    )
    text = "\n".join(line.text for line in lines)
    times = tuple(line.start for line in lines if not line.goes_on and line.chapter is None)
    return Page(lines[0].start if timed else None, text, chapters, times)


def _lines(saved: SavedText, place: int, size: int) -> Iterator[_Line]:
    section = saved.sections[place]
    last = saved.sections[-1].paragraphs
    hours = bool(last) and last[-1].start >= _HOUR
    if section.chapter is not None:
        title = section.chapter.title[: size // 4]
        yield _Line(section.chapter.start, f"## {title}", title)
    for paragraph in section.paragraphs:
        stamp = f"[{timestamp(int(paragraph.start), hours)}] " if saved.timestamps else ""
        for number, piece in enumerate(_cut(paragraph.text, size - len(stamp) - 1)):
            yield _Line(paragraph.start, stamp + piece, goes_on=number > 0)


def _cut(text: str, size: int) -> Iterator[str]:
    """Cut a very long paragraph, between words if there are any."""
    while len(text) > size:
        end = text.rfind(" ", size // 2, size)
        end = size if end < 0 else end
        yield text[:end]
        text = text[end:].lstrip()
    if text:
        yield text
