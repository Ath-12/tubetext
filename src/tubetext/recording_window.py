"""The dialog for recordings, and the work of transcribing them."""

import threading
import time
import tkinter as tk
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, ttk

from tubetext import look
from tubetext.background import Put, Work
from tubetext.core.config import Settings, speech_model_folder
from tubetext.core.formatters import timestamp
from tubetext.core.models import BatchStopped, VideoFinished, VideoStarted
from tubetext.core.pipeline import BatchOptions
from tubetext.core.recordings import CONSENT, transcribe
from tubetext.core.speech import LANGUAGES, Recognizer
from tubetext.core.speech_models import (
    MODELS,
    ModelSession,
    SpeechError,
    StoppedError,
    download,
    is_there,
    megabytes,
    model_folder,
)
from tubetext.dialog import Dialog

TITLE = "Transcribe recordings"
FIND_OUT = "Find it out"
FILE_TYPES = [
    (
        "Sound and video",
        "*.m4a *.mp3 *.wav *.mp4 *.mkv *.webm *.mov *.ogg *.opus *.flac *.aac *.wma *.amr *.3gp "
        "*.avi *.wmv *.m4v *.mpg *.mpeg *.ts *.aiff *.aif *.caf",
    ),
    ("All files", "*.*"),
]
DEMO = "Demo mode: the words will be made up, and nothing is downloaded."
STOPPED_LOADING = "Stopped. The download goes on where it was the next time."
REPORT_SECONDS = 0.25
LONG_NAME = 60


@dataclass(frozen=True)
class Choice:
    """What the user wants. ``settings`` have the model and its folder."""

    files: tuple[Path, ...]
    language: str | None
    settings: Settings
    download: bool


@dataclass(frozen=True)
class Loading:
    """Event: bytes of the model that are there."""

    done: int
    whole: int


@dataclass(frozen=True)
class Listening:
    """Event: seconds of a recording that are done. ``key`` is its line."""

    index: int
    key: str
    done: float
    whole: float | None


class RecordingDialog(Dialog[Choice]):
    """Asks for the language and the model, and says what will be downloaded."""

    def __init__(
        self,
        parent: tk.Misc,
        ui: look.Ui,
        settings: Settings,
        recordings: Sequence[Path],
        on_done: Callable[[Choice | None], None],
        *,
        demo: bool = False,
    ) -> None:
        """Build the dialog."""
        super().__init__(parent, ui, TITLE, on_done)
        self._recordings = tuple(recordings)
        self._settings = settings
        self._demo = demo
        self.missing = False  # whether the chosen model has to be downloaded
        self.language = tk.StringVar(master=self.window, value=FIND_OUT)
        self.model = tk.StringVar(master=self.window)
        self.about = tk.StringVar(master=self.window)
        self._names = {
            f"{model.name}: {model.about}, {megabytes(model.size)}": name
            for name, model in MODELS.items()
        }
        self._build()
        self._refresh()

    def _build(self) -> None:
        px, page = self.ui.px, self.page
        names = [shorten(path.name) for path in self._recordings]
        text = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
        ttk.Label(page, text=text, style="Section.TLabel", wraplength=px(480)).grid(
            row=0, column=0, columnspan=2, sticky="w"
        )
        ttk.Label(
            page,
            text=f"This computer writes down what is said. The recording is not sent anywhere. "
            f"It can take as long as the recording, or longer.\n\n{CONSENT}",
            wraplength=px(480),
            justify="left",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(px(8), px(8)))
        page.columnconfigure(1, weight=1)
        choices = [FIND_OUT, *sorted(LANGUAGES.values())]
        self.language_list = self.add_choice(2, "Language spoken", self.language, choices)
        if not self._demo:
            self.model_list = self.add_choice(3, "Speech model", self.model, list(self._names))
            self.model_list.bind(
                "<<ComboboxSelected>>", lambda _event: self._model_chosen(), add=True
            )
            self.folder_button = ttk.Button(
                page, text="Other place for models\u2026", command=self.choose_folder
            )
            self.folder_button.grid(row=4, column=1, sticky="w", pady=(px(8), 0), padx=(px(12), 0))
        ttk.Label(page, textvariable=self.about, wraplength=px(480), justify="left").grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(px(16), 0)
        )
        self.accept_button = self.add_buttons(6, "")
        self.accept_button.configure(width=24)

    def _model_chosen(self) -> None:
        self._settings = replace(self._settings, speech_model=self._names[self.model.get()])
        self._refresh()

    def choose_folder(self) -> None:
        """Let the user keep the models elsewhere, for example on another drive."""
        now = speech_model_folder(self._settings)
        chosen = filedialog.askdirectory(
            parent=self.window,
            title="Folder for speech models",
            initialdir=str(now if now.is_dir() else Path.home()),
        )
        if chosen:
            folder = str(Path(chosen).absolute())
            self._settings = replace(self._settings, speech_model_folder=folder)
            self._refresh()

    def _refresh(self) -> None:
        if self._demo:
            self.about.set(DEMO)
            self.accept_button.configure(text="Transcribe")
            return
        model = MODELS[self._settings.speech_model]
        self.model.set(next(t for t, name in self._names.items() if name == model.name))
        folder = model_folder(speech_model_folder(self._settings), model)
        # Kept until the answer: only what was shown here may be downloaded.
        self.missing = not is_there(speech_model_folder(self._settings), model)
        if self.missing:
            self.about.set(
                f"This model is not on your computer yet. {megabytes(model.size)} will be "
                f"downloaded once.\nFrom: huggingface.co/{model.repository}\nTo: {folder}"
            )
        else:
            self.about.set(f"The model is on your computer, in {folder}")
        self.accept_button.configure(
            text="Download and transcribe" if self.missing else "Transcribe"
        )

    def answer(self) -> Choice:
        """Return what the user chose."""
        codes = {name: code for code, name in LANGUAGES.items()}
        return Choice(
            self._recordings, codes.get(self.language.get()), self._settings, self.missing
        )

    def forget(self) -> None:
        """Drop the variables now, in the window's thread."""
        del self.language, self.model, self.about


def shorten(name: str) -> str:
    """Return the start and the end of a long file name."""
    return name if len(name) <= LONG_NAME else f"{name[: LONG_NAME - 12]}\u2026{name[-11:]}"


def heard(event: Listening) -> tuple[str, float]:
    """Return how far a recording is, as text and for the progress bar."""
    whole = max(event.whole or 0.0, event.done)
    hours = whole >= 3600
    text = f"Listening: {timestamp(int(event.done), hours)}"
    if event.whole:
        text += f" of {timestamp(int(whole), hours)}"
    return text, event.index - 1 + (event.done / whole if event.whole and whole else 0.0)


# ---- the work. It holds no reference to the window.


def transcribe_work(
    choice: Choice,
    options: BatchOptions,
    make_recognizer: Callable[[Settings], Recognizer],
    make_session: Callable[[], ModelSession] = ModelSession,
) -> Work:
    """Return the work: get the model if the user agreed to it, then one file after another."""

    def work(put: Put, stop: threading.Event) -> None:
        settings = choice.settings
        left = list(map(str, choice.files))
        loading = choice.download
        try:
            if choice.download:
                report = _now_and_then(lambda done, whole: put(Loading(int(done), int(whole or 0))))
                root, model = speech_model_folder(settings), MODELS[settings.speech_model]
                with make_session() as session:
                    download(root, model, session, report, stop)
            loading = False
            recognizer = make_recognizer(settings)
            for index, path in enumerate(choice.files, 1):
                _transcribe_one(put, stop, recognizer, options, choice, index, path)
                left.pop(0)
        except StoppedError:
            put(BatchStopped(STOPPED_LOADING if loading else "Stopped.", tuple(left)))
        except SpeechError:
            put(BatchStopped("", tuple(left)))
            raise

    return work


def _transcribe_one(  # noqa: PLR0913
    put: Put,
    stop: threading.Event,
    recognizer: Recognizer,
    options: BatchOptions,
    choice: Choice,
    index: int,
    path: Path,
) -> None:
    if stop.is_set():
        raise StoppedError
    count = len(choice.files)
    put(VideoStarted(index, count, str(path)))
    result = transcribe(
        path,
        options,
        recognizer,
        lambda: datetime.now().astimezone(),
        _now_and_then(lambda done, whole: put(Listening(index, str(path), done, whole))),
        stop,
        choice.language,
    )
    put(VideoFinished(index, count, replace(result, video_id=str(path))))


def _now_and_then(report: Callable[[float, float | None], None]) -> Callable[..., None]:
    """Pass on only a few reports a second, so that the window isn't flooded."""
    last = 0.0

    def seldom(done: float, whole: float | None) -> None:
        nonlocal last
        if time.monotonic() - last >= REPORT_SECONDS:
            last = time.monotonic()
            report(done, whole)

    return seldom
