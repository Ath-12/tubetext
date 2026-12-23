"""Data classes passed between the core modules."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from tubetext.core.errors import ErrorKind

UNKNOWN = "unknown"


class Source(StrEnum):
    """Where a transcript's words come from."""

    MANUAL = "manual"
    AUTO = "auto-generated"
    YOUTUBE_TRANSLATED = "youtube-translated"
    AUTO_DUBBED = "auto-dubbed"
    MACHINE_TRANSLATED = "machine-translated"
    SPEECH = "speech-recognition"  # made on this computer from a recording


class Status(StrEnum):
    """The outcome for one video."""

    SAVED = "saved"
    SKIPPED = "already saved"
    PARTIAL = "partial"
    FAILED = "failed"


@dataclass(frozen=True)
class Segment:
    """One caption line, the second it starts at and, if known, how long it is shown."""

    start: float
    text: str
    duration: float | None = None


@dataclass(frozen=True)
class Paragraph:
    """Some lines of text and the second the first one starts at."""

    start: float
    text: str


@dataclass(frozen=True)
class Chapter:
    """A chapter as the channel named it, and the second it starts at."""

    start: float
    title: str


@dataclass(frozen=True)
class Section:
    """The paragraphs of one chapter, or of the text before or without chapters."""

    chapter: Chapter | None
    paragraphs: tuple[Paragraph, ...]


SegmentLoader = Callable[[], tuple[Segment, ...]]


@dataclass(frozen=True)
class Track:
    """One caption track YouTube offers. The text is only fetched when asked for."""

    language: str
    language_name: str
    is_generated: bool
    fetch: SegmentLoader
    fetch_english: SegmentLoader | None = None


@dataclass(frozen=True)
class VideoMeta:
    """What is known about a video. Anything unknown is None."""

    video_id: str
    title: str
    channel: str | None = None
    channel_url: str | None = None
    upload_date: str | None = None
    duration: int | None = None
    is_live: bool = False
    original_audio: str | None = None
    chapters: tuple[Chapter, ...] = ()
    recording: str | None = None  # the file name, if this is no video but a file of the user


@dataclass(frozen=True)
class PlaylistPlace:
    """The playlist a video was saved from, and its position there, starting at 1."""

    playlist_id: str
    title: str
    position: int


@dataclass(frozen=True)
class ListedVideo:
    """One line of a playlist. ``problem`` says why the video can't be saved."""

    video_id: str
    title: str
    position: int
    duration: int | None = None
    problem: ErrorKind | None = None


@dataclass(frozen=True)
class Playlist:
    """A playlist and its videos. ``total`` is the length YouTube reports, if any."""

    playlist_id: str
    title: str
    videos: tuple[ListedVideo, ...]
    channel: str | None = None
    total: int | None = None
    duplicates: int = 0
    cut_short: bool = False  # YouTube may have more videos than it showed

    @property
    def missing(self) -> int:
        """How many videos YouTube counts but doesn't list, mostly private or deleted ones."""
        return max(0, (self.total or 0) - len(self.videos) - self.duplicates)


@dataclass(frozen=True)
class VideoJob:
    """One video to save. ``folder``, if given, must be inside the folder of the batch.

    ``saved`` has files of the video that were found elsewhere or under another name,
    by language. Without it the folder is searched by file name.
    """

    video_id: str
    folder: Path | None = None
    playlist: PlaylistPlace | None = None
    saved: tuple[tuple[str, Path], ...] = ()
    only_translation: bool = False  # everything else was tried before: skip it if refused


@dataclass(frozen=True)
class Transcript:
    """Caption text in one language."""

    language: str
    language_name: str
    source: Source
    segments: tuple[Segment, ...]
    translated_from: str | None = None
    translated_from_name: str | None = None
    speech_model: str | None = None


@dataclass(frozen=True)
class Result:
    """The outcome for one video, with the files written and a plain-English message."""

    video_id: str
    status: Status
    files: tuple[Path, ...] = ()
    message: str = ""
    blocked: bool = False
    used_network: bool = True
    english_refused: bool = False
    google_refused: bool = False
    english_postponed: bool = False  # not asked for, because an earlier video was refused
    error: ErrorKind | None = None


@dataclass(frozen=True)
class VideoStarted:
    """Event: work on one video began."""

    index: int
    total: int
    video_id: str


@dataclass(frozen=True)
class VideoFinished:
    """Event: work on one video ended."""

    index: int
    total: int
    result: Result


@dataclass(frozen=True)
class BatchStopped:
    """Event: the batch ended early. ``not_processed`` lists the videos left over."""

    message: str
    not_processed: tuple[str, ...]


Event = VideoStarted | VideoFinished | BatchStopped


@dataclass(frozen=True)
class BatchResult:
    """The outcome of a whole batch."""

    results: tuple[Result, ...] = ()
    not_processed: tuple[str, ...] = ()
