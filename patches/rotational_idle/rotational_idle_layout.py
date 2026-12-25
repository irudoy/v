"""Validated ROM, RAM, hook, DID, and reserve model for Rotational Idle."""

from __future__ import annotations

import sys
import tomllib
from dataclasses import dataclass
from functools import cache
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches.core import layout as common  # noqa: E402
from patches.core import romviz_export as rv  # noqa: E402
from patches.rotational_idle import rotational_idle  # noqa: E402

DEFAULT_MANIFEST = Path(__file__).with_name("rotational-idle-layout.toml")


@dataclass(frozen=True)
class RamLayout:
    proven_free: common.AddressRange
    active: common.AddressRange
    future: common.AddressRange


@dataclass(frozen=True)
class DiagnosticSlot:
    did: int
    pointer_address: int
    stock: int
    target: int
    width: int
    name: str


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
    default_configuration: bytes
    ram: RamLayout
    code_regions: tuple[common.CodeRegion, ...]
    assembly_units: tuple[common.AssemblyUnit, ...]
    hooks: tuple[common.Hook, ...]
    diagnostics: tuple[DiagnosticSlot, ...]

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


def _require_keys(table: object, expected: Iterable[str], context: str) -> None:
    if not isinstance(table, dict) or set(table) != set(expected):
        actual = set(table) if isinstance(table, dict) else set()
        raise ValueError(
            f"{context}: fields differ; "
            f"missing={sorted(set(expected) - actual)}; "
            f"extra={sorted(actual - set(expected))}"
        )


def _require_sha256(value: object, context: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(ch not in "0123456789abcdef" for ch in value)
    ):
        raise ValueError(f"{context}: expected 64-char lowercase hex SHA-256")
    return value


def load_layout(path: Path | str = DEFAULT_MANIFEST) -> Layout:
    path = Path(path)
    st = path.stat()
    return _load_layout_cached(path.resolve(), st.st_mtime_ns, st.st_size)


@cache
def _load_layout_cached(path: Path, _mtime_ns: int, _size: int) -> Layout:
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
            "default_configuration",
            "ram",
            "code_region",
            "assembly_unit",
            "hook",
            "diagnostic",
        ),
        path.name,
    )
    ram_raw = raw["ram"]
    _require_keys(
        ram_raw,
        (
            "proven_free_start",
            "proven_free_end",
            "active_start",
            "active_end",
            "future_start",
            "future_end",
        ),
        f"{path.name} [ram]",
    )
    ram = RamLayout(
        proven_free=common.AddressRange(
            ram_raw["proven_free_start"],
            ram_raw["proven_free_end"],
            "ram.proven_free",
        ),
        active=common.AddressRange(
            ram_raw["active_start"],
            ram_raw["active_end"],
            "ram.active",
        ),
        future=common.AddressRange(
            ram_raw["future_start"],
            ram_raw["future_end"],
            "ram.future",
        ),
    )
    code_regions = []
    for index, row in enumerate(raw["code_region"]):
        _require_keys(row, ("key", "start", "end", "entry"), f"code_region[{index}]")
        code_regions.append(
            common.CodeRegion(
                key=row["key"],
                span=common.AddressRange(row["start"], row["end"], f"code.{row['key']}"),
                entry=row["entry"],
            )
        )
    assembly_units = []
    for index, row in enumerate(raw["assembly_unit"]):
        _require_keys(
            row,
            (
                "key",
                "source",
                "start",
                "end",
                "fill",
                "language",
                "expected_sha256",
                "instruction_count",
                "data_bytes",
                "code_regions",
            ),
            f"assembly_unit[{index}]",
        )
        assembly_units.append(
            common.AssemblyUnit(
                key=row["key"],
                source=row["source"],
                span=common.AddressRange(row["start"], row["end"], f"assembly.{row['key']}"),
                fill=row["fill"],
                language=row["language"],
                expected_sha256=_require_sha256(
                    row["expected_sha256"], f"assembly_unit[{index}].expected_sha256"
                ),
                instruction_count=row["instruction_count"],
                data_bytes=row["data_bytes"],
                code_regions=tuple(row["code_regions"]),
            )
        )
    hooks = []
    for index, row in enumerate(raw["hook"]):
        _require_keys(
            row,
            ("key", "address", "width", "stock", "replacement", "purpose"),
            f"hook[{index}]",
        )
        hooks.append(
            common.Hook(
                key=row["key"],
                address=row["address"],
                width=row["width"],
                stock=row["stock"],
                replacement=row["replacement"],
                purpose=row["purpose"],
            )
        )
    diagnostics = []
    for index, row in enumerate(raw["diagnostic"]):
        _require_keys(
            row,
            ("did", "pointer_address", "stock", "target", "width", "name"),
            f"diagnostic[{index}]",
        )
        diagnostics.append(
            DiagnosticSlot(
                did=row["did"],
                pointer_address=row["pointer_address"],
                stock=row["stock"],
                target=row["target"],
                width=row["width"],
                name=row["name"],
            )
        )
    default_cfg = bytes.fromhex("".join(raw["default_configuration"].split()))
    layout = Layout(
        schema_version=raw["schema_version"],
        rom=raw["rom"],
        byte_order=raw["byte_order"],
        source_sha256=_require_sha256(raw["source_sha256"], "source_sha256"),
        base_composition_sha256=_require_sha256(
            raw["base_composition_sha256"], "base_composition_sha256"
        ),
        expected_composition_sha256=_require_sha256(
            raw["expected_composition_sha256"], "expected_composition_sha256"
        ),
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
        default_configuration=default_cfg,
        ram=ram,
        code_regions=tuple(code_regions),
        assembly_units=tuple(assembly_units),
        hooks=tuple(hooks),
        diagnostics=tuple(diagnostics),
    )
    validate_structure(layout)
    return layout


def _validate_rom_and_config(layout: Layout) -> None:
    if layout.schema_version != 1 or layout.byte_order != "big":
        raise ValueError("unsupported Rotational Idle layout schema or endianness")
    if not layout.free_rom.contains(layout.owned_rom):
        raise ValueError("owned_rom lies outside free_rom")
    if not layout.owned_rom.contains(layout.reserved_rom):
        raise ValueError("reserved_rom lies outside owned_rom")
    if not layout.owned_rom.contains(layout.configuration):
        raise ValueError("configuration lies outside owned_rom")
    if layout.configuration.size != rotational_idle.CONFIG_SIZE:
        raise ValueError("configuration size differs from RICF v2")
    cal = rotational_idle.Calibration.from_bytes(layout.default_configuration)
    if not cal.is_valid():
        raise ValueError("default_configuration is invalid")


def _validate_ram(layout: Layout) -> None:
    if not layout.ram.proven_free.contains(layout.ram.active):
        raise ValueError("active RAM lies outside proven_free")
    if not layout.ram.proven_free.contains(layout.ram.future):
        raise ValueError("future RAM lies outside proven_free")
    if layout.ram.active.overlaps(layout.ram.future):
        raise ValueError("active RAM overlaps future RAM")
    if layout.ram.active.size != 64:
        raise ValueError("active RAM must be exactly 64 bytes")


def _validate_units_and_regions(layout: Layout) -> None:
    region_by_key = layout.code_region_by_key
    covered_regions = set()
    spans = [layout.configuration, layout.reserved_rom]
    for unit in layout.assembly_units:
        if not layout.owned_rom.contains(unit.span):
            raise ValueError(f"assembly unit {unit.key} lies outside owned_rom")
        spans.append(unit.span)
        for key in unit.code_regions:
            region = region_by_key.get(key)
            if region is None:
                raise ValueError(f"assembly unit {unit.key} names unknown region {key}")
            if not unit.span.contains(region.span):
                raise ValueError(f"code region {key} lies outside unit {unit.key}")
            covered_regions.add(key)
    if covered_regions != set(region_by_key):
        raise ValueError("code regions do not match assembly unit coverage")
    spans.sort(key=lambda item: (item.start, item.end))
    for left, right in pairwise(spans):
        if left.overlaps(right):
            raise ValueError(f"ROM spans overlap: {left.key} and {right.key}")


def _validate_diagnostics(layout: Layout) -> None:
    for diag in layout.diagnostics:
        if diag.width != 2:
            raise ValueError(f"diagnostic {diag.name}: expected 2-byte width")
        target_span = common.AddressRange(
            diag.target, diag.target + diag.width, f"did.{diag.did:04x}"
        )
        if not layout.ram.active.contains(target_span):
            raise ValueError(f"diagnostic {diag.name}: target outside active RAM")


def validate_structure(layout: Layout) -> None:
    _validate_rom_and_config(layout)
    _validate_ram(layout)
    _validate_units_and_regions(layout)
    _validate_diagnostics(layout)


def validate_assembled_blob(unit: common.AssemblyUnit, blob: bytes) -> bytes:
    return common.validate_assembled_blob(unit, blob, allow_placeholder=True)


def export_romviz(layout: Layout, label: str = "Rotational Idle") -> rv.RomvizPatchExport:
    """Project this Rotational Idle layout into a read-only ``romviz`` export DTO."""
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
            key="active",
            label="Active RAM",
            start=layout.ram.active.start,
            end=layout.ram.active.end,
            description=f"Dedicated active runtime RAM allocation for {label}.",
        ),
    )
    return rv.RomvizPatchExport(
        feature_key="rotational_idle",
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
        reserved_rom=rv.RomvizSpan(layout.reserved_rom.start, layout.reserved_rom.end),
    )
