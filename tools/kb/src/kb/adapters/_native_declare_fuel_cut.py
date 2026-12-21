"""Fuel-cut declaration helpers for `kb.adapters.native`."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kb import repo, sites
from kb.adapters._native_core import (
    BINDINGS,
    BITS,
    FUEL_CUT_DATA,
    FUEL_CUT_KEYS,
    FUEL_CUT_SYMBOLS,
    BindingPending,
    PendingEntry,
    census_call,
    format_location,
    int_field,
    iter_targets,
    read_image,
    read_values,
    stash_pending,
    str_field,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from kb.model import Builder, SymbolKey


@dataclass(frozen=True)
class _FuelCutCtx:
    b: Builder
    root: Path
    src: str
    catalog: Mapping[str, repo.Image]
    pending: list[PendingEntry]
    signatures: dict[str, dict[int, tuple[int, str]]]


@dataclass(frozen=True)
class _TargetRow:
    rom: str
    layout: str
    subject: str
    target: Mapping[str, object]


def _expand_fuel_cut_targets(
    b: Builder,
    src: str,
    document: Mapping[str, object],
) -> dict[str, object]:
    """Resolve single-hop `inherits` fuel-cut targets against their standalone base."""
    raw = document.get("target", {})
    if not isinstance(raw, dict):
        return {"schema_version": document.get("schema_version"), "target": {}}
    expanded: dict[str, object] = {}
    for rom, target in raw.items():
        if not isinstance(target, dict) or "inherits" not in target:
            expanded[rom] = target
            continue
        subject = f"target.{rom}"
        base_rom = target.get("inherits")
        base = raw.get(base_rom) if isinstance(base_rom, str) else None
        if base_rom == rom or not isinstance(base, dict) or "inherits" in base:
            b.issue(
                "schema", src, f"{subject}.inherits", f"invalid single-hop base target {base_rom!r}"
            )
            continue
        expanded[rom] = {
            **base,
            **{k: v for k, v in target.items() if k != "inherits"},
        }
    return {"schema_version": document.get("schema_version"), "target": expanded}


def _declare_fuel_cut_symbols(
    fc: _FuelCutCtx,
    row: _TargetRow,
) -> dict[str, SymbolKey]:
    keys: dict[str, SymbolKey] = {}
    for name, expected_kind in FUEL_CUT_SYMBOLS:
        address = int_field(row.target, name)
        resolved_kind = expected_kind or fc.b.data_kind(row.layout, address)
        if resolved_kind is None:
            fc.b.issue(
                "symbols",
                fc.src,
                f"{row.subject}.{name}",
                "an address outside RAM and the peripherals",
            )
            continue
        keys[name] = fc.b.symbol(
            row.layout, resolved_kind, address, fc.src, group=(resolved_kind, "fuel-cut", name)
        )
    return keys


def _verify_fuel_cut_function(fc: _FuelCutCtx, row: _TargetRow, *, has_l0: bool) -> None:
    fn_addr = int_field(row.target, "function_address")
    fn_size = int_field(row.target, "function_size")
    fn_sha = str_field(row.target, "function_sha256")
    if has_l0:
        if row.layout not in fc.signatures:
            fc.signatures[row.layout] = repo.signatures(row.layout, fc.root)
        if fc.signatures[row.layout].get(fn_addr) != (fn_size, fn_sha):
            fc.b.issue(
                "audit",
                fc.src,
                row.subject,
                "function_size and function_sha256 disagree with "
                f"l0/{row.layout}/function_signatures.csv",
            )
        return
    image = fc.catalog.get(row.rom)
    if image is None:
        return
    data = read_image(image.path)
    fn_end = fn_addr + fn_size
    if fn_end > len(data) or hashlib.sha256(data[fn_addr:fn_end]).hexdigest() != fn_sha:
        fc.b.issue(
            "audit",
            fc.src,
            row.subject,
            f"function_size and function_sha256 disagree with the stock binary of {row.rom}",
        )


def _declare_fuel_cut_bits(
    fc: _FuelCutCtx,
    row: _TargetRow,
    keys: Mapping[str, SymbolKey],
) -> None:
    bits: list[dict[str, object]] = []
    for name, bit in BITS:
        mask = int_field(row.target, name)
        if mask <= 0 or mask & (mask - 1):
            fc.b.issue(
                "schema", fc.src, f"{row.subject}.{name}", f"mask {mask:#x} holds no single bit"
            )
            continue
        entry: dict[str, object] = {"bit": mask.bit_length() - 1, "name": bit}
        if bit == "armed" and "state_armed_address" in row.target:
            entry["offset"] = int_field(row.target, "state_armed_address") - int_field(
                row.target, "state_address"
            )
        bits.append(entry)
    if "state_address" in keys and bits:
        fc.b.keys(
            keys["state_address"],
            {"bit": sorted(bits, key=lambda item: int_field(item, "bit"))},
            fc.src,
        )


def _declare_fuel_cut_body_refs(
    fc: _FuelCutCtx,
    row: _TargetRow,
    keys: Mapping[str, SymbolKey],
    function: SymbolKey,
    *,
    has_l0: bool,
) -> None:
    if has_l0:
        body = sites.bodies(row.layout, fc.root).get(function.address, ())
        found = sites.references(row.layout, fc.root)
        for name, key in keys.items():
            if key.kind == "fn":
                continue
            reference = next((site for site in body if key.address in found.get(site, ())), None)
            if reference is None:
                fc.b.issue(
                    "references",
                    fc.src,
                    f"{row.subject}.{name}",
                    f"the function body holds no reference to {key.address:08x}",
                )
                continue
            fc.b.symbol(
                row.layout,
                key.kind,
                key.address,
                fc.src,
                evidence=[
                    {
                        "kind": "l0",
                        "supports": "identity",
                        "at": format_location(row.layout, reference),
                    }
                ],
            )
    if "curves_address" in keys and "axis_address" in keys:
        curves, axis = keys["curves_address"], keys["axis_address"]
        item = census_call(row.layout, fc.root, {curves.address, axis.address}) if has_l0 else None
        if has_l0 and item is None:
            fc.b.issue(
                "references",
                fc.src,
                f"{row.subject}.axis_address",
                f"no census call of {row.layout} passes the curves and the axis",
            )
        fc.b.link(
            curves,
            "axis",
            axis,
            fc.src,
            props={"slot": "x"},
            evidence=[item] if item is not None else None,
        )


def _declare_data(
    fc: _FuelCutCtx,
    row: _TargetRow,
    keys: Mapping[str, SymbolKey],
) -> None:
    """The geometry of the fuel-cut data from the number of their values,
    which must equal the image bytes."""
    axis_values = row.target["axis_values"]
    curve_values = row.target["curve_values"]
    caps_values = row.target["caps_values"]
    if not isinstance(axis_values, list) or not isinstance(curve_values, list):
        return
    points = len(axis_values)
    if not points or len(curve_values) % points:
        fc.b.issue(
            "schema",
            fc.src,
            f"{row.subject}.curve_values",
            "the curve values fill no whole number of rows over the axis",
        )
        return
    caps_len = len(caps_values) if isinstance(caps_values, list) else 0
    geometry: dict[str, dict[str, int]] = {
        "axis_address": {"points": points},
        "caps_address": {"cols": caps_len, "rows": 1},
        "curves_address": {"cols": points, "rows": len(curve_values) // points},
        "delay_calibration_address": {"cols": 1, "rows": 1},
    }
    image = fc.catalog.get(row.rom)
    for name, values_key, storage in FUEL_CUT_DATA:
        raw_val = row.target[values_key]
        stated = raw_val if isinstance(raw_val, list) else [raw_val]
        if (
            image is not None
            and read_values(
                read_image(image.path), int_field(row.target, name), storage, len(stated)
            )
            != stated
        ):
            fc.b.issue(
                "audit", fc.src, f"{row.subject}.{values_key}", "differs from the image bytes"
            )
        if name in keys:
            fc.b.keys(keys[name], {**geometry[name], "storage": storage}, fc.src)


def _declare_fuel_cut_target(fc: _FuelCutCtx, row: _TargetRow) -> None:
    keys = _declare_fuel_cut_symbols(fc, row)
    has_l0 = repo.has_l0(fc.b.layouts.get(row.layout))
    _verify_fuel_cut_function(fc, row, has_l0=has_l0)
    _declare_fuel_cut_bits(fc, row, keys)
    function = keys["function_address"]
    site = int_field(row.target, "predicate_call_site")
    coordinator_addr = int_field(row.target, "coordinator_address")
    if site != coordinator_addr + 2 * int_field(row.target, "predicate_instruction_ordinal"):
        fc.b.issue(
            "schema",
            fc.src,
            f"{row.subject}.predicate_call_site",
            "the call site is not "
            "predicate_instruction_ordinal instructions from the coordinator entry",
        )
    fc.b.symbol(
        row.layout,
        "fn",
        function.address,
        fc.src,
        evidence=[
            {
                "kind": "l0",
                "supports": "identity",
                "at": format_location(row.layout, site),
                "value": row.target["coordinator_predicate_ordinal"],
                "note": row.target["evidence"],
            }
        ],
    )
    fc.b.symbol(
        row.layout,
        "fn",
        coordinator_addr,
        fc.src,
        evidence=[
            {
                "kind": "rom-bytes",
                "supports": "identity",
                "at": format_location(
                    row.layout, int_field(row.target, "coordinator_pointer_site")
                ),
                "value": f"{coordinator_addr:08x}",
            }
        ],
    )
    _declare_data(fc, row, keys)
    _declare_fuel_cut_body_refs(fc, row, keys, function, has_l0=has_l0)
    for name, kinds in BINDINGS.items():
        raw_bindings = row.target.get(name, ())
        if not isinstance(raw_bindings, (list, tuple)):
            continue
        for binding in raw_bindings:
            if not isinstance(binding, dict):
                continue
            item = {
                "kind": "l0",
                "supports": "identity",
                "at": format_location(row.layout, int_field(binding, "site")),
            }
            fc.pending.append(
                BindingPending(
                    row.layout, int_field(binding, "target"), kinds, function, item, fc.src
                )
            )


def declare_fuel_cut(
    b: Builder,
    root: Path,
    document: Mapping[str, object],
    src: str,
    catalog: Mapping[str, repo.Image],
) -> None:
    fc = _FuelCutCtx(
        b=b,
        root=root,
        src=src,
        catalog=catalog,
        pending=stash_pending(b),
        signatures={},
    )
    expanded = _expand_fuel_cut_targets(b, src, document)
    evidence: dict[str, object] = {}
    for rom, layout, target in iter_targets(b, src, expanded, catalog, FUEL_CUT_KEYS):
        subject = f"target.{rom}"
        if evidence.setdefault(layout, target["evidence"]) != target["evidence"]:
            b.issue(
                "schema",
                src,
                f"{subject}.evidence",
                "the targets of one layout state different evidence texts",
            )
        _declare_fuel_cut_target(fc, _TargetRow(rom, layout, subject, target))
