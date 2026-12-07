// Startup, periodic, idle-air, STFT, LTFT, and IAVL wrappers for exact JK08A
// Rotational Idle.
//
// All six entries are hooked via 4-byte pointer replacements on top of the
// complete Map Switching -> Rolling Launch -> CAN Telemetry composition.

// ---------------------------------------------------------------------------
// 1. ri_startup_wrapper @ 0x000D8100 (48 bytes)
// Hooked at 0x00027D28 (replaces 0x000D42F0 CAN telemetry startup wrapper).
// Clears 0xFFFF6200..0xFFFF623F (64 bytes) so Rotational Idle always starts
// OFF after ignition reset, then tail-jumps into the existing startup chain
// without pushing PR so warm operational reinit preserves PR == 0x00027C4C.
// ---------------------------------------------------------------------------
.org 0x000D8100
ri_startup_wrapper:
mov.l @(ri_startup_ram,pc),r1
mov #0x0,r0
mov #0x10,r2
ri_startup_clear_loop:
mov.l r0,@r1
add 0x4,r1
dt r2
bf ri_startup_clear_loop
mov.l @(ri_startup_chain,pc),r0
jmp @r0
nop

.align 4
ri_startup_ram:
.long 0xFFFF6200
ri_startup_chain:
.long 0x000D42F0

// ---------------------------------------------------------------------------
// 2. ri_periodic_wrapper @ 0x000D8130 (40 bytes)
// Hooked at 0x00021970 (replaces 0x000D3860 Rolling Launch periodic wrapper).
// Runs stock + Rolling Launch first, then advances Rotational Idle once per
// 10.24 ms scheduler tick.
// ---------------------------------------------------------------------------
.org 0x000D8130
ri_periodic_wrapper:
sts.l pr,@-r15
mov.l @(ri_periodic_chain,pc),r0
jsr @r0
nop
mov.l @(ri_periodic_engine,pc),r0
jsr @r0
nop
lds.l @r15+,pr
rts
nop

.align 4
ri_periodic_chain:
.long 0x000D3860
ri_periodic_engine:
.long 0x000D84E0

// ---------------------------------------------------------------------------
// 3. ri_idle_air_wrapper @ 0x000D8158 (64 bytes)
// Hooked at 0x00041F24 (replaces 0x00047732 opening_area_upper_builder task).
// While ri_air_active != 0, adds ri_air_cmd (saturating at 0xFFFF) to
// idle_opening_area_upper_bound_input (0xFFFF122A) immediately before
// opening_area_upper_builder derives 0xFFFF133E for both primary and trustful
// ETC consumers.
// ---------------------------------------------------------------------------
.org 0x000D8158
ri_idle_air_wrapper:
mov.l @(ri_air_state,pc),r1
mov.b @(0x6,r1),r0
tst r0,r0
bt ri_air_passthrough
mov.w @(0xA,r1),r0
extu.w r0,r2
mov.l @(ri_air_target_word,pc),r1
mov.w @r1,r0
extu.w r0,r0
add r2,r0
mov #-0x1,r3
extu.w r3,r3
cmp/hi r3,r0
bf ri_air_store
mov r3,r0
ri_air_store:
mov.w r0,@r1
ri_air_passthrough:
mov.l @(ri_air_stock_task,pc),r0
jmp @r0
nop

.align 4
ri_air_state:
.long 0xFFFF6200
ri_air_target_word:
.long 0xFFFF122A
ri_air_stock_task:
.long 0x00047732

// ---------------------------------------------------------------------------
// 4. ri_stft_wrapper @ 0x000D8198 (80 bytes)
// Hooked at 0x00021A48 (replaces 0x0005C910 stft_diagnostic_word_publisher).
// While ri_suppress_trims != 0, temporarily sets Service 0x30 closed-loop
// override bit (0xFFFF99C4.bit1) with neutral 100% value (0xFFFF9925 = 100)
// around the stock publisher call, then restores both bytes immediately.
// ---------------------------------------------------------------------------
.org 0x000D8198
ri_stft_wrapper:
mov.l @(ri_stft_state,pc),r1
mov.b @(0x7,r1),r0
tst r0,r0
bf ri_stft_override
mov.l @(ri_stft_stock_task,pc),r0
jmp @r0
nop

ri_stft_override:
sts.l pr,@-r15
mov.l @(ri_stft_s30_flags,pc),r1
mov.b @r1,r0
mov.l r0,@-r15
or 0x2,r0
mov.b r0,@r1
mov.l @(ri_stft_s30_val,pc),r2
mov.b @r2,r0
mov.l r0,@-r15
mov #0x64,r0
mov.b r0,@r2
mov.l @(ri_stft_stock_task,pc),r0
jsr @r0
nop
mov.l @(ri_stft_s30_val,pc),r2
mov.l @r15+,r0
mov.b r0,@r2
mov.l @(ri_stft_s30_flags,pc),r1
mov.l @r15+,r0
mov.b r0,@r1
lds.l @r15+,pr
rts
nop

.align 4
ri_stft_state:
.long 0xFFFF6200
ri_stft_stock_task:
.long 0x0005C910
ri_stft_s30_flags:
.long 0xFFFF99C4
ri_stft_s30_val:
.long 0xFFFF9925

// ---------------------------------------------------------------------------
// 5. ri_ltft_wrapper @ 0x000D81E8 (32 bytes)
// Hooked at 0x00057E64 (replaces 0x00058740 ltft_learning_permit_producer).
// Returns 0 (learning disabled) while ri_suppress_trims != 0.
// ---------------------------------------------------------------------------
.org 0x000D81E8
ri_ltft_wrapper:
mov.l @(ri_ltft_state,pc),r1
mov.b @(0x7,r1),r0
tst r0,r0
bt ri_ltft_stock
mov #0x0,r0
rts
nop
ri_ltft_stock:
mov.l @(ri_ltft_stock_fn,pc),r0
jmp @r0
nop

.align 4
ri_ltft_state:
.long 0xFFFF6200
ri_ltft_stock_fn:
.long 0x00058740

// ---------------------------------------------------------------------------
// 6. ri_iavl_wrapper @ 0x000D8208 (56 bytes)
// Hooked at 0x00021A98 (replaces 0x00054134 IAVL caller task).
// Preserves u16[0xFFFF5708] and u16[0xFFFF570A] (as one aligned u32 at
// 0xFFFF5708) across the stock task while ri_suppress_trims != 0.
// ---------------------------------------------------------------------------
.org 0x000D8208
ri_iavl_wrapper:
mov.l @(ri_iavl_state,pc),r1
mov.b @(0x7,r1),r0
tst r0,r0
bf ri_iavl_hold
mov.l @(ri_iavl_stock_task,pc),r0
jmp @r0
nop

ri_iavl_hold:
sts.l pr,@-r15
mov.l @(ri_iavl_words,pc),r1
mov.l @r1,r0
mov.l r0,@-r15
mov.l @(ri_iavl_stock_task,pc),r0
jsr @r0
nop
mov.l @(ri_iavl_words,pc),r1
mov.l @r15+,r0
mov.l r0,@r1
lds.l @r15+,pr
rts
nop

.align 4
ri_iavl_state:
.long 0xFFFF6200
ri_iavl_words:
.long 0xFFFF5708
ri_iavl_stock_task:
.long 0x00054134
