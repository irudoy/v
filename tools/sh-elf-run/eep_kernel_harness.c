/*
 * GNU SH-2E simulator verification harness for the low-ROM 10 FA Serial EEPROM
 * RAM-kernel (tools/hitachi_flasher/eep_kernel/).
 *
 * Runs under sh-elf-run with:
 *   VQ_SH_HIGH_RAM_BASE=0x01000000  (flat alias of 0xFFFF0000..0xFFFFFFFF)
 *   VQ_SH_M95320_BASE=0x01010000    (SCI2 + PCDR.bit4 ST M95320 4 KiB model)
 *
 * Simulator-only elements (documented per repository verification rules):
 *   1. eep_kernel_main_loop() captures post-init CPU/MMIO state after trapa #62
 *      and returns control to the harness instead of looping forever.
 *   2. The linked .vectors image is copied to 0xFFFF8500 so VBR=0xFFFF8504
 *      vector fetches hit the exact linked entry/early-IRQ addresses.
 *   3. Flat high-RAM MMIO does not auto-clear HCAN1 TXPR0 bit 12 after TX, so
 *      send_frame() checks TXPR0==0x1000 after each reply and clears it.
 *
 * None of the tested bytes of eep_kernel_entry.o or eep_kernel.o are altered.
 */

#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "eep_kernel.h"

#define HIGH_RAM_ALIAS 0x01000000UL
#define M95320_BASE    0x01010000UL

#define M95320_ARRAY(off)   (*(volatile uint8_t  *)(uintptr_t)(M95320_BASE + (off)))
#define M95320_CTRL         (*(volatile uint8_t  *)(uintptr_t)(M95320_BASE + 0x1000UL))
#define M95320_BP           (*(volatile uint8_t  *)(uintptr_t)(M95320_BASE + 0x1001UL))
#define M95320_WIP_POLLS    (*(volatile uint8_t  *)(uintptr_t)(M95320_BASE + 0x1002UL))
#define M95320_TEAR_LEN     (*(volatile uint8_t  *)(uintptr_t)(M95320_BASE + 0x1003UL))
#define M95320_STATUS       (*(volatile uint8_t  *)(uintptr_t)(M95320_BASE + 0x1004UL))
#define M95320_WIP_REM      (*(volatile uint8_t  *)(uintptr_t)(M95320_BASE + 0x1005UL))
#define M95320_CS_LOW       (*(volatile uint8_t  *)(uintptr_t)(M95320_BASE + 0x1006UL))
#define M95320_SCI2_SSR     (*(volatile uint8_t  *)(uintptr_t)(M95320_BASE + 0x1007UL))
#define M95320_CNT_WRITE    (*(volatile uint32_t *)(uintptr_t)(M95320_BASE + 0x1008UL))
#define M95320_CNT_READ     (*(volatile uint32_t *)(uintptr_t)(M95320_BASE + 0x100CUL))
#define M95320_CNT_RDSR     (*(volatile uint32_t *)(uintptr_t)(M95320_BASE + 0x1010UL))
#define M95320_CNT_WREN     (*(volatile uint32_t *)(uintptr_t)(M95320_BASE + 0x1014UL))
#define M95320_CNT_WRDI     (*(volatile uint32_t *)(uintptr_t)(M95320_BASE + 0x1018UL))
#define M95320_RESET_CTRL   (*(volatile uint8_t  *)(uintptr_t)(M95320_BASE + 0x101CUL))
#define M95320_INJECT_SSR   (*(volatile uint8_t  *)(uintptr_t)(M95320_BASE + 0x101EUL))

#define CHECK(cond) \
    do { \
        if (!(cond)) { \
            printf("VQ_SH_ELF_EEP_KERNEL status=FAIL line=%u\n", (unsigned)__LINE__); \
            return 1; \
        } \
    } while (0)

extern const uint32_t eep_kernel_header[];
extern uint8_t eep_bss_start[] __asm__("__eep_bss_start");
extern uint8_t eep_bss_end[] __asm__("__eep_bss_end");

static uint32_t g_saved_ctx[11] __attribute__((used)); /* r8..r14, r15, pr, vbr, sr */
static volatile uint32_t g_captured_sr;
static volatile uint32_t g_captured_sp;
static volatile uint32_t g_main_loop_hits;

extern void invoke_trapa62_handoff(void);
extern void restore_from_trapa62(void) __attribute__((noreturn));

/* Exact low-ROM 0x0000156E..0x0000157E handoff trampoline (SR.I=0xE, VBR=0xFFFF8504, trapa #62). */
__asm__(
    ".text\n"
    ".balign 4\n"
    ".global _invoke_trapa62_handoff\n"
    "_invoke_trapa62_handoff:\n"
    "    mov.l   .L_ctx, r0\n"
    "    mov.l   r8, @(0, r0)\n"
    "    mov.l   r9, @(4, r0)\n"
    "    mov.l   r10, @(8, r0)\n"
    "    mov.l   r11, @(12, r0)\n"
    "    mov.l   r12, @(16, r0)\n"
    "    mov.l   r13, @(20, r0)\n"
    "    mov.l   r14, @(24, r0)\n"
    "    mov.l   r15, @(28, r0)\n"
    "    sts     pr, r1\n"
    "    mov.l   r1, @(32, r0)\n"
    "    stc     vbr, r1\n"
    "    mov.l   r1, @(36, r0)\n"
    "    stc     sr, r1\n"
    "    mov.l   r1, @(40, r0)\n"
    "    /* Low-ROM 0x0000156E..0x0000157E: SR.I=0xE, VBR=0xFFFF8504, trapa #62 */\n"
    "    stc     sr, r0\n"
    "    mov.l   .L_ff0f, r1\n"
    "    and     r1, r0\n"
    "    or      #0xe0, r0\n"
    "    ldc     r0, sr\n"
    "    mov.l   .L_vbr_8504, r2\n"
    "    ldc     r2, vbr\n"
    "    trapa   #62\n"
    "    nop\n"
    ".balign 4\n"
    ".global _restore_from_trapa62\n"
    "_restore_from_trapa62:\n"
    "    mov.l   .L_ctx, r0\n"
    "    mov.l   @(36, r0), r1\n"
    "    ldc     r1, vbr\n"
    "    mov.l   @(40, r0), r1\n"
    "    ldc     r1, sr\n"
    "    mov.l   @(32, r0), r1\n"
    "    lds     r1, pr\n"
    "    mov.l   @(0, r0), r8\n"
    "    mov.l   @(4, r0), r9\n"
    "    mov.l   @(8, r0), r10\n"
    "    mov.l   @(12, r0), r11\n"
    "    mov.l   @(16, r0), r12\n"
    "    mov.l   @(20, r0), r13\n"
    "    mov.l   @(24, r0), r14\n"
    "    mov.l   @(28, r0), r15\n"
    "    rts\n"
    "    nop\n"
    ".balign 4\n"
    ".L_ctx:      .long _g_saved_ctx\n"
    ".L_ff0f:     .long 0xFFFFFF0F\n"
    ".L_vbr_8504: .long 0xFFFF8504\n"
);

/* Simulator-only replacement for eep_kernel_loop.c so trapa #62 returns after init. */
void eep_kernel_main_loop(void)
{
    uint32_t cur_sr;
    uint32_t cur_sp;
    __asm__ volatile ("stc sr, %0" : "=r" (cur_sr));
    __asm__ volatile ("mov r15, %0" : "=r" (cur_sp));
    g_captured_sr = cur_sr;
    g_captured_sp = cur_sp;
    g_main_loop_hits++;
    restore_from_trapa62();
}

static uint16_t host_crc16(const uint8_t *data, uint32_t len)
{
    uint16_t crc = 0xFFFFU;
    uint32_t i;
    uint8_t b;
    for (i = 0U; i < len; ++i) {
        crc ^= (uint16_t)data[i];
        for (b = 0U; b < 8U; ++b) {
            if ((crc & 1U) != 0U) {
                crc = (uint16_t)((crc >> 1U) ^ 0x8408U);
            } else {
                crc = (uint16_t)(crc >> 1U);
            }
        }
    }
    return crc;
}

static uint16_t commit_crc16(uint16_t addr, const uint8_t *data, uint8_t len)
{
    uint8_t buf[3U + EEP_PAGE_SIZE];
    buf[0] = (uint8_t)(addr >> 8U);
    buf[1] = (uint8_t)(addr & 0xFFU);
    buf[2] = len;
    memcpy(&buf[3], data, len);
    return host_crc16(buf, (uint32_t)(3U + len));
}

static void reset_m95320_faults(void)
{
    M95320_CTRL = 0U;
    M95320_BP = 0U;
    M95320_WIP_POLLS = 0U;
    M95320_TEAR_LEN = 0U;
    M95320_WIP_REM = 0U;
    M95320_RESET_CTRL = 3U; /* reset EEPROM FSM and SCI2 */
}

static int send_raw_frame(const uint8_t raw_req[8], uint8_t raw_resp[8])
{
    uint8_t i;
    int ret;

    MMIO_HCAN1_TXPR0 = 0x0000U;
    for (i = 0U; i < 8U; ++i) {
        MMIO_HCAN1_MB29_DATA[i] = raw_req[i];
        MMIO_HCAN1_MB28_DATA[i] = 0xEEU;
    }
    MMIO_HCAN1_RXPR0 = HCAN1_MB29_MASK;

    ret = eep_kernel_poll_once();

    /* Verify TX was triggered on MB28 (0x7E8, DLC=8). */
    if ((MMIO_HCAN1_TXPR0 & HCAN1_MB28_MASK) == 0U) {
        return -1;
    }
    if (MMIO_HCAN1_MB28_ID != 0x7E80U || MMIO_HCAN1_MB28_DLC != 0x08U) {
        return -2;
    }
    for (i = 0U; i < 8U; ++i) {
        raw_resp[i] = MMIO_HCAN1_MB28_DATA[i];
    }
    MMIO_HCAN1_TXPR0 = 0x0000U;
    MMIO_HCAN1_RXPR0 = 0x0000U;
    return ret;
}

static int send_pdu(const uint8_t *req_pdu, uint8_t req_len, uint8_t resp_pdu[7], uint8_t *resp_len)
{
    uint8_t raw_req[8];
    uint8_t raw_resp[8];
    uint8_t i;
    int ret;

    if (req_len == 0U || req_len > 7U) {
        return -3;
    }
    memset(raw_req, 0, sizeof(raw_req));
    raw_req[0] = req_len;
    for (i = 0U; i < req_len; ++i) {
        raw_req[1U + i] = req_pdu[i];
    }
    ret = send_raw_frame(raw_req, raw_resp);
    if (ret < 0) {
        return ret;
    }
    /* Verify valid ISO-TP Single Frame response with zero padding. */
    if ((raw_resp[0] & 0xF0U) != 0U || raw_resp[0] == 0U || raw_resp[0] > 7U) {
        return -4;
    }
    for (i = (uint8_t)(1U + raw_resp[0]); i < 8U; ++i) {
        if (raw_resp[i] != 0U) {
            return -5;
        }
    }
    memset(resp_pdu, 0, 7U);
    for (i = 0U; i < raw_resp[0]; ++i) {
        resp_pdu[i] = raw_resp[1U + i];
    }
    if (resp_len != (uint8_t *)0) {
        *resp_len = raw_resp[0];
    }
    return ret;
}

static int arm_write(void)
{
    static const uint8_t req[7] = {
        EEP_CMD_ARM_WRITE, 0x01U, 'W', 'R', 'E', 'N', 0x5AU
    };
    uint8_t resp[7];
    uint8_t rlen = 0U;
    CHECK(send_pdu(req, 7U, resp, &rlen) == 0);
    CHECK(rlen == 3U && resp[0] == (EEP_CMD_ARM_WRITE | EEP_RESP_OFFSET));
    CHECK(resp[1] == EEP_ERR_OK && resp[2] == 1U);
    return 0;
}

static int stage_bytes(uint8_t off, const uint8_t *data, uint8_t len)
{
    uint8_t pos = 0U;
    while (pos < len) {
        uint32_t rem = (uint32_t)len - (uint32_t)pos;
        uint8_t step = (uint8_t)(rem > 4U ? 4U : rem);
        uint8_t req[7] = {EEP_CMD_STAGE_PAGE, (uint8_t)(off + pos), step, 0, 0, 0, 0};
        uint8_t resp[7];
        uint8_t rlen = 0U;
        uint8_t i;
        for (i = 0U; i < step; ++i) {
            req[3U + i] = data[pos + i];
        }
        CHECK(send_pdu(req, (uint8_t)(3U + step), resp, &rlen) == 0);
        CHECK(rlen == 4U && resp[0] == (EEP_CMD_STAGE_PAGE | EEP_RESP_OFFSET));
        CHECK(resp[1] == EEP_ERR_OK && resp[2] == (uint8_t)(off + pos) && resp[3] == step);
        pos = (uint8_t)(pos + step);
    }
    return 0;
}

int main(void)
{
    uint8_t expected[EEP_TOTAL_SIZE];
    uint8_t req[7];
    uint8_t resp[7];
    uint8_t rlen = 0U;
    uint32_t i;
    uint32_t cases = 0U;

    /* ------------------------------------------------------------------ */
    /* 1. Copy linked .vectors (0x400 bytes) to 0xFFFF8500 and test       */
    /*    exact low-ROM 0x154E handoff (SR.I=0xE, VBR=0xFFFF8504, trapa62)*/
    /* ------------------------------------------------------------------ */
    for (i = 0U; i < 256U; ++i) {
        ((volatile uint32_t *)0xFFFF8500UL)[i] = eep_kernel_header[i];
    }

    /* Seed low-ROM 0x258C / 0x154E pre-handoff MMIO state (plus dirty PC4 alt-fn bits 9:8). */
    MMIO_PCIOR = 0x0001U;
    MMIO_PCCR  = 0x0305U;
    MMIO_PCDR  = 0x0001U;
    MMIO_PLIOR = 0x0420U;
    MMIO_PLCRH = 0x00A0U;
    MMIO_PLCRL = 0x0000U;
    MMIO_PLIR  = 0x0080U;
    MMIO_PLDR  = 0x0400U;
    MMIO_INTC_IPRD = 0x00F0U;
    MMIO_INTC_IPRL = 0x000FU;
    MMIO_HCAN1_IMR = 0xFEFDU;
    MMIO_HCAN1_MBIMR0 = 0x8FFFU;
    MMIO_HCAN1_MBIMR1 = 0xFFFFU;
    MMIO_HCAN1_TXPR0 = 0x0000U;
    MMIO_HCAN1_RXPR0 = 0x0000U;
    MMIO_SCI2_SMR = 0x00U;
    MMIO_SCI2_BRR = 0xFFU;
    MMIO_SCI2_SCR = 0x00U;
    MMIO_SCI2_SDCR = 0xF2U;

    /* Poison .eep_bss to prove _eep_kernel_entry zeroes it before init. */
    CHECK((uintptr_t)eep_bss_end > (uintptr_t)eep_bss_start);
    for (i = 0U; i < (uint32_t)((uintptr_t)eep_bss_end - (uintptr_t)eep_bss_start); ++i) {
        eep_bss_start[i] = 0xA5U;
    }

    reset_m95320_faults();
    /* Inject dirty stale RDRF|ORER before entry to prove sci2_configure drains it cleanly. */
    M95320_INJECT_SSR = 0xE4U;
    g_main_loop_hits = 0U;
    invoke_trapa62_handoff();

    CHECK(g_main_loop_hits == 1U);
    CHECK((g_captured_sr & 0x000000F0UL) == 0x000000F0UL);
    CHECK(g_captured_sp <= 0xFFFFBD00UL && g_captured_sp > 0xFFFFBC00UL);

    /* Verify exact Port C / Port L / SCI2 / INTC / HCAN1 post-init state. */
    CHECK(MMIO_PCDR == 0x0015U);
    CHECK(MMIO_PCIOR == 0x0015U);
    CHECK(MMIO_PCCR == 0x0055U);
    CHECK(MMIO_PLIOR == 0x04A0U); /* preserves 0x0420 (WDT PL5) + sets PL7 */
    CHECK(MMIO_PLCRH == 0x00A0U); /* preserves HCAN1 pins untouched */
    CHECK(MMIO_PLCRL == 0x4000U); /* PL7 = SCK2 */
    CHECK(MMIO_PLIR  == 0x0000U); /* bit 7 cleared */
    CHECK(MMIO_SCI2_SMR == 0x80U);
    CHECK(MMIO_SCI2_BRR == 0x01U);
    CHECK(MMIO_SCI2_SDCR == 0xFAU);
    CHECK(MMIO_SCI2_SCR == 0x30U);
    CHECK((MMIO_INTC_IPRD & 0x00F0U) == 0x0000U);
    CHECK((MMIO_INTC_IPRL & 0x000FU) == 0x0000U);
    CHECK(MMIO_HCAN1_IMR == 0xFFFFU);
    CHECK(MMIO_HCAN1_MBIMR0 == 0xFFFFU);
    CHECK(MMIO_HCAN1_MBIMR1 == 0xFFFFU);
    CHECK(MMIO_HCAN1_MB28_ID == 0x7E80U);
    CHECK(MMIO_HCAN1_MB29_ID == 0x7E00U);
    cases++;

    /* ------------------------------------------------------------------ */
    /* 2. Test early priority-15 vector stubs (vec 96, 228..231, 63)      */
    /* ------------------------------------------------------------------ */
    {
        uint32_t old_vbr;
        __asm__ volatile ("stc vbr, %0" : "=r" (old_vbr));
        __asm__ volatile ("ldc %0, vbr" : : "r" (0xFFFF8504UL) : "memory");

        MMIO_ATU_TSR1B = 0x0001U;
        MMIO_ATU_TCNT1B = 0x04E2U;
        __asm__ volatile ("trapa #96" : : : "memory");
        CHECK(MMIO_ATU_TSR1B == 0x0000U);
        CHECK(MMIO_ATU_TCNT1B == 0x0000U);

        MMIO_HCAN1_IMR = 0x0000U;
        MMIO_HCAN1_MBIMR0 = 0x0000U;
        MMIO_HCAN1_MBIMR1 = 0x0000U;
        __asm__ volatile ("trapa #228" : : : "memory");
        CHECK(MMIO_HCAN1_IMR == 0xFFFFU);
        CHECK(MMIO_HCAN1_MBIMR0 == 0xFFFFU);
        CHECK(MMIO_HCAN1_MBIMR1 == 0xFFFFU);

        MMIO_HCAN1_IMR = 0x0000U;
        __asm__ volatile ("trapa #229" : : : "memory");
        CHECK(MMIO_HCAN1_IMR == 0xFFFFU);

        MMIO_HCAN1_IMR = 0x0000U;
        __asm__ volatile ("trapa #230" : : : "memory");
        CHECK(MMIO_HCAN1_IMR == 0xFFFFU);

        MMIO_HCAN1_IMR = 0x0000U;
        __asm__ volatile ("trapa #231" : : : "memory");
        CHECK(MMIO_HCAN1_IMR == 0xFFFFU);

        __asm__ volatile ("trapa #63" : : : "memory");
        __asm__ volatile ("ldc %0, vbr" : : "r" (old_vbr) : "memory");
    }
    cases++;

    /* ------------------------------------------------------------------ */
    /* 3. Test WDT service cadence (TSR1B=1 toggles PLDR.bit5)            */
    /* ------------------------------------------------------------------ */
    MMIO_PLDR = 0x0400U;
    MMIO_ATU_TSR1B = 0x0000U;
    MMIO_ATU_TCNT1B = 0x0123U;
    MMIO_HCAN1_RXPR0 = 0x0000U;
    CHECK(eep_kernel_poll_once() == 0);
    CHECK(MMIO_PLDR == 0x0400U);
    CHECK(MMIO_ATU_TCNT1B == 0x0123U);

    MMIO_ATU_TSR1B = 0x0001U;
    MMIO_ATU_TCNT1B = 0x04E2U;
    CHECK(eep_kernel_poll_once() == 0);
    CHECK(MMIO_ATU_TSR1B == 0x0000U);
    CHECK(MMIO_ATU_TCNT1B == 0x0000U);
    CHECK(MMIO_PLDR == 0x0420U);

    MMIO_ATU_TSR1B = 0x0001U;
    CHECK(eep_kernel_poll_once() == 0);
    CHECK(MMIO_PLDR == 0x0400U);
    cases++;

    /* ------------------------------------------------------------------ */
    /* 3b. Test invalid ISO-TP PCI rejection (0x00, 0x08, 0x10)           */
    /* ------------------------------------------------------------------ */
    {
        uint8_t raw_bad[8] = {0x10U, 0x08U, EEP_CMD_PING, 0, 0, 0, 0, 0};
        uint8_t raw_out[8];
        CHECK(send_raw_frame(raw_bad, raw_out) == 0);
        CHECK(raw_out[0] == 3U && raw_out[1] == 0x7FU && raw_out[3] == EEP_ERR_RANGE);

        raw_bad[0] = 0x00U;
        CHECK(send_raw_frame(raw_bad, raw_out) == 0);
        CHECK(raw_out[0] == 3U && raw_out[1] == 0x7FU && raw_out[3] == EEP_ERR_RANGE);

        raw_bad[0] = 0x08U;
        CHECK(send_raw_frame(raw_bad, raw_out) == 0);
        CHECK(raw_out[0] == 3U && raw_out[1] == 0x7FU && raw_out[3] == EEP_ERR_RANGE);
    }
    cases++;

    /* ------------------------------------------------------------------ */
    /* 4. Seed 4 KiB M95320 array, test PING, READ_SR, READ_CHUNK, CRC16  */
    /* ------------------------------------------------------------------ */
    for (i = 0U; i < EEP_TOTAL_SIZE; ++i) {
        expected[i] = (uint8_t)(((i * 37U) ^ (i >> 4U) ^ 0x5AU) & 0xFFU);
        M95320_ARRAY(i) = expected[i];
    }

    req[0] = EEP_CMD_PING;
    CHECK(send_pdu(req, 1U, resp, &rlen) == 0);
    CHECK(rlen == 7U && resp[0] == 0xE0U && resp[1] == 0x00U);
    CHECK(resp[2] == 'E' && resp[3] == 'E' && resp[4] == 'P');
    CHECK(resp[5] == ((EEP_KERNEL_VER_MAJOR << 4U) | EEP_KERNEL_VER_MINOR));
    CHECK(resp[6] == EEP_FLAG_SCI2_READY); /* write_armed == 0 by default! */
    cases++;

    req[0] = EEP_CMD_READ_SR;
    CHECK(send_pdu(req, 1U, resp, &rlen) == 0);
    CHECK(rlen == 6U && resp[0] == 0xE1U && resp[1] == 0x00U && resp[2] == 0x00U);
    CHECK(M95320_CS_LOW == 0U);
    cases++;

    /* Valid READ_CHUNK (max 5 bytes/SF) at 0x0000, 0x01FE, 0x0FFB (exact end of 4 KiB) */
    {
        static const uint16_t addrs[3] = {0x0000U, 0x01FEU, 0x0FFBU};
        uint32_t k;
        for (k = 0U; k < 3U; ++k) {
            req[0] = EEP_CMD_READ_CHUNK;
            req[1] = 5U;
            req[2] = (uint8_t)(addrs[k] >> 8U);
            req[3] = (uint8_t)(addrs[k] & 0xFFU);
            CHECK(send_pdu(req, 4U, resp, &rlen) == 0);
            CHECK(rlen == 7U && resp[0] == 0xE2U && resp[1] == 5U);
            CHECK(memcmp(&resp[2], &expected[addrs[k]], 5U) == 0);
        }
    }
    /* Invalid READ_CHUNK ranges & truncated PDU */
    {
        const uint8_t bad1[4] = {EEP_CMD_READ_CHUNK, 0U, 0x00U, 0x00U};
        const uint8_t bad2[4] = {EEP_CMD_READ_CHUNK, 6U, 0x00U, 0x00U};
        const uint8_t bad3[4] = {EEP_CMD_READ_CHUNK, 4U, 0x0FU, 0xFDU};
        const uint8_t bad4[2] = {EEP_CMD_READ_CHUNK, 4U};
        CHECK(send_pdu(bad1, 4U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_RANGE);
        CHECK(send_pdu(bad2, 4U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_RANGE);
        CHECK(send_pdu(bad3, 4U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_RANGE);
        CHECK(send_pdu(bad4, 2U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_RANGE);
    }
    cases++;

    /* Full 4 KiB CRC16_RANGE */
    {
        uint16_t want = host_crc16(expected, EEP_TOTAL_SIZE);
        const uint8_t creq[5] = {EEP_CMD_CRC16_RANGE, 0x00U, 0x00U, 0x10U, 0x00U};
        CHECK(send_pdu(creq, 5U, resp, &rlen) == 0);
        CHECK(rlen == 4U && resp[0] == 0xE3U && resp[1] == 0x00U);
        CHECK(resp[2] == (uint8_t)(want >> 8U) && resp[3] == (uint8_t)(want & 0xFFU));
    }
    /* Invalid CRC16_RANGE */
    {
        const uint8_t cbad1[5] = {EEP_CMD_CRC16_RANGE, 0x00U, 0x00U, 0x00U, 0x00U};
        const uint8_t cbad2[5] = {EEP_CMD_CRC16_RANGE, 0x0FU, 0xF0U, 0x00U, 0x20U};
        CHECK(send_pdu(cbad1, 5U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_RANGE);
        CHECK(send_pdu(cbad2, 5U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_RANGE);
    }
    cases++;

    /* ------------------------------------------------------------------ */
    /* 5. Write-gate rejections (default read-only & wrong magic)         */
    /* ------------------------------------------------------------------ */
    {
        uint32_t writes_before = M95320_CNT_WRITE;
        uint32_t wrens_before = M95320_CNT_WREN;
        const uint8_t sreq[7] = {EEP_CMD_STAGE_PAGE, 0U, 4U, 1, 2, 3, 4};
        const uint8_t creq[6] = {EEP_CMD_COMMIT_PAGE, 4U, 0x00U, 0x00U, 0x12U, 0x34U};
        const uint8_t bad_arm[7] = {EEP_CMD_ARM_WRITE, 1U, 'W', 'R', 'E', 'N', 0x00U};
        CHECK(send_pdu(sreq, 7U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_LOCKED);
        CHECK(send_pdu(creq, 6U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_LOCKED);
        CHECK(send_pdu(bad_arm, 7U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_AUTH);
        CHECK(M95320_CNT_WRITE == writes_before);
        CHECK(M95320_CNT_WREN == wrens_before);
    }
    cases++;

    /* ------------------------------------------------------------------ */
    /* 6. Armed writes: validation rejections + full & partial page writes*/
    /* ------------------------------------------------------------------ */
    CHECK(arm_write() == 0);
    {
        const uint8_t ping[1] = {EEP_CMD_PING};
        CHECK(send_pdu(ping, 1U, resp, &rlen) == 0);
        CHECK(rlen == 7U && resp[6] == (EEP_FLAG_WRITE_ARMED | EEP_FLAG_SCI2_READY));
    }
    /* Reject unstaged, cross-page, and bad-CRC commits without touching EEPROM */
    {
        uint8_t page[EEP_PAGE_SIZE];
        uint32_t writes_before = M95320_CNT_WRITE;
        uint16_t crc;
        for (i = 0U; i < EEP_PAGE_SIZE; ++i) {
            page[i] = (uint8_t)(0xC0U + i);
        }
        /* Unstaged commit */
        crc = commit_crc16(0x0000U, page, 32U);
        req[0] = EEP_CMD_COMMIT_PAGE; req[1] = 32U; req[2] = 0; req[3] = 0;
        req[4] = (uint8_t)(crc >> 8U); req[5] = (uint8_t)(crc & 0xFFU);
        CHECK(send_pdu(req, 6U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_NOT_STAGED);

        /* Stage all 32 bytes */
        CHECK(stage_bytes(0U, page, 32U) == 0);

        /* Cross-page boundary rejection (0x001E + 4 crosses 0x0020) */
        crc = commit_crc16(0x001EU, page, 4U);
        req[0] = EEP_CMD_COMMIT_PAGE; req[1] = 4U; req[2] = 0x00U; req[3] = 0x1EU;
        req[4] = (uint8_t)(crc >> 8U); req[5] = (uint8_t)(crc & 0xFFU);
        CHECK(send_pdu(req, 6U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_RANGE);

        /* Bad CRC rejection */
        crc = (uint16_t)(commit_crc16(0x0000U, page, 32U) ^ 0x0001U);
        req[0] = EEP_CMD_COMMIT_PAGE; req[1] = 32U; req[2] = 0x00U; req[3] = 0x00U;
        req[4] = (uint8_t)(crc >> 8U); req[5] = (uint8_t)(crc & 0xFFU);
        CHECK(send_pdu(req, 6U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_CRC);
        CHECK(M95320_CNT_WRITE == writes_before);

        /* Valid 32-byte page write with WIP polling (5 polls) + WDT tick during WIP */
        M95320_WIP_POLLS = 5U;
        MMIO_PLDR = 0x0400U;
        MMIO_ATU_TSR1B = 0x0001U;
        crc = commit_crc16(0x01E0U, page, 32U);
        req[0] = EEP_CMD_COMMIT_PAGE; req[1] = 32U; req[2] = 0x01U; req[3] = 0xE0U;
        req[4] = (uint8_t)(crc >> 8U); req[5] = (uint8_t)(crc & 0xFFU);
        CHECK(send_pdu(req, 6U, resp, &rlen) == 0);
        CHECK(rlen == 6U && resp[0] == 0xE6U && resp[1] == EEP_ERR_OK && resp[2] == 0x01U && resp[3] == 0xE0U && resp[4] == 32U);
        CHECK((resp[5] & (M95320_SR_WIP | M95320_SR_WEL)) == 0U);
        CHECK(MMIO_PLDR == 0x0420U); /* WDT serviced during WIP loop */
        CHECK(M95320_CNT_WRITE == writes_before + 1U);
        memcpy(&expected[0x01E0U], page, 32U);
        for (i = 0U; i < 32U; ++i) {
            CHECK(M95320_ARRAY(0x01E0U + i) == page[i]);
        }

        /* Partial 12-byte unaligned-within-page write at 0x0024..0x002F */
        M95320_WIP_POLLS = 2U;
        for (i = 0U; i < 12U; ++i) {
            page[i] = (uint8_t)(0x70U + i);
        }
        CHECK(stage_bytes(0U, page, 12U) == 0);
        crc = commit_crc16(0x0024U, page, 12U);
        req[0] = EEP_CMD_COMMIT_PAGE; req[1] = 12U; req[2] = 0x00U; req[3] = 0x24U;
        req[4] = (uint8_t)(crc >> 8U); req[5] = (uint8_t)(crc & 0xFFU);
        CHECK(send_pdu(req, 6U, resp, &rlen) == 0 && resp[0] == 0xE6U && resp[1] == EEP_ERR_OK);
        memcpy(&expected[0x0024U], page, 12U);

        /* Full 4 KiB CRC16 matches updated array */
        {
            uint16_t want = host_crc16(expected, EEP_TOTAL_SIZE);
            const uint8_t creq2[5] = {EEP_CMD_CRC16_RANGE, 0x00U, 0x00U, 0x10U, 0x00U};
            CHECK(send_pdu(creq2, 5U, resp, &rlen) == 0 && resp[0] == 0xE3U);
            CHECK(resp[2] == (uint8_t)(want >> 8U) && resp[3] == (uint8_t)(want & 0xFFU));
        }
    }
    cases++;

    /* Disarm re-locks writes */
    {
        const uint8_t disarm[2] = {EEP_CMD_ARM_WRITE, 0x00U};
        const uint8_t sreq[7] = {EEP_CMD_STAGE_PAGE, 0U, 4U, 1, 2, 3, 4};
        CHECK(send_pdu(disarm, 2U, resp, &rlen) == 0 && resp[0] == 0xE4U && resp[2] == 0U);
        CHECK(send_pdu(sreq, 7U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_LOCKED);
    }
    cases++;

    /* ------------------------------------------------------------------ */
    /* 7. M95320 hardware fault injection coverage                        */
    /* ------------------------------------------------------------------ */
    CHECK(arm_write() == 0);
    {
        uint8_t page[EEP_PAGE_SIZE];
        uint16_t crc;
        for (i = 0U; i < EEP_PAGE_SIZE; ++i) {
            page[i] = (uint8_t)(0xE0U ^ i);
        }

        /* 7a. BP1:BP0=1 protects 0x0C00..0x0FFF */
        reset_m95320_faults();
        M95320_BP = 1U;
        CHECK(stage_bytes(0U, page, 16U) == 0);
        crc = commit_crc16(0x0C00U, page, 16U);
        req[0] = EEP_CMD_COMMIT_PAGE; req[1] = 16U; req[2] = 0x0CU; req[3] = 0x00U;
        req[4] = (uint8_t)(crc >> 8U); req[5] = (uint8_t)(crc & 0xFFU);
        CHECK(send_pdu(req, 6U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_PROTECTED);

        /* 7b. Tear-on-write (only first 8 bytes written) caught by read-back verify */
        reset_m95320_faults();
        M95320_CTRL = 0x08U;
        M95320_TEAR_LEN = 8U;
        CHECK(stage_bytes(0U, page, 16U) == 0);
        crc = commit_crc16(0x0FE0U, page, 16U);
        req[0] = EEP_CMD_COMMIT_PAGE; req[1] = 16U; req[2] = 0x0FU; req[3] = 0xE0U;
        req[4] = (uint8_t)(crc >> 8U); req[5] = (uint8_t)(crc & 0xFFU);
        CHECK(send_pdu(req, 6U, resp, &rlen) == 0);
        CHECK(rlen == 6U && resp[0] == 0x7FU && resp[1] == EEP_CMD_COMMIT_PAGE && resp[2] == EEP_ERR_VERIFY);
        CHECK(resp[3] == 8U && resp[4] == expected[0x0FE8U] && resp[5] == page[8]);

        /* 7c. Bus write fault: WREN fails to set WEL */
        reset_m95320_faults();
        M95320_CTRL = 0x02U;
        CHECK(stage_bytes(0U, page, 16U) == 0);
        crc = commit_crc16(0x0000U, page, 16U);
        req[0] = EEP_CMD_COMMIT_PAGE; req[1] = 16U; req[2] = 0x00U; req[3] = 0x00U;
        req[4] = (uint8_t)(crc >> 8U); req[5] = (uint8_t)(crc & 0xFFU);
        CHECK(send_pdu(req, 6U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_WEL);

        /* 7d. Sticky WIP=0xFF timeout */
        reset_m95320_faults();
        M95320_WIP_POLLS = 0xFFU;
        CHECK(stage_bytes(0U, page, 8U) == 0);
        crc = commit_crc16(0x0000U, page, 8U);
        req[0] = EEP_CMD_COMMIT_PAGE; req[1] = 8U; req[2] = 0x00U; req[3] = 0x00U;
        req[4] = (uint8_t)(crc >> 8U); req[5] = (uint8_t)(crc & 0xFFU);
        CHECK(send_pdu(req, 6U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_WIP_TIMEOUT);

        /* 7e. Busy WIP before commit -> ERR_BUSY */
        CHECK(send_pdu(req, 6U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_BUSY);

        /* 7f. SCI2 ORER overrun on clock + self-recovery WITHOUT resetting SCI2 model */
        reset_m95320_faults();
        M95320_CTRL = 0x40U;
        req[0] = EEP_CMD_READ_SR;
        CHECK(send_pdu(req, 1U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_SPI_ORER);
        /* Remove fault injection without resetting SCI2 -> next SPI op must succeed! */
        M95320_CTRL = 0x00U;
        CHECK(send_pdu(req, 1U, resp, &rlen) == 0 && resp[0] == 0xE1U && resp[1] == EEP_ERR_OK);

        /* 7f2. Stale unread RDRF injected between transactions -> self-cleared before next byte */
        M95320_INJECT_SSR = 0xC4U;
        CHECK(send_pdu(req, 1U, resp, &rlen) == 0 && resp[0] == 0xE1U && resp[1] == EEP_ERR_OK);

        /* 7g. SCI2 TEND stall */
        reset_m95320_faults();
        M95320_CTRL = 0x10U;
        req[0] = EEP_CMD_READ_SR;
        CHECK(send_pdu(req, 1U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_SPI_TEND);

        /* 7h. SPI TX stall -> bounded SPI timeout */
        reset_m95320_faults();
        M95320_CTRL = 0x04U;
        req[0] = EEP_CMD_READ_SR;
        CHECK(send_pdu(req, 1U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_SPI_TIMEOUT);
    }
    reset_m95320_faults();
    cases++;

    /* ------------------------------------------------------------------ */
    /* 8. Unknown command & REBOOT (bad magic rejected, valid accepted)   */
    /* ------------------------------------------------------------------ */
    {
        const uint8_t unk[1] = {0x99U};
        const uint8_t rbad[3] = {EEP_CMD_REBOOT, 0x00U, 0x00U};
        const uint8_t rok[3] = {EEP_CMD_REBOOT, 0x5AU, 0xA5U};
        uint32_t wrdi_before = M95320_CNT_WRDI;
        CHECK(send_pdu(unk, 1U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_UNKNOWN_CMD);
        CHECK(send_pdu(rbad, 3U, resp, &rlen) == 0 && resp[0] == 0x7FU && resp[2] == EEP_ERR_AUTH);
        CHECK(send_pdu(rok, 3U, resp, &rlen) == 1); /* EEP_ACTION_REBOOT! */
        CHECK(rlen == 2U && resp[0] == 0xE7U && resp[1] == EEP_ERR_OK);
        CHECK(M95320_CNT_WRDI == wrdi_before + 1U);
    }
    cases++;

    printf(
        "VQ_SH_ELF_EEP_KERNEL status=PASS cases=%lu writes=%lu reads=%lu rdsr=%lu wren=%lu wrdi=%lu\n",
        (unsigned long)cases,
        (unsigned long)M95320_CNT_WRITE,
        (unsigned long)M95320_CNT_READ,
        (unsigned long)M95320_CNT_RDSR,
        (unsigned long)M95320_CNT_WREN,
        (unsigned long)M95320_CNT_WRDI
    );
    return 0;
}
