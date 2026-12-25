"""Compose exact JK08A Live Tuning (`LTCF` v1) on top of Rotational Idle + CAN Telemetry."""

from __future__ import annotations

import hashlib
import struct
import sys
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches import byte_diff, runtime_targets  # noqa: E402
from patches.can_telemetry import can_telemetry, can_telemetry_compose  # noqa: E402
from patches.live_tuning import live_tuning, live_tuning_assembly, live_tuning_layout  # noqa: E402
from patches.map_switching import map_switching_assembly as assembly_common  # noqa: E402
from patches.map_switching import map_switching_compose  # noqa: E402
from patches.map_switching import map_switching_layout as common  # noqa: E402
from patches.rotational_idle import rotational_idle_compose  # noqa: E402
from tools.protocols import live_tuning_protocol  # noqa: E402

TELEMETRY_BASE_ID_ADDRESS = 0x000D4E08
HCAN1_MAILBOX_TABLE_START = 0x0000975A
HCAN1_MAILBOX_RECORD_COUNT = 30
HCAN1_RECORD_STRIDE = 4
HCAN1_RX_TYPES = frozenset((1, 2))
HCAN1_TX_TYPES = frozenset((3, 4))
SH7059_HCAN1_TX_TYPES = frozenset((3, 4, 0x23, 0x53, 0xA3, 0xB3, 0xC3))
HCAN1_INACTIVE_TYPE = 5
STOCK_INACTIVE_MAILBOX_RECORD = b"\x05\x00\x00\x00"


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


def build_base_composition(rom: str = "JK08A") -> bytes:
    canonical = live_tuning_layout.normalize_rom(rom)
    if canonical == "JK08A":
        return rotational_idle_compose.compose(base=can_telemetry_compose.compose().data).data
    target = runtime_targets.load_runtime_target(canonical)
    composed = map_switching_compose.compose(
        layout=target.map_layout,
        image=target.stock_image,
        blobs=target.map_payloads,
    )
    return bytes(composed.data)


def composition_write_ranges(layout: live_tuning_layout.Layout) -> tuple[common.AddressRange, ...]:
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
    for left, right in pairwise(ranges):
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
        raise ValueError(f"configuration is {len(raw)} bytes, expected {layout.configuration.size}")
    model = live_tuning.decode_config(raw)
    live_tuning.require_structural_config_for_rom(layout.rom, model)
    if live_tuning.encode_config(model) != raw:
        raise ValueError("Live Tuning configuration round trip differs")
    return model, raw


def _validate_scalar_record(
    idx: int,
    record: tuple[int, int, int, int, int],
    shadow_size: int,
) -> None:
    rom_addr, shadow_off, total_bytes, elem_width, flags = record
    if not (0 < rom_addr <= 0xFFFFFFFF):
        raise ValueError(f"scalar_table[{idx}]: invalid rom_addr {rom_addr:#x}")
    if elem_width not in (1, 2):
        raise ValueError(f"scalar_table[{idx}]: elem_width must be 1 or 2, got {elem_width}")
    if total_bytes < elem_width or (total_bytes % elem_width) != 0:
        raise ValueError(
            f"scalar_table[{idx}]: total_bytes={total_bytes} incompatible "
            f"with elem_width={elem_width}"
        )
    if shadow_off + total_bytes > shadow_size:
        span_end = shadow_off + total_bytes
        raise ValueError(
            f"scalar_table[{idx}]: shadow span [{shadow_off:#x}, {span_end:#x}) "
            f"exceeds {shadow_size}-byte shadow block"
        )
    if elem_width == 2 and (shadow_off & 1) != 0:
        raise ValueError(
            f"scalar_table[{idx}]: u16 shadow_off {shadow_off:#x} must be 2-byte aligned"
        )
    if (flags & ~live_tuning.SCALAR_FLAG_REJECT_ZERO) != 0:
        raise ValueError(f"scalar_table[{idx}]: unknown flags {flags:#04x}")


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
        raise ValueError(f"scalar_table is {len(raw)} bytes, expected {layout.scalar_table.size}")
    records = live_tuning.decode_scalar_table(raw, scalar_count)
    shadow_size = layout.ram.scalar_shadow.size
    for idx, record in enumerate(records):
        _validate_scalar_record(idx, record, shadow_size)
    expected = live_tuning.encode_scalar_table(live_tuning.static_scalars_for_rom(layout.rom))
    if raw != expected:
        raise ValueError(
            f"{layout.rom}: scalar_table differs from the pinned ROM direct-scalar contract"
        )
    return raw


def _validate_standalone_mailboxes_inactive(
    base_bytes: bytes,
    layout: live_tuning_layout.Layout,
    can_cfg: live_tuning_layout.StandaloneCanConfig,
) -> None:
    table_end = can_cfg.mailbox_table_start + can_cfg.mailbox_record_count * HCAN1_RECORD_STRIDE
    if len(base_bytes) < table_end:
        raise ValueError(f"{layout.rom}: base image is too small for HCAN1 mailbox table checks")

    for role, mb_idx, rec_addr in (
        ("RX", can_cfg.rx_mailbox_index, can_cfg.rx_mailbox_record_address),
        ("TX", can_cfg.tx_mailbox_index, can_cfg.tx_mailbox_record_address),
    ):
        actual = base_bytes[rec_addr : rec_addr + HCAN1_RECORD_STRIDE]
        if actual != STOCK_INACTIVE_MAILBOX_RECORD:
            raise ValueError(
                f"{layout.rom}: standalone Live Tuning {role} mailbox {mb_idx} "
                f"ROM record at {rec_addr:#010x} is not inactive "
                f"(expected {STOCK_INACTIVE_MAILBOX_RECORD.hex()}, got {actual.hex()})"
            )


def _validate_standalone_can_id_values(
    layout: live_tuning_layout.Layout,
    can_cfg: live_tuning_layout.StandaloneCanConfig,
) -> tuple[int, int]:
    base_id = can_cfg.base_can_id
    if not (1 <= base_id <= can_telemetry.MAX_BASE_CAN_ID):
        raise ValueError(
            f"{layout.rom}: Live Tuning base CAN ID {base_id:#05x} "
            f"is outside 0x001..{can_telemetry.MAX_BASE_CAN_ID:#05x}"
        )
    resp_id = live_tuning_protocol.response_can_id(base_id)
    ctrl_id = live_tuning_protocol.control_can_id(base_id)
    for role, cid in (("response", resp_id), ("control", ctrl_id)):
        if cid in can_cfg.hardcoded_diag_ids:
            raise ValueError(
                f"{layout.rom}: Live Tuning {role} CAN ID {cid:#05x} conflicts "
                "with hardcoded diagnostic CAN ID"
            )
        if cid >= 0x700:
            raise ValueError(
                f"{layout.rom}: Live Tuning {role} CAN ID {cid:#05x} must be "
                "below 0x700 (reserved diagnostic range)"
            )
    return resp_id, ctrl_id


def _validate_standalone_can_table_conflicts(
    base_bytes: bytes,
    layout: live_tuning_layout.Layout,
    can_cfg: live_tuning_layout.StandaloneCanConfig,
    checked_ids: tuple[tuple[str, int], ...],
) -> None:
    for index in range(can_cfg.mailbox_record_count):
        address = can_cfg.mailbox_table_start + index * HCAN1_RECORD_STRIDE
        kind = base_bytes[address]
        if kind == HCAN1_INACTIVE_TYPE:
            continue
        if kind in HCAN1_RX_TYPES:
            direction = "RX"
        elif kind in SH7059_HCAN1_TX_TYPES:
            direction = "TX"
        else:
            raise ValueError(
                f"{layout.rom}: unreviewed stock HCAN1 record type {kind:#04x} at {address:#x}"
            )
        stock_id = struct.unpack_from(">H", base_bytes, address + 2)[0] >> 5
        mailbox = 1 if (kind & 0xF0) or index > 30 else index + 1
        for role, cid in checked_ids:
            if cid == stock_id:
                raise ValueError(
                    f"{layout.rom}: Live Tuning {role} CAN ID {cid:#05x} conflicts with "
                    f"stock HCAN1 mailbox {mailbox} ({direction}, ROM record {index + 1})"
                )


def validate_standalone_can_ids(
    base_bytes: bytes,
    layout: live_tuning_layout.Layout,
) -> int:
    can_cfg = layout.can
    if can_cfg is None:
        raise ValueError(f"{layout.rom}: standalone_can layout missing [can] config")
    _validate_standalone_mailboxes_inactive(base_bytes, layout, can_cfg)
    resp_id, ctrl_id = _validate_standalone_can_id_values(layout, can_cfg)
    _validate_standalone_can_table_conflicts(
        base_bytes, layout, can_cfg, (("response", resp_id), ("control", ctrl_id))
    )
    return resp_id


_validate_standalone_can_ids = validate_standalone_can_ids


def _validate_live_tuning_can_id(
    base_bytes: bytes,
    layout: live_tuning_layout.Layout | None = None,
) -> int:
    if layout is not None and layout.standalone_can:
        return validate_standalone_can_ids(base_bytes, layout)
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


def _resolve_blobs(
    layout: live_tuning_layout.Layout,
    blobs: dict[str, bytes] | None,
) -> dict[str, bytes]:
    if blobs is None:
        return live_tuning_assembly.load_payloads(layout)
    expected_units = set(layout.assembly_unit_by_key)
    if set(blobs) != expected_units:
        raise ValueError(
            f"assembly blob set differs; missing={sorted(expected_units - set(blobs))}; "
            f"extra={sorted(set(blobs) - expected_units)}"
        )
    return {
        unit.key: live_tuning_layout.validate_assembled_blob(
            unit, blobs[unit.key], payloads_ready=layout.payloads_ready
        )
        for unit in layout.assembly_units
    }


def _apply_hooks(out: bytearray, layout: live_tuning_layout.Layout) -> None:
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


def _verify_write_bounds(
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
    base: bytes | None = None,
    layout: live_tuning_layout.Layout | None = None,
    blobs: dict[str, bytes] | None = None,
    configuration: bytes | live_tuning.LiveTuningConfig | None = None,
    scalar_table: bytes | tuple[live_tuning.DirectScalarSpec, ...] | None = None,
) -> Composition:
    layout = layout or live_tuning_layout.load_layout()
    base_bytes = build_base_composition(layout.rom) if base is None else bytes(base)
    base_sha = hashlib.sha256(base_bytes).hexdigest()
    if base is None and layout.base_composition_sha256 not in (
        live_tuning_layout.PLACEHOLDER_SHA256,
        base_sha,
    ):
        raise ValueError(
            f"base composition SHA-256 mismatch: expected {layout.base_composition_sha256}, "
            f"got {base_sha}"
        )

    validated_blobs = _resolve_blobs(layout, blobs)
    cfg_model, cfg_bytes = _validate_configuration(
        layout,
        live_tuning.default_config_for_rom(layout.rom) if configuration is None else configuration,
    )
    tbl_bytes = _validate_scalar_table(
        layout,
        live_tuning.encode_scalar_table(live_tuning.static_scalars_for_rom(layout.rom))
        if scalar_table is None
        else scalar_table,
        cfg_model.scalar_count,
    )
    resp_id = _validate_live_tuning_can_id(base_bytes, layout=layout)
    if layout.standalone_can:
        wrappers_unit = layout.assembly_unit_by_key["wrappers"]
        parsed_wrappers = assembly_common.parse_source(
            Path(__file__).resolve().parent / wrappers_unit.source,
            wrappers_unit.span.start,
            wrappers_unit.span.end,
        )
        live_tuning_assembly.validate_standalone_can_literals(
            layout, parsed_wrappers, validated_blobs["wrappers"]
        )

    owned = base_bytes[layout.owned_rom.start : layout.owned_rom.end]
    if owned != bytes([0xFF]) * layout.owned_rom.size:
        raise ValueError("owned_rom is not completely erased in base image")

    out = bytearray(base_bytes)
    writes = composition_write_ranges(layout)

    out[layout.configuration.start : layout.configuration.end] = cfg_bytes
    out[layout.scalar_table.start : layout.scalar_table.end] = tbl_bytes

    for unit in layout.assembly_units:
        out[unit.span.start : unit.span.end] = validated_blobs[unit.key]

    _apply_hooks(out, layout)
    changed = _verify_write_bounds(base_bytes, out, writes)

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
        and layout.expected_composition_sha256
        not in (live_tuning_layout.PLACEHOLDER_SHA256, digest)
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
