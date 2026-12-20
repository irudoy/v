// Extended ECU Control 0x6FF command handler for exact JK08A.
//
// Dispatched from telemetry_control_poll (0x000D4E80) after CRC-16/CCITT-FALSE
// verification for opcodes 0x40..0x42 (0x20..0x2F is owned by Live Tuning):
//   0x40 MAP_SELECT:       40 <slot:0..4> <persist:0|1> 00 00 00 <crc16>
//   0x41 LAUNCH_RPM_ADJ:   41 <mode:0|1> <delta_steps:s8> 00 00 00 <crc16>
//   0x42 ROTATIONAL_IDLE:  42 <mode:0|1|2> 00 00 00 00 <crc16>
//
// In:  r4 = bytes 0..3 (big-endian), r5 = bytes 4..7 (bytes 4..5 in high 16 bits)
// Out: r0 = cmd_status code (0=OK, 2=BAD_OPCODE, 3=BAD_ARG, 5=ERR_COMMIT)
//
// Preserves r8..r15 and PR. Clobbers r0..r7, MACL, T.

.org 0x000D5040
telemetry_ecu_control_dispatch:
sts.l pr,@-r15
mov.l r8,@-r15
mov.l r9,@-r15
mov.l r10,@-r15
mov.l r11,@-r15

// Bytes 4..5 (r5[31:16]) must be zero for all 0x40..0x42 commands.
mov r5,r0
shlr16 r0
tst r0,r0
bf ecu_ctrl_arg_err_near

// Dispatch by opcode (r4[31:24]).
mov r4,r0
shlr16 r0
shlr8 r0
extu.b r0,r0
cmp/eq 0x40,r0
bt ecu_ctrl_map_select
cmp/eq 0x41,r0
bt ecu_ctrl_launch_adj
cmp/eq 0x42,r0
bt ecu_ctrl_rot_idle_jump
mov #0x2,r0
bra ecu_ctrl_return_near
nop

ecu_ctrl_arg_err_near:
bra ecu_ctrl_arg_err
nop

ecu_ctrl_rot_idle_jump:
bra ecu_ctrl_rot_idle
nop

ecu_ctrl_return_near:
bra ecu_ctrl_return
nop

// ---------------------------------------------------------------------------
// 0x40 MAP_SELECT: 40 <slot:0..4> <persist:0|1> 00 00 00 <crc16>
// ---------------------------------------------------------------------------
ecu_ctrl_map_select:
mov r4,r0
extu.b r0,r0
tst r0,r0
bf ecu_ctrl_arg_err_near
mov r4,r0
shlr16 r0
extu.b r0,r8
mov #0x4,r1
cmp/hi r1,r8
bt ecu_ctrl_arg_err_near
mov r4,r0
shlr8 r0
extu.b r0,r1
mov #0x1,r2
cmp/hi r2,r1
bt ecu_ctrl_arg_err_near
// Refuse while cruise-free cluster menu is open (0xFFFF600A != 0).
mov.l @(ecu_ctrl_cf_ram,pc),r1
mov.b @(0xA,r1),r0
tst r0,r0
bf ecu_ctrl_commit_err_near
// Atomically commit limiter shadows and publish active_index = r8.
mov r8,r4
mov.l @(ecu_ctrl_limiter_commit,pc),r0
jsr @r0
nop
mov #0x0,r0
bra ecu_ctrl_return_near
nop

ecu_ctrl_commit_err_near:
bra ecu_ctrl_commit_err
nop

// ---------------------------------------------------------------------------
// 0x41 LAUNCH_RPM_ADJ: 41 <mode:0|1> <delta_steps:s8> 00 00 00 <crc16>
// ---------------------------------------------------------------------------
ecu_ctrl_launch_adj:
mov r4,r0
extu.b r0,r0
tst r0,r0
bf ecu_ctrl_arg_err_near
mov r4,r0
shlr16 r0
extu.b r0,r8
mov #0x1,r1
cmp/hi r1,r8
bt ecu_ctrl_arg_err_near
mov r4,r0
shlr8 r0
exts.b r0,r9
tst r8,r8
bt ecu_ctrl_lc_chk_delta
// mode == 1 (RESET): require delta_steps == 0.
tst r9,r9
bf ecu_ctrl_arg_err_near
bra ecu_ctrl_lc_chk_rom
nop
ecu_ctrl_lc_chk_delta:
// mode == 0 (ADD): require delta_steps != 0 and -20 <= delta_steps <= 20.
tst r9,r9
bt ecu_ctrl_arg_err_near
mov #0x14,r1
cmp/gt r1,r9
bt ecu_ctrl_arg_err_near
mov #-0x14,r1
cmp/ge r1,r9
bf ecu_ctrl_arg_err_near

ecu_ctrl_lc_chk_rom:
// Fail-closed UNSUPPORTED (2) if Launch Control LCCF magic is absent in ROM.
mov.l @(ecu_ctrl_lc_cfg,pc),r10
mov.l @r10,r0
mov.l @(ecu_ctrl_lc_magic,pc),r1
cmp/eq r1,r0
bt ecu_ctrl_lc_validate
mov #0x2,r0
bra ecu_ctrl_return_near
nop

ecu_ctrl_lc_validate:
// Validate full LCCF config via lc_validate_config (preserves r8..r15).
mov.l @(ecu_ctrl_lc_validator,pc),r0
jsr @r0
nop
tst 0x1,r0
bt ecu_ctrl_commit_err_near
// Require rpm_step (+0x18) > 0 and launch phase (0xFFFF5D40) == IDLE (0).
mov.w @(0x18,r10),r0
extu.w r0,r0
tst r0,r0
bt ecu_ctrl_commit_err_near
mov.l @(ecu_ctrl_lc_state,pc),r1
mov.b @r1,r0
tst r0,r0
bf ecu_ctrl_commit_err_near
// Require active_index (0xFFFF5D00) in 0..4 and enabled in stationary_enable_mask (+0x05).
mov.l @(ecu_ctrl_sel_ram,pc),r1
mov.b @r1,r0
extu.b r0,r11
mov #0x4,r1
cmp/hi r1,r11
bt ecu_ctrl_commit_err_near
mov.b @(0x5,r10),r0
mov r11,r2
tst r2,r2
bt ecu_ctrl_lc_mask_bit
ecu_ctrl_lc_mask_shift:
shlr r0
dt r2
bf ecu_ctrl_lc_mask_shift
ecu_ctrl_lc_mask_bit:
tst 0x1,r0
bt ecu_ctrl_commit_err_near

// Compute base = u16[LCCF + 0x30 + 12*slot], live_adj = 0xFFFF6120.
mov #0xC,r0
mulu.w r11,r0
sts macl,r0
add 0x30,r0
mov r10,r1
add r0,r1
mov.w @r1,r0
extu.w r0,r5
mov.l @(ecu_ctrl_lc_live_adj,pc),r7
mov.w @(0x1A,r10),r0
extu.w r0,r2
mov.w @(0x1C,r10),r0
extu.w r0,r3

tst r8,r8
bf ecu_ctrl_lc_reset

// mode == 0 (ADD): cur = clamp(base + offset[slot], min, max)
mov r11,r0
shll r0
mov.w @(r0,r7),r1
add r5,r1
cmp/ge r2,r1
bt ecu_ctrl_lc_cur_hi
mov r2,r1
ecu_ctrl_lc_cur_hi:
cmp/gt r3,r1
bf ecu_ctrl_lc_apply_delta
mov r3,r1
ecu_ctrl_lc_apply_delta:
// new_target = clamp(cur + delta_steps * rpm_step, min, max)
mov.w @(0x18,r10),r0
extu.w r0,r6
muls.w r9,r6
sts macl,r0
add r0,r1
cmp/ge r2,r1
bt ecu_ctrl_lc_new_hi
mov r2,r1
ecu_ctrl_lc_new_hi:
cmp/gt r3,r1
bf ecu_ctrl_lc_store
mov r3,r1
ecu_ctrl_lc_store:
mov r1,r6
sub r5,r6
bra ecu_ctrl_lc_write
nop

ecu_ctrl_lc_reset:
// mode == 1 (RESET): offset = 0; lc_validate_config guarantees min <= base <= max.
mov #0x0,r6
mov r5,r1

ecu_ctrl_lc_write:
// Store offset; if stationary and accel released, arm cluster tach display (2s).
mov r11,r0
shll r0
mov.w r6,@(r0,r7)
mov r1,r9
mov.l @(ecu_ctrl_mscf_cfg,pc),r6
mov.l @(ecu_ctrl_cf_ram,pc),r5
mov.l @(ecu_ctrl_cf_validate,pc),r0
jsr @r0
nop
tst r0,r0
bt ecu_ctrl_ok
mov.l @(ecu_ctrl_cf_accel,pc),r0
jsr @r0
nop
bt ecu_ctrl_ok
mov.l @(ecu_ctrl_cf_stat,pc),r0
jsr @r0
nop
bf ecu_ctrl_ok
mov.l @(ecu_ctrl_lc_live_adj,pc),r7
stc sr,r6
mov r6,r0
or 0xF0,r0
ldc r0,sr
mov r9,r0
mov.w r0,@(0xC,r7)
mov.w @(ecu_ctrl_tach_ticks,pc),r0
mov.w r0,@(0xA,r7)
ldc r6,sr
bra ecu_ctrl_ok
nop

// ---------------------------------------------------------------------------
// 0x42 ROTATIONAL_IDLE: 42 <mode:0|1|2> 00 00 00 00 <crc16>
// ---------------------------------------------------------------------------
ecu_ctrl_rot_idle:
mov r4,r0
extu.w r0,r0
tst r0,r0
bf ecu_ctrl_arg_err
mov r4,r0
shlr16 r0
extu.b r0,r1
mov #0x2,r2
cmp/hi r2,r1
bt ecu_ctrl_arg_err
// Fail-closed UNSUPPORTED (2) if RICF magic is absent in ROM at 0x000D8000.
mov.l @(ecu_ctrl_ri_cfg,pc),r2
mov.l @r2,r0
mov.l @(ecu_ctrl_ri_magic,pc),r3
cmp/eq r3,r0
bt ecu_ctrl_ri_enqueue
mov #0x2,r0
bra ecu_ctrl_return
nop
ecu_ctrl_ri_enqueue:
// Write mode + 1 (1=OFF, 2=ON, 3=TOGGLE) to ri_can_cmd (0xFFFF622B).
add 0x1,r1
mov.l @(ecu_ctrl_ri_can_cmd,pc),r2
mov r1,r0
mov.b r0,@r2

ecu_ctrl_ok:
mov #0x0,r0
bra ecu_ctrl_return
nop

ecu_ctrl_arg_err:
mov #0x3,r0
bra ecu_ctrl_return
nop

ecu_ctrl_commit_err:
mov #0x5,r0

ecu_ctrl_return:
mov.l @r15+,r11
mov.l @r15+,r10
mov.l @r15+,r9
mov.l @r15+,r8
lds.l @r15+,pr
rts
nop

.align 4
ecu_ctrl_cf_ram:
.long 0xFFFF6000
ecu_ctrl_limiter_commit:
.long 0x000D3660
ecu_ctrl_lc_cfg:
.long 0x000D6320
ecu_ctrl_lc_magic:
.long 0x4C434346
ecu_ctrl_lc_validator:
.long 0x000D9200
ecu_ctrl_lc_state:
.long 0xFFFF5D40
ecu_ctrl_sel_ram:
.long 0xFFFF5D00
ecu_ctrl_lc_live_adj:
.long 0xFFFF6120
ecu_ctrl_mscf_cfg:
.long 0x000D6800
ecu_ctrl_cf_validate:
.long 0x000D6AE8
ecu_ctrl_cf_accel:
.long 0x000D6D5C
ecu_ctrl_cf_stat:
.long 0x000D6D1C
ecu_ctrl_ri_cfg:
.long 0x000D8000
ecu_ctrl_ri_magic:
.long 0x52494346
ecu_ctrl_ri_can_cmd:
.long 0xFFFF622B
ecu_ctrl_tach_ticks:
.word 0x00C3
