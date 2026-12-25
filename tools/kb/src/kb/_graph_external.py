"""Direct external graph layers and native `:Kb:DiagnosticBinding` loader.

Invokes `kb.diagnostics_graph` and `kb.vendor_graph` directly from `kb sync`
with digest checkpoints on `:Kb:LayerState`, materializes native
`:Kb:DiagnosticBinding` nodes directly from compiled KB meanings, and drains
retired legacy compatibility labels, indexes, and constraints when upgrading an
existing database.
"""

from __future__ import annotations

import hashlib
import time
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, cast

from kb import diagnostics_graph, repo, tokens, vendor_graph
from kb.model import SymbolKey
from kb.values import properties

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from pathlib import Path

    from kb.model import Meaning, Model, Symbol

    SummaryEntry = tuple[dict[str, int], float, dict[str, int]]


class _GraphLike(Protocol):
    @property
    def driver(self) -> object: ...

    def run(self, query: str, **params: object) -> list[dict[str, object]]: ...
    def rows(self, query: str, rows: Sequence[object], **params: object) -> int: ...
    def drain(self, match: str) -> int: ...


STATE_LABEL = "LayerState"
FIRMWARE_LABELS = {"fn": "Func", "ram": "Reg", "reg": "Reg", "tbl": "Map", "axis": "Axis"}
LEVEL_RANK = {"pattern": 0, "candidate": 1, "code": 2, "silicon": 3}

DIAGNOSTIC_SOURCES: dict[str, tuple[str, dict[str, str]]] = {
    "DiagnosticParameter": ("id", {"ParameterDefinition": "DEFINES"}),
    "DtcCode": ("code", {"DtcDefinition": "DEFINES", "RomDtcDescriptor": "ENCODES"}),
    "CanSignal": ("id", {"CanSignalDefinition": "DEFINES", "CanSignalBinding": "BINDS_SIGNAL"}),
}

CORPUS_CODE = (
    "tools/kb/src/kb/diagnostics_io.py",
    "tools/kb/src/kb/diagnostics_corpus.py",
    "tools/kb/src/kb/diagnostics_projection.py",
    "tools/kb/src/kb/diagnostics_graph.py",
    "tools/memgraph/docker-compose.yml",
)
VENDOR_CODE = (
    "tools/kb/src/kb/vendor_graph.py",
    "tools/memgraph/docker-compose.yml",
)
VENDOR_DATA = (
    "refs/vendor/catalog.csv",
    "refs/vendor/facts.csv",
)
LEGACY_LABELS = ("Map", "Axis", "Interp", "Func", "Reg", "A2LEntry")
LEGACY_INDEXES: tuple[tuple[str, tuple[str, ...]], ...] = (
    *(
        (label, props)
        for label in ("Func", "Reg", "Map", "Axis", "Interp")
        for props in (("addr",), ("rom",), ("rom", "addr"))
    ),
    ("A2LEntry", ("concept",)),
    ("A2LEntry", ("family",)),
    ("A2LEntry", ("name",)),
    ("DiagnosticBinding", ("id",)),
    ("CompatibilityState", ("key",)),
)
LEGACY_UNIQUE_CONSTRAINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("CompatibilityState", ("key",)),
)


def inputs(root: Path = repo.ROOT) -> list[str]:
    """External corpus, vendor vocabulary, and census runtime code paths for fingerprinting."""
    found = set(CORPUS_CODE) | set(VENDOR_CODE) | set(VENDOR_DATA)
    found.add("tools/romcore/src/romcore/rom.py")
    directory = root / "refs/diagnostics"
    if directory.is_dir():
        found.update(
            path.relative_to(root).as_posix()
            for path in directory.rglob("*")
            if path.is_file() and path.suffix in (".toml", ".csv", ".jsonl")
        )
    return sorted(found)


def _files_digest(root: Path, paths: Sequence[str], scope: str) -> str:
    hasher = hashlib.sha256()
    hasher.update(f"scope:{scope}\n".encode())
    for rel in sorted(paths):
        full = root / rel
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\0")
        if full.is_file():
            hasher.update(hashlib.sha256(full.read_bytes()).hexdigest().encode("ascii"))
        else:
            hasher.update(b"ABSENT")
        hasher.update(b"\n")
    return hasher.hexdigest()


def _layer_state(graph: _GraphLike, key: str) -> str | None:
    rows = graph.run(
        f"MATCH (s:Kb:{STATE_LABEL} {{key: $key}}) RETURN s.digest AS digest",
        key=key,
    )
    if not rows:
        return None
    digest = rows[0].get("digest")
    return str(digest) if isinstance(digest, str) else None


def _set_layer_state(graph: _GraphLike, key: str, digest: str) -> None:
    graph.run(
        f"MERGE (s:Kb:{STATE_LABEL} {{key: $key}}) "
        "SET s.digest = $digest, s.producer = 'derived', s.src = 'compiler'",
        key=key,
        digest=digest,
    )


def _listed(item: object) -> list[object]:
    if item is None:
        return []
    return list(item) if isinstance(item, list) else [item]


def drain_legacy_graph(graph: _GraphLike) -> bool:
    """Remove retired compatibility nodes, indexes, and constraints if present."""
    changed = False
    check = graph.run(
        "MATCH (n) WHERE (n:Map OR n:Axis OR n:Interp OR n:Func OR n:Reg "
        "OR n:A2LEntry OR n:CompatibilityState "
        "OR (n:DiagnosticBinding AND NOT n:Kb)) RETURN 1 LIMIT 1"
    )
    if check:
        for label in LEGACY_LABELS:
            graph.drain(f"MATCH (n:{label})")
        graph.drain("MATCH (n:DiagnosticBinding) WHERE NOT n:Kb")
        graph.drain("MATCH (n:Kb:CompatibilityState)")
        graph.run(
            "MATCH (r:Rom)-[e:ANNOTATIONS_FROM|CODE_FROM|HAS_DIAGNOSTIC_BINDING]->() DELETE e"
        )
        graph.run(
            "MATCH (r:Rom) REMOVE r.annotation_source, r.source_kind, r.source_evidence, "
            "r.target_sha256, r.source_sha256, r.source_ranges, r.code_rom"
        )
        changed = True
    constraints = {
        (
            str(row.get("label")),
            tuple(str(p) for p in _listed(row.get("properties") or row.get("property"))),
        )
        for row in graph.run("SHOW CONSTRAINT INFO")
        if row.get("label")
    }
    for label, props in LEGACY_UNIQUE_CONSTRAINTS:
        if (label, props) in constraints:
            prop_expr = (
                f"n.{props[0]}"
                if len(props) == 1
                else "(" + ", ".join(f"n.{p}" for p in props) + ")"
            )
            graph.run(f"DROP CONSTRAINT ON (n:{label}) ASSERT {prop_expr} IS UNIQUE")
            changed = True
    indexes = {
        (str(row.get("label")), tuple(str(p) for p in _listed(row.get("property"))))
        for row in graph.run("SHOW INDEX INFO")
        if row.get("label")
    }
    for label, props in LEGACY_INDEXES:
        if (label, props) in indexes:
            graph.run(f"DROP INDEX ON :{label}({', '.join(props)})")
            changed = True
    return changed


def sync_diagnostic_corpus(
    graph: _GraphLike,
    root: Path,
    *,
    full: bool,
    advance: Callable[[str], None],
) -> tuple[bool, SummaryEntry | None]:
    """Run `kb.diagnostics_graph.load` directly when inputs changed."""
    directory = root / "refs/diagnostics"
    data_files = (
        [
            path.relative_to(root).as_posix()
            for path in sorted(directory.rglob("*"))
            if path.is_file() and path.suffix in (".toml", ".csv", ".jsonl")
        ]
        if directory.is_dir()
        else []
    )
    expected = _files_digest(root, [*CORPUS_CODE, *data_files], "diagnostic_corpus")
    if not full and _layer_state(graph, "diagnostic_corpus") == expected:
        return False, None
    advance("diagnostic corpus")
    started = time.monotonic()
    driver = cast("diagnostics_graph.DriverLike", graph.driver)
    counts = diagnostics_graph.load(driver, directory)
    _set_layer_state(graph, "diagnostic_corpus", expected)
    advance("diagnostic corpus complete")
    return True, (counts, time.monotonic() - started, {})


def sync_vendor_vocabulary(
    graph: _GraphLike,
    root: Path,
    *,
    full: bool,
    advance: Callable[[str], None],
) -> SummaryEntry | None:
    """Run `kb.vendor_graph.load` directly when inputs changed."""
    expected = _files_digest(root, [*VENDOR_CODE, *VENDOR_DATA], "vendor_vocabulary")
    if not full and _layer_state(graph, "vendor_vocabulary") == expected:
        return None
    advance("vendor vocabulary")
    started = time.monotonic()
    driver = cast("vendor_graph.DriverLike", graph.driver)
    counts = vendor_graph.load(
        driver,
        "HR",
        root / "refs/vendor/catalog.csv",
        root / "refs/vendor/facts.csv",
    )
    _set_layer_state(graph, "vendor_vocabulary", expected)
    advance("vendor vocabulary complete")
    return (counts, time.monotonic() - started, {})


def _format_trace_evidence(item: Mapping[str, object]) -> str:
    to = item.get("to")
    address = f"{to.address:08x}" if isinstance(to, SymbolKey) else str(to)
    relies = next(
        (key for key, val in tokens.RELIES.items() if val == item.get("relies")),
        str(item.get("relies") or "confidence"),
    )
    return f"{item.get('note', 'trace')}:{address}@{relies}"


def _format_evidence_item(item: Mapping[str, object]) -> str:
    kind = str(item.get("kind") or "")
    result = kind
    if kind in ("l0", "l0-context", "unverified-site"):
        result = "site:" + str(item["at"]).split(":")[1]
    elif kind == "rom-bytes":
        result = f"rom_const:{str(item['at']).split(':')[1]}={item['value']}"
    elif kind == "unbound-constant":
        result = f"rom_const:{item['value']}"
    elif kind in ("spec", "arithmetic", "manual", "hardware"):
        value = item.get("key", item.get("value"))
        prefix = "hardware-results:" if kind == "hardware" else ""
        result = f"spec:{prefix}{value}"
    elif kind == "registry":
        result = f"registry:{item.get('path', item.get('value'))}"
    elif kind == "test":
        result = f"test:{item['path']}#{item['key']}"
    elif kind == "trace":
        result = _format_trace_evidence(item)
    return result


def _format_binding_evidence(items: Sequence[object]) -> str:
    parts = [_format_evidence_item(item) for item in items if isinstance(item, Mapping)]
    return tokens.canonical("; ".join(parts))


def _resolve_diagnostic_sources(
    graph: _GraphLike,
    candidates: Sequence[dict[str, object]],
) -> dict[tuple[str, str, str, str], dict[str, str]]:
    grouped: defaultdict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    for row in candidates:
        diag_label = str(row["diagnostic_label"])
        claim_label = str(row["source_claim_label"])
        if diag_label not in DIAGNOSTIC_SOURCES:
            raise repo.KbError(f"{row['local_id']}: unsupported diagnostic_label {diag_label!r}", 6)
        _, claims = DIAGNOSTIC_SOURCES[diag_label]
        if claim_label not in claims:
            raise repo.KbError(
                f"{row['local_id']}: {claim_label!r} cannot support {diag_label}", code=6
            )
        grouped[(diag_label, claim_label)].add(
            (str(row["diagnostic_key"]), str(row["source_claim_id"]))
        )
    resolved: dict[tuple[str, str, str, str], dict[str, str]] = {}
    for (diag_label, claim_label), pairs in sorted(grouped.items()):
        key_prop, claims = DIAGNOSTIC_SOURCES[diag_label]
        rel = claims[claim_label]
        query = (
            "UNWIND $rows AS r "
            f"MATCH (s:{claim_label} {{id: r.claim_id}})-[:{rel}]->"
            f"(d:{diag_label} {{{key_prop}: r.diag_key}}) "
            "RETURN r.diag_key AS diag_key, r.claim_id AS claim_id, "
            "coalesce(s.name, s.title, d.name, d.code, d.id) AS name, "
            "coalesce(s.applicability_status, '') AS source_applicability, "
            "coalesce(s.verification_status, '') AS source_verification, "
            "coalesce(s.dataset_id, '') AS source_dataset_id"
        )
        payload = [{"diag_key": dk, "claim_id": cid} for dk, cid in sorted(pairs)]
        for hit in graph.run(query, rows=payload):
            resolved[(diag_label, str(hit["diag_key"]), claim_label, str(hit["claim_id"]))] = {
                "diagnostic_name": str(hit.get("name") or ""),
                "source_applicability": str(hit.get("source_applicability") or ""),
                "source_verification": str(hit.get("source_verification") or ""),
                "source_dataset_id": str(hit.get("source_dataset_id") or ""),
            }
    return resolved


def _binding_roms(model: Model, layout_id: str, scope: str) -> list[str]:
    layout = model.layouts.get(layout_id)
    if layout is None:
        return []
    if scope == "exact-code":
        return sorted(layout.images)
    if scope == "exact-rom":
        return [layout.image]
    raise repo.KbError(f"{layout_id}: unsupported diagnostic binding scope {scope!r}", code=6)


def iter_binding_meanings(
    model: Model,
    *,
    layout: str | None = None,
) -> Iterator[tuple[Meaning, Symbol, str, list[dict[str, Any]]]]:
    """Yield `(meaning, home_symbol, fw_label, bindings)` for static diagnostic bindings."""
    for meaning in model.meanings:
        bindings = meaning.tables.get("diagnostic")
        if bindings is None or not bindings or meaning.name in (None, ""):
            continue
        if layout is not None and meaning.home != layout:
            continue
        symbol = meaning.symbols.get(meaning.home)
        if symbol is None:
            continue
        fw_label = FIRMWARE_LABELS.get(symbol.kind)
        if fw_label is None:
            continue
        yield meaning, symbol, fw_label, bindings


@dataclass
class _BindingTarget:
    model: Model
    meaning: Meaning
    symbol: Symbol
    fw_label: str
    fw_prop: str
    fw_level: str


def _collect_binding_candidates(
    model: Model,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    rows: list[dict[str, object]] = []
    cite_rows: list[dict[str, object]] = []
    for meaning, symbol, fw_label, bindings in iter_binding_meanings(model):
        fw_prop = "scale_conf" if symbol.kind == "axis" else "confidence"
        fw_level = str(
            (symbol.value("scale_level") if symbol.kind == "axis" else symbol.value("level")) or ""
        )
        target = _BindingTarget(model, meaning, symbol, fw_label, fw_prop, fw_level)
        for binding in bindings:
            _append_binding(target, binding, rows, cite_rows)
    return rows, cite_rows


def _append_binding(
    target: _BindingTarget,
    binding: Mapping[str, object],
    rows: list[dict[str, object]],
    cite_rows: list[dict[str, object]],
) -> None:
    level = str(binding["level"])
    if target.fw_level not in LEVEL_RANK or LEVEL_RANK[target.fw_level] < LEVEL_RANK.get(level, 99):
        raise repo.KbError(
            f"{binding['id']}: binding confidence {level!r} "
            f"exceeds firmware {target.fw_prop}={target.fw_level!r}",
            code=6,
        )
    claim = binding["claim"]
    if not isinstance(claim, Mapping):
        raise repo.KbError(f"{binding['id']}: diagnostic binding lacks claim table", code=6)
    scope = str(binding["scope"])
    evidence_items = binding.get("evidence", ())
    evidence_seq = evidence_items if isinstance(evidence_items, list | tuple) else ()
    evidence_text = _format_binding_evidence(evidence_seq)
    src = sorted(target.meaning.sources) or ["model"]
    for rom_name in _binding_roms(target.model, target.symbol.layout, scope):
        key = f"{rom_name}:{binding['id']}"
        rows.append(
            {
                "key": key,
                "local_id": str(binding["id"]),
                "rom": rom_name,
                "layout": target.symbol.layout,
                "meaning_key": target.meaning.key,
                "symbol_key": target.symbol.key.key,
                "firmware_kind": target.symbol.kind,
                "firmware_label": target.fw_label,
                "firmware_addr": f"{target.symbol.address:08x}",
                "kind": str(binding["kind"]),
                "confidence": level,
                "applicability": str(binding["applicability"]),
                "rom_scope": scope,
                "priority": int(str(binding["priority"])),
                "diagnostic_label": str(binding["label"]),
                "diagnostic_key": str(binding["key"]),
                "source_claim_label": str(claim["label"]),
                "source_claim_id": str(claim["id"]),
                "firmware_confidence_prop": target.fw_prop,
                "firmware_confidence": target.fw_level,
                "evidence": evidence_text,
                "note": str(binding.get("note") or ""),
                "producer": "claim",
                "src": src,
            }
        )
        cite_rows.extend(
            {
                "from": key,
                "to": item["to"].key,
                "props": properties(
                    {
                        "kind": item.get("kind"),
                        "supports": item.get("supports"),
                        "relies": item.get("relies"),
                        "producer": "claim",
                        "src": src,
                    }
                ),
            }
            for item in evidence_seq
            if isinstance(item, Mapping) and isinstance(item.get("to"), SymbolKey)
        )


def load_diagnostic_bindings(
    graph: _GraphLike,
    model: Model,
    advance: Callable[[str], None],
) -> SummaryEntry:
    """Materialize native `:Kb:DiagnosticBinding` nodes and validate corpus edges."""
    advance("diagnostic bindings")
    started = time.monotonic()
    graph.drain("MATCH (n:Kb:DiagnosticBinding)")
    candidates, cite_rows = _collect_binding_candidates(model)
    if not candidates:
        return ({"bindings": 0}, time.monotonic() - started, {})
    resolved = _resolve_diagnostic_sources(graph, candidates)
    node_rows: list[dict[str, object]] = []
    for row in candidates:
        lookup = (
            str(row["diagnostic_label"]),
            str(row["diagnostic_key"]),
            str(row["source_claim_label"]),
            str(row["source_claim_id"]),
        )
        source_info = resolved.get(lookup)
        if source_info is None:
            raise repo.KbError(
                f"{row['local_id']}: source claim {row['source_claim_label']}:"
                f"{row['source_claim_id']} does not support "
                f"{row['diagnostic_label']}:{row['diagnostic_key']}",
                code=6,
            )
        node_rows.append({**row, **source_info})

    created = graph.rows(
        "UNWIND $rows AS row CREATE (b:Kb:DiagnosticBinding) SET b = row RETURN count(b) AS count",
        node_rows,
    )
    fw_edges = graph.rows(
        "UNWIND $rows AS row "
        "MATCH (b:Kb:DiagnosticBinding {key: row.key}) "
        "MATCH (s:Kb:Symbol {key: row.symbol_key}) "
        "CREATE (b)-[:BINDS_SYMBOL]->(s) RETURN count(b) AS count",
        node_rows,
    )
    diag_edges = 0
    for diag_label, (key_prop, _) in DIAGNOSTIC_SOURCES.items():
        part = [row for row in node_rows if row["diagnostic_label"] == diag_label]
        if part:
            diag_edges += graph.rows(
                "UNWIND $rows AS row "
                "MATCH (b:Kb:DiagnosticBinding {key: row.key}) "
                f"MATCH (d:{diag_label} {{{key_prop}: row.diagnostic_key}}) "
                "CREATE (b)-[:BINDS_DIAGNOSTIC]->(d) RETURN count(b) AS count",
                part,
            )
    src_edges = 0
    for claim_label in sorted({str(row["source_claim_label"]) for row in node_rows}):
        part = [row for row in node_rows if row["source_claim_label"] == claim_label]
        src_edges += graph.rows(
            "UNWIND $rows AS row "
            "MATCH (b:Kb:DiagnosticBinding {key: row.key}) "
            f"MATCH (s:{claim_label} {{id: row.source_claim_id}}) "
            "CREATE (b)-[:DIAGNOSTIC_SOURCE]->(s) RETURN count(b) AS count",
            part,
        )
    if cite_rows:
        graph.rows(
            "UNWIND $rows AS row "
            "MATCH (b:Kb:DiagnosticBinding {key: row.from}) "
            "MATCH (s:Kb:Symbol {key: row.to}) "
            "CREATE (b)-[r:CITES]->(s) SET r = row.props RETURN count(r) AS count",
            cite_rows,
        )
    expected = len(node_rows)
    if (created, fw_edges, diag_edges, src_edges) != (expected, expected, expected, expected):
        raise repo.KbError(
            f"DiagnosticBinding audit failed: created={created}, symbol={fw_edges}, "
            f"diagnostic={diag_edges}, source={src_edges}, expected={expected}",
            code=6,
        )
    advance("diagnostic bindings complete")
    return ({"bindings": created}, time.monotonic() - started, {})
