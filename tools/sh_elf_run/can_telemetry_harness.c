#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#include "can-telemetry-identity.h"

#define TEST_RAM_BASE 0x01000000U
#define TELEMETRY_STATE 0xffff5e00U
#define TELEMETRY_ACTIVE_SIZE 0x1a0U
#define BANK_A 0xffff5e20U
#define BANK_B 0xffff5e68U
#define BANK_STRIDE 10U
#define WATCH_STATE 0xffff5eb0U
#define CONFIG 0x000d4e00U
#define TABLE 0x000d4c00U
#define MAIN_WRAPPER 0x000d4280U
#define KNOCK_WRAPPER 0x000d42b0U
#define STARTUP_WRAPPER 0x000d42f0U
#define MAP_SELECTOR_STATE 0xffff5d00U
#define CAPTURE 0x000d4340U
#define WATCH_SLOT 0x000d4470U
#define CRC16_ENTRY 0x000d44c0U
#define BUILD_BANK 0x000d4514U
#define KNOCK_MARGIN_WRAPPER 0x000d4600U
#define REQUEST_FRAME 0x000d46d0U
#define SLE1_ISR 0x000d4800U
#define COMPLETION 0x000d4880U
#define CONTROL_DISPATCH 0x000d49f0U
#define HCAN1_INIT_WRAPPER 0x000d4e10U
#define CONTROL_POLL 0x000d4e80U
#define ECU_CONTROL_DISPATCH 0x000d5040U

#define CF_RAM_BASE 0xffff6000U
#define LC_STATE_BASE 0xffff5d40U
#define LC_LIVE_ADJ_BASE 0xffff6120U
#define RI_CAN_CMD_ADDR 0xffff622bU
#define LC_CONFIG_ADDR 0x000d6320U
#define MSCF_CONFIG_ADDR 0x000d6800U
#define RI_CONFIG_ADDR 0x000d8000U
#define PORT_READY_BYTE 0xffff4185U
#define HCAN1_INIT_BYTE 0xffff4195U
#define APP1_WORD 0xffff269eU
#define APP2_WORD 0xffff26a2U

#define KNOCK_COUNT 0xffff2142U
#define KNOCK_MASK 0xffff2150U
#define KNOCK_SELECTOR 0x00008b3dU
#define KNOCK_CHANNEL_PRIMARY 0xffff11deU
#define KNOCK_CHANNEL_ALTERNATE 0xffff2143U
#define KNOCK_METRIC 0xffff21d8U
#define KNOCK_THRESHOLD 0xffff2144U
#define KNOCK_MARGIN_OFFSET 16U
#define KNOCK_MARGIN_IDLE 32767U
#define EVALUATOR_STAGE 0x0100ff00U

#define TXPR1 0xffffd820U
#define TXACK1 0xffffd830U
#define ABACK1 0xffffd838U
#define IRR1 0xffffd808U
#define RXPR1 0xffffd840U
#define RFPR1 0xffffd848U
#define MBIMR1 0xffffd850U
#define UMSR1 0xffffd858U
#define MAILBOX_CTRL 0xffffdc40U
#define MAILBOX_DATA 0xffffdc48U
#define CONTROL_MAILBOX 0xffffdce0U
#define CONTROL_MAILBOX_DATA 0xffffdce8U
#define CONTROL_MAILBOX_MASK 0x8000U
#define STOCK_ACTIVITY 0xffffa56fU
#define MAILBOX26_MASK 0x0400U
#define MAILBOX28_MASK 0x1000U

#define BASE_CAN_ID 0x06f0U

extern uint32_t invoke_r4(uint32_t entry, uint32_t argument);
extern uint32_t invoke_r0(uint32_t entry);
extern uint32_t invoke_r4_r5(uint32_t entry, uint32_t arg_r4, uint32_t arg_r5);
extern void invoke_exception_probe(uint32_t *registers);

static size_t case_count;
static const uint8_t configuration[16] = TELEMETRY_CONFIGURATION;

static volatile uint8_t *ram_pointer(uint32_t original)
{
    return (volatile uint8_t *)(uintptr_t)(
        TEST_RAM_BASE + (original & 0xffffU));
}

static volatile uint8_t *rom_pointer(uint32_t address)
{
    return (volatile uint8_t *)(uintptr_t)address;
}

static void fill_bytes(volatile uint8_t *target, size_t size, uint8_t value)
{
    size_t index;

    for (index = 0; index < size; ++index)
        target[index] = value;
}

static uint16_t read_u16(const volatile uint8_t *source)
{
    return (uint16_t)(((uint16_t)source[0] << 8) | source[1]);
}

static uint32_t read_u32(const volatile uint8_t *source)
{
    return ((uint32_t)source[0] << 24) | ((uint32_t)source[1] << 16)
        | ((uint32_t)source[2] << 8) | source[3];
}

static void write_u16(volatile uint8_t *target, uint16_t value)
{
    target[0] = (uint8_t)(value >> 8);
    target[1] = (uint8_t)(value & 0xffU);
}

static void write_u32(volatile uint8_t *target, uint32_t value)
{
    target[0] = (uint8_t)(value >> 24);
    target[1] = (uint8_t)((value >> 16) & 0xffU);
    target[2] = (uint8_t)((value >> 8) & 0xffU);
    target[3] = (uint8_t)(value & 0xffU);
}

static uint16_t crc16_ccitt(const uint8_t *data, size_t length)
{
    uint16_t crc = 0xffffU;
    size_t i;
    int bit;

    for (i = 0; i < length; ++i) {
        crc ^= (uint16_t)((uint16_t)data[i] << 8);
        for (bit = 0; bit < 8; ++bit) {
            if (crc & 0x8000U)
                crc = (uint16_t)((crc << 1) ^ 0x1021U);
            else
                crc = (uint16_t)(crc << 1);
        }
    }
    return crc;
}

static void make_cmd(
    uint8_t out[8],
    uint8_t op,
    uint8_t b1,
    uint8_t b2,
    uint8_t b3,
    uint8_t b4,
    uint8_t b5)
{
    uint16_t crc;

    out[0] = op;
    out[1] = b1;
    out[2] = b2;
    out[3] = b3;
    out[4] = b4;
    out[5] = b5;
    crc = crc16_ccitt(out, 6);
    out[6] = (uint8_t)(crc >> 8);
    out[7] = (uint8_t)(crc & 0xffU);
}

static int fail(const char *label, uint32_t actual, uint32_t expected)
{
    printf(
        "VQ_SH_ELF_CAN_TELEMETRY status=FAIL case=%s actual=0x%08lx "
        "expected=0x%08lx\n",
        label,
        (unsigned long)actual,
        (unsigned long)expected);
    return 0;
}

static int expect_u32(const char *label, uint32_t actual, uint32_t expected)
{
    if (actual != expected)
        return fail(label, actual, expected);
    ++case_count;
    return 1;
}

static int expect_bytes(
    const char *label,
    const volatile uint8_t *actual,
    const uint8_t *expected,
    size_t size)
{
    size_t index;

    for (index = 0; index < size; ++index) {
        if (actual[index] != expected[index])
            return fail(label, actual[index], expected[index]);
    }
    ++case_count;
    return 1;
}

static void restore_configuration(void)
{
    size_t index;
    volatile uint8_t *config = rom_pointer(CONFIG);

    for (index = 0; index < sizeof(configuration); ++index)
        config[index] = configuration[index];
}

static void reset_environment(void)
{
    fill_bytes((volatile uint8_t *)(uintptr_t)TEST_RAM_BASE, 65536U, 0x00U);
    restore_configuration();
}

static void seed_telemetry_sources(void)
{
    size_t index;
    const volatile uint8_t *table = rom_pointer(TABLE);

    for (index = 0; index < 72U; ++index) {
        uint32_t pointer = read_u32(table + index * 4U);
        if (pointer >= TEST_RAM_BASE && pointer < TEST_RAM_BASE + 65536U) {
            uint32_t offset = pointer - TEST_RAM_BASE;
            if (offset >= (TELEMETRY_STATE & 0xffffU)
                && offset < ((TELEMETRY_STATE & 0xffffU) + TELEMETRY_ACTIVE_SIZE))
                continue;
            *(volatile uint8_t *)(uintptr_t)pointer = (uint8_t)(0x21U + index);
        }
    }
}

static void arm_control_frame(uint16_t control0, uint8_t dlc, const uint8_t payload[8])
{
    size_t i;
    volatile uint8_t *mb = ram_pointer(CONTROL_MAILBOX);

    write_u16(mb, control0);
    mb[5] = dlc;
    for (i = 0; i < 8; ++i)
        ram_pointer(CONTROL_MAILBOX_DATA)[i] = payload[i];
    write_u16(ram_pointer(RXPR1), CONTROL_MAILBOX_MASK);
    write_u16(ram_pointer(RFPR1), 0U);
    write_u16(ram_pointer(UMSR1), 0U);
}

static void signal_ack(uint16_t mask)
{
    write_u16(ram_pointer(TXACK1), mask);
    write_u16(ram_pointer(ABACK1), 0U);
    write_u16(ram_pointer(IRR1), 0U);
}

static void signal_abort(uint16_t mask)
{
    write_u16(ram_pointer(TXACK1), 0U);
    write_u16(ram_pointer(ABACK1), mask);
    write_u16(ram_pointer(IRR1), 0U);
}

static void emit_wire_frame_line(uint16_t can_id, const volatile uint8_t *data)
{
    printf(
        "WIRE_FRAME id=0x%03x data=%02x%02x%02x%02x%02x%02x%02x%02x\n",
        (unsigned)can_id,
        (unsigned)data[0], (unsigned)data[1], (unsigned)data[2], (unsigned)data[3],
        (unsigned)data[4], (unsigned)data[5], (unsigned)data[6], (unsigned)data[7]);
}

enum config_mutation {
    CONFIG_MAGIC = 0,
    CONFIG_VERSION = 1,
    CONFIG_ENABLED_HIGH = 2,
    CONFIG_RESERVED4 = 3,
    CONFIG_RESERVED5 = 4,
    CONFIG_DIVISOR_ZERO = 5,
    CONFIG_RESERVED7 = 6,
    CONFIG_CAN_ID_ZERO = 7,
    CONFIG_CAN_ID_HIGH = 8,
    CONFIG_SCHEMA_CRC = 9,
    CONFIG_INTEGRITY = 10,
    CONFIG_MUTATION_COUNT = 11,
};

static void mutate_configuration(enum config_mutation mutation)
{
    volatile uint8_t *config = rom_pointer(CONFIG);

    restore_configuration();
    switch (mutation) {
    case CONFIG_MAGIC:
        config[0] ^= 0x01U;
        break;
    case CONFIG_VERSION:
        config[2] = (uint8_t)(TELEMETRY_PROTOCOL_VERSION + 1U);
        break;
    case CONFIG_ENABLED_HIGH:
        config[3] = 2U;
        break;
    case CONFIG_RESERVED4:
        config[4] = 1U;
        break;
    case CONFIG_RESERVED5:
        config[5] = 1U;
        break;
    case CONFIG_DIVISOR_ZERO:
        config[6] = 0U;
        break;
    case CONFIG_RESERVED7:
        config[7] = 1U;
        break;
    case CONFIG_CAN_ID_ZERO:
        write_u16(config + 8, 0U);
        break;
    case CONFIG_CAN_ID_HIGH:
        write_u16(config + 8, (uint16_t)(TELEMETRY_MAX_BASE_CAN_ID + 1U));
        break;
    case CONFIG_SCHEMA_CRC:
        config[10] ^= 0x01U;
        break;
    case CONFIG_INTEGRITY:
        config[15] ^= 0x01U;
        break;
    case CONFIG_MUTATION_COUNT:
        break;
    }
}

static int test_startup_and_wrappers(void)
{
    size_t i;
    volatile uint8_t *state = ram_pointer(TELEMETRY_STATE);
    volatile uint8_t *map_state = ram_pointer(MAP_SELECTOR_STATE);

    reset_environment();
    fill_bytes(state, TELEMETRY_ACTIVE_SIZE, 0xa5U);
    fill_bytes(map_state, 0x3cU, 0x5aU);

    (void)invoke_r4(STARTUP_WRAPPER, 0U);
    for (i = 0; i < TELEMETRY_ACTIVE_SIZE; ++i) {
        if (i >= KNOCK_MARGIN_OFFSET && i < KNOCK_MARGIN_OFFSET + 12U) {
            uint8_t expected = ((i - KNOCK_MARGIN_OFFSET) & 1U) ? 0xffU : 0x7fU;
            if (!expect_u32("startup-margin", state[i], expected))
                return 0;
        } else {
            if (!expect_u32("startup-clear", state[i], 0U))
                return 0;
        }
    }
    if (!expect_u32("startup-chains-map", map_state[0], 0U))
        return 0;

    /* Knock interval wrapper latches count & channel mask into state+0x0C/+0x0D. */
    ram_pointer(KNOCK_COUNT)[0] = 0x07U;
    ram_pointer(KNOCK_MASK)[0] = 0x2aU;
    (void)invoke_r4(KNOCK_WRAPPER, 0U);
    if (!expect_u32("knock-latch-count", state[0x0c], 0x07U))
        return 0;
    if (!expect_u32("knock-latch-mask", state[0x0d], 0x2aU))
        return 0;

    /* Main wrapper polls control and captures one snapshot. */
    seed_telemetry_sources();
    (void)invoke_r4(MAIN_WRAPPER, 0U);
    if (!expect_u32("main-tx-busy", state[0x02], 1U))
        return 0;
    if (!expect_u32("main-txpr", read_u16(ram_pointer(TXPR1)), MAILBOX26_MASK))
        return 0;
    if (!expect_u32("main-mb-id", read_u16(ram_pointer(MAILBOX_CTRL)), (uint16_t)(BASE_CAN_ID << 4)))
        return 0;
    return 1;
}

static int run_margin_case(
    const char *label,
    uint8_t selector,
    uint8_t primary,
    uint8_t alternate,
    uint32_t metric_u32,
    uint16_t threshold_u16,
    uint16_t expected_slot_value,
    uint8_t expected_slot_index)
{
    volatile uint8_t *stage = (volatile uint8_t *)(uintptr_t)EVALUATOR_STAGE;
    volatile uint8_t *state = ram_pointer(TELEMETRY_STATE);
    uint8_t channel = (selector & 0x08U) ? alternate : primary;
    uint32_t metric_addr = KNOCK_METRIC
        + ((channel >= 1U && channel <= 6U) ? (uint32_t)(channel - 1U) * 4U : 0U);
    uint32_t threshold_addr = KNOCK_THRESHOLD
        + ((channel >= 1U && channel <= 6U) ? (uint32_t)(channel - 1U) * 2U : 0U);

    rom_pointer(KNOCK_SELECTOR)[0] = selector;
    ram_pointer(KNOCK_CHANNEL_PRIMARY)[0] = primary;
    ram_pointer(KNOCK_CHANNEL_ALTERNATE)[0] = alternate;
    write_u32(ram_pointer(metric_addr), 0x80000000U);
    write_u16(ram_pointer(threshold_addr), threshold_u16);
    write_u32(stage, (uint32_t)(uintptr_t)ram_pointer(metric_addr));
    write_u32(stage + 4, metric_u32);
    write_u32(stage + 8, 0U);

    (void)invoke_r4(KNOCK_MARGIN_WRAPPER, 0U);
    if (!expect_u32(label, read_u32(stage + 8), 1U))
        return 0;
    if (channel >= 1U && channel <= 6U && expected_slot_index >= 1U) {
        uint16_t actual = read_u16(state + KNOCK_MARGIN_OFFSET + (expected_slot_index - 1U) * 2U);
        if (!expect_u32(label, actual, expected_slot_value))
            return 0;
    }
    return 1;
}

static int test_knock_margin_wrapper(void)
{
    volatile uint8_t *state = ram_pointer(TELEMETRY_STATE);

    reset_environment();
    (void)invoke_r4(STARTUP_WRAPPER, 0U);

    /* Selector 0, channel 0 (invalid -> skip). */
    if (!run_margin_case("margin-zero", 0U, 0U, 0U, 0x80000100U, 0x0200U, KNOCK_MARGIN_IDLE, 1U))
        return 0;
    /* Selector 0x08 (alternate), channel 7 (invalid > 6 -> skip). */
    if (!run_margin_case("margin-high", 0x08U, 1U, 7U, 0x80000100U, 0x0200U, KNOCK_MARGIN_IDLE, 1U))
        return 0;
    /* Selector 0, channel 1: margin = 0x0200 - 0x0100 = +0x0100 < 0x7FFF -> latches. */
    if (!run_margin_case("margin-ch1-pos", 0U, 1U, 2U, 0x80000100U, 0x0200U, 0x0100U, 1U))
        return 0;
    /* Higher margin +0x0180 does NOT replace +0x0100. */
    if (!run_margin_case("margin-ch1-keep", 0U, 1U, 2U, 0x80000080U, 0x0200U, 0x0100U, 1U))
        return 0;
    /* Negative margin (knock! metric > threshold): 0x0100 - 0x0200 = -0x0100 = 0xFF00 < +0x0100. */
    if (!run_margin_case("margin-ch1-neg", 0U, 1U, 2U, 0x80000200U, 0x0100U, 0xff00U, 1U))
        return 0;
    /* Selector 0x08 (alternate), channel 6: clamps negative overflow to -32768 (0x8000). */
    if (!run_margin_case("margin-ch6-clamp-lo", 0x08U, 1U, 6U, 0x80020000U, 0x0000U, 0x8000U, 6U))
        return 0;
    if (!expect_u32("margin-ch2-idle", read_u16(state + KNOCK_MARGIN_OFFSET + 2U), KNOCK_MARGIN_IDLE))
        return 0;
    return 1;
}

static int test_config_validation_all_callers(void)
{
    enum config_mutation mutation;
    uint8_t cmd[8];
    volatile uint8_t *state = ram_pointer(TELEMETRY_STATE);

    make_cmd(cmd, 0x01U, 0, 0, 0, 0, 0);

    for (mutation = CONFIG_MAGIC; mutation < CONFIG_MUTATION_COUNT; ++mutation) {
        /* 1. capture rejects invalid config. */
        reset_environment();
        mutate_configuration(mutation);
        (void)invoke_r4(CAPTURE, 0U);
        if (!expect_u32("cfg-capture-reject", state[0x02], 0U))
            return 0;

        /* 2. control_poll rejects invalid config. */
        reset_environment();
        arm_control_frame((uint16_t)((BASE_CAN_ID + TELEMETRY_CONTROL_CAN_ID_OFFSET) << 4), 8U, cmd);
        mutate_configuration(mutation);
        (void)invoke_r4(CONTROL_POLL, 0U);
        if (!expect_u32("cfg-poll-reject", state[0x0b], 0U))
            return 0;

        /* 3. hcan1_init_wrapper rejects invalid config and preserves stock r0=1. */
        reset_environment();
        mutate_configuration(mutation);
        if (!expect_u32("cfg-init-reject", invoke_r0(HCAN1_INIT_WRAPPER), 1U))
            return 0;
        if (!expect_u32("cfg-init-mb-unchanged", read_u16(ram_pointer(CONTROL_MAILBOX) + 4), 0U))
            return 0;
    }

    /* Valid hcan1_init_wrapper configures mailbox 31 for 0x6FF, DLC=8, RX. */
    reset_environment();
    if (!expect_u32("init-valid-ret", invoke_r0(HCAN1_INIT_WRAPPER), 1U))
        return 0;
    if (!expect_u32(
            "init-mb31-id",
            read_u16(ram_pointer(CONTROL_MAILBOX)),
            (uint16_t)((BASE_CAN_ID + TELEMETRY_CONTROL_CAN_ID_OFFSET) << 4)))
        return 0;
    if (!expect_u32("init-mb31-ctrl1", read_u16(ram_pointer(CONTROL_MAILBOX) + 4), 0x0208U))
        return 0;
    if (!expect_u32("init-mbimr1", read_u16(ram_pointer(MBIMR1)), CONTROL_MAILBOX_MASK))
        return 0;
    return 1;
}

static int test_capture_controls_and_overruns(void)
{
    volatile uint8_t *state = ram_pointer(TELEMETRY_STATE);
    volatile uint8_t *config = rom_pointer(CONFIG);

    /* Disabled in ROM + autostart=0 + override=0 -> capture does nothing. */
    reset_environment();
    config[3] = 0U;
    (void)invoke_r4(CAPTURE, 0U);
    if (!expect_u32("cap-disabled", state[0x02], 0U))
        return 0;

    /* Autostart bit 4 enables capture even when ROM enabled=0. */
    state[0x07] = 0x10U;
    (void)invoke_r4(CAPTURE, 0U);
    if (!expect_u32("cap-autostart", state[0x02], 1U))
        return 0;

    /* Override=2 stops capture even when ROM enabled=1 & autostart=1. */
    reset_environment();
    state[0x07] = 0x10U;
    state[0x0b] = 2U;
    (void)invoke_r4(CAPTURE, 0U);
    if (!expect_u32("cap-override-stop", state[0x02], 0U))
        return 0;

    /* Override=1 forces capture even when ROM enabled=0 & autostart=0. */
    reset_environment();
    config[3] = 0U;
    state[0x0b] = 1U;
    (void)invoke_r4(CAPTURE, 0U);
    if (!expect_u32("cap-override-start", state[0x02], 1U))
        return 0;

    /* Tick divisor = 2 skips first tick, transmits on second. */
    reset_environment();
    config[6] = 2U;
    (void)invoke_r4(CAPTURE, 0U);
    if (!expect_u32("cap-div-skip-busy", state[0x02], 0U))
        return 0;
    if (!expect_u32("cap-div-skip-cnt", state[0x0a], 1U))
        return 0;
    (void)invoke_r4(CAPTURE, 0U);
    if (!expect_u32("cap-div-due-busy", state[0x02], 1U))
        return 0;
    if (!expect_u32("cap-div-due-cnt", state[0x0a], 0U))
        return 0;

    /* Idle builds into Bank A when active_bank==1 (publishes bank 0). */
    reset_environment();
    state[0x00] = 1U;
    (void)invoke_r4(CAPTURE, 0U);
    if (!expect_u32("cap-idle-bank-a", state[0x00], 0U))
        return 0;

    /* Busy + pending=0 -> builds into Bank B (when active==0) without overrun. */
    (void)invoke_r4(CAPTURE, 0U);
    if (!expect_u32("cap-busy-pending-b", state[0x01], 1U))
        return 0;
    if (!expect_u32("cap-busy-no-ovr", state[0x0e], 0U))
        return 0;

    /* Busy + pending=1 -> overrun bit 0 + increment; also test saturation at 0xFF and active==1 -> Bank A. */
    (void)invoke_r4(CAPTURE, 0U);
    if (!expect_u32("cap-ovr-flag", state[0x07] & 1U, 1U))
        return 0;
    if (!expect_u32("cap-ovr-cnt-1", state[0x0e], 1U))
        return 0;
    state[0x00] = 1U;
    state[0x0e] = 0xffU;
    (void)invoke_r4(CAPTURE, 0U);
    if (!expect_u32("cap-ovr-sat", state[0x0e], 0xffU))
        return 0;
    return 1;
}

static int test_control_commands_and_watch_protocol(void)
{
    uint8_t cmd[8];
    volatile uint8_t *state = ram_pointer(TELEMETRY_STATE);
    volatile uint8_t *watch = ram_pointer(WATCH_STATE);
    uint8_t reject_before;

    reset_environment();
    (void)invoke_r4(STARTUP_WRAPPER, 0U);

    /* 1. No RXPR & no RFPR -> early return. */
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-idle", watch[0x01], 0U))
        return 0;

    /* 2. RFPR only -> clears RXPR/RFPR/UMSR without decoding. */
    write_u16(ram_pointer(RFPR1), CONTROL_MAILBOX_MASK);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-rfpr-cleared", read_u16(ram_pointer(RFPR1)), CONTROL_MAILBOX_MASK))
        return 0;

    /* 3. Extended ID frame rejected cleanly. */
    make_cmd(cmd, 0x01U, 0, 0, 0, 0, 0);
    arm_control_frame((uint16_t)(((BASE_CAN_ID + 0x0fU) << 4) | 0x0008U), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-ext-ignored", state[0x0b], 0U))
        return 0;

    /* 4. DLC != 8 rejected cleanly. */
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 7U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-dlc-ignored", state[0x0b], 0U))
        return 0;

    /* 5. Bad CRC -> error 1 (CRC), reject count bumps. */
    cmd[7] ^= 0xffU;
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-bad-crc", watch[0x01], 0x11U))
        return 0;

    /* 6. Unknown opcode -> error 2 (OPCODE). */
    make_cmd(cmd, 0x77U, 0, 0, 0, 0, 0);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-bad-op", watch[0x01], 0x22U))
        return 0;

    /* 7. START bad arg (byte 1 != 0 and byte 4 != 0) -> error 3 (ARG). */
    make_cmd(cmd, 0x01U, 1, 0, 0, 0, 0);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-start-bad1", watch[0x01], 0x33U))
        return 0;
    make_cmd(cmd, 0x01U, 0, 0, 0, 1, 0);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-start-bad4", watch[0x01], 0x43U))
        return 0;

    /* 8. START valid -> override=1, cmd_status low nibble cleared, reject count preserved. */
    make_cmd(cmd, 0x01U, 0, 0, 0, 0, 0);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-start-ok-ov", state[0x0b], 1U))
        return 0;
    if (!expect_u32("ctrl-start-ok-st", watch[0x01], 0x40U))
        return 0;

    /* 9. STOP bad arg & valid. */
    make_cmd(cmd, 0x02U, 0, 1, 0, 0, 0);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-stop-bad", watch[0x01], 0x53U))
        return 0;
    state[0x01] = 1U;
    state[0x0a] = 3U;
    make_cmd(cmd, 0x02U, 0, 0, 0, 0, 0);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-stop-ok-ov", state[0x0b], 2U))
        return 0;
    if (!expect_u32("ctrl-stop-ok-pend", state[0x01], 0U))
        return 0;

    /* 10. AUTOSTART bad args (b2..3, b4..5, b1 > 1) & valid ON/OFF (preserves bits 0..3). */
    make_cmd(cmd, 0x03U, 0, 1, 0, 0, 0);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-auto-bad2", watch[0x01] & 0x0fU, 3U))
        return 0;
    make_cmd(cmd, 0x03U, 0, 0, 0, 0, 1);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-auto-bad5", watch[0x01] & 0x0fU, 3U))
        return 0;
    make_cmd(cmd, 0x03U, 2, 0, 0, 0, 0);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-auto-badval", watch[0x01] & 0x0fU, 3U))
        return 0;
    state[0x07] = 0x25U;
    make_cmd(cmd, 0x03U, 1, 0, 0, 0, 0);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-auto-on", state[0x07], 0x15U))
        return 0;
    state[0x07] = 0x35U;
    make_cmd(cmd, 0x03U, 0, 0, 0, 0, 0);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-auto-off", state[0x07], 0x05U))
        return 0;

    /* 11. WATCH_CLEAR bad arg & valid. */
    make_cmd(cmd, 0x10U, 1, 0, 0, 0, 0);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-wclr-bad", watch[0x01] & 0x0fU, 3U))
        return 0;
    watch[0x00] = 0x42U;
    watch[0x02] = 0x02U;
    watch[0x06] = 0x03U;
    watch[0x0c] = 0x01U;
    make_cmd(cmd, 0x10U, 0, 0, 0, 0, 0);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ctrl-wclr-ok", watch[0x00], 0U))
        return 0;
    if (!expect_u32("ctrl-wclr-gen", watch[0x02], 0U))
        return 0;

    /* 12. WATCH_SLOT error branches (gen=0, gen>63, idx=7, bad width=3, unaligned, below/above window). */
    make_cmd(cmd, 0x11U, 0x00U, 0x01U, 0xffU, 0x10U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wslot-gen0", watch[0x01] & 0x0fU, 4U))
        return 0;

    make_cmd(cmd, 0x11U, 0x40U, 0x01U, 0xffU, 0x10U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wslot-gen64", watch[0x01] & 0x0fU, 4U))
        return 0;

    make_cmd(cmd, 0x11U, 0x01U, (uint8_t)((7U << 3) | 1U), 0xffU, 0x10U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wslot-idx7", watch[0x01] & 0x0fU, 4U))
        return 0;

    make_cmd(cmd, 0x11U, 0x01U, 0x03U, 0xffU, 0x10U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wslot-w3", watch[0x01] & 0x0fU, 4U))
        return 0;

    make_cmd(cmd, 0x11U, 0x01U, 0x02U, 0xffU, 0x10U, 0x01U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wslot-unalign2", watch[0x01] & 0x0fU, 4U))
        return 0;

    make_cmd(cmd, 0x11U, 0x01U, 0x04U, 0xffU, 0x10U, 0x02U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wslot-unalign4", watch[0x01] & 0x0fU, 4U))
        return 0;

    make_cmd(cmd, 0x11U, 0x01U, 0x01U, 0xfeU, 0xffU, 0xffU);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wslot-below", watch[0x01] & 0x0fU, 4U))
        return 0;

    make_cmd(cmd, 0x11U, 0x01U, 0x04U, 0xffU, 0xc0U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wslot-above", watch[0x01] & 0x0fU, 4U))
        return 0;

    /* 13. WATCH_COMMIT error branches. */
    /* gen==0 */
    make_cmd(cmd, 0x12U, 0x00U, 0x01U, 0x10U, 0x00U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wcom-gen0", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* gen != staged_gen */
    make_cmd(cmd, 0x12U, 0x05U, 0x01U, 0x10U, 0x00U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wcom-gen-mismatch", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* Stage 1 slot for gen=2, test byte5!=0, div_pow2>3, groups=0, groups>4, n0=0, n0>7, unused n!=0, unused mask!=0, mask mismatch, byte overflow. */
    /* 13a. byte5 != 0 */
    make_cmd(cmd, 0x11U, 0x02U, 0x01U, 0xffU, 0x10U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x12U, 0x02U, 0x01U, 0x10U, 0x00U, 0x01U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wcom-b5", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* 13b. div_pow2 > 3 */
    make_cmd(cmd, 0x11U, 0x02U, 0x01U, 0xffU, 0x10U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x12U, 0x02U, 0x41U, 0x10U, 0x00U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wcom-div4", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* 13c. groups == 0 */
    make_cmd(cmd, 0x11U, 0x02U, 0x01U, 0xffU, 0x10U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x12U, 0x02U, 0x00U, 0x10U, 0x00U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wcom-grp0", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* 13d. groups == 5 */
    make_cmd(cmd, 0x11U, 0x02U, 0x01U, 0xffU, 0x10U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x12U, 0x02U, 0x05U, 0x10U, 0x00U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wcom-grp5", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* 13e. active group count n0 == 0 */
    make_cmd(cmd, 0x11U, 0x02U, 0x01U, 0xffU, 0x10U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x12U, 0x02U, 0x01U, 0x00U, 0x00U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wcom-n0-zero", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* 13f. active group count n0 > 7 */
    make_cmd(cmd, 0x11U, 0x02U, 0x01U, 0xffU, 0x10U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x12U, 0x02U, 0x01U, 0x80U, 0x00U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wcom-n0-8", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* 13g. byte sum > 7 (two 4-byte slots = 8 bytes). */
    make_cmd(cmd, 0x11U, 0x02U, 0x04U, 0xffU, 0x10U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x11U, 0x02U, (uint8_t)((1U << 3) | 4U), 0xffU, 0x10U, 0x04U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x12U, 0x02U, 0x01U, 0x20U, 0x00U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wcom-bytes8", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* 13h. slot mask mismatch (staged slot 1 only, committing n0=1 expects slot 0). */
    make_cmd(cmd, 0x11U, 0x02U, (uint8_t)((1U << 3) | 1U), 0xffU, 0x10U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x12U, 0x02U, 0x01U, 0x10U, 0x00U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wcom-mask-mismatch", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* 13i. unused group has non-zero count n1=1. */
    make_cmd(cmd, 0x11U, 0x02U, 0x01U, 0xffU, 0x10U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x12U, 0x02U, 0x01U, 0x11U, 0x00U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wcom-unused-n1", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* 13j. unused group has staged slot in group 1 while committing groups=1. */
    make_cmd(cmd, 0x11U, 0x02U, 0x01U, 0xffU, 0x10U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x11U, 0x02U, (uint8_t)((1U << 6) | 1U), 0xffU, 0x10U, 0x01U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x12U, 0x02U, 0x01U, 0x10U, 0x00U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wcom-unused-mask", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* 14. Valid WATCH_COMMIT with div_pow2=0 (div=1), 1 group, exact 7 bytes (4+2+1). */
    reject_before = (uint8_t)(watch[0x01] & 0xf0U);
    make_cmd(cmd, 0x11U, 0x03U, (uint8_t)((0U << 6) | (0U << 3) | 4U), 0xffU, 0x30U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x11U, 0x03U, (uint8_t)((0U << 6) | (1U << 3) | 2U), 0xffU, 0x30U, 0x04U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x11U, 0x03U, (uint8_t)((0U << 6) | (2U << 3) | 1U), 0xffU, 0x30U, 0x06U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x12U, 0x03U, 0x01U, 0x30U, 0x00U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wcom-div1-state", watch[0x00], 0x03U))
        return 0;
    if (!expect_u32("wcom-div1-mask", watch[0x04], 0x00U))
        return 0;
    if (!expect_u32("wcom-div1-cmdst", watch[0x01], reject_before))
        return 0;

    /* 15. Valid WATCH_COMMIT with div_pow2=2 (div=4, hits shift loop >1x), 2 groups (g0: 7B, g1: 2B padded). */
    make_cmd(cmd, 0x11U, 0x04U, (uint8_t)((0U << 6) | (0U << 3) | 4U), 0xffU, 0x30U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x11U, 0x04U, (uint8_t)((0U << 6) | (1U << 3) | 2U), 0xffU, 0x30U, 0x04U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x11U, 0x04U, (uint8_t)((0U << 6) | (2U << 3) | 1U), 0xffU, 0x30U, 0x06U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x11U, 0x04U, (uint8_t)((1U << 6) | (0U << 3) | 2U), 0xffU, 0x30U, 0x08U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x12U, 0x04U, 0x22U, 0x31U, 0x00U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("wcom-div4-state", watch[0x00], 0x44U))
        return 0;
    if (!expect_u32("wcom-div4-mask", watch[0x04], 0x03U))
        return 0;
    return 1;
}

static int drain_active_bank_and_emit(int emit_wire)
{
    volatile uint8_t *state = ram_pointer(TELEMETRY_STATE);
    unsigned guard = 0U;

    while (state[0x02] == 1U) {
        uint16_t can_id = (uint16_t)(read_u16(ram_pointer(MAILBOX_CTRL)) >> 4);
        if (emit_wire)
            emit_wire_frame_line(can_id, ram_pointer(MAILBOX_DATA));
        signal_ack(MAILBOX26_MASK);
        (void)invoke_r4(COMPLETION, 0U);
        if (++guard > 16U)
            return fail("drain-loop", guard, 16U);
    }
    return 1;
}

static int test_eight_phase_schedule_and_watch_roundtrip(void)
{
    uint8_t cmd[8];
    unsigned tick;
    volatile uint8_t *state = ram_pointer(TELEMETRY_STATE);
    volatile uint8_t *watch = ram_pointer(WATCH_STATE);
    volatile uint8_t *bank_a = ram_pointer(BANK_A);
    volatile uint8_t *bank_b = ram_pointer(BANK_B);
    static const uint8_t watch_ram_values[10] = {
        0x11U, 0x22U, 0x33U, 0x44U, 0x55U, 0x66U, 0x77U, 0x00U, 0xaaU, 0xbbU,
    };

    reset_environment();
    (void)invoke_r4(STARTUP_WRAPPER, 0U);
    seed_telemetry_sources();

    /* Seed Dynamic Watch RAM targets at 0xFFFF3000..0xFFFF3009. */
    for (tick = 0; tick < sizeof(watch_ram_values); ++tick)
        ram_pointer(0xffff3000U + tick)[0] = watch_ram_values[tick];

    /* Configure 2-group Dynamic Watch, gen=5, div=2 (fires on even seq8: 0,2,4,6):
       sub_group 0: u32@0xFFFF3000 (4B), u16@0xFFFF3004 (2B), u8@0xFFFF3006 (1B) -> 7B
       sub_group 1: u16@0xFFFF3008 (2B) -> 2B + 5B zero pad. */
    make_cmd(cmd, 0x11U, 0x05U, (uint8_t)((0U << 6) | (0U << 3) | 4U), 0xffU, 0x30U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x11U, 0x05U, (uint8_t)((0U << 6) | (1U << 3) | 2U), 0xffU, 0x30U, 0x04U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x11U, 0x05U, (uint8_t)((0U << 6) | (2U << 3) | 1U), 0xffU, 0x30U, 0x06U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x11U, 0x05U, (uint8_t)((1U << 6) | (0U << 3) | 2U), 0xffU, 0x30U, 0x08U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    make_cmd(cmd, 0x12U, 0x05U, 0x12U, 0x31U, 0x00U, 0x00U);
    arm_control_frame((uint16_t)((BASE_CAN_ID + 0x0fU) << 4), 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("sched-watch-armed", watch[0x00], 0x45U))
        return 0;

    /* Run 16 ticks (two complete 8-phase cycles: phases 0..7 in both banks A and B). */
    for (tick = 0; tick < 16U; ++tick) {
        if (tick == 7U) {
            /* Set overrun fault bit 0 before phase 7 on bank A (tick 7 -> seq8=8? wait:
               tick 0 sets tick16=1 (seq8=1), so tick 6 sets tick16=7 (phase 7)!). */
            state[0x07] |= 0x01U;
        }
        if (tick == 6U) {
            state[0x07] |= 0x01U;
            state[0x07] |= 0x10U; /* autostart bit 4 must survive phase-7 fault clear */
        }
        if (tick == 14U) {
            /* Second phase 7 (seq8=15 -> odd bank!). */
            state[0x07] |= 0x02U;
        }
        /* Arm a distinct knock margin on channel 1 before phase 1 so we verify atomic rearm. */
        if (tick == 0U) {
            write_u16(state + KNOCK_MARGIN_OFFSET, 0x0042U);
        }
        (void)invoke_r4(CAPTURE, 0U);
        if (tick == 0U) {
            /* Phase 1 (seq8=1) emitted 0x6F4 and rearmed all 6 knock latches to 0x7FFF. */
            if (!expect_u32("sched-rearm-ch1", read_u16(state + KNOCK_MARGIN_OFFSET), KNOCK_MARGIN_IDLE))
                return 0;
        }
        if (!drain_active_bank_and_emit(tick < 8U ? 1 : 0))
            return 0;
        if (tick == 6U) {
            /* Phase 7 delivered fault bit 0 -> cleared on completion; bit 4 preserved. */
            if (!expect_u32("sched-fault-cleared-a", state[0x07], 0x10U))
                return 0;
        }
        if (tick == 14U) {
            if (!expect_u32("sched-fault-cleared-b", state[0x07], 0x10U))
                return 0;
        }
    }

    /* Phase 7 into Bank A (active_bank=1 -> builds Bank A, publishes Bank A, clears delivered fault mask A). */
    state[0x00] = 1U;
    state[0x09] = 6U;
    state[0x07] = 0x11U;
    (void)invoke_r4(CAPTURE, 0U);
    if (!drain_active_bank_and_emit(0))
        return 0;
    if (!expect_u32("sched-fault-cleared-bank-a", state[0x07], 0x10U))
        return 0;

    /* Direct invoke of REQUEST_FRAME for both Bank A and Bank B. */
    reset_environment();
    (void)invoke_r4(STARTUP_WRAPPER, 0U);
    seed_telemetry_sources();
    /* Bank A frame 0..1 */
    write_u16(bank_a, (uint16_t)(BASE_CAN_ID << 4));
    bank_a[2] = 0xa1U; bank_a[3] = 0xa2U; bank_a[4] = 0xa3U; bank_a[5] = 0xa4U;
    bank_a[6] = 0xa5U; bank_a[7] = 0xa6U; bank_a[8] = 0xa7U; bank_a[9] = 0xa8U;
    state[0x00] = 0U;
    state[0x03] = 0U;
    (void)invoke_r4(REQUEST_FRAME, 0U);
    {
        static const uint8_t expected_a[8] = {0xa1U, 0xa2U, 0xa3U, 0xa4U, 0xa5U, 0xa6U, 0xa7U, 0xa8U};
        if (!expect_bytes("request-a", ram_pointer(MAILBOX_DATA), expected_a, 8U))
            return 0;
    }
    write_u16(bank_b + BANK_STRIDE, (uint16_t)((BASE_CAN_ID + 1U) << 4));
    bank_b[BANK_STRIDE + 2] = 0xb1U; bank_b[BANK_STRIDE + 3] = 0xb2U;
    bank_b[BANK_STRIDE + 4] = 0xb3U; bank_b[BANK_STRIDE + 5] = 0xb4U;
    bank_b[BANK_STRIDE + 6] = 0xb5U; bank_b[BANK_STRIDE + 7] = 0xb6U;
    bank_b[BANK_STRIDE + 8] = 0xb7U; bank_b[BANK_STRIDE + 9] = 0xb8U;
    state[0x00] = 1U;
    state[0x03] = 1U;
    (void)invoke_r4(REQUEST_FRAME, 0U);
    {
        static const uint8_t expected_b[8] = {0xb1U, 0xb2U, 0xb3U, 0xb4U, 0xb5U, 0xb6U, 0xb7U, 0xb8U};
        if (!expect_bytes("request-b", ram_pointer(MAILBOX_DATA), expected_b, 8U))
            return 0;
    }
    return 1;
}

static int test_watch_fail_closed_corruption(void)
{
    volatile uint8_t *state = ram_pointer(TELEMETRY_STATE);
    volatile uint8_t *watch = ram_pointer(WATCH_STATE);
    unsigned idx;

    for (idx = 0; idx < 6U; ++idx) {
        reset_environment();
        (void)invoke_r4(STARTUP_WRAPPER, 0U);
        state[0x09] = 0x00U; /* seq8 -> increments to 1, set div_mask=0 so watch triggers */
        watch[0x00] = 0x01U;
        watch[0x02] = 0x01U; /* active_gen */
        watch[0x03] = 0x01U; /* active_groups */
        watch[0x04] = 0x00U; /* div_mask */
        watch[0x05] = 0x00U; /* sub_group */
        watch[0x08] = 0x01U; /* active_counts[0] */
        write_u32(watch + 0x10U, 0x01ff3000U); /* valid slot 0: u8@0xFFFF3000 */

        switch (idx) {
        case 0: watch[0x03] = 0U; break;           /* active_groups == 0 (sub >= groups) */
        case 1: watch[0x05] = 1U; break;           /* sub_group >= groups */
        case 2: watch[0x08] = 0U; break;           /* active_counts[0] == 0 */
        case 3: watch[0x08] = 8U; break;           /* active_counts[0] > 7 */
        case 4: write_u32(watch + 0x10U, 0x03ff3000U); break; /* invalid slot width 3 */
        case 5:                                    /* total slot bytes > 7 */
            watch[0x08] = 2U;
            write_u32(watch + 0x10U, 0x04ff3000U);
            write_u32(watch + 0x14U, 0x04ff3004U);
            break;
        }
        (void)invoke_r4(CAPTURE, 0U);
        if (!expect_u32("watch-corrupt-reset", watch[0x00], 0U))
            return 0;
        if (!expect_u32("watch-corrupt-gen", watch[0x02], 0U))
            return 0;
    }
    return 1;
}

static int run_isr_case(
    const char *label,
    uint16_t txack,
    uint16_t aback,
    uint8_t expect_stock_activity)
{
    uint32_t regs[8];
    size_t i;

    for (i = 0; i < 8U; ++i)
        regs[i] = 0U;
    ram_pointer(STOCK_ACTIVITY)[0] = 0x01U;
    write_u16(ram_pointer(TXACK1), txack);
    write_u16(ram_pointer(ABACK1), aback);
    write_u16(ram_pointer(IRR1), 0U);
    invoke_exception_probe(regs);
    for (i = 0; i < 8U; ++i) {
        if (!expect_u32(label, regs[i], (uint32_t)(i + 1U)))
            return 0;
    }
    if (!expect_u32(label, ram_pointer(STOCK_ACTIVITY)[0], expect_stock_activity))
        return 0;
    return 1;
}

static int test_completion_and_isr_paths(void)
{
    volatile uint8_t *state = ram_pointer(TELEMETRY_STATE);
    unsigned corrupt;

    /* 1. Idle ACK / no ACK & no ABACK. */
    reset_environment();
    signal_ack(0U);
    (void)invoke_r4(COMPLETION, 0U);
    if (!expect_u32("comp-none", state[0x02], 0U))
        return 0;
    signal_ack(MAILBOX26_MASK);
    (void)invoke_r4(COMPLETION, 0U);
    if (!expect_u32("comp-idle-ack", state[0x02], 0U))
        return 0;

    /* 2. Queue validation corruption cases on ACK. */
    for (corrupt = 0; corrupt < 5U; ++corrupt) {
        reset_environment();
        state[0x00] = 0U;
        state[0x01] = 0U;
        state[0x02] = 1U;
        state[0x03] = 0U;
        state[0x04] = 5U;
        state[0x05] = 5U;
        switch (corrupt) {
        case 0: state[0x00] = 2U; break; /* active_bank >= 2 */
        case 1: state[0x01] = 2U; break; /* pending_valid >= 2 */
        case 2: state[0x04] = 0U; break; /* bank_a_count == 0 */
        case 3: state[0x04] = 8U; break; /* bank_a_count > 7 */
        case 4: state[0x03] = 5U; break; /* tx_index >= bank_count */
        }
        signal_ack(MAILBOX26_MASK);
        (void)invoke_r4(COMPLETION, 0U);
        if (!expect_u32("comp-corrupt-busy", state[0x02], 0U))
            return 0;
    }

    /* 3. Pending preemption on ACK (active 0->1 and 1->0). */
    reset_environment();
    state[0x00] = 0U; state[0x01] = 1U; state[0x02] = 1U; state[0x03] = 1U; state[0x04] = 5U; state[0x05] = 5U;
    signal_ack(MAILBOX26_MASK);
    (void)invoke_r4(COMPLETION, 0U);
    if (!expect_u32("comp-preempt-b", state[0x00], 1U))
        return 0;
    if (!expect_u32("comp-preempt-idx", state[0x03], 0U))
        return 0;

    state[0x01] = 1U; state[0x03] = 4U; state[0x07] = 0U;
    signal_ack(MAILBOX26_MASK);
    (void)invoke_r4(COMPLETION, 0U);
    if (!expect_u32("comp-preempt-a", state[0x00], 0U))
        return 0;
    if (!expect_u32("comp-handoff-notrunc", state[0x07], 0U))
        return 0;

    /* 4. Group done with delivered_fault_mask == 0 on both Bank A and Bank B. */
    reset_environment();
    state[0x00] = 0U; state[0x02] = 1U; state[0x03] = 4U; state[0x04] = 5U; state[0x06] = 0U; state[0x07] = 0x15U;
    signal_ack(MAILBOX26_MASK);
    (void)invoke_r4(COMPLETION, 0U);
    if (!expect_u32("comp-done-a-zero", state[0x07], 0x15U))
        return 0;

    reset_environment();
    state[0x00] = 1U; state[0x02] = 1U; state[0x03] = 4U; state[0x05] = 5U; state[0x1c] = 0U; state[0x07] = 0x15U;
    signal_ack(MAILBOX26_MASK);
    (void)invoke_r4(COMPLETION, 0U);
    if (!expect_u32("comp-done-b-zero", state[0x07], 0x15U))
        return 0;

    /* 5. ABACK paths: idle abort, abort count saturation, busy corrupt, busy pending, busy no pending. */
    reset_environment();
    signal_abort(MAILBOX26_MASK);
    (void)invoke_r4(COMPLETION, 0U);
    if (!expect_u32("comp-ab-idle-flag", state[0x07] & 2U, 2U))
        return 0;
    if (!expect_u32("comp-ab-idle-cnt", state[0x0f], 1U))
        return 0;

    state[0x0f] = 0xffU;
    state[0x00] = 2U; /* corrupt queue */
    state[0x02] = 1U;
    signal_abort(MAILBOX26_MASK);
    (void)invoke_r4(COMPLETION, 0U);
    if (!expect_u32("comp-ab-sat", state[0x0f], 0xffU))
        return 0;
    if (!expect_u32("comp-ab-corrupt", state[0x02], 0U))
        return 0;

    reset_environment();
    state[0x00] = 0U; state[0x01] = 1U; state[0x02] = 1U; state[0x03] = 0U; state[0x04] = 5U; state[0x05] = 5U;
    signal_abort(MAILBOX26_MASK);
    (void)invoke_r4(COMPLETION, 0U);
    if (!expect_u32("comp-ab-pending-bank", state[0x00], 1U))
        return 0;
    if (!expect_u32("comp-ab-pending-busy", state[0x02], 1U))
        return 0;

    state[0x01] = 0U;
    signal_abort(MAILBOX26_MASK);
    (void)invoke_r4(COMPLETION, 0U);
    if (!expect_u32("comp-ab-nopending-busy", state[0x02], 0U))
        return 0;

    /* 6. Exactly 5 SLE1 ISR RTE probes covering all ISR branches. */
    reset_environment();
    if (!run_isr_case("isr-none", 0U, 0U, 0x01U))
        return 0;
    if (!run_isr_case("isr-telemetry-ack", MAILBOX26_MASK, 0U, 0x01U))
        return 0;
    if (!run_isr_case("isr-telemetry-abort", 0U, MAILBOX26_MASK, 0x01U))
        return 0;
    if (!run_isr_case("isr-stock-abort", 0U, MAILBOX28_MASK, 0xffU))
        return 0;
    if (!run_isr_case("isr-simultaneous-ack", MAILBOX28_MASK, MAILBOX26_MASK, 0xffU))
        return 0;
    return 1;
}

static int test_ecu_control_commands(void)
{
    uint8_t cmd[8];
    volatile uint8_t *watch = ram_pointer(WATCH_STATE);
    volatile uint8_t *sel = ram_pointer(MAP_SELECTOR_STATE);
    volatile uint8_t *cf_ram = ram_pointer(CF_RAM_BASE);
    volatile uint8_t *lc_state = ram_pointer(LC_STATE_BASE);
    volatile uint8_t *lc_adj = ram_pointer(LC_LIVE_ADJ_BASE);
    volatile uint8_t *ri_cmd = ram_pointer(RI_CAN_CMD_ADDR);
    volatile uint8_t *lc_cfg = rom_pointer(LC_CONFIG_ADDR);
    volatile uint8_t *mscf_cfg = rom_pointer(MSCF_CONFIG_ADDR);
    volatile uint8_t *ri_cfg = rom_pointer(RI_CONFIG_ADDR);
    uint32_t saved_lc_magic;
    uint32_t saved_ri_magic;
    uint8_t saved_lc_ver;
    uint8_t saved_lc_mask;
    uint16_t saved_lc_step;
    uint8_t saved_mscf_b0;
    uint16_t base_rpm;
    uint16_t step_rpm;
    uint16_t min_rpm;
    uint16_t max_rpm;
    uint16_t std_id = (uint16_t)((BASE_CAN_ID + 0x0fU) << 4);

    reset_environment();
    (void)invoke_r4(STARTUP_WRAPPER, 0U);

    /* Direct defensive fallback: unknown opcode -> BAD_OPCODE (2), non-zero bytes 4..5 -> BAD_ARG (3). */
    if (!expect_u32("ecu-direct-badop", invoke_r4_r5(ECU_CONTROL_DISPATCH, 0x55000000U, 0x00000000U), 2U))
        return 0;
    if (!expect_u32("ecu-direct-bad45", invoke_r4_r5(ECU_CONTROL_DISPATCH, 0x40000000U, 0x00010000U), 3U))
        return 0;

    /* --- 0x40 MAP_SELECT --- */
    /* Reject non-zero byte 3, slot > 4, persist > 1. */
    make_cmd(cmd, 0x40U, 0, 1, 1, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-map-bad3", watch[0x01] & 0x0fU, 3U))
        return 0;

    make_cmd(cmd, 0x40U, 5, 1, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-map-badslot", watch[0x01] & 0x0fU, 3U))
        return 0;

    make_cmd(cmd, 0x40U, 2, 2, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-map-badpersist", watch[0x01] & 0x0fU, 3U))
        return 0;

    /* Refuse while cruise-free cluster menu is open (0xFFFF600A != 0). */
    cf_ram[0x0a] = 1U;
    make_cmd(cmd, 0x40U, 3, 1, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-map-menu-open", watch[0x01] & 0x0fU, 5U))
        return 0;
    if (!expect_u32("ecu-map-menu-unchanged", sel[0], 0U))
        return 0;
    cf_ram[0x0a] = 0U;

    /* Valid MAP_SELECT slot=3 persist=1 -> OK, active_index == 3. */
    make_cmd(cmd, 0x40U, 3, 1, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-map-ok3", watch[0x01] & 0x0fU, 0U))
        return 0;
    if (!expect_u32("ecu-map-idx3", sel[0], 3U))
        return 0;

    /* Valid MAP_SELECT slot=0 persist=0 -> OK, active_index == 0. */
    make_cmd(cmd, 0x40U, 0, 0, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-map-ok0", watch[0x01] & 0x0fU, 0U))
        return 0;
    if (!expect_u32("ecu-map-idx0", sel[0], 0U))
        return 0;

    /* --- 0x41 LAUNCH_RPM_ADJ --- */
    /* Argument validation: byte3 != 0, mode > 1, mode=1 & delta!=0, mode=0 & delta==0 / >20 / <-20. */
    make_cmd(cmd, 0x41U, 0, 1, 1, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-lc-bad3", watch[0x01] & 0x0fU, 3U))
        return 0;

    make_cmd(cmd, 0x41U, 2, 0, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-lc-badmode", watch[0x01] & 0x0fU, 3U))
        return 0;

    make_cmd(cmd, 0x41U, 1, 1, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-lc-rst-nz", watch[0x01] & 0x0fU, 3U))
        return 0;

    make_cmd(cmd, 0x41U, 0, 0, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-lc-add-zero", watch[0x01] & 0x0fU, 3U))
        return 0;

    make_cmd(cmd, 0x41U, 0, 21, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-lc-add-hi", watch[0x01] & 0x0fU, 3U))
        return 0;

    make_cmd(cmd, 0x41U, 0, (uint8_t)-21, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-lc-add-lo", watch[0x01] & 0x0fU, 3U))
        return 0;

    /* Absent LCCF magic -> BAD_OPCODE (2). */
    saved_lc_magic = read_u32(lc_cfg);
    write_u32(lc_cfg, 0xffffffffU);
    make_cmd(cmd, 0x41U, 0, 1, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    write_u32(lc_cfg, saved_lc_magic);
    if (!expect_u32("ecu-lc-no-rom", watch[0x01] & 0x0fU, 2U))
        return 0;

    /* Invalid LCCF config (bad version) -> ERR_COMMIT (5). */
    saved_lc_ver = lc_cfg[4];
    lc_cfg[4] = 99U;
    make_cmd(cmd, 0x41U, 0, 1, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    lc_cfg[4] = saved_lc_ver;
    if (!expect_u32("ecu-lc-bad-cfg", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* rpm_step == 0 -> ERR_COMMIT (5). */
    saved_lc_step = read_u16(lc_cfg + 0x18);
    write_u16(lc_cfg + 0x18, 0U);
    make_cmd(cmd, 0x41U, 0, 1, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    write_u16(lc_cfg + 0x18, saved_lc_step);
    if (!expect_u32("ecu-lc-step0", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* Active launch phase != 0 -> ERR_COMMIT (5). */
    lc_state[0] = 1U;
    make_cmd(cmd, 0x41U, 0, 1, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    lc_state[0] = 0U;
    if (!expect_u32("ecu-lc-active", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* Invalid active_index > 4 -> ERR_COMMIT (5). */
    sel[0] = 5U;
    make_cmd(cmd, 0x41U, 0, 1, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    sel[0] = 0U;
    if (!expect_u32("ecu-lc-badidx", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* Stationary mask bit clear for active slot 2 -> ERR_COMMIT (5) and exercises shift loop back-edge. */
    saved_lc_mask = lc_cfg[5];
    lc_cfg[5] = 0x01U; /* only slot 0 enabled */
    sel[0] = 2U;
    make_cmd(cmd, 0x41U, 0, 1, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-lc-mask-off", watch[0x01] & 0x0fU, 5U))
        return 0;

    /* Enable all slots; test slot 0 normal +1 step, max clamp, min clamp, out-of-range cur, and reset. */
    lc_cfg[5] = 0x1fU;
    sel[0] = 0U;
    step_rpm = read_u16(lc_cfg + 0x18);
    min_rpm = read_u16(lc_cfg + 0x1a);
    max_rpm = read_u16(lc_cfg + 0x1c);
    base_rpm = read_u16(lc_cfg + 0x30);

    /* Case A: invalid MSCF config -> offset updated, tach timer stays 0. */
    saved_mscf_b0 = mscf_cfg[0];
    mscf_cfg[0] = 0x00U;
    make_cmd(cmd, 0x41U, 0, 1, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    mscf_cfg[0] = saved_mscf_b0;
    if (!expect_u32("ecu-lc-add1-ok", watch[0x01] & 0x0fU, 0U))
        return 0;
    if (!expect_u32("ecu-lc-add1-off", read_u16(lc_adj), step_rpm))
        return 0;
    if (!expect_u32("ecu-lc-no-tach-cfg", read_u16(lc_adj + 0x0a), 0U))
        return 0;

    /* Case B: stationary + accel pressed -> offset updated, tach timer stays 0. */
    *ram_pointer(PORT_READY_BYTE) = 0x80U;
    *ram_pointer(HCAN1_INIT_BYTE) = 0x01U;
    cf_ram[0] = 0x03U;
    cf_ram[1] = 0x00U;
    write_u16(cf_ram + 2, 0U);
    write_u16(ram_pointer(APP1_WORD), 400U); /* pressed */
    write_u16(ram_pointer(APP2_WORD), 400U);
    /* Start from cur below min_rpm -> clamps cur up to min_rpm, then adds +20 steps -> clamps to max_rpm. */
    write_u16(lc_adj, (uint16_t)(int16_t)(-3000));
    make_cmd(cmd, 0x41U, 0, 20, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-lc-hi-clamp-ok", watch[0x01] & 0x0fU, 0U))
        return 0;
    if (!expect_u32("ecu-lc-no-tach-acc", read_u16(lc_adj + 0x0a), 0U))
        return 0;

    /* Case C: accel released + moving -> cur above max clamps down, -20 clamps to min_rpm, tach stays 0. */
    write_u16(ram_pointer(APP1_WORD), 151U);
    write_u16(ram_pointer(APP2_WORD), 151U);
    write_u16(cf_ram + 2, 50U); /* moving */
    write_u16(lc_adj, 3000U);
    make_cmd(cmd, 0x41U, 0, (uint8_t)-20, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-lc-lo-clamp-ok", watch[0x01] & 0x0fU, 0U))
        return 0;
    if (!expect_u32("ecu-lc-no-tach-mov", read_u16(lc_adj + 0x0a), 0U))
        return 0;

    /* Case D: stationary + accel released -> push to max_rpm and arm tach display (195 ticks). */
    write_u16(cf_ram + 2, 0U);
    write_u16(lc_adj, (uint16_t)(int16_t)(max_rpm - base_rpm));
    make_cmd(cmd, 0x41U, 0, 1, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-lc-max-ok", watch[0x01] & 0x0fU, 0U))
        return 0;
    if (!expect_u32("ecu-lc-max-off", read_u16(lc_adj), (uint16_t)(int16_t)(max_rpm - base_rpm)))
        return 0;
    if (!expect_u32("ecu-lc-tach-rpm", read_u16(lc_adj + 0x0c), max_rpm))
        return 0;
    if (!expect_u32("ecu-lc-tach-tmr", read_u16(lc_adj + 0x0a), 0x00c3U))
        return 0;

    /* Case E: push down below min_rpm -> clamps to min_rpm. */
    write_u16(lc_adj, (uint16_t)(int16_t)(min_rpm - base_rpm));
    make_cmd(cmd, 0x41U, 0, (uint8_t)-1, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-lc-min-off", read_u16(lc_adj), (uint16_t)(int16_t)(min_rpm - base_rpm)))
        return 0;

    /* Case F: mode=1 RESET clears offset to 0 and arms tach display with slot base_rpm. */
    make_cmd(cmd, 0x41U, 1, 0, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    lc_cfg[5] = saved_lc_mask;
    if (!expect_u32("ecu-lc-rst-ok", watch[0x01] & 0x0fU, 0U))
        return 0;
    if (!expect_u32("ecu-lc-rst-zero", read_u16(lc_adj), 0U))
        return 0;
    if (!expect_u32("ecu-lc-rst-tach", read_u16(lc_adj + 0x0c), base_rpm))
        return 0;

    /* --- 0x42 ROTATIONAL_IDLE --- */
    /* Reject non-zero bytes 2..3 and mode > 2. */
    make_cmd(cmd, 0x42U, 1, 1, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-ri-bad23", watch[0x01] & 0x0fU, 3U))
        return 0;

    make_cmd(cmd, 0x42U, 3, 0, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-ri-badmode", watch[0x01] & 0x0fU, 3U))
        return 0;

    /* Absent RICF magic (0xFFFFFFFF in base telemetry composition) -> BAD_OPCODE (2). */
    saved_ri_magic = read_u32(ri_cfg);
    write_u32(ri_cfg, 0xffffffffU);
    *ri_cmd = 0U;
    make_cmd(cmd, 0x42U, 1, 0, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-ri-absent", watch[0x01] & 0x0fU, 2U))
        return 0;
    if (!expect_u32("ecu-ri-absent-cmd", *ri_cmd, 0U))
        return 0;

    /* Present RICF magic -> mode 0/1/2 queues 1/2/3 in 0xFFFF622B and returns OK (0). */
    write_u32(ri_cfg, 0x52494346U);
    make_cmd(cmd, 0x42U, 0, 0, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-ri-off-ok", watch[0x01] & 0x0fU, 0U))
        return 0;
    if (!expect_u32("ecu-ri-off-cmd", *ri_cmd, 1U))
        return 0;

    make_cmd(cmd, 0x42U, 1, 0, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    if (!expect_u32("ecu-ri-on-ok", watch[0x01] & 0x0fU, 0U))
        return 0;
    if (!expect_u32("ecu-ri-on-cmd", *ri_cmd, 2U))
        return 0;

    make_cmd(cmd, 0x42U, 2, 0, 0, 0, 0);
    arm_control_frame(std_id, 8U, cmd);
    (void)invoke_r4(CONTROL_POLL, 0U);
    write_u32(ri_cfg, saved_ri_magic);
    if (!expect_u32("ecu-ri-tog-ok", watch[0x01] & 0x0fU, 0U))
        return 0;
    if (!expect_u32("ecu-ri-tog-cmd", *ri_cmd, 3U))
        return 0;

    return 1;
}

int main(void)
{
    if (!test_startup_and_wrappers())
        return 1;
    if (!test_knock_margin_wrapper())
        return 1;
    if (!test_config_validation_all_callers())
        return 1;
    if (!test_capture_controls_and_overruns())
        return 1;
    if (!test_control_commands_and_watch_protocol())
        return 1;
    if (!test_ecu_control_commands())
        return 1;
    if (!test_eight_phase_schedule_and_watch_roundtrip())
        return 1;
    if (!test_watch_fail_closed_corruption())
        return 1;
    if (!test_completion_and_isr_paths())
        return 1;

    printf(
        "VQ_SH_ELF_CAN_TELEMETRY status=PASS cases=%lu entries=14 "
        "frames=%u fields=51 isr_rte=5\n",
        (unsigned long)case_count,
        (unsigned)TELEMETRY_CORE_FRAME_COUNT);
    return 0;
}
