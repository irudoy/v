"""Unit tests for direct external graph sync and native `:Kb:DiagnosticBinding` loading."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, cast

import pytest
from kb.model import Builder
from kb.repo import KbError

from kb import _graph_external as ext
from kb import checks, repo, vendor_graph
from kb import compile as kb_compile

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


class _FakeGraph:
    def __init__(
        self,
        *,
        has_legacy: bool = False,
        indexes: list[dict[str, object]] | None = None,
        constraints: list[dict[str, object]] | None = None,
    ):
        self._driver = object()
        self.has_legacy = has_legacy
        self.indexes: list[dict[str, object]] = list(indexes or [])
        self.constraints: list[dict[str, object]] = list(constraints or [])
        self.state: dict[str, str] = {}
        self.queries: list[tuple[str, dict[str, object]]] = []
        self.drained: list[str] = []
        self.created_rows: list[tuple[str, list[object]]] = []
        self.resolved_sources: dict[tuple[str, str], dict[str, str]] = {}

    @property
    def driver(self) -> object:
        return self._driver

    def run(self, query: str, **params: object) -> list[dict[str, object]]:
        self.queries.append((query, dict(params)))
        result: list[dict[str, object]] = []
        if "WHERE (n:Map OR n:Axis" in query:
            result = [{"1": 1}] if self.has_legacy else []
        elif query == "SHOW INDEX INFO":
            result = self.indexes
        elif query == "SHOW CONSTRAINT INFO":
            result = self.constraints
        elif "RETURN s.digest AS digest" in query:
            digest = self.state.get(str(params["key"]))
            result = [] if digest is None else [{"digest": digest}]
        elif "MERGE (s:Kb:LayerState" in query:
            self.state[str(params["key"])] = str(params["digest"])
        elif "UNWIND $rows AS r MATCH (s:" in query:
            raw_rows = params.get("rows", ())
            assert isinstance(raw_rows, list)
            for item in raw_rows:
                assert isinstance(item, dict)
                key = (str(item["diag_key"]), str(item["claim_id"]))
                if key in self.resolved_sources:
                    result.append(
                        {
                            "diag_key": item["diag_key"],
                            "claim_id": item["claim_id"],
                            **self.resolved_sources[key],
                        }
                    )
        return result

    def rows(self, query: str, rows: Sequence[object], **params: object) -> int:
        _ = params
        items = list(rows)
        self.created_rows.append((query, items))
        return len(items)

    def drain(self, match: str) -> int:
        self.drained.append(match)
        return 1


def _binding_model(
    tmp_path: Path,
    *,
    fw_level: str = "code",
    binding_level: str = "code",
    scope: str = "exact-code",
) -> Any:
    (tmp_path / "rom-images").mkdir(parents=True, exist_ok=True)
    (tmp_path / "rom-images" / "homology.toml").write_text(
        '[family.syn]\nkind = "exact-code"\nmcu = "SH7058"\n'
        'members = ["SYN1A", "SYN1B"]\ncanonical = "SYN1A"\n'
        "same_address_inheritance = true\n"
        'exact_ranges = ["0x000000:0x008000"]\nevidence = "fixture"\n'
        'layouts = { syn = "SYN1A" }\n',
        encoding="utf-8",
    )
    (tmp_path / "tools" / "kb").mkdir(parents=True, exist_ok=True)
    (tmp_path / repo.CONFIG).write_text(
        '[mcu.SH7058]\nfn = ["00000000", "00100000"]\nram = ["ffff0000", "ffffffff"]\n',
        encoding="utf-8",
    )
    config = repo.config(tmp_path)
    layouts = repo.layouts(tmp_path)
    b = Builder(
        layouts, kb_compile.spaces(config), {"syn": frozenset({0x20000})}, {}, config=config
    )
    sym = b.symbol("syn", "ram", 0xFFFF1000, "kb/ram/rpm.toml")
    b.name(sym, "rpm", "file", "kb/ram/rpm.toml")
    b.props(sym, {"level": fw_level}, "kb/ram/rpm.toml")
    model = b.finish()
    meaning = model.meaning_of(sym)
    assert meaning is not None
    meaning.tables["diagnostic"] = [
        {
            "id": "SYN-DIAG-001",
            "kind": "runtime_value",
            "label": "DiagnosticParameter",
            "key": "nissan:pid:rpm",
            "claim": {"label": "ParameterDefinition", "id": "claim:rpm"},
            "level": binding_level,
            "applicability": "exact_rom",
            "scope": scope,
            "priority": 100,
            "note": "RPM channel",
            "evidence": [{"kind": "l0", "at": "syn:00020000"}],
        }
    ]
    return model


def test_drain_legacy_graph_skips_clean_db_and_clears_retired_labels() -> None:
    clean = _FakeGraph(has_legacy=False)
    assert not ext.drain_legacy_graph(clean)
    assert clean.drained == []

    # Even with zero legacy nodes, stale indexes and CompatibilityState constraint are dropped
    # while native DiagnosticBinding(key) index stays intact.
    stale_schema = _FakeGraph(
        has_legacy=False,
        indexes=[
            {"label": "Map", "property": ["rom", "addr"]},
            {"label": "Func", "property": ["addr"]},
            {"label": "A2LEntry", "property": ["concept"]},
            {"label": "DiagnosticBinding", "property": ["id"]},
            {"label": "DiagnosticBinding", "property": ["key"]},
            {"label": "CompatibilityState", "property": ["key"]},
            {"label": "Rom", "property": ["id"]},
        ],
        constraints=[
            {"label": "CompatibilityState", "properties": ["key"]},
            {"label": "DiagnosticBinding", "properties": ["key"]},
        ],
    )
    assert ext.drain_legacy_graph(stale_schema)
    assert stale_schema.drained == []
    dropped_constraints = [q for q, _ in stale_schema.queries if q.startswith("DROP CONSTRAINT")]
    assert dropped_constraints == [
        "DROP CONSTRAINT ON (n:CompatibilityState) ASSERT n.key IS UNIQUE"
    ]
    dropped_indexes = [q for q, _ in stale_schema.queries if q.startswith("DROP INDEX")]
    assert dropped_indexes == [
        "DROP INDEX ON :Func(addr)",
        "DROP INDEX ON :Map(rom, addr)",
        "DROP INDEX ON :A2LEntry(concept)",
        "DROP INDEX ON :DiagnosticBinding(id)",
        "DROP INDEX ON :CompatibilityState(key)",
    ]

    dirty = _FakeGraph(has_legacy=True)
    assert ext.drain_legacy_graph(dirty)
    assert "MATCH (n:Map)" in dirty.drained
    assert "MATCH (n:Kb:CompatibilityState)" in dirty.drained


def test_sync_vendor_vocabulary_skips_unchanged_inputs_unless_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for rel in (*ext.VENDOR_CODE, *ext.VENDOR_DATA):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("v1\n", encoding="utf-8")

    calls: list[tuple[object, ...]] = []

    def fake_load(*args: object) -> dict[str, int]:
        calls.append(args)
        return {"VendorEntry": 1, "VendorFact": 1}

    monkeypatch.setattr(ext.vendor_graph, "load", fake_load)
    graph = _FakeGraph()
    first = ext.sync_vendor_vocabulary(graph, tmp_path, full=False, advance=lambda _: None)
    assert first is not None
    assert len(calls) == 1

    # Second incremental run with identical inputs skips reload.
    second = ext.sync_vendor_vocabulary(graph, tmp_path, full=False, advance=lambda _: None)
    assert second is None
    assert len(calls) == 1

    # Input mutation triggers reload.
    (tmp_path / ext.VENDOR_DATA[0]).write_text("v2\n", encoding="utf-8")
    third = ext.sync_vendor_vocabulary(graph, tmp_path, full=False, advance=lambda _: None)
    assert third is not None
    assert len(calls) == 2

    # Full sync always reloads.
    fourth = ext.sync_vendor_vocabulary(graph, tmp_path, full=True, advance=lambda _: None)
    assert fourth is not None
    assert len(calls) == 3


def test_load_diagnostic_bindings_expands_exact_code_siblings_and_checks_confidence(
    tmp_path: Path,
) -> None:
    model = _binding_model(tmp_path, scope="exact-code")
    graph = _FakeGraph()
    graph.resolved_sources[("nissan:pid:rpm", "claim:rpm")] = {
        "name": "Engine Speed",
        "source_applicability": "exact_manual",
        "source_verification": "verified",
        "source_dataset_id": "ds1",
    }
    counts, _, _ = ext.load_diagnostic_bindings(graph, model, advance=lambda _: None)
    assert counts["bindings"] == 2
    created_nodes = graph.created_rows[0][1]
    assert sorted(row["rom"] for row in created_nodes if isinstance(row, dict)) == [
        "SYN1A",
        "SYN1B",
    ]
    assert all(
        row["diagnostic_name"] == "Engine Speed" for row in created_nodes if isinstance(row, dict)
    )

    # Exact-rom scope binds only canonical layout image.
    exact_rom_model = _binding_model(tmp_path, scope="exact-rom")
    graph2 = _FakeGraph()
    graph2.resolved_sources = dict(graph.resolved_sources)
    counts2, _, _ = ext.load_diagnostic_bindings(graph2, exact_rom_model, advance=lambda _: None)
    assert counts2["bindings"] == 1

    # Unknown scope is rejected rather than silently falling back.
    bad_scope_model = _binding_model(tmp_path, scope="exact-image")
    with pytest.raises(KbError, match="unsupported diagnostic binding scope"):
        ext.load_diagnostic_bindings(_FakeGraph(), bad_scope_model, advance=lambda _: None)

    # Binding confidence exceeding firmware symbol confidence is rejected.
    bad_conf = _binding_model(tmp_path, fw_level="candidate", binding_level="code")
    with pytest.raises(KbError, match="exceeds firmware confidence"):
        ext.load_diagnostic_bindings(_FakeGraph(), bad_conf, advance=lambda _: None)

    # Missing corpus claim is rejected.
    with pytest.raises(KbError, match="does not support"):
        ext.load_diagnostic_bindings(_FakeGraph(), model, advance=lambda _: None)


def test_diagnostic_binding_schema_rejects_invalid_fields(tmp_path: Path) -> None:
    valid_model = _binding_model(tmp_path, scope="exact-rom")
    assert checks.schema(valid_model) == []

    bad_cases: list[tuple[dict[str, object], str]] = [
        ({"level": "silicon"}, "level 'silicon'"),
        ({"scope": "exact-image"}, "scope 'exact-image'"),
        ({"kind": "invalid_kind"}, "kind 'invalid_kind'"),
        ({"applicability": "invalid_app"}, "applicability 'invalid_app'"),
        ({"priority": 101}, "priority 101"),
        ({"priority": True}, "priority True"),
        ({"label": "DtcCode", "key": "X1234"}, "DtcCode key 'X1234'"),
        ({"label": "DtcCode", "key": "P123G"}, "DtcCode key 'P123G'"),
    ]
    for overrides, expected in bad_cases:
        model = _binding_model(tmp_path, scope="exact-rom")
        model.meanings[0].tables["diagnostic"][0].update(overrides)
        messages = [issue.message for issue in checks.schema(model)]
        assert any(expected in msg for msg in messages), (overrides, messages)


def test_vendor_graph_check_raises_kb_error_and_load_is_transactional(tmp_path: Path) -> None:
    with pytest.raises(KbError, match="unknown origin") as exc_origin:
        vendor_graph.check([{"vendor": "v", "name": "n", "origin": "bogus"}], [])
    assert exc_origin.value.code == 6

    with pytest.raises(KbError, match="unknown kind") as exc_kind:
        vendor_graph.check([], [{"vendor": "v", "subject": "s", "kind": "bogus"}])
    assert exc_kind.value.code == 6

    with pytest.raises(KbError, match=r"nonunique \(vendor, name\)"):
        vendor_graph.check(
            [
                {"vendor": "v", "name": "n", "origin": "factory"},
                {"vendor": "v", "name": "n", "origin": "factory"},
            ],
            [],
        )

    with pytest.raises(KbError, match=r"nonunique \(vendor, subject\)"):
        vendor_graph.check(
            [],
            [
                {"vendor": "v", "subject": "s", "kind": "const"},
                {"vendor": "v", "subject": "s", "kind": "const"},
            ],
        )

    catalog = tmp_path / "catalog.csv"
    catalog.write_text(
        "vendor,name,doc,section,group,dims,axis_x,axis_y,output,origin,level,concept,source,note\n"
        "ecutek,Main Fuel,d,s,g,2,rpm,load,afr,factory,code,fuel,src,n\n",
        encoding="utf-8",
    )
    facts = tmp_path / "facts.csv"
    facts.write_text(
        "vendor,subject,doc,kind,concept,statement,value,units,applies_to,anchor,note\n"
        "ecutek,Rev Limit,d,const,rev,stmt,7500,rpm,HR,a,n\n",
        encoding="utf-8",
    )

    events: list[str] = []

    class _FakeResult:
        def __init__(self, count: int) -> None:
            self._count = count

        def single(self) -> dict[str, object]:
            return {"n": self._count}

        def __iter__(self) -> Any:
            return iter(())

    class _FakeTx:
        def __init__(self, entry_count: int, fact_count: int) -> None:
            self._counts = {"VendorEntry": entry_count, "VendorFact": fact_count}
            self.committed = False

        def run(self, query: str, /, **params: object) -> _FakeResult:
            _ = params
            if "DETACH DELETE" in query:
                events.append("tx:delete")
            elif "MERGE" in query:
                events.append("tx:merge")
            elif "RETURN count(e)" in query:
                events.append("tx:count_e")
                return _FakeResult(self._counts["VendorEntry"])
            elif "RETURN count(f)" in query:
                events.append("tx:count_f")
                return _FakeResult(self._counts["VendorFact"])
            return _FakeResult(0)

        def commit(self) -> None:
            self.committed = True
            events.append("tx:commit")

    class _FakeDriver:
        def __init__(self, entry_count: int, fact_count: int) -> None:
            self.tx = _FakeTx(entry_count, fact_count)

        @contextmanager
        def session(self) -> Any:
            driver = self

            class _Sess:
                def run(self, query: str, /, **params: object) -> _FakeResult:
                    _ = params
                    if query.startswith("CREATE INDEX"):
                        events.append("session:index")
                    else:
                        events.append("session:other")
                    return _FakeResult(0)

                @contextmanager
                def begin_transaction(self) -> Any:
                    events.append("tx:begin")
                    yield driver.tx

            yield _Sess()

    ok_driver = _FakeDriver(1, 1)
    counts = vendor_graph.load(cast("Any", ok_driver), "HR", catalog, facts)
    assert counts == {"VendorEntry": 1, "VendorFact": 1}
    assert ok_driver.tx.committed is True
    first_tx = events.index("tx:begin")
    assert all(ev == "session:index" for ev in events[:first_tx])
    assert events[first_tx:] == [
        "tx:begin",
        "tx:delete",
        "tx:delete",
        "tx:merge",
        "tx:merge",
        "tx:count_e",
        "tx:count_f",
        "tx:commit",
    ]

    bad_driver = _FakeDriver(1, 0)
    with pytest.raises(KbError, match="vendor vocabulary audit failed") as exc_audit:
        vendor_graph.load(cast("Any", bad_driver), "HR", catalog, facts)
    assert exc_audit.value.code == 6
    assert bad_driver.tx.committed is False
