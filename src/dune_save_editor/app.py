from __future__ import annotations

import json
import os
import queue
import threading
import tkinter as tk
import webbrowser
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any

from dune_save_editor import __version__
from dune_save_editor.catalog import (
    CatalogItem,
    fresh_item_stats,
    item_capacity_spec,
    load_catalog,
)
from dune_save_editor.dialogs import (
    DARK_COLORS,
    BackupsDialog,
    ModsDialog,
    ScrollFrame,
    tip,
)
from dune_save_editor.loadouts import (
    delete_inventory_preset,
    load_augment_catalog,
    load_inventory_presets,
    restore_backup,
    save_inventory_preset,
    serialize_inventory_preset_items,
)
from dune_save_editor.quests import (
    QuestNode,
    all_quests_completion_plan,
    load_quest_catalog,
    quest_completion_plan,
)
from dune_save_editor.research import (
    CATEGORY_LABELS,
    RESEARCH_CATEGORIES,
    TIER_LABELS,
    ResearchNode,
    load_blueprint_catalog,
    load_research_catalog,
)
from dune_save_editor.save_file import (
    HOTBAR_INVENTORY_TYPE,
    MAX_BLUEPRINT_USES,
    MAX_WATER_STORAGE_AMOUNT,
    DuneSave,
    Inventory,
    InventoryItem,
    JourneyState,
    SaveError,
    WaterStorage,
)
from dune_save_editor.save_locations import detect_save_locations
from dune_save_editor.specialization import load_specialization_catalog, total_bonuses
from dune_save_editor.stats import (
    CHARACTER_STATS,
    SPECIALIZATION_TRACKS,
    faction_minimum_reputation,
)
from dune_save_editor.update_check import RELEASES_PAGE_URL, ReleaseInfo, check_for_update

ASSET_DIRECTORY = Path(__file__).with_name("assets")
ALL_CATEGORIES = "All categories"
ALL_GRADES = "All grades"
UNALIGNED_FACTION = "None (Unaligned)"
RESEARCH_CATEGORY_LABELS = tuple(CATEGORY_LABELS.get(name, name) for name in RESEARCH_CATEGORIES)
CATALOG_COLUMN_DEFINITIONS = (
    ("name", "Name", 190),
    ("template", "Template ID", 170),
    ("category", "Category", 120),
    ("grade", "Grade", 52),
    ("stack", "Max Stack", 70),
    ("weight", "Weight", 65),
)
INVENTORY_COLUMN_DEFINITIONS = (
    ("slot", "Slot", 48),
    ("name", "Name", 170),
    ("template", "Template ID", 150),
    ("category", "Category", 105),
    ("quantity", "Qty", 55),
    ("quality", "Grade", 58),
    ("durability", "Durability (Current/Max)", 145),
    ("capacity", "Capacity (Current/Max)", 155),
    ("weight", "Unit Weight", 78),
    ("total_weight", "Stack Weight", 85),
)


def grade_matches(selection: str, quality_level: int) -> bool:
    """True when a grade filter choice ('All grades', 'Base (0)', '1'..'5') allows the level."""
    if selection == ALL_GRADES:
        return True
    return quality_level == (0 if selection.startswith("Base") else int(selection))


def _display_number(value: float) -> str:
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def catalog_item_for_template(
    catalog_by_id: Mapping[str, CatalogItem], template_id: str
) -> CatalogItem | None:
    """Find catalog metadata without assuming save-file identifier capitalization."""

    return catalog_by_id.get(template_id) or catalog_by_id.get(template_id.casefold())


def inventory_weight_summary(
    inventory: Inventory,
    records: Iterable[InventoryItem],
    catalog_by_id: Mapping[str, CatalogItem],
) -> str:
    known_weight = 0.0
    unknown_stacks = 0
    for record in records:
        item = catalog_item_for_template(catalog_by_id, record.template_id)
        if item is None:
            unknown_stacks += 1
        else:
            known_weight += item.item_size * record.stack_size

    if inventory.max_item_volume is None:
        maximum = "not stored"
    elif inventory.max_item_volume < 0 or (
        inventory.inventory_type == HOTBAR_INVENTORY_TYPE and inventory.max_item_volume == 0
    ):
        maximum = "unlimited"
    else:
        maximum = _display_number(inventory.max_item_volume)
    load_kind = "Known load" if unknown_stacks else "Estimated load"
    unknown = f" (+{unknown_stacks} unlisted stacks)" if unknown_stacks else ""
    return (
        f"Max inventory weight: {maximum}  •  {load_kind}: {_display_number(known_weight)}{unknown}"
    )


def visible_catalog_columns(selections: Mapping[str, bool]) -> tuple[str, ...]:
    return tuple(
        column for column, _label, _width in CATALOG_COLUMN_DEFINITIONS if selections.get(column)
    )


def visible_inventory_columns(selections: Mapping[str, bool]) -> tuple[str, ...]:
    return tuple(
        column for column, _label, _width in INVENTORY_COLUMN_DEFINITIONS if selections.get(column)
    )


def effective_max_durability(
    record: InventoryItem, catalog_item: CatalogItem | None
) -> float | None:
    stored = record.stored_max_durability
    if stored is not None and stored > 0:
        return stored
    if catalog_item is not None and catalog_item.max_durability > 0:
        return catalog_item.max_durability
    return None


def durability_summary(record: InventoryItem, catalog_item: CatalogItem | None) -> str:
    current = record.durability
    maximum = effective_max_durability(record, catalog_item)
    if current is None and maximum is None:
        return ""
    current_text = "—" if current is None else _display_number(current)
    maximum_text = "?" if maximum is None else _display_number(maximum)
    return f"{current_text}/{maximum_text}"


def capacity_summary(record: InventoryItem) -> str:
    spec = item_capacity_spec(record.template_id)
    if spec is not None:
        current = record.fillable_amount if spec.kind == "fillable" else record.fuel_amount
        current_val = 0.0 if current is None else current
        unit = f" {spec.unit}" if spec.unit else ""
        label = record.fillable_type or spec.resource_type
        return (
            f"{_display_number(current_val)}/{_display_number(spec.max_capacity)}{unit} ({label})"
        )
    if record.fillable_amount is not None:
        label = f" ({record.fillable_type})" if record.fillable_type else ""
        return f"{_display_number(record.fillable_amount)}/? mL{label}"
    if record.fuel_amount is not None:
        return f"{_display_number(record.fuel_amount)}/? (Fuel)"
    return ""


def resolved_add_grade(item: CatalogItem, selected_grade: int, always_max_grade: bool) -> int:
    """Return the quality grade to use when adding a catalog item."""
    if always_max_grade and item.quality_levels:
        return max(item.quality_levels)
    return selected_grade


@dataclass(frozen=True, slots=True)
class CatalogChoice:
    item: CatalogItem
    quality_level: int = 0

    @property
    def display_name(self) -> str:
        if self.quality_level:
            return f"{self.item.display_name} Grade {self.quality_level}"
        return self.item.display_name

    @property
    def search_text(self) -> str:
        grade = f" grade {self.quality_level}" if self.quality_level else ""
        return f"{self.item.search_text}{grade}"


class SaveEditorApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"Dune: Awakening Save Editor — v{__version__}")
        self.root.geometry("1220x760")
        self.root.minsize(640, 420)
        self._configure_theme()
        self.app_icon_image: tk.PhotoImage | None = None
        self.toolbar_logo_image: tk.PhotoImage | None = None
        self.welcome_logo_image: tk.PhotoImage | None = None
        self._load_brand_assets()

        self.save: DuneSave | None = None
        self.player_row_id: int | None = None
        self.inventory: Inventory | None = None
        self.inventories: list[Inventory] = []
        self.water_storages: list[WaterStorage] = []
        self.inventory_choices: dict[str, Inventory] = {}
        self.inventory_rows: dict[str, InventoryItem] = {}
        self.catalog = load_catalog()
        self.catalog_by_id = {item.template_id.casefold(): item for item in self.catalog}
        self.catalog_choices = tuple(
            CatalogChoice(item, quality_level)
            for item in self.catalog
            for quality_level in (0, *item.quality_levels)
        )
        self.catalog_rows: dict[str, CatalogChoice] = {}
        self.catalog_categories = (
            ALL_CATEGORIES,
            *sorted({item.category for item in self.catalog}, key=str.casefold),
        )
        self.augment_catalog = load_augment_catalog()
        self.specialization_catalog = load_specialization_catalog()
        self.research_catalog = load_research_catalog()
        self.blueprint_catalog = load_blueprint_catalog()
        self.catalog_grade = tk.StringVar(value=ALL_GRADES)
        self.always_max_grade = tk.BooleanVar(value=True)
        self.inventory_category = tk.StringVar(value=ALL_CATEGORIES)
        self.inventory_grade = tk.StringVar(value=ALL_GRADES)
        self.grade_choices = (ALL_GRADES, "Base (0)", "1", "2", "3", "4", "5")
        self.quests = load_quest_catalog()
        self.quest_by_id = {quest.node_id: quest for quest in self.quests}
        self.quest_rows: dict[str, QuestNode] = {}
        self.quest_states: dict[str, JourneyState] = {}
        self.quest_search = tk.StringVar()
        self.quest_category = tk.StringVar(value="All quest types")
        self.quest_status = tk.StringVar(value="All states")
        self.quest_categories = (
            "All quest types",
            *sorted({quest.category for quest in self.quests}, key=str.casefold),
        )

        self.status_text = tk.StringVar(
            value=(
                f"Ready — {len(self.catalog_choices):,} item choices from "
                f"{len(self.catalog):,} unique template IDs"
            )
        )
        self.path_text = tk.StringVar(value="No save open")
        self.inventory_search = tk.StringVar()
        self.inventory_choice = tk.StringVar()
        self.inventory_presets: dict[str, list[dict[str, Any]]] = {}
        self.inventory_preset_choice = tk.StringVar()
        self.inventory_weight_text = tk.StringVar(value="Max inventory weight: —")
        self.inventory_column_variables = {
            column: tk.BooleanVar(value=True)
            for column, _label, _width in INVENTORY_COLUMN_DEFINITIONS
        }
        self.catalog_search = tk.StringVar()
        self.catalog_category = tk.StringVar(value=ALL_CATEGORIES)
        self.catalog_count_text = tk.StringVar()
        self.catalog_column_variables = {
            column: tk.BooleanVar(value=True)
            for column, _label, _width in CATALOG_COLUMN_DEFINITIONS
        }
        self.tree_sorts: dict[ttk.Treeview, tuple[str, bool]] = {}
        self._debounce_jobs: dict[Callable[[], None], str] = {}
        self.catalog_sort_column = "category"
        self.catalog_sort_reverse = False
        self.quantity = tk.IntVar(value=1)
        self.stat_variables: dict[str, tk.StringVar | tk.BooleanVar] = {}
        self.stat_widgets: dict[str, ttk.Widget] = {}
        self.available_stat_keys: set[str] = set()
        self.progression_variables: dict[str, tk.StringVar] = {}
        self.progression_widgets: dict[str, ttk.Entry] = {}
        self.progression_available = False
        self.estimated_level_text = tk.StringVar(value="—")
        self.skill_keys_text = tk.StringVar(value="—")
        self.unlock_all_skill_trees_buttons: list[ttk.Button] = []
        self.specialization_variables: dict[int, tuple[tk.StringVar, tk.StringVar]] = {}
        self.faction_variables: dict[int, tuple[tk.StringVar, tk.StringVar]] = {}
        self._update_results: queue.SimpleQueue[ReleaseInfo | None] = queue.SimpleQueue()

        self._build_ui()
        self._populate_catalog()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind_all("<Control-s>", lambda _event: self.save_changes())
        self.root.bind_all("<Control-o>", lambda _event: self.open_save())
        self.root.after(300, self._start_update_check)

    def _load_brand_assets(self) -> None:
        try:
            self.app_icon_image = tk.PhotoImage(
                master=self.root,
                file=str(ASSET_DIRECTORY / "app_icon.png"),
            )
            self.root.iconphoto(True, self.app_icon_image)
        except tk.TclError:
            self.app_icon_image = None

        if os.name == "nt":
            try:
                self.root.iconbitmap(str(ASSET_DIRECTORY / "app_icon.ico"))
            except tk.TclError:
                pass

        try:
            logo = tk.PhotoImage(
                master=self.root,
                file=str(ASSET_DIRECTORY / "app_logo.png"),
            )
            self.toolbar_logo_image = logo.subsample(8, 8)
            self.welcome_logo_image = logo.subsample(3, 3)
        except tk.TclError:
            self.toolbar_logo_image = None

    def _configure_theme(self) -> None:
        colors = DARK_COLORS
        self.root.configure(background=colors["background"])
        self.root.option_add("*Font", "{Segoe UI} 10")
        self.root.option_add("*Background", colors["background"])
        self.root.option_add("*Foreground", colors["text"])
        self.root.option_add("*Entry.Background", colors["field"])
        self.root.option_add("*Entry.Foreground", colors["text"])
        self.root.option_add("*Entry.InsertBackground", colors["text"])
        self.root.option_add("*selectBackground", colors["accent_dark"])
        self.root.option_add("*selectForeground", colors["text"])

        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        style.configure(
            ".",
            background=colors["background"],
            foreground=colors["text"],
            bordercolor=colors["border"],
            darkcolor=colors["background"],
            lightcolor=colors["surface_raised"],
            troughcolor=colors["field"],
            focuscolor=colors["accent"],
        )
        style.configure("TFrame", background=colors["background"])
        style.configure("TLabel", background=colors["background"], foreground=colors["text"])
        style.configure("Muted.TLabel", background=colors["background"], foreground=colors["muted"])
        style.configure(
            "Warning.TLabel", background=colors["background"], foreground=colors["warning"]
        )
        style.configure("Header.TFrame", background=colors["surface"])
        style.configure("Header.TLabel", background=colors["surface"], foreground=colors["text"])
        style.configure(
            "HeaderMuted.TLabel", background=colors["surface"], foreground=colors["muted"]
        )
        style.configure(
            "Dirty.TLabel",
            background=colors["accent_dark"],
            foreground=colors["accent_active"],
            padding=(8, 2),
        )
        style.configure(
            "Intro.TLabel",
            background=colors["background"],
            foreground=colors["muted"],
        )
        style.configure(
            "Status.TLabel",
            background=colors["surface"],
            foreground=colors["muted"],
            bordercolor=colors["border"],
            relief=tk.FLAT,
        )
        style.configure(
            "TLabelframe",
            background=colors["background"],
            bordercolor=colors["border"],
            darkcolor=colors["background"],
            lightcolor=colors["background"],
            relief=tk.SOLID,
        )
        style.configure(
            "TLabelframe.Label",
            background=colors["background"],
            foreground=colors["accent_active"],
            font=("Segoe UI Semibold", 10),
        )
        style.configure(
            "TButton",
            background=colors["surface_raised"],
            foreground=colors["text"],
            bordercolor=colors["border"],
            focusthickness=2,
            focuscolor=colors["accent"],
            padding=(10, 6),
        )
        style.map(
            "TButton",
            background=[("pressed", colors["accent_dark"]), ("active", colors["border"])],
            foreground=[("disabled", colors["muted"])],
            bordercolor=[("focus", colors["accent"])],
        )
        style.configure(
            "Accent.TButton",
            background=colors["accent"],
            foreground=colors["field"],
            bordercolor=colors["accent"],
            font=("Segoe UI Semibold", 10),
        )
        style.map(
            "Accent.TButton",
            background=[
                ("disabled", colors["surface_raised"]),
                ("pressed", colors["accent_dark"]),
                ("active", colors["accent_active"]),
            ],
            foreground=[("disabled", colors["muted"]), ("pressed", colors["text"])],
            bordercolor=[("focus", colors["text"])],
        )
        style.configure("Accent.TButton", focuscolor=colors["field"])
        style.configure("Compact.TButton", padding=(4, 6))
        style.configure("Compact.Danger.TButton", padding=(4, 6))
        style.configure(
            "Danger.TButton",
            background=colors["danger"],
            foreground=colors["text"],
            bordercolor=colors["danger"],
        )
        style.map(
            "Danger.TButton",
            background=[("pressed", colors["danger"]), ("active", colors["danger_active"])],
            bordercolor=[("focus", colors["text"])],
        )
        style.configure("Danger.TButton", focuscolor=colors["text"])
        for widget_style in ("TEntry", "TSpinbox", "TCombobox"):
            style.configure(
                widget_style,
                fieldbackground=colors["field"],
                foreground=colors["text"],
                insertcolor=colors["text"],
                bordercolor=colors["field_border"],
                lightcolor=colors["field_border"],
                darkcolor=colors["field_border"],
                padding=5,
            )
            style.map(
                widget_style,
                fieldbackground=[
                    ("disabled", colors["surface"]),
                    ("readonly", colors["surface"]),
                ],
                foreground=[("disabled", colors["muted"])],
                bordercolor=[("focus", colors["accent"])],
            )
        style.configure(
            "Treeview",
            background=colors["field"],
            fieldbackground=colors["field"],
            foreground=colors["text"],
            bordercolor=colors["border"],
            rowheight=round(28 * self.root.tk.call("tk", "scaling") / (96 / 72)),
        )
        style.map(
            "Treeview",
            background=[("selected", colors["accent_dark"])],
            foreground=[("selected", colors["text"])],
        )
        style.configure(
            "Treeview.Heading",
            background=colors["surface_raised"],
            foreground=colors["accent_active"],
            bordercolor=colors["border"],
            relief=tk.FLAT,
            padding=(6, 7),
            font=("Segoe UI Semibold", 9),
        )
        style.map(
            "Treeview.Heading",
            background=[("active", colors["border"])],
            foreground=[("active", colors["text"])],
        )
        # Pages are listed in a sidebar on the left, like most modern desktop tools.
        style.configure(
            "TNotebook",
            background=colors["surface"],
            bordercolor=colors["surface"],
            lightcolor=colors["surface"],
            darkcolor=colors["surface"],
            tabposition="wn",
            tabmargins=(0, 8, 0, 0),
        )
        style.configure(
            "TNotebook.Tab",
            background=colors["surface"],
            foreground=colors["muted"],
            bordercolor=colors["surface"],
            lightcolor=colors["surface"],
            darkcolor=colors["surface"],
            padding=(18, 10),
            width=14,
            font=("Segoe UI Semibold", 10),
        )
        style.map(
            "TNotebook.Tab",
            background=[
                ("selected", colors["surface_raised"]),
                ("active", colors["surface_raised"]),
            ],
            foreground=[
                ("selected", colors["accent_active"]),
                ("active", colors["text"]),
            ],
            bordercolor=[("selected", colors["surface_raised"])],
            lightcolor=[("selected", colors["surface_raised"])],
            expand=[("selected", (0, 0, 0, 0))],
            padding=[("selected", (18, 10))],
        )
        style.configure("TCheckbutton", background=colors["background"], foreground=colors["text"])
        style.map(
            "TCheckbutton",
            background=[("active", colors["background"])],
            foreground=[("disabled", colors["muted"])],
            indicatorcolor=[
                ("selected", colors["accent"]),
                ("!selected", colors["field"]),
            ],
        )
        for scrollbar_style in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
            style.configure(
                scrollbar_style,
                background=colors["surface_raised"],
                troughcolor=colors["field"],
                bordercolor=colors["background"],
                arrowcolor=colors["muted"],
            )
            style.map(scrollbar_style, background=[("active", colors["border"])])
        style.configure("TPanedwindow", background=colors["background"], sashrelief=tk.FLAT)

    def _build_ui(self) -> None:
        header = ttk.Frame(self.root, padding=(14, 10), style="Header.TFrame")
        header.pack(fill=tk.X)
        if self.toolbar_logo_image is not None:
            ttk.Label(header, image=self.toolbar_logo_image, style="Header.TLabel").pack(
                side=tk.LEFT, padx=(0, 10)
            )
        self.dirty_label = ttk.Label(
            header, text="Unsaved changes", style="Dirty.TLabel", font=("Segoe UI Semibold", 9)
        )

        # Right to left, so the primary action sits at the far right.
        self.save_button = ttk.Button(
            header,
            text="Save Changes",
            command=self.save_changes,
            state=tk.DISABLED,
            style="Accent.TButton",
        )
        self.save_button.pack(side=tk.RIGHT)
        self.open_button = ttk.Button(header, text="Open game.db…", command=self.open_save)
        self.open_button.pack(side=tk.RIGHT, padx=(0, 8))
        tip(self.open_button, "Open a Steam or Xbox save file (Ctrl+O).")
        self.backups_button = ttk.Button(
            header, text="Backups…", command=self.show_backups, state=tk.DISABLED
        )
        self.backups_button.pack(side=tk.RIGHT, padx=(0, 8))
        tip(
            self.backups_button,
            "Every save makes a backup first. Use this to restore an earlier one.",
        )
        tip(
            self.save_button,
            "Writes your edits to the save (Ctrl+S). A backup is made automatically.",
        )
        # Packed after the buttons so the title and a long path give way before they do.
        self.title_label = ttk.Label(
            header,
            text="Dune: Awakening Save Editor",
            style="Header.TLabel",
            font=("Segoe UI Semibold", 12),
        )
        self.title_label.pack(side=tk.LEFT)
        header.bind("<Configure>", self._fit_header)
        self.path_label = ttk.Label(header, textvariable=self.path_text, style="HeaderMuted.TLabel")
        self.path_label.pack(side=tk.LEFT, padx=(16, 0))
        tip(self.path_label, "The save file you are editing.")
        # Every edit reports itself through the status bar, so it also refreshes the save state.
        self.status_text.trace_add("write", lambda *_: self._refresh_save_state())

        status = ttk.Label(
            self.root,
            textvariable=self.status_text,
            anchor=tk.W,
            padding=(14, 7),
            style="Status.TLabel",
        )
        status.pack(fill=tk.X, side=tk.BOTTOM)
        ttk.Label(
            self.root,
            text="Close the game before opening or saving. Edits stay in memory until you save.",
            style="Warning.TLabel",
            padding=(14, 6),
        ).pack(fill=tk.X, side=tk.BOTTOM)

        self.welcome = self._build_welcome(self.root)
        self.welcome.pack(fill=tk.BOTH, expand=True)

        self.navigation = ttk.Notebook(self.root)
        pages = (
            ("Inventory", 12, (720, 420), self._build_inventory_page),
            ("Water Storage", 12, (700, 420), self._build_water_storage_page),
            ("Character", 16, None, self._build_stats_page),
            ("Specializations", 16, None, self._build_specializations_page),
            ("Factions", 16, None, self._build_factions_page),
            ("Quests", 12, (700, 420), self._build_quests_page),
            ("Research", 12, (700, 420), self._build_unlocks_page),
        )
        for title, padding, min_size, build in pages:
            # Each page scrolls like a web page when the window is smaller than its content.
            page = ScrollFrame(self.navigation, DARK_COLORS["background"], padding, min_size)
            self.navigation.add(page, text=title)
            build(page.body)

    def _build_welcome(self, parent: tk.Misc) -> ttk.Frame:
        """First screen: until a save is open, the only useful step is opening one."""
        welcome = ttk.Frame(parent)
        center = ttk.Frame(welcome)
        center.place(relx=0.5, rely=0.45, anchor=tk.CENTER)
        if self.welcome_logo_image is not None:
            ttk.Label(center, image=self.welcome_logo_image).pack(pady=(0, 12))
        ttk.Label(
            center, text="Open a save to start editing", font=("Segoe UI Semibold", 18)
        ).pack()
        ttk.Label(
            center,
            text=(
                "Pick the game.db of your solo world. The editor finds the Steam\n"
                "and Xbox / Game Pass save folders and lets you choose between them."
            ),
            style="Intro.TLabel",
            justify=tk.CENTER,
        ).pack(pady=(8, 18))
        ttk.Button(
            center, text="Open game.db…", command=self.open_save, style="Accent.TButton"
        ).pack(ipadx=18, ipady=2)
        ttk.Label(
            center,
            text=(
                f"Inventory, character, specializations, factions, quests and research.  "
                f"{len(self.catalog):,} items in the catalog."
            ),
            style="Intro.TLabel",
        ).pack(pady=(18, 0))
        return welcome

    def _debounce(self, action: Callable[[], None]) -> None:
        """Run a heavy refilter once typing pauses instead of on every key."""
        pending = self._debounce_jobs.pop(action, None)
        if pending:
            self.root.after_cancel(pending)
        self._debounce_jobs[action] = self.root.after(200, action)

    @staticmethod
    def _wrap_inventory_actions(event: tk.Event) -> None:
        # Two rows of four when there is room, otherwise three per row so labels never clip.
        per_row = 4 if event.width >= 480 else 3
        buttons = event.widget.winfo_children()
        last_row = (len(buttons) - 1) // per_row
        if buttons[-1].grid_info() and int(buttons[-1].grid_info()["row"]) == last_row:
            return  # already laid out for this width
        for index, button in enumerate(buttons):
            row, column = divmod(index, per_row)
            button.grid(
                row=row, column=column, sticky=tk.EW, padx=(0 if column == 0 else 6, 0),
                pady=(0 if row == 0 else 6, 0),
            )  # fmt: skip
        for column in range(4):
            event.widget.columnconfigure(column, weight=1 if column < per_row else 0)

    def _fit_header(self, event: tk.Event) -> None:
        # Narrow windows drop the title instead of clipping it or the buttons.
        if event.width < 760 and self.title_label.winfo_manager():
            self.title_label.pack_forget()
        elif event.width >= 760 and not self.title_label.winfo_manager():
            self.title_label.pack(side=tk.LEFT, before=self.path_label)

    def _refresh_save_state(self) -> None:
        for button in (self.save_button, self.backups_button):
            button.configure(state=tk.NORMAL if self.save else tk.DISABLED)
        has_inventory = bool(self.save and self.inventory)
        self.save_preset_button.configure(state=tk.NORMAL if has_inventory else tk.DISABLED)
        self.add_preset_button.configure(
            state=tk.NORMAL if has_inventory and self.inventory_presets else tk.DISABLED
        )
        dirty = bool(self.save and self.save.dirty)
        if dirty:
            self.dirty_label.pack(side=tk.LEFT, padx=(12, 0), before=self.path_label)
        else:
            self.dirty_label.pack_forget()

    def _build_inventory_page(self, parent: ttk.Frame) -> None:
        selector = ttk.Frame(parent, padding=(0, 8, 0, 8))
        selector.pack(fill=tk.X)
        ttk.Label(selector, text="Edit inventory:").pack(side=tk.LEFT, padx=(8, 0))
        ttk.Label(
            selector,
            textvariable=self.inventory_weight_text,
            style="Muted.TLabel",
        ).pack(side=tk.RIGHT, padx=(8, 8))
        self.inventory_selector = ttk.Combobox(
            selector,
            textvariable=self.inventory_choice,
            state=tk.DISABLED,
            width=48,
        )
        self.inventory_selector.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 8))
        self.inventory_selector.bind("<<ComboboxSelected>>", self._select_inventory)

        preset_bar = ttk.Frame(parent, padding=(0, 0, 0, 8))
        preset_bar.pack(fill=tk.X)
        ttk.Label(preset_bar, text="Item preset:").pack(side=tk.LEFT, padx=(8, 0))
        self.inventory_preset_selector = ttk.Combobox(
            preset_bar,
            textvariable=self.inventory_preset_choice,
            state="readonly",
            width=30,
        )
        self.inventory_preset_selector.pack(side=tk.LEFT, padx=(8, 8))
        tip(
            self.inventory_preset_selector,
            "Saved item combinations on this computer (vehicle kits, armor sets, "
            "weapons with mods).",
        )
        self.add_preset_button = ttk.Button(
            preset_bar,
            text="Add Preset",
            command=self.apply_inventory_preset,
            style="Accent.TButton",
            state=tk.DISABLED,
        )
        self.add_preset_button.pack(side=tk.LEFT)
        tip(
            self.add_preset_button,
            "Adds all items from the selected preset into the current inventory.",
        )
        self.save_preset_button = ttk.Button(
            preset_bar,
            text="Save Preset As…",
            command=self.save_inventory_preset_as,
            state=tk.DISABLED,
        )
        self.save_preset_button.pack(side=tk.LEFT, padx=(6, 0))
        tip(
            self.save_preset_button,
            "Saves the selected inventory items (or all items if none are selected) "
            "as a reusable preset, keeping grades, mods, and water/blood/fuel levels.",
        )
        self.delete_preset_button = ttk.Button(
            preset_bar,
            text="Delete Preset",
            command=self.delete_selected_inventory_preset,
            state=tk.DISABLED,
        )
        self.delete_preset_button.pack(side=tk.LEFT, padx=(6, 0))
        tip(self.delete_preset_button, "Deletes the selected item preset from this computer.")
        self._refresh_inventory_presets()

        panes = ttk.Panedwindow(parent, orient=tk.HORIZONTAL)
        panes.pack(fill=tk.BOTH, expand=True)
        left = ttk.Labelframe(panes, text="Selected Inventory", padding=8)
        right = ttk.Labelframe(panes, text="Item Catalog", padding=8)
        panes.add(left, weight=1)
        panes.add(right, weight=1)

        inventory_filter = ttk.Frame(left)
        inventory_filter.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(inventory_filter, text="Filter:").pack(side=tk.LEFT)
        self.inventory_columns_button = ttk.Menubutton(inventory_filter, text="Columns")
        self.inventory_columns_button.pack(side=tk.RIGHT, padx=(8, 0))
        self.inventory_columns_menu = tk.Menu(
            self.inventory_columns_button,
            tearoff=False,
            background=DARK_COLORS["surface_raised"],
            foreground=DARK_COLORS["text"],
            activebackground=DARK_COLORS["accent_dark"],
            activeforeground=DARK_COLORS["text"],
            selectcolor=DARK_COLORS["field"],
        )
        for column, label, _width in INVENTORY_COLUMN_DEFINITIONS:
            self.inventory_columns_menu.add_checkbutton(
                label=label,
                variable=self.inventory_column_variables[column],
                command=self._apply_inventory_columns,
            )
        self.inventory_columns_button.configure(menu=self.inventory_columns_menu)
        entry = ttk.Entry(inventory_filter, textvariable=self.inventory_search)
        entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))
        self.inventory_search.trace_add(
            "write", lambda *_: self._debounce(self._populate_inventory)
        )

        inv_filter2 = ttk.Frame(left)
        inv_filter2.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(inv_filter2, text="Category:").pack(side=tk.LEFT)
        inv_category_box = ttk.Combobox(
            inv_filter2,
            textvariable=self.inventory_category,
            values=self.catalog_categories,
            state="readonly",
            width=14,
        )
        inv_category_box.pack(side=tk.LEFT, padx=(6, 10))
        ttk.Label(inv_filter2, text="Grade:").pack(side=tk.LEFT)
        inv_grade_box = ttk.Combobox(
            inv_filter2,
            textvariable=self.inventory_grade,
            values=self.grade_choices,
            state="readonly",
            width=10,
        )
        inv_grade_box.pack(side=tk.LEFT, padx=6)
        for box in (inv_category_box, inv_grade_box):
            box.bind("<<ComboboxSelected>>", lambda _event: self._populate_inventory())
        tip(inv_grade_box, "Show only items of one grade (tier).")

        inv_actions = ttk.Frame(left)
        inv_actions.pack(side=tk.BOTTOM, fill=tk.X, pady=(8, 0))
        for text, command, hint, style in (
            (
                "Quantity…",
                self.edit_quantity,
                "Hold Ctrl or Shift to select several stacks, then set one quantity. "
                "Double-clicking a row does the same.",
                "Compact.TButton",
            ),
            (
                "Fill to Max",
                self.fill_to_max_stack,
                "Raises every selected stack to its maximum stack size.",
                "Compact.TButton",
            ),
            (
                "Mods…",
                self.edit_mods,
                "Attach Grade 1-5 mods to the selected weapon or armor, or use a preset.",
                "Compact.TButton",
            ),
            (
                "Durability…",
                self.edit_durability,
                "Change the durability of the selected items.",
                "Compact.TButton",
            ),
            (
                "Capacity…",
                self.edit_capacity,
                "Set the water, blood, or fuel amount inside the selected container item.",
                "Compact.TButton",
            ),
            (
                "Refill to Max",
                self.refill_to_max,
                "Refills selected water, blood, or fuel container items to maximum capacity.",
                "Compact.TButton",
            ),
            (
                "Max Grade",
                self.upgrade_to_max_grade,
                "Upgrades selected graded gear to its maximum grade (Grade 5). "
                "Ungraded items are unchanged.",
                "Compact.TButton",
            ),
            (
                "Remove",
                self.remove_item,
                "Removes the selected stack (Delete key).",
                "Compact.Danger.TButton",
            ),
        ):
            button = ttk.Button(inv_actions, text=text, command=command, style=style)
            tip(button, hint)
        inv_actions.bind("<Configure>", self._wrap_inventory_actions)

        inv_columns = tuple(column for column, _label, _width in INVENTORY_COLUMN_DEFINITIONS)
        inventory_table = ttk.Frame(left)
        inventory_table.pack(fill=tk.BOTH, expand=True)
        inventory_table.columnconfigure(0, weight=1)
        inventory_table.rowconfigure(0, weight=1)
        self.inventory_tree = ttk.Treeview(
            inventory_table, columns=inv_columns, show="headings", selectmode="extended"
        )
        for column, label, width in INVENTORY_COLUMN_DEFINITIONS:
            self.inventory_tree.heading(
                column, text=label, command=lambda c=column: self._sort_tree(self.inventory_tree, c)
            )
            self.inventory_tree.column(column, width=width, minwidth=width, stretch=False)
        inv_vertical_scroll = ttk.Scrollbar(
            inventory_table, orient=tk.VERTICAL, command=self.inventory_tree.yview
        )
        self.inventory_horizontal_scroll = ttk.Scrollbar(
            inventory_table, orient=tk.HORIZONTAL, command=self.inventory_tree.xview
        )
        self.inventory_tree.configure(
            yscrollcommand=inv_vertical_scroll.set,
            xscrollcommand=self.inventory_horizontal_scroll.set,
        )
        self.inventory_tree.grid(row=0, column=0, sticky="nsew")
        inv_vertical_scroll.grid(row=0, column=1, sticky="ns")
        self.inventory_horizontal_scroll.grid(row=1, column=0, sticky="ew")
        self.inventory_tree.bind("<Double-1>", lambda _event: self.edit_quantity())
        self.inventory_tree.bind("<Delete>", lambda _event: self.remove_item())
        self._apply_inventory_columns()

        catalog_filter = ttk.Frame(right)
        catalog_filter.pack(fill=tk.X, pady=(0, 6))
        search_row = ttk.Frame(catalog_filter)
        search_row.pack(fill=tk.X)
        ttk.Label(search_row, text="Search:").pack(side=tk.LEFT)
        catalog_entry = ttk.Entry(search_row, textvariable=self.catalog_search)
        catalog_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))
        self.catalog_search.trace_add("write", lambda *_: self._debounce(self._populate_catalog))

        category_row = ttk.Frame(catalog_filter)
        category_row.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(category_row, text="Category:").pack(side=tk.LEFT)
        category_box = ttk.Combobox(
            category_row,
            textvariable=self.catalog_category,
            values=self.catalog_categories,
            state="readonly",
            width=18,
        )
        category_box.pack(side=tk.LEFT, padx=(6, 10))
        category_box.bind("<<ComboboxSelected>>", lambda _event: self._populate_catalog())
        ttk.Label(category_row, text="Grade:").pack(side=tk.LEFT)
        grade_box = ttk.Combobox(
            category_row,
            textvariable=self.catalog_grade,
            values=self.grade_choices,
            state="readonly",
            width=10,
        )
        grade_box.pack(side=tk.LEFT, padx=(6, 10))
        grade_box.bind("<<ComboboxSelected>>", lambda _event: self._populate_catalog())
        max_grade_check = ttk.Checkbutton(
            category_row,
            text="Always max grade",
            variable=self.always_max_grade,
        )
        max_grade_check.pack(side=tk.LEFT)
        tip(category_box, "Show only one kind of item, such as Weapons or Armor.")
        tip(grade_box, "Grade is the item tier (1-5). 'Base' is the ungraded version.")
        tip(
            max_grade_check,
            "When checked, adding any graded item uses its highest grade (Grade 5) "
            "regardless of which grade row is selected. Ungraded items stay Grade 0.",
        )
        # In the search row, like the inventory's, so the narrow filter row can't squeeze it out.
        self.catalog_columns_button = ttk.Menubutton(search_row, text="Columns")
        self.catalog_columns_button.pack(side=tk.RIGHT, padx=(8, 0), before=catalog_entry)
        self.catalog_columns_menu = tk.Menu(
            self.catalog_columns_button,
            tearoff=False,
            background=DARK_COLORS["surface_raised"],
            foreground=DARK_COLORS["text"],
            activebackground=DARK_COLORS["accent_dark"],
            activeforeground=DARK_COLORS["text"],
            selectcolor=DARK_COLORS["field"],
        )
        for column, label, _width in CATALOG_COLUMN_DEFINITIONS:
            self.catalog_columns_menu.add_checkbutton(
                label=label,
                variable=self.catalog_column_variables[column],
                command=self._apply_catalog_columns,
            )
        self.catalog_columns_button.configure(menu=self.catalog_columns_menu)

        add_actions = ttk.Frame(right)
        add_actions.pack(side=tk.BOTTOM, fill=tk.X, pady=(8, 0))
        ttk.Label(add_actions, text="Quantity:").pack(side=tk.LEFT)
        ttk.Spinbox(add_actions, from_=1, to=1_000_000, textvariable=self.quantity, width=9).pack(
            side=tk.LEFT, padx=(6, 8)
        )
        add_button = ttk.Button(
            add_actions,
            text="Add to Inventory",
            command=self.add_item,
            style="Accent.TButton",
        )
        # The match count sits here: the filter row above has no room left at narrow widths.
        ttk.Label(add_actions, textvariable=self.catalog_count_text, style="Muted.TLabel").pack(
            side=tk.RIGHT, padx=(8, 0)
        )
        add_button.pack(side=tk.LEFT, fill=tk.X, expand=True)
        tip(add_button, "Adds the selected catalog item to the inventory on the left.")

        cat_columns = tuple(column for column, _label, _width in CATALOG_COLUMN_DEFINITIONS)
        catalog_table = ttk.Frame(right)
        catalog_table.pack(fill=tk.BOTH, expand=True)
        catalog_table.columnconfigure(0, weight=1)
        catalog_table.rowconfigure(0, weight=1)
        self.catalog_tree = ttk.Treeview(catalog_table, columns=cat_columns, show="headings")
        self.catalog_heading_labels: dict[str, str] = {}
        for column, label, width in CATALOG_COLUMN_DEFINITIONS:
            self.catalog_heading_labels[column] = label
            self.catalog_tree.heading(
                column,
                text=label,
                command=lambda selected=column: self._sort_catalog(selected),
            )
            self.catalog_tree.column(column, width=width, minwidth=width, stretch=False)
        cat_vertical_scroll = ttk.Scrollbar(
            catalog_table, orient=tk.VERTICAL, command=self.catalog_tree.yview
        )
        self.catalog_horizontal_scroll = ttk.Scrollbar(
            catalog_table, orient=tk.HORIZONTAL, command=self.catalog_tree.xview
        )
        self.catalog_tree.configure(
            yscrollcommand=cat_vertical_scroll.set,
            xscrollcommand=self.catalog_horizontal_scroll.set,
        )
        self.catalog_tree.grid(row=0, column=0, sticky="nsew")
        cat_vertical_scroll.grid(row=0, column=1, sticky="ns")
        self.catalog_horizontal_scroll.grid(row=1, column=0, sticky="ew")
        self.catalog_tree.bind("<Double-1>", lambda _event: self.add_item())
        self._apply_catalog_columns()

    def _apply_catalog_columns(self) -> None:
        selections = {
            column: variable.get() for column, variable in self.catalog_column_variables.items()
        }
        visible = visible_catalog_columns(selections)
        self.catalog_tree.configure(displaycolumns=visible)
        self.catalog_columns_button.configure(
            text=f"Columns ({len(visible)}/{len(CATALOG_COLUMN_DEFINITIONS)})"
        )

    def _apply_inventory_columns(self) -> None:
        selections = {
            column: variable.get() for column, variable in self.inventory_column_variables.items()
        }
        visible = visible_inventory_columns(selections)
        self.inventory_tree.configure(displaycolumns=visible)
        self.inventory_columns_button.configure(
            text=f"Columns ({len(visible)}/{len(INVENTORY_COLUMN_DEFINITIONS)})"
        )

    def _build_water_storage_page(self, parent: ttk.Frame) -> None:
        ttk.Label(
            parent,
            text=(
                "Stored water (mL) in installed vehicle water storage modules and owned base "
                "water towers and cisterns. Select one or more rows to set their stored water."
            ),
            style="Intro.TLabel",
            wraplength=950,
        ).pack(anchor=tk.W, pady=(0, 10))

        actions = ttk.Frame(parent)
        actions.pack(side=tk.BOTTOM, fill=tk.X, pady=(8, 0))
        self.set_water_storage_button = ttk.Button(
            actions,
            text="Set Water (mL)…",
            command=self.edit_selected_water_storage,
            style="Accent.TButton",
            state=tk.DISABLED,
        )
        self.set_water_storage_button.pack(side=tk.LEFT)
        tip(
            self.set_water_storage_button,
            "Set stored water (mL) for the selected vehicle water module(s) or base cistern(s).",
        )
        self.water_storage_summary = tk.StringVar(value="Open a save to load water storages.")
        ttk.Label(
            actions,
            textvariable=self.water_storage_summary,
            style="Muted.TLabel",
        ).pack(side=tk.RIGHT)

        table = ttk.Frame(parent)
        table.pack(fill=tk.BOTH, expand=True)
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        columns = ("source", "owner", "module", "grade", "water")
        self.water_storage_tree = ttk.Treeview(
            table, columns=columns, show="headings", selectmode="extended"
        )
        for column, label, width, anchor in (
            ("source", "Type", 85, tk.W),
            ("owner", "Owner", 210, tk.W),
            ("module", "Module / Structure", 280, tk.W),
            ("grade", "Grade", 65, tk.CENTER),
            ("water", "Stored Water (mL)", 140, tk.E),
        ):
            self.water_storage_tree.heading(
                column,
                text=label,
                command=lambda c=column: self._sort_tree(self.water_storage_tree, c),
            )
            self.water_storage_tree.column(
                column,
                width=width,
                minwidth=width,
                stretch=column == "module",
                anchor=anchor,
            )
        scrollbar = ttk.Scrollbar(
            table, orient=tk.VERTICAL, command=self.water_storage_tree.yview
        )
        self.water_storage_tree.configure(yscrollcommand=scrollbar.set)
        self.water_storage_tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.water_storage_tree.bind(
            "<Double-1>", lambda _event: self.edit_selected_water_storage()
        )
        self.water_storage_rows: dict[str, WaterStorage] = {}

    def _populate_water_storages(
        self, selected_key: tuple[str, int] | None = None
    ) -> None:
        for row_id in self.water_storage_tree.get_children():
            self.water_storage_tree.delete(row_id)
        self.water_storage_rows.clear()
        if not self.save or self.player_row_id is None:
            self.water_storages = []
            self.water_storage_summary.set("Open a save to load water storages.")
            self.set_water_storage_button.configure(state=tk.DISABLED)
            return

        records = self.save.water_storages(self.player_row_id)
        self.water_storages = records
        total_water = 0
        focus_row: str | None = None
        for record in records:
            total_water += record.water_stored
            source_label = "Vehicle" if record.source_kind == "vehicle_module" else "Base"
            owner_label = f"{record.owner_kind} #{record.owner_id}"
            found_item = self.catalog_by_id.get(record.module_template_id.casefold())
            module_label = found_item.display_name if found_item else record.module_template_id
            grade_label = str(record.quality_level) if record.quality_level else "—"
            row_id = self.water_storage_tree.insert(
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
            self.water_storage_rows[row_id] = record
            if selected_key == (record.source_kind, record.storage_id):
                focus_row = row_id

        if records:
            target = focus_row or self.water_storage_tree.get_children()[0]
            self.water_storage_tree.selection_set(target)
            self.water_storage_tree.focus(target)
            self.set_water_storage_button.configure(state=tk.NORMAL)
            self.water_storage_summary.set(
                f"{len(records):,} water storage(s) • Total: {total_water:,} mL"
            )
        else:
            self.set_water_storage_button.configure(state=tk.DISABLED)
            self.water_storage_summary.set("No vehicle or base water storage found in this save.")
        self._sort_tree(self.water_storage_tree)

    def edit_selected_water_storage(self) -> None:
        if not self.save or self.player_row_id is None:
            messagebox.showinfo("No save open", "Open a save first.")
            return
        records = [
            self.water_storage_rows[row_id]
            for row_id in self.water_storage_tree.selection()
            if row_id in self.water_storage_rows
        ]
        if not records:
            messagebox.showinfo(
                "Select water storage",
                "Select one or more vehicle water modules or base cisterns first.",
            )
            return
        first = records[0]
        label = (
            f"{first.owner_kind} #{first.owner_id}"
            if len(records) == 1
            else f"{len(records)} water storages"
        )
        value = simpledialog.askinteger(
            "Set stored water",
            f"Stored water (mL) for {label}:",
            initialvalue=first.water_stored,
            minvalue=0,
            maxvalue=MAX_WATER_STORAGE_AMOUNT,
            parent=self.root,
        )
        if value is None:
            return
        changed = 0
        for record in records:
            try:
                if self.save.update_water_storage(record, value):
                    changed += 1
            except SaveError as exc:
                messagebox.showerror("Could not update water storage", str(exc))
                break
        self._populate_water_storages(selected_key=(first.source_kind, first.storage_id))
        if changed:
            self.status_text.set(
                f"Updated {changed} water storage(s) to {value:,} mL (not saved yet)"
            )

    def _build_stats_page(self, parent: ttk.Frame) -> None:
        ttk.Label(
            parent,
            text=(
                "Your character's vitals, water, spice and status. Fields this save "
                "does not have are greyed out."
            ),
            style="Intro.TLabel",
            wraplength=950,
        ).pack(anchor=tk.W, pady=(0, 10))

        name_row = ttk.Frame(parent)
        name_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(name_row, text="Character name").pack(side=tk.LEFT)
        self.name_variable = tk.StringVar()
        name_entry = ttk.Entry(name_row, textvariable=self.name_variable, width=28)
        name_entry.pack(side=tk.LEFT, padx=8)
        name_entry.bind("<Return>", lambda _e: self.rename_character())
        rename_button = ttk.Button(name_row, text="Rename", command=self.rename_character)
        rename_button.pack(side=tk.LEFT)
        tip(
            rename_button,
            "Changes the name of your character (1-20 characters) in game.db and syncs "
            "SOLO/CharacterData.json on Save.",
        )
        top_unlock_button = ttk.Button(
            name_row,
            text="Unlock All Skill Trees & Capstones",
            command=self.unlock_all_skill_trees,
            state=tk.DISABLED,
        )
        top_unlock_button.pack(side=tk.RIGHT)
        ttk.Label(name_row, textvariable=self.skill_keys_text, style="Muted.TLabel").pack(
            side=tk.RIGHT, padx=(12, 8)
        )
        tip(
            top_unlock_button,
            "Unlocks all 5 class school tier gates and 15 branch capstones (Skills.Key.*) "
            "without spending skill points.",
        )
        self.unlock_all_skill_trees_buttons.append(top_unlock_button)

        content = ttk.Frame(parent)
        content.pack(fill=tk.BOTH, expand=True)
        content.columnconfigure(0, weight=1)
        content.columnconfigure(1, weight=1)
        groups: dict[str, ttk.Labelframe] = {}
        group_order: list[str] = []
        for definition in CHARACTER_STATS:
            if definition.group not in groups:
                group_order.append(definition.group)
                frame = ttk.Labelframe(content, text=definition.group, padding=10)
                index = len(group_order) - 1
                frame.grid(row=index // 2, column=index % 2, sticky="nsew", padx=5, pady=5)
                frame.columnconfigure(1, weight=1)
                groups[definition.group] = frame
            frame = groups[definition.group]
            row = len(frame.grid_slaves()) // 2
            ttk.Label(frame, text=definition.label).grid(row=row, column=0, sticky=tk.W, pady=3)
            if definition.kind == "boolean":
                variable: tk.StringVar | tk.BooleanVar = tk.BooleanVar(value=False)
                widget: ttk.Widget = ttk.Checkbutton(frame, variable=variable)
            else:
                variable = tk.StringVar()
                widget = ttk.Entry(frame, textvariable=variable, width=18)
            widget.grid(row=row, column=1, sticky=tk.EW, padx=(12, 0), pady=3)
            self.stat_variables[definition.key] = variable
            self.stat_widgets[definition.key] = widget

        progression = ttk.Labelframe(
            content, text="Character Level & Skill Points", padding=10
        )
        prog_slot = len(group_order)
        progression.grid(
            row=prog_slot // 2, column=prog_slot % 2, sticky="nsew", padx=5, pady=5
        )
        progression.columnconfigure(1, weight=1)
        ttk.Label(progression, text="Estimated level").grid(
            row=0, column=0, sticky=tk.W, pady=3
        )
        ttk.Label(
            progression, textvariable=self.estimated_level_text, style="Muted.TLabel"
        ).grid(row=0, column=1, sticky=tk.E, padx=(12, 0), pady=3)
        progression_fields = (
            (
                "total_xp_earned",
                "Total XP earned",
                "Total character XP stored in FLevelComponent.",
            ),
            (
                "total_skill_points",
                "Total skill points",
                "Level is 1 + Total skill points (e.g. 199 for Level 200). "
                "Syncs SOLO/Level.json on Save.",
            ),
            (
                "unspent_skill_points",
                "Unspent skill points",
                "Skill points currently available to spend in skill trees.",
            ),
            (
                "keystone_bonus_skill_points",
                "Keystone bonus points",
                "Bonus skill points granted by specialization keystones.",
            ),
        )
        for row, (key, label, hint) in enumerate(progression_fields, start=1):
            ttk.Label(progression, text=label).grid(row=row, column=0, sticky=tk.W, pady=3)
            var = tk.StringVar()
            entry = ttk.Entry(progression, textvariable=var, width=18)
            entry.grid(row=row, column=1, sticky=tk.EW, padx=(12, 0), pady=3)
            tip(entry, hint)
            self.progression_variables[key] = var
            self.progression_widgets[key] = entry

        ttk.Label(progression, text="Skill trees & capstones").grid(
            row=5, column=0, sticky=tk.W, pady=3
        )
        ttk.Label(progression, textvariable=self.skill_keys_text, style="Muted.TLabel").grid(
            row=5, column=1, sticky=tk.E, padx=(12, 0), pady=3
        )
        self.unlock_all_skill_trees_button = ttk.Button(
            progression,
            text="Unlock All Skill Trees & Capstones",
            command=self.unlock_all_skill_trees,
            state=tk.DISABLED,
        )
        self.unlock_all_skill_trees_button.grid(
            row=6, column=0, columnspan=2, sticky=tk.EW, pady=(8, 0)
        )
        tip(
            self.unlock_all_skill_trees_button,
            "Unlocks all 5 class school tier gates and 15 branch capstones (Skills.Key.*) "
            "without spending skill points.",
        )
        self.unlock_all_skill_trees_buttons.append(self.unlock_all_skill_trees_button)

        overview = ttk.Labelframe(content, text="Save overview (read-only)", padding=10)
        slot = len(group_order) + 1
        overview.grid(row=slot // 2, column=slot % 2, sticky="nsew", padx=5, pady=5)
        overview.columnconfigure(1, weight=1)
        self.overview_frame = overview
        tip(overview, "Facts read from your save. Edit them on the other pages.")

        ttk.Button(
            parent,
            text="Apply Character Statistics",
            command=self.apply_stats,
            style="Accent.TButton",
        ).pack(anchor=tk.E, pady=(10, 0))

    def _build_specializations_page(self, parent: ttk.Frame) -> None:
        ttk.Label(
            parent,
            text=(
                "Each specialization stores its own XP and level; the game works out your "
                "overall level from them. Use Match XP to Level to keep the two in step."
            ),
            style="Intro.TLabel",
            wraplength=950,
        ).pack(anchor=tk.W, pady=(0, 14))
        table = ttk.Labelframe(parent, text="Specialization tracks", padding=12)
        table.pack(fill=tk.X)
        ttk.Label(table, text="Track").grid(row=0, column=0, sticky=tk.W, padx=(0, 30))
        ttk.Label(table, text="XP amount").grid(row=0, column=1, sticky=tk.W)
        ttk.Label(table, text="Level").grid(row=0, column=2, sticky=tk.W, padx=(12, 0))
        for row, (track_type, name) in enumerate(SPECIALIZATION_TRACKS, start=1):
            xp = tk.StringVar(value="0")
            level = tk.StringVar(value="0")
            self.specialization_variables[track_type] = (xp, level)
            ttk.Label(table, text=name).grid(row=row, column=0, sticky=tk.W, pady=5)
            ttk.Entry(table, textvariable=xp, width=18).grid(row=row, column=1, pady=5)
            ttk.Entry(table, textvariable=level, width=18).grid(
                row=row, column=2, padx=(12, 0), pady=5
            )
        tools = ttk.Frame(parent)
        tools.pack(fill=tk.X, pady=(10, 0))
        max_button = ttk.Button(tools, text="Fill Level 100", command=self.max_specializations)
        max_button.pack(side=tk.LEFT)
        tip(max_button, "Sets every track to level 100 with the XP the game needs for it.")
        sync_button = ttk.Button(
            tools, text="Match XP to Level", command=self.sync_specialization_xp
        )
        sync_button.pack(side=tk.LEFT, padx=8)
        tip(
            sync_button,
            "Fills each XP box with the exact XP the game needs for the level you typed, so "
            "XP and level agree.",
        )
        ttk.Label(tools, text="Preview perks at level:").pack(side=tk.LEFT, padx=(24, 4))
        self.preview_level = tk.IntVar(value=100)
        preview = ttk.Spinbox(
            tools, from_=0, to=100, width=5, textvariable=self.preview_level,
            command=self._populate_perk_overview,
        )  # fmt: skip
        preview.pack(side=tk.LEFT)
        preview.bind("<KeyRelease>", lambda _e: self._populate_perk_overview())
        tip(preview, "Shows the passive bonuses and perks every specialization has at this level.")
        self.perk_tree = ttk.Treeview(
            parent, columns=("level", "cost", "owned"), height=12, selectmode="extended"
        )
        self.perk_sort = ("cost", False)
        for column, label in (
            ("#0", "Specialization / bonus / perk"),
            ("level", "Unlocks at"),
            ("cost", "Points"),
            ("owned", "Unlocked"),
        ):
            self.perk_tree.heading(column, text=label, command=lambda c=column: self._sort_perks(c))
        self.perk_labels = {
            "#0": "Specialization / bonus / perk",
            "level": "Unlocks at",
            "cost": "Points",
            "owned": "Unlocked",
        }
        self.perk_rows: dict[str, tuple[str, ...]] = {}
        self.perk_tree.column("#0", width=520)
        for column in ("level", "cost", "owned"):
            self.perk_tree.column(column, width=80, stretch=False, anchor=tk.CENTER)
        ttk.Button(
            parent,
            text="Apply Specializations",
            command=self.apply_specializations,
            style="Accent.TButton",
        ).pack(side=tk.BOTTOM, anchor=tk.E, pady=(4, 0))
        perk_actions = ttk.Frame(parent)
        perk_actions.pack(side=tk.BOTTOM, fill=tk.X, pady=(0, 8))
        for text, command, hint in (
            (
                "Unlock Selected Perk",
                self.unlock_selected_perks,
                "Select a perk (or a whole specialization) below. Costs no skill points.",
            ),
            (
                "Unlock All Perks Up To Preview Level",
                lambda: self.unlock_perks(upto_preview=True),
                "Unlocks every perk of all five specializations at or below the preview level.",
            ),
            ("Unlock All Perks", self.unlock_perks, "Unlocks all 205 perks."),
        ):
            button = ttk.Button(perk_actions, text=text, command=command)
            button.pack(side=tk.LEFT, padx=(0, 8))
            tip(button, hint)
        spec_unlock_button = ttk.Button(
            perk_actions,
            text="Unlock All Skill Trees & Capstones",
            command=self.unlock_all_skill_trees,
            state=tk.DISABLED,
        )
        spec_unlock_button.pack(side=tk.LEFT, padx=(0, 8))
        tip(
            spec_unlock_button,
            "Unlocks all 5 class school tier gates and 15 branch capstones (Skills.Key.*) "
            "without spending skill points.",
        )
        self.unlock_all_skill_trees_buttons.append(spec_unlock_button)
        self.perk_tree.pack(fill=tk.BOTH, expand=True, pady=(8, 0))
        tip(
            self.perk_tree,
            "Per specialization: passive bonuses at the preview level, the total of all perk "
            "bonuses up to that level, and each perk. 'Bought' is read from your save and is "
            "not edited here.",
        )

    def _build_unlocks_page(self, parent: ttk.Frame) -> None:
        ttk.Label(
            parent,
            text=(
                "The Research tree: every schematic, building and set you can research with Intel "
                "Points. Unlocking adds it to your research as already purchased and does not "
                "spend Intel Points. Unique and Augmentation blueprints can also be unhidden "
                "and learned below."
            ),
            style="Intro.TLabel",
            wraplength=950,
        ).pack(anchor=tk.W, pady=(0, 8))
        filters = ttk.Frame(parent)
        filters.pack(fill=tk.X, pady=(0, 6))
        self.research_search = tk.StringVar()
        self.research_category = tk.StringVar(value=ALL_CATEGORIES)
        self.research_tier = tk.StringVar(value="All tiers")
        self.research_status = tk.StringVar(value="All states")
        ttk.Label(filters, text="Search:").pack(side=tk.LEFT)
        search = ttk.Entry(filters, textvariable=self.research_search)
        search.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 10))
        tip(search, "Filter the research list by name.")
        self.research_search.trace_add(
            "write", lambda *_: self._debounce(self._populate_research)
        )
        choices = (
            (self.research_category, (ALL_CATEGORIES, *RESEARCH_CATEGORY_LABELS), 16),
            (self.research_tier, ("All tiers", *TIER_LABELS.values()), 20),
            (self.research_status, ("All states", "Not unlocked", "Unlocked"), 13),
        )
        for variable, values, width in choices:
            box = ttk.Combobox(
                filters, textvariable=variable, values=values, state="readonly", width=width
            )
            box.pack(side=tk.LEFT, padx=(0, 6))
            box.bind("<<ComboboxSelected>>", lambda _event: self._populate_research())

        blueprints = ttk.Labelframe(parent, text="Uniques & Augmentations blueprints", padding=8)
        blueprints.pack(side=tk.BOTTOM, fill=tk.X, pady=(8, 0))
        ttk.Label(blueprints, text="Blueprints learned (uses):").pack(side=tk.LEFT)
        self.blueprint_uses_var = tk.StringVar(value="1")
        self.blueprint_uses_spinbox = ttk.Spinbox(
            blueprints,
            from_=1,
            to=MAX_BLUEPRINT_USES,
            textvariable=self.blueprint_uses_var,
            width=7,
        )
        self.blueprint_uses_spinbox.pack(side=tk.LEFT, padx=(6, 12))
        tip(
            self.blueprint_uses_spinbox,
            f"How many learned crafting uses to grant per blueprint (1 to {MAX_BLUEPRINT_USES:,}).",
        )
        ttk.Label(blueprints, text="Augment grade:").pack(side=tk.LEFT)
        self.augment_blueprint_grade_var = tk.StringVar(value="5")
        self.augment_blueprint_grade_box = ttk.Combobox(
            blueprints,
            textvariable=self.augment_blueprint_grade_var,
            values=("1", "2", "3", "4", "5"),
            state="readonly",
            width=3,
        )
        self.augment_blueprint_grade_box.pack(side=tk.LEFT, padx=(6, 12))
        tip(
            self.augment_blueprint_grade_box,
            "Grade (1-5, defaults to max grade 5) for Augmentation blueprints. "
            "Regular Uniques always use grade 0.",
        )
        self.unlock_uniques_button = ttk.Button(
            blueprints,
            text="Unhide All Uniques Blueprints",
            command=self.unlock_unique_blueprints,
            state=tk.DISABLED,
        )
        self.unlock_uniques_button.pack(side=tk.LEFT)
        tip(
            self.unlock_uniques_button,
            f"Unhides and learns all {len(self.blueprint_catalog.uniques):,} Unique blueprints "
            "with the selected use count.",
        )
        self.unlock_augments_button = ttk.Button(
            blueprints,
            text="Unhide All Augmentations Blueprints",
            command=self.unlock_augment_blueprints,
            state=tk.DISABLED,
        )
        self.unlock_augments_button.pack(side=tk.LEFT, padx=(8, 0))
        tip(
            self.unlock_augments_button,
            f"Unhides and learns all {len(self.blueprint_catalog.augmentations):,} Augmentation "
            "blueprints at the selected grade and use count.",
        )

        actions = ttk.Frame(parent)
        actions.pack(side=tk.BOTTOM, fill=tk.X, pady=(8, 0))
        self.research_count = tk.StringVar()
        ttk.Label(actions, textvariable=self.research_count, style="Muted.TLabel").pack(
            side=tk.RIGHT
        )
        selected_button = ttk.Button(
            actions, text="Unlock Selected", command=self.unlock_selected_research
        )
        selected_button.pack(side=tk.LEFT)
        tip(
            selected_button,
            "Hold Ctrl or Shift to pick several. Unlocking a Set also unlocks its items.",
        )
        shown_button = ttk.Button(
            actions,
            text="Unlock Everything Shown",
            command=self.unlock_shown_research,
            style="Accent.TButton",
        )
        shown_button.pack(side=tk.LEFT, padx=8)
        tip(shown_button, "Unlocks every row the filters currently show, for example a whole tier.")
        columns = ("name", "kind", "category", "tier", "cost", "state")
        self.research_tree = ttk.Treeview(
            parent, columns=columns, show="headings", selectmode="extended"
        )
        for column, label, width in (
            ("name", "Name", 280),
            ("kind", "Type", 80),
            ("category", "Category", 120),
            ("tier", "Tier", 150),
            ("cost", "Intel Cost", 80),
            ("state", "Status", 100),
        ):
            self.research_tree.heading(
                column,
                text=label,
                command=lambda c=column: self._sort_tree(self.research_tree, c),
            )
            self.research_tree.column(column, width=width, stretch=column == "name")
        scroll = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=self.research_tree.yview)
        self.research_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.research_tree.pack(fill=tk.BOTH, expand=True)
        self.research_rows: dict[str, ResearchNode] = {}
        self.research_state: dict[str, str] = {}

    def _populate_research(self) -> None:
        self.research_tree.delete(*self.research_tree.get_children())
        self.research_rows.clear()
        needle = self.research_search.get().strip().casefold()
        category = self.research_category.get()
        tier = self.research_tier.get()
        status = self.research_status.get()
        for node in self.research_catalog:
            unlocked = self.research_state.get(node.key) == "Purchased"
            if (
                (needle and needle not in node.name.casefold())
                or (category != ALL_CATEGORIES and node.category_label != category)
                or (tier != "All tiers" and TIER_LABELS[node.tier] != tier)
                or (status == "Unlocked" and not unlocked)
                or (status == "Not unlocked" and unlocked)
            ):
                continue
            row = self.research_tree.insert(
                "",
                tk.END,
                values=(
                    node.name,
                    node.kind,
                    node.category_label,
                    TIER_LABELS[node.tier],
                    node.cost,
                    "Unlocked" if unlocked else "Not unlocked",
                ),
            )
            self.research_rows[row] = node
        self.research_count.set(
            f"Showing {len(self.research_rows):,} of {len(self.research_catalog):,}"
        )
        self._sort_tree(self.research_tree)

    def _refresh_research(self) -> None:
        has_player = bool(self.save and self.player_row_id is not None)
        if has_player and self.save is not None and self.player_row_id is not None:
            try:
                self.research_state = self.save.research_states(self.player_row_id)
            except SaveError:
                self.research_state = {}
        else:
            self.research_state = {}
        button_state = tk.NORMAL if has_player else tk.DISABLED
        self.unlock_uniques_button.configure(state=button_state)
        self.unlock_augments_button.configure(state=button_state)
        self._populate_research()

    def _unlock_research(self, nodes: list[ResearchNode]) -> None:
        if not self.save or self.player_row_id is None or not nodes:
            return
        keys = [key for node in nodes for key in (node.key, *node.members)]
        try:
            changed = self.save.unlock_research(self.player_row_id, keys)
        except SaveError as exc:
            messagebox.showerror("Could not unlock research", str(exc))
            return
        self._refresh_research()
        if changed:
            self._populate_overview()
        self._refresh_save_state()
        self.status_text.set(f"Unlocked {changed} research entries (not saved yet)")

    def _parse_blueprint_uses(self) -> int | None:
        raw = self.blueprint_uses_var.get().strip()
        try:
            value = int(raw)
        except ValueError:
            messagebox.showerror(
                "Invalid blueprint count",
                f"Enter a whole number between 1 and {MAX_BLUEPRINT_USES:,}.",
            )
            return None
        if not 1 <= value <= MAX_BLUEPRINT_USES:
            messagebox.showerror(
                "Invalid blueprint count",
                f"Blueprints learned count must be between 1 and {MAX_BLUEPRINT_USES:,}.",
            )
            return None
        return value

    def _unlock_blueprint_set(
        self,
        label: str,
        recipe_ids: tuple[str, ...],
        *,
        quality_level: int = 0,
        group_keys: tuple[str, ...] = (),
    ) -> None:
        if not self.save or self.player_row_id is None:
            return
        uses = self._parse_blueprint_uses()
        if uses is None:
            return
        grade_note = f" at grade {quality_level}" if quality_level else ""
        if not messagebox.askyesno(
            f"Unhide all {label} blueprints?",
            f"Unhide all {len(recipe_ids):,} {label} blueprints and set "
            f"{uses:,} learned use(s){grade_note} each?\n\n"
            "Save afterwards to write this change to disk.",
        ):
            return
        try:
            tech_changed, recipe_changed = self.save.unlock_blueprints(
                self.player_row_id,
                recipe_ids,
                uses,
                quality_level=quality_level,
                group_keys=group_keys,
            )
        except SaveError as exc:
            messagebox.showerror(f"Could not unlock {label} blueprints", str(exc))
            return
        self._refresh_research()
        self._populate_overview()
        self._refresh_save_state()
        if tech_changed or recipe_changed:
            self.status_text.set(
                f"Unhid {tech_changed:,} TechKnowledge entries and updated {recipe_changed:,} "
                f"{label} blueprint recipes to {uses:,} use(s) (not saved yet)"
            )
        else:
            self.status_text.set(
                f"All {len(recipe_ids):,} {label} blueprints already have {uses:,} use(s)"
            )

    def unlock_unique_blueprints(self) -> None:
        self._unlock_blueprint_set(
            "Unique",
            self.blueprint_catalog.uniques,
            quality_level=0,
            group_keys=self.blueprint_catalog.unique_groups,
        )

    def unlock_augment_blueprints(self) -> None:
        raw_grade = self.augment_blueprint_grade_var.get().strip()
        try:
            grade = int(raw_grade)
        except ValueError:
            grade = 5
        grade = max(1, min(5, grade))
        self._unlock_blueprint_set(
            "Augmentation",
            self.blueprint_catalog.augmentations,
            quality_level=grade,
        )

    def unlock_selected_research(self) -> None:
        nodes = [self.research_rows[row] for row in self.research_tree.selection()]
        if not nodes:
            messagebox.showinfo("Select research", "Select one or more rows first.")
            return
        self._unlock_research(nodes)

    def unlock_shown_research(self) -> None:
        nodes = list(self.research_rows.values())
        if nodes and messagebox.askyesno(
            "Unlock everything shown?", f"Unlock all {len(nodes)} rows currently shown?"
        ):
            self._unlock_research(nodes)

    def _build_factions_page(self, parent: ttk.Frame) -> None:
        ttk.Label(
            parent,
            text=(
                "Faction level is derived from reputation points. Choose a level to set its "
                "minimum required reputation, or enter an exact point total."
            ),
            style="Intro.TLabel",
            wraplength=950,
        ).pack(anchor=tk.W, pady=(0, 14))
        alignment = ttk.Labelframe(parent, text="Faction alignment", padding=12)
        alignment.pack(fill=tk.X, pady=(0, 12))
        ttk.Label(alignment, text="Aligned faction:").grid(row=0, column=0, sticky=tk.W)
        self.faction_alignment_variable = tk.StringVar(value=UNALIGNED_FACTION)
        self.faction_alignment_ids: dict[str, int | None] = {UNALIGNED_FACTION: None}
        self.faction_alignment_box = ttk.Combobox(
            alignment,
            textvariable=self.faction_alignment_variable,
            values=(UNALIGNED_FACTION,),
            state=tk.DISABLED,
            width=24,
        )
        self.faction_alignment_box.grid(row=0, column=1, padx=(20, 16), sticky=tk.W)
        tip(
            self.faction_alignment_box,
            "Active aligned House in player_faction. Faction rank and House NPC vendors stay "
            "locked while Unaligned. Select Atreides or Harkonnen and Apply to unlock.",
        )
        ttk.Label(
            alignment,
            text=(
                "Faction rank and House NPC vendors stay locked while Unaligned "
                "(one House at a time; switch anytime)."
            ),
            style="Muted.TLabel",
        ).grid(row=0, column=2, sticky=tk.W)
        self.faction_rows = ttk.Labelframe(parent, text="Faction reputation", padding=12)
        self.faction_rows.pack(fill=tk.X)
        ttk.Label(self.faction_rows, text="Open a save to load factions.").grid(
            row=0, column=0, sticky=tk.W
        )
        currency = ttk.Labelframe(parent, text="Currency", padding=12)
        currency.pack(fill=tk.X, pady=(12, 0))
        ttk.Label(currency, text="Solari").grid(row=0, column=0, sticky=tk.W)
        self.solari_variable = tk.StringVar()
        self.solari_entry = ttk.Entry(
            currency, textvariable=self.solari_variable, width=20, state=tk.DISABLED
        )
        self.solari_entry.grid(row=0, column=1, padx=(30, 0))
        tip(
            self.solari_entry,
            "Your Solari balance (whole number, 0 or more). Applied with the button below.",
        )
        ttk.Label(currency, text="House Scrip").grid(
            row=1, column=0, sticky=tk.W, pady=(6, 0)
        )
        self.house_scrip_variable = tk.StringVar()
        self.house_scrip_entry = ttk.Entry(
            currency, textvariable=self.house_scrip_variable, width=20, state=tk.DISABLED
        )
        self.house_scrip_entry.grid(row=1, column=1, padx=(30, 0), pady=(6, 0))
        tip(
            self.house_scrip_entry,
            "Your House Scrip balance (whole number, 0 or more). Applied with the button below.",
        )
        ttk.Button(
            parent,
            text="Apply Faction Reputation",
            command=self.apply_factions,
            style="Accent.TButton",
        ).pack(anchor=tk.E, pady=(12, 0))

    def _build_quests_page(self, parent: ttk.Frame) -> None:
        ttk.Label(
            parent,
            text=(
                "Pick a quest or objective to see its rewards and what comes next. "
                "Finishing it here marks it done the same way the game does."
            ),
            style="Intro.TLabel",
            wraplength=700,
        ).pack(anchor=tk.W, pady=(0, 8))

        filters = ttk.Frame(parent)
        filters.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(filters, text="Search:").pack(side=tk.LEFT)
        search = ttk.Entry(filters, textvariable=self.quest_search, width=36)
        search.pack(side=tk.LEFT, padx=(6, 12))
        search.bind("<KeyRelease>", lambda _event: self._debounce(self._populate_quests))
        category = ttk.Combobox(
            filters,
            textvariable=self.quest_category,
            values=self.quest_categories,
            state="readonly",
            width=18,
        )
        category.pack(side=tk.LEFT, padx=(0, 8))
        category.bind("<<ComboboxSelected>>", lambda _event: self._populate_quests())
        status = ttk.Combobox(
            filters,
            textvariable=self.quest_status,
            values=("All states", "Available", "Completed", "Hidden"),
            state="readonly",
            width=14,
        )
        status.pack(side=tk.LEFT)
        status.bind("<<ComboboxSelected>>", lambda _event: self._populate_quests())

        panes = ttk.Panedwindow(parent, orient=tk.HORIZONTAL)
        panes.pack(fill=tk.BOTH, expand=True)
        list_frame = ttk.Labelframe(panes, text="Journey quests and objectives", padding=6)
        detail_frame = ttk.Labelframe(panes, text="Selected quest", padding=10)
        panes.add(list_frame, weight=3)
        panes.add(detail_frame, weight=2)

        quest_actions = ttk.Frame(list_frame)
        quest_actions.pack(side=tk.BOTTOM, fill=tk.X, pady=(8, 0))
        self.complete_all_quests_button = ttk.Button(
            quest_actions,
            text="Complete All Quests",
            command=self._complete_all_quests,
            state=tk.DISABLED,
        )
        self.complete_all_quests_button.pack(side=tk.LEFT)
        tip(
            self.complete_all_quests_button,
            "Marks every unfinished quest objective as completed in memory. "
            "Parent questlines are left to the game to close. Save to write the change.",
        )
        self.clear_contracts_button = ttk.Button(
            quest_actions,
            text="Clear Active Contracts",
            command=self._clear_active_contracts,
            state=tk.DISABLED,
        )
        self.clear_contracts_button.pack(side=tk.LEFT, padx=(8, 0))
        tip(
            self.clear_contracts_button,
            "Removes accepted Contract items from your active contracts inventory "
            "(type 29) and clears the tracked contract reference. Save to write the change.",
        )

        tree_container = ttk.Frame(list_frame)
        tree_container.pack(fill=tk.BOTH, expand=True)
        self.quest_tree = ttk.Treeview(
            tree_container,
            columns=("type", "state", "reward"),
            show="tree headings",
            selectmode="browse",
        )
        self.quest_tree.heading(
            "#0", text="Quest / objective", command=lambda: self._sort_tree(self.quest_tree, "#0")
        )
        self.quest_tree.column("#0", width=300, minwidth=120, stretch=True)
        headings = {
            "type": ("Type", 90),
            "state": ("State", 78),
            "reward": ("Direct rewards", 220),
        }
        for column, (label, width) in headings.items():
            self.quest_tree.heading(
                column, text=label, command=lambda c=column: self._sort_tree(self.quest_tree, c)
            )
            self.quest_tree.column(column, width=width, minwidth=60, stretch=True)
        quest_y = ttk.Scrollbar(tree_container, orient=tk.VERTICAL, command=self.quest_tree.yview)
        quest_x = ttk.Scrollbar(tree_container, orient=tk.HORIZONTAL, command=self.quest_tree.xview)
        self.quest_tree.configure(yscrollcommand=quest_y.set, xscrollcommand=quest_x.set)
        self.quest_tree.grid(row=0, column=0, sticky="nsew")
        quest_y.grid(row=0, column=1, sticky="ns")
        quest_x.grid(row=1, column=0, sticky="ew")
        tree_container.rowconfigure(0, weight=1)
        tree_container.columnconfigure(0, weight=1)
        self.quest_tree.bind("<<TreeviewSelect>>", self._select_quest)

        self.quest_name_text = tk.StringVar(value="Select a quest or objective.")
        self.quest_path_text = tk.StringVar(value="")
        ttk.Label(
            detail_frame,
            textvariable=self.quest_name_text,
            font=("Segoe UI Semibold", 12),
            wraplength=320,
        ).pack(anchor=tk.W)
        ttk.Label(
            detail_frame,
            textvariable=self.quest_path_text,
            style="Muted.TLabel",
            wraplength=320,
        ).pack(anchor=tk.W, pady=(2, 8))

        self.complete_quest_button = ttk.Button(
            detail_frame,
            text="Mark as Finished",
            command=self._complete_selected_quest,
            style="Accent.TButton",
            state=tk.DISABLED,
        )
        self.complete_quest_button.pack(side=tk.BOTTOM, anchor=tk.E, pady=(10, 0))
        ttk.Label(detail_frame, text="Description").pack(anchor=tk.W)
        self.quest_description = ttk.Label(detail_frame, text="", wraplength=320)
        self.quest_description.pack(anchor=tk.W, fill=tk.X, pady=(2, 10))
        ttk.Label(detail_frame, text="Rewards").pack(anchor=tk.W)
        self.quest_rewards_text = self._quest_detail_text(detail_frame, height=7)
        ttk.Label(detail_frame, text="Next quests / objectives").pack(anchor=tk.W, pady=(8, 0))
        self.quest_next_text = self._quest_detail_text(detail_frame, height=5)
        self._populate_quests()

    @staticmethod
    def _quest_detail_text(parent: ttk.Frame, height: int) -> tk.Text:
        widget = tk.Text(
            parent,
            height=height,
            width=36,  # the default 80 columns would starve the quest list of width
            wrap=tk.WORD,
            background=DARK_COLORS["field"],
            foreground=DARK_COLORS["text"],
            insertbackground=DARK_COLORS["text"],
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground=DARK_COLORS["field_border"],
            highlightcolor=DARK_COLORS["accent"],
            padx=7,
            pady=6,
        )
        widget.pack(fill=tk.BOTH, expand=True, pady=(2, 0))
        widget.configure(state=tk.DISABLED)
        return widget

    @staticmethod
    def _set_quest_text(widget: tk.Text, text: str) -> None:
        widget.configure(state=tk.NORMAL)
        widget.delete("1.0", tk.END)
        widget.insert("1.0", text)
        widget.configure(state=tk.DISABLED)

    def _populate_quests(self) -> None:
        if not hasattr(self, "quest_tree"):
            return
        selected = self.quest_tree.selection()
        selected_id = self.quest_rows.get(selected[0]).node_id if selected else None
        self.quest_tree.delete(*self.quest_tree.get_children())
        self.quest_rows.clear()
        query = self.quest_search.get().strip().casefold()
        category = self.quest_category.get()
        wanted_state = self.quest_status.get()
        states = (
            self.save.journey_states(self.player_row_id)
            if self.save and self.player_row_id is not None
            else {}
        )
        self.quest_states = states
        filtering = bool(query) or category != "All quest types" or wanted_state != "All states"
        matches: set[str] = set()
        for quest in self.quests:
            state = states.get(quest.node_id)
            state_label = (
                "Completed"
                if state and state.completed
                else "Available"
                if state and state.revealed
                else "Hidden"
                if self.save
                else "Open save"
            )
            searchable = f"{quest.name} {quest.card_name} {quest.node_id}".casefold()
            if query and query not in searchable:
                continue
            if category != "All quest types" and quest.category != category:
                continue
            if wanted_state != "All states" and state_label != wanted_state:
                continue
            matches.add(quest.node_id)
        shown = set(matches)
        for node_id in matches:  # keep ancestors so matches stay inside their questline
            parent_id = self.quest_by_id[node_id].parent_id
            while parent_id and parent_id not in shown:
                shown.add(parent_id)
                parent_id = self.quest_by_id[parent_id].parent_id
        row_ids: dict[str, str] = {}
        for quest in self.quests:  # catalog order puts every parent before its children
            if quest.node_id not in shown:
                continue
            state = states.get(quest.node_id)
            state_label = (
                "Completed"
                if state and state.completed
                else "Available"
                if state and state.revealed
                else "Hidden"
                if self.save
                else "Open save"
            )
            row_id = self.quest_tree.insert(
                row_ids.get(quest.parent_id or "", ""),
                tk.END,
                text=quest.name,
                open=filtering,
                values=(quest.category, state_label, quest.reward_summary),
            )
            row_ids[quest.node_id] = row_id
            self.quest_rows[row_id] = quest
            if quest.node_id == selected_id:
                self.quest_tree.selection_set(row_id)
                self.quest_tree.see(row_id)
        has_unfinished = bool(
            self.save
            and self.player_row_id is not None
            and any(
                not quest.child_ids
                and not (states.get(quest.node_id) and states[quest.node_id].completed)
                for quest in self.quests
            )
        )
        self.complete_all_quests_button.configure(
            state=tk.NORMAL if has_unfinished else tk.DISABLED
        )
        contracts = (
            self.save.active_contracts(self.player_row_id)
            if self.save and self.player_row_id is not None
            else []
        )
        self.clear_contracts_button.configure(
            text=f"Clear Active Contracts ({len(contracts)})"
            if contracts
            else "Clear Active Contracts",
            state=tk.NORMAL if contracts else tk.DISABLED,
        )
        self._sort_tree(self.quest_tree)

    def _sort_tree(self, tree: ttk.Treeview, column: str | None = None) -> None:
        """Sort a tree's rows (siblings only, so questlines keep their hierarchy).

        Clicking a heading sorts by it, clicking again reverses; with no ``column`` the
        tree's last chosen sort is re-applied after the rows were rebuilt.
        """

        last_column, last_reverse = self.tree_sorts.get(tree, (None, False))
        if column is None:
            if last_column is None:
                return
            column, reverse = last_column, last_reverse
        else:
            reverse = column == last_column and not last_reverse
        self.tree_sorts[tree] = (column, reverse)

        def sort_key(row_id: str) -> tuple[int, float, str]:
            text = str(tree.set(row_id, column) if column != "#0" else tree.item(row_id, "text"))
            try:
                return (0, float(text.replace(",", "")), "")
            except ValueError:
                return (1, 0.0, text.casefold())

        def sort_children(parent: str) -> None:
            children = sorted(tree.get_children(parent), key=sort_key, reverse=reverse)
            for index, row_id in enumerate(children):
                tree.move(row_id, parent, index)
                sort_children(row_id)

        sort_children("")
        headings = {
            "#0": "Quest / objective",
            **{name: str(tree.heading(name, "text")).rstrip(" ▲▼") for name in tree["columns"]},
        }
        for name, label in headings.items():
            if name == "#0" and tree is not self.quest_tree:
                continue
            suffix = (" ▼" if reverse else " ▲") if name == column else ""
            tree.heading(name, text=label + suffix)

    def _selected_quest(self) -> QuestNode | None:
        selected = self.quest_tree.selection()
        return self.quest_rows.get(selected[0]) if selected else None

    def _select_quest(self, _event: tk.Event | None = None) -> None:
        quest = self._selected_quest()
        if quest is None:
            return
        state = self.quest_states.get(quest.node_id)
        state_label = (
            "Completed"
            if state and state.completed
            else "Available"
            if state and state.revealed
            else "Hidden"
            if self.save
            else "Open save"
        )
        self.quest_name_text.set(f"{quest.name} — {state_label}")
        self.quest_path_text.set(f"{quest.card_name} · {quest.node_id}")
        self.quest_description.configure(
            text=quest.description or "No localized description is defined for this node."
        )

        self._set_quest_text(
            self.quest_rewards_text,
            quest.reward_summary
            if quest.reward_summary != "None defined"
            else "No explicit reward is defined for this node.",
        )
        next_lines = [
            f"{self.quest_by_id[next_id].name} ({self.quest_by_id[next_id].card_name})"
            if next_id in self.quest_by_id
            else next_id
            for next_id in quest.next_ids
        ]
        next_lines += [
            f"{self.quest_by_id[next_id].name} ({self.quest_by_id[next_id].card_name})"
            " — also needs other conditions"
            for next_id in quest.conditional_next_ids
            if next_id in self.quest_by_id
        ]
        self._set_quest_text(
            self.quest_next_text,
            "\n".join(next_lines) if next_lines else "No verified follow-up is defined.",
        )
        self.complete_quest_button.configure(
            state=tk.NORMAL
            if self.save and not quest.child_ids and not (state and state.completed)
            else tk.DISABLED
        )

    def _complete_selected_quest(self) -> None:
        if not self.save or self.player_row_id is None:
            return
        quest = self._selected_quest()
        if quest is None:
            return
        states = self.save.journey_states(self.player_row_id)
        complete_ids, reveal_ids = quest_completion_plan(
            quest,
            (node_id for node_id, state in states.items() if state.completed),
        )
        if not complete_ids:
            return
        if not messagebox.askyesno(
            "Finish selected node?",
            f"Finish only {quest.name}?\n\n"
            f"This will reveal {len(reveal_ids)} verified follow-up quest/objective(s). "
            f"Its defined rewards are: {quest.reward_summary}. The game remains "
            "responsible for delivering them, so the editor will not duplicate them directly.",
        ):
            return
        try:
            completed, revealed = self.save.complete_journey_nodes(
                self.player_row_id,
                complete_ids,
                reveal_ids,
                reset_group=quest.reset_group,
            )
        except (SaveError, ValueError) as exc:
            messagebox.showerror("Could not finish quest", str(exc))
            return
        self._populate_quests()
        self.status_text.set(
            f"Finished {quest.name}: {completed} node(s) completed, "
            f"{revealed} follow-up node(s) revealed. Save to write the change."
        )

    def _complete_all_quests(self) -> None:
        if not self.save or self.player_row_id is None:
            return
        states = self.save.journey_states(self.player_row_id)
        plan = all_quests_completion_plan(
            self.quests,
            (node_id for node_id, state in states.items() if state.completed),
        )
        if not plan:
            messagebox.showinfo(
                "All quests completed", "Every quest objective is already completed."
            )
            return
        total_nodes = sum(len(complete_ids) for complete_ids, _ in plan.values())
        if not messagebox.askyesno(
            "Complete all quests?",
            f"Mark all {total_nodes:,} unfinished quest objective(s) as completed?\n\n"
            "Parent questlines are not forced directly, and quest rewards remain delivered "
            "by the game. Edits stay in memory until you Save.",
        ):
            return
        total_completed = 0
        total_revealed = 0
        try:
            for reset_group, (complete_ids, reveal_ids) in plan.items():
                completed, revealed = self.save.complete_journey_nodes(
                    self.player_row_id,
                    complete_ids,
                    reveal_ids,
                    reset_group=reset_group,
                )
                total_completed += completed
                total_revealed += revealed
        except (SaveError, ValueError) as exc:
            messagebox.showerror("Could not complete all quests", str(exc))
            return
        self._populate_quests()
        self._select_quest()
        self.status_text.set(
            f"Completed all quests: {total_completed:,} objective(s) completed, "
            f"{total_revealed:,} follow-up node(s) revealed. Save to write the change."
        )

    def _clear_active_contracts(self) -> None:
        if not self.save or self.player_row_id is None:
            return
        contracts = self.save.active_contracts(self.player_row_id)
        if not contracts:
            messagebox.showinfo(
                "No active contracts", "There are no active contracts in this save."
            )
            return
        preview_names = [f"• {contract.contract_name}" for contract in contracts[:10]]
        if len(contracts) > 10:
            preview_names.append(f"… and {len(contracts) - 10} more")
        listing = "\n".join(preview_names)
        if not messagebox.askyesno(
            "Clear active contracts?",
            f"Remove {len(contracts):,} accepted contract(s) from your active log?\n\n"
            f"{listing}\n\n"
            "This abandons/clears them from inventory_type 29 (rather than marking them "
            "completed with rewards) and stays in memory until you Save.",
        ):
            return
        try:
            removed = self.save.clear_active_contracts(self.player_row_id)
        except SaveError as exc:
            messagebox.showerror("Could not clear active contracts", str(exc))
            return
        self._populate_quests()
        self.status_text.set(
            f"Cleared {removed:,} active contract(s) in memory. Save to write the change."
        )

    def _discard_allowed(self) -> bool:
        return (
            not self.save
            or not self.save.dirty
            or messagebox.askyesno(
                "Discard unsaved changes?", "Opening another save will discard the current edits."
            )
        )

    def open_save(self) -> None:
        if not self._discard_allowed():
            return
        locations = detect_save_locations()
        if len(locations) < 2:
            self._browse_for_save(*next(iter(locations.items()), ("", (Path.home(), None))))
            return
        menu = tk.Menu(
            self.root,
            tearoff=False,
            background=DARK_COLORS["surface_raised"],
            foreground=DARK_COLORS["text"],
            activebackground=DARK_COLORS["accent_dark"],
            activeforeground=DARK_COLORS["text"],
        )
        for label, location in locations.items():
            menu.add_command(
                label=f"{label} save…",
                command=lambda label=label, location=location: self._browse_for_save(
                    label, location
                ),
            )
        menu.add_separator()
        menu.add_command(
            label="Other location…", command=lambda: self._browse_for_save("", (Path.home(), None))
        )
        button = self.open_button
        menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())

    def _browse_for_save(self, platform: str, location: tuple[Path, Path | None]) -> None:
        folder, game_db = location
        # Xbox saves are GUID-named files without an extension, so "All files" comes first there.
        save_types = ("Dune save", "*.db")
        all_files = ("All files", "*.*")
        xbox = platform.startswith("Xbox")
        filename = filedialog.askopenfilename(
            title=f"Select Dune: Awakening game.db{f' ({platform})' if platform else ''}",
            initialdir=folder,
            initialfile=game_db.name if game_db else "",
            filetypes=(all_files, save_types) if xbox else (save_types, all_files),
        )
        if filename:
            self._open_path(filename)

    def _open_path(self, filename: str | Path) -> None:
        try:
            opened = DuneSave.open(filename)
            players = opened.players()
            if not players:
                raise SaveError("No player record was found in this save")
            carried = opened.carried_inventories(players[0].row_id)
            hotbar = opened.hotbar_inventories(players[0].row_id)
            vehicles = opened.vehicle_inventories(players[0].row_id)
            storages = opened.storage_inventories(players[0].row_id)
            water_storages = opened.water_storages(players[0].row_id)
            inventories = [*carried, *hotbar, *vehicles, *storages]
            if not inventories:
                raise SaveError("No editable item-storage inventory was found for the player")
        except (OSError, SaveError, ValueError) as exc:
            messagebox.showerror("Could not open save", str(exc))
            return

        if self.save:
            self.save.close()
        self.save = opened
        self.player_row_id = players[0].row_id
        self.water_storages = water_storages
        self._set_inventory_options(inventories)
        path = str(opened.path)
        self.path_text.set(path if len(path) <= 56 else f"…{path[-55:]}")
        if self.welcome.winfo_manager():
            self.welcome.pack_forget()
            self.navigation.pack(fill=tk.BOTH, expand=True)
        self._populate_water_storages()
        self._populate_stats()
        self._populate_specializations()
        self._populate_factions()
        self._populate_quests()
        self._refresh_research()
        water_note = f", and {len(water_storages)} water storage(s)" if water_storages else ""
        self.status_text.set(
            f"Opened {opened.path.name} — player {players[0].character_name} — "
            f"{len(carried)} carried, {len(hotbar)} hotbar, "
            f"{len(vehicles)} vehicle, and {len(storages)} storage inventories{water_note}"
        )

    @staticmethod
    def _inventory_label(inventory: Inventory, *, has_water_storage: bool = False) -> str:
        owner = inventory.owner_kind
        if (
            owner not in {"Character", "Controller", "Hotbar", "Bank Vault"}
            and inventory.owner_id is not None
        ):
            owner = f"{owner} #{inventory.owner_id}"
        if inventory.max_item_count is None or inventory.max_item_count < 0:
            capacity = "unlimited slots"
        elif inventory.max_item_count == 0:
            capacity = (
                "0 item slots (Water Storage)"
                if has_water_storage
                else "0 slots (no storage module)"
            )
        else:
            capacity = f"{inventory.max_item_count} slots"
        return f"{owner} — {capacity} (inventory {inventory.inventory_id})"

    def _set_inventory_options(self, inventories: list[Inventory]) -> None:
        self.inventories = inventories
        water_vehicle_ids = {
            ws.owner_id for ws in self.water_storages if ws.source_kind == "vehicle_module"
        }
        self.inventory_choices = {
            self._inventory_label(
                inventory,
                has_water_storage=(
                    inventory.owner_id is not None and inventory.owner_id in water_vehicle_ids
                ),
            ): inventory
            for inventory in inventories
        }
        labels = tuple(self.inventory_choices)
        self.inventory_selector.configure(values=labels, state="readonly")
        self.inventory_choice.set(labels[0])
        self.inventory = self.inventory_choices[labels[0]]
        self._populate_inventory()

    def _select_inventory(self, _event: tk.Event | None = None) -> None:
        inventory = self.inventory_choices.get(self.inventory_choice.get())
        if inventory is None:
            return
        self.inventory = inventory
        self._populate_inventory()
        self.status_text.set(f"Editing {self._inventory_label(inventory)}")

    def _populate_overview(self) -> None:
        for child in self.overview_frame.winfo_children():
            child.destroy()
        if not self.save or self.player_row_id is None:
            return
        overview = self.save.character_overview(self.player_row_id)
        for row, (label, value) in enumerate(overview.items()):
            ttk.Label(self.overview_frame, text=label).grid(row=row, column=0, sticky=tk.W, pady=2)
            ttk.Label(self.overview_frame, text=value, style="Muted.TLabel").grid(
                row=row, column=1, sticky=tk.E, padx=(12, 0), pady=2
            )

    def _populate_stats(self) -> None:
        if not self.save or self.player_row_id is None:
            return
        self._populate_overview()
        player = next(
            (p for p in self.save.players() if p.row_id == self.player_row_id),
            self.save.players()[0],
        )
        self.name_variable.set(player.character_name)
        values = self.save.character_stats(self.player_row_id)
        self.available_stat_keys.clear()
        for definition in CHARACTER_STATS:
            value = values.get(definition.key)
            variable = self.stat_variables[definition.key]
            widget = self.stat_widgets[definition.key]
            if value is None:
                if isinstance(variable, tk.BooleanVar):
                    variable.set(False)
                else:
                    variable.set("Not stored in this save")
                widget.configure(state=tk.DISABLED)
                continue
            self.available_stat_keys.add(definition.key)
            widget.configure(state=tk.NORMAL)
            if isinstance(variable, tk.BooleanVar):
                variable.set(bool(value))
            elif isinstance(value, float):
                variable.set(f"{value:g}")
            else:
                variable.set(str(value))
        progression = self.save.character_progression(self.player_row_id)
        if progression is None:
            self.progression_available = False
            self.estimated_level_text.set("—")
            for key, widget in self.progression_widgets.items():
                self.progression_variables[key].set("Not stored in this save")
                widget.configure(state=tk.DISABLED)
        else:
            self.progression_available = True
            self.estimated_level_text.set(str(progression.estimated_level))
            prog_values = {
                "total_xp_earned": progression.total_xp_earned,
                "total_skill_points": progression.total_skill_points,
                "unspent_skill_points": progression.unspent_skill_points,
                "keystone_bonus_skill_points": progression.keystone_bonus_skill_points,
            }
            for key, widget in self.progression_widgets.items():
                widget.configure(state=tk.NORMAL)
                self.progression_variables[key].set(str(prog_values[key]))
        key_status = self.save.skill_tree_key_status(self.player_row_id)
        if key_status is None:
            self.skill_keys_text.set("Not stored in this save")
            state = tk.DISABLED
        else:
            unlocked, total = key_status
            self.skill_keys_text.set(f"{unlocked} / {total} unlocked")
            state = tk.NORMAL if unlocked < total else tk.DISABLED
        for button in self.unlock_all_skill_trees_buttons:
            button.configure(state=state)

    def max_specializations(self) -> None:
        for (_track_type, name), (xp, level) in zip(
            SPECIALIZATION_TRACKS, self.specialization_variables.values(), strict=True
        ):
            track = self.specialization_catalog[name]
            xp.set(str(track.xp_for_level(track.max_level)))
            level.set(str(track.max_level))

    def sync_specialization_xp(self) -> None:
        for (_track_type, name), (xp, level) in zip(
            SPECIALIZATION_TRACKS, self.specialization_variables.values(), strict=True
        ):
            try:
                value = float(level.get())
            except ValueError:
                continue
            xp.set(str(self.specialization_catalog[name].xp_for_level(int(value))))

    def _sort_perks(self, column: str) -> None:
        reverse = self.perk_sort == (column, False)
        self.perk_sort = (column, reverse)
        self._populate_perk_overview()

    def _preview(self) -> int:
        try:
            return max(0, min(100, int(self.preview_level.get())))
        except (tk.TclError, ValueError):
            return 100

    def _populate_perk_overview(self) -> None:
        self.perk_tree.delete(*self.perk_tree.get_children())
        self.perk_rows.clear()
        level = self._preview()
        owned = (
            self.save.purchased_keystones(self.player_row_id)
            if self.save and self.player_row_id is not None
            else set()
        )
        column, reverse = self.perk_sort
        keys = {
            "#0": lambda perk: ", ".join(perk.effects).casefold(),
            "level": lambda perk: (perk.level, perk.cost),
            "cost": lambda perk: (perk.cost, perk.level),
            "owned": lambda perk: (perk.perk_id in owned, perk.cost),
        }
        for column_id, label in self.perk_labels.items():
            arrow = (" ▼" if reverse else " ▲") if column_id == column else ""
            self.perk_tree.heading(column_id, text=label + arrow)
        for _track_type, name in SPECIALIZATION_TRACKS:
            track = self.specialization_catalog[name]
            unlocked = sorted(track.perks_up_to(level), key=keys[column], reverse=reverse)
            root = self.perk_tree.insert(
                "", tk.END, text=name, values=("", sum(p.cost for p in unlocked), ""), open=True
            )
            self.perk_rows[root] = tuple(p.perk_id for p in unlocked)
            for passive in track.passives:
                self.perk_tree.insert(root, tk.END, text="Passive: " + passive.text_at(level))
            totals = self.perk_tree.insert(root, tk.END, text="Total from perks:", open=True)
            for text in total_bonuses(unlocked):
                self.perk_tree.insert(totals, tk.END, text=text)
            for perk in unlocked:
                row = self.perk_tree.insert(
                    root,
                    tk.END,
                    text=", ".join(perk.effects),
                    values=(perk.level, perk.cost, "yes" if perk.perk_id in owned else ""),
                )
                self.perk_rows[row] = (perk.perk_id,)

    def unlock_perks(self, upto_preview: bool = False) -> None:
        level = self._preview() if upto_preview else 100
        names = [
            perk.perk_id
            for track in self.specialization_catalog.values()
            for perk in track.perks_up_to(level)
        ]
        self._unlock_perk_ids(names)

    def unlock_selected_perks(self) -> None:
        names = [name for row in self.perk_tree.selection() for name in self.perk_rows.get(row, ())]
        if not names:
            messagebox.showinfo("Select a perk", "Select one or more perks first.")
            return
        self._unlock_perk_ids(names)

    def _unlock_perk_ids(self, names: list[str]) -> None:
        if not self.save or self.player_row_id is None:
            return
        try:
            added = self.save.unlock_keystones(self.player_row_id, list(dict.fromkeys(names)))
        except SaveError as exc:
            messagebox.showerror("Could not unlock perks", str(exc))
            return
        self._populate_perk_overview()
        self.status_text.set(f"Unlocked {added} perks (not saved yet)")

    def _populate_specializations(self) -> None:
        if not self.save or self.player_row_id is None:
            return
        self._populate_perk_overview()
        for specialization in self.save.specializations(self.player_row_id):
            xp, level = self.specialization_variables[specialization.track_type]
            xp.set(str(specialization.xp_amount))
            level.set(f"{specialization.level:g}")

    def _populate_factions(self) -> None:
        for child in self.faction_rows.winfo_children():
            child.destroy()
        self.faction_variables.clear()
        if not self.save or self.player_row_id is None:
            self.faction_alignment_ids = {UNALIGNED_FACTION: None}
            self.faction_alignment_box.configure(values=(UNALIGNED_FACTION,), state=tk.DISABLED)
            self.faction_alignment_variable.set(UNALIGNED_FACTION)
            ttk.Label(self.faction_rows, text="Open a save to load factions.").grid(row=0, column=0)
            return
        factions = self.save.faction_reputations(self.player_row_id)
        self.faction_alignment_ids = {
            UNALIGNED_FACTION: None,
            **{faction.name: faction.faction_id for faction in factions},
        }
        if self.save.has_player_faction_table():
            aligned_id = self.save.player_faction_alignment(self.player_row_id)
            aligned_name = next(
                (faction.name for faction in factions if faction.faction_id == aligned_id),
                UNALIGNED_FACTION,
            )
            self.faction_alignment_box.configure(
                values=tuple(self.faction_alignment_ids), state="readonly"
            )
            self.faction_alignment_variable.set(aligned_name)
        else:
            self.faction_alignment_box.configure(values=(), state=tk.DISABLED)
            self.faction_alignment_variable.set("Not stored in this save")
        solari = self.save.solari(self.player_row_id)
        self.solari_entry.configure(state=tk.DISABLED if solari is None else tk.NORMAL)
        self.solari_variable.set("Not stored in this save" if solari is None else str(solari))
        scrip = self.save.house_scrip(self.player_row_id)
        self.house_scrip_entry.configure(state=tk.DISABLED if scrip is None else tk.NORMAL)
        self.house_scrip_variable.set("Not stored in this save" if scrip is None else str(scrip))
        ttk.Label(self.faction_rows, text="Faction").grid(row=0, column=0, sticky=tk.W)
        ttk.Label(self.faction_rows, text="Level").grid(row=0, column=1, sticky=tk.W, padx=(30, 0))
        ttk.Label(self.faction_rows, text="Reputation points").grid(
            row=0, column=2, sticky=tk.W, padx=(20, 0)
        )
        ttk.Label(self.faction_rows, text="Maximum").grid(
            row=0, column=3, sticky=tk.W, padx=(20, 0)
        )
        for row, faction in enumerate(factions, start=1):
            amount = tk.StringVar(value=str(faction.reputation_amount))
            level = tk.StringVar(value=str(faction.level))
            self.faction_variables[faction.faction_id] = (amount, level)
            ttk.Label(self.faction_rows, text=faction.name).grid(
                row=row, column=0, sticky=tk.W, pady=5
            )
            level_selector = ttk.Combobox(
                self.faction_rows,
                textvariable=level,
                values=tuple(range(faction.max_level + 1)),
                state="readonly",
                width=8,
            )
            level_selector.grid(row=row, column=1, padx=(30, 0), pady=5)
            level_selector.bind(
                "<<ComboboxSelected>>",
                lambda _event, faction_name=faction.name, level_var=level, amount_var=amount: (
                    amount_var.set(
                        str(faction_minimum_reputation(faction_name, int(level_var.get())))
                    )
                ),
            )
            ttk.Entry(self.faction_rows, textvariable=amount, width=20).grid(
                row=row, column=2, padx=(20, 0), pady=5
            )
            ttk.Label(
                self.faction_rows,
                text=f"Level {faction.max_level} / {faction.max_reputation:,} points",
            ).grid(row=row, column=3, sticky=tk.W, padx=(20, 0), pady=5)

    def rename_character(self) -> None:
        if not self.save or self.player_row_id is None:
            messagebox.showinfo("Open a save", "Open a game.db file first.")
            return
        try:
            name = self.save.rename_player(self.player_row_id, self.name_variable.get())
        except SaveError as exc:
            messagebox.showerror("Invalid character name", str(exc))
            return
        self._populate_stats()
        self.status_text.set(f"Renamed character to {name} in memory (not saved yet)")

    def apply_stats(self) -> None:
        if not self.save or self.player_row_id is None:
            messagebox.showinfo("Open a save", "Open a game.db file first.")
            return
        definitions = {definition.key: definition for definition in CHARACTER_STATS}
        updates: dict[str, int | float | bool] = {}
        try:
            for key in self.available_stat_keys:
                definition = definitions[key]
                raw = self.stat_variables[key].get()
                if definition.kind == "boolean":
                    updates[key] = bool(raw)
                elif definition.kind == "integer":
                    updates[key] = int(str(raw))
                else:
                    updates[key] = float(str(raw))
            typed_name = self.name_variable.get().strip()
            player = next(
                (p for p in self.save.players() if p.row_id == self.player_row_id),
                self.save.players()[0],
            )
            prog_updates: dict[str, int] | None = None
            if self.progression_available:
                prog_updates = {
                    key: int(str(var.get()))
                    for key, var in self.progression_variables.items()
                }
            self.save.update_character_stats(self.player_row_id, updates)
            if typed_name != player.character_name:
                self.save.rename_player(self.player_row_id, typed_name)
            if prog_updates is not None:
                self.save.update_character_progression(
                    self.player_row_id,
                    total_xp_earned=prog_updates["total_xp_earned"],
                    total_skill_points=prog_updates["total_skill_points"],
                    unspent_skill_points=prog_updates["unspent_skill_points"],
                    keystone_bonus_skill_points=prog_updates["keystone_bonus_skill_points"],
                )
        except (SaveError, TypeError, ValueError, tk.TclError) as exc:
            messagebox.showerror("Invalid character statistic", str(exc))
            return
        self._populate_stats()
        self.status_text.set("Applied character statistics in memory (not saved yet)")

    def unlock_all_skill_trees(self) -> None:
        if not self.save or self.player_row_id is None:
            return
        try:
            unlocked_now, total = self.save.unlock_all_skill_trees(self.player_row_id)
        except SaveError as exc:
            messagebox.showerror("Could not unlock skill trees", str(exc))
            return
        self._populate_stats()
        self._refresh_save_state()
        if unlocked_now:
            self.status_text.set(
                f"Unlocked {unlocked_now} skill tree & capstone gates "
                f"({total}/{total} unlocked, not saved yet)"
            )
        else:
            messagebox.showinfo(
                "Already unlocked",
                f"All {total} skill tree and capstone gates are already unlocked.",
            )

    def apply_specializations(self) -> None:
        if not self.save or self.player_row_id is None:
            messagebox.showinfo("Open a save", "Open a game.db file first.")
            return
        try:
            updates = {
                track_type: (int(xp.get()), float(level.get()))
                for track_type, (xp, level) in self.specialization_variables.items()
            }
            self.save.update_specializations(self.player_row_id, updates)
        except (SaveError, TypeError, ValueError, tk.TclError) as exc:
            messagebox.showerror("Invalid specialization", str(exc))
            return
        self._populate_specializations()
        self.status_text.set("Applied specialization XP and levels in memory (not saved yet)")

    def apply_factions(self) -> None:
        if not self.save or self.player_row_id is None:
            messagebox.showinfo("Open a save", "Open a game.db file first.")
            return
        try:
            updates = {
                faction_id: int(amount.get())
                for faction_id, (amount, _level) in self.faction_variables.items()
            }
            current_solari = self.save.solari(self.player_row_id)
            solari = None if current_solari is None else int(self.solari_variable.get())
            current_scrip = self.save.house_scrip(self.player_row_id)
            scrip = None if current_scrip is None else int(self.house_scrip_variable.get())
            self.save.update_faction_reputations(self.player_row_id, updates)
            if self.save.has_player_faction_table():
                selected_alignment = self.faction_alignment_ids.get(
                    self.faction_alignment_variable.get()
                )
                self.save.set_player_faction_alignment(self.player_row_id, selected_alignment)
            if solari is not None and solari != current_solari:
                self.save.set_solari(self.player_row_id, solari)
            if scrip is not None and scrip != current_scrip:
                self.save.set_house_scrip(self.player_row_id, scrip)
        except (SaveError, TypeError, ValueError, tk.TclError) as exc:
            messagebox.showerror("Invalid faction reputation or currency", str(exc))
            return
        self._populate_factions()
        self.status_text.set("Applied faction alignment, reputation and currency (not saved yet)")

    def _populate_inventory(self) -> None:
        for row_id in self.inventory_tree.get_children():
            self.inventory_tree.delete(row_id)
        self.inventory_rows.clear()
        if not self.save or not self.inventory:
            self.inventory_weight_text.set("Max inventory weight: —")
            return
        records = self.save.inventory_items(self.inventory.inventory_id)
        self.inventory_weight_text.set(
            inventory_weight_summary(self.inventory, records, self.catalog_by_id)
        )
        needle = self.inventory_search.get().strip().casefold()
        for record in records:
            catalog_item = catalog_item_for_template(self.catalog_by_id, record.template_id)
            name = catalog_item.display_name if catalog_item else record.template_id
            if needle and needle not in f"{name} {record.template_id}".casefold():
                continue
            category = catalog_item.category if catalog_item else ""
            selected_category = self.inventory_category.get()
            if selected_category != ALL_CATEGORIES and category != selected_category:
                continue
            if not grade_matches(self.inventory_grade.get(), record.quality_level):
                continue
            weight = catalog_item.item_size if catalog_item else None
            row_id = self.inventory_tree.insert(
                "",
                tk.END,
                values=(
                    record.position_index,
                    name,
                    record.template_id,
                    category,
                    record.stack_size,
                    record.quality_level,
                    durability_summary(record, catalog_item),
                    capacity_summary(record),
                    "" if weight is None else _display_number(weight),
                    "" if weight is None else _display_number(weight * record.stack_size),
                ),
            )
            self.inventory_rows[row_id] = record
        self._sort_tree(self.inventory_tree)

    def _populate_catalog(self) -> None:
        for row_id in self.catalog_tree.get_children():
            self.catalog_tree.delete(row_id)
        self.catalog_rows.clear()
        needle = self.catalog_search.get().strip().casefold()
        selected_category = self.catalog_category.get()
        matches = [
            choice
            for choice in self.catalog_choices
            if (not needle or needle in choice.search_text)
            and (selected_category == ALL_CATEGORIES or choice.item.category == selected_category)
            and grade_matches(self.catalog_grade.get(), choice.quality_level)
        ]
        key_functions = {
            "name": lambda choice: (
                choice.display_name.casefold(),
                choice.item.template_id.casefold(),
            ),
            "template": lambda choice: (
                choice.item.template_id.casefold(),
                choice.quality_level,
            ),
            "category": lambda choice: (
                choice.item.category.casefold(),
                choice.display_name.casefold(),
            ),
            "grade": lambda choice: (
                choice.quality_level,
                choice.item.display_name.casefold(),
            ),
            "stack": lambda choice: (
                choice.item.max_stack_size,
                choice.display_name.casefold(),
            ),
            "weight": lambda choice: (
                choice.item.item_size,
                choice.display_name.casefold(),
            ),
        }
        matches.sort(
            key=key_functions[self.catalog_sort_column],
            reverse=self.catalog_sort_reverse,
        )
        for choice in matches:
            item = choice.item
            flags = []
            if item.status != "current":
                flags.append(item.status)
            if not item.enabled:
                flags.append("disabled")
            category = item.category + (f" ({', '.join(flags)})" if flags else "")
            row_id = self.catalog_tree.insert(
                "",
                tk.END,
                values=(
                    choice.display_name,
                    item.template_id,
                    category,
                    choice.quality_level or "",
                    item.max_stack_size,
                    _display_number(item.item_size),
                ),
            )
            self.catalog_rows[row_id] = choice
        self.catalog_count_text.set(f"Showing {len(matches):,}")
        direction = "▼" if self.catalog_sort_reverse else "▲"
        for column, label in self.catalog_heading_labels.items():
            suffix = f" {direction}" if column == self.catalog_sort_column else ""
            self.catalog_tree.heading(column, text=label + suffix)

    def _sort_catalog(self, column: str) -> None:
        if column == self.catalog_sort_column:
            self.catalog_sort_reverse = not self.catalog_sort_reverse
        else:
            self.catalog_sort_column = column
            self.catalog_sort_reverse = False
        self._populate_catalog()

    def _selected_inventory_item(self) -> InventoryItem | None:
        selected = self.inventory_tree.selection()
        return self.inventory_rows.get(selected[0]) if selected else None

    def _selected_catalog_choice(self) -> CatalogChoice | None:
        selected = self.catalog_tree.selection()
        return self.catalog_rows.get(selected[0]) if selected else None

    def _projected_volume(
        self,
        template_id: str,
        quantity: int,
        replacing: InventoryItem | None = None,
    ) -> float:
        if not self.save or not self.inventory:
            return 0.0
        total = 0.0
        for record in self.save.inventory_items(self.inventory.inventory_id):
            if replacing and record.item_id == replacing.item_id:
                continue
            catalog_item = catalog_item_for_template(self.catalog_by_id, record.template_id)
            if catalog_item:
                total += catalog_item.item_size * record.stack_size
        added = catalog_item_for_template(self.catalog_by_id, template_id)
        return total + ((added.item_size * quantity) if added else 0.0)

    def _volume_allowed(
        self,
        template_id: str,
        quantity: int,
        replacing: InventoryItem | None = None,
    ) -> bool:
        if not self.inventory or self.inventory.max_item_volume is None:
            return True
        maximum = self.inventory.max_item_volume
        if maximum < 0 or (self.inventory.inventory_type == HOTBAR_INVENTORY_TYPE and maximum == 0):
            return True
        projected = self._projected_volume(template_id, quantity, replacing)
        if projected <= maximum:
            return True
        messagebox.showerror(
            "Inventory volume exceeded",
            f"This edit would use approximately {projected:g} of {maximum:g} inventory volume.",
        )
        return False

    def add_item(self) -> None:
        if not self.save or not self.inventory:
            messagebox.showinfo("Open a save", "Open a game.db file first.")
            return
        choice = self._selected_catalog_choice()
        if not choice:
            messagebox.showinfo("Select an item", "Select an item from the catalog first.")
            return
        item = choice.item
        grade = resolved_add_grade(item, choice.quality_level, self.always_max_grade.get())
        try:
            quantity = int(self.quantity.get())
        except (TypeError, ValueError, tk.TclError):
            messagebox.showerror("Invalid quantity", "Quantity must be a positive whole number.")
            return
        if quantity <= 0 or quantity > item.max_stack_size:
            messagebox.showerror(
                "Invalid quantity",
                f"{item.display_name} supports stacks from 1 to {item.max_stack_size}.",
            )
            return
        if not self._volume_allowed(item.template_id, quantity):
            return
        if (item.status != "current" or not item.enabled) and not messagebox.askyesno(
            "Potentially unsafe item",
            f"This catalog entry is {item.status}"
            f"{' and disabled' if not item.enabled else ''}. Add it anyway?",
        ):
            return
        stats = fresh_item_stats(item, self.save.stats_for_template(item.template_id))
        try:
            self.save.add_item(
                self.inventory.inventory_id,
                item.template_id,
                quantity,
                stats,
                quality_level=grade,
            )
        except SaveError as exc:
            messagebox.showerror("Could not add item", str(exc))
            return
        self._populate_inventory()
        self._refresh_save_state()
        grade_text = f", Grade {grade}" if grade else ""
        self.status_text.set(f"Added {quantity} × {item.display_name}{grade_text} (not saved yet)")

    def _selected_inventory_items(self) -> list[InventoryItem]:
        return [
            self.inventory_rows[row_id]
            for row_id in self.inventory_tree.selection()
            if row_id in self.inventory_rows
        ]

    def _max_stack(self, record: InventoryItem) -> int:
        catalog_item = catalog_item_for_template(self.catalog_by_id, record.template_id)
        return catalog_item.max_stack_size if catalog_item else 1_000_000

    def _set_quantities(self, targets: list[tuple[InventoryItem, int]]) -> None:
        changed = 0
        for record, value in targets:
            if value == record.stack_size:
                continue
            if not self._volume_allowed(record.template_id, value, replacing=record):
                break
            try:
                self.save.update_stack_size(record.item_id, value)
            except SaveError as exc:
                messagebox.showerror("Could not change quantity", str(exc))
                break
            changed += 1
        self._populate_inventory()
        self.status_text.set(f"Changed quantity on {changed} stack(s) (not saved yet)")

    def edit_quantity(self) -> None:
        if not self.save:
            return
        records = self._selected_inventory_items()
        if not records:
            messagebox.showinfo("Select an item", "Select one or more inventory stacks first.")
            return
        maximum = min(self._max_stack(record) for record in records)
        label = records[0].template_id if len(records) == 1 else f"{len(records)} stacks"
        value = simpledialog.askinteger(
            "Change quantity",
            f"New quantity for {label} (maximum {maximum}):",
            initialvalue=min(records[0].stack_size, maximum),
            minvalue=1,
            maxvalue=maximum,
            parent=self.root,
        )
        if value is not None:
            self._set_quantities([(record, value) for record in records])

    def fill_to_max_stack(self) -> None:
        if not self.save:
            return
        records = self._selected_inventory_items()
        if not records:
            messagebox.showinfo("Select an item", "Select one or more inventory stacks first.")
            return
        self._set_quantities([(record, self._max_stack(record)) for record in records])

    def edit_mods(self) -> None:
        if not self.save:
            return
        record = self._selected_inventory_item()
        item = catalog_item_for_template(self.catalog_by_id, record.template_id) if record else None
        if not record or not item:
            messagebox.showinfo("Select gear", "Select a weapon or armor piece first.")
            return
        if not any(tag.startswith(("Items.Holsters", "Items.Clothes")) for tag in item.tags):
            messagebox.showinfo("No mod slots", "Only weapons and armor can hold mods.")
            return

        def names(key: str) -> str:
            found = self.catalog_by_id.get(key.casefold())
            return found.display_name if found else key

        ModsDialog(
            self.root,
            self.save,
            record,
            item,
            self.augment_catalog,
            names,
            lambda: self.status_text.set(f"Updated mods on {item.display_name} (not saved yet)"),
        )

    def edit_durability(self) -> None:
        if not self.save:
            return
        record = self._selected_inventory_item()
        if not record:
            messagebox.showinfo("Select an item", "Select an inventory item first.")
            return
        catalog_item = catalog_item_for_template(self.catalog_by_id, record.template_id)
        maximum = effective_max_durability(record, catalog_item)
        if maximum is None:
            messagebox.showinfo(
                "Durability unavailable",
                "This item does not have a verified maximum durability.",
            )
            return
        value = simpledialog.askfloat(
            "Change durability",
            f"Current durability for {record.template_id} (maximum {maximum:g}):",
            initialvalue=record.durability if record.durability is not None else maximum,
            minvalue=0.0,
            maxvalue=maximum,
            parent=self.root,
        )
        if value is None:
            return
        try:
            self.save.update_item_durability(record.item_id, value, maximum)
        except SaveError as exc:
            messagebox.showerror("Could not change durability", str(exc))
            return
        self._populate_inventory()
        self.status_text.set(
            f"Changed {record.template_id} durability to {_display_number(value)}/"
            f"{_display_number(maximum)} (not saved yet)"
        )

    def edit_capacity(self) -> None:
        if not self.save:
            return
        record = self._selected_inventory_item()
        if not record:
            messagebox.showinfo("Select an item", "Select an inventory item first.")
            return
        spec = item_capacity_spec(record.template_id)
        if spec is not None:
            kind = spec.kind
            resource_type = record.fillable_type or spec.resource_type
            raw_current = record.fillable_amount if kind == "fillable" else record.fuel_amount
            current_val = 0.0 if raw_current is None else raw_current
            max_val: float | None = spec.max_capacity
            unit = spec.unit
        elif record.fillable_amount is not None:
            kind = "fillable"
            resource_type = record.fillable_type
            current_val = record.fillable_amount
            max_val = None
            unit = "mL"
        elif record.fuel_amount is not None:
            kind = "fuel"
            resource_type = "Fuel"
            current_val = record.fuel_amount
            max_val = None
            unit = ""
        else:
            messagebox.showinfo(
                "Capacity unavailable",
                "This item does not store water, blood, or fuel.",
            )
            return

        max_hint = (
            f"maximum {_display_number(max_val)}" if max_val is not None else "unknown maximum"
        )
        unit_suffix = f" {unit}" if unit else ""
        value = simpledialog.askfloat(
            "Change capacity",
            f"Current {resource_type or 'capacity'} for {record.template_id} "
            f"({max_hint}{unit_suffix}):",
            initialvalue=current_val,
            minvalue=0.0,
            maxvalue=max_val if max_val is not None else 1_000_000.0,
            parent=self.root,
        )
        if value is None:
            return
        try:
            changed = self.save.update_item_fill_amount(
                record.item_id,
                value,
                kind=kind,
                resource_type=resource_type,
                maximum=max_val,
            )
        except SaveError as exc:
            messagebox.showerror("Could not change capacity", str(exc))
            return
        self._populate_inventory()
        self._refresh_save_state()
        if changed:
            max_text = _display_number(max_val) if max_val is not None else "?"
            self.status_text.set(
                f"Changed {record.template_id} {resource_type or 'capacity'} to "
                f"{_display_number(value)}/{max_text}{unit_suffix} (not saved yet)"
            )
        else:
            self.status_text.set(f"{record.template_id} capacity unchanged")

    def refill_to_max(self) -> None:
        if not self.save or not self.inventory:
            messagebox.showinfo("Open a save", "Open a game.db file first.")
            return
        records = self._selected_inventory_items()
        if not records:
            messagebox.showinfo("Select an item", "Select one or more inventory items first.")
            return
        refilled = 0
        already_full = 0
        skipped = 0
        for record in records:
            spec = item_capacity_spec(record.template_id)
            if spec is None:
                skipped += 1
                continue
            current = record.fillable_amount if spec.kind == "fillable" else record.fuel_amount
            if current is not None and current >= spec.max_capacity:
                already_full += 1
                continue
            try:
                if self.save.update_item_fill_amount(
                    record.item_id,
                    spec.max_capacity,
                    kind=spec.kind,
                    resource_type=record.fillable_type or spec.resource_type,
                    maximum=spec.max_capacity,
                ):
                    refilled += 1
                else:
                    already_full += 1
            except SaveError as exc:
                messagebox.showerror("Could not refill item", str(exc))
                break
        self._populate_inventory()
        self._refresh_save_state()
        if refilled:
            notes = []
            if already_full:
                notes.append(f"{already_full} already full")
            if skipped:
                notes.append(f"{skipped} non-capacity")
            suffix = f" ({', '.join(notes)})" if notes else ""
            self.status_text.set(
                f"Refilled {refilled} container item(s) to max{suffix} (not saved yet)"
            )
        else:
            messagebox.showinfo(
                "Nothing to refill",
                "Selected item(s) are either already full or do not have a known max capacity.",
            )

    def upgrade_to_max_grade(self) -> None:
        if not self.save or not self.inventory:
            messagebox.showinfo("Open a save", "Open a game.db file first.")
            return
        records = self._selected_inventory_items()
        if not records:
            messagebox.showinfo("Select an item", "Select one or more inventory items first.")
            return
        upgraded = 0
        already_max = 0
        skipped_ungraded = 0
        for record in records:
            catalog_item = catalog_item_for_template(self.catalog_by_id, record.template_id)
            target = (
                max(catalog_item.quality_levels)
                if catalog_item and catalog_item.quality_levels
                else 0
            )
            if target == 0:
                skipped_ungraded += 1
                continue
            if record.quality_level >= target:
                already_max += 1
                continue
            try:
                if self.save.update_item_quality_level(record.item_id, target):
                    upgraded += 1
            except SaveError as exc:
                messagebox.showerror("Could not upgrade grade", str(exc))
                break
        self._populate_inventory()
        self._refresh_save_state()
        if upgraded:
            notes = []
            if already_max:
                notes.append(f"{already_max} already max")
            if skipped_ungraded:
                notes.append(f"{skipped_ungraded} ungraded")
            suffix = f" ({', '.join(notes)})" if notes else ""
            self.status_text.set(
                f"Upgraded {upgraded} item(s) to max grade{suffix} (not saved yet)"
            )
        else:
            messagebox.showinfo(
                "Nothing to upgrade",
                "Selected item(s) are either already at max grade or do not have grades.",
            )

    def remove_item(self) -> None:
        if not self.save:
            return
        record = self._selected_inventory_item()
        if not record:
            messagebox.showinfo("Select an item", "Select an inventory stack first.")
            return
        if not messagebox.askyesno(
            "Remove item?",
            f"Remove the entire stack of {record.template_id}?\n\n"
            "This remains reversible until Save.",
        ):
            return
        try:
            self.save.remove_item(record.item_id)
        except SaveError as exc:
            messagebox.showerror("Could not remove item", str(exc))
            return
        self._populate_inventory()
        self.status_text.set(f"Removed {record.template_id} (not saved yet)")

    def _refresh_inventory_presets(self, select: str | None = None) -> None:
        self.inventory_presets = load_inventory_presets()
        names = tuple(sorted(self.inventory_presets, key=str.casefold))
        self.inventory_preset_selector.configure(values=names)
        current = self.inventory_preset_choice.get()
        if select and select in self.inventory_presets:
            chosen = select
        elif current in self.inventory_presets:
            chosen = current
        elif names:
            chosen = names[0]
        else:
            chosen = ""
        self.inventory_preset_choice.set(chosen)
        self.delete_preset_button.configure(state=tk.NORMAL if names else tk.DISABLED)
        self._refresh_save_state()

    def save_inventory_preset_as(self) -> None:
        if not self.save or not self.inventory:
            messagebox.showinfo("Open a save", "Open a game.db file first.")
            return
        records = self._selected_inventory_items()
        if records:
            scope = f"{len(records)} selected item(s)"
        else:
            records = self.save.inventory_items(self.inventory.inventory_id)
            scope = f"all {len(records)} item(s) in {self.inventory.owner_kind}"
        if not records:
            messagebox.showinfo("No items to save", "The selected inventory is empty.")
            return
        raw_name = simpledialog.askstring(
            "Save Preset As",
            f"Preset name for {scope}:",
            parent=self.root,
        )
        if raw_name is None:
            return
        name = raw_name.strip()
        if not name:
            messagebox.showerror("Invalid preset name", "Enter a preset name.")
            return
        if name in self.inventory_presets and not messagebox.askyesno(
            "Overwrite preset?", f"Replace existing preset '{name}'?"
        ):
            return
        entries = serialize_inventory_preset_items(records)
        try:
            saved_name = save_inventory_preset(name, entries)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Could not save preset", str(exc))
            return
        self._refresh_inventory_presets(select=saved_name)
        self.status_text.set(f"Saved preset '{saved_name}' ({len(entries)} item(s))")

    def apply_inventory_preset(self) -> None:
        if not self.save or not self.inventory:
            messagebox.showinfo("Open a save", "Open a game.db file first.")
            return
        name = self.inventory_preset_choice.get()
        entries = self.inventory_presets.get(name)
        if not entries:
            messagebox.showinfo("No preset selected", "Save or select an item preset first.")
            return
        current_items = self.save.inventory_items(self.inventory.inventory_id)
        if self.inventory.max_item_count is not None and self.inventory.max_item_count >= 0:
            free_slots = max(0, self.inventory.max_item_count - len(current_items))
            if len(entries) > free_slots:
                messagebox.showerror(
                    "Not enough free slots",
                    f"Preset '{name}' needs {len(entries)} slot(s), but "
                    f"{self.inventory.owner_kind} has {free_slots} free.",
                )
                return

        current_vol = 0.0
        for record in current_items:
            cat_item = catalog_item_for_template(self.catalog_by_id, record.template_id)
            if cat_item:
                current_vol += cat_item.item_size * record.stack_size
        preset_vol = 0.0
        for entry in entries:
            tid = str(entry["template_id"]).strip()
            qty = max(1, int(entry.get("stack_size", 1)))
            cat_item = catalog_item_for_template(self.catalog_by_id, tid)
            if cat_item:
                preset_vol += cat_item.item_size * qty
        projected = current_vol + preset_vol
        max_vol = self.inventory.max_item_volume
        if (
            max_vol is not None
            and max_vol >= 0
            and not (self.inventory.inventory_type == HOTBAR_INVENTORY_TYPE and max_vol == 0)
            and projected > max_vol
            and not messagebox.askyesno(
                "Inventory volume exceeded",
                f"Adding preset '{name}' will use approximately {projected:g} of "
                f"{max_vol:g} inventory volume (over-encumbered).\n\n"
                f"Add all {len(entries)} item(s) anyway?",
            )
        ):
            return

        added = 0
        for entry in entries:
            template_id = str(entry["template_id"]).strip()
            stack_size = max(1, int(entry.get("stack_size", 1)))
            quality_level = max(0, int(entry.get("quality_level", 0)))
            raw_stats = entry.get("stats")
            stats: str | None = None
            if isinstance(raw_stats, str):
                try:
                    if isinstance(json.loads(raw_stats), dict):
                        stats = raw_stats
                except (TypeError, ValueError, json.JSONDecodeError):
                    stats = None
            if stats is None:
                cat_item = catalog_item_for_template(self.catalog_by_id, template_id)
                if cat_item is not None:
                    stats = fresh_item_stats(
                        cat_item, self.save.stats_for_template(template_id)
                    )
                else:
                    stats = '{"FItemStackAndDurabilityStats":[[],{}]}'
            try:
                self.save.add_item(
                    self.inventory.inventory_id,
                    template_id,
                    stack_size,
                    stats,
                    quality_level=quality_level,
                )
            except SaveError as exc:
                messagebox.showerror("Could not add preset item", str(exc))
                break
            added += 1

        self._populate_inventory()
        self._refresh_save_state()
        if added:
            self.status_text.set(
                f"Added {added} item(s) from preset '{name}' (not saved yet)"
            )

    def delete_selected_inventory_preset(self) -> None:
        name = self.inventory_preset_choice.get()
        if name not in self.inventory_presets:
            return
        if not messagebox.askyesno("Delete preset?", f"Delete item preset '{name}'?"):
            return
        try:
            delete_inventory_preset(name)
        except OSError as exc:
            messagebox.showerror("Could not delete preset", str(exc))
            return
        self._refresh_inventory_presets()
        self.status_text.set(f"Deleted preset '{name}'")

    def show_backups(self) -> None:
        if not self.save:
            messagebox.showinfo("No save open", "Open a save first.")
            return
        BackupsDialog(self.root, self.save.path, self._restore_backup)

    def _restore_backup(self, backup: Path) -> None:
        if not self.save or not self._discard_allowed():
            return
        path = self.save.path
        self.save.close()
        self.save = None
        try:
            safety = restore_backup(backup, path)
        except OSError as exc:
            messagebox.showerror("Restore failed", str(exc))
            if path.exists():
                self._open_path(path)
            return
        self._open_path(path)
        self.status_text.set(f"Restored {backup.name}")
        detail = f"\n\nSafety copy: {safety.name}" if safety else ""
        messagebox.showinfo("Backup restored", f"Restored {backup.name}.{detail}")

    def save_changes(self) -> None:
        if not self.save:
            return
        if not self.save.dirty:
            messagebox.showinfo("No changes", "There are no unsaved changes.")
            return
        if not messagebox.askyesno(
            "Save changes?",
            "Confirm Dune: Awakening is fully closed. A timestamped backup will be created first.",
        ):
            return
        try:
            backup = self.save.save()
        except (OSError, SaveError) as exc:
            messagebox.showerror("Save failed", str(exc))
            return
        detail = f"\nBackup: {backup}" if backup else ""
        messagebox.showinfo(
            "Save complete", f"The edited save passed validation and was written.{detail}"
        )
        self.status_text.set("Saved and validated successfully")

    def _on_close(self) -> None:
        if (
            self.save
            and self.save.dirty
            and not messagebox.askyesno(
                "Discard unsaved changes?", "Close without saving the current edits?"
            )
        ):
            return
        if self.save:
            self.save.close()
        self.root.destroy()

    def _start_update_check(self) -> None:
        thread = threading.Thread(target=self._fetch_update, daemon=True)
        thread.start()
        self.root.after(100, self._poll_update_check)

    def _fetch_update(self) -> None:
        self._update_results.put(check_for_update(__version__))

    def _poll_update_check(self) -> None:
        try:
            release = self._update_results.get_nowait()
        except queue.Empty:
            self.root.after(100, self._poll_update_check)
            return
        if release is not None:
            self._prompt_for_update(release)

    def _prompt_for_update(self, release: ReleaseInfo) -> None:
        release_name = release.name or release.tag_name
        if messagebox.askyesno(
            "Update available",
            f"{release_name} is available.\n\n"
            f"Installed version: {__version__}\n"
            f"Available version: {release.tag_name}\n\n"
            "Open GitHub Releases to download and install it?",
            parent=self.root,
        ):
            webbrowser.open(RELEASES_PAGE_URL, new=2)


def main() -> None:
    if os.name == "nt":
        # Without this, Windows stretches the window bitmap at 125%+ display scaling (blurry).
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    try:
        SaveEditorApp(root)
    except (OSError, ValueError) as exc:
        root.withdraw()
        messagebox.showerror("Startup failed", str(exc))
        root.destroy()
        raise SystemExit(1) from exc
    root.mainloop()


if __name__ == "__main__":
    main()
