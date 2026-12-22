"""Expected literal maps for canonical JK08A map-switching assembly validation."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from patches.map_switching._map_switching_layout_types import Layout


def _hook_stock_for_adapter(layout: Layout, adapter_key: str) -> int:
    entry = layout.code_region_by_key[adapter_key].entry
    stocks = {hook.stock for hook in layout.hooks if hook.replacement == entry}
    if len(stocks) != 1:
        raise ValueError(f"{adapter_key}: expected one stock wrapper, found {stocks}")
    return stocks.pop()


def _expected_long_literals(layout: Layout) -> dict[str, int]:
    family = layout.family_by_key
    hooks = {hook.key: hook for hook in layout.hooks}
    code = layout.code_region_by_key
    fuel_cut = family["rev_limit_fuel_cut"]
    throttle = family["rev_limit_throttle_cut"]
    if (
        fuel_cut.shadow_start is None
        or throttle.shadow_start is None
        or throttle.runtime_shadow_address is None
    ):
        raise ValueError("canonical limiter families require shadow and runtime addresses")
    literals: dict[str, int] = {
        "host_stock_function": hooks["selector_host_call"].stock,
        "host_selector_state": layout.ram.selector.start,
        "host_current_code": 0xFFFF2A85,
        "host_ascd_status": 0xFFFF41AE,
        "host_diagnostic_status": 0xFFFF2A84,
        "host_limiter_commit": code["limiter_commit"].entry,
        "feedback_stock_serializer": layout.feedback.serializer,
        "feedback_engine_entry": code["cruise_feedback_engine"].entry,
        "feedback_selector_state": layout.ram.selector.start,
        "feedback_status_byte": layout.feedback.status_byte_address,
        "selector_state_address": layout.ram.selector.start,
        "startup_stock_initializer": hooks["startup_initializer"].stock,
        "startup_selector_state": layout.ram.selector.start,
        "startup_commit_entry": code["limiter_commit"].entry,
        "overrun_cut_base": family["over_run_fuel_cut"].canonical_address,
        "overrun_restore_base": family["over_run_fuel_restore"].canonical_address,
        "overrun_stock_wrapper": 0x00026388,
        "overrun_cut_pointers": family["over_run_fuel_cut"].pointer_table,
        "overrun_restore_pointers": family["over_run_fuel_restore"].pointer_table,
        "full_dfco_hold_base": family["over_run_fuel_hold"].canonical_address,
        "full_dfco_entry_base": family["over_run_fuel_cut"].canonical_address,
        "full_dfco_full_restore_base": family["over_run_fuel_restore"].canonical_address,
        "full_dfco_intermediate_restore_base": family[
            "over_run_fuel_intermediate_restore"
        ].canonical_address,
        "full_dfco_stock_wrapper": _hook_stock_for_adapter(layout, "full_dfco_adapter"),
        "full_dfco_hold_pointers": family["over_run_fuel_hold"].pointer_table,
        "full_dfco_entry_pointers": family["over_run_fuel_cut"].pointer_table,
        "full_dfco_full_restore_pointers": family["over_run_fuel_restore"].pointer_table,
        "full_dfco_intermediate_restore_pointers": family[
            "over_run_fuel_intermediate_restore"
        ].pointer_table,
        "high_octane_timing_state_base": family["high_octane_timing_state"].canonical_address,
        "high_detonation_timing_state_base": family[
            "high_detonation_timing_state"
        ].canonical_address,
        "ignition_stock_wrapper": _hook_stock_for_adapter(layout, "ignition_adapter"),
        "high_octane_timing_state_pointers": family["high_octane_timing_state"].pointer_table,
        "high_detonation_timing_state_pointers": family[
            "high_detonation_timing_state"
        ].pointer_table,
        "fuel_compensation_base": family["fuel_compensation_main"].canonical_address,
        "fuel_compensation_stock_wrapper": _hook_stock_for_adapter(
            layout, "fuel_compensation_adapter"
        ),
        "fuel_compensation_pointers": family["fuel_compensation_main"].pointer_table,
        "cvtc_target_base": family["exhaust_cvtc_target"].canonical_address,
        "cvtc_target_stock_wrapper": _hook_stock_for_adapter(layout, "cvtc_target_adapter"),
        "cvtc_target_pointers": family["exhaust_cvtc_target"].pointer_table,
        "cold_idle_ignition_base": family["cold_idle_ignition_timing"].canonical_address,
        "idle_ignition_base": family["idle_ignition_timing"].canonical_address,
        "idle_ignition_stock_wrapper": _hook_stock_for_adapter(layout, "idle_ignition_adapter"),
        "map_switching_selector": code["adapter_select_helper"].entry,
        "cold_idle_ignition_pointers": family["cold_idle_ignition_timing"].pointer_table,
        "idle_ignition_pointers": family["idle_ignition_timing"].pointer_table,
        "fuel_cut_pointer_table": fuel_cut.pointer_table,
        "fuel_cut_shadow": fuel_cut.shadow_start,
        "fuel_cut_stock_tail": fuel_cut.stock_container_start + fuel_cut.byte_length,
        "throttle_stock_cluster": throttle.stock_container_start,
        "throttle_shadow": throttle.shadow_start,
        "throttle_pointer_table": throttle.pointer_table,
        "throttle_selected_shadow": throttle.shadow_start + throttle.selected_offset,
        "throttle_runtime_scalar": throttle.runtime_shadow_address,
        "selector_state": layout.ram.selector.start,
    }
    if layout.cruise_free is not None:
        cf = layout.cruise_free
        literals.pop("host_diagnostic_status")
        literals.pop("feedback_status_byte")
        literals.update(
            {
                "host_cf_menu": code["cruise_free_menu"].entry,
                "host_cf_finalize": code["cruise_free_step"].entry,
                "startup_cruise_free_init": code["cruise_free_startup_init"].entry,
                "feedback_mil_byte": cf.mil_byte_address,
                "feedback_cf_ext": code["cruise_free_feedback_ext"].entry,
                "cf_init_ram": cf.ram.start,
                "stat_stock_rx_dispatch": hooks["stationary_rx_dispatch"].stock,
                "stat_cf_ram": cf.ram.start,
                "stat_port_state": cf.port_state_address,
                "stat_hcan1_state": cf.hcan1_state_address,
                "stat_rx_state": cf.rx_state_address,
                "stat_rx_raw_hi": cf.rx_raw_speed_address,
                "stat_config_addr": cf.config.start,
                "cf_ram_base": cf.ram.start,
                "cf_config_base": cf.config.start,
                "cf_selector_state": layout.ram.selector.start,
                "cf_diag_status": cf.diagnostic_state_address,
                "cf_rpm_fine": cf.rpm_fine_address,
                "cf_rpm_coarse": cf.rpm_coarse_address,
                "cf_brake_byte": cf.brake_address,
                "cf_app1_addr": cf.app1_address,
                "cf_app2_addr": cf.app2_address,
                "cf_magic_word": 0x4D534346,
                "cf_sentinel_word": 0xA55A5AA5,
                "cf_unobserved": 0x00FFFFFF,
                "ascd_en_cf_ram": cf.ram.start,
                "ascd_en_cfg": cf.config.start,
                "ascd_en_sel": layout.ram.selector.start,
                "fbext_config": cf.config.start,
                "fbext_cf_ram": cf.ram.start,
                "tach_rpm_fine": cf.rpm_fine_address,
                "tach_rpm_coarse": cf.rpm_coarse_address,
                "tach_app1": cf.app1_address,
                "tach_app2": cf.app2_address,
                "cf_live_port": cf.port_state_address,
                "cf_live_hcan": cf.hcan1_state_address,
                "tach_stock_180": hooks["tach_180_serializer"].stock,
                "tach_180_payload": cf.tach_180_payload_address,
                "tach_stock_1f9": hooks["tach_1f9_serializer"].stock,
                "tach_1f9_payload": cf.tach_1f9_payload_address,
                "tach_config": cf.config.start,
                "tach_cf_ram": cf.ram.start,
                "menu_cf_ram": cf.ram.start,
                "menu_sel_ram": layout.ram.selector.start,
                "menu_current_code": 0xFFFF2A85,
                "menu_limiter_commit": code["limiter_commit"].entry,
            }
        )
    if layout.eeprom_persistence is not None:
        ee = layout.eeprom_persistence
        literals.pop("startup_cruise_free_init")
        if ee.startup_cold_return_pc is not None:
            if ee.startup_can_return_pc is None:
                raise ValueError("eeprom_persistence requires startup_can_return_pc")
            literals.update(
                {
                    "startup_can_pr": ee.startup_can_return_pc,
                    "startup_cold_pr": ee.startup_cold_return_pc,
                    "startup_eeprom_boot_restore": code["eeprom_boot_restore"].entry,
                    "startup_eeprom_warm_sync": code["eeprom_warm_sync"].entry,
                }
            )
        else:
            literals.update(
                {
                    "startup_eeprom_boot_restore": code["eeprom_boot_restore"].entry,
                    "startup_eeprom_warm_sync": code["eeprom_warm_sync"].entry,
                    "startup_warm_pr": 0x00027C4C,
                }
            )
        literals.update(
            {
                "ee_cruise_free_init_1": code["cruise_free_startup_init"].entry,
                "ee_ram_base_1": ee.ram.start,
                "ee_selector_state_1": layout.ram.selector.start,
                "ee_telemetry_status_1": ee.telemetry_status_address,
                "ee_sci2_acquire_1": ee.stock_sci2_acquire,
                "ee_sci2_release_1": ee.stock_sci2_release,
                "ee_half_range_const": 0x80000000,
                "ee_ram_base_2": ee.ram.start,
                "ee_cfg_base_2": ee.config.start,
                "ee_selector_state_2": layout.ram.selector.start,
                "ee_telemetry_status_2": ee.telemetry_status_address,
                "ee_stock_sched_2": hooks["eeprom_periodic_task"].stock,
                "ee_stock_busy_2": ee.stock_busy_address,
                "ee_sci2_acquire_2": ee.stock_sci2_acquire,
                "ee_sci2_release_2": ee.stock_sci2_release,
                "ee_valid_marker_2": 0xA65DC39E,
                "ee_cfg_addr_3": ee.config.start,
                "ee_cfg_magic_3": 0x4D535045,
                "ee_cfg_sentinel_3": 0x5AA5A55A,
                "ee_pldr_addr": ee.pldr_address,
                "ee_port_state_addr": ee.port_state_address,
                "ee_shutdown_req_addr": ee.shutdown_req_address,
                "ee_shutdown_state_addr": ee.shutdown_state_address,
                "ee_reinit_mode_addr": ee.reinit_mode_address,
                "ee_vbat_addr": ee.vbat_address,
                "ee_crc_poly": 0xEDB88320,
                "ee_valid_marker_3": 0xA65DC39E,
                "ee_pcdr_addr": ee.pcdr_address,
                "ee_sci2_base": ee.sci2_base_address,
            }
        )
    return literals
