"""The only HTTP session TubeText makes itself. It enforces SECURITY S2."""

from typing import Any
from urllib.parse import urlsplit

import requests

from tubetext.core.errors import ErrorKind, FetchError

TIMEOUT_SECONDS = 20
ALLOWED_HOSTS = frozenset(
    {"youtube.com", "www.youtube.com", "m.youtube.com", "youtubei.googleapis.com"}
)


class YouTubeSession(requests.Session):
    """A session that only talks to YouTube over HTTPS, with a timeout.

    Cookies stay in memory. Environment proxies and ``.netrc`` are ignored.
    """

    def __init__(self) -> None:
        """Create the session."""
        super().__init__()
        self.trust_env = False

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:  # noqa: ANN401
        """Check the address, also of every redirect, before sending."""
        check_url(request.url or "")
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = TIMEOUT_SECONDS
        return super().send(request, **kwargs)


def check_url(url: str) -> None:
    """Raise FetchError unless ``url`` is an allowed YouTube address."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host.endswith(".google.com") and parts.path.startswith("/sorry"):
        raise FetchError(ErrorKind.BLOCKED, "redirected to Google's block page")
    if parts.scheme != "https" or host not in ALLOWED_HOSTS or parts.username is not None:
        raise FetchError(ErrorKind.UNKNOWN, f"address not allowed: {parts.scheme}://{host}")
