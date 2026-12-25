"""Validated ROM, RAM, hook, and reserve model for CAN Telemetry v3 targets."""

from __future__ import annotations

import hashlib
import sys
import tomllib
from dataclasses import dataclass
from functools import cache
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeVar

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches.can_telemetry import can_telemetry, can_telemetry_profile  # noqa: E402
from patches.core import layout as common  # noqa: E402
from patches.core import romviz_export as rv  # noqa: E402

DEFAULT_MANIFEST = Path(__file__).with_name("can-telemetry-layout.toml")
_T = TypeVar("_T")

_REQUIRED_HOOKS = {
    "coherent_snapshot_call",
    "knock_interval_latch",
    "knock_margin_latch",
    "startup_state_clear",
    "hcan1_sle1_vector",
    "hcan1_primary_init",
    "hcan1_recovery_init",
}
_CANONICAL_HOOKS = {
    "coherent_snapshot_call": (0x28090, 0x20DFE, 0xD4280),
    "knock_interval_latch": (0x21A70, 0x493E8, 0xD42B0),
    "knock_margin_latch": (0x4A9C0, 0x4A238, 0xD4600),
    "startup_state_clear": (0x27D28, 0xD38A0, 0xD42F0),
    "hcan1_sle1_vector": (0x203A0, 0xC7914, 0xD4800),
    "hcan1_primary_init": (0x2D7FC, 0xC338A, 0xD4E10),
    "hcan1_recovery_init": (0xC3B10, 0xC338A, 0xD4E10),
}


@dataclass(frozen=True)
class RamLayout:
    proven_free: common.AddressRange
    lower_runtime_end: int
    reservation: common.AddressRange
    active: common.AddressRange
    future: common.AddressRange
    state: common.AddressRange
    bank_a: common.AddressRange
    bank_b: common.AddressRange
    watch: common.AddressRange


@dataclass(frozen=True)
class Layout:
    schema_version: int
    rom: str
    byte_order: str
    source_sha256: str
    base_composition_sha256: str
    expected_composition_sha256: str
    free_rom: common.AddressRange
    owned_rom: common.AddressRange
    reserved_rom: common.AddressRange
    configuration: common.AddressRange
    mailbox_record_address: int
    mailbox_record_stock: int
    ram: RamLayout
    code_regions: tuple[common.CodeRegion, ...]
    assembly_units: tuple[common.AssemblyUnit, ...]
    hooks: tuple[common.Hook, ...]
    mailbox_index: int = 26
    control_mailbox: int = 31
    control_mailbox_overrides: tuple[tuple[str, int], ...] = ()
    variant: str = "combined-mailbox26"
    source_texts: tuple[tuple[str, str], ...] = ()
    source_literals: tuple[tuple[str, tuple[tuple[str, int], ...]], ...] = ()

    @property
    def code_region_by_key(self) -> dict[str, common.CodeRegion]:
        return {item.key: item for item in self.code_regions}

    @property
    def assembly_unit_by_key(self) -> dict[str, common.AssemblyUnit]:
        return {item.key: item for item in self.assembly_units}

    @property
    def hook_by_key(self) -> dict[str, common.Hook]:
        return {item.key: item for item in self.hooks}

    @property
    def assembled_instruction_count(self) -> int:
        return sum(item.instruction_count for item in self.assembly_units)

    @property
    def assembled_data_bytes(self) -> int:
        return sum(item.data_bytes for item in self.assembly_units)

    @property
    def source_text_by_unit(self) -> dict[str, str]:
        return dict(self.source_texts)

    @property
    def mailbox_address(self) -> int:
        return 0xFFFFD900 + self.mailbox_index * 0x20

    @property
    def mailbox_data_address(self) -> int:
        return self.mailbox_address + 8

    @property
    def mailbox_mask(self) -> int:
        return 1 << (self.mailbox_index & 15)

    @property
    def mailbox_register_offset(self) -> int:
        return 0 if self.mailbox_index >= 16 else 2

    @property
    def txpr_address(self) -> int:
        return 0xFFFFD820 + self.mailbox_register_offset

    @property
    def txack_address(self) -> int:
        return 0xFFFFD830 + self.mailbox_register_offset

    @property
    def aback_address(self) -> int:
        return 0xFFFFD838 + self.mailbox_register_offset

    @property
    def control_mailbox_address(self) -> int:
        return 0xFFFFD900 + self.control_mailbox * 0x20

    @property
    def control_mailbox_mask(self) -> int:
        return 1 << (self.control_mailbox & 15)

    @property
    def control_register_offset(self) -> int:
        return 0 if self.control_mailbox >= 16 else 2

    @property
    def control_rxpr_address(self) -> int:
        return 0xFFFFD840 + self.control_register_offset

    @property
    def control_rfpr_address(self) -> int:
        return 0xFFFFD848 + self.control_register_offset

    @property
    def control_mbimr_address(self) -> int:
        return 0xFFFFD850 + self.control_register_offset

    @property
    def control_umsr_address(self) -> int:
        return 0xFFFFD858 + self.control_register_offset

    @property
    def source_literal_by_unit(self) -> dict[str, dict[str, int]]:
        return {key: dict(values) for key, values in self.source_literals}


def _byte_order(value: str) -> Literal["big", "little"]:
    if value == "big":
        return "big"
    if value == "little":
        return "little"
    raise ValueError(f"unsupported byte order {value!r}")


def _require_keys(table: Mapping[str, object], keys: Iterable[str], context: str) -> None:
    missing = sorted(set(keys) - set(table))
    if missing:
        raise ValueError(f"{context}: missing fields {missing}")


def _sha(value: object, context: str) -> None:
    if not isinstance(value, str) or len(value) != 64:
        raise ValueError(f"{context}: expected 64 hexadecimal digits")
    try:
        bytes.fromhex(value)
    except ValueError as error:
        raise ValueError(f"{context}: digest is not hexadecimal") from error


def _unique(items: Iterable[_T], key: Callable[[_T], object], context: str) -> None:
    values = [key(item) for item in items]
    if len(values) != len(set(values)):
        raise ValueError(f"{context}: duplicate values")


def load_layout(path: Path | str = DEFAULT_MANIFEST) -> Layout:
    path = Path(path)
    st = path.stat()
    profile_st = can_telemetry_profile.DEFAULT_SOURCE.stat()
    return _load_layout_cached(
        path.resolve(),
        st.st_mtime_ns,
        st.st_size,
        profile_st.st_mtime_ns,
        profile_st.st_size,
    )


@cache
def _load_layout_cached(
    path: Path,
    _mtime_ns: int,
    _size: int,
    _profile_mtime_ns: int,
    _profile_size: int,
) -> Layout:
    with path.open("rb") as source:
        raw = tomllib.load(source)
    _require_keys(
        raw,
        (
            "schema_version",
            "rom",
            "byte_order",
            "source_sha256",
            "base_composition_sha256",
            "expected_composition_sha256",
            "free_rom_start",
            "free_rom_end",
            "owned_rom_start",
            "owned_rom_end",
            "reserved_rom_start",
            "reserved_rom_end",
            "configuration_address",
            "configuration_size",
            "mailbox_record_address",
            "mailbox_record_stock",
            "ram",
            "control_mailbox",
            "control_mailbox_overrides",
            "code_region",
            "assembly_unit",
            "hook",
        ),
        path.name,
    )
    ram_raw = raw["ram"]
    _require_keys(
        ram_raw,
        (
            "proven_free_start",
            "proven_free_end",
            "lower_runtime_end",
            "reservation_start",
            "reservation_end",
            "active_start",
            "active_end",
            "future_start",
            "future_end",
            "state_start",
            "state_size",
            "bank_a_start",
            "bank_size",
            "bank_b_start",
            "watch_start",
            "watch_size",
        ),
        f"{path.name} [ram]",
    )
    ram = RamLayout(
        proven_free=common.AddressRange(
            ram_raw["proven_free_start"], ram_raw["proven_free_end"], "ram.proven_free"
        ),
        lower_runtime_end=ram_raw["lower_runtime_end"],
        reservation=common.AddressRange(
            ram_raw["reservation_start"], ram_raw["reservation_end"], "ram.reservation"
        ),
        active=common.AddressRange(ram_raw["active_start"], ram_raw["active_end"], "ram.active"),
        future=common.AddressRange(ram_raw["future_start"], ram_raw["future_end"], "ram.future"),
        state=common.AddressRange(
            ram_raw["state_start"], ram_raw["state_start"] + ram_raw["state_size"], "ram.state"
        ),
        bank_a=common.AddressRange(
            ram_raw["bank_a_start"], ram_raw["bank_a_start"] + ram_raw["bank_size"], "ram.bank_a"
        ),
        bank_b=common.AddressRange(
            ram_raw["bank_b_start"], ram_raw["bank_b_start"] + ram_raw["bank_size"], "ram.bank_b"
        ),
        watch=common.AddressRange(
            ram_raw["watch_start"], ram_raw["watch_start"] + ram_raw["watch_size"], "ram.watch"
        ),
    )
    code_regions = tuple(
        common.CodeRegion(
            item["key"],
            common.AddressRange(item["start"], item["end"], item["key"]),
            item["entry"],
        )
        for item in raw["code_region"]
    )
    assembly_units = tuple(
        common.AssemblyUnit(
            key=item["key"],
            source=item["source"],
            span=common.AddressRange(item["start"], item["end"], f"assembly.{item['key']}"),
            fill=item["fill"],
            language=item["language"],
            expected_sha256=item["expected_sha256"],
            instruction_count=item["instruction_count"],
            data_bytes=item["data_bytes"],
            code_regions=tuple(item["code_regions"]),
        )
        for item in raw["assembly_unit"]
    )
    hooks = tuple(common.Hook(**item) for item in raw["hook"])
    layout = Layout(
        schema_version=raw["schema_version"],
        rom=raw["rom"],
        byte_order=raw["byte_order"],
        source_sha256=raw["source_sha256"],
        base_composition_sha256=raw["base_composition_sha256"],
        expected_composition_sha256=raw["expected_composition_sha256"],
        free_rom=common.AddressRange(raw["free_rom_start"], raw["free_rom_end"], "free_rom"),
        owned_rom=common.AddressRange(raw["owned_rom_start"], raw["owned_rom_end"], "owned_rom"),
        reserved_rom=common.AddressRange(
            raw["reserved_rom_start"], raw["reserved_rom_end"], "reserved_rom"
        ),
        configuration=common.AddressRange(
            raw["configuration_address"],
            raw["configuration_address"] + raw["configuration_size"],
            "configuration",
        ),
        mailbox_record_address=raw["mailbox_record_address"],
        mailbox_record_stock=raw["mailbox_record_stock"],
        ram=ram,
        code_regions=code_regions,
        assembly_units=assembly_units,
        hooks=hooks,
        control_mailbox=raw["control_mailbox"],
        control_mailbox_overrides=tuple(sorted(raw["control_mailbox_overrides"].items())),
    )
    validate_structure(layout)
    return layout


def _validate_mailboxes_and_header(layout: Layout) -> None:
    if (
        type(layout.mailbox_index) is not int
        or not 1 <= layout.mailbox_index <= 31
        or layout.mailbox_index in {27, 28, 29, 30}
    ):
        raise ValueError(
            "telemetry transmit mailbox must be a non-diagnostic HCAN1 mailbox in 1..31"
        )
    for mailbox in (
        layout.control_mailbox,
        *(value for _rom, value in layout.control_mailbox_overrides),
    ):
        if type(mailbox) is not int or not 0 <= mailbox <= 31 or mailbox in {27, 28, 29, 30}:
            raise ValueError("control mailbox must be a non-diagnostic HCAN1 mailbox in 0..31")
    if layout.mailbox_index == layout.control_mailbox:
        raise ValueError("telemetry transmit and control mailboxes must differ")
    if layout.schema_version != 3:
        raise ValueError(f"unsupported CAN telemetry layout schema {layout.schema_version}")
    if (
        layout.byte_order != "big"
        or layout.variant != "combined-mailbox26"
        or layout.rom != "JK08A"
    ):
        raise ValueError(
            f"unsupported CAN telemetry target {layout.rom!r} variant={layout.variant!r}"
        )
    _sha(layout.source_sha256, "source_sha256")
    _sha(layout.base_composition_sha256, "base_composition_sha256")
    _sha(layout.expected_composition_sha256, "expected_composition_sha256")


def _validate_rom_bounds(layout: Layout) -> None:
    if not layout.free_rom.contains(layout.owned_rom):
        raise ValueError("owned ROM lies outside the audited free region")
    if not layout.owned_rom.contains(layout.reserved_rom):
        raise ValueError("reserved ROM lies outside the telemetry budget")
    if layout.configuration.size != can_telemetry.CONFIG_SIZE:
        raise ValueError("configuration size differs from the runtime contract")
    if not layout.owned_rom.contains(layout.configuration):
        raise ValueError("configuration lies outside owned ROM")
    if (
        layout.owned_rom.start != 0x000D4280
        or layout.owned_rom.end != 0x000D6000
        or layout.configuration.start != 0x000D4E00
        or layout.configuration.end != 0x000D4E10
        or layout.reserved_rom.start != 0x000D5400
        or layout.reserved_rom.end != layout.owned_rom.end
        or layout.mailbox_record_address != 0x000097BE
        or layout.mailbox_record_stock != 0x05000000
    ):
        raise ValueError("fixed canonical ROM ownership differs")


def _validate_unit_regions(
    unit: common.AssemblyUnit,
    code: Mapping[str, common.CodeRegion],
    owned_code: set[str],
) -> None:
    regions = [code[key].span for key in unit.code_regions]
    if unit.key == "tables":
        if regions or unit.instruction_count != 0:
            raise ValueError("generated tables unit must contain only data")
    else:
        if not regions or regions[0].start != unit.span.start or regions[-1].end != unit.span.end:
            raise ValueError(f"{unit.key}: code regions do not cover its span")
        for left, right in pairwise(regions):
            if left.end != right.start:
                raise ValueError(f"{unit.key}: code regions are not contiguous")
    for key in unit.code_regions:
        if key in owned_code:
            raise ValueError(f"{unit.key}: code region {key} has multiple owners")
        owned_code.add(key)


def _validate_single_unit(
    layout: Layout,
    unit: common.AssemblyUnit,
    code: Mapping[str, common.CodeRegion],
    owned_code: set[str],
) -> None:
    if not layout.owned_rom.contains(unit.span):
        raise ValueError(f"{unit.key}: assembly lies outside owned ROM")
    if unit.span.overlaps(layout.reserved_rom) or unit.span.overlaps(layout.configuration):
        raise ValueError(f"{unit.key}: assembly overlaps configuration or reserve")
    if Path(unit.source).name != unit.source or not unit.source.endswith(".s"):
        raise ValueError(f"{unit.key}: source must be one local .s file")
    if unit.fill != 0xFF or unit.language != "SuperH:BE:32:SH-2A":
        raise ValueError(f"{unit.key}: unsupported fill or language")
    _sha(unit.expected_sha256, f"{unit.key} SHA-256")
    if unit.instruction_count < 0 or unit.data_bytes < 0:
        raise ValueError(f"{unit.key}: invalid instruction or data count")
    _validate_unit_regions(unit, code, owned_code)


def _validate_assembly_units(layout: Layout) -> None:
    _unique(layout.code_regions, lambda item: item.key, "code regions")
    _unique(layout.code_regions, lambda item: item.entry, "code entries")
    _unique(layout.assembly_units, lambda item: item.key, "assembly units")
    code = layout.code_region_by_key
    owned_code: set[str] = set()
    spans: list[common.AddressRange] = []
    for unit in layout.assembly_units:
        _validate_single_unit(layout, unit, code, owned_code)
        spans.append(unit.span)
    if owned_code != set(code):
        raise ValueError("not every code region has one assembly owner")
    active_spans = sorted([*spans, layout.configuration], key=lambda item: item.start)
    if active_spans[0].start != layout.owned_rom.start:
        raise ValueError("active ROM does not start at the owned boundary")
    for left, right in pairwise(active_spans):
        if left.end != right.start:
            raise ValueError("active ROM spans are not contiguous")
    if active_spans[-1].end != layout.reserved_rom.start:
        raise ValueError("canonical active ROM does not end at the reserve")


def _validate_hooks(layout: Layout) -> None:
    _unique(layout.hooks, lambda item: item.key, "hooks")
    _unique(layout.hooks, lambda item: item.address, "hook addresses")
    if set(layout.hook_by_key) != _REQUIRED_HOOKS:
        raise ValueError("CAN telemetry hook set differs")
    entries = {item.entry for item in layout.code_regions}
    for hook in layout.hooks:
        if (
            hook.address % 4
            or hook.width != 4
            or hook.replacement not in entries
            or not hook.purpose
            or (hook.address, hook.stock, hook.replacement) != _CANONICAL_HOOKS[hook.key]
        ):
            raise ValueError(f"{hook.key}: canonical hook binding differs")


def _validate_ram(layout: Layout) -> None:
    ram = layout.ram
    if not ram.proven_free.contains(ram.reservation):
        raise ValueError("telemetry RAM lies outside the proven free range")
    if ram.lower_runtime_end > ram.reservation.start:
        raise ValueError("telemetry RAM overlaps the lower runtime")
    if (
        ram.reservation.start != 0xFFFF5E00
        or ram.reservation.end != 0xFFFF6000
        or ram.active.start != ram.reservation.start
        or ram.active.end != ram.future.start
        or ram.future.end != ram.reservation.end
        or ram.active.size != 0x1A0
        or ram.future.size != 0x60
    ):
        raise ValueError("telemetry RAM budget differs")
    partitions = (ram.state, ram.bank_a, ram.bank_b, ram.watch)
    if partitions[0].start != ram.active.start or partitions[-1].end != ram.active.end:
        raise ValueError("active RAM partition boundaries differ")
    for left, right in pairwise(partitions):
        if left.end != right.start:
            raise ValueError("active RAM partitions are not contiguous")
    if tuple(item.size for item in partitions) != (32, 72, 72, 0xF0):
        raise ValueError("active RAM partition sizes differ")


def _validate_profile_binding(layout: Layout) -> None:
    profile = can_telemetry_profile.load_manifest()
    if (
        profile.table_address != layout.assembly_unit_by_key["tables"].span.start
        or profile.table_end != layout.assembly_unit_by_key["tables"].span.end
        or profile.configuration_address != layout.configuration.start
        or profile.state_address != layout.ram.state.start
    ):
        raise ValueError("wire profile addresses differ from the layout")


def validate_structure(layout: Layout) -> None:
    _validate_mailboxes_and_header(layout)
    _validate_rom_bounds(layout)
    _validate_assembly_units(layout)
    _validate_hooks(layout)
    _validate_ram(layout)
    _validate_profile_binding(layout)


def validate_base_composition(layout: Layout, data: bytes | bytearray | memoryview) -> bytes:
    data = bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    if digest != layout.base_composition_sha256:
        raise ValueError(
            f"base Rolling Launch composition SHA-256 is {digest}, "
            f"expected {layout.base_composition_sha256}"
        )
    for unit in layout.assembly_units:
        if data[unit.span.start : unit.span.end] != bytes([0xFF]) * unit.span.size:
            raise ValueError(f"{unit.key}: base telemetry ROM is not erased")
    if (
        data[layout.configuration.start : layout.configuration.end]
        != bytes([0xFF]) * layout.configuration.size
    ):
        raise ValueError("base telemetry configuration is not erased")
    if (
        data[layout.reserved_rom.start : layout.reserved_rom.end]
        != bytes([0xFF]) * layout.reserved_rom.size
    ):
        raise ValueError("base telemetry reserve is not erased")
    order = _byte_order(layout.byte_order)
    for hook in layout.hooks:
        actual = int.from_bytes(data[hook.address : hook.address + hook.width], order)
        if actual != hook.stock:
            raise ValueError(f"{hook.key}: base hook value is {actual:#x}")
    actual_record = int.from_bytes(
        data[layout.mailbox_record_address : layout.mailbox_record_address + 4], order
    )
    if actual_record != layout.mailbox_record_stock:
        raise ValueError("base telemetry mailbox record differs")
    return data


def validate_assembled_blob(
    unit: common.AssemblyUnit, blob: bytes | bytearray | memoryview
) -> bytes:
    return common.validate_assembled_blob(unit, blob)


def export_romviz(layout: Layout, label: str = "CAN telemetry") -> rv.RomvizPatchExport:
    """Project this CAN Telemetry layout into a read-only ``romviz`` export DTO."""
    code_regions, data_units = rv.export_code_and_data(layout)
    claimed = (rv.RomvizSpan(layout.owned_rom.start, layout.owned_rom.end, "owned"),)
    flash_blocks = (
        rv.RomvizFlashBlock(
            node_id_suffix="patch-configuration:configuration",
            label=f"{label} configuration",
            full_label=f"{label} configuration",
            start=layout.configuration.start,
            end=layout.configuration.end,
            description=f"Flash configuration record for {label}.",
            is_container=True,
        ),
    )
    ram_blocks = (
        rv.RomvizRamBlock(
            key="state",
            label="Runtime state",
            start=layout.ram.state.start,
            end=layout.ram.state.end,
            description=f"Dedicated runtime RAM allocation for {label}.",
        ),
        rv.RomvizRamBlock(
            key="bank_a",
            label="Telemetry bank A",
            start=layout.ram.bank_a.start,
            end=layout.ram.bank_a.end,
            description=f"Dedicated runtime RAM allocation for {label}.",
        ),
        rv.RomvizRamBlock(
            key="bank_b",
            label="Telemetry bank B",
            start=layout.ram.bank_b.start,
            end=layout.ram.bank_b.end,
            description=f"Dedicated runtime RAM allocation for {label}.",
        ),
        rv.RomvizRamBlock(
            key="watch",
            label="Telemetry watch slots",
            start=layout.ram.watch.start,
            end=layout.ram.watch.end,
            description=f"Dedicated runtime RAM allocation for {label}.",
        ),
    )
    site_hooks = (
        rv.RomvizSiteHook(
            key="mailbox-record",
            label="Mailbox record",
            full_label=f"{label} mailbox record",
            start=layout.mailbox_record_address,
            end=layout.mailbox_record_address + 4,
            description="Patched HCAN1 mailbox configuration record.",
            meta={"stock": f"0x{layout.mailbox_record_stock:08X}"},
        ),
    )
    return rv.RomvizPatchExport(
        feature_key="can_telemetry",
        slot_count=5,
        claimed_ranges=claimed,
        code_regions=code_regions,
        data_units=data_units,
        flash_blocks=flash_blocks,
        ram_blocks=ram_blocks,
        site_hooks=site_hooks,
        families=(),
        hooks=rv.export_hooks(layout),
        diagnostics=(),
        free_rom=rv.RomvizSpan(layout.free_rom.start, layout.free_rom.end),
        reserved_rom=rv.RomvizSpan(layout.reserved_rom.start, layout.reserved_rom.end),
    )


if __name__ == "__main__":
    item = load_layout()
    print(
        "status=PASS"
        f" rom={item.rom}"
        f" instructions={item.assembled_instruction_count}"
        f" data_bytes={item.assembled_data_bytes}"
        f" rom_budget={item.owned_rom.size}"
        f" ram_budget={item.ram.reservation.size}"
    )
