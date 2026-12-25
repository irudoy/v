"""Checksum-closing Launch Control (LCCF v1) stage helper for the unified ROM builder."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from romcore import rom_checksums

from patches import jk08a_checksums as canonical_checksums
from patches import map_switching
from patches.core.layout import read_integer, validate_assembled_blob
from patches.core.publish import (
    PatchError,
    final_write_offsets,
    md5,
    sha256,
    validate_source_image,
    verify_patched_output,
)
from patches.launch_control import (
    launch_control,
    launch_control_assembly,
    launch_control_compose,
    launch_control_layout,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

HARDWARE_RESULTS_PATH = Path(__file__).resolve().parents[1] / "hardware-results.toml"


def _extract_base_digest(data: dict[str, object]) -> str:
    ms_table = data["map_switching"]
    if not isinstance(ms_table, dict):
        raise TypeError("map_switching table must be a mapping")
    stages = [
        stage
        for stage in ms_table["stages"]
        if isinstance(stage, dict) and stage.get("use") == "rolling_launch_base"
    ]
    if len(stages) != 1:
        raise KeyError("one map-switching stage with use rolling_launch_base")
    value = stages[0]["sha256"]
    if not isinstance(value, str):
        raise TypeError("sha256 must be a string")
    return value


def _load_base_digest() -> str:
    try:
        data = tomllib.loads(HARDWARE_RESULTS_PATH.read_text(encoding="utf-8"))
        return _extract_base_digest(data)
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError) as error:
        raise RuntimeError(f"cannot load {HARDWARE_RESULTS_PATH}: {error}") from error


LOCKED_MAP_SWITCHING_SOURCE_SHA256 = _load_base_digest()


@dataclass(frozen=True)
class PatchResult:
    data: bytes
    configuration: bytes
    efficiency: bytes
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
    diagnostic_count: int


def _require_map_switching_endpoint(
    source: bytes,
    layout: map_switching.Layout,
    payloads: Mapping[str, bytes],
    context: str,
) -> None:
    for unit in layout.assembly_units:
        actual = source[unit.span.start : unit.span.end]
        expected = map_switching.endpoint_unit_bytes(layout, payloads, unit)
        if actual != expected:
            raise PatchError(f"{context}: map-switching unit {unit.key} differs")
    for hook in layout.hooks:
        actual = read_integer(source, hook.address, hook.width, layout.byte_order)
        if actual != hook.replacement:
            raise PatchError(
                f"{context}: map-switching hook {hook.key} is "
                f"{actual:#x}, expected {hook.replacement:#x}"
            )


def _require_launch_base(source: bytes, layout: launch_control_layout.Layout, context: str) -> None:
    for span in layout.claimed_rom_ranges:
        erased = bytes([0xFF]) * span.size
        actual = source[span.start : span.end]
        if actual != erased:
            raise PatchError(f"{context}: Launch Control ROM allocation is occupied ({span.key})")
    for hook in layout.hooks:
        value = read_integer(source, hook.address, hook.width, layout.byte_order)
        if value != hook.stock:
            raise PatchError(
                f"{context}: Launch Control base hook {hook.key} is "
                f"{value:#x}, expected {hook.stock:#x}"
            )
    for item in layout.diagnostics:
        value = read_integer(source, item.pointer_address, 4, layout.byte_order)
        if value != item.stock:
            raise PatchError(f"{context}: DID {item.did:#06x} pointer is occupied")


def _validate_calibration(
    calibration: launch_control.Calibration,
) -> tuple[launch_control.Calibration, bytes]:
    if not isinstance(calibration, launch_control.Calibration):
        raise PatchError("calibration must be a Launch Control Calibration")
    if not calibration.is_valid():
        raise PatchError("Launch Control LCCF v1 calibration is invalid")
    configuration = calibration.to_bytes()
    if launch_control.Calibration.from_bytes(configuration) != calibration:
        raise PatchError("Launch Control calibration round trip differs")
    return calibration, configuration


def _load_validated_payloads(
    map_layout: map_switching.Layout,
    layout: launch_control_layout.Layout,
    map_payloads: Mapping[str, bytes] | None,
    blobs: Mapping[str, bytes] | None,
) -> tuple[dict[str, bytes], dict[str, bytes]]:
    try:
        resolved_map = map_payloads or map_switching.load_payloads(map_layout)
        resolved_blobs = blobs or launch_control_assembly.load_payloads(layout)
    except (OSError, ValueError, PatchError) as error:
        raise PatchError(str(error)) from error

    if set(resolved_map) != set(map_layout.assembly_unit_by_key):
        raise PatchError("map-switching payload set differs from layout")
    try:
        checked_map = {
            unit.key: validate_assembled_blob(unit, resolved_map[unit.key])
            for unit in map_layout.assembly_units
        }
        checked_blobs = launch_control_compose.validated_blobs(layout, resolved_blobs)
    except (OSError, ValueError) as error:
        raise PatchError(str(error)) from error
    return checked_map, checked_blobs


def patch_image(  # noqa: PLR0913
    source: bytes | bytearray,
    *,
    calibration: launch_control.Calibration,
    efficiency: bytes | bytearray | launch_control.EfficiencyTable,
    map_layout: map_switching.Layout | None = None,
    launch_layout: launch_control_layout.Layout | None = None,
    map_payloads: Mapping[str, bytes] | None = None,
    launch_payloads: Mapping[str, bytes] | None = None,
    source_name: str = "<memory>",
    expected_source_sha256: str | None = LOCKED_MAP_SWITCHING_SOURCE_SHA256,
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
) -> PatchResult:
    """Return one checksum-valid Launch Control image after strict checks."""
    map_layout = map_layout or map_switching.load_layout()
    layout = launch_layout or launch_control_layout.load_layout()
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    checked_map, blobs = _load_validated_payloads(map_layout, layout, map_payloads, launch_payloads)

    source_bytes, source_digest, source_verification = validate_source_image(
        source, checksum_layout, source_name, expected_source_sha256
    )
    _require_map_switching_endpoint(source_bytes, map_layout, checked_map, source_name)
    _require_launch_base(source_bytes, layout, source_name)
    calibration, configuration = _validate_calibration(calibration)
    try:
        eff_bytes = launch_control_compose.validate_efficiency(layout, efficiency)
    except (TypeError, ValueError) as error:
        raise PatchError(f"Launch Control efficiency table is invalid: {error}") from error

    try:
        comp = launch_control_compose.compose(
            layout=layout,
            base=source_bytes,
            blobs=blobs,
            configuration=configuration,
            efficiency=eff_bytes,
            require_expected_sha256=False,
        )
        patched = bytes(rom_checksums.recalculate(comp.data, checksum_layout))
        output_verification = rom_checksums.require_valid(
            patched, checksum_layout, "Launch Control output"
        )
    except (rom_checksums.ChecksumError, ValueError) as error:
        raise PatchError(str(error)) from error

    permitted, checksum_offsets = final_write_offsets(
        launch_control_compose.composition_write_ranges(layout),
        checksum_layout,
        "Launch Control",
    )
    final_changed_bytes, permitted_write_bytes, checksum_changed_bytes = verify_patched_output(
        source_bytes,
        comp.data,
        patched,
        write_bounds=(permitted, checksum_offsets),
        feature_label="Launch Control",
    )
    if patched[layout.configuration.start : layout.configuration.end] != configuration:
        raise PatchError("final Launch Control configuration differs")
    if patched[layout.efficiency.start : layout.efficiency.end] != eff_bytes:
        raise PatchError("final Launch Control efficiency table differs")

    return PatchResult(
        data=patched,
        configuration=configuration,
        efficiency=eff_bytes,
        source_sha256=source_digest,
        output_sha256=sha256(patched),
        source_checksums=source_verification.stored,
        output_checksums=output_verification.stored,
        composition_changed_bytes=comp.changed_bytes,
        final_changed_bytes=final_changed_bytes,
        permitted_write_bytes=permitted_write_bytes,
        checksum_changed_bytes=checksum_changed_bytes,
        instruction_count=comp.instruction_count,
        code_entry_count=comp.code_entry_count,
        diagnostic_count=comp.diagnostic_count,
    )


__all__ = [
    "LOCKED_MAP_SWITCHING_SOURCE_SHA256",
    "PatchError",
    "PatchResult",
    "md5",
    "patch_image",
    "sha256",
]
