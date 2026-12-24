"""The Inbox page: remembered playlists and one button that fetches what is new."""

import threading
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tkinter import ttk
from typing import Protocol

from tubetext import look
from tubetext.background import Background, Outcome, Put, Work
from tubetext.core.inbox import Inbox, InboxError, SyncPlan, SyncReport, summary, sync
from tubetext.core.models import BatchStopped, Event, VideoFinished, VideoStarted
from tubetext.core.pipeline import BatchOptions, Services
from tubetext.core.urls import parse_links
from tubetext.look import Ui
from tubetext.panel import RunPanel
from tubetext.words import when

INTRO = (
    "Save videos to a playlist on your phone, then get them here. TubeText remembers the "
    "playlist and fetches only what is new. It must be public or unlisted."
)
EMPTY = "No playlist yet. Paste its link above and click Add."


class Host(Protocol):
    """What the page needs from the window."""

    background: Background
    state_folder: Path

    def options(self) -> BatchOptions:
        """Return how to save, from the user's choices."""
        ...

    def open_services(self) -> Callable[[], Services]:
        """Return a function that makes the services. It must not refer to the window."""
        ...

    def default_folder(self) -> Path:
        """Return the folder that playlists of the inbox are saved in."""
        ...

    def limit(self) -> int:
        """Return how many videos one run may fetch."""
        ...

    def take_notice(self) -> str:
        """Return what the user should know about the settings file, once."""
        ...

    def busy(self, page: object | None) -> None:
        """Say that ``page`` is working, or None when it is done."""
        ...


@dataclass(frozen=True)
class _Planned:
    plan: SyncPlan
    folder: Path


class InboxPage:
    """Shows the remembered playlists."""

    def __init__(self, page: ttk.Frame, ui: Ui, host: Host) -> None:
        """Build the page in ``page``."""
        self._ui = ui
        self._host = host
        self._syncing = False
        self.link = tk.StringVar(master=page)
        self.saves_to = tk.StringVar(master=page)
        page.columnconfigure(0, weight=1)
        look.note(page, ui, text=INTRO).grid(row=0, column=0, sticky="ew", pady=(0, ui.px(12)))
        self._build_add(page)
        self._build_list(page)
        self.panel = RunPanel(page, 4, ui, "Sync now", self.start, video_width=220)
        self.refresh()

    def _build_add(self, page: ttk.Frame) -> None:
        px = self._ui.px
        ttk.Label(page, text="Playlist link", style="Section.TLabel").grid(
            row=1, column=0, sticky="w", pady=(0, px(6))
        )
        row = ttk.Frame(page)
        row.grid(row=2, column=0, sticky="ew")
        row.columnconfigure(0, weight=1)
        self.entry = ttk.Entry(row, textvariable=self.link)
        self.entry.grid(row=0, column=0, sticky="ew")
        self.entry.bind("<Return>", lambda _event: self.add())
        self.add_button = ttk.Button(row, text="Add", command=self.add)
        self.add_button.grid(row=0, column=1, padx=(px(8), 0))

    def _build_list(self, page: ttk.Frame) -> None:
        px = self._ui.px
        box = ttk.Frame(page)
        box.grid(row=3, column=0, sticky="nsew", pady=(px(12), 0))
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        page.rowconfigure(3, weight=1)
        self.list = ttk.Treeview(
            box, columns=("name", "synced"), show="headings", height=2, selectmode="browse"
        )
        self.list.heading("name", text="Playlist", anchor="w")
        self.list.heading("synced", text="Last sync", anchor="w")
        self.list.column("name", width=px(320))
        self.list.column("synced", width=px(160), stretch=False)
        self.list.grid(row=0, column=0, sticky="nsew")
        self.list.bind("<Delete>", lambda _event: self.remove())
        self.list.bind("<<TreeviewSelect>>", lambda _event: self._selection_changed())
        look.note(box, self._ui, textvariable=self.saves_to).grid(
            row=1, column=0, columnspan=2, sticky="ew", pady=(px(6), 0)
        )
        self.remove_button = ttk.Button(box, text="Remove", command=self.remove)
        self.remove_button.grid(row=0, column=1, sticky="n", padx=(px(8), 0))

    # ---- the list

    def refresh(self) -> None:
        """Read the inbox again and show it."""
        self.list.delete(*self.list.get_children())
        self.saves_to.set(f"Saves into: {self._host.default_folder()}")
        try:
            inbox = Inbox(self._host.state_folder)
        except InboxError as error:
            self.panel.message.set(str(error))
            if not self._syncing:  # then the button says Stop
                self.panel.button.state(["disabled"])
            return
        if inbox.notice:
            self.panel.message.set(inbox.notice)
        for item in inbox.playlists:
            name = item.title or f"{item.playlist_id} (the name appears after the first sync)"
            self.list.insert("", "end", iid=item.playlist_id, values=(name, when(item.synced)))
        empty = not inbox.playlists
        if empty and not self.panel.message.get():
            self.panel.message.set(EMPTY)
        self._selection_changed()
        if not self._host.background.running:
            self.panel.button.state(["disabled"] if empty else ["!disabled"])

    def _selection_changed(self) -> None:
        self.remove_button.state(["!disabled"] if self.list.selection() else ["disabled"])

    def add(self) -> None:
        """Remember the playlist in the link field."""
        if self._syncing:
            return
        parsed = parse_links(self.link.get(), whole_playlists=True)
        if parsed.errors:
            self.panel.message.set(parsed.errors[0])
            return
        if not parsed.playlist_ids:
            text = "This is a link to a video. Use the Save page for single videos."
            self.panel.message.set(text if parsed.video_ids else "Paste a playlist link first.")
            return
        try:
            inbox = Inbox(self._host.state_folder)
            for playlist_id in parsed.playlist_ids:
                inbox.add(playlist_id)
        except InboxError as error:
            self.panel.message.set(str(error))
        else:
            self.link.set("")
            self.panel.message.set("Added. Click Sync now to fetch its videos.")
        self.refresh()

    def remove(self) -> None:
        """Forget the chosen playlist. Files stay where they are."""
        if self._syncing:
            return
        for playlist_id in self.list.selection():
            try:
                Inbox(self._host.state_folder).remove(playlist_id)
            except InboxError as error:
                self.panel.message.set(str(error))
            else:
                self.panel.message.set("Removed from the inbox. Its files were kept.")
        self.refresh()

    # ---- syncing

    def start(self) -> None:
        """Start a sync, or stop the running one."""
        if self._host.background.running:
            self._host.background.stop.set()
            self.panel.stopping()
            return
        self.panel.clear()
        self._syncing = True
        self.panel.running()
        self.panel.message.set("Looking for new videos…")
        self.add_button.state(["disabled"])
        self.remove_button.state(["disabled"])
        self._report: SyncReport | None = None
        options = self._host.options()
        self.panel.folder = options.folder
        self.saves_to.set(f"Saves into: {options.folder}")
        work = _sync_work(
            options, self._host.open_services(), self._host.state_folder, self._host.limit()
        )
        self._host.background.start(work, self._show, self._finish)
        self._host.busy(self)

    def _show(self, event: object) -> None:
        if isinstance(event, _Planned):
            plan = event.plan
            jobs = [(job.video_id, plan.titles.get(job.video_id, "")) for job in plan.jobs]
            self.panel.expect(jobs, event.folder)
            self.panel.message.set("")
        elif isinstance(event, SyncReport):
            self._report = event
        elif isinstance(event, VideoStarted | VideoFinished | BatchStopped):
            self.panel.show(event)

    def _finish(self, outcome: Outcome) -> None:
        self._syncing = False
        self.panel.finished()
        self.add_button.state(["!disabled"])
        for error in self._report.errors if self._report else ():
            self.panel.problem(error)
        if outcome.message:
            self.panel.message.set(outcome.message)
        elif outcome.stopped:
            self.panel.message.set("Stopped.")
        elif self._report is not None:
            text = summary(self._report)
            stopped = self.panel.message.get() if self._report.batch.not_processed else ""
            self.panel.message.set(f"{text} {stopped}".strip())
        if notice := self._host.take_notice():
            self.panel.message.set(f"{self.panel.message.get()} {notice}".strip())
        self.refresh()
        self._host.busy(None)


def _sync_work(
    options: BatchOptions, open_services: Callable[[], Services], state: Path, limit: int
) -> Work:
    """Return the work of one sync. It holds no reference to the window."""

    def work(put: Put, stop: threading.Event) -> None:
        services = open_services()

        def on_event(event: Event) -> None:
            put(event)

        def on_plan(plan: SyncPlan) -> None:
            folders = {job.folder for job in plan.jobs if job.folder is not None}
            put(_Planned(plan, folders.pop() if len(folders) == 1 else options.folder))

        try:
            inbox = Inbox(state)
            report = sync(
                inbox,
                options,
                services,
                on_event,
                state,
                limit,
                stop=stop,
                on_plan=on_plan,
                after_block=True,
            )
            put(report)
        finally:
            services.close()

    return work
