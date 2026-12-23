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


@dataclass(frozen=True)
class _Line:
    start: float
    text: str
    chapter: str | None = None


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
    """Return the number of the page with this moment, from 1, or None without times."""
    if not found or found[0].start is None:
        return None
    before = [n for n, page in enumerate(found, 1) if page.start is not None]
    return max((n for n in before if (found[n - 1].start or 0) <= seconds), default=1)


def _page(lines: list[_Line], *, timed: bool) -> Page:
    chapters = tuple(
        (line.start if timed else None, line.chapter) for line in lines if line.chapter
    )
    text = "\n".join(line.text for line in lines)
    return Page(lines[0].start if timed else None, text, chapters)


def _lines(saved: SavedText, number: int, size: int) -> Iterator[_Line]:
    section = saved.sections[number]
    last = saved.sections[-1].paragraphs
    hours = bool(last) and last[-1].start >= _HOUR
    if section.chapter is not None:
        title = section.chapter.title[: size // 4]
        yield _Line(section.chapter.start, f"## {title}", title)
    for paragraph in section.paragraphs:
        stamp = f"[{timestamp(int(paragraph.start), hours)}] " if saved.timestamps else ""
        for piece in _cut(paragraph.text, size - len(stamp) - 1):
            yield _Line(paragraph.start, stamp + piece)


def _cut(text: str, size: int) -> Iterator[str]:
    """Cut a very long paragraph, between words if there are any."""
    while len(text) > size:
        end = text.rfind(" ", size // 2, size)
        end = size if end < 0 else end
        yield text[:end]
        text = text[end:].lstrip()
    if text:
        yield text
