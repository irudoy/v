"""Classify the runtime layers of an image built from a registered stock image.

An image carries no runtime or the current builder runtime (including
registered legacy Map Switching and Rotational Idle generations handled by
``_runtime_endpoints_legacy``). Partial, unknown, or mixed layers are rejected
with a named reason.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from patches._runtime_endpoints_catalog import (
    CRUISE_FREE_HOOK_KEYS,
    CRUISE_FREE_UNIT_KEYS,
    EEPROM_HOOK_KEYS,
    EEPROM_UNIT_KEYS,
    ERASED_ISC_FREEZE_SHA256,
    HISTORICAL_CRUISE_FREE_PAIRS_BY_ROM,
    HISTORICAL_FEEDBACK_ENGINE_SHA256,
    HISTORICAL_FEEDBACK_FRAME_COUNTS,
    HISTORICAL_JK08A_CRUISE_FREE_PAIRS,
    HISTORICAL_ROTATIONAL_IDLE_ENDPOINTS,
    HISTORICAL_ROTATIONAL_IDLE_STOCK_HOOKS,
    LEGACY_JK08A_MAP_UNITS_SHA256,
    LEGACY_PRE_EEPROM_STARTUP_WRAPPER_SHA256,
    LIVE_TUNING_LOWER_LAYER_HOOK_KEYS,
    LIVE_TUNING_STANDALONE_CAN_LOWER_LAYER_HOOK_KEYS,
    PRE_ISC_FREEZE_STOCK_HOOKS,
    Classification,
    EndpointError,
    read_integer,
    sha256,
)
from patches._runtime_endpoints_layers import (
    configuration_record,
    require_coherent_live_tuning_endpoint,
    require_coherent_rolling_endpoint,
    require_coherent_rotational_idle_endpoint,
    require_coherent_telemetry_endpoint,
    require_complete_map_endpoint,
    strip_live_tuning_endpoint,
    strip_rotational_idle_endpoint,
    strip_telemetry_endpoint,
)

if TYPE_CHECKING:
    from patches._runtime_targets_types import RuntimeTarget

__all__ = [
    "CRUISE_FREE_HOOK_KEYS",
    "CRUISE_FREE_UNIT_KEYS",
    "EEPROM_HOOK_KEYS",
    "EEPROM_UNIT_KEYS",
    "ERASED_ISC_FREEZE_SHA256",
    "HISTORICAL_CRUISE_FREE_PAIRS_BY_ROM",
    "HISTORICAL_FEEDBACK_ENGINE_SHA256",
    "HISTORICAL_FEEDBACK_FRAME_COUNTS",
    "HISTORICAL_JK08A_CRUISE_FREE_PAIRS",
    "HISTORICAL_ROTATIONAL_IDLE_ENDPOINTS",
    "HISTORICAL_ROTATIONAL_IDLE_STOCK_HOOKS",
    "LEGACY_JK08A_MAP_UNITS_SHA256",
    "LEGACY_PRE_EEPROM_STARTUP_WRAPPER_SHA256",
    "LIVE_TUNING_LOWER_LAYER_HOOK_KEYS",
    "LIVE_TUNING_STANDALONE_CAN_LOWER_LAYER_HOOK_KEYS",
    "PRE_ISC_FREEZE_STOCK_HOOKS",
    "Classification",
    "EndpointError",
    "classify_runtime",
    "configuration_record",
    "read_integer",
    "require_coherent_live_tuning_endpoint",
    "require_coherent_rolling_endpoint",
    "require_coherent_rotational_idle_endpoint",
    "require_coherent_telemetry_endpoint",
    "require_complete_map_endpoint",
    "sha256",
    "strip_live_tuning_endpoint",
    "strip_rotational_idle_endpoint",
    "strip_telemetry_endpoint",
]


def _validate_layer_stack(target: RuntimeTarget, state: Classification, context: str) -> None:
    if state.telemetry != "absent" and state.rolling != "current":
        raise EndpointError(
            f"{context}: CAN telemetry is not layered over the current lower runtime endpoint"
        )
    if state.rotational_idle != "absent" and (
        state.telemetry != "current" or state.rolling != "current"
    ):
        raise EndpointError(
            f"{context}: Rotational Idle is not layered over the current CAN telemetry endpoint"
        )
    if state.live_tuning == "absent":
        return
    if target.live_tuning_layout is not None and target.live_tuning_layout.standalone_can:
        if (
            state.rotational_idle != "absent"
            or state.telemetry != "absent"
            or state.rolling != "current"
        ):
            raise EndpointError(
                f"{context}: Live Tuning is not layered over the current Map Switching endpoint"
            )
    elif (
        state.rotational_idle != "current"
        or state.telemetry != "current"
        or state.rolling != "current"
    ):
        raise EndpointError(
            f"{context}: Live Tuning is not layered over the current Rotational Idle endpoint"
        )


def classify_runtime(
    source: bytes | bytearray | memoryview,
    target: RuntimeTarget,
    context: str,
) -> Classification:
    """Classify the complete runtime of an image that differs from its stock
    image inside the builder write sets."""
    if target.live_tuning_layout is not None:
        lt_state = require_coherent_live_tuning_endpoint(
            source,
            target.live_tuning_layout,
            target.live_tuning_payloads,
            context,
        )
        below_lt: bytes | bytearray | memoryview = strip_live_tuning_endpoint(
            source,
            target.live_tuning_layout,
            lt_state,
            target.checksum_layout,
        )
    else:
        lt_state = "absent"
        below_lt = source
    if target.rotational_idle_layout is not None:
        ri_state = require_coherent_rotational_idle_endpoint(
            below_lt,
            target.rotational_idle_layout,
            target.rotational_idle_payloads,
            context,
        )
        below_ri: bytes | bytearray | memoryview = strip_rotational_idle_endpoint(
            below_lt,
            target.rotational_idle_layout,
            ri_state,
            target.checksum_layout,
        )
    else:
        ri_state = "absent"
        below_ri = below_lt
    telemetry_state = require_coherent_telemetry_endpoint(
        below_ri,
        target.telemetry_layout,
        target.telemetry_payloads,
        context,
        target.launch_control_layout,
        rom=target.rom,
    )
    lower_source = strip_telemetry_endpoint(
        below_ri, target.telemetry_layout, telemetry_state, target.checksum_layout
    )
    rolling_state = require_complete_map_endpoint(
        lower_source,
        target.map_layout,
        target.launch_control_layout,
        target.map_payloads,
        target.launch_control_payloads,
        context,
        target.rom,
    )
    state = Classification(
        telemetry=telemetry_state,
        rolling=rolling_state,
        rotational_idle=ri_state,
        live_tuning=lt_state,
    )
    _validate_layer_stack(target, state, context)
    if target.launch_control_layout is None:
        # The map endpoint is the complete lower runtime of a target
        # without a Rolling Launch layer.
        return Classification(
            telemetry=telemetry_state,
            rolling="absent",
            rotational_idle=ri_state,
            live_tuning=lt_state,
        )
    return state
