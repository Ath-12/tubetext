"""Speech recognition on this computer, with the optional library faster-whisper.

Only this module needs it, and only when a recording is transcribed. The sound never leaves the
computer: the model is read from a folder, and the library is told to stay offline.
"""

import importlib
import importlib.util
import logging
import os
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from tubetext.core.formatters import timestamp
from tubetext.core.models import Segment
from tubetext.core.speech_models import SpeechError, StoppedError

_log = logging.getLogger("tubetext.speech")
RATE = 16_000  # samples per second that Whisper wants
PART_SECONDS = 600  # a long recording is read in parts, so that it fits in the memory
_CUT_WITHIN = 30  # seconds at the end of a part in which it is cut where it is quiet
_QUIET = 0.5

# Only real sound and video files. Playlists, for example, could name other files or addresses.
_FORMATS = (
    "aac,ac3,aiff,amr,ape,asf,au,avi,caf,eac3,flac,flv,mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,"
    "mp3,mpeg,mpegts,ogg,opus,w64,wav,wv"
)
NOT_INSTALLED = (
    "Transcribing recordings needs an optional part of TubeText. Install it with:\n"
    '  pipx install --force "tubetext[speech]"\n'
    "or, without pipx:\n"
    '  py -m pip install "tubetext[speech]"'
)
NOT_READABLE = "This is not a sound or video file that TubeText can read."
NO_SOUND = "This file has no sound."
MORE_TRACKS = "This file has {} sound tracks; only the first one was used."
CUT_SHORT = (
    "The sound ends at {}, but the file seems to last {}. If more was said, the file is damaged "
    "or incomplete."
)
DAMAGED = "Parts of this file are damaged, so some words may be missing."
_GAP, _LONG_GAP = 0.3, 30  # seconds without sound, as the times in the file say
_PROOF = 5  # seconds of sound that must agree with a gap before it is believed
_MISSING_SECONDS, _MISSING_SHARE = 5, 0.05
_ONLY_GUESSED = {"aac", "ac3", "eac3", "amr"}  # these files don't say how long they are
_FAILURES = 100  # damaged places in a row, after which nothing more is expected
_LOST_PACKETS = 3  # one or two at the start or end are usual where a file was cut

_LANGUAGES = """
af Afrikaans|am Amharic|ar Arabic|as Assamese|az Azerbaijani|ba Bashkir|be Belarusian|bg Bulgarian
bn Bengali|bo Tibetan|br Breton|bs Bosnian|ca Catalan|cs Czech|cy Welsh|da Danish|de German|el Greek
en English|es Spanish|et Estonian|eu Basque|fa Persian|fi Finnish|fo Faroese|fr French|gl Galician
gu Gujarati|ha Hausa|haw Hawaiian|he Hebrew|hi Hindi|hr Croatian|ht Haitian Creole|hu Hungarian
hy Armenian|id Indonesian|is Icelandic|it Italian|ja Japanese|jw Javanese|ka Georgian|kk Kazakh
km Khmer|kn Kannada|ko Korean|la Latin|lb Luxembourgish|ln Lingala|lo Lao|lt Lithuanian|lv Latvian
mg Malagasy|mi Maori|mk Macedonian|ml Malayalam|mn Mongolian|mr Marathi|ms Malay|mt Maltese
my Burmese|ne Nepali|nl Dutch|nn Nynorsk|no Norwegian|oc Occitan|pa Punjabi|pl Polish|ps Pashto
pt Portuguese|ro Romanian|ru Russian|sa Sanskrit|sd Sindhi|si Sinhala|sk Slovak|sl Slovenian
sn Shona|so Somali|sq Albanian|sr Serbian|su Sundanese|sv Swedish|sw Swahili|ta Tamil|te Telugu
tg Tajik|th Thai|tk Turkmen|tl Tagalog|tr Turkish|tt Tatar|uk Ukrainian|ur Urdu|uz Uzbek
vi Vietnamese|yi Yiddish|yo Yoruba|yue Cantonese|zh Chinese
"""
LANGUAGES = {
    code: name
    for code, _space, name in (
        entry.partition(" ") for entry in _LANGUAGES.strip().replace("\n", "|").split("|")
    )
}

# (seconds done, seconds in all or None)
Progress = Callable[[float, float | None], None]


@dataclass(frozen=True)
class Speech:
    """What was said in a recording. ``duration`` is in seconds."""

    language: str
    segments: tuple[Segment, ...]
    duration: float
    notes: tuple[str, ...] = ()  # what the user should know, in plain words


class Recognizer(Protocol):
    """Turns sound into words."""

    name: str  # for the saved file

    def recognize(
        self, path: Path, language: str | None, progress: Progress, stop: threading.Event
    ) -> Speech:
        """Return the words. Raises SpeechError or StoppedError."""


def is_installed() -> bool:
    """Tell whether the optional part is there."""
    return importlib.util.find_spec("faster_whisper") is not None


def language_code(text: str) -> str | None:
    """Return the code for a code or an English name of a language, or None."""
    text = text.strip().lower()
    names = {name.lower(): code for code, name in LANGUAGES.items()}
    return text if text in LANGUAGES else names.get(text)


class Whisper:
    """Speech recognition with a model from a folder, on the processor."""

    def __init__(self, folder: Path, name: str) -> None:
        """Use the model in ``folder``. It is loaded when it is needed."""
        self.name = f"Whisper {name}"
        self._folder = folder
        self._model: Any = None

    def recognize(
        self, path: Path, language: str | None, progress: Progress, stop: threading.Event
    ) -> Speech:
        """Return the words of a recording. The language counts for all of it."""
        found: list[Segment] = []
        notes: list[str] = []
        end = 0.0
        with path.open("rb") as file:
            for part in read_sound(file, stop, notes):
                sound, start, whole = part.sound, part.start, part.whole
                length = len(sound) / RATE
                if self._has_speech(sound):
                    lines, info = self._load().transcribe(
                        sound, language=language, vad_filter=True, condition_on_previous_text=False
                    )
                    for line in lines:  # each one is only worked out here
                        if stop.is_set():
                            raise StoppedError
                        if text := line.text.strip():
                            language = info.language  # also for the following parts
                            time = line.end - line.start
                            found.append(Segment(start + line.start, text, time))
                        progress(start + min(line.end, length), whole)
                end = start + length
                progress(end, whole)
        return Speech(language or "", tuple(found), end, tuple(notes))

    def _has_speech(self, sound: Any) -> bool:  # noqa: ANN401
        vad = _library("faster_whisper.vad")
        return bool(vad.get_speech_timestamps(sound))

    def _load(self) -> Any:  # noqa: ANN401
        if self._model is None:
            try:
                self._model = _library("faster_whisper").WhisperModel(
                    str(self._folder),
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=max((os.cpu_count() or 2) // 2, 1),
                    local_files_only=True,
                )
            except (RuntimeError, ValueError, OSError) as error:
                _log.warning("the speech model can't be loaded", exc_info=True)
                raise SpeechError(
                    f"The speech model can't be loaded. Delete the folder {self._folder} and "
                    "download it again. If your memory is nearly full, choose a smaller model."
                ) from error
        return self._model


def _library(name: str) -> Any:  # noqa: ANN401
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    try:
        return importlib.import_module(name)
    except ImportError as error:
        _log.warning("%s can't be used", name, exc_info=True)
        raise SpeechError(NOT_INSTALLED) from error


@dataclass(frozen=True)
class Part:
    """A part of the sound, as numbers for Whisper. ``start`` and ``whole`` are in seconds."""

    sound: Any
    start: float
    whole: float | None


def read_sound(file: BinaryIO, stop: threading.Event, notes: list[str]) -> Iterator[Part]:
    """Yield the first sound track in parts. ``notes`` gets what the user should know about it."""
    av, numpy = _library("av"), _library("numpy")
    if not file.seek(0, os.SEEK_END):
        raise SpeechError(NOT_READABLE)
    file.seek(0)
    try:
        with _open(av, file) as container:
            tracks = container.streams.audio
            if not tracks:
                raise SpeechError(NO_SOUND)
            if len(tracks) > 1:
                notes.append(MORE_TRACKS.format(len(tracks)))
            whole = _length(av, container)
            sure = whole if container.format.name not in _ONLY_GUESSED else None
            end, lost = 0.0, [0]
            pieces = _in_time(_pieces(av, container, stop, lost), sure and _latest(av, container))
            for part in _parts(numpy, pieces, whole):
                end = part.start + len(part.sound) / RATE
                yield part
            if not end and lost[0]:
                raise SpeechError(NOT_READABLE)
            if lost[0] >= _LOST_PACKETS:
                _log.info("%s damaged packets were left out", lost[0])
                notes.append(DAMAGED)
            if sure and whole and whole - end > max(_MISSING_SECONDS, whole * _MISSING_SHARE):
                times = (timestamp(int(seconds), whole >= 3600) for seconds in (end, whole))
                notes.append(CUT_SHORT.format(*times))
    except av.error.FFmpegError as error:
        # Without the details: they have the full path.
        _log.warning("a recording can't be read: %s", type(error).__name__)
        raise SpeechError(NOT_READABLE) from error


def _open(av: Any, file: BinaryIO) -> Any:  # noqa: ANN401
    options = {"format_whitelist": _FORMATS, "protocol_whitelist": "file"}
    lenient: dict[str, str] = {}
    while True:
        try:
            return av.open(file, mode="r", options=options, **lenient)
        except UnicodeDecodeError:  # up to PyAV 18: a title in an old encoding
            if lenient:
                raise
            lenient = {"metadata_errors": "replace"}  # PyAV 19 has no such setting
            file.seek(0)


def _length(av: Any, container: Any) -> float | None:  # noqa: ANN401
    """Return the length in seconds that the file states. It can be an estimate."""
    track = container.streams.audio[0]
    if track.duration and track.time_base:
        return float(track.duration * track.time_base)
    if not container.duration:
        return None
    # Some formats count from 0 and not from where the sound starts.
    length = float(container.duration / av.time_base) - _begin(av, container)
    return length if length > 0 else None


def _latest(av: Any, container: Any) -> float:  # noqa: ANN401
    """Return a time after which no sound can come, for a file that knows its length."""
    whole = float((container.duration or 0) / av.time_base)
    return max(whole, _length(av, container) or 0.0) + _begin(av, container)


def _begin(av: Any, container: Any) -> float:  # noqa: ANN401
    return max(float((container.start_time or 0) / av.time_base), 0.0)


def _in_time(
    pieces: Iterator[tuple[float | None, Any]], latest: float | None
) -> Iterator[tuple[int, Any]]:
    """Yield the sound, each piece with the gap before it, in samples.

    One wrong time in a damaged file must not move everything after it. So a gap counts only if
    the times of the next seconds don't contradict it.
    """
    clock, gap = 0, 0  # what is settled, and a gap that isn't proven yet, in samples
    held: list[Any] = []  # the sound after that gap
    length = 0  # of what is held
    exact = _GAP * RATE

    def settled(*, proven: bool) -> list[tuple[int, Any]]:
        nonlocal clock, gap, length
        possible = latest is None or (clock + gap) / RATE < latest + _LONG_GAP
        before = gap if proven and possible else 0
        found = [(0 if number else before, sound) for number, sound in enumerate(held)]
        clock, gap, length = clock + before + length, 0, 0
        held.clear()
        return found

    def late(time: float | None) -> int:
        """Return how much later a piece is than the sound before it would end."""
        return 0 if time is None else round(time * RATE) - (clock + gap + length)

    for time, sound in pieces:
        if held and (abs(late(time)) > exact or length > _PROOF * RATE):
            yield from settled(proven=late(time) >= -exact)
        if not held and late(time) <= exact:
            yield 0, sound
            clock += len(sound)
            continue
        if not held:
            gap = late(time)
        held.append(sound)
        length += len(sound)
    yield from settled(proven=True)


def _parts(
    numpy: Any,  # noqa: ANN401
    pieces: Iterator[tuple[int, Any]],
    whole: float | None,
) -> Iterator[Part]:
    """Put pieces of sound together to parts of about ten minutes.

    Each comes with the gap before it, in samples. Short gaps are filled with silence, so that
    the times stay right; after a long one, a new part begins.
    """
    most, waiting = PART_SECONDS * RATE, _CUT_WITHIN * RATE
    collected: list[Any] = []
    start, size = 0, 0  # in samples
    for gap, sound in pieces:
        if gap > _LONG_GAP * RATE:
            if size:
                yield Part(_numbers(numpy, numpy.concatenate(collected)), start / RATE, whole)
            start, size, collected = start + size + gap, 0, []
        elif gap:
            collected.append(numpy.zeros(gap, numpy.int16))
            size += gap
        collected.append(sound)
        size += len(sound)
        if size >= most:
            joined = numpy.concatenate(collected)
            cut = _quiet_place(numpy, joined, most - waiting)
            yield Part(_numbers(numpy, joined[:cut]), start / RATE, whole)
            start, size, collected = start + cut, size - cut, [joined[cut:]]
    if size:
        yield Part(_numbers(numpy, numpy.concatenate(collected)), start / RATE, whole)


def _pieces(
    av: Any,  # noqa: ANN401
    container: Any,  # noqa: ANN401
    stop: threading.Event,
    lost: list[int],
) -> Iterator[tuple[float | None, Any]]:
    """Yield the first sound track as one channel, with its times.

    Damaged packets are left out and counted in ``lost``.
    """
    resampler: Any = None
    kind: tuple[str, str, int] | None = None
    begin = _begin(av, container)
    track = container.streams.audio[0]
    packets, failures = container.demux(track), 0
    while True:
        if stop.is_set():
            raise StoppedError
        try:
            packet = next(packets, None)
            failures = 0
        except (av.error.FFmpegError, IndexError):  # PyAV 18: damage that looks like a new track
            lost[0] += 1
            failures += 1
            # A new start goes on behind the damaged place, or finds the end.
            packets = container.demux(track) if failures < _FAILURES else iter(())
            continue
        try:
            frames = packet.decode() if packet is not None else []
        except av.error.FFmpegError:  # damaged data can end in any of them
            lost[0] += 1
            continue
        for frame in frames:
            now = (frame.format.name, frame.layout.name, frame.rate)
            if now != kind:  # files that were put together can have more than one kind
                yield from _rest(resampler)
                resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
                kind = now
            time = None if frame.time is None else frame.time - begin
            frame.pts = None  # the resampler would not accept gaps
            try:
                pieces = resampler.resample(frame)
            except av.error.FFmpegError:  # damage can make up a kind of sound that can't be
                lost[0] += 1
                resampler = kind = None
                continue
            for piece in pieces:
                yield time, piece.to_ndarray().reshape(-1)
                time = None
        if packet is None:
            yield from _rest(resampler)
            return


def _rest(resampler: Any) -> Iterator[tuple[None, Any]]:  # noqa: ANN401
    for piece in resampler.resample(None) if resampler is not None else []:
        yield None, piece.to_ndarray().reshape(-1)


def _quiet_place(numpy: Any, sound: Any, first: int) -> int:  # noqa: ANN401
    """Return where to cut, so that no word is cut in two."""
    step = int(_QUIET * RATE)
    count = (len(sound) - first) // step
    blocks = sound[first : first + count * step].astype(numpy.float32).reshape(count, step)
    return first + int(numpy.abs(blocks).mean(axis=1).argmin()) * step + step // 2


def _numbers(numpy: Any, sound: Any) -> Any:  # noqa: ANN401
    return sound.astype(numpy.float32) / 32768.0
