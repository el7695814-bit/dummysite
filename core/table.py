"""Domain table built from ordinary Tk widgets.

Every column has a fixed share of the width (SPANS), and the header and every row use
the same positions. So a value such as "פעיל" stays in the same place in every row.

ttk.Treeview cannot underline a single cell, so each cell here is its own widget. The
underline appears only under the domain text being pointed at.

Selection: a click selects one row, Ctrl+click toggles a row, Shift+click selects a range.
A plain click on the domain text also opens the site.
"""

from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from dataclasses import dataclass
from typing import Callable

from .theme import FONT, FONT_BOLD, FONT_SMALL, PALETTE as P
from .widgets import rounded_points

SPANS = {"domain": (0.00, 0.36), "state": (0.36, 0.52), "content": (0.52, 0.88), "folder": (0.88, 1.00)}
COLUMNS = ("domain", "state", "content", "folder")
HEADER_H = 40
ROW_H = 44
ROW_STEP = ROW_H + 1  # row plus its separator, used for the scrollbar calculation
SHIFT_MASK, CONTROL_MASK = 0x0001, 0x0004


@dataclass
class RowData:
    domain: str
    valid: bool
    state_text: str
    state_color: str
    content_text: str


def _place(widget: tk.Widget, column: str) -> None:
    left, right = SPANS[column]
    widget.place(relx=left, rely=0, relwidth=right - left, relheight=1)


class FolderIcon(tk.Canvas):
    """Folder glyph drawn on a canvas, so it looks the same on every Windows version."""

    def __init__(self, master, command: Callable[[], None], bg: str):
        super().__init__(master, width=40, height=30, highlightthickness=0, bd=0, bg=bg, cursor="hand2")
        self._command = command
        self._color = P["primary"]
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Enter>", lambda _e: self._paint(P["primary_hover"]))
        self.bind("<Leave>", lambda _e: self._paint(P["primary"]))
        self.bind("<ButtonRelease-1>", lambda _e: self._command())

    def _paint(self, color: str) -> None:
        self._color = color
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        c = self._color
        self.create_polygon(rounded_points(5, 7, 17, 13, 2), smooth=True, fill=c, outline=c)
        self.create_polygon(rounded_points(4, 11, 36, 25, 4), smooth=True, fill=c, outline=c)


class DomainTable(tk.Frame):
    def __init__(self, master, on_select: Callable[[str, bool, bool], None],
                 on_open_site: Callable[[str], None], on_open_folder: Callable[[str], None],
                 on_sort: Callable[[str], None], bg: str):
        super().__init__(master, bg=bg)
        self._on_select = on_select
        self._on_open_site = on_open_site
        self._on_open_folder = on_open_folder
        self._on_sort = on_sort
        self._bg = bg
        self._link_font = tkfont.Font(self, font=FONT, underline=True)
        self._font = tkfont.Font(self, font=FONT)
        self._bold = tkfont.Font(self, font=FONT_BOLD)
        self._small = tkfont.Font(self, font=FONT_SMALL)
        self._rows: dict[str, tuple] = {}
        self._order: list[str] = []
        self._selected: set[str] = set()
        self._headers: dict[str, tk.Label] = {}

        self.header = tk.Frame(self, bg=bg, height=HEADER_H)
        self.header.pack(fill="x")
        self.header.pack_propagate(False)
        for col in COLUMNS:
            anchor = "center" if col in ("state", "folder") else "e"
            label = tk.Label(self.header, bg=bg, fg=P["muted"], font=self._bold, anchor=anchor, padx=12)
            _place(label, col)
            if col != "folder":
                label.configure(cursor="hand2")
                label.bind("<Button-1>", lambda _e, c=col: self._on_sort(c))
            self._headers[col] = label
        tk.Frame(self, height=1, bg=P["border"]).pack(fill="x")

        self.canvas = tk.Canvas(self, bg=P["card"], highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=P["card"])
        self._window = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._window, width=e.width))

    def order(self) -> list[str]:
        return list(self._order)

    def set_headings(self, texts: dict[str, str]) -> None:
        for col, text in texts.items():
            self._headers[col].configure(text=text)

    def set_rows(self, rows: list[RowData], selected: set[str]) -> None:
        for child in self.body.winfo_children():
            child.destroy()
        self._rows.clear()
        self._order = []
        for row in rows:
            self._add_row(row)
            self._order.append(row.domain)
        self.set_selected(selected)

    def _add_row(self, r: RowData) -> None:
        row = tk.Frame(self.body, bg=P["card"], height=ROW_H)
        row.pack(fill="x")
        row.pack_propagate(False)

        domain = tk.Label(row, text=r.domain, bg=P["card"], fg=P["text"] if r.valid else P["danger"],
                          font=self._font, anchor="e", padx=12, cursor="hand2")
        _place(domain, "domain")
        domain.bind("<Enter>", lambda _e, w=domain: w.configure(font=self._link_font))
        domain.bind("<Leave>", lambda _e, w=domain: w.configure(font=self._font))
        domain.bind("<Button-1>", lambda e, d=r.domain: self._domain_click(e, d))

        state = tk.Label(row, text=r.state_text, bg=P["card"], fg=r.state_color, font=self._bold,
                         anchor="center", padx=8)
        _place(state, "state")

        content = tk.Label(row, text=r.content_text, bg=P["card"], fg=P["muted"], font=self._small,
                           anchor="e", padx=12)
        _place(content, "content")

        folder = FolderIcon(row, command=lambda d=r.domain: self._on_open_folder(d), bg=P["card"])
        left, right = SPANS["folder"]
        folder.place(relx=(left + right) / 2, rely=0.5, anchor="center")

        for widget in (state, content, row):
            widget.bind("<Button-1>", lambda e, d=r.domain: self._select(e, d))

        tk.Frame(self.body, height=1, bg=P["border"]).pack(fill="x")
        self._rows[r.domain] = (row, [domain, state, content, folder])

    @staticmethod
    def _modifiers(event) -> tuple[bool, bool]:
        return bool(event.state & CONTROL_MASK), bool(event.state & SHIFT_MASK)

    def _select(self, event, domain: str) -> None:
        ctrl, shift = self._modifiers(event)
        self._on_select(domain, ctrl, shift)

    def _domain_click(self, event, domain: str) -> None:
        ctrl, shift = self._modifiers(event)
        self._on_select(domain, ctrl, shift)
        if not (ctrl or shift):
            self._on_open_site(domain)

    def set_selected(self, selected: set[str]) -> None:
        self._selected = set(selected)
        for name, (row, widgets) in self._rows.items():
            bg = P["primary_soft"] if name in self._selected else P["card"]
            row.configure(bg=bg)
            for widget in widgets:
                widget.configure(bg=bg)
