// Periodic 10.24 ms Rotational Idle engine for exact JK08A.
//
// Implements RICF v1 configuration validation, stationary safety gates,
// RESUME/ACCEL toggle with MSCF v2 menu arbitration, live slot changes,
// PI cut-fraction control, smooth idle-air ramp, P0506/P0507 timer reload,
// and private misfire latch (0x02) acquisition.
//
// Register convention inside ri_engine:
//   r8  = 0xFFFF6200 (RuntimeState base)
//   r9  = 0x000D8000 (RICF v1 configuration base)
//   r10 = current actual_rpm_native (u16[0xFFFF11F4])
//   r11 = packed input flags:
//         bit 0: pn_ok            ((u8[0xFFFF4217] & 0x02) == 0)
//         bit 1: stationary_ok    (cf_validate_cfg_local && cf_stationary_live)
//         bit 2: pedal_pressed    (!cf_valid || cf_accel_pressed)
//         bit 3: brake_pressed    ((u8[0xFFFF2451] & 0x80) != 0)
//         bit 4: resume_held      (u8[0xFFFF2A85] == 0x10)
//         bit 5: ascd_main_on     ((u8[0xFFFF41AE] & 0x80) != 0)
//         bit 6: menu_open        (u8[0xFFFF600A] != 0)
//         bit 7: rl_not_idle      (u8[0xFFFF5D40] != 0)
//         bit 8: p0335_fault      ((u8[0xFFFF24C9] & 0x40) != 0)
//   r12 = slot_from_ms (u8[0xFFFF5D00]; 0..4 valid, 0-based)
//   r13 = toggle_event (0 or 1)
//   r14 = config_valid (0 or 1)

.org 0x000D84E0
ri_engine:
mov.l r8,@-r15
mov.l r9,@-r15
mov.l r10,@-r15
mov.l r11,@-r15
mov.l r12,@-r15
mov.l r13,@-r15
mov.l r14,@-r15
sts.l pr,@-r15
sts.l macl,@-r15

mov.l @(ri_eng_state,pc),r8
mov.l @(ri_eng_config,pc),r9

// Snapshot actual RPM (12.5 RPM/count) -> r10 and state +0x1E.
mov.l @(ri_eng_rpm_word,pc),r1
mov.w @r1,r0
extu.w r0,r10
mov #0x1E,r0
mov.w r10,@(r0,r8)

// Decrement mil_counter (+0x1A) if > 0.
mov #0x1A,r0
mov.w @(r0,r8),r1
extu.w r1,r1
tst r1,r1
bt ri_eng_rearm_dec
add -0x1,r1
mov.w r1,@(r0,r8)

ri_eng_rearm_dec:
// Decrement rearm_counter (+0x16) if > 0.
mov #0x16,r0
mov.w @(r0,r8),r1
extu.w r1,r1
tst r1,r1
bt ri_eng_sample_inputs
add -0x1,r1
mov.w r1,@(r0,r8)

ri_eng_sample_inputs:
bsr ri_sample_inputs
nop

// Validate RICF v1 configuration.
bsr ri_validate_config
nop
mov r0,r14
tst r14,r14
bf ri_eng_cfg_ok

// Invalid configuration: fail closed immediately.
mov #0x0,r0
mov.b r0,@r8
mov.b r0,@(0x4,r8)
mov.b r0,@(0x5,r8)
mov.b r0,@(0x6,r8)
mov.b r0,@(0x7,r8)
mov.b r0,@(0x8,r8)
mov.w r0,@(0xA,r8)
mov #0x1,r0
mov.b r0,@(0x1,r8)
mov #0x0,r1
mov #0x10,r0
mov.l r1,@(r0,r8)
mov #0x14,r0
mov.w r1,@(r0,r8)
mov #0x1D,r0
mov.b r1,@(r0,r8)
// If misfire_owned (+0x02 bit 6), request release (+0x2A = 1).
mov.b @(0x2,r8),r0
tst 0x40,r0
bt ri_eng_cfg_bad_status
mov #0x1,r1
mov #0x2A,r0
mov.b r1,@(r0,r8)
ri_eng_cfg_bad_status:
mov #0x0,r2
mov r11,r0
tst 0x1,r0
bt ri_eng_cb_stat
mov #0x4,r1
or r1,r2
ri_eng_cb_stat:
tst 0x2,r0
bt ri_eng_cb_mis
mov #0x8,r1
or r1,r2
ri_eng_cb_mis:
mov.b @(0x2,r8),r0
tst 0x40,r0
bt ri_eng_cb_store
mov #0x40,r1
or r1,r2
ri_eng_cb_store:
mov r2,r0
mov.b r0,@(0x2,r8)
bra ri_eng_epilogue_jump
nop

ri_eng_epilogue_jump:
bra ri_eng_epilogue
nop

ri_eng_cfg_ok:
// Button toggle evaluation: RESUME/ACCEL held (r11.bit4), menu closed
// (r11.bit6 == 0), ASCD MAIN OFF (r11.bit5 == 0), RL IDLE (r11.bit7 == 0).
mov #0x0,r13
mov r11,r0
tst 0x10,r0
bf ri_eng_btn_held
// Released: clear btn_latched (+0x1C), hold_counter (+0x14), attempt_failed (+0x1D).
mov #0x0,r1
mov #0x1C,r0
mov.b r1,@(r0,r8)
mov #0x14,r0
mov.w r1,@(r0,r8)
mov #0x1D,r0
mov.b r1,@(r0,r8)
bra ri_eng_dispatch
nop

ri_eng_btn_held:
// Require menu_open == 0 && ascd_main_on == 0 && rl_not_idle == 0.
mov r11,r0
tst 0xE0,r0
bf ri_eng_btn_ineligible
mov #0x1C,r0
mov.b @(r0,r8),r1
tst r1,r1
bf ri_eng_dispatch
mov #0x14,r0
mov.w @(r0,r8),r1
extu.w r1,r1
mov #-0x1,r2
extu.w r2,r2
cmp/eq r2,r1
bt ri_eng_btn_cmp
add 0x1,r1
mov.w r1,@(r0,r8)
ri_eng_btn_cmp:
mov.w @(0x8,r9),r0
extu.w r0,r2
cmp/hs r2,r1
bf ri_eng_dispatch
mov #0x1,r1
mov #0x1C,r0
mov.b r1,@(r0,r8)
mov #0x0,r1
mov #0x14,r0
mov.w r1,@(r0,r8)
mov #0x1,r13
bra ri_eng_dispatch
nop

ri_eng_btn_ineligible:
mov #0x0,r1
mov #0x14,r0
mov.w r1,@(r0,r8)

ri_eng_dispatch:
mov.b @r8,r0
cmp/eq 0x0,r0
bt ri_phase_idle
cmp/eq 0x1,r0
bt ri_phase_active_jump
cmp/eq 0x2,r0
bt ri_phase_ramp_out_jump
cmp/eq 0x3,r0
bt ri_phase_cooldown_jump
bra ri_phase_corrupt_jump
nop

ri_phase_active_jump:
bra ri_phase_active
nop
ri_phase_ramp_out_jump:
bra ri_phase_ramp_out
nop
ri_phase_cooldown_jump:
bra ri_phase_cooldown
nop
ri_phase_corrupt_jump:
bra ri_phase_corrupt
nop

// ---------------------------------------------------------------------------
// Phase 0: IDLE
// ---------------------------------------------------------------------------
ri_phase_idle:
mov #0x0,r0
mov.b r0,@(0x4,r8)
mov.b r0,@(0x5,r8)
mov.b r0,@(0x6,r8)
mov.b r0,@(0x7,r8)
mov.b r0,@(0x8,r8)
mov.w r0,@(0xA,r8)
mov #0x0,r1
mov #0x10,r0
mov.l r1,@(r0,r8)
tst r13,r13
bt ri_eng_finish_jump

// Toggle requested while IDLE.
mov #0x16,r0
mov.w @(r0,r8),r1
extu.w r1,r1
tst r1,r1
bt ri_idle_check_gates
mov #0xF,r0
mov.b r0,@(0x1,r8)
mov #0x1,r1
mov #0x1D,r0
mov.b r1,@(r0,r8)
bra ri_eng_finish_jump
nop

ri_idle_check_gates:
mov r12,r4
bsr ri_check_gates
nop
tst r0,r0
bt ri_idle_enter_active
mov.b r0,@(0x1,r8)
mov #0x1,r1
mov #0x1D,r0
mov.b r1,@(r0,r8)
bra ri_eng_finish_jump
nop

ri_idle_enter_active:
mov #0x1,r0
mov.b r0,@r8
mov #0x0,r0
mov.b r0,@(0x1,r8)
mov.b r0,@(0x5,r8)
mov.w r0,@(0xA,r8)
mov r12,r0
mov.b r0,@(0x3,r8)
mov #0x0,r1
mov #0x1D,r0
mov.b r1,@(r0,r8)
mov #0x10,r0
mov.l r1,@(r0,r8)
// rearm_counter (+0x16) = rearm_ticks (+0x0A in RICF)
mov.w @(0xA,r9),r0
mov r0,r1
mov #0x16,r0
mov.w r1,@(r0,r8)
// MIL flash if flags.bit0 set
mov.b @(0x7,r9),r0
tst 0x1,r0
bt ri_idle_no_mil
mov #0x1C,r0
mov.w @(r0,r9),r1
mov #0x1A,r0
mov.w r1,@(r0,r8)
ri_idle_no_mil:
// If mode == ACTIVE (2), acquire private misfire latch 0x02.
mov.b @(0x5,r9),r0
cmp/eq 0x2,r0
bf ri_eng_finish_jump
bsr ri_acquire_misfire_latch
nop
ri_eng_finish_jump:
bra ri_eng_finish
nop

// ---------------------------------------------------------------------------
// Phase 1: ACTIVE
// ---------------------------------------------------------------------------
ri_phase_active:
// Determine target_slot (r4): hold active_slot while menu is open; adopt new
// Map Switching slot once menu closes.
mov.b @(0x3,r8),r0
extu.b r0,r4
mov r11,r0
tst 0x40,r0
bf ri_active_slot_ready
mov r12,r4
ri_active_slot_ready:
// If toggle_event != 0, reason = USER_TOGGLE_OFF (14); else check gates.
tst r13,r13
bf ri_active_user_off
bsr ri_check_gates
nop
tst r0,r0
bt ri_active_run_control
bra ri_active_exit_ramp
nop

ri_active_user_off:
mov #0xE,r0

ri_active_exit_ramp:
// Transition ACTIVE -> RAMP_OUT with immediate cut=0, q=0, ign=0.
mov r0,r4
mov.b r0,@(0x1,r8)
mov #0x2,r0
mov.b r0,@r8
mov #0x0,r0
mov.b r0,@(0x4,r8)
mov.b r0,@(0x5,r8)
mov.b r0,@(0x8,r8)
mov #0x0,r1
mov #0x10,r0
mov.l r1,@(r0,r8)
// rearm_counter (+0x16) = rearm_ticks (+0x0A in RICF)
mov.w @(0xA,r9),r0
mov r0,r1
mov #0x16,r0
mov.w r1,@(r0,r8)
// Request misfire latch release if owned (+0x02 bit 6).
mov.b @(0x2,r8),r0
tst 0x40,r0
bt ri_active_exit_mil
mov #0x1,r1
mov #0x2A,r0
mov.b r1,@(r0,r8)
ri_active_exit_mil:
// MIL flash only on USER_TOGGLE_OFF (14) when mil_enabled.
mov r4,r0
cmp/eq 0xE,r0
bf ri_eng_finish_jump_2
mov.b @(0x7,r9),r0
tst 0x1,r0
bt ri_eng_finish_jump_2
mov #0x1C,r0
mov.w @(r0,r9),r1
mov #0x1A,r0
mov.w r1,@(r0,r8)
ri_eng_finish_jump_2:
bra ri_eng_finish
nop

ri_active_run_control:
// Latch active_slot = r4, load slot record pointer -> r6 = r9 + 36 + 8*slot.
mov r4,r0
mov.b r0,@(0x3,r8)
mov r4,r6
shll2 r6
shll r6
add 0x24,r6
add r9,r6
// target_rpm_native (+0x00 in slot) -> state +0x0C, keep in r4
mov.w @r6,r0
extu.w r0,r4
mov.w r0,@(0xC,r8)
// fixed_ign_cmd (+0x04 in slot) -> state +0x09
mov.b @(0x4,r6),r0
mov.b r0,@(0x9,r8)

// Smoothly ramp ri_air_cmd (+0x0A) toward slot.air_add_native (+0x02 in slot).
mov.w @(0x2,r6),r0
extu.w r0,r2
mov.w @(0xA,r8),r0
extu.w r0,r1
cmp/hi r1,r2
bf ri_air_check_down
// Ramp up by air_ramp_in_step (+0x10 in RICF)
mov #0x10,r0
mov.w @(r0,r9),r3
extu.w r3,r3
add r3,r1
cmp/hi r2,r1
bf ri_air_store_cmd
mov r2,r1
bra ri_air_store_cmd
nop

ri_air_check_down:
cmp/hi r2,r1
bf ri_air_store_cmd
// Ramp down by air_ramp_out_step (+0x12 in RICF)
mov #0x12,r0
mov.w @(r0,r9),r3
extu.w r3,r3
sub r3,r1
cmp/pz r1
bf ri_air_clamp_down
cmp/hi r2,r1
bt ri_air_store_cmd
ri_air_clamp_down:
mov r2,r1

ri_air_store_cmd:
mov r1,r0
mov.w r0,@(0xA,r8)

// Execute PI cut-fraction step (r4 = target_rpm_native, r6 = slot ptr).
bsr ri_pi_step
nop

// Enable actuators iff mode == ACTIVE (2).
mov.b @(0x5,r9),r0
cmp/eq 0x2,r0
bf ri_active_observe
mov #0x1,r0
mov.b r0,@(0x4,r8)
mov.b r0,@(0x8,r8)
mov.b r0,@(0x7,r8)
mov.w @(0xA,r8),r0
extu.w r0,r1
mov #0x1,r0
tst r1,r1
bf ri_active_air_on
mov #0x0,r0
ri_active_air_on:
mov.b r0,@(0x6,r8)
bra ri_eng_finish
nop

ri_active_observe:
mov #0x0,r0
mov.b r0,@(0x4,r8)
mov.b r0,@(0x6,r8)
mov.b r0,@(0x7,r8)
mov.b r0,@(0x8,r8)
bra ri_eng_finish
nop

// ---------------------------------------------------------------------------
// Phase 2: RAMP_OUT
// ---------------------------------------------------------------------------
ri_phase_ramp_out:
mov #0x0,r0
mov.b r0,@(0x4,r8)
mov.b r0,@(0x5,r8)
mov.b r0,@(0x8,r8)
mov #0x0,r1
mov #0x10,r0
mov.l r1,@(r0,r8)

mov.w @(0xA,r8),r0
extu.w r0,r2
mov #0x12,r0
mov.w @(r0,r9),r3
extu.w r3,r3
cmp/hi r3,r2
bf ri_ramp_out_done
sub r3,r2
mov r2,r0
mov.w r0,@(0xA,r8)
mov.b @(0x5,r9),r0
cmp/eq 0x2,r0
bt ri_ramp_out_act
mov #0x0,r0
bra ri_ramp_out_store_flags
nop
ri_ramp_out_act:
mov #0x1,r0
ri_ramp_out_store_flags:
mov.b r0,@(0x6,r8)
mov.b r0,@(0x7,r8)
bra ri_eng_finish
nop

ri_ramp_out_done:
mov #0x0,r0
mov.w r0,@(0xA,r8)
mov.b r0,@(0x6,r8)
mov #0x3,r0
mov.b r0,@r8
mov.b @(0x5,r9),r0
cmp/eq 0x2,r0
bf ri_ramp_out_cd_zero
mov #0x1A,r0
mov.w @(r0,r9),r2
extu.w r2,r2
bra ri_ramp_out_cd_store
nop
ri_ramp_out_cd_zero:
mov #0x0,r2
ri_ramp_out_cd_store:
mov #0x18,r0
mov.w r2,@(r0,r8)
mov #0x0,r0
tst r2,r2
bt ri_ramp_out_trim_off
mov #0x1,r0
ri_ramp_out_trim_off:
mov.b r0,@(0x7,r8)
bra ri_eng_finish
nop

// ---------------------------------------------------------------------------
// Phase 3: COOLDOWN
// ---------------------------------------------------------------------------
ri_phase_cooldown:
mov #0x0,r0
mov.b r0,@(0x4,r8)
mov.b r0,@(0x5,r8)
mov.w r0,@(0xA,r8)
mov.b r0,@(0x6,r8)
mov.b r0,@(0x8,r8)

mov #0x18,r0
mov.w @(r0,r8),r2
extu.w r2,r2
tst r2,r2
bt ri_cd_check_misfire
add -0x1,r2
mov.w r2,@(r0,r8)
mov.b @(0x5,r9),r0
cmp/eq 0x2,r0
bt ri_cd_trim_one
mov #0x0,r0
bra ri_cd_trim_store
nop
ri_cd_trim_one:
mov #0x1,r0
ri_cd_trim_store:
mov.b r0,@(0x7,r8)
bra ri_eng_finish
nop

ri_cd_check_misfire:
mov.b @(0x2,r8),r0
tst 0x40,r0
bf ri_cd_wait_misfire
mov #0x0,r0
mov.b r0,@(0x7,r8)
mov.b r0,@r8
bra ri_eng_finish
nop

ri_cd_wait_misfire:
mov.b @(0x5,r9),r0
cmp/eq 0x2,r0
bt ri_cd_trim_one
mov #0x0,r0
bra ri_cd_trim_store
nop

// ---------------------------------------------------------------------------
// Corrupt phase recovery
// ---------------------------------------------------------------------------
ri_phase_corrupt:
mov #0x0,r0
mov.b r0,@r8
mov.b r0,@(0x4,r8)
mov.b r0,@(0x5,r8)
mov.w r0,@(0xA,r8)
mov.b r0,@(0x6,r8)
mov.b r0,@(0x7,r8)
mov.b r0,@(0x8,r8)
mov.b @(0x2,r8),r0
tst 0x40,r0
bt ri_eng_finish
mov #0x1,r1
mov #0x2A,r0
mov.b r1,@(r0,r8)

// ---------------------------------------------------------------------------
// Epilogue: reload P0506/P0507 timers if suppressing trims, publish flags_status
// ---------------------------------------------------------------------------
ri_eng_finish:
mov.b @(0x7,r8),r0
tst r0,r0
bt ri_eng_build_status
mov.l @(ri_eng_p0507_reload_rom,pc),r1
mov.b @r1,r0
mov.l @(ri_eng_p0507_timer,pc),r2
mov.b r0,@r2
mov.b r0,@(0x1,r2)

ri_eng_build_status:
// Bit 7: CONFIG_VALID (0x80)
mov #-0x80,r2
extu.b r2,r2
// Bit 0: ACTIVE_ACTUATING iff phase == 1 && mode == 2
mov.b @r8,r0
cmp/eq 0x1,r0
bf ri_st_obs
mov.b @(0x5,r9),r0
cmp/eq 0x2,r0
bf ri_st_obs
mov #0x1,r1
or r1,r2
ri_st_obs:
// Bit 1: OBSERVE_ONLY iff mode == 1
mov.b @(0x5,r9),r0
cmp/eq 0x1,r0
bf ri_st_pn
mov #0x2,r1
or r1,r2
ri_st_pn:
mov r11,r0
tst 0x1,r0
bt ri_st_stat
mov #0x4,r1
or r1,r2
ri_st_stat:
tst 0x2,r0
bt ri_st_btn
mov #0x8,r1
or r1,r2
ri_st_btn:
tst 0x10,r0
bt ri_st_fail
mov #0x10,r1
or r1,r2
ri_st_fail:
mov #0x1D,r0
mov.b @(r0,r8),r1
tst r1,r1
bt ri_st_misfire
mov #0x20,r1
or r1,r2
ri_st_misfire:
// Preserve bit 6 (misfire_owned) under I = 15 so ISR clear is never lost.
stc sr,r4
mov r4,r0
or 0xF0,r0
ldc r0,sr
mov.b @(0x2,r8),r0
and 0x40,r0
or r2,r0
mov.b r0,@(0x2,r8)
ldc r4,sr

ri_eng_epilogue:
lds.l @r15+,macl
lds.l @r15+,pr
mov.l @r15+,r14
mov.l @r15+,r13
mov.l @r15+,r12
mov.l @r15+,r11
mov.l @r15+,r10
mov.l @r15+,r9
mov.l @r15+,r8
rts
nop

.align 4
ri_eng_state:
.long 0xFFFF6200
ri_eng_config:
.long 0x000D8000
ri_eng_rpm_word:
.long 0xFFFF11F4
ri_eng_p0507_reload_rom:
.long 0x00008BD4
ri_eng_p0507_timer:
.long 0xFFFF42CC

// ===========================================================================
// Helper 1: ri_sample_inputs -> populates r11 (packed bits) and r12 (slot 0..4)
// ===========================================================================
ri_sample_inputs:
sts.l pr,@-r15
mov #0x0,r11

// bit 0: pn_ok = ((u8[0xFFFF4217] & 0x02) == 0)
mov.l @(ri_in_pn_byte,pc),r1
mov.b @r1,r0
tst 0x2,r0
bf ri_in_brake
mov #0x1,r1
or r1,r11

ri_in_brake:
// bit 3: brake_pressed = ((u8[0xFFFF2451] & 0x80) != 0)
mov.l @(ri_in_brake_byte,pc),r1
mov.b @r1,r0
tst 0x80,r0
bt ri_in_btn
mov #0x8,r1
or r1,r11

ri_in_btn:
// bit 4: resume_held = (u8[0xFFFF2A85] == 0x10)
mov.l @(ri_in_ascd_btn,pc),r1
mov.b @r1,r0
cmp/eq 0x10,r0
bf ri_in_main
mov #0x10,r1
or r1,r11

ri_in_main:
// bit 5: ascd_main_on = ((u8[0xFFFF41AE] & 0x80) != 0)
mov.l @(ri_in_ascd_main,pc),r1
mov.b @r1,r0
tst 0x80,r0
bt ri_in_menu
mov #0x20,r1
or r1,r11

ri_in_menu:
// bit 6: menu_open = (u8[0xFFFF600A] != 0)
mov.l @(ri_in_cf_ram,pc),r5
mov.b @(0xA,r5),r0
tst r0,r0
bt ri_in_rl
mov #0x40,r1
or r1,r11

ri_in_rl:
// bit 7: rl_not_idle = (u8[0xFFFF5D40] != 0)
mov.l @(ri_in_rl_state,pc),r1
mov.b @r1,r0
tst r0,r0
bt ri_in_p0335
mov #-0x80,r1
extu.b r1,r1
or r1,r11

ri_in_p0335:
// bit 8: p0335_fault = ((u8[0xFFFF24C9] & 0x40) != 0)
mov.l @(ri_in_apc_mode,pc),r1
mov.b @r1,r0
tst 0x40,r0
bt ri_in_slot
mov #0x1,r1
shll8 r1
or r1,r11

ri_in_slot:
// r12 = u8[0xFFFF5D00] (0-based active map index: 0..4 valid)
mov.l @(ri_in_ms_slot,pc),r1
mov.b @r1,r0
extu.b r0,r12

// Validate MSCF v2, then evaluate cf_stationary_live and cf_accel_pressed.
// If MSCF v2 is invalid, fail closed: stationary_ok = 0, pedal_pressed = 1.
mov.l @(ri_in_cf_cfg,pc),r6
mov.l @(ri_in_cf_validate,pc),r0
jsr @r0
nop
tst r0,r0
bt ri_in_cf_bad
mov.l @(ri_in_cf_ram,pc),r5
mov.l @(ri_in_cf_cfg,pc),r6
mov.l @(ri_in_cf_stationary,pc),r0
jsr @r0
nop
bf ri_in_check_pedal
mov #0x2,r1
or r1,r11
ri_in_check_pedal:
mov.l @(ri_in_cf_cfg,pc),r6
mov.l @(ri_in_cf_accel,pc),r0
jsr @r0
nop
bf ri_in_done
ri_in_cf_bad:
mov #0x4,r1
or r1,r11

ri_in_done:
lds.l @r15+,pr
rts
nop

.align 4
ri_in_pn_byte:
.long 0xFFFF4217
ri_in_brake_byte:
.long 0xFFFF2451
ri_in_ascd_btn:
.long 0xFFFF2A85
ri_in_ascd_main:
.long 0xFFFF41AE
ri_in_cf_ram:
.long 0xFFFF6000
ri_in_rl_state:
.long 0xFFFF5D40
ri_in_apc_mode:
.long 0xFFFF24C9
ri_in_ms_slot:
.long 0xFFFF5D00
ri_in_cf_cfg:
.long 0x000D6800
ri_in_cf_validate:
.long 0x000D6AE8
ri_in_cf_stationary:
.long 0x000D6D1C
ri_in_cf_accel:
.long 0x000D6D5C

// ===========================================================================
// Helper 2: ri_acquire_misfire_latch -> writes 0x02 if 0xFFFF436F == 0,
// sets STATUS_MISFIRE_OWNED (+0x02 bit 6), clears misfire_release_req (+0x2A)
// ===========================================================================
ri_acquire_misfire_latch:
mov.l @(ri_acq_latch,pc),r3
stc sr,r4
mov r4,r0
or 0xF0,r0
ldc r0,sr
mov.b @r3,r0
tst r0,r0
bf ri_acq_mark
mov #0x2,r0
mov.b r0,@r3
ri_acq_mark:
mov.b @(0x2,r8),r0
or 0x40,r0
mov.b r0,@(0x2,r8)
mov #0x0,r1
mov #0x2A,r0
mov.b r1,@(r0,r8)
ldc r4,sr
rts
nop

.align 4
ri_acq_latch:
.long 0xFFFF436F

// ===========================================================================
// Helper 3: ri_check_gates(r4 = slot_idx) -> r0 = abort_reason (0..13)
// ===========================================================================
ri_check_gates:
// mode == OFF (0)
mov.b @(0x5,r9),r0
tst r0,r0
bt ri_gate_mode_off
// slot_idx in 0..4 and enabled_maps bit set
mov #0x5,r1
cmp/hs r1,r4
bt ri_gate_slot_dis
mov #0x1,r2
mov r4,r1
tst r1,r1
bt ri_gate_mask_ready
ri_gate_mask_loop:
shll r2
dt r1
bf ri_gate_mask_loop
ri_gate_mask_ready:
mov.b @(0x6,r9),r0
extu.b r0,r0
tst r2,r0
bt ri_gate_slot_dis
// ASCD MAIN ON (r11.bit5)
mov r11,r0
tst 0x20,r0
bf ri_gate_main
// RL NOT IDLE (r11.bit7)
tst 0x80,r0
bf ri_gate_rl
// NOT STATIONARY (r11.bit1 == 0)
tst 0x2,r0
bt ri_gate_not_stat
// PEDAL PRESSED (r11.bit2)
tst 0x4,r0
bf ri_gate_pedal
// BRAKE PRESSED (r11.bit3)
tst 0x8,r0
bf ri_gate_brake
// NOT PN (flags.bit1 set && r11.bit0 == 0)
mov.b @(0x7,r9),r0
tst 0x2,r0
bt ri_gate_rpm
mov r11,r0
tst 0x1,r0
bt ri_gate_not_pn

ri_gate_rpm:
// RPM < min_rpm_native (+0x0C)
mov.w @(0xC,r9),r0
extu.w r0,r1
cmp/hs r1,r10
bf ri_gate_rpm_low
// RPM > max_rpm_native (+0x0E)
mov.w @(0xE,r9),r0
extu.w r0,r1
cmp/hi r1,r10
bt ri_gate_rpm_high
// P0335 fault (r11.bit8)
mov r11,r0
shlr8 r0
tst 0x1,r0
bf ri_gate_fault
mov #0x0,r0
rts
nop

ri_gate_mode_off:
mov #0x2,r0
rts
nop
ri_gate_slot_dis:
mov #0x3,r0
rts
nop
ri_gate_main:
mov #0x4,r0
rts
nop
ri_gate_rl:
mov #0x5,r0
rts
nop
ri_gate_not_stat:
mov #0x7,r0
rts
nop
ri_gate_pedal:
mov #0x8,r0
rts
nop
ri_gate_brake:
mov #0x9,r0
rts
nop
ri_gate_not_pn:
mov #0xA,r0
rts
nop
ri_gate_rpm_low:
mov #0xB,r0
rts
nop
ri_gate_rpm_high:
mov #0xC,r0
rts
nop
ri_gate_fault:
mov #0xD,r0
rts
nop

// ===========================================================================
// Helper 4: ri_pi_step(r4 = target_rpm_native, r6 = slot_ptr)
// Updates rpm_error (+0x0E), integrator (+0x10), and ri_q_cmd (+0x05).
// ===========================================================================
ri_pi_step:
// err = r10 - r4 (signed 32-bit, fits in s16 since both are 0..400)
mov r10,r2
sub r4,r2
mov r2,r0
mov.w r0,@(0xE,r8)

// p_term = (err * kp_q8) >> 4  (arithmetic right shift via 4x shar)
mov #0x14,r0
mov.w @(r0,r9),r3
muls.w r2,r3
sts macl,r5
shar r5
shar r5
shar r5
shar r5

// cand_i = clamp(integrator + err * ki_q8, 0, q_max << 8)
mov #0x16,r0
mov.w @(r0,r9),r3
muls.w r2,r3
sts macl,r3
mov #0x10,r0
mov.l @(r0,r8),r1
add r3,r1
// i_max = q_max << 8 (slot +0x05)
mov.b @(0x5,r6),r0
extu.b r0,r7
mov r7,r3
shll8 r3
cmp/pz r1
bt ri_pi_i_nonneg
mov #0x0,r1
ri_pi_i_nonneg:
cmp/gt r3,r1
bf ri_pi_i_clamped
mov r3,r1
ri_pi_i_clamped:

// q_unsat = p_term + (cand_i >> 8)
mov r1,r3
shlr8 r3
add r5,r3
// q_target = clamp(q_unsat, 0, q_max) -> r4
mov r3,r4
cmp/pz r4
bt ri_pi_q_nonneg
mov #0x0,r4
ri_pi_q_nonneg:
cmp/gt r7,r4
bf ri_pi_q_clamped
mov r7,r4
ri_pi_q_clamped:

// Anti-windup: skip integrator store if (q_unsat > q_max && err > 0)
// or (q_unsat < 0 && err < 0).
cmp/gt r7,r3
bf ri_pi_aw_low
cmp/pl r2
bt ri_pi_rate_limit
bra ri_pi_store_i
nop
ri_pi_aw_low:
cmp/pz r3
bt ri_pi_store_i
cmp/pz r2
bf ri_pi_rate_limit
ri_pi_store_i:
mov #0x10,r0
mov.l r1,@(r0,r8)

ri_pi_rate_limit:
// Move ri_q_cmd (+0x05) toward q_target (r4) by at most q_rate_limit (+0x18).
mov.b @(0x5,r8),r0
extu.b r0,r1
mov #0x18,r0
mov.w @(r0,r9),r3
extu.w r3,r3
cmp/gt r1,r4
bf ri_pi_rl_down
add r3,r1
cmp/gt r4,r1
bf ri_pi_rl_cap
mov r4,r1
bra ri_pi_rl_cap
nop

ri_pi_rl_down:
cmp/gt r4,r1
bf ri_pi_rl_cap
sub r3,r1
cmp/gt r1,r4
bf ri_pi_rl_cap
mov r4,r1

ri_pi_rl_cap:
cmp/pz r1
bt ri_pi_cap_hi
mov #0x0,r1
ri_pi_cap_hi:
cmp/gt r7,r1
bf ri_pi_store_q
mov r7,r1
ri_pi_store_q:
mov r1,r0
mov.b r0,@(0x5,r8)
rts
nop

// ===========================================================================
// Helper 5: ri_validate_config -> r0 = 1 iff RICF v1 is completely valid
// ===========================================================================
ri_validate_config:
// Magic == "RICF" (0x52494346)
mov.l @r9,r1
mov.l @(ri_val_magic,pc),r2
cmp/eq r2,r1
bf ri_val_bad_near
// schema_version == 1
mov.b @(0x4,r9),r0
cmp/eq 0x1,r0
bf ri_val_bad_near
// mode in 0..2
mov.b @(0x5,r9),r0
extu.b r0,r1
mov #0x2,r2
cmp/hi r2,r1
bt ri_val_bad_near
// enabled_maps: (x & ~0x1F) == 0
mov.b @(0x6,r9),r0
tst 0xE0,r0
bf ri_val_bad_near
// flags: (x & ~0x03) == 0
mov.b @(0x7,r9),r0
tst 0xFC,r0
bf ri_val_bad_near

// head_sentinel (+0x20) == 0xA55A, reserved_head (+0x22) == 0
mov #0x20,r0
mov.w @(r0,r9),r1
extu.w r1,r1
mov.w @(ri_val_sentinel,pc),r2
extu.w r2,r2
cmp/eq r2,r1
bf ri_val_bad_near
mov #0x22,r0
mov.w @(r0,r9),r1
tst r1,r1
bf ri_val_bad_near

// tail_sentinel (+0x4C) == 0xA55A, reserved_tail (+0x4E) == 0
mov #0x4C,r0
mov.w @(r0,r9),r1
extu.w r1,r1
cmp/eq r2,r1
bf ri_val_bad_near
mov #0x4E,r0
mov.w @(r0,r9),r1
tst r1,r1
bf ri_val_bad_near

// hold_ticks (+0x08): 10..500
mov.w @(0x8,r9),r0
extu.w r0,r1
mov #0xA,r2
cmp/hs r2,r1
bf ri_val_bad_near
mov.w @(ri_val_500,pc),r2
cmp/hi r2,r1
bt ri_val_bad_near

// rearm_ticks (+0x0A): 10..1000
mov.w @(0xA,r9),r0
extu.w r0,r1
mov #0xA,r2
cmp/hs r2,r1
bf ri_val_bad_near
mov.w @(ri_val_1000,pc),r2
cmp/hi r2,r1
bt ri_val_bad_near

// min_rpm_native (+0x0C): 24..160 -> keep in r4
mov.w @(0xC,r9),r0
extu.w r0,r4
mov #0x18,r2
cmp/hs r2,r4
bf ri_val_bad_near
mov.w @(ri_val_160,pc),r2
cmp/hi r2,r4
bt ri_val_bad_near

// max_rpm_native (+0x0E): min_rpm < x <= 400 -> keep in r5
mov.w @(0xE,r9),r0
extu.w r0,r5
cmp/hi r4,r5
bf ri_val_bad_near
mov.w @(ri_val_400,pc),r2
cmp/hi r2,r5
bt ri_val_bad_near
bra ri_val_part2
nop

ri_val_bad_near:
mov #0x0,r0
rts
nop

ri_val_part2:
// air_ramp_in_step (+0x10): 1..100
mov #0x10,r0
mov.w @(r0,r9),r1
extu.w r1,r1
tst r1,r1
bt ri_val_bad
mov #0x64,r2
cmp/hi r2,r1
bt ri_val_bad

// air_ramp_out_step (+0x12): 1..100
mov #0x12,r0
mov.w @(r0,r9),r1
extu.w r1,r1
tst r1,r1
bt ri_val_bad
cmp/hi r2,r1
bt ri_val_bad

// kp_q8 (+0x14): 0..1024
mov #0x14,r0
mov.w @(r0,r9),r1
extu.w r1,r1
mov.w @(ri_val_1024,pc),r2
cmp/hi r2,r1
bt ri_val_bad

// ki_q8 (+0x16): 0..1024
mov #0x16,r0
mov.w @(r0,r9),r1
extu.w r1,r1
cmp/hi r2,r1
bt ri_val_bad

// q_rate_limit (+0x18): 1..255
mov #0x18,r0
mov.w @(r0,r9),r1
extu.w r1,r1
tst r1,r1
bt ri_val_bad
mov #-0x1,r2
extu.b r2,r2
cmp/hi r2,r1
bt ri_val_bad

// cooldown_ticks (+0x1A): 20..1000
mov #0x1A,r0
mov.w @(r0,r9),r1
extu.w r1,r1
mov #0x14,r2
cmp/hs r2,r1
bf ri_val_bad
mov.w @(ri_val_1000_b,pc),r2
cmp/hi r2,r1
bt ri_val_bad

// mil_flash_ticks (+0x1C): 0..200
mov #0x1C,r0
mov.w @(r0,r9),r1
extu.w r1,r1
mov.w @(ri_val_200,pc),r2
cmp/hi r2,r1
bt ri_val_bad

// air_cap_native (+0x1E): 0..567 -> keep in r6
mov #0x1E,r0
mov.w @(r0,r9),r6
extu.w r6,r6
mov.w @(ri_val_567,pc),r2
cmp/hi r2,r6
bt ri_val_bad

// Validate all 5 slot records at r9 + 0x24 (stride 8).
mov r9,r3
add 0x24,r3
mov #0x5,r7
ri_val_slot_loop:
// target_rpm_native in min_rpm (r4) .. max_rpm (r5)
mov.w @r3,r0
extu.w r0,r1
cmp/hs r4,r1
bf ri_val_bad
cmp/hi r5,r1
bt ri_val_bad
// air_add_native in 0 .. air_cap (r6)
mov.w @(0x2,r3),r0
extu.w r0,r1
cmp/hi r6,r1
bt ri_val_bad
// fixed_ign_cmd in 75 .. 120
mov.b @(0x4,r3),r0
extu.b r0,r1
mov #0x4B,r2
cmp/hs r2,r1
bf ri_val_bad
mov #0x78,r2
cmp/hi r2,r1
bt ri_val_bad
// q_max in 0 .. 217
mov.b @(0x5,r3),r0
extu.b r0,r1
mov.w @(ri_val_217,pc),r2
cmp/hi r2,r1
bt ri_val_bad
// slot_flags (+0x06) == 0 && reserved (+0x07) == 0
mov.w @(0x6,r3),r0
tst r0,r0
bf ri_val_bad
add 0x8,r3
dt r7
bf ri_val_slot_loop

mov #0x1,r0
rts
nop

ri_val_bad:
mov #0x0,r0
rts
nop

.align 4
ri_val_magic:
.long 0x52494346
ri_val_sentinel:
.word 0xA55A
ri_val_500:
.word 500
ri_val_1000:
.word 1000
ri_val_160:
.word 160
ri_val_400:
.word 400
ri_val_1024:
.word 1024
ri_val_1000_b:
.word 1000
ri_val_200:
.word 200
ri_val_567:
.word 567
ri_val_217:
.word 217
