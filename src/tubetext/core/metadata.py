"""Look up video details: yt-dlp first, then oEmbed, then just the video ID."""

import logging
from datetime import datetime
from typing import Any

import requests

from tubetext.core.errors import ErrorKind, FetchError, classify_text
from tubetext.core.models import VideoMeta
from tubetext.core.urls import canonical_url
from tubetext.core.ytdlp import Info, YtDlpClient

_log = logging.getLogger("tubetext.metadata")
OEMBED_URL = "https://www.youtube.com/oembed"
_LIVE_STATES = {"is_live", "is_upcoming"}
ORIGINAL_AUDIO = 10  # yt-dlp's language_preference for audio labelled "original"


def get_metadata(video_id: str, ytdlp: YtDlpClient, session: requests.Session) -> VideoMeta:
    """Return what can be found out about a video.

    If YouTube refuses the request because of a block, FetchError is raised, so no
    more requests are sent for this video (DECISIONS D42). Other failures fall back
    to oEmbed, then to the video ID as the title.
    """
    try:
        info = ytdlp.info(video_id)
    except FetchError as error:
        if error.kind is ErrorKind.BLOCKED:
            raise
        _log.warning("%s: yt-dlp gave no details", video_id, exc_info=True)
    else:
        if classify_text(ytdlp.problems) is ErrorKind.BLOCKED:
            raise FetchError(ErrorKind.BLOCKED, "yt-dlp was refused")
        meta = _from_info(video_id, info)
        if meta is not None:
            return meta
    try:
        return _from_oembed(video_id, session)
    except (FetchError, requests.RequestException, ValueError):
        _log.warning("%s: oEmbed gave no details", video_id, exc_info=True)
    return VideoMeta(video_id, video_id)


def _from_info(video_id: str, info: Info) -> VideoMeta | None:
    """Build the details from yt-dlp's answer, or None if it has no real title."""
    title = _text(info.get("title"))
    if title is None or title == f"youtube video #{video_id}":
        return None
    return VideoMeta(
        video_id=video_id,
        title=title,
        channel=_text(info.get("channel")) or _text(info.get("uploader")),
        channel_url=_text(info.get("uploader_url")) or _text(info.get("channel_url")),
        upload_date=_date(info.get("upload_date")),
        duration=_duration(info.get("duration")),
        is_live=info.get("live_status") in _LIVE_STATES,
        original_audio=_original_audio(info.get("formats")),
    )


def _from_oembed(video_id: str, session: requests.Session) -> VideoMeta:
    """Ask YouTube's public oEmbed service."""
    response = session.get(OEMBED_URL, params={"url": canonical_url(video_id), "format": "json"})
    response.raise_for_status()
    data = response.json()
    title = _text(data.get("title")) if isinstance(data, dict) else None
    if title is None:
        raise ValueError("oEmbed gave no title")
    channel, channel_url = _text(data.get("author_name")), _text(data.get("author_url"))
    return VideoMeta(video_id, title, channel, channel_url)


def _original_audio(formats: Any) -> str | None:  # noqa: ANN401 - untrusted input
    """Return the language of the audio YouTube marks as original, if it is clear."""
    languages = {
        _text(item.get("language"))
        for item in (formats if isinstance(formats, list) else ())
        if isinstance(item, dict) and item.get("language_preference") == ORIGINAL_AUDIO
    } - {None}
    return languages.pop() if len(languages) == 1 else None


def _text(value: Any) -> str | None:  # noqa: ANN401 - untrusted input
    return value if isinstance(value, str) and value.strip() else None


def _date(value: Any) -> str | None:  # noqa: ANN401 - untrusted input
    """Turn ``20260314`` into ``2026-03-14``."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y%m%d").date().isoformat()
    except ValueError:
        return None


def _duration(value: Any) -> int | None:  # noqa: ANN401 - untrusted input
    return int(value) if isinstance(value, int | float) and value > 0 else None
