"""Graphical interface (tkinter).

Start normally with DummySite.pyw or DummySite.exe. With --silent (used by the
Windows autostart entry) nothing appears at all: no window and no tray icon.
Starting the program again later shows its window.

Rules enforced here (see core/policy.py):
- The service starts only with at least one enabled domain that can be used as a
  system name, admin rights, and no real internet connection, unless the bypass option is ticked.
- While running outside bypass mode, a detected real connection stops the service.
- The bypass option is off on every launch.
- Changes to the list apply immediately, also while the service runs.
"""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import autostart, winapi
from .banner import inject
from .cli import default_data_dir
from .connectivity import NetState, internet_reachable
from .dialogs import AddDomainDialog, EditDomainDialog
from .policy import can_start, must_auto_stop
from .registry import CONTENT_TYPES, RegistryError, to_hostname
from .server import EMPTY_PAGE
from .service import Service, ServiceError
from .singleton import Singleton
from .table import ROW_STEP, DomainTable, RowData
from .theme import FONT, FONT_SMALL, FONT_TITLE, PALETTE as P
from .tray import TrayIcon
from .widgets import Pill, RoundButton, RoundScrollbar

CHECK_INTERVAL_MS = 5000
POLL_MS = 200
WHEEL_PIXELS = 48  # pixels per wheel notch, the same as a standard Windows scroll step
CA_PROMPT_KEY = "ca_prompted"
FILE_PATTERNS = " ".join(f"*{ext}" for ext in CONTENT_TYPES)
CA_EXPLANATION = (
    "כדי שהדפדפן יציג את הדומיינים שלך עם חיבור מאובטח (https) בלי אזהרות, "
    "צריך להתקין תעודת אישור מקומית (CA).\n\n"
    "• התעודה נוצרת במחשב שלך בלבד, ואינה נשלחת לאף אחד.\n"
    "• Windows יציג חלון אזהרה. אשר אותו רק אם אתה סומך על התוכנה.\n"
    "• אפשר להסיר אותה בכל עת: בתג ה-CA, או בכפתור 'ניקוי מלא'.\n\n"
    "להתקין עכשיו?"
)


def is_admin() -> bool:
    return winapi.is_admin()


def _windowless_python() -> str:
    """pythonw.exe runs without a console window; fall back to python.exe if it is missing."""
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    return str(pyw if pyw.exists() else exe)


def relaunch_as_admin() -> bool:
    """Start a new elevated, windowless copy of the program. True if Windows accepted it."""
    project_root = Path(__file__).resolve().parent.parent
    if getattr(sys, "frozen", False):
        exe, params = sys.executable, ""
    else:
        exe, params = _windowless_python(), f'"{project_root / "DummySite.pyw"}"'
    return winapi.shell_execute_runas(exe, params, str(project_root))


def _inside(widget, container) -> bool:
    w, c = str(widget), str(container)
    return w == c or w.startswith(c + ".")


def _short(text: str, limit: int = 30) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class App(tk.Tk):
    def __init__(self, service: Service, silent: bool = False, singleton: Singleton | None = None):
        super().__init__()
        self.svc = service
        self._singleton = singleton
        self.test_mode = False  # the bypass option is always off at launch
        self.real_internet = False
        self.net_state = NetState.UNKNOWN  # UNKNOWN until the first check finishes
        self._probe_busy = False
        self._probe_queue: queue.Queue = queue.Queue()
        self._tray_queue: queue.Queue = queue.Queue()
        self._ca_queue: queue.Queue = queue.Queue()
        self._ca_cache: bool | None = None
        self._ca_pending = False
        self._tray = TrayIcon(on_show=lambda: self._tray_queue.put("show"),
                              on_quit=lambda: self._tray_queue.put("quit"),
                              on_toggle=lambda: self._tray_queue.put("toggle"))
        self._rules: list[tuple[ttk.Widget, str]] = []
        self._side_scrollbar_shown = True
        self._tree_scroll_shown = False
        self._row_count = 0
        self._sel: set[str] = set()
        self._anchor: str | None = None
        self._sort_col, self._sort_rev = "domain", False
        self._heading_labels = {"domain": "דומיין", "state": "מצב", "content": "תוכן", "folder": ""}

        self.title("DummySite - תוכן דמה")
        self.geometry("1040x680")
        self.minsize(680, 480)
        self.configure(bg=P["bg"])
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_styles()
        self._build_layout()
        self.bind_all("<MouseWheel>", self._on_wheel)
        self.bind("<Return>", lambda _e: self._open_selected_site())
        self.refresh()
        self._schedule_probe()
        self.after(POLL_MS, self._poll)

        if silent:
            self.withdraw()  # no window, no tray: only the autostart process itself

    # ----- styling -------------------------------------------------------
    def _build_styles(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(".", background=P["bg"], foreground=P["text"], font=FONT)
        style.configure("TFrame", background=P["bg"])
        style.configure("Side.TFrame", background=P["side"])
        style.configure("TLabel", background=P["bg"], foreground=P["text"], font=FONT)
        style.configure("Title.TLabel", font=FONT_TITLE, background=P["bg"], foreground=P["primary"])
        style.configure("Section.TLabel", background=P["side"], foreground=P["muted"], font=FONT_SMALL)
        style.configure("TCheckbutton", background=P["side"], foreground=P["text"], font=FONT)
        style.map("TCheckbutton", background=[("active", P["side"])])
        style.configure("TEntry", fieldbackground=P["card"], foreground=P["text"], bordercolor=P["border"],
                        lightcolor=P["border"], darkcolor=P["border"], padding=8, font=FONT)
        style.map("TEntry", bordercolor=[("focus", P["primary"])], lightcolor=[("focus", P["primary"])])

    # ----- layout --------------------------------------------------------
    def _build_layout(self) -> None:
        header = ttk.Frame(self, padding=(24, 18, 24, 8))
        header.pack(fill="x")
        ttk.Label(header, text="תוכן דמה", style="Title.TLabel").pack(side="right")
        chips = ttk.Frame(header)
        chips.pack(side="left")
        self.chip_service = Pill(chips, command=self.toggle_service)
        self.chip_service.pack(side="left", padx=(0, 8))
        self.chip_ca = Pill(chips, command=self.toggle_ca)
        self.chip_ca.pack(side="left", padx=(0, 8))
        self.chip_net = Pill(chips)
        self.chip_net.pack(side="left")

        body = ttk.Frame(self, padding=(24, 4, 24, 12))
        body.pack(fill="both", expand=True)

        side_wrap = ttk.Frame(body)
        side_wrap.pack(side="right", fill="y", padx=(16, 0))
        self.side_canvas = tk.Canvas(side_wrap, width=280, highlightthickness=0, bg=P["side"], bd=0)
        self.side_scroll = RoundScrollbar(side_wrap, command=self.side_canvas.yview, bg=P["side"])
        self.side_canvas.configure(yscrollcommand=self.side_scroll.set)
        self.side_canvas.pack(side="left", fill="y")
        self.side_scroll.pack(side="right", fill="y")

        self.side = ttk.Frame(self.side_canvas, style="Side.TFrame", padding=16)
        self._side_window = self.side_canvas.create_window((0, 0), window=self.side, anchor="nw")
        self.side.bind("<Configure>", self._on_side_configure)
        self.side_canvas.bind("<Configure>", self._on_canvas_configure)

        self._section("דומיינים")
        self._btn("הוסף דומיין", self.add_domain, "always")
        self._btn("ערוך דומיין", self.edit_domain, "one")
        self._btn("הפעל / כבה", self.toggle_domain, "sel")
        self._btn("הסר דומיין", self.remove_domain, "sel")

        self._section("בחירה")
        self._btn("בחר הכול", self.select_all, "always")
        self._btn("הפוך בחירה", self.invert_selection, "always")

        self._section("תוכן")
        self._btn("החזר לתוכן ברירת מחדל", self.reset_domain_content, "sel")
        self._btn("בחר דף ברירת מחדל", self.set_default, "always")
        self._btn("הצג דף ברירת מחדל", self.preview_default, "always")

        self._section("רשימה")
        self._btn("ייצוא רשימה", self.export_list, "always")
        self._btn("ייבוא רשימה", self.import_list, "always")

        self._section("היסטוריה")
        self._btn("היסטוריית בקשות", self.show_history, "always")

        self._section("הגדרות")
        self.banner_var = tk.BooleanVar(value=self.svc.registry.show_banner)
        ttk.Checkbutton(self.side, text="הצג באנר 'תוכן דמה'", variable=self.banner_var,
                        command=self._toggle_banner).pack(anchor="e", pady=(4, 6), fill="x")
        self.autostart_var = tk.BooleanVar(value=autostart.is_enabled())
        ttk.Checkbutton(self.side, text="הפעל אוטומטית עם Windows", variable=self.autostart_var,
                        command=self._toggle_autostart).pack(anchor="e", pady=(0, 6), fill="x")
        self.test_var = tk.BooleanVar(value=False)
        bypass = ttk.Checkbutton(self.side, text="עקיפת בדיקת אינטרנט", variable=self.test_var,
                                 command=self._toggle_test_mode)
        bypass.pack(anchor="e", pady=(0, 6), fill="x")
        self._rules.append((bypass, "always"))
        self._btn("מזעור למגש המערכת", self.minimize_to_tray, "always", pady_top=6)
        self._btn("ניקוי מלא", self.purge, "idle", variant="danger", pady_top=12)

        main = ttk.Frame(body)
        main.pack(side="left", fill="both", expand=True)

        search_row = ttk.Frame(main)
        search_row.pack(fill="x", pady=(0, 12))
        self.search_var = tk.StringVar()
        clear = RoundButton(search_row, "✕", self._clear_search, bg=P["bg"], height=40, radius=12)
        clear.configure(width=44)
        clear.pack(side="left", padx=(8, 0))
        self.search_entry = ttk.Entry(search_row, textvariable=self.search_var, justify="right", font=FONT)
        self.search_entry.pack(side="left", fill="x", expand=True, ipady=4)

        self.table = DomainTable(main, on_select=self._on_select, on_open_site=self._open_site,
                                 on_open_folder=self._open_folder, on_sort=self._sort_by, bg=P["card"])
        self.table.pack(side="left", fill="both", expand=True)
        self.tree_scroll = RoundScrollbar(main, command=self.table.canvas.yview, bg=P["bg"])
        self.table.canvas.configure(yscrollcommand=self.tree_scroll.set)
        self.table.canvas.bind("<Configure>", lambda _e: self._update_tree_scrollbar(), add="+")

        self._empty = tk.Label(main, bg=P["card"], fg=P["muted"], font=FONT, justify="center")
        self.search_var.trace_add("write", lambda *_: self.refresh())

        self.footer = tk.Label(self, text="", bg=P["bg"], fg=P["muted"], font=FONT_SMALL, anchor="e")
        self.footer.pack(fill="x", padx=24, pady=(0, 10))

    def _section(self, title: str) -> None:
        ttk.Label(self.side, text=title, style="Section.TLabel").pack(anchor="e", pady=(14, 4))

    def _btn(self, text, command, kind, variant="default", pady_top=0) -> RoundButton:
        btn = RoundButton(self.side, text, command, variant=variant, bg=P["side"], height=44, radius=16)
        btn.pack(fill="x", pady=(pady_top, 6))
        self._rules.append((btn, kind))
        return btn

    # ----- scrolling -----------------------------------------------------
    def _on_side_configure(self, _event) -> None:
        self.side_canvas.configure(scrollregion=self.side_canvas.bbox("all"))
        self._update_side_scrollbar()

    def _on_canvas_configure(self, event) -> None:
        self.side_canvas.itemconfigure(self._side_window, width=event.width)
        self._update_side_scrollbar()

    def _update_side_scrollbar(self) -> None:
        needs = self.side.winfo_reqheight() > self.side_canvas.winfo_height()
        if needs and not self._side_scrollbar_shown:
            self.side_scroll.pack(side="right", fill="y")
            self._side_scrollbar_shown = True
        elif not needs and self._side_scrollbar_shown:
            self.side_scroll.pack_forget()
            self._side_scrollbar_shown = False

    def _update_tree_scrollbar(self) -> None:
        visible = self.table.canvas.winfo_height()
        needs = self._row_count > 0 and self._row_count * ROW_STEP > visible
        if needs and not self._tree_scroll_shown:
            self.tree_scroll.pack(side="right", fill="y", before=self.table)
            self._tree_scroll_shown = True
        elif not needs and self._tree_scroll_shown:
            self.tree_scroll.pack_forget()
            self._tree_scroll_shown = False

    def _scroll_target(self, event):
        """The scrollable panel under the pointer: walk up from the widget to a known canvas."""
        try:
            widget = self.winfo_containing(event.x_root, event.y_root)
        except (KeyError, tk.TclError):
            widget = None
        if widget is None:
            widget = getattr(event, "widget", None)
        while widget is not None:
            if widget is self.side_canvas:
                return self.side_canvas
            if widget is self.table.canvas:
                return self.table.canvas
            widget = getattr(widget, "master", None)
        return None

    def _on_wheel(self, event) -> None:
        """Smooth scrolling like Windows: each notch or touchpad movement moves by pixels."""
        target = self._scroll_target(event)
        if target is None:
            return
        try:
            bbox = target.bbox("all")
            if not bbox:
                return
            content = bbox[3] - bbox[1]
            view = target.winfo_height()
            if content <= view or content <= 0:
                return
            step = -event.delta / 120 * WHEEL_PIXELS
            first = target.yview()[0]
            highest = max(0.0, 1.0 - view / content)
            target.yview_moveto(min(max(first + step / content, 0.0), highest))
        except tk.TclError:
            return

    # ----- state ---------------------------------------------------------
    def _update_buttons(self) -> None:
        running = self.svc.running
        count = len(self._sel)
        for widget, kind in self._rules:
            if kind == "sel":
                enabled = count >= 1
            elif kind == "one":
                enabled = count == 1
            elif kind == "idle":
                enabled = not running
            else:  # "always"
                enabled = True
            widget.state(["!disabled"] if enabled else ["disabled"])

    def _ca_installed(self) -> bool | None:
        """None while the check runs in the background, so the window never waits for certutil."""
        if self._ca_cache is None:
            self._request_ca_check()
        return self._ca_cache

    def _request_ca_check(self) -> None:
        if self._ca_pending:
            return
        self._ca_pending = True
        threading.Thread(target=lambda: self._ca_queue.put(self.svc.certs.is_installed()),
                         daemon=True).start()

    def _visible_entries(self):
        query = self.search_var.get().strip().lower()
        keys = {
            "domain": lambda e: e.domain,
            "state": lambda e: (0 if e.enabled else 1, e.domain),
            "content": lambda e: (e.source_path or e.content_file or "", e.domain),
        }
        entries = []
        for e in self.svc.registry.all():
            name = Path(e.source_path).name if e.source_path else (e.content_file or "ברירת מחדל")
            if query and query not in e.domain and query not in name.lower():
                continue
            entries.append(e)
        return sorted(entries, key=keys[self._sort_col], reverse=self._sort_rev)

    def _row_data(self, entry) -> RowData:
        if not entry.enabled:
            state_text, state_color = "כבוי", P["muted"]
        elif self.svc.registry.hostname_for(entry) is None:
            state_text, state_color = "לא ניתן להפעיל", P["danger"]
        else:
            state_text, state_color = "פעיל", P["success"]
        if entry.source_path:
            content = Path(entry.source_path).name
        else:
            content = entry.content_file or "ברירת מחדל"
        return RowData(domain=entry.domain, valid=entry.valid, state_text=state_text,
                       state_color=state_color, content_text=_short(content))

    def refresh(self) -> None:
        running = self.svc.running
        self.chip_service.set("השירות: פועל" if running else "השירות: כבוי",
                              P["success"] if running else P["danger"])
        installed = self._ca_installed()
        if installed is None:
            self.chip_ca.set("CA: בודק...", P["muted"])
        else:
            self.chip_ca.set("CA: מותקן" if installed else "CA: לא מותקן",
                             P["success"] if installed else P["danger"])
        if self.net_state == NetState.UNKNOWN:
            self.chip_net.set("אינטרנט: בודק...", P["muted"])
        elif self.net_state == NetState.ONLINE:
            self.chip_net.set("אינטרנט אמיתי: זוהה", P["danger"])
        else:
            self.chip_net.set("אינטרנט אמיתי: לא זוהה", P["muted"])

        entries = self._visible_entries()
        rows = [self._row_data(e) for e in entries]
        self._row_count = len(rows)
        visible = {e.domain for e in entries}
        self._sel = {d for d in self._sel if d in visible}
        self.table.set_rows(rows, self._sel)
        self.table.set_headings(self._heading_texts())
        self._update_empty_state(len(rows))
        self._update_tree_scrollbar()
        self._update_buttons()
        self._update_footer()

    def _heading_texts(self) -> dict[str, str]:
        texts = {}
        for col, label in self._heading_labels.items():
            arrow = ""
            if col == self._sort_col:
                arrow = "  ▼" if self._sort_rev else "  ▲"
            texts[col] = label + arrow if label else ""
        return texts

    def _update_empty_state(self, count: int) -> None:
        if count:
            self._empty.place_forget()
            return
        if self.search_var.get().strip():
            text = "לא נמצאו דומיינים שתואמים לחיפוש."
        else:
            text = "אין דומיינים עדיין.\nלחץ על 'הוסף דומיין' כדי להתחיל."
        self._empty.configure(text=text)
        self._empty.place(relx=0.5, rely=0.45, anchor="center")

    def _update_footer(self) -> None:
        if self.test_mode:
            text = ""
        elif self.real_internet and not self.svc.running:
            text = "מחובר לאינטרנט אמיתי, לכן ההפעלה חסומה. לעקיפה סמנו באפשרות עקיפת בדיקת אינטרנט."
        else:
            text = ""
        self.footer.configure(text=text, fg="#b45309" if text else P["muted"])

    def _targets(self) -> list[str]:
        """Selected domains in the order they are shown."""
        return [d for d in self.table.order() if d in self._sel]

    def _single(self) -> str | None:
        targets = self._targets()
        return targets[0] if len(targets) == 1 else None

    def _on_select(self, domain: str, ctrl: bool, shift: bool) -> None:
        order = self.table.order()
        if shift and self._anchor in order and domain in order:
            lo, hi = sorted((order.index(self._anchor), order.index(domain)))
            block = set(order[lo:hi + 1])
            self._sel = (self._sel | block) if ctrl else block
        elif ctrl:
            self._sel = set(self._sel)
            self._sel ^= {domain}
            self._anchor = domain
        else:
            self._sel = {domain}
            self._anchor = domain
        self.table.set_selected(self._sel)
        self._update_buttons()

    def select_all(self) -> None:
        self._sel = set(self.table.order())
        self.table.set_selected(self._sel)
        self._update_buttons()

    def invert_selection(self) -> None:
        self._sel = set(self.table.order()) - self._sel
        self.table.set_selected(self._sel)
        self._update_buttons()

    def _show_error(self, exc: Exception) -> None:
        messagebox.showerror("שגיאה", str(exc))

    def _clear_search(self) -> None:
        self.search_var.set("")
        self.search_entry.focus_set()

    def _sort_by(self, col: str) -> None:
        if self._sort_col == col:
            self._sort_rev = not self._sort_rev
        else:
            self._sort_col, self._sort_rev = col, False
        self.refresh()

    def _changed(self) -> None:
        """Called after every change to the list. Applies it to the running service at once."""
        if self.svc.running:
            try:
                if self.svc.reapply() == "stopped":
                    messagebox.showinfo("השירות נעצר", "לא נותרו דומיינים פעילים שניתן להפעיל, ולכן השירות נעצר.")
            except (OSError, ServiceError) as exc:
                self._show_error(exc)
        self.refresh()

    # ----- opening sites and folders -------------------------------------
    def _open_selected_site(self) -> None:
        single = self._single()
        if single:
            self._open_site(single)

    def _open_site(self, domain: str) -> None:
        entry = self.svc.registry.get(domain)
        if entry is None:
            return
        hostname = self.svc.registry.hostname_for(entry)
        if hostname is None:
            messagebox.showinfo("לא ניתן לפתוח", f"{domain} אינו ניתן לתרגום לשם מערכת, ולכן לא ניתן לפתוח אותו.")
            return
        if not self.svc.running:
            messagebox.showinfo("השירות כבוי", "הפעל את השירות כדי שהאתר ייפתח עם תוכן הדמה.")
            return
        webbrowser.open(f"https://{hostname}")

    def _open_folder(self, domain: str) -> None:
        """Open Explorer with the file selected: the original file if it still exists."""
        entry = self.svc.registry.get(domain)
        if entry is None:
            return
        target = None
        if entry.source_path and Path(entry.source_path).is_file():
            target = Path(entry.source_path)
        elif entry.content_file and (self.svc.registry.content_dir / entry.content_file).is_file():
            target = self.svc.registry.content_dir / entry.content_file
        if target is None:
            messagebox.showinfo("אין קובץ", f"לדומיין {domain} אין קובץ מוגדר.")
            return
        try:
            subprocess.Popen(f'explorer /select,"{target}"')
        except OSError as exc:
            self._show_error(exc)

    # ----- domain actions ------------------------------------------------
    def add_domain(self) -> None:
        dialog = AddDomainDialog(self)
        name = dialog.result
        if not name:
            return
        try:
            entry = self.svc.registry.add(name, strict=False)
        except RegistryError as exc:
            self._show_error(exc)
            return
        self._sel = {entry.domain}
        self._anchor = entry.domain
        self._changed()

    def edit_domain(self) -> None:
        domain = self._single()
        if not domain:
            return
        registry = self.svc.registry
        entry = registry.get(domain)
        dialog = EditDomainDialog(self, entry)
        result = dialog.result
        if not result:
            return
        try:
            current = domain
            if result["name"] != domain:
                entry = registry.rename(domain, result["name"])
                current = entry.domain
            registry.set_enabled(current, result["enabled"])
            choice = result["content"]
            if choice and choice[0] == "reset":
                registry.set_content(current, None)
            elif choice and choice[0] == "set":
                registry.set_content(current, choice[1])
        except RegistryError as exc:
            self._show_error(exc)
        self._sel = {registry.get(result["name"]).domain} if registry.get(result["name"]) else set()
        self._changed()

    def toggle_domain(self) -> None:
        targets = self._targets()
        if not targets:
            return
        registry = self.svc.registry
        enable = any(not registry.get(d).enabled for d in targets)
        for domain in targets:
            registry.set_enabled(domain, enable)
        self._changed()

    def reset_domain_content(self) -> None:
        targets = self._targets()
        if not targets:
            return
        for domain in targets:
            self.svc.registry.set_content(domain, None)
        self._changed()

    def remove_domain(self) -> None:
        targets = self._targets()
        if not targets:
            return
        if len(targets) == 1:
            question = f"להסיר את {targets[0]} מהרשימה?"
        else:
            question = f"להסיר {len(targets)} דומיינים מהרשימה?"
        if not messagebox.askyesno("הסרת דומיינים", question):
            return
        for domain in targets:
            self.svc.registry.remove(domain)
        self._sel = set()
        self._changed()

    def set_default(self) -> None:
        path = filedialog.askopenfilename(
            title="בחר דף ברירת מחדל",
            filetypes=[("קבצים נתמכים", FILE_PATTERNS), ("כל הקבצים", "*.*")],
        )
        if path:
            try:
                self.svc.registry.set_default(Path(path))
            except RegistryError as exc:
                self._show_error(exc)
        self.refresh()

    def preview_default(self) -> None:
        """Show the default page as a dummy domain would show it. Non-HTML files open directly."""
        registry = self.svc.registry
        source = registry.default_path()
        if source is not None and not registry.default_content_type().startswith("text/html"):
            webbrowser.open(source.as_uri())
            return
        body = source.read_bytes() if source else EMPTY_PAGE
        html = inject(body, "text/html; charset=utf-8", enabled=registry.show_banner)
        target = self.svc.data_dir / "preview.html"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(html)
        webbrowser.open(target.as_uri())

    def _toggle_banner(self) -> None:
        self.svc.registry.set_show_banner(bool(self.banner_var.get()))

    def _toggle_autostart(self) -> None:
        try:
            if self.autostart_var.get():
                autostart.enable()
            else:
                autostart.disable()
        except OSError as exc:
            self._show_error(exc)
        self.autostart_var.set(autostart.is_enabled())

    # ----- export / import -----------------------------------------------
    def export_list(self) -> None:
        path = filedialog.asksaveasfilename(
            title="ייצוא רשימת אתרים", defaultextension=".json",
            initialfile="dummysite-list.json", filetypes=[("רשימת אתרים", "*.json")],
        )
        if not path:
            return
        try:
            data = self.svc.registry.export_data()
            Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            messagebox.showinfo("ייצוא", f"נשמרו {len(data['domains'])} אתרים.")
        except OSError as exc:
            self._show_error(exc)

    def import_list(self) -> None:
        path = filedialog.askopenfilename(title="ייבוא רשימת אתרים", filetypes=[("רשימת אתרים", "*.json")])
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            added, updated, problems = self.svc.registry.import_data(data)
        except (OSError, ValueError, AttributeError) as exc:
            self._show_error(exc)
            return
        summary = f"נוספו {added} אתרים, עודכנו {updated} אתרים."
        if problems:
            messagebox.showwarning("ייבוא", summary + "\n\nהערות:\n" + "\n".join(problems[:8]))
        else:
            messagebox.showinfo("ייבוא", summary)
        self._changed()

    # ----- service and CA ------------------------------------------------
    def toggle_service(self) -> None:
        if self.svc.running:
            self.stop_service()
        else:
            self.start_service()

    def start_service(self) -> None:
        if not is_admin():
            self._ask_admin("השירות צריך הרשאות מנהל כדי לשנות את קובץ ה-hosts ולהאזין לפורטים 80 ו-443.")
            return
        self._offer_ca_on_first_start()
        decision = can_start(
            is_admin=True,
            real_internet=self.real_internet,
            test_mode=self.test_mode,
            has_enabled_domains=bool(self.svc.registry.enabled_hostnames()),
            internet_checked=self.net_state != NetState.UNKNOWN,
        )
        if not decision.allowed:
            messagebox.showwarning("לא ניתן להפעיל", decision.reason)
            return
        try:
            self.svc.start()
        except (ServiceError, OSError) as exc:
            self._show_error(exc)
        else:
            if self.svc.skipped_domains:
                messagebox.showwarning(
                    "דומיינים שלא ניתנים להפעלה",
                    "השירות הופעל, אך הדומיינים הבאים אינם ניתנים לתרגום לשם מערכת ולכן לא הופעלו:\n"
                    + "\n".join(self.svc.skipped_domains),
                )
        self.refresh()

    def _offer_ca_on_first_start(self) -> None:
        """Explain the local certificate once, the first time the service is started without it."""
        registry = self.svc.registry
        if self._ca_cache is not False or registry.get_setting(CA_PROMPT_KEY, False):
            return
        registry.set_setting(CA_PROMPT_KEY, True)
        if messagebox.askyesno("התקנת תעודה מקומית", CA_EXPLANATION):
            self.install_ca()

    def stop_service(self) -> None:
        self.svc.stop()
        self.refresh()

    def _ask_admin(self, reason: str) -> None:
        win = tk.Toplevel(self)
        win.title("נדרשות הרשאות מנהל")
        win.configure(bg=P["card"])
        win.transient(self)
        win.resizable(False, False)
        ttk.Label(win, text=reason, wraplength=420, justify="right",
                  background=P["card"]).pack(padx=24, pady=(22, 14))
        row = ttk.Frame(win, style="Side.TFrame")
        row.pack(pady=(0, 20))
        RoundButton(row, "הפעל כמנהל", lambda: self._relaunch(win), variant="primary",
                    bg=P["card"], height=40).pack(side="right", padx=6, ipadx=14)
        RoundButton(row, "ביטול", win.destroy, bg=P["card"], height=40).pack(side="right", padx=6, ipadx=14)
        win.grab_set()

    def _relaunch(self, dialog: tk.Toplevel) -> None:
        if relaunch_as_admin():
            dialog.destroy()
            self._on_close()
        else:
            messagebox.showerror(
                "לא ניתן להפעיל כמנהל",
                "אישור ההרשאות בוטל או נכשל. החלון הנוכחי נשאר פתוח.",
                parent=dialog,
            )

    def toggle_ca(self) -> None:
        installed = self._ca_installed()
        if installed is None:
            return  # still checking; try again in a moment
        if installed:
            if messagebox.askyesno("הסרת CA", "להסיר את התעודה המקומית מחנות התעודות?"):
                self.uninstall_ca()
        else:
            self.install_ca()

    def install_ca(self) -> None:
        try:
            self._ca_cache = None
            self.svc.certs.ensure_ca()
            self.svc.certs.install_ca()
            messagebox.showinfo("CA", "ה-CA הותקן. אם הופיע חלון אזהרה של Windows, אשר אותו.")
        except Exception as exc:  # noqa: BLE001 - show any failure to the user
            self._show_error(exc)
        self.refresh()

    def uninstall_ca(self) -> None:
        try:
            self._ca_cache = None
            self.svc.certs.uninstall_ca()
        except Exception as exc:  # noqa: BLE001
            self._show_error(exc)
        self.refresh()

    def purge(self) -> None:
        if not messagebox.askyesno(
            "ניקוי מלא",
            "הפעולה תעצור את השירות, תחזיר את קובץ ה-hosts, תסיר את ה-CA, ותמחק את התעודות וההיסטוריה.\n"
            "הרשימה והתוכן של הדומיינים יישמרו. להמשיך?",
        ):
            return
        try:
            self._ca_cache = None
            self.svc.purge()
            messagebox.showinfo("ניקוי מלא", "כל השינויים הוסרו.")
        except Exception as exc:  # noqa: BLE001
            self._show_error(exc)
        self.refresh()

    # ----- history -------------------------------------------------------
    HISTORY_COLUMNS = (
        ("time", "זמן", 150), ("domain", "דומיין", 170), ("path", "נתיב", 120),
        ("scheme", "פרוטוקול", 80), ("status", "קוד", 60), ("result", "תוצאה", 140),
        ("source", "מקור התוכן", 300),
    )
    HISTORY_DETAILS = (
        ("time", "זמן"), ("domain", "דומיין"), ("path", "נתיב"), ("scheme", "פרוטוקול"),
        ("status", "קוד תגובה"), ("result", "תוצאה"), ("content_file", "קובץ שנשלח"),
        ("source", "מקור התוכן המקורי"), ("content_type", "סוג תוכן"), ("banner", "באנר"),
        ("location", "הפניה"), ("client", "כתובת מקור"), ("user_agent", "דפדפן"),
    )

    def show_history(self) -> None:
        win = tk.Toplevel(self)
        win.title("היסטוריית בקשות")
        win.geometry("1100x560")
        win.configure(bg=P["bg"])
        ids = [c[0] for c in self.HISTORY_COLUMNS]
        table = ttk.Treeview(win, columns=ids, show="headings")
        for col, text, width in self.HISTORY_COLUMNS:
            table.heading(col, text=text, anchor="e")
            table.column(col, width=width, anchor="e", stretch=True)
        table.pack(fill="both", expand=True, padx=14, pady=14)
        records = self.svc.log.recent(500)
        for entry in records:
            values = [entry.get(col, "") for col in ids]
            table.insert("", "end", values=[str(v) for v in values])

        def details(_event=None):
            selection = table.selection()
            if not selection:
                return
            index = table.index(selection[0])
            if index >= len(records):
                return
            record = records[index]
            lines = [f"{label}: {record.get(key, '')}" for key, label in self.HISTORY_DETAILS]
            messagebox.showinfo("פרטי בקשה", "\n".join(lines), parent=win)

        table.bind("<Double-1>", details)

        def clear():
            self.svc.log.clear()
            table.delete(*table.get_children())

        RoundButton(win, "מחק היסטוריה", clear, variant="danger", bg=P["bg"], height=40).pack(
            pady=(0, 14), ipadx=20)

    # ----- bypass option and auto-stop -----------------------------------
    def _toggle_test_mode(self) -> None:
        self.test_mode = bool(self.test_var.get())
        self.refresh()

    def _visible(self) -> bool:
        return self.state() != "withdrawn"

    def _schedule_probe(self) -> None:
        """Start one connectivity check at a time, then check the auto-stop rule."""
        if not self._probe_busy:
            self._probe_busy = True
            threading.Thread(target=self._probe_worker, daemon=True).start()
        self._check_auto_stop()
        self.after(CHECK_INTERVAL_MS, self._schedule_probe)

    def _probe_worker(self) -> None:
        self._probe_queue.put(internet_reachable())

    def _receive_probe(self) -> None:
        """Called from the regular poll, so a result shows up within a fraction of a second."""
        try:
            while True:
                online = self._probe_queue.get_nowait()
                self._probe_busy = False
                self.net_state = NetState.ONLINE if online else NetState.OFFLINE
                self.real_internet = online
                self._check_auto_stop()
        except queue.Empty:
            pass

    def _check_auto_stop(self) -> None:
        if must_auto_stop(running=self.svc.running, real_internet=self.real_internet,
                          test_mode=self.test_mode):
            self.svc.stop()
            if self._visible():
                messagebox.showwarning(
                    "השירות נעצר",
                    "זוהה חיבור אינטרנט אמיתי, והשירות נעצר אוטומטית כדי לא לשבש את הגלישה.",
                )
        self.refresh()

    # ----- tray, window, and background messages -------------------------
    def minimize_to_tray(self) -> None:
        if not TrayIcon.available():
            messagebox.showinfo(
                "מגש המערכת",
                "כדי למזער למגש צריך להתקין פעם אחת:\n\npython -m pip install pystray pillow",
            )
            return
        self._tray.start()
        self.withdraw()

    def _show_window(self) -> None:
        self._tray.stop()
        self.deiconify()
        self.lift()
        self.focus_force()

    def _poll(self) -> None:
        if self._singleton is not None and self._singleton.show_requested():
            self._show_window()
        self._receive_probe()
        try:
            while True:
                message = self._tray_queue.get_nowait()
                if message in ("show", "toggle"):
                    self._show_window()
                    if message == "toggle":
                        self.toggle_service()
                elif message == "quit":
                    self._on_close()
                    return
        except queue.Empty:
            pass
        try:
            self._ca_cache = self._ca_queue.get_nowait()
            self._ca_pending = False
            self.refresh()
        except queue.Empty:
            pass
        self.after(POLL_MS, self._poll)

    def _on_close(self) -> None:
        self._tray.stop()
        if self.svc.running:
            self.svc.stop()
        self.destroy()
        if self._singleton is not None:
            self._singleton.close()


def main() -> None:
    silent = "--silent" in sys.argv
    singleton = Singleton()
    if not singleton.is_first:
        if not silent:
            singleton.ask_existing_to_show()  # the running copy shows its window
        return
    App(Service(data_dir=default_data_dir()), silent=silent, singleton=singleton).mainloop()


if __name__ == "__main__":
    main()
