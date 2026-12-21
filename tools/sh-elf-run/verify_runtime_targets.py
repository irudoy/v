#!/usr/bin/env python3
"""Execute every relocated runtime target with GNU SH-2E tools."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import os
from pathlib import Path
import sys
import tempfile


TOOL_DIR = Path(__file__).resolve().parent
ROOT = TOOL_DIR.parents[1]
for item in (TOOL_DIR, ROOT):
    if str(item) not in sys.path:
        sys.path.insert(0, str(item))

import verify_can_telemetry as can_verifier
import verify_map_switching as base_verifier
from elf_storage_layout import ELFStorageError, require_separate_storage

from _verify_runtime_targets_fixture import (
    DUAL_BANK_MMIO_BASE,
    DUAL_BANK_MMIO_SIZE,
    FEEDBACK_SERIALIZER_PREFIX,
    IGNITION_STATE_HARNESS_BASES,
    POP_PR_RETURN_STUB,
    RETURN_ONE_STUB,
    RETURN_STUB,
    RTE_STUB,
    SH7059_DUAL_BANK_MMIO_SIZE,
    SH7059_VARIANTS,
    SIMULATOR_MEMORY_ENV_KEYS,
    VerificationError,
    _assemble_stage,
    _build_dynamic_fixture,
    _build_invoke_objects,
    _build_p3_map_fixture,
    _build_rom_object,
    _compose_and_lock,
    _feedback_serializer_stub,
    _first_difference,
    _install_stock_stubs,
    _marker_cases,
    _render_harness,
    _simulator_env,
    _write_p3_bindings_header,
)
from _verify_runtime_targets_measure import (
    _can_omissions,
    _measure_can_telemetry,
    _measure_map_switching,
    _require_stock_warm_trace,
    _stock_warm_binding,
)

from patches import can_telemetry_assembly
from patches import map_switching_assembly
from patches import runtime_targets
from tools.mapkit import vq37_native_fuel_cut


# Harness target define and exact PASS marker of every VQ37 map variant.
VQ37_MAP_HARNESS_BY_VARIANT = {
    "sh7059-1nd": (
        "TARGET_1ND",
        "VQ_SH_ELF_MAP_SWITCHING status=PASS cases=197 selector=18 "
        "adapters=136 limiter=14 native_fuel=20 feedback=9 "
        "feedback_invocations=17 entries=14",
    ),
    "sh7059-1me3b": (
        "TARGET_1ME3B",
        "VQ_SH_ELF_MAP_SWITCHING status=PASS cases=195 selector=18 "
        "adapters=134 limiter=14 native_fuel=20 feedback=9 "
        "feedback_invocations=17 entries=14",
    ),
    "sh7059-1ek7a": (
        "TARGET_1EK7A",
        "VQ_SH_ELF_MAP_SWITCHING status=PASS cases=195 selector=18 "
        "adapters=134 limiter=14 native_fuel=20 feedback=9 "
        "feedback_invocations=17 entries=14",
    ),
    "sh7058-jk78": (
        "TARGET_JK78",
        "VQ_SH_ELF_MAP_SWITCHING status=PASS cases=168 selector=18 "
        "adapters=107 limiter=14 native_fuel=20 feedback=9 "
        "feedback_invocations=17 entries=13",
    ),
}
MEASURED_CAN_ROMS = ("JK00C", "JK00D", "JK78C", "1ND0A", "1ND3B", "JU66B", "1ME3B", "1EK7A")
MEASURED_MAP_ROMS = ("JK00C", "JK00D", "JK78C", "1ND0A", "1ND3B", "JU66B", "1ME3B", "1EK7A")


def _compile_and_run(
    target,
    name,
    source,
    rom_object,
    objects,
    build_dir,
    marker,
    defines=(),
    *,
    map_parsed=None,
    can_parsed=None,
    fixture=None,
    composed_image=None,
    dual_bank_mmio=False,
):
    measured = target.rom in MEASURED_MAP_ROMS and name == "map-switching"
    source_snapshot = None
    if measured:
        if map_parsed is None or fixture is None or composed_image is None:
            raise VerificationError(
                f"{target.rom} map coverage requires typed/composed/fixture context"
            )
        if len(fixture) != len(target.stock_image.data):
            raise VerificationError(f"{target.rom} map fixture extent differs from the owned image")
        try:
            base_verifier.require_map_fixture_bindings(
                fixture, composed_image, map_parsed, target.map_layout
            )
        except base_verifier.VerificationError as error:
            raise VerificationError(f"{target.rom} map binding: {error}") from error
        source_snapshot = source.read_text(encoding="utf-8")
    output = build_dir / f"{target.rom.lower()}-{name}.elf"
    driver_text_base = max(
        base_verifier.DRIVER_TEXT_BASE,
        len(target.stock_image.data) + 0x10000,
    )
    command = [
        base_verifier.GCC,
        "-m2e",
        "-mb",
        "-std=c11",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-I",
        can_verifier.HARNESS_INCLUDE_DIR,
        "-I",
        build_dir,
    ]
    command.extend(f"-D{define}" if "=" in define else f"-D{define}=1" for define in defines)
    command.extend(
        [
            f"-Wl,-Ttext-segment={driver_text_base:#x}",
            "-Wl,--section-start=.rom=0",
            "-o",
            output,
            source,
            *objects,
            rom_object,
        ]
    )
    base_verifier.run_command(command, timeout=120)
    sim_layout = (
        "sh7059-mmio"
        if getattr(getattr(target, "map_layout", None), "variant", None) in SH7059_VARIANTS
        else "sh7058-mmio"
    )
    dual_mmio_size = (
        SH7059_DUAL_BANK_MMIO_SIZE if sim_layout == "sh7059-mmio" else DUAL_BANK_MMIO_SIZE
    )
    storage_regions = (
        (
            (base_verifier.TEST_RAM_BASE, 65536),
            (base_verifier.M95320_BASE, base_verifier.M95320_SIZE),
            (DUAL_BANK_MMIO_BASE, dual_mmio_size),
        )
        if dual_bank_mmio
        else ((base_verifier.TEST_RAM_BASE, 65536),)
    )
    try:
        require_separate_storage(output, storage_regions)
    except (ELFStorageError, OSError) as error:
        raise VerificationError(f"{target.rom}.{name}: ELF storage separation: {error}") from error
    if name == "can-telemetry" and target.rom in MEASURED_CAN_ROMS:
        if can_parsed is None or fixture is None or composed_image is None:
            raise VerificationError(
                f"{target.rom} telemetry coverage requires typed/composed/fixture context"
            )
        return _measure_can_telemetry(
            target,
            source,
            command,
            objects[0],
            output,
            fixture,
            composed_image,
            can_parsed,
            build_dir,
            marker,
        )
    if not measured:
        result = base_verifier.run_command(
            [base_verifier.RUN, f"--memory-region={base_verifier.TEST_RAM_BASE:#x},64k", output],
            timeout=180,
            env=_simulator_env(os.environ),
        )
        if marker not in result.stdout:
            raise VerificationError(
                f"{target.rom}.{name}: zero exit without exact PASS marker"
                + (f"\n{result.stdout.rstrip()}" if result.stdout else "")
            )
        return result.stdout.strip()
    return _measure_map_switching(
        target,
        source,
        source_snapshot,
        command,
        objects,
        output,
        fixture,
        composed_image,
        map_parsed,
        build_dir,
        marker,
        dual_bank_mmio=dual_bank_mmio,
        sim_layout=sim_layout,
        dual_mmio_size=dual_mmio_size,
        storage_regions=storage_regions,
    )


def _run_harnesses(
    target,
    fixture,
    build_dir,
    *,
    map_parsed,
    composed_image,
    map_image=None,
    can_parsed=None,
    map_fixture=None,
):
    if map_fixture is None:
        map_fixture = fixture
    rom_object = _build_rom_object(target.rom, fixture, build_dir)
    map_rom_object = (
        rom_object
        if map_fixture is fixture
        else _build_rom_object(f"{target.rom}-map", map_fixture, build_dir)
    )
    invoke, exception = _build_invoke_objects(build_dir)
    map_source = _render_harness(target, "map_switching_harness.c", build_dir)
    can_source = (
        _render_harness(target, "can_telemetry_harness.c", build_dir)
        if target.telemetry_layout is not None
        else None
    )
    if target.map_layout.variant == "dual-cvtc":
        map_marker = (
            "VQ_SH_ELF_MAP_SWITCHING status=PASS cases=140 selector=18 "
            "adapters=99 limiter=14 feedback=9 feedback_invocations=17 "
            "entries=13"
        )
        map_defines = ("TARGET_DUAL_CVTC",)
    elif target.map_layout.variant in VQ37_MAP_HARNESS_BY_VARIANT:
        map_define, map_marker = VQ37_MAP_HARNESS_BY_VARIANT[target.map_layout.variant]
        map_defines = ("TARGET_VQ37", map_define)
    else:
        raise VerificationError(
            f"{target.rom}: unsupported map harness variant {target.map_layout.variant!r}"
        )

    if target.rom in MEASURED_MAP_ROMS:
        map_marker = "VQ_SH_ELF_MAP_SWITCHING status=PASS "
        map_defines += ("VERIFY_SELECTOR_FEEDBACK_GUARDS",)
    has_p3 = (
        getattr(target.map_layout, "cruise_free", None) is not None
        and getattr(target.map_layout, "eeprom_persistence", None) is not None
    )
    if has_p3:
        warm_binding = _stock_warm_binding(target, composed_image, map_image=map_image)
        header_name = _write_p3_bindings_header(target, build_dir, warm_binding=warm_binding)
        map_defines += (
            "VERIFY_CRUISE_FREE",
            "VERIFY_EEPROM_PERSISTENCE",
            "TARGET_DUAL_BANK_MMIO",
            f'P3_BINDINGS_HEADER="{header_name}"',
        )

    markers = [
        _compile_and_run(
            target,
            "map-switching",
            map_source,
            map_rom_object if has_p3 else rom_object,
            (invoke,),
            build_dir,
            map_marker,
            defines=map_defines,
            map_parsed=map_parsed,
            fixture=map_fixture if has_p3 else fixture,
            composed_image=composed_image,
            dual_bank_mmio=has_p3,
        )
    ]
    if has_p3:
        for required_marker in (
            "VQ_SH_ELF_MAP_SWITCHING_CRUISE_FREE status=PASS ",
            "VQ_SH_ELF_MAP_SWITCHING_EEPROM status=PASS ",
            "VQ_SH_ELF_MAP_SWITCHING_WARM status=PASS ",
        ):
            if required_marker not in markers[0]:
                raise VerificationError(f"{target.rom} map lacks {required_marker.strip()}")
    if (
        target.rom in MEASURED_MAP_ROMS
        and f"VQ_SH_ELF_RUNTIME_MAP_COVERAGE status=PASS rom={target.rom} " not in markers[0]
    ):
        raise VerificationError(f"{target.rom} map lacks its measured coverage terminal")
    if target.telemetry_layout is None:
        return tuple(markers)
    can_defines = (
        (
            ("TELEMETRY_TAIL_CHAIN",)
            if target.telemetry_layout.variant.endswith("-tail-chain")
            else ()
        )
        + (
            (VQ37_MAP_HARNESS_BY_VARIANT[target.map_layout.variant][0],)
            if target.map_layout.variant in VQ37_MAP_HARNESS_BY_VARIANT
            else ()
        )
        + (("TARGET_JU66B",) if target.rom == "JU66B" else ())
    )
    expected_can_cases = (
        154
        if target.rom == "1ME3B"
        else 167
        if target.rom == "JU66B"
        else 164
        if target.rom in MEASURED_CAN_ROMS
        else 133
    )
    can_output = _compile_and_run(
        target,
        "can-telemetry",
        can_source,
        rom_object,
        (invoke, exception),
        build_dir,
        "VQ_SH_ELF_CAN_TELEMETRY status=PASS "
        f"cases={expected_can_cases} entries=13 "
        "profiles=1 contexts=10 isr_rte=5",
        defines=can_defines
        + (("MEASURE_CAN_TELEMETRY",) if target.rom in MEASURED_CAN_ROMS else ()),
        can_parsed=can_parsed,
        fixture=fixture,
        composed_image=composed_image,
    )
    markers.append(can_output)
    if (
        target.rom in MEASURED_CAN_ROMS
        and f"VQ_SH_ELF_RUNTIME_CAN_COVERAGE status=PASS rom={target.rom} " not in can_output
    ):
        raise VerificationError(f"{target.rom} telemetry lacks its measured coverage terminal")
    return tuple(markers)


def verify_target(rom, locks, verbose=False, *, emit=True):
    target = runtime_targets.load_runtime_target(rom)
    map_parsed = map_switching_assembly.validate_assembly_sources(target.map_layout)
    can_parsed = (
        can_telemetry_assembly.validate_assembly_sources(target.telemetry_layout)
        if target.telemetry_layout is not None
        else None
    )
    lines = []
    with tempfile.TemporaryDirectory(prefix=f"vq-sh-elf-{rom.lower()}-") as directory:
        build_dir = Path(directory)
        map_blobs = _assemble_stage(
            "map",
            target.map_layout,
            map_parsed,
            target.map_payloads,
            build_dir,
            verbose,
            lines=lines,
        )
        can_blobs = (
            _assemble_stage(
                "telemetry",
                target.telemetry_layout,
                can_parsed,
                target.telemetry_payloads,
                build_dir,
                verbose,
                lines=lines,
            )
            if target.telemetry_layout is not None
            else {}
        )
        map_audit = map_switching_assembly.validate_instruction_semantics(
            target.map_layout, map_parsed, map_blobs
        )
        can_audit = (
            can_telemetry_assembly.validate_instruction_semantics(
                target.telemetry_layout, can_parsed, can_blobs
            )
            if target.telemetry_layout is not None
            else None
        )
        map_composition, composition = _compose_and_lock(target, locks, map_blobs, can_blobs)
        (
            fixture,
            map_relocated,
            can_relocated,
            differentiated,
            stubs,
        ) = _build_dynamic_fixture(
            target,
            composition,
            map_parsed,
            can_parsed,
        )
        map_fixture, _, _ = _build_p3_map_fixture(target, composition)
        markers = _run_harnesses(
            target,
            fixture,
            build_dir,
            map_parsed=map_parsed,
            can_parsed=can_parsed,
            composed_image=composition.data,
            map_image=map_composition.data,
            map_fixture=map_fixture,
        )
        if rom in ("1ME3B", "1EK7A"):
            import verify_ignition_consumers

            markers = (*markers, verify_ignition_consumers.verify(target, fixture, build_dir))
        if getattr(target.map_layout, "variant", None) in SH7059_VARIANTS:
            import verify_sh7059_ram_test

            markers = (
                *markers,
                verify_sh7059_ram_test.verify(target, map_fixture, composition.data, build_dir),
            )
    lines.extend(markers)
    instructions = map_audit.instructions + (0 if can_audit is None else can_audit.instructions)
    dynamic_cases = sum(_marker_cases(marker) for marker in markers)
    lines.append(
        f"VQ_SH_ELF_RUNTIME_TARGET status=PASS rom={rom} "
        f"family={target.family} instructions={instructions} "
        f"dynamic_cases={dynamic_cases} "
        f"map_ram_literals_relocated={map_relocated} "
        f"telemetry_ram_literals_relocated={can_relocated} "
        f"differentiated_bytes={differentiated} stock_stubs={stubs} "
        f"composition_sha256={composition.sha256}"
    )
    if emit:
        for line in lines:
            print(line)
    return {
        "rom": rom,
        "instructions": instructions,
        "dynamic_cases": dynamic_cases,
        "lines": tuple(lines),
    }


def _verify_target_worker(rom, lock, verbose):
    return verify_target(rom, lock, verbose=verbose, emit=False)


def verify(verbose=False, roms=runtime_targets.RELOCATED_ROMS):
    locks = runtime_targets.load_payload_locks()
    roms = tuple(roms)
    if len(roms) > 1 and verify_target.__module__ == __name__:
        workers = min(len(roms), max(1, os.cpu_count() or 1))
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_verify_target_worker, rom, locks[rom], verbose) for rom in roms]
            results = [future.result() for future in futures]
        for item in results:
            for line in item["lines"]:
                print(line)
    else:
        results = [verify_target(rom, locks[rom], verbose=verbose) for rom in roms]
    print(
        "VQ_SH_ELF_RUNTIME_TARGETS status=PASS "
        f"targets={len(results)} "
        f"instructions={sum(item['instructions'] for item in results)} "
        f"dynamic_cases={sum(item['dynamic_cases'] for item in results)}"
    )
    return results


if __name__ == "__main__":
    verify(verbose="--verbose" in sys.argv[1:])
