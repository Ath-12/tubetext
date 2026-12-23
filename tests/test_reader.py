"""Tests for reading saved files back, also after the user edited them."""

import os
from pathlib import Path

import pytest

from tests.conftest import ID, NOW, FakeEngine, make_meta, make_track
from tubetext.core.pipeline import BatchOptions, Services, process_video
from tubetext.core.reader import find_videos, identify, read_header, saved_files

OBSIDIAN = f"""---
tags:
  - learning
title: 'It''s "here": now'
video_url: https://www.youtube.com/watch?v={ID}
video_id: {ID}
language: hi
channel: ~
title: second
---
# My notes
"""


def save(folder: Path, *, file_format: str = "md", video_id: str = ID) -> tuple[Path, ...]:
    engine = FakeEngine([make_track("hi", "Hindi", generated=True, english="Hello")])
    services = Services(make_meta, (engine,), lambda: NOW)
    return process_video(video_id, BatchOptions(folder, file_format), services).files


def test_header_written_by_tubetext(tmp_path: Path) -> None:
    hindi, english = save(tmp_path)
    header = read_header(hindi.read_text("utf-8"))
    assert header is not None
    assert header["title"] == "How Transformers Work"
    assert (header["video_id"], header["language"]) == (ID, "hi")
    assert header["translated_from"] is None
    assert (read_header(english.read_text("utf-8")) or {})["companion_file"] == hindi.name


def test_text_header(tmp_path: Path) -> None:
    hindi, english = save(tmp_path, file_format="txt")
    header = read_header(hindi.read_bytes().decode("utf-8"))  # with the BOM still there
    assert header is not None
    assert (header["video_id"], header["language_name"], header["language"]) == (ID, "Hindi", None)
    assert (read_header(english.read_text("utf-8-sig")) or {})["language"] == "en"


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_header_rewritten_by_another_program(newline: str) -> None:
    header = read_header("\ufeff" + OBSIDIAN.replace("\n", newline))
    assert header is not None
    assert header["title"] == 'It\'s "here": now'
    assert header["video_id"] == ID
    assert header["channel"] is None
    assert header["tags"] is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        "# My notes",
        "---\ntitle: x\n",
        "---\ntitle: x\n---\n",
        "---\nvideo_id: ../../evil\n---\n",
        "---\nvideo_url: https://evil.com/watch?v=dQw4w9WgXcQ\n---\n",
        "Title: x\nVideo: y\n" + "-" * 40,
        "Title: x\nno rule",
    ],
)
def test_other_files_are_not_ours(text: str) -> None:
    assert read_header(text) is None


def test_video_id_is_found_in_the_address() -> None:
    header = read_header(f"---\nvideo_url: https://youtu.be/{ID}\n---\n")
    assert header is not None and header["video_id"] == ID


def test_renamed_and_moved_files_are_found(tmp_path: Path) -> None:
    hindi, english = save(tmp_path)
    deep = tmp_path / "Course" / "मराठी"
    deep.mkdir(parents=True)
    moved = hindi.rename(deep / "lesson 1.md")
    (tmp_path / "notes.md").write_text("# nothing", "utf-8")
    (tmp_path / "broken.md").write_bytes(b"\xff\xfe\x00")
    assert find_videos(tmp_path) == {ID: {"hi": moved, "en": english}}
    assert identify(tmp_path / "broken.md") is None


def test_hidden_and_demo_folders_are_left_out(tmp_path: Path) -> None:
    for name in ("_demo", ".obsidian", "Good"):
        save(tmp_path / name)
    assert {path.parent.name for path in saved_files(tmp_path)} == {"Good"}
    assert find_videos(tmp_path / "missing") == {}


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions")
def test_junctions_are_not_followed(tmp_path: Path) -> None:
    import _winapi

    outside, inside = tmp_path / "outside", tmp_path / "inside"
    save(outside)
    inside.mkdir()
    _winapi.CreateJunction(str(outside), str(inside / "link"))
    assert find_videos(inside) == {}


def test_a_renamed_file_without_the_heading_is_still_ours(tmp_path: Path) -> None:
    hindi, _english = save(tmp_path)
    content = hindi.read_text("utf-8").replace("## Transcript\n", "")
    hindi.unlink()
    path = tmp_path / "Lesson.md"
    path.write_text(content, "utf-8")
    found = identify(path)
    assert found is not None
    assert found.language == "hi"
