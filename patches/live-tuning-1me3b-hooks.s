// Live Tuning (LTCF v1 / Dynamic RamTune) lookup redirect hooks for exact 1ME3B
// (SH7059 VQ37VHR fused interpolation library).
//
// Intercepts all 39 fused interpolation routines via stock caller and MSCF
// adapter literal-pool redirects across three zero-stack ABI classes
// (r0..r3 free scratch on entry; r4..r15, pr, macl strictly preserved except
// redirected pointer arguments):
//   1. 17 explicit 2D routines (0x00140000..0x001401E0):
//      r4 = table_base, r5 = y_axis_base, r6 = x_axis_base, r7 = y_val,
//      @(0,r15) = x_val. Redirects r4, r5, and r6 in one zero-stack pass.
//   2. 9 explicit 1D routines (0x001401E0..0x00140320):
//      r4 = table_base, r5 = axis_base, r6 = input_val.
//      Redirects r4 and r5 in one zero-stack pass.
//   3. 13 implicit 2D/1D r4-only routines (0x00140320..0x00140500):
//      r4 = table_base. Redirects r4 with early exit on match.
//
// Shared RAM contract (1ME3B):
//   0xFFFF1001: scan_limit (u8, 0..16; 0 takes zero-stack fast path)
//   0xFFFF1080: redirect_table (16 entries x 8 B: {u32 rom_addr, u32 ram_addr})

// ---------------------------------------------------------------------------
// 1. Explicit 2D hooks (17 routines + lt_exp2d_common, 0x00140000..0x001401E0)
// ---------------------------------------------------------------------------

.org 0x00140000
lt_exp2d_28ac0:
mov.l @(lt_exp2d_28ac0_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_28ac0_stock:
.long 0x00028AC0

.org 0x00140010
lt_exp2d_28c30:
mov.l @(lt_exp2d_28c30_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_28c30_stock:
.long 0x00028C30

.org 0x00140020
lt_exp2d_28c8c:
mov.l @(lt_exp2d_28c8c_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_28c8c_stock:
.long 0x00028C8C

.org 0x00140030
lt_exp2d_28e10:
mov.l @(lt_exp2d_28e10_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_28e10_stock:
.long 0x00028E10

.org 0x00140040
lt_exp2d_28ff0:
mov.l @(lt_exp2d_28ff0_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_28ff0_stock:
.long 0x00028FF0

.org 0x00140050
lt_exp2d_291dc:
mov.l @(lt_exp2d_291dc_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_291dc_stock:
.long 0x000291DC

.org 0x00140060
lt_exp2d_293d8:
mov.l @(lt_exp2d_293d8_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_293d8_stock:
.long 0x000293D8

.org 0x00140070
lt_exp2d_295f4:
mov.l @(lt_exp2d_295f4_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_295f4_stock:
.long 0x000295F4

.org 0x00140080
lt_exp2d_298b4:
mov.l @(lt_exp2d_298b4_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_298b4_stock:
.long 0x000298B4

.org 0x00140090
lt_exp2d_29ba8:
mov.l @(lt_exp2d_29ba8_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_29ba8_stock:
.long 0x00029BA8

.org 0x001400A0
lt_exp2d_29ec0:
mov.l @(lt_exp2d_29ec0_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_29ec0_stock:
.long 0x00029EC0

.org 0x001400B0
lt_exp2d_2a0b4:
mov.l @(lt_exp2d_2a0b4_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_2a0b4_stock:
.long 0x0002A0B4

.org 0x001400C0
lt_exp2d_2a388:
mov.l @(lt_exp2d_2a388_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_2a388_stock:
.long 0x0002A388

.org 0x001400D0
lt_exp2d_2a6b4:
mov.l @(lt_exp2d_2a6b4_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_2a6b4_stock:
.long 0x0002A6B4

.org 0x001400E0
lt_exp2d_2b3b0:
mov.l @(lt_exp2d_2b3b0_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_2b3b0_stock:
.long 0x0002B3B0

.org 0x001400F0
lt_exp2d_2b5a4:
mov.l @(lt_exp2d_2b5a4_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_2b5a4_stock:
.long 0x0002B5A4

.org 0x00140100
lt_exp2d_2b878:
mov.l @(lt_exp2d_2b878_stock,pc),r3
bra lt_exp2d_common
nop

.align 4
lt_exp2d_2b878_stock:
.long 0x0002B878

.org 0x00140110
lt_exp2d_common:
mov.l @(lt_exp2d_scan_limit,pc),r0
mov.b @r0,r0
extu.b r0,r0
tst r0,r0
bt lt_exp2d_done
mov.l @(lt_exp2d_redirect_table,pc),r1
lt_exp2d_loop:
mov.l @r1,r2
tst r2,r2
bt lt_exp2d_next
cmp/eq r4,r2
bf lt_exp2d_chk_r5
mov.l @(0x4,r1),r4
lt_exp2d_chk_r5:
cmp/eq r5,r2
bf lt_exp2d_chk_r6
mov.l @(0x4,r1),r5
lt_exp2d_chk_r6:
cmp/eq r6,r2
bf lt_exp2d_next
mov.l @(0x4,r1),r6
lt_exp2d_next:
add 0x8,r1
dt r0
bf lt_exp2d_loop
lt_exp2d_done:
jmp @r3
nop

.align 4
lt_exp2d_scan_limit:
.long 0xFFFF1001
lt_exp2d_redirect_table:
.long 0xFFFF1080

// ---------------------------------------------------------------------------
// 2. Explicit 1D hooks (9 routines + lt_exp1d_common, 0x001401E0..0x00140320)
// ---------------------------------------------------------------------------

.org 0x001401E0
lt_exp1d_2ac9c:
mov.l @(lt_exp1d_2ac9c_stock,pc),r3
bra lt_exp1d_common
nop

.align 4
lt_exp1d_2ac9c_stock:
.long 0x0002AC9C

.org 0x001401F0
lt_exp1d_2ad6c:
mov.l @(lt_exp1d_2ad6c_stock,pc),r3
bra lt_exp1d_common
nop

.align 4
lt_exp1d_2ad6c_stock:
.long 0x0002AD6C

.org 0x00140200
lt_exp1d_2aeac:
mov.l @(lt_exp1d_2aeac_stock,pc),r3
bra lt_exp1d_common
nop

.align 4
lt_exp1d_2aeac_stock:
.long 0x0002AEAC

.org 0x00140210
lt_exp1d_2af88:
mov.l @(lt_exp1d_2af88_stock,pc),r3
bra lt_exp1d_common
nop

.align 4
lt_exp1d_2af88_stock:
.long 0x0002AF88

.org 0x00140220
lt_exp1d_2b0d4:
mov.l @(lt_exp1d_2b0d4_stock,pc),r3
bra lt_exp1d_common
nop

.align 4
lt_exp1d_2b0d4_stock:
.long 0x0002B0D4

.org 0x00140230
lt_exp1d_2b1f0:
mov.l @(lt_exp1d_2b1f0_stock,pc),r3
bra lt_exp1d_common
nop

.align 4
lt_exp1d_2b1f0_stock:
.long 0x0002B1F0

.org 0x00140240
lt_exp1d_2bbf8:
mov.l @(lt_exp1d_2bbf8_stock,pc),r3
bra lt_exp1d_common
nop

.align 4
lt_exp1d_2bbf8_stock:
.long 0x0002BBF8

.org 0x00140250
lt_exp1d_2bcd4:
mov.l @(lt_exp1d_2bcd4_stock,pc),r3
bra lt_exp1d_common
nop

.align 4
lt_exp1d_2bcd4_stock:
.long 0x0002BCD4

.org 0x00140260
lt_exp1d_2be20:
mov.l @(lt_exp1d_2be20_stock,pc),r3
bra lt_exp1d_common
nop

.align 4
lt_exp1d_2be20_stock:
.long 0x0002BE20

.org 0x00140270
lt_exp1d_common:
mov.l @(lt_exp1d_scan_limit,pc),r0
mov.b @r0,r0
extu.b r0,r0
tst r0,r0
bt lt_exp1d_done
mov.l @(lt_exp1d_redirect_table,pc),r1
lt_exp1d_loop:
mov.l @r1,r2
tst r2,r2
bt lt_exp1d_next
cmp/eq r4,r2
bf lt_exp1d_chk_r5
mov.l @(0x4,r1),r4
lt_exp1d_chk_r5:
cmp/eq r5,r2
bf lt_exp1d_next
mov.l @(0x4,r1),r5
lt_exp1d_next:
add 0x8,r1
dt r0
bf lt_exp1d_loop
lt_exp1d_done:
jmp @r3
nop

.align 4
lt_exp1d_scan_limit:
.long 0xFFFF1001
lt_exp1d_redirect_table:
.long 0xFFFF1080

// ---------------------------------------------------------------------------
// 3. Implicit 2D/1D r4-only hooks (13 routines + lt_r4_common, 0x00140320..0x00140500)
// ---------------------------------------------------------------------------

.org 0x00140320
lt_r4_288b4:
mov.l @(lt_r4_288b4_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_288b4_stock:
.long 0x000288B4

.org 0x00140330
lt_r4_289a8:
mov.l @(lt_r4_289a8_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_289a8_stock:
.long 0x000289A8

.org 0x00140340
lt_r4_289cc:
mov.l @(lt_r4_289cc_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_289cc_stock:
.long 0x000289CC

.org 0x00140350
lt_r4_2a9a4:
mov.l @(lt_r4_2a9a4_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_2a9a4_stock:
.long 0x0002A9A4

.org 0x00140360
lt_r4_2a9f4:
mov.l @(lt_r4_2a9f4_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_2a9f4_stock:
.long 0x0002A9F4

.org 0x00140370
lt_r4_2aa48:
mov.l @(lt_r4_2aa48_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_2aa48_stock:
.long 0x0002AA48

.org 0x00140380
lt_r4_2aa98:
mov.l @(lt_r4_2aa98_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_2aa98_stock:
.long 0x0002AA98

.org 0x00140390
lt_r4_2aaec:
mov.l @(lt_r4_2aaec_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_2aaec_stock:
.long 0x0002AAEC

.org 0x001403A0
lt_r4_2ab40:
mov.l @(lt_r4_2ab40_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_2ab40_stock:
.long 0x0002AB40

.org 0x001403B0
lt_r4_2ab98:
mov.l @(lt_r4_2ab98_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_2ab98_stock:
.long 0x0002AB98

.org 0x001403C0
lt_r4_2abec:
mov.l @(lt_r4_2abec_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_2abec_stock:
.long 0x0002ABEC

.org 0x001403D0
lt_r4_2ac3c:
mov.l @(lt_r4_2ac3c_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_2ac3c_stock:
.long 0x0002AC3C

.org 0x001403E0
lt_r4_2bba4:
mov.l @(lt_r4_2bba4_stock,pc),r3
bra lt_r4_common
nop

.align 4
lt_r4_2bba4_stock:
.long 0x0002BBA4

.org 0x001403F0
lt_r4_common:
mov.l @(lt_r4_scan_limit,pc),r0
mov.b @r0,r0
extu.b r0,r0
tst r0,r0
bt lt_r4_done
mov.l @(lt_r4_redirect_table,pc),r1
lt_r4_loop:
mov.l @r1,r2
tst r2,r2
bt lt_r4_next
cmp/eq r4,r2
bt lt_r4_match
lt_r4_next:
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
.long 0xFFFF1001
lt_r4_redirect_table:
.long 0xFFFF1080
