"""Choose caption tracks and handle translation."""

import importlib
import logging
import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import TypeVar

from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.models import Segment, SegmentLoader, Source, Track, Transcript

_log = logging.getLogger("tubetext.languages")
ENGLISH_NAME = "English"
MAX_CHUNK = 4500
CHUNK_PAUSE_SECONDS = 1.0

Translator = Callable[[tuple[Segment, ...]], tuple[Segment, ...]]
TrackLoader = Callable[[], tuple[Track, ...]]
_T = TypeVar("_T")


def base_language(code: str) -> str:
    """Return the main part of a language code: ``en`` for ``en-US``."""
    return code.split("-")[0].lower()


def short_code(code: str) -> str:
    """Return the code used in file names: any English becomes ``en`` (DECISIONS D33)."""
    return "en" if is_english(code) else code


def is_english(code: str) -> bool:
    """Return True for any kind of English."""
    return base_language(code) == "en"


def choose_original(tracks: Sequence[Track], original_audio: str | None = None) -> Track:
    """Pick the original track (SPEC 6.3). ``tracks`` must not be empty.

    ``original_audio`` is the language YouTube marks as the original audio. Dubbed
    videos have an auto-generated track for every dub, so without that mark only a
    single auto-generated track tells which language is spoken. With several, picking
    one would be a guess, and FetchError is raised instead.
    """
    manual = [track for track in tracks if not track.is_generated]
    generated = [track for track in tracks if track.is_generated]
    if original_audio is not None:
        match = _find_language(manual, original_audio) or _find_language(generated, original_audio)
        if match is not None:
            return match
    if len(generated) > 1:
        raise FetchError(ErrorKind.UNCLEAR_LANGUAGE, f"original audio: {original_audio}")
    if generated:
        return _find_language(manual, generated[0].language) or generated[0]
    return manual[0]


def choose_manual_english(tracks: Sequence[Track]) -> Track | None:
    """Return a human-made English track, if there is one."""
    return _find_language([track for track in tracks if not track.is_generated], "en")


@dataclass(frozen=True)
class EnglishResult:
    """The English version, if any, and whether YouTube refused a translation."""

    transcript: Transcript | None
    refused: bool = False


def get_english(
    original: Track,
    load_segments: SegmentLoader,
    track_loaders: Iterable[TrackLoader],
    translator: Translator | None,
    use_youtube: bool = True,
) -> EnglishResult:
    """Find an English version of a non-English original (SPEC 6.3).

    Order: human-made English, YouTube's translation, YouTube's English auto-dub,
    then the optional Google translator. Each loader gives one engine's tracks.
    With ``use_youtube`` off, or once YouTube refuses, no translation is asked for.
    A blocked normal caption request raises FetchError; any other failure moves
    on to the next possibility.
    """
    refused = False
    listed: list[tuple[Track, ...]] = []
    for load_tracks in track_loaders:
        try:
            tracks = _attempt(load_tracks) or ()
        except FetchError:
            refused = True  # this engine is blocked; the others may still work
            continue
        listed.append(tracks)
        manual = choose_manual_english(tracks)
        if manual is not None:
            text = _attempt(manual.fetch)
            if text:
                english = Transcript(manual.language, manual.language_name, Source.MANUAL, text)
                return EnglishResult(english, refused)
        loader = _youtube_translation(tracks, original)
        if loader is not None and use_youtube and not refused:
            try:
                text = _attempt(loader)
            except FetchError:
                _log.warning("YouTube refused the translation", exc_info=True)
                refused, text = True, None
            if text:
                return EnglishResult(_translated(original, Source.YOUTUBE_TRANSLATED, text))
    for tracks in listed:
        dub = english_dub(tracks, original)
        text = _attempt(dub.fetch) if dub is not None else None
        if dub is not None and text:
            dubbed = Transcript(
                dub.language,  # e.g. "en-US"; file names still say "en"
                ENGLISH_NAME,
                Source.AUTO_DUBBED,
                text,
                original.language,
                original.language_name,
            )
            return EnglishResult(dubbed, refused)
    if translator is not None:
        text = _attempt(lambda: translator(load_segments()))
        if text:
            return EnglishResult(_translated(original, Source.MACHINE_TRANSLATED, text), refused)
    return EnglishResult(None, refused)


def english_dub(tracks: Sequence[Track], original: Track) -> Track | None:
    """Return the captions of YouTube's English auto-dub, if there is one.

    Speech recognition of a non-English original is in that language, so an
    English auto-generated track next to it can only come from an English dub.
    """
    if is_english(original.language):
        return None
    dubs = [track for track in tracks if track.is_generated and is_english(track.language)]
    return dubs[0] if dubs else None


def google_translator(wait: Callable[[float], object]) -> Translator | None:
    """Return the optional Google translator, or None if it isn't installed.

    Only used when the user turned it on. It sends the captions to Google.
    """
    os.environ["NETRC"] = os.devnull  # deep-translator's requests must not read .netrc
    try:
        module = importlib.import_module("deep_translator")
    except ImportError:
        _log.warning("the translate extra is not installed")
        return None
    service = module.GoogleTranslator(source="auto", target="en", proxies={"http": "", "https": ""})

    def translate(segments: tuple[Segment, ...]) -> tuple[Segment, ...]:
        result: list[Segment] = []
        for position, chunk in enumerate(_chunks(segments)):
            if position:
                wait(CHUNK_PAUSE_SECONDS)
            result += _translate_chunk(service.translate, chunk)
        return tuple(result)

    return translate


def _find_language(tracks: Sequence[Track], code: str) -> Track | None:
    """Find a track by exact language code, else by main language."""
    exact = (track for track in tracks if track.language.lower() == code.lower())
    similar = (track for track in tracks if base_language(track.language) == base_language(code))
    return next(exact, None) or next(similar, None)


def _youtube_translation(tracks: Sequence[Track], original: Track) -> SegmentLoader | None:
    """Find YouTube's own translation of exactly the original track."""
    for track in tracks:
        same = (track.language, track.is_generated) == (original.language, original.is_generated)
        if same and track.fetch_english is not None:
            return track.fetch_english
    return None


def _translated(original: Track, source: Source, text: tuple[Segment, ...]) -> Transcript:
    return Transcript("en", ENGLISH_NAME, source, text, original.language, original.language_name)


def _attempt(action: Callable[[], _T]) -> _T | None:
    """Run one possibility. Failures are logged; only blocks are passed on."""
    try:
        return action()
    except FetchError as error:
        if error.kind is ErrorKind.BLOCKED:
            raise
        _log.warning("no English from this source", exc_info=True)
        return None


def _translate_chunk(translate: Callable[[str], object], chunk: Sequence[Segment]) -> list[Segment]:
    """Translate one chunk, one line per segment, so the timestamps still fit."""
    try:
        answer = translate("\n".join(segment.text for segment in chunk))
    except Exception as error:
        # "from None": the library's error text contains the captions, which must not be logged.
        raise FetchError(ErrorKind.UNKNOWN, f"Google: {type(error).__name__}") from None
    lines = answer.split("\n") if isinstance(answer, str) else []
    if len(lines) != len(chunk):
        raise FetchError(ErrorKind.UNKNOWN, "Google changed the number of lines")
    return [Segment(segment.start, line) for segment, line in zip(chunk, lines, strict=True)]


def _chunks(segments: Sequence[Segment]) -> list[list[Segment]]:
    """Split into chunks of at most MAX_CHUNK characters; each segment on one line."""
    chunks: list[list[Segment]] = []
    size = 0
    for segment in segments:
        text = " ".join(segment.text.split())[: MAX_CHUNK - 1]
        if not text:
            continue
        if not chunks or size + len(text) + 1 > MAX_CHUNK:
            chunks.append([])
            size = 0
        chunks[-1].append(Segment(segment.start, text))
        size += len(text) + 1
    return chunks
