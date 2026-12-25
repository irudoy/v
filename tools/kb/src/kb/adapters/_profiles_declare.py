"""Declaration and relation passes for `kb.adapters.profiles`."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from kb.adapters import layouts
from kb.adapters._profiles_core import (
    CAN_KEYS,
    CANONICAL,
    EVIDENCE,
    KEY_TABLE,
    KIND_ORDER,
    MAP_KEYS,
    PROFILES,
    RECORD_STORAGE,
    RECORDS,
    ROM_BYTES,
    RUNTIME,
    RUNTIME_KEYS,
    STASH_KEY,
    TABLE_FEATURE,
    KeyFacts,
    Profiles,
    as_object,
    profile_value,
    unsupported_state,
)
from kb.adapters._profiles_declare_rows import (
    _allocation,
    _can_key,
    _declare_rows,
    _entry,
    _hook_row,
    _row_kind,
    nested_dict,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path
    from typing import TypeAlias

    from kb.adapters._profiles_declare_rows import TargetsMap
    from kb.model import Builder, SymbolKey

    _LayoutTargetsMap: TypeAlias = dict[tuple[str, str], dict[str, dict[str, object]]]

__all__ = [
    "_allocation",
    "_can_key",
    "_declare_dids",
    "_declare_keys",
    "_declare_profiles",
    "_declare_rows",
    "_declare_telemetry",
    "_declare_unavailable",
    "_entry",
    "_hook_row",
    "_row_kind",
    "declare",
    "key_kind",
    "relate",
]


def key_kind(
    b: Builder,
    entries: Sequence[tuple[str, int, str, str]],
    words: frozenset[tuple[str, int]] = frozenset(),
) -> str | None:
    """The kind of a symbol-table key: `tbl` for a map family, `hook` when a
    feature redirects the word at every address of the key, as the hook
    symbols or the (layout, address) `words` state, else the kind of the
    symbols registered at its addresses, else the kind its addresses admit."""
    if any(table == "map_families" for _, _, table, _ in entries):
        return "tbl"
    kinds: list[set[str]] = [
        {str(key.kind) for key in b.at(layout, address)}
        | ({"hook"} if (layout, address) in words else set())
        for layout, address, _, _ in entries
    ]
    if all("hook" in found for found in kinds):
        return "hook"
    registered: set[str] = {kind for found in kinds for kind in found if kind != "hook"}
    for kind in KIND_ORDER:
        if kind in registered:
            return kind
    if any(b.is_function(layout, address) for layout, address, _, _ in entries):
        return "fn"
    spaces = {b.space(layout, address) for layout, address, _, _ in entries}
    result: str | None = None
    if len(spaces) == 1:
        space = next(iter(spaces))
        if space == "rom":
            inside = any(
                b.rom_data_kind(layout, address) == "tbl" for layout, address, _, _ in entries
            )
            result = "tbl" if inside else "const"
        else:
            result = {"ram": "ram", "io": "reg"}.get(space)
    return result


def declare(b: Builder, root: Path) -> None:
    facts = Profiles(b, root)
    b.stash[STASH_KEY] = facts
    targets: TargetsMap = defaultdict(dict)
    layout_targets: _LayoutTargetsMap = {}
    layouts.declare_words(b, facts.words, layout_targets, facts.canonical_map_keys, root)
    _declare_dids(b, facts, layout_targets)
    for target_key, subtables in layout_targets.items():
        for table_name, table_entries in subtables.items():
            targets[target_key][table_name] = dict(table_entries)
    keys = _declare_keys(b, facts, targets)
    _declare_telemetry(b, facts, targets)
    unavailable = _declare_profiles(b, facts, targets)
    _declare_rows(b, facts, keys, targets)
    _declare_unavailable(b, unavailable)
    for (feature, layout), props in sorted(targets.items()):
        b.entity("feature", feature, PROFILES.as_posix())
        raw_status = props.pop("status", "supported")
        status = raw_status if isinstance(raw_status, str) else "supported"
        raw_srcs = props.pop("src", None)
        srcs: set[str] = (
            {str(item) for item in raw_srcs}
            if isinstance(raw_srcs, set) and raw_srcs
            else {PROFILES.as_posix()}
        )
        target = b.target(feature, layout, min(srcs), status=status, props=props)
        target.sources.update(srcs)


def _declare_dids(b: Builder, facts: Profiles, targets: _LayoutTargetsMap) -> None:
    src = PROFILES.as_posix()
    entries: list[tuple[str, str, int, int, int, int, str]] = []
    for layout, (_rom, profile) in facts.profiles.items():
        diagnostics = profile.get("rolling_diagnostics")
        if not isinstance(diagnostics, dict):
            continue
        for name, values in diagnostics.items():
            if isinstance(name, str) and isinstance(values, list):
                did, pointer, target, width = values
                entries.append((layout, name, did, pointer, target, width, src))
    layouts.declare_dids(b, entries, targets)


def _declare_key_group(
    b: Builder,
    facts: KeyFacts,
    targets: TargetsMap,
    name: str,
    rows: list[tuple[str, int, str, str]],
) -> dict[tuple[str, str], SymbolKey]:
    kind = key_kind(b, rows, facts.all_words)
    if kind is None:
        b.issue("symbols", rows[0][3], name, "the addresses of the key lie in different spaces")
        return {}
    group = (kind, "key", name)
    if name in RECORDS:
        b.props(group, {"storage": RECORD_STORAGE}, rows[0][3])
    home = {address for layout, address, _, _ in rows if layout == CANONICAL}
    found: dict[tuple[str, str], SymbolKey] = {}
    for layout, address, table, src in rows:
        role = facts.roles.get((layout, name))
        if role is None and kind == "reg" and home and address not in home:
            key = b.symbol(layout, kind, address, src, group=(kind, "register", address))
            found[(layout, name)] = key
            roles = nested_dict(targets[(TABLE_FEATURE[table], layout)], "roles")
            nested_dict(roles, name)["symbol"] = key
            continue
        if role is None:
            key = b.symbol(layout, kind, address, src, group=group)
            found[(layout, name)] = key
            if table in KEY_TABLE:
                target_entry = _entry(targets, TABLE_FEATURE[table], layout, src)
                nested_dict(target_entry, KEY_TABLE[table])[name] = key
            continue
        if address != role[0]:
            role_addr = f"{role[0]:08x}" if role[0] is not None else ""
            b.issue(
                "audit",
                src,
                f"{name}@{layout}",
                f"address {address:08x} disagrees with the role row {role_addr}",
            )
        key = b.symbol(layout, kind, address, src)
        found[(layout, name)] = key
        roles = nested_dict(targets[(TABLE_FEATURE[table], layout)], "roles")
        nested_dict(roles, name)["symbol"] = key
    # A key of the canonical layout names a meaning that several keys join.
    canonical = any(layout == CANONICAL for layout, _, _, _ in rows)
    b.name(group, name, "symbol_key", rows[0][3], rank=0 if canonical else 1)
    return found


def _declare_key_values(
    b: Builder,
    values: Mapping[str, Mapping[str, tuple[int, str]]],
    found: Mapping[tuple[str, str], SymbolKey],
    targets: TargetsMap,
) -> None:
    for layout, items in values.items():
        for name, (value, src) in items.items():
            if name in CAN_KEYS:
                _entry(targets, "can_telemetry", layout, src)[name] = value
                continue
            key = found.get((layout, ROM_BYTES[name]))
            if key is None:
                b.issue(
                    "references",
                    src,
                    f"{name}@{layout}",
                    f"no {ROM_BYTES[name]} symbol for its image bytes",
                )
                continue
            b.symbol(
                layout,
                key.kind,
                key.address,
                src,
                evidence=[
                    {
                        "kind": "rom-bytes",
                        "supports": "identity",
                        "at": key.location,
                        "value": f"{value:08x}",
                        "note": name,
                    }
                ],
            )


def _declare_keys(
    b: Builder,
    facts: KeyFacts,
    targets: TargetsMap,
) -> dict[tuple[str, str], SymbolKey]:
    """Symbols of the symbol-table keys, and the keys of the symbol tables of
    the targets; returns {(layout, key): symbol key}."""
    entries, values = facts.key_entries()
    found: dict[tuple[str, str], SymbolKey] = {}
    for name, rows in sorted(entries.items()):
        found.update(_declare_key_group(b, facts, targets, name, rows))
    _declare_key_values(b, values, found, targets)
    return found


def _declare_telemetry(b: Builder, facts: Profiles, targets: TargetsMap) -> None:
    """Symbols of the telemetry sources: the source meaning of the field, or
    the symbol that fills the role of the field on the layout."""
    src = PROFILES.as_posix()
    for layout, (_rom, profile) in sorted(facts.profiles.items()):
        sources = profile.get("telemetry_sources")
        if not isinstance(sources, dict):
            continue
        for field, address in sources.items():
            if not isinstance(field, str) or not isinstance(address, int):
                continue
            kind = b.data_kind(layout, address)
            if kind is None:
                b.issue(
                    "symbols",
                    src,
                    f"{field}@{layout}",
                    "a telemetry source outside RAM and the peripherals",
                )
                continue
            role = facts.roles.get((layout, field))
            if role is not None:
                if address != role[0]:
                    role_addr = f"{role[0]:08x}" if role[0] is not None else ""
                    b.issue(
                        "audit",
                        src,
                        f"{field}@{layout}",
                        f"address {address:08x} disagrees with the role row {role_addr}",
                    )
                roles = nested_dict(targets[("can_telemetry", layout)], "roles")
                nested_dict(roles, field)["symbol"] = b.symbol(layout, kind, address, src)
                continue
            group = (kind, "field", field)
            b.symbol(layout, kind, address, src, group=group, strength="field")
            b.name(group, field.removesuffix("_raw"), "field", src)


def _declare_unavailable(
    b: Builder,
    pending: Sequence[tuple[str, str, str, str, str]],
) -> None:
    """Statuses of the source meanings of the fields that a profile lists as
    unavailable and no correspondence row states."""
    for layout, field, text, path, key in pending:
        kind = "reg" if ("reg", "field", field) in b.group_kind else "ram"
        b.status(
            (kind, "field", field),
            layout,
            unsupported_state(text),
            path,
            props={"note": text},
            evidence=[
                {"kind": "registry", "supports": "identity", "path": path, "key": key, "note": text}
            ],
        )


def _declare_profile_evidence(
    b: Builder,
    targets: TargetsMap,
    layout: str,
    rom: str,
    evidence: Mapping[str, object],
) -> None:
    src = PROFILES.as_posix()
    for topic, text in evidence.items():
        feature = EVIDENCE.get(topic)
        if feature is None:
            b.issue("schema", src, f"profile.{rom}.evidence", f"unknown topic {topic}")
            continue
        nested_dict(_entry(targets, feature, layout, src), "basis")[topic] = text


def _declare_profile_one(
    b: Builder,
    facts: Profiles,
    targets: TargetsMap,
    layout: str,
    rom_profile: tuple[str, Mapping[str, object]],
) -> list[tuple[str, str, str, str, str]]:
    src = PROFILES.as_posix()
    rom, profile = rom_profile
    runtime = _entry(targets, RUNTIME, layout, src)
    runtime.update(
        {key: profile_value(key, profile[key]) for key in RUNTIME_KEYS if key in profile}
    )
    for key in MAP_KEYS:
        if key in profile:
            _entry(targets, "map_switching", layout, src)[key] = profile_value(key, profile[key])
    capabilities = profile.get("capabilities")
    if isinstance(capabilities, dict):
        for feature, supported in capabilities.items():
            if isinstance(feature, str):
                _entry(targets, feature, layout, src)["status"] = (
                    "supported" if supported else "unsupported"
                )
    raw_evidence = profile.get("evidence")
    evidence: dict[str, object] = (
        {str(k): as_object(v) for k, v in raw_evidence.items()}
        if isinstance(raw_evidence, dict)
        else {}
    )
    _declare_profile_evidence(b, targets, layout, rom, evidence)
    raw_unavailable = profile.get("telemetry_unavailable", [])
    unavailable = (
        [item for item in raw_unavailable if isinstance(item, str)]
        if isinstance(raw_unavailable, list)
        else []
    )
    rows = {
        row["key"]: row
        for row in facts.rows.get(layout, ("", []))[1]
        if row["domain"] == "telemetry"
    }
    telemetry_note = evidence.get("telemetry", "")
    note_text = telemetry_note if isinstance(telemetry_note, str) else ""
    pending: list[tuple[str, str, str, str, str]] = []
    for field in unavailable:
        row = rows.get(field)
        if row is not None and row["status"] == "unsupported":
            continue
        pending.append((layout, field, note_text, src, f"profile.{rom}.telemetry_unavailable"))
    return pending


def _declare_profiles(
    b: Builder,
    facts: Profiles,
    targets: TargetsMap,
) -> list[tuple[str, str, str, str, str]]:
    """Keys of the feature targets; returns the unavailable fields that no
    correspondence row states."""
    pending: list[tuple[str, str, str, str, str]] = []
    for layout, rom_profile in sorted(facts.profiles.items()):
        pending.extend(_declare_profile_one(b, facts, targets, layout, rom_profile))
    return pending


def relate(b: Builder, _root: Path) -> None:
    facts = b.stash.get(STASH_KEY)
    if isinstance(facts, Profiles):
        layouts.link_words(b, facts.words)
