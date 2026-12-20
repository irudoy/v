#!/usr/bin/env python3
"""Apply a validated Live Tuning (`LTCF` v1) layout to a Rotational Idle + CAN Telemetry ROM."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from itertools import chain
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import byte_diff
from patches import can_telemetry
from patches import can_telemetry_assembly
from patches import can_telemetry_layout
from patches import jk08a_checksums as canonical_checksums
from patches import live_tuning_assembly
from patches import live_tuning_compose
from patches import live_tuning_layout
from patches import rom_checksums
from patches import rotational_idle
from patches import rotational_idle_assembly
from patches import rotational_idle_layout


class PatchError(ValueError):
    """Raised when a source, configuration, payload, or output is unsafe."""


@dataclass(frozen=True)
class PatchResult:
    data: bytes
    configuration: bytes
    scalar_table: bytes
    response_can_id: int
    source_sha256: str
    output_sha256: str
    source_checksums: rom_checksums.ChecksumValues
    output_checksums: rom_checksums.ChecksumValues
    composition_changed_bytes: int
    final_changed_bytes: int
    permitted_write_bytes: int
    checksum_changed_bytes: int
    instruction_count: int
    code_entry_count: int
    hook_count: int


def sha256(data) -> str:
    return hashlib.sha256(bytes(data)).hexdigest()


def _read_integer(data: bytes, address: int, width: int, byte_order: str = "big") -> int:
    return int.from_bytes(data[address : address + width], byte_order)


def _require_base_endpoints(
    source: bytes,
    telemetry_layout,
    telemetry_payloads,
    ri_layout,
    ri_payloads,
    context: str,
) -> None:
    ri_hook_addresses = {hook.address for hook in ri_layout.hooks}
    for unit in telemetry_layout.assembly_units:
        actual = source[unit.span.start : unit.span.end]
        if actual != telemetry_payloads[unit.key]:
            raise PatchError(f"{context}: CAN telemetry unit {unit.key} differs")
    for hook in telemetry_layout.hooks:
        if hook.address in ri_hook_addresses:
            continue
        actual = _read_integer(source, hook.address, hook.width, telemetry_layout.byte_order)
        if actual != hook.replacement:
            raise PatchError(f"{context}: CAN telemetry hook {hook.key} differs")
    telemetry_cfg = source[
        telemetry_layout.configuration.start : telemetry_layout.configuration.end
    ]
    try:
        parsed_telemetry_cfg = can_telemetry.Configuration.from_bytes(telemetry_cfg)
        telemetry_valid = parsed_telemetry_cfg.is_valid()
    except (TypeError, ValueError):
        parsed_telemetry_cfg = None
        telemetry_valid = False
    if not telemetry_valid:
        raise PatchError(f"{context}: CAN telemetry configuration is invalid")
    mb_addr = telemetry_layout.mailbox_record_address
    expected_mb_record = parsed_telemetry_cfg.mailbox_record()
    if source[mb_addr : mb_addr + len(expected_mb_record)] != expected_mb_record:
        raise PatchError(
            f"{context}: CAN telemetry mailbox {telemetry_layout.mailbox_index} "
            f"ROM record at {mb_addr:#010x} differs"
        )

    for unit in ri_layout.assembly_units:
        actual = source[unit.span.start : unit.span.end]
        if actual != ri_payloads[unit.key]:
            raise PatchError(f"{context}: Rotational Idle unit {unit.key} differs")
    for hook in ri_layout.hooks:
        actual = _read_integer(source, hook.address, hook.width, ri_layout.byte_order)
        if actual != hook.replacement:
            raise PatchError(f"{context}: Rotational Idle hook {hook.key} differs")
    ri_cfg = source[ri_layout.configuration.start : ri_layout.configuration.end]
    try:
        ri_valid = rotational_idle.Calibration.from_bytes(ri_cfg).is_valid()
    except (TypeError, ValueError):
        ri_valid = False
    if not ri_valid:
        raise PatchError(f"{context}: Rotational Idle configuration is invalid")


def _final_write_offsets(layout: live_tuning_layout.Layout, checksum_layout=None):
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    composition = set(
        chain.from_iterable(
            range(item.start, item.end)
            for item in live_tuning_compose.composition_write_ranges(layout)
        )
    )
    checksum = set(rom_checksums.checksum_byte_offsets(checksum_layout))
    overlap = composition & checksum
    if overlap:
        raise PatchError(
            f"checksum overlaps Live Tuning write set at {min(overlap):#x}"
        )
    return composition | checksum, checksum


def patch_image(
    image_bytes,
    *,
    configuration=None,
    scalar_table=None,
    layout=None,
    blobs=None,
    telemetry_layout=None,
    telemetry_payloads=None,
    ri_layout=None,
    ri_payloads=None,
    require_base_endpoints: bool = True,
    source_name: str = "<memory>",
    expected_source_sha256: str | None = None,
    checksum_layout=None,
) -> PatchResult:
    lt_layout = layout or live_tuning_layout.load_layout()
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    try:
        if blobs is None:
            lt_payloads = live_tuning_assembly.load_payloads(lt_layout)
        else:
            expected_units = set(lt_layout.assembly_unit_by_key)
            if set(blobs) != expected_units:
                raise ValueError(
                    f"assembly blob set differs; missing={sorted(expected_units - set(blobs))}; "
                    f"extra={sorted(set(blobs) - expected_units)}"
                )
            lt_payloads = {
                unit.key: live_tuning_layout.validate_assembled_blob(
                    unit, blobs[unit.key], payloads_ready=lt_layout.payloads_ready
                )
                for unit in lt_layout.assembly_units
            }
        if require_base_endpoints:
            telemetry_layout = telemetry_layout or can_telemetry_layout.load_layout()
            telemetry_payloads = (
                telemetry_payloads
                or can_telemetry_assembly.load_payloads(telemetry_layout)
            )
            ri_layout = ri_layout or rotational_idle_layout.load_layout()
            ri_payloads = (
                ri_payloads
                or rotational_idle_assembly.load_payloads(ri_layout)
            )
    except (KeyError, OSError, ValueError) as error:
        raise PatchError(str(error)) from error

    source = bytes(image_bytes)
    if len(source) != checksum_layout.rom_size:
        raise PatchError(
            f"{source_name}: source has {len(source)} bytes, expected "
            f"{checksum_layout.rom_size}"
        )
    source_digest = sha256(source)
    if expected_source_sha256 is not None and source_digest != expected_source_sha256:
        raise PatchError(
            f"{source_name}: source SHA-256 is {source_digest}, expected "
            f"{expected_source_sha256}"
        )
    try:
        source_verification = rom_checksums.require_valid(
            source, checksum_layout, source_name
        )
    except rom_checksums.ChecksumError as error:
        raise PatchError(str(error)) from error

    if require_base_endpoints:
        _require_base_endpoints(
            source,
            telemetry_layout,
            telemetry_payloads,
            ri_layout,
            ri_payloads,
            source_name,
        )

    try:
        composed = live_tuning_compose.compose(
            base=source,
            layout=lt_layout,
            blobs=lt_payloads,
            configuration=configuration,
            scalar_table=scalar_table,
        )
        patched = bytes(rom_checksums.recalculate(composed.data, checksum_layout))
        output_verification = rom_checksums.require_valid(
            patched, checksum_layout, "Live Tuning output"
        )
    except (rom_checksums.ChecksumError, ValueError) as error:
        raise PatchError(str(error)) from error

    permitted, checksum_offsets = _final_write_offsets(lt_layout, checksum_layout)
    changed = byte_diff.diff_offsets(source, patched)
    outside = changed - permitted
    if outside:
        raise PatchError(
            f"Live Tuning output changes undeclared byte at {min(outside):#x}"
        )
    outside_checksum = byte_diff.diff_offsets(composed.data, patched) - checksum_offsets
    if outside_checksum:
        raise PatchError(
            f"checksum recalculation changes Live Tuning byte at {min(outside_checksum):#x}"
        )
    if (
        patched[lt_layout.configuration.start : lt_layout.configuration.end]
        != composed.configuration
    ):
        raise PatchError("final Live Tuning configuration differs")
    if (
        patched[lt_layout.scalar_table.start : lt_layout.scalar_table.end]
        != composed.scalar_table
    ):
        raise PatchError("final Live Tuning scalar table differs")

    return PatchResult(
        data=patched,
        configuration=composed.configuration,
        scalar_table=composed.scalar_table,
        response_can_id=composed.response_can_id,
        source_sha256=source_digest,
        output_sha256=sha256(patched),
        source_checksums=source_verification.stored,
        output_checksums=output_verification.stored,
        composition_changed_bytes=composed.changed_bytes,
        final_changed_bytes=len(changed),
        permitted_write_bytes=len(permitted),
        checksum_changed_bytes=len(changed & checksum_offsets),
        instruction_count=composed.instruction_count,
        code_entry_count=composed.code_entry_count,
        hook_count=composed.hook_count,
    )
