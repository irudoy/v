"""Lightweight reader and single-hop resolver for ``defs/vq-rom-defs.json``."""

from __future__ import annotations

from collections.abc import Mapping
import copy
from functools import lru_cache
import json
from pathlib import Path
from types import MappingProxyType


def _freeze(value):
    """Recursively freeze dicts/lists so cached pack entries cannot be mutated."""
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def resolve_pack_roms(document: Mapping) -> dict[str, dict]:
    """Return ``{xmlid: resolved_rom_entry}`` with single-hop ``inherits_tables_from`` resolved.

    Returned entries are deep-copied so neither sibling ROMs nor the caller's
    input document share mutable state. Fails closed on missing base ROMs,
    self-inheritance, multi-hop chains, or siblings that declare both
    ``inherits_tables_from`` and non-empty ``tables``.
    """
    if not isinstance(document, Mapping):
        raise ValueError("definition pack root must be a JSON object")
    raw_roms = document.get("roms")
    if not isinstance(raw_roms, list):
        raise ValueError("definition pack 'roms' must be a list")

    by_key: dict[str, Mapping] = {}
    for entry in raw_roms:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("rom_id"), Mapping):
            raise ValueError("ROM definition entry must be an object with 'rom_id'")
        xmlid = str(entry["rom_id"].get("xmlid") or "").strip()
        if not xmlid:
            raise ValueError("ROM definition entry is missing 'rom_id.xmlid'")
        key = xmlid.upper()
        if key in by_key:
            raise ValueError(f"duplicate ROM definition entry for {xmlid!r}")
        by_key[key] = entry

    resolved: dict[str, dict] = {}
    for entry in raw_roms:
        xmlid = str(entry["rom_id"]["xmlid"]).strip()
        inherits_raw = entry.get("inherits_tables_from")
        if inherits_raw is None:
            if not isinstance(entry.get("tables"), list):
                raise ValueError(
                    f"ROM {xmlid!r} without 'inherits_tables_from' must provide 'tables' list"
                )
            resolved[xmlid] = copy.deepcopy(dict(entry))
            continue

        if not isinstance(inherits_raw, str) or not inherits_raw.strip():
            raise ValueError(
                f"ROM {xmlid!r} 'inherits_tables_from' must be a non-empty string"
            )
        base_id = inherits_raw.strip()
        raw_tables = entry.get("tables")
        if raw_tables is not None and not isinstance(raw_tables, list):
            raise ValueError(
                f"ROM {xmlid!r} 'tables' must be a list, got {type(raw_tables).__name__}"
            )
        if raw_tables:
            raise ValueError(
                f"ROM {xmlid!r} cannot specify both 'inherits_tables_from' "
                f"({base_id!r}) and non-empty 'tables'"
            )
        base_key = base_id.upper()
        if base_key == xmlid.upper():
            raise ValueError(f"ROM {xmlid!r} cannot inherit tables from itself")
        base_entry = by_key.get(base_key)
        if base_entry is None:
            raise ValueError(
                f"ROM {xmlid!r} inherits tables from unknown base {base_id!r}"
            )
        if base_entry.get("inherits_tables_from") is not None:
            raise ValueError(
                f"ROM {xmlid!r} cannot inherit tables from {base_id!r}, "
                f"which itself declares 'inherits_tables_from'"
            )
        if not isinstance(base_entry.get("tables"), list):
            raise ValueError(
                f"base ROM {base_id!r} for {xmlid!r} has no 'tables' list"
            )
        merged = {
            k: copy.deepcopy(v)
            for k, v in entry.items()
            if k != "inherits_tables_from"
        }
        merged["tables"] = copy.deepcopy(base_entry["tables"])
        resolved[xmlid] = merged
    return resolved


@lru_cache(maxsize=8)
def _load_cached(path_str: str, mtime_ns: int, size: int) -> Mapping[str, Mapping]:
    document = json.loads(Path(path_str).read_text(encoding="utf-8"))
    return _freeze(resolve_pack_roms(document))


def load_resolved_pack(path: Path | str) -> Mapping[str, Mapping]:
    """Load and resolve a JSON definition pack as read-only mappings, cached per revision."""
    resolved_path = Path(path).resolve()
    stat = resolved_path.stat()
    return _load_cached(str(resolved_path), stat.st_mtime_ns, stat.st_size)
