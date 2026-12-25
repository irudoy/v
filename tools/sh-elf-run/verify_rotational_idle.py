"""Verify exact JK08A Rotational Idle instructions with GNU SH-2E tools.

Binds every Rotational Idle assembly unit to an independently GNU-assembled
blob and the SHA-locked composition, applies only documented simulator-only
RAM literal relocations and stock-function stubs without altering any
instruction byte under test, compiles and runs rotational_idle_harness.c in
GNU sh-elf-run, and verifies full execution of all twelve Rotational Idle code
entries and their instruction spans.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

TOOL_DIR = Path(__file__).resolve().parent
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))

ROOT = TOOL_DIR.parents[1]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import verify_can_telemetry as ct_verifier  # noqa: E402
import verify_map_switching as base_verifier  # noqa: E402
from elf_storage_layout import ELFStorageError, require_separate_storage  # noqa: E402

from patches.can_telemetry import can_telemetry_assembly, can_telemetry_layout  # noqa: E402
from patches.launch_control import launch_control_assembly, launch_control_layout  # noqa: E402
from patches.map_switching import map_switching_assembly, map_switching_layout  # noqa: E402
from patches.rotational_idle import (  # noqa: E402
    rotational_idle_assembly,
    rotational_idle_compose,
    rotational_idle_layout,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

HARNESS_SOURCE = TOOL_DIR / "rotational_idle_harness.c"
COMPOSED_STARTUP_HARNESS_SOURCE = TOOL_DIR / "composed_startup_harness.c"
STUB_LOG = 0x0100FE00
S30_FLAGS_ALIAS = 0x010099C4
S30_VAL_ALIAS = 0x01009925
IAVL_WORDS_ALIAS = 0x01005708
ISC_FB_ALIAS = 0x01001230
ISC_ACC_ALIAS = 0x0100121E
ISC_RATCHET_ALIAS = 0x010013F7
ISC_LOOKUP_ALIAS = 0x01001722
ISC_LEARN_PERMIT_ALIAS = 0x01002491


class VerificationError(RuntimeError):
    """Raised when the Rotational Idle executable gate fails."""


def _assemble_stub(addr: int, asm_text: str, build_dir: Path, name: str) -> bytes:
    src = build_dir / f"{name}.s"
    obj = build_dir / f"{name}.o"
    raw = build_dir / f"{name}.bin"
    pad = addr & 3
    prefix = ".section .text\n" + (".word 0x0009\n" if pad == 2 else "")
    src.write_text(prefix + asm_text + "\n", encoding="utf-8")
    base_verifier.run_command(
        [base_verifier.AS, "--big", "--isa=sh2e", "--fatal-warnings", "-o", str(obj), str(src)]
    )
    base_verifier.run_command(
        [base_verifier.OBJCOPY, "-O", "binary", "-j", ".text", str(obj), str(raw)]
    )
    return raw.read_bytes()[pad:]


def _install_stubs(fixture: bytearray, build_dir: Path) -> int:
    """Install documented simulator-only stock/chained stubs at call targets."""
    stubs = {
        # 0x000D42F0: CAN telemetry startup chain -> increment STUB_STARTUP_CALLS
        0x000D42F0: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x00:#x}
        """,
        # 0x000D3860: Rolling Launch periodic chain -> increment STUB_PERIODIC_CALLS
        0x000D3860: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x04:#x}
        """,
        # 0x00047732: stock opening_area_upper_builder task -> increment STUB_AIR_CALLS
        0x00047732: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x08:#x}
        """,
        # 0x0005C910: stock STFT publisher -> record seen S30 flags/val and count
        0x0005C910: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov.l 2f, r2
            mov.b @r2, r0
            extu.b r0, r0
            mov.l r0, @(4, r1)
            mov.l 3f, r2
            mov.b @r2, r0
            extu.b r0, r0
            mov.l r0, @(8, r1)
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x0C:#x}
        2:  .long {S30_FLAGS_ALIAS:#x}
        3:  .long {S30_VAL_ALIAS:#x}
        """,
        # 0x00058740: stock LTFT permit producer -> count and return 1
        0x00058740: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov #1, r0
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x18:#x}
        """,
        # 0x00054134: stock IAVL task -> count and mutate IAVL word to 0xDEADBEEF
        0x00054134: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov.l 2f, r1
            mov.l 3f, r0
            mov.l r0, @r1
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x1C:#x}
        2:  .long {IAVL_WORDS_ALIAS:#x}
        3:  .long 0xDEADBEEF
        """,
        # 0x0002A892: stock primary ignition consumer -> count and record r4
        0x0002A892: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov.l r4, @(4, r1)
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x20:#x}
        """,
        # 0x000D3EA0: Rolling Launch ignition adapter -> count and record r4
        0x000D3EA0: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov.l r4, @(4, r1)
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x28:#x}
        """,
        # 0x000D41E0: Rolling Launch feedback arbiter -> count
        0x000D41E0: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x30:#x}
        """,
        # 0x00054D3E: stock injector duration helper -> count and record r4
        0x00054D3E: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov.l r4, @(4, r1)
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x34:#x}
        """,
        # 0x00044910: stock live ISC integrator -> count and mutate all 4 cells
        0x00044910: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov.l 2f, r1
            mov.w 6f, r0
            mov.w r0, @r1
            mov.l 3f, r1
            mov.w 7f, r0
            mov.w r0, @r1
            mov.l 4f, r1
            mov #-102, r0
            mov.b r0, @r1
            mov.l 5f, r1
            mov #-68, r0
            mov.b r0, @r1
            rts
            nop
            .align 2
        6:  .word 0x1234
        7:  .word 0x5678
            .align 4
        1:  .long {STUB_LOG + 0x3C:#x}
        2:  .long {ISC_FB_ALIAS:#x}
        3:  .long {ISC_ACC_ALIAS:#x}
        4:  .long {ISC_RATCHET_ALIAS:#x}
        5:  .long {ISC_LOOKUP_ALIAS:#x}
        """,
        # 0x00044408: stock learned ISC task wrapper -> count passthrough
        0x00044408: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x40:#x}
        """,
        # 0x00043BF4: stock learned ISC condition evaluator -> count and set permit bit6
        0x00043BF4: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov.l 2f, r2
            mov.b @r2, r0
            or #0x40, r0
            mov.b r0, @r2
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x44:#x}
        2:  .long {ISC_LEARN_PERMIT_ALIAS:#x}
        """,
        # 0x00043E62: stock learned ISC offset updater -> count and record seen permit byte
        0x00043E62: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov.l 2f, r2
            mov.b @r2, r0
            extu.b r0, r0
            mov.l r0, @(4, r1)
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x48:#x}
        2:  .long {ISC_LEARN_PERMIT_ALIAS:#x}
        """,
    }
    for addr, text in stubs.items():
        code = _assemble_stub(addr, text, build_dir, f"stub_{addr:08x}")
        fixture[addr : addr + len(code)] = code
    return len(stubs)


def assemble_all_units(
    layout: rotational_idle_layout.Layout,
    parsed_by_unit: dict[str, map_switching_assembly.ParsedSource],
    build_dir: Path,
    *,
    verbose: bool = False,
) -> dict[str, bytes]:
    tracked = rotational_idle_assembly.load_payloads(layout)
    assembled: dict[str, bytes] = {}
    for unit in layout.assembly_units:
        blob = base_verifier.assemble_unit(unit, parsed_by_unit[unit.key], build_dir)
        digest = hashlib.sha256(blob).hexdigest()
        if blob != tracked[unit.key]:
            raise VerificationError(
                f"{unit.key}: GNU sh-elf-as output differs from tracked payload"
            )
        if digest != unit.expected_sha256:
            raise VerificationError(f"{unit.key}: GNU SHA-256 {digest} != {unit.expected_sha256}")
        assembled[unit.key] = blob
        if verbose:
            print(f"assembled {unit.key}: {len(blob)} bytes sha256={digest}")
    return assembled


def verify_composed_startup_chain(
    composition_data: bytes,
    ms_parsed: dict[str, map_switching_assembly.ParsedSource],
    ri_parsed: dict[str, map_switching_assembly.ParsedSource],
    build_dir: Path,
    *,
    verbose: bool = False,
) -> None:
    """Execute the full 4-layer JK08A startup chain (RI -> CT -> LC -> MS ->
    eeprom_warm_sync) from real stock 0x00027C42 and verify warm reinit and
    cold boot with zero stubs between the four startup wrappers."""
    lc_parsed = launch_control_assembly.validate_assembly_sources(
        launch_control_layout.load_layout()
    )
    ct_parsed = can_telemetry_assembly.validate_assembly_sources(can_telemetry_layout.load_layout())

    fixture = bytearray(composition_data)
    base_verifier.relocate_assembly_ram_literals(fixture, ms_parsed, keep_mmio=True)
    base_verifier.relocate_assembly_ram_literals(fixture, lc_parsed)
    ct_verifier.relocate_telemetry_ram_literals(fixture, ct_parsed)
    base_verifier.relocate_assembly_ram_literals(fixture, ri_parsed)
    base_verifier.install_warm_reinit_fixture(fixture)

    stubs = {
        # 0x0002C648: stock initializer -> increment STUB_STOCK_INIT
        0x0002C648: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x00:#x}
        """,
        # 0x000D7210: eeprom_boot_restore (cold boot only) -> count & return slot 2
        0x000D7210: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov #2, r0
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x04:#x}
        """,
        # 0x000D3660: limiter_commit -> count & record r4
        0x000D3660: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov.l r4, @(4, r1)
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x08:#x}
        """,
    }
    for addr, text in stubs.items():
        code = _assemble_stub(addr, text, build_dir, f"composed_stub_{addr:08x}")
        fixture[addr : addr + len(code)] = code

    fixture_path = build_dir / "composed-startup.sim-fixture"
    rom_obj = build_dir / "composed-startup-rom.o"
    fixture_path.write_bytes(bytes(fixture))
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
            str(fixture_path),
            str(rom_obj),
        ]
    )

    invoke_obj = build_dir / "invoke.o"
    elf_path = build_dir / "composed_startup_harness.elf"
    base_verifier.run_command(
        [
            base_verifier.GCC,
            "-m2e",
            "-mb",
            "-std=c11",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            f"-Wl,-Ttext-segment={base_verifier.DRIVER_TEXT_BASE:#x}",
            "-Wl,--section-start=.rom=0",
            "-o",
            str(elf_path),
            str(COMPOSED_STARTUP_HARNESS_SOURCE),
            str(invoke_obj),
            str(rom_obj),
        ],
        timeout=120,
    )
    try:
        require_separate_storage(elf_path, ((base_verifier.TEST_RAM_BASE, 65536),))
    except (ELFStorageError, OSError) as error:
        raise VerificationError(f"composed startup ELF storage: {error}") from error

    trace_path = build_dir / "composed_startup.pc-trace"
    trace_ranges = "d22a0:d2300,d38a0:d38fc,d42f0:d4340,d7330:d73c0,d8100:d8130"
    env = {
        **os.environ,
        "VQ_SH_PC_TRACE_FILE": str(trace_path),
        "VQ_SH_PC_TRACE_FORMAT": "v1",
        "VQ_SH_PC_TRACE_RANGES": trace_ranges,
    }
    result = base_verifier.run_command(
        [base_verifier.RUN, f"--memory-region={base_verifier.TEST_RAM_BASE:#x},64k", str(elf_path)],
        timeout=120,
        env=env,
    )
    run_out = result.stdout + result.stderr
    if verbose:
        print(run_out.strip())
    if "VQ_SH_ELF_COMPOSED_STARTUP status=PASS" not in run_out:
        raise VerificationError(f"composed startup harness failed:\n{run_out}")

    trace_records = base_verifier.read_pc_trace(trace_path)
    executed_pcs = set()
    for pc, opcode, _delay in trace_records:
        expected_op = int.from_bytes(composition_data[pc : pc + 2], "big")
        if opcode != expected_op:
            raise VerificationError(
                f"composed startup opcode mismatch at {pc:#010x}: "
                f"sim={opcode:#06x} rom={expected_op:#06x}"
            )
        executed_pcs.add(pc)
    required_entries = {
        "ri_startup_wrapper": 0x000D8100,
        "telemetry_startup_wrapper": 0x000D42F0,
        "lc_startup_wrapper": 0x000D38A0,
        "ms_startup_wrapper": 0x000D22A0,
        "eeprom_warm_sync": 0x000D7330,
    }
    missing = [
        f"{name}@{addr:#010x}"
        for name, addr in required_entries.items()
        if addr not in executed_pcs
    ]
    if missing:
        raise VerificationError(f"composed startup chain missed entries: {', '.join(missing)}")


def _verify_rotational_idle_trace(
    trace_path: Path,
    layout: rotational_idle_layout.Layout,
    parsed: dict[str, map_switching_assembly.ParsedSource],
    composition_data: bytes,
    *,
    verbose: bool,
) -> tuple[int, int]:
    trace_records = base_verifier.read_pc_trace(trace_path)
    executed_pcs: set[int] = set()
    for pc, opcode, _delay in trace_records:
        if layout.owned_rom.start <= pc < layout.owned_rom.end:
            expected_op = int.from_bytes(composition_data[pc : pc + 2], "big")
            if opcode != expected_op:
                raise VerificationError(
                    f"opcode mismatch at {pc:#010x}: sim={opcode:#06x} rom={expected_op:#06x}"
                )
            executed_pcs.add(pc)
    missing_entries = [
        f"{region.key}@{region.entry:#010x}"
        for region in layout.code_regions
        if region.entry not in executed_pcs
    ]
    if missing_entries:
        raise VerificationError(f"unexecuted Rotational Idle entries: {', '.join(missing_entries)}")
    total_insns = sum(
        1
        for parsed_unit in parsed.values()
        for st in parsed_unit.statements
        if st.kind == "instruction"
    )
    covered_insns = sum(
        1
        for parsed_unit in parsed.values()
        for st in parsed_unit.statements
        if st.kind == "instruction" and st.address in executed_pcs
    )
    if verbose:
        print(
            f"PC trace coverage: {covered_insns}/{total_insns} instructions "
            f"({100.0 * covered_insns / total_insns:.1f}%), "
            f"all {len(layout.code_regions)} entries executed"
        )
    return covered_insns, total_insns


def verify(*, verbose: bool = False, check_toolchain: bool = True) -> dict[str, object]:
    if check_toolchain:
        base_verifier.require_toolchain_version()
    layout = rotational_idle_layout.load_layout()
    parsed = rotational_idle_assembly.validate_assembly_sources(layout)
    ms_layout = map_switching_layout.load_layout()
    ms_parsed = map_switching_assembly.validate_assembly_sources(ms_layout)

    with tempfile.TemporaryDirectory(prefix="vq-sh-elf-ri-") as tmp:
        build_dir = Path(tmp)
        assembled = assemble_all_units(layout, parsed, build_dir, verbose=verbose)
        composition = rotational_idle_compose.compose(layout=layout, blobs=assembled)
        if composition.sha256 != layout.expected_composition_sha256:
            raise VerificationError(
                f"composition SHA-256 {composition.sha256} != {layout.expected_composition_sha256}"
            )

        fixture = bytearray(composition.data)
        # Relocate high RAM literals for both Rotational Idle and the live Map Switching
        # MSCF v2 helpers (cf_validate_cfg_local, cf_stationary_live, cf_accel_pressed).
        ri_relocated = base_verifier.relocate_assembly_ram_literals(fixture, parsed)
        ms_relocated = base_verifier.relocate_assembly_ram_literals(fixture, ms_parsed)
        stub_count = _install_stubs(fixture, build_dir)

        fixture_path = build_dir / "rotational-idle.sim-fixture"
        rom_obj = build_dir / "rotational-idle-rom.o"
        fixture_path.write_bytes(bytes(fixture))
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
                str(fixture_path),
                str(rom_obj),
            ]
        )

        invoke_obj = build_dir / "invoke.o"
        elf_path = build_dir / "rotational_idle_harness.elf"
        base_verifier.run_command(
            [
                base_verifier.AS,
                "--big",
                "--isa=sh2e",
                "--fatal-warnings",
                "-o",
                str(invoke_obj),
                str(TOOL_DIR / "invoke.s"),
            ]
        )
        base_verifier.run_command(
            [
                base_verifier.GCC,
                "-m2e",
                "-mb",
                "-std=c11",
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                f"-Wl,-Ttext-segment={base_verifier.DRIVER_TEXT_BASE:#x}",
                "-Wl,--section-start=.rom=0",
                "-o",
                str(elf_path),
                str(HARNESS_SOURCE),
                str(invoke_obj),
                str(rom_obj),
            ],
            timeout=120,
        )
        try:
            require_separate_storage(elf_path, ((base_verifier.TEST_RAM_BASE, 65536),))
        except (ELFStorageError, OSError) as error:
            raise VerificationError(f"ELF storage separation: {error}") from error

        trace_path = build_dir / "rotational_idle.pc-trace"
        env = {
            **os.environ,
            "VQ_SH_PC_TRACE_FILE": str(trace_path),
            "VQ_SH_PC_TRACE_FORMAT": "v1",
            "VQ_SH_PC_TRACE_RANGES": f"{layout.owned_rom.start:x}:{layout.owned_rom.end:x}",
        }
        result = base_verifier.run_command(
            [
                base_verifier.RUN,
                f"--memory-region={base_verifier.TEST_RAM_BASE:#x},64k",
                str(elf_path),
            ],
            timeout=120,
            env=env,
        )
        run_out = result.stdout + result.stderr
        if verbose:
            print(run_out.strip())
        if "VQ_SH_ELF_ROTATIONAL_IDLE status=PASS" not in run_out:
            raise VerificationError(f"simulator harness failed:\n{run_out}")

        covered_insns, total_insns = _verify_rotational_idle_trace(
            trace_path, layout, parsed, composition.data, verbose=verbose
        )
        verify_composed_startup_chain(
            composition.data, ms_parsed, parsed, build_dir, verbose=verbose
        )

        return {
            "composition_sha256": composition.sha256,
            "instruction_count": composition.instruction_count,
            "covered_instructions": covered_insns,
            "total_instructions": total_insns,
            "code_entry_count": composition.code_entry_count,
            "ri_relocated": ri_relocated,
            "ms_relocated": ms_relocated,
            "stub_count": stub_count,
            "output": run_out.strip(),
        }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    result = verify(verbose=args.verbose)
    print(
        f"VQ_SH_ELF_ROTATIONAL_IDLE_GATE status=PASS "
        f"instructions={result['instruction_count']} "
        f"entries={result['code_entry_count']} "
        f"sha256={result['composition_sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
