"""Apply a validated Live Tuning (`LTCF` v1) layout to a Rotational Idle + CAN Telemetry ROM."""

from __future__ import annotations

import hashlib
import sys
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Literal

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from romcore import rom_checksums  # noqa: E402

from patches import byte_diff, runtime_targets  # noqa: E402
from patches import jk08a_checksums as canonical_checksums  # noqa: E402
from patches.can_telemetry import can_telemetry, can_telemetry_assembly, can_telemetry_layout  # noqa: E402
from patches.live_tuning import live_tuning_assembly, live_tuning_compose, live_tuning_layout  # noqa: E402
from patches.map_switching import (  # noqa: E402
    map_switching_compose,
    map_switching_cruise_free,
    map_switching_eeprom,
)
from patches.rotational_idle import (  # noqa: E402
    rotational_idle,
    rotational_idle_assembly,
    rotational_idle_layout,
)

if TYPE_CHECKING:
    from patches.live_tuning import live_tuning
    from patches.map_switching import map_switching_layout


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


def sha256(data: bytes | bytearray | memoryview) -> str:
    return hashlib.sha256(bytes(data)).hexdigest()


def _read_integer(data: bytes, address: int, width: int, byte_order: str = "big") -> int:
    if byte_order not in ("big", "little"):
        raise PatchError(f"unsupported byte order {byte_order!r}")
    order: Literal["big", "little"] = "big" if byte_order == "big" else "little"
    return int.from_bytes(data[address : address + width], order)


def _require_telemetry_base_endpoints(
    source: bytes,
    telemetry_layout: can_telemetry_layout.Layout,
    telemetry_payloads: dict[str, bytes],
    ri_hook_addresses: set[int],
    context: str,
) -> None:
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
    except (TypeError, ValueError):
        parsed_telemetry_cfg = None
    if parsed_telemetry_cfg is None or not parsed_telemetry_cfg.is_valid():
        raise PatchError(f"{context}: CAN telemetry configuration is invalid")
    mb_addr = telemetry_layout.mailbox_record_address
    expected_mb_record = parsed_telemetry_cfg.mailbox_record()
    if source[mb_addr : mb_addr + len(expected_mb_record)] != expected_mb_record:
        raise PatchError(
            f"{context}: CAN telemetry mailbox {telemetry_layout.mailbox_index} "
            f"ROM record at {mb_addr:#010x} differs"
        )


def _require_ri_base_endpoints(
    source: bytes,
    ri_layout: rotational_idle_layout.Layout,
    ri_payloads: dict[str, bytes],
    context: str,
) -> None:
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


def _require_mscf_optional_configs(
    source: bytes,
    map_layout: map_switching_layout.Layout,
    context: str,
) -> None:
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


def _require_standalone_can_mailboxes(
    source: bytes,
    lt_layout: live_tuning_layout.Layout,
    context: str,
) -> None:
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


def _require_mscf_base_endpoints(
    source: bytes,
    map_layout: map_switching_layout.Layout,
    map_payloads: dict[str, bytes],
    lt_layout: live_tuning_layout.Layout,
    context: str,
) -> None:
    for unit in map_layout.assembly_units:
        actual = source[unit.span.start : unit.span.end]
        expected = map_switching_compose.endpoint_unit_bytes(map_layout, map_payloads, unit)
        if actual != expected:
            raise PatchError(f"{context}: Map Switching unit {unit.key} differs")
    for hook in map_layout.hooks:
        actual = _read_integer(source, hook.address, hook.width, map_layout.byte_order)
        if actual != hook.replacement:
            raise PatchError(f"{context}: Map Switching hook {hook.key} differs")
    _require_mscf_optional_configs(source, map_layout, context)
    _require_standalone_can_mailboxes(source, lt_layout, context)


def _resolve_checksum_layout(
    layout: live_tuning_layout.Layout,
    checksum_layout: rom_checksums.ChecksumLayout | None,
) -> rom_checksums.ChecksumLayout:
    if checksum_layout is not None:
        return checksum_layout
    if layout.rom == "JK08A":
        return canonical_checksums.LAYOUT
    return rom_checksums.layout_for_rom(layout.rom)


def _final_write_offsets(
    layout: live_tuning_layout.Layout,
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
) -> tuple[set[int], set[int]]:
    resolved_checksum = _resolve_checksum_layout(layout, checksum_layout)
    composition = set(
        chain.from_iterable(
            range(item.start, item.end)
            for item in live_tuning_compose.composition_write_ranges(layout)
        )
    )
    checksum = set(rom_checksums.checksum_byte_offsets(resolved_checksum))
    overlap = composition & checksum
    if overlap:
        raise PatchError(f"checksum overlaps Live Tuning write set at {min(overlap):#x}")
    return composition | checksum, checksum


def _resolve_lt_payloads(
    lt_layout: live_tuning_layout.Layout,
    blobs: dict[str, bytes] | None,
) -> dict[str, bytes]:
    if blobs is None:
        return live_tuning_assembly.load_payloads(lt_layout)
    expected_units = set(lt_layout.assembly_unit_by_key)
    if set(blobs) != expected_units:
        raise ValueError(
            f"assembly blob set differs; missing={sorted(expected_units - set(blobs))}; "
            f"extra={sorted(set(blobs) - expected_units)}"
        )
    return {
        unit.key: live_tuning_layout.validate_assembled_blob(
            unit, blobs[unit.key], payloads_ready=lt_layout.payloads_ready
        )
        for unit in lt_layout.assembly_units
    }


@dataclass(frozen=True)
class _BaseEndpoints:
    map_layout: map_switching_layout.Layout | None = None
    map_payloads: dict[str, bytes] | None = None
    telemetry_layout: can_telemetry_layout.Layout | None = None
    telemetry_payloads: dict[str, bytes] | None = None
    ri_layout: rotational_idle_layout.Layout | None = None
    ri_payloads: dict[str, bytes] | None = None


def _resolve_base_endpoints(
    lt_layout: live_tuning_layout.Layout,
    overrides: _BaseEndpoints,
) -> _BaseEndpoints:
    if lt_layout.standalone_can:
        map_layout = overrides.map_layout
        map_payloads = overrides.map_payloads
        if map_layout is None or map_payloads is None:
            target = runtime_targets.load_runtime_target(lt_layout.rom)
            map_layout = map_layout or target.map_layout
            map_payloads = map_payloads or target.map_payloads
        return _BaseEndpoints(map_layout=map_layout, map_payloads=map_payloads)

    telemetry_layout = overrides.telemetry_layout or can_telemetry_layout.load_layout()
    telemetry_payloads = overrides.telemetry_payloads or can_telemetry_assembly.load_payloads(
        telemetry_layout
    )
    ri_layout = overrides.ri_layout or rotational_idle_layout.load_layout()
    ri_payloads = overrides.ri_payloads or rotational_idle_assembly.load_payloads(ri_layout)
    return _BaseEndpoints(
        telemetry_layout=telemetry_layout,
        telemetry_payloads=telemetry_payloads,
        ri_layout=ri_layout,
        ri_payloads=ri_payloads,
    )


def _validate_source_image(
    image_bytes: bytes | bytearray,
    checksum_layout: rom_checksums.ChecksumLayout,
    source_name: str,
    expected_source_sha256: str | None,
) -> tuple[bytes, str, rom_checksums.ChecksumVerification]:
    source = bytes(image_bytes)
    if len(source) != checksum_layout.rom_size:
        raise PatchError(
            f"{source_name}: source has {len(source)} bytes, expected {checksum_layout.rom_size}"
        )
    source_digest = sha256(source)
    if expected_source_sha256 is not None and source_digest != expected_source_sha256:
        raise PatchError(
            f"{source_name}: source SHA-256 is {source_digest}, expected {expected_source_sha256}"
        )
    try:
        source_verification = rom_checksums.require_valid(source, checksum_layout, source_name)
    except rom_checksums.ChecksumError as error:
        raise PatchError(str(error)) from error
    return source, source_digest, source_verification


def _verify_base_endpoints(
    source: bytes,
    lt_layout: live_tuning_layout.Layout,
    endpoints: _BaseEndpoints,
    source_name: str,
) -> None:
    if lt_layout.standalone_can:
        if endpoints.map_layout is None or endpoints.map_payloads is None:
            raise PatchError(f"{source_name}: missing Map Switching base endpoints")
        _require_mscf_base_endpoints(
            source,
            endpoints.map_layout,
            endpoints.map_payloads,
            lt_layout,
            source_name,
        )
        return
    if (
        endpoints.telemetry_layout is None
        or endpoints.telemetry_payloads is None
        or endpoints.ri_layout is None
        or endpoints.ri_payloads is None
    ):
        raise PatchError(f"{source_name}: missing legacy base endpoints")
    ri_hook_addresses = {hook.address for hook in endpoints.ri_layout.hooks}
    _require_telemetry_base_endpoints(
        source,
        endpoints.telemetry_layout,
        endpoints.telemetry_payloads,
        ri_hook_addresses,
        source_name,
    )
    _require_ri_base_endpoints(
        source,
        endpoints.ri_layout,
        endpoints.ri_payloads,
        source_name,
    )


def _verify_final_output(
    source: bytes,
    composed: live_tuning_compose.Composition,
    patched: bytes,
    lt_layout: live_tuning_layout.Layout,
    checksum_layout: rom_checksums.ChecksumLayout,
) -> tuple[int, int, int]:
    permitted, checksum_offsets = _final_write_offsets(lt_layout, checksum_layout)
    changed = byte_diff.diff_offsets(source, patched)
    outside = changed - permitted
    if outside:
        raise PatchError(f"Live Tuning output changes undeclared byte at {min(outside):#x}")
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
    if patched[lt_layout.scalar_table.start : lt_layout.scalar_table.end] != composed.scalar_table:
        raise PatchError("final Live Tuning scalar table differs")
    return len(changed), len(permitted), len(changed & checksum_offsets)


def patch_image(  # noqa: PLR0913
    image_bytes: bytes | bytearray,
    *,
    configuration: bytes | live_tuning.LiveTuningConfig | None = None,
    scalar_table: bytes | tuple[live_tuning.DirectScalarSpec, ...] | None = None,
    layout: live_tuning_layout.Layout | None = None,
    blobs: dict[str, bytes] | None = None,
    telemetry_layout: can_telemetry_layout.Layout | None = None,
    telemetry_payloads: dict[str, bytes] | None = None,
    ri_layout: rotational_idle_layout.Layout | None = None,
    ri_payloads: dict[str, bytes] | None = None,
    map_layout: map_switching_layout.Layout | None = None,
    map_payloads: dict[str, bytes] | None = None,
    require_base_endpoints: bool = True,
    source_name: str = "<memory>",
    expected_source_sha256: str | None = None,
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
) -> PatchResult:
    lt_layout = layout or live_tuning_layout.load_layout()
    resolved_checksum = _resolve_checksum_layout(lt_layout, checksum_layout)
    overrides = _BaseEndpoints(
        map_layout=map_layout,
        map_payloads=map_payloads,
        telemetry_layout=telemetry_layout,
        telemetry_payloads=telemetry_payloads,
        ri_layout=ri_layout,
        ri_payloads=ri_payloads,
    )
    try:
        lt_payloads = _resolve_lt_payloads(lt_layout, blobs)
        endpoints = (
            _resolve_base_endpoints(lt_layout, overrides) if require_base_endpoints else None
        )
    except (KeyError, OSError, ValueError) as error:
        raise PatchError(str(error)) from error

    source, source_digest, source_verification = _validate_source_image(
        image_bytes, resolved_checksum, source_name, expected_source_sha256
    )
    if endpoints is not None:
        _verify_base_endpoints(source, lt_layout, endpoints, source_name)

    try:
        composed = live_tuning_compose.compose(
            base=source,
            layout=lt_layout,
            blobs=lt_payloads,
            configuration=configuration,
            scalar_table=scalar_table,
        )
        patched = bytes(rom_checksums.recalculate(composed.data, resolved_checksum))
        output_verification = rom_checksums.require_valid(
            patched, resolved_checksum, "Live Tuning output"
        )
    except (rom_checksums.ChecksumError, ValueError) as error:
        raise PatchError(str(error)) from error

    final_changed_bytes, permitted_write_bytes, checksum_changed_bytes = _verify_final_output(
        source, composed, patched, lt_layout, resolved_checksum
    )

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
        final_changed_bytes=final_changed_bytes,
        permitted_write_bytes=permitted_write_bytes,
        checksum_changed_bytes=checksum_changed_bytes,
        instruction_count=composed.instruction_count,
        code_entry_count=composed.code_entry_count,
        hook_count=composed.hook_count,
    )
