"""The Settings page: choices that are made once and count for every page."""

import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Protocol

from tubetext import look
from tubetext.core.config import Settings
from tubetext.look import Ui

INTRO = (
    "All choices are remembered. Those for transcripts and English versions count for the Save and "
    "the Inbox page."
)
NEXT_RUN = "This counts from the next run. The one that is running goes on as it began."
NOT_STORED = "This counts until you close the window. The settings file could not be written."
DEMO_ONLY = "Demo mode: this counts until you close the window. Your real settings don't change."
# AI programs ask TubeText's server, and it goes by the settings file, not by this window.
AI_NOT_STORED = (
    "The settings file can't be changed right now, so nothing has changed for AI programs. Close "
    "TubeText, open it again and try once more."
)
AI_IN_DEMO = "Demo mode: your real settings don't change, so nothing changes for AI programs."
REPLACED = (
    "The settings file was damaged. It was written again with the settings of this window, and a "
    "copy of the damaged one was kept."
)
OPTIONS = {
    "timestamps": (
        "Include timestamps",
        "In Markdown and text files. Subtitles and JSON always have times.",
    ),
    "clean": (
        "Clean text",
        "Chapters become headings, and paragraphs end where a sentence ends.",
    ),
    "side_by_side": (
        "Also save original and English side by side",
        "One more file with both in a table, if a video has an English version.",
    ),
    "use_google": (
        "Use Google Translate if YouTube has no English",
        "This sends the captions of the video to Google. Your recordings are never sent.",
    ),
    "ai_recordings": (
        "Let AI programs read transcripts of my own recordings",
        "Off: AI programs that you connected to TubeText can't list, search or read them. On: they "
        "can, and what they read goes to the company behind the AI. An AI program that can open "
        "files on this computer by itself is not stopped by this.",
    ),
}


HEADINGS = {"use_google": "English versions", "ai_recordings": "AI programs"}  # above these


class Host(Protocol):
    """What the page needs from the window."""

    settings: Settings
    timestamps: tk.BooleanVar
    clean: tk.BooleanVar
    side_by_side: tk.BooleanVar
    use_google: tk.BooleanVar
    ai_recordings: tk.BooleanVar

    @property
    def running(self) -> bool:
        """Whether something is being fetched."""
        ...

    def set_default_folder(self, folder: Path) -> str:
        """Remember another default folder. Returns what the user should know, or nothing."""
        ...

    def remember(self) -> str:
        """Store all choices. Returns what the user should know, or nothing."""
        ...

    def ai_may_read_recordings(self) -> bool:
        """Return what the settings file says now."""
        ...

    def let_ai_read_recordings(self, allowed: bool) -> str:
        """Store this choice at once. Returns what the user should know, or nothing."""
        ...


class SettingsPage:
    """Shows the choices. Each one is stored at once."""

    def __init__(self, page: ttk.Frame, ui: Ui, host: Host) -> None:
        """Build the page in ``page``."""
        self._page = page
        self._ui = ui
        self._host = host
        self.folder = tk.StringVar(master=page)
        self.message = tk.StringVar(master=page)
        page.columnconfigure(0, weight=1)
        self._heading(0, "Your folder", first=True)
        self._build_folder(page)
        self._heading(3, "Transcripts")
        row = 4
        for name, (text, about) in OPTIONS.items():
            if name in HEADINGS:
                self._heading(row, HEADINGS[name])
                row += 1
            store = self._store_for_ai if name == "ai_recordings" else self._store
            row = self._option(page, row, getattr(host, name), text, about, store)
        self._subtle(row, INTRO, above=20)
        message = ttk.Label(page, textvariable=self.message, justify="left")
        message.grid(row=row + 1, column=0, sticky="ew", pady=(ui.px(8), 0))
        look.wrapping(message)
        self.refresh()

    def _heading(self, row: int, text: str, *, first: bool = False) -> None:
        above = 0 if first else self._ui.px(20)
        ttk.Label(self._page, text=text, style="Section.TLabel").grid(
            row=row, column=0, sticky="w", pady=(above, self._ui.px(6))
        )

    def _subtle(self, row: int, text: str, *, left: int = 0, above: int = 0) -> None:
        px = self._ui.px
        look.note(self._page, self._ui, text=text).grid(
            row=row, column=0, sticky="ew", padx=(px(left), 0), pady=(px(above), 0)
        )

    def _build_folder(self, page: ttk.Frame) -> None:
        px = self._ui.px
        row = ttk.Frame(page)
        row.grid(row=1, column=0, sticky="ew")
        row.columnconfigure(0, weight=1)
        ttk.Entry(row, textvariable=self.folder, state="readonly").grid(
            row=0, column=0, sticky="ew"
        )
        self.change_button = ttk.Button(row, text="Change\u2026", command=self.change)
        self.change_button.grid(row=0, column=1, padx=(px(8), 0))
        self._subtle(
            2,
            "The Save page begins with it, the inbox saves into it, and the library shows "
            "what is in it. Files that are elsewhere stay there.",
            above=6,
        )

    def _option(
        self,
        page: ttk.Frame,
        row: int,
        variable: tk.BooleanVar,
        text: str,
        about: str,
        store: Callable[[], None],
    ) -> int:
        above = self._ui.px(6)
        ttk.Checkbutton(page, text=text, variable=variable, command=store).grid(
            row=row, column=0, sticky="w", pady=(above, 0)
        )
        self._subtle(row + 1, about, left=24)
        return row + 2

    def refresh(self) -> None:
        """Show the folder that is remembered, and what AI programs may read."""
        self.folder.set(self._host.settings.default_folder)
        self.show_ai_choice()
        self.message.set("")

    def change(self) -> None:
        """Let the user choose the default folder."""
        chosen = filedialog.askdirectory(
            parent=self._page, initialdir=self.folder.get(), title="Your folder for transcripts"
        )
        if chosen:
            self._told(self._host.set_default_folder(Path(chosen)))

    def _store(self) -> None:
        self._told(self._host.remember())

    def _store_for_ai(self) -> None:
        """Store the choice for AI programs, which counts at once, also during a run."""
        notice = self._host.let_ai_read_recordings(self._host.ai_recordings.get())
        self.refresh()
        self.message.set(notice)

    def show_ai_choice(self) -> None:
        """Show what counts for AI programs. Another window may have changed it."""
        self._host.ai_recordings.set(self._host.ai_may_read_recordings())

    def _told(self, notice: str) -> None:
        self.refresh()
        self.message.set(f"{NEXT_RUN if self._host.running else ''} {notice}".strip())
