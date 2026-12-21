"""Lightweight reader and single-hop resolver for ROM definition packs.

Supports both the sharded ``sharded-v1`` directory pack (``defs/rom-defs/``
with ``index.json``, ``<layout>.romdef.json`` shards, and
``supersessions.romdef.json``) and legacy single-file JSON definition packs.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
import copy
from functools import lru_cache
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

SCHEMA_VERSION = 1
SHARDED_PACK_FORMAT = "sharded-v1"
INDEX_FILENAME = "index.json"
SUPERSESSIONS_FILENAME = "supersessions.romdef.json"
ROMDEF_SUFFIX = ".romdef.json"


def _freeze(value: Any) -> Any:
    """Recursively freeze dicts/lists so cached pack entries cannot be mutated."""
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def unfreeze(value: Any) -> Any:
    """Convert frozen ``MappingProxyType``/tuple structures back to plain dict/list."""
    if isinstance(value, Mapping):
        return {k: unfreeze(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [unfreeze(item) for item in value]
    return copy.deepcopy(value)


def _validate_shard_filename(raw: Any, *, field_name: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(
            f"sharded index {field_name} must be a non-empty filename string"
        )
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


def parse_sharded_index(
    document: Mapping[str, Any], *, source_label: str = INDEX_FILENAME
) -> tuple[
    tuple[tuple[str, tuple[str, ...]], ...],
    str | None,
    dict[str, str],
    dict[str, str],
]:
    """Validate a ``sharded-v1`` index document (fail-closed).

    Returns ``(shards, supersessions_file, rom_to_shard_exact, rom_to_shard_upper)``
    where ``shards`` is ``((filename, (xmlid, ...)), ...)`` in manifest order,
    ``rom_to_shard_exact`` maps exact declared ``xmlid`` -> shard filename in
    manifest order, and ``rom_to_shard_upper`` maps ``xmlid.upper()`` -> shard filename.
    """
    if not isinstance(document, Mapping):
        raise ValueError(f"{source_label}: sharded index root must be a JSON object")
    version = document.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool) or version != SCHEMA_VERSION:
        raise ValueError(
            f"{source_label}: unsupported definition pack schema_version {version!r}, "
            f"expected {SCHEMA_VERSION}"
        )
    if document.get("pack_format") != SHARDED_PACK_FORMAT:
        raise ValueError(
            f"{source_label}: unsupported pack_format {document.get('pack_format')!r}, "
            f"expected {SHARDED_PACK_FORMAT!r}"
        )
    raw_shards = document.get("shards")
    if not isinstance(raw_shards, list) or not raw_shards:
        raise ValueError(
            f"{source_label}: sharded index must contain a non-empty 'shards' array"
        )

    shards: list[tuple[str, tuple[str, ...]]] = []
    seen_files: set[str] = set()
    rom_to_shard_exact: dict[str, str] = {}
    rom_to_shard_upper: dict[str, str] = {}
    for idx, entry in enumerate(raw_shards):
        if not isinstance(entry, Mapping):
            raise ValueError(f"{source_label}: shards[{idx}] must be an object")
        filename = _validate_shard_filename(
            entry.get("file"), field_name=f"shards[{idx}].file"
        )
        if filename in seen_files:
            raise ValueError(f"{source_label}: duplicate shard file {filename!r}")
        seen_files.add(filename)
        raw_roms = entry.get("roms")
        if not isinstance(raw_roms, list) or not raw_roms:
            raise ValueError(
                f"{source_label}: shards[{idx}] ({filename}) must list a non-empty 'roms' array"
            )
        shard_roms: list[str] = []
        for rom_item in raw_roms:
            if not isinstance(rom_item, str) or not rom_item.strip():
                raise ValueError(
                    f"{source_label}: shards[{idx}] ({filename}) contains invalid ROM id {rom_item!r}"
                )
            xmlid = rom_item.strip()
            norm = xmlid.upper()
            if norm in rom_to_shard_upper:
                raise ValueError(
                    f"{source_label}: duplicate ROM {xmlid!r} across shards "
                    f"({rom_to_shard_upper[norm]!r} and {filename!r})"
                )
            rom_to_shard_exact[xmlid] = filename
            rom_to_shard_upper[norm] = filename
            shard_roms.append(xmlid)
        shards.append((filename, tuple(shard_roms)))

    sup_raw = document.get("supersessions_file")
    sup_file: str | None = None
    if sup_raw is not None:
        sup_file = _validate_shard_filename(sup_raw, field_name="supersessions_file")
        if sup_file in seen_files:
            raise ValueError(
                f"{source_label}: supersessions_file {sup_file!r} collides with a ROM shard"
            )

    raw_rom_map = document.get("roms")
    if raw_rom_map is not None:
        if not isinstance(raw_rom_map, Mapping):
            raise ValueError(
                f"{source_label}: optional 'roms' index map must be an object"
            )
        index_keys = {str(k).strip().upper() for k in raw_rom_map}
        if index_keys != set(rom_to_shard_upper):
            raise ValueError(
                f"{source_label}: 'roms' index keys disagree with 'shards' ROM declarations"
            )
        for xmlid_key, meta in raw_rom_map.items():
            if not isinstance(meta, Mapping):
                raise ValueError(
                    f"{source_label}: roms[{xmlid_key!r}] must be an object"
                )
            declared_shard = _validate_shard_filename(
                meta.get("shard"), field_name=f"roms[{xmlid_key!r}].shard"
            )
            norm = str(xmlid_key).strip().upper()
            if rom_to_shard_upper.get(norm) != declared_shard:
                raise ValueError(
                    f"{source_label}: roms[{xmlid_key!r}].shard ({declared_shard!r}) "
                    f"disagrees with shards entry ({rom_to_shard_upper.get(norm)!r})"
                )

    return tuple(shards), sup_file, rom_to_shard_exact, rom_to_shard_upper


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


def _is_sharded_index_doc(document: Any) -> bool:
    return (
        isinstance(document, Mapping)
        and document.get("pack_format") == SHARDED_PACK_FORMAT
    )


def _resolve_index_path(path: Path) -> Path | None:
    """Return the ``index.json`` path when ``path`` refers to a sharded pack."""
    if path.is_dir():
        index_path = path / INDEX_FILENAME
        if index_path.is_symlink() or not index_path.is_file():
            raise FileNotFoundError(
                f"sharded definition pack directory {path} is missing {INDEX_FILENAME}"
            )
        return index_path
    return None


def _parse_shard_raw(
    shard_path: Path, expected_roms: tuple[str, ...]
) -> dict[str, dict[str, Any]]:
    if shard_path.is_symlink() or not shard_path.is_file():
        raise FileNotFoundError(
            f"sharded definition pack missing shard {shard_path.name!r}"
        )
    doc = json.loads(shard_path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"shard {shard_path.name!r} root must be a JSON object")
    ver = doc.get("schema_version")
    if not isinstance(ver, int) or isinstance(ver, bool) or ver != SCHEMA_VERSION:
        raise ValueError(
            f"shard {shard_path.name!r}: unsupported schema_version {ver!r}, "
            f"expected {SCHEMA_VERSION}"
        )
    raw_roms = doc.get("roms")
    if not isinstance(raw_roms, list) or not raw_roms:
        raise ValueError(f"shard {shard_path.name!r} must contain a non-empty 'roms' list")

    by_upper: dict[str, dict[str, Any]] = {}
    for entry in raw_roms:
        if not isinstance(entry, dict) or not isinstance(entry.get("rom_id"), dict):
            raise ValueError(
                f"shard {shard_path.name!r}: ROM entry must be an object with 'rom_id'"
            )
        xmlid = str(entry["rom_id"].get("xmlid") or "").strip()
        if not xmlid:
            raise ValueError(
                f"shard {shard_path.name!r}: ROM entry is missing 'rom_id.xmlid'"
            )
        key = xmlid.upper()
        if key in by_upper:
            raise ValueError(
                f"shard {shard_path.name!r}: duplicate ROM entry {xmlid!r}"
            )
        by_upper[key] = entry

    expected_upper = {r.upper() for r in expected_roms}
    if set(by_upper) != expected_upper:
        actual_ids = [str(e["rom_id"]["xmlid"]).strip() for e in raw_roms]
        raise ValueError(
            f"shard {shard_path.name!r} ROM set {actual_ids!r} differs from "
            f"index declaration {list(expected_roms)!r}"
        )
    return by_upper


@lru_cache(maxsize=64)
def _load_shard_raw_cached(
    shard_path_str: str,
    mtime_ns: int,
    size: int,
    expected_roms: tuple[str, ...],
) -> Mapping[str, Mapping]:
    raw_by_upper = _parse_shard_raw(Path(shard_path_str), expected_roms)
    return _freeze(raw_by_upper)


class _ShardedRomDefsPack(Mapping[str, Mapping]):
    """Lazy, read-only mapping over a ``sharded-v1`` ROM definition directory.

    Reads only ``index.json`` at construction time. Individual layout shards
    are loaded and cached on first lookup of a ROM belonging to that shard.
    """

    def __init__(
        self,
        base_dir: Path,
        shards: tuple[tuple[str, tuple[str, ...]], ...],
        rom_to_shard_exact: dict[str, str],
        rom_to_shard_upper: dict[str, str],
    ) -> None:
        self._base_dir = base_dir
        self._shard_expected = dict(shards)
        self._rom_to_shard_exact = rom_to_shard_exact
        self._rom_to_shard_upper = rom_to_shard_upper

    def __len__(self) -> int:
        return len(self._rom_to_shard_exact)

    def __iter__(self) -> Iterator[str]:
        return iter(self._rom_to_shard_exact)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in self._rom_to_shard_exact

    def _raw_shard(self, filename: str) -> Mapping[str, Mapping]:
        shard_path = self._base_dir / filename
        if shard_path.is_symlink() or not shard_path.is_file():
            raise FileNotFoundError(
                f"sharded definition pack missing shard {filename!r} in {self._base_dir}"
            )
        st = shard_path.stat()
        return _load_shard_raw_cached(
            str(shard_path),
            st.st_mtime_ns,
            st.st_size,
            self._shard_expected[filename],
        )

    def __getitem__(self, xmlid: str) -> Mapping:
        filename = self._rom_to_shard_exact.get(xmlid)
        if filename is None:
            raise KeyError(xmlid)
        raw_shard = self._raw_shard(filename)
        entry = raw_shard[xmlid.upper()]
        inherits_raw = entry.get("inherits_tables_from")
        if inherits_raw is None:
            if not isinstance(entry.get("tables"), tuple):
                raise ValueError(
                    f"ROM {xmlid!r} without 'inherits_tables_from' must provide 'tables' list"
                )
            return entry

        if not isinstance(inherits_raw, str) or not inherits_raw.strip():
            raise ValueError(
                f"ROM {xmlid!r} 'inherits_tables_from' must be a non-empty string"
            )
        base_id = inherits_raw.strip()
        raw_tables = entry.get("tables")
        if raw_tables is not None and not isinstance(raw_tables, tuple):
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
        base_filename = self._rom_to_shard_upper.get(base_key)
        if base_filename is None:
            raise ValueError(
                f"ROM {xmlid!r} inherits tables from unknown base {base_id!r}"
            )
        base_shard = raw_shard if base_filename == filename else self._raw_shard(base_filename)
        base_entry = base_shard[base_key]
        if base_entry.get("inherits_tables_from") is not None:
            raise ValueError(
                f"ROM {xmlid!r} cannot inherit tables from {base_id!r}, "
                f"which itself declares 'inherits_tables_from'"
            )
        if not isinstance(base_entry.get("tables"), tuple):
            raise ValueError(
                f"base ROM {base_id!r} for {xmlid!r} has no 'tables' list"
            )
        merged = {k: v for k, v in entry.items() if k != "inherits_tables_from"}
        merged["tables"] = base_entry["tables"]
        return MappingProxyType(merged)


@lru_cache(maxsize=8)
def _load_sharded_cached(
    index_path_str: str, mtime_ns: int, size: int
) -> _ShardedRomDefsPack:
    index_path = Path(index_path_str)
    doc = json.loads(index_path.read_text(encoding="utf-8"))
    shards, _sup_file, rom_to_shard_exact, rom_to_shard_upper = parse_sharded_index(
        doc, source_label=index_path.name
    )
    return _ShardedRomDefsPack(
        index_path.parent, shards, rom_to_shard_exact, rom_to_shard_upper
    )


@lru_cache(maxsize=8)
def _load_single_cached(path_str: str, mtime_ns: int, size: int) -> Mapping[str, Mapping]:
    path = Path(path_str)
    document = json.loads(path.read_text(encoding="utf-8"))
    if _is_sharded_index_doc(document):
        shards, _sup_file, rom_to_shard_exact, rom_to_shard_upper = parse_sharded_index(
            document, source_label=path.name
        )
        return _ShardedRomDefsPack(
            path.parent, shards, rom_to_shard_exact, rom_to_shard_upper
        )
    return _freeze(resolve_pack_roms(document))


def load_resolved_pack(path: Path | str) -> Mapping[str, Mapping]:
    """Load and resolve a JSON definition pack as read-only mappings, cached per revision.

    Accepts either a sharded pack directory (containing ``index.json``), an
    ``index.json`` file itself, or a legacy single-file JSON definition pack.
    Sharded packs load only ``index.json`` eagerly and read individual layout
    shards lazily on ROM access.
    """
    resolved_path = Path(path).resolve()
    index_path = _resolve_index_path(resolved_path)
    if index_path is not None:
        stat = index_path.stat()
        return _load_sharded_cached(str(index_path), stat.st_mtime_ns, stat.st_size)
    stat = resolved_path.stat()
    return _load_single_cached(str(resolved_path), stat.st_mtime_ns, stat.st_size)


def load_supersessions(path: Path | str) -> dict[str, Any]:
    """Load only the ``supersessions`` map from a sharded or single-file pack."""
    resolved_path = Path(path).resolve()
    index_path = _resolve_index_path(resolved_path)
    if index_path is not None:
        doc = json.loads(index_path.read_text(encoding="utf-8"))
        _shards, sup_file, _exact, _upper = parse_sharded_index(
            doc, source_label=index_path.name
        )
        if sup_file is None:
            return {}
        sup_path = index_path.parent / sup_file
        if sup_path.is_symlink() or not sup_path.is_file():
            raise FileNotFoundError(
                f"sharded definition pack missing supersessions file {sup_file!r}"
            )
        sup_doc = json.loads(sup_path.read_text(encoding="utf-8"))
        sup = sup_doc.get("supersessions")
        return copy.deepcopy(sup) if isinstance(sup, dict) else {}

    doc = json.loads(resolved_path.read_text(encoding="utf-8"))
    if _is_sharded_index_doc(doc):
        _shards, sup_file, _exact, _upper = parse_sharded_index(
            doc, source_label=resolved_path.name
        )
        if sup_file is None:
            return {}
        sup_path = resolved_path.parent / sup_file
        if sup_path.is_symlink() or not sup_path.is_file():
            raise FileNotFoundError(
                f"sharded definition pack missing supersessions file {sup_file!r}"
            )
        sup_doc = json.loads(sup_path.read_text(encoding="utf-8"))
        sup = sup_doc.get("supersessions")
        return copy.deepcopy(sup) if isinstance(sup, dict) else {}
    sup = doc.get("supersessions")
    return copy.deepcopy(sup) if isinstance(sup, dict) else {}


def load_pack_document(path: Path | str) -> dict[str, Any]:
    """Load a full raw (unresolved) pack document from a sharded or single-file pack."""
    resolved_path = Path(path).resolve()
    index_path = _resolve_index_path(resolved_path)
    if index_path is None:
        doc = json.loads(resolved_path.read_text(encoding="utf-8"))
        if not _is_sharded_index_doc(doc):
            return doc
        index_path = resolved_path
    else:
        doc = json.loads(index_path.read_text(encoding="utf-8"))

    shards, sup_file, _exact, _upper = parse_sharded_index(
        doc, source_label=index_path.name
    )
    base_dir = index_path.parent
    merged_roms: list[dict[str, Any]] = []
    for filename, expected_roms in shards:
        shard_path = base_dir / filename
        raw_by_upper = _parse_shard_raw(shard_path, expected_roms)
        for xmlid in expected_roms:
            merged_roms.append(raw_by_upper[xmlid.upper()])

    supersessions: dict[str, Any] = {}
    if sup_file is not None:
        sup_path = base_dir / sup_file
        if sup_path.is_symlink() or not sup_path.is_file():
            raise FileNotFoundError(
                f"sharded definition pack missing supersessions file {sup_file!r}"
            )
        sup_doc = json.loads(sup_path.read_text(encoding="utf-8"))
        sup = sup_doc.get("supersessions")
        if isinstance(sup, dict):
            supersessions = sup

    result: dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    if isinstance(doc.get("generated_by"), str):
        result["generated_by"] = doc["generated_by"]
    result["roms"] = merged_roms
    result["supersessions"] = supersessions
    return result
