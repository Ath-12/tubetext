"""Tests for clean copies of files that were saved earlier."""

import json
import time
from pathlib import Path

import pytest

from tests.conftest import ID, NOW, make_meta
from tubetext.core import convert
from tubetext.core.convert import (
    CLEAN_ALREADY,
    HAS_COPY,
    NO_TEXT,
    NOT_OURS,
    clean_copies,
    clean_copy,
)
from tubetext.core.files import parse_name, write_files
from tubetext.core.formatters import Document, escape_markdown, render, unescape_markdown
from tubetext.core.models import Chapter, PlaylistPlace, Segment, Source, Transcript
from tubetext.core.reader import find_saved, find_videos, read_body, read_header

TEXT = "नमस्ते दोस्तों। आज हम <b>पानी</b> के बारे में सीखेंगे। 1. पहला [link](x) # tag ![a](b)"


def save(folder: Path, file_format: str = "md", **changes: object) -> Path:
    lines = tuple(Segment(n * 5.0, f"{TEXT} {n}") for n in range(40))
    transcript = Transcript("hi", "Hindi", Source.AUTO, lines)
    place = PlaylistPlace("PLaaaaaaaaaaaaaaaa", "Course: one", 3)
    document = Document(make_meta(), transcript, None, NOW, playlist=place, **changes)  # type: ignore[arg-type]
    content = render(document, file_format)
    (path,) = write_files(folder, "Water", ID, ["hi"], file_format, lambda _names: [content])
    return path


def words(path: Path) -> list[str]:
    body = read_body(path.read_text("utf-8-sig"))
    assert body is not None
    return " ".join(p.text for part in body.sections for p in part.paragraphs).split()


@pytest.mark.parametrize("file_format", ["md", "txt"])
@pytest.mark.parametrize("timestamps", [True, False])
def test_the_copy_says_the_same(tmp_path: Path, file_format: str, timestamps: bool) -> None:
    source = save(tmp_path, file_format, timestamps=timestamps)
    before = source.read_bytes()
    result = clean_copy(source)
    assert result.copy == tmp_path / f"Water [{ID}].hi.clean.{file_format}"
    assert source.read_bytes() == before
    assert words(result.copy) == words(source)
    old, new = (read_header(path.read_text("utf-8-sig")) for path in (source, result.copy))
    assert old is not None
    assert new is not None
    assert new.pop("text_style", "").startswith("clean")  # type: ignore[union-attr]
    assert new.pop("converted_from") == source.name
    assert new == old
    text = result.copy.read_text("utf-8")
    assert ("youtu.be" in text) == (timestamps and file_format == "md")
    assert text.count("youtu.be") == text.count(f"](https://youtu.be/{ID}?t=")


def test_times_of_the_copy(tmp_path: Path) -> None:
    copy = clean_copy(save(tmp_path)).copy
    assert copy is not None
    body = read_body(copy.read_text("utf-8"))
    assert body is not None
    starts = [p.start for part in body.sections for p in part.paragraphs]
    assert starts[0] == 0
    assert starts == sorted(set(starts))
    assert 150 < starts[-1] < 200


def test_nothing_is_converted_twice(tmp_path: Path) -> None:
    source = save(tmp_path)
    copy = clean_copy(source).copy
    assert copy is not None
    assert clean_copy(source).reason == HAS_COPY
    assert clean_copy(copy).reason == CLEAN_ALREADY
    renamed = copy.rename(tmp_path / "my own name.md")
    assert clean_copy(renamed).reason == CLEAN_ALREADY
    again = clean_copy(source).copy
    assert again == copy
    another = clean_copy(source, another=True).copy
    assert another == tmp_path / f"Water [{ID}].hi.clean (2).md"


def test_text_files_know_that_they_are_copies(tmp_path: Path) -> None:
    copy = clean_copy(save(tmp_path, "txt")).copy
    assert copy is not None
    assert clean_copy(copy.rename(tmp_path / "x.txt")).reason == CLEAN_ALREADY


def test_what_the_user_changed_is_kept(tmp_path: Path) -> None:
    source = save(tmp_path)
    content = source.read_text("utf-8")
    content = content.replace("title:", "tags: [water, course]\ntitle:")
    content = content.replace("## Transcript\n", "## Transcript\n\nmy own remark\n")
    content += "\n## My notes\n\n- dig a *hole*\n"
    renamed = tmp_path / "Lesson 1.md"
    renamed.write_text(content.replace("\n", "\r\n"), "utf-8", newline="")
    copy = clean_copy(renamed).copy
    assert copy == tmp_path / "Lesson 1.clean.md"
    result = copy.read_text("utf-8")
    assert "\ntags: [water, course]\n" in result
    assert "my own remark" in result
    assert result.endswith("\n## My notes\n\n- dig a *hole*\n")


def test_chapters_stay_apart(tmp_path: Path) -> None:
    source = save(tmp_path)
    content = source.read_text("utf-8")
    middle = content.index("[01:30]")
    source.write_text(f"{content[:middle]}### Digging\n\n{content[middle:]}", "utf-8")
    copy = clean_copy(source).copy
    assert copy is not None
    body = read_body(copy.read_text("utf-8"))
    assert body is not None
    names = [part.chapter.title if part.chapter else None for part in body.sections]
    assert names == [None, "Digging"]
    assert body.sections[1].paragraphs[0].start == 90


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"# My notes", NOT_OURS),
        (b"\xff\xfe\x00\x01", NOT_OURS),
        (f'---\nvideo_id: "{ID}"\n---\n\ntext'.encode(), NO_TEXT),
        (f'---\nvideo_id: "{ID}"\n---\n\n## Transcript\n'.encode(), NO_TEXT),
    ],
)
def test_files_that_cannot_be_converted(tmp_path: Path, content: bytes, reason: str) -> None:
    path = tmp_path / "x.md"
    path.write_bytes(content)
    assert clean_copy(path).reason == reason
    assert [item.name for item in tmp_path.iterdir()] == ["x.md"]


def test_a_folder(tmp_path: Path) -> None:
    save(tmp_path / "a")
    save(tmp_path / "b" / "c", "txt")
    (tmp_path / "notes.md").write_text("# mine")
    results = list(clean_copies([tmp_path]))
    assert [result.copy is not None for result in results] == [True, True]
    assert {result.reason for result in clean_copies([tmp_path])} == {HAS_COPY, CLEAN_ALREADY}
    (missing,) = clean_copies([tmp_path / "missing.md"])
    assert missing.failed


def test_a_huge_file_is_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = save(tmp_path)
    monkeypatch.setattr(convert, "MAX_FILE_BYTES", 100)
    assert clean_copy(source).copy is None


def test_a_copy_only_counts_when_the_original_is_gone(tmp_path: Path) -> None:
    source = save(tmp_path)
    copy = clean_copy(source).copy
    assert copy is not None
    assert find_saved(tmp_path, ID, "md") == {"hi": source}
    assert find_videos(tmp_path) == {ID: {"hi": source}}
    source.unlink()
    assert find_saved(tmp_path, ID, "md") == {"hi": copy}
    assert find_videos(tmp_path) == {ID: {"hi": copy}}


@pytest.mark.parametrize(
    ("name", "copy", "is_clean"),
    [
        (f"A [{ID}].hi.md", 1, False),
        (f"A [{ID}].hi (2).md", 2, False),
        (f"A [{ID}].hi.clean.md", 1, True),
        (f"A [{ID}].hi (2).clean (3).md", 2, True),
    ],
)
def test_names(name: str, copy: int, is_clean: bool) -> None:
    parsed = parse_name(name)
    assert parsed is not None
    assert (parsed.language, parsed.copy, parsed.is_clean_copy) == ("hi", copy, is_clean)


@pytest.mark.parametrize(
    "text",
    [
        "# x",
        "1. a",
        "2) b",
        "- c",
        "<b>",
        "![x](y)",
        "[a](b) [c](d)",
        "> q",
        "plain",
        "`x`",
        "\u0967.",
    ],
)
def test_unescaping_undoes_escaping(text: str) -> None:
    assert unescape_markdown(escape_markdown(text)) == text


def test_a_line_that_looks_like_a_chapter_in_a_plain_text_file() -> None:
    header = f"Title: x\nVideo: https://youtu.be/{ID}\n{{}}{'-' * 40}\n\n=== hello ===\n"
    said = read_body(header.format(""))
    assert said is not None
    assert said.sections[0].chapter is None
    clean = read_body(header.format("Style: clean\n"))
    assert clean is not None
    assert clean.sections[0].chapter == Chapter(0, "hello")


def test_the_header_of_a_clean_file_is_valid(tmp_path: Path) -> None:
    source = save(tmp_path).rename(tmp_path / "It's \u0939 & more.md")
    copy = clean_copy(source).copy
    assert copy is not None
    line = next(x for x in copy.read_text("utf-8").splitlines() if x.startswith("converted_from"))
    assert json.loads(line.partition(": ")[2]) == source.name


# ---- what the user added

ADDED = [
    "- one\n- two\n- [ ] task",
    "| a | b |\n|---|---|\n| 1 | 2 |",
    "see [other note](b.md) and ![pic](a.png) and <mark>this</mark>",
    "```python\n# a comment\n\nprint(1)\n```",
    "~~~\n## not a heading\n~~~",
    "[00:40] check this claim",
    "just a remark",
    "> quoted",
    "first line\nsecond line",
]


@pytest.mark.parametrize("added", ADDED)
@pytest.mark.parametrize("place", ["middle", "end", "under ###", "under ##"])
def test_everything_the_user_added_is_kept(tmp_path: Path, added: str, place: str) -> None:
    source = save(tmp_path)
    content = source.read_text("utf-8")
    middle = content.index("[01:30]")
    if place == "middle":
        content = f"{content[:middle]}{added}\n\n{content[middle:]}"
    else:
        title = f"{place[6:]} My notes\n\n" if place.startswith("under") else ""
        content = f"{content}\n{title}{added}\n\nlast words\n"
    source.write_text(content, "utf-8")
    copy = clean_copy(source).copy
    assert copy is not None
    result = copy.read_text("utf-8")
    assert f"\n\n{added}\n\n" in result
    assert "&t=" not in result  # everything that is ours is in clean style
    spoken = [n for n in range(40) if f"![a]\\(b) {n}" in result or f"!\\[a]\\(b) {n}" in result]
    assert spoken == list(range(40))


@pytest.mark.parametrize("file_format", ["md", "txt"])
def test_a_time_that_was_said_stays(tmp_path: Path, file_format: str) -> None:
    source = save(tmp_path, file_format, timestamps=False)
    source.write_text(source.read_text("utf-8-sig") + "\n[12:34] is when it broke.\n", "utf-8")
    copy = clean_copy(source).copy
    assert copy is not None
    result = copy.read_text("utf-8-sig")
    assert "[12:34] is when it broke." in result
    assert "[00:00]" not in result


def test_a_paragraph_the_user_marked_stays_marked(tmp_path: Path) -> None:
    source = save(tmp_path)
    lines = source.read_text("utf-8").split("\n")
    number = next(n for n, line in enumerate(lines) if line.startswith("[01:30]"))
    lines[number] += " <mark>important</mark>"
    source.write_text("\n".join(lines), "utf-8")
    copy = clean_copy(source).copy
    assert copy is not None
    assert lines[number] in copy.read_text("utf-8").split("\n")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('"\n---\n', '"\n'),  # the end of the front matter is gone, but a rule comes later
        ("title:", "## Transcript\ntitle:"),  # a comment in the front matter
    ],
)
def test_an_odd_file_does_not_stop_the_others(tmp_path: Path, old: str, new: str) -> None:
    odd = save(tmp_path / "a")
    content = odd.read_text("utf-8").replace(old, new, 1)
    odd.write_text(content + "\n---\n\nnotes\n", "utf-8")
    save(tmp_path / "b")
    results = {result.source.parent.name: result for result in clean_copies([tmp_path])}
    assert results["b"].copy is not None
    assert (results["a"].copy is None) == (old != "title:")


def test_an_unexpected_error_does_not_stop_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = save(tmp_path / "a")
    save(tmp_path / "b")
    real = convert.read_body

    def broken(content: str) -> object:
        if not seen:
            seen.append(1)
            raise RuntimeError("odd")
        return real(content)

    seen: list[int] = []
    monkeypatch.setattr(convert, "read_body", broken)
    results = list(clean_copies([tmp_path]))
    assert [(r.source == first, r.failed) for r in results] == [(True, True), (False, False)]


def test_search_and_other_readers_see_what_the_user_added(tmp_path: Path) -> None:
    source = save(tmp_path)
    source.write_text(source.read_text("utf-8") + "\n- a [note](x.md)\n- two\n", "utf-8")
    body = read_body(source.read_text("utf-8"))
    assert body is not None
    assert [p.text for p in body.sections[-1].paragraphs[-2:]] == ["- a [note](x.md)", "- two"]


@pytest.mark.parametrize(
    "remark",
    [
        "[00:40](https://youtu.be/AAAAAAAAAAA?t=40) compare with this talk",
        f"[00:40](https://youtu.be/{ID}?t=40) look here",
        f"[00:40](https://www.youtube.com/watch?v={ID}&t=99s) not the same time",
        "[00:40](https://example.com/?t=40) x",
    ],
)
def test_links_in_time_of_the_user_are_kept(tmp_path: Path, remark: str) -> None:
    for file_format in ("md", "txt"):
        source = save(tmp_path, file_format)
        text = source.read_text("utf-8-sig") + f"\n{remark}\n"
        source.write_text(text, "utf-8-sig" if file_format == "txt" else "utf-8")
        copy = clean_copy(source).copy
        assert copy is not None
        assert copy.read_text("utf-8-sig").endswith(f"\n\n{remark}\n")


@pytest.mark.parametrize("line", ["Style: clean notes", "Style: clean"])
def test_the_style_comes_from_the_header_only(tmp_path: Path, line: str) -> None:
    source = save(tmp_path)
    content = source.read_text("utf-8").replace("## Transcript", f"{line}\n\n## Transcript")
    source.write_text(content + "\n### My notes\n\n- one\n", "utf-8")
    copy = clean_copy(source).copy
    assert copy is not None
    assert copy.read_text("utf-8").endswith("\n\n### My notes\n\n- one\n")


@pytest.mark.parametrize("line", ["```js", "`````", "~~~", "```js\n~~~x"])
def test_open_code_blocks_do_not_take_forever(line: str) -> None:
    started = time.monotonic()
    text = f"{line}\n" * 30_001
    body = read_body(f'---\nvideo_id: "{ID}"\n---\n\n## Transcript\n\n{text}')
    assert body is not None
    assert time.monotonic() - started < 10


def test_a_short_text_file_with_many_remarks(tmp_path: Path) -> None:
    text = f"Title: x\nVideo: https://youtu.be/{ID}\n{'-' * 40}\n\n[00:00] hello\n\nremark\n\n"
    source = tmp_path / "x.txt"
    source.write_text(f"{text}[00:30] you\n\nmore\n\nand more\n", "utf-8")
    copy = clean_copy(source).copy
    assert copy is not None
    assert copy.read_text("utf-8-sig").endswith(
        "[00:00] hello\n\nremark\n\n[00:30] you\n\nmore\n\nand more\n"
    )


def test_long_paragraphs_without_times_are_cut(tmp_path: Path) -> None:
    source = save(tmp_path, timestamps=False, paragraph_seconds=600)
    source.write_text(source.read_text("utf-8").replace("।", "").replace(".", ""), "utf-8")
    copy = clean_copy(source).copy
    assert copy is not None
    assert max(map(len, copy.read_text("utf-8").split("\n"))) < 1700


def test_a_text_file_without_text(tmp_path: Path) -> None:
    path = tmp_path / "x.txt"
    path.write_text(f"Title: x\nVideo: https://youtu.be/{ID}\n{'-' * 40}\n", "utf-8")
    (result,) = clean_copies([path])
    assert (result.reason, result.failed) == (NO_TEXT, True)


def test_times_never_run_backwards_because_of_a_moved_paragraph(tmp_path: Path) -> None:
    source = save(tmp_path, paragraph_seconds=100)
    lines = source.read_text("utf-8").split("\n")
    last = next(n for n, line in enumerate(lines) if line.startswith("[01:40]"))
    first = next(n for n, line in enumerate(lines) if line.startswith("[00:00]"))
    lines[first], lines[last] = lines[last], lines[first]
    source.write_text("\n".join(lines), "utf-8")
    copy = clean_copy(source).copy
    assert copy is not None
    body = read_body(copy.read_text("utf-8"))
    assert body is not None
    starts = [p.start for part in body.sections for p in part.paragraphs]
    assert [start for start in starts if start >= 100] == sorted(s for s in starts if s >= 100)
    assert starts[0] == 100


def test_a_clean_file_that_lost_its_style_is_still_read(tmp_path: Path) -> None:
    copy = clean_copy(save(tmp_path)).copy
    assert copy is not None
    content = copy.read_text("utf-8").replace('text_style: "clean"\n', "")
    body = read_body(content)
    assert body is not None
    assert body.timestamps
    assert "youtu.be" not in body.sections[0].paragraphs[0].text
