"""Public facade for the Rotational Idle (`RICF` v2) firmware feature."""

from __future__ import annotations

from typing import TYPE_CHECKING

from patches.core.facade import resolve_facade

if TYPE_CHECKING:
    from patches.core.publish import PatchError
    from patches.rotational_idle.rotational_idle import (
        AIR_CAP_NATIVE,
        AIR_RAMP_IN_STEP,
        AIR_RAMP_OUT_STEP,
        CONFIG_SIZE,
        COOLDOWN_TICKS,
        DEFAULT_Q_MAX,
        DEFAULT_SLOTS,
        HEAD_SENTINEL_OFFSET,
        HOLD_TICKS,
        MAGIC,
        MAX_IGN_CMD,
        MAX_Q_LIMIT,
        MAX_RPM_NATIVE,
        MIL_FLASH_TICKS,
        MIN_IGN_CMD,
        MIN_RPM_NATIVE,
        ORDER_MASKS,
        Q_RATE_LIMIT,
        QUIET_EVENTS_THRESHOLD,
        REARM_TICKS,
        SCHEMA_VERSION,
        SENTINEL,
        SLOT_COUNT,
        SLOT_SIZE,
        SLOTS_OFFSET,
        STATUS_ACTIVE_ACTUATING,
        STATUS_ATTEMPT_FAILED,
        STATUS_BUTTON_HELD,
        STATUS_CONFIG_VALID,
        STATUS_MISFIRE_OWNED,
        STATUS_PN_OK,
        STATUS_STATIONARY_OK,
        TAIL_SENTINEL_OFFSET,
        AbortReason,
        Calibration,
        Phase,
        RotatorState,
        RuntimeState,
        SlotConfig,
        TickInputs,
        step_tick,
    )
    from patches.rotational_idle.rotational_idle_assembly import (
        DEFAULT_PAYLOADS,
        SOURCE_LABELS,
        load_payloads,
        render_payloads,
        validate_assembly_sources,
    )
    from patches.rotational_idle.rotational_idle_compose import (
        Composition,
        build_base_composition,
        compose,
        composition_write_ranges,
    )
    from patches.rotational_idle.rotational_idle_layout import (
        DEFAULT_MANIFEST,
        DiagnosticSlot,
        Layout,
        RamLayout,
        export_romviz,
        load_layout,
        validate_assembled_blob,
        validate_structure,
    )
    from patches.rotational_idle.rotational_idle_stage import PatchResult, patch_image

_DOM = "patches.rotational_idle.rotational_idle"
_ASM = "patches.rotational_idle.rotational_idle_assembly"
_CMP = "patches.rotational_idle.rotational_idle_compose"
_LAY = "patches.rotational_idle.rotational_idle_layout"
_STG = "patches.rotational_idle.rotational_idle_stage"

_EXPORTS: dict[str, tuple[str, str]] = {
    "PatchError": ("patches.core.publish", "PatchError"),
    **{
        name: (_DOM, name)
        for name in (
            "AIR_CAP_NATIVE",
            "AIR_RAMP_IN_STEP",
            "AIR_RAMP_OUT_STEP",
            "CONFIG_SIZE",
            "COOLDOWN_TICKS",
            "DEFAULT_Q_MAX",
            "DEFAULT_SLOTS",
            "HEAD_SENTINEL_OFFSET",
            "HOLD_TICKS",
            "MAGIC",
            "MAX_IGN_CMD",
            "MAX_Q_LIMIT",
            "MAX_RPM_NATIVE",
            "MIL_FLASH_TICKS",
            "MIN_IGN_CMD",
            "MIN_RPM_NATIVE",
            "ORDER_MASKS",
            "Q_RATE_LIMIT",
            "QUIET_EVENTS_THRESHOLD",
            "REARM_TICKS",
            "SCHEMA_VERSION",
            "SENTINEL",
            "SLOTS_OFFSET",
            "SLOT_COUNT",
            "SLOT_SIZE",
            "STATUS_ACTIVE_ACTUATING",
            "STATUS_ATTEMPT_FAILED",
            "STATUS_BUTTON_HELD",
            "STATUS_CONFIG_VALID",
            "STATUS_MISFIRE_OWNED",
            "STATUS_PN_OK",
            "STATUS_STATIONARY_OK",
            "TAIL_SENTINEL_OFFSET",
            "AbortReason",
            "Calibration",
            "Phase",
            "RotatorState",
            "RuntimeState",
            "SlotConfig",
            "TickInputs",
            "step_tick",
        )
    },
    **{
        name: (_ASM, name)
        for name in (
            "DEFAULT_PAYLOADS",
            "SOURCE_LABELS",
            "load_payloads",
            "render_payloads",
            "validate_assembly_sources",
        )
    },
    **{
        name: (_CMP, name)
        for name in ("Composition", "build_base_composition", "compose", "composition_write_ranges")
    },
    **{
        name: (_LAY, name)
        for name in (
            "DEFAULT_MANIFEST",
            "DiagnosticSlot",
            "Layout",
            "RamLayout",
            "export_romviz",
            "load_layout",
            "validate_assembled_blob",
            "validate_structure",
        )
    },
    "PatchResult": (_STG, "PatchResult"),
    "patch_image": (_STG, "patch_image"),
}

__all__ = [
    "AIR_CAP_NATIVE",
    "AIR_RAMP_IN_STEP",
    "AIR_RAMP_OUT_STEP",
    "CONFIG_SIZE",
    "COOLDOWN_TICKS",
    "DEFAULT_MANIFEST",
    "DEFAULT_PAYLOADS",
    "DEFAULT_Q_MAX",
    "DEFAULT_SLOTS",
    "HEAD_SENTINEL_OFFSET",
    "HOLD_TICKS",
    "MAGIC",
    "MAX_IGN_CMD",
    "MAX_Q_LIMIT",
    "MAX_RPM_NATIVE",
    "MIL_FLASH_TICKS",
    "MIN_IGN_CMD",
    "MIN_RPM_NATIVE",
    "ORDER_MASKS",
    "QUIET_EVENTS_THRESHOLD",
    "Q_RATE_LIMIT",
    "REARM_TICKS",
    "SCHEMA_VERSION",
    "SENTINEL",
    "SLOTS_OFFSET",
    "SLOT_COUNT",
    "SLOT_SIZE",
    "SOURCE_LABELS",
    "STATUS_ACTIVE_ACTUATING",
    "STATUS_ATTEMPT_FAILED",
    "STATUS_BUTTON_HELD",
    "STATUS_CONFIG_VALID",
    "STATUS_MISFIRE_OWNED",
    "STATUS_PN_OK",
    "STATUS_STATIONARY_OK",
    "TAIL_SENTINEL_OFFSET",
    "AbortReason",
    "Calibration",
    "Composition",
    "DiagnosticSlot",
    "Layout",
    "PatchError",
    "PatchResult",
    "Phase",
    "RamLayout",
    "RotatorState",
    "RuntimeState",
    "SlotConfig",
    "TickInputs",
    "build_base_composition",
    "compose",
    "composition_write_ranges",
    "export_romviz",
    "load_layout",
    "load_payloads",
    "patch_image",
    "render_payloads",
    "step_tick",
    "validate_assembled_blob",
    "validate_assembly_sources",
    "validate_structure",
]


def __getattr__(name: str) -> object:
    return resolve_facade(__name__, name, _EXPORTS)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
