/* Executable SH-2E verification harness for exact JK08A (7MFK) Live Tuning
 * (`LTCF` v1 / Dynamic RamTune).
 *
 * Runs against the exact 5-layer composed ROM image with
 * `VQ_SH_HIGH_RAM_BASE=0x01000000` (zero ROM RAM-literal relocation, zero
 * instruction mutation). All stock 2D/1D/MAF/DFCO/Idle-Ignition wrappers,
 * finishers, axis-search cores, Map Switching adapters + limiter_commit, and
 * CAN Telemetry v3 capture/control/completion execute verbatim from ROM.
 *
 * Dual build modes:
 *   - Default: full functional + coverage matrix (Sections A..D).
 *   - `-DLT_IRQ_ATOM_TEST`: minimal IRQ-boundary atomicity probe (Section E)
 *     for `VQ_SH_IRQ_*` passes on `LT_SCALAR_SET(8)`, `LT_MAP_COMMIT`, and
 *     `LT_WRITE_SMALL`.
 */

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

/* ---------------------------------------------------------------------------
 * Hardware / ROM / RAM addresses (exact JK08A 7MFK, no literal relocation)
 * --------------------------------------------------------------------------- */

/* High RAM/MMIO (0xFFFF0000..0xFFFFFFFF) aliases automatically to 0x01000000. */
#define LT_STATE            0xFFFF6280U
#define LT_SCALAR_SHADOW    0xFFFF62C0U
#define LT_REDIRECT_TABLE   0xFFFF6300U
#define LT_REDIRECT_META    0xFFFF6380U
#define LT_STAGING          0xFFFF63C0U
#define LT_POOL             0xFFFF6400U
#define LT_FUTURE_RAM       0xFFFF6FC0U
#define LT_POOL_SIZE        3008U

/* Control state offsets from LT_STATE (0xFFFF6280). */
#define ST_UNLOCKED         (LT_STATE + 0x00U)
#define ST_SCAN_LIMIT       (LT_STATE + 0x01U)
#define ST_ACTIVE_COUNT     (LT_STATE + 0x02U)
#define ST_PREP_VALID       (LT_STATE + 0x03U)
#define ST_PREP_SLOT        (LT_STATE + 0x04U)
#define ST_PREP_FLAGS       (LT_STATE + 0x05U)
#define ST_STREAM_ACTIVE    (LT_STATE + 0x06U)
#define ST_STREAM_MODE      (LT_STATE + 0x07U)
#define ST_PREP_ROM_ADDR    (LT_STATE + 0x08U)
#define ST_STREAM_POOL_OFF  (LT_STATE + 0x0CU)
#define ST_STREAM_LEN       (LT_STATE + 0x0EU)
#define ST_STREAM_POS       (LT_STATE + 0x10U)
#define ST_STREAM_CRC16     (LT_STATE + 0x12U)
#define ST_STREAM_SEQ       (LT_STATE + 0x14U)
#define ST_RESP_PENDING     (LT_STATE + 0x15U)
#define ST_LT_TX_ACTIVE     (LT_STATE + 0x16U)
#define ST_LT_TX_AGE        (LT_STATE + 0x17U)
#define ST_RESP_OVERRUN     (LT_STATE + 0x18U)
#define ST_ERR_COUNT        (LT_STATE + 0x19U)
#define ST_OVERRUN_COUNT    (LT_STATE + 0x1AU)
#define ST_RESP_WORD0       (LT_STATE + 0x1CU)
#define ST_RESP_WORD1       (LT_STATE + 0x20U)

/* Upstream runtime RAM addresses. */
#define MS_ACTIVE_SLOT      0xFFFF5D00U
#define MS_LIMITER_SHADOW   0xFFFF5D10U
#define MS_THROTTLE_SHADOW  0xFFFF5D28U
#define MS_THROTTLE_MIRROR  0xFFFF1796U
#define LC_BASE_STATE       0xFFFF5D40U
#define CT_STATE            0xFFFF5E00U
#define CT_WATCH_STATE      0xFFFF5EB0U
#define CT_CMD_STATUS       0xFFFF5EB1U
#define RI_STATE            0xFFFF6200U

/* HCAN1 registers (aliased through VQ_SH_HIGH_RAM_BASE). */
#define HCAN_IRR1           0xFFFFD808U
#define HCAN_TXPR1          0xFFFFD820U
#define HCAN_TXCR1          0xFFFFD828U
#define HCAN_TXACK1         0xFFFFD830U
#define HCAN_ABACK1         0xFFFFD838U
#define HCAN_RXPR1          0xFFFFD840U
#define HCAN_RFPR1          0xFFFFD848U
#define HCAN_UMSR1          0xFFFFD858U
#define HCAN_MB26           0xFFFFDC40U
#define HCAN_MB31           0xFFFFDCE0U
#define MB26_MASK           0x0400U
#define MB31_MASK           0x8000U

/* Live Tuning ROM addresses. */
#define LT_CFG_ADDR         0x000DBF00U
#define LT_SCALAR_TBL_ADDR  0x000DBF80U
#define CT_CFG_ADDR         0x000D4E00U

#define LT_R4_260BC         0x000DA280U
#define LT_R4_26410         0x000DA294U
#define LT_STARTUP_WRAPPER  0x000DA300U
#define LT_MAIN_WRAPPER     0x000DA380U
#define LT_SLE1_ISR         0x000DA4C0U
#define LT_MB26_SUBMIT      0x000DA580U
#define LT_CONTROL_DISPATCH 0x000DA600U

/* Stock / upstream ROM entries exercised verbatim. */
#define WARM_REINIT_ENTRY   0x00027C42U
#define FULL_DFCO_ADAPTER   0x000D2480U
#define IDLE_IGN_ADAPTER    0x000D4000U
#define MS_LIMITER_COMMIT   0x000D3660U

/* Stock 2D wrappers. */
#define W2D_26040           0x00026040U
#define W2D_26084           0x00026084U
#define W2D_261F0           0x000261F0U
#define W2D_26230           0x00026230U
#define W2D_26270           0x00026270U
#define W2D_262E0           0x000262E0U
#define W2D_26320           0x00026320U
#define W2D_265F0           0x000265F0U
#define W2D_26660           0x00026660U

/* Stock explicit 1D wrappers (all 9). */
#define W1D_26474           0x00026474U
#define W1D_264A0           0x000264A0U
#define W1D_264CC           0x000264CCU
#define W1D_264F8           0x000264F8U
#define W1D_26524           0x00026524U
#define W1D_26550           0x00026550U
#define W1D_266BC           0x000266BCU
#define W1D_266E8           0x000266E8U
#define W1D_26714           0x00026714U

/* Real stock monotonic axes & non-zero, non-uniform tables in [0x00008200, 0x00020000). */
#define AXIS_U8_4_A         0x000110A8U
#define AXIS_U8_4_B         0x000119A0U
#define AXIS_U8_8_A         0x000119A0U
#define AXIS_U8_16_A        0x000119A0U
#define AXIS_U8_16_B        0x0001238AU
#define AXIS_U16_8_A        0x00013204U
#define AXIS_U16_8_B        0x00013304U
#define AXIS_U16_16_A       0x00013428U
#define AXIS_U16_32_A       0x00014054U
#define TBL_U8_HI_OCT_ROM   0x00009A1AU
#define TBL_U8_HI_DET_ROM   0x00009B1AU
#define TBL_U8_MISS_ROM     0x0000A040U
#define TBL_U8_4X4_ROM      0x0000A100U
#define TBL_U16_CAL_E000    0x0000E000U
#define TBL_U16_TORQ_A_ROM  0x00010B8EU
#define TBL_U16_TORQ_B_ROM  0x00010C8EU
#define MAF_BANK1_ROM       0x00014274U
#define MAF_BANK2_ROM       0x000141F4U
#define DFCO_HOLD_M1_ROM    0x000126E4U
#define DFCO_HOLD_M2_ROM    0x000D3F80U
#define IDLE_IGN_M1_ROM     0x0001219EU
#define IDLE_IGN_M2_ROM     0x000D40A0U

/* Simulator-only stub telemetry block at 0x0100FE00 (aliased at 0xFFFFFE00). */
#define STUB_LOG            0x0100FE00U
#define STUB_MAIN_CALLS     (STUB_LOG + 0x00U)
#define STUB_SLE1_CALLS     (STUB_LOG + 0x04U)
#define STUB_STARTUP_CALLS  (STUB_LOG + 0x08U)
#define STUB_COLD_CALLS     (STUB_LOG + 0x0CU)
#define STUB_WARM_CALLS     (STUB_LOG + 0x10U)
#define STUB_SLE1_REGS      (STUB_LOG + 0x20U) /* 10 longs: r0..r7, pr, r15 */

/* Protocol constants. */
#define OP_HELLO            0x20U
#define OP_UNLOCK           0x21U
#define OP_REVERT_ALL       0x22U
#define OP_MAP_PREP         0x23U
#define OP_MAP_COMMIT       0x24U
#define OP_UNMAP            0x25U
#define OP_WRITE_SMALL      0x26U
#define OP_STREAM_SET       0x27U
#define OP_STREAM_DATA      0x28U
#define OP_STREAM_COMMIT    0x29U
#define OP_SCALAR_SET       0x2AU
#define OP_SCALAR_REVERT    0x2BU
#define OP_READ             0x2CU

#define ST_OK               0U
#define ST_ERR_CRC          1U
#define ST_ERR_OPCODE       2U
#define ST_ERR_LOCKED       3U
#define ST_ERR_ARG          4U
#define ST_ERR_BOUNDS       5U
#define ST_ERR_SLOT_STATE   6U
#define ST_ERR_SEQ          7U
#define ST_ERR_STREAM_CRC   8U
#define ST_ERR_UNAVAILABLE  9U

#define FLAG_COPY_FLASH     0x01U
#define FLAG_AXIS_U8_MONO   0x02U
#define FLAG_AXIS_U16_MONO  0x04U

/* ---------------------------------------------------------------------------
 * Assembly helper ABI (lt_helpers.s)
 * --------------------------------------------------------------------------- */

struct lt_call_args {
    uint32_t entry;
    uint32_t r4;
    uint32_t r5;
    uint32_t r6;
    uint32_t r7;
    uint32_t stack0;
    uint32_t macl_in;
    uint32_t macl_out;
    uint32_t result_r0;
    uint32_t sr_in_mask; /* 0=keep, 1=SR.I=0, 2=SR.I=15 */
    uint32_t sr_out;
    uint32_t regs_ok;
};

extern void lt_invoke_checked(struct lt_call_args *args);
extern void lt_invoke_sle1_probe(uint32_t out_regs[10]);
extern void lt_irq_handler(void);

volatile uint32_t lt_irq_hits = 0U;
volatile uint32_t lt_irq_saved_pc = 0U;
volatile uint32_t lt_irq_saved_sr = 0U;
volatile uint32_t lt_irq_obs[8] = {0U, 0U, 0U, 0U, 0U, 0U, 0U, 0U};

static uint32_t irq_vectors[128] __attribute__((aligned(4)));

/* ---------------------------------------------------------------------------
 * Memory & assertion helpers
 * --------------------------------------------------------------------------- */

static volatile uint8_t *u8p(uint32_t addr) {
    return (volatile uint8_t *)(uintptr_t)addr;
}

static volatile uint16_t *u16p(uint32_t addr) {
    return (volatile uint16_t *)(uintptr_t)addr;
}

static volatile uint32_t *u32p(uint32_t addr) {
    return (volatile uint32_t *)(uintptr_t)addr;
}

static uint32_t cases_passed = 0U;

static void fail(const char *label, uint32_t actual, uint32_t expected) {
    printf("VQ_SH_ELF_LIVE_TUNING status=FAIL case=%s actual=0x%08lx expected=0x%08lx\n",
           label, (unsigned long)actual, (unsigned long)expected);
    exit(1);
}

#define CHECK_EQ(label, got, exp) do { \
    uint32_t _g = (uint32_t)(got); \
    uint32_t _e = (uint32_t)(exp); \
    if (_g != _e) fail((label), _g, _e); \
    cases_passed++; \
} while (0)

static uint16_t crc16_update(uint16_t crc, const uint8_t *data, uint32_t len) {
    uint32_t i;
    int bit;
    for (i = 0U; i < len; ++i) {
        crc ^= (uint16_t)((uint16_t)data[i] << 8);
        for (bit = 0; bit < 8; ++bit) {
            if (crc & 0x8000U) {
                crc = (uint16_t)((crc << 1) ^ 0x1021U);
            } else {
                crc = (uint16_t)(crc << 1);
            }
        }
    }
    return crc;
}

static uint16_t crc16_ccitt(const uint8_t *data, uint32_t len) {
    return crc16_update(0xFFFFU, data, len);
}

static void build_frame(
    uint8_t op, uint8_t a0, uint8_t a1, uint8_t a2, uint8_t a3, uint8_t a4,
    uint32_t *w0, uint32_t *w1)
{
    uint8_t buf[6];
    uint16_t crc;
    buf[0] = op;
    buf[1] = a0;
    buf[2] = a1;
    buf[3] = a2;
    buf[4] = a3;
    buf[5] = a4;
    crc = crc16_ccitt(buf, 6U);
    *w0 = ((uint32_t)op << 24) | ((uint32_t)a0 << 16)
        | ((uint32_t)a1 << 8) | (uint32_t)a2;
    *w1 = ((uint32_t)a3 << 24) | ((uint32_t)a4 << 16) | (uint32_t)crc;
}

static void verify_reply_crc_and_decode(
    const char *label, uint32_t rw0, uint32_t rw1,
    uint8_t expect_op, uint8_t expect_status, uint32_t *data32_out)
{
    uint8_t buf[6];
    uint16_t calc_crc;
    uint16_t got_crc = (uint16_t)(rw1 & 0xFFFFU);
    uint8_t got_op = (uint8_t)(rw0 >> 24);
    uint8_t got_st = (uint8_t)((rw0 >> 16) & 0xFFU);
    uint32_t data32 = ((rw0 & 0xFFFFU) << 16) | (rw1 >> 16);

    buf[0] = got_op;
    buf[1] = got_st;
    buf[2] = (uint8_t)((rw0 >> 8) & 0xFFU);
    buf[3] = (uint8_t)(rw0 & 0xFFU);
    buf[4] = (uint8_t)((rw1 >> 24) & 0xFFU);
    buf[5] = (uint8_t)((rw1 >> 16) & 0xFFU);
    calc_crc = crc16_ccitt(buf, 6U);

    CHECK_EQ(label, got_crc, calc_crc);
    CHECK_EQ(label, got_op, (uint32_t)(expect_op | 0x80U));
    CHECK_EQ(label, got_st, expect_status);
    if (data32_out != NULL) {
        *data32_out = data32;
    }
}

static uint32_t dispatch_raw(
    const char *label, uint32_t w0, uint32_t w1,
    uint8_t expect_op, uint8_t expect_status, uint32_t sr_mode)
{
    struct lt_call_args a;
    uint32_t data32 = 0U;

    *u8p(ST_RESP_PENDING) = 0U;
    a.entry = LT_CONTROL_DISPATCH;
    a.r4 = w0;
    a.r5 = w1;
    a.r6 = 0U;
    a.r7 = 0U;
    a.stack0 = 0U;
    a.macl_in = 0x13579BDFU;
    a.macl_out = 0U;
    a.result_r0 = 0U;
    a.sr_in_mask = sr_mode;
    a.sr_out = 0U;
    a.regs_ok = 0U;
    lt_invoke_checked(&a);

    CHECK_EQ(label, a.regs_ok, 1U);
    if (sr_mode == 1U) {
        CHECK_EQ(label, (a.sr_out & 0xF0U), 0U);
    } else if (sr_mode == 2U) {
        CHECK_EQ(label, (a.sr_out & 0xF0U), 0xF0U);
    }
    CHECK_EQ(label, *u8p(ST_RESP_PENDING), 1U);
    verify_reply_crc_and_decode(
        label, *u32p(ST_RESP_WORD0), *u32p(ST_RESP_WORD1),
        expect_op, expect_status, &data32);
    *u8p(ST_RESP_PENDING) = 0U;
    return data32;
}

static uint32_t dispatch_cmd(
    const char *label,
    uint8_t op, uint8_t a0, uint8_t a1, uint8_t a2, uint8_t a3, uint8_t a4,
    uint8_t expect_status)
{
    uint32_t w0, w1;
    build_frame(op, a0, a1, a2, a3, a4, &w0, &w1);
    return dispatch_raw(label, w0, w1, op, expect_status, 2U);
}

static uint32_t session_key(void) {
    return *u32p(LT_CFG_ADDR + 0x10U);
}

static void unlock_session(const char *label) {
    uint32_t k = session_key();
    (void)dispatch_cmd(
        label, OP_UNLOCK,
        (uint8_t)(k >> 24), (uint8_t)(k >> 16),
        (uint8_t)(k >> 8), (uint8_t)k, 0U, ST_OK);
}

static void setup_vbr(void) {
    uint32_t i;
    for (i = 0U; i < 128U; ++i) {
        irq_vectors[i] = 0U;
    }
    irq_vectors[0x40] = LT_SLE1_ISR;
    irq_vectors[80] = (uint32_t)(uintptr_t)&lt_irq_handler;
    __asm__ volatile ("ldc %0,vbr\n\tnop" : : "r" (irq_vectors) : "memory");
}

/* ===========================================================================
 * IRQ-boundary atomicity probe mode (-DLT_IRQ_ATOM_TEST)
 * =========================================================================== */
#ifdef LT_IRQ_ATOM_TEST

int main(void) {
    uint32_t w0, w1;

    setup_vbr();

    /* Reset LT RAM cleanly via lt_startup_wrapper. */
    {
        struct lt_call_args a = {0};
        a.entry = LT_STARTUP_WRAPPER;
        lt_invoke_checked(&a);
        CHECK_EQ("irq_startup_regs", a.regs_ok, 1U);
    }

    unlock_session("irq_unlock");

    /* 1. LT_SCALAR_SET(8) atomic mirror: 0xFFFF5D28 == 0xFFFF1796. */
    *u16p(MS_THROTTLE_SHADOW) = 0x1111U;
    *u16p(MS_THROTTLE_MIRROR) = 0x1111U;
    lt_irq_hits = 0U;
    build_frame(OP_SCALAR_SET, 8U, 8U, 0x23U, 0x45U, 0x87U, &w0, &w1);
    (void)dispatch_raw("irq_scalar8", w0, w1, OP_SCALAR_SET, ST_OK, 1U);
    CHECK_EQ("irq_s8_final_sh", *u16p(MS_THROTTLE_SHADOW), 0x2345U);
    CHECK_EQ("irq_s8_final_mr", *u16p(MS_THROTTLE_MIRROR), 0x2345U);
    if (lt_irq_hits != 0U) {
        CHECK_EQ("irq_s8_hits", lt_irq_hits, 1U);
        CHECK_EQ("irq_s8_obs_sh", lt_irq_obs[0], 0x2345U);
        CHECK_EQ("irq_s8_obs_mr", lt_irq_obs[1], 0x2345U);
        CHECK_EQ("irq_s8_saved_sr_unmasked", lt_irq_saved_sr & 0xF0U, 0U);
        printf("VQ_SH_ELF_LT_IRQ_ATOM status=PASS target=scalar8 hits=%lu "
               "saved_pc=%08lx saved_sr=%08lx sh=%04lx mr=%04lx\n",
               (unsigned long)lt_irq_hits, (unsigned long)lt_irq_saved_pc,
               (unsigned long)lt_irq_saved_sr, (unsigned long)lt_irq_obs[0],
               (unsigned long)lt_irq_obs[1]);
        return 0;
    }

    /* 2. LT_MAP_COMMIT atomic publication of redirect_table + meta + scan_limit. */
    lt_irq_hits = 0U;
    (void)dispatch_cmd("irq_mp", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0x00U, FLAG_COPY_FLASH, ST_OK);
    build_frame(OP_MAP_COMMIT, 0U, 0x00U, 0x00U, 0x00U, 0x10U, &w0, &w1);
    (void)dispatch_raw("irq_mc", w0, w1, OP_MAP_COMMIT, ST_OK, 1U);
    if (lt_irq_hits != 0U) {
        CHECK_EQ("irq_mc_hits", lt_irq_hits, 1U);
        CHECK_EQ("irq_mc_rom", lt_irq_obs[2], 0x0000A000U);
        CHECK_EQ("irq_mc_ram", lt_irq_obs[3], LT_POOL);
        CHECK_EQ("irq_mc_meta", lt_irq_obs[4], 0x00100101U); /* len=16, flags=1, gen=1 */
        CHECK_EQ("irq_mc_scan", (lt_irq_obs[5] >> 16) & 0xFFU, 1U);
        CHECK_EQ("irq_mc_cnt", (lt_irq_obs[5] >> 8) & 0xFFU, 1U);
        CHECK_EQ("irq_mc_saved_sr_unmasked", lt_irq_saved_sr & 0xF0U, 0U);
        printf("VQ_SH_ELF_LT_IRQ_ATOM status=PASS target=map_commit hits=%lu "
               "saved_pc=%08lx saved_sr=%08lx rom=%08lx ram=%08lx\n",
               (unsigned long)lt_irq_hits, (unsigned long)lt_irq_saved_pc,
               (unsigned long)lt_irq_saved_sr, (unsigned long)lt_irq_obs[2],
               (unsigned long)lt_irq_obs[3]);
        return 0;
    }

    /* 3. LT_WRITE_SMALL u16 atomic write. */
    *u16p(LT_POOL) = 0x0000U;
    lt_irq_hits = 0U;
    build_frame(OP_WRITE_SMALL, 0x00U, 0x01U, 0x09U, 0xABU, 0xCDU, &w0, &w1);
    (void)dispatch_raw("irq_ws", w0, w1, OP_WRITE_SMALL, ST_OK, 1U);
    if (lt_irq_hits != 0U) {
        CHECK_EQ("irq_ws_hits", lt_irq_hits, 1U);
        CHECK_EQ("irq_ws_val", lt_irq_obs[6], 0xABCDU);
        CHECK_EQ("irq_ws_saved_sr_unmasked", lt_irq_saved_sr & 0xF0U, 0U);
        printf("VQ_SH_ELF_LT_IRQ_ATOM status=PASS target=write_small hits=%lu "
               "saved_pc=%08lx saved_sr=%08lx val=%04lx\n",
               (unsigned long)lt_irq_hits, (unsigned long)lt_irq_saved_pc,
               (unsigned long)lt_irq_saved_sr, (unsigned long)lt_irq_obs[6]);
        return 0;
    }

    fail("irq_never_fired", lt_irq_hits, 1U);
    return 1;
}

#else /* !LT_IRQ_ATOM_TEST */

static void fail_ne(const char *label, uint32_t actual, uint32_t forbidden) {
    printf("VQ_SH_ELF_LIVE_TUNING status=FAIL case=%s actual=0x%08lx forbidden=0x%08lx\n",
           label, (unsigned long)actual, (unsigned long)forbidden);
    exit(1);
}

#define CHECK_NE(label, got, forbidden) do { \
    uint32_t _g = (uint32_t)(got); \
    uint32_t _f = (uint32_t)(forbidden); \
    if (_g == _f) fail_ne((label), _g, _f); \
    cases_passed++; \
} while (0)

static void fill_bytes(uint32_t addr, uint32_t len, uint8_t val) {
    uint32_t i;
    for (i = 0U; i < len; ++i) {
        *u8p(addr + i) = val;
    }
}

static void map_slot_flash(
    const char *label, uint8_t slot, uint32_t rom_addr,
    uint8_t flags, uint16_t pool_off, uint16_t len)
{
    (void)dispatch_cmd(
        label, OP_MAP_PREP, slot,
        (uint8_t)(rom_addr >> 16), (uint8_t)(rom_addr >> 8),
        (uint8_t)rom_addr, flags, ST_OK);
    (void)dispatch_cmd(
        label, OP_MAP_COMMIT, slot,
        (uint8_t)(pool_off >> 8), (uint8_t)pool_off,
        (uint8_t)(len >> 8), (uint8_t)len, ST_OK);
}

/* ===========================================================================
 * Section A: 5-layer composed startup (lt -> ri -> ct -> lc -> ms)
 * =========================================================================== */

static void verify_lt_ram_reset_and_scalars(const char *tag) {
    uint32_t i;

    /* 0xFFFF6280..0xFFFF62BF control state zeroed. */
    for (i = 0U; i < 64U; ++i) {
        CHECK_EQ(tag, *u8p(LT_STATE + i), 0U);
    }
    /* Direct scalars 0..6 seeded byte-for-byte from Flash descriptor table. */
    for (i = 0U; i < 7U; ++i) {
        uint32_t rec = LT_SCALAR_TBL_ADDR + i * 8U;
        uint32_t rom_addr = *u32p(rec);
        uint8_t sh_off = *u8p(rec + 4U);
        uint8_t total = *u8p(rec + 5U);
        uint8_t j;
        for (j = 0U; j < total; ++j) {
            CHECK_EQ(tag, *u8p(LT_SCALAR_SHADOW + sh_off + j), *u8p(rom_addr + j));
        }
    }
    /* Reserved scalar shadow tail +0x12..+0x3F zeroed. */
    for (i = 0x12U; i < 0x40U; ++i) {
        CHECK_EQ(tag, *u8p(LT_SCALAR_SHADOW + i), 0U);
    }
    /* Redirect table (128 B) + meta (64 B) + staging (64 B) + pool (3008 B) zeroed. */
    for (i = 0U; i < 128U + 64U + 64U + LT_POOL_SIZE; ++i) {
        CHECK_EQ(tag, *u8p(LT_REDIRECT_TABLE + i), 0U);
    }
    /* Future RAM reserve 0xFFFF6FC0..0xFFFF6FFF UNTOUCHED! */
    CHECK_EQ(tag, *u32p(LT_FUTURE_RAM), 0xDEADBEEFU);
    CHECK_EQ(tag, *u32p(LT_FUTURE_RAM + 0x3CU), 0xCAFEBABEU);
}

static void test_section_a_startup(void) {
    struct lt_call_args a = {0};

    fill_bytes(STUB_LOG, 64U, 0U);

    /* 1. Cold boot (PR != 0x00027C4C). */
    fill_bytes(LT_STATE, 3392U, 0xA5U);
    *u32p(LT_FUTURE_RAM) = 0xDEADBEEFU;
    *u32p(LT_FUTURE_RAM + 0x3CU) = 0xCAFEBABEU;
    fill_bytes(RI_STATE, 64U, 0x33U);
    fill_bytes(CT_STATE, 64U, 0x44U);
    fill_bytes(LC_BASE_STATE, 44U, 0x55U);
    *u8p(MS_ACTIVE_SLOT) = 3U;

    a.entry = LT_STARTUP_WRAPPER;
    lt_invoke_checked(&a);
    CHECK_EQ("cold_regs", a.regs_ok, 1U);
    CHECK_EQ("cold_stock_init", *u32p(STUB_STARTUP_CALLS), 1U);
    CHECK_EQ("cold_boot_stub", *u32p(STUB_COLD_CALLS), 1U);
    CHECK_EQ("cold_warm_skipped", *u32p(STUB_WARM_CALLS), 0U);
    CHECK_EQ("cold_ms_slot0", *u8p(MS_ACTIVE_SLOT), 0U);
    CHECK_EQ("cold_ri_cleared", *u8p(RI_STATE), 0U);
    CHECK_EQ("cold_ct_cleared", *u8p(CT_STATE), 0U);
    CHECK_EQ("cold_lc_cleared", *u8p(LC_BASE_STATE), 0U);
    CHECK_EQ("cold_thr_mirror", *u16p(MS_THROTTLE_MIRROR), *u16p(MS_THROTTLE_SHADOW));
    verify_lt_ram_reset_and_scalars("cold_reset");

    /* 2. Warm operational reinit via real stock 0x00027C42 (PR == 0x00027C4C). */
    fill_bytes(LT_STATE, 3392U, 0x5AU);
    *u8p(MS_ACTIVE_SLOT) = 3U;

    a.entry = WARM_REINIT_ENTRY;
    lt_invoke_checked(&a);
    CHECK_EQ("warm_regs", a.regs_ok, 1U);
    CHECK_EQ("warm_stock_init", *u32p(STUB_STARTUP_CALLS), 2U);
    CHECK_EQ("warm_cold_unchanged", *u32p(STUB_COLD_CALLS), 1U);
    CHECK_EQ("warm_stub_called", *u32p(STUB_WARM_CALLS), 1U);
    CHECK_EQ("warm_ms_slot3", *u8p(MS_ACTIVE_SLOT), 3U);
    verify_lt_ram_reset_and_scalars("warm_reset");
}

/* ===========================================================================
 * Section B: All 22 redirection hooks on REAL stock JK08A wrappers
 * =========================================================================== */

static uint32_t call_2d_5(
    const char *label, uint32_t entry, uint32_t tbl,
    uint32_t y_axis, uint32_t x_axis, uint32_t y_val, uint32_t x_val,
    int check_macl)
{
    struct lt_call_args a = {0};
    a.entry = entry;
    a.r4 = tbl;
    a.r5 = y_axis;
    a.r6 = x_axis;
    a.r7 = y_val;
    a.stack0 = x_val;
    a.macl_in = 0x5A3C96E1U;
    lt_invoke_checked(&a);
    CHECK_EQ(label, a.regs_ok, 1U);
    if (check_macl) {
        CHECK_EQ(label, a.macl_out, a.macl_in);
    }
    return a.result_r0;
}

static uint32_t call_3(
    const char *label, uint32_t entry, uint32_t r4, uint32_t r5, uint32_t r6,
    int check_macl)
{
    struct lt_call_args a = {0};
    a.entry = entry;
    a.r4 = r4;
    a.r5 = r5;
    a.r6 = r6;
    a.macl_in = 0x42138765U;
    lt_invoke_checked(&a);
    CHECK_EQ(label, a.regs_ok, 1U);
    if (check_macl) {
        CHECK_EQ(label, a.macl_out, a.macl_in);
    }
    return a.result_r0;
}

static void reset_hooks_unlocked(void) {
    struct lt_call_args a = {0};
    a.entry = LT_STARTUP_WRAPPER;
    lt_invoke_checked(&a);
    CHECK_EQ("reset_hooks_regs", a.regs_ok, 1U);
    unlock_session("reset_hooks_unlock");
}

static void test_section_b_2d_finishers_and_axes(void) {
    uint32_t r, c, stock_val, live_val;

    /* --- 1. 0x26040 -> lt_fin_26770 (implicit 8x8 u8) --- */
    reset_hooks_unlocked();
    stock_val = call_3("w26040_stock", W2D_26040, TBL_U8_HI_OCT_ROM, 0x40U, 0x40U, 1) & 0xFFU;
    CHECK_NE("w26040_stock_nz", stock_val, 0U);
    map_slot_flash("w26040_map", 0U, TBL_U8_HI_OCT_ROM, FLAG_COPY_FLASH, 0U, 64U);
    /* Identical RAM copy matches stock bit-exact. */
    CHECK_EQ("w26040_copy_parity",
             call_3("w26040_cp", W2D_26040, TBL_U8_HI_OCT_ROM, 0x40U, 0x40U, 1) & 0xFFU,
             stock_val);
    /* Mutate RAM table uniformly to 0x55 -> returns 0x55 != stock_val. */
    fill_bytes(LT_POOL, 64U, 0x55U);
    live_val = call_3("w26040_lv", W2D_26040, TBL_U8_HI_OCT_ROM, 0x40U, 0x40U, 1) & 0xFFU;
    CHECK_EQ("w26040_live", live_val, 0x55U);
    CHECK_NE("w26040_live_ne_stock", live_val, stock_val);
    /* Unmapped table while scan_limit > 0 exercises lt_fin_common miss loop. */
    stock_val = call_3("w26040_miss_call", W2D_26040, TBL_U8_MISS_ROM, 0x40U, 0x40U, 1) & 0xFFU;
    CHECK_NE("w26040_miss_nz", stock_val, 0U);
    (void)dispatch_cmd("w26040_unmap", OP_UNMAP, 0U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("w26040_miss_parity",
             call_3("w26040_miss_st", W2D_26040, TBL_U8_MISS_ROM, 0x40U, 0x40U, 1) & 0xFFU,
             stock_val);

    /* --- 2. 0x26084 -> lt_axis_26944 (Y & X, reuses r7, preserves r6!) + lt_fin_26770 --- */
    reset_hooks_unlocked();
    stock_val = call_2d_5("w26084_st", W2D_26084, TBL_U8_4X4_ROM, AXIS_U8_4_A, AXIS_U8_4_B, 56U, 9U, 1) & 0xFFU;
    CHECK_NE("w26084_st_nz", stock_val, 0U);
    map_slot_flash("w26084_map_tbl", 0U, TBL_U8_4X4_ROM, FLAG_COPY_FLASH, 0U, 16U);
    CHECK_EQ("w26084_copy_parity",
             call_2d_5("w26084_cp", W2D_26084, TBL_U8_4X4_ROM, AXIS_U8_4_A, AXIS_U8_4_B, 56U, 9U, 1) & 0xFFU,
             stock_val);
    /* Fill 4x4 RAM table with row*0x10 + col. */
    for (r = 0U; r < 4U; ++r) {
        for (c = 0U; c < 4U; ++c) {
            *u8p(LT_POOL + r * 4U + c) = (uint8_t)((r << 4) | c);
        }
    }
    /* Stock axes: AXIS_U8_4_A=[54,56,61,120], AXIS_U8_4_B=[6,9,12,15]. */
    live_val = call_2d_5("w26084_to", W2D_26084, TBL_U8_4X4_ROM, AXIS_U8_4_A, AXIS_U8_4_B, 61U, 12U, 1) & 0xFFU;
    CHECK_EQ("w26084_tbl_only", live_val, 0x22U);
    CHECK_NE("w26084_live_ne_stock", live_val, stock_val);
    /* Redirect Y-axis to [10, 20, 30, 40] (slot 1 @ pool+0x20): proves r6 & r7 survive! */
    *u8p(LT_POOL + 0x20U) = 10U; *u8p(LT_POOL + 0x21U) = 20U;
    *u8p(LT_POOL + 0x22U) = 30U; *u8p(LT_POOL + 0x23U) = 40U;
    map_slot_flash("w26084_map_y", 1U, AXIS_U8_4_A, FLAG_AXIS_U8_MONO, 0x20U, 4U);
    CHECK_EQ("w26084_y_redirect_r6r7",
             call_2d_5("w26084_yr", W2D_26084, TBL_U8_4X4_ROM, AXIS_U8_4_A, AXIS_U8_4_B, 30U, 9U, 1) & 0xFFU,
             0x21U);
    /* Redirect X-axis to [100, 110, 120, 130] (slot 2 @ pool+0x30). */
    *u8p(LT_POOL + 0x30U) = 100U; *u8p(LT_POOL + 0x31U) = 110U;
    *u8p(LT_POOL + 0x32U) = 120U; *u8p(LT_POOL + 0x33U) = 130U;
    map_slot_flash("w26084_map_x", 2U, AXIS_U8_4_B, FLAG_AXIS_U8_MONO, 0x30U, 4U);
    CHECK_EQ("w26084_xy_redirect",
             call_2d_5("w26084_xyr", W2D_26084, TBL_U8_4X4_ROM, AXIS_U8_4_A, AXIS_U8_4_B, 40U, 120U, 1) & 0xFFU,
             0x32U);

    /* --- 3. 0x261F0 -> lt_axis_269c4 (Y u8<<2) + lt_axis_26944 (X u8) + lt_fin_26770 --- */
    reset_hooks_unlocked();
    stock_val = call_2d_5("w261f0_st", W2D_261F0, TBL_U8_HI_OCT_ROM, AXIS_U8_16_A, AXIS_U8_16_B, 48U, 24U, 1) & 0xFFU;
    CHECK_NE("w261f0_st_nz", stock_val, 0U);
    map_slot_flash("w261f0_tbl", 0U, TBL_U8_HI_OCT_ROM, FLAG_COPY_FLASH, 0x000U, 256U);
    CHECK_EQ("w261f0_cp",
             call_2d_5("w261f0_cp", W2D_261F0, TBL_U8_HI_OCT_ROM, AXIS_U8_16_A, AXIS_U8_16_B, 48U, 24U, 1) & 0xFFU,
             stock_val);
    for (r = 0U; r < 16U; ++r) {
        for (c = 0U; c < 16U; ++c) {
            *u8p(LT_POOL + r * 16U + c) = (uint8_t)((r << 4) | c);
        }
    }
    for (r = 0U; r < 16U; ++r) {
        *u8p(LT_POOL + 0x100U + r) = (uint8_t)((r + 1U) * 10U); /* 10..160 */
        *u8p(LT_POOL + 0x120U + r) = (uint8_t)((r + 1U) * 5U);  /* 5..80 */
    }
    map_slot_flash("w261f0_y", 1U, AXIS_U8_16_A, FLAG_AXIS_U8_MONO, 0x100U, 16U);
    map_slot_flash("w261f0_x", 2U, AXIS_U8_16_B, FLAG_AXIS_U8_MONO, 0x120U, 16U);
    /* y = 40 << 2 = 160 -> idx 3; x = 25 -> idx 4 -> cell 0x34. */
    live_val = call_2d_5("w261f0_lv", W2D_261F0, TBL_U8_HI_OCT_ROM, AXIS_U8_16_A, AXIS_U8_16_B, 160U, 25U, 1) & 0xFFU;
    CHECK_EQ("w261f0_live", live_val, 0x34U);
    CHECK_NE("w261f0_live_ne_stock", live_val, stock_val);

    /* --- 4. 0x26230 -> lt_axis_269c4 + lt_axis_26944 + lt_fin_267cc (u7 preserve-flag) --- */
    reset_hooks_unlocked();
    stock_val = call_2d_5("w26230_st", W2D_26230, TBL_U8_HI_DET_ROM, AXIS_U8_16_A, AXIS_U8_16_B, 48U, 24U, 1) & 0xFFU;
    CHECK_NE("w26230_st_nz", stock_val, 0U);
    map_slot_flash("w26230_tbl", 0U, TBL_U8_HI_DET_ROM, FLAG_COPY_FLASH, 0x000U, 256U);
    CHECK_EQ("w26230_cp",
             call_2d_5("w26230_cp", W2D_26230, TBL_U8_HI_DET_ROM, AXIS_U8_16_A, AXIS_U8_16_B, 48U, 24U, 1) & 0xFFU,
             stock_val);
    fill_bytes(LT_POOL, 256U, 0x53U);
    live_val = call_2d_5("w26230_lv1", W2D_26230, TBL_U8_HI_DET_ROM, AXIS_U8_16_A, AXIS_U8_16_B, 48U, 24U, 1) & 0xFFU;
    CHECK_EQ("w26230_live_u7", live_val, 0x53U);
    CHECK_NE("w26230_live_u7_ne_stock", live_val, stock_val);
    fill_bytes(LT_POOL, 256U, 0xD3U); /* bit7 set -> preserved by 0x267CC */
    live_val = call_2d_5("w26230_lv2", W2D_26230, TBL_U8_HI_DET_ROM, AXIS_U8_16_A, AXIS_U8_16_B, 48U, 24U, 1) & 0xFFU;
    CHECK_EQ("w26230_live_flag", live_val, 0xD3U);
    CHECK_NE("w26230_live_flag_ne_stock", live_val, stock_val);

    /* --- 5. 0x26270 -> lt_axis_26984 (Y & X u16, reuses r7, preserves r6!) + lt_fin_26848 --- */
    reset_hooks_unlocked();
    stock_val = call_2d_5("w26270_st", W2D_26270, TBL_U16_TORQ_A_ROM, AXIS_U16_8_A, AXIS_U16_8_B, 84U, 2160U, 1) & 0xFFFFU;
    CHECK_NE("w26270_st_nz", stock_val, 0U);
    map_slot_flash("w26270_tbl", 0U, TBL_U16_TORQ_A_ROM, FLAG_COPY_FLASH, 0x000U, 128U);
    CHECK_EQ("w26270_cp",
             call_2d_5("w26270_cp", W2D_26270, TBL_U16_TORQ_A_ROM, AXIS_U16_8_A, AXIS_U16_8_B, 84U, 2160U, 1) & 0xFFFFU,
             stock_val);
    for (r = 0U; r < 8U; ++r) {
        for (c = 0U; c < 8U; ++c) {
            *u16p(LT_POOL + (r * 8U + c) * 2U) = (uint16_t)(0x1000U + (r << 8) + (c << 4));
        }
        *u16p(LT_POOL + 0x100U + r * 2U) = (uint16_t)((r + 1U) * 100U);
        *u16p(LT_POOL + 0x120U + r * 2U) = (uint16_t)((r + 1U) * 1000U);
    }
    map_slot_flash("w26270_y", 1U, AXIS_U16_8_A, FLAG_AXIS_U16_MONO, 0x100U, 16U);
    /* First verify Y redirected while X still uses stock AXIS_U16_8_B (r6/r7 intact!). */
    CHECK_EQ("w26270_y_only",
             call_2d_5("w26270_yo", W2D_26270, TBL_U16_TORQ_A_ROM, AXIS_U16_8_A, AXIS_U16_8_B, 300U, 2160U, 1) & 0xFFFFU,
             0x1220U);
    map_slot_flash("w26270_x", 2U, AXIS_U16_8_B, FLAG_AXIS_U16_MONO, 0x120U, 16U);
    live_val = call_2d_5("w26270_lv", W2D_26270, TBL_U16_TORQ_A_ROM, AXIS_U16_8_A, AXIS_U16_8_B, 300U, 5000U, 1) & 0xFFFFU;
    CHECK_EQ("w26270_live", live_val, 0x1240U);
    CHECK_NE("w26270_live_ne_stock", live_val, stock_val);

    /* --- 6. 0x262E0 -> lt_axis_26a0c (Y u8<<4) + lt_axis_26984 (X u16) + lt_fin_26848 --- */
    reset_hooks_unlocked();
    stock_val = call_2d_5("w262e0_st", W2D_262E0, TBL_U16_TORQ_B_ROM, AXIS_U8_16_A, AXIS_U16_16_A, 192U, 22347U, 1) & 0xFFFFU;
    CHECK_NE("w262e0_st_nz", stock_val, 0U);
    map_slot_flash("w262e0_tbl", 0U, TBL_U16_TORQ_B_ROM, FLAG_COPY_FLASH, 0x000U, 512U);
    CHECK_EQ("w262e0_cp",
             call_2d_5("w262e0_cp", W2D_262E0, TBL_U16_TORQ_B_ROM, AXIS_U8_16_A, AXIS_U16_16_A, 192U, 22347U, 1) & 0xFFFFU,
             stock_val);
    for (r = 0U; r < 16U; ++r) {
        for (c = 0U; c < 16U; ++c) {
            *u16p(LT_POOL + (r * 16U + c) * 2U) = (uint16_t)(0x2000U + (r << 8) + c);
        }
        *u8p(LT_POOL + 0x200U + r) = (uint8_t)((r + 1U) * 10U);
        *u16p(LT_POOL + 0x220U + r * 2U) = (uint16_t)((r + 1U) * 1000U);
    }
    map_slot_flash("w262e0_y", 1U, AXIS_U8_16_A, FLAG_AXIS_U8_MONO, 0x200U, 16U);
    map_slot_flash("w262e0_x", 2U, AXIS_U16_16_A, FLAG_AXIS_U16_MONO, 0x220U, 32U);
    /* y = 50 << 4 = 800 -> idx 4; x = 7000 -> idx 6 -> 0x2406. */
    live_val = call_2d_5("w262e0_lv", W2D_262E0, TBL_U16_TORQ_B_ROM, AXIS_U8_16_A, AXIS_U16_16_A, 800U, 7000U, 1) & 0xFFFFU;
    CHECK_EQ("w262e0_live", live_val, 0x2406U);
    CHECK_NE("w262e0_live_ne_stock", live_val, stock_val);

    /* --- 7. 0x265F0 -> lt_axis_26b84 (Y & X u16, reuses r7, preserves r6!) + lt_fin_26b28 --- */
    reset_hooks_unlocked();
    stock_val = call_2d_5("w265f0_st", W2D_265F0, TBL_U16_CAL_E000, AXIS_U16_8_A, AXIS_U16_8_B, 84U, 2160U, 1) & 0xFFFFU;
    CHECK_NE("w265f0_st_nz", stock_val, 0U);
    map_slot_flash("w265f0_tbl", 0U, TBL_U16_CAL_E000, FLAG_COPY_FLASH, 0x000U, 128U);
    CHECK_EQ("w265f0_cp",
             call_2d_5("w265f0_cp", W2D_265F0, TBL_U16_CAL_E000, AXIS_U16_8_A, AXIS_U16_8_B, 84U, 2160U, 1) & 0xFFFFU,
             stock_val);
    for (r = 0U; r < 8U; ++r) {
        for (c = 0U; c < 8U; ++c) {
            *u16p(LT_POOL + (r * 8U + c) * 2U) = (uint16_t)(0x3000U + (r << 8) + (c << 4));
        }
        *u16p(LT_POOL + 0x100U + r * 2U) = (uint16_t)((r + 1U) * 100U);
        *u16p(LT_POOL + 0x120U + r * 2U) = (uint16_t)((r + 1U) * 1000U);
    }
    map_slot_flash("w265f0_y", 1U, AXIS_U16_8_A, FLAG_AXIS_U16_MONO, 0x100U, 16U);
    CHECK_EQ("w265f0_y_only",
             call_2d_5("w265f0_yo", W2D_265F0, TBL_U16_CAL_E000, AXIS_U16_8_A, AXIS_U16_8_B, 400U, 2160U, 1) & 0xFFFFU,
             0x3320U);
    map_slot_flash("w265f0_x", 2U, AXIS_U16_8_B, FLAG_AXIS_U16_MONO, 0x120U, 16U);
    live_val = call_2d_5("w265f0_lv", W2D_265F0, TBL_U16_CAL_E000, AXIS_U16_8_A, AXIS_U16_8_B, 400U, 6000U, 1) & 0xFFFFU;
    CHECK_EQ("w265f0_live", live_val, 0x3350U);
    CHECK_NE("w265f0_live_ne_stock", live_val, stock_val);

    /* --- 8. 0x26660 -> lt_axis_26bc4 (Y u8<<4) + lt_axis_26b84 (X u16) + lt_fin_26b28 --- */
    reset_hooks_unlocked();
    stock_val = call_2d_5("w26660_st", W2D_26660, TBL_U16_CAL_E000, AXIS_U8_16_A, AXIS_U16_16_A, 192U, 22347U, 1) & 0xFFFFU;
    CHECK_NE("w26660_st_nz", stock_val, 0U);
    map_slot_flash("w26660_tbl", 0U, TBL_U16_CAL_E000, FLAG_COPY_FLASH, 0x000U, 512U);
    CHECK_EQ("w26660_cp",
             call_2d_5("w26660_cp", W2D_26660, TBL_U16_CAL_E000, AXIS_U8_16_A, AXIS_U16_16_A, 192U, 22347U, 1) & 0xFFFFU,
             stock_val);
    for (r = 0U; r < 16U; ++r) {
        for (c = 0U; c < 16U; ++c) {
            *u16p(LT_POOL + (r * 16U + c) * 2U) = (uint16_t)(0x4000U + (r << 8) + c);
        }
        *u8p(LT_POOL + 0x200U + r) = (uint8_t)((r + 1U) * 10U);
        *u16p(LT_POOL + 0x220U + r * 2U) = (uint16_t)((r + 1U) * 1000U);
    }
    map_slot_flash("w26660_y", 1U, AXIS_U8_16_A, FLAG_AXIS_U8_MONO, 0x200U, 16U);
    map_slot_flash("w26660_x", 2U, AXIS_U16_16_A, FLAG_AXIS_U16_MONO, 0x220U, 32U);
    /* y = 40 << 4 = 640 -> idx 3; x = 8000 -> idx 7 -> 0x4307. */
    live_val = call_2d_5("w26660_lv", W2D_26660, TBL_U16_CAL_E000, AXIS_U8_16_A, AXIS_U16_16_A, 640U, 8000U, 1) & 0xFFFFU;
    CHECK_EQ("w26660_live", live_val, 0x4307U);
    CHECK_NE("w26660_live_ne_stock", live_val, stock_val);

    /* --- 9. 0x26320 -> lt_axis_26944 + lt_fin_268a4 (u7-or-128 sentinel) --- */
    reset_hooks_unlocked();
    stock_val = call_2d_5("w26320_st", W2D_26320, TBL_U8_HI_OCT_ROM, AXIS_U8_16_A, AXIS_U8_16_B, 12U, 24U, 1) & 0xFFU;
    CHECK_NE("w26320_st_nz", stock_val, 0U);
    map_slot_flash("w26320_tbl", 0U, TBL_U8_HI_OCT_ROM, FLAG_COPY_FLASH, 0x000U, 256U);
    CHECK_EQ("w26320_cp",
             call_2d_5("w26320_cp", W2D_26320, TBL_U8_HI_OCT_ROM, AXIS_U8_16_A, AXIS_U8_16_B, 12U, 24U, 1) & 0xFFU,
             stock_val);
    fill_bytes(LT_POOL, 256U, 0x3AU);
    live_val = call_2d_5("w26320_lv", W2D_26320, TBL_U8_HI_OCT_ROM, AXIS_U8_16_A, AXIS_U8_16_B, 12U, 24U, 1) & 0xFFU;
    CHECK_EQ("w26320_live", live_val, 0x3AU);
    CHECK_NE("w26320_live_ne_stock", live_val, stock_val);
}

static void test_section_b_explicit_1d(void) {
    uint32_t i, stock_val, stock_same_x, live_val;

    /* Family 1 (lt_1d_26944): 0x26474 (8x u8) and 0x264A0 (16x u8). */
    reset_hooks_unlocked();
    /* IDLE_IGN_M1_ROM = [0x80, 0x89, 0x8C, 0x90, 0x94, 0x98, 0x9C, 0xA0]. */
    stock_val = call_3("w26474_st", W1D_26474, IDLE_IGN_M1_ROM, AXIS_U8_8_A, 15U, 0) & 0xFFU;
    stock_same_x = call_3("w26474_st80", W1D_26474, IDLE_IGN_M1_ROM, AXIS_U8_8_A, 80U, 0) & 0xFFU;
    CHECK_EQ("w26474_st_15_val", stock_val, 0x90U);
    CHECK_EQ("w26474_st_80_val", stock_same_x, 0xA0U);
    CHECK_NE("w26474_st_distinct", stock_val, stock_same_x);
    /* Table-only redirect (slot 0 = table). */
    for (i = 0U; i < 8U; ++i) *u8p(LT_POOL + i) = (uint8_t)(0x40U + i);
    map_slot_flash("w26474_tbl", 0U, IDLE_IGN_M1_ROM, 0U, 0x00U, 8U);
    /* AXIS_U8_8_A[3] == 15 -> 0x43 != stock_val (0x90). */
    live_val = call_3("w26474_to", W1D_26474, IDLE_IGN_M1_ROM, AXIS_U8_8_A, 15U, 0) & 0xFFU;
    CHECK_EQ("w26474_tbl_only", live_val, 0x43U);
    CHECK_NE("w26474_tbl_ne_stock", live_val, stock_val);
    /* Both redirected (ordering: slot 0 = table, slot 1 = axis). */
    for (i = 0U; i < 8U; ++i) *u8p(LT_POOL + 0x10U + i) = (uint8_t)((i + 1U) * 20U);
    map_slot_flash("w26474_ax", 1U, AXIS_U8_8_A, FLAG_AXIS_U8_MONO, 0x10U, 8U);
    /* x = 100 -> idx 4 -> 0x44. */
    CHECK_EQ("w26474_both_tbl_first",
             call_3("w26474_b1", W1D_26474, IDLE_IGN_M1_ROM, AXIS_U8_8_A, 100U, 0) & 0xFFU,
             0x44U);
    /* Unmap table -> axis-only redirect (table from Flash, axis from RAM). */
    (void)dispatch_cmd("w26474_unmap_t", OP_UNMAP, 0U, 0U, 0U, 0U, 0U, ST_OK);
    live_val = call_3("w26474_ao", W1D_26474, IDLE_IGN_M1_ROM, AXIS_U8_8_A, 80U, 0) & 0xFFU;
    CHECK_EQ("w26474_axis_only", live_val, stock_val); /* idx 3 in RAM axis -> 0x90 */
    CHECK_NE("w26474_ao_ne_stock_same_x", live_val, stock_same_x); /* 0x90 != 0xA0 */
    /* Reverse ordering: slot 1 = axis, slot 2 = table! */
    map_slot_flash("w26474_tbl2", 2U, IDLE_IGN_M1_ROM, 0U, 0x00U, 8U);
    CHECK_EQ("w26474_both_axis_first",
             call_3("w26474_b2", W1D_26474, IDLE_IGN_M1_ROM, AXIS_U8_8_A, 120U, 0) & 0xFFU,
             0x45U);
    /* Also call 0x264A0 (16x u8) on unmapped pair (miss while scan_limit > 0) and mapped. */
    stock_val = call_3("w264a0_miss", W1D_264A0, TBL_U8_HI_OCT_ROM, AXIS_U8_16_B, 32U, 0) & 0xFFU;
    CHECK_NE("w264a0_st_nz", stock_val, 0U);
    for (i = 0U; i < 16U; ++i) *u8p(LT_POOL + 0x40U + i) = (uint8_t)(0x60U + i);
    map_slot_flash("w264a0_tbl", 3U, TBL_U8_HI_OCT_ROM, 0U, 0x40U, 16U);
    /* AXIS_U8_16_B = [8,16,24,32,...] -> x=32 is idx 3 -> 0x63 != stock_val. */
    live_val = call_3("w264a0_lv", W1D_264A0, TBL_U8_HI_OCT_ROM, AXIS_U8_16_B, 32U, 0) & 0xFFU;
    CHECK_EQ("w264a0_live", live_val, 0x63U);
    CHECK_NE("w264a0_live_ne_stock", live_val, stock_val);

    /* Family 2 (lt_1d_26984): 0x264CC (8x u16), 0x264F8 (16x u16), 0x26524 (32x u16), 0x26550 (16x u8). */
    reset_hooks_unlocked();
    /* TBL_U16_TORQ_A_ROM[0..7] = [0x7E69, 0x7F8A, 0x80AB, 0x81BD, 0x82C9, 0x83DC, 0x84DB, 0x85D1]. */
    stock_val = call_3("w264cc_st", W1D_264CC, TBL_U16_TORQ_A_ROM, AXIS_U16_8_A, 84U, 0) & 0xFFFFU;
    stock_same_x = call_3("w264cc_st400", W1D_264CC, TBL_U16_TORQ_A_ROM, AXIS_U16_8_A, 400U, 0) & 0xFFFFU;
    CHECK_EQ("w264cc_st_84_val", stock_val, 0x81BDU);
    CHECK_EQ("w264cc_st_400_val", stock_same_x, 0x85D1U);
    CHECK_NE("w264cc_st_distinct", stock_val, stock_same_x);
    for (i = 0U; i < 8U; ++i) {
        *u16p(LT_POOL + i * 2U) = (uint16_t)(0x5000U + i * 0x10U);
        *u16p(LT_POOL + 0x20U + i * 2U) = (uint16_t)((i + 1U) * 100U);
    }
    /* Slot 0 = axis, slot 1 = table. */
    map_slot_flash("w264cc_ax", 0U, AXIS_U16_8_A, FLAG_AXIS_U16_MONO, 0x20U, 16U);
    live_val = call_3("w264cc_ao", W1D_264CC, TBL_U16_TORQ_A_ROM, AXIS_U16_8_A, 400U, 0) & 0xFFFFU;
    CHECK_EQ("w264cc_axis_only", live_val, stock_val); /* idx 3 in RAM axis -> 0x81BD */
    CHECK_NE("w264cc_ao_ne_stock_same_x", live_val, stock_same_x); /* 0x81BD != 0x85D1 */
    map_slot_flash("w264cc_tbl", 1U, TBL_U16_TORQ_A_ROM, 0U, 0x00U, 16U);
    live_val = call_3("w264cc_b1", W1D_264CC, TBL_U16_TORQ_A_ROM, AXIS_U16_8_A, 500U, 0) & 0xFFFFU;
    CHECK_EQ("w264cc_both_ax_first", live_val, 0x5040U);
    CHECK_NE("w264cc_live_ne_stock", live_val, stock_val);
    /* Reverse ordering: unmap axis, remap axis at slot 2 > slot 1 (table). */
    (void)dispatch_cmd("w264cc_ua", OP_UNMAP, 0U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("w264cc_tbl_only",
             call_3("w264cc_to", W1D_264CC, TBL_U16_TORQ_A_ROM, AXIS_U16_8_A, 84U, 0) & 0xFFFFU,
             0x5030U);
    map_slot_flash("w264cc_ax2", 2U, AXIS_U16_8_A, FLAG_AXIS_U16_MONO, 0x20U, 16U);
    CHECK_EQ("w264cc_both_tbl_first",
             call_3("w264cc_b2", W1D_264CC, TBL_U16_TORQ_A_ROM, AXIS_U16_8_A, 600U, 0) & 0xFFFFU,
             0x5050U);

    /* 0x264F8 (16x u16), 0x26524 (32x u16), 0x26550 (16x u8). */
    {
        uint32_t st_f8 = call_3("w264f8_st", W1D_264F8, TBL_U16_TORQ_B_ROM, AXIS_U16_16_A, 21994U, 0) & 0xFFFFU;
        uint32_t st_524 = call_3("w26524_st", W1D_26524, TBL_U16_CAL_E000, AXIS_U16_32_A, 5044U, 0) & 0xFFFFU;
        uint32_t st_550 = call_3("w26550_st", W1D_26550, TBL_U8_HI_OCT_ROM, AXIS_U16_16_A, 21994U, 0) & 0xFFU;
        CHECK_NE("w264f8_st_nz", st_f8, 0U);
        CHECK_NE("w26524_st_nz", st_524, 0U);
        CHECK_NE("w26550_st_nz", st_550, 0U);
        for (i = 0U; i < 16U; ++i) {
            *u16p(LT_POOL + 0x100U + i * 2U) = (uint16_t)(0x6000U + i);
            *u8p(LT_POOL + 0x180U + i) = (uint8_t)(0x70U + i);
        }
        for (i = 0U; i < 32U; ++i) {
            *u16p(LT_POOL + 0x140U + i * 2U) = (uint16_t)(0x6000U + i);
        }
        map_slot_flash("w264f8_tbl", 3U, TBL_U16_TORQ_B_ROM, 0U, 0x100U, 32U);
        map_slot_flash("w26524_tbl", 4U, TBL_U16_CAL_E000, 0U, 0x140U, 64U);
        map_slot_flash("w26550_tbl", 5U, TBL_U8_HI_OCT_ROM, 0U, 0x180U, 16U);
        /* AXIS_U16_16_A[2] == 21994, AXIS_U16_32_A[4] == 5044. */
        live_val = call_3("w264f8_lv", W1D_264F8, TBL_U16_TORQ_B_ROM, AXIS_U16_16_A, 21994U, 0) & 0xFFFFU;
        CHECK_EQ("w264f8_live", live_val, 0x6002U);
        CHECK_NE("w264f8_live_ne_stock", live_val, st_f8);
        live_val = call_3("w26524_lv", W1D_26524, TBL_U16_CAL_E000, AXIS_U16_32_A, 5044U, 0) & 0xFFFFU;
        CHECK_EQ("w26524_live", live_val, 0x6004U);
        CHECK_NE("w26524_live_ne_stock", live_val, st_524);
        live_val = call_3("w26550_lv", W1D_26550, TBL_U8_HI_OCT_ROM, AXIS_U16_16_A, 21994U, 0) & 0xFFU;
        CHECK_EQ("w26550_live", live_val, 0x72U);
        CHECK_NE("w26550_live_ne_stock", live_val, st_550);
    }

    /* Family 3 (lt_1d_26b84): 0x266BC (8x u16), 0x266E8 (16x u16), 0x26714 (32x u16). */
    reset_hooks_unlocked();
    stock_val = call_3("w266bc_st", W1D_266BC, TBL_U16_TORQ_A_ROM, AXIS_U16_8_A, 84U, 0) & 0xFFFFU;
    stock_same_x = call_3("w266bc_st400", W1D_266BC, TBL_U16_TORQ_A_ROM, AXIS_U16_8_A, 400U, 0) & 0xFFFFU;
    CHECK_EQ("w266bc_st_84_val", stock_val, 0x81BDU);
    CHECK_EQ("w266bc_st_400_val", stock_same_x, 0x85D1U);
    CHECK_NE("w266bc_st_distinct", stock_val, stock_same_x);
    for (i = 0U; i < 32U; ++i) {
        *u16p(LT_POOL + i * 2U) = (uint16_t)(0x7000U + i * 0x10U);
    }
    for (i = 0U; i < 8U; ++i) {
        *u16p(LT_POOL + 0x80U + i * 2U) = (uint16_t)((i + 1U) * 100U);
    }
    map_slot_flash("w266bc_tbl", 0U, TBL_U16_TORQ_A_ROM, 0U, 0x00U, 16U);
    map_slot_flash("w266bc_ax", 1U, AXIS_U16_8_A, FLAG_AXIS_U16_MONO, 0x80U, 16U);
    live_val = call_3("w266bc_b1", W1D_266BC, TBL_U16_TORQ_A_ROM, AXIS_U16_8_A, 400U, 0) & 0xFFFFU;
    CHECK_EQ("w266bc_both_tbl_first", live_val, 0x7030U);
    CHECK_NE("w266bc_live_ne_stock", live_val, stock_val);
    /* Reverse ordering (axis in slot 1, table in slot 2). */
    (void)dispatch_cmd("w266bc_ut", OP_UNMAP, 0U, 0U, 0U, 0U, 0U, ST_OK);
    live_val = call_3("w266bc_ao", W1D_266BC, TBL_U16_TORQ_A_ROM, AXIS_U16_8_A, 400U, 0) & 0xFFFFU;
    CHECK_EQ("w266bc_axis_only", live_val, stock_val);
    CHECK_NE("w266bc_ao_ne_stock_same_x", live_val, stock_same_x);
    map_slot_flash("w266bc_tbl2", 2U, TBL_U16_TORQ_A_ROM, 0U, 0x00U, 16U);
    CHECK_EQ("w266bc_both_ax_first",
             call_3("w266bc_b2", W1D_266BC, TBL_U16_TORQ_A_ROM, AXIS_U16_8_A, 500U, 0) & 0xFFFFU,
             0x7040U);

    {
        uint32_t st_e8 = call_3("w266e8_st", W1D_266E8, TBL_U16_TORQ_B_ROM, AXIS_U16_16_A, 21994U, 0) & 0xFFFFU;
        uint32_t st_714 = call_3("w26714_st", W1D_26714, TBL_U16_CAL_E000, AXIS_U16_32_A, 5044U, 0) & 0xFFFFU;
        CHECK_NE("w266e8_st_nz", st_e8, 0U);
        CHECK_NE("w26714_st_nz", st_714, 0U);
        for (i = 0U; i < 16U; ++i) {
            *u16p(LT_POOL + 0x100U + i * 2U) = (uint16_t)(0x7000U + i * 0x10U);
        }
        for (i = 0U; i < 32U; ++i) {
            *u16p(LT_POOL + 0x140U + i * 2U) = (uint16_t)(0x7000U + i * 0x10U);
        }
        map_slot_flash("w266e8_tbl", 3U, TBL_U16_TORQ_B_ROM, 0U, 0x100U, 32U);
        map_slot_flash("w26714_tbl", 4U, TBL_U16_CAL_E000, 0U, 0x140U, 64U);
        live_val = call_3("w266e8_lv", W1D_266E8, TBL_U16_TORQ_B_ROM, AXIS_U16_16_A, 21994U, 0) & 0xFFFFU;
        CHECK_EQ("w266e8_live", live_val, 0x7020U);
        CHECK_NE("w266e8_live_ne_stock", live_val, st_e8);
        live_val = call_3("w26714_lv", W1D_26714, TBL_U16_CAL_E000, AXIS_U16_32_A, 5044U, 0) & 0xFFFFU;
        CHECK_EQ("w26714_live", live_val, 0x7040U);
        CHECK_NE("w26714_live_ne_stock", live_val, st_714);
    }
}

static void test_section_b_r4_hooks(void) {
    uint32_t r, c, stock_val, stock_same_xy, live_val;

    /* 1. lt_r4_260bc -> 0x000260BC (4x4 nearest-lower u8) + axis redirect (0x000260FC -> lt_axis_26944). */
    reset_hooks_unlocked();
    stock_val = call_2d_5("r4_260bc_st", LT_R4_260BC, TBL_U8_HI_OCT_ROM, AXIS_U8_4_A, AXIS_U8_4_B, 61U, 9U, 1) & 0xFFU;
    stock_same_xy = call_2d_5("r4_260bc_st20_120", LT_R4_260BC, TBL_U8_HI_OCT_ROM, AXIS_U8_4_A, AXIS_U8_4_B, 20U, 120U, 1) & 0xFFU;
    CHECK_EQ("r4_260bc_st_val", stock_val, 0x37U);
    CHECK_EQ("r4_260bc_st_20_120_val", stock_same_xy, 0x3FU);
    map_slot_flash("r4_260bc_map", 0U, TBL_U8_HI_OCT_ROM, FLAG_COPY_FLASH, 0x00U, 16U);
    CHECK_EQ("r4_260bc_cp",
             call_2d_5("r4_260bc_cp", LT_R4_260BC, TBL_U8_HI_OCT_ROM, AXIS_U8_4_A, AXIS_U8_4_B, 61U, 9U, 1) & 0xFFU,
             stock_val);
    for (r = 0U; r < 4U; ++r) {
        for (c = 0U; c < 4U; ++c) {
            *u8p(LT_POOL + r * 4U + c) = (uint8_t)(0x10U + r * 0x10U + c);
        }
    }
    /* idx_y = 2 (61), idx_x = 1 (9) -> 0x31 != stock_val (0x37). */
    live_val = call_2d_5("r4_260bc_lv", LT_R4_260BC, TBL_U8_HI_OCT_ROM, AXIS_U8_4_A, AXIS_U8_4_B, 61U, 9U, 1) & 0xFFU;
    CHECK_EQ("r4_260bc_live", live_val, 0x31U);
    CHECK_NE("r4_260bc_live_ne_stock", live_val, stock_val);
    /* Redirect Y-axis & X-axis via 0x000260FC -> lt_axis_26944! */
    *u8p(LT_POOL + 0x20U) = 10U; *u8p(LT_POOL + 0x21U) = 20U;
    *u8p(LT_POOL + 0x22U) = 30U; *u8p(LT_POOL + 0x23U) = 40U;
    map_slot_flash("r4_260bc_y", 1U, AXIS_U8_4_A, FLAG_AXIS_U8_MONO, 0x20U, 4U);
    CHECK_EQ("r4_260bc_y_redirect",
             call_2d_5("r4_260bc_yr", LT_R4_260BC, TBL_U8_HI_OCT_ROM, AXIS_U8_4_A, AXIS_U8_4_B, 40U, 9U, 1) & 0xFFU,
             0x41U);
    *u8p(LT_POOL + 0x30U) = 100U; *u8p(LT_POOL + 0x31U) = 110U;
    *u8p(LT_POOL + 0x32U) = 120U; *u8p(LT_POOL + 0x33U) = 130U;
    map_slot_flash("r4_260bc_x", 2U, AXIS_U8_4_B, FLAG_AXIS_U8_MONO, 0x30U, 4U);
    CHECK_EQ("r4_260bc_xy_redirect",
             call_2d_5("r4_260bc_xyr", LT_R4_260BC, TBL_U8_HI_OCT_ROM, AXIS_U8_4_A, AXIS_U8_4_B, 20U, 120U, 1) & 0xFFU,
             0x22U);
    /* Axis-only on 0x000260BC (table unmapped -> Flash TBL_U8_HI_OCT_ROM cell (1,2) == 0x40 != stock 0x3F). */
    (void)dispatch_cmd("r4_260bc_unmap_t", OP_UNMAP, 0U, 0U, 0U, 0U, 0U, ST_OK);
    live_val = call_2d_5("r4_260bc_ao", LT_R4_260BC, TBL_U8_HI_OCT_ROM, AXIS_U8_4_A, AXIS_U8_4_B, 20U, 120U, 1) & 0xFFU;
    CHECK_EQ("r4_260bc_axis_only", live_val, 0x40U);
    CHECK_NE("r4_260bc_ao_ne_stock", live_val, stock_same_xy);

    /* 2. lt_r4_26410 -> Dual MAF 0x00026410 (Bank 1 & Bank 2, mid-range + upper clamp). */
    reset_hooks_unlocked();
    CHECK_EQ("maf_b1_stock_clamp",
             call_3("maf_b1_sc", LT_R4_26410, MAF_BANK1_ROM, 0x4000U, 0U, 0) & 0xFFFFU,
             61744U);
    CHECK_EQ("maf_b2_stock_clamp",
             call_3("maf_b2_sc", LT_R4_26410, MAF_BANK2_ROM, 0x4000U, 0U, 0) & 0xFFFFU,
             61362U);
    stock_val = call_3("maf_b1_stock_mid", LT_R4_26410, MAF_BANK1_ROM, 0x1000U, 0U, 0) & 0xFFFFU;
    CHECK_NE("maf_b1_stock_mid_nz", stock_val, 0U);
    /* Map Bank 2 first -> calling Bank 1 hits lt_r4_common miss loop! */
    map_slot_flash("maf_b2_map", 0U, MAF_BANK2_ROM, FLAG_COPY_FLASH, 0x080U, 128U);
    CHECK_EQ("maf_b1_miss_parity",
             call_3("maf_b1_mp", LT_R4_26410, MAF_BANK1_ROM, 0x1000U, 0U, 0) & 0xFFFFU,
             stock_val);
    map_slot_flash("maf_b1_map", 1U, MAF_BANK1_ROM, FLAG_COPY_FLASH, 0x000U, 128U);
    *u16p(LT_POOL + 0x000U + 16U * 2U) = 0x2222U; /* Bank 1 mid (0x1000 -> idx 16) */
    *u16p(LT_POOL + 0x000U + 63U * 2U) = 0xA111U; /* Bank 1 upper clamp */
    *u16p(LT_POOL + 0x080U + 16U * 2U) = 0x3333U; /* Bank 2 mid */
    *u16p(LT_POOL + 0x080U + 63U * 2U) = 0xB222U; /* Bank 2 upper clamp */
    CHECK_EQ("maf_b1_live_mid",
             call_3("maf_b1_lm", LT_R4_26410, MAF_BANK1_ROM, 0x1000U, 0U, 0) & 0xFFFFU,
             0x2222U);
    CHECK_EQ("maf_b1_live_clamp",
             call_3("maf_b1_lc", LT_R4_26410, MAF_BANK1_ROM, 0x4000U, 0U, 0) & 0xFFFFU,
             0xA111U);
    CHECK_EQ("maf_b2_live_mid",
             call_3("maf_b2_lm", LT_R4_26410, MAF_BANK2_ROM, 0x1000U, 0U, 0) & 0xFFFFU,
             0x3333U);
    CHECK_EQ("maf_b2_live_clamp",
             call_3("maf_b2_lc", LT_R4_26410, MAF_BANK2_ROM, 0x4000U, 0U, 0) & 0xFFFFU,
             0xB222U);

    /* 3. full_dfco_adapter -> lt_r4_26388 -> 0x00026388 (mid-range + clamp, Map 1 & Map 2 isolation!). */
    reset_hooks_unlocked();
    *u8p(MS_ACTIVE_SLOT) = 0U;
    CHECK_EQ("dfco_m1_stock_mid",
             call_3("dfco_m1_stm", FULL_DFCO_ADAPTER, DFCO_HOLD_M1_ROM, 0x80U, 0U, 0) & 0xFFU,
             100U); /* idx 8 == 0x64 */
    CHECK_EQ("dfco_m1_stock",
             call_3("dfco_m1_st", FULL_DFCO_ADAPTER, DFCO_HOLD_M1_ROM, 0xF0U, 0U, 0) & 0xFFU,
             72U);
    map_slot_flash("dfco_m1_map", 0U, DFCO_HOLD_M1_ROM, FLAG_COPY_FLASH, 0x00U, 16U);
    *u8p(LT_POOL + 8U) = 0x52U;
    *u8p(LT_POOL + 15U) = 0x99U;
    CHECK_EQ("dfco_m1_live_mid",
             call_3("dfco_m1_lvm", FULL_DFCO_ADAPTER, DFCO_HOLD_M1_ROM, 0x80U, 0U, 0) & 0xFFU,
             0x52U);
    CHECK_EQ("dfco_m1_live",
             call_3("dfco_m1_lv", FULL_DFCO_ADAPTER, DFCO_HOLD_M1_ROM, 0xF0U, 0U, 0) & 0xFFU,
             0x99U);
    /* Switch to Map 2 -> Map 1 overlay must NOT affect Map 2! */
    *u8p(MS_ACTIVE_SLOT) = 1U;
    CHECK_EQ("dfco_m2_isolated_mid",
             call_3("dfco_m2_isom", FULL_DFCO_ADAPTER, DFCO_HOLD_M1_ROM, 0x80U, 0U, 0) & 0xFFU,
             100U);
    CHECK_EQ("dfco_m2_isolated",
             call_3("dfco_m2_iso", FULL_DFCO_ADAPTER, DFCO_HOLD_M1_ROM, 0xF0U, 0U, 0) & 0xFFU,
             72U);
    /* Map Map 2 DFCO (window [0xD3F80, 0xD4000)) -> redirects cleanly! */
    map_slot_flash("dfco_m2_map", 1U, DFCO_HOLD_M2_ROM, FLAG_COPY_FLASH, 0x20U, 16U);
    *u8p(LT_POOL + 0x20U + 8U) = 0x5AU;
    *u8p(LT_POOL + 0x20U + 15U) = 0xAAU;
    CHECK_EQ("dfco_m2_live_mid",
             call_3("dfco_m2_lvm", FULL_DFCO_ADAPTER, DFCO_HOLD_M1_ROM, 0x80U, 0U, 0) & 0xFFU,
             0x5AU);
    CHECK_EQ("dfco_m2_live",
             call_3("dfco_m2_lv", FULL_DFCO_ADAPTER, DFCO_HOLD_M1_ROM, 0xF0U, 0U, 0) & 0xFFU,
             0xAAU);

    /* 4. idle_ignition_adapter -> lt_r4_26370 -> 0x00026370 (mid-range + clamp, Map 1 & Map 2 isolation!). */
    reset_hooks_unlocked();
    *u8p(MS_ACTIVE_SLOT) = 0U;
    CHECK_EQ("idle_m1_stock_mid",
             call_3("idle_m1_stm", IDLE_IGN_ADAPTER, IDLE_IGN_M1_ROM, 0x60U, 0U, 0) & 0xFFU,
             144U); /* idx 3 == 0x90 */
    CHECK_EQ("idle_m1_stock",
             call_3("idle_m1_st", IDLE_IGN_ADAPTER, IDLE_IGN_M1_ROM, 0xE0U, 0U, 0) & 0xFFU,
             160U);
    map_slot_flash("idle_m1_map", 0U, IDLE_IGN_M1_ROM, FLAG_COPY_FLASH, 0x00U, 8U);
    *u8p(LT_POOL + 3U) = 0x64U;
    *u8p(LT_POOL + 7U) = 0x66U;
    CHECK_EQ("idle_m1_live_mid",
             call_3("idle_m1_lvm", IDLE_IGN_ADAPTER, IDLE_IGN_M1_ROM, 0x60U, 0U, 0) & 0xFFU,
             0x64U);
    CHECK_EQ("idle_m1_live",
             call_3("idle_m1_lv", IDLE_IGN_ADAPTER, IDLE_IGN_M1_ROM, 0xE0U, 0U, 0) & 0xFFU,
             0x66U);
    *u8p(MS_ACTIVE_SLOT) = 1U;
    CHECK_EQ("idle_m2_isolated_mid",
             call_3("idle_m2_isom", IDLE_IGN_ADAPTER, IDLE_IGN_M1_ROM, 0x60U, 0U, 0) & 0xFFU,
             144U);
    CHECK_EQ("idle_m2_isolated",
             call_3("idle_m2_iso", IDLE_IGN_ADAPTER, IDLE_IGN_M1_ROM, 0xE0U, 0U, 0) & 0xFFU,
             160U);
    map_slot_flash("idle_m2_map", 1U, IDLE_IGN_M2_ROM, FLAG_COPY_FLASH, 0x20U, 8U);
    *u8p(LT_POOL + 0x20U + 3U) = 0x74U;
    *u8p(LT_POOL + 0x20U + 7U) = 0x77U;
    CHECK_EQ("idle_m2_live_mid",
             call_3("idle_m2_lvm", IDLE_IGN_ADAPTER, IDLE_IGN_M1_ROM, 0x60U, 0U, 0) & 0xFFU,
             0x74U);
    CHECK_EQ("idle_m2_live",
             call_3("idle_m2_lv", IDLE_IGN_ADAPTER, IDLE_IGN_M1_ROM, 0xE0U, 0U, 0) & 0xFFU,
             0x77U);
}

/* ===========================================================================
 * Section C: CAN Telemetry v3 arbitration (lt_main_wrapper, lt_sle1_isr,
 * lt_mb26_submit)
 * =========================================================================== */

static void clear_hcan_regs(void) {
    *u16p(HCAN_IRR1) = 0U;
    *u16p(HCAN_TXPR1) = 0U;
    *u16p(HCAN_TXCR1) = 0U;
    *u16p(HCAN_TXACK1) = 0U;
    *u16p(HCAN_ABACK1) = 0U;
    *u16p(HCAN_RXPR1) = 0U;
    *u16p(HCAN_RFPR1) = 0U;
    *u16p(HCAN_UMSR1) = 0U;
    fill_bytes(HCAN_MB26, 20U, 0U);
    fill_bytes(HCAN_MB31, 20U, 0U);
}

static void stage_mb31_frame(
    uint16_t ctrl0, uint8_t dlc, uint32_t w0, uint32_t w1,
    uint16_t rxpr1, uint16_t rfpr1)
{
    *u16p(HCAN_MB31 + 0x0U) = ctrl0;
    *u8p(HCAN_MB31 + 0x5U) = dlc;
    *u16p(HCAN_MB31 + 0x8U) = (uint16_t)(w0 >> 16);
    *u16p(HCAN_MB31 + 0xAU) = (uint16_t)(w0 & 0xFFFFU);
    *u16p(HCAN_MB31 + 0xCU) = (uint16_t)(w1 >> 16);
    *u16p(HCAN_MB31 + 0xEU) = (uint16_t)(w1 & 0xFFFFU);
    *u16p(HCAN_RXPR1) = rxpr1;
    *u16p(HCAN_RFPR1) = rfpr1;
    *u16p(HCAN_UMSR1) = 0U;
}

static void call_main_wrapper(const char *label) {
    struct lt_call_args a = {0};
    a.entry = LT_MAIN_WRAPPER;
    a.sr_in_mask = 1U; /* Enter with SR.I == 0; 0x20DFE stub raises SR.I = 15. */
    lt_invoke_checked(&a);
    CHECK_EQ(label, a.regs_ok, 1U);
    CHECK_EQ(label, a.sr_out & 0xF0U, 0xF0U); /* Preserves SR.I == 15 on exit! */
}

static void run_sle1_isr_checked(const char *label) {
    uint32_t out[10];
    uint32_t prev_calls = *u32p(STUB_SLE1_CALLS);
    uint32_t i;

    lt_invoke_sle1_probe(out);
    CHECK_EQ(label, *u32p(STUB_SLE1_CALLS), prev_calls + 1U);
    for (i = 0U; i < 8U; ++i) {
        uint32_t exp = (i + 1U) * 0x11111111U;
        CHECK_EQ(label, out[i], exp);
        CHECK_EQ(label, *u32p(STUB_SLE1_REGS + i * 4U), exp);
    }
    /* Verify PR and SP seen on entry to tail-chained stock 0x000C7914! */
    CHECK_EQ(label, *u32p(STUB_SLE1_REGS + 32U), out[8]);
    CHECK_EQ(label, *u32p(STUB_SLE1_REGS + 36U), out[9]);
}

static void test_section_c_can_arbitration(void) {
    uint32_t w0, w1, data32;
    uint8_t saved_ct_magic;

    /* Clean 5-layer reset. */
    {
        struct lt_call_args a = {0};
        a.entry = LT_STARTUP_WRAPPER;
        lt_invoke_checked(&a);
    }
    fill_bytes(STUB_LOG, 64U, 0U);
    clear_hcan_regs();

    /* Sentinel in Dynamic Watch state & cmd_status (0xFFFF5EB0..0xFFFF5EB1). */
    *u8p(CT_WATCH_STATE) = 0x5AU;
    *u8p(CT_CMD_STATUS) = 0x30U;

    /* 1. Valid LT_HELLO(page=0) with upper-nibble noise in DLC (0xF8 & 0x0F == 8)! */
    build_frame(OP_HELLO, 0U, 0U, 0U, 0U, 0U, &w0, &w1);
    stage_mb31_frame(0x6FF0U, 0xF8U, w0, w1, MB31_MASK, 0U);
    call_main_wrapper("main_lt_hello_dlc_noise");
    CHECK_EQ("main_called_stock", *u32p(STUB_MAIN_CALLS), 1U);
    /* Watch state and cmd_status untouched! */
    CHECK_EQ("main_watch_untouched", *u8p(CT_WATCH_STATE), 0x5AU);
    CHECK_EQ("main_cmd_status_untouched", *u8p(CT_CMD_STATUS), 0x30U);
    /* MB26 submitted immediately with 0x6FE (0x6FE << 4 == 0x6FE0) and TXPR1=0x0400. */
    CHECK_EQ("main_mb26_id", *u16p(HCAN_MB26), 0x6FE0U);
    CHECK_EQ("main_txpr1", *u16p(HCAN_TXPR1), MB26_MASK);
    CHECK_EQ("main_lt_tx_active", *u8p(ST_LT_TX_ACTIVE), 1U);
    CHECK_EQ("main_resp_pending_clr", *u8p(ST_RESP_PENDING), 0U);
    {
        uint32_t mb_w0 = ((uint32_t)*u16p(HCAN_MB26 + 0x8U) << 16) | *u16p(HCAN_MB26 + 0xAU);
        uint32_t mb_w1 = ((uint32_t)*u16p(HCAN_MB26 + 0xCU) << 16) | *u16p(HCAN_MB26 + 0xEU);
        verify_reply_crc_and_decode("main_mb26_reply", mb_w0, mb_w1, OP_HELLO, ST_OK, &data32);
        /* page 0: ver=1, pool=3008 (0x0BC0), locked=0x80 */
        CHECK_EQ("main_hello_p0", data32, 0x010BC080U);
    }

    /* 2. Passthrough to real telemetry_control_poll for all non-LT conditions:
     *    a) invalid telemetry config
     *    b) RXPR1[31] == 0
     *    c) RFPR1[31] == 1
     *    d) IDE == 1 (0x0004)
     *    e) RTR == 1 (0x0008)
     *    f) DLC != 8 (0x07)
     *    g) opcode > 0x2F (0x30)
     *    h) opcode < 0x20 (START = 0x01 -> enables telemetry!)
     */
    *u8p(ST_LT_TX_ACTIVE) = 0U;
    clear_hcan_regs();

    /* (a) invalid telemetry config */
    saved_ct_magic = *u8p(CT_CFG_ADDR);
    *u8p(CT_CFG_ADDR) = 0x00U;
    stage_mb31_frame(0x6FF0U, 0x08U, w0, w1, MB31_MASK, 0U);
    call_main_wrapper("main_bad_ct_cfg");
    CHECK_EQ("main_bad_cfg_no_lt", *u8p(ST_LT_TX_ACTIVE), 0U);
    CHECK_EQ("main_bad_cfg_no_resp", *u8p(ST_RESP_PENDING), 0U);
    *u8p(CT_CFG_ADDR) = saved_ct_magic;

    /* (b) RXPR1 == 0 */
    clear_hcan_regs();
    call_main_wrapper("main_no_rxpr");
    CHECK_EQ("main_no_rxpr_idle", *u8p(ST_LT_TX_ACTIVE), 0U);

    /* (c) RFPR1 == 1 */
    clear_hcan_regs();
    stage_mb31_frame(0x6FF0U, 0x08U, w0, w1, MB31_MASK, MB31_MASK);
    call_main_wrapper("main_rfpr_pass");
    CHECK_EQ("main_rfpr_no_lt", *u8p(ST_LT_TX_ACTIVE), 0U);

    /* (d) IDE == 1 */
    clear_hcan_regs();
    stage_mb31_frame(0x6FF4U, 0x08U, w0, w1, MB31_MASK, 0U);
    call_main_wrapper("main_ide_pass");
    CHECK_EQ("main_ide_no_lt", *u8p(ST_LT_TX_ACTIVE), 0U);

    /* (e) RTR == 1 */
    clear_hcan_regs();
    stage_mb31_frame(0x6FF8U, 0x08U, w0, w1, MB31_MASK, 0U);
    call_main_wrapper("main_rtr_pass");
    CHECK_EQ("main_rtr_no_lt", *u8p(ST_LT_TX_ACTIVE), 0U);

    /* (f) DLC != 8 */
    clear_hcan_regs();
    stage_mb31_frame(0x6FF0U, 0x07U, w0, w1, MB31_MASK, 0U);
    call_main_wrapper("main_dlc7_pass");
    CHECK_EQ("main_dlc7_no_lt", *u8p(ST_LT_TX_ACTIVE), 0U);

    /* (g) opcode > 0x2F (0x30) -> passes to telemetry_control_poll -> cmd_status error! */
    clear_hcan_regs();
    *u8p(CT_CMD_STATUS) = 0x00U;
    build_frame(0x30U, 0U, 0U, 0U, 0U, 0U, &w0, &w1);
    stage_mb31_frame(0x6FF0U, 0x08U, w0, w1, MB31_MASK, 0U);
    call_main_wrapper("main_op30_pass");
    CHECK_EQ("main_op30_no_lt", *u8p(ST_LT_TX_ACTIVE), 0U);
    CHECK_EQ("main_op30_telem_saw_err", (*u8p(CT_CMD_STATUS) & 0x0FU) != 0U, 1U);

    /* (h) opcode < 0x20 (START = 0x01) -> telemetry starts & grabs MB26! */
    clear_hcan_regs();
    *u8p(CT_CMD_STATUS) = 0x00U;
    build_frame(0x01U, 0U, 0U, 0U, 0U, 0U, &w0, &w1);
    stage_mb31_frame(0x6FF0U, 0x08U, w0, w1, MB31_MASK, 0U);
    call_main_wrapper("main_telem_start");
    CHECK_EQ("main_telem_enabled", *u8p(CT_STATE + 0x0BU), 1U);
    CHECK_EQ("main_telem_tx_active", *u8p(CT_STATE + 0x02U), 1U);
    CHECK_EQ("main_telem_mb26_txpr", *u16p(HCAN_TXPR1), MB26_MASK);
    CHECK_EQ("main_telem_lt_idle", *u8p(ST_LT_TX_ACTIVE), 0U);

    /* 3. Coexistence: while telemetry.tx_active == 1, send LT_HELLO -> queued in
     *    resp_pending=1 (deferred by lt_mb26_submit while telemetry transmits!). */
    build_frame(OP_HELLO, 1U, 0U, 0U, 0U, 0U, &w0, &w1);
    stage_mb31_frame(0x6FF0U, 0x08U, w0, w1, MB31_MASK, 0U);
    call_main_wrapper("main_coexist_queue");
    CHECK_EQ("coexist_resp_pending", *u8p(ST_RESP_PENDING), 1U);
    CHECK_EQ("coexist_lt_deferred", *u8p(ST_LT_TX_ACTIVE), 0U);

    /* 4. lt_sle1_isr while lt_tx_active == 0:
     *    First telemetry ACK on non-final frame -> telemetry keeps tx_active=1 ->
     *    lt_mb26_submit defers 0x6FE. */
    *u16p(HCAN_TXPR1) = 0U;
    *u16p(HCAN_TXACK1) = MB26_MASK;
    *u16p(HCAN_ABACK1) = 0U;
    run_sle1_isr_checked("isr_telem_mid_frame");
    CHECK_EQ("isr_telem_still_active", *u8p(CT_STATE + 0x02U), 1U);
    CHECK_EQ("isr_lt_still_pending", *u8p(ST_RESP_PENDING), 1U);
    CHECK_EQ("isr_lt_still_inactive", *u8p(ST_LT_TX_ACTIVE), 0U);

    /* Advance telemetry to last frame of active bank -> ACK drops telemetry.tx_active
     * to 0 -> lt_sle1_isr IMMEDIATELY launches queued 0x6FE! */
    *u8p(CT_STATE + 0x01U) = 0U; /* pending_valid = 0 */
    {
        uint8_t bank = *u8p(CT_STATE + 0x00U);
        uint8_t cnt = *u8p(CT_STATE + (bank ? 0x05U : 0x04U));
        *u8p(CT_STATE + 0x03U) = (uint8_t)(cnt - 1U);
    }
    *u16p(HCAN_TXPR1) = 0U;
    *u16p(HCAN_TXACK1) = MB26_MASK;
    *u16p(HCAN_ABACK1) = 0U;
    run_sle1_isr_checked("isr_telem_done_launches_lt");
    CHECK_EQ("isr_telem_now_idle", *u8p(CT_STATE + 0x02U), 0U);
    CHECK_EQ("isr_lt_now_active", *u8p(ST_LT_TX_ACTIVE), 1U);
    CHECK_EQ("isr_lt_pending_consumed", *u8p(ST_RESP_PENDING), 0U);
    CHECK_EQ("isr_lt_mb26_id", *u16p(HCAN_MB26), 0x6FE0U);
    CHECK_EQ("isr_lt_mb26_txpr", *u16p(HCAN_TXPR1), MB26_MASK);
    {
        uint32_t mb_w0 = ((uint32_t)*u16p(HCAN_MB26 + 0x8U) << 16) | *u16p(HCAN_MB26 + 0xAU);
        uint32_t mb_w1 = ((uint32_t)*u16p(HCAN_MB26 + 0xCU) << 16) | *u16p(HCAN_MB26 + 0xEU);
        verify_reply_crc_and_decode("isr_lt_mb26_reply", mb_w0, mb_w1, OP_HELLO, ST_OK, &data32);
        CHECK_EQ("isr_lt_hello_p1", data32, 0x374D464BU);
    }

    /* 5. Stop telemetry before testing all 3 MB26 busy guard states cleanly. */
    *u8p(CT_STATE + 0x0BU) = 2U; /* STOP */

    /* --- MB26 busy guard State (b): lt_tx_active=1, TXPR1=0x0400 -> 3 ticks -> TXCR1! --- */
    clear_hcan_regs();
    *u16p(HCAN_TXPR1) = MB26_MASK;
    *u8p(ST_LT_TX_ACTIVE) = 1U;
    *u8p(ST_LT_TX_AGE) = 0U;
    *u8p(CT_STATE + 0x0BU) = 1U; /* telemetry enabled so we can verify capture is SKIPPED */
    *u16p(CT_STATE + 0x08U) = 0x100U; /* tick_counter */

    call_main_wrapper("busy_b_tick1");
    CHECK_EQ("busy_b_age1", *u8p(ST_LT_TX_AGE), 1U);
    CHECK_EQ("busy_b_no_txcr1", *u16p(HCAN_TXCR1), 0U);
    CHECK_EQ("busy_b_skip_cap1", *u16p(CT_STATE + 0x08U), 0x100U);

    call_main_wrapper("busy_b_tick2");
    CHECK_EQ("busy_b_age2", *u8p(ST_LT_TX_AGE), 2U);
    CHECK_EQ("busy_b_no_txcr2", *u16p(HCAN_TXCR1), 0U);

    call_main_wrapper("busy_b_tick3");
    CHECK_EQ("busy_b_age3", *u8p(ST_LT_TX_AGE), 3U);
    CHECK_EQ("busy_b_txcr_asserted", *u16p(HCAN_TXCR1), MB26_MASK);
    CHECK_EQ("busy_b_skip_cap3", *u16p(CT_STATE + 0x08U), 0x100U);

    /* Tick 4: age stays saturated at 3 and re-asserts TXCR1. */
    *u16p(HCAN_TXCR1) = 0U;
    call_main_wrapper("busy_b_tick4_sat");
    CHECK_EQ("busy_b_age_sat", *u8p(ST_LT_TX_AGE), 3U);
    CHECK_EQ("busy_b_txcr_reassert", *u16p(HCAN_TXCR1), MB26_MASK);

    /* --- MB26 busy guard State (c): TXPR1=0, TXACK1=0x0400 (and ABACK1=0x0400) -> skips! --- */
    clear_hcan_regs();
    *u16p(HCAN_TXACK1) = MB26_MASK;
    call_main_wrapper("busy_c_txack");
    CHECK_EQ("busy_c_txack_stays_active", *u8p(ST_LT_TX_ACTIVE), 1U);
    CHECK_EQ("busy_c_txack_skip_cap", *u16p(CT_STATE + 0x08U), 0x100U);

    clear_hcan_regs();
    *u16p(HCAN_ABACK1) = MB26_MASK;
    call_main_wrapper("busy_c_aback");
    CHECK_EQ("busy_c_aback_stays_active", *u8p(ST_LT_TX_ACTIVE), 1U);
    CHECK_EQ("busy_c_aback_skip_cap", *u16p(CT_STATE + 0x08U), 0x100U);

    /* --- MB26 busy guard State (a): TXPR1=TXACK1=ABACK1=0 -> bus-off self-heal! --- */
    clear_hcan_regs();
    call_main_wrapper("busy_a_self_heal");
    CHECK_EQ("busy_a_healed", *u8p(ST_LT_TX_ACTIVE), 0U);
    CHECK_EQ("busy_a_age_clr", *u8p(ST_LT_TX_AGE), 0U);
    CHECK_EQ("busy_a_ran_capture", *u16p(CT_STATE + 0x08U), 0x101U);

    /* --- 6. lt_sle1_isr remaining branches --- */
    *u8p(CT_STATE + 0x0BU) = 2U; /* STOP telemetry */
    *u8p(CT_STATE + 0x02U) = 0U; /* telemetry.tx_active = 0 */
    *u8p(CT_STATE + 0x0FU) = 0U; /* telemetry.abort_count = 0 */

    /* (i) Hardware TOCTOU fix: lt_tx_active=1 && TXACK1=ABACK1=0 -> skips telemetry_handle_completion & submit! */
    clear_hcan_regs();
    *u8p(ST_LT_TX_ACTIVE) = 1U;
    *u8p(ST_RESP_PENDING) = 1U;
    run_sle1_isr_checked("isr_toctou_skip");
    CHECK_EQ("isr_toctou_active", *u8p(ST_LT_TX_ACTIVE), 1U);
    CHECK_EQ("isr_toctou_pending", *u8p(ST_RESP_PENDING), 1U);
    CHECK_EQ("isr_toctou_no_txpr", *u16p(HCAN_TXPR1), 0U);

    /* (ii) LT TXACK1[26] completion with queued resp_pending=1 -> clears & immediately launches next 0x6FE! */
    clear_hcan_regs();
    *u16p(HCAN_TXACK1) = MB26_MASK;
    *u32p(ST_RESP_WORD0) = 0xA0001234U;
    *u32p(ST_RESP_WORD1) = 0x56789ABCU;
    *u8p(ST_RESP_PENDING) = 1U;
    *u8p(ST_LT_TX_ACTIVE) = 1U;
    *u8p(ST_LT_TX_AGE) = 2U;
    run_sle1_isr_checked("isr_lt_txack_relaunch");
    CHECK_EQ("isr_lt_txack_irr1", *u16p(HCAN_IRR1), 0x0100U);
    CHECK_EQ("isr_lt_txack_relaunched", *u8p(ST_LT_TX_ACTIVE), 1U);
    CHECK_EQ("isr_lt_txack_age0", *u8p(ST_LT_TX_AGE), 0U);
    CHECK_EQ("isr_lt_txack_pending0", *u8p(ST_RESP_PENDING), 0U);
    CHECK_EQ("isr_lt_txack_txpr", *u16p(HCAN_TXPR1), MB26_MASK);
    CHECK_EQ("isr_lt_txack_data0", *u16p(HCAN_MB26 + 0x8U), 0xA000U);

    /* (iii) LT ABACK1[26] abort with resp_pending=0 -> clears lt_tx_active, does NOT bump telemetry.abort_count! */
    clear_hcan_regs();
    *u16p(HCAN_ABACK1) = MB26_MASK;
    *u8p(ST_LT_TX_ACTIVE) = 1U;
    *u8p(ST_RESP_PENDING) = 0U;
    run_sle1_isr_checked("isr_lt_aback");
    CHECK_EQ("isr_lt_aback_cleared", *u8p(ST_LT_TX_ACTIVE), 0U);
    CHECK_EQ("isr_lt_aback_irr1", *u16p(HCAN_IRR1), 0x0100U);
    CHECK_EQ("isr_lt_aback_no_telem_abort", *u8p(CT_STATE + 0x0FU), 0U);

    /* (iv) Direct lt_mb26_submit guard coverage: lt_tx_active!=0 and TXPR1!=0. */
    {
        struct lt_call_args a = {0};
        a.entry = LT_MB26_SUBMIT;

        clear_hcan_regs();
        *u8p(ST_RESP_PENDING) = 1U;
        *u8p(ST_LT_TX_ACTIVE) = 1U;
        lt_invoke_checked(&a);
        CHECK_EQ("sub_guard_lt_active", *u8p(ST_RESP_PENDING), 1U);

        *u8p(ST_LT_TX_ACTIVE) = 0U;
        *u16p(HCAN_TXPR1) = MB26_MASK;
        lt_invoke_checked(&a);
        CHECK_EQ("sub_guard_txpr_busy", *u8p(ST_RESP_PENDING), 1U);
        CHECK_EQ("sub_guard_lt_still_0", *u8p(ST_LT_TX_ACTIVE), 0U);
    }
}

/* ===========================================================================
 * Section D: Full 0x20..0x2C protocol positive + negative fail-closed matrix
 * =========================================================================== */

static void test_section_d_protocol(void) {
    uint32_t w0, w1, d32, i;
    uint8_t saved_byte;
    uint16_t saved_cap;

    /* Fresh startup reset. */
    {
        struct lt_call_args a = {0};
        a.entry = LT_STARTUP_WRAPPER;
        lt_invoke_checked(&a);
    }

    /* 1. Top-level guards: bad CRC, bad LTCF magic/integrity, bad opcodes, locked rejection. */
    build_frame(OP_HELLO, 0U, 0U, 0U, 0U, 0U, &w0, &w1);
    (void)dispatch_raw("proto_bad_crc", w0, w1 ^ 1U, OP_HELLO, ST_ERR_CRC, 2U);
    CHECK_EQ("proto_err_cnt_1", *u8p(ST_ERR_COUNT), 1U);

    /* Bad LTCF magic -> ERR_UNAVAILABLE, then restore. */
    saved_byte = *u8p(LT_CFG_ADDR);
    *u8p(LT_CFG_ADDR) = 'X';
    (void)dispatch_cmd("proto_bad_magic", OP_HELLO, 0U, 0U, 0U, 0U, 0U, ST_ERR_UNAVAILABLE);
    *u8p(LT_CFG_ADDR) = saved_byte;

    /* Bad LTCF integrity tag -> ERR_UNAVAILABLE, then restore. */
    saved_byte = *u8p(LT_CFG_ADDR + 0x14U);
    *u8p(LT_CFG_ADDR + 0x14U) = 'Z';
    (void)dispatch_cmd("proto_bad_integ", OP_HELLO, 0U, 0U, 0U, 0U, 0U, ST_ERR_UNAVAILABLE);
    *u8p(LT_CFG_ADDR + 0x14U) = saved_byte;

    /* Bad opcodes < 0x20 and > 0x2C -> ERR_OPCODE. */
    (void)dispatch_cmd("proto_op_1f", 0x1FU, 0U, 0U, 0U, 0U, 0U, ST_ERR_OPCODE);
    (void)dispatch_cmd("proto_op_2d", 0x2DU, 0U, 0U, 0U, 0U, 0U, ST_ERR_OPCODE);

    /* Locked rejection for mutating opcodes 0x22..0x2B. */
    (void)dispatch_cmd("proto_locked_rev", OP_REVERT_ALL, 0U, 0U, 0U, 0U, 0U, ST_ERR_LOCKED);
    (void)dispatch_cmd("proto_locked_mp", OP_MAP_PREP, 0U, 0U, 0xA0U, 0U, 1U, ST_ERR_LOCKED);
    (void)dispatch_cmd("proto_locked_ws", OP_WRITE_SMALL, 0U, 0U, 0U, 1U, 0U, ST_ERR_LOCKED);
    (void)dispatch_cmd("proto_locked_sc", OP_SCALAR_SET, 3U, 0U, 1U, 0U, 0U, ST_ERR_LOCKED);

    /* 2. LT_HELLO pages 0..2 + bad page + non-zero padding (while locked!). */
    d32 = dispatch_cmd("hello_p0_locked", OP_HELLO, 0U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("hello_p0_val", d32, 0x010BC080U);
    d32 = dispatch_cmd("hello_p1", OP_HELLO, 1U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("hello_p1_fp", d32, 0x374D464BU);
    d32 = dispatch_cmd("hello_p2", OP_HELLO, 2U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("hello_p2_caps", d32, 0x10070007U);
    (void)dispatch_cmd("hello_bad_p3", OP_HELLO, 3U, 0U, 0U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("hello_nz_pad", OP_HELLO, 0U, 1U, 0U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("hello_nz_pad2", OP_HELLO, 0U, 0U, 0U, 0U, 1U, ST_ERR_ARG);

    /* 3. LT_UNLOCK: invalid mode, wrong key, valid unlock, clearing prep/stream, LOCK_KEEP_RAM. */
    *u8p(ST_PREP_VALID) = 1U;
    *u8p(ST_STREAM_ACTIVE) = 1U;
    {
        uint32_t k = session_key();
        (void)dispatch_cmd("unlock_bad_mode", OP_UNLOCK,
                           (uint8_t)(k >> 24), (uint8_t)(k >> 16),
                           (uint8_t)(k >> 8), (uint8_t)k, 2U, ST_ERR_ARG);
        CHECK_EQ("unlock_bm_clr_prep", *u8p(ST_PREP_VALID), 0U);
        CHECK_EQ("unlock_bm_clr_stream", *u8p(ST_STREAM_ACTIVE), 0U);

        (void)dispatch_cmd("unlock_bad_key", OP_UNLOCK, 0x11U, 0x22U, 0x33U, 0x44U, 0U, ST_ERR_LOCKED);
        CHECK_EQ("unlock_bk_still_locked", *u8p(ST_UNLOCKED), 0U);

        *u8p(ST_PREP_VALID) = 1U;
        *u8p(ST_STREAM_ACTIVE) = 1U;
        unlock_session("unlock_ok");
        CHECK_EQ("unlock_now_open", *u8p(ST_UNLOCKED), 1U);
        CHECK_EQ("unlock_clr_prep", *u8p(ST_PREP_VALID), 0U);
        CHECK_EQ("unlock_clr_stream", *u8p(ST_STREAM_ACTIVE), 0U);
    }

    /* 4. LT_MAP_PREP / LT_MAP_COMMIT negatives + all 5 ROM windows + aligned/unaligned copy_flash. */
    (void)dispatch_cmd("mp_oob_slot", OP_MAP_PREP, 16U, 0x00U, 0xA0U, 0x00U, 1U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("mp_bad_flags", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0x00U, 0x08U, ST_ERR_ARG);
    (void)dispatch_cmd("mp_both_axes", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0x00U, 0x06U, ST_ERR_ARG);
    (void)dispatch_cmd("mp_zero_rom", OP_MAP_PREP, 0U, 0x00U, 0x00U, 0x00U, 1U, ST_ERR_ARG);

    /* Commit without prep -> ERR_SLOT_STATE. */
    (void)dispatch_cmd("mc_no_prep", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 16U, ST_ERR_SLOT_STATE);
    /* Wrong slot -> ERR_SLOT_STATE and clears prep_valid. */
    (void)dispatch_cmd("mp_wrong_s", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0x00U, 1U, ST_OK);
    (void)dispatch_cmd("mc_wrong_s", OP_MAP_COMMIT, 1U, 0U, 0U, 0U, 16U, ST_ERR_SLOT_STATE);
    CHECK_EQ("mc_ws_clr_prep", *u8p(ST_PREP_VALID), 0U);

    /* Length 0, length 1025, unaligned pool_off, pool_off+len > pool_size. */
    (void)dispatch_cmd("mp_len0", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0x00U, 1U, ST_OK);
    (void)dispatch_cmd("mc_len0", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 0U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("mp_len1025", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0x00U, 1U, ST_OK);
    (void)dispatch_cmd("mc_len1025", OP_MAP_COMMIT, 0U, 0U, 0U, 0x04U, 0x01U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("mp_unalign", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0x00U, 1U, ST_OK);
    (void)dispatch_cmd("mc_unalign", OP_MAP_COMMIT, 0U, 0U, 2U, 0U, 16U, ST_ERR_ARG);
    (void)dispatch_cmd("mp_pool_oob", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0x00U, 1U, ST_OK);
    (void)dispatch_cmd("mc_pool_oob", OP_MAP_COMMIT, 0U, 0x0BU, 0xB8U, 0U, 12U, ST_ERR_BOUNDS);

    /* Axis min lengths: u8 len=1, u16 len=2, u16 len=5 (odd). */
    (void)dispatch_cmd("mp_u8_l1", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0x00U, FLAG_AXIS_U8_MONO, ST_OK);
    (void)dispatch_cmd("mc_u8_l1", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 1U, ST_ERR_ARG);
    (void)dispatch_cmd("mp_u16_l2", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0x00U, FLAG_AXIS_U16_MONO, ST_OK);
    (void)dispatch_cmd("mc_u16_l2", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 2U, ST_ERR_ARG);
    (void)dispatch_cmd("mp_u16_l5", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0x00U, FLAG_AXIS_U16_MONO, ST_OK);
    (void)dispatch_cmd("mc_u16_l5", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 5U, ST_ERR_ARG);

    /* Out-of-window & cross-window ROM spans. */
    (void)dispatch_cmd("mp_win_lo", OP_MAP_PREP, 0U, 0x00U, 0x81U, 0xFCU, 1U, ST_OK);
    (void)dispatch_cmd("mc_win_lo", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 4U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("mp_win_x", OP_MAP_PREP, 0U, 0x01U, 0xFFU, 0xF8U, 1U, ST_OK);
    (void)dispatch_cmd("mc_win_x", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 16U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("mp_win_hi", OP_MAP_PREP, 0U, 0x0DU, 0x40U, 0xC0U, 1U, ST_OK);
    (void)dispatch_cmd("mc_win_hi", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 4U, ST_ERR_BOUNDS);

    /* Positive mapping across ALL 5 ROM windows (including aligned 4B-mult, aligned+tail, unaligned!)
     * AND explicit ST_STREAM_ACTIVE -> 0 checks after LT_MAP_PREP and LT_MAP_COMMIT. */
    (void)dispatch_cmd("mp_set_stream", OP_STREAM_SET, 0x01U, 0x00U, 0U, 4U, 0U, ST_OK);
    CHECK_EQ("mp_stream_was_active", *u8p(ST_STREAM_ACTIVE), 1U);
    (void)dispatch_cmd("win0_prep", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0x40U, FLAG_COPY_FLASH, ST_OK);
    CHECK_EQ("mp_cleared_stream", *u8p(ST_STREAM_ACTIVE), 0U);
    (void)dispatch_cmd("mc_set_stream", OP_STREAM_SET, 0x01U, 0x00U, 0U, 4U, 0U, ST_OK);
    CHECK_EQ("mc_stream_was_active", *u8p(ST_STREAM_ACTIVE), 1U);
    CHECK_EQ("mc_prep_still_valid", *u8p(ST_PREP_VALID), 1U);
    (void)dispatch_cmd("win0_commit", OP_MAP_COMMIT, 0U, 0x00U, 0x00U, 0x00U, 16U, ST_OK);
    CHECK_EQ("mc_cleared_stream", *u8p(ST_STREAM_ACTIVE), 0U);
    map_slot_flash("win1_tail",    1U, 0x000D2400U, FLAG_COPY_FLASH, 0x010U, 6U);  /* 32-bit + 2B tail */
    map_slot_flash("win2_unalign", 2U, 0x000D2501U, FLAG_COPY_FLASH, 0x018U, 5U);  /* byte-only unaligned */
    map_slot_flash("win3_dfco",    3U, 0x000D3F80U, FLAG_COPY_FLASH, 0x020U, 16U);
    map_slot_flash("win4_idle",    4U, 0x000D4080U, FLAG_COPY_FLASH, 0x030U, 8U);
    for (i = 0U; i < 16U; ++i) CHECK_EQ("win0_bytes", *u8p(LT_POOL + i), *u8p(TBL_U8_MISS_ROM + i));
    for (i = 0U; i < 6U; ++i) CHECK_EQ("win1_bytes", *u8p(LT_POOL + 0x010U + i), *u8p(0x000D2400U + i));
    for (i = 0U; i < 5U; ++i) CHECK_EQ("win2_bytes", *u8p(LT_POOL + 0x018U + i), *u8p(0x000D2501U + i));

    /* Busy slot, duplicate rom_addr, overlapping active pool span. */
    (void)dispatch_cmd("mp_busy", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0x80U, 1U, ST_ERR_SLOT_STATE);
    (void)dispatch_cmd("mp_dup", OP_MAP_PREP, 5U, 0x00U, 0xA0U, 0x40U, 1U, ST_ERR_SLOT_STATE);
    (void)dispatch_cmd("mp_ov", OP_MAP_PREP, 5U, 0x00U, 0xA0U, 0x80U, 1U, ST_OK);
    (void)dispatch_cmd("mc_ov", OP_MAP_COMMIT, 5U, 0U, 0x0CU, 0U, 8U, ST_ERR_BOUNDS);

    /* copy_flash == 0 with unsigned monotonicity across 0x7F/0x80 and 0x7FFF/0x8000! */
    *u8p(LT_POOL + 0x040U) = 0x7FU; *u8p(LT_POOL + 0x041U) = 0x80U;
    *u8p(LT_POOL + 0x042U) = 0x7FU; *u8p(LT_POOL + 0x043U) = 0x90U;
    (void)dispatch_cmd("mp_u8_badm", OP_MAP_PREP, 5U, 0x00U, 0xA1U, 0x00U, FLAG_AXIS_U8_MONO, ST_OK);
    (void)dispatch_cmd("mc_u8_badm", OP_MAP_COMMIT, 5U, 0U, 0x40U, 0U, 4U, ST_ERR_ARG);
    *u8p(LT_POOL + 0x040U) = 0x00U; *u8p(LT_POOL + 0x041U) = 0x7FU;
    *u8p(LT_POOL + 0x042U) = 0x80U; *u8p(LT_POOL + 0x043U) = 0x80U;
    *u8p(LT_POOL + 0x044U) = 0xFFU; /* 5-byte odd-length u8 axis! */
    map_slot_flash("mc_u8_goodm", 5U, 0x0000A100U, FLAG_AXIS_U8_MONO, 0x040U, 5U);

    *u16p(LT_POOL + 0x050U) = 0x7FFFU; *u16p(LT_POOL + 0x052U) = 0x8000U;
    *u16p(LT_POOL + 0x054U) = 0x7FFFU; *u16p(LT_POOL + 0x056U) = 0x9000U;
    (void)dispatch_cmd("mp_u16_badm", OP_MAP_PREP, 6U, 0x00U, 0xA1U, 0x20U, FLAG_AXIS_U16_MONO, ST_OK);
    (void)dispatch_cmd("mc_u16_badm", OP_MAP_COMMIT, 6U, 0U, 0x50U, 0U, 8U, ST_ERR_ARG);
    *u16p(LT_POOL + 0x050U) = 0x0000U; *u16p(LT_POOL + 0x052U) = 0x7FFFU;
    *u16p(LT_POOL + 0x054U) = 0x8000U; *u16p(LT_POOL + 0x056U) = 0xFFFFU;
    map_slot_flash("mc_u16_goodm", 6U, 0x0000A120U, FLAG_AXIS_U16_MONO, 0x050U, 8U);

    /* 5. LT_UNLOCK(mode=1) LOCK_KEEP_RAM preserves active slots while locking! */
    {
        uint32_t k = session_key();
        (void)dispatch_cmd("lock_keep_ram", OP_UNLOCK,
                           (uint8_t)(k >> 24), (uint8_t)(k >> 16),
                           (uint8_t)(k >> 8), (uint8_t)k, 1U, ST_OK);
        CHECK_EQ("lkr_locked", *u8p(ST_UNLOCKED), 0U);
        CHECK_EQ("lkr_active_kept", *u8p(ST_ACTIVE_COUNT), 7U);
        CHECK_EQ("lkr_scan_kept", *u8p(ST_SCAN_LIMIT), 7U);
        (void)dispatch_cmd("lkr_reject_ws", OP_WRITE_SMALL, 0U, 0U, 0U, 1U, 0U, ST_ERR_LOCKED);
        unlock_session("lkr_reunlock");
    }

    /* 6. LT_UNMAP: negatives, hole, scan_limit recompute, gen preserved! */
    (void)dispatch_cmd("unmap_nz_arg", OP_UNMAP, 0U, 1U, 0U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("unmap_oob", OP_UNMAP, 16U, 0U, 0U, 0U, 0U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("unmap_inact", OP_UNMAP, 10U, 0U, 0U, 0U, 0U, ST_ERR_SLOT_STATE);
    /* Unmap slot 1 (hole) -> scan_limit stays 7, gen stays 1, clears ST_STREAM_ACTIVE! */
    (void)dispatch_cmd("unmap_set_stream", OP_STREAM_SET, 0x01U, 0x00U, 0U, 4U, 0U, ST_OK);
    CHECK_EQ("unmap_stream_was_active", *u8p(ST_STREAM_ACTIVE), 1U);
    (void)dispatch_cmd("unmap_hole", OP_UNMAP, 1U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("unmap_cleared_stream", *u8p(ST_STREAM_ACTIVE), 0U);
    CHECK_EQ("unmap_hole_scan", *u8p(ST_SCAN_LIMIT), 7U);
    CHECK_EQ("unmap_hole_gen_kept", *u8p(LT_REDIRECT_META + 1U * 4U + 3U), 1U);
    /* Remap slot 1 -> gen increments 1 -> 2! */
    map_slot_flash("remap_slot1", 1U, 0x000D2400U, FLAG_COPY_FLASH, 0x010U, 6U);
    CHECK_EQ("remap_slot1_gen2", *u8p(LT_REDIRECT_META + 1U * 4U + 3U), 2U);
    /* Unmap top slot 6 -> scan_limit drops to 6. */
    (void)dispatch_cmd("unmap_top6", OP_UNMAP, 6U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("unmap_top6_scan", *u8p(ST_SCAN_LIMIT), 6U);

    /* 7. LT_WRITE_SMALL: 1B/2B, val1!=0, unaligned u16, bounds, axis overlap (including odd end!), cancels stream. */
    /* Start a mode=1 stream then verify LT_WRITE_SMALL cancels it! */
    (void)dispatch_cmd("ws_prep_stream", OP_STREAM_SET, 0x01U, 0x00U, 0U, 16U, 1U, ST_OK);
    CHECK_EQ("ws_stream_on", *u8p(ST_STREAM_ACTIVE), 1U);
    /* 1B write at pool_off=0x00 (hdr = 0x0000), seq=0x37, val0=0x5A, val1=0 -> echoes 0x37! */
    d32 = dispatch_cmd("ws_1b_ok", OP_WRITE_SMALL, 0x00U, 0x00U, 0x37U, 0x5AU, 0x00U, ST_OK);
    CHECK_EQ("ws_1b_seq", d32, 0x37000000U);
    CHECK_EQ("ws_1b_ram", *u8p(LT_POOL), 0x5AU);
    CHECK_EQ("ws_canceled_stream", *u8p(ST_STREAM_ACTIVE), 0U);
    /* 1B write with val1 != 0 -> ERR_ARG. */
    (void)dispatch_cmd("ws_1b_nz_v1", OP_WRITE_SMALL, 0x00U, 0x00U, 1U, 0x5AU, 0x01U, ST_ERR_ARG);
    /* 2B write at even pool_off=0x02 (hdr = (2<<1)|1 = 5), seq=0x42, val=0xBEEF. */
    d32 = dispatch_cmd("ws_2b_ok", OP_WRITE_SMALL, 0x00U, 0x05U, 0x42U, 0xBEU, 0xEFU, ST_OK);
    CHECK_EQ("ws_2b_seq", d32, 0x42000000U);
    CHECK_EQ("ws_2b_ram", *u16p(LT_POOL + 2U), 0xBEEFU);
    /* 2B write at odd pool_off=0x03 (hdr = (3<<1)|1 = 7) -> ERR_ARG. */
    (void)dispatch_cmd("ws_2b_odd", OP_WRITE_SMALL, 0x00U, 0x07U, 2U, 0x12U, 0x34U, ST_ERR_ARG);
    /* Out-of-bounds: off=3008 (0x0BC0), w2=0 -> hdr = 0x1780 -> ERR_BOUNDS. */
    (void)dispatch_cmd("ws_oob", OP_WRITE_SMALL, 0x17U, 0x80U, 3U, 0x11U, 0x00U, ST_ERR_BOUNDS);
    /* Axis overlap: slot 5 is 5-byte u8 axis at [0x40, 0x45). */
    /* 1B at 0x42 -> ERR_ARG. */
    (void)dispatch_cmd("ws_axis_in", OP_WRITE_SMALL, 0x00U, 0x84U, 4U, 0x80U, 0x00U, ST_ERR_ARG);
    /* 2B at 0x44 (hdr = (0x44<<1)|1 = 0x89) crosses odd end 0x45 -> ERR_ARG! */
    (void)dispatch_cmd("ws_axis_odd_end", OP_WRITE_SMALL, 0x00U, 0x89U, 5U, 0x80U, 0x90U, ST_ERR_ARG);
    /* 1B at 0x45 (hdr = 0x8A) is immediately AFTER axis -> OK! */
    (void)dispatch_cmd("ws_axis_after", OP_WRITE_SMALL, 0x00U, 0x8AU, 6U, 0x77U, 0x00U, ST_OK);

    /* 8. LT_STREAM_SET / DATA / COMMIT: all 3 commit modes + 1024B seq wrap + all negatives! */
    /* Stream negatives before active stream. */
    (void)dispatch_cmd("sd_no_stream", OP_STREAM_DATA, 0U, 1U, 2U, 3U, 4U, ST_ERR_SLOT_STATE);
    (void)dispatch_cmd("sc_no_stream", OP_STREAM_COMMIT, 0U, 0U, 0xFFU, 0U, 0U, ST_ERR_SLOT_STATE);
    (void)dispatch_cmd("ss_bad_mode", OP_STREAM_SET, 0U, 0U, 0U, 4U, 2U, ST_ERR_ARG);
    (void)dispatch_cmd("ss_m0_len0", OP_STREAM_SET, 0U, 0U, 0U, 0U, 0U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("ss_m0_len65", OP_STREAM_SET, 0U, 0U, 0U, 65U, 0U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("ss_m0_oob", OP_STREAM_SET, 0x0BU, 0xB8U, 0U, 16U, 0U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("ss_m1_len0", OP_STREAM_SET, 0x01U, 0x00U, 0U, 0U, 1U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("ss_m1_len1025", OP_STREAM_SET, 0x01U, 0x00U, 0x04U, 0x01U, 1U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("ss_m1_unalign", OP_STREAM_SET, 0x01U, 0x02U, 0U, 16U, 1U, ST_ERR_ARG);
    (void)dispatch_cmd("ss_m1_oob", OP_STREAM_SET, 0x0BU, 0xB8U, 0U, 16U, 1U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("ss_m1_overlap", OP_STREAM_SET, 0x00U, 0x00U, 0U, 16U, 1U, ST_ERR_BOUNDS);

    /* Mode 0 -> commit_mode 0 with non-multiple-of-4 length (5 bytes), tail CRC, non-zero tail reject, bad seq, extra data! */
    {
        static const uint8_t pay5[5] = {0x11U, 0x22U, 0x33U, 0x44U, 0x55U};
        uint16_t scrc = crc16_ccitt(pay5, 5U);

        (void)dispatch_cmd("ss_m0_5b", OP_STREAM_SET, 0x00U, 0x80U, 0U, 5U, 0U, ST_OK);
        /* Verify LT_HELLO page=0 reports stream_active bit (0x40)! */
        d32 = dispatch_cmd("hello_stream_bit", OP_HELLO, 0U, 0U, 0U, 0U, 0U, ST_OK);
        CHECK_EQ("hello_has_stream_bit", d32 & 0x40U, 0x40U);
        /* Bad seq -> ERR_SEQ. */
        (void)dispatch_cmd("sd_bad_seq", OP_STREAM_DATA, 1U, 0x11U, 0x22U, 0x33U, 0x44U, ST_ERR_SEQ);
        /* Good chunk 0 (4 bytes). */
        d32 = dispatch_cmd("sd_c0", OP_STREAM_DATA, 0U, 0x11U, 0x22U, 0x33U, 0x44U, ST_OK);
        CHECK_EQ("sd_c0_seq", d32, 0x00000000U);
        /* Non-zero unused tail byte on 1-byte final chunk -> ERR_ARG (cursor does not advance!). */
        (void)dispatch_cmd("sd_nz_tail", OP_STREAM_DATA, 1U, 0x55U, 0x00U, 0x00U, 0x01U, ST_ERR_ARG);
        /* Good final chunk 1 (1 byte + 3 zeros). */
        d32 = dispatch_cmd("sd_c1", OP_STREAM_DATA, 1U, 0x55U, 0x00U, 0x00U, 0x00U, ST_OK);
        CHECK_EQ("sd_c1_seq", d32, 0x01000000U);
        /* Extra data after remaining==0 -> ERR_BOUNDS. */
        (void)dispatch_cmd("sd_extra", OP_STREAM_DATA, 2U, 0U, 0U, 0U, 0U, ST_ERR_BOUNDS);
        /* Non-zero pad byte on commit -> ERR_ARG (clears stream_active). */
        (void)dispatch_cmd("sc_nz_pad", OP_STREAM_COMMIT, (uint8_t)(scrc >> 8), (uint8_t)scrc, 0xFFU, 0U, 1U, ST_ERR_ARG);
        /* Incomplete stream commit -> ERR_BOUNDS. */
        (void)dispatch_cmd("ss_incomp", OP_STREAM_SET, 0x00U, 0x80U, 0U, 5U, 0U, ST_OK);
        (void)dispatch_cmd("sc_incomp", OP_STREAM_COMMIT, (uint8_t)(scrc >> 8), (uint8_t)scrc, 0xFFU, 0U, 0U, ST_ERR_BOUNDS);
        /* Bad stream CRC -> ERR_STREAM_CRC. */
        (void)dispatch_cmd("ss_badcrc", OP_STREAM_SET, 0x00U, 0x80U, 0U, 5U, 0U, ST_OK);
        (void)dispatch_cmd("sd_bc0", OP_STREAM_DATA, 0U, 0x11U, 0x22U, 0x33U, 0x44U, ST_OK);
        (void)dispatch_cmd("sd_bc1", OP_STREAM_DATA, 1U, 0x55U, 0U, 0U, 0U, ST_OK);
        (void)dispatch_cmd("sc_badcrc", OP_STREAM_COMMIT, (uint8_t)((scrc ^ 1U) >> 8), (uint8_t)(scrc ^ 1U), 0xFFU, 0U, 0U, ST_ERR_STREAM_CRC);
        /* Invalid commit_mode=3 -> ERR_ARG. */
        (void)dispatch_cmd("ss_badcm", OP_STREAM_SET, 0x00U, 0x80U, 0U, 5U, 0U, ST_OK);
        (void)dispatch_cmd("sd_bm0", OP_STREAM_DATA, 0U, 0x11U, 0x22U, 0x33U, 0x44U, ST_OK);
        (void)dispatch_cmd("sd_bm1", OP_STREAM_DATA, 1U, 0x55U, 0U, 0U, 0U, ST_OK);
        (void)dispatch_cmd("sc_badcm", OP_STREAM_COMMIT, (uint8_t)(scrc >> 8), (uint8_t)scrc, 0xFFU, 3U, 0U, ST_ERR_ARG);
        /* Positive commit_mode=0 with slot=0xFF into inactive pool [0x80, 0x85)! */
        (void)dispatch_cmd("ss_m0_ok", OP_STREAM_SET, 0x00U, 0x80U, 0U, 5U, 0U, ST_OK);
        (void)dispatch_cmd("sd_ok0", OP_STREAM_DATA, 0U, 0x11U, 0x22U, 0x33U, 0x44U, ST_OK);
        (void)dispatch_cmd("sd_ok1", OP_STREAM_DATA, 1U, 0x55U, 0U, 0U, 0U, ST_OK);
        (void)dispatch_cmd("sc_m0_ok", OP_STREAM_COMMIT, (uint8_t)(scrc >> 8), (uint8_t)scrc, 0xFFU, 0U, 0U, ST_OK);
        for (i = 0U; i < 5U; ++i) CHECK_EQ("sc_m0_bytes", *u8p(LT_POOL + 0x80U + i), pay5[i]);
    }

    /* commit_mode=0 negatives & positives on active slots (cross-slot, inactive, oob, partial-axis, bad-mono, good-axis, active-subpatch). */
    {
        static const uint8_t b4[4] = {0xAAU, 0xBBU, 0xCCU, 0xDDU};
        uint16_t c4 = crc16_ccitt(b4, 4U);
        /* slot=0xFF overlapping active slot 0 -> ERR_BOUNDS. */
        (void)dispatch_cmd("ss_ovff", OP_STREAM_SET, 0U, 0U, 0U, 4U, 0U, ST_OK);
        (void)dispatch_cmd("sd_ovff", OP_STREAM_DATA, 0U, b4[0], b4[1], b4[2], b4[3], ST_OK);
        (void)dispatch_cmd("sc_ovff", OP_STREAM_COMMIT, (uint8_t)(c4 >> 8), (uint8_t)c4, 0xFFU, 0U, 0U, ST_ERR_BOUNDS);
        /* slot >= 16 -> ERR_BOUNDS. */
        (void)dispatch_cmd("ss_s16", OP_STREAM_SET, 0U, 0U, 0U, 4U, 0U, ST_OK);
        (void)dispatch_cmd("sd_s16", OP_STREAM_DATA, 0U, b4[0], b4[1], b4[2], b4[3], ST_OK);
        (void)dispatch_cmd("sc_s16", OP_STREAM_COMMIT, (uint8_t)(c4 >> 8), (uint8_t)c4, 16U, 0U, 0U, ST_ERR_BOUNDS);
        /* inactive slot 10 -> ERR_SLOT_STATE. */
        (void)dispatch_cmd("ss_sin", OP_STREAM_SET, 0U, 0U, 0U, 4U, 0U, ST_OK);
        (void)dispatch_cmd("sd_sin", OP_STREAM_DATA, 0U, b4[0], b4[1], b4[2], b4[3], ST_OK);
        (void)dispatch_cmd("sc_sin", OP_STREAM_COMMIT, (uint8_t)(c4 >> 8), (uint8_t)c4, 10U, 0U, 0U, ST_ERR_SLOT_STATE);
        /* cross-slot (pool_off=0x0E, len=4 crosses end of slot 0 [0..16)) -> ERR_BOUNDS. */
        (void)dispatch_cmd("ss_xslot", OP_STREAM_SET, 0U, 0x0EU, 0U, 4U, 0U, ST_OK);
        (void)dispatch_cmd("sd_xslot", OP_STREAM_DATA, 0U, b4[0], b4[1], b4[2], b4[3], ST_OK);
        (void)dispatch_cmd("sc_xslot", OP_STREAM_COMMIT, (uint8_t)(c4 >> 8), (uint8_t)c4, 0U, 0U, 0U, ST_ERR_BOUNDS);
        /* valid sub-patch inside slot 0 [4..8)! */
        (void)dispatch_cmd("ss_sub0", OP_STREAM_SET, 0U, 4U, 0U, 4U, 0U, ST_OK);
        (void)dispatch_cmd("sd_sub0", OP_STREAM_DATA, 0U, b4[0], b4[1], b4[2], b4[3], ST_OK);
        (void)dispatch_cmd("sc_sub0", OP_STREAM_COMMIT, (uint8_t)(c4 >> 8), (uint8_t)c4, 0U, 0U, 0U, ST_OK);
        CHECK_EQ("sc_sub0_val", *u32p(LT_POOL + 4U), 0xAABBCCDDU);

        /* Partial-axis on slot 5 ([0x40, 0x45)) -> ERR_ARG! */
        (void)dispatch_cmd("ss_paxis", OP_STREAM_SET, 0U, 0x40U, 0U, 4U, 0U, ST_OK);
        (void)dispatch_cmd("sd_paxis", OP_STREAM_DATA, 0U, 10U, 20U, 30U, 40U, ST_OK);
        {
            static const uint8_t pa[4] = {10U, 20U, 30U, 40U};
            uint16_t cpa = crc16_ccitt(pa, 4U);
            (void)dispatch_cmd("sc_paxis", OP_STREAM_COMMIT, (uint8_t)(cpa >> 8), (uint8_t)cpa, 5U, 0U, 0U, ST_ERR_ARG);
        }
        /* Non-monotonic full-axis on slot 5 -> ERR_ARG! */
        {
            static const uint8_t bad5[5] = {10U, 30U, 20U, 40U, 50U};
            uint16_t cb5 = crc16_ccitt(bad5, 5U);
            (void)dispatch_cmd("ss_baxis", OP_STREAM_SET, 0U, 0x40U, 0U, 5U, 0U, ST_OK);
            (void)dispatch_cmd("sd_ba0", OP_STREAM_DATA, 0U, 10U, 30U, 20U, 40U, ST_OK);
            (void)dispatch_cmd("sd_ba1", OP_STREAM_DATA, 1U, 50U, 0U, 0U, 0U, ST_OK);
            (void)dispatch_cmd("sc_baxis", OP_STREAM_COMMIT, (uint8_t)(cb5 >> 8), (uint8_t)cb5, 5U, 0U, 0U, ST_ERR_ARG);
        }
        /* Valid monotonic full-axis replacement on slot 5 -> OK! */
        {
            static const uint8_t ok5[5] = {10U, 20U, 30U, 40U, 50U};
            uint16_t cok5 = crc16_ccitt(ok5, 5U);
            (void)dispatch_cmd("ss_gaxis", OP_STREAM_SET, 0U, 0x40U, 0U, 5U, 0U, ST_OK);
            (void)dispatch_cmd("sd_ga0", OP_STREAM_DATA, 0U, 10U, 20U, 30U, 40U, ST_OK);
            (void)dispatch_cmd("sd_ga1", OP_STREAM_DATA, 1U, 50U, 0U, 0U, 0U, ST_OK);
            (void)dispatch_cmd("sc_gaxis", OP_STREAM_COMMIT, (uint8_t)(cok5 >> 8), (uint8_t)cok5, 5U, 0U, 0U, ST_OK);
            CHECK_EQ("sc_gaxis_v", *u8p(LT_POOL + 0x44U), 50U);
        }

        /* Remap slot 6 as FLAG_AXIS_U16_MONO ([0x50, 0x58), gen 1 -> 2) for u16 stream-commit tests! */
        *u16p(LT_POOL + 0x50U) = 0x0100U; *u16p(LT_POOL + 0x52U) = 0x0200U;
        *u16p(LT_POOL + 0x54U) = 0x0300U; *u16p(LT_POOL + 0x56U) = 0x0400U;
        map_slot_flash("remap_u16_slot6", 6U, 0x0000A120U, FLAG_AXIS_U16_MONO, 0x050U, 8U);
        CHECK_EQ("u16_s6_gen2", *u8p(LT_REDIRECT_META + 6U * 4U + 3U), 2U);

        /* FLAG_AXIS_U16_MONO commit_mode=0: pool_off < s_off -> ERR_BOUNDS; pool_off > s_off -> ERR_ARG! */
        {
            static const uint8_t u16_p6[6] = {0x02U, 0x00U, 0x03U, 0x00U, 0x04U, 0x00U};
            static const uint8_t u16_bad[8] = {0x7FU, 0xFFU, 0x80U, 0x00U, 0x7FU, 0xFFU, 0x90U, 0x00U};
            static const uint8_t u16_ok[8] = {0x00U, 0x00U, 0x7FU, 0xFFU, 0x80U, 0x00U, 0xFFU, 0xFFU};
            uint16_t c_p6 = crc16_ccitt(u16_p6, 6U);
            uint16_t c_bad = crc16_ccitt(u16_bad, 8U);
            uint16_t c_ok = crc16_ccitt(u16_ok, 8U);

            /* pool_off < s_off (0x4E < 0x50) -> ERR_BOUNDS. */
            (void)dispatch_cmd("ss_u16_lt", OP_STREAM_SET, 0U, 0x4EU, 0U, 8U, 0U, ST_OK);
            (void)dispatch_cmd("sd_u16_lt0", OP_STREAM_DATA, 0U, u16_ok[0], u16_ok[1], u16_ok[2], u16_ok[3], ST_OK);
            (void)dispatch_cmd("sd_u16_lt1", OP_STREAM_DATA, 1U, u16_ok[4], u16_ok[5], u16_ok[6], u16_ok[7], ST_OK);
            (void)dispatch_cmd("sc_u16_lt", OP_STREAM_COMMIT, (uint8_t)(c_ok >> 8), (uint8_t)c_ok, 6U, 0U, 0U, ST_ERR_BOUNDS);

            /* pool_off > s_off (0x52 > 0x50, fits inside [0x50, 0x58)) -> ERR_ARG! */
            (void)dispatch_cmd("ss_u16_gt", OP_STREAM_SET, 0U, 0x52U, 0U, 6U, 0U, ST_OK);
            (void)dispatch_cmd("sd_u16_gt0", OP_STREAM_DATA, 0U, u16_p6[0], u16_p6[1], u16_p6[2], u16_p6[3], ST_OK);
            (void)dispatch_cmd("sd_u16_gt1", OP_STREAM_DATA, 1U, u16_p6[4], u16_p6[5], 0U, 0U, ST_OK);
            (void)dispatch_cmd("sc_u16_gt", OP_STREAM_COMMIT, (uint8_t)(c_p6 >> 8), (uint8_t)c_p6, 6U, 0U, 0U, ST_ERR_ARG);

            /* Decreasing u16 axis (0x8000 -> 0x7FFF) -> ERR_ARG! */
            (void)dispatch_cmd("ss_u16_dec", OP_STREAM_SET, 0U, 0x50U, 0U, 8U, 0U, ST_OK);
            (void)dispatch_cmd("sd_u16_dec0", OP_STREAM_DATA, 0U, u16_bad[0], u16_bad[1], u16_bad[2], u16_bad[3], ST_OK);
            (void)dispatch_cmd("sd_u16_dec1", OP_STREAM_DATA, 1U, u16_bad[4], u16_bad[5], u16_bad[6], u16_bad[7], ST_OK);
            (void)dispatch_cmd("sc_u16_dec", OP_STREAM_COMMIT, (uint8_t)(c_bad >> 8), (uint8_t)c_bad, 6U, 0U, 0U, ST_ERR_ARG);
            CHECK_EQ("sc_u16_dec_unchanged", *u16p(LT_POOL + 0x50U), 0x0100U);

            /* Valid monotonic u16 full-axis replacement across 0x7FFF/0x8000 -> OK! */
            (void)dispatch_cmd("ss_u16_ok", OP_STREAM_SET, 0U, 0x50U, 0U, 8U, 0U, ST_OK);
            (void)dispatch_cmd("sd_u16_ok0", OP_STREAM_DATA, 0U, u16_ok[0], u16_ok[1], u16_ok[2], u16_ok[3], ST_OK);
            (void)dispatch_cmd("sd_u16_ok1", OP_STREAM_DATA, 1U, u16_ok[4], u16_ok[5], u16_ok[6], u16_ok[7], ST_OK);
            (void)dispatch_cmd("sc_u16_ok", OP_STREAM_COMMIT, (uint8_t)(c_ok >> 8), (uint8_t)c_ok, 6U, 0U, 0U, ST_OK);
            CHECK_EQ("sc_u16_ok_v2", *u16p(LT_POOL + 0x54U), 0x8000U);
            CHECK_EQ("sc_u16_ok_v3", *u16p(LT_POOL + 0x56U), 0xFFFFU);
        }
        /* mode mismatch: stream_mode=0 with commit_mode=1 and commit_mode=2 -> ERR_ARG. */
        (void)dispatch_cmd("ss_mm1", OP_STREAM_SET, 0U, 0x80U, 0U, 4U, 0U, ST_OK);
        (void)dispatch_cmd("sd_mm1", OP_STREAM_DATA, 0U, b4[0], b4[1], b4[2], b4[3], ST_OK);
        (void)dispatch_cmd("sc_mm1", OP_STREAM_COMMIT, (uint8_t)(c4 >> 8), (uint8_t)c4, 0U, 1U, 0U, ST_ERR_ARG);
        (void)dispatch_cmd("ss_mm2", OP_STREAM_SET, 0U, 0x80U, 0U, 4U, 0U, ST_OK);
        (void)dispatch_cmd("sd_mm2", OP_STREAM_DATA, 0U, b4[0], b4[1], b4[2], b4[3], ST_OK);
        (void)dispatch_cmd("sc_mm2", OP_STREAM_COMMIT, (uint8_t)(c4 >> 8), (uint8_t)c4, 0xFFU, 2U, 0U, ST_ERR_ARG);
    }

    /* Mode 1 -> commit_mode=1 (ping-pong) + commit_mode=2 (verify-only, 1024 B with seq wrap 255->0!). */
    {
        uint16_t crc16 = 0xFFFFU;
        uint8_t chunk[4];
        /* 1024 B stream into inactive pool @ 0x0200 (mode=1) -> 256 frames (seq 0..255 -> wraps to 0!). */
        (void)dispatch_cmd("ss_1024", OP_STREAM_SET, 0x02U, 0x00U, 0x04U, 0x00U, 1U, ST_OK);
        for (i = 0U; i < 256U; ++i) {
            chunk[0] = (uint8_t)i;
            chunk[1] = (uint8_t)(i ^ 0x5AU);
            chunk[2] = (uint8_t)(255U - i);
            chunk[3] = (uint8_t)((i * 3U) & 0xFFU);
            crc16 = crc16_update(crc16, chunk, 4U);
            d32 = dispatch_cmd("sd_1024", OP_STREAM_DATA, (uint8_t)i,
                               chunk[0], chunk[1], chunk[2], chunk[3], ST_OK);
            CHECK_EQ("sd_1024_seq", d32 >> 24, i);
        }
        CHECK_EQ("sd_1024_wrapped_seq", *u8p(ST_STREAM_SEQ), 0U);
        /* commit_mode=2 with slot != 0xFF -> ERR_ARG! */
        (void)dispatch_cmd("sc_m2_bad_slot", OP_STREAM_COMMIT,
                           (uint8_t)(crc16 >> 8), (uint8_t)crc16, 0U, 2U, 0U, ST_ERR_ARG);

        /* Re-verify commit_mode=2 positive (slot=0xFF) on 8-byte stream. */
        {
            static const uint8_t v8[8] = {1U, 2U, 3U, 4U, 5U, 6U, 7U, 8U};
            uint16_t cv8 = crc16_ccitt(v8, 8U);
            (void)dispatch_cmd("ss_m2_ok", OP_STREAM_SET, 0x01U, 0x00U, 0U, 8U, 1U, ST_OK);
            (void)dispatch_cmd("sd_m2_0", OP_STREAM_DATA, 0U, 1U, 2U, 3U, 4U, ST_OK);
            (void)dispatch_cmd("sd_m2_1", OP_STREAM_DATA, 1U, 5U, 6U, 7U, 8U, ST_OK);
            (void)dispatch_cmd("sc_m2_ok", OP_STREAM_COMMIT, (uint8_t)(cv8 >> 8), (uint8_t)cv8, 0xFFU, 2U, 0U, ST_OK);
        }

        /* Mode 1 -> commit_mode=0 rejected -> ERR_ARG. */
        {
            static const uint8_t p4[4] = {1U, 2U, 3U, 4U};
            uint16_t cp4 = crc16_ccitt(p4, 4U);
            (void)dispatch_cmd("ss_m1_c0", OP_STREAM_SET, 0x01U, 0x00U, 0U, 4U, 1U, ST_OK);
            (void)dispatch_cmd("sd_m1_c0", OP_STREAM_DATA, 0U, 1U, 2U, 3U, 4U, ST_OK);
            (void)dispatch_cmd("sc_m1_c0", OP_STREAM_COMMIT, (uint8_t)(cp4 >> 8), (uint8_t)cp4, 0xFFU, 0U, 0U, ST_ERR_ARG);

            /* commit_mode=1 negatives: slot>=16, inactive slot, len mismatch. */
            (void)dispatch_cmd("ss_m1_s16", OP_STREAM_SET, 0x01U, 0x00U, 0U, 4U, 1U, ST_OK);
            (void)dispatch_cmd("sd_m1_s16", OP_STREAM_DATA, 0U, 1U, 2U, 3U, 4U, ST_OK);
            (void)dispatch_cmd("sc_m1_s16", OP_STREAM_COMMIT, (uint8_t)(cp4 >> 8), (uint8_t)cp4, 16U, 1U, 0U, ST_ERR_BOUNDS);

            (void)dispatch_cmd("ss_m1_in", OP_STREAM_SET, 0x01U, 0x00U, 0U, 4U, 1U, ST_OK);
            (void)dispatch_cmd("sd_m1_in", OP_STREAM_DATA, 0U, 1U, 2U, 3U, 4U, ST_OK);
            (void)dispatch_cmd("sc_m1_in", OP_STREAM_COMMIT, (uint8_t)(cp4 >> 8), (uint8_t)cp4, 10U, 1U, 0U, ST_ERR_SLOT_STATE);

            (void)dispatch_cmd("ss_m1_lm", OP_STREAM_SET, 0x01U, 0x00U, 0U, 4U, 1U, ST_OK);
            (void)dispatch_cmd("sd_m1_lm", OP_STREAM_DATA, 0U, 1U, 2U, 3U, 4U, ST_OK);
            (void)dispatch_cmd("sc_m1_lm", OP_STREAM_COMMIT, (uint8_t)(cp4 >> 8), (uint8_t)cp4, 0U, 1U, 0U, ST_ERR_ARG);
        }

        /* Ping-pong positive on non-axis slot 0 (16 B) -> ram_addr swaps & gen++! */
        {
            uint8_t pp16[16];
            uint16_t cpp;
            for (i = 0U; i < 16U; ++i) pp16[i] = (uint8_t)(0xC0U + i);
            cpp = crc16_ccitt(pp16, 16U);
            (void)dispatch_cmd("ss_pp0", OP_STREAM_SET, 0x01U, 0x20U, 0U, 16U, 1U, ST_OK);
            for (i = 0U; i < 4U; ++i) {
                (void)dispatch_cmd("sd_pp0", OP_STREAM_DATA, (uint8_t)i,
                                   pp16[i * 4U], pp16[i * 4U + 1U],
                                   pp16[i * 4U + 2U], pp16[i * 4U + 3U], ST_OK);
            }
            (void)dispatch_cmd("sc_pp0", OP_STREAM_COMMIT, (uint8_t)(cpp >> 8), (uint8_t)cpp, 0U, 1U, 0U, ST_OK);
            CHECK_EQ("pp0_ram_swapped", *u32p(LT_REDIRECT_TABLE + 4U), LT_POOL + 0x120U);
            CHECK_EQ("pp0_gen_inc", *u8p(LT_REDIRECT_META + 3U), 2U);
        }

        /* Ping-pong on axis slot 5 (5 B u8): bad mono rejected, good mono swaps & gen++! */
        {
            static const uint8_t bpp[5] = {50U, 40U, 60U, 70U, 80U};
            static const uint8_t gpp[5] = {15U, 25U, 35U, 45U, 55U};
            uint16_t cbpp = crc16_ccitt(bpp, 5U);
            uint16_t cgpp = crc16_ccitt(gpp, 5U);
            (void)dispatch_cmd("ss_pp5b", OP_STREAM_SET, 0x01U, 0x40U, 0U, 5U, 1U, ST_OK);
            (void)dispatch_cmd("sd_pp5b0", OP_STREAM_DATA, 0U, bpp[0], bpp[1], bpp[2], bpp[3], ST_OK);
            (void)dispatch_cmd("sd_pp5b1", OP_STREAM_DATA, 1U, bpp[4], 0U, 0U, 0U, ST_OK);
            (void)dispatch_cmd("sc_pp5b", OP_STREAM_COMMIT, (uint8_t)(cbpp >> 8), (uint8_t)cbpp, 5U, 1U, 0U, ST_ERR_ARG);

            (void)dispatch_cmd("ss_pp5g", OP_STREAM_SET, 0x01U, 0x40U, 0U, 5U, 1U, ST_OK);
            (void)dispatch_cmd("sd_pp5g0", OP_STREAM_DATA, 0U, gpp[0], gpp[1], gpp[2], gpp[3], ST_OK);
            (void)dispatch_cmd("sd_pp5g1", OP_STREAM_DATA, 1U, gpp[4], 0U, 0U, 0U, ST_OK);
            (void)dispatch_cmd("sc_pp5g", OP_STREAM_COMMIT, (uint8_t)(cgpp >> 8), (uint8_t)cgpp, 5U, 1U, 0U, ST_OK);
            CHECK_EQ("pp5_ram_swapped", *u32p(LT_REDIRECT_TABLE + 5U * 8U + 4U), LT_POOL + 0x140U);
            CHECK_EQ("pp5_gen_inc", *u8p(LT_REDIRECT_META + 5U * 4U + 3U), 2U);
        }

        /* Ping-pong on FLAG_AXIS_U16_MONO slot 6 (8 B u16): decreasing rejected, valid swaps & gen++! */
        {
            static const uint8_t bpp6[8] = {0x80U, 0x00U, 0x7FU, 0xFFU, 0x90U, 0x00U, 0xA0U, 0x00U};
            static const uint8_t gpp6[8] = {0x00U, 0x10U, 0x7FU, 0xFFU, 0x80U, 0x00U, 0xFFU, 0xFEU};
            uint16_t cbpp6 = crc16_ccitt(bpp6, 8U);
            uint16_t cgpp6 = crc16_ccitt(gpp6, 8U);

            (void)dispatch_cmd("ss_pp6b", OP_STREAM_SET, 0x01U, 0x60U, 0U, 8U, 1U, ST_OK);
            (void)dispatch_cmd("sd_pp6b0", OP_STREAM_DATA, 0U, bpp6[0], bpp6[1], bpp6[2], bpp6[3], ST_OK);
            (void)dispatch_cmd("sd_pp6b1", OP_STREAM_DATA, 1U, bpp6[4], bpp6[5], bpp6[6], bpp6[7], ST_OK);
            (void)dispatch_cmd("sc_pp6b", OP_STREAM_COMMIT, (uint8_t)(cbpp6 >> 8), (uint8_t)cbpp6, 6U, 1U, 0U, ST_ERR_ARG);
            CHECK_EQ("pp6_bad_unchanged", *u32p(LT_REDIRECT_TABLE + 6U * 8U + 4U), LT_POOL + 0x050U);

            (void)dispatch_cmd("ss_pp6g", OP_STREAM_SET, 0x01U, 0x60U, 0U, 8U, 1U, ST_OK);
            (void)dispatch_cmd("sd_pp6g0", OP_STREAM_DATA, 0U, gpp6[0], gpp6[1], gpp6[2], gpp6[3], ST_OK);
            (void)dispatch_cmd("sd_pp6g1", OP_STREAM_DATA, 1U, gpp6[4], gpp6[5], gpp6[6], gpp6[7], ST_OK);
            (void)dispatch_cmd("sc_pp6g", OP_STREAM_COMMIT, (uint8_t)(cgpp6 >> 8), (uint8_t)cgpp6, 6U, 1U, 0U, ST_OK);
            CHECK_EQ("pp6_ram_swapped", *u32p(LT_REDIRECT_TABLE + 6U * 8U + 4U), LT_POOL + 0x160U);
            CHECK_EQ("pp6_gen_inc", *u8p(LT_REDIRECT_META + 6U * 4U + 3U), 3U);
        }
    }

    /* 9. LT_SCALAR_SET (0..8) & LT_SCALAR_REVERT (0..6, 7, 8, 0xFF) + active_slot >= 5 clamp + MSCF absent! */
    /* Zero-divisor rejections on scalars 0, 1, 2. */
    (void)dispatch_cmd("sc0_zero", OP_SCALAR_SET, 0U, 0U, 0U, 0U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc1_zero", OP_SCALAR_SET, 1U, 0U, 0U, 0U, 0x00U, ST_ERR_ARG);
    (void)dispatch_cmd("sc2_zero", OP_SCALAR_SET, 2U, 0U, 0U, 0U, 0x80U, ST_ERR_ARG);
    /* val1 != 0 on 1B scalar, wrong width, oob sub_off, odd sub_off, unknown id. */
    (void)dispatch_cmd("sc1_nz_v1", OP_SCALAR_SET, 1U, 0U, 0x55U, 0x01U, 0x00U, ST_ERR_ARG);
    (void)dispatch_cmd("sc0_w1", OP_SCALAR_SET, 0U, 0U, 0x55U, 0x00U, 0x00U, ST_ERR_ARG);
    (void)dispatch_cmd("sc1_w2", OP_SCALAR_SET, 1U, 0U, 0x00U, 0x55U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc0_sub2", OP_SCALAR_SET, 0U, 2U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc6_odd", OP_SCALAR_SET, 6U, 1U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc6_sub8", OP_SCALAR_SET, 6U, 8U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc9_bad", OP_SCALAR_SET, 9U, 0U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);

    /* Positive direct scalars 0..6. */
    d32 = dispatch_cmd("sc0_ok", OP_SCALAR_SET, 0U, 0U, 0x12U, 0x34U, 0x80U | 11U, ST_OK);
    CHECK_EQ("sc0_seq", d32, 0x0B000000U);
    CHECK_EQ("sc0_ram", *u16p(LT_SCALAR_SHADOW + 0x00U), 0x1234U);
    (void)dispatch_cmd("sc1_ok", OP_SCALAR_SET, 1U, 0U, 0x77U, 0U, 12U, ST_OK);
    CHECK_EQ("sc1_ram", *u8p(LT_SCALAR_SHADOW + 0x02U), 0x77U);
    (void)dispatch_cmd("sc2_ok", OP_SCALAR_SET, 2U, 0U, 0x22U, 0x33U, 0x80U | 13U, ST_OK);
    CHECK_EQ("sc2_ram", *u16p(LT_SCALAR_SHADOW + 0x04U), 0x2233U);
    (void)dispatch_cmd("sc3_zero_ok", OP_SCALAR_SET, 3U, 0U, 0x00U, 0U, 14U, ST_OK);
    CHECK_EQ("sc3_ram", *u8p(LT_SCALAR_SHADOW + 0x06U), 0x00U);
    (void)dispatch_cmd("sc4_ok", OP_SCALAR_SET, 4U, 0U, 0x99U, 0U, 15U, ST_OK);
    (void)dispatch_cmd("sc5_ok", OP_SCALAR_SET, 5U, 0U, 0x01U, 0x23U, 0x80U | 16U, ST_OK);
    (void)dispatch_cmd("sc6_ok", OP_SCALAR_SET, 6U, 6U, 0x44U, 0x55U, 0x80U | 17U, ST_OK);
    CHECK_EQ("sc6_ram", *u16p(LT_SCALAR_SHADOW + 0x0AU + 6U), 0x4455U);

    /* MSCF limiters 7 & 8 negatives & positives. */
    (void)dispatch_cmd("sc7_w1", OP_SCALAR_SET, 7U, 0U, 0x12U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("sc7_sub8", OP_SCALAR_SET, 7U, 8U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc7_odd", OP_SCALAR_SET, 7U, 1U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc8_w1", OP_SCALAR_SET, 8U, 8U, 0x12U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("sc8_sub0", OP_SCALAR_SET, 8U, 0U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc7_ok", OP_SCALAR_SET, 7U, 4U, 0x03U, 0xE8U, 0x80U | 18U, ST_OK);
    CHECK_EQ("sc7_ram", *u16p(MS_LIMITER_SHADOW + 4U), 0x03E8U);
    (void)dispatch_cmd("sc8_ok", OP_SCALAR_SET, 8U, 8U, 0x29U, 0x99U, 0x80U | 19U, ST_OK);
    CHECK_EQ("sc8_sh", *u16p(MS_THROTTLE_SHADOW), 0x2999U);
    CHECK_EQ("sc8_mr", *u16p(MS_THROTTLE_MIRROR), 0x2999U);

    /* LT_SCALAR_REVERT: negatives, direct 0 & 6, isolated 7 vs 8 with slot 2 & clamp slot >= 5, 0xFF. */
    (void)dispatch_cmd("screv_nz", OP_SCALAR_REVERT, 0U, 1U, 0U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("screv_bad", OP_SCALAR_REVERT, 9U, 0U, 0U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("screv_0", OP_SCALAR_REVERT, 0U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("screv_0_restored", *u16p(LT_SCALAR_SHADOW), *u16p(0x00009284U));
    (void)dispatch_cmd("screv_6", OP_SCALAR_REVERT, 6U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("screv_6_restored", *u16p(LT_SCALAR_SHADOW + 0x0AU + 6U), *u16p(0x000091DAU + 6U));

    /* Temporarily differentiate Map 3 (slot 2) Flash limiter data to prove slot selection vs >=5 clamp! */
    {
        uint16_t orig_fc2 = *u16p(0x000D3508U);
        uint16_t orig_th2 = *u16p(0x000D3522U);
        *u16p(0x000D3508U) = 0x0777U;
        *u16p(0x000D3522U) = 0x2777U;

        *u8p(MS_ACTIVE_SLOT) = 2U;
        *u16p(MS_LIMITER_SHADOW) = 0xBEEFU;
        *u16p(MS_THROTTLE_SHADOW) = 0xCAFEU;
        *u16p(MS_THROTTLE_MIRROR) = 0xCAFEU;

        /* Revert 7 restores ONLY fuel-cut from slot 2, leaving throttle dirty! */
        (void)dispatch_cmd("screv_7_s2", OP_SCALAR_REVERT, 7U, 0U, 0U, 0U, 0U, ST_OK);
        CHECK_EQ("screv_7_s2_fc", *u16p(MS_LIMITER_SHADOW), 0x0777U);
        CHECK_EQ("screv_7_s2_th_kept", *u16p(MS_THROTTLE_SHADOW), 0xCAFEU);

        /* Revert 7 with active_slot=5 clamps to slot 0! */
        *u8p(MS_ACTIVE_SLOT) = 5U;
        (void)dispatch_cmd("screv_7_clamp", OP_SCALAR_REVERT, 7U, 0U, 0U, 0U, 0U, ST_OK);
        CHECK_EQ("screv_7_s0_fc", *u16p(MS_LIMITER_SHADOW), *u16p(0x0000934EU));

        /* Revert 8 restores ONLY throttle (+ mirror) from slot 2, leaving fuel-cut dirty! */
        *u8p(MS_ACTIVE_SLOT) = 2U;
        *u16p(MS_LIMITER_SHADOW) = 0xDEADU;
        (void)dispatch_cmd("screv_8_s2", OP_SCALAR_REVERT, 8U, 0U, 0U, 0U, 0U, ST_OK);
        CHECK_EQ("screv_8_s2_sh", *u16p(MS_THROTTLE_SHADOW), 0x2777U);
        CHECK_EQ("screv_8_s2_mr", *u16p(MS_THROTTLE_MIRROR), 0x2777U);
        CHECK_EQ("screv_8_s2_fc_kept", *u16p(MS_LIMITER_SHADOW), 0xDEADU);

        /* Revert 8 with active_slot=5 clamps to slot 0! */
        *u8p(MS_ACTIVE_SLOT) = 5U;
        (void)dispatch_cmd("screv_8_clamp", OP_SCALAR_REVERT, 8U, 0U, 0U, 0U, 0U, ST_OK);
        CHECK_EQ("screv_8_s0_sh", *u16p(MS_THROTTLE_SHADOW), *u16p(0x0000942CU));
        CHECK_EQ("screv_8_s0_mr", *u16p(MS_THROTTLE_MIRROR), *u16p(0x0000942CU));

        *u16p(0x000D3508U) = orig_fc2;
        *u16p(0x000D3522U) = orig_th2;
        *u8p(MS_ACTIVE_SLOT) = 0U;
    }

    /* Revert 0xFF restores all direct scalars + calls limiter_commit. */
    (void)dispatch_cmd("screv_all", OP_SCALAR_REVERT, 0xFFU, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("screv_all_sc1", *u8p(LT_SCALAR_SHADOW + 0x02U), *u8p(0x00008A27U));
    CHECK_EQ("screv_all_fc", *u16p(MS_LIMITER_SHADOW), *u16p(0x0000934EU));

    /* 10. LT_READ regions 0..3 + bounds & arg errors. */
    (void)dispatch_cmd("rd_len0", OP_READ, 0U, 0U, 0U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("rd_len5", OP_READ, 0U, 0U, 0U, 5U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("rd_reg4", OP_READ, 4U, 0U, 0U, 1U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("rd_r0_oob", OP_READ, 0U, 0x0BU, 0xBFU, 2U, 0U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("rd_r1_oob", OP_READ, 1U, 0x00U, 0x3EU, 4U, 0U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("rd_r2_oob", OP_READ, 2U, 0x00U, 0x2AU, 4U, 0U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("rd_r3_oob", OP_READ, 3U, 0x00U, 0xBEU, 4U, 0U, ST_ERR_BOUNDS);

    /* Region 0: len=1, len=2, len=3, len=4 with zero tail padding. */
    *u32p(LT_POOL + 0x100U) = 0x12345678U;
    CHECK_EQ("rd_r0_1", dispatch_cmd("rd01", OP_READ, 0U, 0x01U, 0x00U, 1U, 0xAAU, ST_OK), 0x12000000U);
    CHECK_EQ("rd_r0_2", dispatch_cmd("rd02", OP_READ, 0U, 0x01U, 0x00U, 2U, 0xBBU, ST_OK), 0x12340000U);
    CHECK_EQ("rd_r0_3", dispatch_cmd("rd03", OP_READ, 0U, 0x01U, 0x00U, 3U, 0xCCU, ST_OK), 0x12345600U);
    CHECK_EQ("rd_r0_4", dispatch_cmd("rd04", OP_READ, 0U, 0x01U, 0x00U, 4U, 0xDDU, ST_OK), 0x12345678U);
    /* Region 1: direct scalar 0 (2B). */
    CHECK_EQ("rd_r1", dispatch_cmd("rd1", OP_READ, 1U, 0U, 0U, 2U, 0U, ST_OK),
             (uint32_t)*u16p(0x00009284U) << 16);
    /* Region 2: MS limiter shadow (2B at off=0). */
    CHECK_EQ("rd_r2", dispatch_cmd("rd2", OP_READ, 2U, 0U, 0U, 2U, 0U, ST_OK),
             (uint32_t)*u16p(MS_LIMITER_SHADOW) << 16);
    /* Region 3: redirect_table[0].rom_addr (4B at off=0). */
    CHECK_EQ("rd_r3", dispatch_cmd("rd3", OP_READ, 3U, 0U, 0U, 4U, 0U, ST_OK),
             TBL_U8_MISS_ROM);

    /* 11. MSCF absent (cap_flags &= ~1 temporarily) -> ERR_UNAVAILABLE on 7, 8, region 2! */
    saved_cap = *u16p(LT_CFG_ADDR + 0x0AU);
    *u16p(LT_CFG_ADDR + 0x0AU) = (uint16_t)(saved_cap & ~0x0001U);
    (void)dispatch_cmd("nomscf_sc7", OP_SCALAR_SET, 7U, 0U, 0x02U, 0x58U, 0x80U, ST_ERR_UNAVAILABLE);
    (void)dispatch_cmd("nomscf_sc8", OP_SCALAR_SET, 8U, 8U, 0x25U, 0x80U, 0x80U, ST_ERR_UNAVAILABLE);
    (void)dispatch_cmd("nomscf_rev7", OP_SCALAR_REVERT, 7U, 0U, 0U, 0U, 0U, ST_ERR_UNAVAILABLE);
    (void)dispatch_cmd("nomscf_rev8", OP_SCALAR_REVERT, 8U, 0U, 0U, 0U, 0U, ST_ERR_UNAVAILABLE);
    (void)dispatch_cmd("nomscf_rd2", OP_READ, 2U, 0U, 0U, 2U, 0U, ST_ERR_UNAVAILABLE);
    (void)dispatch_cmd("nomscf_revff", OP_SCALAR_REVERT, 0xFFU, 0U, 0U, 0U, 0U, ST_OK);
    (void)dispatch_cmd("nomscf_revall", OP_REVERT_ALL, 0U, 0U, 0U, 0U, 0U, ST_OK);
    *u16p(LT_CFG_ADDR + 0x0AU) = saved_cap;

    /* 12. LT_REVERT_ALL (args error + full revert with MSCF present). */
    unlock_session("revall_unlock");
    map_slot_flash("revall_map0", 0U, 0x0000A000U, FLAG_COPY_FLASH, 0U, 16U);
    (void)dispatch_cmd("revall_nz1", OP_REVERT_ALL, 1U, 0U, 0U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("revall_nz2", OP_REVERT_ALL, 0U, 0U, 0U, 1U, 0U, ST_ERR_ARG);
    *u16p(MS_THROTTLE_MIRROR) = 0x1111U;
    (void)dispatch_cmd("revall_ok", OP_REVERT_ALL, 0U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("revall_locked", *u8p(ST_UNLOCKED), 0U);
    CHECK_EQ("revall_scan0", *u8p(ST_SCAN_LIMIT), 0U);
    CHECK_EQ("revall_cnt0", *u8p(ST_ACTIVE_COUNT), 0U);
    CHECK_EQ("revall_gen0", *u8p(LT_REDIRECT_META + 3U), 0U);
    CHECK_EQ("revall_lim_commit", *u16p(MS_THROTTLE_MIRROR), *u16p(0x0000942CU));

    /* 13. resp_overrun_latched + saturating err_count / overrun_count! */
    *u8p(ST_RESP_OVERRUN) = 0U;
    *u8p(ST_OVERRUN_COUNT) = 0xFEU;
    *u8p(ST_ERR_COUNT) = 0xFEU;
    *u8p(ST_RESP_PENDING) = 1U;
    {
        struct lt_call_args a = {0};
        build_frame(OP_HELLO, 0U, 0U, 0U, 0U, 0U, &w0, &w1);
        a.entry = LT_CONTROL_DISPATCH;
        a.r4 = w0;
        a.r5 = w1 ^ 1U; /* bad CRC AND resp_pending==1 -> both saturate! */
        a.sr_in_mask = 2U;
        lt_invoke_checked(&a);
        CHECK_EQ("sat_1_err", *u8p(ST_ERR_COUNT), 0xFFU);
        CHECK_EQ("sat_1_ovr", *u8p(ST_OVERRUN_COUNT), 0xFFU);
        CHECK_EQ("sat_1_latch", *u8p(ST_RESP_OVERRUN), 1U);
        /* Second call must saturate at 0xFF (never wrap to 0x00). */
        lt_invoke_checked(&a);
        CHECK_EQ("sat_2_err", *u8p(ST_ERR_COUNT), 0xFFU);
        CHECK_EQ("sat_2_ovr", *u8p(ST_OVERRUN_COUNT), 0xFFU);
    }
    /* LT_HELLO page=0 reports resp_overrun bit (0x20)! */
    d32 = dispatch_cmd("hello_ovr_bit", OP_HELLO, 0U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("hello_has_ovr_bit", d32 & 0x20U, 0x20U);
}

int main(void) {
    setup_vbr();
    test_section_a_startup();
    test_section_b_2d_finishers_and_axes();
    test_section_b_explicit_1d();
    test_section_b_r4_hooks();
    test_section_c_can_arbitration();
    test_section_d_protocol();

    printf("VQ_SH_ELF_LIVE_TUNING status=PASS cases=%lu\n",
           (unsigned long)cases_passed);
    return 0;
}

#endif /* LT_IRQ_ATOM_TEST */
