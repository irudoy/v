#!/usr/bin/env python3
"""Verify exact JK08A Launch Control (LCCF v1) instructions with GNU SH-2E tools.

Independently assembles all 13 Launch Control SH-2E units, checks SHA-256
agreement against launch-control-payloads.toml, layers them onto the complete
Map Switching (MSCF v2) composition, applies only documented simulator-only
high-RAM literal relocations and stock-function stubs (keeping the stock
unsigned divider 0x00021CE0 and MSCF v2 helpers live), runs
launch_control_harness.c in GNU sh-elf-run, and verifies PC-trace opcode
parity and execution of every entry point.
"""

from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import sys
import tempfile

TOOL_DIR = Path(__file__).resolve().parent
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))

ROOT = TOOL_DIR.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import verify_map_switching as base_verifier
from elf_storage_layout import ELFStorageError, require_separate_storage

from patches import launch_control as lc_model
from patches import launch_control_assembly as lc_asm
from patches import launch_control_layout as lc_layout
from patches import map_switching_assembly as ms_asm
from patches import map_switching_compose as ms_compose
from patches import map_switching_layout as ms_layout

HARNESS_SOURCE = TOOL_DIR / "launch_control_harness.c"
STUB_LOG = 0x0100FE00
STOCK_F_AXIS_ADDR = 0x0001199E
STOCK_F_VALUES_ADDR = 0x00011D24
RETURN_STUB = bytes.fromhex("000b0009")
FEEDBACK_SERIALIZER_STUB = bytes.fromhex("d103e0b52100000b00090009000901003ada")


def install_stock_return_stubs(fixture, base_layout, launch_layout):
    """Stub external stock callees of the Launch Control layer for downstream verifiers."""
    base_hooks = {hook.key: hook for hook in base_layout.hooks}
    launch_hooks = launch_layout.hook_by_key
    targets = {
        base_hooks["selector_host_call"].stock,
        base_hooks["startup_initializer"].stock,
        launch_hooks["displaced_periodic_task"].stock,
        launch_hooks["primary_ignition_command"].stock,
    }
    expected = {0x000D09D8, 0x0002C648, 0x000A9554, 0x0002A892}
    if targets != expected:
        raise VerificationError(f"Launch Control stock stub targets differ: {sorted(targets)}")
    if base_layout.eeprom_persistence is not None:
        targets.add(base_layout.eeprom_persistence.stock_sci2_acquire)
        targets.add(base_layout.eeprom_persistence.stock_sci2_release)
    for address in targets:
        fixture[address : address + len(RETURN_STUB)] = RETURN_STUB
    serializer = base_hooks["cruise_feedback_serializer"].stock
    if serializer != 0x000C5372:
        raise VerificationError(f"feedback serializer target differs: {serializer:#x}")
    fixture[serializer : serializer + len(FEEDBACK_SERIALIZER_STUB)] = FEEDBACK_SERIALIZER_STUB
    return len(targets) + 1


class VerificationError(RuntimeError):
    """Raised when the Launch Control executable gate fails."""


def _assemble_stub(addr: int, asm_text: str, build_dir: Path, name: str) -> bytes:
    src = build_dir / f"{name}.s"
    obj = build_dir / f"{name}.o"
    raw = build_dir / f"{name}.bin"
    pad = addr & 3
    prefix = ".section .text\n" + (".word 0x0009\n" if pad == 2 else "")
    src.write_text(prefix + asm_text + "\n", encoding="utf-8")
    base_verifier.run_command([base_verifier.AS, "-big", "--isa=sh2e", "-o", str(obj), str(src)])
    base_verifier.run_command(
        [base_verifier.OBJCOPY, "-O", "binary", "-j", ".text", str(obj), str(raw)]
    )
    return raw.read_bytes()[pad:]


def _install_stubs(fixture: bytearray, build_dir: Path, ms_l: ms_layout.Layout) -> int:
    """Install documented simulator-only stock/Map-Switching stubs.

    Note: stock unsigned divider 0x00021CE0 and MSCF v2 helpers (0x000D6AE8,
    0x000D6CA0, 0x000D6CC0, 0x000D6D1C, 0x000D6D5C) run verbatim from ROM!
    """
    ms_regions = {region.key: region.entry for region in ms_l.code_regions}
    stubs = {
        0x000A9554: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x00:#x}
        """,
        ms_regions["startup_wrapper"]: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x04:#x}
        """,
        ms_regions["selector_host"]: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x08:#x}
        """,
        0x000D09D8: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x0C:#x}
        """,
        0x0002A892: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov.l r4, @(4, r1)
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x10:#x}
        """,
        ms_regions["cruise_feedback_wrapper"]: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x18:#x}
        """,
        ms_regions["limiter_commit"]: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov.l r4, @(4, r1)
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x1C:#x}
        """,
        0x000C577A: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x24:#x}
        """,
        0x000C5236: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .align 4
        1:  .long {STUB_LOG + 0x28:#x}
        """,
    }
    for addr, text in stubs.items():
        code = _assemble_stub(addr, text, build_dir, f"stub_{addr:08x}")
        fixture[addr : addr + len(code)] = code
    return len(stubs)


def _test_calibration() -> lc_model.Calibration:
    slots = (
        lc_model.Slot(),
        lc_model.Slot(
            stationary_rpm_native=320,
            stationary_soft_width_native=20,
            rolling_ki=4,
            stationary_trim=40,
            rolling_trim=20,
            floor_command=120,
        ),
        lc_model.Slot(
            stationary_rpm_native=240,
            stationary_soft_width_native=0,
            rolling_ki=2,
            stationary_trim=30,
            rolling_trim=25,
            floor_command=120,
        ),
        lc_model.Slot(),
        lc_model.Slot(),
    )
    return lc_model.Calibration(
        stationary_enable_mask=0b00110,  # Maps 2 & 3
        rolling_enable_mask=0b00110,  # Maps 2 & 3
        slots=slots,
    )


def verify(verbose: bool = False, check_toolchain: bool = True) -> dict:
    if check_toolchain:
        base_verifier.require_toolchain_version()
    layout = lc_layout.load_layout()
    parsed = lc_asm.validate_assembly_sources(layout)
    tracked = lc_asm.load_payloads(layout)
    ms_l = ms_layout.load_layout()
    ms_parsed = ms_asm.validate_assembly_sources(ms_l)
    with tempfile.TemporaryDirectory(prefix="vq-sh-elf-lc-") as tmp:
        build_dir = Path(tmp)
        ms_blobs = {
            unit.key: base_verifier.assemble_unit(unit, ms_parsed[unit.key], build_dir)
            for unit in ms_l.assembly_units
        }
        base_comp = ms_compose.compose(layout=ms_l, blobs=ms_blobs)
        assembled = {}
        for unit in layout.assembly_units:
            blob = base_verifier.assemble_unit(unit, parsed[unit.key], build_dir)
            if blob != tracked[unit.key]:
                raise VerificationError(
                    f"{unit.key}: GNU sh-elf-as output differs from tracked payload"
                )
            assembled[unit.key] = blob

        # Compose Launch Control units + test LCCF v1 config + derived E[0..40] on base Map Switching.
        rom_bytes = bytearray(base_comp.data)
        for unit in layout.assembly_units:
            rom_bytes[unit.span.start : unit.span.end] = assembled[unit.key]
        cfg_bytes = _test_calibration().to_bytes()
        rom_bytes[layout.configuration.start : layout.configuration.end] = cfg_bytes
        f_axis = list(rom_bytes[STOCK_F_AXIS_ADDR : STOCK_F_AXIS_ADDR + 16])
        f_vals = list(rom_bytes[STOCK_F_VALUES_ADDR : STOCK_F_VALUES_ADDR + 16])
        eff_bytes = lc_model.EfficiencyTable.from_curve(f_axis, f_vals).to_bytes()
        rom_bytes[layout.efficiency.start : layout.efficiency.end] = eff_bytes
        expected_rom = bytes(rom_bytes)

        fixture = bytearray(expected_rom)
        lc_relocated = base_verifier.relocate_assembly_ram_literals(fixture, parsed)
        ms_relocated = base_verifier.relocate_assembly_ram_literals(fixture, ms_parsed)
        stub_count = _install_stubs(fixture, build_dir, ms_l)

        fixture_path = build_dir / "launch-control.sim-fixture"
        rom_obj = build_dir / "launch-control-rom.o"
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
        elf_path = build_dir / "launch_control_harness.elf"
        base_verifier.run_command(
            [
                base_verifier.AS,
                "--big",
                "--isa=sh2e",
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

        merged: list[list[int]] = []
        for span in sorted((u.span for u in layout.assembly_units), key=lambda s: s.start):
            if merged and merged[-1][1] == span.start:
                merged[-1][1] = span.end
            else:
                merged.append([span.start, span.end])
        while len(merged) > 8:
            # Merge the pair with the smallest gap if ever > 8 contiguous blocks.
            idx = min(range(len(merged) - 1), key=lambda i: merged[i + 1][0] - merged[i][1])
            merged[idx][1] = merged[idx + 1][1]
            del merged[idx + 1]
        ranges = ",".join(f"{start:x}:{end:x}" for start, end in merged)
        trace_path = build_dir / "launch_control.pc-trace"
        env = {
            **os.environ,
            "VQ_SH_PC_TRACE_FILE": str(trace_path),
            "VQ_SH_PC_TRACE_FORMAT": "v1",
            "VQ_SH_PC_TRACE_RANGES": ranges,
        }
        import subprocess

        result = subprocess.run(
            [
                base_verifier.RUN,
                f"--memory-region={base_verifier.TEST_RAM_BASE:#x},64k",
                str(elf_path),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
        )
        run_out = result.stdout + result.stderr
        if result.returncode != 0:
            tail = ""
            if trace_path.exists():
                lines = trace_path.read_text(encoding="utf-8", errors="replace").splitlines()
                tail = "\nLast PC trace lines:\n" + "\n".join(lines[-25:])
            raise VerificationError(
                f"sh-elf-run exited {result.returncode}:\n{run_out.strip()}{tail}"
            )
        if verbose:
            print(run_out.strip())
        if "VQ_SH_ELF_LAUNCH_CONTROL status=PASS" not in run_out:
            raise VerificationError(f"simulator harness failed:\n{run_out}")

        trace_records = base_verifier.read_pc_trace(trace_path)
        unit_spans = [u.span for u in layout.assembly_units]
        cond_fall = {"bt": 2, "bf": 2, "bt/s": 4, "bf/s": 4}
        insn_by_pc: dict[int, tuple[str, object]] = {}
        branches: dict[int, tuple[str, bool, int, int]] = {}
        slots_req: set[int] = set()
        for unit in layout.assembly_units:
            pu = parsed[unit.key]
            for st in pu.statements:
                if st.kind != "instruction":
                    continue
                pc = st.address
                insn_by_pc[pc] = (unit.key, st)
                mnem = ms_asm._mnemonic(st)
                if mnem in ms_asm.DELAYED_CONTROL_MNEMONICS:
                    slots_req.add(pc + 2)
                if mnem in cond_fall:
                    word = int.from_bytes(expected_rom[pc : pc + 2], "big")
                    target = ms_asm._validate_direct_branch_encoding(pu, st, word)
                    branches[pc] = (unit.key, mnem.endswith("/s"), target, pc + cond_fall[mnem])

        executed_pcs: set[int] = set()
        executed_slots: set[int] = set()
        branch_outcomes: set[tuple[int, int]] = set()
        for idx, (pc, opcode, delay) in enumerate(trace_records):
            if any(s.start <= pc < s.end for s in unit_spans):
                if pc not in insn_by_pc:
                    raise VerificationError(f"executed data address {pc:#010x}")
                expected_op = int.from_bytes(expected_rom[pc : pc + 2], "big")
                if opcode != expected_op:
                    raise VerificationError(
                        f"opcode mismatch at {pc:#010x}: sim={opcode:#06x} rom={expected_op:#06x}"
                    )
                executed_pcs.add(pc)
                if delay:
                    executed_slots.add(pc)
                if pc in branches:
                    _ukey, delayed, target, fall = branches[pc]
                    step = 2 if delayed else 1
                    if idx + step < len(trace_records):
                        nxt = trace_records[idx + step][0]
                        if nxt in (target, fall):
                            branch_outcomes.add((pc, nxt))
                        elif (
                            delayed
                            and idx + 1 < len(trace_records)
                            and trace_records[idx + 1][0] == fall
                        ):
                            # bf/s / bt/s not-taken executes next instruction sequentially without delay slot
                            branch_outcomes.add((pc, fall))

        missing_entries = [
            f"{region.key}@{region.entry:#010x}"
            for region in layout.code_regions
            if region.entry not in executed_pcs
        ]
        if missing_entries:
            raise VerificationError(
                f"unexecuted Launch Control entries: {', '.join(missing_entries)}"
            )

        total_insns = len(insn_by_pc)
        covered_insns = len(executed_pcs)
        total_outcomes = 2 * len(branches)
        covered_outcomes = len(branch_outcomes)
        uncovered_slots = slots_req - executed_slots
        if covered_insns != total_insns:
            missing_pcs = sorted(set(insn_by_pc) - executed_pcs)
            sample = ", ".join(f"{pc:#010x}" for pc in missing_pcs[:10])
            raise VerificationError(
                f"unexecuted Launch Control instructions ({len(missing_pcs)}/{total_insns}): {sample}"
            )
        if uncovered_slots:
            sample = ", ".join(f"{pc:#010x}" for pc in sorted(uncovered_slots)[:10])
            raise VerificationError(
                f"unexecuted Launch Control delay slots ({len(uncovered_slots)}/{len(slots_req)}): {sample}"
            )
        if verbose:
            print(
                f"PC trace coverage: {covered_insns}/{total_insns} instructions "
                f"({100.0 * covered_insns / total_insns:.1f}%), "
                f"branches {covered_outcomes}/{total_outcomes} "
                f"({100.0 * covered_outcomes / total_outcomes:.1f}%), "
                f"delay slots {len(slots_req) - len(uncovered_slots)}/{len(slots_req)}, "
                f"all {len(layout.code_regions)} entries executed"
            )
            for unit in layout.assembly_units:
                u_pcs = [pc for pc, (uk, _) in insn_by_pc.items() if uk == unit.key]
                u_miss = [pc for pc in u_pcs if pc not in executed_pcs]
                u_b_miss = [
                    (pc, tgt)
                    for pc, (uk, _d, t, f) in branches.items()
                    if uk == unit.key
                    for tgt in (t, f)
                    if (pc, tgt) not in branch_outcomes
                ]
                if u_miss or u_b_miss:
                    print(
                        f"  unit={unit.key}: miss_insns={len(u_miss)}/{len(u_pcs)} "
                        f"miss_branches={len(u_b_miss)}"
                    )
                    for pc in u_miss[:15]:
                        print(f"    insn {pc:#010x}: {insn_by_pc[pc][1].text}")
                    if len(u_miss) > 15:
                        print(f"    ... +{len(u_miss) - 15} more insns")
                    for pc, tgt in u_b_miss[:10]:
                        print(f"    branch {pc:#010x} -> {tgt:#010x}: {insn_by_pc[pc][1].text}")
                    if len(u_b_miss) > 10:
                        print(f"    ... +{len(u_b_miss) - 10} more branches")
        return {
            "instruction_count": layout.assembled_instruction_count,
            "covered_instructions": covered_insns,
            "total_instructions": total_insns,
            "covered_branches": covered_outcomes,
            "total_branches": total_outcomes,
            "code_entry_count": len(layout.code_regions),
            "lc_relocated": lc_relocated,
            "ms_relocated": ms_relocated,
            "stub_count": stub_count,
            "output": run_out.strip(),
        }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    result = verify(verbose=args.verbose)
    print(
        f"VQ_SH_ELF_LAUNCH_CONTROL_GATE status=PASS "
        f"instructions={result['instruction_count']} "
        f"covered={result['covered_instructions']}/{result['total_instructions']} "
        f"entries={result['code_entry_count']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
