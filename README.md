# Dune: Awakening Save Editor

![Dune: Awakening Save Editor logo](src/dune_save_editor/assets/app_logo.png)

Edit your Dune: Awakening PC solo save. **Alpha 5 (`1.0.0a5`)** - experimental, so always test on a copy.

## Highlights: Changes vs Upstream `main`

> [!IMPORTANT]
> This fork builds on [NottyNo/Dune-Awakening-SaveEditor](https://github.com/NottyNo/Dune-Awakening-SaveEditor) (`main` @ `eee324c`, Alpha 5).
> View the [full diff against upstream `main`](https://github.com/NottyNo/Dune-Awakening-SaveEditor/compare/main...Robertas81:Dune-Awakening-SaveEditor:main) or read [BRANCH_SUMMARY.md](BRANCH_SUMMARY.md) for module-level details.

| Area | Upstream `main` (`1.0.0a5`) | This Fork |
|---|---|---|
| **Character level & skill points** | Not editable (specialization tracks only) | **Added Character Level & Skill Points** (`FLevelComponent`: Total XP, Total/Unspent/Keystone Skill Points) on the **Character** tab and syncs `SOLO/Level.json` on Save |
| **Character rename** | Updated `game.db` only; reverted by `SOLO/CharacterData.json` | Syncs `SOLO/CharacterData.json` on Save (with backup) and applies name changes from **Apply Character Statistics** |
| **Faction alignment & Solari** | Reputation & House Scrip only (`player_faction` alignment not editable) | **Added Faction alignment** selector (`None` / `Atreides` / `Harkonnen` / `Smuggler` in `player_faction`) and **Solari (`currency_id = 0`) editing** on the **Factions** tab |
| **Quest completion** | Finish one objective at a time | **Added Complete All Quests & Clear Active Contracts** to finish all unfinished Journey objectives at once or clear accepted `ContractItem` entries (`inventory_type = 29`) |
| **Spawned item stats & max grade** | Copies raw `stats` (cloning damage & mods); adds whatever grade row is selected with no grade upgrade button | **Starts clean** (`fresh_item_stats()`), defaults **Always max grade** ON (spawns graded gear at Grade 5), adds **Max Grade** button for existing inventory gear, and defaults Research **Augment grade** to `5` |
| **Backup restore** | Returned non-existent safety path; error path still reported `"Restored ..."` | Fixes dialog button clipping/scrolling, sorts newest-first by mtime, restores matching `SOLO/` backups, returns actual safety path, and aborts cleanly on `OSError` |
| **Older / partial saves** | Could crash if perk, research, or building tables were missing, or on SQLite < 3.45 | Explicit SQLite `jsonb()` check + graceful fallbacks for missing optional tables/components |
| **Mods & Loadouts** | `KeyError` when writing gear with unlisted augment IDs | Preserves existing `AppliedAugmentRollData` for unlisted augments without crashing |
| **Dirty state & UI polish** | No-op faction/research edits marked save dirty; closing `ModsDialog` broke wheel scroll; un-debounced searches | Accurate `dirty` tracking, root-level `ScrollFrame` wheel dispatcher, debounced inventory/research search, cached quest states |
| **Research & Blueprints** | Regular Research tree only (`research_catalog.json`) | **Added Unhide All Uniques Blueprints (456) & Augmentations Blueprints (160)** with configurable **Blueprints learned (uses)** (`1–9,999`) and **Augment grade** (`1–5`, default `5`), updating both `m_TechKnowledgeData` and `m_KnownItemRecipes` |
| **Storages, Bank Vault, Hotbar & Vehicles** | Backpack (`type = 0`) and `permission_actor_rank` vehicles with `> 0` slots only | **Added base storage containers (`type = 4`), fuel/sub-fief placeables (`type = 3`), Bank Vault (`type = 30`), Hotbar (`type = 15`), backed-up/0-slot vehicles, and a dedicated Water Storage sidebar tab** (vehicle water tanks & base cisterns/towers) |
| **Item Capacities & Refill to Max** | Water, blood, and fuel amounts inside containers were hidden and uneditable | **Added `Capacity (Current/Max)` column plus Capacity… & Refill to Max** for water literjons, blood sacks (`FFillableItemStats`), and vehicle fuel cells (`FFuelContainerStats`) |
| **Inventory Item Presets** | No multi-item preset workflow (mod presets only) | **Added Item preset toolbar (`Add Preset`, `Save Preset As…`, `Delete Preset`)** stored in `~/.dune_save_editor_inventory_presets.json` to save & spawn full vehicle kits, armor sets, modded weapons, and filled containers |
| **Skill Trees & Capstones Unlock** | Could edit XP/skill points only; `Skills.Key.*` trainer gates stayed locked | **Added Unlock All Skill Trees & Capstones** (Character & Specializations tabs) to unlock all 30 `Skills.Key.*` school tier & capstone gates in `FLevelComponent.ModuleData` without spending skill points |
| **Test suite** | 62 baseline tests | **91 passing tests** (+29 new feature & regression tests) |

## What you can edit

- **Inventories:** add, remove, or change items in your backpack, Hotbar, Bank Vault, owned/backed-up vehicles (including 0-slot vehicles), and base storage/fuel containers (`placeables`), including Grade 1-5 gear (with **Always max grade** enabled by default and a **Max Grade** upgrade button for existing gear). Filter by category and grade, edit several stacks at once, edit or refill water/blood/fuel containers to max (`Capacity…` / **Refill to Max**), attach mods with saved loadout presets, and save/apply multi-item combos (**Save Preset As…** / **Add Preset**).
- **Water Storage:** view and edit stored water (mL) for installed vehicle water storage modules (`FVehicleModuleWaterStorageStats`) and owned base water towers/cisterns (`FWaterStorageComponent`) on its own sidebar tab.
- **Character Statistics:** character name, character XP & skill points (character level), **Unlock All Skill Trees & Capstones** (`Skills.Key.*` school tier and branch capstone gates), health, Intel Points, hydration, heat, spice, and more, plus a save overview.
- **Specializations & Level:** XP and level for all five tracks, a perk overview with bonus totals, and perk unlocking.
- **Faction Reputation:** active aligned faction (**Atreides** / **Harkonnen** / **Smuggler** / **None**), Atreides, Harkonnen, and Smuggler levels and points, plus your Solari and House Scrip balances.
- **Quests:** browse every quest, finish single objectives, or complete all unfinished objectives at once (plus clear active accepted Contracts).
- **Research:** unlock schematics, buildings and sets from the research tree, sorted by tier, plus unhide and learn all 456 Unique blueprints and 160 Augmentation blueprints with a chosen learned-use count and Augment grade.

## How to use

1. Close Dune: Awakening.
2. Start the editor:
   - **Windows:** double-click `Start Dune Save Editor.bat` (it installs Python for you if needed), or run `python run_editor.py`.
   - **Linux:** run `sh start-dune-save-editor.sh`, or run `python3 run_editor.py`. You need Python 3.11+ with Tk (`python3-tk` on Debian/Ubuntu).
3. Click **Open game.db…**. If both the Steam and the Xbox / Game Pass version are installed, pick which save to open; the file dialog starts in the right folder with the save selected.
   - **Steam:** `C:\Users\<User>\AppData\Local\DuneSandbox\Saved\Cloud\PlayerClientStorage\FLS_retail\<id>\game.db`
   - **Xbox / Game Pass:** `C:\Users\<User>\AppData\Local\Packages\FuncomOsloAS.ProjectSeabass_pkaskhy6cdq4g\SystemAppData\wgs\<user>\<folder>\`. The Xbox app renames every file to a GUID with no extension; the editor reads the container index to find which one is `game.db`.
   On Linux (Steam/Proton) it is in the same relative folder inside the game's `compatdata` prefix, under `drive_c/users/steamuser/AppData/Local/`.
4. Make your changes (click **Apply** on a tab if it has that button).
5. Click **Save**. A backup is created automatically in a `Save Editor Backups` folder next to your save.

Changes stay in memory until you save. The editor refuses to overwrite a save that changed after you opened it.

## Good to know

- Inventory filters by category and grade; select several stacks to change quantities in bulk.
- **Mods & Loadouts** (weapons/armor) writes mods in the same layout the game uses, but edited gear is untested in game. Save presets are stored in `~/.dune_save_editor_loadouts.json`.
- **Inventory Item Presets:** **Save Preset As…** saves selected inventory items (or the whole current inventory if none are selected) to `~/.dune_save_editor_inventory_presets.json`, keeping grades, installed mods, and water/blood/fuel levels while restoring durability so full vehicle, armor, and weapon combos can be added in one click via **Add Preset**.
- **Water, Blood & Fuel Refill:** **Capacity…** and **Refill to Max** edit `FFillableItemStats` (water literjons and blood sacks) and `FFuelContainerStats` (vehicle fuel cells) with known capacities shown in the **Capacity (Current/Max)** column.
- **Skill Trees & Capstones:** **Unlock All Skill Trees & Capstones** sets all 30 `Skills.Key.*` school tier and branch capstone gates in `FLevelComponent.ModuleData` without spending skill points.
- **Specializations** can unlock perks (no skill-point cost) and **Research** can unlock schematics (no Intel cost) as well as unhide all Unique and Augmentation blueprints with configurable use counts; both only change the save in memory until you save.
- **Backups...** restores any backup made when you saved.
- **Solari & House Scrip:** both virtual currency balances can be edited on the **Factions** tab.
- **Complete All Quests:** marks every unfinished leaf objective as completed in memory while leaving parent questlines and reward delivery to the game.
- **Clear Active Contracts:** removes accepted `ContractItem` entries from your active contracts inventory (`inventory_type = 29`) and resets the tracked contract reference (`m_TrackedContractItemUid`) rather than marking contracts finished with rewards.
- **Clean spawned items:** newly added items start at full durability with no copied mods even when damaged or modded copies of the same item already exist in the save.
- Items are added to the game's inventory as-is; there is no check that an item works in game.
- Quest rewards are shown for reference. The game delivers them, the editor does not.
- **Player level & faction rank:** Character Level comes from **Total skill points** in **Character Level & Skill Points** (`1 + Total skill points`, synced with `SOLO/Level.json`), while the five **Specializations** tracks have their own separate XP/levels. Faction rank comes from faction reputation.
- The editor tells you when a newer release is available.

## Patch Notes

Every release lists what changed in its patch notes on the [Releases page](https://github.com/NottyNo/Dune-Awakening-SaveEditor/releases). The newest are the [Alpha 5 patch notes](https://github.com/NottyNo/Dune-Awakening-SaveEditor/releases/tag/v1.0.0-alpha.5).

## Development

```
python -m pytest
python -m ruff check .
```

Players never need the steps below. To refresh the bundled catalogs after a game patch, export the
game data with the CUE4Parse tool in `tools/pak_export`. It needs the .NET 9 SDK and the .NET 10
runtime, a `.usmap` mappings file for the current build, and the oodle and zlib-ng DLLs from FModel's
`Output\.data` folder. The game uses no AES key. The tool writes FModel-format JSON into
`game-exports\`, which Git ignores:

```
dotnet build tools/pak_export
tools\pak_export\bin\Debug\net9.0\PakExport.exe "<Steam>\steamapps\common\DuneAwakening\DuneSandbox\Content\Paks" game-exports\<mappings>.usmap game-exports "<FModel>\Output\.data" DuneSandbox/Content/Dune/Systems/ DuneSandbox/Content/Dune/Localization/
```

Then rebuild the catalogs. Build the item catalog first, because the quest and research catalogs
take item names from it:

```
$env:PYTHONPATH = "src"
$sys = "game-exports\DuneSandbox\Content\Dune\Systems"
python tools/build_item_catalog.py "$sys\Items"
python tools/build_augment_catalog.py "$sys\Items"
python tools/build_quest_catalog.py "$sys\MnemonicRecall\Data\JourneyCards"
python tools/build_research_catalog.py "$sys\TechKnowledge\Data"
python tools/build_specialization_catalog.py "$sys\Specialization"
```
