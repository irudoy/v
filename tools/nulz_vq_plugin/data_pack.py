"""Self-contained data-pack loader for the ``nulz.vq`` external platform plugin.

Resolves VQ HR telemetry wire schemas, Dynamic Watch RAM catalogs, and ROM
definition bundles from:
1. Environment variable override ``NULZ_VQ_DATA_PACK``.
2. Per-plugin settings override ``data_pack_path``.
3. Bundled ``data/`` directory (or ``data/`` inside a ``.zip`` plugin archive).
4. Repository checkout auto-discovery (``patches/`` and ``defs/``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import tomllib
from typing import Any, Mapping
import zipfile

VQ_DATA_PACK_SCHEMA_VERSION = "1.0"
VQ_DATA_PACK_ENV_VAR = "NULZ_VQ_DATA_PACK"

_DEFAULT_SCHEMA_NAME = "can-telemetry-schema.json"
_DEFAULT_WATCH_CATALOG_NAME = "can-telemetry-watch-catalog.json"
_DEFAULT_ROM_DEFS_NAME = "vq-rom-defs.json"
_DEFAULT_ROM_DEFS_DIR = "rom-defs"
_ROMDEF_SUFFIX = ".romdef.json"

_REPO_SCHEMA_REL = Path("patches") / _DEFAULT_SCHEMA_NAME
_REPO_WATCH_CATALOG_REL = Path("patches") / _DEFAULT_WATCH_CATALOG_NAME
_REPO_ROM_DEFS_REL = Path("defs") / _DEFAULT_ROM_DEFS_NAME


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
            raise ValueError(
                f"split ROM definition document #{idx} root must be a JSON object "
                f"(got {type(doc).__name__})"
            )
        ver = doc.get("schema_version")
        if not isinstance(ver, int) or isinstance(ver, bool) or ver != 1:
            raise ValueError(
                f"unsupported schema_version in split ROM definition document #{idx}: {ver!r} (expected 1)"
            )
        if generated_by is None and isinstance(doc.get("generated_by"), str):
            generated_by = doc["generated_by"]
        roms = doc.get("roms")
        if roms is not None:
            if not isinstance(roms, list):
                raise ValueError("split ROM definition 'roms' must be a list")
            for entry in roms:
                if not isinstance(entry, dict) or not isinstance(entry.get("rom_id"), dict):
                    raise ValueError("split ROM definition entry must be an object with 'rom_id'")
                xmlid = str(entry["rom_id"].get("xmlid") or "").strip()
                if not xmlid:
                    raise ValueError("split ROM definition entry is missing 'rom_id.xmlid'")
                norm_id = xmlid.upper()
                if norm_id in seen_xmlids:
                    raise ValueError(
                        f"duplicate ROM definition for {xmlid!r} across split ROM defs"
                    )
                seen_xmlids.add(norm_id)
                merged_roms.append(entry)
        sup = doc.get("supersessions")
        if sup is not None:
            if not isinstance(sup, dict):
                raise ValueError("split ROM definition 'supersessions' must be a dict")
            for key, value in sup.items():
                if key in merged_supersessions and merged_supersessions[key] != value:
                    raise ValueError(
                        f"conflicting supersession entry for {key!r} across split ROM defs"
                    )
                merged_supersessions[key] = value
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
    watch_catalog_path: Path | None = None
    rom_defs_path: Path | None = None
    source_dir: Path | None = None
    zip_archive: Path | None = None
    zip_schema_member: str = ""
    zip_watch_member: str = ""
    zip_rom_defs_member: str = ""
    zip_rom_defs_members: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @property
    def has_telemetry_schema(self) -> bool:
        return bool(
            (self.schema_path is not None and self.schema_path.is_file())
            or (self.zip_archive is not None and self.zip_archive.is_file() and self.zip_schema_member)
        )

    @property
    def has_watch_catalog(self) -> bool:
        return bool(
            (self.watch_catalog_path is not None and self.watch_catalog_path.is_file())
            or (self.zip_archive is not None and self.zip_archive.is_file() and self.zip_watch_member)
        )

    @property
    def has_rom_defs(self) -> bool:
        if self.rom_defs_path is not None:
            if self.rom_defs_path.is_file():
                return True
            if self.rom_defs_path.is_dir() and bool(_dir_romdef_files(self.rom_defs_path)):
                return True
        return bool(
            self.zip_archive is not None
            and self.zip_archive.is_file()
            and (self.zip_rom_defs_member or self.zip_rom_defs_members)
        )

    def _read_bytes(self, disk_path: Path | None, zip_member: str) -> bytes | None:
        if disk_path is not None and disk_path.is_file():
            return disk_path.read_bytes()
        if self.zip_archive is not None and self.zip_archive.is_file() and zip_member:
            with zipfile.ZipFile(self.zip_archive, "r") as archive:
                if zip_member in archive.namelist():
                    return archive.read(zip_member)
        return None

    def load_telemetry_schema(self) -> dict[str, Any] | None:
        """Load and decode ``can-telemetry-schema.json``, or return None if absent."""
        raw = self._read_bytes(self.schema_path, self.zip_schema_member)
        if raw is None:
            return None
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None

    def load_watch_catalog(self) -> dict[str, Any] | None:
        """Load and decode ``can-telemetry-watch-catalog.json``, or return None if absent."""
        raw = self._read_bytes(self.watch_catalog_path, self.zip_watch_member)
        if raw is None:
            return None
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None

    def load_rom_defs_bytes(self) -> bytes | None:
        """Return UTF-8 JSON bytes for the ROM definition pack (single-file or merged split)."""
        single = self._read_bytes(self.rom_defs_path, self.zip_rom_defs_member)
        if single is not None:
            return single
        merged = self.load_rom_defs()
        if merged is None:
            return None
        return (
            json.dumps(merged, separators=(",", ":"), ensure_ascii=True) + "\n"
        ).encode("utf-8")

    def load_rom_defs(self) -> dict[str, Any] | None:
        """Load and decode ROM definitions from a single file or split ``*.romdef.json`` set."""
        if self.rom_defs_path is not None:
            if self.rom_defs_path.is_file():
                parsed = json.loads(self.rom_defs_path.read_text(encoding="utf-8"))
                return parsed if isinstance(parsed, dict) else None
            if self.rom_defs_path.is_dir():
                files = _dir_romdef_files(self.rom_defs_path)
                if not files:
                    return None
                docs = [
                    json.loads(p.read_text(encoding="utf-8"))
                    for p in files
                ]
                return _merge_rom_defs_documents(docs)
        if self.zip_archive is not None and self.zip_archive.is_file():
            if self.zip_rom_defs_member:
                raw = self._read_bytes(None, self.zip_rom_defs_member)
                if raw is None:
                    return None
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else None
            if self.zip_rom_defs_members:
                with zipfile.ZipFile(self.zip_archive, "r") as archive:
                    available = set(archive.namelist())
                    docs = []
                    for member in self.zip_rom_defs_members:
                        if member in available:
                            docs.append(json.loads(archive.read(member).decode("utf-8")))
                return _merge_rom_defs_documents(docs) if docs else None
        return None


def _resolve_optional_path(base: Path, raw: Any, *, field_name: str) -> Path | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(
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
    parts = [seg for seg in text.rstrip("/").split("/")]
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


def _resolve_zip_member(prefix: str, raw: Any, names: set[str], fallback: str) -> str:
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


def _resolve_zip_romdef_members(prefix: str, raw: Any, names: set[str]) -> tuple[str, ...]:
    """Resolve split ``*.romdef.json`` members under a directory prefix inside a ZIP archive."""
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
    for dir_prefix in candidates:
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
        pack_id = str(pack_tbl.get("id") or "nulz.vq").strip()
        version = str(pack_tbl.get("version") or VQ_DATA_PACK_SCHEMA_VERSION).strip()
        schema_member = _resolve_zip_member(
            prefix, pack_tbl.get("telemetry_schema"), names, _DEFAULT_SCHEMA_NAME
        )
        watch_member = _resolve_zip_member(
            prefix, pack_tbl.get("watch_catalog"), names, _DEFAULT_WATCH_CATALOG_NAME
        )
        rom_defs_member = _resolve_zip_member(
            prefix, pack_tbl.get("rom_defs"), names, _DEFAULT_ROM_DEFS_NAME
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
        zip_watch_member=watch_member,
        zip_rom_defs_member=rom_defs_member,
        zip_rom_defs_members=rom_defs_members,
        metadata=pack_tbl,
    )


def load_data_pack(path: Path | str) -> VqDataPack:
    """Load a ``VqDataPack`` from a directory, ``pack.toml`` manifest, or ``.zip`` archive."""
    target = Path(path).expanduser().resolve()
    if target.is_file() and target.suffix.lower() == ".zip":
        return load_data_pack_from_zip(target)

    manifest_file = target if target.is_file() else target / "pack.toml"
    base_dir = manifest_file.parent if target.is_file() else target

    if manifest_file.is_file():
        raw = tomllib.loads(manifest_file.read_text(encoding="utf-8"))
        pack_tbl = raw.get("pack", raw)
        if not isinstance(pack_tbl, dict):
            raise ValueError(f"invalid data pack manifest: {manifest_file}")
        pack_id = str(pack_tbl.get("id") or base_dir.name).strip()
        version = str(pack_tbl.get("version") or VQ_DATA_PACK_SCHEMA_VERSION).strip()
        schema_path = _resolve_optional_path(
            base_dir, pack_tbl.get("telemetry_schema"), field_name="telemetry_schema"
        )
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
            watch_catalog_path=watch_path,
            rom_defs_path=rom_defs_path,
            source_dir=base_dir,
            metadata=dict(pack_tbl),
        )

    if not base_dir.is_dir():
        raise FileNotFoundError(f"VQ data pack path does not exist: {target}")

    def _first_existing(*rels: str | Path) -> Path | None:
        for rel in rels:
            cand = base_dir / rel
            if cand.is_file():
                return cand.resolve()
        return None

    rom_defs_found = _first_existing(_DEFAULT_ROM_DEFS_NAME, _REPO_ROM_DEFS_REL)
    if rom_defs_found is None:
        split_dir = base_dir / _DEFAULT_ROM_DEFS_DIR
        if _dir_romdef_files(split_dir):
            rom_defs_found = split_dir.resolve()

    return VqDataPack(
        pack_id=base_dir.name,
        version="local",
        schema_path=_first_existing(_DEFAULT_SCHEMA_NAME, _REPO_SCHEMA_REL),
        watch_catalog_path=_first_existing(
            _DEFAULT_WATCH_CATALOG_NAME, _REPO_WATCH_CATALOG_REL
        ),
        rom_defs_path=rom_defs_found,
        source_dir=base_dir,
    )


def _detect_zip_archive() -> Path | None:
    loader = globals().get("__loader__")
    archive = getattr(loader, "archive", None)
    if isinstance(archive, str) and archive:
        cand = Path(archive)
        if cand.is_file() and cand.suffix.lower() == ".zip":
            return cand.resolve()
    return None


def _discover_repo_root(start: Path) -> Path | None:
    for parent in (start, *start.parents):
        if (parent / _REPO_SCHEMA_REL).is_file() or (parent / _REPO_ROM_DEFS_REL).is_file():
            return parent
    return None


def discover_default_data_pack(
    *,
    plugin_settings: Mapping[str, Any] | None = None,
    repo_root: Path | str | None = None,
) -> VqDataPack:
    """Locate the active VQ data pack without raising if optional files are absent."""
    # 1. Explicit environment override
    env_override = os.environ.get(VQ_DATA_PACK_ENV_VAR, "").strip()
    if env_override:
        cand = Path(env_override).expanduser()
        if cand.exists():
            return load_data_pack(cand)

    # 2. Explicit plugin settings override
    if isinstance(plugin_settings, Mapping):
        cfg_override = str(plugin_settings.get("data_pack_path") or "").strip()
        if cfg_override:
            cand = Path(cfg_override).expanduser()
            if cand.exists():
                return load_data_pack(cand)

    # 3. Explicit repo_root argument
    if repo_root is not None:
        root = Path(repo_root).expanduser().resolve()
        if root.exists():
            return load_data_pack(root)

    # 4. Bundled data/ inside a .zip archive
    zip_archive = _detect_zip_archive()
    if zip_archive is not None:
        pack = load_data_pack_from_zip(zip_archive)
        if pack.has_telemetry_schema or pack.has_watch_catalog or pack.has_rom_defs:
            return pack

    # 5. Bundled data/ directory beside this plugin module
    module_dir = Path(__file__).resolve().parent
    bundled_dir = module_dir / "data"
    if bundled_dir.is_dir():
        pack = load_data_pack(bundled_dir)
        if pack.has_telemetry_schema or pack.has_watch_catalog or pack.has_rom_defs:
            return pack

    # 6. Auto-discover from a local vq repository checkout
    found_repo = _discover_repo_root(module_dir)
    if found_repo is not None:
        return load_data_pack(found_repo)

    return VqDataPack(
        pack_id="nulz.vq",
        version=VQ_DATA_PACK_SCHEMA_VERSION,
        source_dir=module_dir,
    )


__all__ = [
    "VQ_DATA_PACK_ENV_VAR",
    "VQ_DATA_PACK_SCHEMA_VERSION",
    "VqDataPack",
    "discover_default_data_pack",
    "load_data_pack",
    "load_data_pack_from_zip",
]
