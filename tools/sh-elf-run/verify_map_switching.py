#!/usr/bin/env python3
"""Verify the complete JK08A map-switching implementation with GNU SH tools.

The verifier independently assembles every tracked source with GNU binutils,
requires byte identity with the SHA-locked Ghidra payloads, composes the exact
one-MiB verification fixture, and executes its behavioral harness in GNU
sh-elf-run. Startup and limiter commit paths have measured instruction coverage.
It also executes the exact failed Overlay 07 BRA/MOV.L pair at
its original addresses and requires the simulator's illegal-instruction stop.
The relocated runtime targets follow. ``--rom`` executes only the stages that
cover one ROM: the native stages for the exact family, or the target of one
relocated ROM.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import traceback
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[2]
TOOL_DIR = Path(__file__).resolve().parent
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))

import _verify_map_switching_consumers as _consumers  # noqa: E402
import _verify_map_switching_coverage as _coverage  # noqa: E402
import _verify_map_switching_harness as _harness  # noqa: E402
from _verify_map_switching_consumers import (  # noqa: E402
    AS,
    DRIVER_TEXT_BASE,
    FUEL_CUT_END,
    FUEL_CUT_ORIGIN,
    FUEL_CUT_POOLS,
    FUEL_CUT_START,
    GCC,
    HIGH_RAM_BASE,
    INCIDENT_ADDRESS,
    INCIDENT_BRANCH_WORD,
    INCIDENT_SAFE_SLOT_WORD,
    INCIDENT_UNSAFE_SLOT_WORD,
    LD,
    M95320_BASE,
    M95320_SIZE,
    MMIO_BASE,
    NM,
    OBJCOPY,
    OBJDUMP,
    RETURN_STUB,
    ROM_SIZE,
    RUN,
    STARTUP_TRAMPOLINE,
    STARTUP_TRAMPOLINE_BYTES,
    TEST_RAM_BASE,
    THROTTLE_CLUSTER_BOUNDARY,
    THROTTLE_CLUSTER_ORIGIN,
    THROTTLE_CLUSTER_POOLS,
    THROTTLE_CLUSTER_WINDOWS,
    THROTTLE_SCALAR_END,
    THROTTLE_SCALAR_POOL,
    THROTTLE_SCALAR_START,
    WARM_REINIT_ENTRY,
    WARM_REINIT_PREFIX,
    WARM_REINIT_RAM_CLEAR,
    WARM_REINIT_RETURN,
    WARM_REINIT_TAIL,
    VerificationError,
    _clean_simulator_env,
    _source_value,
    alias_high_ram,
    assemble_all_units,
    assemble_fuel_cut_consumer,
    assemble_throttle_scalar_consumer,
    assemble_unit,
    build_delay_slot_probe,
    build_rom_object,
    differentiate_map_copies,
    install_stock_return_stubs,
    install_throttle_cluster_fixture,
    install_warm_reinit_fixture,
    prepare_throttle_scalar_fixture,
    preprocess_gnu_source,
    relocate_assembly_ram_literals,
    relocate_fuel_cut_consumer_literals,
    require_fuel_cut_consumer_bytes,
    require_throttle_cluster_bytes,
    require_throttle_scalar_consumer_bytes,
    run_command,
    verify_delay_slot_incident,
    verify_fuel_cut_consumer_binding,
    verify_throttle_cluster_binding,
    verify_throttle_scalar_consumer_binding,
)
from _verify_map_switching_coverage import (  # noqa: E402
    ADAPTER_COVERAGE_UNITS,
    PC_COVERAGE_UNITS,
    PC_INVOKE_SYMBOLS,
    PayloadCoverageOptions,
    _adapter_coverage_units,
    _can_parallelize_native_stages,
    _stage_can_telemetry,
    _stage_launch_control,
    _stage_live_tuning,
    _stage_rotational_idle,
    _trace_successor,
    read_pc_trace,
)
from elf_storage_layout import ELFStorageError, require_separate_storage  # noqa: E402
from execution_report import stage  # noqa: E402

from patches import runtime_targets  # noqa: E402
from patches.map_switching import apply_map_switching  # noqa: E402
from patches.map_switching import map_switching_assembly as assembly_model  # noqa: E402
from patches.map_switching import map_switching_compose as composer  # noqa: E402
from patches.map_switching import map_switching_layout as layout_model  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence
    from subprocess import CompletedProcess

__all__ = [
    "ADAPTER_COVERAGE_UNITS",
    "AS",
    "DRIVER_TEXT_BASE",
    "EXPECTED_CODE_ENTRY_COUNT",
    "EXPECTED_COMPOSITION_CHANGED_BYTES",
    "EXPECTED_COMPOSITION_SHA256",
    "EXPECTED_COMPOSITION_WRITE_BYTES",
    "EXPECTED_INSTRUCTION_COUNT",
    "EXPECTED_SIMULATOR_VERSION",
    "FUEL_CUT_END",
    "FUEL_CUT_ORIGIN",
    "FUEL_CUT_POOLS",
    "FUEL_CUT_START",
    "GCC",
    "HIGH_RAM_BASE",
    "INCIDENT_ADDRESS",
    "INCIDENT_BRANCH_WORD",
    "INCIDENT_SAFE_SLOT_WORD",
    "INCIDENT_UNSAFE_SLOT_WORD",
    "LD",
    "M95320_BASE",
    "M95320_SIZE",
    "MMIO_BASE",
    "NM",
    "OBJCOPY",
    "OBJDUMP",
    "PC_COVERAGE_UNITS",
    "PC_INVOKE_SYMBOLS",
    "RETURN_STUB",
    "ROM_SIZE",
    "ROOT",
    "RUN",
    "STARTUP_TRAMPOLINE",
    "STARTUP_TRAMPOLINE_BYTES",
    "TEST_RAM_BASE",
    "THROTTLE_CLUSTER_BOUNDARY",
    "THROTTLE_CLUSTER_ORIGIN",
    "THROTTLE_CLUSTER_POOLS",
    "THROTTLE_CLUSTER_WINDOWS",
    "THROTTLE_SCALAR_END",
    "THROTTLE_SCALAR_POOL",
    "THROTTLE_SCALAR_START",
    "TOOL_DIR",
    "WARM_REINIT_ENTRY",
    "WARM_REINIT_PREFIX",
    "WARM_REINIT_RAM_CLEAR",
    "WARM_REINIT_RETURN",
    "WARM_REINIT_TAIL",
    "VerificationError",
    "_adapter_coverage_units",
    "_clean_simulator_env",
    "_invoke_trace_bindings",
    "_map_coverage_units",
    "_source_value",
    "_trace_successor",
    "alias_high_ram",
    "apply_map_switching",
    "assemble_all_units",
    "assemble_fuel_cut_consumer",
    "assemble_throttle_scalar_consumer",
    "assemble_unit",
    "assembly_model",
    "build_and_run_dynamic_harness",
    "build_delay_slot_probe",
    "build_dynamic_fixture",
    "build_rom_object",
    "composer",
    "differentiate_map_copies",
    "install_stock_return_stubs",
    "install_throttle_cluster_fixture",
    "install_warm_reinit_fixture",
    "layout_model",
    "main",
    "prepare_throttle_scalar_fixture",
    "preprocess_gnu_source",
    "read_pc_trace",
    "relocate_assembly_ram_literals",
    "relocate_fuel_cut_consumer_literals",
    "require_composition",
    "require_fuel_cut_consumer_bytes",
    "require_map_fixture_bindings",
    "require_payload_coverage",
    "require_throttle_cluster_bytes",
    "require_throttle_scalar_consumer_bytes",
    "require_toolchain_version",
    "run_command",
    "runtime_targets",
    "verify",
    "verify_delay_slot_incident",
    "verify_eep_kernel",
    "verify_fuel_cut_consumer_binding",
    "verify_simulator_irq",
    "verify_simulator_memory",
    "verify_throttle_cluster_binding",
    "verify_throttle_scalar_consumer_binding",
]

EXPECTED_SIMULATOR_VERSION = "16.3"
EXPECTED_COMPOSITION_SHA256 = "9ec07b2c237f4464233fd3402b9b1336dd0a0a88a87003895f49ce443e651865"
EXPECTED_COMPOSITION_CHANGED_BYTES = 9603
EXPECTED_COMPOSITION_WRITE_BYTES = 10268
EXPECTED_INSTRUCTION_COUNT = 2205
EXPECTED_CODE_ENTRY_COUNT = 24


def _map_coverage_units(layout: layout_model.Layout | None) -> tuple[str, ...]:
    return _coverage.map_coverage_units(layout, pc_coverage_units=PC_COVERAGE_UNITS)


def require_map_fixture_bindings(
    fixture: bytes | bytearray,
    composed_image: bytes | bytearray,
    parsed_by_unit: Mapping[str, assembly_model.ParsedSource],
    layout: layout_model.Layout | None,
) -> None:
    _coverage.require_map_fixture_bindings(
        fixture,
        composed_image,
        parsed_by_unit,
        layout,
        pc_coverage_units=PC_COVERAGE_UNITS,
    )


def require_payload_coverage(  # noqa: PLR0913
    records: Sequence[tuple[int, int, int]],
    fixture: bytes | bytearray,
    parsed_by_unit: Mapping[str, assembly_model.ParsedSource],
    invoke_words: Mapping[int, int],
    *,
    composed_image: bytes | bytearray,
    throttle_cluster: bool = False,
    adapter_layout: layout_model.Layout | None = None,
) -> dict[str, int]:
    return _coverage.require_payload_coverage(
        records,
        fixture,
        parsed_by_unit,
        invoke_words,
        PayloadCoverageOptions(
            composed_image=composed_image,
            throttle_cluster=throttle_cluster,
            adapter_layout=adapter_layout,
            pc_coverage_units=PC_COVERAGE_UNITS,
        ),
    )


def require_composition(
    layout: layout_model.Layout,
    blobs: Mapping[str, bytes],
) -> composer.Composition:
    """Build and lock the complete non-flashable verification composition."""
    result = composer.compose(layout=layout, blobs=blobs)
    expected = (
        EXPECTED_COMPOSITION_SHA256,
        EXPECTED_COMPOSITION_CHANGED_BYTES,
        EXPECTED_COMPOSITION_WRITE_BYTES,
        EXPECTED_INSTRUCTION_COUNT,
        EXPECTED_CODE_ENTRY_COUNT,
    )
    actual = (
        result.sha256,
        result.changed_bytes,
        result.permitted_write_bytes,
        result.instruction_count,
        result.code_entry_count,
    )
    if actual != expected:
        raise VerificationError(
            f"composition contract differs: actual={actual} expected={expected}"
        )
    return result


def build_dynamic_fixture(
    composition: composer.Composition,
    layout: layout_model.Layout,
    parsed_by_unit: Mapping[str, assembly_model.ParsedSource],
    *,
    throttle_reconstruction: bytes | bytearray | None = None,
) -> tuple[bytes, int, int, int]:
    """Create a simulator-only fixture after the exact composition passes."""
    return _consumers.build_dynamic_fixture(
        composition,
        layout,
        parsed_by_unit,
        throttle_reconstruction=throttle_reconstruction,
        install_stubs_fn=install_stock_return_stubs,
    )


def _read_text_vma(elf: Path) -> int:
    addresses = [
        int(fields[3], 16)
        for line in run_command([OBJDUMP, "-h", elf]).stdout.splitlines()
        for fields in (line.split(),)
        if len(fields) > 4 and fields[1] == ".text"
    ]
    if len(addresses) != 1:
        raise VerificationError("ELF lacks a unique text section")
    return addresses[0]


def _invoke_trace_bindings(
    elf: Path,
    invoke: Path,
    fixture: bytes | bytearray,
    build_dir: Path,
    names: Collection[str] = PC_INVOKE_SYMBOLS,
) -> tuple[list[tuple[int, int]], dict[int, int]]:
    """Bind the final ELF ROM and the named invoke functions to independently built bytes."""
    return _harness.invoke_trace_bindings(
        elf,
        invoke,
        fixture,
        build_dir,
        names=names,
        run_cmd=run_command,
        read_text_vma=_read_text_vma,
    )


def build_and_run_dynamic_harness(
    fixture: bytes,
    build_dir: Path,
    *,
    parsed_by_unit: Mapping[str, assembly_model.ParsedSource],
    composed_image: bytes,
    layout: layout_model.Layout,
) -> str:
    """Execute all map-switching behavior cases in the GNU simulator."""
    require_map_fixture_bindings(fixture, composed_image, parsed_by_unit, layout)
    rom_object = build_rom_object(fixture, build_dir)
    invoke_object = build_dir / "invoke.o"
    harness_elf = build_dir / "map-switching-harness.elf"
    source_path = TOOL_DIR / "map_switching_harness.c"
    source = source_path.read_text(encoding="utf-8")
    positive_source = build_dir / "map-switching-harness-positive.c"
    positive_source.write_text(source, encoding="utf-8")
    run_command(
        [AS, "--big", "--isa=sh2e", "--fatal-warnings", "-o", invoke_object, TOOL_DIR / "invoke.s"]
    )
    command: list[str | Path] = [
        GCC,
        "-m2e",
        "-mb",
        "-std=c11",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-DVERIFY_7MFK_FUEL_CUT",
        "-DVERIFY_7MFK_THROTTLE_SCALAR",
        "-DVERIFY_7MFK_THROTTLE_CLUSTER",
        "-DVERIFY_SELECTOR_FEEDBACK_GUARDS",
        "-DVERIFY_CRUISE_FREE",
        "-DVERIFY_EEPROM_PERSISTENCE",
        f"-Wl,-Ttext-segment={DRIVER_TEXT_BASE:#x}",
        "-Wl,--section-start=.rom=0",
        "-o",
        harness_elf,
        positive_source,
        invoke_object,
        rom_object,
    ]
    run_command(command, timeout=120)
    ee = getattr(layout, "eeprom_persistence", None)
    storage_regions: tuple[tuple[int, int], ...] = (
        ((TEST_RAM_BASE, 65536), (M95320_BASE, M95320_SIZE))
        if ee is not None
        else ((TEST_RAM_BASE, 65536),)
    )
    try:
        require_separate_storage(harness_elf, storage_regions)
    except (ELFStorageError, OSError) as error:
        raise VerificationError(f"map-switching: ELF storage separation: {error}") from error

    def execute(
        elf: Path,
    ) -> tuple[CompletedProcess[str], list[tuple[int, int, int]], dict[int, int]]:
        require_map_fixture_bindings(fixture, composed_image, parsed_by_unit, layout)
        ranges, invoke_words = _invoke_trace_bindings(elf, invoke_object, fixture, build_dir)
        trace = build_dir / f"{elf.stem}.pc-trace"
        environment = _clean_simulator_env()
        environment["VQ_SH_PC_TRACE_FILE"] = str(trace)
        environment["VQ_SH_PC_TRACE_FORMAT"] = "v1"
        environment["VQ_SH_PC_TRACE_RANGES"] = ",".join(
            f"{start:x}:{end:x}" for start, end in ((0, len(fixture)), *ranges)
        )
        run_args: list[str | Path] = [RUN, f"--memory-region={TEST_RAM_BASE:#x},64k"]
        if ee is not None:
            environment["VQ_SH_HIGH_RAM_BASE"] = f"{TEST_RAM_BASE:#x}"
            environment["VQ_SH_M95320_BASE"] = f"{M95320_BASE:#x}"
            environment["VQ_SH_M95320_SCI2_BASE"] = f"{ee.sci2_base_address:#x}"
            environment["VQ_SH_M95320_CS_ADDR"] = f"{ee.pcdr_address:#x}"
            environment["VQ_SH_M95320_CS_MASK"] = f"{ee.pcdr_cs_mask:#x}"
            run_args.append(f"--memory-region={M95320_BASE:#x},8k")
        run_args.append(elf)
        before = elf.read_bytes()
        result = run_command(run_args, timeout=120, env=environment)
        if elf.read_bytes() != before:
            raise VerificationError("harness ELF changes during execution")
        return result, read_pc_trace(trace), invoke_words

    result, records, invoke_words = execute(harness_elf)
    covered = require_payload_coverage(
        records,
        fixture,
        parsed_by_unit,
        invoke_words,
        composed_image=composed_image,
        throttle_cluster=True,
        adapter_layout=layout,
    )
    marker = "VQ_SH_ELF_MAP_SWITCHING status=PASS "
    _harness.require_map_harness_markers(result.stdout, marker)
    negative_markers, negative_sources = _harness.run_negative_omissions(
        source,
        positive_source,
        command,
        execute,
        _harness.NegativeOmissionContext(
            fixture=fixture,
            composed_image=composed_image,
            parsed_by_unit=parsed_by_unit,
            layout=layout,
            build_dir=build_dir,
            marker=marker,
            storage_regions=storage_regions,
            run_cmd=run_command,
            require_coverage=lambda recs, inv: require_payload_coverage(
                recs,
                fixture,
                parsed_by_unit,
                inv,
                composed_image=composed_image,
                throttle_cluster=True,
                adapter_layout=layout,
            ),
        ),
    )
    if (
        source_path.read_text(encoding="utf-8") != source
        or positive_source.read_text(encoding="utf-8") != source
        or any(path.read_text(encoding="utf-8") != expected for path, expected in negative_sources)
    ):
        raise VerificationError("harness source changes during verification")
    scope = ",".join((*PC_COVERAGE_UNITS, *ADAPTER_COVERAGE_UNITS, "throttle_cluster_prefix"))
    coverage_marker = f"VQ_SH_ELF_PAYLOAD_COVERAGE status=PASS scope=JK08A:{scope} "
    coverage_marker += " ".join(f"{key}={value}" for key, value in covered.items())
    return "\n".join((result.stdout.strip(), coverage_marker, *negative_markers))


def require_toolchain_version() -> tuple[str, str]:
    result = run_command([RUN, "--version"])
    first_line = result.stdout.splitlines()[0]
    if not first_line.endswith(f" {EXPECTED_SIMULATOR_VERSION}"):
        raise VerificationError(
            f"simulator version is {first_line!r}, expected {EXPECTED_SIMULATOR_VERSION}"
        )
    gcc = run_command([GCC, "-dumpfullversion"]).stdout.strip()
    return first_line, gcc


def verify_simulator_memory() -> None:
    import verify_simulator_memory as simulator_memory  # noqa: PLC0415

    try:
        simulator_memory.verify()
    except Exception as error:
        raise VerificationError(f"simulator memory gate failed: {error}") from error


def verify_simulator_irq() -> None:
    import verify_simulator_irq as simulator_irq  # noqa: PLC0415

    try:
        simulator_irq.verify()
    except Exception as error:
        raise VerificationError(f"simulator IRQ gate failed: {error}") from error


def verify_eep_kernel(*, verbose: bool = False) -> None:
    import verify_eep_kernel as eep_kernel  # noqa: PLC0415

    try:
        eep_kernel.verify(verbose=verbose)
    except Exception as error:
        raise VerificationError(f"EEPROM RAM-kernel gate failed: {error}") from error


def _run_native_stages_sequential(*, verbose: bool) -> _harness.NativeStageResults:
    try:
        import verify_launch_control  # noqa: PLC0415

        with stage("launch_control"):
            lc_raw = verify_launch_control.verify(verbose=verbose, check_toolchain=False)
            launch_result = {
                "instructions": _coverage.require_int_field(
                    lc_raw["instruction_count"], "instruction_count"
                ),
                "covered": _coverage.require_int_field(
                    lc_raw["covered_instructions"], "covered_instructions"
                ),
            }
    except Exception as error:
        raise VerificationError(f"Launch Control executable gate failed: {error}") from error
    try:
        import verify_can_telemetry  # noqa: PLC0415

        with stage("can_telemetry"):
            telemetry_result = verify_can_telemetry.verify(verbose=verbose, check_toolchain=False)
    except Exception as error:
        raise VerificationError(f"CAN telemetry executable gate failed: {error}") from error
    try:
        import verify_rotational_idle  # noqa: PLC0415

        with stage("rotational_idle"):
            rotational_idle_result = verify_rotational_idle.verify(
                verbose=verbose, check_toolchain=False
            )
    except Exception as error:
        raise VerificationError(f"Rotational Idle executable gate failed: {error}") from error
    try:
        import verify_live_tuning  # noqa: PLC0415

        with stage("live_tuning"):
            live_tuning_result = verify_live_tuning.verify(verbose=verbose, check_toolchain=False)
    except Exception as error:
        raise VerificationError(f"Live Tuning executable gate failed: {error}") from error
    return _harness.NativeStageResults(
        launch=launch_result,
        telemetry={
            "instructions": _coverage.require_audit_instructions(telemetry_result["audit"]),
            "dynamic_cases": _coverage.require_int_field(
                telemetry_result["dynamic_cases"], "dynamic_cases"
            ),
        },
        rotational_idle={
            "instruction_count": _coverage.require_int_field(
                rotational_idle_result["instruction_count"], "instruction_count"
            ),
            "covered_instructions": _coverage.require_int_field(
                rotational_idle_result["covered_instructions"], "covered_instructions"
            ),
        },
        live_tuning={
            "instruction_count": _coverage.require_int_field(
                live_tuning_result["instruction_count"], "instruction_count"
            ),
            "covered_instructions": _coverage.require_int_field(
                live_tuning_result["covered_instructions"], "covered_instructions"
            ),
        },
    )


def _run_native_fixture_and_harness(
    build_dir: Path, *, verbose: bool
) -> _harness.NativeFixtureSummary:
    with stage("reconstruction_fixture"):
        layout = layout_model.load_layout()
        parsed_by_unit = assembly_model.validate_assembly_sources(layout)
        blobs = assemble_all_units(layout, parsed_by_unit, build_dir, verbose=verbose)
        audit = assembly_model.validate_instruction_semantics(layout, parsed_by_unit, blobs)
        composition = require_composition(layout, blobs)
        verify_fuel_cut_consumer_binding(layout, composition, build_dir)
        verify_throttle_scalar_consumer_binding(layout, composition, build_dir)
        throttle_reconstruction = verify_throttle_cluster_binding(layout, composition, build_dir)
        fixture, relocated, differentiated, stubs = build_dynamic_fixture(
            composition,
            layout,
            parsed_by_unit,
            throttle_reconstruction=throttle_reconstruction,
        )
    with stage("map_switching"):
        dynamic_marker = build_and_run_dynamic_harness(
            fixture,
            build_dir,
            parsed_by_unit=parsed_by_unit,
            composed_image=composition.data,
            layout=layout,
        )
    return _harness.NativeFixtureSummary(
        layout=layout,
        audit=audit,
        composition=composition,
        relocated=relocated,
        differentiated=differentiated,
        stubs=stubs,
        dynamic_marker=dynamic_marker,
    )


def _run_native_feature_stages(*, verbose: bool) -> _harness.NativeStageResults:
    if not _can_parallelize_native_stages():
        return _run_native_stages_sequential(verbose=verbose)
    workers = min(4, max(1, os.cpu_count() or 1))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        launch_future = pool.submit(_stage_launch_control, verbose=verbose)
        telemetry_future = pool.submit(_stage_can_telemetry, verbose=verbose)
        rotational_future = pool.submit(_stage_rotational_idle, verbose=verbose)
        live_tuning_future = pool.submit(_stage_live_tuning, verbose=verbose)
        launch_result, launch_out = launch_future.result()
        telemetry_result, telemetry_out = telemetry_future.result()
        rotational_idle_result, rotational_out = rotational_future.result()
        live_tuning_result, live_tuning_out = live_tuning_future.result()
    for output in (launch_out, telemetry_out, rotational_out, live_tuning_out):
        if output:
            sys.stdout.write(output)
    sys.stdout.flush()
    return _harness.NativeStageResults(
        launch=launch_result,
        telemetry=telemetry_result,
        rotational_idle=rotational_idle_result,
        live_tuning=live_tuning_result,
    )


def _run_relocated_stages(
    relocated_roms: tuple[str, ...],
    *,
    verbose: bool,
) -> tuple[list[dict[str, int]] | None, dict[str, int] | None]:
    runtime_results: list[dict[str, int]] | None = None
    if relocated_roms:
        try:
            import verify_runtime_targets  # noqa: PLC0415

            with stage("relocated_runtime_targets"):
                raw_runtime = verify_runtime_targets.verify(verbose=verbose, roms=relocated_roms)
                runtime_results = [
                    {"dynamic_cases": int(item["dynamic_cases"])} for item in raw_runtime
                ]
        except Exception as error:
            raise VerificationError(
                f"relocated runtime-target executable gate failed: {error}"
            ) from error
    live_tuning_1me3b_result: dict[str, int] | None = None
    if "1ME3B" in relocated_roms:
        try:
            import verify_live_tuning_1me3b  # noqa: PLC0415

            with stage("live_tuning_1me3b"):
                raw = verify_live_tuning_1me3b.verify(verbose=verbose, check_toolchain=False)
                live_tuning_1me3b_result = {
                    "instruction_count": _coverage.require_int_field(
                        raw["instruction_count"], "instruction_count"
                    ),
                    "covered_instructions": _coverage.require_int_field(
                        raw["covered_instructions"], "covered_instructions"
                    ),
                }
        except Exception as error:
            raise VerificationError(f"1ME3B Live Tuning executable gate failed: {error}") from error
    return runtime_results, live_tuning_1me3b_result


def verify(*, verbose: bool = False, rom: str | None = None) -> None:
    """Execute the patch stages of every supported ROM, or of ``rom`` only.

    The native stages cover the exact family, whose members carry the same
    payloads at the same addresses; a relocated ROM runs its own target.
    """
    if rom is not None and rom not in runtime_targets.SUPPORTED_ROMS:
        raise VerificationError(
            f"unsupported ROM {rom!r}; supported ROMs: {', '.join(runtime_targets.SUPPORTED_ROMS)}"
        )
    native = rom is None or rom in runtime_targets.EXACT_ROMS
    relocated_roms = (
        runtime_targets.RELOCATED_ROMS
        if rom is None
        else tuple(item for item in (rom,) if item in runtime_targets.RELOCATED_ROMS)
    )
    with stage("toolchain"):
        simulator, gcc_version = require_toolchain_version()
    with stage("simulator_memory"):
        verify_simulator_memory()
    with stage("simulator_irq"):
        verify_simulator_irq()
    with stage("eep_kernel"):
        verify_eep_kernel(verbose=verbose)
    native_summary: _harness.NativeFixtureSummary | None = None
    with tempfile.TemporaryDirectory(prefix="vq-sh-elf-run-") as directory:
        build_dir = Path(directory)
        if native:
            native_summary = _run_native_fixture_and_harness(build_dir, verbose=verbose)
        with stage("delay_slot_probe"):
            incident_signal = verify_delay_slot_incident(build_dir)

    native_stages: _harness.NativeStageResults | None = None
    if native_summary is not None:
        print(native_summary.dynamic_marker, flush=True)
        native_stages = _run_native_feature_stages(verbose=verbose)
    runtime_results, live_tuning_1me3b_result = _run_relocated_stages(
        relocated_roms, verbose=verbose
    )
    fields: list[tuple[str, object]] = [
        ("scope", "full" if rom is None else f"rom:{rom}"),
        ("simulator", EXPECTED_SIMULATOR_VERSION),
        ("gcc", gcc_version),
    ]
    if native_summary is not None and native_stages is not None:
        fields += [
            ("units", len(native_summary.layout.assembly_units)),
            ("instructions", native_summary.audit.instructions),
            ("delayed_transfers", native_summary.audit.delayed_transfers),
            ("pc_relative_references", native_summary.audit.pc_relative_references),
            ("direct_branches", native_summary.audit.direct_branches),
            ("indirect_transfers", native_summary.audit.indirect_transfers),
            ("composition_sha256", native_summary.composition.sha256),
            ("launch_control_instructions", native_stages.launch["instructions"]),
            ("launch_control_covered", native_stages.launch["covered"]),
            ("can_telemetry_instructions", native_stages.telemetry["instructions"]),
            ("can_telemetry_cases", native_stages.telemetry["dynamic_cases"]),
            ("rotational_idle_instructions", native_stages.rotational_idle["instruction_count"]),
            ("rotational_idle_covered", native_stages.rotational_idle["covered_instructions"]),
            ("live_tuning_instructions", native_stages.live_tuning["instruction_count"]),
            ("live_tuning_covered", native_stages.live_tuning["covered_instructions"]),
        ]
    if runtime_results is not None:
        fields += [
            ("runtime_targets", len(runtime_results)),
            ("runtime_target_cases", sum(item["dynamic_cases"] for item in runtime_results)),
        ]
    if live_tuning_1me3b_result is not None:
        fields += [
            ("live_tuning_1me3b_instructions", live_tuning_1me3b_result["instruction_count"]),
            ("live_tuning_1me3b_covered", live_tuning_1me3b_result["covered_instructions"]),
        ]
    if native_summary is not None:
        fields += [
            ("ram_literals_relocated", native_summary.relocated),
            ("differentiated_bytes", native_summary.differentiated),
            ("stock_stubs", native_summary.stubs),
        ]
    fields += [
        ("incident_address", f"{INCIDENT_ADDRESS:#x}"),
        ("unsafe_signal", incident_signal),
    ]
    print("VQ_SH_ELF_VERIFY status=PASS " + " ".join(f"{name}={value}" for name, value in fields))
    if verbose:
        print(f"TOOLCHAIN {simulator}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="print each independently assembled unit digest",
    )
    parser.add_argument(
        "--rom",
        choices=runtime_targets.SUPPORTED_ROMS,
        help="execute only the patch stages that cover this ROM",
    )
    args = parser.parse_args(argv)
    try:
        verify(verbose=args.verbose, rom=args.rom)
    except (OSError, ValueError, VerificationError) as error:
        traceback.print_exc(file=sys.stderr)
        print(f"VQ_SH_ELF_VERIFY status=FAIL error={error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
