// Shared SH-2E atomic limiter-shadow commit template for five-slot selector
// targets (canonical 7MFK/JK08A and 8MFK dual-CVTC; target bindings supplied
// via per-target .equ header from patches/target_symbols.py).
//
// Input:
//   r4 - requested zero-based slot index
//
// Output:
//   r4 - normalized slot index, with every invalid value resolved to zero
//
// Uses caller-saved r0..r7. Preserves entry SR exactly, masks interrupts
// before the first runtime write, and publishes active_index as the final
// write before restoring SR. When MS_LIMITER_THROTTLE_UNALIGNED is non-zero,
// copies the 28-byte throttle cluster as 14 x 16-bit words for 2-byte-aligned
// stock containers.

.org MS_LIMITER_COMMIT_ORG
limiter_commit:
stc sr,r7
extu.b r4,r4
mov #0x5,r0
cmp/hs r0,r4
bf limiter_index_valid
mov #0x0,r4
limiter_index_valid:
mov r7,r0
or 0xF0,r0
ldc r0,sr

mov r4,r0
shll2 r0
mov.l @(fuel_cut_pointer_table,pc),r3
mov.l @(r0,r3),r2
mov.l @(fuel_cut_shadow,pc),r6
mov #0x4,r1
fuel_map_copy_loop:
mov.w @r2+,r0
mov.w r0,@r6
add 0x2,r6
dt r1
bf fuel_map_copy_loop
mov.l @(fuel_cut_stock_tail,pc),r5
mov #0x2,r1
fuel_tail_copy_loop:
mov.w @r5+,r0
mov.w r0,@r6
add 0x2,r6
dt r1
bf fuel_tail_copy_loop

mov.l @(throttle_stock_cluster,pc),r5
mov.l @(throttle_shadow,pc),r6
.if MS_LIMITER_THROTTLE_UNALIGNED
mov #0xE,r1
throttle_copy_loop:
mov.w @r5+,r2
mov.w r2,@r6
add 0x2,r6
.else
mov #0x7,r1
throttle_copy_loop:
mov.l @r5+,r2
mov.l r2,@r6
add 0x4,r6
.endif
dt r1
bf throttle_copy_loop

mov r4,r0
shll2 r0
mov.l @(throttle_pointer_table,pc),r3
mov.l @(r0,r3),r2
mov.w @r2,r0
mov.l @(throttle_selected_shadow,pc),r5
mov.w r0,@r5
mov.l @(throttle_runtime_scalar,pc),r5
mov.w r0,@r5

mov.l @(selector_state,pc),r5
mov #0x0,r0
mov.b r0,@(0x1,r5)
mov.b r0,@(0x2,r5)
mov.b r0,@(0x3,r5)
mov r5,r6
add 0x4,r6
mov.l r0,@r6
mov.b r4,@r5
ldc r7,sr
rts
nop

.org MS_LIMITER_COMMIT_POOL_ORG
fuel_cut_pointer_table:
.long MS_FUEL_CUT_PTRS
fuel_cut_shadow:
.long MS_FUEL_CUT_SHADOW
fuel_cut_stock_tail:
.long MS_FUEL_CUT_STOCK_TAIL
throttle_stock_cluster:
.long MS_THROTTLE_STOCK_CLUSTER
throttle_shadow:
.long MS_THROTTLE_SHADOW
throttle_pointer_table:
.long MS_THROTTLE_PTRS
throttle_selected_shadow:
.long MS_THROTTLE_SELECTED_SHADOW
throttle_runtime_scalar:
.long MS_THROTTLE_RUNTIME_SCALAR
selector_state:
.long MS_SELECTOR_STATE
