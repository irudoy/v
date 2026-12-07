#!/usr/bin/env python3
"""Compose the JK08A Launch Control (LCCF v1) verification fixture in memory.

Extends the complete SHA-locked Map Switching (MSCF v2) composition with all
13 Launch Control SH-2E assembly units, 8 hook words (including 0x180/0x1F9
tachometer chaining), 12 diagnostic DID pointers, one validated 110-byte
LCCF v1 configuration record, and the 82-byte efficiency table E[0..40]
derived from stock spark-efficiency curve F. Stored checksum fields remain
unchanged and this module performs no output-file write.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
from itertools import chain
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import apply_map_switching
from patches import byte_diff
from patches import launch_control
from patches import launch_control_assembly
from patches import launch_control_layout
from patches import map_switching_compose
from patches import map_switching_layout


TRIM_TABLE_ADDRESS = 0x00011D24
TRIM_AXIS_ADDRESS = 0x0001199E
TRIM_POINTS = 16


@dataclass(frozen=True)
class Composition:
    data: bytes
    base_sha256: str
    sha256: str
    changed_bytes: int
    permitted_write_bytes: int
    instruction_count: int
    code_entry_count: int
    diagnostic_count: int
    checksums_recalculated: bool = False


def build_base_composition():
    """Build the exact complete Map Switching (MSCF v2) base image."""
    layout = map_switching_layout.load_layout()
    payloads = apply_map_switching.load_payloads(layout)
    return map_switching_compose.compose(layout=layout, blobs=payloads)


def efficiency_table(image: bytes | bytearray) -> launch_control.EfficiencyTable:
    """Derive E[0..40] from stock spark-efficiency curve F of ``image``."""
    axis = image[TRIM_AXIS_ADDRESS : TRIM_AXIS_ADDRESS + TRIM_POINTS]
    values = image[TRIM_TABLE_ADDRESS : TRIM_TABLE_ADDRESS + TRIM_POINTS]
    return launch_control.EfficiencyTable.from_curve(tuple(axis), tuple(values))


def composition_write_ranges(layout: launch_control_layout.Layout):
    """Return the complete non-overlapping Launch Control write set."""
    ranges = [
        map_switching_layout.AddressRange(
            unit.span.start, unit.span.end, f"assembly.{unit.key}"
        )
        for unit in layout.assembly_units
    ]
    ranges.append(layout.configuration)
    ranges.append(layout.efficiency)
    ranges.extend(
        map_switching_layout.AddressRange(
            hook.address, hook.address + hook.width, f"hook.{hook.key}"
        )
        for hook in layout.hooks
    )
    ranges.extend(
        map_switching_layout.AddressRange(
            item.address, item.address + item.width, f"restored.{item.key}"
        )
        for item in layout.restored_words
    )
    ranges.extend(
        map_switching_layout.AddressRange(
            item.pointer_address, item.pointer_address + 4, f"did.{item.did:04x}"
        )
        for item in layout.diagnostics
    )
    ranges.sort(key=lambda item: (item.start, item.end, item.key))
    for left, right in zip(ranges, ranges[1:]):
        if left.overlaps(right):
            raise ValueError(f"composition writes overlap: {left.key} and {right.key}")
    return tuple(ranges)


def _validate_configuration(layout: launch_control_layout.Layout, configuration) -> bytes:
    if isinstance(configuration, launch_control.Calibration):
        configuration = configuration.to_bytes()
    configuration = bytes(configuration)
    if len(configuration) != layout.configuration.size:
        raise ValueError(
            f"configuration is {len(configuration)} bytes, expected {layout.configuration.size}"
        )
    calibration = launch_control.Calibration.from_bytes(configuration)
    if not calibration.is_valid():
        raise ValueError("Launch Control LCCF v1 configuration is invalid")
    return configuration


def _validate_efficiency(layout: launch_control_layout.Layout, efficiency) -> bytes:
    if isinstance(efficiency, launch_control.EfficiencyTable):
        efficiency = efficiency.to_bytes()
    efficiency = bytes(efficiency)
    if len(efficiency) != layout.efficiency.size:
        raise ValueError(
            f"efficiency table is {len(efficiency)} bytes, expected {layout.efficiency.size}"
        )
    launch_control.EfficiencyTable.from_bytes(efficiency)
    return efficiency


def _validated_blobs(layout: launch_control_layout.Layout, blobs) -> dict[str, bytes]:
    expected = set(layout.assembly_unit_by_key)
    if set(blobs) != expected:
        raise ValueError(
            "assembly blob set differs"
            f"; missing={sorted(expected - set(blobs))}"
            f"; extra={sorted(set(blobs) - expected)}"
        )
    return {
        unit.key: launch_control_layout.validate_assembled_blob(unit, blobs[unit.key])
        for unit in layout.assembly_units
    }


def _validate_base_hooks(layout: launch_control_layout.Layout, base: bytes) -> None:
    for hook in layout.hooks:
        actual = int.from_bytes(
            base[hook.address : hook.address + hook.width], layout.byte_order
        )
        if actual != hook.stock:
            raise ValueError(
                f"hook {hook.key} at {hook.address:#x} holds {actual:#010x}, "
                f"expected base word {hook.stock:#010x}"
            )
    for item in layout.diagnostics:
        actual = int.from_bytes(
            base[item.pointer_address : item.pointer_address + 4], layout.byte_order
        )
        if actual != item.stock:
            raise ValueError(
                f"DID {item.did:#06x} at {item.pointer_address:#x} holds {actual:#010x}, "
                f"expected {item.stock:#010x}"
            )


def _validate_write_set(base: bytes, composed: bytes, ranges) -> tuple[int, int]:
    permitted = set(chain.from_iterable(range(item.start, item.end) for item in ranges))
    changed = byte_diff.diff_offsets(base, composed)
    outside = changed - permitted
    if outside:
        raise ValueError(f"composed image changes undeclared byte at {min(outside):#x}")
    return len(changed), len(permitted)


def compose(
    *,
    layout: launch_control_layout.Layout | None = None,
    base: bytes | None = None,
    blobs: dict[str, bytes] | None = None,
    configuration: bytes | launch_control.Calibration | None = None,
    efficiency: bytes | launch_control.EfficiencyTable | None = None,
    require_expected_sha256: bool = True,
) -> Composition:
    """Compose the exact JK08A Launch Control image in memory."""
    if layout is None:
        layout = launch_control_layout.load_layout()
    if base is None:
        base_comp = build_base_composition()
        base = base_comp.data
    base = bytes(base)
    base_sha256 = hashlib.sha256(base).hexdigest()
    if require_expected_sha256 and base_sha256 != layout.base_composition_sha256:
        raise ValueError(
            f"base composition SHA-256 {base_sha256} != expected {layout.base_composition_sha256}"
        )
    if blobs is None:
        blobs = launch_control_assembly.load_payloads(layout)
    validated_blobs = _validated_blobs(layout, blobs)
    cfg_bytes = _validate_configuration(
        layout, layout.default_configuration if configuration is None else configuration
    )
    eff_bytes = _validate_efficiency(
        layout, efficiency_table(base) if efficiency is None else efficiency
    )
    _validate_base_hooks(layout, base)
    ranges = composition_write_ranges(layout)

    data = bytearray(base)
    for unit in layout.assembly_units:
        data[unit.span.start : unit.span.end] = validated_blobs[unit.key]
    data[layout.configuration.start : layout.configuration.end] = cfg_bytes
    data[layout.efficiency.start : layout.efficiency.end] = eff_bytes
    for item in layout.restored_words:
        data[item.address : item.address + item.width] = item.value.to_bytes(
            item.width, layout.byte_order
        )
    for hook in layout.hooks:
        data[hook.address : hook.address + hook.width] = hook.replacement.to_bytes(
            hook.width, layout.byte_order
        )
    for item in layout.diagnostics:
        data[item.pointer_address : item.pointer_address + 4] = item.target.to_bytes(
            4, layout.byte_order
        )
    composed = bytes(data)
    changed_bytes, permitted_write_bytes = _validate_write_set(base, composed, ranges)
    sha256 = hashlib.sha256(composed).hexdigest()
    if (
        require_expected_sha256
        and configuration is None
        and efficiency is None
        and sha256 != layout.expected_composition_sha256
    ):
        raise ValueError(
            f"composed SHA-256 {sha256} != expected {layout.expected_composition_sha256}"
        )
    return Composition(
        data=composed,
        base_sha256=base_sha256,
        sha256=sha256,
        changed_bytes=changed_bytes,
        permitted_write_bytes=permitted_write_bytes,
        instruction_count=layout.assembled_instruction_count,
        code_entry_count=len(layout.code_regions),
        diagnostic_count=len(layout.diagnostics),
        checksums_recalculated=False,
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-sha-check", action="store_true")
    args = parser.parse_args(argv)
    comp = compose(require_expected_sha256=not args.no_sha_check)
    print(
        f"launch_control_compose: sha256={comp.sha256} base={comp.base_sha256} "
        f"changed={comp.changed_bytes} permitted={comp.permitted_write_bytes} "
        f"instructions={comp.instruction_count} entries={comp.code_entry_count} "
        f"diagnostics={comp.diagnostic_count}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
