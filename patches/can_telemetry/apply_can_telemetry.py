"""Apply a validated CAN telemetry layout to a complete runtime."""

from __future__ import annotations

import argparse
import hashlib
import sys
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from romcore import rom_checksums  # noqa: E402

from patches import byte_diff  # noqa: E402
from patches import jk08a_checksums as canonical_checksums  # noqa: E402
from patches.can_telemetry import (  # noqa: E402
    can_telemetry,
    can_telemetry_assembly,
    can_telemetry_compose,
    can_telemetry_layout,
)
from patches.launch_control import launch_control, launch_control_assembly, launch_control_layout  # noqa: E402
from patches.map_switching import apply_map_switching as map_runtime  # noqa: E402


class PatchError(ValueError):
    """Raised when a source, configuration, payload, or output is unsafe."""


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


def sha256(data: bytes | bytearray | memoryview) -> str:
    return hashlib.sha256(bytes(data)).hexdigest()


def default_output_path(source: Path | str) -> Path:
    return Path(map_runtime.default_output_path(source, "can-telemetry"))


def _byte_order(value: str) -> Literal["big", "little"]:
    if value == "big":
        return "big"
    if value == "little":
        return "little"
    raise PatchError(f"unsupported byte order {value!r}")


def _read_integer(data: bytes, address: int, width: int, byte_order: str = "big") -> int:
    return int.from_bytes(data[address : address + width], _byte_order(byte_order))


def _require_complete_rolling_endpoint(
    source: bytes,
    layout: launch_control_layout.Layout,
    payloads: Mapping[str, bytes],
    context: str,
) -> None:
    for unit in layout.assembly_units:
        actual = source[unit.span.start : unit.span.end]
        if actual != payloads[unit.key]:
            raise PatchError(f"{context}: Rolling Launch unit {unit.key} differs")
    for hook in layout.hooks:
        actual = _read_integer(source, hook.address, hook.width, layout.byte_order)
        if actual != hook.replacement:
            raise PatchError(f"{context}: Rolling Launch hook {hook.key} differs")
    for item in layout.diagnostics:
        actual = _read_integer(source, item.pointer_address, 4, layout.byte_order)
        if actual != item.target:
            raise PatchError(f"{context}: Rolling Launch DID {item.did:#06x} differs")
    configuration = source[layout.configuration.start : layout.configuration.end]
    try:
        valid = launch_control.Calibration.from_bytes(configuration).is_valid()
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise PatchError(f"{context}: Rolling Launch configuration is invalid")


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
        actual = _read_integer(source, hook.address, hook.width, layout.byte_order)
        if actual != hook.stock:
            raise PatchError(f"{context}: telemetry base hook {hook.key} differs")
    record = source[layout.mailbox_record_address : layout.mailbox_record_address + 4]
    expected_record = layout.mailbox_record_stock.to_bytes(4, _byte_order(layout.byte_order))
    if record != expected_record:
        raise PatchError(f"{context}: telemetry mailbox stock record differs")


def _final_write_offsets(
    layout: can_telemetry_layout.Layout,
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
) -> tuple[set[int], set[int]]:
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    composition = set(
        chain.from_iterable(
            range(item.start, item.end)
            for item in can_telemetry_compose.composition_write_ranges(layout)
        )
    )
    checksum = set(rom_checksums.checksum_byte_offsets(checksum_layout))
    overlap = composition & checksum
    if overlap:
        raise PatchError(f"checksum overlaps telemetry write set at {min(overlap):#x}")
    return composition | checksum, checksum


def _resolve_payload_inputs(
    telemetry_layout: can_telemetry_layout.Layout,
    telemetry_payloads: Mapping[str, bytes | bytearray | memoryview] | None,
    launch_layout: launch_control_layout.Layout | None,
    launch_payloads: Mapping[str, bytes] | None,
    *,
    require_rolling_endpoint: bool,
) -> tuple[dict[str, bytes], launch_control_layout.Layout | None, Mapping[str, bytes] | None]:
    resolved_telemetry = can_telemetry_compose.validated_blobs(
        telemetry_layout,
        telemetry_payloads or can_telemetry_assembly.load_payloads(telemetry_layout),
    )
    if require_rolling_endpoint:
        resolved_launch_layout = launch_layout or launch_control_layout.load_layout()
        resolved_launch_payloads = launch_payloads or launch_control_assembly.load_payloads(
            resolved_launch_layout
        )
        return resolved_telemetry, resolved_launch_layout, resolved_launch_payloads
    if launch_layout is not None or launch_payloads not in (None, {}):
        raise ValueError("disabled Rolling Launch must not supply layout or payloads")
    return resolved_telemetry, None, None


def _validate_source_image(
    source: bytes,
    checksum_layout: rom_checksums.ChecksumLayout,
    source_name: str,
    expected_source_sha256: str | None,
) -> tuple[str, rom_checksums.ChecksumVerification]:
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
    return source_digest, source_verification


def _validate_patched_output(
    source: bytes,
    composed: bytes,
    patched: bytes,
    telemetry_layout: can_telemetry_layout.Layout,
    checksum_layout: rom_checksums.ChecksumLayout,
) -> tuple[int, int, int]:
    permitted, checksum_offsets = _final_write_offsets(telemetry_layout, checksum_layout)
    changed = byte_diff.diff_offsets(source, patched)
    outside = changed - permitted
    if outside:
        raise PatchError(f"telemetry output changes undeclared byte at {min(outside):#x}")
    outside_checksum = byte_diff.diff_offsets(composed, patched) - checksum_offsets
    if outside_checksum:
        raise PatchError(
            f"checksum recalculation changes telemetry byte at {min(outside_checksum):#x}"
        )
    return len(changed), len(permitted), len(changed & checksum_offsets)


def patch_image(  # noqa: PLR0913
    source: bytes | bytearray | memoryview,
    *,
    configuration: can_telemetry.Configuration | bytes | bytearray | memoryview | None = None,
    telemetry_layout: can_telemetry_layout.Layout | None = None,
    telemetry_payloads: Mapping[str, bytes | bytearray | memoryview] | None = None,
    launch_layout: launch_control_layout.Layout | None = None,
    launch_payloads: Mapping[str, bytes] | None = None,
    require_rolling_endpoint: bool = True,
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
                require_rolling_endpoint=require_rolling_endpoint,
            )
        )
    except (OSError, ValueError) as error:
        raise PatchError(str(error)) from error

    source_bytes = bytes(source)
    source_digest, source_verification = _validate_source_image(
        source_bytes, checksum_layout, source_name, expected_source_sha256
    )
    if resolved_launch_layout is not None and resolved_launch_payloads is not None:
        _require_complete_rolling_endpoint(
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

    final_changed, permitted_count, checksum_changed = _validate_patched_output(
        source_bytes,
        composed,
        patched,
        telemetry_layout,
        checksum_layout,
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


def _format_checksums(values: rom_checksums.ChecksumValues) -> str:
    return ",".join(f"{name}={value:#x}" for name, value in values.items())


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="checksum-valid complete Rolling Launch ROM")
    parser.add_argument("--output", type=Path, help="output path beside INPUT")
    parser.add_argument("--enabled", action="store_true")
    parser.add_argument(
        "--can-id", type=lambda value: int(value, 0), default=can_telemetry.MAX_BASE_CAN_ID
    )
    parser.add_argument("--tick-divisor", type=int, default=1)
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="compose and verify without writing a ROM file",
    )
    args = parser.parse_args(argv)
    configuration = can_telemetry.Configuration(
        enabled=args.enabled,
        can_id=args.can_id,
        tick_divisor=args.tick_divisor,
    )
    try:
        source = args.input.read_bytes()
        result = patch_image(
            source,
            configuration=configuration,
            source_name=str(args.input),
        )
    except (OSError, PatchError, ValueError) as error:
        parser.error(str(error))

    print(
        f"status=PASS source={args.input} "
        f"source_sha256={result.source_sha256} "
        f"source_checksums={_format_checksums(result.source_checksums)}"
    )
    print(
        f"enabled={str(configuration.enabled).lower()} "
        f"can_id={configuration.can_id:#05x} "
        f"tick_divisor={configuration.tick_divisor} "
        f"configuration={result.configuration.hex()} "
        f"mailbox_record={result.mailbox_record.hex()}"
    )
    print(
        f"output_sha256={result.output_sha256} "
        f"output_checksums={_format_checksums(result.output_checksums)} "
        f"changed_bytes={result.final_changed_bytes} "
        f"permitted_write_bytes={result.permitted_write_bytes} "
        f"instructions={result.instruction_count} "
        f"entries={result.code_entry_count}"
    )
    if args.verify_only:
        print("no ROM file was written")
        return 0
    try:
        output = args.output or default_output_path(args.input)
        if output.resolve() == args.input.resolve():
            parser.error("input and output paths must differ")
        created = map_runtime.write_output_with_md5(output, result.data)
    except (OSError, map_runtime.PatchError) as error:
        parser.error(str(error))
    print(f"output={output} status={'created' if created else 'already_exact'}")
    print(f"sidecar={output.name}.md5 hardware_status=UNTESTED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
