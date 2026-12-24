"""Tests for metadata and the yt-dlp client."""

import os
from typing import Any

import pytest
import requests
from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import HTTPError, TransportError
from yt_dlp.utils import DownloadError

from tests.conftest import ID
from tubetext.core import ytdlp as ytdlp_module
from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.metadata import get_metadata
from tubetext.core.ytdlp import YtDlpClient, YtDlpLog, options

URL = f"https://www.youtube.com/watch?v={ID}"
SUBTITLE = "https://www.youtube.com/api/timedtext?v=x&lang=en"


class FakeYdl:
    """Stands in for yt_dlp.YoutubeDL."""

    def __init__(self, answer: Any = None) -> None:
        self.answer = answer
        self.urls: list[str] = []

    def extract_info(self, url: str, download: bool) -> Any:
        assert download is False
        return self._give(url)

    def urlopen(self, url: str) -> Any:
        return self._give(url)

    def close(self) -> None:
        self.urls.append("closed")

    def _give(self, url: str) -> Any:
        self.urls.append(url)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class FakeFile:
    def __init__(self, data: bytes = b"data", url: str = "https://www.youtube.com/x") -> None:
        self.data, self.url = data, url

    def read(self, _size: int) -> bytes:
        return self.data


class FakeResponse:
    def __init__(self, status: int = 200, data: Any = None) -> None:
        self.status, self.data = status, data
        self.reason, self.request, self.url = "reason", None, "https://www.youtube.com"

    def json(self) -> Any:
        return self.data

    def raise_for_status(self) -> None:
        if self.status != 200:
            raise requests.HTTPError(str(self.status))


class FakeSession(requests.Session):
    def __init__(self, response: FakeResponse) -> None:
        super().__init__()
        self.response = response
        self.calls: list[tuple[Any, Any]] = []

    def get(self, url: Any, **kwargs: Any) -> Any:
        self.calls.append((url, kwargs.get("params")))
        return self.response


def client(answer: Any) -> tuple[YtDlpClient, FakeYdl]:
    fake = FakeYdl(answer)
    result = YtDlpClient()
    result._ydl = fake
    return result, fake


def info(**extra: Any) -> dict[str, Any]:
    return {"id": ID, "extractor_key": "Youtube", "title": "T", **extra}


def test_full_details_from_ytdlp() -> None:
    ytdlp, fake = client(
        info(
            channel="C",
            uploader_url="https://www.youtube.com/@c",
            upload_date="20260314",
            duration=5,
            language="en-US",  # not trusted: only the "original" mark counts
            formats=[
                {"language": "en-US", "language_preference": -1},
                {"language": "hi", "language_preference": 10},
                {"language": None, "language_preference": 10},
                "odd",
            ],
            live_status="not_live",
        )
    )
    meta = get_metadata(ID, ytdlp, FakeSession(FakeResponse()))
    assert (meta.title, meta.channel, meta.upload_date) == ("T", "C", "2026-03-14")
    assert (meta.duration, meta.original_audio, meta.is_live) == (5, "hi", False)
    assert fake.urls == [URL]
    ytdlp.info(ID)
    assert fake.urls == [URL]  # remembered, not asked twice
    ytdlp.close()
    assert fake.urls[-1] == "closed"


def test_strange_values_become_unknown() -> None:
    ytdlp, _ = client(info(channel=5, upload_date="soon", duration="long", live_status="is_live"))
    meta = get_metadata(ID, ytdlp, FakeSession(FakeResponse()))
    assert (meta.channel, meta.upload_date, meta.duration) == (None, None, None)
    assert meta.is_live
    ytdlp, _ = client(info(upload_date=20260314))
    assert get_metadata(ID, ytdlp, FakeSession(FakeResponse())).upload_date is None


@pytest.mark.parametrize(
    "answer", [DownloadError("boom"), info(title=None), info(title=f"youtube video #{ID}")]
)
def test_oembed_fallback(answer: Any) -> None:
    ytdlp, _ = client(answer)
    data = {"title": "O", "author_name": "A", "author_url": "https://www.youtube.com/@a"}
    session = FakeSession(FakeResponse(data=data))
    meta = get_metadata(ID, ytdlp, session)
    assert (meta.title, meta.channel, meta.duration) == ("O", "A", None)
    assert session.calls == [
        ("https://www.youtube.com/oembed", {"url": URL, "format": "json"}),
    ]


@pytest.mark.parametrize(
    "response", [FakeResponse(404), FakeResponse(data=[]), FakeResponse(data={"title": ""})]
)
def test_id_only_fallback(response: FakeResponse) -> None:
    ytdlp, _ = client(DownloadError("boom"))
    meta = get_metadata(ID, ytdlp, FakeSession(response))
    assert (meta.title, meta.channel) == (ID, None)


@pytest.mark.parametrize(
    "answer", [None, info(extractor_key="Generic"), info(id="aaaaaaaaaaa"), "text"]
)
def test_answer_for_something_else_is_refused(answer: Any) -> None:
    ytdlp, _ = client(answer)
    with pytest.raises(FetchError):
        ytdlp.info(ID)


def test_errors_are_remembered_and_classified() -> None:
    ytdlp, fake = client(DownloadError("Private video. Sign in"))
    for _ in range(2):
        with pytest.raises(FetchError) as error:
            ytdlp.info(ID)
        assert error.value.kind is ErrorKind.PRIVATE
    assert fake.urls == [URL]


def test_subtitle_is_read() -> None:
    ytdlp, fake = client(FakeFile())
    assert ytdlp.read_subtitle(SUBTITLE) == b"data"
    assert fake.urls == [SUBTITLE]


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.com/api/timedtext",
        "http://www.youtube.com/api/timedtext",
        "https://www.youtube.com/redirect",
        "https://www.youtube.com@evil.com/api/timedtext",
    ],
)
def test_subtitle_from_elsewhere_is_refused(url: str) -> None:
    ytdlp, fake = client(FakeFile())
    with pytest.raises(FetchError):
        ytdlp.read_subtitle(url)
    assert fake.urls == []


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (HTTPError(FakeResponse(429)), ErrorKind.BLOCKED),
        (HTTPError(FakeResponse(500)), ErrorKind.SERVER),
        (HTTPError(FakeResponse(404)), ErrorKind.UNKNOWN),
        (TransportError("no route"), ErrorKind.NETWORK),
        (DownloadError("Private video"), ErrorKind.PRIVATE),
    ],
)
def test_subtitle_errors(answer: Exception, kind: ErrorKind) -> None:
    ytdlp, _ = client(answer)
    with pytest.raises(FetchError) as error:
        ytdlp.read_subtitle(SUBTITLE)
    assert error.value.kind is kind


def test_huge_subtitle_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ytdlp_module, "MAX_SUBTITLE_BYTES", 3)
    ytdlp, _ = client(FakeFile(b"1234"))
    with pytest.raises(FetchError, match="too large"):
        ytdlp.read_subtitle(SUBTITLE)


def test_real_ytdlp_is_locked_down() -> None:
    """Build the real yt-dlp (no network) and check what it loaded."""
    ytdlp = YtDlpClient()
    ydl = ytdlp._client()
    assert os.environ["YTDLP_NO_PLUGINS"] == "1"
    assert list(ydl._ies) == ["Youtube"]
    assert ydl._js_runtimes == {}
    assert ydl.params["remote_components"] == set()
    assert ydl.proxies == {"all": "__noproxy__"}
    assert not ydl.cache.enabled
    assert len(ydl.cookiejar) == 0
    ytdlp.close()


def test_log_remembers_problems() -> None:
    log = YtDlpLog()
    log.debug("x")
    log.info("x")
    log.warning("w")
    log.error("e")
    assert log.problems == ["w", "e"]
    assert "exec" not in options(log)


@pytest.mark.parametrize(
    "problems", ["Sign in to confirm you’re not a bot", "HTTP Error 429: Too Many Requests"]
)
def test_blocked_details_stop_the_video(problems: str) -> None:
    """No oEmbed request after a block (DECISIONS D42)."""
    ytdlp, fake = client(info(title=None))
    real = fake.extract_info

    def warn_then_answer(url: str, download: bool) -> Any:
        ytdlp._logger.warning(problems)
        return real(url, download)

    fake.extract_info = warn_then_answer  # type: ignore[method-assign]
    session = FakeSession(FakeResponse(data={"title": "O"}))
    with pytest.raises(FetchError) as error:
        get_metadata(ID, ytdlp, session)
    assert error.value.kind is ErrorKind.BLOCKED
    assert session.calls == []


@pytest.mark.parametrize(
    ("warning", "kind"),
    [
        ("HTTP Error 429: Too Many Requests", ErrorKind.BLOCKED),
        ("HTTP Error 503: Service Unavailable", ErrorKind.SERVER),
        ("The read operation timed out", ErrorKind.NETWORK),
        ("something small", ErrorKind.OUTDATED),
        ("This video is private", ErrorKind.OUTDATED),
    ],
)
def test_the_reason_can_be_in_a_warning(warning: str, kind: ErrorKind) -> None:
    """yt-dlp's last message says only that no answer could be read."""
    ytdlp, fake = client(None)

    def warn_then_fail(url: str, download: bool) -> Any:
        fake.urls.append(url)
        ytdlp._logger.warning(warning)
        raise DownloadError("Failed to extract any player response; please report this issue")

    fake.extract_info = warn_then_fail  # type: ignore[method-assign]
    with pytest.raises(FetchError) as error:
        ytdlp.info(ID)
    assert error.value.kind is kind


def test_blocked_details_error_stops_the_video() -> None:
    ytdlp, _ = client(DownloadError("HTTP Error 429: Too Many Requests"))
    session = FakeSession(FakeResponse(data={"title": "O"}))
    with pytest.raises(FetchError):
        get_metadata(ID, ytdlp, session)
    assert session.calls == []


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        ("https://evil.com/x", ErrorKind.UNKNOWN),
        ("http://www.youtube.com/x", ErrorKind.UNKNOWN),
        ("https://www.google.com/sorry/index", ErrorKind.BLOCKED),
    ],
)
def test_captions_from_another_address_are_not_used(url: str, kind: ErrorKind) -> None:
    client = YtDlpClient()
    client._ydl = FakeYdl(FakeFile(b"evil", url))
    with pytest.raises(FetchError) as error:
        client.read_subtitle("https://www.youtube.com/api/timedtext?v=x")
    assert error.value.kind is kind


@pytest.mark.parametrize(
    ("came_from", "kind"),
    [
        ("https://www.youtube.com/watch?v=x", None),
        ("https://consent.youtube.com/m", None),
        ("https://rr1.googlevideo.com/x", None),
        ("https://evil.com/", ErrorKind.UNKNOWN),
        ("https://notyoutube.com/", ErrorKind.UNKNOWN),
        ("http://m.youtube.com/", ErrorKind.UNKNOWN),
        ("http://127.0.0.1/", ErrorKind.UNKNOWN),
        ("https://www.google.com/sorry/index", ErrorKind.BLOCKED),
    ],
)
def test_a_video_page_is_not_led_away(
    monkeypatch: pytest.MonkeyPatch, came_from: str, kind: ErrorKind | None
) -> None:
    answer = FakeResponse()
    answer.url = came_from
    monkeypatch.setattr(ytdlp_module.yt_dlp.YoutubeDL, "urlopen", lambda *_: answer)
    ydl = YtDlpClient()._client()
    for request in ("https://www.youtube.com/watch?v=x", Request("https://www.youtube.com/x")):
        if kind is None:
            assert ydl.urlopen(request) is answer
        else:
            with pytest.raises(FetchError) as error:
                ydl.urlopen(request)
            assert error.value.kind is kind
    answer.url = "https://i.ytimg.com/x"  # asked for by yt-dlp itself, and not redirected
    assert ydl.urlopen("https://i.ytimg.com/x") is answer
