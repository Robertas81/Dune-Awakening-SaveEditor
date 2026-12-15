import json

import pytest
from test_save_file import make_save

from dune_save_editor.app import grade_matches
from dune_save_editor.loadouts import (
    augment_catalog_from_fmodel,
    augment_fits,
    delete_preset,
    list_backups,
    load_augment_catalog,
    load_presets,
    restore_backup,
    save_preset,
)
from dune_save_editor.save_file import DuneSave, StatError


def test_bundled_augment_catalog_matches_weapon_tags():
    catalog = load_augment_catalog()
    rifle_tags = ("Items.Holsters.RangedWeapons.Light.Rifle.BattleRifle",)
    assert augment_fits(catalog["T6_Augment_Acuracy1"].tags, rifle_tags)
    assert not augment_fits(catalog["T6_Augment_Armor1"].tags, rifle_tags)
    # a prefix must end at a tag boundary
    assert not augment_fits(("Items.Holsters.Ranged",), rifle_tags)


def test_augment_builder_accepts_current_fmodel_object_exports(tmp_path):
    items = tmp_path / "Items"
    asset = items / "Upgrades" / "Ranged" / "DA_AUGMENT_Test.json"
    asset.parent.mkdir(parents=True)
    (items / "DT_ItemTable_Augments.json").write_text(
        json.dumps(
            {
                "Rows": {
                    "Test": {
                        "AugmentStaticStats": {
                            "AugmentData": {
                                "ObjectName": "AugmentStatsPerQualityDataAsset'DA_AUGMENT_Test'"
                            }
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    asset.write_text(
        json.dumps(
            {
                "Properties": {
                    "ApplicableItems": {
                        "TagDictionary": [{"TagName": "Items.Holsters.RangedWeapons"}]
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    assert augment_catalog_from_fmodel(items) == {
        "Test": {"tags": ["Items.Holsters.RangedWeapons"], "stats": 0}
    }


def test_item_augments_round_trip(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)
    inventory = save.carried_inventories(save.players()[0].row_id)[0]
    item_id = save.inventory_items(inventory.inventory_id)[0].item_id
    assert save.item_augments(item_id) == []

    save.set_item_augments(item_id, [("T6_Augment_Acuracy1", 5, 1)])
    assert save.item_augments(item_id) == [("T6_Augment_Acuracy1", 5)]
    assert save.dirty
    stored = json.loads(save.inventory_items(inventory.inventory_id)[0].stats)
    assert stored["FAugmentedItemStats"][1] == {
        "AppliedAugments": [{"Name": "T6_Augment_Acuracy1"}],
        "AppliedAugmentQualities": [5],
        "AppliedAugmentRollData": [{"StatRolls": [1.0], "AppliedEffectIndices": []}],
    }
    save.close()


def test_presets_save_and_delete(tmp_path):
    path = tmp_path / "presets.json"
    save_preset("Tank", [{"template_id": "A", "grade": 5}], path)
    assert load_presets(path)["Tank"][0]["grade"] == 5
    delete_preset("Tank", path)
    assert load_presets(path) == {}
    with pytest.raises(ValueError):
        save_preset("  ", [], path)


def test_restore_backup_keeps_safety_copy(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)
    inventory = save.carried_inventories(save.players()[0].row_id)[0]
    save.update_stack_size(save.inventory_items(inventory.inventory_id)[0].item_id, 3)
    save.save()
    save.close()
    edited = source.read_bytes()

    (backup,) = list_backups(source)
    safety = restore_backup(backup, source)
    assert safety is not None and safety.exists()
    assert safety.read_bytes() == edited
    assert source.read_bytes() == backup.read_bytes() != edited
    assert any(
        p.read_bytes() == edited
        for p in list_backups(source) + list(backup.parent.glob("*prerestore*"))
    )


def test_grade_matches():
    assert grade_matches("All grades", 3)
    assert grade_matches("Base (0)", 0) and not grade_matches("Base (0)", 5)
    assert grade_matches("5", 5) and not grade_matches("5", 4)


def test_unlock_keystones_and_research(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)
    player = save.players()[0].row_id
    save._db.executescript(
        """
        CREATE TABLE specialization_keystones_map (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE purchased_specialization_keystones (
            player_id INTEGER NOT NULL, keystone_id INTEGER NOT NULL,
            PRIMARY KEY (player_id, keystone_id)
        );
        INSERT INTO specialization_keystones_map VALUES (1, 'A'), (2, 'B');
        """
    )
    assert save.unlock_keystones(player, ["A", "B"]) == 2
    assert save.unlock_keystones(player, ["A"]) == 0
    assert save.purchased_keystones(player) == {"A", "B"}
    with pytest.raises(StatError):
        save.unlock_keystones(player, ["missing"])

    pawn = save._player_actor_ids(player)["pawn"]
    properties = save._actor_documents(pawn)["properties"]
    properties["TechKnowledgePlayerComponent"] = {
        "m_TechKnowledge": {
            "m_TechKnowledgeData": [
                {"ItemKey": "X", "UnlockedState": "NotPurchased", "bIsNewEntry": False}
            ]
        }
    }
    save._db.execute(
        "UPDATE actors SET properties = jsonb(?) WHERE id = ?", (json.dumps(properties), pawn)
    )
    save._db.execute(
        "CREATE TABLE building_progression_learned_building_sets ("
        "character_id INTEGER NOT NULL, learned_building_set TEXT NOT NULL, "
        "PRIMARY KEY (character_id, learned_building_set))"
    )
    assert save.unlock_research(player, ["X", "RCP_Y_Recipe", "BLD_Z_Patent"]) == 4
    assert save.research_states(player)["RCP_Y_Recipe"] == "Purchased"
    recipes = save._actor_documents(pawn)["properties"]["CraftingRecipesLibraryActorComponent"]
    assert [r["BaseRecipeId"]["Name"] for r in recipes["m_KnownItemRecipes"]] == ["Y_Recipe"]
    assert save._db.execute(
        "SELECT learned_building_set FROM building_progression_learned_building_sets"
    ).fetchall() == [("Z_Patent",)]
    assert save.unlock_research(player, ["X", "RCP_Y_Recipe"]) == 0
    save.close()


def test_research_catalog_covers_the_research_tree_only():
    from dune_save_editor.research import TIER_LABELS, load_research_catalog

    nodes = load_research_catalog()
    assert {n.tier for n in nodes} <= set(TIER_LABELS)
    assert {n.kind for n in nodes} == {"Schematic", "Building", "Set"}
    assert all(m for n in nodes if n.kind == "Set" for m in n.members)
    # names come from the game's localization, not from humanized IDs
    assert not [n.name for n in nodes if "_" in n.name]


def test_character_overview_skips_tables_the_save_lacks(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)
    overview = save.character_overview(save.players()[0].row_id)
    assert overview["Character name"] == "Test Character"
    assert "Map markers" not in overview  # the synthetic save has no such table
    save.close()


def test_set_item_augments_preserves_unknown_roll_data(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)
    inventory = save.carried_inventories(save.players()[0].row_id)[0]
    item_id = save.inventory_items(inventory.inventory_id)[0].item_id
    stats = json.dumps(
        {
            "FItemStackAndDurabilityStats": [[], {}],
            "FAugmentedItemStats": [
                [],
                {
                    "AppliedAugments": [{"Name": "UnknownMod"}],
                    "AppliedAugmentQualities": [2],
                    "AppliedAugmentRollData": [
                        {"StatRolls": [0.42, 0.77], "AppliedEffectIndices": [1]}
                    ],
                },
            ],
        }
    )
    save._db.execute("UPDATE items SET stats = ? WHERE id = ?", (stats, item_id))

    save.set_item_augments(
        item_id,
        [("UnknownMod", 3, None), ("T6_Augment_Acuracy1", 5, 1)],
    )
    stored = json.loads(save.inventory_items(inventory.inventory_id)[0].stats)
    assert stored["FAugmentedItemStats"][1]["AppliedAugmentRollData"] == [
        {"StatRolls": [0.42, 0.77], "AppliedEffectIndices": [1]},
        {"StatRolls": [1.0], "AppliedEffectIndices": []},
    ]
    save.close()


def test_optional_keystone_and_building_tables_degrade_gracefully(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)
    player = save.players()[0].row_id

    assert save.purchased_keystones(player) == set()
    with pytest.raises(StatError, match="specialization perk tables"):
        save.unlock_keystones(player, ["A"])

    pawn = save._player_actor_ids(player)["pawn"]
    properties = save._actor_documents(pawn)["properties"]
    properties["TechKnowledgePlayerComponent"] = {
        "m_TechKnowledge": {"m_TechKnowledgeData": []}
    }
    save._db.execute(
        "UPDATE actors SET properties = jsonb(?) WHERE id = ?",
        (json.dumps(properties), pawn),
    )

    assert save.unlock_research(player, ["BLD_Z_Patent"]) == 1
    assert save.dirty
    save.dirty = False
    assert save.unlock_research(player, ["BLD_Z_Patent"]) == 0
    assert not save.dirty
    save.close()
