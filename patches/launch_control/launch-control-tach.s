// Stationary Launch live-RPM tachometer wrappers for exact JK08A (LCCF v1).
//
// Chains after MSCF v2 tach_180_wrapper (0x000D6CA0) and tach_1f9_wrapper
// (0x000D6CC0) on CAN hooks 0x000C3F98 and 0x000C3FA8.
//
// When MSCF v2 is not displaying a map slot (cf_ram+0x06 == 0), Launch Control
// is IDLE (phase == 0), live tach_display_timer > 0, MSCF v2 config is valid,
// cf_stationary_live holds, and cf_accel_pressed is false, replaces the 16-bit
// big-endian RPM wire word with tach_display_rpm_native * 100
// (12.5 RPM/count * 8 wire/RPM = 100 exact; target <= 655 -> wire <= 65500).
// Any accelerator press or motion clears tach_display_timer immediately.

.org 0x000D9DC0
lc_tach_180_wrapper:
sts.l pr,@-r15
mov.l @(lc_tach_chain_180,pc),r0
jsr @r0
nop
mov.l @(lc_tach_payload_180,pc),r4
bsr lc_tach_override_apply
nop
lds.l @r15+,pr
rts
nop

.align 4
lc_tach_chain_180:
.long 0x000D6CA0
lc_tach_payload_180:
.long 0xFFFF3AFD

.org 0x000D9DE0
lc_tach_1f9_wrapper:
sts.l pr,@-r15
mov.l @(lc_tach_chain_1f9,pc),r0
jsr @r0
nop
mov.l @(lc_tach_payload_1f9,pc),r4
bsr lc_tach_override_apply
nop
lds.l @r15+,pr
rts
nop

.align 4
lc_tach_chain_1f9:
.long 0x000D6CC0
lc_tach_payload_1f9:
.long 0xFFFF3AE1

.org 0x000D9E00
lc_tach_override_apply:
sts.l pr,@-r15
mov.l @(lc_tach_cf_ram,pc),r5
mov.b @(0x6,r5),r0
tst r0,r0
bf lc_tach_return
mov.l @(lc_tach_state,pc),r1
mov.b @r1,r0
tst r0,r0
bf lc_tach_return
mov.l @(lc_tach_adj,pc),r7
mov.w @(0xa,r7),r0
extu.w r0,r0
tst r0,r0
bt lc_tach_return
mov.l @(lc_tach_mscf_cfg,pc),r6
mov.l @(lc_tach_cf_validate,pc),r0
jsr @r0
nop
tst r0,r0
bt lc_tach_clear
mov.l @(lc_tach_cf_accel,pc),r0
jsr @r0
nop
bt lc_tach_clear
mov.l @(lc_tach_cf_stat,pc),r0
jsr @r0
nop
bf lc_tach_clear
mov.w @(0xc,r7),r0
extu.w r0,r0
tst r0,r0
bt lc_tach_clear
mov.w @(lc_tach_max_rpm,pc),r2
cmp/hi r2,r0
bt lc_tach_clear
mov #0x64,r3
mulu.w r0,r3
sts macl,r1
mov r1,r0
shlr8 r0
mov.b r0,@r4
mov r1,r0
mov.b r0,@(0x1,r4)
bra lc_tach_return
nop
lc_tach_clear:
mov #0x0,r0
mov.w r0,@(0xa,r7)
mov.w r0,@(0xc,r7)
lc_tach_return:
lds.l @r15+,pr
rts
nop

.align 4
lc_tach_cf_ram:
.long 0xFFFF6000
lc_tach_state:
.long 0xFFFF5D40
lc_tach_adj:
.long 0xFFFF6120
lc_tach_mscf_cfg:
.long 0x000D6800
lc_tach_cf_validate:
.long 0x000D6AE8
lc_tach_cf_accel:
.long 0x000D6D5C
lc_tach_cf_stat:
.long 0x000D6D1C
lc_tach_max_rpm:
.word 655
