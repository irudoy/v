"""Self-contained data-pack loader for the ``nulz.vq`` external platform plugin.

Resolves VQ HR telemetry wire schemas, Dynamic Watch RAM catalogs, and ROM
definition bundles from:
1. Environment variable override ``NULZ_VQ_DATA_PACK``.
2. Bundled ``data/`` directory (or ``data/`` inside a ``.zip`` plugin archive).
3. Repository checkout auto-discovery (``patches/`` and ``defs/``).
"""

from __future__ import annotations

import json
import os
import tomllib
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

VQ_DATA_PACK_SCHEMA_VERSION = "1.0"
VQ_DATA_PACK_ENV_VAR = "NULZ_VQ_DATA_PACK"
VQ_DATA_PACK_ID = "nulz.vq"
VQ_DATA_PACK_NAME = "Nissan VQ HR / Hitachi Data Pack"
VQ_ROM_DEFS_NAME = "Nissan VQ HR ROM Definitions"

_DEFAULT_SCHEMA_NAME = "can-telemetry-schema.json"
_DEFAULT_TELEMETRY_DEF_NAME = "vq-telemetry-def.json"
_DEFAULT_WATCH_CATALOG_NAME = "can-telemetry-watch-catalog.json"
_DEFAULT_ROM_DEFS_NAME = "vq-rom-defs.json"
_DEFAULT_ROM_DEFS_DIR = "rom-defs"
_DEFAULT_ROM_DEFS_INDEX = "index.json"
_SHARDED_PACK_FORMAT = "sharded-v1"
_ROMDEF_SUFFIX = ".romdef.json"

_REPO_SCHEMA_REL = Path("patches") / "can_telemetry" / _DEFAULT_SCHEMA_NAME
_REPO_TELEMETRY_DEF_REL = Path("defs") / "telemetry" / _DEFAULT_TELEMETRY_DEF_NAME
_REPO_WATCH_CATALOG_REL = Path("patches") / "can_telemetry" / _DEFAULT_WATCH_CATALOG_NAME
_REPO_ROM_DEFS_REL = Path("defs") / _DEFAULT_ROM_DEFS_NAME
_REPO_ROM_DEFS_DIR_REL = Path("defs") / _DEFAULT_ROM_DEFS_DIR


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
    fname = _validate_shard_filename(entry.get("file"), field_name=f"shards[{idx}].file")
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


def _parse_sharded_index_doc(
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
        sup_file = _validate_shard_filename(sup_raw, field_name="supersessions_file")
        if sup_file in seen_files:
            raise ValueError(
                f"{source_label}: supersessions_file {sup_file!r} collides with a ROM shard"
            )
    return shards, sup_file


def _dir_has_sharded_index(path: Path | None) -> bool:
    if path is None or not path.is_dir():
        return False
    idx = path / _DEFAULT_ROM_DEFS_INDEX
    if idx.is_symlink() or not idx.is_file():
        return False
    try:
        doc = json.loads(idx.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    return isinstance(doc, dict) and bool(doc.get("pack_format") == _SHARDED_PACK_FORMAT)


def _dir_romdef_files(path: Path | None) -> tuple[Path, ...]:
    if path is None or not path.is_dir():
        return ()
    return tuple(
        sorted(
            p
            for p in path.glob(f"*{_ROMDEF_SUFFIX}")
            if p.is_file() and not p.is_symlink() and not p.name.startswith("._")
        )
    )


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


def _merge_rom_defs_documents(docs: list[Any]) -> dict[str, Any]:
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


@dataclass(frozen=True)
class VqDataPack:
    """Resolved paths, zip archive entries, and metadata for one VQ data pack."""

    pack_id: str
    version: str
    schema_path: Path | None = None
    telemetry_def_path: Path | None = None
    watch_catalog_path: Path | None = None
    rom_defs_path: Path | None = None
    source_dir: Path | None = None
    zip_archive: Path | None = None
    zip_schema_member: str = ""
    zip_telemetry_def_member: str = ""
    zip_watch_member: str = ""
    zip_rom_defs_member: str = ""
    zip_rom_defs_index_member: str = ""
    zip_rom_defs_members: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @property
    def display_name(self) -> str:
        raw = str(self.metadata.get("name") or "").strip()
        if raw:
            return raw
        return VQ_DATA_PACK_NAME if self.pack_id == VQ_DATA_PACK_ID else self.pack_id

    @property
    def rom_defs_display_name(self) -> str:
        raw = str(self.metadata.get("rom_defs_name") or "").strip()
        if raw:
            return raw
        return VQ_ROM_DEFS_NAME if self.pack_id == VQ_DATA_PACK_ID else self.display_name

    def _has_studio_compatible_zip_rom_defs(self) -> bool:
        if self.zip_archive is None or not self.zip_archive.is_file():
            return False
        if self.zip_rom_defs_index_member or self.zip_rom_defs_members:
            return True
        norm = self.zip_rom_defs_member.replace("\\", "/")
        return norm == "rom-defs.json" or norm.endswith(("/rom-defs.json", _ROMDEF_SUFFIX))

    def rom_defs_source_path(self) -> Path | None:
        if not self.has_rom_defs:
            return None
        if self.rom_defs_path is not None and self.rom_defs_path.exists():
            if self.rom_defs_path.is_dir() or self.rom_defs_path.suffix.lower() == ".json":
                return self.rom_defs_path
            return None
        return self.zip_archive if self._has_studio_compatible_zip_rom_defs() else None

    def _has_file_asset(self, disk_path: Path | None, zip_member: str) -> bool:
        return bool(
            (disk_path is not None and disk_path.is_file())
            or (self.zip_archive is not None and self.zip_archive.is_file() and zip_member)
        )

    @property
    def has_telemetry_schema(self) -> bool:
        return self._has_file_asset(self.schema_path, self.zip_schema_member)

    @property
    def has_telemetry_def(self) -> bool:
        return self._has_file_asset(self.telemetry_def_path, self.zip_telemetry_def_member)

    @property
    def has_watch_catalog(self) -> bool:
        return self._has_file_asset(self.watch_catalog_path, self.zip_watch_member)

    @property
    def has_rom_defs(self) -> bool:
        if self.rom_defs_path is not None:
            if self.rom_defs_path.is_file():
                return True
            if self.rom_defs_path.is_dir() and (
                _dir_has_sharded_index(self.rom_defs_path)
                or bool(_dir_romdef_files(self.rom_defs_path))
            ):
                return True
        return bool(
            self.zip_archive is not None
            and self.zip_archive.is_file()
            and (
                self.zip_rom_defs_member
                or self.zip_rom_defs_index_member
                or self.zip_rom_defs_members
            )
        )

    def _read_bytes(self, disk_path: Path | None, zip_member: str) -> bytes | None:
        if disk_path is not None and disk_path.is_file():
            return disk_path.read_bytes()
        if self.zip_archive is not None and self.zip_archive.is_file() and zip_member:
            with zipfile.ZipFile(self.zip_archive, "r") as archive:
                if zip_member in archive.namelist():
                    return archive.read(zip_member)
        return None

    def _load_json_dict(self, disk_path: Path | None, zip_member: str) -> dict[str, Any] | None:
        raw = self._read_bytes(disk_path, zip_member)
        if raw is None:
            return None
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None

    def load_telemetry_schema(self) -> dict[str, Any] | None:
        """Load and decode ``can-telemetry-schema.json``, or return None if absent."""
        return self._load_json_dict(self.schema_path, self.zip_schema_member)

    def load_telemetry_def(self) -> dict[str, Any] | None:
        """Load and decode ``vq-telemetry-def.json`` (``nulz.telemetry.v1``), or return None."""
        return self._load_json_dict(self.telemetry_def_path, self.zip_telemetry_def_member)

    def load_watch_catalog(self) -> dict[str, Any] | None:
        """Load and decode ``can-telemetry-watch-catalog.json``, or return None if absent."""
        return self._load_json_dict(self.watch_catalog_path, self.zip_watch_member)

    def load_rom_defs_bytes(self) -> bytes | None:
        """Return UTF-8 JSON bytes for the ROM definition pack (single-file or merged split)."""
        single = self._read_bytes(self.rom_defs_path, self.zip_rom_defs_member)
        if single is not None:
            return single
        merged = self.load_rom_defs()
        if merged is None:
            return None
        return (json.dumps(merged, separators=(",", ":"), ensure_ascii=True) + "\n").encode("utf-8")

    def _load_sharded_docs(
        self,
        index_doc: dict[str, Any],
        *,
        source_label: str,
        read_json: Callable[[str, str], object],
    ) -> dict[str, Any]:
        shards, sup_file = _parse_sharded_index_doc(index_doc, source_label=source_label)
        docs: list[Any] = []
        for fname, expected_roms in shards:
            shard_doc = read_json(fname, "shard")
            if not isinstance(shard_doc, dict) or not isinstance(shard_doc.get("roms"), list):
                raise ValueError(  # noqa: TRY004
                    f"shard {fname!r} must be a JSON object with a 'roms' list"
                )
            actual = {
                str(e["rom_id"]["xmlid"]).strip().upper()
                for e in shard_doc["roms"]
                if isinstance(e, dict) and isinstance(e.get("rom_id"), dict)
            }
            if actual != {r.upper() for r in expected_roms}:
                raise ValueError(f"shard {fname!r} ROM set differs from index declaration")
            docs.append(shard_doc)
        if sup_file is not None:
            sup_doc = read_json(sup_file, "supersessions file")
            if isinstance(sup_doc, dict) and sup_doc.get("roms"):
                raise ValueError(f"supersessions file {sup_file!r} must not declare 'roms' entries")
            docs.append(sup_doc)
        return _merge_rom_defs_documents(docs)

    def _load_sharded_from_dir(self, base_dir: Path, index_doc: dict[str, Any]) -> dict[str, Any]:
        def _read_dir(fname: str, kind: str) -> object:
            target = base_dir / fname
            if target.is_symlink() or not target.is_file():
                raise FileNotFoundError(
                    f"sharded ROM definitions missing {kind} {fname!r} in {base_dir}"
                )
            return json.loads(target.read_text(encoding="utf-8"))

        return self._load_sharded_docs(
            index_doc, source_label=_DEFAULT_ROM_DEFS_INDEX, read_json=_read_dir
        )

    def _load_sharded_from_zip(
        self, archive: zipfile.ZipFile, index_member: str, index_doc: dict[str, Any]
    ) -> dict[str, Any]:
        base_prefix = index_member.rsplit("/", 1)[0] + "/" if "/" in index_member else ""
        available = set(archive.namelist())

        def _read_zip(fname: str, kind: str) -> object:
            member = f"{base_prefix}{fname}"
            if member not in available or _is_ignored_zip_member(member):
                raise FileNotFoundError(
                    f"sharded ROM definitions ZIP missing {kind} member {member!r}"
                )
            return json.loads(archive.read(member).decode("utf-8"))

        return self._load_sharded_docs(index_doc, source_label=index_member, read_json=_read_zip)

    def _load_rom_defs_from_disk(self, rom_defs_path: Path) -> dict[str, Any] | None:
        result: dict[str, Any] | None = None
        if rom_defs_path.is_file():
            parsed = json.loads(rom_defs_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                result = (
                    self._load_sharded_from_dir(rom_defs_path.parent, parsed)
                    if parsed.get("pack_format") == _SHARDED_PACK_FORMAT
                    else parsed
                )
        elif rom_defs_path.is_dir():
            if _dir_has_sharded_index(rom_defs_path):
                index_doc = json.loads(
                    (rom_defs_path / _DEFAULT_ROM_DEFS_INDEX).read_text(encoding="utf-8")
                )
                result = self._load_sharded_from_dir(rom_defs_path, index_doc)
            else:
                files = _dir_romdef_files(rom_defs_path)
                if files:
                    docs = [json.loads(p.read_text(encoding="utf-8")) for p in files]
                    result = _merge_rom_defs_documents(docs)
        return result

    def _load_rom_defs_from_zip(self, zip_archive: Path) -> dict[str, Any] | None:
        if self.zip_rom_defs_index_member:
            with zipfile.ZipFile(zip_archive, "r") as archive:
                index_doc = json.loads(archive.read(self.zip_rom_defs_index_member).decode("utf-8"))
                return self._load_sharded_from_zip(
                    archive, self.zip_rom_defs_index_member, index_doc
                )
        if self.zip_rom_defs_member:
            raw = self._read_bytes(None, self.zip_rom_defs_member)
            if raw is None:
                return None
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else None
        if self.zip_rom_defs_members:
            with zipfile.ZipFile(zip_archive, "r") as archive:
                available = set(archive.namelist())
                docs = [
                    json.loads(archive.read(member).decode("utf-8"))
                    for member in self.zip_rom_defs_members
                    if member in available
                ]
            return _merge_rom_defs_documents(docs) if docs else None
        return None

    def load_rom_defs(self) -> dict[str, Any] | None:
        """Load and decode ROM definitions from a sharded pack, split set, or single file."""
        if self.rom_defs_path is not None:
            loaded = self._load_rom_defs_from_disk(self.rom_defs_path)
            if loaded is not None:
                return loaded
        if self.zip_archive is not None and self.zip_archive.is_file():
            return self._load_rom_defs_from_zip(self.zip_archive)
        return None


def _resolve_optional_path(base: Path, raw: object, *, field_name: str) -> Path | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(  # noqa: TRY004
            f"data pack field {field_name!r} must be a string path (got {type(raw).__name__})"
        )
    text = raw.strip()
    if not text:
        return None
    cand = Path(text)
    if not cand.is_absolute():
        cand = (base / cand).resolve()
    return cand


def _normalize_zip_rel_path(raw: str) -> str:
    """Normalize a relative ZIP path from ``pack.toml``, rejecting traversal/absolute paths."""
    text = raw.strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    if not text or text.startswith("/"):
        return ""
    parts = text.rstrip("/").split("/")
    if any(seg in ("", ".", "..") for seg in parts):
        raise ValueError(f"invalid relative data-pack path in manifest: {raw!r}")
    return "/".join(parts)


def _is_ignored_zip_member(name: str) -> bool:
    norm = name.replace("\\", "/")
    return (
        norm.endswith("/")
        or norm.startswith("__MACOSX/")
        or "/__MACOSX/" in norm
        or Path(norm).name.startswith("._")
    )


def _resolve_zip_member(prefix: str, raw: object, names: set[str], fallback: str) -> str:
    if isinstance(raw, str) and raw.strip():
        rel = _normalize_zip_rel_path(raw)
        if rel:
            cand = f"{prefix}{rel}" if prefix and not rel.startswith(prefix) else rel
            if cand in names and not _is_ignored_zip_member(cand):
                return cand
            if rel in names and not _is_ignored_zip_member(rel):
                return rel
    default_cand = f"{prefix}{fallback}" if prefix else fallback
    if default_cand in names and not _is_ignored_zip_member(default_cand):
        return default_cand
    return ""


def _resolve_zip_romdef_dir_prefix(prefix: str, raw: object) -> list[str]:
    candidates: list[str] = []
    if isinstance(raw, str) and raw.strip():
        rel = _normalize_zip_rel_path(raw)
        if rel:
            if prefix and not rel.startswith(prefix):
                candidates.append(f"{prefix}{rel}/")
            candidates.append(f"{rel}/")
    default_dir = f"{prefix}{_DEFAULT_ROM_DEFS_DIR}/" if prefix else f"{_DEFAULT_ROM_DEFS_DIR}/"
    if default_dir not in candidates:
        candidates.append(default_dir)
    return candidates


def _resolve_zip_romdef_index_member(
    archive: zipfile.ZipFile, prefix: str, raw: object, names: set[str]
) -> str:
    for dir_prefix in _resolve_zip_romdef_dir_prefix(prefix, raw):
        cand = f"{dir_prefix}{_DEFAULT_ROM_DEFS_INDEX}"
        if cand in names and not _is_ignored_zip_member(cand):
            try:
                doc = json.loads(archive.read(cand).decode("utf-8"))
            except (OSError, KeyError, UnicodeError, json.JSONDecodeError):
                continue
            if isinstance(doc, dict) and doc.get("pack_format") == _SHARDED_PACK_FORMAT:
                return cand
    return ""


def _resolve_zip_romdef_members(prefix: str, raw: object, names: set[str]) -> tuple[str, ...]:
    """Resolve split ``*.romdef.json`` members under a directory prefix inside a ZIP archive."""
    for dir_prefix in _resolve_zip_romdef_dir_prefix(prefix, raw):
        matched = sorted(
            name
            for name in names
            if not _is_ignored_zip_member(name)
            and name.startswith(dir_prefix)
            and name.endswith(_ROMDEF_SUFFIX)
            and "/" not in name[len(dir_prefix) :]
        )
        if matched:
            return tuple(matched)
    return ()


def load_data_pack_from_zip(zip_path: Path | str, *, subdir: str = "data") -> VqDataPack:
    """Load a ``VqDataPack`` bundled inside a plugin ``.zip`` archive."""
    resolved = Path(zip_path).resolve()
    prefix = f"{subdir.strip('/')}/" if subdir.strip("/") else ""
    with zipfile.ZipFile(resolved, "r") as archive:
        names = set(archive.namelist())
        manifest_member = f"{prefix}pack.toml"
        pack_tbl: dict[str, Any] = {}
        if manifest_member in names:
            raw = tomllib.loads(archive.read(manifest_member).decode("utf-8"))
            tbl = raw.get("pack", raw)
            if isinstance(tbl, dict):
                pack_tbl = dict(tbl)
        pack_id = str(pack_tbl.get("id") or VQ_DATA_PACK_ID).strip()
        version = str(pack_tbl.get("version") or VQ_DATA_PACK_SCHEMA_VERSION).strip()
        schema_member = _resolve_zip_member(
            prefix, pack_tbl.get("telemetry_schema"), names, _DEFAULT_SCHEMA_NAME
        )
        telemetry_def_member = _resolve_zip_member(
            prefix, pack_tbl.get("telemetry_def"), names, _DEFAULT_TELEMETRY_DEF_NAME
        )
        watch_member = _resolve_zip_member(
            prefix, pack_tbl.get("watch_catalog"), names, _DEFAULT_WATCH_CATALOG_NAME
        )
        rom_defs_member = _resolve_zip_member(
            prefix, pack_tbl.get("rom_defs"), names, _DEFAULT_ROM_DEFS_NAME
        )
        rom_defs_index_member = (
            ""
            if rom_defs_member
            else _resolve_zip_romdef_index_member(archive, prefix, pack_tbl.get("rom_defs"), names)
        )
        rom_defs_members: tuple[str, ...] = (
            ()
            if rom_defs_member
            else _resolve_zip_romdef_members(prefix, pack_tbl.get("rom_defs"), names)
        )
    return VqDataPack(
        pack_id=pack_id,
        version=version,
        zip_archive=resolved,
        zip_schema_member=schema_member,
        zip_telemetry_def_member=telemetry_def_member,
        zip_watch_member=watch_member,
        zip_rom_defs_member=rom_defs_member,
        zip_rom_defs_index_member=rom_defs_index_member,
        zip_rom_defs_members=rom_defs_members,
        metadata=pack_tbl,
    )


def _load_data_pack_from_manifest(manifest_file: Path, base_dir: Path) -> VqDataPack:
    raw = tomllib.loads(manifest_file.read_text(encoding="utf-8"))
    pack_tbl = raw.get("pack", raw)
    if not isinstance(pack_tbl, dict):
        raise ValueError(f"invalid data pack manifest: {manifest_file}")  # noqa: TRY004
    pack_id = str(pack_tbl.get("id") or base_dir.name).strip()
    version = str(pack_tbl.get("version") or VQ_DATA_PACK_SCHEMA_VERSION).strip()
    schema_path = _resolve_optional_path(
        base_dir, pack_tbl.get("telemetry_schema"), field_name="telemetry_schema"
    )
    telemetry_def_path = _resolve_optional_path(
        base_dir, pack_tbl.get("telemetry_def"), field_name="telemetry_def"
    )
    if telemetry_def_path is None:
        cand_td = base_dir / _DEFAULT_TELEMETRY_DEF_NAME
        if cand_td.is_file():
            telemetry_def_path = cand_td.resolve()
    watch_path = _resolve_optional_path(
        base_dir, pack_tbl.get("watch_catalog"), field_name="watch_catalog"
    )
    rom_defs_path = _resolve_optional_path(
        base_dir, pack_tbl.get("rom_defs"), field_name="rom_defs"
    )
    return VqDataPack(
        pack_id=pack_id,
        version=version,
        schema_path=schema_path,
        telemetry_def_path=telemetry_def_path,
        watch_catalog_path=watch_path,
        rom_defs_path=rom_defs_path,
        source_dir=base_dir,
        metadata=dict(pack_tbl),
    )


def _load_data_pack_from_dir(base_dir: Path) -> VqDataPack:
    def _first_existing(*rels: str | Path) -> Path | None:
        for rel in rels:
            cand = base_dir / rel
            if cand.is_file():
                return cand.resolve()
        return None

    rom_defs_found: Path | None = None
    for cand_dir in (base_dir / _DEFAULT_ROM_DEFS_DIR, base_dir / _REPO_ROM_DEFS_DIR_REL):
        if _dir_has_sharded_index(cand_dir) or _dir_romdef_files(cand_dir):
            rom_defs_found = cand_dir.resolve()
            break
    if rom_defs_found is None:
        rom_defs_found = _first_existing(_DEFAULT_ROM_DEFS_NAME, _REPO_ROM_DEFS_REL)

    meta: dict[str, Any] = (
        {
            "name": VQ_DATA_PACK_NAME,
            "rom_defs_name": VQ_ROM_DEFS_NAME,
        }
        if _is_repo_checkout(base_dir)
        else {}
    )
    return VqDataPack(
        pack_id=base_dir.name,
        version="local",
        schema_path=_first_existing(_DEFAULT_SCHEMA_NAME, _REPO_SCHEMA_REL),
        telemetry_def_path=_first_existing(_DEFAULT_TELEMETRY_DEF_NAME, _REPO_TELEMETRY_DEF_REL),
        watch_catalog_path=_first_existing(_DEFAULT_WATCH_CATALOG_NAME, _REPO_WATCH_CATALOG_REL),
        rom_defs_path=rom_defs_found,
        source_dir=base_dir,
        metadata=meta,
    )


def load_data_pack(path: Path | str) -> VqDataPack:
    """Load a ``VqDataPack`` from a directory, ``pack.toml`` manifest, or ``.zip`` archive."""
    target = Path(path).expanduser().resolve()
    if target.is_file() and target.suffix.lower() == ".zip":
        return load_data_pack_from_zip(target)

    manifest_file = target if target.is_file() else target / "pack.toml"
    base_dir = manifest_file.parent if target.is_file() else target

    if manifest_file.is_file():
        return _load_data_pack_from_manifest(manifest_file, base_dir)
    if not base_dir.is_dir():
        raise FileNotFoundError(f"VQ data pack path does not exist: {target}")
    return _load_data_pack_from_dir(base_dir)


def _pack_has_any_asset(pack: VqDataPack) -> bool:
    return (
        pack.has_telemetry_schema
        or pack.has_telemetry_def
        or pack.has_watch_catalog
        or pack.has_rom_defs
    )


def _detect_zip_archive() -> Path | None:
    loader = globals().get("__loader__")
    archive = getattr(loader, "archive", None)
    if isinstance(archive, str) and archive:
        cand = Path(archive)
        if cand.is_file() and cand.suffix.lower() == ".zip":
            return cand.resolve()
    return None


def _is_repo_checkout(path: Path) -> bool:
    return (
        (path / _REPO_SCHEMA_REL).is_file()
        or _dir_has_sharded_index(path / _REPO_ROM_DEFS_DIR_REL)
        or (path / _REPO_ROM_DEFS_REL).is_file()
    )


def _discover_repo_root(start: Path) -> Path | None:
    for parent in (start, *start.parents):
        if _is_repo_checkout(parent):
            return parent
    return None


def _explicit_override_candidates(repo_root: Path | str | None) -> list[Path]:
    candidates: list[Path] = []
    env_override = os.environ.get(VQ_DATA_PACK_ENV_VAR, "").strip()
    if env_override:
        candidates.append(Path(env_override).expanduser())
    if repo_root is not None:
        candidates.append(Path(repo_root).expanduser().resolve())
    return candidates


def discover_default_data_pack(*, repo_root: Path | str | None = None) -> VqDataPack:
    """Locate the active VQ data pack without raising if optional files are absent."""
    for cand in _explicit_override_candidates(repo_root):
        if cand.exists():
            return load_data_pack(cand)

    zip_archive = _detect_zip_archive()
    if zip_archive is not None:
        pack = load_data_pack_from_zip(zip_archive)
        if _pack_has_any_asset(pack):
            return pack

    module_dir = Path(__file__).resolve().parent
    bundled_dir = module_dir / "data"
    if bundled_dir.is_dir():
        pack = load_data_pack(bundled_dir)
        if _pack_has_any_asset(pack):
            return pack

    found_repo = _discover_repo_root(module_dir)
    if found_repo is not None:
        return load_data_pack(found_repo)

    return VqDataPack(
        pack_id=VQ_DATA_PACK_ID,
        version=VQ_DATA_PACK_SCHEMA_VERSION,
        source_dir=module_dir,
    )


__all__ = [
    "VQ_DATA_PACK_ENV_VAR",
    "VQ_DATA_PACK_ID",
    "VQ_DATA_PACK_NAME",
    "VQ_DATA_PACK_SCHEMA_VERSION",
    "VQ_ROM_DEFS_NAME",
    "VqDataPack",
    "discover_default_data_pack",
    "load_data_pack",
    "load_data_pack_from_zip",
]
