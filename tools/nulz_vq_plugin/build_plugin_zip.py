"""Build a self-contained distribution archive for the ``nulz.vq`` external plugin.

Produces:
- ``nulz-plugin-vq-v<version>.zip``
- ``SHA256SUMS.txt``

Enforces ``nulz`` ``PluginHost`` archive safety limits (<= 512 members,
<= 32 MiB uncompressed, no symlinks, deterministic paths and timestamps).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tomllib
import zipfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.mapkit import rom_defs_pack  # noqa: E402
from tools.nulz_vq_plugin.data_pack import (  # noqa: E402
    VQ_DATA_PACK_ID,
    VQ_DATA_PACK_NAME,
    VQ_ROM_DEFS_NAME,
)

MAX_ZIP_MEMBERS = 512
MAX_ZIP_UNCOMPRESSED_BYTES = 32 * 1024 * 1024
DETERMINISTIC_ZIP_DATE = (2025, 1, 1, 0, 0, 0)

PLUGIN_ROOT_FILES: tuple[str, ...] = (
    "plugin.toml",
    "plugin.py",
    "data_pack.py",
    "demo.py",
    "demo_model.py",
    "checksums.py",
    "diagnostics.py",
    "presets.py",
    "events.py",
    "protocols.py",
    "protocols_ncs.py",
    "protocols_tcm.py",
    "watch.py",
    "kwp2000_kline.py",
    "flashers_tcm.py",
    "flashers_hitachi_support.py",
    "flashers.py",
    "live_tuning_types.py",
    "live_tuning_transport.py",
    "live_tuning_lifecycle.py",
    "live_tuning_pool.py",
    "live_tuning_tx.py",
    "live_tuning.py",
    "mcp_ext.py",
    "README.md",
)

HITACHI_FLASHER_MODULES: tuple[str, ...] = (
    "__init__.py",
    "crypto.py",
    "eep_kernel_client.py",
    "eep_kernel_ops.py",
    "eep_kernel_payload.py",
    "eep_kernel_protocol.py",
    "isotp.py",
    "protocol.py",
    "protocol_ners.py",
    "protocol_probe.py",
    "protocol_read.py",
    "protocol_types.py",
    "simulator.py",
    "simulator_bootloader.py",
    "simulator_eep.py",
)

DATA_PACK_ASSETS: tuple[tuple[str, str], ...] = (
    ("patches/can_telemetry/can-telemetry-schema.json", "data/can-telemetry-schema.json"),
    ("defs/telemetry/vq-telemetry-def.json", "data/vq-telemetry-def.json"),
    (
        "patches/can_telemetry/can-telemetry-watch-catalog.json",
        "data/can-telemetry-watch-catalog.json",
    ),
)
ROM_DEFS_REPO_REL = "defs/rom-defs"
ROM_DEFS_ZIP_DIR = "data/rom-defs"
ROM_DEFS_INDEX_NAME = "index.json"

_REWRITE_FROM_DOT = re.compile(
    r"^(\s*)from tools\.hitachi_flasher\.([A-Za-z0-9_]+)\b", re.MULTILINE
)
_REWRITE_FROM_ROOT = re.compile(r"^(\s*)from tools\.hitachi_flasher import\b", re.MULTILINE)
_REWRITE_LT_CRC_IMPORT = re.compile(
    r"^from tools\.logs\.can_telemetry_schema import crc16_ccitt_false\s*$",
    re.MULTILINE,
)

_INLINE_CRC16_CCITT_FALSE = (
    "def crc16_ccitt_false(data: bytes) -> int:\n"
    '    """Compute CRC-16/CCITT-FALSE over ``data``."""\n'
    "    value = 0xFFFF\n"
    "    for byte in bytes(data):\n"
    "        value ^= byte << 8\n"
    "        for _ in range(8):\n"
    "            value = (\n"
    "                ((value << 1) ^ 0x1021) & 0xFFFF\n"
    "                if value & 0x8000\n"
    "                else (value << 1) & 0xFFFF\n"
    "            )\n"
    "    return value"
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
    return _REWRITE_FROM_ROOT.sub(r"\1from . import", text)


def _rewrite_live_tuning_protocol(source_text: str) -> str:
    """Make bundled ``live_tuning_protocol.py`` self-contained with zero ``tools.logs`` imports."""
    text = _REWRITE_LT_CRC_IMPORT.sub(_INLINE_CRC16_CCITT_FALSE, source_text)
    if "from tools." in text or "import tools" in text:
        raise ValueError(
            "bundled live_tuning_protocol.py still contains repository-internal tools.* imports"
        )
    return text


def _read_plugin_meta(plugin_dir: Path) -> tuple[str, str]:
    raw = tomllib.loads((plugin_dir / "plugin.toml").read_text(encoding="utf-8"))
    plugin_tbl = raw.get("plugin", {})
    plugin_id = str(plugin_tbl.get("id") or "").strip()
    ver = str(plugin_tbl.get("version") or "").strip()
    if not plugin_id:
        raise ValueError("plugin.toml is missing [plugin].id")
    if not ver:
        raise ValueError("plugin.toml is missing [plugin].version")
    return plugin_id, ver


def _build_pack_toml(version: str, *, pack_id: str = VQ_DATA_PACK_ID) -> bytes:
    lines = [
        "[pack]",
        f"id = {json.dumps(pack_id)}",
        f"name = {json.dumps(VQ_DATA_PACK_NAME)}",
        f"rom_defs_name = {json.dumps(VQ_ROM_DEFS_NAME)}",
        f"version = {json.dumps(version)}",
        'telemetry_schema = "can-telemetry-schema.json"',
        'telemetry_def = "vq-telemetry-def.json"',
        'watch_catalog = "can-telemetry-watch-catalog.json"',
        'rom_defs = "rom-defs"',
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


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


def _collect_sharded_rom_defs(rom_defs_dir: Path) -> list[tuple[str, bytes]]:
    """Collect ``defs/rom-defs/index.json`` and its referenced shards into ``data/rom-defs/``."""
    index_path = rom_defs_dir / ROM_DEFS_INDEX_NAME
    if index_path.is_symlink() or not index_path.is_file():
        raise FileNotFoundError(
            f"sharded ROM definitions directory {rom_defs_dir} is missing {ROM_DEFS_INDEX_NAME}"
        )
    index_bytes = index_path.read_bytes()
    doc = json.loads(index_bytes.decode("utf-8"))
    shards, sup_file, _exact, _upper = rom_defs_pack.parse_sharded_index(
        doc, source_label=str(index_path)
    )
    referenced = [fname for fname, _roms in shards]
    if sup_file is not None:
        referenced.append(sup_file)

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
        raise TypeError(f"invalid ROM definitions root in {rom_defs_path}")
    schema_version = doc.get("schema_version", 1)
    generated_by = doc.get("generated_by")
    roms = doc.get("roms") or []
    if not isinstance(roms, list) or not roms:
        raise ValueError(f"ROM definitions in {rom_defs_path} contain no 'roms' entries")
    supersessions = doc.get("supersessions") or {}

    layout_map = _load_rom_layout_map(repo_root)
    grouped: dict[str, list[dict[str, object]]] = {}
    for entry in roms:
        xmlid = str(entry["rom_id"]["xmlid"])
        raw_key = layout_map.get(xmlid)
        if raw_key is None or not raw_key:
            raw_key = str(entry.get("inherits_tables_from") or xmlid)
        key = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_key.strip()).lower()
        if not key or key == "supersessions":
            raise ValueError(f"invalid layout file key {key!r} for ROM {xmlid!r}")
        grouped.setdefault(key, []).append(entry)

    out: list[tuple[str, bytes]] = []
    for key in sorted(grouped):
        payload: dict[str, object] = {"schema_version": schema_version}
        if generated_by:
            payload["generated_by"] = generated_by
        payload["roms"] = grouped[key]
        raw = (json.dumps(payload, separators=(",", ":"), ensure_ascii=True) + "\n").encode("utf-8")
        out.append((f"{ROM_DEFS_ZIP_DIR}/{key}.romdef.json", raw))

    if supersessions:
        sup_payload: dict[str, object] = {"schema_version": schema_version}
        if generated_by:
            sup_payload["generated_by"] = generated_by
        sup_payload["supersessions"] = supersessions
        sup_raw = (json.dumps(sup_payload, separators=(",", ":"), ensure_ascii=True) + "\n").encode(
            "utf-8"
        )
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


def _collect_plugin_root_entries(
    plugin_dir: Path,
    *,
    ver: str,
    override_version: bool,
) -> list[tuple[str, bytes]]:
    entries: list[tuple[str, bytes]] = []
    for rel_name in PLUGIN_ROOT_FILES:
        src = plugin_dir / rel_name
        if src.is_symlink() or not src.is_file():
            raise FileNotFoundError(f"required plugin file missing or symlink: {src}")
        raw_bytes = src.read_bytes()
        if rel_name == "plugin.toml" and override_version:
            raw_text = raw_bytes.decode("utf-8")
            raw_text = re.sub(
                r'(?m)^version\s*=\s*"[^"]*"',
                f'version = "{ver}"',
                raw_text,
                count=1,
            )
            raw_bytes = raw_text.encode("utf-8")
        entries.append((rel_name, raw_bytes))
    return entries


def _collect_hitachi_flasher_entries(repo_root: Path) -> list[tuple[str, bytes]]:
    hf_dir = repo_root / "tools" / "hitachi_flasher"
    if not hf_dir.is_dir():
        raise FileNotFoundError(f"tools/hitachi_flasher directory not found under {repo_root}")
    entries: list[tuple[str, bytes]] = []
    for mod_name in HITACHI_FLASHER_MODULES:
        src = hf_dir / mod_name
        if src.is_symlink() or not src.is_file():
            raise FileNotFoundError(f"required hitachi_flasher module missing: {src}")
        rewritten = _rewrite_hitachi_imports(src.read_text(encoding="utf-8"))
        entries.append((f"hitachi_flasher/{mod_name}", rewritten.encode("utf-8")))
    return entries


def _collect_data_pack_entries(
    repo_root: Path,
    *,
    ver: str,
    pack_id: str,
) -> list[tuple[str, bytes]]:
    entries: list[tuple[str, bytes]] = [
        (
            "data/pack.toml",
            _build_pack_toml(ver, pack_id=pack_id),
        )
    ]
    for repo_rel, zip_rel in DATA_PACK_ASSETS:
        src = repo_root / repo_rel
        if src.is_symlink() or not src.is_file():
            raise FileNotFoundError(f"required data-pack asset missing: {src}")
        entries.append((zip_rel, src.read_bytes()))
    rom_defs_src = repo_root / ROM_DEFS_REPO_REL
    if rom_defs_src.is_symlink() or not rom_defs_src.exists():
        raise FileNotFoundError(f"required data-pack asset missing: {rom_defs_src}")
    entries.extend(_collect_rom_defs(rom_defs_src, repo_root=repo_root))
    return entries


def _write_deterministic_zip(zip_path: Path, entries: list[tuple[str, bytes]]) -> int:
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
    return total_uncompressed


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
    plugin_id, toml_ver = _read_plugin_meta(pdir)
    ver = (version or toml_ver).strip().lstrip("v")
    if not ver:
        raise ValueError("version cannot be empty")

    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_name = f"nulz-plugin-vq-v{ver}.zip"
    zip_path = out_dir / zip_name
    checksums_path = out_dir / "SHA256SUMS.txt"

    lt_proto_src = rroot / "tools" / "logs" / "live_tuning_protocol.py"
    if lt_proto_src.is_symlink() or not lt_proto_src.is_file():
        raise FileNotFoundError(
            f"required live_tuning_protocol.py missing or symlink: {lt_proto_src}"
        )
    lt_proto_rewritten = _rewrite_live_tuning_protocol(lt_proto_src.read_text(encoding="utf-8"))

    entries: list[tuple[str, bytes]] = []
    entries.extend(
        _collect_plugin_root_entries(pdir, ver=ver, override_version=version is not None)
    )
    entries.extend(_collect_hitachi_flasher_entries(rroot))
    entries.append(("live_tuning_protocol.py", lt_proto_rewritten.encode("utf-8")))
    entries.extend(_collect_data_pack_entries(rroot, ver=ver, pack_id=plugin_id))

    total_uncompressed = _write_deterministic_zip(zip_path, entries)
    digest = _sha256_file(zip_path)
    checksums_path.write_text(f"{digest}  {zip_name}\n", encoding="utf-8")

    return BuildSummary(
        zip_path=zip_path,
        checksums_path=checksums_path,
        version=ver,
        sha256=digest,
        file_count=len(entries),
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
