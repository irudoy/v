"""Apply a validated Rotational Idle layout to a complete CAN telemetry ROM."""

from __future__ import annotations

import hashlib
import sys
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
from patches.can_telemetry import can_telemetry, can_telemetry_assembly, can_telemetry_layout  # noqa: E402
from patches.rotational_idle import (  # noqa: E402
    rotational_idle,
    rotational_idle_assembly,
    rotational_idle_compose,
    rotational_idle_layout,
)


class PatchError(ValueError):
    """Raised when a source, calibration, payload, or output is unsafe."""


@dataclass(frozen=True)
class PatchResult:
    data: bytes
    configuration: bytes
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


def sha256(data: bytes | bytearray) -> str:
    return hashlib.sha256(bytes(data)).hexdigest()


def _read_integer(data: bytes, address: int, width: int, byte_order: str = "big") -> int:
    if byte_order not in ("big", "little"):
        raise PatchError(f"unsupported byte order {byte_order!r}")
    order: Literal["big", "little"] = "big" if byte_order == "big" else "little"
    return int.from_bytes(data[address : address + width], order)


def _require_complete_telemetry_endpoint(
    source: bytes,
    layout: can_telemetry_layout.Layout,
    payloads: Mapping[str, bytes],
    context: str,
) -> None:
    for unit in layout.assembly_units:
        actual = source[unit.span.start : unit.span.end]
        if actual != payloads[unit.key]:
            raise PatchError(f"{context}: CAN telemetry unit {unit.key} differs")
    for hook in layout.hooks:
        actual = _read_integer(source, hook.address, hook.width, layout.byte_order)
        if actual != hook.replacement:
            raise PatchError(f"{context}: CAN telemetry hook {hook.key} differs")
    configuration = source[layout.configuration.start : layout.configuration.end]
    try:
        valid = can_telemetry.Configuration.from_bytes(configuration).is_valid()
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise PatchError(f"{context}: CAN telemetry configuration is invalid")


def _final_write_offsets(
    layout: rotational_idle_layout.Layout,
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
) -> tuple[set[int], set[int]]:
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    composition = set(
        chain.from_iterable(
            range(item.start, item.end)
            for item in rotational_idle_compose.composition_write_ranges(layout)
        )
    )
    checksum = set(rom_checksums.checksum_byte_offsets(checksum_layout))
    overlap = composition & checksum
    if overlap:
        raise PatchError(f"checksum overlaps Rotational Idle write set at {min(overlap):#x}")
    return composition | checksum, checksum


def _load_ri_payloads(
    ri_layout: rotational_idle_layout.Layout,
    ri_payloads: Mapping[str, bytes] | None,
) -> dict[str, bytes]:
    if ri_payloads is None:
        return rotational_idle_assembly.load_payloads(ri_layout)
    return {
        unit.key: rotational_idle_layout.validate_assembled_blob(unit, ri_payloads[unit.key])
        for unit in ri_layout.assembly_units
    }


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
    composed: rotational_idle_compose.Composition,
    patched: bytes,
    ri_layout: rotational_idle_layout.Layout,
    checksum_layout: rom_checksums.ChecksumLayout,
) -> tuple[int, int, int]:
    permitted, checksum_offsets = _final_write_offsets(ri_layout, checksum_layout)
    changed = byte_diff.diff_offsets(source, patched)
    outside = changed - permitted
    if outside:
        raise PatchError(f"Rotational Idle output changes undeclared byte at {min(outside):#x}")
    outside_checksum = byte_diff.diff_offsets(composed.data, patched) - checksum_offsets
    if outside_checksum:
        raise PatchError(
            f"checksum recalculation changes Rotational Idle byte at {min(outside_checksum):#x}"
        )
    if (
        patched[ri_layout.configuration.start : ri_layout.configuration.end]
        != composed.configuration
    ):
        raise PatchError("final Rotational Idle configuration differs")
    return len(changed), len(permitted), len(changed & checksum_offsets)


def patch_image(  # noqa: PLR0913
    source: bytes | bytearray,
    *,
    calibration: bytes | bytearray | rotational_idle.Calibration | None = None,
    ri_layout: rotational_idle_layout.Layout | None = None,
    ri_payloads: Mapping[str, bytes] | None = None,
    telemetry_layout: can_telemetry_layout.Layout | None = None,
    telemetry_payloads: Mapping[str, bytes] | None = None,
    require_telemetry_endpoint: bool = True,
    source_name: str = "<memory>",
    expected_source_sha256: str | None = None,
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
) -> PatchResult:
    ri_layout = ri_layout or rotational_idle_layout.load_layout()
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    try:
        checked_ri_payloads = _load_ri_payloads(ri_layout, ri_payloads)
        resolved_telemetry_layout: can_telemetry_layout.Layout | None = None
        resolved_telemetry_payloads: Mapping[str, bytes] | None = None
        if require_telemetry_endpoint:
            resolved_telemetry_layout = telemetry_layout or can_telemetry_layout.load_layout()
            resolved_telemetry_payloads = (
                telemetry_payloads
                or can_telemetry_assembly.load_payloads(resolved_telemetry_layout)
            )
    except (KeyError, OSError, ValueError) as error:
        raise PatchError(str(error)) from error

    source_bytes = bytes(source)
    source_digest, source_checksums = _validate_source_image(
        source_bytes, checksum_layout, source_name, expected_source_sha256
    )

    if resolved_telemetry_layout is not None and resolved_telemetry_payloads is not None:
        _require_complete_telemetry_endpoint(
            source_bytes, resolved_telemetry_layout, resolved_telemetry_payloads, source_name
        )

    try:
        composed = rotational_idle_compose.compose(
            base=source_bytes,
            layout=ri_layout,
            blobs=checked_ri_payloads,
            configuration=(rotational_idle.Calibration() if calibration is None else calibration),
        )
        patched = bytes(rom_checksums.recalculate(composed.data, checksum_layout))
        output_verification = rom_checksums.require_valid(
            patched, checksum_layout, "Rotational Idle output"
        )
    except (rom_checksums.ChecksumError, ValueError) as error:
        raise PatchError(str(error)) from error

    final_changed_bytes, permitted_write_bytes, checksum_changed_bytes = _verify_patched_output(
        source_bytes, composed, patched, ri_layout, checksum_layout
    )

    return PatchResult(
        data=patched,
        configuration=composed.configuration,
        source_sha256=source_digest,
        output_sha256=sha256(patched),
        source_checksums=source_checksums,
        output_checksums=output_verification.stored,
        composition_changed_bytes=composed.changed_bytes,
        final_changed_bytes=final_changed_bytes,
        permitted_write_bytes=permitted_write_bytes,
        checksum_changed_bytes=checksum_changed_bytes,
        instruction_count=composed.instruction_count,
        code_entry_count=composed.code_entry_count,
        diagnostic_count=composed.diagnostic_count,
    )
