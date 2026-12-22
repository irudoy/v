// Live closed-loop ISC integrator and learned ISC offset freeze wrappers for
// exact JK08A Rotational Idle.
//
// Both entries live in the erased 0x000D8040..0x000D8100 span inside
// owned_rom so all existing Rotational Idle code entry addresses
// (0x000D8100..0x000D8D00) and the 0x000D8D00..0x000D9000 reserve stay
// unchanged.
//
// Both wrappers gate on u8[0xFFFF6207] (ri_suppress_trims), which is 1 across
// ACTIVE, RAMP_OUT, and COOLDOWN and 0 in IDLE.

// ---------------------------------------------------------------------------
// 1. ri_isc_wrapper @ 0x000D8040 (112 bytes; 0x000D8040..0x000D80B0)
// Hooked at 0x00041F00 (replaces 0x00044910 idle_air_periodic_map_lookup).
//
// While ri_suppress_trims != 0, executes stock 0x00044910 so unrelated flags,
// timers, and coolant-dependent bounds stay current, then restores the live
// closed-loop ISC feedback output (s16[0xFFFF1230]), fractional RPM-error
// accumulator (u16[0xFFFF121E]), fast underspeed peak-latch ratchet
// (u8[0xFFFF13F7]), and underspeed lookup latch (u8[0xFFFF1722]).
// ---------------------------------------------------------------------------
.org 0x000D8040
ri_isc_wrapper:
mov.l @(ri_isc_state,pc),r1
mov.b @(0x7,r1),r0
tst r0,r0
bf ri_isc_hold
mov.l @(ri_isc_stock_task,pc),r0
jmp @r0
nop

ri_isc_hold:
sts.l pr,@-r15
mov.l @(ri_isc_fb_word,pc),r1
mov.w @r1,r0
mov.l r0,@-r15
mov.l @(ri_isc_acc_word,pc),r1
mov.w @r1,r0
mov.l r0,@-r15
mov.l @(ri_isc_ratchet_byte,pc),r1
mov.b @r1,r0
mov.l r0,@-r15
mov.l @(ri_isc_lookup_byte,pc),r1
mov.b @r1,r0
mov.l r0,@-r15
mov.l @(ri_isc_stock_task,pc),r0
jsr @r0
nop
mov.l @(ri_isc_lookup_byte,pc),r1
mov.l @r15+,r0
mov.b r0,@r1
mov.l @(ri_isc_ratchet_byte,pc),r1
mov.l @r15+,r0
mov.b r0,@r1
mov.l @(ri_isc_acc_word,pc),r1
mov.l @r15+,r0
mov.w r0,@r1
mov.l @(ri_isc_fb_word,pc),r1
mov.l @r15+,r0
mov.w r0,@r1
lds.l @r15+,pr
rts
nop

.align 4
ri_isc_state:
.long 0xFFFF6200
ri_isc_stock_task:
.long 0x00044910
ri_isc_fb_word:
.long 0xFFFF1230
ri_isc_acc_word:
.long 0xFFFF121E
ri_isc_ratchet_byte:
.long 0xFFFF13F7
ri_isc_lookup_byte:
.long 0xFFFF1722

// ---------------------------------------------------------------------------
// 2. ri_isc_learn_wrapper @ 0x000D80B0 (80 bytes; 0x000D80B0..0x000D8100)
// Hooked at 0x00041EEC (replaces 0x00044408 learned ISC task wrapper).
//
// Stock 0x00044408 calls 0x00043BF4 (condition evaluator) then tail-calls
// 0x00043E62 (learned ISC offset updater). While ri_suppress_trims != 0,
// runs 0x00043BF4 normally so shared idle flags and timers update, clears the
// learned-ISC permit bit u8[0xFFFF2491].bit6 (0x40), and tail-jumps to
// 0x00043E62 so s32[0xFFFF4958] / s16[0xFFFF4960] never integrates a frozen
// live ISC offset while preserving the ~0xFFFF494C mirror and diagnostic reset
// paths.
// ---------------------------------------------------------------------------
.org 0x000D80B0
ri_isc_learn_wrapper:
mov.l @(ri_iscl_state,pc),r1
mov.b @(0x7,r1),r0
tst r0,r0
bf ri_iscl_suppress
mov.l @(ri_iscl_stock_task,pc),r0
jmp @r0
nop

ri_iscl_suppress:
sts.l pr,@-r15
mov.l @(ri_iscl_cond_fn,pc),r0
jsr @r0
nop
mov.l @(ri_iscl_permit_byte,pc),r1
mov.b @r1,r0
and 0xBF,r0
mov.b r0,@r1
mov.l @(ri_iscl_update_fn,pc),r0
lds.l @r15+,pr
jmp @r0
nop

.align 4
ri_iscl_state:
.long 0xFFFF6200
ri_iscl_stock_task:
.long 0x00044408
ri_iscl_cond_fn:
.long 0x00043BF4
ri_iscl_permit_byte:
.long 0xFFFF2491
ri_iscl_update_fn:
.long 0x00043E62
