"""Safe file names, unique paths and writes that never overwrite.

A transcript is first written to a uniquely named ``.tmp`` file, then moved to
its final name with an operation that fails if that name exists (DECISIONS D22).
"""

import contextlib
import os
import re
import secrets
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from tubetext.core.languages import short_code
from tubetext.core.subtitles import JSON_KIND, SRT_EDGE, has_json_top, json_top, srt_notes

MAX_TITLE = 100
MAX_PATH = 239
MAX_COPIES = 999
UNKNOWN_LANGUAGE = "und"
MAX_FILE_BYTES = 50_000_000  # a bigger file is no transcript

_ILLEGAL = re.compile(r'[<>:"/\\|?*]')
_BIDI = re.compile("[‪-‮⁦-⁩‎‏﻿]")
_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{name}{digit}" for name in ("COM", "LPT") for digit in "0123456789¹²³"
}
_LANGUAGE = re.compile(r"[A-Za-z0-9-]{1,35}")
_SOURCE_ID = re.compile(r"[A-Za-z0-9_-]{11}|rec-[0-9a-f]{12}")  # a video or a recording
_SAVED_NAME = re.compile(
    r".+ \[(" + _SOURCE_ID.pattern + r")\]\.([A-Za-z0-9-]{1,35})(?: \(([0-9]{1,3})\))?"
    r"(\.clean(?: \([0-9]{1,3}\))?)?\.([a-z]{1,8})"
)
# Other programs save files with these endings under the same names: yt-dlp, for example.
_MADE_HERE = {
    "srt": re.compile(r"\A" + SRT_EDGE),
    "vtt": re.compile(r"\AWEBVTT\b[^\0]*\nFetched: .* by tubetext "),
    "json": re.compile(r'\A\s*\{[^\0]*?"kind"\s*:\s*"tubetext-transcript"'),
}
_MOST_JSON = 5_000_000  # bytes; the captions of ten hours are about 3 MB
EDGE = 16_000  # characters; what is known about a transcript is well within it
_EXTENSIONS = {"md", "txt", "srt", "vtt", "json"}


def reason(error: BaseException | None) -> str:
    """Say in the log what went wrong with a file, without its folder and its name."""
    if isinstance(error, OSError):
        code = getattr(error, "winerror", None) or error.errno
        return f"{type(error).__name__} {code}"
    return type(error).__name__ if error is not None else "refused"


class FileSafetyError(Exception):
    """A file can't be written safely. The message is safe to show to the user."""


def sanitize_title(title: str, video_id: str, limit: int = MAX_TITLE) -> str:
    """Return a title that is safe in a Windows file or folder name; never empty."""
    text = unicodedata.normalize("NFC", title)
    text = " ".join(_BIDI.sub("", text).split())
    text = "".join(char for char in text if unicodedata.category(char) not in {"Cc", "Cs", "Cn"})
    text = " ".join(_ILLEGAL.sub("", text).split())
    text = _cut(text.strip(". "), limit) or video_id
    if text.split(".")[0].strip().upper() in _RESERVED:
        text = f"_{text}"
    return text


def file_language(code: str) -> str:
    """Return the language part of a file name."""
    return short_code(code) if _LANGUAGE.fullmatch(code) else UNKNOWN_LANGUAGE


def find_saved(folder: Path, video_id: str, extension: str) -> dict[str, Path]:
    """Return the files already saved for a video, by language.

    The title is ignored, because it can change. Of several copies, the one
    with the lowest number counts, and a clean copy only if there is nothing else.
    """
    return find_all_saved(folder, extension).get(video_id, {})


@dataclass(frozen=True)
class SavedName:
    """What the name of a saved file says. A clean copy was made from another saved file."""

    video_id: str
    language: str
    copy: int
    extension: str
    is_clean_copy: bool = False


def parse_name(name: str) -> SavedName | None:
    """Read the name of a file that TubeText saved, or return None for any other name."""
    match = _SAVED_NAME.fullmatch(name)
    if match is None:
        return None
    return SavedName(
        match[1], file_language(match[2]), int(match[3] or 1), match[5], match[4] is not None
    )


def read_edge(path: Path) -> str:
    """Return the part of a saved file that says what it is.

    That is the start. For SRT it is the last cue of ours, marked with ``SRT_EDGE`` so that
    nobody's notes can be taken for it. Raises OSError or UnicodeError if it can't be read.
    """
    if path.suffix.lower() != ".srt":
        with path.open(encoding="utf-8-sig") as stream:
            start = stream.read(EDGE)
            if not start.lstrip().startswith("{") or has_json_top(start):
                return start
            if path.suffix.lower() != ".json" or path.stat().st_size > _MOST_JSON:
                return ""
            whole = start + stream.read(_MOST_JSON)
            return json_top(whole) if JSON_KIND in whole else ""
    with path.open("rb") as raw:
        raw.seek(max(path.stat().st_size - EDGE, 0))
        text = raw.read().decode("utf-8", "ignore")
    notes = srt_notes(text)
    return "\n".join([SRT_EDGE, *notes]) if notes else ""


def made_here(path: Path) -> bool:
    """Tell whether a file with a name like ours is ours. For Markdown and text the name counts."""
    pattern = _MADE_HERE.get(path.suffix.lower().removeprefix("."))
    if pattern is None:
        return True
    try:
        return pattern.search(read_edge(path)) is not None
    except (OSError, UnicodeError):
        return False


def find_all_saved(folder: Path, extension: str) -> dict[str, dict[str, Path]]:
    """Return the saved files of every video in a folder: video ID, then language."""
    found: dict[str, dict[str, tuple[tuple[bool, int], Path]]] = {}
    try:
        paths = sorted(path for path in folder.iterdir() if path.is_file())
    except OSError:
        return {}
    for path in paths:
        name = parse_name(path.name)
        if name is not None and name.extension == extension:
            files = found.setdefault(name.video_id, {})
            rank = (name.is_clean_copy, name.copy)
            better = name.language not in files or rank < files[name.language][0]
            if better and made_here(path):
                files[name.language] = (rank, path)
    return {
        video_id: {language: path for language, (_rank, path) in files.items()}
        for video_id, files in found.items()
    }


def build_path(
    folder: Path, title: str, video_id: str, language: str, extension: str, copy: int = 1
) -> Path:
    """Return the target path, inside ``folder`` and short enough for Windows."""
    if not _SOURCE_ID.fullmatch(video_id) or extension not in _EXTENSIONS:
        raise FileSafetyError("The file name could not be built safely.")
    language = file_language(language)
    number = f" ({copy})" if copy > 1 else ""
    ending = f" [{video_id}].{language}{number}.{extension}"
    root = folder.resolve()
    room = MAX_PATH - _windows_length(str(root)) - 1 - _windows_length(ending)
    safe_title = sanitize_title(title, video_id)
    while safe_title and _windows_length(safe_title) > room:
        safe_title = _cut(safe_title, len(safe_title) - 1)
    if not safe_title:
        raise FileSafetyError("The folder path is too long. Choose a folder with a shorter path.")
    path = root / f"{safe_title}{ending}"
    check_inside(path, root)
    return path


def check_inside(path: Path, folder: Path) -> None:
    """Refuse a path that is not directly inside the chosen folder."""
    root, target = folder.resolve(), path.resolve()
    if not target.is_relative_to(root) or target.parent != root:
        raise FileSafetyError("The file would be saved outside the chosen folder, so it was not.")


def check_below(folder: Path, root: Path) -> None:
    """Refuse a folder that is neither ``root`` nor somewhere inside it."""
    if not folder.resolve().is_relative_to(root.resolve()):
        raise FileSafetyError("The file would be saved outside the chosen folder, so it was not.")


def ensure_folder(folder: Path) -> Path:
    """Create the output folder if needed and return its full path."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise FileSafetyError(f"The folder can't be used: {folder}") from error
    return folder.resolve()


def check_writable(folder: Path) -> Path:
    """Create the folder if needed, and make sure that files can be made in it."""
    root = ensure_folder(folder)
    own = root / f".tubetext-{secrets.token_hex(8)}.tmp"
    try:
        with own.open("xb") as stream:
            stream.write(bytes(4096))  # an empty file would fit on a full disk
    except OSError as error:
        raise FileSafetyError(f"No files can be saved in this folder: {folder}") from error
    finally:
        with contextlib.suppress(OSError):
            own.unlink(missing_ok=True)
    return root


def write_files(
    folder: Path,
    title: str,
    video_id: str,
    languages: Sequence[str],
    extension: str,
    render: Callable[[tuple[str, ...]], Sequence[bytes]],
) -> tuple[Path, ...]:
    """Write one file per language and return the paths.

    ``render`` gets the final file names, so files can mention each other. All
    files of one video share the same copy number, e.g. ``(2)``.
    """
    root = ensure_folder(folder)
    for copy in range(1, MAX_COPIES + 1):
        paths = tuple(
            build_path(root, title, video_id, language, extension, copy) for language in languages
        )
        if any(path.exists() for path in paths):
            continue
        contents = render(tuple(path.name for path in paths))
        if _write_all(paths, contents):
            return paths
    raise FileSafetyError("There are too many copies of this transcript in the folder already.")


def write_beside(target: Path, content: bytes, *, another: bool = False) -> Path | None:
    """Write a new file next to one that is there already, whose name it is made from.

    Returns None if the name is taken; with ``another`` a number is added instead.
    """
    for copy in range(1, MAX_COPIES + 1):
        number = f" ({copy})" if copy > 1 else ""
        path = target.with_name(f"{target.stem}{number}{target.suffix}")
        if path.exists() or not _write_all([path], [content]):
            if another:
                continue
            return None
        return path
    raise FileSafetyError("There are too many copies of this transcript in the folder already.")


def write_numbered(
    folder: Path, name: str, endings: Sequence[str], suffix: str, contents: Sequence[bytes]
) -> tuple[Path, ...]:
    """Write new files that belong together, all or none, and return their paths.

    If one of the names is taken, all of them get the same number, e.g. ``(2)``. A set with
    another number of parts counts too, so that two sets never look like one.
    """
    root = ensure_folder(folder)
    room = MAX_PATH - _windows_length(str(root)) - 1 - max(map(len, endings)) - 6 - len(suffix)
    safe = sanitize_title(name, "Transcripts")
    while safe and _windows_length(safe) > room:
        safe = _cut(safe, len(safe) - 1)
    if not safe:
        raise FileSafetyError("The folder path is too long. Choose a folder with a shorter path.")
    alike = "|".join({re.sub(r"\d+", r"\\d+", re.escape(ending)) for ending in endings})
    there = "\n".join(path.name for path in root.iterdir())
    for copy in range(1, MAX_COPIES + 1):
        number = f" ({copy})" if copy > 1 else ""
        paths = [root / f"{safe}{ending}{number}{suffix}" for ending in endings]
        for path in paths:
            check_inside(path, root)
        same = rf"^{re.escape(safe)}(?:{alike}){re.escape(number + suffix)}$"
        if re.search(same, there, re.IGNORECASE | re.MULTILINE):
            continue
        if not any(path.exists() for path in paths) and _write_all(paths, contents):
            return tuple(paths)
    raise FileSafetyError("There are too many files with this name in the folder already.")


def _write_all(paths: Sequence[Path], contents: Sequence[bytes]) -> bool:
    """Write every file, or none. Return False if a name was taken meanwhile."""
    written: list[Path] = []
    try:
        for path, content in zip(paths, contents, strict=True):
            write_new(path, content)
            written.append(path)
    except FileExistsError:
        _remove(written)
        return False
    except OSError as error:
        _remove(written)
        raise FileSafetyError(
            "The file could not be saved. Check that the folder is writable and the disk has space."
        ) from error
    except BaseException:  # Ctrl+C
        _remove(written)
        raise
    return True


def write_new(path: Path, content: bytes) -> None:
    """Write a whole new file. Raise FileExistsError if the name is taken."""
    check_inside(path, path.parent)
    temporary = path.with_name(f".tubetext-{secrets.token_hex(8)}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        move_new(temporary, path)
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)


def move_new(source: Path, target: Path) -> None:
    """Move a file, failing if the target exists."""
    if os.name == "nt":
        source.rename(target)  # on Windows this refuses to overwrite
    else:
        os.link(source, target)


def _remove(paths: Sequence[Path]) -> None:
    """Remove files this module created a moment ago, after a failed group write."""
    for path in paths:
        with contextlib.suppress(OSError):
            path.unlink()


def _cut(text: str, limit: int) -> str:
    """Shorten text to ``limit`` characters, on a word boundary where possible."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    if not text[limit].isspace() and " " in head:
        head = head[: head.rindex(" ")]
    return head.rstrip(". ")


def _windows_length(text: str) -> int:
    """Return the length Windows counts: UTF-16 units, so most emoji count as two."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2
