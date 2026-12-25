/* Executable SH-2E verification harness for exact JK08A Rotational Idle.
 *
 * Executes the exact ROM instruction bytes of all five Rotational Idle units
 * together with the live Map Switching MSCF v2 helpers (cf_validate_cfg_local,
 * cf_stationary_live, cf_accel_pressed) inside GNU sh-elf-run.
 *
 * Simulator-only RAM alias: high RAM 0xFFFFxxxx maps to 0x0100xxxx.
 */

#include <stdint.h>
#include <stdio.h>

#define RAM_BASE            0x01000000U
#define RAM_ADDR(hi)        (RAM_BASE + ((hi) & 0xFFFFU))

/* Rotational Idle code entries (exact ROM addresses). */
#define RI_ISC_WRAPPER      0x000D8040U
#define RI_ISC_LEARN_WRAP   0x000D80B0U
#define RI_STARTUP_WRAPPER  0x000D8100U
#define RI_PERIODIC_WRAPPER 0x000D8130U
#define RI_IDLE_AIR_WRAPPER 0x000D8158U
#define RI_STFT_WRAPPER     0x000D8198U
#define RI_LTFT_WRAPPER     0x000D81E8U
#define RI_IAVL_WRAPPER     0x000D8208U
#define RI_IGN_ADAPTER      0x000D8240U
#define RI_FB_ARBITER       0x000D8298U
#define RI_INJECTOR_HOOK    0x000D8340U
#define RI_ENGINE           0x000D84E0U

/* Configuration in ROM (writable in simulator .rom section for negative tests). */
#define RI_CONFIG_ADDR      0x000D8000U
#define MSCF_CONFIG_ADDR    0x000D6800U
#define P0507_RELOAD_ROM    0x00008BD4U

/* RAM addresses (aliased into 0x0100xxxx). */
#define RI_STATE            RAM_ADDR(0xFFFF6200U)
#define TELEM_STATUS_BYTE   RAM_ADDR(0xFFFF5E07U)
#define MS_STATE            RAM_ADDR(0xFFFF5D00U)
#define RL_STATE            RAM_ADDR(0xFFFF5D40U)
#define CF_RAM              RAM_ADDR(0xFFFF6000U)
#define RPM_WORD            RAM_ADDR(0xFFFF11F4U)
#define ISC_ACC_WORD        RAM_ADDR(0xFFFF121EU)
#define IDLE_AIR_WORD       RAM_ADDR(0xFFFF122AU)
#define ISC_FB_WORD         RAM_ADDR(0xFFFF1230U)
#define ISC_RATCHET_BYTE    RAM_ADDR(0xFFFF13F7U)
#define ISC_LOOKUP_BYTE     RAM_ADDR(0xFFFF1722U)
#define APC_OUTPUT_BYTE     RAM_ADDR(0xFFFF2022U)
#define PENDING_INJ_MASK    RAM_ADDR(0xFFFF2228U)
#define BRAKE_BYTE          RAM_ADDR(0xFFFF2451U)
#define ISC_PERMIT_BYTE     RAM_ADDR(0xFFFF2491U)
#define APC_MODE_BYTE       RAM_ADDR(0xFFFF24C9U)
#define TCM_TARGET_GEAR     RAM_ADDR(0xFFFF266AU)
#define APP1_WORD           RAM_ADDR(0xFFFF269EU)
#define APP2_WORD           RAM_ADDR(0xFFFF26A2U)
#define TCM_CURRENT_GEAR    RAM_ADDR(0xFFFF27DEU)
#define ASCD_BTN_BYTE       RAM_ADDR(0xFFFF2A85U)
#define CAN_551_MIL_BYTE    RAM_ADDR(0xFFFF3AD8U)
#define CAN_551_ASCD_BYTE   RAM_ADDR(0xFFFF3ADAU)
#define PORT_READY_BYTE     RAM_ADDR(0xFFFF4185U)
#define HCAN1_INIT_BYTE     RAM_ADDR(0xFFFF4195U)
#define ASCD_MAIN_BYTE      RAM_ADDR(0xFFFF41AEU)
#define PN_SWITCH_BYTE      RAM_ADDR(0xFFFF4217U)
#define P030_FLAGS_BYTE     RAM_ADDR(0xFFFF4251U)
#define P0507_TIMER_BYTE    RAM_ADDR(0xFFFF42CCU)
#define P0506_TIMER_BYTE    RAM_ADDR(0xFFFF42CDU)
#define MISFIRE_LATCH_BYTE  RAM_ADDR(0xFFFF436FU)
#define IAVL_WORDS_ADDR     RAM_ADDR(0xFFFF5708U)
#define S30_VAL_BYTE        RAM_ADDR(0xFFFF9925U)
#define S30_FLAGS_BYTE      RAM_ADDR(0xFFFF99C4U)

/* Simulator-only stub telemetry block at 0x0100FE00. */
#define STUB_LOG            0x0100FE00U
#define STUB_STARTUP_CALLS  (STUB_LOG + 0x00U)
#define STUB_PERIODIC_CALLS (STUB_LOG + 0x04U)
#define STUB_AIR_CALLS      (STUB_LOG + 0x08U)
#define STUB_STFT_CALLS     (STUB_LOG + 0x0CU)
#define STUB_STFT_SEEN_FLG  (STUB_LOG + 0x10U)
#define STUB_STFT_SEEN_VAL  (STUB_LOG + 0x14U)
#define STUB_LTFT_CALLS     (STUB_LOG + 0x18U)
#define STUB_IAVL_CALLS     (STUB_LOG + 0x1CU)
#define STUB_IGN_STOCK_CNT  (STUB_LOG + 0x20U)
#define STUB_IGN_STOCK_R4   (STUB_LOG + 0x24U)
#define STUB_IGN_RL_CNT     (STUB_LOG + 0x28U)
#define STUB_IGN_RL_R4      (STUB_LOG + 0x2CU)
#define STUB_FB_CALLS       (STUB_LOG + 0x30U)
#define STUB_INJ_CALLS      (STUB_LOG + 0x34U)
#define STUB_INJ_R4         (STUB_LOG + 0x38U)
#define STUB_ISC_CALLS      (STUB_LOG + 0x3CU)
#define STUB_ISCL_STOCK_CNT (STUB_LOG + 0x40U)
#define STUB_ISCL_COND_CNT  (STUB_LOG + 0x44U)
#define STUB_ISCL_UPD_CNT   (STUB_LOG + 0x48U)
#define STUB_ISCL_SEEN_BYTE (STUB_LOG + 0x4CU)

extern uint32_t invoke_r0(uint32_t entry);
extern uint32_t invoke_r4(uint32_t entry, uint32_t arg);

static volatile uint8_t *u8p(uint32_t addr) { return (volatile uint8_t *)addr; }
static volatile uint16_t *u16p(uint32_t addr) { return (volatile uint16_t *)addr; }
static volatile uint32_t *u32p(uint32_t addr) { return (volatile uint32_t *)addr; }

static uint32_t checks_passed = 0;

static void fail(const char *msg, uint32_t a, uint32_t b) {
    printf("VQ_SH_ELF_ROTATIONAL_IDLE status=FAIL msg=%s got=0x%lx exp=0x%lx\n",
           msg, (unsigned long)a, (unsigned long)b);
    /* Exit non-zero via newlib _exit */
    __asm__ volatile ("mov #1,r4; mov #1,r0; trapa #34" ::: "r0", "r4");
    for (;;) {}
}

#define CHECK_EQ(msg, got, exp) do { \
    uint32_t _g = (uint32_t)(got); \
    uint32_t _e = (uint32_t)(exp); \
    if (_g != _e) fail((msg), _g, _e); \
    checks_passed++; \
} while (0)

static void clear_stub_log(void) {
    uint32_t i;
    for (i = 0; i < 24U; i++) {
        *u32p(STUB_LOG + i * 4U) = 0U;
    }
}

static void write_valid_config(uint8_t enabled_maps) {
    volatile uint8_t *cfg = u8p(RI_CONFIG_ADDR);
    uint32_t i;
    /* Magic "RICF" v2 (48 bytes) */
    cfg[0] = 'R'; cfg[1] = 'I'; cfg[2] = 'C'; cfg[3] = 'F';
    cfg[4] = 2U;              /* schema_version = 2 */
    cfg[5] = enabled_maps;    /* enabled_maps (bits 0..4) */
    cfg[6] = 192U;            /* global q_max (75%) */
    cfg[7] = 0U;              /* reserved */
    *u16p(RI_CONFIG_ADDR + 0x08U) = 32U;     /* kp_q8 */
    *u16p(RI_CONFIG_ADDR + 0x0AU) = 8U;      /* ki_q8 */
    *u16p(RI_CONFIG_ADDR + 0x0CU) = 0xA55AU; /* head_sentinel */
    *u16p(RI_CONFIG_ADDR + 0x0EU) = 0U;      /* reserved_head */
    for (i = 0; i < 5U; i++) {
        uint32_t base = RI_CONFIG_ADDR + 0x10U + i * 6U;
        *u16p(base + 0U) = (i == 1U) ? 88U : 56U;   /* 1100 RPM / 700 RPM */
        *u16p(base + 2U) = (i == 1U) ? 240U : 120U; /* air_add_native */
        *u8p(base + 4U) = (i == 1U) ? 95U : 100U;   /* fixed_ign_cmd */
        *u8p(base + 5U) = 0U;                       /* reserved */
    }
    *u16p(RI_CONFIG_ADDR + 0x2EU) = 0xA55AU; /* tail_sentinel */
}

static void setup_safe_stationary_inputs(void) {
    /* Live stationary MSCF v2 state: port ready, HCAN1 init, observed|valid, raw=0, age=0 */
    *u8p(PORT_READY_BYTE) = 0x80U;
    *u8p(HCAN1_INIT_BYTE) = 0x01U;
    *u8p(CF_RAM + 0x00U) = 0x03U;
    *u8p(CF_RAM + 0x01U) = 0x00U;
    *u16p(CF_RAM + 0x02U) = 0x0000U;
    *u8p(CF_RAM + 0x0AU) = 0x00U; /* menu closed */
    /* Released dual APP1/APP2 (151 counts <= 190 release max) */
    *u16p(APP1_WORD) = 151U;
    *u16p(APP2_WORD) = 151U;
    /* Map 1 active (0-based 0), RL IDLE, ASCD MAIN OFF, warm P030 common-gate
     * active (0xFFFF4251=0xC0 must NOT block RI), brake OFF, P/N ON, no P0335. */
    *u8p(MS_STATE) = 0U;
    *u32p(MS_STATE + 4U) = 0U;
    *u8p(RL_STATE) = 0U;
    *u8p(RL_STATE + 1U) = 0U;
    *u16p(RL_STATE + 2U) = 0U;
    *u8p(ASCD_MAIN_BYTE) = 0x00U;
    *u8p(P030_FLAGS_BYTE) = 0xC0U;
    *u8p(BRAKE_BYTE) = 0x00U;
    *u8p(PN_SWITCH_BYTE) = 0x00U;
    *u8p(TCM_TARGET_GEAR) = 0x0AU;
    *u8p(TCM_CURRENT_GEAR) = 0x0AU;
    *u8p(APC_MODE_BYTE) = 0x00U;
    *u8p(ASCD_BTN_BYTE) = 0x00U;
    *u16p(RPM_WORD) = 96U; /* 1200 RPM */
    *u8p(MISFIRE_LATCH_BYTE) = 0x00U;
    *u8p(P0507_TIMER_BYTE) = 2U;
    *u8p(P0506_TIMER_BYTE) = 2U;
}

static void hold_toggle(void) {
    uint32_t i;
    *u8p(ASCD_BTN_BYTE) = 0x10U;
    for (i = 0; i < 50U; i++) {
        invoke_r0(RI_ENGINE);
    }
    *u8p(ASCD_BTN_BYTE) = 0x00U;
    invoke_r0(RI_ENGINE);
}

static void test_wrappers(void) {
    uint32_t i;
    clear_stub_log();

    /* 1. Startup wrapper clears all 64 bytes of RI RAM and chains. */
    for (i = 0; i < 64U; i++) *u8p(RI_STATE + i) = 0xA5U;
    invoke_r0(RI_STARTUP_WRAPPER);
    for (i = 0; i < 64U; i++) CHECK_EQ("startup_clear", *u8p(RI_STATE + i), 0U);
    CHECK_EQ("startup_chain", *u32p(STUB_STARTUP_CALLS), 1U);

    /* 2. Periodic wrapper chains RL periodic then runs RI engine. */
    write_valid_config(0x03U);
    setup_safe_stationary_inputs();
    invoke_r0(RI_PERIODIC_WRAPPER);
    CHECK_EQ("periodic_chain", *u32p(STUB_PERIODIC_CALLS), 1U);
    CHECK_EQ("periodic_ran_engine", *u8p(RI_STATE + 0x02U) & 0x80U, 0x80U);

    /* 3. Idle air wrapper: passthrough, normal add, saturation at 0xFFFF. */
    *u8p(RI_STATE + 0x06U) = 0U;
    *u16p(RI_STATE + 0x0AU) = 180U;
    *u16p(IDLE_AIR_WORD) = 200U;
    invoke_r0(RI_IDLE_AIR_WRAPPER);
    CHECK_EQ("air_passthrough", *u16p(IDLE_AIR_WORD), 200U);
    CHECK_EQ("air_call_1", *u32p(STUB_AIR_CALLS), 1U);

    *u8p(RI_STATE + 0x06U) = 1U;
    invoke_r0(RI_IDLE_AIR_WRAPPER);
    CHECK_EQ("air_add", *u16p(IDLE_AIR_WORD), 380U);
    CHECK_EQ("air_call_2", *u32p(STUB_AIR_CALLS), 2U);

    *u16p(IDLE_AIR_WORD) = 0xFFE0U;
    invoke_r0(RI_IDLE_AIR_WRAPPER);
    CHECK_EQ("air_sat", *u16p(IDLE_AIR_WORD), 0xFFFFU);

    /* 4. STFT wrapper: passthrough, then save/override/restore. */
    *u8p(RI_STATE + 0x07U) = 0U;
    *u8p(S30_FLAGS_BYTE) = 0x10U;
    *u8p(S30_VAL_BYTE) = 0x33U;
    invoke_r0(RI_STFT_WRAPPER);
    CHECK_EQ("stft_pass_flg", *u32p(STUB_STFT_SEEN_FLG), 0x10U);
    CHECK_EQ("stft_pass_val", *u32p(STUB_STFT_SEEN_VAL), 0x33U);

    *u8p(RI_STATE + 0x07U) = 1U;
    invoke_r0(RI_STFT_WRAPPER);
    CHECK_EQ("stft_ovr_flg", *u32p(STUB_STFT_SEEN_FLG), 0x12U);
    CHECK_EQ("stft_ovr_val", *u32p(STUB_STFT_SEEN_VAL), 100U);
    CHECK_EQ("stft_restored_flg", *u8p(S30_FLAGS_BYTE), 0x10U);
    CHECK_EQ("stft_restored_val", *u8p(S30_VAL_BYTE), 0x33U);

    /* 5. LTFT wrapper: passthrough returns 1; suppressed returns 0 without calling stock. */
    *u8p(RI_STATE + 0x07U) = 0U;
    CHECK_EQ("ltft_pass", invoke_r0(RI_LTFT_WRAPPER), 1U);
    CHECK_EQ("ltft_calls_1", *u32p(STUB_LTFT_CALLS), 1U);
    *u8p(RI_STATE + 0x07U) = 1U;
    CHECK_EQ("ltft_suppressed", invoke_r0(RI_LTFT_WRAPPER), 0U);
    CHECK_EQ("ltft_calls_still_1", *u32p(STUB_LTFT_CALLS), 1U);

    /* 6. IAVL wrapper: passthrough lets stock mutate; suppressed restores u32. */
    *u8p(RI_STATE + 0x07U) = 0U;
    *u32p(IAVL_WORDS_ADDR) = 0x11223344U;
    invoke_r0(RI_IAVL_WRAPPER);
    CHECK_EQ("iavl_pass", *u32p(IAVL_WORDS_ADDR), 0xDEADBEEFU);
    *u8p(RI_STATE + 0x07U) = 1U;
    *u32p(IAVL_WORDS_ADDR) = 0x12345678U;
    invoke_r0(RI_IAVL_WRAPPER);
    CHECK_EQ("iavl_restored", *u32p(IAVL_WORDS_ADDR), 0x12345678U);
    CHECK_EQ("iavl_calls", *u32p(STUB_IAVL_CALLS), 2U);

    /* 7. Live ISC wrapper: passthrough lets stock mutate all 4 cells; suppressed
     *    runs stock 0x00044910 then restores s16[0xFFFF1230] (including negative
     *    value), u16[0xFFFF121E], u8[0xFFFF13F7], and u8[0xFFFF1722] bit-exact. */
    *u8p(RI_STATE + 0x07U) = 0U;
    *u16p(ISC_FB_WORD) = 0x0022U;
    *u16p(ISC_ACC_WORD) = 0x0033U;
    *u8p(ISC_RATCHET_BYTE) = 0x00U;
    *u8p(ISC_LOOKUP_BYTE) = 0x00U;
    invoke_r0(RI_ISC_WRAPPER);
    CHECK_EQ("isc_pass_calls", *u32p(STUB_ISC_CALLS), 1U);
    CHECK_EQ("isc_pass_fb", *u16p(ISC_FB_WORD), 0x1234U);
    CHECK_EQ("isc_pass_acc", *u16p(ISC_ACC_WORD), 0x5678U);
    CHECK_EQ("isc_pass_ratchet", *u8p(ISC_RATCHET_BYTE), 0x9AU);
    CHECK_EQ("isc_pass_lookup", *u8p(ISC_LOOKUP_BYTE), 0xBCU);

    *u8p(RI_STATE + 0x07U) = 1U;
    *u16p(ISC_FB_WORD) = 0xFFF0U;    /* -16 signed */
    *u16p(ISC_ACC_WORD) = 0x89ABU;   /* high bit set */
    *u8p(ISC_RATCHET_BYTE) = 0x85U;  /* high bit set */
    *u8p(ISC_LOOKUP_BYTE) = 0xC1U;   /* high bit set */
    invoke_r0(RI_ISC_WRAPPER);
    CHECK_EQ("isc_hold_calls", *u32p(STUB_ISC_CALLS), 2U);
    CHECK_EQ("isc_hold_fb", *u16p(ISC_FB_WORD), 0xFFF0U);
    CHECK_EQ("isc_hold_acc", *u16p(ISC_ACC_WORD), 0x89ABU);
    CHECK_EQ("isc_hold_ratchet", *u8p(ISC_RATCHET_BYTE), 0x85U);
    CHECK_EQ("isc_hold_lookup", *u8p(ISC_LOOKUP_BYTE), 0xC1U);

    /* 8. Learned ISC wrapper: passthrough chains 0x00044408; suppressed runs
     *    0x00043BF4, clears 0xFFFF2491.bit6 (preserving all other bits), and
     *    tail-jumps to 0x00043E62. */
    *u8p(RI_STATE + 0x07U) = 0U;
    *u8p(ISC_PERMIT_BYTE) = 0x8DU;
    invoke_r0(RI_ISC_LEARN_WRAP);
    CHECK_EQ("iscl_pass_stock", *u32p(STUB_ISCL_STOCK_CNT), 1U);
    CHECK_EQ("iscl_pass_cond", *u32p(STUB_ISCL_COND_CNT), 0U);
    CHECK_EQ("iscl_pass_upd", *u32p(STUB_ISCL_UPD_CNT), 0U);

    *u8p(RI_STATE + 0x07U) = 1U;
    *u8p(ISC_PERMIT_BYTE) = 0x8DU;
    invoke_r0(RI_ISC_LEARN_WRAP);
    CHECK_EQ("iscl_supp_stock_unchanged", *u32p(STUB_ISCL_STOCK_CNT), 1U);
    CHECK_EQ("iscl_supp_cond", *u32p(STUB_ISCL_COND_CNT), 1U);
    CHECK_EQ("iscl_supp_upd", *u32p(STUB_ISCL_UPD_CNT), 1U);
    CHECK_EQ("iscl_supp_seen_bit6_clear", *u32p(STUB_ISCL_SEEN_BYTE), 0x8DU);
    CHECK_EQ("iscl_supp_ram_bit6_clear", *u8p(ISC_PERMIT_BYTE), 0x8DU);
}

static void test_ignition_and_feedback(void) {
    clear_stub_log();
    setup_safe_stationary_inputs();

    /* Ignition adapter: inactive chains to RL adapter. */
    *u8p(RI_STATE + 0x08U) = 0U;
    *u8p(RI_STATE + 0x09U) = 100U;
    *u8p(APC_OUTPUT_BYTE) = 90U;
    invoke_r4(RI_IGN_ADAPTER, 90U);
    CHECK_EQ("ign_inact_rl", *u32p(STUB_IGN_RL_CNT), 1U);
    CHECK_EQ("ign_inact_r4", *u32p(STUB_IGN_RL_R4), 90U);

    /* Active + valid command 100 -> direct stock consumer with 100. */
    *u8p(RI_STATE + 0x08U) = 1U;
    invoke_r4(RI_IGN_ADAPTER, 90U);
    CHECK_EQ("ign_act_cnt", *u32p(STUB_IGN_STOCK_CNT), 1U);
    CHECK_EQ("ign_act_r4", *u32p(STUB_IGN_STOCK_R4), 100U);
    CHECK_EQ("ign_act_ram", *u8p(APC_OUTPUT_BYTE), 100U);

    /* RL non-idle, P0335 fault, cmd < 75, cmd > 120 all fall back to RL adapter. */
    *u8p(RL_STATE) = 1U;
    invoke_r4(RI_IGN_ADAPTER, 91U);
    CHECK_EQ("ign_rl_busy", *u32p(STUB_IGN_RL_CNT), 2U);
    *u8p(RL_STATE) = 0U;

    *u8p(APC_MODE_BYTE) = 0x40U;
    invoke_r4(RI_IGN_ADAPTER, 92U);
    CHECK_EQ("ign_p0335", *u32p(STUB_IGN_RL_CNT), 3U);
    *u8p(APC_MODE_BYTE) = 0x00U;

    *u8p(RI_STATE + 0x09U) = 74U;
    invoke_r4(RI_IGN_ADAPTER, 93U);
    CHECK_EQ("ign_low_bound", *u32p(STUB_IGN_RL_CNT), 4U);

    *u8p(RI_STATE + 0x09U) = 121U;
    invoke_r4(RI_IGN_ADAPTER, 94U);
    CHECK_EQ("ign_hi_bound", *u32p(STUB_IGN_RL_CNT), 5U);

    /* Feedback arbiter priorities and states. */
    *u8p(CAN_551_MIL_BYTE) = 0x00U;
    *u8p(CAN_551_ASCD_BYTE) = 0x05U;
    *u8p(RI_STATE + 0x00U) = 1U;  /* ACTIVE */
    *u16p(RI_STATE + 0x1AU) = 5U; /* mil_counter */

    /* Map Switching busy blocks RI feedback. */
    *u32p(MS_STATE + 4U) = 1U;
    invoke_r0(RI_FB_ARBITER);
    CHECK_EQ("fb_ms_priority", *u8p(CAN_551_ASCD_BYTE), 0x05U);
    *u32p(MS_STATE + 4U) = 0U;

    /* MSCF menu open blocks RI feedback. */
    *u8p(CF_RAM + 0x0AU) = 1U;
    invoke_r0(RI_FB_ARBITER);
    CHECK_EQ("fb_menu_priority", *u8p(CAN_551_ASCD_BYTE), 0x05U);
    *u8p(CF_RAM + 0x0AU) = 0U;

    /* RL active blocks RI feedback. */
    *u8p(RL_STATE) = 1U;
    invoke_r0(RI_FB_ARBITER);
    CHECK_EQ("fb_rl_priority", *u8p(CAN_551_ASCD_BYTE), 0x05U);
    *u8p(RL_STATE) = 0U;

    /* RL failed-hold display blocks RI feedback. */
    *u8p(RL_STATE + 1U) = 3U;
    *u16p(RL_STATE + 2U) = 0x20U;
    invoke_r0(RI_FB_ARBITER);
    CHECK_EQ("fb_rl_fail_priority", *u8p(CAN_551_ASCD_BYTE), 0x05U);
    *u8p(RL_STATE + 1U) = 0U;
    *u16p(RL_STATE + 2U) = 0U;

    /* Free -> RI ACTIVE sets MIL bit5 + state 6 (0x60), preserving low nibble. */
    invoke_r0(RI_FB_ARBITER);
    CHECK_EQ("fb_active_mil", *u8p(CAN_551_MIL_BYTE), 0x20U);
    CHECK_EQ("fb_active_state6", *u8p(CAN_551_ASCD_BYTE), 0x65U);

    /* RAMP_OUT and COOLDOWN clear ASCD field to state 0 (0x00). */
    *u16p(RI_STATE + 0x1AU) = 0U;
    *u8p(CAN_551_MIL_BYTE) = 0x00U;
    *u8p(RI_STATE + 0x00U) = 2U;
    invoke_r0(RI_FB_ARBITER);
    CHECK_EQ("fb_rampout_state0", *u8p(CAN_551_ASCD_BYTE), 0x05U);

    *u8p(CAN_551_ASCD_BYTE) = 0x65U;
    *u8p(RI_STATE + 0x00U) = 3U;
    invoke_r0(RI_FB_ARBITER);
    CHECK_EQ("fb_cooldown_state0", *u8p(CAN_551_ASCD_BYTE), 0x05U);

    /* IDLE with failed held attempt sets state 5 (0x50). */
    *u8p(RI_STATE + 0x00U) = 0U;
    *u8p(RI_STATE + 0x1DU) = 1U;
    *u8p(RI_STATE + 0x02U) = 0x10U;
    invoke_r0(RI_FB_ARBITER);
    CHECK_EQ("fb_failed_state5", *u8p(CAN_551_ASCD_BYTE), 0x55U);

    /* Normal IDLE preserves stock value. */
    *u8p(RI_STATE + 0x1DU) = 0U;
    *u8p(CAN_551_ASCD_BYTE) = 0x42U;
    invoke_r0(RI_FB_ARBITER);
    CHECK_EQ("fb_idle_stock", *u8p(CAN_551_ASCD_BYTE), 0x42U);
}

static void test_injector_rotator_and_misfire_release(void) {
    uint32_t i, q_idx;
    static const uint8_t test_qs[] = {0U, 43U, 85U, 128U, 171U, 217U};

    clear_stub_log();
    invoke_r0(RI_STARTUP_WRAPPER);
    setup_safe_stationary_inputs();

    /* pending_mask == 0 calls stock callee 0x00054D3E with preserved r4 and skips rotator. */
    *u8p(PENDING_INJ_MASK) = 0U;
    invoke_r4(RI_INJECTOR_HOOK, 3U);
    CHECK_EQ("inj_stock_r4", *u32p(STUB_INJ_R4), 3U);
    CHECK_EQ("inj_zero_mask_events", *u16p(RI_STATE + 0x26U), 0U);

    /* Exact SH-2E execution of 6-cylinder rotator across all critical divisors of 6. */
    for (q_idx = 0; q_idx < sizeof(test_qs); q_idx++) {
        uint8_t q = test_qs[q_idx];
        uint32_t cyl_cuts[6] = {0, 0, 0, 0, 0, 0};
        uint32_t streak[6] = {0, 0, 0, 0, 0, 0};
        uint32_t max_streak = 0U;
        uint32_t total_cycles = 6U * 256U;
        uint32_t expected_per_cyl = (total_cycles * (uint32_t)q) / 256U;
        uint32_t b1, b2;

        invoke_r0(RI_STARTUP_WRAPPER);
        *u8p(RI_STATE + 0x04U) = 1U; /* ri_cut_enable */
        *u8p(RI_STATE + 0x05U) = q;  /* ri_q_cmd */

        for (i = 0; i < total_cycles * 6U; i++) {
            uint32_t cyl = i % 6U;
            uint8_t mask = (uint8_t)(1U << cyl);
            *u8p(PENDING_INJ_MASK) = mask;
            invoke_r4(RI_INJECTOR_HOOK, 2U);
            if (*u8p(PENDING_INJ_MASK) == 0U) {
                cyl_cuts[cyl]++;
                streak[cyl]++;
                if (streak[cyl] > max_streak) max_streak = streak[cyl];
            } else {
                CHECK_EQ("inj_fire_keeps_mask", *u8p(PENDING_INJ_MASK), mask);
                streak[cyl] = 0U;
            }
        }
        for (i = 0; i < 6U; i++) {
            CHECK_EQ("rot_zero_skew", cyl_cuts[i], expected_per_cyl);
        }
        b1 = cyl_cuts[0] + cyl_cuts[2] + cyl_cuts[4];
        b2 = cyl_cuts[1] + cyl_cuts[3] + cyl_cuts[5];
        CHECK_EQ("rot_bank_balance", b1, b2);
        if (q == 128U) {
            CHECK_EQ("rot_50pct_max_streak", max_streak, 1U);
        }
    }

    /* Misfire latch arbitration: 0x02 released after 14 quiet events; 0x01 and 0x32 preserved. */
    invoke_r0(RI_STARTUP_WRAPPER);
    *u8p(RI_STATE + 0x04U) = 0U;
    *u8p(RI_STATE + 0x02U) = 0x40U;
    *u8p(RI_STATE + 0x2AU) = 1U; /* misfire_release_req */
    *u8p(MISFIRE_LATCH_BYTE) = 0x02U;
    *u8p(RL_STATE) = 0U;
    for (i = 0; i < 13U; i++) {
        *u8p(PENDING_INJ_MASK) = 0x01U;
        invoke_r4(RI_INJECTOR_HOOK, 2U);
        CHECK_EQ("misfire_hold_before_14", *u8p(MISFIRE_LATCH_BYTE), 0x02U);
    }
    *u8p(PENDING_INJ_MASK) = 0x01U;
    invoke_r4(RI_INJECTOR_HOOK, 2U);
    CHECK_EQ("misfire_cleared_at_14", *u8p(MISFIRE_LATCH_BYTE), 0x00U);
    CHECK_EQ("misfire_req_cleared", *u8p(RI_STATE + 0x2AU), 0U);
    CHECK_EQ("misfire_owned_cleared", *u8p(RI_STATE + 0x02U) & 0x40U, 0U);

    /* Never clears Rolling Launch marker 0x01 or stock 0x32. */
    *u8p(RI_STATE + 0x2AU) = 1U;
    *u8p(RI_STATE + 0x02U) = 0x40U;
    *u8p(MISFIRE_LATCH_BYTE) = 0x01U;
    *u8p(PENDING_INJ_MASK) = 0x01U;
    invoke_r4(RI_INJECTOR_HOOK, 2U);
    CHECK_EQ("misfire_preserves_rl_01", *u8p(MISFIRE_LATCH_BYTE), 0x01U);

    *u8p(RI_STATE + 0x2AU) = 1U;
    *u8p(RI_STATE + 0x02U) = 0x40U;
    *u8p(MISFIRE_LATCH_BYTE) = 0x32U;
    *u8p(PENDING_INJ_MASK) = 0x01U;
    invoke_r4(RI_INJECTOR_HOOK, 2U);
    CHECK_EQ("misfire_preserves_stock_32", *u8p(MISFIRE_LATCH_BYTE), 0x32U);

    /* Defensive clamping of corrupted rot_k >= 6 and rot_offset >= 6. */
    *u8p(RI_STATE + 0x04U) = 1U;
    *u8p(RI_STATE + 0x05U) = 128U;
    *u8p(RI_STATE + 0x20U) = 9U;
    *u8p(RI_STATE + 0x21U) = 9U;
    *u8p(RI_STATE + 0x22U) = 0U;
    *u8p(PENDING_INJ_MASK) = 0x01U;
    invoke_r4(RI_INJECTOR_HOOK, 2U);
    CHECK_EQ("rot_k_clamped_advances_to_1", *u8p(RI_STATE + 0x20U), 1U);
    CHECK_EQ("rot_off_clamped_to_3", *u8p(RI_STATE + 0x21U), 3U);
}

static void test_engine_fsm_gates_and_pi(void) {
    uint32_t i;

    /* 1. Invalid config fails closed with CONFIG_INVALID (1), requests misfire release if owned. */
    invoke_r0(RI_STARTUP_WRAPPER);
    setup_safe_stationary_inputs();
    write_valid_config(0x03U);
    *u8p(RI_STATE + 0x02U) = 0x40U; /* misfire_owned */
    *u8p(RI_CONFIG_ADDR) = 'X';
    invoke_r0(RI_ENGINE);
    CHECK_EQ("bad_cfg_phase", *u8p(RI_STATE + 0x00U), 0U);
    CHECK_EQ("bad_cfg_abort", *u8p(RI_STATE + 0x01U), 1U);
    CHECK_EQ("bad_cfg_status", *u8p(RI_STATE + 0x02U) & 0x80U, 0U);
    CHECK_EQ("bad_cfg_misfire_rel_req", *u8p(RI_STATE + 0x2AU), 1U);

    /* Invalid global q_max > 217 and invalid slot target_rpm < 32 fail validation. */
    write_valid_config(0x03U);
    *u8p(RI_CONFIG_ADDR + 0x06U) = 220U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("bad_qmax_abort", *u8p(RI_STATE + 0x01U), 1U);

    write_valid_config(0x03U);
    *u16p(RI_CONFIG_ADDR + 0x10U) = 31U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("bad_slot_rpm_abort", *u8p(RI_STATE + 0x01U), 1U);

    /* 2. IDLE activation denials: MODE_OFF (2), SLOT_DISABLED (3), ASCD_MAIN_ON (4), RL_NOT_IDLE (5). */
    invoke_r0(RI_STARTUP_WRAPPER);
    write_valid_config(0x00U); /* enabled_maps == 0 -> MODE_OFF */
    setup_safe_stationary_inputs();
    *u8p(ASCD_BTN_BYTE) = 0x10U;
    for (i = 0; i < 50U; i++) invoke_r0(RI_ENGINE);
    CHECK_EQ("deny_mode_off", *u8p(RI_STATE + 0x01U), 2U);
    CHECK_EQ("deny_mode_off_flash", *u8p(RI_STATE + 0x1DU), 1U);
    *u8p(ASCD_BTN_BYTE) = 0x00U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("deny_mode_off_flash_cleared", *u8p(RI_STATE + 0x1DU), 0U);

    invoke_r0(RI_STARTUP_WRAPPER);
    write_valid_config(0x1EU); /* Map 1 disabled, Maps 2..5 enabled */
    setup_safe_stationary_inputs(); /* MS_STATE = 0 (Map 1) */
    hold_toggle();
    CHECK_EQ("deny_slot_disabled", *u8p(RI_STATE + 0x01U), 3U);

    /* MS_STATE = 1 (0-based Map 2) activates with enabled_maps = 0x1E, and
     * MS_STATE = 4 (0-based Map 5) selects slot 4; MS_STATE = 5 fails closed. */
    invoke_r0(RI_STARTUP_WRAPPER);
    write_valid_config(0x1EU);
    setup_safe_stationary_inputs();
    *u8p(MS_STATE) = 1U; /* Map 2 */
    hold_toggle();
    CHECK_EQ("map2_0based_active", *u8p(RI_STATE + 0x00U), 1U);
    CHECK_EQ("map2_0based_slot", *u8p(RI_STATE + 0x03U), 1U);
    *u8p(MS_STATE) = 4U; /* Map 5 */
    invoke_r0(RI_ENGINE);
    CHECK_EQ("map5_0based_slot", *u8p(RI_STATE + 0x03U), 4U);
    *u8p(MS_STATE) = 5U; /* Out of range -> SLOT_DISABLED */
    invoke_r0(RI_ENGINE);
    CHECK_EQ("map_oor_abort", *u8p(RI_STATE + 0x01U), 3U);

    invoke_r0(RI_STARTUP_WRAPPER);
    write_valid_config(0x03U);
    setup_safe_stationary_inputs();
    *u8p(ASCD_MAIN_BYTE) = 0x80U; /* ASCD MAIN ON (bit 7) */
    invoke_r0(RI_ENGINE);
    CHECK_EQ("ascd_main_flag_set", (*u8p(RI_STATE + 0x02U) & 0x02U), 0U);
    *u8p(ASCD_MAIN_BYTE) = 0x00U;
    *u8p(RL_STATE) = 1U; /* RL active */
    invoke_r0(RI_ENGINE);
    CHECK_EQ("rl_not_idle_stays_idle", *u8p(RI_STATE + 0x00U), 0U);

    /* Direct gate checks when already ACTIVE -> ASCD_MAIN_ON (4) and RL_NOT_IDLE (5). */
    invoke_r0(RI_STARTUP_WRAPPER);
    write_valid_config(0x03U);
    setup_safe_stationary_inputs();
    hold_toggle();
    *u8p(ASCD_MAIN_BYTE) = 0x80U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("active_abort_ascd_main", *u8p(RI_STATE + 0x01U), 4U);

    invoke_r0(RI_STARTUP_WRAPPER);
    write_valid_config(0x03U);
    setup_safe_stationary_inputs();
    hold_toggle();
    *u8p(RL_STATE) = 1U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("active_abort_rl", *u8p(RI_STATE + 0x01U), 5U);

    /* 3. Hold while rearm_timer > 0 -> denied with ABORT_REARM_ACTIVE (15). */
    invoke_r0(RI_STARTUP_WRAPPER);
    write_valid_config(0x03U);
    setup_safe_stationary_inputs();
    *u16p(RI_STATE + 0x16U) = 80U;
    *u8p(ASCD_BTN_BYTE) = 0x10U;
    for (i = 0; i < 50U; i++) invoke_r0(RI_ENGINE);
    CHECK_EQ("rearm_denied_abort", *u8p(RI_STATE + 0x01U), 15U);
    CHECK_EQ("rearm_denied_flash", *u8p(RI_STATE + 0x1DU), 1U);
    *u8p(ASCD_BTN_BYTE) = 0x00U;
    invoke_r0(RI_ENGINE);

    /* 4. ACTIVE mode end-to-end: toggle ON, PI saturation + anti-windup + negative error,
     *    live slot change with air ramp-down and menu arbitration, toggle OFF -> RAMP_OUT
     *    -> COOLDOWN waiting for misfire release -> IDLE. */
    invoke_r0(RI_STARTUP_WRAPPER);
    write_valid_config(0x03U); /* Maps 1 & 2 enabled */
    /* Slot 2 has lower air_add (60) than Slot 1 (120) to exercise live air ramp-down. */
    *u16p(RI_CONFIG_ADDR + 0x10U + 6U + 2U) = 60U;
    setup_safe_stationary_inputs();
    *u16p(RPM_WORD) = 150U; /* large positive error -> saturates PI and triggers anti-windup */
    hold_toggle();
    CHECK_EQ("act_phase", *u8p(RI_STATE + 0x00U), 1U);
    CHECK_EQ("act_cut_on", *u8p(RI_STATE + 0x04U), 1U);
    CHECK_EQ("act_ign_on", *u8p(RI_STATE + 0x08U), 1U);
    CHECK_EQ("act_ign_cmd", *u8p(RI_STATE + 0x09U), 100U);
    CHECK_EQ("act_trim_on", *u8p(RI_STATE + 0x07U), 1U);
    CHECK_EQ("act_misfire_02", *u8p(MISFIRE_LATCH_BYTE), 0x02U);
    CHECK_EQ("act_p0507_reloaded", *u8p(P0507_TIMER_BYTE), *u8p(P0507_RELOAD_ROM));
    CHECK_EQ("act_p0506_reloaded", *u8p(P0506_TIMER_BYTE), *u8p(P0507_RELOAD_ROM));
    CHECK_EQ("act_mil_armed", *u16p(RI_STATE + 0x1AU) > 0U, 1U);

    for (i = 0; i < 40U; i++) invoke_r0(RI_ENGINE);
    CHECK_EQ("act_air_target_120", *u16p(RI_STATE + 0x0AU), 120U);
    CHECK_EQ("act_q_saturated", *u8p(RI_STATE + 0x05U), 192U);

    /* Drop RPM below target (32 = 400 RPM floor still allowed!) -> negative error drives q down to 0 and triggers low-side anti-windup. */
    *u16p(RPM_WORD) = 32U;
    for (i = 0; i < 30U; i++) invoke_r0(RI_ENGINE);
    CHECK_EQ("act_q_zero_after_low_rpm", *u8p(RI_STATE + 0x05U), 0U);
    CHECK_EQ("act_i_held_by_antiwindup", *u32p(RI_STATE + 0x10U) > 0U, 1U);
    /* Reset integrator near 0 with kp=0 and negative error -> clamps candidate integrator to 0 and stores 0. */
    *u16p(RI_CONFIG_ADDR + 0x08U) = 0U;
    *u32p(RI_STATE + 0x10U) = 4U;
    *u16p(RPM_WORD) = 55U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("act_i_clamped_zero", *u32p(RI_STATE + 0x10U), 0U);
    *u16p(RI_CONFIG_ADDR + 0x08U) = 32U;
    *u16p(RPM_WORD) = 104U;

    /* Open Map Switching menu on Map 2 (0-based 1) & hold RESUME/ACCEL: RI stays on slot 0. */
    *u8p(CF_RAM + 0x0AU) = 1U;
    *u8p(MS_STATE) = 1U;
    *u8p(ASCD_BTN_BYTE) = 0x10U;
    for (i = 0; i < 60U; i++) invoke_r0(RI_ENGINE);
    CHECK_EQ("menu_holds_slot0", *u8p(RI_STATE + 0x03U), 0U);
    CHECK_EQ("menu_stays_active", *u8p(RI_STATE + 0x00U), 1U);

    /* Close menu on enabled slot 2 -> smooth live transition to slot 1 (air_add 120 -> 60). */
    *u8p(ASCD_BTN_BYTE) = 0x00U;
    *u8p(CF_RAM + 0x0AU) = 0U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("live_switch_slot1", *u8p(RI_STATE + 0x03U), 1U);
    CHECK_EQ("live_switch_rpm", *u16p(RI_STATE + 0x0CU), 88U);
    CHECK_EQ("live_switch_ign", *u8p(RI_STATE + 0x09U), 95U);
    for (i = 0; i < 12U; i++) invoke_r0(RI_ENGINE);
    CHECK_EQ("live_switch_air_ramped_60", *u16p(RI_STATE + 0x0AU), 60U);

    /* Toggle OFF -> immediate cut=0, ign=0, RAMP_OUT -> COOLDOWN -> wait on misfire -> IDLE. */
    hold_toggle();
    CHECK_EQ("off_phase_rampout", *u8p(RI_STATE + 0x00U), 2U);
    CHECK_EQ("off_abort_user", *u8p(RI_STATE + 0x01U), 14U);
    CHECK_EQ("off_cut_zero", *u8p(RI_STATE + 0x04U), 0U);
    CHECK_EQ("off_ign_zero", *u8p(RI_STATE + 0x08U), 0U);
    CHECK_EQ("off_misfire_req", *u8p(RI_STATE + 0x2AU), 1U);

    for (i = 0; i < 12U; i++) invoke_r0(RI_ENGINE);
    CHECK_EQ("cd_phase", *u8p(RI_STATE + 0x00U), 3U);
    CHECK_EQ("cd_air_zero", *u16p(RI_STATE + 0x0AU), 0U);

    /* Let cooldown_timer (150 ticks) expire BEFORE ISR releases misfire -> stays in COOLDOWN with trims frozen. */
    for (i = 0; i < 155U; i++) invoke_r0(RI_ENGINE);
    CHECK_EQ("cd_waits_for_misfire", *u8p(RI_STATE + 0x00U), 3U);
    CHECK_EQ("cd_holds_trim_freeze", *u8p(RI_STATE + 0x07U), 1U);

    /* Run 14 quiet injection events to release 0x02 misfire latch. */
    for (i = 0; i < 14U; i++) {
        *u8p(PENDING_INJ_MASK) = (uint8_t)(1U << (i % 6U));
        invoke_r4(RI_INJECTOR_HOOK, 2U);
    }
    CHECK_EQ("cd_misfire_released", *u8p(MISFIRE_LATCH_BYTE), 0x00U);

    invoke_r0(RI_ENGINE);
    CHECK_EQ("returned_idle", *u8p(RI_STATE + 0x00U), 0U);
    CHECK_EQ("trims_restored", *u8p(RI_STATE + 0x07U), 0U);

    /* 5. Gate violations: NOT_PN (discrete + AT D/R/transition/fallback), BRAKE_PRESSED, PEDAL_PRESSED, NOT_STATIONARY, RPM_LOW (<32), RPM_HIGH (>240), ECU_FAULT. */
    {
        uint32_t g;
        for (g = 0; g < 12U; g++) {
            invoke_r0(RI_STARTUP_WRAPPER);
            write_valid_config(0x03U);
            setup_safe_stationary_inputs();
            hold_toggle();
            CHECK_EQ("gate_setup_active", *u8p(RI_STATE + 0x00U), 1U);
            if (g == 0U) { *u8p(PN_SWITCH_BYTE) = 0x02U; invoke_r0(RI_ENGINE); CHECK_EQ("gate_not_pn_pin", *u8p(RI_STATE + 0x01U), 10U); }
            if (g == 1U) { *u8p(BRAKE_BYTE) = 0x80U; invoke_r0(RI_ENGINE); CHECK_EQ("gate_brake", *u8p(RI_STATE + 0x01U), 9U); }
            if (g == 2U) { *u16p(APP1_WORD) = 300U; invoke_r0(RI_ENGINE); CHECK_EQ("gate_pedal", *u8p(RI_STATE + 0x01U), 8U); }
            if (g == 3U) { *u16p(CF_RAM + 0x02U) = 5U; invoke_r0(RI_ENGINE); CHECK_EQ("gate_moving", *u8p(RI_STATE + 0x01U), 7U); }
            if (g == 4U) { *u16p(RPM_WORD) = 31U; invoke_r0(RI_ENGINE); CHECK_EQ("gate_rpm_low", *u8p(RI_STATE + 0x01U), 11U); }
            if (g == 5U) { *u16p(RPM_WORD) = 241U; invoke_r0(RI_ENGINE); CHECK_EQ("gate_rpm_high", *u8p(RI_STATE + 0x01U), 12U); }
            if (g == 6U) { *u8p(APC_MODE_BYTE) = 0x40U; invoke_r0(RI_ENGINE); CHECK_EQ("gate_p0335", *u8p(RI_STATE + 0x01U), 13U); }
            if (g == 7U) { *u8p(TCM_TARGET_GEAR) = 0x01U; *u8p(TCM_CURRENT_GEAR) = 0x01U; invoke_r0(RI_ENGINE); CHECK_EQ("gate_not_pn_at_d", *u8p(RI_STATE + 0x01U), 10U); }
            if (g == 8U) { *u8p(TCM_TARGET_GEAR) = 0x09U; *u8p(TCM_CURRENT_GEAR) = 0x09U; invoke_r0(RI_ENGINE); CHECK_EQ("gate_not_pn_at_r", *u8p(RI_STATE + 0x01U), 10U); }
            if (g == 9U) { *u8p(TCM_TARGET_GEAR) = 0x01U; invoke_r0(RI_ENGINE); CHECK_EQ("gate_not_pn_at_target", *u8p(RI_STATE + 0x01U), 10U); }
            if (g == 10U) { *u8p(TCM_CURRENT_GEAR) = 0x01U; invoke_r0(RI_ENGINE); CHECK_EQ("gate_not_pn_at_current", *u8p(RI_STATE + 0x01U), 10U); }
            if (g == 11U) { *u8p(TCM_TARGET_GEAR) = 0x00U; *u8p(TCM_CURRENT_GEAR) = 0x00U; invoke_r0(RI_ENGINE); CHECK_EQ("gate_not_pn_tcm_fallback", *u8p(RI_STATE + 0x01U), 10U); }
            CHECK_EQ("gate_forced_rampout", *u8p(RI_STATE + 0x00U), 2U);
            CHECK_EQ("gate_cut_zero", *u8p(RI_STATE + 0x04U), 0U);
        }
        /* Entry refusal in D and R with discrete pin clear (5AT reproduction). */
        invoke_r0(RI_STARTUP_WRAPPER);
        write_valid_config(0x03U);
        setup_safe_stationary_inputs();
        *u8p(TCM_TARGET_GEAR) = 0x01U;
        *u8p(TCM_CURRENT_GEAR) = 0x01U;
        hold_toggle();
        CHECK_EQ("refuse_at_d_phase", *u8p(RI_STATE + 0x00U), 0U);
        CHECK_EQ("refuse_at_d_reason", *u8p(RI_STATE + 0x01U), 10U);
        *u8p(TCM_TARGET_GEAR) = 0x09U;
        *u8p(TCM_CURRENT_GEAR) = 0x09U;
        hold_toggle();
        CHECK_EQ("refuse_at_r_phase", *u8p(RI_STATE + 0x00U), 0U);
        CHECK_EQ("refuse_at_r_reason", *u8p(RI_STATE + 0x01U), 10U);
    }

    /* 6. Corrupt phase fails closed. */
    *u8p(RI_STATE + 0x00U) = 99U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("corrupt_phase_idle", *u8p(RI_STATE + 0x00U), 0U);
}

static void test_can_handoff_and_telemetry_mirror(void) {
    uint32_t i;

    /* 1. Invalid RICF config clears pending ri_can_cmd (+0x2B) and telemetry_status bit 6 (0x40). */
    invoke_r0(RI_STARTUP_WRAPPER);
    setup_safe_stationary_inputs();
    *u8p(RI_CONFIG_ADDR) = 0x00U;
    *u8p(RI_STATE + 0x2BU) = 2U;
    *u8p(TELEM_STATUS_BYTE) = 0x55U; /* bit 6 set + autostart/fault bits preserved */
    invoke_r0(RI_ENGINE);
    CHECK_EQ("can_badcfg_cmd_clr", *u8p(RI_STATE + 0x2BU), 0U);
    CHECK_EQ("can_badcfg_bit6_clr", *u8p(TELEM_STATUS_BYTE), 0x15U);

    /* 2. Valid RICF: CAN OFF (1) while IDLE is a clean no-op; invalid cmd (9) ignored. */
    invoke_r0(RI_STARTUP_WRAPPER);
    write_valid_config(0x03U);
    setup_safe_stationary_inputs();
    *u8p(TELEM_STATUS_BYTE) = 0x15U;
    *u8p(RI_STATE + 0x2BU) = 1U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("can_off_idle_noop", *u8p(RI_STATE + 0x00U), 0U);
    CHECK_EQ("can_off_idle_clr", *u8p(RI_STATE + 0x2BU), 0U);
    CHECK_EQ("can_idle_bit6_off", *u8p(TELEM_STATUS_BYTE), 0x15U);

    *u8p(RI_STATE + 0x2BU) = 9U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("can_inv_noop", *u8p(RI_STATE + 0x00U), 0U);

    /* 3. CAN ON (2) refused when menu_open / ASCD MAIN / RL non-idle (0xE0 mask). */
    *u8p(CF_RAM + 0x0AU) = 1U;
    *u8p(RI_STATE + 0x2BU) = 2U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("can_on_menu_blocked", *u8p(RI_STATE + 0x00U), 0U);
    *u8p(CF_RAM + 0x0AU) = 0U;

    /* 4. CAN ON (2) while stationary & safe -> enters ACTIVE and sets telemetry_status bit 6 (0x40). */
    *u8p(RI_STATE + 0x2BU) = 2U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("can_on_active", *u8p(RI_STATE + 0x00U), 1U);
    CHECK_EQ("can_on_bit6_set", *u8p(TELEM_STATUS_BYTE), 0x55U);

    /* CAN ON (2) while already ACTIVE is a no-op (stays ACTIVE, bit 6 stays set). */
    *u8p(RI_STATE + 0x2BU) = 2U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("can_on_again_active", *u8p(RI_STATE + 0x00U), 1U);
    CHECK_EQ("can_on_again_bit6", *u8p(TELEM_STATUS_BYTE), 0x55U);

    /* 5. CAN OFF (1) while ACTIVE -> transitions to RAMP_OUT (even with menu_open!) and clears bit 6. */
    *u8p(CF_RAM + 0x0AU) = 1U;
    *u8p(RI_STATE + 0x2BU) = 1U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("can_off_rampout", *u8p(RI_STATE + 0x00U), 2U);
    CHECK_EQ("can_off_abort_user", *u8p(RI_STATE + 0x01U), 14U);
    CHECK_EQ("can_off_bit6_clr", *u8p(TELEM_STATUS_BYTE), 0x15U);
    *u8p(CF_RAM + 0x0AU) = 0U;

    /* Return to IDLE and expire rearm_counter, then test CAN TOGGLE (3) ON -> OFF. */
    for (i = 0; i < 14U; i++) {
        *u8p(PENDING_INJ_MASK) = (uint8_t)(1U << (i % 6U));
        invoke_r4(RI_INJECTOR_HOOK, 2U);
    }
    for (i = 0; i < 200U; i++) invoke_r0(RI_ENGINE);
    CHECK_EQ("can_back_idle", *u8p(RI_STATE + 0x00U), 0U);

    *u8p(RI_STATE + 0x2BU) = 3U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("can_tog_on", *u8p(RI_STATE + 0x00U), 1U);
    CHECK_EQ("can_tog_bit6_set", *u8p(TELEM_STATUS_BYTE), 0x55U);

    *u8p(RI_STATE + 0x2BU) = 3U;
    invoke_r0(RI_ENGINE);
    CHECK_EQ("can_tog_off", *u8p(RI_STATE + 0x00U), 2U);
    CHECK_EQ("can_tog_bit6_clr", *u8p(TELEM_STATUS_BYTE), 0x15U);
}

int main(void) {
    test_wrappers();
    test_ignition_and_feedback();
    test_injector_rotator_and_misfire_release();
    test_engine_fsm_gates_and_pi();
    test_can_handoff_and_telemetry_mirror();
    printf("VQ_SH_ELF_ROTATIONAL_IDLE status=PASS checks=%lu\n",
           (unsigned long)checks_passed);
    return 0;
}
