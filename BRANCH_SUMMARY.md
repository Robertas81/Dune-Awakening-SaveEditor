# Branch Summary (`main`)

Based on **Dune: Awakening Save Editor** `1.0.0a5`.

## New Features

- **Uniques & Augmentations Blueprints** ([`blueprint_catalog.json`](src/dune_save_editor/data/blueprint_catalog.json), [`research.py`](src/dune_save_editor/research.py), [`save_file.py`](src/dune_save_editor/save_file.py), [`app.py`](src/dune_save_editor/app.py), [`build_blueprint_catalog.py`](tools/build_blueprint_catalog.py)):
  - Added bundled `blueprint_catalog.json` (456 Unique recipes + 5 class armor set groups extracted from `pakchunk0-Windows.{utoc,ucas}`, plus 160 playable Augmentation recipes derived from `item_catalog.json` and `augment_catalog.json`) and `BlueprintCatalog` / `load_blueprint_catalog()`.
  - Added `DuneSave.unlock_blueprints()` to unhide `RCP_<recipe_id>` (and optional `DA_GRP_*`) entries in `m_TechKnowledgeData` as `"Purchased"` and add/update limited-use entries in `CraftingRecipesLibraryActorComponent.m_KnownItemRecipes` (`m_bIsLimitedUseRecipe = true`, configurable `m_NumberOfRecipeUses`, and `m_QualityLevel`).
  - Added **Blueprints learned (uses)** (`1–9,999`), **Augment grade** (`1–5`, default `5`), **Unhide All Uniques Blueprints**, and **Unhide All Augmentations Blueprints** controls to the Research tab.
- **Max-Grade Gear Workflow** ([`save_file.py`](src/dune_save_editor/save_file.py), [`app.py`](src/dune_save_editor/app.py), [`README.md`](README.md)):
  - Added `DuneSave.update_item_quality_level()` and `resolved_add_grade()` so graded items added with **Always max grade** checked (default ON) spawn at their maximum grade (Grade 5), plus a **Max Grade** button in Inventory actions to upgrade selected existing gear.
- **Character Level, Skill Points & Solo Rename Sync** ([`save_file.py`](src/dune_save_editor/save_file.py), [`app.py`](src/dune_save_editor/app.py), [`README.md`](README.md)):
  - Added `CharacterProgression`, `DuneSave.character_progression()`, and `DuneSave.update_character_progression()` to read and edit `TotalXPEarned`, `TotalSkillPoints`, `UnspentSkillPoints`, and `KeystoneBonusSkillPoints` in `fgl_entities` (`FLevelComponent`).
  - Updated `DuneSave.rename_player()`, `update_character_progression()`, and `DuneSave.save()` to atomically sync sibling `SOLO/CharacterData.json` and `SOLO/Level.json` (with backups in `Save Editor Backups/`).
  - Added the **Character Level & Skill Points** section on the Character tab and updated `apply_stats()` to also apply edited character names.
- **Solari Currency Editing** ([`save_file.py`](src/dune_save_editor/save_file.py), [`app.py`](src/dune_save_editor/app.py), [`README.md`](README.md)):
  - Added `SOLARI_CURRENCY_ID = 0` alongside `HOUSE_SCRIP_CURRENCY_ID = 1` in `player_virtual_currency_balances` (`EVirtualWallet`).
  - Added shared `_virtual_currency()` / `_set_virtual_currency()` helpers and public `DuneSave.solari()` / `DuneSave.set_solari()` methods.
  - Added a **Solari** input field above **House Scrip** in the **Currency** section of the Factions tab, loaded in `_populate_factions()` and saved in `apply_factions()`.
- **Complete All Quests & Clear Active Contracts** ([`quests.py`](src/dune_save_editor/quests.py), [`save_file.py`](src/dune_save_editor/save_file.py), [`app.py`](src/dune_save_editor/app.py), [`README.md`](README.md)):
  - Added `all_quests_completion_plan()` to group all unfinished leaf quest objectives by `reset_group` while keeping parent questlines untouched for the game to close and excluding already-completed or batch-completed nodes from `reveal_ids`.
  - Added the **Complete All Quests** button and `_complete_all_quests()` handler (with confirmation prompt and dynamic enabled/disabled state) to the Quests tab.
  - Added `DuneSave.active_contracts()` and `DuneSave.clear_active_contracts()` plus the **Clear Active Contracts** button on the Quests tab to remove active `ContractItem` entries from `inventory_type = 29` and reset `ContractsCoordinatorComponent.m_TrackedContractItemUid`.

## Bug Fixes & Hardening

- **Clean Item Spawning** ([`catalog.py`](src/dune_save_editor/catalog.py), [`app.py`](src/dune_save_editor/app.py)):
  - Added `fresh_item_stats()` and updated `SaveEditorApp.add_item()` so newly spawned items strip `FAugmentedItemStats` and restore full `CurrentDurability` / `DecayedMaxDurability` instead of cloning damage or installed mods from existing items in the save.
- **Backup Restoration Fixes** ([`loadouts.py`](src/dune_save_editor/loadouts.py), [`dialogs.py`](src/dune_save_editor/dialogs.py), [`app.py`](src/dune_save_editor/app.py)):
  - Fixed `BackupsDialog` pack order and added a vertical scrollbar, `File` column, double-click restore, and default selection so **Restore Selected Backup** is never clipped on high-DPI displays.
  - Updated `list_backups()` to sort newest-first by modification time and `restore_backup()` to also restore matching `SOLO/CharacterData.json` and `SOLO/Level.json` backups (creating safety copies first).
  - Fixed `restore_backup()` to construct `safety` with the `-{mtime}` suffix so the returned `Path` matches the pre-restore file written on disk, and fixed `SaveEditorApp._restore_backup()` to return early on `OSError` and show a confirmation dialog on success.
- **Save Validation, Optional Tables & Dirty Tracking** ([`save_file.py`](src/dune_save_editor/save_file.py), [`app.py`](src/dune_save_editor/app.py)):
  - Added an upfront `SELECT jsonb('{}')` check in `DuneSave._validate_database()` to fail fast with a clear `SaveFormatError` on runtimes older than SQLite 3.45.
  - Added `_table_has_columns()` guards to `purchased_keystones()`, `unlock_keystones()`, and `unlock_research()` for optional tables (`purchased_specialization_keystones`, `specialization_keystones_map`, `building_progression_learned_building_sets`).
  - Wrapped `research_states()` in `SaveEditorApp._refresh_research()` with `SaveError` handling when `TechKnowledgePlayerComponent` is absent.
  - Fixed `update_faction_reputations()` and `unlock_research()` so no-op updates no longer mark `self.dirty = True`.
- **Augment Roll Preservation & `ModsDialog` Safety** ([`save_file.py`](src/dune_save_editor/save_file.py), [`dialogs.py`](src/dune_save_editor/dialogs.py)):
  - Updated `DuneSave.set_item_augments()` to accept `int | None` stat counts and preserve existing `AppliedAugmentRollData` when `count is None`.
  - Updated `ModsDialog._commit()` to pass `None` for unlisted augment IDs already on an item, preventing `KeyError`.
- **UI Responsiveness & Scroll Dispatching** ([`dialogs.py`](src/dune_save_editor/dialogs.py), [`app.py`](src/dune_save_editor/app.py)):
  - Replaced `ScrollFrame`'s `<Enter>`/`<Leave>` `bind_all`/`unbind_all` bindings with a single root-level dispatcher (`_bound_roots` `WeakSet`) so closing modal dialogs like `ModsDialog` does not clear wheel scrolling on underlying tabs.
  - Debounced `inventory_search` and `research_search`, cached `self.quest_states` for `_select_quest()`, removed dead `_quest_state()`, and matched `self.player_row_id` in `_populate_stats()`.

## Tests & Verification

- Added unit and integration tests in [`tests/test_catalog.py`](tests/test_catalog.py), [`tests/test_loadouts.py`](tests/test_loadouts.py), [`tests/test_quests.py`](tests/test_quests.py), and [`tests/test_save_file.py`](tests/test_save_file.py).
- Verified **79 passed, 0 failed** tests across `tests/test_*.py` plus static AST/line-length checks and a headless Tkinter UI smoke test.
