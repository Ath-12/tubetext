"""The files that speech recognition needs, and downloading them once.

Nothing here starts by itself: the user is told the size and the place first, and agrees.
Every file belongs to a fixed revision and is checked against the SHA-256 or Git hash below, so
it doesn't matter which server of Hugging Face delivers it.
"""

import contextlib
import hashlib
import logging
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

from tubetext.core.errors import FetchError
from tubetext.core.files import FileSafetyError, check_inside, ensure_folder, move_new
from tubetext.core.locks import file_lock
from tubetext.core.network import LockedSession

_log = logging.getLogger("tubetext.speech")
HOST = "huggingface.co"
FILE_HOSTS = (".hf.co", ".huggingface.co")  # their servers for big files differ by region
CHECKED = "checked-by-tubetext.txt"  # holds the revision; written when all files are right
_BLOCK = 1 << 20
_SPARE = 200_000_000  # bytes that stay free on the drive

# (bytes loaded, bytes in all)
DownloadProgress = Callable[[int, int], None]


class SpeechError(Exception):
    """Something about speech recognition doesn't work. The message is for the user."""


class StoppedError(Exception):
    """The user stopped it."""


@dataclass(frozen=True)
class ModelFile:
    """One file. ``checksum`` is a SHA-256 (64 digits) or the hash Git gives a file (40)."""

    name: str
    size: int
    checksum: str


@dataclass(frozen=True)
class SpeechModel:
    """A Whisper model in the form that faster-whisper reads."""

    name: str
    about: str
    repository: str
    revision: str
    files: tuple[ModelFile, ...]

    @property
    def size(self) -> int:
        """How many bytes have to be downloaded."""
        return sum(file.size for file in self.files)


_TOKENS = ModelFile("tokenizer.json", 2203239, "7818adb6de9fa3064d3ff81226fdd675be1f6344")
_WORDS = ModelFile("vocabulary.txt", 459861, "c9074644d9d1205686f16d411564729461324b75")

MODELS = {
    model.name: model
    for model in (
        SpeechModel(
            "base",
            "fast, many mistakes",
            "Systran/faster-whisper-base",
            "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
            (
                ModelFile("config.json", 2309, "867cf1a0fece1394e01d55e287ba2f09a577c046"),
                _TOKENS,
                _WORDS,
                ModelFile(
                    "model.bin",
                    145217532,
                    "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9",
                ),
            ),
        ),
        SpeechModel(
            "small",
            "a good start",
            "Systran/faster-whisper-small",
            "536b0662742c02347bc0e980a01041f333bce120",
            (
                ModelFile("config.json", 2370, "e5047537059bd8f182d9ca64c470201585015187"),
                _TOKENS,
                _WORDS,
                ModelFile(
                    "model.bin",
                    483546902,
                    "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671",
                ),
            ),
        ),
        SpeechModel(
            "medium",
            "better, slow",
            "Systran/faster-whisper-medium",
            "08e178d48790749d25932bbc082711ddcfdfbc4f",
            (
                ModelFile("config.json", 2257, "242aa06a480a7b5509375c645097e87af5136774"),
                _TOKENS,
                _WORDS,
                ModelFile(
                    "model.bin",
                    1527906378,
                    "9b45e1009dcc4ab601eff815b61d80e60ce3fd8c74c1a14f4a282258286b51ae",
                ),
            ),
        ),
        SpeechModel(
            "turbo",
            "the best here, faster than medium",
            "dropbox-dash/faster-whisper-large-v3-turbo",
            "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",
            (
                ModelFile("config.json", 2263, "0351d1d6870005e865747b781b5d7c23ea0459cd"),
                ModelFile(
                    "preprocessor_config.json", 340, "931c77a740890c46365c7ae0c9d350ba3cca908f"
                ),
                ModelFile("tokenizer.json", 2710337, "17456db595adc78a973f97d69d8cb50bc87c0b1c"),
                ModelFile("vocabulary.json", 1068114, "0adcd01e7c237205d593b707e66dd5d7bc785d2d"),
                ModelFile(
                    "model.bin",
                    1617884929,
                    "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da",
                ),
            ),
        ),
    )
}
DEFAULT_MODEL = "small"


class ModelSession(LockedSession):
    """A session that only talks to Hugging Face."""

    def __init__(self) -> None:
        """Create the session."""
        super().__init__(frozenset({HOST}))

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:  # noqa: ANN401
        """Big files come from other servers of theirs, always over HTTPS."""
        host = (urlsplit(request.url or "").hostname or "").lower()
        if host.endswith(FILE_HOSTS):
            self.allowed_hosts = frozenset({HOST, host})
        return super().send(request, **kwargs)


def model_folder(root: Path, model: SpeechModel) -> Path:
    """Return the folder of one model. ``root`` is where the user wants all of them."""
    return root / f"whisper-{model.name}"


def is_there(root: Path, model: SpeechModel) -> bool:
    """Tell whether all files of a model are there and were checked."""
    folder = model_folder(root, model)
    try:
        if (folder / CHECKED).read_text("utf-8") != model.revision:
            return False
        return all((folder / file.name).stat().st_size == file.size for file in model.files)
    except (OSError, ValueError):
        return False


def download(
    root: Path,
    model: SpeechModel,
    session: requests.Session,
    progress: DownloadProgress,
    stop: threading.Event,
) -> Path:
    """Get the files of a model that are missing, and return the folder.

    What was loaded before a break is used. Raises SpeechError or StoppedError.
    """
    try:
        folder = ensure_folder(model_folder(root, model))
        with file_lock(folder / "download.lock") as free:
            if not free:
                raise SpeechError("Another TubeText is downloading this speech model just now.")
            missing = [file for file in model.files if not _has(folder / file.name, file, stop)]
            needed = sum(file.size - _size(_part(folder, file)) for file in missing)
            if shutil.disk_usage(folder).free < needed + _SPARE:
                raise SpeechError(
                    f"There isn't enough space for the speech model in {folder}. "
                    f"It needs {megabytes(needed + _SPARE)}. Choose another place."
                )
            done = model.size - sum(file.size for file in missing)
            for file in missing:
                _get(folder, model, file, session, partial(_tell, progress, done, model.size), stop)
                done += file.size
            check_inside(folder / CHECKED, folder)
            (folder / CHECKED).write_text(model.revision, "utf-8")
    except FileSafetyError as error:
        raise SpeechError(str(error)) from error
    except OSError as error:  # requests' errors are OSErrors too
        _log.warning("the speech model can't be downloaded", exc_info=True)
        raise SpeechError(
            "The speech model could not be downloaded completely. Check your internet connection "
            "and the free space, and try again: it goes on where it stopped."
        ) from error
    except FetchError as error:
        _log.warning("the speech model can't be downloaded", exc_info=True)
        raise SpeechError("Hugging Face sent the download to an unknown address.") from error
    return folder


def _tell(progress: DownloadProgress, before: int, whole: int, now: int) -> None:
    progress(before + now, whole)


def _get(
    folder: Path,
    model: SpeechModel,
    file: ModelFile,
    session: requests.Session,
    progress: Callable[[int], None],
    stop: threading.Event,
) -> None:
    part, target = _part(folder, file), folder / file.name
    check_inside(part, folder)
    if _size(part) > file.size:
        part.unlink()
    address = f"https://{HOST}/{model.repository}/resolve/{model.revision}/{file.name}"
    before = _size(part)
    if before < file.size:
        headers = {"Accept-Encoding": "identity"}
        if before:
            headers["Range"] = f"bytes={before}-"
        with session.get(address, headers=headers, stream=True) as answer:
            answer.raise_for_status()
            goes_on = before and answer.status_code == requests.codes.partial_content
            with part.open("ab" if goes_on else "wb") as output:
                for block in answer.iter_content(_BLOCK):
                    if stop.is_set():
                        raise StoppedError
                    output.write(block)
                    if output.tell() > file.size:
                        break
                    progress(output.tell())
    if _size(part) != file.size:
        raise OSError(f"{file.name}: {_size(part)} of {file.size} bytes")
    if _checksum(part, file, stop) != file.checksum:
        part.unlink()
        raise SpeechError(
            f"The downloaded file {file.name} is not the expected one, so it was deleted. "
            "Try again. If it happens again, please report it."
        )
    move_new(part, target)
    part.unlink(missing_ok=True)


def _part(folder: Path, file: ModelFile) -> Path:
    return folder / f"{file.name}.tubetext-part"


def _size(path: Path) -> int:
    with contextlib.suppress(OSError):
        return path.stat().st_size
    return 0


def _has(path: Path, file: ModelFile, stop: threading.Event) -> bool:
    """Tell whether a file is there and is the right one. Another file is never replaced."""
    if not path.exists():
        return False
    if _size(path) != file.size or _checksum(path, file, stop) != file.checksum:
        raise SpeechError(
            f"The folder {path.parent} has another file with the name {path.name}. It was left "
            "as it is. Choose another place for the models, or delete that folder if you don't "
            "need it."
        )
    return True


def _checksum(path: Path, file: ModelFile, stop: threading.Event) -> str:
    if len(file.checksum) == 64:
        digest = hashlib.sha256()
    else:  # what Git calls a "blob"; small text files only
        digest = hashlib.sha1(f"blob {file.size}\0".encode(), usedforsecurity=False)
    with path.open("rb") as stream:
        while block := stream.read(_BLOCK):
            if stop.is_set():
                raise StoppedError
            digest.update(block)
    return digest.hexdigest()


def megabytes(size: int) -> str:
    """Return a size the way people write it: ``484 MB`` or ``1.5 GB``."""
    return f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{max(round(size / 1e6), 1)} MB"
