// Event-domain 6-cylinder rotated fuel-cut hook for exact JK08A.
//
// Hooked at 0x0002C0C0 inside injector_event_isr (0x0002BE40), replacing the
// single literal pointer to 0x00054D3E. All three branches of 0x0002BE40 call
// 0x00054D3E immediately before reading the one-hot pending cylinder mask
// u8[0xFFFF2228] and invoking injector_oneshot_mask_scheduler (0x0002C13C).
//
// Uses only caller-saved r0..r7 and PR. Preserves r8..r14, GBR, and MACL.
// On a CUT decision, clears u8[0xFFFF2228] = 0 so 0x0002C13C leaves DCNT8x,
// DSTR, and DFCO history 0xFFFF1935 untouched while 0x0002BE40 completes
// normal ATU flag clearing and RTE. Active cylinders retain stock pulse width.

.org 0x000D8340
ri_injector_hook:
sts.l pr,@-r15
mov.l @(ri_inj_stock_callee,pc),r0
jsr @r0
nop

mov.l @(ri_inj_pending_mask,pc),r6
mov.b @r6,r0
extu.b r0,r7
tst r7,r7
bt ri_inj_return_near

mov.l @(ri_inj_state,pc),r5
// total_events (+0x26) += 1 (wrapping u16)
mov #0x26,r0
mov.w @(r0,r5),r2
add 0x1,r2
mov.w r2,@(r0,r5)

// Check atomic cut_enable (+0x04)
mov.b @(0x4,r5),r0
tst r0,r0
bf ri_inj_active

// Inactive path: saturating increment quiet_events (+0x24)
mov #0x24,r0
mov.b @(r0,r5),r2
extu.b r2,r2
mov #-0x1,r3
extu.b r3,r3
cmp/eq r3,r2
bt ri_inj_check_misfire_release
add 0x1,r2
mov.b r2,@(r0,r5)

ri_inj_check_misfire_release:
mov #0x2A,r0
mov.b @(r0,r5),r1
tst r1,r1
bt ri_inj_return_near
mov #0xE,r3
cmp/hs r3,r2
bf ri_inj_return_near
mov.l @(ri_inj_rl_state,pc),r1
mov.b @r1,r0
tst r0,r0
bf ri_inj_return_near

// Release private misfire latch marker 0x02 -> 0x00 under I = 15.
mov.l @(ri_inj_misfire_latch,pc),r3
stc sr,r4
mov r4,r0
or 0xF0,r0
ldc r0,sr
mov.b @r3,r0
cmp/eq 0x2,r0
bf ri_inj_release_done
mov #0x0,r0
mov.b r0,@r3
ri_inj_release_done:
// Clear misfire_release_req (+0x2A) and STATUS_MISFIRE_OWNED (+0x02 bit 6).
mov #0x2A,r0
mov #0x0,r2
mov.b r2,@(r0,r5)
mov.b @(0x2,r5),r0
and 0xBF,r0
mov.b r0,@(0x2,r5)
ldc r4,sr
ri_inj_return_near:
bra ri_inj_return
nop

ri_inj_active:
// Load rot_k (+0x20), normalize >= 6 -> 0.
mov #0x20,r0
mov.b @(r0,r5),r2
extu.b r2,r2
mov #0x6,r3
cmp/hs r3,r2
bf ri_inj_k_ok
mov #0x0,r2
ri_inj_k_ok:
tst r2,r2
bf ri_inj_test_bit

// Start of 6-event cycle: total = rot_acc + 6 * ri_q_cmd.
mov.b @(0x5,r5),r0
extu.b r0,r3
mov r3,r4
shll2 r3
shll r4
add r4,r3
mov #0x22,r0
mov.b @(r0,r5),r4
extu.b r4,r4
add r4,r3
// rot_acc = total & 0xFF
mov.b r3,@(r0,r5)
// n_cut = min(6, total >> 8)
shlr8 r3
mov #0x6,r4
cmp/hi r4,r3
bf ri_inj_ncut_ok
mov #0x6,r3
ri_inj_ncut_ok:
// Load rot_offset (+0x21), normalize >= 6 -> 0.
mov #0x21,r0
mov.b @(r0,r5),r4
extu.b r4,r4
mov #0x6,r1
cmp/hs r1,r4
bf ri_inj_off_ok
mov #0x0,r4
ri_inj_off_ok:
// Select the next n_cut (r3) cylinder bits from ORDER_MASKS starting at r4.
// ORDER_MASKS = [0x01, 0x08, 0x04, 0x20, 0x10, 0x02] alternates Bank 1/2
// opposite pairs, guaranteeing exact 0-skew per-cylinder and per-bank balance
// for all 256 q values and dynamic PI updates.
mov.l @(ri_inj_pattern_table,pc),r1
mov #0x0,r0
tst r3,r3
bt ri_inj_mask_done
mov r0,r6
ri_inj_mask_loop:
mov r4,r0
mov.b @(r0,r1),r0
extu.b r0,r0
or r0,r6
mov #0x5,r0
cmp/hs r0,r4
bf ri_inj_cur_inc
mov #0x0,r4
bra ri_inj_cur_next
nop
ri_inj_cur_inc:
add 0x1,r4
ri_inj_cur_next:
dt r3
bf ri_inj_mask_loop
mov r6,r0
ri_inj_mask_done:
// Reload r6 = pending_mask address (was scratch) and store rot_mask / rot_offset.
mov r0,r3
mov.l @(ri_inj_pending_mask,pc),r6
mov #0x23,r0
mov.b r3,@(r0,r5)
mov #0x21,r0
mov.b r4,@(r0,r5)

ri_inj_test_bit:
// Test bit rot_k (r2) of rot_mask (+0x23)
mov #0x23,r0
mov.b @(r0,r5),r3
extu.b r3,r3
mov r2,r1
tst r1,r1
bt ri_inj_shift_done
ri_inj_shift_loop:
shlr r3
dt r1
bf ri_inj_shift_loop
ri_inj_shift_done:
// Advance rot_k = (k >= 5) ? 0 : k + 1
mov #0x5,r1
cmp/hs r1,r2
bf ri_inj_k_inc
mov #0x0,r2
bra ri_inj_k_store
nop
ri_inj_k_inc:
add 0x1,r2
ri_inj_k_store:
mov #0x20,r0
mov.b r2,@(r0,r5)

mov r3,r0
tst 0x1,r0
bt ri_inj_fire

// CUT decision: zero pending mask 0xFFFF2228, reset quiet_events, log stats.
mov #0x0,r1
mov.b r1,@r6
mov #0x24,r0
mov.b r1,@(r0,r5)
mov #0x25,r0
mov.b r7,@(r0,r5)
mov #0x28,r0
mov.w @(r0,r5),r2
add 0x1,r2
mov.w r2,@(r0,r5)
bra ri_inj_return
nop

ri_inj_fire:
// FIRE decision: saturating increment quiet_events (+0x24)
mov #0x24,r0
mov.b @(r0,r5),r2
extu.b r2,r2
mov #-0x1,r3
extu.b r3,r3
cmp/eq r3,r2
bt ri_inj_return
add 0x1,r2
mov.b r2,@(r0,r5)

ri_inj_return:
lds.l @r15+,pr
rts
nop

.align 4
ri_inj_stock_callee:
.long 0x00054D3E
ri_inj_pending_mask:
.long 0xFFFF2228
ri_inj_state:
.long 0xFFFF6200
ri_inj_rl_state:
.long 0xFFFF5D40
ri_inj_misfire_latch:
.long 0xFFFF436F
ri_inj_pattern_table:
.long 0x000D84C0

.org 0x000D84C0
ri_cycle_patterns:
.byte 0x01, 0x08, 0x04, 0x20, 0x10, 0x02, 0x00, 0x00
