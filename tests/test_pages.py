"""Tests for cutting transcripts into pages."""

import pytest

from tubetext.core.models import Chapter, Paragraph, Section
from tubetext.core.pages import page_at, pages
from tubetext.core.reader import SavedText


def saved(*sections: Section, timestamps: bool = True) -> SavedText:
    return SavedText({}, (), sections, timestamps)


def section(title: str | None, start: float, count: int, size: int = 100) -> Section:
    chapter = None if title is None else Chapter(start, title)
    words = ("word " * (size // 5)).strip()
    return Section(
        chapter, tuple(Paragraph(start + n * 60, f"{title}{n} {words}") for n in range(count))
    )


def test_short_text_is_one_page() -> None:
    (page,) = pages(saved(section("Intro", 0, 2), section("End", 120, 1)))
    assert page.start == 0
    assert page.chapters == ((0, "Intro"), (120, "End"))
    assert page.text.startswith("## Intro\n[00:00] Intro0 word")
    assert "\n## End\n[02:00] End0" in page.text


def test_nothing_is_lost_and_no_page_is_too_big() -> None:
    text = saved(*(section(f"C{n}-", n * 1000, 9) for n in range(20)))
    found = pages(text, 700)
    assert all(len(page.text) <= 700 for page in found)
    joined = "\n".join(page.text for page in found)
    for number in range(20):
        for paragraph in range(9):
            assert joined.count(f"C{number}-{paragraph} ") == 1
    assert [title for page in found for _start, title in page.chapters] == [
        f"C{n}-" for n in range(20)
    ]


def test_a_chapter_begins_a_page_if_little_room_is_wasted() -> None:
    text = saved(section("A", 0, 5), section("B", 300, 5))  # about 540 characters each
    assert [page.chapters for page in pages(text, 800)] == [((0, "A"),), ((300, "B"),)]


def test_a_paragraph_without_end() -> None:
    long = Section(None, (Paragraph(5, "x" * 2500), Paragraph(9, "y " * 1000)))
    found = pages(saved(long), 1000)
    assert all(len(page.text) <= 1000 for page in found)
    joined = "".join(page.text for page in found)
    assert joined.count("x") == 2500
    assert joined.count("y") == 1000


def test_long_videos_show_hours() -> None:
    (page,) = pages(saved(section(None, 3600, 1)))
    assert "[1:00:00]" in page.text


def test_find_a_moment() -> None:
    found = pages(saved(section(None, 10, 30)), 700)
    assert len(found) > 3
    assert page_at(found, 0) == 1
    assert page_at(found, 10**9) == len(found)
    for number, page in enumerate(found, 1):
        assert page.start is not None
        assert page_at(found, page.start) == number
        assert page_at(found, page.start + 1) == number


@pytest.mark.parametrize("sections", [(), (section(None, 0, 2),)])
def test_without_times(sections: tuple[Section, ...]) -> None:
    found = pages(saved(*sections, timestamps=False))
    assert page_at(found, 5) is None
    assert all(page.start is None and "[00" not in page.text for page in found)


def test_find_a_moment_in_a_paragraph_that_is_longer_than_a_page() -> None:
    long = Paragraph(100.0, "word " * 900)
    texts = (Paragraph(0.0, "The start."), long, Paragraph(700.0, "The end."))
    found = pages(SavedText({}, (), (Section(None, texts),), timestamps=True), 1000)
    assert len(found) > 4
    first = next(n for n, page in enumerate(found, 1) if "[01:40]" in page.text)
    assert [page_at(found, seconds) for seconds in (0, 100, 650)] == [1, first, first]
    assert "The end." in found[(page_at(found, 700) or 0) - 1].text
