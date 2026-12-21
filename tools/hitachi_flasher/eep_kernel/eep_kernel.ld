/* Linker script for Hitachi SH7058/SH7059 low-ROM 10 FA Serial EEPROM RAM-kernel.
 * Window: 0xFFFF8500..0xFFFFBD00 (14 KiB).
 *   0xFFFF8500: 4-byte big-endian length header (patched by builder)
 *   0xFFFF8504..0xFFFF88FF: VBR vector table (255 entries, vec[62] @ 0xFFFF85FC)
 *   0xFFFF8900..: .text, .rodata, .data (followed by 20-byte RIPEMD-160 trailer)
 *   ..0xFFFFBD00: .bss + downward kernel stack (SP = 0xFFFFBD00)
 */

OUTPUT_FORMAT("elf32-sh")
OUTPUT_ARCH(sh2e)
ENTRY(_eep_kernel_entry)

/* Production internal ROM base (0x00000000); simulator links its own buffer. */
PROVIDE(__eep_mem_base = 0x00000000);

MEMORY
{
    KRAM (rwx) : ORIGIN = 0xFFFF8500, LENGTH = 0x3800
}

SECTIONS
{
    .vectors 0xFFFF8500 : ALIGN(4)
    {
        KEEP(*(.vectors))
    } > KRAM

    .text : ALIGN(4)
    {
        KEEP(*(.text.entry))
        *(.text .text.*)
        *(.rodata .rodata.*)
    } > KRAM

    .data : ALIGN(4)
    {
        *(.data .data.*)
        . = ALIGN(4);
        __eep_image_end = .;
    } > KRAM

    /* Leave 20 bytes after __eep_image_end for the RIPEMD-160 trailer before .bss. */
    .bss (__eep_image_end + 20) (NOLOAD) : ALIGN(4)
    {
        __eep_bss_start = .;
        *(.eep_bss .eep_bss.*)
        *(.bss .bss.* COMMON)
        . = ALIGN(4);
        __eep_bss_end = .;
    } > KRAM

    /* Require at least 512 bytes of headroom for the downward kernel stack. */
    ASSERT(__eep_bss_end + 0x200 <= 0xFFFFBD00, "EEPROM RAM-kernel exceeds 14 KiB window")
    ASSERT((_eep_kernel_header + 0x0FC) == 0xFFFF85FC, "trapa #62 vector misaligned")

    /DISCARD/ :
    {
        *(.comment)
        *(.eh_frame)
    }
}
