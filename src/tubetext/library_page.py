"""The Library page: search in everything that was saved, and make files from many files."""

import threading
import tkinter as tk
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Protocol

from tubetext import look
from tubetext.background import Background, Outcome, Put, Work
from tubetext.core.convert import Converted, clean_copies
from tubetext.core.formatters import timestamp
from tubetext.core.library import (
    Changes,
    Entry,
    Found,
    Hit,
    Library,
    Video,
    excerpt,
)
from tubetext.core.pack import PackOptions, choose_files, make_pack
from tubetext.core.pairs import Paired, make_pairs
from tubetext.core.tokens import about
from tubetext.look import ACCENT, Ui
from tubetext.pack_window import PackDialog
from tubetext.panel import CANNOT_OPEN, open_folder
from tubetext.words import BEING_UPDATED, answer, files, videos, when

EMPTY = "Nothing saved yet. Transcripts from the Save and Inbox pages show up here."
NO_FOLDER = "Nothing saved yet in {}"
MOST_SHOWN = 100
SHORT = 140  # characters of a passage in the list

Tool = Callable[[Path], str]


class Host(Protocol):
    """What the page needs from the window."""

    state_folder: Path

    def default_folder(self) -> Path:
        """Return the folder that is searched."""
        ...

    def idle(self) -> None:
        """Say that the page has finished its work."""
        ...


@dataclass(frozen=True)
class _Reading:
    """Internal event: files are being read into the index."""

    done: int
    count: int


@dataclass(frozen=True)
class _Answer:
    """Internal event: what to show. Without a question these are the newest videos."""

    question: str
    changes: Changes
    found: Found | None
    newest: tuple[Video, ...]


@dataclass(frozen=True)
class _Made:
    """Internal event: a tool has made its files."""

    folder: Path
    message: str


@dataclass(frozen=True)
class _Row:
    """One line of the list, and what is shown below it."""

    entry: Entry
    url: str
    text: str
    words: tuple[tuple[int, int], ...] = ()


class LibraryPage:
    """Shows the saved videos, or the passages that were found."""

    def __init__(self, page: ttk.Frame, window: tk.Tk | tk.Toplevel, ui: Ui, host: Host) -> None:
        """Build the page in ``page``."""
        self._page = page
        self._ui = ui
        self._host = host
        # Searching is possible while videos are fetched, so it has a thread of its own.
        self.background = Background(window)
        self._again = False
        self._tool_runs = False
        self._kept = ""  # what a tool made: it stays when the page is shown again after it
        self._made_in: Path | None = None
        self._shown: dict[str, _Row] = {}
        self.dialog: PackDialog | None = None
        self.question = tk.StringVar(master=page)
        self.message = tk.StringVar(master=page)
        page.columnconfigure(0, weight=1)
        self._build_search(page)
        self._build_list(page)
        self._build_passage(page)
        self._build_footer(page)
        self._show_row(None)

    # ---- layout

    def _build_search(self, page: ttk.Frame) -> None:
        px = self._ui.px
        ttk.Label(page, text="Search in everything you saved", style="Section.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, px(6))
        )
        row = ttk.Frame(page)
        row.grid(row=1, column=0, sticky="ew")
        row.columnconfigure(0, weight=1)
        self.entry = ttk.Entry(row, textvariable=self.question)
        self.entry.grid(row=0, column=0, sticky="ew")
        self.entry.bind("<Return>", lambda _event: self.refresh())
        self.entry.bind("<Escape>", lambda _event: self._clear())
        self.button = ttk.Button(row, text="Search", command=self.refresh, style="Accent.TButton")
        self.button.grid(row=0, column=1, padx=(px(8), 0))

    def _build_list(self, page: ttk.Frame) -> None:
        px = self._ui.px
        table = ttk.Frame(page)
        table.grid(row=2, column=0, sticky="nsew", pady=(px(12), 0))
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        page.rowconfigure(2, weight=1)
        self.list = ttk.Treeview(
            table, columns=("video", "time", "text"), show="headings", selectmode="browse", height=4
        )
        self.list.heading("video", text="Video", anchor="w")
        self.list.heading("time", text="Time", anchor="w")
        self.list.heading("text", text="Text", anchor="w")
        self.list.column("video", width=px(220), stretch=False)
        self.list.column("time", width=px(80), stretch=False)
        self.list.column("text", width=px(330))
        self.list.grid(row=0, column=0, sticky="nsew")
        bar = ttk.Scrollbar(table, orient="vertical", command=self.list.yview)
        bar.grid(row=0, column=1, sticky="ns", padx=(px(4), 0))
        self.list.configure(yscrollcommand=bar.set)
        self.list.bind("<<TreeviewSelect>>", lambda _event: self._selected())

    def _build_passage(self, page: ttk.Frame) -> None:
        px, palette = self._ui.px, self._ui.palette
        self.passage = tk.Text(
            page,
            height=5,
            wrap="word",
            font="SunValleyBodyFont",
            background=palette.field,
            foreground=palette.text,
            selectbackground=ACCENT,
            selectforeground="#ffffff",
            relief="flat",
            borderwidth=0,
            highlightthickness=1,
            highlightbackground=palette.border,
            highlightcolor=ACCENT,
            padx=px(10),
            pady=px(8),
            state="disabled",
        )
        self.passage.tag_configure("found", font="SunValleyBodyStrongFont", underline=True)
        self.passage.tag_configure("title", font="SunValleyBodyStrongFont")
        self.passage.tag_configure("subtle", foreground=palette.subtle)
        self.passage.grid(row=3, column=0, sticky="ew", pady=(px(10), 0))
        # A disabled text field gets no focus by itself, and then Ctrl+C does nothing.
        self.passage.bind("<Button-1>", lambda _event: self.passage.focus_set())

    def _build_footer(self, page: ttk.Frame) -> None:
        px = self._ui.px
        row = ttk.Frame(page)
        row.grid(row=4, column=0, sticky="ew", pady=(px(10), 0))
        row.columnconfigure(2, weight=1)
        self.copy_button = ttk.Button(row, text="Copy link", command=self.copy_link)
        self.copy_button.grid(row=0, column=0)
        self.open_button = ttk.Button(row, text="Open folder", command=self.open_folder)
        self.open_button.grid(row=0, column=1, padx=(px(8), 0))
        self.tools = ttk.Menubutton(row, text="Make files from a folder  ")
        self.menu = tk.Menu(self.tools, tearoff=False)
        for label, tool in TOOLS.items():
            self.menu.add_command(label=f"{label}\u2026", command=partial(self.make, tool))
        self.tools.configure(menu=self.menu)
        self.tools.grid(row=0, column=3)
        message = ttk.Label(page, textvariable=self.message, justify="left")
        message.grid(row=5, column=0, sticky="ew", pady=(px(10), 0))
        look.wrapping(message)

    # ---- searching

    def refresh(self) -> None:
        """Search for the words in the field, or show the newest videos if it is empty."""
        if self.background.running:
            self._again = True  # with the words that are there then
            return
        folder = self._host.default_folder()
        if not folder.is_dir():
            self._fill([])
            self._say(NO_FOLDER.format(folder))
            self._kept = ""
            return
        self._made_in = None
        if not self._shown:
            self.message.set("Reading your files\u2026")
        work = _search_work(self._host.state_folder, folder, self.question.get().strip())
        self.background.start(work, self._event, self._finish)

    def _clear(self) -> None:
        self.question.set("")
        self.refresh()

    def _event(self, event: object) -> None:
        if isinstance(event, _Reading):
            self.message.set(f"Reading your files: {event.done} of {event.count}")
        elif isinstance(event, _Made):
            self._made_in = event.folder
            self._kept = event.message
            self.message.set(event.message)
        elif isinstance(event, _Answer):
            self._show(event)

    def _finish(self, outcome: Outcome) -> None:
        self.tools.state(["!disabled"])
        if outcome.message:
            self._say(outcome.message)
            if self._tool_runs:
                self._kept = outcome.message
        self._tool_runs = False
        again, self._again = self._again, False
        if again and not outcome.stopped:
            self.refresh()
        else:
            self._kept = ""
            self._host.idle()

    def _say(self, text: str) -> None:
        self.message.set(f"{self._kept}\n{text}" if self._kept else text)

    def _show(self, answered: _Answer) -> None:
        changes, found = answered.changes, answered.found
        if found is not None:
            self._fill([_hit_row(hit) for hit in found.hits], is_search=True)
            text = answer(found, changes.videos)
        else:
            self._fill([_video_row(video) for video in answered.newest])
            text = f"{videos(changes.videos)} saved." if changes.videos else EMPTY
            if len(answered.newest) < changes.videos:
                text += f" These are the newest {len(answered.newest)}. Search to find others."
        if changes.unreadable:
            text += f" No text could be read from {files(changes.unreadable)}."
        if not changes.complete:
            text += f" {BEING_UPDATED}"
        self._say(text)

    def _fill(
        self, rows: list[tuple[tuple[str, str, str], _Row]], *, is_search: bool = False
    ) -> None:
        self.list.heading("time", text="Time" if is_search else "Length")
        self.list.heading("text", text="Text" if is_search else "Channel, languages, saved")
        chosen = next((self._shown[row] for row in self.list.selection()), None)
        self.list.delete(*self.list.get_children())
        self._shown = {self.list.insert("", "end", values=values): row for values, row in rows}
        self._show_row(None)
        for name, row in self._shown.items():
            if row == chosen:  # the same line stays chosen when the page is shown again
                self.list.selection_set(name)

    def _selected(self) -> None:
        self._show_row(next((self._shown[row] for row in self.list.selection()), None))

    def _show_row(self, row: _Row | None) -> None:
        """Show the whole passage below the list, with the words marked."""
        self.passage.configure(state="normal")
        self.passage.delete("1.0", "end")
        if row is not None:
            entry = row.entry
            about_it = " \u00b7 ".join(
                filter(None, (entry.channel, entry.language_name, entry.playlist))
            )
            self.passage.insert("end", f"{entry.title}\n", "title")
            self.passage.insert("end", f"{about_it}\n", "subtle")
            start = 0
            for first, end in row.words:
                self.passage.insert("end", row.text[start:first])
                self.passage.insert("end", row.text[max(first, start) : end], "found")
                start = max(start, end)
            self.passage.insert("end", row.text[start:])
        else:
            self.passage.insert("end", "Choose a line to read it here.", "subtle")
        self.passage.configure(state="disabled")
        self._row = row
        self.open_button.state(["!disabled"] if row is not None else ["disabled"])
        # A recording has no link.
        self.copy_button.state(["!disabled"] if row is not None and row.url else ["disabled"])

    def copy_link(self) -> None:
        """Copy the link to the moment, for the browser."""
        if self._row is not None:
            self._page.clipboard_clear()
            self._page.clipboard_append(self._row.url)
            self.message.set(f"Copied: {self._row.url}")

    def open_folder(self) -> None:
        """Open the folder of the chosen file."""
        if self._row is not None and not open_folder(self._row.entry.path.parent):
            self.message.set(CANNOT_OPEN)

    # ---- files from many files

    def make(self, tool: Tool) -> None:
        """Ask for a folder and make files from the transcripts in it."""
        if self.background.running:
            self.message.set("Still reading your files. Try again in a moment.")
            return
        home = self._host.default_folder()
        chosen = filedialog.askdirectory(
            parent=self._page,
            title="Choose a folder with saved transcripts",
            initialdir=str(home if home.is_dir() else Path.home()),
            mustexist=True,
        )
        if not chosen:
            return
        if tool is make_one:
            self.dialog = PackDialog(
                self._page, self._ui, Path(chosen), partial(self._pack_chosen, Path(chosen))
            )
            self.dialog.show(self.dialog.size_list)
            return
        self._work_in(Path(chosen), tool)

    def _pack_chosen(self, folder: Path, options: PackOptions | None) -> None:
        self.dialog = None
        if options is not None:
            self._work_in(folder, partial(make_one, options=options))

    def _work_in(self, folder: Path, tool: Tool) -> None:
        if self.background.running:  # it began while the user was choosing
            self.message.set("Still reading your files. Try again in a moment.")
            return
        self.tools.state(["disabled"])
        self._tool_runs = True
        self.message.set("Working\u2026")
        self.background.start(_tool_work(tool, folder), self._event, self._finish)


def _hit_row(hit: Hit) -> tuple[tuple[str, str, str], _Row]:
    time = "" if hit.start is None else timestamp(hit.start, hit.start >= 3600)
    text = "" if hit.is_title else excerpt(hit, SHORT)[0]
    row = _Row(hit.entry, hit.url, hit.text, hit.words)
    return (hit.entry.title, time, text or hit.entry.channel), row


def _video_row(video: Video) -> tuple[tuple[str, str, str], _Row]:
    entry = video.entries[0]
    languages = ", ".join(one.language_name or one.language for one in video.entries)
    about_it = " \u00b7 ".join(filter(None, (entry.channel, languages, when(entry.saved))))
    text = f"Saved: {when(entry.saved)}\nLanguages: {languages}\nFile: {entry.path.name}"
    return (entry.title, entry.duration, about_it), _Row(entry, entry.url, text)


# ---- the work. It holds no reference to the window.


def _search_work(state: Path, folder: Path, question: str) -> Work:
    def work(put: Put, stop: threading.Event) -> None:
        with Library(state, folder) as library:
            changes = library.update(lambda done, count: put(_Reading(done, count)), stop.is_set)
            if stop.is_set():
                return
            found = library.search(question, MOST_SHOWN) if question else None
            newest = () if question else tuple(library.videos(MOST_SHOWN)[0])
            put(_Answer(question, changes, found, newest))

    return work


def _tool_work(tool: Tool, folder: Path) -> Work:
    def work(put: Put, _stop: threading.Event) -> None:
        put(_Made(folder, tool(folder)))

    return work


def make_one(folder: Path, options: PackOptions | None = None) -> str:
    """Make an AI pack from a folder, and say what was made."""
    options = options or PackOptions(folder.name or "Transcripts")
    try:
        pack = make_pack(choose_files([folder], options.language), folder, options)
    except ValueError:
        return NOTHING_THERE
    count = "1 transcript" if pack.transcripts == 1 else f"{pack.transcripts} transcripts"
    text = f"Made {', '.join(path.name for path in pack.files[:3])}"
    if len(pack.files) > 3:
        text += f" and {len(pack.files) - 3} more"
    text += f" from {count}: {about(sum(pack.tokens))} tokens. That is an estimate"
    text += "; the real number can be half or double." if pack.unsure else "."
    if pack.unreadable:
        text += f" Left out, because they can't be read: {files(len(pack.unreadable))}."
    return text


def make_clean(folder: Path) -> str:
    """Make clean copies in a folder, and say how many."""
    results = list(clean_copies([folder]))
    made = sum(result.copy is not None for result in results)
    return _counted(made, "clean copy", "clean copies", _failed(results), len(results))


def make_sides(folder: Path) -> str:
    """Make side-by-side files in a folder, and say how many."""
    results = list(make_pairs([folder]))
    made = sum(result.file is not None for result in results)
    return _counted(
        made,
        "side-by-side file",
        "side-by-side files",
        _failed(results),
        len(results),
    )


TOOLS: dict[str, Tool] = {
    "One file for an AI": make_one,
    "Clean copies that are easy to read": make_clean,
    "Original and English side by side": make_sides,
}
NOTHING_THERE = "No transcripts for this were found in that folder."


def _failed(results: Sequence[Converted | Paired]) -> int:
    return sum(result.failed for result in results)


def _counted(made: int, one: str, many: str, failed: int, count: int) -> str:
    if not count:
        return NOTHING_THERE
    text = f"Made {made} {one if made == 1 else many}."
    if passed := count - made - failed:
        text += f" Nothing to do for {files(passed)}."
    if failed:
        text += f" Not possible for {files(failed)}; the log file has the details."
    return text
