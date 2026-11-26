"""English through Google Translate, as a last resort (SPEC 6.3, DECISIONS D54, D55).

This uses Google's public but unofficial web endpoint, the one Google's own
pages use. It needs no key, but Google may limit or change it at any time.
The caption text is sent to Google, so the user can turn this off.

Requests go through a locked session (only translate.googleapis.com, HTTPS,
20 s timeout, no proxies). The text travels in the request body, never in the
address. Whole ~30-second paragraphs are translated, so Google sees context
and the timestamps stay those of the paragraphs.
"""

import json
import logging
import time
from collections.abc import Callable, Sequence
from typing import Any

import requests

from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.formatters import Paragraph, paragraphs
from tubetext.core.models import Segment
from tubetext.core.network import GOOGLE_TRANSLATE_HOSTS, LockedSession

_log = logging.getLogger("tubetext.google")

URL = "https://translate.googleapis.com/translate_a/single"
MAX_CHUNK = 4500  # characters per request; Google's limit is about 5,000
PAUSE_SECONDS = 1.0  # between requests, to be polite
MAX_ANSWER_BYTES = 2_000_000
_SPECIAL_CODES = {"zh-Hans": "zh-CN", "zh-Hant": "zh-TW"}


class GoogleTranslator:
    """Translate caption segments to English. Raises FetchError on any failure."""

    def __init__(
        self,
        session: requests.Session | None = None,
        wait: Callable[[float], object] = time.sleep,
        paragraph_seconds: int = 30,
    ) -> None:
        """Use ``session`` (by default a locked one) and pause with ``wait``."""
        self._session = session or LockedSession(GOOGLE_TRANSLATE_HOSTS)
        self._wait = wait
        self._paragraph_seconds = paragraph_seconds

    def __call__(self, segments: Sequence[Segment], source_language: str) -> tuple[Segment, ...]:
        """Return one English segment per paragraph of the original."""
        result: list[Segment] = []
        for number, chunk in enumerate(_chunks(paragraphs(segments, self._paragraph_seconds))):
            if number:
                self._wait(PAUSE_SECONDS)
            lines = self._translate([paragraph.text for paragraph in chunk], source_language)
            result += [
                Segment(paragraph.start, line) for paragraph, line in zip(chunk, lines, strict=True)
            ]
        return tuple(result)

    def close(self) -> None:
        """Close network connections."""
        self._session.close()

    def _translate(self, lines: list[str], source_language: str) -> list[str]:
        """Translate lines in one request; the answer must have as many lines."""
        try:
            response = self._session.post(
                URL,
                params={"client": "gtx", "sl": google_code(source_language), "tl": "en", "dt": "t"},
                data={"q": "\n".join(lines)},
            )
        except (FetchError, requests.RequestException) as error:
            raise FetchError(ErrorKind.TRANSLATOR, type(error).__name__) from None
        if response.status_code != 200:
            raise FetchError(ErrorKind.TRANSLATOR, f"HTTP {response.status_code}")
        if len(response.content) > MAX_ANSWER_BYTES:
            raise FetchError(ErrorKind.TRANSLATOR, "answer too large")
        translated = [line.strip() for line in read_answer(response.content).split("\n")]
        translated = [line for line in translated if line]
        if len(translated) != len(lines):
            raise FetchError(ErrorKind.TRANSLATOR, f"{len(translated)} lines for {len(lines)}")
        return translated


def read_answer(content: bytes) -> str:
    """Read Google's answer: a JSON list whose first item holds the translated pieces."""
    try:
        data: Any = json.loads(content)
        pieces = data[0]
        if not isinstance(pieces, list):
            raise TypeError("no pieces")
        return "".join(
            piece[0]
            for piece in pieces
            if isinstance(piece, list) and piece and isinstance(piece[0], str)
        )
    except (ValueError, TypeError, IndexError, KeyError):
        # "from None": the error could carry caption text into the log.
        raise FetchError(ErrorKind.TRANSLATOR, "unexpected answer") from None


def google_code(language: str) -> str:
    """Return Google's code for a YouTube language code, or "auto"."""
    if language in _SPECIAL_CODES:
        return _SPECIAL_CODES[language]
    base = language.split("-")[0].lower()
    return base if base.isalpha() and 2 <= len(base) <= 3 else "auto"


def _chunks(items: Sequence[Paragraph]) -> list[list[Paragraph]]:
    """Group paragraphs into requests of at most MAX_CHUNK characters."""
    chunks: list[list[Paragraph]] = []
    size = 0
    for item in items:
        text = item.text[: MAX_CHUNK - 1]
        if not chunks or size + len(text) + 1 > MAX_CHUNK:
            chunks.append([])
            size = 0
        chunks[-1].append(Paragraph(item.start, text))
        size += len(text) + 1
    return chunks
