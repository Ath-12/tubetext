"""Turn a recording on the user's disk into the same kind of file as a video.

A recording is known by the content of its file, so it is recognised again after it was moved
or renamed. Of where it lies, only the file name is written down.
"""

import hashlib
import logging
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from tubetext.core import formatters
from tubetext.core.files import (
    FileSafetyError,
    build_path,
    check_writable,
    find_saved,
    reason,
    write_files,
)
from tubetext.core.models import Result, Source, Status, Transcript, VideoMeta
from tubetext.core.pipeline import BatchOptions
from tubetext.core.reader import list_saved
from tubetext.core.speech import LANGUAGES, Progress, Recognizer
from tubetext.core.speech_models import SpeechError, StoppedError
from tubetext.core.text import single_line

_log = logging.getLogger("tubetext.recordings")
CONSENT = "Only record and transcribe people who have agreed to it."
NO_SPEECH = "No speech was found in this recording."
SAVED_BEFORE = (
    "This recording was transcribed before. To do it again, for example with another model, "
    'choose "Save again even if it exists", or --force on the command line.'
)
CANNOT_READ = "This file can't be read."
_BLOCK = 1 << 20


def recording_id(path: Path, stop: threading.Event) -> str:
    """Return the ID of a recording, made from its content."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(_BLOCK):
            if stop.is_set():
                raise StoppedError
            digest.update(block)
    return f"rec-{digest.hexdigest()[:12]}"


def _saved_before(folder: Path, source_id: str, file_format: str) -> dict[str, Path]:
    """Return the transcripts of a recording by language, also from the subfolders.

    Looking into all of them takes a moment; transcribing again takes hours.
    """
    saved = dict(find_saved(folder, source_id, file_format))
    for file in list_saved(folder):
        if file.video_id == source_id and file.path.suffix == f".{file_format}":
            saved.setdefault(file.language, file.path)
    return saved


def transcribe(
    path: Path,
    options: BatchOptions,
    recognizer: Recognizer,
    now: Callable[[], datetime],
    on_progress: Progress = lambda _done, _whole: None,
    stop: threading.Event | None = None,
    language: str | None = None,
) -> Result:
    """Transcribe one recording and save the file.

    Only StoppedError comes out of here; then nothing was saved. ``language`` is a code, or
    None to find it out.
    """
    source_id = ""
    try:
        source_id = recording_id(path, stop := stop or threading.Event())
        saved = {}
        if not options.force:
            saved = _saved_before(options.folder, source_id, options.file_format)
        files = tuple(path for code, path in saved.items() if language in {None, code})
        if files:
            return Result(source_id, Status.SKIPPED, files, SAVED_BEFORE, used_network=False)
        # Before hours of work: can it be saved at all? The longest name counts.
        root = check_writable(options.folder)
        title = single_line(path.stem) or source_id
        build_path(root, title, source_id, "haw", options.file_format)
        speech = recognizer.recognize(path, language, on_progress, stop)
        if not speech.segments:
            message = " ".join((NO_SPEECH, *speech.notes))
            return Result(source_id, Status.FAILED, message=message, used_network=False)
        meta = VideoMeta(
            source_id,
            title,
            duration=round(speech.duration),
            recording=path.name,
        )
        name = LANGUAGES.get(speech.language, speech.language)
        transcript = Transcript(
            speech.language, name, Source.SPEECH, speech.segments, speech_model=recognizer.name
        )

        def render(_names: tuple[str, ...]) -> list[bytes]:
            document = formatters.Document(
                meta,
                transcript,
                None,
                now(),
                options.timestamps,
                options.paragraph_seconds,
                style=options.style,
            )
            return [formatters.render(document, options.file_format)]

        written = write_files(
            options.folder, meta.title, source_id, [speech.language], options.file_format, render
        )
        _log.info("%s: saved", source_id)
        return Result(source_id, Status.SAVED, written, " ".join(speech.notes), used_network=False)
    except (SpeechError, FileSafetyError) as error:
        message = str(error)
    except StoppedError:
        raise
    except OSError as error:
        _log.warning("a recording can't be read: %s", reason(error))
        message = CANNOT_READ
    except Exception:
        _log.exception("a recording can't be transcribed")
        message = "Something unexpected went wrong. Details are in the log file."
    return Result(source_id, Status.FAILED, message=message, used_network=False)
