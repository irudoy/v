// Live Stationary Launch RPM adjustment (brake + RES/SET) for exact JK08A.
//
// Called from lc_engine on every 10.24 ms pass after _sample with:
//   r8  = base state (0xFFFF5D40)
//   r9  = extension  (0xFFFF6100)
//   r10 = config     (0x000D6320)
//   r12 = validator result (bit 0 = config valid)
//   r3  = accepted button code (0xFFFF2A85)
//
// Reads MSCF v2 helpers cf_validate_cfg_local (0x000D6AE8), cf_stationary_live
// (0x000D6D1C), cf_accel_pressed (0x000D6D5C), brake switch 0xFFFF2451.bit7,
// selector state 0xFFFF5D00, cf_ram 0xFFFF6000, and ASCD status 0xFFFF41AE.
// Updates live_adjust RAM block at 0xFFFF6120 (32 bytes):
//   +0x00..0x09  5 x s16 live_rpm_offsets
//   +0x0A        u16 tach_display_timer (0..195)
//   +0x0C        u16 tach_display_rpm_native (0..655)
//   +0x0E        u8  prev_adjust_button
//   +0x0F        u8  adjust_status
//
// Preserves r3, r4, r8..r15, PR. Clobbers r0..r2, r5..r7, MACL, T.

.org 0x000D9000
lc_step_live_adjust:
sts.l pr,@-r15
mov.l r3,@-r15
mov.l r4,@-r15

// Evaluate MSCF v2 live predicates first (cf_validate_cfg_local clobbers r2,
// while cf_accel_pressed and cf_stationary_live preserve r2, r4, r5, r6, r7).
// r2 = adj_flags (bit2=brake, bit3=stat, bit4=accel).
mov.l @(lc_adj_mscf_cfg,pc),r6
mov.l @(lc_adj_cf_ram,pc),r5
mov.l @(lc_adj_cf_validate,pc),r0
jsr @r0
nop
mov #0x0,r2
tst r0,r0
bt lc_adj_check_brake
mov.l @(lc_adj_cf_accel,pc),r0
jsr @r0
nop
bf lc_adj_check_stat
add 0x10,r2
lc_adj_check_stat:
mov.l @(lc_adj_cf_stat,pc),r0
jsr @r0
nop
bf lc_adj_check_brake
add 0x8,r2
lc_adj_check_brake:
mov.l @(lc_adj_brake_addr,pc),r1
mov.b @r1,r0
tst 0x80,r0
bt lc_adj_predicates_done
add 0x4,r2
lc_adj_predicates_done:

// r7 = live_adjust RAM (0xFFFF6120).
mov r9,r7
add 0x20,r7

// Update tachometer display timer: clear unless phase == IDLE && stationary_live && !accel.
mov.b @r8,r0
tst r0,r0
bf lc_adj_clear_tach
mov r2,r0
and 0x18,r0
cmp/eq 0x8,r0
bf lc_adj_clear_tach
stc sr,r6
mov r6,r0
or 0xf0,r0
ldc r0,sr
mov.w @(0xa,r7),r0
extu.w r0,r0
tst r0,r0
bt lc_adj_tick_unmask
add -0x1,r0
mov.w r0,@(0xa,r7)
tst r0,r0
bf lc_adj_tick_unmask
mov.w r0,@(0xc,r7)
lc_adj_tick_unmask:
ldc r6,sr
bra lc_adj_check_permit
nop
lc_adj_clear_tach:
stc sr,r6
mov r6,r0
or 0xf0,r0
ldc r0,sr
mov #0x0,r0
mov.w r0,@(0xa,r7)
mov.w r0,@(0xc,r7)
ldc r6,sr

lc_adj_check_permit:
// Require config_valid, rpm_step > 0, phase == IDLE, brake && stationary && !accel.
mov r12,r0
tst 0x1,r0
bt lc_adj_finish
mov.w @(0x18,r10),r0
extu.w r0,r0
tst r0,r0
bt lc_adj_finish
mov.b @r8,r0
tst r0,r0
bf lc_adj_finish
mov r2,r0
and 0x1c,r0
cmp/eq 0xc,r0
bf lc_adj_finish

// Require active_index in 0..4 and enabled in stationary_enable_mask (+0x05).
mov.l @(lc_adj_sel_ram,pc),r1
mov.b @r1,r0
extu.b r0,r4
mov #0x4,r0
cmp/hi r0,r4
bt lc_adj_finish
mov.b @(0x5,r10),r0
mov r4,r6
tst r6,r6
bt lc_adj_mask_bit
lc_adj_mask_shift:
shlr r0
dt r6
bf lc_adj_mask_shift
lc_adj_mask_bit:
tst 0x1,r0
bt lc_adj_finish

// Require selector idle (sel[1..3] == 0), menu closed (cf_ram+0xA == 0),
// ASCD MAIN off (0xFFFF41AE.bit7 == 0), and 1 <= rpm_native <= 32767.
mov.b @(0x1,r1),r0
mov r0,r6
mov.b @(0x2,r1),r0
or r0,r6
mov.b @(0x3,r1),r0
or r0,r6
tst r6,r6
bf lc_adj_finish
mov.b @(0xa,r5),r0
tst r0,r0
bf lc_adj_finish
mov.l @(lc_adj_ascd_addr,pc),r1
mov.b @r1,r0
tst 0x80,r0
bf lc_adj_finish
mov.w @(0x4,r9),r0
cmp/pl r0
bf lc_adj_finish

// Permitted! Set AdjustFlag.PERMITTED (bit 0).
add 0x1,r2

// Detect fresh rising edge of RES (0x10) or SET (0x08) vs prev_adjust_button (+0x0E).
mov.b @(0xe,r7),r0
extu.b r0,r6
mov.l @(0x4,r15),r3
cmp/eq r3,r6
bt lc_adj_finish
mov r3,r0
cmp/eq 0x10,r0
bt lc_adj_step_dir
cmp/eq 0x8,r0
bf lc_adj_finish

lc_adj_step_dir:
// Compute current effective target for slot r4:
//   base = slot[r4].stationary_rpm_native (r10 + 0x30 + 12*r4)
//   cur  = clamp(base + live_rpm_offsets[r4], live_rpm_min, live_rpm_max)
mov #0xc,r0
mulu.w r4,r0
sts macl,r0
add 0x30,r0
mov r10,r1
add r0,r1
mov.w @r1,r0
extu.w r0,r5
mov r4,r0
shll r0
mov.w @(r0,r7),r1
add r5,r1
// Clamp cur into [live_rpm_min (+0x1A), live_rpm_max (+0x1C)].
mov.w @(0x1a,r10),r0
extu.w r0,r6
cmp/ge r6,r1
bt lc_adj_cur_hi
mov r6,r1
lc_adj_cur_hi:
mov.w @(0x1c,r10),r0
extu.w r0,r0
cmp/gt r0,r1
bf lc_adj_apply_step
mov r0,r1

lc_adj_apply_step:
// r1 = cur, r5 = base, r3 = button.
mov.w @(0x18,r10),r0
extu.w r0,r6
mov r3,r0
cmp/eq 0x10,r0
bf lc_adj_step_down
add r6,r1
mov.w @(0x1c,r10),r0
extu.w r0,r6
cmp/ge r6,r1
bf lc_adj_commit_target
mov r6,r1
add 0x40,r2
bra lc_adj_commit_target
nop

lc_adj_step_down:
sub r6,r1
mov.w @(0x1a,r10),r0
extu.w r0,r6
cmp/gt r6,r1
bt lc_adj_commit_target
mov r6,r1
add 0x20,r2

lc_adj_commit_target:
// Store offset = new_target - base into live_rpm_offsets[r4], arm tach display
// atomically with rpm written before timer so CAN TX never sees timer>0 && rpm==0.
mov r1,r6
sub r5,r6
mov r4,r0
shll r0
mov.w r6,@(r0,r7)
stc sr,r6
mov r6,r0
or 0xf0,r0
ldc r0,sr
mov r1,r0
mov.w r0,@(0xc,r7)
mov.w @(lc_adj_tach_ticks,pc),r0
mov.w r0,@(0xa,r7)
ldc r6,sr

lc_adj_finish:
mov.w @(0xa,r7),r0
extu.w r0,r0
tst r0,r0
bt lc_adj_store_meta
add 0x2,r2
lc_adj_store_meta:
mov.l @(0x4,r15),r3
mov r3,r0
mov.b r0,@(0xe,r7)
mov r2,r0
mov.b r0,@(0xf,r7)

mov.l @r15+,r4
mov.l @r15+,r3
lds.l @r15+,pr
rts
nop

.align 4
lc_adj_brake_addr:
.long 0xFFFF2451
lc_adj_mscf_cfg:
.long 0x000D6800
lc_adj_cf_ram:
.long 0xFFFF6000
lc_adj_cf_validate:
.long 0x000D6AE8
lc_adj_cf_accel:
.long 0x000D6D5C
lc_adj_cf_stat:
.long 0x000D6D1C
lc_adj_sel_ram:
.long 0xFFFF5D00
lc_adj_ascd_addr:
.long 0xFFFF41AE
lc_adj_tach_ticks:
.word 195
