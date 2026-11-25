"""Choose caption tracks and handle translation."""

from collections.abc import Sequence

from tubetext.core.models import Track


def base_language(code: str) -> str:
    """Return the main part of a language code: ``en`` for ``en-US``."""
    return code.split("-")[0].lower()


def is_english(code: str) -> bool:
    """Return True for any kind of English."""
    return base_language(code) == "en"


def choose_original(tracks: Sequence[Track], spoken_hint: str | None = None) -> Track:
    """Pick the original track (SPEC 6.3). ``tracks`` must not be empty.

    The auto-generated track shows which language is spoken. Without one, the
    audio language YouTube reports (``spoken_hint``) is the next best signal.
    """
    generated = next((track for track in tracks if track.is_generated), None)
    spoken = generated.language if generated else spoken_hint
    manual = [track for track in tracks if not track.is_generated]
    if spoken is not None:
        match = _find_language(manual, spoken)
        if match is not None:
            return match
    return generated or manual[0]


def choose_manual_english(tracks: Sequence[Track]) -> Track | None:
    """Return a human-made English track, if there is one."""
    return _find_language([track for track in tracks if not track.is_generated], "en")


def _find_language(tracks: Sequence[Track], code: str) -> Track | None:
    """Find a track by exact language code, else by main language."""
    exact = (track for track in tracks if track.language.lower() == code.lower())
    similar = (track for track in tracks if base_language(track.language) == base_language(code))
    return next(exact, None) or next(similar, None)
