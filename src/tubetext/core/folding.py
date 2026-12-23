"""Make words comparable for the search, in all scripts.

``fold`` turns a text into plain words with one space between them. The index and the
question go through it, so nothing depends on how a database splits words: SQLite's own
rules cut Hindi and Tamil words into pieces at every vowel sign.
"""

import re
import unicodedata
from bisect import bisect_left
from collections.abc import Callable, Sequence

from tubetext.core.clean import is_unspaced

# Written or left out at will, so they don't count: Hebrew points, Arabic vowels and the long
# line, the dot below in Hindi, and characters nobody sees.
_IGNORED = (
    *range(0x0300, 0x0370),
    *range(0x0591, 0x05C8),
    0x0640,
    *range(0x064B, 0x0660),
    0x0670,
    0x093C,
)
_ANUSVARA = "\u0902"
# Hindi and Marathi write the same nasal sound as a letter or as a dot:
# \u0939\u093f\u0928\u094d\u0926\u0940, \u0939\u093f\u0902\u0926\u0940.
_NASAL = re.compile(
    "\u0919\u094d(?=[\u0915-\u0918])|\u091e\u094d(?=[\u091a-\u091d])|\u0923\u094d(?=[\u091f-\u0922])"
    "|\u0928\u094d(?=[\u0924-\u0927])|\u092e\u094d(?=[\u092a-\u092d])"
)


class _Letters(dict[int, str | None]):
    """What becomes of a character. Every one is looked up once."""

    def __missing__(self, code: int) -> str | None:
        char = chr(code)
        kind = unicodedata.category(char)
        found: str | None = " "
        if kind == "Cf":
            found = None
        elif kind[0] in "LNM":
            # Scripts without spaces: every letter is a word, with the signs that belong to it.
            found = f" {char}" if kind[0] == "L" and is_unspaced(char) else char
        self[code] = found
        return found


_LETTERS = _Letters({**dict.fromkeys(_IGNORED), 0x0901: _ANUSVARA})


def fold(text: str) -> str:
    """Return the words of a text without capitals, accents, signs and spelling variants."""
    text = unicodedata.normalize("NFD", unicodedata.normalize("NFKC", text).casefold())
    return " ".join(_NASAL.sub(_ANUSVARA, text.translate(_LETTERS)).split())


def find_words(text: str, wanted: Sequence[str]) -> list[tuple[int, int]]:
    """Return where words stand in a text that begin with one of the folded ``wanted``."""
    found: list[tuple[int, int]] = []
    starts = [f" {word}" for word in wanted if word]
    for match in re.finditer(r"\S+", text):
        folded = f" {fold(match[0])}"
        if not any(start in folded for start in starts):
            continue
        if is_unspaced(match[0]):
            found += _inside(match[0], match.start(), starts)
        else:
            found.append(match.span())
    return found


def _inside(run: str, offset: int, starts: Sequence[str]) -> list[tuple[int, int]]:
    """Find words in a long run of letters without spaces."""
    found = []
    for start in starts:
        first = 0
        while start in f" {fold(run[first:])}":
            rest = run[first:]
            end = _shortest(len(rest), lambda size, text=rest: text[:size], start)  # type: ignore[misc]
            part = rest[:end]
            size = _shortest(end, lambda size, text=part: text[len(text) - size :], start)  # type: ignore[misc]
            found.append((offset + first + end - size, offset + first + end))
            first += end
    return sorted(found)


def _shortest(most: int, piece: Callable[[int], str], start: str) -> int:
    """Return how long a piece must be to contain the word."""
    return bisect_left(range(most + 1), True, key=lambda size: start in f" {fold(piece(size))}")
