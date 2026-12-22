"""Common-definition projection for the 7MFKAVN86 five-slot runtime.

The input maps remain graph-backed canonical facts. This module clones only
their storage addresses and tuner presentation for the slot copies declared by
``patches/map_switching/map-switching-layout.toml``. ``definition_model.py`` places the projection
inside each target-specific editor definition model. Slot numbers are added to names;
each copy remains in the canonical functional category. This module does not
write artifacts.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from patches.map_switching.map_switching_layout import Family, Layout, load_layout


@dataclass(frozen=True)
class DefinitionProjection:
    maps: dict[str, dict[str, Any]]
    overrides: dict[str, Any]
    switchable_addresses: frozenset[str]
    slot_table_count: int
    slot_masked_view_count: int

    @property
    def slot_editor_view_count(self) -> int:
        return self.slot_table_count + self.slot_masked_view_count


def address_key(address: int) -> str:
    return f"{address:08x}"


def slot_name(slot: int, name: str) -> str:
    return f"Map {slot} - {name}"


def _resolve_layout(layout: Layout | None) -> Layout:
    if layout is not None:
        return layout
    loaded = load_layout()
    if not isinstance(loaded, Layout):
        raise TypeError("map_switching_layout.load_layout() did not return a Layout")
    return loaded


def _masked_view_entries(overrides: dict[str, Any]) -> list[dict[str, Any]]:
    entries = overrides.get("masked_view", [])
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        raise TypeError("masked_view must be a table or an array of tables")
    return entries


def _validate_family_model(
    family: Family,
    calibration: dict[str, Any],
    presentation: dict[str, Any],
) -> None:
    if calibration.get("addr") != address_key(family.canonical_address):
        raise ValueError(f"{family.key}: canonical map address differs")
    if calibration.get("storagetype") != family.storage_type:
        raise ValueError(f"{family.key}: storage type differs from the manifest")
    width = calibration.get("width")
    height = calibration.get("height") or 1
    if width != family.width or height != family.height:
        raise ValueError(
            f"{family.key}: graph geometry {width}x{height} differs from "
            f"manifest geometry {family.width}x{family.height}"
        )
    if not presentation.get("name") or not presentation.get("category"):
        raise ValueError(f"{family.key}: canonical presentation needs name and category")
    if not presentation.get("emit", False):
        raise ValueError(f"{family.key}: canonical table is not enabled for definitions")


def _project_slot_tables(
    canonical_to_family: dict[str, Family],
    maps: dict[str, dict[str, Any]],
    overrides: dict[str, Any],
    projected_maps: dict[str, dict[str, Any]],
    table_overrides: dict[str, Any],
) -> None:
    for canonical, family in canonical_to_family.items():
        calibration = maps.get(canonical)
        presentation = overrides.get("table", {}).get(canonical)
        if calibration is None:
            raise ValueError(f"{family.key}: canonical map is absent")
        if presentation is None:
            raise ValueError(f"{family.key}: presentation override is absent")
        _validate_family_model(family, calibration, presentation)

        for slot, address in enumerate(family.all_slot_addresses, 1):
            target = address_key(address)
            projected = deepcopy(calibration)
            projected["addr"] = target
            projected["map_switching_source"] = canonical
            projected["map_switching_slot"] = slot
            projected_maps[target] = projected

            slot_presentation = deepcopy(presentation)
            slot_presentation["name"] = slot_name(slot, presentation["name"])
            slot_presentation["category"] = presentation["category"]
            slot_presentation["emit"] = True
            slot_presentation["order"] = slot * 100000 + presentation.get("order", 0)
            table_overrides[target] = slot_presentation


def _project_masked_views(
    canonical_to_family: dict[str, Family],
    overrides: dict[str, Any],
    projected_overrides: dict[str, Any],
) -> int:
    projected_views: list[dict[str, Any]] = []
    slot_masked_view_count = 0
    for view in _masked_view_entries(overrides):
        source = str(view.get("source", "")).lower()
        family = canonical_to_family.get(source)
        if family is None:
            projected_views.append(deepcopy(view))
            continue
        for slot, address in enumerate(family.all_slot_addresses, 1):
            projected_view = deepcopy(view)
            projected_view["source"] = address_key(address)
            projected_view["name"] = slot_name(slot, view["name"])
            projected_view["category"] = view["category"]
            projected_views.append(projected_view)
            slot_masked_view_count += 1
    if projected_views:
        projected_overrides["masked_view"] = projected_views
    elif "masked_view" in projected_overrides:
        projected_overrides["masked_view"] = []
    return slot_masked_view_count


def project_definition_model(
    maps: dict[str, dict[str, Any]],
    overrides: dict[str, Any],
    layout: Layout | None = None,
) -> DefinitionProjection:
    """Project canonical maps and presentation into five storage slots.

    Global maps, axes, switches, checksum declarations, and ROM identification
    remain unchanged. The caller supplies the target-specific identity after
    selecting the shared exact-code layout.
    """
    resolved_layout = _resolve_layout(layout)
    projected_maps = deepcopy(maps)
    projected_overrides = deepcopy(overrides)
    table_overrides = projected_overrides.get("table")
    if not isinstance(table_overrides, dict):
        raise TypeError("definition overrides must contain a table mapping")

    canonical_to_family = {
        address_key(family.canonical_address): family for family in resolved_layout.families
    }
    switchable_addresses = {
        address_key(address)
        for family in resolved_layout.families
        for address in family.all_slot_addresses
    }
    copy_addresses = switchable_addresses - set(canonical_to_family)
    collisions = copy_addresses & set(projected_maps)
    if collisions:
        raise ValueError(
            "slot storage collides with canonical graph maps: " + ", ".join(sorted(collisions))
        )

    _project_slot_tables(canonical_to_family, maps, overrides, projected_maps, table_overrides)
    slot_masked_view_count = _project_masked_views(
        canonical_to_family, overrides, projected_overrides
    )

    projection = DefinitionProjection(
        maps=projected_maps,
        overrides=projected_overrides,
        switchable_addresses=frozenset(switchable_addresses),
        slot_table_count=len(resolved_layout.families) * resolved_layout.slot_count,
        slot_masked_view_count=slot_masked_view_count,
    )
    validate_projection(projection, maps, overrides, resolved_layout)
    return projection


def _validate_global_preservation(
    projection: DefinitionProjection,
    source_maps: dict[str, dict[str, Any]],
    source_overrides: dict[str, Any],
    canonical: set[str],
) -> None:
    for address, calibration in source_maps.items():
        if address not in canonical and projection.maps.get(address) != calibration:
            raise ValueError(f"global map {address} changed during projection")
    for address, presentation in source_overrides.get("table", {}).items():
        if address not in canonical and projection.overrides["table"].get(address) != presentation:
            raise ValueError(f"global presentation {address} changed during projection")


def _validate_slot_entries(
    projection: DefinitionProjection,
    source_overrides: dict[str, Any],
    layout: Layout,
) -> None:
    for family in layout.families:
        source = address_key(family.canonical_address)
        source_category = source_overrides["table"][source]["category"]
        for slot, address in enumerate(family.all_slot_addresses, 1):
            target = address_key(address)
            calibration = projection.maps[target]
            presentation = projection.overrides["table"][target]
            if calibration["map_switching_source"] != source:
                raise ValueError(f"{target}: projection source differs")
            if calibration["map_switching_slot"] != slot:
                raise ValueError(f"{target}: projection slot differs")
            if not presentation["name"].startswith(f"Map {slot} - "):
                raise ValueError(f"{target}: slot is absent from table name")
            if presentation["category"] != source_category:
                raise ValueError(f"{target}: slot category differs from canonical table")


def validate_projection(
    projection: DefinitionProjection,
    source_maps: dict[str, dict[str, Any]],
    source_overrides: dict[str, Any],
    layout: Layout | None = None,
) -> DefinitionProjection:
    """Validate cardinality, addresses, and preservation of global objects."""
    resolved_layout = _resolve_layout(layout)
    expected_addresses = {
        address_key(address)
        for family in resolved_layout.families
        for address in family.all_slot_addresses
    }
    if projection.switchable_addresses != expected_addresses:
        raise ValueError("definition projection address set differs from layout")
    if projection.slot_table_count != len(expected_addresses):
        raise ValueError("definition projection has the wrong slot table count")

    for address in expected_addresses:
        if address not in projection.maps:
            raise ValueError(f"projected map {address} is absent")
        if address not in projection.overrides["table"]:
            raise ValueError(f"projected presentation {address} is absent")

    canonical = {address_key(family.canonical_address) for family in resolved_layout.families}
    _validate_global_preservation(projection, source_maps, source_overrides, canonical)
    _validate_slot_entries(projection, source_overrides, resolved_layout)
    return projection
