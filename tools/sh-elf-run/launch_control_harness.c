#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

extern uint32_t invoke_r0(uint32_t entry);
extern uint32_t invoke_r4(uint32_t entry, uint32_t r4);
extern uint32_t invoke_r4_r0(uint32_t entry, uint32_t r4);
extern void invoke_r3_r5(uint32_t entry, uint32_t r3, uint32_t r5);

#define RAM_BASE 0x01000000u
#define R8(off)  (*(volatile uint8_t  *)(RAM_BASE + (off)))
#define R16(off) (*(volatile uint16_t *)(RAM_BASE + (off)))
#define S16(off) (*(volatile int16_t  *)(RAM_BASE + (off)))
#define R32(off) (*(volatile uint32_t *)(RAM_BASE + (off)))

#define ROM8(addr)  (*(volatile uint8_t  *)(uintptr_t)(addr))
#define ROM16(addr) (*(volatile uint16_t *)(uintptr_t)(addr))
#define ROM32(addr) (*(volatile uint32_t *)(uintptr_t)(addr))

/* Stock RAM addresses mapped to 0x0100xxxx */
#define RAM_COOLANT       0x1077u
#define RAM_SPEED         0x113Cu
#define RAM_RPM           0x11BCu
#define RAM_DWELL_MASK    0x13D1u
#define RAM_DWELL_STATE   0x13D2u
#define RAM_APC_OUTPUT    0x2022u
#define RAM_BRAKE_FLAGS   0x2451u
#define RAM_APC_MODE      0x24C9u
#define RAM_PEDAL         0x2672u
#define RAM_APP1          0x269Eu
#define RAM_APP2          0x26A2u
#define RAM_BUTTON        0x2A85u
#define RAM_TACH_1F9_HI   0x3AE1u
#define RAM_TACH_180_HI   0x3AFDu
#define RAM_FEEDBACK_551  0x3ADAu
#define RAM_SPEED_AGE     0x3B38u
#define RAM_SPEED_RAW_HI  0x3B3Du
#define RAM_SPEED_RAW_LO  0x3B3Eu
#define RAM_PORT_STATE    0x4185u
#define RAM_HCAN_STATE    0x4195u
#define RAM_ASCD_STATUS   0x41AEu
#define RAM_MISFIRE_LATCH 0x436Fu
#define RAM_OUTPUT_STATE  0x84EAu
#define RAM_SYNC_STATE    0x8501u
#define RAM_VETO_BYTE     0x8511u

/* Map Switching + MSCF v2 RAM and ROM config */
#define RAM_MS_INDEX      0x5D00u
#define RAM_MS_SEL_PHASE  0x5D01u
#define RAM_MS_SEL_COUNT  0x5D02u
#define RAM_MS_SEL_ELAP   0x5D03u
#define RAM_MS_FB_WORD    0x5D04u
#define RAM_CF_STAT_FLAGS 0x6000u
#define RAM_CF_STAT_AGE   0x6001u
#define RAM_CF_RAW_SPEED  0x6002u
#define RAM_CF_TACH_MODE  0x6006u
#define RAM_CF_MENU_PHASE 0x600Au
#define MSCF_CONFIG_ROM   0x000D6800u

/* Launch Control RAM: base 0x5D40, ext 0x6100, live_adjust 0x6120 */
#define LC_BASE 0x5D40u
#define LC_EXT  0x6100u
#define LC_ADJ  0x6120u

/* Launch Control code entries */
#define LC_PERIODIC      0x000D3860u
#define LC_SEL_ARBITER   0x000D3880u
#define LC_STARTUP       0x000D38A0u
#define LC_IGN_ADAPTER   0x000D3EA0u
#define LC_FEEDBACK_ARB  0x000D41E0u
#define LC_SPARK_CUT     0x000D60C0u
#define LC_TACH_180      0x000D9DC0u
#define LC_TACH_1F9      0x000D9DE0u
#define LC_VALIDATOR     0x000D9200u
#define LC_STATE_CHECK   0x000D9B00u
#define LC_STATE_CHECK_M 0x000D9B08u
#define LC_CONFIG_ROM    0x000D6320u
#define LC_EFF_ROM       0x000D6390u

/* Simulator stub log at 0x0100FE00 */
#define STUB_LOG 0xFE00u
#define STUB_PERIODIC_CALLS  R32(STUB_LOG + 0x00u)
#define STUB_MS_STARTUP      R32(STUB_LOG + 0x04u)
#define STUB_MS_SEL_CALLS    R32(STUB_LOG + 0x08u)
#define STUB_STOCK_ASCD      R32(STUB_LOG + 0x0Cu)
#define STUB_IGN_CONS_CALLS  R32(STUB_LOG + 0x10u)
#define STUB_IGN_CONS_R4     R32(STUB_LOG + 0x14u)
#define STUB_MS_FB_CALLS     R32(STUB_LOG + 0x18u)
#define STUB_LIM_COMMIT      R32(STUB_LOG + 0x1Cu)
#define STUB_LIM_COMMIT_R4   R32(STUB_LOG + 0x20u)
#define STUB_180_CALLS       R32(STUB_LOG + 0x24u)
#define STUB_1F9_CALLS       R32(STUB_LOG + 0x28u)

static unsigned checks = 0;

static void check(int cond, const char *msg, uint32_t got, uint32_t exp) {
    checks++;
    if (!cond) {
        printf("FAIL: %s (got=0x%08lx exp=0x%08lx)\n",
               msg, (unsigned long)got, (unsigned long)exp);
        exit(1);
    }
}

static void zero_ram(void) {
    for (uint32_t off = 0; off < 0x10000u; off += 4u) {
        R32(off) = 0u;
    }
}

static void seed_healthy_stock(void) {
    R8(RAM_MS_INDEX) = 1u; /* Map 2 */
    R8(RAM_MS_SEL_PHASE) = 0u;
    R8(RAM_MS_SEL_COUNT) = 0u;
    R8(RAM_MS_SEL_ELAP) = 0u;
    R32(RAM_MS_FB_WORD) = 0u;
    R8(RAM_CF_STAT_FLAGS) = 0x03u; /* observed | stationary_valid */
    R8(RAM_CF_STAT_AGE) = 1u;
    R16(RAM_CF_RAW_SPEED) = 0u;
    R8(RAM_CF_TACH_MODE) = 0u;
    R8(RAM_CF_MENU_PHASE) = 0u;

    R8(RAM_COOLANT) = 135u;
    R16(RAM_SPEED) = 0u;
    R8(RAM_SPEED_RAW_HI) = 0u;
    R8(RAM_SPEED_RAW_LO) = 0u;
    R8(RAM_SPEED_AGE) = 1u;
    R8(RAM_HCAN_STATE) = 0x01u;
    R8(RAM_PORT_STATE) = 0x80u;
    R8(RAM_ASCD_STATUS) = 0x00u;
    R8(RAM_BUTTON) = 0x20u;
    R8(RAM_BRAKE_FLAGS) = 0x00u;
    R16(RAM_RPM) = 60u;     /* 750 RPM */
    R16(RAM_PEDAL) = 0u;
    R16(RAM_APP1) = 100u;   /* <= app_release_max (260) */
    R16(RAM_APP2) = 100u;
    R8(RAM_APC_MODE) = 0x00u;
    R8(RAM_SYNC_STATE) = 0x80u;
    R8(RAM_OUTPUT_STATE) = 0x80u;
    R8(RAM_VETO_BYTE) = 0x00u;
    R8(RAM_DWELL_MASK) = 0x01u;
    R8(RAM_DWELL_STATE) = 0x00u;
    R8(RAM_MISFIRE_LATCH) = 0x00u;
    R8(RAM_FEEDBACK_551) = 0x02u;
}

static void reset_clean_idle(void) {
    zero_ram();
    invoke_r0(LC_STARTUP);
    seed_healthy_stock();
}

static uint16_t read_be16_ram(uint32_t off) {
    return (uint16_t)(((uint16_t)R8(off) << 8) | R8(off + 1u));
}

static void write_be16_ram(uint32_t off, uint16_t val) {
    R8(off) = (uint8_t)(val >> 8);
    R8(off + 1u) = (uint8_t)(val & 0xFFu);
}

static void step_tick(void) {
    invoke_r0(LC_PERIODIC);
}

static uint8_t step_ign(uint8_t stock_cmd) {
    R8(RAM_APC_OUTPUT) = stock_cmd;
    uint32_t out = invoke_r4(LC_IGN_ADAPTER, stock_cmd);
    check((uint8_t)STUB_IGN_CONS_R4 == R8(RAM_APC_OUTPUT),
          "ignition_adapter stores effective cmd to apc_output",
          R8(RAM_APC_OUTPUT), STUB_IGN_CONS_R4);
    return (uint8_t)out;
}

static uint8_t step_spark_cut(uint8_t cyl_mask) {
    R8(RAM_DWELL_MASK) = cyl_mask;
    R8(RAM_VETO_BYTE) = 0x00u;
    /* invoke_r4 enters with r0 = LC_SPARK_CUT != 0 so tail-called 0x00021CE0 divides cleanly. */
    invoke_r4(LC_SPARK_CUT, 1u);
    return (uint8_t)((R8(RAM_VETO_BYTE) & 0x80u) != 0u);
}

static void save_rom(uint32_t addr, uint8_t *buf, uint32_t len) {
    for (uint32_t i = 0; i < len; i++) buf[i] = ROM8(addr + i);
}

static void restore_rom(uint32_t addr, const uint8_t *buf, uint32_t len) {
    for (uint32_t i = 0; i < len; i++) ROM8(addr + i) = buf[i];
}

/* -------------------------------------------------------------------------
 * Section A: Full validator coverage (every field bound + E[0..40] bounds)
 * ------------------------------------------------------------------------- */
static void test_validator_exhaustive(void) {
    uint8_t cfg_orig[110];
    uint8_t eff_orig[82];
    save_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig));
    save_rom(LC_EFF_ROM, eff_orig, sizeof(eff_orig));

    check(invoke_r0(LC_VALIDATOR) == 3u, "valid LCCF v1 + stock E returns 3",
          invoke_r0(LC_VALIDATOR), 3u);

    /* Helper macro: mutate 1 byte/word/long, expect return code, restore. */
    #define MUT8(off, val, exp, msg) do { \
        ROM8(LC_CONFIG_ROM + (off)) = (uint8_t)(val); \
        uint32_t r = invoke_r0(LC_VALIDATOR); \
        restore_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig)); \
        check(r == (exp), (msg), r, (exp)); \
    } while (0)
    #define MUT16(off, val, exp, msg) do { \
        ROM16(LC_CONFIG_ROM + (off)) = (uint16_t)(val); \
        uint32_t r = invoke_r0(LC_VALIDATOR); \
        restore_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig)); \
        check(r == (exp), (msg), r, (exp)); \
    } while (0)
    #define MUT32(off, val, exp, msg) do { \
        ROM32(LC_CONFIG_ROM + (off)) = (uint32_t)(val); \
        uint32_t r = invoke_r0(LC_VALIDATOR); \
        restore_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig)); \
        check(r == (exp), (msg), r, (exp)); \
    } while (0)

    MUT32(0x00, 0x524C4346u, 0u, "val: bad magic rejected");
    MUT8(0x04, 2u, 0u, "val: schema_version != 1 rejected");
    MUT8(0x05, 0x20u, 0u, "val: stationary_enable_mask bit5 rejected");
    MUT8(0x06, 0x20u, 0u, "val: rolling_enable_mask bit5 rejected");
    ROM8(LC_CONFIG_ROM + 0x07) = 200u;
    ROM8(LC_CONFIG_ROM + 0x08) = 100u;
    {
        uint32_t r = invoke_r0(LC_VALIDATOR);
        restore_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig));
        check(r == 0u, "val: coolant_min > coolant_max rejected", r, 0u);
    }

    MUT8(0x09, 0u, 0u, "val: speed_frame_age_limit == 0 rejected");
    MUT8(0x09, 255u, 0u, "val: speed_frame_age_limit == 255 rejected");
    MUT16(0x0A, 0u, 0u, "val: stationary_max_speed == 0 rejected");
    MUT16(0x0C, 10u, 0u, "val: rolling_min_speed < stationary_max_speed rejected");
    MUT16(0x0E, 0u, 3u, "val: rolling_max_speed == 0 (unbounded) accepted");
    MUT16(0x0E, 100u, 0u, "val: rolling_max_speed < rolling_min_speed rejected");
    MUT16(0x10, 0u, 0u, "val: min_rpm_native == 0 rejected");
    MUT16(0x12, 0u, 0u, "val: stationary_min_pedal == 0 rejected");
    MUT16(0x16, 0x8000u, 0u, "val: stationary_trim_band negative rejected");
    MUT16(0x18, 0x8000u, 0u, "val: rpm_step_native negative rejected");
    MUT16(0x1A, 40u, 0u, "val: live_rpm_min <= min_rpm_native rejected");
    MUT16(0x1C, 140u, 0u, "val: live_rpm_max < live_rpm_min rejected");
    MUT16(0x1C, 656u, 0u, "val: live_rpm_max > 655 rejected");
    MUT8(0x20, 0u, 0u, "val: window_width == 0 rejected");
    MUT16(0x22, 0u, 0u, "val: u_rate_limit == 0 rejected");
    MUT16(0x22, 1001u, 0u, "val: u_rate_limit > 1000 rejected");
    MUT16(0x24, 1001u, 0u, "val: integrator_limit > 1000 rejected");
    MUT8(0x26, 0u, 0u, "val: abort_above == 0 rejected");
    MUT16(0x1E, (uint16_t)-150, 0u, "val: target_speed_offset <= -abort_above rejected");
    MUT8(0x27, 0u, 0u, "val: abort_below == 0 rejected");
    MUT16(0x1E, 100u, 0u, "val: target_speed_offset >= abort_below rejected");
    MUT16(0x28, 0u, 0u, "val: stationary_timeout == 0 rejected");
    MUT16(0x2A, 0u, 0u, "val: rolling_timeout == 0 rejected");
    MUT16(0x2C, 0u, 0u, "val: rearm_ticks == 0 rejected");
    MUT16(0x2E, 0x1234u, 0u, "val: head_sentinel mismatch rejected");
    MUT16(0x6C, 0x1234u, 0u, "val: tail_sentinel mismatch rejected");

    /* Slot field bounds (slot 0 at +0x30) */
    MUT16(0x30, 143u, 0u, "val: slot stationary_rpm < live_rpm_min rejected");
    MUT16(0x30, 441u, 0u, "val: slot stationary_rpm > live_rpm_max rejected");
    MUT16(0x32, 104u, 0u, "val: slot soft_width >= live_rpm_min - min_rpm rejected");
    MUT16(0x34, 0x8000u, 0u, "val: slot rolling_ki negative rejected");
    MUT8(0x36, 41u, 0u, "val: slot stationary_trim > 40 rejected");
    MUT8(0x37, 41u, 0u, "val: slot rolling_trim > 40 rejected");
    MUT8(0x38, 121u, 0u, "val: slot floor_command > 120 rejected");
    MUT8(0x39, 1u, 0u, "val: slot reserved_09 != 0 rejected");
    MUT16(0x3A, 1u, 0u, "val: slot reserved_0a != 0 rejected");

    /* Efficiency table E[0..40] invalid returns 1 (config valid, eff invalid) */
    ROM16(LC_EFF_ROM + 0x00u) = 999u;
    check(invoke_r0(LC_VALIDATOR) == 1u, "val: E[0] != 1000 returns 1",
          invoke_r0(LC_VALIDATOR), 1u);
    restore_rom(LC_EFF_ROM, eff_orig, sizeof(eff_orig));

    ROM16(LC_EFF_ROM + 0x02u) = 0u;
    check(invoke_r0(LC_VALIDATOR) == 1u, "val: E[1] == 0 returns 1",
          invoke_r0(LC_VALIDATOR), 1u);
    restore_rom(LC_EFF_ROM, eff_orig, sizeof(eff_orig));

    ROM16(LC_EFF_ROM + 0x04u) = 1001u;
    check(invoke_r0(LC_VALIDATOR) == 1u, "val: E[2] > 1000 returns 1",
          invoke_r0(LC_VALIDATOR), 1u);
    restore_rom(LC_EFF_ROM, eff_orig, sizeof(eff_orig));

    #undef MUT8
    #undef MUT16
    #undef MUT32
}

/* -------------------------------------------------------------------------
 * Section B: Full state_check coverage (every structural invariant)
 * ------------------------------------------------------------------------- */
static void assert_corrupt_detected(const char *msg) {
    uint32_t prev_commit = STUB_LIM_COMMIT;
    step_tick();
    check(R8(LC_BASE + 0x00u) == 2u && R8(LC_BASE + 0x01u) == 16u,
          msg, ((uint32_t)R8(LC_BASE) << 8) | R8(LC_BASE + 0x01u), 0x0210u);
    check(STUB_LIM_COMMIT == prev_commit + 1u && STUB_LIM_COMMIT_R4 == 0u,
          "state_check corruption commits Map 1", STUB_LIM_COMMIT, prev_commit + 1u);
}

static void test_state_check_exhaustive(void) {
    /* 1. IDLE corruptions */
    reset_clean_idle(); R8(LC_BASE + 0x00u) = 3u;
    assert_corrupt_detected("sc: phase > 2");

    reset_clean_idle(); R8(LC_BASE + 0x01u) = 27u;
    assert_corrupt_detected("sc: abort_reason > 26");

    /* H1 regression: base+0x1F (reset_phase) > 3 must recover cleanly to 0 so
     * subsequent ticks do not loop STATE_CORRUPT while RPM == 0. */
    reset_clean_idle(); R8(LC_BASE + 0x1Fu) = 4u;
    assert_corrupt_detected("sc: reset_phase > 3 detected");
    check(R8(LC_BASE + 0x1Fu) == 0u, "sc: STATE_CORRUPT clears base+0x1F (reset_phase)",
          R8(LC_BASE + 0x1Fu), 0u);
    {
        uint32_t prev_commit = STUB_LIM_COMMIT;
        step_tick();
        check(STUB_LIM_COMMIT == prev_commit && R8(LC_BASE + 0x00u) == 2u && R16(LC_BASE + 0x08u) == 1u,
              "sc: post-recovery tick stays in COOLDOWN without repeat STATE_CORRUPT",
              STUB_LIM_COMMIT, prev_commit);
    }

    reset_clean_idle(); R8(LC_EXT + 0x0Bu) = 2u;
    assert_corrupt_detected("sc: ext.actuation_ready > 1");

    reset_clean_idle(); R8(LC_BASE + 0x05u) = 1u; R8(LC_EXT + 0x00u) = 0u;
    assert_corrupt_detected("sc: base.branch != ext.branch");

    reset_clean_idle(); R16(LC_BASE + 0x02u) = 0x8000u;
    assert_corrupt_detected("sc: flags bit15 assigned");

    reset_clean_idle(); R16(LC_ADJ + 0x0Au) = 196u;
    assert_corrupt_detected("sc: tach_display_timer > 195");

    reset_clean_idle(); R16(LC_ADJ + 0x0Cu) = 656u;
    assert_corrupt_detected("sc: tach_display_rpm > 655");

    reset_clean_idle(); R8(LC_ADJ + 0x10u) = 1u;
    assert_corrupt_detected("sc: live_adjust reserved tail nonzero");

    reset_clean_idle(); R16(LC_BASE + 0x0Eu) = 1001u;
    assert_corrupt_detected("sc: u > 1000");

    reset_clean_idle(); R16(LC_BASE + 0x16u) = 1001u;
    assert_corrupt_detected("sc: command > 1000");

    reset_clean_idle(); R16(LC_BASE + 0x1Au) = 1001u;
    assert_corrupt_detected("sc: q > 1000");

    reset_clean_idle(); R16(LC_EXT + 0x16u) = 1001u;
    assert_corrupt_detected("sc: law_output > 1000");

    reset_clean_idle(); R16(LC_EXT + 0x0Cu) = 0u;
    assert_corrupt_detected("sc: applied_efficiency == 0");

    reset_clean_idle(); R8(LC_EXT + 0x08u) = 80u; R8(LC_EXT + 0x09u) = 90u; R8(LC_EXT + 0x0Au) = 5u;
    assert_corrupt_detected("sc: effective - stock != applied_trim");

    reset_clean_idle(); R16(LC_BASE + 0x1Au) = 10u; /* ready=0 but q!=0 */
    assert_corrupt_detected("sc: !ready && q != 0");

    reset_clean_idle(); R8(LC_EXT + 0x0Bu) = 1u; /* ready=1 in IDLE */
    assert_corrupt_detected("sc: ready=1 in IDLE");

    reset_clean_idle(); R8(LC_BASE + 0x05u) = 1u; R8(LC_EXT + 0x00u) = 1u;
    assert_corrupt_detected("sc: IDLE with nonzero branch");

    reset_clean_idle(); R16(LC_EXT + 0x0Cu) = 1000u; R16(LC_EXT + 0x0Eu) = 999u;
    assert_corrupt_detected("sc: wire_efficiency view mismatch");

    reset_clean_idle(); R16(LC_EXT + 0x1Eu) = 0x1234u;
    assert_corrupt_detected("sc: status view mismatch");

    /* 2. COOLDOWN with negative rearm_ticks */
    reset_clean_idle();
    R8(LC_BASE + 0x00u) = 2u;
    R16(LC_BASE + 0x08u) = 0x8000u;
    assert_corrupt_detected("sc: COOLDOWN negative rearm_ticks");

    /* 3. ACTIVE corruptions (ready+branch=0, wrong q, rearm!=0, neg run_ticks, branch=0) */
    reset_clean_idle();
    R8(RAM_BRAKE_FLAGS) = 0x80u; R16(RAM_RPM) = 300u; R16(RAM_PEDAL) = 150u;
    R16(RAM_APP1) = 800u; R16(RAM_APP2) = 800u;
    step_tick();
    step_ign(80u); /* ready = 1 */
    check(R8(LC_BASE) == 1u && R8(LC_EXT + 0x0Bu) == 1u, "sc setup: active stationary ready", R8(LC_EXT + 0x0Bu), 1u);

    uint8_t saved_base[44], saved_ext[32];
    for (uint32_t i = 0; i < 44u; i++) saved_base[i] = R8(LC_BASE + i);
    for (uint32_t i = 0; i < 32u; i++) saved_ext[i] = R8(LC_EXT + i);
    #define RESTORE_ACT() do { \
        for (uint32_t i = 0; i < 44u; i++) R8(LC_BASE + i) = saved_base[i]; \
        for (uint32_t i = 0; i < 32u; i++) R8(LC_EXT + i) = saved_ext[i]; \
    } while (0)

    R8(LC_BASE + 0x05u) = 0u; R8(LC_EXT + 0x00u) = 0u;
    assert_corrupt_detected("sc: ready=1 with branch=0");

    RESTORE_ACT(); R16(LC_BASE + 0x1Au) = 123u; /* mismatch vs lc_q */
    assert_corrupt_detected("sc: ready=1 with mismatched q");

    RESTORE_ACT(); R8(LC_EXT + 0x0Bu) = 0u; R16(LC_BASE + 0x1Au) = 0u; R16(LC_BASE + 0x08u) = 1u;
    assert_corrupt_detected("sc: ACTIVE with nonzero rearm_ticks");

    RESTORE_ACT(); R8(LC_EXT + 0x0Bu) = 0u; R16(LC_BASE + 0x1Au) = 0u; R16(LC_BASE + 0x06u) = 0x8000u;
    assert_corrupt_detected("sc: ACTIVE with negative run_ticks");

    RESTORE_ACT(); R8(LC_EXT + 0x0Bu) = 0u; R16(LC_BASE + 0x1Au) = 0u;
    R8(LC_BASE + 0x05u) = 0u; R8(LC_EXT + 0x00u) = 0u;
    assert_corrupt_detected("sc: ACTIVE with branch=0");

    /* Stationary-specific invariants */
    RESTORE_ACT(); R8(LC_EXT + 0x0Bu) = 0u; R16(LC_BASE + 0x1Au) = 0u; R16(LC_BASE + 0x14u) = 0u;
    assert_corrupt_detected("sc: STATIONARY target_rpm == 0");

    RESTORE_ACT(); R8(LC_EXT + 0x0Bu) = 0u; R16(LC_BASE + 0x1Au) = 0u; R16(LC_BASE + 0x14u) = 656u;
    assert_corrupt_detected("sc: STATIONARY target_rpm > 655");

    RESTORE_ACT(); R8(LC_EXT + 0x0Bu) = 0u; R16(LC_BASE + 0x1Au) = 0u; R16(LC_EXT + 0x1Cu) = 300u;
    assert_corrupt_detected("sc: STATIONARY target_rpm != ext.target");

    RESTORE_ACT(); R8(LC_EXT + 0x0Bu) = 0u; R16(LC_BASE + 0x1Au) = 0u; R16(LC_BASE + 0x0Cu) = 500u;
    assert_corrupt_detected("sc: STATIONARY nonzero target_speed");

    RESTORE_ACT(); R8(LC_EXT + 0x0Bu) = 0u; R16(LC_BASE + 0x1Au) = 0u; R16(LC_EXT + 0x02u) = 99u;
    assert_corrupt_detected("sc: STATIONARY rpm_error mismatch");

    /* Rolling-specific invariants */
    reset_clean_idle();
    R8(RAM_CF_STAT_FLAGS) = 0x01u;
    R16(RAM_SPEED) = 500u; R8(RAM_SPEED_RAW_HI) = 0x13u; R8(RAM_SPEED_RAW_LO) = 0x88u;
    R16(RAM_RPM) = 280u; R16(RAM_PEDAL) = 150u; R8(RAM_BUTTON) = 0x02u;
    step_tick();
    check(R8(LC_BASE) == 1u && R8(LC_BASE + 0x05u) == 2u, "sc setup: active rolling", R8(LC_BASE + 0x05u), 2u);
    for (uint32_t i = 0; i < 44u; i++) saved_base[i] = R8(LC_BASE + i);
    for (uint32_t i = 0; i < 32u; i++) saved_ext[i] = R8(LC_EXT + i);

    S16(LC_BASE + 0x12u) = 10; /* positive integrator MUST be rejected */
    assert_corrupt_detected("sc: ROLLING positive integrator rejected");

    RESTORE_ACT(); R16(LC_EXT + 0x1Cu) = 499u;
    assert_corrupt_detected("sc: ROLLING target_speed != ext.target");

    RESTORE_ACT(); R16(LC_BASE + 0x14u) = 320u;
    assert_corrupt_detected("sc: ROLLING nonzero target_rpm");

    RESTORE_ACT(); S16(LC_EXT + 0x02u) = 99;
    assert_corrupt_detected("sc: ROLLING speed_error mismatch");

    RESTORE_ACT(); R16(LC_EXT + 0x16u) = 500u;
    assert_corrupt_detected("sc: ROLLING law_output != u");

    #undef RESTORE_ACT
}

/* -------------------------------------------------------------------------
 * Section C: Live adjustment clamps, timer expiry, guards, and tach guards
 * ------------------------------------------------------------------------- */
static void test_live_adjust_and_tach_exhaustive(void) {
    uint8_t cfg_orig[110];
    uint8_t mscf_orig[32];
    save_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig));
    save_rom(MSCF_CONFIG_ROM, mscf_orig, sizeof(mscf_orig));

    /* 1. Invalid MSCF v2 config disables live adjust predicates */
    reset_clean_idle();
    R8(RAM_BRAKE_FLAGS) = 0x80u;
    ROM32(MSCF_CONFIG_ROM) = 0x00000000u;
    step_tick();
    check((R8(LC_ADJ + 0x0Fu) & 0x01u) == 0u, "live_adj: invalid MSCF denies permit", R8(LC_ADJ + 0x0Fu), 0u);
    restore_rom(MSCF_CONFIG_ROM, mscf_orig, sizeof(mscf_orig));

    /* 2. Invalid LCCF config denies permit */
    reset_clean_idle();
    R8(RAM_BRAKE_FLAGS) = 0x80u;
    ROM32(LC_CONFIG_ROM) = 0x00000000u;
    step_tick();
    check((R8(LC_ADJ + 0x0Fu) & 0x01u) == 0u, "live_adj: invalid LCCF denies permit", R8(LC_ADJ + 0x0Fu), 0u);
    restore_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig));

    /* 3. rpm_step_native == 0 denies permit */
    reset_clean_idle();
    R8(RAM_BRAKE_FLAGS) = 0x80u;
    ROM16(LC_CONFIG_ROM + 0x18u) = 0u;
    step_tick();
    check((R8(LC_ADJ + 0x0Fu) & 0x01u) == 0u, "live_adj: rpm_step==0 denies permit", R8(LC_ADJ + 0x0Fu), 0u);
    restore_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig));

    /* 4. Map index guards: index > 4, Map 1 disabled (bit0=0), Map 3 enabled (loop dt>1) */
    reset_clean_idle();
    R8(RAM_BRAKE_FLAGS) = 0x80u;
    R8(RAM_MS_INDEX) = 5u;
    step_tick();
    check((R8(LC_ADJ + 0x0Fu) & 0x01u) == 0u, "live_adj: active_index > 4 denies permit", R8(LC_ADJ + 0x0Fu), 0u);

    R8(RAM_MS_INDEX) = 0u; /* Map 1 disabled */
    step_tick();
    check((R8(LC_ADJ + 0x0Fu) & 0x01u) == 0u, "live_adj: Map 1 disabled denies permit", R8(LC_ADJ + 0x0Fu), 0u);

    /* Selector busy, ASCD MAIN on, RPM == 0 deny permit */
    R8(RAM_MS_INDEX) = 2u; /* Map 3 enabled -> exercises shift loop dt > 1 */
    R8(RAM_MS_SEL_PHASE) = 1u;
    step_tick();
    check((R8(LC_ADJ + 0x0Fu) & 0x01u) == 0u, "live_adj: selector busy denies permit", R8(LC_ADJ + 0x0Fu), 0u);
    R8(RAM_MS_SEL_PHASE) = 0u;

    R8(RAM_ASCD_STATUS) = 0x80u;
    step_tick();
    check((R8(LC_ADJ + 0x0Fu) & 0x01u) == 0u, "live_adj: ASCD MAIN denies permit", R8(LC_ADJ + 0x0Fu), 0u);
    R8(RAM_ASCD_STATUS) = 0x00u;

    R16(RAM_RPM) = 0u;
    step_tick();
    check((R8(LC_ADJ + 0x0Fu) & 0x01u) == 0u, "live_adj: RPM==0 denies permit", R8(LC_ADJ + 0x0Fu), 0u);
    R16(RAM_RPM) = 60u;

    /* 5. Clamp at live_rpm_max (440) and live_rpm_min (144) on Map 3 (base=240) */
    S16(LC_ADJ + 0x04u) = 250; /* cur = 240+250 = 490 -> clamps to 440 (offset=200) on RES/+ */
    R8(RAM_BUTTON) = 0x10u;
    step_tick();
    check(S16(LC_ADJ + 0x04u) == 200 && (R8(LC_ADJ + 0x0Fu) & 0x40u) == 0x40u,
          "live_adj: RES clamps at live_rpm_max and sets CLAMPED_MAX", R8(LC_ADJ + 0x0Fu), 0x40u);

    R8(RAM_BUTTON) = 0x20u; step_tick();
    S16(LC_ADJ + 0x04u) = -150; /* cur = 240-150 = 90 -> clamps to 144 (offset=-96) on SET/- */
    R8(RAM_BUTTON) = 0x08u;
    step_tick();
    check(S16(LC_ADJ + 0x04u) == -96 && (R8(LC_ADJ + 0x0Fu) & 0x20u) == 0x20u,
          "live_adj: SET clamps at live_rpm_min and sets CLAMPED_MIN", R8(LC_ADJ + 0x0Fu), 0x20u);

    /* 6. Tachometer timer counts down 195 ticks to 0 and clears tach_display_rpm */
    R8(RAM_BUTTON) = 0x20u;
    for (int i = 0; i < 195; i++) step_tick();
    check(R16(LC_ADJ + 0x0Au) == 0u && R16(LC_ADJ + 0x0Cu) == 0u,
          "live_adj: tach timer expires to 0 and clears rpm", R16(LC_ADJ + 0x0Cu), 0u);

    /* 7. lc_tach_override_apply guard paths */
    reset_clean_idle();
    R16(LC_ADJ + 0x0Au) = 10u; R16(LC_ADJ + 0x0Cu) = 320u;
    /* phase != 0 -> return without clearing */
    R8(LC_BASE) = 1u;
    write_be16_ram(RAM_TACH_180_HI, 5555u);
    invoke_r0(LC_TACH_180);
    check(read_be16_ram(RAM_TACH_180_HI) == 5555u, "tach: phase!=0 leaves stock", read_be16_ram(RAM_TACH_180_HI), 5555u);
    R8(LC_BASE) = 0u;

    /* timer == 0 -> return */
    R16(LC_ADJ + 0x0Au) = 0u;
    invoke_r0(LC_TACH_180);
    check(read_be16_ram(RAM_TACH_180_HI) == 5555u, "tach: timer==0 leaves stock", read_be16_ram(RAM_TACH_180_HI), 5555u);

    /* MSCF invalid -> clears timer & rpm (cf_validate_cfg_local also resets CF RAM!) */
    R16(LC_ADJ + 0x0Au) = 10u; R16(LC_ADJ + 0x0Cu) = 320u;
    ROM32(MSCF_CONFIG_ROM) = 0u;
    invoke_r0(LC_TACH_180);
    restore_rom(MSCF_CONFIG_ROM, mscf_orig, sizeof(mscf_orig));
    check(R16(LC_ADJ + 0x0Au) == 0u, "tach: invalid MSCF clears timer", R16(LC_ADJ + 0x0Au), 0u);
    seed_healthy_stock(); /* restore CF RAM cleared by cf_validate_cfg_local */

    /* Accel pressed -> clears timer & rpm */
    R16(LC_ADJ + 0x0Au) = 10u; R16(LC_ADJ + 0x0Cu) = 320u;
    R16(RAM_APP1) = 800u;
    invoke_r0(LC_TACH_1F9);
    check(R16(LC_ADJ + 0x0Au) == 0u, "tach: accel pressed clears timer", R16(LC_ADJ + 0x0Au), 0u);
    R16(RAM_APP1) = 100u;

    /* Not stationary_live -> clears timer & rpm */
    R16(LC_ADJ + 0x0Au) = 10u; R16(LC_ADJ + 0x0Cu) = 320u;
    R8(RAM_CF_STAT_FLAGS) = 0x01u;
    invoke_r0(LC_TACH_180);
    check(R16(LC_ADJ + 0x0Au) == 0u, "tach: motion clears timer", R16(LC_ADJ + 0x0Au), 0u);
    R8(RAM_CF_STAT_FLAGS) = 0x03u;

    /* rpm == 0 or rpm > 655 -> clears timer & rpm */
    R16(LC_ADJ + 0x0Au) = 10u; R16(LC_ADJ + 0x0Cu) = 0u;
    invoke_r0(LC_TACH_180);
    check(R16(LC_ADJ + 0x0Au) == 0u, "tach: rpm==0 clears timer", R16(LC_ADJ + 0x0Au), 0u);

    R16(LC_ADJ + 0x0Au) = 10u; R16(LC_ADJ + 0x0Cu) = 656u;
    invoke_r0(LC_TACH_180);
    check(R16(LC_ADJ + 0x0Au) == 0u, "tach: rpm>655 clears timer", R16(LC_ADJ + 0x0Au), 0u);
}

/* -------------------------------------------------------------------------
 * Section D: Ignition adapter, actuation publisher, feedback arbiter, spark cut
 * ------------------------------------------------------------------------- */
static void test_actuators_and_feedback_exhaustive(void) {
    uint8_t cfg_orig[110];
    uint8_t eff_orig[82];
    save_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig));
    save_rom(LC_EFF_ROM, eff_orig, sizeof(eff_orig));

    /* 1. Ignition adapter in IDLE -> lc_act_ignition_stock */
    reset_clean_idle();
    check(step_ign(90u) == 90u && R8(LC_EXT + 0x0Bu) == 0u,
          "ign: IDLE returns stock cmd and ready=0", R8(LC_EXT + 0x0Bu), 0u);

    /* 2. Active Stationary in approach band (trim=40, floor=120) */
    R8(RAM_BRAKE_FLAGS) = 0x80u; R16(RAM_RPM) = 300u; R16(RAM_PEDAL) = 150u;
    R16(RAM_APP1) = 800u; R16(RAM_APP2) = 800u;
    step_tick();

    /* Floor clamp: stock=100 + trim=40 = 140 > floor=120 -> clamps to 120 */
    check(step_ign(100u) == 120u && R8(LC_EXT + 0x0Au) == 20u,
          "ign: clamps stock+trim to floor_command (120)", R8(LC_EXT + 0x0Au), 20u);

    /* No advance: stock=130 >= floor=120 -> returns 130 (trim=0) */
    check(step_ign(130u) == 130u && R8(LC_EXT + 0x0Au) == 0u,
          "ign: stock >= floor does not advance timing", R8(LC_EXT + 0x0Au), 0u);

    /* P0335 APC fallback (0xFFFF24C9.bit6) -> stock timing & ready=0 */
    R8(RAM_APC_MODE) = 0x40u;
    check(step_ign(80u) == 80u && R8(LC_EXT + 0x0Bu) == 0u,
          "ign: P0335 fallback disables trim and ready", R8(LC_EXT + 0x0Bu), 0u);
    R8(RAM_APC_MODE) = 0x00u;

    /* Invalid E[0..40] during ACTIVE: engine detects on tick and aborts with CONFIG_INVALID (1),
     * then ignition adapter falls back to stock. */
    ROM16(LC_EFF_ROM) = 999u;
    step_tick();
    check(R8(LC_BASE) == 2u && R8(LC_BASE + 0x01u) == 1u,
          "ign: invalid E[0..40] aborts ACTIVE via engine (CONFIG_INVALID)", R8(LC_BASE + 0x01u), 1u);
    check(step_ign(80u) == 80u && R8(LC_EXT + 0x0Bu) == 0u,
          "ign: after invalid E[0..40] abort, ignition returns stock", R8(LC_EXT + 0x0Bu), 0u);
    restore_rom(LC_EFF_ROM, eff_orig, sizeof(eff_orig));

    /* Re-enter ACTIVE Stationary to test direct ignition-adapter & publisher guards. */
    reset_clean_idle();
    R8(RAM_BRAKE_FLAGS) = 0x80u; R16(RAM_RPM) = 300u; R16(RAM_PEDAL) = 150u;
    R16(RAM_APP1) = 800u; R16(RAM_APP2) = 800u;
    step_tick();

    /* Corrupt config flag during ACTIVE -> ignition adapter falls back to stock */
    R16(LC_BASE + 0x02u) &= (uint16_t)~0x0001u;
    check(step_ign(80u) == 80u && R8(LC_EXT + 0x0Bu) == 0u,
          "ign: CONFIG_VALID==0 falls back to stock", R8(LC_EXT + 0x0Bu), 0u);
    R16(LC_BASE + 0x02u) |= 0x0001u;

    /* Corrupt state in ignition_publisher (active_index>4 fails state_check -> stock) */
    R8(LC_BASE + 0x04u) = 5u;
    check(step_ign(80u) == 80u && R8(LC_EXT + 0x0Bu) == 0u,
          "ign: active_index>4 falls back to stock", R8(LC_EXT + 0x0Bu), 0u);
    R8(LC_BASE + 0x04u) = 1u;

    /* Ignition adapter defensive guards: branch==0, floor>120, active_max_trim>40 */
    R8(LC_BASE + 0x05u) = 0u;
    check(step_ign(80u) == 80u, "ign: branch==0 falls back to stock", R8(LC_EXT + 0x0Bu), 0u);
    R8(LC_BASE + 0x05u) = 1u;

    ROM8(LC_CONFIG_ROM + 0x3Cu + 0x08u) = 121u; /* Map 2 floor_command > 120 */
    check(step_ign(80u) == 80u, "ign: floor_command>120 falls back to stock", R8(RAM_APC_OUTPUT), 80u);
    restore_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig));

    R8(LC_BASE + 0x1Eu) = 41u; /* active_max_trim > 40 */
    check(step_ign(80u) == 80u, "ign: active_max_trim>40 falls back to stock", R8(RAM_APC_OUTPUT), 80u);
    R8(LC_BASE + 0x1Eu) = 40u;

    /* 3. Feedback arbiter: clean IDLE (abort==0), IDLE abort!=0 && !TRIGGER_HELD, MS busy, COOLDOWN, phase>2 */
    reset_clean_idle();
    R8(RAM_FEEDBACK_551) = 0x22u;
    invoke_r0(LC_FEEDBACK_ARB);
    check(R8(RAM_FEEDBACK_551) == 0x22u, "fb: clean IDLE abort==0 leaves stock",
          R8(RAM_FEEDBACK_551), 0x22u);
    R8(LC_BASE + 0x01u) = 3u; /* abort!=0 but TRIGGER_HELD==0 */
    R16(LC_BASE + 0x02u) = 0u;
    R8(RAM_FEEDBACK_551) = 0x22u;
    invoke_r0(LC_FEEDBACK_ARB);
    check(R8(RAM_FEEDBACK_551) == 0x22u, "fb: IDLE abort!=0 without TRIGGER_HELD leaves stock",
          R8(RAM_FEEDBACK_551), 0x22u);
    R32(RAM_MS_FB_WORD) = 0x00010000u; /* Map Switching owns 0x551 */
    R8(LC_BASE + 0x00u) = 1u;
    R8(RAM_FEEDBACK_551) = 0x22u;
    invoke_r0(LC_FEEDBACK_ARB);
    check(R8(RAM_FEEDBACK_551) == 0x22u, "fb: defers when Map Switching owns 0x551",
          R8(RAM_FEEDBACK_551), 0x22u);
    R32(RAM_MS_FB_WORD) = 0u;

    /* COOLDOWN emits state 0 (clears upper nibble 0xF0) */
    R8(LC_BASE + 0x00u) = 2u;
    R8(RAM_FEEDBACK_551) = 0x42u;
    invoke_r0(LC_FEEDBACK_ARB);
    check(R8(RAM_FEEDBACK_551) == 0x02u, "fb: COOLDOWN emits state 0", R8(RAM_FEEDBACK_551), 0x02u);

    /* Corrupt phase > 2 leaves 0x551 untouched */
    R8(LC_BASE + 0x00u) = 3u;
    R8(RAM_FEEDBACK_551) = 0x32u;
    invoke_r0(LC_FEEDBACK_ARB);
    check(R8(RAM_FEEDBACK_551) == 0x32u, "fb: phase>2 leaves 0x551 untouched", R8(RAM_FEEDBACK_551), 0x32u);

    /* 4. Spark-cut actuator: all 6 cylinders, Rolling branch==2, invalid masks, ineligible, quiet sat */
    reset_clean_idle();
    R8(RAM_CF_STAT_FLAGS) = 0x01u;
    R16(RAM_SPEED) = 500u; R8(RAM_SPEED_RAW_HI) = 0x13u; R8(RAM_SPEED_RAW_LO) = 0x88u;
    R16(RAM_RPM) = 280u; R16(RAM_PEDAL) = 150u; R8(RAM_BUTTON) = 0x02u;
    step_tick();
    step_ign(80u);
    /* Force q=500 in ACTIVE Rolling (branch==2) to exercise branch==2 + partial cut across all 6 cyls */
    R16(LC_BASE + 0x1Au) = 500u;
    step_spark_cut(0x01u); /* cold -> hold */
    const uint8_t cyl_masks[6] = { 0x01u, 0x02u, 0x04u, 0x08u, 0x10u, 0x20u };
    unsigned vetoes = 0u;
    for (int rep = 0; rep < 3; rep++) {
        for (int c = 0; c < 6; c++) vetoes += step_spark_cut(cyl_masks[c]);
    }
    check(vetoes > 0u && vetoes < 18u, "spark_cut: Rolling q=500 cuts partially across 6 cyls", vetoes, 9u);

    /* Invalid cylinder masks (0x00, 0x03, 0x40) -> no veto */
    check(step_spark_cut(0x00u) == 0u && step_spark_cut(0x03u) == 0u && step_spark_cut(0x40u) == 0u,
          "spark_cut: invalid cylinder masks do not veto", 0u, 0u);

    /* Ineligible conditions -> no veto */
    R16(LC_BASE + 0x1Au) = 1000u;
    R8(RAM_SYNC_STATE) = 0x00u; check(step_spark_cut(0x01u) == 0u, "spark_cut: sync!=0x80 blocks", 0u, 0u);
    R8(RAM_SYNC_STATE) = 0x80u;
    R8(RAM_APC_MODE) = 0x40u; check(step_spark_cut(0x01u) == 0u, "spark_cut: apc_fallback blocks", 0u, 0u);
    R8(RAM_APC_MODE) = 0x00u;
    R8(RAM_OUTPUT_STATE) = 0x00u; check(step_spark_cut(0x01u) == 0u, "spark_cut: output!=0x80 blocks", 0u, 0u);
    R8(RAM_OUTPUT_STATE) = 0x80u;
    R8(RAM_PORT_STATE) = 0x00u; check(step_spark_cut(0x01u) == 0u, "spark_cut: port!=0x80 blocks", 0u, 0u);
    R8(RAM_PORT_STATE) = 0x80u;
    R8(RAM_DWELL_STATE) = 0x01u; check(step_spark_cut(0x01u) == 0u, "spark_cut: dwell_state!=0 blocks", 0u, 0u);
    R8(RAM_DWELL_STATE) = 0x00u;

    /* q > 1000 triggers lc_cut_reset */
    R16(LC_BASE + 0x1Au) = 1001u;
    check(step_spark_cut(0x01u) == 0u, "spark_cut: q>1000 resets safely", 0u, 0u);

    /* Defensive ACTIVE with branch == 0 (cold -> fast chain) */
    R8(LC_BASE + 0x05u) = 0u;
    step_spark_cut(0x01u); /* cold */
    step_spark_cut(0x01u); /* fast chain */

    /* Defensive phase > 2 resets spark_mode cache to 0 (covers lc_spark_events cache_store) */
    R8(LC_BASE) = 3u;
    step_spark_cut(0x01u);
    check(R8(LC_BASE + 0x1Fu) == 0u, "spark_cut: phase>2 clears spark_mode cache", R8(LC_BASE + 0x1Fu), 0u);

    /* Direct lc_control_publisher (0x000D6500) in IDLE clears ready=0 (covers lc_act_control_idle) */
    reset_clean_idle();
    R8(LC_EXT + 0x0Bu) = 1u;
    invoke_r3_r5(0x000D6500u, 1000u, RAM_BASE + LC_BASE);
    check(R8(LC_EXT + 0x0Bu) == 0u && R16(LC_BASE + 0x1Au) == 0u,
          "actuation: lc_control_publisher in IDLE forces ready=0 q=0", R8(LC_EXT + 0x0Bu), 0u);

    /* Direct lc_control_publisher in ACTIVE with branch==0 also forces ready=0 */
    R8(LC_BASE) = 1u; R8(LC_BASE + 0x05u) = 0u; R8(LC_EXT + 0x0Bu) = 1u;
    invoke_r3_r5(0x000D6500u, 500u, RAM_BASE + LC_BASE);
    check(R8(LC_EXT + 0x0Bu) == 0u, "actuation: lc_control_publisher branch==0 forces ready=0",
          R8(LC_EXT + 0x0Bu), 0u);

    /* L2: Spark-cut boundary checks q == 0 (0/6 cuts) and q == 1000 (6/6 cuts) */
    reset_clean_idle();
    R8(RAM_BRAKE_FLAGS) = 0x80u; R16(RAM_RPM) = 200u; R16(RAM_PEDAL) = 150u;
    step_tick();
    step_ign(80u);
    R16(LC_BASE + 0x1Au) = 0u;
    step_spark_cut(0x01u); /* cold -> hold */
    unsigned cuts_q0 = 0u;
    for (int c = 0; c < 6; c++) cuts_q0 += step_spark_cut(cyl_masks[c]);
    check(cuts_q0 == 0u, "spark_cut: q==0 cuts 0 of 6 cylinders", cuts_q0, 0u);
    R16(LC_BASE + 0x1Au) = 1000u;
    unsigned cuts_q1000 = 0u;
    for (int c = 0; c < 6; c++) cuts_q1000 += step_spark_cut(cyl_masks[c]);
    check(cuts_q1000 == 6u, "spark_cut: q==1000 cuts all 6 cylinders", cuts_q1000, 6u);

    /* IDLE quiet_events saturation at 255 + misfire_latch != 1 */
    reset_clean_idle();
    step_spark_cut(0x01u); /* cold -> idle mode=1 */
    R8(LC_BASE + 0x1Cu) = 255u; /* quiet_events already 255 */
    step_spark_cut(0x01u);
    check(R8(LC_BASE + 0x1Cu) == 255u, "spark_cut: quiet_events saturates at 255", R8(LC_BASE + 0x1Cu), 255u);
    R8(RAM_MISFIRE_LATCH) = 2u; /* stock latch 2 must NOT be cleared by LC */
    step_spark_cut(0x01u);
    check(R8(RAM_MISFIRE_LATCH) == 2u, "spark_cut: stock misfire latch 2 preserved", R8(RAM_MISFIRE_LATCH), 2u);
}

/* -------------------------------------------------------------------------
 * Section E: Engine edge cases (Stationary + Rolling aborts, timeouts, Ki=0)
 * ------------------------------------------------------------------------- */
static void test_engine_branches_exhaustive(void) {
    uint8_t cfg_orig[110];
    save_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig));

    /* 1. Stationary hard two-step (Map 3: soft_width == 0, rpm=240) + trim_band==0 + TIMEOUT */
    reset_clean_idle();
    R8(RAM_MS_INDEX) = 2u; /* Map 3: base=240, soft_width=0, trim=30 */
    ROM16(LC_CONFIG_ROM + 0x16u) = 0u; /* trim_band == 0 -> immediate trim */
    ROM16(LC_CONFIG_ROM + 0x28u) = 4u; /* short stationary_timeout = 4 ticks */
    R8(RAM_BRAKE_FLAGS) = 0x80u; R16(RAM_RPM) = 200u; R16(RAM_PEDAL) = 150u;
    R16(RAM_APP1) = 800u; R16(RAM_APP2) = 800u;
    step_tick(); /* tick 1: rpm=200 < 240, soft_width=0 -> q=0, trim=30 */
    check(R8(LC_BASE) == 1u && R8(LC_BASE + 0x1Eu) == 30u && R16(LC_BASE + 0x1Au) == 0u,
          "stat hard two-step below target: trim=30 q=0", R16(LC_BASE + 0x1Au), 0u);
    step_ign(80u); /* tooth ISR arms actuation_ready = 1 */
    R16(RAM_RPM) = 240u;
    step_tick(); /* tick 2: at target -> q=1000 */
    check(R16(LC_BASE + 0x1Au) == 1000u, "stat hard two-step at target: q=1000", R16(LC_BASE + 0x1Au), 1000u);
    step_tick(); /* tick 3: run_ticks=2 */
    step_tick(); /* tick 4: run_ticks=3 */
    step_tick(); /* tick 5: run_ticks==4 >= timeout(4) -> TIMEOUT (14) */
    check(R8(LC_BASE) == 2u && R8(LC_BASE + 0x01u) == 14u,
          "stat timeout enters COOLDOWN with TIMEOUT (14)", R8(LC_BASE + 0x01u), 14u);
    /* While brake + pedal still held in COOLDOWN, rearm counter must stay 0! */
    step_tick();
    check(R8(LC_BASE) == 2u && R16(LC_BASE + 0x08u) == 0u,
          "stat COOLDOWN holds rearm at 0 while brake+pedal held", R16(LC_BASE + 0x08u), 0u);
    /* Releasing pedal to exact boundary (stationary_min_pedal - 1 = 99) advances rearm counter. */
    R16(RAM_PEDAL) = 99u;
    step_tick();
    check(R8(LC_BASE) == 2u && R16(LC_BASE + 0x08u) == 1u,
          "stat COOLDOWN advances rearm at pedal == stationary_min_pedal - 1 with brake held", R16(LC_BASE + 0x08u), 1u);
    /* Re-pressing pedal to exact boundary (stationary_min_pedal = 100) resets rearm counter to 0. */
    R16(RAM_PEDAL) = 100u;
    step_tick();
    check(R8(LC_BASE) == 2u && R16(LC_BASE + 0x08u) == 0u,
          "stat COOLDOWN resets rearm at pedal == stationary_min_pedal with brake held", R16(LC_BASE + 0x08u), 0u);
    R16(RAM_PEDAL) = 150u;
    /* Invalid config during COOLDOWN resets rearm and sets CONFIG_INVALID (1) */
    ROM32(LC_CONFIG_ROM) = 0u;
    step_tick();
    check(R8(LC_BASE) == 2u && R8(LC_BASE + 0x01u) == 1u,
          "COOLDOWN invalid config sets CONFIG_INVALID (1)", R8(LC_BASE + 0x01u), 1u);
    restore_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig));

    /* 2. Stationary aborts: PEDAL_LOW, SPEED_HIGH, MAP_CHANGED, RPM_LOW, COOLANT, CAN_LOST, MENU_OPEN */
    reset_clean_idle();
    R8(RAM_BRAKE_FLAGS) = 0x80u; R16(RAM_RPM) = 200u; R16(RAM_PEDAL) = 150u;
    step_tick();
    R16(RAM_PEDAL) = 10u; step_tick();
    check(R8(LC_BASE) == 2u && R8(LC_BASE + 0x01u) == 11u, "stat abort PEDAL_LOW (11)", R8(LC_BASE + 0x01u), 11u);

    reset_clean_idle();
    R8(RAM_BRAKE_FLAGS) = 0x80u; R16(RAM_RPM) = 200u; R16(RAM_PEDAL) = 150u;
    step_tick();
    R16(RAM_SPEED) = 60u; step_tick();
    check(R8(LC_BASE) == 2u && R8(LC_BASE + 0x01u) == 19u, "stat abort SPEED_HIGH (19)", R8(LC_BASE + 0x01u), 19u);

    reset_clean_idle();
    R8(RAM_BRAKE_FLAGS) = 0x80u; R16(RAM_RPM) = 200u; R16(RAM_PEDAL) = 150u;
    step_tick();
    R8(RAM_MS_INDEX) = 2u; step_tick();
    check(R8(LC_BASE) == 2u && R8(LC_BASE + 0x01u) == 17u, "stat abort MAP_CHANGED (17)", R8(LC_BASE + 0x01u), 17u);

    reset_clean_idle();
    R8(RAM_BRAKE_FLAGS) = 0x80u; R16(RAM_RPM) = 200u; R16(RAM_PEDAL) = 150u;
    step_tick();
    R8(RAM_CF_MENU_PHASE) = 2u; step_tick();
    check(R8(LC_BASE) == 2u && R8(LC_BASE + 0x01u) == 26u, "stat abort MENU_OPEN (26)", R8(LC_BASE + 0x01u), 26u);

    reset_clean_idle();
    R8(RAM_BRAKE_FLAGS) = 0x80u; R16(RAM_RPM) = 200u; R16(RAM_PEDAL) = 150u;
    step_tick();
    R8(RAM_HCAN_STATE) = 0u; step_tick();
    check(R8(LC_BASE) == 2u && R8(LC_BASE + 0x01u) == 23u, "stat abort SPEED_SOURCE_NOT_READY (23)", R8(LC_BASE + 0x01u), 23u);

    /* 3. Rolling aborts & speed_controller edge cases:
     *    - Ki == 0 at u_p == 1000
     *    - integrator lower clamp (-(integrator_limit << 4))
     *    - u ramping UP via u_rate_limit
     *    - MAP_REQUEST (SET), SPEED_ABOVE_WINDOW, SPEED_BELOW_WINDOW, TIMEOUT + CANCEL hold in COOLDOWN
     *    - Entry blocks: SPEED_LOW, SPEED_HIGH, COOLANT_OUTSIDE, RPM_LOW, MAIN_PRESSED, SELECTOR_BUSY, FEEDBACK_BUSY
     */
    reset_clean_idle();
    R8(RAM_CF_STAT_FLAGS) = 0x01u;
    R16(RAM_SPEED) = 500u; R8(RAM_SPEED_RAW_HI) = 0x13u; R8(RAM_SPEED_RAW_LO) = 0x88u;
    R16(RAM_RPM) = 280u; R16(RAM_PEDAL) = 150u;
    /* Lower integrator_limit to 20 (-> lower clamp = -320) and rolling_ki=0 on Map 2 first */
    ROM16(LC_CONFIG_ROM + 0x24u) = 20u;
    ROM16(LC_CONFIG_ROM + 0x3C + 0x04u) = 0u; /* Map 2 rolling_ki = 0 */
    R8(RAM_BUTTON) = 0x02u;
    step_tick();
    R16(RAM_SPEED) = 470u; /* e=-30 -> u_p=1000, Ki=0 -> r1=0 */
    step_tick();
    check(S16(LC_BASE + 0x12u) == 0 && R16(LC_BASE + 0x0Eu) == 1000u,
          "roll Ki=0 at u_p=1000 stays I=0 u=1000", R16(LC_BASE + 0x0Eu), 1000u);

    /* Restore rolling_ki = 30: at speed=525 (u_p=0, e=+25), anti-windup freezes I at 0! */
    ROM16(LC_CONFIG_ROM + 0x3C + 0x04u) = 30u;
    R16(RAM_SPEED) = 525u;
    step_tick();
    check(S16(LC_BASE + 0x12u) == 0, "roll anti-windup freezes I when u_p==0 and e>0",
          (uint32_t)S16(LC_BASE + 0x12u), 0u);
    /* At speed=515 (e=+15 < window_top=20 -> u_p=125 > 0), I steps -450 -> clamps to -320! */
    R16(RAM_SPEED) = 515u;
    step_tick();
    check(S16(LC_BASE + 0x12u) == -320, "roll integrator clamps at -(integrator_limit<<4)",
          (uint32_t)S16(LC_BASE + 0x12u), (uint32_t)-320);
    /* Ramp u down for 5 ticks then back up on speed=470 to hit u_rate_limit upper branch */
    for (int i = 0; i < 5; i++) step_tick();
    uint16_t u_before_up = R16(LC_BASE + 0x0Eu);
    R16(RAM_SPEED) = 470u;
    step_tick(); /* u increases by u_rate_limit (20) */
    check(R16(LC_BASE + 0x0Eu) == u_before_up + 20u, "roll u rate-limits upward (+20)",
          R16(LC_BASE + 0x0Eu), u_before_up + 20u);

    /* Abort on MAP_REQUEST (SET = 0x08) */
    R8(RAM_BUTTON) = 0x08u;
    step_tick();
    check(R8(LC_BASE) == 2u && R8(LC_BASE + 0x01u) == 15u,
          "roll abort MAP_REQUEST (15)", R8(LC_BASE + 0x01u), 15u);
    /* In COOLDOWN for Rolling, non-released button holds rearm at 0 */
    step_tick();
    check(R16(LC_BASE + 0x08u) == 0u, "roll COOLDOWN holds rearm at 0 while button not 0x20",
          R16(LC_BASE + 0x08u), 0u);
    restore_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig));

    /* Rolling abort on SPEED_ABOVE_WINDOW (20) and SPEED_BELOW_WINDOW (21) and SPEED_FRAME_STALE (13) */
    reset_clean_idle();
    R8(RAM_CF_STAT_FLAGS) = 0x01u;
    R16(RAM_SPEED) = 500u; R8(RAM_SPEED_RAW_HI) = 0x13u; R8(RAM_SPEED_RAW_LO) = 0x88u;
    R16(RAM_RPM) = 280u; R16(RAM_PEDAL) = 150u; R8(RAM_BUTTON) = 0x02u;
    step_tick();
    R16(RAM_SPEED) = 660u; step_tick();
    check(R8(LC_BASE) == 2u && R8(LC_BASE + 0x01u) == 20u,
          "roll abort SPEED_ABOVE_WINDOW (20)", R8(LC_BASE + 0x01u), 20u);

    reset_clean_idle();
    R8(RAM_CF_STAT_FLAGS) = 0x01u;
    R16(RAM_SPEED) = 500u; R8(RAM_SPEED_RAW_HI) = 0x13u; R8(RAM_SPEED_RAW_LO) = 0x88u;
    R16(RAM_RPM) = 280u; R16(RAM_PEDAL) = 150u; R8(RAM_BUTTON) = 0x02u;
    step_tick();
    R16(RAM_SPEED) = 390u; step_tick();
    check(R8(LC_BASE) == 2u && R8(LC_BASE + 0x01u) == 21u,
          "roll abort SPEED_BELOW_WINDOW (21)", R8(LC_BASE + 0x01u), 21u);

    reset_clean_idle();
    R8(RAM_CF_STAT_FLAGS) = 0x01u;
    R16(RAM_SPEED) = 500u; R8(RAM_SPEED_RAW_HI) = 0x13u; R8(RAM_SPEED_RAW_LO) = 0x88u;
    R16(RAM_RPM) = 280u; R16(RAM_PEDAL) = 150u; R8(RAM_BUTTON) = 0x02u;
    step_tick();
    R8(RAM_SPEED_AGE) = 20u; step_tick();
    check(R8(LC_BASE) == 2u && R8(LC_BASE + 0x01u) == 13u,
          "roll abort SPEED_FRAME_STALE (13)", R8(LC_BASE + 0x01u), 13u);

    /* Entry guard codes in IDLE (with CANCEL attempt) */
    reset_clean_idle();
    R8(RAM_CF_STAT_FLAGS) = 0x01u;
    R16(RAM_SPEED) = 500u; R8(RAM_SPEED_RAW_HI) = 0x13u; R8(RAM_SPEED_RAW_LO) = 0x88u;
    R16(RAM_RPM) = 280u; R16(RAM_PEDAL) = 150u; R8(RAM_BUTTON) = 0x02u;

    R8(RAM_MS_SEL_PHASE) = 1u; step_tick();
    check(R8(LC_BASE + 0x01u) == 4u, "entry block SELECTOR_BUSY (4)", R8(LC_BASE + 0x01u), 4u);
    R8(RAM_MS_SEL_PHASE) = 0u;

    R32(RAM_MS_FB_WORD) = 1u; step_tick();
    check(R8(LC_BASE + 0x01u) == 5u, "entry block FEEDBACK_BUSY (5)", R8(LC_BASE + 0x01u), 5u);
    R32(RAM_MS_FB_WORD) = 0u;

    R8(RAM_ASCD_STATUS) = 0x80u; step_tick();
    check(R8(LC_BASE + 0x01u) == 6u, "entry block MAIN_PRESSED (6)", R8(LC_BASE + 0x01u), 6u);
    R8(RAM_ASCD_STATUS) = 0x00u;

    R8(RAM_COOLANT) = 20u;
    ROM8(LC_CONFIG_ROM + 0x07u) = 100u;
    step_tick();
    check(R8(LC_BASE + 0x01u) == 12u, "entry block COOLANT_OUTSIDE (12)", R8(LC_BASE + 0x01u), 12u);
    restore_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig));
    R8(RAM_COOLANT) = 135u;

    R16(RAM_RPM) = 30u; step_tick();
    check(R8(LC_BASE + 0x01u) == 10u, "entry block RPM_LOW (10)", R8(LC_BASE + 0x01u), 10u);
    R16(RAM_RPM) = 280u;

    R16(RAM_SPEED) = 150u; R8(RAM_SPEED_RAW_HI) = 0x05u; R8(RAM_SPEED_RAW_LO) = 0xDCu; step_tick();
    check(R8(LC_BASE + 0x01u) == 9u, "entry block SPEED_LOW (9)", R8(LC_BASE + 0x01u), 9u);

    R16(RAM_SPEED) = 2000u; R8(RAM_SPEED_RAW_HI) = 0x4Eu; R8(RAM_SPEED_RAW_LO) = 0x20u; step_tick();
    check(R8(LC_BASE + 0x01u) == 19u, "entry block SPEED_HIGH (19)", R8(LC_BASE + 0x01u), 19u);

    /* Sampling: speed_wire_word == 0xFFFF -> SPEED_VALUE_INVALID (22), rpm == 0xFFFF -> RPM_INPUT_INVALID (24) */
    R16(RAM_SPEED) = 500u; R8(RAM_SPEED_RAW_HI) = 0xFFu; R8(RAM_SPEED_RAW_LO) = 0xFFu; step_tick();
    check(R8(LC_BASE + 0x01u) == 22u, "entry block SPEED_VALUE_INVALID (22)", R8(LC_BASE + 0x01u), 22u);
    R8(RAM_SPEED_RAW_HI) = 0x13u; R8(RAM_SPEED_RAW_LO) = 0x88u;

    R16(RAM_RPM) = 0xFFFFu; step_tick();
    check(R8(LC_BASE + 0x01u) == 24u, "entry block RPM_INPUT_INVALID (24)", R8(LC_BASE + 0x01u), 24u);
    R16(RAM_RPM) = 280u;

    /* Invalid button code (0x04) */
    R8(RAM_BUTTON) = 0x04u; step_tick();
    check(R8(LC_BASE) == 0u, "invalid button stays IDLE", R8(LC_BASE), 0u);

    /* Direct lc_state_check unmasked entry (0x000D9B00) */
    reset_clean_idle();
    invoke_r0(LC_STATE_CHECK);
    invoke_r0(LC_STATE_CHECK_M);

    /* 4. Extra boundary paths for 100% instruction coverage:
     *    - COOLDOWN with branch==NONE (after STATE_CORRUPT): button!=0x20 blocks, then 0x20 rearms
     *    - target_speed_offset clamping at 0 and 65535
     *    - Stationary entry clamping live_offset at live_rpm_min and live_rpm_max
     *    - rolling_max_speed == 0 (unbounded)
     *    - port_state == 0 with hcan1_state == 1
     *    - speed_controller sum <= 0 with Ki == 0 (r1 >= 0 -> bt lc_spd_accumulate)
     */
    reset_clean_idle();
    R8(LC_ADJ + 0x10u) = 1u; /* force STATE_CORRUPT -> COOLDOWN branch==0 */
    step_tick();
    check(R8(LC_BASE) == 2u && R8(LC_BASE + 0x05u) == 0u, "corrupt COOLDOWN has branch==0", R8(LC_BASE + 0x05u), 0u);
    R8(RAM_BUTTON) = 0x02u; /* button != 0x20 holds rearm at 0 */
    step_tick();
    check(R16(LC_BASE + 0x08u) == 0u, "branch==0 COOLDOWN holds rearm while button!=0x20", R16(LC_BASE + 0x08u), 0u);
    R8(RAM_BUTTON) = 0x20u; R8(RAM_BRAKE_FLAGS) = 0x80u; /* button == 0x20 && brake holds rearm at 0 */
    step_tick();
    check(R16(LC_BASE + 0x08u) == 0u, "branch==0 COOLDOWN holds rearm while brake held", R16(LC_BASE + 0x08u), 0u);
    R8(RAM_BRAKE_FLAGS) = 0x00u; /* button == 0x20 && !brake advances rearm */
    step_tick();
    check(R16(LC_BASE + 0x08u) == 1u, "branch==0 COOLDOWN advances rearm on 0x20 && !brake", R16(LC_BASE + 0x08u), 1u);

    /* target_speed_offset underflow clamp to 0 and overflow clamp to 65535 */
    reset_clean_idle();
    R8(RAM_CF_STAT_FLAGS) = 0x01u;
    ROM16(LC_CONFIG_ROM + 0x0Au) = 10u; /* stationary_max_speed = 10 */
    ROM16(LC_CONFIG_ROM + 0x0Cu) = 20u; /* rolling_min_speed = 20 */
    ROM16(LC_CONFIG_ROM + 0x0Eu) = 0u;  /* rolling_max_speed = 0 (unbounded) */
    ROM16(LC_CONFIG_ROM + 0x1Eu) = (uint16_t)-50; /* target_speed_offset = -50 */
    R16(RAM_SPEED) = 30u; R8(RAM_SPEED_RAW_HI) = 0x01u; R8(RAM_SPEED_RAW_LO) = 0x2Cu;
    R16(RAM_RPM) = 280u; R16(RAM_PEDAL) = 150u; R8(RAM_BUTTON) = 0x02u;
    step_tick(); /* 30 + (-50) -> clamps to 0 < rolling_min_speed(20) -> CANCEL_CAPTURE_INVALID (25) */
    check(R8(LC_BASE) == 0u && R8(LC_BASE + 0x01u) == 25u,
          "target_speed clamped to 0 < rolling_min_speed -> CANCEL_CAPTURE_INVALID (25)",
          R8(LC_BASE + 0x01u), 25u);

    reset_clean_idle();
    R8(RAM_CF_STAT_FLAGS) = 0x01u;
    ROM16(LC_CONFIG_ROM + 0x0Eu) = 0u;  /* unbounded */
    ROM16(LC_CONFIG_ROM + 0x1Eu) = 50u; /* +50 */
    R16(RAM_SPEED) = 65520u; R8(RAM_SPEED_RAW_HI) = 0xFFu; R8(RAM_SPEED_RAW_LO) = 0xFEu;
    R16(RAM_RPM) = 280u; R16(RAM_PEDAL) = 150u; R8(RAM_BUTTON) = 0x02u;
    step_tick(); /* 65520 + 50 -> clamps to 65535! */
    check(R8(LC_BASE) == 1u && R16(LC_BASE + 0x0Cu) == 65535u, "target_speed clamps at 65535",
          R16(LC_BASE + 0x0Cu), 65535u);
    restore_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig));

    /* Stationary activation clamps pre-seeded out-of-range live_offset to [live_rpm_min, live_rpm_max] */
    reset_clean_idle();
    S16(LC_ADJ + 0x02u) = -300; /* 320 - 300 = 20 -> clamps to 144 */
    R8(RAM_BRAKE_FLAGS) = 0x80u; R16(RAM_RPM) = 200u; R16(RAM_PEDAL) = 150u;
    step_tick();
    check(R8(LC_BASE) == 1u && R16(LC_BASE + 0x14u) == 144u, "stat entry clamps target_rpm to live_rpm_min",
          R16(LC_BASE + 0x14u), 144u);

    reset_clean_idle();
    S16(LC_ADJ + 0x02u) = 300; /* 320 + 300 = 620 -> clamps to 440 */
    R8(RAM_BRAKE_FLAGS) = 0x80u; R16(RAM_RPM) = 200u; R16(RAM_PEDAL) = 150u;
    step_tick();
    check(R8(LC_BASE) == 1u && R16(LC_BASE + 0x14u) == 440u, "stat entry clamps target_rpm to live_rpm_max",
          R16(LC_BASE + 0x14u), 440u);

    /* Stationary with port_state == 0 (hcan1_state == 1), invalid CANCEL capture, and stationary !brake+pedal */
    reset_clean_idle();
    R8(RAM_PORT_STATE) = 0x00u;
    R8(RAM_BUTTON) = 0x02u; /* CANCEL rising edge while source not ready -> no capture */
    step_tick();
    check((R8(LC_EXT + 0x01u) & 0x14u) == 0u, "sample: port_state==0 blocks source & capture",
          R8(LC_EXT + 0x01u), 0u);

    reset_clean_idle();
    R8(RAM_BRAKE_FLAGS) = 0x00u; /* !brake while stationary with high pedal */
    R16(RAM_PEDAL) = 150u;
    step_tick();
    check(R8(LC_BASE) == 0u && (R16(LC_BASE + 0x02u) & 0x0020u) == 0u,
          "stationary pedal without brake stays IDLE with TRIGGER_HELD=0", R16(LC_BASE + 0x02u), 0u);

    /* speed_controller sum <= 0 with r1 >= 0 (Ki=0, u_p=0, I=-320 -> sum=-20 <= 0, r1=0) */
    reset_clean_idle();
    R8(RAM_CF_STAT_FLAGS) = 0x01u;
    R16(RAM_SPEED) = 500u; R8(RAM_SPEED_RAW_HI) = 0x13u; R8(RAM_SPEED_RAW_LO) = 0x88u;
    R16(RAM_RPM) = 280u; R16(RAM_PEDAL) = 150u; R8(RAM_BUTTON) = 0x02u;
    step_tick();
    S16(LC_BASE + 0x12u) = -320;
    ROM16(LC_CONFIG_ROM + 0x3Cu + 0x04u) = 0u; /* Ki = 0 */
    R16(RAM_SPEED) = 525u; /* u_p = 0, sum = -20 <= 0, r1 = 0 >= 0 -> bt lc_spd_accumulate */
    step_tick();
    check(S16(LC_BASE + 0x12u) == -320, "speed_ctrl: sum<=0 and r1==0 stays -320",
          (uint32_t)S16(LC_BASE + 0x12u), (uint32_t)-320);
    restore_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig));

    /* H2 regression: IDLE Rolling SPEED_BELOW_WINDOW must clear Flag.SPEED_OK (0x0040) */
    reset_clean_idle();
    R8(RAM_CF_STAT_FLAGS) = 0x01u;
    /* Capture speed=500 while target_speed_offset=+50 -> target=550, error=-50 < -abort_below(-40)
     * Use valid offset (< abort_below) on first tick then raise offset? No: keep offset=0,
     * capture at 500 while blocked by PEDAL_LOW, then drop speed to 390 (< 500 - 100) and raise pedal! */
    R16(RAM_SPEED) = 500u; R8(RAM_SPEED_RAW_HI) = 0x13u; R8(RAM_SPEED_RAW_LO) = 0x88u;
    R16(RAM_RPM) = 280u; R16(RAM_PEDAL) = 0u; R8(RAM_BUTTON) = 0x02u;
    step_tick(); /* captures speed=500 while IDLE (blocked by PEDAL_LOW) */
    check(R8(LC_BASE) == 0u && R16(LC_EXT + 0x1Au) == 500u,
          "H2 setup: captured speed=500 while IDLE", R16(LC_EXT + 0x1Au), 500u);
    R16(RAM_SPEED) = 390u; R16(RAM_PEDAL) = 150u; /* error = 390 - 500 = -110 < -100 (abort_below) */
    step_tick();
    check(R8(LC_BASE) == 0u && R8(LC_BASE + 0x01u) == 21u,
          "H2: IDLE Rolling reports SPEED_BELOW_WINDOW (21)", R8(LC_BASE + 0x01u), 21u);
    check((R16(LC_BASE + 0x02u) & 0x0040u) == 0u,
          "H2: IDLE Rolling SPEED_BELOW_WINDOW clears Flag.SPEED_OK (0x0040)",
          R16(LC_BASE + 0x02u), 0u);

    /* L2: Negative target_speed_offset latches target = speed + offset cleanly into ACTIVE */
    reset_clean_idle();
    R8(RAM_CF_STAT_FLAGS) = 0x01u;
    ROM16(LC_CONFIG_ROM + 0x1Eu) = (uint16_t)-20; /* -2.0 km/h */
    R16(RAM_SPEED) = 500u; R8(RAM_SPEED_RAW_HI) = 0x13u; R8(RAM_SPEED_RAW_LO) = 0x88u;
    R16(RAM_RPM) = 280u; R16(RAM_PEDAL) = 150u; R8(RAM_BUTTON) = 0x02u;
    step_tick();
    check(R8(LC_BASE) == 1u && R16(LC_BASE + 0x0Cu) == 480u,
          "L2: negative target_speed_offset (-20) latches target_speed=480",
          R16(LC_BASE + 0x0Cu), 480u);
    restore_rom(LC_CONFIG_ROM, cfg_orig, sizeof(cfg_orig));

    /* L2: Approach-band exact boundary (-band - 1 -> trim=0 vs -band -> trim=40) */
    reset_clean_idle();
    R8(RAM_BRAKE_FLAGS) = 0x80u; R16(RAM_PEDAL) = 150u;
    R16(RAM_RPM) = 287u; /* target=320, band=32 -> err=-33 == -band-1 -> trim=0 */
    step_tick();
    check(R8(LC_BASE) == 1u && R8(LC_BASE + 0x1Eu) == 0u,
          "L2: err == -band - 1 (-33) leaves active_max_trim == 0",
          R8(LC_BASE + 0x1Eu), 0u);
    R16(RAM_RPM) = 288u; /* err=-32 == -band -> trim=40 */
    step_tick();
    check(R8(LC_BASE + 0x1Eu) == 40u,
          "L2: err == -band (-32) enables active_max_trim == 40",
          R8(LC_BASE + 0x1Eu), 40u);
}

int main(void) {
    /* 1. Startup clears all 3 RAM blocks and chains to Map Switching startup. */
    zero_ram();
    for (uint32_t i = 0; i < 44u; i++) R8(LC_BASE + i) = 0xAAu;
    for (uint32_t i = 0; i < 32u; i++) R8(LC_EXT + i) = 0xBBu;
    for (uint32_t i = 0; i < 32u; i++) R8(LC_ADJ + i) = 0xCCu;
    invoke_r0(LC_STARTUP);
    check(STUB_MS_STARTUP == 1u, "startup chains to Map Switching", STUB_MS_STARTUP, 1u);
    check(R8(LC_BASE + 0x00u) == 0u, "startup clears phase", R8(LC_BASE), 0u);
    check(R16(LC_EXT + 0x0Cu) == 1000u && R16(LC_EXT + 0x0Eu) == 1000u,
          "startup seeds efficiency 1000/1000", R32(LC_EXT + 0x0Cu), 0x03E803E8u);
    check(R8(LC_ADJ + 0x0Eu) == 0x20u, "startup seeds prev_adjust_button=0x20",
          R8(LC_ADJ + 0x0Eu), 0x20u);
    check(R16(LC_ADJ + 0x00u) == 0u && R16(LC_ADJ + 0x0Au) == 0u,
          "startup clears live_rpm_offsets and tach timer", R32(LC_ADJ), 0u);

    /* 2. Validator returns 3 on valid LCCF v1 + stock F efficiency table. */
    uint32_t vr = invoke_r0(LC_VALIDATOR);
    check(vr == 3u, "validator accepts LCCF v1 and stock E[0..40]", vr, 3u);

    /* 3. Live Stationary RPM adjustment (brake + RES/SET) + tach 0x180/0x1F9. */
    seed_healthy_stock();
    R8(RAM_BRAKE_FLAGS) = 0x80u; /* brake pressed, accel released, stationary */
    step_tick();
    check(STUB_PERIODIC_CALLS == 1u, "periodic wrapper calls stock task", STUB_PERIODIC_CALLS, 1u);
    check((R8(LC_ADJ + 0x0Fu) & 0x01u) == 0x01u, "live adjust permitted", R8(LC_ADJ + 0x0Fu), 1u);
    check(R8(LC_BASE + 0x00u) == 0u, "brake without pedal stays IDLE", R8(LC_BASE), 0u);
    check((R16(LC_BASE + 0x02u) & 0x0020u) == 0u, "brake without pedal leaves TRIGGER_HELD=0",
          R16(LC_BASE + 0x02u), 0u);

    /* Feedback arbiter leaves 0x551 stock on brake-only stop (RICF v2 stays free). */
    R8(RAM_FEEDBACK_551) = 0x02u;
    invoke_r0(LC_FEEDBACK_ARB);
    check(R8(RAM_FEEDBACK_551) == 0x02u, "0x551 untouched on brake-only stop",
          R8(RAM_FEEDBACK_551), 0x02u);

    /* RES/+ rising edge raises Map 2 target 320 -> 328 (4000 -> 4100 RPM) and arms tach. */
    R8(RAM_BUTTON) = 0x10u;
    step_tick();
    check(S16(LC_ADJ + 0x02u) == 8, "Map 2 live offset +8", (uint32_t)S16(LC_ADJ + 0x02u), 8u);
    check(R16(LC_ADJ + 0x0Au) == 195u, "tach display timer armed to 195", R16(LC_ADJ + 0x0Au), 195u);
    check(R16(LC_ADJ + 0x0Cu) == 328u, "tach target == 328 native", R16(LC_ADJ + 0x0Cu), 328u);

    /* Tachometer wrappers 0x180 and 0x1F9 publish 328 * 100 = 32800 (4100 RPM). */
    write_be16_ram(RAM_TACH_180_HI, 6000u);
    write_be16_ram(RAM_TACH_1F9_HI, 6000u);
    invoke_r0(LC_TACH_180);
    invoke_r0(LC_TACH_1F9);
    check(read_be16_ram(RAM_TACH_180_HI) == 32800u, "0x180 publishes 32800",
          read_be16_ram(RAM_TACH_180_HI), 32800u);
    check(read_be16_ram(RAM_TACH_1F9_HI) == 32800u, "0x1F9 publishes 32800",
          read_be16_ram(RAM_TACH_1F9_HI), 32800u);

    /* Holding RES/+ does not double-step. */
    step_tick();
    check(S16(LC_ADJ + 0x02u) == 8, "held RES does not double-step", (uint32_t)S16(LC_ADJ + 0x02u), 8u);

    /* MSCF v2 tach_mode != 0 owns 0x180 ahead of Launch Control. */
    R8(RAM_CF_TACH_MODE) = 1u;
    R8(RAM_CF_TACH_MODE + 1u) = 2u; /* slot 2 -> 0x3E80 (2000 RPM) */
    write_be16_ram(RAM_TACH_180_HI, 6000u);
    invoke_r0(LC_TACH_180);
    check(read_be16_ram(RAM_TACH_180_HI) == 0x3E80u, "MSCF v2 tach has priority over LC",
          read_be16_ram(RAM_TACH_180_HI), 0x3E80u);
    R8(RAM_CF_TACH_MODE) = 0u;

    /* Menu open blocks SET/- and holding SET/- across menu close does not fire a false edge. */
    R8(RAM_CF_MENU_PHASE) = 2u;
    R8(RAM_BUTTON) = 0x08u;
    step_tick();
    check(S16(LC_ADJ + 0x02u) == 8, "menu open blocks SET", (uint32_t)S16(LC_ADJ + 0x02u), 8u);
    R8(RAM_CF_MENU_PHASE) = 0u;
    step_tick();
    check(S16(LC_ADJ + 0x02u) == 8, "no spurious edge when menu closes", (uint32_t)S16(LC_ADJ + 0x02u), 8u);

    /* Release then fresh SET/- steps 328 -> 320 (offset back to 0), then 320 -> 312 (-8). */
    R8(RAM_BUTTON) = 0x20u;
    step_tick();
    R8(RAM_BUTTON) = 0x08u;
    step_tick();
    check(S16(LC_ADJ + 0x02u) == 0, "fresh SET steps 328 -> 320", (uint32_t)S16(LC_ADJ + 0x02u), 0u);
    R8(RAM_BUTTON) = 0x20u;
    step_tick();
    R8(RAM_BUTTON) = 0x08u;
    step_tick();
    check(S16(LC_ADJ + 0x02u) == -8, "second SET steps 320 -> 312", (uint32_t)S16(LC_ADJ + 0x02u), (uint32_t)-8);
    check(R16(LC_ADJ + 0x0Cu) == 312u, "tach target == 312 native", R16(LC_ADJ + 0x0Cu), 312u);

    /* 4. Stationary Launch: brake + gas activates at target 312 (3900 RPM), clears tach. */
    R8(RAM_BUTTON) = 0x20u;
    R16(RAM_RPM) = 160u;    /* 2000 RPM, well below 312 - 32 = 280 */
    R16(RAM_PEDAL) = 150u;
    R16(RAM_APP1) = 800u;
    R16(RAM_APP2) = 800u;
    step_tick();
    check(R8(LC_BASE + 0x00u) == 1u, "Stationary activates to ACTIVE", R8(LC_BASE), 1u);
    check(R8(LC_BASE + 0x05u) == 1u, "branch == STATIONARY (1)", R8(LC_BASE + 0x05u), 1u);
    check(R16(LC_BASE + 0x14u) == 312u, "latched target_rpm == 312 (with live offset)",
          R16(LC_BASE + 0x14u), 312u);
    check(R16(LC_ADJ + 0x0Au) == 0u, "tach timer cleared on launch entry", R16(LC_ADJ + 0x0Au), 0u);
    check(R8(LC_BASE + 0x1Eu) == 0u, "below approach band -> active_max_trim == 0",
          R8(LC_BASE + 0x1Eu), 0u);

    /* Selector arbiter bypasses Map Switching while ACTIVE. */
    invoke_r0(LC_SEL_ARBITER);
    check(STUB_STOCK_ASCD == 1u, "selector arbiter calls stock ASCD while ACTIVE", STUB_STOCK_ASCD, 1u);

    /* Ignition adapter keeps stock timing (80) below approach band. */
    uint8_t cmd = step_ign(80u);
    check(cmd == 80u && R8(LC_EXT + 0x0Au) == 0u && R16(LC_BASE + 0x1Au) == 0u,
          "below approach band -> stock timing 80 and q=0", cmd, 80u);

    /* Dashboard feedback emits state 4 (0x40) while ACTIVE. */
    R8(RAM_FEEDBACK_551) = 0x02u;
    invoke_r0(LC_FEEDBACK_ARB);
    check(R8(RAM_FEEDBACK_551) == 0x42u, "ACTIVE emits 0x551 state 4", R8(RAM_FEEDBACK_551), 0x42u);

    /* Enter approach band at 280 native (312 - 32): 40 deg retard engages, q still 0. */
    R16(RAM_RPM) = 280u;
    step_tick();
    check(R8(LC_BASE + 0x1Eu) == 40u, "inside approach band -> active_max_trim == 40",
          R8(LC_BASE + 0x1Eu), 40u);
    cmd = step_ign(80u);
    check(cmd == 120u && R8(LC_EXT + 0x0Au) == 40u && R16(LC_BASE + 0x1Au) == 0u,
          "approach band applies 40 deg retard (120) with q=0", cmd, 120u);

    /* Enter soft zone (302 native -> err=-10, W=20 -> p=500, q=500) and hit ceiling (312 -> q=1000). */
    R16(RAM_RPM) = 302u;
    step_tick();
    check(R16(LC_EXT + 0x16u) == 500u && R16(LC_BASE + 0x1Au) == 500u,
          "soft zone mid-point p=500 q=500", R16(LC_BASE + 0x1Au), 500u);
    R16(RAM_RPM) = 312u;
    step_tick();
    check(R16(LC_BASE + 0x1Au) == 1000u, "at target RPM q=1000", R16(LC_BASE + 0x1Au), 1000u);

    /* Spark-cut actuator vetoes dwell and latches P030 marker 0x01. */
    step_spark_cut(0x01u); /* cold reset -> hold */
    uint8_t veto = step_spark_cut(0x01u);
    check(veto == 1u, "spark_cut sets dwell-start veto at q=1000", veto, 1u);
    check(R8(RAM_MISFIRE_LATCH) == 1u, "spark_cut sets P030 latch marker 1",
          R8(RAM_MISFIRE_LATCH), 1u);

    /* Regression: drop below approach band before next tooth ISR must NOT trigger STATE_CORRUPT! */
    R16(RAM_RPM) = 240u;
    step_tick();
    check(R8(LC_BASE + 0x00u) == 1u && R8(LC_BASE + 0x1Eu) == 0u,
          "drop below approach band stays ACTIVE with active_max_trim=0",
          R8(LC_BASE + 0x00u), 1u);
    step_tick(); /* second tick before tooth ISR: applied_trim is still 40 > active_max_trim=0 */
    check(R8(LC_BASE + 0x00u) == 1u && R8(LC_BASE + 0x01u) == 0u,
          "state_check accepts applied_trim > active_max_trim across approach-band exit",
          R8(LC_BASE + 0x01u), 0u);
    cmd = step_ign(80u);
    check(cmd == 80u && R8(LC_EXT + 0x0Au) == 0u, "next tooth ISR restores stock timing", cmd, 80u);

    /* Release brake while keeping pedal WOT -> immediate COOLDOWN (BRAKE_RELEASED = 18). */
    R8(RAM_BRAKE_FLAGS) = 0x00u;
    R16(RAM_PEDAL) = 170u;
    step_tick();
    check(R8(LC_BASE + 0x00u) == 2u && R8(LC_BASE + 0x01u) == 18u,
          "brake release aborts Stationary with BRAKE_RELEASED (18)",
          R8(LC_BASE + 0x01u), 18u);
    check(R16(LC_BASE + 0x1Au) == 0u, "q=0 immediately on brake release", R16(LC_BASE + 0x1Au), 0u);

    /* Rearm finishes in 98 ticks while brake is released even with WOT pedal and rising speed. */
    R8(RAM_CF_STAT_FLAGS) = 0x01u; /* moving */
    R16(RAM_SPEED) = 350u;
    R8(RAM_SPEED_RAW_HI) = 0x0Du;
    R8(RAM_SPEED_RAW_LO) = 0xACu;
    for (int i = 0; i < 98; i++) step_tick();
    check(R8(LC_BASE + 0x00u) == 0u && R8(LC_BASE + 0x05u) == 0u,
          "Stationary COOLDOWN rearms to IDLE while WOT moving", R8(LC_BASE), 0u);

    /* 14 quiet armed events in IDLE clear P030 marker 1 -> 0. */
    for (int i = 0; i < 15; i++) step_spark_cut(0x01u);
    check(R8(RAM_MISFIRE_LATCH) == 0u, "14 quiet events clear P030 latch", R8(RAM_MISFIRE_LATCH), 0u);

    /* Selector arbiter returns to Map Switching host in IDLE. */
    invoke_r0(LC_SEL_ARBITER);
    check(STUB_MS_SEL_CALLS == 1u, "selector arbiter calls Map Switching host in IDLE",
          STUB_MS_SEL_CALLS, 1u);

    /* 5. Rolling Launch: CANCEL speed capture + non-positive integrator clamp (I <= 0). */
    R16(RAM_SPEED) = 500u; /* 50.0 km/h */
    R8(RAM_SPEED_RAW_HI) = 0x13u;
    R8(RAM_SPEED_RAW_LO) = 0x88u;
    R16(RAM_RPM) = 280u;
    R16(RAM_PEDAL) = 150u;
    R8(RAM_BRAKE_FLAGS) = 0x00u;
    R8(RAM_BUTTON) = 0x02u; /* CANCEL rising edge */
    step_tick();
    check(R8(LC_BASE + 0x00u) == 1u && R8(LC_BASE + 0x05u) == 2u,
          "Rolling activates to ACTIVE branch=2", R8(LC_BASE + 0x05u), 2u);
    check(R16(LC_BASE + 0x0Cu) == 500u, "Rolling latched target_speed == 500",
          R16(LC_BASE + 0x0Cu), 500u);
    cmd = step_ign(80u);
    check(cmd == 100u && R8(LC_EXT + 0x0Au) == 20u, "Rolling applies 20 deg trim (100)", cmd, 100u);

    /* Pre-throttle dip to 47.5 km/h (e = -25) for 10 ticks: integrator MUST stay 0 (I <= 0)! */
    R16(RAM_SPEED) = 475u;
    for (int i = 0; i < 10; i++) {
        step_tick();
        check(S16(LC_BASE + 0x12u) == 0, "Rolling integrator never winds up positive",
              (uint32_t)S16(LC_BASE + 0x12u), 0u);
    }

    /* Above target 51.0 km/h (e = +10): u_p=250, I=-40 (I>>4=-3) -> command=247,
     * u rate-limits 1000 -> 980 (u_rate_limit=20) >= E(20) so F-compensation holds q=0. */
    R16(RAM_SPEED) = 510u;
    step_tick();
    check(S16(LC_BASE + 0x12u) == -40, "Rolling integrator goes negative (-40)",
          (uint32_t)S16(LC_BASE + 0x12u), (uint32_t)-40);
    check(R16(LC_BASE + 0x16u) == 247u, "Rolling pre-rate-limit command == 247",
          R16(LC_BASE + 0x16u), 247u);
    check(R16(LC_BASE + 0x0Eu) == 980u && R16(LC_BASE + 0x1Au) == 0u,
          "Rolling u rate-limits to 980 and F-compensation holds q=0 above E(20)",
          R16(LC_BASE + 0x0Eu), 980u);

    /* Sustained overspeed 53.0 km/h (e = +30) for 20 ticks: u drops to 580 < E(20) -> q > 0. */
    R16(RAM_SPEED) = 530u;
    for (int i = 0; i < 20; i++) step_tick();
    check(R16(LC_BASE + 0x0Eu) == 580u, "Rolling u reaches 580 after 20 ticks",
          R16(LC_BASE + 0x0Eu), 580u);
    check(R16(LC_BASE + 0x1Au) > 0u, "Rolling computes nonzero F-compensated q below E(20)",
          R16(LC_BASE + 0x1Au), 1u);

    /* Dip back below target: negative integrator unwinds back to 0 and stops at 0. */
    R16(RAM_SPEED) = 470u;
    for (int i = 0; i < 30; i++) step_tick();
    check(S16(LC_BASE + 0x12u) == 0, "Rolling integrator unwinds to 0, never > 0",
          (uint32_t)S16(LC_BASE + 0x12u), 0u);

    /* Release CANCEL -> BUTTON_RELEASED (7), COOLDOWN -> IDLE after 98 released ticks. */
    R8(RAM_BUTTON) = 0x20u;
    step_tick();
    check(R8(LC_BASE + 0x00u) == 2u && R8(LC_BASE + 0x01u) == 7u,
          "Rolling release aborts with BUTTON_RELEASED (7)", R8(LC_BASE + 0x01u), 7u);
    for (int i = 0; i < 98; i++) step_tick();
    check(R8(LC_BASE + 0x00u) == 0u, "Rolling rearms to IDLE", R8(LC_BASE), 0u);

    /* 6. Moving brake + light pedal without CANCEL must NOT assert TRIGGER_HELD or state 5. */
    R8(RAM_MS_INDEX) = 0u; /* Map 1 (disabled) */
    R8(RAM_BRAKE_FLAGS) = 0x80u;
    R16(RAM_PEDAL) = 20u;
    R8(RAM_BUTTON) = 0x20u;
    step_tick();
    check((R16(LC_BASE + 0x02u) & 0x0020u) == 0u, "moving brake+pedal leaves TRIGGER_HELD=0",
          R16(LC_BASE + 0x02u), 0u);
    R8(RAM_FEEDBACK_551) = 0x02u;
    invoke_r0(LC_FEEDBACK_ARB);
    check(R8(RAM_FEEDBACK_551) == 0x02u, "moving brake+pedal leaves 0x551 untouched",
          R8(RAM_FEEDBACK_551), 0x02u);

    /* Stationary brake+gas on disabled Map 1 DOES assert TRIGGER_HELD -> state 5 (0x52). */
    R16(RAM_SPEED) = 0u;
    R8(RAM_SPEED_RAW_HI) = 0u;
    R8(RAM_SPEED_RAW_LO) = 0u;
    R16(RAM_PEDAL) = 150u;
    step_tick();
    check(R8(LC_BASE + 0x01u) == 3u && (R16(LC_BASE + 0x02u) & 0x0020u) == 0x0020u,
          "stationary brake+gas on disabled map sets MAP_DISABLED + TRIGGER_HELD",
          R16(LC_BASE + 0x02u), 0x20u);
    R8(RAM_FEEDBACK_551) = 0x02u;
    invoke_r0(LC_FEEDBACK_ARB);
    check(R8(RAM_FEEDBACK_551) == 0x52u, "failed stationary attempt emits state 5",
          R8(RAM_FEEDBACK_551), 0x52u);

    /* 7. Exhaustive coverage sections across all 13 assembly units. */
    test_validator_exhaustive();
    test_state_check_exhaustive();
    test_live_adjust_and_tach_exhaustive();
    test_actuators_and_feedback_exhaustive();
    test_engine_branches_exhaustive();

    printf("VQ_SH_ELF_LAUNCH_CONTROL status=PASS checks=%u\n", checks);
    return 0;
}
