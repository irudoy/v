"""Compose the exact JK08A CAN telemetry verification endpoint in memory."""

from __future__ import annotations

import argparse
import hashlib
import sys
from dataclasses import dataclass
from itertools import chain, pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches import byte_diff  # noqa: E402
from patches.can_telemetry import (  # noqa: E402
    can_telemetry,
    can_telemetry_assembly,
    can_telemetry_layout,
    can_telemetry_profile,
)
from patches.launch_control import launch_control_compose  # noqa: E402
from patches.map_switching import map_switching_layout as common  # noqa: E402

_SH7058_ROMS = frozenset({"JK08A", "JK00C", "JK00D", "JK78C"})
_SH7059_ROMS = frozenset({"1EK7A", "1ND0A", "1ND3B", "1ME3B", "JU66B"})
_SH7058_TX_TYPES = frozenset({3, 4})
_SH7059_TX_TYPES = frozenset({3, 4, 0x23, 0x53, 0xA3, 0xB3, 0xC3})


@dataclass(frozen=True)
class ExpectedComposition:
    blobs: Mapping[str, bytes]
    configuration: bytes
    mailbox_record: bytes


@dataclass(frozen=True)
class Composition:
    data: bytes
    base_sha256: str
    sha256: str
    configuration: bytes
    mailbox_record: bytes
    changed_bytes: int
    permitted_write_bytes: int
    instruction_count: int
    code_entry_count: int
    checksums_recalculated: bool = False


def _byte_order(value: str) -> Literal["big", "little"]:
    if value == "big":
        return "big"
    if value == "little":
        return "little"
    raise ValueError(f"unsupported byte order {value!r}")


def build_base_composition() -> bytes:
    return launch_control_compose.compose().data


def composition_write_ranges(
    layout: can_telemetry_layout.Layout,
) -> tuple[common.AddressRange, ...]:
    ranges = [
        common.AddressRange(unit.span.start, unit.span.end, f"assembly.{unit.key}")
        for unit in layout.assembly_units
    ]
    ranges.append(layout.configuration)
    ranges.append(
        common.AddressRange(
            layout.mailbox_record_address,
            layout.mailbox_record_address + 4,
            "mailbox_record",
        )
    )
    ranges.extend(
        common.AddressRange(hook.address, hook.address + hook.width, f"hook.{hook.key}")
        for hook in layout.hooks
    )
    ranges.sort(key=lambda item: (item.start, item.end, item.key))
    for left, right in pairwise(ranges):
        if left.overlaps(right):
            raise ValueError(f"telemetry writes overlap: {left.key} and {right.key}")
    return tuple(ranges)


def validated_blobs(
    layout: can_telemetry_layout.Layout,
    blobs: Mapping[str, bytes | bytearray | memoryview],
) -> dict[str, bytes]:
    expected = set(layout.assembly_unit_by_key)
    if set(blobs) != expected:
        raise ValueError(
            f"assembly blob set differs; missing={sorted(expected - set(blobs))}; "
            f"extra={sorted(set(blobs) - expected)}"
        )
    return {
        unit.key: can_telemetry_layout.validate_assembled_blob(unit, blobs[unit.key])
        for unit in layout.assembly_units
    }


def _stock_mailbox_table_spec(rom: str) -> tuple[int, frozenset[int]]:
    if rom in _SH7058_ROMS:
        return 30, _SH7058_TX_TYPES
    if rom in _SH7059_ROMS:
        return 36, _SH7059_TX_TYPES
    raise ValueError(
        f"{rom}: stock HCAN1 mailbox format has not been reviewed; telemetry is unavailable"
    )


def _stock_record_direction(
    rom: str,
    address: int,
    kind: int,
    transmit_types: frozenset[int],
) -> str | None:
    if kind == 5:
        return None
    if kind in (1, 2):
        return "RX"
    if kind in transmit_types:
        return "TX"
    raise ValueError(
        f"{rom}: unreviewed stock HCAN1 record type "
        f"{kind:#04x} at {address:#x}; telemetry is unavailable"
    )


def _validate_can_ids(
    layout: can_telemetry_layout.Layout,
    base: bytes,
    model: can_telemetry.Configuration,
) -> None:
    identifiers = [(f"frame{offset}", model.can_id + offset) for offset in range(10)] + [
        ("control", model.control_can_id)
    ]
    for role, identifier in identifiers:
        if identifier >= 0x700:
            raise ValueError(
                f"{layout.rom}: telemetry {role} CAN ID {identifier:#05x} "
                "must be below 0x700 (reserved diagnostic range)"
            )

    record_count, transmit_types = _stock_mailbox_table_spec(layout.rom)
    # Record i configures physical mailbox i + 1. The SH7059 initializer
    # aliases high-nibble types and indices above 30 to physical mailbox 1.
    start = layout.mailbox_record_address - (layout.mailbox_index - 1) * 4
    if start < 0 or start + record_count * 4 > len(base):
        raise ValueError(f"{layout.rom}: stock HCAN1 mailbox table is outside the image")
    order = _byte_order(layout.byte_order)
    for index in range(record_count):
        address = start + index * 4
        kind = base[address]
        direction = _stock_record_direction(layout.rom, address, kind, transmit_types)
        if direction is None:
            continue
        stock_id = int.from_bytes(base[address + 2 : address + 4], order) >> 5
        mailbox = 1 if kind & 0xF0 or index > 30 else index + 1
        for role, identifier in identifiers:
            if identifier == stock_id:
                raise ValueError(
                    f"{layout.rom}: telemetry {role} CAN ID {identifier:#05x} "
                    f"conflicts with stock HCAN1 mailbox {mailbox} "
                    f"({direction}, ROM record {index + 1})"
                )


def validated_configuration(
    configuration: can_telemetry.Configuration | bytes | bytearray | memoryview | None,
    *,
    layout: can_telemetry_layout.Layout,
    base: bytes,
) -> tuple[can_telemetry.Configuration, bytes]:
    manifest = can_telemetry_profile.load_manifest()
    if configuration is None:
        configuration = can_telemetry.default_configuration()
    if isinstance(configuration, can_telemetry.Configuration):
        model = configuration
        data = model.to_bytes(manifest)
    else:
        data = bytes(configuration)
        model = can_telemetry.Configuration.from_bytes(data, manifest)
    if not model.is_valid(manifest) or model.to_bytes(manifest) != data:
        raise ValueError("CAN telemetry configuration round trip differs")
    _validate_can_ids(layout, base, model)
    return model, data


def build_expected(
    layout: can_telemetry_layout.Layout,
    base: bytes,
    blobs: Mapping[str, bytes],
    configuration: bytes,
    mailbox_record: bytes,
) -> bytes:
    data = bytearray(base)
    order = _byte_order(layout.byte_order)
    for unit in layout.assembly_units:
        data[unit.span.start : unit.span.end] = blobs[unit.key]
    data[layout.configuration.start : layout.configuration.end] = configuration
    start = layout.mailbox_record_address
    data[start : start + 4] = mailbox_record
    for hook in layout.hooks:
        data[hook.address : hook.address + hook.width] = hook.replacement.to_bytes(
            hook.width, order
        )
    return bytes(data)


def _validate_write_set(
    base: bytes,
    composed: bytes,
    ranges: Iterable[common.AddressRange],
) -> tuple[int, int]:
    permitted = set(chain.from_iterable(range(item.start, item.end) for item in ranges))
    changed = byte_diff.diff_offsets(base, composed)
    outside = changed - permitted
    if outside:
        raise ValueError(f"telemetry composition changes undeclared byte at {min(outside):#x}")
    return len(changed), len(permitted)


def _validate_instruction_placement(
    layout: can_telemetry_layout.Layout,
    composed: bytes,
    blobs: Mapping[str, bytes],
) -> tuple[int, int]:
    parsed = can_telemetry_assembly.validate_assembly_sources(layout)
    can_telemetry_assembly.validate_instruction_semantics(layout, parsed, blobs)
    instructions = 0
    entries: set[int] = set()
    for unit in layout.assembly_units:
        unit_instructions = {
            item.address for item in parsed[unit.key].statements if item.kind == "instruction"
        }
        for item in parsed[unit.key].statements:
            if item.kind != "instruction":
                continue
            offset = item.address - unit.span.start
            if (
                composed[item.address : item.address + item.size]
                != blobs[unit.key][offset : offset + item.size]
            ):
                raise ValueError(f"{unit.key}: instruction bytes differ at {item.address:#x}")
            instructions += 1
        for key in unit.code_regions:
            entry = layout.code_region_by_key[key].entry
            if entry not in unit_instructions:
                raise ValueError(f"{key}: code entry is not an instruction")
            entries.add(entry)
    if instructions != layout.assembled_instruction_count:
        raise ValueError(
            f"instruction count is {instructions}, expected {layout.assembled_instruction_count}"
        )
    return instructions, len(entries)


def validate_composed(
    layout: can_telemetry_layout.Layout,
    base: bytes,
    composed: bytes,
    expected_parts: ExpectedComposition,
) -> tuple[int, int, int, int]:
    if len(composed) != len(base):
        raise ValueError("telemetry composition length differs from its base")
    expected = build_expected(
        layout,
        base,
        expected_parts.blobs,
        expected_parts.configuration,
        expected_parts.mailbox_record,
    )
    if composed != expected:
        first = byte_diff.first_diff_offset(composed, expected)
        raise ValueError(f"telemetry composition differs at {first:#x}")
    order = _byte_order(layout.byte_order)
    for hook in layout.hooks:
        actual = int.from_bytes(composed[hook.address : hook.address + hook.width], order)
        if actual != hook.replacement:
            raise ValueError(f"{hook.key}: composed hook differs")
    start = layout.mailbox_record_address
    if composed[start : start + 4] != expected_parts.mailbox_record:
        raise ValueError(f"mailbox-{layout.mailbox_index} record differs")
    if (
        composed[layout.reserved_rom.start : layout.reserved_rom.end]
        != bytes([0xFF]) * layout.reserved_rom.size
    ):
        raise ValueError("telemetry future ROM reserve is not erased")
    instructions, entries = _validate_instruction_placement(layout, composed, expected_parts.blobs)
    changed, permitted = _validate_write_set(base, composed, composition_write_ranges(layout))
    return changed, permitted, instructions, entries


def compose(
    layout: can_telemetry_layout.Layout | None = None,
    base: bytes | bytearray | memoryview | None = None,
    blobs: Mapping[str, bytes | bytearray | memoryview] | None = None,
    configuration: can_telemetry.Configuration | bytes | bytearray | memoryview | None = None,
) -> Composition:
    layout = layout or can_telemetry_layout.load_layout()
    base_bytes = build_base_composition() if base is None else bytes(base)
    base_bytes = can_telemetry_layout.validate_base_composition(layout, base_bytes)
    validated_unit_blobs = validated_blobs(
        layout, blobs or can_telemetry_assembly.load_payloads(layout)
    )
    model, configuration_bytes = validated_configuration(
        configuration, layout=layout, base=base_bytes
    )
    mailbox_record = model.mailbox_record()
    data = build_expected(
        layout, base_bytes, validated_unit_blobs, configuration_bytes, mailbox_record
    )
    changed, permitted, instructions, entries = validate_composed(
        layout,
        base_bytes,
        data,
        ExpectedComposition(
            blobs=validated_unit_blobs,
            configuration=configuration_bytes,
            mailbox_record=mailbox_record,
        ),
    )
    output_sha256 = hashlib.sha256(data).hexdigest()
    if (
        model == can_telemetry.default_configuration()
        and layout.expected_composition_sha256
        not in {
            "0" * 64,
            output_sha256,
        }
    ):
        raise ValueError(
            f"default telemetry composition SHA-256 is {output_sha256}, "
            f"expected {layout.expected_composition_sha256}"
        )
    return Composition(
        data=data,
        base_sha256=hashlib.sha256(base_bytes).hexdigest(),
        sha256=output_sha256,
        configuration=configuration_bytes,
        mailbox_record=mailbox_record,
        changed_bytes=changed,
        permitted_write_bytes=permitted,
        instruction_count=instructions,
        code_entry_count=entries,
    )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payloads", type=Path, default=can_telemetry_assembly.DEFAULT_PAYLOADS)
    args = parser.parse_args(argv)
    layout = can_telemetry_layout.load_layout()
    result = compose(
        layout=layout, blobs=can_telemetry_assembly.load_payloads(layout, args.payloads)
    )
    print(
        "status=PASS"
        f" rom={layout.rom}"
        f" base_sha256={result.base_sha256}"
        f" in_memory_sha256={result.sha256}"
        f" changed_bytes={result.changed_bytes}"
        f" permitted_write_bytes={result.permitted_write_bytes}"
        f" instructions={result.instruction_count}"
        f" entries={result.code_entry_count}"
    )
    print("flashable=false checksums_recalculated=false no ROM file was written")


_validated_blobs = validated_blobs
_validated_configuration = validated_configuration
_build_expected = build_expected

if __name__ == "__main__":
    main()
