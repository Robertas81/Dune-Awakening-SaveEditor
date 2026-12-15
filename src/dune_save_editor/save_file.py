from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import sqlite3
import struct
import tempfile
import time
import zlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from dune_save_editor.stats import (
    CHARACTER_STATS,
    SPECIALIZATION_TRACKS,
    faction_level_for_reputation,
    faction_reputation_maxima,
)

SQLITE_HEADER = b"SQLite format 3\x00"
WRAPPER_TAG = 1
MAX_PACKED_SIZE = 256 * 1024 * 1024
MAX_DATABASE_SIZE = 1024 * 1024 * 1024
# EVirtualWallet in the game binary declares Solaris, HouseCredit, MAX.
SOLARI_CURRENCY_ID = 0
HOUSE_SCRIP_CURRENCY_ID = 1
# shortcut: the column is int64; capped at int32 in case the UI uses 32-bit, raise if confirmed.
MAX_HOUSE_SCRIP = 2_147_483_647
MAX_VIRTUAL_CURRENCY = MAX_HOUSE_SCRIP
_WALLET_TABLE = "player_virtual_currency_balances"
# EInventoryType::ContractsInventory in the game binary.
CONTRACTS_INVENTORY_TYPE = 29
MAX_BLUEPRINT_USES = 9999
MAX_BLUEPRINT_QUALITY = 5


class SaveError(RuntimeError):
    """Base exception for save loading and editing failures."""


class SaveFormatError(SaveError):
    """The selected file is not a supported Dune save."""


class SaveChangedError(SaveError):
    """The source file changed after it was loaded."""


class InventoryError(SaveError):
    """An inventory edit violates a validated constraint."""


class StatError(SaveError):
    """A character-stat edit is unavailable or invalid."""


class JourneyError(SaveError):
    """A quest/journey edit is unavailable or invalid."""


@dataclass(frozen=True, slots=True)
class Player:
    row_id: int
    character_name: str


@dataclass(frozen=True, slots=True)
class Inventory:
    inventory_id: int
    inventory_type: int
    max_item_count: int | None
    max_item_volume: float | None
    owner_kind: str
    owner_id: int | None = None


@dataclass(frozen=True, slots=True)
class InventoryItem:
    item_id: int
    position_index: int
    template_id: str
    stack_size: int
    quality_level: int
    stats: str

    def _durability_value(self, key: str) -> float | None:
        try:
            payload = json.loads(self.stats)
            values = payload.get("FItemStackAndDurabilityStats", [])
            details = values[1] if isinstance(values, list) and len(values) > 1 else {}
            value = details.get(key) if isinstance(details, dict) else None
            return float(value) if value is not None else None
        except (TypeError, ValueError, json.JSONDecodeError):
            return None

    @property
    def durability(self) -> float | None:
        return self._durability_value("CurrentDurability")

    @property
    def stored_max_durability(self) -> float | None:
        return self._durability_value("DecayedMaxDurability")


@dataclass(frozen=True, slots=True)
class Specialization:
    track_type: int
    name: str
    xp_amount: int
    level: float


@dataclass(frozen=True, slots=True)
class FactionReputation:
    faction_id: int
    name: str
    reputation_amount: int
    level: int
    max_level: int
    max_reputation: int


@dataclass(frozen=True, slots=True)
class JourneyState:
    node_id: str
    completed: bool
    revealed: bool
    reward_blocked: bool
    has_pending_reward: bool


@dataclass(frozen=True, slots=True)
class ActiveContract:
    item_id: int
    inventory_id: int
    contract_name: str
    contract_uid: int | None


@dataclass(frozen=True, slots=True)
class CharacterProgression:
    total_xp_earned: int
    total_skill_points: int
    unspent_skill_points: int
    keystone_bonus_skill_points: int

    @property
    def estimated_level(self) -> int:
        return 1 + max(0, self.total_skill_points)


def unpack_save(packed: bytes) -> tuple[int, bytes]:
    if not 8 < len(packed) <= MAX_PACKED_SIZE:
        raise SaveFormatError("File size is outside the supported range")
    tag, expected_size = struct.unpack("<II", packed[:8])
    if tag != WRAPPER_TAG:
        raise SaveFormatError(f"Unsupported save wrapper tag: {tag}")
    if not 0 < expected_size <= MAX_DATABASE_SIZE:
        raise SaveFormatError("Declared database size is outside the supported range")

    stream = zlib.decompressobj()
    raw = stream.decompress(packed[8:], expected_size + 1)
    raw += stream.flush()
    if len(raw) != expected_size:
        raise SaveFormatError("Decompressed size does not match the save header")
    if not stream.eof or stream.unused_data or stream.unconsumed_tail:
        raise SaveFormatError("The save contains an incomplete or trailing zlib stream")
    if not raw.startswith(SQLITE_HEADER):
        raise SaveFormatError("The decompressed payload is not a SQLite database")
    return tag, raw


def pack_save(raw: bytes, tag: int = WRAPPER_TAG) -> bytes:
    if not raw.startswith(SQLITE_HEADER):
        raise SaveFormatError("Refusing to pack a non-SQLite payload")
    return struct.pack("<II", tag, len(raw)) + zlib.compress(raw, level=9)


class DuneSave:
    def __init__(
        self,
        path: Path,
        connection: sqlite3.Connection,
        tag: int,
        source_digest: bytes,
    ) -> None:
        self.path = path
        self._db = connection
        self._tag = tag
        self._source_digest = source_digest
        self.dirty = False
        self._pending_solo_name: str | None = None
        self._pending_solo_level: int | None = None

    @classmethod
    def open(cls, path: Path | str) -> DuneSave:
        source = Path(path).resolve()
        packed = source.read_bytes()
        tag, raw = unpack_save(packed)
        db = sqlite3.connect(":memory:")
        try:
            db.deserialize(raw)
            db.execute("PRAGMA foreign_keys=ON")
            cls._validate_database(db)
        except Exception:
            db.close()
            raise
        return cls(source, db, tag, hashlib.sha256(packed).digest())

    @staticmethod
    def _validate_database(db: sqlite3.Connection) -> None:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise SaveFormatError("SQLite quick_check failed")
        try:
            db.execute("SELECT jsonb('{}')").fetchone()
        except sqlite3.OperationalError as exc:
            raise SaveFormatError(
                "SQLite 3.45 or newer (with jsonb support) is required to edit saves"
            ) from exc
        required = {
            "actors": {"id", "properties", "gas_attributes"},
            "items": {"id", "inventory_id", "stack_size", "position_index", "template_id", "stats"},
            "inventories": {"id", "actor_id", "inventory_type", "max_item_count"},
            "items_id_sequencer": {"next_id"},
            "player_state": {"id", "character_name", "player_controller_id", "player_pawn_id"},
            "specialization_tracks": {"player_id", "track_type", "xp_amount", "level"},
            "player_faction_reputation": {"actor_id", "faction_id", "reputation_amount"},
            "factions": {"id", "name"},
        }
        for table, columns in required.items():
            present = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
            if not columns <= present:
                missing = ", ".join(sorted(columns - present))
                raise SaveFormatError(f"Unsupported schema: {table} is missing {missing}")

    def close(self) -> None:
        self._db.close()

    def players(self) -> list[Player]:
        rows = self._db.execute(
            "SELECT id, character_name FROM player_state ORDER BY last_login_time DESC, id"
        ).fetchall()
        return [Player(int(row[0]), str(row[1])) for row in rows]

    def _player_actor_ids(self, player_row_id: int) -> dict[str, int]:
        row = self._db.execute(
            "SELECT player_pawn_id, player_controller_id FROM player_state WHERE id = ?",
            (player_row_id,),
        ).fetchone()
        if not row or row[0] is None or row[1] is None:
            raise StatError("The selected player does not have both persisted actors")
        return {"pawn": int(row[0]), "controller": int(row[1])}

    def _actor_documents(self, actor_id: int) -> dict[str, dict[str, Any]]:
        row = self._db.execute(
            "SELECT json(properties), json(gas_attributes) FROM actors WHERE id = ?",
            (actor_id,),
        ).fetchone()
        if not row:
            raise StatError(f"Player actor {actor_id} is missing")
        documents: dict[str, dict[str, Any]] = {}
        for name, raw in zip(("properties", "gas_attributes"), row, strict=True):
            try:
                parsed = json.loads(raw) if raw else {}
            except (TypeError, json.JSONDecodeError) as exc:
                raise StatError(f"Actor {actor_id} has invalid {name} JSON") from exc
            if not isinstance(parsed, dict):
                raise StatError(f"Actor {actor_id} has unsupported {name} data")
            documents[name] = parsed
        return documents

    @staticmethod
    def _path_value(document: dict[str, Any], path: tuple[str, ...]) -> Any:
        current: Any = document
        for key in path:
            if not isinstance(current, dict) or key not in current:
                return None
            current = current[key]
        return current

    @staticmethod
    def _set_path(document: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
        current: Any = document
        for key in path[:-1]:
            if not isinstance(current, dict) or key not in current:
                raise StatError(f"This save does not contain {' / '.join(path)}")
            current = current[key]
        if not isinstance(current, dict) or path[-1] not in current:
            raise StatError(f"This save does not contain {' / '.join(path)}")
        current[path[-1]] = value

    def character_stats(self, player_row_id: int) -> dict[str, int | float | bool | None]:
        actor_ids = self._player_actor_ids(player_row_id)
        actors = {role: self._actor_documents(actor_id) for role, actor_id in actor_ids.items()}
        return {
            definition.key: self._path_value(
                actors[definition.actor][definition.document], definition.path
            )
            for definition in CHARACTER_STATS
        }

    @staticmethod
    def _validated_stat_value(definition: Any, value: Any) -> int | float | bool:
        if definition.kind == "boolean":
            if not isinstance(value, bool):
                raise StatError(f"{definition.label} must be true or false")
            return value
        if isinstance(value, bool):
            raise StatError(f"{definition.label} must be numeric")
        try:
            converted = int(value) if definition.kind == "integer" else float(value)
        except (TypeError, ValueError) as exc:
            raise StatError(f"{definition.label} must be numeric") from exc
        if definition.kind == "integer" and float(value) != converted:
            raise StatError(f"{definition.label} must be a whole number")
        if not math.isfinite(float(converted)):
            raise StatError(f"{definition.label} must be a finite number")
        if definition.minimum is not None and converted < definition.minimum:
            raise StatError(f"{definition.label} cannot be below {definition.minimum:g}")
        if definition.maximum is not None and converted > definition.maximum:
            raise StatError(f"{definition.label} cannot exceed {definition.maximum:g}")
        return converted

    def update_character_stats(self, player_row_id: int, updates: dict[str, Any]) -> None:
        definitions = {definition.key: definition for definition in CHARACTER_STATS}
        unknown = updates.keys() - definitions.keys()
        if unknown:
            raise StatError(f"Unknown character stat: {sorted(unknown)[0]}")
        actor_ids = self._player_actor_ids(player_row_id)
        actors = {role: self._actor_documents(actor_id) for role, actor_id in actor_ids.items()}
        for key, raw_value in updates.items():
            definition = definitions[key]
            value = self._validated_stat_value(definition, raw_value)
            document = actors[definition.actor][definition.document]
            self._set_path(document, definition.path, value)
            for path in definition.mirrored_paths:
                self._set_path(document, path, value)
        with self._db:
            for role, documents in actors.items():
                self._db.execute(
                    """
                    UPDATE actors
                    SET properties = jsonb(?), gas_attributes = jsonb(?)
                    WHERE id = ?
                    """,
                    (
                        json.dumps(documents["properties"], separators=(",", ":")),
                        json.dumps(documents["gas_attributes"], separators=(",", ":")),
                        actor_ids[role],
                    ),
                )
        self.dirty = True

    def rename_player(self, player_row_id: int, name: str) -> str:
        """Set character name in player_state and queue sibling SOLO/CharacterData.json sync."""
        name = name.strip()
        if not 1 <= len(name) <= 20 or not name.isprintable():
            raise StatError("Character name must be 1-20 printable characters")
        with self._db:
            cursor = self._db.execute(
                "UPDATE player_state SET character_name = ? WHERE id = ?", (name, player_row_id)
            )
        if cursor.rowcount != 1:
            raise StatError("The selected player does not exist")
        self._pending_solo_name = name
        self.dirty = True
        return name

    def _level_entity(
        self, player_row_id: int
    ) -> tuple[int, dict[str, Any], dict[str, Any]] | None:
        if not (
            self._table_has_columns("actor_fgl_entities", {"actor_id", "entity_id"})
            and self._table_has_columns("fgl_entities", {"entity_id", "components"})
        ):
            return None
        pawn_id = self._player_actor_ids(player_row_id)["pawn"]
        has_slot = self._table_has_columns("actor_fgl_entities", {"slot_name"})
        order_by = (
            "CASE WHEN afe.slot_name = 'DuneCharacter' THEN 0 ELSE 1 END, afe.entity_id"
            if has_slot
            else "afe.entity_id"
        )
        rows = self._db.execute(
            f"""
            SELECT fe.entity_id, json(fe.components)
            FROM actor_fgl_entities AS afe
            JOIN fgl_entities AS fe ON fe.entity_id = afe.entity_id
            WHERE afe.actor_id = ?
            ORDER BY {order_by}
            """,
            (pawn_id,),
        ).fetchall()
        for entity_id, raw_components in rows:
            try:
                doc = json.loads(raw_components) if raw_components else {}
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(doc, dict):
                continue
            component = doc.get("FLevelComponent")
            if (
                isinstance(component, list)
                and len(component) >= 2
                and isinstance(component[1], dict)
            ):
                return int(entity_id), doc, component[1]
        return None

    def character_progression(self, player_row_id: int) -> CharacterProgression | None:
        """Read character XP and skill point counters from FLevelComponent."""
        found = self._level_entity(player_row_id)
        if found is None:
            return None
        _entity_id, _doc, body = found
        return CharacterProgression(
            total_xp_earned=int(body.get("TotalXPEarned", 0)),
            total_skill_points=int(body.get("TotalSkillPoints", 0)),
            unspent_skill_points=int(body.get("UnspentSkillPoints", 0)),
            keystone_bonus_skill_points=int(body.get("KeystoneBonusSkillPoints", 0)),
        )

    def update_character_progression(
        self,
        player_row_id: int,
        *,
        total_xp_earned: int,
        total_skill_points: int,
        unspent_skill_points: int,
        keystone_bonus_skill_points: int,
    ) -> None:
        found = self._level_entity(player_row_id)
        if found is None:
            raise StatError("This save does not contain character level data")
        entity_id, doc, body = found
        updates = {
            "TotalXPEarned": ("Total XP earned", total_xp_earned),
            "TotalSkillPoints": ("Total skill points", total_skill_points),
            "UnspentSkillPoints": ("Unspent skill points", unspent_skill_points),
            "KeystoneBonusSkillPoints": (
                "Keystone bonus points",
                keystone_bonus_skill_points,
            ),
        }
        validated: dict[str, int] = {}
        for key, (label, value) in updates.items():
            if isinstance(value, bool) or not isinstance(value, int):
                raise StatError(f"{label} must be a whole number")
            if not 0 <= value <= MAX_VIRTUAL_CURRENCY:
                raise StatError(f"{label} must be between 0 and {MAX_VIRTUAL_CURRENCY:,}")
            validated[key] = value
        if all(body.get(key, 0) == value for key, value in validated.items()):
            return
        body.update(validated)
        with self._db:
            self._db.execute(
                "UPDATE fgl_entities SET components = jsonb(?) WHERE entity_id = ?",
                (json.dumps(doc, separators=(",", ":")), entity_id),
            )
        self._pending_solo_level = 1 + validated["TotalSkillPoints"]
        self.dirty = True

    def specializations(self, player_row_id: int) -> list[Specialization]:
        actor_ids = self._player_actor_ids(player_row_id)
        controller_id = actor_ids["controller"]
        rows = {
            int(row[0]): (int(row[1]), float(row[2]))
            for row in self._db.execute(
                """
                SELECT track_type, xp_amount, level
                FROM specialization_tracks WHERE player_id = ?
                """,
                (controller_id,),
            )
        }
        # Alpha 2 briefly wrote these rows to the pawn. Use them only when the
        # authoritative controller row is absent so Apply can migrate the value safely.
        legacy_rows = {
            int(row[0]): (int(row[1]), float(row[2]))
            for row in self._db.execute(
                """
                SELECT track_type, xp_amount, level
                FROM specialization_tracks WHERE player_id = ?
                """,
                (actor_ids["pawn"],),
            )
        }
        for track_type, values in legacy_rows.items():
            rows.setdefault(track_type, values)
        return [
            Specialization(track_type, name, *rows.get(track_type, (0, 0.0)))
            for track_type, name in SPECIALIZATION_TRACKS
        ]

    def update_specializations(
        self, player_row_id: int, updates: dict[int, tuple[int, float]]
    ) -> None:
        valid_tracks = {track_type for track_type, _name in SPECIALIZATION_TRACKS}
        if not updates.keys() <= valid_tracks:
            raise StatError("Unknown specialization track")
        controller_id = self._player_actor_ids(player_row_id)["controller"]
        values: list[tuple[int, int, int, float]] = []
        for track_type, (xp_amount, level) in updates.items():
            if isinstance(xp_amount, bool) or isinstance(level, bool):
                raise StatError("Specialization XP and level must be numeric")
            if int(xp_amount) != xp_amount or not math.isfinite(float(level)):
                raise StatError("Specialization XP must be whole and level must be finite")
            if xp_amount < 0 or xp_amount > 2_147_483_647:
                raise StatError("Specialization XP must be between 0 and 2,147,483,647")
            if level < 0 or level > 100:
                raise StatError("Specialization level must be between 0 and 100")
            values.append((controller_id, track_type, int(xp_amount), float(level)))
        with self._db:
            self._db.executemany(
                """
                INSERT INTO specialization_tracks (player_id, track_type, xp_amount, level)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(player_id, track_type) DO UPDATE SET
                    xp_amount = excluded.xp_amount,
                    level = excluded.level
                """,
                values,
            )
        self.dirty = True

    def faction_reputations(self, player_row_id: int) -> list[FactionReputation]:
        controller_id = self._player_actor_ids(player_row_id)["controller"]
        table_amounts = {
            int(row[0]): int(row[1])
            for row in self._db.execute(
                """
                SELECT faction_id, reputation_amount
                FROM player_faction_reputation WHERE actor_id = ?
                """,
                (controller_id,),
            )
        }
        component_amounts = self._faction_component_amounts(controller_id)
        factions: list[FactionReputation] = []
        for row in self._db.execute(
            "SELECT id, name FROM factions WHERE lower(name) <> 'none' ORDER BY id"
        ):
            faction_id, name = int(row[0]), str(row[1])
            maxima = faction_reputation_maxima(name)
            amount = table_amounts.get(faction_id, component_amounts.get(name.casefold(), 0))
            factions.append(
                FactionReputation(
                    faction_id,
                    name,
                    amount,
                    faction_level_for_reputation(name, amount),
                    len(maxima) - 1,
                    maxima[-1],
                )
            )
        return factions

    def _faction_component_amounts(self, controller_id: int) -> dict[str, int]:
        properties = self._actor_documents(controller_id)["properties"]
        component = properties.get("FactionPlayerComponent", {})
        entries = component.get("m_FactionDataArray", []) if isinstance(component, dict) else []
        amounts: dict[str, int] = {}
        if not isinstance(entries, list):
            return amounts
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            faction = entry.get("Faction", {})
            name = faction.get("Name") if isinstance(faction, dict) else None
            amount = entry.get("ReputationAmount")
            if isinstance(name, str) and isinstance(amount, int) and not isinstance(amount, bool):
                amounts[name.casefold()] = amount
        return amounts

    def _virtual_currency(self, player_row_id: int, currency_id: int) -> int | None:
        """Virtual currency balance, 0 when no row exists, None without a wallet table."""
        if not self._table_has_columns(
            _WALLET_TABLE, {"player_controller_id", "currency_id", "balance"}
        ):
            return None
        controller_id = self._player_actor_ids(player_row_id)["controller"]
        row = self._db.execute(
            f"SELECT balance FROM {_WALLET_TABLE} "
            "WHERE player_controller_id = ? AND currency_id = ?",
            (controller_id, currency_id),
        ).fetchone()
        return int(row[0]) if row else 0

    def _set_virtual_currency(
        self, player_row_id: int, currency_id: int, amount: int, label: str
    ) -> None:
        if self._virtual_currency(player_row_id, currency_id) is None:
            raise StatError("This save has no virtual currency table")
        if isinstance(amount, bool) or not isinstance(amount, int):
            raise StatError(f"{label} must be a whole number")
        if not 0 <= amount <= MAX_VIRTUAL_CURRENCY:
            raise StatError(f"{label} must be between 0 and {MAX_VIRTUAL_CURRENCY:,}")
        controller_id = self._player_actor_ids(player_row_id)["controller"]
        with self._db:
            # Same upsert the game itself uses for this table.
            self._db.execute(
                f"""
                INSERT INTO {_WALLET_TABLE} (player_controller_id, currency_id, balance)
                VALUES (?, ?, ?)
                ON CONFLICT(player_controller_id, currency_id) DO UPDATE SET
                balance = excluded.balance
                """,
                (controller_id, currency_id, amount),
            )
        self.dirty = True

    def solari(self, player_row_id: int) -> int | None:
        """Solari balance, 0 when no row exists, None when the save has no wallet table."""
        return self._virtual_currency(player_row_id, SOLARI_CURRENCY_ID)

    def set_solari(self, player_row_id: int, amount: int) -> None:
        self._set_virtual_currency(player_row_id, SOLARI_CURRENCY_ID, amount, "Solari")

    def house_scrip(self, player_row_id: int) -> int | None:
        """House Scrip balance, 0 when no row exists, None when the save has no wallet table."""
        return self._virtual_currency(player_row_id, HOUSE_SCRIP_CURRENCY_ID)

    def set_house_scrip(self, player_row_id: int, amount: int) -> None:
        self._set_virtual_currency(player_row_id, HOUSE_SCRIP_CURRENCY_ID, amount, "House Scrip")

    def update_faction_reputations(self, player_row_id: int, updates: dict[int, int]) -> None:
        controller_id = self._player_actor_ids(player_row_id)["controller"]
        known_factions = {
            int(row[0]): str(row[1])
            for row in self._db.execute("SELECT id, name FROM factions WHERE lower(name) <> 'none'")
        }
        if not updates.keys() <= known_factions.keys():
            raise StatError("Unknown faction")
        existing_table = {
            int(row[0]): int(row[1])
            for row in self._db.execute(
                """
                SELECT faction_id, reputation_amount
                FROM player_faction_reputation WHERE actor_id = ?
                """,
                (controller_id,),
            )
        }
        documents = self._actor_documents(controller_id)
        properties = documents["properties"]
        component = properties.get("FactionPlayerComponent")
        if component is not None and not isinstance(component, dict):
            raise StatError("FactionPlayerComponent has an unsupported structure")
        raw_entries = component.get("m_FactionDataArray") if component is not None else None
        if raw_entries is not None and not isinstance(raw_entries, list):
            raise StatError("FactionPlayerComponent faction data has an unsupported structure")
        entries = raw_entries if raw_entries is not None else []
        entries_by_name: dict[str, dict[str, Any]] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            faction = entry.get("Faction", {})
            name = faction.get("Name") if isinstance(faction, dict) else None
            if isinstance(name, str):
                entries_by_name[name.casefold()] = entry

        values: list[tuple[int, int, int]] = []
        properties_changed = False
        for faction_id, amount in updates.items():
            name = known_factions[faction_id]
            maximum = faction_reputation_maxima(name)[-1]
            if (
                isinstance(amount, bool)
                or int(amount) != amount
                or amount < -2_147_483_648
                or amount > maximum
            ):
                raise StatError(
                    f"{name} reputation must be a whole number no greater than {maximum:,}"
                )
            key = name.casefold()
            entry = entries_by_name.get(key)
            component_amount = entry.get("ReputationAmount") if entry is not None else None
            if existing_table.get(faction_id) is None and component_amount is None and amount == 0:
                continue
            values.append((controller_id, faction_id, int(amount)))
            if entry is None:
                if component is None:
                    component = {"m_FactionDataArray": entries}
                    properties["FactionPlayerComponent"] = component
                elif raw_entries is None:
                    component["m_FactionDataArray"] = entries
                    raw_entries = entries
                entry = {
                    "Faction": {"Name": name},
                    "ReputationAmount": int(amount),
                    "timestamp": time.time(),
                }
                entries.append(entry)
                entries_by_name[key] = entry
                properties_changed = True
            elif component_amount != amount:
                entry["ReputationAmount"] = int(amount)
                entry["timestamp"] = time.time()
                properties_changed = True
        table_changed = any(existing_table.get(fid) != amt for _cid, fid, amt in values)
        if table_changed or properties_changed:
            with self._db:
                if table_changed:
                    self._db.executemany(
                        """
                        INSERT INTO player_faction_reputation
                            (actor_id, faction_id, reputation_amount)
                        VALUES (?, ?, ?)
                        ON CONFLICT(actor_id, faction_id) DO UPDATE SET
                            reputation_amount = excluded.reputation_amount
                        """,
                        values,
                    )
                if properties_changed:
                    self._db.execute(
                        "UPDATE actors SET properties = jsonb(?) WHERE id = ?",
                        (json.dumps(properties, separators=(",", ":")), controller_id),
                    )
            self.dirty = True

    def carried_inventories(self, player_row_id: int) -> list[Inventory]:
        rows = self._db.execute(
            """
            SELECT inv.id, inv.inventory_type, inv.max_item_count, inv.max_item_volume,
                   CASE WHEN inv.actor_id = ps.player_pawn_id
                        THEN 'Character' ELSE 'Controller' END,
                   inv.actor_id
            FROM player_state AS ps
            JOIN inventories AS inv
              ON inv.actor_id IN (ps.player_pawn_id, ps.player_controller_id)
            WHERE ps.id = ? AND inv.inventory_type = 0
            ORDER BY CASE WHEN inv.actor_id = ps.player_pawn_id THEN 0 ELSE 1 END, inv.id
            """,
            (player_row_id,),
        ).fetchall()
        return [
            Inventory(
                inventory_id=int(row[0]),
                inventory_type=int(row[1]),
                max_item_count=None if row[2] is None else int(row[2]),
                max_item_volume=None if row[3] is None else float(row[3]),
                owner_kind=str(row[4]),
                owner_id=int(row[5]),
            )
            for row in rows
        ]

    def _table_has_columns(self, table: str, columns: set[str]) -> bool:
        exists = self._db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        if not exists:
            return False
        present = {str(row[1]) for row in self._db.execute(f'PRAGMA table_info("{table}")')}
        return columns <= present

    def journey_states(self, player_row_id: int) -> dict[str, JourneyState]:
        required = {
            "character_id",
            "story_node_id",
            "override_reward_block",
            "complete_condition_state",
            "reveal_condition_state",
            "has_pending_reward",
        }
        if not self._table_has_columns("journey_story_node", required):
            return {}
        rows = self._db.execute(
            """
            SELECT story_node_id, override_reward_block,
                   json(complete_condition_state), json(reveal_condition_state),
                   has_pending_reward
            FROM journey_story_node
            WHERE character_id = ?
            """,
            (player_row_id,),
        ).fetchall()

        def is_true(value: Any) -> bool:
            try:
                return json.loads(value) is True
            except (TypeError, json.JSONDecodeError):
                return False

        return {
            str(row[0]): JourneyState(
                node_id=str(row[0]),
                completed=is_true(row[2]),
                revealed=is_true(row[3]),
                reward_blocked=bool(row[1]),
                has_pending_reward=bool(row[4]),
            )
            for row in rows
        }

    def complete_journey_nodes(
        self,
        player_row_id: int,
        node_ids: list[str] | tuple[str, ...],
        reveal_ids: list[str] | tuple[str, ...] = (),
        reset_group: int = 1,
    ) -> tuple[int, int]:
        """Complete journey nodes and reveal their verified successors in memory.

        These statements mirror the game's SQLite completion/reveal helpers. They do not
        fabricate item rewards; reward delivery remains owned by the game.
        """

        required = {
            "character_id",
            "story_node_id",
            "override_reward_block",
            "complete_condition_state",
            "reveal_condition_state",
            "has_pending_reward",
            "metadata_state",
            "reset_group",
            "fail_condition_state",
        }
        if not self._table_has_columns("journey_story_node", required):
            raise JourneyError("This save does not contain editable quest progress")
        completed = tuple(dict.fromkeys(node_id for node_id in node_ids if node_id))
        revealed = tuple(
            dict.fromkeys(node_id for node_id in reveal_ids if node_id and node_id not in completed)
        )
        if not completed:
            raise JourneyError("Select at least one quest node to complete")
        if reset_group not in {1, 2}:
            raise JourneyError("Unsupported quest reset group")
        if any(not node_id.startswith("DA_") for node_id in (*completed, *revealed)):
            raise JourneyError("Refusing an invalid quest node identifier")

        complete_sql = """
            INSERT INTO journey_story_node(
                character_id, story_node_id, override_reward_block, has_pending_reward,
                complete_condition_state, reveal_condition_state, fail_condition_state,
                metadata_state, reset_group
            ) VALUES (?, ?, 0, 0, jsonb('true'), jsonb('true'), jsonb('{}'), jsonb('{}'), ?)
            ON CONFLICT(character_id, story_node_id) DO UPDATE SET
                complete_condition_state = excluded.complete_condition_state,
                reveal_condition_state = excluded.reveal_condition_state,
                fail_condition_state = excluded.fail_condition_state,
                metadata_state = excluded.metadata_state
        """
        reveal_sql = """
            INSERT INTO journey_story_node(
                character_id, story_node_id, override_reward_block, has_pending_reward,
                complete_condition_state, reveal_condition_state, fail_condition_state,
                metadata_state, reset_group
            ) VALUES (?, ?, 0, 0, jsonb('{}'), jsonb('true'), jsonb('{}'), jsonb('{}'), ?)
            ON CONFLICT(character_id, story_node_id) DO UPDATE SET
                reveal_condition_state = excluded.reveal_condition_state,
                metadata_state = excluded.metadata_state
        """
        with self._db:
            self._db.executemany(
                complete_sql,
                ((player_row_id, node_id, reset_group) for node_id in completed),
            )
            self._db.executemany(
                reveal_sql,
                ((player_row_id, node_id, reset_group) for node_id in revealed),
            )
        self.dirty = True
        return len(completed), len(revealed)

    def active_contracts(self, player_row_id: int) -> list[ActiveContract]:
        """Return accepted ContractItem entries from the player's contracts inventory."""
        rows = self._db.execute(
            """
            SELECT i.id, i.inventory_id, json(i.stats)
            FROM player_state AS ps
            JOIN inventories AS inv
              ON inv.actor_id IN (ps.player_pawn_id, ps.player_controller_id)
            JOIN items AS i
              ON i.inventory_id = inv.id
            WHERE ps.id = ?
              AND inv.inventory_type = ?
              AND i.template_id = 'ContractItem'
            ORDER BY i.position_index, i.id
            """,
            (player_row_id, CONTRACTS_INVENTORY_TYPE),
        ).fetchall()
        contracts: list[ActiveContract] = []
        for item_id, inventory_id, raw_stats in rows:
            name = "ContractItem"
            uid: int | None = None
            try:
                payload = json.loads(raw_stats) if raw_stats else {}
                stats_entry = payload.get("FContractItemStats")
                details = (
                    stats_entry[1]
                    if isinstance(stats_entry, list)
                    and len(stats_entry) > 1
                    and isinstance(stats_entry[1], dict)
                    else {}
                )
                contract_name = details.get("ContractName")
                if isinstance(contract_name, dict):
                    raw_name = contract_name.get("Name")
                    if isinstance(raw_name, str) and raw_name.strip():
                        name = raw_name.strip()
                raw_uid = details.get("ContractUid")
                if isinstance(raw_uid, int) and not isinstance(raw_uid, bool):
                    uid = raw_uid
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
            contracts.append(
                ActiveContract(
                    item_id=int(item_id),
                    inventory_id=int(inventory_id),
                    contract_name=name,
                    contract_uid=uid,
                )
            )
        return contracts

    def clear_active_contracts(
        self,
        player_row_id: int,
        item_ids: list[int] | tuple[int, ...] | None = None,
    ) -> int:
        """Delete active ContractItem rows and clear the tracked contract UID."""
        contracts = self.active_contracts(player_row_id)
        if item_ids is not None:
            allowed = set(item_ids)
            contracts = [contract for contract in contracts if contract.item_id in allowed]
        if not contracts:
            return 0

        pawn_id = self._player_actor_ids(player_row_id)["pawn"]
        properties = self._actor_documents(pawn_id)["properties"]
        coordinator = properties.get("ContractsCoordinatorComponent")
        clear_tracked = (
            isinstance(coordinator, dict)
            and isinstance(coordinator.get("m_TrackedContractItemUid"), str)
            and coordinator["m_TrackedContractItemUid"] != "!!itm#0"
        )
        if clear_tracked:
            coordinator["m_TrackedContractItemUid"] = "!!itm#0"

        with self._db:
            self._db.executemany(
                "DELETE FROM items WHERE id = ?",
                ((contract.item_id,) for contract in contracts),
            )
            if clear_tracked:
                self._db.execute(
                    "UPDATE actors SET properties = jsonb(?) WHERE id = ?",
                    (json.dumps(properties, separators=(",", ":")), pawn_id),
                )
        self.dirty = True
        return len(contracts)

    @staticmethod
    def _vehicle_name(actor_class: str, actor_name: str) -> str:
        combined = f"{actor_class} {actor_name}".casefold()
        known_names = (
            (("ornithoptertransport", "carrierornithopter"), "Carrier Ornithopter"),
            (("ornithoptermedium",), "Assault Ornithopter"),
            (("ornithopterlight",), "Scout Ornithopter"),
            (("sandbike", "onemangroundcar"), "Sandbike"),
            (("buggy",), "Buggy"),
        )
        for markers, label in known_names:
            if any(marker in combined for marker in markers):
                return label
        source = actor_name.strip("#") or actor_class.rsplit("/", 1)[-1]
        source = source.removeprefix("BP_").removesuffix("_C")
        words: list[str] = []
        current = ""
        for character in source.replace("_", " "):
            if current and character.isupper() and current[-1].islower():
                words.append(current)
                current = character
            elif character == " ":
                if current:
                    words.append(current)
                    current = ""
            else:
                current += character
        if current:
            words.append(current)
        return " ".join(words) or "Vehicle"

    def vehicle_inventories(self, player_row_id: int) -> list[Inventory]:
        """Return usable storage inventories belonging to the selected player's vehicles."""
        required = {
            "vehicles": {"id"},
            "permission_actor_rank": {"permission_actor_id", "player_id"},
            "permission_actor": {"actor_id", "actor_name"},
            "actors": {"id", "class"},
        }
        if any(not self._table_has_columns(table, columns) for table, columns in required.items()):
            return []

        actor_ids = self._player_actor_ids(player_row_id)
        possible_player_ids = sorted({player_row_id, *actor_ids.values()})
        placeholders = ", ".join("?" for _ in possible_player_ids)
        rows = self._db.execute(
            f"""
            SELECT DISTINCT inv.id, inv.inventory_type, inv.max_item_count,
                   inv.max_item_volume, v.id, coalesce(a.class, ''),
                   coalesce(pa.actor_name, '')
            FROM permission_actor_rank AS rank
            JOIN vehicles AS v ON v.id = rank.permission_actor_id
            JOIN actors AS a ON a.id = v.id
            JOIN inventories AS inv ON inv.actor_id = v.id
            LEFT JOIN permission_actor AS pa ON pa.actor_id = v.id
            WHERE rank.player_id IN ({placeholders})
              AND inv.inventory_type = 0
              AND coalesce(inv.max_item_count, 0) > 0
            ORDER BY v.id, inv.id
            """,
            possible_player_ids,
        ).fetchall()
        inventories: list[Inventory] = []
        for row in rows:
            owner_kind = self._vehicle_name(str(row[5]), str(row[6]))
            if owner_kind == "Carrier Ornithopter":
                continue
            inventories.append(
                Inventory(
                    inventory_id=int(row[0]),
                    inventory_type=int(row[1]),
                    max_item_count=int(row[2]),
                    max_item_volume=None if row[3] is None else float(row[3]),
                    owner_kind=owner_kind,
                    owner_id=int(row[4]),
                )
            )
        return inventories

    def inventory_items(self, inventory_id: int) -> list[InventoryItem]:
        rows = self._db.execute(
            """
            SELECT id, position_index, template_id, stack_size, quality_level, stats
            FROM items WHERE inventory_id = ? ORDER BY position_index, id
            """,
            (inventory_id,),
        ).fetchall()
        return [
            InventoryItem(
                item_id=int(row[0]),
                position_index=int(row[1]),
                template_id=str(row[2]),
                stack_size=int(row[3]),
                quality_level=int(row[4]),
                stats=str(row[5]),
            )
            for row in rows
        ]

    def item_augments(self, item_id: int) -> list[tuple[str, int]]:
        """Augments recorded on an item as (augment template ID, grade)."""
        row = self._db.execute("SELECT json(stats) FROM items WHERE id = ?", (item_id,)).fetchone()
        try:
            values = json.loads(row[0])["FAugmentedItemStats"][1]
            return [
                (str(name["Name"]), int(grade))
                for name, grade in zip(
                    values["AppliedAugments"], values["AppliedAugmentQualities"], strict=False
                )
            ]
        except (TypeError, KeyError, IndexError, ValueError, json.JSONDecodeError):
            return []

    def set_item_augments(
        self, item_id: int, augments: list[tuple[str, int, int | None]]
    ) -> None:
        """Replace an item's applied augments with (template ID, grade, stat count) entries.

        The layout matches augmented gear in a real save: names as {"Name": id}, grades, and
        one roll entry per stat with the maximum roll 1.0. An existing AugmentedItemHash (origin
        unknown) is kept as is.
        """
        row = self._db.execute("SELECT json(stats) FROM items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise InventoryError("Item no longer exists")
        try:
            payload = json.loads(row[0])
        except (TypeError, json.JSONDecodeError) as exc:
            raise InventoryError("Item data is invalid") from exc
        previous = payload.get("FAugmentedItemStats")
        values: dict[str, Any] = {}
        if isinstance(previous, list) and len(previous) > 1 and isinstance(previous[1], dict):
            values = previous[1]
        existing_rolls: dict[str, list[dict[str, Any]]] = {}
        prev_augments = values.get("AppliedAugments")
        prev_roll_data = values.get("AppliedAugmentRollData")
        if isinstance(prev_augments, list) and isinstance(prev_roll_data, list):
            for entry, roll in zip(prev_augments, prev_roll_data, strict=False):
                if (
                    isinstance(entry, dict)
                    and isinstance(entry.get("Name"), str)
                    and isinstance(roll, dict)
                ):
                    existing_rolls.setdefault(entry["Name"], []).append(dict(roll))

        roll_data: list[dict[str, Any]] = []
        for name, _, count in augments:
            if count is not None:
                roll_data.append({"StatRolls": [1.0] * count, "AppliedEffectIndices": []})
            else:
                preserved = existing_rolls.get(name)
                if preserved:
                    roll_data.append(preserved.pop(0))
                else:
                    roll_data.append({"StatRolls": [], "AppliedEffectIndices": []})

        values["AppliedAugments"] = [{"Name": name} for name, _, _ in augments]
        values["AppliedAugmentQualities"] = [int(grade) for _, grade, _ in augments]
        values["AppliedAugmentRollData"] = roll_data
        payload["FAugmentedItemStats"] = [[], values]
        encoded = json.dumps(payload, separators=(",", ":"))
        with self._db:
            self._db.execute("UPDATE items SET stats = ? WHERE id = ?", (encoded, item_id))
        self.dirty = True

    def purchased_keystones(self, player_row_id: int) -> set[str]:
        if not (
            self._table_has_columns(
                "purchased_specialization_keystones", {"player_id", "keystone_id"}
            )
            and self._table_has_columns("specialization_keystones_map", {"id", "name"})
        ):
            return set()
        controller_id = self._player_actor_ids(player_row_id)["controller"]
        rows = self._db.execute(
            """
            SELECT m.name FROM purchased_specialization_keystones p
            JOIN specialization_keystones_map m ON m.id = p.keystone_id WHERE p.player_id = ?
            """,
            (controller_id,),
        )
        return {str(r[0]) for r in rows}

    def unlock_keystones(self, player_row_id: int, names: list[str]) -> int:
        """Mark specialization perks as purchased; returns how many were newly added."""
        if not (
            self._table_has_columns(
                "purchased_specialization_keystones", {"player_id", "keystone_id"}
            )
            and self._table_has_columns("specialization_keystones_map", {"id", "name"})
        ):
            raise StatError("This save does not contain specialization perk tables")
        controller_id = self._player_actor_ids(player_row_id)["controller"]
        ids = {
            str(name): int(key)
            for key, name in self._db.execute("SELECT id, name FROM specialization_keystones_map")
        }
        unknown = [name for name in names if name not in ids]
        if unknown:
            raise StatError(f"This save does not know perk {unknown[0]}")
        before = self._db.total_changes
        with self._db:
            self._db.executemany(
                "INSERT OR IGNORE INTO purchased_specialization_keystones VALUES (?, ?)",
                [(controller_id, ids[name]) for name in names],
            )
        added = self._db.total_changes - before
        if added:
            self.dirty = True
        return added

    def research_states(self, player_row_id: int) -> dict[str, str]:
        """Research entries the pawn knows, as ItemKey -> 'Purchased' or 'NotPurchased'."""
        pawn_id = self._player_actor_ids(player_row_id)["pawn"]
        entries = self._research_entries(self._actor_documents(pawn_id)["properties"])
        return {str(entry["ItemKey"]): str(entry["UnlockedState"]) for entry in entries}

    @staticmethod
    def _research_entries(properties: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            entries = properties["TechKnowledgePlayerComponent"]["m_TechKnowledge"][
                "m_TechKnowledgeData"
            ]
        except (KeyError, TypeError) as exc:
            raise StatError("This save does not contain research data") from exc
        if not isinstance(entries, list):
            raise StatError("This save has unsupported research data")
        return entries

    def unlock_research(self, player_row_id: int, keys: list[str]) -> int:
        """Mark research entries Purchased; returns how many research entries changed.

        In a real save a purchased schematic (RCP_x) is also in the pawn's known-recipe list and
        a purchased building (BLD_x) is also in building_progression_learned_building_sets, so
        both are kept in step.
        """
        pawn_id = self._player_actor_ids(player_row_id)["pawn"]
        properties = self._actor_documents(pawn_id)["properties"]
        entries = self._research_entries(properties)
        known = {entry["ItemKey"]: entry for entry in entries}
        recipes = properties.setdefault("CraftingRecipesLibraryActorComponent", {}).setdefault(
            "m_KnownItemRecipes", []
        )
        known_recipes = {r.get("BaseRecipeId", {}).get("Name") for r in recipes}
        buildings: list[tuple[int, str]] = []
        changed = 0
        for key in dict.fromkeys(keys):
            entry = known.get(key)
            if entry is None:
                entries.append({"ItemKey": key, "UnlockedState": "Purchased", "bIsNewEntry": False})
                changed += 1
            elif entry.get("UnlockedState") != "Purchased":
                entry["UnlockedState"] = "Purchased"
                changed += 1
            if key.startswith("RCP_") and key[4:] not in known_recipes:
                recipes.append(
                    {
                        "BaseRecipeId": {"Name": key[4:]},
                        "m_QualityLevel": 0,
                        "m_bIsNew": False,
                        "m_NumberOfRecipeUses": 0,
                        "m_bIsLimitedUseRecipe": False,
                        "m_Source": "SchematicPickup",
                    }
                )
                changed += 1
            elif key.startswith("BLD_"):
                buildings.append((player_row_id, key[4:]))
        has_building_table = self._table_has_columns(
            "building_progression_learned_building_sets",
            {"character_id", "learned_building_set"},
        )
        buildings_added = 0
        if changed or (buildings and has_building_table):
            with self._db:
                if changed:
                    self._db.execute(
                        "UPDATE actors SET properties = jsonb(?) WHERE id = ?",
                        (json.dumps(properties, separators=(",", ":")), pawn_id),
                    )
                if buildings and has_building_table:
                    before = self._db.total_changes
                    self._db.executemany(
                        "INSERT OR IGNORE INTO building_progression_learned_building_sets "
                        "(character_id, learned_building_set) VALUES (?, ?)",
                        buildings,
                    )
                    buildings_added = self._db.total_changes - before
            if changed or buildings_added:
                self.dirty = True
        return changed

    def unlock_blueprints(
        self,
        player_row_id: int,
        recipe_ids: list[str] | tuple[str, ...],
        uses: int,
        *,
        quality_level: int = 0,
        group_keys: list[str] | tuple[str, ...] = (),
    ) -> tuple[int, int]:
        """Unhide blueprints in TechKnowledge and learn their recipes with ``uses`` count.

        Returns ``(tech_entries_changed, recipe_entries_changed)``.
        """
        if isinstance(uses, bool) or not isinstance(uses, int):
            raise StatError("Blueprints learned count must be a whole number")
        if not 1 <= uses <= MAX_BLUEPRINT_USES:
            raise StatError(
                f"Blueprints learned count must be between 1 and {MAX_BLUEPRINT_USES:,}"
            )
        if isinstance(quality_level, bool) or not isinstance(quality_level, int):
            raise StatError("Blueprint grade must be a whole number")
        if not 0 <= quality_level <= MAX_BLUEPRINT_QUALITY:
            raise StatError(f"Blueprint grade must be between 0 and {MAX_BLUEPRINT_QUALITY}")

        cleaned_recipes: list[str] = []
        seen_recipes: set[str] = set()
        for raw_id in recipe_ids:
            recipe_id = raw_id.strip()
            if not recipe_id:
                continue
            folded = recipe_id.casefold()
            if folded not in seen_recipes:
                seen_recipes.add(folded)
                cleaned_recipes.append(recipe_id)
        if not cleaned_recipes:
            raise StatError("Select at least one blueprint to unlock")

        cleaned_groups: list[str] = []
        seen_groups: set[str] = set()
        for raw_key in group_keys:
            group_key = raw_key.strip()
            if not group_key:
                continue
            folded = group_key.casefold()
            if folded not in seen_groups:
                seen_groups.add(folded)
                cleaned_groups.append(group_key)

        pawn_id = self._player_actor_ids(player_row_id)["pawn"]
        properties = self._actor_documents(pawn_id)["properties"]
        entries = self._research_entries(properties)
        known_tk = {
            str(entry["ItemKey"]).casefold(): entry
            for entry in entries
            if isinstance(entry, dict) and isinstance(entry.get("ItemKey"), str)
        }

        crafting = properties.get("CraftingRecipesLibraryActorComponent")
        if crafting is None:
            crafting = {}
            properties["CraftingRecipesLibraryActorComponent"] = crafting
        elif not isinstance(crafting, dict):
            raise StatError("Crafting recipe component has an unsupported structure")

        recipes = crafting.get("m_KnownItemRecipes")
        if recipes is None:
            recipes = []
            crafting["m_KnownItemRecipes"] = recipes
        elif not isinstance(recipes, list):
            raise StatError("Crafting known-recipes list has an unsupported structure")

        known_recipes: dict[tuple[str, int], dict[str, Any]] = {}
        for item in recipes:
            if not isinstance(item, dict):
                continue
            base = item.get("BaseRecipeId")
            name = base.get("Name") if isinstance(base, dict) else None
            if not isinstance(name, str) or not name:
                continue
            raw_quality = item.get("m_QualityLevel", 0)
            entry_quality = (
                int(raw_quality)
                if isinstance(raw_quality, int) and not isinstance(raw_quality, bool)
                else 0
            )
            known_recipes[(name.casefold(), entry_quality)] = item

        tech_changed = 0
        for tk_key in (*(f"RCP_{rid}" for rid in cleaned_recipes), *cleaned_groups):
            existing = known_tk.get(tk_key.casefold())
            if existing is None:
                new_entry = {
                    "ItemKey": tk_key,
                    "UnlockedState": "Purchased",
                    "bIsNewEntry": False,
                }
                entries.append(new_entry)
                known_tk[tk_key.casefold()] = new_entry
                tech_changed += 1
            elif existing.get("UnlockedState") != "Purchased":
                existing["UnlockedState"] = "Purchased"
                tech_changed += 1

        recipe_changed = 0
        for recipe_id in cleaned_recipes:
            key = (recipe_id.casefold(), quality_level)
            existing_recipe = known_recipes.get(key)
            if existing_recipe is None:
                new_recipe = {
                    "BaseRecipeId": {"Name": recipe_id},
                    "m_QualityLevel": quality_level,
                    "m_bIsNew": False,
                    "m_NumberOfRecipeUses": uses,
                    "m_bIsLimitedUseRecipe": True,
                    "m_Source": "SchematicPickup",
                }
                recipes.append(new_recipe)
                known_recipes[key] = new_recipe
                recipe_changed += 1
            elif (
                existing_recipe.get("m_NumberOfRecipeUses") != uses
                or existing_recipe.get("m_bIsLimitedUseRecipe") is not True
            ):
                existing_recipe["m_NumberOfRecipeUses"] = uses
                existing_recipe["m_bIsLimitedUseRecipe"] = True
                if not existing_recipe.get("m_Source"):
                    existing_recipe["m_Source"] = "SchematicPickup"
                recipe_changed += 1

        if tech_changed or recipe_changed:
            with self._db:
                self._db.execute(
                    "UPDATE actors SET properties = jsonb(?) WHERE id = ?",
                    (json.dumps(properties, separators=(",", ":")), pawn_id),
                )
            self.dirty = True
        return tech_changed, recipe_changed

    def character_overview(self, player_row_id: int) -> dict[str, str]:
        """Read-only facts about the character; entries missing from older saves are skipped."""
        actor_ids = self._player_actor_ids(player_row_id)
        overview: dict[str, str] = {}

        def query(sql: str, *args: Any) -> Any:
            try:
                row = self._db.execute(sql, args).fetchone()
            except sqlite3.Error:
                return None
            return row[0] if row else None

        name = query("SELECT character_name FROM player_state WHERE id = ?", player_row_id)
        if name is not None:
            overview["Character name"] = str(name)
        login = query("SELECT last_login_time FROM player_state WHERE id = ?", player_row_id)
        if login:
            when = datetime.fromtimestamp(int(login)).strftime("%Y-%m-%d %H:%M")
            overview["Last login"] = when
        counts = {
            "Schematics known (crafting)": (
                "known_recipes",
                None,
            ),
            "Learned building sets": (
                "SELECT COUNT(*) FROM building_progression_learned_building_sets "
                "WHERE character_id = ?",
                player_row_id,
            ),
            "Specialization perks bought": (
                "SELECT COUNT(*) FROM purchased_specialization_keystones WHERE player_id = ?",
                actor_ids["controller"],
            ),
            "Dungeons completed": (
                "SELECT COUNT(*) FROM dungeon_completion_players WHERE player_id = ?",
                player_row_id,
            ),
            "Map markers": (
                "SELECT COUNT(*) FROM player_markers WHERE player_id = ?",
                player_row_id,
            ),
        }
        properties = self._actor_documents(actor_ids["pawn"])["properties"]
        for label, (sql, arg) in counts.items():
            if sql == "known_recipes":
                recipes = self._path_value(
                    properties, ("CraftingRecipesLibraryActorComponent", "m_KnownItemRecipes")
                )
                value = len(recipes) if isinstance(recipes, list) else None
            else:
                value = query(sql, arg) if arg is not None else query(sql)
            if value is not None:
                overview[label] = f"{value:,}"
        custom = self._path_value(
            properties,
            ("CustomizationLibraryActorComponent", "m_UnlockedCustomizationSerializableList"),
        )
        ids = custom.get("m_UnlockedCustomizationIds") if isinstance(custom, dict) else None
        if isinstance(ids, list):
            overview["Customizations unlocked"] = f"{len(ids):,}"
        for label, path in (
            ("Contract upgrade level", ("ContractsCoordinatorComponent", "m_ContractUpgradeIndex")),
            (
                "Research upgrade step",
                ("TechKnowledgePlayerComponent", "m_NextTechTreeUpgradeIndex"),
            ),
        ):
            value = self._path_value(properties, path)
            if value is not None:
                overview[label] = str(value)
        return overview

    def stats_for_template(self, template_id: str) -> str | None:
        row = self._db.execute(
            "SELECT stats FROM items WHERE template_id = ? ORDER BY id DESC LIMIT 1",
            (template_id,),
        ).fetchone()
        return str(row[0]) if row else None

    def _inventory_limits(self, inventory_id: int) -> tuple[int | None, int]:
        row = self._db.execute(
            "SELECT max_item_count, inventory_type FROM inventories WHERE id = ?",
            (inventory_id,),
        ).fetchone()
        if not row:
            raise InventoryError("Inventory no longer exists")
        if row[1] != 0:
            raise InventoryError("Only item-storage inventories (type 0) can be edited")
        return (None if row[0] is None else int(row[0]), int(row[1]))

    def add_item(
        self,
        inventory_id: int,
        template_id: str,
        stack_size: int,
        stats: str,
        quality_level: int = 0,
    ) -> int:
        if not template_id.strip():
            raise InventoryError("Template ID is required")
        if stack_size <= 0:
            raise InventoryError("Stack size must be positive")
        if quality_level < 0:
            raise InventoryError("Quality level cannot be negative")
        try:
            json.loads(stats)
        except json.JSONDecodeError as exc:
            raise InventoryError("Item stats must be valid JSON") from exc

        max_count, _ = self._inventory_limits(inventory_id)
        occupied = {
            int(row[0])
            for row in self._db.execute(
                "SELECT position_index FROM items WHERE inventory_id = ?",
                (inventory_id,),
            )
        }
        if max_count is not None and max_count >= 0:
            position = next((slot for slot in range(max_count) if slot not in occupied), None)
            if position is None:
                raise InventoryError("The selected inventory has no free slot")
        else:
            position = max(occupied, default=-1) + 1

        row = self._db.execute("SELECT next_id FROM items_id_sequencer LIMIT 1").fetchone()
        if not row:
            raise SaveFormatError("items_id_sequencer is empty")
        max_item_id = int(self._db.execute("SELECT coalesce(max(id), 0) FROM items").fetchone()[0])
        item_id = max(int(row[0]), max_item_id + 1)
        with self._db:
            self._db.execute("UPDATE items_id_sequencer SET next_id = ?", (item_id + 1,))
            self._db.execute(
                """
                INSERT INTO items (
                    id, inventory_id, stack_size, position_index, template_id,
                    is_new, acquisition_time, stats, quality_level, volume_override
                ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, NULL)
                """,
                (
                    item_id,
                    inventory_id,
                    stack_size,
                    position,
                    template_id.strip(),
                    int(time.time()),
                    stats,
                    quality_level,
                ),
            )
        self.dirty = True
        return item_id

    def update_stack_size(self, item_id: int, stack_size: int) -> None:
        if stack_size <= 0:
            raise InventoryError("Stack size must be positive; use Remove for zero")
        with self._db:
            cursor = self._db.execute(
                "UPDATE items SET stack_size = ? WHERE id = ?",
                (stack_size, item_id),
            )
        if cursor.rowcount != 1:
            raise InventoryError("Item no longer exists")
        self.dirty = True

    def update_item_quality_level(self, item_id: int, quality_level: int) -> bool:
        """Set an item's quality grade (0-5); returns True if changed, False on no-op."""
        if isinstance(quality_level, bool) or not isinstance(quality_level, int):
            raise InventoryError(
                f"Grade must be a whole number between 0 and {MAX_BLUEPRINT_QUALITY}"
            )
        if not 0 <= quality_level <= MAX_BLUEPRINT_QUALITY:
            raise InventoryError(
                f"Grade must be a whole number between 0 and {MAX_BLUEPRINT_QUALITY}"
            )
        row = self._db.execute(
            "SELECT quality_level FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        if not row:
            raise InventoryError("Item no longer exists")
        if int(row[0]) == quality_level:
            return False
        with self._db:
            cursor = self._db.execute(
                "UPDATE items SET quality_level = ? WHERE id = ?",
                (quality_level, item_id),
            )
        if cursor.rowcount != 1:
            raise InventoryError("Item no longer exists")
        self.dirty = True
        return True

    def update_item_durability(
        self, item_id: int, current_durability: float, maximum_durability: float
    ) -> None:
        if isinstance(current_durability, bool) or isinstance(maximum_durability, bool):
            raise InventoryError("Durability must be numeric")
        current = float(current_durability)
        maximum = float(maximum_durability)
        if not math.isfinite(current) or not math.isfinite(maximum):
            raise InventoryError("Durability must be finite")
        if maximum <= 0:
            raise InventoryError("This item does not have editable durability")
        if current < 0 or current > maximum:
            raise InventoryError(f"Durability must be between 0 and {maximum:g}")

        row = self._db.execute("SELECT json(stats) FROM items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise InventoryError("Item no longer exists")
        try:
            payload = json.loads(row[0])
        except (TypeError, json.JSONDecodeError) as exc:
            raise InventoryError("Item durability data is invalid") from exc
        values = payload.get("FItemStackAndDurabilityStats")
        if not isinstance(values, list) or len(values) < 2 or not isinstance(values[1], dict):
            raise InventoryError("This item does not store editable durability data")
        values[1]["CurrentDurability"] = current
        encoded = json.dumps(payload, separators=(",", ":"))
        with self._db:
            cursor = self._db.execute("UPDATE items SET stats = ? WHERE id = ?", (encoded, item_id))
        if cursor.rowcount != 1:
            raise InventoryError("Item no longer exists")
        self.dirty = True

    def remove_item(self, item_id: int) -> None:
        child = self._db.execute(
            "SELECT id FROM inventories WHERE item_id = ? LIMIT 1", (item_id,)
        ).fetchone()
        if child:
            count = int(
                self._db.execute(
                    "SELECT count(*) FROM items WHERE inventory_id = ?", (child[0],)
                ).fetchone()[0]
            )
            if count:
                raise InventoryError("Refusing to remove a container item that still has contents")
        with self._db:
            cursor = self._db.execute("DELETE FROM items WHERE id = ?", (item_id,))
        if cursor.rowcount != 1:
            raise InventoryError("Item no longer exists")
        self.dirty = True

    @staticmethod
    def _validate_packed(packed: bytes) -> None:
        _, raw = unpack_save(packed)
        db = sqlite3.connect(":memory:")
        try:
            db.deserialize(raw)
            DuneSave._validate_database(db)
        finally:
            db.close()

    @staticmethod
    def _write_atomic_text(
        target: Path, content: str, backup_directory: Path, stamp: str
    ) -> None:
        if target.exists():
            backup_directory.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, backup_directory / f"{target.name}.backup-{stamp}")
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                prefix=f".{target.name}.",
                suffix=".tmp",
                dir=target.parent,
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()

    def _sync_solo_metadata(
        self, target: Path, backup_directory: Path, stamp: str
    ) -> None:
        solo_dir = target.parent / "SOLO"
        if self._pending_solo_name is not None:
            char_data = solo_dir / "CharacterData.json"
            if char_data.is_file():
                try:
                    payload = json.loads(char_data.read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError):
                    payload = None
                if (
                    isinstance(payload, dict)
                    and payload.get("CharacterName") != self._pending_solo_name
                ):
                    payload["CharacterName"] = self._pending_solo_name
                    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                    self._write_atomic_text(char_data, encoded, backup_directory, stamp)
            self._pending_solo_name = None

        if self._pending_solo_level is not None:
            level_file = solo_dir / "Level.json"
            if level_file.is_file():
                self._write_atomic_text(
                    level_file, str(self._pending_solo_level), backup_directory, stamp
                )
            self._pending_solo_level = None

    def save(self, destination: Path | str | None = None) -> Path | None:
        target = Path(destination).resolve() if destination else self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        if target == self.path:
            current = self.path.read_bytes()
            if hashlib.sha256(current).digest() != self._source_digest:
                raise SaveChangedError(
                    "The save changed on disk after it was opened. "
                    "Reopen it instead of overwriting it."
                )

        if self._db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise SaveError("Refusing to save because SQLite quick_check failed")
        packed = pack_save(self._db.serialize(), self._tag)
        self._validate_packed(packed)

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup_directory = target.parent / "Save Editor Backups"
        backup: Path | None = None
        if target.exists():
            backup_directory.mkdir(parents=True, exist_ok=True)
            backup = backup_directory / f"{target.name}.backup-{stamp}"
            shutil.copy2(target, backup)

        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix=f".{target.name}.", suffix=".tmp", dir=target.parent, delete=False
            ) as handle:
                temporary = Path(handle.name)
                handle.write(packed)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()

        self._sync_solo_metadata(target, backup_directory, stamp)
        self.path = target
        self._source_digest = hashlib.sha256(packed).digest()
        self.dirty = False
        return backup
