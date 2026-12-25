"""Execute every relocated runtime target with GNU SH-2E tools."""

from __future__ import annotations

import os
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

TOOL_DIR = Path(__file__).resolve().parent
ROOT = TOOL_DIR.parents[1]
for item in (TOOL_DIR, ROOT / "tools" / "romcore" / "src", ROOT):
    if str(item) not in sys.path:
        sys.path.insert(0, str(item))

import verify_can_telemetry as can_verifier  # noqa: E402
import verify_map_switching as base_verifier  # noqa: E402
from _verify_runtime_targets_fixture import (  # noqa: E402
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
    StageAssembleRequest,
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
from _verify_runtime_targets_measure import (  # noqa: E402
    CanMeasureContext,
    MapMeasureContext,
    _can_omissions,
    _measure_can_telemetry,
    _measure_map_switching,
    _require_stock_warm_trace,
    _stock_warm_binding,
)
from elf_storage_layout import ELFStorageError, require_separate_storage  # noqa: E402

from patches import runtime_targets  # noqa: E402
from patches.can_telemetry import can_telemetry_assembly  # noqa: E402
from patches.map_switching import map_switching_assembly  # noqa: E402
from tools.mapkit import vq37_native_fuel_cut  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = [
    "DUAL_BANK_MMIO_BASE",
    "DUAL_BANK_MMIO_SIZE",
    "FEEDBACK_SERIALIZER_PREFIX",
    "IGNITION_STATE_HARNESS_BASES",
    "MEASURED_CAN_ROMS",
    "MEASURED_MAP_ROMS",
    "POP_PR_RETURN_STUB",
    "RETURN_ONE_STUB",
    "RETURN_STUB",
    "ROOT",
    "RTE_STUB",
    "SH7059_DUAL_BANK_MMIO_SIZE",
    "SH7059_VARIANTS",
    "SIMULATOR_MEMORY_ENV_KEYS",
    "TOOL_DIR",
    "VQ37_MAP_HARNESS_BY_VARIANT",
    "RuntimeTargetResult",
    "VerificationError",
    "_assemble_stage",
    "_build_dynamic_fixture",
    "_build_invoke_objects",
    "_build_p3_map_fixture",
    "_build_rom_object",
    "_can_omissions",
    "_compile_and_run",
    "_compose_and_lock",
    "_feedback_serializer_stub",
    "_first_difference",
    "_install_stock_stubs",
    "_marker_cases",
    "_measure_can_telemetry",
    "_measure_map_switching",
    "_render_harness",
    "_require_stock_warm_trace",
    "_run_harnesses",
    "_simulator_env",
    "_stock_warm_binding",
    "_write_p3_bindings_header",
    "base_verifier",
    "can_verifier",
    "runtime_targets",
    "verify",
    "verify_target",
    "vq37_native_fuel_cut",
]


class RuntimeTargetResult(TypedDict):
    rom: str
    instructions: int
    dynamic_cases: int
    lines: tuple[str, ...]


# Harness target define and exact PASS marker of every VQ37 map variant.
VQ37_MAP_HARNESS_BY_VARIANT = {
    "sh7059-1nd": (
        "TARGET_1ND",
        (
            "VQ_SH_ELF_MAP_SWITCHING status=PASS cases=197 selector=18 "
            "adapters=136 limiter=14 native_fuel=20 feedback=9 "
            "feedback_invocations=17 entries=14"
        ),
    ),
    "sh7059-1me3b": (
        "TARGET_1ME3B",
        (
            "VQ_SH_ELF_MAP_SWITCHING status=PASS cases=195 selector=18 "
            "adapters=134 limiter=14 native_fuel=20 feedback=9 "
            "feedback_invocations=17 entries=14"
        ),
    ),
    "sh7059-1ek7a": (
        "TARGET_1EK7A",
        (
            "VQ_SH_ELF_MAP_SWITCHING status=PASS cases=195 selector=18 "
            "adapters=134 limiter=14 native_fuel=20 feedback=9 "
            "feedback_invocations=17 entries=14"
        ),
    ),
    "sh7058-jk78": (
        "TARGET_JK78",
        (
            "VQ_SH_ELF_MAP_SWITCHING status=PASS cases=168 selector=18 "
            "adapters=107 limiter=14 native_fuel=20 feedback=9 "
            "feedback_invocations=17 entries=13"
        ),
    ),
}
MEASURED_CAN_ROMS = ("JK00C", "JK00D", "JK78C", "1ND0A", "1ND3B", "JU66B", "1ME3B", "1EK7A")
MEASURED_MAP_ROMS = ("JK00C", "JK00D", "JK78C", "1ND0A", "1ND3B", "JU66B", "1ME3B", "1EK7A")


def _validate_measured_map_inputs(
    target: runtime_targets.RuntimeTarget,
    source: Path,
    map_parsed: Mapping[str, map_switching_assembly.ParsedSource] | None,
    fixture: bytes | bytearray | None,
    composed_image: bytes | bytearray | None,
) -> str:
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
    return source.read_text(encoding="utf-8")


def _compile_and_run(  # noqa: PLR0913, PLR0917
    target: runtime_targets.RuntimeTarget,
    name: str,
    source: Path,
    rom_object: Path,
    objects: Sequence[Path],
    build_dir: Path,
    marker: str,
    defines: Sequence[str] = (),
    *,
    map_parsed: Mapping[str, map_switching_assembly.ParsedSource] | None = None,
    can_parsed: Mapping[str, map_switching_assembly.ParsedSource] | None = None,
    fixture: bytes | bytearray | None = None,
    composed_image: bytes | bytearray | None = None,
    dual_bank_mmio: bool = False,
) -> str:
    measured = target.rom in MEASURED_MAP_ROMS and name == "map-switching"
    source_snapshot = (
        _validate_measured_map_inputs(target, source, map_parsed, fixture, composed_image)
        if measured
        else None
    )
    output = build_dir / f"{target.rom.lower()}-{name}.elf"
    driver_text_base = max(
        base_verifier.DRIVER_TEXT_BASE,
        len(target.stock_image.data) + 0x10000,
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
    storage_regions: tuple[tuple[int, int], ...] = (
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
            CanMeasureContext(
                target=target,
                source=source,
                command=command,
                invoke=objects[0],
                elf=output,
                fixture=fixture,
                composed=composed_image,
                parsed=can_parsed,
                build_dir=build_dir,
                marker=marker,
            )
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
    if map_parsed is None or fixture is None or composed_image is None or source_snapshot is None:
        raise VerificationError(
            f"{target.rom} map coverage requires typed/composed/fixture context"
        )
    return _measure_map_switching(
        MapMeasureContext(
            target=target,
            source=source,
            source_snapshot=source_snapshot,
            command=command,
            objects=objects,
            output=output,
            fixture=fixture,
            composed_image=composed_image,
            map_parsed=map_parsed,
            build_dir=build_dir,
            marker=marker,
            dual_bank_mmio=dual_bank_mmio,
            sim_layout=sim_layout,
            dual_mmio_size=dual_mmio_size,
            storage_regions=storage_regions,
        )
    )


def _map_harness_config(
    target: runtime_targets.RuntimeTarget,
    composed_image: bytes | bytearray,
    map_image: bytes | bytearray | None,
    build_dir: Path,
) -> tuple[str, tuple[str, ...], bool]:
    if target.map_layout.variant == "dual-cvtc":
        map_marker = (
            "VQ_SH_ELF_MAP_SWITCHING status=PASS cases=140 selector=18 "
            "adapters=99 limiter=14 feedback=9 feedback_invocations=17 "
            "entries=13"
        )
        map_defines: tuple[str, ...] = ("TARGET_DUAL_CVTC",)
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
    return map_marker, map_defines, has_p3


def _run_can_harness(  # noqa: PLR0913
    target: runtime_targets.RuntimeTarget,
    fixture: bytes,
    rom_object: Path,
    objects: tuple[Path, Path],
    build_dir: Path,
    *,
    can_parsed: Mapping[str, map_switching_assembly.ParsedSource] | None,
    composed_image: bytes,
) -> str:
    telemetry_layout = target.telemetry_layout
    if telemetry_layout is None:
        raise VerificationError(f"{target.rom}: missing telemetry layout")
    can_source = _render_harness(target, "can_telemetry_harness.c", build_dir)
    can_defines: tuple[str, ...] = (
        (("TELEMETRY_TAIL_CHAIN",) if telemetry_layout.variant.endswith("-tail-chain") else ())
        + (
            (VQ37_MAP_HARNESS_BY_VARIANT[target.map_layout.variant][0],)
            if target.map_layout.variant in VQ37_MAP_HARNESS_BY_VARIANT
            else ()
        )
        + (("TARGET_JU66B",) if target.rom == "JU66B" else ())
        + (("MEASURE_CAN_TELEMETRY",) if target.rom in MEASURED_CAN_ROMS else ())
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
        objects,
        build_dir,
        "VQ_SH_ELF_CAN_TELEMETRY status=PASS "
        f"cases={expected_can_cases} entries=13 "
        "profiles=1 contexts=10 isr_rte=5",
        defines=can_defines,
        can_parsed=can_parsed,
        fixture=fixture,
        composed_image=composed_image,
    )
    if (
        target.rom in MEASURED_CAN_ROMS
        and f"VQ_SH_ELF_RUNTIME_CAN_COVERAGE status=PASS rom={target.rom} " not in can_output
    ):
        raise VerificationError(f"{target.rom} telemetry lacks its measured coverage terminal")
    return can_output


def _run_harnesses(  # noqa: PLR0913
    target: runtime_targets.RuntimeTarget,
    fixture: bytes,
    build_dir: Path,
    *,
    map_parsed: Mapping[str, map_switching_assembly.ParsedSource],
    composed_image: bytes,
    map_image: bytes | None = None,
    can_parsed: Mapping[str, map_switching_assembly.ParsedSource] | None = None,
    map_fixture: bytes | None = None,
) -> tuple[str, ...]:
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
    map_marker, map_defines, has_p3 = _map_harness_config(
        target, composed_image, map_image, build_dir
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
    markers.append(
        _run_can_harness(
            target,
            fixture,
            rom_object,
            (invoke, exception),
            build_dir,
            can_parsed=can_parsed,
            composed_image=composed_image,
        )
    )
    return tuple(markers)


def verify_target(
    rom: str,
    locks: runtime_targets.PayloadLocks,
    *,
    verbose: bool = False,
    emit: bool = True,
) -> RuntimeTargetResult:
    target = runtime_targets.load_runtime_target(rom)
    map_parsed = map_switching_assembly.validate_assembly_sources(target.map_layout)
    can_parsed = (
        can_telemetry_assembly.validate_assembly_sources(target.telemetry_layout)
        if target.telemetry_layout is not None
        else None
    )
    lines: list[str] = []
    with tempfile.TemporaryDirectory(prefix=f"vq-sh-elf-{rom.lower()}-") as directory:
        build_dir = Path(directory)
        map_blobs = _assemble_stage(
            StageAssembleRequest(
                label="map",
                layout=target.map_layout,
                parsed_by_unit=map_parsed,
                tracked=target.map_payloads,
                build_dir=build_dir,
                verbose=verbose,
                lines=lines,
            )
        )
        can_blobs = (
            _assemble_stage(
                StageAssembleRequest(
                    label="telemetry",
                    layout=target.telemetry_layout,
                    parsed_by_unit=can_parsed,
                    tracked=target.telemetry_payloads,
                    build_dir=build_dir,
                    verbose=verbose,
                    lines=lines,
                )
            )
            if target.telemetry_layout is not None and can_parsed is not None
            else {}
        )
        map_audit = map_switching_assembly.validate_instruction_semantics(
            target.map_layout, map_parsed, map_blobs
        )
        can_audit = (
            can_telemetry_assembly.validate_instruction_semantics(
                target.telemetry_layout, can_parsed, can_blobs
            )
            if target.telemetry_layout is not None and can_parsed is not None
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
            import verify_ignition_consumers  # noqa: PLC0415

            markers = (*markers, str(verify_ignition_consumers.verify(target, fixture, build_dir)))
        if getattr(target.map_layout, "variant", None) in SH7059_VARIANTS:
            import verify_sh7059_ram_test  # noqa: PLC0415

            markers = (
                *markers,
                str(
                    verify_sh7059_ram_test.verify(target, map_fixture, composition.data, build_dir)
                ),
            )
    lines.extend(markers)
    instructions = int(map_audit.instructions) + (
        0 if can_audit is None else int(can_audit.instructions)
    )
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
    return RuntimeTargetResult(
        rom=rom,
        instructions=instructions,
        dynamic_cases=dynamic_cases,
        lines=tuple(lines),
    )


def _verify_target_worker(
    rom: str,
    lock: runtime_targets.PayloadLocks,
    *,
    verbose: bool,
) -> RuntimeTargetResult:
    return verify_target(rom, lock, verbose=verbose, emit=False)


def verify(
    *,
    verbose: bool = False,
    roms: Sequence[str] = runtime_targets.RELOCATED_ROMS,
) -> list[RuntimeTargetResult]:
    locks = runtime_targets.load_payload_locks()
    rom_tuple = tuple(roms)
    if len(rom_tuple) > 1 and verify_target.__module__ == __name__:
        workers = min(len(rom_tuple), max(1, os.cpu_count() or 1))
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(_verify_target_worker, rom, locks[rom], verbose=verbose)
                for rom in rom_tuple
            ]
            results = [future.result() for future in futures]
        for item in results:
            for line in item["lines"]:
                print(line)
    else:
        results = [verify_target(rom, locks[rom], verbose=verbose) for rom in rom_tuple]
    print(
        "VQ_SH_ELF_RUNTIME_TARGETS status=PASS "
        f"targets={len(results)} "
        f"instructions={sum(item['instructions'] for item in results)} "
        f"dynamic_cases={sum(item['dynamic_cases'] for item in results)}"
    )
    return results


if __name__ == "__main__":
    verify(verbose="--verbose" in sys.argv[1:])
