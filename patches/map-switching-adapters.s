// Shared SH-2E template for the four single/dual-CVTC map-switching lookup
// adapters (canonical 7MFK/JK08A coordinates; target bindings supplied via
// per-target .equ header from patches/target_symbols.py).
//
// Independently assembled implementation slice. The external helper at
// MS_ADAPTER_HELPER_ORG is assembled from map-switching-adapter-helper.s.
//
// Every BRA delay slot must remain NOP. On SH-2E, a PC-relative MOV in that
// slot uses the branch destination plus two as its PC basis, not the static
// address of the delay-slot instruction.

.org MS_OVERRUN_ADAPTER_ORG
overrun_adapter:
mov.l @(overrun_stock_wrapper,pc),r3
mov.l @(overrun_cut_base,pc),r0
cmp/eq r0,r4
bt overrun_select_cut
mov.l @(overrun_restore_base,pc),r0
cmp/eq r0,r4
bt overrun_select_restore
jmp @r3
nop
overrun_select_cut:
mov.l @(overrun_cut_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop
overrun_select_restore:
mov.l @(overrun_restore_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop

.org MS_OVERRUN_ADAPTER_POOL_ORG
overrun_cut_base:
.long MS_OVERRUN_CUT_BASE
overrun_restore_base:
.long MS_OVERRUN_RESTORE_BASE
overrun_stock_wrapper:
.long MS_OVERRUN_STOCK_WRAPPER
overrun_cut_pointers:
.long MS_OVERRUN_CUT_PTRS
overrun_restore_pointers:
.long MS_OVERRUN_RESTORE_PTRS

.org MS_IGNITION_ADAPTER_ORG
ignition_adapter:
mov.l @(ignition_stock_wrapper,pc),r3
mov.l @(high_octane_timing_state_base,pc),r0
cmp/eq r0,r4
bt select_high_octane_timing_state
mov.l @(high_detonation_timing_state_base,pc),r0
cmp/eq r0,r4
bt select_high_detonation_timing_state
jmp @r3
nop
select_high_octane_timing_state:
mov.l @(high_octane_timing_state_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop
select_high_detonation_timing_state:
mov.l @(high_detonation_timing_state_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop

.org MS_IGNITION_ADAPTER_POOL_ORG
high_octane_timing_state_base:
.long MS_IGNITION_PRIMARY_BASE
high_detonation_timing_state_base:
.long MS_IGNITION_SECONDARY_BASE
ignition_stock_wrapper:
.long MS_IGNITION_STOCK_WRAPPER
high_octane_timing_state_pointers:
.long MS_IGNITION_PRIMARY_PTRS
high_detonation_timing_state_pointers:
.long MS_IGNITION_SECONDARY_PTRS

.org MS_FUEL_COMP_ADAPTER_ORG
fuel_compensation_adapter:
mov.l @(fuel_compensation_stock_wrapper,pc),r3
mov.l @(fuel_compensation_base,pc),r0
cmp/eq r0,r4
bt fuel_compensation_select
jmp @r3
nop
fuel_compensation_select:
mov.l @(fuel_compensation_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop

.org MS_FUEL_COMP_ADAPTER_POOL_ORG
fuel_compensation_base:
.long MS_FUEL_COMP_BASE
fuel_compensation_stock_wrapper:
.long MS_FUEL_COMP_STOCK_WRAPPER
fuel_compensation_pointers:
.long MS_FUEL_COMP_PTRS

.org MS_CVTC_ADAPTER_ORG
cvtc_target_adapter:
mov.l @(cvtc_target_stock_wrapper,pc),r3
mov.l @(cvtc_target_base,pc),r0
cmp/eq r0,r4
bt cvtc_target_select
jmp @r3
nop
cvtc_target_select:
mov.l @(cvtc_target_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop

.org MS_CVTC_ADAPTER_POOL_ORG
cvtc_target_base:
.long MS_CVTC_BASE
cvtc_target_stock_wrapper:
.long MS_CVTC_STOCK_WRAPPER
cvtc_target_pointers:
.long MS_CVTC_PTRS
