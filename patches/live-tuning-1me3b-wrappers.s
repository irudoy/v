// Startup, standalone HCAN1 mailbox initialization, main-loop transport,
// HCAN1 SLE1 ISR, Mailbox 26 submit, and CRC-16/CCITT-FALSE helpers for
// exact 1ME3B Live Tuning (`LTCF` v1 / Dynamic RamTune).
//
// Layers directly on top of the 1ME3B Map Switching (`MSCF` v2) composition
// without requiring CAN Telemetry v3. Strictly uses 16-bit mov.w transfers
// on HCAN-II mailbox registers (SH7059 Section 17.2.1 prohibits mov.l on
// 16-bit mailbox fields).

// ---------------------------------------------------------------------------
// 1. Startup and early/warm RAM init wrappers @ 0x00140500..0x001405A0 (160 bytes)
// Zero-stack tail-jump entry points sharing a single lt_ram_init_tail body
// (using only r0..r6 + r7 tail target, zero PR or r15 modifications):
//   - lt_startup_wrapper (0x00140500): hooks 0x0002E18C (cold boot) and
//     0x0002E098 (warm operational reinit), tail-jumps MSCF startup_wrapper
//     (0x0013F5C0) preserving PR.
//   - lt_early_ram_init (0x00140510): hooks 0x0002E048 (cold-boot early
//     callee 0x0002BF9E before any hooked interpolation/scalar reader runs).
//   - lt_warm_ram_init (0x00140520): hooks 0x0002E184 (warm-reinit standby
//     check 0x0002C0CE before 0x0002C118 -> 0x00033140 -> lt_r4_2a9f4).
// Zeroes active Live Tuning RAM (0xFFFF1000..0xFFFF5180, 16,768 B = 0x1060
// longwords), seeds direct scalar shadows (0xFFFF1040) from the Flash
// descriptor table (0x00142380), and tail-jumps to @r7.
// ---------------------------------------------------------------------------
.org 0x00140500
lt_startup_wrapper:
mov.l @(lt_startup_chain,pc),r7
bra lt_ram_init_tail
nop

.align 4
lt_startup_chain:
.long 0x0013F5C0

.org 0x00140510
lt_early_ram_init:
mov.l @(lt_early_chain,pc),r7
bra lt_ram_init_tail
nop

.align 4
lt_early_chain:
.long 0x0002BF9E

.org 0x00140520
lt_warm_ram_init:
mov.l @(lt_warm_chain,pc),r7

lt_ram_init_tail:
mov.l @(lt_startup_active_ram,pc),r0
mov.w @(lt_startup_clear_count,pc),r1
mov #0x0,r2
lt_startup_clear_loop:
mov.l r2,@r0
add 0x4,r0
dt r1
bf lt_startup_clear_loop

mov.l @(lt_startup_scalar_table,pc),r1
mov #0x10,r2
mov.l @(lt_startup_scalar_shadow,pc),r3
lt_startup_scalar_loop:
mov.l @r1,r4
tst r4,r4
bt lt_startup_chain_jump
mov.b @(0x4,r1),r0
extu.b r0,r5
add r3,r5
mov.b @(0x5,r1),r0
extu.b r0,r6
tst r6,r6
bt lt_startup_scalar_next
lt_startup_copy_loop:
mov.b @r4+,r0
mov.b r0,@r5
add 0x1,r5
dt r6
bf lt_startup_copy_loop
lt_startup_scalar_next:
add 0x8,r1
dt r2
bf lt_startup_scalar_loop

lt_startup_chain_jump:
jmp @r7
nop

.align 4
lt_warm_chain:
.long 0x0002C0CE
lt_startup_active_ram:
.long 0xFFFF1000
lt_startup_scalar_table:
.long 0x00142380
lt_startup_scalar_shadow:
.long 0xFFFF1040
lt_startup_clear_count:
.word 0x1060

// ---------------------------------------------------------------------------
// 2. lt_hcan1_init_wrapper @ 0x001405A0..0x00140680 (224 bytes)
// Hooked at 0x00034A7C and 0x001207B8 (replaces stock hcan1_init 0x0011F2EC).
// Runs stock hcan1_init, verifies LTCF v1 magic/integrity, masks SR.I = 15
// (saving/restoring SR and r8) around standalone MB22 (RX 0x6FF, CTRL0=0x6FF0,
// CTRL2=0x0208, MBIMR1 bit6=1 polled) and MB26 (TX 0x6FE, CTRL0=0x6FE0,
// CTRL2=0x0008, MBIMR1 bit10=0 SLE1 IRQ) setup, W1C flag clears, and LT TX
// transport flag resets so runtime bus-off recovery at 0x001207B8 is atomic.
// ---------------------------------------------------------------------------
.org 0x001405A0
lt_hcan1_init_wrapper:
sts.l pr,@-r15
mov.l @(lt_init_stock_hcan1,pc),r0
jsr @r0
nop
mov.l r0,@-r15

mov.l @(lt_init_cfg,pc),r1
mov.l @r1,r0
mov.l @(lt_init_magic,pc),r2
cmp/eq r2,r0
bf lt_init_ret
mov.l @(0x14,r1),r0
mov.l @(lt_init_integrity,pc),r2
cmp/eq r2,r0
bf lt_init_ret

// Enter SR.I = 15 critical section for atomic HCAN-II MB22/MB26 + MBIMR1 RMW.
mov.l r8,@-r15
stc sr,r8
mov r8,r0
or 0xF0,r0
ldc r0,sr

// Configure MB22 (0xFFFFDBC0): RX standard ID 0x6FF (CTRL0 = 0x6FF0), DLC=8.
mov.l @(lt_init_mb22,pc),r1
mov.w @(lt_init_ctrl0_rx,pc),r0
mov.w r0,@r1
mov #0x0,r0
mov.w r0,@(0x2,r1)
mov.w r0,@(0x6,r1)
mov.w r0,@(0x10,r1)
mov.w r0,@(0x12,r1)

mov.l @(lt_init_rxpr1,pc),r2
mov.w @(lt_init_mb22_mask,pc),r3
mov.w @(0x10,r2),r0
or r3,r0
mov.w r0,@(0x10,r2)
mov r3,r0
mov.w r0,@r2
mov.w r0,@(0x8,r2)
mov.w r0,@(0x18,r2)
mov.w @(lt_init_ctrl2_rx,pc),r0
mov.w r0,@(0x4,r1)

// Configure MB26 (0xFFFFDC40): TX standard ID 0x6FE (CTRL0 = 0x6FE0), DLC=8.
mov.l @(lt_init_txack1,pc),r4
mov.w @(lt_init_mb26_mask,pc),r3
mov r3,r0
mov.w r0,@r4
mov.w r0,@(0x8,r4)

mov.l @(lt_init_mb26,pc),r1
mov.w @(lt_init_ctrl0_tx,pc),r0
mov.w r0,@r1
mov #0x0,r0
mov.w r0,@(0x2,r1)
mov.w r0,@(0x6,r1)
mov.w r0,@(0x10,r1)
mov.w r0,@(0x12,r1)
mov.w @(lt_init_ctrl2_tx,pc),r0
mov.w r0,@(0x4,r1)

// Unmask MB26 (clear bit 10 in MBIMR1) so SLE1 fires on TX/abort completion.
mov.w @(0x10,r2),r0
not r3,r4
and r4,r0
mov.w r0,@(0x10,r2)

// Reset LT TX/pending state bytes (resp_pending, lt_tx_active, lt_tx_age).
mov.l @(lt_init_state,pc),r1
add 0x14,r1
mov #0x0,r0
mov.b r0,@(0x1,r1)
mov.b r0,@(0x2,r1)
mov.b r0,@(0x3,r1)

ldc r8,sr
mov.l @r15+,r8

lt_init_ret:
mov.l @r15+,r0
lds.l @r15+,pr
rts
nop

.align 4
lt_init_stock_hcan1:
.long 0x0011F2EC
lt_init_cfg:
.long 0x00142300
lt_init_magic:
.long 0x4C544346
lt_init_integrity:
.long 0x4C543031
lt_init_mb22:
.long 0xFFFFDBC0
lt_init_mb26:
.long 0xFFFFDC40
lt_init_rxpr1:
.long 0xFFFFD840
lt_init_txack1:
.long 0xFFFFD830
lt_init_state:
.long 0xFFFF1000
lt_init_ctrl0_rx:
.word 0x6FF0
lt_init_ctrl2_rx:
.word 0x0208
lt_init_ctrl0_tx:
.word 0x6FE0
lt_init_ctrl2_tx:
.word 0x0008
lt_init_mb22_mask:
.word 0x0040
lt_init_mb26_mask:
.word 0x0400

// ---------------------------------------------------------------------------
// 3. lt_main_wrapper @ 0x00140680..0x00140800 (384 bytes)
// Hooked at 0x0002E4D4 (replaces stock 10.24 ms task 0x00021240).
// Calls stock 0x00021240, validates LTCF v1 config, masks SR.I = 15 (saving
// and restoring SR) around standalone MB22 (0x6FF) polling/dispatch, 3-state
// MB26 busy/timeout guard, and immediate MB26 (0x6FE) reply submission.
// ---------------------------------------------------------------------------
.org 0x00140680
lt_main_wrapper:
sts.l pr,@-r15
mov.l r8,@-r15
mov.l @(lt_main_stock_task,pc),r0
jsr @r0
nop

mov.l @(lt_main_cfg,pc),r1
mov.l @r1,r0
mov.l @(lt_main_magic,pc),r2
cmp/eq r2,r0
bf lt_main_ret_early
mov.l @(0x14,r1),r0
mov.l @(lt_main_integrity,pc),r2
cmp/eq r2,r0
bt lt_main_cfg_ok
lt_main_ret_early:
mov.l @r15+,r8
lds.l @r15+,pr
rts
nop

lt_main_cfg_ok:
stc sr,r8
mov r8,r0
or 0xF0,r0
ldc r0,sr

// Poll MB22 (bit 0x0040 in RXPR1 / RFPR1). Read data via 4x 16-bit mov.w.
mov.l @(lt_main_rxpr1,pc),r1
mov.w @(lt_main_mb22_mask,pc),r2
extu.w r2,r2
mov.w @r1,r0
extu.w r0,r0
tst r2,r0
bt lt_main_chk_rfpr
mov.w @(0x8,r1),r0
extu.w r0,r0
tst r2,r0
bf lt_main_mb22_clear
mov.l @(lt_main_mb22,pc),r3
mov.w @r3,r0
tst 0xC,r0
bf lt_main_mb22_clear
mov.b @(0x5,r3),r0
and 0x0F,r0
cmp/eq 0x8,r0
bf lt_main_mb22_clear
mov.w @(0x8,r3),r0
shll16 r0
mov r0,r4
mov.w @(0xA,r3),r0
extu.w r0,r0
or r0,r4
mov.w @(0xC,r3),r0
shll16 r0
mov r0,r5
mov.w @(0xE,r3),r0
extu.w r0,r0
or r0,r5

// Clear MB22 W1C status registers before dispatch.
mov r2,r0
mov.w r0,@r1
mov.w r0,@(0x8,r1)
mov.w r0,@(0x18,r1)

// Dispatch only 0x20..0x2F opcodes; silently ignore all other opcodes.
mov r4,r0
shlr16 r0
shlr8 r0
add -0x20,r0
mov #0xF,r3
cmp/hi r3,r0
bt lt_main_mb26_guard
mov.l @(lt_main_control_dispatch,pc),r0
jsr @r0
nop
bra lt_main_mb26_guard
nop

lt_main_chk_rfpr:
mov.w @(0x8,r1),r0
extu.w r0,r0
tst r2,r0
bt lt_main_mb26_guard
lt_main_mb22_clear:
mov r2,r0
mov.w r0,@r1
mov.w r0,@(0x8,r1)
mov.w r0,@(0x18,r1)

// 3-state Mailbox 26 busy guard while lt_tx_active != 0.
lt_main_mb26_guard:
mov.l @(lt_main_state,pc),r1
add 0x14,r1
mov.b @(0x2,r1),r0
tst r0,r0
bt lt_main_try_submit
mov.l @(lt_main_txpr1,pc),r2
mov.w @(lt_main_mb26_mask,pc),r3
mov.w @r2,r0
and r3,r0
mov r0,r4
mov.w @(0x10,r2),r0
and r3,r0
mov r0,r5
mov.w @(0x18,r2),r0
and r3,r0
or r4,r0
or r5,r0
tst r0,r0
bf lt_main_busy

// State (a): TXPR1==TXACK1==ABACK1==0 (bus-off self-heal).
mov #0x0,r0
mov.b r0,@(0x2,r1)
mov.b r0,@(0x3,r1)
bra lt_main_try_submit
nop

// State (b): TXPR1 != 0 -> saturate lt_tx_age at 3; request TXCR1 once >= 3.
// State (c): TXPR1 == 0 and (TXACK1|ABACK1) != 0 -> wait for lt_sle1_isr.
lt_main_busy:
tst r4,r4
bt lt_main_restore_sr
mov.b @(0x3,r1),r0
extu.b r0,r0
mov #0x3,r6
cmp/hs r6,r0
bt lt_main_abort_tx
add 0x1,r0
mov.b r0,@(0x3,r1)
cmp/hs r6,r0
bf lt_main_restore_sr
lt_main_abort_tx:
mov r3,r0
mov.w r0,@(0x8,r2)
bra lt_main_restore_sr
nop

lt_main_try_submit:
bsr lt_mb26_submit
nop

lt_main_restore_sr:
ldc r8,sr
mov.l @r15+,r8
lds.l @r15+,pr
rts
nop

.align 4
lt_main_stock_task:
.long 0x00021240
lt_main_cfg:
.long 0x00142300
lt_main_magic:
.long 0x4C544346
lt_main_integrity:
.long 0x4C543031
lt_main_rxpr1:
.long 0xFFFFD840
lt_main_mb22:
.long 0xFFFFDBC0
lt_main_control_dispatch:
.long 0x00140A00
lt_main_state:
.long 0xFFFF1000
lt_main_txpr1:
.long 0xFFFFD820
lt_main_mb22_mask:
.word 0x0040
lt_main_mb26_mask:
.word 0x0400

// ---------------------------------------------------------------------------
// 4. lt_sle1_isr @ 0x00140800..0x001408C0 (192 bytes)
// Hooked at 0x000203A0 (replaces stock HCAN1 SLE1 ISR 0x00127910).
// Retires standalone Mailbox 26 TXACK1/ABACK1 completions, clears IRR1
// (0x0100), resets lt_tx_active/lt_tx_age, immediately submits any queued
// 0x6FE reply, and tail-chains directly to stock SLE1 ISR (0x00127910) with
// r0 restored in the delay slot so stock MB28 (0x7E8) handling runs untouched.
// ---------------------------------------------------------------------------
.org 0x00140800
lt_sle1_isr:
mov.l r0,@-r15
mov.l r1,@-r15
mov.l r2,@-r15
mov.l r3,@-r15
mov.l r4,@-r15
mov.l r5,@-r15
mov.l r6,@-r15
mov.l r7,@-r15
sts.l pr,@-r15

mov.l @(lt_isr_txack1,pc),r2
mov.w @(lt_isr_mb26_mask,pc),r3
mov.w @r2,r0
and r3,r0
mov r0,r4
mov.w @(0x8,r2),r0
and r3,r0
mov r0,r5
or r4,r0
tst r0,r0
bt lt_isr_restore

tst r4,r4
bt lt_isr_check_aback
mov.w r3,@r2
lt_isr_check_aback:
tst r5,r5
bt lt_isr_clear_irr1
mov r3,r0
mov.w r0,@(0x8,r2)
lt_isr_clear_irr1:
mov.l @(lt_isr_irr1,pc),r2
mov.w @(lt_isr_irr1_mask,pc),r0
mov.w r0,@r2
mov.l @(lt_isr_state,pc),r1
add 0x14,r1
mov #0x0,r0
mov.b r0,@(0x2,r1)
mov.b r0,@(0x3,r1)
bsr lt_mb26_submit
nop

lt_isr_restore:
lds.l @r15+,pr
mov.l @r15+,r7
mov.l @r15+,r6
mov.l @r15+,r5
mov.l @r15+,r4
mov.l @r15+,r3
mov.l @r15+,r2
mov.l @r15+,r1
mov.l @(lt_stock_sle1_isr,pc),r0
jmp @r0
mov.l @r15+,r0

.align 4
lt_isr_state:
.long 0xFFFF1000
lt_isr_txack1:
.long 0xFFFFD830
lt_isr_irr1:
.long 0xFFFFD808
lt_stock_sle1_isr:
.long 0x00127910
lt_isr_mb26_mask:
.word 0x0400
lt_isr_irr1_mask:
.word 0x0100

// ---------------------------------------------------------------------------
// 5. lt_mb26_submit @ 0x001408C0..0x00140960 (160 bytes)
// Leaf helper (0 stack, clobbers r0..r3 only).
// Launches one queued 0x6FE response via standalone Mailbox 26 when
// resp_pending == 1, lt_tx_active == 0, and (TXPR1|TXACK1|ABACK1)[26] == 0.
// Uses strictly 16-bit mov.w on MB26 control and data fields.
// ---------------------------------------------------------------------------
.org 0x001408C0
lt_mb26_submit:
mov.l @(lt_submit_state,pc),r1
add 0x14,r1
mov.b @(0x1,r1),r0
extu.b r0,r0
cmp/eq 0x1,r0
bf lt_submit_ret
mov.b @(0x2,r1),r0
tst r0,r0
bf lt_submit_ret
mov.l @(lt_submit_txpr1,pc),r2
mov.w @(lt_submit_mb26_mask,pc),r3
mov.w @r2,r0
tst r3,r0
bf lt_submit_ret
mov.w @(0x10,r2),r0
tst r3,r0
bf lt_submit_ret
mov.w @(0x18,r2),r0
tst r3,r0
bf lt_submit_ret

mov.l @(lt_submit_mb26,pc),r3
mov.w @(lt_submit_ctrl0_tx,pc),r0
mov.w r0,@r3
mov #0x0,r0
mov.w r0,@(0x2,r3)
mov.w @(lt_submit_ctrl2_tx,pc),r0
mov.w r0,@(0x4,r3)
mov.w @(0x8,r1),r0
mov.w r0,@(0x8,r3)
mov.w @(0xA,r1),r0
mov.w r0,@(0xA,r3)
mov.w @(0xC,r1),r0
mov.w r0,@(0xC,r3)
mov.w @(0xE,r1),r0
mov.w r0,@(0xE,r3)

mov #0x1,r0
mov.b r0,@(0x2,r1)
mov #0x0,r0
mov.b r0,@(0x3,r1)
mov.b r0,@(0x1,r1)
mov.w @(lt_submit_mb26_mask,pc),r0
mov.w r0,@r2

lt_submit_ret:
rts
nop

.align 4
lt_submit_state:
.long 0xFFFF1000
lt_submit_txpr1:
.long 0xFFFFD820
lt_submit_mb26:
.long 0xFFFFDC40
lt_submit_ctrl0_tx:
.word 0x6FE0
lt_submit_ctrl2_tx:
.word 0x0008
lt_submit_mb26_mask:
.word 0x0400

// ---------------------------------------------------------------------------
// 6. lt_crc16_ccitt @ 0x00140960..0x00140A00 (160 bytes)
// Standalone CRC-16/CCITT-FALSE over bytes 0..5 (poly 0x1021, init 0xFFFF).
// In:  r4 = bytes 0..3, r5 = bytes 4..7.
// Out: r0 = 16-bit CRC. Clobbers r1, r2, r3, r6, r7. Preserves r4, r5, r8..r15.
// ---------------------------------------------------------------------------
.org 0x00140960
lt_crc16_ccitt:
mov #-0x1,r2
shll16 r2
mov.l @(lt_crc_poly,pc),r7
mov r4,r1
mov #0x6,r6
lt_crc_byte:
mov r6,r0
cmp/eq 0x2,r0
bf lt_crc_load
mov r5,r1
lt_crc_load:
mov r1,r0
shlr16 r0
shlr8 r0
shll16 r0
shll8 r0
xor r0,r2
shll8 r1
mov #0x8,r3
lt_crc_bit:
shll r2
bf lt_crc_next
xor r7,r2
lt_crc_next:
dt r3
bf lt_crc_bit
dt r6
bf lt_crc_byte
mov r2,r0
shlr16 r0
rts
nop

.align 4
lt_crc_poly:
.long 0x10210000
