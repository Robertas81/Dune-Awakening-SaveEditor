import json

from test_save_file import make_save

from dune_save_editor.quests import (
    all_quests_completion_plan,
    load_quest_catalog,
    quest_catalog_from_fmodel,
    quest_completion_plan,
    write_quest_catalog,
)
from dune_save_editor.save_file import DuneSave


def ref(path):
    return {"ObjectPath": path}


def test_quest_catalog_extracts_tree_rewards_and_follow_ups(tmp_path):
    package = "/Game/Dune/Systems/MnemonicRecall/Data/JourneyCards/MainQuests/DA_MQ_Test"
    exports = [
        {
            "Type": "JourneyStoryData",
            "Name": "DA_MQ_Test",
            "Package": package,
            "Properties": {"m_SectionHeaderText": {"LocalizedString": "Test Journey"}},
        },
        {
            "Type": "JourneyStoryNode",
            "Name": "RootNode",
            "Properties": {
                "m_GuiData": ref(f"{package}.4"),
                "m_ChildNodes": [ref(f"{package}.2"), ref(f"{package}.3")],
                "m_bChildNodesMustBeCompletedInOrder": True,
            },
        },
        {
            "Type": "JourneyStoryNode",
            "Name": "First",
            "Properties": {
                "m_UniqueName": "First",
                "m_ParentNode": ref(f"{package}.1"),
                "m_GuiData": ref(f"{package}.5"),
                "m_XpRewardTag": {"TagName": "XP.Journey.Short"},
                "m_ItemsToAdd": [
                    {
                        "TemplateId": {"Name": "RewardKnife"},
                        "Quantity": 2,
                        "QualityLevel": 3,
                    }
                ],
            },
        },
        {
            "Type": "JourneyStoryNode",
            "Name": "Second",
            "Properties": {
                "m_UniqueName": "Second",
                "m_ParentNode": ref(f"{package}.1"),
                "m_GuiData": ref(f"{package}.6"),
                "m_RevealCondition": ref(f"{package}.7"),
            },
        },
        {
            "Type": "JourneyStoryNodeGuiData",
            "Name": "RootGui",
            "Properties": {"m_Name": {"LocalizedString": "Root Quest"}},
        },
        {
            "Type": "JourneyStoryNodeGuiData",
            "Name": "FirstGui",
            "Properties": {
                "m_Name": {"LocalizedString": "Find the knife"},
                "m_Description": {"LocalizedString": "Recover it."},
            },
        },
        {
            "Type": "JourneyStoryNodeGuiData",
            "Name": "SecondGui",
            "Properties": {"m_Name": {"LocalizedString": "Return home"}},
        },
        {
            "Type": "JourneyNodeConditionData",
            "Name": "FirstComplete",
            "Properties": {"m_JourneyStoryNodeFullPath": "DA_MQ_Test.First"},
        },
    ]
    source = tmp_path / "MainQuests"
    source.mkdir()
    (source / "DA_MQ_Test.json").write_text(json.dumps(exports), encoding="utf-8")
    item_catalog = tmp_path / "items.json"
    item_catalog.write_text(
        json.dumps({"items": [{"template_id": "RewardKnife", "display_name": "Maker's Knife"}]}),
        encoding="utf-8",
    )

    nodes = quest_catalog_from_fmodel(tmp_path, item_catalog)
    by_id = {node.node_id: node for node in nodes}

    assert len(nodes) == 3
    assert by_id["DA_MQ_Test"].name == "Root Quest"
    assert by_id["DA_MQ_Test"].child_ids == (
        "DA_MQ_Test.First",
        "DA_MQ_Test.Second",
    )
    first = by_id["DA_MQ_Test.First"]
    assert first.description == "Recover it."
    assert first.next_ids == ("DA_MQ_Test.Second",)
    assert first.item_rewards[0].display_name == "Maker's Knife"
    assert "2× Maker's Knife Grade 3" in first.reward_summary
    assert "Short journey XP" in first.reward_summary

    complete_ids, reveal_ids = quest_completion_plan(first, set())
    assert complete_ids == ("DA_MQ_Test.First",)
    assert reveal_ids == ("DA_MQ_Test.Second",)

    assert quest_completion_plan(by_id["DA_MQ_Test"], set()) == ((), ())

    assert quest_completion_plan(first, {"DA_MQ_Test.First"})[0] == ()


def test_quest_catalog_round_trip(tmp_path):
    bundled = load_quest_catalog()
    destination = tmp_path / "quests.json"

    write_quest_catalog(list(bundled[:3]), destination)

    assert load_quest_catalog(destination) == bundled[:3]


def test_follow_ups_split_sufficient_from_conditional_and_follow_tags(tmp_path):
    package = "/Game/Dune/Systems/MnemonicRecall/Data/JourneyCards/SideQuests/DA_SQ_Chain"

    def ref(index):
        return {"ObjectPath": f"{package}.{index}"}

    def node(name, parent=None, **props):
        body = {"m_UniqueName": name, **props}
        if parent is not None:
            body["m_ParentNode"] = ref(parent)
        return {"Type": "JourneyStoryNode", "Name": name, "Properties": body}

    def node_condition(path):
        return {
            "Type": "JourneyNodeConditionData",
            "Properties": {"m_JourneyStoryNodeFullPath": path},
        }

    exports = [
        {"Type": "JourneyStoryData", "Name": "DA_SQ_Chain", "Package": package, "Properties": {}},
        node("Root", m_ChildNodes=[ref(i) for i in range(2, 7)]),
        node("A", 1, m_TagsToAdd=["Flag.Done"]),
        node("B", 1),
        node("NeedsBoth", 1, m_RevealCondition=ref(7)),
        node("NeedsEither", 1, m_RevealCondition=ref(10)),
        node("NeedsTag", 1, m_RevealCondition=ref(13)),
        {
            "Type": "CompositeConditionData",
            "Properties": {"m_ChildConditions": [ref(8), ref(9)]},
        },
        node_condition("DA_SQ_Chain.A"),
        node_condition("DA_SQ_Chain.B"),
        {
            "Type": "CompositeConditionData",
            "Properties": {
                "m_CompositeConditionType": "ECompositeConditionType::Or",
                "m_ChildConditions": [ref(11), ref(12)],
            },
        },
        node_condition("DA_SQ_Chain.A"),
        node_condition("DA_SQ_Chain.B"),
        {
            "Type": "GameplayTagCondition",
            "Properties": {"m_RequiredTag": {"TagName": "Flag.Done"}},
        },
    ]
    source = tmp_path / "SideQuests"
    source.mkdir()
    (source / "DA_SQ_Chain.json").write_text(json.dumps(exports), encoding="utf-8")

    by_id = {node.node_id: node for node in quest_catalog_from_fmodel(tmp_path)}

    assert by_id["DA_SQ_Chain.A"].next_ids == (
        "DA_SQ_Chain.NeedsEither",
        "DA_SQ_Chain.NeedsTag",
    )
    assert by_id["DA_SQ_Chain.A"].conditional_next_ids == ("DA_SQ_Chain.NeedsBoth",)
    assert by_id["DA_SQ_Chain.B"].next_ids == ("DA_SQ_Chain.NeedsEither",)


def test_all_quests_completion_plan_groups_leaves_and_applies_bundled_catalog(tmp_path):
    bundled = load_quest_catalog()
    by_id = {node.node_id: node for node in bundled}

    plan = all_quests_completion_plan(bundled, set())
    assert plan
    assert set(plan) <= {1, 2}
    all_complete = [node_id for complete_ids, _ in plan.values() for node_id in complete_ids]
    assert all(not by_id[node_id].child_ids for node_id in all_complete)
    assert not any(by_id[node_id].child_ids for node_id in all_complete)
    assert len(all_complete) == sum(1 for node in bundled if not node.child_ids)

    source = tmp_path / "game.db"
    output = tmp_path / "edited.db"
    make_save(source)
    save = DuneSave.open(source)
    for reset_group, (complete_ids, reveal_ids) in plan.items():
        save.complete_journey_nodes(1, complete_ids, reveal_ids, reset_group=reset_group)
    assert save.dirty
    save.save(output)
    save.close()

    reopened = DuneSave.open(output)
    completed_after = {
        node_id for node_id, state in reopened.journey_states(1).items() if state.completed
    }
    assert all_quests_completion_plan(bundled, completed_after) == {}
    reopened.close()
