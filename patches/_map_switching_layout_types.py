"""Dataclasses and constants for the map-switching storage layout model."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeVar

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

_T = TypeVar("_T")

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = Path(__file__).with_name("map-switching-layout.toml")
STORAGE_BYTES = {"uint8": 1, "uint16": 2, "uint32": 4}
COMPATIBLE_IDENTITY_START = 0x008204
COMPATIBLE_IDENTITY_END = 0x00821A
COMPATIBLE_CALIBRATION_START = 0x008200
COMPATIBLE_CALIBRATION_END = 0x020000
COMPATIBLE_PROTECTED_RANGES = (
    (0x000000, COMPATIBLE_CALIBRATION_START),
    (COMPATIBLE_CALIBRATION_END, 0x100000),
)
FUSED_IGNITION_VARIANTS = frozenset({"sh7059-1me3b", "sh7059-1ek7a"})
VQ37_VARIANTS = FUSED_IGNITION_VARIANTS | {"sh7059-1nd", "sh7058-jk78"}
# The SH7059 ignition coordinators read four 8x8 state-code surfaces through
# a lookup of their own; JK78C has no state-code dispatch.
IGNITION_STATE_VARIANTS = FUSED_IGNITION_VARIANTS | {"sh7059-1nd"}
IGNITION_STATE_FAMILY_KEYS = (
    "ignition_surface_state_3",
    "ignition_surface_state_4",
    "ignition_surface_state_5",
    "ignition_surface_state_6_7",
)


def compatible_protected_ranges(rom_size: int) -> tuple[tuple[int, int], tuple[int, int]]:
    """Return immutable ranges for one complete supported ROM image."""
    if rom_size < COMPATIBLE_CALIBRATION_END:
        raise ValueError("compatible ROM is smaller than the calibration window")
    return (
        (0x000000, COMPATIBLE_CALIBRATION_START),
        (COMPATIBLE_CALIBRATION_END, rom_size),
    )


@dataclass(frozen=True, order=True)
class AddressRange:
    start: int
    end: int
    key: str = ""

    def __post_init__(self) -> None:
        if self.start < 0 or self.end <= self.start:
            raise ValueError(
                f"{self.key or 'range'}: invalid half-open range [{self.start:#x}, {self.end:#x})"
            )

    @property
    def size(self) -> int:
        return self.end - self.start

    def contains(self, other: AddressRange) -> bool:
        return self.start <= other.start and other.end <= self.end

    def overlaps(self, other: AddressRange) -> bool:
        return self.start < other.end and other.start < self.end


@dataclass(frozen=True)
class CodeRegion:
    key: str
    span: AddressRange
    entry: int


@dataclass(frozen=True)
class AssemblyUnit:
    key: str
    source: str
    span: AddressRange
    fill: int
    language: str
    expected_sha256: str
    instruction_count: int
    data_bytes: int
    code_regions: tuple[str, ...]


@dataclass(frozen=True)
class Hook:
    key: str
    address: int
    width: int
    stock: int
    replacement: int
    purpose: str


@dataclass(frozen=True)
class Anchor:
    key: str
    address: int
    width: int
    value: int
    purpose: str


@dataclass(frozen=True)
class Family:
    key: str
    group: str
    name: str
    canonical_address: int
    width: int
    height: int
    storage_type: str
    access_kind: str
    adapter: str | None
    copy_alignment: int
    copies: tuple[int, ...]
    pointer_table: int
    stock_container_start: int
    stock_container_size: int
    selected_offset: int
    shadow_start: int | None
    runtime_shadow_address: int | None

    @property
    def element_size(self) -> int:
        return STORAGE_BYTES[self.storage_type]

    @property
    def byte_length(self) -> int:
        return self.width * self.height * self.element_size

    @property
    def all_slot_addresses(self) -> tuple[int, ...]:
        return (self.canonical_address, *self.copies)

    def slot_address(self, active_index: int) -> int:
        if not 0 <= active_index < len(self.all_slot_addresses):
            active_index = 0
        return self.all_slot_addresses[active_index]


@dataclass(frozen=True)
class RamLayout:
    reservation: AddressRange
    selector: AddressRange
    fuel_cut_shadow: AddressRange
    throttle_shadow: AddressRange
    throttle_selected_offset: int
    stock_throttle_runtime: int
    extension: AddressRange | None = None

    @property
    def active_spans(self) -> tuple[AddressRange, ...]:
        if self.extension is None:
            return (self.reservation,)
        return (self.reservation, self.extension)


@dataclass(frozen=True)
class CruiseFreeLayout:
    config: AddressRange
    default_configuration: bytes
    ram: AddressRange
    rpm_fine_address: int
    rpm_coarse_address: int
    brake_address: int
    brake_mask: int
    app1_address: int
    app2_address: int
    port_state_address: int
    port_ready_mask: int
    hcan1_state_address: int
    hcan1_init_mask: int
    rx_state_address: int
    rx_new_frame_mask: int
    rx_raw_speed_address: int
    mil_byte_address: int
    mil_mask: int
    tach_180_payload_address: int
    tach_1f9_payload_address: int
    diagnostic_state_address: int = 0xFFFF2A84


@dataclass(frozen=True)
class EepromPersistenceLayout:
    config: AddressRange
    default_configuration: bytes
    ram: AddressRange
    page_a_address: int
    page_b_address: int
    sci2_base_address: int
    pcdr_address: int
    pcdr_cs_mask: int
    pldr_address: int
    pldr_ig_mask: int
    stock_sci2_acquire: int
    stock_sci2_release: int
    stock_busy_address: int
    port_state_address: int
    shutdown_req_address: int
    shutdown_state_address: int
    reinit_mode_address: int
    vbat_address: int
    vbat_min_raw: int
    ig_on_mask: int = 0x80
    start_mask: int = 0x40
    shutdown_req_mask: int = 0x80
    startup_cold_return_pc: int | None = None
    startup_warm_return_pc: int | None = None
    startup_shared_pointer: bool = True
    startup_can_return_pc: int | None = None
    telemetry_status_address: int = 0xFFFF5E07


@dataclass(frozen=True)
class FeedbackLayout:
    can_channel: int
    mailbox_index: int
    config_record_address: int
    config_record: int
    frame_id: int
    dlc: int
    serializer: int
    dispatch_literal: int
    serializer_payload_base_literal: int
    serializer_payload_base: int
    payload_offset: int
    payload_start: int
    status_byte_index: int
    status_byte_address: int
    status_mask: int
    lamp_on_value: int
    lamp_off_value: int
    phase_counts_address: int
    payload_on_frames: int
    payload_off_frames: int
    default_on_frames: int
    default_off_frames: int
    encoding_evidence: str

    def counts_bytes(self, *, payload: bool = False) -> bytes:
        on_frames = self.payload_on_frames if payload else self.default_on_frames
        off_frames = self.payload_off_frames if payload else self.default_off_frames
        return bytes((on_frames, off_frames))


@dataclass(frozen=True)
class Layout:
    schema_version: int
    rom: str
    source_sha256: str
    slot_count: int
    byte_order: Literal["big", "little"]
    free_rom: AddressRange
    claimed_rom: AddressRange
    ram: RamLayout
    feedback: FeedbackLayout
    code_regions: tuple[CodeRegion, ...]
    assembly_units: tuple[AssemblyUnit, ...]
    anchors: tuple[Anchor, ...]
    hooks: tuple[Hook, ...]
    families: tuple[Family, ...]
    variant: str = "single-cvtc"
    claimed_rom_extensions: tuple[AddressRange, ...] = ()
    free_rom_extensions: tuple[AddressRange, ...] = ()
    cruise_free: CruiseFreeLayout | None = None
    eeprom_persistence: EepromPersistenceLayout | None = None
    source_texts: tuple[tuple[str, str], ...] = ()
    source_literals: tuple[tuple[str, tuple[tuple[str, int], ...]], ...] = ()

    @property
    def claimed_rom_ranges(self) -> tuple[AddressRange, ...]:
        return (self.claimed_rom, *self.claimed_rom_extensions)

    @property
    def free_rom_ranges(self) -> tuple[AddressRange, ...]:
        return (self.free_rom, *self.free_rom_extensions)

    def claimed_contains(self, span: AddressRange) -> bool:
        return any(part.contains(span) for part in self.claimed_rom_ranges)

    @property
    def family_by_key(self) -> dict[str, Family]:
        return {family.key: family for family in self.families}

    @property
    def family_by_address(self) -> dict[int, Family]:
        return {family.canonical_address: family for family in self.families}

    @property
    def code_region_by_key(self) -> dict[str, CodeRegion]:
        return {region.key: region for region in self.code_regions}

    @property
    def pointer_table_size(self) -> int:
        return self.slot_count * 4

    @property
    def assembly_unit_by_key(self) -> dict[str, AssemblyUnit]:
        return {unit.key: unit for unit in self.assembly_units}

    @property
    def anchor_by_key(self) -> dict[str, Anchor]:
        return {anchor.key: anchor for anchor in self.anchors}

    @property
    def assembled_region_keys(self) -> frozenset[str]:
        return frozenset(key for unit in self.assembly_units for key in unit.code_regions)

    @property
    def unassembled_region_keys(self) -> frozenset[str]:
        return frozenset(self.code_region_by_key) - self.assembled_region_keys

    @property
    def assembled_instruction_count(self) -> int:
        return sum(unit.instruction_count for unit in self.assembly_units)

    @property
    def assembled_data_bytes(self) -> int:
        return sum(unit.data_bytes for unit in self.assembly_units)

    @property
    def source_text_by_unit(self) -> dict[str, str]:
        return dict(self.source_texts)

    @property
    def source_literal_by_unit(self) -> dict[str, dict[str, int]]:
        return {key: dict(values) for key, values in self.source_literals}

    def reserved_rom_ranges(self) -> tuple[AddressRange, ...]:
        ranges = [
            AddressRange(region.span.start, region.span.end, region.key)
            for region in self.code_regions
        ]
        for family in self.families:
            ranges.extend(
                AddressRange(
                    address,
                    address + family.byte_length,
                    f"{family.key}.map_{slot}",
                )
                for slot, address in enumerate(family.copies, 2)
            )
            ranges.append(
                AddressRange(
                    family.pointer_table,
                    family.pointer_table + self.pointer_table_size,
                    f"{family.key}.pointer_table",
                )
            )
        if self.cruise_free is not None:
            ranges.append(self.cruise_free.config)
        if self.eeprom_persistence is not None:
            ranges.append(self.eeprom_persistence.config)
        return tuple(ranges)


def _require_keys(table: Mapping[str, Any], keys: Iterable[str], context: str) -> None:
    missing = [key for key in keys if key not in table]
    if missing:
        raise ValueError(f"{context}: missing fields {', '.join(missing)}")


def _unique(items: Iterable[_T], key: Callable[[_T], Any], context: str) -> None:
    seen: set[Any] = set()
    for item in items:
        value = key(item)
        if value in seen:
            raise ValueError(f"{context}: duplicate value {value}")
        seen.add(value)
