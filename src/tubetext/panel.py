"""The lower part of a page: run button, progress bar, one line per video, a message."""

import os
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from tkinter import ttk

from tubetext import look
from tubetext.core.models import (
    BatchStopped,
    Event,
    Result,
    Status,
    VideoFinished,
    VideoStarted,
)
from tubetext.look import Ui

CANNOT_OPEN = "The folder can't be opened."
_KINDS = {
    Status.SAVED: "saved",
    Status.SKIPPED: "saved",
    Status.PARTIAL: "warning",
    Status.FAILED: "failed",
}


def describe(result: Result) -> str:
    """Return the one-line status of a video for the progress list."""
    names = ", ".join(path.name for path in result.files)
    if result.status is Status.SAVED:
        return f"Saved: {names}" + (f" — {result.message}" if result.message else "")
    if result.status is Status.SKIPPED:
        return f"Already saved: {names}" + (f" — {result.message}" if result.message else "")
    if result.status is Status.PARTIAL:
        return f"Saved original only: {names} — {result.message}"
    return f"Failed: {result.message}"


def open_folder(folder: Path | None) -> bool:
    """Open a folder in Explorer, the only program TubeText starts (S3)."""
    starter = getattr(os, "startfile", None)
    if folder is None or not folder.is_dir() or starter is None:
        return False
    starter(str(folder))
    return True


class RunPanel:
    """Shows one run. It takes the last three rows of ``page``, starting at ``row``."""

    def __init__(
        self,
        page: ttk.Frame,
        row: int,
        ui: Ui,
        text: str,
        command: Callable[[], None],
        video_width: int = 120,
    ) -> None:
        """Build the panel. ``text`` and ``command`` belong to the run button."""
        self._ui = ui
        self._text = text
        self._rows: dict[str, str] = {}
        self._names: dict[str, str] = {}
        self.folder: Path | None = None
        self.counter = tk.StringVar(master=page, value="")
        self.message = tk.StringVar(master=page, value="")
        self._build_run(page, row, command)
        self._build_results(page, row + 1, video_width)
        page.rowconfigure(row + 1, weight=3)
        self._build_footer(page, row + 2)

    def _build_run(self, page: ttk.Frame, row: int, command: Callable[[], None]) -> None:
        px = self._ui.px
        run = ttk.Frame(page)
        run.grid(row=row, column=0, sticky="ew", pady=(px(20), px(10)))
        run.columnconfigure(1, weight=1)
        self.button = ttk.Button(
            run, text=self._text, command=command, style="Accent.TButton", width=16
        )
        self.button.grid(row=0, column=0, sticky="w", ipady=px(2))
        self.progress = ttk.Progressbar(run, mode="determinate")
        self.progress.grid(row=0, column=1, sticky="ew", padx=px(16))
        ttk.Label(run, textvariable=self.counter, width=8).grid(row=0, column=2, sticky="e")

    def _build_results(self, page: ttk.Frame, row: int, video_width: int) -> None:
        px = self._ui.px
        table = ttk.Frame(page)
        table.grid(row=row, column=0, sticky="nsew")
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.results = ttk.Treeview(
            table, columns=("video", "result"), show="tree headings", height=3
        )
        self.results.heading("#0", text="")
        self.results.heading("video", text="Video", anchor="w")
        self.results.heading("result", text="Result", anchor="w")
        self.results.column("#0", width=px(40), stretch=False, anchor="center")
        self.results.column("video", width=px(video_width), stretch=False)
        self.results.column("result", width=px(440))
        self.results.grid(row=0, column=0, sticky="nsew")
        bar = ttk.Scrollbar(table, orient="vertical", command=self.results.yview)
        bar.grid(row=0, column=1, sticky="ns", padx=(px(4), 0))
        self.results.configure(yscrollcommand=bar.set)
        self.results.bind("<<TreeviewSelect>>", lambda _event: self._show_selected())

    def _build_footer(self, page: ttk.Frame, row: int) -> None:
        px = self._ui.px
        bottom = ttk.Frame(page)
        bottom.grid(row=row, column=0, sticky="ew", pady=(px(12), 0))
        bottom.columnconfigure(0, weight=1)
        message = ttk.Label(bottom, textvariable=self.message, justify="left")
        message.grid(row=0, column=0, sticky="ew")
        look.wrapping(message)
        self.open_button = ttk.Button(bottom, text="Open folder", command=self.open_folder)
        self.open_button.grid(row=0, column=1, sticky="e", padx=(px(12), 0))
        self.open_button.state(["disabled"])

    # ---- one run

    def clear(self) -> None:
        """Forget the last run."""
        self.results.delete(*self.results.get_children())
        self._rows, self._names = {}, {}
        self.progress.configure(value=0)
        self.counter.set("")
        self.message.set("")

    def problem(self, text: str) -> None:
        """Add a line that belongs to no video."""
        self.results.insert("", "end", image=self._ui.icons["failed"], values=("", text))

    def expect(self, videos: list[tuple[str, str]], folder: Path) -> None:
        """Add a waiting line for every video: ID and name."""
        for video_id, name in videos:
            self._names[video_id] = name
            self._rows[video_id] = self.results.insert(
                "", "end", image=self._ui.icons["waiting"], values=(name, "Waiting")
            )
        self.folder = folder
        self.progress.configure(maximum=max(1, len(videos)), value=0)
        self.counter.set(f"0 of {len(videos)}" if videos else "")

    def running(self) -> None:
        """Turn the button into Stop."""
        self.button.configure(text="Stop")
        self.button.state(["!disabled"])
        self.open_button.state(["disabled"])

    def stopping(self) -> None:
        """Show that the run ends after the current video."""
        self.button.configure(text="Stopping…")
        self.button.state(["disabled"])

    def finished(self) -> None:
        """Turn the button back."""
        self.button.configure(text=self._text)
        self.button.state(["!disabled"])
        if self.folder is not None and self.folder.is_dir():
            self.open_button.state(["!disabled"])

    def show(self, event: Event) -> None:
        """Show what happened to a video."""
        if isinstance(event, VideoStarted):
            self._set_row(event.video_id, "working", "Working…")
        elif isinstance(event, VideoFinished):
            result = event.result
            self._set_row(result.video_id, _KINDS[result.status], describe(result))
            self.progress.configure(value=event.index)
            self.counter.set(f"{event.index} of {event.total}")
        elif isinstance(event, BatchStopped):
            for video_id in event.not_processed:
                self._set_row(video_id, "waiting", "Not processed")
            self.message.set(event.message)

    def progressed(self, video_id: str, text: str, done: float) -> None:
        """Show how far one line is. ``done`` counts whole lines and a part of this one."""
        self._set_row(video_id, "working", text, see=False)
        self.progress.configure(value=done)

    def _set_row(self, video_id: str, kind: str, text: str, *, see: bool = True) -> None:
        row = self._rows.get(video_id)
        if row is not None:
            values = (self._names[video_id], text)
            self.results.item(row, image=self._ui.icons[kind], values=values)
            if see:
                self.results.see(row)

    def _show_selected(self) -> None:
        """Show the whole line of the chosen row, which may be too long for the list."""
        for row in self.results.selection():
            values = self.results.item(row, "values")
            name, text = values[0], values[1]
            self.message.set(f"{name}: {text}" if name else str(text))

    def open_folder(self) -> None:
        """Open the output folder in Explorer."""
        if not open_folder(self.folder):
            self.message.set(CANNOT_OPEN)
