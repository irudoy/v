"""Build and validate 34-layout stock calibration tables and DBW mirrors.

Consumes ``defs/registries/stock-calibrations-34.toml`` and emits silicon-verified
stock calibration tables (Cooling Fan, VMAX, Gear Ratios & Final Drive, Idle
Control, Injectors, Cranking, Closed-Loop AF/O2, Transient Fueling, HR Knock
Control & Sensor Gains, Sensor Scaling & MAF Limits, Misfire Monitor, HR Intake
CVTC Cold Idle, Shift Torque Reduction, and verified Primary/Trustful DBW
``mirrors``) across all 34 layouts and 187 active stock ROMs.
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from romcore import rom as romkit

from tools.mapkit import (
    build_rom_defs_sharding,
    calibrator_descriptions,
    editor_ranges,
)
from tools.mapkit.build_rom_defs_live import _live_table_meta
from tools.mapkit.build_rom_defs_tables import (
    _build_scaling,
    _build_static_axis,
    _normalize_category,
)
from tools.mapkit.rom_entry_invariants import (
    collect_table_spans,
    span_overlaps,
    verify_rom_entry_invariants,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
REGISTRY_PATH = ROOT / "defs" / "registries" / "stock-calibrations-34.toml"

_VALID_STORAGE_TYPES = frozenset({"uint8", "int8", "uint16", "int16"})
_VALID_SCALE_CONFS = frozenset({"code", "hardware", "candidate"})
_TDF_A_MIRRORED_ID = "dbw_target_drive_force_a_mirrored"
_TDF_A_PRIMARY_SPLIT_ID = "dbw_target_drive_force_a_primary_split"
_TDF_A_VALIDATION_SPLIT_ID = "dbw_target_drive_force_a_validation_split"


class StockCalibrationError(ValueError):
    """Raised when ``stock-calibrations-34.toml`` fails structural or ROM checks."""


@dataclass(frozen=True)
class AxisSpec:
    kind: str
    name: str
    labels: tuple[str, ...] = ()
    storage_type: str | None = None
    length: int = 0
    units: str = "raw"
    expression: str = "x"
    to_raw: str = "x"
    scale_conf: str = "code"
    fmt: str = "0"


@dataclass(frozen=True)
class StockTableSpec:
    table_id: str
    name: str
    category: str
    storage_type: str
    size_x: int
    size_y: int
    units: str
    expression: str
    to_raw: str
    scale_conf: str
    fmt: str
    fine: float | None
    coarse: float | None
    addr: Mapping[str, int]
    mirror_addr: Mapping[str, int]
    x_axis: AxisSpec | None
    y_axis: AxisSpec | None
    x_axis_addr: Mapping[str, int]
    x_axis_mirror_addr: Mapping[str, int]
    y_axis_addr: Mapping[str, int]
    y_axis_mirror_addr: Mapping[str, int]

    @property
    def table_type(self) -> str:
        if self.size_x == 1 and self.size_y == 1:
            return "1D"
        if self.size_y == 1:
            return "2D"
        return "3D"

    @property
    def byte_len(self) -> int:
        return editor_ranges.STORAGE_BYTES[self.storage_type] * self.size_x * self.size_y


@dataclass(frozen=True)
class StockCalibrationRegistry:
    divergent_tdf_a_layouts: frozenset[str]
    tables: tuple[StockTableSpec, ...]
    by_id: Mapping[str, StockTableSpec]
    by_layout: Mapping[str, tuple[StockTableSpec, ...]]


def _parse_hex_map(
    raw_map: Mapping[str, Any] | None,
    *,
    ctx: str,
    allowed_layouts: frozenset[str] | None = None,
) -> dict[str, int]:
    if raw_map is None or not raw_map:
        return {}
    parsed: dict[str, int] = {}
    for lid, val in sorted(raw_map.items()):
        addr = int(str(val), 16) if isinstance(val, str) else int(val)
        if not 0x8200 <= addr < 0x20000:
            raise StockCalibrationError(f"{ctx}[{lid}]: address {addr:#x} outside calibration ROM")
        if allowed_layouts is not None and lid not in allowed_layouts:
            raise StockCalibrationError(f"{ctx}[{lid}]: layout absent from table addr map")
        parsed[str(lid)] = addr
    return parsed


def _parse_axis(raw: Mapping[str, Any] | None, *, ctx: str, expected_len: int) -> AxisSpec | None:
    if raw is None:
        return None
    kind = str(raw["kind"]).strip()
    name = str(raw["name"]).strip()
    if not name:
        raise StockCalibrationError(f"{ctx}: axis name is empty")
    if kind == "static":
        labels = tuple(str(v) for v in raw["labels"])
        if len(labels) != expected_len:
            raise StockCalibrationError(
                f"{ctx}: static axis length {len(labels)} != expected {expected_len}"
            )
        return AxisSpec(kind="static", name=name, labels=labels, length=len(labels))
    if kind == "rom":
        storage = str(raw["storage_type"]).strip()
        if storage not in _VALID_STORAGE_TYPES:
            raise StockCalibrationError(f"{ctx}: unsupported axis storage_type {storage!r}")
        length = int(raw["length"])
        if length != expected_len:
            raise StockCalibrationError(f"{ctx}: rom axis length {length} != {expected_len}")
        scale_conf = str(raw.get("scale_conf") or "code").strip()
        if scale_conf not in _VALID_SCALE_CONFS:
            raise StockCalibrationError(f"{ctx}: invalid axis scale_conf {scale_conf!r}")
        return AxisSpec(
            kind="rom",
            name=name,
            storage_type=storage,
            length=length,
            units=str(raw["units"]).strip(),
            expression=str(raw["expression"]).strip(),
            to_raw=str(raw["to_raw"]).strip(),
            scale_conf=scale_conf,
            fmt=str(raw.get("format") or "0").strip(),
        )
    raise StockCalibrationError(f"{ctx}: unsupported axis kind {kind!r}")


def _parse_table(raw: Mapping[str, Any]) -> StockTableSpec:
    tid = str(raw["id"]).strip()
    name = str(raw["name"]).strip()
    category = str(raw["category"]).strip()
    storage = str(raw["storage_type"]).strip()
    if not (tid and name and category):
        raise StockCalibrationError(f"table {tid!r} has empty id/name/category")
    if storage not in _VALID_STORAGE_TYPES:
        raise StockCalibrationError(f"{tid}: unsupported storage_type {storage!r}")
    size_x = int(raw["size_x"])
    size_y = int(raw["size_y"])
    if size_x < 1 or size_y < 1:
        raise StockCalibrationError(f"{tid}: invalid dimensions {size_x}x{size_y}")
    scale_conf = str(raw.get("scale_conf") or "code").strip()
    if scale_conf not in _VALID_SCALE_CONFS:
        raise StockCalibrationError(f"{tid}: invalid scale_conf {scale_conf!r}")
    addr = _parse_hex_map(raw.get("addr"), ctx=f"{tid}.addr")
    if not addr:
        raise StockCalibrationError(f"{tid}: missing [table.addr] placements")
    lids = frozenset(addr)
    mirror_addr = _parse_hex_map(
        raw.get("mirror_addr"), ctx=f"{tid}.mirror_addr", allowed_layouts=lids
    )
    x_axis = _parse_axis(raw.get("x_axis"), ctx=f"{tid}.x_axis", expected_len=size_x)
    y_axis = _parse_axis(raw.get("y_axis"), ctx=f"{tid}.y_axis", expected_len=size_y)
    x_axis_addr = _parse_hex_map(
        raw.get("x_axis_addr"), ctx=f"{tid}.x_axis_addr", allowed_layouts=lids
    )
    x_axis_mirror_addr = _parse_hex_map(
        raw.get("x_axis_mirror_addr"),
        ctx=f"{tid}.x_axis_mirror_addr",
        allowed_layouts=frozenset(x_axis_addr),
    )
    y_axis_addr = _parse_hex_map(
        raw.get("y_axis_addr"), ctx=f"{tid}.y_axis_addr", allowed_layouts=lids
    )
    y_axis_mirror_addr = _parse_hex_map(
        raw.get("y_axis_mirror_addr"),
        ctx=f"{tid}.y_axis_mirror_addr",
        allowed_layouts=frozenset(y_axis_addr),
    )
    if x_axis is not None and x_axis.kind == "rom" and set(x_axis_addr) != set(addr):
        raise StockCalibrationError(f"{tid}: rom x_axis_addr must cover every placement layout")
    if y_axis is not None and y_axis.kind == "rom" and set(y_axis_addr) != set(addr):
        raise StockCalibrationError(f"{tid}: rom y_axis_addr must cover every placement layout")
    fine_raw = raw.get("fine")
    coarse_raw = raw.get("coarse")
    return StockTableSpec(
        table_id=tid,
        name=name,
        category=category,
        storage_type=storage,
        size_x=size_x,
        size_y=size_y,
        units=str(raw["units"]).strip(),
        expression=str(raw["expression"]).strip(),
        to_raw=str(raw["to_raw"]).strip(),
        scale_conf=scale_conf,
        fmt=str(raw.get("format") or "0").strip(),
        fine=float(fine_raw) if fine_raw is not None else None,
        coarse=float(coarse_raw) if coarse_raw is not None else None,
        addr=addr,
        mirror_addr=mirror_addr,
        x_axis=x_axis,
        y_axis=y_axis,
        x_axis_addr=x_axis_addr,
        x_axis_mirror_addr=x_axis_mirror_addr,
        y_axis_addr=y_axis_addr,
        y_axis_mirror_addr=y_axis_mirror_addr,
    )


def _validate_tdf_a_axes(
    divergent: frozenset[str],
    primary: StockTableSpec,
    validation: StockTableSpec,
    tdf_b: StockTableSpec,
) -> None:
    for lid in sorted(divergent):
        pairs = (
            (
                "x_axis",
                primary.x_axis_addr.get(lid),
                primary.x_axis_mirror_addr.get(lid),
                validation.x_axis_addr.get(lid),
                validation.x_axis_mirror_addr.get(lid),
                tdf_b.x_axis_addr.get(lid),
                tdf_b.x_axis_mirror_addr.get(lid),
            ),
            (
                "y_axis",
                primary.y_axis_addr.get(lid),
                primary.y_axis_mirror_addr.get(lid),
                validation.y_axis_addr.get(lid),
                validation.y_axis_mirror_addr.get(lid),
                tdf_b.y_axis_addr.get(lid),
                tdf_b.y_axis_mirror_addr.get(lid),
            ),
        )
        for ax_name, p_ax, p_mir, v_ax, v_mir, b_ax, b_mir in pairs:
            if p_mir != v_ax or v_mir != p_ax or {p_ax, p_mir} != {b_ax, b_mir}:
                raise StockCalibrationError(
                    f"{lid}: split Target Drive Force A {ax_name} mirrors must match "
                    "Target Drive Force B symmetrically"
                )


def _validate_tdf_a_split(
    by_id: Mapping[str, StockTableSpec],
    divergent: frozenset[str],
) -> None:
    if not divergent:
        raise StockCalibrationError("divergent_tdf_a_layouts must not be empty")
    mirrored = by_id.get(_TDF_A_MIRRORED_ID)
    primary = by_id.get(_TDF_A_PRIMARY_SPLIT_ID)
    validation = by_id.get(_TDF_A_VALIDATION_SPLIT_ID)
    tdf_b = by_id.get("dbw_target_drive_force_b")
    if mirrored is None or primary is None or validation is None or tdf_b is None:
        raise StockCalibrationError("missing Target Drive Force A/B mirrored/split entries")
    if set(mirrored.addr) & divergent:
        raise StockCalibrationError(
            f"{_TDF_A_MIRRORED_ID} must not include divergent layouts {sorted(divergent)}"
        )
    if set(mirrored.mirror_addr) != set(mirrored.addr):
        raise StockCalibrationError(f"{_TDF_A_MIRRORED_ID} must declare mirrors on every layout")
    for split in (primary, validation):
        if set(split.addr) != set(divergent):
            raise StockCalibrationError(
                f"{split.table_id} must cover exact divergent layouts {sorted(divergent)}"
            )
        if split.mirror_addr:
            raise StockCalibrationError(f"{split.table_id} must not declare table-body mirrors")
    _validate_tdf_a_axes(divergent, primary, validation, tdf_b)


@cache
def load_registry(path: Path = REGISTRY_PATH) -> StockCalibrationRegistry:
    """Load and validate ``defs/registries/stock-calibrations-34.toml``."""
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    if raw.get("schema_version") != 1:
        raise StockCalibrationError(f"{path}: unsupported schema_version")
    divergent = frozenset(str(lid).strip() for lid in raw.get("divergent_tdf_a_layouts") or ())
    raw_tables = raw.get("table") or ()
    if not raw_tables:
        raise StockCalibrationError(f"{path}: missing [[table]] definitions")
    tables: list[StockTableSpec] = []
    by_id: dict[str, StockTableSpec] = {}
    by_layout_mut: dict[str, list[StockTableSpec]] = {}
    for item in raw_tables:
        spec = _parse_table(item)
        if spec.table_id in by_id:
            raise StockCalibrationError(f"{path}: duplicate table id {spec.table_id!r}")
        by_id[spec.table_id] = spec
        tables.append(spec)
        for lid in spec.addr:
            by_layout_mut.setdefault(lid, []).append(spec)
    _validate_tdf_a_split(by_id, divergent)
    by_layout = {lid: tuple(items) for lid, items in sorted(by_layout_mut.items())}
    return StockCalibrationRegistry(
        divergent_tdf_a_layouts=divergent,
        tables=tuple(tables),
        by_id=by_id,
        by_layout=by_layout,
    )


def tables_for_layout(
    layout_id: str,
    *,
    registry: StockCalibrationRegistry | None = None,
) -> tuple[StockTableSpec, ...]:
    reg = load_registry() if registry is None else registry
    return reg.by_layout.get(layout_id, ())


@dataclass(frozen=True)
class _AxisBuildCtx:
    rom_name: str
    image: romkit.Image
    writable: Sequence[tuple[int, int]]
    strict_descriptions: bool


def _build_axis_json(
    axis: AxisSpec | None,
    *,
    ctx: _AxisBuildCtx,
    axis_addr: int | None,
    axis_mirror: int | None,
) -> dict[str, Any] | None:
    if axis is None:
        return None
    if axis.kind == "static":
        return _build_static_axis(
            axis.labels,
            axis.name,
            strict_descriptions=ctx.strict_descriptions,
        )
    if axis_addr is None or axis.storage_type is None:
        raise StockCalibrationError(
            f"{ctx.rom_name}: rom axis {axis.name!r} missing address or storage_type"
        )
    axis_bytes = editor_ranges.STORAGE_BYTES[axis.storage_type] * axis.length
    data = ctx.image.data
    if axis_mirror is not None and (
        data[axis_addr : axis_addr + axis_bytes] != data[axis_mirror : axis_mirror + axis_bytes]
    ):
        raise StockCalibrationError(
            f"{ctx.rom_name}: axis mirror mismatch for {axis.name!r} "
            f"(0x{axis_addr:05X} != 0x{axis_mirror:05X}, {axis_bytes} bytes)"
        )
    axis_writable = editor_ranges.contains(ctx.writable, axis_addr, axis_bytes) and (
        axis_mirror is None or editor_ranges.contains(ctx.writable, axis_mirror, axis_bytes)
    )
    if not axis_writable:
        labels = editor_ranges.axis_labels(
            ctx.image,
            {
                "addr": f"{axis_addr:08x}",
                "len": axis.length,
                "storagetype": axis.storage_type,
                "scale_expr": axis.expression,
            },
        )
        return _build_static_axis(
            labels,
            axis.name,
            units=axis.units,
            strict_descriptions=ctx.strict_descriptions,
        )
    out: dict[str, Any] = {
        "kind": "rom",
        "name": axis.name,
        "description": calibrator_descriptions.axis_description(
            axis.name, strict=ctx.strict_descriptions
        ),
        "address": axis_addr,
        "storage_type": axis.storage_type,
        "endian": "big",
        "length": axis.length,
        "scaling": _build_scaling(
            axis.units,
            axis.expression,
            axis.to_raw,
            axis.scale_conf,
            axis.fmt,
        ),
        "static_values": None,
        "logparam": None,
        "channel_key": None,
    }
    if axis_mirror is not None and axis_mirror != axis_addr:
        out["mirrors"] = [axis_mirror]
    return out


_span_overlaps = span_overlaps

__all__ = [
    "REGISTRY_PATH",
    "AxisSpec",
    "StockCalibrationError",
    "StockCalibrationRegistry",
    "StockTableSpec",
    "build_json_tables",
    "check_all_roms",
    "collect_table_spans",
    "load_registry",
    "main",
    "tables_for_layout",
    "verify_rom_entry_invariants",
]


def build_json_tables(  # noqa: PLR0913
    rom_name: str,
    image: romkit.Image,
    *,
    existing_spans: Sequence[tuple[int, int, str]],
    lt_ctx: dict[str, Any] | None,
    next_id: Callable[[int, str], str],
    layout_id: str | None = None,
    strict_descriptions: bool = True,
    registry: StockCalibrationRegistry | None = None,
) -> list[dict[str, Any]]:
    """Build verified stock calibration JSON table entries for ``rom_name``."""
    reg = load_registry() if registry is None else registry
    resolved_layout = (
        layout_id
        if layout_id is not None
        else build_rom_defs_sharding.load_rom_layout_map().get(rom_name)
    )
    if resolved_layout is None or resolved_layout not in reg.by_layout:
        raise StockCalibrationError(
            f"{rom_name}: layout {resolved_layout!r} absent from stock calibrations registry"
        )
    axis_ctx = _AxisBuildCtx(
        rom_name=rom_name,
        image=image,
        writable=editor_ranges.writable_ranges(rom_name),
        strict_descriptions=strict_descriptions,
    )
    occupied = list(existing_spans)
    data = image.data
    entries: list[dict[str, Any]] = []

    for spec in reg.by_layout[resolved_layout]:
        addr = spec.addr[resolved_layout]
        byte_len = spec.byte_len
        hit = _span_overlaps(occupied, addr, addr + byte_len)
        if hit is not None:
            raise StockCalibrationError(
                f"{rom_name} ({resolved_layout}): {spec.table_id} at 0x{addr:05X} "
                f"({byte_len}B) overlaps {hit}"
            )
        mirror = spec.mirror_addr.get(resolved_layout)
        if mirror is not None:
            if data[addr : addr + byte_len] != data[mirror : mirror + byte_len]:
                raise StockCalibrationError(
                    f"{rom_name} ({resolved_layout}): mirror mismatch for {spec.table_id} "
                    f"(0x{addr:05X} != 0x{mirror:05X}, {byte_len} bytes)"
                )
            mhit = _span_overlaps(occupied, mirror, mirror + byte_len)
            if mhit is not None:
                raise StockCalibrationError(
                    f"{rom_name} ({resolved_layout}): {spec.table_id} mirror at 0x{mirror:05X} "
                    f"({byte_len}B) overlaps {mhit}"
                )
        x_axis = _build_axis_json(
            spec.x_axis,
            ctx=axis_ctx,
            axis_addr=spec.x_axis_addr.get(resolved_layout),
            axis_mirror=spec.x_axis_mirror_addr.get(resolved_layout),
        )
        y_axis = _build_axis_json(
            spec.y_axis,
            ctx=axis_ctx,
            axis_addr=spec.y_axis_addr.get(resolved_layout),
            axis_mirror=spec.y_axis_mirror_addr.get(resolved_layout),
        )
        entry: dict[str, Any] = {
            "id": next_id(addr, spec.name),
            "type": spec.table_type,
            "name": spec.name,
            "category": _normalize_category(spec.category),
            "description": calibrator_descriptions.table_description(
                spec.name, strict=strict_descriptions
            ),
            "address": addr,
            "storage_type": spec.storage_type,
            "endian": "big",
            "size_x": spec.size_x,
            "size_y": spec.size_y,
            "bit_mask": None,
            "scaling": _build_scaling(
                spec.units,
                spec.expression,
                spec.to_raw,
                spec.scale_conf,
                spec.fmt,
                spec.fine,
                spec.coarse,
            ),
            "x_axis": x_axis,
            "y_axis": y_axis,
            "states": None,
            "bits": None,
        }
        if mirror is not None and mirror != addr:
            entry["mirrors"] = [mirror]
        if lt_ctx is not None:
            entry["live_tuning"] = _live_table_meta("flash_only")
        occupied.append((addr, addr + byte_len, spec.name))
        if mirror is not None and mirror != addr:
            occupied.append((mirror, mirror + byte_len, f"{spec.name} [mirror]"))
        entries.append(entry)
    return entries


def check_all_roms() -> tuple[int, int, int, int]:
    """Validate stock calibration registry, mirrors, bounds, and VMAX safety on all active ROMs."""
    reg = load_registry()
    rom_to_layout = build_rom_defs_sharding.load_rom_layout_map()
    active_roms = sorted(
        str(row["rom"])
        for row in romkit.registry()
        if bool(row.get("rom")) and ((row.get("stage") or "").strip() or "active") != "parked"
    )
    active_layouts = {rom_to_layout[rom] for rom in active_roms}
    if set(reg.by_layout) != active_layouts:
        raise StockCalibrationError(
            f"stock calibration layouts {sorted(reg.by_layout)} != "
            f"active layouts {sorted(active_layouts)}"
        )

    vmax_cut = reg.by_id["vmax_fuel_cut_speed"]
    vmax_restore = reg.by_id["vmax_fuel_restore_speed"]
    for rom in active_roms:
        lid = rom_to_layout[rom]
        img = romkit.load(rom)
        entries = build_json_tables(
            rom,
            img,
            existing_spans=(),
            lt_ctx=None,
            next_id=lambda addr, name: f"0x{addr:05X}:{name}",
            layout_id=lid,
            strict_descriptions=True,
            registry=reg,
        )
        editor_ranges.require_json_coverage(rom, {"tables": entries})
        cut_val = img.data[vmax_cut.addr[lid]]
        restore_val = img.data[vmax_restore.addr[lid]]
        if not restore_val < cut_val:
            raise StockCalibrationError(
                f"{rom} ({lid}): VMAX stock restore ({restore_val * 2} km/h) "
                f">= cut ({cut_val * 2} km/h)"
            )

    total_mirrors = sum(len(spec.mirror_addr) for spec in reg.tables)
    return len(reg.by_layout), len(active_roms), len(reg.tables), total_mirrors


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate 34-layout stock calibrations and DBW mirrors across all active ROMs",
    )
    parser.parse_args(argv)
    try:
        layouts, roms, tables, mirrors = check_all_roms()
    except (StockCalibrationError, KeyError, OSError, ValueError) as error:
        print(f"stock calibrations: {error}", file=sys.stderr)
        return 1
    print(
        f"status=PASS layouts={layouts} active_roms={roms} "
        f"logical_tables={tables} mirror_pairs={mirrors}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
