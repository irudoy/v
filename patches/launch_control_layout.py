#!/usr/bin/env python3
"""Validated ROM, RAM, hook, and reserve layout model for Launch Control (LCCF v1)."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import hashlib
from pathlib import Path
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import launch_control
from patches import map_switching_layout as common

DEFAULT_MANIFEST = Path(__file__).with_name("launch-control-layout.toml")


@dataclass(frozen=True)
class RamLayout:
    proven_free: common.AddressRange
    base_state: common.AddressRange
    extension_state: common.AddressRange
    live_adjust_state: common.AddressRange


@dataclass(frozen=True)
class Layout:
    schema_version: int
    rom: str
    byte_order: str
    source_sha256: str
    configuration: common.AddressRange
    efficiency: common.AddressRange
    default_configuration: bytes
    ram: RamLayout
    code_regions: tuple[common.CodeRegion, ...]
    assembly_units: tuple[common.AssemblyUnit, ...]
    hooks: tuple[common.Hook, ...]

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


def validate_assembled_blob(unit: common.AssemblyUnit, blob: bytes) -> bytes:
    if len(blob) != unit.span.size:
        raise ValueError(f"{unit.key}: blob length {len(blob)} != span {unit.span.size}")
    digest = hashlib.sha256(blob).hexdigest()
    if digest != unit.expected_sha256:
        raise ValueError(f"{unit.key}: SHA-256 {digest} != expected {unit.expected_sha256}")
    return blob


def load_layout(path: Path = DEFAULT_MANIFEST) -> Layout:
    path = Path(path)
    st = path.stat()
    return _load_layout_cached(path.resolve(), st.st_mtime_ns, st.st_size)


@lru_cache(maxsize=None)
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
        raise ValueError(f"{path}: efficiency_size {eff_size} != {launch_control.EFFICIENCY_TABLE_SIZE}")

    ram_raw = raw["ram"]
    ram = RamLayout(
        proven_free=common.AddressRange(ram_raw["proven_free_start"], ram_raw["proven_free_end"]),
        base_state=common.AddressRange(
            ram_raw["state_start"], ram_raw["state_start"] + ram_raw["state_size"]
        ),
        extension_state=common.AddressRange(
            ram_raw["extension_start"], ram_raw["extension_start"] + ram_raw["extension_size"]
        ),
        live_adjust_state=common.AddressRange(
            ram_raw["live_adjust_start"], ram_raw["live_adjust_start"] + ram_raw["live_adjust_size"]
        ),
    )

    regions = tuple(
        common.CodeRegion(
            key=item["key"],
            span=common.AddressRange(item["start"], item["end"]),
            entry=item["entry"],
        )
        for item in raw["code_region"]
    )
    units = tuple(
        common.AssemblyUnit(
            key=item["key"],
            source=item["source"],
            span=common.AddressRange(item["start"], item["end"]),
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

    # Disjointness check across all assembly units, config, and efficiency spans.
    spans = [(u.key, u.span) for u in units] + [
        ("configuration", common.AddressRange(cfg_start, cfg_start + cfg_size)),
        ("efficiency", common.AddressRange(eff_start, eff_start + eff_size)),
    ]
    spans.sort(key=lambda item: item[1].start)
    for (k1, s1), (k2, s2) in zip(spans, spans[1:]):
        if s1.end > s2.start:
            raise ValueError(f"{path}: overlapping ROM spans {k1} ({s1}) and {k2} ({s2})")

    return Layout(
        schema_version=raw["schema_version"],
        rom=raw["rom"],
        byte_order=raw["byte_order"],
        source_sha256=raw["source_sha256"],
        configuration=common.AddressRange(cfg_start, cfg_start + cfg_size),
        efficiency=common.AddressRange(eff_start, eff_start + eff_size),
        default_configuration=default_cfg,
        ram=ram,
        code_regions=regions,
        assembly_units=units,
        hooks=hooks,
    )
