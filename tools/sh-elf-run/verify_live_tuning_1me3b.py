#!/usr/bin/env python3
"""Verify exact 1ME3B (SH7059 VQ37VHR) Live Tuning (`LTCF` v1) with GNU SH-2E tools.

Independently assembles all three 1ME3B Live Tuning SH-2E units (`hooks`,
`wrappers`, `protocol`), checks byte-for-byte identity against
`patches/live-tuning-1me3b-payloads.toml` and the SHA-locked 2-layer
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
from patches import map_switching_assembly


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

# Simulator-only stub telemetry block in test RAM (0x0100FE00..0x0100FE7F).
STUB_LOG = 0x0100FE00
STUB_MAIN_CALLS = STUB_LOG + 0x00
STUB_SLE1_CALLS = STUB_LOG + 0x04
STUB_STARTUP_CALLS = STUB_LOG + 0x08
STUB_HCAN_INIT_CNT = STUB_LOG + 0x0C
STUB_EARLY_CALLS = STUB_LOG + 0x10
STUB_EARLY_PR = STUB_LOG + 0x14
STUB_EARLY_SP = STUB_LOG + 0x18
STUB_WARMI_CALLS = STUB_LOG + 0x1C
STUB_WARMI_PR = STUB_LOG + 0x20
STUB_WARMI_SP = STUB_LOG + 0x24
STUB_SCI2_ACQ_CNT = STUB_LOG + 0x28
STUB_SCI2_REL_CNT = STUB_LOG + 0x2C
STUB_SLE1_REGS = STUB_LOG + 0x40

HCAN_INIT_SENTINEL = 0x5A5A1234

# Unstubbed ROM regions that MUST remain byte-identical to composition.data.
PROTECTED_UNSTUBBED_RANGES = (
    ("stock_fused_interp", 0x000288B4, 0x0002BF3A),
    ("stock_warm_pool", 0x0002E098, 0x0002E09C),
    ("stock_cold_trampoline", 0x0002E136, 0x0002E13C),
    ("stock_cold_pool", 0x0002E18C, 0x0002E190),
    ("stock_cold_callsite", 0x0002E40E, 0x0002E412),
    ("stock_warm_callsite", 0x0002DF78, 0x0002DF7E),
    ("mscf_core_adapters", 0x0013B108, 0x0013D0C0),
    ("mscf_ign_state_adapter", 0x0013E080, 0x0013E100),
    ("mscf_cf_eeprom_startup", 0x0013F000, 0x00140000),
)

CONDITIONAL_BRANCH_MNEMONICS = frozenset({"bt", "bf", "bt/s", "bf/s"})
CONDITIONAL_DELAYED_MNEMONICS = frozenset({"bt/s", "bf/s"})

# Defensive / precondition-unreachable single-outcome conditional branches.
# hooks MUST maintain 100% (15/15) both-outcome coverage with an empty allowlist.
# Any unexpected single-outcome or unexecuted conditional branch fails the gate.
ALLOWED_SINGLE_OUTCOME_BRANCHES: dict[str, dict[int, tuple[str, str]]] = {
    "hooks": {},
    "wrappers": {
        0x00140548: ("fallthrough", "lt_ram_init_tail: defensive total==0 scalar descriptor guard"),
        0x00140558: ("taken", "lt_ram_init_tail: 16-entry loop cap terminated at 7 by rom_addr==0"),
    },
    "protocol": {
        0x00140A8E: ("taken", "dispatch: final opcode 0x2B after 0x20..0x2C range check"),
        0x00140DB0: ("fallthrough", "OP_MAP_PREP: defensive max_slots==0 guard (1ME3B=16)"),
        0x00140E08: ("fallthrough", "OP_MAP_COMMIT: defensive slot>=max_slots re-check"),
        0x00140E16: ("fallthrough", "OP_MAP_COMMIT: defensive busy-slot re-check after PREP"),
        0x00140E6A: ("fallthrough", "OP_MAP_COMMIT: defensive window_count==0 guard (1ME3B=6)"),
        0x00140F92: ("fallthrough", "OP_UNMAP: defensive max_slots==0 guard (1ME3B=16)"),
        0x00141006: ("fallthrough", "OP_WRITE_SMALL: defensive max_slots==0 guard (1ME3B=16)"),
        0x001413C2: ("fallthrough", "OP_SCALAR_SET: defensive rom_addr==0 descriptor guard"),
        0x001414D2: ("fallthrough", "OP_SCALAR_REVERT: defensive rom_addr==0 descriptor guard"),
        0x0014160C: ("fallthrough", "lt_memcpy: defensive len==0 guard"),
        0x00141646: ("fallthrough", "lt_check_overlap: defensive max_slots==0 guard (1ME3B=16)"),
        0x00141686: ("taken", "lt_check_monotonic: defensive fallback when neither axis flag set"),
        0x00141692: ("fallthrough", "lt_mono_u8: defensive len<2 re-check"),
        0x001416B4: ("fallthrough", "lt_mono_u16: defensive len<4 re-check"),
        0x001416BA: ("fallthrough", "lt_mono_u16: defensive odd-len re-check"),
        0x001416E6: ("fallthrough", "lt_restore_all_direct_scalars: defensive scalar_count==0 guard"),
        0x001416F0: ("fallthrough", "lt_restore_all_direct_scalars: defensive rom_addr==0 guard"),
        0x001416FE: ("fallthrough", "lt_restore_all_direct_scalars: defensive total==0 guard"),
    },
}

# SH-2E harness assembly helpers (register/MACL/SR/PR/SP-checked invoke,
# stock cold/warm startup-site caller, trapa #0x40 SLE1 ISR probe, and
# vector-80 maskable IRQ atomicity observer).
LT_1ME3B_HELPERS_ASM = r"""
    .text
    .balign 4

/* void lt_invoke_checked(struct lt_call_args *args)
 *   +0x00 entry      +0x04 r4         +0x08 r5         +0x0C r6
 *   +0x10 r7         +0x14 stack0     +0x18 macl_in    +0x1C macl_out
 *   +0x20 result_r0  +0x24 sr_in_mask +0x28 sr_out     +0x2C regs_ok
 *   +0x30 call_pr    +0x34 call_sp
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
    mov r15,r0
    mov.l r0,@(0x34,r8)
    mov.l .L_after_jsr_addr,r0
    mov.l r0,@(0x30,r8)

    mov.l @(0x00,r8),r0
    mov.l @(0x04,r8),r4
    mov.l @(0x08,r8),r5
    mov.l @(0x0C,r8),r6
    mov.l @(0x10,r8),r7
    jsr @r0
    nop
.L_after_jsr:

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
.L_s9:              .long 0x09090909
.L_s10:             .long 0x0A0A0A0A
.L_s11:             .long 0x0B0B0B0B
.L_s12:             .long 0x0C0C0C0C
.L_s13:             .long 0x0D0D0D0D
.L_s14:             .long 0x0E0E0E0E
.L_sr_clear_i:      .long 0xFFFFFF0F
.L_after_jsr_addr:  .long .L_after_jsr
    .size _lt_invoke_checked,.-_lt_invoke_checked

/* uint32_t lt_invoke_startup_site(uint32_t site_addr)
 *   Enters a real stock startup callsite (0x0002E40E cold or 0x0002DF78 warm)
 *   with a return address pushed on the stack so the 6-byte return boundary at
 *   0x0002E412 / 0x0002DF7E (`lds.l @r15+,pr; rts; nop`) returns cleanly while
 *   checking r8..r14 and r15 preservation.
 */
    .balign 4
    .global _lt_invoke_startup_site
    .type _lt_invoke_startup_site,@function
_lt_invoke_startup_site:
    sts.l pr,@-r15
    mov.l r8,@-r15
    mov.l r9,@-r15
    mov.l r10,@-r15
    mov.l r11,@-r15
    mov.l r12,@-r15
    mov.l r13,@-r15
    mov.l r14,@-r15
    mov r15,r0
    mov.l r0,@-r15

    mov.l .L_ss_s8,r8
    mov.l .L_ss_s9,r9
    mov.l .L_ss_s10,r10
    mov.l .L_ss_s11,r11
    mov.l .L_ss_s12,r12
    mov.l .L_ss_s13,r13
    mov.l .L_ss_s14,r14

    mov.l .L_site_ret_addr,r0
    mov.l r0,@-r15
    jmp @r4
    nop
.L_site_ret:
    mov.l @r15+,r1
    cmp/eq r1,r15
    bf .L_ss_bad
    mov.l .L_ss_s8,r1
    cmp/eq r1,r8
    bf .L_ss_bad
    mov.l .L_ss_s9,r1
    cmp/eq r1,r9
    bf .L_ss_bad
    mov.l .L_ss_s10,r1
    cmp/eq r1,r10
    bf .L_ss_bad
    mov.l .L_ss_s11,r1
    cmp/eq r1,r11
    bf .L_ss_bad
    mov.l .L_ss_s12,r1
    cmp/eq r1,r12
    bf .L_ss_bad
    mov.l .L_ss_s13,r1
    cmp/eq r1,r13
    bf .L_ss_bad
    mov.l .L_ss_s14,r1
    cmp/eq r1,r14
    bf .L_ss_bad
    mov #1,r0
    bra .L_ss_done
    nop
.L_ss_bad:
    mov #0,r0
.L_ss_done:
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
.L_ss_s8:           .long 0x08080808
.L_ss_s9:           .long 0x09090909
.L_ss_s10:          .long 0x0A0A0A0A
.L_ss_s11:          .long 0x0B0B0B0B
.L_ss_s12:          .long 0x0C0C0C0C
.L_ss_s13:          .long 0x0D0D0D0D
.L_ss_s14:          .long 0x0E0E0E0E
.L_site_ret_addr:   .long .L_site_ret
    .size _lt_invoke_startup_site,.-_lt_invoke_startup_site

/* void lt_invoke_sle1_probe(uint32_t out_regs[10])
 *   Executes trapa #0x40 -> lt_sle1_isr -> stock 0x00127910 stub -> rte.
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

    /* obs[0..1]: redirect_table[0].{rom_addr, ram_addr} */
    mov.l .L_addr_rtbl,r1
    mov.l @r1,r0
    mov.l r0,@(0x00,r2)
    mov.l @(0x04,r1),r0
    mov.l r0,@(0x04,r2)

    /* obs[2]: redirect_meta[0] */
    mov.l .L_addr_rmeta,r1
    mov.l @r1,r0
    mov.l r0,@(0x08,r2)

    /* obs[3]: LT_STATE +0x00 (unlocked|scan_limit|active_count|prep_valid) */
    mov.l .L_addr_state,r1
    mov.l @r1,r0
    mov.l r0,@(0x0C,r2)

    /* obs[4]: MS_THROTTLE_SHADOW (0xFFFF0C38, u16) */
    mov.l .L_addr_thr,r1
    mov.w @r1,r0
    extu.w r0,r0
    mov.l r0,@(0x10,r2)

    /* obs[5..6]: MB22 CTRL0 & CTRL2 (16-bit mov.w only!) */
    mov.l .L_addr_mb22,r1
    mov.w @r1,r0
    extu.w r0,r0
    mov.l r0,@(0x14,r2)
    mov.w @(0x04,r1),r0
    extu.w r0,r0
    mov.l r0,@(0x18,r2)

    /* obs[7..8]: MB26 CTRL0 & CTRL2 (16-bit mov.w only!) */
    mov.l .L_addr_mb26,r1
    mov.w @r1,r0
    extu.w r0,r0
    mov.l r0,@(0x1C,r2)
    mov.w @(0x04,r1),r0
    extu.w r0,r0
    mov.l r0,@(0x20,r2)

    /* obs[9]: MBIMR1 (0xFFFFD850, 16-bit mov.w only!) */
    mov.l .L_addr_mbimr1,r1
    mov.w @r1,r0
    extu.w r0,r0
    mov.l r0,@(0x24,r2)

    /* obs[10]: LT_STATE +0x14 (stream_seq|resp_pending|lt_tx_active|lt_tx_age) */
    mov.l .L_addr_state,r1
    mov.l @(0x14,r1),r0
    mov.l r0,@(0x28,r2)

    /* obs[11]: LT_SCALAR_SHADOW +0x00 (SCALAR0, 0xFFFF1040, u16) */
    mov.l .L_addr_scalar0,r1
    mov.w @r1,r0
    extu.w r0,r0
    mov.l r0,@(0x2C,r2)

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
.L_addr_rtbl:    .long 0xFFFF1080
.L_addr_rmeta:   .long 0xFFFF1100
.L_addr_state:   .long 0xFFFF1000
.L_addr_thr:     .long 0xFFFF0C38
.L_addr_mb22:    .long 0xFFFFDBC0
.L_addr_mb26:    .long 0xFFFFDC40
.L_addr_mbimr1:  .long 0xFFFFD850
.L_addr_scalar0: .long 0xFFFF1040
    .size _lt_irq_handler,.-_lt_irq_handler
"""


class VerificationError(RuntimeError):
    """Raised when the 1ME3B Live Tuning executable gate fails."""


def require_no_hcan_reg_movl(parsed_by_unit: dict) -> None:
    """Reject prohibited 32-bit mov.l accesses across HCAN-II (0xFFFFD800..0xFFFFDDFF)."""
    hcan_start, hcan_end = 0xFFFFD800, 0xFFFFDE00
    for unit_key, parsed in parsed_by_unit.items():
        if not any(row.kind == "instruction" for row in parsed.statements):
            continue
        hcan_labels = {
            label.lower()
            for label, value in map_switching_assembly._long_literals(parsed).items()
            if hcan_start <= value < hcan_end
        }
        if not hcan_labels:
            continue
        hcan_regs: set[str] = set()
        for row in parsed.statements:
            if row.kind != "instruction":
                continue
            text = row.text.lower()
            m_load = re.match(r"mov\.l\s+@\(([^,]+),\s*pc\),\s*r(\d+)$", text)
            if m_load:
                reg = f"r{m_load.group(2)}"
                if m_load.group(1).strip() in hcan_labels:
                    hcan_regs.add(reg)
                else:
                    hcan_regs.discard(reg)
                continue
            m_copy = re.match(r"mov\s+r(\d+),\s*r(\d+)$", text)
            if m_copy:
                src_reg = f"r{m_copy.group(1)}"
                dst_reg = f"r{m_copy.group(2)}"
                if src_reg in hcan_regs:
                    hcan_regs.add(dst_reg)
                else:
                    hcan_regs.discard(dst_reg)
                continue
            for reg in list(hcan_regs):
                if re.search(rf"\bmov\.l\b.*(?:@-?{reg}\b|@\(.*,\s*{reg}\))", text):
                    raise VerificationError(
                        f"{unit_key} {row.address:#x}: prohibited 32-bit mov.l on "
                        f"HCAN-II register/mailbox ({row.text})"
                    )
                if (
                    re.match(rf"(?:mov(?:\.[bwl])?|sub|and|or|xor|shl|shr|ext)\S*\s+.*,\s*{reg}$", text)
                    or re.match(rf"add\s+r\d+,\s*{reg}$", text)
                ):
                    hcan_regs.discard(reg)
            if text.startswith(("jsr ", "bsr ", "rts", "rte", "jmp ")):
                hcan_regs.clear()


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

    Zero RAM literal relocations are applied (`VQ_SH_HIGH_RAM_BASE=0x01000000`
    and `VQ_SH_M95320_BASE=0x01010000`). All 39 stock interpolation routines
    and ALL MSCF code regions (startup_wrapper, eeprom_boot_restore,
    eeprom_warm_sync, cruise_free_startup_init, limiter_commit, and all 6
    adapters) execute verbatim from ROM.
    """
    stubs = {
        # 0x0002BF9E: stock early cold init callee -> capture PR, SP, count, rts
        0x0002BF9E: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            sts pr, r0
            mov.l r0, @(4, r1)
            mov.l r15, @(8, r1)
            rts
            nop
            .balign 4
        1:  .long {STUB_EARLY_CALLS:#x}
        """,
        # 0x0002C0CE: stock early warm init callee -> capture PR, SP, count, rts
        0x0002C0CE: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            sts pr, r0
            mov.l r0, @(4, r1)
            mov.l r15, @(8, r1)
            rts
            nop
            .balign 4
        1:  .long {STUB_WARMI_CALLS:#x}
        """,
        # 0x0003357C: stock startup initializer -> count and return
        0x0003357C: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .balign 4
        1:  .long {STUB_STARTUP_CALLS:#x}
        """,
        # 0x00099F7C: stock SCI2 acquire (called by real eeprom_boot_restore)
        0x00099F7C: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .balign 4
        1:  .long {STUB_SCI2_ACQ_CNT:#x}
        """,
        # 0x0009A01E: stock SCI2 release (called by real eeprom_boot_restore)
        0x0009A01E: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            rts
            nop
            .balign 4
        1:  .long {STUB_SCI2_REL_CNT:#x}
        """,
        # 0x0011F2EC: stock hcan1_init -> count and return distinctive sentinel r0
        0x0011F2EC: f"""
            mov.l 1f, r1
            mov.l @r1, r0
            add #1, r0
            mov.l r0, @r1
            mov.l 2f, r0
            rts
            nop
            .balign 4
        1:  .long {STUB_HCAN_INIT_CNT:#x}
        2:  .long {HCAN_INIT_SENTINEL:#x}
        """,
        # 0x00021240: stock 10.24 ms main task -> count call, return with SR.I == 15
        0x00021240: f"""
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
        # 0x00127910: stock SLE1 ISR -> snapshot r0..r7, pr, r15, count, rte
        0x00127910: f"""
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
        # Return boundaries immediately after real stock cold/warm callsites:
        # 0x0002E412 (after `bsr 0x0002E136; nop`) and 0x0002DF7E (after `jsr @r1; nop`).
        0x0002E412: """
            lds.l @r15+, pr
            rts
            nop
        """,
        0x0002DF7E: """
            lds.l @r15+, pr
            rts
            nop
        """,
    }
    for addr, text in stubs.items():
        code = _assemble_stub(addr, text, build_dir, f"stub_{addr:08x}")
        fixture[addr : addr + len(code)] = code
    return len(stubs)


def _assert_unstubbed_regions_intact(
    fixture: bytes,
    composed: bytes,
    layout: live_tuning_layout.Layout,
) -> None:
    if fixture[layout.owned_rom.start : layout.owned_rom.end] != composed[layout.owned_rom.start : layout.owned_rom.end]:
        raise VerificationError("simulator fixture mutated 1ME3B Live Tuning owned_rom bytes")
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
            print(f"assembled 1ME3B {unit.key}: {len(blob)} bytes sha256={digest}")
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


def _base_sim_env(**extra: str) -> dict[str, str]:
    """Build exact 1ME3B simulator memory + M95320 EEPROM environment."""
    return _clean_simulator_env(
        VQ_SH_HIGH_RAM_BASE=f"{base_verifier.TEST_RAM_BASE:#x}",
        VQ_SH_M95320_BASE=f"{base_verifier.M95320_BASE:#x}",
        VQ_SH_M95320_SCI2_BASE="0xfffff010",
        VQ_SH_M95320_CS_ADDR="0xfffff73e",
        VQ_SH_M95320_CS_MASK="0x10",
        **extra,
    )


def _sim_memory_args() -> list[str]:
    return [
        f"--memory-region={base_verifier.TEST_RAM_BASE:#x},64k",
        f"--memory-region={base_verifier.M95320_BASE:#x},8k",
    ]


def _elf_symbol_address(elf_path: Path, symbol: str) -> int:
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


def _verify_branch_outcomes(
    unit_keys: tuple[str, ...],
    conditional_branches: dict[int, tuple[str, object, int]],
    branch_outcomes: dict[int, set[str]],
    *,
    allowed_single_outcome: dict[str, dict[int, tuple[str, str]]] = ALLOWED_SINGLE_OUTCOME_BRANCHES,
    verbose: bool = False,
) -> dict[str, tuple[int, int]]:
    """Enforce conditional branch (bt/bf/bt/s/bf/s) outcome coverage per unit."""
    branch_coverage: dict[str, tuple[int, int]] = {}
    failures: list[str] = []
    for unit_key in unit_keys:
        u_branches = sorted(
            pc for pc, (uk, _, _) in conditional_branches.items() if uk == unit_key
        )
        u_branch_set = set(u_branches)
        allow = allowed_single_outcome.get(unit_key, {})
        stale = sorted(set(allow) - u_branch_set)
        if stale:
            failures.append(
                f"{unit_key}: stale single-outcome branch allowlist entries: "
                + ", ".join(f"{pc:#010x}" for pc in stale)
            )
        u_both = [
            pc for pc in u_branches if branch_outcomes.get(pc) == {"taken", "fallthrough"}
        ]
        u_incomplete = [
            pc for pc in u_branches if branch_outcomes.get(pc) != {"taken", "fallthrough"}
        ]
        branch_coverage[unit_key] = (len(u_both), len(u_branches))
        if verbose:
            b_ratio = len(u_both) / len(u_branches) if u_branches else 1.0
            print(
                f"  branches={unit_key}: {len(u_both)}/{len(u_branches)} both-outcomes "
                f"({100.0 * b_ratio:.2f}%, allowlisted={len(allow)})"
            )
        for pc in u_incomplete:
            st = conditional_branches[pc][1]
            seen = branch_outcomes.get(pc, set())
            seen_desc = ",".join(sorted(seen)) or "none"
            if pc in allow and seen == {allow[pc][0]}:
                if verbose:
                    print(
                        f"    allowlisted-branch {pc:#010x}: {st.text} "
                        f"[seen={seen_desc}; {allow[pc][1]}]"
                    )
                continue
            failures.append(
                f"{unit_key} {pc:#010x} ({st.text}): seen={seen_desc}"
            )
    if failures:
        raise VerificationError(
            "1ME3B Live Tuning conditional branch outcome coverage failure: "
            + "; ".join(failures[:12])
        )
    return branch_coverage


def _expected_post_unmask_pc(parsed_unit, unmask_pc: int) -> int:
    """Derive exact SH7059 Section 6.6 post-unmask IRQ acceptance PC."""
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
    parsed_by_unit: dict,
    build_dir: Path,
    *,
    verbose: bool = False,
) -> list[dict[str, object]]:
    """Run 4 dedicated VQ_SH_IRQ_* passes proving SR.I=15 deferral & atomicity."""
    expected_handler = _elf_symbol_address(irq_elf, "_lt_irq_handler")
    proto_parsed = parsed_by_unit["protocol"]
    wrap_parsed = parsed_by_unit["wrappers"]
    specs = (
        (
            "map_commit",
            proto_parsed,
            _find_statement_pc(proto_parsed, "lt_mc_publish", "mov.l r7,@r1"),
            _find_statement_pc(proto_parsed, "lt_mc_pub_done", "ldc r3,sr"),
        ),
        (
            "stream_commit_pp",
            proto_parsed,
            _find_statement_pc(proto_parsed, "lt_sc_m1_swap", "mov.l r4,@(0x4,r1)"),
            _find_statement_pc(proto_parsed, "lt_sc_m1_swap", "ldc r3,sr"),
        ),
        (
            "revert_all",
            proto_parsed,
            _find_statement_pc(proto_parsed, "lt_rev_args_ok", "mov.b r0,@(0x1,r8)"),
            _find_statement_pc(proto_parsed, "lt_rev_done", "ldc r13,sr"),
        ),
        (
            "hcan1_init",
            wrap_parsed,
            _find_statement_pc(wrap_parsed, "lt_hcan1_init_wrapper", "mov.w r0,@r1"),
            _find_statement_pc(wrap_parsed, "lt_hcan1_init_wrapper", "ldc r8,sr"),
        ),
    )
    results: list[dict[str, object]] = []
    for target, unit_parsed, trigger_pc, unmask_pc in specs:
        if trigger_pc >= unmask_pc:
            raise VerificationError(
                f"IRQ atomicity {target}: trigger {trigger_pc:#010x} >= unmask {unmask_pc:#010x}"
            )
        expected_accepted = _expected_post_unmask_pc(unit_parsed, unmask_pc)
        report_path = build_dir / f"lt_1me3b_irq_{target}.report"
        env = _base_sim_env(
            VQ_SH_IRQ_PC=f"{trigger_pc:x}",
            VQ_SH_IRQ_COUNT="1",
            VQ_SH_IRQ_LEVEL="8",
            VQ_SH_IRQ_VECTOR="80",
            VQ_SH_IRQ_REPORT=str(report_path),
        )
        proc = subprocess.run(
            [base_verifier.RUN, *_sim_memory_args(), str(irq_elf)],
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
        expected_marker = f"VQ_SH_ELF_LT_1ME3B_IRQ_ATOM status=PASS target={target} hits=1"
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
                f"1ME3B IRQ atomicity {target}: triggered={rep_trig:#010x} "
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

        fixture_path = build_dir / "live-tuning-1me3b.sim-fixture"
        rom_obj = build_dir / "live-tuning-1me3b-rom.o"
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

        helpers_src = build_dir / "lt_1me3b_helpers.s"
        helpers_obj = build_dir / "lt_1me3b_helpers.o"
        helpers_src.write_text(LT_1ME3B_HELPERS_ASM, encoding="utf-8")
        base_verifier.run_command([
            base_verifier.AS, "--big", "--isa=sh2e",
            "-o", str(helpers_obj), str(helpers_src),
        ])

        driver_text_base = max(
            base_verifier.DRIVER_TEXT_BASE, len(composition.data) + 0x10000
        )
        elf_path = build_dir / "live_tuning_1me3b_harness.elf"
        irq_elf_path = build_dir / "live_tuning_1me3b_irq_atom.elf"
        common_gcc = [
            base_verifier.GCC,
            "-m2e", "-mb", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
            f"-Wl,-Ttext-segment={driver_text_base:#x}",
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
        storage_regions = (
            (base_verifier.TEST_RAM_BASE, 65536),
            (base_verifier.M95320_BASE, base_verifier.M95320_SIZE),
        )
        for elf in (elf_path, irq_elf_path):
            try:
                require_separate_storage(elf, storage_regions)
            except (ELFStorageError, OSError) as error:
                raise VerificationError(f"ELF storage separation ({elf.name}): {error}") from error

        # Trace all 3 Live Tuning units, non-exec data/reserved ROM
        # (0x00142300..0x00142800), and real MSCF startup_wrapper + EEPROM/limiter entries.
        trace_path = build_dir / "live_tuning_1me3b.pc-trace"
        trace_ranges = ",".join((
            f"{layout.owned_rom.start:x}:{layout.configuration.start:x}",
            f"{layout.configuration.start:x}:{layout.owned_rom.end:x}",
            "13f5c0:13f620",
            "13f810:13f9a0",
            "13c660:13c6e0",
        ))
        env = _base_sim_env(
            VQ_SH_PC_TRACE_FILE=str(trace_path),
            VQ_SH_PC_TRACE_FORMAT="v1",
            VQ_SH_PC_TRACE_RANGES=trace_ranges,
        )
        before_elf = elf_path.read_bytes()
        proc = subprocess.run(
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
            raise VerificationError(
                f"sh-elf-run exited {proc.returncode}:\n{run_out.strip()}{tail}"
            )
        if verbose:
            print(run_out.strip())

        match = re.search(
            r"^VQ_SH_ELF_LIVE_TUNING_1ME3B status=PASS cases=([1-9][0-9]*)$",
            run_out,
            re.MULTILINE,
        )
        if not match:
            raise VerificationError(f"simulator harness missing PASS marker:\n{run_out}")
        cases = int(match.group(1))

        # Bind every traced PC against exact composition bytes & parsed instructions.
        common = live_tuning_assembly.common
        insn_by_pc: dict[int, tuple[str, object]] = {}
        unconditional_delayed_transfers: set[int] = set()
        conditional_delayed_branches: dict[int, int] = {}
        conditional_branches: dict[int, tuple[str, object, int]] = {}
        for unit in layout.assembly_units:
            p_unit = parsed[unit.key]
            for st in p_unit.statements:
                if st.kind == "instruction":
                    insn_by_pc[st.address] = (unit.key, st)
                    mnem = common._mnemonic(st)
                    if mnem in CONDITIONAL_BRANCH_MNEMONICS:
                        target = common._source_target(p_unit, st)
                        conditional_branches[st.address] = (unit.key, st, target)
                        if mnem in CONDITIONAL_DELAYED_MNEMONICS:
                            conditional_delayed_branches[st.address] = target
                    elif mnem in common.DELAYED_CONTROL_MNEMONICS:
                        unconditional_delayed_transfers.add(st.address)
        unconditional_delay_slot_pcs = {
            pc + 2 for pc in unconditional_delayed_transfers
        }

        trace_records = base_verifier.read_pc_trace(trace_path)
        executed_pcs: set[int] = set()
        branch_outcomes: dict[int, set[str]] = {
            pc: set() for pc in conditional_branches
        }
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
                    f"executed non-executable 1ME3B Live Tuning ROM data/reserved "
                    f"address: {pc:#010x}"
                )
            if layout.owned_rom.start <= pc < layout.configuration.start:
                if pc not in insn_by_pc:
                    raise VerificationError(
                        f"executed non-instruction address inside 1ME3B Live Tuning ROM: {pc:#010x}"
                    )
            if pc in unconditional_delayed_transfers:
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
            elif pc in conditional_delayed_branches:
                if idx + 1 >= len(trace_records):
                    raise VerificationError(
                        f"conditional delayed branch at {pc:#010x} missing next traced instruction"
                    )
                next_pc, _next_op, next_delay = trace_records[idx + 1]
                target = conditional_delayed_branches[pc]
                if next_pc != pc + 2 or next_delay not in (0, 1):
                    raise VerificationError(
                        f"conditional delayed branch at {pc:#010x} expected next pc "
                        f"{pc + 2:#010x} with delay in {{0,1}}, got {next_pc:#010x} delay={next_delay}"
                    )
                if next_delay == 1:
                    if idx + 2 >= len(trace_records) or trace_records[idx + 2][0] != target:
                        actual_target = (
                            f"{trace_records[idx + 2][0]:#010x}"
                            if idx + 2 < len(trace_records)
                            else "EOF"
                        )
                        raise VerificationError(
                            f"taken conditional delayed branch at {pc:#010x} expected "
                            f"target {target:#010x}, got {actual_target}"
                        )
                    branch_outcomes[pc].add("taken")
                else:
                    branch_outcomes[pc].add("fallthrough")
            elif pc in conditional_branches:
                if idx + 1 < len(trace_records):
                    next_pc = trace_records[idx + 1][0]
                    target = conditional_branches[pc][2]
                    if next_pc == target:
                        branch_outcomes[pc].add("taken")
                    elif next_pc == pc + 2:
                        branch_outcomes[pc].add("fallthrough")
            if pc in unconditional_delay_slot_pcs and delay != 1:
                raise VerificationError(
                    f"delay-slot address {pc:#010x} executed with delay={delay} (expected 1)"
                )
            executed_pcs.add(pc)

        # Verify REAL MSCF startup_wrapper cold & warm paths + limiter_commit executed!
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

        # Require 100% of all 51 1ME3B Live Tuning code-region entries.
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
                f"unexecuted 1ME3B Live Tuning entries: {', '.join(missing_entries)}"
            )

        total_insns = len(insn_by_pc)
        covered_insns = sum(1 for pc in insn_by_pc if pc in executed_pcs)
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
            u_pcs = [pc for pc, (uk, _) in insn_by_pc.items() if uk == unit.key]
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
                    print(f"    uncovered {pc:#010x}: {insn_by_pc[pc][1].text}")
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

        # Verify conditional branch (bt/bf/bt/s/bf/s) outcome coverage per unit.
        branch_coverage = _verify_branch_outcomes(
            tuple(unit.key for unit in layout.assembly_units),
            conditional_branches,
            branch_outcomes,
            verbose=verbose,
        )

        irq_passes = _run_irq_atomicity_passes(
            irq_elf_path, parsed, build_dir, verbose=verbose
        )

        return {
            "composition_sha256": composition.sha256,
            "instruction_count": total_insns,
            "covered_instructions": covered_insns,
            "unit_coverage": unit_coverage,
            "branch_coverage": branch_coverage,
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
