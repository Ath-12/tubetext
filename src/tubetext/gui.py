"""Desktop window front-end (tkinter with the Windows 11 "Sun Valley" theme).

The window only shows things. All work runs in one background thread, which
sends events through a queue that the window reads every 100 ms (SPEC 4.1).
"""

import contextlib
import ctypes
import gc
import logging
import os
import queue
import sys
import threading
import tkinter as tk
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from tkinter import filedialog, ttk

from tubetext import look, services
from tubetext.core.config import (
    Settings,
    config_path,
    load_settings,
    log_path,
    save_settings,
    start_logging,
)
from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.files import FileSafetyError
from tubetext.core.history import History
from tubetext.core.models import (
    BatchStopped,
    Event,
    Result,
    Status,
    VideoFinished,
    VideoJob,
    VideoStarted,
)
from tubetext.core.pipeline import BatchOptions, Services
from tubetext.core.playlists import Links, Plan, first_jobs, plan_run
from tubetext.core.runner import BusyError, list_playlists, run_batch
from tubetext.core.urls import ParsedLinks, parse_links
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
GOOGLE_OPTION = "Use Google Translate if YouTube refuses (sends the captions to Google)"
POLL_MS = 100
CRASH_MESSAGE = FetchError(ErrorKind.UNKNOWN).message
GAP = 16  # space between sections, in pixels at 100 %

ServicesFactory = Callable[[Settings], Services]

_KINDS = {
    Status.SAVED: "saved",
    Status.SKIPPED: "saved",
    Status.PARTIAL: "warning",
    Status.FAILED: "failed",
}


@dataclass(frozen=True)
class _Finished:
    """Internal event: the background thread has ended."""

    crashed: bool = False
    message: str = ""


@dataclass(frozen=True)
class _Listed:
    """Internal event: the playlists have been looked up."""

    links: Links
    plans: tuple[Plan, ...]
    errors: tuple[str, ...]


_Message = Event | _Listed | _Finished


def describe(result: Result) -> str:
    """Return the one-line status of a video for the progress list."""
    names = ", ".join(path.name for path in result.files)
    if result.status is Status.SAVED:
        return f"Saved: {names}"
    if result.status is Status.SKIPPED:
        return f"Already saved: {names}"
    if result.status is Status.PARTIAL:
        return f"Saved original only: {names} — {result.message}"
    return f"Failed: {result.message}"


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
        self._events: queue.Queue[_Message] = queue.Queue()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._closing = False
        self._rows: dict[str, str] = {}
        self._names: dict[str, str] = {}
        self._links: ParsedLinks = ParsedLinks((), ())
        self.picker: PlaylistPicker | None = None
        self._hint_shown = False
        self._last_folder: Path | None = None
        self._listed: _Listed | None = None
        self._left = 0
        self._halted = False
        self._state_folder = state_folder or services.state_folder(self.demo)

        main_window: tk.Tk = root.nametowidget(".")
        self.palette = look.apply_theme(main_window, theme)
        self.scale = look.ui_scale(root)
        working = look.ACCENT if self.palette.name == "light" else "#60cdff"
        self.icons = {
            kind: look.status_icon(root, kind, color, self.palette)
            for kind, color in (
                ("saved", self.palette.saved),
                ("warning", self.palette.warning),
                ("failed", self.palette.failed),
                ("working", working),
                ("waiting", self.palette.subtle),
            )
        }
        self.app_icons = look.app_icons(root)

        self.folder = tk.StringVar(value=settings.default_folder)
        self.make_default = tk.BooleanVar(value=False)
        self.file_format = tk.StringVar(value=settings.format)
        self.timestamps = tk.BooleanVar(value=settings.timestamps)
        self.save_english = tk.BooleanVar(value=settings.save_english)
        self.force = tk.BooleanVar(value=False)
        self.whole_playlist = tk.BooleanVar(value=False)
        self.use_google = tk.BooleanVar(value=settings.use_google_translate)
        self.counter = tk.StringVar(value="")
        self.message = tk.StringVar(value=notice or "")

        root.title(TITLE)
        root.iconphoto(True, *self.app_icons)
        root.configure(background=self.palette.background)
        root.minsize(self._px(660), self._px(640))
        if isinstance(root, tk.Tk):
            root.report_callback_exception = self._report_crash
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self._show_hint()
        look.dark_title_bar(root, self.palette.name == "dark")

    def _px(self, pixels: int) -> int:
        """Return a size in pixels for this screen, from a size at 100 %."""
        return round(pixels * self.scale)

    # ---- layout

    def _build(self) -> None:
        style = ttk.Style(self.root)
        style.configure("Section.TLabel", font="SunValleyBodyStrongFont")
        style.configure("Title.TLabel", font="SunValleySubtitleFont")
        style.configure("Subtle.TLabel", foreground=self.palette.subtle)
        style.configure("Treeview", rowheight=self._px(30))

        page = ttk.Frame(self.root, padding=(self._px(24), self._px(20)))
        page.grid(sticky="nsew")
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        page.columnconfigure(0, weight=1)

        row = self._build_header(page)
        if self.demo:
            row = self._build_banner(page, row)
        row = self._build_links(page, row)
        row = self._build_folder(page, row)
        row = self._build_format(page, row)
        row = self._build_run(page, row)
        self._build_results(page, row)
        page.rowconfigure(row, weight=1)
        self._build_footer(page, row + 1)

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
        logo = self.app_icons[1 if self.scale < 1.5 else 0]
        ttk.Label(header, image=logo).grid(row=0, column=0, rowspan=2, padx=(0, self._px(12)))
        ttk.Label(header, text=TITLE, style="Title.TLabel").grid(row=0, column=1, sticky="w")
        ttk.Label(
            header,
            text="Save YouTube transcripts as Markdown or text files",
            style="Subtle.TLabel",
        ).grid(row=1, column=1, sticky="w")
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
        ttk.Radiobutton(formats, text="Markdown (.md)", value="md", variable=self.file_format).grid(
            row=0, column=0, sticky="w"
        )
        ttk.Radiobutton(formats, text="Text (.txt)", value="txt", variable=self.file_format).grid(
            row=0, column=1, sticky="w", padx=(self._px(24), 0)
        )
        options = [
            ("Include timestamps", self.timestamps),
            ("Also save an English version when the video is not in English", self.save_english),
            (GOOGLE_OPTION, self.use_google),
            ("Save again even if it exists", self.force),
        ]
        for number, (text, variable) in enumerate(options, start=1):
            ttk.Checkbutton(body, text=text, variable=variable).grid(
                row=number, column=0, sticky="w", pady=(self._px(8 if number == 1 else 2), 0)
            )
        return row + 2

    def _build_run(self, page: ttk.Frame, row: int) -> int:
        run = ttk.Frame(page)
        run.grid(row=row, column=0, sticky="ew", pady=(self._px(GAP + 4), self._px(10)))
        run.columnconfigure(1, weight=1)
        self.run_button = ttk.Button(
            run, text="Get transcripts", command=self.start, style="Accent.TButton", width=16
        )
        self.run_button.grid(row=0, column=0, sticky="w", ipady=self._px(2))
        self.progress = ttk.Progressbar(run, mode="determinate")
        self.progress.grid(row=0, column=1, sticky="ew", padx=self._px(16))
        ttk.Label(run, textvariable=self.counter, style="Subtle.TLabel", width=8).grid(
            row=0, column=2, sticky="e"
        )
        return row + 1

    def _build_results(self, page: ttk.Frame, row: int) -> None:
        table = ttk.Frame(page)
        table.grid(row=row, column=0, sticky="nsew")
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.results = ttk.Treeview(
            table, columns=("video", "result"), show="tree headings", height=5
        )
        self.results.heading("#0", text="")
        self.results.heading("video", text="Video", anchor="w")
        self.results.heading("result", text="Result", anchor="w")
        self.results.column("#0", width=self._px(40), stretch=False, anchor="center")
        self.results.column("video", width=self._px(120), stretch=False)
        self.results.column("result", width=self._px(440))
        self.results.grid(row=0, column=0, sticky="nsew")
        bar = ttk.Scrollbar(table, orient="vertical", command=self.results.yview)
        bar.grid(row=0, column=1, sticky="ns", padx=(self._px(4), 0))
        self.results.configure(yscrollcommand=bar.set)
        self.results.bind("<<TreeviewSelect>>", lambda _event: self._show_selected())

    def _build_footer(self, page: ttk.Frame, row: int) -> None:
        bottom = ttk.Frame(page)
        bottom.grid(row=row, column=0, sticky="ew", pady=(self._px(12), 0))
        bottom.columnconfigure(0, weight=1)
        ttk.Label(bottom, textvariable=self.message, wraplength=self._px(500), justify="left").grid(
            row=0, column=0, sticky="w"
        )
        self.open_button = ttk.Button(bottom, text="Open folder", command=self.open_folder)
        self.open_button.grid(row=0, column=1, sticky="e", padx=(self._px(12), 0))
        self.open_button.state(["disabled"])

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
        """Whether a batch is being processed."""
        return self._worker is not None and self._worker.is_alive()

    def start(self) -> None:
        """Start the batch, or stop it when one is running."""
        if self.running:
            self.stop()
            return
        parsed = parse_links(self.link_text(), whole_playlists=self.whole_playlist.get())
        self.results.delete(*self.results.get_children())
        self._rows, self._names = {}, {}
        for error in parsed.errors:
            self._show_problem(error)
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
        self._options = self._read_options()
        if parsed.playlist_ids:
            self._look_up_playlists()
        else:
            self._save(self._single_links(), ())

    def _single_links(self) -> Links:
        """Return the pasted videos in the order they were pasted."""
        return Links(tuple(map(VideoJob, self._links.video_ids)))

    def _show_problem(self, text: str) -> None:
        self.results.insert("", "end", image=self.icons["failed"], values=("", text))

    def _read_options(self) -> BatchOptions:
        return BatchOptions(
            folder=services.output_folder(Path(self.folder.get()), self.demo),
            file_format=self.file_format.get(),
            timestamps=self.timestamps.get(),
            save_english=self.save_english.get(),
            paragraph_seconds=self.settings.paragraph_seconds,
            delay_seconds=self.settings.delay_seconds,
            force=self.force.get(),
        )

    def _look_up_playlists(self) -> None:
        self.progress.configure(value=0)
        self.counter.set("")
        self._run_in_background(_look_up, self._links, "Looking up the playlist…")

    def _choose_videos(self, listed: _Listed) -> None:
        """Show the playlists, so the user can untick videos before anything is fetched."""
        for error in listed.errors:
            self._show_problem(error)
        if not listed.plans:
            if self._links.video_ids:
                self._save(self._single_links(), ())
            return
        self.message.set("")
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
        for job in jobs:
            self._names[job.video_id] = titles.get(job.video_id, job.video_id)
            self._rows[job.video_id] = self.results.insert(
                "",
                "end",
                image=self.icons["waiting"],
                values=(self._names[job.video_id], "Waiting"),
            )
        options = self._options
        folders = {job.folder or options.folder for job in jobs}
        self._last_folder = folders.pop() if len(folders) == 1 else options.folder
        self.progress.configure(maximum=max(1, len(jobs)), value=0)
        self.counter.set(f"0 of {len(jobs)}")
        self._run_in_background(
            partial(_work, pause_first=bool(self._links.playlist_ids)), jobs, ""
        )

    def _run_in_background(self, work: Callable[..., None], items: object, message: str) -> None:
        """Run ``work`` in the background thread. It gets no reference to the window."""
        gc.collect()  # free old window objects here, never in the background thread (D43)
        self._stop.clear()
        self.message.set(message)
        self.run_button.configure(text="Stop")
        self.open_button.state(["disabled"])
        self._worker = threading.Thread(
            target=work,
            args=(items, self._options, self.settings, self._make_services),
            kwargs={
                "state": self._state_folder,
                "events": self._events,
                "stop": self._stop,
            },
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
            "use_google_translate": self.use_google.get(),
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
            if isinstance(event, _Listed):
                self._listed = event
            else:
                self._show(event)
        self.root.after(POLL_MS, self._poll)

    def _show(self, event: Event) -> None:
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
            self._left += len(event.not_processed)
            self._halted = True
            self.message.set(event.message)

    def _set_row(self, video_id: str, kind: str, text: str) -> None:
        row = self._rows.get(video_id)
        if row is not None:
            self.results.item(row, image=self.icons[kind], values=(self._names[video_id], text))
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
        if event.crashed or event.message:
            self.message.set(event.message or CRASH_MESSAGE)
        self.run_button.configure(text="Get transcripts")
        self.run_button.state(["!disabled"])
        if self._last_folder is not None and self._last_folder.is_dir():
            self.open_button.state(["!disabled"])
        listed, self._listed = self._listed, None
        if self._stop.is_set() or event.crashed or event.message:
            if listed is not None:
                self.message.set("Stopped.")
            return
        if listed is not None:
            self.message.set("")
            self._choose_videos(listed)
        elif self._left:
            reason = f"{self.message.get()} " if self._halted else ""
            again = "Click Get transcripts again"
            left = left_over(
                self._left,
                again,
                self.settings.max_batch,
                halted=self._halted,
                force=self._options.force,
            )
            self.message.set(reason + left)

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
    jobs: Sequence[VideoJob],
    options: BatchOptions,
    settings: Settings,
    make_batch_services: ServicesFactory,
    *,
    state: Path,
    events: "queue.Queue[_Message]",
    stop: threading.Event,
    pause_first: bool = False,
) -> None:
    """Save the videos in the background thread.

    It gets no reference to the window: tkinter may only be used from the
    window's own thread.
    """

    def save(batch_services: Services) -> None:
        run_batch(jobs, options, batch_services, events.put, state, stop, pause_first=pause_first)

    _guarded(save, make_batch_services, settings, events)


def _look_up(
    links: ParsedLinks,
    options: BatchOptions,
    settings: Settings,
    make_batch_services: ServicesFactory,
    *,
    state: Path,
    events: "queue.Queue[_Message]",
    stop: threading.Event,
) -> None:
    """Look up playlists in the background thread and plan what to fetch."""

    def look_up(batch_services: Services) -> None:
        playlists, errors = list_playlists(
            links.playlist_ids, batch_services, options.delay_seconds, state, stop
        )
        single, plans = plan_run(playlists, links.video_ids, options, History(state))
        events.put(_Listed(single, plans, tuple(errors)))

    _guarded(look_up, make_batch_services, settings, events)


def _guarded(
    work: Callable[[Services], None],
    make_batch_services: ServicesFactory,
    settings: Settings,
    events: "queue.Queue[_Message]",
) -> None:
    """Run ``work``, and always report the end."""
    crashed, message = False, ""
    try:
        batch_services = make_batch_services(settings)
        try:
            work(batch_services)
        finally:
            batch_services.close()
    except (BusyError, FileSafetyError) as error:
        message = str(error)
    except Exception:
        _log.exception("the batch crashed")
        crashed = True
    events.put(_Finished(crashed, message))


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
