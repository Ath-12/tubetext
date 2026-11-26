"""Choose the real YouTube services, or the offline demo for trying the window.

Set the environment variable ``TUBETEXT_FAKE_ENGINE=1`` to use made-up videos
instead of YouTube. It is for demos and testing only and is off by default.
"""

import os
import time
from datetime import datetime
from pathlib import Path

from tubetext.core.config import Settings
from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.models import Segment, Track, VideoMeta
from tubetext.core.pipeline import Services, default_services

FAKE_ENGINE_VARIABLE = "TUBETEXT_FAKE_ENGINE"
DEMO_SECONDS = 1.0
DEMO_FOLDER = "_demo"


def demo_enabled() -> bool:
    """Whether the made-up demo videos are used instead of YouTube."""
    return os.environ.get(FAKE_ENGINE_VARIABLE) == "1"


def output_folder(folder: Path, demo: bool) -> Path:
    """Return where files go. Demo files only ever go to a ``_demo`` subfolder."""
    return folder / DEMO_FOLDER if demo else folder


def make_services(settings: Settings) -> Services:
    """Return the services to use for one batch."""
    if demo_enabled():
        return demo_services()
    return default_services(settings)


def demo_services(seconds: float = DEMO_SECONDS) -> Services:
    """Return services with made-up videos. Nothing is sent over the network."""
    return Services(
        metadata=_demo_meta,
        engines=(_DemoEngine(seconds),),
        now=lambda: datetime.now().astimezone(),
    )


class _DemoEngine:
    """Every video ID decides its own made-up result, so a demo can be repeated."""

    name = "demo"

    def __init__(self, seconds: float) -> None:
        self._seconds = seconds

    def list_tracks(self, video_id: str) -> tuple[Track, ...]:
        time.sleep(self._seconds)
        kind = sum(map(ord, video_id)) % 4
        if kind == 3:
            raise FetchError(ErrorKind.NO_CAPTIONS)
        if kind == 0:
            return (_track("en", "English", "This is a made-up English sentence"),)
        english = _lines("This made-up text stands for the English translation")
        return (
            _track("hi", "Hindi", "यह एक बनाया हुआ हिंदी वाक्य है", english if kind == 1 else None),
        )


def _track(
    language: str, name: str, text: str, english: tuple[Segment, ...] | None = None
) -> Track:
    lines = _lines(text)
    return Track(language, name, True, lambda: lines, (lambda: english) if english else None)


def _lines(text: str) -> tuple[Segment, ...]:
    return tuple(Segment(second * 6.0, f"{text}, number {second + 1}.") for second in range(12))


def _demo_meta(video_id: str) -> VideoMeta:
    return VideoMeta(
        video_id=video_id,
        title=f"Demo video {video_id}",
        channel="TubeText demo",
        upload_date="2026-01-01",
        duration=72,
    )
