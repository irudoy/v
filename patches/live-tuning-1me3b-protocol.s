// Live Tuning (Dynamic RamTune) wire protocol dispatcher and command handlers
// for exact 1ME3B (SH7059 VQ37VHR, 16 KiB pool, standalone HCAN1).
//
// Entry: lt_control_dispatch at 0x00140A00.
//   In:  r4 = word0 ([opcode, arg0, arg1, arg2])
//        r5 = word1 ([arg3, arg4, crc_hi, crc_lo])
//   Preserves: r8..r14, pr, gbr, r15.
//   Clobbers:  r0..r7, T, macl.
//   Entry SR:  may be SR.I == 15 (from lt_main_wrapper) or SR.I == 0
//              (standalone harness). Every mutating critical section saves
//              entry SR, masks interrupts (SR.I = 15), and restores SR.
//
// Implements all 13 opcodes (0x20..0x2C) with exact parity against
// patches/live_tuning.py (LiveTuningModel(rom="1ME3B")) and patches/live-tuning.md:
//   - Direct scalars 0..6 via 0x00142380 -> 0xFFFF1040 (64 B)
//   - VQ37VHR MSCF limiters:
//       scalar_id 7: rev_limit_fuel_cut_caps (4 B @ 0xFFFF0C10, sub_off in {0, 2}, ptr 0x0013B2EC)
//       scalar_id 8: rev_limit_throttle_cut (2 B @ 0xFFFF0C38, sub_off == 0, ptr 0x0013C5CC, no secondary mirror)
//       scalar_id 9: rev_limit_fuel_cut_curves (32 B @ 0xFFFF0C14, sub_off in {0, 2, ..., 30}, ptr 0x0013D068)
//       0xFF / LT_REVERT_ALL: restores 0..6 and calls limiter_commit(active_slot) @ 0x0013C660 (r4 = slot)

.org 0x00140A00
lt_control_dispatch:
sts.l pr,@-r15
mov.l r8,@-r15
mov.l r9,@-r15
mov.l r10,@-r15
mov.l r11,@-r15
mov.l r12,@-r15
mov.l r13,@-r15
mov.l r14,@-r15

mov r4,r10
mov r5,r11
mov r4,r12
shlr16 r12
shlr8 r12
mov.l @(lt_disp_state,pc),r8
mov.l @(lt_disp_cfg,pc),r9

// 1. Verify request CRC-16/CCITT-FALSE over bytes 0..5 via lt_crc16_ccitt.
mov.l @(lt_disp_crc16,pc),r0
jsr @r0
nop
extu.w r11,r1
cmp/eq r1,r0
bt lt_disp_crc_ok
bra lt_err_crc
nop

// 2. Verify LTCF v1 config magic ("LTCF") and integrity tag ("LT01").
lt_disp_crc_ok:
mov.l @r9,r0
mov.l @(lt_disp_magic,pc),r1
cmp/eq r1,r0
bf lt_disp_cfg_bad
mov.l @(0x14,r9),r0
mov.l @(lt_disp_integrity,pc),r1
cmp/eq r1,r0
bt lt_disp_cfg_ok
lt_disp_cfg_bad:
bra lt_err_unavailable
nop

// 3. Opcode range check (0x20..0x2C) before lock check.
lt_disp_cfg_ok:
mov #0x20,r1
cmp/hs r1,r12
bf lt_disp_bad_op
mov #0x2C,r1
cmp/hi r1,r12
bf lt_disp_op_in_range
lt_disp_bad_op:
bra lt_err_opcode
nop

// Opcodes allowed while locked: 0x20 LT_HELLO, 0x21 LT_UNLOCK, 0x2C LT_READ.
lt_disp_op_in_range:
mov r12,r0
cmp/eq 0x20,r0
bt lt_go_hello
cmp/eq 0x21,r0
bt lt_go_unlock
cmp/eq 0x2C,r0
bt lt_go_read

// All mutating opcodes (0x22..0x2B) require unlocked != 0.
mov.b @r8,r0
tst r0,r0
bt lt_disp_locked

mov r12,r0
cmp/eq 0x22,r0
bt lt_go_revert_all
cmp/eq 0x23,r0
bt lt_go_map_prep
cmp/eq 0x24,r0
bt lt_go_map_commit
cmp/eq 0x25,r0
bt lt_go_unmap
cmp/eq 0x26,r0
bt lt_go_write_small
cmp/eq 0x27,r0
bt lt_go_stream_set
cmp/eq 0x28,r0
bt lt_go_stream_data
cmp/eq 0x29,r0
bt lt_go_stream_commit
cmp/eq 0x2A,r0
bt lt_go_scalar_set
cmp/eq 0x2B,r0
bt lt_go_scalar_revert
bra lt_err_opcode
nop

lt_disp_locked:
bra lt_err_locked
nop

lt_go_hello:
bra lt_op_hello
nop
lt_go_unlock:
bra lt_op_unlock
nop
lt_go_read:
bra lt_op_read
nop
lt_go_revert_all:
bra lt_op_revert_all
nop
lt_go_map_prep:
bra lt_op_map_prep
nop
lt_go_map_commit:
bra lt_op_map_commit
nop
lt_go_unmap:
bra lt_op_unmap
nop
lt_go_write_small:
bra lt_op_write_small
nop
lt_go_stream_set:
bra lt_op_stream_set
nop
lt_go_stream_data:
bra lt_op_stream_data
nop
lt_go_stream_commit:
bra lt_op_stream_commit
nop
lt_go_scalar_set:
bra lt_op_scalar_set
nop
lt_go_scalar_revert:
bra lt_op_scalar_revert
nop

// Shared status reply entries.
lt_err_crc:
mov #0x1,r0
bra lt_reply_err
nop
lt_err_opcode:
mov #0x2,r0
bra lt_reply_err
nop
lt_err_locked:
mov #0x3,r0
bra lt_reply_err
nop
lt_err_arg:
mov #0x4,r0
bra lt_reply_err
nop
lt_err_bounds:
mov #0x5,r0
bra lt_reply_err
nop
lt_err_slot_state:
mov #0x6,r0
bra lt_reply_err
nop
lt_err_seq:
mov #0x7,r0
bra lt_reply_err
nop
lt_err_stream_crc:
mov #0x8,r0
bra lt_reply_err
nop
lt_err_unavailable:
mov #0x9,r0
bra lt_reply_err
nop

lt_reply_ok_zero:
mov #0x0,r0
lt_reply_err:
mov #0x0,r6

// Shared response builder.
// In: r0 = status (0..9), r6 = data32 ([d0, d1, d2, d3]).
lt_reply_build:
mov r0,r13
mov r12,r0
or 0x80,r0
shll16 r0
shll8 r0
mov r13,r1
extu.b r1,r1
shll16 r1
or r1,r0
mov r6,r1
shlr16 r1
or r1,r0
mov r0,r4
mov r6,r5
shll16 r5

mov.l @(lt_disp_crc16,pc),r0
jsr @r0
nop
extu.w r0,r0
or r0,r5

// Atomically publish response, err_count, and overrun tracking under SR.I = 15.
stc sr,r3
mov r3,r0
or 0xF0,r0
ldc r0,sr
mov r8,r2
add 0x14,r2
tst r13,r13
bt lt_reply_chk_overrun
mov.b @(0x5,r2),r0
cmp/eq -0x1,r0
bt lt_reply_chk_overrun
add 0x1,r0
mov.b r0,@(0x5,r2)
lt_reply_chk_overrun:
mov.b @(0x1,r2),r0
tst r0,r0
bt lt_reply_store
mov #0x1,r0
mov.b r0,@(0x4,r2)
mov.b @(0x6,r2),r0
cmp/eq -0x1,r0
bt lt_reply_store
add 0x1,r0
mov.b r0,@(0x6,r2)
lt_reply_store:
mov.l r4,@(0x1C,r8)
mov.l r5,@(0x20,r8)
mov #0x1,r0
mov.b r0,@(0x1,r2)
ldc r3,sr

mov.l @r15+,r14
mov.l @r15+,r13
mov.l @r15+,r12
mov.l @r15+,r11
mov.l @r15+,r10
mov.l @r15+,r9
mov.l @r15+,r8
lds.l @r15+,pr
rts
nop

.align 4
lt_disp_state:
.long 0xFFFF1000
lt_disp_cfg:
.long 0x00142300
lt_disp_crc16:
.long 0x00140960
lt_disp_magic:
.long 0x4C544346
lt_disp_integrity:
.long 0x4C543031

// ===========================================================================
// 0x20 LT_HELLO: page[1], 00 00 00 00 (allowed while locked)
// ===========================================================================
lt_op_hello:
bsr lt_args_1_4_zero
nop
tst r0,r0
bt lt_hello_arg_err
mov r10,r0
shlr16 r0
extu.b r0,r0
tst r0,r0
bt lt_hello_page0
cmp/eq 0x1,r0
bt lt_hello_page1
cmp/eq 0x2,r0
bt lt_hello_page2
lt_hello_arg_err:
bra lt_err_arg
nop

lt_hello_page0:
mov.b @(0x4,r9),r0
extu.b r0,r6
shll16 r6
shll8 r6
mov.w @(0x8,r9),r0
extu.w r0,r1
shll8 r1
or r1,r6
mov.b @(0x2,r8),r0
and 0x1F,r0
mov r0,r1
mov.b @r8,r0
tst r0,r0
bf lt_hello_p0_stream
mov #0x1,r0
shll2 r0
shll2 r0
shll2 r0
shll r0
or r0,r1
lt_hello_p0_stream:
mov.b @(0x6,r8),r0
tst r0,r0
bt lt_hello_p0_overrun
mov #0x40,r0
or r0,r1
lt_hello_p0_overrun:
mov r8,r2
add 0x18,r2
mov.b @r2,r0
tst r0,r0
bt lt_hello_p0_done
mov #0x20,r0
or r0,r1
lt_hello_p0_done:
or r1,r6
mov #0x0,r0
bra lt_reply_build
nop

lt_hello_page1:
mov.l @(0xC,r9),r6
mov #0x0,r0
bra lt_reply_build
nop

lt_hello_page2:
mov.b @(0x5,r9),r0
extu.b r0,r6
shll16 r6
shll8 r6
mov.b @(0x6,r9),r0
extu.b r0,r1
shll16 r1
or r1,r6
mov.w @(0xA,r9),r0
extu.w r0,r1
or r1,r6
mov #0x0,r0
bra lt_reply_build
nop

// ===========================================================================
// 0x21 LT_UNLOCK: key[4], mode[1] (allowed while locked)
// ===========================================================================
lt_op_unlock:
mov #0x0,r0
mov.b r0,@(0x3,r8)
mov.b r0,@(0x6,r8)

// key = ((r10 & 0x00FFFFFF) << 8) | ((r11 >> 24) & 0xFF)
mov r10,r1
shll8 r1
mov r11,r2
shlr16 r2
shlr8 r2
or r2,r1

// mode = (r11 >> 16) & 0xFF
mov r11,r2
shlr16 r2
extu.b r2,r2

// Validate mode (0 or 1) before key, matching LiveTuningModel._handle_unlock.
mov #0x1,r3
cmp/hi r3,r2
bf lt_unlock_mode_ok
mov #0x0,r0
mov.b r0,@r8
bra lt_err_arg
nop

lt_unlock_mode_ok:
mov.l @(0x10,r9),r3
cmp/eq r3,r1
bt lt_unlock_key_ok
mov #0x0,r0
mov.b r0,@r8
bra lt_err_locked
nop

lt_unlock_key_ok:
tst r2,r2
bt lt_unlock_enable
mov #0x0,r0
mov.b r0,@r8
bra lt_reply_ok_zero
nop
lt_unlock_enable:
mov #0x1,r0
mov.b r0,@r8
bra lt_reply_ok_zero
nop

// ===========================================================================
// 0x22 LT_REVERT_ALL: 00 00 00 00 00 (requires unlock)
// ===========================================================================
lt_op_revert_all:
mov r10,r0
shll8 r0
tst r0,r0
bf lt_rev_arg_err
mov r11,r0
shlr16 r0
tst r0,r0
bt lt_rev_args_ok
lt_rev_arg_err:
bra lt_err_arg
nop

lt_rev_args_ok:
stc sr,r13
mov r13,r0
or 0xF0,r0
ldc r0,sr

mov #0x0,r0
mov.b r0,@(0x1,r8)
mov.b r0,@(0x2,r8)
mov.b r0,@(0x3,r8)
mov.b r0,@(0x6,r8)
mov.b r0,@r8

// Zero redirect_table (128 B) + redirect_meta (64 B) = 48 longs.
mov.l @(lt_g1_redir_tbl,pc),r1
mov #0x30,r2
lt_rev_zero_loop:
mov.l r0,@r1
add 0x4,r1
dt r2
bf lt_rev_zero_loop

bsr lt_restore_all_direct_scalars
nop

mov.w @(0xA,r9),r0
tst 0x1,r0
bt lt_rev_done
mov.l @(lt_g1_active_slot,pc),r1
mov.b @r1,r0
extu.b r0,r4
mov.l @(lt_g1_limiter_commit,pc),r0
jsr @r0
nop

lt_rev_done:
ldc r13,sr
bra lt_reply_ok_zero
nop

// ===========================================================================
// 0x2C LT_READ: region[1], off[2], len[1], seq[1] (allowed while locked)
// ===========================================================================
lt_op_read:
mov r11,r5
shlr16 r5
shlr8 r5
tst r5,r5
bt lt_read_arg_err
mov #0x4,r1
cmp/hi r1,r5
bt lt_read_arg_err

mov r10,r0
shlr16 r0
extu.b r0,r0
tst r0,r0
bt lt_read_reg0
cmp/eq 0x1,r0
bt lt_read_reg1
cmp/eq 0x2,r0
bt lt_read_reg2
cmp/eq 0x3,r0
bt lt_read_reg3
lt_read_arg_err:
bra lt_err_arg
nop

lt_read_reg0:
mov.l @(lt_g1_pool_base,pc),r1
mov.w @(0x8,r9),r0
extu.w r0,r2
bra lt_read_bounds
nop

lt_read_reg1:
mov.l @(lt_g1_scalar_shadow,pc),r1
mov #0x40,r2
bra lt_read_bounds
nop

lt_read_reg2:
mov.w @(0xA,r9),r0
tst 0x1,r0
bf lt_read_reg2_ok
bra lt_err_unavailable
nop
lt_read_reg2_ok:
mov.l @(lt_g1_ms_shadow,pc),r1
mov #0x2C,r2
bra lt_read_bounds
nop

lt_read_reg3:
mov.l @(lt_g1_redir_tbl,pc),r1
mov #0x60,r2
shll r2

lt_read_bounds:
extu.w r10,r4
mov r4,r0
add r5,r0
cmp/hi r2,r0
bf lt_read_copy
bra lt_err_bounds
nop

lt_read_copy:
add r4,r1
stc sr,r7
mov r7,r0
or 0xF0,r0
ldc r0,sr
mov #0x0,r6
mov r5,r3
lt_read_byte_loop:
mov.b @r1+,r0
extu.b r0,r0
shll8 r6
or r0,r6
dt r3
bf lt_read_byte_loop
ldc r7,sr

mov #0x4,r3
sub r5,r3
tst r3,r3
bt lt_read_done
lt_read_pad_loop:
shll8 r6
dt r3
bf lt_read_pad_loop
lt_read_done:
mov #0x0,r0
bra lt_reply_build
nop

.align 4
lt_g1_redir_tbl:
.long 0xFFFF1080
lt_g1_pool_base:
.long 0xFFFF1180
lt_g1_scalar_shadow:
.long 0xFFFF1040
lt_g1_ms_shadow:
.long 0xFFFF0C10
lt_g1_active_slot:
.long 0xFFFF0C00
lt_g1_limiter_commit:
.long 0x0013C660

// ===========================================================================
// 0x23 LT_MAP_PREP: slot[1], rom_addr[3], flags[1] (requires unlock)
// ===========================================================================
lt_op_map_prep:
mov #0x0,r0
mov.b r0,@(0x6,r8)
mov.b r0,@(0x3,r8)

mov r10,r4
shlr16 r4
extu.b r4,r4

extu.w r10,r5
shll8 r5
mov r11,r0
shlr16 r0
shlr8 r0
or r0,r5

mov r11,r6
shlr16 r6
extu.b r6,r6

// slot < max_slots
mov.b @(0x5,r9),r0
extu.b r0,r1
cmp/hs r1,r4
bf lt_mp_slot_in_bounds
bra lt_err_bounds
nop

lt_mp_slot_in_bounds:
// (flags & ~0x07) == 0
mov r6,r0
and 0xF8,r0
tst r0,r0
bf lt_mp_arg_err
// (flags & 0x06) != 0x06
mov r6,r0
and 0x06,r0
cmp/eq 0x06,r0
bt lt_mp_arg_err
// rom_addr != 0
tst r5,r5
bf lt_mp_chk_slot
lt_mp_arg_err:
bra lt_err_arg
nop

// Check redirect_table[slot].rom_addr == 0
lt_mp_chk_slot:
mov.l @(lt_g2_redir_tbl,pc),r2
mov r4,r0
shll2 r0
shll r0
mov.l @(r0,r2),r0
tst r0,r0
bf lt_mp_state_err

// Check rom_addr not already present in any active slot (0..max_slots-1).
mov r1,r3
tst r3,r3
bt lt_mp_stage
lt_mp_dup_loop:
mov.l @r2,r0
cmp/eq r5,r0
bt lt_mp_state_err
add 0x8,r2
dt r3
bf lt_mp_dup_loop
bra lt_mp_stage
nop

lt_mp_state_err:
bra lt_err_slot_state
nop

lt_mp_stage:
mov r4,r0
mov.b r0,@(0x4,r8)
mov r6,r0
mov.b r0,@(0x5,r8)
mov.l r5,@(0x8,r8)
mov #0x1,r0
mov.b r0,@(0x3,r8)
bra lt_reply_ok_zero
nop

// ===========================================================================
// 0x24 LT_MAP_COMMIT: slot[1], pool_off[2], len[2] (requires unlock)
// ===========================================================================
lt_op_map_commit:
mov #0x0,r0
mov.b r0,@(0x6,r8)

// Snapshot and clear prep state unconditionally.
mov.b @(0x3,r8),r0
extu.b r0,r1
mov.b @(0x4,r8),r0
extu.b r0,r2
mov.b @(0x5,r8),r0
extu.b r0,r6
mov.l @(0x8,r8),r7
mov #0x0,r0
mov.b r0,@(0x3,r8)

// Extract slot -> r13, pool_off -> r4, length -> r5.
mov r10,r13
shlr16 r13
extu.b r13,r13
extu.w r10,r4
mov r11,r5
shlr16 r5

// prep_valid != 0 && prep_slot == slot
tst r1,r1
bt lt_mc_state_err
cmp/eq r2,r13
bf lt_mc_state_err

// slot < max_slots
mov.b @(0x5,r9),r0
extu.b r0,r1
cmp/hs r1,r13
bt lt_mc_bounds_err

// redirect_table[slot].rom_addr == 0
mov.l @(lt_g2_redir_tbl,pc),r2
mov r13,r0
shll2 r0
shll r0
mov.l @(r0,r2),r0
tst r0,r0
bf lt_mc_state_err

// 1 <= length <= 1024
tst r5,r5
bt lt_mc_bounds_err
mov #0x4,r1
shll8 r1
cmp/hi r1,r5
bt lt_mc_bounds_err

// (pool_off & 3) == 0
mov r4,r0
tst 0x3,r0
bf lt_mc_arg_err

// pool_off + length <= pool_size
mov.w @(0x8,r9),r0
extu.w r0,r1
mov r4,r2
add r5,r2
cmp/hi r1,r2
bt lt_mc_bounds_err

// Axis length constraints
mov r6,r0
tst 0x2,r0
bt lt_mc_chk_u16
mov #0x2,r1
cmp/hs r1,r5
bf lt_mc_arg_err
lt_mc_chk_u16:
mov r6,r0
tst 0x4,r0
bt lt_mc_chk_win
mov #0x4,r1
cmp/hs r1,r5
bf lt_mc_arg_err
mov r5,r0
tst 0x1,r0
bf lt_mc_arg_err
bra lt_mc_chk_win
nop

lt_mc_state_err:
bra lt_err_slot_state
nop
lt_mc_bounds_err:
bra lt_err_bounds
nop
lt_mc_arg_err:
bra lt_err_arg
nop

// Check [rom_addr (r7), rom_addr + len (r7 + r5)) lies inside a single window.
lt_mc_chk_win:
mov.b @(0x7,r9),r0
extu.b r0,r3
tst r3,r3
bt lt_mc_bounds_err
mov r9,r2
add 0x20,r2
mov r7,r14
add r5,r14
lt_mc_win_loop:
mov.l @r2+,r0
mov.l @r2+,r1
cmp/hs r0,r7
bf lt_mc_win_next
cmp/hi r1,r14
bf lt_mc_win_ok
lt_mc_win_next:
dt r3
bf lt_mc_win_loop
bra lt_err_bounds
nop

// Check [pool_off, pool_off + len) does not overlap any active slot.
// Preserve r6 (flags) and r7 (rom_addr) on stack across helper calls.
lt_mc_win_ok:
mov.l r6,@-r15
mov.l r7,@-r15
bsr lt_check_overlap
nop
mov.l @r15+,r7
mov.l @r15+,r6
tst r0,r0
bt lt_mc_no_overlap
bra lt_err_bounds
nop

lt_mc_no_overlap:
mov.l @(lt_g2_pool_base,pc),r14
add r4,r14

mov r6,r0
tst 0x1,r0
bt lt_mc_no_copy
// copy_flash == 1: copy len (r5) bytes from rom_addr (r7) to pool + pool_off (r14).
mov.l r6,@-r15
mov.l r7,@-r15
mov.l r5,@-r15
mov.l r4,@-r15
mov r14,r4
mov r5,r6
mov r7,r5
bsr lt_memcpy
nop
mov.l @r15+,r4
mov.l @r15+,r5
mov.l @r15+,r7
mov.l @r15+,r6
bra lt_mc_publish
nop

lt_mc_no_copy:
mov r6,r0
tst 0x6,r0
bt lt_mc_publish
// Validate unsigned non-decreasing order over pool[pool_off..pool_off+len].
mov.l r6,@-r15
mov.l r7,@-r15
mov.l r5,@-r15
mov.l r4,@-r15
mov r14,r4
bsr lt_check_mono
nop
mov.l @r15+,r4
mov.l @r15+,r5
mov.l @r15+,r7
mov.l @r15+,r6
tst r0,r0
bf lt_mc_publish
bra lt_err_arg
nop

// Atomically publish redirect_table[slot], redirect_meta[slot], active_count, scan_limit.
lt_mc_publish:
stc sr,r3
mov r3,r0
or 0xF0,r0
ldc r0,sr

mov.l @(lt_g2_redir_tbl,pc),r1
mov r13,r0
shll2 r0
shll r0
add r0,r1
mov.l r7,@r1
mov.l r14,@(0x4,r1)

mov.l @(lt_g2_redir_meta,pc),r2
mov r13,r0
shll2 r0
add r0,r2
mov.b @(0x3,r2),r0
extu.b r0,r1
add 0x1,r1
mov r5,r0
mov.w r0,@r2
mov r6,r0
mov.b r0,@(0x2,r2)
mov r1,r0
mov.b r0,@(0x3,r2)

mov.b @(0x2,r8),r0
add 0x1,r0
mov.b r0,@(0x2,r8)

mov r13,r1
add 0x1,r1
mov.b @(0x1,r8),r0
extu.b r0,r0
cmp/hi r0,r1
bf lt_mc_pub_done
mov r1,r0
mov.b r0,@(0x1,r8)

lt_mc_pub_done:
ldc r3,sr
bra lt_reply_ok_zero
nop

// ===========================================================================
// 0x25 LT_UNMAP: slot[1], 00 00 00 00 (requires unlock)
// ===========================================================================
lt_op_unmap:
mov #0x0,r0
mov.b r0,@(0x6,r8)

bsr lt_args_1_4_zero
nop
tst r0,r0
bf lt_unmap_args_ok
bra lt_err_arg
nop

lt_unmap_args_ok:
mov r10,r4
shlr16 r4
extu.b r4,r4
mov.b @(0x5,r9),r0
extu.b r0,r5
cmp/hs r5,r4
bf lt_unmap_slot_ok
bra lt_err_bounds
nop

lt_unmap_slot_ok:
mov.l @(lt_g2_redir_tbl,pc),r1
mov r4,r0
shll2 r0
shll r0
add r0,r1
mov.l @r1,r0
tst r0,r0
bf lt_unmap_active
bra lt_err_slot_state
nop

lt_unmap_active:
stc sr,r3
mov r3,r0
or 0xF0,r0
ldc r0,sr

mov #0x0,r0
mov.l r0,@r1
mov.l r0,@(0x4,r1)

// Clear redirect_meta[slot] bytes +0..+2 while preserving gen at +3.
mov.l @(lt_g2_redir_meta,pc),r2
mov r4,r6
shll2 r6
add r6,r2
mov.w r0,@r2
mov.b r0,@(0x2,r2)

mov.b @(0x2,r8),r0
add -0x1,r0
mov.b r0,@(0x2,r8)

// Recompute scan_limit = max_active_slot + 1 (0 if none).
mov.l @(lt_g2_redir_tbl,pc),r1
mov #0x0,r6
mov #0x0,r2
tst r5,r5
bt lt_unmap_scan_store
lt_unmap_scan_loop:
mov.l @r1,r0
tst r0,r0
bt lt_unmap_scan_next
mov r2,r6
add 0x1,r6
lt_unmap_scan_next:
add 0x8,r1
add 0x1,r2
cmp/eq r5,r2
bf lt_unmap_scan_loop
lt_unmap_scan_store:
mov r6,r0
mov.b r0,@(0x1,r8)

ldc r3,sr
bra lt_reply_ok_zero
nop

.align 4
lt_g2_redir_tbl:
.long 0xFFFF1080
lt_g2_redir_meta:
.long 0xFFFF1100
lt_g2_pool_base:
.long 0xFFFF1180

// ===========================================================================
// 0x26 LT_WRITE_SMALL: hdr[2] (off:15|w2:1), seq[1], val0[1], val1[1]
// ===========================================================================
lt_op_write_small:
mov #0x0,r0
mov.b r0,@(0x6,r8)

mov r10,r4
shlr8 r4
extu.w r4,r4
mov r4,r0
and 0x1,r0
mov r0,r7
shlr r4
mov #0x1,r5
add r7,r5

extu.b r10,r13
mov r11,r6
shlr16 r6
mov r6,r1
shlr8 r1
extu.b r6,r2

// When w2 == 0, val1 (r2) must be 0.
tst r7,r7
bf lt_ws_chk_align
tst r2,r2
bf lt_ws_arg_err
bra lt_ws_chk_bounds
nop

// When w2 == 1, pool_off (r4) must be even.
lt_ws_chk_align:
mov r4,r0
tst 0x1,r0
bf lt_ws_arg_err

lt_ws_chk_bounds:
mov.w @(0x8,r9),r0
extu.w r0,r3
mov r4,r0
add r5,r0
cmp/hi r3,r0
bf lt_ws_chk_axis
bra lt_err_bounds
nop

// Reject if [pool_off, pool_off + width) intersects any active axis-flagged slot.
lt_ws_chk_axis:
mov.b @(0x5,r9),r0
extu.b r0,r3
tst r3,r3
bt lt_ws_write
mov.l r1,@-r15
mov.l r2,@-r15
mov.l @(lt_g3_redir_tbl,pc),r1
mov.l @(lt_g3_redir_meta,pc),r2
mov r4,r14
add r5,r14
lt_ws_axis_loop:
mov.l @r1,r0
tst r0,r0
bt lt_ws_axis_next
mov.b @(0x2,r2),r0
tst 0x6,r0
bt lt_ws_axis_next
mov.l @(0x4,r1),r6
mov.l @(lt_g3_pool_base,pc),r0
sub r0,r6
cmp/hi r6,r14
bf lt_ws_axis_next
mov.w @r2,r0
extu.w r0,r0
add r0,r6
cmp/hi r4,r6
bt lt_ws_axis_hit
lt_ws_axis_next:
add 0x8,r1
add 0x4,r2
dt r3
bf lt_ws_axis_loop
mov.l @r15+,r2
mov.l @r15+,r1
bra lt_ws_write
nop

lt_ws_axis_hit:
mov.l @r15+,r2
mov.l @r15+,r1
lt_ws_arg_err:
bra lt_err_arg
nop

lt_ws_write:
mov.l @(lt_g3_pool_base,pc),r3
add r4,r3
stc sr,r14
mov r14,r0
or 0xF0,r0
ldc r0,sr
tst r7,r7
bf lt_ws_write_u16
mov.b r1,@r3
bra lt_ws_write_done
nop
lt_ws_write_u16:
mov r1,r0
shll8 r0
or r2,r0
mov.w r0,@r3
lt_ws_write_done:
ldc r14,sr

mov r13,r6
shll16 r6
shll8 r6
mov #0x0,r0
bra lt_reply_build
nop

// ===========================================================================
// 0x27 LT_STREAM_SET: pool_off[2], len[2], mode[1] (requires unlock)
// ===========================================================================
lt_op_stream_set:
mov #0x0,r0
mov.b r0,@(0x6,r8)

// pool_off -> r4, length -> r5, mode -> r6.
mov r10,r4
shlr8 r4
extu.w r4,r4

extu.b r10,r5
shll8 r5
mov r11,r0
shlr16 r0
shlr8 r0
or r0,r5

mov r11,r6
shlr16 r6
extu.b r6,r6

tst r6,r6
bt lt_ss_mode0
mov #0x1,r0
cmp/eq r0,r6
bt lt_ss_mode1
lt_ss_arg_err:
bra lt_err_arg
nop

// mode == 0 (staging): 1 <= len <= 64, pool_off + len <= pool_size.
lt_ss_mode0:
tst r5,r5
bt lt_ss_bounds_err
mov #0x40,r1
cmp/hi r1,r5
bt lt_ss_bounds_err
mov.w @(0x8,r9),r0
extu.w r0,r1
mov r4,r2
add r5,r2
cmp/hi r1,r2
bt lt_ss_bounds_err
bra lt_ss_activate
nop

// mode == 1 (inactive pool): 1 <= len <= 1024, (pool_off & 3) == 0,
// pool_off + len <= pool_size, non-overlapping all active slots.
lt_ss_mode1:
tst r5,r5
bt lt_ss_bounds_err
mov #0x4,r1
shll8 r1
cmp/hi r1,r5
bt lt_ss_bounds_err
mov r4,r0
tst 0x3,r0
bf lt_ss_arg_err
mov.w @(0x8,r9),r0
extu.w r0,r1
mov r4,r2
add r5,r2
cmp/hi r1,r2
bt lt_ss_bounds_err
mov.l r6,@-r15
bsr lt_check_overlap
nop
mov.l @r15+,r6
tst r0,r0
bt lt_ss_activate
lt_ss_bounds_err:
bra lt_err_bounds
nop

lt_ss_activate:
mov r6,r0
mov.b r0,@(0x7,r8)
mov r4,r0
mov.w r0,@(0xC,r8)
mov r5,r0
mov.w r0,@(0xE,r8)
mov #0x0,r0
mov.w r0,@(0x10,r8)
mov #-0x1,r0
mov.w r0,@(0x12,r8)
mov r8,r1
add 0x14,r1
mov #0x0,r0
mov.b r0,@r1
mov #0x1,r0
mov.b r0,@(0x6,r8)
bra lt_reply_ok_zero
nop

// ===========================================================================
// 0x28 LT_STREAM_DATA: seq[1], data[4] (requires unlock & active stream)
// ===========================================================================
lt_op_stream_data:
mov.b @(0x6,r8),r0
tst r0,r0
bf lt_sd_active
bra lt_err_slot_state
nop

lt_sd_active:
// Check remaining = stream_len - stream_pos > 0 BEFORE seq check.
mov.w @(0xE,r8),r0
extu.w r0,r1
mov.w @(0x10,r8),r0
extu.w r0,r2
mov r1,r3
sub r2,r3
cmp/pl r3
bt lt_sd_has_rem
bra lt_err_bounds
nop

lt_sd_has_rem:
// seq == stream_seq
mov r10,r13
shlr16 r13
extu.b r13,r13
mov r8,r1
add 0x14,r1
mov.b @r1,r0
extu.b r0,r0
cmp/eq r0,r13
bt lt_sd_seq_ok
bra lt_err_seq
nop

lt_sd_seq_ok:
// count = min(4, remaining) -> r6
mov #0x4,r6
cmp/hi r6,r3
bt lt_sd_count_ok
mov r3,r6
lt_sd_count_ok:

// Pack data[0..3] into r5 = [arg1, arg2, arg3, arg4].
mov r10,r5
shll16 r5
mov r11,r0
shlr16 r0
or r0,r5

// Verify unused tail bytes data[count..3] == 0 before writing or updating CRC.
mov r5,r0
mov r6,r1
lt_sd_tail_chk:
shll8 r0
dt r1
bf lt_sd_tail_chk
tst r0,r0
bt lt_sd_tail_ok
bra lt_err_arg
nop

lt_sd_tail_ok:
// Compute destination address -> r4.
mov.b @(0x7,r8),r0
tst r0,r0
bf lt_sd_dst_pool
mov.l @(lt_g3_staging,pc),r4
add r2,r4
bra lt_sd_write_crc
nop
lt_sd_dst_pool:
mov.l @(lt_g3_pool_base,pc),r4
mov.w @(0xC,r8),r0
extu.w r0,r0
add r0,r4
add r2,r4

// Write count (r6) bytes and update running CRC-16/CCITT-FALSE.
lt_sd_write_crc:
mov.w @(0x12,r8),r0
extu.w r0,r1
shll16 r1
mov.l @(lt_g3_crc_poly,pc),r7
mov r6,r14
lt_sd_byte_loop:
mov r5,r0
shlr16 r0
shlr8 r0
mov.b r0,@r4
add 0x1,r4
shll16 r0
shll8 r0
xor r0,r1
shll8 r5
mov #0x8,r3
lt_sd_bit_loop:
shll r1
bf lt_sd_bit_next
xor r7,r1
lt_sd_bit_next:
dt r3
bf lt_sd_bit_loop
dt r14
bf lt_sd_byte_loop

// Store updated stream_crc16, stream_pos, stream_seq.
shlr16 r1
mov r1,r0
mov.w r0,@(0x12,r8)
add r6,r2
mov r2,r0
mov.w r0,@(0x10,r8)
mov r8,r1
add 0x14,r1
mov r13,r0
add 0x1,r0
mov.b r0,@r1

mov r13,r6
shll16 r6
shll8 r6
mov #0x0,r0
bra lt_reply_build
nop

.align 4
lt_g3_redir_tbl:
.long 0xFFFF1080
lt_g3_redir_meta:
.long 0xFFFF1100
lt_g3_staging:
.long 0xFFFF1140
lt_g3_pool_base:
.long 0xFFFF1180
lt_g3_crc_poly:
.long 0x10210000

// ===========================================================================
// 0x29 LT_STREAM_COMMIT: crc16[2], slot[1], commit_mode[1], 00
// ===========================================================================
lt_op_stream_commit:
mov.b @(0x6,r8),r0
tst r0,r0
bf lt_sc_active
bra lt_err_slot_state
nop

lt_sc_active:
// Snapshot stream state and unconditionally clear stream_active.
mov.b @(0x7,r8),r0
extu.b r0,r14
mov.w @(0xC,r8),r0
extu.w r0,r4
mov.w @(0xE,r8),r0
extu.w r0,r5
mov.w @(0x10,r8),r0
extu.w r0,r2
mov.w @(0x12,r8),r0
extu.w r0,r3
mov #0x0,r0
mov.b r0,@(0x6,r8)

// Extract pad = arg4 = (r11 >> 16) & 0xFF; require pad == 0.
mov r11,r0
shlr16 r0
extu.b r0,r0
tst r0,r0
bf lt_sc_arg_err

// Require stream_pos == stream_len.
cmp/eq r5,r2
bf lt_sc_bounds_err

// Require stream_crc16 == req_crc16 ((r10 >> 8) & 0xFFFF).
mov r10,r0
shlr8 r0
extu.w r0,r0
cmp/eq r0,r3
bt lt_sc_crc_ok
bra lt_err_stream_crc
nop

lt_sc_crc_ok:
// slot -> r13 (arg2 = r10 & 0xFF), commit_mode -> r7 (arg3 = (r11 >> 24) & 0xFF).
extu.b r10,r13
mov r11,r7
shlr16 r7
shlr8 r7

tst r7,r7
bt lt_sc_mode0
mov #0x1,r0
cmp/eq r0,r7
bt lt_sc_mode1_go
mov #0x2,r0
cmp/eq r0,r7
bt lt_sc_mode2_go

lt_sc_arg_err:
bra lt_err_arg
nop
lt_sc_bounds_err:
bra lt_err_bounds
nop
lt_sc_state_err:
bra lt_err_slot_state
nop
lt_sc_mode1_go:
bra lt_sc_mode1
nop
lt_sc_mode2_go:
bra lt_sc_mode2
nop

// commit_mode == 0 (staging -> pool): requires stream_mode == 0.
lt_sc_mode0:
tst r14,r14
bf lt_sc_arg_err

// Check slot == 0xFF (SLOT_NONE).
mov #-0x1,r0
extu.b r0,r0
cmp/eq r0,r13
bf lt_sc_m0_slot
bsr lt_check_overlap
nop
tst r0,r0
bf lt_sc_bounds_err
bra lt_sc_m0_copy
nop

lt_sc_m0_slot:
mov.b @(0x5,r9),r0
extu.b r0,r1
cmp/hs r1,r13
bt lt_sc_bounds_err
mov.l @(lt_g4_redir_tbl,pc),r1
mov r13,r0
shll2 r0
shll r0
add r0,r1
mov.l @r1,r0
tst r0,r0
bt lt_sc_state_err

// s_off = s_ram - pool_base -> r2; s_len -> r3; s_flags -> r6.
mov.l @(0x4,r1),r2
mov.l @(lt_g4_pool_base,pc),r0
sub r0,r2
mov.l @(lt_g4_redir_meta,pc),r1
mov r13,r0
shll2 r0
add r0,r1
mov.w @r1,r0
extu.w r0,r3
mov.b @(0x2,r1),r0
extu.b r0,r6

// Require pool_off >= s_off && (pool_off + len) <= (s_off + s_len).
cmp/hs r2,r4
bf lt_sc_bounds_err
mov r4,r0
add r5,r0
mov r2,r1
add r3,r1
cmp/hi r1,r0
bt lt_sc_bounds_err

// If axis-flagged, require full-axis replacement and unsigned monotonicity.
mov r6,r0
tst 0x6,r0
bt lt_sc_m0_copy
cmp/eq r2,r4
bf lt_sc_arg_err
cmp/eq r3,r5
bf lt_sc_arg_err
mov.l r4,@-r15
mov.l r5,@-r15
mov.l @(lt_g4_staging,pc),r4
bsr lt_check_mono
nop
mov.l @r15+,r5
mov.l @r15+,r4
tst r0,r0
bt lt_sc_arg_err

lt_sc_m0_copy:
stc sr,r13
mov r13,r0
or 0xF0,r0
ldc r0,sr
mov.l @(lt_g4_pool_base,pc),r0
add r0,r4
mov r5,r6
mov.l @(lt_g4_staging,pc),r5
bsr lt_memcpy
nop
ldc r13,sr
bra lt_reply_ok_zero
nop

// commit_mode == 1 (ping-pong): requires stream_mode == 1.
lt_sc_mode1:
mov #0x1,r0
cmp/eq r0,r14
bf lt_sc_m1_arg_err

mov.b @(0x5,r9),r0
extu.b r0,r1
cmp/hs r1,r13
bt lt_sc_m1_bounds_err

mov.l @(lt_g4_redir_tbl,pc),r1
mov r13,r0
shll2 r0
shll r0
add r0,r1
mov.l @r1,r0
tst r0,r0
bt lt_sc_m1_state_err

mov.l @(lt_g4_redir_meta,pc),r2
mov r13,r0
shll2 r0
add r0,r2
mov.w @r2,r0
extu.w r0,r3
cmp/eq r3,r5
bf lt_sc_m1_arg_err

mov.b @(0x2,r2),r0
extu.b r0,r6
tst 0x6,r0
bt lt_sc_m1_swap
mov.l r1,@-r15
mov.l r2,@-r15
mov.l r4,@-r15
mov.l r5,@-r15
mov.l @(lt_g4_pool_base,pc),r0
add r0,r4
bsr lt_check_mono
nop
mov.l @r15+,r5
mov.l @r15+,r4
mov.l @r15+,r2
mov.l @r15+,r1
tst r0,r0
bt lt_sc_m1_arg_err

lt_sc_m1_swap:
mov.l @(lt_g4_pool_base,pc),r0
add r0,r4
stc sr,r3
mov r3,r0
or 0xF0,r0
ldc r0,sr
mov.l r4,@(0x4,r1)
mov.b @(0x3,r2),r0
add 0x1,r0
mov.b r0,@(0x3,r2)
ldc r3,sr
bra lt_reply_ok_zero
nop

lt_sc_m1_arg_err:
bra lt_err_arg
nop
lt_sc_m1_bounds_err:
bra lt_err_bounds
nop
lt_sc_m1_state_err:
bra lt_err_slot_state
nop

// commit_mode == 2 (verify-only): requires stream_mode == 1 && slot == 0xFF.
lt_sc_mode2:
mov #0x1,r0
cmp/eq r0,r14
bf lt_sc_m1_arg_err
mov #-0x1,r0
extu.b r0,r0
cmp/eq r0,r13
bf lt_sc_m1_arg_err
bra lt_reply_ok_zero
nop

.align 4
lt_g4_redir_tbl:
.long 0xFFFF1080
lt_g4_redir_meta:
.long 0xFFFF1100
lt_g4_staging:
.long 0xFFFF1140
lt_g4_pool_base:
.long 0xFFFF1180

// ===========================================================================
// 0x2A LT_SCALAR_SET: scalar_id[1], sub_off[1], val0[1], val1[1], width_seq[1]
// ===========================================================================
lt_op_scalar_set:
// scalar_id -> r4, sub_off -> r5, val0 -> r6, val1 -> r7, width_seq -> r14.
mov r10,r4
shlr16 r4
extu.b r4,r4
mov r10,r5
shlr8 r5
extu.b r5,r5
extu.b r10,r6
mov r11,r7
shlr16 r7
mov r7,r14
shlr8 r7
extu.b r14,r14

// seq = width_seq & 0x7F -> r13; width = 2 if bit7 else 1 -> r3.
mov r14,r0
and 0x7F,r0
mov r0,r13
mov r14,r0
tst 0x80,r0
bf lt_scset_w2
// width == 1: require val1 == 0, value = val0 -> r2.
tst r7,r7
bf lt_scset_arg_err
mov #0x1,r3
mov r6,r2
bra lt_scset_dispatch
nop

lt_scset_w2:
mov #0x2,r3
mov r6,r2
shll8 r2
or r7,r2

lt_scset_dispatch:
mov.b @(0x6,r9),r0
extu.b r0,r1
cmp/hs r1,r4
bt lt_scset_chk_ms

// Direct scalar_id < scalar_count (0..6).
mov.l @(lt_g5_scalar_tbl,pc),r1
mov r4,r0
shll2 r0
shll r0
add r0,r1
mov.l @r1,r0
tst r0,r0
bt lt_scset_arg_err

// width == elem_width
mov.b @(0x6,r1),r0
extu.b r0,r0
cmp/eq r0,r3
bf lt_scset_arg_err

// sub_off + width <= total_bytes
mov.b @(0x5,r1),r0
extu.b r0,r14
mov r5,r0
add r3,r0
cmp/hi r14,r0
bt lt_scset_arg_err

// (sub_off & (width - 1)) == 0
mov r3,r0
add -0x1,r0
and r5,r0
tst r0,r0
bf lt_scset_arg_err

// If reject_zero (flags bit0) set, value (r2) must be non-zero.
mov.b @(0x7,r1),r0
tst 0x1,r0
bt lt_scset_dir_write
tst r2,r2
bt lt_scset_arg_err

lt_scset_dir_write:
mov.b @(0x4,r1),r0
extu.b r0,r0
mov.l @(lt_g5_scalar_shadow,pc),r1
add r0,r1
add r5,r1
stc sr,r14
mov r14,r0
or 0xF0,r0
ldc r0,sr
mov #0x1,r0
cmp/eq r0,r3
bf lt_scset_dir_u16
mov.b r2,@r1
bra lt_scset_dir_done
nop
lt_scset_dir_u16:
mov.w r2,@r1
lt_scset_dir_done:
ldc r14,sr
bra lt_scset_ok
nop

lt_scset_arg_err:
bra lt_err_arg
nop
lt_scset_unavail:
bra lt_err_unavailable
nop

// VQ37VHR MSCF limiters: scalar_id == 7 (caps), 8 (throttle), 9 (curves).
lt_scset_chk_ms:
mov r4,r0
cmp/eq 0x7,r0
bt lt_scset_ms7
cmp/eq 0x8,r0
bt lt_scset_ms8
cmp/eq 0x9,r0
bt lt_scset_ms9
bra lt_err_arg
nop

// scalar_id == 7: rev_limit_fuel_cut_caps (4 B @ 0xFFFF0C10, u16, sub_off in {0, 2}).
lt_scset_ms7:
mov.w @(0xA,r9),r0
tst 0x1,r0
bt lt_scset_unavail
mov #0x2,r0
cmp/eq r0,r3
bf lt_scset_arg_err
mov #0x2,r0
cmp/hi r0,r5
bt lt_scset_arg_err
mov r5,r0
tst 0x1,r0
bf lt_scset_arg_err
mov.l @(lt_g5_ms_caps,pc),r1
add r5,r1
stc sr,r14
mov r14,r0
or 0xF0,r0
ldc r0,sr
mov.w r2,@r1
ldc r14,sr
bra lt_scset_ok
nop

// scalar_id == 8: rev_limit_throttle_cut (2 B @ 0xFFFF0C38, u16, sub_off == 0, no secondary mirror).
lt_scset_ms8:
mov.w @(0xA,r9),r0
tst 0x1,r0
bt lt_scset_unavail
mov #0x2,r0
cmp/eq r0,r3
bf lt_scset_arg_err
tst r5,r5
bf lt_scset_arg_err
mov.l @(lt_g5_thr_shadow,pc),r1
stc sr,r14
mov r14,r0
or 0xF0,r0
ldc r0,sr
mov.w r2,@r1
ldc r14,sr
bra lt_scset_ok
nop

// scalar_id == 9: rev_limit_fuel_cut_curves (32 B @ 0xFFFF0C14, u16, sub_off in {0, 2, ..., 30}).
lt_scset_ms9:
mov.w @(0xA,r9),r0
tst 0x1,r0
bt lt_scset_unavail
mov #0x2,r0
cmp/eq r0,r3
bf lt_scset_arg_err
mov #0x1E,r0
cmp/hi r0,r5
bt lt_scset_arg_err
mov r5,r0
tst 0x1,r0
bf lt_scset_arg_err
mov.l @(lt_g5_ms_curves,pc),r1
add r5,r1
stc sr,r14
mov r14,r0
or 0xF0,r0
ldc r0,sr
mov.w r2,@r1
ldc r14,sr

lt_scset_ok:
mov r13,r6
shll16 r6
shll8 r6
mov #0x0,r0
bra lt_reply_build
nop

// ===========================================================================
// 0x2B LT_SCALAR_REVERT: scalar_id[1], 00 00 00 00 (requires unlock)
// ===========================================================================
lt_op_scalar_revert:
bsr lt_args_1_4_zero
nop
tst r0,r0
bt lt_screv_arg_err

mov r10,r4
shlr16 r4
extu.b r4,r4

mov.b @(0x6,r9),r0
extu.b r0,r1
cmp/hs r1,r4
bt lt_screv_chk_special

// Direct scalar_id < scalar_count (0..6).
mov.l @(lt_g5_scalar_tbl,pc),r2
mov r4,r0
shll2 r0
shll r0
add r0,r2
mov.l @r2,r5
tst r5,r5
bt lt_screv_arg_err
mov.b @(0x4,r2),r0
extu.b r0,r4
mov.l @(lt_g5_scalar_shadow,pc),r1
add r1,r4
mov.b @(0x5,r2),r0
extu.b r0,r6
stc sr,r13
mov r13,r0
or 0xF0,r0
ldc r0,sr
bsr lt_memcpy
nop
ldc r13,sr
bra lt_reply_ok_zero
nop

lt_screv_arg_err:
bra lt_err_arg
nop
lt_screv_unavail:
bra lt_err_unavailable
nop

lt_screv_chk_special:
mov r4,r0
cmp/eq 0x7,r0
bt lt_screv_ms7
cmp/eq 0x8,r0
bt lt_screv_ms8
cmp/eq 0x9,r0
bt lt_screv_ms9
mov #-0x1,r1
extu.b r1,r1
cmp/eq r1,r4
bt lt_screv_all
bra lt_err_arg
nop

// scalar_id == 7: copy 4 B from fuel_caps_pointer_table[clamped_slot] -> 0xFFFF0C10.
lt_screv_ms7:
mov.w @(0xA,r9),r0
tst 0x1,r0
bt lt_screv_unavail
stc sr,r13
mov r13,r0
or 0xF0,r0
ldc r0,sr
mov.l @(lt_g5_active_slot,pc),r1
mov.b @r1,r0
extu.b r0,r0
mov #0x5,r1
cmp/hs r1,r0
bf lt_screv_ms7_slot_ok
mov #0x0,r0
lt_screv_ms7_slot_ok:
shll2 r0
mov.l @(lt_g5_caps_ptrs,pc),r1
mov.l @(r0,r1),r5
mov.l @(lt_g5_ms_caps,pc),r4
mov #0x4,r6
bsr lt_memcpy
nop
ldc r13,sr
bra lt_reply_ok_zero
nop

// scalar_id == 8: copy u16 from throttle_pointer_table[clamped_slot] -> 0xFFFF0C38.
lt_screv_ms8:
mov.w @(0xA,r9),r0
tst 0x1,r0
bt lt_screv_unavail
stc sr,r13
mov r13,r0
or 0xF0,r0
ldc r0,sr
mov.l @(lt_g5_active_slot,pc),r1
mov.b @r1,r0
extu.b r0,r0
mov #0x5,r1
cmp/hs r1,r0
bf lt_screv_ms8_slot_ok
mov #0x0,r0
lt_screv_ms8_slot_ok:
shll2 r0
mov.l @(lt_g5_thr_ptrs,pc),r1
mov.l @(r0,r1),r2
mov.w @r2,r0
mov.l @(lt_g5_thr_shadow,pc),r1
mov.w r0,@r1
ldc r13,sr
bra lt_reply_ok_zero
nop

// scalar_id == 9: copy 32 B from fuel_curves_pointer_table[clamped_slot] -> 0xFFFF0C14.
lt_screv_ms9:
mov.w @(0xA,r9),r0
tst 0x1,r0
bt lt_screv_unavail
stc sr,r13
mov r13,r0
or 0xF0,r0
ldc r0,sr
mov.l @(lt_g5_active_slot,pc),r1
mov.b @r1,r0
extu.b r0,r0
mov #0x5,r1
cmp/hs r1,r0
bf lt_screv_ms9_slot_ok
mov #0x0,r0
lt_screv_ms9_slot_ok:
shll2 r0
mov.l @(lt_g5_curves_ptrs,pc),r1
mov.l @(r0,r1),r5
mov.l @(lt_g5_ms_curves,pc),r4
mov #0x20,r6
bsr lt_memcpy
nop
ldc r13,sr
bra lt_reply_ok_zero
nop

// scalar_id == 0xFF: restore all direct scalars 0..6 and call limiter_commit if MSCF present.
lt_screv_all:
stc sr,r13
mov r13,r0
or 0xF0,r0
ldc r0,sr
bsr lt_restore_all_direct_scalars
nop
mov.w @(0xA,r9),r0
tst 0x1,r0
bt lt_screv_all_done
mov.l @(lt_g5_active_slot,pc),r1
mov.b @r1,r0
extu.b r0,r4
mov.l @(lt_g5_limiter_commit,pc),r0
jsr @r0
nop
lt_screv_all_done:
ldc r13,sr
bra lt_reply_ok_zero
nop

.align 4
lt_g5_scalar_tbl:
.long 0x00142380
lt_g5_scalar_shadow:
.long 0xFFFF1040
lt_g5_ms_caps:
.long 0xFFFF0C10
lt_g5_ms_curves:
.long 0xFFFF0C14
lt_g5_thr_shadow:
.long 0xFFFF0C38
lt_g5_active_slot:
.long 0xFFFF0C00
lt_g5_caps_ptrs:
.long 0x0013B2EC
lt_g5_thr_ptrs:
.long 0x0013C5CC
lt_g5_curves_ptrs:
.long 0x0013D068
lt_g5_limiter_commit:
.long 0x0013C660

// ===========================================================================
// Shared internal helpers (preserve r8..r14, pr)
// ===========================================================================

// Check args[1..4] == 0: extu.w(r10) == 0 && (r11 >> 16) == 0.
// Out: r0 = 1 if all zero, 0 otherwise.
lt_args_1_4_zero:
extu.w r10,r0
tst r0,r0
bf lt_a14_nz
mov r11,r0
shlr16 r0
tst r0,r0
bf lt_a14_nz
mov #0x1,r0
rts
nop
lt_a14_nz:
mov #0x0,r0
rts
nop

// Alignment-safe copy with 32-bit fast path.
// In: r4 = dst, r5 = src, r6 = len. Clobbers r0, r1, r4, r5, r6.
lt_memcpy:
tst r6,r6
bt lt_memcpy_done
mov r4,r0
or r5,r0
tst 0x3,r0
bf lt_memcpy_bytes
mov r6,r1
shlr2 r1
tst r1,r1
bt lt_memcpy_bytes
lt_memcpy_longs:
mov.l @r5+,r0
mov.l r0,@r4
add 0x4,r4
dt r1
bf lt_memcpy_longs
mov r6,r0
and 0x3,r0
mov r0,r6
tst r6,r6
bt lt_memcpy_done
lt_memcpy_bytes:
mov.b @r5+,r0
mov.b r0,@r4
add 0x1,r4
dt r6
bf lt_memcpy_bytes
lt_memcpy_done:
rts
nop

// Check if [r4, r4 + r5) overlaps any active slot in redirect_table/meta.
// Out: r0 = 1 if overlap, 0 otherwise. Preserves r4, r5, r8..r14.
lt_check_overlap:
mov.b @(0x5,r9),r0
extu.b r0,r3
tst r3,r3
bt lt_ov_none
mov.l @(lt_hlp_redir_tbl,pc),r1
mov.l @(lt_hlp_redir_meta,pc),r2
mov r4,r6
add r5,r6
lt_ov_loop:
mov.l @r1,r0
tst r0,r0
bt lt_ov_next
mov.l @(0x4,r1),r7
mov.l @(lt_hlp_pool_base,pc),r0
sub r0,r7
cmp/hi r7,r6
bf lt_ov_next
mov.w @r2,r0
extu.w r0,r0
add r0,r7
cmp/hi r4,r7
bt lt_ov_hit
lt_ov_next:
add 0x8,r1
add 0x4,r2
dt r3
bf lt_ov_loop
lt_ov_none:
mov #0x0,r0
rts
nop
lt_ov_hit:
mov #0x1,r0
rts
nop

// Unsigned non-decreasing axis check over [r4, r4 + r5) per flags in r6.
// Out: r0 = 1 if monotonic (or no axis flag), 0 if invalid. Preserves r6..r14.
lt_check_mono:
mov r6,r0
tst 0x2,r0
bf lt_mono_u8
tst 0x4,r0
bf lt_mono_u16
mov #0x1,r0
rts
nop

lt_mono_u8:
mov #0x2,r0
cmp/hs r0,r5
bf lt_mono_fail
mov.b @r4+,r0
extu.b r0,r1
mov r5,r3
add -0x1,r3
lt_mono_u8_loop:
mov.b @r4+,r0
extu.b r0,r2
cmp/hs r1,r2
bf lt_mono_fail
mov r2,r1
dt r3
bf lt_mono_u8_loop
mov #0x1,r0
rts
nop

lt_mono_u16:
mov #0x4,r0
cmp/hs r0,r5
bf lt_mono_fail
mov r5,r0
tst 0x1,r0
bf lt_mono_fail
mov.w @r4+,r0
extu.w r0,r1
mov r5,r3
shlr r3
add -0x1,r3
lt_mono_u16_loop:
mov.w @r4+,r0
extu.w r0,r2
cmp/hs r1,r2
bf lt_mono_fail
mov r2,r1
dt r3
bf lt_mono_u16_loop
mov #0x1,r0
rts
nop

lt_mono_fail:
mov #0x0,r0
rts
nop

// Restore all direct scalars 0..scalar_count-1 from scalar_table ROM addresses.
// Clobbers r0..r6. Preserves r7..r14, pr.
lt_restore_all_direct_scalars:
mov.b @(0x6,r9),r0
extu.b r0,r1
tst r1,r1
bt lt_rads_done
mov.l @(lt_hlp_scalar_tbl,pc),r2
mov.l @(lt_hlp_scalar_shadow,pc),r3
lt_rads_outer:
mov.l @r2,r5
tst r5,r5
bt lt_rads_next
mov.b @(0x4,r2),r0
extu.b r0,r4
add r3,r4
mov.b @(0x5,r2),r0
extu.b r0,r6
tst r6,r6
bt lt_rads_next
lt_rads_inner:
mov.b @r5+,r0
mov.b r0,@r4
add 0x1,r4
dt r6
bf lt_rads_inner
lt_rads_next:
add 0x8,r2
dt r1
bf lt_rads_outer
lt_rads_done:
rts
nop

.align 4
lt_hlp_redir_tbl:
.long 0xFFFF1080
lt_hlp_redir_meta:
.long 0xFFFF1100
lt_hlp_pool_base:
.long 0xFFFF1180
lt_hlp_scalar_tbl:
.long 0x00142380
lt_hlp_scalar_shadow:
.long 0xFFFF1040
