"""Endpoint signature catalog, dataclasses, and constants for runtime classification."""

from __future__ import annotations

import hashlib
import sys
from dataclasses import dataclass
from typing import Literal

from patches import runtime_targets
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
from patches.map_switching import map_switching_layout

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
    "HISTORICAL_ROLLING_DIDS",
    "HISTORICAL_ROLLING_ENDPOINTS",
    "HISTORICAL_ROTATIONAL_IDLE_ENDPOINTS",
    "HISTORICAL_ROTATIONAL_IDLE_STOCK_HOOKS",
    "LEGACY_JK08A_MAP_UNITS_SHA256",
    "LEGACY_PRE_EEPROM_STARTUP_WRAPPER_SHA256",
    "LIVE_TUNING_LOWER_LAYER_HOOK_KEYS",
    "LIVE_TUNING_STANDALONE_CAN_LOWER_LAYER_HOOK_KEYS",
    "PRE_FEEDBACK_ROLLING_HOOK_VALUES",
    "PRE_ISC_FREEZE_STOCK_HOOKS",
    "SCHEMA_2_SPEED_CONTROLLER_SHA256",
    "SPARK_CUT_ROLLING_DIDS",
    "SPARK_CUT_ROLLING_HOOK_VALUES",
    "TELEMETRY_LOWER_ROLLING_STATES",
    "ByteOrder",
    "Classification",
    "EndpointAddresses",
    "EndpointDid",
    "EndpointError",
    "EndpointHook",
    "EndpointUnit",
    "RollingEndpointSignature",
    "historical_endpoint",
    "historical_endpoints",
    "historical_write_offsets",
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
class EndpointAddresses:
    """The ROM placement of one generation of historical runtimes: the span
    of each unit, the word of each hook, the pointer slot and RAM target of
    each DID, and the record span of each configuration schema. It is a
    record of the images that the generation built and does not follow the
    current layout."""

    unit_spans: tuple[tuple[str, int, int], ...]
    hook_words: tuple[tuple[str, int, int], ...]
    did_slots: tuple[tuple[int, int, int], ...]
    record_spans: tuple[tuple[int, int, int], ...]
    byte_order: str = "big"


# The placement of every registered exact-family endpoint: the unit spans,
# hook words, DID pointer slots and record spans of the builder through the
# per-map slot runtime.
EXACT_ENDPOINT_ADDRESSES = EndpointAddresses(
    unit_spans=(
        ("wrappers", 0x000D3860, 0x000D38E4),
        ("engine", 0x000D38E4, 0x000D3EA0),
        ("ignition_adapter", 0x000D3EA0, 0x000D3F60),
        ("speed_controller", 0x000D40C0, 0x000D41E0),
        ("feedback_arbiter", 0x000D41E0, 0x000D4280),
        ("fuel_cut_wrapper", 0x000D6000, 0x000D6040),
        ("rpm_ceiling", 0x000D6068, 0x000D60C0),
        ("spark_cut", 0x000D60C0, 0x000D6220),
        ("trim", 0x000D6268, 0x000D6320),
    ),
    hook_words=(
        ("displaced_periodic_task", 0x00021970, 4),
        ("selector_arbitration", 0x000CE8DC, 4),
        ("startup_state_clear", 0x00027D28, 4),
        ("primary_ignition_command", 0x0004E198, 4),
        ("feedback_arbitration", 0x000C3FA4, 4),
        ("fuel_cut_coordinator", 0x000219DC, 4),
        ("spark_handler", 0x000202E4, 4),
    ),
    did_slots=(
        (0x1211, 0x000228E0, 0xFFFF5D40),
        (0x1212, 0x000228E4, 0xFFFF5D42),
        (0x1213, 0x000228E8, 0xFFFF5D44),
        (0x1216, 0x000228F4, 0xFFFF5D46),
        (0x1217, 0x000228F8, 0xFFFF5D48),
        (0x1224, 0x0002292C, 0xFFFF5D4A),
        (0x1227, 0x00022938, 0xFFFF5D4C),
        (0x1228, 0x0002293C, 0xFFFF5D4E),
        (0x1229, 0x00022940, 0xFFFF5D50),
        (0x121D, 0x00022910, 0xFFFF5D52),
        (0x121E, 0x00022914, 0xFFFF5D54),
        (0x121F, 0x00022918, 0xFFFF5D56),
        (0x1231, 0x00022960, 0xFFFF5D58),
        (0x1232, 0x00022964, 0xFFFF5D5C),
    ),
    record_spans=(
        (1, 0x000D3F60, 32),
        (2, 0x000D3F60, 32),
        (3, 0x000D3F60, 32),
        (4, 0x000D6040, 40),
        (5, 0x000D6220, 72),
    ),
)


@dataclass(frozen=True)
class EndpointUnit:
    key: str
    start: int
    end: int
    sha256: str


@dataclass(frozen=True)
class EndpointHook:
    key: str
    address: int
    width: int
    value: int


@dataclass(frozen=True)
class EndpointDid:
    did: int
    pointer_address: int
    target: int


@dataclass(frozen=True)
class RollingEndpointSignature:
    """One historical Rolling Launch endpoint: the digest of each unit, the
    value of each hook, the published DIDs and the record schema, placed by
    the endpoint's own addresses."""

    key: str
    roms: tuple[str, ...]
    configuration_schema_version: int
    unit_sha256: tuple[tuple[str, str], ...]
    hook_values: tuple[tuple[str, int], ...]
    carries_current_telemetry: bool = False
    # The Rolling Launch DIDs that the endpoint publishes; None names the
    # nine DIDs of every endpoint before the RPM ceiling.
    published_dids: frozenset[int] | None = None
    addresses: EndpointAddresses = EXACT_ENDPOINT_ADDRESSES

    @property
    def units(self) -> tuple[EndpointUnit, ...]:
        spans = {key: (start, end) for key, start, end in self.addresses.unit_spans}
        return tuple(EndpointUnit(key, *spans[key], digest) for key, digest in self.unit_sha256)

    @property
    def hooks(self) -> tuple[EndpointHook, ...]:
        words = {key: (address, width) for key, address, width in self.addresses.hook_words}
        return tuple(EndpointHook(key, *words[key], value) for key, value in self.hook_values)

    @property
    def dids(self) -> tuple[EndpointDid, ...]:
        published = HISTORICAL_ROLLING_DIDS if self.published_dids is None else self.published_dids
        return tuple(
            EndpointDid(did, pointer, target)
            for did, pointer, target in self.addresses.did_slots
            if did in published
        )

    @property
    def record(self) -> map_switching_layout.AddressRange:
        """Return the span of the endpoint's configuration record."""
        for schema, start, size in self.addresses.record_spans:
            if schema == self.configuration_schema_version:
                return map_switching_layout.AddressRange(
                    start, start + size, f"{self.key}.configuration"
                )
        raise EndpointError(
            f"internal historical Rolling Launch endpoint {self.key!r} has no record span"
        )

    def write_ranges(self) -> tuple[map_switching_layout.AddressRange, ...]:
        """Return every span that the endpoint writes or keeps erased."""
        ranges = [
            map_switching_layout.AddressRange(unit.start, unit.end, f"unit.{unit.key}")
            for unit in self.units
        ]
        ranges += [
            map_switching_layout.AddressRange(
                hook.address, hook.address + hook.width, f"hook.{hook.key}"
            )
            for hook in self.hooks
        ]
        ranges += [
            map_switching_layout.AddressRange(
                item.pointer_address, item.pointer_address + 4, f"did.{item.did:04x}"
            )
            for item in self.dids
        ]
        ranges.append(self.record)
        return tuple(sorted(ranges, key=lambda item: (item.start, item.end)))

    def write_offsets(self) -> frozenset[int]:
        return frozenset(
            offset for item in self.write_ranges() for offset in range(item.start, item.end)
        )


PRE_FEEDBACK_ROLLING_HOOK_VALUES = (
    ("displaced_periodic_task", 0x000D3860),
    ("selector_arbitration", 0x000D3880),
    ("startup_state_clear", 0x000D38A0),
    ("primary_ignition_command", 0x000D3EA0),
    ("feedback_arbitration", 0x000D35E0),
    ("fuel_cut_coordinator", 0x0004ED88),
    ("spark_handler", 0x0002AB24),
)
# The hooks of the endpoints that hold RPM through the fuel-cut shadow: the
# arbiter dashboard hook is installed and the fuel-cut coordinator is stock.
FUEL_SHADOW_ROLLING_HOOK_VALUES = (
    ("displaced_periodic_task", 0x000D3860),
    ("selector_arbitration", 0x000D3880),
    ("startup_state_clear", 0x000D38A0),
    ("primary_ignition_command", 0x000D3EA0),
    ("feedback_arbitration", 0x000D41E0),
    ("fuel_cut_coordinator", 0x0004ED88),
    ("spark_handler", 0x0002AB24),
)
# The hooks of the endpoints that hold through the fuel-cut coordinator
# wrapper, which the current runtime keeps. Every historical endpoint leaves
# the GR11A spark vector at the stock handler.
FUEL_CUT_WRAPPER_ROLLING_HOOK_VALUES = (
    ("displaced_periodic_task", 0x000D3860),
    ("selector_arbitration", 0x000D3880),
    ("startup_state_clear", 0x000D38A0),
    ("primary_ignition_command", 0x000D3EA0),
    ("feedback_arbitration", 0x000D41E0),
    ("fuel_cut_coordinator", 0x000D6000),
    ("spark_handler", 0x0002AB24),
)
ERASED_FEEDBACK_ARBITER_SHA256 = "0052516839b94ee314a4e3b398c8036de3790d672194987a394ee60323848539"
ERASED_FUEL_CUT_WRAPPER_SHA256 = "8667e718294e9e0df1d30600ba3eeb201f764aad2dad72748643e4a285e1d1f7"
# Every historical endpoint leaves the RPM-ceiling span 0xD6068..0xD60C0
# erased: 88 bytes of 0xFF.
ERASED_RPM_CEILING_SHA256 = "fc351643198ac4ec4e78649c99ad06b4cd45b554005990cdc70e520b49dd9bf0"
# Every historical endpoint leaves the spark-cut span 0xD60C0..0xD6220
# erased: 352 bytes of 0xFF.
ERASED_SPARK_CUT_SHA256 = "a8aa961e3bbac0826d6d3fabce5dee4889e5c218e4b1216908e66bc53264d89a"
# Every historical endpoint leaves the trim span 0xD6268..0xD6320 erased:
# 184 bytes of 0xFF.
ERASED_TRIM_SHA256 = "ba151f705f188cd9fcab95d6d24c0da135a4f334778b139684f38b8b4fbe728f"
# The hooks of the schema 4 endpoint, which installs every current hook.
SPARK_CUT_ROLLING_HOOK_VALUES = (
    ("displaced_periodic_task", 0x000D3860),
    ("selector_arbitration", 0x000D3880),
    ("startup_state_clear", 0x000D38A0),
    ("primary_ignition_command", 0x000D3EA0),
    ("feedback_arbitration", 0x000D41E0),
    ("fuel_cut_coordinator", 0x000D6000),
    ("spark_handler", 0x000D60C0),
)
# The speed-controller span 0xD40C0..0xD41E0 joins the former ignition
# controller span 0xD40C0..0xD4140 and the former threshold-helper span
# 0xD4140..0xD41E0, so each historical digest covers both former units.
# Erased controller and helper: 288 bytes of 0xFF.
ERASED_SPEED_CONTROLLER_SHA256 = "c49fd3b652e068233b78f7300696e2201ddf3932072b8b303de297e7d0354827"
# The schema-2 band controller with an erased helper.
SCHEMA_2_SPEED_CONTROLLER_SHA256 = (
    "60ddce862b8f857b382d55ccb64a492d48321a81cf4de834af78b60c591106d9"
)
# The guarded schema-3 controller with the threshold helper.
GUARDED_SPEED_CONTROLLER_SHA256 = "c66f18ba5f3f26bece4ba2ce3973292e1b613c26e1ba465abb301dd0c14203f8"
# The bounded schema-3 controller with the threshold helper.
BOUNDED_SPEED_CONTROLLER_SHA256 = "0b0cede4221a03624990ba79d9df1ca827b947f29da705f14c3b702158a5a9b3"
# Every endpoint before the RPM ceiling publishes these nine DIDs and leaves
# the later Rolling Launch DID slots stock.
HISTORICAL_ROLLING_DIDS = frozenset(
    {0x1211, 0x1212, 0x1213, 0x1216, 0x1217, 0x1224, 0x1227, 0x1228, 0x1229}
)
# The fourteen DIDs of the spark-cut endpoints.
SPARK_CUT_ROLLING_DIDS = frozenset(
    {
        0x1211,
        0x1212,
        0x1213,
        0x1216,
        0x1217,
        0x1224,
        0x1227,
        0x1228,
        0x1229,
        0x121D,
        0x121E,
        0x121F,
        0x1231,
        0x1232,
    }
)
# Mode names of configuration schemas 1 to 3.
HISTORICAL_MODE_NAMES = ("observe", "rpm_hold", "rpm_hold_retard")
# Wrapper and engine bytes of every endpoint that holds RPM through the
# fuel-cut shadow and clears a 20-byte state.
FUEL_SHADOW_WRAPPERS_SHA256 = "7e650ae06bbfdd33f9da9b99488de8202de64160440bced19719a07c74881e45"


# Exact code fingerprints of registered historical Rolling Launch endpoints.
# Each signature names the ROMs whose layout it describes. Configuration bytes
# remain calibration-specific and are validated against the record contract.
HISTORICAL_ROLLING_ENDPOINTS = (
    RollingEndpointSignature(
        key="schema-1-bandless",
        roms=runtime_targets.EXACT_ROMS,
        configuration_schema_version=1,
        unit_sha256=(
            ("wrappers", FUEL_SHADOW_WRAPPERS_SHA256),
            (
                "engine",
                "599c859dffe2f2b88eefa0c2add63ceecf3232a08625b1acc2481bd9c4658673",
            ),
            (
                "ignition_adapter",
                "542aab5999c39903c6614daa4b44ca41a77fe37273ee57dc2c4390e53844311d",
            ),
            ("speed_controller", ERASED_SPEED_CONTROLLER_SHA256),
            ("feedback_arbiter", ERASED_FEEDBACK_ARBITER_SHA256),
            ("fuel_cut_wrapper", ERASED_FUEL_CUT_WRAPPER_SHA256),
            ("rpm_ceiling", ERASED_RPM_CEILING_SHA256),
            ("spark_cut", ERASED_SPARK_CUT_SHA256),
            ("trim", ERASED_TRIM_SHA256),
        ),
        hook_values=PRE_FEEDBACK_ROLLING_HOOK_VALUES,
    ),
    RollingEndpointSignature(
        key="schema-2-speed-required",
        roms=runtime_targets.EXACT_ROMS,
        configuration_schema_version=2,
        unit_sha256=(
            ("wrappers", FUEL_SHADOW_WRAPPERS_SHA256),
            (
                "engine",
                "6fbe61494983b09c45565b02409f1d768c1633cbe3c088d6e378d10c0ed9d3c6",
            ),
            (
                "ignition_adapter",
                "82452974b158d34cc8d7c69b990f327428ff01f92e047c6a15cb2f9251e90952",
            ),
            ("speed_controller", SCHEMA_2_SPEED_CONTROLLER_SHA256),
            ("feedback_arbiter", ERASED_FEEDBACK_ARBITER_SHA256),
            ("fuel_cut_wrapper", ERASED_FUEL_CUT_WRAPPER_SHA256),
            ("rpm_ceiling", ERASED_RPM_CEILING_SHA256),
            ("spark_cut", ERASED_SPARK_CUT_SHA256),
            ("trim", ERASED_TRIM_SHA256),
        ),
        hook_values=PRE_FEEDBACK_ROLLING_HOOK_VALUES,
    ),
    RollingEndpointSignature(
        key="schema-2-zero-speed",
        roms=runtime_targets.EXACT_ROMS,
        configuration_schema_version=2,
        unit_sha256=(
            ("wrappers", FUEL_SHADOW_WRAPPERS_SHA256),
            (
                "engine",
                "e7e940b866526ea9feeab044f072fdee1ce157de600dd61482fbbe2905203661",
            ),
            (
                "ignition_adapter",
                "82452974b158d34cc8d7c69b990f327428ff01f92e047c6a15cb2f9251e90952",
            ),
            ("speed_controller", SCHEMA_2_SPEED_CONTROLLER_SHA256),
            ("feedback_arbiter", ERASED_FEEDBACK_ARBITER_SHA256),
            ("fuel_cut_wrapper", ERASED_FUEL_CUT_WRAPPER_SHA256),
            ("rpm_ceiling", ERASED_RPM_CEILING_SHA256),
            ("spark_cut", ERASED_SPARK_CUT_SHA256),
            ("trim", ERASED_TRIM_SHA256),
        ),
        hook_values=PRE_FEEDBACK_ROLLING_HOOK_VALUES,
    ),
    RollingEndpointSignature(
        key="schema-3-pre-feedback-indicators",
        roms=runtime_targets.EXACT_ROMS,
        configuration_schema_version=3,
        unit_sha256=(
            ("wrappers", FUEL_SHADOW_WRAPPERS_SHA256),
            (
                "engine",
                "6420e4f75b36a1ac86691f2d16952c235862db62b57d297a51b8efc0f3379729",
            ),
            (
                "ignition_adapter",
                "ed76618204bb4f3838f806e090d45882409ad1fb0aa9462ae91d531806d9ca7b",
            ),
            ("speed_controller", GUARDED_SPEED_CONTROLLER_SHA256),
            ("feedback_arbiter", ERASED_FEEDBACK_ARBITER_SHA256),
            ("fuel_cut_wrapper", ERASED_FUEL_CUT_WRAPPER_SHA256),
            ("rpm_ceiling", ERASED_RPM_CEILING_SHA256),
            ("spark_cut", ERASED_SPARK_CUT_SHA256),
            ("trim", ERASED_TRIM_SHA256),
        ),
        hook_values=PRE_FEEDBACK_ROLLING_HOOK_VALUES,
    ),
    # The arbiter of this endpoint emits ASCD state 6 for a failed held attempt
    # and state 7 for ACTIVE. It pairs that arbiter with the guarded ignition
    # controller and the schema-3 hooks. The CAN telemetry layer is compatible
    # with this complete registered lower endpoint.
    RollingEndpointSignature(
        key="schema-3-state-6-7-indicators",
        roms=runtime_targets.EXACT_ROMS,
        configuration_schema_version=3,
        unit_sha256=(
            ("wrappers", FUEL_SHADOW_WRAPPERS_SHA256),
            (
                "engine",
                "6420e4f75b36a1ac86691f2d16952c235862db62b57d297a51b8efc0f3379729",
            ),
            (
                "ignition_adapter",
                "ed76618204bb4f3838f806e090d45882409ad1fb0aa9462ae91d531806d9ca7b",
            ),
            ("speed_controller", GUARDED_SPEED_CONTROLLER_SHA256),
            (
                "feedback_arbiter",
                "0ec18b26a0ef6556bcb5f6056a2a9b988f8c895f65ec6b2b3665352ce73fb4dc",
            ),
            ("fuel_cut_wrapper", ERASED_FUEL_CUT_WRAPPER_SHA256),
            ("rpm_ceiling", ERASED_RPM_CEILING_SHA256),
            ("spark_cut", ERASED_SPARK_CUT_SHA256),
            ("trim", ERASED_TRIM_SHA256),
        ),
        hook_values=FUEL_SHADOW_ROLLING_HOOK_VALUES,
        carries_current_telemetry=True,
    ),
    RollingEndpointSignature(
        key="schema-3-guarded-controller",
        roms=runtime_targets.EXACT_ROMS,
        configuration_schema_version=3,
        unit_sha256=(
            ("wrappers", FUEL_SHADOW_WRAPPERS_SHA256),
            ("engine", "6420e4f75b36a1ac86691f2d16952c235862db62b57d297a51b8efc0f3379729"),
            (
                "ignition_adapter",
                "ed76618204bb4f3838f806e090d45882409ad1fb0aa9462ae91d531806d9ca7b",
            ),
            ("speed_controller", GUARDED_SPEED_CONTROLLER_SHA256),
            (
                "feedback_arbiter",
                "1e1a884eee649ec5cfea48af0c2129c8290628401d11118253c5265e965b0da6",
            ),
            ("fuel_cut_wrapper", ERASED_FUEL_CUT_WRAPPER_SHA256),
            ("rpm_ceiling", ERASED_RPM_CEILING_SHA256),
            ("spark_cut", ERASED_SPARK_CUT_SHA256),
            ("trim", ERASED_TRIM_SHA256),
        ),
        hook_values=FUEL_SHADOW_ROLLING_HOOK_VALUES,
        carries_current_telemetry=True,
    ),
    # The last endpoint that holds RPM through the fuel-cut shadow, before the
    # fuel-cut coordinator wrapper and the 24-byte state.
    RollingEndpointSignature(
        key="schema-3-fuel-shadow-hold",
        roms=runtime_targets.EXACT_ROMS,
        configuration_schema_version=3,
        unit_sha256=(
            ("wrappers", FUEL_SHADOW_WRAPPERS_SHA256),
            ("engine", "6420e4f75b36a1ac86691f2d16952c235862db62b57d297a51b8efc0f3379729"),
            (
                "ignition_adapter",
                "ed76618204bb4f3838f806e090d45882409ad1fb0aa9462ae91d531806d9ca7b",
            ),
            ("speed_controller", BOUNDED_SPEED_CONTROLLER_SHA256),
            (
                "feedback_arbiter",
                "1e1a884eee649ec5cfea48af0c2129c8290628401d11118253c5265e965b0da6",
            ),
            ("fuel_cut_wrapper", ERASED_FUEL_CUT_WRAPPER_SHA256),
            ("rpm_ceiling", ERASED_RPM_CEILING_SHA256),
            ("spark_cut", ERASED_SPARK_CUT_SHA256),
            ("trim", ERASED_TRIM_SHA256),
        ),
        hook_values=FUEL_SHADOW_ROLLING_HOOK_VALUES,
        carries_current_telemetry=True,
    ),
    # The last RPM-hold endpoint: the fuel-cut coordinator wrapper ORs the
    # request into the final cylinder mask, and the state has 24 bytes.
    RollingEndpointSignature(
        key="schema-3-fuel-cut-wrapper",
        roms=runtime_targets.EXACT_ROMS,
        configuration_schema_version=3,
        unit_sha256=(
            ("wrappers", "348049909aac6c5370fc7c91558cc1319e3b9edd4840927e82833aaeaa594155"),
            ("engine", "c5cf1751362ee50a8e3962ee0d70041a776659e17b8c2bc1c230d1bc1c922db6"),
            (
                "ignition_adapter",
                "ed76618204bb4f3838f806e090d45882409ad1fb0aa9462ae91d531806d9ca7b",
            ),
            ("speed_controller", BOUNDED_SPEED_CONTROLLER_SHA256),
            (
                "feedback_arbiter",
                "1e1a884eee649ec5cfea48af0c2129c8290628401d11118253c5265e965b0da6",
            ),
            (
                "fuel_cut_wrapper",
                "7f0911a9b534511fbf5dfc3957cfba5fb5cab04a5daaa8fa0832deffb7e86abd",
            ),
            ("rpm_ceiling", ERASED_RPM_CEILING_SHA256),
            ("spark_cut", ERASED_SPARK_CUT_SHA256),
            ("trim", ERASED_TRIM_SHA256),
        ),
        hook_values=FUEL_CUT_WRAPPER_ROLLING_HOOK_VALUES,
        carries_current_telemetry=True,
    ),
    # The speed hold with the spark-cut actuator and one integral gain: the
    # 40-byte schema 4 record at 0xD6040 and the hooks and DIDs of the spark cut.
    RollingEndpointSignature(
        key="schema-4-uniform-gain",
        roms=runtime_targets.EXACT_ROMS,
        configuration_schema_version=4,
        unit_sha256=(
            ("wrappers", "11232a674dcb39fcbe03354e2e6e3ae91e23bed27706c6b48db6e52ce95b3cf8"),
            ("engine", "7108080044c54a4eded9313657ce39af4729f5924beb3baa2380322274dd5e76"),
            (
                "ignition_adapter",
                "66b1f07d71af484080746829ccb0f8a2a3b6513b6e4f1a87b1dc38c3c3d44c8a",
            ),
            (
                "speed_controller",
                "52d1a9ef8a671b731ff5c8fa3c86ae42a9ccf2d898e9a8d286e567dfb9793ef8",
            ),
            (
                "feedback_arbiter",
                "1e1a884eee649ec5cfea48af0c2129c8290628401d11118253c5265e965b0da6",
            ),
            (
                "fuel_cut_wrapper",
                "7f0911a9b534511fbf5dfc3957cfba5fb5cab04a5daaa8fa0832deffb7e86abd",
            ),
            ("rpm_ceiling", "5de36173709c7fd3880724eb9f13474f1b515ba725869205a7f48eeeb4c2c2dd"),
            ("spark_cut", "94127a113032ff40012973e8ddd3bb368bf36029ba806460b328848c2ef19743"),
            ("trim", ERASED_TRIM_SHA256),
        ),
        hook_values=SPARK_CUT_ROLLING_HOOK_VALUES,
        carries_current_telemetry=True,
        published_dids=SPARK_CUT_ROLLING_DIDS,
    ),
    # The speed hold with per-map slots and the fixed retard trim: the 72-byte
    # schema 5 record at 0xD6220, the fuel-cut wrapper and the RPM ceiling, as
    # flashed on JK08A.
    RollingEndpointSignature(
        key="schema-5-fixed-trim",
        roms=("JK08A",),
        configuration_schema_version=5,
        unit_sha256=(
            ("wrappers", "11232a674dcb39fcbe03354e2e6e3ae91e23bed27706c6b48db6e52ce95b3cf8"),
            ("engine", "3c5a576220a3ca2695ee0d4655044f2e5373a56cf01a5539e121242e666df399"),
            (
                "ignition_adapter",
                "da55e2ccb8801d14dba33e4d7ea17e2a13eb1b2f4fe229ef62caffbe2770d1f6",
            ),
            (
                "speed_controller",
                "7e08454cb05803d5c18ee4d69a501bc43bde0ae8b60164a97cdfd4d83cacecb5",
            ),
            (
                "feedback_arbiter",
                "1e1a884eee649ec5cfea48af0c2129c8290628401d11118253c5265e965b0da6",
            ),
            (
                "fuel_cut_wrapper",
                "7f0911a9b534511fbf5dfc3957cfba5fb5cab04a5daaa8fa0832deffb7e86abd",
            ),
            ("rpm_ceiling", "5de36173709c7fd3880724eb9f13474f1b515ba725869205a7f48eeeb4c2c2dd"),
            ("spark_cut", "30e69c6ac042bc21354fbf0f83a6ce7231bb58aab75fd5d654076e7f44ad181e"),
            ("trim", "e01b86a6a7aea6d8f359e1c92caf342466faf821b714998de49659c33e3d823d"),
        ),
        hook_values=SPARK_CUT_ROLLING_HOOK_VALUES,
        carries_current_telemetry=True,
        published_dids=SPARK_CUT_ROLLING_DIDS,
    ),
)
TELEMETRY_LOWER_ROLLING_STATES = frozenset(
    {"current"}
    | {
        endpoint.key
        for endpoint in HISTORICAL_ROLLING_ENDPOINTS
        if endpoint.carries_current_telemetry
    }
)


@dataclass(frozen=True)
class Classification:
    """The runtime layers of an image: each state is "absent", "current", or
    the key of a registered historical Rolling Launch endpoint."""

    telemetry: str
    rolling: str
    rotational_idle: str = "absent"
    live_tuning: str = "absent"


def _active_rolling_endpoints() -> tuple[RollingEndpointSignature, ...]:
    facade = sys.modules.get("patches.runtime_endpoints")
    if facade is not None:
        endpoints = getattr(facade, "HISTORICAL_ROLLING_ENDPOINTS", None)
        if isinstance(endpoints, tuple):
            return tuple(item for item in endpoints if isinstance(item, RollingEndpointSignature))
    return HISTORICAL_ROLLING_ENDPOINTS


def historical_endpoint(key: str) -> RollingEndpointSignature:
    """Return the registered historical Rolling Launch endpoint of a key."""
    for endpoint in _active_rolling_endpoints():
        if endpoint.key == key:
            return endpoint
    raise EndpointError(f"unknown historical Rolling Launch endpoint {key!r}")


def historical_endpoints(rom: str) -> tuple[RollingEndpointSignature, ...]:
    """Return the registered historical Rolling Launch endpoints of a ROM."""
    return tuple(endpoint for endpoint in _active_rolling_endpoints() if rom in endpoint.roms)


def _historical_rolling_offsets(rom: str) -> frozenset[int]:
    """Return every offset that a registered historical Rolling Launch
    endpoint of the ROM writes or keeps erased."""
    offsets: set[int] = set()
    for endpoint in historical_endpoints(rom):
        offsets |= endpoint.write_offsets()
    return frozenset(offsets)


def historical_write_offsets(rom: str) -> frozenset[int]:
    """Return every offset that a registered historical Rolling Launch
    endpoint of the ROM writes or keeps erased."""
    return _historical_rolling_offsets(rom)
