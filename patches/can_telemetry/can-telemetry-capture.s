// Shared SH-2E coherent Multi-ID snapshot builder, Dynamic Watch emitter,
// knock margin wrapper, and single-TX-mailbox STDID-reconfiguring submitter
// template for CAN Telemetry v3 (canonical 7MFK/JK08A coordinates; target
// bindings supplied via per-target .equ header from patches/target_symbols.py).
//
// Each bank holds up to 7 frames x 10 bytes: [u16 control0 (can_id << 4), u8 data[8]].
// Bank A sits at 0xFFFF5E20..0xFFFF5E67 (72 B), Bank B at 0xFFFF5E68..0xFFFF5EAF (72 B).
// Dynamic Watch state sits at 0xFFFF5EB0..0xFFFF5F9F (240 B).

.include "can-telemetry-identity.h"

.org CAN_CAPTURE_ORG
telemetry_capture:
sts.l pr,@-r15
bsr telemetry_config_valid
nop
tst r0,r0
bt telemetry_capture_return

mov.l @(telemetry_capture_state,pc),r3
mov.b @(0xB,r3),r0
cmp/eq 0x1,r0
bt telemetry_capture_enabled
cmp/eq 0x2,r0
bt telemetry_capture_return
mov.b @(0x7,r3),r0
tst 0x10,r0
bf telemetry_capture_enabled
mov.b @(0x3,r4),r0
cmp/eq 0x1,r0
bf telemetry_capture_return

telemetry_capture_enabled:
mov.w @(0x8,r3),r0
add 0x1,r0
mov.w r0,@(0x8,r3)
mov.b @(0xA,r3),r0
extu.b r0,r1
add 0x1,r1
cmp/hs r2,r1
bt telemetry_capture_due
mov r1,r0
mov.b r0,@(0xA,r3)
bra telemetry_capture_return
nop

telemetry_capture_due:
mov #0x0,r0
mov.b r0,@(0xA,r3)
mov.b @(0x2,r3),r0
tst r0,r0
bt telemetry_capture_idle

// Transmitter busy: replace pending bank; record overrun if pending was occupied.
mov.b @(0x1,r3),r0
tst r0,r0
bt telemetry_capture_busy_bank
mov.b @(0x7,r3),r0
or 0x1,r0
mov.b r0,@(0x7,r3)
mov.b @(0xE,r3),r0
cmp/eq -0x1,r0
bt telemetry_capture_busy_bank
add 0x1,r0
mov.b r0,@(0xE,r3)

telemetry_capture_busy_bank:
mov.b @r3,r0
tst r0,r0
bt telemetry_capture_busy_bank_b
mov.l @(telemetry_capture_bank_a,pc),r4
mov #0x0,r5
bra telemetry_capture_busy_build
nop
telemetry_capture_busy_bank_b:
mov.l @(telemetry_capture_bank_b,pc),r4
mov #0x1,r5
telemetry_capture_busy_build:
bsr telemetry_build_bank
nop
mov #0x1,r0
mov.b r0,@(0x1,r3)
bra telemetry_capture_return
nop

telemetry_capture_idle:
mov.b @r3,r0
tst r0,r0
bt telemetry_capture_idle_bank_b
mov.l @(telemetry_capture_bank_a,pc),r4
mov #0x0,r5
bra telemetry_capture_idle_build
nop
telemetry_capture_idle_bank_b:
mov.l @(telemetry_capture_bank_b,pc),r4
mov #0x1,r5
telemetry_capture_idle_build:
bsr telemetry_build_bank
nop
mov.b @r3,r0
tst r0,r0
bt telemetry_capture_publish_bank_b
mov #0x0,r0
bra telemetry_capture_publish_bank
nop
telemetry_capture_publish_bank_b:
mov #0x1,r0
telemetry_capture_publish_bank:
mov.b r0,@r3
mov #0x0,r0
mov.b r0,@(0x1,r3)
mov.b r0,@(0x3,r3)
mov #0x1,r0
mov.b r0,@(0x2,r3)
bsr telemetry_request_frame
nop

telemetry_capture_return:
lds.l @r15+,pr
rts
nop

.align 4
telemetry_capture_state:
.long CAN_STATE_RAM
telemetry_capture_bank_a:
.long CAN_BANK_A_RAM
telemetry_capture_bank_b:
.long CAN_BANK_B_RAM

// Shared v3 ROM configuration validator (called by capture, hcan1_init, and control_poll).
// Out: r0 = 1 if valid (r4 = config base 0x000D4E00, r2 = tick_divisor), else 0.
.org CAN_CONFIG_VALID_ORG
telemetry_config_valid:
mov.l @(telemetry_capture_config,pc),r4
mov.w @r4,r0
mov.w @(telemetry_config_magic,pc),r1
cmp/eq r1,r0
bf telemetry_config_invalid
mov.b @(0x2,r4),r0
cmp/eq TELEMETRY_PROTOCOL_VERSION,r0
bf telemetry_config_invalid
mov.b @(0x3,r4),r0
extu.b r0,r0
mov #0x1,r1
cmp/hi r1,r0
bt telemetry_config_invalid
mov.b @(0x4,r4),r0
tst r0,r0
bf telemetry_config_invalid
mov.b @(0x5,r4),r0
tst r0,r0
bf telemetry_config_invalid
mov.b @(0x6,r4),r0
extu.b r0,r2
tst r2,r2
bt telemetry_config_invalid
mov.b @(0x7,r4),r0
tst r0,r0
bf telemetry_config_invalid
mov.w @(0x8,r4),r0
extu.w r0,r0
tst r0,r0
bt telemetry_config_invalid
mov.w @(telemetry_config_can_id_max,pc),r1
cmp/hi r1,r0
bt telemetry_config_invalid
mov.w @(telemetry_config_crc,pc),r1
mov.w @(0xA,r4),r0
cmp/eq r1,r0
bf telemetry_config_invalid
mov.l @(0xC,r4),r0
mov.l @(telemetry_config_integrity,pc),r1
cmp/eq r1,r0
bf telemetry_config_invalid
mov #0x1,r0
rts
nop
telemetry_config_invalid:
mov #0x0,r0
rts
nop

.align 4
telemetry_capture_config:
.long CAN_CONFIG_ADDR
telemetry_config_integrity:
.long 0x54454C33
telemetry_config_magic:
.word 0x4354
telemetry_config_can_id_max:
.word TELEMETRY_MAX_BASE_CAN_ID
telemetry_config_crc:
.word TELEMETRY_SCHEMA_CRC

.org CAN_WATCH_SLOT_ORG
// Dynamic Watch slot address/width validator shared by capture and control.
// In: r1 = (width << 24) | addr24.
// Out: r0 = source pointer (0 if invalid), r2 = width. Clobbers r1.
telemetry_watch_slot:
mov r1,r0
shlr16 r0
shlr8 r0
and 0xF,r0
mov r0,r2
cmp/eq 0x1,r0
bt telemetry_watch_slot_width
cmp/eq 0x2,r0
bt telemetry_watch_slot_width
cmp/eq 0x4,r0
bf telemetry_watch_slot_invalid
telemetry_watch_slot_width:
add -0x1,r0
and r1,r0
tst r0,r0
bf telemetry_watch_slot_invalid
shll8 r1
shlr8 r1
mov.l @(telemetry_watch_window_start,pc),r0
cmp/hs r0,r1
bf telemetry_watch_slot_invalid
mov.l @(telemetry_watch_window_end,pc),r0
sub r2,r0
cmp/hi r0,r1
bt telemetry_watch_slot_invalid
mov.l r2,@-r15
mov.l @(telemetry_watch_page_low,pc),r2
mov.w @(telemetry_watch_page_low_bias,pc),r0
add r0,r2
mov.l @(telemetry_watch_page_high,pc),r0
sub r2,r0
and r1,r0
add r2,r0
extu.w r1,r1
add r1,r0
mov.l @r15+,r2
rts
nop
telemetry_watch_slot_invalid:
mov #0x0,r0
rts
nop

// CRC-16/CCITT-FALSE of bytes 0..5. In: r4 = bytes 0..3, r5 = bytes 4..7.
// Out: r0 = CRC-16. Clobbers r1, r2, r3, r6, r7.
.org CAN_CRC16_ORG
telemetry_crc16:
mov #-0x1,r2
shll16 r2
mov.l @(telemetry_crc_poly,pc),r7
mov r4,r1
mov #0x6,r6
telemetry_crc_byte:
mov r6,r0
cmp/eq 0x2,r0
bf telemetry_crc_load
mov r5,r1
telemetry_crc_load:
mov r1,r0
shlr16 r0
shlr8 r0
shll16 r0
shll8 r0
xor r0,r2
shll8 r1
mov #0x8,r3
telemetry_crc_bit:
shll r2
bf telemetry_crc_next
xor r7,r2
telemetry_crc_next:
dt r3
bf telemetry_crc_bit
dt r6
bf telemetry_crc_byte
mov r2,r0
shlr16 r0
rts
nop

.align 4
telemetry_watch_window_start:
.long CAN_DYN_WINDOW_START
telemetry_watch_window_end:
.long 0x00FFC000
telemetry_watch_page_low:
.long 0xFFFE8000
telemetry_watch_page_high:
.long 0xFFFF0000
telemetry_crc_poly:
.long 0x10210000
telemetry_watch_page_low_bias:
.word 0x8000

.org CAN_BUILD_BANK_ORG
// Build one staggered Multi-ID tick bank into r4 (bank index r5 = 0 or 1).
// r3 = state base (0xFFFF5E00).
// Order ensures 0x6F0 starts the tick, optional 0x6F9 Watch precedes the
// phase terminator (0x6F5 on even, 0x6F6 on 1/5, 0x6F7 on 3, 0x6F8 on 7).
telemetry_build_bank:
sts.l pr,@-r15
mov.l r8,@-r15
mov.l r9,@-r15
mov.l r10,@-r15
mov.l r11,@-r15
mov.l r12,@-r15
mov r3,r8
mov r4,r9
mov #0x0,r10
mov r5,r12
mov.l @(telemetry_build_config,pc),r1
mov.w @(0x8,r1),r0
extu.w r0,r11
// Clear delivered fault mask for target bank (0x06 for bank A, 0x1C for bank B).
mov #0x0,r0
tst r12,r12
bf telemetry_build_clear_fb
mov.b r0,@(0x6,r8)
bra telemetry_build_fast
nop
telemetry_build_clear_fb:
mov r8,r1
add 0x1C,r1
mov.b r0,@r1

telemetry_build_fast:
mov #0x0,r6
bsr telemetry_emit_core_frame
nop
mov #0x1,r6
bsr telemetry_emit_core_frame
nop
mov #0x2,r6
bsr telemetry_emit_core_frame
nop

// Dispatch staggered Medium (div=2) and Slow (div=8) tiers by phase = seq8 & 7.
mov.b @(0x9,r8),r0
and 0x7,r0
mov r0,r7
tst 0x1,r0
bf telemetry_build_odd

// Even phases (0, 2, 4, 6): 0x6F3 -> [0x6F9] -> 0x6F5 (terminator).
mov #0x3,r6
bsr telemetry_emit_core_frame
nop
bsr telemetry_build_watch
nop
mov #0x5,r6
bsr telemetry_emit_core_frame
nop
bra telemetry_build_finish
nop

telemetry_build_odd:
// Odd phases (1, 3, 5, 7): emit 0x6F4 and atomically rearm all 6 knock latches.
mov #0x4,r6
bsr telemetry_emit_core_frame
nop
mov.w @(telemetry_build_margin_idle,pc),r1
mov r8,r5
add 0x10,r5
mov #0x6,r2
telemetry_build_margin_rearm_loop:
mov.w r1,@r5
add 0x2,r5
dt r2
bf telemetry_build_margin_rearm_loop

mov r7,r0
cmp/eq 0x3,r0
bt telemetry_build_phase3
cmp/eq 0x7,r0
bt telemetry_build_phase7

// Phases 1, 5: [0x6F9] -> 0x6F6 (terminator).
bsr telemetry_build_watch
nop
mov #0x6,r6
bsr telemetry_emit_core_frame
nop
bra telemetry_build_finish
nop

telemetry_build_phase3:
// Phase 3: 0x6F6 -> [0x6F9] -> 0x6F7 (terminator).
mov #0x6,r6
bsr telemetry_emit_core_frame
nop
bsr telemetry_build_watch
nop
mov #0x7,r6
bsr telemetry_emit_core_frame
nop
bra telemetry_build_finish
nop

telemetry_build_phase7:
// Phase 7: 0x6F6 -> [0x6F9] -> snapshot fault mask -> 0x6F8 (health terminator).
mov #0x6,r6
bsr telemetry_emit_core_frame
nop
bsr telemetry_build_watch
nop
mov.b @(0x7,r8),r0
and 0x0F,r0
tst r12,r12
bf telemetry_build_store_fb
mov.b r0,@(0x6,r8)
bra telemetry_build_emit_health
nop
telemetry_build_store_fb:
mov r8,r1
add 0x1C,r1
mov.b r0,@r1
telemetry_build_emit_health:
mov #0x8,r6
bsr telemetry_emit_core_frame
nop

telemetry_build_finish:
mov r10,r0
tst r12,r12
bf telemetry_build_count_b
mov.b r0,@(0x4,r8)
bra telemetry_build_epilogue
nop
telemetry_build_count_b:
mov.b r0,@(0x5,r8)
telemetry_build_epilogue:
mov r8,r3
mov.l @r15+,r12
mov.l @r15+,r11
mov.l @r15+,r10
mov.l @r15+,r9
mov.l @r15+,r8
lds.l @r15+,pr
rts
nop

.align 4
telemetry_build_config:
.long CAN_CONFIG_ADDR
telemetry_build_margin_idle:
.word 0x7FFF

.org CAN_KNOCK_MARGIN_ORG
// Knock margin latch behind the only literal of the knock slice evaluator.
// Identical silicon-proven behavior: latches per-channel min(threshold - metric)
// for channels 1..6 at 0xFFFF5E10..0xFFFF5E1B.
telemetry_knock_margin_wrapper:
sts.l pr,@-r15
mov.l @(telemetry_margin_stock,pc),r0
jsr @r0
nop
mov.l @(telemetry_margin_selector,pc),r1
mov.b @r1,r0
tst 0x8,r0
bt telemetry_margin_primary_channel
mov.l @(telemetry_margin_channel_alternate,pc),r1
bra telemetry_margin_channel
nop
telemetry_margin_primary_channel:
mov.l @(telemetry_margin_channel_primary,pc),r1
telemetry_margin_channel:
mov.b @r1,r0
extu.b r0,r4
tst r4,r4
bt telemetry_margin_return
mov #0x6,r1
cmp/hi r1,r4
bt telemetry_margin_return
add -0x1,r4
mov.l @(telemetry_margin_metric,pc),r1
mov r4,r0
shll2 r0
mov.l @(r0,r1),r7
mov.l @(telemetry_margin_threshold,pc),r1
mov r4,r0
shll r0
mov.w @(r0,r1),r2
extu.w r2,r2
mov.l @(telemetry_margin_bias,pc),r5
add r5,r2
mov.w @(telemetry_margin_idle,pc),r3
add 0x1,r3
cmp/hi r2,r7
bt telemetry_margin_exceeded
sub r7,r2
add r3,r2
bra telemetry_margin_compare
nop
telemetry_margin_exceeded:
sub r2,r7
cmp/hi r3,r7
bf telemetry_margin_negative
mov r3,r7
telemetry_margin_negative:
mov r3,r2
sub r7,r2
telemetry_margin_compare:
mov.l @(telemetry_margin_latch,pc),r1
mov.w @(r0,r1),r5
add r3,r5
cmp/hs r5,r2
bt telemetry_margin_return
sub r3,r2
mov.w r2,@(r0,r1)
telemetry_margin_return:
lds.l @r15+,pr
rts
nop

.align 4
telemetry_margin_stock:
.long CAN_KNOCK_MARGIN_STOCK
telemetry_margin_selector:
.long CAN_MARGIN_SELECTOR
telemetry_margin_channel_alternate:
.long CAN_MARGIN_CH_ALT
telemetry_margin_channel_primary:
.long CAN_MARGIN_CH_PRI
telemetry_margin_metric:
.long CAN_MARGIN_METRIC
telemetry_margin_threshold:
.long CAN_MARGIN_THRESHOLD
telemetry_margin_bias:
.long 0x80000000
telemetry_margin_latch:
.long CAN_MARGIN_LATCH_RAM
telemetry_margin_idle:
.word 0x7FFF

// Emit one 10-byte bank slot for core frame r6 (0..8) at @r9, advancing r9 += 10, r10 += 1.
telemetry_emit_core_frame:
mov r11,r0
add r6,r0
shll2 r0
shll2 r0
mov.w r0,@r9
add 0x2,r9
mov r6,r5
shll2 r5
shll2 r5
shll r5
mov.l @(telemetry_frame_table,pc),r1
add r1,r5
mov #0x8,r2
telemetry_emit_core_byte_loop:
mov.l @r5+,r1
mov.b @r1,r0
mov.b r0,@r9
add 0x1,r9
dt r2
bf telemetry_emit_core_byte_loop
add 0x1,r10
rts
nop

.align 4
telemetry_frame_table:
.long CAN_FRAME_TABLE_ORG

.org CAN_REQUEST_FRAME_ORG
// Transmit bank slot tx_index (10 bytes: u16 control0, u8 data[8]) via mailbox 26.
// Per SH7058S/SH7059 manual 17.7.6, STDID reconfiguration is valid whenever TXPR==0.
telemetry_request_frame:
mov.l @(telemetry_request_state,pc),r3
mov.b @r3,r0
tst r0,r0
bt telemetry_request_bank_a
mov.l @(telemetry_request_bank_b,pc),r4
bra telemetry_request_bank_selected
nop
telemetry_request_bank_a:
mov.l @(telemetry_request_bank_a_literal,pc),r4
telemetry_request_bank_selected:
mov.b @(0x3,r3),r0
extu.b r0,r1
mov r1,r2
shll2 r1
shll r1
shll r2
add r2,r1
add r1,r4
mov.l @(telemetry_mailbox_ctrl,pc),r5
mov.w @r4+,r0
mov.w r0,@r5
add 0x8,r5
mov #0x8,r2
telemetry_request_copy_loop:
mov.b @r4+,r0
mov.b r0,@r5
add 0x1,r5
dt r2
bf telemetry_request_copy_loop
mov.l @(telemetry_txpr1,pc),r1
mov.w @(telemetry_mailbox26_mask,pc),r0
mov.w r0,@r1
rts
nop

.align 4
telemetry_request_state:
.long CAN_STATE_RAM
telemetry_request_bank_a_literal:
.long CAN_BANK_A_RAM
telemetry_request_bank_b:
.long CAN_BANK_B_RAM
telemetry_mailbox_ctrl:
.long CAN_MAILBOX_CTRL
telemetry_txpr1:
.long CAN_TXPR
telemetry_mailbox26_mask:
.word CAN_MAILBOX_MASK

// Emit optional Dynamic Watch frame (base+9, 0x6F9) if watch_gen != 0 and
// (seq8 & active_div_mask) == 0. Preserves r7, r8, r11, r12; updates r9, r10.
telemetry_build_watch:
mov.l @(telemetry_watch_ram,pc),r6
mov.b @(0x2,r6),r0
extu.b r0,r1
tst r1,r1
bt telemetry_build_watch_ret
mov.b @(0x4,r6),r0
mov r0,r2
mov.b @(0x9,r8),r0
and r2,r0
tst r0,r0
bf telemetry_build_watch_ret

sts.l pr,@-r15
mov.l r7,@-r15
mov.l r13,@-r15
mov.l r14,@-r15
mov r9,r14
mov.b @(0x3,r6),r0
extu.b r0,r3
mov.b @(0x5,r6),r0
extu.b r0,r4
cmp/hs r3,r4
bt telemetry_build_watch_corrupt
mov r6,r5
add 0x8,r5
add r4,r5
mov.b @r5,r0
extu.b r0,r13
tst r13,r13
bt telemetry_build_watch_corrupt
mov #0x7,r7
cmp/hi r7,r13
bt telemetry_build_watch_corrupt

// Write control0 = (base_can_id + 9) << 4 and header = (sub_group << 6) | gen.
mov r11,r0
add TELEMETRY_WATCH_FRAME_OFFSET,r0
shll2 r0
shll2 r0
mov.w r0,@r9
add 0x2,r9
mov r4,r0
shll2 r0
shll2 r0
shll2 r0
or r1,r0
mov.b r0,@r9
add 0x1,r9

// Slot table offset = watch_ram + 0x10 + sub_group * 28 (sub_group * 32 - sub_group * 4).
mov r4,r5
shll2 r5
mov r5,r0
shll2 r5
shll r5
sub r0,r5
add r6,r5
add 0x10,r5

telemetry_build_watch_slot_loop:
mov.l @r5+,r1
bsr telemetry_watch_slot
nop
tst r0,r0
bt telemetry_build_watch_corrupt
cmp/hs r2,r7
bf telemetry_build_watch_corrupt
sub r2,r7
telemetry_build_watch_byte_loop:
mov.b @r0+,r1
mov.b r1,@r9
add 0x1,r9
dt r2
bf telemetry_build_watch_byte_loop
dt r13
bf telemetry_build_watch_slot_loop

tst r7,r7
bt telemetry_build_watch_advance
mov #0x0,r0
telemetry_build_watch_pad:
mov.b r0,@r9
add 0x1,r9
dt r7
bf telemetry_build_watch_pad

telemetry_build_watch_advance:
add 0x1,r10
add 0x1,r4
cmp/hs r3,r4
bf telemetry_build_watch_store_sub
mov #0x0,r4
telemetry_build_watch_store_sub:
mov r4,r0
mov.b r0,@(0x5,r6)
bra telemetry_build_watch_done
nop

telemetry_build_watch_corrupt:
mov r14,r9
mov #0x0,r0
mov.b r0,@r6
mov.b r0,@(0x2,r6)

telemetry_build_watch_done:
mov.l @r15+,r14
mov.l @r15+,r13
mov.l @r15+,r7
lds.l @r15+,pr
telemetry_build_watch_ret:
rts
nop

.align 4
telemetry_watch_ram:
.long CAN_WATCH_RAM
