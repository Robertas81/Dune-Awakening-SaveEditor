import hashlib
import json
import sqlite3

import pytest

from dune_save_editor.research import load_blueprint_catalog, load_research_catalog
from dune_save_editor.save_file import (
    MAX_BLUEPRINT_USES,
    MAX_WATER_STORAGE_AMOUNT,
    DuneSave,
    InventoryError,
    SaveChangedError,
    SaveFormatError,
    StatError,
    pack_save,
    unpack_save,
)


def make_save(path):
    db = sqlite3.connect(":memory:")
    db.executescript(
        """
        CREATE TABLE player_state (
            id INTEGER PRIMARY KEY, character_name TEXT NOT NULL,
            player_controller_id INTEGER, player_pawn_id INTEGER,
            last_login_time INTEGER
        ) STRICT;
        CREATE TABLE actors (
            id INTEGER PRIMARY KEY, class TEXT, properties BLOB, gas_attributes BLOB
        ) STRICT;
        CREATE TABLE vehicles (id INTEGER PRIMARY KEY) STRICT;
        CREATE TABLE permission_actor (
            actor_id INTEGER PRIMARY KEY, actor_name TEXT
        ) STRICT;
        CREATE TABLE permission_actor_rank (
            permission_actor_id INTEGER NOT NULL, player_id INTEGER NOT NULL,
            rank INTEGER NOT NULL,
            PRIMARY KEY (permission_actor_id, player_id)
        ) STRICT;
        CREATE TABLE inventories (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER,
            item_id INTEGER, vehicle_module_id INTEGER, inventory_type INTEGER,
            max_item_count INTEGER, max_item_volume REAL
        ) STRICT;
        CREATE TABLE items (
            id INTEGER UNIQUE NOT NULL PRIMARY KEY AUTOINCREMENT,
            inventory_id INTEGER REFERENCES inventories(id) ON DELETE CASCADE,
            stack_size INTEGER NOT NULL CHECK (stack_size > 0),
            position_index INTEGER NOT NULL CHECK (position_index >= 0),
            template_id TEXT NOT NULL, is_new INTEGER DEFAULT 0,
            acquisition_time INTEGER NOT NULL DEFAULT 0, stats TEXT NOT NULL,
            quality_level INTEGER NOT NULL DEFAULT 0, volume_override REAL
        ) STRICT;
        CREATE TABLE items_id_sequencer (next_id INTEGER NOT NULL DEFAULT 1) STRICT;
        CREATE TABLE specialization_tracks (
            player_id INTEGER NOT NULL, track_type INTEGER NOT NULL,
            xp_amount INTEGER NOT NULL, level REAL NOT NULL,
            PRIMARY KEY (player_id, track_type)
        ) STRICT;
        CREATE TABLE factions (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL
        ) STRICT;
        CREATE TABLE player_faction_reputation (
            actor_id INTEGER NOT NULL, faction_id INTEGER NOT NULL,
            reputation_amount INTEGER NOT NULL,
            PRIMARY KEY (actor_id, faction_id)
        ) STRICT;
        CREATE TABLE journey_story_node (
            character_id INTEGER NOT NULL, story_node_id TEXT NOT NULL,
            override_reward_block INTEGER NOT NULL DEFAULT 0,
            complete_condition_state BLOB, reveal_condition_state BLOB,
            has_pending_reward INTEGER NOT NULL DEFAULT 0,
            metadata_state BLOB, reset_group INTEGER NOT NULL DEFAULT 0,
            fail_condition_state BLOB,
            PRIMARY KEY (character_id, story_node_id)
        ) STRICT;
        INSERT INTO player_state VALUES (1, 'Test Character', 10, 11, 1);
        INSERT INTO factions VALUES (1, 'Atreides'), (2, 'Harkonnen'), (3, 'None'),
            (4, 'Smuggler');
        INSERT INTO inventories (id, actor_id, inventory_type, max_item_count)
            VALUES (20, 11, 0, 3);
        INSERT INTO vehicles VALUES (30), (31);
        INSERT INTO permission_actor VALUES
            (30, '##BuggyChoam'), (31, '##CarrierOrnithopter');
        INSERT INTO permission_actor_rank VALUES (30, 10, 2), (31, 10, 2);
        INSERT INTO inventories
            (id, actor_id, inventory_type, max_item_count, max_item_volume)
            VALUES (21, 30, 0, 2, 500.0), (22, 31, 0, 10, 500.0);
        INSERT INTO items_id_sequencer VALUES (1000);
        INSERT INTO items (
            id, inventory_id, stack_size, position_index, template_id, stats, quality_level
        ) VALUES (900, 20, 2, 0, 'ExistingItem',
            '{"FItemStackAndDurabilityStats":[[],{
                "CurrentDurability":75.0,"DecayedMaxDurability":100.0}]}', 0);
        """
    )
    pawn_properties = """{
        "BP_DunePlayerCharacter_C": {
            "m_EyesOfIbadValue": 0.5,
            "m_bEyesOfIbadVisible": false,
            "m_bHeatstroke": false
        },
        "DamageableActorComponent": {
            "m_CurrentMaxHealth": 100.0,
            "m_TotalMaxHealth": 100.0
        },
        "TechKnowledgePlayerComponent": {"m_TechKnowledgePoints": 3}
    }"""
    gas_attributes = """{
        "DuneHydrationAttributeSet": {
            "ClothingCapturedWater": {"BaseValue": 1.0, "CurrentValue": 1.0},
            "CurrentHydration": {"BaseValue": 50.0, "CurrentValue": 50.0},
            "DehydrationPenalty": {"BaseValue": 0.0, "CurrentValue": 0.0},
            "HeatExhaustion": {"BaseValue": 0.0, "CurrentValue": 0.0}
        },
        "DuneSpiceAddictionAttributeSet": {
            "CurrentSpice": {"BaseValue": 2.0, "CurrentValue": 2.0},
            "SpiceAddictionLevel": {"BaseValue": 0.0, "CurrentValue": 0.0},
            "SpiceExposure": {"BaseValue": 4.0, "CurrentValue": 4.0},
            "SpiceTolerance": {"BaseValue": 5.0, "CurrentValue": 5.0}
        }
    }"""
    controller_properties = """{
        "BP_JourneyComponent_C": {"CurrentSpiceExposureThresholdLevel": 1},
        "FactionPlayerComponent": {
            "m_FactionDataArray": [{
                "Faction": {"Name": "Atreides"},
                "ReputationAmount": 101,
                "timestamp": 1.0
            }]
        }
    }"""
    db.execute(
        "INSERT INTO actors (id, class, properties, gas_attributes) "
        "VALUES (11, 'BP_DunePlayerCharacter_C', jsonb(?), jsonb(?))",
        (pawn_properties, gas_attributes),
    )
    db.execute(
        "INSERT INTO actors (id, class, properties, gas_attributes) "
        "VALUES (10, 'BP_DunePlayerController_C', jsonb(?), jsonb('{}'))",
        (controller_properties,),
    )
    db.execute("INSERT INTO player_faction_reputation VALUES (10, 1, 101)")
    db.executemany(
        """
        INSERT INTO journey_story_node VALUES
        (?, ?, 0, jsonb('{}'), jsonb('true'), 0, jsonb('{}'), 1, jsonb('{}'))
        """,
        ((1, "DA_MQ_Test"), (1, "DA_MQ_Test.First")),
    )
    db.execute(
        "INSERT INTO actors (id, class, properties, gas_attributes) "
        "VALUES (30, '/Game/Vehicles/BP_Buggy_CHOAM_C', jsonb('{}'), jsonb('{}')), "
        "(31, '/Game/Vehicles/BP_OrnithopterTransport_C', jsonb('{}'), jsonb('{}'))"
    )
    path.write_bytes(pack_save(db.serialize()))
    db.close()


def test_unpack_rejects_invalid_wrapper():
    with pytest.raises(SaveFormatError):
        unpack_save(b"not a save")


def test_add_edit_remove_and_round_trip(tmp_path):
    source = tmp_path / "game.db"
    output = tmp_path / "edited.db"
    make_save(source)
    save = DuneSave.open(source)
    player = save.players()[0]
    inventory = save.carried_inventories(player.row_id)[0]

    new_id = save.add_item(
        inventory.inventory_id,
        "NewItem",
        3,
        '{"FItemStackAndDurabilityStats":[[],{}]}',
        quality_level=5,
    )
    save.update_stack_size(new_id, 2)
    save.remove_item(900)
    assert save.dirty
    assert save.save(output) is None
    save.close()

    reopened = DuneSave.open(output)
    rows = reopened.inventory_items(inventory.inventory_id)
    assert [(row.template_id, row.stack_size, row.position_index) for row in rows] == [
        ("NewItem", 2, 1)
    ]
    assert rows[0].quality_level == 5
    reopened.close()


def test_owned_vehicle_inventory_is_editable_and_carrier_is_hidden(tmp_path):
    source = tmp_path / "game.db"
    output = tmp_path / "edited.db"
    make_save(source)
    save = DuneSave.open(source)

    inventories = save.vehicle_inventories(1)
    assert len(inventories) == 1
    assert inventories[0].owner_kind == "Buggy"
    assert inventories[0].owner_id == 30
    assert inventories[0].max_item_count == 2
    new_id = save.add_item(
        inventories[0].inventory_id,
        "VehicleCargo",
        4,
        '{"FItemStackAndDurabilityStats":[[],{}]}',
    )
    assert save.save(output) is None
    save.close()

    reopened = DuneSave.open(output)
    assert [(item.item_id, item.template_id) for item in reopened.inventory_items(21)] == [
        (new_id, "VehicleCargo")
    ]
    reopened.close()


def test_edit_item_durability_and_round_trip(tmp_path):
    source = tmp_path / "game.db"
    output = tmp_path / "edited.db"
    make_save(source)
    save = DuneSave.open(source)

    item = save.inventory_items(20)[0]
    assert item.durability == 75.0
    assert item.stored_max_durability == 100.0
    with pytest.raises(InventoryError):
        save.update_item_durability(item.item_id, 101.0, 100.0)
    save.update_item_durability(item.item_id, 62.5, 100.0)
    assert save.save(output) is None
    save.close()

    reopened = DuneSave.open(output)
    edited = reopened.inventory_items(20)[0]
    assert edited.durability == 62.5
    assert edited.stored_max_durability == 100.0
    reopened.close()


def test_complete_journey_nodes_and_reveal_follow_up(tmp_path):
    source = tmp_path / "game.db"
    output = tmp_path / "edited.db"
    make_save(source)
    save = DuneSave.open(source)

    initial = save.journey_states(1)
    assert initial["DA_MQ_Test.First"].revealed
    assert not initial["DA_MQ_Test.First"].completed

    assert save.complete_journey_nodes(1, ["DA_MQ_Test.First"], ["DA_MQ_Test.Second"]) == (1, 1)
    edited = save.journey_states(1)
    assert edited["DA_MQ_Test.First"].completed
    assert edited["DA_MQ_Test.First"].revealed
    assert edited["DA_MQ_Test.Second"].revealed
    assert not edited["DA_MQ_Test.Second"].completed
    assert not edited["DA_MQ_Test.First"].has_pending_reward

    save.save(output)
    save.close()
    reopened = DuneSave.open(output)
    assert reopened.journey_states(1)["DA_MQ_Test.First"].completed
    reopened.close()


def test_complete_journey_node_is_idempotent(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)

    save.complete_journey_nodes(1, ["DA_MQ_Test.First"])
    save.complete_journey_nodes(1, ["DA_MQ_Test.First"])

    state = save.journey_states(1)["DA_MQ_Test.First"]
    assert state.completed
    assert not state.reward_blocked
    save.close()


def test_save_creates_backup_and_detects_external_change(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    original_digest = hashlib.sha256(source.read_bytes()).digest()
    save = DuneSave.open(source)
    inventory = save.carried_inventories(save.players()[0].row_id)[0]
    save.update_stack_size(save.inventory_items(inventory.inventory_id)[0].item_id, 3)
    backup = save.save()

    assert backup is not None and backup.exists()
    assert backup.parent == source.parent / "Save Editor Backups"
    assert backup.name.startswith("game.db.backup-")
    assert not list(source.parent.glob("game.db.backup-*"))
    assert hashlib.sha256(backup.read_bytes()).digest() == original_digest

    source.write_bytes(source.read_bytes() + b"changed")
    save.update_stack_size(save.inventory_items(inventory.inventory_id)[0].item_id, 4)
    with pytest.raises(SaveChangedError):
        save.save()
    save.close()


def test_rename_player_round_trip_and_validation(tmp_path):
    source = tmp_path / "game.db"
    output = tmp_path / "renamed.db"
    make_save(source)
    save = DuneSave.open(source)

    assert save.rename_player(1, "  Muad'Dib  ") == "Muad'Dib"
    for bad in ("", "   ", "x" * 21, "tab\there"):
        with pytest.raises(StatError, match="Character name"):
            save.rename_player(1, bad)
    with pytest.raises(StatError, match="does not exist"):
        save.rename_player(999, "Nobody")
    save.save(output)
    save.close()

    reopened = DuneSave.open(output)
    assert reopened.players()[0].character_name == "Muad'Dib"
    assert reopened.rename_player(1, "x" * 20) == "x" * 20  # the maximum length
    reopened.close()


def test_house_scrip_upsert_round_trip_and_validation(tmp_path):
    source = tmp_path / "game.db"
    output = tmp_path / "scrip.db"
    make_save(source)
    save = DuneSave.open(source)
    assert save.house_scrip(1) is None  # minimal schema has no wallet table
    with pytest.raises(StatError, match="no virtual currency table"):
        save.set_house_scrip(1, 5)

    # Real-save schema; Solaris (currency 0) must stay untouched.
    save._db.executescript(
        """
        CREATE TABLE player_virtual_currency_balances (
            player_controller_id INTEGER, currency_id INTEGER NOT NULL,
            balance INTEGER NOT NULL, PRIMARY KEY(player_controller_id, currency_id)
        ) STRICT, WITHOUT ROWID;
        """
    )
    controller = save._player_actor_ids(1)["controller"]
    save._db.execute(
        "INSERT INTO player_virtual_currency_balances VALUES (?, 0, 77)", (controller,)
    )
    assert save.house_scrip(1) == 0
    save.set_house_scrip(1, 1_500)  # insert
    save.set_house_scrip(1, 2_500)  # update
    for bad in (-1, 2_147_483_648, 1.5, True):
        with pytest.raises(StatError, match="House Scrip"):
            save.set_house_scrip(1, bad)
    save.save(output)
    save.close()

    reopened = DuneSave.open(output)
    assert reopened.house_scrip(1) == 2_500
    assert reopened._db.execute(
        "SELECT currency_id, balance FROM player_virtual_currency_balances ORDER BY 1"
    ).fetchall() == [(0, 77), (1, 2_500)]
    reopened.close()


def test_solari_upsert_round_trip_and_validation(tmp_path):
    source = tmp_path / "game.db"
    output = tmp_path / "solari.db"
    make_save(source)
    save = DuneSave.open(source)
    assert save.solari(1) is None  # minimal schema has no wallet table
    with pytest.raises(StatError, match="no virtual currency table"):
        save.set_solari(1, 5)

    # Real-save schema; House Scrip (currency 1) must stay untouched.
    save._db.executescript(
        """
        CREATE TABLE player_virtual_currency_balances (
            player_controller_id INTEGER, currency_id INTEGER NOT NULL,
            balance INTEGER NOT NULL, PRIMARY KEY(player_controller_id, currency_id)
        ) STRICT, WITHOUT ROWID;
        """
    )
    controller = save._player_actor_ids(1)["controller"]
    save._db.execute(
        "INSERT INTO player_virtual_currency_balances VALUES (?, 1, 55)", (controller,)
    )
    assert save.solari(1) == 0
    save.set_solari(1, 51_000)  # insert
    save.set_solari(1, 100_000)  # update
    for bad in (-1, 2_147_483_648, 1.5, True):
        with pytest.raises(StatError, match="Solari"):
            save.set_solari(1, bad)
    save.save(output)
    save.close()

    reopened = DuneSave.open(output)
    assert reopened.solari(1) == 100_000
    assert reopened._db.execute(
        "SELECT currency_id, balance FROM player_virtual_currency_balances ORDER BY 1"
    ).fetchall() == [(0, 100_000), (1, 55)]
    reopened.close()


def test_edit_character_stats_and_round_trip(tmp_path):
    source = tmp_path / "game.db"
    output = tmp_path / "edited.db"
    make_save(source)
    save = DuneSave.open(source)

    values = save.character_stats(1)
    assert values["maximum_health"] == 100.0
    assert values["current_hydration"] == 50.0
    assert values["tech_knowledge_points"] == 3

    save.update_character_stats(
        1,
        {
            "maximum_health": 250.0,
            "current_hydration": 75.5,
            "tech_knowledge_points": 20,
            "eyes_of_ibad_visible": True,
        },
    )
    save.save(output)
    save.close()

    reopened = DuneSave.open(output)
    values = reopened.character_stats(1)
    assert values["maximum_health"] == 250.0
    assert values["current_hydration"] == 75.5
    assert values["tech_knowledge_points"] == 20
    assert values["eyes_of_ibad_visible"] is True
    reopened.close()


def test_upsert_specializations_and_faction_reputation(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)

    assert [(row.name, row.level) for row in save.specializations(1)] == [
        ("Crafting", 0.0),
        ("Gathering", 0.0),
        ("Exploration", 0.0),
        ("Combat", 0.0),
        ("Sabotage", 0.0),
    ]
    initial_factions = {row.name: row for row in save.faction_reputations(1)}
    assert (
        initial_factions["Atreides"].reputation_amount,
        initial_factions["Atreides"].level,
        initial_factions["Atreides"].max_level,
    ) == (101, 1, 20)
    assert initial_factions["Smuggler"].max_level == 5
    save.update_specializations(1, {1: (12_345, 12.0), 4: (54_321, 25.5)})
    save.update_specializations(1, {2: (100_000, 100.0)})
    with pytest.raises(StatError, match="between 0 and 100"):
        save.update_specializations(1, {2: (100_001, 100.1)})
    save.update_faction_reputations(1, {1: 5_000, 2: 12_475, 4: 2_000})
    with pytest.raises(StatError, match="Atreides reputation must be a whole number"):
        save.update_faction_reputations(1, {1: 12_476})
    with pytest.raises(StatError, match="Smuggler reputation must be a whole number"):
        save.update_faction_reputations(1, {4: 2_001})

    tracks = {row.track_type: row for row in save.specializations(1)}
    factions = {row.faction_id: row for row in save.faction_reputations(1)}
    assert (tracks[1].xp_amount, tracks[1].level) == (12_345, 12.0)
    assert (tracks[2].xp_amount, tracks[2].level) == (100_000, 100.0)
    assert (tracks[4].xp_amount, tracks[4].level) == (54_321, 25.5)
    assert save._db.execute("SELECT DISTINCT player_id FROM specialization_tracks").fetchall() == [
        (10,)
    ]
    assert (
        save._db.execute(
            "SELECT count(*) FROM specialization_tracks WHERE player_id = 11"
        ).fetchone()[0]
        == 0
    )
    assert (factions[1].reputation_amount, factions[1].level) == (5_000, 11)
    assert (factions[2].reputation_amount, factions[2].level) == (12_475, 20)
    assert (factions[4].reputation_amount, factions[4].level) == (2_000, 5)
    assert (
        save._db.execute(
            "SELECT count(*) FROM player_faction_reputation WHERE actor_id = 11"
        ).fetchone()[0]
        == 0
    )
    component_rows = save._db.execute(
        """
        SELECT json_extract(value, '$.Faction.Name'),
               json_extract(value, '$.ReputationAmount')
        FROM actors, json_each(json_extract(json(properties),
             '$.FactionPlayerComponent.m_FactionDataArray'))
        WHERE actors.id = 10
        """
    ).fetchall()
    assert dict(component_rows) == {
        "Atreides": 5_000,
        "Harkonnen": 12_475,
        "Smuggler": 2_000,
    }
    save.close()


def test_legacy_pawn_specialization_is_read_then_migrated_to_controller(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)
    save._db.execute("INSERT INTO specialization_tracks VALUES (?, ?, ?, ?)", (11, 3, 33_333, 33.0))

    legacy = {row.track_type: row for row in save.specializations(1)}
    assert (legacy[3].xp_amount, legacy[3].level) == (33_333, 33.0)

    save.update_specializations(1, {3: (33_333, 33.0)})

    assert save._db.execute(
        "SELECT xp_amount, level FROM specialization_tracks WHERE player_id = 10 AND track_type = 3"
    ).fetchone() == (33_333, 33.0)
    save.close()


def test_update_faction_reputations_noop_does_not_mark_dirty(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)

    save.update_faction_reputations(1, {1: 101, 2: 0, 4: 0})

    assert not save.dirty
    save.close()


def test_active_contracts_list_and_clear_resets_tracked_uid(tmp_path):
    source = tmp_path / "game.db"
    output = tmp_path / "cleared_contracts.db"
    make_save(source)
    save = DuneSave.open(source)
    save._db.executescript(
        """
        INSERT INTO inventories (id, actor_id, inventory_type, max_item_count)
            VALUES (29, 11, 29, -1);
        INSERT INTO items (
            id, inventory_id, stack_size, position_index, template_id, stats, quality_level
        ) VALUES
            (901, 29, 1, 0, 'ContractItem',
             '{"FContractItemStats":[[],{"ContractUid":54,"ContractName":{"Name":"Zantara"}}]}',
             0),
            (902, 29, 1, 1, 'ContractItem',
             '{"FContractItemStats":[[],{"ContractUid":64,"ContractName":{"Name":"Bouncer"}}]}',
             0);
        UPDATE actors
        SET properties = jsonb(json_set(
            json(properties),
            '$.ContractsCoordinatorComponent',
            json('{"m_TrackedContractItemUid":"!!itm#901","m_ContractUpgradeIndex":1}')
        ))
        WHERE id = 11;
        """
    )

    contracts = save.active_contracts(1)
    assert [(c.item_id, c.contract_name, c.contract_uid) for c in contracts] == [
        (901, "Zantara", 54),
        (902, "Bouncer", 64),
    ]
    assert save.clear_active_contracts(1) == 2
    assert save.dirty
    assert save.active_contracts(1) == []
    assert [item.item_id for item in save.inventory_items(20)] == [900]
    tracked = save._actor_documents(11)["properties"]["ContractsCoordinatorComponent"]
    assert tracked["m_TrackedContractItemUid"] == "!!itm#0"

    save.save(output)
    save.close()

    reopened = DuneSave.open(output)
    assert reopened.active_contracts(1) == []
    assert reopened.clear_active_contracts(1) == 0
    assert not reopened.dirty
    reopened.close()


def test_rename_player_syncs_solo_character_data_on_save(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    solo_dir = tmp_path / "SOLO"
    solo_dir.mkdir()
    char_data = solo_dir / "CharacterData.json"
    char_data.write_text(
        json.dumps({"Version": 12, "CharacterName": "OldName"}),
        encoding="utf-8",
    )

    save = DuneSave.open(source)
    assert save.rename_player(1, "MuadDib") == "MuadDib"
    assert json.loads(char_data.read_text(encoding="utf-8"))["CharacterName"] == "OldName"
    save.save()
    save.close()

    assert json.loads(char_data.read_text(encoding="utf-8"))["CharacterName"] == "MuadDib"
    assert list((tmp_path / "Save Editor Backups").glob("CharacterData.json.backup-*"))
    reopened = DuneSave.open(source)
    assert reopened.players()[0].character_name == "MuadDib"
    reopened.close()


def test_character_progression_round_trip_and_solo_level_sync(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    solo_dir = tmp_path / "SOLO"
    solo_dir.mkdir()
    level_file = solo_dir / "Level.json"
    level_file.write_text("7", encoding="utf-8")

    save = DuneSave.open(source)
    assert save.character_progression(1) is None

    save._db.executescript(
        """
        CREATE TABLE actor_fgl_entities (
            actor_id INTEGER NOT NULL,
            entity_id INTEGER NOT NULL,
            slot_name TEXT NOT NULL,
            PRIMARY KEY (actor_id, entity_id)
        ) STRICT;
        CREATE TABLE fgl_entities (
            entity_id INTEGER PRIMARY KEY,
            components BLOB NOT NULL
        ) STRICT;
        """
    )
    components = json.dumps(
        {
            "FLevelComponent": [
                0,
                {
                    "ModuleData": {'(TagName="Skills.Ability.CablePull")': {"SkillPointsSpent": 1}},
                    "TotalXPEarned": 2464,
                    "TotalSkillPoints": 6,
                    "UnspentSkillPoints": 5,
                    "KeystoneBonusSkillPoints": 0,
                },
            ]
        }
    )
    save._db.execute(
        "INSERT INTO actor_fgl_entities VALUES (11, 4140933718472671551, 'DuneCharacter')"
    )
    save._db.execute(
        "INSERT INTO fgl_entities VALUES (4140933718472671551, jsonb(?))",
        (components,),
    )

    prog = save.character_progression(1)
    assert prog is not None
    assert (
        prog.total_xp_earned,
        prog.total_skill_points,
        prog.unspent_skill_points,
        prog.keystone_bonus_skill_points,
        prog.estimated_level,
    ) == (2464, 6, 5, 0, 7)

    for bad in (-1, True, 2_147_483_648):
        with pytest.raises(StatError):
            save.update_character_progression(
                1,
                total_xp_earned=bad,
                total_skill_points=6,
                unspent_skill_points=5,
                keystone_bonus_skill_points=0,
            )

    save.update_character_progression(
        1,
        total_xp_earned=500_000,
        total_skill_points=199,
        unspent_skill_points=198,
        keystone_bonus_skill_points=20,
    )
    assert save.dirty
    save.save()
    save.close()

    assert level_file.read_text(encoding="utf-8") == "200"
    assert list((tmp_path / "Save Editor Backups").glob("Level.json.backup-*"))

    reopened = DuneSave.open(source)
    updated = reopened.character_progression(1)
    assert updated is not None
    assert (
        updated.total_xp_earned,
        updated.total_skill_points,
        updated.unspent_skill_points,
        updated.keystone_bonus_skill_points,
        updated.estimated_level,
    ) == (500_000, 199, 198, 20, 200)
    raw_doc = json.loads(
        reopened._db.execute("SELECT json(components) FROM fgl_entities").fetchone()[0]
    )
    assert raw_doc["FLevelComponent"][1]["ModuleData"] == {
        '(TagName="Skills.Ability.CablePull")': {"SkillPointsSpent": 1}
    }
    reopened.close()


def test_blueprint_catalog_loads_uniques_and_augmentations():
    catalog = load_blueprint_catalog()
    assert len(catalog.uniques) == 456
    assert len(catalog.unique_groups) == 5
    assert len(catalog.augmentations) == 160
    assert all(entry and not entry.isspace() for entry in catalog.uniques)
    assert all(entry and not entry.isspace() for entry in catalog.augmentations)
    assert len({entry.casefold() for entry in catalog.uniques}) == len(catalog.uniques)
    assert len({entry.casefold() for entry in catalog.augmentations}) == len(catalog.augmentations)
    for expected in (
        "RecyclerDUMMY_UniqueCutteray2",
        "PowerPack_Unique_Regen_01_recipe",
        "Stillsuit_Unique_Armored_01_Top_recipe",
        "Kindjal_Unique_Blood_01_recipe",
        "Exoskeleton_Heavy06_Unique_Top_Recipe",
    ):
        assert expected in catalog.uniques
    research_recipes = {
        node.key[4:].casefold()
        for node in load_research_catalog()
        if node.key.startswith("RCP_")
    }
    assert research_recipes.isdisjoint(entry.casefold() for entry in catalog.uniques)
    assert research_recipes.isdisjoint(entry.casefold() for entry in catalog.augmentations)


def test_unlock_blueprints_unhides_updates_and_preserves_grades(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)
    pawn_id = save._player_actor_ids(1)["pawn"]
    props = save._actor_documents(pawn_id)["properties"]
    props["TechKnowledgePlayerComponent"]["m_TechKnowledge"] = {"m_TechKnowledgeData": []}
    save._db.execute(
        "UPDATE actors SET properties = jsonb(?) WHERE id = ?",
        (json.dumps(props), pawn_id),
    )

    uniques = ("RecyclerDUMMY_UniqueCutteray2", "Kindjal_Unique_Blood_01_recipe")
    tech_changed, recipe_changed = save.unlock_blueprints(
        1, uniques, 5, quality_level=0, group_keys=("DA_GRP_Mentat",)
    )
    assert (tech_changed, recipe_changed) == (3, 2)
    assert save.dirty
    save.save()
    save.close()

    reopened = DuneSave.open(source)
    assert reopened.unlock_blueprints(
        1, uniques, 5, quality_level=0, group_keys=("DA_GRP_Mentat",)
    ) == (0, 0)
    assert not reopened.dirty

    # Updating uses modifies m_NumberOfRecipeUses without duplicating entries
    assert reopened.unlock_blueprints(1, uniques, 12, quality_level=0) == (0, 2)
    # Unlocking the same augmentation recipe at different grades keeps both grade rows
    assert reopened.unlock_blueprints(1, ("T6_Augment_Acuracy1_Recipe",), 3, quality_level=1) == (
        1,
        1,
    )
    assert reopened.unlock_blueprints(1, ("T6_Augment_Acuracy1_Recipe",), 7, quality_level=5) == (
        0,
        1,
    )
    reopened.save()
    reopened.close()

    verify = DuneSave.open(source)
    states = verify.research_states(1)
    assert states["RCP_RecyclerDUMMY_UniqueCutteray2"] == "Purchased"
    assert states["RCP_Kindjal_Unique_Blood_01_recipe"] == "Purchased"
    assert states["DA_GRP_Mentat"] == "Purchased"
    assert states["RCP_T6_Augment_Acuracy1_Recipe"] == "Purchased"
    pawn_id = verify._player_actor_ids(1)["pawn"]
    recipes = verify._actor_documents(pawn_id)["properties"][
        "CraftingRecipesLibraryActorComponent"
    ]["m_KnownItemRecipes"]
    by_key = {(r["BaseRecipeId"]["Name"], r["m_QualityLevel"]): r for r in recipes}
    assert by_key[("RecyclerDUMMY_UniqueCutteray2", 0)]["m_NumberOfRecipeUses"] == 12
    assert by_key[("RecyclerDUMMY_UniqueCutteray2", 0)]["m_bIsLimitedUseRecipe"] is True
    assert by_key[("RecyclerDUMMY_UniqueCutteray2", 0)]["m_Source"] == "SchematicPickup"
    assert by_key[("T6_Augment_Acuracy1_Recipe", 1)]["m_NumberOfRecipeUses"] == 3
    assert by_key[("T6_Augment_Acuracy1_Recipe", 5)]["m_NumberOfRecipeUses"] == 7
    verify.close()


def test_unlock_blueprints_rejects_invalid_inputs(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)
    for bad_uses in (0, -1, True, MAX_BLUEPRINT_USES + 1):
        with pytest.raises(StatError):
            save.unlock_blueprints(1, ("RecyclerDUMMY_UniqueCutteray2",), bad_uses)
    for bad_grade in (-1, 6, True):
        with pytest.raises(StatError):
            save.unlock_blueprints(
                1, ("T6_Augment_Acuracy1_Recipe",), 1, quality_level=bad_grade
            )
    with pytest.raises(StatError):
        save.unlock_blueprints(1, ("  ", ""), 1)
    save.close()


def test_update_item_quality_level_round_trip_and_validation(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)
    save.dirty = False

    assert save.update_item_quality_level(900, 0) is False
    assert not save.dirty

    assert save.update_item_quality_level(900, 5) is True
    assert save.dirty
    save.save()
    save.close()

    reopened = DuneSave.open(source)
    items = reopened.inventory_items(20)
    assert items[0].quality_level == 5
    for bad in (-1, 6, True):
        with pytest.raises(InventoryError):
            reopened.update_item_quality_level(900, bad)
    with pytest.raises(InventoryError):
        reopened.update_item_quality_level(999_999, 5)
    reopened.close()


def test_storage_inventories_discover_bank_placeables_and_edit_round_trip(tmp_path):
    source = tmp_path / "game.db"
    output = tmp_path / "edited_storage.db"
    make_save(source)
    save = DuneSave.open(source)
    silo_cls = (
        "/Game/Dune/Environment/Props/Interactables/"
        "BP_SpiceSiloContainer.BP_SpiceSiloContainer_C"
    )
    gen_cls = (
        "/Game/Dune/Systems/Building/Pieces/"
        "BP_Generator_Placeable.BP_Generator_Placeable_C"
    )
    save._db.executescript(
        f"""
        CREATE TABLE placeables (
            id INTEGER PRIMARY KEY, owner_entity_id INTEGER, building_type TEXT,
            is_hologram INTEGER NOT NULL DEFAULT 0,
            last_placed_by_player_id INTEGER NOT NULL DEFAULT 0
        ) STRICT;
        CREATE TABLE actor_fgl_entities (
            actor_id INTEGER NOT NULL, entity_id INTEGER NOT NULL, slot_name TEXT NOT NULL,
            PRIMARY KEY (actor_id, entity_id)
        ) STRICT;

        -- Bank vault on pawn (type 30)
        INSERT INTO inventories (id, actor_id, inventory_type, max_item_count, max_item_volume)
            VALUES (30, 11, 30, 500, 30000.0);

        -- Sub-fief totem owned via permission_actor_rank + placeables
        INSERT INTO actors (id, class, properties, gas_attributes) VALUES
            (40, '/Game/Dune/Systems/Building/Pieces/BP_Totem.BP_Totem_C',
                 jsonb('{{}}'), jsonb('{{}}')),
            (41, '{silo_cls}', jsonb('{{}}'), jsonb('{{}}')),
            (42, '{gen_cls}', jsonb('{{}}'), jsonb('{{}}')),
            (43, '{silo_cls}', jsonb('{{}}'), jsonb('{{}}')),
            (44, '{silo_cls}', jsonb('{{}}'), jsonb('{{}}'));

        INSERT INTO permission_actor VALUES
            (40, '##Totem_Placeable'),
            (41, '##SpiceSilo_Placeable'),
            (42, '##Generator_Placeable'),
            (43, '##SpiceSilo_Placeable'),
            (44, '##SpiceSilo_Placeable');
        INSERT INTO permission_actor_rank VALUES (40, 10, 1);
        INSERT INTO actor_fgl_entities VALUES (40, -100, 'Actor');

        -- 41: owned via sub-fief owner_entity_id (type 4)
        -- 42: owned via last_placed_by_player_id (type 3)
        -- 43: hologram (must be excluded)
        -- 44: unowned by player (must be excluded)
        INSERT INTO placeables (
            id, owner_entity_id, building_type, is_hologram, last_placed_by_player_id
        ) VALUES
            (40, -100, 'Totem_Placeable', 0, 10),
            (41, -100, 'SpiceSilo_Placeable', 0, 999),
            (42, NULL, 'Generator_Placeable', 0, 10),
            (43, -100, 'SpiceSilo_Placeable', 1, 10),
            (44, -999, 'SpiceSilo_Placeable', 0, 999);

        INSERT INTO inventories (id, actor_id, inventory_type, max_item_count, max_item_volume)
            VALUES
            (400, 40, 3, 5, 50.0),
            (401, 41, 4, 10, 250.0),
            (402, 42, 3, 5, 100.0),
            (403, 43, 4, 10, 250.0),
            (404, 44, 4, 10, 250.0);
        """
    )

    storages = save.storage_inventories(1)
    assert [(inv.inventory_id, inv.owner_kind, inv.inventory_type) for inv in storages] == [
        (30, "Bank Vault", 30),
        (401, "Small Storage Container", 4),
        (400, "Sub-Fief Console", 3),
        (402, "Fuel-Powered Generator", 3),
    ]

    # Edit items in Small Storage Container (type 4) and Bank Vault (type 30)
    added_chest = save.add_item(
        401, "Stone", 50, '{"FItemStackAndDurabilityStats":[[],{}]}'
    )
    save.update_stack_size(added_chest, 120)
    added_bank = save.add_item(
        30, "SolarisCoin", 1000, '{"FItemStackAndDurabilityStats":[[],{}]}'
    )
    save.save(output)
    save.close()

    reopened = DuneSave.open(output)
    assert [(i.item_id, i.template_id, i.stack_size) for i in reopened.inventory_items(401)] == [
        (added_chest, "Stone", 120)
    ]
    assert [(i.item_id, i.template_id, i.stack_size) for i in reopened.inventory_items(30)] == [
        (added_bank, "SolarisCoin", 1000)
    ]
    reopened.remove_item(added_chest)
    assert reopened.inventory_items(401) == []
    reopened.close()


def test_vehicle_inventories_include_backup_and_zero_slot_vehicles(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)
    scout_cls = (
        "/Game/Dune/Systems/Vehicles/Blueprints/FlyingVehicles/"
        "BP_LightOrnithopter_Choam.BP_LightOrnithopter_Choam_C"
    )
    save._db.executescript(
        f"""
        CREATE TABLE backup_vehicles (
            character_id INTEGER NOT NULL, vehicle_id INTEGER NOT NULL,
            PRIMARY KEY (character_id, vehicle_id)
        ) STRICT;
        INSERT INTO actors (id, class, properties, gas_attributes) VALUES
            (32, '{scout_cls}', jsonb('{{}}'), jsonb('{{}}'));
        INSERT INTO vehicles VALUES (32);
        INSERT INTO backup_vehicles VALUES (1, 32);
        INSERT INTO inventories (id, actor_id, inventory_type, max_item_count, max_item_volume)
            VALUES (23, 32, 0, 0, 0.0);
        """
    )

    vehicles = save.vehicle_inventories(1)
    assert [(v.inventory_id, v.owner_kind, v.max_item_count) for v in vehicles] == [
        (21, "Buggy", 2),
        (23, "Scout Ornithopter", 0),
    ]
    with pytest.raises(InventoryError, match="no free slot"):
        save.add_item(23, "Stone", 1, '{"FItemStackAndDurabilityStats":[[],{}]}')
    save.close()


def test_hotbar_inventory_is_listed_and_editable(tmp_path):
    source = tmp_path / "game.db"
    output = tmp_path / "edited_hotbar.db"
    make_save(source)
    save = DuneSave.open(source)
    save._db.execute(
        "INSERT INTO inventories (id, actor_id, inventory_type, max_item_count, max_item_volume) "
        "VALUES (25, 11, 15, 8, 0.0)"
    )

    hotbars = save.hotbar_inventories(1)
    assert len(hotbars) == 1
    assert hotbars[0].inventory_id == 25
    assert hotbars[0].owner_kind == "Hotbar"
    new_id = save.add_item(
        25, "HighCapacityLiterjon_06", 1, '{"FItemStackAndDurabilityStats":[[],{}]}'
    )
    save.save(output)
    save.close()

    reopened = DuneSave.open(output)
    assert [(i.item_id, i.template_id) for i in reopened.inventory_items(25)] == [
        (new_id, "HighCapacityLiterjon_06")
    ]
    reopened.close()


def test_update_item_fill_amount_water_blood_fuel_and_validation(tmp_path):
    source = tmp_path / "game.db"
    output = tmp_path / "edited_fill.db"
    make_save(source)
    save = DuneSave.open(source)

    water_id = save.add_item(
        20,
        "Literjon_T6",
        1,
        '{"FItemStackAndDurabilityStats":[[],{}],"FFillableItemStats":[[],{}]}',
    )
    blood_id = save.add_item(
        20,
        "Bloodsack_Unique_Durable_06",
        1,
        '{"FItemStackAndDurabilityStats":[[],{}],'
        '"FFillableItemStats":[[],{"CurrentAmount":12000.0,"FillableType":"Blood"}]}',
    )
    fuel_id = save.add_item(
        21,
        "FuelCanister_Large",
        1,
        '{"FItemStackAndDurabilityStats":[[],{}],'
        '"FFuelContainerStats":[[],{"CurrentFuelAmount":350.0}]}',
    )
    save.dirty = False

    # No-op keeps dirty=False
    assert (
        save.update_item_fill_amount(
            blood_id, 12000.0, kind="fillable", resource_type="Blood", maximum=30000.0
        )
        is False
    )
    assert not save.dirty

    # Fill empty water literjon to max, partial blood, max fuel
    assert (
        save.update_item_fill_amount(
            water_id, 20000.0, kind="fillable", resource_type="Water", maximum=20000.0
        )
        is True
    )
    assert (
        save.update_item_fill_amount(
            blood_id, 30000.0, kind="fillable", resource_type="Blood", maximum=30000.0
        )
        is True
    )
    assert save.update_item_fill_amount(fuel_id, 800.0, kind="fuel", maximum=800.0) is True
    assert save.dirty

    # Validation checks
    with pytest.raises(InventoryError):
        save.update_item_fill_amount(
            water_id, 20001.0, kind="fillable", resource_type="Water", maximum=20000.0
        )
    with pytest.raises(InventoryError):
        save.update_item_fill_amount(fuel_id, -1.0, kind="fuel", maximum=800.0)
    with pytest.raises(InventoryError):
        save.update_item_fill_amount(fuel_id, True, kind="fuel", maximum=800.0)

    save.save(output)
    save.close()

    reopened = DuneSave.open(output)
    items_20 = {i.item_id: i for i in reopened.inventory_items(20)}
    items_21 = {i.item_id: i for i in reopened.inventory_items(21)}
    assert items_20[water_id].fillable_amount == 20000.0
    assert items_20[water_id].fillable_type == "Water"
    assert items_20[blood_id].fillable_amount == 30000.0
    assert items_20[blood_id].fillable_type == "Blood"
    assert items_21[fuel_id].fuel_amount == 800.0

    # Emptying water resets FFillableItemStats back to [[], {}]
    assert (
        reopened.update_item_fill_amount(
            water_id, 0.0, kind="fillable", resource_type="Water", maximum=20000.0
        )
        is True
    )
    emptied = next(i for i in reopened.inventory_items(20) if i.item_id == water_id)
    assert emptied.fillable_amount == 0.0
    assert emptied.fillable_type is None
    assert json.loads(emptied.stats)["FFillableItemStats"] == [[], {}]
    reopened.close()


def test_unlock_all_skill_trees_sets_key_gates_and_round_trips(tmp_path):
    source = tmp_path / "game.db"
    output = tmp_path / "unlocked_skills.db"
    make_save(source)
    save = DuneSave.open(source)
    assert save.skill_tree_key_status(1) is None

    level_components = json.dumps(
        {
            "FLevelComponent": [
                0,
                {
                    "TotalXPEarned": 5000000,
                    "TotalSkillPoints": 199,
                    "UnspentSkillPoints": 188,
                    "KeystoneBonusSkillPoints": 100,
                    "ModuleData": {
                        '(TagName="Skills.Ability.CablePull")': {"SkillPointsSpent": 1},
                        '(TagName="Skills.Key.Trooper1")': {"SkillPointsSpent": 1},
                        '(TagName="Skills.Key.Trooper2")': {"SkillPointsSpent": 0},
                        '(TagName="Skills.Key.Mentat1")': {"SkillPointsSpent": 0},
                    },
                },
            ]
        }
    )
    save._db.executescript(
        """
        CREATE TABLE actor_fgl_entities (
            actor_id INTEGER NOT NULL, entity_id INTEGER NOT NULL, slot_name TEXT NOT NULL,
            PRIMARY KEY (actor_id, entity_id)
        ) STRICT;
        CREATE TABLE fgl_entities (
            entity_id INTEGER PRIMARY KEY, components BLOB NOT NULL
        ) STRICT;
        """
    )
    save._db.execute("INSERT INTO actor_fgl_entities VALUES (11, 500, 'DuneCharacter')")
    save._db.execute("INSERT INTO fgl_entities VALUES (500, jsonb(?))", (level_components,))
    save.dirty = False

    assert save.skill_tree_key_status(1) == (1, 30)
    assert save.unlock_all_skill_trees(1) == (29, 30)
    assert save.dirty
    assert save.skill_tree_key_status(1) == (30, 30)

    save.dirty = False
    assert save.unlock_all_skill_trees(1) == (0, 30)
    assert not save.dirty

    save.save(output)
    save.close()

    reopened = DuneSave.open(output)
    assert reopened.skill_tree_key_status(1) == (30, 30)
    raw = reopened._db.execute(
        "SELECT json(components) FROM fgl_entities WHERE entity_id = 500"
    ).fetchone()[0]
    body = json.loads(raw)["FLevelComponent"][1]
    assert body["UnspentSkillPoints"] == 188
    assert body["ModuleData"]['(TagName="Skills.Ability.CablePull")']["SkillPointsSpent"] == 1
    assert body["ModuleData"]['(TagName="Skills.Key.Mentat1")']["SkillPointsSpent"] == 1
    assert body["ModuleData"]['(TagName="Skills.Key.CapstoneWeaponry")']["SkillPointsSpent"] == 1
    reopened.close()


def test_water_storages_discovery_and_update_round_trip(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)
    save._db.executescript(
        """
        CREATE TABLE vehicle_modules (
            id INTEGER PRIMARY KEY,
            vehicle_id INTEGER NOT NULL,
            template_id TEXT NOT NULL,
            stats BLOB,
            quality_level INTEGER NOT NULL DEFAULT 0
        ) STRICT;
        CREATE TABLE placeables (
            id INTEGER PRIMARY KEY,
            owner_entity_id INTEGER,
            building_type TEXT,
            is_hologram INTEGER DEFAULT 0,
            last_placed_by_player_id INTEGER
        ) STRICT;
        CREATE TABLE actor_fgl_entities (
            actor_id INTEGER NOT NULL,
            entity_id INTEGER NOT NULL,
            slot_name TEXT NOT NULL,
            PRIMARY KEY (actor_id, entity_id)
        ) STRICT;
        CREATE TABLE fgl_entities (
            entity_id INTEGER PRIMARY KEY,
            components BLOB NOT NULL
        ) STRICT;
        INSERT INTO vehicles VALUES (40);
        INSERT INTO actors (id, class, properties, gas_attributes)
            VALUES (
                40,
                '/Game/Dune/Systems/Vehicles/Blueprints/FlyingVehicles/'
                || 'BP_MediumOrnithopter_CHOAM.BP_MediumOrnithopter_CHOAM_C',
                jsonb('{}'),
                jsonb('{}')
            );
        INSERT INTO permission_actor VALUES (40, '##MediumOrnithopter');
        INSERT INTO permission_actor_rank VALUES (40, 10, 2);
        INSERT INTO vehicle_modules VALUES (
            701,
            40,
            'OrnithopterMediumWaterStorage_Unique_1',
            jsonb('{"FVehicleModuleWaterStorageStats":[[],{}]}'),
            5
        );
        INSERT INTO actors (id, class, properties, gas_attributes)
            VALUES (
                60,
                '/Game/Dune/Systems/Building/Pieces/BP_WaterTower.BP_WaterTower_C',
                jsonb('{}'),
                jsonb('{}')
            );
        INSERT INTO placeables VALUES (60, 0, 'WaterTower_Placeable', 0, 10);
        INSERT INTO actor_fgl_entities VALUES (60, 9001, 'Actor');
        INSERT INTO fgl_entities VALUES (
            9001,
            jsonb('{"FWaterStorageComponent":[0,{"m_WaterStored":88820}]}')
        );
        """
    )
    save.dirty = False

    found = save.water_storages(1)
    assert len(found) == 2
    veh_ws, base_ws = found
    assert (veh_ws.source_kind, veh_ws.owner_kind, veh_ws.owner_id, veh_ws.water_stored) == (
        "vehicle_module",
        "Assault Ornithopter",
        40,
        0,
    )
    assert veh_ws.quality_level == 5
    assert (base_ws.source_kind, base_ws.owner_kind, base_ws.owner_id, base_ws.water_stored) == (
        "placeable",
        "Water Tower",
        60,
        88820,
    )

    assert save.update_water_storage(veh_ws, 0) is False
    assert save.update_water_storage(base_ws, 88820) is False
    assert not save.dirty

    assert save.update_water_storage(veh_ws, 25000) is True
    assert save.update_water_storage(base_ws, 100000) is True
    assert save.dirty

    for bad in (-1, True, MAX_WATER_STORAGE_AMOUNT + 1):
        with pytest.raises(InventoryError):
            save.update_water_storage(veh_ws, bad)

    save.save()
    save.close()

    reopened = DuneSave.open(source)
    again = reopened.water_storages(1)
    assert [entry.water_stored for entry in again] == [25000, 100000]
    reopened.close()


def test_player_faction_alignment_round_trip_and_validation(tmp_path):
    source = tmp_path / "game.db"
    make_save(source)
    save = DuneSave.open(source)
    assert not save.has_player_faction_table()
    assert save.player_faction_alignment(1) is None
    with pytest.raises(StatError, match="alignment table"):
        save.set_player_faction_alignment(1, 1)

    save._db.executescript(
        """
        CREATE TABLE player_faction (
            actor_id INTEGER PRIMARY KEY,
            faction_id INTEGER NOT NULL,
            utc_time_faction_change INTEGER NOT NULL
        ) STRICT, WITHOUT ROWID;
        """
    )
    save.dirty = False
    assert save.has_player_faction_table()
    assert save.player_faction_alignment(1) is None
    assert save.set_player_faction_alignment(1, None) is False
    assert not save.dirty

    assert save.set_player_faction_alignment(1, 1) is True
    assert save.dirty
    assert save.player_faction_alignment(1) == 1
    save.dirty = False
    assert save.set_player_faction_alignment(1, 1) is False
    assert not save.dirty

    save.save()
    save.close()

    reopened = DuneSave.open(source)
    assert reopened.player_faction_alignment(1) == 1
    assert reopened.set_player_faction_alignment(1, 2) is True
    assert reopened.player_faction_alignment(1) == 2

    for bad in (3, 999, True):
        with pytest.raises(StatError, match="Unknown faction"):
            reopened.set_player_faction_alignment(1, bad)

    assert reopened.set_player_faction_alignment(1, None) is True
    assert reopened.player_faction_alignment(1) is None
    reopened.close()
