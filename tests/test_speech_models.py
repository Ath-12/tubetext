"""Tests for downloading speech models. Nothing is downloaded: Hugging Face is made up."""

import contextlib
import hashlib
import threading
from collections import namedtuple
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import requests

from tubetext.core import speech_models
from tubetext.core.errors import FetchError
from tubetext.core.locks import file_lock
from tubetext.core.speech_models import (
    MODELS,
    ModelFile,
    ModelSession,
    SpeechError,
    SpeechModel,
    StoppedError,
    download,
    is_there,
    megabytes,
    model_folder,
)

BIG = bytes(range(256)) * 20
SMALL = b'{"a": 1}'
GIT_HASH = hashlib.sha1(b"blob 8\0" + SMALL, usedforsecurity=False).hexdigest()
MODEL = SpeechModel(
    "test",
    "",
    "somebody/model",
    "abc123",
    (
        ModelFile("config.json", len(SMALL), GIT_HASH),
        ModelFile("model.bin", len(BIG), hashlib.sha256(BIG).hexdigest()),
    ),
)
Disk = namedtuple("Disk", "total used free")


class Answer:
    """One answer of the made-up server."""

    def __init__(self, content: bytes, status: int) -> None:
        self.content, self.status_code = content, status

    def __enter__(self) -> "Answer":
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def iter_content(self, _size: int) -> Any:  # noqa: ANN401
        for start in range(0, len(self.content), 1000):
            yield self.content[start : start + 1000]


class Server:
    """Hugging Face, made up. ``cut`` ends every answer early."""

    def __init__(self) -> None:
        self.files = {"config.json": SMALL, "model.bin": BIG}
        self.asked: list[tuple[str, str | None]] = []
        self.cut: int | None = None
        self.ranges = True

    def get(self, url: str, *, headers: dict[str, str], stream: bool) -> Answer:
        assert stream
        assert url.startswith("https://huggingface.co/somebody/model/resolve/abc123/")
        name, place = url.rsplit("/", 1)[1], headers.get("Range")
        self.asked.append((name, place))
        content, status = self.files[name], 200
        if place and self.ranges:
            content, status = content[int(place[6:-1]) :], 206
        return Answer(content[: self.cut], status)


@pytest.fixture
def server() -> Server:
    return Server()


def get(root: Path, server: Server, stop: threading.Event | None = None) -> list[tuple[int, int]]:
    seen: list[tuple[int, int]] = []
    download(root, MODEL, server, lambda *now: seen.append(now), stop or threading.Event())  # type: ignore[arg-type]
    return seen


def test_a_download(tmp_path: Path, server: Server) -> None:
    root = tmp_path / "models"
    assert not is_there(root, MODEL)
    seen = get(root, server)
    assert is_there(root, MODEL)
    assert (model_folder(root, MODEL) / "model.bin").read_bytes() == BIG
    assert seen[-1] == (MODEL.size, MODEL.size)
    assert seen == sorted(seen)
    get(root, server)
    assert len(server.asked) == 2  # nothing is loaded twice


def test_going_on_after_a_break(tmp_path: Path, server: Server) -> None:
    server.cut = 2000
    with pytest.raises(SpeechError, match="goes on where it stopped"):
        get(tmp_path, server)
    assert not is_there(tmp_path, MODEL)
    server.cut = None
    get(tmp_path, server)
    assert server.asked[-1] == ("model.bin", "bytes=2000-")
    assert is_there(tmp_path, MODEL)


def test_a_server_that_starts_from_the_beginning(tmp_path: Path, server: Server) -> None:
    server.cut = 2000
    with pytest.raises(SpeechError):
        get(tmp_path, server)
    server.cut, server.ranges = None, False
    get(tmp_path, server)
    assert is_there(tmp_path, MODEL)


@pytest.mark.parametrize("name", ["config.json", "model.bin"])
def test_a_file_that_is_not_the_expected_one(tmp_path: Path, server: Server, name: str) -> None:
    server.files[name] = b"!" + server.files[name][1:]
    with pytest.raises(SpeechError, match="not the expected one"):
        get(tmp_path, server)
    folder = model_folder(tmp_path, MODEL)
    assert not (folder / name).exists()
    assert not (folder / f"{name}.tubetext-part").exists()


def test_a_file_that_is_too_long(tmp_path: Path, server: Server) -> None:
    server.files["model.bin"] = BIG * 50
    with pytest.raises(SpeechError):
        get(tmp_path, server)
    assert (model_folder(tmp_path, MODEL) / "model.bin.tubetext-part").stat().st_size < 2 * len(BIG)
    server.files["model.bin"] = BIG
    get(tmp_path, server)  # what was too long doesn't stand in the way
    assert is_there(tmp_path, MODEL)


def test_stopping_keeps_what_is_there(tmp_path: Path, server: Server) -> None:
    stop = threading.Event()

    def after_a_while(done: int, _whole: int) -> None:
        if done > 3000:
            stop.set()

    with pytest.raises(StoppedError):
        download(tmp_path, MODEL, server, after_a_while, stop)  # type: ignore[arg-type]
    assert (model_folder(tmp_path, MODEL) / "model.bin.tubetext-part").stat().st_size >= 2000


def test_problems_are_told_plainly(
    tmp_path: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        file_lock(model_folder(tmp_path, MODEL) / "download.lock"),
        pytest.raises(SpeechError, match="Another TubeText"),
    ):
        get(tmp_path, server)
    monkeypatch.setattr(speech_models.shutil, "disk_usage", lambda _path: Disk(9, 9, 1000))
    with pytest.raises(SpeechError, match="enough space"):
        get(tmp_path, server)
    (tmp_path / "file").write_text("x")
    with pytest.raises(SpeechError, match="can't be used"):
        get(tmp_path / "file", server)
    assert server.asked == []


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://huggingface.co/x", True),
        ("https://us.aws.cdn.hf.co/x", True),
        ("https://cdn-lfs.huggingface.co/x", True),
        ("http://huggingface.co/x", False),
        ("http://us.aws.cdn.hf.co/x", False),
        ("https://user@us.cdn.hf.co/x", False),
        ("https://nothf.co/x", False),
        ("https://evil.example/hf.co", False),
        ("https://hf.co.evil.example/x", False),
        ("https://www.youtube.com/x", False),
    ],
)
def test_where_a_model_may_come_from(
    url: str, allowed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []
    monkeypatch.setattr(
        requests.Session, "send", lambda _self, request, **_: sent.append(request.url)
    )
    session = ModelSession()
    assert session.trust_env is False
    request = requests.Request("GET", url).prepare()
    if allowed:
        session.send(request)
        assert sent == [url]
    else:
        with pytest.raises(FetchError):
            session.send(request)
        assert sent == []


def test_the_list_of_models() -> None:
    for name, model in MODELS.items():
        assert name == model.name
        assert len(model.revision) == 40  # a fixed version, not "main"
        assert {"model.bin", "config.json", "tokenizer.json"} <= {file.name for file in model.files}
        for file in model.files:
            assert len(file.checksum) == (64 if file.name == "model.bin" else 40)
    assert [megabytes(model.size) for model in MODELS.values()] == [
        "148 MB",
        "486 MB",
        "1.5 GB",
        "1.6 GB",
    ]


@pytest.mark.parametrize("name", ["config.json", "model.bin"])
def test_files_of_the_user_are_never_replaced(tmp_path: Path, server: Server, name: str) -> None:
    folder = model_folder(tmp_path, MODEL)
    folder.mkdir()
    for number, content in enumerate((b"mine", bytes(len(server.files[name])))):
        (folder / name).write_bytes(content)
        (folder / f"{name}.part").write_bytes(b"also mine")
        with pytest.raises(SpeechError, match="another file with the name"):
            get(tmp_path, server)
        assert (folder / name).read_bytes() == content, number
        assert (folder / f"{name}.part").read_bytes() == b"also mine"
        assert not is_there(tmp_path, MODEL)
    assert server.asked == []


def test_a_model_that_was_copied_is_checked_first(tmp_path: Path, server: Server) -> None:
    folder = model_folder(tmp_path, MODEL)
    folder.mkdir()
    for name, content in server.files.items():
        (folder / name).write_bytes(content)
    assert not is_there(tmp_path, MODEL)
    get(tmp_path, server)
    assert is_there(tmp_path, MODEL)
    assert server.asked == []  # only checked


def test_another_program_was_faster(
    tmp_path: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What is missing is looked up only when no other TubeText is loading the same."""
    real = speech_models.file_lock

    @contextlib.contextmanager
    def late(path: Path) -> Iterator[bool]:
        monkeypatch.setattr(speech_models, "file_lock", real)
        get(tmp_path, server)
        with real(path) as free:
            yield free

    monkeypatch.setattr(speech_models, "file_lock", late)
    get(tmp_path, server)
    assert len(server.asked) == 2
