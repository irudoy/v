"""Bounded refusal contracts for the compiler's retained graph layers."""

import importlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from kb.repo import KbError

from kb import compatibility, compatibility_state, fingerprint, graph


def test_group_framework_inputs_are_covered_by_common_freshness():
    assert set(compatibility.FRAMEWORK) <= set(fingerprint.inputs())


@pytest.mark.parametrize("failure", ["loader", "changed-source", None])
def test_freshness_is_published_only_after_complete_exact_construction(monkeypatch, failure):
    events = []
    source = SimpleNamespace(run=lambda query, **params: events.append((query, params)))
    held = fingerprint.Fingerprint("held", {})

    def layers(*args):
        events.append("all layers")
        if failure == "loader":
            raise KbError("binding source is missing")
        return {"retained": ({"facts": 1}, 0.0, {})}

    monkeypatch.setattr(compatibility, "load", layers)
    monkeypatch.setattr(
        fingerprint,
        "compute",
        lambda root: fingerprint.Fingerprint(
            "changed" if failure == "changed-source" else "held", {}
        ),
    )
    monkeypatch.setattr(fingerprint, "head", lambda root: ("commit", {}))
    if failure:
        with pytest.raises(KbError):
            graph.publish(
                cast("Any", source), cast("Any", "model"), held, Path("/unused"), {}, True
            )
        assert events == ["all layers"]
    else:
        result = graph.publish(
            cast("Any", source), cast("Any", "model"), held, Path("/unused"), {}, True
        )
        assert result["retained"][0] == {"facts": 1}
        assert events[0] == "all layers"
        assert len(events) == 2
        assert events[1][0] == "CREATE (m:Kb:Meta) SET m = $props"
        assert events[1][1]["props"]["fingerprint"] == "held"


def test_current_graph_reuses_all_layers_without_reconstruction(monkeypatch):
    def unexpected(*args):
        pytest.fail("unchanged graph reconstructs its retained layers")

    monkeypatch.setattr(compatibility, "load", unexpected)
    held = fingerprint.Fingerprint("held", {})
    monkeypatch.setattr(fingerprint, "compute", lambda root: held)
    monkeypatch.setattr(fingerprint, "head", lambda root: ("commit", {}))
    source = SimpleNamespace(run=lambda *args, **kwargs: None)
    assert (
        graph.publish(cast("Any", source), cast("Any", "model"), held, Path("/unused"), {}, False)
        == {}
    )


def test_publish_passes_structured_progress_to_retained_layers(monkeypatch):
    stages = []
    held = fingerprint.Fingerprint("held", {})

    def layers(*args, progress):
        progress("fixture accesses")
        return {}

    monkeypatch.setattr(compatibility, "load", layers)
    monkeypatch.setattr(fingerprint, "compute", lambda root: held)
    monkeypatch.setattr(fingerprint, "head", lambda root: ("commit", {}))
    source = SimpleNamespace(run=lambda *args, **kwargs: None)
    graph.publish(
        cast("Any", source),
        cast("Any", "model"),
        held,
        Path("/unused"),
        {},
        True,
        progress=stages.append,
    )
    assert stages == ["fixture accesses", "validating source fingerprint"]


def test_layer_sources_bind_corpora_and_builders_but_exclude_owned_registry_files(tmp_path):
    for path in (
        "refs/diagnostics/sample/source_pack.toml",
        "refs/diagnostics/sample/parameters.csv",
        "refs/diagnostics/sample/fragments.jsonl",
        "defs/registries/JK08A.funcs.csv",
        "defs/registries/OTHER.funcs.csv",
    ):
        full = tmp_path / path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text("unchanged fixture")
    selected = set(compatibility.inputs(tmp_path))
    assert "defs/registries/JK08A.funcs.csv" not in selected
    assert "defs/registries/OTHER.funcs.csv" in selected
    assert "refs/diagnostics/sample/source_pack.toml" in selected
    assert "refs/diagnostics/sample/parameters.csv" in selected
    assert "refs/diagnostics/sample/fragments.jsonl" in selected
    assert set(compatibility.MODULES) <= selected


def test_catalog_paths_are_selected_from_exact_model_views_without_reading_stale_output(tmp_path):
    path = tmp_path / "defs/registries/JK08A.funcs.csv"
    chosen = Path("/model-view/JK08A.funcs.csv")
    assert (
        compatibility.selected_path({"defs/registries/JK08A.funcs.csv": chosen}, path, tmp_path)
        == chosen
    )
    assert (
        compatibility.selected_path({}, tmp_path / "defs/registries/OTHER.funcs.csv", tmp_path)
        == tmp_path / "defs/registries/OTHER.funcs.csv"
    )


def test_image_registry_resolves_paths_beside_its_own_catalog(tmp_path):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from mapkit import rom

    path = tmp_path / "roms.csv"
    path.write_text("rom,path,sha256\nTEST,nested/image.bin,declared\n")
    rows = rom.registry(path)
    assert rows[0]["path"] == str(tmp_path / "nested/image.bin")


def test_compatibility_layer_drops_legacy_func_and_xref_loaders():
    assert compatibility_state.VERSION == 3
    assert "tools/memgraph/load_graph.py" not in compatibility.MODULES
    assert "tools/memgraph/load_xrefs.py" not in compatibility.MODULES
    assert "tools/kb/src/kb/adapters/curated.py" not in compatibility.MODULES
    builders = compatibility.modules()
    assert "functions" not in builders
    assert "accesses" not in builders


def test_load_code_ensure_sources_validates_against_l0_and_merges_structural_stubs(tmp_path):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "memgraph"))
    load_code = importlib.import_module("load_code")
    provenance = importlib.import_module("provenance")
    claim_key, parse_evidence = provenance.ClaimKey, provenance.parse_evidence

    l0_dir = tmp_path / "l0"
    l0_dir.mkdir()
    (l0_dir / "funcs.csv").write_text(
        "addr,size,is_thunk,is_external\n00020000,16,false,false\n00020100,32,true,false\n",
        encoding="utf-8",
    )
    (l0_dir / "xrefs.csv").write_text(
        "func_addr,periph_addr,kind\n00020000,ffff1000,read\n00020000,ffffd040,read\n",
        encoding="utf-8",
    )

    class FakeTx:
        def __init__(self):
            self.calls = []

        def run(self, query, **params):
            self.calls.append((query, params))
            return []

    funcs = [{"addr": "00020000"}]
    vars_ = [{"addr": "ffff1000"}]
    claims = [
        {
            "claim": claim_key("TEST", "Func", "00020000", "confidence"),
            "level": "code",
            "tokens": parse_evidence(
                "consumer:00020100@structural;writes:ffffd040@structural;"
                "consumer:00020999@structural;writes:ffff9999@structural",
                "confidence",
                "fixture",
            ),
            "strict": True,
            "path": "fixture",
        }
    ]

    tx = FakeTx()
    load_code.ensure_sources(tx, "TEST", funcs, vars_, [], [], claims=claims, l0_dir=l0_dir)
    func_rows = next(params["rows"] for query, params in tx.calls if "MERGE (n:Func" in query)
    reg_rows = next(params["rows"] for query, params in tx.calls if "MERGE (n:Reg" in query)
    assert [row["addr"] for row in func_rows] == ["00020000", "00020100"]
    assert [row["addr"] for row in reg_rows] == ["ffff1000", "ffffd040"]
    assert reg_rows[1]["region"] == "CAN"
    assert reg_rows[1]["name"] == "HCAN0_RXPR"

    # Missing reviewed func fails closed against l0 funcs.csv.
    with pytest.raises(load_code.LoadError, match="do not resolve to :Func"):
        load_code.ensure_sources(
            FakeTx(),
            "TEST",
            [{"addr": "0002dead"}],
            [],
            [],
            [],
            claims=[],
            l0_dir=l0_dir,
        )


def test_load_diagnostic_bindings_merges_validated_structural_stubs_from_l0(tmp_path):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "memgraph"))
    bindings = importlib.import_module("load_diagnostic_bindings")

    l0_dir = tmp_path / "l0"
    l0_dir.mkdir()
    (l0_dir / "funcs.csv").write_text(
        "addr,size,is_thunk,is_external\n00035856,48,false,false\n",
        encoding="utf-8",
    )
    (l0_dir / "xrefs.csv").write_text(
        "func_addr,periph_addr,kind\n00035856,ffff1234,read\n",
        encoding="utf-8",
    )
    rows = bindings.validate_rows(
        [
            {
                "id": "sample-binding",
                "kind": "runtime_value",
                "firmware_label": "Reg",
                "firmware_addr": "ffff11ae",
                "diagnostic_label": "DiagnosticParameter",
                "diagnostic_key": "diagnostic-parameter:semantic:eng-speed",
                "source_claim_label": "ParameterDefinition",
                "source_claim_id": "manual:eng-speed",
                "confidence": "code",
                "applicability": "exact_rom",
                "rom_scope": "exact-rom",
                "priority": "50",
                "evidence": (
                    "consumer:00035856@structural;writes:ffff1234@structural;"
                    "consumer:0003ffff@structural"
                ),
                "note": "",
            }
        ],
        "fixture.csv",
    )

    class FakeResult(list[Any]):
        def consume(self):
            return None

    class FakeTx:
        def __init__(self):
            self.calls = []

        def run(self, query, **params):
            self.calls.append((query, params))
            return FakeResult()

    tx = FakeTx()
    bindings.ensure_structural_targets(tx, "TEST", rows, l0_dir)
    func_rows = next(params["rows"] for query, params in tx.calls if "MERGE (n:Func" in query)
    reg_rows = next(params["rows"] for query, params in tx.calls if "MERGE (n:Reg" in query)
    assert [row["addr"] for row in func_rows] == ["00035856"]
    assert [row["addr"] for row in reg_rows] == ["ffff1234"]
    assert reg_rows[0]["region"] == "RAM"
