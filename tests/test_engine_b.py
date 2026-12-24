"""Tests for engine B (yt-dlp)."""

import json
from typing import Any

import pytest

from tests.conftest import ID
from tubetext.core.engines import EngineB, parse_json3
from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.ytdlp import YtDlpClient

BASE = f"https://www.youtube.com/api/timedtext?v={ID}&fmt=json3"


class FakeClient(YtDlpClient):
    """A yt-dlp client with fixed answers."""

    def __init__(self, info: Any, data: bytes | None = None, problems: str = "") -> None:
        super().__init__()
        self.answer = info
        self.data = captions("text") if data is None else data
        self.read: list[str] = []
        self._logger.problems = [problems]

    def info(self, video_id: str) -> Any:
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def read_subtitle(self, url: str) -> bytes:
        self.read.append(url)
        return self.data


def captions(*texts: str) -> bytes:
    events = [
        {"tStartMs": position * 1500, "segs": [{"utf8": text}]}
        for position, text in enumerate(texts)
    ]
    return json.dumps({"events": events}).encode()


def entry(query: str, name: str) -> list[dict[str, str]]:
    return [
        {"ext": "vtt", "url": f"{BASE}&{query}&x=vtt", "name": name},
        {"ext": "json3", "url": f"{BASE}&{query}", "name": name},
    ]


INFO = {
    "subtitles": {
        "en-hash": entry("lang=en-GB", "English (UK)"),
        "live_chat": [{"ext": "json", "url": "https://www.youtube.com/live_chat"}],
    },
    "automatic_captions": {
        "hi-orig": entry("lang=hi&kind=asr", "Hindi (Original)"),
        "hi": entry("lang=hi&kind=asr", "Hindi"),
        "en": entry("lang=hi&kind=asr&tlang=en", "English"),
        "fr-en-GB": entry("lang=en-GB&tlang=fr", "French from English"),
    },
}


def test_tracks() -> None:
    client = FakeClient(INFO)
    manual, auto = EngineB(client).list_tracks(ID)
    assert (manual.language, manual.language_name) == ("en-GB", "English (UK)")
    assert not manual.is_generated
    assert manual.fetch_english is None
    assert (auto.language, auto.language_name, auto.is_generated) == ("hi", "Hindi", True)
    assert auto.fetch()[0].text == "text"
    assert auto.fetch_english is not None
    auto.fetch_english()
    assert client.read == [f"{BASE}&lang=hi&kind=asr", f"{BASE}&lang=hi&kind=asr&tlang=en"]


@pytest.mark.parametrize(
    ("problems", "kind"),
    [
        ("", ErrorKind.NO_CAPTIONS),
        ("Some other warning", ErrorKind.NO_CAPTIONS),
        ("missing subtitles because a PO token was not provided", ErrorKind.PO_TOKEN),
        ("Sign in to confirm you're not a bot", ErrorKind.BLOCKED),
        (
            "This content isn't available, try again later. The current session has been "
            "rate-limited by YouTube for up to an hour.",
            ErrorKind.BLOCKED,
        ),
        ("Please sign in. Use --cookies-from-browser", ErrorKind.UNKNOWN),
        ("Your IP is likely being blocked by Youtube", ErrorKind.BLOCKED),
        ("Error. YouTube is requiring a captcha challenge before playback", ErrorKind.BLOCKED),
        ("This video is private", ErrorKind.PRIVATE),
    ],
)
@pytest.mark.parametrize("info", [{}, {"subtitles": None, "automatic_captions": {"en": None}}])
def test_no_tracks(info: Any, problems: str, kind: ErrorKind) -> None:
    with pytest.raises(FetchError) as error:
        EngineB(FakeClient(info, problems=problems)).list_tracks(ID)
    assert error.value.kind is kind


def test_info_errors_pass_through() -> None:
    with pytest.raises(FetchError) as error:
        EngineB(FakeClient(FetchError(ErrorKind.PRIVATE))).list_tracks(ID)
    assert error.value.kind is ErrorKind.PRIVATE


def test_parse_json3() -> None:
    data = {
        "events": [
            {"tStartMs": 0, "dDurationMs": 5, "wpWinPosId": 1},
            {"tStartMs": 1500, "segs": [{"utf8": "Hello"}, {"utf8": " world"}]},
            {"tStartMs": 1600, "segs": [{"utf8": "\n"}], "aAppend": 1},
            {"tStartMs": 3000, "segs": [{"utf8": "नमस्ते"}]},
        ]
    }
    result = parse_json3(json.dumps(data).encode())
    found = [(segment.start, segment.text) for segment in result]
    assert found == [(1.5, "Hello world"), (3.0, "नमस्ते")]


@pytest.mark.parametrize(
    ("value", "expected"),
    [(2500, 2.5), (0, None), (-1, None), ("x", None), (True, None), (10**400, None)],
)
def test_json3_durations(value: object, expected: float | None) -> None:
    event = {"tStartMs": 0, "dDurationMs": value, "segs": [{"utf8": "a"}]}
    (segment,) = parse_json3(json.dumps({"events": [event]}).encode())
    assert segment.duration == expected


def test_infinite_durations_are_unknown() -> None:
    data = b'{"events": [{"tStartMs": 0, "dDurationMs": 1e999, "segs": [{"utf8": "a"}]}]}'
    assert parse_json3(data)[0].duration is None


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        (b"", ErrorKind.EMPTY),
        (b"<html>secret</html>", ErrorKind.OUTDATED),
        (b'<html><a href="https://www.google.com/sorry/index">secret</a>', ErrorKind.BLOCKED),
        (b'  <!doctype html><div class="g-recaptcha">secret</div>', ErrorKind.BLOCKED),
        (b"[]", ErrorKind.OUTDATED),
        (b'{"events": [5]}', ErrorKind.OUTDATED),
        (b'{"events": null}', ErrorKind.OUTDATED),
        (b"\xff\xfe\x00", ErrorKind.OUTDATED),
    ],
)
def test_bad_json3(data: bytes, kind: ErrorKind) -> None:
    with pytest.raises(FetchError) as error:
        parse_json3(data)
    assert error.value.kind is kind
    assert "secret" not in str(error.value)


def test_empty_captions() -> None:
    track = EngineB(FakeClient(INFO, b'{"events": []}')).list_tracks(ID)[0]
    with pytest.raises(FetchError) as error:
        track.fetch()
    assert error.value.kind is ErrorKind.EMPTY
