"""Endpoint signature catalog, dataclasses, and constants for runtime classification."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from patches._runtime_endpoints_legacy import (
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
)

if TYPE_CHECKING:
    from patches.map_switching import map_switching_layout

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
    "ByteOrder",
    "Classification",
    "EndpointError",
    "read_integer",
    "sha256",
]

ByteOrder = Literal["little", "big"]


class EndpointError(ValueError):
    """Raised when an image holds a partial or unknown runtime state."""


def _byte_order(value: str) -> ByteOrder:
    if value == "big":
        return "big"
    if value == "little":
        return "little"
    raise EndpointError(f"unsupported byte_order {value!r}")


def sha256(data: bytes | bytearray | memoryview) -> str:
    return hashlib.sha256(bytes(data)).hexdigest()


def read_integer(
    data: bytes | bytearray | memoryview,
    address: int,
    width: int,
    byte_order: str = "big",
) -> int:
    return int.from_bytes(data[address : address + width], _byte_order(byte_order))


def _erased(
    source: bytes | bytearray | memoryview,
    span: map_switching_layout.AddressRange,
) -> bool:
    return source[span.start : span.end] == bytes([0xFF]) * span.size


def _expected_pointer_table(
    layout: map_switching_layout.Layout,
    family: map_switching_layout.Family,
) -> bytes:
    order = _byte_order(layout.byte_order)
    return b"".join(address.to_bytes(4, order) for address in family.all_slot_addresses)


@dataclass(frozen=True)
class Classification:
    """The runtime layers of an image: each state is 'absent', 'current', or
    a registered legacy Rotational Idle endpoint key."""

    telemetry: str
    rolling: str
    rotational_idle: str = "absent"
    live_tuning: str = "absent"
