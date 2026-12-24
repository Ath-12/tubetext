"""Tests for recordings: from a file on the disk to the library, without a model."""

import re
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import NOW
from tubetext import commands, services
from tubetext.core import config, recordings, speech_models
from tubetext.core.convert import clean_copies
from tubetext.core.files import FileSafetyError, parse_name
from tubetext.core.formatters import names_companion, playlist_of
from tubetext.core.library import Library
from tubetext.core.models import Result, Segment, Status
from tubetext.core.pack import PackOptions, choose_files, make_pack
from tubetext.core.pairs import make_pairs
from tubetext.core.pipeline import BatchOptions
from tubetext.core.reader import find_saved, find_videos, identify, list_saved, read_saved
from tubetext.core.recordings import NO_SPEECH, SAVED_BEFORE, transcribe
from tubetext.core.speech import Progress, Speech
from tubetext.core.speech_models import MODELS, SpeechError, StoppedError

FORMATS = ("md", "txt", "srt", "vtt", "json")
SAID = (
    Segment(0.0, "[00:05] is no time, it was said.", 4.0),
    Segment(40.0, "# नमस्ते दुनिया", 5.0),
    Segment(3700.0, "The last words.", 3.0),
)


class FakeRecognizer:
    """Hears what it is told to."""

    name = "Whisper test"

    def __init__(self, *said: Segment, language: str = "hi") -> None:
        self.said, self.language = said or SAID, language
        self.calls: list[str | None] = []
        self.error: Exception | None = None
        self.notes: tuple[str, ...] = ()

    def recognize(
        self, path: Path, language: str | None, progress: Progress, stop: threading.Event
    ) -> Speech:
        self.calls.append(language)
        if self.error:
            raise self.error
        progress(3703.0, 3703.0)
        return Speech(language or self.language, self.said, 3703.4, self.notes)


@pytest.fixture
def recording(tmp_path: Path) -> Path:
    path = tmp_path / "Private folder" / "Interview; Asha & Ben [draft].m4a"
    path.parent.mkdir()
    path.write_bytes(b"sound")
    return path


def run(path: Path, folder: Path, file_format: str = "md", **more: object) -> Result:
    recognizer = more.pop("recognizer", None) or FakeRecognizer()
    language = more.pop("language", None)
    options = BatchOptions(folder, file_format, **more)  # type: ignore[arg-type]
    return transcribe(path, options, recognizer, lambda: NOW, language=language)  # type: ignore[arg-type]


@pytest.mark.parametrize("file_format", FORMATS)
@pytest.mark.parametrize("style", ["standard", "clean"])
@pytest.mark.parametrize("timestamps", [True, False])
def test_a_recording_is_a_file_like_any_other(
    recording: Path, tmp_path: Path, file_format: str, style: str, timestamps: bool
) -> None:
    out = tmp_path / "out"
    result = run(recording, out, file_format, style=style, timestamps=timestamps)
    assert result.status is Status.SAVED
    (path,) = result.files
    assert re.fullmatch(
        rf"Interview; Asha & Ben \[draft\] \[rec-[0-9a-f]{{12}}\]\.hi\.{file_format}", path.name
    )
    text = path.read_text("utf-8-sig")
    assert "Private folder" not in text
    assert "youtu" not in text
    assert "unknown" not in text.replace("Unknown", "")
    assert result.video_id in text
    saved = identify(path)
    assert saved is not None
    assert (saved.video_id, saved.language) == (result.video_id, "hi")
    assert find_saved(out, result.video_id, file_format) == {"hi": path}
    assert playlist_of(text) is None
    assert not names_companion(text)
    read = read_saved(path)
    assert read is not None
    assert read.header["title"] == "Interview; Asha & Ben [draft]"
    assert read.header["video_id"] == result.video_id
    words = " ".join(line.text for line in read.segments)
    assert "is no time" in words
    assert "नमस्ते दुनिया" in words
    if timestamps:
        assert read.segments[-1].start == 3700


def test_it_is_known_without_its_name(recording: Path, tmp_path: Path) -> None:
    for file_format in FORMATS:
        out = tmp_path / file_format
        (path,) = run(recording, out, file_format).files
        source_id = parse_name(path.name)
        renamed = path.rename(out / f"My notes.{file_format}")
        assert source_id is not None
        found = identify(renamed)
        assert found is not None, file_format
        assert found.video_id == source_id.video_id


def test_what_the_files_look_like(recording: Path, tmp_path: Path) -> None:
    source_id = (result := run(recording, tmp_path / "a")).video_id
    text = result.files[0].read_text("utf-8")
    assert text.startswith(
        "---\n"
        'title: "Interview; Asha & Ben [draft]"\n'
        'recording_file: "Interview; Asha & Ben [draft].m4a"\n'
        f'recording_id: "{source_id}"\n'
        'duration: "1:01:43"\n'
        'language: "hi"\n'
        'language_code: "hi"\n'
        'language_name: "Hindi"\n'
        'transcript_source: "speech-recognition"\n'
        'speech_model: "Whisper test"\n'
        "translated_from: null\n"
    )
    assert (
        "# Interview; Asha & Ben [draft]\n\n"
        "**Recording:** `Interview; Asha & Ben [draft].m4a`\n"
        "**Length:** 1:01:43 · **Language:** Hindi "
        "(speech recognition on this computer, may have mistakes)\n"
    ) in text
    assert "\n[0:00:00] \\[00:05] is no time, it was said." in text
    text = run(recording, tmp_path / "b", "txt").files[0].read_text("utf-8-sig")
    assert text.startswith(
        "Title: Interview; Asha & Ben [draft]\n"
        f"Recording: Interview; Asha & Ben [draft].m4a [{source_id}]\n"
        "Length: 1:01:43\n"
    )
    text = run(recording, tmp_path / "c", "srt").files[0].read_text("utf-8")
    assert f"\nSource: recording {source_id}\nLanguage: Hindi" in text


def test_the_same_recording_is_done_once(recording: Path, tmp_path: Path) -> None:
    out, recognizer = tmp_path / "out", FakeRecognizer()
    first = run(recording, out, recognizer=recognizer)
    moved = recording.rename(tmp_path / "Other name.m4a")
    again = run(moved, out, recognizer=recognizer)
    assert (again.status, again.files, again.message) == (Status.SKIPPED, first.files, SAVED_BEFORE)
    assert recognizer.calls == [None]
    other = run(moved, out, recognizer=recognizer, language="ur")  # the first guess was wrong
    assert other.status is Status.SAVED
    assert run(moved, out, recognizer=recognizer, language="ur").status is Status.SKIPPED
    moved.write_bytes(b"another sound")
    assert run(moved, out, recognizer=recognizer).video_id != first.video_id


def test_when_nothing_can_be_saved(recording: Path, tmp_path: Path) -> None:
    out, recognizer = tmp_path / "out", FakeRecognizer()
    assert run(tmp_path / "missing.mp3", out).message == "This file can't be read."
    assert run(tmp_path, out).message == "This file can't be read."
    recognizer.error = SpeechError("Plain words.")
    assert run(recording, out, recognizer=recognizer).message == "Plain words."
    recognizer.error = RuntimeError("a secret detail")
    result = run(recording, out, recognizer=recognizer)
    assert (result.status, "secret" in result.message) == (Status.FAILED, False)
    recognizer.error = StoppedError()
    with pytest.raises(StoppedError):
        run(recording, out, recognizer=recognizer)
    recognizer.error, recognizer.said = None, ()
    assert run(recording, out, recognizer=recognizer).message == NO_SPEECH
    assert list(out.iterdir()) == []


def test_the_folder_is_checked_before_the_work(
    recording: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "file").write_text("x")
    recognizer = FakeRecognizer()
    result = run(recording, tmp_path / "file", recognizer=recognizer)
    assert "can't be used" in result.message
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", lambda *_, **__: (_ for _ in ()).throw(PermissionError()))
        patch.setattr(recordings, "recording_id", lambda *_: "rec-0123456789ab")
        result = run(recording, tmp_path / "locked", recognizer=recognizer)
    assert "No files can be saved" in result.message
    assert run(recording, tmp_path / ("x" * 230), recognizer=recognizer).status is Status.FAILED
    assert recognizer.calls == []


def test_what_the_user_should_know(recording: Path, tmp_path: Path) -> None:
    recognizer = FakeRecognizer()
    recognizer.notes = ("Two tracks.",)
    result = run(recording, tmp_path / "out", recognizer=recognizer)
    assert (result.status, result.message) == (Status.SAVED, "Two tracks.")
    recognizer.said = ()
    result = run(recording, tmp_path / "other", recognizer=recognizer)
    assert result.message == f"{NO_SPEECH} Two tracks."


def test_stopping_while_the_file_is_read(recording: Path) -> None:
    stop = threading.Event()
    stop.set()
    with pytest.raises(StoppedError):
        recordings.recording_id(recording, stop)


def test_in_the_library_and_in_packs(recording: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    result = run(recording, out)
    with Library(tmp_path / "state", out) as library:
        assert library.update().unreadable == 0
        found = library.search("last words")
        (video,), count = library.videos(5)
        assert len(library.files(result.video_id)) == 1
    with Library(tmp_path / "state", out, recordings=False) as library:
        assert library.update().complete
        nothing = library.search("last words")
        assert (nothing.hits, nothing.passages, nothing.videos) == ((), 0, 0)
        assert library.search("last words", video_id=result.video_id).hits == ()
        assert (library.videos(5), library.files(result.video_id)) == (([], 0), [])
    (hit,) = found.hits
    assert (hit.url, hit.entry.url, hit.start) == ("", "", 3700)
    assert (hit.entry.title, hit.entry.channel, count) == ("Interview; Asha & Ben [draft]", "", 1)
    assert video.entries[0].duration == "1:01:43"
    pack = make_pack(choose_files([out]), tmp_path / "packs", PackOptions("Pack"))
    text = pack.files[0].read_text("utf-8")
    assert "Recording: no link" in text
    assert "Hindi (speech recognition" in text
    assert "youtube.com/watch" not in text
    assert find_videos(out).keys() == {result.video_id}


def test_a_clean_copy(recording: Path, tmp_path: Path) -> None:
    for file_format in ("md", "txt"):
        (path,) = run(recording, tmp_path / file_format, file_format).files
        (converted,) = clean_copies([path])
        assert converted.copy is not None
        text = converted.copy.read_text("utf-8-sig")
        assert "[1:01:40] The last words." in text
        assert "youtu" not in text
        read = read_saved(converted.copy)
        assert read is not None
        assert read.segments[-1].start == 3700


def test_two_languages_are_no_pair(recording: Path, tmp_path: Path) -> None:
    for language in ("en", "hi"):
        run(recording, tmp_path / "out", language=language)
    assert len(list_saved(tmp_path / "out")) == 2
    assert list(make_pairs([tmp_path / "out"])) == []


# ---- the command


def command(*arguments: str) -> int:
    return commands.main(["transcribe", *arguments], services.make_services)


@pytest.fixture
def ready(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeRecognizer:
    """The optional part is there, but no model."""
    recognizer = FakeRecognizer()
    monkeypatch.setattr(commands, "is_installed", lambda: True)
    monkeypatch.setattr(services, "make_recognizer", lambda _settings: recognizer)
    settings = config.Settings(default_folder=str(tmp_path / "library"))
    config.save_settings(settings, config.config_path())
    return recognizer


@pytest.fixture
def downloads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []

    def pretend(root: Path, model: speech_models.SpeechModel, *_: object) -> None:
        found.append((root, model.name))

    monkeypatch.setattr(commands, "download", pretend)
    return found


@pytest.mark.parametrize("answer", ["", "\n", "n\n", "maybe\n"])
def test_nothing_is_downloaded_without_a_yes(
    ready: FakeRecognizer,
    downloads: list[tuple[Path, str]],
    recording: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: str,
) -> None:
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(answer))
    assert command(str(recording)) == 2
    assert (downloads, ready.calls) == ([], [])
    text = capsys.readouterr()
    assert "486 MB" in text.out
    assert "  From: https://huggingface.co/Systran/faster-whisper-small" in text.out.splitlines()
    assert str(config.state_folder() / "speech-models" / "whisper-small") in text.out
    assert "Nothing was downloaded" in text.err


def test_a_yes_and_another_drive(
    ready: FakeRecognizer,
    downloads: list[tuple[Path, str]],
    recording: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("Yes\n"))
    place = tmp_path / "big drive"
    options = ["--model", "turbo", "--model-folder", str(place), "-l", "Hindi"]
    assert command(str(recording), *options) == 0
    assert downloads == [(place, "turbo")]
    assert ready.calls == ["hi"]
    saved = config.read_settings(config.config_path())
    assert (saved.speech_model, saved.speech_model_folder) == ("turbo", str(place))
    text = capsys.readouterr().out
    assert recordings.CONSENT in text
    assert f"Saved: {tmp_path / 'library'}" in text


def test_a_wrong_name_is_told_before_the_download(
    ready: FakeRecognizer,
    downloads: list[tuple[Path, str]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert command(str(tmp_path / "typo.wav"), "--download-model") == 1
    assert (downloads, ready.calls) == ([], [])
    assert "typo.wav: This file can't be read." in capsys.readouterr().err


def test_a_refused_folder_is_not_remembered(
    ready: FakeRecognizer, recording: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuses(*_: object) -> None:
        raise SpeechError("another file with the name config.json")

    def breaks_off(*arguments: Any) -> None:  # noqa: ANN401
        arguments[3](1, 100)
        raise SpeechError("could not be downloaded completely")

    models = str(tmp_path / "models")
    for download, folder in ((refuses, ""), (breaks_off, models)):
        monkeypatch.setattr(commands, "download", download)
        assert command(str(recording), "--download-model", "--model-folder", models) == 2
        assert config.read_settings(config.config_path()).speech_model_folder == folder
    assert ready.calls == []


def test_only_the_model_is_remembered(
    ready: FakeRecognizer, recording: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user can change something else in the window while the model is downloaded."""

    def slow(*_: object) -> None:
        now = config.read_settings(config.config_path())
        config.save_settings(replace(now, use_google_translate=False), config.config_path())

    monkeypatch.setattr(commands, "download", slow)
    assert command(str(recording), "--download-model", "--model", "base") == 0
    saved = config.read_settings(config.config_path())
    assert (saved.speech_model, saved.use_google_translate) == ("base", False)


def test_a_yes_beforehand_and_several_files(
    ready: FakeRecognizer,
    downloads: list[tuple[Path, str]],
    recording: Path,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    out = tmp_path / "elsewhere"
    files = [str(tmp_path / "missing.mp3"), str(recording)]
    assert command(*files, "--download-model", "-o", str(out)) == 1
    assert downloads == [(config.state_folder() / "speech-models", "small")]
    assert len(list(out.iterdir())) == 1
    assert "missing.mp3: This file can't be read." in capsys.readouterr().err


def test_a_model_that_is_there_needs_no_question(
    ready: FakeRecognizer,
    downloads: list[tuple[Path, str]],
    recording: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(commands, "is_there", lambda _root, _model: True)
    assert command(str(recording)) == 0
    assert downloads == []


def test_without_the_optional_part(
    recording: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(commands, "is_installed", lambda: False)
    assert command(str(recording)) == 2
    assert "tubetext[speech]" in capsys.readouterr().err


def test_an_unknown_language(recording: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        command(str(recording), "-l", "Klingon")
    assert "unknown language: Klingon" in capsys.readouterr().err


def test_the_demo(
    recording: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config.save_settings(
        config.Settings(default_folder=str(tmp_path / "library")), config.config_path()
    )
    monkeypatch.setenv(services.FAKE_ENGINE_VARIABLE, "1")
    monkeypatch.setattr(services, "DEMO_SECONDS", 0)
    assert command(str(recording)) == 0
    assert command(str(recording), "-o", str(tmp_path / "other")) == 0
    assert [path.name for path in (tmp_path / "other").iterdir()] == ["_demo"]
    (path,) = (tmp_path / "library" / "_demo").iterdir()
    assert "These made-up words stand for the recording" in path.read_text("utf-8")
    assert "DEMO MODE" in capsys.readouterr().err


def test_settings() -> None:
    assert config.speech_model_folder(config.Settings()).name == "speech-models"
    for wrong in ({"speech_model": "huge"}, {"speech_model_folder": "relative"}):
        with pytest.raises(ValueError, match="invalid settings"):
            config.Settings(**wrong)  # type: ignore[arg-type]
    assert config.Settings().speech_model in MODELS


def test_a_folder_that_is_too_long(recording: Path, tmp_path: Path) -> None:
    with pytest.raises(FileSafetyError):
        recordings.write_files(tmp_path / ("x" * 230), "T", "rec-0123456789ab", ["hi"], "md", list)


def test_a_transcript_moved_to_a_subfolder_is_not_made_again(
    recording: Path, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    (path,) = run(recording, out).files
    (out / "Interviews" / "2026").mkdir(parents=True)
    moved = path.rename(out / "Interviews" / "2026" / path.name)
    recognizer = FakeRecognizer()
    result = run(recording, out, recognizer=recognizer)
    assert (result.status, result.files) == (Status.SKIPPED, (moved,))
    assert recognizer.calls == []
    assert run(recording, out, "txt").status is Status.SAVED  # another format is another file


def test_the_folder_of_a_recording_is_not_logged(
    recording: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def locked(path: Path, *_args: object) -> str:
        raise PermissionError(13, "in use", str(path))

    monkeypatch.setattr(recordings, "recording_id", locked)
    assert run(recording, tmp_path / "out").message == recordings.CANNOT_READ
    assert "PermissionError 13" in caplog.text
    assert "Private folder" not in caplog.text
