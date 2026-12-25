"""Generate per-target GNU SH-2E ``.equ`` symbol headers for shared patches.

Computes target-specific hooks, stock symbols, injected ROM/RAM origins,
map-family bases, pointer tables, bitmasks, and conditional assembly flags
purely from tracked layout manifests, ``patches/rom-address-profiles.toml``,
and ``patches/runtime-bindings.toml`` (stdlib-only, no ``kb`` imports).
"""

from __future__ import annotations

import argparse
import sys
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches import rom_address_profiles, runtime_bindings  # noqa: E402
from patches.can_telemetry import can_telemetry_layout  # noqa: E402
from patches.map_switching import map_switching_layout  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Mapping

EXACT_ROMS = ("JK00A", "JK03A", "JK03B", "JK08A")
RELOCATED_ROMS = (
    "JK00C",
    "JK00D",
    "1ND0A",
    "1ND3B",
    "JU66B",
    "1ME3B",
    "1EK7A",
    "JK78C",
)
SUPPORTED_ROMS = EXACT_ROMS + RELOCATED_ROMS
VQ37_MAP_VARIANTS = rom_address_profiles.VQ37_MAP_VARIANTS

# The dynamic telemetry page reads only on-chip RAM. The canonical source
# starts its window at the SH7058S RAM, and an SH7059 layout starts it at the
# larger RAM of its MCU; both windows end at 0x00FFC000.
CAN_DYNAMIC_WINDOW_START = 0x00FF0000
SH7059_CAN_DYNAMIC_WINDOW_START = 0x00FE8000

# Canonical 7MFK/JK08A origins shifted uniformly by rom_delta for relocated ROMs.
_MAP_COMMON_ORIGINS: dict[str, int] = {
    "MS_ADAPTER_HELPER_ORG": 0x000D2270,
    "MS_ADAPTER_HELPER_POOL_ORG": 0x000D229C,
    "MS_SELECTOR_HOST_ORG": 0x000D2108,
    "MS_SELECTOR_HOST_POOL_ORG": 0x000D2254,
    "MS_LIMITER_COMMIT_ORG": 0x000D3660,
    "MS_LIMITER_COMMIT_POOL_ORG": 0x000D3720,
    "MS_OVERRUN_ADAPTER_ORG": 0x000D2300,
    "MS_OVERRUN_ADAPTER_POOL_ORG": 0x000D2320,
    "MS_IGNITION_ADAPTER_ORG": 0x000D2340,
    "MS_IGNITION_ADAPTER_POOL_ORG": 0x000D2360,
    "MS_FUEL_COMP_ADAPTER_ORG": 0x000D2380,
    "MS_FUEL_COMP_ADAPTER_POOL_ORG": 0x000D23A0,
    "MS_FULL_DFCO_ADAPTER_ORG": 0x000D2480,
    "MS_FULL_DFCO_ADAPTER_POOL_ORG": 0x000D24B8,
    "MS_IDLE_IGNITION_ADAPTER_ORG": 0x000D4000,
    "MS_IDLE_IGNITION_ADAPTER_POOL_ORG": 0x000D4024,
    "MS_FEEDBACK_WRAPPER_ORG": 0x000D35E0,
    "MS_FEEDBACK_WRAPPER_POOL_ORG": 0x000D3640,
    "MS_FEEDBACK_ENGINE_ORG": 0x000D3760,
    "MS_FEEDBACK_ENGINE_POOL_ORG": 0x000D3840,
}

_CAN_COMMON_ORIGINS: dict[str, int] = {
    "CAN_MAIN_WRAPPER_ORG": 0x000D4280,
    "CAN_KNOCK_WRAPPER_ORG": 0x000D42B0,
    "CAN_STARTUP_WRAPPER_ORG": 0x000D42F0,
    "CAN_CAPTURE_ORG": 0x000D4340,
    "CAN_CONFIG_VALID_ORG": 0x000D4400,
    "CAN_WATCH_SLOT_ORG": 0x000D4470,
    "CAN_CRC16_ORG": 0x000D44C0,
    "CAN_BUILD_BANK_ORG": 0x000D4514,
    "CAN_KNOCK_MARGIN_ORG": 0x000D4600,
    "CAN_REQUEST_FRAME_ORG": 0x000D46D0,
    "CAN_SLE1_ISR_ORG": 0x000D4800,
    "CAN_COMPLETION_ORG": 0x000D4880,
    "CAN_CONTROL_DISPATCH_ORG": 0x000D49F0,
    "CAN_FRAME_TABLE_ORG": 0x000D4C00,
    "CAN_HCAN1_INIT_ORG": 0x000D4E10,
    "CAN_CONTROL_POLL_ORG": 0x000D4E80,
    "CAN_ECU_CONTROL_ORG": 0x000D5040,
}


def _shifted(bases: Mapping[str, int], delta: int) -> dict[str, int]:
    return {key: addr + delta for key, addr in bases.items()}


def _vbat_min_imm(raw: int) -> int:
    """Return signed 8-bit immediate value for ``mov #imm,r3``."""
    return raw - 0x100 if raw >= 0x80 else raw


def _ascd_main_mask(rom: str) -> int:
    layout_id = runtime_bindings.layout_of(rom)
    return 1 << runtime_bindings.layout(layout_id)["ascd_main_bit"]


def _first_hook_stock(hooks: Mapping[str, rom_address_profiles.HookBinding], *keys: str) -> int:
    for key in keys:
        hook = hooks.get(key)
        if hook is not None:
            return int(hook.stock)
    raise ValueError(f"none of hook keys {keys!r} found")


def _exact_symbols(rom: str) -> dict[str, int]:
    base_map = map_switching_layout.load_layout()
    base_can = can_telemetry_layout.load_layout()
    fam = base_map.family_by_key
    hooks = {h.key: h for h in base_map.hooks}
    cf = base_map.cruise_free
    ee = base_map.eeprom_persistence
    if cf is None or ee is None:
        raise ValueError(f"{rom}: canonical layout lacks cruise_free or eeprom_persistence")
    can_hooks = base_can.hook_by_key

    symbols: dict[str, int] = {
        **_shifted(_MAP_COMMON_ORIGINS, 0),
        **_shifted(_CAN_COMMON_ORIGINS, 0),
        # Map Switching core & control flags
        "MS_SELECTOR_STATE": base_map.ram.selector.start,
        "MS_SELECTOR_HOST_STOCK": hooks["selector_host_call"].stock,
        "MS_BUTTON_STATE": 0xFFFF2A85,
        "MS_ASCD_STATUS": 0xFFFF41AE,
        "MS_ASCD_MAIN_MASK": _ascd_main_mask(rom),
        "MS_LIMITER_THROTTLE_UNALIGNED": 0,
        # Startup wrapper
        "MS_STARTUP_USE_COLD_PR": 0,
        "MS_STARTUP_HAS_CAN_RETURN_PC": 0,
        "MS_STARTUP_WRAPPER_ORG": 0x000D22A0,
        "MS_STARTUP_STOCK_INIT": hooks["startup_initializer"].stock,
        "MS_STARTUP_WARM_PR": 0x00027C4C,
        "MS_STARTUP_COLD_PR": 0,
        "MS_STARTUP_CAN_PR": 0,
        # Lookup adapters (canonical single-CVTC / 7MFK)
        "MS_OVERRUN_STOCK_WRAPPER": 0x00026388,
        "MS_OVERRUN_HOLD_BASE": fam["over_run_fuel_hold"].canonical_address,
        "MS_OVERRUN_CUT_BASE": fam["over_run_fuel_cut"].canonical_address,
        "MS_OVERRUN_RESTORE_BASE": fam["over_run_fuel_restore"].canonical_address,
        "MS_OVERRUN_INTERMEDIATE_RESTORE_BASE": fam[
            "over_run_fuel_intermediate_restore"
        ].canonical_address,
        "MS_OVERRUN_HOLD_PTRS": fam["over_run_fuel_hold"].pointer_table,
        "MS_OVERRUN_CUT_PTRS": fam["over_run_fuel_cut"].pointer_table,
        "MS_OVERRUN_RESTORE_PTRS": fam["over_run_fuel_restore"].pointer_table,
        "MS_OVERRUN_INTERMEDIATE_RESTORE_PTRS": fam[
            "over_run_fuel_intermediate_restore"
        ].pointer_table,
        "MS_IGNITION_STOCK_WRAPPER": 0x00026230,
        "MS_IGNITION_PRIMARY_BASE": fam["high_octane_timing_state"].canonical_address,
        "MS_IGNITION_SECONDARY_BASE": fam["high_detonation_timing_state"].canonical_address,
        "MS_IGNITION_PRIMARY_PTRS": fam["high_octane_timing_state"].pointer_table,
        "MS_IGNITION_SECONDARY_PTRS": fam["high_detonation_timing_state"].pointer_table,
        "MS_FUEL_COMP_STOCK_WRAPPER": 0x000261F0,
        "MS_FUEL_COMP_BASE": fam["fuel_compensation_main"].canonical_address,
        "MS_FUEL_COMP_PTRS": fam["fuel_compensation_main"].pointer_table,
        "MS_CVTC_ADAPTER_ORG": 0x000D23C0,
        "MS_CVTC_ADAPTER_POOL_ORG": 0x000D23E0,
        "MS_CVTC_STOCK_WRAPPER": 0x000261B8,
        "MS_CVTC_BASE": fam["exhaust_cvtc_target"].canonical_address,
        "MS_CVTC_PTRS": fam["exhaust_cvtc_target"].pointer_table,
        "MS_IDLE_IGNITION_STOCK_WRAPPER": 0x00026370,
        "MS_COLD_IDLE_IGNITION_BASE": fam["cold_idle_ignition_timing"].canonical_address,
        "MS_IDLE_IGNITION_BASE": fam["idle_ignition_timing"].canonical_address,
        "MS_COLD_IDLE_IGNITION_PTRS": fam["cold_idle_ignition_timing"].pointer_table,
        "MS_IDLE_IGNITION_PTRS": fam["idle_ignition_timing"].pointer_table,
        # Limiter commit (single-CVTC / 7MFK)
        "MS_FUEL_CUT_PTRS": fam["rev_limit_fuel_cut"].pointer_table,
        "MS_FUEL_CUT_SHADOW": base_map.ram.fuel_cut_shadow.start,
        "MS_FUEL_CUT_STOCK_TAIL": fam["rev_limit_fuel_cut"].canonical_address + 8,
        "MS_THROTTLE_STOCK_CLUSTER": fam["rev_limit_throttle_cut"].stock_container_start,
        "MS_THROTTLE_SHADOW": base_map.ram.throttle_shadow.start,
        "MS_THROTTLE_PTRS": fam["rev_limit_throttle_cut"].pointer_table,
        "MS_THROTTLE_SELECTED_SHADOW": (
            base_map.ram.throttle_shadow.start + base_map.ram.throttle_selected_offset
        ),
        "MS_THROTTLE_RUNTIME_SCALAR": base_map.ram.stock_throttle_runtime,
        # Feedback wrapper & engine
        "MS_FEEDBACK_STOCK_SERIALIZER": base_map.feedback.serializer,
        "MS_FEEDBACK_MIL_BYTE": cf.mil_byte_address,
        "MS_FEEDBACK_MIL_MASK": cf.mil_mask,
        "MS_FEEDBACK_PRESERVE_STOCK_MIL": 0,
        # Cruise-free selector, feedback, and menu
        "CF_ROM_BASE": cf.config.start,
        "CF_RAM_BASE": cf.ram.start,
        "CF_RPM_COARSE_16BIT": 0,
        "CF_STOCK_RX_DISPATCH": hooks["stationary_rx_dispatch"].stock,
        "CF_PORT_STATE": cf.port_state_address,
        "CF_PORT_READY_MASK": cf.port_ready_mask,
        "CF_HCAN1_STATE": cf.hcan1_state_address,
        "CF_HCAN1_INIT_MASK": cf.hcan1_init_mask,
        "CF_RX_STATE": cf.rx_state_address,
        "CF_RX_NEW_FRAME_MASK": cf.rx_new_frame_mask,
        "CF_RX_RAW_SPEED": cf.rx_raw_speed_address,
        "CF_DIAG_STATUS": cf.diagnostic_state_address,
        "CF_RPM_FINE": cf.rpm_fine_address,
        "CF_RPM_COARSE": cf.rpm_coarse_address,
        "CF_BRAKE_BYTE": cf.brake_address,
        "CF_BRAKE_MASK": cf.brake_mask,
        "CF_APP1_ADDR": cf.app1_address,
        "CF_APP2_ADDR": cf.app2_address,
        "CF_STOCK_TACH_180": hooks["tach_180_serializer"].stock,
        "CF_TACH_180_PAYLOAD": cf.tach_180_payload_address,
        "CF_STOCK_TACH_1F9": hooks["tach_1f9_serializer"].stock,
        "CF_TACH_1F9_PAYLOAD": cf.tach_1f9_payload_address,
        # EEPROM persistence
        "EE_ROM_BASE": ee.config.start,
        "EE_RAM_BASE": ee.ram.start,
        "EE_TELEMETRY_STATUS": ee.telemetry_status_address,
        "EE_PAGE_A": ee.page_a_address,
        "EE_PAGE_B": ee.page_b_address,
        "EE_SCI2_ACQUIRE": ee.stock_sci2_acquire,
        "EE_SCI2_RELEASE": ee.stock_sci2_release,
        "EE_STOCK_SCHED": hooks["eeprom_periodic_task"].stock,
        "EE_STOCK_BUSY": ee.stock_busy_address,
        "EE_PLDR_ADDR": ee.pldr_address,
        "EE_PLDR_IG_MASK": ee.pldr_ig_mask,
        "EE_PORT_STATE_ADDR": ee.port_state_address,
        "EE_IG_ON_MASK": ee.ig_on_mask,
        "EE_START_MASK": ee.start_mask,
        "EE_SHUTDOWN_REQ_ADDR": ee.shutdown_req_address,
        "EE_SHUTDOWN_REQ_MASK": ee.shutdown_req_mask,
        "EE_SHUTDOWN_STATE_ADDR": ee.shutdown_state_address,
        "EE_REINIT_MODE_ADDR": ee.reinit_mode_address,
        "EE_VBAT_ADDR": ee.vbat_address,
        "EE_VBAT_MIN_IMM": _vbat_min_imm(ee.vbat_min_raw),
        "EE_PCDR_ADDR": ee.pcdr_address,
        "EE_PCDR_CS_MASK": ee.pcdr_cs_mask,
        "EE_CS_CLEAR_MASK": (~ee.pcdr_cs_mask) & 0xFFFF,
        "EE_SCI2_BASE": ee.sci2_base_address,
        # CAN Telemetry v3 (exact JK08A)
        "CAN_COMPLETION_TAIL_CHAIN": 0,
        "CAN_CONFIG_ADDR": base_can.configuration.start,
        "CAN_STATE_RAM": base_can.ram.state.start,
        "CAN_MARGIN_LATCH_RAM": base_can.ram.state.start + 0x10,
        "CAN_BANK_A_RAM": base_can.ram.bank_a.start,
        "CAN_BANK_B_RAM": base_can.ram.bank_b.start,
        "CAN_WATCH_RAM": base_can.ram.watch.start,
        "CAN_MAIN_STOCK": can_hooks["coherent_snapshot_call"].stock,
        "CAN_KNOCK_STOCK": can_hooks["knock_interval_latch"].stock,
        "CAN_STARTUP_STOCK": can_hooks["startup_state_clear"].stock,
        "CAN_KNOCK_MARGIN_STOCK": can_hooks["knock_margin_latch"].stock,
        "CAN_HCAN1_INIT_STOCK": can_hooks["hcan1_primary_init"].stock,
        "CAN_STOCK_SLE1_ISR": can_hooks["hcan1_sle1_vector"].stock,
        "CAN_KNOCK_COUNT": 0xFFFF2142,
        "CAN_KNOCK_MASK": 0xFFFF2150,
        "CAN_MARGIN_SELECTOR": 0x00008B3D,
        "CAN_MARGIN_CH_ALT": 0xFFFF2143,
        "CAN_MARGIN_CH_PRI": 0xFFFF11DE,
        "CAN_MARGIN_METRIC": 0xFFFF21D8,
        "CAN_MARGIN_THRESHOLD": 0xFFFF2144,
        "CAN_STOCK_ACTIVITY_STATE": 0xFFFFA56F,
        "CAN_STOCK_MB28_COMPLETE": 0x000C6B68,
        "CAN_DYN_WINDOW_START": CAN_DYNAMIC_WINDOW_START,
        "CAN_MAILBOX_CTRL": base_can.mailbox_address,
        "CAN_TXPR": base_can.txpr_address,
        "CAN_TXACK": base_can.txack_address,
        "CAN_ABACK": base_can.aback_address,
        "CAN_IRR1": 0xFFFFD808,
        "CAN_MAILBOX_MASK": base_can.mailbox_mask,
        "CAN_CTRL_MAILBOX": base_can.control_mailbox_address,
        "CAN_CTRL_RXPR": base_can.control_rxpr_address,
        "CAN_CTRL_RFPR": base_can.control_rfpr_address,
        "CAN_CTRL_MBIMR": base_can.control_mbimr_address,
        "CAN_CTRL_UMSR": base_can.control_umsr_address,
        "CAN_CTRL_MAILBOX_MASK": base_can.control_mailbox_mask,
    }
    return symbols


def symbols_for_profile(profile: rom_address_profiles.AddressProfile) -> dict[str, int]:
    """Build the complete ``{SYMBOL_NAME: int}`` binding table for one relocated profile."""
    base_map = map_switching_layout.load_layout()
    base_can = can_telemetry_layout.load_layout()
    delta = profile.rom_delta
    ram_delta = profile.ram_delta
    cf = profile.cruise_free
    ee = profile.eeprom_persistence
    if cf is None or ee is None:
        raise ValueError(f"{profile.rom}: missing cruise_free or eeprom_persistence profile")
    sym = profile.map_symbol_by_key
    hooks = profile.map_hook_by_key
    fam = profile.map_family_by_key
    sel_ram = base_map.ram.selector.start + ram_delta
    can_return_pc = (
        base_can.code_region_by_key["startup_wrapper"].entry + delta + 0x24
        if profile.capabilities.can_telemetry
        else 0
    )
    vq37 = profile.map_variant in VQ37_MAP_VARIANTS

    symbols: dict[str, int] = {
        **_shifted(_MAP_COMMON_ORIGINS, delta),
        # Map Switching core & control flags
        "MS_SELECTOR_STATE": sel_ram,
        "MS_SELECTOR_HOST_STOCK": hooks["selector_host_call"].stock,
        "MS_BUTTON_STATE": sym["button_state"],
        "MS_ASCD_STATUS": sym["ascd_state"],
        "MS_ASCD_MAIN_MASK": _ascd_main_mask(profile.rom),
        "MS_LIMITER_THROTTLE_UNALIGNED": 1 if profile.map_variant == "dual-cvtc" else 0,
        # Startup wrapper
        "MS_STARTUP_USE_COLD_PR": 1,
        "MS_STARTUP_HAS_CAN_RETURN_PC": 1 if can_return_pc else 0,
        "MS_STARTUP_WRAPPER_ORG": cf.startup_wrapper.start,
        "MS_STARTUP_STOCK_INIT": hooks["startup_initializer"].stock,
        "MS_STARTUP_WARM_PR": ee.startup_warm_return_pc,
        "MS_STARTUP_COLD_PR": ee.startup_cold_return_pc,
        "MS_STARTUP_CAN_PR": can_return_pc,
        # Lookup adapters common
        "MS_OVERRUN_STOCK_WRAPPER": hooks["overrun_cut_lookup"].stock,
        "MS_OVERRUN_HOLD_BASE": fam["over_run_fuel_hold"],
        "MS_OVERRUN_CUT_BASE": fam["over_run_fuel_cut"],
        "MS_OVERRUN_RESTORE_BASE": fam["over_run_fuel_restore"],
        "MS_OVERRUN_INTERMEDIATE_RESTORE_BASE": fam["over_run_fuel_intermediate_restore"],
        "MS_OVERRUN_HOLD_PTRS": 0x000D24E0 + delta,
        "MS_OVERRUN_CUT_PTRS": 0x000D3540 + delta,
        "MS_OVERRUN_RESTORE_PTRS": 0x000D3554 + delta,
        "MS_OVERRUN_INTERMEDIATE_RESTORE_PTRS": 0x000D3528 + delta,
        "MS_IGNITION_STOCK_WRAPPER": _first_hook_stock(
            hooks, "ignition_lookup_primary_a", "ignition_lookup_1"
        ),
        "MS_IGNITION_PRIMARY_BASE": fam[
            "ignition_surface_hot" if vq37 else "high_octane_timing_state"
        ],
        "MS_IGNITION_SECONDARY_BASE": fam[
            "ignition_surface_cold" if vq37 else "high_detonation_timing_state"
        ],
        "MS_IGNITION_PRIMARY_PTRS": 0x000D3568 + delta,
        "MS_IGNITION_SECONDARY_PTRS": 0x000D357C + delta,
        "MS_FUEL_COMP_STOCK_WRAPPER": hooks["fuel_compensation_lookup_runtime"].stock,
        "MS_FUEL_COMP_BASE": fam[
            "fuel_compensation_main_default" if vq37 else "fuel_compensation_main"
        ],
        "MS_FUEL_COMP_PTRS": 0x000D35A4 + delta,
        "MS_IDLE_IGNITION_STOCK_WRAPPER": _first_hook_stock(
            hooks, "idle_ignition_lookup", "idle_ignition_lookup_pool_1"
        ),
        "MS_COLD_IDLE_IGNITION_BASE": fam["cold_idle_ignition_timing"],
        "MS_IDLE_IGNITION_BASE": fam[
            "idle_ignition_timing_default" if vq37 else "idle_ignition_timing"
        ],
        "MS_COLD_IDLE_IGNITION_PTRS": 0x000D4040 + delta,
        "MS_IDLE_IGNITION_PTRS": 0x000D4054 + delta,
        # Feedback wrapper & engine
        "MS_FEEDBACK_STOCK_SERIALIZER": sym["feedback_serializer"],
        "MS_FEEDBACK_MIL_BYTE": sym["mil_byte_address"],
        "MS_FEEDBACK_MIL_MASK": cf.mil_mask,
        "MS_FEEDBACK_PRESERVE_STOCK_MIL": 1,
        # Cruise-free selector, feedback, and menu
        "CF_ROM_BASE": cf.rom.start,
        "CF_RAM_BASE": cf.ram.start,
        "CF_RPM_COARSE_16BIT": 1,
        "CF_STOCK_RX_DISPATCH": hooks["stationary_rx_dispatch"].stock,
        "CF_PORT_STATE": sym["port_state_address"],
        "CF_PORT_READY_MASK": cf.port_ready_mask,
        "CF_HCAN1_STATE": sym["hcan1_state_address"],
        "CF_HCAN1_INIT_MASK": cf.hcan1_init_mask,
        "CF_RX_STATE": sym["rx_state_address"],
        "CF_RX_NEW_FRAME_MASK": cf.rx_new_frame_mask,
        "CF_RX_RAW_SPEED": sym["rx_raw_speed_address"],
        "CF_DIAG_STATUS": sym["diagnostic_state"],
        "CF_RPM_FINE": sym["rpm_fine_address"],
        "CF_RPM_COARSE": sym["rpm_coarse_address"],
        "CF_BRAKE_BYTE": sym["brake_address"],
        "CF_BRAKE_MASK": cf.brake_mask,
        "CF_APP1_ADDR": sym["app1_address"],
        "CF_APP2_ADDR": sym["app2_address"],
        "CF_STOCK_TACH_180": hooks["tach_180_serializer"].stock,
        "CF_TACH_180_PAYLOAD": sym["tach_180_payload_address"],
        "CF_STOCK_TACH_1F9": hooks["tach_1f9_serializer"].stock,
        "CF_TACH_1F9_PAYLOAD": sym["tach_1f9_payload_address"],
        # EEPROM persistence
        "EE_ROM_BASE": ee.rom.start,
        "EE_RAM_BASE": ee.ram.start,
        "EE_TELEMETRY_STATUS": 0xFFFF5E07 + ram_delta,
        "EE_PAGE_A": ee.page_a_address,
        "EE_PAGE_B": ee.page_b_address,
        "EE_SCI2_ACQUIRE": sym["stock_sci2_acquire"],
        "EE_SCI2_RELEASE": sym["stock_sci2_release"],
        "EE_STOCK_SCHED": hooks["eeprom_periodic_task"].stock,
        "EE_STOCK_BUSY": sym["stock_busy_address"],
        "EE_PLDR_ADDR": sym["pldr_address"],
        "EE_PLDR_IG_MASK": ee.pldr_ig_mask,
        "EE_PORT_STATE_ADDR": sym["port_state_address"],
        "EE_IG_ON_MASK": ee.ig_on_mask,
        "EE_START_MASK": ee.start_mask,
        "EE_SHUTDOWN_REQ_ADDR": sym["eeprom_shutdown_req_address"],
        "EE_SHUTDOWN_REQ_MASK": ee.shutdown_req_mask,
        "EE_SHUTDOWN_STATE_ADDR": sym["eeprom_shutdown_state_address"],
        "EE_REINIT_MODE_ADDR": sym["eeprom_reinit_mode_address"],
        "EE_VBAT_ADDR": sym["vbat_address"],
        "EE_VBAT_MIN_IMM": _vbat_min_imm(ee.vbat_min_raw),
        "EE_PCDR_ADDR": sym["pcdr_address"],
        "EE_PCDR_CS_MASK": ee.pcdr_cs_mask,
        "EE_CS_CLEAR_MASK": (~ee.pcdr_cs_mask) & 0xFFFF,
        "EE_SCI2_BASE": sym["sci2_base_address"],
        # Limiter shared pointer
        "MS_THROTTLE_PTRS": 0x000D35CC + delta,
    }

    if profile.map_variant == "dual-cvtc":
        extra = profile.extra_cvtc_storage
        if extra is None:
            raise ValueError(f"{profile.rom}: missing extra_cvtc_storage")
        symbols.update(
            {
                "MS_CVTC_ADAPTER_ORG": 0x000D23C0 + delta,
                "MS_CVTC_ADAPTER_POOL_ORG": 0x000D23E0 + delta,
                "MS_CVTC_STOCK_WRAPPER": hooks["intake_cvtc_target_lookup"].stock,
                "MS_CVTC_BASE": fam["intake_cvtc_target"],
                "MS_CVTC_PTRS": 0x000D3590 + delta,
                "MS_SECONDARY_CVTC_ADAPTER_ORG": extra.adapter.start,
                "MS_SECONDARY_CVTC_BASE": fam["exhaust_cvtc_target"],
                "MS_SECONDARY_CVTC_STOCK_WRAPPER": sym["exhaust_lookup"],
                "MS_SECONDARY_CVTC_PTRS": extra.pointer_table,
                "MS_FUEL_CUT_PTRS": 0x000D35B8 + delta,
                "MS_FUEL_CUT_SHADOW": base_map.ram.fuel_cut_shadow.start + ram_delta,
                "MS_FUEL_CUT_STOCK_TAIL": fam["rev_limit_fuel_cut"] + 8,
                "MS_THROTTLE_STOCK_CLUSTER": hooks["rev_throttle_cluster_base"].stock,
                "MS_THROTTLE_SHADOW": base_map.ram.throttle_shadow.start + ram_delta,
                "MS_THROTTLE_SELECTED_SHADOW": (
                    base_map.ram.throttle_shadow.start
                    + ram_delta
                    + base_map.ram.throttle_selected_offset
                ),
                "MS_THROTTLE_RUNTIME_SCALAR": sym["throttle_runtime"],
            }
        )
    elif vq37:
        symbols.update(
            {
                "MS_FUEL_COMP_ALT_BASE": fam["fuel_compensation_main_alternate"],
                "MS_FUEL_COMP_ALT_PTRS": 0x000D3590 + delta,
                "MS_IDLE_POOL_2_ADAPTER_ORG": 0x000D23C0 + delta,
                "MS_IDLE_POOL_2_ADAPTER_POOL_ORG": 0x000D23E0 + delta,
                "MS_IDLE_POOL_2_STOCK_WRAPPER": hooks["idle_ignition_lookup_pool_2"].stock,
                "MS_COLD_IDLE_POOL_2_BASE": fam["cold_idle_ignition_timing"],
                "MS_WARM_IDLE_POOL_2_BASE": fam["idle_ignition_timing_alternate"],
                "MS_COLD_IDLE_POOL_2_PTRS": 0x000D4040 + delta,
                "MS_WARM_IDLE_POOL_2_PTRS": 0x000D35B8 + delta,
                "MS_VQ37_FUEL_CAP_PTRS": 0x000D22EC + delta,
                "MS_VQ37_FUEL_CURVE_PTRS": 0x000D4068 + delta,
                "MS_VQ37_FUEL_CAP_SHADOW": 0xFFFF5D10 + ram_delta,
                "MS_VQ37_FUEL_CURVE_SHADOW": 0xFFFF5D14 + ram_delta,
                "MS_VQ37_THROTTLE_SELECTED_SHADOW": 0xFFFF5D38 + ram_delta,
            }
        )
        state_storage = profile.ignition_state_storage
        if state_storage is not None:
            st_fam = state_storage.family_by_key
            symbols.update(
                {
                    "MS_IGNITION_STATE_ADAPTER_ORG": state_storage.adapter.start,
                    "MS_IGNITION_STATE_STOCK_LOOKUP": hooks["ignition_state_lookup"].stock,
                    "MS_IGNITION_STATE_3_BASE": fam["ignition_surface_state_3"],
                    "MS_IGNITION_STATE_3_PTRS": st_fam["ignition_surface_state_3"].pointer_table,
                    "MS_IGNITION_STATE_4_BASE": fam["ignition_surface_state_4"],
                    "MS_IGNITION_STATE_4_PTRS": st_fam["ignition_surface_state_4"].pointer_table,
                    "MS_IGNITION_STATE_5_BASE": fam["ignition_surface_state_5"],
                    "MS_IGNITION_STATE_5_PTRS": st_fam["ignition_surface_state_5"].pointer_table,
                    "MS_IGNITION_STATE_6_7_BASE": fam["ignition_surface_state_6_7"],
                    "MS_IGNITION_STATE_6_7_PTRS": st_fam[
                        "ignition_surface_state_6_7"
                    ].pointer_table,
                }
            )

    if profile.capabilities.can_telemetry:
        can_sym = profile.can_symbol_by_key
        can_hooks = profile.can_hook_by_key
        control_mailbox = dict(base_can.control_mailbox_overrides).get(
            profile.rom, base_can.control_mailbox
        )
        ctrl_addr = 0xFFFFD900 + control_mailbox * 0x20
        ctrl_off = 0 if control_mailbox >= 16 else 2
        ctrl_mask = 1 << (control_mailbox & 15)
        mailbox_index = can_sym["mailbox_index"]
        mb_addr = 0xFFFFD900 + mailbox_index * 0x20
        mb_off = 0 if mailbox_index >= 16 else 2
        dyn_start = (
            SH7059_CAN_DYNAMIC_WINDOW_START
            if profile.family in rom_address_profiles.SH7059_FAMILIES
            else CAN_DYNAMIC_WINDOW_START
        )
        tail_chain = profile.telemetry_completion_variant.endswith("-tail-chain")
        symbols.update(
            {
                **_shifted(_CAN_COMMON_ORIGINS, delta),
                "CAN_COMPLETION_TAIL_CHAIN": 1 if tail_chain else 0,
                "CAN_CONFIG_ADDR": base_can.configuration.start + delta,
                "CAN_STATE_RAM": base_can.ram.state.start + ram_delta,
                "CAN_MARGIN_LATCH_RAM": base_can.ram.state.start + ram_delta + 0x10,
                "CAN_BANK_A_RAM": base_can.ram.bank_a.start + ram_delta,
                "CAN_BANK_B_RAM": base_can.ram.bank_b.start + ram_delta,
                "CAN_WATCH_RAM": base_can.ram.watch.start + ram_delta,
                "CAN_MAIN_STOCK": can_hooks["coherent_snapshot_call"].base,
                "CAN_KNOCK_STOCK": can_hooks["knock_interval_latch"].base,
                "CAN_STARTUP_STOCK": can_hooks["startup_state_clear"].base,
                "CAN_KNOCK_MARGIN_STOCK": can_hooks["knock_margin_latch"].base,
                "CAN_HCAN1_INIT_STOCK": can_hooks["hcan1_primary_init"].base,
                "CAN_STOCK_SLE1_ISR": can_hooks["hcan1_sle1_vector"].base,
                "CAN_KNOCK_COUNT": can_sym["knock_count"],
                "CAN_KNOCK_MASK": can_sym["knock_mask"],
                "CAN_MARGIN_SELECTOR": can_sym["knock_selector_config"],
                "CAN_MARGIN_CH_ALT": can_sym["knock_channel_alternate"],
                "CAN_MARGIN_CH_PRI": can_sym["knock_channel_primary"],
                "CAN_MARGIN_METRIC": can_sym["knock_metric_base"],
                "CAN_MARGIN_THRESHOLD": can_sym["knock_threshold_base"],
                "CAN_DYN_WINDOW_START": dyn_start,
                "CAN_MAILBOX_CTRL": mb_addr,
                "CAN_TXPR": 0xFFFFD820 + mb_off,
                "CAN_TXACK": 0xFFFFD830 + mb_off,
                "CAN_ABACK": 0xFFFFD838 + mb_off,
                "CAN_IRR1": 0xFFFFD808,
                "CAN_MAILBOX_MASK": can_sym["mailbox_mask"],
                "CAN_CTRL_MAILBOX": ctrl_addr,
                "CAN_CTRL_RXPR": 0xFFFFD840 + ctrl_off,
                "CAN_CTRL_RFPR": 0xFFFFD848 + ctrl_off,
                "CAN_CTRL_MBIMR": 0xFFFFD850 + ctrl_off,
                "CAN_CTRL_UMSR": 0xFFFFD858 + ctrl_off,
                "CAN_CTRL_MAILBOX_MASK": ctrl_mask,
            }
        )
        if not tail_chain:
            symbols["CAN_STOCK_ACTIVITY_STATE"] = can_sym["stock_activity_state"]
            symbols["CAN_STOCK_MB28_COMPLETE"] = can_sym["stock_isr_helper"]
    return symbols


@cache
def symbols_for_rom(rom: str) -> dict[str, int]:
    """Return the complete ``{SYMBOL_NAME: int}`` binding table for ``rom``."""
    target = str(rom).upper()
    if target in EXACT_ROMS:
        return _exact_symbols(target)
    if target in RELOCATED_ROMS:
        return symbols_for_profile(rom_address_profiles.profile_for_rom(target))
    raise ValueError(f"unsupported target ROM {rom!r}; supported: {', '.join(SUPPORTED_ROMS)}")


def _format_equ_value(value: int) -> str:
    if value < 0:
        return f"-0x{-value:X}"
    if value > 0xFFFF:
        return f"0x{value:08X}"
    return f"0x{value:X}"


def render_equ_header(rom: str, *, symbols: Mapping[str, int] | None = None) -> str:
    """Render a GNU SH-2E ``.equ`` header defining every target binding for ``rom``."""
    target = str(rom).upper()
    resolved = symbols_for_rom(target) if symbols is None else dict(symbols)
    lines = [
        f"// Auto-generated SH-2E .equ symbol header for target {target}.",
        (
            "// Sources: patches/rom-address-profiles.toml, "
            "patches/runtime-bindings.toml, layout manifests."
        ),
    ]
    lines.extend(f".equ {name}, {_format_equ_value(resolved[name])}" for name in sorted(resolved))
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rom",
        required=True,
        help=f"Target ROM ({', '.join(SUPPORTED_ROMS)}).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional output path for the .equ header (stdout when omitted).",
    )
    args = parser.parse_args(argv)
    rendered = render_equ_header(args.rom)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
