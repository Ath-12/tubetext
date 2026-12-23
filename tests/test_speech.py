"""Tests for speech recognition. The model is made up; the decoder and the detection are real.

Without the optional part, the tests that need it are skipped.
"""

import math
import struct
import threading
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tubetext.core import speech
from tubetext.core.speech import LANGUAGES, RATE, Whisper, language_code, read_sound
from tubetext.core.speech_models import SpeechError, StoppedError


def write_wav(path: Path, seconds: float, *, rate: int = 8000, quiet: bool = False) -> Path:
    """Write a tone, or silence, in two channels."""
    loud = 0 if quiet else 9000
    frames = b"".join(
        struct.pack("<hh", *[int(loud * math.sin(n * 440 * 2 * math.pi / rate))] * 2)
        for n in range(int(seconds * rate))
    )
    with wave.open(str(path), "wb") as file:
        file.setnchannels(2)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes(frames)
    return path


def sound(path: Path) -> list[Any]:
    with path.open("rb") as file:
        return list(read_sound(file, threading.Event()))


class FakeModel:
    """Hears two lines in every part."""

    def __init__(self) -> None:
        self.asked: list[str | None] = []

    def transcribe(self, heard: Any, *, language: str | None, **_: object) -> Any:  # noqa: ANN401
        self.asked.append(language)
        length = len(heard) / RATE
        lines = (
            SimpleNamespace(start=0.0, end=length / 2, text=" First. "),
            SimpleNamespace(start=length / 2, end=length, text="  "),
            SimpleNamespace(start=length / 2, end=length + 9, text="Second."),
        )
        return iter(lines), SimpleNamespace(language=language or "hi")


@pytest.fixture
def whisper(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Whisper, FakeModel]:
    model = FakeModel()
    monkeypatch.setattr(Whisper, "_load", lambda _self: model)
    monkeypatch.setattr(Whisper, "_has_speech", lambda _self, _sound: True)
    return Whisper(tmp_path, "small"), model


def test_languages() -> None:
    assert len(LANGUAGES) == 100
    assert [language_code(text) for text in ("hi", " Hindi", "HAITIAN creole", "xx", "")] == [
        "hi",
        "hi",
        "ht",
        None,
        None,
    ]


def test_a_sound_file_becomes_numbers(tmp_path: Path) -> None:
    pytest.importorskip("av")
    ((heard, whole),) = sound(write_wav(tmp_path / "a.wav", 2))
    assert len(heard) == pytest.approx(2 * RATE, abs=400)
    assert whole == pytest.approx(2, abs=0.05)
    assert 0.2 < float(abs(heard).max()) < 0.4  # from 16 bits to numbers up to 1


@pytest.mark.parametrize(
    ("file_format", "codec"), [("ipod", "aac"), ("mp4", "aac"), ("mp3", "mp3"), ("webm", "libopus")]
)
def test_usual_formats(tmp_path: Path, file_format: str, codec: str) -> None:
    av, numpy = pytest.importorskip("av"), pytest.importorskip("numpy")
    path = tmp_path / "recording"
    tone = (9000 * numpy.sin(numpy.arange(2 * 48000) / 20)).astype("int16").reshape(1, -1)
    frame = av.AudioFrame.from_ndarray(tone, format="s16", layout="mono")
    frame.rate = 48000
    with av.open(str(path), "w", format=file_format) as container:
        stream = container.add_stream(codec, rate=48000, layout="mono")
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            container.mux(packet)
    ((heard, whole),) = sound(path)
    assert len(heard) / RATE == pytest.approx(2, abs=0.1)
    assert whole == pytest.approx(2, abs=0.1)
    assert heard.max() > 0.1


def test_a_long_recording_is_cut_where_it_is_quiet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("av")
    monkeypatch.setattr(speech, "PART_SECONDS", 4)
    monkeypatch.setattr(speech, "_CUT_WITHIN", 2)
    path = tmp_path / "a.wav"
    write_wav(path, 3)
    loud = path.read_bytes()[44:]
    with wave.open(str(path), "wb") as file:
        file.setparams((2, 2, 8000, 0, "NONE", ""))
        file.writeframes(loud + bytes(8000 * 4 // 2) + loud + loud)  # quiet from 3.0 to 3.5
    parts = [heard for heard, _whole in sound(path)]
    assert 3.0 < len(parts[0]) / RATE < 3.5
    assert sum(map(len, parts)) == pytest.approx(9.5 * RATE, abs=400)
    assert all(len(part) <= 4.1 * RATE for part in parts)


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"just words",
        b"---\ntitle: x\n---\n",
        b"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nother.wav\n#EXT-X-ENDLIST\n",
        b"#EXTM3U\n#EXTINF:1,\nhttp://127.0.0.1:9/a.ts\n",
        b"ffconcat version 1.0\nfile other.wav\n",
        b"v=0\no=- 0 0 IN IP4 127.0.0.1\ns=x\nm=audio 9 RTP/AVP 0\n",
    ],
)
def test_files_that_are_no_sound(tmp_path: Path, content: bytes) -> None:
    """A playlist must not make the decoder open another file or address."""
    pytest.importorskip("av")
    write_wav(tmp_path / "other.wav", 1)
    path = tmp_path / "a.mp3"
    path.write_bytes(content)
    with pytest.raises(SpeechError, match="not a sound or video file"):
        sound(path)


def test_a_damaged_file_gives_what_can_be_read(tmp_path: Path) -> None:
    pytest.importorskip("av")
    path = write_wav(tmp_path / "a.wav", 2)
    path.write_bytes(path.read_bytes()[: 44 + 8000 * 4])
    assert sum(len(part) for part, _ in sound(path)) == pytest.approx(RATE, abs=400)


def test_times_go_on_in_the_next_part(
    whisper: tuple[Whisper, FakeModel], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recognizer, model = whisper
    parts = [([0] * RATE * 10, 25.0), ([0] * RATE * 15, 25.0)]
    monkeypatch.setattr(speech, "read_sound", lambda _file, _stop: iter(parts))
    path = tmp_path / "a.mp3"
    path.write_bytes(b"x")
    seen: list[tuple[float, float | None]] = []
    said = recognizer.recognize(path, None, lambda *now: seen.append(now), threading.Event())
    assert [(line.start, line.text) for line in said.segments] == [
        (0, "First."),
        (5, "Second."),
        (10, "First."),
        (17.5, "Second."),
    ]
    assert (said.language, said.duration) == ("hi", 25)
    assert model.asked == [None, "hi"]  # found out once, for all parts
    assert seen[-1] == (25, 25)
    assert seen == sorted(seen)


def test_a_part_without_speech_decides_nothing(
    whisper: tuple[Whisper, FakeModel], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recognizer, model = whisper
    monkeypatch.setattr(Whisper, "_has_speech", lambda _self, heard: len(heard) > RATE)
    parts = [([0] * RATE, 3.0), ([0] * RATE * 2, 3.0)]
    monkeypatch.setattr(speech, "read_sound", lambda _file, _stop: iter(parts))
    (tmp_path / "a").write_bytes(b"x")
    said = recognizer.recognize(tmp_path / "a", "ta", lambda *_: None, threading.Event())
    assert model.asked == ["ta"]
    assert said.segments[0].start == 1


def test_real_detection_finds_nothing_in_silence(tmp_path: Path) -> None:
    pytest.importorskip("faster_whisper")
    path = write_wav(tmp_path / "a.wav", 3, quiet=True)
    said = Whisper(tmp_path, "small").recognize(path, None, lambda *_: None, threading.Event())
    assert (said.segments, said.duration) == ((), pytest.approx(3, abs=0.05))


def test_stopping(whisper: tuple[Whisper, FakeModel], tmp_path: Path) -> None:
    pytest.importorskip("av")
    path, stop = write_wav(tmp_path / "a.wav", 1), threading.Event()
    with pytest.raises(StoppedError):
        whisper[0].recognize(path, None, lambda *_: stop.set(), stop)
    with pytest.raises(StoppedError):
        whisper[0].recognize(path, None, lambda *_: None, stop)


def test_a_model_that_cannot_be_loaded(tmp_path: Path) -> None:
    pytest.importorskip("faster_whisper")
    (tmp_path / "model.bin").write_bytes(b"nonsense")
    with pytest.raises(SpeechError, match="download it again"):
        Whisper(tmp_path, "small")._load()


def test_without_the_optional_part(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setitem(__import__("sys").modules, "av", None)
    path = write_wav(tmp_path / "a.wav", 1)
    with pytest.raises(SpeechError, match=r"tubetext\[speech\]"):
        sound(path)
