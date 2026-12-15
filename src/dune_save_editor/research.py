"""The Research tree (FModel Systems/TechKnowledge): schematic nodes, tiers and Intel costs."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

RESEARCH_CATALOG_FORMAT_VERSION = 1
BLUEPRINT_CATALOG_FORMAT_VERSION = 1
# Material tier by folder name. Folders under "Uniques" hold unlockable/unique items, not
# researchable ones, so they are not part of the Research tree.
TIERS = {
    "Salvage": 0,
    "Copper": 1,
    "iron": 2,
    "Steel": 3,
    "Aluminum": 4,
    "Duraluminum": 5,
    "T6": 6,
}
TIER_LABELS = {
    0: "Tier 0 - Salvage",
    1: "Tier 1 - Copper",
    2: "Tier 2 - Iron",
    3: "Tier 3 - Steel",
    4: "Tier 4 - Aluminum",
    5: "Tier 5 - Duraluminum",
    6: "Tier 6 - Plastanium",
}
RESEARCH_CATEGORIES = ("Combat", "Construction", "Exploration", "Vehicles", "WaterDiscipline")
CATEGORY_LABELS = {"WaterDiscipline": "Water Discipline"}


@dataclass(frozen=True, slots=True)
class ResearchNode:
    key: str  # the ItemKey the save stores in m_TechKnowledgeData
    name: str
    kind: str  # "Schematic", "Building" or "Set"
    category: str
    tier: int
    cost: int
    members: tuple[str, ...] = ()  # keys unlocked together with a Set

    @property
    def category_label(self) -> str:
        return CATEGORY_LABELS.get(self.category, self.category)


@dataclass(frozen=True, slots=True)
class BlueprintCatalog:
    """Bundled recipe IDs for Unique items and Augmentations learned as limited-use blueprints."""

    uniques: tuple[str, ...]
    unique_groups: tuple[str, ...]
    augmentations: tuple[str, ...]


def _humanize(text: str) -> str:
    text = re.sub(r"^(T\d+_|RCP_|DA_REC_|DA_BLD_|DA_GRP_)", "", text)
    text = re.sub(r"(_Recipe|_Patent|_Placeable|Recipe)$", "", text)
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text.replace("_", " ")).strip()


def _read(path: Path) -> tuple[str, str, dict[str, Any]]:
    export = json.loads(path.read_text(encoding="utf-8"))
    export = export[0] if isinstance(export, list) else export
    return export["Type"], export["Name"], export.get("Properties", {})


def _load_json(path: Path) -> dict[str, Any]:
    export = json.loads(path.read_text(encoding="utf-8"))
    return export[0] if isinstance(export, list) else export


def research_catalog_from_fmodel(
    tech_directory: Path | str, dune_directory: Path | str | None = None
) -> list[dict[str, Any]]:
    """Read TechKnowledge/Data/TechTreeNodes (research categories only) into plain records.

    Names come from the game's own data: a schematic is named after the item it crafts, a
    building after its ST_Localization_Buildings entry. ``dune_directory`` is the exported
    ``Content/Dune`` folder (default: three levels above ``tech_directory``).
    """
    dune = Path(dune_directory) if dune_directory else Path(tech_directory).parents[2]
    recipes = _load_json(dune / "Systems/Crafting/DT_ItemsCraftingRecipes.json")["Rows"]
    sets = _load_json(dune / "Systems/Building/Data/DT_BuildableUnlockableSetsData.json")["Rows"]
    building_text = _load_json(dune / "Localization/ST_Localization_Buildings.json")["StringTable"][
        "KeysToEntries"
    ]
    item_text = _load_json(dune / "Localization/ST_Localization_Items.json")["StringTable"][
        "KeysToEntries"
    ]
    from dune_save_editor.catalog import load_catalog  # bundled, already localized item names

    item_names = {item.template_id: item.display_name for item in load_catalog()}

    def recipe_name(recipe_id: str) -> str:
        outcome = recipes.get(recipe_id, {}).get("Recipe", {}).get("Outcome") or []
        item = outcome[0]["Key"]["Name"] if outcome else ""
        return (
            item_names.get(item)
            or item_text.get(f"ITEMS/{item.upper()}_NAME")
            or _humanize(recipe_id)
        )

    def building_name(set_name: str) -> str:
        placeables = sets.get(set_name, {}).get("m_Buildables") or []
        keys = [f"BUILDINGS/BUILDING_SET_{set_name.upper()}_NAME"]
        keys += [f"BUILDINGS/{placeables[0]['Name'].upper()}"] if placeables else []
        return next((building_text[k] for k in keys if k in building_text), _humanize(set_name))

    root = Path(tech_directory) / "TechTreeNodes"
    nodes: dict[str, dict[str, Any]] = {}
    group_members: dict[str, list[str]] = {}
    asset_keys: dict[str, str] = {}
    for category in RESEARCH_CATEGORIES:
        for path in sorted((root / category).rglob("*.json")):
            kind, asset, props = _read(path)
            folder = path.parent.name
            if kind.endswith("Recipe"):
                key, label, node_kind = "RCP_" + props["m_RecipeID"]["Name"], None, "Schematic"
                label = recipe_name(props["m_RecipeID"]["Name"])
            elif kind.endswith("Buildable"):
                set_name = props["m_BuildableSet"]["Name"]
                key, node_kind, label = "BLD_" + set_name, "Building", building_name(set_name)
            else:
                key, node_kind = asset, "Set"
                name = props.get("m_GroupName") or {}
                label = name.get("LocalizedString") or name.get("SourceString") or _humanize(asset)
                group_members[key] = [
                    ref["ObjectName"].split("'")[-2] for ref in props.get("m_GroupNodes", [])
                ]
            asset_keys[asset] = key
            nodes[key] = {
                "key": key,
                "name": label,
                "kind": node_kind,
                "category": category,
                "tier": TIERS.get(folder),  # None for the Groups folders
                "cost": int(props.get("m_IntelPointsCost", 0)),
                "members": [],
            }
    for key, assets in group_members.items():
        members = [asset_keys[a] for a in assets if a in asset_keys]
        nodes[key]["members"] = members
        tiers = [nodes[m]["tier"] for m in members if nodes[m]["tier"] is not None]
        nodes[key]["tier"] = max(tiers) if tiers else 0
    for node in nodes.values():
        node["tier"] = 0 if node["tier"] is None else node["tier"]
    return sorted(nodes.values(), key=lambda n: (n["tier"], n["category"], n["name"].casefold()))


def write_research_catalog(nodes: list[dict[str, Any]], destination: Path | str) -> None:
    payload = {"format_version": RESEARCH_CATALOG_FORMAT_VERSION, "nodes": nodes}
    Path(destination).write_text(json.dumps(payload, indent=1), encoding="utf-8")


def load_research_catalog(path: Path | str | None = None) -> tuple[ResearchNode, ...]:
    default = files("dune_save_editor.data") / "research_catalog.json"
    payload = json.loads(Path(path or str(default)).read_text(encoding="utf-8"))
    if payload.get("format_version") != RESEARCH_CATALOG_FORMAT_VERSION:
        raise ValueError("Unsupported research catalog format")
    return tuple(
        ResearchNode(**{**record, "members": tuple(record["members"])})
        for record in payload["nodes"]
    )


def load_blueprint_catalog(path: Path | str | None = None) -> BlueprintCatalog:
    """Load bundled Unique and Augmentation blueprint recipe IDs."""
    default = files("dune_save_editor.data") / "blueprint_catalog.json"
    payload = json.loads(Path(path or str(default)).read_text(encoding="utf-8"))
    if payload.get("format_version") != BLUEPRINT_CATALOG_FORMAT_VERSION:
        raise ValueError("Unsupported blueprint catalog format")
    return BlueprintCatalog(
        uniques=tuple(str(entry) for entry in payload["uniques"]),
        unique_groups=tuple(str(entry) for entry in payload.get("unique_groups", ())),
        augmentations=tuple(str(entry) for entry in payload["augmentations"]),
    )
