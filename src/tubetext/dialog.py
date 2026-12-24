"""What the small windows in front of the main one have in common."""

import tkinter as tk
from collections.abc import Callable
from tkinter import ttk
from typing import Generic, TypeVar

from tubetext import look

_Answer = TypeVar("_Answer")


class Dialog(Generic[_Answer]):
    """A window with a question. ``on_done`` gets the answer, or None if the user cancels."""

    def __init__(
        self,
        parent: tk.Misc,
        ui: look.Ui,
        title: str,
        on_done: Callable[[_Answer | None], None],
    ) -> None:
        """Build an empty dialog. The caller fills ``page`` and calls ``show``."""
        self.ui = ui
        self._on_done = on_done
        self.window = tk.Toplevel(parent)
        self.window.withdraw()
        self.window.title(title)
        self.window.configure(background=ui.palette.background)
        self.window.transient(parent.winfo_toplevel())
        self.window.resizable(False, False)
        self.window.columnconfigure(0, weight=1)
        self.page = ttk.Frame(self.window, padding=ui.px(20))
        self.page.grid(sticky="nsew")
        self.page.columnconfigure(0, weight=1)
        self.window.protocol("WM_DELETE_WINDOW", self.cancel)
        self.window.bind("<Escape>", lambda _event: self.cancel())

    def add_choice(
        self, row: int, label: str, variable: tk.StringVar, values: list[str]
    ) -> ttk.Combobox:
        """Add a list to choose from, with its name to the left."""
        px = self.ui.px
        ttk.Label(self.page, text=label).grid(row=row, column=0, sticky="w", pady=(px(8), 0))
        choice = ttk.Combobox(
            self.page, textvariable=variable, values=values, state="readonly", width=40
        )
        choice.grid(row=row, column=1, sticky="ew", pady=(px(8), 0), padx=(px(12), 0))
        choice.bind("<<ComboboxSelected>>", lambda _event: choice.selection_clear())
        choice.bind("<Return>", lambda _event: self.accept())
        choice.bind("<Key>", lambda event: jump(choice, event.char))
        return choice

    def add_buttons(self, row: int, text: str) -> ttk.Button:
        """Add Cancel and the button that accepts, and return the latter."""
        px = self.ui.px
        buttons = ttk.Frame(self.page)
        buttons.grid(row=row, column=0, columnspan=2, sticky="e", pady=(px(20), 0))
        ttk.Button(buttons, text="Cancel", command=self.cancel).grid(row=0, column=0)
        accept = ttk.Button(buttons, text=text, command=self.accept, style="Accent.TButton")
        accept.grid(row=0, column=1, padx=(px(8), 0))
        return accept

    def show(self, first: tk.Misc) -> None:
        """Show the dialog over the window and give the keyboard to ``first``."""
        self.window.update_idletasks()
        parent = self.window.master.winfo_toplevel()
        left = parent.winfo_rootx() + (parent.winfo_width() - self.window.winfo_reqwidth()) // 2
        top, screen = parent.winfo_rooty() + self.ui.px(60), self.window.winfo_screenheight()
        if 0 <= top < screen:  # Tk only knows the size of the main screen
            top = max(min(top, screen - self.window.winfo_reqheight() - self.ui.px(90)), 0)
        if parent.winfo_rootx() + parent.winfo_width() > 0:  # else it is on a screen on the left
            left = max(left, 0)
        self.window.geometry(f"+{left}+{top}")
        self.window.deiconify()
        look.dark_title_bar(self.window, self.ui.palette.name == "dark")
        self.window.grab_set()
        first.focus_set()

    def answer(self) -> _Answer:
        """Return what the user chose."""
        raise NotImplementedError

    def accept(self) -> None:
        """Close the dialog with the user's choices."""
        self._close(self.answer())

    def cancel(self) -> None:
        """Close the dialog. Nothing is done."""
        self._close(None)

    def _close(self, answer: _Answer | None) -> None:
        self.window.grab_release()
        self.window.destroy()
        self.forget()
        self._on_done(answer)

    def forget(self) -> None:
        """Drop the variables now, in the window's thread (DECISIONS D43)."""


def jump(choice: ttk.Combobox, letter: str) -> None:
    """Go to the next entry with this first letter, as in other lists of Windows."""
    if not letter.isalpha():
        return
    values = [str(value).lower() for value in choice["values"]]
    now = choice.current()
    for number in [*range(now + 1, len(values)), *range(now + 1)]:
        if values[number].startswith(letter.lower()):
            choice.current(number)
            choice.event_generate("<<ComboboxSelected>>")
            return
