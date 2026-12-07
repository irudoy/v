/* Executable SH-2E verification harness for the 4-layer composed JK08A
 * startup chain (Rotational Idle -> CAN Telemetry v3 -> Launch Control ->
 * Map Switching -> eeprom_warm_sync).
 *
 * Proves that warm operational reinit from the real stock callsite 0x00027C42
 * (bsr 0x00027CE4 -> [0x00027D28] == 0x000D8100, PR == 0x00027C4C) traverses
 * all three tail-jumping upstream wrappers with PR intact at @r15, takes
 * startup_warm_reinit, preserves selector/cruise-free/EEPROM RAM, and restores
 * CAN Telemetry autostart bits via verbatim eeprom_warm_sync. Also verifies
 * cold boot (PR != 0x00027C4C) through the same 4-layer chain.
 */

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

#define RAM_BASE             0x01000000U
#define RAM_ADDR(hi)         (RAM_BASE + ((hi) & 0xFFFFU))

/* Real stock warm-reinit entry and 4-layer startup hook entry. */
#define WARM_REINIT_ENTRY    0x00027C42U
#define RI_STARTUP_WRAPPER   0x000D8100U

/* RAM addresses (aliased into 0x0100xxxx). */
#define MS_SELECTOR_STATE    RAM_ADDR(0xFFFF5D00U)
#define LC_BASE_STATE        RAM_ADDR(0xFFFF5D40U)
#define CT_STATE             RAM_ADDR(0xFFFF5E00U)
#define CT_MARGIN_LATCH      RAM_ADDR(0xFFFF5E10U)
#define CF_RAM               RAM_ADDR(0xFFFF6000U)
#define EE_RAM               RAM_ADDR(0xFFFF6020U)
#define LC_EXT_STATE         RAM_ADDR(0xFFFF6100U)
#define LC_ADJ_STATE         RAM_ADDR(0xFFFF6120U)
#define RI_STATE             RAM_ADDR(0xFFFF6200U)

/* Simulator-only stub telemetry block at 0x0100FE00. */
#define STUB_LOG             0x0100FE00U
#define STUB_STOCK_INIT      (STUB_LOG + 0x00U)
#define STUB_COLD_RESTORE    (STUB_LOG + 0x04U)
#define STUB_COMMIT_CALLS    (STUB_LOG + 0x08U)
#define STUB_COMMIT_ARG      (STUB_LOG + 0x0CU)

extern uint32_t invoke_r0(uint32_t entry);

static volatile uint8_t *u8p(uint32_t addr) {
    return (volatile uint8_t *)(uintptr_t)addr;
}

static volatile uint16_t *u16p(uint32_t addr) {
    return (volatile uint16_t *)(uintptr_t)addr;
}

static volatile uint32_t *u32p(uint32_t addr) {
    return (volatile uint32_t *)(uintptr_t)addr;
}

static uint32_t checks_passed = 0U;

static void check_eq(const char *label, uint32_t actual, uint32_t expected) {
    if (actual != expected) {
        printf("FAIL %s: actual=0x%08lx expected=0x%08lx\n",
               label, (unsigned long)actual, (unsigned long)expected);
        exit(1);
    }
    checks_passed++;
}

static void fill_bytes(uint32_t addr, uint32_t count, uint8_t value) {
    uint32_t i;
    for (i = 0U; i < count; i++) {
        *u8p(addr + i) = value;
    }
}

static void seed_upstream_layers_dirty(void) {
    fill_bytes(RI_STATE, 64U, 0xA5U);
    fill_bytes(CT_STATE, 416U, 0x5AU);
    fill_bytes(LC_BASE_STATE, 44U, 0xC3U);
    fill_bytes(LC_EXT_STATE, 64U, 0x3CU);
}

static void verify_upstream_layers_cleared(const char *tag) {
    uint32_t i;
    for (i = 0U; i < 64U; i++) {
        check_eq(tag, *u8p(RI_STATE + i), 0U);
    }
    for (i = 0U; i < 16U; i++) {
        if (i == 7U) {
            continue; /* 0xFFFF5E07 telemetry_status checked explicitly below. */
        }
        check_eq(tag, *u8p(CT_STATE + i), 0U);
    }
    for (i = 0U; i < 6U; i++) {
        check_eq(tag, *u16p(CT_MARGIN_LATCH + i * 2U), 0x7FFFU);
    }
    for (i = 28U; i < 416U; i++) {
        check_eq(tag, *u8p(CT_STATE + i), 0U);
    }
    for (i = 0U; i < 44U; i++) {
        check_eq(tag, *u8p(LC_BASE_STATE + i), 0U);
    }
    check_eq(tag, *u32p(LC_EXT_STATE + 0x0CU), 0x03E803E8U);
    check_eq(tag, *u8p(LC_ADJ_STATE + 0x0EU), 0x20U);
}

int main(void) {
    fill_bytes(STUB_LOG, 32U, 0U);

    /* 1. Warm operational reinit through real stock 0x00027C42 -> 0x00027CE4 ->
     *    [0x00027D28] == 0x000D8100 -> RI -> CT -> LC -> MS -> eeprom_warm_sync. */
    seed_upstream_layers_dirty();
    *u8p(MS_SELECTOR_STATE) = 3U; /* Map 4 active */
    *u8p(CF_RAM + 0U) = 0x03U;
    *u8p(CF_RAM + 1U) = 0x5AU;
    fill_bytes(EE_RAM, 32U, 0U);
    *u8p(EE_RAM + 2U) = 0x84U; /* committed: autostart=1, slot=4 */
    *u8p(EE_RAM + 3U) = 0x01U; /* valid_flag=1 */
    *u8p(EE_RAM + 8U) = 0x84U; /* desired: autostart=1, slot=4 */

    invoke_r0(WARM_REINIT_ENTRY);

    verify_upstream_layers_cleared("warm_upstream_clear");
    check_eq("warm_stock_init_calls", *u32p(STUB_STOCK_INIT), 1U);
    check_eq("warm_cold_restore_skipped", *u32p(STUB_COLD_RESTORE), 0U);
    check_eq("warm_commit_calls", *u32p(STUB_COMMIT_CALLS), 1U);
    check_eq("warm_commit_slot", *u32p(STUB_COMMIT_ARG), 3U);
    check_eq("warm_selector_preserved", *u8p(MS_SELECTOR_STATE), 3U);
    check_eq("warm_cf_preserved_0", *u8p(CF_RAM + 0U), 0x03U);
    check_eq("warm_cf_preserved_1", *u8p(CF_RAM + 1U), 0x5AU);
    check_eq("warm_ee_valid_preserved", *u8p(EE_RAM + 3U), 0x01U);
    /* eeprom_warm_sync must re-mirror autostart (bit 4) and saved (bit 5) at 0xFFFF5E07. */
    check_eq("warm_telemetry_autostart_restored", *u8p(CT_STATE + 7U), 0x30U);

    /* 2. Cold boot through the same 4-layer chain (PR != 0x00027C4C). */
    seed_upstream_layers_dirty();
    *u8p(MS_SELECTOR_STATE) = 3U;

    invoke_r0(RI_STARTUP_WRAPPER);

    verify_upstream_layers_cleared("cold_upstream_clear");
    check_eq("cold_stock_init_calls", *u32p(STUB_STOCK_INIT), 2U);
    check_eq("cold_restore_called", *u32p(STUB_COLD_RESTORE), 1U);
    check_eq("cold_commit_calls", *u32p(STUB_COMMIT_CALLS), 2U);
    check_eq("cold_commit_slot_from_restore", *u32p(STUB_COMMIT_ARG), 2U);
    check_eq("cold_selector_cleared_before_restore", *u8p(MS_SELECTOR_STATE), 0U);
    check_eq("cold_telemetry_status_zero", *u8p(CT_STATE + 7U), 0U);

    printf("VQ_SH_ELF_COMPOSED_STARTUP status=PASS checks=%lu\n",
           (unsigned long)checks_passed);
    return 0;
}
