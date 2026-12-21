// Shared SH-2E five-slot selector startup wrapper template with cold/warm
// separation, cruise-free state init, and two-copy ping-pong EEPROM boot
// restore (canonical 7MFK/JK08A and relocated targets; target bindings
// supplied via per-target .equ header from patches/target_symbols.py).
//
// When MS_STARTUP_USE_COLD_PR is 0 (exact 7MFK/JK08A), cold vs warm
// classification compares incoming PR (or @(4,r15) when chained through
// Rolling Launch) against MS_STARTUP_WARM_PR. When MS_STARTUP_USE_COLD_PR is 1
// (relocated targets), classification compares incoming PR against
// MS_STARTUP_COLD_PR (unwrapping @(4,r15) when chained through CAN Telemetry
// if MS_STARTUP_HAS_CAN_RETURN_PC is non-zero).

.org MS_STARTUP_WRAPPER_ORG
startup_wrapper:
sts.l pr,@-r15
.if MS_STARTUP_USE_COLD_PR
mov.l @r15,r0
.if MS_STARTUP_HAS_CAN_RETURN_PC
mov.l @(startup_can_pr,pc),r1
cmp/eq r1,r0
bf startup_check_cold
mov.l @(0x4,r15),r0
startup_check_cold:
.endif
mov.l @(startup_cold_pr,pc),r1
cmp/eq r1,r0
bf startup_warm_reinit
.else
mov.l @(startup_warm_pr,pc),r1
mov.l @r15,r0
cmp/eq r1,r0
bt startup_warm_reinit
mov.l @(0x4,r15),r0
cmp/eq r1,r0
bt startup_warm_reinit
.endif

// Cold boot path: safe map 1 before stock init, then cruise-free + EEPROM restore.
mov.l @(startup_selector_state,pc),r1
mov #0x0,r0
mov.b r0,@r1
mov.l @(startup_stock_initializer,pc),r0
jsr @r0
nop
mov.l @(startup_eeprom_boot_restore,pc),r0
jsr @r0
nop
mov r0,r4
bra startup_do_commit
nop

// Warm reinit / non-cold path: keep selector, cruise-free, and EEPROM state intact,
// re-mirroring telemetry autostart bits cleared by telemetry_startup_wrapper.
startup_warm_reinit:
mov.l @(startup_stock_initializer,pc),r0
jsr @r0
nop
mov.l @(startup_eeprom_warm_sync,pc),r0
jsr @r0
nop
mov r0,r4

startup_do_commit:
mov.l @(startup_commit_entry,pc),r0
jsr @r0
nop
lds.l @r15+,pr
rts
nop

.align 4
.if MS_STARTUP_USE_COLD_PR
.if MS_STARTUP_HAS_CAN_RETURN_PC
startup_can_pr:
.long MS_STARTUP_CAN_PR
.endif
startup_cold_pr:
.long MS_STARTUP_COLD_PR
startup_stock_initializer:
.long MS_STARTUP_STOCK_INIT
startup_selector_state:
.long MS_SELECTOR_STATE
startup_commit_entry:
.long MS_LIMITER_COMMIT_ORG
startup_eeprom_boot_restore:
.long EE_ROM_BASE + 0x10
startup_eeprom_warm_sync:
.long EE_ROM_BASE + 0x130
.else
startup_stock_initializer:
.long MS_STARTUP_STOCK_INIT
startup_selector_state:
.long MS_SELECTOR_STATE
startup_commit_entry:
.long MS_LIMITER_COMMIT_ORG
startup_eeprom_boot_restore:
.long EE_ROM_BASE + 0x10
startup_eeprom_warm_sync:
.long EE_ROM_BASE + 0x130
startup_warm_pr:
.long MS_STARTUP_WARM_PR
.endif
