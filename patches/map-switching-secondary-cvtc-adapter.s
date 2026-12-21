// Shared dual-CVTC secondary adapter template for 8MFK targets (JK00C, JK00D;
// target bindings supplied via per-target .equ header from
// patches/target_symbols.py).
//
// The 8MFK layout switches an intake-cam target family and an exhaust-cam
// target family. The intake family reuses the primary CVTC adapter and
// storage; this template serves the exhaust family. The slot-selection logic
// is local because the shared adapter helper lies outside SH BRA range.

.org MS_SECONDARY_CVTC_ADAPTER_ORG
secondary_cvtc_target_adapter:
mov.l @(secondary_cvtc_target_stock_wrapper,pc),r3
mov.l @(secondary_cvtc_target_base,pc),r0
cmp/eq r0,r4
bt secondary_cvtc_target_select
jmp @r3
nop
secondary_cvtc_target_select:
mov.l @(secondary_cvtc_target_pointers,pc),r2
mov.l @(secondary_cvtc_target_selector,pc),r1
mov.b @r1,r0
extu.b r0,r0
mov #0x5,r1
cmp/hs r1,r0
bf secondary_cvtc_target_index_valid
mov #0x0,r0
secondary_cvtc_target_index_valid:
shll2 r0
mov.l @(r0,r2),r4
jmp @r3
nop

.align 4
secondary_cvtc_target_base:
.long MS_SECONDARY_CVTC_BASE
secondary_cvtc_target_stock_wrapper:
.long MS_SECONDARY_CVTC_STOCK_WRAPPER
secondary_cvtc_target_pointers:
.long MS_SECONDARY_CVTC_PTRS
secondary_cvtc_target_selector:
.long MS_SELECTOR_STATE
