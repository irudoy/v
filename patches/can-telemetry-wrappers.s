// Shared SH-2E CAN Telemetry v3 entry wrapper template (canonical 7MFK/JK08A
// coordinates; target bindings supplied via per-target .equ header from
// patches/target_symbols.py).
//
// The main wrapper preserves the displaced scheduler call, polls the unified
// 0x6FF control mailbox, and captures one coherent Multi-ID telemetry snapshot
// before interrupts are re-enabled. The knock wrapper latches the completed
// interval before the stock coordinator clears its event count. Startup clears
// the active 416-byte (0x1A0) telemetry allocation, arms the six knock margin
// latches with 0x7FFF, and continues the startup chain.

.org CAN_MAIN_WRAPPER_ORG
telemetry_main_wrapper:
sts.l pr,@-r15
mov.l @(telemetry_main_stock,pc),r0
jsr @r0
nop
mov.l @(telemetry_control_poll_entry,pc),r0
jsr @r0
nop
mov.l @(telemetry_capture_entry,pc),r0
jsr @r0
nop
lds.l @r15+,pr
rts
nop

.align 4
telemetry_main_stock:
.long CAN_MAIN_STOCK
telemetry_control_poll_entry:
.long CAN_CONTROL_POLL_ORG
telemetry_capture_entry:
.long CAN_CAPTURE_ORG

.org CAN_KNOCK_WRAPPER_ORG
telemetry_knock_wrapper:
sts.l pr,@-r15
mov.l @(telemetry_knock_state,pc),r1
mov.l @(telemetry_knock_count,pc),r2
mov.b @r2,r0
mov.b r0,@(0xC,r1)
mov.l @(telemetry_knock_mask,pc),r2
mov.b @r2,r0
mov.b r0,@(0xD,r1)
mov.l @(telemetry_knock_stock,pc),r0
jsr @r0
nop
lds.l @r15+,pr
rts
nop

.align 4
telemetry_knock_state:
.long CAN_STATE_RAM
telemetry_knock_count:
.long CAN_KNOCK_COUNT
telemetry_knock_mask:
.long CAN_KNOCK_MASK
telemetry_knock_stock:
.long CAN_KNOCK_STOCK

.org CAN_STARTUP_WRAPPER_ORG
telemetry_startup_wrapper:
mov.l @(telemetry_startup_state,pc),r1
mov #0x68,r2
mov #0x0,r0
telemetry_startup_clear_loop:
mov.l r0,@r1
add 0x4,r1
dt r2
bf telemetry_startup_clear_loop
mov.l @(telemetry_startup_margin_latch,pc),r1
mov.w @(telemetry_startup_margin_idle,pc),r0
mov #0x6,r2
telemetry_startup_margin_loop:
mov.w r0,@r1
add 0x2,r1
dt r2
bf telemetry_startup_margin_loop
mov.l @(telemetry_startup_stock,pc),r0
jmp @r0
nop

.align 4
telemetry_startup_state:
.long CAN_STATE_RAM
telemetry_startup_stock:
.long CAN_STARTUP_STOCK
telemetry_startup_margin_latch:
.long CAN_MARGIN_LATCH_RAM
telemetry_startup_margin_idle:
.word 0x7FFF
