"""Desktop window front-end (tkinter).

The window only shows things. All work runs in one background thread, which
sends events through a queue that the window reads every 100 ms (SPEC 4.1).
"""

import contextlib
import logging
import os
import queue
import sys
import threading
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from tkinter import filedialog, font, ttk

from tubetext import __version__
from tubetext.core.config import (
    Settings,
    config_path,
    load_settings,
    log_path,
    save_settings,
    start_logging,
)
from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.models import (
    BatchStopped,
    Event,
    Result,
    Status,
    VideoFinished,
    VideoStarted,
)
from tubetext.core.pipeline import BatchOptions, Services, process_batch
from tubetext.core.urls import parse_links
from tubetext.services import make_services

_log = logging.getLogger("tubetext.gui")

HINT = "Paste one or more YouTube links, one per line"
POLL_MS = 100
CRASH_MESSAGE = FetchError(ErrorKind.UNKNOWN).message

ServicesFactory = Callable[[Settings], Services]


@dataclass(frozen=True)
class _Finished:
    """Internal event: the background thread has ended."""

    crashed: bool = False


def describe(result: Result) -> str:
    """Return the one-line status of a video for the progress list."""
    names = ", ".join(path.name for path in result.files)
    if result.status is Status.SAVED:
        return f"✅ saved: {names}"
    if result.status is Status.SKIPPED:
        return f"✅ already saved: {names}"
    if result.status is Status.PARTIAL:
        return f"⚠️ saved original only: {names} — {result.message}"
    return f"❌ failed: {result.message}"


class App:
    """The TubeText window."""

    def __init__(
        self,
        root: tk.Tk | tk.Toplevel,
        settings: Settings,
        notice: str | None = None,
        make_batch_services: ServicesFactory = make_services,
        settings_file: Path | None = None,
    ) -> None:
        """Build the window in ``root``. ``notice`` is shown once, e.g. after a reset."""
        self.root = root
        self.settings = settings
        self._make_services = make_batch_services
        self._settings_file = settings_file or config_path()
        self._events: queue.Queue[Event | _Finished] = queue.Queue()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._closing = False
        self._rows: dict[str, str] = {}
        self._hint_shown = False
        self._last_folder: Path | None = None

        self.folder = tk.StringVar(value=settings.default_folder)
        self.make_default = tk.BooleanVar(value=False)
        self.file_format = tk.StringVar(value=settings.format)
        self.timestamps = tk.BooleanVar(value=settings.timestamps)
        self.save_english = tk.BooleanVar(value=settings.save_english)
        self.force = tk.BooleanVar(value=False)
        self.counter = tk.StringVar(value="")
        self.message = tk.StringVar(value=notice or "")

        root.title(f"TubeText {__version__}")
        root.minsize(640, 520)
        if isinstance(root, tk.Tk):
            root.report_callback_exception = self._report_crash
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self._show_hint()

    # ---- layout

    def _build(self) -> None:
        frame = ttk.Frame(self.root, padding=12)
        frame.grid(sticky="nsew")
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(6, weight=1)

        ttk.Label(frame, text="YouTube links").grid(row=0, column=0, columnspan=2, sticky="w")
        self.paste_button = ttk.Button(frame, text="Paste", command=self.paste)
        self.paste_button.grid(row=0, column=3, sticky="e")
        links = ttk.Frame(frame)
        links.grid(row=1, column=0, columnspan=4, sticky="nsew", pady=(4, 10))
        links.columnconfigure(0, weight=1)
        self.links = tk.Text(links, height=6, wrap="none", undo=True, font="TkDefaultFont")
        self._text_color = self.links.cget("foreground")
        self.links.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(links, orient="vertical", command=self.links.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.links.configure(yscrollcommand=scroll.set)
        self.links.bind("<FocusIn>", lambda _event: self._hide_hint())
        self.links.bind("<FocusOut>", lambda _event: self._show_hint())

        ttk.Label(frame, text="Save to").grid(row=2, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.folder, state="readonly").grid(
            row=2, column=1, columnspan=2, sticky="ew", padx=(8, 8)
        )
        self.browse_button = ttk.Button(frame, text="Browse…", command=self.browse)
        self.browse_button.grid(row=2, column=3, sticky="e")
        ttk.Checkbutton(frame, text="Make this my default", variable=self.make_default).grid(
            row=3, column=1, sticky="w", padx=(8, 0), pady=(2, 8)
        )

        ttk.Label(frame, text="Format").grid(row=4, column=0, sticky="nw")
        choices = ttk.Frame(frame)
        choices.grid(row=4, column=1, columnspan=3, sticky="w", padx=(8, 0))
        formats = ttk.Frame(choices)
        formats.grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(formats, text="Markdown (.md)", value="md", variable=self.file_format).grid(
            row=0, column=0, sticky="w"
        )
        ttk.Radiobutton(formats, text="Text (.txt)", value="txt", variable=self.file_format).grid(
            row=0, column=1, sticky="w", padx=(16, 0)
        )
        options = [
            ("Include timestamps", self.timestamps),
            ("Also save an English version when the video is not in English", self.save_english),
            ("Save again even if it exists", self.force),
        ]
        for number, (text, variable) in enumerate(options, start=1):
            ttk.Checkbutton(choices, text=text, variable=variable).grid(
                row=number, column=0, sticky="w", pady=(4 if number == 1 else 0, 0)
            )

        run = ttk.Frame(frame)
        run.grid(row=5, column=0, columnspan=4, sticky="ew", pady=(12, 8))
        run.columnconfigure(1, weight=1)
        self.run_button = ttk.Button(run, text="Get transcripts", command=self.start, width=16)
        self.run_button.grid(row=0, column=0, sticky="w")
        self.progress = ttk.Progressbar(run, mode="determinate")
        self.progress.grid(row=0, column=1, sticky="ew", padx=12)
        ttk.Label(run, textvariable=self.counter, width=10).grid(row=0, column=2, sticky="e")

        table = ttk.Frame(frame)
        table.grid(row=6, column=0, columnspan=4, sticky="nsew")
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.results = ttk.Treeview(table, columns=("video", "result"), show="headings", height=8)
        self.results.heading("video", text="Video")
        self.results.heading("result", text="Result")
        self.results.column("video", width=120, stretch=False)
        self.results.column("result", width=480)
        self.results.grid(row=0, column=0, sticky="nsew")
        bar = ttk.Scrollbar(table, orient="vertical", command=self.results.yview)
        bar.grid(row=0, column=1, sticky="ns")
        self.results.configure(yscrollcommand=bar.set)
        self.results.bind("<<TreeviewSelect>>", lambda _event: self._show_selected())

        bottom = ttk.Frame(frame)
        bottom.grid(row=7, column=0, columnspan=4, sticky="ew", pady=(8, 0))
        bottom.columnconfigure(0, weight=1)
        ttk.Label(bottom, textvariable=self.message, wraplength=560, justify="left").grid(
            row=0, column=0, sticky="w"
        )
        self.open_button = ttk.Button(bottom, text="Open folder", command=self.open_folder)
        self.open_button.grid(row=0, column=1, sticky="e")
        self.open_button.state(["disabled"])

    # ---- links box

    def _show_hint(self) -> None:
        if not self.links.get("1.0", "end").strip():
            self.links.insert("1.0", HINT)
            self.links.configure(foreground="gray")
            self._hint_shown = True

    def _hide_hint(self) -> None:
        if self._hint_shown:
            self.links.delete("1.0", "end")
            self.links.configure(foreground=self._text_color)
            self._hint_shown = False

    def link_text(self) -> str:
        """Return what the user typed, without the hint."""
        return "" if self._hint_shown else self.links.get("1.0", "end")

    def paste(self) -> None:
        """Add the clipboard text to the links box."""
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            self.message.set("The clipboard has no text.")
            return
        self._hide_hint()
        current = self.links.get("1.0", "end").strip()
        self.links.insert("end", ("\n" if current else "") + text.strip() + "\n")

    def browse(self) -> None:
        """Let the user choose the output folder."""
        chosen = filedialog.askdirectory(
            parent=self.root, initialdir=self.folder.get(), title="Save transcripts to"
        )
        if chosen:
            self.folder.set(str(Path(chosen)))

    # ---- running a batch

    @property
    def running(self) -> bool:
        """Whether a batch is being processed."""
        return self._worker is not None and self._worker.is_alive()

    def start(self) -> None:
        """Start the batch, or stop it when one is running."""
        if self.running:
            self.stop()
            return
        parsed = parse_links(self.link_text())
        self.results.delete(*self.results.get_children())
        self._rows = {}
        for error in parsed.errors:
            self.results.insert("", "end", values=("", f"❌ {error}"))
        if not parsed.video_ids:
            self.message.set("Paste at least one YouTube video link." if not parsed.errors else "")
            return
        if len(parsed.video_ids) > self.settings.max_batch:
            self.message.set(
                f"That's {len(parsed.video_ids)} videos. The limit is {self.settings.max_batch} "
                "per run, so please split them up."
            )
            return
        for video_id in parsed.video_ids:
            self._rows[video_id] = self.results.insert("", "end", values=(video_id, "waiting"))
        self._remember_choices()
        folder = Path(self.folder.get())
        self._last_folder = folder
        options = BatchOptions(
            folder=folder,
            file_format=self.file_format.get(),
            timestamps=self.timestamps.get(),
            save_english=self.save_english.get(),
            paragraph_seconds=self.settings.paragraph_seconds,
            delay_seconds=self.settings.delay_seconds,
            force=self.force.get(),
        )
        self._stop.clear()
        self.progress.configure(maximum=len(parsed.video_ids), value=0)
        self.counter.set(f"0 of {len(parsed.video_ids)}")
        self.message.set("")
        self.run_button.configure(text="Stop")
        self.open_button.state(["disabled"])
        self._worker = threading.Thread(
            target=_work,
            args=(parsed.video_ids, options, self.settings, self._make_services),
            kwargs={"events": self._events, "stop": self._stop},
            name="tubetext-batch",
            daemon=True,
        )
        self._worker.start()
        self.root.after(POLL_MS, self._poll)

    def stop(self) -> None:
        """Ask the batch to stop after the current video."""
        self._stop.set()
        self.run_button.configure(text="Stopping…")
        self.run_button.state(["disabled"])

    def _remember_choices(self) -> None:
        changes: dict[str, object] = {
            "format": self.file_format.get(),
            "timestamps": self.timestamps.get(),
            "save_english": self.save_english.get(),
        }
        if self.make_default.get():
            changes["default_folder"] = self.folder.get()
        updated = replace(self.settings, **changes)  # type: ignore[arg-type]
        if updated != self.settings:
            self.settings = updated
            save_settings(updated, self._settings_file)

    def _poll(self) -> None:
        """Show what the background thread reported. Runs in the window's thread."""
        while True:
            try:
                event = self._events.get_nowait()
            except queue.Empty:
                break
            if isinstance(event, _Finished):
                self._finish(event)
                return
            self._show(event)
        self.root.after(POLL_MS, self._poll)

    def _show(self, event: Event) -> None:
        if isinstance(event, VideoStarted):
            self._set_row(event.video_id, "⏳ working")
        elif isinstance(event, VideoFinished):
            self._set_row(event.result.video_id, describe(event.result))
            self.progress.configure(value=event.index)
            self.counter.set(f"{event.index} of {event.total}")
        elif isinstance(event, BatchStopped):
            for video_id in event.not_processed:
                self._set_row(video_id, "not processed")
            self.message.set(event.message)

    def _set_row(self, video_id: str, text: str) -> None:
        row = self._rows.get(video_id)
        if row is not None:
            self.results.item(row, values=(video_id, text))
            self.results.see(row)

    def _show_selected(self) -> None:
        """Show the whole line of the chosen row, which may be too long for the list."""
        for row in self.results.selection():
            values = self.results.item(row, "values")
            video_id, text = values[0], values[1]
            self.message.set(f"{video_id}: {text}" if video_id else str(text))

    def _finish(self, event: _Finished) -> None:
        self._worker = None
        if self._closing:
            self.root.destroy()
            return
        if event.crashed:
            self.message.set(CRASH_MESSAGE)
        self.run_button.configure(text="Get transcripts")
        self.run_button.state(["!disabled"])
        if self._last_folder is not None and self._last_folder.is_dir():
            self.open_button.state(["!disabled"])

    # ---- other buttons and closing

    def open_folder(self) -> None:
        """Open the output folder in Explorer (the only program TubeText starts, S3)."""
        folder = self._last_folder
        starter = getattr(os, "startfile", None)
        if folder is None or not folder.is_dir() or starter is None:
            self.message.set("The folder can't be opened.")
            return
        starter(str(folder))

    def close(self) -> None:
        """Close the window. A running batch first finishes the current video."""
        if not self.running:
            self.root.destroy()
            return
        self._closing = True
        self._stop.set()
        self.root.withdraw()

    def _report_crash(self, *_details: object) -> None:
        _log.error("error in the window", exc_info=sys.exc_info())
        self.message.set(CRASH_MESSAGE)


def _work(
    video_ids: tuple[str, ...],
    options: BatchOptions,
    settings: Settings,
    make_batch_services: ServicesFactory,
    *,
    events: "queue.Queue[Event | _Finished]",
    stop: threading.Event,
) -> None:
    """Run the batch in the background thread.

    It gets no reference to the window: tkinter may only be used from the
    window's own thread.
    """
    crashed = False
    try:
        services = make_batch_services(settings)
        try:
            process_batch(video_ids, options, services, events.put, stop)
        finally:
            services.close()
    except Exception:
        _log.exception("the batch crashed")
        crashed = True
    events.put(_Finished(crashed))


def _sharp_on_windows() -> None:
    """Ask Windows not to blur the window on high-resolution screens."""
    windll = getattr(__import__("ctypes"), "windll", None)
    if windll is not None:
        with contextlib.suppress(AttributeError, OSError):
            windll.shcore.SetProcessDpiAwareness(1)


def main() -> int:
    """Open the desktop window and return the exit code."""
    start_logging(log_path())
    settings, notice = load_settings(config_path())
    _sharp_on_windows()
    try:
        root = tk.Tk()
    except tk.TclError:
        _log.exception("the window can't be opened")
        if sys.stderr is not None:
            sys.stderr.write("The TubeText window can't be opened on this computer.\n")
        return 1
    for name in ("TkDefaultFont", "TkTextFont", "TkHeadingFont", "TkMenuFont"):
        with contextlib.suppress(tk.TclError):
            font.nametofont(name).configure(size=10)
    App(root, settings, notice)
    root.mainloop()
    return 0
