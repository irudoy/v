// Shared SH-2E HCAN1 control-mailbox initialization and polled unified control
// receiver template for CAN Telemetry v3 (canonical 7MFK/JK08A coordinates;
// target bindings supplied via per-target .equ header from
// patches/target_symbols.py).
//
// Receives all v3 control commands on base_can_id + 0x0F (default 0x6FF).
// Verifies CRC-16/CCITT-FALSE, handles START (0x01), STOP (0x02), and
// AUTOSTART (0x03) locally, forwards ECU Control (0x40..0x42) to
// telemetry_ecu_control_dispatch (0x000D5040), forwards WATCH_* (0x11..0x12)
// to telemetry_control_dispatch (0x000D49F0), and updates cmd_status (0xFFFF5EB1).

.include "can-telemetry-identity.h"

.org CAN_HCAN1_INIT_ORG
telemetry_hcan1_init_wrapper:
sts.l pr,@-r15
mov.l @(telemetry_control_stock_hcan1_init,pc),r0
jsr @r0
nop
mov.l r0,@-r15
mov.l @(telemetry_control_config_valid_init,pc),r0
jsr @r0
nop
tst r0,r0
bt telemetry_control_init_return

mov.w @(0x8,r4),r0
add TELEMETRY_CONTROL_CAN_ID_OFFSET,r0
shll2 r0
shll2 r0
mov.l @(telemetry_control_mailbox31,pc),r1
mov.w r0,@r1
mov #0x0,r0
mov.w r0,@(0x2,r1)
mov.w r0,@(0x6,r1)
mov.w r0,@(0x10,r1)
mov.w r0,@(0x12,r1)

mov.l @(telemetry_control_mbimr1,pc),r2
mov.w @r2,r0
mov.w @(telemetry_control_mailbox31_mask,pc),r3
or r3,r0
mov.w r0,@r2
mov.l @(telemetry_control_rxpr1,pc),r2
mov.w r3,@r2
mov.l @(telemetry_control_rfpr1,pc),r2
mov.w r3,@r2
mov.l @(telemetry_control_umsr1,pc),r2
mov.w r3,@r2

mov.w @(telemetry_control_receive_dlc8,pc),r0
mov.w r0,@(0x4,r1)

telemetry_control_init_return:
mov.l @r15+,r0
lds.l @r15+,pr
rts
nop

.align 4
telemetry_control_stock_hcan1_init:
.long CAN_HCAN1_INIT_STOCK
telemetry_control_config_valid_init:
.long CAN_CONFIG_VALID_ORG
telemetry_control_mailbox31:
.long CAN_CTRL_MAILBOX
telemetry_control_rxpr1:
.long CAN_CTRL_RXPR
telemetry_control_rfpr1:
.long CAN_CTRL_RFPR
telemetry_control_mbimr1:
.long CAN_CTRL_MBIMR
telemetry_control_umsr1:
.long CAN_CTRL_UMSR
telemetry_control_mailbox31_mask:
.word CAN_CTRL_MAILBOX_MASK
telemetry_control_receive_dlc8:
.word 0x0208

.org CAN_CONTROL_POLL_ORG
telemetry_control_poll:
sts.l pr,@-r15
mov.l @(telemetry_control_config_valid_poll,pc),r0
jsr @r0
nop
tst r0,r0
bt telemetry_control_poll_return

mov.l @(telemetry_control_rxpr1_poll,pc),r1
mov.w @r1,r0
mov.w @(telemetry_control_mailbox31_mask_poll,pc),r2
tst r2,r0
bf telemetry_control_poll_data
mov.l @(telemetry_control_rfpr1_poll,pc),r3
mov.w @r3,r0
tst r2,r0
bt telemetry_control_poll_return

telemetry_control_poll_clear:
mov.l @(telemetry_control_rxpr1_poll,pc),r3
mov.w r2,@r3
mov.l @(telemetry_control_rfpr1_poll,pc),r3
mov.w r2,@r3
mov.l @(telemetry_control_umsr1_poll,pc),r3
mov.w r2,@r3

telemetry_control_poll_return:
lds.l @r15+,pr
rts
nop

telemetry_control_poll_data:
mov.l @(telemetry_control_mailbox31_poll,pc),r4
mov.w @r4,r0
tst 0x8,r0
bf telemetry_control_poll_clear
mov.b @(0x5,r4),r0
cmp/eq 0x8,r0
bf telemetry_control_poll_clear
// Read MB31 data via 16-bit mov.w accesses (SH7058S/SH7059 Section 17.2.1
// prohibits 32-bit mov.l accesses on 16-bit HCAN-II mailbox registers).
mov.w @(0x8,r4),r0
shll16 r0
mov r0,r1
mov.w @(0xA,r4),r0
extu.w r0,r0
or r0,r1
mov.w @(0xC,r4),r0
shll16 r0
mov r0,r5
mov.w @(0xE,r4),r0
extu.w r0,r0
or r0,r5
mov r1,r4

mov.l @(telemetry_control_rxpr1_poll,pc),r3
mov.w r2,@r3
mov.l @(telemetry_control_rfpr1_poll,pc),r3
mov.w r2,@r3
mov.l @(telemetry_control_umsr1_poll,pc),r3
mov.w r2,@r3

mov.l @(telemetry_control_crc_entry,pc),r0
jsr @r0
nop
extu.w r5,r1
cmp/eq r1,r0
bt telemetry_control_crc_ok
mov #0x1,r0
bra telemetry_control_record_status
nop

telemetry_control_crc_ok:
mov r4,r0
shlr16 r0
shlr8 r0
extu.b r0,r0
cmp/eq 0x01,r0
bt telemetry_control_start
cmp/eq 0x02,r0
bt telemetry_control_stop
cmp/eq 0x03,r0
bt telemetry_control_autostart
cmp/eq 0x10,r0
bt telemetry_control_watch_clear
cmp/eq 0x40,r0
bt telemetry_control_ecu_dispatch
cmp/eq 0x41,r0
bt telemetry_control_ecu_dispatch
cmp/eq 0x42,r0
bt telemetry_control_ecu_dispatch
mov.l @(telemetry_control_dispatch_entry,pc),r0
jsr @r0
nop
bra telemetry_control_record_status
nop

telemetry_control_ecu_dispatch:
mov.l @(telemetry_control_ecu_entry,pc),r0
jsr @r0
nop
bra telemetry_control_record_status
nop

telemetry_control_start:
bsr telemetry_control_args_zero
nop
tst r0,r0
bt telemetry_control_arg_err
mov.l @(telemetry_control_state,pc),r3
mov #0x1,r0
mov.b r0,@(0xB,r3)
mov.l @(telemetry_control_config_poll,pc),r4
mov.b @(0x6,r4),r0
add -0x1,r0
mov.b r0,@(0xA,r3)
mov #0x0,r0
bra telemetry_control_record_status
nop

telemetry_control_stop:
bsr telemetry_control_args_zero
nop
tst r0,r0
bt telemetry_control_arg_err
mov.l @(telemetry_control_state,pc),r3
mov #0x2,r0
mov.b r0,@(0xB,r3)
mov #0x0,r0
mov.b r0,@(0x1,r3)
mov.b r0,@(0xA,r3)
bra telemetry_control_record_status
nop

telemetry_control_autostart:
mov r4,r0
extu.w r0,r0
tst r0,r0
bf telemetry_control_arg_err
mov r5,r0
shlr16 r0
tst r0,r0
bf telemetry_control_arg_err
mov r4,r0
shlr16 r0
extu.b r0,r1
mov #0x1,r2
cmp/hi r2,r1
bt telemetry_control_arg_err
mov.l @(telemetry_control_state,pc),r3
mov.b @(0x7,r3),r0
and 0xCF,r0
tst r1,r1
bt telemetry_control_autostart_store
or 0x10,r0
telemetry_control_autostart_store:
mov.b r0,@(0x7,r3)
mov #0x0,r0
bra telemetry_control_record_status
nop

telemetry_control_watch_clear:
bsr telemetry_control_args_zero
nop
tst r0,r0
bt telemetry_control_arg_err
mov.l @(telemetry_control_watch_ram,pc),r3
mov #0x0,r0
mov.b r0,@r3
mov.b r0,@(0x2,r3)
mov.b r0,@(0x6,r3)
mov.l r0,@(0xC,r3)
bra telemetry_control_record_status
nop

telemetry_control_args_zero:
mov r4,r0
shll8 r0
tst r0,r0
bf telemetry_control_args_nz
mov r5,r0
shlr16 r0
tst r0,r0
bf telemetry_control_args_nz
mov #0x1,r0
rts
nop
telemetry_control_args_nz:
mov #0x0,r0
rts
nop

telemetry_control_arg_err:
mov #0x3,r0

// Record r0 (0=OK, 1..5=ERR) into cmd_status (0xFFFF5EB1); on error clear
// staging and bump high-nibble reject counter.
telemetry_control_record_status:
mov.l @(telemetry_control_watch_ram,pc),r3
tst r0,r0
bt telemetry_control_status_ok
mov r0,r2
mov #0x0,r0
mov.b r0,@(0x6,r3)
mov.l r0,@(0xC,r3)
mov.b @(0x1,r3),r0
and 0xF0,r0
add 0x10,r0
or r2,r0
mov.b r0,@(0x1,r3)
bra telemetry_control_poll_return
nop

telemetry_control_status_ok:
mov.b @(0x1,r3),r0
and 0xF0,r0
mov.b r0,@(0x1,r3)
bra telemetry_control_poll_return
nop

.align 4
telemetry_control_rxpr1_poll:
.long CAN_CTRL_RXPR
telemetry_control_rfpr1_poll:
.long CAN_CTRL_RFPR
telemetry_control_umsr1_poll:
.long CAN_CTRL_UMSR
telemetry_control_mailbox31_poll:
.long CAN_CTRL_MAILBOX
telemetry_control_state:
.long CAN_STATE_RAM
telemetry_control_watch_ram:
.long CAN_WATCH_RAM
telemetry_control_config_poll:
.long CAN_CONFIG_ADDR
telemetry_control_config_valid_poll:
.long CAN_CONFIG_VALID_ORG
telemetry_control_crc_entry:
.long CAN_CRC16_ORG
telemetry_control_dispatch_entry:
.long CAN_CONTROL_DISPATCH_ORG
telemetry_control_ecu_entry:
.long CAN_ECU_CONTROL_ORG
telemetry_control_mailbox31_mask_poll:
.word CAN_CTRL_MAILBOX_MASK
