// Shared SH-2E template for the idle-ignition map-switching adapter
// (canonical 7MFK/JK08A coordinates; target bindings supplied via per-target
// .equ header from patches/target_symbols.py).
//
// Replaces one shared implicit-axis wrapper literal, selects slot storage
// only for the two hardware-confirmed idle-ignition bases, and passes every
// other base to the stock wrapper unchanged.
//
// Every BRA delay slot must remain NOP. On SH-2E, a PC-relative MOV in that
// slot uses the branch destination plus two as its PC basis, not the static
// address of the delay-slot instruction.

.org MS_IDLE_IGNITION_ADAPTER_ORG
idle_ignition_adapter:
mov.l @(idle_ignition_stock_wrapper,pc),r3
mov.l @(cold_idle_ignition_base,pc),r0
cmp/eq r0,r4
bt idle_ignition_select_cold
mov.l @(idle_ignition_base,pc),r0
cmp/eq r0,r4
bt idle_ignition_select_main
jmp @r3
nop
idle_ignition_select_cold:
mov.l @(cold_idle_ignition_pointers,pc),r2
mov.l @(map_switching_selector,pc),r0
jmp @r0
nop
idle_ignition_select_main:
mov.l @(idle_ignition_pointers,pc),r2
mov.l @(map_switching_selector,pc),r0
jmp @r0
nop

.org MS_IDLE_IGNITION_ADAPTER_POOL_ORG
cold_idle_ignition_base:
.long MS_COLD_IDLE_IGNITION_BASE
idle_ignition_base:
.long MS_IDLE_IGNITION_BASE
idle_ignition_stock_wrapper:
.long MS_IDLE_IGNITION_STOCK_WRAPPER
map_switching_selector:
.long MS_ADAPTER_HELPER_ORG
cold_idle_ignition_pointers:
.long MS_COLD_IDLE_IGNITION_PTRS
idle_ignition_pointers:
.long MS_IDLE_IGNITION_PTRS
