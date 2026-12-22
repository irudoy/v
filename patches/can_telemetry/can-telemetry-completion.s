// Shared SH-2E HCAN1 SLE1 handler, Multi-ID completion queue, and Dynamic
// Watch control command handler template for CAN Telemetry v3 (canonical
// 7MFK/JK08A coordinates; target bindings supplied via per-target .equ header
// from patches/target_symbols.py).

.org CAN_SLE1_ISR_ORG
telemetry_sle1_isr:
mov.l r0,@-r15
mov.l r1,@-r15
mov.l r2,@-r15
mov.l r3,@-r15
mov.l r4,@-r15
mov.l r5,@-r15
mov.l r6,@-r15
mov.l r7,@-r15
sts.l pr,@-r15
bsr telemetry_handle_completion
nop
.if CAN_COMPLETION_TAIL_CHAIN
lds.l @r15+,pr
mov.l @r15+,r7
mov.l @r15+,r6
mov.l @r15+,r5
mov.l @r15+,r4
mov.l @r15+,r3
mov.l @r15+,r2
mov.l @r15+,r1
mov.l @(telemetry_stock_sle1_isr,pc),r0
jmp @r0
mov.l @r15+,r0

.align 4
telemetry_stock_sle1_isr:
.long CAN_STOCK_SLE1_ISR
.else

mov.l @(telemetry_isr_txack1,pc),r6
mov.w @(telemetry_mailbox28_mask,pc),r5
mov.w @r6,r0
extu.w r0,r0
tst r5,r0
bt telemetry_isr_check_mailbox28_abort
mov.w r5,@r6
mov.l @(telemetry_isr_irr1,pc),r2
mov.w @(telemetry_mailbox_empty_mask,pc),r0
mov.w r0,@r2
mov.l @(telemetry_stock_activity_state,pc),r4
mov #-0x1,r0
mov.b r0,@r4
mov.l @(telemetry_stock_mailbox28_complete,pc),r0
jsr @r0
nop
bra telemetry_isr_restore
nop

telemetry_isr_check_mailbox28_abort:
mov.l @(telemetry_isr_aback1,pc),r6
mov.w @r6,r0
extu.w r0,r0
tst r5,r0
bt telemetry_isr_restore
mov.w r5,@r6
mov.l @(telemetry_isr_irr1,pc),r2
mov.w @(telemetry_mailbox_empty_mask,pc),r0
mov.w r0,@r2
mov.l @(telemetry_stock_activity_state,pc),r4
mov #-0x1,r0
mov.b r0,@r4

telemetry_isr_restore:
lds.l @r15+,pr
mov.l @r15+,r7
mov.l @r15+,r6
mov.l @r15+,r5
mov.l @r15+,r4
mov.l @r15+,r3
mov.l @r15+,r2
mov.l @r15+,r1
mov.l @r15+,r0
rte
nop

.align 4
telemetry_isr_txack1:
.long CAN_TXACK
telemetry_isr_aback1:
.long CAN_ABACK
telemetry_isr_irr1:
.long CAN_IRR1
telemetry_stock_activity_state:
.long CAN_STOCK_ACTIVITY_STATE
telemetry_stock_mailbox28_complete:
.long CAN_STOCK_MB28_COMPLETE
telemetry_mailbox28_mask:
.word 0x1000
telemetry_mailbox_empty_mask:
.word 0x0100
.endif

.org CAN_COMPLETION_ORG
telemetry_handle_completion:
sts.l pr,@-r15
mov.l @(telemetry_completion_txack1,pc),r4
mov.w @(telemetry_completion_mailbox26_mask,pc),r5
mov.w @r4,r0
extu.w r0,r0
tst r5,r0
bt telemetry_completion_check_abort
mov.w r5,@r4
mov.l @(telemetry_completion_irr1,pc),r4
mov.w @(telemetry_completion_mailbox_empty_mask,pc),r0
mov.w r0,@r4
mov.l @(telemetry_completion_state,pc),r3
mov.b @(0x2,r3),r0
cmp/eq 0x1,r0
bf telemetry_completion_return
bsr telemetry_validate_queue
nop
tst r0,r0
bt telemetry_completion_return

// r2 holds active bank frame count (1..7) returned by telemetry_validate_queue.
mov.b @(0x1,r3),r0
tst r0,r0
bt telemetry_completion_ack_advance

mov.b @(0x3,r3),r0
extu.b r0,r1
add 0x1,r1
cmp/hs r2,r1
bt telemetry_completion_ack_switch
mov.b @(0x7,r3),r0
or 0x8,r0
mov.b r0,@(0x7,r3)
telemetry_completion_ack_switch:
bsr telemetry_toggle_active
nop
mov #0x0,r0
mov.b r0,@(0x1,r3)
mov.b r0,@(0x3,r3)
mov.l @(telemetry_completion_request_frame,pc),r0
jsr @r0
nop
bra telemetry_completion_return
nop

telemetry_completion_ack_advance:
mov.b @(0x3,r3),r0
extu.b r0,r1
add 0x1,r1
cmp/hs r2,r1
bt telemetry_completion_group_done
mov r1,r0
mov.b r0,@(0x3,r3)
mov.l @(telemetry_completion_request_frame,pc),r0
jsr @r0
nop
bra telemetry_completion_return
nop

telemetry_completion_group_done:
mov #0x0,r0
mov.b r0,@(0x2,r3)
mov.b r0,@(0x3,r3)
// Clear only the latched fault bits (0..3) delivered in 0x6F8 by this bank.
mov.b @r3,r0
tst r0,r0
bf telemetry_completion_mask_b
mov.b @(0x6,r3),r0
and 0x0F,r0
tst r0,r0
bt telemetry_completion_return
not r0,r1
mov #0x0,r0
mov.b r0,@(0x6,r3)
bra telemetry_completion_apply_mask
nop
telemetry_completion_mask_b:
mov r3,r2
add 0x1C,r2
mov.b @r2,r0
and 0x0F,r0
tst r0,r0
bt telemetry_completion_return
not r0,r1
mov #0x0,r0
mov.b r0,@r2
telemetry_completion_apply_mask:
mov.b @(0x7,r3),r0
and r1,r0
mov.b r0,@(0x7,r3)
bra telemetry_completion_return
nop

telemetry_completion_check_abort:
mov.l @(telemetry_completion_aback1,pc),r4
mov.w @r4,r0
extu.w r0,r0
tst r5,r0
bt telemetry_completion_return
mov.w r5,@r4
mov.l @(telemetry_completion_irr1,pc),r4
mov.w @(telemetry_completion_mailbox_empty_mask,pc),r0
mov.w r0,@r4
mov.l @(telemetry_completion_state,pc),r3
mov.b @(0x7,r3),r0
or 0x2,r0
mov.b r0,@(0x7,r3)
mov.b @(0xF,r3),r0
cmp/eq -0x1,r0
bt telemetry_completion_abort_validate
add 0x1,r0
mov.b r0,@(0xF,r3)
telemetry_completion_abort_validate:
mov.b @(0x2,r3),r0
cmp/eq 0x1,r0
bf telemetry_completion_return
bsr telemetry_validate_queue
nop
tst r0,r0
bt telemetry_completion_return
mov.b @(0x1,r3),r0
tst r0,r0
bt telemetry_completion_abort_idle
bsr telemetry_toggle_active
nop
mov #0x0,r0
mov.b r0,@(0x1,r3)
mov.b r0,@(0x3,r3)
mov #0x1,r0
mov.b r0,@(0x2,r3)
mov.l @(telemetry_completion_request_frame,pc),r0
jsr @r0
nop
bra telemetry_completion_return
nop
telemetry_completion_abort_idle:
mov #0x0,r0
mov.b r0,@(0x2,r3)
mov.b r0,@(0x3,r3)

telemetry_completion_return:
lds.l @r15+,pr
rts
nop

// Validate active_bank, pending_valid, bank_count (1..7), and tx_index < bank_count.
// Out: r0 = 1 if valid (r2 = bank_count), else 0 (fail-closed reset).
telemetry_validate_queue:
mov.b @r3,r0
extu.b r0,r1
mov #0x2,r2
cmp/hs r2,r1
bt telemetry_queue_corrupt
mov.b @(0x1,r3),r0
extu.b r0,r0
cmp/hs r2,r0
bt telemetry_queue_corrupt
tst r1,r1
bf telemetry_validate_cnt_b
mov.b @(0x4,r3),r0
bra telemetry_validate_cnt_chk
nop
telemetry_validate_cnt_b:
mov.b @(0x5,r3),r0
telemetry_validate_cnt_chk:
extu.b r0,r2
tst r2,r2
bt telemetry_queue_corrupt
mov #0x7,r1
cmp/hi r1,r2
bt telemetry_queue_corrupt
mov.b @(0x3,r3),r0
extu.b r0,r1
cmp/hs r2,r1
bt telemetry_queue_corrupt
mov #0x1,r0
rts
nop
telemetry_queue_corrupt:
mov #0x0,r0
mov.b r0,@(0x1,r3)
mov.b r0,@(0x2,r3)
mov.b r0,@(0x3,r3)
rts
nop

telemetry_toggle_active:
mov.b @r3,r0
tst r0,r0
bt telemetry_toggle_to_bank_b
mov #0x0,r0
mov.b r0,@r3
rts
nop
telemetry_toggle_to_bank_b:
mov #0x1,r0
mov.b r0,@r3
rts
nop

.align 4
telemetry_completion_state:
.long CAN_STATE_RAM
telemetry_completion_txack1:
.long CAN_TXACK
telemetry_completion_aback1:
.long CAN_ABACK
telemetry_completion_irr1:
.long CAN_IRR1
telemetry_completion_request_frame:
.long CAN_REQUEST_FRAME_ORG
telemetry_completion_mailbox26_mask:
.word CAN_MAILBOX_MASK
telemetry_completion_mailbox_empty_mask:
.word 0x0100

.org CAN_CONTROL_DISPATCH_ORG
// Dynamic Watch command handler (0x10 WATCH_CLEAR, 0x11 WATCH_SLOT, 0x12 WATCH_COMMIT).
// Entered from telemetry_control_poll after CRC-16 has already been verified.
// In: r4 = bytes 0..3, r5 = bytes 4..7.
// Out: r0 = status error code (0=OK, 2=OPCODE, 3=ARG, 4=SLOT, 5=COMMIT).
telemetry_control_dispatch:
sts.l pr,@-r15
mov.l r8,@-r15
mov.l r9,@-r15
mov.l r10,@-r15
mov.l r11,@-r15
mov.l r12,@-r15
mov.l @(telemetry_cmd_watch_ram,pc),r8

mov r4,r0
shlr16 r0
shlr8 r0
extu.b r0,r0
cmp/eq 0x11,r0
bt telemetry_cmd_watch_slot
cmp/eq 0x12,r0
bt telemetry_cmd_watch_commit_jump
mov #0x2,r0
bra telemetry_cmd_fail
nop

telemetry_cmd_watch_commit_jump:
bra telemetry_cmd_watch_commit
nop

// WATCH_SLOT: 11 <gen:1..63> <grp:2|idx:3|w:3> <a2> <a1> <a0> <crc16>
telemetry_cmd_watch_slot:
mov r4,r0
shlr16 r0
extu.b r0,r9
tst r9,r9
bt telemetry_cmd_slot_err
mov #0x3F,r1
cmp/hi r1,r9
bt telemetry_cmd_slot_err
mov r4,r0
shlr8 r0
extu.b r0,r10
mov r10,r0
shlr2 r0
shlr r0
mov r0,r11
and 0x7,r0
mov r0,r12
shlr2 r11
shlr r11
mov #0x6,r1
cmp/hi r1,r12
bt telemetry_cmd_slot_err
mov r10,r0
and 0x7,r0
shll16 r0
shll8 r0
mov r0,r7
mov r4,r0
extu.b r0,r0
shll16 r0
or r0,r7
mov r5,r0
shlr16 r0
or r0,r7
mov r7,r1
mov.l @(telemetry_cmd_slot_check,pc),r0
jsr @r0
nop
tst r0,r0
bt telemetry_cmd_slot_err

mov.b @(0x6,r8),r0
extu.b r0,r0
cmp/eq r9,r0
bt telemetry_cmd_slot_store
bsr telemetry_cmd_clear_staging
nop
mov r9,r0
mov.b r0,@(0x6,r8)

telemetry_cmd_slot_store:
mov r11,r1
shll2 r1
shll r1
sub r11,r1
add r12,r1
shll2 r1
mov r8,r2
add 0x7F,r2
add 0x1,r2
add r1,r2
mov.l r7,@r2
mov #0x1,r2
mov r12,r1
tst r1,r1
bt telemetry_cmd_slot_mask
telemetry_cmd_slot_bit:
shll r2
dt r1
bf telemetry_cmd_slot_bit
telemetry_cmd_slot_mask:
mov r8,r1
add 0xC,r1
add r11,r1
mov.b @r1,r0
or r2,r0
mov.b r0,@r1
mov #0x0,r0
bra telemetry_cmd_return
nop

telemetry_cmd_slot_err:
mov #0x4,r0
bra telemetry_cmd_fail
nop

telemetry_cmd_commit_err:
mov #0x5,r0
bra telemetry_cmd_fail
nop

// WATCH_COMMIT: 12 <gen:1..63> <div_pow2:4|groups:4> <n0:4|n1:4> <n2:4|n3:4> 00 <crc16>
telemetry_cmd_watch_commit:
mov r4,r0
shlr16 r0
extu.b r0,r9
tst r9,r9
bt telemetry_cmd_commit_err
mov.b @(0x6,r8),r0
extu.b r0,r0
cmp/eq r9,r0
bf telemetry_cmd_commit_err
mov r5,r0
shlr16 r0
tst 0xFF,r0
bf telemetry_cmd_commit_err
mov r4,r0
shlr8 r0
extu.b r0,r1
mov r1,r10
shlr2 r10
shlr2 r10
mov #0x3,r2
cmp/hi r2,r10
bt telemetry_cmd_commit_err
mov r1,r0
and 0x0F,r0
mov r0,r11
tst r11,r11
bt telemetry_cmd_commit_err
mov #0x4,r2
cmp/hi r2,r11
bt telemetry_cmd_commit_err

// Put nibbles n0..n3 in top 16 bits of r7: [n0:4|n1:4|n2:4|n3:4|0..0].
mov r4,r0
extu.b r0,r0
shll16 r0
shll8 r0
mov r0,r7
mov r5,r0
shlr16 r0
shlr8 r0
shll16 r0
or r0,r7

mov #0x0,r6
mov #0x0,r12
telemetry_cmd_commit_loop:
mov r7,r0
shlr16 r0
shlr8 r0
shlr2 r0
shlr2 r0
mov r0,r2
shll2 r7
shll2 r7
shll8 r12
or r2,r12
mov r8,r1
add 0xC,r1
add r6,r1
mov.b @r1,r0
extu.b r0,r3
cmp/hs r11,r6
bt telemetry_cmd_commit_unused
tst r2,r2
bt telemetry_cmd_commit_err
mov #0x7,r1
cmp/hi r1,r2
bt telemetry_cmd_commit_err
mov #0x0,r4
mov #0x7,r5
mov r6,r1
shll2 r1
shll r1
sub r6,r1
shll2 r1
add r8,r1
add 0x7F,r1
add 0x1,r1
telemetry_cmd_commit_slot:
shll r4
add 0x1,r4
mov.l @r1+,r0
shlr16 r0
shlr8 r0
and 0xF,r0
sub r0,r5
dt r2
bf telemetry_cmd_commit_slot
cmp/pz r5
bf telemetry_cmd_commit_err
cmp/eq r4,r3
bf telemetry_cmd_commit_err
bra telemetry_cmd_commit_next
nop

telemetry_cmd_commit_unused:
tst r2,r2
bf telemetry_cmd_commit_err
tst r3,r3
bf telemetry_cmd_commit_err

telemetry_cmd_commit_next:
add 0x1,r6
mov #0x4,r0
cmp/eq r0,r6
bf telemetry_cmd_commit_loop

// Atomically copy 28 staging longs -> active slots.
mov r8,r1
add 0x7F,r1
add 0x1,r1
mov r8,r2
add 0x10,r2
mov #0x1C,r3
telemetry_cmd_commit_copy:
mov.l @r1+,r0
mov.l r0,@r2
add 0x4,r2
dt r3
bf telemetry_cmd_commit_copy

mov.l r12,@(0x8,r8)
mov #0x1,r0
tst r10,r10
bt telemetry_cmd_div_done
telemetry_cmd_div_loop:
shll r0
dt r10
bf telemetry_cmd_div_loop
telemetry_cmd_div_done:
add -0x1,r0
mov.b r0,@(0x4,r8)
mov r11,r0
mov.b r0,@(0x3,r8)
mov #0x0,r0
mov.b r0,@(0x5,r8)
mov r9,r0
mov.b r0,@(0x2,r8)
mov r11,r0
add -0x1,r0
shll2 r0
shll2 r0
shll2 r0
or r9,r0
mov.b r0,@r8
bsr telemetry_cmd_clear_staging
nop
mov #0x0,r0
bra telemetry_cmd_return
nop

telemetry_cmd_fail:
mov r0,r6
bsr telemetry_cmd_clear_staging
nop
mov r6,r0
telemetry_cmd_return:
mov.l @r15+,r12
mov.l @r15+,r11
mov.l @r15+,r10
mov.l @r15+,r9
mov.l @r15+,r8
lds.l @r15+,pr
rts
nop

telemetry_cmd_clear_staging:
mov #0x0,r0
mov.b r0,@(0x6,r8)
mov.l r0,@(0xC,r8)
rts
nop

.align 4
telemetry_cmd_watch_ram:
.long CAN_WATCH_RAM
telemetry_cmd_slot_check:
.long CAN_WATCH_SLOT_ORG
