// Stationary Launch RPM regulator and approach-band trim selector for exact
// JK08A (LCCF v1).
//
// Called with r4 = configuration (0x000D6320) and r5 = base state (0xFFFF5D40).
// Computes err = rpm_native - target_rpm_native, updates active_max_trim
// (base+0x1E) to slot.stationary_trim (+0x06) iff stationary_trim_band_native
// (+0x16) == 0 or err >= -stationary_trim_band_native (else 0), computes firing
// fraction p via lc_rpm_fraction, and tail-jumps to lc_control_publisher.

.org 0x000D6400
lc_rpm_controller:
sts.l pr,@-r15
mov.l @(lc_rpm_input_address,pc),r1
mov.w @r1,r0
extu.w r0,r6
mov.w @(0x14,r5),r0
extu.w r0,r0
sub r0,r6
mov.l @(lc_rpm_extension_address,pc),r7
stc sr,r3
mov r3,r0
or 0xf0,r0
ldc r0,sr
mov r6,r0
mov.w r0,@(0x18,r5)
mov.w r0,@(0x2,r7)
ldc r3,sr

// Locate active map slot: r1 = r4 + 0x30 + 12 * active_index_snapshot.
mov.b @(0x4,r5),r0
extu.b r0,r0
shll2 r0
mov r0,r1
shll r1
add r0,r1
add r4,r1
add 0x30,r1

// Approach-band ignition retard gating.
mov.w @(0x16,r4),r0
extu.w r0,r2
mov.b @(0x6,r1),r0
extu.b r0,r3
tst r2,r2
bt lc_rpm_store_trim
neg r2,r2
cmp/ge r2,r6
bt lc_rpm_store_trim
mov #0x0,r3
lc_rpm_store_trim:
mov #0x1e,r0
mov.b r3,@(r0,r5)

// Soft-zone firing fraction p.
mov.w @(0x2,r1),r0
mov.l r4,@-r15
mov.l r5,@-r15
extu.w r0,r5
mov r6,r4
bsr lc_rpm_fraction
nop
mov.l @r15+,r5
mov.l @r15+,r4
mov r0,r3
lds.l @r15+,pr
mov.l @(lc_rpm_control_publisher,pc),r0
jmp @r0
nop

.align 4
lc_rpm_input_address:
.long 0xFFFF11BC
lc_rpm_extension_address:
.long 0xFFFF6100
lc_rpm_control_publisher:
.long 0x000D6500

.org 0x000D64A0
lc_rpm_fraction:
mov #0x0,r0
cmp/pz r4
bt lc_rpm_fraction_return
mov.w @(lc_rpm_u_one,pc),r0
tst r5,r5
bt lc_rpm_fraction_return
mov r4,r1
add r5,r1
cmp/pl r1
bf lc_rpm_fraction_return
sts.l pr,@-r15
mov r4,r1
neg r1,r1
mulu.w r0,r1
sts macl,r1
mov r5,r0
mov.l @(lc_rpm_unsigned_divide,pc),r2
jsr @r2
nop
lds.l @r15+,pr
lc_rpm_fraction_return:
rts
nop

.align 4
lc_rpm_unsigned_divide:
.long 0x00021CE0
lc_rpm_u_one:
.word 1000
