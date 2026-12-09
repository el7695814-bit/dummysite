"""Dialogs with inline validation: add a domain, and edit an existing one."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Optional

from .registry import CONTENT_TYPES, DomainEntry, clean_domain, is_valid_domain, to_hostname
from .theme import FONT, FONT_SMALL, PALETTE as P
from .widgets import RoundButton

INVALID_MESSAGE = "השם אינו תקין לפי התקן. הוא יישמר ויופעל, אבל הדפדפן עשוי לא לפתוח אותו בשם הזה."
EMPTY_MESSAGE = "יש להזין שם דומיין."
FILE_PATTERNS = " ".join(f"*{ext}" for ext in CONTENT_TYPES)


def _styles(widget: tk.Misc) -> None:
    style = ttk.Style(widget)
    style.configure("Invalid.TEntry", fieldbackground=P["card"], foreground=P["text"],
                    bordercolor=P["danger"], lightcolor=P["danger"], darkcolor=P["danger"],
                    padding=8, font=FONT)
    style.map("Invalid.TEntry", bordercolor=[("focus", P["danger"])], lightcolor=[("focus", P["danger"])])


def _domain_entry_row(frame: tk.Frame, var: tk.StringVar, hint: tk.Label) -> ttk.Entry:
    entry = ttk.Entry(frame, textvariable=var, justify="right", width=36, font=FONT)
    entry.pack(fill="x", pady=(6, 4), ipady=4)
    hint.pack(fill="x", pady=(0, 12))
    return entry


def _update_hint(entry: ttk.Entry, hint: tk.Label, text: str) -> None:
    name = clean_domain(text)
    if not name or is_valid_domain(name):
        entry.configure(style="TEntry")
        hint.configure(text="")
    else:
        entry.configure(style="Invalid.TEntry")
        hint.configure(text=INVALID_MESSAGE)


class AddDomainDialog(tk.Toplevel):
    """Modal. After it closes, read .result: the typed name, or None if cancelled."""

    def __init__(self, parent: tk.Misc):
        super().__init__(parent)
        self.result: str | None = None
        self.title("הוספת דומיין")
        self.configure(bg=P["card"])
        self.transient(parent)
        self.resizable(False, False)
        _styles(self)

        frame = tk.Frame(self, bg=P["card"], padx=24, pady=20)
        frame.pack(fill="both", expand=True)
        tk.Label(frame, text="כתובת הדומיין", bg=P["card"], fg=P["text"], font=FONT, anchor="e").pack(fill="x")
        self._var = tk.StringVar()
        self._hint = tk.Label(frame, text="", bg=P["card"], fg=P["danger"], font=FONT_SMALL,
                              anchor="e", justify="right", wraplength=360)
        self._entry = _domain_entry_row(frame, self._var, self._hint)

        row = tk.Frame(frame, bg=P["card"])
        row.pack(fill="x")
        RoundButton(row, "שמור", self._save, variant="primary", bg=P["card"], height=40).pack(
            side="right", padx=(8, 0), ipadx=18)
        RoundButton(row, "ביטול", self.destroy, bg=P["card"], height=40).pack(side="right", ipadx=18)

        self._var.trace_add("write", lambda *_: _update_hint(self._entry, self._hint, self._var.get()))
        self.bind("<Return>", lambda _e: self._save())
        self.bind("<Escape>", lambda _e: self.destroy())
        self._entry.focus_set()
        self.grab_set()
        self.wait_window(self)

    def _save(self) -> None:
        name = self._var.get().strip()
        if not name:
            self._hint.configure(text=EMPTY_MESSAGE)
            return
        self.result = name
        self.destroy()


class EditDomainDialog(tk.Toplevel):
    """Edit a domain that already exists: name, on/off, its own content, and a reset to default.

    After it closes, read .result: None if cancelled, otherwise a dict with
    name, enabled, and content (None = unchanged, ('reset',), or ('set', Path)).
    """

    def __init__(self, parent: tk.Misc, entry: DomainEntry):
        super().__init__(parent)
        self.result: dict | None = None
        self._content_choice: tuple | None = None
        self.title("עריכת דומיין")
        self.configure(bg=P["card"])
        self.transient(parent)
        self.resizable(False, False)
        _styles(self)

        frame = tk.Frame(self, bg=P["card"], padx=24, pady=20)
        frame.pack(fill="both", expand=True)

        tk.Label(frame, text="כתובת הדומיין", bg=P["card"], fg=P["text"], font=FONT, anchor="e").pack(fill="x")
        self._var = tk.StringVar(value=entry.domain)
        self._hint = tk.Label(frame, text="", bg=P["card"], fg=P["danger"], font=FONT_SMALL,
                              anchor="e", justify="right", wraplength=360)
        self._entry = _domain_entry_row(frame, self._var, self._hint)
        self._var.trace_add("write", lambda *_: _update_hint(self._entry, self._hint, self._var.get()))
        _update_hint(self._entry, self._hint, entry.domain)

        system_name = to_hostname(entry.domain) or "לא ניתן להפעלה"
        tk.Label(frame, text=f"שם המערכת: {system_name}", bg=P["card"], fg=P["muted"], font=FONT_SMALL,
                 anchor="e").pack(fill="x", pady=(0, 14))

        self._enabled = tk.BooleanVar(value=entry.enabled)
        ttk.Checkbutton(frame, text="הדומיין פעיל", variable=self._enabled).pack(anchor="e", pady=(0, 14))

        tk.Label(frame, text="דף תוכן לדומיין זה", bg=P["card"], fg=P["text"], font=FONT, anchor="e").pack(fill="x")
        current = Path(entry.source_path).name if entry.source_path else (entry.content_file or "ברירת מחדל")
        self._content_label = tk.Label(frame, text=f"נוכחי: {current}", bg=P["card"], fg=P["muted"],
                                       font=FONT_SMALL, anchor="e")
        self._content_label.pack(fill="x", pady=(4, 6))
        buttons = tk.Frame(frame, bg=P["card"])
        buttons.pack(fill="x", pady=(0, 16))
        RoundButton(buttons, "בחר קובץ...", self._choose_file, bg=P["card"], height=38).pack(
            side="right", padx=(0, 8), ipadx=14)
        RoundButton(buttons, "החזר לברירת מחדל", self._reset, bg=P["card"], height=38).pack(
            side="right", ipadx=14)

        row = tk.Frame(frame, bg=P["card"])
        row.pack(fill="x")
        RoundButton(row, "שמור", self._save, variant="primary", bg=P["card"], height=40).pack(
            side="right", padx=(8, 0), ipadx=18)
        RoundButton(row, "ביטול", self.destroy, bg=P["card"], height=40).pack(side="right", ipadx=18)

        self.bind("<Return>", lambda _e: self._save())
        self.bind("<Escape>", lambda _e: self.destroy())
        self._entry.focus_set()
        self.grab_set()
        self.wait_window(self)

    def _choose_file(self) -> None:
        path = filedialog.askopenfilename(
            parent=self, title="בחר דף תוכן לדומיין",
            filetypes=[("קבצים נתמכים", FILE_PATTERNS), ("כל הקבצים", "*.*")],
        )
        if path:
            self._content_choice = ("set", Path(path))
            self._content_label.configure(text=f"ייבחר: {Path(path).name}")

    def _reset(self) -> None:
        self._content_choice = ("reset",)
        self._content_label.configure(text="יוחזר לתוכן ברירת מחדל")

    def _save(self) -> None:
        name = self._var.get().strip()
        if not name:
            self._hint.configure(text=EMPTY_MESSAGE)
            return
        self.result = {"name": name, "enabled": bool(self._enabled.get()), "content": self._content_choice}
        self.destroy()
