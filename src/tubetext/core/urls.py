"""Parse and validate YouTube links into video IDs and playlist IDs.

Only checked IDs ever leave this module. User-typed links are never passed on
to the engines (SECURITY S2).
"""

import contextlib
import re
from dataclasses import dataclass
from urllib.parse import SplitResult, parse_qs, urlsplit

PLAYLIST_MESSAGE = "This is a link to a playlist, not to a video."
MIX_MESSAGE = (
    "YouTube makes up mixes on the fly and they never end, so they can't be saved. "
    "Put the videos you want into a playlist of your own and use its link."
)
LOGIN_MESSAGE = (
    "Watch Later and Liked videos can only be seen when signed in, and TubeText never signs in. "
    "Put the videos into an unlisted playlist and use its link."
)

_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_RECORDING_ID = re.compile(r"rec-[0-9a-f]{12}")  # longer than a video ID, so never mistaken for one
_PLAYLIST_ID = re.compile(r"(?:PL|UU|FL|EC|PU|OLAK5uy_)[A-Za-z0-9_-]{10,64}")
_LOGIN_LISTS = {"WL", "LL", "LM"}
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
    """What was found, in order and without duplicates, and a message for every bad link.

    ``offered`` lists playlists that came along with a link to one of their videos
    (``watch?v=…&list=…``). Only the video is taken unless the user asks for more.
    """

    video_ids: tuple[str, ...]
    errors: tuple[str, ...]
    playlist_ids: tuple[str, ...] = ()
    offered: tuple[str, ...] = ()


def canonical_url(video_id: str) -> str:
    """Return the one URL form the engines may receive."""
    if not is_video_id(video_id):
        raise LinkError("Not a valid YouTube video ID.")
    return f"https://www.youtube.com/watch?v={video_id}"


def moment_url(video_id: str, seconds: int, *, short: bool = False) -> str:
    """Return the link that starts a video at a certain second."""
    if short:
        return f"https://youtu.be/{video_id}?t={seconds}"
    return f"{canonical_url(video_id)}&t={seconds}s"


def playlist_url(playlist_id: str) -> str:
    """Return the one address form a playlist is listed with."""
    return f"https://www.youtube.com/playlist?list={check_playlist_id(playlist_id)}"


def check_playlist_id(text: str) -> str:
    """Return ``text`` if it is the ID of a playlist that can be listed, or raise LinkError."""
    if text.startswith(("RD", "UL")):
        raise LinkError(MIX_MESSAGE)
    if text in _LOGIN_LISTS:
        raise LinkError(LOGIN_MESSAGE)
    if _PLAYLIST_ID.fullmatch(text) is None:
        raise LinkError(f"Not a YouTube playlist link: {_shown(text)}")
    return text


def is_recording_id(text: str) -> bool:
    """Tell whether ``text`` stands for a recording on the user's disk, which has no link."""
    return _RECORDING_ID.fullmatch(text) is not None


def page_link(source_id: str) -> str | None:
    """Return the link to a video, or None for a recording."""
    return None if is_recording_id(source_id) else canonical_url(source_id)


def moment_link(source_id: str, seconds: int, *, short: bool = False) -> str | None:
    """Return the link to a moment of a video, or None for a recording."""
    return None if is_recording_id(source_id) else moment_url(source_id, seconds, short=short)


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


def parse_links(text: str, whole_playlists: bool = False) -> ParsedLinks:
    """Find every video and playlist in pasted text. Duplicates are kept once.

    With ``whole_playlists``, a link to a video inside a playlist means the playlist.
    """
    videos: dict[str, None] = {}
    playlists: dict[str, None] = {}
    offered: dict[str, None] = {}
    errors: list[str] = []
    for link in split_links(text):
        try:
            video_id, list_id = _read_link(link)
            if video_id and not (list_id and whole_playlists):
                videos[video_id] = None
                if list_id:
                    with contextlib.suppress(LinkError):
                        offered[check_playlist_id(list_id)] = None
            else:
                playlists[check_playlist_id(list_id)] = None
        except LinkError as error:
            errors.append(str(error))
    for playlist_id in playlists:
        offered.pop(playlist_id, None)
    return ParsedLinks(tuple(videos), tuple(errors), tuple(playlists), tuple(offered))


def parse_video_id(link: str) -> str:
    """Return the video ID in one link, or raise LinkError."""
    video_id, _list_id = _read_link(link)
    if not video_id:
        raise LinkError(PLAYLIST_MESSAGE)
    return video_id


def _read_link(link: str) -> tuple[str, str]:
    """Return the checked video ID and the unchecked playlist ID; one of them may be empty."""
    link = link.strip()
    if is_video_id(link) and link not in _NOT_VIDEO_IDS:
        return link, ""
    if _PLAYLIST_ID.fullmatch(link):
        return "", link
    parts = _split_url(link)
    host = (parts.hostname or "").lower()
    path = [piece for piece in parts.path.split("/") if piece]
    query = parse_qs(parts.query)
    lists = query.get("list", [])
    list_id = lists[0] if len(lists) == 1 else ""
    if host in _SHORT_HOSTS:
        candidate = path[0] if len(path) == 1 else ""
    elif host in _WATCH_HOSTS:
        if path == ["playlist"] or (path == ["watch"] and "v" not in query):
            candidate = "videoseries"  # YouTube's own word for "no video, only a list"
        else:
            candidate = _id_from_youtube(query, path)
    elif host in _EMBED_HOSTS:
        candidate = path[1] if len(path) == 2 and path[0] == "embed" else ""
    else:
        raise _not_a_video(link)
    if candidate == "videoseries" and list_id:
        return "", list_id
    if not is_video_id(candidate) or candidate in _NOT_VIDEO_IDS:
        raise _not_a_video(link)
    return candidate, list_id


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


def _id_from_youtube(query: dict[str, list[str]], path: list[str]) -> str:
    """Return the candidate ID from a youtube.com link, or an empty string."""
    if path == ["watch"]:
        values = query.get("v", [])
        return values[0] if len(values) == 1 else ""
    if len(path) == 2 and path[0] in _ID_PATHS:
        return path[1]
    return ""


def _not_a_video(link: str) -> LinkError:
    return LinkError(f"Not a YouTube video link: {_shown(link)}")


def _shown(link: str) -> str:
    """Return a link that is safe and short enough to show."""
    shown = "".join(char if char.isprintable() else "?" for char in link)
    return shown[:_MAX_ECHO] + "…" if len(shown) > _MAX_ECHO else shown
