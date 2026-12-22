// Primary APC ignition command adapter for exact JK08A Launch Control (LCCF v1).
//
// Preserves entry 0x000D3EA0 (chained from rotational_idle ri_ignition_adapter).
// In ACTIVE with branch 1 (STATIONARY) or 2 (ROLLING), without P0335 fallback
// 0xFFFF24C9.bit6, computes P = max(S, min(S + active_max_trim, floor_command))
// where active_max_trim is base+0x1E (0 below Stationary approach band) and
// floor_command is slot+0x08 (slots at 0x000D6350, stride 12).

.org 0x000D3EA0
lc_ignition_adapter:
sts.l pr,@-r15
sts.l macl,@-r15
mov.l r5,@-r15
mov.l r6,@-r15
mov.l r7,@-r15
mov r4,r5
mov.l @(lc_ign_state_address,pc),r1
mov.b @r1,r0
cmp/eq 0x1,r0
bf lc_ign_publish
mov.b @(0x5,r1),r0
cmp/eq 0x1,r0
bt lc_ign_branch_ok
cmp/eq 0x2,r0
bf lc_ign_publish
lc_ign_branch_ok:
mov.l @(lc_ign_apc_mode_address,pc),r2
mov.b @r2,r0
tst 0x40,r0
bf lc_ign_publish
mov.b @(0x4,r1),r0
extu.b r0,r0
mov #0x5,r2
cmp/hs r2,r0
bt lc_ign_publish
shll2 r0
mov r0,r2
shll r2
add r2,r0
mov.l @(lc_ign_slot_table,pc),r2
add r0,r2
mov.b @(0x8,r2),r0
extu.b r0,r3
mov #0x78,r2
cmp/hi r2,r3
bt lc_ign_publish
mov #0x1e,r0
mov.b @(r0,r1),r0
extu.b r0,r0
mov #0x28,r2
cmp/hi r2,r0
bt lc_ign_publish
extu.b r4,r2
add r2,r0
cmp/hi r3,r0
bf lc_ign_floor_ready
mov r3,r0
lc_ign_floor_ready:
cmp/hi r2,r0
bf lc_ign_publish
mov r0,r5
lc_ign_publish:
mov.l @(lc_ign_publisher,pc),r0
jsr @r0
nop
mov r5,r0
mov.l @(lc_ign_command_address,pc),r1
mov.b r0,@r1
mov r5,r4
mov.l @r15+,r7
mov.l @r15+,r6
mov.l @r15+,r5
lds.l @r15+,macl
lds.l @r15+,pr
mov.l @(lc_ign_stock_consumer,pc),r0
jmp @r0
nop

.org 0x000D3F48
lc_ign_state_address:
.long 0xFFFF5D40
lc_ign_apc_mode_address:
.long 0xFFFF24C9
lc_ign_slot_table:
.long 0x000D6350
lc_ign_command_address:
.long 0xFFFF2022
lc_ign_publisher:
.long 0x000D6540
lc_ign_stock_consumer:
.long 0x0002A892
