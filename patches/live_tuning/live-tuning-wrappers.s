// Startup, main-loop transport, HCAN1 SLE1 ISR, and Mailbox 26 submit
// wrappers for exact JK08A Live Tuning (`LTCF` v1 / Dynamic RamTune).
//
// Layers on top of the complete Map Switching -> Rolling Launch ->
// CAN Telemetry v3 -> Rotational Idle composition without altering any
// existing runtime instruction or literal bytes.

// ---------------------------------------------------------------------------
// 1. lt_startup_wrapper @ 0x000DA300..0x000DA380 (128 bytes)
// Hooked at 0x00027D28 (replaces 0x000D8100 ri_startup_wrapper).
// Zeroes active Live Tuning RAM (0xFFFF6280..0xFFFF6FC0, 3,392 B = 0x350
// longwords), seeds direct scalar shadows (0xFFFF62C0) from the Flash
// descriptor table (0x000DBF80), and tail-jumps to ri_startup_wrapper
// (0x000D8100) without pushing PR or touching r15.
// ---------------------------------------------------------------------------
.org 0x000DA300
lt_startup_wrapper:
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
mov.l @(lt_startup_chain,pc),r0
jmp @r0
nop

.align 4
lt_startup_active_ram:
.long 0xFFFF6280
lt_startup_scalar_table:
.long 0x000DBF80
lt_startup_scalar_shadow:
.long 0xFFFF62C0
lt_startup_chain:
.long 0x000D8100
lt_startup_clear_count:
.word 0x0350

// ---------------------------------------------------------------------------
// 2. lt_main_wrapper @ 0x000DA380..0x000DA4C0 (320 bytes)
// Hooked at 0x00028090 (replaces 0x000D4280 telemetry_main_wrapper).
// Runs stock FUN_00020DFE (returns with SR.I == 15), pre-dispatches valid
// 0x20..0x2F Live Tuning requests on Mailbox 31 (leaving non-LT frames
// untouched for telemetry_control_poll), applies the 3-state Mailbox 26 busy
// guard, runs telemetry_capture, and immediately submits any queued 0x6FE
// response when Mailbox 26 is idle.
// ---------------------------------------------------------------------------
.org 0x000DA380
lt_main_wrapper:
sts.l pr,@-r15
mov.l @(lt_main_stock_task,pc),r0
jsr @r0
nop
mov.l @(lt_main_config_valid,pc),r0
jsr @r0
nop
tst r0,r0
bt lt_main_call_telem_poll

// Check Mailbox 31: RXPR1[31] == 1, RFPR1[31] == 0, RTR == 0, IDE == 0,
// (DLC & 0x0F) == 8, and opcode in 0x20..0x2F before clearing flags.
// Read MB31 DATA via 16-bit mov.w (SH7058S HCAN-II Section 17.2.1 prohibits
// 32-bit mov.l on 16-bit mailbox registers).
mov.l @(lt_main_rxpr1,pc),r1
mov.w @(lt_main_mb31_mask,pc),r2
extu.w r2,r2
mov.w @r1,r0
extu.w r0,r0
tst r2,r0
bt lt_main_call_telem_poll
mov.w @(0x8,r1),r0
extu.w r0,r0
tst r2,r0
bf lt_main_call_telem_poll
mov.l @(lt_main_mb31,pc),r3
mov.w @r3,r0
tst 0xC,r0
bf lt_main_call_telem_poll
mov.b @(0x5,r3),r0
and 0x0F,r0
cmp/eq 0x8,r0
bf lt_main_call_telem_poll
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
mov r4,r0
shlr16 r0
shlr8 r0
add -0x20,r0
mov #0xF,r3
cmp/hi r3,r0
bt lt_main_call_telem_poll

// Clear MB31 W1C status registers and dispatch LT command with r4/r5 intact.
mov r2,r0
mov.w r0,@r1
mov.w r0,@(0x8,r1)
mov.w r0,@(0x18,r1)
mov.l @(lt_main_control_dispatch,pc),r0
jsr @r0
nop
bra lt_main_mb26_guard
nop

lt_main_call_telem_poll:
mov.l @(lt_main_telemetry_poll,pc),r0
jsr @r0
nop

// 3-state Mailbox 26 busy guard while lt_tx_active != 0.
lt_main_mb26_guard:
mov.l @(lt_main_state,pc),r1
add 0x14,r1
mov.b @(0x2,r1),r0
tst r0,r0
bt lt_main_do_capture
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
bra lt_main_do_capture
nop

// State (b): TXPR1 != 0 -> saturate lt_tx_age at 3; request TXCR1 once >= 3.
// State (c): TXPR1 == 0 and (TXACK1|ABACK1) != 0 -> wait for lt_sle1_isr.
lt_main_busy:
tst r4,r4
bt lt_main_ret
mov.b @(0x3,r1),r0
extu.b r0,r0
mov #0x3,r6
cmp/hs r6,r0
bt lt_main_abort_tx
add 0x1,r0
mov.b r0,@(0x3,r1)
cmp/hs r6,r0
bf lt_main_ret
lt_main_abort_tx:
mov r3,r0
mov.w r0,@(0x8,r2)
bra lt_main_ret
nop

lt_main_do_capture:
mov.l @(lt_main_telemetry_capture,pc),r0
jsr @r0
nop
bsr lt_mb26_submit
nop

lt_main_ret:
lds.l @r15+,pr
rts
nop

.align 4
lt_main_stock_task:
.long 0x00020DFE
lt_main_config_valid:
.long 0x000D4400
lt_main_rxpr1:
.long 0xFFFFD840
lt_main_mb31:
.long 0xFFFFDCE0
lt_main_control_dispatch:
.long 0x000DA600
lt_main_telemetry_poll:
.long 0x000D4E80
lt_main_state:
.long 0xFFFF6280
lt_main_txpr1:
.long 0xFFFFD820
lt_main_telemetry_capture:
.long 0x000D4340
lt_main_mb31_mask:
.word 0x8000
lt_main_mb26_mask:
.word 0x0400

// ---------------------------------------------------------------------------
// 3. lt_sle1_isr @ 0x000DA4C0..0x000DA580 (192 bytes)
// Hooked at 0x000203A0 (replaces 0x000D4800 telemetry_sle1_isr).
// Retires Mailbox 26 TXACK1/ABACK1 completions belonging to Live Tuning
// without disturbing CAN Telemetry v3 counters, skips
// telemetry_handle_completion whenever lt_tx_active == 1 (preventing a
// Mailbox 26 completion TOCTOU race), delegates completions when
// lt_tx_active == 0 to telemetry_handle_completion (0x000D4880), immediately
// launches any queued 0x6FE reply when Mailbox 26 is idle, and tail-chains
// directly to stock SLE1 ISR (0x000C7914) with r0 restored in the delay slot.
// ---------------------------------------------------------------------------
.org 0x000DA4C0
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

mov.l @(lt_isr_state,pc),r1
add 0x14,r1
mov.b @(0x2,r1),r0
tst r0,r0
bt lt_isr_delegate_telem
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

// MB26 LT completion/abort: clear active W1C bits, IRR1, and LT TX state.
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
mov #0x0,r0
mov.b r0,@(0x2,r1)
mov.b r0,@(0x3,r1)
bra lt_isr_try_submit
nop

lt_isr_delegate_telem:
mov.l @(lt_isr_telem_completion,pc),r0
jsr @r0
nop

lt_isr_try_submit:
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
.long 0xFFFF6280
lt_isr_txack1:
.long 0xFFFFD830
lt_isr_irr1:
.long 0xFFFFD808
lt_isr_telem_completion:
.long 0x000D4880
lt_stock_sle1_isr:
.long 0x000C7914
lt_isr_mb26_mask:
.word 0x0400
lt_isr_irr1_mask:
.word 0x0100

// ---------------------------------------------------------------------------
// 4. lt_mb26_submit @ 0x000DA580..0x000DA600 (128 bytes)
// Leaf helper (0 stack, clobbers r0..r3 only).
// Launches one queued 0x6FE response via Mailbox 26 when resp_pending == 1,
// lt_tx_active == 0, telemetry.tx_active == 0, and TXPR1[26] == 0.
// ---------------------------------------------------------------------------
.org 0x000DA580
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
mov.l @(lt_submit_telem_tx_active,pc),r2
mov.b @r2,r0
tst r0,r0
bf lt_submit_ret
mov.l @(lt_submit_txpr1,pc),r2
mov.w @(lt_submit_mb26_mask,pc),r3
mov.w @r2,r0
tst r3,r0
bf lt_submit_ret

mov.l @(lt_submit_telem_config,pc),r3
mov.w @(0x8,r3),r0
extu.w r0,r0
add 0xE,r0
shll2 r0
shll2 r0
mov.l @(lt_submit_mb26,pc),r3
mov.w r0,@r3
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
.long 0xFFFF6280
lt_submit_telem_tx_active:
.long 0xFFFF5E02
lt_submit_txpr1:
.long 0xFFFFD820
lt_submit_telem_config:
.long 0x000D4E00
lt_submit_mb26:
.long 0xFFFFDC40
lt_submit_mb26_mask:
.word 0x0400
