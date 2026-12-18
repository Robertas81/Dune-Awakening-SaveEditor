from dune_save_editor.app import (
    ASSET_DIRECTORY,
    CatalogChoice,
    SaveEditorApp,
    capacity_summary,
    catalog_item_for_template,
    durability_summary,
    effective_max_durability,
    inventory_weight_summary,
    resolved_add_grade,
    visible_catalog_columns,
    visible_inventory_columns,
)
from dune_save_editor.catalog import CatalogItem
from dune_save_editor.save_file import Inventory, InventoryItem


def test_brand_assets_are_bundled_in_supported_formats():
    logo = ASSET_DIRECTORY / "app_logo.png"
    icon_png = ASSET_DIRECTORY / "app_icon.png"
    icon_ico = ASSET_DIRECTORY / "app_icon.ico"

    assert logo.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert icon_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert icon_ico.read_bytes().startswith(b"\x00\x00\x01\x00")


def test_catalog_choice_labels_grade_without_changing_template_id():
    item = CatalogItem(
        template_id="UniqueSda6",
        display_name="Way of the Misr",
        description="",
        max_stack_size=1,
        max_durability=100.0,
        item_size=1.0,
        tags=("Items.Holsters.RangedWeapons.Light.Pistol",),
        enabled=True,
        deprecated=False,
        category_name="Weapons",
        quality_levels=(1, 2, 3, 4, 5),
    )

    assert CatalogChoice(item).display_name == "Way of the Misr"
    assert CatalogChoice(item, 3).display_name == "Way of the Misr Grade 3"
    assert CatalogChoice(item, 3).item.template_id == "UniqueSda6"


def test_saved_template_ids_match_catalog_without_case_sensitivity():
    item = CatalogItem(
        template_id="DewReaper_Prototype",
        display_name="Dew Reaper Mk2",
        description="",
        max_stack_size=1,
        max_durability=100.0,
        item_size=2.0,
        tags=(),
        enabled=True,
        deprecated=False,
        category_name="Weapons",
    )
    catalog_by_id = {item.template_id.casefold(): item}

    matched = catalog_item_for_template(catalog_by_id, "DewReaper_prototype")

    assert matched is item
    assert matched.display_name == "Dew Reaper Mk2"


def test_inventory_weight_summary_shows_current_and_maximum_weight():
    item = CatalogItem(
        template_id="BauxiteOre",
        display_name="Bauxite Ore",
        description="",
        max_stack_size=500,
        max_durability=0.0,
        item_size=0.6,
        tags=(),
        enabled=True,
        deprecated=False,
        category_name="Resources",
    )
    inventory = Inventory(126, 0, 20, 1500.0, "Buggy", 184)
    records = [InventoryItem(1, slot, "BauxiteOre", 500, 0, "{}") for slot in range(5)]

    assert inventory_weight_summary(inventory, records, {item.template_id: item}) == (
        "Max inventory weight: 1,500  •  Estimated load: 1,500"
    )


def test_visible_catalog_columns_can_hide_category_and_keep_weight():
    selections = {
        "name": True,
        "template": True,
        "category": False,
        "grade": False,
        "stack": True,
        "weight": True,
    }

    assert visible_catalog_columns(selections) == ("name", "template", "stack", "weight")


def test_visible_inventory_columns_and_durability_summary():
    selections = {
        "slot": False,
        "name": True,
        "template": False,
        "category": True,
        "quantity": True,
        "quality": False,
        "durability": True,
        "weight": True,
        "total_weight": True,
    }
    record = InventoryItem(
        1,
        0,
        "TestBlade",
        1,
        0,
        '{"FItemStackAndDurabilityStats":[[],{'
        '"CurrentDurability":25.25,"DecayedMaxDurability":50.5}]}',
    )

    assert visible_inventory_columns(selections) == (
        "name",
        "category",
        "quantity",
        "durability",
        "weight",
        "total_weight",
    )
    assert effective_max_durability(record, None) == 50.5
    assert durability_summary(record, None) == "25.25/50.5"


def test_scroll_steps_handle_windows_and_x11_wheel_events():
    from types import SimpleNamespace

    from dune_save_editor.dialogs import ScrollFrame

    assert ScrollFrame._steps(SimpleNamespace(num="??", delta=120)) == -1
    assert ScrollFrame._steps(SimpleNamespace(num="??", delta=-240)) == 2
    assert ScrollFrame._steps(SimpleNamespace(num=4, delta=0)) == -1
    assert ScrollFrame._steps(SimpleNamespace(num=5, delta=0)) == 1


def test_resolved_add_grade_uses_max_grade_only_for_graded_items():
    graded = CatalogItem(
        template_id="UniqueSda6",
        display_name="Way of the Misr",
        description="",
        max_stack_size=1,
        max_durability=100.0,
        item_size=1.0,
        tags=("Items.Holsters.RangedWeapons.Light.Pistol",),
        enabled=True,
        deprecated=False,
        category_name="Weapons",
        quality_levels=(1, 2, 3, 4, 5),
    )
    ungraded = CatalogItem(
        template_id="BauxiteOre",
        display_name="Bauxite Ore",
        description="",
        max_stack_size=500,
        max_durability=0.0,
        item_size=0.6,
        tags=(),
        enabled=True,
        deprecated=False,
        category_name="Resources",
        quality_levels=(),
    )

    assert resolved_add_grade(graded, 0, True) == 5
    assert resolved_add_grade(graded, 2, False) == 2
    assert resolved_add_grade(ungraded, 0, True) == 0


def test_capacity_summary_formats_water_blood_fuel_and_empty_items():
    empty_literjon = InventoryItem(
        1, 0, "Literjon_T6", 1, 0, '{"FItemStackAndDurabilityStats":[[],{}]}'
    )
    partial_literjon = InventoryItem(
        2,
        1,
        "Literjon_T6",
        1,
        0,
        '{"FFillableItemStats":[[],{"CurrentAmount":96.0,"FillableType":"Water"}]}',
    )
    full_hajra = InventoryItem(
        3,
        2,
        "HighCapacityLiterjon_06",
        1,
        0,
        '{"FFillableItemStats":[[],{"CurrentAmount":3000.0,"FillableType":"Water"}]}',
    )
    bloodbag = InventoryItem(
        4,
        3,
        "Bloodsack_Unique_Durable_06",
        1,
        0,
        '{"FFillableItemStats":[[],{"CurrentAmount":30000.0,"FillableType":"Blood"}]}',
    )
    fuel_cell = InventoryItem(
        5,
        4,
        "FuelCanister_Large",
        1,
        0,
        '{"FFuelContainerStats":[[],{"CurrentFuelAmount":399.838775}]}',
    )
    regular_item = InventoryItem(6, 5, "ScrapMetal", 10, 0, "{}")

    assert capacity_summary(empty_literjon) == "0/20,000 mL (Water)"
    assert capacity_summary(partial_literjon) == "96/20,000 mL (Water)"
    assert capacity_summary(full_hajra) == "3,000/3,000 mL (Water)"
    assert capacity_summary(bloodbag) == "30,000/30,000 mL (Blood)"
    assert capacity_summary(fuel_cell) == "399.84/800 (Fuel)"
    assert capacity_summary(regular_item) == ""


def test_inventory_label_handles_storage_bank_and_zero_slot_vehicle():
    assert (
        SaveEditorApp._inventory_label(Inventory(11, 30, 500, 30000.0, "Bank Vault", 62))
        == "Bank Vault — 500 slots (inventory 11)"
    )
    assert (
        SaveEditorApp._inventory_label(Inventory(149, 4, 10, 250.0, "Small Storage Container", 197))
        == "Small Storage Container #197 — 10 slots (inventory 149)"
    )
    assert (
        SaveEditorApp._inventory_label(Inventory(135, 0, 0, 0.0, "Scout Ornithopter", 170))
        == "Scout Ornithopter #170 — 0 slots (no storage module) (inventory 135)"
    )
    assert (
        SaveEditorApp._inventory_label(
            Inventory(534, 0, 0, 0.0, "Assault Ornithopter", 592),
            has_water_storage=True,
        )
        == "Assault Ornithopter #592 — 0 item slots (Water Storage) (inventory 534)"
    )


def test_scroll_frame_ignores_tcl_popdown_string_widgets():
    from types import SimpleNamespace

    from dune_save_editor.dialogs import ScrollFrame

    str_event = SimpleNamespace(
        widget=".!combobox.popdown.f.l", x_root=100, y_root=100, num="??", delta=120
    )
    assert ScrollFrame._find_scroll_frame(str_event) == (None, None)
    ScrollFrame._dispatch_wheel(str_event)
    ScrollFrame._dispatch_shift_wheel(str_event)

    # Verify KeyError from nametowidget inside winfo_containing is also handled safely
    import tkinter as tk

    class _KeyErrorWidget(tk.Misc):
        def winfo_containing(self, _x, _y, displayof=0):
            raise KeyError(".!combobox.popdown.f.l")

    key_event = SimpleNamespace(
        widget=_KeyErrorWidget.__new__(_KeyErrorWidget),
        x_root=100,
        y_root=100,
        num="??",
        delta=-120,
    )
    assert ScrollFrame._find_scroll_frame(key_event) == (None, None)
    ScrollFrame._dispatch_wheel(key_event)
