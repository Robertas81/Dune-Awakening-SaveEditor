"""Augment (mod) compatibility, loadout presets, specialization overview, backups."""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterable
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

AUGMENT_CATALOG_FORMAT_VERSION = 2
# Observed maxima in a real save with the slot-granting perks bought: weapons 3, armor 2.
MAX_WEAPON_AUGMENTS = 3
MAX_ARMOR_AUGMENTS = 2
MAX_AUGMENT_GRADE = 5
BACKUP_DIRECTORY_NAME = "Save Editor Backups"


@dataclass(frozen=True, slots=True)
class Augment:
    tags: tuple[str, ...]
    stat_count: int  # StatRolls entries the game stores for this augment


def max_augment_slots(item_tags: tuple[str, ...]) -> int:
    return (
        MAX_ARMOR_AUGMENTS
        if any(t.startswith("Items.Clothes") for t in item_tags)
        else (MAX_WEAPON_AUGMENTS)
    )


def _export(payload: Any) -> dict[str, Any]:
    """FModel exports are either one object or a list holding it."""
    return payload[0] if isinstance(payload, list) else payload


def augment_catalog_from_fmodel(items_directory: Path | str) -> dict[str, dict[str, Any]]:
    """Map augment row IDs to applicable item tags and stat count (FModel Systems/Items)."""
    root = Path(items_directory)
    table = json.loads((root / "DT_ItemTable_Augments.json").read_text(encoding="utf-8"))
    result: dict[str, dict[str, Any]] = {}
    for key, row in _export(table)["Rows"].items():
        data = ((row.get("AugmentStaticStats") or {}).get("AugmentData")) or {}
        name = str(data.get("ObjectName", "")).split("'")[-2:-1]
        asset = next(root.glob(f"Upgrades/**/{name[0]}.json"), None) if name else None
        if asset is None:
            continue
        props = _export(json.loads(asset.read_text(encoding="utf-8")))["Properties"]
        tags = [t["TagName"] for t in props.get("ApplicableItems", {}).get("TagDictionary", [])]
        result[key] = {"tags": tags, "stats": len(props.get("StatsData", []))}
    return result


def write_augment_catalog(catalog: dict[str, dict[str, Any]], destination: Path | str) -> None:
    payload = {"format_version": AUGMENT_CATALOG_FORMAT_VERSION, "augments": catalog}
    Path(destination).write_text(json.dumps(payload, indent=1, sort_keys=True), encoding="utf-8")


def load_augment_catalog(path: Path | str | None = None) -> dict[str, Augment]:
    default = files("dune_save_editor.data") / "augment_catalog.json"
    source = Path(path) if path else Path(str(default))
    payload = json.loads(source.read_text(encoding="utf-8"))
    if payload.get("format_version") != AUGMENT_CATALOG_FORMAT_VERSION:
        raise ValueError("Unsupported augment catalog format")
    return {
        key: Augment(tuple(row["tags"]), int(row["stats"]))
        for key, row in payload["augments"].items()
    }


def augment_fits(augment_tags: tuple[str, ...], item_tags: tuple[str, ...]) -> bool:
    """True when any applicable tag is a prefix of (or equal to) one of the item's tags."""
    return any(
        item_tag == tag or item_tag.startswith(tag + ".")
        for tag in augment_tags
        for item_tag in item_tags
    )


# --- loadout presets -------------------------------------------------------------------------


def default_presets_path() -> Path:
    return Path.home() / ".dune_save_editor_loadouts.json"


def load_presets(path: Path | str | None = None) -> dict[str, list[dict[str, Any]]]:
    source = Path(path) if path else default_presets_path()
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def save_preset(name: str, augments: list[dict[str, Any]], path: Path | str | None = None) -> None:
    name = name.strip()
    if not name:
        raise ValueError("Preset name is required")
    target = Path(path) if path else default_presets_path()
    presets = load_presets(target)
    presets[name] = augments
    target.write_text(json.dumps(presets, indent=1, sort_keys=True), encoding="utf-8")


def delete_preset(name: str, path: Path | str | None = None) -> None:
    target = Path(path) if path else default_presets_path()
    presets = load_presets(target)
    if presets.pop(name, None) is not None:
        target.write_text(json.dumps(presets, indent=1, sort_keys=True), encoding="utf-8")


# --- inventory item presets ------------------------------------------------------------------


def default_inventory_presets_path() -> Path:
    return Path.home() / ".dune_save_editor_inventory_presets.json"


def _clean_preset_stats(raw_stats: str) -> str:
    try:
        payload = json.loads(raw_stats)
    except (TypeError, ValueError, json.JSONDecodeError):
        return '{"FItemStackAndDurabilityStats":[[],{}]}'
    if not isinstance(payload, dict):
        return '{"FItemStackAndDurabilityStats":[[],{}]}'
    cleaned = dict(payload)
    stack_stats = cleaned.get("FItemStackAndDurabilityStats")
    if (
        isinstance(stack_stats, list)
        and len(stack_stats) >= 2
        and isinstance(stack_stats[1], dict)
        and "DecayedMaxDurability" in stack_stats[1]
    ):
        details = dict(stack_stats[1])
        details["CurrentDurability"] = details["DecayedMaxDurability"]
        cleaned["FItemStackAndDurabilityStats"] = [stack_stats[0], details]
    return json.dumps(cleaned, separators=(",", ":"))


def serialize_inventory_preset_items(records: Iterable[Any]) -> list[dict[str, Any]]:
    """Serialize inventory items (grades, mods, and fill stats) with restored durability."""
    return [
        {
            "template_id": str(record.template_id),
            "stack_size": max(1, int(record.stack_size)),
            "quality_level": max(0, int(record.quality_level)),
            "stats": _clean_preset_stats(record.stats),
        }
        for record in records
    ]


def load_inventory_presets(
    path: Path | str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    source = Path(path) if path else default_inventory_presets_path()
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    valid: dict[str, list[dict[str, Any]]] = {}
    for name, entries in payload.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(entries, list):
            continue
        items = [
            entry
            for entry in entries
            if isinstance(entry, dict)
            and isinstance(entry.get("template_id"), str)
            and entry["template_id"].strip()
        ]
        if items:
            valid[name] = items
    return valid


def save_inventory_preset(
    name: str, items: list[dict[str, Any]], path: Path | str | None = None
) -> str:
    cleaned_name = name.strip()
    if not cleaned_name:
        raise ValueError("Preset name is required")
    if not items:
        raise ValueError("At least one item is required for a preset")
    target = Path(path) if path else default_inventory_presets_path()
    presets = load_inventory_presets(target)
    presets[cleaned_name] = items
    target.write_text(json.dumps(presets, indent=1, sort_keys=True), encoding="utf-8")
    return cleaned_name


def delete_inventory_preset(name: str, path: Path | str | None = None) -> bool:
    target = Path(path) if path else default_inventory_presets_path()
    presets = load_inventory_presets(target)
    if presets.pop(name, None) is not None:
        target.write_text(json.dumps(presets, indent=1, sort_keys=True), encoding="utf-8")
        return True
    return False


# --- backups ---------------------------------------------------------------------------------


def list_backups(save_path: Path | str) -> list[Path]:
    """Backups made by DuneSave.save() for this save file, newest first."""
    path = Path(save_path)
    folder = path.parent / BACKUP_DIRECTORY_NAME
    return sorted(
        folder.glob(f"{path.name}.backup-*"),
        key=lambda item: (item.stat().st_mtime, item.name),
        reverse=True,
    )


def restore_backup(backup: Path | str, save_path: Path | str) -> Path | None:
    """Copy a backup over the save, first keeping the current file as a safety copy."""
    backup_path = Path(backup)
    if not backup_path.is_file():
        raise FileNotFoundError(f"Backup file not found: {backup_path}")
    target = Path(save_path)
    safety: Path | None = None
    if target.exists():
        safety = (
            target.parent
            / BACKUP_DIRECTORY_NAME
            / f"{target.name}.backup-prerestore-{int(target.stat().st_mtime)}"
        )
        safety.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, safety)
    shutil.copy2(backup_path, target)

    prefix = f"{target.name}.backup-"
    stamp = (
        backup_path.name.removeprefix(prefix) if backup_path.name.startswith(prefix) else ""
    )
    solo_dir = target.parent / "SOLO"
    if stamp and not stamp.startswith("prerestore") and solo_dir.is_dir():
        for meta_name in ("CharacterData.json", "Level.json"):
            meta_backup = backup_path.parent / f"{meta_name}.backup-{stamp}"
            if not meta_backup.is_file():
                continue
            meta_target = solo_dir / meta_name
            if meta_target.exists():
                meta_safety = (
                    target.parent
                    / BACKUP_DIRECTORY_NAME
                    / f"{meta_name}.backup-prerestore-{int(meta_target.stat().st_mtime)}"
                )
                meta_safety.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(meta_target, meta_safety)
            shutil.copy2(meta_backup, meta_target)
    return safety
