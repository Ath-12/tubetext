"""Error types and their plain-English messages."""

from enum import Enum


class ErrorKind(Enum):
    """Why a video could not be fetched."""

    UNAVAILABLE = "unavailable"
    PRIVATE = "private"
    AGE_RESTRICTED = "age-restricted"
    MEMBERS_ONLY = "members-only"
    NO_CAPTIONS = "no-captions"
    LIVE = "live"
    BLOCKED = "blocked"
    NETWORK = "network"
    PO_TOKEN = "po-token"  # noqa: S105 - the name of an error, not a secret
    EMPTY = "empty"
    TRANSLATOR = "translator"
    UNCLEAR_LANGUAGE = "unclear-language"
    NO_PLAYLIST = "no-playlist"
    EMPTY_PLAYLIST = "empty-playlist"
    UNKNOWN = "unknown"


BLOCKED_MESSAGE = (
    "YouTube is temporarily blocking requests from your internet connection. "
    "Wait 30–60 minutes or switch network (e.g. phone hotspot), then try again."
)
NO_ENGLISH_MESSAGE = "English translation not available for this video."
GOOGLE_REFUSED_MESSAGE = (
    "Google Translate isn't answering right now, so there is no English version yet. "
    "Run this again later: only the English version will be fetched."
)
ENGLISH_REFUSED_MESSAGE = (
    "YouTube is refusing translations right now, so there is no English version yet. "
    "Run this again in an hour or so: only the English version will be fetched."
)

_MESSAGES = {
    ErrorKind.UNAVAILABLE: "This video is unavailable or has been removed.",
    ErrorKind.PRIVATE: "This video is private.",
    ErrorKind.AGE_RESTRICTED: "This video is age-restricted, so its captions can't be read.",
    ErrorKind.MEMBERS_ONLY: "This video is for channel members only.",
    ErrorKind.NO_CAPTIONS: "This video has no captions.",
    ErrorKind.LIVE: "This video is live or hasn't started yet. Try again after it ends.",
    ErrorKind.BLOCKED: BLOCKED_MESSAGE,
    ErrorKind.NETWORK: "YouTube can't be reached. Check your internet connection and try again.",
    ErrorKind.PO_TOKEN: "YouTube didn't give out the captions of this video.",
    ErrorKind.EMPTY: "YouTube returned an empty transcript. Try again later.",
    ErrorKind.TRANSLATOR: "Google Translate didn't answer.",
    ErrorKind.UNCLEAR_LANGUAGE: (
        "This video is dubbed and YouTube didn't say which language is the original. "
        "Try again later."
    ),
    ErrorKind.NO_PLAYLIST: (
        "YouTube doesn't show this playlist. It may be private or deleted. "
        "If it is yours, set it to unlisted or public."
    ),
    ErrorKind.EMPTY_PLAYLIST: "This playlist has no videos that can be seen.",
    ErrorKind.UNKNOWN: "Something unexpected went wrong. The log file has the details.",
}

# Only these are worth a second try with the other engine (SPEC 6.2).
_FALLBACK_KINDS = {ErrorKind.PO_TOKEN, ErrorKind.EMPTY, ErrorKind.UNKNOWN}

# The first match wins, so the order matters.
_PHRASES: tuple[tuple[ErrorKind, tuple[str, ...]], ...] = (
    (ErrorKind.BLOCKED, ("not a bot", "too many requests", "http error 429", "429 client error")),
    (ErrorKind.PRIVATE, ("private video", "video is private")),
    (
        ErrorKind.MEMBERS_ONLY,
        ("members-only", "members only", "join this channel", "channel's members"),
    ),
    (
        ErrorKind.AGE_RESTRICTED,
        ("confirm your age", "age-restricted", "age restricted", "inappropriate for some users"),
    ),
    (
        ErrorKind.LIVE,
        ("live event will begin", "premieres in", "premiere will begin", "live stream is offline"),
    ),
    (
        ErrorKind.UNAVAILABLE,
        (
            "video unavailable",
            "video is unavailable",
            "video is not available",
            "no longer available",
            "has been removed",
            "not made this video available",
            "account associated with this video",
        ),
    ),
    (
        ErrorKind.NETWORK,
        (
            "getaddrinfo",
            "failed to resolve",
            "timed out",
            "connection refused",
            "connection aborted",
            "connection reset",
            "network is unreachable",
        ),
    ),
)


class FetchError(Exception):
    """A video could not be fetched. ``message`` is safe to show to the user."""

    def __init__(self, kind: ErrorKind, detail: str = "") -> None:
        """Store the kind for the user and the detail for the log."""
        super().__init__(f"{kind.value}: {detail}" if detail else kind.value)
        self.kind = kind

    @property
    def message(self) -> str:
        """The plain-English message."""
        return _MESSAGES[self.kind]

    @property
    def can_fall_back(self) -> bool:
        """Whether the other engine may succeed where this one failed."""
        return self.kind in _FALLBACK_KINDS


def classify_text(text: str) -> ErrorKind:
    """Guess the kind of error from an English message by YouTube or a library."""
    lowered = text.lower().replace("’", "'")
    for kind, phrases in _PHRASES:
        if any(phrase in lowered for phrase in phrases):
            return kind
    return ErrorKind.UNKNOWN
