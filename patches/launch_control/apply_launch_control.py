"""Compose the validated JK08A Launch Control (LCCF v1) stage for the ROM builder.

Applies all 13 SH-2E units, 8 hook words, 12 diagnostic DID pointers, one
validated 110-byte LCCF v1 configuration record, and the 82-byte efficiency
table E[0..40] derived from F onto the exact Map Switching (MSCF v2) stage,
recalculates checksums, and enforces the closed write set.
"""

from __future__ import annotations

import hashlib
import sys
import tomllib
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from romcore import rom_checksums  # noqa: E402

from patches import byte_diff  # noqa: E402
from patches import jk08a_checksums as canonical_checksums  # noqa: E402
from patches.launch_control import (  # noqa: E402
    launch_control,
    launch_control_assembly,
    launch_control_compose,
    launch_control_layout,
)
from patches.map_switching import apply_map_switching as map_runtime  # noqa: E402
from patches.map_switching import map_switching_compose as map_composer  # noqa: E402
from patches.map_switching import map_switching_layout as map_layout_model  # noqa: E402

HARDWARE_RESULTS_PATH = Path(__file__).resolve().parents[1] / "hardware-results.toml"


def _extract_base_digest(data: dict[str, object]) -> str:
    map_switching = data["map_switching"]
    if not isinstance(map_switching, dict):
        raise TypeError("map_switching table must be a mapping")
    stages = [
        stage
        for stage in map_switching["stages"]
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


class PatchError(ValueError):
    """Raised when an input, payload, configuration, or output is unsafe."""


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


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def md5(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def _read_integer(data: bytes, address: int, width: int, byte_order: str) -> int:
    if byte_order not in ("big", "little"):
        raise PatchError(f"unsupported byte order {byte_order!r}")
    order: Literal["big", "little"] = "big" if byte_order == "big" else "little"
    return int.from_bytes(data[address : address + width], order)


def _require_map_switching_endpoint(
    source: bytes,
    layout: map_layout_model.Layout,
    payloads: Mapping[str, bytes],
    context: str,
) -> None:
    for unit in layout.assembly_units:
        actual = source[unit.span.start : unit.span.end]
        expected = map_composer.endpoint_unit_bytes(layout, payloads, unit)
        if actual != expected:
            raise PatchError(f"{context}: map-switching unit {unit.key} differs")
    for hook in layout.hooks:
        actual = _read_integer(source, hook.address, hook.width, layout.byte_order)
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
        value = _read_integer(source, hook.address, hook.width, layout.byte_order)
        if value != hook.stock:
            raise PatchError(
                f"{context}: Launch Control base hook {hook.key} is "
                f"{value:#x}, expected {hook.stock:#x}"
            )
    for item in layout.diagnostics:
        value = _read_integer(source, item.pointer_address, 4, layout.byte_order)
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


def _final_write_offsets(
    layout: launch_control_layout.Layout,
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
) -> tuple[set[int], set[int]]:
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    composition = set(
        chain.from_iterable(
            range(item.start, item.end)
            for item in launch_control_compose.composition_write_ranges(layout)
        )
    )
    checksum = set(rom_checksums.checksum_byte_offsets(checksum_layout))
    overlap = composition & checksum
    if overlap:
        raise PatchError(f"checksum field overlaps Launch Control write set at {min(overlap):#x}")
    return composition | checksum, checksum


def _load_validated_payloads(
    map_layout: map_layout_model.Layout,
    layout: launch_control_layout.Layout,
    map_payloads: Mapping[str, bytes] | None,
    blobs: Mapping[str, bytes] | None,
) -> tuple[dict[str, bytes], dict[str, bytes]]:
    try:
        resolved_map = map_payloads or map_runtime.load_payloads(map_layout)
        resolved_blobs = blobs or launch_control_assembly.load_payloads(layout)
    except (OSError, ValueError, map_runtime.PatchError) as error:
        raise PatchError(str(error)) from error

    if set(resolved_map) != set(map_layout.assembly_unit_by_key):
        raise PatchError("map-switching payload set differs from layout")
    try:
        checked_map = {
            unit.key: map_layout_model.validate_assembled_blob(unit, resolved_map[unit.key])
            for unit in map_layout.assembly_units
        }
        checked_blobs = launch_control_compose.validated_blobs(layout, resolved_blobs)
    except (OSError, ValueError) as error:
        raise PatchError(str(error)) from error
    return checked_map, checked_blobs


def _validate_source_image(
    source: bytes,
    checksum_layout: rom_checksums.ChecksumLayout,
    source_name: str,
    expected_source_sha256: str | None,
) -> tuple[str, rom_checksums.ChecksumValues]:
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
    return source_digest, source_verification.stored


def _verify_patched_output(
    source: bytes,
    composed: bytes,
    patched: bytes,
    layout: launch_control_layout.Layout,
    checksum_layout: rom_checksums.ChecksumLayout,
) -> tuple[int, int, int]:
    permitted, checksum_offsets = _final_write_offsets(layout, checksum_layout)
    changed = byte_diff.diff_offsets(source, patched)
    outside = changed - permitted
    if outside:
        raise PatchError(f"final image changes undeclared source byte at {min(outside):#x}")
    outside_checksum = byte_diff.diff_offsets(composed, patched) - checksum_offsets
    if outside_checksum:
        raise PatchError(
            f"checksum recalculation changed payload byte at {min(outside_checksum):#x}"
        )
    return len(changed), len(permitted), len(changed & checksum_offsets)


def patch_image(  # noqa: PLR0913
    source: bytes | bytearray,
    *,
    calibration: launch_control.Calibration,
    efficiency: bytes | bytearray | launch_control.EfficiencyTable,
    map_layout: map_layout_model.Layout | None = None,
    rolling_layout: launch_control_layout.Layout | None = None,
    launch_layout: launch_control_layout.Layout | None = None,
    map_payloads: Mapping[str, bytes] | None = None,
    rolling_payloads: Mapping[str, bytes] | None = None,
    launch_payloads: Mapping[str, bytes] | None = None,
    source_name: str = "<memory>",
    expected_source_sha256: str | None = LOCKED_MAP_SWITCHING_SOURCE_SHA256,
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
) -> PatchResult:
    """Return one checksum-valid Launch Control image after strict checks."""
    map_layout = map_layout or map_layout_model.load_layout()
    layout = launch_layout or rolling_layout or launch_control_layout.load_layout()
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    checked_map, blobs = _load_validated_payloads(
        map_layout, layout, map_payloads, launch_payloads or rolling_payloads
    )

    source_bytes = bytes(source)
    source_digest, source_checksums = _validate_source_image(
        source_bytes, checksum_layout, source_name, expected_source_sha256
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

    final_changed_bytes, permitted_write_bytes, checksum_changed_bytes = _verify_patched_output(
        source_bytes, comp.data, patched, layout, checksum_layout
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
        source_checksums=source_checksums,
        output_checksums=output_verification.stored,
        composition_changed_bytes=comp.changed_bytes,
        final_changed_bytes=final_changed_bytes,
        permitted_write_bytes=permitted_write_bytes,
        checksum_changed_bytes=checksum_changed_bytes,
        instruction_count=comp.instruction_count,
        code_entry_count=comp.code_entry_count,
        diagnostic_count=comp.diagnostic_count,
    )
