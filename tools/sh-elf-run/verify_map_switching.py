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
from concurrent.futures import ProcessPoolExecutor
import os
from pathlib import Path
import re
import sys
import tempfile
import traceback


ROOT = Path(__file__).resolve().parents[2]
TOOL_DIR = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))

from patches import apply_map_switching
from patches import map_switching_assembly as assembly_model
from patches import map_switching_compose as composer
from patches import map_switching_layout as layout_model
from patches import runtime_targets
from execution_report import stage
from elf_storage_layout import ELFStorageError, require_separate_storage

import _verify_map_switching_consumers as _consumers
from _verify_map_switching_consumers import (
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
import _verify_map_switching_coverage as _coverage
from _verify_map_switching_coverage import (
    ADAPTER_COVERAGE_UNITS,
    PC_COVERAGE_UNITS,
    PC_INVOKE_SYMBOLS,
    _adapter_coverage_units,
    _can_parallelize_native_stages,
    _stage_can_telemetry,
    _stage_launch_control,
    _stage_live_tuning,
    _stage_rotational_idle,
    _trace_successor,
    read_pc_trace,
)


EXPECTED_SIMULATOR_VERSION = "16.3"
EXPECTED_COMPOSITION_SHA256 = "9ec07b2c237f4464233fd3402b9b1336dd0a0a88a87003895f49ce443e651865"
EXPECTED_COMPOSITION_CHANGED_BYTES = 9603
EXPECTED_COMPOSITION_WRITE_BYTES = 10268
EXPECTED_INSTRUCTION_COUNT = 2205
EXPECTED_CODE_ENTRY_COUNT = 24


def _map_coverage_units(layout):
    return _coverage._map_coverage_units(layout, pc_coverage_units=PC_COVERAGE_UNITS)


def require_map_fixture_bindings(fixture, composed_image, parsed_by_unit, layout):
    return _coverage.require_map_fixture_bindings(
        fixture,
        composed_image,
        parsed_by_unit,
        layout,
        pc_coverage_units=PC_COVERAGE_UNITS,
    )


def require_payload_coverage(
    records,
    fixture,
    parsed_by_unit,
    invoke_words,
    *,
    composed_image,
    throttle_cluster=False,
    adapter_layout=None,
):
    return _coverage.require_payload_coverage(
        records,
        fixture,
        parsed_by_unit,
        invoke_words,
        composed_image=composed_image,
        throttle_cluster=throttle_cluster,
        adapter_layout=adapter_layout,
        pc_coverage_units=PC_COVERAGE_UNITS,
    )


def require_composition(layout, blobs):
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


def build_dynamic_fixture(composition, layout, parsed_by_unit, *, throttle_reconstruction=None):
    """Create a simulator-only fixture after the exact composition passes."""
    return _consumers.build_dynamic_fixture(
        composition,
        layout,
        parsed_by_unit,
        throttle_reconstruction=throttle_reconstruction,
        install_stubs_fn=install_stock_return_stubs,
    )


def _invoke_trace_bindings(elf, invoke, fixture, build_dir, names=PC_INVOKE_SYMBOLS):
    """Bind the final ELF ROM and the named invoke functions to independently built bytes."""

    def section(path, name):
        output = build_dir / f"{path.stem}-{name}.raw"
        run_command([OBJCOPY, "-O", "binary", "--only-section", f".{name}", path, output])
        return output.read_bytes()

    def symbols(path):
        found = {}
        for line in run_command([NM, "-S", "--defined-only", path]).stdout.splitlines():
            match = re.fullmatch(r"([0-9a-f]+)\s+([0-9a-f]+)\s+\w\s+(\S+)", line)
            if match and match.group(3) in names:
                found[match.group(3)] = (int(match.group(1), 16), int(match.group(2), 16))
        if set(found) != set(names):
            raise VerificationError("ELF lacks exact invoke function extents")
        return found

    if section(elf, "rom") != fixture:
        raise VerificationError("final ELF ROM differs from the verified simulator fixture")
    text = section(elf, "text")
    original = section(invoke, "text")
    addresses = []
    for line in run_command([OBJDUMP, "-h", elf]).stdout.splitlines():
        fields = line.split()
        if len(fields) > 4 and fields[1] == ".text":
            addresses.append(int(fields[3], 16))
    if len(addresses) != 1:
        raise VerificationError("ELF lacks a unique text section")
    linked, assembled = symbols(elf), symbols(invoke)
    ranges, words = [], {}
    for name, (address, size) in linked.items():
        origin, expected_size = assembled[name]
        linked_bytes = text[address - addresses[0] : address - addresses[0] + size]
        if (
            not size
            or size % 2
            or size != expected_size
            or linked_bytes != original[origin : origin + size]
        ):
            raise VerificationError(f"linked invoke instructions differ: {name}")
        ranges.append((address, address + size))
        words.update(
            (address + offset, int.from_bytes(linked_bytes[offset : offset + 2], "big"))
            for offset in range(0, size, 2)
        )
    return ranges, words


def build_and_run_dynamic_harness(fixture, build_dir, *, parsed_by_unit, composed_image, layout):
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
        [
            AS,
            "--big",
            "--isa=sh2e",
            "-o",
            invoke_object,
            TOOL_DIR / "invoke.s",
        ]
    )
    command = [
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
    has_eeprom = getattr(layout, "eeprom_persistence", None) is not None
    storage_regions = (
        ((TEST_RAM_BASE, 65536), (M95320_BASE, M95320_SIZE))
        if has_eeprom
        else ((TEST_RAM_BASE, 65536),)
    )
    try:
        require_separate_storage(harness_elf, storage_regions)
    except (ELFStorageError, OSError) as error:
        raise VerificationError(f"map-switching: ELF storage separation: {error}") from error

    def execute(elf):
        require_map_fixture_bindings(fixture, composed_image, parsed_by_unit, layout)
        ranges, invoke_words = _invoke_trace_bindings(elf, invoke_object, fixture, build_dir)
        trace = build_dir / f"{elf.stem}.pc-trace"
        environment = {
            **os.environ,
            "VQ_SH_PC_TRACE_FILE": str(trace),
            "VQ_SH_PC_TRACE_FORMAT": "v1",
            "VQ_SH_PC_TRACE_RANGES": ",".join(
                f"{start:x}:{end:x}" for start, end in ((0, len(fixture)), *ranges)
            ),
        }
        for stale in (
            "VQ_SH_HIGH_RAM_BASE",
            "VQ_SH_HIGH_RAM_LAYOUT",
            "VQ_SH_M95320_BASE",
            "VQ_SH_M95320_SCI2_BASE",
            "VQ_SH_M95320_CS_ADDR",
            "VQ_SH_M95320_CS_MASK",
        ):
            environment.pop(stale, None)
        run_args = [RUN, f"--memory-region={TEST_RAM_BASE:#x},64k"]
        if has_eeprom:
            ee = layout.eeprom_persistence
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
    if marker not in result.stdout:
        raise VerificationError(
            "dynamic harness returned zero without the semantic PASS marker"
            + (f"\n{result.stdout.rstrip()}" if result.stdout else "")
        )
    if not re.search(
        r"^VQ_SH_ELF_MAP_SWITCHING_FUEL_CUT status=PASS cases=[1-9][0-9]* entries=1$",
        result.stdout,
        re.MULTILINE,
    ):
        raise VerificationError("fuel-cut consumer completion marker is missing")
    if not re.search(
        r"^VQ_SH_ELF_MAP_SWITCHING_THROTTLE_SCALAR status=PASS cases=[1-9][0-9]* entries=1$",
        result.stdout,
        re.MULTILINE,
    ):
        raise VerificationError("throttle scalar completion marker is missing")
    if not re.search(
        r"^VQ_SH_ELF_MAP_SWITCHING_THROTTLE_CLUSTER status=PASS cases=[1-9][0-9]* entries=1$",
        result.stdout,
        re.MULTILINE,
    ):
        raise VerificationError("throttle-cluster prefix completion marker is missing")
    omissions = [
        (
            "limiter",
            "if (!run_limiter_cases())",
            "uncovered entry 0x000d22a0",
            "VQ_SH_ELF_PAYLOAD_COVERAGE_NEGATIVE",
        )
    ]
    omissions.append(
        (
            "adapters",
            "if (!run_adapter_cases())",
            f"uncovered entry {layout.code_region_by_key['adapter_select_helper'].entry:#010x}",
            "VQ_SH_ELF_ADAPTER_COVERAGE_NEGATIVE",
        )
    )
    omissions.extend(
        (
            (
                "selector",
                "if (!run_selector_cases())",
                f"uncovered entry {parsed_by_unit['selector_host'].labels['selector_host']:#010x}",
                "VQ_SH_ELF_SELECTOR_COVERAGE_NEGATIVE",
            ),
            (
                "feedback",
                "if (!run_feedback_cases(&feedback_invocations))",
                f"uncovered entry {parsed_by_unit['cruise_feedback_wrapper'].labels['cruise_feedback_wrapper']:#010x}",
                "VQ_SH_ELF_FEEDBACK_COVERAGE_NEGATIVE",
            ),
            (
                "cruise_free",
                "if (!run_cruise_free_cases())",
                f"uncovered entry {parsed_by_unit['cruise_free_selector'].labels['stationary_rx_wrapper']:#010x}",
                "VQ_SH_ELF_CRUISE_FREE_COVERAGE_NEGATIVE",
            ),
            (
                "eeprom",
                "if (!run_eeprom_cases())",
                f"uncovered entry {parsed_by_unit['eeprom_persistence'].labels['eeprom_task_wrapper']:#010x}",
                "VQ_SH_ELF_EEPROM_COVERAGE_NEGATIVE",
            ),
        )
    )
    negative_markers, negative_sources = [], []
    for name, call, expected_reason, prefix in omissions:
        if source.count(call) != 1:
            raise VerificationError(f"negative harness lacks its unique {name}-case call")
        negative_source = build_dir / f"map-switching-no-{name}-cases.c"
        negative_text = source.replace(call, call.replace("if (", "if (0 && ", 1))
        negative_source.write_text(negative_text, encoding="utf-8")
        negative_sources.append((negative_source, negative_text))
        negative_elf = build_dir / f"map-switching-no-{name}-cases.elf"
        negative_command = list(command)
        negative_command[negative_command.index("-o") + 1] = negative_elf
        negative_command[negative_command.index(positive_source)] = negative_source
        run_command(negative_command, timeout=120)
        require_separate_storage(negative_elf, storage_regions)
        negative, records, invoke_words = execute(negative_elf)
        if marker not in negative.stdout:
            raise VerificationError(
                "negative harness does not preserve the existing semantic PASS marker"
            )
        try:
            require_payload_coverage(
                records,
                fixture,
                parsed_by_unit,
                invoke_words,
                composed_image=composed_image,
                throttle_cluster=True,
                adapter_layout=layout,
            )
        except VerificationError as error:
            if str(error) != expected_reason:
                raise VerificationError(
                    f"negative harness fails outside its omitted entry: {error}"
                ) from error
        else:
            raise VerificationError(f"PC coverage accepts the omitted {name} cases")
        if negative_source.read_text(encoding="utf-8") != negative_text:
            raise VerificationError("negative harness source changes during verification")
        negative_markers.append(f"{prefix} status=PASS {expected_reason}")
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


def require_toolchain_version():
    result = run_command([RUN, "--version"])
    first_line = result.stdout.splitlines()[0]
    if not first_line.endswith(f" {EXPECTED_SIMULATOR_VERSION}"):
        raise VerificationError(
            f"simulator version is {first_line!r}, expected {EXPECTED_SIMULATOR_VERSION}"
        )
    gcc = run_command([GCC, "-dumpfullversion"]).stdout.strip()
    return first_line, gcc


def verify_simulator_memory():
    import verify_simulator_memory as simulator_memory

    try:
        simulator_memory.verify()
    except Exception as error:
        raise VerificationError(f"simulator memory gate failed: {error}") from error


def verify_simulator_irq():
    import verify_simulator_irq as simulator_irq

    try:
        simulator_irq.verify()
    except Exception as error:
        raise VerificationError(f"simulator IRQ gate failed: {error}") from error


def verify_eep_kernel(verbose=False):
    import verify_eep_kernel as eep_kernel

    try:
        eep_kernel.verify(verbose=verbose)
    except Exception as error:
        raise VerificationError(f"EEPROM RAM-kernel gate failed: {error}") from error


def _run_native_stages_sequential(verbose):
    try:
        import verify_launch_control

        with stage("launch_control"):
            lc_raw = verify_launch_control.verify(verbose=verbose, check_toolchain=False)
            launch_result = {
                "instructions": lc_raw["instruction_count"],
                "covered": lc_raw["covered_instructions"],
            }
    except Exception as error:
        raise VerificationError(f"Launch Control executable gate failed: {error}") from error
    try:
        import verify_can_telemetry

        with stage("can_telemetry"):
            telemetry_result = verify_can_telemetry.verify(verbose=verbose, check_toolchain=False)
    except Exception as error:
        raise VerificationError(f"CAN telemetry executable gate failed: {error}") from error
    try:
        import verify_rotational_idle

        with stage("rotational_idle"):
            rotational_idle_result = verify_rotational_idle.verify(
                verbose=verbose, check_toolchain=False
            )
    except Exception as error:
        raise VerificationError(f"Rotational Idle executable gate failed: {error}") from error
    try:
        import verify_live_tuning

        with stage("live_tuning"):
            live_tuning_result = verify_live_tuning.verify(verbose=verbose, check_toolchain=False)
    except Exception as error:
        raise VerificationError(f"Live Tuning executable gate failed: {error}") from error
    return (
        launch_result,
        {
            "instructions": telemetry_result["audit"].instructions,
            "dynamic_cases": telemetry_result["dynamic_cases"],
        },
        {
            "instruction_count": rotational_idle_result["instruction_count"],
            "covered_instructions": rotational_idle_result["covered_instructions"],
        },
        {
            "instruction_count": live_tuning_result["instruction_count"],
            "covered_instructions": live_tuning_result["covered_instructions"],
        },
    )


def verify(verbose=False, rom=None):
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
    with tempfile.TemporaryDirectory(prefix="vq-sh-elf-run-") as directory:
        build_dir = Path(directory)
        if native:
            with stage("reconstruction_fixture"):
                layout = layout_model.load_layout()
                parsed_by_unit = assembly_model.validate_assembly_sources(layout)
                blobs = assemble_all_units(layout, parsed_by_unit, build_dir, verbose=verbose)
                audit = assembly_model.validate_instruction_semantics(layout, parsed_by_unit, blobs)
                composition = require_composition(layout, blobs)
                verify_fuel_cut_consumer_binding(layout, composition, build_dir)
                verify_throttle_scalar_consumer_binding(layout, composition, build_dir)
                throttle_reconstruction = verify_throttle_cluster_binding(
                    layout, composition, build_dir
                )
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
        with stage("delay_slot_probe"):
            incident_signal = verify_delay_slot_incident(build_dir)

    if native:
        print(dynamic_marker, flush=True)
        if _can_parallelize_native_stages():
            workers = min(4, max(1, os.cpu_count() or 1))
            with ProcessPoolExecutor(max_workers=workers) as pool:
                launch_future = pool.submit(_stage_launch_control, verbose)
                telemetry_future = pool.submit(_stage_can_telemetry, verbose)
                rotational_future = pool.submit(_stage_rotational_idle, verbose)
                live_tuning_future = pool.submit(_stage_live_tuning, verbose)
                launch_result, launch_out = launch_future.result()
                telemetry_result, telemetry_out = telemetry_future.result()
                rotational_idle_result, rotational_out = rotational_future.result()
                live_tuning_result, live_tuning_out = live_tuning_future.result()
            for output in (launch_out, telemetry_out, rotational_out, live_tuning_out):
                if output:
                    sys.stdout.write(output)
            sys.stdout.flush()
        else:
            (
                launch_result,
                telemetry_result,
                rotational_idle_result,
                live_tuning_result,
            ) = _run_native_stages_sequential(verbose)
    if relocated_roms:
        try:
            import verify_runtime_targets

            with stage("relocated_runtime_targets"):
                runtime_results = verify_runtime_targets.verify(
                    verbose=verbose, roms=relocated_roms
                )
        except Exception as error:
            raise VerificationError(
                f"relocated runtime-target executable gate failed: {error}"
            ) from error
    live_tuning_1me3b_result = None
    if "1ME3B" in relocated_roms:
        try:
            import verify_live_tuning_1me3b

            with stage("live_tuning_1me3b"):
                live_tuning_1me3b_result = verify_live_tuning_1me3b.verify(
                    verbose=verbose, check_toolchain=False
                )
        except Exception as error:
            raise VerificationError(f"1ME3B Live Tuning executable gate failed: {error}") from error
    fields = [
        ("scope", "full" if rom is None else f"rom:{rom}"),
        ("simulator", EXPECTED_SIMULATOR_VERSION),
        ("gcc", gcc_version),
    ]
    if native:
        fields += [
            ("units", len(layout.assembly_units)),
            ("instructions", audit.instructions),
            ("delayed_transfers", audit.delayed_transfers),
            ("pc_relative_references", audit.pc_relative_references),
            ("direct_branches", audit.direct_branches),
            ("indirect_transfers", audit.indirect_transfers),
            ("composition_sha256", composition.sha256),
            ("launch_control_instructions", launch_result["instructions"]),
            ("launch_control_covered", launch_result["covered"]),
            ("can_telemetry_instructions", telemetry_result["instructions"]),
            ("can_telemetry_cases", telemetry_result["dynamic_cases"]),
            ("rotational_idle_instructions", rotational_idle_result["instruction_count"]),
            ("rotational_idle_covered", rotational_idle_result["covered_instructions"]),
            ("live_tuning_instructions", live_tuning_result["instruction_count"]),
            ("live_tuning_covered", live_tuning_result["covered_instructions"]),
        ]
    if relocated_roms:
        fields += [
            ("runtime_targets", len(runtime_results)),
            ("runtime_target_cases", sum(item["dynamic_cases"] for item in runtime_results)),
        ]
    if live_tuning_1me3b_result is not None:
        fields += [
            ("live_tuning_1me3b_instructions", live_tuning_1me3b_result["instruction_count"]),
            ("live_tuning_1me3b_covered", live_tuning_1me3b_result["covered_instructions"]),
        ]
    if native:
        fields += [
            ("ram_literals_relocated", relocated),
            ("differentiated_bytes", differentiated),
            ("stock_stubs", stubs),
        ]
    fields += [
        ("incident_address", f"{INCIDENT_ADDRESS:#x}"),
        ("unsafe_signal", incident_signal),
    ]
    print("VQ_SH_ELF_VERIFY status=PASS " + " ".join(f"{name}={value}" for name, value in fields))
    if verbose:
        print(f"TOOLCHAIN {simulator}")


def main(argv=None):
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
