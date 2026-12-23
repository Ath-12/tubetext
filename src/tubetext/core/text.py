"""Clean untrusted text, and group caption lines into plain half-minute paragraphs."""

import html
import re
import unicodedata
from collections.abc import Sequence

from tubetext.core.models import Paragraph, Segment

_NOISE = re.compile(r"\[[^\[\]]*\]")
_BIDI_OVERRIDES = re.compile("[‪-‮⁦-⁩]")


def paragraphs(segments: Sequence[Segment], seconds: int) -> list[Paragraph]:
    """Group segments; a new paragraph starts once ``seconds`` have passed."""
    result: list[Paragraph] = []
    words: list[str] = []
    start = 0.0
    for segment in segments:
        text = clean_text(segment.text)
        if not text:
            continue
        if words and segment.start - start >= seconds:
            result.append(Paragraph(start, " ".join(words)))
            words = []
        if not words:
            start = max(segment.start, 0.0)
        words.append(text)
    if words:
        result.append(Paragraph(start, " ".join(words)))
    return result


def clean_text(text: str) -> str:
    """Decode entities, drop whole-segment tags such as ``[Music]``, tidy white space."""
    cleaned = " ".join(strip_controls(html.unescape(text)).split())
    return "" if _NOISE.fullmatch(cleaned) else cleaned


def strip_controls(text: str) -> str:
    """Remove control characters and broken characters, but keep white space."""
    return "".join(
        char
        for char in text
        if char.isspace() or unicodedata.category(char) not in {"Cc", "Cs", "Cn"}
    )


def single_line(text: str) -> str:
    """Return text that is safe as a one-line value."""
    return " ".join(_BIDI_OVERRIDES.sub("", strip_controls(text)).split())
