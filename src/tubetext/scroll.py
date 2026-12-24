"""Pages that can be scrolled when the window is too low for them."""

import tkinter as tk
from tkinter import ttk

from tubetext.look import Ui

OWN_WHEEL = {"Treeview", "Text", "TCombobox", "Listbox"}  # these use the mouse wheel themselves


class ScrollPage:
    """A page of the notebook. ``page`` is as high as the window, or higher if it needs that."""

    def __init__(self, parent: tk.Misc, ui: Ui, padding: tuple[int, int]) -> None:
        """Build an empty page. ``outer`` goes into the notebook."""
        self.outer = ttk.Frame(parent)
        self.outer.columnconfigure(0, weight=1)
        self.outer.rowconfigure(0, weight=1)
        self._view = tk.Canvas(
            self.outer, highlightthickness=0, borderwidth=0, background=ui.palette.background
        )
        self._view.grid(row=0, column=0, sticky="nsew")
        self._bar = ttk.Scrollbar(self.outer, orient="vertical", command=self._view.yview)
        self._bar.grid(row=0, column=1, sticky="ns")
        self._bar.grid_remove()
        self._view.configure(yscrollcommand=self._bar.set, yscrollincrement=ui.px(20))
        self.page = ttk.Frame(self._view, padding=padding)
        self.page.columnconfigure(0, weight=1)
        self._item = self._view.create_window(0, 0, anchor="nw", window=self.page)
        self._size = (0, 0)

    @property
    def scrolls(self) -> bool:
        """Whether the page is higher than its place."""
        return bool(self._bar.winfo_manager())

    def fit(self) -> None:
        """Give the page the size of its place, and show the scrollbar if that is too low."""
        needed, place = self.page.winfo_reqheight(), self._view.winfo_height()
        size = (self._view.winfo_width(), max(needed, place))
        if size != self._size:
            self._size = size
            self._view.itemconfigure(self._item, width=size[0], height=size[1])
            self._view.configure(scrollregion=(0, 0, *size))
        if needed > place and not self.scrolls:
            self._bar.grid()
        elif needed <= place and self.scrolls:
            self._bar.grid_remove()
            self._view.yview_moveto(0)

    def wheel(self, event: "tk.Event[tk.Misc]") -> None:
        """Scroll, unless the pointer is over something that scrolls by itself."""
        if self.scrolls and self._has(event.widget) and event.widget.winfo_class() not in OWN_WHEEL:
            self._view.yview_scroll(-3 if event.delta > 0 else 3, "units")

    def show(self, widget: object) -> None:
        """Scroll so far that the widget with the keyboard can be seen."""
        if not self.scrolls or not isinstance(widget, tk.Misc) or not self._has(widget):
            return
        top = widget.winfo_rooty() - self.page.winfo_rooty()
        seen = self._view.canvasy(0)
        height = self._view.winfo_height()
        if top < seen or top + widget.winfo_height() > seen + height:
            middle = top + widget.winfo_height() / 2 - height / 2
            self._view.yview_moveto(max(middle, 0) / self._size[1])

    def _has(self, widget: object) -> bool:
        return isinstance(widget, tk.Misc) and str(widget).startswith(f"{self.page}.")
