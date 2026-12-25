"""Checksum-closing CAN Telemetry v3 stage helper for the unified ROM builder."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from romcore import rom_checksums

from patches import jk08a_checksums as canonical_checksums
from patches import launch_control
from patches.can_telemetry import (
    can_telemetry,
    can_telemetry_assembly,
    can_telemetry_compose,
    can_telemetry_layout,
)
from patches.core.layout import read_integer
from patches.core.publish import (
    PatchError,
    final_write_offsets,
    sha256,
    validate_source_image,
    verify_patched_output,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True)
class PatchResult:
    data: bytes
    configuration: bytes
    mailbox_record: bytes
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


def _require_complete_launch_endpoint(
    source: bytes,
    layout: launch_control.Layout,
    payloads: Mapping[str, bytes],
    context: str,
) -> None:
    for unit in layout.assembly_units:
        actual = source[unit.span.start : unit.span.end]
        if actual != payloads[unit.key]:
            raise PatchError(f"{context}: Launch Control unit {unit.key} differs")
    for hook in layout.hooks:
        actual = read_integer(source, hook.address, hook.width, layout.byte_order)
        if actual != hook.replacement:
            raise PatchError(f"{context}: Launch Control hook {hook.key} differs")
    for item in layout.diagnostics:
        actual = read_integer(source, item.pointer_address, 4, layout.byte_order)
        if actual != item.target:
            raise PatchError(f"{context}: Launch Control DID {item.did:#06x} differs")
    configuration = source[layout.configuration.start : layout.configuration.end]
    try:
        valid = launch_control.Calibration.from_bytes(configuration).is_valid()
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise PatchError(f"{context}: Launch Control configuration is invalid")


def _require_telemetry_base(
    source: bytes,
    layout: can_telemetry_layout.Layout,
    context: str,
) -> None:
    for unit in layout.assembly_units:
        if source[unit.span.start : unit.span.end] != bytes([0xFF]) * unit.span.size:
            raise PatchError(f"{context}: telemetry unit {unit.key} is occupied")
    if (
        source[layout.configuration.start : layout.configuration.end]
        != bytes([0xFF]) * layout.configuration.size
    ):
        raise PatchError(f"{context}: telemetry configuration is occupied")
    if (
        source[layout.reserved_rom.start : layout.reserved_rom.end]
        != bytes([0xFF]) * layout.reserved_rom.size
    ):
        raise PatchError(f"{context}: telemetry future ROM reserve is occupied")
    for hook in layout.hooks:
        actual = read_integer(source, hook.address, hook.width, layout.byte_order)
        if actual != hook.stock:
            raise PatchError(f"{context}: telemetry base hook {hook.key} differs")
    record = source[layout.mailbox_record_address : layout.mailbox_record_address + 4]
    expected_record = layout.mailbox_record_stock.to_bytes(4, "big")
    if record != expected_record:
        raise PatchError(f"{context}: telemetry mailbox stock record differs")


def _final_write_offsets(
    layout: can_telemetry_layout.Layout,
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
) -> tuple[set[int], set[int]]:
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    return final_write_offsets(
        can_telemetry_compose.composition_write_ranges(layout),
        checksum_layout,
        "telemetry",
    )


def _resolve_payload_inputs(
    telemetry_layout: can_telemetry_layout.Layout,
    telemetry_payloads: Mapping[str, bytes | bytearray | memoryview] | None,
    launch_layout: launch_control.Layout | None,
    launch_payloads: Mapping[str, bytes] | None,
    *,
    require_launch_endpoint: bool,
) -> tuple[dict[str, bytes], launch_control.Layout | None, Mapping[str, bytes] | None]:
    resolved_telemetry = can_telemetry_compose.validated_blobs(
        telemetry_layout,
        telemetry_payloads or can_telemetry_assembly.load_payloads(telemetry_layout),
    )
    if require_launch_endpoint:
        resolved_launch_layout = launch_layout or launch_control.load_layout()
        resolved_launch_payloads = launch_payloads or launch_control.load_payloads(
            resolved_launch_layout
        )
        return resolved_telemetry, resolved_launch_layout, resolved_launch_payloads
    if launch_layout is not None or launch_payloads not in (None, {}):
        raise ValueError("disabled Launch Control must not supply layout or payloads")
    return resolved_telemetry, None, None


def patch_image(  # noqa: PLR0913
    source: bytes | bytearray | memoryview,
    *,
    configuration: can_telemetry.Configuration | bytes | bytearray | memoryview | None = None,
    telemetry_layout: can_telemetry_layout.Layout | None = None,
    telemetry_payloads: Mapping[str, bytes | bytearray | memoryview] | None = None,
    launch_layout: launch_control.Layout | None = None,
    launch_payloads: Mapping[str, bytes] | None = None,
    require_launch_endpoint: bool = True,
    source_name: str = "<memory>",
    expected_source_sha256: str | None = None,
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
) -> PatchResult:
    telemetry_layout = telemetry_layout or can_telemetry_layout.load_layout()
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    try:
        resolved_telemetry, resolved_launch_layout, resolved_launch_payloads = (
            _resolve_payload_inputs(
                telemetry_layout,
                telemetry_payloads,
                launch_layout,
                launch_payloads,
                require_launch_endpoint=require_launch_endpoint,
            )
        )
    except (OSError, ValueError) as error:
        raise PatchError(str(error)) from error

    source_bytes, source_digest, source_verification = validate_source_image(
        source, checksum_layout, source_name, expected_source_sha256
    )
    if resolved_launch_layout is not None and resolved_launch_payloads is not None:
        _require_complete_launch_endpoint(
            source_bytes, resolved_launch_layout, resolved_launch_payloads, source_name
        )
    _require_telemetry_base(source_bytes, telemetry_layout, source_name)

    try:
        model, configuration_bytes = can_telemetry_compose.validated_configuration(
            configuration, layout=telemetry_layout, base=source_bytes
        )
        mailbox_record = model.mailbox_record()
        composed = can_telemetry_compose.build_expected(
            telemetry_layout,
            source_bytes,
            resolved_telemetry,
            configuration_bytes,
            mailbox_record,
        )
        composition_changed, _, instruction_count, entries = (
            can_telemetry_compose.validate_composed(
                telemetry_layout,
                source_bytes,
                composed,
                can_telemetry_compose.ExpectedComposition(
                    blobs=resolved_telemetry,
                    configuration=configuration_bytes,
                    mailbox_record=mailbox_record,
                ),
            )
        )
        patched = bytes(rom_checksums.recalculate(composed, checksum_layout))
        output_verification = rom_checksums.require_valid(
            patched, checksum_layout, "CAN telemetry output"
        )
    except (rom_checksums.ChecksumError, ValueError) as error:
        raise PatchError(str(error)) from error

    permitted, checksum_offsets = _final_write_offsets(telemetry_layout, checksum_layout)
    final_changed, permitted_count, checksum_changed = verify_patched_output(
        source_bytes,
        composed,
        patched,
        write_bounds=(permitted, checksum_offsets),
        feature_label="telemetry",
    )
    if (
        patched[telemetry_layout.configuration.start : telemetry_layout.configuration.end]
        != configuration_bytes
    ):
        raise PatchError("final telemetry configuration differs")
    start = telemetry_layout.mailbox_record_address
    if patched[start : start + 4] != mailbox_record:
        raise PatchError("final telemetry mailbox record differs")

    return PatchResult(
        data=patched,
        configuration=configuration_bytes,
        mailbox_record=mailbox_record,
        source_sha256=source_digest,
        output_sha256=sha256(patched),
        source_checksums=source_verification.stored,
        output_checksums=output_verification.stored,
        composition_changed_bytes=composition_changed,
        final_changed_bytes=final_changed,
        permitted_write_bytes=permitted_count,
        checksum_changed_bytes=checksum_changed,
        instruction_count=instruction_count,
        code_entry_count=entries,
    )


__all__ = ["PatchError", "PatchResult", "_final_write_offsets", "patch_image", "sha256"]
