"""Schema constants and dataclasses for relocated ROM address profiles."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from patches.map_switching import map_switching_layout

DEFAULT_REGISTRY = Path(__file__).with_name("rom-address-profiles.toml")

PROFILE_BASE_FIELDS = frozenset(
    {
        "family",
        "layout_source",
        "rom_size",
        "rom_delta",
        "ram_delta",
        "free_rom_start",
        "free_rom_end",
        "injected_rom_start",
        "injected_rom_end",
        "free_ram_start",
        "free_ram_end",
        "injected_ram_start",
        "injected_ram_end",
        "map_variant",
        "telemetry_completion_variant",
        "capabilities",
        "telemetry_unavailable",
        "evidence",
    }
)

CAPABILITY_KEYS = frozenset({"map_switching", "rolling_launch", "can_telemetry"})

DUAL_CVTC_MAP_FAMILY_KEYS = frozenset(
    {
        "over_run_fuel_hold",
        "over_run_fuel_cut",
        "over_run_fuel_restore",
        "over_run_fuel_intermediate_restore",
        "high_octane_timing_state",
        "high_detonation_timing_state",
        "cold_idle_ignition_timing",
        "idle_ignition_timing",
        "intake_cvtc_target",
        "exhaust_cvtc_target",
        "fuel_compensation_main",
        "rev_limit_fuel_cut",
        "rev_limit_throttle_cut",
    }
)

VQ37_MAP_VARIANTS = map_switching_layout.VQ37_VARIANTS
# The SH7059 VQ37 images dispatch four 8x8 state-code ignition surfaces
# through a lookup of their own and place ECU RAM below 0xFFFF0000.
IGNITION_STATE_MAP_VARIANTS = map_switching_layout.IGNITION_STATE_VARIANTS
# These coordinators also reach a gated half of three equal-byte surfaces
# through the hooked 16x16 literals.
GATED_IGNITION_MAP_VARIANTS = frozenset({"sh7059-1nd", "sh7058-jk78"})
SH7059_FAMILIES = frozenset({"sh7059_1nd", "sh7059_1me3b", "sh7059_1ek7a"})

VQ37_MAP_FAMILY_KEYS = frozenset(
    {
        "over_run_fuel_hold",
        "over_run_fuel_cut",
        "over_run_fuel_restore",
        "over_run_fuel_intermediate_restore",
        "ignition_surface_hot",
        "ignition_surface_cold",
        "cold_idle_ignition_timing",
        "idle_ignition_timing_default",
        "idle_ignition_timing_alternate",
        "fuel_compensation_main_default",
        "fuel_compensation_main_alternate",
        "rev_limit_fuel_cut_caps",
        "rev_limit_fuel_cut_curves",
        "rev_limit_throttle_cut",
    }
)

IGNITION_STATE_FAMILY_KEYS = map_switching_layout.IGNITION_STATE_FAMILY_KEYS
IGNITION_STATE_FAMILY_BYTES = 64

VQ37_1ND_MAP_FAMILY_KEYS = VQ37_MAP_FAMILY_KEYS | frozenset(IGNITION_STATE_FAMILY_KEYS)

MAP_FAMILY_KEYS_BY_VARIANT = {
    "dual-cvtc": DUAL_CVTC_MAP_FAMILY_KEYS,
    "sh7059-1nd": VQ37_1ND_MAP_FAMILY_KEYS,
    "sh7059-1me3b": VQ37_1ND_MAP_FAMILY_KEYS,
    "sh7059-1ek7a": VQ37_1ND_MAP_FAMILY_KEYS,
    "sh7058-jk78": VQ37_MAP_FAMILY_KEYS,
}

PACKAGE3_MAP_HOOK_KEYS = frozenset(
    {
        "stationary_rx_dispatch",
        "tach_180_serializer",
        "tach_1f9_serializer",
        "eeprom_periodic_task",
    }
)

DUAL_CVTC_MAP_HOOK_KEYS = (
    frozenset(
        {
            "selector_host_call",
            "startup_initializer",
            "overrun_cut_lookup",
            "overrun_restore_lookup",
            "ignition_lookup_knock",
            "ignition_lookup_primary_a",
            "ignition_lookup_primary_b",
            "fuel_compensation_lookup_startup",
            "fuel_compensation_lookup_runtime",
            "intake_cvtc_target_lookup",
            "exhaust_cvtc_target_lookup",
            "rev_fuel_cut_base",
            "rev_throttle_cluster_base",
            "rev_throttle_scalar_base",
            "cruise_feedback_serializer",
            "idle_ignition_lookup",
        }
    )
    | PACKAGE3_MAP_HOOK_KEYS
)

VQ37_COMMON_MAP_HOOK_KEYS = (
    frozenset(
        {
            "selector_host_call",
            "startup_initializer",
            "overrun_cut_lookup",
            "overrun_restore_lookup",
            "ignition_lookup_1",
            "ignition_lookup_2",
            "ignition_lookup_3",
            "ignition_lookup_4",
            "fuel_compensation_lookup_startup",
            "fuel_compensation_lookup_runtime",
            "idle_ignition_lookup_pool_1",
            "idle_ignition_lookup_pool_2",
            "rev_throttle_scalar_base",
            "cruise_feedback_serializer",
        }
    )
    | PACKAGE3_MAP_HOOK_KEYS
)

VQ37_1ND_MAP_HOOK_KEYS = VQ37_COMMON_MAP_HOOK_KEYS | {
    "ignition_state_lookup",
    "rev_fuel_cut_caps_base",
    "rev_fuel_cut_activation_curve_base",
    "rev_fuel_cut_release_curve_base",
}

# Every declared fused-coordinator lookup pool is redirected independently of reachability.
VQ37_FUSED_MAP_HOOK_KEYS = VQ37_1ND_MAP_HOOK_KEYS | {
    "ignition_lookup_5",
    "ignition_state_lookup_earlier",
}

VQ37_JK78_MAP_HOOK_KEYS = VQ37_COMMON_MAP_HOOK_KEYS | {
    "rev_fuel_cut_caps_base",
    "rev_fuel_cut_release_cap_base",
    "rev_fuel_cut_curves_base",
}

MAP_HOOK_KEYS_BY_VARIANT = {
    "dual-cvtc": DUAL_CVTC_MAP_HOOK_KEYS,
    "sh7059-1nd": VQ37_1ND_MAP_HOOK_KEYS,
    "sh7059-1me3b": VQ37_FUSED_MAP_HOOK_KEYS,
    "sh7059-1ek7a": VQ37_FUSED_MAP_HOOK_KEYS,
    "sh7058-jk78": VQ37_JK78_MAP_HOOK_KEYS,
}

PACKAGE3_MAP_SYMBOL_KEYS = frozenset(
    {
        "rpm_coarse_address",
        "rpm_fine_address",
        "brake_address",
        "app1_address",
        "app2_address",
        "port_state_address",
        "hcan1_state_address",
        "rx_state_address",
        "rx_raw_speed_address",
        "mil_byte_address",
        "tach_180_payload_address",
        "tach_1f9_payload_address",
        "stock_busy_address",
        "eeprom_shutdown_req_address",
        "eeprom_shutdown_state_address",
        "eeprom_reinit_mode_address",
        "vbat_address",
        "stock_sci2_acquire",
        "stock_sci2_release",
        "sci2_base_address",
        "pcdr_address",
        "pldr_address",
    }
)

DUAL_CVTC_MAP_SYMBOL_KEYS = (
    frozenset(
        {
            "selector_function",
            "button_state",
            "diagnostic_state",
            "ascd_state",
            "startup_initializer",
            "dfco_lookup",
            "ignition_lookup",
            "fuel_compensation_lookup",
            "exhaust_lookup",
            "idle_ignition_lookup",
            "feedback_serializer",
            "feedback_status_byte",
            "throttle_container",
            "throttle_runtime",
        }
    )
    | PACKAGE3_MAP_SYMBOL_KEYS
)

VQ37_MAP_SYMBOL_KEYS = (
    frozenset(
        {
            "selector_function",
            "button_state",
            "diagnostic_state",
            "ascd_state",
            "startup_initializer",
            "dfco_lookup",
            "ignition_lookup",
            "fuel_compensation_lookup",
            "idle_ignition_lookup",
            "feedback_serializer",
            "feedback_status_byte",
            "ignition_coordinator_config_byte",
            "ignition_gated_surface_1",
            "ignition_gated_surface_2",
            "ignition_gated_surface_3",
        }
    )
    | PACKAGE3_MAP_SYMBOL_KEYS
)

VQ37_FUSED_MAP_SYMBOL_KEYS = VQ37_MAP_SYMBOL_KEYS - {
    "ignition_gated_surface_1",
    "ignition_gated_surface_2",
    "ignition_gated_surface_3",
}

MAP_SYMBOL_KEYS_BY_VARIANT = {
    "dual-cvtc": DUAL_CVTC_MAP_SYMBOL_KEYS,
    "sh7059-1nd": VQ37_MAP_SYMBOL_KEYS,
    "sh7059-1me3b": VQ37_FUSED_MAP_SYMBOL_KEYS,
    "sh7059-1ek7a": VQ37_FUSED_MAP_SYMBOL_KEYS,
    "sh7058-jk78": VQ37_MAP_SYMBOL_KEYS,
}

ROLLING_HOOK_KEYS = frozenset(
    {
        "displaced_periodic_task",
        "selector_arbitration",
        "startup_state_clear",
        "primary_ignition_command",
        "feedback_arbitration",
    }
)

VQ37_ROLLING_HOOK_KEYS = ROLLING_HOOK_KEYS | {
    "fuel_cut_coordinator",
}

ROLLING_HOOK_KEYS_BY_VARIANT = {
    "dual-cvtc": ROLLING_HOOK_KEYS,
    "sh7059-1nd": VQ37_ROLLING_HOOK_KEYS,
    "sh7059-1me3b": VQ37_ROLLING_HOOK_KEYS,
    "sh7058-jk78": VQ37_ROLLING_HOOK_KEYS,
}

ROLLING_DIAGNOSTIC_KEYS = frozenset(
    {
        "phase_abort_reason",
        "flags",
        "map_mode_snapshot",
        "run_ticks",
        "rearm_ticks",
        "captured_rpm_native",
        "target_speed",
        "torque_fraction",
        "speed_error",
    }
)

ROLLING_SYMBOL_KEYS = frozenset(
    {
        "periodic_task_slot",
        "periodic_task_table",
        "scheduler_task",
        "rpm",
        "vehicle_speed",
        "pedal",
        "coolant_index",
        "button_state",
        "ascd_state",
        "fuel_inhibit",
        "apc_mode",
        "apc_output",
        "unsigned_divide",
        "stock_ignition_consumer",
    }
)

VQ37_ROLLING_SYMBOL_KEYS = ROLLING_SYMBOL_KEYS | {
    "fuel_cut_coordinator",
    "fuel_inhibit_mask",
}

ROLLING_SYMBOL_KEYS_BY_VARIANT = {
    "dual-cvtc": ROLLING_SYMBOL_KEYS,
    "sh7059-1nd": VQ37_ROLLING_SYMBOL_KEYS,
    "sh7059-1me3b": VQ37_ROLLING_SYMBOL_KEYS,
    "sh7058-jk78": VQ37_ROLLING_SYMBOL_KEYS,
}

CAN_HOOK_KEYS = frozenset(
    {
        "coherent_snapshot_call",
        "knock_interval_latch",
        "knock_margin_latch",
        "startup_state_clear",
        "hcan1_sle1_vector",
        "hcan1_primary_init",
        "hcan1_recovery_init",
    }
)

CAN_SYMBOL_KEYS_COMMON = frozenset(
    {
        "coherent_snapshot",
        "knock_function",
        "knock_count",
        "knock_mask",
        "knock_selector_config",
        "knock_channel_primary",
        "knock_channel_alternate",
        "knock_metric_base",
        "knock_threshold_base",
        "hcan1_init",
        "stock_sle1_isr",
        "feedback_config_record_address",
        "feedback_config_record_value",
        "feedback_dispatch_literal",
        "feedback_payload_base_literal",
        "feedback_payload_base",
        "feedback_payload_offset",
        "feedback_status_byte",
        "mailbox_record_address",
        "mailbox_record_stock",
        "occupied_mailbox_record_address",
        "occupied_mailbox_record_stock",
        "mailbox_index",
        "mailbox_data",
        "mailbox_mask",
    }
)

CAN_COMPLETION_VARIANTS = frozenset({"mailbox26-tail-chain"})

# The dual-CVTC profiles also bind the stock mailbox-28 completion helper.
CAN_SYMBOL_KEYS_BY_VARIANT = {
    "dual-cvtc": CAN_SYMBOL_KEYS_COMMON | {"stock_isr_helper"},
    "sh7059-1nd": CAN_SYMBOL_KEYS_COMMON,
    "sh7059-1me3b": CAN_SYMBOL_KEYS_COMMON,
    "sh7059-1ek7a": CAN_SYMBOL_KEYS_COMMON,
    "sh7058-jk78": CAN_SYMBOL_KEYS_COMMON,
}

EVIDENCE_KEYS = frozenset({"free_rom", "free_ram", "maps", "rolling", "can", "telemetry"})

EXTRA_STORAGE_KEYS = frozenset({"adapter_start", "adapter_end", "pointer_table", "copies"})

IGNITION_STATE_STORAGE_KEYS = frozenset(
    {"adapter_start", "adapter_end", *IGNITION_STATE_FAMILY_KEYS}
)
IGNITION_STATE_FAMILY_STORAGE_KEYS = frozenset({"pointer_table", "copies"})
IGNITION_STATE_ADAPTER_BYTES = 0x80
# The SH7059 state-code ignition adapter follows the 0x80-byte canonical slot
# 0x000D5000..0x000D5080, which the VQ37VHR layouts leave unused.
EXTRA_CVTC_ADAPTER_CANONICAL = 0x000D5000
IGNITION_STATE_ADAPTER_CANONICAL = 0x000D5080
UNREFERENCED_ROUTINE_KEYS = frozenset({"start", "end"})
CRUISE_FREE_PROFILE_KEYS = frozenset(
    {
        "rom_start",
        "rom_end",
        "ram_start",
        "ram_end",
        "startup_wrapper_start",
        "startup_wrapper_end",
        "brake_mask",
        "port_ready_mask",
        "hcan1_init_mask",
        "rx_new_frame_mask",
        "mil_mask",
    }
)
EEPROM_PERSISTENCE_PROFILE_KEYS = frozenset(
    {
        "rom_start",
        "rom_end",
        "ram_start",
        "ram_end",
        "page_a_address",
        "page_b_address",
        "pcdr_cs_mask",
        "pldr_ig_mask",
        "ig_on_mask",
        "start_mask",
        "shutdown_req_mask",
        "vbat_min_raw",
        "startup_cold_return_pc",
        "startup_warm_return_pc",
        "startup_shared_pointer",
        "acquire_entry_word",
        "release_entry_word",
    }
)


class AddressProfileError(ValueError):
    """Raised when an exact address profile is incomplete or inconsistent."""


@dataclass(frozen=True, order=True)
class AddressRange:
    start: int
    end: int

    def __post_init__(self) -> None:
        if self.start < 0 or self.end <= self.start:
            raise AddressProfileError(f"invalid half-open range [{self.start:#x}, {self.end:#x})")

    @property
    def size(self) -> int:
        return self.end - self.start

    def contains(self, other: AddressRange) -> bool:
        return self.start <= other.start and other.end <= self.end

    def overlaps(self, other: AddressRange) -> bool:
        return self.start < other.end and other.start < self.end


@dataclass(frozen=True)
class HookBinding:
    key: str
    address: int
    stock: int
    base: int
    replacement: int


@dataclass(frozen=True)
class DiagnosticBinding:
    key: str
    did: int
    pointer_address: int
    target: int
    width: int


@dataclass(frozen=True)
class ExtraCvtcStorage:
    adapter: AddressRange
    pointer_table: int
    copies: tuple[int, ...]


@dataclass(frozen=True)
class FamilyStorage:
    key: str
    pointer_table: int
    copies: tuple[int, ...]


@dataclass(frozen=True)
class IgnitionStateStorage:
    adapter: AddressRange
    families: tuple[FamilyStorage, ...]

    @property
    def family_by_key(self) -> dict[str, FamilyStorage]:
        return {item.key: item for item in self.families}

    @property
    def ranges(self) -> tuple[AddressRange, ...]:
        result = [self.adapter]
        for item in self.families:
            result.append(AddressRange(item.pointer_table, item.pointer_table + 20))
            result.extend(
                AddressRange(address, address + IGNITION_STATE_FAMILY_BYTES)
                for address in item.copies
            )
        return tuple(result)


@dataclass(frozen=True)
class CruiseFreeProfile:
    rom: AddressRange
    ram: AddressRange
    startup_wrapper: AddressRange
    brake_mask: int
    port_ready_mask: int
    hcan1_init_mask: int
    rx_new_frame_mask: int
    mil_mask: int


@dataclass(frozen=True)
class EepromPersistenceProfile:
    rom: AddressRange
    ram: AddressRange
    page_a_address: int
    page_b_address: int
    pcdr_cs_mask: int
    pldr_ig_mask: int
    ig_on_mask: int
    start_mask: int
    shutdown_req_mask: int
    vbat_min_raw: int
    startup_cold_return_pc: int
    startup_warm_return_pc: int
    startup_shared_pointer: bool
    acquire_entry_word: int
    release_entry_word: int


@dataclass(frozen=True)
class Capabilities:
    map_switching: bool
    rolling_launch: bool
    can_telemetry: bool


@dataclass(frozen=True)
class AddressProfile:
    rom: str
    family: str
    layout_source: str
    rom_size: int
    rom_delta: int
    ram_delta: int
    free_rom: AddressRange
    injected_rom: AddressRange
    free_ram: AddressRange
    injected_ram: AddressRange
    map_variant: str
    telemetry_completion_variant: str
    capabilities: Capabilities
    map_families: tuple[tuple[str, int], ...]
    map_hooks: tuple[HookBinding, ...]
    map_symbols: tuple[tuple[str, int], ...]
    rolling_hooks: tuple[HookBinding, ...]
    rolling_diagnostics: tuple[DiagnosticBinding, ...]
    rolling_symbols: tuple[tuple[str, int], ...]
    can_hooks: tuple[HookBinding, ...]
    can_symbols: tuple[tuple[str, int], ...]
    telemetry_sources: tuple[tuple[str, int], ...]
    telemetry_unavailable: tuple[str, ...]
    telemetry_zero_source: int | None
    extra_cvtc_storage: ExtraCvtcStorage | None
    ignition_state_storage: IgnitionStateStorage | None
    evidence: tuple[tuple[str, str], ...]
    ignition_unreferenced_routine: AddressRange | None = None
    cruise_free: CruiseFreeProfile | None = None
    eeprom_persistence: EepromPersistenceProfile | None = None

    @property
    def map_family_by_key(self) -> dict[str, int]:
        return dict(self.map_families)

    @property
    def map_hook_by_key(self) -> dict[str, HookBinding]:
        return {item.key: item for item in self.map_hooks}

    @property
    def map_symbol_by_key(self) -> dict[str, int]:
        return dict(self.map_symbols)

    @property
    def rolling_hook_by_key(self) -> dict[str, HookBinding]:
        return {item.key: item for item in self.rolling_hooks}

    @property
    def rolling_diagnostic_by_key(self) -> dict[str, DiagnosticBinding]:
        return {item.key: item for item in self.rolling_diagnostics}

    @property
    def rolling_symbol_by_key(self) -> dict[str, int]:
        return dict(self.rolling_symbols)

    @property
    def can_hook_by_key(self) -> dict[str, HookBinding]:
        return {item.key: item for item in self.can_hooks}

    @property
    def can_symbol_by_key(self) -> dict[str, int]:
        return dict(self.can_symbols)

    @property
    def telemetry_source_by_name(self) -> dict[str, int]:
        return dict(self.telemetry_sources)

    @property
    def enabled_capabilities(self) -> frozenset[str]:
        return frozenset(key for key in CAPABILITY_KEYS if bool(getattr(self.capabilities, key)))
