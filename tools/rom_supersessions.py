"""Load, validate, and project the single-hop factory ROM supersession registry."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import re
import sys
import tomllib
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from romcore import rom_checksums  # noqa: E402

SCHEMA_VERSION = 1
DEFAULT_REGISTRY = ROOT / "defs/rom-supersessions.toml"
IMAGE_REGISTRY = "rom-images/roms.csv"
IDENTITY_REGISTRY = "defs/rom-identities.toml"
HOMOLOGY_REGISTRY = "rom-images/homology.toml"
CHECKSUM_REGISTRY = "patches/checksum-layouts.toml"

BOOTLOADER_HASH_START = 0x0000
BOOTLOADER_HASH_END = 0x6EFE
KEY32_OFFSET = 0x5FE0
BOOT_SUM16_OFFSET = 0x5FFE
LOW_ROM_END = 0x8200
EMBEDDED_ROM_ID_START = 0x8204
EMBEDDED_ROM_ID_END = 0x820F
EMBEDDED_ROM_ID_COPY2_START = 0x820F
EMBEDDED_ROM_ID_COPY2_END = 0x821A
EMBEDDED_ROM_ID_BLOCK_END = 0x821A

VALID_KINDS = frozenset({"factory-update"})
MCU_FLASH_SIZES: dict[str, int] = {
    "SH7058": 0x100000,
    "SH7059": 0x180000,
}
SENTINEL_KEY32_VALUES = frozenset({0x00000000, 0xFFFFFFFF})
SENTINEL_BOOTLOADER_SHA256 = frozenset(
    {
        hashlib.sha256(b"\x00" * (BOOTLOADER_HASH_END - BOOTLOADER_HASH_START)).hexdigest(),
        hashlib.sha256(b"\xff" * (BOOTLOADER_HASH_END - BOOTLOADER_HASH_START)).hexdigest(),
    }
)

_ROM_ID_RE = re.compile(r"^[A-Z0-9]{4,8}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_EMBEDDED_ROM_ID_RE = re.compile(r"^1([A-Z0-9]{5})0{5}$")

REQUIRED_ENTRY_KEYS = frozenset(
    {
        "target",
        "mcu",
        "flash_size",
        "required_key32",
        "allowed_bootloader_sha256",
        "trim_scope",
        "evidence",
    }
)
OPTIONAL_ENTRY_KEYS = frozenset(
    {
        "kind",
        "requires_full_write",
        "tcm_pairing_note",
    }
)
ALLOWED_ENTRY_KEYS = REQUIRED_ENTRY_KEYS | OPTIONAL_ENTRY_KEYS


class SupersessionError(ValueError):
    """Raised when a supersession registry or candidate image fails validation."""


@dataclass(frozen=True)
class Supersession:
    """One validated single-hop factory ROM supersession entry (source -> target)."""

    source: str
    target: str
    mcu: str
    flash_size: int
    required_key32: tuple[int, ...]
    allowed_bootloader_sha256: tuple[str, ...]
    trim_scope: str
    evidence: str
    kind: str = "factory-update"
    requires_full_write: bool = True
    tcm_pairing_note: str = ""


def bootloader_sha256(data: bytes | bytearray) -> str:
    """Return lowercase SHA-256 hex digest over the low-ROM bootloader [0x0000..0x6EFE)."""
    raw = bytes(data)
    if len(raw) < BOOTLOADER_HASH_END:
        raise SupersessionError(
            f"image too short for bootloader digest: {len(raw):#x} < {BOOTLOADER_HASH_END:#x}"
        )
    return hashlib.sha256(raw[BOOTLOADER_HASH_START:BOOTLOADER_HASH_END]).hexdigest()


def key32_5fe0(data: bytes | bytearray) -> int:
    """Extract the big-endian u32 Feistel key stored at 0x5FE0."""
    raw = bytes(data)
    if len(raw) < KEY32_OFFSET + 4:
        raise SupersessionError(
            f"image too short for key32@0x5FE0: {len(raw):#x} < {KEY32_OFFSET + 4:#x}"
        )
    return int.from_bytes(raw[KEY32_OFFSET : KEY32_OFFSET + 4], "big")


def has_real_bootloader(data: bytes | bytearray) -> bool:
    """Return True when [0x0000..0x6EFE) holds non-erased bootloader bytes."""
    raw = bytes(data)
    if len(raw) < BOOTLOADER_HASH_END:
        return False
    region = raw[BOOTLOADER_HASH_START:BOOTLOADER_HASH_END]
    return any(byte != 0xFF for byte in region) and any(byte != 0x00 for byte in region)


def verify_boot_sum16(data: bytes | bytearray) -> tuple[bool, int, int]:
    """Verify low-ROM boot_sum16 over [0x0000..0x5FFE) against u16 stored at 0x5FFE."""
    raw = bytes(data)
    if len(raw) < BOOT_SUM16_OFFSET + 2:
        raise SupersessionError(
            f"image too short for boot_sum16@0x5FFE: {len(raw):#x} < {BOOT_SUM16_OFFSET + 2:#x}"
        )
    stored = int.from_bytes(raw[BOOT_SUM16_OFFSET : BOOT_SUM16_OFFSET + 2], "big")
    words = array("H")
    words.frombytes(memoryview(raw)[:BOOT_SUM16_OFFSET])
    if sys.byteorder != "big":
        words.byteswap()
    calculated = sum(words) & 0xFFFF
    return stored == calculated, stored, calculated


def extract_embedded_rom_id(data: bytes | bytearray) -> str:
    """Extract the uppercase ROM ID from the dual ASCII stamps at [0x8204..0x821A)."""
    raw = bytes(data)
    if len(raw) < EMBEDDED_ROM_ID_BLOCK_END:
        raise SupersessionError(
            f"image too short for embedded ROM ID block: "
            f"{len(raw):#x} < {EMBEDDED_ROM_ID_BLOCK_END:#x}"
        )
    copy1 = raw[EMBEDDED_ROM_ID_START:EMBEDDED_ROM_ID_END]
    copy2 = raw[EMBEDDED_ROM_ID_COPY2_START:EMBEDDED_ROM_ID_COPY2_END]
    if copy1 != copy2:
        raise SupersessionError(
            f"embedded ROM ID copy mismatch: "
            f"[{EMBEDDED_ROM_ID_START:#x}..{EMBEDDED_ROM_ID_END:#x})={copy1!r} != "
            f"[{EMBEDDED_ROM_ID_COPY2_START:#x}..{EMBEDDED_ROM_ID_COPY2_END:#x})={copy2!r}"
        )
    try:
        text = copy1.decode("ascii")
    except UnicodeDecodeError as error:
        raise SupersessionError(
            f"embedded ROM ID at {EMBEDDED_ROM_ID_START:#x} is not ASCII: {copy1.hex()}"
        ) from error
    match = _EMBEDDED_ROM_ID_RE.fullmatch(text)
    if match is None:
        raise SupersessionError(
            f"embedded ROM ID at {EMBEDDED_ROM_ID_START:#x} is malformed: {text!r}"
        )
    return str(match.group(1))


def _parse_filesize(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise SupersessionError(f"invalid filesize in identity registry: {value!r}")
    return value


def _parse_rom_id(value: object, context: str) -> str:
    if not isinstance(value, str) or _ROM_ID_RE.fullmatch(value) is None:
        raise SupersessionError(f"{context}: expected uppercase alphanumeric ROM ID, got {value!r}")
    return value


def _parse_key32_item(item: object, item_ctx: str) -> int:
    if type(item) is int:
        value = item
    elif isinstance(item, str):
        text = item.strip()
        if not text:
            raise SupersessionError(f"{item_ctx}: empty key32 string")
        hex_part = text[2:] if text.startswith(("0x", "0X")) else text
        if not re.fullmatch(r"[0-9a-fA-F]{1,8}", hex_part):
            raise SupersessionError(f"{item_ctx}: invalid hex u32 {item!r}")
        value = int(hex_part, 16)
    else:
        raise SupersessionError(f"{item_ctx}: expected u32 integer or hex string, got {item!r}")
    if not 0 <= value <= 0xFFFFFFFF:
        raise SupersessionError(f"{item_ctx}: value {value:#x} out of u32 range")
    if value in SENTINEL_KEY32_VALUES:
        raise SupersessionError(f"{item_ctx}: sentinel key32 0x{value:08x} is forbidden")
    return value


def _parse_key32_list(raw: object, context: str) -> tuple[int, ...]:
    if not isinstance(raw, list) or not raw:
        raise SupersessionError(f"{context}: required_key32 must be a non-empty list")
    parsed: list[int] = []
    seen: set[int] = set()
    for index, item in enumerate(raw):
        item_ctx = f"{context}.required_key32[{index}]"
        value = _parse_key32_item(item, item_ctx)
        if value in seen:
            raise SupersessionError(f"{item_ctx}: duplicate key32 {value:#010x}")
        seen.add(value)
        parsed.append(value)
    return tuple(parsed)


def _parse_bootloader_hashes(raw: object, context: str) -> tuple[str, ...]:
    if not isinstance(raw, list) or not raw:
        raise SupersessionError(f"{context}: allowed_bootloader_sha256 must be a non-empty list")
    parsed: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        item_ctx = f"{context}.allowed_bootloader_sha256[{index}]"
        if not isinstance(item, str) or _SHA256_RE.fullmatch(item) is None:
            raise SupersessionError(
                f"{item_ctx}: expected lowercase 64-hex SHA-256 digest, got {item!r}"
            )
        if item in SENTINEL_BOOTLOADER_SHA256:
            raise SupersessionError(
                f"{item_ctx}: sentinel blank/erased bootloader SHA-256 {item} is forbidden"
            )
        if item in seen:
            raise SupersessionError(f"{item_ctx}: duplicate bootloader SHA-256 {item}")
        seen.add(item)
        parsed.append(item)
    return tuple(parsed)


def _parse_text_fields(row: Mapping[str, object], context: str) -> tuple[str, str, str]:
    trim_scope = row["trim_scope"]
    if not isinstance(trim_scope, str) or not trim_scope.strip():
        raise SupersessionError(f"{context}.trim_scope: must be non-empty text")
    tcm_pairing_note = row.get("tcm_pairing_note", "")
    if not isinstance(tcm_pairing_note, str):
        raise SupersessionError(f"{context}.tcm_pairing_note: must be a string")
    evidence = row["evidence"]
    if not isinstance(evidence, str) or not evidence.strip():
        raise SupersessionError(f"{context}.evidence: must be non-empty text")
    return trim_scope.strip(), tcm_pairing_note.strip(), evidence.strip()


def _parse_entry(raw_source: object, row: object, source_name: str) -> Supersession:
    context = f"{source_name} [supersede.{raw_source}]"
    source = _parse_rom_id(raw_source, f"{context} source key")
    if not isinstance(row, dict):
        raise SupersessionError(f"{context}: entry must be a TOML table")
    actual_keys = set(row)
    missing = sorted(REQUIRED_ENTRY_KEYS - actual_keys)
    extra = sorted(actual_keys - ALLOWED_ENTRY_KEYS)
    if missing or extra:
        raise SupersessionError(f"{context}: fields differ; missing={missing}; extra={extra}")

    target = _parse_rom_id(row["target"], f"{context}.target")
    if target == source:
        raise SupersessionError(f"{context}: source ROM {source} cannot supersede itself")
    kind = row.get("kind", "factory-update")
    if not isinstance(kind, str) or kind not in VALID_KINDS:
        raise SupersessionError(
            f"{context}.kind: unsupported kind {kind!r}; expected one of {sorted(VALID_KINDS)}"
        )
    mcu = row["mcu"]
    if not isinstance(mcu, str) or mcu not in MCU_FLASH_SIZES:
        raise SupersessionError(
            f"{context}.mcu: unsupported MCU {mcu!r}; expected one of {sorted(MCU_FLASH_SIZES)}"
        )
    flash_size = row["flash_size"]
    if type(flash_size) is not int or flash_size != MCU_FLASH_SIZES[mcu]:
        raise SupersessionError(
            f"{context}.flash_size: expected {MCU_FLASH_SIZES[mcu]:#x} for {mcu}, "
            f"got {flash_size!r}"
        )
    requires_full_write = row.get("requires_full_write", True)
    if type(requires_full_write) is not bool or not requires_full_write:
        raise SupersessionError(f"{context}.requires_full_write: must be true for ROM supersession")
    trim_scope, tcm_pairing_note, evidence = _parse_text_fields(row, context)
    return Supersession(
        source=source,
        target=target,
        mcu=mcu,
        flash_size=flash_size,
        required_key32=_parse_key32_list(row["required_key32"], context),
        allowed_bootloader_sha256=_parse_bootloader_hashes(
            row["allowed_bootloader_sha256"], context
        ),
        trim_scope=trim_scope,
        evidence=evidence,
        kind=kind,
        requires_full_write=True,
        tcm_pairing_note=tcm_pairing_note,
    )


def parse_registry(
    document: object,
    *,
    source_name: str = "<memory>",
) -> dict[str, Supersession]:
    """Parse and statically validate a decoded TOML supersession registry document."""
    if not isinstance(document, dict):
        raise SupersessionError(f"{source_name}: expected a TOML table")
    if set(document) != {"schema_version", "supersede"}:
        missing = sorted({"schema_version", "supersede"} - set(document))
        extra = sorted(set(document) - {"schema_version", "supersede"})
        raise SupersessionError(
            f"{source_name}: top-level keys differ; missing={missing}; extra={extra}"
        )
    version = document["schema_version"]
    if type(version) is not int or version != SCHEMA_VERSION:
        raise SupersessionError(
            f"{source_name}: unsupported schema_version {version!r} (expected {SCHEMA_VERSION})"
        )
    raw_table = document["supersede"]
    if not isinstance(raw_table, dict):
        raise SupersessionError(f"{source_name}: [supersede] must be a TOML table")

    entries: dict[str, Supersession] = {}
    for raw_source in sorted(raw_table):
        entry = _parse_entry(raw_source, raw_table[raw_source], source_name)
        entries[entry.source] = entry

    check_single_hop_acyclic(entries, source_name=source_name)
    return entries


def check_single_hop_acyclic(
    entries: dict[str, Supersession],
    *,
    source_name: str = "<memory>",
) -> None:
    sources = set(entries)
    for source, entry in entries.items():
        if entry.source != source:
            raise SupersessionError(
                f"{source_name}: key {source!r} disagrees with entry.source {entry.source!r}"
            )
        if entry.target == source:
            raise SupersessionError(
                f"{source_name}: self-supersession {source} -> {entry.target} is forbidden"
            )
        if entry.target in sources:
            raise SupersessionError(
                f"{source_name}: multi-hop or cyclic supersession forbidden: "
                f"{source} -> {entry.target} (target is itself a superseded source)"
            )


def load_registry(path: Path | str = DEFAULT_REGISTRY) -> dict[str, Supersession]:
    """Load and statically parse ``defs/rom-supersessions.toml``."""
    registry_path = Path(path)
    try:
        raw_bytes = registry_path.read_bytes()
        document = tomllib.loads(raw_bytes.decode("utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        raise SupersessionError(
            f"supersession registry cannot be loaded: {registry_path}: {error}"
        ) from error
    return parse_registry(document, source_name=str(registry_path))


def verify_source_image(
    entry: Supersession,
    data: bytes | bytearray,
    *,
    source_name: str = "<memory>",
) -> tuple[int, str]:
    """Verify a candidate source image matches ``entry``'s size, key32, and bootloader digest."""
    raw = bytes(data)
    if len(raw) != entry.flash_size:
        raise SupersessionError(
            f"{source_name}: size {len(raw):#x} differs from declared {entry.flash_size:#x} "
            f"for {entry.source} -> {entry.target}"
        )
    if not has_real_bootloader(raw):
        raise SupersessionError(
            f"{source_name}: blank/erased low-ROM bootloader [0x0000..0x6EFE) "
            f"for {entry.source} -> {entry.target}"
        )
    actual_key32 = key32_5fe0(raw)
    if actual_key32 not in entry.required_key32:
        expected_keys = ", ".join(f"0x{k:08x}" for k in entry.required_key32)
        raise SupersessionError(
            f"{source_name}: key32@0x5FE0 0x{actual_key32:08x} is not in allowed "
            f"[{expected_keys}] for {entry.source} -> {entry.target}"
        )
    actual_bl = bootloader_sha256(raw)
    if actual_bl not in entry.allowed_bootloader_sha256:
        raise SupersessionError(
            f"{source_name}: bootloader [0x0000..0x6EFE) SHA-256 {actual_bl} is not in "
            f"allowed_bootloader_sha256 for {entry.source} -> {entry.target}"
        )
    return actual_key32, actual_bl


def _load_image_rows(root: Path) -> dict[str, tuple[str, Path]]:
    csv_path = root / IMAGE_REGISTRY
    text = csv_path.read_text(encoding="utf-8")
    rows: dict[str, tuple[str, Path]] = {}
    for row in csv.DictReader(io.StringIO(text)):
        rom = (row.get("rom") or "").strip()
        if not rom:
            continue
        stage = (row.get("stage") or "").strip() or "active"
        rows[rom] = (stage, root / "rom-images" / row["path"])
    return rows


def _load_identities(root: Path, source_name: str) -> dict[str, dict[str, object]]:
    raw_doc = tomllib.loads((root / IDENTITY_REGISTRY).read_text(encoding="utf-8"))
    raw_roms = raw_doc.get("rom")
    if not isinstance(raw_roms, dict):
        raise SupersessionError(f"{source_name}: invalid identity registry")
    return cast("dict[str, dict[str, object]]", raw_roms)


def _resolve_inherited_roms(
    root: Path,
    inheritance: Mapping[str, Mapping[str, object]] | None,
) -> set[str]:
    if inheritance is None:
        families = tomllib.loads((root / HOMOLOGY_REGISTRY).read_text(encoding="utf-8"))["family"]
        return {
            str(member)
            for family in families.values()
            if family.get("kind") == "exact-code" and family.get("same_address_inheritance")
            for member in family.get("members", ())
        }
    inherited_children = set(inheritance)
    inherited_bases = {str(row["source"]) for row in inheritance.values() if row.get("source")}
    return inherited_children | inherited_bases


def _read_rom_bytes(
    rom: str,
    image_rows: Mapping[str, tuple[str, Path]],
    image_bytes: Mapping[str, bytes] | None,
    source_name: str,
) -> bytes:
    if image_bytes is not None and rom in image_bytes:
        return image_bytes[rom]
    _stage, path = image_rows[rom]
    try:
        return path.read_bytes()
    except OSError as error:
        raise SupersessionError(
            f"{source_name}: cannot read stock image for {rom} at {path}: {error}"
        ) from error


def _validate_target_metadata(
    entry: Supersession,
    context: str,
    image_rows: Mapping[str, tuple[str, Path]],
    identities: Mapping[str, Mapping[str, object]],
    checksum_by_rom: Mapping[str, rom_checksums.ChecksumLayout],
) -> None:
    target = entry.target
    if target not in image_rows:
        raise SupersessionError(f"{context}: target {target} is not registered in {IMAGE_REGISTRY}")
    target_stage, _target_path = image_rows[target]
    if target_stage != "active":
        raise SupersessionError(
            f"{context}: target {target} has stage={target_stage!r}; "
            "supersession targets must be active ROMs"
        )
    if target not in identities:
        raise SupersessionError(f"{context}: target {target} is missing from {IDENTITY_REGISTRY}")
    target_ident = identities[target]
    target_mcu = str(target_ident.get("memmodel") or "")
    if target_mcu != entry.mcu:
        raise SupersessionError(
            f"{context}: mcu={entry.mcu!r} differs from target {target} "
            f"identity memmodel={target_mcu!r}"
        )
    target_ident_size = _parse_filesize(target_ident["filesize"])
    if target_ident_size != entry.flash_size:
        raise SupersessionError(
            f"{context}: flash_size={entry.flash_size:#x} differs from target {target} "
            f"identity filesize={target_ident_size:#x}"
        )
    if target not in checksum_by_rom:
        raise SupersessionError(f"{context}: target {target} has no layout in {CHECKSUM_REGISTRY}")
    target_layout = checksum_by_rom[target]
    if target_layout.rom_size != entry.flash_size:
        raise SupersessionError(
            f"{context}: flash_size={entry.flash_size:#x} differs from target {target} "
            f"checksum layout rom_size={target_layout.rom_size:#x}"
        )


def _validate_target_image(entry: Supersession, context: str, target_data: bytes) -> None:
    target = entry.target
    if len(target_data) != entry.flash_size:
        raise SupersessionError(
            f"{context}: target {target} stock image size {len(target_data):#x} "
            f"differs from flash_size {entry.flash_size:#x}"
        )
    if not has_real_bootloader(target_data):
        raise SupersessionError(
            f"{context}: target {target} stock image has blank/erased low-ROM "
            "bootloader [0x0000..0x6EFE)"
        )
    target_key = key32_5fe0(target_data)
    if target_key not in entry.required_key32:
        raise SupersessionError(
            f"{context}: target {target} key32@0x5FE0 0x{target_key:08x} is not in required_key32"
        )
    target_bl = bootloader_sha256(target_data)
    if target_bl not in entry.allowed_bootloader_sha256:
        raise SupersessionError(
            f"{context}: target {target} bootloader [0x0000..0x6EFE) SHA-256 "
            f"{target_bl} is not in allowed_bootloader_sha256"
        )


def _validate_registered_source(
    entry: Supersession,
    context: str,
    identities: Mapping[str, Mapping[str, object]],
    source_data: bytes,
) -> None:
    source = entry.source
    if source in identities:
        src_ident = identities[source]
        src_mcu = str(src_ident.get("memmodel") or "")
        if src_mcu != entry.mcu:
            raise SupersessionError(
                f"{context}: registered source {source} memmodel={src_mcu!r} "
                f"differs from mcu={entry.mcu!r}"
            )
        src_ident_size = _parse_filesize(src_ident["filesize"])
        if src_ident_size != entry.flash_size:
            raise SupersessionError(
                f"{context}: registered source {source} filesize={src_ident_size:#x} "
                f"differs from flash_size={entry.flash_size:#x}"
            )
    verify_source_image(entry, source_data, source_name=f"{context} (registered stock {source})")


def validate_registry(  # noqa: PLR0913
    entries: dict[str, Supersession],
    *,
    root: Path = ROOT,
    image_rows: dict[str, tuple[str, Path]] | None = None,
    identities: Mapping[str, Mapping[str, object]] | None = None,
    checksum_by_rom: dict[str, rom_checksums.ChecksumLayout] | None = None,
    inheritance: Mapping[str, Mapping[str, object]] | None = None,
    image_bytes: dict[str, bytes] | None = None,
    source_name: str = str(DEFAULT_REGISTRY),
) -> None:
    """Cross-validate all supersession entries against repository registries and stock ROMs."""
    check_single_hop_acyclic(entries, source_name=source_name)

    resolved_image_rows = _load_image_rows(root) if image_rows is None else image_rows
    resolved_identities: Mapping[str, Mapping[str, object]] = (
        _load_identities(root, source_name) if identities is None else identities
    )
    resolved_checksums = (
        rom_checksums.load_registry(root / CHECKSUM_REGISTRY)[1]
        if checksum_by_rom is None
        else checksum_by_rom
    )
    inherited_roms = _resolve_inherited_roms(root, inheritance)

    for source, entry in sorted(entries.items()):
        context = f"{source_name} [supersede.{source}]"
        if source in inherited_roms:
            raise SupersessionError(
                f"{context}: source {source} collides with {HOMOLOGY_REGISTRY}; "
                "exact-code inheritance and ROM supersession must stay disjoint"
            )
        _validate_target_metadata(
            entry, context, resolved_image_rows, resolved_identities, resolved_checksums
        )
        target_data = _read_rom_bytes(entry.target, resolved_image_rows, image_bytes, source_name)
        _validate_target_image(entry, context, target_data)
        if source in resolved_image_rows:
            source_data = _read_rom_bytes(source, resolved_image_rows, image_bytes, source_name)
            _validate_registered_source(entry, context, resolved_identities, source_data)


def export_json(entries: dict[str, Supersession]) -> dict[str, dict[str, object]]:
    """Return deterministic JSON projection for ``defs/rom-defs/``."""
    return {
        source: {
            "source": entry.source,
            "target": entry.target,
            "kind": entry.kind,
            "mcu": entry.mcu,
            "flash_size": entry.flash_size,
            "splice_offset": LOW_ROM_END,
            "bootloader_hash_start": BOOTLOADER_HASH_START,
            "bootloader_hash_end": BOOTLOADER_HASH_END,
            "required_key32": list(entry.required_key32),
            "allowed_bootloader_sha256": list(entry.allowed_bootloader_sha256),
            "requires_full_write": entry.requires_full_write,
            "trim_scope": entry.trim_scope,
            "tcm_pairing_note": entry.tcm_pairing_note,
            "evidence": entry.evidence,
        }
        for source, entry in sorted(entries.items())
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--registry",
        type=Path,
        default=DEFAULT_REGISTRY,
        help="Path to the ROM supersession registry TOML.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate the supersession registry against repository owners.",
    )
    args = parser.parse_args(argv)
    try:
        entries = load_registry(args.registry)
        validate_registry(entries, source_name=str(args.registry))
    except (SupersessionError, OSError, ValueError, KeyError) as error:
        print(f"rom supersessions: {error}", file=sys.stderr)
        return 1
    try:
        shown = args.registry.relative_to(ROOT)
    except ValueError:
        shown = args.registry
    print(f"status=PASS registry={shown} entries={len(entries)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
