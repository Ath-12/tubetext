"""Choose the real YouTube services, or the offline demo for trying the window.

Set the environment variable ``TUBETEXT_FAKE_ENGINE=1`` to use made-up videos
instead of YouTube. It is for demos and testing only and is off by default.
"""

import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from tubetext.core import config, doctor
from tubetext.core.config import Settings
from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.models import Chapter, ListedVideo, Playlist, Segment, Track, VideoMeta
from tubetext.core.network import YouTubeSession
from tubetext.core.pipeline import BatchOptions, Services, default_services
from tubetext.core.speech import Progress, Recognizer, Speech, Whisper
from tubetext.core.speech_models import MODELS, StoppedError, model_folder

FAKE_ENGINE_VARIABLE = "TUBETEXT_FAKE_ENGINE"
DEMO_SECONDS = 1.0
DEMO_FOLDER = "_demo"


def demo_enabled() -> bool:
    """Whether the made-up demo videos are used instead of YouTube."""
    return os.environ.get(FAKE_ENGINE_VARIABLE) == "1"


def output_folder(folder: Path, demo: bool) -> Path:
    """Return where files go. Demo files only ever go to a ``_demo`` subfolder."""
    return folder / DEMO_FOLDER if demo else folder


def state_folder(demo: bool) -> Path:
    """Return where TubeText remembers things. The demo keeps its own memory."""
    return config.state_folder() / DEMO_FOLDER if demo else config.state_folder()


def doctor_place(folder: Path, demo: bool, chosen: Path | None = None) -> doctor.Place:
    """Return what the doctor looks at. ``folder`` is where files go, ``chosen`` another one."""
    problem = ""
    try:
        config.read_settings(config.config_path())
    except config.SettingsError as error:
        path = config.config_path()
        problem = str(error).replace(str(path), doctor.plain(path))
    return doctor.Place(folder, state_folder(demo), config.log_path(), problem, chosen)


def ask_youtube(demo: bool) -> doctor.Check:
    """Send one request to YouTube to see whether it answers. The demo sends nothing."""
    if demo:
        return doctor.Check("YouTube", doctor.State.NOTE, "Demo mode: nothing was sent.")
    session = YouTubeSession()
    try:
        return doctor.ask_youtube(session, state_folder(demo))
    finally:
        session.close()


def saved_options(settings: Settings, demo: bool) -> BatchOptions:
    """Return how to save, from the settings alone."""
    return BatchOptions(
        folder=output_folder(Path(settings.default_folder), demo),
        file_format=settings.format,
        timestamps=settings.timestamps,
        save_english=settings.save_english,
        paragraph_seconds=settings.paragraph_seconds,
        delay_seconds=settings.delay_seconds,
        style=settings.text_style,
        side_by_side=settings.side_by_side,
    )


def make_services(settings: Settings) -> Services:
    """Return the services to use for one batch."""
    if demo_enabled():
        return demo_services()
    return default_services(settings)


def make_recognizer(settings: Settings) -> Recognizer:
    """Return speech recognition with the model from the settings, which must be there."""
    if demo_enabled():
        return DemoRecognizer()
    model = MODELS[settings.speech_model]
    return Whisper(model_folder(config.speech_model_folder(settings), model), model.name)


class DemoRecognizer:
    """Hears the same made-up words in every file."""

    name = "demo"

    def __init__(self, seconds: float = DEMO_SECONDS) -> None:
        """Take ``seconds`` for a recording."""
        self._seconds = seconds

    def recognize(
        self, path: Path, language: str | None, progress: Progress, stop: threading.Event
    ) -> Speech:
        """Return made-up words. The file is not looked at."""
        lines = _lines("These made-up words stand for the recording")
        for line in lines:
            if stop.wait(self._seconds / len(lines)):
                raise StoppedError
            progress(line.start + 6, 72)
        return Speech(language or "en", lines, 72)


def demo_services(seconds: float = DEMO_SECONDS) -> Services:
    """Return services with made-up videos. Nothing is sent over the network."""
    return Services(
        metadata=_demo_meta,
        engines=(_DemoEngine(seconds),),
        now=lambda: datetime.now().astimezone(),
        playlist=_demo_playlist,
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
        chapters=(Chapter(0, "First chapter"), Chapter(36, "Second chapter")),
    )


def _demo_playlist(playlist_id: str) -> Playlist:
    """Return a made-up playlist. Digits at the end of its ID say how long it is."""
    digits = re.search(r"(\d{1,3})$", playlist_id)
    count = min(int(digits[1]), 999) if digits else 9
    if count == 0:
        raise FetchError(ErrorKind.EMPTY_PLAYLIST)
    problems = {3: ErrorKind.PRIVATE, 6: ErrorKind.LIVE}
    videos = tuple(
        ListedVideo(
            f"demovideo{number:02}" if number < 100 else f"demovid{number:04}",
            f"Demo video {number}: नमूना",
            number + 1,
            72,
            problems.get(number),
        )
        for number in range(count)
    )
    return Playlist(playlist_id, "Demo playlist: हिंदी & English", videos, "TubeText demo", count)
