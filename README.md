# Dune: Awakening Save Editor

![Dune: Awakening Save Editor logo](src/dune_save_editor/assets/app_logo.png)

Edit your Dune: Awakening PC solo save. **Alpha 5 (`1.0.0a5`)** - experimental, so always test on a copy.

## What you can edit

- **Inventories:** add, remove, or change items in your backpack and owned vehicles, including Grade 1-5 gear. Filter by category and grade, edit several stacks at once, and attach mods with saved loadout presets.
- **Character Statistics:** character name, health, Intel Points, hydration, heat, spice, and more, plus a save overview.
- **Specializations & Level:** XP and level for all five tracks, a perk overview with bonus totals, and perk unlocking.
- **Faction Reputation:** Atreides, Harkonnen, and Smuggler levels and points, plus your Solari and House Scrip balances.
- **Quests:** browse every quest, finish single objectives, or complete all unfinished objectives at once.
- **Research:** unlock schematics, buildings and sets from the research tree, sorted by tier.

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
- **Specializations** can unlock perks (no skill-point cost) and **Research** can unlock schematics (no Intel cost); both only change the save in memory until you save.
- **Backups...** restores any backup made when you saved.
- **Solari & House Scrip:** both virtual currency balances can be edited on the **Factions** tab.
- **Complete All Quests:** marks every unfinished leaf objective as completed in memory while leaving parent questlines and reward delivery to the game.
- **Clean spawned items:** newly added items start at full durability with no copied mods even when damaged or modded copies of the same item already exist in the save.
- Items are added to the game's inventory as-is; there is no check that an item works in game.
- Quest rewards are shown for reference. The game delivers them, the editor does not.
- Player level and faction rank come from specialization XP and reputation, so edit those.
- The editor tells you when a newer release is available.

## Changes in This Fork

### New Features
- **Solari editing:** edit your Solari balance (`currency_id = 0`) alongside House Scrip (`currency_id = 1`) in the **Currency** section of the **Factions** tab.
- **Complete All Quests:** bulk-complete all unfinished quest objectives from the **Quests** tab with confirmation and automatic per-reset-group handling.

### Bug Fixes & Reliability Improvements
- Spawned items no longer inherit durability damage or installed mods from existing items in the save.
- Fixed backup restore safety-copy path tracking and error handling so failed restores do not report success.
- Added explicit SQLite `jsonb()` version validation and graceful handling for saves missing optional perk, research, or building-progression tables.
- Preserved existing roll data for unlisted augments when editing mods (**Mods & Loadouts**), preventing crashes on unknown mod IDs.
- Fixed false unsaved-change flags on no-op faction/research updates, fixed mouse-wheel scroll bindings after closing modal dialogs, debounced inventory/research search, and cached quest states for faster selection.

See [BRANCH_SUMMARY.md](BRANCH_SUMMARY.md) for the full module-by-module summary.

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
