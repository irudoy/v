"""Checksum-closing Rotational Idle (`RICF` v2) stage helper for the unified ROM builder."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from romcore import rom_checksums

from patches import can_telemetry
from patches import jk08a_checksums as canonical_checksums
from patches.core.layout import read_integer
from patches.core.publish import (
    PatchError,
    final_write_offsets,
    sha256,
    validate_source_image,
    verify_patched_output,
)
from patches.rotational_idle import (
    rotational_idle,
    rotational_idle_assembly,
    rotational_idle_compose,
    rotational_idle_layout,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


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


def _require_complete_telemetry_endpoint(
    source: bytes,
    layout: can_telemetry.Layout,
    payloads: Mapping[str, bytes],
    context: str,
) -> None:
    for unit in layout.assembly_units:
        actual = source[unit.span.start : unit.span.end]
        if actual != payloads[unit.key]:
            raise PatchError(f"{context}: CAN telemetry unit {unit.key} differs")
    for hook in layout.hooks:
        actual = read_integer(source, hook.address, hook.width, layout.byte_order)
        if actual != hook.replacement:
            raise PatchError(f"{context}: CAN telemetry hook {hook.key} differs")
    configuration = source[layout.configuration.start : layout.configuration.end]
    try:
        valid = can_telemetry.Configuration.from_bytes(configuration).is_valid()
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise PatchError(f"{context}: CAN telemetry configuration is invalid")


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


def patch_image(  # noqa: PLR0913
    source: bytes | bytearray,
    *,
    calibration: bytes | bytearray | rotational_idle.Calibration | None = None,
    ri_layout: rotational_idle_layout.Layout | None = None,
    ri_payloads: Mapping[str, bytes] | None = None,
    telemetry_layout: can_telemetry.Layout | None = None,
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
        resolved_telemetry_layout: can_telemetry.Layout | None = None
        resolved_telemetry_payloads: Mapping[str, bytes] | None = None
        if require_telemetry_endpoint:
            resolved_telemetry_layout = telemetry_layout or can_telemetry.load_layout()
            resolved_telemetry_payloads = telemetry_payloads or can_telemetry.load_payloads(
                resolved_telemetry_layout
            )
    except (KeyError, OSError, ValueError) as error:
        raise PatchError(str(error)) from error

    source_bytes, source_digest, source_verification = validate_source_image(
        source, checksum_layout, source_name, expected_source_sha256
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

    permitted, checksum_offsets = final_write_offsets(
        rotational_idle_compose.composition_write_ranges(ri_layout),
        checksum_layout,
        "Rotational Idle",
    )
    final_changed_bytes, permitted_write_bytes, checksum_changed_bytes = verify_patched_output(
        source_bytes,
        composed.data,
        patched,
        write_bounds=(permitted, checksum_offsets),
        feature_label="Rotational Idle",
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
        final_changed_bytes=final_changed_bytes,
        permitted_write_bytes=permitted_write_bytes,
        checksum_changed_bytes=checksum_changed_bytes,
        instruction_count=composed.instruction_count,
        code_entry_count=composed.code_entry_count,
        diagnostic_count=composed.diagnostic_count,
    )


__all__ = ["PatchError", "PatchResult", "patch_image", "sha256"]
