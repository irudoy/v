/* Executable SH-2E verification harness for exact 1ME3B (SH7059 VQ37VHR)
 * Live Tuning (`LTCF` v1 / Dynamic RamTune, standalone HCAN1, 16 KiB pool).
 *
 * Runs against the exact 2-layer composed 1.5 MiB 1ME3B ROM image (stock +
 * MSCF v2 + Live Tuning) with `VQ_SH_HIGH_RAM_BASE=0x01000000` and
 * `VQ_SH_M95320_BASE=0x01010000` (zero ROM RAM-literal relocation, zero
 * instruction mutation). All 39 stock fused interpolation routines
 * (`0x000288B4..0x0002BF3A`) and all MSCF regions (`0x0013B108..0x0013D0C0`,
 * `0x0013E080..0x0013E100`, `0x0013F000..0x00140000`) execute verbatim from
 * ROM.
 *
 * Dual build modes:
 *   - Default: full functional + coverage matrix (Sections A..D).
 *   - `-DLT_IRQ_ATOM_TEST`: 4-target IRQ-boundary atomicity probe (Section E)
 *     for `VQ_SH_IRQ_*` passes on `LT_MAP_COMMIT`, `LT_STREAM_COMMIT`
 *     ping-pong, `LT_REVERT_ALL`, and `lt_hcan1_init_wrapper`.
 */

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

/* ---------------------------------------------------------------------------
 * Hardware / ROM / RAM addresses (exact 1ME3B, zero literal relocation)
 * --------------------------------------------------------------------------- */

#define LT_STATE            0xFFFF1000U
#define LT_SCALAR_SHADOW    0xFFFF1040U
#define LT_REDIRECT_TABLE   0xFFFF1080U
#define LT_REDIRECT_META    0xFFFF1100U
#define LT_STAGING          0xFFFF1140U
#define LT_POOL             0xFFFF1180U
#define LT_FUTURE_RAM       0xFFFF5180U
#define LT_ACTIVE_RAM_SIZE  16768U
#define LT_POOL_SIZE        16384U

/* Control state offsets from LT_STATE (0xFFFF1000). */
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

/* Upstream 1ME3B MSCF RAM addresses. */
#define MS_ACTIVE_SLOT      0xFFFF0C00U
#define MS_LIMITER_SHADOW   0xFFFF0C10U
#define MS_CURVES_SHADOW    0xFFFF0C14U
#define MS_THROTTLE_SHADOW  0xFFFF0C38U
#define MS_CF_RAM           0xFFFF0F00U
#define MS_EE_RAM           0xFFFF0F20U
#define MS_TELEM_STATUS     0xFFFF0D07U

/* HCAN1 registers (aliased through VQ_SH_HIGH_RAM_BASE). */
#define HCAN_IRR1           0xFFFFD808U
#define HCAN_TXPR1          0xFFFFD820U
#define HCAN_TXCR1          0xFFFFD828U
#define HCAN_TXACK1         0xFFFFD830U
#define HCAN_ABACK1         0xFFFFD838U
#define HCAN_RXPR1          0xFFFFD840U
#define HCAN_RFPR1          0xFFFFD848U
#define HCAN_MBIMR1         0xFFFFD850U
#define HCAN_UMSR1          0xFFFFD858U
#define HCAN_MB22           0xFFFFDBC0U
#define HCAN_MB26           0xFFFFDC40U
#define MB22_MASK           0x0040U
#define MB26_MASK           0x0400U
#define MB28_MASK           0x1000U

/* Live Tuning 1ME3B ROM addresses. */
#define LT_CFG_ADDR         0x00142300U
#define LT_SCALAR_TBL_ADDR  0x00142380U

/* All 39 interpolation trampoline entry points. */
#define LT_EXP2D_28AC0      0x00140000U
#define LT_EXP2D_28C30      0x00140010U
#define LT_EXP2D_28C8C      0x00140020U
#define LT_EXP2D_28E10      0x00140030U
#define LT_EXP2D_28FF0      0x00140040U
#define LT_EXP2D_291DC      0x00140050U
#define LT_EXP2D_293D8      0x00140060U
#define LT_EXP2D_295F4      0x00140070U
#define LT_EXP2D_298B4      0x00140080U
#define LT_EXP2D_29BA8      0x00140090U
#define LT_EXP2D_29EC0      0x001400A0U
#define LT_EXP2D_2A0B4      0x001400B0U
#define LT_EXP2D_2A388      0x001400C0U
#define LT_EXP2D_2A6B4      0x001400D0U
#define LT_EXP2D_2B3B0      0x001400E0U
#define LT_EXP2D_2B5A4      0x001400F0U
#define LT_EXP2D_2B878      0x00140100U

#define LT_EXP1D_2AC9C      0x001401E0U
#define LT_EXP1D_2AD6C      0x001401F0U
#define LT_EXP1D_2AEAC      0x00140200U
#define LT_EXP1D_2AF88      0x00140210U
#define LT_EXP1D_2B0D4      0x00140220U
#define LT_EXP1D_2B1F0      0x00140230U
#define LT_EXP1D_2BBF8      0x00140240U
#define LT_EXP1D_2BCD4      0x00140250U
#define LT_EXP1D_2BE20      0x00140260U

#define LT_R4_288B4         0x00140320U
#define LT_R4_289A8         0x00140330U
#define LT_R4_289CC         0x00140340U
#define LT_R4_2A9A4         0x00140350U
#define LT_R4_2A9F4         0x00140360U
#define LT_R4_2AA48         0x00140370U
#define LT_R4_2AA98         0x00140380U
#define LT_R4_2AAEC         0x00140390U
#define LT_R4_2AB40         0x001403A0U
#define LT_R4_2AB98         0x001403B0U
#define LT_R4_2ABEC         0x001403C0U
#define LT_R4_2AC3C         0x001403D0U
#define LT_R4_2BBA4         0x001403E0U

/* Live Tuning wrapper / protocol entries. */
#define LT_STARTUP_WRAPPER  0x00140500U
#define LT_EARLY_RAM_INIT   0x00140510U
#define LT_WARM_RAM_INIT    0x00140520U
#define LT_HCAN1_INIT_WRAP  0x001405A0U
#define LT_MAIN_WRAPPER     0x00140680U
#define LT_SLE1_ISR         0x00140800U
#define LT_MB26_SUBMIT      0x001408C0U
#define LT_CRC16_CCITT      0x00140960U
#define LT_CONTROL_DISPATCH 0x00140A00U

/* Stock startup call sites & REAL MSCF adapter / limiter entries. */
#define STOCK_COLD_CALLSITE 0x0002E40EU
#define STOCK_WARM_CALLSITE 0x0002DF78U

#define MS_IGN_ADAPTER      0x0013B340U
#define MS_FUEL_ADAPTER     0x0013B380U
#define MS_IDLE_P2_ADAPTER  0x0013B3C0U
#define MS_FULL_DFCO_ADAPT  0x0013B480U
#define MS_LIMITER_COMMIT   0x0013C660U
#define MS_IDLE_IGN_ADAPTER 0x0013D000U
#define MS_IGN_STATE_ADAPT  0x0013E080U
#define MS_STARTUP_WRAPPER  0x0013F5C0U

/* Real non-zero, non-uniform 1ME3B calibration tables & monotonic axes. */
#define AXIS_U8_4_A         0x00013210U /* [12, 15, 18, 21] */
#define AXIS_U8_4_B         0x00013298U /* [38, 40, 42, 44] */
#define AXIS_U8_8_A         0x00013210U /* [12, 15, 18, 21, 24, 27, 30, 34] */
#define AXIS_U8_8_B         0x00013308U /* [8, 40, 72, 96, 104, 112, 120, 128] */
#define AXIS_U8_16_A        0x000133B4U /* [16, 24, 32, ..., 136] */
#define AXIS_U8_16_B        0x00013408U /* [12, 16, 20, 24, 32, ..., 150] */
#define AXIS_U16_8_A        0x00014814U /* [33, 52, 77, 107, 134, 168, 207, 253] */
#define AXIS_U16_8_B        0x00014854U /* [827, 1042, 1338, 1722, 2248, 2947, 3856, 5121] */
#define AXIS_U16_16_A       0x00014914U /* [768, 1536, 3072, ..., 23040] */
#define AXIS_U16_16_B       0x00014954U /* [720, 1440, 2160, ..., 12780] */
#define AXIS_U16_32_A       0x00014834U /* [43, 55, 74, 81, ..., 37760] */

#define TBL_FUEL_DEF_M1     0x0000A0F4U
#define TBL_FUEL_DEF_M2     0x0013C100U
#define TBL_FUEL_ALT_M1     0x0000A1F4U
#define TBL_IGN_HOT_M1      0x0000A344U
#define TBL_IGN_HOT_M2      0x0013B500U
#define TBL_IGN_COLD_M1     0x0000A444U
#define TBL_IGN_S3_M1       0x0000A544U
#define TBL_IGN_S3_M2       0x0013E180U
#define TBL_IGN_S4_M1       0x0000A644U
#define TBL_U8_MISS         0x0000A800U
#define TBL_U16_F700        0x0000F700U /* 255 distinct non-zero u16 values */
#define TBL_U16_F800        0x0000F800U /* 165 distinct non-zero u16 values */
#define TBL_DFCO_HOLD_M1    0x00013ED8U
#define TBL_DFCO_HOLD_M2    0x0013CF80U
#define TBL_IDLE_COLD_M1    0x00013A1EU
#define TBL_IDLE_COLD_M2    0x0013D080U
#define TBL_IDLE_MAIN_M1    0x00013A26U
#define TBL_IDLE_MAIN_M2    0x0013D0A0U
#define TBL_IDLE_WARM_M1    0x00013A2EU
#define TBL_IDLE_WARM_M2    0x0013C500U
#define MAF_BANK1_ROM       0x00015996U
#define MAF_BANK2_ROM       0x00015916U

/* Direct scalar Flash addresses (1ME3B). */
#define SCALAR0_ROM         0x00009170U
#define SCALAR1_ROM         0x00008965U
#define SCALAR2_ROM         0x000094D4U
#define SCALAR3_ROM         0x00008B79U
#define SCALAR4_ROM         0x00008493U
#define SCALAR5_ROM         0x00009492U
#define SCALAR6_ROM         0x00009096U

/* MSCF Map 1 (slot 0) and Map 3 (slot 2) limiter Flash addresses. */
#define MS_CAPS_M1_ROM      0x00009266U
#define MS_CAPS_M3_ROM      0x0013B4F8U
#define MS_THR_M1_ROM       0x0000935EU
#define MS_THR_M3_ROM       0x0013C522U
#define MS_CURVES_M1_ROM    0x000172B6U
#define MS_CURVES_M3_ROM    0x0013C700U

/* Simulator-only stub telemetry block at 0x0100FE00 (aliased at 0xFFFFFE00). */
#define STUB_LOG            0x0100FE00U
#define STUB_MAIN_CALLS     (STUB_LOG + 0x00U)
#define STUB_SLE1_CALLS     (STUB_LOG + 0x04U)
#define STUB_STARTUP_CALLS  (STUB_LOG + 0x08U)
#define STUB_HCAN_INIT_CNT  (STUB_LOG + 0x0CU)
#define STUB_EARLY_CALLS    (STUB_LOG + 0x10U)
#define STUB_EARLY_PR       (STUB_LOG + 0x14U)
#define STUB_EARLY_SP       (STUB_LOG + 0x18U)
#define STUB_WARMI_CALLS    (STUB_LOG + 0x1CU)
#define STUB_WARMI_PR       (STUB_LOG + 0x20U)
#define STUB_WARMI_SP       (STUB_LOG + 0x24U)
#define STUB_SCI2_ACQ_CNT   (STUB_LOG + 0x28U)
#define STUB_SCI2_REL_CNT   (STUB_LOG + 0x2CU)
#define STUB_SLE1_REGS      (STUB_LOG + 0x40U) /* 10 longs: r0..r7, pr, r15 */

#define HCAN_INIT_SENTINEL  0x5A5A1234U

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
 * Assembly helper ABI (lt_1me3b_helpers.s)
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
    uint32_t call_pr;
    uint32_t call_sp;
};

extern void lt_invoke_checked(struct lt_call_args *args);
extern uint32_t lt_invoke_startup_site(uint32_t site_addr);
extern void lt_invoke_sle1_probe(uint32_t out_regs[10]);
extern void lt_irq_handler(void);

volatile uint32_t lt_irq_hits = 0U;
volatile uint32_t lt_irq_saved_pc = 0U;
volatile uint32_t lt_irq_saved_sr = 0U;
volatile uint32_t lt_irq_obs[12] = {0U};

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
    printf("VQ_SH_ELF_LIVE_TUNING_1ME3B status=FAIL case=%s actual=0x%08lx expected=0x%08lx\n",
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
    struct lt_call_args a = {0};
    uint32_t data32 = 0U;

    *u8p(ST_RESP_PENDING) = 0U;
    a.entry = LT_CONTROL_DISPATCH;
    a.r4 = w0;
    a.r5 = w1;
    a.macl_in = 0x13579BDFU;
    a.sr_in_mask = sr_mode;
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
 * Section E: IRQ-boundary atomicity probe mode (-DLT_IRQ_ATOM_TEST)
 * =========================================================================== */
#ifdef LT_IRQ_ATOM_TEST

int main(void) {
    uint32_t w0, w1, i;

    setup_vbr();

    /* Clean reset via stock cold boot callsite -> lt_startup_wrapper. */
    CHECK_EQ("irq_cold_boot", lt_invoke_startup_site(STOCK_COLD_CALLSITE), 1U);
    unlock_session("irq_unlock");

    /* 1. LT_MAP_COMMIT atomic publication of redirect_table + meta + scan_limit. */
    lt_irq_hits = 0U;
    (void)dispatch_cmd("irq_mp", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0xF4U, FLAG_COPY_FLASH, ST_OK);
    build_frame(OP_MAP_COMMIT, 0U, 0x00U, 0x00U, 0x00U, 0x10U, &w0, &w1);
    (void)dispatch_raw("irq_mc", w0, w1, OP_MAP_COMMIT, ST_OK, 1U);
    if (lt_irq_hits != 0U) {
        CHECK_EQ("irq_mc_hits", lt_irq_hits, 1U);
        CHECK_EQ("irq_mc_rom", lt_irq_obs[0], TBL_FUEL_DEF_M1);
        CHECK_EQ("irq_mc_ram", lt_irq_obs[1], LT_POOL);
        CHECK_EQ("irq_mc_meta", lt_irq_obs[2], 0x00100101U); /* len=16, flags=1, gen=1 */
        CHECK_EQ("irq_mc_scan", (lt_irq_obs[3] >> 16) & 0xFFU, 1U);
        CHECK_EQ("irq_mc_cnt", (lt_irq_obs[3] >> 8) & 0xFFU, 1U);
        CHECK_EQ("irq_mc_sr_unmasked", lt_irq_saved_sr & 0xF0U, 0U);
        printf("VQ_SH_ELF_LT_1ME3B_IRQ_ATOM status=PASS target=map_commit hits=%lu "
               "saved_pc=%08lx saved_sr=%08lx rom=%08lx ram=%08lx\n",
               (unsigned long)lt_irq_hits, (unsigned long)lt_irq_saved_pc,
               (unsigned long)lt_irq_saved_sr, (unsigned long)lt_irq_obs[0],
               (unsigned long)lt_irq_obs[1]);
        return 0;
    }

    /* 2. LT_STREAM_COMMIT ping-pong atomic ram_addr swap + gen++ under SR.I = 15. */
    {
        uint8_t pp16[16];
        uint16_t cpp;
        for (i = 0U; i < 16U; ++i) pp16[i] = (uint8_t)(0xB0U + i);
        cpp = crc16_ccitt(pp16, 16U);
        (void)dispatch_cmd("irq_pp_set", OP_STREAM_SET, 0x01U, 0x00U, 0U, 16U, 1U, ST_OK);
        for (i = 0U; i < 4U; ++i) {
            (void)dispatch_cmd("irq_pp_data", OP_STREAM_DATA, (uint8_t)i,
                               pp16[i * 4U], pp16[i * 4U + 1U],
                               pp16[i * 4U + 2U], pp16[i * 4U + 3U], ST_OK);
        }
        lt_irq_hits = 0U;
        build_frame(OP_STREAM_COMMIT, (uint8_t)(cpp >> 8), (uint8_t)cpp, 0U, 1U, 0U, &w0, &w1);
        (void)dispatch_raw("irq_pp_commit", w0, w1, OP_STREAM_COMMIT, ST_OK, 1U);
        if (lt_irq_hits != 0U) {
            CHECK_EQ("irq_pp_hits", lt_irq_hits, 1U);
            CHECK_EQ("irq_pp_ram", lt_irq_obs[1], LT_POOL + 0x100U);
            CHECK_EQ("irq_pp_meta", lt_irq_obs[2], 0x00100102U); /* gen incremented to 2 atomically! */
            CHECK_EQ("irq_pp_sr_unmasked", lt_irq_saved_sr & 0xF0U, 0U);
            printf("VQ_SH_ELF_LT_1ME3B_IRQ_ATOM status=PASS target=stream_commit_pp hits=%lu "
                   "saved_pc=%08lx saved_sr=%08lx ram=%08lx meta=%08lx\n",
                   (unsigned long)lt_irq_hits, (unsigned long)lt_irq_saved_pc,
                   (unsigned long)lt_irq_saved_sr, (unsigned long)lt_irq_obs[1],
                   (unsigned long)lt_irq_obs[2]);
            return 0;
        }
    }

    /* 3. LT_REVERT_ALL atomic redirect clear + scalar restore + limiter_commit. */
    *u16p(MS_THROTTLE_SHADOW) = 0x1234U;
    *u16p(LT_SCALAR_SHADOW) = 0xBEEFU;
    lt_irq_hits = 0U;
    build_frame(OP_REVERT_ALL, 0U, 0U, 0U, 0U, 0U, &w0, &w1);
    (void)dispatch_raw("irq_revall", w0, w1, OP_REVERT_ALL, ST_OK, 1U);
    if (lt_irq_hits != 0U) {
        CHECK_EQ("irq_ra_hits", lt_irq_hits, 1U);
        CHECK_EQ("irq_ra_rom0", lt_irq_obs[0], 0U);
        CHECK_EQ("irq_ra_ram0", lt_irq_obs[1], 0U);
        CHECK_EQ("irq_ra_meta0", lt_irq_obs[2], 0U);
        CHECK_EQ("irq_ra_state0", lt_irq_obs[3], 0U); /* unlocked=scan=active=prep=0 */
        CHECK_EQ("irq_ra_thr_restored", lt_irq_obs[4], *u16p(MS_THR_M1_ROM));
        CHECK_EQ("irq_ra_sc0_restored", lt_irq_obs[11], 0x68B6U);
        CHECK_EQ("irq_ra_sr_unmasked", lt_irq_saved_sr & 0xF0U, 0U);
        printf("VQ_SH_ELF_LT_1ME3B_IRQ_ATOM status=PASS target=revert_all hits=%lu "
               "saved_pc=%08lx saved_sr=%08lx thr=%04lx sc0=%04lx\n",
               (unsigned long)lt_irq_hits, (unsigned long)lt_irq_saved_pc,
               (unsigned long)lt_irq_saved_sr, (unsigned long)lt_irq_obs[4],
               (unsigned long)lt_irq_obs[11]);
        return 0;
    }

    /* 4. lt_hcan1_init_wrapper atomic MB22 + MB26 + MBIMR1 + state reset. */
    *u16p(HCAN_MBIMR1) = 0xFFFFU;
    *u16p(HCAN_MB22) = 0U;
    *u16p(HCAN_MB22 + 4U) = 0U;
    *u16p(HCAN_MB26) = 0U;
    *u16p(HCAN_MB26 + 4U) = 0U;
    *u8p(ST_RESP_PENDING) = 1U;
    *u8p(ST_LT_TX_ACTIVE) = 1U;
    *u8p(ST_LT_TX_AGE) = 2U;
    lt_irq_hits = 0U;
    {
        struct lt_call_args a = {0};
        a.entry = LT_HCAN1_INIT_WRAP;
        a.sr_in_mask = 1U; /* SR.I = 0 so deferred IRQ fires right after ldc r8,sr! */
        lt_invoke_checked(&a);
        CHECK_EQ("irq_hi_regs", a.regs_ok, 1U);
        CHECK_EQ("irq_hi_r0", a.result_r0, HCAN_INIT_SENTINEL);
    }
    if (lt_irq_hits != 0U) {
        CHECK_EQ("irq_hi_hits", lt_irq_hits, 1U);
        CHECK_EQ("irq_hi_mb22_c0", lt_irq_obs[5], 0x6FF0U);
        CHECK_EQ("irq_hi_mb22_c2", lt_irq_obs[6], 0x0208U);
        CHECK_EQ("irq_hi_mb26_c0", lt_irq_obs[7], 0x6FE0U);
        CHECK_EQ("irq_hi_mb26_c2", lt_irq_obs[8], 0x0008U);
        CHECK_EQ("irq_hi_mbimr1", lt_irq_obs[9], (0xFFFFU | MB22_MASK) & ~MB26_MASK);
        CHECK_EQ("irq_hi_tx_flags", lt_irq_obs[10] & 0x00FFFFFFU, 0U);
        CHECK_EQ("irq_hi_sr_unmasked", lt_irq_saved_sr & 0xF0U, 0U);
        printf("VQ_SH_ELF_LT_1ME3B_IRQ_ATOM status=PASS target=hcan1_init hits=%lu "
               "saved_pc=%08lx saved_sr=%08lx mbimr1=%04lx\n",
               (unsigned long)lt_irq_hits, (unsigned long)lt_irq_saved_pc,
               (unsigned long)lt_irq_saved_sr, (unsigned long)lt_irq_obs[9]);
        return 0;
    }

    fail("irq_never_fired", lt_irq_hits, 1U);
    return 1;
}

#else /* !LT_IRQ_ATOM_TEST */

static void fail_ne(const char *label, uint32_t actual, uint32_t forbidden) {
    printf("VQ_SH_ELF_LIVE_TUNING_1ME3B status=FAIL case=%s actual=0x%08lx forbidden=0x%08lx\n",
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
 * Section A: Early cold/warm RAM init + cold/warm startup_wrapper chaining
 * =========================================================================== */

static void verify_lt_ram_reset_and_scalars(const char *tag) {
    uint32_t i;

    /* 0xFFFF1000..0xFFFF103F control state zeroed. */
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
    /* Redirect table (128 B) + meta (64 B) + staging (64 B) + pool (16 KiB) zeroed. */
    for (i = 0U; i < 128U + 64U + 64U + LT_POOL_SIZE; i += 4U) {
        CHECK_EQ(tag, *u32p(LT_REDIRECT_TABLE + i), 0U);
    }
    /* Future RAM reserve 0xFFFF5180..0xFFFF51BF UNTOUCHED! */
    CHECK_EQ(tag, *u32p(LT_FUTURE_RAM), 0xDEADBEEFU);
    CHECK_EQ(tag, *u32p(LT_FUTURE_RAM + 0x3CU), 0xCAFEBABEU);
}

static void dirty_lt_active_ram(uint8_t pattern) {
    uint32_t i;
    uint32_t word = ((uint32_t)pattern << 24) | ((uint32_t)pattern << 16)
                  | ((uint32_t)pattern << 8) | pattern;
    for (i = 0U; i < LT_ACTIVE_RAM_SIZE; i += 4U) {
        *u32p(LT_STATE + i) = word;
    }
    *u32p(LT_FUTURE_RAM) = 0xDEADBEEFU;
    *u32p(LT_FUTURE_RAM + 0x3CU) = 0xCAFEBABEU;
}

static void test_section_a_startup(void) {
    struct lt_call_args a = {0};

    fill_bytes(STUB_LOG, 128U, 0U);

    /* 1. lt_early_ram_init (0x00140510) -> tail-jumps 0x0002BF9E preserving PR & SP! */
    dirty_lt_active_ram(0xA5U);
    a.entry = LT_EARLY_RAM_INIT;
    lt_invoke_checked(&a);
    CHECK_EQ("early_regs", a.regs_ok, 1U);
    CHECK_EQ("early_calls", *u32p(STUB_EARLY_CALLS), 1U);
    CHECK_EQ("early_pr_preserved", *u32p(STUB_EARLY_PR), a.call_pr);
    CHECK_EQ("early_sp_preserved", *u32p(STUB_EARLY_SP), a.call_sp);
    verify_lt_ram_reset_and_scalars("early_reset");

    /* 2. lt_warm_ram_init (0x00140520) -> tail-jumps 0x0002C0CE preserving PR & SP! */
    dirty_lt_active_ram(0x5AU);
    a.entry = LT_WARM_RAM_INIT;
    lt_invoke_checked(&a);
    CHECK_EQ("warm_init_regs", a.regs_ok, 1U);
    CHECK_EQ("warm_init_calls", *u32p(STUB_WARMI_CALLS), 1U);
    CHECK_EQ("warm_init_pr_preserved", *u32p(STUB_WARMI_PR), a.call_pr);
    CHECK_EQ("warm_init_sp_preserved", *u32p(STUB_WARMI_SP), a.call_sp);
    verify_lt_ram_reset_and_scalars("warm_init_reset");

    /* 3. Cold boot via stock 0x0002E40E (PR == 0x0002E412) -> lt_startup_wrapper ->
     *    REAL MSCF startup_wrapper -> REAL eeprom_boot_restore + cruise_free_startup_init
     *    + limiter_commit! */
    dirty_lt_active_ram(0xC3U);
    *u8p(MS_ACTIVE_SLOT) = 3U;
    *u32p(MS_CF_RAM) = 0x11223344U;
    *u32p(MS_EE_RAM) = 0x55667788U;
    *u16p(MS_THROTTLE_SHADOW) = 0x1111U;
    CHECK_EQ("cold_site_ok", lt_invoke_startup_site(STOCK_COLD_CALLSITE), 1U);
    CHECK_EQ("cold_stock_init", *u32p(STUB_STARTUP_CALLS), 1U);
    CHECK_EQ("cold_sci2_acq", *u32p(STUB_SCI2_ACQ_CNT), 1U);
    CHECK_EQ("cold_sci2_rel", *u32p(STUB_SCI2_REL_CNT), 1U);
    CHECK_EQ("cold_ms_slot0", *u8p(MS_ACTIVE_SLOT), 0U);
    CHECK_EQ("cold_cf_initialized", *u32p(MS_CF_RAM), 0x00FFFFFFU);
    CHECK_EQ("cold_ee_boot_ok", *u8p(MS_EE_RAM + 3U), 1U); /* boot_flags bit0 == 1 */
    CHECK_EQ("cold_thr_committed", *u16p(MS_THROTTLE_SHADOW), *u16p(MS_THR_M1_ROM));
    verify_lt_ram_reset_and_scalars("cold_boot_reset");

    /* 4. Warm operational reinit via stock 0x0002DF78 (PR == 0x0002DF7E) ->
     *    lt_startup_wrapper -> REAL MSCF startup_wrapper -> REAL eeprom_warm_sync
     *    + limiter_commit (preserving MS_ACTIVE_SLOT == 3 and MS_CF_RAM)! */
    dirty_lt_active_ram(0x3CU);
    *u8p(MS_ACTIVE_SLOT) = 3U;
    *u32p(MS_CF_RAM) = 0x99887766U;
    *u16p(MS_THROTTLE_SHADOW) = 0x2222U;
    *u16p(0x0013C524U) = 0x2680U;
    CHECK_EQ("warm_site_ok", lt_invoke_startup_site(STOCK_WARM_CALLSITE), 1U);
    CHECK_EQ("warm_stock_init", *u32p(STUB_STARTUP_CALLS), 2U);
    CHECK_EQ("warm_no_new_sci2", *u32p(STUB_SCI2_ACQ_CNT), 1U);
    CHECK_EQ("warm_ms_slot3_kept", *u8p(MS_ACTIVE_SLOT), 3U);
    CHECK_EQ("warm_cf_kept", *u32p(MS_CF_RAM), 0x99887766U);
    CHECK_EQ("warm_thr_committed", *u16p(MS_THROTTLE_SHADOW), 0x2680U);
    *u16p(0x0013C524U) = 0x2580U;
    verify_lt_ram_reset_and_scalars("warm_reinit_reset");

    /* Leave MS_ACTIVE_SLOT at 0 for subsequent sections. */
    *u8p(MS_ACTIVE_SLOT) = 0U;
}

/* ===========================================================================
 * Section B: ALL 39 fused interpolation trampolines + 3 common dispatchers +
 *            ALL 6 real MSCF adapters chained to Live Tuning
 * =========================================================================== */

static uint32_t call_2d_5(
    const char *label, uint32_t entry, uint32_t tbl,
    uint32_t y_axis, uint32_t x_axis, uint32_t y_val, uint32_t x_val)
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
    CHECK_EQ(label, a.macl_out, a.macl_in);
    return a.result_r0;
}

static uint32_t call_3(
    const char *label, uint32_t entry, uint32_t r4, uint32_t r5, uint32_t r6)
{
    struct lt_call_args a = {0};
    a.entry = entry;
    a.r4 = r4;
    a.r5 = r5;
    a.r6 = r6;
    a.macl_in = 0x42138765U;
    lt_invoke_checked(&a);
    CHECK_EQ(label, a.regs_ok, 1U);
    CHECK_EQ(label, a.macl_out, a.macl_in);
    return a.result_r0;
}

static void reset_hooks_unlocked(void) {
    struct lt_call_args a = {0};
    a.entry = LT_EARLY_RAM_INIT;
    lt_invoke_checked(&a);
    CHECK_EQ("reset_hooks_regs", a.regs_ok, 1U);
    unlock_session("reset_hooks_unlock");
}

static void test_section_b_exp2d_all17(void) {
    uint32_t r, c, stock_val, live_val;

    /* 1. lt_exp2d_28ac0 (4x4 u8, u8 Y, u8 X): full matrix (stock parity, hole,
     *    table-only, Y-only, X-only, simultaneous tbl+Y+X, AND same-axis r5==r6!). */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e28ac0_st", LT_EXP2D_28AC0, TBL_IGN_S3_M1, AXIS_U8_4_A, AXIS_U8_4_B, 18U, 42U) & 0xFFU;
    CHECK_NE("e28ac0_st_nz", stock_val, 0U);
    /* Map into slot 1 (leaving slot 0 empty to exercise empty-slot skip in lt_exp2d_common!). */
    map_slot_flash("e28ac0_tbl", 1U, TBL_IGN_S3_M1, FLAG_COPY_FLASH, 0x000U, 16U);
    CHECK_EQ("e28ac0_copy_parity",
             call_2d_5("e28ac0_cp", LT_EXP2D_28AC0, TBL_IGN_S3_M1, AXIS_U8_4_A, AXIS_U8_4_B, 18U, 42U) & 0xFFU,
             stock_val);
    /* Unmapped miss while scan_limit > 0. */
    CHECK_NE("e28ac0_miss",
             call_2d_5("e28ac0_ms", LT_EXP2D_28AC0, TBL_FUEL_DEF_M1, AXIS_U8_4_A, AXIS_U8_4_B, 18U, 42U) & 0xFFU,
             0U);
    for (r = 0U; r < 4U; ++r) {
        for (c = 0U; c < 4U; ++c) {
            *u8p(LT_POOL + r * 4U + c) = (uint8_t)(0x10U + (r << 4) + c);
        }
    }
    /* Stock AXIS_U8_4_A=[12,15,18,21] (idx 2=18), AXIS_U8_4_B=[38,40,42,44] (idx 2=42) -> 0x32. */
    live_val = call_2d_5("e28ac0_to", LT_EXP2D_28AC0, TBL_IGN_S3_M1, AXIS_U8_4_A, AXIS_U8_4_B, 18U, 42U) & 0xFFU;
    CHECK_EQ("e28ac0_tbl_only", live_val, 0x32U);
    CHECK_NE("e28ac0_live_ne_stock", live_val, stock_val);
    /* Redirect Y-axis (slot 2 @ pool+0x20: [50,60,70,80]). */
    *u8p(LT_POOL + 0x20U) = 50U; *u8p(LT_POOL + 0x21U) = 60U;
    *u8p(LT_POOL + 0x22U) = 70U; *u8p(LT_POOL + 0x23U) = 80U;
    map_slot_flash("e28ac0_y", 2U, AXIS_U8_4_A, FLAG_AXIS_U8_MONO, 0x20U, 4U);
    CHECK_EQ("e28ac0_y_only",
             call_2d_5("e28ac0_yo", LT_EXP2D_28AC0, TBL_IGN_S3_M1, AXIS_U8_4_A, AXIS_U8_4_B, 60U, 40U) & 0xFFU,
             0x21U);
    /* Same-axis r5 == r6 == AXIS_U8_4_A: BOTH r5 and r6 must redirect to RAM [50,60,70,80]! */
    CHECK_EQ("e28ac0_same_axis",
             call_2d_5("e28ac0_sa", LT_EXP2D_28AC0, TBL_IGN_S3_M1, AXIS_U8_4_A, AXIS_U8_4_A, 80U, 60U) & 0xFFU,
             0x41U);
    /* Redirect X-axis (slot 3 @ pool+0x30: [100,110,120,130]): simultaneous tbl + Y + X! */
    *u8p(LT_POOL + 0x30U) = 100U; *u8p(LT_POOL + 0x31U) = 110U;
    *u8p(LT_POOL + 0x32U) = 120U; *u8p(LT_POOL + 0x33U) = 130U;
    map_slot_flash("e28ac0_x", 3U, AXIS_U8_4_B, FLAG_AXIS_U8_MONO, 0x30U, 4U);
    CHECK_EQ("e28ac0_all3",
             call_2d_5("e28ac0_a3", LT_EXP2D_28AC0, TBL_IGN_S3_M1, AXIS_U8_4_A, AXIS_U8_4_B, 70U, 130U) & 0xFFU,
             0x33U);
    /* Unmap table -> Y+X axis-only on Flash table! */
    (void)dispatch_cmd("e28ac0_ut", OP_UNMAP, 1U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("e28ac0_xy_flash",
             call_2d_5("e28ac0_xyf", LT_EXP2D_28AC0, TBL_IGN_S3_M1, AXIS_U8_4_A, AXIS_U8_4_B, 50U, 110U) & 0xFFU,
             *u8p(TBL_IGN_S3_M1 + 1U));

    /* 2..17: Exercise ALL remaining 16 exp2d trampolines with stock parity & live redirect! */
    /* 2. lt_exp2d_28c30 (4x4 u8 nearest-lower) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e28c30_st", LT_EXP2D_28C30, TBL_IGN_S3_M1, AXIS_U8_4_A, AXIS_U8_4_B, 18U, 42U) & 0xFFU;
    fill_bytes(LT_POOL, 16U, 0x67U);
    map_slot_flash("e28c30_m", 0U, TBL_IGN_S3_M1, 0U, 0x00U, 16U);
    live_val = call_2d_5("e28c30_lv", LT_EXP2D_28C30, TBL_IGN_S3_M1, AXIS_U8_4_A, AXIS_U8_4_B, 18U, 42U) & 0xFFU;
    CHECK_EQ("e28c30_live", live_val, 0x67U);
    CHECK_NE("e28c30_ne", live_val, stock_val);

    /* 3. lt_exp2d_28c8c (4x4 u8, u8<<2 Y, u8 X) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e28c8c_st", LT_EXP2D_28C8C, TBL_IGN_S3_M1, AXIS_U8_4_A, AXIS_U8_4_B, 18U << 2, 42U) & 0xFFU;
    fill_bytes(LT_POOL, 16U, 0x68U);
    map_slot_flash("e28c8c_m", 0U, TBL_IGN_S3_M1, 0U, 0x00U, 16U);
    live_val = call_2d_5("e28c8c_lv", LT_EXP2D_28C8C, TBL_IGN_S3_M1, AXIS_U8_4_A, AXIS_U8_4_B, 18U << 2, 42U) & 0xFFU;
    CHECK_EQ("e28c8c_live", live_val, 0x68U);
    CHECK_NE("e28c8c_ne", live_val, stock_val);

    /* 4. lt_exp2d_28e10 (8x8 u8, u8 Y, u8 X) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e28e10_st", LT_EXP2D_28E10, TBL_IGN_S3_M1, AXIS_U8_8_A, AXIS_U8_8_B, 21U, 72U) & 0xFFU;
    fill_bytes(LT_POOL, 64U, 0x69U);
    map_slot_flash("e28e10_m", 0U, TBL_IGN_S3_M1, 0U, 0x00U, 64U);
    live_val = call_2d_5("e28e10_lv", LT_EXP2D_28E10, TBL_IGN_S3_M1, AXIS_U8_8_A, AXIS_U8_8_B, 21U, 72U) & 0xFFU;
    CHECK_EQ("e28e10_live", live_val, 0x69U);
    CHECK_NE("e28e10_ne", live_val, stock_val);

    /* 5. lt_exp2d_28ff0 (8x8 u8, u8 Y, u16 X) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e28ff0_st", LT_EXP2D_28FF0, TBL_IGN_S3_M1, AXIS_U8_8_A, AXIS_U16_8_B, 21U, 1722U) & 0xFFU;
    fill_bytes(LT_POOL, 64U, 0x6AU);
    map_slot_flash("e28ff0_m", 0U, TBL_IGN_S3_M1, 0U, 0x00U, 64U);
    live_val = call_2d_5("e28ff0_lv", LT_EXP2D_28FF0, TBL_IGN_S3_M1, AXIS_U8_8_A, AXIS_U16_8_B, 21U, 1722U) & 0xFFU;
    CHECK_EQ("e28ff0_live", live_val, 0x6AU);
    CHECK_NE("e28ff0_ne", live_val, stock_val);

    /* 6. lt_exp2d_291dc (8x8 u8, u8<<2 Y, u8 X) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e291dc_st", LT_EXP2D_291DC, TBL_IGN_S3_M1, AXIS_U8_8_A, AXIS_U8_8_B, 21U << 2, 72U) & 0xFFU;
    fill_bytes(LT_POOL, 64U, 0x6BU);
    map_slot_flash("e291dc_m", 0U, TBL_IGN_S3_M1, 0U, 0x00U, 64U);
    live_val = call_2d_5("e291dc_lv", LT_EXP2D_291DC, TBL_IGN_S3_M1, AXIS_U8_8_A, AXIS_U8_8_B, 21U << 2, 72U) & 0xFFU;
    CHECK_EQ("e291dc_live", live_val, 0x6BU);
    CHECK_NE("e291dc_ne", live_val, stock_val);

    /* 7. lt_exp2d_293d8 (8x8 u7-flag u8, u8<<2 Y, u8 X) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e293d8_st", LT_EXP2D_293D8, TBL_IGN_S3_M1, AXIS_U8_8_A, AXIS_U8_8_B, 21U << 2, 72U) & 0xFFU;
    fill_bytes(LT_POOL, 64U, 0x5CU);
    map_slot_flash("e293d8_m", 0U, TBL_IGN_S3_M1, 0U, 0x00U, 64U);
    live_val = call_2d_5("e293d8_lv", LT_EXP2D_293D8, TBL_IGN_S3_M1, AXIS_U8_8_A, AXIS_U8_8_B, 21U << 2, 72U) & 0xFFU;
    CHECK_EQ("e293d8_live", live_val, 0x5CU);
    CHECK_NE("e293d8_ne", live_val, stock_val);

    /* 8. lt_exp2d_295f4 (16x16 u8, u8 Y, u8 X) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e295f4_st", LT_EXP2D_295F4, TBL_FUEL_DEF_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U, 32U) & 0xFFU;
    fill_bytes(LT_POOL, 256U, 0x6DU);
    map_slot_flash("e295f4_m", 0U, TBL_FUEL_DEF_M1, 0U, 0x00U, 256U);
    live_val = call_2d_5("e295f4_lv", LT_EXP2D_295F4, TBL_FUEL_DEF_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U, 32U) & 0xFFU;
    CHECK_EQ("e295f4_live", live_val, 0x6DU);
    CHECK_NE("e295f4_ne", live_val, stock_val);

    /* 9. lt_exp2d_298b4 (16x16 u8, u8<<2 Y, u8 X) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e298b4_st", LT_EXP2D_298B4, TBL_FUEL_DEF_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U << 2, 32U) & 0xFFU;
    fill_bytes(LT_POOL, 256U, 0x6EU);
    map_slot_flash("e298b4_m", 0U, TBL_FUEL_DEF_M1, 0U, 0x00U, 256U);
    live_val = call_2d_5("e298b4_lv", LT_EXP2D_298B4, TBL_FUEL_DEF_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U << 2, 32U) & 0xFFU;
    CHECK_EQ("e298b4_live", live_val, 0x6EU);
    CHECK_NE("e298b4_ne", live_val, stock_val);

    /* 10. lt_exp2d_29ba8 (16x16 u7-flag u8, u8<<2 Y, u8 X) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e29ba8_st", LT_EXP2D_29BA8, TBL_IGN_HOT_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U << 2, 32U) & 0xFFU;
    fill_bytes(LT_POOL, 256U, 0xD3U); /* bit7 flag preserved! */
    map_slot_flash("e29ba8_m", 0U, TBL_IGN_HOT_M1, 0U, 0x00U, 256U);
    live_val = call_2d_5("e29ba8_lv", LT_EXP2D_29BA8, TBL_IGN_HOT_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U << 2, 32U) & 0xFFU;
    CHECK_EQ("e29ba8_live", live_val, 0xD3U);
    CHECK_NE("e29ba8_ne", live_val, stock_val);

    /* 11. lt_exp2d_29ec0 (8x8 u16, u16 Y, u16 X) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e29ec0_st", LT_EXP2D_29EC0, TBL_U16_F700, AXIS_U16_8_A, AXIS_U16_8_B, 107U, 1722U) & 0xFFFFU;
    CHECK_NE("e29ec0_st_nz", stock_val, 0U);
    for (r = 0U; r < 64U; ++r) *u16p(LT_POOL + r * 2U) = 0x4123U;
    map_slot_flash("e29ec0_m", 0U, TBL_U16_F700, 0U, 0x00U, 128U);
    live_val = call_2d_5("e29ec0_lv", LT_EXP2D_29EC0, TBL_U16_F700, AXIS_U16_8_A, AXIS_U16_8_B, 107U, 1722U) & 0xFFFFU;
    CHECK_EQ("e29ec0_live", live_val, 0x4123U);
    CHECK_NE("e29ec0_ne", live_val, stock_val);

    /* 12. lt_exp2d_2a0b4 (16x16 u16, u16 Y, u16 X) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e2a0b4_st", LT_EXP2D_2A0B4, TBL_U16_F700, AXIS_U16_16_A, AXIS_U16_16_B, 4608U, 2880U) & 0xFFFFU;
    CHECK_NE("e2a0b4_st_nz", stock_val, 0U);
    for (r = 0U; r < 256U; ++r) *u16p(LT_POOL + r * 2U) = 0x4234U;
    map_slot_flash("e2a0b4_m", 0U, TBL_U16_F700, 0U, 0x00U, 512U);
    live_val = call_2d_5("e2a0b4_lv", LT_EXP2D_2A0B4, TBL_U16_F700, AXIS_U16_16_A, AXIS_U16_16_B, 4608U, 2880U) & 0xFFFFU;
    CHECK_EQ("e2a0b4_live", live_val, 0x4234U);
    CHECK_NE("e2a0b4_ne", live_val, stock_val);

    /* 13. lt_exp2d_2a388 (16x16 u16, u8<<4 Y, u16 X) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e2a388_st", LT_EXP2D_2A388, TBL_U16_F800, AXIS_U8_16_A, AXIS_U16_16_B, 40U << 4, 2880U) & 0xFFFFU;
    CHECK_NE("e2a388_st_nz", stock_val, 0U);
    for (r = 0U; r < 256U; ++r) *u16p(LT_POOL + r * 2U) = 0x4345U;
    map_slot_flash("e2a388_m", 0U, TBL_U16_F800, 0U, 0x00U, 512U);
    live_val = call_2d_5("e2a388_lv", LT_EXP2D_2A388, TBL_U16_F800, AXIS_U8_16_A, AXIS_U16_16_B, 40U << 4, 2880U) & 0xFFFFU;
    CHECK_EQ("e2a388_live", live_val, 0x4345U);
    CHECK_NE("e2a388_ne", live_val, stock_val);

    /* 14. lt_exp2d_2a6b4 (16x16 u7-or-128 u8, u8 Y, u8 X) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e2a6b4_st", LT_EXP2D_2A6B4, TBL_IGN_HOT_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U, 32U) & 0xFFU;
    fill_bytes(LT_POOL, 256U, 0x3AU);
    map_slot_flash("e2a6b4_m", 0U, TBL_IGN_HOT_M1, 0U, 0x00U, 256U);
    live_val = call_2d_5("e2a6b4_lv", LT_EXP2D_2A6B4, TBL_IGN_HOT_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U, 32U) & 0xFFU;
    CHECK_EQ("e2a6b4_live", live_val, 0x3AU);
    CHECK_NE("e2a6b4_ne", live_val, stock_val);

    /* 15. lt_exp2d_2b3b0 (8x8 s16, u16 Y, u16 X) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e2b3b0_st", LT_EXP2D_2B3B0, TBL_U16_F700, AXIS_U16_8_A, AXIS_U16_8_B, 107U, 1722U) & 0xFFFFU;
    for (r = 0U; r < 64U; ++r) *u16p(LT_POOL + r * 2U) = 0x4456U;
    map_slot_flash("e2b3b0_m", 0U, TBL_U16_F700, 0U, 0x00U, 128U);
    live_val = call_2d_5("e2b3b0_lv", LT_EXP2D_2B3B0, TBL_U16_F700, AXIS_U16_8_A, AXIS_U16_8_B, 107U, 1722U) & 0xFFFFU;
    CHECK_EQ("e2b3b0_live", live_val, 0x4456U);
    CHECK_NE("e2b3b0_ne", live_val, stock_val);

    /* 16. lt_exp2d_2b5a4 (16x16 s16, u16 Y, u16 X) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e2b5a4_st", LT_EXP2D_2B5A4, TBL_U16_F700, AXIS_U16_16_A, AXIS_U16_16_B, 4608U, 2880U) & 0xFFFFU;
    for (r = 0U; r < 256U; ++r) *u16p(LT_POOL + r * 2U) = 0x4567U;
    map_slot_flash("e2b5a4_m", 0U, TBL_U16_F700, 0U, 0x00U, 512U);
    live_val = call_2d_5("e2b5a4_lv", LT_EXP2D_2B5A4, TBL_U16_F700, AXIS_U16_16_A, AXIS_U16_16_B, 4608U, 2880U) & 0xFFFFU;
    CHECK_EQ("e2b5a4_live", live_val, 0x4567U);
    CHECK_NE("e2b5a4_ne", live_val, stock_val);

    /* 17. lt_exp2d_2b878 (16x16 s16, u8<<4 Y, u16 X) */
    reset_hooks_unlocked();
    stock_val = call_2d_5("e2b878_st", LT_EXP2D_2B878, TBL_U16_F800, AXIS_U8_16_A, AXIS_U16_16_B, 40U << 4, 2880U) & 0xFFFFU;
    for (r = 0U; r < 256U; ++r) *u16p(LT_POOL + r * 2U) = 0x4678U;
    map_slot_flash("e2b878_m", 0U, TBL_U16_F800, 0U, 0x00U, 512U);
    live_val = call_2d_5("e2b878_lv", LT_EXP2D_2B878, TBL_U16_F800, AXIS_U8_16_A, AXIS_U16_16_B, 40U << 4, 2880U) & 0xFFFFU;
    CHECK_EQ("e2b878_live", live_val, 0x4678U);
    CHECK_NE("e2b878_ne", live_val, stock_val);
}

static void test_section_b_exp1d_all9(void) {
    uint32_t i, stock_val, stock_same_x, live_val;

    /* 1. lt_exp1d_2ac9c (8x u8, u8 axis): full matrix (stock parity, hole,
     *    table-only, axis-only, both orderings tbl<ax and ax<tbl, miss). */
    reset_hooks_unlocked();
    /* TBL_IDLE_MAIN_M1 = [0x7e, 0x86, 0x88, 0x8f, 0x94, 0x98, 0x9c, 0xa0]
     * AXIS_U8_8_A      = [12, 15, 18, 21, 24, 27, 30, 34] */
    stock_val = call_3("e2ac9c_st", LT_EXP1D_2AC9C, TBL_IDLE_MAIN_M1, AXIS_U8_8_A, 21U) & 0xFFU;
    stock_same_x = call_3("e2ac9c_st80", LT_EXP1D_2AC9C, TBL_IDLE_MAIN_M1, AXIS_U8_8_A, 80U) & 0xFFU;
    CHECK_EQ("e2ac9c_st21", stock_val, 0x8FU);
    CHECK_EQ("e2ac9c_st80", stock_same_x, 0xA0U);
    for (i = 0U; i < 8U; ++i) {
        *u8p(LT_POOL + i) = (uint8_t)(0x40U + i);
        *u8p(LT_POOL + 0x20U + i) = (uint8_t)((i + 1U) * 20U); /* [20,40,60,80,100,120,140,160] */
    }
    /* Slot 1 = table (slot 0 hole exercises empty-slot skip in lt_exp1d_common!). */
    map_slot_flash("e2ac9c_t1", 1U, TBL_IDLE_MAIN_M1, 0U, 0x00U, 8U);
    live_val = call_3("e2ac9c_to", LT_EXP1D_2AC9C, TBL_IDLE_MAIN_M1, AXIS_U8_8_A, 21U) & 0xFFU;
    CHECK_EQ("e2ac9c_tbl_only", live_val, 0x43U);
    CHECK_NE("e2ac9c_ne", live_val, stock_val);
    /* Both redirected (tbl<ax: slot 1 < slot 2). */
    map_slot_flash("e2ac9c_a2", 2U, AXIS_U8_8_A, FLAG_AXIS_U8_MONO, 0x20U, 8U);
    CHECK_EQ("e2ac9c_both1",
             call_3("e2ac9c_b1", LT_EXP1D_2AC9C, TBL_IDLE_MAIN_M1, AXIS_U8_8_A, 100U) & 0xFFU,
             0x44U);
    /* Axis-only (unmap table -> x=80 is idx 3 in RAM axis -> Flash 0x8F != stock 0xA0). */
    (void)dispatch_cmd("e2ac9c_ut", OP_UNMAP, 1U, 0U, 0U, 0U, 0U, ST_OK);
    live_val = call_3("e2ac9c_ao", LT_EXP1D_2AC9C, TBL_IDLE_MAIN_M1, AXIS_U8_8_A, 80U) & 0xFFU;
    CHECK_EQ("e2ac9c_axis_only", live_val, 0x8FU);
    CHECK_NE("e2ac9c_ao_ne", live_val, stock_same_x);
    /* Reverse ordering (ax<tbl: slot 2 < slot 3). */
    map_slot_flash("e2ac9c_t3", 3U, TBL_IDLE_MAIN_M1, 0U, 0x00U, 8U);
    CHECK_EQ("e2ac9c_both2",
             call_3("e2ac9c_b2", LT_EXP1D_2AC9C, TBL_IDLE_MAIN_M1, AXIS_U8_8_A, 120U) & 0xFFU,
             0x45U);
    /* Unmapped miss while scan_limit > 0. */
    CHECK_NE("e2ac9c_miss",
             call_3("e2ac9c_ms", LT_EXP1D_2AC9C, TBL_IDLE_COLD_M1, AXIS_U8_8_B, 72U) & 0xFFU,
             0U);

    /* 2..9: Exercise ALL remaining 8 exp1d trampolines with stock parity & live redirect! */
    /* 2. lt_exp1d_2ad6c (16x u8, u8 axis) */
    reset_hooks_unlocked();
    stock_val = call_3("e2ad6c_st", LT_EXP1D_2AD6C, TBL_DFCO_HOLD_M1, AXIS_U8_16_A, 48U) & 0xFFU;
    for (i = 0U; i < 16U; ++i) *u8p(LT_POOL + i) = (uint8_t)(0x30U + i);
    map_slot_flash("e2ad6c_m", 0U, TBL_DFCO_HOLD_M1, 0U, 0x00U, 16U);
    live_val = call_3("e2ad6c_lv", LT_EXP1D_2AD6C, TBL_DFCO_HOLD_M1, AXIS_U8_16_A, 48U) & 0xFFU;
    CHECK_EQ("e2ad6c_live", live_val, 0x34U); /* 48 is idx 4 in AXIS_U8_16_A */
    CHECK_NE("e2ad6c_ne", live_val, stock_val);

    /* 3. lt_exp1d_2aeac (8x u16, u16 axis) */
    reset_hooks_unlocked();
    stock_val = call_3("e2aeac_st", LT_EXP1D_2AEAC, TBL_U16_F700, AXIS_U16_8_A, 107U) & 0xFFFFU;
    for (i = 0U; i < 8U; ++i) *u16p(LT_POOL + i * 2U) = (uint16_t)(0x5100U + i);
    map_slot_flash("e2aeac_m", 0U, TBL_U16_F700, 0U, 0x00U, 16U);
    live_val = call_3("e2aeac_lv", LT_EXP1D_2AEAC, TBL_U16_F700, AXIS_U16_8_A, 107U) & 0xFFFFU;
    CHECK_EQ("e2aeac_live", live_val, 0x5103U);
    CHECK_NE("e2aeac_ne", live_val, stock_val);

    /* 4. lt_exp1d_2af88 (16x u16, u16 axis) */
    reset_hooks_unlocked();
    stock_val = call_3("e2af88_st", LT_EXP1D_2AF88, TBL_U16_F700, AXIS_U16_16_A, 4608U) & 0xFFFFU;
    for (i = 0U; i < 16U; ++i) *u16p(LT_POOL + i * 2U) = (uint16_t)(0x5200U + i);
    map_slot_flash("e2af88_m", 0U, TBL_U16_F700, 0U, 0x00U, 32U);
    live_val = call_3("e2af88_lv", LT_EXP1D_2AF88, TBL_U16_F700, AXIS_U16_16_A, 4608U) & 0xFFFFU;
    CHECK_EQ("e2af88_live", live_val, 0x5203U);
    CHECK_NE("e2af88_ne", live_val, stock_val);

    /* 5. lt_exp1d_2b0d4 (32x u16, u16 axis) */
    reset_hooks_unlocked();
    stock_val = call_3("e2b0d4_st", LT_EXP1D_2B0D4, TBL_U16_F700, AXIS_U16_32_A, 81U) & 0xFFFFU;
    for (i = 0U; i < 32U; ++i) *u16p(LT_POOL + i * 2U) = (uint16_t)(0x5300U + i);
    map_slot_flash("e2b0d4_m", 0U, TBL_U16_F700, 0U, 0x00U, 64U);
    live_val = call_3("e2b0d4_lv", LT_EXP1D_2B0D4, TBL_U16_F700, AXIS_U16_32_A, 81U) & 0xFFFFU;
    CHECK_EQ("e2b0d4_live", live_val, 0x5303U);
    CHECK_NE("e2b0d4_ne", live_val, stock_val);

    /* 6. lt_exp1d_2b1f0 (16x u8, u16 axis) */
    reset_hooks_unlocked();
    stock_val = call_3("e2b1f0_st", LT_EXP1D_2B1F0, TBL_DFCO_HOLD_M1, AXIS_U16_16_A, 4608U) & 0xFFU;
    for (i = 0U; i < 16U; ++i) *u8p(LT_POOL + i) = (uint8_t)(0x20U + i);
    map_slot_flash("e2b1f0_m", 0U, TBL_DFCO_HOLD_M1, 0U, 0x00U, 16U);
    live_val = call_3("e2b1f0_lv", LT_EXP1D_2B1F0, TBL_DFCO_HOLD_M1, AXIS_U16_16_A, 4608U) & 0xFFU;
    CHECK_EQ("e2b1f0_live", live_val, 0x23U);
    CHECK_NE("e2b1f0_ne", live_val, stock_val);

    /* 7. lt_exp1d_2bbf8 (8x s16, u16 axis) */
    reset_hooks_unlocked();
    stock_val = call_3("e2bbf8_st", LT_EXP1D_2BBF8, TBL_U16_F800, AXIS_U16_8_A, 107U) & 0xFFFFU;
    for (i = 0U; i < 8U; ++i) *u16p(LT_POOL + i * 2U) = (uint16_t)(0x5400U + i);
    map_slot_flash("e2bbf8_m", 0U, TBL_U16_F800, 0U, 0x00U, 16U);
    live_val = call_3("e2bbf8_lv", LT_EXP1D_2BBF8, TBL_U16_F800, AXIS_U16_8_A, 107U) & 0xFFFFU;
    CHECK_EQ("e2bbf8_live", live_val, 0x5403U);
    CHECK_NE("e2bbf8_ne", live_val, stock_val);

    /* 8. lt_exp1d_2bcd4 (16x s16, u16 axis) */
    reset_hooks_unlocked();
    stock_val = call_3("e2bcd4_st", LT_EXP1D_2BCD4, TBL_U16_F800, AXIS_U16_16_A, 4608U) & 0xFFFFU;
    for (i = 0U; i < 16U; ++i) *u16p(LT_POOL + i * 2U) = (uint16_t)(0x5500U + i);
    map_slot_flash("e2bcd4_m", 0U, TBL_U16_F800, 0U, 0x00U, 32U);
    live_val = call_3("e2bcd4_lv", LT_EXP1D_2BCD4, TBL_U16_F800, AXIS_U16_16_A, 4608U) & 0xFFFFU;
    CHECK_EQ("e2bcd4_live", live_val, 0x5503U);
    CHECK_NE("e2bcd4_ne", live_val, stock_val);

    /* 9. lt_exp1d_2be20 (32x s16, u16 axis) */
    reset_hooks_unlocked();
    stock_val = call_3("e2be20_st", LT_EXP1D_2BE20, TBL_U16_F800, AXIS_U16_32_A, 81U) & 0xFFFFU;
    for (i = 0U; i < 32U; ++i) *u16p(LT_POOL + i * 2U) = (uint16_t)(0x5600U + i);
    map_slot_flash("e2be20_m", 0U, TBL_U16_F800, 0U, 0x00U, 64U);
    live_val = call_3("e2be20_lv", LT_EXP1D_2BE20, TBL_U16_F800, AXIS_U16_32_A, 81U) & 0xFFFFU;
    CHECK_EQ("e2be20_live", live_val, 0x5603U);
    CHECK_NE("e2be20_ne", live_val, stock_val);
}

static void test_section_b_r4_all13_and_mscf(void) {
    uint32_t i, stock_val, live_val;

    /* --- 1..3: Implicit 2D r4 routines (0x288b4, 0x289a8, 0x289cc) --- */
    reset_hooks_unlocked();
    /* 1. lt_r4_288b4 (8x8 u8 implicit 2D, row=r5>>5, col=r6>>5) + slot 0 hole! */
    stock_val = call_3("r288b4_st", LT_R4_288B4, TBL_IGN_S3_M1, 2U << 5, 3U << 5) & 0xFFU;
    CHECK_NE("r288b4_st_nz", stock_val, 0U);
    fill_bytes(LT_POOL, 64U, 0x51U);
    map_slot_flash("r288b4_m", 1U, TBL_IGN_S3_M1, 0U, 0x00U, 64U);
    live_val = call_3("r288b4_lv", LT_R4_288B4, TBL_IGN_S3_M1, 2U << 5, 3U << 5) & 0xFFU;
    CHECK_EQ("r288b4_live", live_val, 0x51U);
    CHECK_NE("r288b4_ne", live_val, stock_val);
    /* Unmapped miss while scan_limit > 0 exercises lt_r4_common miss loop! */
    CHECK_NE("r288b4_miss",
             call_3("r288b4_ms", LT_R4_288B4, TBL_FUEL_DEF_M1, 2U << 5, 3U << 5) & 0xFFU,
             0U);

    /* 2. lt_r4_289a8 (8x8 u8 implicit 2D nearest) */
    reset_hooks_unlocked();
    stock_val = call_3("r289a8_st", LT_R4_289A8, TBL_IGN_S3_M1, 1U << 5, 2U << 5) & 0xFFU;
    fill_bytes(LT_POOL, 64U, 0x52U);
    map_slot_flash("r289a8_m", 0U, TBL_IGN_S3_M1, 0U, 0x00U, 64U);
    live_val = call_3("r289a8_lv", LT_R4_289A8, TBL_IGN_S3_M1, 1U << 5, 2U << 5) & 0xFFU;
    CHECK_EQ("r289a8_live", live_val, 0x52U);
    CHECK_NE("r289a8_ne", live_val, stock_val);

    /* 3. lt_r4_289cc (8x8 u16 implicit 2D, row=r5>>13, col=r6>>13) */
    reset_hooks_unlocked();
    stock_val = call_3("r289cc_st", LT_R4_289CC, TBL_U16_F700, 1U << 13, 2U << 13) & 0xFFFFU;
    for (i = 0U; i < 64U; ++i) *u16p(LT_POOL + i * 2U) = 0x5345U;
    map_slot_flash("r289cc_m", 0U, TBL_U16_F700, 0U, 0x00U, 128U);
    live_val = call_3("r289cc_lv", LT_R4_289CC, TBL_U16_F700, 1U << 13, 2U << 13) & 0xFFFFU;
    CHECK_EQ("r289cc_live", live_val, 0x5345U);
    CHECK_NE("r289cc_ne", live_val, stock_val);

    /* --- 4..10 & 12..13: Remaining implicit 1D r4 routines --- */
    /* 4. lt_r4_2a9a4 (4x u8, r5 = idx<<6) */
    reset_hooks_unlocked();
    stock_val = call_3("r2a9a4_st", LT_R4_2A9A4, TBL_IDLE_MAIN_M1, 2U << 6, 0U) & 0xFFU;
    fill_bytes(LT_POOL, 4U, 0x54U);
    map_slot_flash("r2a9a4_m", 0U, TBL_IDLE_MAIN_M1, 0U, 0x00U, 4U);
    live_val = call_3("r2a9a4_lv", LT_R4_2A9A4, TBL_IDLE_MAIN_M1, 2U << 6, 0U) & 0xFFU;
    CHECK_EQ("r2a9a4_live", live_val, 0x54U);
    CHECK_NE("r2a9a4_ne", live_val, stock_val);

    /* 5. lt_r4_2a9f4 (8x u8, r5 = idx<<5) */
    reset_hooks_unlocked();
    stock_val = call_3("r2a9f4_st", LT_R4_2A9F4, TBL_IDLE_MAIN_M1, 3U << 5, 0U) & 0xFFU;
    fill_bytes(LT_POOL, 8U, 0x55U);
    map_slot_flash("r2a9f4_m", 0U, TBL_IDLE_MAIN_M1, 0U, 0x00U, 8U);
    live_val = call_3("r2a9f4_lv", LT_R4_2A9F4, TBL_IDLE_MAIN_M1, 3U << 5, 0U) & 0xFFU;
    CHECK_EQ("r2a9f4_live", live_val, 0x55U);
    CHECK_NE("r2a9f4_ne", live_val, stock_val);

    /* 6. lt_r4_2aa48 (16x u8, r5 = idx<<4) */
    reset_hooks_unlocked();
    stock_val = call_3("r2aa48_st", LT_R4_2AA48, TBL_DFCO_HOLD_M1, 8U << 4, 0U) & 0xFFU;
    fill_bytes(LT_POOL, 16U, 0x56U);
    map_slot_flash("r2aa48_m", 0U, TBL_DFCO_HOLD_M1, 0U, 0x00U, 16U);
    live_val = call_3("r2aa48_lv", LT_R4_2AA48, TBL_DFCO_HOLD_M1, 8U << 4, 0U) & 0xFFU;
    CHECK_EQ("r2aa48_live", live_val, 0x56U);
    CHECK_NE("r2aa48_ne", live_val, stock_val);

    /* 7. lt_r4_2aa98 (32x u8, r5 = idx<<3) */
    reset_hooks_unlocked();
    stock_val = call_3("r2aa98_st", LT_R4_2AA98, TBL_IGN_HOT_M1, 5U << 3, 0U) & 0xFFU;
    fill_bytes(LT_POOL, 32U, 0x57U);
    map_slot_flash("r2aa98_m", 0U, TBL_IGN_HOT_M1, 0U, 0x00U, 32U);
    live_val = call_3("r2aa98_lv", LT_R4_2AA98, TBL_IGN_HOT_M1, 5U << 3, 0U) & 0xFFU;
    CHECK_EQ("r2aa98_live", live_val, 0x57U);
    CHECK_NE("r2aa98_ne", live_val, stock_val);

    /* 8. lt_r4_2aaec (4x u16, r5 = idx<<14) */
    reset_hooks_unlocked();
    stock_val = call_3("r2aaec_st", LT_R4_2AAEC, TBL_U16_F700, 2U << 14, 0U) & 0xFFFFU;
    for (i = 0U; i < 4U; ++i) *u16p(LT_POOL + i * 2U) = 0x5811U;
    map_slot_flash("r2aaec_m", 0U, TBL_U16_F700, 0U, 0x00U, 8U);
    live_val = call_3("r2aaec_lv", LT_R4_2AAEC, TBL_U16_F700, 2U << 14, 0U) & 0xFFFFU;
    CHECK_EQ("r2aaec_live", live_val, 0x5811U);
    CHECK_NE("r2aaec_ne", live_val, stock_val);

    /* 9. lt_r4_2ab40 (8x u16, r5 = idx<<13) */
    reset_hooks_unlocked();
    stock_val = call_3("r2ab40_st", LT_R4_2AB40, TBL_U16_F700, 3U << 13, 0U) & 0xFFFFU;
    for (i = 0U; i < 8U; ++i) *u16p(LT_POOL + i * 2U) = 0x5922U;
    map_slot_flash("r2ab40_m", 0U, TBL_U16_F700, 0U, 0x00U, 16U);
    live_val = call_3("r2ab40_lv", LT_R4_2AB40, TBL_U16_F700, 3U << 13, 0U) & 0xFFFFU;
    CHECK_EQ("r2ab40_live", live_val, 0x5922U);
    CHECK_NE("r2ab40_ne", live_val, stock_val);

    /* 10. lt_r4_2ab98 (16x u16, r5 = idx<<12) */
    reset_hooks_unlocked();
    stock_val = call_3("r2ab98_st", LT_R4_2AB98, TBL_U16_F700, 4U << 12, 0U) & 0xFFFFU;
    for (i = 0U; i < 16U; ++i) *u16p(LT_POOL + i * 2U) = 0x5A33U;
    map_slot_flash("r2ab98_m", 0U, TBL_U16_F700, 0U, 0x00U, 32U);
    live_val = call_3("r2ab98_lv", LT_R4_2AB98, TBL_U16_F700, 4U << 12, 0U) & 0xFFFFU;
    CHECK_EQ("r2ab98_live", live_val, 0x5A33U);
    CHECK_NE("r2ab98_ne", live_val, stock_val);

    /* 11. lt_r4_2abec -> Dual MAF Bank 1 (0x00015996) + Bank 2 (0x00015916) -> 0x0002ABEC! */
    reset_hooks_unlocked();
    CHECK_EQ("maf_b1_stock_mid",
             call_3("maf_b1_sm", LT_R4_2ABEC, MAF_BANK1_ROM, 0x1000U, 0U) & 0xFFFFU,
             0x03F4U);
    CHECK_EQ("maf_b1_stock_clamp",
             call_3("maf_b1_sc", LT_R4_2ABEC, MAF_BANK1_ROM, 0x4000U, 0U) & 0xFFFFU,
             0xF19FU);
    CHECK_EQ("maf_b2_stock_mid",
             call_3("maf_b2_sm", LT_R4_2ABEC, MAF_BANK2_ROM, 0x1000U, 0U) & 0xFFFFU,
             0x03ECU);
    CHECK_EQ("maf_b2_stock_clamp",
             call_3("maf_b2_sc", LT_R4_2ABEC, MAF_BANK2_ROM, 0x4000U, 0U) & 0xFFFFU,
             0xF17BU);
    /* Map Bank 2 first -> calling Bank 1 hits lt_r4_common miss loop cleanly! */
    map_slot_flash("maf_b2_map", 0U, MAF_BANK2_ROM, FLAG_COPY_FLASH, 0x080U, 128U);
    CHECK_EQ("maf_b1_miss_parity",
             call_3("maf_b1_mp", LT_R4_2ABEC, MAF_BANK1_ROM, 0x1000U, 0U) & 0xFFFFU,
             0x03F4U);
    map_slot_flash("maf_b1_map", 1U, MAF_BANK1_ROM, FLAG_COPY_FLASH, 0x000U, 128U);
    *u16p(LT_POOL + 0x000U + 16U * 2U) = 0x2222U;
    *u16p(LT_POOL + 0x000U + 63U * 2U) = 0xA111U;
    *u16p(LT_POOL + 0x080U + 16U * 2U) = 0x3333U;
    *u16p(LT_POOL + 0x080U + 63U * 2U) = 0xB222U;
    CHECK_EQ("maf_b1_live_mid",
             call_3("maf_b1_lm", LT_R4_2ABEC, MAF_BANK1_ROM, 0x1000U, 0U) & 0xFFFFU,
             0x2222U);
    CHECK_EQ("maf_b1_live_clamp",
             call_3("maf_b1_lc", LT_R4_2ABEC, MAF_BANK1_ROM, 0x4000U, 0U) & 0xFFFFU,
             0xA111U);
    CHECK_EQ("maf_b2_live_mid",
             call_3("maf_b2_lm", LT_R4_2ABEC, MAF_BANK2_ROM, 0x1000U, 0U) & 0xFFFFU,
             0x3333U);
    CHECK_EQ("maf_b2_live_clamp",
             call_3("maf_b2_lc", LT_R4_2ABEC, MAF_BANK2_ROM, 0x4000U, 0U) & 0xFFFFU,
             0xB222U);

    /* 12. lt_r4_2ac3c (16x s8-biased u8, r5 = idx<<4) */
    reset_hooks_unlocked();
    stock_val = call_3("r2ac3c_st", LT_R4_2AC3C, TBL_DFCO_HOLD_M1, 8U << 4, 0U) & 0xFFU;
    fill_bytes(LT_POOL, 16U, 0x9AU);
    map_slot_flash("r2ac3c_m", 0U, TBL_DFCO_HOLD_M1, 0U, 0x00U, 16U);
    live_val = call_3("r2ac3c_lv", LT_R4_2AC3C, TBL_DFCO_HOLD_M1, 8U << 4, 0U) & 0xFFU;
    CHECK_EQ("r2ac3c_live", live_val, 0x9AU);
    CHECK_NE("r2ac3c_ne", live_val, stock_val);

    /* 13. lt_r4_2bba4 (16x s16, r5 = idx<<12) */
    reset_hooks_unlocked();
    stock_val = call_3("r2bba4_st", LT_R4_2BBA4, TBL_U16_F800, 4U << 12, 0U) & 0xFFFFU;
    for (i = 0U; i < 16U; ++i) *u16p(LT_POOL + i * 2U) = 0x5B44U;
    map_slot_flash("r2bba4_m", 0U, TBL_U16_F800, 0U, 0x00U, 32U);
    live_val = call_3("r2bba4_lv", LT_R4_2BBA4, TBL_U16_F800, 4U << 12, 0U) & 0xFFFFU;
    CHECK_EQ("r2bba4_live", live_val, 0x5B44U);
    CHECK_NE("r2bba4_ne", live_val, stock_val);

    /* --- REAL MSCF ADAPTERS CHAINED TO LIVE TUNING (Map 1 & Map 2 isolation!) --- */

    /* A. ignition_adapter (0x13B340 -> lt_exp2d_29ba8) */
    reset_hooks_unlocked();
    *u8p(MS_ACTIVE_SLOT) = 0U;
    stock_val = call_2d_5("ms_ign_m1_st", MS_IGN_ADAPTER, TBL_IGN_HOT_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U << 2, 32U) & 0xFFU;
    map_slot_flash("ms_ign_m1_map", 0U, TBL_IGN_HOT_M1, FLAG_COPY_FLASH, 0x000U, 256U);
    fill_bytes(LT_POOL, 256U, 0x51U);
    CHECK_EQ("ms_ign_m1_lv",
             call_2d_5("ms_ign_m1_l", MS_IGN_ADAPTER, TBL_IGN_HOT_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U << 2, 32U) & 0xFFU,
             0x51U);
    *u8p(MS_ACTIVE_SLOT) = 1U; /* Map 2 must remain isolated! */
    CHECK_EQ("ms_ign_m2_iso",
             call_2d_5("ms_ign_m2_i", MS_IGN_ADAPTER, TBL_IGN_HOT_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U << 2, 32U) & 0xFFU,
             stock_val);
    map_slot_flash("ms_ign_m2_map", 1U, TBL_IGN_HOT_M2, FLAG_COPY_FLASH, 0x100U, 256U);
    fill_bytes(LT_POOL + 0x100U, 256U, 0x62U);
    CHECK_EQ("ms_ign_m2_lv",
             call_2d_5("ms_ign_m2_l", MS_IGN_ADAPTER, TBL_IGN_HOT_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U << 2, 32U) & 0xFFU,
             0x62U);

    /* B. fuel_compensation_adapter (0x13B380 -> lt_exp2d_298b4) */
    reset_hooks_unlocked();
    *u8p(MS_ACTIVE_SLOT) = 0U;
    stock_val = call_2d_5("ms_fuel_m1_st", MS_FUEL_ADAPTER, TBL_FUEL_DEF_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U << 2, 32U) & 0xFFU;
    map_slot_flash("ms_fuel_m1_map", 0U, TBL_FUEL_DEF_M1, FLAG_COPY_FLASH, 0x000U, 256U);
    fill_bytes(LT_POOL, 256U, 0x91U);
    CHECK_EQ("ms_fuel_m1_lv",
             call_2d_5("ms_fuel_m1_l", MS_FUEL_ADAPTER, TBL_FUEL_DEF_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U << 2, 32U) & 0xFFU,
             0x91U);
    *u8p(MS_ACTIVE_SLOT) = 1U;
    CHECK_EQ("ms_fuel_m2_iso",
             call_2d_5("ms_fuel_m2_i", MS_FUEL_ADAPTER, TBL_FUEL_DEF_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U << 2, 32U) & 0xFFU,
             stock_val);
    map_slot_flash("ms_fuel_m2_map", 1U, TBL_FUEL_DEF_M2, FLAG_COPY_FLASH, 0x100U, 256U);
    fill_bytes(LT_POOL + 0x100U, 256U, 0x92U);
    CHECK_EQ("ms_fuel_m2_lv",
             call_2d_5("ms_fuel_m2_l", MS_FUEL_ADAPTER, TBL_FUEL_DEF_M1, AXIS_U8_16_A, AXIS_U8_16_B, 40U << 2, 32U) & 0xFFU,
             0x92U);

    /* C. ignition_state_adapter (0x13E080 -> lt_exp2d_293d8) */
    reset_hooks_unlocked();
    *u8p(MS_ACTIVE_SLOT) = 0U;
    stock_val = call_2d_5("ms_igns3_m1_st", MS_IGN_STATE_ADAPT, TBL_IGN_S3_M1, AXIS_U8_8_A, AXIS_U8_8_B, 21U << 2, 72U) & 0xFFU;
    map_slot_flash("ms_igns3_m1_map", 0U, TBL_IGN_S3_M1, FLAG_COPY_FLASH, 0x000U, 64U);
    fill_bytes(LT_POOL, 64U, 0x41U);
    CHECK_EQ("ms_igns3_m1_lv",
             call_2d_5("ms_igns3_m1_l", MS_IGN_STATE_ADAPT, TBL_IGN_S3_M1, AXIS_U8_8_A, AXIS_U8_8_B, 21U << 2, 72U) & 0xFFU,
             0x41U);
    *u8p(MS_ACTIVE_SLOT) = 1U;
    CHECK_EQ("ms_igns3_m2_iso",
             call_2d_5("ms_igns3_m2_i", MS_IGN_STATE_ADAPT, TBL_IGN_S3_M1, AXIS_U8_8_A, AXIS_U8_8_B, 21U << 2, 72U) & 0xFFU,
             stock_val);
    map_slot_flash("ms_igns3_m2_map", 1U, TBL_IGN_S3_M2, FLAG_COPY_FLASH, 0x100U, 64U);
    fill_bytes(LT_POOL + 0x100U, 64U, 0x42U);
    CHECK_EQ("ms_igns3_m2_lv",
             call_2d_5("ms_igns3_m2_l", MS_IGN_STATE_ADAPT, TBL_IGN_S3_M1, AXIS_U8_8_A, AXIS_U8_8_B, 21U << 2, 72U) & 0xFFU,
             0x42U);

    /* D. full_dfco_adapter (0x13B480 -> lt_r4_2aa48) */
    reset_hooks_unlocked();
    *u8p(MS_ACTIVE_SLOT) = 0U;
    CHECK_EQ("ms_dfco_m1_st",
             call_3("ms_dfco_m1_s", MS_FULL_DFCO_ADAPT, TBL_DFCO_HOLD_M1, 0x80U, 0U) & 0xFFU,
             0x60U);
    map_slot_flash("ms_dfco_m1_map", 0U, TBL_DFCO_HOLD_M1, FLAG_COPY_FLASH, 0x000U, 16U);
    *u8p(LT_POOL + 8U) = 0x52U;
    CHECK_EQ("ms_dfco_m1_lv",
             call_3("ms_dfco_m1_l", MS_FULL_DFCO_ADAPT, TBL_DFCO_HOLD_M1, 0x80U, 0U) & 0xFFU,
             0x52U);
    *u8p(MS_ACTIVE_SLOT) = 1U;
    CHECK_EQ("ms_dfco_m2_iso",
             call_3("ms_dfco_m2_i", MS_FULL_DFCO_ADAPT, TBL_DFCO_HOLD_M1, 0x80U, 0U) & 0xFFU,
             0x60U);
    map_slot_flash("ms_dfco_m2_map", 1U, TBL_DFCO_HOLD_M2, FLAG_COPY_FLASH, 0x020U, 16U);
    *u8p(LT_POOL + 0x20U + 8U) = 0x5AU;
    CHECK_EQ("ms_dfco_m2_lv",
             call_3("ms_dfco_m2_l", MS_FULL_DFCO_ADAPT, TBL_DFCO_HOLD_M1, 0x80U, 0U) & 0xFFU,
             0x5AU);

    /* E. idle_ignition_adapter (0x13D000 -> lt_r4_2a9f4) */
    reset_hooks_unlocked();
    *u8p(MS_ACTIVE_SLOT) = 0U;
    CHECK_EQ("ms_idle_m1_st",
             call_3("ms_idle_m1_s", MS_IDLE_IGN_ADAPTER, TBL_IDLE_MAIN_M1, 0x60U, 0U) & 0xFFU,
             0x8FU);
    map_slot_flash("ms_idle_m1_map", 0U, TBL_IDLE_MAIN_M1, FLAG_COPY_FLASH, 0x000U, 8U);
    *u8p(LT_POOL + 3U) = 0x64U;
    CHECK_EQ("ms_idle_m1_lv",
             call_3("ms_idle_m1_l", MS_IDLE_IGN_ADAPTER, TBL_IDLE_MAIN_M1, 0x60U, 0U) & 0xFFU,
             0x64U);
    *u8p(MS_ACTIVE_SLOT) = 1U;
    CHECK_EQ("ms_idle_m2_iso",
             call_3("ms_idle_m2_i", MS_IDLE_IGN_ADAPTER, TBL_IDLE_MAIN_M1, 0x60U, 0U) & 0xFFU,
             0x8FU);
    map_slot_flash("ms_idle_m2_map", 1U, TBL_IDLE_MAIN_M2, FLAG_COPY_FLASH, 0x020U, 8U);
    *u8p(LT_POOL + 0x20U + 3U) = 0x74U;
    CHECK_EQ("ms_idle_m2_lv",
             call_3("ms_idle_m2_l", MS_IDLE_IGN_ADAPTER, TBL_IDLE_MAIN_M1, 0x60U, 0U) & 0xFFU,
             0x74U);

    /* F. idle_ignition_pool_2_adapter (0x13B3C0 -> lt_r4_2a9f4) */
    reset_hooks_unlocked();
    *u8p(MS_ACTIVE_SLOT) = 0U;
    CHECK_EQ("ms_idlep2_m1_st",
             call_3("ms_ip2_m1_s", MS_IDLE_P2_ADAPTER, TBL_IDLE_WARM_M1, 0x60U, 0U) & 0xFFU,
             0x8CU);
    map_slot_flash("ms_idlep2_m1_map", 0U, TBL_IDLE_WARM_M1, FLAG_COPY_FLASH, 0x000U, 8U);
    *u8p(LT_POOL + 3U) = 0x65U;
    CHECK_EQ("ms_idlep2_m1_lv",
             call_3("ms_ip2_m1_l", MS_IDLE_P2_ADAPTER, TBL_IDLE_WARM_M1, 0x60U, 0U) & 0xFFU,
             0x65U);
    *u8p(MS_ACTIVE_SLOT) = 1U;
    CHECK_EQ("ms_idlep2_m2_iso",
             call_3("ms_ip2_m2_i", MS_IDLE_P2_ADAPTER, TBL_IDLE_WARM_M1, 0x60U, 0U) & 0xFFU,
             0x8CU);
    map_slot_flash("ms_idlep2_m2_map", 1U, TBL_IDLE_WARM_M2, FLAG_COPY_FLASH, 0x020U, 8U);
    *u8p(LT_POOL + 0x20U + 3U) = 0x75U;
    CHECK_EQ("ms_idlep2_m2_lv",
             call_3("ms_ip2_m2_l", MS_IDLE_P2_ADAPTER, TBL_IDLE_WARM_M1, 0x60U, 0U) & 0xFFU,
             0x75U);

    *u8p(MS_ACTIVE_SLOT) = 0U;
}

/* ===========================================================================
 * Section C: Standalone HCAN-II (lt_hcan1_init_wrapper, lt_main_wrapper,
 *            lt_sle1_isr, lt_mb26_submit)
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
    fill_bytes(HCAN_MB22, 20U, 0U);
    fill_bytes(HCAN_MB26, 20U, 0U);
}

static void stage_mb22_frame(
    uint16_t ctrl0, uint8_t dlc, uint32_t w0, uint32_t w1,
    uint16_t rxpr1, uint16_t rfpr1)
{
    *u16p(HCAN_MB22 + 0x0U) = ctrl0;
    *u8p(HCAN_MB22 + 0x5U) = dlc;
    *u16p(HCAN_MB22 + 0x8U) = (uint16_t)(w0 >> 16);
    *u16p(HCAN_MB22 + 0xAU) = (uint16_t)(w0 & 0xFFFFU);
    *u16p(HCAN_MB22 + 0xCU) = (uint16_t)(w1 >> 16);
    *u16p(HCAN_MB22 + 0xEU) = (uint16_t)(w1 & 0xFFFFU);
    *u16p(HCAN_RXPR1) = rxpr1;
    *u16p(HCAN_RFPR1) = rfpr1;
    *u16p(HCAN_UMSR1) = 0U;
}

static void call_main_wrapper(const char *label) {
    struct lt_call_args a = {0};
    a.entry = LT_MAIN_WRAPPER;
    a.sr_in_mask = 1U; /* Enter SR.I=0; stubbed 0x00021240 raises SR.I=15. */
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
    /* Verify PR and SP seen on entry to tail-chained stock 0x00127910! */
    CHECK_EQ(label, *u32p(STUB_SLE1_REGS + 32U), out[8]);
    CHECK_EQ(label, *u32p(STUB_SLE1_REGS + 36U), out[9]);
}

static void test_section_c_standalone_hcan(void) {
    uint32_t w0, w1, data32;
    uint8_t saved_byte;

    reset_hooks_unlocked();
    *u8p(ST_UNLOCKED) = 0U;
    fill_bytes(STUB_LOG, 128U, 0U);
    clear_hcan_regs();

    /* --- 1. lt_hcan1_init_wrapper (0x001405A0) --- */
    /* 1a. Normal init: preserves r0, configures MB22 & MB26, updates MBIMR1, W1C clears, resets TX flags! */
    *u16p(HCAN_MBIMR1) = 0xA5A5U;
    *u16p(HCAN_MB22 + 0x2U) = 0x1234U;
    *u16p(HCAN_MB22 + 0x6U) = 0x5678U;
    *u16p(HCAN_MB22 + 0x10U) = 0x9ABCU;
    *u16p(HCAN_MB22 + 0x12U) = 0xDEF0U;
    *u16p(HCAN_MB26 + 0x2U) = 0x1111U;
    *u16p(HCAN_MB26 + 0x6U) = 0x2222U;
    *u16p(HCAN_MB26 + 0x10U) = 0x3333U;
    *u16p(HCAN_MB26 + 0x12U) = 0x4444U;
    *u8p(ST_RESP_PENDING) = 1U;
    *u8p(ST_LT_TX_ACTIVE) = 1U;
    *u8p(ST_LT_TX_AGE) = 3U;
    {
        struct lt_call_args a = {0};
        a.entry = LT_HCAN1_INIT_WRAP;
        a.sr_in_mask = 1U; /* SR.I=0 -> must return SR.I=0! */
        lt_invoke_checked(&a);
        CHECK_EQ("hcan_init_regs", a.regs_ok, 1U);
        CHECK_EQ("hcan_init_r0", a.result_r0, HCAN_INIT_SENTINEL);
        CHECK_EQ("hcan_init_sr", a.sr_out & 0xF0U, 0U);
    }
    CHECK_EQ("hcan_init_stock_cnt", *u32p(STUB_HCAN_INIT_CNT), 1U);
    CHECK_EQ("hcan_mb22_ctrl0", *u16p(HCAN_MB22 + 0x0U), 0x6FF0U);
    CHECK_EQ("hcan_mb22_ctrl1", *u16p(HCAN_MB22 + 0x2U), 0U);
    CHECK_EQ("hcan_mb22_ctrl2", *u16p(HCAN_MB22 + 0x4U), 0x0208U);
    CHECK_EQ("hcan_mb22_ts",    *u16p(HCAN_MB22 + 0x6U), 0U);
    CHECK_EQ("hcan_mb22_lafm0", *u16p(HCAN_MB22 + 0x10U), 0U);
    CHECK_EQ("hcan_mb22_lafm1", *u16p(HCAN_MB22 + 0x12U), 0U);
    CHECK_EQ("hcan_mb22_rxpr1", *u16p(HCAN_RXPR1), MB22_MASK);
    CHECK_EQ("hcan_mb22_rfpr1", *u16p(HCAN_RFPR1), MB22_MASK);
    CHECK_EQ("hcan_mb22_umsr1", *u16p(HCAN_UMSR1), MB22_MASK);
    CHECK_EQ("hcan_mb26_ctrl0", *u16p(HCAN_MB26 + 0x0U), 0x6FE0U);
    CHECK_EQ("hcan_mb26_ctrl1", *u16p(HCAN_MB26 + 0x2U), 0U);
    CHECK_EQ("hcan_mb26_ctrl2", *u16p(HCAN_MB26 + 0x4U), 0x0008U);
    CHECK_EQ("hcan_mb26_ts",    *u16p(HCAN_MB26 + 0x6U), 0U);
    CHECK_EQ("hcan_mb26_lafm0", *u16p(HCAN_MB26 + 0x10U), 0U);
    CHECK_EQ("hcan_mb26_lafm1", *u16p(HCAN_MB26 + 0x12U), 0U);
    CHECK_EQ("hcan_mb26_txack", *u16p(HCAN_TXACK1), MB26_MASK);
    CHECK_EQ("hcan_mb26_aback", *u16p(HCAN_ABACK1), MB26_MASK);
    CHECK_EQ("hcan_mbimr1",     *u16p(HCAN_MBIMR1), (0xA5A5U | MB22_MASK) & ~MB26_MASK);
    CHECK_EQ("hcan_rst_pend",   *u8p(ST_RESP_PENDING), 0U);
    CHECK_EQ("hcan_rst_act",    *u8p(ST_LT_TX_ACTIVE), 0U);
    CHECK_EQ("hcan_rst_age",    *u8p(ST_LT_TX_AGE), 0U);

    /* 1b. Bad LTCF magic & bad integrity fail-closed (preserves r0, touches zero HCAN regs!). */
    clear_hcan_regs();
    saved_byte = *u8p(LT_CFG_ADDR);
    *u8p(LT_CFG_ADDR) = 'X';
    {
        struct lt_call_args a = {0};
        a.entry = LT_HCAN1_INIT_WRAP;
        lt_invoke_checked(&a);
        CHECK_EQ("hcan_bad_magic_r0", a.result_r0, HCAN_INIT_SENTINEL);
    }
    CHECK_EQ("hcan_bad_magic_no_mb22", *u16p(HCAN_MB22), 0U);
    *u8p(LT_CFG_ADDR) = saved_byte;

    saved_byte = *u8p(LT_CFG_ADDR + 0x14U);
    *u8p(LT_CFG_ADDR + 0x14U) = 'Z';
    {
        struct lt_call_args a = {0};
        a.entry = LT_HCAN1_INIT_WRAP;
        lt_invoke_checked(&a);
        CHECK_EQ("hcan_bad_integ_r0", a.result_r0, HCAN_INIT_SENTINEL);
    }
    CHECK_EQ("hcan_bad_integ_no_mb22", *u16p(HCAN_MB22), 0U);
    *u8p(LT_CFG_ADDR + 0x14U) = saved_byte;

    /* --- 2. lt_main_wrapper (0x00140680) --- */
    /* 2a. Valid LT_HELLO(page=0) with upper-nibble DLC noise (0xF8 & 0x0F == 8)! */
    clear_hcan_regs();
    build_frame(OP_HELLO, 0U, 0U, 0U, 0U, 0U, &w0, &w1);
    stage_mb22_frame(0x6FF0U, 0xF8U, w0, w1, MB22_MASK, 0U);
    call_main_wrapper("main_hello_ok");
    CHECK_EQ("main_stock_cnt", *u32p(STUB_MAIN_CALLS), 1U);
    CHECK_EQ("main_mb26_id", *u16p(HCAN_MB26), 0x6FE0U);
    CHECK_EQ("main_mb26_ctrl2", *u16p(HCAN_MB26 + 4U), 0x0008U);
    CHECK_EQ("main_txpr1", *u16p(HCAN_TXPR1), MB26_MASK);
    CHECK_EQ("main_lt_tx_active", *u8p(ST_LT_TX_ACTIVE), 1U);
    CHECK_EQ("main_resp_pending_clr", *u8p(ST_RESP_PENDING), 0U);
    {
        uint32_t mb_w0 = ((uint32_t)*u16p(HCAN_MB26 + 0x8U) << 16) | *u16p(HCAN_MB26 + 0xAU);
        uint32_t mb_w1 = ((uint32_t)*u16p(HCAN_MB26 + 0xCU) << 16) | *u16p(HCAN_MB26 + 0xEU);
        verify_reply_crc_and_decode("main_mb26_reply", mb_w0, mb_w1, OP_HELLO, ST_OK, &data32);
        /* page 0: ver=1, pool=16384 (0x4000), locked=0x80 */
        CHECK_EQ("main_hello_p0", data32, 0x01400080U);
    }

    /* 2b. Bad magic / bad integrity early return in lt_main_wrapper. */
    *u8p(ST_LT_TX_ACTIVE) = 0U;
    clear_hcan_regs();
    saved_byte = *u8p(LT_CFG_ADDR);
    *u8p(LT_CFG_ADDR) = 'X';
    stage_mb22_frame(0x6FF0U, 0x08U, w0, w1, MB22_MASK, 0U);
    call_main_wrapper("main_bad_magic");
    CHECK_EQ("main_bad_magic_idle", *u8p(ST_LT_TX_ACTIVE), 0U);
    *u8p(LT_CFG_ADDR) = saved_byte;

    saved_byte = *u8p(LT_CFG_ADDR + 0x14U);
    *u8p(LT_CFG_ADDR + 0x14U) = 'Z';
    stage_mb22_frame(0x6FF0U, 0x08U, w0, w1, MB22_MASK, 0U);
    call_main_wrapper("main_bad_integ");
    CHECK_EQ("main_bad_integ_idle", *u8p(ST_LT_TX_ACTIVE), 0U);
    *u8p(LT_CFG_ADDR + 0x14U) = saved_byte;

    /* 2c. MB22 RX rejection matrix (no RXPR1, stale RFPR1 only, RXPR1+RFPR1,
     *     IDE=1, RTR=1, DLC!=8, opcode < 0x20, opcode > 0x2F). */
    clear_hcan_regs();
    call_main_wrapper("main_rx_idle");
    CHECK_EQ("main_rx_idle_ok", *u8p(ST_LT_TX_ACTIVE), 0U);

    clear_hcan_regs();
    *u16p(HCAN_RFPR1) = MB22_MASK;
    call_main_wrapper("main_rfpr_only");
    CHECK_EQ("main_rfpr_only_clr", *u16p(HCAN_UMSR1), MB22_MASK);
    CHECK_EQ("main_rfpr_only_idle", *u8p(ST_LT_TX_ACTIVE), 0U);

    clear_hcan_regs();
    stage_mb22_frame(0x6FF0U, 0x08U, w0, w1, MB22_MASK, MB22_MASK);
    call_main_wrapper("main_rxpr_rfpr");
    CHECK_EQ("main_rxpr_rfpr_idle", *u8p(ST_LT_TX_ACTIVE), 0U);

    clear_hcan_regs();
    stage_mb22_frame(0x6FF4U, 0x08U, w0, w1, MB22_MASK, 0U); /* IDE=1 */
    call_main_wrapper("main_ide");
    CHECK_EQ("main_ide_idle", *u8p(ST_LT_TX_ACTIVE), 0U);

    clear_hcan_regs();
    stage_mb22_frame(0x6FF8U, 0x08U, w0, w1, MB22_MASK, 0U); /* RTR=1 */
    call_main_wrapper("main_rtr");
    CHECK_EQ("main_rtr_idle", *u8p(ST_LT_TX_ACTIVE), 0U);

    clear_hcan_regs();
    stage_mb22_frame(0x6FF0U, 0x07U, w0, w1, MB22_MASK, 0U); /* DLC=7 */
    call_main_wrapper("main_dlc7");
    CHECK_EQ("main_dlc7_idle", *u8p(ST_LT_TX_ACTIVE), 0U);

    clear_hcan_regs();
    build_frame(0x1FU, 0U, 0U, 0U, 0U, 0U, &w0, &w1);
    stage_mb22_frame(0x6FF0U, 0x08U, w0, w1, MB22_MASK, 0U); /* op < 0x20 */
    call_main_wrapper("main_op1f");
    CHECK_EQ("main_op1f_idle", *u8p(ST_LT_TX_ACTIVE), 0U);
    CHECK_EQ("main_op1f_no_resp", *u8p(ST_RESP_PENDING), 0U);

    clear_hcan_regs();
    build_frame(0x30U, 0U, 0U, 0U, 0U, 0U, &w0, &w1);
    stage_mb22_frame(0x6FF0U, 0x08U, w0, w1, MB22_MASK, 0U); /* op > 0x2F */
    call_main_wrapper("main_op30");
    CHECK_EQ("main_op30_idle", *u8p(ST_LT_TX_ACTIVE), 0U);
    CHECK_EQ("main_op30_no_resp", *u8p(ST_RESP_PENDING), 0U);

    /* 2d. MB26 3-state busy guard: State (b) age 0->1->2->3 TXCR1 + saturate,
     *     State (c) TXACK1/ABACK1 awaiting SLE1, State (a) bus-off self-heal! */
    clear_hcan_regs();
    *u16p(HCAN_TXPR1) = MB26_MASK;
    *u8p(ST_LT_TX_ACTIVE) = 1U;
    *u8p(ST_LT_TX_AGE) = 0U;

    call_main_wrapper("busy_b_t1");
    CHECK_EQ("busy_b_age1", *u8p(ST_LT_TX_AGE), 1U);
    CHECK_EQ("busy_b_no_txcr1", *u16p(HCAN_TXCR1), 0U);

    call_main_wrapper("busy_b_t2");
    CHECK_EQ("busy_b_age2", *u8p(ST_LT_TX_AGE), 2U);
    CHECK_EQ("busy_b_no_txcr2", *u16p(HCAN_TXCR1), 0U);

    call_main_wrapper("busy_b_t3");
    CHECK_EQ("busy_b_age3", *u8p(ST_LT_TX_AGE), 3U);
    CHECK_EQ("busy_b_txcr3", *u16p(HCAN_TXCR1), MB26_MASK);

    *u16p(HCAN_TXCR1) = 0U;
    call_main_wrapper("busy_b_t4_sat");
    CHECK_EQ("busy_b_age_sat", *u8p(ST_LT_TX_AGE), 3U);
    CHECK_EQ("busy_b_txcr_sat", *u16p(HCAN_TXCR1), MB26_MASK);

    /* State (c): TXPR1==0 && TXACK1==1 -> awaits SLE1. */
    clear_hcan_regs();
    *u16p(HCAN_TXACK1) = MB26_MASK;
    call_main_wrapper("busy_c_txack");
    CHECK_EQ("busy_c_txack_active", *u8p(ST_LT_TX_ACTIVE), 1U);

    clear_hcan_regs();
    *u16p(HCAN_ABACK1) = MB26_MASK;
    call_main_wrapper("busy_c_aback");
    CHECK_EQ("busy_c_aback_active", *u8p(ST_LT_TX_ACTIVE), 1U);

    /* State (a): TXPR1==TXACK1==ABACK1==0 -> self-heals & submits queued reply! */
    clear_hcan_regs();
    *u32p(ST_RESP_WORD0) = 0xA0001234U;
    *u32p(ST_RESP_WORD1) = 0x56789ABCU;
    *u8p(ST_RESP_PENDING) = 1U;
    call_main_wrapper("busy_a_heal");
    CHECK_EQ("busy_a_relaunched", *u8p(ST_LT_TX_ACTIVE), 1U);
    CHECK_EQ("busy_a_age0", *u8p(ST_LT_TX_AGE), 0U);
    CHECK_EQ("busy_a_pend0", *u8p(ST_RESP_PENDING), 0U);
    CHECK_EQ("busy_a_txpr", *u16p(HCAN_TXPR1), MB26_MASK);

    /* --- 3. lt_sle1_isr (0x00140800) --- */
    /* 3a. Stock MB28 only (TXACK1=0x1000, no MB26) -> tail-chains untouched! */
    clear_hcan_regs();
    *u16p(HCAN_TXACK1) = MB28_MASK;
    *u8p(ST_LT_TX_ACTIVE) = 1U;
    run_sle1_isr_checked("isr_stock_mb28_only");
    CHECK_EQ("isr_mb28_lt_kept", *u8p(ST_LT_TX_ACTIVE), 1U);
    CHECK_EQ("isr_mb28_no_irr1", *u16p(HCAN_IRR1), 0U);

    /* 3b. Co-completion MB26 + stock MB28 (TXACK1=0x1400) with queued 0x6FE ->
     *     issues W1C write 0x0400 to TXACK1, clears IRR1=0x0100, clears
     *     lt_tx_active/age, calls lt_mb26_submit, AND tail-chains stock 0x127910!
     *     Note: sh-elf-run models HCAN-II W1C registers as flat RAM, so TXACK1
     *     retains the written 0x0400 until the harness applies W1C clear below
     *     and verifies lt_mb26_submit launches the queued 0x6FE immediately. */
    clear_hcan_regs();
    *u16p(HCAN_TXACK1) = MB28_MASK | MB26_MASK;
    *u32p(ST_RESP_WORD0) = 0xA000CAFEU;
    *u32p(ST_RESP_WORD1) = 0xBABE1234U;
    *u8p(ST_RESP_PENDING) = 1U;
    *u8p(ST_LT_TX_ACTIVE) = 1U;
    *u8p(ST_LT_TX_AGE) = 2U;
    run_sle1_isr_checked("isr_co_completion");
    CHECK_EQ("isr_co_txack_w1c", *u16p(HCAN_TXACK1), MB26_MASK);
    CHECK_EQ("isr_co_irr1", *u16p(HCAN_IRR1), 0x0100U);
    CHECK_EQ("isr_co_active0", *u8p(ST_LT_TX_ACTIVE), 0U);
    CHECK_EQ("isr_co_age0", *u8p(ST_LT_TX_AGE), 0U);
    CHECK_EQ("isr_co_pend_kept_by_flat_w1c", *u8p(ST_RESP_PENDING), 1U);
    /* Apply hardware W1C clear of TXACK1[26] -> lt_mb26_submit launches 0x6FE! */
    *u16p(HCAN_TXACK1) = 0U;
    {
        struct lt_call_args a = {0};
        a.entry = LT_MB26_SUBMIT;
        lt_invoke_checked(&a);
        CHECK_EQ("isr_co_sub_regs", a.regs_ok, 1U);
    }
    CHECK_EQ("isr_co_relaunched", *u8p(ST_LT_TX_ACTIVE), 1U);
    CHECK_EQ("isr_co_pend0", *u8p(ST_RESP_PENDING), 0U);
    CHECK_EQ("isr_co_txpr", *u16p(HCAN_TXPR1), MB26_MASK);
    CHECK_EQ("isr_co_data0", *u16p(HCAN_MB26 + 0x8U), 0xA000U);
    CHECK_EQ("isr_co_data1", *u16p(HCAN_MB26 + 0xAU), 0xCAFEU);
    CHECK_EQ("isr_co_data2", *u16p(HCAN_MB26 + 0xCU), 0xBABEU);
    CHECK_EQ("isr_co_data3", *u16p(HCAN_MB26 + 0xEU), 0x1234U);

    /* 3c. MB26 + stock MB28 ABACK1 completion with resp_pending=0 -> exact MB26 W1C! */
    clear_hcan_regs();
    *u16p(HCAN_ABACK1) = MB28_MASK | MB26_MASK;
    *u8p(ST_LT_TX_ACTIVE) = 1U;
    *u8p(ST_LT_TX_AGE) = 3U;
    *u8p(ST_RESP_PENDING) = 0U;
    run_sle1_isr_checked("isr_aback_idle");
    CHECK_EQ("isr_aback_w1c", *u16p(HCAN_ABACK1), MB26_MASK);
    CHECK_EQ("isr_aback_irr1", *u16p(HCAN_IRR1), 0x0100U);
    CHECK_EQ("isr_aback_active0", *u8p(ST_LT_TX_ACTIVE), 0U);
    CHECK_EQ("isr_aback_age0", *u8p(ST_LT_TX_AGE), 0U);

    /* 3d. Simultaneous TXACK1 | ABACK1 (EOF-cancel race) with stock MB28 bits set ->
     *     BOTH registers receive exact MB26_MASK (0x0400) W1C writes without
     *     clearing MB28_MASK! */
    clear_hcan_regs();
    *u16p(HCAN_TXACK1) = MB28_MASK | MB26_MASK;
    *u16p(HCAN_ABACK1) = MB28_MASK | MB26_MASK;
    *u8p(ST_LT_TX_ACTIVE) = 1U;
    *u8p(ST_LT_TX_AGE) = 2U;
    *u8p(ST_RESP_PENDING) = 0U;
    run_sle1_isr_checked("isr_txack_aback_race");
    CHECK_EQ("isr_race_txack_w1c", *u16p(HCAN_TXACK1), MB26_MASK);
    CHECK_EQ("isr_race_aback_w1c", *u16p(HCAN_ABACK1), MB26_MASK);
    CHECK_EQ("isr_race_irr1", *u16p(HCAN_IRR1), 0x0100U);
    CHECK_EQ("isr_race_active0", *u8p(ST_LT_TX_ACTIVE), 0U);
    CHECK_EQ("isr_race_age0", *u8p(ST_LT_TX_AGE), 0U);

    /* --- 4. Direct lt_mb26_submit (0x001408C0) guard coverage --- */
    {
        struct lt_call_args a = {0};
        a.entry = LT_MB26_SUBMIT;

        clear_hcan_regs();
        *u8p(ST_RESP_PENDING) = 1U;
        *u8p(ST_LT_TX_ACTIVE) = 1U;
        lt_invoke_checked(&a);
        CHECK_EQ("sub_guard_active", *u8p(ST_RESP_PENDING), 1U);

        *u8p(ST_LT_TX_ACTIVE) = 0U;
        *u16p(HCAN_TXPR1) = MB26_MASK;
        lt_invoke_checked(&a);
        CHECK_EQ("sub_guard_txpr", *u8p(ST_RESP_PENDING), 1U);

        *u16p(HCAN_TXPR1) = 0U;
        *u16p(HCAN_TXACK1) = MB26_MASK;
        lt_invoke_checked(&a);
        CHECK_EQ("sub_guard_txack", *u8p(ST_RESP_PENDING), 1U);

        *u16p(HCAN_TXACK1) = 0U;
        *u16p(HCAN_ABACK1) = MB26_MASK;
        lt_invoke_checked(&a);
        CHECK_EQ("sub_guard_aback", *u8p(ST_RESP_PENDING), 1U);
        CHECK_EQ("sub_guard_still_idle", *u8p(ST_LT_TX_ACTIVE), 0U);
    }
}

/* ===========================================================================
 * Section D: All 13 protocol opcodes (0x20..0x2C), 16 KiB pool boundaries,
 *            all 6 1ME3B windows, and VQ37VHR MSCF limiters (7, 8, 9, 0xFF)
 * =========================================================================== */

static void test_section_d_protocol(void) {
    uint32_t w0, w1, d32, i;
    uint8_t saved_byte;
    uint16_t saved_cap;

    CHECK_EQ("proto_cold_reset", lt_invoke_startup_site(STOCK_COLD_CALLSITE), 1U);

    /* 1. Top-level guards: bad CRC, bad magic/integrity, bad opcodes, locked. */
    build_frame(OP_HELLO, 0U, 0U, 0U, 0U, 0U, &w0, &w1);
    (void)dispatch_raw("proto_bad_crc", w0, w1 ^ 1U, OP_HELLO, ST_ERR_CRC, 2U);
    CHECK_EQ("proto_err_cnt1", *u8p(ST_ERR_COUNT), 1U);

    saved_byte = *u8p(LT_CFG_ADDR);
    *u8p(LT_CFG_ADDR) = 'X';
    (void)dispatch_cmd("proto_bad_magic", OP_HELLO, 0U, 0U, 0U, 0U, 0U, ST_ERR_UNAVAILABLE);
    *u8p(LT_CFG_ADDR) = saved_byte;

    saved_byte = *u8p(LT_CFG_ADDR + 0x14U);
    *u8p(LT_CFG_ADDR + 0x14U) = 'Z';
    (void)dispatch_cmd("proto_bad_integ", OP_HELLO, 0U, 0U, 0U, 0U, 0U, ST_ERR_UNAVAILABLE);
    *u8p(LT_CFG_ADDR + 0x14U) = saved_byte;

    (void)dispatch_cmd("proto_op_1f", 0x1FU, 0U, 0U, 0U, 0U, 0U, ST_ERR_OPCODE);
    (void)dispatch_cmd("proto_op_2d", 0x2DU, 0U, 0U, 0U, 0U, 0U, ST_ERR_OPCODE);

    (void)dispatch_cmd("proto_locked_rev", OP_REVERT_ALL, 0U, 0U, 0U, 0U, 0U, ST_ERR_LOCKED);
    (void)dispatch_cmd("proto_locked_mp", OP_MAP_PREP, 0U, 0U, 0xA0U, 0xF4U, 1U, ST_ERR_LOCKED);
    (void)dispatch_cmd("proto_locked_ws", OP_WRITE_SMALL, 0U, 0U, 0U, 1U, 0U, ST_ERR_LOCKED);
    (void)dispatch_cmd("proto_locked_sc", OP_SCALAR_SET, 3U, 0U, 1U, 0U, 0U, ST_ERR_LOCKED);

    /* 2. LT_HELLO pages 0..2 + negatives (while locked!). */
    d32 = dispatch_cmd("hello_p0", OP_HELLO, 0U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("hello_p0_val", d32, 0x01400080U); /* ver=1, pool=0x4000, locked=0x80 */
    d32 = dispatch_cmd("hello_p1", OP_HELLO, 1U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("hello_p1_fp", d32, 0x314D4533U); /* "1ME3" */
    d32 = dispatch_cmd("hello_p2", OP_HELLO, 2U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("hello_p2_caps", d32, 0x10070007U); /* max_slots=16, scalars=7, cap_flags=7 */
    (void)dispatch_cmd("hello_p3_bad", OP_HELLO, 3U, 0U, 0U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("hello_nz_a1", OP_HELLO, 0U, 1U, 0U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("hello_nz_a4", OP_HELLO, 0U, 0U, 0U, 0U, 1U, ST_ERR_ARG);

    /* 3. LT_UNLOCK: bad mode, bad key, valid unlock. */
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
        CHECK_EQ("unlock_bk_locked", *u8p(ST_UNLOCKED), 0U);

        *u8p(ST_PREP_VALID) = 1U;
        *u8p(ST_STREAM_ACTIVE) = 1U;
        unlock_session("unlock_ok");
        CHECK_EQ("unlock_open", *u8p(ST_UNLOCKED), 1U);
        CHECK_EQ("unlock_clr_prep", *u8p(ST_PREP_VALID), 0U);
        CHECK_EQ("unlock_clr_stream", *u8p(ST_STREAM_ACTIVE), 0U);
    }

    /* 4. LT_MAP_PREP / COMMIT: negatives + 16 KiB boundary + all 6 1ME3B ROM windows! */
    (void)dispatch_cmd("mp_oob_slot", OP_MAP_PREP, 16U, 0x00U, 0xA0U, 0xF4U, 1U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("mp_bad_flags", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0xF4U, 0x08U, ST_ERR_ARG);
    (void)dispatch_cmd("mp_both_axes", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0xF4U, 0x06U, ST_ERR_ARG);
    (void)dispatch_cmd("mp_zero_rom", OP_MAP_PREP, 0U, 0x00U, 0x00U, 0x00U, 1U, ST_ERR_ARG);

    (void)dispatch_cmd("mc_no_prep", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 16U, ST_ERR_SLOT_STATE);
    (void)dispatch_cmd("mp_ws", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0xF4U, 1U, ST_OK);
    (void)dispatch_cmd("mc_ws", OP_MAP_COMMIT, 1U, 0U, 0U, 0U, 16U, ST_ERR_SLOT_STATE);
    CHECK_EQ("mc_ws_clr", *u8p(ST_PREP_VALID), 0U);

    (void)dispatch_cmd("mp_l0", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0xF4U, 1U, ST_OK);
    (void)dispatch_cmd("mc_l0", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 0U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("mp_l1025", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0xF4U, 1U, ST_OK);
    (void)dispatch_cmd("mc_l1025", OP_MAP_COMMIT, 0U, 0U, 0U, 0x04U, 0x01U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("mp_unal", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0xF4U, 1U, ST_OK);
    (void)dispatch_cmd("mc_unal", OP_MAP_COMMIT, 0U, 0U, 2U, 0U, 16U, ST_ERR_ARG);

    /* Exact 16 KiB pool boundary: 0x3C04 + 1024 > 0x4000 -> ERR_BOUNDS; 0x3C00 + 1024 == 0x4000 -> OK! */
    (void)dispatch_cmd("mp_16k_oob", OP_MAP_PREP, 15U, 0x00U, 0xF7U, 0x00U, FLAG_COPY_FLASH, ST_OK);
    (void)dispatch_cmd("mc_16k_oob", OP_MAP_COMMIT, 15U, 0x3CU, 0x04U, 0x04U, 0x00U, ST_ERR_BOUNDS);
    map_slot_flash("mc_16k_exact", 15U, TBL_U16_F700, FLAG_COPY_FLASH, 0x3C00U, 1024U);
    CHECK_EQ("mc_16k_last_byte", *u8p(LT_POOL + 0x3FFFU), *u8p(TBL_U16_F700 + 1023U));
    (void)dispatch_cmd("unmap_16k_top", OP_UNMAP, 15U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("unmap_16k_scan0", *u8p(ST_SCAN_LIMIT), 0U);

    /* Axis length negatives: u8 len=1, u16 len=2, u16 len=5. */
    (void)dispatch_cmd("mp_u8_l1", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0xF4U, FLAG_AXIS_U8_MONO, ST_OK);
    (void)dispatch_cmd("mc_u8_l1", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 1U, ST_ERR_ARG);
    (void)dispatch_cmd("mp_u16_l2", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0xF4U, FLAG_AXIS_U16_MONO, ST_OK);
    (void)dispatch_cmd("mc_u16_l2", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 2U, ST_ERR_ARG);
    (void)dispatch_cmd("mp_u16_l5", OP_MAP_PREP, 0U, 0x00U, 0xA0U, 0xF4U, FLAG_AXIS_U16_MONO, ST_OK);
    (void)dispatch_cmd("mc_u16_l5", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 5U, ST_ERR_ARG);

    /* Out-of-window & gap rejections across 1ME3B windows. */
    (void)dispatch_cmd("mp_win_lo", OP_MAP_PREP, 0U, 0x00U, 0x81U, 0xFCU, 1U, ST_OK);
    (void)dispatch_cmd("mc_win_lo", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 4U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("mp_win_x0", OP_MAP_PREP, 0U, 0x01U, 0xFFU, 0xF8U, 1U, ST_OK);
    (void)dispatch_cmd("mc_win_x0", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 16U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("mp_win_gap", OP_MAP_PREP, 0U, 0x13U, 0xB4U, 0x80U, 1U, ST_OK);
    (void)dispatch_cmd("mc_win_gap", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 4U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("mp_win_hi", OP_MAP_PREP, 0U, 0x13U, 0xE5U, 0x80U, 1U, ST_OK);
    (void)dispatch_cmd("mc_win_hi", OP_MAP_COMMIT, 0U, 0U, 0U, 0U, 4U, ST_ERR_BOUNDS);

    /* Positive mapping across ALL 6 1ME3B windows + stream_active clear on PREP & COMMIT! */
    (void)dispatch_cmd("mp_set_st", OP_STREAM_SET, 0x01U, 0x00U, 0U, 4U, 0U, ST_OK);
    CHECK_EQ("mp_st_on", *u8p(ST_STREAM_ACTIVE), 1U);
    (void)dispatch_cmd("win0_prep", OP_MAP_PREP, 0U, 0x00U, 0xA8U, 0x00U, FLAG_COPY_FLASH, ST_OK);
    CHECK_EQ("mp_st_off", *u8p(ST_STREAM_ACTIVE), 0U);
    (void)dispatch_cmd("mc_set_st", OP_STREAM_SET, 0x01U, 0x00U, 0U, 4U, 0U, ST_OK);
    (void)dispatch_cmd("win0_comm", OP_MAP_COMMIT, 0U, 0x00U, 0x00U, 0x00U, 16U, ST_OK);
    CHECK_EQ("mc_st_off", *u8p(ST_STREAM_ACTIVE), 0U);
    map_slot_flash("win1_tail",    1U, 0x0013B400U, FLAG_COPY_FLASH, 0x010U, 6U);  /* 32-bit + 2B tail */
    map_slot_flash("win2_unalign", 2U, 0x0013B501U, FLAG_COPY_FLASH, 0x018U, 5U);  /* byte-only unaligned */
    map_slot_flash("win3_dfco",    3U, 0x0013CF80U, FLAG_COPY_FLASH, 0x020U, 16U);
    map_slot_flash("win4_idle",    4U, 0x0013D080U, FLAG_COPY_FLASH, 0x030U, 8U);
    map_slot_flash("win5_igns",    5U, 0x0013E180U, FLAG_COPY_FLASH, 0x038U, 8U);
    for (i = 0U; i < 16U; ++i) CHECK_EQ("win0_b", *u8p(LT_POOL + i), *u8p(TBL_U8_MISS + i));
    for (i = 0U; i < 6U; ++i) CHECK_EQ("win1_b", *u8p(LT_POOL + 0x010U + i), *u8p(0x0013B400U + i));
    for (i = 0U; i < 5U; ++i) CHECK_EQ("win2_b", *u8p(LT_POOL + 0x018U + i), *u8p(0x0013B501U + i));
    for (i = 0U; i < 8U; ++i) CHECK_EQ("win5_b", *u8p(LT_POOL + 0x038U + i), *u8p(0x0013E180U + i));

    /* Busy slot, duplicate rom_addr, overlapping active pool span. */
    (void)dispatch_cmd("mp_busy", OP_MAP_PREP, 0U, 0x00U, 0xA8U, 0x80U, 1U, ST_ERR_SLOT_STATE);
    (void)dispatch_cmd("mp_dup", OP_MAP_PREP, 6U, 0x00U, 0xA8U, 0x00U, 1U, ST_ERR_SLOT_STATE);
    (void)dispatch_cmd("mp_ov", OP_MAP_PREP, 6U, 0x00U, 0xA8U, 0x80U, 1U, ST_OK);
    (void)dispatch_cmd("mc_ov", OP_MAP_COMMIT, 6U, 0U, 0x0CU, 0U, 8U, ST_ERR_BOUNDS);

    /* copy_flash == 0 with unsigned monotonicity across 0x7F/0x80 and 0x7FFF/0x8000! */
    *u8p(LT_POOL + 0x040U) = 0x7FU; *u8p(LT_POOL + 0x041U) = 0x80U;
    *u8p(LT_POOL + 0x042U) = 0x7FU; *u8p(LT_POOL + 0x043U) = 0x90U;
    (void)dispatch_cmd("mp_u8_badm", OP_MAP_PREP, 6U, 0x00U, 0xA9U, 0x00U, FLAG_AXIS_U8_MONO, ST_OK);
    (void)dispatch_cmd("mc_u8_badm", OP_MAP_COMMIT, 6U, 0U, 0x40U, 0U, 4U, ST_ERR_ARG);
    *u8p(LT_POOL + 0x040U) = 0x00U; *u8p(LT_POOL + 0x041U) = 0x7FU;
    *u8p(LT_POOL + 0x042U) = 0x80U; *u8p(LT_POOL + 0x043U) = 0x80U;
    *u8p(LT_POOL + 0x044U) = 0xFFU; /* 5-byte odd-length u8 axis! */
    map_slot_flash("mc_u8_goodm", 6U, 0x0000A900U, FLAG_AXIS_U8_MONO, 0x040U, 5U);

    *u16p(LT_POOL + 0x050U) = 0x7FFFU; *u16p(LT_POOL + 0x052U) = 0x8000U;
    *u16p(LT_POOL + 0x054U) = 0x7FFFU; *u16p(LT_POOL + 0x056U) = 0x9000U;
    (void)dispatch_cmd("mp_u16_badm", OP_MAP_PREP, 7U, 0x00U, 0xA9U, 0x20U, FLAG_AXIS_U16_MONO, ST_OK);
    (void)dispatch_cmd("mc_u16_badm", OP_MAP_COMMIT, 7U, 0U, 0x50U, 0U, 8U, ST_ERR_ARG);
    *u16p(LT_POOL + 0x050U) = 0x0000U; *u16p(LT_POOL + 0x052U) = 0x7FFFU;
    *u16p(LT_POOL + 0x054U) = 0x8000U; *u16p(LT_POOL + 0x056U) = 0xFFFFU;
    map_slot_flash("mc_u16_goodm", 7U, 0x0000A920U, FLAG_AXIS_U16_MONO, 0x050U, 8U);

    /* 5. LT_UNLOCK(mode=1) LOCK_KEEP_RAM preserves active slots while locking! */
    {
        uint32_t k = session_key();
        (void)dispatch_cmd("lock_keep_ram", OP_UNLOCK,
                           (uint8_t)(k >> 24), (uint8_t)(k >> 16),
                           (uint8_t)(k >> 8), (uint8_t)k, 1U, ST_OK);
        CHECK_EQ("lkr_locked", *u8p(ST_UNLOCKED), 0U);
        CHECK_EQ("lkr_active_kept", *u8p(ST_ACTIVE_COUNT), 8U);
        CHECK_EQ("lkr_scan_kept", *u8p(ST_SCAN_LIMIT), 8U);
        (void)dispatch_cmd("lkr_reject_ws", OP_WRITE_SMALL, 0U, 0U, 0U, 1U, 0U, ST_ERR_LOCKED);
        unlock_session("lkr_reunlock");
    }

    /* 6. LT_UNMAP: negatives, hole, scan_limit shrink, gen preserved! */
    (void)dispatch_cmd("unmap_nz", OP_UNMAP, 0U, 1U, 0U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("unmap_oob", OP_UNMAP, 16U, 0U, 0U, 0U, 0U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("unmap_inact", OP_UNMAP, 10U, 0U, 0U, 0U, 0U, ST_ERR_SLOT_STATE);
    (void)dispatch_cmd("unmap_set_st", OP_STREAM_SET, 0x01U, 0x00U, 0U, 4U, 0U, ST_OK);
    (void)dispatch_cmd("unmap_hole", OP_UNMAP, 1U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("unmap_clr_st", *u8p(ST_STREAM_ACTIVE), 0U);
    CHECK_EQ("unmap_hole_scan", *u8p(ST_SCAN_LIMIT), 8U);
    CHECK_EQ("unmap_hole_gen", *u8p(LT_REDIRECT_META + 1U * 4U + 3U), 1U);
    map_slot_flash("remap_slot1", 1U, 0x0013B400U, FLAG_COPY_FLASH, 0x010U, 6U);
    CHECK_EQ("remap_slot1_gen2", *u8p(LT_REDIRECT_META + 1U * 4U + 3U), 2U);
    (void)dispatch_cmd("unmap_top7", OP_UNMAP, 7U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("unmap_top7_scan", *u8p(ST_SCAN_LIMIT), 7U);

    /* 7. LT_WRITE_SMALL: 1B/2B, 16 KiB boundaries (0x0000, 0x3FFE w2=1, 0x3FFF w2=0/1, 0x4000), axis overlap! */
    (void)dispatch_cmd("ws_prep_st", OP_STREAM_SET, 0x01U, 0x00U, 0U, 16U, 1U, ST_OK);
    d32 = dispatch_cmd("ws_1b_0", OP_WRITE_SMALL, 0x00U, 0x00U, 0x37U, 0x5AU, 0x00U, ST_OK);
    CHECK_EQ("ws_1b_seq", d32, 0x37000000U);
    CHECK_EQ("ws_1b_ram", *u8p(LT_POOL), 0x5AU);
    CHECK_EQ("ws_clr_st", *u8p(ST_STREAM_ACTIVE), 0U);
    (void)dispatch_cmd("ws_1b_nz_v1", OP_WRITE_SMALL, 0x00U, 0x00U, 1U, 0x5AU, 0x01U, ST_ERR_ARG);
    d32 = dispatch_cmd("ws_2b_ok", OP_WRITE_SMALL, 0x00U, 0x05U, 0x42U, 0xBEU, 0xEFU, ST_OK);
    CHECK_EQ("ws_2b_seq", d32, 0x42000000U);
    CHECK_EQ("ws_2b_ram", *u16p(LT_POOL + 2U), 0xBEEFU);
    (void)dispatch_cmd("ws_2b_odd", OP_WRITE_SMALL, 0x00U, 0x07U, 2U, 0x12U, 0x34U, ST_ERR_ARG);
    /* 16 KiB pool upper boundaries:
     *   0x3FFE w2=1 -> hdr = (0x3FFE << 1) | 1 = 0x7FFD -> OK
     *   0x3FFF w2=0 -> hdr = (0x3FFF << 1) | 0 = 0x7FFE -> OK
     *   0x3FFF w2=1 -> hdr = (0x3FFF << 1) | 1 = 0x7FFF -> ERR_ARG (odd alignment!)
     *   0x4000 w2=0 -> hdr = (0x4000 << 1) | 0 = 0x8000 -> ERR_BOUNDS */
    (void)dispatch_cmd("ws_3ffe_w2", OP_WRITE_SMALL, 0x7FU, 0xFDU, 0x11U, 0x12U, 0x34U, ST_OK);
    CHECK_EQ("ws_3ffe_val", *u16p(LT_POOL + 0x3FFEU), 0x1234U);
    (void)dispatch_cmd("ws_3fff_w1", OP_WRITE_SMALL, 0x7FU, 0xFEU, 0x12U, 0x99U, 0x00U, ST_OK);
    CHECK_EQ("ws_3fff_val", *u8p(LT_POOL + 0x3FFFU), 0x99U);
    (void)dispatch_cmd("ws_3fff_w2_arg", OP_WRITE_SMALL, 0x7FU, 0xFFU, 0x13U, 0x12U, 0x34U, ST_ERR_ARG);
    (void)dispatch_cmd("ws_4000_oob", OP_WRITE_SMALL, 0x80U, 0x00U, 0x14U, 0x11U, 0x00U, ST_ERR_BOUNDS);
    /* Axis overlap on slot 6 ([0x40, 0x45)): */
    (void)dispatch_cmd("ws_axis_in", OP_WRITE_SMALL, 0x00U, 0x84U, 4U, 0x80U, 0x00U, ST_ERR_ARG);
    (void)dispatch_cmd("ws_axis_odd_end", OP_WRITE_SMALL, 0x00U, 0x89U, 5U, 0x80U, 0x90U, ST_ERR_ARG);
    (void)dispatch_cmd("ws_axis_after", OP_WRITE_SMALL, 0x00U, 0x8AU, 6U, 0x77U, 0x00U, ST_OK);

    /* 8. LT_STREAM_SET / DATA / COMMIT: all 3 commit modes + 1024B seq wrap + all negatives! */
    (void)dispatch_cmd("sd_no_st", OP_STREAM_DATA, 0U, 1U, 2U, 3U, 4U, ST_ERR_SLOT_STATE);
    (void)dispatch_cmd("sc_no_st", OP_STREAM_COMMIT, 0U, 0U, 0xFFU, 0U, 0U, ST_ERR_SLOT_STATE);
    (void)dispatch_cmd("ss_bad_m", OP_STREAM_SET, 0U, 0U, 0U, 4U, 2U, ST_ERR_ARG);
    (void)dispatch_cmd("ss_m0_l0", OP_STREAM_SET, 0U, 0U, 0U, 0U, 0U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("ss_m0_l65", OP_STREAM_SET, 0U, 0U, 0U, 65U, 0U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("ss_m0_oob", OP_STREAM_SET, 0x3FU, 0xF8U, 0U, 16U, 0U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("ss_m1_l0", OP_STREAM_SET, 0x01U, 0x00U, 0U, 0U, 1U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("ss_m1_l1025", OP_STREAM_SET, 0x01U, 0x00U, 0x04U, 0x01U, 1U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("ss_m1_unal", OP_STREAM_SET, 0x01U, 0x02U, 0U, 16U, 1U, ST_ERR_ARG);
    (void)dispatch_cmd("ss_m1_oob", OP_STREAM_SET, 0x3FU, 0xF8U, 0U, 16U, 1U, ST_ERR_BOUNDS);
    (void)dispatch_cmd("ss_m1_ov", OP_STREAM_SET, 0x00U, 0x00U, 0U, 16U, 1U, ST_ERR_BOUNDS);

    /* Mode 0 staging (5B) + negatives + positive slot=0xFF. */
    {
        static const uint8_t pay5[5] = {0x11U, 0x22U, 0x33U, 0x44U, 0x55U};
        uint16_t scrc = crc16_ccitt(pay5, 5U);

        (void)dispatch_cmd("ss_m0_5b", OP_STREAM_SET, 0x00U, 0x80U, 0U, 5U, 0U, ST_OK);
        d32 = dispatch_cmd("hello_st_bit", OP_HELLO, 0U, 0U, 0U, 0U, 0U, ST_OK);
        CHECK_EQ("hello_has_st", d32 & 0x40U, 0x40U);
        (void)dispatch_cmd("sd_bad_seq", OP_STREAM_DATA, 1U, 0x11U, 0x22U, 0x33U, 0x44U, ST_ERR_SEQ);
        CHECK_EQ("sd_c0", dispatch_cmd("sd_c0_cmd", OP_STREAM_DATA, 0U, 0x11U, 0x22U, 0x33U, 0x44U, ST_OK), 0U);
        (void)dispatch_cmd("sd_nz_tail", OP_STREAM_DATA, 1U, 0x55U, 0x00U, 0x00U, 0x01U, ST_ERR_ARG);
        CHECK_EQ("sd_c1", dispatch_cmd("sd_c1_cmd", OP_STREAM_DATA, 1U, 0x55U, 0U, 0U, 0U, ST_OK), 0x01000000U);
        (void)dispatch_cmd("sd_extra", OP_STREAM_DATA, 2U, 0U, 0U, 0U, 0U, ST_ERR_BOUNDS);
        (void)dispatch_cmd("sc_nz_pad", OP_STREAM_COMMIT, (uint8_t)(scrc >> 8), (uint8_t)scrc, 0xFFU, 0U, 1U, ST_ERR_ARG);

        (void)dispatch_cmd("ss_inc", OP_STREAM_SET, 0x00U, 0x80U, 0U, 5U, 0U, ST_OK);
        (void)dispatch_cmd("sc_inc", OP_STREAM_COMMIT, (uint8_t)(scrc >> 8), (uint8_t)scrc, 0xFFU, 0U, 0U, ST_ERR_BOUNDS);

        (void)dispatch_cmd("ss_bc", OP_STREAM_SET, 0x00U, 0x80U, 0U, 5U, 0U, ST_OK);
        (void)dispatch_cmd("sd_bc0", OP_STREAM_DATA, 0U, 0x11U, 0x22U, 0x33U, 0x44U, ST_OK);
        (void)dispatch_cmd("sd_bc1", OP_STREAM_DATA, 1U, 0x55U, 0U, 0U, 0U, ST_OK);
        (void)dispatch_cmd("sc_bc", OP_STREAM_COMMIT, (uint8_t)((scrc ^ 1U) >> 8), (uint8_t)(scrc ^ 1U), 0xFFU, 0U, 0U, ST_ERR_STREAM_CRC);

        (void)dispatch_cmd("ss_bcm", OP_STREAM_SET, 0x00U, 0x80U, 0U, 5U, 0U, ST_OK);
        (void)dispatch_cmd("sd_bm0", OP_STREAM_DATA, 0U, 0x11U, 0x22U, 0x33U, 0x44U, ST_OK);
        (void)dispatch_cmd("sd_bm1", OP_STREAM_DATA, 1U, 0x55U, 0U, 0U, 0U, ST_OK);
        (void)dispatch_cmd("sc_bcm", OP_STREAM_COMMIT, (uint8_t)(scrc >> 8), (uint8_t)scrc, 0xFFU, 3U, 0U, ST_ERR_ARG);

        (void)dispatch_cmd("ss_m0_ok", OP_STREAM_SET, 0x00U, 0x80U, 0U, 5U, 0U, ST_OK);
        (void)dispatch_cmd("sd_ok0", OP_STREAM_DATA, 0U, 0x11U, 0x22U, 0x33U, 0x44U, ST_OK);
        (void)dispatch_cmd("sd_ok1", OP_STREAM_DATA, 1U, 0x55U, 0U, 0U, 0U, ST_OK);
        (void)dispatch_cmd("sc_m0_ok", OP_STREAM_COMMIT, (uint8_t)(scrc >> 8), (uint8_t)scrc, 0xFFU, 0U, 0U, ST_OK);
        for (i = 0U; i < 5U; ++i) CHECK_EQ("sc_m0_b", *u8p(LT_POOL + 0x80U + i), pay5[i]);
    }

    /* commit_mode=0 on active slots (table sub-patch, u8 axis, u16 axis, negatives). */
    {
        static const uint8_t b4[4] = {0xAAU, 0xBBU, 0xCCU, 0xDDU};
        uint16_t c4 = crc16_ccitt(b4, 4U);
        (void)dispatch_cmd("ss_ovff", OP_STREAM_SET, 0U, 0U, 0U, 4U, 0U, ST_OK);
        (void)dispatch_cmd("sd_ovff", OP_STREAM_DATA, 0U, b4[0], b4[1], b4[2], b4[3], ST_OK);
        (void)dispatch_cmd("sc_ovff", OP_STREAM_COMMIT, (uint8_t)(c4 >> 8), (uint8_t)c4, 0xFFU, 0U, 0U, ST_ERR_BOUNDS);

        (void)dispatch_cmd("ss_s16", OP_STREAM_SET, 0U, 0U, 0U, 4U, 0U, ST_OK);
        (void)dispatch_cmd("sd_s16", OP_STREAM_DATA, 0U, b4[0], b4[1], b4[2], b4[3], ST_OK);
        (void)dispatch_cmd("sc_s16", OP_STREAM_COMMIT, (uint8_t)(c4 >> 8), (uint8_t)c4, 16U, 0U, 0U, ST_ERR_BOUNDS);

        (void)dispatch_cmd("ss_sin", OP_STREAM_SET, 0U, 0U, 0U, 4U, 0U, ST_OK);
        (void)dispatch_cmd("sd_sin", OP_STREAM_DATA, 0U, b4[0], b4[1], b4[2], b4[3], ST_OK);
        (void)dispatch_cmd("sc_sin", OP_STREAM_COMMIT, (uint8_t)(c4 >> 8), (uint8_t)c4, 10U, 0U, 0U, ST_ERR_SLOT_STATE);

        (void)dispatch_cmd("ss_xslot", OP_STREAM_SET, 0U, 0x0EU, 0U, 4U, 0U, ST_OK);
        (void)dispatch_cmd("sd_xslot", OP_STREAM_DATA, 0U, b4[0], b4[1], b4[2], b4[3], ST_OK);
        (void)dispatch_cmd("sc_xslot", OP_STREAM_COMMIT, (uint8_t)(c4 >> 8), (uint8_t)c4, 0U, 0U, 0U, ST_ERR_BOUNDS);

        (void)dispatch_cmd("ss_sub0", OP_STREAM_SET, 0U, 4U, 0U, 4U, 0U, ST_OK);
        (void)dispatch_cmd("sd_sub0", OP_STREAM_DATA, 0U, b4[0], b4[1], b4[2], b4[3], ST_OK);
        (void)dispatch_cmd("sc_sub0", OP_STREAM_COMMIT, (uint8_t)(c4 >> 8), (uint8_t)c4, 0U, 0U, 0U, ST_OK);
        CHECK_EQ("sc_sub0_v", *u32p(LT_POOL + 4U), 0xAABBCCDDU);

        /* Axis slot 6 ([0x40, 0x45), u8 mono): partial, bad-mono, good-mono. */
        {
            static const uint8_t pa[4] = {10U, 20U, 30U, 40U};
            static const uint8_t bad5[5] = {10U, 30U, 20U, 40U, 50U};
            static const uint8_t ok5[5] = {10U, 20U, 30U, 40U, 50U};
            uint16_t cpa = crc16_ccitt(pa, 4U);
            uint16_t cb5 = crc16_ccitt(bad5, 5U);
            uint16_t cok5 = crc16_ccitt(ok5, 5U);
            (void)dispatch_cmd("ss_pa", OP_STREAM_SET, 0U, 0x40U, 0U, 4U, 0U, ST_OK);
            (void)dispatch_cmd("sd_pa", OP_STREAM_DATA, 0U, 10U, 20U, 30U, 40U, ST_OK);
            (void)dispatch_cmd("sc_pa", OP_STREAM_COMMIT, (uint8_t)(cpa >> 8), (uint8_t)cpa, 6U, 0U, 0U, ST_ERR_ARG);

            (void)dispatch_cmd("ss_ba", OP_STREAM_SET, 0U, 0x40U, 0U, 5U, 0U, ST_OK);
            (void)dispatch_cmd("sd_ba0", OP_STREAM_DATA, 0U, 10U, 30U, 20U, 40U, ST_OK);
            (void)dispatch_cmd("sd_ba1", OP_STREAM_DATA, 1U, 50U, 0U, 0U, 0U, ST_OK);
            (void)dispatch_cmd("sc_ba", OP_STREAM_COMMIT, (uint8_t)(cb5 >> 8), (uint8_t)cb5, 6U, 0U, 0U, ST_ERR_ARG);

            (void)dispatch_cmd("ss_ga", OP_STREAM_SET, 0U, 0x40U, 0U, 5U, 0U, ST_OK);
            (void)dispatch_cmd("sd_ga0", OP_STREAM_DATA, 0U, 10U, 20U, 30U, 40U, ST_OK);
            (void)dispatch_cmd("sd_ga1", OP_STREAM_DATA, 1U, 50U, 0U, 0U, 0U, ST_OK);
            (void)dispatch_cmd("sc_ga", OP_STREAM_COMMIT, (uint8_t)(cok5 >> 8), (uint8_t)cok5, 6U, 0U, 0U, ST_OK);
            CHECK_EQ("sc_ga_v", *u8p(LT_POOL + 0x44U), 50U);
        }

        /* Remap slot 7 as u16 mono ([0x50, 0x58), gen 1->2) for u16 stream-commit tests! */
        *u16p(LT_POOL + 0x50U) = 0x0100U; *u16p(LT_POOL + 0x52U) = 0x0200U;
        *u16p(LT_POOL + 0x54U) = 0x0300U; *u16p(LT_POOL + 0x56U) = 0x0400U;
        map_slot_flash("remap_u16_s7", 7U, 0x0000A920U, FLAG_AXIS_U16_MONO, 0x050U, 8U);
        CHECK_EQ("u16_s7_gen2", *u8p(LT_REDIRECT_META + 7U * 4U + 3U), 2U);
        {
            static const uint8_t u16_p6[6] = {0x02U, 0x00U, 0x03U, 0x00U, 0x04U, 0x00U};
            static const uint8_t u16_bad[8] = {0x7FU, 0xFFU, 0x80U, 0x00U, 0x7FU, 0xFFU, 0x90U, 0x00U};
            static const uint8_t u16_ok[8] = {0x00U, 0x00U, 0x7FU, 0xFFU, 0x80U, 0x00U, 0xFFU, 0xFFU};
            uint16_t c_p6 = crc16_ccitt(u16_p6, 6U);
            uint16_t c_bad = crc16_ccitt(u16_bad, 8U);
            uint16_t c_ok = crc16_ccitt(u16_ok, 8U);

            (void)dispatch_cmd("ss_u16_lt", OP_STREAM_SET, 0U, 0x4EU, 0U, 8U, 0U, ST_OK);
            (void)dispatch_cmd("sd_u16_lt0", OP_STREAM_DATA, 0U, u16_ok[0], u16_ok[1], u16_ok[2], u16_ok[3], ST_OK);
            (void)dispatch_cmd("sd_u16_lt1", OP_STREAM_DATA, 1U, u16_ok[4], u16_ok[5], u16_ok[6], u16_ok[7], ST_OK);
            (void)dispatch_cmd("sc_u16_lt", OP_STREAM_COMMIT, (uint8_t)(c_ok >> 8), (uint8_t)c_ok, 7U, 0U, 0U, ST_ERR_BOUNDS);

            (void)dispatch_cmd("ss_u16_gt", OP_STREAM_SET, 0U, 0x52U, 0U, 6U, 0U, ST_OK);
            (void)dispatch_cmd("sd_u16_gt0", OP_STREAM_DATA, 0U, u16_p6[0], u16_p6[1], u16_p6[2], u16_p6[3], ST_OK);
            (void)dispatch_cmd("sd_u16_gt1", OP_STREAM_DATA, 1U, u16_p6[4], u16_p6[5], 0U, 0U, ST_OK);
            (void)dispatch_cmd("sc_u16_gt", OP_STREAM_COMMIT, (uint8_t)(c_p6 >> 8), (uint8_t)c_p6, 7U, 0U, 0U, ST_ERR_ARG);

            (void)dispatch_cmd("ss_u16_dec", OP_STREAM_SET, 0U, 0x50U, 0U, 8U, 0U, ST_OK);
            (void)dispatch_cmd("sd_u16_dec0", OP_STREAM_DATA, 0U, u16_bad[0], u16_bad[1], u16_bad[2], u16_bad[3], ST_OK);
            (void)dispatch_cmd("sd_u16_dec1", OP_STREAM_DATA, 1U, u16_bad[4], u16_bad[5], u16_bad[6], u16_bad[7], ST_OK);
            (void)dispatch_cmd("sc_u16_dec", OP_STREAM_COMMIT, (uint8_t)(c_bad >> 8), (uint8_t)c_bad, 7U, 0U, 0U, ST_ERR_ARG);

            (void)dispatch_cmd("ss_u16_ok", OP_STREAM_SET, 0U, 0x50U, 0U, 8U, 0U, ST_OK);
            (void)dispatch_cmd("sd_u16_ok0", OP_STREAM_DATA, 0U, u16_ok[0], u16_ok[1], u16_ok[2], u16_ok[3], ST_OK);
            (void)dispatch_cmd("sd_u16_ok1", OP_STREAM_DATA, 1U, u16_ok[4], u16_ok[5], u16_ok[6], u16_ok[7], ST_OK);
            (void)dispatch_cmd("sc_u16_ok", OP_STREAM_COMMIT, (uint8_t)(c_ok >> 8), (uint8_t)c_ok, 7U, 0U, 0U, ST_OK);
            CHECK_EQ("sc_u16_ok_v", *u16p(LT_POOL + 0x54U), 0x8000U);
        }

        /* Mode mismatch: stream_mode=0 with commit_mode=1 / 2 -> ERR_ARG. */
        (void)dispatch_cmd("ss_mm1", OP_STREAM_SET, 0U, 0x80U, 0U, 4U, 0U, ST_OK);
        (void)dispatch_cmd("sd_mm1", OP_STREAM_DATA, 0U, b4[0], b4[1], b4[2], b4[3], ST_OK);
        (void)dispatch_cmd("sc_mm1", OP_STREAM_COMMIT, (uint8_t)(c4 >> 8), (uint8_t)c4, 0U, 1U, 0U, ST_ERR_ARG);
        (void)dispatch_cmd("ss_mm2", OP_STREAM_SET, 0U, 0x80U, 0U, 4U, 0U, ST_OK);
        (void)dispatch_cmd("sd_mm2", OP_STREAM_DATA, 0U, b4[0], b4[1], b4[2], b4[3], ST_OK);
        (void)dispatch_cmd("sc_mm2", OP_STREAM_COMMIT, (uint8_t)(c4 >> 8), (uint8_t)c4, 0xFFU, 2U, 0U, ST_ERR_ARG);
    }

    /* Mode 1 -> 1024B stream seq wrap, commit_mode=2 (verify-only), commit_mode=1 (ping-pong)! */
    {
        uint16_t crc16 = 0xFFFFU;
        uint8_t chunk[4];
        (void)dispatch_cmd("ss_1024", OP_STREAM_SET, 0x3CU, 0x00U, 0x04U, 0x00U, 1U, ST_OK); /* top 1 KiB of 16 KiB pool! */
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
        CHECK_EQ("sd_1024_wrap", *u8p(ST_STREAM_SEQ), 0U);
        (void)dispatch_cmd("sc_m2_bads", OP_STREAM_COMMIT, (uint8_t)(crc16 >> 8), (uint8_t)crc16, 0U, 2U, 0U, ST_ERR_ARG);

        /* Positive commit_mode=2 (verify-only). */
        {
            static const uint8_t v8[8] = {1U, 2U, 3U, 4U, 5U, 6U, 7U, 8U};
            uint16_t cv8 = crc16_ccitt(v8, 8U);
            (void)dispatch_cmd("ss_m2_ok", OP_STREAM_SET, 0x01U, 0x00U, 0U, 8U, 1U, ST_OK);
            (void)dispatch_cmd("sd_m2_0", OP_STREAM_DATA, 0U, 1U, 2U, 3U, 4U, ST_OK);
            (void)dispatch_cmd("sd_m2_1", OP_STREAM_DATA, 1U, 5U, 6U, 7U, 8U, ST_OK);
            (void)dispatch_cmd("sc_m2_ok", OP_STREAM_COMMIT, (uint8_t)(cv8 >> 8), (uint8_t)cv8, 0xFFU, 2U, 0U, ST_OK);
        }

        /* commit_mode=1 negatives + mode 1 with commit_mode=0. */
        {
            static const uint8_t p4[4] = {1U, 2U, 3U, 4U};
            uint16_t cp4 = crc16_ccitt(p4, 4U);
            (void)dispatch_cmd("ss_m1_c0", OP_STREAM_SET, 0x01U, 0x00U, 0U, 4U, 1U, ST_OK);
            (void)dispatch_cmd("sd_m1_c0", OP_STREAM_DATA, 0U, 1U, 2U, 3U, 4U, ST_OK);
            (void)dispatch_cmd("sc_m1_c0", OP_STREAM_COMMIT, (uint8_t)(cp4 >> 8), (uint8_t)cp4, 0xFFU, 0U, 0U, ST_ERR_ARG);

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

        /* Ping-pong positive on table slot 0 (16B), u8 axis slot 6 (5B), u16 axis slot 7 (8B)! */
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
            CHECK_EQ("pp0_ram", *u32p(LT_REDIRECT_TABLE + 4U), LT_POOL + 0x120U);
            CHECK_EQ("pp0_gen", *u8p(LT_REDIRECT_META + 3U), 2U);
        }
        {
            static const uint8_t bpp[5] = {50U, 40U, 60U, 70U, 80U};
            static const uint8_t gpp[5] = {15U, 25U, 35U, 45U, 55U};
            uint16_t cbpp = crc16_ccitt(bpp, 5U);
            uint16_t cgpp = crc16_ccitt(gpp, 5U);
            (void)dispatch_cmd("ss_pp6b", OP_STREAM_SET, 0x01U, 0x40U, 0U, 5U, 1U, ST_OK);
            (void)dispatch_cmd("sd_pp6b0", OP_STREAM_DATA, 0U, bpp[0], bpp[1], bpp[2], bpp[3], ST_OK);
            (void)dispatch_cmd("sd_pp6b1", OP_STREAM_DATA, 1U, bpp[4], 0U, 0U, 0U, ST_OK);
            (void)dispatch_cmd("sc_pp6b", OP_STREAM_COMMIT, (uint8_t)(cbpp >> 8), (uint8_t)cbpp, 6U, 1U, 0U, ST_ERR_ARG);

            (void)dispatch_cmd("ss_pp6g", OP_STREAM_SET, 0x01U, 0x40U, 0U, 5U, 1U, ST_OK);
            (void)dispatch_cmd("sd_pp6g0", OP_STREAM_DATA, 0U, gpp[0], gpp[1], gpp[2], gpp[3], ST_OK);
            (void)dispatch_cmd("sd_pp6g1", OP_STREAM_DATA, 1U, gpp[4], 0U, 0U, 0U, ST_OK);
            (void)dispatch_cmd("sc_pp6g", OP_STREAM_COMMIT, (uint8_t)(cgpp >> 8), (uint8_t)cgpp, 6U, 1U, 0U, ST_OK);
            CHECK_EQ("pp6_ram", *u32p(LT_REDIRECT_TABLE + 6U * 8U + 4U), LT_POOL + 0x140U);
            CHECK_EQ("pp6_gen", *u8p(LT_REDIRECT_META + 6U * 4U + 3U), 2U);
        }
        {
            static const uint8_t bpp7[8] = {0x80U, 0x00U, 0x7FU, 0xFFU, 0x90U, 0x00U, 0xA0U, 0x00U};
            static const uint8_t gpp7[8] = {0x00U, 0x10U, 0x7FU, 0xFFU, 0x80U, 0x00U, 0xFFU, 0xFEU};
            uint16_t cbpp7 = crc16_ccitt(bpp7, 8U);
            uint16_t cgpp7 = crc16_ccitt(gpp7, 8U);
            (void)dispatch_cmd("ss_pp7b", OP_STREAM_SET, 0x01U, 0x60U, 0U, 8U, 1U, ST_OK);
            (void)dispatch_cmd("sd_pp7b0", OP_STREAM_DATA, 0U, bpp7[0], bpp7[1], bpp7[2], bpp7[3], ST_OK);
            (void)dispatch_cmd("sd_pp7b1", OP_STREAM_DATA, 1U, bpp7[4], bpp7[5], bpp7[6], bpp7[7], ST_OK);
            (void)dispatch_cmd("sc_pp7b", OP_STREAM_COMMIT, (uint8_t)(cbpp7 >> 8), (uint8_t)cbpp7, 7U, 1U, 0U, ST_ERR_ARG);

            (void)dispatch_cmd("ss_pp7g", OP_STREAM_SET, 0x01U, 0x60U, 0U, 8U, 1U, ST_OK);
            (void)dispatch_cmd("sd_pp7g0", OP_STREAM_DATA, 0U, gpp7[0], gpp7[1], gpp7[2], gpp7[3], ST_OK);
            (void)dispatch_cmd("sd_pp7g1", OP_STREAM_DATA, 1U, gpp7[4], gpp7[5], gpp7[6], gpp7[7], ST_OK);
            (void)dispatch_cmd("sc_pp7g", OP_STREAM_COMMIT, (uint8_t)(cgpp7 >> 8), (uint8_t)cgpp7, 7U, 1U, 0U, ST_OK);
            CHECK_EQ("pp7_ram", *u32p(LT_REDIRECT_TABLE + 7U * 8U + 4U), LT_POOL + 0x160U);
            CHECK_EQ("pp7_gen", *u8p(LT_REDIRECT_META + 7U * 4U + 3U), 3U);
        }
    }

    /* 9. LT_SCALAR_SET (0..9) & LT_SCALAR_REVERT (0..6, 7, 8, 9, 0xFF) + VQ37VHR MSCF! */
    /* Direct scalars 0..6 negatives & positives. */
    (void)dispatch_cmd("sc0_zero", OP_SCALAR_SET, 0U, 0U, 0U, 0U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc1_zero", OP_SCALAR_SET, 1U, 0U, 0U, 0U, 0x00U, ST_ERR_ARG);
    (void)dispatch_cmd("sc2_zero", OP_SCALAR_SET, 2U, 0U, 0U, 0U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc1_nzv1", OP_SCALAR_SET, 1U, 0U, 0x55U, 0x01U, 0x00U, ST_ERR_ARG);
    (void)dispatch_cmd("sc0_w1", OP_SCALAR_SET, 0U, 0U, 0x55U, 0x00U, 0x00U, ST_ERR_ARG);
    (void)dispatch_cmd("sc1_w2", OP_SCALAR_SET, 1U, 0U, 0x00U, 0x55U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc0_sub2", OP_SCALAR_SET, 0U, 2U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc6_odd", OP_SCALAR_SET, 6U, 1U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc6_sub8", OP_SCALAR_SET, 6U, 8U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc10_bad", OP_SCALAR_SET, 10U, 0U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);

    d32 = dispatch_cmd("sc0_ok", OP_SCALAR_SET, 0U, 0U, 0x12U, 0x34U, 0x80U | 11U, ST_OK);
    CHECK_EQ("sc0_seq", d32, 0x0B000000U);
    CHECK_EQ("sc0_ram", *u16p(LT_SCALAR_SHADOW + 0x00U), 0x1234U);
    (void)dispatch_cmd("sc1_ok", OP_SCALAR_SET, 1U, 0U, 0x77U, 0U, 12U, ST_OK);
    CHECK_EQ("sc1_ram", *u8p(LT_SCALAR_SHADOW + 0x02U), 0x77U);
    (void)dispatch_cmd("sc2_ok", OP_SCALAR_SET, 2U, 0U, 0x22U, 0x33U, 0x80U | 13U, ST_OK);
    CHECK_EQ("sc2_ram", *u16p(LT_SCALAR_SHADOW + 0x04U), 0x2233U);
    (void)dispatch_cmd("sc3_zero_ok", OP_SCALAR_SET, 3U, 0U, 0x00U, 0U, 14U, ST_OK);
    (void)dispatch_cmd("sc4_ok", OP_SCALAR_SET, 4U, 0U, 0x99U, 0U, 15U, ST_OK);
    (void)dispatch_cmd("sc5_ok", OP_SCALAR_SET, 5U, 0U, 0x01U, 0x23U, 0x80U | 16U, ST_OK);
    (void)dispatch_cmd("sc6_ok0", OP_SCALAR_SET, 6U, 0U, 0x44U, 0x55U, 0x80U | 17U, ST_OK);
    CHECK_EQ("sc6_ram0", *u16p(LT_SCALAR_SHADOW + 0x0AU), 0x4455U);
    (void)dispatch_cmd("sc6_ok", OP_SCALAR_SET, 6U, 6U, 0x44U, 0x55U, 0x80U | 17U, ST_OK);
    CHECK_EQ("sc6_ram", *u16p(LT_SCALAR_SHADOW + 0x0AU + 6U), 0x4455U);

    /* VQ37VHR MSCF limiters 7 (caps 4B @ 0xFFFF0C10), 8 (throttle 2B @ 0xFFFF0C38, sub_off==0),
     * and 9 (curves 32B @ 0xFFFF0C14, sub_off in {0..30} even)! */
    (void)dispatch_cmd("sc7_w1", OP_SCALAR_SET, 7U, 0U, 0x12U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("sc7_sub4", OP_SCALAR_SET, 7U, 4U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc7_odd", OP_SCALAR_SET, 7U, 1U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc7_ok0", OP_SCALAR_SET, 7U, 0U, 0x03U, 0x10U, 0x80U | 18U, ST_OK);
    (void)dispatch_cmd("sc7_ok2", OP_SCALAR_SET, 7U, 2U, 0x03U, 0x00U, 0x80U | 19U, ST_OK);
    CHECK_EQ("sc7_ram0", *u16p(MS_LIMITER_SHADOW + 0U), 0x0310U);
    CHECK_EQ("sc7_ram2", *u16p(MS_LIMITER_SHADOW + 2U), 0x0300U);

    (void)dispatch_cmd("sc8_w1", OP_SCALAR_SET, 8U, 0U, 0x12U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("sc8_sub2", OP_SCALAR_SET, 8U, 2U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc8_sub8", OP_SCALAR_SET, 8U, 8U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc8_ok0", OP_SCALAR_SET, 8U, 0U, 0x29U, 0x99U, 0x80U | 20U, ST_OK);
    CHECK_EQ("sc8_sh", *u16p(MS_THROTTLE_SHADOW), 0x2999U);

    (void)dispatch_cmd("sc9_w1", OP_SCALAR_SET, 9U, 0U, 0x12U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("sc9_sub32", OP_SCALAR_SET, 9U, 32U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc9_odd", OP_SCALAR_SET, 9U, 1U, 0x12U, 0x34U, 0x80U, ST_ERR_ARG);
    (void)dispatch_cmd("sc9_ok0", OP_SCALAR_SET, 9U, 0U, 0x04U, 0x11U, 0x80U | 21U, ST_OK);
    (void)dispatch_cmd("sc9_ok30", OP_SCALAR_SET, 9U, 30U, 0x04U, 0x22U, 0x80U | 22U, ST_OK);
    CHECK_EQ("sc9_ram0", *u16p(MS_CURVES_SHADOW + 0U), 0x0411U);
    CHECK_EQ("sc9_ram30", *u16p(MS_CURVES_SHADOW + 30U), 0x0422U);

    /* LT_SCALAR_REVERT: negatives, direct 0 & 6, isolated 7/8/9 with slot 2 & >=5 clamp, 0xFF! */
    (void)dispatch_cmd("screv_nz", OP_SCALAR_REVERT, 0U, 1U, 0U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("screv_bad", OP_SCALAR_REVERT, 10U, 0U, 0U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("screv_0", OP_SCALAR_REVERT, 0U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("screv_0_ok", *u16p(LT_SCALAR_SHADOW), *u16p(SCALAR0_ROM));
    (void)dispatch_cmd("screv_6", OP_SCALAR_REVERT, 6U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("screv_6_ok0", *u16p(LT_SCALAR_SHADOW + 0x0AU), 0x4000U);
    CHECK_EQ("screv_6_ok", *u16p(LT_SCALAR_SHADOW + 0x0AU + 6U), *u16p(SCALAR6_ROM + 6U));

    /* Temporarily differentiate Map 3 (slot 2) Flash limiter data to prove slot selection vs >=5 clamp! */
    {
        uint16_t orig_cap2 = *u16p(MS_CAPS_M3_ROM);
        uint16_t orig_thr2 = *u16p(MS_THR_M3_ROM);
        uint16_t orig_crv2 = *u16p(MS_CURVES_M3_ROM + 30U);
        *u16p(MS_CAPS_M3_ROM) = 0x0777U;
        *u16p(MS_THR_M3_ROM) = 0x2777U;
        *u16p(MS_CURVES_M3_ROM + 30U) = 0x0888U;

        *u8p(MS_ACTIVE_SLOT) = 2U;
        *u16p(MS_LIMITER_SHADOW) = 0xBEEFU;
        *u16p(MS_CURVES_SHADOW + 30U) = 0xDEADU;
        *u16p(MS_THROTTLE_SHADOW) = 0xCAFEU;

        /* Revert 7 restores ONLY caps from slot 2! */
        (void)dispatch_cmd("screv_7_s2", OP_SCALAR_REVERT, 7U, 0U, 0U, 0U, 0U, ST_OK);
        CHECK_EQ("screv_7_s2_cap", *u16p(MS_LIMITER_SHADOW), 0x0777U);
        CHECK_EQ("screv_7_s2_crv_kept", *u16p(MS_CURVES_SHADOW + 30U), 0xDEADU);
        CHECK_EQ("screv_7_s2_thr_kept", *u16p(MS_THROTTLE_SHADOW), 0xCAFEU);

        /* Revert 7 with active_slot=5 clamps to slot 0! */
        *u8p(MS_ACTIVE_SLOT) = 5U;
        (void)dispatch_cmd("screv_7_clamp", OP_SCALAR_REVERT, 7U, 0U, 0U, 0U, 0U, ST_OK);
        CHECK_EQ("screv_7_s0_cap", *u16p(MS_LIMITER_SHADOW), *u16p(MS_CAPS_M1_ROM));

        /* Revert 8 restores ONLY throttle from slot 2! */
        *u8p(MS_ACTIVE_SLOT) = 2U;
        *u16p(MS_LIMITER_SHADOW) = 0xBEEFU;
        (void)dispatch_cmd("screv_8_s2", OP_SCALAR_REVERT, 8U, 0U, 0U, 0U, 0U, ST_OK);
        CHECK_EQ("screv_8_s2_thr", *u16p(MS_THROTTLE_SHADOW), 0x2777U);
        CHECK_EQ("screv_8_s2_cap_kept", *u16p(MS_LIMITER_SHADOW), 0xBEEFU);

        /* Revert 8 with active_slot=6 clamps to slot 0! */
        *u8p(MS_ACTIVE_SLOT) = 6U;
        (void)dispatch_cmd("screv_8_clamp", OP_SCALAR_REVERT, 8U, 0U, 0U, 0U, 0U, ST_OK);
        CHECK_EQ("screv_8_s0_thr", *u16p(MS_THROTTLE_SHADOW), *u16p(MS_THR_M1_ROM));

        /* Revert 9 restores ONLY curves from slot 2! */
        *u8p(MS_ACTIVE_SLOT) = 2U;
        *u16p(MS_THROTTLE_SHADOW) = 0xCAFEU;
        (void)dispatch_cmd("screv_9_s2", OP_SCALAR_REVERT, 9U, 0U, 0U, 0U, 0U, ST_OK);
        CHECK_EQ("screv_9_s2_crv", *u16p(MS_CURVES_SHADOW + 30U), 0x0888U);
        CHECK_EQ("screv_9_s2_thr_kept", *u16p(MS_THROTTLE_SHADOW), 0xCAFEU);

        /* Revert 9 with active_slot=7 clamps to slot 0! */
        *u8p(MS_ACTIVE_SLOT) = 7U;
        (void)dispatch_cmd("screv_9_clamp", OP_SCALAR_REVERT, 9U, 0U, 0U, 0U, 0U, ST_OK);
        CHECK_EQ("screv_9_s0_crv", *u16p(MS_CURVES_SHADOW + 30U), *u16p(MS_CURVES_M1_ROM + 30U));

        /* Revert 0xFF restores all direct scalars + calls REAL limiter_commit @ 0x0013C660! */
        *u8p(MS_ACTIVE_SLOT) = 2U;
        *u16p(MS_LIMITER_SHADOW) = 0x1111U;
        *u16p(MS_CURVES_SHADOW + 30U) = 0x2222U;
        *u16p(MS_THROTTLE_SHADOW) = 0x3333U;
        (void)dispatch_cmd("screv_ff_s2", OP_SCALAR_REVERT, 0xFFU, 0U, 0U, 0U, 0U, ST_OK);
        CHECK_EQ("screv_ff_sc1", *u8p(LT_SCALAR_SHADOW + 0x02U), *u8p(SCALAR1_ROM));
        CHECK_EQ("screv_ff_cap2", *u16p(MS_LIMITER_SHADOW), 0x0777U);
        CHECK_EQ("screv_ff_crv2", *u16p(MS_CURVES_SHADOW + 30U), 0x0888U);
        CHECK_EQ("screv_ff_thr2", *u16p(MS_THROTTLE_SHADOW), 0x2777U);

        *u16p(MS_CAPS_M3_ROM) = orig_cap2;
        *u16p(MS_THR_M3_ROM) = orig_thr2;
        *u16p(MS_CURVES_M3_ROM + 30U) = orig_crv2;
        *u8p(MS_ACTIVE_SLOT) = 0U;
        (void)dispatch_cmd("screv_ff_s0", OP_SCALAR_REVERT, 0xFFU, 0U, 0U, 0U, 0U, ST_OK);
    }

    /* 10. LT_READ regions 0..3 (exact 16 KiB / 64 B / 44 B / 192 B boundaries)! */
    (void)dispatch_cmd("rd_l0", OP_READ, 0U, 0U, 0U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("rd_l5", OP_READ, 0U, 0U, 0U, 5U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("rd_r4", OP_READ, 4U, 0U, 0U, 1U, 0U, ST_ERR_ARG);
    /* Region 0: 0x3FFE len=2 OK, 0x3FFE len=3 ERR_BOUNDS! */
    *u16p(LT_POOL + 0x3FFEU) = 0x5678U;
    CHECK_EQ("rd_r0_3ffe_2", dispatch_cmd("rd0_b2", OP_READ, 0U, 0x3FU, 0xFEU, 2U, 0U, ST_OK), 0x56780000U);
    (void)dispatch_cmd("rd_r0_3ffe_3", OP_READ, 0U, 0x3FU, 0xFEU, 3U, 0U, ST_ERR_BOUNDS);
    /* Region 1: 64 B. */
    (void)dispatch_cmd("rd_r1_oob", OP_READ, 1U, 0x00U, 0x3EU, 4U, 0U, ST_ERR_BOUNDS);
    CHECK_EQ("rd_r1_ok", dispatch_cmd("rd1_ok", OP_READ, 1U, 0U, 0U, 2U, 0U, ST_OK),
             (uint32_t)*u16p(SCALAR0_ROM) << 16);
    /* Region 2: 44 B (0xFFFF0C10..0xFFFF0C3B): off=42 len=2 OK, len=3 ERR_BOUNDS! */
    CHECK_EQ("rd_r2_42_2", dispatch_cmd("rd2_42", OP_READ, 2U, 0U, 42U, 2U, 0U, ST_OK),
             (uint32_t)*u16p(MS_LIMITER_SHADOW + 42U) << 16);
    (void)dispatch_cmd("rd_r2_42_3", OP_READ, 2U, 0U, 42U, 3U, 0U, ST_ERR_BOUNDS);
    CHECK_EQ("rd_r2_thr", dispatch_cmd("rd2_40", OP_READ, 2U, 0U, 40U, 2U, 0U, ST_OK),
             (uint32_t)*u16p(MS_THROTTLE_SHADOW) << 16);
    /* Region 3: 192 B (slot 14 untouched == 0; slot 15 unmapped preserves gen=1!). */
    CHECK_EQ("rd_r3_0", dispatch_cmd("rd3_0", OP_READ, 3U, 0U, 0U, 4U, 0U, ST_OK), TBL_U8_MISS);
    CHECK_EQ("rd_r3_184", dispatch_cmd("rd3_184", OP_READ, 3U, 0U, 184U, 4U, 0U, ST_OK), 0U);
    CHECK_EQ("rd_r3_188", dispatch_cmd("rd3_188", OP_READ, 3U, 0U, 188U, 4U, 0U, ST_OK), 0x00000001U);
    (void)dispatch_cmd("rd_r3_oob", OP_READ, 3U, 0U, 190U, 4U, 0U, ST_ERR_BOUNDS);
    /* Lengths 1, 2, 3, 4 zero-padding check. */
    *u32p(LT_POOL + 0x100U) = 0x12345678U;
    CHECK_EQ("rd_p1", dispatch_cmd("rdp1", OP_READ, 0U, 0x01U, 0x00U, 1U, 0xAAU, ST_OK), 0x12000000U);
    CHECK_EQ("rd_p2", dispatch_cmd("rdp2", OP_READ, 0U, 0x01U, 0x00U, 2U, 0xBBU, ST_OK), 0x12340000U);
    CHECK_EQ("rd_p3", dispatch_cmd("rdp3", OP_READ, 0U, 0x01U, 0x00U, 3U, 0xCCU, ST_OK), 0x12345600U);
    CHECK_EQ("rd_p4", dispatch_cmd("rdp4", OP_READ, 0U, 0x01U, 0x00U, 4U, 0xDDU, ST_OK), 0x12345678U);

    /* 11. MSCF absent (cap_flags &= ~1 temporarily) -> ERR_UNAVAILABLE on 7/8/9/region 2! */
    saved_cap = *u16p(LT_CFG_ADDR + 0x0AU);
    *u16p(LT_CFG_ADDR + 0x0AU) = (uint16_t)(saved_cap & ~0x0001U);
    (void)dispatch_cmd("nomscf_sc7", OP_SCALAR_SET, 7U, 0U, 0x02U, 0x58U, 0x80U, ST_ERR_UNAVAILABLE);
    (void)dispatch_cmd("nomscf_sc8", OP_SCALAR_SET, 8U, 0U, 0x25U, 0x80U, 0x80U, ST_ERR_UNAVAILABLE);
    (void)dispatch_cmd("nomscf_sc9", OP_SCALAR_SET, 9U, 0U, 0x02U, 0x58U, 0x80U, ST_ERR_UNAVAILABLE);
    (void)dispatch_cmd("nomscf_rev7", OP_SCALAR_REVERT, 7U, 0U, 0U, 0U, 0U, ST_ERR_UNAVAILABLE);
    (void)dispatch_cmd("nomscf_rev8", OP_SCALAR_REVERT, 8U, 0U, 0U, 0U, 0U, ST_ERR_UNAVAILABLE);
    (void)dispatch_cmd("nomscf_rev9", OP_SCALAR_REVERT, 9U, 0U, 0U, 0U, 0U, ST_ERR_UNAVAILABLE);
    (void)dispatch_cmd("nomscf_rd2", OP_READ, 2U, 0U, 0U, 2U, 0U, ST_ERR_UNAVAILABLE);
    (void)dispatch_cmd("nomscf_revff", OP_SCALAR_REVERT, 0xFFU, 0U, 0U, 0U, 0U, ST_OK);
    (void)dispatch_cmd("nomscf_revall", OP_REVERT_ALL, 0U, 0U, 0U, 0U, 0U, ST_OK);
    *u16p(LT_CFG_ADDR + 0x0AU) = saved_cap;

    /* 12. LT_REVERT_ALL (args error + full revert with MSCF present). */
    unlock_session("revall_unlock");
    map_slot_flash("revall_map0", 0U, TBL_U8_MISS, FLAG_COPY_FLASH, 0U, 16U);
    (void)dispatch_cmd("revall_nz1", OP_REVERT_ALL, 1U, 0U, 0U, 0U, 0U, ST_ERR_ARG);
    (void)dispatch_cmd("revall_nz2", OP_REVERT_ALL, 0U, 0U, 0U, 1U, 0U, ST_ERR_ARG);
    *u16p(MS_THROTTLE_SHADOW) = 0x1111U;
    (void)dispatch_cmd("revall_ok", OP_REVERT_ALL, 0U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("revall_locked", *u8p(ST_UNLOCKED), 0U);
    CHECK_EQ("revall_scan0", *u8p(ST_SCAN_LIMIT), 0U);
    CHECK_EQ("revall_cnt0", *u8p(ST_ACTIVE_COUNT), 0U);
    CHECK_EQ("revall_gen0", *u8p(LT_REDIRECT_META + 3U), 0U);
    CHECK_EQ("revall_lim_commit", *u16p(MS_THROTTLE_SHADOW), *u16p(MS_THR_M1_ROM));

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
        a.r5 = w1 ^ 1U;
        a.sr_in_mask = 2U;
        lt_invoke_checked(&a);
        CHECK_EQ("sat_1_err", *u8p(ST_ERR_COUNT), 0xFFU);
        CHECK_EQ("sat_1_ovr", *u8p(ST_OVERRUN_COUNT), 0xFFU);
        CHECK_EQ("sat_1_latch", *u8p(ST_RESP_OVERRUN), 1U);
        lt_invoke_checked(&a);
        CHECK_EQ("sat_2_err", *u8p(ST_ERR_COUNT), 0xFFU);
        CHECK_EQ("sat_2_ovr", *u8p(ST_OVERRUN_COUNT), 0xFFU);
    }
    d32 = dispatch_cmd("hello_ovr_bit", OP_HELLO, 0U, 0U, 0U, 0U, 0U, ST_OK);
    CHECK_EQ("hello_has_ovr", d32 & 0x20U, 0x20U);
}

int main(void) {
    setup_vbr();
    test_section_a_startup();
    test_section_b_exp2d_all17();
    test_section_b_exp1d_all9();
    test_section_b_r4_all13_and_mscf();
    test_section_c_standalone_hcan();
    test_section_d_protocol();

    printf("VQ_SH_ELF_LIVE_TUNING_1ME3B status=PASS cases=%lu\n",
           (unsigned long)cases_passed);
    return 0;
}

#endif /* LT_IRQ_ATOM_TEST */
