// LCCF v1 structural state check and wire views for exact JK08A Launch Control.
//
// Validates base (0xFFFF5D40, 44B), extension (0xFFFF6100, 32B), and
// live_adjust (0xFFFF6120, 32B). Returns T = 1 iff structurally valid.
// Entries:
//   - 0x000D9B00 lc_state_check (caller already at ISR priority)
//   - 0x000D9B08 lc_state_check_masked (masks interrupts across check)
//   - 0x000D9D00 lc_load_views (loads a, ready, e from r7, branches to lc_views)
//   - 0x000D9D10 lc_views (computes packed r1=(mode_trim<<8)|status, r3=(e<<16)|wire_e)

.org 0x000D9B00
lc_state_check:
stc sr,r0
mov.l r0,@-r15
bra lc_check_begin
nop
lc_state_check_masked:
stc sr,r0
mov.l r0,@-r15
or 0xf0,r0
ldc r0,sr
lc_check_begin:
sts.l pr,@-r15
mov.l @(lc_sc_state_address,pc),r6
mov.l @(lc_sc_extension_address,pc),r7

// Byte fields against their maxima; offset bit 7 selects extension (r7).
mov.l @(lc_sc_byte_limits,pc),r2
mov #0xa,r3
lc_check_byte_next:
mov.b @r2+,r0
cmp/pz r0
bt lc_check_byte_base
and 0x7f,r0
mov.b @(r0,r7),r0
bra lc_check_byte_compare
nop
lc_check_byte_base:
mov.b @(r0,r6),r0
lc_check_byte_compare:
extu.b r0,r0
mov.b @r2+,r1
cmp/hi r1,r0
bt lc_check_fail_near
dt r3
bf lc_check_byte_next

// base+0x05 (branch) must match extension+0x00 (branch).
mov.b @(0x5,r6),r0
mov r0,r1
mov.b @r7,r0
cmp/eq r0,r1
bf lc_check_fail_near

// Flag bit 15 is never assigned (VALID_FLAGS = 0x7FFF).
mov.w @(0x2,r6),r0
shlr8 r0
tst 0x80,r0
bf lc_check_fail_near

// live_adjust block (0xFFFF6120): timer <= 195, tach_rpm <= 655, tail zero.
mov r7,r2
add 0x20,r2
mov.w @(0xa,r2),r0
extu.w r0,r0
mov.w @(lc_sc_tach_ticks_max,pc),r1
cmp/hi r1,r0
bt lc_check_fail_near
mov.w @(0xc,r2),r0
extu.w r0,r0
mov.w @(lc_sc_live_rpm_max,pc),r1
cmp/hi r1,r0
bt lc_check_fail_near
mov.l @(0x10,r2),r0
mov r0,r1
mov.l @(0x14,r2),r0
or r0,r1
mov.l @(0x18,r2),r0
or r0,r1
mov.l @(0x1c,r2),r0
or r0,r1
tst r1,r1
bf lc_check_fail_near

// Fractions in 0..1000 and applied_efficiency in 1..1000.
mov.w @(lc_sc_u_one,pc),r3
mov.w @(0xe,r6),r0
extu.w r0,r0
cmp/hi r3,r0
bt lc_check_fail_near
mov.w @(0x16,r6),r0
extu.w r0,r0
cmp/hi r3,r0
bt lc_check_fail_near
mov.w @(0x1a,r6),r0
extu.w r0,r0
cmp/hi r3,r0
bt lc_check_fail_near
mov.w @(0x16,r7),r0
extu.w r0,r0
cmp/hi r3,r0
bt lc_check_fail_near
mov.w @(0xc,r7),r0
extu.w r0,r0
add -0x1,r0
cmp/hs r3,r0
bt lc_check_fail_near

// effective_command - stock_command == applied_trim.
mov.b @(0x8,r7),r0
extu.b r0,r1
mov.b @(0x9,r7),r0
extu.b r0,r0
sub r1,r0
mov r0,r1
mov.b @(0xa,r7),r0
cmp/eq r0,r1
bf lc_check_fail_near

// Without ready, q == 0. With ready: phase == ACTIVE, branch in {1, 2}, q == lc_q(...).
mov.b @(0xb,r7),r0
tst r0,r0
bf lc_check_ready
mov.w @(0x1a,r6),r0
tst r0,r0
bf lc_check_fail
bra lc_check_phase
nop

lc_check_fail_near:
bra lc_check_fail
nop
.align 2
lc_sc_u_one:
.word 1000
lc_sc_tach_ticks_max:
.word 195
lc_sc_live_rpm_max:
.word 655

lc_check_ready:
mov.b @r6,r0
cmp/eq 0x1,r0
bf lc_check_fail
mov.b @(0x5,r6),r0
tst r0,r0
bt lc_check_fail
mov r0,r1
mov.w @(0x16,r7),r0
mov r0,r2
mov.w @(0xc,r7),r0
extu.w r0,r3
mov.l @(lc_sc_q_entry,pc),r0
jsr @r0
nop
mov r0,r1
mov.w @(0x1a,r6),r0
extu.w r0,r0
cmp/eq r1,r0
bf lc_check_fail

lc_check_phase:
mov.b @r6,r0
cmp/eq 0x1,r0
bt lc_check_active
cmp/eq 0x2,r0
bt lc_check_cooldown

// IDLE: branch == 0, run_ticks == 0, rearm_ticks == 0, active_max_trim == 0.
mov.b @(0x5,r6),r0
mov r0,r1
mov.w @(0x6,r6),r0
or r0,r1
mov.w @(0x8,r6),r0
or r0,r1
mov #0x1e,r0
mov.b @(r0,r6),r0
or r0,r1
tst r1,r1
bf lc_check_fail
bra lc_check_views
nop

lc_check_cooldown:
mov.w @(0x8,r6),r0
cmp/pz r0
bf lc_check_fail
bra lc_check_views
nop

lc_check_active:
mov.w @(0x8,r6),r0
tst r0,r0
bf lc_check_fail
mov.w @(0x6,r6),r0
cmp/pz r0
bf lc_check_fail
mov.b @r7,r0
cmp/eq 0x1,r0
bt lc_check_stationary
cmp/eq 0x2,r0
bf lc_check_fail

// ROLLING: integrator <= 0, RPM loop zero, speed fields consistent.
mov.w @(0x12,r6),r0
cmp/pl r0
bt lc_check_fail
mov.w @(0x1c,r7),r0
mov r0,r1
mov.w @(0xc,r6),r0
cmp/eq r0,r1
bf lc_check_fail
mov.w @(0x14,r6),r0
mov r0,r1
mov.w @(0x18,r6),r0
or r0,r1
tst r1,r1
bf lc_check_fail
mov.w @(0x2,r7),r0
mov r0,r1
mov.w @(0x10,r6),r0
cmp/eq r0,r1
bf lc_check_fail
mov.w @(0x16,r7),r0
mov r0,r1
mov.w @(0xe,r6),r0
cmp/eq r0,r1
bf lc_check_fail
bra lc_check_views
nop

// STATIONARY: 1 <= target_rpm <= 655, speed loop zero, RPM fields consistent.
lc_check_stationary:
mov.w @(0x14,r6),r0
extu.w r0,r1
tst r1,r1
bt lc_check_fail
mov.w @(lc_sc_live_rpm_max2,pc),r0
cmp/hi r0,r1
bt lc_check_fail
mov.w @(0x1c,r7),r0
extu.w r0,r0
cmp/eq r0,r1
bf lc_check_fail
mov.l @(0xc,r6),r0
mov r0,r1
mov.l @(0x10,r6),r0
or r0,r1
mov.w @(0x16,r6),r0
or r0,r1
tst r1,r1
bf lc_check_fail
mov.w @(0x2,r7),r0
mov r0,r1
mov.w @(0x18,r6),r0
cmp/eq r0,r1
bf lc_check_fail

lc_check_views:
bsr lc_load_views
nop
mov.l @(0xc,r7),r0
cmp/eq r0,r3
bf lc_check_fail
mov.w @(0x1e,r7),r0
extu.w r0,r0
xor r0,r1
lc_check_return:
lds.l @r15+,pr
mov.l @r15+,r0
ldc r0,sr
tst r1,r1
rts
nop
lc_check_fail:
mov #0x1,r1
bra lc_check_return
nop

.org 0x000D9D00
lc_load_views:
mov.b @(0xa,r7),r0
extu.b r0,r1
mov.b @(0xb,r7),r0
extu.b r0,r2
mov.w @(0xc,r7),r0
extu.w r0,r3
bra lc_views
nop

.org 0x000D9D10
lc_views:
mov.b @r7,r0
cmp/eq 0x2,r0
mov r1,r0
bf lc_views_branch
or 0x40,r0
lc_views_branch:
tst r2,r2
bt lc_views_ready
or 0x80,r0
lc_views_ready:
mov r0,r1
and 0xc0,r0
shll8 r0
or r3,r0
shll16 r3
or r0,r3
mov.b @(0x1,r7),r0
and 0x7,r0
shll2 r0
mov r0,r2
mov.b @r7,r0
or r0,r2
mov #0x14,r0
mov.b @(r0,r7),r0
cmp/eq 0x2,r0
bf lc_views_cancel
add 0x20,r2
lc_views_cancel:
cmp/eq 0x20,r0
bf lc_views_released
add 0x40,r2
lc_views_released:
mov r1,r0
and 0x80,r0
or r2,r0
shll8 r1
or r0,r1
rts
nop

.align 4
lc_sc_state_address:
.long 0xFFFF5D40
lc_sc_extension_address:
.long 0xFFFF6100
lc_sc_byte_limits:
.long 0x000D9DA0
lc_sc_q_entry:
.long 0x000D6630
lc_sc_live_rpm_max2:
.word 655
.org 0x000D9DA0
lc_sc_byte_limit_table:
.byte 0x00,0x02,0x01,0x1a,0x04,0x04,0x05,0x02,0x1e,0x28,0x1f,0x03
.byte 0x80,0x02,0x81,0x1f,0x8a,0x28,0x8b,0x01
