#!/usr/bin/env python3
"""Single source of truth for layout-level native table and fuel-cut target sets.

Targets are declared by layout slug rather than per-ROM sibling lists and
expanded dynamically from ``rom-images/homology.toml`` intersected with active
ROM entries in ``rom-images/roms.csv`` (canonical image first, then sorted
exact-code siblings). Uses only the Python standard library so firmware
verification containers can import it without ``kb`` installed.
"""

from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path
import tomllib


ROOT = Path(__file__).resolve().parents[2]
HOMOLOGY_PATH = ROOT / "rom-images" / "homology.toml"
ROMS_CSV_PATH = ROOT / "rom-images" / "roms.csv"

# Layout-level role-set families for defs/registries/vq37-native-tables.toml.
# Every layout within a family shares the same native table/axis role schema.
VQ37_LEGACY_LAYOUTS: tuple[str, ...] = (
    "jk78c",
    "1nd",
    "1me3b",
    "1bu4a",
    "jk71b",
    "jk75c",
)
VQ37_1EK7A_LAYOUTS: tuple[str, ...] = (
    "1ek7a",
    "1pn5a",
    "1ww3b",
    "1my2a",
    "1mh2a",
    "1nk6a",
    "ey00e",
    "jl26b",
    "3wj0c",
    "6wa0b",
    "6ga0b",
    "6gc0b",
    "6ge0c",
    "6gg0c",
)
SH7058_EOI_LAYOUTS: tuple[str, ...] = (
    "jk00c",
    "jk00d",
    "1ca4a",
    "1nb0a",
    "1bf0a",
    "1ba0a",
    "1cj0c",
    "1cj1b",
)
SH705828N_LAYOUTS: tuple[str, ...] = (
    "1nh0c",
    "1nh0d",
    "1nf2d",
    "1mb6a",
)

# Canonical rendering order for defs/registries/vq37-native-fuel-cut.toml.
FUEL_CUT_LAYOUTS: tuple[str, ...] = (
    "jk78c",
    "1nd",
    "1me3b",
    "1ek7a",
    "1pn5a",
    "1bu4a",
    "1ww3b",
    "1my2a",
    "1mh2a",
    "1nk6a",
    "ey00e",
    "jl26b",
    "3wj0c",
    "6wa0b",
    "6ga0b",
    "6gc0b",
    "6ge0c",
    "6gg0c",
    "jk71b",
    "jk75c",
)

# Canonical rendering order for defs/registries/vq37-native-tables.toml.
TABLE_LAYOUT_ORDER: tuple[str, ...] = (
    *FUEL_CUT_LAYOUTS,
    *SH7058_EOI_LAYOUTS,
    *SH705828N_LAYOUTS,
)

# Role-set families verified together by vq37_native_tables.load_registry().
TABLE_LAYOUT_FAMILIES: tuple[tuple[str, ...], ...] = (
    VQ37_LEGACY_LAYOUTS,
    VQ37_1EK7A_LAYOUTS,
    SH7058_EOI_LAYOUTS,
    SH705828N_LAYOUTS,
)


def _active_roms(roms_csv: Path) -> frozenset[str]:
    with roms_csv.open(newline="", encoding="utf-8") as handle:
        return frozenset(
            row["rom"].strip()
            for row in csv.DictReader(handle)
            if row.get("rom", "").strip() and row.get("stage", "").strip() == "active"
        )


@lru_cache(maxsize=8)
def _layout_members_cached(
    homology_path: Path,
    homology_mtime_ns: int,
    homology_size: int,
    roms_csv_path: Path,
    roms_mtime_ns: int,
    roms_size: int,
) -> dict[str, tuple[str, ...]]:
    del homology_mtime_ns, homology_size, roms_mtime_ns, roms_size
    active = _active_roms(roms_csv_path)
    doc = tomllib.loads(homology_path.read_text(encoding="utf-8"))
    members_by_layout: dict[str, tuple[str, ...]] = {}
    for family in doc.get("family", {}).values():
        layouts = family.get("layouts") or {}
        raw_members = [m for m in family.get("members", ()) if m in active]
        if len(layouts) == 1:
            layout_id, canonical = next(iter(layouts.items()))
            ordered = []
            if canonical in raw_members:
                ordered.append(canonical)
            ordered.extend(sorted(m for m in raw_members if m != canonical))
            members_by_layout[layout_id] = tuple(ordered)
        else:
            for layout_id, canonical in layouts.items():
                if canonical in active:
                    members_by_layout[layout_id] = (canonical,)
    return members_by_layout


def layout_members(root: Path = ROOT) -> dict[str, tuple[str, ...]]:
    """Return ``{layout_id: (canonical, *sorted_active_siblings)}`` from homology.toml."""
    homology = Path(root) / "rom-images" / "homology.toml"
    roms_csv = Path(root) / "rom-images" / "roms.csv"
    hst = homology.stat()
    rst = roms_csv.stat()
    return dict(
        _layout_members_cached(
            homology.resolve(),
            hst.st_mtime_ns,
            hst.st_size,
            roms_csv.resolve(),
            rst.st_mtime_ns,
            rst.st_size,
        )
    )


def expand_layouts(layouts: tuple[str, ...], root: Path = ROOT) -> tuple[str, ...]:
    """Expand layout slugs into deterministic active ROM names."""
    by_layout = layout_members(root)
    result: list[str] = []
    for layout_id in layouts:
        if layout_id not in by_layout:
            raise KeyError(
                f"native target layout {layout_id!r} not found in rom-images/homology.toml"
            )
        result.extend(by_layout[layout_id])
    return tuple(result)


def fuel_cut_targets(root: Path = ROOT) -> tuple[str, ...]:
    """Return all active VQ37 fuel-cut ROMs in canonical layout order."""
    return expand_layouts(FUEL_CUT_LAYOUTS, root)


def table_targets(root: Path = ROOT) -> tuple[str, ...]:
    """Return all active target-native table ROMs in canonical layout order."""
    return expand_layouts(TABLE_LAYOUT_ORDER, root)


def table_target_families(root: Path = ROOT) -> tuple[frozenset[str], ...]:
    """Return role-set target families expanded from TABLE_LAYOUT_FAMILIES."""
    return tuple(frozenset(expand_layouts(group, root)) for group in TABLE_LAYOUT_FAMILIES)
