// Live Tuning (LTCF v1 / Dynamic RamTune) lookup redirect hooks for exact JK08A.
//
// Intercepts four table/axis lookup families via literal-pool redirects:
//   1. 2D finisher hooks (0x000DA000..0x000DA100): redirect r4 (table_base).
//      Live-in: r0..r5, pr, macl, r8..r15. Free scratch: r6, r7.
//   2. Explicit 2D axis-search hooks (0x000DA100..0x000DA1E0): redirect r0
//      (axis_base). Live-in: r0, r4..r7, pr, r8..r15. Free scratch: r1..r3.
//   3. Explicit 1D wrapper hooks (0x000DA1E0..0x000DA280): redirect r0
//      (axis_base) and @(0,r15) (pushed table_base). Live-in: r0, @(0,r15),
//      r4..r7, pr, r8..r15. Free scratch: r1..r3.
//   4. r4-redirect hooks (0x000DA280..0x000DA300): redirect r4 (table_base).
//      Live-in: r4, r5, pr, r8..r15. Free scratch: r0..r3 (zero stack).
//
// Shared RAM contract:
//   0xFFFF6281: scan_limit (u8, 0..16; 0 takes zero-stack fast path)
//   0xFFFF6300: redirect_table (16 entries x 8 B: {u32 rom_addr, u32 ram_addr})

// ---------------------------------------------------------------------------
// 1. 2D finisher hooks (0x000DA000..0x000DA100)
// ---------------------------------------------------------------------------

.org 0x000DA000
lt_fin_26770:
mov.l @(lt_fin_26770_stock,pc),r7
bra lt_fin_common
nop

.align 4
lt_fin_26770_stock:
.long 0x00026770

.org 0x000DA030
lt_fin_267cc:
mov.l @(lt_fin_267cc_stock,pc),r7
bra lt_fin_common
nop

.align 4
lt_fin_267cc_stock:
.long 0x000267CC

.org 0x000DA050
lt_fin_26848:
mov.l @(lt_fin_26848_stock,pc),r7
bra lt_fin_common
nop

.align 4
lt_fin_26848_stock:
.long 0x00026848

.org 0x000DA070
lt_fin_26b28:
mov.l @(lt_fin_26b28_stock,pc),r7
bra lt_fin_common
nop

.align 4
lt_fin_26b28_stock:
.long 0x00026B28

.org 0x000DA090
lt_fin_268a4:
mov.l @(lt_fin_268a4_stock,pc),r7
bra lt_fin_common
nop

.align 4
lt_fin_268a4_stock:
.long 0x000268A4

.org 0x000DA0B0
lt_fin_common:
mov.l @(lt_fin_scan_limit,pc),r6
mov.b @r6,r6
extu.b r6,r6
tst r6,r6
bt lt_fin_done
mov.l r0,@-r15
mov.l r1,@-r15
mov.l @(lt_fin_redirect_table,pc),r0
lt_fin_loop:
mov.l @r0,r1
cmp/eq r4,r1
bt lt_fin_match
add 0x8,r0
dt r6
bf lt_fin_loop
bra lt_fin_restore
nop
lt_fin_match:
mov.l @(0x4,r0),r4
lt_fin_restore:
mov.l @r15+,r1
mov.l @r15+,r0
lt_fin_done:
jmp @r7
nop

.align 4
lt_fin_scan_limit:
.long 0xFFFF6281
lt_fin_redirect_table:
.long 0xFFFF6300

// ---------------------------------------------------------------------------
// 2. Explicit 2D axis-search hooks (0x000DA100..0x000DA1E0)
// ---------------------------------------------------------------------------

.org 0x000DA100
lt_axis_26944:
mov.l @(lt_axis_26944_stock,pc),r3
bra lt_axis_common
nop

.align 4
lt_axis_26944_stock:
.long 0x00026944

.org 0x000DA118
lt_axis_26984:
mov.l @(lt_axis_26984_stock,pc),r3
bra lt_axis_common
nop

.align 4
lt_axis_26984_stock:
.long 0x00026984

.org 0x000DA130
lt_axis_269c4:
mov.l @(lt_axis_269c4_stock,pc),r3
bra lt_axis_common
nop

.align 4
lt_axis_269c4_stock:
.long 0x000269C4

.org 0x000DA148
lt_axis_26a0c:
mov.l @(lt_axis_26a0c_stock,pc),r3
bra lt_axis_common
nop

.align 4
lt_axis_26a0c_stock:
.long 0x00026A0C

.org 0x000DA160
lt_axis_26b84:
mov.l @(lt_axis_26b84_stock,pc),r3
bra lt_axis_common
nop

.align 4
lt_axis_26b84_stock:
.long 0x00026B84

.org 0x000DA178
lt_axis_26bc4:
mov.l @(lt_axis_26bc4_stock,pc),r3
bra lt_axis_common
nop

.align 4
lt_axis_26bc4_stock:
.long 0x00026BC4

.org 0x000DA190
lt_axis_common:
mov.l @(lt_axis_scan_limit,pc),r1
mov.b @r1,r1
extu.b r1,r1
tst r1,r1
bt lt_axis_done
mov.l r3,@-r15
mov.l @(lt_axis_redirect_table,pc),r2
lt_axis_loop:
mov.l @r2,r3
cmp/eq r0,r3
bt lt_axis_match
add 0x8,r2
dt r1
bf lt_axis_loop
bra lt_axis_restore
nop
lt_axis_match:
mov.l @(0x4,r2),r0
lt_axis_restore:
mov.l @r15+,r3
lt_axis_done:
jmp @r3
nop

.align 4
lt_axis_scan_limit:
.long 0xFFFF6281
lt_axis_redirect_table:
.long 0xFFFF6300

// ---------------------------------------------------------------------------
// 3. Explicit 1D wrapper hooks (0x000DA1E0..0x000DA280)
// ---------------------------------------------------------------------------

.org 0x000DA1E0
lt_1d_26944:
mov.l @(lt_1d_26944_stock,pc),r3
bra lt_1d_common
nop

.align 4
lt_1d_26944_stock:
.long 0x00026944

.org 0x000DA1F8
lt_1d_26984:
mov.l @(lt_1d_26984_stock,pc),r3
bra lt_1d_common
nop

.align 4
lt_1d_26984_stock:
.long 0x00026984

.org 0x000DA210
lt_1d_26b84:
mov.l @(lt_1d_26b84_stock,pc),r3
bra lt_1d_common
nop

.align 4
lt_1d_26b84_stock:
.long 0x00026B84

.org 0x000DA228
lt_1d_common:
mov.l @(lt_1d_scan_limit,pc),r1
mov.b @r1,r1
extu.b r1,r1
tst r1,r1
bt lt_1d_done
mov.l r3,@-r15
mov.l r4,@-r15
mov.l @(0x8,r15),r4
mov.l @(lt_1d_redirect_table,pc),r2
lt_1d_loop:
mov.l @r2,r3
cmp/eq r0,r3
bf lt_1d_check_table
mov.l @(0x4,r2),r0
lt_1d_check_table:
cmp/eq r4,r3
bf lt_1d_next
mov.l @(0x4,r2),r4
mov.l r4,@(0x8,r15)
lt_1d_next:
add 0x8,r2
dt r1
bf lt_1d_loop
mov.l @r15+,r4
mov.l @r15+,r3
lt_1d_done:
jmp @r3
nop

.align 4
lt_1d_scan_limit:
.long 0xFFFF6281
lt_1d_redirect_table:
.long 0xFFFF6300

// ---------------------------------------------------------------------------
// 4. r4-redirect hooks (0x000DA280..0x000DA300)
// ---------------------------------------------------------------------------

.org 0x000DA280
lt_r4_260bc:
mov.l @(lt_r4_260bc_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_260bc_stock:
.long 0x000260BC

.org 0x000DA294
lt_r4_26410:
mov.l @(lt_r4_26410_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_26410_stock:
.long 0x00026410

.org 0x000DA2A8
lt_r4_26388:
mov.l @(lt_r4_26388_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_26388_stock:
.long 0x00026388

.org 0x000DA2BC
lt_r4_26370:
mov.l @(lt_r4_26370_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_26370_stock:
.long 0x00026370

.org 0x000DA2D0
lt_r4_common:
mov.l @(lt_r4_scan_limit,pc),r0
mov.b @r0,r0
extu.b r0,r0
tst r0,r0
bt lt_r4_done
mov.l @(lt_r4_redirect_table,pc),r1
lt_r4_loop:
mov.l @r1,r2
cmp/eq r4,r2
bt lt_r4_match
add 0x8,r1
dt r0
bf lt_r4_loop
lt_r4_done:
jmp @r3
nop
lt_r4_match:
mov.l @(0x4,r1),r4
jmp @r3
nop

.align 4
lt_r4_scan_limit:
.long 0xFFFF6281
lt_r4_redirect_table:
.long 0xFFFF6300
