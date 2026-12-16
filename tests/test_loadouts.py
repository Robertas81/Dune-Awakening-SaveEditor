import json

import pytest
from test_save_file import make_save

from dune_save_editor.app import grade_matches
from dune_save_editor.loadouts import (
    augment_catalog_from_fmodel,
    augment_fits,
    delete_inventory_preset,
    delete_preset,
    list_backups,
    load_augment_catalog,
    load_inventory_presets,
    load_presets,
    restore_backup,
    save_inventory_preset,
    save_preset,
    serialize_inventory_preset_items,
)
from dune_save_editor.save_file import DuneSave, InventoryItem, StatError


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


def test_list_backups_sorts_newest_first_by_mtime(tmp_path):
    import os

    source = tmp_path / "game.db"
    backup_dir = tmp_path / "Save Editor Backups"
    backup_dir.mkdir()
    older_prerestore = backup_dir / "game.db.backup-prerestore-100"
    newer_timestamped = backup_dir / "game.db.backup-20261215-160000-000000"
    older_prerestore.write_bytes(b"old")
    newer_timestamped.write_bytes(b"new")
    os.utime(older_prerestore, (1000, 1000))
    os.utime(newer_timestamped, (2000, 2000))

    assert list_backups(source) == [newer_timestamped, older_prerestore]


def test_restore_backup_also_restores_matching_solo_metadata(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    solo_dir = tmp_path / "SOLO"
    solo_dir.mkdir()
    char_data = solo_dir / "CharacterData.json"
    level_file = solo_dir / "Level.json"
    char_data.write_text(
        json.dumps({"Version": 12, "CharacterName": "OldName"}), encoding="utf-8"
    )
    level_file.write_text("7", encoding="utf-8")

    save = DuneSave.open(source)
    save._db.executescript(
        """
        CREATE TABLE actor_fgl_entities (
            actor_id INTEGER NOT NULL, entity_id INTEGER NOT NULL,
            slot_name TEXT NOT NULL, PRIMARY KEY (actor_id, entity_id)
        ) STRICT;
        CREATE TABLE fgl_entities (
            entity_id INTEGER PRIMARY KEY, components BLOB NOT NULL
        ) STRICT;
        INSERT INTO actor_fgl_entities VALUES (11, 4140933718472671551, 'DuneCharacter');
        """
    )
    save._db.execute(
        "INSERT INTO fgl_entities VALUES (4140933718472671551, jsonb(?))",
        (
            json.dumps(
                {
                    "FLevelComponent": [
                        0,
                        {
                            "TotalXPEarned": 2464,
                            "TotalSkillPoints": 6,
                            "UnspentSkillPoints": 5,
                            "KeystoneBonusSkillPoints": 0,
                        },
                    ]
                }
            ),
        ),
    )
    save.rename_player(1, "NewName")
    save.update_character_progression(
        1,
        total_xp_earned=500_000,
        total_skill_points=199,
        unspent_skill_points=198,
        keystone_bonus_skill_points=0,
    )
    backup = save.save()
    save.close()
    assert backup is not None
    assert json.loads(char_data.read_text(encoding="utf-8"))["CharacterName"] == "NewName"
    assert level_file.read_text(encoding="utf-8") == "200"

    safety = restore_backup(backup, source)
    assert safety is not None and safety.exists()
    assert json.loads(char_data.read_text(encoding="utf-8"))["CharacterName"] == "OldName"
    assert level_file.read_text(encoding="utf-8") == "7"
    assert list((tmp_path / "Save Editor Backups").glob("CharacterData.json.backup-prerestore-*"))
    assert list((tmp_path / "Save Editor Backups").glob("Level.json.backup-prerestore-*"))
    reopened = DuneSave.open(source)
    assert reopened.players()[0].character_name == "Test Character"
    reopened.close()


def test_inventory_presets_save_load_delete_and_preserve_mods_and_fill(tmp_path):
    presets_file = tmp_path / "inv_presets.json"
    damaged_modded_gun = InventoryItem(
        1,
        0,
        "B1C6_Unique_HarkAr2",
        1,
        5,
        json.dumps(
            {
                "FItemStackAndDurabilityStats": [
                    [],
                    {"CurrentDurability": 42.5, "DecayedMaxDurability": 250.0},
                ],
                "FAugmentedItemStats": [
                    [],
                    {
                        "AppliedAugments": [{"Name": "T6_Augment_Acuracy1"}],
                        "AppliedAugmentQualities": [5],
                        "AppliedAugmentRollData": [
                            {"StatRolls": [1.0], "AppliedEffectIndices": []}
                        ],
                    },
                ],
            }
        ),
    )
    filled_water = InventoryItem(
        2,
        1,
        "Literjon_T6",
        1,
        0,
        json.dumps(
            {
                "FItemStackAndDurabilityStats": [[], {}],
                "FFillableItemStats": [[], {"CurrentAmount": 20000.0, "FillableType": "Water"}],
            }
        ),
    )

    entries = serialize_inventory_preset_items([damaged_modded_gun, filled_water])
    assert len(entries) == 2
    gun_stats = json.loads(entries[0]["stats"])
    assert gun_stats["FItemStackAndDurabilityStats"][1]["CurrentDurability"] == 250.0
    assert gun_stats["FAugmentedItemStats"][1]["AppliedAugments"] == [
        {"Name": "T6_Augment_Acuracy1"}
    ]
    water_stats = json.loads(entries[1]["stats"])
    assert water_stats["FFillableItemStats"][1]["CurrentAmount"] == 20000.0

    with pytest.raises(ValueError, match="Preset name"):
        save_inventory_preset("   ", entries, presets_file)
    with pytest.raises(ValueError, match="At least one item"):
        save_inventory_preset("Empty", [], presets_file)

    assert save_inventory_preset("  Scout Kit  ", entries, presets_file) == "Scout Kit"
    loaded = load_inventory_presets(presets_file)
    assert list(loaded) == ["Scout Kit"]
    assert loaded["Scout Kit"][0]["quality_level"] == 5

    # Overwrite & delete
    save_inventory_preset("Scout Kit", entries[:1], presets_file)
    assert len(load_inventory_presets(presets_file)["Scout Kit"]) == 1
    assert delete_inventory_preset("Scout Kit", presets_file) is True
    assert delete_inventory_preset("Scout Kit", presets_file) is False
    assert load_inventory_presets(presets_file) == {}


def test_inventory_preset_round_trip_adds_combo_to_save(tmp_path):
    source = tmp_path / "game.db"
    output = tmp_path / "preset_applied.db"
    presets_file = tmp_path / "inv_presets.json"
    make_save(source)

    save = DuneSave.open(source)
    save._db.execute("UPDATE inventories SET max_item_count = 20 WHERE id = 20")
    combo_records = [
        InventoryItem(
            10,
            0,
            "OrnithopterLightChassis_6",
            1,
            5,
            '{"FItemStackAndDurabilityStats":[[],{}]}',
        ),
        InventoryItem(
            11,
            1,
            "B1C6_Unique_HarkAr2",
            1,
            5,
            json.dumps(
                {
                    "FItemStackAndDurabilityStats": [
                        [],
                        {"CurrentDurability": 120.0, "DecayedMaxDurability": 200.0},
                    ],
                    "FAugmentedItemStats": [
                        [],
                        {
                            "AppliedAugments": [{"Name": "T6_Augment_Acuracy1"}],
                            "AppliedAugmentQualities": [5],
                            "AppliedAugmentRollData": [
                                {"StatRolls": [1.0], "AppliedEffectIndices": []}
                            ],
                        },
                    ],
                }
            ),
        ),
        InventoryItem(
            12,
            2,
            "Literjon_T6",
            1,
            0,
            '{"FItemStackAndDurabilityStats":[[],{}],'
            '"FFillableItemStats":[[],{"CurrentAmount":20000.0,"FillableType":"Water"}]}',
        ),
    ]
    save_inventory_preset(
        "Thopter + Rifle + Water",
        serialize_inventory_preset_items(combo_records),
        presets_file,
    )

    loaded_entries = load_inventory_presets(presets_file)["Thopter + Rifle + Water"]
    for entry in loaded_entries:
        save.add_item(
            20,
            entry["template_id"],
            entry["stack_size"],
            entry["stats"],
            quality_level=entry["quality_level"],
        )
    save.save(output)
    save.close()

    reopened = DuneSave.open(output)
    by_tpl = {item.template_id: item for item in reopened.inventory_items(20)}
    assert by_tpl["OrnithopterLightChassis_6"].quality_level == 5
    gun = by_tpl["B1C6_Unique_HarkAr2"]
    assert gun.quality_level == 5
    assert gun.durability == 200.0
    assert reopened.item_augments(gun.item_id) == [("T6_Augment_Acuracy1", 5)]
    water = by_tpl["Literjon_T6"]
    assert water.fillable_amount == 20000.0
    assert water.fillable_type == "Water"
    reopened.close()
