"""Search in everything that was saved.

The files are the truth. The index is a copy of their text in one SQLite file next to the
settings. It can be deleted at any time and is made again. Every search first looks which
files were added, changed, moved or removed.
"""

import contextlib
import hashlib
import logging
import os
import sqlite3
import time
from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

from tubetext.core.folding import find_words, fold, is_whole, pattern
from tubetext.core.models import Section
from tubetext.core.reader import (
    SavedFile,
    SavedText,
    identify,
    is_recording,
    names_recording,
    plain_name,
    position_in,
    read_saved,
    saved_files,
)
from tubetext.core.subtitles import split_text
from tubetext.core.text import single_line
from tubetext.core.urls import is_recording_id, moment_link, page_link

_log = logging.getLogger("tubetext.library")

INDEX_FOLDER = "index"
VERSION = 3  # another number: every index is made again
LONGEST_PASSAGE = 1500  # characters
MOST_WORDS = 32
PER_VIDEO = 5  # passages of one video in a list of results
_BATCH_SECONDS = 1.0  # how long others may have to wait for the index
_WAIT_SECONDS = 5.0
_TITLE, _CHAPTER, _TEXT = range(3)
QUOTES = frozenset('"\u201c\u201d\u201e\u00ab\u00bb')
_ENDINGS = ("", "-wal", "-shm")
# SQLite splits this at spaces only, because ``fold`` leaves nothing else.
_TABLES = """
CREATE TABLE about(root TEXT NOT NULL, has_removed INTEGER NOT NULL);
CREATE TABLE file(
    id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL UNIQUE, modified INTEGER, size INTEGER,
    video TEXT, language TEXT, is_copy INTEGER, copy INTEGER, state INTEGER NOT NULL DEFAULT 0,
    title TEXT, channel TEXT, playlist TEXT, position INTEGER, language_name TEXT,
    uploaded TEXT, duration TEXT, saved TEXT
);
CREATE INDEX file_video ON file(video, language);
CREATE TABLE passage(
    id INTEGER PRIMARY KEY, file INTEGER NOT NULL, kind INTEGER NOT NULL, start INTEGER,
    text TEXT NOT NULL
);
CREATE INDEX passage_file ON passage(file);
CREATE VIRTUAL TABLE words USING fts5(text, tokenize='ascii');
"""
_WAITING, _INDEXED, _OTHER = range(3)  # state; _OTHER: a better file of this video is used
_FACTS = (
    "file.video, file.path, file.language, file.language_name, file.title, file.channel, "
    "file.playlist, file.position, file.uploaded, file.duration, file.saved"
)

_Item = TypeVar("_Item")
Progress = Callable[[int, int], None]


class LibraryError(Exception):
    """The library can't be searched. The message is for the user."""


@dataclass(frozen=True)
class Entry:
    """One saved transcript."""

    video_id: str
    path: Path
    language: str
    language_name: str
    title: str
    channel: str
    playlist: str
    position: int | None
    uploaded: str
    duration: str
    saved: str

    @property
    def url(self) -> str:
        """The link to the video. Empty for a recording."""
        return page_link(self.video_id) or ""


@dataclass(frozen=True)
class Hit:
    """A passage that has the words. ``start`` is None if the file has no times."""

    entry: Entry
    start: int | None
    text: str
    is_title: bool
    words: tuple[tuple[int, int], ...]  # where in the text

    @property
    def url(self) -> str:
        """The link to the moment."""
        if self.start is None:
            return self.entry.url
        return moment_link(self.entry.video_id, self.start) or ""


@dataclass(frozen=True)
class Found:
    """The answer to a search. ``every_word`` is False if no passage has all the words."""

    hits: tuple[Hit, ...]
    passages: int
    videos: int
    every_word: bool = True


@dataclass(frozen=True)
class Changes:
    """What an update found. ``complete`` is False if it was stopped or others are busy."""

    videos: int
    unreadable: int
    complete: bool = True


@dataclass(frozen=True)
class Video:
    """A video with all its saved languages."""

    entries: tuple[Entry, ...]


class Library:
    """The saved transcripts below one folder. Use it in one thread, and close it."""

    def __init__(self, state: Path, root: Path, *, recordings: bool = True) -> None:
        """Open the index of ``root``, or begin a new one. Raises LibraryError.

        Without ``recordings``, all answers are as if the user's own recordings weren't there.
        That takes an index of its own: in a common one, they would still count for the order of
        the results.
        """
        self.root = root.resolve()
        self._state, self._recordings = state, recordings
        if not self.root.is_dir():
            raise LibraryError(f"There is no such folder: {root}")
        self._file = index_file(state, self.root, recordings=recordings)
        with _plainly():
            self._file.parent.mkdir(parents=True, exist_ok=True)
            try:
                self._base = self._open_patiently()
            except sqlite3.DatabaseError as error:
                if not _is_damaged(error):
                    raise
                _log.warning("the index is damaged and is made again", exc_info=True)
                self._delete(self._file)
                self._base = self._open()
        self._locked = 0

    def __enter__(self) -> "Library":
        """Allow ``with``."""
        return self

    def __exit__(self, *_error: object) -> None:
        """Close the index."""
        self.close()

    def close(self) -> None:
        """Close the index."""
        self._base.close()

    # ---- the index

    def _open_patiently(self) -> sqlite3.Connection:
        """Open the index. SQLite doesn't wait by itself if another one is just making it."""
        ends = time.monotonic() + _WAIT_SECONDS
        while True:
            try:
                return self._open()
            except sqlite3.DatabaseError as error:
                if not _is_busy(error) or time.monotonic() > ends:
                    raise
                time.sleep(0.05)

    def _open(self) -> sqlite3.Connection:
        base = sqlite3.connect(self._file, timeout=_WAIT_SECONDS, isolation_level=None)
        try:
            base.execute("PRAGMA trusted_schema=OFF")
            base.execute("PRAGMA journal_mode=WAL")  # reading never waits for writing
            base.execute("PRAGMA synchronous=NORMAL")
            base.execute("PRAGMA secure_delete=ON")  # removed text is really gone (S8)
            if _version(base) != VERSION:
                with _transaction(base):
                    if _version(base) != VERSION:  # not made by another TubeText meanwhile
                        self._make_tables(base)
            base.execute("SELECT count(*) FROM (SELECT 1 FROM passage, words LIMIT 1)").fetchone()
        except BaseException:
            base.close()
            raise
        return base

    def _make_tables(self, base: sqlite3.Connection) -> None:
        for (name,) in base.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN "
            "('about', 'file', 'passage', 'words')"
        ).fetchall():
            base.execute(f"DROP TABLE {name}")
        for command in _TABLES.split(";"):
            base.execute(command)
        base.execute("INSERT INTO about VALUES (?, 0)", (str(self.root),))
        base.execute(f"PRAGMA user_version = {VERSION}")

    def _delete(self, file: Path) -> None:
        """Delete an index. Only files that TubeText made itself in its own folder."""
        try:
            for ending in _ENDINGS:
                file.with_name(file.name + ending).unlink(missing_ok=True)
        except OSError as error:
            raise LibraryError(
                "The search index is damaged and in use. Close all TubeText windows and try again."
            ) from error

    def _with_the_other(self, action: Callable[["Library"], object]) -> None:
        """Do the same with the index without recordings, if an AI program has made one.

        So removed text is wiped from both. A problem with it can wait until it is needed.
        """
        if (
            not self._recordings
            or not index_file(self._state, self.root, recordings=False).exists()
        ):
            return
        with (
            contextlib.suppress(LibraryError),
            Library(self._state, self.root, recordings=False) as other,
        ):
            action(other)

    def forget(self) -> None:
        """Begin a new index, so that the next update reads every file again."""
        with _plainly():
            try:
                with _transaction(self._base):
                    self._make_tables(self._base)
            except sqlite3.DatabaseError as error:
                if not _is_damaged(error):
                    raise
                self._renew()
        self._with_the_other(Library.forget)

    def _renew(self) -> None:
        self._base.close()
        self._delete(self._file)
        self._base = self._open()

    @contextlib.contextmanager
    def _reading(self) -> Iterator[None]:
        """Ask the index. Damage that shows only now is repaired by a new index."""
        with _plainly():
            try:
                yield
            except sqlite3.DatabaseError as error:
                if not _is_broken(error):
                    raise
                _log.warning("the index is damaged and is made again", exc_info=True)
                self._renew()
                raise LibraryError(
                    "The search index was damaged, so TubeText began a new one. Search again."
                ) from error

    def update(
        self,
        progress: Progress = lambda _done, _all: None,
        stop: Callable[[], bool] = lambda: False,
    ) -> Changes:
        """Bring the index up to date with the files. What was done stays if it is stopped."""
        with _plainly():
            try:
                changes = self._bring_up_to_date(progress, stop)
            except sqlite3.DatabaseError as error:
                if not _is_broken(error):
                    raise
                _log.warning("the index is damaged and is made again", exc_info=True)
                self._renew()
                changes = self._bring_up_to_date(progress, stop)
        self._remove_old()
        self._with_the_other(lambda other: other.update(progress, stop))
        return changes

    def _bring_up_to_date(self, progress: Progress, stop: Callable[[], bool]) -> Changes:
        self._locked = 0
        try:
            complete = self._note_files(progress, stop) and self._read_files(progress, stop)
            if complete:
                self._wipe()
        except sqlite3.DatabaseError as error:
            if not _is_busy(error):
                raise
            _log.info("another TubeText is updating the index")
            complete = False
        videos, unreadable = self._base.execute(
            "SELECT count(DISTINCT video), count(CASE WHEN state = ? AND NOT EXISTS "
            "(SELECT 1 FROM passage WHERE file = file.id AND kind = ?) THEN 1 END) FROM file "
            "WHERE video IS NOT NULL",
            (_INDEXED, _TEXT),
        ).fetchone()
        return Changes(videos, unreadable + self._locked, complete)

    def _note_files(self, progress: Progress, stop: Callable[[], bool]) -> bool:
        """Compare the folder with the index, and note which video every new file is about."""
        known = {
            path: (number, modified, size)
            for number, path, modified, size in self._base.execute(
                "SELECT id, path, modified, size FROM file"
            )
        }
        seen: set[str] = set()
        new: list[tuple[Path, str, int, int]] = []
        for path in saved_files(self.root):
            if stop():
                return False
            name = str(path.relative_to(self.root))
            try:
                status = path.stat()
                name.encode("utf-8")
            except (OSError, UnicodeError):
                continue
            seen.add(name)
            if known.get(name, ())[1:] != (status.st_mtime_ns, status.st_size):
                new.append((path, name, status.st_mtime_ns, status.st_size))
        self._each(known.keys() - seen, self._forget_file, stop)

        def note(item: tuple[Path, str, int, int]) -> None:
            path, name, modified, size = item
            if (saved := _identify(path, recordings=self._recordings)) is None:
                self._locked += 1
                return  # can't be opened now, so what is known stays until the next time
            self._forget_file(name)
            self._base.execute(
                "INSERT INTO file(path, modified, size, video, language, is_copy, copy) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (name, modified, size, *saved),
            )

        self._each(new, note, stop, progress)
        return not stop()

    def _read_files(self, progress: Progress, stop: Callable[[], bool]) -> bool:
        """Put the text of the best file of every video and language into the index."""
        best: dict[tuple[str, str], tuple[int, int, SavedFile]] = {}
        others: list[tuple[int, SavedFile]] = []
        for number, name, state, video, language, is_copy, copy in self._base.execute(
            "SELECT id, path, state, video, language, is_copy, copy FROM file "
            "WHERE video IS NOT NULL ORDER BY path"
        ):
            saved = SavedFile(video, language, self.root / name, bool(is_copy), copy)
            now = (number, state, saved)
            before = best.get((video, language))
            if before is not None and before[2].rank <= saved.rank:
                now, before = before, now
            best[video, language] = now
            if before is not None and before[1] != _OTHER:
                others.append((before[0], before[2]))

        def set_aside(item: tuple[int, SavedFile]) -> None:
            number, saved = item
            if not self._still_there(number, saved):
                return
            self._drop(number)
            self._base.execute("UPDATE file SET state = ? WHERE id = ?", (_OTHER, number))

        self._each(others, set_aside, stop)
        wanted = [(number, saved) for number, state, saved in best.values() if state != _INDEXED]
        self._each(wanted, self._add, stop, progress)
        return not stop()

    def _each(
        self,
        items: Collection[_Item],
        action: Callable[[_Item], None],
        stop: Callable[[], bool],
        progress: Progress = lambda _done, _all: None,
    ) -> None:
        """Do something with every item, and save what was done about once a second."""
        waiting = iter(items)
        done = 0
        while done < len(items) and not stop():
            ends = time.monotonic() + _BATCH_SECONDS
            with _transaction(self._base):
                for item in waiting:
                    action(item)
                    done += 1
                    if stop() or time.monotonic() > ends:
                        break
            progress(done, len(items))

    def _forget_file(self, name: str) -> None:
        for (number,) in self._base.execute("SELECT id FROM file WHERE path = ?", (name,)):
            self._drop(number)
        self._base.execute("DELETE FROM file WHERE path = ?", (name,))

    def _drop(self, number: int) -> None:
        self._base.execute(
            "DELETE FROM words WHERE rowid IN (SELECT id FROM passage WHERE file = ?)", (number,)
        )
        if self._base.execute("DELETE FROM passage WHERE file = ?", (number,)).rowcount:
            self._base.execute("UPDATE about SET has_removed = 1")

    def _wipe(self) -> None:
        """Get rid of removed words. SQLite only marks them as removed until it is told to."""
        if self._base.execute("SELECT has_removed FROM about").fetchone()[0]:
            with _transaction(self._base):
                self._base.execute("INSERT INTO words(words) VALUES ('optimize')")
                self._base.execute("UPDATE about SET has_removed = 0")

    def _still_there(self, number: int, saved: SavedFile) -> bool:
        """Tell whether a number still means this file. Another TubeText may have begun anew."""
        name = str(saved.path.relative_to(self.root))
        row = self._base.execute("SELECT 1 FROM file WHERE id = ? AND path = ?", (number, name))
        return row.fetchone() is not None

    def _add(self, item: tuple[int, SavedFile]) -> None:
        number, saved = item
        if not self._still_there(number, saved):
            return
        self._drop(number)
        try:
            text = read_saved(saved.path)
        except OSError:
            _log.warning("a file can't be read", exc_info=True)
            self._locked += 1
            return
        except Exception:  # one odd file never stops the others
            _log.exception("a file can't be read")
            text = None
        header = text.header if text else {}
        if not self._recordings and names_recording(header):  # it was another file a moment ago
            self._base.execute("UPDATE file SET video = NULL WHERE id = ?", (number,))
            return
        facts = {
            "title": single_line(header.get("title") or "") or saved.path.stem,
            "channel": plain_name(header.get("channel")),
            "playlist": plain_name(header.get("playlist")),
            "position": position_in(header),
            "language_name": single_line(header.get("language_name") or ""),
            "uploaded": single_line(header.get("upload_date") or ""),
            "duration": single_line(header.get("duration") or ""),
            "saved": single_line(header.get("fetched_at") or "") or _modified(saved.path),
            "state": _INDEXED,
        }
        self._base.execute(
            f"UPDATE file SET {', '.join(f'{key} = ?' for key in facts)} WHERE id = ?",  # noqa: S608
            (*facts.values(), number),
        )
        for kind, start, words in _passages(text, str(facts["title"]), str(facts["channel"])):
            row = self._base.execute(
                "INSERT INTO passage(file, kind, start, text) VALUES (?, ?, ?, ?)",
                (number, kind, start, words),
            ).lastrowid
            self._base.execute("INSERT INTO words(rowid, text) VALUES (?, ?)", (row, fold(words)))

    def _remove_old(self) -> None:
        """Delete the indexes of folders that are gone, so that no old text stays behind."""
        for file in self._file.parent.glob("*.db"):
            if file == self._file:
                continue
            with contextlib.suppress(sqlite3.Error, OSError, LibraryError, ValueError):
                base = sqlite3.connect(file, timeout=0.1)
                try:
                    root = Path(base.execute("SELECT root FROM about").fetchone()[0])
                finally:
                    base.close()
                if Path(root.anchor).is_dir() and not root.exists():  # not just unplugged
                    self._delete(file)

    # ---- asking

    def search(self, question: str, limit: int = 20, video_id: str | None = None) -> Found:
        """Find passages with all the words, the best first.

        ``"words in quotes"`` must follow each other. If no passage has all the words, the ones
        with some of them are returned. Raises LibraryError if there is nothing to search for.
        """
        words = question_words(question)
        if not words:
            raise LibraryError("Type a word to search for.")
        if len(words) > MOST_WORDS:
            raise LibraryError(f"Search for at most {MOST_WORDS} words.")
        with self._reading():
            found = self._ask(words, " AND ", limit, video_id)
            if not found.hits and len(words) > 1:
                found = self._ask(words, " OR ", limit, video_id)
        return found

    def _ask(self, words: list[str], between: str, limit: int, video_id: str | None) -> Found:
        # Folded words have only letters, digits and spaces, so nothing can end the quotes.
        query = between.join(
            f'"{word}"' if is_whole(word) else f'("{word}" OR "{word}" *)' for word in words
        )
        source = (
            "FROM words JOIN passage ON passage.id = words.rowid "
            "JOIN file ON file.id = passage.file "
            "WHERE words MATCH ? AND (? IS NULL OR file.video = ?)"
        )
        about = (query, video_id, video_id)
        passages, videos = self._base.execute(
            f"SELECT count(*), count(DISTINCT file.video) {source}",  # noqa: S608
            about,
        ).fetchone()
        hits: list[Hit] = []
        of_video: dict[str, int] = {}
        titles: set[str] = set()
        for *facts, kind, start, text in self._base.execute(
            f"SELECT {_FACTS}, passage.kind, passage.start, passage.text {source} "  # noqa: S608
            "ORDER BY words.rank, passage.id",
            about,
        ):
            if len(hits) >= limit:
                break
            entry = self._entry(facts)
            if kind == _TITLE:
                if entry.video_id in titles:
                    continue  # the same title in another language of the video
                titles.add(entry.video_id)
            of_video[entry.video_id] = of_video.get(entry.video_id, 0) + 1
            if of_video[entry.video_id] <= PER_VIDEO or video_id is not None:
                places = tuple(find_words(text, words))
                hits.append(Hit(entry, start, text, kind == _TITLE, places))
        return Found(tuple(hits), passages, videos, between == " AND ")

    def videos(self, limit: int = 50, offset: int = 0, about: str = "") -> tuple[list[Video], int]:
        """Return the saved videos, the newest first, and how many there are.

        ``about`` are words from the title, the channel or the playlist.
        """
        wanted = [pattern(word) for word in question_words(about)]
        groups: dict[str, list[Entry]] = {}
        with self._reading():
            for facts in self._base.execute(
                f"SELECT {_FACTS} FROM file WHERE state = ? "  # noqa: S608
                "ORDER BY substr(saved, 1, 19) DESC, modified DESC, playlist, position, path",
                (_INDEXED,),
            ):
                entry = self._entry(facts)
                groups.setdefault(entry.video_id, []).append(entry)
        found = []
        for entries in groups.values():
            names = [f" {fold(' '.join((e.title, e.channel, e.playlist)))} " for e in entries]
            if all(any(word in name for name in names) for word in wanted):
                found.append(Video(tuple(sorted(entries, key=lambda e: e.language == "en"))))
        return found[offset : offset + limit], len(found)

    def files(self, video_id: str) -> list[Entry]:
        """Return the saved languages of a video, the original first."""
        with self._reading():
            rows = self._base.execute(
                f"SELECT {_FACTS} FROM file WHERE state = ? AND video = ? "  # noqa: S608
                "ORDER BY language = 'en', language",
                (_INDEXED, video_id),
            ).fetchall()
        return [self._entry(facts) for facts in rows]

    def _entry(self, facts: Sequence[Any]) -> Entry:
        video, path, *texts = facts
        language, name, title, channel, playlist, position, uploaded, duration, saved = (
            "" if value is None else value for value in texts
        )
        return Entry(
            video,
            self.root / path,
            language,
            name,
            title,
            channel,
            playlist,
            position if isinstance(position, int) else None,
            uploaded,
            duration,
            saved,
        )


def index_file(state: Path, root: Path, *, recordings: bool = True) -> Path:
    """Return where the index of a folder is, with or without the user's own recordings."""
    name = hashlib.sha256(os.path.normcase(root.resolve()).encode("utf-8", "replace"))
    ending = "" if recordings else "-videos"
    return state / INDEX_FOLDER / f"{name.hexdigest()[:16]}{ending}.db"


def check_index(state: Path, root: Path) -> int | None:
    """Return how many videos the index of a folder has, or None if there is no index yet.

    Nothing is changed. Raises LibraryError if the index is damaged or can't be made.
    """
    file = index_file(state, root)
    try:
        with contextlib.closing(sqlite3.connect(":memory:")) as base:
            base.execute("CREATE VIRTUAL TABLE words USING fts5(text)")
        if not file.exists():
            return None
        with contextlib.closing(sqlite3.connect(file, timeout=_WAIT_SECONDS)) as base:
            if _version(base) != VERSION:
                return None
            (answer,) = base.execute("PRAGMA quick_check(1)").fetchone()
            if answer != "ok":
                raise LibraryError("The search index is damaged.")
            (count,) = base.execute("SELECT count(DISTINCT video) FROM file").fetchone()
            return int(count)
    except (sqlite3.Error, OSError) as error:
        _log.warning("the index can't be read", exc_info=True)
        raise LibraryError("The search index can't be read.") from error


def excerpt(hit: Hit, width: int) -> tuple[str, tuple[tuple[int, int], ...]]:
    """Return the part of a passage around its first word, and where the words are in it."""
    text = hit.text
    if len(text) <= width:
        return text, hit.words
    first = hit.words[0][0] if hit.words else 0
    start = max(min(first - width // 4, len(text) - width), 0)
    end = start + width
    if start and (space := text.find(" ", start, first)) > 0:
        start = space + 1
    if end < len(text) and (space := text.rfind(" ", start + width // 2, end + 1)) > 0:
        end = space
    before, after = "\u2026 " if start else "", " \u2026" if end < len(text) else ""
    moved = len(before) - start
    places = tuple((a + moved, min(b, end) + moved) for a, b in hit.words if a >= start and a < end)
    return f"{before}{text[start:end]}{after}", places


def question_words(question: str) -> list[str]:
    """Return the folded words and quoted phrases of a question, each only once."""
    parts = question.translate(dict.fromkeys(map(ord, QUOTES), '"')).split('"')
    found = [
        fold(piece)
        for number, part in enumerate(parts)
        for piece in ([part] if number % 2 and number < len(parts) - 1 else part.split())
    ]
    return list(dict.fromkeys(filter(None, found)))


def _identify(path: Path, *, recordings: bool) -> tuple[str | None, str | None, bool, int] | None:
    """Say which video a file is about, if any. Returns None if it can't be opened."""
    try:
        path.open("rb").close()
        saved = identify(path)
        if not recordings and saved and (is_recording_id(saved.video_id) or is_recording(path)):
            saved = None
    except OSError:
        return None
    except Exception:
        _log.exception("a file can't be read")
        saved = None
    if saved is None:
        return None, None, False, 1
    return saved.video_id, saved.language, saved.is_clean_copy, saved.copy


def _modified(path: Path) -> str:
    try:
        changed = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
    except (OSError, ValueError, OverflowError):
        return ""
    return changed.isoformat(timespec="seconds")


def _passages(
    text: SavedText | None, title: str, channel: str
) -> Iterator[tuple[int, int | None, str]]:
    yield _TITLE, None, f"{title} \u00b7 {channel}" if channel else title
    if text is None:
        return
    for part in text.sections:
        yield from _section(part, timestamps=text.timestamps)


def _section(part: Section, *, timestamps: bool) -> Iterator[tuple[int, int | None, str]]:
    if part.chapter is not None and part.chapter.title:
        yield (
            _CHAPTER,
            int(part.chapter.start) if timestamps else None,
            single_line(part.chapter.title),
        )
    for paragraph in part.paragraphs:
        start = int(paragraph.start) if timestamps else None
        for piece in split_text(single_line(paragraph.text), LONGEST_PASSAGE):
            yield _TEXT, start, piece


# ---- SQLite


@contextlib.contextmanager
def _transaction(base: sqlite3.Connection) -> Iterator[None]:
    base.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        base.execute("ROLLBACK")
        raise
    base.execute("COMMIT")


def _version(base: sqlite3.Connection) -> int:
    return int(base.execute("PRAGMA user_version").fetchone()[0])


def _is_busy(error: sqlite3.Error) -> bool:
    return getattr(error, "sqlite_errorcode", 0) & 0xFF in {
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
    }


def _is_damaged(error: sqlite3.Error) -> bool:
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    return code in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_ERROR}


def _is_broken(error: sqlite3.Error) -> bool:
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    return code in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}


@contextlib.contextmanager
def _plainly() -> Iterator[None]:
    """Turn errors of the database into a sentence for the user."""
    try:
        yield
    except (sqlite3.Error, OSError) as error:
        _log.warning("the index can't be used", exc_info=True)
        busy = isinstance(error, sqlite3.Error) and _is_busy(error)
        raise LibraryError(
            "Another TubeText is busy with the search index. Try again in a moment."
            if busy
            else "The search index can't be used. This command makes a new one: "
            "tubetext search --rebuild"
        ) from error
