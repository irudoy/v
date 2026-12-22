// Dwell-arming cut actuator for exact JK08A Launch Control (LCCF v1).
//
// Hooked at literal 0x000296C0 (stock unsigned divider 0x00021CE0).
// Active in Phase.ACTIVE (1) for Branch.STATIONARY (1) and Branch.ROLLING (2).

.org 0x000D6080
lc_cut_active:
mov.b @(0x5,r2),r0
cmp/eq 0x1,r0
bt lc_cut_hold
cmp/eq 0x2,r0
bt lc_cut_hold
mov #0x2,r0
add 0x1f,r2
mov.b @r2,r2
cmp/eq r2,r0
bf lc_cut_cold
bra lc_cut_fast_chain
nop
lc_cut_cold:
mov r0,r2
bra lc_cut_full
nop
lc_cut_latch:
mov #-0x1,r2
bra lc_cut_full
nop
lc_cut_hold:
mov #0x0,r2
bra lc_cut_full
nop

.org 0x000D60C0
lc_spark_cut:
mov.l r0,@-r15
mov.l r2,@-r15
mov.l @(lc_cut_state_address,pc),r2
mov.b @r2,r0
extu.b r0,r0
add 0x1,r0
cmp/eq 0x2,r0
bt lc_cut_active
add 0x1f,r2
mov.b @r2,r2
cmp/eq r2,r0
bf lc_cut_cold
mov.l @(lc_cut_quiet_address,pc),r2
mov.b @r2,r0
cmp/eq -0x1,r0
bt lc_cut_quiet_done
add 0x1,r0
mov.b r0,@r2
lc_cut_quiet_done:
mov.b @(0x3,r2),r0
cmp/eq 0x1,r0
bf lc_cut_fast_chain
mov.l @(lc_cut_misfire_latch_address,pc),r2
mov.b @r2,r0
cmp/eq 0x1,r0
bt lc_cut_latch
lc_cut_fast_chain:
mov.l @r15+,r2
mov.l @(lc_cut_stock_divider,pc),r0
jmp @r0
mov.l @r15+,r0

lc_cut_full:
sts.l pr,@-r15
mov.l r1,@-r15
mov.l r3,@-r15
mov.l r4,@-r15
mov.l r5,@-r15
mov.l r6,@-r15
mov.l r7,@-r15
mov r2,r6
stc sr,r0
mov.l r0,@-r15
mov.l @(lc_cut_state_address,pc),r5
mov r5,r4
add 0x1c,r4
bsr 0x000D6268
nop
tst r2,r2
bt lc_cut_chain
mov.w @(0x1a,r5),r0
extu.w r0,r1
mov.w @(lc_cut_u_one,pc),r3
cmp/hi r3,r1
bt lc_cut_reset
mov.l @(lc_cut_sync_address,pc),r3
mov.b @r3,r0
tst 0x80,r0
bt lc_cut_chain
mov.l @(lc_cut_apc_mode_address,pc),r3
mov.b @r3,r0
tst 0x40,r0
bf lc_cut_chain
mov.l @(lc_cut_output_state_address,pc),r3
mov.b @r3,r0
tst 0x80,r0
bt lc_cut_chain
mov.l @(lc_cut_port_state_address,pc),r3
mov.b @r3,r0
tst 0x80,r0
bt lc_cut_chain
mov.l @(lc_cut_veto_address,pc),r3
mov.b @r3,r0
tst 0x80,r0
bf lc_cut_chain
mov.l @(lc_cut_dwell_mask_address,pc),r3
mov.b @(0x1,r3),r0
tst r0,r0
bf lc_cut_chain
mov.b @r3,r0
extu.b r0,r0
tst r0,r0
bt lc_cut_chain
mov r0,r7
add -0x1,r7
tst r0,r7
bf lc_cut_chain
mov #0x40,r7
cmp/hs r7,r0
bt lc_cut_chain
mov #0x4,r5
tst 0x2a,r0
bt lc_cut_index_4
add 0x2,r5
lc_cut_index_4:
tst 0xc,r0
bt lc_cut_index_8
add 0x4,r5
lc_cut_index_8:
tst 0x30,r0
bt lc_cut_index_ready
add 0x8,r5
lc_cut_index_ready:
mov r5,r0
mov.w @(r0,r4),r7
extu.w r7,r7
mov.w @(lc_cut_one,pc),r3
cmp/hs r3,r7
bt lc_cut_reset
mov r1,r2
shll r2
add r1,r2
shll r2
add r2,r7
mov #0x0,r2
cmp/hs r3,r7
bf lc_cut_commit
sub r3,r7
mov #0x1,r2
lc_cut_commit:
mov.l @(lc_cut_extension_address,pc),r3
stc sr,r6
mov r6,r0
or 0xf0,r0
ldc r0,sr
mov r5,r0
mov.w r7,@(r0,r4)
mov.l @(0x10,r3),r0
add r1,r0
mov.l r0,@(0x10,r3)
mov.w @(0x18,r3),r0
add 0x1,r0
mov.w r0,@(0x18,r3)
tst r2,r2
bt lc_cut_unmask
mov.l @(lc_cut_veto_address,pc),r3
mov.b @r3,r0
or 0x80,r0
mov.b r0,@r3
mov.b @(0x1,r4),r0
add 0x1,r0
mov.b r0,@(0x1,r4)
lc_cut_unmask:
ldc r6,sr
bra lc_cut_chain
nop
lc_cut_reset:
bsr 0x000D6274
nop
lc_cut_chain:
mov.l @r15+,r0
ldc r0,sr
mov.l @r15+,r7
mov.l @r15+,r6
mov.l @r15+,r5
mov.l @r15+,r4
mov.l @r15+,r3
mov.l @r15+,r1
lds.l @r15+,pr
mov.l @r15+,r2
mov.l @(lc_cut_stock_divider,pc),r0
jmp @r0
mov.l @r15+,r0

.org 0x000D61F0
lc_cut_state_address:
.long 0xFFFF5D40
lc_cut_sync_address:
.long 0xFFFF8501
lc_cut_apc_mode_address:
.long 0xFFFF24C9
lc_cut_output_state_address:
.long 0xFFFF84EA
lc_cut_port_state_address:
.long 0xFFFF4185
lc_cut_veto_address:
.long 0xFFFF8511
lc_cut_dwell_mask_address:
.long 0xFFFF13D1
lc_cut_extension_address:
.long 0xFFFF6100
lc_cut_stock_divider:
.long 0x00021CE0
lc_cut_u_one:
.word 1000
lc_cut_one:
.word 6000
lc_cut_quiet_address:
.long 0xFFFF5D5C
lc_cut_misfire_latch_address:
.long 0xFFFF436F
