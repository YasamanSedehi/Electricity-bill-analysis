"""Small right-to-left widgets shared by the customer screen and the admin dashboard.

Rules applied everywhere (from the Phase 1 findings):
* every user-visible string goes through ``rtl.fix_rtl`` (a no-op for pure Persian, so nothing is reordered twice);
* text is right-aligned (``anchor="e"``, ``justify="right"``);
* Tk has no real RTL layout, so the *first* item of a row, table or tab strip is placed at the RIGHT edge on purpose.
"""
from __future__ import annotations

import sys
import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk
from typing import Callable

from billing_app.gui import rtl
from billing_app.gui.theme import COLORS, Theme


def t(text) -> str:
    """Prepare a string for display."""
    return rtl.fix_rtl("" if text is None else str(text))


class RtlLabel(tk.Label):
    """A right-aligned label whose text goes through ``fix_rtl``; update it with ``.set(text)``."""

    def __init__(self, parent, theme: Theme, text: str = "", *, size: int | None = None, bold: bool = False, fg: str | None = None,
                 bg: str | None = None, wraplength: int = 0, anchor: str = "e", **kw) -> None:
        super().__init__(parent, text=t(text), font=theme.font(size, bold), fg=fg or COLORS["text"], bg=bg or COLORS["bg"],
                         anchor=anchor, justify="right", wraplength=wraplength, **kw)

    def set(self, text, fg: str | None = None, bg: str | None = None) -> None:
        options: dict = {"text": t(text)}
        if fg:
            options["fg"] = fg
        if bg:
            options["bg"] = bg
        self.configure(**options)


class RtlButton(ttk.Button):
    def __init__(self, parent, text: str, command: Callable[[], None], accent: bool = False, **kw) -> None:
        super().__init__(parent, text=t(text), command=command, style="Accent.TButton" if accent else "TButton", **kw)

    def set(self, text: str) -> None:
        self.configure(text=t(text))


def card(parent, padding: int = 12) -> tk.Frame:
    """White panel with a thin border."""
    return tk.Frame(parent, bg=COLORS["card"], highlightbackground=COLORS["border"], highlightthickness=1, padx=padding, pady=padding)


def section(parent, theme: Theme, title: str) -> tk.Frame:
    """A card with a bold title row; returns the card (pack content into it)."""
    frame = card(parent)
    RtlLabel(frame, theme, title, bold=True, size=theme.size + 1, fg=COLORS["primary_dark"], bg=COLORS["card"]).pack(fill="x", pady=(0, 6))
    return frame


# ------------------------------------------------------------------------------------------------ key/value rows
class InfoGrid(tk.Frame):
    """Rows of ``label : value`` with the label on the right. ``set_values`` replaces all the values at once."""

    def __init__(self, parent, theme: Theme, labels: list[str], bg: str | None = None, value_wrap: int = 0, bold_last: bool = False) -> None:
        super().__init__(parent, bg=bg or COLORS["card"])
        self.theme, self._bg = theme, bg or COLORS["card"]
        self.columnconfigure(0, weight=1)
        self._values: list[RtlLabel] = []
        for row, label in enumerate(labels):
            RtlLabel(self, theme, ":" + label, fg=COLORS["muted"], bg=self._bg).grid(row=row, column=1, sticky="e", padx=(8, 0), pady=2)
            last = bold_last and row == len(labels) - 1
            value = RtlLabel(self, theme, "—", bg=self._bg, bold=last, wraplength=value_wrap)
            value.grid(row=row, column=0, sticky="ew", pady=2)
            self._values.append(value)

    def set_values(self, values: list[str], colors: dict[int, str] | None = None) -> None:
        for index, (label, value) in enumerate(zip(self._values, values)):
            label.set(value, fg=(colors or {}).get(index, COLORS["text"]))

    def clear(self) -> None:
        self.set_values(["—"] * len(self._values))


class KpiCard(tk.Frame):
    """A number with a caption: the big tile on the dashboard overview."""

    def __init__(self, parent, theme: Theme, title: str, value: str = "—") -> None:
        super().__init__(parent, bg=COLORS["card"], highlightbackground=COLORS["border"], highlightthickness=1, padx=14, pady=10)
        self.title = RtlLabel(self, theme, title, size=theme.size - 1, fg=COLORS["muted"], bg=COLORS["card"], wraplength=190)
        self.title.pack(fill="x")
        self.value = RtlLabel(self, theme, value, size=theme.size + 6, bold=True, fg=COLORS["primary_dark"], bg=COLORS["card"], wraplength=190)
        self.value.pack(fill="x", pady=(4, 0))

    def set(self, title: str, value: str) -> None:
        self.title.set(title)
        self.value.set(value)


# ------------------------------------------------------------------------------------------------ table
@dataclass(frozen=True)
class Column:
    key: str
    title: str
    width: int = 110
    stretch: bool = False


class DataTable(ttk.Frame):
    """A read-only table (ttk.Treeview). Columns are displayed right to left: the first ``Column`` is the rightmost.

    ``set_rows(rows)`` takes a list of dicts of display strings; ``sort_values`` (optional, same length) holds the real
    values to sort by when a header is clicked, so "۱۰٬۰۰۰" sorts above "۹٬۰۰۰".
    """

    def __init__(self, parent, theme: Theme, columns: list[Column], height: int = 10, on_select: Callable[[int | None], None] | None = None,
                 on_open: Callable[[int], None] | None = None) -> None:
        super().__init__(parent)
        self.theme, self.columns = theme, columns
        self._on_select, self._on_open = on_select, on_open
        self._rows: list[dict] = []
        self._sort_values: list[dict] | None = None
        self._tags: list[str] = []
        self._sorted_by: tuple[str, bool] | None = None
        keys = [c.key for c in columns]
        self.tree = ttk.Treeview(self, columns=keys, displaycolumns=list(reversed(keys)), show="headings", selectmode="browse", height=height)
        for column in columns:
            self.tree.heading(column.key, text=t(column.title), anchor="e", command=lambda k=column.key: self._sort(k))
            self.tree.column(column.key, width=column.width, anchor="e", stretch=column.stretch)
        scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="left", fill="y")  # the scrollbar sits on the left in a right-to-left layout
        self.tree.pack(side="right", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._selected)
        self.tree.bind("<Double-1>", self._opened)

    def tag_style(self, tag: str, fg: str | None = None, bg: str | None = None) -> None:
        options = {}
        if fg:
            options["foreground"] = fg
        if bg:
            options["background"] = bg
        self.tree.tag_configure(tag, **options)

    def set_rows(self, rows: list[dict], tags: list[str] | None = None, sort_values: list[dict] | None = None) -> None:
        self._rows, self._tags, self._sort_values = list(rows), list(tags or [""] * len(rows)), sort_values
        self._sorted_by = None
        self._fill(list(range(len(self._rows))))

    def _fill(self, order: list[int]) -> None:
        self.tree.delete(*self.tree.get_children())
        for index in order:
            row = self._rows[index]
            self.tree.insert("", "end", iid=str(index), values=[t(row.get(c.key, "")) for c in self.columns], tags=(self._tags[index],) if self._tags[index] else ())

    def _sort(self, key: str) -> None:
        if self._sort_values is None or not self._rows:
            return
        descending = bool(self._sorted_by and self._sorted_by[0] == key and not self._sorted_by[1])
        order = sorted(range(len(self._rows)), key=lambda i: (self._sort_values[i].get(key) is None, self._sort_values[i].get(key)), reverse=descending)
        self._sorted_by = (key, descending)
        self._fill(order)

    def selected_index(self) -> int | None:
        selection = self.tree.selection()
        return int(selection[0]) if selection else None

    def select_index(self, index: int) -> None:
        if str(index) in self.tree.get_children():
            self.tree.selection_set(str(index))
            self.tree.see(str(index))

    def clear(self) -> None:
        self.set_rows([])

    def _selected(self, _event=None) -> None:
        if self._on_select:
            self._on_select(self.selected_index())

    def _opened(self, _event=None) -> None:
        index = self.selected_index()
        if self._on_open and index is not None:
            self._on_open(index)


# ------------------------------------------------------------------------------------------------ scrolling pages
WHEEL_NOTCH_UNITS = 3  # one mouse-wheel notch scrolls this many 20-pixel units
IGNORE_WHEEL_CLASSES = {"Treeview", "Text", "Listbox", "TCombobox", "Combobox"}  # these scroll themselves (or change their value)
IGNORE_KEY_CLASSES = {"TEntry", "Entry", "Text", "Treeview", "TCombobox", "Combobox", "Listbox"}


def wheel_units(delta: int, platform: str = sys.platform) -> int:
    """How many scroll units a ``<MouseWheel>`` event means. Windows reports multiples of 120 (positive = wheel up), macOS small steps."""
    if delta == 0:
        return 0
    if platform == "darwin":
        return -int(delta) * WHEEL_NOTCH_UNITS if abs(delta) < 12 else -(int(delta) // 12)
    notches = int(delta) // 120 or (1 if delta > 0 else -1)  # a high-resolution wheel can report less than one notch
    return -notches * WHEEL_NOTCH_UNITS


def find_scroll_frame(widget) -> "ScrollFrame | None":
    """The ScrollFrame that contains ``widget`` (walking up through the parents), or None."""
    while widget is not None:
        if isinstance(widget, ScrollFrame):
            return widget
        widget = getattr(widget, "master", None)
    return None


def _widget_class(widget) -> str:
    try:
        return widget.winfo_class()
    except Exception:  # noqa: BLE001 - a widget that is being destroyed
        return ""


def _widget_under_pointer(root, event):
    try:
        return root.winfo_containing(event.x_root, event.y_root)
    except (KeyError, tk.TclError):  # tkinter cannot name some internal widgets (the combobox pop-down list)
        return None


def _wheel(root, event, units: int) -> None:
    widget = _widget_under_pointer(root, event)
    if widget is None or _widget_class(widget) in IGNORE_WHEEL_CLASSES:
        return
    frame = find_scroll_frame(widget)
    if frame is not None:
        frame.scroll(units)


def _key(root, event, action: str) -> None:
    try:
        focused = root.focus_get()
    except (KeyError, tk.TclError):
        focused = None
    if focused is not None and _widget_class(focused) in IGNORE_KEY_CLASSES:
        return
    widget = _widget_under_pointer(root, event)
    frame = find_scroll_frame(widget) if widget is not None else None
    if frame is not None:
        {"up": lambda: frame.page(-1), "down": lambda: frame.page(1), "top": frame.to_top, "bottom": frame.to_bottom}[action]()


def install_scroll_support(any_widget) -> None:
    """Application-wide wheel and key handling, installed once. The pointer decides which page scrolls, so a wheel over a
    table scrolls the table, and a wheel over anything else scrolls the page it is on, in whichever window the pointer is."""
    root = any_widget.nametowidget(".")
    if getattr(root, "_scroll_support_installed", False):
        return
    root._scroll_support_installed = True
    root.bind_all("<MouseWheel>", lambda e: _wheel(root, e, wheel_units(e.delta)), add="+")
    root.bind_all("<Button-4>", lambda e: _wheel(root, e, -WHEEL_NOTCH_UNITS), add="+")  # X11: wheel up
    root.bind_all("<Button-5>", lambda e: _wheel(root, e, WHEEL_NOTCH_UNITS), add="+")  # X11: wheel down
    for sequence, action in (("<Prior>", "up"), ("<Next>", "down"), ("<Home>", "top"), ("<End>", "bottom")):
        root.bind_all(sequence, lambda e, a=action: _key(root, e, a), add="+")


class ScrollFrame(tk.Frame):
    """A page taller than its window: put the content in ``.inner``. Vertical scroll bar (on the left, like the tables),
    mouse wheel, PageUp / PageDown / Home / End. The content is as wide as the window; only the height scrolls."""

    def __init__(self, parent, bg: str | None = None) -> None:
        background = bg or COLORS["bg"]
        super().__init__(parent, bg=background)
        self.canvas = tk.Canvas(self, bg=background, highlightthickness=0, borderwidth=0, yscrollincrement=20)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side="left", fill="y")  # always shown: hiding it when the content fits makes the width flicker
        self.canvas.pack(side="right", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=background)
        self._window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._content_resized)
        self.canvas.bind("<Configure>", self._canvas_resized)
        install_scroll_support(self)

    def _content_resized(self, _event=None) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _canvas_resized(self, event) -> None:
        self.canvas.itemconfigure(self._window, width=event.width)  # the content follows the window width

    def overflows(self) -> bool:
        return self.inner.winfo_reqheight() > self.canvas.winfo_height()

    def scroll(self, units: int) -> None:
        if units and self.overflows():
            self.canvas.yview_scroll(units, "units")

    def page(self, direction: int) -> None:
        if self.overflows():
            self.canvas.yview_scroll(direction, "pages")

    def to_top(self) -> None:
        self.canvas.yview_moveto(0)

    def to_bottom(self) -> None:
        self.canvas.yview_moveto(1)


# ------------------------------------------------------------------------------------------------ chart
class ChartFrame(tk.Frame):
    """Shows a Matplotlib ``Figure`` (made by gui/figures.py) and re-lays it out when the window is resized.

    ``width`` x ``height`` is the size it asks for. It is fixed on purpose: the page's height must not depend on how many
    pixels a figure happens to have, or a scrolling page would jump every time a chart is replaced."""

    def __init__(self, parent, width: int = 640, height: int = 420) -> None:
        super().__init__(parent, bg=COLORS["card"], width=width, height=height)
        self.pack_propagate(False)
        self._wanted = (width, height)
        self._canvas = None
        self._figure = None

    def show(self, figure) -> None:
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

        self.clear()
        try:
            figure.set_layout_engine("tight")  # keep labels inside the figure after every resize
        except Exception:  # noqa: BLE001 - older Matplotlib
            pass
        figure.set_size_inches(self._wanted[0] / figure.dpi, self._wanted[1] / figure.dpi)
        self._figure = figure
        self._canvas = FigureCanvasTkAgg(figure, master=self)
        self._canvas.draw()
        self._canvas.get_tk_widget().pack(fill="both", expand=True)

    def clear(self) -> None:
        if self._canvas is not None:
            self._canvas.get_tk_widget().destroy()
        self._canvas, self._figure = None, None


# ------------------------------------------------------------------------------------------------ log, status, tabs
class LogBox(tk.Frame):
    """Read-only, scrolling text for the output of a background job (English log lines: left-to-right on purpose)."""

    def __init__(self, parent, theme: Theme, height: int = 12) -> None:
        super().__init__(parent, bg=COLORS["card"])
        self.text = tk.Text(self, height=height, wrap="none", font=theme.mono, bg="#101820", fg="#d6e2ee", insertbackground="#d6e2ee", state="disabled", relief="flat")
        scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="left", fill="y")
        self.text.pack(side="right", fill="both", expand=True)

    def append(self, lines: list[str]) -> None:
        if not lines:
            return
        self.text.configure(state="normal")
        self.text.insert("end", "\n".join(lines) + "\n")
        self.text.see("end")
        self.text.configure(state="disabled")

    def clear(self) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")


class StatusBar(tk.Frame):
    """One line at the bottom: neutral, success or error colouring."""

    KINDS = {"info": COLORS["muted"], "ok": COLORS["good"], "error": COLORS["bad"], "warn": COLORS["warn"]}

    def __init__(self, parent, theme: Theme) -> None:
        super().__init__(parent, bg=COLORS["bg"])
        self.label = RtlLabel(self, theme, "", size=theme.size - 1)
        self.label.pack(fill="x", padx=12, pady=(4, 6))

    def set(self, text: str, kind: str = "info") -> None:
        self.label.set(text, fg=self.KINDS.get(kind, COLORS["muted"]))


def add_tabs_rtl(notebook: ttk.Notebook, pages: list[tuple[str, tk.Misc]]) -> None:
    """Add tabs so that the FIRST page's tab is at the right edge and selected first (tabs are added in reverse)."""
    for title, page in reversed(pages):
        notebook.add(page, text=t(title))
    notebook.select(len(pages) - 1)
