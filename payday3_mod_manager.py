"""Desktop manager for local PAYDAY 3 mod packages and shared-session checks."""

from __future__ import annotations

import json
import os
import re
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from datetime import datetime, timezone
from tkinter import BOTH, END, LEFT, RIGHT, VERTICAL, X, BooleanVar, Canvas, PhotoImage, StringVar, Tk, Toplevel, filedialog, messagebox, ttk
from typing import Any, Callable

from mod_core import APP_DIR, SAFE, Mod, apply_profile, build_manifest, deployment_matches, import_package_archive, scan_library

STATE_FILE = APP_DIR / "state.json"
TRUSTED_SOURCES = {
    "ModWorkshop": "https://modworkshop.net/g/payday-3",
    "Nexus Mods": "https://www.nexusmods.com/games/payday3/mods",
    "Moolah docs": "https://moolah.dev/docs/",
}


class Tooltip:
    """Small delayed tooltip for controls whose effect is not obvious."""

    def __init__(self, widget: Any, text: str) -> None:
        self.widget, self.text = widget, text
        self.window: Toplevel | None = None
        self.job: str | None = None
        widget.bind("<Enter>", self.schedule, add=True)
        widget.bind("<Leave>", self.hide, add=True)
        widget.bind("<ButtonPress>", self.hide, add=True)

    def schedule(self, _event: Any = None) -> None:
        self.job = self.widget.after(550, self.show)

    def show(self) -> None:
        self.job = None
        if self.window or not self.widget.winfo_viewable():
            return
        self.window = Toplevel(self.widget)
        self.window.wm_overrideredirect(True)
        self.window.wm_attributes("-topmost", True)
        x = self.widget.winfo_rootx() + 8
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        self.window.wm_geometry(f"+{x}+{y}")
        label = ttk.Label(self.window, text=self.text, style="Tooltip.TLabel", padding=(9, 6), wraplength=300)
        label.pack()

    def hide(self, _event: Any = None) -> None:
        if self.job:
            self.widget.after_cancel(self.job)
            self.job = None
        if self.window:
            self.window.destroy()
            self.window = None


class ActionButton(Canvas):
    """A compact rounded button with an animated hover and press response."""

    PALETTES = {
        "primary": ("#45D9A8", "#70E8C0", "#072118"),
        "secondary": ("#263750", "#344A68", "#F4F7FB"),
        "warning": ("#6B4B1B", "#876225", "#FFE2A9"),
    }

    def __init__(self, master: Any, text: str, command: Callable[[], None], kind: str = "secondary", background: str = "#182130", width: int | None = None) -> None:
        self.text, self.command, self.kind = text, command, kind
        self.base, self.hover_color, self.foreground = self.PALETTES[kind]
        self.hover = 0.0
        self.target_hover = 0.0
        self.pressed = False
        self.animation: str | None = None
        width = width or max(94, len(text) * 7 + 30)
        super().__init__(master, width=width, height=34, background=background, highlightthickness=0, bd=0, cursor="hand2", takefocus=True)
        self.bind("<Configure>", lambda _event: self.draw())
        self.bind("<Enter>", self.enter)
        self.bind("<Leave>", self.leave)
        self.bind("<ButtonPress-1>", self.press)
        self.bind("<ButtonRelease-1>", self.release)
        self.bind("<Return>", lambda _event: self.invoke())
        self.bind("<space>", lambda _event: self.invoke())
        self.draw()

    @staticmethod
    def mix(first: str, second: str, amount: float) -> str:
        a = tuple(int(first[index:index + 2], 16) for index in (1, 3, 5))
        b = tuple(int(second[index:index + 2], 16) for index in (1, 3, 5))
        return "#" + "".join(f"{round(left + (right - left) * amount):02x}" for left, right in zip(a, b))

    def rounded_box(self, x1: int, y1: int, x2: int, y2: int, radius: int, **kwargs: Any) -> None:
        points = [x1 + radius, y1, x2 - radius, y1, x2, y1, x2, y1 + radius, x2, y2 - radius, x2, y2, x2 - radius, y2, x1 + radius, y2, x1, y2, x1, y2 - radius, x1, y1 + radius, x1, y1]
        self.create_polygon(points, smooth=True, splinesteps=18, **kwargs)

    def draw(self) -> None:
        self.delete("all")
        width, height = max(self.winfo_width(), 1), max(self.winfo_height(), 1)
        offset = 2 if self.pressed else 0
        color = self.mix(self.base, self.hover_color, self.hover)
        self.rounded_box(1, 1 + offset, width - 1, height - 2 + offset, 8, fill=color, outline=self.mix(color, "#FFFFFF", 0.15), width=1)
        self.create_text(width / 2, height / 2 + offset, text=self.text, fill=self.foreground, font=("Segoe UI Semibold", 9))

    def transition(self) -> None:
        distance = self.target_hover - self.hover
        if abs(distance) < 0.03:
            self.hover = self.target_hover
            self.animation = None
        else:
            self.hover += distance * 0.24
            self.animation = self.after(16, self.transition)
        self.draw()

    def animate(self, target: float) -> None:
        self.target_hover = target
        if self.animation is None:
            self.transition()

    def enter(self, _event: Any = None) -> None:
        self.animate(1.0)

    def leave(self, _event: Any = None) -> None:
        self.pressed = False
        self.animate(0.0)

    def press(self, _event: Any = None) -> None:
        self.focus_set()
        self.pressed = True
        self.draw()

    def release(self, event: Any) -> None:
        was_pressed = self.pressed
        self.pressed = False
        self.draw()
        if was_pressed and 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height():
            self.invoke()

    def invoke(self) -> None:
        self.command()


class Manager(ttk.Frame):
    def __init__(self, root: Tk) -> None:
        super().__init__(root, padding=16)
        self.root = root
        self.state = self.load_state()
        self.mods: dict[str, Mod] = {}
        self.enabled: dict[str, BooleanVar] = {}
        self.library_var = StringVar(value=self.state.get("library_folder", ""))
        self.game_var = StringVar(value=self.state.get("game_folder", ""))
        self.relay_var = StringVar(value=self.state.get("relay_url", "http://127.0.0.1:8787"))
        self.player_var = StringVar(value=self.state.get("player_name", socket.gethostname()[:32]))
        self.profile_var = StringVar(value=self.state.get("active_profile", "Default"))
        self.code_var = StringVar()
        self.filter_var = StringVar()
        self.summary_var = StringVar(value="No packages scanned")
        self.activity_var = StringVar(value="IDLE")
        self.detail_name_var = StringVar(value="Select a package")
        self.detail_meta_var = StringVar(value="Author, scope, and source details appear here.")
        self.detail_scope_var = StringVar(value="")
        self.detail_description_var = StringVar(value="Import a reviewed package to see its icon, description, author, and source link.")
        self.icon_cache: dict[tuple[str, int], PhotoImage] = {}
        self.placeholder_icons: dict[int, PhotoImage] = {}
        self.status_var = StringVar(value="Choose a local package library, then scan it.")
        self.host_token = ""
        self.active_code = ""
        self._requested_game_location = False
        self._build()
        if self.library_var.get() and Path(self.library_var.get()).is_dir():
            self.scan_library()
        self.root.after(150, self.initialize_paths)

    def load_state(self) -> dict[str, Any]:
        try:
            value = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                value.setdefault("profiles", {"Default": []})
                value.setdefault("player_tokens", {})
                return value
        except (OSError, json.JSONDecodeError):
            pass
        return {"profiles": {"Default": []}, "player_tokens": {}, "active_profile": "Default"}

    def save_state(self) -> None:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        self.state.update({"library_folder": self.library_var.get(), "game_folder": self.game_var.get(), "relay_url": self.relay_var.get().rstrip("/"), "player_name": self.player_var.get().strip(), "active_profile": self.profile_var.get()})
        self.state.setdefault("profiles", {})[self.profile_var.get()] = self.selected_ids()
        temporary = STATE_FILE.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
        temporary.replace(STATE_FILE)

    def _build(self) -> None:
        self.root.title("PAYDAY 3 Mod Manager")
        self.root.geometry("1120x780")
        self.root.minsize(960, 680)
        self._configure_theme()
        self.pack(fill=BOTH, expand=True)
        header = ttk.Frame(self, style="Header.TFrame", padding=(20, 10))
        header.pack(fill=X, pady=(0, 12))
        title = ttk.Frame(header, style="Header.TFrame")
        title.pack(side=LEFT, fill=X, expand=True)
        ttk.Label(title, text="PAYDAY 3", style="Eyebrow.TLabel").pack(anchor="w")
        ttk.Label(title, text="Mod Manager", style="Title.TLabel").pack(anchor="w")
        ttk.Label(title, text="Local profiles, shared manifests, and a clear launch-ready check.", style="HeaderSub.TLabel").pack(anchor="w", pady=(2, 0))
        indicator = ttk.Frame(header, style="HeaderPill.TFrame", padding=(12, 8))
        indicator.pack(side=RIGHT, anchor="n")
        ttk.Label(indicator, text="PROFILE", style="PillLabel.TLabel").pack(anchor="e")
        ttk.Label(indicator, textvariable=self.profile_var, style="PillValue.TLabel").pack(anchor="e")
        self.notebook = ttk.Notebook(self, style="App.TNotebook")
        notebook = self.notebook
        notebook.pack(fill=BOTH, expand=True)
        self.library_tab = ttk.Frame(notebook, style="App.TFrame", padding=16)
        self.online_tab = ttk.Frame(notebook, style="App.TFrame", padding=16)
        notebook.add(self.library_tab, text="  Library & deployment  ")
        notebook.add(self.online_tab, text="  Multiplayer session  ")
        self._build_library()
        self._build_online()
        status = ttk.Frame(self, style="Status.TFrame", padding=(12, 8))
        status.pack(fill=X, pady=(12, 0))
        self.busy_bar = ttk.Progressbar(status, mode="indeterminate", style="Accent.Horizontal.TProgressbar", length=110)
        self.busy_bar.pack(side=LEFT, padx=(0, 10))
        ttk.Label(status, textvariable=self.activity_var, style="StatusTag.TLabel").pack(side=LEFT, padx=(0, 10))
        self.status_label = ttk.Label(status, textvariable=self.status_var, style="Status.TLabel", wraplength=850)
        self.status_label.pack(side=LEFT, fill=X, expand=True)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.bind_all("<Control-r>", lambda _event: self.scan_library() or "break")
        self.root.bind_all("<Control-s>", lambda _event: self.save_profile() or "break")
        self.root.bind_all("<Control-d>", lambda _event: self.detect_game() or "break")
        self.filter_var.trace_add("write", lambda *_args: self.refresh_mods())
        self.code_var.trace_add("write", self.normalize_code)

    def _configure_theme(self) -> None:
        colors = {"bg": "#10151F", "panel": "#182130", "panel_alt": "#202C3D", "header": "#0B1018", "text": "#F4F7FB", "muted": "#AAB7C7", "accent": "#46D7A7", "accent_active": "#6DE6BD", "warning": "#FFC56E", "danger": "#FF7E87", "line": "#2A3850", "selected": "#29445A"}
        self.colors = colors
        self.root.configure(background=colors["bg"])
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", background=colors["bg"], foreground=colors["text"], font=("Segoe UI", 10))
        style.configure("App.TFrame", background=colors["bg"])
        style.configure("Header.TFrame", background=colors["header"])
        style.configure("HeaderPill.TFrame", background=colors["panel_alt"])
        style.configure("TLabel", background=colors["bg"], foreground=colors["text"])
        style.configure("Title.TLabel", background=colors["header"], foreground=colors["text"], font=("Segoe UI Semibold", 22))
        style.configure("Eyebrow.TLabel", background=colors["header"], foreground=colors["accent"], font=("Segoe UI Semibold", 9))
        style.configure("HeaderSub.TLabel", background=colors["header"], foreground=colors["muted"], font=("Segoe UI", 10))
        style.configure("PillLabel.TLabel", background=colors["panel_alt"], foreground=colors["muted"], font=("Segoe UI Semibold", 8))
        style.configure("PillValue.TLabel", background=colors["panel_alt"], foreground=colors["accent"], font=("Segoe UI Semibold", 11))
        style.configure("Card.TLabelframe", background=colors["panel"], foreground=colors["text"], bordercolor=colors["line"], relief="solid")
        style.configure("Card.TLabelframe.Label", background=colors["panel"], foreground=colors["text"], font=("Segoe UI Semibold", 10))
        style.configure("Card.TFrame", background=colors["panel"])
        style.configure("Card.TLabel", background=colors["panel"], foreground=colors["text"])
        style.configure("TEntry", fieldbackground="#0E1520", foreground=colors["text"], bordercolor=colors["line"], insertcolor=colors["text"], padding=7)
        style.configure("TCombobox", fieldbackground="#0E1520", background=colors["panel_alt"], foreground=colors["text"], padding=5)
        style.map("TCombobox", fieldbackground=[("readonly", "#0E1520")], foreground=[("readonly", colors["text"])])
        style.configure("TButton", background=colors["panel_alt"], foreground=colors["text"], borderwidth=0, padding=(10, 7), font=("Segoe UI Semibold", 9))
        style.map("TButton", background=[("active", "#31435A"), ("disabled", colors["panel"])], foreground=[("disabled", "#68758A")])
        style.configure("Accent.TButton", background=colors["accent"], foreground="#072119")
        style.map("Accent.TButton", background=[("active", colors["accent_active"]), ("disabled", "#477C70")], foreground=[("disabled", "#13362B")])
        style.configure("Warning.TButton", background="#5A4321", foreground="#FFE0A4")
        style.map("Warning.TButton", background=[("active", "#74562A")])
        style.configure("Treeview", background="#121A27", fieldbackground="#121A27", foreground=colors["text"], rowheight=31, bordercolor=colors["line"], font=("Segoe UI", 9))
        style.configure("Treeview.Heading", background=colors["panel_alt"], foreground=colors["muted"], borderwidth=0, relief="flat", font=("Segoe UI Semibold", 9), padding=(8, 8))
        style.map("Treeview", background=[("selected", colors["selected"])], foreground=[("selected", colors["text"])])
        style.map("Treeview.Heading", background=[("active", "#2B3A51")])
        style.configure("App.TNotebook", background=colors["bg"], borderwidth=0)
        style.configure("App.TNotebook.Tab", background=colors["panel"], foreground=colors["muted"], padding=(12, 9), font=("Segoe UI Semibold", 10))
        style.map("App.TNotebook.Tab", background=[("selected", colors["panel_alt"]), ("active", "#26364A")], foreground=[("selected", colors["text"]), ("active", colors["text"])])
        style.configure("Status.TFrame", background=colors["panel"])
        style.configure("Status.TLabel", background=colors["panel"], foreground=colors["muted"])
        style.configure("StatusTag.TLabel", background=colors["panel"], foreground=colors["accent"], font=("Segoe UI Semibold", 8))
        style.configure("Accent.Horizontal.TProgressbar", troughcolor=colors["panel_alt"], background=colors["accent"], bordercolor=colors["panel"], lightcolor=colors["accent"], darkcolor=colors["accent"])
        style.configure("ResultNeutral.TLabel", background=colors["panel"], foreground=colors["muted"], font=("Segoe UI Semibold", 12))
        style.configure("ResultMatch.TLabel", background=colors["panel"], foreground=colors["accent"], font=("Segoe UI Semibold", 12))
        style.configure("ResultMismatch.TLabel", background=colors["panel"], foreground=colors["danger"], font=("Segoe UI Semibold", 12))
        style.configure("Summary.TLabel", background=colors["panel"], foreground=colors["muted"], font=("Segoe UI", 9))
        style.configure("DetailTitle.TLabel", background=colors["panel"], foreground=colors["text"], font=("Segoe UI Semibold", 14))
        style.configure("DetailMeta.TLabel", background=colors["panel"], foreground=colors["muted"], font=("Segoe UI", 9))
        style.configure("DetailScope.TLabel", background=colors["panel"], foreground=colors["accent"], font=("Segoe UI Semibold", 9))
        style.configure("Tooltip.TLabel", background="#071019", foreground=colors["text"], font=("Segoe UI", 9))

    def on_close(self) -> None:
        self.save_state()
        self.root.destroy()

    def _path_row(self, parent: ttk.Frame, row: int, label: str, variable: StringVar, command: Callable[[], None], action: str, extra: Callable[[], None] | None = None) -> None:
        ttk.Label(parent, text=label, style="Card.TLabel").grid(row=row, column=0, sticky="w", pady=6)
        ttk.Entry(parent, textvariable=variable).grid(row=row, column=1, sticky="ew", padx=10)
        browse = ActionButton(parent, action, command, background=self.colors["panel"])
        browse.grid(row=row, column=2, sticky="e")
        Tooltip(browse, f"Choose the {label.lower()}.")
        if extra:
            ActionButton(parent, "Open", extra, background=self.colors["panel"], width=72).grid(row=row, column=3, sticky="e", padx=(7, 0))
        parent.columnconfigure(1, weight=1)

    def _build_library(self) -> None:
        self.library_tab.columnconfigure(0, weight=1)
        self.library_tab.rowconfigure(2, weight=1)
        paths_card = ttk.LabelFrame(self.library_tab, text="Locations", style="Card.TLabelframe", padding=12)
        paths_card.grid(row=0, column=0, sticky="ew")
        self._path_row(paths_card, 0, "Package library", self.library_var, self.choose_library, "Browse...", self.open_library)
        self._path_row(paths_card, 1, "PAYDAY 3 folder", self.game_var, self.choose_game, "Browse...", self.open_game)
        detect = ActionButton(paths_card, "Detect Steam", self.detect_game, background=self.colors["panel"], width=106)
        detect.grid(row=1, column=4, sticky="e", padx=(7, 0))
        Tooltip(detect, "Look for PAYDAY 3 in the common Steam installation folders.")

        overview = ttk.Frame(self.library_tab, style="App.TFrame")
        overview.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        overview.columnconfigure(0, weight=3)
        overview.columnconfigure(1, weight=2)
        profile_card = ttk.LabelFrame(overview, text="Profile & deployment", style="Card.TLabelframe", padding=12)
        profile_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        ttk.Label(profile_card, text="Active profile", style="Card.TLabel").pack(side=LEFT)
        self.profile_combo = ttk.Combobox(profile_card, textvariable=self.profile_var, values=list(self.state["profiles"]), state="readonly", width=22)
        self.profile_combo.pack(side=LEFT, padx=10)
        self.profile_combo.bind("<<ComboboxSelected>>", lambda _event: self.load_profile())
        ActionButton(profile_card, "New", self.new_profile, background=self.colors["panel"], width=66).pack(side=LEFT)
        ActionButton(profile_card, "Save", self.save_profile, background=self.colors["panel"], width=66).pack(side=LEFT, padx=(7, 0))
        action_row = ttk.Frame(profile_card, style="Card.TFrame")
        action_row.pack(side=RIGHT)
        scan = ActionButton(action_row, "Scan", self.scan_library, background=self.colors["panel"], width=72)
        scan.pack(side=LEFT)
        apply = ActionButton(action_row, "Apply profile", self.apply, "primary", self.colors["panel"])
        apply.pack(side=LEFT, padx=7)
        clean = ActionButton(action_row, "Clean online", self.prepare_clean_online, "warning", self.colors["panel"])
        clean.pack(side=LEFT, padx=(0, 7))
        verify = ActionButton(action_row, "Verify", self.verify_deployment, background=self.colors["panel"], width=72)
        verify.pack(side=LEFT)
        Tooltip(clean, "Remove only files this manager previously deployed and disable its recorded UE4SS entries.")

        sources_card = ttk.LabelFrame(overview, text="Trusted sources", style="Card.TLabelframe", padding=12)
        sources_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        sources_buttons = ttk.Frame(sources_card, style="Card.TFrame")
        sources_buttons.pack(anchor="w")
        source_buttons = [("MWS", "ModWorkshop"), ("Nexus login", "Nexus Mods"), ("Docs", "Moolah docs")]
        for short, label in source_buttons:
            source = ActionButton(sources_buttons, short, lambda target=TRUSTED_SOURCES[label]: self.open_source(target), background=self.colors["panel"], width=62)
            source.pack(side=LEFT, padx=(0, 6))
            Tooltip(source, f"Open the PAYDAY 3 page on {label}.")
        import_button = ActionButton(sources_buttons, "Import ZIP", self.import_package, "primary", self.colors["panel"], width=102)
        import_button.pack(side=LEFT)
        Tooltip(import_button, "Import a manager-ready ZIP with mod.json and payload/. New packages stay disabled until you enable them.")

        library_card = ttk.LabelFrame(self.library_tab, text="Package library", style="Card.TLabelframe", padding=12)
        library_card.grid(row=2, column=0, sticky="nsew", pady=(12, 0))
        library_card.rowconfigure(1, weight=1)
        library_card.columnconfigure(0, weight=3)
        library_card.columnconfigure(1, weight=2)
        toolbar = ttk.Frame(library_card, style="Card.TFrame")
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 9))
        ttk.Entry(toolbar, textvariable=self.filter_var, width=36).pack(side=LEFT)
        ttk.Label(toolbar, text="Search packages", style="Summary.TLabel").pack(side=LEFT, padx=8)
        choose_all = ActionButton(toolbar, "Select visible", self.select_visible, background=self.colors["panel"], width=100)
        choose_all.pack(side=RIGHT)
        clear = ActionButton(toolbar, "Clear", self.clear_selection, background=self.colors["panel"], width=64)
        clear.pack(side=RIGHT, padx=(0, 7))
        disable = ActionButton(toolbar, "Disable", lambda: self.set_selected_enabled(False), background=self.colors["panel"], width=76)
        disable.pack(side=RIGHT, padx=(0, 7))
        enable = ActionButton(toolbar, "Enable", lambda: self.set_selected_enabled(True), "primary", self.colors["panel"], width=76)
        enable.pack(side=RIGHT, padx=(0, 7))
        ttk.Label(toolbar, textvariable=self.summary_var, style="Summary.TLabel").pack(side=RIGHT, padx=12)
        columns = ("name", "version", "scope", "status")
        table = ttk.Frame(library_card, style="Card.TFrame")
        table.grid(row=1, column=0, sticky="nsew")
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        self.mods_tree = ttk.Treeview(table, columns=columns, show="tree headings", selectmode="browse", height=12)
        self.mods_tree.heading("#0", text="Use")
        self.mods_tree.column("#0", width=48, anchor="center")
        for key, title, width in [("name", "Package", 190), ("version", "Version", 68), ("scope", "Online scope", 98), ("status", "Status", 150)]:
            self.mods_tree.heading(key, text=title)
            self.mods_tree.column(key, width=width)
        scrollbar = ttk.Scrollbar(table, orient=VERTICAL, command=self.mods_tree.yview)
        self.mods_tree.configure(yscrollcommand=scrollbar.set)
        self.mods_tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.mods_tree.bind("<Button-1>", self.toggle_mod)
        self.mods_tree.bind("<space>", self.toggle_selected_mod)
        self.mods_tree.bind("<<TreeviewSelect>>", self.show_mod_details)
        self.mods_tree.tag_configure("safe", foreground=self.colors["accent"])
        self.mods_tree.tag_configure("shared", foreground="#86C9FF")
        self.mods_tree.tag_configure("local", foreground=self.colors["warning"])
        self.mods_tree.tag_configure("invalid", foreground=self.colors["danger"])
        details = ttk.LabelFrame(library_card, text="Package details", style="Card.TLabelframe", padding=12)
        details.grid(row=1, column=1, sticky="nsew", padx=(12, 0))
        details.columnconfigure(1, weight=1)
        self.detail_icon_label = ttk.Label(details, style="Card.TLabel")
        self.detail_icon_label.grid(row=0, column=0, rowspan=3, sticky="nw", padx=(0, 10))
        ttk.Label(details, textvariable=self.detail_name_var, style="DetailTitle.TLabel", wraplength=245).grid(row=0, column=1, sticky="w")
        ttk.Label(details, textvariable=self.detail_meta_var, style="DetailMeta.TLabel", wraplength=245).grid(row=1, column=1, sticky="w", pady=(3, 0))
        ttk.Label(details, textvariable=self.detail_scope_var, style="DetailScope.TLabel", wraplength=245).grid(row=2, column=1, sticky="w", pady=(4, 0))
        ttk.Separator(details).grid(row=3, column=0, columnspan=2, sticky="ew", pady=12)
        ttk.Label(details, text="DESCRIPTION", style="DetailMeta.TLabel").grid(row=4, column=0, columnspan=2, sticky="w")
        ttk.Label(details, textvariable=self.detail_description_var, style="Card.TLabel", wraplength=300, justify=LEFT).grid(row=5, column=0, columnspan=2, sticky="nw", pady=(5, 12))
        detail_actions = ttk.Frame(details, style="Card.TFrame")
        detail_actions.grid(row=6, column=0, columnspan=2, sticky="w")
        ActionButton(detail_actions, "Open package", self.open_selected_package, background=self.colors["panel"], width=102).pack(side=LEFT)
        ActionButton(detail_actions, "Open source", self.open_selected_source, background=self.colors["panel"], width=94).pack(side=LEFT, padx=(7, 0))
        ttk.Label(library_card, text="Client-side packages can differ between online players. Shared packages must match for the group. Apply profile writes your current profile to the game folder.", style="Summary.TLabel", wraplength=600).grid(row=2, column=0, columnspan=2, sticky="w", pady=(9, 0))
        self.show_mod_details()

    def _build_online(self) -> None:
        connection = ttk.LabelFrame(self.online_tab, text="Connection", style="Card.TLabelframe", padding=12)
        connection.pack(fill=X)
        ttk.Label(connection, text="Relay URL", style="Card.TLabel").grid(row=0, column=0, sticky="w", pady=6)
        ttk.Entry(connection, textvariable=self.relay_var).grid(row=0, column=1, sticky="ew", padx=10)
        test = ActionButton(connection, "Test connection", self.test_relay, background=self.colors["panel"], width=118)
        test.grid(row=0, column=2)
        ttk.Label(connection, text="Display name", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=6)
        ttk.Entry(connection, textvariable=self.player_var).grid(row=1, column=1, sticky="ew", padx=10)
        ttk.Label(connection, text="Session code", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=6)
        ttk.Entry(connection, textvariable=self.code_var, width=24).grid(row=2, column=1, sticky="w", padx=10)
        copy = ActionButton(connection, "Copy code", self.copy_code, background=self.colors["panel"], width=90)
        copy.grid(row=2, column=2)
        connection.columnconfigure(1, weight=1)
        Tooltip(copy, "Copy the current session code to the clipboard for your group.")

        actions = ttk.LabelFrame(self.online_tab, text="Session actions", style="Card.TLabelframe", padding=12)
        actions.pack(fill=X, pady=(12, 0))
        create = ActionButton(actions, "Create session", self.create_session, "primary", self.colors["panel"])
        create.pack(side=LEFT)
        join = ActionButton(actions, "Join and check in", self.join_session, background=self.colors["panel"])
        join.pack(side=LEFT, padx=8)
        ActionButton(actions, "Refresh roster", self.refresh_roster, background=self.colors["panel"]).pack(side=LEFT)
        ActionButton(actions, "Export manifest", self.export_manifest, background=self.colors["panel"]).pack(side=RIGHT)
        ActionButton(actions, "Import manifest", self.import_manifest, background=self.colors["panel"]).pack(side=RIGHT, padx=(0, 8))
        Tooltip(create, "Create a private manifest session from the deployed, multiplayer-safe profile.")

        result_card = ttk.LabelFrame(self.online_tab, text="Launch readiness", style="Card.TLabelframe", padding=12)
        result_card.pack(fill=X, pady=(12, 0))
        self.result = ttk.Label(result_card, text="No session checked yet.", style="ResultNeutral.TLabel", wraplength=900)
        self.result.pack(anchor="w")
        ttk.Label(result_card, text="MATCH means the checked package IDs, versions, and contents are identical. Every intended player should report MATCH before launch.", style="Summary.TLabel", wraplength=900).pack(anchor="w", pady=(5, 0))

        compare_card = ttk.LabelFrame(self.online_tab, text="Package comparison", style="Card.TLabelframe", padding=12)
        compare_card.pack(fill=X, pady=(12, 0))
        self.compare_tree = ttk.Treeview(compare_card, columns=("local", "session", "result"), show="headings", height=6)
        for column, title, width in [("local", "Your package", 340), ("session", "Session package", 340), ("result", "Result", 150)]:
            self.compare_tree.heading(column, text=title)
            self.compare_tree.column(column, width=width)
        self.compare_tree.pack(fill=X)
        self.compare_tree.tag_configure("match", foreground=self.colors["accent"])
        self.compare_tree.tag_configure("mismatch", foreground=self.colors["danger"])

        roster_card = ttk.LabelFrame(self.online_tab, text="Host readiness roster", style="Card.TLabelframe", padding=12)
        roster_card.pack(fill=BOTH, expand=True, pady=(12, 0))
        self.roster_tree = ttk.Treeview(roster_card, columns=("name", "status", "seen"), show="headings", height=6)
        for column, title, width in [("name", "Player", 360), ("status", "Manifest", 180), ("seen", "Last check-in (UTC)", 260)]:
            self.roster_tree.heading(column, text=title)
            self.roster_tree.column(column, width=width)
        self.roster_tree.pack(fill=BOTH, expand=True)
        self.roster_tree.tag_configure("match", foreground=self.colors["accent"])
        self.roster_tree.tag_configure("mismatch", foreground=self.colors["danger"])
        ttk.Label(roster_card, text="The relay receives only a manifest, display name, and hash. It never transfers packages or communicates with the game.", style="Summary.TLabel", wraplength=900).pack(anchor="w", pady=(8, 0))

    def choose_library(self) -> None:
        path = filedialog.askdirectory(title="Choose your local package library")
        if path:
            self.library_var.set(path)
            self.scan_library()

    def choose_game(self) -> None:
        path = filedialog.askdirectory(title="Choose PAYDAY3 or its game-install folder")
        if path:
            self.game_var.set(path)
            self.save_state()

    def initialize_paths(self) -> None:
        """Choose useful defaults first; prompt only when game discovery fails."""
        library_value = self.library_var.get().strip()
        if not library_value or not Path(library_value).is_dir():
            default_library = APP_DIR / "Packages"
            try:
                default_library.mkdir(parents=True, exist_ok=True)
                self.library_var.set(str(default_library))
                self.scan_library()
            except OSError:
                self.status_var.set("Choose a package library manually with Browse...")
        game = Path(self.game_var.get()) if self.game_var.get() else None
        if game and self.is_game_location(game):
            return
        self.game_var.set("")
        if self.detect_game(notify=False):
            return
        self.offer_manual_game_selection()

    @staticmethod
    def is_game_location(path: Path) -> bool:
        return any((candidate / "Content").is_dir() and (candidate / "Binaries").is_dir() for candidate in (path, path / "PAYDAY3"))

    def steam_library_roots(self) -> list[Path]:
        program_files_x86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        steam_roots = [program_files_x86 / "Steam", program_files / "Steam"]
        libraries: list[Path] = []
        for steam in steam_roots:
            if steam.is_dir():
                libraries.append(steam)
            config = steam / "steamapps" / "libraryfolders.vdf"
            try:
                content = config.read_text(encoding="utf-8", errors="ignore")
                for raw_path in re.findall(r'"path"\s+"([^"]+)"', content):
                    location = Path(raw_path.replace("\\\\", "\\"))
                    if location.is_dir() and location not in libraries:
                        libraries.append(location)
            except OSError:
                continue
        return libraries

    def find_game_install(self) -> Path | None:
        for library in self.steam_library_roots():
            candidate = library / "steamapps" / "common" / "PAYDAY3" / "PAYDAY3"
            if (candidate / "Content").is_dir() and (candidate / "Binaries").is_dir():
                return candidate
        return None

    def offer_manual_game_selection(self) -> None:
        if self._requested_game_location:
            return
        self._requested_game_location = True
        if messagebox.askyesno("Locate PAYDAY 3", "PAYDAY 3 was not found in the default Steam libraries. Would you like to choose the game folder now?", parent=self.root):
            self.choose_game()
            if self.game_var.get():
                self.status_var.set("PAYDAY 3 folder selected manually.")
                return
        self.status_var.set("PAYDAY 3 folder not set. Use Browse... when you are ready to deploy a profile.")

    def open_location(self, raw_path: str, title: str) -> None:
        if not raw_path.strip() or not (path := Path(raw_path)).is_dir():
            messagebox.showinfo(title, "Choose an existing folder first.")
            return
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except OSError as error:
            messagebox.showerror(title, str(error))

    def open_library(self) -> None:
        self.open_location(self.library_var.get(), "Package library")

    def open_game(self) -> None:
        self.open_location(self.game_var.get(), "PAYDAY 3 folder")

    def open_source(self, url: str) -> None:
        try:
            webbrowser.open_new_tab(url)
            if "nexusmods.com" in urllib.parse.urlparse(url).netloc.lower():
                self.status_var.set("Nexus opened in your browser. Sign in there if prompted; this manager never stores Nexus credentials.")
            else:
                self.status_var.set("Opened a trusted source page. Review the author and install notes before importing anything.")
        except Exception as error:
            messagebox.showerror("Trusted sources", str(error))

    def import_package(self) -> None:
        if not self.library_var.get().strip() or not Path(self.library_var.get()).is_dir():
            messagebox.showwarning("Import package", "Choose an existing package library before importing.")
            return
        archive = filedialog.askopenfilename(title="Import a reviewed mod package", filetypes=[("ZIP archives", "*.zip")])
        if not archive:
            return
        library = Path(self.library_var.get())
        def done(mod: Mod) -> None:
            self.scan_library()
            self.status_var.set(f"Imported '{mod.name}'. It is disabled until you enable it in the current profile and apply the profile.")
        self.run_background("Validating and importing package...", lambda: import_package_archive(Path(archive), library), done)

    def detect_game(self, notify: bool = True) -> bool:
        candidate = self.find_game_install()
        if candidate:
            self.game_var.set(str(candidate))
            self.save_state()
            self.status_var.set("PAYDAY 3 found automatically in a Steam library.")
            return True
        if notify:
            self.offer_manual_game_selection()
        return False

    def normalize_code(self, *_args: Any) -> None:
        value = "".join(char for char in self.code_var.get().upper() if char.isalnum())
        if value != self.code_var.get():
            self.code_var.set(value)

    def copy_code(self) -> None:
        code = self.code_var.get().strip()
        if not code:
            messagebox.showinfo("Copy session code", "There is no session code to copy yet.")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(code)
        self.root.update()
        self.status_var.set("Session code copied to the clipboard.")

    def selected_ids(self) -> list[str]:
        return sorted(mod_id for mod_id, enabled in self.enabled.items() if enabled.get())

    def placeholder_icon(self, size: int) -> PhotoImage:
        if size not in self.placeholder_icons:
            image = PhotoImage(width=size, height=size)
            image.put("#263A54", to=(0, 0, size, size))
            border = max(2, size // 12)
            image.put("#45D9A8", to=(border, border, size - border, border * 2))
            self.placeholder_icons[size] = image
        return self.placeholder_icons[size]

    def mod_icon(self, mod: Mod, size: int) -> PhotoImage:
        if not mod.icon_path:
            return self.placeholder_icon(size)
        key = (str(mod.icon_path), size)
        if key in self.icon_cache:
            return self.icon_cache[key]
        try:
            image = PhotoImage(file=str(mod.icon_path))
            divisor = max(1, (max(image.width(), image.height()) + size - 1) // size)
            if divisor > 1:
                image = image.subsample(divisor, divisor)
            self.icon_cache[key] = image
            return image
        except Exception:
            return self.placeholder_icon(size)

    def selected_mod(self) -> Mod | None:
        selected = self.mods_tree.selection()
        mod_id = selected[0] if selected else self.mods_tree.focus()
        return self.mods.get(mod_id)

    def show_mod_details(self, _event: Any = None) -> None:
        mod = self.selected_mod()
        if not mod:
            self.detail_name_var.set("Select a package")
            self.detail_meta_var.set("Author, scope, and source details appear here.")
            self.detail_scope_var.set("")
            self.detail_description_var.set("Import a reviewed package to see its icon, description, author, and source link.")
            if hasattr(self, "detail_icon_label"):
                image = self.placeholder_icon(64)
                self.detail_icon_label.configure(image=image)
                self.detail_icon_label.image = image
            return
        scope = {"client_side": "Client-side online mod", "shared": "Shared lobby package", "offline_only": "Offline-only package"}[mod.online_scope]
        self.detail_name_var.set(mod.name)
        self.detail_meta_var.set(f"{mod.author}  |  v{mod.version}  |  {mod.deploy_type.upper()}")
        self.detail_scope_var.set(scope)
        self.detail_description_var.set(mod.description)
        image = self.mod_icon(mod, 76)
        self.detail_icon_label.configure(image=image)
        self.detail_icon_label.image = image

    def open_selected_package(self) -> None:
        mod = self.selected_mod()
        if not mod:
            messagebox.showinfo("Package details", "Select a package first.")
            return
        self.open_location(str(mod.path), mod.name)

    def open_selected_source(self) -> None:
        mod = self.selected_mod()
        if not mod:
            messagebox.showinfo("Package details", "Select a package first.")
            return
        if not mod.source_url:
            messagebox.showinfo("Package source", "This package does not include a source URL in mod.json.")
            return
        self.open_source(mod.source_url)

    def scan_library(self) -> None:
        try:
            library_value = self.library_var.get().strip()
            if not library_value:
                raise ValueError("Choose a package library first.")
            self.mods = scan_library(Path(library_value))
            wanted = set(self.state.get("profiles", {}).get(self.profile_var.get(), []))
            self.enabled = {mod_id: BooleanVar(value=mod_id in wanted) for mod_id in self.mods}
            self.refresh_mods()
            self.save_state()
            self.status_var.set(f"Scanned {len(self.mods)} package(s).")
        except (ValueError, OSError) as error:
            messagebox.showerror("Package library", str(error))

    def refresh_mods(self) -> None:
        selected_before = self.mods_tree.selection()
        query = self.filter_var.get().strip().lower()
        self.mods_tree.delete(*self.mods_tree.get_children())
        displayed = 0
        for mod in sorted(self.mods.values(), key=lambda item: item.name.lower()):
            searchable = " ".join((mod.id, mod.name, mod.version, mod.deploy_type, mod.multiplayer, mod.online_scope, " ".join(mod.dependencies), mod.error)).lower()
            if query and query not in searchable:
                continue
            marker = "[x]" if self.enabled[mod.id].get() else "[ ]"
            scope = {"client_side": "Client-side", "shared": "Shared pack", "offline_only": "Offline only"}[mod.online_scope]
            status = mod.error or ("Requires matching lobby pack" if mod.online_scope == "shared" else "Online client-side" if mod.online_scope == "client_side" else "Offline profile only")
            tag = "invalid" if mod.error else "shared" if mod.online_scope == "shared" else "safe" if mod.online_scope == "client_side" else "local"
            self.mods_tree.insert("", END, iid=mod.id, text=marker, image=self.mod_icon(mod, 24), values=(mod.name, mod.version, scope, status), tags=(tag,))
            displayed += 1
        enabled = len(self.selected_ids())
        client_count = sum(1 for mod_id in self.selected_ids() if self.mods[mod_id].online_scope == "client_side" and self.mods[mod_id].multiplayer == SAFE and not self.mods[mod_id].error)
        shared_count = sum(1 for mod_id in self.selected_ids() if self.mods[mod_id].online_scope == "shared" and self.mods[mod_id].multiplayer == SAFE and not self.mods[mod_id].error)
        self.summary_var.set(f"{enabled} selected | {client_count} client-side | {shared_count} shared | {displayed} shown")
        if selected_before and self.mods_tree.exists(selected_before[0]):
            self.mods_tree.selection_set(selected_before[0])
        self.show_mod_details()

    def toggle_mod(self, event: Any) -> None:
        row = self.mods_tree.identify_row(event.y)
        if row in self.enabled and self.mods_tree.identify_column(event.x) == "#0":
            self.mods_tree.selection_set(row)
            self.enabled[row].set(not self.enabled[row].get())
            self.refresh_mods()
            return "break"

    def toggle_selected_mod(self, _event: Any = None) -> str:
        selected = self.mods_tree.selection()
        if selected and selected[0] in self.enabled:
            mod_id = selected[0]
            self.enabled[mod_id].set(not self.enabled[mod_id].get())
            self.refresh_mods()
            self.mods_tree.selection_set(mod_id)
        return "break"

    def select_visible(self) -> None:
        for mod_id in self.mods_tree.get_children():
            if mod_id in self.enabled and not self.mods[mod_id].error:
                self.enabled[mod_id].set(True)
        self.refresh_mods()

    def clear_selection(self) -> None:
        for enabled in self.enabled.values():
            enabled.set(False)
        self.refresh_mods()

    def set_selected_enabled(self, enabled: bool) -> None:
        selected = self.mods_tree.selection()
        mod_id = selected[0] if selected else self.mods_tree.focus()
        if mod_id not in self.enabled:
            messagebox.showinfo("Enable package" if enabled else "Disable package", "Select a package in the table first.")
            return
        mod = self.mods[mod_id]
        if enabled and mod.error:
            messagebox.showwarning("Enable package", f"'{mod.name}' cannot be enabled because its package is invalid:\n\n{mod.error}")
            return
        self.enabled[mod_id].set(enabled)
        self.refresh_mods()
        self.mods_tree.selection_set(mod_id)
        state = "enabled" if enabled else "disabled"
        self.status_var.set(f"'{mod.name}' is {state} in profile '{self.profile_var.get()}'. Apply the profile to update the game folder.")

    def new_profile(self) -> None:
        from tkinter.simpledialog import askstring
        name = askstring("New profile", "Profile name:", parent=self.root)
        if not name:
            return
        name = name.strip()
        if not name or name in self.state["profiles"]:
            messagebox.showerror("New profile", "Choose a new, non-empty profile name.")
            return
        self.state["profiles"][name] = []
        self.profile_combo.configure(values=list(self.state["profiles"]))
        self.profile_var.set(name)
        self.load_profile()

    def load_profile(self) -> None:
        wanted = set(self.state["profiles"].get(self.profile_var.get(), []))
        for mod_id, enabled in self.enabled.items():
            enabled.set(mod_id in wanted)
        self.refresh_mods()
        self.status_var.set(f"Loaded profile '{self.profile_var.get()}'.")

    def save_profile(self) -> None:
        self.save_state()
        self.status_var.set(f"Saved profile '{self.profile_var.get()}'.")

    def run_background(self, label: str, work: Callable[[], Any], done: Callable[[Any], None] | None = None) -> None:
        self.status_var.set(label)
        self.activity_var.set("WORKING")
        self.busy_bar.start(12)
        def runner() -> None:
            try:
                result = work()
                def finish() -> None:
                    self.busy_bar.stop()
                    self.activity_var.set("READY")
                    if done:
                        done(result)
                    else:
                        self.status_var.set("Ready.")
                self.root.after(0, finish)
            except Exception as error:
                message = str(error)
                self.root.after(0, lambda: messagebox.showerror("PAYDAY 3 Mod Manager", message))
                def failed() -> None:
                    self.busy_bar.stop()
                    self.activity_var.set("NEEDS ATTENTION")
                    self.status_var.set("The last action did not complete. See the message above.")
                self.root.after(0, failed)
        threading.Thread(target=runner, daemon=True).start()

    def apply(self) -> None:
        if not self.game_var.get().strip():
            messagebox.showwarning("Apply profile", "Choose the PAYDAY 3 folder first.")
            return
        ids = self.selected_ids()
        self.save_state()
        self.run_background("Applying profile...", lambda: apply_profile(self.mods, ids, Path(self.game_var.get())), lambda message: self.status_var.set(message))

    def prepare_clean_online(self) -> None:
        if not self.game_var.get().strip():
            messagebox.showwarning("Prepare clean online", "Choose the PAYDAY 3 folder first.")
            return
        if not messagebox.askyesno("Prepare clean online", "This disables every package previously deployed by this manager for the selected game. It does not delete your package library or other tools. Continue?", parent=self.root):
            return
        def done(message: str) -> None:
            self.status_var.set(message + " The package library was not changed. Use a clean, supported game setup for online play.")
        self.run_background("Preparing clean online profile...", lambda: apply_profile(self.mods, [], Path(self.game_var.get())), done)

    def session_manifest(self) -> dict[str, Any] | None:
        try:
            manifest = build_manifest(self.mods, self.selected_ids())
            if not self.game_var.get().strip():
                raise ValueError("Choose a PAYDAY 3 folder and apply this profile before using a shared session.")
            matches, reason = deployment_matches(Path(self.game_var.get()), manifest["fingerprint"])
            if not matches:
                raise ValueError(reason)
            return manifest
        except ValueError as error:
            messagebox.showwarning("Shared session not ready", str(error))
            return None

    def verify_deployment(self) -> None:
        manifest = self.session_manifest()
        if manifest:
            self.status_var.set("Profile is deployed and matches the current safe-session manifest.")

    def request(self, path: str, method: str = "GET", payload: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
        url = self.relay_var.get().rstrip("/") + path
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request_headers = {"Content-Type": "application/json"}
        if headers:
            request_headers.update(headers)
        request = urllib.request.Request(url, data=data, method=method, headers=request_headers)
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            try:
                detail = json.loads(error.read().decode("utf-8")).get("error", error.reason)
            except Exception:
                detail = error.reason
            raise RuntimeError(f"Relay returned {error.code}: {detail}") from error
        except (urllib.error.URLError, TimeoutError) as error:
            raise RuntimeError(f"Cannot reach relay: {error}") from error

    def test_relay(self) -> None:
        self.run_background("Testing relay...", lambda: self.request("/health"), lambda data: self.status_var.set("Relay is reachable." if data.get("ok") else "Relay response was unexpected."))

    def check_in(self, code: str, manifest: dict[str, Any]) -> dict[str, Any]:
        tokens = self.state.setdefault("player_tokens", {})
        response = self.request("/v1/sessions/" + urllib.parse.quote(code) + "/participants", "POST", {"name": self.player_var.get().strip() or "Player", "fingerprint": manifest["fingerprint"], "player_token": tokens.get(code, "")})
        tokens[code] = response["player_token"]
        self.save_state()
        return response

    def create_session(self) -> None:
        manifest = self.session_manifest()
        if not manifest:
            return
        def work() -> tuple[str, str, dict[str, Any]]:
            created = self.request("/v1/sessions", "POST", {"manifest": manifest})
            checked = self.check_in(created["code"], manifest)
            return created["code"], created["host_token"], checked
        def done(result: tuple[str, str, dict[str, Any]]) -> None:
            code, token, checked = result
            self.active_code, self.host_token = code, token
            self.code_var.set(code)
            self.show_comparison(manifest, manifest, f"SESSION CREATED - code {code}; your status {checked['status']}")
            self.status_var.set("Session created. Share the code, then refresh the roster when everyone has joined.")
            self.refresh_roster()
        self.run_background("Creating session...", work, done)

    def join_session(self) -> None:
        manifest = self.session_manifest()
        code = self.code_var.get().upper().strip()
        if not manifest or not code:
            if not code:
                messagebox.showwarning("Join session", "Enter a session code first.")
            return
        def work() -> tuple[dict[str, Any], dict[str, Any]]:
            remote = self.request("/v1/sessions/" + urllib.parse.quote(code))["manifest"]
            checked = self.check_in(code, manifest)
            return remote, checked
        def done(result: tuple[dict[str, Any], dict[str, Any]]) -> None:
            remote, checked = result
            self.active_code = code
            self.show_comparison(manifest, remote, f"SESSION CHECK-IN - your status {checked['status']}")
            self.status_var.set("Check-in recorded. The host can now see your readiness status.")
        self.run_background("Checking session...", work, done)

    def show_comparison(self, local: dict[str, Any], remote: dict[str, Any], heading: str) -> None:
        self.compare_tree.delete(*self.compare_tree.get_children())
        ours = {item["id"]: item for item in local.get("mods", [])}
        theirs = {item["id"]: item for item in remote.get("mods", [])}
        matched = ours == theirs
        self.result.configure(text=f"{heading}: {'MATCH - profile is compatible' if matched else 'MISMATCH - do not launch this shared profile'}", style="ResultMatch.TLabel" if matched else "ResultMismatch.TLabel")
        for mod_id in sorted(set(ours) | set(theirs)):
            local_mod, remote_mod = ours.get(mod_id), theirs.get(mod_id)
            local_text = f"{local_mod['name']} {local_mod['version']}" if local_mod else "-"
            remote_text = f"{remote_mod['name']} {remote_mod['version']}" if remote_mod else "-"
            self.compare_tree.insert("", END, values=(local_text, remote_text, "MATCH" if local_mod == remote_mod else "DIFFERENT"), tags=("match" if local_mod == remote_mod else "mismatch",))
        if not ours and not theirs:
            self.compare_tree.insert("", END, values=("No shared packages", "No shared packages", "MATCH"), tags=("match",))

    def refresh_roster(self) -> None:
        code = self.active_code or self.code_var.get().upper().strip()
        if not code or not self.host_token:
            self.status_var.set("Only the session creator can view the readiness roster in this app instance.")
            return
        path = "/v1/sessions/" + urllib.parse.quote(code) + "/roster"
        def done(response: dict[str, Any]) -> None:
            self.roster_tree.delete(*self.roster_tree.get_children())
            for player in sorted(response.get("participants", []), key=lambda item: item["name"].lower()):
                seen = player.get("last_seen", 0)
                text = datetime.fromtimestamp(seen, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                self.roster_tree.insert("", END, values=(player["name"], player["status"], text), tags=("match" if player["status"] == "MATCH" else "mismatch",))
            self.status_var.set("Host roster refreshed. Everyone should be MATCH before launch.")
        self.run_background("Refreshing roster...", lambda: self.request(path, headers={"X-Host-Token": self.host_token}), done)

    def export_manifest(self) -> None:
        manifest = self.session_manifest()
        if not manifest:
            return
        target = filedialog.asksaveasfilename(title="Export shared manifest", defaultextension=".json", initialfile="pd3-session-manifest.json", filetypes=[("JSON files", "*.json")])
        if target:
            Path(target).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            self.status_var.set("Manifest exported.")

    def import_manifest(self) -> None:
        source = filedialog.askopenfilename(title="Import shared manifest", filetypes=[("JSON files", "*.json")])
        if not source:
            return
        manifest = self.session_manifest()
        if not manifest:
            return
        try:
            remote = json.loads(Path(source).read_text(encoding="utf-8"))
            self.show_comparison(manifest, remote, "IMPORTED MANIFEST")
        except (OSError, json.JSONDecodeError) as error:
            messagebox.showerror("Import manifest", str(error))


def main() -> None:
    root = Tk()
    Manager(root)
    root.mainloop()


if __name__ == "__main__":
    main()
