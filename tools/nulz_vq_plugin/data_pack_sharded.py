"""Sharded ROM definition index validation and document merge helpers for ``VqDataPack``."""

from __future__ import annotations

from typing import Any

_DEFAULT_ROM_DEFS_INDEX = "index.json"
_SHARDED_PACK_FORMAT = "sharded-v1"


def validate_shard_filename(raw: object, *, field_name: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"sharded index {field_name} must be a non-empty filename string")
    name = raw.strip()
    if (
        "/" in name
        or "\\" in name
        or name in (".", "..")
        or ".." in name
        or name.startswith("._")
        or not name.endswith(".json")
    ):
        raise ValueError(
            f"sharded index {field_name} must be a plain .json filename without "
            f"path traversal, got {raw!r}"
        )
    return name


def _parse_shard_entry(
    idx: int,
    entry: object,
    *,
    source_label: str,
    seen_files: set[str],
    seen_roms: set[str],
) -> tuple[str, tuple[str, ...]]:
    if not isinstance(entry, dict):
        raise ValueError(f"{source_label}: shards[{idx}] must be an object")  # noqa: TRY004
    fname = validate_shard_filename(entry.get("file"), field_name=f"shards[{idx}].file")
    if fname in seen_files:
        raise ValueError(f"{source_label}: duplicate shard file {fname!r}")
    seen_files.add(fname)
    raw_roms = entry.get("roms")
    if not isinstance(raw_roms, list) or not raw_roms:
        raise ValueError(
            f"{source_label}: shards[{idx}] ({fname}) must list a non-empty 'roms' array"
        )
    shard_roms: list[str] = []
    for item in raw_roms:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{source_label}: invalid ROM id {item!r} in {fname}")
        xmlid = item.strip()
        norm = xmlid.upper()
        if norm in seen_roms:
            raise ValueError(f"{source_label}: duplicate ROM {xmlid!r} across shards")
        seen_roms.add(norm)
        shard_roms.append(xmlid)
    return fname, tuple(shard_roms)


def parse_sharded_index_doc(
    doc: object, *, source_label: str = _DEFAULT_ROM_DEFS_INDEX
) -> tuple[list[tuple[str, tuple[str, ...]]], str | None]:
    """Validate a ``sharded-v1`` index document and return ``(shards, supersessions_file)``."""
    if not isinstance(doc, dict):
        raise ValueError(f"{source_label}: sharded index root must be a JSON object")  # noqa: TRY004
    ver = doc.get("schema_version")
    if not isinstance(ver, int) or isinstance(ver, bool) or ver != 1:
        raise ValueError(f"{source_label}: unsupported schema_version {ver!r} (expected 1)")
    if doc.get("pack_format") != _SHARDED_PACK_FORMAT:
        raise ValueError(
            f"{source_label}: unsupported pack_format {doc.get('pack_format')!r} "
            f"(expected {_SHARDED_PACK_FORMAT!r})"
        )
    raw_shards = doc.get("shards")
    if not isinstance(raw_shards, list) or not raw_shards:
        raise ValueError(f"{source_label}: sharded index must contain non-empty 'shards'")
    seen_files: set[str] = set()
    seen_roms: set[str] = set()
    shards = [
        _parse_shard_entry(
            idx,
            entry,
            source_label=source_label,
            seen_files=seen_files,
            seen_roms=seen_roms,
        )
        for idx, entry in enumerate(raw_shards)
    ]

    sup_raw = doc.get("supersessions_file")
    sup_file: str | None = None
    if sup_raw is not None:
        sup_file = validate_shard_filename(sup_raw, field_name="supersessions_file")
        if sup_file in seen_files:
            raise ValueError(
                f"{source_label}: supersessions_file {sup_file!r} collides with a ROM shard"
            )
    return shards, sup_file


def _merge_rom_entries(
    roms: object,
    merged_roms: list[Any],
    seen_xmlids: set[str],
) -> None:
    if roms is None:
        return
    if not isinstance(roms, list):
        raise ValueError("split ROM definition 'roms' must be a list")  # noqa: TRY004
    for entry in roms:
        if not isinstance(entry, dict) or not isinstance(entry.get("rom_id"), dict):
            raise ValueError(  # noqa: TRY004
                "split ROM definition entry must be an object with 'rom_id'"
            )
        xmlid = str(entry["rom_id"].get("xmlid") or "").strip()
        if not xmlid:
            raise ValueError("split ROM definition entry is missing 'rom_id.xmlid'")
        norm_id = xmlid.upper()
        if norm_id in seen_xmlids:
            raise ValueError(f"duplicate ROM definition for {xmlid!r} across split ROM defs")
        seen_xmlids.add(norm_id)
        merged_roms.append(entry)


def _merge_supersessions(sup: object, merged_supersessions: dict[str, Any]) -> None:
    if sup is None:
        return
    if not isinstance(sup, dict):
        raise ValueError("split ROM definition 'supersessions' must be a dict")  # noqa: TRY004
    for key, value in sup.items():
        if key in merged_supersessions and merged_supersessions[key] != value:
            raise ValueError(f"conflicting supersession entry for {key!r} across split ROM defs")
        merged_supersessions[key] = value


def merge_rom_defs_documents(docs: list[Any]) -> dict[str, Any]:
    """Merge split ``*.romdef.json`` pack documents into one combined dict (fail-closed)."""
    if not docs:
        raise ValueError("cannot merge empty list of ROM definition documents")
    generated_by: str | None = None
    merged_roms: list[Any] = []
    seen_xmlids: set[str] = set()
    merged_supersessions: dict[str, Any] = {}
    for idx, doc in enumerate(docs):
        if not isinstance(doc, dict):
            raise ValueError(  # noqa: TRY004
                f"split ROM definition document #{idx} root must be a JSON object "
                f"(got {type(doc).__name__})"
            )
        ver = doc.get("schema_version")
        if not isinstance(ver, int) or isinstance(ver, bool) or ver != 1:
            raise ValueError(
                f"unsupported schema_version in split ROM definition document #{idx}: "
                f"{ver!r} (expected 1)"
            )
        gen = doc.get("generated_by")
        if generated_by is None and isinstance(gen, str):
            generated_by = gen
        _merge_rom_entries(doc.get("roms"), merged_roms, seen_xmlids)
        _merge_supersessions(doc.get("supersessions"), merged_supersessions)
    result: dict[str, Any] = {"schema_version": 1}
    if generated_by is not None:
        result["generated_by"] = generated_by
    result["roms"] = merged_roms
    result["supersessions"] = merged_supersessions
    return result


__all__ = [
    "merge_rom_defs_documents",
    "parse_sharded_index_doc",
    "validate_shard_filename",
]
