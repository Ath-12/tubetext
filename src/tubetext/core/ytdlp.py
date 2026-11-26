"""The only place that talks to yt-dlp, locked down per SECURITY S2 and DECISIONS D17."""

import logging
import os
from typing import Any
from urllib.parse import urlsplit

# Must be set before yt-dlp is used: never load plugins from the user's folders.
os.environ["YTDLP_NO_PLUGINS"] = "1"

import yt_dlp  # noqa: E402
from yt_dlp.networking.exceptions import HTTPError, TransportError  # noqa: E402
from yt_dlp.utils import YoutubeDLError  # noqa: E402

from tubetext.core.errors import ErrorKind, FetchError, classify_text  # noqa: E402
from tubetext.core.network import TIMEOUT_SECONDS  # noqa: E402
from tubetext.core.urls import canonical_url  # noqa: E402

_log = logging.getLogger("tubetext.ytdlp")
MAX_SUBTITLE_BYTES = 20_000_000

Info = dict[str, Any]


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
            data: bytes = self._client().urlopen(url).read(MAX_SUBTITLE_BYTES + 1)
        except HTTPError as error:
            kind = ErrorKind.BLOCKED if error.status == 429 else ErrorKind.UNKNOWN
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

    def _client(self) -> Any:  # noqa: ANN401 - yt-dlp has no type hints
        if self._ydl is None:
            self._ydl = yt_dlp.YoutubeDL(options(self._logger))
        return self._ydl

    def _extract(self, video_id: str) -> Info:
        url = canonical_url(video_id)
        self._logger.problems.clear()
        try:
            info = self._client().extract_info(url, download=False)
        except YoutubeDLError as error:
            raise FetchError(classify_text(str(error)), str(error)) from error
        if (
            not isinstance(info, dict)
            or info.get("extractor_key") != "Youtube"
            or info.get("id") != video_id
        ):
            raise FetchError(ErrorKind.UNKNOWN, "yt-dlp answered for something else")
        return info
