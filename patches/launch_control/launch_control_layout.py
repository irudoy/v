"""Validated ROM, RAM, hook, DID, and composition layout for JK08A Launch Control (LCCF v1)."""

from __future__ import annotations

import sys
import tomllib
from dataclasses import dataclass
from functools import cache
from itertools import pairwise
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches.core import layout as common  # noqa: E402
from patches.core import romviz_export as rv  # noqa: E402
from patches.launch_control import launch_control  # noqa: E402

ByteOrder = common.ByteOrder

DEFAULT_MANIFEST = Path(__file__).with_name("launch-control-layout.toml")


@dataclass(frozen=True)
class RamLayout:
    proven_free: common.AddressRange
    base_state: common.AddressRange
    extension_state: common.AddressRange
    live_adjust_state: common.AddressRange

    @property
    def active_spans(self) -> tuple[common.AddressRange, ...]:
        return (self.base_state, self.extension_state, self.live_adjust_state)


@dataclass(frozen=True)
class DiagnosticSlot:
    did: int
    pointer_address: int
    stock: int
    target: int
    width: int
    name: str


@dataclass(frozen=True)
class RestoredWord:
    key: str
    address: int
    value: int
    width: int = 4


@dataclass(frozen=True)
class Layout:
    schema_version: int
    rom: str
    byte_order: ByteOrder
    source_sha256: str
    base_composition_sha256: str
    expected_composition_sha256: str
    free_rom: common.AddressRange
    configuration: common.AddressRange
    efficiency: common.AddressRange
    default_configuration: bytes
    ram: RamLayout
    code_regions: tuple[common.CodeRegion, ...]
    assembly_units: tuple[common.AssemblyUnit, ...]
    hooks: tuple[common.Hook, ...]
    diagnostics: tuple[DiagnosticSlot, ...]
    restored_words: tuple[RestoredWord, ...]
    hold_actuator: bool = True
    payloads_ready: bool = True

    @property
    def claimed_rom_ranges(self) -> tuple[common.AddressRange, ...]:
        return tuple(
            sorted(
                [u.span for u in self.assembly_units] + [self.configuration, self.efficiency],
                key=lambda item: item.start,
            )
        )

    @property
    def retired_configuration_spans(self) -> tuple[common.AddressRange, ...]:
        return ()

    @property
    def erased_rom_ranges(self) -> tuple[common.AddressRange, ...]:
        return ()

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
        return {}


def validate_structure(layout: Layout) -> None:
    """Validate structural invariants of a loaded Launch Control layout."""
    spans = [(u.key, u.span) for u in layout.assembly_units] + [
        ("configuration", layout.configuration),
        ("efficiency", layout.efficiency),
    ]
    spans.sort(key=lambda item: item[1].start)
    for (k1, s1), (k2, s2) in pairwise(spans):
        if s1.end > s2.start:
            raise ValueError(f"overlapping ROM spans {k1} ({s1}) and {k2} ({s2})")
        if not layout.free_rom.contains(s1):
            raise ValueError(f"ROM span {k1} ({s1}) lies outside free_rom ({layout.free_rom})")
    if spans and not layout.free_rom.contains(spans[-1][1]):
        k_last, s_last = spans[-1]
        raise ValueError(f"ROM span {k_last} ({s_last}) lies outside free_rom ({layout.free_rom})")
    ram_spans = sorted(layout.ram.active_spans, key=lambda item: item.start)
    for span in ram_spans:
        if not layout.ram.proven_free.contains(span):
            raise ValueError(f"RAM span {span} lies outside proven_free ({layout.ram.proven_free})")
    for s1, s2 in pairwise(ram_spans):
        if s1.end > s2.start:
            raise ValueError(f"overlapping RAM spans {s1} and {s2}")


def validate_assembled_blob(unit: common.AssemblyUnit, blob: bytes) -> bytes:
    return common.validate_assembled_blob(unit, blob)


def load_layout(path: Path = DEFAULT_MANIFEST) -> Layout:
    path = Path(path)
    st = path.stat()
    return _load_layout_cached(path.resolve(), st.st_mtime_ns, st.st_size)


@cache
def _load_layout_cached(path: Path, _mtime_ns: int, _size: int) -> Layout:
    with path.open("rb") as source:
        raw = tomllib.load(source)
    if raw.get("schema_version") != 1:
        raise ValueError(f"{path}: unsupported schema_version")
    default_cfg = bytes.fromhex(raw["default_configuration"])
    parsed_cfg = launch_control.Calibration.from_bytes(default_cfg)
    if not parsed_cfg.is_valid():
        raise ValueError(f"{path}: default_configuration failed LCCF v1 validation")
    cfg_start = int(raw["configuration_address"])
    cfg_size = int(raw["configuration_size"])
    if cfg_size != launch_control.CONFIG_SIZE:
        raise ValueError(f"{path}: configuration_size {cfg_size} != {launch_control.CONFIG_SIZE}")
    eff_start = int(raw["efficiency_address"])
    eff_size = int(raw["efficiency_size"])
    if eff_size != launch_control.EFFICIENCY_TABLE_SIZE:
        raise ValueError(
            f"{path}: efficiency_size {eff_size} != {launch_control.EFFICIENCY_TABLE_SIZE}"
        )

    ram_raw = raw["ram"]
    ram = RamLayout(
        proven_free=common.AddressRange(
            ram_raw["proven_free_start"], ram_raw["proven_free_end"], "ram.proven_free"
        ),
        base_state=common.AddressRange(
            ram_raw["state_start"], ram_raw["state_start"] + ram_raw["state_size"], "ram.base_state"
        ),
        extension_state=common.AddressRange(
            ram_raw["extension_start"],
            ram_raw["extension_start"] + ram_raw["extension_size"],
            "ram.extension_state",
        ),
        live_adjust_state=common.AddressRange(
            ram_raw["live_adjust_start"],
            ram_raw["live_adjust_start"] + ram_raw["live_adjust_size"],
            "ram.live_adjust_state",
        ),
    )

    regions = tuple(
        common.CodeRegion(
            key=item["key"],
            span=common.AddressRange(item["start"], item["end"], f"code.{item['key']}"),
            entry=item["entry"],
        )
        for item in raw["code_region"]
    )
    units = tuple(
        common.AssemblyUnit(
            key=item["key"],
            source=item["source"],
            span=common.AddressRange(item["start"], item["end"], f"unit.{item['key']}"),
            fill=item["fill"],
            language=item["language"],
            expected_sha256=item["expected_sha256"],
            instruction_count=item["instruction_count"],
            data_bytes=item["data_bytes"],
            code_regions=tuple(item["code_regions"]),
        )
        for item in raw["assembly_unit"]
    )
    hooks = tuple(
        common.Hook(
            key=item["key"],
            address=item["address"],
            width=item["width"],
            stock=item["stock"],
            replacement=item["replacement"],
            purpose=item["purpose"],
        )
        for item in raw["hook"]
    )
    diagnostics = tuple(
        DiagnosticSlot(
            did=item["did"],
            pointer_address=item["pointer_address"],
            stock=item["stock"],
            target=item["target"],
            width=item["width"],
            name=item["name"],
        )
        for item in raw.get("diagnostic", ())
    )
    restored_words = tuple(
        RestoredWord(
            key=item["key"],
            address=item["address"],
            value=item["value"],
            width=item.get("width", 4),
        )
        for item in raw.get("restored_word", ())
    )

    spans = [(u.key, u.span) for u in units] + [
        ("configuration", common.AddressRange(cfg_start, cfg_start + cfg_size, "configuration")),
        ("efficiency", common.AddressRange(eff_start, eff_start + eff_size, "efficiency")),
    ]
    spans.sort(key=lambda item: item[1].start)
    for (k1, s1), (k2, s2) in pairwise(spans):
        if s1.end > s2.start:
            raise ValueError(f"{path}: overlapping ROM spans {k1} ({s1}) and {k2} ({s2})")

    raw_byte_order = raw["byte_order"]
    if raw_byte_order not in ("big", "little"):
        raise ValueError(f"{path}: unsupported byte_order {raw_byte_order!r}")
    byte_order: ByteOrder = "big" if raw_byte_order == "big" else "little"

    return Layout(
        schema_version=raw["schema_version"],
        rom=raw["rom"],
        byte_order=byte_order,
        source_sha256=raw["source_sha256"],
        base_composition_sha256=raw["base_composition_sha256"],
        expected_composition_sha256=raw["expected_composition_sha256"],
        free_rom=common.AddressRange(raw["free_rom_start"], raw["free_rom_end"], "free_rom"),
        configuration=common.AddressRange(cfg_start, cfg_start + cfg_size, "configuration"),
        efficiency=common.AddressRange(eff_start, eff_start + eff_size, "efficiency"),
        default_configuration=default_cfg,
        ram=ram,
        code_regions=regions,
        assembly_units=units,
        hooks=hooks,
        diagnostics=diagnostics,
        restored_words=restored_words,
    )


def export_romviz(layout: Layout, label: str = "Launch Control") -> rv.RomvizPatchExport:
    """Project this Launch Control layout into a read-only ``romviz`` export DTO."""
    code_regions, data_units = rv.export_code_and_data(layout)
    claimed = tuple(rv.RomvizSpan(span.start, span.end) for span in layout.claimed_rom_ranges)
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
        rv.RomvizFlashBlock(
            node_id_suffix="patch-data:efficiency",
            label=f"{label} efficiency table",
            full_label=f"{label} efficiency table",
            start=layout.efficiency.start,
            end=layout.efficiency.end,
            description=f"Derived torque-efficiency lookup table for {label}.",
            is_container=True,
        ),
    )
    ram_blocks = (
        rv.RomvizRamBlock(
            key="state",
            label="Runtime state",
            start=layout.ram.base_state.start,
            end=layout.ram.base_state.end,
            description=f"Dedicated runtime RAM allocation for {label}.",
        ),
        rv.RomvizRamBlock(
            key="extension",
            label="Runtime extension",
            start=layout.ram.extension_state.start,
            end=layout.ram.extension_state.end,
            description=f"Dedicated runtime RAM allocation for {label}.",
        ),
        rv.RomvizRamBlock(
            key="live_adjust",
            label="Live RPM adjustment",
            start=layout.ram.live_adjust_state.start,
            end=layout.ram.live_adjust_state.end,
            description=f"Dedicated runtime RAM allocation for {label}.",
        ),
    )
    return rv.RomvizPatchExport(
        feature_key="launch_control",
        slot_count=5,
        claimed_ranges=claimed,
        code_regions=code_regions,
        data_units=data_units,
        flash_blocks=flash_blocks,
        ram_blocks=ram_blocks,
        site_hooks=(),
        families=(),
        hooks=rv.export_hooks(layout),
        diagnostics=rv.export_diagnostics(layout),
        free_rom=rv.RomvizSpan(layout.free_rom.start, layout.free_rom.end),
    )
