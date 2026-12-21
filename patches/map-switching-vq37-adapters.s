// Shared VQ37 duplicated-table lookup adapter template for the five-slot
// map-switching runtime (1ND, 1ME3B, 1EK7A, JK78C; target bindings supplied
// via per-target .equ header from patches/target_symbols.py).
//
// The target reads two fuel-compensation surfaces and two warm-idle tables
// through one index byte and one interpolator, so the pairs carry no engine-
// bank identity and are named by the selector arm that reaches them. The
// alternate fuel family reuses the canonical exhaust storage slots; the
// alternate warm-idle family reuses the canonical fuel-cut storage slots.
// The ignition adapter selects the two 16x16 surfaces of the mode-selected
// coordinator half, the half that the stock configuration byte executes; they
// reuse the storage of the two canonical 16x16 ignition families, and the
// three byte-identical surfaces of the gated half pass through.
// All unrecognized bases tail-call the exact stock lookup.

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
mov.l @(ignition_surface_hot_base,pc),r0
cmp/eq r0,r4
bt select_ignition_surface_hot
mov.l @(ignition_surface_cold_base,pc),r0
cmp/eq r0,r4
bt select_ignition_surface_cold
jmp @r3
nop
select_ignition_surface_hot:
mov.l @(ignition_surface_hot_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop
select_ignition_surface_cold:
mov.l @(ignition_surface_cold_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop

.org MS_IGNITION_ADAPTER_POOL_ORG
ignition_surface_hot_base:
.long MS_IGNITION_PRIMARY_BASE
ignition_surface_cold_base:
.long MS_IGNITION_SECONDARY_BASE
ignition_stock_wrapper:
.long MS_IGNITION_STOCK_WRAPPER
ignition_surface_hot_pointers:
.long MS_IGNITION_PRIMARY_PTRS
ignition_surface_cold_pointers:
.long MS_IGNITION_SECONDARY_PTRS

.org MS_FUEL_COMP_ADAPTER_ORG
fuel_compensation_adapter:
mov.l @(fuel_compensation_stock_wrapper,pc),r3
mov.l @(fuel_compensation_default_base,pc),r0
cmp/eq r0,r4
bt fuel_compensation_select_default
mov.l @(fuel_compensation_alternate_base,pc),r0
cmp/eq r0,r4
bt fuel_compensation_select_alternate
jmp @r3
nop
fuel_compensation_select_default:
mov.l @(fuel_compensation_default_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop
fuel_compensation_select_alternate:
mov.l @(fuel_compensation_alternate_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop

.align 4
fuel_compensation_default_base:
.long MS_FUEL_COMP_BASE
fuel_compensation_alternate_base:
.long MS_FUEL_COMP_ALT_BASE
fuel_compensation_stock_wrapper:
.long MS_FUEL_COMP_STOCK_WRAPPER
fuel_compensation_default_pointers:
.long MS_FUEL_COMP_PTRS
fuel_compensation_alternate_pointers:
.long MS_FUEL_COMP_ALT_PTRS

.org MS_IDLE_POOL_2_ADAPTER_ORG
idle_ignition_pool_2_adapter:
mov.l @(idle_pool_2_stock_wrapper,pc),r3
mov.l @(cold_idle_pool_2_base,pc),r0
cmp/eq r0,r4
bt idle_pool_2_select_cold
mov.l @(warm_idle_pool_2_base,pc),r0
cmp/eq r0,r4
bt idle_pool_2_select_warm
jmp @r3
nop
idle_pool_2_select_cold:
mov.l @(cold_idle_pool_2_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop
idle_pool_2_select_warm:
mov.l @(warm_idle_pool_2_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop

.org MS_IDLE_POOL_2_ADAPTER_POOL_ORG
cold_idle_pool_2_base:
.long MS_COLD_IDLE_POOL_2_BASE
warm_idle_pool_2_base:
.long MS_WARM_IDLE_POOL_2_BASE
idle_pool_2_stock_wrapper:
.long MS_IDLE_POOL_2_STOCK_WRAPPER
cold_idle_pool_2_pointers:
.long MS_COLD_IDLE_POOL_2_PTRS
warm_idle_pool_2_pointers:
.long MS_WARM_IDLE_POOL_2_PTRS
