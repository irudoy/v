"""Fuel-cut projection and shared symbol lookup helpers for `kb.adapters.native`."""

from __future__ import annotations

import hashlib
import sys
from typing import TYPE_CHECKING

from kb import match, repo
from kb.adapters._native_core import (
    BINDINGS,
    FUEL_CUT,
    FUEL_CUT_DATA,
    FUEL_CUT_VALUE_KEYS,
    SCHEMA_VERSIONS,
    ImageLike,
    native_targets,
    read_image,
    read_values,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kb.model import Meaning, Model, Symbol

# The meaning of the symbol at each fuel-cut key; the axis is the x axis of
# the curves.
FUEL_CUT_MEANINGS = (
    ("function_address", "rev_fuel_cut_state_machine/fn"),
    ("coordinator_address", "fuel_cut_coordinator/fn"),
    ("selector_address", "rev_fuel_cut_selector/ram"),
    ("rpm_address", "rpm/ram"),
    ("state_address", "rev_fuel_cut_state/ram"),
    ("delay_address", "rev_fuel_cut_delay/ram"),
    ("delay_calibration_address", "rev_limit_fuel_cut_delay_calibration/tbl"),
    ("caps_address", "rev_limit_fuel_cut_caps/tbl"),
    ("curves_address", "rev_limit_fuel_cut_curves/tbl"),
)


def targets(
    model: Model,
    roms: Sequence[str] | None = None,
) -> list[tuple[str, str, repo.Image]]:
    """(ROM, layout, image) of each target image of the table registry, or of
    the images that `roms` names."""
    root = getattr(model, "root", repo.ROOT)
    selected = native_targets(root).table_targets(root) if roms is None else roms
    catalog = repo.images(root)
    layout_of = {rom: layout.id for layout in model.layouts.values() for rom in layout.images}
    return [(rom, layout_of[rom], catalog[rom]) for rom in selected]


def resolve_targets(
    model: Model,
    roms: Sequence[str] | None = None,
) -> list[tuple[str, str, ImageLike]]:
    native_mod = sys.modules.get("kb.adapters.native")
    override = native_mod.__dict__.get("targets") if native_mod is not None else None
    if callable(override) and override is not targets:
        raw = override(model) if roms is None else override(model, roms)
        if not isinstance(raw, list):
            raise TypeError("overridden native.targets must return a list")
        resolved: list[tuple[str, str, ImageLike]] = []
        for item in raw:
            if (
                not isinstance(item, tuple)
                or len(item) != 3
                or not isinstance(item[0], str)
                or not isinstance(item[1], str)
                or not isinstance(item[2], ImageLike)
            ):
                raise TypeError(f"invalid overridden target entry {item!r}")
            resolved.append((item[0], item[1], item[2]))
        return resolved
    return list(targets(model, roms))


def _site(item: Mapping[str, object], layout: str) -> int | None:
    """The address of an evidence item on a layout, or None elsewhere."""
    at = item.get("at")
    if not isinstance(at, str) or not at.startswith(f"{layout}:"):
        return None
    return int(at.split(":", 1)[1], 16)


def _bin_reader_donors(symbol: Symbol) -> list[str]:
    """Donor layout ids referenced by `bin-reader` homology evidence on `symbol`."""
    donors: list[str] = []
    for item in symbol.evidence:
        if item.get("kind") != "bin-reader":
            continue
        loc = match.location(item.get("to"))
        if loc is not None and loc[0] not in donors:
            donors.append(loc[0])
    return donors


def _axis(
    meaning: Meaning,
    layout: str,
    slot: str,
    subject: str,
    model: object = None,
) -> Symbol | None:
    """The axis symbol of a slot on a layout, or None."""
    _ = model
    found = [
        link.to.symbols[layout]
        for link in meaning.links
        if link.type == "axis"
        and link.slot == slot
        and layout in link.stated
        and layout in link.to.symbols
    ]
    if not found:
        symbol = meaning.symbols.get(layout)
        if symbol is not None:
            for donor in _bin_reader_donors(symbol):
                found = [
                    link.to.symbols[layout]
                    for link in meaning.links
                    if link.type == "axis"
                    and link.slot == slot
                    and donor in link.stated
                    and layout in link.to.symbols
                ]
                if found:
                    break
    if len(found) > 1:
        raise repo.KbError(f"{subject}: {len(found)} axes of slot {slot} on {layout}", code=3)
    return found[0] if found else None


def _fuel_cut_symbols(
    model: Model,
    by_key: Mapping[str, Meaning],
    layout: str,
    subject: str,
) -> dict[str, Symbol]:
    found: dict[str, Symbol] = {}
    for name, key in FUEL_CUT_MEANINGS:
        meaning = by_key.get(key)
        symbol = meaning.symbols.get(layout) if meaning is not None else None
        if symbol is None:
            raise repo.KbError(f"{subject}: {key} has no symbol on {layout}", code=3)
        found[name] = symbol
    curves_meaning = found["curves_address"].meaning
    axis = _axis(curves_meaning, layout, "x", subject, model=model) if curves_meaning else None
    if axis is None:
        raise repo.KbError(f"{subject}: the curves have no x axis on {layout}", code=3)
    found["axis_address"] = axis
    return found


def _fuel_cut_call_and_word(
    function: Symbol,
    coordinator: Symbol,
    layout: str,
    subject: str,
    *,
    has_l0: bool,
) -> tuple[Mapping[str, object], Mapping[str, object]]:
    calls = [
        item
        for item in function.evidence
        if item.get("kind") == "l0"
        and isinstance(item.get("value"), int)
        and _site(item, layout) is not None
    ]
    if not calls and not has_l0:
        calls = [
            item
            for item in function.evidence
            if item.get("kind") == "rom-bytes"
            and item.get("key") == "predicate_call"
            and isinstance(item.get("count"), int)
            and _site(item, layout) is not None
        ]
    words = [
        item
        for item in coordinator.evidence
        if item.get("kind") == "rom-bytes"
        and item.get("value") == f"{coordinator.address:08x}"
        and _site(item, layout) is not None
    ]
    if len(calls) != 1 or len(words) != 1:
        raise repo.KbError(
            f"{subject}: {len(calls)} predicate calls and {len(words)} "
            "scheduler words on the layout",
            code=3,
        )
    return calls[0], words[0]


def _fuel_cut_signature(
    model: Model,
    function: Symbol,
    layout: str,
    data: bytes,
    subject: str,
) -> tuple[int, str]:
    root = getattr(model, "root", repo.ROOT)
    if repo.has_l0(model.layouts.get(layout)):
        return repo.signatures(layout, root)[function.address]
    matches = [
        item
        for item in function.evidence
        if (
            item.get("kind") == "byte-identical"
            or (item.get("kind") == "masked-match" and item.get("sha256"))
        )
        and _site(item, layout) == function.address
    ]
    if len(matches) != 1:
        raise repo.KbError(
            f"{subject}: non-L0 fuel-cut function needs one byte-identical or "
            "hashed masked-match donor evidence",
            code=3,
        )
    donor_loc = match.location(matches[0]["to"])
    if donor_loc is None:
        raise repo.KbError(f"{subject}: invalid donor location", code=3)
    donor_layout, donor_addr = donor_loc
    donor_size, donor_digest = repo.signatures(donor_layout, root)[donor_addr]
    match_val = matches[0].get("value")
    raw_size = match_val.get("size", donor_size) if isinstance(match_val, dict) else donor_size
    raw_digest = (
        donor_digest if matches[0].get("kind") == "byte-identical" else matches[0]["sha256"]
    )
    if not isinstance(raw_size, int) or not isinstance(raw_digest, str):
        raise repo.KbError(f"{subject}: invalid function size or digest in donor evidence", code=3)
    actual_digest = hashlib.sha256(data[function.address : function.address + raw_size]).hexdigest()
    if actual_digest != raw_digest:
        raise repo.KbError(
            f"{subject}: function bytes at {function.address:08x} differ from expected digest",
            code=3,
        )
    return raw_size, raw_digest


def _compact_fuel_cut_target(
    canonical: str,
    base: Mapping[str, object],
    target: dict[str, object],
) -> dict[str, object]:
    static_keys = set(target) - {"stock_sha256"} - FUEL_CUT_VALUE_KEYS
    base_static_keys = set(base) - {"stock_sha256"} - FUEL_CUT_VALUE_KEYS
    if static_keys != base_static_keys or any(target[k] != base[k] for k in static_keys):
        return target
    compact: dict[str, object] = {"inherits": canonical, "stock_sha256": target["stock_sha256"]}
    for key in (
        "delay_calibration_value",
        "axis_values",
        "caps_values",
        "curve_values",
    ):
        if target[key] != base[key]:
            compact[key] = target[key]
    return compact


def fuel_cut_document(model: Model) -> dict[str, object]:
    """The document of `defs/registries/vq37-native-fuel-cut.toml`: for each target, the
    fuel-cut symbols of its layout, the call and the scheduler word from their
    evidence, the values from the image, and the pointer bindings from the
    evidence of the reader links to the predicate function. Exact-code siblings
    matching their layout canonical emit compact single-hop `inherits` entries."""
    by_key = {meaning.key: meaning for meaning in model.meanings}
    layout_canonical = {
        layout.id: getattr(layout, "image", layout.images[0]) for layout in model.layouts.values()
    }
    full_targets: dict[str, dict[str, object]] = {}
    root = getattr(model, "root", repo.ROOT)
    fc_roms = native_targets(root).fuel_cut_targets(root)
    for rom, layout, image in resolve_targets(model, fc_roms):
        subject = f"target.{rom}"
        found = _fuel_cut_symbols(model, by_key, layout, subject)
        function, coordinator = found["function_address"], found["coordinator_address"]
        has_l0 = repo.has_l0(model.layouts.get(layout))
        call, word = _fuel_cut_call_and_word(function, coordinator, layout, subject, has_l0=has_l0)
        site = _site(call, layout)
        word_site = _site(word, layout)
        if site is None or word_site is None:
            raise repo.KbError(f"{subject}: missing call or scheduler word site", code=3)
        data = read_image(image.path)
        size, digest = _fuel_cut_signature(model, function, layout, data, subject)
        bit_items = {item["name"]: item for item in found["state_address"].value("bit")}
        masks = {name: 1 << item["bit"] for name, item in bit_items.items()}
        armed_offset = bit_items.get("armed", {}).get("offset", 0)
        values: dict[str, list[int]] = {}
        for name, key, _ in FUEL_CUT_DATA:
            symbol = found[name]
            count = (
                symbol.value("points")
                if symbol.kind == "axis"
                else symbol.value("cols") * symbol.value("rows")
            )
            values[key] = read_values(data, symbol.address, symbol.value("storage"), count)
        ordinal = call["count"] if call.get("kind") == "rom-bytes" else call["value"]
        target: dict[str, object] = {
            "stock_sha256": image.sha256,
            "function_size": size,
            "function_sha256": digest,
            "coordinator_pointer_site": word_site,
            "coordinator_predicate_ordinal": ordinal,
            "predicate_call_site": site,
            "predicate_instruction_ordinal": (site - coordinator.address) // 2,
            "state_active_mask": masks["active"],
            "state_armed_mask": masks["armed"],
            **{name: symbol.address for name, symbol in found.items()},
            **(
                {"state_armed_address": found["state_address"].address + armed_offset}
                if armed_offset
                else {}
            ),
            **values,
            "delay_calibration_value": values["delay_calibration_value"][0],
            **_function_bindings(model, function, layout, data),
            "evidence": call["note"],
        }
        canonical = layout_canonical[layout]
        if (
            rom != canonical
            and canonical in full_targets
            and "inherits" not in full_targets[canonical]
        ):
            target = _compact_fuel_cut_target(canonical, full_targets[canonical], target)
        full_targets[rom] = target
    return {"schema_version": SCHEMA_VERSIONS[FUEL_CUT], "target": full_targets}


def _function_bindings(
    model: Model,
    function: Symbol,
    layout: str,
    data: bytes | bytearray,
) -> dict[str, list[dict[str, int]]]:
    """The pointer bindings of the predicate function on a layout: the evidence
    of the reader links to its meaning without a role, by site. A ROM pointer
    takes its target from the stock word at the site, which may address a row
    inside the storage of the owner."""
    found: dict[str, list[dict[str, int]]] = {name: [] for name in BINDINGS}
    for link in model.links:
        if link.type != "reader" or link.to is not function.meaning or link.roles:
            continue
        group = next(name for name, kinds in BINDINGS.items() if link.owner.kind in kinds)
        for item in link.evidence:
            site = _site(item, layout)
            if site is None:
                continue
            symbol = link.owner.symbols[layout]
            target = symbol.address
            if group == "pointer_bindings":
                target = int.from_bytes(data[site : site + 4], "big")
                size = match.storage_size(symbol) or 1
                if not symbol.address <= target < symbol.address + size:
                    raise repo.KbError(
                        f"the word {target:08x} at {layout}:{site:08x} lies "
                        f"outside the storage of {link.owner.key}",
                        code=3,
                    )
            found[group].append({"site": site, "target": target})
    return {name: sorted(items, key=lambda item: item["site"]) for name, items in found.items()}
