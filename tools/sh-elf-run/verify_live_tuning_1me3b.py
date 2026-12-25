"""Verify exact 1ME3B (SH7059 VQ37VHR) Live Tuning (`LTCF` v1) with GNU SH-2E tools.

Independently assembles all three 1ME3B Live Tuning SH-2E units (`hooks`,
`wrappers`, `protocol`), checks byte-for-byte identity against
`patches/live_tuning/live-tuning-1me3b-payloads.toml` and the SHA-locked 2-layer
(`MSCF` v2 + `Live Tuning`) 1.5 MiB composition, validates assembly sources
and instruction semantics (including zero 32-bit `mov.l` accesses across
HCAN-II `0xFFFFD800..0xFFFFDDFF`), runs `live_tuning_1me3b_harness.c` in GNU
`sh-elf-run` with `VQ_SH_HIGH_RAM_BASE=0x01000000` and
`VQ_SH_M95320_BASE=0x01010000` (zero ROM RAM-literal relocation, zero
instruction mutation; flat 64 KiB high-RAM alias because `sh7059-mmio`
intentionally bus-faults `0xFFFFC000..0xFFFFDFFF` where HCAN-II lives),
keeps all 39 stock interpolation routines and all MSCF code regions
completely unstubbed, verifies PC-trace opcode parity, delay-slot discipline,
non-exec `[0x00142300, 0x00142800)` guard, 100% entry coverage (all 51/51
entries), >= 99% per-unit instruction coverage, and 4 dedicated `VQ_SH_IRQ_*`
IRQ-boundary atomicity passes.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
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

import verify_can_telemetry  # noqa: E402
import verify_map_switching as base_verifier  # noqa: E402
from _verify_live_tuning_1me3b_asm import (  # noqa: E402
    HCAN_INIT_SENTINEL,
    LT_1ME3B_HELPERS_ASM,
    PROTECTED_UNSTUBBED_RANGES,
    STUB_EARLY_CALLS,
    STUB_EARLY_PR,
    STUB_EARLY_SP,
    STUB_HCAN_INIT_CNT,
    STUB_LOG,
    STUB_MAIN_CALLS,
    STUB_SCI2_ACQ_CNT,
    STUB_SCI2_REL_CNT,
    STUB_SLE1_CALLS,
    STUB_SLE1_REGS,
    STUB_STARTUP_CALLS,
    STUB_WARMI_CALLS,
    STUB_WARMI_PR,
    STUB_WARMI_SP,
    VerificationError,
    _assemble_stub,
    _assert_unstubbed_regions_intact,
    _install_stubs,
    require_no_hcan_reg_movl,
)
from _verify_live_tuning_1me3b_checks import (  # noqa: E402
    ALLOWED_SINGLE_OUTCOME_BRANCHES,
    CONDITIONAL_BRANCH_MNEMONICS,
    CONDITIONAL_DELAYED_MNEMONICS,
    _base_sim_env,
    _clean_simulator_env,
    _elf_symbol_address,
    _expected_post_unmask_pc,
    _find_statement_pc,
    _run_irq_atomicity_passes,
    _sim_memory_args,
    _verify_branch_outcomes,
)
from elf_storage_layout import ELFStorageError, require_separate_storage  # noqa: E402

from patches.live_tuning import live_tuning_assembly, live_tuning_compose, live_tuning_layout  # noqa: E402
from patches.map_switching import map_switching_assembly  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = [
    "ALLOWED_SINGLE_OUTCOME_BRANCHES",
    "CONDITIONAL_BRANCH_MNEMONICS",
    "CONDITIONAL_DELAYED_MNEMONICS",
    "HARNESS_SOURCE",
    "HCAN_INIT_SENTINEL",
    "LT_1ME3B_HELPERS_ASM",
    "MIN_INSTRUCTION_COVERAGE",
    "MIN_UNIT_COVERAGE",
    "MSCF_COLD_BODY_PC",
    "MSCF_EEPROM_BOOT_RESTORE_PC",
    "MSCF_EEPROM_WARM_SYNC_PC",
    "MSCF_LIMITER_COMMIT_PC",
    "MSCF_STARTUP_WRAPPER_PC",
    "MSCF_WARM_BODY_PC",
    "PROTECTED_UNSTUBBED_RANGES",
    "STUB_EARLY_CALLS",
    "STUB_EARLY_PR",
    "STUB_EARLY_SP",
    "STUB_HCAN_INIT_CNT",
    "STUB_LOG",
    "STUB_MAIN_CALLS",
    "STUB_SCI2_ACQ_CNT",
    "STUB_SCI2_REL_CNT",
    "STUB_SLE1_CALLS",
    "STUB_SLE1_REGS",
    "STUB_STARTUP_CALLS",
    "STUB_WARMI_CALLS",
    "STUB_WARMI_PR",
    "STUB_WARMI_SP",
    "VerificationError",
    "_assemble_stub",
    "_assert_unstubbed_regions_intact",
    "_base_sim_env",
    "_clean_simulator_env",
    "_elf_symbol_address",
    "_expected_post_unmask_pc",
    "_find_statement_pc",
    "_install_stubs",
    "_run_irq_atomicity_passes",
    "_sim_memory_args",
    "_verify_branch_outcomes",
    "assemble_all_units",
    "main",
    "map_switching_assembly",
    "require_no_hcan_reg_movl",
    "verify",
]

HARNESS_SOURCE = TOOL_DIR / "live_tuning_1me3b_harness.c"
MIN_INSTRUCTION_COVERAGE = 0.99
MIN_UNIT_COVERAGE = {
    "hooks": 1.00,
    "wrappers": 1.00,
    "protocol": 0.99,
}

# MSCF startup_wrapper (0x0013F5C0) cold/warm verification PCs.
MSCF_STARTUP_WRAPPER_PC = 0x0013F5C0
MSCF_COLD_BODY_PC = 0x0013F5CA
MSCF_WARM_BODY_PC = 0x0013F5E2
MSCF_EEPROM_BOOT_RESTORE_PC = 0x0013F810
MSCF_EEPROM_WARM_SYNC_PC = 0x0013F930
MSCF_LIMITER_COMMIT_PC = 0x0013C660


@dataclass(frozen=True)
class _TraceModel:
    insn_by_pc: dict[int, tuple[str, map_switching_assembly.SourceStatement]]
    unconditional_delayed_transfers: set[int]
    conditional_delayed_branches: dict[int, int]
    conditional_branches: dict[int, tuple[str, map_switching_assembly.SourceStatement, int]]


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
            print(f"assembled 1ME3B {unit.key}: {len(blob)} bytes sha256={digest}")
    return assembled


def _build_1me3b_elves(
    fixture_bytes: bytes,
    composition_size: int,
    build_dir: Path,
) -> tuple[Path, Path]:
    fixture_path = build_dir / "live-tuning-1me3b.sim-fixture"
    rom_obj = build_dir / "live-tuning-1me3b-rom.o"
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

    helpers_src = build_dir / "lt_1me3b_helpers.s"
    helpers_obj = build_dir / "lt_1me3b_helpers.o"
    helpers_src.write_text(LT_1ME3B_HELPERS_ASM, encoding="utf-8")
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

    driver_text_base = max(base_verifier.DRIVER_TEXT_BASE, composition_size + 0x10000)
    elf_path = build_dir / "live_tuning_1me3b_harness.elf"
    irq_elf_path = build_dir / "live_tuning_1me3b_irq_atom.elf"
    common_gcc = [
        base_verifier.GCC,
        "-m2e",
        "-mb",
        "-std=c11",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        f"-Wl,-Ttext-segment={driver_text_base:#x}",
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
    storage_regions = (
        (base_verifier.TEST_RAM_BASE, 65536),
        (base_verifier.M95320_BASE, base_verifier.M95320_SIZE),
    )
    for elf in (elf_path, irq_elf_path):
        try:
            require_separate_storage(elf, storage_regions)
        except (ELFStorageError, OSError) as error:
            raise VerificationError(f"ELF storage separation ({elf.name}): {error}") from error
    return elf_path, irq_elf_path


def _run_1me3b_harness(
    elf_path: Path,
    layout: live_tuning_layout.Layout,
    build_dir: Path,
    *,
    verbose: bool,
) -> tuple[str, int, Path]:
    # Trace all 3 Live Tuning units, non-exec data/reserved ROM
    # (0x00142300..0x00142800), and real MSCF startup_wrapper + EEPROM/limiter entries.
    trace_path = build_dir / "live_tuning_1me3b.pc-trace"
    trace_ranges = ",".join(
        (
            f"{layout.owned_rom.start:x}:{layout.configuration.start:x}",
            f"{layout.configuration.start:x}:{layout.owned_rom.end:x}",
            "13f5c0:13f620",
            "13f810:13f9a0",
            "13c660:13c6e0",
        )
    )
    env = _base_sim_env(
        VQ_SH_PC_TRACE_FILE=str(trace_path),
        VQ_SH_PC_TRACE_FORMAT="v1",
        VQ_SH_PC_TRACE_RANGES=trace_ranges,
    )
    before_elf = elf_path.read_bytes()
    proc = subprocess.run(  # noqa: S603
        [base_verifier.RUN, *_sim_memory_args(), str(elf_path)],
        capture_output=True,
        text=True,
        timeout=180,
        env=env,
        check=False,
    )
    run_out = proc.stdout + proc.stderr
    if elf_path.read_bytes() != before_elf:
        raise VerificationError("live_tuning_1me3b_harness.elf changed during execution")
    if proc.returncode != 0:
        tail = ""
        if trace_path.exists():
            lines = trace_path.read_text(encoding="utf-8", errors="replace").splitlines()
            tail = "\nLast PC trace lines:\n" + "\n".join(lines[-25:])
        raise VerificationError(f"sh-elf-run exited {proc.returncode}:\n{run_out.strip()}{tail}")
    if verbose:
        print(run_out.strip())

    match = re.search(
        r"^VQ_SH_ELF_LIVE_TUNING_1ME3B status=PASS cases=([1-9][0-9]*)$",
        run_out,
        re.MULTILINE,
    )
    if not match:
        raise VerificationError(f"simulator harness missing PASS marker:\n{run_out}")
    return run_out, int(match.group(1)), trace_path


def _build_1me3b_trace_model(
    layout: live_tuning_layout.Layout,
    parsed: Mapping[str, map_switching_assembly.ParsedSource],
) -> _TraceModel:
    common = live_tuning_assembly.common
    insn_by_pc: dict[int, tuple[str, map_switching_assembly.SourceStatement]] = {}
    unconditional_delayed_transfers: set[int] = set()
    conditional_delayed_branches: dict[int, int] = {}
    conditional_branches: dict[int, tuple[str, map_switching_assembly.SourceStatement, int]] = {}
    for unit in layout.assembly_units:
        p_unit = parsed[unit.key]
        for st in p_unit.statements:
            if st.kind != "instruction":
                continue
            insn_by_pc[st.address] = (unit.key, st)
            mnem = common._mnemonic(st)  # noqa: SLF001
            if mnem in CONDITIONAL_BRANCH_MNEMONICS:
                target = int(common._source_target(p_unit, st))  # noqa: SLF001
                conditional_branches[st.address] = (unit.key, st, target)
                if mnem in CONDITIONAL_DELAYED_MNEMONICS:
                    conditional_delayed_branches[st.address] = target
            elif mnem in common.DELAYED_CONTROL_MNEMONICS:
                unconditional_delayed_transfers.add(st.address)
    return _TraceModel(
        insn_by_pc=insn_by_pc,
        unconditional_delayed_transfers=unconditional_delayed_transfers,
        conditional_delayed_branches=conditional_delayed_branches,
        conditional_branches=conditional_branches,
    )


def _check_conditional_delayed_branch(
    trace_records: list[tuple[int, int, int]],
    idx: int,
    target: int,
    branch_outcomes: dict[int, set[str]],
) -> None:
    pc = trace_records[idx][0]
    if idx + 1 >= len(trace_records):
        raise VerificationError(
            f"conditional delayed branch at {pc:#010x} missing next traced instruction"
        )
    next_pc, _next_op, next_delay = trace_records[idx + 1]
    if next_pc != pc + 2 or next_delay not in (0, 1):
        raise VerificationError(
            f"conditional delayed branch at {pc:#010x} expected next pc "
            f"{pc + 2:#010x} with delay in {{0,1}}, "
            f"got {next_pc:#010x} delay={next_delay}"
        )
    if next_delay == 1:
        if idx + 2 >= len(trace_records) or trace_records[idx + 2][0] != target:
            actual_target = (
                f"{trace_records[idx + 2][0]:#010x}" if idx + 2 < len(trace_records) else "EOF"
            )
            raise VerificationError(
                f"taken conditional delayed branch at {pc:#010x} expected "
                f"target {target:#010x}, got {actual_target}"
            )
        branch_outcomes[pc].add("taken")
    else:
        branch_outcomes[pc].add("fallthrough")


def _check_branch_record(
    trace_records: list[tuple[int, int, int]],
    idx: int,
    model: _TraceModel,
    branch_outcomes: dict[int, set[str]],
) -> None:
    pc = trace_records[idx][0]
    if pc in model.unconditional_delayed_transfers:
        if idx + 1 >= len(trace_records):
            raise VerificationError(f"delayed transfer at {pc:#010x} missing traced delay slot")
        next_pc, _next_op, next_delay = trace_records[idx + 1]
        if next_pc != pc + 2 or next_delay != 1:
            raise VerificationError(
                f"delayed transfer at {pc:#010x} expected delay slot "
                f"{pc + 2:#010x} with delay=1, got {next_pc:#010x} delay={next_delay}"
            )
        return
    if pc in model.conditional_delayed_branches:
        _check_conditional_delayed_branch(
            trace_records, idx, model.conditional_delayed_branches[pc], branch_outcomes
        )
        return
    if pc in model.conditional_branches and idx + 1 < len(trace_records):
        next_pc = trace_records[idx + 1][0]
        target = model.conditional_branches[pc][2]
        if next_pc == target:
            branch_outcomes[pc].add("taken")
        elif next_pc == pc + 2:
            branch_outcomes[pc].add("fallthrough")


def _walk_1me3b_trace(
    trace_records: list[tuple[int, int, int]],
    layout: live_tuning_layout.Layout,
    composition_data: bytes,
    model: _TraceModel,
) -> tuple[set[int], dict[int, set[str]]]:
    unconditional_delay_slot_pcs = {pc + 2 for pc in model.unconditional_delayed_transfers}
    executed_pcs: set[int] = set()
    branch_outcomes: dict[int, set[str]] = {pc: set() for pc in model.conditional_branches}
    for idx, (pc, opcode, delay) in enumerate(trace_records):
        if 0 <= pc < len(composition_data) - 1:
            expected_op = int.from_bytes(composition_data[pc : pc + 2], "big")
            if opcode != expected_op:
                raise VerificationError(
                    f"opcode mismatch at {pc:#010x}: sim={opcode:#06x} rom={expected_op:#06x}"
                )
        if layout.configuration.start <= pc < layout.owned_rom.end:
            raise VerificationError(
                f"executed non-executable 1ME3B Live Tuning ROM data/reserved address: {pc:#010x}"
            )
        if layout.owned_rom.start <= pc < layout.configuration.start and pc not in model.insn_by_pc:
            raise VerificationError(
                f"executed non-instruction address inside 1ME3B Live Tuning ROM: {pc:#010x}"
            )
        _check_branch_record(trace_records, idx, model, branch_outcomes)
        if pc in unconditional_delay_slot_pcs and delay != 1:
            raise VerificationError(
                f"delay-slot address {pc:#010x} executed with delay={delay} (expected 1)"
            )
        executed_pcs.add(pc)
    return executed_pcs, branch_outcomes


def _verify_1me3b_coverage(
    layout: live_tuning_layout.Layout,
    model: _TraceModel,
    executed_pcs: set[int],
    *,
    cases: int,
    verbose: bool,
) -> tuple[int, int, dict[str, tuple[int, int]], int]:
    # Verify REAL MSCF startup_wrapper cold & warm paths + limiter_commit executed.
    required_mscf_pcs = {
        "mscf_startup_wrapper": MSCF_STARTUP_WRAPPER_PC,
        "mscf_cold_body": MSCF_COLD_BODY_PC,
        "mscf_warm_body": MSCF_WARM_BODY_PC,
        "mscf_eeprom_boot_restore": MSCF_EEPROM_BOOT_RESTORE_PC,
        "mscf_eeprom_warm_sync": MSCF_EEPROM_WARM_SYNC_PC,
        "mscf_limiter_commit": MSCF_LIMITER_COMMIT_PC,
    }
    missing_mscf = [
        f"{name}@{addr:#010x}"
        for name, addr in required_mscf_pcs.items()
        if addr not in executed_pcs
    ]
    if missing_mscf:
        raise VerificationError(
            f"unexecuted real MSCF startup/limiter targets: {', '.join(missing_mscf)}"
        )

    covered_entries = [region.key for region in layout.code_regions if region.entry in executed_pcs]
    missing_entries = [
        f"{region.key}@{region.entry:#010x}"
        for region in layout.code_regions
        if region.entry not in executed_pcs
    ]
    if missing_entries:
        raise VerificationError(
            f"unexecuted 1ME3B Live Tuning entries: {', '.join(missing_entries)}"
        )

    total_insns = len(model.insn_by_pc)
    covered_insns = sum(1 for pc in model.insn_by_pc if pc in executed_pcs)
    coverage_ratio = covered_insns / total_insns if total_insns else 0.0
    unit_coverage: dict[str, tuple[int, int]] = {}
    unit_failures: list[str] = []
    if verbose:
        print(
            f"1ME3B PC trace coverage: {covered_insns}/{total_insns} instructions "
            f"({100.0 * coverage_ratio:.2f}%), "
            f"all {len(layout.code_regions)} entries executed, cases={cases}"
        )
    for unit in layout.assembly_units:
        u_pcs = [pc for pc, (uk, _) in model.insn_by_pc.items() if uk == unit.key]
        u_miss = sorted(pc for pc in u_pcs if pc not in executed_pcs)
        u_cov = len(u_pcs) - len(u_miss)
        u_ratio = u_cov / len(u_pcs) if u_pcs else 0.0
        unit_coverage[unit.key] = (u_cov, len(u_pcs))
        floor = MIN_UNIT_COVERAGE[unit.key]
        if verbose:
            print(
                f"  unit={unit.key}: {u_cov}/{len(u_pcs)} "
                f"({100.0 * u_ratio:.2f}%, floor {100.0 * floor:.0f}%)"
            )
            for pc in u_miss:
                print(f"    uncovered {pc:#010x}: {model.insn_by_pc[pc][1].text}")
        if u_ratio < floor:
            miss_preview = ", ".join(f"{pc:#010x}" for pc in u_miss[:10])
            unit_failures.append(
                f"{unit.key}: {u_cov}/{len(u_pcs)} ({100.0 * u_ratio:.2f}%) < "
                f"{100.0 * floor:.0f}% (uncovered: {miss_preview})"
            )

    if unit_failures:
        raise VerificationError(
            "1ME3B Live Tuning per-unit instruction coverage below floor: "
            + "; ".join(unit_failures)
        )
    if coverage_ratio < MIN_INSTRUCTION_COVERAGE:
        raise VerificationError(
            f"1ME3B Live Tuning instruction coverage {covered_insns}/{total_insns} "
            f"({100.0 * coverage_ratio:.2f}%) is below {100.0 * MIN_INSTRUCTION_COVERAGE:.0f}%"
        )
    return total_insns, covered_insns, unit_coverage, len(covered_entries)


def verify(*, verbose: bool = False, check_toolchain: bool = True) -> dict[str, object]:
    if check_toolchain:
        base_verifier.require_toolchain_version()

    layout = live_tuning_layout.load_layout("1ME3B")
    parsed = live_tuning_assembly.validate_assembly_sources(layout)
    verify_can_telemetry.require_no_hcan_mailbox_movl(parsed)
    require_no_hcan_reg_movl(parsed)

    with tempfile.TemporaryDirectory(prefix="vq-sh-elf-lt-1me3b-") as tmp:
        build_dir = Path(tmp)
        assembled = assemble_all_units(layout, parsed, build_dir, verbose=verbose)
        live_tuning_assembly.validate_instruction_semantics(layout, parsed, assembled)

        composition = live_tuning_compose.compose(layout=layout, blobs=assembled)
        if composition.sha256 != layout.expected_composition_sha256:
            raise VerificationError(
                f"1ME3B composition SHA-256 {composition.sha256} != "
                f"{layout.expected_composition_sha256}"
            )
        for unit in layout.assembly_units:
            if composition.data[unit.span.start : unit.span.end] != assembled[unit.key]:
                raise VerificationError(
                    f"1ME3B composition differs from GNU-assembled unit {unit.key}"
                )

        fixture = bytearray(composition.data)
        stub_count = _install_stubs(fixture, build_dir)
        fixture_bytes = bytes(fixture)
        _assert_unstubbed_regions_intact(fixture_bytes, composition.data, layout)

        elf_path, irq_elf_path = _build_1me3b_elves(fixture_bytes, len(composition.data), build_dir)
        run_out, cases, trace_path = _run_1me3b_harness(
            elf_path, layout, build_dir, verbose=verbose
        )

        model = _build_1me3b_trace_model(layout, parsed)
        trace_records = base_verifier.read_pc_trace(trace_path)
        executed_pcs, branch_outcomes = _walk_1me3b_trace(
            trace_records, layout, composition.data, model
        )
        total_insns, covered_insns, unit_coverage, covered_entries_count = _verify_1me3b_coverage(
            layout, model, executed_pcs, cases=cases, verbose=verbose
        )

        branch_coverage = _verify_branch_outcomes(
            tuple(unit.key for unit in layout.assembly_units),
            model.conditional_branches,
            branch_outcomes,
            verbose=verbose,
        )
        irq_passes = _run_irq_atomicity_passes(irq_elf_path, parsed, build_dir, verbose=verbose)

        return {
            "composition_sha256": composition.sha256,
            "instruction_count": total_insns,
            "covered_instructions": covered_insns,
            "unit_coverage": unit_coverage,
            "branch_coverage": branch_coverage,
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
        f"VQ_SH_ELF_LIVE_TUNING_1ME3B_GATE status=PASS "
        f"instructions={result['covered_instructions']}/{result['instruction_count']} "
        f"entries={result['covered_entries']}/{result['entries']} "
        f"cases={result['cases']} "
        f"irq_passes={result['irq_atomicity_passes']} "
        f"sha256={result['composition_sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
