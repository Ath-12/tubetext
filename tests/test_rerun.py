"""Tests for re-runs: saved files are skipped and only missing ones are fetched."""

import logging
from dataclasses import replace
from pathlib import Path

import pytest

from tests.conftest import ID, NOW, FakeEngine, make_meta, make_track
from tubetext.core.errors import ErrorKind
from tubetext.core.files import file_language
from tubetext.core.formatters import names_companion
from tubetext.core.languages import short_code
from tubetext.core.models import Result, Segment, Status, Track, VideoMeta
from tubetext.core.pipeline import BatchOptions, Services, process_batch, process_video
from tubetext.core.reader import find_saved

NAME = f"How Transformers Work [{ID}]"
HINDI = make_track("hi", "Hindi", generated=True, english="Hello")
HINDI_ONLY = make_track("hi", "Hindi", generated=True)
ENGLISH = make_track("en-US", "English (United States)", generated=True)
NO_TEXT = make_track("hi", "Hindi", generated=True, error=ErrorKind.UNKNOWN, english="Hello")


class World:
    """Runs one video again and again in the same folder."""

    def __init__(self, folder: Path) -> None:
        self.options = BatchOptions(folder)
        self.metadata_calls = 0

    def __call__(self, *tracks: Track, **changes: object) -> Result:
        self.engine = FakeEngine(tracks)
        services = Services(self._metadata, (self.engine,), lambda: NOW)
        options = replace(self.options, **changes)  # type: ignore[arg-type]
        return process_video(ID, options, services)

    def files(self) -> list[str]:
        return sorted(path.name for path in self.options.folder.iterdir())

    def _metadata(self, video_id: str) -> VideoMeta:
        self.metadata_calls += 1
        return make_meta(video_id)


@pytest.fixture
def run(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.mark.parametrize(
    ("code", "expected"),
    [("en-US", "en"), ("en-GB", "en"), ("en", "en"), ("pt-BR", "pt-BR"), ("zh-Hans", "zh-Hans")],
)
def test_short_code(code: str, expected: str) -> None:
    assert short_code(code) == expected
    assert file_language(code) == expected


def test_english_code_in_name_and_front_matter(run: World) -> None:
    result = run(ENGLISH)
    assert run.files() == [f"{NAME}.en.md"]
    text = result.files[0].read_text("utf-8")
    assert 'language: "en"\nlanguage_code: "en-US"\n' in text


@pytest.mark.parametrize("file_format", ["md", "txt"])
def test_english_video_is_skipped_without_network(run: World, file_format: str) -> None:
    first = run(ENGLISH, file_format=file_format)
    again = run(ENGLISH, file_format=file_format)
    assert again == Result(ID, Status.SKIPPED, first.files, used_network=False)
    assert run.engine.calls == []
    assert run.metadata_calls == 1


@pytest.mark.parametrize("file_format", ["md", "txt"])
def test_pair_is_skipped_without_network(run: World, file_format: str) -> None:
    run(HINDI, file_format=file_format)
    again = run(HINDI, file_format=file_format)
    assert again.status is Status.SKIPPED
    assert len(again.files) == 2
    assert run.engine.calls == []


def test_only_the_missing_english_is_fetched(run: World) -> None:
    assert run(HINDI_ONLY).status is Status.PARTIAL
    before = (run.options.folder / f"{NAME}.hi.md").read_bytes()
    result = run(NO_TEXT)  # fails if the original's text is downloaded again
    assert result.status is Status.SAVED
    assert [path.name for path in result.files] == [f"{NAME}.en.md"]
    assert f'companion_file: "{NAME}.hi.md"' in result.files[0].read_text("utf-8")
    assert (run.options.folder / f"{NAME}.hi.md").read_bytes() == before
    assert run(HINDI).status is Status.SKIPPED
    assert run.engine.calls == []


@pytest.mark.parametrize("file_format", ["md", "txt"])
def test_only_the_missing_original_is_fetched(run: World, file_format: str) -> None:
    run(HINDI, file_format=file_format)
    (run.options.folder / f"{NAME}.hi.{file_format}").unlink()
    result = run(
        make_track("hi", "Hindi", generated=True, english=ErrorKind.BLOCKED),
        file_format=file_format,
    )
    assert result.status is Status.SAVED
    assert [path.name for path in result.files] == [f"{NAME}.hi.{file_format}"]
    assert f"{NAME}.en.{file_format}" in result.files[0].read_text("utf-8")


def test_english_still_missing(run: World) -> None:
    run(HINDI_ONLY)
    result = run(make_track("hi", "Hindi", generated=True, english=ErrorKind.BLOCKED))
    assert result.status is Status.PARTIAL
    assert result.english_refused
    assert run.files() == [f"{NAME}.hi.md"]


def test_google_can_fill_in_the_english_later(run: World) -> None:
    run(HINDI_ONLY)
    seen: list[tuple[Segment, ...]] = []

    def translate(segments: tuple[Segment, ...], _language: str) -> tuple[Segment, ...]:
        seen.append(segments)
        return segments

    services = Services(make_meta, (FakeEngine([HINDI_ONLY]),), lambda: NOW, translate)
    assert process_video(ID, run.options, services).status is Status.SAVED
    assert seen[0][0].text == "hi text"


def test_without_english_the_original_is_enough(run: World) -> None:
    run(HINDI, save_english=False)
    assert run.files() == [f"{NAME}.hi.md"]
    assert run(HINDI, save_english=False).status is Status.SKIPPED
    assert run.engine.calls == []
    assert run(HINDI).status is Status.SAVED  # English wanted after all
    assert run.files() == [f"{NAME}.en.md", f"{NAME}.hi.md"]


def test_other_format_is_not_skipped(run: World) -> None:
    run(ENGLISH)
    assert run(ENGLISH, file_format="txt").status is Status.SAVED


def test_force_saves_numbered_copies(run: World) -> None:
    run(HINDI)
    assert run(HINDI, force=True).status is Status.SAVED
    assert run.files() == [
        f"{NAME}.en (2).md",
        f"{NAME}.en.md",
        f"{NAME}.hi (2).md",
        f"{NAME}.hi.md",
    ]


def test_changed_title_is_still_recognised(run: World) -> None:
    (run.options.folder / f"Old title [{ID}].en-GB (3).md").write_text(
        "---\ncompanion_file: null\n---\n"
    )
    assert run(ENGLISH).status is Status.SKIPPED


@pytest.mark.parametrize("content", ["", "my own notes", "---\nno end", "Title: x", "---\n---\n"])
def test_unclear_english_file_is_checked_with_youtube(run: World, content: str) -> None:
    path = run.options.folder / f"{NAME}.en.md"
    path.write_text(content)
    assert run(ENGLISH).status is Status.SKIPPED
    assert run.engine.calls == [ID]
    assert path.read_text() == content
    assert run(HINDI).status is Status.SAVED
    assert path.read_text() == content


def test_english_file_that_is_not_text(run: World) -> None:
    (run.options.folder / f"{NAME}.en.md").write_bytes(b"\xff\xfe\xff")
    assert run(ENGLISH).status is Status.SKIPPED
    assert run.engine.calls == [ID]


def test_caption_text_cannot_fake_the_header() -> None:
    text = '---\ncompanion_file: "a.md"\n---\n\ncompanion_file: null\n'
    assert names_companion(text) is True
    plain = "Title: x\n" + "-" * 40 + "\n\nNote: this is spoken\n"
    assert names_companion(plain) is False


def test_find_saved(tmp_path: Path) -> None:
    for name in (
        f"A [{ID}].hi (2).md",
        f"A [{ID}].hi.md",
        f"A [{ID}].hi.txt",
        f"A [{ID}].hi.md.tmp",
        f"A [{ID.lower()}].ta.md",
        "A [aaaaaaaaaaa].fr.md",
        f"{ID}.en.md",
    ):
        (tmp_path / name).write_text("x")
    (tmp_path / f"Folder [{ID}].es.md").mkdir()
    assert find_saved(tmp_path, ID, "md") == {"hi": tmp_path / f"A [{ID}].hi.md"}
    assert find_saved(tmp_path / "missing", ID, "md") == {}


def test_skipped_videos_need_no_pause_and_do_not_hide_blocks(tmp_path: Path) -> None:
    ids = [f"video{number:06}" for number in range(6)]
    waits: list[float] = []
    good = Services(make_meta, (FakeEngine([ENGLISH]),), lambda: NOW, wait=lambda *_: None)
    process_batch([ids[1], ids[3]], BatchOptions(tmp_path), good, lambda _event: None)
    blocked = Services(
        make_meta,
        (FakeEngine(error=ErrorKind.BLOCKED),),
        lambda: NOW,
        wait=lambda _stop, seconds: waits.append(seconds),
    )
    batch = process_batch(ids, BatchOptions(tmp_path), blocked, lambda _event: None)
    assert len(waits) == 2
    assert batch.not_processed == (ids[5],)


def test_log_lists_languages(run: World, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, "tubetext"):
        run(make_track("en", "English"), HINDI)
    assert "fake offers en, hi(auto); original audio: None" in caplog.text
