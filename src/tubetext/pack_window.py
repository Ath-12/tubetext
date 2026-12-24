"""The dialog for an AI pack: how big its files are, and which language goes in."""

import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from tkinter import ttk

from tubetext import look
from tubetext.core.pack import DEFAULT_SIZE, PackOptions
from tubetext.dialog import Dialog

SIZES = {
    "About 25,000 tokens": 25_000,
    "About 50,000 tokens": 50_000,
    "About 100,000 tokens": DEFAULT_SIZE,
    "About 200,000 tokens": 200_000,
    "About 500,000 tokens": 500_000,
    "Everything in one file": 0,
}
LANGUAGES = {
    "English, if there is an English version": "english",
    "The original language": "original",
    "Both": "both",
}


class PackDialog(Dialog[PackOptions]):
    """Asks how to make a pack from one folder."""

    def __init__(
        self,
        parent: tk.Misc,
        ui: look.Ui,
        folder: Path,
        on_done: Callable[[PackOptions | None], None],
    ) -> None:
        """Build the dialog."""
        super().__init__(parent, ui, "One file for an AI", on_done)
        px, page = ui.px, self.page
        self._name = folder.name or "Transcripts"
        self.size = tk.StringVar(master=self.window, value=_key(SIZES, DEFAULT_SIZE))
        self.language = tk.StringVar(master=self.window, value=_key(LANGUAGES, "english"))
        ttk.Label(page, text=self._name, style="Section.TLabel", wraplength=px(440)).grid(
            row=0, column=0, columnspan=2, sticky="w"
        )
        ttk.Label(
            page,
            text="All transcripts of this folder go into one file that you can give to Claude, "
            "ChatGPT or NotebookLM. A long one is split into parts. A token is about three "
            "quarters of an English word; how many an AI can take at once depends on the AI.",
            wraplength=px(440),
            justify="left",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(px(8), px(8)))
        page.columnconfigure(1, weight=1)
        self.size_list = self.add_choice(2, "Size of a part", self.size, list(SIZES))
        self.add_choice(3, "Language", self.language, list(LANGUAGES))
        self.add_buttons(4, "Make the file")

    def answer(self) -> PackOptions:
        """Return what the user chose."""
        return PackOptions(self._name, SIZES[self.size.get()], LANGUAGES[self.language.get()])

    def forget(self) -> None:
        """Drop the variables now, in the window's thread."""
        del self.size, self.language


def _key(choices: dict[str, int] | dict[str, str], wanted: int | str) -> str:
    return next(text for text, value in choices.items() if value == wanted)
