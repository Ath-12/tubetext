"""Tests for side-by-side files: matched by time, and nothing left out."""

import random
import time
from dataclasses import replace
from pathlib import Path

import pytest

from tests.conftest import ID, NOW, FakeEngine, make_meta, make_track
from tubetext.core.bilingual import side_by_side
from tubetext.core.convert import NOT_OURS, clean_copy
from tubetext.core.files import write_files
from tubetext.core.formatters import Document, render
from tubetext.core.models import Segment, Source, Status, Track, Transcript
from tubetext.core.pairs import HAS_PAIR, NO_TIMES, make_pairs, pair_file
from tubetext.core.pipeline import BatchOptions, Services, process_video
from tubetext.core.reader import find_videos

HINDI = tuple(Segment(n * 4.0, f"हिंदी वाक्य {n} | [x](y) <b>।", 5.0) for n in range(24))
ENGLISH = tuple(
    Segment(
        block * 30.0, " ".join(f"Sentence {block * 8 + n} goes on for a while." for n in range(8))
    )
    for block in range(3)
)


def words(texts: list[str]) -> list[str]:
    return " ".join(texts).split()


@pytest.mark.parametrize("seed", range(30))
def test_every_line_of_both_is_in_exactly_one_row(seed: int) -> None:
    chance = random.Random(seed)  # noqa: S311 - only test data

    def track(name: str) -> list[Segment]:
        lines, second = [], chance.uniform(0, 60)
        for number in range(chance.randint(0, 80)):
            stop = "." if chance.random() < 0.3 else ""
            text = " ".join(f"{name}{number}-{n}" for n in range(chance.randint(1, 30))) + stop
            length = chance.choice([None, chance.uniform(0.1, 40)])
            lines.append(Segment(second, text, length))
            second += chance.choice([0, 0.5, 3, 30, 200])
        return lines

    first, second = track("a"), track("b")
    rows = side_by_side(first, second)
    assert words([row.original for row in rows]) == words([line.text for line in first])
    assert words([row.english for row in rows]) == words([line.text for line in second])
    starts = [row.start for row in rows]
    assert starts == sorted(starts)


def test_rows_are_short_and_belong_together() -> None:
    rows = side_by_side(HINDI, ENGLISH)
    assert 4 <= len(rows) <= 12
    for row in rows[:-1]:
        hindi = [int(word) * 4.0 for word in row.original.split() if word.isdigit()]
        english = [int(word) * 3.75 for word in row.english.split() if word.isdigit()]
        assert abs(hindi[0] - english[0]) < 6


def test_one_language_is_silent_for_a_while() -> None:
    first = [Segment(0, "one"), Segment(100, "two")]
    second = [Segment(0, "eins"), Segment(50, "zwei"), Segment(101, "drei")]
    rows = [(row.original, row.english) for row in side_by_side(first, second)]
    assert rows == [("one", "eins"), ("", "zwei"), ("two", "drei")]
    assert side_by_side([], []) == []


# ---- files


def run(
    folder: Path, english: tuple[Segment, ...] | None = ENGLISH, **options: object
) -> list[str]:
    """Save the test video and return the names of the files in the folder."""
    track = Track("hi", "Hindi", True, lambda: HINDI, None if english is None else lambda: english)
    services = Services(make_meta, (FakeEngine([track]),), lambda: NOW)
    wanted = replace(BatchOptions(folder, side_by_side=True), **options)  # type: ignore[arg-type]
    run.result = process_video(ID, wanted, services)  # type: ignore[attr-defined]


def ends(folder: Path) -> list[str]:
    return sorted(path.name.partition("].")[2] for path in folder.iterdir())


@pytest.mark.parametrize(
    ("file_format", "pair"),
    [("md", "md"), ("txt", "txt"), ("srt", "md"), ("vtt", "md"), ("json", "md")],
)
def test_saved_together_with_the_two_files(tmp_path: Path, file_format: str, pair: str) -> None:
    run(tmp_path, file_format=file_format)
    wanted = [f"en.{file_format}", f"hi+en.{pair}", f"hi.{file_format}"]
    assert ends(tmp_path) == sorted(wanted)
    assert len(run.result.files) == 3  # type: ignore[attr-defined]
    run(tmp_path, file_format=file_format)
    assert run.result.status is Status.SKIPPED  # type: ignore[attr-defined]
    assert ends(tmp_path) == sorted(wanted)


def test_a_table_that_captions_cannot_break(tmp_path: Path) -> None:
    run(tmp_path)
    text = next(tmp_path.glob("*+en.md")).read_text("utf-8")
    table = [line for line in text.splitlines() if line.startswith("|")]
    assert table[0] == "| Time | Hindi | English |"
    assert all(line.replace("\\|", "").count("|") == 4 for line in table)
    assert "<b>" not in text
    assert "[x](y)" not in text
    assert table[2].startswith(f"| [00:00](https://youtu.be/{ID}?t=0) | ")


def test_made_later_without_asking_youtube(tmp_path: Path) -> None:
    run(tmp_path, side_by_side=False)
    assert ends(tmp_path) == ["en.md", "hi.md"]
    run(tmp_path)
    assert ends(tmp_path) == ["en.md", "hi+en.md", "hi.md"]
    assert run.result.used_network is False  # type: ignore[attr-defined]
    text = next(tmp_path.glob("*+en.md")).read_text("utf-8")
    assert "वाक्य 23" in text
    assert "Sentence 23 goes on" in text


def test_english_comes_later(tmp_path: Path) -> None:
    run(tmp_path, None)
    assert ends(tmp_path) == ["hi.md"]
    run(tmp_path)
    assert ends(tmp_path) == ["en.md", "hi+en.md", "hi.md"]


def test_force_and_no_timestamps(tmp_path: Path) -> None:
    run(tmp_path, timestamps=False)
    text = next(tmp_path.glob("*+en.md")).read_text("utf-8")
    assert "| Hindi | English |" in text
    assert "youtu.be" not in text
    run(tmp_path, force=True, timestamps=False)
    assert "hi (2)+en.md" in ends(tmp_path)
    for pair in tmp_path.glob("*+en.md"):
        pair.unlink()
    (result,) = make_pairs([tmp_path])
    assert (result.reason, result.failed) == (NO_TIMES, True)


def test_a_folder(tmp_path: Path) -> None:
    run(tmp_path / "a", side_by_side=False)
    run(tmp_path / "a" / "b", side_by_side=False, file_format="txt")
    results = list(make_pairs([tmp_path], "txt"))
    assert [result.file is not None for result in results] == [True]  # the video is there twice
    assert [result.reason for result in make_pairs([tmp_path], "txt")] == [HAS_PAIR]


def test_the_pair_is_not_taken_for_a_transcript(tmp_path: Path) -> None:
    for file_format in ("md", "txt"):
        run(tmp_path, file_format=file_format)
    before = find_videos(tmp_path)
    for path in tmp_path.glob("*+en.*"):
        assert clean_copy(path).reason == NOT_OURS
        path.rename(tmp_path / f"my own name{path.suffix}")
    assert find_videos(tmp_path) == before


def test_english_videos_have_no_pair(tmp_path: Path) -> None:
    services = Services(make_meta, (FakeEngine([make_track("en", "English")]),), lambda: NOW)
    result = process_video(ID, BatchOptions(tmp_path, side_by_side=True), services)
    assert (result.status, len(result.files), result.message) == (Status.SAVED, 1, "")


def test_a_file_that_cannot_be_read(tmp_path: Path) -> None:
    run(tmp_path, side_by_side=False)
    original = next(tmp_path.glob("*.hi.md"))
    original.write_text("# emptied by the user", "utf-8")
    run(tmp_path)
    assert "No side-by-side file" in run.result.message  # type: ignore[attr-defined]
    assert not pair_file(original).exists()


@pytest.mark.parametrize("file_format", ["md", "txt"])
def test_says_how_the_english_was_made(tmp_path: Path, file_format: str) -> None:
    run(tmp_path / "a", file_format=file_format)
    text = next((tmp_path / "a").glob("*+en.*")).read_text("utf-8-sig")
    assert "English (translated by YouTube" in text
    tracks = [make_track("hi", "Hindi", generated=True), make_track("en", "English")]
    services = Services(make_meta, (FakeEngine(tracks),), lambda: NOW)
    options = BatchOptions(tmp_path / "b", file_format=file_format, side_by_side=True)
    process_video(ID, options, services)
    for path in (tmp_path / "b").glob("*+en.*"):
        assert "English (manual captions)" in path.read_text("utf-8-sig")


def test_many_lines_at_the_same_time_do_not_take_forever() -> None:
    started = time.monotonic()
    lines = [Segment(0, f"word{n}") for n in range(20_000)]
    rows = side_by_side(lines, lines)
    assert sum(len(row.english.split()) for row in rows) == 20_000
    normal = [Segment(n * 2.0, f"word{n} more.") for n in range(20_000)]  # eleven hours
    assert len(side_by_side(normal, normal)) > 1000
    assert time.monotonic() - started < 20


# ---- which files belong together


def saved(folder: Path, language: str, name: str, file_format: str, **changes: object) -> Path:
    """Save one file of the test video with the text ``name`` in every line."""
    lines = tuple(Segment(n * 5.0, f"{name}-{n}.") for n in range(8))
    transcript = Transcript(language, language.upper(), Source.AUTO, lines)
    document = Document(make_meta(), transcript, None, NOW, **changes)  # type: ignore[arg-type]
    content = render(document, file_format)
    (path,) = write_files(folder, "T", ID, [language], file_format, lambda _names: [content])
    return path


def test_copies_are_matched_with_their_own_english(tmp_path: Path) -> None:
    for number in ("first", "second"):
        for language in ("hi", "en"):
            saved(tmp_path, language, number, "md")
    (result,) = make_pairs([tmp_path])
    assert result.file is not None
    assert result.file.name == f"T [{ID}].hi+en.md"
    text = result.file.read_text("utf-8")
    assert "first-0." in text
    assert "second" not in text
    assert [again.reason for again in make_pairs([tmp_path])] == [HAS_PAIR]


def test_files_with_times_are_found_in_another_format(tmp_path: Path) -> None:
    for file_format in ("md", "srt"):
        for language in ("hi", "en"):
            saved(tmp_path, language, "x", file_format, timestamps=file_format == "srt")
    (result,) = make_pairs([tmp_path])
    assert result.file is not None


def test_every_original_gets_a_file(tmp_path: Path) -> None:
    for language in ("ar", "hi", "en"):
        saved(tmp_path, language, language, "md")
    names = {result.file.name for result in make_pairs([tmp_path]) if result.file}
    assert names == {f"T [{ID}].ar+en.md", f"T [{ID}].hi+en.md"}


def test_an_older_file_in_another_language(tmp_path: Path) -> None:
    saved(tmp_path, "ar", "arabic", "md")
    run(tmp_path, force=False, save_english=True)
    pairs = [path.name.partition("].")[2] for path in tmp_path.glob("*+en.md")]
    assert pairs == ["hi+en.md"]
    text = next(tmp_path.glob("*+en.md")).read_text("utf-8")
    assert "arabic" not in text


def test_one_odd_file_does_not_stop_the_others(tmp_path: Path) -> None:
    for folder in ("a", "b"):
        run(tmp_path / folder, side_by_side=False)
    broken = next((tmp_path / "a").glob("*.hi.md"))
    text = broken.read_text("utf-8").replace('title: "', 'title: "\\ud83d', 1)
    broken.write_text(text, "utf-8")
    results = list(make_pairs([tmp_path]))
    assert [result.failed for result in results] == [False]


def test_a_tag_at_the_end_of_a_long_line_is_kept(tmp_path: Path) -> None:
    line = "word " * 17 + "[Applause]"
    base = Transcript("hi", "Hindi", Source.AUTO, (Segment(0, line), Segment(20, "x")))
    for language in ("hi", "en"):
        document = Document(make_meta(), replace(base, language=language), None, NOW)
        content = render(document, "srt")
        write_files(tmp_path, "T", ID, [language], "srt", lambda _names, c=content: [c])
    (result,) = make_pairs([tmp_path])
    assert result.file is not None
    assert result.file.read_text("utf-8").count("[Applause]") == 2


def test_copies_in_a_language_with_three_letters(tmp_path: Path) -> None:
    for number in ("first", "second"):
        for language in ("fil", "en"):
            saved(tmp_path, language, number, "md")
    (result,) = make_pairs([tmp_path])
    assert result.file is not None
    assert result.file.name == f"T [{ID}].fil+en.md"
    assert [again.reason for again in make_pairs([tmp_path])] == [HAS_PAIR]
