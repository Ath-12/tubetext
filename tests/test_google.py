"""Tests for our own Google Translate client. Google is never contacted."""

import json
from typing import Any

import pytest
import requests

from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.google import (
    MAX_CHUNK,
    PAUSE_SECONDS,
    URL,
    GoogleTranslator,
    google_code,
    read_answer,
)
from tubetext.core.models import Segment
from tubetext.core.network import LockedSession


class FakeResponse:
    def __init__(self, status: int, content: bytes) -> None:
        self.status_code, self.content = status, content


class FakeSession(requests.Session):
    """Answers like Google: each line upper-cased, split into pieces."""

    def __init__(self, status: int = 200, answer: bytes | None = None) -> None:
        super().__init__()
        self.status, self.answer = status, answer
        self.calls: list[dict[str, Any]] = []

    def post(self, url: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        self.calls.append({"url": url, **kwargs})
        if self.answer is not None:
            return FakeResponse(self.status, self.answer)
        text = kwargs["data"]["q"]
        pieces = [[line.upper() + "\n", line, None, None] for line in text.split("\n")]
        return FakeResponse(self.status, json.dumps([pieces, None, "hi"]).encode())


def segments_every(seconds: float, count: int, text: str = "नमस्ते") -> tuple[Segment, ...]:
    return tuple(Segment(index * seconds, f"{text} {index}") for index in range(count))


def test_paragraphs_are_translated_with_their_times() -> None:
    session = FakeSession()
    translate = GoogleTranslator(session, wait=lambda _s: None)
    result = translate(segments_every(10, 7, "line"), "hi")
    assert [(segment.start, segment.text) for segment in result] == [
        (0.0, "LINE 0 LINE 1 LINE 2"),
        (30.0, "LINE 3 LINE 4 LINE 5"),
        (60.0, "LINE 6"),
    ]
    (call,) = session.calls
    assert call["url"] == URL
    assert call["params"] == {"client": "gtx", "sl": "hi", "tl": "en", "dt": "t"}
    assert "line" not in json.dumps(call["params"])  # the text is in the body only
    assert call["data"]["q"].count("\n") == 2


def test_long_transcripts_are_split_with_pauses() -> None:
    session = FakeSession()
    waits: list[float] = []
    translate = GoogleTranslator(session, wait=waits.append)
    long = tuple(Segment(index * 31.0, "शब्द " * 300) for index in range(10))
    result = translate(long, "hi")
    assert len(result) == 10
    assert len(session.calls) > 1
    assert all(len(call["data"]["q"]) <= MAX_CHUNK for call in session.calls)
    assert waits == [PAUSE_SECONDS] * (len(session.calls) - 1)


@pytest.mark.parametrize(
    ("status", "answer"),
    [
        (429, b"Too Many Requests"),
        (403, b"captcha"),
        (200, b"<html>changed</html>"),
        (200, b"[]"),
        (200, b"[null]"),
        (200, b'[[["only one line", "x"]]]'),
        (200, b'{"new": "format"}'),
        (200, b""),
    ],
)
def test_refusals_and_new_formats_raise_translator_errors(status: int, answer: bytes) -> None:
    translate = GoogleTranslator(FakeSession(status, answer), wait=lambda _s: None)
    with pytest.raises(FetchError) as error:
        translate(segments_every(40, 3), "hi")
    assert error.value.kind is ErrorKind.TRANSLATOR
    assert "नमस्ते" not in str(error.value)


def test_network_errors_become_translator_errors() -> None:
    class Down(FakeSession):
        def post(self, url: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            raise requests.ConnectionError("down")

    with pytest.raises(FetchError) as error:
        GoogleTranslator(Down(), wait=lambda _s: None)(segments_every(40, 2), "hi")
    assert error.value.kind is ErrorKind.TRANSLATOR


def test_huge_answer_is_refused() -> None:
    translate = GoogleTranslator(FakeSession(200, b"x" * 2_000_001), wait=lambda _s: None)
    with pytest.raises(FetchError):
        translate(segments_every(40, 1), "hi")


def test_empty_input_needs_no_request() -> None:
    session = FakeSession()
    assert GoogleTranslator(session, wait=lambda _s: None)((), "hi") == ()
    assert session.calls == []


def test_read_answer_joins_pieces() -> None:
    answer = [[["Hello ", "x"], ["world.\n", "y"], ["Bye", "z"], None, [5]], None, "hi"]
    assert read_answer(json.dumps(answer).encode()) == "Hello world.\nBye"


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("hi", "hi"),
        ("en-US", "en"),
        ("pt-BR", "pt"),
        ("zh-Hans", "zh-CN"),
        ("zh-Hant", "zh-TW"),
        ("iw", "iw"),
        ("", "auto"),
        ("x_y", "auto"),
        ("abcd", "auto"),
    ],
)
def test_google_code(code: str, expected: str) -> None:
    assert google_code(code) == expected


def test_real_session_only_reaches_google_translate(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(
        requests.Session,
        "send",
        lambda _self, request, **kwargs: (
            sent.append((request.url, kwargs["timeout"])) or pytest.fail("sent")
        ),
    )
    translator = GoogleTranslator(wait=lambda _s: None)
    session = translator._session
    assert isinstance(session, LockedSession)
    assert session.allowed_hosts == frozenset({"translate.googleapis.com"})
    assert session.trust_env is False
    for url in (
        "https://translate.google.com/m",
        "https://www.youtube.com/",
        "http://translate.googleapis.com/x",
    ):
        with pytest.raises(FetchError):
            session.get(url)
    assert sent == []
    translator.close()


def test_request_carries_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    def capture(_self: Any, request: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        seen.append((request.method, request.url, kwargs["timeout"], request.body))
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps([[["HELLO", "x"]]]).encode()
        return response

    monkeypatch.setattr(requests.Session, "send", capture)
    result = GoogleTranslator(wait=lambda _s: None)((Segment(0, "नमस्ते"),), "hi")
    assert result == (Segment(0.0, "HELLO"),)
    ((method, url, timeout, body),) = seen
    assert (method, timeout) == ("POST", 20)
    assert url.startswith(URL + "?client=gtx")
    assert "%E0%A4" in body  # the Hindi text is in the body, not the address
    assert "%E0%A4" not in url
