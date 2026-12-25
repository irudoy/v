"""Verify exact JK08A (7MFK) Live Tuning (`LTCF` v1) instructions with GNU SH-2E tools.

Independently assembles all three Live Tuning SH-2E units (`hooks`, `wrappers`,
`protocol`), checks byte-for-byte identity against `patches/live_tuning/live-tuning-payloads.toml`
and the SHA-locked 5-layer composition, validates assembly sources and instruction
semantics, runs `live_tuning_harness.c` in GNU `sh-elf-run` with
`VQ_SH_HIGH_RAM_BASE=0x01000000` (zero ROM RAM-literal relocation, zero
instruction mutation), verifies PC-trace opcode parity, 100% entry coverage
(all 27 code entries), >= 95% instruction coverage, and 3 dedicated `VQ_SH_IRQ_*`
IRQ-boundary atomicity passes.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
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

import verify_can_telemetry  # noqa: E402
import verify_map_switching as base_verifier  # noqa: E402
from _verify_live_tuning_fixture import (  # noqa: E402
    LT_HELPERS_ASM,
    PROTECTED_UNSTUBBED_RANGES,
    STUB_COLD_CALLS,
    STUB_LOG,
    STUB_MAIN_CALLS,
    STUB_SLE1_CALLS,
    STUB_SLE1_REGS,
    STUB_STARTUP_CALLS,
    STUB_WARM_CALLS,
    VerificationError,
    _assemble_stub,
    _assert_unstubbed_regions_intact,
    _clean_simulator_env,
    _elf_symbol_address,
    _expected_post_unmask_pc,
    _find_statement_pc,
    _install_stubs,
    _run_irq_atomicity_passes,
)
from elf_storage_layout import ELFStorageError, require_separate_storage  # noqa: E402

from patches.live_tuning import live_tuning_assembly, live_tuning_compose, live_tuning_layout  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from patches.map_switching import map_switching_assembly

__all__ = [
    "HARNESS_SOURCE",
    "LT_HELPERS_ASM",
    "MIN_INSTRUCTION_COVERAGE",
    "MIN_UNIT_COVERAGE",
    "PROTECTED_UNSTUBBED_RANGES",
    "STARTUP_CHAIN_ENTRIES",
    "STUB_COLD_CALLS",
    "STUB_LOG",
    "STUB_MAIN_CALLS",
    "STUB_SLE1_CALLS",
    "STUB_SLE1_REGS",
    "STUB_STARTUP_CALLS",
    "STUB_WARM_CALLS",
    "WARM_REINIT_COLD_BODY_PC",
    "WARM_REINIT_DIRECT_BRANCH_PC",
    "WARM_REINIT_TARGET_PC",
    "VerificationError",
    "_assemble_stub",
    "_assert_unstubbed_regions_intact",
    "_clean_simulator_env",
    "_elf_symbol_address",
    "_expected_post_unmask_pc",
    "_find_statement_pc",
    "_install_stubs",
    "_run_irq_atomicity_passes",
    "assemble_all_units",
    "main",
    "verify",
]

HARNESS_SOURCE = TOOL_DIR / "live_tuning_harness.c"
MIN_INSTRUCTION_COVERAGE = 0.95
MIN_UNIT_COVERAGE = {
    "hooks": 1.00,
    "wrappers": 0.98,
    "protocol": 0.96,
}

# Map Switching startup_wrapper (0x000D22A0) warm-reinit branch addresses:
# 0x000D22A8: bt 0x000D22C8 (@r15 direct match)
# 0x000D22AA..0x000D22AE: @(4,r15) fallback check
# 0x000D22B0: cold-boot path
# 0x000D22C8: startup_warm_reinit target
WARM_REINIT_DIRECT_BRANCH_PC = 0x000D22A8
WARM_REINIT_COLD_BODY_PC = 0x000D22B0
WARM_REINIT_TARGET_PC = 0x000D22C8

STARTUP_CHAIN_ENTRIES = {
    "lt_startup_wrapper": 0x000DA300,
    "ri_startup_wrapper": 0x000D8100,
    "telemetry_startup_wrapper": 0x000D42F0,
    "lc_startup_wrapper": 0x000D38A0,
    "ms_startup_wrapper": 0x000D22A0,
}


def assemble_all_units(
    layout: live_tuning_layout.Layout,
    parsed_by_unit: Mapping[str, map_switching_assembly.ParsedSource],
    build_dir: Path,
    *,
    verbose: bool = False,
) -> dict[str, bytes]:
    tracked = live_tuning_assembly.load_payloads(layout)
    assembled: dict[str, bytes] = {}
    for unit in layout.assembly_units:
        blob = base_verifier.assemble_unit(unit, parsed_by_unit[unit.key], build_dir)
        digest = hashlib.sha256(blob).hexdigest()
        if blob != tracked[unit.key]:
            first = next(
                idx
                for idx, (a, b) in enumerate(zip(blob, tracked[unit.key], strict=True))
                if a != b
            )
            raise VerificationError(
                f"{unit.key}: GNU sh-elf-as output differs from tracked payload at "
                f"{unit.span.start + first:#010x}"
            )
        if digest != unit.expected_sha256:
            raise VerificationError(f"{unit.key}: GNU SHA-256 {digest} != {unit.expected_sha256}")
        assembled[unit.key] = blob
        if verbose:
            print(f"assembled {unit.key}: {len(blob)} bytes sha256={digest}")
    return assembled


def _build_live_tuning_elves(fixture_bytes: bytes, build_dir: Path) -> tuple[Path, Path]:
    fixture_path = build_dir / "live-tuning.sim-fixture"
    rom_obj = build_dir / "live-tuning-rom.o"
    fixture_path.write_bytes(fixture_bytes)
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

    helpers_src = build_dir / "lt_helpers.s"
    helpers_obj = build_dir / "lt_helpers.o"
    helpers_src.write_text(LT_HELPERS_ASM, encoding="utf-8")
    base_verifier.run_command(
        [
            base_verifier.AS,
            "--big",
            "--isa=sh2e",
            "--fatal-warnings",
            "-o",
            str(helpers_obj),
            str(helpers_src),
        ]
    )

    elf_path = build_dir / "live_tuning_harness.elf"
    irq_elf_path = build_dir / "live_tuning_irq_atom.elf"
    common_gcc = [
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
    ]
    base_verifier.run_command(
        [*common_gcc, "-o", str(elf_path), str(HARNESS_SOURCE), str(helpers_obj), str(rom_obj)],
        timeout=120,
    )
    base_verifier.run_command(
        [
            *common_gcc,
            "-DLT_IRQ_ATOM_TEST",
            "-o",
            str(irq_elf_path),
            str(HARNESS_SOURCE),
            str(helpers_obj),
            str(rom_obj),
        ],
        timeout=120,
    )
    for elf in (elf_path, irq_elf_path):
        try:
            require_separate_storage(elf, ((base_verifier.TEST_RAM_BASE, 65536),))
        except (ELFStorageError, OSError) as error:
            raise VerificationError(f"ELF storage separation ({elf.name}): {error}") from error
    return elf_path, irq_elf_path


def _run_live_tuning_harness(
    elf_path: Path,
    layout: live_tuning_layout.Layout,
    build_dir: Path,
    *,
    verbose: bool,
) -> tuple[str, int, Path]:
    # Trace all 3 Live Tuning units, non-exec data/reserved ROM
    # (0x000DBF00..0x000DC400), and all 5 startup chain wrappers
    # (including 0x000D22A0..0x000D2300 for warm-reinit @r15 verification).
    trace_path = build_dir / "live_tuning.pc-trace"
    trace_ranges = ",".join(
        (
            f"{layout.owned_rom.start:x}:{layout.configuration.start:x}",
            f"{layout.configuration.start:x}:{layout.owned_rom.end:x}",
            "d22a0:d2300",
            "d38a0:d38fc",
            "d42f0:d4340",
            "d8100:d8130",
        )
    )
    env = _clean_simulator_env(
        VQ_SH_HIGH_RAM_BASE=f"{base_verifier.TEST_RAM_BASE:#x}",
        VQ_SH_PC_TRACE_FILE=str(trace_path),
        VQ_SH_PC_TRACE_FORMAT="v1",
        VQ_SH_PC_TRACE_RANGES=trace_ranges,
    )
    before_elf = elf_path.read_bytes()
    proc = subprocess.run(  # noqa: S603
        [
            base_verifier.RUN,
            f"--memory-region={base_verifier.TEST_RAM_BASE:#x},64k",
            str(elf_path),
        ],
        capture_output=True,
        text=True,
        timeout=180,
        env=env,
        check=False,
    )
    run_out = proc.stdout + proc.stderr
    if elf_path.read_bytes() != before_elf:
        raise VerificationError("live_tuning_harness.elf changed during execution")
    if proc.returncode != 0:
        tail = ""
        if trace_path.exists():
            lines = trace_path.read_text(encoding="utf-8", errors="replace").splitlines()
            tail = "\nLast PC trace lines:\n" + "\n".join(lines[-25:])
        raise VerificationError(f"sh-elf-run exited {proc.returncode}:\n{run_out.strip()}{tail}")
    if verbose:
        print(run_out.strip())

    match = re.search(
        r"^VQ_SH_ELF_LIVE_TUNING status=PASS cases=([1-9][0-9]*)$",
        run_out,
        re.MULTILINE,
    )
    if not match:
        raise VerificationError(f"simulator harness missing PASS marker:\n{run_out}")
    return run_out, int(match.group(1)), trace_path


def _validate_trace_record_address(
    pc: int,
    opcode: int,
    layout: live_tuning_layout.Layout,
    composition_data: bytes,
    insn_by_pc: dict[int, tuple[str, map_switching_assembly.SourceStatement]],
) -> None:
    if 0 <= pc < len(composition_data) - 1:
        expected_op = int.from_bytes(composition_data[pc : pc + 2], "big")
        if opcode != expected_op:
            raise VerificationError(
                f"opcode mismatch at {pc:#010x}: sim={opcode:#06x} rom={expected_op:#06x}"
            )
    if layout.configuration.start <= pc < layout.owned_rom.end:
        raise VerificationError(
            f"executed non-executable Live Tuning ROM data/reserved address: {pc:#010x}"
        )
    if layout.owned_rom.start <= pc < layout.configuration.start and pc not in insn_by_pc:
        raise VerificationError(
            f"executed non-instruction address inside Live Tuning ROM: {pc:#010x}"
        )


def _walk_live_tuning_trace(
    trace_records: list[tuple[int, int, int]],
    layout: live_tuning_layout.Layout,
    composition_data: bytes,
    insn_by_pc: dict[int, tuple[str, map_switching_assembly.SourceStatement]],
    delayed_transfers: set[int],
) -> set[int]:
    delay_slot_pcs = {pc + 2 for pc in delayed_transfers}
    executed_pcs: set[int] = set()
    warm_direct_hits = 0
    warm_fallback_hits = 0
    for idx, (pc, opcode, delay) in enumerate(trace_records):
        _validate_trace_record_address(pc, opcode, layout, composition_data, insn_by_pc)
        if pc in delayed_transfers:
            if idx + 1 >= len(trace_records):
                raise VerificationError(f"delayed transfer at {pc:#010x} missing traced delay slot")
            next_pc, _next_op, next_delay = trace_records[idx + 1]
            if next_pc != pc + 2 or next_delay != 1:
                raise VerificationError(
                    f"delayed transfer at {pc:#010x} expected delay slot "
                    f"{pc + 2:#010x} with delay=1, got {next_pc:#010x} delay={next_delay}"
                )
        if pc in delay_slot_pcs and delay != 1:
            raise VerificationError(
                f"delay-slot address {pc:#010x} executed with delay={delay} (expected 1)"
            )
        if idx > 0 and pc == WARM_REINIT_TARGET_PC:
            if trace_records[idx - 1][0] == WARM_REINIT_DIRECT_BRANCH_PC:
                warm_direct_hits += 1
            else:
                warm_fallback_hits += 1
        executed_pcs.add(pc)

    if (
        WARM_REINIT_COLD_BODY_PC not in executed_pcs
        or warm_direct_hits < 1
        or warm_fallback_hits != 0
    ):
        raise VerificationError(
            f"startup chain warm-reinit @r15 verification failed: "
            f"cold_seen={WARM_REINIT_COLD_BODY_PC in executed_pcs} "
            f"warm_direct={warm_direct_hits} warm_fallback={warm_fallback_hits}"
        )
    return executed_pcs


def _check_live_tuning_coverage(
    layout: live_tuning_layout.Layout,
    insn_by_pc: dict[int, tuple[str, map_switching_assembly.SourceStatement]],
    executed_pcs: set[int],
    *,
    cases: int,
    verbose: bool,
) -> tuple[int, int, int]:
    covered_entries = [region.key for region in layout.code_regions if region.entry in executed_pcs]
    missing_entries = [
        f"{region.key}@{region.entry:#010x}"
        for region in layout.code_regions
        if region.entry not in executed_pcs
    ]
    if missing_entries:
        raise VerificationError(f"unexecuted Live Tuning entries: {', '.join(missing_entries)}")
    missing_startup = [
        f"{name}@{addr:#010x}"
        for name, addr in STARTUP_CHAIN_ENTRIES.items()
        if addr not in executed_pcs
    ]
    if missing_startup:
        raise VerificationError(
            f"unexecuted 5-layer startup chain entries: {', '.join(missing_startup)}"
        )

    total_insns = len(insn_by_pc)
    covered_insns = sum(1 for pc in insn_by_pc if pc in executed_pcs)
    coverage_ratio = covered_insns / total_insns if total_insns else 0.0
    unit_failures: list[str] = []
    if verbose:
        print(
            f"PC trace coverage: {covered_insns}/{total_insns} instructions "
            f"({100.0 * coverage_ratio:.1f}%), "
            f"all {len(layout.code_regions)} entries executed, cases={cases}"
        )
    for unit in layout.assembly_units:
        u_pcs = [pc for pc, (uk, _) in insn_by_pc.items() if uk == unit.key]
        u_miss = sorted(pc for pc in u_pcs if pc not in executed_pcs)
        u_cov = len(u_pcs) - len(u_miss)
        u_ratio = u_cov / len(u_pcs) if u_pcs else 0.0
        floor = MIN_UNIT_COVERAGE[unit.key]
        if verbose:
            print(
                f"  unit={unit.key}: {u_cov}/{len(u_pcs)} "
                f"({100.0 * u_ratio:.1f}%, floor {100.0 * floor:.0f}%)"
            )
            for pc in u_miss:
                print(f"    uncovered {pc:#010x}: {insn_by_pc[pc][1].text}")
        if u_ratio < floor:
            miss_preview = ", ".join(f"{pc:#010x}" for pc in u_miss[:10])
            unit_failures.append(
                f"{unit.key}: {u_cov}/{len(u_pcs)} ({100.0 * u_ratio:.1f}%) < "
                f"{100.0 * floor:.0f}% (uncovered: {miss_preview})"
            )

    if unit_failures:
        raise VerificationError(
            "Live Tuning per-unit instruction coverage below floor: " + "; ".join(unit_failures)
        )
    if coverage_ratio < MIN_INSTRUCTION_COVERAGE:
        raise VerificationError(
            f"Live Tuning instruction coverage {covered_insns}/{total_insns} "
            f"({100.0 * coverage_ratio:.1f}%) is below {100.0 * MIN_INSTRUCTION_COVERAGE:.0f}%"
        )
    return total_insns, covered_insns, len(covered_entries)


def verify(*, verbose: bool = False, check_toolchain: bool = True) -> dict[str, object]:
    if check_toolchain:
        base_verifier.require_toolchain_version()

    layout = live_tuning_layout.load_layout()
    parsed = live_tuning_assembly.validate_assembly_sources(layout)
    verify_can_telemetry.require_no_hcan_mailbox_movl(parsed)

    with tempfile.TemporaryDirectory(prefix="vq-sh-elf-lt-") as tmp:
        build_dir = Path(tmp)
        assembled = assemble_all_units(layout, parsed, build_dir, verbose=verbose)
        live_tuning_assembly.validate_instruction_semantics(layout, parsed, assembled)

        composition = live_tuning_compose.compose(layout=layout, blobs=assembled)
        if composition.sha256 != layout.expected_composition_sha256:
            raise VerificationError(
                f"composition SHA-256 {composition.sha256} != {layout.expected_composition_sha256}"
            )
        for unit in layout.assembly_units:
            if composition.data[unit.span.start : unit.span.end] != assembled[unit.key]:
                raise VerificationError(f"composition differs from GNU-assembled unit {unit.key}")

        # Build simulator fixture with ZERO RAM-literal relocation.
        fixture = bytearray(composition.data)
        stub_count = _install_stubs(fixture, build_dir)
        fixture_bytes = bytes(fixture)
        _assert_unstubbed_regions_intact(fixture_bytes, composition.data, layout)

        elf_path, irq_elf_path = _build_live_tuning_elves(fixture_bytes, build_dir)
        run_out, cases, trace_path = _run_live_tuning_harness(
            elf_path, layout, build_dir, verbose=verbose
        )

        common = live_tuning_assembly.common
        insn_by_pc: dict[int, tuple[str, map_switching_assembly.SourceStatement]] = {}
        delayed_transfers: set[int] = set()
        for unit in layout.assembly_units:
            for st in parsed[unit.key].statements:
                if st.kind == "instruction":
                    insn_by_pc[st.address] = (unit.key, st)
                    if common._mnemonic(st) in common.DELAYED_CONTROL_MNEMONICS:  # noqa: SLF001
                        delayed_transfers.add(st.address)

        trace_records = base_verifier.read_pc_trace(trace_path)
        executed_pcs = _walk_live_tuning_trace(
            trace_records, layout, composition.data, insn_by_pc, delayed_transfers
        )
        total_insns, covered_insns, covered_entries_count = _check_live_tuning_coverage(
            layout, insn_by_pc, executed_pcs, cases=cases, verbose=verbose
        )
        irq_passes = _run_irq_atomicity_passes(
            irq_elf_path, parsed["protocol"], build_dir, verbose=verbose
        )

        return {
            "composition_sha256": composition.sha256,
            "instruction_count": total_insns,
            "covered_instructions": covered_insns,
            "entries": len(layout.code_regions),
            "covered_entries": covered_entries_count,
            "cases": cases,
            "irq_atomicity_passes": len(irq_passes),
            "stub_count": stub_count,
            "output": run_out.strip(),
        }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    result = verify(verbose=args.verbose)
    print(
        f"VQ_SH_ELF_LIVE_TUNING_GATE status=PASS "
        f"instructions={result['covered_instructions']}/{result['instruction_count']} "
        f"entries={result['covered_entries']}/{result['entries']} "
        f"cases={result['cases']} "
        f"irq_passes={result['irq_atomicity_passes']} "
        f"sha256={result['composition_sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
