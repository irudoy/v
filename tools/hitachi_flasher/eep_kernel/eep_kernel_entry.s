/*
 * SH-2E low-ROM 10 FA RAM-kernel vector table and entry trampoline.
 *
 * Image layout at 0xFFFF8500 (14 KiB window 0xFFFF8500..0xFFFFBD00):
 *   +0x000 (0xFFFF8500): big-endian u32 image_len (patched by image builder)
 *   +0x004 (0xFFFF8504): VBR base (255 exception vectors, 0..254)
 *   +0x0FC (0xFFFF85FC): vector 62 (trapa #62) -> _eep_kernel_entry
 *   +0x184 (0xFFFF8684): vector 96 (ATU-II ch1B) -> _eep_early_atu2_isr
 *   +0x394 (0xFFFF8894): vectors 228..231 (HCAN1) -> _eep_early_hcan1_isr
 */

    .section .vectors, "ax"
    .balign 4
    .global _eep_kernel_header
_eep_kernel_header:
    .long 0                     /* +0x000: image_len placeholder */

    /* Vectors 0..61 (VBR + 0*4 .. VBR + 61*4) */
    .rept 62
    .long _eep_safe_rte
    .endr

    /* Vector 62 (VBR + 62*4 = 0xFFFF85FC): trapa #62 launch entry */
    .long _eep_kernel_entry

    /* Vectors 63..95 */
    .rept 33
    .long _eep_safe_rte
    .endr

    /* Vector 96 (VBR + 96*4 = 0xFFFF8684): ATU-II ch1B priority-15 guard */
    .long _eep_early_atu2_isr

    /* Vectors 97..227 */
    .rept 131
    .long _eep_safe_rte
    .endr

    /* Vectors 228..231 (VBR + 228*4 = 0xFFFF8894..0xFFFF88A0): all HCAN1 IRQs */
    .long _eep_early_hcan1_isr
    .long _eep_early_hcan1_isr
    .long _eep_early_hcan1_isr
    .long _eep_early_hcan1_isr

    /* Vectors 232..254 */
    .rept 23
    .long _eep_safe_rte
    .endr

    .section .text.entry, "ax"
    .balign 4
    .global _eep_kernel_entry
    .type _eep_kernel_entry, @function
_eep_kernel_entry:
    /* Mask all maskable interrupts immediately (SR.I[3:0] = 0xF). */
    stc     sr, r0
    or      #0xf0, r0
    ldc     r0, sr

    /* Switch to private kernel stack at top of 14 KiB window. */
    mov.l   .L_stack_top, r15

    /* Zero kernel .bss before entering C code. */
    mov.l   .L_bss_start, r4
    mov.l   .L_bss_end, r5
    mov     #0, r0
.L_zero_bss:
    cmp/hs  r5, r4
    bt      .L_bss_done
    mov.b   r0, @r4
    bra     .L_zero_bss
    add     #1, r4
.L_bss_done:

    mov.l   .L_init, r0
    jsr     @r0
    nop

    mov.l   .L_main_loop, r0
    jsr     @r0
    nop

    .global _eep_kernel_halt_for_wdt
    .type _eep_kernel_halt_for_wdt, @function
_eep_kernel_halt_for_wdt:
    /* Identical to low-ROM 0x0000047A: mask all IRQs and let WDT reset MCU. */
    stc     sr, r0
    or      #0xf0, r0
    ldc     r0, sr
.L_halt_spin:
    bra     .L_halt_spin
    nop

    .balign 4
.L_stack_top:
    .long   0xFFFFBD00
.L_bss_start:
    .long   __eep_bss_start
.L_bss_end:
    .long   __eep_bss_end
.L_init:
    .long   _eep_kernel_init
.L_main_loop:
    .long   _eep_kernel_main_loop
    .size _eep_kernel_entry, . - _eep_kernel_entry

    .balign 4
    .global _eep_safe_rte
    .type _eep_safe_rte, @function
_eep_safe_rte:
    rte
    nop
    .size _eep_safe_rte, . - _eep_safe_rte

    .balign 4
    .global _eep_early_atu2_isr
    .type _eep_early_atu2_isr, @function
_eep_early_atu2_isr:
    /* Acknowledge ATU-II ch1B (read-1-then-write-0 on TSR1B) before SR=0xF0. */
    mov.l   r0, @-r15
    mov.l   r1, @-r15
    mov.l   .L_atu_tsr1b, r1
    mov.w   @r1, r0
    mov     #0, r0
    mov.w   r0, @r1
    mov.l   .L_atu_tcnt1b, r1
    mov.w   r0, @r1
    mov.l   @r15+, r1
    mov.l   @r15+, r0
    rte
    nop
    .balign 4
.L_atu_tsr1b:
    .long   0xFFFFF460
.L_atu_tcnt1b:
    .long   0xFFFFF442
    .size _eep_early_atu2_isr, . - _eep_early_atu2_isr

    .balign 4
    .global _eep_early_hcan1_isr
    .type _eep_early_hcan1_isr, @function
_eep_early_hcan1_isr:
    /* Mask all HCAN1 interrupts if one fires before SR=0xF0. */
    mov.l   r0, @-r15
    mov.l   r1, @-r15
    mov     #-1, r0
    mov.l   .L_hcan_imr, r1
    mov.w   r0, @r1
    mov.l   .L_hcan_mbimr0, r1
    mov.w   r0, @r1
    mov.l   .L_hcan_mbimr1, r1
    mov.w   r0, @r1
    mov.l   @r15+, r1
    mov.l   @r15+, r0
    rte
    nop
    .balign 4
.L_hcan_imr:
    .long   0xFFFFD80A
.L_hcan_mbimr0:
    .long   0xFFFFD850
.L_hcan_mbimr1:
    .long   0xFFFFD852
    .size _eep_early_hcan1_isr, . - _eep_early_hcan1_isr
