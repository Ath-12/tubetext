"""How the window looks: Windows 11 theme, fonts, colours and drawn icons.

The icons are drawn in code, so the repository holds no image files.
"""

import contextlib
import ctypes
import functools
import logging
import math
import sys
import tkinter as tk
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from tkinter import font, ttk
from typing import Any

import sv_ttk

_log = logging.getLogger("tubetext.look")

Point = tuple[float, float]
Stroke = tuple[Point, ...]
PaintFunction = Callable[[float, float], str | None]

ACCENT = "#005fb8"  # Windows 11 default accent blue
TILE_NAME = "TubeText.Notebook.border"
TILE_SIZE = 160  # pixels; the picture of the theme has 40
TILE_EDGE = 5  # as in the theme: this much of the picture is its border
STROKE_WIDTH = 0.12
SAMPLES = 4  # per pixel side, for smooth edges


@dataclass(frozen=True)
class Palette:
    """The colours of one theme."""

    name: str
    background: str
    field: str
    text: str
    subtle: str
    border: str
    saved: str
    warning: str
    failed: str
    banner: str
    banner_text: str


LIGHT = Palette(
    name="light",
    background="#fafafa",
    field="#ffffff",
    text="#1c1c1c",
    subtle="#5f5f5f",
    border="#d0d0d0",
    saved="#0f7b0f",
    warning="#9d5d00",
    failed="#c42b1c",
    banner="#fff4ce",
    banner_text="#4d3800",
)
DARK = Palette(
    name="dark",
    background="#1c1c1c",
    field="#2b2b2b",
    text="#fafafa",
    subtle="#a8a8a8",
    border="#3d3d3d",
    saved="#6ccb5f",
    warning="#fce100",
    failed="#ff99a4",
    banner="#433519",
    banner_text="#fff4ce",
)

# Font name → (family, size in points). Points, so text scales with the screen.
FONTS = {
    "SunValleyCaptionFont": ("Segoe UI Variable Small", 9),
    "SunValleyBodyFont": ("Segoe UI Variable Text", 10),
    "SunValleyBodyStrongFont": ("Segoe UI Variable Text Semibold", 10),
    "SunValleySubtitleFont": ("Segoe UI Variable Display Semibold", 15),
    "SunValleyTitleFont": ("Segoe UI Variable Display Semibold", 20),
}
FALLBACK_FAMILY = "Segoe UI"

# The logo, with the numbers of docs/assets/logo.svg: boxes are x, y, width, height, radius.
Box = tuple[float, float, float, float, float]
LOGO_SIZE, LOGO_EDGE = 128, 6
LOGO_BLUE = "#1d4ed8"
LOGO_TILE: Box = (6, 6, 116, 116, 28)
LOGO_BUBBLE: Box = (26, 30, 76, 56, 12)
LOGO_TAIL = (((42, 84), (42, 100), (58, 86)), ((42, 84), (58, 86), (58, 84)))
LOGO_LINES: tuple[tuple[Box, str], ...] = (
    ((38, 43, 15, 8, 4), "#f59e0b"),
    ((58, 43, 32, 8, 4), LOGO_BLUE),
    ((38, 56, 52, 8, 4), LOGO_BLUE),
    ((38, 69, 34, 8, 4), LOGO_BLUE),
)
APP_ICON_SIZES = (64, 48, 32, 24, 16)

# Status icons: (stroke paths, dots), in a circle of radius 0.5 around (0.5, 0.5).
GLYPHS: dict[str, tuple[tuple[Stroke, ...], tuple[Point, ...]]] = {
    "saved": ((((0.29, 0.52), (0.44, 0.66), (0.72, 0.37)),), ()),
    "failed": ((((0.35, 0.35), (0.65, 0.65)), ((0.65, 0.35), (0.35, 0.65))), ()),
    "warning": ((((0.5, 0.27), (0.5, 0.56)),), ((0.5, 0.72),)),
    "working": ((((0.5, 0.28), (0.5, 0.5), (0.66, 0.6)),), ()),
    "waiting": ((), ()),
}


@dataclass(frozen=True)
class Ui:
    """What the pages of the window share: colours, screen scale and drawn icons."""

    palette: Palette
    scale: float
    icons: dict[str, tk.PhotoImage]

    def px(self, pixels: int) -> int:
        """Return a size in pixels for this screen, from a size at 100 %."""
        return round(pixels * self.scale)


def make_ui(window: tk.Misc, palette: Palette) -> Ui:
    """Draw the status icons for ``window``."""
    kinds = {
        "saved": palette.saved,
        "warning": palette.warning,
        "failed": palette.failed,
        "working": ACCENT if palette.name == "light" else "#60cdff",
        "waiting": palette.subtle,
    }
    icons = {kind: status_icon(window, kind, color, palette) for kind, color in kinds.items()}
    return Ui(palette, ui_scale(window), icons)


def system_theme() -> str:
    """Return "dark" if Windows apps are set to dark mode, else "light"."""
    if sys.platform != "win32":
        return "light"
    try:
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        )
        with key:
            value, _kind = winreg.QueryValueEx(key, "AppsUseLightTheme")
    except (ImportError, OSError):
        return "light"
    return "light" if value else "dark"


def apply_theme(root: tk.Tk, theme: str | None = None) -> Palette:
    """Load the Windows 11 theme and our fonts. Returns the colours to use.

    ``theme`` is "light" or "dark"; by default it follows Windows. If the theme
    can't be loaded, the plain built-in look is kept, so the window still works.
    """
    if not _load_sun_valley(root):
        return LIGHT
    theme = theme or system_theme()
    sv_ttk.set_theme(theme, root)
    with contextlib.suppress(tk.TclError):  # then it is drawn as before, only slower
        _large_tiles(root, theme)
    families = set(font.families(root))
    for name, (family, size) in FONTS.items():
        with contextlib.suppress(tk.TclError):
            chosen = family if family in families else FALLBACK_FAMILY
            font.nametofont(name, root).configure(family=chosen, size=size)
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        with contextlib.suppress(tk.TclError):
            font.nametofont(name, root).configure(
                **font.nametofont("SunValleyBodyFont", root).actual()
            )
    return DARK if theme == "dark" else LIGHT


def _load_sun_valley(root: tk.Tk, attempts: int = 6) -> bool:
    """Load the theme files once. Return False if Tk can't read them.

    Tk sometimes fails to read the theme file for no lasting reason (seen in tests
    on Windows, never reproduced in a fresh process), so a failed read is retried.
    """
    halfway = False
    for attempt in range(attempts):
        try:
            if halfway:
                _load_the_rest(root)
            else:
                sv_ttk.set_theme("light", root)  # the first call reads the files
            return True
        except tk.TclError as error:
            if attempt and "already exists" in str(error):
                halfway = True
            elif "couldn't read file" not in str(error) and "couldn't open" not in str(error):
                raise
            _log.warning("theme files could not be read (attempt %d): %s", attempt + 1, error)
            root.update_idletasks()
    _log.error("theme files could not be read; using the plain look")
    return False


def _load_the_rest(root: tk.Tk) -> None:
    """Load the rest of the theme after a read that failed halfway.

    ``sv.tcl`` reads one file per theme. If the second read fails, the first theme
    exists already and can't be created again, so its line is left out this time.
    """
    script = sv_ttk.TCL_THEME_FILE_PATH
    done = [name for name in ("light", "dark") if f"sun-valley-{name}" in _themes(root)]
    lines = [
        line
        for line in script.read_text("utf-8").splitlines()
        if not (line.startswith("source ") and any(f" {name}.tcl]" in line for name in done))
    ]
    root.tk.call("info", "script", str(script))
    root.tk.call("eval", "\n".join(lines))
    root._sv_ttk_loaded = True  # type: ignore[attr-defined]  # how sv_ttk remembers it


def _large_tiles(root: tk.Tk, theme: str) -> None:
    """Fill the area behind the pages with a few large pictures. It looks the same.

    The theme fills it with hundreds of small ones. When the window came back from the edge of
    the screen, that took so long that dragging it was jerky (D116).
    """
    call = root.tk.call
    if TILE_NAME not in root.tk.splitlist(call("ttk::style", "element", "names")):
        small = call("set", f"::ttk::theme::sv_{theme}::I(notebook-border)")
        size = int(call("image", "width", small))
        large = call("image", "create", "photo", "-width", TILE_SIZE, "-height", TILE_SIZE)
        spans = list(zip(_spans(size), _spans(TILE_SIZE), strict=True))
        for (left, right), (to_left, to_right) in spans:
            for (top, bottom), (to_top, to_bottom) in spans:
                source = ("-from", left, top, right, bottom)
                call(large, "copy", small, *source, "-to", to_left, to_top, to_right, to_bottom)
        options = ("-border", TILE_EDGE, "-padding", TILE_EDGE, "-width", size, "-height", size)
        call("ttk::style", "element", "create", TILE_NAME, "image", large, *options)
    call("ttk::style", "layout", "TNotebook", f"{TILE_NAME} -children {{TNotebook.Tab -expand 1}}")


def _spans(size: int) -> tuple[tuple[int, int], ...]:
    """Split the side of a picture into its edge, its middle and the other edge."""
    return (0, TILE_EDGE), (TILE_EDGE, size - TILE_EDGE), (size - TILE_EDGE, size)


def _themes(root: tk.Tk) -> tuple[str, ...]:
    return tuple(root.tk.splitlist(root.tk.call("ttk::style", "theme", "names")))


def easy_keys(window: tk.Misc) -> None:
    """Let Return press the button that has the keyboard, as everywhere in Windows.

    The mouse wheel no longer changes the choice of a closed list: that happened unnoticed while
    a page was scrolled.
    """
    window.unbind_class("TCombobox", "<MouseWheel>")
    for kind in ("TButton", "TMenubutton"):
        window.bind_class(kind, "<Return>", "event generate %W <space>")


def wrapping(label: ttk.Label | tk.Label) -> None:
    """Break the lines of a label where its place ends. It must fill its cell."""

    def fit(event: "tk.Event[tk.Misc]") -> None:
        if event.width > 1:
            label.configure(wraplength=event.width)

    label.bind("<Configure>", fit)


def note(parent: tk.Misc, ui: Ui, **options: Any) -> ttk.Label:  # noqa: ANN401
    """Return a label for something less important: grey, with lines that break by themselves."""
    # The colour is given here, because the theme sets one that wins over a style.
    label = ttk.Label(parent, foreground=ui.palette.subtle, justify="left", **options)
    wrapping(label)
    return label


def dark_title_bar(window: tk.Misc, dark: bool) -> None:
    """Ask Windows to draw the title bar dark too (Windows 10 2004 and later)."""
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return
    with contextlib.suppress(AttributeError, OSError, tk.TclError):
        window.update_idletasks()
        handle = windll.user32.GetParent(window.winfo_id())
        value = ctypes.c_int(1 if dark else 0)
        windll.dwmapi.DwmSetWindowAttribute(handle, 20, ctypes.byref(value), ctypes.sizeof(value))


@contextlib.contextmanager
def covered(window: tk.Misc) -> Iterator[None]:
    """Keep a window invisible while it is drawn for the first time (Windows 8 and later).

    Otherwise it appears empty, and one can watch its parts being drawn one after another.
    """
    _cover(window, True)
    try:
        yield
        window.update()
    finally:
        _cover(window, False)


def _cover(window: tk.Misc, hidden: bool) -> None:
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return
    with contextlib.suppress(AttributeError, OSError, tk.TclError):
        value = ctypes.c_int(1 if hidden else 0)
        handle = windll.user32.GetParent(window.winfo_id())
        windll.dwmapi.DwmSetWindowAttribute(handle, 13, ctypes.byref(value), ctypes.sizeof(value))


def taskbar_identity() -> None:
    """Let the taskbar show TubeText's own icon instead of Python's."""
    windll = getattr(ctypes, "windll", None)
    if windll is not None:
        with contextlib.suppress(AttributeError, OSError):
            windll.shell32.SetCurrentProcessExplicitAppUserModelID("TubeText.App")


def ui_scale(window: tk.Misc) -> float:
    """Return the screen scale: 1.0 at 100 %, 1.25 at 125 %."""
    return max(1.0, window.winfo_fpixels("1i") / 96)


def status_icon(window: tk.Misc, kind: str, color: str, palette: Palette) -> tk.PhotoImage:
    """Draw a round status icon, sized for the screen."""
    size = round(16 * ui_scale(window))
    mark = "#ffffff" if palette.name == "light" else "#1c1c1c"  # as in Windows 11
    return _image(window, size, _status_pixels(kind, color, mark, palette.background, size))


def check_icon(window: tk.Misc, ticked: bool, palette: Palette) -> tk.PhotoImage:
    """Draw a tick box, sized for the screen."""
    accent = ACCENT if palette.name == "light" else "#60cdff"
    mark = "#ffffff" if palette.name == "light" else "#1c1c1c"
    size = round(16 * ui_scale(window))
    color = accent if ticked else palette.subtle
    return _image(window, size, _check_pixels(ticked, color, mark, palette.background, size))


def app_icons(window: tk.Misc) -> list[tk.PhotoImage]:
    """Draw the app icon, the logo of TubeText, in the sizes that Windows uses."""
    return [_image(window, size, _app_pixels(size)) for size in APP_ICON_SIZES]


Pixels = tuple[str, tuple[tuple[int, int], ...]]


@functools.cache
def _status_pixels(kind: str, color: str, mark: str, background: str, size: int) -> Pixels:
    strokes, dots = GLYPHS[kind]
    ring = kind == "waiting"

    def paint(x: float, y: float) -> str | None:
        distance = math.hypot(x - 0.5, y - 0.5)
        if distance > 0.5 or (ring and distance < 0.5 - STROKE_WIDTH):
            return None
        if _on_glyph(x, y, strokes, dots):
            return mark
        return color

    return _pixels(size, paint, background)


@functools.cache
def _check_pixels(ticked: bool, color: str, mark: str, background: str, size: int) -> Pixels:
    strokes = GLYPHS["saved"][0]

    def paint(x: float, y: float) -> str | None:
        if not _in_rounded_square(x, y, 0.2):
            return None
        if ticked:
            return mark if _on_glyph(x, y, strokes, ()) else color
        inner = (x - 0.5) / 0.84 + 0.5, (y - 0.5) / 0.84 + 0.5
        inside = 0 <= inner[0] <= 1 and 0 <= inner[1] <= 1 and _in_rounded_square(*inner, 0.16)
        return None if inside else color

    return _pixels(size, paint, background)


@functools.cache
def _app_pixels(size: int) -> Pixels:
    # The empty edge of the logo is left out, so that the icon is as big as others.
    scale = (LOGO_SIZE - 2 * LOGO_EDGE) / size

    def paint(x: float, y: float) -> str | None:
        return logo_color(LOGO_EDGE + x * size * scale, LOGO_EDGE + y * size * scale)

    return _pixels(size, paint, None)


def logo_color(x: float, y: float) -> str | None:
    """Return the colour at a place of ``docs/assets/logo.svg``, which is 128 units wide."""
    for box, color in reversed(LOGO_LINES):
        if _in_box(x, y, *box):
            return color
    if _in_box(x, y, *LOGO_BUBBLE) or any(_in_triangle((x, y), half) for half in LOGO_TAIL):
        return "#ffffff"
    return LOGO_BLUE if _in_box(x, y, *LOGO_TILE) else None


def _image(window: tk.Misc, size: int, pixels: Pixels) -> tk.PhotoImage:
    data, clear = pixels
    image = tk.PhotoImage(master=window, width=size, height=size)
    image.put(data)
    for column, row in clear:
        image.tk.call(image.name, "transparency", "set", column, row, True)
    return image


def _pixels(size: int, paint: PaintFunction, background: str | None) -> Pixels:
    """Draw ``paint``, smoothing edges against ``background`` (None: transparent)."""
    samples = SAMPLES if size < 32 else 2  # big icons need less smoothing per pixel
    clear: list[tuple[int, int]] = []
    rows = []
    for row in range(size):
        line = []
        for column in range(size):
            colors = [
                paint((column + (sx + 0.5) / samples) / size, (row + (sy + 0.5) / samples) / size)
                for sx in range(samples)
                for sy in range(samples)
            ]
            painted = [color for color in colors if color is not None]
            if not painted or (background is None and len(painted) < len(colors) / 2):
                clear.append((column, row))
                line.append("#000000")
                continue
            filler = background or _mix(painted)
            line.append(_mix(painted + [filler] * (len(colors) - len(painted))))
        rows.append("{" + " ".join(line) + "}")
    return " ".join(rows), tuple(clear)


def _mix(colors: Sequence[str]) -> str:
    channels = [[int(color[index : index + 2], 16) for color in colors] for index in (1, 3, 5)]
    return "#" + "".join(f"{round(sum(values) / len(values)):02x}" for values in channels)


def _on_glyph(
    x: float,
    y: float,
    strokes: Sequence[Stroke],
    dots: Sequence[Point],
    width: float = STROKE_WIDTH,
) -> bool:
    for stroke in strokes:
        for start, end in zip(stroke, stroke[1:], strict=False):
            if _segment_distance((x, y), start, end) <= width / 2:
                return True
    return any(math.hypot(x - dx, y - dy) <= width * 0.6 for dx, dy in dots)


def _segment_distance(point: Point, start: Point, end: Point) -> float:
    (px, py), (ax, ay), (bx, by) = point, start, end
    length = (bx - ax) ** 2 + (by - ay) ** 2
    share = (
        0.0
        if length == 0
        else max(0.0, min(1.0, ((px - ax) * (bx - ax) + (py - ay) * (by - ay)) / length))
    )
    return math.hypot(px - (ax + share * (bx - ax)), py - (ay + share * (by - ay)))


def _in_rounded_square(x: float, y: float, radius: float) -> bool:
    return _in_box(x, y, 0, 0, 1, 1, radius)


def _in_box(  # noqa: PLR0913
    x: float, y: float, left: float, top: float, width: float, height: float, radius: float
) -> bool:
    """Tell whether a point is in a box with round corners."""
    cx = min(max(x, left + radius), left + width - radius)
    cy = min(max(y, top + radius), top + height - radius)
    return math.hypot(x - cx, y - cy) <= radius


def _in_triangle(point: Point, corners: tuple[Point, Point, Point]) -> bool:
    (px, py), ((ax, ay), (bx, by), (cx, cy)) = point, corners

    def side(x1: float, y1: float, x2: float, y2: float) -> float:
        return (px - x2) * (y1 - y2) - (x1 - x2) * (py - y2)

    signs = (side(ax, ay, bx, by), side(bx, by, cx, cy), side(cx, cy, ax, ay))
    return all(sign <= 0 for sign in signs) or all(sign >= 0 for sign in signs)
