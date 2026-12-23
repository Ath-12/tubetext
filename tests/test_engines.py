"""Tests for engines, errors and the network session."""

from types import SimpleNamespace
from typing import Any
from xml.etree.ElementTree import ParseError

import pytest
import requests
from youtube_transcript_api import (
    AgeRestricted,
    IpBlocked,
    NotTranslatable,
    PoTokenRequired,
    RequestBlocked,
    TranscriptsDisabled,
    VideoUnavailable,
    VideoUnplayable,
    YouTubeDataUnparsable,
)

from tests.conftest import ID
from tubetext.core.engines import EngineA
from tubetext.core.errors import ErrorKind, FetchError, classify_text
from tubetext.core.network import TIMEOUT_SECONDS, YouTubeSession, check_url


class FakeTranscript:
    """Stands in for a youtube-transcript-api track."""

    duration = 2.0

    def __init__(self, language: str, generated: bool, answer: Any, to: tuple[str, ...]) -> None:
        self.language_code = language
        self.language = "Hindi (auto-generated)"
        self.is_generated = generated
        self.answer = answer
        self.translation_languages = [SimpleNamespace(language_code=code) for code in to]

    def fetch(self) -> Any:
        if isinstance(self.answer, Exception):
            raise self.answer
        return [
            SimpleNamespace(start=1.5, duration=self.duration, text=text) for text in self.answer
        ]

    def translate(self, code: str) -> "FakeTranscript":
        if isinstance(self.answer, Exception):
            raise self.answer
        return FakeTranscript(code, True, ["hello"], ())


def engine(monkeypatch: pytest.MonkeyPatch, answer: Any) -> EngineA:
    result = EngineA(requests.Session())

    def fake_list(_video_id: str) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(result._api, "list", fake_list)
    return result


def test_tracks(monkeypatch: pytest.MonkeyPatch) -> None:
    fakes = [
        FakeTranscript("hi", True, ["a", "b"], ("fr", "en")),
        FakeTranscript("hi", False, [], ()),
    ]
    auto, manual = engine(monkeypatch, fakes).list_tracks(ID)
    assert (auto.language, auto.language_name, auto.is_generated) == ("hi", "Hindi", True)
    assert [segment.text for segment in auto.fetch()] == ["a", "b"]
    assert auto.fetch()[0].duration == 2.0
    fakes[0].duration = 0.0  # what the library reports when YouTube gave none
    assert auto.fetch()[0].duration is None
    assert auto.fetch_english is not None
    assert auto.fetch_english()[0].text == "hello"
    assert manual.fetch_english is None
    with pytest.raises(FetchError) as error:
        manual.fetch()
    assert error.value.kind is ErrorKind.EMPTY


ERRORS: list[tuple[Exception, ErrorKind]] = [
    (VideoUnavailable(ID), ErrorKind.UNAVAILABLE),
    (VideoUnplayable(ID, "This video is private", []), ErrorKind.PRIVATE),
    (VideoUnplayable(ID, "Join this channel to get access", []), ErrorKind.MEMBERS_ONLY),
    (VideoUnplayable(ID, "This live event will begin in 2 hours.", []), ErrorKind.LIVE),
    (VideoUnplayable(ID, "Something new", []), ErrorKind.UNKNOWN),
    (AgeRestricted(ID), ErrorKind.AGE_RESTRICTED),
    (TranscriptsDisabled(ID), ErrorKind.NO_CAPTIONS),
    (RequestBlocked(ID), ErrorKind.BLOCKED),
    (IpBlocked(ID), ErrorKind.BLOCKED),
    (PoTokenRequired(ID), ErrorKind.PO_TOKEN),
    (NotTranslatable(ID), ErrorKind.UNKNOWN),
    (requests.ConnectionError("down"), ErrorKind.NETWORK),
    (requests.Timeout("slow"), ErrorKind.NETWORK),
    (FetchError(ErrorKind.BLOCKED), ErrorKind.BLOCKED),
    (KeyError("new YouTube format"), ErrorKind.OUTDATED),
    (YouTubeDataUnparsable(ID), ErrorKind.OUTDATED),
    (AttributeError("'NoneType' object has no attribute 'get'"), ErrorKind.OUTDATED),
    (ParseError("no element found: line 1, column 0"), ErrorKind.EMPTY),
    (ParseError("mismatched tag: line 1, column 9"), ErrorKind.OUTDATED),
    (RuntimeError("no idea"), ErrorKind.UNKNOWN),
]


@pytest.mark.parametrize(("raised", "kind"), ERRORS)
def test_list_errors(monkeypatch: pytest.MonkeyPatch, raised: Exception, kind: ErrorKind) -> None:
    with pytest.raises(FetchError) as error:
        engine(monkeypatch, raised).list_tracks(ID)
    assert error.value.kind is kind


def test_fetch_and_translate_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    fakes = [FakeTranscript("hi", True, IpBlocked(ID), ("en",))]
    (track,) = engine(monkeypatch, fakes).list_tracks(ID)
    assert track.fetch_english is not None
    for action in (track.fetch, track.fetch_english):
        with pytest.raises(FetchError) as error:
            action()
        assert error.value.kind is ErrorKind.BLOCKED


@pytest.mark.parametrize(
    "text",
    [
        "[Music]",
        "[Music] [Applause]",
        "\u266a [Music] \u266a",
        ">> [Music]",
        "\u266a \u266a",
        "[\u0938\u0902\u0917\u0940\u0924]",
    ],
)
def test_a_track_without_words_is_not_a_transcript(
    monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    (track,) = engine(monkeypatch, [FakeTranscript("hi", True, [text, " "], ())]).list_tracks(ID)
    with pytest.raises(FetchError) as error:
        track.fetch()
    assert error.value.kind is ErrorKind.NO_WORDS
    assert not error.value.can_fall_back


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("HTTP Error 503: Service Unavailable", ErrorKind.SERVER),
        ("500 Server Error: Internal Server Error for url", ErrorKind.SERVER),
        ("HTTP Error 429: Too Many Requests", ErrorKind.BLOCKED),
        ("Unable to extract yt initial data; please report this issue on", ErrorKind.OUTDATED),
        ("Private video. please report this issue on", ErrorKind.PRIVATE),
        ("certificate verify failed: unable to get local issuer", ErrorKind.NETWORK),
        ("getaddrinfo failed; please report this issue on", ErrorKind.NETWORK),
    ],
)
def test_kinds_of_messages(text: str, kind: ErrorKind) -> None:
    assert classify_text(text) is kind


def test_no_tracks_means_no_captions(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(FetchError) as error:
        engine(monkeypatch, []).list_tracks(ID)
    assert error.value.message == "This video has no captions."


@pytest.mark.parametrize("kind", list(ErrorKind))
def test_every_error_has_a_plain_message(kind: ErrorKind) -> None:
    message = FetchError(kind, "xyzzy").message
    assert message.endswith(".")
    assert "xyzzy" not in message


def test_only_some_errors_fall_back() -> None:
    kinds = {kind for kind in ErrorKind if FetchError(kind).can_fall_back}
    assert {kind.value for kind in kinds} == {
        "po-token",
        "empty",
        "outdated",
        "youtube-problem",
        "unknown",
    }


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Sign in to confirm you’re not a bot", ErrorKind.BLOCKED),
        ("HTTP Error 429: Too Many Requests", ErrorKind.BLOCKED),
        ("Sign in to confirm your age", ErrorKind.AGE_RESTRICTED),
        ("Premieres in 3 hours", ErrorKind.LIVE),
        ("Video unavailable", ErrorKind.UNAVAILABLE),
        ("[Errno 11001] getaddrinfo failed", ErrorKind.NETWORK),
        ("[WinError 10061] No connection: the machine actively refused it", ErrorKind.NETWORK),
        ("[WinError 10054] An existing connection was forcibly closed", ErrorKind.NETWORK),
        ("This content isn\u2019t available, try again later.", ErrorKind.BLOCKED),
        ("[WinError 10051] tried to reach an unreachable network", ErrorKind.NETWORK),
        ("Remote end closed connection without response", ErrorKind.NETWORK),
        ("odd", ErrorKind.UNKNOWN),
    ],
)
def test_classify_text(text: str, kind: ErrorKind) -> None:
    assert classify_text(text) is kind


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.com/",
        "http://www.youtube.com/",
        "https://www.youtube.com.evil.com/",
        "https://a@www.youtube.com/",
        "https://consent.youtube.com/",
        "",
    ],
)
def test_session_refuses_other_addresses(url: str) -> None:
    with pytest.raises(FetchError):
        check_url(url)


def test_google_block_page_counts_as_blocked() -> None:
    with pytest.raises(FetchError) as error:
        check_url("https://www.google.com/sorry/index?continue=x")
    assert error.value.kind is ErrorKind.BLOCKED


def test_session_checks_and_adds_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    def fake_send(_self: Any, request: Any, **kwargs: Any) -> requests.Response:
        seen.append((request.url, kwargs["timeout"]))
        return requests.Response()

    monkeypatch.setattr(requests.Session, "send", fake_send)
    session = YouTubeSession()
    assert session.trust_env is False
    session.get("https://www.youtube.com/watch")
    assert seen == [("https://www.youtube.com/watch", TIMEOUT_SECONDS)]
    with pytest.raises(FetchError):
        session.get("https://evil.com/")
    assert len(seen) == 1
