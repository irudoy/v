// Shared SH-2E fail-closed slot-selection helper template for map-switching
// lookup adapters (canonical 7MFK/JK08A coordinates; target bindings supplied
// via per-target .equ header from patches/target_symbols.py).
//
// Independently assembled implementation slice; not a standalone firmware patch.

.org MS_ADAPTER_HELPER_ORG
adapter_select_helper:
mov.l @(selector_state_address,pc),r1
mov.b @r1,r0
extu.b r0,r0
mov #0x5,r1
cmp/hs r1,r0
bf adapter_index_valid
mov #0x0,r0
adapter_index_valid:
shll2 r0
mov.l @(r0,r2),r4
jmp @r3
nop

.org MS_ADAPTER_HELPER_POOL_ORG
selector_state_address:
.long MS_SELECTOR_STATE
