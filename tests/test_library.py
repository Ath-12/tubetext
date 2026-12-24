"""Tests for the search: every change of a file is noticed, and no question breaks it."""

import shutil
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from tests.conftest import NOW, make_meta
from tubetext.core import library as library_module
from tubetext.core.convert import clean_copy
from tubetext.core.files import write_files
from tubetext.core.formatters import CLEAN, FORMATS, Document, render
from tubetext.core.library import (
    MOST_WORDS,
    PER_VIDEO,
    Changes,
    Found,
    Library,
    LibraryError,
    excerpt,
    question_words,
)
from tubetext.core.models import Chapter, PlaylistPlace, Segment, Source, Transcript
from tubetext.core.pack import PackOptions, choose_files, make_pack
from tubetext.core.pairs import make_pairs
from tubetext.core.reader import SavedText

HINDI = "पानी का चक्र हिंदी में समझते हैं"


def save(
    folder: Path,
    video_id: str = "video000001",
    text: str = "plants eat light",
    language: str = "en",
    file_format: str = "md",
    **changes: object,
) -> Path:
    """Save a transcript with a line every 40 seconds."""
    lines = text.split("|")
    said = tuple(Segment(n * 40.0, line, 5) for n, line in enumerate(lines))
    transcript = Transcript(language, {"en": "English", "hi": "Hindi"}[language], Source.AUTO, said)
    meta = replace(
        make_meta(),
        video_id=video_id,
        title=changes.pop("title", "A title"),  # type: ignore[arg-type]
        chapters=changes.pop("chapters", ()),  # type: ignore[arg-type]
    )
    document = Document(meta, transcript, None, NOW, **changes)  # type: ignore[arg-type]
    content = render(document, file_format)
    (path,) = write_files(
        folder, meta.title, video_id, [language], file_format, lambda _names: [content]
    )
    return path


class Shelf:
    """A folder with its index. Every question opens the index anew, as the app does."""

    def __init__(self, base: Path) -> None:
        self.folder, self.state = base / "saved", base / "state"
        self.folder.mkdir()

    def update(self) -> Changes:
        with Library(self.state, self.folder) as library:
            return library.update()

    def ask(self, question: str, limit: int = 50, video_id: str | None = None) -> Found:
        with Library(self.state, self.folder) as library:
            library.update()
            return library.search(question, limit, video_id)

    def texts(self, question: str) -> list[str]:
        return [hit.text for hit in self.ask(question).hits]

    @property
    def index(self) -> Path:
        (file,) = (self.state / "index").glob("*.db")
        return file


@pytest.fixture
def shelf(tmp_path: Path) -> Shelf:
    return Shelf(tmp_path)


@pytest.mark.parametrize("style", ["standard", CLEAN])
@pytest.mark.parametrize("file_format", FORMATS)
def test_a_passage_with_its_moment(shelf: Shelf, file_format: str, style: str) -> None:
    path = save(
        shelf.folder, text="one.|plants eat light.|three.", file_format=file_format, style=style
    )
    (hit,) = shelf.ask("light").hits
    assert "plants eat light" in hit.text
    assert hit.entry.path == path
    assert (hit.entry.video_id, hit.entry.language, hit.entry.title) == (
        "video000001",
        "en",
        "A title",
    )
    if "one" not in hit.text:  # clean text joins short lines
        assert (hit.start, hit.url) == (40, "https://www.youtube.com/watch?v=video000001&t=40s")
    assert [hit.text[a:b].strip(".") for a, b in hit.words] == ["light"]


def test_a_file_without_times(shelf: Shelf) -> None:
    save(shelf.folder, timestamps=False)
    (hit,) = shelf.ask("light").hits
    assert (hit.start, hit.url) == (None, "https://www.youtube.com/watch?v=video000001")


def test_all_scripts(shelf: Shelf) -> None:
    save(shelf.folder, "video000001", HINDI, "hi")
    save(shelf.folder, "video000002", "வணக்கம் நண்பர்களே")
    save(shelf.folder, "video000003", "今天下雨水很多")
    assert len(shelf.texts("हिन्दी")) == 1
    assert len(shelf.texts("हिंदी पानी")) == 1
    assert shelf.texts("ह") == shelf.texts("हि")  # beginnings of words, not the inside
    assert shelf.texts("ंदी") == []
    assert len(shelf.texts("வணக்கம்")) == 1
    assert shelf.texts("கம்") == []
    assert len(shelf.texts("雨水")) == 1
    assert shelf.texts("水雨") == []


def test_what_a_question_means(shelf: Shelf) -> None:
    save(shelf.folder, text="green plants eat sun light|plants sleep|light eats plants")
    assert len(shelf.texts("plant")) == 3
    assert len(shelf.texts("light plants")) == 2
    assert shelf.texts('"plants eat"') == ["green plants eat sun light"]
    assert shelf.texts("“plants eat”") == ["green plants eat sun light"]
    some = shelf.ask("sleep green")
    assert not some.every_word
    assert len(some.hits) == 2
    assert shelf.ask("nowhere").hits == ()


def test_titles_channels_and_chapters(shelf: Shelf) -> None:
    chapters = (Chapter(0, "Beginning"), Chapter(40, "Photosynthesis"))
    save(shelf.folder, text="a|b", title="Biology for all", chapters=chapters, style=CLEAN)
    save(shelf.folder, text="x", title="Biology for all", language="hi")
    (title,) = shelf.ask("biology").hits
    assert (title.is_title, title.start) == (True, None)
    (chapter,) = shelf.ask("photosynthesis").hits
    assert (chapter.is_title, chapter.start) == (False, 40)


def test_one_video_does_not_fill_the_list(shelf: Shelf) -> None:
    save(shelf.folder, "video000001", "|".join(["light"] * 20))
    save(shelf.folder, "video000002", "a long sentence that has the word light somewhere in it")
    found = shelf.ask("light")
    assert (found.passages, found.videos) == (21, 2)
    assert len(found.hits) == PER_VIDEO + 1
    assert len(shelf.ask("light", video_id="video000001").hits) == 20
    assert len(shelf.ask("light", limit=2).hits) == 2


def test_changes_are_noticed(shelf: Shelf) -> None:
    path = save(shelf.folder, text="first words")
    assert len(shelf.texts("first")) == 1
    path.write_text(path.read_text("utf-8").replace("first words", "second thoughts"), "utf-8")
    assert shelf.texts("first") == []
    assert len(shelf.texts("second")) == 1
    moved = shelf.folder / "sub" / "my own name.md"
    moved.parent.mkdir()
    path.rename(moved)
    assert shelf.ask("second").hits[0].entry.path == moved
    save(shelf.folder, "video000002", "second video")
    assert shelf.ask("second").videos == 2
    moved.unlink()
    assert shelf.ask("second").videos == 1


def test_nothing_is_read_twice(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    save(shelf.folder)
    (shelf.folder / "note.md").write_text("my note", "utf-8")
    shelf.update()

    def never(path: Path) -> None:
        raise AssertionError(path)

    monkeypatch.setattr(library_module, "read_saved", never)
    monkeypatch.setattr(library_module, "identify", never)
    assert shelf.update() == Changes(1, 0)


def test_the_best_file_of_a_video(shelf: Shelf) -> None:
    text = save(shelf.folder, text="same words", file_format="srt")
    assert shelf.ask("same").hits[0].entry.path == text
    markdown = save(shelf.folder, text="same words", file_format="md")
    copy = clean_copy(markdown).copy
    assert copy is not None
    found = shelf.ask("same")
    assert (found.passages, found.hits[0].entry.path) == (1, markdown)
    markdown.unlink()
    assert shelf.ask("same").hits[0].entry.path == text
    text.unlink()
    assert shelf.ask("same").hits[0].entry.path == copy


def test_files_made_from_others_are_not_searched(shelf: Shelf) -> None:
    save(shelf.folder, text="water|cycle")
    save(shelf.folder, text=HINDI, language="hi")
    make_pack(choose_files([shelf.folder]), shelf.folder, PackOptions())
    assert any(made.file for made in make_pairs([shelf.folder]))
    (shelf.folder / "note.md").write_text("water", "utf-8")
    assert len(shelf.texts("water")) == 1


def test_files_of_version_0_1_1_also_after_editing(shelf: Shelf) -> None:
    golden = sorted(Path("tests/golden").glob("*.*"))
    for path in golden:
        shutil.copy(path, shelf.folder / path.name)
    assert shelf.update().videos >= 1
    before = len(shelf.ask("the").hits)
    for path in shelf.folder.glob("*.md"):
        text = path.read_text("utf-8").replace("---\n", "---\ntags: [bio]\n", 1)
        path.write_text(
            text.replace("\n", "\r\n") + "\r\n## Mine\r\nzebra\r\n", "utf-8", newline=""
        )
    assert len(shelf.ask("the").hits) == before
    assert shelf.ask("zebra").hits == ()


QUESTIONS = [
    '"', '""', "'", '" OR 1', "a* b*", "NEAR(a b)", "text:light", "light)", "(light", "-light",
    "light AND", "OR", "NOT", "^light", "light; DROP TABLE file", "%", "_", "\\", "light\0eat",
    "{a b}: c", "+", '"plants" "', "\ud800", "😀", "\u202e",
]  # fmt: skip


@pytest.mark.parametrize("question", QUESTIONS)
def test_no_question_breaks_the_search(shelf: Shelf, question: str) -> None:
    save(shelf.folder)
    shelf.update()
    try:
        shelf.ask(question)
    except LibraryError as error:
        assert "Type a word" in str(error)
    assert len(shelf.texts("light")) == 1


def test_questions_that_are_too_long(shelf: Shelf) -> None:
    save(shelf.folder)
    with pytest.raises(LibraryError, match="at most"):
        shelf.ask(" ".join(f"w{n}" for n in range(MOST_WORDS + 1)))
    assert question_words('a  A "b c" d"e') == ["a", "b c", "d", "e"]


def test_a_note_below_a_heading_belongs_to_the_chapter(shelf: Shelf) -> None:
    chapters = (Chapter(0, "Start"), Chapter(40, "Second"))
    file = save(shelf.folder, text="one light|two shadow", style=CLEAN, chapters=chapters)
    text = file.read_text("utf-8")
    heading = "## Second\n"
    assert heading in text
    file.write_text(text.replace(heading, f"{heading}\nmy remark\n\nanother remark\n"), "utf-8")
    assert [hit.start for hit in shelf.ask("second").hits] == [40]
    assert [hit.start for hit in shelf.ask("remark").hits] == [40, 40]


def test_a_note_above_an_edited_paragraph(shelf: Shelf) -> None:
    chapters = (Chapter(0, "Start"), Chapter(40, "Second"))
    long = "a long sentence about something else " * 12
    said = f"one light|two shadow {long}.|three {long}.|five dusk"
    file = save(shelf.folder, text=said, style=CLEAN, chapters=chapters)
    text = file.read_text("utf-8").replace("## Second\n", "## Second\n\nmy remark\n")
    file.write_text(text.replace("two shadow", "two [shadow](https://example.com)"), "utf-8")
    assert [hit.start for hit in shelf.ask("second").hits] == [40]
    assert [hit.start for hit in shelf.ask("remark").hits] == [40]
    assert shelf.ask("dusk").hits[0].start > 40


def test_the_newest_videos(shelf: Shelf) -> None:
    place = PlaylistPlace("PLaaaaaaaaaaaaaaaa", "Course", 3)
    save(shelf.folder, "video000001", language="hi", playlist=place)
    save(shelf.folder, "video000001")
    save(shelf.folder, "video000002", title="Other", file_format="txt")
    with Library(shelf.state, shelf.folder) as library:
        library.update()
        found, count = library.videos()
        assert count == 2
        languages = {v.entries[0].video_id: [e.language for e in v.entries] for v in found}
        assert languages == {"video000001": ["hi", "en"], "video000002": ["en"]}
        assert library.videos(1, 1) == ([found[1]], 2)
        assert [v.entries[0].title for v in library.videos(about="oth")[0]] == ["Other"]
        assert [e.position for e in library.videos(about="course")[0][0].entries] == [3, None]
        assert [entry.language for entry in library.files("video000001")] == ["hi", "en"]
        assert all(entry.saved for video in found for entry in video.entries)


def test_a_damaged_index_is_made_again(shelf: Shelf) -> None:
    save(shelf.folder)
    shelf.update()
    shelf.index.write_bytes(b"not a database, but long enough to be looked at" * 50)
    assert len(shelf.texts("light")) == 1


def test_an_index_of_another_version(shelf: Shelf) -> None:
    save(shelf.folder)
    shelf.update()
    base = sqlite3.connect(shelf.index)
    base.execute("DROP TABLE passage")
    base.execute("PRAGMA user_version = 999")
    base.commit()
    base.close()
    assert len(shelf.texts("light")) == 1


def test_forgetting(shelf: Shelf) -> None:
    save(shelf.folder)
    shelf.update()
    with Library(shelf.state, shelf.folder) as library:
        library.forget()
        assert library.search("light").hits == ()
        library.update()
        assert len(library.search("light").hits) == 1


def test_stopped_halfway(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    for number in range(8):
        save(shelf.folder, f"video{number:06}")
    monkeypatch.setattr(library_module, "_BATCH_SECONDS", -1.0)
    done: list[tuple[int, int]] = []
    with Library(shelf.state, shelf.folder) as library:
        changes = library.update(lambda *at: done.append(at), lambda: len(done) >= 11)
        assert not changes.complete
        assert 0 < library.search("light").videos < 8
    assert shelf.ask("light").videos == 8


def test_files_that_cannot_be_read(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    good, locked = save(shelf.folder, "video000001"), save(shelf.folder, "video000002")
    odd = save(shelf.folder, "video000003")
    real = library_module.read_saved

    def read(path: Path) -> object:
        if path == locked:
            raise PermissionError
        if path == odd:
            raise RuntimeError
        return real(path)

    monkeypatch.setattr(library_module, "read_saved", read)
    found = shelf.ask("light")
    assert [hit.entry.path for hit in found.hits] == [good]
    assert shelf.update().unreadable == 2
    monkeypatch.undo()
    assert shelf.ask("light").videos == 2  # the locked one is tried again


def test_a_changed_file_that_is_locked_is_still_found(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = save(shelf.folder)
    shelf.update()
    file.write_text(file.read_text("utf-8") + "\nplants eat shadow\n", "utf-8")
    monkeypatch.setattr(library_module, "_identify", lambda _path, **_more: None)
    assert shelf.ask("light").videos == 1
    assert shelf.update().unreadable == 1
    monkeypatch.undo()
    assert shelf.update().unreadable == 0
    assert shelf.ask("shadow").videos == 1


def test_a_new_beginning_during_an_update(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    """The numbers of the files change then. No text may end up under another video."""
    save(shelf.folder, "video000009", "zebra", title="zulu")
    shelf.update()
    names = ("alpha", "beta", "gamma", "delta")
    for number, name in enumerate(names):
        save(shelf.folder, f"video00000{number}", name, title=name)
    monkeypatch.setattr(library_module, "_BATCH_SECONDS", -1.0)
    calls = 0

    def begin_anew(_done: int, _count: int) -> None:
        nonlocal calls
        calls += 1
        if calls == 6:  # the four are known, and two of them are read
            with Library(shelf.state, shelf.folder) as other:
                other.forget()
                other.update()

    with Library(shelf.state, shelf.folder) as library:
        library.update(begin_anew)
    assert calls > 6
    for name in (*names, "zebra"):
        (hit,) = [hit for hit in shelf.ask(name).hits if not hit.is_title]
        assert hit.text == name
        assert hit.entry.title in {name, "zulu"}
        assert name in hit.entry.path.read_text("utf-8")


def test_removed_text_is_wiped_from_the_index(shelf: Shelf) -> None:
    save(shelf.folder, "video000001")
    for number in range(30):
        save(shelf.folder, f"video1{number:05}", "common words " * 50)
    file = save(shelf.folder, "video000002", "a secretword that was said")
    shelf.update()
    assert b"secretword" in shelf.index.read_bytes()
    file.unlink()
    shelf.update()
    left = b"".join(path.read_bytes() for path in shelf.index.parent.iterdir())
    assert b"secretword" not in left


def test_damage_that_shows_up_later(shelf: Shelf) -> None:
    for number in range(40):
        save(shelf.folder, f"video{number:06}", "light " * 400)
    shelf.update()
    good = shelf.index.read_bytes()
    size = 4096
    for page in range(1, len(good) // size, 5):
        shelf.index.write_bytes(good[: page * size] + b"\xa5" * size + good[(page + 1) * size :])
        for _attempt in range(3):
            try:
                if shelf.ask("light").videos == 40:
                    break
            except LibraryError as error:
                assert "Search again" in str(error)  # noqa: PT017
        else:
            pytest.fail(f"page {page} was not repaired")


def test_two_at_the_same_time(shelf: Shelf) -> None:
    for number in range(40):
        save(shelf.folder, f"video{number:06}", text="|".join(["light"] * 5))
    problems: list[Exception] = []

    def work() -> None:
        try:
            shelf.update()
        except LibraryError as error:
            problems.append(error)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert problems == []
    found = shelf.ask("light")
    assert (found.passages, found.videos) == (200, 40)


def test_searching_while_another_one_writes(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    save(shelf.folder, "video000001")
    shelf.update()
    save(shelf.folder, "video000002")
    monkeypatch.setattr(library_module, "_WAIT_SECONDS", 0.1)
    base = sqlite3.connect(shelf.index, isolation_level=None)
    base.execute("BEGIN IMMEDIATE")
    try:
        with Library(shelf.state, shelf.folder) as library:
            assert library.update() == Changes(1, 0, complete=False)
            assert library.search("light").videos == 1
    finally:
        base.execute("ROLLBACK")
        base.close()


def test_a_folder_that_is_not_there(shelf: Shelf) -> None:
    with pytest.raises(LibraryError, match="no such folder"):
        Library(shelf.state, shelf.folder / "missing")
    assert not (shelf.state / "index").exists()


def test_indexes_of_removed_folders_are_deleted(shelf: Shelf, tmp_path: Path) -> None:
    other = tmp_path / "other"
    save(other)
    with Library(shelf.state, other) as library:
        library.update()
    save(shelf.folder)
    shelf.update()
    assert len(list((shelf.state / "index").glob("*.db"))) == 2
    shutil.rmtree(other)
    shelf.update()
    assert len(list((shelf.state / "index").glob("*.db"))) == 1


def test_searching_changes_no_file(shelf: Shelf) -> None:
    save(shelf.folder)
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in shelf.folder.rglob("*")}
    shelf.ask("light")
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in shelf.folder.rglob("*")} == before


def test_a_link_to_another_folder_is_not_followed(shelf: Shelf, tmp_path: Path) -> None:
    save(tmp_path / "secret")
    try:
        (shelf.folder / "link").symlink_to(tmp_path / "secret", target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make links")
    assert shelf.update().videos == 0


def test_excerpts(shelf: Shelf) -> None:
    long = "before " * 60 + "the light comes " + "after " * 60
    save(shelf.folder, text=long)
    (hit,) = shelf.ask("light").hits
    text, places = excerpt(hit, 100)
    assert len(text) <= 104
    assert [text[a:b] for a, b in places] == ["light"]
    assert text.startswith("\u2026 before")
    assert text.endswith(" \u2026")
    assert excerpt(hit, 5000) == (hit.text, hit.words)


def test_the_index_without_recordings_is_kept_up_to_date(shelf: Shelf) -> None:
    """Removed text must be wiped from it too, also if no AI program asks any more."""
    path = save(shelf.folder, "video000001", "a secret word")
    shelf.update()
    assert len(list((shelf.state / "index").iterdir())) == 1  # nobody needs the other one
    with Library(shelf.state, shelf.folder, recordings=False) as library:
        library.update()
    first, second = sorted((shelf.state / "index").glob("*.db"))
    path.unlink()
    shelf.update()
    for file in (first, second):
        for part in file.parent.glob(f"{file.name}*"):
            assert b"secret" not in part.read_bytes()
    second.write_bytes(b"damaged" * 1000)
    save(shelf.folder, "video000002", "other words")
    assert shelf.update().complete
    with Library(shelf.state, shelf.folder, recordings=False) as library:
        assert library.search("other").videos == 1
        assert library.root == shelf.folder.resolve()
    with Library(shelf.state, shelf.folder) as library:
        library.forget()
    with Library(shelf.state, shelf.folder, recordings=False) as library:
        assert library.search("other").videos == 0


def test_a_file_that_becomes_a_recording_while_it_is_read(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    save(shelf.folder, "video000001", "a secret word")
    read = library_module.read_saved

    def changed(path: Path) -> SavedText | None:
        saved = read(path)
        assert saved is not None
        return replace(saved, header={**saved.header, "recording_id": "rec-0123456789ab"})

    monkeypatch.setattr(library_module, "read_saved", changed)
    with Library(shelf.state, shelf.folder, recordings=False) as library:
        assert library.update().videos == 0
        assert library.search("secret").hits == ()
        assert library.videos() == ([], 0)
