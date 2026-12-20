#!/usr/bin/env python3
"""Compose exact JK08A Live Tuning (`LTCF` v1) on top of Rotational Idle + CAN Telemetry."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import struct
import sys


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import byte_diff
from patches import can_telemetry
from patches import can_telemetry_compose
from patches import live_tuning
from patches import live_tuning_assembly
from patches import live_tuning_layout
from patches import map_switching_layout as common
from patches import rotational_idle_compose
from tools.logs import live_tuning_protocol


TELEMETRY_BASE_ID_ADDRESS = 0x000D4E08
HCAN1_MAILBOX_TABLE_START = 0x0000975A
HCAN1_MAILBOX_RECORD_COUNT = 30
HCAN1_RECORD_STRIDE = 4
HCAN1_RX_TYPES = frozenset((1, 2))
HCAN1_TX_TYPES = frozenset((3, 4))
HCAN1_INACTIVE_TYPE = 5


@dataclass(frozen=True)
class Composition:
    data: bytes
    base_sha256: str
    sha256: str
    configuration: bytes
    scalar_table: bytes
    response_can_id: int
    changed_bytes: int
    permitted_write_bytes: int
    instruction_count: int
    code_entry_count: int
    hook_count: int
    checksums_recalculated: bool = False


def build_base_composition() -> bytes:
    return rotational_idle_compose.compose(
        base=can_telemetry_compose.compose().data
    ).data


def composition_write_ranges(layout: live_tuning_layout.Layout):
    ranges = [
        common.AddressRange(unit.span.start, unit.span.end, f"assembly.{unit.key}")
        for unit in layout.assembly_units
    ]
    ranges.append(layout.configuration)
    ranges.append(layout.scalar_table)
    ranges.extend(
        common.AddressRange(hook.address, hook.address + hook.width, f"hook.{hook.key}")
        for hook in layout.hooks
    )
    ranges.sort(key=lambda item: (item.start, item.end, item.key))
    for left, right in zip(ranges, ranges[1:]):
        if left.overlaps(right):
            raise ValueError(f"live tuning writes overlap: {left.key} and {right.key}")
    return tuple(ranges)


def _validate_configuration(
    layout: live_tuning_layout.Layout,
    configuration: bytes | live_tuning.LiveTuningConfig,
) -> tuple[live_tuning.LiveTuningConfig, bytes]:
    if isinstance(configuration, live_tuning.LiveTuningConfig):
        raw = live_tuning.encode_config(configuration)
    else:
        raw = bytes(configuration)
    if len(raw) != layout.configuration.size:
        raise ValueError(
            f"configuration is {len(raw)} bytes, expected {layout.configuration.size}"
        )
    model = live_tuning.decode_config(raw)
    live_tuning.require_jk08a_structural_config(model)
    if live_tuning.encode_config(model) != raw:
        raise ValueError("Live Tuning configuration round trip differs")
    return model, raw


def _validate_scalar_table(
    layout: live_tuning_layout.Layout,
    scalar_table: bytes | tuple[live_tuning.DirectScalarSpec, ...],
    scalar_count: int,
) -> bytes:
    if isinstance(scalar_table, (bytes, bytearray, memoryview)):
        raw = bytes(scalar_table)
    else:
        raw = live_tuning.encode_scalar_table(tuple(scalar_table))
    if len(raw) != layout.scalar_table.size:
        raise ValueError(
            f"scalar_table is {len(raw)} bytes, expected {layout.scalar_table.size}"
        )
    records = live_tuning.decode_scalar_table(raw, scalar_count)
    for idx, (rom_addr, shadow_off, total_bytes, elem_width, flags) in enumerate(records):
        if not (0 < rom_addr <= 0xFFFFFFFF):
            raise ValueError(f"scalar_table[{idx}]: invalid rom_addr {rom_addr:#x}")
        if elem_width not in (1, 2):
            raise ValueError(f"scalar_table[{idx}]: elem_width must be 1 or 2, got {elem_width}")
        if total_bytes < elem_width or (total_bytes % elem_width) != 0:
            raise ValueError(
                f"scalar_table[{idx}]: total_bytes={total_bytes} incompatible with elem_width={elem_width}"
            )
        if shadow_off + total_bytes > live_tuning.JK08A_SCALAR_SHADOW_SIZE:
            raise ValueError(
                f"scalar_table[{idx}]: shadow span [{shadow_off:#x}, {shadow_off + total_bytes:#x}) "
                f"exceeds {live_tuning.JK08A_SCALAR_SHADOW_SIZE}-byte shadow block"
            )
        if elem_width == 2 and (shadow_off & 1) != 0:
            raise ValueError(
                f"scalar_table[{idx}]: u16 shadow_off {shadow_off:#x} must be 2-byte aligned"
            )
        if (flags & ~live_tuning.SCALAR_FLAG_REJECT_ZERO) != 0:
            raise ValueError(f"scalar_table[{idx}]: unknown flags {flags:#04x}")
    return raw


def _validate_live_tuning_can_id(base_bytes: bytes) -> int:
    table_end = HCAN1_MAILBOX_TABLE_START + HCAN1_MAILBOX_RECORD_COUNT * HCAN1_RECORD_STRIDE
    if len(base_bytes) < max(TELEMETRY_BASE_ID_ADDRESS + 2, table_end):
        raise ValueError("base image is too small for HCAN1 mailbox and telemetry config checks")

    base_id = struct.unpack_from(">H", base_bytes, TELEMETRY_BASE_ID_ADDRESS)[0]
    if not (1 <= base_id <= can_telemetry.MAX_BASE_CAN_ID):
        raise ValueError(
            f"telemetry base CAN ID {base_id:#05x} at {TELEMETRY_BASE_ID_ADDRESS:#010x} "
            f"is outside 0x001..{can_telemetry.MAX_BASE_CAN_ID:#05x}"
        )
    resp_id = live_tuning_protocol.response_can_id(base_id)
    if resp_id >= 0x700:
        raise ValueError(
            f"Live Tuning response CAN ID {resp_id:#05x} must be below 0x700 "
            "(reserved diagnostic range)"
        )

    for index in range(HCAN1_MAILBOX_RECORD_COUNT):
        address = HCAN1_MAILBOX_TABLE_START + index * HCAN1_RECORD_STRIDE
        kind = base_bytes[address]
        if kind == HCAN1_INACTIVE_TYPE:
            continue
        if kind in HCAN1_RX_TYPES:
            direction = "RX"
        elif kind in HCAN1_TX_TYPES:
            direction = "TX"
        else:
            raise ValueError(
                f"JK08A: unreviewed stock HCAN1 record type {kind:#04x} at {address:#x}"
            )
        stock_id = struct.unpack_from(">H", base_bytes, address + 2)[0] >> 5
        if resp_id == stock_id:
            raise ValueError(
                f"JK08A: Live Tuning response CAN ID {resp_id:#05x} conflicts with "
                f"stock HCAN1 mailbox {index + 1} ({direction}, ROM record {index + 1})"
            )
    return resp_id


def compose(
    *,
    base: bytes | None = None,
    layout: live_tuning_layout.Layout | None = None,
    blobs: dict[str, bytes] | None = None,
    configuration: bytes | live_tuning.LiveTuningConfig | None = None,
    scalar_table: bytes | tuple[live_tuning.DirectScalarSpec, ...] | None = None,
) -> Composition:
    layout = layout or live_tuning_layout.load_layout()
    base_bytes = build_base_composition() if base is None else bytes(base)
    base_sha = hashlib.sha256(base_bytes).hexdigest()
    if (
        base is None
        and layout.base_composition_sha256 != live_tuning_layout.PLACEHOLDER_SHA256
        and base_sha != layout.base_composition_sha256
    ):
        raise ValueError(
            f"base composition SHA-256 mismatch: expected {layout.base_composition_sha256}, "
            f"got {base_sha}"
        )

    if blobs is None:
        validated_blobs = live_tuning_assembly.load_payloads(layout)
    else:
        expected_units = set(layout.assembly_unit_by_key)
        if set(blobs) != expected_units:
            raise ValueError(
                f"assembly blob set differs; missing={sorted(expected_units - set(blobs))}; "
                f"extra={sorted(set(blobs) - expected_units)}"
            )
        validated_blobs = {
            unit.key: live_tuning_layout.validate_assembled_blob(
                unit, blobs[unit.key], payloads_ready=layout.payloads_ready
            )
            for unit in layout.assembly_units
        }

    cfg_model, cfg_bytes = _validate_configuration(
        layout,
        live_tuning.default_jk08a_config() if configuration is None else configuration,
    )
    tbl_bytes = _validate_scalar_table(
        layout,
        live_tuning.encode_scalar_table() if scalar_table is None else scalar_table,
        cfg_model.scalar_count,
    )
    resp_id = _validate_live_tuning_can_id(base_bytes)

    owned = base_bytes[layout.owned_rom.start : layout.owned_rom.end]
    if owned != bytes([0xFF]) * layout.owned_rom.size:
        raise ValueError("owned_rom is not completely erased in base image")

    out = bytearray(base_bytes)
    writes = composition_write_ranges(layout)

    out[layout.configuration.start : layout.configuration.end] = cfg_bytes
    out[layout.scalar_table.start : layout.scalar_table.end] = tbl_bytes

    for unit in layout.assembly_units:
        out[unit.span.start : unit.span.end] = validated_blobs[unit.key]

    for hook in layout.hooks:
        if hook.width != 4:
            raise ValueError(f"hook {hook.key}: expected width 4")
        actual = struct.unpack_from(">I", out, hook.address)[0]
        if actual != hook.stock:
            raise ValueError(
                f"hook {hook.key} at {hook.address:#010x}: expected stock "
                f"{hook.stock:#010x}, got {actual:#010x}"
            )
        struct.pack_into(">I", out, hook.address, hook.replacement)

    allowed = bytearray(len(base_bytes))
    for span in writes:
        allowed[span.start : span.end] = b"\x01" * span.size
    changed_offsets = byte_diff.diff_offsets_sorted(base_bytes, out)
    for idx in changed_offsets:
        if not allowed[idx]:
            raise ValueError(
                f"unexpected write outside closed write set at {idx:#010x}"
            )
    changed = len(changed_offsets)

    if (
        out[layout.reserved_rom.start : layout.reserved_rom.end]
        != bytes([0xFF]) * layout.reserved_rom.size
    ):
        raise ValueError("reserved_rom is not erased after composition")

    result_bytes = bytes(out)
    digest = hashlib.sha256(result_bytes).hexdigest()
    if (
        configuration is None
        and scalar_table is None
        and base is None
        and layout.expected_composition_sha256 != live_tuning_layout.PLACEHOLDER_SHA256
        and digest != layout.expected_composition_sha256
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
        scalar_table=tbl_bytes,
        response_can_id=resp_id,
        changed_bytes=changed,
        permitted_write_bytes=sum(span.size for span in writes),
        instruction_count=layout.assembled_instruction_count,
        code_entry_count=len(layout.code_regions),
        hook_count=len(layout.hooks),
        checksums_recalculated=False,
    )
