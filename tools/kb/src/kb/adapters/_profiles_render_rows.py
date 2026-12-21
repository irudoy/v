"""Correspondence-row projection helpers for `kb.adapters.profiles`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kb import match
from kb.adapters._profiles_core import CANONICAL, FEATURES, RUNTIME
from kb.adapters._profiles_render_profile import (
    BOUND_DELTA,
    MAPPED,
    PREFIX,
    SPECIFIC,
    UNSUPPORTED,
    ChainMap,
    _bytes,
    _chains,
    _field_source,
    _held,
    telemetry_unsupported,
)
from kb.model import SymbolKey
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kb.model import Model, Symbol, Target


@dataclass(frozen=True)
class _RowDetail:
    source: int | None = None
    target: int | None = None
    stock: str = ""
    variant: str = ""
    status: str = SPECIFIC
    text: str = ""


@dataclass(frozen=True)
class _CorrCtx:
    model: Model
    layout: str
    fields: Sequence[str]
    stocks: Mapping[SymbolKey, int]
    chains: ChainMap
    subject: str


def _to(item: Mapping[str, object]) -> tuple[str, int] | None:
    """(layout, address) that the `to` of an evidence item locates."""
    to = item.get("to")
    if isinstance(to, SymbolKey):
        return to.layout, to.address
    return match.location(to)


def row_item(symbol: Symbol, subject: str) -> tuple[str, Mapping[str, object]]:
    """(status, item) of the row of a symbol: its first evidence item that is
    homology evidence toward `7mfk`, `mapped`, or identity evidence of the
    symbol on its own layout other than image bytes, `target-specific`."""
    for item in symbol.evidence:
        kind, supports = item.get("kind"), item.get("supports", "identity")
        to = _to(item)
        if (
            supports == "homology"
            and kind in match.HOMOLOGY_KINDS
            and to is not None
            and to[0] == CANONICAL
        ):
            return MAPPED, item
        if supports == "identity" and kind != "rom-bytes":
            at = match.location(item.get("at"))
            if at is None or at[0] == symbol.layout:
                return SPECIFIC, item
    raise KbError(
        f"{subject}: {symbol.key.key} has neither homology evidence toward "
        f"{CANONICAL} nor identity evidence on {symbol.layout}",
        code=3,
    )


def _text(value: object, subject: str) -> str:
    """The one text of a note."""
    texts: list[str]
    if isinstance(value, str):
        texts = [value]
    elif isinstance(value, (list, tuple)):
        texts = [str(item) for item in value]
    else:
        texts = []
    if len(texts) != 1 or not texts[0].strip():
        raise KbError(f"{subject}: {len(texts)} texts where the row takes one", code=3)
    return texts[0]


def _row(domain: str, key: str, detail: _RowDetail | None = None) -> dict[str, str]:
    info = detail or _RowDetail()
    return {
        "domain": domain,
        "key": key,
        "source": f"{info.source:08x}" if info.source is not None else "",
        "target": f"{info.target:08x}" if info.target is not None else "",
        "stock": info.stock,
        "variant": info.variant,
        "status": info.status,
        "evidence": info.text,
    }


def _origin(symbol: Symbol) -> int | None:
    """The address of the `7mfk` symbol of the meaning of a symbol, or None."""
    origin = symbol.meaning.symbols.get(CANONICAL) if symbol.meaning is not None else None
    return origin.address if origin is not None else None


def _symbol_row(
    domain: str,
    key: str,
    symbol: Symbol,
    variants: Mapping[SymbolKey, str],
    subject: str,
) -> dict[str, str]:
    """The row of a symbol with the status and the note of its row item."""
    where = f"{subject}: {domain}:{key}"
    status, item = row_item(symbol, where)
    return _row(
        domain,
        key,
        _RowDetail(
            source=_origin(symbol),
            target=symbol.address,
            stock=_bytes(symbol),
            variant=variants.get(symbol.key, ""),
            status=status,
            text=_text(item.get("note"), where),
        ),
    )


def _map_domain(row: dict[str, str]) -> dict[str, str]:
    """`map` of a mapped table and `map_native` of a target-specific one."""
    if row["status"] == SPECIFIC:
        row["domain"] = "map_native"
    return row


def _allocation_rows(
    model: Model,
    targets: Mapping[str, Target],
    subject: str,
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    runtime = targets[RUNTIME].props
    canonical = model.targets.get((RUNTIME, CANONICAL))
    bounds = canonical.props if canonical is not None else {}
    for key, text in runtime.get("notes", {}).items():
        target_addr = int(runtime[key], 16)
        source_addr = int(bounds[key], 16) if key in bounds else None
        mapped = (
            source_addr is not None
            and (source_addr + runtime[BOUND_DELTA[key]]) % (1 << 32) == target_addr
        )
        rows.append(
            _row(
                "allocation",
                key,
                _RowDetail(
                    source=source_addr,
                    target=target_addr,
                    status=MAPPED if mapped else SPECIFIC,
                    text=_text(text, f"{subject}: allocation:{key}"),
                ),
            )
        )
    return rows


def _feature_extra_rows(
    ctx: _CorrCtx,
    feature: str,
    target: Target,
    home: Mapping[str, object],
    variants: Mapping[SymbolKey, str],
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    props, prefix = target.props, PREFIX[feature]
    for value in props.get("requires", ()):
        meaning = ctx.model.meaning_of(value)
        symbol = meaning.symbols.get(ctx.layout) if meaning is not None else None
        if symbol is None or meaning is None or meaning.name is None:
            raise KbError(
                f"{ctx.subject}: {feature} requires "
                f"{meaning.key if meaning else value}, which has no symbol on {ctx.layout}",
                code=3,
            )
        if feature == FEATURES[0] and meaning.kind == "tbl":
            rows.append(
                _map_domain(_symbol_row("map", meaning.name, symbol, variants, ctx.subject))
            )
        else:
            rows.append(
                _symbol_row(f"{prefix}_symbol", meaning.name, symbol, variants, ctx.subject)
            )
    for entry in props.get("unsupported", ()):
        meaning = ctx.model.meaning_of(entry["symbol"])
        origin = meaning.symbols.get(CANONICAL) if meaning is not None else None
        if origin is None or meaning is None or meaning.name is None:
            raise KbError(
                f"{ctx.subject}: an unsupported entry of {feature} names no meaning "
                f"with a {CANONICAL} symbol",
                code=3,
            )
        rows.append(
            _row(
                "map" if feature == FEATURES[0] else f"{prefix}_symbol",
                meaning.name,
                _RowDetail(
                    source=origin.address,
                    status=UNSUPPORTED,
                    text=_text(entry.get("note"), f"{ctx.subject}: {meaning.key}"),
                ),
            )
        )
    for key, text in props.get("notes", {}).items():
        source, value = home.get(key), props.get(key)
        rows.append(
            _row(
                f"{prefix}_symbol",
                key,
                _RowDetail(
                    source=source if isinstance(source, int) else None,
                    target=value if isinstance(value, int) else None,
                    status=MAPPED if source == value else SPECIFIC,
                    text=_text(text, f"{ctx.subject}: {prefix}_symbol:{key}"),
                ),
            )
        )
    return rows


def _feature_rows(ctx: _CorrCtx, feature: str, target: Target) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    props, prefix = target.props, PREFIX[feature]
    home_target = ctx.model.targets.get((feature, CANONICAL))
    home = home_target.props if home_target is not None else {}
    variants: dict[SymbolKey, str] = {
        entry["symbol"]: entry["variant"] for entry in props.get("variants", ())
    }
    for key, value in props.get("families", {}).items():
        rows.append(
            _map_domain(
                _symbol_row(
                    "map",
                    key,
                    _held(ctx.model, value, ctx.layout, ctx.subject),
                    variants,
                    ctx.subject,
                )
            )
        )
    for key, entry in props.get("hooks", {}).items():
        symbol = _held(ctx.model, entry["hook"], ctx.layout, ctx.subject)
        where = f"{ctx.subject}: {prefix}_hook:{key}"
        status, item = row_item(symbol, where)
        first = ctx.chains[entry["hook"]][0][0] == feature
        rows.append(
            _row(
                f"{prefix}_hook",
                key,
                _RowDetail(
                    source=_origin(symbol),
                    target=symbol.address,
                    stock=f"{ctx.stocks[entry['hook']]:08x}",
                    status=status,
                    text=_text(item.get("note") if first else entry.get("note"), where),
                ),
            )
        )
    for key, value in props.get("symbols", {}).items():
        rows.append(
            _symbol_row(
                f"{prefix}_symbol",
                key,
                _held(ctx.model, value, ctx.layout, ctx.subject),
                variants,
                ctx.subject,
            )
        )
    home_symbols = home.get("symbols", {})
    for key, role in props.get("roles", {}).items():
        if key in ctx.fields:
            continue
        symbol = _held(ctx.model, role["symbol"], ctx.layout, ctx.subject)
        source = home_symbols.get(key) if isinstance(home_symbols, dict) else None
        rows.append(
            _row(
                f"{prefix}_symbol",
                key,
                _RowDetail(
                    source=source.address if isinstance(source, SymbolKey) else None,
                    target=symbol.address,
                    stock=_bytes(symbol),
                    status=SPECIFIC,
                    text=_text(role.get("note"), f"{ctx.subject}: role {key}"),
                ),
            )
        )
    rows.extend(_feature_extra_rows(ctx, feature, target, home, variants))
    return rows


def _telemetry_rows(ctx: _CorrCtx, can: Target | None) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    roles = can.props.get("roles", {}) if can is not None else {}
    unsupported = telemetry_unsupported(ctx.model, can) if can is not None else {}
    for field in ctx.fields:
        meaning = _field_source(ctx.model, field)
        origin = meaning.symbols.get(CANONICAL)
        source = origin.address if origin is not None else None
        where = f"{ctx.subject}: telemetry:{field}"
        if meaning.key in unsupported:
            rows.append(
                _row(
                    "telemetry",
                    field,
                    _RowDetail(
                        source=source,
                        status=UNSUPPORTED,
                        text=_text(unsupported[meaning.key], where),
                    ),
                )
            )
            continue
        if field in roles:
            symbol = _held(ctx.model, roles[field]["symbol"], ctx.layout, ctx.subject)
            rows.append(
                _row(
                    "telemetry",
                    field,
                    _RowDetail(
                        source=source,
                        target=symbol.address,
                        text=_text(roles[field].get("note"), where),
                    ),
                )
            )
            continue
        symbol = meaning.symbols.get(ctx.layout)
        if symbol is not None:
            rows.append(_symbol_row("telemetry", field, symbol, {}, ctx.subject))
            continue
        status = meaning.statuses.get(ctx.layout)
        if status is None:
            raise KbError(f"{where}: {meaning.key} has neither a symbol nor a status", code=3)
        rows.append(
            _row(
                "telemetry",
                field,
                _RowDetail(
                    source=source,
                    status=UNSUPPORTED,
                    text=_text(status.props.get("note"), where),
                ),
            )
        )
    return rows


def correspondence_rows(
    model: Model,
    layout: str,
    targets: Mapping[str, Target],
    fields: Sequence[str],
    stocks: Mapping[SymbolKey, int],
) -> list[dict[str, str]]:
    """The rows of the correspondence file of a layout from its targets."""
    subject = f"the targets of {layout}"
    ctx = _CorrCtx(
        model=model,
        layout=layout,
        fields=fields,
        stocks=stocks,
        chains=_chains(targets),
        subject=subject,
    )
    rows = _allocation_rows(model, targets, subject)
    for feature in FEATURES:
        target = targets.get(feature)
        if target is not None:
            rows.extend(_feature_rows(ctx, feature, target))
    rows.extend(_telemetry_rows(ctx, targets.get("can_telemetry")))
    for feature in FEATURES:
        target = targets.get(feature)
        if target is not None and target.props.get("note"):
            rows.append(
                _row(
                    "capability",
                    feature,
                    _RowDetail(text=_text(target.props["note"], f"{subject}: {feature}")),
                )
            )
    return rows
