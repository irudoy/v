// Actuation publishers for exact JK08A Launch Control (LCCF v1).
//
// - lc_control_publisher (0x000D6500): commits law output r3 (and torque_fraction
//   at base+0x0E for Branch.ROLLING == 2) and recalculates e = E[a] and q.
// - lc_ignition_publisher (0x000D6540): called from crank-tooth ISR with S in r4
//   and candidate P in r5. Publishes ready=1 when state_check passes,
//   CONFIG_VALID is set, phase == ACTIVE, branch in {1, 2}, APC fallback clear,
//   and a = P - S in 0..40 and <= active_max_trim (base+0x1E).
// - lc_actuation (0x000D6580): commits (S, P, a, ready, e, views, q) masked.
// - lc_q: q = 1000 - law (Branch.STATIONARY == 1) or
//   1000 - min(1000, 1000 * law / e) (Branch.ROLLING == 2).

.org 0x000D6500
lc_control_publisher:
stc sr,r0
mov.l r0,@-r15
or 0xf0,r0
ldc r0,sr
mov.l @(lc_act_extension_address,pc),r7
mov r3,r0
mov.w r0,@(0x16,r7)
mov.b @r7,r0
cmp/eq 0x2,r0
bf lc_act_control_tuple
mov r3,r0
mov.w r0,@(0xe,r5)
lc_act_control_tuple:
mov.w @(0x8,r7),r0
extu.w r0,r6
mov.b @(0xa,r7),r0
extu.b r0,r1
mov.b @(0xb,r7),r0
extu.b r0,r2
mov.b @r5,r0
cmp/eq 0x1,r0
bf lc_act_control_idle
mov.b @(0x5,r5),r0
cmp/eq 0x1,r0
bt lc_act_control_publish
cmp/eq 0x2,r0
bt lc_act_control_publish
lc_act_control_idle:
mov #0x0,r2
lc_act_control_publish:
bra lc_actuation
nop

.org 0x000D6540
lc_ignition_publisher:
stc sr,r0
mov.l r0,@-r15
sts.l pr,@-r15
mov.l @(lc_act_state_check,pc),r0
jsr @r0
nop
lds.l @r15+,pr
bf lc_act_ignition_stock
mov.l @(lc_act_state_address,pc),r3
mov.w @(0x2,r3),r0
tst 0x1,r0
bt lc_act_ignition_stock
extu.b r4,r6
extu.b r5,r1
sub r6,r1
mov #0x28,r0
cmp/hi r0,r1
bt lc_act_ignition_stock
mov #0x0,r2
mov.b @r3,r0
cmp/eq 0x1,r0
bf lc_act_ignition_stock
bra lc_act_ignition_ready
nop

.org 0x000D6580
lc_actuation:
mov.l r4,@-r15
mov.l r5,@-r15
sts.l pr,@-r15
mov.l @(lc_act_extension_address,pc),r7
mov.w @(lc_act_u_one,pc),r3
tst r1,r1
bt lc_act_efficiency_ready
mov r1,r0
shll r0
mov.l @(lc_act_efficiency_address,pc),r3
mov.w @(r0,r3),r3
extu.w r3,r3
lc_act_efficiency_ready:
mov #0x0,r5
tst r2,r2
bt lc_act_commit
mov.l r1,@-r15
mov.l r2,@-r15
mov.b @r7,r0
mov r0,r1
mov.w @(0x16,r7),r0
mov r0,r2
bsr lc_q
nop
mov r0,r5
mov.l @r15+,r2
mov.l @r15+,r1
lc_act_commit:
shll16 r6
mov r1,r0
shll8 r0
or r2,r0
or r0,r6
mov.l @(lc_act_views,pc),r0
jsr @r0
nop
mov.l @(lc_act_state_address,pc),r4
stc sr,r0
or 0xf0,r0
ldc r0,sr
mov.l r6,@(0x8,r7)
mov.l r3,@(0xc,r7)
mov r1,r0
mov.w r0,@(0x1e,r7)
mov r5,r0
mov.w r0,@(0x1a,r4)
lds.l @r15+,pr
mov.l @r15+,r5
mov.l @r15+,r4
mov.l @r15+,r0
ldc r0,sr
rts
nop

lc_act_ignition_ready:
mov.b @(0x5,r3),r0
cmp/eq 0x1,r0
bt lc_act_ignition_branch_ok
cmp/eq 0x2,r0
bf lc_act_ignition_stock
lc_act_ignition_branch_ok:
mov.l @(lc_act_apc_mode_address,pc),r0
mov.b @r0,r0
tst 0x40,r0
bf lc_act_ignition_stock
mov #0x1e,r0
mov.b @(r0,r3),r0
extu.b r0,r0
cmp/hs r1,r0
bf lc_act_ignition_stock
mov #0x1,r2
shll8 r6
extu.b r5,r0
or r0,r6
bra lc_actuation
nop

lc_act_ignition_stock:
mov r4,r5
extu.b r4,r6
mov r6,r0
shll8 r6
or r0,r6
mov #0x0,r1
mov #0x0,r2
bra lc_actuation
nop

// Fixed entry 0x000D6630 for lc_q (also called by lc_state_check).
.org 0x000D6630
lc_q:
mov r1,r0
cmp/eq 0x1,r0
bt lc_q_rpm
sts.l pr,@-r15
mov.w @(lc_act_u_one,pc),r1
mulu.w r1,r2
sts macl,r1
mov r3,r0
mov.l @(lc_act_unsigned_divide,pc),r2
jsr @r2
nop
lds.l @r15+,pr
mov.w @(lc_act_u_one,pc),r1
cmp/hi r1,r0
bf lc_q_limited
mov r1,r0
lc_q_limited:
neg r0,r0
add r1,r0
rts
nop
lc_q_rpm:
mov.w @(lc_act_u_one,pc),r0
sub r2,r0
rts
nop

.align 4
lc_act_extension_address:
.long 0xFFFF6100
lc_act_state_address:
.long 0xFFFF5D40
lc_act_efficiency_address:
.long 0x000D6390
lc_act_unsigned_divide:
.long 0x00021CE0
lc_act_state_check:
.long 0x000D9B00
lc_act_views:
.long 0x000D9D10
lc_act_apc_mode_address:
.long 0xFFFF24C9
lc_act_u_one:
.word 1000
