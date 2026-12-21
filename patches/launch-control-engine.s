// Fail-closed LCCF v1 Launch Control state machine for exact JK08A.
//
// Runs once per 10.24 ms periodic scheduler pass from lc_periodic_wrapper.
// Register ownership across the pass:
//   r8  = base state (0xFFFF5D40, 44 bytes)
//   r9  = extension  (0xFFFF6100, 32 bytes; live_adjust at r9 + 0x20)
//   r10 = LCCF v1 configuration (0x000D6320, 110 bytes)
//   r12 = lc_validate_config() result (0=invalid, 1=cfg ok, 3=cfg+table ok)
//   r4  = speed (km/h*10), r3 = button, r5 = active_index, r14 = branch
//   r11 = flags, r13 = first abort_reason

.org 0x000D9400
lc_engine:
sts.l pr,@-r15
mov.l r8,@-r15
mov.l r9,@-r15
mov.l r10,@-r15
mov.l r11,@-r15
mov.l r12,@-r15
mov.l r13,@-r15
mov.l r14,@-r15
mov.l @(lc_eng_state_addr,pc),r8
mov.l @(lc_eng_ext_addr,pc),r9
mov.l @(lc_eng_cfg_addr,pc),r10
mov.l @(lc_eng_state_check,pc),r0
jsr @r0
nop
bt lc_eng_state_ok
bra lc_corrupt_state
nop

lc_eng_state_ok:
mov.l @(lc_eng_validator,pc),r0
jsr @r0
nop
mov r0,r12

// Sample inputs: r4 = speed, r3 = button, r7 = age, r6 = input_status.
mov.l @(lc_eng_speed_addr,pc),r1
mov.w @r1,r0
mov.w r0,@(0x6,r9)
extu.w r0,r4
mov.l @(lc_eng_rpm_addr,pc),r1
mov.w @r1,r0
mov.w r0,@(0x4,r9)
mov #0x0,r6
cmp/pz r0
bf lc_sample_raw
mov #0x8,r6
lc_sample_raw:
mov.l @(lc_eng_speed_raw_addr,pc),r1
mov.b @r1+,r0
mov.b @r1,r2
and r2,r0
cmp/eq -0x1,r0
bt lc_sample_age
add 0x1,r6
lc_sample_age:
mov.l @(lc_eng_speed_age_addr,pc),r1
mov.b @r1,r0
extu.b r0,r7
mov r12,r0
tst 0x1,r0
bt lc_sample_source
mov.b @(0x9,r10),r0
extu.b r0,r0
cmp/hs r7,r0
bf lc_sample_source
add 0x2,r6
lc_sample_source:
mov.l @(lc_eng_hcan_addr,pc),r1
mov.b @r1,r0
tst 0x1,r0
bt lc_sample_button
mov.l @(lc_eng_port_addr,pc),r1
mov.b @r1,r0
tst 0x80,r0
bt lc_sample_button
add 0x4,r6
lc_sample_button:
mov.l @(lc_eng_button_addr,pc),r1
mov.b @r1,r0
extu.b r0,r3
cmp/eq 0x2,r0
bf lc_sample_no_capture
mov.b @r8,r0
tst r0,r0
bf lc_sample_keep_capture
mov #0x14,r0
mov.b @(r0,r9),r0
cmp/eq 0x2,r0
bt lc_sample_keep_capture
mov r6,r0
and 0x7,r0
cmp/eq 0x7,r0
bf lc_sample_no_capture
add 0x10,r6
mov r4,r0
bra lc_sample_store
nop
lc_sample_keep_capture:
mov.b @(0x1,r9),r0
and 0x10,r0
or r0,r6
mov.w @(0x1a,r9),r0
bra lc_sample_store
nop
lc_sample_no_capture:
mov #0x0,r0
lc_sample_store:
mov r0,r2
mov r3,r5
mov r6,r1
stc sr,r6
mov r6,r0
or 0xf0,r0
ldc r0,sr
mov r2,r0
mov.w r0,@(0x1a,r9)
mov r1,r0
mov.b r0,@(0x1,r9)
mov r5,r0
shll8 r0
or r7,r0
mov.w r0,@(0x14,r9)
bsr lc_commit_views
nop
ldc r6,sr
mov r5,r3

// Service live Stationary RPM adjustment (brake + RES/SET) and tach timer.
mov.l @(lc_eng_live_adjust,pc),r0
jsr @r0
nop

// Handle COOLDOWN phase.
mov.b @r8,r0
cmp/eq 0x2,r0
bf lc_branch_select

mov r12,r0
cmp/eq 0x3,r0
bt lc_cd_valid
mov #0x1,r0
mov.b r0,@(0x1,r8)
mov #0x0,r0
mov.w r0,@(0x2,r8)
bra lc_cd_store_rearm
nop
lc_cd_valid:
// Release condition depends on branch:
//   STATIONARY (1): !brake || pedal < stationary_min_pedal
//   ROLLING    (2): button == 0x20
//   NONE       (0): button == 0x20 && !brake
mov.b @(0x5,r8),r0
cmp/eq 0x2,r0
bt lc_cd_check_button
cmp/eq 0x1,r0
bt lc_cd_check_brake
mov r3,r0
cmp/eq 0x20,r0
bf lc_cd_not_released
lc_cd_check_brake:
mov.l @(lc_eng_brake_addr,pc),r1
mov.b @r1,r0
tst 0x80,r0
bt lc_cd_released
mov.b @(0x5,r8),r0
cmp/eq 0x1,r0
bf lc_cd_not_released
mov.l @(lc_eng_cd_pedal_addr,pc),r1
mov.w @r1,r0
extu.w r0,r1
mov.w @(0x12,r10),r0
extu.w r0,r0
cmp/hs r0,r1
bf lc_cd_released
bra lc_cd_not_released
nop
lc_cd_check_button:
mov r3,r0
cmp/eq 0x20,r0
bt lc_cd_released
lc_cd_not_released:
mov #0x0,r0
bra lc_cd_store_rearm
nop
lc_cd_released:
mov.w @(0x8,r8),r0
add 0x1,r0
mov r0,r1
mov r10,r2
add 0x2c,r2
mov.w @r2,r0
cmp/hs r0,r1
mov r1,r0
bf lc_cd_store_rearm
stc sr,r6
mov r6,r0
or 0xf0,r0
ldc r0,sr
mov #0x0,r0
mov.b r0,@r8
mov.w r0,@(0x2,r8)
mov.b r0,@(0x5,r8)
mov.w r0,@(0x6,r8)
mov.b r0,@r9
mov #0x0,r2
mov #0x1e,r0
mov.b r2,@(r0,r8)
mov #0x0,r0
mov.w r0,@(0x8,r8)
bsr lc_commit_views
nop
ldc r6,sr
bra lc_engine_pop
nop
lc_cd_store_rearm:
mov.w r0,@(0x8,r8)
bra lc_engine_exit
nop

.align 4
lc_eng_state_addr:
.long 0xFFFF5D40
lc_eng_ext_addr:
.long 0xFFFF6100
lc_eng_cfg_addr:
.long 0x000D6320
lc_eng_state_check:
.long 0x000D9B08
lc_eng_validator:
.long 0x000D9200
lc_eng_live_adjust:
.long 0x000D9000
lc_eng_speed_addr:
.long 0xFFFF113C
lc_eng_rpm_addr:
.long 0xFFFF11BC
lc_eng_speed_raw_addr:
.long 0xFFFF3B3D
lc_eng_speed_age_addr:
.long 0xFFFF3B38
lc_eng_hcan_addr:
.long 0xFFFF4195
lc_eng_port_addr:
.long 0xFFFF4185
lc_eng_button_addr:
.long 0xFFFF2A85
lc_eng_brake_addr:
.long 0xFFFF2451
lc_eng_cd_pedal_addr:
.long 0xFFFF2672

// Select branch r14 and Rolling target_speed r6.
lc_branch_select:
mov.l @(lc_eng_sel_addr,pc),r1
mov.b @r1,r0
extu.b r0,r5
mov.b @r8,r0
tst r0,r0
bf lc_active_branch
mov #0x0,r14
mov #0x0,r6
mov r12,r0
tst 0x1,r0
bt lc_branch_ready
mov.w @(0x1a,r9),r0
extu.w r0,r6
mov.w @(0x1e,r10),r0
add r0,r6
cmp/pz r6
bt lc_target_nonneg
mov #0x0,r6
lc_target_nonneg:
mov #-0x1,r0
extu.w r0,r0
cmp/hi r0,r6
bf lc_target_clamped
mov r0,r6
lc_target_clamped:
mov.w @(0xa,r10),r0
extu.w r0,r0
mov #0x1,r14
cmp/hs r0,r4
bf lc_branch_ready
mov #0x2,r14
mov.w @(0xc,r10),r0
extu.w r0,r0
cmp/hs r0,r6
bt lc_branch_ready
mov.b @(0x1,r9),r0
and 0xef,r0
mov.b r0,@(0x1,r9)
bra lc_branch_ready
nop
lc_active_branch:
mov.b @(0x5,r8),r0
extu.b r0,r14
mov.w @(0xc,r8),r0
extu.w r0,r6

lc_branch_ready:
// Evaluate gates in model priority order: r11 = flags, r13 = first failure.
mov #0x0,r11
mov #0x0,r13

// Mirror brake into Flag.BRAKE_HELD (0x2000) and sample pedal once for the pass.
mov.l @(lc_eng_brake_addr2,pc),r1
mov.b @r1,r0
tst 0x80,r0
bt lc_gate_sample_pedal
mov #0x20,r1
shll8 r1
or r1,r11
lc_gate_sample_pedal:
mov.l @(lc_eng_pedal_addr,pc),r1
mov.w @r1,r0
extu.w r0,r0
mov.l r0,@-r15

lc_gate_cfg:
mov r12,r0
tst 0x1,r0
mov #0x1,r1
mov #0x1,r2
bsr lc_gate_fail_t
nop
mov #0x4,r0
cmp/hi r0,r5
mov #0x0,r1
mov #0x2,r2
bsr lc_gate_fail_t
nop

// Gate 3: MAP_ENABLED in branch-specific mask (+0x05 Stationary, +0x06 Rolling).
mov r14,r0
cmp/eq 0x1,r0
bt lc_gate_mask_stat
cmp/eq 0x2,r0
bt lc_gate_mask_roll
mov #0x0,r0
bra lc_gate_mask_test
nop
lc_gate_mask_stat:
mov.b @(0x5,r10),r0
bra lc_gate_mask_shift_entry
nop
lc_gate_mask_roll:
mov.b @(0x6,r10),r0
lc_gate_mask_shift_entry:
mov r5,r1
mov #0x4,r2
cmp/hi r2,r1
bt lc_gate_mask_call
tst r1,r1
bt lc_gate_mask_test
lc_gate_mask_shift:
shlr r0
dt r1
bf lc_gate_mask_shift
lc_gate_mask_test:
tst 0x1,r0
lc_gate_mask_call:
mov #0x2,r1
mov #0x3,r2
bsr lc_gate_valid_fail_t
nop

// Gate 4: SELECTOR_IDLE.
mov.l @(lc_eng_sel_addr,pc),r7
mov.b @(0x1,r7),r0
mov r0,r2
mov.b @(0x2,r7),r0
or r0,r2
mov.b @(0x3,r7),r0
or r0,r2
tst r2,r2
mov #0x4,r1
mov #0x4,r2
bsr lc_gate_pass_t
nop

// Gate 5: MENU_OPEN (cf_ram+0x0A == 0).
mov.l @(lc_eng_cf_ram_addr,pc),r1
mov.b @(0xa,r1),r0
tst r0,r0
mov #0x0,r1
mov #0x1a,r2
bsr lc_gate_pass_t
nop

// Gate 6: FEEDBACK_IDLE.
mov.l @(0x4,r7),r0
tst r0,r0
mov #0x8,r1
mov #0x5,r2
bsr lc_gate_pass_t
nop

// Gate 7-8: branch trigger (Stationary: brake + pedal; Rolling: MAIN + CANCEL).
mov r14,r0
cmp/eq 0x1,r0
bf lc_gate_rolling_trigger

// Stationary trigger: MAIN_RELEASED mirrored if off; TRIGGER_HELD (0x20) iff
// brake && config_valid && pedal >= stationary_min_pedal; gate(brake, reason 18).
mov.l @(lc_eng_ascd_addr,pc),r1
mov.b @r1,r0
tst 0x80,r0
bf lc_gate_stat_trig_check
mov #0x10,r1
or r1,r11
lc_gate_stat_trig_check:
mov r11,r0
shlr8 r0
tst 0x20,r0
bt lc_gate_stat_brake_eval
mov r12,r0
tst 0x1,r0
bt lc_gate_stat_brake_eval
mov.l @r15,r7
mov.w @(0x12,r10),r0
extu.w r0,r0
cmp/hs r0,r7
bf lc_gate_stat_brake_eval
mov #0x20,r1
or r1,r11
lc_gate_stat_brake_eval:
mov r11,r0
shlr8 r0
tst 0x20,r0
mov #0x0,r1
mov #0x12,r2
bsr lc_gate_fail_t
nop
bra lc_gate_speed_inputs
nop

lc_gate_rolling_trigger:
mov.l @(lc_eng_ascd_addr,pc),r1
mov.b @r1,r0
tst 0x80,r0
mov #0x10,r1
mov #0x6,r2
bsr lc_gate_pass_t
nop
mov r3,r0
cmp/eq 0x2,r0
mov #0x20,r1
mov #0x8,r2
bsr lc_gate_pass_t
nop

lc_gate_speed_inputs:
mov.b @(0x1,r9),r0
tst 0x4,r0
mov #0x0,r1
mov #0x17,r2
bsr lc_gate_fail_t
nop
tst 0x1,r0
mov #0x16,r2
bsr lc_gate_fail_t
nop
tst 0x2,r0
mov #0xd,r2
bsr lc_gate_fail_t
nop
mov r0,r7
mov r14,r0
cmp/eq 0x2,r0
mov r7,r0
bf lc_gate_speed_frame_ok
tst 0x10,r0
mov #0x19,r2
bsr lc_gate_fail_t
nop
lc_gate_speed_frame_ok:
and 0x7,r0
cmp/eq 0x7,r0
bf lc_gate_speed_domain
mov #0x4,r1
shll8 r1
or r1,r11

lc_gate_speed_domain:
mov r14,r0
cmp/eq 0x1,r0
bf lc_gate_speed_rolling
// Stationary: speed < stationary_max_speed (+0x0A), else SPEED_HIGH (19).
mov.w @(0xa,r10),r0
extu.w r0,r0
cmp/hi r4,r0
mov #0x40,r1
mov #0x13,r2
bsr lc_gate_valid_pass_t
nop
bra lc_gate_rpm
nop

lc_gate_speed_rolling:
mov.b @r8,r0
cmp/eq 0x1,r0
bf lc_gate_speed_range
bsr lc_window
nop
bra lc_gate_rpm
nop
lc_gate_speed_range:
mov.w @(0xc,r10),r0
extu.w r0,r0
cmp/hs r0,r4
mov #0x40,r1
mov #0x9,r2
bsr lc_gate_valid_pass_t
nop
mov.w @(0xe,r10),r0
extu.w r0,r0
tst r0,r0
bt lc_gate_speed_hi_ok
cmp/hs r4,r0
bt lc_gate_speed_hi_ok
mov #-0x41,r1
and r1,r11
lc_gate_speed_hi_ok:
mov #0x0,r1
mov #0x13,r2
bsr lc_gate_valid_pass_t
nop

lc_gate_rpm:
mov.b @(0x1,r9),r0
tst 0x8,r0
mov #0x0,r1
mov #0x18,r2
bsr lc_gate_fail_t
nop
mov #0x40,r1
shll r1
mov.w @(0x4,r9),r0
mov r0,r7
mov.w @(0x10,r10),r0
cmp/ge r0,r7
mov #0xa,r2
bsr lc_gate_valid_pass_t
nop

// Gate pedal: stationary_min_pedal (+0x12) vs rolling_min_pedal (+0x14).
mov.l @r15+,r7
mov r14,r0
cmp/eq 0x1,r0
bf lc_gate_pedal_roll
mov.w @(0x12,r10),r0
bra lc_gate_pedal_cmp
nop
lc_gate_pedal_roll:
mov.w @(0x14,r10),r0
lc_gate_pedal_cmp:
extu.w r0,r0
cmp/hs r0,r7
mov #0x1,r1
shll8 r1
mov #0xb,r2
bsr lc_gate_valid_pass_t
nop

// Gate coolant (+0x07..+0x08).
mov.l @(lc_eng_coolant_addr,pc),r7
mov.b @r7,r0
extu.b r0,r7
mov.b @(0x7,r10),r0
extu.b r0,r0
cmp/hs r0,r7
bf lc_gate_coolant_eval
mov.b @(0x8,r10),r0
extu.b r0,r0
cmp/hs r7,r0
lc_gate_coolant_eval:
mov #0x2,r1
shll8 r1
mov #0xc,r2
bsr lc_gate_valid_pass_t
nop

// Gate TIMER_OK (0x0800) and efficiency-table check.
mov #0x8,r1
shll8 r1
mov #0x1,r2
bsr lc_gate_valid
nop
mov r12,r0
tst 0x2,r0
bf lc_gate_table_ok
mov #-0x2,r0
and r0,r11
mov #0x1,r13
lc_gate_table_ok:

mov.b @r8,r0
tst r0,r0
bf lc_active_post

// IDLE: check Rolling initial error window, store flags/reason, activate if reason == 0.
tst r13,r13
bf lc_idle_store
mov r14,r0
cmp/eq 0x2,r0
bf lc_idle_store
bsr lc_window
nop
lc_idle_store:
mov r11,r0
mov.w r0,@(0x2,r8)
mov r13,r0
mov.b r0,@(0x1,r8)
tst r0,r0
bt lc_activate
bra lc_engine_exit
nop

.align 4
lc_eng_sel_addr:
.long 0xFFFF5D00
lc_eng_cf_ram_addr:
.long 0xFFFF6000
lc_eng_brake_addr2:
.long 0xFFFF2451
lc_eng_ascd_addr:
.long 0xFFFF41AE
lc_eng_pedal_addr:
.long 0xFFFF2672
lc_eng_coolant_addr:
.long 0xFFFF1077

// Activate branch r14 on map r5.
lc_activate:
mov #0xc,r0
mulu.w r5,r0
sts macl,r1
add r10,r1
add 0x30,r1
mov r9,r2
add 0x20,r2
// Precompute target (r6) and initial active_max_trim (r7) before masking SR.
mov r14,r0
cmp/eq 0x1,r0
bt lc_act_prep_stationary
mov.b @(0x7,r1),r0
extu.b r0,r7
bra lc_act_commit
nop

// Precompute STATIONARY effective_target_rpm = clamp(slot.rpm + live_offset[r5], min, max)
// and initial approach-band trim.
lc_act_prep_stationary:
mov.w @r1,r0
extu.w r0,r6
mov r5,r0
shll r0
mov.w @(r0,r2),r0
add r0,r6
mov.w @(0x1a,r10),r0
extu.w r0,r7
cmp/ge r7,r6
bt lc_act_rpm_hi
mov r7,r6
lc_act_rpm_hi:
mov.w @(0x1c,r10),r0
extu.w r0,r7
cmp/gt r7,r6
bf lc_act_rpm_ready
mov r7,r6
lc_act_rpm_ready:
mov.w @(0x4,r9),r0
extu.w r0,r3
sub r6,r3
mov.w @(0x16,r10),r0
extu.w r0,r4
mov.b @(0x6,r1),r0
extu.b r0,r7
tst r4,r4
bt lc_act_commit
neg r4,r4
cmp/ge r4,r3
bt lc_act_commit
mov #0x0,r7

lc_act_commit:
stc sr,r4
mov r4,r0
or 0xf0,r0
ldc r0,sr
// Clear tach display timer on launch entry.
mov #0x0,r0
mov.w r0,@(0xa,r2)
mov.w r0,@(0xc,r2)
mov r5,r0
mov.b r0,@(0x4,r8)
mov r14,r0
mov.b r0,@(0x5,r8)
mov.b r0,@r9
mov #0x7d,r0
shll2 r0
shll r0
mov.w r0,@(0x16,r9)
mov.w @(0x4,r9),r0
mov.w r0,@(0xa,r8)
mov #0x0,r0
mov.w r0,@(0x6,r8)
mov.w r0,@(0x8,r8)
mov.l r0,@(0x10,r8)
mov.w r0,@(0x16,r8)
mov.l r0,@(0x18,r8)
mov.b r0,@(0xb,r9)
mov.w r0,@(0x1a,r8)
mov.w r0,@(0x2,r9)
mov r14,r0
cmp/eq 0x1,r0
bt lc_act_commit_stationary

// Commit ROLLING fields.
mov #0x0,r0
mov.w r0,@(0x14,r8)
mov r6,r0
mov.w r0,@(0xc,r8)
mov.w r0,@(0x1c,r9)
mov #0x7d,r0
shll2 r0
shll r0
mov.w r0,@(0xe,r8)
bra lc_act_commit_phase
nop

// Commit STATIONARY fields.
lc_act_commit_stationary:
mov #0x0,r0
mov.w r0,@(0xc,r8)
mov.w r0,@(0xe,r8)
mov r6,r0
mov.w r0,@(0x14,r8)
mov.w r0,@(0x1c,r9)

lc_act_commit_phase:
mov #0x1e,r0
mov.b r7,@(r0,r8)
mov #0x1,r0
mov.b r0,@r8
bsr lc_commit_views
nop
ldc r4,sr
bra lc_publish_active
nop

// ACTIVE continuation.
lc_active_post:
mov.b @(0x4,r8),r0
extu.b r0,r0
cmp/eq r0,r5
bt lc_active_gate_check
mov #0x11,r2
bra lc_abort
nop
lc_active_gate_check:
tst r13,r13
bt lc_active_timer
mov r13,r2
mov r14,r0
cmp/eq 0x1,r0
bf lc_active_roll_abort
mov r11,r0
shlr8 r0
tst 0x20,r0
bf lc_abort
mov #0x12,r2
bra lc_abort
nop
lc_active_roll_abort:
mov r3,r0
cmp/eq 0x8,r0
bf lc_active_roll_rel
mov #0xf,r2
bra lc_abort
nop
lc_active_roll_rel:
cmp/eq 0x20,r0
bf lc_abort
mov #0x7,r2
bra lc_abort
nop

lc_active_timer:
mov.w @(0x6,r8),r0
add 0x1,r0
mov r0,r1
mov r10,r2
add 0x28,r2
mov r14,r0
cmp/eq 0x1,r0
bt lc_active_timeout_load
add 0x2,r2
lc_active_timeout_load:
mov.w @r2,r0
cmp/hs r0,r1
bf lc_active_continue
mov #0x8,r0
shll8 r0
not r0,r0
and r0,r11
mov #0xe,r2
bra lc_abort
nop
lc_active_continue:
mov r1,r0
mov.w r0,@(0x6,r8)
mov #0x0,r0
mov.b r0,@(0x1,r8)

lc_publish_active:
mov #0x50,r0
shll8 r0
or r0,r11
mov r11,r0
mov.w r0,@(0x2,r8)
mov r10,r4
mov r8,r5
mov r14,r0
cmp/eq 0x1,r0
mov.l @(lc_eng_spd_ctrl,pc),r0
bf lc_publish_call
mov.l @(lc_eng_rpm_ctrl,pc),r0
lc_publish_call:
jsr @r0
nop
bra lc_engine_exit
nop

lc_abort:
stc sr,r6
mov r6,r0
or 0xf0,r0
ldc r0,sr
mov #0x2,r0
mov.b r0,@r8
mov r2,r0
mov.b r0,@(0x1,r8)
mov r11,r0
mov.w r0,@(0x2,r8)
mov #0x0,r0
mov.w r0,@(0x8,r8)
mov.w r0,@(0x1a,r8)
mov.b r0,@(0xb,r9)
bsr lc_commit_views
nop
ldc r6,sr
bra lc_engine_pop
nop

lc_corrupt_state:
mov #0x0,r4
mov.l @(lc_eng_limiter_commit,pc),r0
jsr @r0
nop
stc sr,r6
mov r6,r0
or 0xf0,r0
ldc r0,sr
mov r8,r1
mov #0x0,r0
mov #0x7,r2
lc_corrupt_clear_base:
mov.l r0,@r1
add 0x4,r1
dt r2
bf lc_corrupt_clear_base
mov #0x1e,r0
mov #0x0,r2
mov.w r2,@(r0,r8)
mov r9,r1
mov #0x0,r0
mov #0x10,r2
lc_corrupt_clear_ext_adj:
mov.l r0,@r1
add 0x4,r1
dt r2
bf lc_corrupt_clear_ext_adj
mov #0x2,r0
mov.b r0,@r8
mov #0x10,r0
mov.b r0,@(0x1,r8)
mov.l @(lc_eng_default_eff,pc),r0
mov.l r0,@(0xc,r9)
mov #0x2e,r0
mov #0x20,r2
mov.b r2,@(r0,r9)
bsr lc_commit_views
nop
ldc r6,sr
bra lc_engine_pop
nop

lc_engine_exit:
stc sr,r6
mov r6,r0
or 0xf0,r0
ldc r0,sr
bsr lc_commit_views
nop
ldc r6,sr
lc_engine_pop:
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

// Recompute and store wire views while caller holds SR.I = 0xF0.
// Preserves r4, r5, r6, r8..r15; clobbers r0..r3, r7.
lc_commit_views:
sts.l pr,@-r15
mov r9,r7
mov.l @(lc_eng_load_views,pc),r0
jsr @r0
nop
mov.l r3,@(0xc,r9)
mov r1,r0
mov.w r0,@(0x1e,r9)
lds.l @r15+,pr
rts
nop

// Gate helpers (preserve r0 and r3..r10, r12, r14).
lc_gate_valid_fail_t:
bt lc_gate_fail
bra lc_gate_valid
nop
lc_gate_valid_pass_t:
bf lc_gate_fail
lc_gate_valid:
tst r12,r12
bf lc_gate_pass
bra lc_gate_fail
nop
lc_gate_fail_t:
bt lc_gate_fail
bra lc_gate_pass
nop
lc_gate_pass_t:
bf lc_gate_fail
lc_gate_pass:
or r1,r11
rts
nop
lc_gate_fail:
tst r13,r13
bf lc_gate_done
mov r2,r13
lc_gate_done:
rts
nop

// Rolling speed abort-window check: r4 = speed, r6 = target_speed.
lc_window:
sts.l pr,@-r15
mov #-0x41,r0
and r0,r11
mov r4,r7
sub r6,r7
mov r10,r1
add 0x26,r1
mov.b @r1,r0
extu.b r0,r0
cmp/gt r0,r7
mov #0x0,r1
mov #0x14,r2
bsr lc_gate_valid_fail_t
nop
mov r10,r1
add 0x27,r1
mov.b @r1,r0
extu.b r0,r0
neg r0,r0
cmp/ge r0,r7
mov #0x40,r1
mov #0x15,r2
bsr lc_gate_valid_pass_t
nop
mov r10,r1
add 0x26,r1
mov.b @r1,r0
extu.b r0,r0
cmp/gt r0,r7
bf lc_window_done
mov #-0x41,r0
and r0,r11
lc_window_done:
lds.l @r15+,pr
rts
nop

.align 4
lc_eng_spd_ctrl:
.long 0x000D40C0
lc_eng_rpm_ctrl:
.long 0x000D6400
lc_eng_limiter_commit:
.long 0x000D3660
lc_eng_load_views:
.long 0x000D9D00
lc_eng_default_eff:
.long 0x03E803E8
