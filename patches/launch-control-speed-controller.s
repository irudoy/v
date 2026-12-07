// Rolling Launch vehicle-speed PI controller for exact JK08A (LCCF v1).
//
// Called with r4 = configuration (0x000D6320) and r5 = base state (0xFFFF5D40).
// Computes e = speed - target_speed (0.1 km/h), windowed proportional term u_p,
// and non-positive integrator I in [-(integrator_limit << 4), 0] (clamped at 0
// above to eliminate pre-throttle upward windup), then rate-limits u and tail-
// jumps to lc_control_publisher (0x000D6500).
//
// LCCF v1 offsets used:
//   +0x20 u8  window_width
//   +0x21 u8  window_top
//   +0x22 u16 u_rate_limit
//   +0x24 u16 integrator_limit
//   +0x30 + 12*slot + 0x04 u16 rolling_ki

.org 0x000D40C0
lc_speed_controller:
sts.l pr,@-r15
mov.l @(lc_spd_speed_address,pc),r1
mov.w @r1,r2
extu.w r2,r2
mov.w @(0xC,r5),r0
extu.w r0,r0
sub r0,r2
mov.l @(lc_spd_extension_address,pc),r7
stc sr,r6
mov r6,r0
or 0xf0,r0
ldc r0,sr
mov r2,r0
mov.w r0,@(0x10,r5)
mov.w r0,@(0x2,r7)
ldc r6,sr

// Windowed proportional fraction.
mov r4,r1
add 0x20,r1
mov.b @r1,r0
extu.b r0,r3
mov.b @(0x1,r1),r0
extu.b r0,r0
sub r2,r0
mov #0x0,r6
cmp/pl r0
bf lc_spd_integrator
mov.w @(lc_spd_u_one,pc),r6
cmp/hs r3,r0
bt lc_spd_integrator
mov r6,r1
mulu.w r0,r1
sts macl,r1
mov r3,r0
mov.l @(lc_spd_unsigned_divide,pc),r3
jsr @r3
nop
mov r0,r6

// Integrator step at slot rolling_ki (+0x30 + 12*slot + 0x04), frozen while
// deepening a saturated sum and clamped to [-(integrator_limit << 4), 0].
lc_spd_integrator:
mov.b @(0x4,r5),r0
extu.b r0,r0
shll2 r0
mov r0,r1
shll r1
add r1,r0
add r4,r0
add 0x34,r0
mov.w @r0,r0
muls.w r0,r2
sts macl,r1
neg r1,r1
mov.w @(0x12,r5),r0
mov r0,r3
shar r0
shar r0
shar r0
shar r0
add r6,r0
cmp/pl r0
bt lc_spd_sum_positive
cmp/pz r1
bt lc_spd_accumulate
bra lc_spd_freeze
nop
lc_spd_sum_positive:
mov.w @(lc_spd_u_one,pc),r2
cmp/ge r2,r0
bf lc_spd_accumulate
cmp/pl r1
bf lc_spd_accumulate
lc_spd_freeze:
mov #0x0,r1
lc_spd_accumulate:
add r1,r3
// Upper clamp strictly at 0 (I <= 0).
cmp/pl r3
bf lc_spd_integrator_lower_check
mov #0x0,r3
lc_spd_integrator_lower_check:
mov r4,r1
add 0x24,r1
mov.w @r1,r0
extu.w r0,r0
shll2 r0
shll2 r0
neg r0,r0
cmp/ge r0,r3
bt lc_spd_integrator_store
mov r0,r3
lc_spd_integrator_store:
mov r3,r0
mov.w r0,@(0x12,r5)

// Command before rate limit (u_p <= 1000 and I <= 0 imply u_p + (I >> 4) <= 1000).
shar r0
shar r0
shar r0
shar r0
add r6,r0
cmp/pz r0
bt lc_spd_command_ready
mov #0x0,r0
lc_spd_command_ready:
mov.w r0,@(0x16,r5)
mov r0,r2

// Rate-limit u toward command by at most u_rate_limit (+0x22).
mov r4,r1
add 0x22,r1
mov.w @r1,r0
extu.w r0,r3
mov.w @(0xE,r5),r0
mov r0,r1
add r3,r0
cmp/gt r0,r2
bf lc_spd_rate_upper
mov r0,r2
lc_spd_rate_upper:
sub r3,r1
cmp/ge r1,r2
bt lc_spd_rate_lower
mov r1,r2
lc_spd_rate_lower:
mov r2,r3
lds.l @r15+,pr
mov.l @(lc_spd_control_publisher,pc),r0
jmp @r0
nop

.align 4
lc_spd_speed_address:
.long 0xFFFF113C
lc_spd_extension_address:
.long 0xFFFF6100
lc_spd_unsigned_divide:
.long 0x00021CE0
lc_spd_control_publisher:
.long 0x000D6500
lc_spd_u_one:
.word 1000
