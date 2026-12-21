#!/usr/bin/env python3
"""Build a self-contained distribution archive for the ``nulz.vq`` external plugin.

Produces:
- ``nulz-plugin-vq-v<version>.zip``
- ``SHA256SUMS.txt``

Enforces ``nulz`` ``PluginHost`` archive safety limits (<= 512 members,
<= 32 MiB uncompressed, no symlinks, deterministic paths and timestamps).
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sys
import tomllib
import zipfile

MAX_ZIP_MEMBERS = 512
MAX_ZIP_UNCOMPRESSED_BYTES = 32 * 1024 * 1024
DETERMINISTIC_ZIP_DATE = (2025, 1, 1, 0, 0, 0)

PLUGIN_ROOT_FILES: tuple[str, ...] = (
    "plugin.toml",
    "plugin.py",
    "data_pack.py",
    "checksums.py",
    "diagnostics.py",
    "presets.py",
    "events.py",
    "protocols.py",
    "flashers.py",
    "live_tuning.py",
    "mcp_ext.py",
    "README.md",
)

HITACHI_FLASHER_MODULES: tuple[str, ...] = (
    "__init__.py",
    "candlelight_isotp.py",
    "crypto.py",
    "eep_kernel_client.py",
    "eep_kernel_payload.py",
    "isotp.py",
    "protocol.py",
    "simulator.py",
)

DATA_PACK_ASSETS: tuple[tuple[str, str], ...] = (
    ("patches/can-telemetry-schema.json", "data/can-telemetry-schema.json"),
    ("patches/can-telemetry-watch-catalog.json", "data/can-telemetry-watch-catalog.json"),
)
ROM_DEFS_REPO_REL = "defs/rom-defs"
ROM_DEFS_ZIP_DIR = "data/rom-defs"
ROM_DEFS_INDEX_NAME = "index.json"

_REWRITE_FROM_DOT = re.compile(r"^(\s*)from tools\.hitachi_flasher\.([A-Za-z0-9_]+)\b", re.MULTILINE)
_REWRITE_FROM_ROOT = re.compile(r"^(\s*)from tools\.hitachi_flasher import\b", re.MULTILINE)
_REWRITE_LT_CRC_IMPORT = re.compile(
    r"^from tools\.logs\.can_telemetry_schema import crc16_ccitt_false\s*$",
    re.MULTILINE,
)

_INLINE_CRC16_CCITT_FALSE = (
    'def crc16_ccitt_false(data: bytes) -> int:\n'
    '    """Compute CRC-16/CCITT-FALSE over ``data``."""\n'
    '    value = 0xFFFF\n'
    '    for byte in bytes(data):\n'
    '        value ^= byte << 8\n'
    '        for _ in range(8):\n'
    '            value = (\n'
    '                ((value << 1) ^ 0x1021) & 0xFFFF\n'
    '                if value & 0x8000\n'
    '                else (value << 1) & 0xFFFF\n'
    '            )\n'
    '    return value'
)


@dataclass(frozen=True)
class BuildSummary:
    zip_path: Path
    checksums_path: Path
    version: str
    sha256: str
    file_count: int
    uncompressed_bytes: int
    compressed_bytes: int


def _rewrite_hitachi_imports(source_text: str) -> str:
    """Rewrite ``from tools.hitachi_flasher...`` imports to relative imports for bundling."""
    text = _REWRITE_FROM_DOT.sub(r"\1from .\2", source_text)
    text = _REWRITE_FROM_ROOT.sub(r"\1from . import", text)
    return text


def _rewrite_live_tuning_protocol(source_text: str) -> str:
    """Make bundled ``live_tuning_protocol.py`` self-contained with zero ``tools.logs`` imports."""
    text = _REWRITE_LT_CRC_IMPORT.sub(_INLINE_CRC16_CCITT_FALSE, source_text)
    if "from tools." in text or "import tools" in text:
        raise ValueError(
            "bundled live_tuning_protocol.py still contains repository-internal tools.* imports"
        )
    return text


def _read_plugin_version(plugin_dir: Path) -> str:
    raw = tomllib.loads((plugin_dir / "plugin.toml").read_text(encoding="utf-8"))
    ver = str(raw.get("plugin", {}).get("version") or "").strip()
    if not ver:
        raise ValueError("plugin.toml is missing [plugin].version")
    return ver


def _build_pack_toml(version: str) -> bytes:
    text = (
        "[pack]\n"
        'id = "nulz.vq"\n'
        f'version = "{version}"\n'
        'telemetry_schema = "can-telemetry-schema.json"\n'
        'watch_catalog = "can-telemetry-watch-catalog.json"\n'
        'rom_defs = "rom-defs"\n'
    )
    return text.encode("utf-8")


def _load_rom_layout_map(repo_root: Path) -> dict[str, str]:
    """Map each ROM xmlid to its layout id from ``rom-images/homology.toml``."""
    homology_path = repo_root / "rom-images" / "homology.toml"
    if not homology_path.is_file():
        return {}
    doc = tomllib.loads(homology_path.read_text(encoding="utf-8"))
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
            for layout_id, member in layouts.items():
                mapping[str(member)] = str(layout_id)
    return mapping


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
            f"sharded index {field_name} must be a plain .json filename, got {raw!r}"
        )
    return name


def _collect_sharded_rom_defs(rom_defs_dir: Path) -> list[tuple[str, bytes]]:
    """Collect ``defs/rom-defs/index.json`` and its referenced shards into ``data/rom-defs/``."""
    index_path = rom_defs_dir / ROM_DEFS_INDEX_NAME
    if index_path.is_symlink() or not index_path.is_file():
        raise FileNotFoundError(
            f"sharded ROM definitions directory {rom_defs_dir} is missing {ROM_DEFS_INDEX_NAME}"
        )
    index_bytes = index_path.read_bytes()
    doc = json.loads(index_bytes.decode("utf-8"))
    if not isinstance(doc, dict) or doc.get("pack_format") != "sharded-v1":
        raise ValueError(
            f"invalid sharded ROM definitions index in {index_path} (expected pack_format='sharded-v1')"
        )
    raw_shards = doc.get("shards")
    if not isinstance(raw_shards, list) or not raw_shards:
        raise ValueError(f"sharded index {index_path} contains no 'shards' entries")

    referenced: list[str] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw_shards):
        if not isinstance(entry, dict):
            raise ValueError(f"{index_path}: shards[{idx}] must be an object")
        fname = _validate_shard_filename(entry.get("file"), field_name=f"shards[{idx}].file")
        if fname in seen:
            raise ValueError(f"{index_path}: duplicate shard file {fname!r}")
        seen.add(fname)
        referenced.append(fname)

    sup_raw = doc.get("supersessions_file")
    if sup_raw is not None:
        sup_name = _validate_shard_filename(sup_raw, field_name="supersessions_file")
        if sup_name in seen:
            raise ValueError(f"{index_path}: supersessions_file {sup_name!r} collides with shard")
        seen.add(sup_name)
        referenced.append(sup_name)

    out: list[tuple[str, bytes]] = [(f"{ROM_DEFS_ZIP_DIR}/{ROM_DEFS_INDEX_NAME}", index_bytes)]
    for fname in sorted(referenced):
        src = rom_defs_dir / fname
        if src.is_symlink() or not src.is_file():
            raise FileNotFoundError(
                f"sharded ROM definitions file {fname!r} referenced by {index_path} is missing"
            )
        out.append((f"{ROM_DEFS_ZIP_DIR}/{fname}", src.read_bytes()))
    return out


def _collect_rom_defs(rom_defs_path: Path, *, repo_root: Path) -> list[tuple[str, bytes]]:
    """Package ROM definitions from a sharded directory or legacy single JSON file."""
    if rom_defs_path.is_dir():
        return _collect_sharded_rom_defs(rom_defs_path)
    return _split_rom_defs(rom_defs_path, repo_root=repo_root)


def _split_rom_defs(rom_defs_path: Path, *, repo_root: Path) -> list[tuple[str, bytes]]:
    """Split a legacy single-file ROM defs JSON into ``data/rom-defs/`` members."""
    doc = json.loads(rom_defs_path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"invalid ROM definitions root in {rom_defs_path}")
    schema_version = doc.get("schema_version", 1)
    generated_by = doc.get("generated_by")
    roms = doc.get("roms") or []
    if not isinstance(roms, list) or not roms:
        raise ValueError(f"ROM definitions in {rom_defs_path} contain no 'roms' entries")
    supersessions = doc.get("supersessions") or {}

    layout_map = _load_rom_layout_map(repo_root)
    grouped: dict[str, list[dict]] = {}
    for entry in roms:
        xmlid = str(entry["rom_id"]["xmlid"])
        raw_key = layout_map.get(xmlid)
        if not raw_key:
            raw_key = str(entry.get("inherits_tables_from") or xmlid)
        key = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_key.strip()).lower()
        if not key or key == "supersessions":
            raise ValueError(f"invalid layout file key {key!r} for ROM {xmlid!r}")
        grouped.setdefault(key, []).append(entry)

    out: list[tuple[str, bytes]] = []
    for key in sorted(grouped):
        payload: dict = {"schema_version": schema_version}
        if generated_by:
            payload["generated_by"] = generated_by
        payload["roms"] = grouped[key]
        raw = (json.dumps(payload, separators=(",", ":"), ensure_ascii=True) + "\n").encode("utf-8")
        out.append((f"{ROM_DEFS_ZIP_DIR}/{key}.romdef.json", raw))

    if supersessions:
        sup_payload: dict = {"schema_version": schema_version}
        if generated_by:
            sup_payload["generated_by"] = generated_by
        sup_payload["supersessions"] = supersessions
        sup_raw = (
            json.dumps(sup_payload, separators=(",", ":"), ensure_ascii=True) + "\n"
        ).encode("utf-8")
        out.append((f"{ROM_DEFS_ZIP_DIR}/supersessions.romdef.json", sup_raw))
    return out


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def build_plugin_archive(
    *,
    output_dir: Path | str,
    plugin_dir: Path | str | None = None,
    repo_root: Path | str | None = None,
    version: str | None = None,
) -> BuildSummary:
    """Package ``nulz.vq`` into ``nulz-plugin-vq-v<version>.zip`` + ``SHA256SUMS.txt``."""
    pdir = Path(plugin_dir).resolve() if plugin_dir is not None else Path(__file__).resolve().parent
    rroot = Path(repo_root).resolve() if repo_root is not None else pdir.parents[1]
    ver = (version or _read_plugin_version(pdir)).strip().lstrip("v")
    if not ver:
        raise ValueError("version cannot be empty")

    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_name = f"nulz-plugin-vq-v{ver}.zip"
    zip_path = out_dir / zip_name
    checksums_path = out_dir / "SHA256SUMS.txt"

    entries: list[tuple[str, bytes]] = []

    # 1. Plugin root modules & plugin.toml
    for rel_name in PLUGIN_ROOT_FILES:
        src = pdir / rel_name
        if src.is_symlink() or not src.is_file():
            raise FileNotFoundError(f"required plugin file missing or symlink: {src}")
        raw_bytes = src.read_bytes()
        if rel_name == "plugin.toml" and version is not None:
            raw_text = raw_bytes.decode("utf-8")
            raw_text = re.sub(
                r'(?m)^version\s*=\s*"[^"]*"',
                f'version = "{ver}"',
                raw_text,
                count=1,
            )
            raw_bytes = raw_text.encode("utf-8")
        entries.append((rel_name, raw_bytes))

    # 2. Bundled hitachi_flasher package (with self-contained relative imports)
    hf_dir = rroot / "tools" / "hitachi_flasher"
    if not hf_dir.is_dir():
        raise FileNotFoundError(f"tools/hitachi_flasher directory not found under {rroot}")
    for mod_name in HITACHI_FLASHER_MODULES:
        src = hf_dir / mod_name
        if src.is_symlink() or not src.is_file():
            raise FileNotFoundError(f"required hitachi_flasher module missing: {src}")
        rewritten = _rewrite_hitachi_imports(src.read_text(encoding="utf-8"))
        entries.append((f"hitachi_flasher/{mod_name}", rewritten.encode("utf-8")))

    # 2b. Bundled live_tuning_protocol.py (self-contained with zero tools.logs imports)
    lt_proto_src = rroot / "tools" / "logs" / "live_tuning_protocol.py"
    if lt_proto_src.is_symlink() or not lt_proto_src.is_file():
        raise FileNotFoundError(
            f"required live_tuning_protocol.py missing or symlink: {lt_proto_src}"
        )
    lt_proto_rewritten = _rewrite_live_tuning_protocol(
        lt_proto_src.read_text(encoding="utf-8")
    )
    entries.append(("live_tuning_protocol.py", lt_proto_rewritten.encode("utf-8")))

    # 3. Bundled data pack (pack.toml + telemetry schema + watch catalog + split ROM defs)
    entries.append(("data/pack.toml", _build_pack_toml(ver)))
    for repo_rel, zip_rel in DATA_PACK_ASSETS:
        src = rroot / repo_rel
        if src.is_symlink() or not src.is_file():
            raise FileNotFoundError(f"required data-pack asset missing: {src}")
        entries.append((zip_rel, src.read_bytes()))
    rom_defs_src = rroot / ROM_DEFS_REPO_REL
    if rom_defs_src.is_symlink() or not rom_defs_src.exists():
        raise FileNotFoundError(f"required data-pack asset missing: {rom_defs_src}")
    entries.extend(_collect_rom_defs(rom_defs_src, repo_root=rroot))

    # Enforce deterministic order and PluginHost safety caps before writing.
    entries.sort(key=lambda item: item[0])
    total_files = len(entries)
    total_uncompressed = sum(len(payload) for _name, payload in entries)
    if total_files > MAX_ZIP_MEMBERS:
        raise ValueError(
            f"archive member count {total_files} exceeds PluginHost limit {MAX_ZIP_MEMBERS}"
        )
    if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
        raise ValueError(
            f"archive uncompressed size {total_uncompressed} bytes exceeds "
            f"PluginHost limit {MAX_ZIP_UNCOMPRESSED_BYTES} bytes"
        )

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for arcname, payload in entries:
            info = zipfile.ZipInfo(filename=arcname, date_time=DETERMINISTIC_ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            zf.writestr(info, payload)

    digest = _sha256_file(zip_path)
    checksums_path.write_text(f"{digest}  {zip_name}\n", encoding="utf-8")

    return BuildSummary(
        zip_path=zip_path,
        checksums_path=checksums_path,
        version=ver,
        sha256=digest,
        file_count=total_files,
        uncompressed_bytes=total_uncompressed,
        compressed_bytes=zip_path.stat().st_size,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the self-contained nulz.vq external plugin archive and SHA256SUMS.txt."
    )
    parser.add_argument(
        "--output",
        "-o",
        default="tmp/nulz-plugin-vq",
        help="Output directory for nulz-plugin-vq-v<version>.zip and SHA256SUMS.txt",
    )
    parser.add_argument(
        "--version",
        default=None,
        help="Override plugin version (defaults to [plugin].version in plugin.toml)",
    )
    parser.add_argument(
        "--repo-root",
        default=None,
        help="Path to the vq repository root (auto-detected by default)",
    )
    args = parser.parse_args(argv)

    summary = build_plugin_archive(
        output_dir=args.output,
        repo_root=args.repo_root,
        version=args.version,
    )
    print(f"Built {summary.zip_path}")
    print(f"  Version:      {summary.version}")
    print(f"  Files:        {summary.file_count} / {MAX_ZIP_MEMBERS}")
    print(
        f"  Uncompressed: {summary.uncompressed_bytes:,} B "
        f"({summary.uncompressed_bytes / (1024 * 1024):.2f} MiB / 32.00 MiB)"
    )
    print(
        f"  Compressed:   {summary.compressed_bytes:,} B "
        f"({summary.compressed_bytes / (1024 * 1024):.2f} MiB)"
    )
    print(f"  SHA-256:      {summary.sha256}")
    print(f"  Checksums:    {summary.checksums_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
