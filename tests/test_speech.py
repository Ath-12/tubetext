"""Tests for speech recognition. The model is made up; the decoder and the detection are real.

Without the optional part, the tests that need it are skipped.
"""

import math
import random
import re
import struct
import threading
import wave
from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tubetext.core import speech
from tubetext.core.speech import DAMAGED, LANGUAGES, RATE, Part, Whisper, language_code, read_sound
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


def sound(path: Path, notes: list[str] | None = None) -> list[Part]:
    with path.open("rb") as file:
        return list(read_sound(file, threading.Event(), [] if notes is None else notes))


def encode(
    path: Path, file_format: str, codec: str, *tracks: list[tuple[int, int]], rate: int = 48000
) -> Path:
    """Write tracks with a tone from one second to another, each with silence of its own around."""
    av, numpy = pytest.importorskip("av"), pytest.importorskip("numpy")
    with av.open(str(path), "w", format=file_format) as container:
        streams = [container.add_stream(codec, rate=rate, layout="mono") for _ in tracks]
        for stream, spans in zip(streams, tracks, strict=True):
            for start, end in spans:
                tone = 9000 * numpy.sin(numpy.arange((end - start) * rate) / 20)
                frame = av.AudioFrame.from_ndarray(
                    tone.astype("int16").reshape(1, -1), format="s16", layout="mono"
                )
                frame.rate, frame.pts = rate, start * rate
                frame.time_base = Fraction(1, rate)
                for piece in av.AudioResampler(
                    format=stream.codec_context.format,
                    layout="mono",
                    rate=rate,
                    frame_size=stream.codec_context.frame_size,
                ).resample(frame):
                    container.mux(stream.encode(piece))
            container.mux(stream.encode(None))
    return path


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
    (part,) = sound(write_wav(tmp_path / "a.wav", 2))
    heard, whole = part.sound, part.whole
    assert len(heard) == pytest.approx(2 * RATE, abs=400)
    assert whole == pytest.approx(2, abs=0.05)
    assert 0.2 < float(abs(heard).max()) < 0.4  # from 16 bits to numbers up to 1


@pytest.mark.parametrize(
    ("file_format", "codec"), [("ipod", "aac"), ("mp4", "aac"), ("mp3", "mp3"), ("webm", "libopus")]
)
def test_usual_formats(tmp_path: Path, file_format: str, codec: str) -> None:
    (part,) = sound(encode(tmp_path / "recording", file_format, codec, [(0, 2)]))
    assert len(part.sound) / RATE == pytest.approx(2, abs=0.1)
    assert part.whole == pytest.approx(2, abs=0.1)
    assert part.sound.max() > 0.1


@pytest.mark.parametrize(
    ("file_format", "codec"), [("mp3", "mp3"), ("ipod", "aac"), ("adts", "aac")]
)
def test_the_rest_after_a_damaged_place_is_read(
    tmp_path: Path, file_format: str, codec: str
) -> None:
    path = encode(tmp_path / "recording", file_format, codec, [(0, 60)])
    content = bytearray(path.read_bytes())
    content[len(content) // 4 : len(content) // 4 + 300] = b"\x55\xaa\x13" * 100
    path.write_bytes(content)
    parts = sound(path)
    assert parts[-1].start + len(parts[-1].sound) / RATE == pytest.approx(60, abs=1.5)


@pytest.mark.parametrize(("file_format", "codec"), [("mp3", "mp3"), ("matroska", "aac")])
def test_a_file_that_ends_too_early_is_told(tmp_path: Path, file_format: str, codec: str) -> None:
    path = encode(tmp_path / "recording", file_format, codec, [(0, 60)])
    path.write_bytes(path.read_bytes()[: path.stat().st_size // 2])
    notes: list[str] = []
    (part,) = sound(path, notes)
    assert 25 < len(part.sound) / RATE < 35
    assert re.fullmatch(r"The sound ends at 00:\d\d, but .* last 01:00\..*", notes[0])


def ends(parts: list[Part]) -> float:
    return parts[-1].start + len(parts[-1].sound) / RATE


@pytest.mark.parametrize(
    ("file_format", "codec"),
    [("ac3", "ac3"), ("matroska", "aac"), ("mpegts", "aac"), ("ipod", "aac"), ("flv", "aac")],
)
def test_damage_anywhere_does_not_make_a_file_unreadable(
    tmp_path: Path, file_format: str, codec: str
) -> None:
    """Damaged packets end in all kinds of errors, not only in "invalid data"."""
    path = encode(tmp_path / "recording", file_format, codec, [(0, 60)])
    good, noted, chance = path.read_bytes(), 0, random.Random(1)  # noqa: S311 - no secret
    for number in range(16):
        content = bytearray(good)
        for _place in range(
            400 if number % 4 == 0 else 40
        ):  # not in the first or last part, where the structure is
            content[chance.randrange(len(good) // 5, len(good) * 4 // 5)] = chance.randrange(256)
        path.write_bytes(content)
        notes: list[str] = []
        end = ends(sound(path, notes))
        assert end == pytest.approx(60, abs=4) or notes  # what is missing at the end is told
        noted += DAMAGED in notes
    assert noted


def test_a_file_with_nothing_but_damage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("av")

    def nothing(_av: object, _container: object, _stop: object, lost: list[int]) -> list[Any]:
        lost[0] = 1
        return []

    monkeypatch.setattr(speech, "_pieces", nothing)
    with pytest.raises(SpeechError, match="not a sound or video file"):
        sound(write_wav(tmp_path / "a.wav", 1))


def test_two_files_put_together(tmp_path: Path) -> None:
    first = encode(tmp_path / "a.mp3", "mp3", "mp3", [(0, 10)])
    second = encode(tmp_path / "b.mp3", "mp3", "mp3", [(0, 10)], rate=22050)
    first.write_bytes(first.read_bytes() + second.read_bytes())
    assert ends(sound(first)) == pytest.approx(20, abs=1)


@pytest.mark.parametrize(
    ("file_format", "codec", "spans"),
    [
        ("adts", "aac", [(0, 120)]),  # its length is only a guess
        ("matroska", "aac", [(60, 70)]),  # counts from 0, and the sound starts at 60
    ],
)
def test_no_false_alarm(
    tmp_path: Path, file_format: str, codec: str, spans: list[tuple[int, int]]
) -> None:
    notes: list[str] = []
    parts = sound(encode(tmp_path / "a", file_format, codec, spans), notes)
    assert ends(parts) == pytest.approx(spans[-1][1] - spans[0][0], abs=0.3)
    assert notes == []


def in_time(times: list[float | None], whole: float | None = None) -> list[tuple[int, float]]:
    """Give pieces of one second and return the seconds at which they are placed."""
    placed, clock = [], 0.0
    for number, (gap, piece) in enumerate(
        speech._in_time(((time, range(RATE)) for time in times), whole)
    ):
        clock += gap / RATE
        placed.append((number, clock))
        clock += len(piece) / RATE
    return placed


@pytest.mark.parametrize(
    ("times", "whole", "expected"),
    [
        ([0, 1, 2], None, [0, 1, 2]),
        ([None, None], None, [0, 1]),
        ([5400, 1, 2, 3], None, [0, 1, 2, 3]),  # one wrong time, at the start
        ([0, 5400, 5401, 3, 4], None, [0, 1, 2, 3, 4]),  # wrong for a moment
        ([0, 1, 20, 3, 4], None, [0, 1, 2, 3, 4]),
        ([0, 100, 101, 102], None, [0, 100, 101, 102]),  # a real gap, up to the end
        ([0, 100, 200, 300], None, [0, 100, 200, 300]),  # one after another
        ([0, *range(100, 120)], None, [0, *range(100, 120)]),
        ([0, *range(100, 120)], 21, [*range(21)]),  # later than the file is long
        ([100, 101, 102], 120, [100, 101, 102]),  # sound that starts late in a video
        ([0, 1, 0, 0, 0], None, [0, 1, 2, 3, 4]),  # never back
        ([-50, -49, 2], None, [0, 1, 2]),
    ],
)
def test_wrong_times_do_not_move_the_rest(
    times: list[float | None], whole: float | None, expected: list[float]
) -> None:
    assert [place for _number, place in in_time(times, whole)] == expected


def test_gaps_keep_the_times_right(tmp_path: Path) -> None:
    path = encode(tmp_path / "a.mkv", "matroska", "aac", [(0, 3), (13, 15), (115, 118)])
    first, second = sound(path)
    assert (first.start, len(first.sound) / RATE) == (0, pytest.approx(15, abs=0.2))
    assert abs(first.sound[4 * RATE : 12 * RATE]).max() < 0.01  # a short gap is silence
    assert abs(first.sound[13 * RATE + 4000 : 14 * RATE]).max() > 0.1
    assert (second.start, len(second.sound) / RATE) == (
        pytest.approx(115, abs=0.2),
        pytest.approx(3, abs=0.2),
    )


def test_sound_that_starts_late_in_a_video(tmp_path: Path) -> None:
    """The length of the sound track in an mp4 doesn't count what comes before it."""
    av, numpy = pytest.importorskip("av"), pytest.importorskip("numpy")
    path = tmp_path / "a.mp4"
    with av.open(str(path), "w") as container:
        sound_track = container.add_stream("aac", rate=48000, layout="mono")
        video = container.add_stream("mpeg4", rate=1)
        video.codec_context.width = video.codec_context.height = 16
        for second in range(125):
            picture = av.VideoFrame.from_ndarray(
                numpy.zeros((16, 16, 3), numpy.uint8), format="rgb24"
            )
            picture.pts, picture.time_base = second, Fraction(1, 1)
            container.mux(video.encode(picture))
        container.mux(video.encode(None))
        for number in range(20 * 48000 // 1024):
            tone = 9000 * numpy.sin(numpy.arange(1024) / 20)
            frame = av.AudioFrame.from_ndarray(
                tone.astype("float32").reshape(1, -1) / 32768, format="fltp", layout="mono"
            )
            frame.rate, frame.pts = 48000, 100 * 48000 + number * 1024
            frame.time_base = Fraction(1, 48000)
            container.mux(sound_track.encode(frame))
        container.mux(sound_track.encode(None))
    parts = sound(path)
    assert parts[-1].start == pytest.approx(100, abs=0.3)


def test_a_hole_in_a_file_does_not_lose_the_rest(tmp_path: Path) -> None:
    path = encode(tmp_path / "a.ts", "mpegts", "aac", [(0, 60)])
    content = bytearray(path.read_bytes())
    middle = len(content) // 2
    content[middle : middle + len(content) // 20] = bytes(len(content) // 20)
    path.write_bytes(content)
    assert ends(sound(path)) == pytest.approx(60, abs=4)


@pytest.mark.parametrize("kind", ["FFmpeg", "track"])
def test_errors_without_end(kind: str) -> None:
    """A file that only gives errors must come to an end, and what was read before is kept."""
    av, numpy = pytest.importorskip("av"), pytest.importorskip("numpy")
    # PyAV 18, which Python 3.11 got in December 2026, fails like a list if damage adds a track.
    error = IndexError("list index out of range")
    if kind == "FFmpeg":
        error = av.error.BlockingIOError(11, "again")

    class Broken:
        start_time = 0
        streams = type("Streams", (), {"audio": [None]})
        starts = 0

        def demux(self, _track: object) -> Iterator[Any]:
            self.starts += 1
            if self.starts == 1:
                frame = av.AudioFrame.from_ndarray(
                    numpy.zeros((1, RATE), "int16"), format="s16", layout="mono"
                )
                frame.rate = RATE
                yield type("Packet", (), {"decode": lambda _self: [frame]})()
            raise error

    lost, broken = [0], Broken()
    pieces = list(speech._pieces(av, broken, threading.Event(), lost))
    assert sum(len(piece) for _time, piece in pieces) == RATE
    assert (lost, broken.starts) == ([100], 100)


def test_damage_that_makes_up_a_kind_of_sound(monkeypatch: pytest.MonkeyPatch) -> None:
    """PyAV 18 refuses a kind of sound that can't be. The rest of the recording still counts."""
    av, numpy = pytest.importorskip("av"), pytest.importorskip("numpy")

    def packet(rate: int) -> Any:  # noqa: ANN401
        frame = av.AudioFrame.from_ndarray(
            numpy.zeros((1, RATE), "int16"), format="s16", layout="mono"
        )
        frame.rate = rate
        return SimpleNamespace(decode=lambda: [frame])

    class Strict:
        def __init__(self, **options: Any) -> None:  # noqa: ANN401
            self.real = real(**options)

        def resample(self, frame: Any) -> list[Any]:  # noqa: ANN401
            if frame is not None and frame.rate == 7:
                raise av.error.ArgumentError(22, "Invalid argument")
            return self.real.resample(frame)  # type: ignore[no-any-return]

    real = av.AudioResampler
    monkeypatch.setattr(av, "AudioResampler", Strict)
    container = SimpleNamespace(
        start_time=0,
        streams=SimpleNamespace(audio=[None]),
        demux=lambda _track: iter([packet(RATE), packet(7), packet(RATE)]),
    )
    lost = [0]
    pieces = list(speech._pieces(av, container, threading.Event(), lost))
    assert sum(len(piece) for _time, piece in pieces) == 2 * RATE
    assert lost == [1]


@pytest.mark.parametrize("strict", [False, True])
def test_a_title_in_an_old_encoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, strict: bool
) -> None:
    """A healthy recording is read whatever its title says. PyAV 18 is strict about that."""
    av = pytest.importorskip("av")
    path = write_wav(tmp_path / "a.wav", 2)
    title = "Übung".encode("cp1252") + b"\0"
    extra = b"INFOINAM" + struct.pack("<I", len(title)) + title
    content = path.read_bytes() + b"LIST" + struct.pack("<I", len(extra)) + extra
    path.write_bytes(content[:4] + struct.pack("<I", len(content) - 8) + content[8:])
    real = av.open

    def like_18(file: Any, metadata_errors: str = "strict", **options: Any) -> Any:  # noqa: ANN401
        if metadata_errors == "strict":
            file.read(50)  # it has read a part of the file when it finds the title
            title.decode("utf-8")
        assert file.tell() == 0
        return real(file, **options)

    if strict and int(av.__version__.split(".")[0]) >= 19:  # version 18 is like that itself
        monkeypatch.setattr(av, "open", like_18)
    notes: list[str] = []
    assert ends(sound(path, notes)) == pytest.approx(2, abs=0.05)
    assert notes == []


def test_more_than_one_track_is_told(tmp_path: Path) -> None:
    notes: list[str] = []
    path = encode(tmp_path / "a.mkv", "matroska", "aac", [(0, 2)], [(0, 2)])
    assert len(sound(path, notes)) == 1
    assert notes == ["This file has 2 sound tracks; only the first one was used."]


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
    parts = [part.sound for part in sound(path)]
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
    assert sum(len(part.sound) for part in sound(path)) == pytest.approx(RATE, abs=400)


def test_times_go_on_in_the_next_part(
    whisper: tuple[Whisper, FakeModel], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recognizer, model = whisper
    parts = [Part([0] * RATE * 10, 0, 25.0), Part([0] * RATE * 15, 10, 25.0)]
    monkeypatch.setattr(speech, "read_sound", lambda _file, _stop, _notes: iter(parts))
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
    parts = [Part([0] * RATE, 0, 3.0), Part([0] * RATE * 2, 1, 3.0)]
    monkeypatch.setattr(speech, "read_sound", lambda _file, _stop, _notes: iter(parts))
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
