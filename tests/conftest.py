"""Shared test helpers. No unit test may touch the network."""

import socket
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NoReturn

import pytest

from tubetext.core import config
from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.models import Segment, Track, VideoMeta

ID = "dQw4w9WgXcQ"
NOW = datetime(2026, 11, 25, 14, 3, tzinfo=timezone(timedelta(hours=5, minutes=30)))


@pytest.fixture(autouse=True)
def no_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make any real connection fail loudly, except in network tests."""
    if request.node.get_closest_marker("network"):
        return

    def refuse(*_args: object, **_kwargs: object) -> NoReturn:
        raise AssertionError("a unit test tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture(autouse=True)
def own_state(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep every test away from the real settings folder. Returns the folder used instead."""
    folder = tmp_path_factory.mktemp("state")
    monkeypatch.setattr(config, "config_path", lambda: folder / "config.json")
    monkeypatch.setattr(config, "log_path", lambda: folder / "log" / "tubetext.log")
    return folder


def segments(*texts: str) -> tuple[Segment, ...]:
    """Return segments ten seconds apart."""
    return tuple(Segment(index * 10.0, text) for index, text in enumerate(texts))


def make_track(
    language: str,
    name: str,
    *,
    generated: bool = False,
    text: str | None = None,
    error: ErrorKind | None = None,
    english: str | ErrorKind | None = None,
) -> Track:
    """Return a fake track. ``english`` is the translated text or the error it raises."""

    def fetch() -> tuple[Segment, ...]:
        if error is not None:
            raise FetchError(error)
        return segments(text or f"{language} text")

    def fetch_english() -> tuple[Segment, ...]:
        if isinstance(english, ErrorKind):
            raise FetchError(english)
        return segments(english or "")

    return Track(language, name, generated, fetch, fetch_english if english else None)


class FakeEngine:
    """An engine with fixed answers that counts its calls."""

    def __init__(
        self, tracks: Sequence[Track] = (), error: ErrorKind | None = None, name: str = "fake"
    ) -> None:
        self.name = name
        self.tracks = tuple(tracks)
        self.error = error
        self.calls: list[str] = []

    def list_tracks(self, video_id: str) -> tuple[Track, ...]:
        self.calls.append(video_id)
        if self.error is not None:
            raise FetchError(self.error)
        return self.tracks


def make_meta(video_id: str = ID) -> VideoMeta:
    """Return complete details of a made-up video."""
    return VideoMeta(
        video_id=video_id,
        title="How Transformers Work",
        channel="Some Channel",
        channel_url="https://www.youtube.com/@somechannel",
        upload_date="2026-03-14",
        duration=1122,
    )
