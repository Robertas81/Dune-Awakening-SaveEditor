"""Tkinter helpers: tooltips plus the Mods & Loadouts and Backups dialogs."""

from __future__ import annotations

import tkinter as tk
import weakref
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

from dune_save_editor.catalog import CatalogItem
from dune_save_editor.loadouts import (
    MAX_AUGMENT_GRADE,
    Augment,
    augment_fits,
    delete_preset,
    list_backups,
    load_presets,
    max_augment_slots,
    save_preset,
)
from dune_save_editor.save_file import (
    MAX_WATER_STORAGE_AMOUNT,
    DuneSave,
    InventoryItem,
    SaveError,
    WaterStorage,
)

DARK_COLORS = {
    "background": "#111419",
    "surface": "#1A1F26",
    "surface_raised": "#242B34",
    "field": "#0D1014",
    "border": "#343C47",
    "field_border": "#66717F",  # 3.7:1 on background, so inputs stay findable (WCAG 1.4.11)
    "text": "#E7E9ED",
    "muted": "#9CA6B3",
    "accent": "#C9A34A",
    "accent_active": "#DDBB68",
    "accent_dark": "#5A4824",
    "danger": "#9B3D45",
    "danger_active": "#B94A54",
    "warning": "#E4B65E",
}


class Tooltip:
    """Hover help for a widget (shown after a short delay)."""

    def __init__(self, widget: tk.Misc, text: str) -> None:
        self.widget, self.text = widget, text
        self.window: tk.Toplevel | None = None
        self.job: str | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        if widget.winfo_class() in ("TButton", "TMenubutton"):
            widget.bind("<FocusIn>", self._schedule, add="+")
            widget.bind("<FocusOut>", self._hide, add="+")

    def _schedule(self, _event: tk.Event) -> None:
        self._hide()
        self.job = self.widget.after(500, self._show)

    def _show(self) -> None:
        self.job = None
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.window = tk.Toplevel(self.widget)
        self.window.wm_overrideredirect(True)
        self.window.wm_geometry(f"+{x}+{y}")
        tk.Label(
            self.window,
            text=self.text,
            justify=tk.LEFT,
            wraplength=340,
            padx=8,
            pady=5,
            background=DARK_COLORS["surface_raised"],
            foreground=DARK_COLORS["text"],
            relief=tk.SOLID,
            borderwidth=1,
        ).pack()

    def _hide(self, _event: tk.Event | None = None) -> None:
        if self.job:
            self.widget.after_cancel(self.job)
            self.job = None
        if self.window:
            self.window.destroy()
            self.window = None


class ScrollFrame(ttk.Frame):
    """A frame whose ``body`` scrolls both ways when the window is smaller than its content.

    Like a web page: when there is room the body fills the frame (so expanding widgets still
    stretch), otherwise it keeps its natural size and scrollbars appear.
    """

    SELF_SCROLLING = ("Treeview", "Text", "Listbox", "TCombobox", "TSpinbox")
    _bound_roots: weakref.WeakSet[tk.Misc] = weakref.WeakSet()

    def __init__(
        self,
        parent: tk.Misc,
        background: str,
        padding: int = 0,
        min_size: tuple[int, int] | None = None,
    ) -> None:
        super().__init__(parent)
        self.min_size = min_size
        self.canvas = tk.Canvas(self, background=background, highlightthickness=0)
        vertical = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self.canvas.yview)
        horizontal = ttk.Scrollbar(self, orient=tk.HORIZONTAL, command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vertical, self.horizontal = vertical, horizontal
        self.body = ttk.Frame(self.canvas, padding=padding)
        self.window = self.canvas.create_window(0, 0, window=self.body, anchor="nw")
        self.body.bind("<Configure>", lambda _e: self._resize())
        self.canvas.bind("<Configure>", lambda _e: self._resize())
        self._ensure_wheel_bindings()

    def _resize(self) -> None:
        # min_size replaces the natural size for pages whose lists scroll by themselves.
        natural = self.min_size or (self.body.winfo_reqwidth(), self.body.winfo_reqheight())
        width = max(self.canvas.winfo_width(), natural[0])
        height = max(self.canvas.winfo_height(), natural[1])
        self.canvas.itemconfigure(self.window, width=width, height=height)
        self.canvas.configure(scrollregion=(0, 0, width, height))
        needs_vertical = height > self.canvas.winfo_height()
        needs_horizontal = width > self.canvas.winfo_width()
        self._show(self.vertical, needs_vertical, row=0, column=1, sticky="ns")
        self._show(self.horizontal, needs_horizontal, row=1, column=0, sticky="ew")

    @staticmethod
    def _show(bar: ttk.Scrollbar, needed: bool, **grid: object) -> None:
        if needed and not bar.winfo_ismapped():
            bar.grid(**grid)
        elif not needed and bar.winfo_ismapped():
            bar.grid_remove()

    def _ensure_wheel_bindings(self) -> None:
        root = self.winfo_toplevel()._root()
        if root in ScrollFrame._bound_roots:
            return
        ScrollFrame._bound_roots.add(root)
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            root.bind_all(sequence, ScrollFrame._dispatch_wheel, add="+")
        for sequence in ("<Shift-MouseWheel>", "<Shift-Button-4>", "<Shift-Button-5>"):
            root.bind_all(sequence, ScrollFrame._dispatch_shift_wheel, add="+")

    @classmethod
    def _find_scroll_frame(cls, event: tk.Event) -> tuple[tk.Misc | None, ScrollFrame | None]:
        widget = getattr(event, "widget", None)
        if not isinstance(widget, tk.Misc):
            # Tcl-created popdowns (e.g. Combobox listboxes) arrive as raw path strings.
            return None, None
        try:
            target = widget.winfo_containing(event.x_root, event.y_root)
        except (tk.TclError, KeyError):
            target = None
        current: tk.Misc | None = target
        while current is not None:
            if isinstance(current, ScrollFrame) and current.winfo_exists():
                return target, current
            current = getattr(current, "master", None)
        return target, None

    @staticmethod
    def _steps(event: tk.Event) -> int:
        if event.num in (4, 5):  # X11 wheel buttons: 4 is up, 5 is down
            return -1 if event.num == 4 else 1
        return -1 * (event.delta // 120 or (1 if event.delta > 0 else -1))

    @classmethod
    def _dispatch_wheel(cls, event: tk.Event) -> None:
        target, frame = cls._find_scroll_frame(event)
        if frame is None or (target is not None and target.winfo_class() in cls.SELF_SCROLLING):
            return
        if frame.vertical.winfo_ismapped():
            frame.canvas.yview_scroll(cls._steps(event), "units")

    @classmethod
    def _dispatch_shift_wheel(cls, event: tk.Event) -> None:
        _target, frame = cls._find_scroll_frame(event)
        if frame is not None and frame.horizontal.winfo_ismapped():
            frame.canvas.xview_scroll(cls._steps(event), "units")


def tip(widget: tk.Misc, text: str) -> None:
    Tooltip(widget, text)


class ModsDialog:
    """Edit the augments (mods) on one weapon or armor piece and manage loadout presets."""

    def __init__(
        self,
        parent: tk.Misc,
        save: DuneSave,
        record: InventoryItem,
        item: CatalogItem,
        augments: dict[str, Augment],
        names: Callable[[str], str],
        on_change: Callable[[], None],
    ) -> None:
        self.save, self.record, self.item, self.on_change = save, record, item, on_change
        self.names = names
        self.fitting = sorted(
            (key for key, augment in augments.items() if augment_fits(augment.tags, item.tags)),
            key=lambda key: names(key).casefold(),
        )
        self.augments = augments
        self.max_slots = max_augment_slots(item.tags)
        self.slots: list[tuple[str, int]] = save.item_augments(record.item_id)
        self.search = tk.StringVar()
        self.grade = tk.IntVar(value=MAX_AUGMENT_GRADE)

        self.window = tk.Toplevel(parent)
        self.window.title(f"Mods & Loadouts - {item.display_name}")
        self.window.geometry("760x540")
        self.window.transient(parent)
        ttk.Label(
            self.window,
            text=(
                "Mods are written in the same layout the game uses for gear you modded yourself, "
                "but the game has not been tested with edited gear. Test on a copy of your save. "
                f"Limit here: {self.max_slots} mods (what the game allowed in a real save)."
            ),
            style="Warning.TLabel",
            wraplength=720,
            padding=8,
        ).pack(fill=tk.X)
        scroll = ScrollFrame(self.window, DARK_COLORS["background"], padding=8)
        scroll.pack(fill=tk.BOTH, expand=True)
        body = scroll.body
        body.columnconfigure((0, 1), weight=1)
        body.rowconfigure(1, weight=1)

        ttk.Label(body, text=f"Compatible mods ({len(self.fitting)})").grid(
            row=0, column=0, sticky=tk.W
        )
        ttk.Label(body, text=f"Installed (max {self.max_slots})").grid(row=0, column=1, sticky=tk.W)
        left = ttk.Frame(body)
        left.grid(row=1, column=0, sticky="nsew", padx=(0, 6))
        search = ttk.Entry(left, textvariable=self.search)
        search.pack(fill=tk.X, pady=(0, 4))
        tip(search, "Type part of a mod name to filter the list. Double-click a mod to add it.")
        self.search.trace_add("write", lambda *_: self._fill_available())
        self.available = ttk.Treeview(left, columns=("name",), show="headings", height=14)
        self.available.heading("name", text="Mod")
        self.available.pack(fill=tk.BOTH, expand=True)
        self.available.bind("<Double-1>", lambda _e: self._add())

        right = ttk.Frame(body)
        right.grid(row=1, column=1, sticky="nsew")
        self.installed = ttk.Treeview(right, columns=("name", "grade"), show="headings", height=6)
        self.installed.heading("name", text="Mod")
        self.installed.heading("grade", text="Grade")
        self.installed.column("grade", width=60, stretch=False)
        self.installed.pack(fill=tk.X)
        grade_row = ttk.Frame(right)
        grade_row.pack(fill=tk.X, pady=6)
        ttk.Label(grade_row, text="Grade to add:").pack(side=tk.LEFT)
        ttk.Spinbox(
            grade_row, from_=1, to=MAX_AUGMENT_GRADE, width=4, textvariable=self.grade
        ).pack(side=tk.LEFT, padx=6)
        ttk.Button(right, text="Add Selected Mod", command=self._add, style="Accent.TButton").pack(
            fill=tk.X
        )
        ttk.Button(right, text="Remove Selected Mod", command=self._remove).pack(fill=tk.X, pady=4)
        ttk.Button(right, text="Clear All Mods", command=self._clear).pack(fill=tk.X)

        presets = ttk.Labelframe(right, text="Loadout presets", padding=6)
        presets.pack(fill=tk.X, pady=(10, 0))
        self.preset_box = ttk.Combobox(presets, state="readonly")
        self.preset_box.pack(fill=tk.X)
        tip(self.preset_box, "Presets are stored on this computer and fit any gear the mods suit.")
        ttk.Button(presets, text="Apply Preset to Slots", command=self._apply_preset).pack(
            fill=tk.X, pady=(4, 0)
        )
        ttk.Button(presets, text="Save Current Slots as Preset...", command=self._save_preset).pack(
            fill=tk.X, pady=4
        )
        ttk.Button(presets, text="Delete Preset", command=self._delete_preset).pack(fill=tk.X)
        ttk.Button(
            self.window, text="Write Mods to Item", command=self._commit, style="Accent.TButton"
        ).pack(fill=tk.X, padx=8, pady=8)
        self._fill_available()
        self._fill_installed()
        self._fill_presets()

    def _fill_available(self) -> None:
        self.available.delete(*self.available.get_children())
        needle = self.search.get().strip().casefold()
        for key in self.fitting:
            if needle in f"{self.names(key)} {key}".casefold():
                self.available.insert("", tk.END, iid=key, values=(self.names(key),))

    def _fill_installed(self) -> None:
        self.installed.delete(*self.installed.get_children())
        for index, (key, grade) in enumerate(self.slots):
            self.installed.insert("", tk.END, iid=str(index), values=(self.names(key), grade))

    def _fill_presets(self) -> None:
        self.presets = load_presets()
        self.preset_box.configure(values=sorted(self.presets))
        self.preset_box.set("")

    def _add(self) -> None:
        selected = self.available.selection()
        if not selected:
            return
        if len(self.slots) >= self.max_slots:
            messagebox.showinfo(
                "Slots full", f"At most {self.max_slots} mods can be set.", parent=self.window
            )
            return
        self.slots.append((selected[0], max(1, min(MAX_AUGMENT_GRADE, self.grade.get()))))
        self._fill_installed()

    def _remove(self) -> None:
        selected = self.installed.selection()
        if selected:
            self.slots.pop(int(selected[0]))
            self._fill_installed()

    def _clear(self) -> None:
        self.slots = []
        self._fill_installed()

    def _apply_preset(self) -> None:
        preset = self.presets.get(self.preset_box.get())
        if preset is None:
            return
        valid = set(self.fitting)
        self.slots = [
            (entry["template_id"], int(entry["grade"]))
            for entry in preset
            if entry.get("template_id") in valid
        ][: self.max_slots]
        skipped = len(preset) - len(self.slots)
        self._fill_installed()
        if skipped:
            messagebox.showinfo(
                "Some mods skipped", f"{skipped} mod(s) do not fit this item.", parent=self.window
            )

    def _save_preset(self) -> None:
        name = simpledialog.askstring("Save preset", "Preset name:", parent=self.window)
        if not name or not name.strip():
            return
        save_preset(name, [{"template_id": k, "grade": g} for k, g in self.slots])
        self._fill_presets()

    def _delete_preset(self) -> None:
        name = self.preset_box.get()
        if name and messagebox.askyesno(
            "Delete preset", f"Delete preset '{name}'?", parent=self.window
        ):
            delete_preset(name)
            self._fill_presets()

    def _commit(self) -> None:
        try:
            self.save.set_item_augments(
                self.record.item_id,
                [
                    (key, grade, self.augments[key].stat_count if key in self.augments else None)
                    for key, grade in self.slots
                ],
            )
        except SaveError as exc:
            messagebox.showerror("Could not write mods", str(exc), parent=self.window)
            return
        self.on_change()
        self.window.destroy()


class BackupsDialog:
    """List the automatic backups of the open save and restore one."""

    def __init__(self, parent: tk.Misc, save_path: Path, restore: Callable[[Path], None]) -> None:
        self.restore = restore
        self.window = tk.Toplevel(parent)
        self.window.title("Backups")
        self.window.geometry("720x440")
        self.window.minsize(520, 320)
        self.window.transient(parent)
        ttk.Label(
            self.window,
            text=(
                "A backup is made automatically every time you press Save Changes. "
                "Restoring replaces the save file and keeps your current file as a safety copy."
            ),
            wraplength=680,
            padding=8,
        ).pack(fill=tk.X)

        actions = ttk.Frame(self.window)
        actions.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=8)
        self.restore_button = ttk.Button(
            actions,
            text="Restore Selected Backup",
            command=self._restore,
            style="Accent.TButton",
        )
        self.restore_button.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(actions, text="Close", command=self.window.destroy).pack(
            side=tk.RIGHT, padx=(8, 0)
        )

        table = ttk.Frame(self.window)
        table.pack(fill=tk.BOTH, expand=True, padx=8)
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(
            table, columns=("when", "name", "size"), show="headings", selectmode="browse"
        )
        self.tree.heading("when", text="Backup made")
        self.tree.heading("name", text="File")
        self.tree.heading("size", text="Size (KB)")
        self.tree.column("when", width=160, stretch=False)
        self.tree.column("name", width=360, stretch=True)
        self.tree.column("size", width=85, stretch=False, anchor=tk.E)
        scrollbar = ttk.Scrollbar(table, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.tree.bind("<Double-1>", lambda _event: self._restore())

        self.paths: dict[str, Path] = {}
        backups = list_backups(save_path)
        for path in backups:
            stat = path.stat()
            when = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            row_id = self.tree.insert(
                "", tk.END, values=(when, path.name, stat.st_size // 1024)
            )
            self.paths[row_id] = path
        if backups:
            first = self.tree.get_children()[0]
            self.tree.selection_set(first)
            self.tree.focus(first)
        else:
            self.restore_button.configure(state=tk.DISABLED)
            ttk.Label(
                self.window,
                text="No backups found yet. Press Save Changes to create the first backup.",
                style="Muted.TLabel",
                padding=(8, 4),
            ).pack(anchor=tk.W)

    def _restore(self) -> None:
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("Select a backup", "Select a backup first.", parent=self.window)
            return
        if messagebox.askyesno(
            "Restore backup?",
            "Close the game first. Replace the save with this backup?",
            parent=self.window,
        ):
            self.restore(self.paths[selected[0]])
            self.window.destroy()


class WaterStorageDialog:
    """View and edit stored water (mL) for vehicle water modules and base cisterns."""

    def __init__(
        self,
        parent: tk.Misc,
        save: DuneSave,
        player_row_id: int,
        names: Callable[[str], str],
        on_change: Callable[[], None],
    ) -> None:
        self.save = save
        self.player_row_id = player_row_id
        self.names = names
        self.on_change = on_change
        self.window = tk.Toplevel(parent)
        self.window.title("Water Storage")
        self.window.geometry("760x400")
        self.window.minsize(560, 300)
        self.window.transient(parent)

        ttk.Label(
            self.window,
            text=(
                "Stored water (mL) for installed vehicle water storage modules and base water "
                "containers. Edits stay in memory until you click Save Changes."
            ),
            wraplength=720,
            padding=8,
        ).pack(fill=tk.X)

        actions = ttk.Frame(self.window)
        actions.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=8)
        self.set_water_button = ttk.Button(
            actions,
            text="Set Water (mL)…",
            command=self._edit_selected,
            style="Accent.TButton",
        )
        self.set_water_button.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(actions, text="Close", command=self.window.destroy).pack(
            side=tk.RIGHT, padx=(8, 0)
        )

        table = ttk.Frame(self.window)
        table.pack(fill=tk.BOTH, expand=True, padx=8)
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        columns = ("source", "owner", "module", "grade", "water")
        self.tree = ttk.Treeview(table, columns=columns, show="headings", selectmode="browse")
        for column, label, width, anchor in (
            ("source", "Type", 75, tk.W),
            ("owner", "Owner", 190, tk.W),
            ("module", "Module / Structure", 270, tk.W),
            ("grade", "Grade", 55, tk.CENTER),
            ("water", "Stored Water (mL)", 125, tk.E),
        ):
            self.tree.heading(column, text=label)
            self.tree.column(
                column,
                width=width,
                minwidth=width,
                stretch=column == "module",
                anchor=anchor,
            )
        scrollbar = ttk.Scrollbar(table, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.tree.bind("<Double-1>", lambda _event: self._edit_selected())

        self.storages: dict[str, WaterStorage] = {}
        self._populate()

    def _populate(self, selected_key: tuple[str, int] | None = None) -> None:
        for row_id in self.tree.get_children():
            self.tree.delete(row_id)
        self.storages.clear()
        records = self.save.water_storages(self.player_row_id)
        focus_row: str | None = None
        for record in records:
            source_label = "Vehicle" if record.source_kind == "vehicle_module" else "Base"
            owner_label = f"{record.owner_kind} #{record.owner_id}"
            module_label = self.names(record.module_template_id)
            grade_label = str(record.quality_level) if record.quality_level else "—"
            row_id = self.tree.insert(
                "",
                tk.END,
                values=(
                    source_label,
                    owner_label,
                    module_label,
                    grade_label,
                    f"{record.water_stored:,}",
                ),
            )
            self.storages[row_id] = record
            if selected_key == (record.source_kind, record.storage_id):
                focus_row = row_id
        if records:
            target = focus_row or self.tree.get_children()[0]
            self.tree.selection_set(target)
            self.tree.focus(target)
            self.set_water_button.configure(state=tk.NORMAL)
        else:
            self.set_water_button.configure(state=tk.DISABLED)

    def _edit_selected(self) -> None:
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo(
                "Select water storage",
                "Select a vehicle water module or base cistern first.",
                parent=self.window,
            )
            return
        record = self.storages[selected[0]]
        value = simpledialog.askinteger(
            "Set stored water",
            f"Stored water (mL) for {record.owner_kind} #{record.owner_id}\n"
            f"({self.names(record.module_template_id)}):",
            initialvalue=record.water_stored,
            minvalue=0,
            maxvalue=MAX_WATER_STORAGE_AMOUNT,
            parent=self.window,
        )
        if value is None:
            return
        try:
            changed = self.save.update_water_storage(record, value)
        except SaveError as exc:
            messagebox.showerror("Could not update water storage", str(exc), parent=self.window)
            return
        self._populate(selected_key=(record.source_kind, record.storage_id))
        if changed:
            self.on_change()
