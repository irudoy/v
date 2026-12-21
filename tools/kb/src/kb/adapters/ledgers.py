"""The JK08A ledgers (tools/kb/SPEC.md, sections 7.8 and 14).

`kb.tokens` owns the token grammar. `dependency` owns the dependency-role
mapping shared by this importer and `kb.ledger_projection`.
`tools/kb/projections.toml` registers the generated ledger views.

Every row is a symbol of layout `7mfk` whose meaning takes the row's keys.
Terminal evidence tokens become evidence items of the symbol, and dependency
tokens become links stored at the end that the link type names, or `trace`
evidence. A token target without a row becomes an implicit symbol. An axis
that a call of the accessor census passes is `code` with `l0` identity
evidence at the first such call, and `candidate` otherwise.

The `units` of a `vars` row becomes `unit` unless the converted numeric
telemetry source owns its unit, including its absence, or a legacy telemetry
profile states it (`telemetry_units` of the stash).
"""

from __future__ import annotations

import csv
import importlib.util
import io
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

from kb import derive, tokens, vocab
from kb.adapters import curated, native

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from kb.model import Builder, SymbolKey

DTC_DECODER = Path("tools/mapkit/dtc_projection.py")

LAYOUT = "7mfk"
PATHS = {
    name: Path(f"defs/registries/JK08A.{name}.csv")
    for name in ("funcs", "vars", "findings", "axes", "dtc", "diagnostic-bindings")
}
DATUM = ("ram", "reg", "tbl", "axis", "const")
LEGACY_KINDS = {"Func": ("fn",), "Reg": ("ram", "reg"), "Map": ("tbl",), "Axis": ("axis",)}
UNITS = f"{__name__}.units"


class _DtcDecoder(Protocol):
    LAYOUTS: Path
    DtcProjectionError: type[Exception]

    def canonical_tables(self, root: Path) -> object: ...
    def canonical_evidence(
        self,
        row: Mapping[str, str],
        tables: object,
        image_size: int,
    ) -> object: ...


def _dtc_decoder(root: Path) -> _DtcDecoder:
    name = "kb_dtc_projection"
    spec = importlib.util.spec_from_file_location(name, root / DTC_DECODER)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {DTC_DECODER.as_posix()}")
    module = importlib.util.module_from_spec(spec)
    # Dataclasses resolve their annotations through sys.modules.
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return cast("_DtcDecoder", module)


def inputs(root: Path) -> list[str]:
    return [
        path.as_posix()
        for path in (
            *PATHS.values(),
            curated.DIRECTORY / "7mfk.csv",
            DTC_DECODER,
            _dtc_decoder(root).LAYOUTS,
        )
    ]


def _clean_rows(reader: csv.DictReader[str]) -> Iterator[dict[str, str]]:
    for row in reader:
        yield {str(k): "" if v is None else str(v) for k, v in row.items() if k is not None}


def rows(
    root: Path,
    name: str,
    overlay: Mapping[Path, str | None] | None = None,
) -> Iterator[dict[str, str]]:
    if overlay is not None and PATHS[name] in overlay:
        text = overlay[PATHS[name]]
        if text is not None:
            yield from _clean_rows(csv.DictReader(io.StringIO(text)))
            return
    with (root / PATHS[name]).open(newline="", encoding="utf-8") as source:
        yield from _clean_rows(csv.DictReader(source))


def _address(text: str) -> int:
    return int(text, 16)


def _integer(text: str | None) -> int | None:
    return int(text) if text not in (None, "") else None


def _level(text: str) -> str | None:
    return text or None


class _TokenRecorder:
    def __init__(self, b: Builder, pending: list[object], manual: Sequence[str]) -> None:
        self.b = b
        self.pending = pending
        self.manual = manual

    def record(
        self,
        key: SymbolKey,
        row: Mapping[str, str],
        columns: Sequence[str],
        src: str,
        *,
        typed: bool = False,
    ) -> None:
        for column in columns:
            try:
                parsed = tokens.parse(row.get(column) or "")
            except tokens.TokenError as error:
                self.b.issue("schema", src, key.key, f"{column}: {error}")
                continue
            supports = tokens.SUPPORTS[column]
            for token in parsed:
                if token.role in tokens.DEPENDENCY:
                    self.b.row_tokens[(key.layout, key.address)].add((token.role, token.address))
                    self.pending.append((key, token, supports, src))
                    continue
                item = tokens.evidence(token, key.layout, self.manual)
                if item is not None:
                    item = {"kind": item.pop("kind"), "supports": supports, **item}
                    if not typed and token.role not in tokens.TYPED_TERMINAL:
                        item["legacy"] = token.text
                    self.b.symbol(key.layout, key.kind, key.address, src, evidence=[item])


def _declare_funcs(b: Builder, root: Path, recorder: _TokenRecorder) -> None:
    src = PATHS["funcs"].as_posix()
    for row in rows(root, "funcs", b.overlay):
        key = b.symbol(LAYOUT, "fn", _address(row["addr"]), src)
        b.props(
            key,
            {
                "role": row["role"],
                "summary": row["semantics"],
                "contract": row["contract"],
                "contract_level": _level(row["contract_conf"]),
                "level": _level(row["confidence"]),
                "note": row["note"],
            },
            src,
        )
        recorder.record(key, row, ("evidence", "contract_evidence"), src)


def _declare_vars(b: Builder, root: Path, recorder: _TokenRecorder) -> None:
    src = PATHS["vars"].as_posix()
    units = b.stash.setdefault(UNITS, [])
    for row in rows(root, "vars", b.overlay):
        address = _address(row["addr"])
        kind = b.data_kind(LAYOUT, address)
        if kind is None:
            b.issue("symbols", src, row["addr"], "a variable outside RAM and the peripherals")
            continue
        key = b.symbol(LAYOUT, kind, address, src)
        b.props(
            key,
            {
                "summary": row["semantics"],
                "level": _level(row["confidence"]),
                "note": row["note"],
            },
            src,
        )
        units.append((key, row["units"], src))
        recorder.record(key, row, ("evidence",), src)


def _declare_findings(b: Builder, root: Path, recorder: _TokenRecorder) -> None:
    src = PATHS["findings"].as_posix()
    for row in rows(root, "findings", b.overlay):
        key = b.symbol(LAYOUT, "tbl", _address(row["addr"]), src)
        b.props(
            key,
            {
                "access": row["family"] or "explicit",
                "cols": _integer(row["width"]),
                "rows": _integer(row["height"]),
                "storage": vocab.storage(row["storagetype"]),
                "role": row["role"],
                "level": _level(row["confidence"]),
                "summary": row["semantics"],
                "unit": row["units"],
                "scale": row["scale_expr"],
                "to_raw": row["to_byte"],
                "scale_level": _level(row["scale_conf"]),
                "note": row["note"],
            },
            src,
        )
        recorder.record(key, row, ("evidence", "scale_evidence"), src)
        if row["accessor"]:
            recorder.pending.append((key, "accessor", _address(row["accessor"]), src))


def _declare_axes(b: Builder, root: Path, recorder: _TokenRecorder) -> None:
    src = PATHS["axes"].as_posix()
    for row in rows(root, "axes", b.overlay):
        address = _address(row["addr"])
        call = native.census_call(LAYOUT, root, {address})
        key = b.symbol(LAYOUT, "axis", address, src, evidence=[call] if call is not None else [])
        b.props(
            key,
            {
                "quantity": row["kind"],
                "unit": row["units"],
                "scale": row["scale_expr"],
                "to_raw": row["to_byte"],
                "scale_level": _level(row["scale_conf"]),
                "level": "code" if call is not None else "candidate",
                "note": row["note"],
            },
            src,
        )
        recorder.record(key, row, ("scale_evidence",), src)


def _declare_dtc(b: Builder, root: Path, recorder: _TokenRecorder) -> None:
    src = PATHS["dtc"].as_posix()
    dtc_projection = _dtc_decoder(root)
    tables = dtc_projection.canonical_tables(root)
    image_size = len(derive.image_bytes(b.layouts[LAYOUT], root))
    seen: set[int | None] = set()
    for row in rows(root, "dtc", b.overlay):
        try:
            dtc_projection.canonical_evidence(row, tables, image_size)
        except dtc_projection.DtcProjectionError as error:
            b.issue("schema", src, f"index {row.get('index', '')}", str(error))
            continue
        index = _integer(row["index"])
        if index in seen:
            b.issue("schema", src, f"index {row.get('index', '')}", f"duplicate index {index}")
            continue
        seen.add(index)
        key = b.symbol(
            LAYOUT,
            "dtc",
            _address(row["record_addr"]),
            src,
            props={
                "index": index,
                "attribute": row["attribute_addr"],
            },
        )
        b.props(
            key,
            {
                "code": row["dtc"],
                "group": row["group"],
                "disabled": row["disabled_attribute"],
                "level": _level(row["confidence"]),
                "title": row["note"],
            },
            src,
        )
        recorder.record(key, row, ("evidence",), src, typed=True)


def _declare_diagnostic_bindings(b: Builder, root: Path, recorder: _TokenRecorder) -> None:
    src = PATHS["diagnostic-bindings"].as_posix()
    for row in rows(root, "diagnostic-bindings", b.overlay):
        address = _address(row["firmware_addr"])
        kinds = LEGACY_KINDS.get(row["firmware_label"])
        if kinds is None:
            b.issue("schema", src, row["id"], f"firmware_label {row['firmware_label']!r}")
            continue
        kind = b.data_kind(LAYOUT, address) if kinds == ("ram", "reg") else kinds[0]
        if kind is None:
            b.issue("symbols", src, row["id"], "a binding outside RAM and the peripherals")
            continue
        key = b.symbol(LAYOUT, kind, address, src)
        evidence_list: list[dict[str, object]] = []
        binding: dict[str, object] = {
            "id": row["id"],
            "kind": row["kind"],
            "label": row["diagnostic_label"],
            "key": row["diagnostic_key"],
            "claim": {"label": row["source_claim_label"], "id": row["source_claim_id"]},
            "applicability": row["applicability"],
            "scope": row["rom_scope"],
            "priority": _integer(row["priority"]),
            "level": _level(row["confidence"]),
            "note": row["note"],
            "evidence": evidence_list,
        }
        try:
            parsed = tokens.parse(row["evidence"])
        except tokens.TokenError as error:
            b.issue("schema", src, row["id"], f"evidence: {error}")
            parsed = []
        for token in parsed:
            if token.role in tokens.DEPENDENCY:
                recorder.pending.append((key, ("diagnostic", binding), token, src))
                continue
            item = tokens.evidence(token, LAYOUT, recorder.manual)
            if item is not None:
                if token.role not in tokens.TYPED_TERMINAL:
                    item["legacy"] = token.text
                evidence_list.append(item)
        b.table(key, "diagnostic", binding, src)


def declare(b: Builder, root: Path) -> None:
    curated.declare_layout(b, root, LAYOUT)
    pending = b.stash.setdefault(__name__, [])
    manual = b.config.get("tokens", {}).get("manual", ())
    recorder = _TokenRecorder(b, pending, manual)
    _declare_funcs(b, root, recorder)
    _declare_vars(b, root, recorder)
    _declare_findings(b, root, recorder)
    _declare_axes(b, root, recorder)
    _declare_dtc(b, root, recorder)
    _declare_diagnostic_bindings(b, root, recorder)


def relate(b: Builder, root: Path) -> None:
    _ = root
    scaled = b.stash.get("telemetry_units", ())
    for key, unit, src in b.stash.get(UNITS, ()):
        if key not in scaled:
            b.props(key, {"unit": unit}, src)
    for entry in b.stash.get(__name__, ()):
        if entry[1] == "accessor":
            key, _, address, src = entry
            to = b.resolve(key.layout, address, ("fn",), src)
            if to is None:
                b.issue("references", src, key.key, f"accessor {address:08x} is no function entry")
            else:
                b.link(key, "reader", to, src, props={"role": "accessor"})
            continue
        if isinstance(entry[1], tuple):
            key, (_, binding), token, src = entry
            to = b.resolve(key.layout, token.address, tokens.TARGET_KINDS[token.role], src)
            if to is None:
                b.issue("references", src, binding["id"], f"{token.text}: no symbol")
                continue
            binding["evidence"].append(
                {
                    "kind": "trace",
                    "to": to,
                    "relies": token.relies,
                    "note": token.role,
                    "legacy": token.text,
                }
            )
            continue
        key, token, supports, src = entry
        relate_token(b, key, token, supports, src)


def relate_token(
    b: Builder,
    row: SymbolKey,
    token: tokens.Token,
    supports: str,
    src: str,
) -> None:
    """Resolve a ledger token and apply `dependency` or trace evidence."""
    role = token.role
    if token.address is None:
        b.issue("references", src, row.key, f"{token.text}: dependency token has no address")
        return
    to = b.resolve(row.layout, token.address, tokens.TARGET_KINDS[role], src)
    if to is None:
        b.issue(
            "references",
            src,
            row.key,
            f"{token.text}: no symbol of kind {'/'.join(tokens.TARGET_KINDS[role])} "
            f"at {row.layout}:{token.address:08x}",
        )
        return
    if role == "trace":
        b.symbol(
            row.layout,
            row.kind,
            row.address,
            src,
            evidence=[
                {
                    "kind": "trace",
                    "supports": supports,
                    "to": to,
                    "relies": token.relies,
                    "legacy": token.text,
                }
            ],
        )
        return
    owner, type_, target, stated, props = dependency(row, to, token, supports, b.row_tokens)
    b.link(owner, type_, target, src, props=props, stated=stated)


def _dependency_from_map(
    row: SymbolKey,
    to: SymbolKey,
    row_tokens: Mapping[tuple[str, int], set[tuple[str, int | None]]],
) -> tuple[SymbolKey, str, SymbolKey, str, dict[str, object]] | None:
    if row.kind in ("ram", "reg") and to.kind in ("tbl", "axis"):
        table_tokens = row_tokens.get((to.layout, to.address), set())
        if ("indexed_by", row.address) in table_tokens:
            return to, "index", row, "to", {}
        if ("writes", row.address) in table_tokens:
            return row, "lookup", to, "owner", {}
        return row, "input", to, "owner", {}
    if row.kind == "fn" and to.kind in ("tbl", "axis"):
        return to, "reader", row, "to", {}
    return None


def _dependency_writes(
    row: SymbolKey,
    to: SymbolKey,
) -> tuple[SymbolKey, str, SymbolKey, str, dict[str, object]] | None:
    rk, tk = row.kind, to.kind
    if rk in ("ram", "reg") and tk == "fn":
        return row, "writer", to, "owner", {}
    if rk == "fn" and tk in ("ram", "reg"):
        return to, "writer", row, "to", {}
    if rk in ("tbl", "axis") and tk in ("ram", "reg"):
        return to, "lookup", row, "to", {}
    return None


def _dependency_indexed_by(
    row: SymbolKey,
    to: SymbolKey,
) -> tuple[SymbolKey, str, SymbolKey, str, dict[str, object]] | None:
    rk, tk = row.kind, to.kind
    if rk in ("tbl", "axis") and tk in ("ram", "reg"):
        return row, "index", to, "owner", {}
    if rk in ("ram", "reg") and tk in DATUM:
        return row, "input", to, "owner", {}
    if rk == "fn" and tk in ("ram", "reg"):
        return to, "reader", row, "to", {"role": "indexed_by"}
    return None


def _dependency_match(
    row: SymbolKey,
    to: SymbolKey,
    token: tokens.Token,
    row_tokens: Mapping[tuple[str, int], set[tuple[str, int | None]]],
) -> tuple[SymbolKey, str, SymbolKey, str, dict[str, object]] | None:
    role, rk, tk = token.role, row.kind, to.kind
    result: tuple[SymbolKey, str, SymbolKey, str, dict[str, object]] | None = None
    if role == "writes":
        result = _dependency_writes(row, to)
    elif role == "indexed_by":
        result = _dependency_indexed_by(row, to)
    elif role == "from_map":
        result = _dependency_from_map(row, to, row_tokens)
    elif role == "consumer" and rk in DATUM and tk == "fn":
        result = (row, "reader", to, "owner", {})
    elif role == "selector" and tk in DATUM:
        result = (row, "selector", to, "owner", {})
    elif role == "threshold" and tk in vocab.LINK_TYPES["threshold"][1]:
        result = (row, "threshold", to, "owner", {})
    elif role == "base" and rk == "ram" and tk == "ram":
        result = (row, "base", to, "owner", {"offset": token.offset or 0})
    return result


def dependency(
    row: SymbolKey,
    to: SymbolKey,
    token: tokens.Token,
    supports: str,
    row_tokens: Mapping[tuple[str, int], set[tuple[str, int | None]]],
) -> tuple[SymbolKey, str, SymbolKey, str, dict[str, object]]:
    """The canonical link and claiming end selected by one legacy token.

    This function owns the dependency-role mapping for legacy import and
    `kb.ledger_projection` validation of selected ledger claims.
    """
    props: dict[str, object] = {"relies": token.relies, "supports": supports}
    matched = _dependency_match(row, to, token, row_tokens)
    if matched is None:
        return row, "depends", to, "owner", {**props, "role": token.role}
    owner, type_, target, stated, extra = matched
    return owner, type_, target, stated, {**props, **extra}
