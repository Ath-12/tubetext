"""Tests for files."""

import os
from collections.abc import Sequence
from pathlib import Path

import pytest

from tubetext.core import files
from tubetext.core.files import FileSafetyError, build_path, sanitize_title, write_files, write_new

ID = "dQw4w9WgXcQ"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("How Transformers Work", "How Transformers Work"),
        ('a<b>c:d"e/f\\g|h?i*j', "abcdefghij"),
        ("..\\..\\x", "x"),
        ("../../etc/passwd", "etcpasswd"),
        ("C:\\Windows\\x", "CWindowsx"),
        ("CON", "_CON"),
        ("nul", "_nul"),
        ("Com1.notes", "_Com1.notes"),
        ("LPT9", "_LPT9"),
        ("COM\u00b9", "_COM\u00b9"),
        ("CONSOLE", "CONSOLE"),
        ("title...  ", "title"),
        ("  many \t\n spaces  ", "many spaces"),
        ("bell\x07\x00null", "bellnull"),
        ("evil\u202etxt.exe", "eviltxt.exe"),
        ('<>:"/\\|?*', ID),
        ("", ID),
        ("....", ID),
        ("हिन्दी में समझें", "हिन्दी में समझें"),
        ("日本語のタイトル", "日本語のタイトル"),
        ("Party 🎉👩‍💻", "Party 🎉👩‍💻"),
        ("bad\ud800surrogate", "badsurrogate"),
    ],
)
def test_sanitize_title(title: str, expected: str) -> None:
    assert sanitize_title(title, ID) == expected


def test_long_title_is_cut_on_a_word() -> None:
    result = sanitize_title("word " * 60, ID)
    assert len(result) <= 100
    assert result.endswith("word")
    assert len(sanitize_title("x" * 300, ID)) == 100


def test_file_name_form(tmp_path: Path) -> None:
    assert build_path(tmp_path, "T", ID, "hi", "md").name == f"T [{ID}].hi.md"
    assert build_path(tmp_path, "T", ID, "hi", "md", 2).name == f"T [{ID}].hi (2).md"


def test_bad_parts_are_refused_or_neutralised(tmp_path: Path) -> None:
    assert build_path(tmp_path, "T", ID, "../x", "md").name == f"T [{ID}].und.md"
    with pytest.raises(FileSafetyError):
        build_path(tmp_path, "T", "../../../../x", "en", "md")
    with pytest.raises(FileSafetyError):
        build_path(tmp_path, "T", ID, "en", "exe")


def test_path_stays_under_the_windows_limit(tmp_path: Path) -> None:
    folder = tmp_path / ("f" * (170 - len(str(tmp_path))))
    path = build_path(folder, "🎉" * 100, ID, "en", "md")
    assert len(str(path).encode("utf-16-le")) // 2 < 240


def test_folder_path_too_long(tmp_path: Path) -> None:
    with pytest.raises(FileSafetyError, match="too long"):
        build_path(tmp_path / ("f" * 240), "T", ID, "en", "md")


def test_check_inside_refuses_other_folders(tmp_path: Path) -> None:
    for bad in (tmp_path / ".." / "x.md", tmp_path / "sub" / "x.md", tmp_path.parent / "x.md"):
        with pytest.raises(FileSafetyError):
            files.check_inside(bad, tmp_path)


def _render(names: tuple[str, ...]) -> Sequence[bytes]:
    return [", ".join(names).encode() for _ in names]


def test_write_files_in_folder_with_spaces_and_hindi(tmp_path: Path) -> None:
    folder = tmp_path / "मेरे नोट्स 1" / "sub"
    paths = write_files(folder, "T", ID, ["hi", "en"], "md", _render)
    assert [path.name for path in paths] == [f"T [{ID}].hi.md", f"T [{ID}].en.md"]
    assert paths[0].read_bytes() == f"T [{ID}].hi.md, T [{ID}].en.md".encode()
    assert sorted(folder.iterdir()) == sorted(paths)  # no .tmp left behind
    assert list(tmp_path.iterdir()) == [tmp_path / "मेरे नोट्स 1"]


def test_never_overwrites_and_pairs_share_a_number(tmp_path: Path) -> None:
    existing = tmp_path / f"T [{ID}].en.md"
    existing.write_text("mine")
    second = write_files(tmp_path, "T", ID, ["hi", "en"], "md", _render)
    third = write_files(tmp_path, "T", ID, ["hi", "en"], "md", _render)
    assert existing.read_text() == "mine"
    assert [path.name for path in second] == [f"T [{ID}].hi (2).md", f"T [{ID}].en (2).md"]
    assert [path.name for path in third] == [f"T [{ID}].hi (3).md", f"T [{ID}].en (3).md"]


def test_write_new_refuses_existing_name(tmp_path: Path) -> None:
    path = tmp_path / "a.md"
    path.write_text("mine")
    with pytest.raises(FileExistsError):
        write_new(path, b"other")
    assert path.read_text() == "mine"
    assert list(tmp_path.iterdir()) == [path]


def test_name_taken_during_the_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another program creates the second file between the check and the write."""
    real = files.write_new
    raced: list[Path] = []

    def racing(path: Path, content: bytes) -> None:
        if path.name == f"T [{ID}].en.md" and not raced:
            path.write_text("theirs")
            raced.append(path)
        real(path, content)

    monkeypatch.setattr(files, "write_new", racing)
    paths = write_files(tmp_path, "T", ID, ["hi", "en"], "md", _render)
    assert raced[0].read_text() == "theirs"
    assert [path.name for path in paths] == [f"T [{ID}].hi (2).md", f"T [{ID}].en (2).md"]
    assert len(list(tmp_path.iterdir())) == 3


def test_disk_error_leaves_nothing_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_descriptor: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", broken)
    with pytest.raises(FileSafetyError, match="could not be saved"):
        write_files(tmp_path, "T", ID, ["en"], "md", _render)
    assert list(tmp_path.iterdir()) == []


def test_folder_that_is_a_file(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(FileSafetyError, match="can't be used"):
        write_files(blocker, "T", ID, ["en"], "md", _render)


def test_too_many_copies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "MAX_COPIES", 1)
    write_files(tmp_path, "T", ID, ["en"], "md", _render)
    with pytest.raises(FileSafetyError, match="too many copies"):
        write_files(tmp_path, "T", ID, ["en"], "md", _render)
