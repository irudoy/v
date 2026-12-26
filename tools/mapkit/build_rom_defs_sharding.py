"""Exact-code sibling deduplication and sharded pack I/O for JSON ROM definitions."""

from __future__ import annotations

import json
import os
import re
import tempfile
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from romcore import rom_defs_pack

from tools.mapkit import definition_model

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_VERSION = rom_defs_pack.SCHEMA_VERSION
SHARDED_PACK_FORMAT = rom_defs_pack.SHARDED_PACK_FORMAT
GENERATOR_ID = "tools/mapkit/build_rom_defs.py"


def _resolve_family_inheritance(
    active: list[str],
    canonical: str,
    by_xmlid: Mapping[str, dict[str, Any]],
    inherited_from: dict[str, str],
) -> None:
    bases: list[str] = []
    for member in active:
        member_entry = by_xmlid[member]
        if member == canonical:
            bases.append(member)
            continue
        matched_base = next(
            (
                base_id
                for base_id in bases
                if base_id not in inherited_from
                and member_entry["tables"] == by_xmlid[base_id]["tables"]
            ),
            None,
        )
        if matched_base is not None:
            inherited_from[member] = matched_base
        else:
            bases.append(member)


def _deduplicate_exact_code_siblings(
    roms: list[dict[str, Any]],
    *,
    homology_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Deduplicate 100%-identical ``tables`` across exact-code siblings (single-hop)."""
    families = definition_model.load_exact_code_families(homology_path)
    by_xmlid = {entry["rom_id"]["xmlid"]: entry for entry in roms}

    inherited_from: dict[str, str] = {}
    seen_families: set[str] = set()
    for entry in roms:
        xmlid = entry["rom_id"]["xmlid"]
        info = families.get(xmlid)
        if info is None:
            continue
        family_name, canonical, ordered = info
        if family_name in seen_families:
            continue
        seen_families.add(family_name)

        active = [m for m in ordered if m in by_xmlid]
        _resolve_family_inheritance(active, canonical, by_xmlid, inherited_from)

    deduped: list[dict[str, Any]] = []
    for entry in roms:
        xmlid = entry["rom_id"]["xmlid"]
        base_id = inherited_from.get(xmlid)
        if base_id is None:
            deduped.append(entry)
            continue
        compact = {k: v for k, v in entry.items() if k != "tables"}
        compact["inherits_tables_from"] = base_id
        deduped.append(compact)
    return deduped


def load_rom_layout_map(homology_path: Path | None = None) -> dict[str, str]:
    """Map each ROM xmlid to its layout id from ``rom-images/homology.toml``."""
    path = ROOT / "rom-images" / "homology.toml" if homology_path is None else Path(homology_path)
    if not path.is_file():
        return {}
    doc = tomllib.loads(path.read_text(encoding="utf-8"))
    mapping: dict[str, str] = {}
    for family in (doc.get("family") or {}).values():
        layouts = family.get("layouts") or {}
        if not isinstance(layouts, dict) or not layouts:
            continue
        if len(layouts) == 1:
            layout_id = str(next(iter(layouts)))
            for member in family.get("members") or ():
                mapping[str(member)] = layout_id
        else:
            for layout_id, layout_members in layouts.items():
                members = (
                    (layout_members,) if isinstance(layout_members, str) else tuple(layout_members)
                )
                for member in members:
                    mapping[str(member)] = str(layout_id)
    return mapping


_load_rom_layout_map = load_rom_layout_map


def _dump_compact_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=True) + "\n"


def build_sharded_pack(
    pack: Mapping[str, Any],
    *,
    homology_path: Path | None = None,
) -> dict[str, str]:
    """Split a built ROM definition pack into deterministic ``sharded-v1`` files.

    Returns ``{filename: json_text}`` containing ``index.json``, one
    ``<layout>.romdef.json`` shard per layout, and ``supersessions.romdef.json``
    when supersessions are present.
    """
    roms = pack.get("roms") or []
    if not isinstance(roms, list) or not roms:
        raise ValueError("definition pack contains no 'roms' entries")
    schema_version = int(pack.get("schema_version", SCHEMA_VERSION))
    generated_by = pack.get("generated_by") or GENERATOR_ID
    supersessions = pack.get("supersessions") or {}

    layout_map = _load_rom_layout_map(homology_path)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for entry in roms:
        xmlid = str(entry["rom_id"]["xmlid"]).strip()
        raw_key = layout_map.get(xmlid)
        if raw_key is None or not raw_key:
            raw_key = str(entry.get("inherits_tables_from") or xmlid)
        key = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_key.strip()).lower()
        if not key or key in ("supersessions", "index"):
            raise ValueError(f"invalid layout shard key {key!r} for ROM {xmlid!r}")
        grouped.setdefault(key, []).append(entry)

    files: dict[str, str] = {}
    shards_manifest: list[dict[str, Any]] = []
    for key in sorted(grouped):
        shard_file = f"{key}{rom_defs_pack.ROMDEF_SUFFIX}"
        shard_roms = grouped[key]
        shard_payload = {
            "schema_version": schema_version,
            "generated_by": generated_by,
            "roms": shard_roms,
        }
        files[shard_file] = _dump_compact_json(shard_payload)
        shards_manifest.append(
            {
                "file": shard_file,
                "roms": [entry["rom_id"]["xmlid"] for entry in shard_roms],
            }
        )

    sup_file: str | None = None
    if supersessions:
        sup_file = rom_defs_pack.SUPERSESSIONS_FILENAME
        sup_payload = {
            "schema_version": schema_version,
            "generated_by": generated_by,
            "supersessions": supersessions,
        }
        files[sup_file] = _dump_compact_json(sup_payload)

    index_payload: dict[str, Any] = {
        "schema_version": schema_version,
        "pack_format": SHARDED_PACK_FORMAT,
        "generated_by": generated_by,
        "shards": shards_manifest,
    }
    if sup_file is not None:
        index_payload["supersessions_file"] = sup_file

    # Validate the generated index before returning.
    rom_defs_pack.parse_sharded_index(index_payload)
    files[rom_defs_pack.INDEX_FILENAME] = _dump_compact_json(index_payload)
    return files


def check_sharded_pack(output_dir: Path, expected_files: Mapping[str, str]) -> list[str]:
    """Compare ``output_dir`` against ``expected_files`` and return failure descriptions."""
    if not output_dir.is_dir():
        return [f"missing directory {output_dir}"]
    failures: list[str] = []
    existing_names: set[str] = set()
    for entry in sorted(output_dir.iterdir(), key=lambda p: p.name):
        if entry.name.startswith("._"):
            continue
        if entry.is_symlink() or not entry.is_file():
            failures.append(f"unexpected non-file entry {entry.name}")
            continue
        existing_names.add(entry.name)
    failures.extend(f"stale file {stale}" for stale in sorted(existing_names - set(expected_files)))
    for name, expected_text in sorted(expected_files.items()):
        target = output_dir / name
        if not target.is_file() or target.is_symlink():
            failures.append(f"missing {name}")
            continue
        current = target.read_text(encoding="utf-8")
        if current != expected_text:
            failures.append(f"out of date: {name}")
    return failures


def write_sharded_pack(output_dir: Path, expected_files: Mapping[str, str]) -> tuple[int, int]:
    """Write ``expected_files`` into ``output_dir`` atomically and prune stale shards.

    Only rewrites files whose bytes changed. Returns ``(written_count, total_bytes)``.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    written = 0
    total_bytes = 0
    for name, text in sorted(expected_files.items()):
        data = text.encode("utf-8")
        total_bytes += len(data)
        target = output_dir / name
        if target.is_file() and not target.is_symlink() and target.read_bytes() == data:
            continue
        fd, tmp_name = tempfile.mkstemp(dir=output_dir, prefix=f".{name}.")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            tmp_path.chmod(0o644)
            tmp_path.replace(target)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink()
            raise
        written += 1

    for entry in sorted(output_dir.iterdir(), key=lambda p: p.name):
        if entry.name.startswith("._") or entry.name in expected_files:
            continue
        if entry.is_file() or entry.is_symlink():
            entry.unlink()
    return written, total_bytes
