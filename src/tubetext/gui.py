"""Desktop window front-end (tkinter with the Windows 11 "Sun Valley" theme).

The window only shows things. All work runs in one background thread, which
sends events through a queue that the window reads every 100 ms (SPEC 4.1).
This module has the window itself and its first page; other pages have their own.
"""

import contextlib
import ctypes
import logging
import sys
import threading
import tkinter as tk
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from tkinter import filedialog, ttk

from tubetext import look, services
from tubetext.background import CRASH_MESSAGE, Background, Outcome, Put, Work
from tubetext.check_window import CheckWindow
from tubetext.core.config import (
    NOTICE,
    UNREADABLE,
    Settings,
    config_path,
    load_settings,
    log_path,
    save_settings,
    start_logging,
)
from tubetext.core.formatters import CLEAN, STANDARD
from tubetext.core.history import History
from tubetext.core.models import (
    BatchStopped,
    VideoFinished,
    VideoJob,
    VideoStarted,
)
from tubetext.core.pipeline import BatchOptions, Services
from tubetext.core.playlists import Links, Plan, first_jobs, plan_run
from tubetext.core.runner import list_playlists, run_batch
from tubetext.core.urls import ParsedLinks, parse_links
from tubetext.inbox_page import InboxPage
from tubetext.library_page import LibraryPage
from tubetext.panel import RunPanel
from tubetext.picker import PlaylistPicker
from tubetext.words import left_over

_log = logging.getLogger("tubetext.gui")

TITLE = "TubeText"
HINT = "Paste links to YouTube videos or playlists, one per line"
WHOLE_PLAYLIST = "A link is part of a playlist. Get the whole playlist"
DEMO_BANNER = (
    "DEMO MODE  ·  Made-up videos, nothing is downloaded. "
    f'Files go to a "{services.DEMO_FOLDER}" folder inside the folder below.'
)
FORMAT_NAMES = {
    "md": "Markdown (.md)",
    "txt": "Text (.txt)",
    "srt": "Subtitles (.srt)",
    "vtt": "Web subtitles (.vtt)",
    "json": "Data for programs (.json)",
}
GOOGLE_OPTION = "Use Google Translate if YouTube refuses (sends the captions to Google)"
GAP = 16  # space between sections, in pixels at 100 %

ServicesFactory = Callable[[Settings], Services]


@dataclass(frozen=True)
class _Listed:
    """Internal event: the playlists have been looked up."""

    links: Links
    plans: tuple[Plan, ...]
    errors: tuple[str, ...]


class App:
    """The TubeText window."""

    def __init__(
        self,
        root: tk.Tk | tk.Toplevel,
        settings: Settings,
        notice: str | None = None,
        make_batch_services: ServicesFactory = services.make_services,
        settings_file: Path | None = None,
        *,
        theme: str | None = None,
        demo: bool | None = None,
        state_folder: Path | None = None,
    ) -> None:
        """Build the window in ``root``. ``notice`` is shown once, e.g. after a reset."""
        self.root = root
        self.settings = settings
        self.demo = services.demo_enabled() if demo is None else demo
        self._make_services = make_batch_services
        self._settings_file = settings_file or config_path()
        # After a failed read the file may be fine, so it is not overwritten with the defaults.
        self._may_save = not (notice or "").endswith(UNREADABLE)
        self._must_save = notice == NOTICE
        self.background = Background(root)
        self._closing = False
        self._links: ParsedLinks = ParsedLinks((), ())
        self.picker: PlaylistPicker | None = None
        self.checks: CheckWindow | None = None
        self._hint_shown = False
        self._listed: _Listed | None = None
        self._left = 0
        self._halted = False
        self.state_folder = state_folder or services.state_folder(self.demo)

        main_window: tk.Tk = root.nametowidget(".")
        self.palette = look.apply_theme(main_window, theme)
        self.ui = look.make_ui(root, self.palette)
        self.app_icons = look.app_icons(root)

        self.folder = tk.StringVar(value=settings.default_folder)
        self.make_default = tk.BooleanVar(value=False)
        self.file_format = tk.StringVar(value=settings.format)
        self.timestamps = tk.BooleanVar(value=settings.timestamps)
        self.clean = tk.BooleanVar(value=settings.text_style == CLEAN)
        self.side_by_side = tk.BooleanVar(value=settings.side_by_side)
        self.save_english = tk.BooleanVar(value=settings.save_english)
        self.force = tk.BooleanVar(value=False)
        self.whole_playlist = tk.BooleanVar(value=False)
        self.use_google = tk.BooleanVar(value=settings.use_google_translate)

        root.title(TITLE)
        root.iconphoto(True, *self.app_icons)
        root.configure(background=self.palette.background)
        root.minsize(self._px(660), self._px(640))
        if isinstance(root, tk.Tk):
            root.report_callback_exception = self._report_crash
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self.message.set(notice or "")
        self._show_hint()
        look.dark_title_bar(root, self.palette.name == "dark")

    def _px(self, pixels: int) -> int:
        """Return a size in pixels for this screen, from a size at 100 %."""
        return self.ui.px(pixels)

    # ---- layout

    def _build(self) -> None:
        style = ttk.Style(self.root)
        style.configure("Section.TLabel", font="SunValleyBodyStrongFont")
        style.configure("Title.TLabel", font="SunValleySubtitleFont")
        style.configure("Subtle.TLabel", foreground=self.palette.subtle)
        style.configure("Treeview", rowheight=self._px(30))

        window = ttk.Frame(self.root, padding=(self._px(20), self._px(16)))
        window.grid(sticky="nsew")
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        window.columnconfigure(0, weight=1)
        row = self._build_header(window)
        if self.demo:
            row = self._build_banner(window, row)
        self.tabs = ttk.Notebook(window)
        self.tabs.grid(row=row, column=0, sticky="nsew", pady=(self._px(10), 0))
        window.rowconfigure(row, weight=1)

        self._build_save_page(self._add_page("Save"))
        self._inbox_page = self._add_page("Inbox")
        self.inbox = InboxPage(self._inbox_page, self.ui, self)
        self._library_page = self._add_page("Library")
        self.library = LibraryPage(self._library_page, self.root, self.ui, self)
        self.tabs.bind("<<NotebookTabChanged>>", lambda _event: self._page_changed())

    def _add_page(self, name: str) -> ttk.Frame:
        page = ttk.Frame(self.tabs, padding=(self._px(16), self._px(12)))
        page.columnconfigure(0, weight=1)
        self.tabs.add(page, text=name)
        return page

    def _page_changed(self) -> None:
        shown = str(self.tabs.select())  # type: ignore[no-untyped-call]
        if shown == str(self._inbox_page):
            self.inbox.refresh()
        elif shown == str(self._library_page):
            self.library.refresh()

    def _build_save_page(self, page: ttk.Frame) -> None:
        row = self._build_links(page, 0)
        row = self._build_folder(page, row)
        row = self._build_format(page, row)
        self.panel = RunPanel(page, row, self.ui, "Get transcripts", self.start)
        # Short names for the parts of the panel that this page uses all the time.
        self.message, self.counter = self.panel.message, self.panel.counter
        self.results, self.progress = self.panel.results, self.panel.progress
        self.run_button, self.open_button = self.panel.button, self.panel.open_button

    def _section(self, parent: ttk.Frame, row: int, number: int, text: str) -> ttk.Frame:
        """Add a numbered step heading and return the frame below it."""
        heading = ttk.Frame(parent)
        heading.grid(row=row, column=0, sticky="ew", pady=(self._px(GAP), self._px(6)))
        heading.columnconfigure(1, weight=1)
        ttk.Label(heading, text=f"{number}   {text}", style="Section.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        body = ttk.Frame(parent)
        body.grid(row=row + 1, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        self._heading = heading
        return body

    def _build_header(self, page: ttk.Frame) -> int:
        header = ttk.Frame(page)
        header.grid(row=0, column=0, sticky="ew")
        logo = self.app_icons[1 if self.ui.scale < 1.5 else 0]
        ttk.Label(header, image=logo).grid(row=0, column=0, rowspan=2, padx=(0, self._px(12)))
        ttk.Label(header, text=TITLE, style="Title.TLabel").grid(row=0, column=1, sticky="w")
        ttk.Label(
            header,
            text="Save YouTube transcripts as Markdown or text files",
            style="Subtle.TLabel",
        ).grid(row=1, column=1, sticky="w")
        header.columnconfigure(1, weight=1)
        self.check_button = ttk.Button(header, text="Check", command=self.check)
        self.check_button.grid(row=0, column=2, rowspan=2, sticky="e")
        return 1

    def _build_banner(self, page: ttk.Frame, row: int) -> int:
        self.banner = tk.Label(
            page,
            text=DEMO_BANNER,
            background=self.palette.banner,
            foreground=self.palette.banner_text,
            font="SunValleyBodyStrongFont",
            anchor="w",
            justify="left",
            wraplength=self._px(600),
            padx=self._px(12),
            pady=self._px(8),
        )
        self.banner.grid(row=row, column=0, sticky="ew", pady=(self._px(GAP), 0))
        return row + 1

    def _build_links(self, page: ttk.Frame, row: int) -> int:
        body = self._section(page, row, 1, "Paste YouTube links")
        self.paste_button = ttk.Button(self._heading, text="Paste", command=self.paste)
        self.paste_button.grid(row=0, column=2, sticky="e")
        self.links = tk.Text(
            body,
            height=5,
            wrap="none",
            undo=True,
            font="SunValleyBodyFont",
            background=self.palette.field,
            foreground=self.palette.text,
            insertbackground=self.palette.text,
            selectbackground=look.ACCENT,
            selectforeground="#ffffff",
            relief="flat",
            borderwidth=0,
            highlightthickness=1,
            highlightbackground=self.palette.border,
            highlightcolor=look.ACCENT,
            padx=self._px(10),
            pady=self._px(8),
        )
        self.links.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.links.yview)
        scroll.grid(row=0, column=1, sticky="ns", padx=(self._px(4), 0))
        self.links.configure(yscrollcommand=scroll.set)
        self.links.bind("<FocusIn>", lambda _event: self._hide_hint())
        self.links.bind("<FocusOut>", lambda _event: self._show_hint())
        self.links.bind("<<Modified>>", lambda _event: self._links_changed())
        self.offer = ttk.Checkbutton(body, text=WHOLE_PLAYLIST, variable=self.whole_playlist)
        self.offer.grid(row=1, column=0, sticky="w", pady=(self._px(6), 0))
        self.offer.grid_remove()
        return row + 2

    def _build_folder(self, page: ttk.Frame, row: int) -> int:
        body = self._section(page, row, 2, "Choose where to save")
        ttk.Entry(body, textvariable=self.folder, state="readonly").grid(
            row=0, column=0, sticky="ew"
        )
        self.browse_button = ttk.Button(body, text="Browse…", command=self.browse)
        self.browse_button.grid(row=0, column=1, sticky="e", padx=(self._px(8), 0))
        ttk.Checkbutton(body, text="Make this my default", variable=self.make_default).grid(
            row=1, column=0, sticky="w", pady=(self._px(6), 0)
        )
        return row + 2

    def _build_format(self, page: ttk.Frame, row: int) -> int:
        body = self._section(page, row, 3, "Choose a format")
        formats = ttk.Frame(body)
        formats.grid(row=0, column=0, sticky="w")
        self.format_name = tk.StringVar(value=FORMAT_NAMES[self.file_format.get()])
        choice = ttk.Combobox(
            formats,
            textvariable=self.format_name,
            values=list(FORMAT_NAMES.values()),
            state="readonly",
            width=30,
        )
        choice.grid(row=0, column=0, sticky="w")
        choice.bind("<<ComboboxSelected>>", lambda _event: self._format_chosen(choice))
        options = [
            ("Include timestamps", self.timestamps),
            ("Clean text: chapters as headings, longer paragraphs", self.clean),
            ("Also save an English version when the video is not in English", self.save_english),
            (GOOGLE_OPTION, self.use_google),
            ("Also save original and English side by side", self.side_by_side),
            ("Save again even if it exists", self.force),
        ]
        for number, (text, variable) in enumerate(options, start=1):
            button = ttk.Checkbutton(body, text=text, variable=variable)
            button.grid(
                row=number, column=0, sticky="w", pady=(self._px(8 if number == 1 else 2), 0)
            )
            if variable is self.timestamps:
                self.timestamps_button = button
        self._format_changed()
        return row + 2

    def _format_chosen(self, choice: ttk.Combobox) -> None:
        self.file_format.set(list(FORMAT_NAMES)[choice.current()])
        choice.selection_clear()
        self._format_changed()

    def _format_changed(self) -> None:
        """Subtitles and data always have times."""
        optional = self.file_format.get() in {"md", "txt"}
        self.timestamps_button.state(["!disabled" if optional else "disabled"])

    # ---- links box

    def _show_hint(self) -> None:
        if not self.links.get("1.0", "end").strip():
            self.links.insert("1.0", HINT)
            self.links.configure(foreground=self.palette.subtle)
            self._hint_shown = True

    def _hide_hint(self) -> None:
        if self._hint_shown:
            self.links.delete("1.0", "end")
            self.links.configure(foreground=self.palette.text)
            self._hint_shown = False

    def _links_changed(self) -> None:
        """Offer the whole playlist if a pasted link names a video and its playlist."""
        if not self.links.edit_modified():
            return
        self.links.edit_modified(False)
        if parse_links(self.link_text()).offered:
            self.offer.grid()
        else:
            self.whole_playlist.set(False)
            self.offer.grid_remove()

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
        """Whether any page is fetching."""
        return self.background.running

    def start(self) -> None:
        """Start the batch, or stop it when one is running."""
        if self.running:
            self.stop()
            return
        parsed = parse_links(self.link_text(), whole_playlists=self.whole_playlist.get())
        self.panel.clear()
        for error in parsed.errors:
            self.panel.problem(error)
        if not parsed.video_ids and not parsed.playlist_ids:
            self.message.set("Paste at least one YouTube video link." if not parsed.errors else "")
            return
        if len(parsed.video_ids) > self.settings.max_batch:
            self.message.set(
                f"That's {len(parsed.video_ids)} videos. The limit is {self.settings.max_batch} "
                "per run, so please split them up."
            )
            return
        self._links = parsed
        self._remember_choices()
        # Kept for the whole run: the user may change something while a playlist is looked up.
        self._options = self._save_options()
        if parsed.playlist_ids:
            self._look_up_playlists()
        else:
            self._save(self._single_links(), ())

    def _single_links(self) -> Links:
        """Return the pasted videos in the order they were pasted."""
        return Links(tuple(map(VideoJob, self._links.video_ids)))

    def _save_options(self) -> BatchOptions:
        """Return the choices on the Save page."""
        folder = services.output_folder(Path(self.folder.get()), self.demo)
        return replace(self.options(), folder=folder, force=self.force.get())

    def _look_up_playlists(self) -> None:
        self._listed = None
        work = _look_up(self._links, self._options, self.open_services(), self.state_folder)
        self._run(work, "Looking up the playlist…")

    def _choose_videos(self, listed: _Listed) -> None:
        """Show the playlists, so the user can untick videos before anything is fetched."""
        for error in listed.errors:
            self.panel.problem(error)
        if not listed.plans:
            if self._links.video_ids:
                self._save(self._single_links(), ())
            return
        self.picker = PlaylistPicker(
            self.root,
            listed.plans,
            self.settings.max_batch,
            self.palette,
            partial(self._videos_chosen, listed.links),
            links=listed.links,
            force=self._options.force,
        )
        self.picker.show()

    def _videos_chosen(self, links: Links, plans: tuple[Plan, ...] | None) -> None:
        self.picker = None
        if plans is None:
            self.message.set("Nothing was saved.")
            return
        self._save(links, plans)

    def _save(self, links: Links, plans: tuple[Plan, ...]) -> None:
        """Start saving the pasted videos and the chosen videos of the playlists."""
        jobs, left = first_jobs(links, plans, self.settings.max_batch)
        self._left, self._halted = left, False
        titles = {video.video_id: video.title for plan in plans for video in plan.playlist.videos}
        options = self._options
        folders = {job.folder or options.folder for job in jobs}
        self.panel.expect(
            [(job.video_id, titles.get(job.video_id, job.video_id)) for job in jobs],
            folders.pop() if len(folders) == 1 else options.folder,
        )
        listed = bool(self._links.playlist_ids)
        work = _save_videos(jobs, options, self.open_services(), self.state_folder, listed)
        self._run(work, "")

    def _run(self, work: Work, message: str) -> None:
        self.message.set(message)
        self.panel.running()
        self.background.start(work, self._show, self._finish)
        self.busy(self)

    def stop(self) -> None:
        """Ask the batch to stop after the current video."""
        self.background.stop.set()
        self.panel.stopping()

    def _show(self, event: object) -> None:
        if isinstance(event, _Listed):
            self._listed = event
        elif isinstance(event, VideoStarted | VideoFinished | BatchStopped):
            if isinstance(event, BatchStopped):
                self._left += len(event.not_processed)
                self._halted = True
            self.panel.show(event)

    def _finish(self, outcome: Outcome) -> None:
        self.busy(None)
        if self._closing:
            return
        self.panel.finished()
        listed, self._listed = self._listed, None
        if outcome.message:
            self.message.set(outcome.message)
        elif outcome.stopped:
            if listed is not None:
                self.message.set("Stopped.")
        elif listed is not None:
            self.message.set("")
            self._choose_videos(listed)
        elif self._left:
            reason = f"{self.message.get()} " if self._halted else ""
            again = "Click Get transcripts again"
            limit, force = self.settings.max_batch, self._options.force
            left = left_over(self._left, again, limit, halted=self._halted, force=force)
            self.message.set(reason + left)

    def _remember_choices(self) -> None:
        changes: dict[str, object] = {
            "format": self.file_format.get(),
            "timestamps": self.timestamps.get(),
            "side_by_side": self.side_by_side.get(),
            "text_style": CLEAN if self.clean.get() else STANDARD,
            "save_english": self.save_english.get(),
            "use_google_translate": self.use_google.get(),
        }
        if self.make_default.get() and Path(self.folder.get()).is_absolute():
            changes["default_folder"] = self.folder.get()
        updated = replace(self.settings, **changes)  # type: ignore[arg-type]
        changed = updated != self.settings
        self.settings = updated
        if self._may_save and (changed or self._must_save):
            save_settings(updated, self._settings_file)
            self._must_save = False

    # ---- what the other pages use

    def options(self) -> BatchOptions:
        """Remember the choices and return them, with the user's default folder."""
        self._remember_choices()
        return services.saved_options(self.settings, self.demo)

    def open_services(self) -> Callable[[], Services]:
        """Return a function that makes the services. It holds no reference to the window."""
        return partial(self._make_services, self.settings)

    def default_folder(self) -> Path:
        """Return the folder that playlists of the inbox are saved in."""
        chosen = Path(self.folder.get())
        if not self.make_default.get() or not chosen.is_absolute():
            chosen = Path(self.settings.default_folder)
        return services.output_folder(chosen, self.demo)

    def limit(self) -> int:
        """Return how many videos one run may fetch."""
        return self.settings.max_batch

    def busy(self, page: object | None) -> None:
        """Let only the page that is fetching use its button, or all if ``page`` is None."""
        if page is None and self._closing:
            self.idle()
            return
        for other in (self, self.inbox):
            if other is not page:
                other.panel.button.state(["!disabled"] if page is None else ["disabled"])

    def idle(self) -> None:
        """Close the window now if the user wanted that, once nothing is being done."""
        if self._closing and not self.running and not self.library.background.running:
            self.root.destroy()

    # ---- other buttons and closing

    def check(self) -> None:
        """Open the window that says what is wrong and what to do."""
        chosen = services.output_folder(Path(self.folder.get()), self.demo)
        if self.checks is not None and self.checks.window.winfo_exists():
            self.checks.show()
            self.checks.window.lift()
            self.checks.again(self.settings, chosen)
            return
        self.checks = CheckWindow(self.root, self.ui, self.settings, chosen, demo=self.demo)
        self.checks.show()

    def open_folder(self) -> None:
        """Open the output folder in Explorer."""
        self.panel.open_folder()

    def close(self) -> None:
        """Close the window. A running batch first finishes the current video."""
        self._closing = True
        self.background.stop.set()
        self.library.background.stop.set()
        self.root.withdraw()
        self.idle()

    def _report_crash(self, *_details: object) -> None:
        _log.error("error in the window", exc_info=sys.exc_info())
        self.message.set(CRASH_MESSAGE)


def _save_videos(
    jobs: Sequence[VideoJob],
    options: BatchOptions,
    open_services: Callable[[], Services],
    state: Path,
    pause_first: bool,
) -> Work:
    """Return the work of saving videos. It holds no reference to the window."""

    def work(put: Put, stop: threading.Event) -> None:
        batch_services = open_services()
        try:
            run_batch(jobs, options, batch_services, put, state, stop, pause_first=pause_first)
        finally:
            batch_services.close()

    return work


def _look_up(
    links: ParsedLinks, options: BatchOptions, open_services: Callable[[], Services], state: Path
) -> Work:
    """Return the work of listing playlists and planning what to fetch."""

    def work(put: Put, stop: threading.Event) -> None:
        batch_services = open_services()
        try:
            playlists, errors = list_playlists(
                links.playlist_ids, batch_services, options.delay_seconds, state, stop
            )
        finally:
            batch_services.close()
        single, plans = plan_run(playlists, links.video_ids, options, History(state))
        put(_Listed(single, plans, tuple(map(str, errors))))

    return work


def _sharp_on_windows() -> None:
    """Ask Windows not to blur the window on high-resolution screens (per-monitor aware)."""
    windll = getattr(ctypes, "windll", None)
    if windll is not None:
        with contextlib.suppress(AttributeError, OSError):
            windll.shcore.SetProcessDpiAwareness(2)


def main() -> int:
    """Open the desktop window and return the exit code."""
    start_logging(log_path())
    settings, notice = load_settings(config_path())
    _sharp_on_windows()
    look.taskbar_identity()
    try:
        root = tk.Tk()
    except tk.TclError:
        _log.exception("the window can't be opened")
        if sys.stderr is not None:
            sys.stderr.write("The TubeText window can't be opened on this computer.\n")
        return 1
    root.withdraw()  # build first, then show, so the window doesn't flicker
    app = App(root, settings, notice)
    root.geometry(f"{app._px(720)}x{app._px(820)}")
    root.deiconify()
    root.mainloop()
    return 0
