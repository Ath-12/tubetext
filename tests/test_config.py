"""Tests for config."""

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tubetext.core import config
from tubetext.core.config import (
    NOTICE,
    Settings,
    SettingsError,
    config_path,
    load_settings,
    log_path,
    read_settings,
    save_settings,
    start_logging,
    write_json,
)


def test_first_run_uses_defaults(tmp_path: Path) -> None:
    settings, notice = load_settings(tmp_path / "config.json")
    assert settings == Settings()
    assert notice is None
    assert settings.default_folder.endswith("YouTube Transcripts")
    assert list(tmp_path.iterdir()) == []


def test_save_and_load(tmp_path: Path) -> None:
    path = tmp_path / "new folder" / "config.json"
    settings = Settings(
        default_folder=str(tmp_path / "मेरे नोट्स"), format="txt", delay_seconds=(3, 5.5)
    )
    save_settings(settings, path)
    save_settings(settings, path)
    assert load_settings(path) == (settings, None)
    assert list(path.parent.iterdir()) == [path]
    assert json.loads(path.read_text("utf-8"))["max_batch"] == 50


def test_unknown_keys_and_missing_keys_are_fine(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"format": "txt", "future": 1}')
    assert load_settings(path) == (Settings(format="txt"), None)


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{broken",
        "[]",
        "null",
        "[" * 100_000,
        '{"format": "pdf"}',
        '{"timestamps": "yes"}',
        '{"paragraph_seconds": 1}',
        '{"paragraph_seconds": true}',
        '{"delay_seconds": [0, 0]}',
        '{"delay_seconds": [4, 2]}',
        '{"delay_seconds": [2]}',
        '{"delay_seconds": ["2", "4"]}',
        '{"delay_seconds": 2}',
        '{"delay_seconds": [2, NaN]}',
        '{"max_batch": 51}',
        '{"max_batch": 0}',
        '{"default_folder": 5}',
        '{"default_folder": "relative"}',
        '{"save_english": 1}',
    ],
)
def test_damaged_settings_are_kept_and_replaced(tmp_path: Path, content: str) -> None:
    path = tmp_path / "config.json"
    path.write_text(content)
    # Whether the user had turned Google off is not known any more, so it is off.
    assert load_settings(path) == (Settings(use_google_translate=False), NOTICE)
    assert (tmp_path / "config.json.bak").read_text() == content
    assert not path.exists()


def test_settings_that_are_not_text(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_bytes(b"\xff\xfe\xff")
    assert load_settings(path)[1] == NOTICE


def test_unwritable_settings_are_not_fatal(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    save_settings(Settings(), blocker / "config.json")


def test_paths_match_the_readme() -> None:
    assert config_path().parts[-2:] == ("tubetext", "config.json")
    assert log_path().name == "tubetext.log"


@pytest.fixture
def clean_logger() -> Iterator[logging.Logger]:
    logger = logging.getLogger("tubetext")
    saved: list[Any] = logger.handlers[:]
    logger.handlers.clear()
    yield logger
    for handler in logger.handlers:
        handler.close()
    logger.handlers[:] = saved
    logger.propagate = True


def test_log_file(tmp_path: Path, clean_logger: logging.Logger) -> None:
    path = tmp_path / "Logs" / "tubetext.log"
    start_logging(path)
    start_logging(path)
    assert len(clean_logger.handlers) == 1
    logging.getLogger("tubetext.x").info("hello")
    assert "INFO tubetext.x: hello" in path.read_text("utf-8")


def test_log_folder_that_cannot_be_made(tmp_path: Path, clean_logger: logging.Logger) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    start_logging(blocker / "Logs" / "tubetext.log")
    clean_logger.info("no crash")
    assert isinstance(clean_logger.handlers[0], logging.NullHandler)


def test_settings_held_by_another_program_are_not_thrown_away(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.json"
    save_settings(Settings(format="txt"), path)
    monkeypatch.setattr(config, "PATIENT_PAUSE", 0)
    read, tries = Path.read_text, []

    def held(self: Path, *arguments: str) -> str:
        tries.append(self)
        if len(tries) <= busy:
            raise PermissionError
        return read(self, *arguments)

    monkeypatch.setattr(Path, "read_text", held)
    busy = 3
    assert load_settings(path) == (Settings(format="txt"), None)
    busy = 10_000
    settings, notice = load_settings(path)
    assert settings == Settings(use_google_translate=False)
    assert notice is not None and "can't be read right now" in notice
    with pytest.raises(SettingsError):
        read_settings(path)
    assert [item.name for item in tmp_path.iterdir()] == ["config.json"]


def test_a_file_held_for_a_moment_is_still_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "PATIENT_PAUSE", 0)
    replace, tries = Path.replace, []

    def held(self: Path, target: Path) -> Path:
        tries.append(self)
        if len(tries) < 3:
            raise PermissionError
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", held)
    assert write_json(tmp_path / "state.json", {"a": 1})
    assert [item.name for item in tmp_path.iterdir()] == ["state.json"]


def test_reading_for_a_command_leaves_a_damaged_file_alone(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text("{")
    with pytest.raises(SettingsError, match="damaged"):
        read_settings(path)
    assert path.read_text() == "{"
    load_settings(path)  # moves the damaged file away
    with pytest.raises(SettingsError, match="damaged"):
        read_settings(path)
    save_settings(Settings(), path)
    assert read_settings(path) == Settings()


def test_the_log_does_not_name_the_files_of_errors(
    clean_logger: logging.Logger, tmp_path: Path
) -> None:
    logger, path = clean_logger, tmp_path / "log" / "tubetext.log"
    config.start_logging(path)
    secret, target = tmp_path / "It's a private title [abc].md", tmp_path / "other title"
    try:
        try:
            secret.read_text()
        except OSError as error:
            raise ValueError("later") from error
    except ValueError:
        logger.warning("a file can't be read", exc_info=True)
    try:
        secret.rename(target)
    except OSError:
        logger.exception("not moved")
    text = path.read_text("utf-8")
    assert "FileNotFoundError" in text
    assert "ValueError: later" in text
    assert "(a file)" in text
    assert "private title" not in text
    assert "other title" not in text


def test_recordings_are_hidden_from_ai_programs_unless_allowed(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    assert Settings().ai_can_read_recordings is False
    path.write_text('{"format": "txt"}', "utf-8")  # from an older version
    assert read_settings(path).ai_can_read_recordings is False
    save_settings(Settings(ai_can_read_recordings=True), path)
    assert read_settings(path).ai_can_read_recordings is True
    for odd in ("1", '"true"', "null"):
        path.write_text(f'{{"ai_can_read_recordings": {odd}}}', "utf-8")
        with pytest.raises(SettingsError):
            read_settings(path)
    settings, notice = load_settings(path)
    assert (settings.ai_can_read_recordings, notice) == (False, NOTICE)
