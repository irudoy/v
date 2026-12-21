// Shared SH7059 VQ37 ignition state-code surface adapter template (1ND, 1ME3B,
// 1EK7A; target bindings supplied via per-target .equ header from
// patches/target_symbols.py).
//
// The mode-selected half of the ignition coordinator reads four 8x8 state-code
// surfaces through one literal holding the 8x8 lookup routine. The adapter
// identifies the requested table base in r4 and substitutes the active slot of
// the matching family; every other base reaches the stock lookup unchanged.
// The lookup takes r4..r7 and one stack argument and returns through PR, so
// the adapter preserves r4..r7 (apart from substituted r4), r15, and PR.
// The slot-selection logic is local because the shared adapter helper lies
// outside SH BRA displacement range.
//
// Every JMP delay slot must remain NOP.

.org MS_IGNITION_STATE_ADAPTER_ORG
ignition_state_adapter:
mov.l @(ignition_state_stock_lookup,pc),r3
mov.l @(ignition_state_3_base,pc),r0
mov.l @(ignition_state_3_pointers,pc),r2
cmp/eq r0,r4
bt ignition_state_select
mov.l @(ignition_state_4_base,pc),r0
mov.l @(ignition_state_4_pointers,pc),r2
cmp/eq r0,r4
bt ignition_state_select
mov.l @(ignition_state_5_base,pc),r0
mov.l @(ignition_state_5_pointers,pc),r2
cmp/eq r0,r4
bt ignition_state_select
mov.l @(ignition_state_6_7_base,pc),r0
mov.l @(ignition_state_6_7_pointers,pc),r2
cmp/eq r0,r4
bt ignition_state_select
jmp @r3
nop
ignition_state_select:
mov.l @(ignition_state_selector,pc),r1
mov.b @r1,r0
extu.b r0,r0
mov #0x5,r1
cmp/hs r1,r0
bf ignition_state_index_valid
mov #0x0,r0
ignition_state_index_valid:
shll2 r0
mov.l @(r0,r2),r4
jmp @r3
nop

.align 4
ignition_state_stock_lookup:
.long MS_IGNITION_STATE_STOCK_LOOKUP
ignition_state_3_base:
.long MS_IGNITION_STATE_3_BASE
ignition_state_3_pointers:
.long MS_IGNITION_STATE_3_PTRS
ignition_state_4_base:
.long MS_IGNITION_STATE_4_BASE
ignition_state_4_pointers:
.long MS_IGNITION_STATE_4_PTRS
ignition_state_5_base:
.long MS_IGNITION_STATE_5_BASE
ignition_state_5_pointers:
.long MS_IGNITION_STATE_5_PTRS
ignition_state_6_7_base:
.long MS_IGNITION_STATE_6_7_BASE
ignition_state_6_7_pointers:
.long MS_IGNITION_STATE_6_7_PTRS
ignition_state_selector:
.long MS_SELECTOR_STATE
