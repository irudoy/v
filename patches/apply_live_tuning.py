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
from patches import map_switching_compose
from patches import map_switching_cruise_free
from patches import map_switching_eeprom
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


def _require_mscf_base_endpoints(
    source: bytes,
    map_layout,
    map_payloads,
    lt_layout: live_tuning_layout.Layout,
    context: str,
) -> None:
    for unit in map_layout.assembly_units:
        actual = source[unit.span.start : unit.span.end]
        expected = map_switching_compose.endpoint_unit_bytes(
            map_layout, map_payloads, unit
        )
        if actual != expected:
            raise PatchError(f"{context}: Map Switching unit {unit.key} differs")
    for hook in map_layout.hooks:
        actual = _read_integer(source, hook.address, hook.width, map_layout.byte_order)
        if actual != hook.replacement:
            raise PatchError(f"{context}: Map Switching hook {hook.key} differs")
    if map_layout.cruise_free is not None:
        cf_span = map_layout.cruise_free.config
        try:
            cf_valid = map_switching_cruise_free.CruiseFreeConfig.from_bytes(
                source[cf_span.start : cf_span.end]
            ).is_valid()
        except (TypeError, ValueError):
            cf_valid = False
        if not cf_valid:
            raise PatchError(f"{context}: Map Switching cruise-free configuration is invalid")
    if map_layout.eeprom_persistence is not None:
        ee_span = map_layout.eeprom_persistence.config
        try:
            ee_valid = map_switching_eeprom.EepromPersistenceConfig.from_bytes(
                source[ee_span.start : ee_span.end]
            ).is_valid()
        except (TypeError, ValueError):
            ee_valid = False
        if not ee_valid:
            raise PatchError(
                f"{context}: Map Switching EEPROM persistence configuration is invalid"
            )
    can_cfg = lt_layout.can
    if can_cfg is None:
        raise PatchError(f"{context}: standalone_can layout missing [can] config")
    for role, mb_idx, rec_addr in (
        ("RX", can_cfg.rx_mailbox_index, can_cfg.rx_mailbox_record_address),
        ("TX", can_cfg.tx_mailbox_index, can_cfg.tx_mailbox_record_address),
    ):
        actual = source[rec_addr : rec_addr + live_tuning_compose.HCAN1_RECORD_STRIDE]
        if actual != live_tuning_compose.STOCK_INACTIVE_MAILBOX_RECORD:
            raise PatchError(
                f"{context}: standalone Live Tuning {role} mailbox {mb_idx} "
                f"ROM record at {rec_addr:#010x} is not inactive"
            )


def _final_write_offsets(layout: live_tuning_layout.Layout, checksum_layout=None):
    if checksum_layout is None:
        checksum_layout = (
            canonical_checksums.LAYOUT
            if layout.rom == "JK08A"
            else rom_checksums.layout_for_rom(layout.rom)
        )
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
    map_layout=None,
    map_payloads=None,
    require_base_endpoints: bool = True,
    source_name: str = "<memory>",
    expected_source_sha256: str | None = None,
    checksum_layout=None,
) -> PatchResult:
    lt_layout = layout or live_tuning_layout.load_layout()
    if checksum_layout is None:
        checksum_layout = (
            canonical_checksums.LAYOUT
            if lt_layout.rom == "JK08A"
            else rom_checksums.layout_for_rom(lt_layout.rom)
        )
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
            if lt_layout.standalone_can:
                if map_layout is None or map_payloads is None:
                    from patches import runtime_targets

                    target = runtime_targets.load_runtime_target(lt_layout.rom)
                    map_layout = map_layout or target.map_layout
                    map_payloads = map_payloads or target.map_payloads
            else:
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
        if lt_layout.standalone_can:
            _require_mscf_base_endpoints(
                source,
                map_layout,
                map_payloads,
                lt_layout,
                source_name,
            )
        else:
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
