#!/usr/bin/env python3
"""Verify exact JK08A (7MFK) Live Tuning (`LTCF` v1) instructions with GNU SH-2E tools.

Independently assembles all three Live Tuning SH-2E units (`hooks`, `wrappers`,
`protocol`), checks byte-for-byte identity against `patches/live-tuning-payloads.toml`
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
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


TOOL_DIR = Path(__file__).resolve().parent
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))

ROOT = TOOL_DIR.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import verify_can_telemetry
import verify_map_switching as base_verifier
from elf_storage_layout import ELFStorageError, require_separate_storage

from patches import live_tuning_assembly
from patches import live_tuning_compose
from patches import live_tuning_layout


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

# Simulator-only stub telemetry block in test RAM (0x0100FE00..0x0100FE4F).
STUB_LOG = 0x0100FE00
STUB_MAIN_CALLS = STUB_LOG + 0x00
STUB_SLE1_CALLS = STUB_LOG + 0x04
STUB_STARTUP_CALLS = STUB_LOG + 0x08
STUB_COLD_CALLS = STUB_LOG + 0x0C
STUB_WARM_CALLS = STUB_LOG + 0x10
STUB_SLE1_REGS = STUB_LOG + 0x20

# Unstubbed ROM regions that MUST remain byte-identical to composition.data.
PROTECTED_UNSTUBBED_RANGES = (
    ("stock_2d_1d_interp", 0x00026040, 0x00026D50),
    ("ms_full_dfco_adapter", 0x000D2480, 0x000D2500),
    ("ms_limiter_commit", 0x000D3660, 0x000D3750),
    ("ms_idle_ignition_adapter", 0x000D4000, 0x000D4040),
    ("can_telemetry_v3", 0x000D42F0, 0x000D5400),
)

STARTUP_CHAIN_ENTRIES = {
    "lt_startup_wrapper": 0x000DA300,
    "ri_startup_wrapper": 0x000D8100,
    "telemetry_startup_wrapper": 0x000D42F0,
    "lc_startup_wrapper": 0x000D38A0,
    "ms_startup_wrapper": 0x000D22A0,
}

# SH-2E harness assembly helpers (register/MACL/SR-checked invoke, trapa #0x40
# SLE1 ISR probe, and vector-80 maskable IRQ atomicity observer).
LT_HELPERS_ASM = r"""
    .text
    .balign 4

/* void lt_invoke_checked(struct lt_call_args *args)
 *   +0x00 entry      +0x04 r4         +0x08 r5         +0x0C r6
 *   +0x10 r7         +0x14 stack0     +0x18 macl_in    +0x1C macl_out
 *   +0x20 result_r0  +0x24 sr_in_mask +0x28 sr_out     +0x2C regs_ok
 */
    .global _lt_invoke_checked
    .type _lt_invoke_checked,@function
_lt_invoke_checked:
    sts.l pr,@-r15
    mov.l r8,@-r15
    mov.l r9,@-r15
    mov.l r10,@-r15
    mov.l r11,@-r15
    mov.l r12,@-r15
    mov.l r13,@-r15
    mov.l r14,@-r15
    stc sr,r0
    mov.l r0,@-r15
    mov r15,r0
    mov.l r0,@-r15

    mov r4,r8

    mov.l .L_s9,r9
    mov.l .L_s10,r10
    mov.l .L_s11,r11
    mov.l .L_s12,r12
    mov.l .L_s13,r13
    mov.l .L_s14,r14

    mov.l @(0x18,r8),r0
    lds r0,macl

    mov.l @(0x24,r8),r0
    tst r0,r0
    bt .L_sr_ready
    cmp/eq #1,r0
    bf .L_sr_mask15
    stc sr,r0
    mov.l .L_sr_clear_i,r2
    and r2,r0
    ldc r0,sr
    bra .L_sr_ready
    nop
.L_sr_mask15:
    stc sr,r0
    or #0xF0,r0
    ldc r0,sr
.L_sr_ready:

    mov.l @(0x14,r8),r0
    mov.l r0,@-r15
    mov.l @(0x00,r8),r0
    mov.l @(0x04,r8),r4
    mov.l @(0x08,r8),r5
    mov.l @(0x0C,r8),r6
    mov.l @(0x10,r8),r7
    jsr @r0
    nop

    mov.l r0,@(0x20,r8)
    stc sr,r1
    mov.l r1,@(0x28,r8)
    sts macl,r1
    mov.l r1,@(0x1C,r8)

    add #4,r15

    mov.l @r15+,r1
    cmp/eq r1,r15
    bf .L_regs_bad
    mov.l .L_s9,r1
    cmp/eq r1,r9
    bf .L_regs_bad
    mov.l .L_s10,r1
    cmp/eq r1,r10
    bf .L_regs_bad
    mov.l .L_s11,r1
    cmp/eq r1,r11
    bf .L_regs_bad
    mov.l .L_s12,r1
    cmp/eq r1,r12
    bf .L_regs_bad
    mov.l .L_s13,r1
    cmp/eq r1,r13
    bf .L_regs_bad
    mov.l .L_s14,r1
    cmp/eq r1,r14
    bf .L_regs_bad
    mov #1,r0
    bra .L_regs_store
    nop
.L_regs_bad:
    mov #0,r0
.L_regs_store:
    mov.l r0,@(0x2C,r8)

    mov.l @r15+,r0
    ldc r0,sr
    mov.l @r15+,r14
    mov.l @r15+,r13
    mov.l @r15+,r12
    mov.l @r15+,r11
    mov.l @r15+,r10
    mov.l @r15+,r9
    mov.l @r15+,r8
    lds.l @r15+,pr
    rts
    nop

    .balign 4
.L_s9:          .long 0x09090909
.L_s10:         .long 0x0A0A0A0A
.L_s11:         .long 0x0B0B0B0B
.L_s12:         .long 0x0C0C0C0C
.L_s13:         .long 0x0D0D0D0D
.L_s14:         .long 0x0E0E0E0E
.L_sr_clear_i:  .long 0xFFFFFF0F
    .size _lt_invoke_checked,.-_lt_invoke_checked

/* void lt_invoke_sle1_probe(uint32_t out_regs[10])
 *   Executes trapa #0x40 -> lt_sle1_isr -> stock 0x000C7914 stub -> rte.
 *   out_regs[0..7] = r0..r7 observed after rte
 *   out_regs[8]    = sentinel PR loaded before trapa #0x40
 *   out_regs[9]    = exact SP before trapa #0x40
 */
    .balign 4
    .global _lt_invoke_sle1_probe
    .type _lt_invoke_sle1_probe,@function
_lt_invoke_sle1_probe:
    sts.l pr,@-r15
    mov.l r8,@-r15
    mov.l r9,@-r15
    mov r4,r9

    mov.l .L_pr_sent,r0
    lds r0,pr
    mov.l r0,@(0x20,r9)
    mov.l r15,@(0x24,r9)

    mov.l .L_r0,r0
    mov.l .L_r1,r1
    mov.l .L_r2,r2
    mov.l .L_r3,r3
    mov.l .L_r4,r4
    mov.l .L_r5,r5
    mov.l .L_r6,r6
    mov.l .L_r7,r7
    trapa #0x40
    mov.l r0,@(0x00,r9)
    mov.l r1,@(0x04,r9)
    mov.l r2,@(0x08,r9)
    mov.l r3,@(0x0C,r9)
    mov.l r4,@(0x10,r9)
    mov.l r5,@(0x14,r9)
    mov.l r6,@(0x18,r9)
    mov.l r7,@(0x1C,r9)

    mov.l @r15+,r9
    mov.l @r15+,r8
    lds.l @r15+,pr
    rts
    nop

    .balign 4
.L_pr_sent:     .long 0x0013579B
.L_r0:          .long 0x11111111
.L_r1:          .long 0x22222222
.L_r2:          .long 0x33333333
.L_r3:          .long 0x44444444
.L_r4:          .long 0x55555555
.L_r5:          .long 0x66666666
.L_r6:          .long 0x77777777
.L_r7:          .long 0x88888888
    .size _lt_invoke_sle1_probe,.-_lt_invoke_sle1_probe

/* Vector-80 maskable IRQ atomicity observer for VQ_SH_IRQ_* passes. */
    .balign 4
    .global _lt_irq_handler
    .type _lt_irq_handler,@function
_lt_irq_handler:
    mov.l r0,@-r15
    mov.l r1,@-r15
    mov.l r2,@-r15
    mov.l r3,@-r15

    mov.l .L_irq_hits,r1
    mov.l @r1,r0
    add #1,r0
    mov.l r0,@r1

    mov.l @(0x10,r15),r0
    mov.l .L_irq_saved_pc,r1
    mov.l r0,@r1
    mov.l @(0x14,r15),r0
    mov.l .L_irq_saved_sr,r1
    mov.l r0,@r1

    mov.l .L_irq_obs,r2

    mov.l .L_addr_thr_sh,r1
    mov.w @r1,r0
    extu.w r0,r0
    mov.l r0,@(0x00,r2)

    mov.l .L_addr_thr_mr,r1
    mov.w @r1,r0
    extu.w r0,r0
    mov.l r0,@(0x04,r2)

    mov.l .L_addr_rtbl,r1
    mov.l @r1,r0
    mov.l r0,@(0x08,r2)
    mov.l @(0x04,r1),r0
    mov.l r0,@(0x0C,r2)

    mov.l .L_addr_rmeta,r1
    mov.l @r1,r0
    mov.l r0,@(0x10,r2)

    mov.l .L_addr_state,r1
    mov.l @r1,r0
    mov.l r0,@(0x14,r2)

    mov.l .L_addr_pool,r1
    mov.w @r1,r0
    extu.w r0,r0
    mov.l r0,@(0x18,r2)

    mov.l @r15+,r3
    mov.l @r15+,r2
    mov.l @r15+,r1
    mov.l @r15+,r0
    rte
    nop

    .balign 4
.L_irq_hits:     .long _lt_irq_hits
.L_irq_saved_pc: .long _lt_irq_saved_pc
.L_irq_saved_sr: .long _lt_irq_saved_sr
.L_irq_obs:      .long _lt_irq_obs
.L_addr_thr_sh:  .long 0xFFFF5D28
.L_addr_thr_mr:  .long 0xFFFF1796
.L_addr_rtbl:    .long 0xFFFF6300
.L_addr_rmeta:   .long 0xFFFF6380
.L_addr_state:   .long 0xFFFF6280
.L_addr_pool:    .long 0xFFFF6400
    .size _lt_irq_handler,.-_lt_irq_handler
"""


class VerificationError(RuntimeError):
    """Raised when the Live Tuning executable gate fails."""


def _assemble_stub(addr: int, asm_text: str, build_dir: Path, name: str) -> bytes:
    src = build_dir / f"{name}.s"
    obj = build_dir / f"{name}.o"
    raw = build_dir / f"{name}.bin"
    pad = addr & 3
    prefix = ".section .text\n" + (".word 0x0009\n" if pad == 2 else "")
    src.write_text(prefix + asm_text + "\n", encoding="utf-8")
    base_verifier.run_command([
        base_verifier.AS, "-big", "--isa=sh2e", "-o", str(obj), str(src)
    ])
    base_verifier.run_command([
        base_verifier.OBJCOPY, "-O", "binary", "-j", ".text", str(obj), str(raw)
    ])
    return raw.read_bytes()[pad:]


def _install_stubs(fixture: bytearray, build_dir: Path) -> int:
    """Install minimal documented simulator-only stubs at external stock targets.

    Zero RAM literal relocations are applied (VQ_SH_HIGH_RAM_BASE=0x01000000
    maps 0xFFFF0000..0xFFFFFFFF directly). All stock 2D/1D/MAF/DFCO/Idle
    wrappers, finishers, axis cores, Map Switching adapters + limiter_commit,
    and CAN Telemetry v3 run verbatim from ROM.
    """
    stubs = {
        # 0x00020DFE: stock main_task -> count call, return with SR.I == 15
        0x00020DFE: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            stc sr, r0
            or #0xF0, r0
            ldc r0, sr
            rts
            nop
            .balign 4
        1:  .long {STUB_MAIN_CALLS:#x}
        """,
        # 0x000C7914: stock SLE1 ISR -> snapshot r0..r7, pr, r15, count, rte
        0x000C7914: f"""
            mov.l r0, @-r15
            mov.l r1, @-r15
            mov.l 1f, r1
            mov.l @(4, r15), r0
            mov.l r0, @(0, r1)
            mov.l @r15, r0
            mov.l r0, @(4, r1)
            mov.l r2, @(8, r1)
            mov.l r3, @(12, r1)
            mov.l r4, @(16, r1)
            mov.l r5, @(20, r1)
            mov.l r6, @(24, r1)
            mov.l r7, @(28, r1)
            sts pr, r0
            mov.l r0, @(32, r1)
            mov r15, r0
            add #8, r0
            mov.l r0, @(36, r1)
            mov.l 2f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov.l @r15+, r1
            mov.l @r15+, r0
            rte
            nop
            .balign 4
        1:  .long {STUB_SLE1_REGS:#x}
        2:  .long {STUB_SLE1_CALLS:#x}
        """,
        # 0x0002C648: stock startup initializer -> count and return
        0x0002C648: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .balign 4
        1:  .long {STUB_STARTUP_CALLS:#x}
        """,
        # 0x000D7210: Map Switching eeprom_boot_restore (cold boot) -> count, return slot 0
        0x000D7210: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov #0, r0
            rts
            nop
            .balign 4
        1:  .long {STUB_COLD_CALLS:#x}
        """,
        # 0x000D7330: Map Switching eeprom_warm_sync (warm reinit) -> count, return slot 3
        0x000D7330: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov #3, r0
            rts
            nop
            .balign 4
        1:  .long {STUB_WARM_CALLS:#x}
        """,
    }
    for addr, text in stubs.items():
        code = _assemble_stub(addr, text, build_dir, f"stub_{addr:08x}")
        fixture[addr : addr + len(code)] = code
    warm_stubs = base_verifier.install_warm_reinit_fixture(fixture)
    return len(stubs) + warm_stubs


def _assert_unstubbed_regions_intact(
    fixture: bytes,
    composed: bytes,
    layout: live_tuning_layout.Layout,
) -> None:
    if fixture[layout.owned_rom.start : layout.owned_rom.end] != composed[layout.owned_rom.start : layout.owned_rom.end]:
        raise VerificationError("simulator fixture mutated Live Tuning owned_rom bytes")
    for name, start, end in PROTECTED_UNSTUBBED_RANGES:
        if fixture[start:end] != composed[start:end]:
            raise VerificationError(
                f"simulator fixture mutated protected unstubbed region {name} "
                f"({start:#010x}..{end:#010x})"
            )


def assemble_all_units(
    layout: live_tuning_layout.Layout,
    parsed_by_unit: dict,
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
                for idx, (a, b) in enumerate(zip(blob, tracked[unit.key]))
                if a != b
            )
            raise VerificationError(
                f"{unit.key}: GNU sh-elf-as output differs from tracked payload at "
                f"{unit.span.start + first:#010x}"
            )
        if digest != unit.expected_sha256:
            raise VerificationError(
                f"{unit.key}: GNU SHA-256 {digest} != {unit.expected_sha256}"
            )
        assembled[unit.key] = blob
        if verbose:
            print(f"assembled {unit.key}: {len(blob)} bytes sha256={digest}")
    return assembled


def _clean_simulator_env(**overrides: str) -> dict[str, str]:
    """Return a child environment stripped of inherited VQ_SH_* variables."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("VQ_SH_")
    }
    env.update(overrides)
    return env


def _elf_symbol_address(elf_path: Path, symbol: str) -> int:
    """Resolve one defined ELF symbol address via sh-elf-nm."""
    output = base_verifier.run_command(
        [base_verifier.NM, "-n", "--defined-only", str(elf_path)]
    ).stdout
    for line in output.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[2] == symbol:
            return int(parts[0], 16)
    raise VerificationError(f"{elf_path.name}: missing symbol {symbol!r}")


def _find_statement_pc(parsed_unit, start_label: str, insn_text: str) -> int:
    start_pc = parsed_unit.labels[start_label]
    for st in parsed_unit.statements:
        if st.kind == "instruction" and st.address >= start_pc and st.text == insn_text:
            return st.address
    raise VerificationError(
        f"could not locate instruction {insn_text!r} after label {start_label!r}"
    )


def _expected_post_unmask_pc(parsed_unit, unmask_pc: int) -> int:
    """Derive exact SH7058S Section 6.6 post-unmask IRQ acceptance PC.

    `ldc rN, sr` inhibits maskable interrupts for the immediately following
    instruction (`unmask_pc + 2`). If that inhibited instruction is `bra target`
    with its delay slot, acceptance occurs at `target`; otherwise acceptance
    occurs at `unmask_pc + 4`.
    """
    common = live_tuning_assembly.common
    next_st = parsed_unit.statement_by_address.get(unmask_pc + 2)
    if next_st is None or next_st.kind != "instruction":
        raise VerificationError(
            f"missing instruction after SR unmask at {unmask_pc:#010x}"
        )
    mnemonic = common._mnemonic(next_st)
    if mnemonic == "bra":
        return common._source_target(parsed_unit, next_st)
    if mnemonic in common.DELAYED_CONTROL_MNEMONICS:
        raise VerificationError(
            f"unsupported delayed transfer {next_st.text!r} after SR unmask "
            f"at {unmask_pc:#010x}"
        )
    return unmask_pc + 4


def _run_irq_atomicity_passes(
    irq_elf: Path,
    protocol_parsed,
    build_dir: Path,
    *,
    verbose: bool = False,
) -> list[dict[str, object]]:
    """Run dedicated VQ_SH_IRQ_* passes proving SR.I=15 deferral & atomicity."""
    expected_handler = _elf_symbol_address(irq_elf, "_lt_irq_handler")
    specs = (
        (
            "scalar8",
            _find_statement_pc(protocol_parsed, "lt_scset_ms8", "mov.w r2,@r1"),
            _find_statement_pc(protocol_parsed, "lt_scset_ms8", "ldc r14,sr"),
        ),
        (
            "map_commit",
            _find_statement_pc(protocol_parsed, "lt_mc_publish", "mov.l r7,@r1"),
            _find_statement_pc(protocol_parsed, "lt_mc_pub_done", "ldc r3,sr"),
        ),
        (
            "write_small",
            _find_statement_pc(protocol_parsed, "lt_ws_write_u16", "mov.w r0,@r3"),
            _find_statement_pc(protocol_parsed, "lt_ws_write_done", "ldc r14,sr"),
        ),
    )
    results: list[dict[str, object]] = []
    for target, trigger_pc, unmask_pc in specs:
        if trigger_pc >= unmask_pc:
            raise VerificationError(
                f"IRQ atomicity {target}: trigger {trigger_pc:#010x} >= unmask {unmask_pc:#010x}"
            )
        expected_accepted = _expected_post_unmask_pc(protocol_parsed, unmask_pc)
        report_path = build_dir / f"lt_irq_{target}.report"
        env = _clean_simulator_env(
            VQ_SH_HIGH_RAM_BASE=f"{base_verifier.TEST_RAM_BASE:#x}",
            VQ_SH_IRQ_PC=f"{trigger_pc:x}",
            VQ_SH_IRQ_COUNT="1",
            VQ_SH_IRQ_LEVEL="8",
            VQ_SH_IRQ_VECTOR="80",
            VQ_SH_IRQ_REPORT=str(report_path),
        )
        proc = subprocess.run(
            [
                base_verifier.RUN,
                f"--memory-region={base_verifier.TEST_RAM_BASE:#x},64k",
                str(irq_elf),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
            check=False,
        )
        out = proc.stdout + proc.stderr
        if proc.returncode != 0:
            raise VerificationError(
                f"IRQ atomicity pass {target} exited {proc.returncode}:\n{out.strip()}"
            )
        expected_marker = f"VQ_SH_ELF_LT_IRQ_ATOM status=PASS target={target} hits=1"
        if expected_marker not in out:
            raise VerificationError(
                f"IRQ atomicity pass {target} missing {expected_marker!r}:\n{out.strip()}"
            )
        if not report_path.exists():
            raise VerificationError(f"IRQ atomicity pass {target} wrote no report")
        report_text = report_path.read_text(encoding="utf-8")
        if "status=PENDING" in report_text or "status=UNRETURNED" in report_text:
            raise VerificationError(
                f"IRQ atomicity pass {target} incomplete delivery:\n{report_text}"
            )
        rows = report_text.splitlines()
        if len(rows) != 2:
            raise VerificationError(
                f"IRQ atomicity pass {target} expected 2 report lines, got {len(rows)}:\n{report_text}"
            )
        entry_match = re.fullmatch(
            r"triggered=([0-9a-fA-F]{8}) accepted=([0-9a-fA-F]{8}) "
            r"handler=([0-9a-fA-F]{8}) sr=([0-9a-fA-F]{8})",
            rows[0],
        )
        return_match = re.fullmatch(
            r"returned=([0-9a-fA-F]{8}) sp=([0-9a-fA-F]{8})",
            rows[1],
        )
        if not entry_match or not return_match:
            raise VerificationError(
                f"IRQ atomicity pass {target} malformed report:\n{report_text}"
            )
        rep_trig = int(entry_match.group(1), 16)
        rep_acc = int(entry_match.group(2), 16)
        rep_handler = int(entry_match.group(3), 16)
        rep_sr = int(entry_match.group(4), 16)
        rep_ret = int(return_match.group(1), 16)
        rep_sp = int(return_match.group(2), 16)
        if rep_trig != trigger_pc:
            raise VerificationError(
                f"IRQ atomicity {target}: triggered={rep_trig:#010x} != {trigger_pc:#010x}"
            )
        if trigger_pc <= rep_acc <= unmask_pc:
            raise VerificationError(
                f"IRQ atomicity {target}: IRQ accepted at {rep_acc:#010x} inside "
                f"masked critical section [{trigger_pc:#010x}, {unmask_pc:#010x}]"
            )
        if rep_acc != expected_accepted:
            raise VerificationError(
                f"IRQ atomicity {target}: accepted={rep_acc:#010x} != "
                f"expected post-unmask {expected_accepted:#010x}"
            )
        if rep_handler != expected_handler:
            raise VerificationError(
                f"IRQ atomicity {target}: handler={rep_handler:#010x} != "
                f"_lt_irq_handler {expected_handler:#010x}"
            )
        if (rep_sr & 0xF0) != 0:
            raise VerificationError(
                f"IRQ atomicity {target}: accepted with masked SR={rep_sr:#010x}"
            )
        if rep_ret != rep_acc:
            raise VerificationError(
                f"IRQ atomicity {target}: returned={rep_ret:#010x} != accepted={rep_acc:#010x}"
            )
        if rep_sp == 0 or (rep_sp & 3) != 0:
            raise VerificationError(
                f"IRQ atomicity {target}: invalid returned sp={rep_sp:#010x}"
            )
        if verbose:
            print(
                f"IRQ atomicity {target}: triggered={rep_trig:#010x} "
                f"unmask={unmask_pc:#010x} accepted={rep_acc:#010x} "
                f"handler={rep_handler:#010x} returned={rep_ret:#010x} "
                f"sp={rep_sp:#010x} sr={rep_sr:#010x}"
            )
        results.append({
            "target": target,
            "trigger_pc": trigger_pc,
            "unmask_pc": unmask_pc,
            "accepted_pc": rep_acc,
            "handler_pc": rep_handler,
            "returned_pc": rep_ret,
            "sp": rep_sp,
        })
    return results


def verify(verbose: bool = False, check_toolchain: bool = True) -> dict:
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
                f"composition SHA-256 {composition.sha256} != "
                f"{layout.expected_composition_sha256}"
            )
        for unit in layout.assembly_units:
            if composition.data[unit.span.start : unit.span.end] != assembled[unit.key]:
                raise VerificationError(
                    f"composition differs from GNU-assembled unit {unit.key}"
                )

        # Build simulator fixture with ZERO RAM-literal relocation.
        fixture = bytearray(composition.data)
        stub_count = _install_stubs(fixture, build_dir)
        fixture_bytes = bytes(fixture)
        _assert_unstubbed_regions_intact(fixture_bytes, composition.data, layout)

        fixture_path = build_dir / "live-tuning.sim-fixture"
        rom_obj = build_dir / "live-tuning-rom.o"
        fixture_path.write_bytes(fixture_bytes)
        base_verifier.run_command([
            base_verifier.OBJCOPY,
            "-I", "binary",
            "-O", "elf32-sh",
            "-B", "sh",
            "--rename-section", ".data=.rom,alloc,load,code,data,contents",
            str(fixture_path),
            str(rom_obj),
        ])

        helpers_src = build_dir / "lt_helpers.s"
        helpers_obj = build_dir / "lt_helpers.o"
        helpers_src.write_text(LT_HELPERS_ASM, encoding="utf-8")
        base_verifier.run_command([
            base_verifier.AS, "--big", "--isa=sh2e",
            "-o", str(helpers_obj), str(helpers_src),
        ])

        elf_path = build_dir / "live_tuning_harness.elf"
        irq_elf_path = build_dir / "live_tuning_irq_atom.elf"
        common_gcc = [
            base_verifier.GCC,
            "-m2e", "-mb", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
            f"-Wl,-Ttext-segment={base_verifier.DRIVER_TEXT_BASE:#x}",
            "-Wl,--section-start=.rom=0",
        ]
        base_verifier.run_command(
            [*common_gcc, "-o", str(elf_path), str(HARNESS_SOURCE), str(helpers_obj), str(rom_obj)],
            timeout=120,
        )
        base_verifier.run_command(
            [
                *common_gcc, "-DLT_IRQ_ATOM_TEST",
                "-o", str(irq_elf_path), str(HARNESS_SOURCE), str(helpers_obj), str(rom_obj),
            ],
            timeout=120,
        )
        for elf in (elf_path, irq_elf_path):
            try:
                require_separate_storage(elf, ((base_verifier.TEST_RAM_BASE, 65536),))
            except (ELFStorageError, OSError) as error:
                raise VerificationError(f"ELF storage separation ({elf.name}): {error}") from error

        # Trace all 3 Live Tuning units, non-exec data/reserved ROM
        # (0x000DBF00..0x000DC400), and all 5 startup chain wrappers
        # (including 0x000D22A0..0x000D2300 for warm-reinit @r15 verification).
        trace_path = build_dir / "live_tuning.pc-trace"
        trace_ranges = ",".join((
            f"{layout.owned_rom.start:x}:{layout.configuration.start:x}",
            f"{layout.configuration.start:x}:{layout.owned_rom.end:x}",
            "d22a0:d2300",
            "d38a0:d38fc",
            "d42f0:d4340",
            "d8100:d8130",
        ))
        env = _clean_simulator_env(
            VQ_SH_HIGH_RAM_BASE=f"{base_verifier.TEST_RAM_BASE:#x}",
            VQ_SH_PC_TRACE_FILE=str(trace_path),
            VQ_SH_PC_TRACE_FORMAT="v1",
            VQ_SH_PC_TRACE_RANGES=trace_ranges,
        )
        before_elf = elf_path.read_bytes()
        proc = subprocess.run(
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
            raise VerificationError(
                f"sh-elf-run exited {proc.returncode}:\n{run_out.strip()}{tail}"
            )
        if verbose:
            print(run_out.strip())

        match = re.search(
            r"^VQ_SH_ELF_LIVE_TUNING status=PASS cases=([1-9][0-9]*)$",
            run_out,
            re.MULTILINE,
        )
        if not match:
            raise VerificationError(f"simulator harness missing PASS marker:\n{run_out}")
        cases = int(match.group(1))

        # Bind every traced PC against exact composition bytes & parsed instructions.
        common = live_tuning_assembly.common
        insn_by_pc: dict[int, tuple[str, object]] = {}
        delayed_transfers: set[int] = set()
        for unit in layout.assembly_units:
            for st in parsed[unit.key].statements:
                if st.kind == "instruction":
                    insn_by_pc[st.address] = (unit.key, st)
                    if common._mnemonic(st) in common.DELAYED_CONTROL_MNEMONICS:
                        delayed_transfers.add(st.address)
        delay_slot_pcs = {pc + 2 for pc in delayed_transfers}

        trace_records = base_verifier.read_pc_trace(trace_path)
        executed_pcs: set[int] = set()
        warm_direct_hits = 0
        warm_fallback_hits = 0
        for idx, (pc, opcode, delay) in enumerate(trace_records):
            if 0 <= pc < len(composition.data) - 1:
                expected_op = int.from_bytes(composition.data[pc : pc + 2], "big")
                if opcode != expected_op:
                    raise VerificationError(
                        f"opcode mismatch at {pc:#010x}: "
                        f"sim={opcode:#06x} rom={expected_op:#06x}"
                    )
            if layout.configuration.start <= pc < layout.owned_rom.end:
                raise VerificationError(
                    f"executed non-executable Live Tuning ROM data/reserved "
                    f"address: {pc:#010x}"
                )
            if layout.owned_rom.start <= pc < layout.configuration.start:
                if pc not in insn_by_pc:
                    raise VerificationError(
                        f"executed non-instruction address inside Live Tuning ROM: {pc:#010x}"
                    )
            if pc in delayed_transfers:
                if idx + 1 >= len(trace_records):
                    raise VerificationError(
                        f"delayed transfer at {pc:#010x} missing traced delay slot"
                    )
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

        # Require 100% of all 27 Live Tuning code entries AND all 5 startup chain entries.
        covered_entries = [
            region.key for region in layout.code_regions if region.entry in executed_pcs
        ]
        missing_entries = [
            f"{region.key}@{region.entry:#010x}"
            for region in layout.code_regions
            if region.entry not in executed_pcs
        ]
        if missing_entries:
            raise VerificationError(
                f"unexecuted Live Tuning entries: {', '.join(missing_entries)}"
            )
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
        unit_coverage: dict[str, tuple[int, int]] = {}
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
            unit_coverage[unit.key] = (u_cov, len(u_pcs))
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
                "Live Tuning per-unit instruction coverage below floor: "
                + "; ".join(unit_failures)
            )
        if coverage_ratio < MIN_INSTRUCTION_COVERAGE:
            raise VerificationError(
                f"Live Tuning instruction coverage {covered_insns}/{total_insns} "
                f"({100.0 * coverage_ratio:.1f}%) is below {100.0 * MIN_INSTRUCTION_COVERAGE:.0f}%"
            )

        irq_passes = _run_irq_atomicity_passes(
            irq_elf_path, parsed["protocol"], build_dir, verbose=verbose
        )

        return {
            "composition_sha256": composition.sha256,
            "instruction_count": total_insns,
            "covered_instructions": covered_insns,
            "entries": len(layout.code_regions),
            "covered_entries": len(covered_entries),
            "cases": cases,
            "irq_atomicity_passes": len(irq_passes),
            "stub_count": stub_count,
            "output": run_out.strip(),
        }


def main(argv=None) -> int:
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
