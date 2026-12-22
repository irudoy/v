"""SH-2E assembly helpers, simulator stubs, and static HCAN guard for 1ME3B Live Tuning."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import verify_map_switching as base_verifier

from patches.map_switching import map_switching_assembly

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from patches.live_tuning import live_tuning_layout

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


def _update_hcan_reg_tracking(
    text: str,
    hcan_labels: set[str],
    hcan_regs: set[str],
) -> bool:
    m_load = re.match(r"mov\.l\s+@\(([^,]+),\s*pc\),\s*r(\d+)$", text)
    if m_load:
        reg = f"r{m_load.group(2)}"
        if m_load.group(1).strip() in hcan_labels:
            hcan_regs.add(reg)
        else:
            hcan_regs.discard(reg)
        return True
    m_copy = re.match(r"mov\s+r(\d+),\s*r(\d+)$", text)
    if m_copy:
        src_reg = f"r{m_copy.group(1)}"
        dst_reg = f"r{m_copy.group(2)}"
        if src_reg in hcan_regs:
            hcan_regs.add(dst_reg)
        else:
            hcan_regs.discard(dst_reg)
        return True
    return False


def _check_unit_hcan_reg_movl(
    unit_key: str,
    parsed: map_switching_assembly.ParsedSource,
    hcan_labels: set[str],
) -> None:
    hcan_regs: set[str] = set()
    for row in parsed.statements:
        if row.kind != "instruction":
            continue
        text = row.text.lower()
        if _update_hcan_reg_tracking(text, hcan_labels, hcan_regs):
            continue
        for reg in list(hcan_regs):
            if re.search(rf"\bmov\.l\b.*(?:@-?{reg}\b|@\(.*,\s*{reg}\))", text):
                raise VerificationError(
                    f"{unit_key} {row.address:#x}: prohibited 32-bit mov.l on "
                    f"HCAN-II register/mailbox ({row.text})"
                )
            if re.match(
                rf"(?:mov(?:\.[bwl])?|sub|and|or|xor|shl|shr|ext)\S*\s+.*,\s*{reg}$", text
            ) or re.match(rf"add\s+r\d+,\s*{reg}$", text):
                hcan_regs.discard(reg)
        if text.startswith(("jsr ", "bsr ", "rts", "rte", "jmp ")):
            hcan_regs.clear()


def require_no_hcan_reg_movl(
    parsed_by_unit: Mapping[str, map_switching_assembly.ParsedSource],
) -> None:
    """Reject prohibited 32-bit mov.l accesses across HCAN-II (0xFFFFD800..0xFFFFDDFF)."""
    hcan_start, hcan_end = 0xFFFFD800, 0xFFFFDE00
    for unit_key, parsed in parsed_by_unit.items():
        if not any(row.kind == "instruction" for row in parsed.statements):
            continue
        hcan_labels = {
            label.lower()
            for label, value in map_switching_assembly._long_literals(parsed).items()  # noqa: SLF001
            if hcan_start <= value < hcan_end
        }
        if hcan_labels:
            _check_unit_hcan_reg_movl(unit_key, parsed, hcan_labels)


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
    if (
        fixture[layout.owned_rom.start : layout.owned_rom.end]
        != composed[layout.owned_rom.start : layout.owned_rom.end]
    ):
        raise VerificationError("simulator fixture mutated 1ME3B Live Tuning owned_rom bytes")
    for name, start, end in PROTECTED_UNSTUBBED_RANGES:
        if fixture[start:end] != composed[start:end]:
            raise VerificationError(
                f"simulator fixture mutated protected unstubbed region {name} "
                f"({start:#010x}..{end:#010x})"
            )
