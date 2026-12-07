// Scheduling, selector-arbitration, and startup wrappers for exact JK08A
// Launch Control (LCCF v1).
//
// Preserves external entry points consumed by can_telemetry v3 and
// rotational_idle (RICF v2):
//   - 0x000D3860 lc_periodic_wrapper
//   - 0x000D3880 lc_selector_arbiter
//   - 0x000D38A0 lc_startup_wrapper

.org 0x000D3860
lc_periodic_wrapper:
sts.l pr,@-r15
mov.l @(lc_periodic_stock,pc),r0
jsr @r0
nop
mov.l @(lc_engine_entry,pc),r0
jsr @r0
nop
lds.l @r15+,pr
rts
nop

.align 4
lc_periodic_stock:
.long 0x000A9554
lc_engine_entry:
.long 0x000D9400

.org 0x000D3880
lc_selector_arbiter:
mov.l @(lc_arbiter_state_address,pc),r1
mov.b @r1,r0
cmp/eq 0x0,r0
bt lc_selector_idle
mov.l @(lc_stock_ascd_host,pc),r0
jmp @r0
nop
lc_selector_idle:
mov.l @(lc_map_selector_host,pc),r0
jmp @r0
nop

.align 4
lc_arbiter_state_address:
.long 0xFFFF5D40
lc_stock_ascd_host:
.long 0x000D09D8
lc_map_selector_host:
.long 0x000D2108

// Startup wrapper: clears 44-byte base state (0xFFFF5D40), 32-byte extension
// (0xFFFF6100), and 32-byte live-adjust block (0xFFFF6120), seeds default
// efficiency 1000/1000 at extension+0x0C and prev_adjust_button=0x20 at
// live_adjust+0x0E, then tail-jumps to Map Switching startup (0x000D22A0)
// without pushing PR so warm operational reinit preserves PR == 0x00027C4C.
.org 0x000D38A0
lc_startup_wrapper:
mov.l @(lc_startup_state_addr,pc),r1
mov #0x0,r0
mov #0xb,r2
lc_startup_clear_base:
mov.l r0,@r1
add 0x4,r1
dt r2
bf lc_startup_clear_base
mov.l @(lc_startup_ext_addr,pc),r1
mov #0x10,r2
lc_startup_clear_ext_and_adj:
mov.l r0,@r1
add 0x4,r1
dt r2
bf lc_startup_clear_ext_and_adj
mov.l @(lc_startup_ext_addr,pc),r1
mov.l @(lc_startup_default_eff,pc),r0
mov.l r0,@(0xc,r1)
mov #0x2e,r0
mov #0x20,r2
mov.b r2,@(r0,r1)
mov.l @(lc_startup_base_chain,pc),r0
jmp @r0
nop

.align 4
lc_startup_state_addr:
.long 0xFFFF5D40
lc_startup_ext_addr:
.long 0xFFFF6100
lc_startup_default_eff:
.long 0x03E803E8
lc_startup_base_chain:
.long 0x000D22A0
