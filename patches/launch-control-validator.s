// Full LCCF v1 configuration and efficiency-table validator for exact JK08A.
//
// Validates the 110-byte LCCF v1 record at 0x000D6320 (48-byte head, five
// 12-byte map slots at +0x30, tail sentinel at +0x6C) and the 82-byte
// efficiency table E[0..40] at 0x000D6390.
//
// Returns r0:
//   0    invalid configuration
//   1    valid configuration, invalid efficiency table
//   3    valid configuration and valid efficiency table
//
// Clobbers r0..r7 and T; preserves r8..r15 and PR.

.org 0x000D9200
lc_validate_config:
mov.l @(lc_val_cfg_addr,pc),r3
mov #0x0,r7

// Magic "LCCF" (0x4C434346) and schema_version == 1.
mov.l @r3,r0
mov.l @(lc_val_magic,pc),r1
cmp/eq r1,r0
bf lc_val_fail_near
mov.b @(0x4,r3),r0
cmp/eq 0x1,r0
bf lc_val_fail_near

// Enable masks (bits 5..7 zero), coolant_min <= coolant_max, age 1..254.
mov.b @(0x5,r3),r0
extu.b r0,r0
mov #0x1f,r1
cmp/hi r1,r0
bt lc_val_fail_near
mov.b @(0x6,r3),r0
extu.b r0,r0
cmp/hi r1,r0
bt lc_val_fail_near
mov.b @(0x7,r3),r0
extu.b r0,r1
mov.b @(0x8,r3),r0
extu.b r0,r0
cmp/hs r1,r0
bf lc_val_fail_near
mov.b @(0x9,r3),r0
tst r0,r0
bt lc_val_fail_near
cmp/eq -0x1,r0
bt lc_val_fail_near

// stationary_max_speed >= 1, rolling_min_speed >= stationary_max_speed,
// rolling_max_speed == 0 or >= rolling_min_speed.
mov.w @(0xa,r3),r0
extu.w r0,r1
tst r1,r1
bt lc_val_fail_near
mov.w @(0xc,r3),r0
extu.w r0,r2
cmp/hs r1,r2
bf lc_val_fail_near
mov.w @(0xe,r3),r0
extu.w r0,r0
tst r0,r0
bt lc_val_rpm_bounds
cmp/hs r2,r0
bf lc_val_fail_near

lc_val_rpm_bounds:
// min_rpm_native in 1..654; stationary_min_pedal >= 1;
// stationary_trim_band_native and rpm_step_native in 0..32767.
mov.w @(0x10,r3),r0
extu.w r0,r6
tst r6,r6
bt lc_val_fail_near
mov.w @(0x12,r3),r0
extu.w r0,r0
tst r0,r0
bt lc_val_fail_near
mov.w @(0x16,r3),r0
cmp/pz r0
bf lc_val_fail_near
mov.w @(0x18,r3),r0
cmp/pz r0
bf lc_val_fail_near

// min_rpm_native < live_rpm_min_native <= live_rpm_max_native <= 655.
mov.w @(0x1a,r3),r0
extu.w r0,r4
cmp/hi r6,r4
bf lc_val_fail_near
mov.w @(0x1c,r3),r0
extu.w r0,r5
cmp/hs r4,r5
bf lc_val_fail_near
mov.w @(lc_val_live_max,pc),r1
cmp/hi r1,r5
bt lc_val_fail_near

// Check tail of header using r2 = r3 + 0x20.
mov r3,r2
add 0x20,r2
// window_width (+0x20) >= 1, u_rate_limit (+0x22) in 1..1000,
// integrator_limit (+0x24) in 0..1000.
mov.b @r2,r0
tst r0,r0
bt lc_val_fail_near
mov.w @(lc_val_u_one,pc),r1
mov.w @(0x2,r2),r0
extu.w r0,r0
tst r0,r0
bt lc_val_fail_near
cmp/hi r1,r0
bt lc_val_fail_near
mov.w @(0x4,r2),r0
extu.w r0,r0
cmp/hi r1,r0
bt lc_val_fail_near

// abort_above (+0x26) >= 1, abort_below (+0x27) >= 1,
// -abort_above < target_speed_offset (+0x1E) < abort_below.
mov.b @(0x6,r2),r0
extu.b r0,r1
tst r1,r1
bt lc_val_fail_near
neg r1,r1
mov.w @(0x1e,r3),r0
cmp/gt r1,r0
bf lc_val_fail_near
mov r0,r1
mov.b @(0x7,r2),r0
extu.b r0,r0
tst r0,r0
bt lc_val_fail_near
cmp/gt r1,r0
bf lc_val_fail_near

// stationary_timeout (+0x28), rolling_timeout (+0x2A), rearm (+0x2C) in 1..32767.
mov.w @(0x8,r2),r0
cmp/pl r0
bf lc_val_fail_near
mov.w @(0xa,r2),r0
cmp/pl r0
bf lc_val_fail_near
mov.w @(0xc,r2),r0
cmp/pl r0
bf lc_val_fail_near

// head_sentinel (+0x2E) == 0xA55A and tail_sentinel (+0x6C) == 0xA55A.
mov.w @(lc_val_sentinel,pc),r1
mov.w @(0xe,r2),r0
cmp/eq r1,r0
bf lc_val_fail_near
mov #0x6c,r0
mov.w @(r0,r3),r0
cmp/eq r1,r0
bt lc_val_slots
lc_val_fail_near:
bra lc_val_return
nop

// Validate five 12-byte map slots at r3 + 0x30.
// r4 = live_rpm_min, r5 = live_rpm_max, r6 = min_rpm_native.
lc_val_slots:
mov r4,r0
sub r6,r0
mov r0,r6
// Now r6 = live_rpm_min - min_rpm_native (strict upper bound on soft_width).
mov r3,r2
add 0x30,r2
mov #0x5,r3
lc_val_slot_loop:
mov.w @r2,r0
extu.w r0,r0
cmp/hs r4,r0
bf lc_val_return
cmp/hi r5,r0
bt lc_val_return
mov.w @(0x2,r2),r0
extu.w r0,r0
cmp/hs r6,r0
bt lc_val_return
mov.w @(0x4,r2),r0
cmp/pz r0
bf lc_val_return
mov #0x28,r1
mov.b @(0x6,r2),r0
extu.b r0,r0
cmp/hi r1,r0
bt lc_val_return
mov.b @(0x7,r2),r0
extu.b r0,r0
cmp/hi r1,r0
bt lc_val_return
mov #0x78,r1
mov.b @(0x8,r2),r0
extu.b r0,r0
cmp/hi r1,r0
bt lc_val_return
mov.b @(0x9,r2),r0
tst r0,r0
bf lc_val_return
mov.w @(0xa,r2),r0
tst r0,r0
bf lc_val_return
add 0xc,r2
dt r3
bf lc_val_slot_loop

mov #0x1,r7
// Validate derived efficiency table E[0..40] at 0x000D6390.
mov.l @(lc_val_eff_addr,pc),r2
mov.w @(lc_val_u_one,pc),r1
mov.w @r2+,r0
cmp/eq r1,r0
bf lc_val_return
mov #0x28,r3
lc_val_eff_loop:
mov.w @r2+,r0
extu.w r0,r0
add -0x1,r0
cmp/hs r1,r0
bt lc_val_return
dt r3
bf lc_val_eff_loop
add 0x2,r7

lc_val_return:
mov r7,r0
rts
nop

.align 4
lc_val_cfg_addr:
.long 0x000D6320
lc_val_eff_addr:
.long 0x000D6390
lc_val_magic:
.long 0x4C434346
lc_val_live_max:
.word 655
lc_val_u_one:
.word 1000
lc_val_sentinel:
.word 0xA55A
