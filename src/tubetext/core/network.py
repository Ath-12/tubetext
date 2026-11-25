"""The only HTTP sessions TubeText makes itself. They enforce SECURITY S2."""

from typing import Any
from urllib.parse import urlsplit

import requests

from tubetext.core.errors import ErrorKind, FetchError

TIMEOUT_SECONDS = 20
YOUTUBE_HOSTS = frozenset(
    {"youtube.com", "www.youtube.com", "m.youtube.com", "youtubei.googleapis.com"}
)
GOOGLE_TRANSLATE_HOSTS = frozenset({"translate.googleapis.com"})
ALLOWED_HOSTS = YOUTUBE_HOSTS


class LockedSession(requests.Session):
    """A session that only talks to the given hosts over HTTPS, with a timeout.

    Cookies stay in memory. Environment proxies and ``.netrc`` are ignored.
    """

    def __init__(self, allowed_hosts: frozenset[str] = YOUTUBE_HOSTS) -> None:
        """Create the session for ``allowed_hosts`` only."""
        super().__init__()
        self.trust_env = False
        self.allowed_hosts = allowed_hosts

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:  # noqa: ANN401
        """Check the address, also of every redirect, before sending."""
        check_url(request.url or "", self.allowed_hosts)
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = TIMEOUT_SECONDS
        return super().send(request, **kwargs)


class YouTubeSession(LockedSession):
    """A locked session for YouTube."""

    def __init__(self) -> None:
        """Create the session."""
        super().__init__(YOUTUBE_HOSTS)


def check_url(url: str, allowed_hosts: frozenset[str] = YOUTUBE_HOSTS) -> None:
    """Raise FetchError unless ``url`` is an allowed HTTPS address."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host.endswith(".google.com") and parts.path.startswith("/sorry"):
        raise FetchError(ErrorKind.BLOCKED, "redirected to Google's block page")
    if parts.scheme != "https" or host not in allowed_hosts or parts.username is not None:
        raise FetchError(ErrorKind.UNKNOWN, f"address not allowed: {parts.scheme}://{host}")
