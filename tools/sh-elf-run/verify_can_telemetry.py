"""Verify exact JK08A CAN telemetry instructions with GNU SH-2E tools."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

TOOL_DIR = Path(__file__).resolve().parent
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))

ROOT = TOOL_DIR.parents[1]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import verify_launch_control as launch_verifier  # noqa: E402
import verify_map_switching as base_verifier  # noqa: E402
from _verify_can_telemetry_coverage import (  # noqa: E402
    CAN_COVERAGE_UNITS,
    CAPTURE_MEASURED_REGIONS,
    COMPLETION_MEASURED_REGIONS,
    EVALUATOR_STAGE_ADDRESS,
    EVALUATOR_STUB_CODE,
    VerificationError,
    _bounded_capture_callers,
    _in_measured_region,
    _measured_regions,
    _measured_statements,
    _verify_emitted_wire_roundtrip,
    knock_evaluator_stub,
    require_no_hcan_mailbox_movl,
    require_wrapper_coverage,
    require_wrapper_instruction_bytes,
)
from elf_storage_layout import ELFStorageError, require_separate_storage  # noqa: E402

from patches.can_telemetry import (  # noqa: E402
    can_telemetry_assembly,
    can_telemetry_compose,
    can_telemetry_layout,
    can_telemetry_locks,
    can_telemetry_profile,
)
from patches.launch_control import launch_control_assembly, launch_control_layout  # noqa: E402
from patches.map_switching import map_switching_assembly, map_switching_layout  # noqa: E402

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Callable, Mapping, Sequence

__all__ = [
    "CAN_COVERAGE_UNITS",
    "CAPTURE_MEASURED_REGIONS",
    "COMPLETION_MEASURED_REGIONS",
    "EVALUATOR_STAGE_ADDRESS",
    "EVALUATOR_STUB_CODE",
    "HARNESS_CONFIGURATION",
    "HARNESS_INCLUDE_DIR",
    "HARNESS_ISR_RETURNS",
    "HARNESS_SOURCE",
    "RETURN_ONE_STUB",
    "RETURN_STUB",
    "TRAPA_VECTOR_ADDRESS",
    "VerificationError",
    "_bounded_capture_callers",
    "_in_measured_region",
    "_measured_regions",
    "_measured_statements",
    "assemble_all_units",
    "base_verifier",
    "build_and_run_dynamic_harness",
    "build_dynamic_fixture",
    "build_rom_object",
    "dynamic_marker_pattern",
    "install_stock_return_stubs",
    "knock_evaluator_stub",
    "launch_verifier",
    "main",
    "marker_cases",
    "relocate_telemetry_ram_literals",
    "require_composition",
    "require_harness_configuration",
    "require_no_hcan_mailbox_movl",
    "require_wrapper_coverage",
    "require_wrapper_instruction_bytes",
    "verify",
]

HARNESS_ISR_RETURNS = 5
HARNESS_SOURCE = TOOL_DIR / "can_telemetry_harness.c"
HARNESS_INCLUDE_DIR = ROOT / "patches" / "can_telemetry"
# The harness takes its configuration fixture from the generated identity
# header, whose freshness the profile generator checks.
HARNESS_CONFIGURATION = (
    f'#include "{can_telemetry_profile.DEFAULT_IDENTITY.name}"',
    "static const uint8_t configuration[16] = TELEMETRY_CONFIGURATION;",
)
RETURN_STUB = bytes.fromhex("000b0009")
RETURN_ONE_STUB = bytes.fromhex("e001000b0009")
TRAPA_VECTOR_ADDRESS = 0x00000100


@dataclass(frozen=True)
class _NegativeBypassContext:
    build_dir: Path
    source: str
    positive_source: Path
    command: list[str | Path]
    semantic_marker: str
    fixture: bytes
    layout: can_telemetry_layout.Layout
    parsed_by_unit: Mapping[str, map_switching_assembly.ParsedSource]


def assemble_all_units(
    layout: can_telemetry_layout.Layout,
    parsed_by_unit: Mapping[str, map_switching_assembly.ParsedSource],
    build_dir: Path,
    *,
    verbose: bool = False,
) -> dict[str, bytes]:
    """GNU-assemble every telemetry unit and require tracked identity."""
    tracked = can_telemetry_assembly.load_payloads(layout)
    assembled: dict[str, bytes] = {}
    for unit in layout.assembly_units:
        blob = base_verifier.assemble_unit(unit, parsed_by_unit[unit.key], build_dir)
        digest = hashlib.sha256(blob).hexdigest()
        if blob != tracked[unit.key]:
            first = next(
                index
                for index, pair in enumerate(zip(blob, tracked[unit.key], strict=True))
                if pair[0] != pair[1]
            )
            raise VerificationError(
                f"{unit.key}: GNU output differs from tracked payload at "
                f"ROM address {unit.span.start + first:#x}"
            )
        if digest != unit.expected_sha256:
            raise VerificationError(
                f"{unit.key}: GNU SHA-256 is {digest}, expected {unit.expected_sha256}"
            )
        if verbose:
            print(f"GNU_ASSEMBLY can_telemetry_unit={unit.key} bytes={len(blob)} sha256={digest}")
        assembled[unit.key] = blob
    return assembled


def dynamic_marker_pattern(
    layout: can_telemetry_layout.Layout,
    manifest: can_telemetry_profile.Manifest | None = None,
) -> str:
    """Return the semantic marker of the harness."""
    manifest = manifest or can_telemetry_profile.load_manifest()
    return (
        r"^VQ_SH_ELF_CAN_TELEMETRY status=PASS cases=[1-9][0-9]* "
        f"entries={len(layout.code_regions)} frames={len(manifest.frames)} "
        f"fields={len(manifest.fields)} isr_rte={HARNESS_ISR_RETURNS}$"
    )


def require_composition(
    layout: can_telemetry_layout.Layout,
    blobs: Mapping[str, bytes],
) -> can_telemetry_compose.Composition:
    """Compose the default image and require the values that the layout locks.

    The composition SHA-256, the instruction count and the code entries come
    from the layout. The changed and permitted write bytes follow from the
    composition and are reported, not locked.
    """
    if layout.expected_composition_sha256 == can_telemetry_locks.ZERO_SHA256:
        raise VerificationError("CAN telemetry layout does not lock its composition")
    result = can_telemetry_compose.compose(layout=layout, blobs=blobs)
    actual = (
        result.sha256,
        result.instruction_count,
        result.code_entry_count,
    )
    expected = (
        layout.expected_composition_sha256,
        layout.assembled_instruction_count,
        len(layout.code_regions),
    )
    if actual != expected:
        raise VerificationError(
            f"CAN telemetry composition differs: actual={actual} expected={expected}"
        )
    return result


def install_stock_return_stubs(
    fixture: bytearray,
    layout: can_telemetry_layout.Layout,
) -> int:
    """Stub only the five external stock callees reached by this gate."""
    hooks = layout.hook_by_key
    targets = {
        hooks["coherent_snapshot_call"].stock,
        hooks["knock_interval_latch"].stock,
        hooks["hcan1_primary_init"].stock,
        0x000C6B68,
    }
    expected = {0x00020DFE, 0x000493E8, 0x000C338A, 0x000C6B68}
    if targets != expected:
        raise VerificationError(f"CAN telemetry stock stub targets differ: {sorted(targets)}")
    for address in targets:
        stub = RETURN_ONE_STUB if address == 0x000C338A else RETURN_STUB
        fixture[address : address + len(stub)] = stub
    evaluator = hooks["knock_margin_latch"].stock
    if evaluator != 0x0004A238 or evaluator in targets:
        raise VerificationError(f"knock evaluator stub target differs: {evaluator:#x}")
    stub = knock_evaluator_stub(evaluator)
    fixture[evaluator : evaluator + len(stub)] = stub
    return len(targets) + 1


def relocate_telemetry_ram_literals(
    fixture: bytearray,
    parsed_by_unit: Mapping[str, map_switching_assembly.ParsedSource],
) -> int:
    """Relocate validated single and generated multi-value RAM literals."""
    relocated = 0
    for parsed in parsed_by_unit.values():
        for statement in parsed.statements:
            if statement.kind != "long":
                continue
            values = [int(item.strip().replace("_", ""), 0) for item in statement.text.split(",")]
            if statement.size != len(values) * 4:
                raise VerificationError(f"literal width differs at {statement.address:#x}")
            for index, value in enumerate(values):
                if value < base_verifier.HIGH_RAM_BASE:
                    continue
                address = statement.address + index * 4
                encoded = value.to_bytes(4, "big")
                if fixture[address : address + 4] != encoded:
                    raise VerificationError(f"RAM literal differs at {address:#x}")
                fixture[address : address + 4] = base_verifier.alias_high_ram(value).to_bytes(
                    4, "big"
                )
                relocated += 1
    return relocated


def build_dynamic_fixture(
    composition: can_telemetry_compose.Composition,
    base_layout: map_switching_layout.Layout,
    launch_layout: launch_control_layout.Layout,
    telemetry_layout: can_telemetry_layout.Layout,
    telemetry_parsed: Mapping[str, map_switching_assembly.ParsedSource],
) -> tuple[bytes, int, int, int, int, int]:
    """Apply documented simulator-only relocations and stock stubs."""
    fixture = bytearray(composition.data)
    base_parsed = map_switching_assembly.validate_assembly_sources(base_layout)
    launch_parsed = launch_control_assembly.validate_assembly_sources(launch_layout)
    base_relocated = base_verifier.relocate_assembly_ram_literals(fixture, base_parsed)
    launch_relocated = base_verifier.relocate_assembly_ram_literals(fixture, launch_parsed)
    telemetry_relocated = relocate_telemetry_ram_literals(fixture, telemetry_parsed)
    differentiated = base_verifier.differentiate_map_copies(fixture, base_layout)
    lower_stubs = launch_verifier.install_stock_return_stubs(fixture, base_layout, launch_layout)
    telemetry_stubs = install_stock_return_stubs(fixture, telemetry_layout)
    fixture[TRAPA_VECTOR_ADDRESS : TRAPA_VECTOR_ADDRESS + 4] = telemetry_layout.code_region_by_key[
        "sle1_isr"
    ].entry.to_bytes(4, "big")
    return (
        bytes(fixture),
        base_relocated,
        launch_relocated,
        telemetry_relocated,
        differentiated,
        lower_stubs + telemetry_stubs,
    )


def build_rom_object(fixture: bytes, build_dir: Path) -> Path:
    fixture_path = build_dir / "can-telemetry.sim-fixture"
    object_path = build_dir / "can-telemetry-rom.o"
    fixture_path.write_bytes(fixture)
    base_verifier.run_command(
        [
            base_verifier.OBJCOPY,
            "-I",
            "binary",
            "-O",
            "elf32-sh",
            "-B",
            "sh",
            "--rename-section",
            ".data=.rom,alloc,load,code,data,contents",
            fixture_path,
            object_path,
        ]
    )
    return object_path


def _build_negative_omissions(
    fixture: bytes,
    layout: can_telemetry_layout.Layout,
    parsed_by_unit: Mapping[str, map_switching_assembly.ParsedSource],
) -> tuple[tuple[str, tuple[tuple[str, str], ...], str, str], ...]:
    main_call = "(void)invoke_r4(MAIN_WRAPPER, 0U);"
    capture = parsed_by_unit["capture"]
    config_entry = capture.labels["telemetry_config_valid"]
    magic = next(
        row
        for row in capture.statements
        if row.kind == "instruction"
        and row.address >= config_entry
        and map_switching_assembly._mnemonic(row) == "bf"  # noqa: SLF001
    )
    target = map_switching_assembly._validate_direct_branch_encoding(  # noqa: SLF001
        capture, magic, int.from_bytes(fixture[magic.address : magic.address + 2], "big")
    )
    zero = next(
        row
        for row in _measured_statements("capture", capture, layout)
        if row.kind == "instruction"
        and row.text == "bt telemetry_margin_return"
        and capture.statement_by_address[row.address - 2].text == "tst r4,r4"
    )
    zero_target = map_switching_assembly._validate_direct_branch_encoding(  # noqa: SLF001
        capture, zero, int.from_bytes(fixture[zero.address : zero.address + 2], "big")
    )
    evaluator = layout.hook_by_key["knock_margin_latch"].stock
    request_entry = layout.code_region_by_key["request_frame"].entry
    measured_completion = _measured_statements("completion", parsed_by_unit["completion"], layout)
    abort_edge = next(
        row
        for row in measured_completion
        if row.kind == "instruction" and row.text == "bt telemetry_isr_restore"
    )
    request_copy = (
        "{{\n        size_t index;\n        for (index = 0; index < 8; ++index)\n"
        "            ram_pointer(MAILBOX_DATA)[index] = "
        "ram_pointer({bank})[{offset} + index];\n    }}"
    )
    config_magic_replacement = (
        "    switch (mutation) {\n    case CONFIG_MAGIC:\n"
        "        config[2] = (uint8_t)(TELEMETRY_PROTOCOL_VERSION + 1U);"
    )
    margin_zero_replacement = (
        f"(void)invoke_r4((selector == 0 && primary == 0 && channel == 0) ? "
        f"{evaluator:#010x}U : KNOCK_MARGIN_WRAPPER, 0U);"
    )
    return (
        (
            "main",
            ((main_call, "(void)invoke_r4(CONTROL_POLL, 0U);\n    (void)invoke_r4(CAPTURE, 0U);"),),
            f"uncovered CAN wrapper entry {layout.code_region_by_key['main_wrapper'].entry:#010x}",
            "VQ_SH_ELF_CAN_WRAPPER_COVERAGE_NEGATIVE",
        ),
        (
            "config-magic",
            (
                (
                    "    switch (mutation) {\n    case CONFIG_MAGIC:\n        config[0] ^= 0x01U;",
                    config_magic_replacement,
                ),
            ),
            f"uncovered CAN wrapper outcome {magic.address:#010x}->{target:#010x}",
            "VQ_SH_ELF_CAN_CONTROL_COVERAGE_NEGATIVE",
        ),
        (
            "margin-zero",
            (("(void)invoke_r4(KNOCK_MARGIN_WRAPPER, 0U);", margin_zero_replacement),),
            f"uncovered CAN wrapper outcome {zero.address:#010x}->{zero_target:#010x}",
            "VQ_SH_ELF_CAN_MARGIN_COVERAGE_NEGATIVE",
        ),
        (
            "request-frame",
            (
                (
                    (
                        "(void)invoke_r4(REQUEST_FRAME, 0U);\n    {\n"
                        "        static const uint8_t expected_a"
                    ),
                    request_copy.format(bank="BANK_A", offset=2)
                    + "\n    {\n        static const uint8_t expected_a",
                ),
                (
                    (
                        "(void)invoke_r4(REQUEST_FRAME, 0U);\n    {\n"
                        "        static const uint8_t expected_b"
                    ),
                    request_copy.format(bank="BANK_B", offset=12)
                    + "\n    {\n        static const uint8_t expected_b",
                ),
            ),
            f"uncovered CAN request invoke return {request_entry:#010x}",
            "VQ_SH_ELF_CAN_REQUEST_COVERAGE_NEGATIVE",
        ),
        (
            "isr-abort",
            (
                (
                    'if (!run_isr_case("isr-stock-abort", 0U, MAILBOX28_MASK, 0xffU))',
                    'if (!run_isr_case("isr-stock-abort", 0U, 0U, 0x01U))',
                ),
            ),
            (
                f"uncovered CAN wrapper outcome "
                f"{abort_edge.address:#010x}->{abort_edge.address + 2:#010x}"
            ),
            "VQ_SH_ELF_CAN_ISR_COVERAGE_NEGATIVE",
        ),
    )


def _run_negative_bypasses(
    ctx: _NegativeBypassContext,
    execute: Callable[
        [Path],
        tuple[subprocess.CompletedProcess[str], list[tuple[int, int, int]], dict[int, int]],
    ],
) -> tuple[list[tuple[Path, str]], list[str]]:
    omissions = _build_negative_omissions(ctx.fixture, ctx.layout, ctx.parsed_by_unit)
    negative_sources: list[tuple[Path, str]] = []
    negative_markers: list[str] = []
    for name, edits, reason, prefix in omissions:
        negative_text = ctx.source
        for call, replacement in edits:
            if negative_text.count(call) != 1:
                raise VerificationError(f"CAN negative lacks its unique {name} invocation")
            negative_text = negative_text.replace(call, replacement)
        negative_source = ctx.build_dir / f"can-telemetry-bypass-{name}.c"
        negative_source.write_text(negative_text, encoding="utf-8")
        negative_sources.append((negative_source, negative_text))
        negative_elf = ctx.build_dir / f"can-telemetry-bypass-{name}.elf"
        negative_command = list(ctx.command)
        negative_command[negative_command.index("-o") + 1] = negative_elf
        negative_command[negative_command.index(ctx.positive_source)] = negative_source
        base_verifier.run_command(negative_command, timeout=120)
        require_separate_storage(negative_elf, ((base_verifier.TEST_RAM_BASE, 65536),))
        negative, records, invoke_words = execute(negative_elf)
        if ctx.semantic_marker not in negative.stdout:
            raise VerificationError(f"CAN {name} bypass does not preserve the semantic output")
        try:
            require_wrapper_coverage(
                records, ctx.fixture, ctx.layout, ctx.parsed_by_unit, invoke_words
            )
        except VerificationError as error:
            if str(error) != reason:
                raise VerificationError(
                    f"CAN bypass fails outside its obligation: {error}"
                ) from error
        else:
            raise VerificationError(f"CAN coverage accepts the {name} bypass")
        negative_markers.append(f"{prefix} status=PASS {reason}")
    return negative_sources, negative_markers


def build_and_run_dynamic_harness(
    fixture: bytes,
    build_dir: Path,
    *,
    layout: can_telemetry_layout.Layout,
    parsed_by_unit: Mapping[str, map_switching_assembly.ParsedSource],
    composed_image: bytes,
) -> str:
    require_no_hcan_mailbox_movl(parsed_by_unit)
    require_wrapper_instruction_bytes(fixture, composed_image, parsed_by_unit, layout)
    rom_object = build_rom_object(fixture, build_dir)
    invoke_object = build_dir / "can-telemetry-invoke.o"
    exception_object = build_dir / "can-telemetry-exception.o"
    harness_elf = build_dir / "can-telemetry-harness.elf"
    source = HARNESS_SOURCE.read_text(encoding="utf-8")
    positive_source = build_dir / "can-telemetry-positive.c"
    positive_source.write_text(source, encoding="utf-8")
    base_verifier.run_command(
        [
            base_verifier.AS,
            "--big",
            "--isa=sh2e",
            "--fatal-warnings",
            "-o",
            invoke_object,
            TOOL_DIR / "invoke.s",
        ]
    )
    base_verifier.run_command(
        [
            base_verifier.AS,
            "--big",
            "--isa=sh2e",
            "--fatal-warnings",
            "-o",
            exception_object,
            TOOL_DIR / "invoke_exception.s",
        ]
    )
    command: list[str | Path] = [
        base_verifier.GCC,
        "-m2e",
        "-mb",
        "-std=c11",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-DVERIFY_7MFK_CAN_CONTROL",
        "-DVERIFY_7MFK_CAN_MARGIN",
        "-I",
        HARNESS_INCLUDE_DIR,
        f"-Wl,-Ttext-segment={base_verifier.DRIVER_TEXT_BASE:#x}",
        "-Wl,--section-start=.rom=0",
        "-o",
        harness_elf,
        positive_source,
        invoke_object,
        exception_object,
        rom_object,
    ]
    base_verifier.run_command(command, timeout=120)
    try:
        require_separate_storage(harness_elf, ((base_verifier.TEST_RAM_BASE, 65536),))
    except (ELFStorageError, OSError) as error:
        raise VerificationError(f"can-telemetry: ELF storage separation: {error}") from error

    def execute(
        elf: Path,
    ) -> tuple[subprocess.CompletedProcess[str], list[tuple[int, int, int]], dict[int, int]]:
        ranges, invoke_words = base_verifier._invoke_trace_bindings(  # noqa: SLF001
            elf, invoke_object, fixture, build_dir
        )
        trace = build_dir / f"{elf.stem}.pc-trace"
        environment = {
            **os.environ,
            "VQ_SH_PC_TRACE_FILE": str(trace),
            "VQ_SH_PC_TRACE_FORMAT": "v1",
            "VQ_SH_PC_TRACE_RANGES": ",".join(
                f"{start:x}:{end:x}" for start, end in ((0, len(fixture)), *ranges)
            ),
        }
        before = elf.read_bytes()
        result = base_verifier.run_command(
            [
                base_verifier.RUN,
                f"--memory-region={base_verifier.TEST_RAM_BASE:#x},64k",
                elf,
            ],
            timeout=180,
            env=environment,
        )
        if elf.read_bytes() != before:
            raise VerificationError("CAN harness ELF changes during execution")
        return result, base_verifier.read_pc_trace(trace), invoke_words

    result, records, invoke_words = execute(harness_elf)
    covered = require_wrapper_coverage(records, fixture, layout, parsed_by_unit, invoke_words)
    semantic = re.findall(dynamic_marker_pattern(layout), result.stdout, re.MULTILINE)
    if len(semantic) != 1:
        raise VerificationError("CAN telemetry harness lacks one exact semantic marker")
    _verify_emitted_wire_roundtrip(result.stdout)
    negative_sources, negative_markers = _run_negative_bypasses(
        _NegativeBypassContext(
            build_dir=build_dir,
            source=source,
            positive_source=positive_source,
            command=command,
            semantic_marker=semantic[0],
            fixture=fixture,
            layout=layout,
            parsed_by_unit=parsed_by_unit,
        ),
        execute,
    )
    if (
        HARNESS_SOURCE.read_text(encoding="utf-8") != source
        or positive_source.read_text(encoding="utf-8") != source
        or any(path.read_text(encoding="utf-8") != text for path, text in negative_sources)
    ):
        raise VerificationError("CAN harness source changes during verification")
    marker = (
        "VQ_SH_ELF_CAN_WRAPPER_COVERAGE status=PASS scope=JK08A:wrappers,control,"
        + ",".join((*CAPTURE_MEASURED_REGIONS, *COMPLETION_MEASURED_REGIONS))
        + " "
    )
    marker += " ".join(f"{key}={value}" for key, value in covered.items())
    return "\n".join((result.stdout.strip(), marker, *negative_markers))


def marker_cases(output: str) -> int:
    """Read the case count a harness reports about itself."""
    counts = re.findall(r"\bcases=(\d+)\b", output)
    if len(counts) != 1:
        raise VerificationError(
            "a harness output reports its case count exactly once, "
            f"this one reports it {len(counts)} times"
        )
    return int(counts[0])


def require_harness_configuration() -> None:
    """Require the harness fixture to be the generated configuration record."""
    lines = {line.strip() for line in HARNESS_SOURCE.read_text(encoding="utf-8").splitlines()}
    for statement in HARNESS_CONFIGURATION:
        if statement not in lines:
            raise VerificationError(
                f"{HARNESS_SOURCE.name} lacks {statement!r}, the "
                "configuration fixture of the generated identity header"
            )


def verify(*, verbose: bool = False, check_toolchain: bool = True) -> dict[str, object]:
    simulator = None
    gcc_version = None
    if check_toolchain:
        simulator, gcc_version = base_verifier.require_toolchain_version()
    base_layout = map_switching_layout.load_layout()
    launch_layout = launch_control_layout.load_layout()
    telemetry_layout = can_telemetry_layout.load_layout()
    parsed = can_telemetry_assembly.validate_assembly_sources(telemetry_layout)
    require_harness_configuration()
    with tempfile.TemporaryDirectory(prefix="vq-sh-elf-can-telemetry-") as directory:
        build_dir = Path(directory)
        blobs = assemble_all_units(telemetry_layout, parsed, build_dir, verbose=verbose)
        audit = can_telemetry_assembly.validate_instruction_semantics(
            telemetry_layout, parsed, blobs
        )
        composition = require_composition(telemetry_layout, blobs)
        (
            fixture,
            base_relocated,
            launch_relocated,
            telemetry_relocated,
            differentiated,
            stubs,
        ) = build_dynamic_fixture(
            composition,
            base_layout,
            launch_layout,
            telemetry_layout,
            parsed,
        )
        dynamic_marker = build_and_run_dynamic_harness(
            fixture,
            build_dir,
            layout=telemetry_layout,
            parsed_by_unit=parsed,
            composed_image=composition.data,
        )
    dynamic_cases = marker_cases(dynamic_marker)
    print(dynamic_marker)
    print(
        "VQ_SH_ELF_CAN_TELEMETRY_VERIFY status=PASS"
        f" units={len(telemetry_layout.assembly_units)}"
        f" instructions={audit.instructions}"
        f" delayed_transfers={audit.delayed_transfers}"
        f" pc_relative_references={audit.pc_relative_references}"
        f" direct_branches={audit.direct_branches}"
        f" indirect_transfers={audit.indirect_transfers}"
        f" composition_sha256={composition.sha256}"
        f" changed_bytes={composition.changed_bytes}"
        f" permitted_write_bytes={composition.permitted_write_bytes}"
        f" dynamic_cases={dynamic_cases}"
        f" base_ram_literals_relocated={base_relocated}"
        f" rolling_ram_literals_relocated={launch_relocated}"
        f" telemetry_ram_literals_relocated={telemetry_relocated}"
        f" differentiated_bytes={differentiated}"
        f" stock_stubs={stubs}"
        f" trapa_vector={TRAPA_VECTOR_ADDRESS:#x}"
    )
    if verbose and simulator is not None:
        print(f"CAN_TELEMETRY_TOOLCHAIN {simulator} gcc={gcc_version}")
    return {
        "composition": composition,
        "audit": audit,
        "dynamic_cases": dynamic_cases,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="print each independently assembled unit digest",
    )
    args = parser.parse_args(argv)
    try:
        verify(verbose=args.verbose)
    except (OSError, ValueError, VerificationError) as error:
        print(
            f"VQ_SH_ELF_CAN_TELEMETRY_VERIFY status=FAIL error={error}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
