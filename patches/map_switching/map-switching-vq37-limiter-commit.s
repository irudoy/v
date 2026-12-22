// Shared VQ37 atomic native limiter commit template (1ND, 1ME3B, 1EK7A, JK78C;
// target bindings supplied via per-target .equ header from
// patches/target_symbols.py).
//
// Input:
//   r4 - requested zero-based slot index
//
// VQ37 uses a native fuel-cut model: two scalar caps followed by independent
// eight-point activation and release curves. The stock state machine reads
// those values through RAM redirects. This transaction copies both native
// fuel-cut containers and the throttle scalar before publishing the selector.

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

mov.l @(fuel_cap_pointer_table,pc),r3
mov.l @(r0,r3),r2
mov.l @(fuel_cap_shadow,pc),r5
mov #0x2,r1
fuel_cap_copy_loop:
mov.w @r2+,r6
mov.w r6,@r5
add 0x2,r5
dt r1
bf fuel_cap_copy_loop

mov.l @(fuel_curve_pointer_table,pc),r3
mov.l @(r0,r3),r2
mov.l @(fuel_curve_shadow,pc),r5
mov #0x10,r1
fuel_curve_copy_loop:
mov.w @r2+,r6
mov.w r6,@r5
add 0x2,r5
dt r1
bf fuel_curve_copy_loop

mov.l @(throttle_pointer_table,pc),r3
mov.l @(r0,r3),r2
mov.w @r2,r0
mov.l @(throttle_selected_shadow,pc),r5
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

.align 4
fuel_cap_pointer_table:
.long MS_VQ37_FUEL_CAP_PTRS
fuel_curve_pointer_table:
.long MS_VQ37_FUEL_CURVE_PTRS
fuel_cap_shadow:
.long MS_VQ37_FUEL_CAP_SHADOW
fuel_curve_shadow:
.long MS_VQ37_FUEL_CURVE_SHADOW
throttle_pointer_table:
.long MS_THROTTLE_PTRS
throttle_selected_shadow:
.long MS_VQ37_THROTTLE_SELECTED_SHADOW
selector_state:
.long MS_SELECTOR_STATE
