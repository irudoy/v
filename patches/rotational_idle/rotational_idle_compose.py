"""Compose exact JK08A Rotational Idle on top of the complete CAN telemetry image."""

from __future__ import annotations

import hashlib
import struct
import sys
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches import byte_diff  # noqa: E402
from patches.can_telemetry import can_telemetry_compose  # noqa: E402
from patches.map_switching import map_switching_layout as common  # noqa: E402
from patches.rotational_idle import (  # noqa: E402
    rotational_idle,
    rotational_idle_assembly,
    rotational_idle_layout,
)


@dataclass(frozen=True)
class Composition:
    data: bytes
    base_sha256: str
    sha256: str
    configuration: bytes
    changed_bytes: int
    permitted_write_bytes: int
    instruction_count: int
    code_entry_count: int
    diagnostic_count: int
    checksums_recalculated: bool = False


def build_base_composition() -> bytes:
    return bytes(can_telemetry_compose.compose().data)


def composition_write_ranges(
    layout: rotational_idle_layout.Layout,
) -> tuple[common.AddressRange, ...]:
    ranges = [
        common.AddressRange(unit.span.start, unit.span.end, f"assembly.{unit.key}")
        for unit in layout.assembly_units
    ]
    ranges.append(layout.configuration)
    ranges.extend(
        common.AddressRange(hook.address, hook.address + hook.width, f"hook.{hook.key}")
        for hook in layout.hooks
    )
    ranges.extend(
        common.AddressRange(
            diag.pointer_address,
            diag.pointer_address + 4,
            f"did.{diag.did:04x}",
        )
        for diag in layout.diagnostics
    )
    ranges.sort(key=lambda item: (item.start, item.end, item.key))
    for left, right in pairwise(ranges):
        if left.overlaps(right):
            raise ValueError(f"rotational idle writes overlap: {left.key} and {right.key}")
    return tuple(ranges)


def _validate_configuration(
    layout: rotational_idle_layout.Layout,
    configuration: bytes | bytearray | rotational_idle.Calibration,
) -> bytes:
    if isinstance(configuration, rotational_idle.Calibration):
        configuration = configuration.to_bytes()
    configuration = bytes(configuration)
    if len(configuration) != layout.configuration.size:
        raise ValueError(
            f"configuration is {len(configuration)} bytes, expected {layout.configuration.size}"
        )
    cal = rotational_idle.Calibration.from_bytes(configuration)
    if not cal.is_valid():
        raise ValueError("Rotational Idle configuration is invalid")
    return configuration


def _apply_hooks(out: bytearray, hooks: tuple[common.Hook, ...]) -> None:
    for hook in hooks:
        if hook.width != 4:
            raise ValueError(f"hook {hook.key}: expected width 4")
        actual = struct.unpack(">I", out[hook.address : hook.address + 4])[0]
        if actual != hook.stock:
            raise ValueError(
                f"hook {hook.key} at {hook.address:#010x}: expected stock "
                f"{hook.stock:#010x}, got {actual:#010x}"
            )
        out[hook.address : hook.address + 4] = struct.pack(">I", hook.replacement)


def _apply_diagnostics(
    out: bytearray, diagnostics: tuple[rotational_idle_layout.DiagnosticSlot, ...]
) -> None:
    for diag in diagnostics:
        actual = struct.unpack(">I", out[diag.pointer_address : diag.pointer_address + 4])[0]
        if actual != diag.stock:
            raise ValueError(
                f"diagnostic {diag.name} at {diag.pointer_address:#010x}: "
                f"expected stock {diag.stock:#010x}, got {actual:#010x}"
            )
        out[diag.pointer_address : diag.pointer_address + 4] = struct.pack(">I", diag.target)


def _verify_closed_write_set(
    base_bytes: bytes,
    out: bytearray,
    writes: tuple[common.AddressRange, ...],
) -> int:
    allowed = bytearray(len(base_bytes))
    for span in writes:
        allowed[span.start : span.end] = b"\x01" * span.size
    changed_offsets = byte_diff.diff_offsets_sorted(base_bytes, out)
    for idx in changed_offsets:
        if not allowed[idx]:
            raise ValueError(f"unexpected write outside closed write set at {idx:#010x}")
    return len(changed_offsets)


def compose(
    *,
    base: bytes | bytearray | None = None,
    layout: rotational_idle_layout.Layout | None = None,
    blobs: Mapping[str, bytes] | None = None,
    configuration: bytes | bytearray | rotational_idle.Calibration | None = None,
) -> Composition:
    layout = layout or rotational_idle_layout.load_layout()
    base_bytes = build_base_composition() if base is None else bytes(base)
    base_sha = hashlib.sha256(base_bytes).hexdigest()
    if base is None and layout.base_composition_sha256 not in ("0" * 64, base_sha):
        raise ValueError(
            f"base composition SHA-256 mismatch: expected {layout.base_composition_sha256}, "
            f"got {base_sha}"
        )

    validated_blobs = (
        rotational_idle_assembly.load_payloads(layout)
        if blobs is None
        else {
            unit.key: rotational_idle_layout.validate_assembled_blob(unit, blobs[unit.key])
            for unit in layout.assembly_units
        }
    )
    cfg_bytes = _validate_configuration(
        layout,
        layout.default_configuration if configuration is None else configuration,
    )

    # Verify owned ROM is erased (0xFF) in the base image.
    owned = base_bytes[layout.owned_rom.start : layout.owned_rom.end]
    if owned != bytes([0xFF]) * layout.owned_rom.size:
        raise ValueError("owned_rom is not completely erased in base image")

    out = bytearray(base_bytes)
    writes = composition_write_ranges(layout)

    # Apply configuration and assembly units.
    out[layout.configuration.start : layout.configuration.end] = cfg_bytes
    for unit in layout.assembly_units:
        out[unit.span.start : unit.span.end] = validated_blobs[unit.key]

    # Apply hooks and diagnostic DID pointer slots with strict stock-word checks.
    _apply_hooks(out, layout.hooks)
    _apply_diagnostics(out, layout.diagnostics)

    # Verify closed write set and reserved future ROM.
    changed = _verify_closed_write_set(base_bytes, out, writes)
    if (
        out[layout.reserved_rom.start : layout.reserved_rom.end]
        != bytes([0xFF]) * layout.reserved_rom.size
    ):
        raise ValueError("reserved_rom is not erased after composition")

    result_bytes = bytes(out)
    digest = hashlib.sha256(result_bytes).hexdigest()
    if (
        configuration is None
        and base is None
        and layout.expected_composition_sha256 not in ("0" * 64, digest)
    ):
        raise ValueError(
            f"composition SHA-256 mismatch: expected {layout.expected_composition_sha256}, "
            f"got {digest}"
        )

    return Composition(
        data=result_bytes,
        base_sha256=base_sha,
        sha256=digest,
        configuration=cfg_bytes,
        changed_bytes=changed,
        permitted_write_bytes=sum(span.size for span in writes),
        instruction_count=layout.assembled_instruction_count,
        code_entry_count=len(layout.code_regions),
        diagnostic_count=len(layout.diagnostics),
        checksums_recalculated=False,
    )
