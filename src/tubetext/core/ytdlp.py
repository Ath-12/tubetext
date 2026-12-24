"""The only place that talks to yt-dlp, locked down per SECURITY S2 and DECISIONS D17."""

import logging
import os
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

# Must be set before yt-dlp is used: never load plugins from the user's folders.
os.environ["YTDLP_NO_PLUGINS"] = "1"

import yt_dlp  # noqa: E402
from yt_dlp.networking.exceptions import HTTPError, TransportError  # noqa: E402
from yt_dlp.utils import YoutubeDLError  # noqa: E402

from tubetext.core.errors import ErrorKind, FetchError, classify_text  # noqa: E402
from tubetext.core.network import TIMEOUT_SECONDS, check_url  # noqa: E402
from tubetext.core.urls import canonical_url, playlist_url  # noqa: E402

_log = logging.getLogger("tubetext.ytdlp")
MAX_SUBTITLE_BYTES = 20_000_000
MAX_LISTED = 1000  # videos of one playlist; YouTube hands out about 100 per request
MAX_LIST_REQUESTS = 25  # a stop for the unexpected; 1,000 videos need about 11

Info = dict[str, Any]
CUT_SHORT = "_tubetext_cut_short"  # our own note in the answer: videos may be missing


class YtDlpLog:
    """Send yt-dlp's messages to our log, and remember the latest problems."""

    def __init__(self) -> None:
        """Start with no problems."""
        self.problems: list[str] = []

    def debug(self, message: str) -> None:
        """Ignore chatter."""

    def info(self, message: str) -> None:
        """Ignore chatter."""

    def warning(self, message: str) -> None:
        """Log and remember a warning."""
        self._keep(message)

    def error(self, message: str) -> None:
        """Log and remember an error."""
        self._keep(message)

    def _keep(self, message: str) -> None:
        _log.warning("yt-dlp: %s", message)
        self.problems.append(message)


def options(logger: YtDlpLog) -> dict[str, Any]:
    """Return the yt-dlp options. Nothing is written to disk and no program is run."""
    return {
        "allowed_extractors": ["youtube"],
        "skip_download": True,
        "noplaylist": True,
        "writeautomaticsub": True,  # only makes yt-dlp list translated tracks
        "ignore_no_formats_error": True,
        "quiet": True,
        "logger": logger,
        "noprogress": True,
        "socket_timeout": TIMEOUT_SECONDS,
        "retries": 0,
        "extractor_retries": 0,
        "proxy": "",  # ignore environment proxies
        "usenetrc": False,
        "cachedir": False,
        "cookiefile": None,
        "cookiesfrombrowser": None,
        "js_runtimes": {},
        "remote_components": set(),
        "postprocessors": [],
    }


class YtDlpClient:
    """Fetch video details and caption files with yt-dlp."""

    def __init__(self) -> None:
        """Create the client. yt-dlp itself is set up on first use."""
        self._logger = YtDlpLog()
        self._ydl: Any = None
        self._cached: tuple[str, Info | FetchError] | None = None

    def info(self, video_id: str) -> Info:
        """Return yt-dlp's details for a video. The latest answer is remembered."""
        if self._cached is None or self._cached[0] != video_id:
            try:
                self._cached = (video_id, self._extract(video_id))
            except FetchError as error:
                self._cached = (video_id, error)
        answer = self._cached[1]
        if isinstance(answer, FetchError):
            raise answer
        return answer

    @property
    def problems(self) -> str:
        """Everything yt-dlp complained about for the latest video."""
        return "\n".join(self._logger.problems)

    def read_subtitle(self, url: str) -> bytes:
        """Download one caption file into memory."""
        parts = urlsplit(url)
        address = (parts.scheme, parts.netloc, parts.path)
        if address != ("https", "www.youtube.com", "/api/timedtext"):
            raise FetchError(ErrorKind.UNKNOWN, f"address not allowed: {parts.netloc}")
        try:
            answer = self._client().urlopen(url)
            check_url(answer.url)  # where redirects ended
            data: bytes = answer.read(MAX_SUBTITLE_BYTES + 1)
        except HTTPError as error:
            kind = classify_text(f"HTTP Error {error.status}")
            raise FetchError(kind, f"HTTP {error.status}") from error
        except TransportError as error:
            raise FetchError(ErrorKind.NETWORK, str(error)) from error
        except YoutubeDLError as error:
            raise FetchError(classify_text(str(error)), str(error)) from error
        if len(data) > MAX_SUBTITLE_BYTES:
            raise FetchError(ErrorKind.UNKNOWN, "caption file too large")
        return data

    def close(self) -> None:
        """Close network connections."""
        if self._ydl is not None:
            self._ydl.close()
            self._ydl = None

    def _kind_of(self, error: YoutubeDLError) -> ErrorKind:
        """Return the kind of error. The reason can be in a warning before the last message."""
        kind = classify_text(str(error))
        if kind in {ErrorKind.UNKNOWN, ErrorKind.OUTDATED}:
            before = classify_text(self.problems)
            if before in {*_INCOMPLETE, ErrorKind.SERVER}:
                return before
        return kind

    def _client(self) -> Any:  # noqa: ANN401 - yt-dlp has no type hints
        if self._ydl is None:
            self._ydl = yt_dlp.YoutubeDL(options(self._logger))
            self._ydl.urlopen = _not_led_away(self._ydl.urlopen)
        return self._ydl

    def _extract(self, video_id: str) -> Info:
        url = canonical_url(video_id)
        self._logger.problems.clear()
        try:
            info = self._client().extract_info(url, download=False)
        except YoutubeDLError as error:
            raise FetchError(self._kind_of(error), str(error)) from error
        if (
            not isinstance(info, dict)
            or info.get("extractor_key") != "Youtube"
            or info.get("id") != video_id
        ):
            raise FetchError(ErrorKind.UNKNOWN, "yt-dlp answered for something else")
        return info


def playlist_options(logger: YtDlpLog) -> dict[str, Any]:
    """Return the options for listing a playlist: names and IDs only, no video is opened."""
    return {
        **options(logger),
        "allowed_extractors": ["youtube:tab"],
        "noplaylist": False,
        "extract_flat": True,
        "playlist_items": f"1:{MAX_LISTED}",
        "sleep_interval_requests": 1,  # seconds between the pages of a long playlist
        # Saves a request; and never follow a redirect to something else.
        "compat_opts": ["no-youtube-unavailable-videos", "no-youtube-channel-redirect"],
    }


def list_playlist(playlist_id: str) -> Info:
    """Return yt-dlp's list of a playlist, at most MAX_LISTED videos."""
    url = playlist_url(playlist_id)
    logger = YtDlpLog()
    client = yt_dlp.YoutubeDL(playlist_options(logger))
    client.urlopen = _limited(client.urlopen)
    try:
        info = client.extract_info(url, download=False)
    except YoutubeDLError as error:
        raise FetchError(_playlist_problem(str(error)), str(error)) from error
    finally:
        client.close()
    # A refused later page is only a warning for yt-dlp, but the list is not complete then.
    problems = "\n".join(logger.problems)
    if (kind := classify_text(problems)) in _INCOMPLETE:
        raise FetchError(kind, "the playlist could not be read to the end")
    if not isinstance(info, dict) or info.get("_type") != "playlist":
        raise FetchError(ErrorKind.NO_PLAYLIST, "yt-dlp found no playlist")
    if info.get("extractor_key") != "YoutubeTab" or info.get("id") != playlist_id:
        raise FetchError(ErrorKind.UNKNOWN, "yt-dlp answered for something else")
    _log.info("%s: listed", playlist_id)
    # yt-dlp may ask for a second page of a playlist that has only a few videos, and an empty
    # answer is right then. After a (nearly) full page of 100, videos may be missing.
    empty_page = "incomplete data" in problems.lower()
    cut_short = empty_page and len(info.get("entries") or ()) >= _NEARLY_FULL_PAGE
    return {**info, CUT_SHORT: cut_short}


_NEARLY_FULL_PAGE = 50
_YOUTUBE_FAMILY = (".youtube.com", ".googlevideo.com")
_INCOMPLETE = {ErrorKind.BLOCKED, ErrorKind.NETWORK}


def _playlist_problem(text: str) -> ErrorKind:
    """Tell a hidden or deleted playlist apart from other failures."""
    kind = classify_text(text)
    if kind in {*_INCOMPLETE, ErrorKind.SERVER}:
        return kind
    hidden = ("does not exist", "unviewable", "youtube said", "private", "unable to recognize")
    if any(phrase in text.lower() for phrase in hidden):
        return ErrorKind.NO_PLAYLIST
    if kind in {ErrorKind.UNKNOWN, ErrorKind.OUTDATED}:
        return kind
    return ErrorKind.NO_PLAYLIST


def _not_led_away(send: Callable[[Any], Any]) -> Callable[[Any], Any]:
    """Wrap yt-dlp's only way out: an answer from another host than the asked one is checked.

    Only then, so that this can't stop a download that isn't redirected (S2).
    """

    def checked(request: Any) -> Any:  # noqa: ANN401 - yt-dlp has no type hints
        response = send(request)
        asked = urlsplit(request if isinstance(request, str) else request.url)
        came = urlsplit(response.url or "")
        same = (asked.scheme, asked.hostname) == (came.scheme, came.hostname)
        own = came.scheme == "https" and f".{came.hostname}".endswith(_YOUTUBE_FAMILY)
        if not same and not own:
            check_url(response.url or "")  # says so if it is Google's block page
        return response

    return checked


def _limited(send: Callable[[Any], Any]) -> Callable[[Any], Any]:
    """Wrap yt-dlp's only way out: YouTube's hosts only, and not without end (S2, S6)."""
    sent = 0

    def limited(request: Any) -> Any:  # noqa: ANN401 - yt-dlp has no type hints
        nonlocal sent
        sent += 1
        if sent > MAX_LIST_REQUESTS:
            raise FetchError(ErrorKind.UNKNOWN, f"more than {MAX_LIST_REQUESTS} pages")
        check_url(request if isinstance(request, str) else request.url)
        _log.info("playlist request %d", sent)
        response = send(request)
        check_url(response.url)  # where redirects ended
        return response

    return limited
