"""Address-profile document projection helpers for `kb.adapters.profiles`."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from kb import match
from kb.adapters._profiles_core import (
    ADDRESS_KEYS,
    CAN_KEYS,
    CANONICAL,
    FEATURES,
    MAP_KEYS,
    MAP_TABLE_ADDRESS_KEYS,
    PROFILE_HOOKS,
    ROM_BYTES,
    RUNTIME,
    RUNTIME_KEYS,
)
from kb.model import SymbolKey
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kb.model import Meaning, Model, Symbol, Target
    from kb.repo import Layout

SCHEMA_VERSION = 2
# The prefix of the domains of the hook and symbol rows of each feature, and
# the hook and symbol tables of each feature in a profile.
PREFIX = {"map_switching": "map", "rolling_launch": "rolling", "can_telemetry": "can"}
PROFILE_SYMBOLS = {feature: f"{prefix}_symbols" for feature, prefix in PREFIX.items()}
# The delta of a profile that relocates each allocation bound of `7mfk`.
BOUND_DELTA = {
    "free_rom_start": "rom_delta",
    "free_rom_end": "rom_delta",
    "injected_rom_start": "rom_delta",
    "injected_rom_end": "rom_delta",
    "free_ram_start": "ram_delta",
    "free_ram_end": "ram_delta",
    "injected_ram_start": "ram_delta",
    "injected_ram_end": "ram_delta",
}
MAPPED, SPECIFIC, UNSUPPORTED = "mapped", "target-specific", "unsupported"

ChainMap = dict[SymbolKey, list[tuple[str, str, dict[str, object]]]]


def _unhexed(value: object) -> object:
    """The addresses of a target value as integers."""
    if isinstance(value, str):
        return int(value, 16)
    if isinstance(value, dict):
        return {key: _unhexed(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_unhexed(item) for item in value]
    return value


def _held(model: Model, key: object, layout: str, subject: str) -> Symbol:
    """The symbol of a key that a target of `layout` names, on that layout."""
    symbol = model.symbols.get(key) if isinstance(key, SymbolKey) else None
    if symbol is None or symbol.layout != layout:
        raise KbError(
            f"{subject} name {getattr(key, 'key', key)}, which is no symbol of {layout}", code=3
        )
    return symbol


def _targets(model: Model) -> dict[str, dict[str, Target]]:
    """{layout: {feature: target}} of the model."""
    found: dict[str, dict[str, Target]] = defaultdict(dict)
    for (feature, layout), target in model.targets.items():
        found[layout][feature] = target
    return found


def _stocks(model: Model) -> dict[SymbolKey, int]:
    """{hook symbol key: stock word}: the address on the layout of a word of
    the symbol of the meaning that the `target` link of the word names there,
    plus the offset of the link."""
    found: dict[SymbolKey, int] = {}
    for link in model.links:
        if link.type != "target":
            continue
        for layout in link.stated:
            owner, to = link.owner.symbols.get(layout), link.to.symbols.get(layout)
            if owner is None or owner.kind != "hook" or to is None:
                continue
            word = to.address + (link.offset or 0)
            if found.setdefault(owner.key, word) != word:
                raise KbError(
                    f"{owner.key.key}: target links name the stock words "
                    f"{found[owner.key]:08x} and {word:08x}",
                    code=3,
                )
    return found


def _chains(targets: Mapping[str, Target]) -> ChainMap:
    """{word symbol key: [(feature, key, entry)]} of the hooks of the targets
    of a layout, in the order of the features."""
    found: ChainMap = defaultdict(list)
    for feature in FEATURES:
        target = targets.get(feature)
        hooks = target.props.get("hooks", {}) if target else {}
        if not isinstance(hooks, dict):
            continue
        for key, entry in hooks.items():
            if isinstance(key, str) and isinstance(entry, dict):
                hook_key = entry["hook"]
                if isinstance(hook_key, SymbolKey):
                    found[hook_key].append((feature, key, entry))
    return found


def _field_source(model: Model, field: str) -> Meaning:
    """The source meaning of a telemetry field."""
    entity = model.entities.get(("field", field))
    keys = list(entity.refs.get("source", ())) if entity is not None else []
    meaning = model.meaning_of(keys[0]) if len(keys) == 1 else None
    if meaning is None:
        raise KbError(f"the field {field} names no source meaning", code=3)
    return meaning


def _record_word(model: Model, key: SymbolKey, layout: str, subject: str) -> int:
    """The image word of a record: the value of the `rom-bytes` identity item
    at its symbol."""
    values = _bytes(_held(model, key, layout, subject))
    if not values:
        raise KbError(f"{subject}: {key.key} states no image bytes of its record", code=3)
    return int(values, 16)


def _bytes(symbol: Symbol) -> str:
    """The value of the `rom-bytes` identity item at a symbol, or ""."""
    values: set[str] = {
        str(item["value"])
        for item in symbol.evidence
        if item.get("kind") == "rom-bytes"
        and item.get("supports", "identity") == "identity"
        and match.location(item.get("at")) == (symbol.layout, symbol.address)
        and isinstance(item.get("value"), str)
    }
    if len(values) > 1:
        raise KbError(
            f"{symbol.key.key} states the image bytes {', '.join(sorted(values))}", code=3
        )
    return values.pop() if values else ""


def _image_mailbox_override(
    image: str,
    target: Target | None,
    subject: str,
) -> dict[str, int] | None:
    """Per-image TX mailbox override for an exact-code sibling whose stock HCAN1
    table occupies the layout's default telemetry transmit mailbox."""
    overrides = (target.props.get("image_mailboxes") or {}) if target is not None else {}
    entry = overrides.get(image) if isinstance(overrides, dict) else None
    if entry is None:
        return None
    mailbox_index = entry.get("mailbox_index") if isinstance(entry, dict) else None
    record_hex = entry.get("mailbox_record_address") if isinstance(entry, dict) else None
    if (
        type(mailbox_index) is not int
        or not 16 <= mailbox_index <= 31
        or mailbox_index in (27, 28, 29, 30)
        or not isinstance(record_hex, str)
    ):
        raise KbError(f"{subject}: invalid image_mailboxes override for {image}", code=3)
    return {
        "mailbox_data": 0xFFFFD900 + mailbox_index * 0x20 + 8,
        "mailbox_index": mailbox_index,
        "mailbox_mask": 1 << (mailbox_index - 16),
        "mailbox_record_address": int(record_hex, 16),
    }


def telemetry_unsupported(model: Model, target: Target) -> dict[str, object]:
    """Source roles that a target cannot encode in the shared wire contract.

    A reviewed native symbol can exist while its bit layout requires an
    unimplemented wire conversion. This is a feature limitation, not absence
    of the underlying meaning on that layout.
    """
    found: dict[str, object] = {}
    for entry in target.props.get("unsupported", ()):
        meaning = model.meaning_of(entry["symbol"])
        if meaning is not None:
            found[meaning.key] = entry.get("note")
    return found


def profiles_document(
    model: Model,
    fields: Sequence[str],
    targets: Mapping[str, Mapping[str, Target]],
    stocks: Mapping[SymbolKey, int],
) -> dict[str, object]:
    """The document of `patches/rom-address-profiles.toml`: a profile of the
    image of each layout other than `7mfk` with a `runtime` target, and one
    that inherits it for each other image of the layout."""
    found: dict[str, dict[str, object]] = {}
    for layout in model.layouts.values():
        held = targets.get(layout.id, {})
        if layout.id == CANONICAL or RUNTIME not in held:
            continue
        found[layout.image] = _profile(model, layout, held, fields, stocks)
        can = held.get("can_telemetry")
        for image in layout.images:
            if image == layout.image:
                continue
            inherited: dict[str, object] = {"inherits": layout.image}
            override = _image_mailbox_override(image, can, f"the targets of {layout.id}")
            if override is not None:
                inherited["can_symbols"] = override
            found[image] = inherited
    return {"schema_version": SCHEMA_VERSION, "profile": found}


def _profile_runtime_and_maps(
    model: Model,
    layout: Layout,
    targets: Mapping[str, Target],
    subject: str,
) -> dict[str, object]:
    runtime = targets[RUNTIME].props
    profile: dict[str, object] = {
        "family": layout.family,
        "layout_source": model.layouts[CANONICAL].image,
    }
    profile.update(
        {
            key: _unhexed(runtime[key]) if key in ADDRESS_KEYS else runtime[key]
            for key in RUNTIME_KEYS
            if key in runtime
        }
    )
    maps = targets.get(FEATURES[0])
    props = maps.props if maps is not None else {}
    for key in MAP_KEYS:
        if key not in props:
            continue
        if key in MAP_TABLE_ADDRESS_KEYS and isinstance(props[key], dict):
            addr_keys = MAP_TABLE_ADDRESS_KEYS[key]
            profile[key] = {
                name: _unhexed(item) if name in addr_keys else item
                for name, item in props[key].items()
            }
        else:
            profile[key] = _unhexed(props[key]) if key in ADDRESS_KEYS else props[key]
    profile["capabilities"] = {
        feature: targets[feature].status == "supported"
        for feature in FEATURES
        if feature in targets
    }
    if "families" in props and isinstance(props["families"], dict):
        profile["map_families"] = {
            key: _held(model, value, layout.id, subject).address
            for key, value in props["families"].items()
        }
    return profile


def _profile_hooks(
    model: Model,
    layout_id: str,
    targets: Mapping[str, Target],
    stocks: Mapping[SymbolKey, int],
    subject: str,
) -> dict[str, dict[str, list[int]]]:
    hook_tables: dict[str, dict[str, list[int]]] = {}
    for word, chain in _chains(targets).items():
        symbol = _held(model, word, layout_id, subject)
        if word not in stocks:
            raise KbError(f"{symbol.key.key}: no target link states the stock word", code=3)
        stock = base = stocks[word]
        for feature, key, entry in chain:
            replacement = int(str(entry["replacement"]), 16)
            value = [symbol.address, stock, replacement]
            if feature != FEATURES[0]:
                value[2:2] = [base]
            hook_tables.setdefault(PROFILE_HOOKS[feature], {})[key] = value
            base = replacement
    return hook_tables


def _profile_diagnostics(
    model: Model,
    layout_id: str,
    rolling: Target | None,
    subject: str,
) -> dict[str, list[int]]:
    diagnostics: dict[str, list[int]] = {}
    allocations = rolling.props.get("allocations", {}) if rolling is not None else {}
    if not isinstance(allocations, dict):
        return diagnostics
    for name, entry in allocations.items():
        if isinstance(name, str) and isinstance(entry, dict) and "did" in entry:
            did = _held(model, entry["did"], layout_id, subject)
            diagnostics[name] = [
                did.value("number"),
                did.address,
                int(entry["address"], 16),
                entry["width"],
            ]
    return diagnostics


def _profile_symbols(
    model: Model,
    layout_id: str,
    targets: Mapping[str, Target],
    fields: Sequence[str],
    subject: str,
) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
    tables: dict[str, dict[str, int]] = {}
    sources: dict[str, int] = {}
    for feature, table in PROFILE_SYMBOLS.items():
        target = targets.get(feature)
        if target is None:
            continue
        symbols = target.props.get("symbols", {})
        found: dict[str, int] = {
            key: _held(model, value, layout_id, subject).address for key, value in symbols.items()
        }
        for key, role in target.props.get("roles", {}).items():
            address = _held(model, role["symbol"], layout_id, subject).address
            (sources if key in fields else found)[key] = address
        found.update({key: target.props[key] for key in CAN_KEYS if key in target.props})
        found.update(
            {
                key: _record_word(model, symbols[record], layout_id, subject)
                for key, record in ROM_BYTES.items()
                if record in symbols
            }
        )
        if found:
            tables[table] = found
    return tables, sources


def _profile_telemetry(
    model: Model,
    layout_id: str,
    can: Target,
    fields: Sequence[str],
    sources: dict[str, int],
) -> tuple[dict[str, int], list[str]]:
    unavailable: list[str] = []
    unsupported = telemetry_unsupported(model, can)
    for field in fields:
        meaning = _field_source(model, field)
        if meaning.key in unsupported:
            sources.pop(field, None)
            unavailable.append(field)
            continue
        if field in sources:
            continue
        symbol = meaning.symbols.get(layout_id)
        if symbol is not None:
            sources[field] = symbol.address
        elif layout_id in meaning.statuses:
            unavailable.append(field)
        else:
            raise KbError(
                f"the source {meaning.key} of the field {field} has neither a "
                f"symbol nor a status on {layout_id}",
                code=3,
            )
    return sources, unavailable


def _profile(
    model: Model,
    layout: Layout,
    targets: Mapping[str, Target],
    fields: Sequence[str],
    stocks: Mapping[SymbolKey, int],
) -> dict[str, object]:
    """The profile of a layout from its targets: the runtime and map keys, the
    capabilities, the families, the hooks with the stock word of their
    `target` link and the replacement of the previous feature as their base,
    the DID slots of the allocations, the symbol tables with the non-field
    roles, the numbers, and the record words, the telemetry sources, the
    fields whose source has a status on the layout, and the basis."""
    subject = f"the targets of {layout.id}"
    profile = _profile_runtime_and_maps(model, layout, targets, subject)
    profile.update(_profile_hooks(model, layout.id, targets, stocks, subject))
    diagnostics = _profile_diagnostics(model, layout.id, targets.get("rolling_launch"), subject)
    if diagnostics:
        profile["rolling_diagnostics"] = diagnostics
    symbol_tables, sources = _profile_symbols(model, layout.id, targets, fields, subject)
    profile.update(symbol_tables)
    if "can_telemetry" in targets:
        sources, unavailable = _profile_telemetry(
            model, layout.id, targets["can_telemetry"], fields, sources
        )
        profile["telemetry_sources"] = sources
        profile["telemetry_unavailable"] = unavailable
    basis: dict[str, object] = {}
    for feature in (RUNTIME, *FEATURES):
        if feature in targets:
            basis.update(targets[feature].props.get("basis", {}))
    if basis:
        profile["evidence"] = basis
    return profile
