// Shared SH-2E template for the four-family DFCO map-switching adapter
// (canonical 7MFK/JK08A coordinates; target bindings supplied via per-target
// .equ header from patches/target_symbols.py).
//
// Both stock hook literals are shared by two callers. The adapter therefore
// identifies the requested table base in r4 and selects the corresponding
// five-slot pointer table. Unknown bases pass through to the stock wrapper.
// The helper at MS_ADAPTER_HELPER_ORG validates the active slot and preserves
// r4 when it falls back to Map 1.
//
// Every branch delay slot must remain NOP.

.org MS_FULL_DFCO_ADAPTER_ORG
full_dfco_adapter:
mov.l @(full_dfco_stock_wrapper,pc),r3
mov.l @(full_dfco_hold_base,pc),r0
cmp/eq r0,r4
bt full_dfco_select_hold
mov.l @(full_dfco_entry_base,pc),r0
cmp/eq r0,r4
bt full_dfco_select_entry
mov.l @(full_dfco_full_restore_base,pc),r0
cmp/eq r0,r4
bt full_dfco_select_full_restore
mov.l @(full_dfco_intermediate_restore_base,pc),r0
cmp/eq r0,r4
bt full_dfco_select_intermediate_restore
jmp @r3
nop
full_dfco_select_hold:
mov.l @(full_dfco_hold_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop
full_dfco_select_entry:
mov.l @(full_dfco_entry_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop
full_dfco_select_full_restore:
mov.l @(full_dfco_full_restore_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop
full_dfco_select_intermediate_restore:
mov.l @(full_dfco_intermediate_restore_pointers,pc),r2
bra MS_ADAPTER_HELPER_ORG
nop

.org MS_FULL_DFCO_ADAPTER_POOL_ORG
full_dfco_hold_base:
.long MS_OVERRUN_HOLD_BASE
full_dfco_entry_base:
.long MS_OVERRUN_CUT_BASE
full_dfco_full_restore_base:
.long MS_OVERRUN_RESTORE_BASE
full_dfco_intermediate_restore_base:
.long MS_OVERRUN_INTERMEDIATE_RESTORE_BASE
full_dfco_stock_wrapper:
.long MS_OVERRUN_STOCK_WRAPPER
full_dfco_hold_pointers:
.long MS_OVERRUN_HOLD_PTRS
full_dfco_entry_pointers:
.long MS_OVERRUN_CUT_PTRS
full_dfco_full_restore_pointers:
.long MS_OVERRUN_RESTORE_PTRS
full_dfco_intermediate_restore_pointers:
.long MS_OVERRUN_INTERMEDIATE_RESTORE_PTRS
