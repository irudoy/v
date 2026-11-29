#!/usr/bin/env python3
"""Apply a validated Rotational Idle layout to a complete CAN telemetry ROM."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from itertools import chain
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import can_telemetry
from patches import can_telemetry_assembly
from patches import can_telemetry_layout
from patches import jk08a_checksums as canonical_checksums
from patches import rom_checksums
from patches import rotational_idle
from patches import rotational_idle_assembly
from patches import rotational_idle_compose
from patches import rotational_idle_layout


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


def sha256(data):
    return hashlib.sha256(bytes(data)).hexdigest()


def _read_integer(data, address, width, byte_order="big"):
    return int.from_bytes(data[address : address + width], byte_order)


def _require_complete_telemetry_endpoint(source, layout, payloads, context):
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


def _final_write_offsets(layout, checksum_layout=None):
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
        raise PatchError(
            f"checksum overlaps Rotational Idle write set at {min(overlap):#x}"
        )
    return composition | checksum, checksum


def patch_image(
    source,
    *,
    calibration=None,
    ri_layout=None,
    ri_payloads=None,
    telemetry_layout=None,
    telemetry_payloads=None,
    require_telemetry_endpoint=True,
    source_name="<memory>",
    expected_source_sha256=None,
    checksum_layout=None,
):
    ri_layout = ri_layout or rotational_idle_layout.load_layout()
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    try:
        if ri_payloads is None:
            ri_payloads = rotational_idle_assembly.load_payloads(ri_layout)
        else:
            ri_payloads = {
                unit.key: rotational_idle_layout.validate_assembled_blob(
                    unit, ri_payloads[unit.key]
                )
                for unit in ri_layout.assembly_units
            }
        if require_telemetry_endpoint:
            telemetry_layout = telemetry_layout or can_telemetry_layout.load_layout()
            telemetry_payloads = (
                telemetry_payloads
                or can_telemetry_assembly.load_payloads(telemetry_layout)
            )
    except (KeyError, OSError, ValueError) as error:
        raise PatchError(str(error)) from error

    source = bytes(source)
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

    if require_telemetry_endpoint:
        _require_complete_telemetry_endpoint(
            source, telemetry_layout, telemetry_payloads, source_name
        )

    try:
        composed = rotational_idle_compose.compose(
            base=source,
            layout=ri_layout,
            blobs=ri_payloads,
            configuration=(
                rotational_idle.Calibration() if calibration is None else calibration
            ),
        )
        patched = bytes(rom_checksums.recalculate(composed.data, checksum_layout))
        output_verification = rom_checksums.require_valid(
            patched, checksum_layout, "Rotational Idle output"
        )
    except (rom_checksums.ChecksumError, ValueError) as error:
        raise PatchError(str(error)) from error

    permitted, checksum_offsets = _final_write_offsets(ri_layout, checksum_layout)
    changed = {
        index
        for index, (before, after) in enumerate(zip(source, patched))
        if before != after
    }
    outside = changed - permitted
    if outside:
        raise PatchError(
            f"Rotational Idle output changes undeclared byte at {min(outside):#x}"
        )
    for index, (before, after) in enumerate(zip(composed.data, patched)):
        if before != after and index not in checksum_offsets:
            raise PatchError(
                f"checksum recalculation changes Rotational Idle byte at {index:#x}"
            )
    if (
        patched[ri_layout.configuration.start : ri_layout.configuration.end]
        != composed.configuration
    ):
        raise PatchError("final Rotational Idle configuration differs")

    return PatchResult(
        data=patched,
        configuration=composed.configuration,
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
        diagnostic_count=composed.diagnostic_count,
    )
