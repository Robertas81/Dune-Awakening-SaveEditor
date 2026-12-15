from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

QUEST_CATALOG_FORMAT_VERSION = 1
QUEST_PREFIXES = ("DA_MQ_", "DA_SQ_", "DA_FQ_", "DA_DLC_", "DA_LDR_")


@dataclass(frozen=True, slots=True)
class QuestRewardItem:
    template_id: str
    display_name: str
    quantity: int
    quality_level: int


@dataclass(frozen=True, slots=True)
class QuestNode:
    node_id: str
    card_id: str
    card_name: str
    category: str
    reset_group: int
    name: str
    description: str
    parent_id: str | None
    child_ids: tuple[str, ...]
    next_ids: tuple[str, ...]
    xp_reward: str
    specialization_rewards: tuple[str, ...]
    item_rewards: tuple[QuestRewardItem, ...]
    unlock_rewards: tuple[str, ...]
    currency_rewards: tuple[str, ...] = ()
    # Follow-ups that also need other conditions (And-groups, contracts, map/faction checks).
    conditional_next_ids: tuple[str, ...] = ()

    @property
    def depth(self) -> int:
        return self.node_id.count(".")

    @property
    def reward_summary(self) -> str:
        rewards: list[str] = []
        if self.xp_reward:
            rewards.append(self.xp_reward)
        rewards.extend(self.currency_rewards)
        rewards.extend(self.specialization_rewards)
        rewards.extend(
            f"{item.quantity}× {item.display_name}"
            + (f" Grade {item.quality_level}" if item.quality_level else "")
            for item in self.item_rewards
        )
        rewards.extend(self.unlock_rewards)
        return "; ".join(rewards) if rewards else "None defined"


def quest_completion_plan(
    quest: QuestNode, completed_node_ids: Iterable[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return the exact selected node and its immediate verified successors.

    Parent nodes are never completed directly: in real saves a parent is complete only when
    all of its children are, and forcing one finishes the whole questline in game.
    """

    if quest.child_ids:
        return (), ()
    completed = set(completed_node_ids)
    complete_ids = () if quest.node_id in completed else (quest.node_id,)
    reveal_ids = tuple(node_id for node_id in quest.next_ids if node_id not in completed)
    return complete_ids, reveal_ids


def all_quests_completion_plan(
    quests: Iterable[QuestNode],
    completed_node_ids: Iterable[str],
) -> dict[int, tuple[tuple[str, ...], tuple[str, ...]]]:
    """Return ``{reset_group: (complete_ids, reveal_ids)}`` for every unfinished leaf quest.

    Parent nodes are never completed directly, matching ``quest_completion_plan``.
    Nodes already completed or being completed in this batch are excluded from ``reveal_ids``.
    """

    quest_list = tuple(quests)
    already_completed = set(completed_node_ids)
    pending_leaves = [
        quest
        for quest in quest_list
        if not quest.child_ids and quest.node_id not in already_completed
    ]
    if not pending_leaves:
        return {}

    will_be_completed = already_completed | {quest.node_id for quest in pending_leaves}
    complete_by_group: dict[int, list[str]] = defaultdict(list)
    reveal_by_group: dict[int, list[str]] = defaultdict(list)
    for quest in pending_leaves:
        complete_by_group[quest.reset_group].append(quest.node_id)
        for next_id in quest.next_ids:
            if next_id not in will_be_completed:
                reveal_by_group[quest.reset_group].append(next_id)

    return {
        group: (
            tuple(dict.fromkeys(c_ids)),
            tuple(dict.fromkeys(reveal_by_group.get(group, ()))),
        )
        for group, c_ids in sorted(complete_by_group.items())
    }


def _localized_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        return ""
    for key in ("LocalizedString", "SourceString", "Key"):
        text = value.get(key)
        if isinstance(text, str) and text:
            return text
    return ""


def _object_path(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    path = value.get("ObjectPath")
    return path if isinstance(path, str) else None


def _category_for(path: Path) -> str:
    categories = {
        "MainQuests": "Main Quest",
        "SideQuests": "Side Quest",
        "FactionQuests": "Faction Quest",
        "MTXQuests": "DLC Quest",
        "LandsraadContracts": "Landsraad Contract",
    }
    return next((label for folder, label in categories.items() if folder in path.parts), "Quest")


def _item_name_map(item_catalog: Path | None) -> dict[str, str]:
    if item_catalog is None or not item_catalog.exists():
        return {}
    payload = json.loads(item_catalog.read_text(encoding="utf-8"))
    return {
        str(item["template_id"]).casefold(): str(item.get("display_name") or item["template_id"])
        for item in payload.get("items", [])
        if isinstance(item, dict) and item.get("template_id")
    }


def quest_catalog_from_fmodel(
    source: Path | str, item_catalog: Path | str | None = None
) -> list[QuestNode]:
    """Build a quest catalog from FModel's JourneyCards JSON export."""

    root = Path(source)
    item_names = _item_name_map(Path(item_catalog) if item_catalog else None)
    raw_nodes: dict[str, dict[str, Any]] = {}
    next_ids: dict[str, set[str]] = defaultdict(set)
    conditional_ids: dict[str, set[str]] = defaultdict(set)
    tag_sources: dict[str, set[str]] = defaultdict(set)

    for path in sorted(root.rglob("*.json")):
        if not path.name.startswith(QUEST_PREFIXES):
            continue
        if "Archetype" in path.stem:
            continue
        exports = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(exports, list):
            continue
        package = next(
            (
                export.get("Package")
                for export in exports
                if export.get("Type") == "JourneyStoryData"
                and isinstance(export.get("Package"), str)
            ),
            None,
        )
        if not package:
            continue
        # FModel references use the export index appended to the package path.
        objects = {f"{package}.{index}": export for index, export in enumerate(exports)}

        story = next(
            (export for export in exports if export.get("Type") == "JourneyStoryData"), None
        )
        if story is None:
            continue
        card_id = str(story.get("Name") or path.stem)
        category = _category_for(path)
        card_props = story.get("Properties", {})
        card_name = _localized_text(card_props.get("m_SectionHeaderText")) or card_id
        nodes_by_path = {
            f"{package}.{index}": export
            for index, export in enumerate(exports)
            if export.get("Type") == "JourneyStoryNode"
        }

        persistent_ids: dict[str, str] = {}

        def persistent_id(
            object_path: str,
            *,
            node_objects: dict[str, dict[str, Any]] = nodes_by_path,
            cache: dict[str, str] = persistent_ids,
            root_id: str = card_id,
        ) -> str:
            if object_path in cache:
                return cache[object_path]
            export = node_objects[object_path]
            props = export.get("Properties", {})
            parent_path = _object_path(props.get("m_ParentNode"))
            if not parent_path or parent_path not in node_objects:
                result = root_id
            else:
                unique_name = str(props.get("m_UniqueName") or export.get("Name") or "Unnamed")
                result = f"{persistent_id(parent_path)}.{unique_name}"
            cache[object_path] = result
            return result

        path_to_id = {object_path: persistent_id(object_path) for object_path in nodes_by_path}

        def condition_refs(
            value: Any,
            *,
            object_map: dict[str, dict[str, Any]] = objects,
        ) -> tuple[set[str], set[str]]:
            """Return (sources that alone satisfy the condition, every source it mentions).

            Sources are node ids, or ``tag:<name>`` for gameplay-tag conditions.
            """

            ref = _object_path(value)
            target = object_map.get(ref) if ref else None
            if target is None:
                return set(), set()
            props = target.get("Properties", {})
            kind = target.get("Type")
            if kind == "JourneyNodeConditionData":
                path = props.get("m_JourneyStoryNodeFullPath")
                source = {path} if isinstance(path, str) and path else set()
                return source, source
            if kind == "GameplayTagCondition":
                tag = props.get("m_RequiredTag", {}).get("TagName")
                source = {f"tag:{tag}"} if tag else set()
                return source, source
            if kind == "CompositeConditionData":
                parts = [condition_refs(child) for child in props.get("m_ChildConditions", [])]
                involved = set().union(*(part[1] for part in parts)) if parts else set()
                # An absent type means And: one finished prerequisite is not enough.
                is_or = props.get("m_CompositeConditionType") == "ECompositeConditionType::Or"
                if is_or or len(parts) == 1:
                    return set().union(*(part[0] for part in parts)) if parts else set(), involved
                return set(), involved
            return set(), set()

        for object_path, export in nodes_by_path.items():
            props = export.get("Properties", {})
            node_id = path_to_id[object_path]
            parent_path = _object_path(props.get("m_ParentNode"))
            parent_id = path_to_id.get(parent_path) if parent_path else None
            child_paths = [
                child_path
                for child in props.get("m_ChildNodes", [])
                if (child_path := _object_path(child)) in path_to_id
            ]
            child_ids = tuple(path_to_id[child_path] for child_path in child_paths)
            gui_path = _object_path(props.get("m_GuiData"))
            gui = objects.get(gui_path, {}) if gui_path else {}
            gui_props = gui.get("Properties", {}) if isinstance(gui, dict) else {}
            internal_name = str(props.get("m_UniqueName") or export.get("Name") or node_id)
            display_name = _localized_text(gui_props.get("m_Name")) or internal_name
            description = _localized_text(gui_props.get("m_Description"))

            xp_tag = props.get("m_XpRewardTag", {})
            xp_name = xp_tag.get("TagName", "") if isinstance(xp_tag, dict) else ""
            xp_reward = str(xp_name).removeprefix("XP.Journey.").removeprefix("Reward.XP.")
            if xp_reward:
                xp_reward = f"{xp_reward.replace('VeryShort', 'Very Short')} journey XP"

            specialization_rewards = tuple(
                f"{int(reward.get('Amount', 0)):,} "
                f"{str(reward.get('SpecializationTrack', '')).split('::')[-1]} XP"
                for reward in props.get("m_SpecializationXPReward", [])
                if isinstance(reward, dict) and reward.get("Amount")
            )
            currency_rewards = [
                f"{int(reward.get('Amount', 0)):,} "
                f"{reward.get('Currency', {}).get('Name', 'currency')}"
                for reward in props.get("m_CurrenciesToAward", [])
                if isinstance(reward, dict)
                and isinstance(reward.get("Currency"), dict)
                and reward.get("Amount")
            ]
            if props.get("m_LandsraadTaskPoints"):
                currency_rewards.append(
                    f"{int(props['m_LandsraadTaskPoints']):,} Landsraad task points"
                )
            item_rewards: list[QuestRewardItem] = []
            for reward in props.get("m_ItemsToAdd", []):
                if not isinstance(reward, dict):
                    continue
                template = reward.get("TemplateId", {})
                template_id = template.get("Name") if isinstance(template, dict) else None
                if not template_id:
                    continue
                item_rewards.append(
                    QuestRewardItem(
                        template_id=str(template_id),
                        display_name=item_names.get(str(template_id).casefold(), str(template_id)),
                        quantity=int(reward.get("Quantity", 1)),
                        quality_level=int(reward.get("QualityLevel", 0)),
                    )
                )
            unlock_rewards = tuple(
                [f"Tag: {tag}" for tag in props.get("m_TagsToAdd", []) if tag]
                + (
                    [f"Lore: {props['m_LoreToUnlock'].get('Name')}"]
                    if isinstance(props.get("m_LoreToUnlock"), dict)
                    and props["m_LoreToUnlock"].get("Name")
                    else []
                )
            )
            raw_nodes[node_id] = {
                "node_id": node_id,
                "card_id": card_id,
                "card_name": card_name,
                "category": category,
                "reset_group": 2 if category == "Landsraad Contract" else 1,
                "name": display_name,
                "description": description,
                "parent_id": parent_id,
                "child_ids": child_ids,
                "xp_reward": xp_reward,
                "specialization_rewards": specialization_rewards,
                "item_rewards": tuple(item_rewards),
                "unlock_rewards": unlock_rewards,
                "currency_rewards": tuple(currency_rewards),
            }
            sufficient, involved = condition_refs(props.get("m_RevealCondition"))
            for source in sufficient:
                next_ids[source].add(node_id)
            for source in involved - sufficient:
                conditional_ids[source].add(node_id)
            for tag in props.get("m_TagsToAdd", []):
                if tag:
                    tag_sources[f"tag:{tag}"].add(node_id)

        for export in nodes_by_path.values():
            props = export.get("Properties", {})
            if not props.get("m_bChildNodesMustBeCompletedInOrder"):
                continue
            ordered = [
                path_to_id[child_path]
                for child in props.get("m_ChildNodes", [])
                if (child_path := _object_path(child)) in path_to_id
            ]
            for current, following in zip(ordered, ordered[1:], strict=False):
                next_ids[current].add(following)

    # A node that adds a tag on completion leads to whatever that tag reveals.
    for tag, sources in tag_sources.items():
        for source in sources:
            next_ids[source].update(next_ids.get(tag, ()))
            conditional_ids[source].update(conditional_ids.get(tag, ()))

    return [
        QuestNode(
            **data,
            next_ids=tuple(sorted(next_ids[node_id])),
            conditional_next_ids=tuple(
                sorted(conditional_ids[node_id] - next_ids[node_id] - {node_id})
            ),
        )
        for node_id, data in sorted(raw_nodes.items(), key=lambda item: item[0].casefold())
    ]


def write_quest_catalog(nodes: list[QuestNode], destination: Path | str) -> None:
    payload = {
        "format_version": QUEST_CATALOG_FORMAT_VERSION,
        "nodes": [asdict(node) for node in nodes],
    }
    Path(destination).write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )


def load_quest_catalog(path: Path | str | None = None) -> tuple[QuestNode, ...]:
    source = (
        Path(path) if path else Path(str(files("dune_save_editor.data") / "quest_catalog.json"))
    )
    payload = json.loads(source.read_text(encoding="utf-8"))
    if payload.get("format_version") != QUEST_CATALOG_FORMAT_VERSION:
        raise ValueError("Unsupported quest catalog format")
    nodes = []
    for record in payload.get("nodes", []):
        record = dict(record)
        record["child_ids"] = tuple(record.get("child_ids", ()))
        record["next_ids"] = tuple(record.get("next_ids", ()))
        record["conditional_next_ids"] = tuple(record.get("conditional_next_ids", ()))
        record["specialization_rewards"] = tuple(record.get("specialization_rewards", ()))
        record["unlock_rewards"] = tuple(record.get("unlock_rewards", ()))
        record["currency_rewards"] = tuple(record.get("currency_rewards", ()))
        record["item_rewards"] = tuple(
            QuestRewardItem(**reward) for reward in record.get("item_rewards", ())
        )
        nodes.append(QuestNode(**record))
    return tuple(nodes)
