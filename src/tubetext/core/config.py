"""Load and save the user's settings, and say where they live."""

import contextlib
import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, TypeVar

import platformdirs

from tubetext.core.formatters import FORMATS, STANDARD, STYLES
from tubetext.core.speech_models import DEFAULT_MODEL, MODELS

_log = logging.getLogger("tubetext.config")
APP = "tubetext"
MAX_BATCH = 50  # SECURITY S6: can be lowered in the settings, never raised
MIN_DELAY = 2.0
MAX_DELAY = 60.0
UNREADABLE = (
    "The default settings are used, without Google Translate, and your choices are not "
    "remembered this time. "
    "Close TubeText and open it again."
)
_Answer = TypeVar("_Answer")
PATIENT_TRIES, PATIENT_PAUSE = 10, 0.05
DAMAGED = (
    "Your settings file was damaged. Open the TubeText window, check the folder and the options, "
    "and save or sync something once. Then new settings are stored."
)
NOTICE = (
    "Your settings file was damaged, so the default settings are used, without Google Translate. "
    "A copy was kept."
)


def default_folder() -> Path:
    """Return the folder used when the user never chose one."""
    return Path(platformdirs.user_documents_dir()) / "YouTube Transcripts"


def config_path() -> Path:
    """Return where the settings are stored."""
    return Path(platformdirs.user_config_dir(APP, appauthor=False)) / "config.json"


def state_folder() -> Path:
    """Return where TubeText remembers things for itself, next to the settings."""
    return config_path().parent


def speech_model_folder(settings: "Settings") -> Path:
    """Return the folder for speech models, which are big."""
    chosen = settings.speech_model_folder
    return Path(chosen) if chosen else state_folder() / "speech-models"


def log_path() -> Path:
    """Return where the log is written."""
    return Path(platformdirs.user_log_dir(APP, appauthor=False)) / "tubetext.log"


@dataclass(frozen=True)
class Settings:
    """Everything remembered between runs."""

    default_folder: str = field(default_factory=lambda: str(default_folder()))
    format: str = "md"
    timestamps: bool = True
    save_english: bool = True
    paragraph_seconds: int = 30
    delay_seconds: tuple[float, float] = (2.0, 4.0)
    max_batch: int = MAX_BATCH
    use_google_translate: bool = True
    text_style: str = STANDARD
    side_by_side: bool = False
    speech_model: str = DEFAULT_MODEL
    speech_model_folder: str = ""  # empty: next to the settings
    ai_can_read_recordings: bool = False  # what the MCP server shows of the user's own recordings

    def __post_init__(self) -> None:
        """Refuse values that make no sense or break a safety limit."""
        checks = (
            _is_full_path(self.default_folder),
            self.format in FORMATS,
            isinstance(self.timestamps, bool),
            isinstance(self.save_english, bool),
            _is_int(self.paragraph_seconds) and 5 <= self.paragraph_seconds <= 600,
            _is_delay(self.delay_seconds),
            _is_int(self.max_batch) and 1 <= self.max_batch <= MAX_BATCH,
            isinstance(self.use_google_translate, bool),
            self.text_style in STYLES,
            isinstance(self.side_by_side, bool),
            self.speech_model in MODELS,
            self.speech_model_folder == "" or _is_full_path(self.speech_model_folder),
            isinstance(self.ai_can_read_recordings, bool),
        )
        if not all(checks):
            raise ValueError("invalid settings")


class SettingsError(Exception):
    """The settings can't be used. The message is safe to show to the user."""


class _DamagedError(SettingsError):
    """The file was read, but what is in it is not usable."""


def read_settings(path: Path) -> Settings:
    """Return the settings, or raise SettingsError. The file is left as it is.

    For commands that may run unattended: with the default settings they would save into
    another folder, and could send captions to Google although the user said no.
    """
    try:
        text = read_patiently(path)
    except FileNotFoundError:
        if _backup(path).exists():  # damaged earlier, and no new settings since then
            raise _DamagedError(DAMAGED) from None
        return Settings()
    except OSError as error:
        raise SettingsError(f"Your settings can't be read right now: {path}") from error
    except ValueError as error:
        raise _DamagedError(DAMAGED) from error
    try:
        return _parse(json.loads(text))
    except (ValueError, TypeError, RecursionError) as error:
        raise _DamagedError(DAMAGED) from error


def load_settings(path: Path) -> tuple[Settings, str | None]:
    """Return the settings, and a notice for the user if the defaults are used instead.

    Then Google Translate is off, because nobody knows whether the user had turned it off.
    """
    try:
        return read_settings(path), None
    except _DamagedError:
        _log.warning("settings are not valid", exc_info=True)
        return _careful(), _reset(path)
    except SettingsError as error:
        _log.warning("settings can't be read", exc_info=True)
        return _careful(), f"{error} {UNREADABLE}"


def _careful() -> Settings:
    return Settings(use_google_translate=False)


def save_settings(settings: Settings, path: Path) -> bool:
    """Write the settings. A problem is logged, never fatal. Tells whether it worked."""
    return write_json(path, asdict(settings))


def patiently(action: Callable[[], _Answer]) -> _Answer:
    """Do something with a file. Another program may hold it for a moment, so try again."""
    for _try in range(PATIENT_TRIES):
        try:
            return action()
        except PermissionError:
            time.sleep(PATIENT_PAUSE)
    return action()


def read_patiently(path: Path) -> str:
    """Return the text of one of TubeText's own files."""
    return patiently(lambda: path.read_text("utf-8"))


def write_json(path: Path, data: object) -> bool:
    """Replace one of TubeText's own files in one step. A problem is logged, never fatal."""
    temporary = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(data, indent=2, ensure_ascii=False)
        temporary.write_text(text + "\n", "utf-8")
        patiently(lambda: temporary.replace(path))
    except OSError:
        _log.warning("%s can't be saved", path.name, exc_info=True)
        return False
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
    return True


def start_logging(path: Path) -> None:
    """Send our log to a small rotating file. Without a usable file, log nothing."""
    logger = logging.getLogger("tubetext")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if logger.handlers:
        return
    handler: logging.Handler = logging.NullHandler()
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(_WithoutPaths("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)


class _WithoutPaths(logging.Formatter):
    """Leaves the files that errors name out of the log: their names are the titles of videos."""

    def formatException(self, ei: Any) -> str:  # noqa: ANN401, N802 - as in the library
        """Return the details of an error without its files."""
        text = super().formatException(ei)
        for file in sorted(_files_of(ei[1]), key=len, reverse=True):
            for spelling in (repr(file), file):
                text = text.replace(spelling, "(a file)")
        return text


def _files_of(error: BaseException | None) -> set[str]:
    """Return the files that an error and the ones before it name, also errors of libraries."""
    found: set[str] = set()
    seen: list[BaseException] = []
    waiting = [error]
    while waiting:
        one = waiting.pop()
        if one is None or one in seen:
            continue
        seen.append(one)
        names = (getattr(one, "filename", None), getattr(one, "filename2", None))
        found |= {str(name) for name in names if name}
        waiting += [one.__cause__, one.__context__]
    return found


def _parse(data: Any) -> Settings:  # noqa: ANN401 - untrusted input
    """Build settings from JSON. Unknown keys are ignored."""
    if not isinstance(data, dict):
        raise ValueError("settings are not an object")
    values = {key: data[key] for key in Settings.__dataclass_fields__ if key in data}
    if isinstance(values.get("delay_seconds"), list):
        values["delay_seconds"] = tuple(values["delay_seconds"])
    return Settings(**values)


def _reset(path: Path) -> str:
    """Keep the damaged file as ``config.json.bak`` and return the notice."""
    with contextlib.suppress(OSError):
        path.replace(_backup(path))
    return NOTICE


def _backup(path: Path) -> Path:
    return path.with_name(path.name + ".bak")


def _is_full_path(value: object) -> bool:
    return isinstance(value, str) and Path(value).is_absolute()


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_delay(value: object) -> bool:
    if not isinstance(value, tuple) or len(value) != 2:
        return False
    if any(isinstance(item, bool) or not isinstance(item, int | float) for item in value):
        return False
    return bool(MIN_DELAY <= value[0] <= value[1] <= MAX_DELAY)
