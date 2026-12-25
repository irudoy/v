"""Lightweight reader and single-hop resolver for ROM definition packs.

Supports both the sharded ``sharded-v1`` directory pack (``defs/rom-defs/``
with ``index.json``, ``<layout>.romdef.json`` shards, and
``supersessions.romdef.json``) and legacy single-file JSON definition packs.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Iterator, Mapping
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, overload

SCHEMA_VERSION = 1
SHARDED_PACK_FORMAT = "sharded-v1"
INDEX_FILENAME = "index.json"
SUPERSESSIONS_FILENAME = "supersessions.romdef.json"
ROMDEF_SUFFIX = ".romdef.json"


def _freeze_value(value: object) -> object:
    """Recursively freeze dicts/lists so cached pack entries cannot be mutated."""
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze_value(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_value(item) for item in value)
    return value


def _freeze_pack(mapping: Mapping[str, Mapping[str, Any]]) -> Mapping[str, Mapping[str, Any]]:
    return MappingProxyType(
        {
            k: MappingProxyType({ek: _freeze_value(ev) for ek, ev in entry.items()})
            for k, entry in mapping.items()
        }
    )


@overload
def unfreeze(value: Mapping[str, Any]) -> dict[str, Any]: ...


@overload
def unfreeze(value: tuple[Any, ...]) -> list[Any]: ...


@overload
def unfreeze(value: object) -> object: ...


def unfreeze(value: object) -> object:
    """Convert frozen ``MappingProxyType``/tuple structures back to plain dict/list."""
    if isinstance(value, Mapping):
        return {k: unfreeze(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [unfreeze(item) for item in value]
    return copy.deepcopy(value)


def _check_schema_version(document: Mapping[str, Any], *, source_label: str) -> None:
    version = document.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool) or version != SCHEMA_VERSION:
        raise ValueError(
            f"{source_label}: unsupported definition pack schema_version {version!r}, "
            f"expected {SCHEMA_VERSION}"
        )


def _validate_shard_filename(raw: object, *, field_name: str) -> str:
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


def _parse_single_shard(
    idx: int,
    entry: object,
    *,
    source_label: str,
) -> tuple[str, tuple[str, ...]]:
    if not isinstance(entry, Mapping):
        raise TypeError(f"{source_label}: shards[{idx}] must be an object")
    filename = _validate_shard_filename(entry.get("file"), field_name=f"shards[{idx}].file")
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
        shard_roms.append(rom_item.strip())
    return filename, tuple(shard_roms)


def _register_shard_roms(
    filename: str,
    shard_roms: tuple[str, ...],
    rom_to_shard_exact: dict[str, str],
    rom_to_shard_upper: dict[str, str],
    *,
    source_label: str,
) -> None:
    for xmlid in shard_roms:
        norm = xmlid.upper()
        if norm in rom_to_shard_upper:
            raise ValueError(
                f"{source_label}: duplicate ROM {xmlid!r} across shards "
                f"({rom_to_shard_upper[norm]!r} and {filename!r})"
            )
        rom_to_shard_exact[xmlid] = filename
        rom_to_shard_upper[norm] = filename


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
        raise TypeError(f"{source_label}: sharded index root must be a JSON object")
    _check_schema_version(document, source_label=source_label)
    if document.get("pack_format") != SHARDED_PACK_FORMAT:
        raise ValueError(
            f"{source_label}: unsupported pack_format {document.get('pack_format')!r}, "
            f"expected {SHARDED_PACK_FORMAT!r}"
        )
    raw_shards = document.get("shards")
    if not isinstance(raw_shards, list) or not raw_shards:
        raise ValueError(f"{source_label}: sharded index must contain a non-empty 'shards' array")

    shards: list[tuple[str, tuple[str, ...]]] = []
    seen_files: set[str] = set()
    rom_to_shard_exact: dict[str, str] = {}
    rom_to_shard_upper: dict[str, str] = {}
    for idx, entry in enumerate(raw_shards):
        filename, shard_roms = _parse_single_shard(idx, entry, source_label=source_label)
        if filename in seen_files:
            raise ValueError(f"{source_label}: duplicate shard file {filename!r}")
        seen_files.add(filename)
        _register_shard_roms(
            filename,
            shard_roms,
            rom_to_shard_exact,
            rom_to_shard_upper,
            source_label=source_label,
        )
        shards.append((filename, shard_roms))

    sup_raw = document.get("supersessions_file")
    sup_file: str | None = None
    if sup_raw is not None:
        sup_file = _validate_shard_filename(sup_raw, field_name="supersessions_file")
        if sup_file in seen_files:
            raise ValueError(
                f"{source_label}: supersessions_file {sup_file!r} collides with a ROM shard"
            )

    return tuple(shards), sup_file, rom_to_shard_exact, rom_to_shard_upper


def _resolve_single_entry(
    xmlid: str,
    entry: Mapping[str, Any],
    lookup_base: Callable[[str], Mapping[str, Any] | None],
    *,
    tables_type: type[list[Any] | tuple[Any, ...]],
    clone: Callable[[object], object],
) -> dict[str, Any]:
    inherits_raw = entry.get("inherits_tables_from")
    if inherits_raw is None:
        if not isinstance(entry.get("tables"), tables_type):
            raise ValueError(
                f"ROM {xmlid!r} without 'inherits_tables_from' must provide 'tables' list"
            )
        return {k: clone(v) for k, v in entry.items()}

    if not isinstance(inherits_raw, str) or not inherits_raw.strip():
        raise ValueError(f"ROM {xmlid!r} 'inherits_tables_from' must be a non-empty string")
    base_id = inherits_raw.strip()
    raw_tables = entry.get("tables")
    if raw_tables is not None and not isinstance(raw_tables, tables_type):
        raise ValueError(f"ROM {xmlid!r} 'tables' must be a list, got {type(raw_tables).__name__}")
    if raw_tables:
        raise ValueError(
            f"ROM {xmlid!r} cannot specify both 'inherits_tables_from' "
            f"({base_id!r}) and non-empty 'tables'"
        )
    base_key = base_id.upper()
    if base_key == xmlid.upper():
        raise ValueError(f"ROM {xmlid!r} cannot inherit tables from itself")
    base_entry = lookup_base(base_key)
    if base_entry is None:
        raise ValueError(f"ROM {xmlid!r} inherits tables from unknown base {base_id!r}")
    if base_entry.get("inherits_tables_from") is not None:
        raise ValueError(
            f"ROM {xmlid!r} cannot inherit tables from {base_id!r}, "
            f"which itself declares 'inherits_tables_from'"
        )
    if not isinstance(base_entry.get("tables"), tables_type):
        raise TypeError(f"base ROM {base_id!r} for {xmlid!r} has no 'tables' list")
    merged: dict[str, Any] = {k: clone(v) for k, v in entry.items() if k != "inherits_tables_from"}
    merged["tables"] = clone(base_entry["tables"])
    return merged


def _clone_plain(value: object) -> object:
    return copy.deepcopy(dict(value)) if isinstance(value, Mapping) else copy.deepcopy(value)


def resolve_pack_roms(document: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Return ``{xmlid: resolved_rom_entry}`` with single-hop ``inherits_tables_from`` resolved.

    Returned entries are deep-copied so neither sibling ROMs nor the caller's
    input document share mutable state. Fails closed on missing base ROMs,
    self-inheritance, multi-hop chains, or siblings that declare both
    ``inherits_tables_from`` and non-empty ``tables``.
    """
    if not isinstance(document, Mapping):
        raise TypeError("definition pack root must be a JSON object")
    raw_roms = document.get("roms")
    if not isinstance(raw_roms, list):
        raise TypeError("definition pack 'roms' must be a list")

    by_key: dict[str, Mapping[str, Any]] = {}
    for entry in raw_roms:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("rom_id"), Mapping):
            raise TypeError("ROM definition entry must be an object with 'rom_id'")
        xmlid = str(entry["rom_id"].get("xmlid") or "").strip()
        if not xmlid:
            raise ValueError("ROM definition entry is missing 'rom_id.xmlid'")
        key = xmlid.upper()
        if key in by_key:
            raise ValueError(f"duplicate ROM definition entry for {xmlid!r}")
        by_key[key] = entry

    resolved: dict[str, dict[str, Any]] = {}
    for entry in raw_roms:
        xmlid = str(entry["rom_id"]["xmlid"]).strip()
        resolved[xmlid] = _resolve_single_entry(
            xmlid,
            entry,
            by_key.get,
            tables_type=list,
            clone=_clone_plain,
        )
    return resolved


def _is_sharded_index_doc(document: object) -> bool:
    return isinstance(document, Mapping) and bool(
        document.get("pack_format") == SHARDED_PACK_FORMAT
    )


def _resolve_target_file(path: Path) -> Path:
    """Resolve a pack directory to its ``index.json``, or return the file path."""
    resolved = path.resolve()
    if resolved.is_dir():
        index_path = resolved / INDEX_FILENAME
        if index_path.is_symlink() or not index_path.is_file():
            raise FileNotFoundError(
                f"sharded definition pack directory {resolved} is missing {INDEX_FILENAME}"
            )
        return index_path
    return resolved


def _parse_shard_raw(shard_path: Path, expected_roms: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    if shard_path.is_symlink() or not shard_path.is_file():
        raise FileNotFoundError(f"sharded definition pack missing shard {shard_path.name!r}")
    doc = json.loads(shard_path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise TypeError(f"shard {shard_path.name!r} root must be a JSON object")
    _check_schema_version(doc, source_label=f"shard {shard_path.name!r}")
    raw_roms = doc.get("roms")
    if not isinstance(raw_roms, list) or not raw_roms:
        raise ValueError(f"shard {shard_path.name!r} must contain a non-empty 'roms' list")

    by_upper: dict[str, dict[str, Any]] = {}
    for entry in raw_roms:
        if not isinstance(entry, dict) or not isinstance(entry.get("rom_id"), dict):
            raise TypeError(f"shard {shard_path.name!r}: ROM entry must be an object with 'rom_id'")
        xmlid = str(entry["rom_id"].get("xmlid") or "").strip()
        if not xmlid:
            raise ValueError(f"shard {shard_path.name!r}: ROM entry is missing 'rom_id.xmlid'")
        key = xmlid.upper()
        if key in by_upper:
            raise ValueError(f"shard {shard_path.name!r}: duplicate ROM entry {xmlid!r}")
        by_upper[key] = entry

    expected_upper = {r.upper() for r in expected_roms}
    if set(by_upper) != expected_upper:
        actual_ids = [str(e["rom_id"]["xmlid"]).strip() for e in raw_roms]
        raise ValueError(
            f"shard {shard_path.name!r} ROM set {actual_ids!r} differs from "
            f"index declaration {list(expected_roms)!r}"
        )
    return by_upper


def _load_supersessions_file(sup_path: Path) -> dict[str, Any]:
    if sup_path.is_symlink() or not sup_path.is_file():
        raise FileNotFoundError(
            f"sharded definition pack missing supersessions file {sup_path.name!r}"
        )
    sup_doc = json.loads(sup_path.read_text(encoding="utf-8"))
    if not isinstance(sup_doc, dict):
        raise TypeError(f"supersessions file {sup_path.name!r} root must be a JSON object")
    _check_schema_version(sup_doc, source_label=sup_path.name)
    if sup_doc.get("roms"):
        raise ValueError(f"supersessions file {sup_path.name!r} must not declare 'roms' entries")
    sup = sup_doc.get("supersessions")
    if sup is not None and not isinstance(sup, dict):
        raise ValueError(
            f"supersessions file {sup_path.name!r} 'supersessions' must be a JSON object"
        )
    return copy.deepcopy(sup) if isinstance(sup, dict) else {}


@lru_cache(maxsize=64)
def _load_shard_raw_cached(
    shard_path_str: str,
    _mtime_ns: int,
    _size: int,
    expected_roms: tuple[str, ...],
) -> Mapping[str, Mapping[str, Any]]:
    raw_by_upper = _parse_shard_raw(Path(shard_path_str), expected_roms)
    return _freeze_pack(raw_by_upper)


class _ShardedRomDefsPack(Mapping[str, Mapping[str, Any]]):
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
        self._resolved_cache: dict[str, tuple[tuple[int, int], Mapping[str, Any]]] = {}

    def __len__(self) -> int:
        return len(self._rom_to_shard_exact)

    def __iter__(self) -> Iterator[str]:
        return iter(self._rom_to_shard_exact)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in self._rom_to_shard_exact

    def _raw_shard(self, filename: str) -> tuple[tuple[int, int], Mapping[str, Mapping[str, Any]]]:
        shard_path = self._base_dir / filename
        if shard_path.is_symlink() or not shard_path.is_file():
            raise FileNotFoundError(
                f"sharded definition pack missing shard {filename!r} in {self._base_dir}"
            )
        st = shard_path.stat()
        sig = (st.st_mtime_ns, st.st_size)
        return sig, _load_shard_raw_cached(
            str(shard_path),
            st.st_mtime_ns,
            st.st_size,
            self._shard_expected[filename],
        )

    def __getitem__(self, xmlid: str) -> Mapping[str, Any]:
        filename = self._rom_to_shard_exact.get(xmlid)
        if filename is None:
            raise KeyError(xmlid)
        sig, raw_shard = self._raw_shard(filename)
        cached = self._resolved_cache.get(xmlid)
        if cached is not None and cached[0] == sig:
            return cached[1]
        entry = raw_shard[xmlid.upper()]
        if entry.get("inherits_tables_from") is None:
            if not isinstance(entry.get("tables"), tuple):
                raise ValueError(
                    f"ROM {xmlid!r} without 'inherits_tables_from' must provide 'tables' list"
                )
            self._resolved_cache[xmlid] = (sig, entry)
            return entry

        base_sig = [sig]

        def _lookup_base(base_key: str) -> Mapping[str, Any] | None:
            base_filename = self._rom_to_shard_upper.get(base_key)
            if base_filename is None:
                return None
            if base_filename == filename:
                return raw_shard[base_key]
            other_sig, other_shard = self._raw_shard(base_filename)
            base_sig.append(other_sig)
            return other_shard[base_key]

        resolved_dict = _resolve_single_entry(
            xmlid, entry, _lookup_base, tables_type=tuple, clone=lambda v: v
        )
        frozen = MappingProxyType(resolved_dict)
        if len(base_sig) == 1:
            self._resolved_cache[xmlid] = (sig, frozen)
        return frozen


@lru_cache(maxsize=8)
def _load_pack_cached(
    path_str: str,
    _mtime_ns: int,
    _size: int,
) -> Mapping[str, Mapping[str, Any]]:
    path = Path(path_str)
    document = json.loads(path.read_text(encoding="utf-8"))
    if _is_sharded_index_doc(document):
        shards, _sup_file, rom_to_shard_exact, rom_to_shard_upper = parse_sharded_index(
            document, source_label=path.name
        )
        return _ShardedRomDefsPack(path.parent, shards, rom_to_shard_exact, rom_to_shard_upper)
    return _freeze_pack(resolve_pack_roms(document))


def load_resolved_pack(path: Path | str) -> Mapping[str, Mapping[str, Any]]:
    """Load and resolve a JSON definition pack as read-only mappings, cached per revision.

    Accepts either a sharded pack directory (containing ``index.json``), an
    ``index.json`` file itself, or a legacy single-file JSON definition pack.
    Sharded packs load only ``index.json`` eagerly and read individual layout
    shards lazily on ROM access.
    """
    target = _resolve_target_file(Path(path))
    stat = target.stat()
    return _load_pack_cached(str(target), stat.st_mtime_ns, stat.st_size)


def load_supersessions(path: Path | str) -> dict[str, Any]:
    """Load only the ``supersessions`` map from a sharded or single-file pack."""
    target = _resolve_target_file(Path(path))
    doc = json.loads(target.read_text(encoding="utf-8"))
    if _is_sharded_index_doc(doc):
        _shards, sup_file, _exact, _upper = parse_sharded_index(doc, source_label=target.name)
        if sup_file is None:
            return {}
        return _load_supersessions_file(target.parent / sup_file)
    sup = doc.get("supersessions")
    return copy.deepcopy(sup) if isinstance(sup, dict) else {}


def load_pack_document(path: Path | str) -> dict[str, Any]:
    """Load a full raw (unresolved) pack document from a sharded or single-file pack."""
    target = _resolve_target_file(Path(path))
    doc = json.loads(target.read_text(encoding="utf-8"))
    if not _is_sharded_index_doc(doc):
        return doc

    shards, sup_file, _exact, _upper = parse_sharded_index(doc, source_label=target.name)
    base_dir = target.parent
    merged_roms: list[dict[str, Any]] = []
    for filename, expected_roms in shards:
        raw_by_upper = _parse_shard_raw(base_dir / filename, expected_roms)
        merged_roms.extend(raw_by_upper[xmlid.upper()] for xmlid in expected_roms)

    supersessions = _load_supersessions_file(base_dir / sup_file) if sup_file is not None else {}
    result: dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    if isinstance(doc.get("generated_by"), str):
        result["generated_by"] = doc["generated_by"]
    result["roms"] = merged_roms
    result["supersessions"] = supersessions
    return result
