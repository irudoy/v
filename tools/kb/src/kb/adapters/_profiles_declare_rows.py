"""Correspondence-row declaration helpers for `kb.adapters.profiles`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kb.adapters._profiles_core import (
    CAN_KEYS,
    CANONICAL,
    DOMAIN_FEATURE,
    HOOK_DOMAINS,
    KIND_ORDER,
    MAP_DOMAINS,
    REQUIRING,
    RUNTIME,
    Profiles,
    Row,
    as_object,
    parse_hex,
    profile_value,
    unsupported_state,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import TypeAlias

    from kb.model import Builder, SymbolKey

    TargetsMap: TypeAlias = dict[tuple[str, str], dict[str, object]]


@dataclass(frozen=True)
class _RowCtx:
    layout: str
    path: str
    where: str
    subject: str
    row: dict[str, str]
    source: int | None
    target: int | None


def nested_dict(container: dict[str, object], key: str) -> dict[str, object]:
    held = container.get(key)
    if isinstance(held, dict):
        typed: dict[str, object] = {str(k): as_object(v) for k, v in held.items()}
        container[key] = typed
        return typed
    created: dict[str, object] = {}
    container[key] = created
    return created


def nested_list(container: dict[str, object], key: str) -> list[object]:
    held = container.get(key)
    if isinstance(held, list):
        typed: list[object] = [as_object(item) for item in held]
        container[key] = typed
        return typed
    created: list[object] = []
    container[key] = created
    return created


def _entry(targets: TargetsMap, feature: str, layout: str, src: str) -> dict[str, object]:
    """The keys of the target of a feature on a layout, which `src` states."""
    entry = targets[(feature, layout)]
    srcs = entry.get("src")
    if not isinstance(srcs, set):
        srcs = set()
        entry["src"] = srcs
    srcs.add(src)
    return entry


def _declare_role_row(
    b: Builder,
    facts: Profiles,
    entry: dict[str, object],
    kind: str,
    ctx: _RowCtx,
) -> None:
    if ctx.target is None:
        return
    row = ctx.row
    roles = nested_dict(entry, "roles")
    role = nested_dict(roles, row["key"])
    right = b.symbol(ctx.layout, kind, ctx.target, ctx.path)
    role.update({"symbol": right, "note": row["evidence"]})
    left: SymbolKey | None = None
    if ctx.source is not None and row["domain"] == "telemetry":
        left = b.symbol(
            CANONICAL,
            kind,
            ctx.source,
            ctx.path,
            group=(kind, "field", row["key"]),
            strength="field",
        )
    elif ctx.source is not None:
        left = b.symbol(CANONICAL, kind, ctx.source, ctx.path, group=(kind, "key", row["key"]))
    facts.resolved.append(Row(ctx.layout, ctx.path, row, left, right, role=True))


def _declare_symbol_endpoints(
    b: Builder,
    ctx: _RowCtx,
    group: tuple[str, str, str],
    kind: str,
    strength: str,
) -> tuple[SymbolKey | None, SymbolKey | None]:
    row = ctx.row
    left: SymbolKey | None = None
    right: SymbolKey | None = None
    if ctx.source is not None:
        left = b.symbol(CANONICAL, kind, ctx.source, ctx.path, group=group, strength=strength)
    if ctx.target is not None:
        right = b.symbol(
            ctx.layout,
            kind,
            ctx.target,
            ctx.path,
            group=group,
            strength=strength,
            props={"note": row["evidence"]},
        )
        if row["stock"]:
            b.symbol(
                ctx.layout,
                kind,
                ctx.target,
                ctx.path,
                evidence=[
                    {
                        "kind": "rom-bytes",
                        "supports": "identity",
                        "at": right.location,
                        "value": row["stock"],
                        "note": row["key"],
                    }
                ],
            )
    return left, right


def _declare_unsupported_row(
    b: Builder,
    entry: dict[str, object],
    group: tuple[str, str, str],
    left: SymbolKey | None,
    ctx: _RowCtx,
) -> None:
    domain, text = ctx.row["domain"], ctx.row["evidence"]
    if domain in MAP_DOMAINS and left is None:
        b.issue("schema", ctx.where, ctx.subject, "an unsupported map row without a source")
    elif domain in MAP_DOMAINS:
        nested_list(entry, "unsupported").append({"symbol": left, "note": text})
    b.status(
        group,
        ctx.layout,
        unsupported_state(text),
        ctx.path,
        props={"note": text},
        evidence=[
            {
                "kind": "registry",
                "supports": "identity",
                "path": ctx.path,
                "key": ctx.subject,
                "note": text,
            }
        ],
        yields=domain in MAP_DOMAINS,
    )


def _declare_symbol_row(
    b: Builder,
    facts: Profiles,
    keys: Mapping[tuple[str, str], SymbolKey],
    entry: dict[str, object],
    ctx: _RowCtx,
) -> None:
    row = ctx.row
    domain, status = row["domain"], row["status"]
    known = keys.get((ctx.layout, row["key"])) or keys.get((CANONICAL, row["key"]))
    kind = known.kind if known else _row_kind(b, domain, ctx.layout, ctx.source, ctx.target)
    if kind is None:
        b.issue("symbols", ctx.where, ctx.subject, "no kind for the row's addresses")
        return
    if facts.roles.get((ctx.layout, row["key"]), (None, None))[1] is row:
        _declare_role_row(b, facts, entry, kind, ctx)
        return
    if domain == "telemetry":
        group, strength = (kind, "field", row["key"]), "field"
        b.name(group, row["key"].removesuffix("_raw"), "field", ctx.path)
    else:
        group, strength = (kind, "key", row["key"]), "key"
        b.name(group, row["key"], "symbol_key", ctx.path, rank=1)
    left, right = _declare_symbol_endpoints(b, ctx, group, kind, strength)
    facts.resolved.append(Row(ctx.layout, ctx.path, row, left, right))
    if row["variant"]:
        if right is None:
            b.issue("schema", ctx.where, ctx.subject, "a variant without a target")
        else:
            nested_list(entry, "variants").append({"symbol": right, "variant": row["variant"]})
    if status == "unsupported":
        _declare_unsupported_row(b, entry, group, left, ctx)
        return
    if domain in REQUIRING and right is not None and (ctx.layout, row["key"]) not in keys:
        nested_list(entry, "requires").append(right)
    if left is not None and right is not None:
        b.join(left, right, ctx.where, "homology" if status == "mapped" else "role")


def _declare_row(
    b: Builder,
    facts: Profiles,
    keys: Mapping[tuple[str, str], SymbolKey],
    targets: TargetsMap,
    ctx: _RowCtx,
) -> None:
    domain = ctx.row["domain"]
    if domain == "capability":
        _entry(targets, ctx.row["key"], ctx.layout, ctx.path)["note"] = ctx.row["evidence"]
        return
    feature = DOMAIN_FEATURE.get(domain)
    if feature is None:
        b.issue("schema", ctx.where, ctx.subject, f"unknown domain {domain}")
        return
    entry = _entry(targets, feature, ctx.layout, ctx.path)
    if domain == "allocation":
        profile = facts.profiles.get(ctx.layout, ("", {}))[1]
        _allocation(b, targets, profile, ctx)
        return
    if domain in HOOK_DOMAINS:
        _hook_row(b, facts, targets, ctx)
        return
    if ctx.row["key"] in CAN_KEYS:
        _can_key(b, facts, targets, ctx)
        return
    _declare_symbol_row(b, facts, keys, entry, ctx)


def _declare_rows(
    b: Builder,
    facts: Profiles,
    keys: Mapping[tuple[str, str], SymbolKey],
    targets: TargetsMap,
) -> None:
    for layout, (path, rows) in sorted(facts.rows.items()):
        if layout not in b.layouts:
            b.issue("schema", path, layout, "a correspondence file of an unknown layout")
            continue
        for number, row in enumerate(rows, start=2):
            ctx = _RowCtx(
                layout=layout,
                path=path,
                where=f"{path}:{number}",
                subject=f"{row['domain']}:{row['key']}",
                row=row,
                source=parse_hex(row["source"]),
                target=parse_hex(row["target"]),
            )
            _declare_row(b, facts, keys, targets, ctx)


def _row_kind(
    b: Builder,
    domain: str,
    layout: str,
    source: int | None,
    target: int | None,
) -> str | None:
    if target is not None:
        address, where = target, layout
    elif source is not None:
        address, where = source, CANONICAL
    else:
        return None
    if domain == "telemetry":
        return b.data_kind(where, address)
    if domain in MAP_DOMAINS:
        return "tbl"
    found = {key.kind for key in b.at(layout, target)} if target is not None else set()
    if source is not None:
        found |= {key.kind for key in b.at(CANONICAL, source)}
    for kind in KIND_ORDER:
        if kind in found:
            return kind
    if b.is_function(where, address):
        return "fn"
    return b.data_kind(where, address) or b.rom_data_kind(where, address)


def _allocation(
    b: Builder,
    targets: TargetsMap,
    profile: Mapping[str, object],
    ctx: _RowCtx,
) -> None:
    """The text of an allocation row in `notes` of the `runtime` target, and
    its source as the `7mfk` bound of its key."""
    name = ctx.row["key"]
    stated = profile.get(name)
    if isinstance(stated, int) and stated != ctx.target:
        target_hex = f"{ctx.target:08x}" if ctx.target is not None else ""
        b.issue(
            "audit",
            ctx.where,
            ctx.subject,
            f"target {target_hex} disagrees with the profile {stated:08x}",
        )
    nested_dict(_entry(targets, RUNTIME, ctx.layout, ctx.path), "notes")[name] = ctx.row["evidence"]
    if ctx.source is None:
        return
    canonical = _entry(targets, RUNTIME, CANONICAL, ctx.path)
    expected = profile_value(name, ctx.source)
    if canonical.setdefault(name, expected) != expected:
        b.issue(
            "audit",
            ctx.where,
            ctx.subject,
            f"source {ctx.source:08x} disagrees with {canonical[name]} of {CANONICAL}",
        )


def _can_key(
    b: Builder,
    facts: Profiles,
    targets: TargetsMap,
    ctx: _RowCtx,
) -> None:
    """The text of a row of a `can_telemetry` number in `notes` of its target;
    the target and the source of the row agree with the numbers of the
    layout and of `7mfk`."""
    name = ctx.row["key"]
    stated = targets[("can_telemetry", ctx.layout)].get(name)
    if isinstance(stated, int) and stated != ctx.target:
        target_hex = f"{ctx.target:x}" if ctx.target is not None else ""
        b.issue(
            "audit",
            ctx.where,
            ctx.subject,
            f"target {target_hex} disagrees with the profile {stated:x}",
        )
    canonical = facts.canonical_numbers().get(name)
    if canonical is not None and ctx.source is not None and canonical != ctx.source:
        b.issue(
            "audit",
            ctx.where,
            ctx.subject,
            f"source {ctx.source:x} disagrees with {canonical:x} of {CANONICAL}",
        )
    nested_dict(_entry(targets, "can_telemetry", ctx.layout, ctx.path), "notes")[name] = ctx.row[
        "evidence"
    ]


def _hook_row(
    b: Builder,
    facts: Profiles,
    targets: TargetsMap,
    ctx: _RowCtx,
) -> None:
    """The text of the row of the first feature that redirects a word is the
    note of its symbol, and the text of a later feature the `note` of the hook
    key in the target of that feature."""
    if ctx.target is None:
        b.issue("references", ctx.where, ctx.subject, "no hook target address")
        return
    hooks = facts.words.get((ctx.layout, ctx.target))
    if hooks is None or not hooks:
        b.issue("references", ctx.where, ctx.subject, f"no hook of the profile at {ctx.target:08x}")
        return
    stock = parse_hex(ctx.row["stock"])
    if stock is not None and stock != facts.stock((ctx.layout, ctx.target)):
        b.issue(
            "audit",
            ctx.where,
            ctx.subject,
            f"stock {stock:08x} disagrees with the profile "
            f"{facts.stock((ctx.layout, ctx.target)):08x}",
        )
    feature = DOMAIN_FEATURE[ctx.row["domain"]]
    hook = next((item for item in hooks if item.feature == feature), None)
    if hook is None or hook.key != ctx.row["key"]:
        b.issue(
            "references",
            ctx.where,
            ctx.subject,
            f"no {feature} hook {ctx.row['key']} at {ctx.target:08x}",
        )
        return
    if hook is hooks[0]:
        key = b.symbol(
            ctx.layout, "hook", ctx.target, ctx.path, props={"note": ctx.row["evidence"]}
        )
    else:
        key = b.symbol(ctx.layout, "hook", ctx.target, ctx.path)
        entry = _entry(targets, feature, ctx.layout, ctx.path)
        hooks_map = nested_dict(entry, "hooks")
        nested_dict(hooks_map, hook.key)["note"] = ctx.row["evidence"]
    other: SymbolKey | None = None
    if ctx.source is not None and ctx.source in facts.canonical_words:
        other = b.symbol(CANONICAL, "hook", ctx.source, ctx.path)
        b.join(other, key, ctx.where, "homology" if ctx.row["status"] == "mapped" else "role")
    facts.resolved.append(Row(ctx.layout, ctx.path, ctx.row, other, key, hook=hook))
