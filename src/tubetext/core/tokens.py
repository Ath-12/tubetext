"""A rough count of the tokens an AI model reads for a text.

Every model counts in its own way, and TubeText doesn't include any of their tokenizers.
In English three to five characters are one token everywhere. In Indian scripts models differ
by a factor of three: for the same Hindi sentence OpenAI published 90 tokens for GPT-4 and
31 for GPT-4o. The numbers here lie in between (DECISIONS D84).
"""

import re

_LATIN = 0.28
_NUMBERS_AND_SIGNS = 0.5
_ALPHABETS = 0.5
_INDIAN = 0.7
_CHINESE = 1.0
_PICTURES = 2.0

# Each character counts for the first of these that it belongs to.
_WEIGHTS = (
    (re.compile(r"[A-Za-z\s\u00c0-\u024f]"), _LATIN),
    (re.compile(r"[\u0021-\u00bf\u2000-\u2bff]"), _NUMBERS_AND_SIGNS),
    (re.compile(r"[\u0250-\u08ff\u1e00-\u1fff]"), _ALPHABETS),  # Greek, Cyrillic, Arabic, ...
    (re.compile(r"[\u0900-\u10ff\u1200-\u1cff]"), _INDIAN),  # also Thai, Khmer, Ethiopic, ...
    (re.compile(r"[\u1100-\u11ff\u2e80-\ud7ff\uf900-\uffef]"), _CHINESE),
)
_UNSURE = re.compile(r"[\u0250-\u1fff\u2e80-\ud7ff\uf900-\uffef]")
UNSURE_SHARE = 0.2


def estimate_tokens(text: str) -> int:
    """Return about how many tokens a text has. It is never exact: see the module text."""
    total = 0.0
    rest = text
    for characters, weight in _WEIGHTS:
        rest, found = characters.subn("", rest)
        total += found * weight
    return round(total + len(rest) * _PICTURES)


def is_unsure(text: str) -> bool:
    """Tell whether so much of a text is in other scripts that models differ widely."""
    return len(_UNSURE.findall(text)) > len(text) * UNSURE_SHARE


def about(tokens: int) -> str:
    """Return the number the way an estimate should look: ``about 48,000``."""
    digits = max(len(str(tokens)) - 2, 0)
    return f"about {round(tokens, -digits):,}"
