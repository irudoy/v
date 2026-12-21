"""Project the canonical DTC disable registry onto other exact ROM images.

Each image stores its diagnostic descriptors as a table of twelve-byte records
followed immediately by one 32-bit attribute pointer per record. The pointer
table is the ECU's own attribute reference: on JK08A it reproduces all
independently established attribute addresses exactly. A target binding is
therefore read out of the target image rather than inferred from an offset.

A canonical record is carried to a target only when exactly one target record
matches it under ``_match_key``. The key fixes all twelve bytes except the
calibration-policy bits in descriptor byte 8 masked by ``BYTE8_POLICY_MASK``
(``0x14``): bit 2 (``0x04``, Mode 0A Permanent DTC queue clearing policy) and
bit 4 (``0x10``, monitor-completion-gated healing policy). Monitor-class bits
in byte 8 (bit 7 ``0x80`` fuel system, bit 6 ``0x40`` misfire, and bit 5
``0x20``), the remaining byte-8 bits, the group, the sub-index, the packed
code, and the zero-padding bytes remain exact-matched so a partial match cannot
be mistaken for the same monitor. Canonical evidence validation on JK08A checks
all twelve raw descriptor bytes unmodified.
"""

from __future__ import annotations

import argparse
import csv
import io
import re
import struct
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.mapkit import rom as romkit  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

DEFS = ROOT / "defs" / "registries"
SOURCE_ROM = "JK08A"
INHERITED_ROMS = ("JK00A", "JK03A", "JK03B")


def projected_roms(
    registry_path: Path | str | None = None,
    *,
    excluded: Iterable[str] | None = None,
) -> tuple[str, ...]:
    """Return active ROM labels from rom-images/roms.csv requiring DTC projection."""
    path = romkit.REGISTRY if registry_path is None else str(registry_path)
    skip = {SOURCE_ROM, *INHERITED_ROMS} if excluded is None else set(excluded)
    return tuple(
        sorted(
            str(row["rom"])
            for row in romkit.registry(path)
            if bool(row.get("rom"))
            and ((row.get("stage") or "").strip() or "active") != "parked"
            and row["rom"] not in skip
        )
    )


PROJECTED_ROMS = projected_roms()
FIELDS = (
    "index",
    "dtc",
    "record_addr",
    "attribute_addr",
    "stock_attribute",
    "disabled_attribute",
    "group",
    "confidence",
    "note",
)
SOURCE_FIELDS = (*FIELDS, "evidence")
LAYOUTS = Path("refs/diagnostics/rom-dtc/layouts.toml")
ROM_BYTES = re.compile(r"rom_const:([0-9a-f]{8})=((?:0x)?[0-9a-f]+)")
RECORD_SIZE = 12
POINTER_SIZE = 4
SEARCH_START = 0x8200
SEARCH_END = 0x22000
MIN_RECORDS = 50
DISABLED_ATTRIBUTE = "0000"
# Descriptor byte 8 policy bits that vary across calibrations without changing
# monitor identity:
#   0x04 (bit 2): Mode 0A Permanent DTC queue clearing policy
#   0x10 (bit 4): monitor-completion-gated healing policy
# Non-policy bits (0x80 fuel system, 0x40 misfire, 0x20, and unused bits) stay
# exact-matched.
BYTE8_POLICY_MASK = 0x14


class DtcProjectionError(Exception):
    """Raised when an image or a tracked projection fails its contract."""


@dataclass(frozen=True)
class OmittedRecord:
    code: str
    source_index: int
    target_indices: tuple[int, ...]
    exact_matches: int


@dataclass(frozen=True)
class DescriptorTables:
    """Located descriptor records and the attribute pointer table behind them."""

    start: int
    count: int
    pointer_base: int

    def record(self, data: bytes | bytearray, index: int) -> bytes | bytearray:
        offset = self.start + RECORD_SIZE * index
        return data[offset : offset + RECORD_SIZE]

    def record_address(self, index: int) -> int:
        return self.start + RECORD_SIZE * index

    def attribute_pointer_address(self, index: int) -> int:
        return self.pointer_base + POINTER_SIZE * index

    def attribute_address(self, data: bytes | bytearray, index: int) -> int:
        offset = self.attribute_pointer_address(index)
        return int(struct.unpack(">I", data[offset : offset + POINTER_SIZE])[0])


def canonical_tables(root: Path = ROOT) -> DescriptorTables:
    """The canonical geometry of the SHA-locked diagnostic catalog decoder."""
    with (root / LAYOUTS).open("rb") as source:
        layouts = tomllib.load(source)["layout"]
    [layout] = [item for item in layouts if item["rom"] == SOURCE_ROM]
    if (
        layout["record_size"],
        layout["code_offset"],
        layout["pointer_size"],
        layout["attribute_size"],
    ) != (RECORD_SIZE, 6, POINTER_SIZE, 2):
        raise DtcProjectionError(f"{SOURCE_ROM}: unsupported descriptor geometry")
    tables = DescriptorTables(layout["descriptor_start"], layout["count"], layout["pointer_start"])
    if (
        tables.start < 0
        or tables.count <= 0
        or tables.pointer_base != tables.record_address(tables.count)
    ):
        raise DtcProjectionError(f"{SOURCE_ROM}: invalid descriptor table bounds")
    return tables


def _parse_evidence_spans(evidence: str) -> list[tuple[int, bytes]]:
    tokens = evidence.split(";")
    if len(tokens) != 3:
        raise DtcProjectionError("evidence requires three rom_const:<address>=<hex-bytes> items")
    spans: list[tuple[int, bytes]] = []
    for token in tokens:
        match = ROM_BYTES.fullmatch(token.strip())
        if match is None:
            raise DtcProjectionError(
                "evidence requires three rom_const:<address>=<hex-bytes> items"
            )
        try:
            spans.append(
                (int(match.group(1), 16), bytes.fromhex(match.group(2).removeprefix("0x")))
            )
        except ValueError as error:
            raise DtcProjectionError("evidence values are not whole hexadecimal bytes") from error
    return spans


def canonical_evidence(
    row: Mapping[str, str],
    tables: DescriptorTables,
    image_size: int,
) -> list[tuple[int, bytes]]:
    """Three expected byte spans, bound to the row rather than drawn from an image."""
    try:
        index = int(row["index"], 10)
        record = int(row["record_addr"], 16)
        attribute = int(row["attribute_addr"], 16)
        stock = bytes.fromhex(row["stock_attribute"])
    except (KeyError, TypeError, ValueError) as error:
        raise DtcProjectionError("invalid index, address, or stock_attribute") from error
    if not 0 <= index < tables.count:
        raise DtcProjectionError(f"index {index} outside 0 to {tables.count - 1}")
    if record != tables.record_address(index):
        raise DtcProjectionError(f"record_addr {record:08x} does not name index {index}")
    if (
        tables.attribute_pointer_address(tables.count) > image_size
        or attribute % 2
        or not 0 < attribute < image_size - 1
    ):
        raise DtcProjectionError("descriptor tables or attribute address outside image bounds")
    if len(stock) != 2:
        raise DtcProjectionError("stock_attribute is not two bytes")
    raw_spans = _parse_evidence_spans(row.get("evidence") or "")
    expected = (
        (record, RECORD_SIZE),
        (tables.attribute_pointer_address(index), POINTER_SIZE),
        (attribute, 2),
    )
    if sorted((address, len(data)) for address, data in raw_spans) != sorted(expected):
        raise DtcProjectionError(
            "evidence must cover the complete descriptor, pointer slot, and attribute"
        )
    by_address = dict(raw_spans)
    spans = [(address, by_address[address]) for address, _ in expected]
    if dtc_code(spans[0][1]) != row["dtc"]:
        raise DtcProjectionError(f"dtc {row['dtc']} differs from descriptor evidence")
    if int.from_bytes(spans[1][1], "big") != attribute:
        raise DtcProjectionError("attribute_addr differs from pointer-slot evidence")
    if spans[2][1] != stock:
        raise DtcProjectionError("stock_attribute differs from attribute evidence")
    return spans


def validate_canonical(
    rows: Iterable[Mapping[str, str]],
    data: bytes | bytearray,
    root: Path = ROOT,
) -> DescriptorTables:
    """Reject inconsistent rows and bytes before projecting a canonical record."""
    tables = canonical_tables(root)
    seen: set[int] = set()
    for row in rows:
        spans = canonical_evidence(row, tables, len(data))
        index = int(row["index"], 10)
        if index in seen:
            raise DtcProjectionError(f"{SOURCE_ROM}: duplicate index {index}")
        seen.add(index)
        for address, expected in spans:
            if data[address : address + len(expected)] != expected:
                raise DtcProjectionError(
                    f"{SOURCE_ROM} index {index}: bytes at {address:08x} differ from evidence"
                )
    return tables


def _is_record(chunk: bytes | bytearray) -> bool:
    return (
        len(chunk) == RECORD_SIZE
        and chunk[3:6] == b"\x00\x00\x00"
        and chunk[1] < 8
        and chunk[9:12] == b"\x00\x00\x00"
    )


def _match_key(record: bytes | bytearray) -> bytes:
    """Return a 12-byte match key with byte-8 calibration policy bits masked."""
    if len(record) != RECORD_SIZE:
        raise ValueError(f"expected {RECORD_SIZE}-byte descriptor record, got {len(record)}")
    key = bytearray(record)
    key[8] &= ~BYTE8_POLICY_MASK
    return bytes(key)


def locate_tables(data: bytes | bytearray) -> DescriptorTables:
    """Locate the longest ascending descriptor run and validate its pointers."""
    best: tuple[int, int] | None = None
    cursor = SEARCH_START
    while cursor < min(len(data), SEARCH_END):
        if not _is_record(data[cursor : cursor + RECORD_SIZE]):
            cursor += 4
            continue
        group = -1
        end = cursor
        while _is_record(data[end : end + RECORD_SIZE]) and data[end] >= group:
            group = data[end]
            end += RECORD_SIZE
        if (end - cursor) // RECORD_SIZE > MIN_RECORDS and (
            best is None or end - cursor > best[1] - best[0]
        ):
            best = (cursor, end)
        cursor = max(end, cursor + 4)
    if best is None:
        raise DtcProjectionError("no descriptor table found")
    start, end = best
    while data[start : start + RECORD_SIZE] == b"\x00" * RECORD_SIZE:
        start += RECORD_SIZE
    count = (end - start) // RECORD_SIZE
    tables = DescriptorTables(start=start, count=count, pointer_base=end)
    for index in range(count):
        address = tables.attribute_address(data, index)
        if address % 2 or not 0 < address < len(data) - 1:
            raise DtcProjectionError(
                f"attribute pointer {index} is {address:#x}, "
                "which is not an aligned in-image address"
            )
    return tables


def dtc_code(record: bytes | bytearray) -> str:
    """Decode the ISO 15031-6 packed code stored in bytes 6 and 7."""
    high, low = record[6], record[7]
    return "PCBU"[high >> 6] + f"{(high >> 4) & 3}{high & 0xF:X}{low >> 4:X}{low & 0xF:X}"


def read_registry(rom: str) -> list[dict[str, str]]:
    path = DEFS / f"{rom}.dtc.csv"
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        header = tuple(reader.fieldnames or ())
        if header != FIELDS and not (rom == SOURCE_ROM and header == SOURCE_FIELDS):
            raise DtcProjectionError(f"{path.name}: unexpected header")
        return list(reader)


def project(
    target_rom: str,
    source_rows: Sequence[Mapping[str, str]] | None = None,
    source: bytes | bytearray | None = None,
    target: bytes | bytearray | None = None,
) -> tuple[list[dict[str, str]], list[OmittedRecord]]:
    """Return target registry rows carried from the canonical registry."""
    resolved_rows: Sequence[Mapping[str, str]] = (
        read_registry(SOURCE_ROM) if source_rows is None else source_rows
    )
    source_bytes: bytes | bytearray = (
        source if source is not None else bytes(romkit.load(SOURCE_ROM).data)
    )
    target_bytes: bytes | bytearray = (
        target if target is not None else bytes(romkit.load(target_rom).data)
    )
    source_tables = validate_canonical(resolved_rows, source_bytes)
    target_tables = locate_tables(target_bytes)
    target_records: dict[bytes, list[int]] = {}
    target_codes: dict[str, list[int]] = {}
    for index in range(target_tables.count):
        record = bytes(target_tables.record(target_bytes, index))
        target_records.setdefault(_match_key(record), []).append(index)
        target_codes.setdefault(dtc_code(record), []).append(index)

    seen_source_keys: dict[bytes, int] = {}
    rows: list[dict[str, str]] = []
    dropped: list[OmittedRecord] = []
    for source_row in resolved_rows:
        source_index = int(source_row["index"], 10)
        code = source_row["dtc"]
        record = bytes(source_tables.record(source_bytes, source_index))
        key = _match_key(record)
        if key in seen_source_keys:
            raise ValueError(
                f"{SOURCE_ROM}: source indices {seen_source_keys[key]} and "
                f"{source_index} collapse to the same match key {key.hex()}"
            )
        seen_source_keys[key] = source_index
        matches = target_records.get(key, [])
        if len(matches) != 1:
            dropped.append(
                OmittedRecord(code, source_index, tuple(target_codes.get(code, ())), len(matches))
            )
            continue
        index = matches[0]
        attribute = target_tables.attribute_address(target_bytes, index)
        stock = target_bytes[attribute : attribute + 2]
        if len(stock) != 2:
            raise DtcProjectionError(
                f"{target_rom}: attribute {attribute:#x} extends beyond the image"
            )
        rows.append(
            {
                "index": str(index),
                "dtc": code,
                "record_addr": f"{target_tables.record_address(index):08x}",
                "attribute_addr": f"{attribute:08x}",
                "stock_attribute": stock.hex(),
                "disabled_attribute": DISABLED_ATTRIBUTE,
                "group": source_row["group"],
                "confidence": source_row["confidence"],
                "note": source_row["note"],
            }
        )
    return rows, dropped


def render_registry(rows: Iterable[Mapping[str, str]]) -> str:
    target = io.StringIO(newline="")
    writer = csv.DictWriter(target, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return target.getvalue()


def write_registry(rom: str, rows: Iterable[Mapping[str, str]]) -> Path:
    path = DEFS / f"{rom}.dtc.csv"
    with path.open("w", newline="", encoding="utf-8") as target:
        target.write(render_registry(rows))
    return path


def describe_omissions(dropped: Iterable[OmittedRecord]) -> str:
    absent: list[str] = []
    unresolved: list[str] = []
    for record in dropped:
        label = f"{record.code} [{record.source_index}]"
        if not record.target_indices:
            absent.append(label)
            continue
        indices = ", ".join(str(index) for index in record.target_indices)
        unresolved.append(f"{label} at [{indices}] ({record.exact_matches} exact)")
    return (
        f"packed code absent: {', '.join(absent) or 'none'}; "
        f"packed code present without a unique exact descriptor: "
        f"{', '.join(unresolved) or 'none'}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "roms", nargs="*", default=None, help="relocated ROMs to project (default: every one)"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check", action="store_true", help="compare the complete generated bytes without writing"
    )
    mode.add_argument("--write", action="store_true", help="rewrite the tracked target registries")
    args = parser.parse_args(argv)
    target_roms: list[str] = (
        [str(rom) for rom in args.roms] if args.roms else list(projected_roms())
    )

    source_rows = read_registry(SOURCE_ROM)
    source = bytes(romkit.load(SOURCE_ROM).data)
    failures: list[str] = []
    for rom in INHERITED_ROMS:
        rows, dropped = project(rom, source_rows=source_rows, source=source)
        inherited = [{field: row[field] for field in FIELDS} for row in source_rows]
        if dropped or rows != inherited:
            failures.append(rom)
            print(f"{rom}: exact-code member does not reproduce the {SOURCE_ROM} registry")
        else:
            print(f"{rom}: reproduces the {SOURCE_ROM} registry; no separate manifest is tracked")
    for rom in target_roms:
        rows, dropped = project(rom, source_rows=source_rows, source=source)
        if args.write:
            write_registry(rom, rows)
            state = "written"
        else:
            path = DEFS / f"{rom}.dtc.csv"
            state = (
                "matches"
                if path.is_file() and path.read_bytes() == render_registry(rows).encode("utf-8")
                else "STALE"
            )
            if state == "STALE":
                failures.append(rom)
        print(f"{rom}: {len(rows)} editor records {state}; {describe_omissions(dropped)}")
    if failures:
        print(f"status=FAIL; stale registries: {', '.join(failures)}")
        return 1
    print(f"status=PASS; projected {len(target_roms)} targets from {SOURCE_ROM}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
