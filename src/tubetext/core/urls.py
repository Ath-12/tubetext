"""Parse and validate YouTube links into video IDs.

Only the 11-character video ID ever leaves this module. User-typed links are
never passed on to the engines (SECURITY S2).
"""

import re
from dataclasses import dataclass
from urllib.parse import SplitResult, parse_qs, urlsplit

PLAYLIST_MESSAGE = "Playlists aren't supported yet — paste the individual video links."

_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_WATCH_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
_SHORT_HOSTS = {"youtu.be"}
_EMBED_HOSTS = {"youtube-nocookie.com", "www.youtube-nocookie.com"}
_ID_PATHS = {"shorts", "live", "embed", "v"}
# These path words are 11 characters long but are not video IDs.
_NOT_VIDEO_IDS = {"videoseries", "live_stream"}
_MAX_ECHO = 100


class LinkError(ValueError):
    """A link that can't be used. The message is safe to show to the user."""


@dataclass(frozen=True)
class ParsedLinks:
    """The unique video IDs found, in order, and a message for every bad link."""

    video_ids: tuple[str, ...]
    errors: tuple[str, ...]


def canonical_url(video_id: str) -> str:
    """Return the one URL form the engines may receive."""
    if not is_video_id(video_id):
        raise LinkError("Not a valid YouTube video ID.")
    return f"https://www.youtube.com/watch?v={video_id}"


def is_video_id(text: str) -> bool:
    """Return True if ``text`` has the exact shape of a video ID."""
    return _VIDEO_ID.fullmatch(text) is not None


def split_links(text: str) -> list[str]:
    """Split pasted text into links, on white space and commas.

    Lines starting with # are notes, not links, and are ignored.
    """
    kept = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    parts = (part.strip("<>\"'") for part in re.split(r"[\s,]+", kept))
    return [part for part in parts if part]


def parse_links(text: str) -> ParsedLinks:
    """Find every video ID in pasted text. Duplicates are kept once."""
    video_ids: dict[str, None] = {}
    errors: list[str] = []
    for link in split_links(text):
        try:
            video_ids[parse_video_id(link)] = None
        except LinkError as error:
            errors.append(str(error))
    return ParsedLinks(tuple(video_ids), tuple(errors))


def parse_video_id(link: str) -> str:
    """Return the video ID in one link, or raise LinkError."""
    link = link.strip()
    if is_video_id(link) and link not in _NOT_VIDEO_IDS:
        return link
    parts = _split_url(link)
    host = (parts.hostname or "").lower()
    path = [piece for piece in parts.path.split("/") if piece]
    if host in _SHORT_HOSTS:
        candidate = path[0] if len(path) == 1 else ""
    elif host in _WATCH_HOSTS:
        candidate = _id_from_youtube(parts, path)
    elif host in _EMBED_HOSTS:
        candidate = path[1] if len(path) == 2 and path[0] == "embed" else ""
    else:
        raise _not_a_video(link)
    if candidate in _NOT_VIDEO_IDS and "list=" in parts.query:
        raise LinkError(PLAYLIST_MESSAGE)
    if not is_video_id(candidate) or candidate in _NOT_VIDEO_IDS:
        raise _not_a_video(link)
    return candidate


def _split_url(link: str) -> SplitResult:
    """Split a link into parts, refusing anything that could hide another host."""
    if not link.isascii() or not link.isprintable() or "\\" in link or " " in link:
        raise _not_a_video(link)
    try:
        parts = urlsplit(link if "://" in link else f"https://{link}")
        port = parts.port
    except ValueError:
        raise _not_a_video(link) from None
    if parts.scheme not in {"http", "https"} or "@" in parts.netloc or port not in {None, 80, 443}:
        raise _not_a_video(link)
    return parts


def _id_from_youtube(parts: SplitResult, path: list[str]) -> str:
    """Return the candidate ID from a youtube.com link, or an empty string."""
    query = parse_qs(parts.query)
    if path == ["playlist"] or (path == ["watch"] and "list" in query and "v" not in query):
        raise LinkError(PLAYLIST_MESSAGE)
    if path == ["watch"]:
        values = query.get("v", [])
        return values[0] if len(values) == 1 else ""
    if len(path) == 2 and path[0] in _ID_PATHS:
        return path[1]
    return ""


def _not_a_video(link: str) -> LinkError:
    shown = "".join(char if char.isprintable() else "?" for char in link)
    if len(shown) > _MAX_ECHO:
        shown = shown[:_MAX_ECHO] + "…"
    return LinkError(f"Not a YouTube video link: {shown}")
