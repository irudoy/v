"""Classify the runtime layers of an image built from a registered stock image.

An image carries no runtime, the current builder runtime, or a registered
historical Rolling Launch endpoint under an optional current or registered
historical CAN telemetry layer. Each signature names the ROMs it describes, and
classification considers only the signatures of the selected ROM. A historical
Rolling Launch signature places its units, hooks, DID slots and record by its
own addresses. A historical CAN telemetry endpoint places its units, hooks,
record, reserve and mailbox record by its own addresses and decodes the record
under its frozen protocol. A change of the current layouts or protocol leaves
both classifications intact. Partial, unknown, or mixed layers are rejected
with a named reason.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from patches._runtime_endpoints_catalog import (
    BOUNDED_SPEED_CONTROLLER_SHA256,
    CRUISE_FREE_HOOK_KEYS,
    CRUISE_FREE_UNIT_KEYS,
    EEPROM_HOOK_KEYS,
    EEPROM_UNIT_KEYS,
    ERASED_FEEDBACK_ARBITER_SHA256,
    ERASED_FUEL_CUT_WRAPPER_SHA256,
    ERASED_ISC_FREEZE_SHA256,
    ERASED_RPM_CEILING_SHA256,
    ERASED_SPARK_CUT_SHA256,
    ERASED_SPEED_CONTROLLER_SHA256,
    ERASED_TRIM_SHA256,
    EXACT_ENDPOINT_ADDRESSES,
    FUEL_CUT_WRAPPER_ROLLING_HOOK_VALUES,
    FUEL_SHADOW_ROLLING_HOOK_VALUES,
    FUEL_SHADOW_WRAPPERS_SHA256,
    GUARDED_SPEED_CONTROLLER_SHA256,
    HISTORICAL_CRUISE_FREE_PAIRS_BY_ROM,
    HISTORICAL_FEEDBACK_ENGINE_SHA256,
    HISTORICAL_FEEDBACK_FRAME_COUNTS,
    HISTORICAL_JK08A_CRUISE_FREE_PAIRS,
    HISTORICAL_MODE_NAMES,
    HISTORICAL_ROLLING_DIDS,
    HISTORICAL_ROLLING_ENDPOINTS,
    HISTORICAL_ROTATIONAL_IDLE_ENDPOINTS,
    HISTORICAL_ROTATIONAL_IDLE_STOCK_HOOKS,
    LEGACY_JK08A_MAP_UNITS_SHA256,
    LEGACY_PRE_EEPROM_STARTUP_WRAPPER_SHA256,
    LIVE_TUNING_LOWER_LAYER_HOOK_KEYS,
    LIVE_TUNING_STANDALONE_CAN_LOWER_LAYER_HOOK_KEYS,
    PRE_FEEDBACK_ROLLING_HOOK_VALUES,
    PRE_ISC_FREEZE_STOCK_HOOKS,
    SCHEMA_2_SPEED_CONTROLLER_SHA256,
    SPARK_CUT_ROLLING_DIDS,
    SPARK_CUT_ROLLING_HOOK_VALUES,
    TELEMETRY_LOWER_ROLLING_STATES,
    Classification,
    EndpointAddresses,
    EndpointDid,
    EndpointError,
    EndpointHook,
    EndpointUnit,
    RollingEndpointSignature,
    historical_endpoint,
    historical_endpoints,
    historical_write_offsets,
    read_integer,
    sha256,
)
from patches._runtime_endpoints_historical import (
    HISTORICAL_RL_END_MARKER,
    HISTORICAL_RL_MAGIC,
    HISTORICAL_RL_MAGIC_INVERSE,
    HISTORICAL_RL_SLOT_COUNT,
    HISTORICAL_SCHEMA_FORMATS,
    SPEED_HOLD_FRAME_AGE_LIMIT_MAX,
    SPEED_HOLD_HEAD_FIELDS,
    SPEED_HOLD_HEAD_FORMAT,
    SPEED_HOLD_MODE_NAMES,
    SPEED_HOLD_SCHEMA_FORMATS,
    SPEED_HOLD_SLOT_COUNT,
    SPEED_HOLD_SLOT_FIELDS,
    SPEED_HOLD_SLOT_FORMAT,
    SPEED_HOLD_TRIM_MAX,
    SPEED_HOLD_U_ONE,
    _current_write_offsets,
    _layout_stock_bytes,
    _require_stock_outside_history,
    configuration_record,
    historical_configuration_fields,
    historical_configuration_is_valid,
    require_valid_signature,
)
from patches._runtime_endpoints_layers import (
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
    "BOUNDED_SPEED_CONTROLLER_SHA256",
    "CRUISE_FREE_HOOK_KEYS",
    "CRUISE_FREE_UNIT_KEYS",
    "EEPROM_HOOK_KEYS",
    "EEPROM_UNIT_KEYS",
    "ERASED_FEEDBACK_ARBITER_SHA256",
    "ERASED_FUEL_CUT_WRAPPER_SHA256",
    "ERASED_ISC_FREEZE_SHA256",
    "ERASED_RPM_CEILING_SHA256",
    "ERASED_SPARK_CUT_SHA256",
    "ERASED_SPEED_CONTROLLER_SHA256",
    "ERASED_TRIM_SHA256",
    "EXACT_ENDPOINT_ADDRESSES",
    "FUEL_CUT_WRAPPER_ROLLING_HOOK_VALUES",
    "FUEL_SHADOW_ROLLING_HOOK_VALUES",
    "FUEL_SHADOW_WRAPPERS_SHA256",
    "GUARDED_SPEED_CONTROLLER_SHA256",
    "HISTORICAL_CRUISE_FREE_PAIRS_BY_ROM",
    "HISTORICAL_FEEDBACK_ENGINE_SHA256",
    "HISTORICAL_FEEDBACK_FRAME_COUNTS",
    "HISTORICAL_JK08A_CRUISE_FREE_PAIRS",
    "HISTORICAL_MODE_NAMES",
    "HISTORICAL_RL_END_MARKER",
    "HISTORICAL_RL_MAGIC",
    "HISTORICAL_RL_MAGIC_INVERSE",
    "HISTORICAL_RL_SLOT_COUNT",
    "HISTORICAL_ROLLING_DIDS",
    "HISTORICAL_ROLLING_ENDPOINTS",
    "HISTORICAL_ROTATIONAL_IDLE_ENDPOINTS",
    "HISTORICAL_ROTATIONAL_IDLE_STOCK_HOOKS",
    "HISTORICAL_SCHEMA_FORMATS",
    "LEGACY_JK08A_MAP_UNITS_SHA256",
    "LEGACY_PRE_EEPROM_STARTUP_WRAPPER_SHA256",
    "LIVE_TUNING_LOWER_LAYER_HOOK_KEYS",
    "LIVE_TUNING_STANDALONE_CAN_LOWER_LAYER_HOOK_KEYS",
    "PRE_FEEDBACK_ROLLING_HOOK_VALUES",
    "PRE_ISC_FREEZE_STOCK_HOOKS",
    "SCHEMA_2_SPEED_CONTROLLER_SHA256",
    "SPARK_CUT_ROLLING_DIDS",
    "SPARK_CUT_ROLLING_HOOK_VALUES",
    "SPEED_HOLD_FRAME_AGE_LIMIT_MAX",
    "SPEED_HOLD_HEAD_FIELDS",
    "SPEED_HOLD_HEAD_FORMAT",
    "SPEED_HOLD_MODE_NAMES",
    "SPEED_HOLD_SCHEMA_FORMATS",
    "SPEED_HOLD_SLOT_COUNT",
    "SPEED_HOLD_SLOT_FIELDS",
    "SPEED_HOLD_SLOT_FORMAT",
    "SPEED_HOLD_TRIM_MAX",
    "SPEED_HOLD_U_ONE",
    "TELEMETRY_LOWER_ROLLING_STATES",
    "Classification",
    "EndpointAddresses",
    "EndpointDid",
    "EndpointError",
    "EndpointHook",
    "EndpointUnit",
    "RollingEndpointSignature",
    "_current_write_offsets",
    "_layout_stock_bytes",
    "classify_runtime",
    "configuration_record",
    "historical_configuration_fields",
    "historical_configuration_is_valid",
    "historical_endpoint",
    "historical_endpoints",
    "historical_write_offsets",
    "read_integer",
    "require_coherent_live_tuning_endpoint",
    "require_coherent_rolling_endpoint",
    "require_coherent_rotational_idle_endpoint",
    "require_coherent_telemetry_endpoint",
    "require_complete_map_endpoint",
    "require_valid_signature",
    "sha256",
    "strip_live_tuning_endpoint",
    "strip_rotational_idle_endpoint",
    "strip_telemetry_endpoint",
]


def _validate_layer_stack(target: RuntimeTarget, state: Classification, context: str) -> None:
    if state.telemetry != "absent" and state.rolling not in TELEMETRY_LOWER_ROLLING_STATES:
        raise EndpointError(
            f"{context}: CAN telemetry is not layered over the current lower runtime endpoint"
        )
    if state.rotational_idle != "absent" and (
        state.telemetry != "current" or state.rolling not in TELEMETRY_LOWER_ROLLING_STATES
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
        target.rolling_layout,
        rom=target.rom,
    )
    lower_source = strip_telemetry_endpoint(
        below_ri, target.telemetry_layout, telemetry_state, target.checksum_layout
    )
    rolling_state = require_complete_map_endpoint(
        lower_source,
        target.map_layout,
        target.rolling_layout,
        target.map_payloads,
        target.rolling_payloads,
        context,
        target.rom,
    )
    if target.rolling_layout is not None:
        _require_stock_outside_history(lower_source, target, rolling_state, context)
    state = Classification(
        telemetry=telemetry_state,
        rolling=rolling_state,
        rotational_idle=ri_state,
        live_tuning=lt_state,
    )
    _validate_layer_stack(target, state, context)
    if target.rolling_layout is None:
        # The map endpoint is the complete lower runtime of a target
        # without a Rolling Launch layer.
        return Classification(
            telemetry=telemetry_state,
            rolling="absent",
            rotational_idle=ri_state,
            live_tuning=lt_state,
        )
    return state
