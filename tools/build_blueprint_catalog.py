"""Build blueprint_catalog.json from local Dune: Awakening pak files and bundled catalogs."""

from __future__ import annotations

import argparse
import json
import struct
from pathlib import Path
from typing import Any

BLUEPRINT_CATALOG_FORMAT_VERSION = 1

DEFAULT_PAK = Path(
    r"C:\Program Files (x86)\Steam\steamapps\common\DuneAwakening"
    r"\DuneSandbox\Content\Paks\pakchunk0-Windows.utoc"
)

# 14 Duraluminum class-armor TechTreeNode assets are Oodle-compressed in pakchunk0;
# their recipe IDs match the uncompressed sibling pieces in the same 5 armor sets
# and item_catalog.json.
COMPRESSED_DURALUMINUM_UNIQUES = (
    "Combat_Light_Unique_BeneGeserit_Bottom_Recipe",
    "Combat_Light_Unique_BeneGeserit_Gloves_Recipe",
    "Combat_Light_Unique_BeneGeserit_Helmet_Recipe",
    "Combat_Light_Unique_BeneGeserit_Top_Recipe",
    "Combat_Light_Unique_Mentat_Gloves_Recipe",
    "Stillsuit_Unique_Planetologist_Boots_Recipe",
    "Stillsuit_Unique_Planetologist_Bottom_Recipe",
    "Stillsuit_Unique_Planetologist_Gloves_Recipe",
    "Stillsuit_Unique_Planetologist_Helmet_Recipe",
    "Combat_Heavy_Unique_Swordmaster_Boots_Recipe",
    "Combat_Heavy_Unique_Swordmaster_Bottom_Recipe",
    "Combat_Heavy_Unique_Swordmaster_Gloves_Recipe",
    "Combat_Heavy_Unique_Swordmaster_Helmet_Recipe",
    "Combat_Heavy_Unique_Trooper_Top_Recipe",
)

ZEN_HASH_MARKER = b"\x00\x00\x64\xc1\x00\x00\x00\x00"

SKIP_NAME_EXACT = frozenset(
    {
        "None",
        "DataAsset",
        "RowName",
        "DataTable",
        "DT_ItemsCraftingRecipes",
        "Name",
        "NameProperty",
        "IntProperty",
        "BoolProperty",
        "StructProperty",
        "ObjectProperty",
        "SoftObjectProperty",
        "DataTableRowHandle",
        "EItemCraftingRecipeId",
        "ScriptStruct",
        "Class",
        "Package",
        "TechKnowledgeNode_Recipe",
        "DA_TechKnowledgeNode_Recipe",
        "Default__TechKnowledgeNode_Recipe",
    }
)


def _read_fstring(buf: bytes, pos: int) -> tuple[str, int]:
    (length,) = struct.unpack_from("<i", buf, pos)
    pos += 4
    if length < 0:
        byte_len = (-length) * 2
        text = buf[pos : pos + byte_len].decode("utf-16-le").rstrip("\x00")
        return text, pos + byte_len
    text = buf[pos : pos + length].decode("utf-8", "replace").rstrip("\x00")
    return text, pos + length


def _parse_zen_names(raw: bytes) -> list[str]:
    marker_pos = raw.find(ZEN_HASH_MARKER)
    if marker_pos < 8:
        return []
    count, _ = struct.unpack_from("<II", raw, marker_pos - 8)
    hdrs_off = marker_pos + 8 + count * 8
    pos = hdrs_off + count * 2
    names: list[str] = []
    for index in range(count):
        (header,) = struct.unpack_from(">H", raw, hdrs_off + index * 2)
        is_utf16 = bool(header & 0x8000)
        length = header & 0x7FFF
        if is_utf16:
            if pos % 2:
                pos += 1
            text = raw[pos : pos + length * 2].decode("utf-16-le", "replace")
            pos += length * 2
        else:
            text = raw[pos : pos + length].decode("latin1", "replace")
            pos += length
        names.append(text)
    return names


def _extract_recipe_id(names: list[str]) -> str:
    candidates = [
        name
        for name in names
        if name not in SKIP_NAME_EXACT
        and not name.startswith(("/", "DA_REQ_", "T_", "Default__", "m_", "ETech"))
    ]
    if len(candidates) != 1:
        raise ValueError(f"Expected 1 recipe candidate, got {candidates!r} from {names!r}")
    return candidates[0]


def extract_uniques_from_pak(utoc_path: Path) -> tuple[list[str], list[str]]:
    """Return sorted Unique recipe IDs and Unique group IDs from pakchunk0-Windows.utoc/ucas."""
    utoc = utoc_path.read_bytes()
    ucas_path = utoc_path.with_suffix(".ucas")
    hdr = struct.unpack_from("<16sBBHIIIIIIIIIQ16sBBHIQI", utoc, 0)
    (
        _magic,
        _version,
        _r0,
        _r1,
        hdr_size,
        entry_count,
        comp_block_count,
        comp_block_entry_size,
        _comp_method_count,
        _comp_method_len,
        comp_block_size,
        _dir_index_size,
        _part_count,
        _cont_id,
        _enc_guid,
        _flags,
        _r3,
        _r4,
        seeds_cnt,
        _part_size,
        nohash_cnt,
    ) = hdr

    off_chunk_ol = hdr_size + entry_count * 12
    off_comp_blocks = off_chunk_ol + entry_count * 10 + seeds_cnt * 4 + nohash_cnt * 4
    off_comp_methods = off_comp_blocks + comp_block_count * comp_block_entry_size
    pos = utoc.find(b"../../../", off_comp_methods) - 4

    _, pos = _read_fstring(utoc, pos)
    (dir_cnt,) = struct.unpack_from("<I", utoc, pos)
    pos += 4
    dirs = [struct.unpack_from("<IIII", utoc, pos + i * 16) for i in range(dir_cnt)]
    pos += dir_cnt * 16
    (file_cnt,) = struct.unpack_from("<I", utoc, pos)
    pos += 4
    files = [struct.unpack_from("<III", utoc, pos + i * 12) for i in range(file_cnt)]
    pos += file_cnt * 12
    (str_cnt,) = struct.unpack_from("<I", utoc, pos)
    pos += 4
    strings: list[str] = []
    for _ in range(str_cnt):
        text, pos = _read_fstring(utoc, pos)
        strings.append(text)

    unique_assets: list[tuple[str, int]] = []
    group_keys: list[str] = []

    def walk(dir_index: int, prefix: str) -> None:
        name_idx, first_child, next_sib, first_file = dirs[dir_index]
        current = prefix + (strings[name_idx] + "/" if name_idx != 0xFFFFFFFF else "")
        file_idx = first_file
        while file_idx != 0xFFFFFFFF:
            fname_idx, next_file, user_data = files[file_idx]
            full = current + strings[fname_idx]
            if "TechTreeNodes/Uniques/Groups/" in full:
                group_keys.append(strings[fname_idx].removesuffix(".uasset"))
            elif "TechTreeNodes/Uniques/" in full and "/Augments/" not in full:
                unique_assets.append((full.split("Uniques/", 1)[1], user_data))
            file_idx = next_file
        child_idx = first_child
        while child_idx != 0xFFFFFFFF:
            walk(child_idx, current)
            child_idx = dirs[child_idx][2]

    walk(0, "")

    recipes: list[str] = []
    compressed_assets: list[str] = []
    with ucas_path.open("rb") as ucas:
        for rel_path, chunk_index in sorted(unique_assets):
            entry = utoc[off_chunk_ol + chunk_index * 10 : off_chunk_ol + (chunk_index + 1) * 10]
            offset = int.from_bytes(entry[0:5], "big")
            length = int.from_bytes(entry[5:10], "big")
            block_index = offset // comp_block_size
            block_off = off_comp_blocks + block_index * 12
            block = utoc[block_off : block_off + 12]
            comp_offset = int.from_bytes(block[0:5], "little")
            method_idx = block[11]
            if method_idx == 0:
                ucas.seek(comp_offset + (offset % comp_block_size))
                raw = ucas.read(length)
                recipes.append(_extract_recipe_id(_parse_zen_names(raw)))
            else:
                compressed_assets.append(rel_path)

    if len(compressed_assets) != len(COMPRESSED_DURALUMINUM_UNIQUES):
        raise ValueError(
            f"Unexpected compressed Uniques assets ({len(compressed_assets)}): {compressed_assets}"
        )
    recipes.extend(COMPRESSED_DURALUMINUM_UNIQUES)
    return sorted(recipes, key=str.casefold), sorted(group_keys, key=str.casefold)


def extract_augmentations_from_catalogs(data_dir: Path) -> list[str]:
    """Derive playable Augmentation recipe IDs from item_catalog.json and augment_catalog.json."""
    items_payload = json.loads((data_dir / "item_catalog.json").read_text(encoding="utf-8"))
    augments_payload = json.loads((data_dir / "augment_catalog.json").read_text(encoding="utf-8"))
    known_augments = set(augments_payload["augments"].keys())

    recipes: list[str] = []
    for item in items_payload["items"]:
        tags = item.get("tags") or []
        if not any(str(tag).startswith("Items.Schematics.Augments") for tag in tags):
            continue
        template_id = str(item["template_id"])
        if not template_id.endswith("_Schematic"):
            raise ValueError(f"Unexpected augment schematic template ID: {template_id}")
        base_id = template_id.removesuffix("_Schematic")
        if base_id not in known_augments:
            raise ValueError(f"Augment base ID missing from augment_catalog.json: {base_id}")
        recipes.append(f"{base_id}_Recipe")
    return sorted(recipes, key=str.casefold)


def build_blueprint_catalog(utoc_path: Path, data_dir: Path) -> dict[str, Any]:
    uniques, unique_groups = extract_uniques_from_pak(utoc_path)
    augmentations = extract_augmentations_from_catalogs(data_dir)
    if len({name.casefold() for name in uniques}) != len(uniques):
        raise ValueError("Duplicate recipe ID in uniques")
    if len({name.casefold() for name in augmentations}) != len(augmentations):
        raise ValueError("Duplicate recipe ID in augmentations")
    return {
        "format_version": BLUEPRINT_CATALOG_FORMAT_VERSION,
        "uniques": uniques,
        "unique_groups": unique_groups,
        "augmentations": augmentations,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Build blueprint_catalog.json")
    parser.add_argument("--utoc", type=Path, default=DEFAULT_PAK)
    parser.add_argument("--data-dir", type=Path, default=Path("src/dune_save_editor/data"))
    parser.add_argument(
        "--output", type=Path, default=Path("src/dune_save_editor/data/blueprint_catalog.json")
    )
    args = parser.parse_args()
    payload = build_blueprint_catalog(args.utoc, args.data_dir)
    args.output.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    print(
        f"Wrote {len(payload['uniques'])} uniques, {len(payload['unique_groups'])} groups, "
        f"and {len(payload['augmentations'])} augmentations to {args.output}"
    )


if __name__ == "__main__":
    main()
