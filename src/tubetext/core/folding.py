"""Make words comparable for the search, in all scripts.

``fold`` turns a text into plain words with one space between them. The index and the
question go through it, so nothing depends on how a database splits words: SQLite's own
rules cut Hindi and Tamil words into pieces at every vowel sign.
"""

import re
import unicodedata
from bisect import bisect_right
from collections.abc import Iterator, Sequence

from tubetext.core.clean import UNSPACED_RANGES, is_unspaced

# Written or left out at will, so they don't count: Hebrew points, Arabic vowels and the long
# line, the dot below in Hindi, and characters nobody sees.
_IGNORED = (
    *range(0x0300, 0x0370),
    # Between the points there are also signs that separate words, such as the Hebrew hyphen.
    *(code for code in range(0x0591, 0x05C8) if unicodedata.category(chr(code)) == "Mn"),
    0x0640,
    *range(0x064B, 0x0660),
    0x0670,
    0x093C,
)
_SIGNS = {"Mn", "Mc", "Me", "Cf"}
# The end of a letter of a script without spaces, before a word of another script.
_EDGE = re.compile(rf"([{UNSPACED_RANGES}][^\w\s]*)(?=[^\W{UNSPACED_RANGES}])")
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
            found = f" {char}" if kind[0] in "LN" and is_unspaced(char) else char
        self[code] = found
        return found


_LETTERS = _Letters({**dict.fromkeys(_IGNORED), 0x0901: _ANUSVARA})


def fold(text: str) -> str:
    """Return the words of a text without capitals, accents, signs and spelling variants."""
    text = unicodedata.normalize("NFD", unicodedata.normalize("NFKC", text).casefold())
    text = _NASAL.sub(_ANUSVARA, text.translate(_LETTERS))
    # Put together what is one letter in Japanese and Korean, or a word would also be found
    # in others that only begin with a part of its last letter.
    text = unicodedata.normalize("NFC", text)
    return " ".join(_EDGE.sub(r"\1 ", text).split())


def find_words(text: str, wanted: Sequence[str]) -> list[tuple[int, int]]:
    """Return where the folded words or phrases of ``wanted`` stand in a text."""
    pieces = [(match.start(), match[0]) for match in re.finditer(r"\S+", text)]
    pieces = [part for at, piece in pieces for part in _letters(at, piece)]
    folded, starts, places = "", [], []
    for at, piece in pieces:
        if words := fold(piece):
            starts.append(len(folded))
            places.append((at, at + len(piece)))
            folded += f" {words}"
    found = set()
    for word in filter(None, wanted):
        first = folded.find(f" {word}")
        while first >= 0:
            last = first + len(word)
            one, other = (bisect_right(starts, position) - 1 for position in (first, last))
            found.add((places[one][0], places[other][1]))
            first = folded.find(f" {word}", last)
    return sorted(found)


def _letters(at: int, piece: str) -> Iterator[tuple[int, str]]:
    """Cut a piece at every letter of a script without spaces, with the signs on it."""
    if not is_unspaced(piece):
        yield at, piece
        return
    begin, alone = 0, False  # whether the part so far is such a letter
    for position, char in enumerate(piece):
        if unicodedata.category(char) in _SIGNS or char in "\uff9e\uff9f":
            continue
        if position and (alone or is_unspaced(char)):
            yield at + begin, piece[begin:position]
            begin = position
        alone = is_unspaced(char)
    yield at + begin, piece[begin:]
