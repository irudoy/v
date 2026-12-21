"""Derive, validate, and query the firmware architecture model.

`defs/registries/JK08A.architecture.toml` projects the owned architecture entities. This
module validates that view against the ledger projections and supplies node
and edge helpers. Placed native meanings extend the reviewed inventory when
they have no legacy ledger row. The view places reviewed functions, declares peripheral
endpoints, and binds calculation chains with effects and signs. Layout
atlases read actual symbols and relations from kb through `graph_atlas.py`.
"""

from __future__ import annotations

import sys
import tomllib
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from kb import compile as kb_compile
from kb import repo
from tools.memgraph import provenance
from tools.romviz.architecture_cli import (
    _command_block,
    _command_blocks,
    _command_chains,
    _command_check,
    _command_impact,
    _command_json,
    _command_node,
    _command_path,
    _command_suggest,
    _describe,
    _print_check,
    _resolve_query,
    run_cli,
)
from tools.romviz.architecture_loaders import _ArchitectureLoaderMixin
from tools.romviz.architecture_queries import _ArchitectureQueryMixin
from tools.romviz.architecture_schema import (
    ADDRESS_RE,
    BLOCK_KEYS,
    CHAIN_KEYS,
    CONTRACT_PREFIX,
    DEFAULT_SOURCE,
    DIRECTIONS,
    EDGE_KINDS,
    EFFECTS,
    ENDPOINT_KEYS,
    EVIDENCE_COLUMNS,
    FLOW_KINDS,
    ID_RE,
    IO_BASE,
    KIND_ORDER,
    LABEL_KINDS,
    LANES,
    NODE_KINDS,
    RAM_BASE,
    REFERENCE_RE,
    REVIEWED_KINDS,
    ROM_LIMIT,
    ROOT,
    SCHEMA_VERSION,
    SIGNS,
    SOURCE_KEYS,
    SPEC_ADDRESS_RE,
    STAGE_KEYS,
    STEP_KEYS,
    TOP_KEYS,
    UNATTRIBUTED_STAGE,
    ArchitectureError,
    Block,
    Chain,
    Edge,
    Endpoint,
    Ledgers,
    Node,
    Stage,
    Step,
    _contract_statement,
    _display_path,
    _normalize,
    _read_csv,
    _repo_path,
    address_kind,
    chain_domain,
    combine_sign,
    first_sentence,
    merge_signs,
    spec_addresses,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = [
    "ADDRESS_RE",
    "BLOCK_KEYS",
    "CHAIN_KEYS",
    "CONTRACT_PREFIX",
    "DEFAULT_SOURCE",
    "DIRECTIONS",
    "EDGE_KINDS",
    "EFFECTS",
    "ENDPOINT_KEYS",
    "EVIDENCE_COLUMNS",
    "FLOW_KINDS",
    "ID_RE",
    "IO_BASE",
    "KIND_ORDER",
    "LABEL_KINDS",
    "LANES",
    "NODE_KINDS",
    "RAM_BASE",
    "REFERENCE_RE",
    "REVIEWED_KINDS",
    "ROM_LIMIT",
    "ROOT",
    "SCHEMA_VERSION",
    "SIGNS",
    "SOURCE_KEYS",
    "SPEC_ADDRESS_RE",
    "STAGE_KEYS",
    "STEP_KEYS",
    "TOP_KEYS",
    "UNATTRIBUTED_STAGE",
    "Architecture",
    "ArchitectureError",
    "Block",
    "Chain",
    "Edge",
    "Endpoint",
    "Ledgers",
    "Node",
    "Stage",
    "Step",
    "_command_block",
    "_command_blocks",
    "_command_chains",
    "_command_check",
    "_command_impact",
    "_command_json",
    "_command_node",
    "_command_path",
    "_command_suggest",
    "_contract_statement",
    "_describe",
    "_display_path",
    "_normalize",
    "_print_check",
    "_read_csv",
    "_repo_path",
    "_resolve_query",
    "address_kind",
    "chain_domain",
    "combine_sign",
    "first_sentence",
    "load",
    "main",
    "merge_signs",
    "spec_addresses",
]


class Architecture(_ArchitectureLoaderMixin, _ArchitectureQueryMixin):
    """Curated functional structure bound to the derived ledger graph."""

    def __init__(self, source: str | Path = DEFAULT_SOURCE) -> None:
        self.source = _repo_path(source)
        self.errors: list[str] = []
        with self.source.open("rb") as handle:
            self.raw: dict[str, object] = tomllib.load(handle)
        sources = self._check_top()
        rom = self.raw.get("rom", "")
        summary = self.raw.get("summary", "")
        self.rom = rom if isinstance(rom, str) else ""
        self.summary = summary if isinstance(summary, str) else ""
        self.ledgers = Ledgers(sources, self.rom)
        self.nodes: dict[str, Node] = {}
        self.edges: dict[tuple[str, str, str], Edge] = {}
        self._spec_cache: dict[str, set[str]] = {}
        self._load_nodes()
        self._load_native_nodes()
        self._load_edges()
        self._index_edges()
        self.stages = self._load_stages()
        self.blocks = self._load_blocks()
        self.endpoints = self._load_endpoints()
        self.chains = self._load_chains()
        self._check_coverage()
        self._derive_blocks()
        self._check_map_attribution()
        self.flows = self._derive_flows()
        for chain in self.chains:
            chain.impact = self._chain_impact(chain)

    # Source schema.

    def _error(self, message: str) -> None:
        self.errors.append(f"{_display_path(self.source)}: {message}")

    def _check_top(self) -> dict[str, str]:
        raw = self.raw
        missing = sorted({"schema_version", "rom", "sources", "stage", "block"} - set(raw))
        extra = sorted(set(raw) - TOP_KEYS)
        if raw.get("schema_version") != SCHEMA_VERSION or missing or extra:
            raise ArchitectureError(
                [
                    (
                        f"{_display_path(self.source)}: unsupported architecture source; "
                        f"schema_version={raw.get('schema_version')!r}; "
                        f"missing={missing}; extra={extra}"
                    )
                ]
            )
        sources = raw["sources"]
        if (
            not isinstance(sources, dict)
            or set(sources) != set(SOURCE_KEYS)
            or not all(
                isinstance(key, str) and isinstance(value, str) for key, value in sources.items()
            )
        ):
            raise ArchitectureError(
                [f"{_display_path(self.source)}: sources must name exactly {list(SOURCE_KEYS)}"]
            )
        typed_sources: dict[str, str] = {
            key: value
            for key, value in sources.items()
            if isinstance(key, str) and isinstance(value, str)
        }
        missing_files = [
            value for value in typed_sources.values() if not _repo_path(value).is_file()
        ]
        if missing_files:
            raise ArchitectureError(
                [
                    f"{_display_path(self.source)}: missing ledger source {value}"
                    for value in missing_files
                ]
            )
        return typed_sources

    def _table(
        self,
        context: str,
        value: object,
        keys: frozenset[str],
        required: frozenset[str],
    ) -> dict[str, object] | None:
        if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
            self._error(f"{context} must be a table")
            return None
        table: dict[str, object] = {
            key: item for key, item in value.items() if isinstance(key, str)
        }
        missing = sorted(required - set(table))
        extra = sorted(set(table) - keys)
        if missing or extra:
            self._error(f"{context}: missing={missing}; extra={extra}")
            return None
        return table

    def _text(
        self,
        context: str,
        value: Mapping[str, object],
        name: str,
        *,
        required: bool = True,
    ) -> str:
        text = value.get(name, "")
        if not isinstance(text, str) or (required and not text.strip()):
            self._error(f"{context}.{name} must be a nonempty string")
            return ""
        return " ".join(text.split())

    def _identifier(
        self,
        context: str,
        value: Mapping[str, object],
        seen: set[str],
    ) -> str:
        identifier = value.get("id", "")
        if not isinstance(identifier, str) or not ID_RE.fullmatch(identifier):
            self._error(f"{context}.id {identifier!r} is not a lowercase kebab identifier")
            return ""
        if identifier in seen:
            self._error(f"{context}.id {identifier!r} is duplicated")
        seen.add(identifier)
        return identifier

    def _list(
        self,
        context: str,
        value: Mapping[str, object],
        name: str,
    ) -> tuple[str, ...]:
        items = value.get(name, [])
        if not isinstance(items, list):
            self._error(f"{context}.{name} must be an array of strings")
            return ()
        strings: list[str] = []
        for item in items:
            if not isinstance(item, str):
                self._error(f"{context}.{name} must be an array of strings")
                return ()
            strings.append(item.strip())
        return tuple(strings)

    def _specs(self, context: str, value: Mapping[str, object]) -> tuple[str, ...]:
        specs = self._list(context, value, "specs")
        for spec in specs:
            if not _repo_path(spec).is_file():
                self._error(f"{context}.specs names missing file {spec}")
        return specs

    # Ledger nodes.

    def _add_node(self, node: Node) -> Node:
        self.nodes[node.id] = node
        return node

    def _load_nodes(self) -> None:
        ledgers = self.ledgers
        path = _display_path(ledgers.paths["functions"])
        for addr, row in ledgers.functions.items():
            self._add_node(
                Node(
                    id=f"function:{addr}",
                    kind="function",
                    addr=addr,
                    label=first_sentence(
                        row["semantics"] or _contract_statement(row), f"FUN_{addr}"
                    ),
                    text=row["semantics"],
                    note=row.get("note", ""),
                    confidence=row.get("confidence", ""),
                    role=row.get("role", ""),
                    source=f"{path}:{row['_line']}",
                    meta={
                        "contract": row.get("contract", ""),
                        "contractConfidence": row.get("contract_conf", ""),
                    },
                )
            )
        path = _display_path(ledgers.paths["findings"])
        for addr, row in ledgers.findings.items():
            presentation = ledgers.presentation.get(addr, {})
            ledger = ledgers.map_rows.get(addr, {})
            self._add_node(
                Node(
                    id=f"map:{addr}",
                    kind="map",
                    addr=addr,
                    label=presentation.get("name")
                    or first_sentence(row["semantics"], f"Map 0x{int(addr, 16):X}"),
                    text=row["semantics"],
                    note=row.get("note", ""),
                    confidence=row.get("confidence", ""),
                    role=row.get("role", ""),
                    units=row.get("units", ""),
                    source=f"{path}:{row['_line']}",
                    meta={
                        "category": presentation.get("category", ""),
                        "dimension": ledger.get("dim", ""),
                        "storage": row.get("storagetype", ""),
                        "scale": row.get("scale_expr", ""),
                        "scaleConfidence": row.get("scale_conf", ""),
                        "family": row.get("family", ""),
                    },
                )
            )
        path = _display_path(ledgers.paths["axes"])
        for addr, row in ledgers.axes.items():
            units = row.get("units", "")
            kind_name = row.get("kind", "").replace("_", " ").strip()
            self._add_node(
                Node(
                    id=f"axis:{addr}",
                    kind="axis",
                    addr=addr,
                    label=(
                        units
                        if units and units != "raw"
                        else f"{kind_name.capitalize() or 'Axis'} axis 0x{int(addr, 16):X}"
                    ),
                    text=row.get("note", ""),
                    confidence=row.get("scale_conf", ""),
                    role=row.get("kind", ""),
                    units=units,
                    source=f"{path}:{row['_line']}",
                    meta={"scale": row.get("scale_expr", "")},
                )
            )
        path = _display_path(ledgers.paths["variables"])
        for addr, row in ledgers.variables.items():
            kind = "register" if int(addr, 16) >= IO_BASE else "signal"
            self._add_node(
                Node(
                    id=f"{kind}:{addr}",
                    kind=kind,
                    addr=addr,
                    label=first_sentence(row["semantics"], f"0x{int(addr, 16):08X}"),
                    text=row["semantics"],
                    note=row.get("note", ""),
                    confidence=row.get("confidence", ""),
                    units=row.get("units", ""),
                    source=f"{path}:{row['_line']}",
                )
            )

    def _reviewed_id(
        self,
        addr: str,
        kinds: tuple[str, ...] = REVIEWED_KINDS,
    ) -> str | None:
        for kind in kinds:
            node_id = f"{kind}:{addr}"
            if node_id in self.nodes:
                return node_id
        return None

    def _load_native_nodes(self) -> None:
        """Placed canonical owners without a legacy row remain reviewed.

        Legacy rows retain their node metadata and relation contract. A native
        placement must resolve to an owned home-layout symbol, rather than an
        address appearing only in a literal, L0, or another layout.
        """
        knowledge = kb_compile.cached(repo.ROOT)
        kinds = {"fn": "function", "tbl": "map", "axis": "axis", "ram": "signal", "reg": "register"}
        for meaning in sorted(knowledge.meanings, key=lambda item: item.key):
            if not meaning.props.get("block") or meaning.kind not in kinds:
                continue
            symbol = meaning.symbols.get("7mfk")
            if symbol is None:
                continue
            owners = sorted(source for source in meaning.sources if source.startswith("kb/"))
            if not owners:
                continue
            kind, addr = kinds[meaning.kind], f"{symbol.address:08x}"
            node_id = f"{kind}:{addr}"
            if node_id in self.nodes:
                continue
            summary = symbol.value("summary") or ""
            self._add_node(
                Node(
                    id=node_id,
                    kind=kind,
                    addr=addr,
                    label=first_sentence(summary, meaning.name or addr),
                    text=summary,
                    note="\n".join(symbol.value("note") or ()),
                    confidence=symbol.value("level") or "",
                    role=symbol.value("role") or "",
                    units=symbol.value("unit") or "",
                    source=";".join(owners),
                    meta={"meaning": meaning.key, "layout": "7mfk", "origin": "kb"},
                )
            )

    def _unreviewed(self, addr: str) -> str:
        kind = address_kind(addr)
        node_id = f"{kind}:{addr}"
        if node_id not in self.nodes:
            names = {
                "ram": "Unreviewed RAM",
                "io": "Unreviewed I/O register",
                "rom": "Unreviewed ROM",
                "other": "Unreviewed address",
            }
            self._add_node(
                Node(
                    id=node_id,
                    kind=kind,
                    addr=addr,
                    label=f"{names[kind]} 0x{int(addr, 16):08X}",
                )
            )
        return node_id

    def _token_target(self, role: str, addr: str) -> str:
        kinds = tuple(kind for label in provenance.EDGE_ROLES[role] for kind in LABEL_KINDS[label])
        return self._reviewed_id(addr, kinds) or self._reviewed_id(addr) or self._unreviewed(addr)

    # Derived relations.

    def _add_edge(self, source: str, target: str, kind: str, role: str, origin: str) -> None:
        if source == target:
            return
        edge = self.edges.get((source, target, kind))
        if edge is None:
            edge = self.edges[(source, target, kind)] = Edge(source, target, kind)
        edge.roles.add(role)
        edge.origins.add(origin)

    @staticmethod
    def _edge_rule(row_kind: str, role: str, target_kind: str) -> tuple[bool, str] | None:
        """Return (reverse, kind) for one evidence token, or None to skip it.

        `reverse` is true when data moves from the token target to the row.
        """
        target_class = (
            "code"
            if target_kind in {"function", "rom"}
            else "table"
            if target_kind in {"map", "axis"}
            else "data"
        )
        fixed: dict[str, tuple[bool, str]] = {
            "indexed_by": (True, "data"),
            "from_map": (True, "data"),
            "selector": (True, "control"),
            "threshold": (True, "control"),
            "base": (False, "pair"),
        }
        if role in fixed:
            return fixed[role]
        if row_kind == "function":
            function_rules: dict[str, tuple[bool, str]] = {
                "writes": (False, "data"),
                "trace": (False, "call"),
                "consumer": (False, "call") if target_class == "code" else (True, "data"),
            }
            return function_rules.get(role)
        other_rules: dict[str, tuple[bool, str]] = {
            "trace": (False, "access"),
            "writes": (True, "data") if target_class == "code" else (False, "data"),
            "consumer": (False, "data"),
        }
        return other_rules.get(role)

    def _load_row_evidence_edges(
        self,
        row_id: str,
        row: Mapping[str, str],
        columns: tuple[tuple[str, str], ...],
        path: str,
    ) -> None:
        row_kind = self.nodes[row_id].kind
        for prop, column in columns:
            text = row.get(column, "") or ""
            if not text.strip():
                continue
            context = f"{path}:{row['_line']}"
            try:
                tokens = provenance.parse_evidence(text, prop, context)
            except provenance.ProvenanceError as error:
                self._error(f"evidence cannot be parsed: {error}")
                continue
            for token in tokens:
                if not token.is_dependency or token.target_addr is None:
                    continue
                target = self._token_target(token.role, token.target_addr)
                rule = self._edge_rule(row_kind, token.role, self.nodes[target].kind)
                if rule is None:
                    continue
                reverse, kind = rule
                source, sink = (target, row_id) if reverse else (row_id, target)
                self._add_edge(source, sink, kind, token.role, context)

    def _load_map_edges(self) -> None:
        ledgers = self.ledgers
        path = _display_path(ledgers.paths["maps"])
        for addr, row in ledgers.map_rows.items():
            map_id = f"map:{addr}"
            if map_id not in self.nodes:
                self._error(f"{path}:{row['_line']}: map {addr} has no findings row")
                continue
            context = f"{path}:{row['_line']}"
            for accessor in filter(None, (row.get("accessors") or "").split(";")):
                normalized = _normalize(accessor.strip())
                target = self._reviewed_id(normalized, ("function",)) or self._unreviewed(
                    normalized
                )
                self._add_edge(map_id, target, "data", "accessor", context)
            for column in ("axis_x", "axis_y"):
                for axis in filter(None, (row.get(column) or "").split(";")):
                    normalized = _normalize(axis.strip())
                    axis_id = self._reviewed_id(normalized, ("axis",)) or self._unreviewed(
                        normalized
                    )
                    self._add_edge(axis_id, map_id, "data", column, context)

    def _load_edges(self) -> None:
        ledgers = self.ledgers
        for ledger, columns in EVIDENCE_COLUMNS.items():
            path = _display_path(ledgers.paths[ledger])
            for addr, row in ledgers.rows[ledger].items():
                row_id = {
                    "functions": f"function:{addr}",
                    "findings": f"map:{addr}",
                    "axes": f"axis:{addr}",
                    "variables": self._reviewed_id(addr, ("signal", "register")),
                }[ledger]
                if row_id is None:
                    continue
                self._load_row_evidence_edges(row_id, row, columns, path)
        self._load_map_edges()

    def _index_edges(self) -> None:
        self.outgoing: defaultdict[str, list[Edge]] = defaultdict(list)
        self.incoming: defaultdict[str, list[Edge]] = defaultdict(list)
        self.adjacent: defaultdict[str, set[str]] = defaultdict(set)
        for edge in self.edges.values():
            self.outgoing[edge.source].append(edge)
            self.incoming[edge.target].append(edge)
            self.adjacent[edge.source].add(edge.target)
            self.adjacent[edge.target].add(edge.source)


def load(source: str | Path = DEFAULT_SOURCE, *, strict: bool = True) -> Architecture:
    """Load an architecture source; strict mode raises on any gate error."""
    architecture = Architecture(source)
    if strict and architecture.errors:
        raise ArchitectureError(architecture.errors)
    return architecture


def main(argv: Sequence[str] | None = None) -> int:
    return run_cli(Architecture, argv=argv, default_source=DEFAULT_SOURCE)


if __name__ == "__main__":
    raise SystemExit(main())
