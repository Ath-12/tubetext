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
    SettingsError,
    config_path,
    load_settings,
    log_path,
    read_settings,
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
from tubetext.core.speech import NOT_INSTALLED, is_installed
from tubetext.core.speech_models import megabytes
from tubetext.core.urls import ParsedLinks, parse_links
from tubetext.inbox_page import InboxPage
from tubetext.library_page import LibraryPage
from tubetext.panel import RunPanel
from tubetext.picker import PlaylistPicker
from tubetext.recording_window import (
    FILE_TYPES,
    Choice,
    Listening,
    Loading,
    RecordingDialog,
    heard,
    transcribe_work,
)
from tubetext.scroll import ScrollPage
from tubetext.settings_page import (
    AI_IN_DEMO,
    AI_NOT_STORED,
    DEMO_ONLY,
    NOT_STORED,
    REPLACED,
    SettingsPage,
)
from tubetext.words import left_over

_log = logging.getLogger("tubetext.gui")

TITLE = "TubeText"
HINT = "Paste links to YouTube videos or playlists, one per line"
WHOLE_PLAYLIST = "A link is part of a playlist. Get the whole playlist"
DEMO_BANNER = (
    f'DEMO MODE  ·  Made-up videos. Files go to a "{services.DEMO_FOLDER}" folder in your folder.'
)
FORMAT_NAMES = {
    "md": "Markdown (.md)",
    "txt": "Text (.txt)",
    "srt": "Subtitles (.srt)",
    "vtt": "Web subtitles (.vtt)",
    "json": "Data for programs (.json)",
}
SUBTITLE = "Transcripts as files that you can read, search and give to an AI"
WITH_GOOGLE = "If YouTube has none, the captions are sent to Google Translate. See Settings."
WITHOUT_GOOGLE = "Only if YouTube has one: Google Translate is turned off in Settings."
LOADING = "Downloading the speech model"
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
        self._unsaved: dict[str, object] = {}
        self.background = Background(root)
        self._closing = False
        self._links: ParsedLinks = ParsedLinks((), ())
        self.picker: PlaylistPicker | None = None
        self.checks: CheckWindow | None = None
        self.recording_dialog: RecordingDialog | None = None
        self._hint_shown = False
        self._listed: _Listed | None = None
        self._left = 0
        self._halted = False
        self._notice = ""  # about the settings file, told when the run is over
        self._recordings_run = False
        self._model: dict[str, object] = {}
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
        self.ai_recordings = tk.BooleanVar(value=False)  # the page shows what the file says

        root.title(TITLE)
        root.iconphoto(True, *self.app_icons)
        root.configure(background=self.palette.background)
        root.minsize(*self._fitting(660, 640))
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

    def _fitting(self, width: int, height: int) -> tuple[int, int]:
        """Return a size for this screen that leaves room for the task bar and the title."""
        root = self.root
        return (
            min(self._px(width), root.winfo_screenwidth()),
            min(self._px(height), root.winfo_screenheight() - self._px(80)),
        )

    def show(self) -> None:
        """Show the window, all of it on the screen."""
        width, height = self._fitting(720, 820)
        left = max((self.root.winfo_screenwidth() - width) // 2, 0)
        top = max((self.root.winfo_screenheight() - self._px(80) - height) // 2, 0)
        self.root.geometry(f"{width}x{height}+{left}+{top}")
        with look.covered(self.root):
            self.root.deiconify()

    # ---- layout

    def _build(self) -> None:
        style = ttk.Style(self.root)
        style.configure("Section.TLabel", font="SunValleyBodyStrongFont")
        style.configure("Title.TLabel", font="SunValleySubtitleFont")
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
        self.pages: list[ScrollPage] = []
        self._fitting_soon = False
        self.tabs.grid(row=row, column=0, sticky="nsew", pady=(self._px(10), 0))
        window.rowconfigure(row, weight=1)

        self._build_save_page(self._add_page("Save"))
        self.inbox = InboxPage(self._add_page("Inbox"), self.ui, self)
        self.library = LibraryPage(self._add_page("Library"), self.root, self.ui, self)
        self.choices = SettingsPage(self._add_page("Settings"), self.ui, self)
        self.tabs.enable_traversal()
        look.easy_keys(self.root)
        self.tabs.bind("<<NotebookTabChanged>>", lambda _event: self._page_changed())
        # The window hears of everything that happens to the parts in it.
        self.root.bind("<Configure>", lambda _event: self._fit_soon(), add=True)
        self.root.bind("<MouseWheel>", lambda event: self._shown_page().wheel(event), add=True)
        self.root.bind("<FocusIn>", self._focused, add=True)

    def _add_page(self, name: str) -> ttk.Frame:
        scroll = ScrollPage(self.tabs, self.ui, (self._px(16), self._px(12)))
        self.tabs.add(scroll.outer, text=name)
        self.pages.append(scroll)
        return scroll.page

    def _shown_page(self) -> ScrollPage:
        return self.pages[self.tabs.index("current")]  # type: ignore[no-untyped-call]

    def _focused(self, event: "tk.Event[tk.Misc]") -> None:
        self._shown_page().show(event.widget)
        if event.widget is self.root:  # back from another window, which may have changed it
            self.choices.show_ai_choice()

    def _page_changed(self) -> None:
        self._fit_soon()
        number = self.tabs.index("current")  # type: ignore[no-untyped-call]
        if number:
            (self.inbox, self.library, self.choices)[number - 1].refresh()

    def _next_page(self, step: int) -> str:
        number = self.tabs.index("current") + step  # type: ignore[no-untyped-call]
        self.tabs.select(number % len(self.pages))  # type: ignore[no-untyped-call]
        self.tabs.focus_set()
        return "break"

    def _fit_soon(self) -> None:
        if not self._fitting_soon:
            self._fitting_soon = True
            self.root.after_idle(self._fit)

    def _fit(self) -> None:
        self._fitting_soon = False
        self._shown_page().fit()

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
        above = 0 if number == 1 else self._px(GAP)
        heading.grid(row=row, column=0, sticky="ew", pady=(above, self._px(6)))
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
        # The smallest one that is big enough for this screen.
        logo = min(self.app_icons, key=lambda icon: abs(icon.width() - self._px(32)))
        ttk.Label(header, image=logo).grid(row=0, column=0, rowspan=2, padx=(0, self._px(12)))
        ttk.Label(header, text=TITLE, style="Title.TLabel").grid(row=0, column=1, sticky="w")
        look.note(header, self.ui, text=SUBTITLE).grid(row=1, column=1, sticky="ew")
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
            padx=self._px(12),
            pady=self._px(8),
        )
        look.wrapping(self.banner)
        self.banner.grid(row=row, column=0, sticky="ew", pady=(self._px(GAP), 0))
        return row + 1

    def _build_links(self, page: ttk.Frame, row: int) -> int:
        body = self._section(page, row, 1, "Paste YouTube links")
        self.paste_button = ttk.Button(self._heading, text="Paste", command=self.paste)
        self.paste_button.grid(row=0, column=3, sticky="e")
        self.recording_button = ttk.Button(
            self._heading, text="Use a recording\u2026", command=self.choose_recordings
        )
        self.recording_button.grid(row=0, column=2, sticky="e", padx=(0, self._px(8)))
        self.links = tk.Text(
            body,
            height=3,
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
        # The box grows with the window, and the list of results grows faster.
        body.rowconfigure(0, weight=1)
        page.rowconfigure(row + 1, weight=1)
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.links.yview)
        scroll.grid(row=0, column=1, sticky="ns", padx=(self._px(4), 0))
        self.links.configure(yscrollcommand=scroll.set)
        self.links.bind("<FocusIn>", lambda _event: self._hide_hint())
        self.links.bind("<FocusOut>", lambda _event: self._show_hint())
        # Tab goes on to the next field; links never contain one.
        self.links.bind("<Tab>", lambda _event: _move_on(self.links.tk_focusNext()))
        self.links.bind("<Shift-Tab>", lambda _event: _move_on(self.links.tk_focusPrev()))
        # Without these two, the ones above would catch Ctrl+Tab too.
        self.links.bind("<Control-Tab>", lambda _event: self._next_page(1))
        self.links.bind("<Control-Shift-Tab>", lambda _event: self._next_page(-1))
        self.links.bind("<Control-Return>", lambda _event: self._start_by_key())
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
        ttk.Checkbutton(
            self._heading, text="Make this my default", variable=self.make_default
        ).grid(row=0, column=2, sticky="e")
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
        ttk.Checkbutton(formats, text="Save again even if it exists", variable=self.force).grid(
            row=0, column=1, sticky="w", padx=(self._px(16), 0)
        )
        ttk.Checkbutton(
            body,
            text="Also save an English version when the video is not in English",
            variable=self.save_english,
        ).grid(row=1, column=0, sticky="w", pady=(self._px(8), 0))
        self.about_english = tk.StringVar(master=page)
        look.note(body, self.ui, textvariable=self.about_english).grid(
            row=2, column=0, sticky="ew", padx=(self._px(24), 0)
        )
        self._tell_about_english()
        return row + 2

    def _tell_about_english(self, with_google: bool | None = None) -> None:  # noqa: FBT001
        if with_google is None:
            with_google = self.use_google.get()
        self.about_english.set(WITH_GOOGLE if with_google else WITHOUT_GOOGLE)

    def _format_chosen(self, choice: ttk.Combobox) -> None:
        self.file_format.set(list(FORMAT_NAMES)[choice.current()])
        choice.selection_clear()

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

    # ---- recordings

    def choose_recordings(self) -> None:
        """Let the user choose sound or video files, and how to transcribe them."""
        if self.running:
            return
        if not self.demo and not is_installed():
            self.message.set(NOT_INSTALLED)
            return
        chosen = filedialog.askopenfilenames(
            parent=self.root, title="Choose recordings", filetypes=FILE_TYPES
        )
        if not chosen:
            return
        self.recording_dialog = RecordingDialog(
            self.root,
            self.ui,
            self.settings,
            [Path(name) for name in chosen],
            self._recordings_chosen,
            demo=self.demo,
        )
        self.recording_dialog.show(self.recording_dialog.language_list)

    def _recordings_chosen(self, choice: Choice | None) -> None:
        self.recording_dialog = None
        if choice is None or self.running:
            return
        self.panel.clear()
        self._left, self._recordings_run = 0, True
        self._model = {
            "speech_model": choice.settings.speech_model,
            "speech_model_folder": choice.settings.speech_model_folder,
        }
        self._options = self._save_options()
        files = [(str(path), path.name) for path in choice.files]
        self.panel.expect(files, self._options.folder)
        work = transcribe_work(choice, self._options, services.make_recognizer)
        self._run(work, f"{LOADING}\u2026" if choice.download else "")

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
        self._options, self._services = self._save_options(), self.open_services()
        self._with_google = self.settings.use_google_translate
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
        work = _look_up(self._links, self._options, self._services, self.state_folder)
        self._run(work, "Looking up the playlist…")

    def _choose_videos(self, listed: _Listed) -> None:
        """Show the playlists, so the user can untick videos before anything is fetched."""
        for error in listed.errors:
            self.panel.problem(error)
        if not listed.plans:
            if self._links.video_ids:
                self._save(self._single_links(), ())
            return
        self._tell_about_english(self._with_google)  # it may have been changed meanwhile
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
            self._tell_about_english()
            return
        self._save(links, plans)

    def _save(self, links: Links, plans: tuple[Plan, ...]) -> None:
        """Start saving the pasted videos and the chosen videos of the playlists."""
        self._tell_about_english(self._with_google)
        jobs, left = first_jobs(links, plans, self.settings.max_batch)
        self._left, self._halted, self._recordings_run = left, False, False
        titles = {video.video_id: video.title for plan in plans for video in plan.playlist.videos}
        options = self._options
        folders = {job.folder or options.folder for job in jobs}
        self.panel.expect(
            [(job.video_id, titles.get(job.video_id, job.video_id)) for job in jobs],
            folders.pop() if len(folders) == 1 else options.folder,
        )
        listed = bool(self._links.playlist_ids)
        work = _save_videos(jobs, options, self._services, self.state_folder, listed)
        self._run(work, "")

    def _run(self, work: Work, message: str) -> None:
        self.message.set(message)
        self.panel.running()
        self.background.start(work, self._show, self._finish)
        self.busy(self)

    def _start_by_key(self) -> str:
        if not self.running:
            self.start()
        return "break"

    def stop(self) -> None:
        """Ask the batch to stop after the current video."""
        self.background.stop.set()
        self.panel.stopping()

    def _show(self, event: object) -> None:
        if isinstance(event, _Listed):
            self._listed = event
        elif isinstance(event, VideoStarted | VideoFinished | BatchStopped):
            if isinstance(event, BatchStopped) and not self._recordings_run:
                self._left += len(event.not_processed)
                self._halted = True
            if self.message.get().startswith(LOADING):
                self.message.set("")
            self.panel.show(event)
            if isinstance(event, VideoStarted):
                self._remember_model()
        elif isinstance(event, Loading):
            self._remember_model()  # its folder was accepted
            done, whole = megabytes(event.done), megabytes(event.whole)
            self.message.set(f"{LOADING}: {done} of {whole}")
        elif isinstance(event, Listening):
            self.panel.progressed(event.key, *heard(event))

    def _remember_model(self) -> None:
        """Once per run: saving can take a moment if another program holds the file."""
        model, self._model = self._model, {}
        if model:
            self._remember_choices(**model)

    def _finish(self, outcome: Outcome) -> None:
        self._model = {}  # not accepted if it is still there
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
        if self.picker is None and (notice := self.take_notice()):
            self.message.set(f"{self.message.get()} {notice}".strip())

    def _remember_choices(self, **more: object) -> str:
        """Store what the user chose, on any page. Returns what the user should know about it."""
        changes: dict[str, object] = {
            **more,
            "format": self.file_format.get(),
            "timestamps": self.timestamps.get(),
            "side_by_side": self.side_by_side.get(),
            "text_style": CLEAN if self.clean.get() else STANDARD,
            "save_english": self.save_english.get(),
            "use_google_translate": self.use_google.get(),
        }
        if self.make_default.get() and Path(self.folder.get()).is_absolute():
            changes["default_folder"] = self.folder.get()
        changes = {key: new for key, new in changes.items() if getattr(self.settings, key) != new}
        self.settings = replace(self.settings, **changes)  # type: ignore[arg-type]
        notice = ""
        if self.demo:
            return DEMO_ONLY
        if not self._may_save:
            return NOT_STORED
        self._unsaved |= changes
        if self.make_default.get() and Path(self.folder.get()).is_absolute():
            # Also if it is no change here: another TubeText may have stored something else.
            self._unsaved["default_folder"] = self.folder.get()
        if self._unsaved or self._must_save:
            to_store, notice = self._to_store()
            if to_store is None or not save_settings(to_store, self._settings_file):
                return NOT_STORED
            self._unsaved, self._must_save = {}, False
        self._notice = notice or self._notice
        return notice

    def _to_store(self) -> tuple[Settings | None, str]:
        """Return what the file should hold. What another program changed there is kept.

        None means that the file can't be read now, so it must not be replaced. The text says
        that the file was damaged. Then nobody knows what AI programs may read, so they may not.
        """
        own = replace(self.settings, ai_can_read_recordings=False)
        if self._must_save or not self._settings_file.exists():
            return own, ""
        stored, notice = load_settings(self._settings_file)  # keeps a copy of a damaged file
        if notice is None:
            return replace(stored, **self._unsaved), ""  # type: ignore[arg-type]
        return (None, "") if notice.endswith(UNREADABLE) else (own, REPLACED)

    # ---- what the other pages use

    def options(self) -> BatchOptions:
        """Remember the choices and return them, with the user's default folder."""
        self._remember_choices()
        return services.saved_options(self.settings, self.demo)

    def remember(self) -> str:
        """Store the choices of the Settings page. Returns what the user should know about it."""
        if not self.running:  # otherwise when the run is over: it goes on as it began
            self._tell_about_english()
        return self._told(self._remember_choices())

    def ai_may_read_recordings(self) -> bool:
        """Return what counts for AI programs: what the settings file says now."""
        try:
            return read_settings(self._settings_file).ai_can_read_recordings
        except SettingsError:
            return False  # the server answers nothing then

    def let_ai_read_recordings(self, allowed: bool) -> str:
        """Store what AI programs may read. Returns what the user should know about it.

        Nothing is kept for later: only the file counts for them, and the page shows it.
        """
        if self.demo:
            return AI_IN_DEMO
        to_store, notice = self._to_store() if self._may_save else (None, "")
        if to_store is None or not save_settings(
            replace(to_store, ai_can_read_recordings=allowed), self._settings_file
        ):
            return AI_NOT_STORED
        self._unsaved, self._must_save = {}, False
        return self._told(notice)

    def set_default_folder(self, folder: Path) -> str:
        """Remember another default folder. The Save page follows if it showed the old one."""
        if self.folder.get() == self.settings.default_folder:
            self.folder.set(str(folder))
        self.make_default.set(False)  # the newer choice counts
        return self._told(self._remember_choices(default_folder=str(folder)))

    def _told(self, notice: str) -> str:
        """The Settings page shows this notice, so the next run doesn't."""
        if notice:
            self._notice = ""
        return notice

    def take_notice(self) -> str:
        """Return what the user should know about the settings file after a run, once."""
        notice, self._notice = self._notice, ""
        return notice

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
        self.recording_button.state(["!disabled"] if page is None else ["disabled"])
        if page is None:
            self._tell_about_english()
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


def _move_on(widget: tk.Misc | None) -> str:
    if widget is not None:
        widget.focus_set()
    return "break"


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
    app.show()
    root.mainloop()
    return 0
