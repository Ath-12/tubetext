"""The Check window: what the doctor found, and what to do about it."""

import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from tubetext import look, services
from tubetext.background import Background, Outcome, Put, Work
from tubetext.core.config import Settings
from tubetext.core.doctor import Check, State, examine, report
from tubetext.look import Ui

_ICONS = {State.OK: "saved", State.NOTE: "warning", State.PROBLEM: "failed"}


class CheckWindow:
    """Shows the checks one by one. Nothing is sent unless the user clicks the button for it."""

    def __init__(
        self, parent: tk.Tk | tk.Toplevel, ui: Ui, settings: Settings, chosen: Path, *, demo: bool
    ) -> None:
        """Build the window and start with the checks that need no network.

        ``chosen`` is the folder on the Save page.
        """
        self._ui = ui
        self._demo = demo
        self._checks: list[Check] = []
        self._asked = False
        self._closing = False
        self._next: tuple[Settings, Path] | None = None
        self.window = tk.Toplevel(parent)
        self.background = Background(self.window)
        self.message = tk.StringVar(master=self.window)
        self._build(parent)
        self._start(_all_checks(settings, chosen, demo), "Checking\u2026")

    def _build(self, parent: tk.Tk | tk.Toplevel) -> None:
        px, palette, window = self._ui.px, self._ui.palette, self.window
        window.withdraw()
        window.title("Check TubeText")
        window.configure(background=palette.background)
        window.transient(parent)
        window.minsize(px(480), px(360))
        window.columnconfigure(0, weight=1)
        window.rowconfigure(0, weight=1)
        frame = ttk.Frame(window, padding=px(16))
        frame.grid(sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        self.text = tk.Text(
            frame,
            wrap="word",
            font="SunValleyBodyFont",
            background=palette.field,
            foreground=palette.text,
            selectbackground=look.ACCENT,
            selectforeground="#ffffff",
            relief="flat",
            borderwidth=0,
            highlightthickness=1,
            highlightbackground=palette.border,
            highlightcolor=look.ACCENT,
            padx=px(12),
            pady=px(10),
            state="disabled",
        )
        indent = px(28)
        self.text.tag_configure("name", font="SunValleyBodyStrongFont", spacing1=px(8))
        self.text.tag_configure("text", lmargin1=indent, lmargin2=indent)
        self.text.tag_configure(
            "advice", lmargin1=indent, lmargin2=indent, font="SunValleyBodyStrongFont"
        )
        self.text.grid(row=0, column=0, sticky="nsew")
        self.text.bind("<Button-1>", lambda _event: self.text.focus_set())
        bar = ttk.Scrollbar(frame, orient="vertical", command=self.text.yview)
        bar.grid(row=0, column=1, sticky="ns", padx=(px(4), 0))
        self.text.configure(yscrollcommand=bar.set)
        ttk.Label(frame, textvariable=self.message, wraplength=px(560), justify="left").grid(
            row=1, column=0, sticky="w", pady=(px(10), 0)
        )
        row = ttk.Frame(frame)
        row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(px(12), 0))
        row.columnconfigure(2, weight=1)
        self.ask_button = ttk.Button(row, text="Ask YouTube once", command=self.ask)
        self.ask_button.grid(row=0, column=0)
        self.copy_button = ttk.Button(row, text="Copy report", command=self.copy)
        self.copy_button.grid(row=0, column=1, padx=(px(8), 0))
        ttk.Button(row, text="Close", command=self.close, style="Accent.TButton").grid(
            row=0, column=3
        )
        window.bind("<Escape>", lambda _event: self.close())
        window.protocol("WM_DELETE_WINDOW", self.close)

    def show(self) -> None:
        """Show the window over the main one, also again if it was just closed."""
        self._closing = False
        px, parent = self._ui.px, self.window.master
        width, height = px(620), px(560)
        left = parent.winfo_rootx() + max((parent.winfo_width() - width) // 2, 0)
        self.window.geometry(f"{width}x{height}+{left}+{parent.winfo_rooty() + px(40)}")
        self.window.deiconify()
        look.dark_title_bar(self.window, self._ui.palette.name == "dark")
        self.window.focus_set()

    def again(self, settings: Settings, chosen: Path) -> None:
        """Check everything anew, because something may have changed since."""
        if self.background.running:
            self._next = (settings, chosen)  # after the one that runs now
            return
        self._next, self._checks, self._asked = None, [], False
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")
        self._start(_all_checks(settings, chosen, self._demo), "Checking\u2026")

    def close(self) -> None:
        """Close the window. Checks that still run are not waited for."""
        if self.background.running:
            self._closing = True  # the window is only hidden, until the thread has ended
            self.window.withdraw()
        else:
            self.window.destroy()

    def ask(self) -> None:
        """Send the one request."""
        if not self.background.running:
            self._asked = True
            self._start(_one_request(self._demo), "Asking YouTube\u2026")

    def copy(self) -> None:
        """Copy everything as text."""
        self.window.clipboard_clear()
        self.window.clipboard_append(report(self._checks))
        self.message.set("Copied. The names of your videos are not in it.")

    def _start(self, work: Work, message: str) -> None:
        self.message.set(message)
        for button in (self.ask_button, self.copy_button):
            button.state(["disabled"])
        self.background.start(work, self._add, self._finish)

    def _add(self, event: object) -> None:
        if not isinstance(event, Check):
            return
        self._checks.append(event)
        self.text.configure(state="normal")
        if len(self._checks) > 1:
            self.text.insert("end", "\n")
        self.text.image_create(
            "end", image=self._ui.icons[_ICONS[event.state]], padx=self._ui.px(4)
        )
        self.text.insert("end", f" {event.name}\n", "name")
        self.text.insert("end", event.text, "text")
        if event.advice:
            self.text.insert("end", f"\n{event.advice}", "advice")
        self.text.configure(state="disabled")
        self.text.see("end")

    def _finish(self, outcome: Outcome) -> None:
        if self._closing:
            self.window.destroy()
            return
        if self._next is not None:
            self.again(*self._next)
            return
        for button in (self.ask_button, self.copy_button):
            button.state(["!disabled"])
        if not self._asked:
            self.text.see("1.0")
        problems = sum(check.state is State.PROBLEM for check in self._checks)
        found = {0: "No problem found.", 1: "One problem found."}
        self.message.set(outcome.message or found.get(problems, f"{problems} problems found."))


# ---- the work. It holds no reference to the window.


def _all_checks(settings: Settings, chosen: Path, demo: bool) -> Work:
    folder = services.saved_options(settings, demo).folder

    def work(put: Put, _stop: threading.Event) -> None:
        for check in examine(services.doctor_place(folder, demo, chosen)):
            put(check)

    return work


def _one_request(demo: bool) -> Work:
    def work(put: Put, _stop: threading.Event) -> None:
        put(services.ask_youtube(demo))

    return work
