"""The dialog that shows a playlist and lets the user choose its videos."""

import tkinter as tk
from collections.abc import Callable, Sequence
from tkinter import ttk

from tubetext import look
from tubetext.core.errors import ErrorKind
from tubetext.core.formatters import timestamp
from tubetext.core.models import ListedVideo
from tubetext.core.playlists import Links, Plan, first_jobs, only
from tubetext.core.ytdlp import MAX_LISTED
from tubetext.words import videos

TITLE = "Choose videos"
NO_LINKS = Links()
_REASONS = {
    ErrorKind.PRIVATE: "Private",
    ErrorKind.UNAVAILABLE: "Removed",
    ErrorKind.LIVE: "Live or upcoming",
    ErrorKind.MEMBERS_ONLY: "Members only",
}


class PlaylistPicker:
    """Shows the videos of one or more playlists with a tick box each.

    ``on_done`` gets the plans with the chosen videos, or None if the user cancels.
    """

    def __init__(
        self,
        parent: tk.Tk | tk.Toplevel,
        plans: Sequence[Plan],
        limit: int,
        palette: look.Palette,
        on_done: Callable[[tuple[Plan, ...] | None], None],
        *,
        links: Links = NO_LINKS,
        force: bool = False,
    ) -> None:
        """Build the dialog. ``limit`` is how many videos fit into this run.

        ``links`` are the single videos that will be saved in the same run.
        """
        self._links = links
        self._force = force
        self._plans = tuple(plans)
        self._limit = limit
        self._on_done = on_done
        self._scale = look.ui_scale(parent)
        self._rows: dict[str, tuple[int, str]] = {}
        self._ticked: dict[str, bool] = {}
        self.chosen: set[tuple[int, str]] = {
            (number, job.video_id) for number, plan in enumerate(plans) for job in plan.jobs
        }
        self._possible = frozenset(self.chosen)
        self.summary = tk.StringVar(master=parent)

        self.window = tk.Toplevel(parent)
        self.window.withdraw()
        self.window.title(TITLE)
        self.window.configure(background=palette.background)
        self.window.transient(parent)
        self._icons = {
            ticked: look.check_icon(self.window, ticked, palette) for ticked in (True, False)
        }
        self._build(palette)
        self._refresh()
        self.window.protocol("WM_DELETE_WINDOW", self.cancel)
        self.window.bind("<Escape>", lambda _event: self.cancel())
        look.dark_title_bar(self.window, palette.name == "dark")

    def show(self) -> None:
        """Show the dialog in front of the window and take the keyboard."""
        parent = self.window.master
        width, height = self._px(640), self._px(560)
        x = parent.winfo_rootx() + (parent.winfo_width() - width) // 2
        y = parent.winfo_rooty() + self._px(40)
        self.window.minsize(self._px(480), self._px(320))
        self.window.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")
        self.window.deiconify()
        self.window.grab_set()
        self.list.focus_set()

    def _px(self, pixels: int) -> int:
        return round(pixels * self._scale)

    def _build(self, palette: look.Palette) -> None:
        page = ttk.Frame(self.window, padding=self._px(20))
        page.grid(sticky="nsew")
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(0, weight=1)
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        head = ttk.Frame(page)
        head.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, self._px(10)))
        head.columnconfigure(0, weight=1)
        name = self._plans[0].playlist.title if len(self._plans) == 1 else "Playlists"
        ttk.Label(
            head, text=name, style="Title.TLabel", wraplength=self._px(590), justify="left"
        ).grid(sticky="w")
        ttk.Label(
            head, text=self._about(), foreground=palette.subtle, wraplength=self._px(590)
        ).grid(sticky="w")
        self.list = ttk.Treeview(
            page, columns=("title", "length", "state"), show="tree headings", selectmode="browse"
        )
        for column, text, width in (
            ("#0", "", 84),
            ("title", "Video", 300),
            ("length", "Length", 70),
            ("state", "", 150),
        ):
            self.list.heading(column, text=text, anchor="w")
            self.list.column(column, width=self._px(width), stretch=column == "title")
        self.list.tag_configure("off", foreground=palette.subtle)
        self.list.grid(row=1, column=0, sticky="nsew")
        bar = ttk.Scrollbar(page, orient="vertical", command=self.list.yview)
        bar.grid(row=1, column=1, sticky="ns", padx=(self._px(4), 0))
        self.list.configure(yscrollcommand=bar.set)
        self._fill()
        self.list.bind("<Button-1>", self._clicked)
        self.list.bind("<space>", lambda _event: self.toggle(self.list.focus()))
        self.list.bind("<Return>", lambda _event: self.accept())
        ttk.Label(page, textvariable=self.summary, wraplength=self._px(590), justify="left").grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(self._px(10), 0)
        )
        buttons = ttk.Frame(page)
        buttons.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(self._px(12), 0))
        buttons.columnconfigure(2, weight=1)
        gap = (0, self._px(8))
        ttk.Button(buttons, text="Select all", command=self.select_all).grid(
            row=0, column=0, padx=gap
        )
        ttk.Button(buttons, text="Select none", command=self.select_none).grid(row=0, column=1)
        ttk.Button(buttons, text="Cancel", command=self.cancel).grid(row=0, column=3, padx=gap)
        self.save_button = ttk.Button(buttons, command=self.accept, style="Accent.TButton")
        self.save_button.grid(row=0, column=4)

    def _about(self) -> str:
        parts = []
        for plan in self._plans:
            playlist = plan.playlist
            words = [videos(len(playlist.videos))]
            if len(self._plans) > 1:
                words.insert(0, playlist.title)
            if plan.complete:
                words.append(f"{len(plan.complete)} already saved")
            if len(playlist.videos) + playlist.duplicates >= MAX_LISTED:
                words.append(f"only the first {MAX_LISTED} are looked at")
            elif playlist.cut_short:
                words.append("YouTube may not have shown all videos, try again later")
            elif playlist.missing:
                words.append(f"{playlist.missing} not shown by YouTube (private or deleted)")
            parts.append(" · ".join(words))
        return "\n".join(parts)

    def _fill(self) -> None:
        for number, plan in enumerate(self._plans):
            for video in plan.playlist.videos:
                key = (number, video.video_id)
                length = timestamp(video.duration, video.duration >= 3600) if video.duration else ""
                row = self.list.insert(
                    "",
                    "end",
                    text=f" {video.position}",
                    values=(video.title, length, self._state(video, plan, key)),
                    tags=() if key in self._possible else ("off",),
                )
                self._rows[row] = key
        first = self.list.get_children()[:1]
        if first:
            self.list.focus(first[0])
            self.list.selection_set(first[0])

    def _state(self, video: ListedVideo, plan: Plan, key: tuple[int, str]) -> str:
        if video.problem is not None:
            return _REASONS.get(video.problem, "Not available")
        if video.video_id in plan.complete:
            return "Already saved"
        return "" if key in self._possible else "Not available"

    # ---- choosing

    def _clicked(self, event: "tk.Event[ttk.Treeview]") -> None:
        if self.list.identify_region(event.x, event.y) in {"tree", "cell"}:
            self.toggle(self.list.identify_row(event.y))

    def toggle(self, row: str) -> None:
        """Tick or untick one video."""
        key = self._rows.get(row)
        if key in self._possible and key is not None:
            self.chosen ^= {key}
            self._refresh()

    def select_all(self) -> None:
        """Tick every video that can be saved."""
        self.chosen = set(self._possible)
        self._refresh()

    def select_none(self) -> None:
        """Untick every video."""
        self.chosen = set()
        self._refresh()

    def _refresh(self) -> None:
        for row, key in self._rows.items():
            ticked = key in self.chosen
            if key in self._possible and self._ticked.get(row) is not ticked:
                self.list.item(row, image=self._icons[ticked])
                self._ticked[row] = ticked
        jobs, left = first_jobs(self._links, self._picked(), self._limit)
        text = "" if self._possible else "There is nothing new to save in this playlist. "
        if left and self._force:
            text += (
                f"{videos(len(jobs))} will be saved again now, {left} not: "
                f"one run saves at most {self._limit}."
            )
        elif left:
            text += (
                f"{videos(len(jobs))} will be saved now, {left} left. "
                "Get the same playlist again later to go on."
            )
        elif jobs or self._possible:
            text += f"{videos(len(jobs))} will be saved."
        pasted = {job.video_id for job in self._links.jobs}
        if single := sum(job.video_id in pasted for job in jobs):
            text += f" This includes {videos(single)} from single links."
        if self._links.saved:
            text += f" {videos(self._links.saved)} from single links already saved."
        self.summary.set(text.strip())
        self.save_button.configure(text=f"Save {videos(len(jobs))}")
        self.save_button.state(["!disabled"] if jobs else ["disabled"])

    def _picked(self) -> tuple[Plan, ...]:
        return tuple(
            only(plan, {video_id for index, video_id in self.chosen if index == number})
            for number, plan in enumerate(self._plans)
        )

    # ---- closing

    def accept(self) -> None:
        """Close the dialog and save the chosen videos."""
        if first_jobs(self._links, self._picked(), self._limit)[0]:
            self._close(self._picked())

    def cancel(self) -> None:
        """Close the dialog without saving anything."""
        self._close(None)

    def _close(self, answer: tuple[Plan, ...] | None) -> None:
        self.window.grab_release()
        self.window.destroy()
        # Free these now, in the window's thread. Python could otherwise free them later
        # in the background thread, where tkinter must not be used (DECISIONS D43).
        del self.summary, self._icons
        self._on_done(answer)
