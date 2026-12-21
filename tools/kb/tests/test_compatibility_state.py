"""Exact completion, destructive dependency, and primary publication contracts."""

import importlib
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from kb.repo import KbError

from kb import compatibility, fingerprint, graph
from kb import compatibility_state as state


class Projection:
    """Model only completion storage and the retained builders' owned outputs."""

    def __init__(self):
        self.records = {}
        self.events = []
        self.facts = {}
        self.edges = set()
        self.rom_links = {}
        self.indexes = set()
        self.legacy_edges = False
        self.meta = None
        self.driver = self

    def run(self, query, **params):
        self.events.append((query, deepcopy(params)))
        if query.startswith("MATCH (s:Kb:CompatibilityState) RETURN"):
            return list(deepcopy(self.records).values())
        if query.startswith("MATCH (s:Kb:CompatibilityState {key:$key})"):
            self.records.pop(params["key"], None)
        elif query.startswith("MERGE (s:Kb:CompatibilityState"):
            self.records[params["key"]] = deepcopy(params["props"])
        elif query == "MATCH ()-[r:CALLS|USES]->() RETURN 1 LIMIT 1":
            return [{"1": 1}] if self.legacy_edges else []
        elif query == "SHOW INDEX INFO":
            return [
                {"label": label, "property": list(props)} for label, props in sorted(self.indexes)
            ]
        elif query.startswith("DROP INDEX ON :"):
            spec = query.removeprefix("DROP INDEX ON :")
            label, rest = spec.split("(", 1)
            props = tuple(part.strip() for part in rest.rstrip(")").split(",") if part.strip())
            self.indexes.discard((label, props))
        elif "MERGE (r)-[e:CODE_FROM]->(c)" in query:
            self.rom_links[params["rom"]] = params["code_rom"]
        elif "DELETE e" in query and "ANNOTATIONS_FROM|CODE_FROM" in query:
            self.rom_links.pop(params["rom"], None)
        elif query.startswith("MATCH (n:") and "DETACH DELETE n" in query and "rom" in params:
            label = query.split(":", 1)[1].split(" ", 1)[0]
            self.facts.pop((params["rom"], label), None)
            self.edges = {edge for edge in self.edges if (params["rom"], label) not in edge}
        elif "RETURN DISTINCT n.rom AS rom" in query:
            roms = {rom for rom, _ in self.facts}
            if "MATCH (r:Rom)" in query:
                roms.update(self.rom_links)
            return [{"rom": rom} for rom in sorted(roms)]
        elif query == "CREATE (m:Kb:Meta) SET m = $props":
            self.meta = deepcopy(params["props"])
        return []

    def drain(self, query):
        self.events.append((query, {}))
        if query == "MATCH (n:Kb)":
            self.records.clear()
        elif query in ("MATCH (n:Func)", "MATCH (n:Reg)"):
            label = query.split(":", 1)[1].rstrip(")")
            self.facts = {key: value for key, value in self.facts.items() if key[1] != label}
            self.edges = {edge for edge in self.edges if not any(part[1] == label for part in edge)}
            self.legacy_edges = False

    def rows(self, query, rows):
        assert not rows
        return 0


def write(path, text="fixture\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_digest_binds_logical_names_bytes_presence_and_arguments(tmp_path):
    left = write(tmp_path / "first-random-directory/view.csv", "a,b\n1,2\n")
    right = write(tmp_path / "second-random-directory/view.csv", left.read_text())

    def digest(path, name="catalog:Func", values=None):
        return state.Inputs(((name, path),), values or {"rom": "A"}).digest()

    assert digest(left) == digest(right)
    assert digest(left, name="catalog:Reg") != digest(left)
    assert digest(left, values={"rom": "B"}) != digest(left)
    original = digest(left)
    write(left, "a,b\n2,1\n")
    assert digest(left) != original
    left.unlink()
    absent = digest(left)
    write(left, "")
    assert digest(left) != absent
    with pytest.raises(KbError, match="duplicate compatibility input"):
        state.Inputs((("same", left), ("same", right)), {}).digest()
    with pytest.raises(KbError, match="missing compatibility input"):
        state.Inputs((("producer", tmp_path / "missing.py"),), {}, ("producer",)).digest()


def test_failure_invalidates_before_writes_and_preserves_independent_completion(tmp_path):
    source = write(tmp_path / "input")
    inputs = state.Inputs((("source", source),), {})
    projection = Projection()
    completed = state.Completed(projection, lambda text: None)
    completed.run("rom:A", inputs, lambda captured: None, kind="rom", rom="A")
    completed.run("rom:B", inputs, lambda captured: None, kind="rom", rom="B")
    retained = deepcopy(projection.records["rom:B"])
    write(source, "changed\n")

    def fail(captured):
        assert "rom:A" not in projection.records
        assert projection.records["rom:B"] == retained
        raise KbError("loader failure")

    with pytest.raises(KbError, match="loader failure"):
        completed.run("rom:A", inputs, fail, kind="rom", rom="A")
    assert projection.records == {"rom:B": retained}
    resumed = state.Completed(projection, lambda text: None)
    resumed.run("rom:A", inputs, lambda captured: None, kind="rom", rom="A")
    assert set(projection.records) == {"rom:A", "rom:B"}


@pytest.mark.parametrize("drift", ["bytes", "arguments", "inventory"])
def test_drift_never_records_completion(tmp_path, drift):
    source = write(tmp_path / "source")
    values = {"rom": "A"}

    def files():
        return tuple((path.name, path) for path in sorted(tmp_path.iterdir()))

    inputs = state.Inputs(files, values)
    projection = Projection()

    def build(captured):
        if drift == "bytes":
            write(source, "changed\n")
        elif drift == "arguments":
            values["rom"] = "B"
        else:
            write(tmp_path / "new-file")

    with pytest.raises(KbError, match="inputs change"):
        state.Completed(projection, lambda text: None).run(
            "rom:A", inputs, build, kind="rom", rom="A"
        )
    assert not projection.records


def test_captured_bytes_and_arguments_are_immutable_independent_values(tmp_path):
    source = write(tmp_path / "input", "A")
    values = {"items": [1, 2]}
    inputs = state.Inputs((("input", source),), values)
    captured = inputs.capture()
    held = captured.digest()
    write(source, "B")
    values["items"].append(3)
    assert captured.digest() == held
    assert inputs.digest() != held
    with captured.tree(tmp_path, {"input": "nested/input"}) as root:
        target = root / "nested/input"
        assert target.read_text() == "A"
        assert not target.is_symlink()
        assert target.stat().st_ino != source.stat().st_ino
        assert target.stat().st_mode & 0o777 == 0o444
        directory = root
    assert not directory.exists()


def test_captured_tree_refuses_path_escape_and_conflicting_destinations(tmp_path):
    left, right = write(tmp_path / "left", "A"), write(tmp_path / "right", "B")
    captured = state.Inputs((("left", left), ("right", right)), {}).capture()
    for destination in ("../outside", "/absolute", "."):
        with (
            pytest.raises(KbError, match="invalid captured input destination"),
            captured.tree(tmp_path, {"left": destination}),
        ):
            pytest.fail("invalid destination is accepted")
    with (
        pytest.raises(KbError, match="conflicting captured input destination"),
        captured.tree(tmp_path, {"left": "same", "right": "same"}),
    ):
        pytest.fail("conflicting bytes are accepted")
    same = state.Inputs((("left", left), ("alias", left)), {}).capture()
    with same.tree(tmp_path, {"left": "same", "alias": "same"}) as root:
        assert (root / "same").read_text() == "A"


@dataclass(frozen=True)
class Source:
    target: str
    source: str
    kind: str = "exact-code"
    target_sha256: str = "target"
    source_sha256: str = "source"
    ranges: tuple[tuple[int, int], ...] = ((0, 16),)
    evidence: str = "fixture"


@pytest.fixture
def cohorts(tmp_path, monkeypatch):
    root = tmp_path
    projection = Projection()
    for name in set(
        compatibility.FRAMEWORK
        + compatibility.ROM_CODE
        + compatibility.CORPUS_CODE
        + compatibility.EXTERNAL_CODE
    ):
        write(root / name)
    for name in (
        "refs/vendor/catalog.csv",
        "refs/vendor/facts.csv",
        "rom-images/homology.toml",
        "rom-images/roms.csv",
        "refs/diagnostics/pack/source_pack.toml",
        "refs/diagnostics/pack/documents.csv",
    ):
        write(root / name)
    sources = {rom: Source(rom, "A") for rom in ("A", "B")}
    paths = {
        rom: {
            label: root / f"defs/registries/{rom}.{label}.csv"
            for label in ("Func", "Reg", "Map", "Axis", "Interp", "DiagnosticBinding")
        }
        for rom in sources
    }
    for catalogs in paths.values():
        for path in catalogs.values():
            write(path)
    catalog = {}
    layouts = {}
    config = {"l0": {"census": {}}}
    for rom, layout in (("A", "a"), ("B", "b")):
        catalog[rom] = SimpleNamespace(path=write(root / f"rom-images/{rom}.bin"))
        layouts[layout] = SimpleNamespace(id=layout, images=[rom])
        outdir = root / "l0" / layout
        for name in ("funcs.csv", "calls.csv", "xrefs.csv", "accessors.00000001.csv"):
            write(outdir / name)
        write(root / f"tools/ghidra/symbols/{layout}.csv", "addr,name\n00000001,function\n")
        config["l0"]["census"][layout] = {"interp": f"defs/registries/{rom}.Interp.csv"}
    model = SimpleNamespace(layouts=layouts, config=config)
    calls = []
    failure = set()
    mutate = {}

    def loader(label):
        def load(driver, *args, **kwargs):
            rom = args[0] if label not in ("corpus", "vendor") else None
            calls.append((rom, label))
            if (rom, label) in failure:
                raise KbError(f"{rom} {label} fails")
            if label == "corpus":
                assert not any(row["kind"] == "rom" for row in projection.records.values())
                projection.facts = {
                    key: value
                    for key, value in projection.facts.items()
                    if key[1] != "DiagnosticBinding"
                }
                projection.edges = {
                    edge
                    for edge in projection.edges
                    if not any(part[1] == "DiagnosticBinding" for part in edge)
                }
            elif rom:
                assert f"rom:{rom}" not in projection.records
                if label == "maps":
                    projection.facts[(rom, "Map")] = {"value": 42}
                    projection.facts[(rom, "Axis")] = {"value": 12}
                elif label == "claims":
                    assert (rom, "Map") in projection.facts
                    projection.facts[(rom, "Func")] = {"addr": "00000001", "claim": "reviewed"}
                    projection.facts[(rom, "Reg")] = {"addr": "ffff0000"}
                    projection.edges.add(((rom, "Map"), (rom, "Func")))
                elif label == "bindings":
                    projection.facts[(rom, "DiagnosticBinding")] = {"did": "0100"}
                    projection.edges.add(((rom, "DiagnosticBinding"), (rom, "Reg")))
            if (rom, label) in mutate:
                mutate[(rom, label)]()
            return {"facts": 1}

        return load

    builders = {
        name: SimpleNamespace(load=loader(label))
        for name, label in (
            ("diagnostics", "corpus"),
            ("maps", "maps"),
            ("code", "claims"),
            ("bindings", "bindings"),
            ("vendor", "vendor"),
        )
    }
    builders["sources"] = SimpleNamespace(
        resolve=lambda rom, path, *_args: sources[rom],
        verify_image_binding=lambda *args: None,
        definition_paths=lambda source, root: paths[source.target],
    )
    builders["maps"].read_registry = lambda path: [{"kernel": 1}]
    builders["maps"].census_path = lambda directory, kernel: str(
        directory / f"accessors.{kernel:08x}.csv"
    )
    builders["code"].MAP_FIELDS = ["map"]
    builders["code"].AXIS_FIELDS = ["axis"]
    projected = {
        f"defs/registries/{rom}.Interp.csv": catalogs["Interp"] for rom, catalogs in paths.items()
    }

    @contextmanager
    def views(model, root):
        yield projected

    monkeypatch.setattr(compatibility, "modules", lambda root: builders)
    monkeypatch.setattr(compatibility, "views", views)
    monkeypatch.setattr(
        compatibility.repo,
        "images",
        lambda root: {
            rom: SimpleNamespace(path=root / image.path.relative_to(tmp_path))
            for rom, image in catalog.items()
        },
    )
    return SimpleNamespace(
        root=root,
        graph=projection,
        model=model,
        calls=calls,
        failure=failure,
        mutate=mutate,
        paths=paths,
        sources=sources,
        projected=projected,
        builders=builders,
        load=lambda: compatibility.load(
            cast("Any", projection), cast("Any", model), root, lambda text: None
        ),
    )


def test_compatibility_layers_report_structured_start_and_completion(cohorts):
    c = cohorts
    stages = []
    compatibility.load(c.graph, c.model, c.root, lambda text: None, progress=stages.append)
    assert stages.index("A maps") < stages.index("A maps complete")
    assert stages.index("B maps") < stages.index("B maps complete")
    assert "diagnostic corpus" in stages and "vendor vocabulary complete" in stages


def test_changed_common_fingerprint_reuses_all_cohorts_and_exact_outputs(cohorts, monkeypatch):
    c = cohorts
    first = c.load()
    assert len(first) == 8
    assert set(c.graph.records) == {"diagnostic corpus", "rom:A", "rom:B", "external vocabularies"}
    original = deepcopy((c.graph.facts, c.graph.edges, c.graph.records))
    c.calls.clear()
    # store.py is a common compiler input, while exact rendered cohort inputs
    # remain identical. Publication must exercise load(), not unchanged Meta.
    write(c.root / "tools/kb/src/kb/store.py", "changed source-only compiler input\n")
    changed = fingerprint.Fingerprint("different common fingerprint", {})
    monkeypatch.setattr(fingerprint, "compute", lambda root: changed)
    monkeypatch.setattr(fingerprint, "head", lambda root: ("commit", {}))
    assert graph.publish(c.graph, c.model, changed, c.root, {}, True, lambda text: None) == {}
    assert c.calls == []
    assert (c.graph.facts, c.graph.edges, c.graph.records) == original
    assert c.graph.meta["fingerprint"] == changed.value


@pytest.mark.parametrize(
    "dependency", ["l0-funcs", "l0-xrefs", "image", "catalog", "census", "source-model"]
)
def test_only_the_changed_rom_cohort_reloads(cohorts, dependency):
    c = cohorts
    c.load()
    c.calls.clear()
    if dependency == "l0-funcs":
        write(c.root / "l0/b/funcs.csv", "changed\n")
    elif dependency == "l0-xrefs":
        write(c.root / "l0/b/xrefs.csv", "changed\n")
    elif dependency == "image":
        write(c.root / "rom-images/B.bin", "changed\n")
    elif dependency == "catalog":
        write(c.paths["B"]["Func"], "changed\n")
    elif dependency == "census":
        write(c.root / "l0/b/accessors.00000001.csv", "changed\n")
    else:
        c.sources["B"] = Source("B", "A", evidence="different evidence")
    retained = deepcopy((c.graph.facts[("A", "Func")], c.graph.records["rom:A"]))
    c.load()
    assert c.calls == [("B", name) for name in ("maps", "claims", "bindings")]
    assert (c.graph.facts[("A", "Func")], c.graph.records["rom:A"]) == retained


def test_calls_csv_and_curated_names_do_not_trigger_reload(cohorts):
    c = cohorts
    c.load()
    c.calls.clear()
    write(c.root / "l0/b/calls.csv", "changed calls\n")
    write(c.root / "tools/ghidra/symbols/b.csv", "addr,name\n00000001,renamed\n")
    assert c.load() == {}
    assert c.calls == []


def test_unrelated_rom_row_in_catalog_does_not_reload_other_roms(cohorts):
    c = cohorts
    catalog_header = "path,rom,stage,sha256,note\n"
    row_a = "23710-A/A.bin,A,active,aaa,A\n"
    row_b = "23710-B/B.bin,B,active,bbb,B\n"
    write(c.root / "rom-images/roms.csv", catalog_header + row_a + row_b)
    c.load()
    c.calls.clear()
    # Adding a third ROM row leaves both A and B current.
    write(
        c.root / "rom-images/roms.csv",
        catalog_header + row_a + row_b + "23710-C/C.bin,C,parked,ccc,C\n",
    )
    c.load()
    assert c.calls == []
    # Changing B's row reloads only B.
    write(
        c.root / "rom-images/roms.csv", catalog_header + row_a + "23710-B/B.bin,B,active,bbb2,B\n"
    )
    c.load()
    assert c.calls == [("B", name) for name in ("maps", "claims", "bindings")]


def test_unrelated_family_in_homology_does_not_reload_other_roms(cohorts):
    c = cohorts
    family_b = (
        '[family.fb]\nkind = "exact-code"\nmembers = ["A", "B"]\n'
        'canonical = "A"\nsame_address_inheritance = true\n'
        'exact_ranges = ["0x0:0x10"]\nevidence = "v1"\n'
    )
    write(c.root / "rom-images/homology.toml", family_b)
    c.load()
    c.calls.clear()
    # Adding an unrelated family leaves both A and B current.
    family_c = (
        '\n[family.fc]\nkind = "exact-code"\nmembers = ["C", "D"]\n'
        'canonical = "C"\nsame_address_inheritance = true\n'
        'exact_ranges = ["0x0:0x10"]\nevidence = "unrelated"\n'
    )
    write(c.root / "rom-images/homology.toml", family_b + family_c)
    c.load()
    assert c.calls == []
    # Changing B's family reloads only B (canonical A is unaffected).
    write(c.root / "rom-images/homology.toml", family_b.replace("v1", "v2") + family_c)
    c.load()
    assert c.calls == [("B", name) for name in ("maps", "claims", "bindings")]


def test_shared_image_and_producer_changes_reload_all_affected_roms(cohorts):
    c = cohorts
    c.load()
    for path in ("rom-images/A.bin", "tools/memgraph/load_code.py"):
        c.calls.clear()
        write(c.root / path, f"changed {path}\n")
        c.load()
        assert c.calls == [
            (rom, name) for rom in ("A", "B") for name in ("maps", "claims", "bindings")
        ]


def test_owned_views_ignore_stale_projection_and_temporary_directory_identity(cohorts):
    c = cohorts
    view = write(c.root / "scratch-one/Func.csv", "current model\n")
    c.projected["defs/registries/B.Func.csv"] = view
    c.load()
    c.calls.clear()
    write(c.paths["B"]["Func"], "stale generated projection\n")
    c.projected["defs/registries/B.Func.csv"] = write(
        c.root / "scratch-two/Func.csv", view.read_text()
    )
    assert c.load() == {}
    assert c.calls == []
    write(c.projected["defs/registries/B.Func.csv"], "different current model\n")
    c.load()
    assert c.calls == [("B", name) for name in ("maps", "claims", "bindings")]


def test_shared_canonical_view_rebuilds_every_inheriting_rom(cohorts):
    c = cohorts
    c.paths["B"] = c.paths["A"]
    c.load()
    c.calls.clear()
    write(c.paths["A"]["Func"], "changed shared reviewed claims\n")
    c.load()
    assert c.calls == [(rom, name) for rom in ("A", "B") for name in ("maps", "claims", "bindings")]


@pytest.mark.parametrize("reset", ["missing-marker", "changed-bytes"])
def test_corpus_reset_rebuilds_bindings_even_when_its_bytes_are_unchanged(cohorts, reset):
    c = cohorts
    c.load()
    original = deepcopy((c.graph.facts, c.graph.edges))
    c.calls.clear()
    if reset == "missing-marker":
        c.graph.records.pop("diagnostic corpus")
    else:
        write(c.root / "refs/diagnostics/pack/documents.csv", "changed\n")
    c.load()
    assert c.calls == [(None, "corpus")] + [
        (rom, name) for rom in ("A", "B") for name in ("maps", "claims", "bindings")
    ]
    assert (c.graph.facts, c.graph.edges) == original


def test_failed_rom_resumes_without_repeating_completed_groups(cohorts):
    c = cohorts
    c.failure.add(("B", "claims"))
    with pytest.raises(KbError, match="B claims fails"):
        c.load()
    assert set(c.graph.records) == {"diagnostic corpus", "rom:A"}
    retained = deepcopy(c.graph.records["rom:A"])
    c.failure.clear()
    c.calls.clear()
    c.load()
    assert c.calls == [("B", name) for name in ("maps", "claims", "bindings")] + [(None, "vendor")]
    assert c.graph.records["rom:A"] == retained


def test_failed_vendor_resumes_the_external_group_and_retains_roms(cohorts):
    c = cohorts
    c.failure.add((None, "vendor"))
    with pytest.raises(KbError, match="vendor fails"):
        c.load()
    retained = deepcopy(c.graph.records)
    assert set(retained) == {"diagnostic corpus", "rom:A", "rom:B"}
    c.failure.clear()
    c.calls.clear()
    c.load()
    assert c.calls == [(None, "vendor")]
    assert all(c.graph.records[key] == row for key, row in retained.items())


def test_final_common_source_drift_refuses_meta_but_retains_exact_cohorts(cohorts, monkeypatch):
    c = cohorts
    held = fingerprint.Fingerprint("before", {})
    changed = fingerprint.Fingerprint("after", {})
    monkeypatch.setattr(fingerprint, "compute", lambda root: changed)
    monkeypatch.setattr(fingerprint, "head", lambda root: ("commit", {}))
    with pytest.raises(KbError, match="Meta is absent"):
        graph.publish(c.graph, c.model, held, c.root, {}, True, lambda text: None)
    assert c.graph.meta is None
    retained = deepcopy(c.graph.records)
    c.calls.clear()
    graph.publish(c.graph, c.model, changed, c.root, {}, True, lambda text: None)
    assert c.calls == []
    assert c.graph.records == retained
    assert c.graph.meta["fingerprint"] == changed.value


def test_corpus_inventory_drift_refuses_before_any_rom_is_accepted(cohorts):
    c = cohorts
    c.mutate[(None, "corpus")] = lambda: write(c.root / "refs/diagnostics/new/source_pack.toml")
    with pytest.raises(KbError, match="inputs change"):
        c.load()
    assert c.graph.records == {}
    assert c.calls == [(None, "corpus")]


@pytest.mark.parametrize("layer", ["corpus", "maps", "claims", "bindings", "vendor"])
def test_every_builder_consumes_captured_inputs_during_live_mutation_and_restore(cohorts, layer):
    c = cohorts
    c.load()
    c.calls.clear()
    locations = {
        "corpus": ("diagnostics", "refs/diagnostics/pack/documents.csv"),
        "maps": ("maps", "rom-images/B.bin"),
        "claims": ("code", "defs/registries/B.Func.csv"),
        "bindings": ("bindings", "defs/registries/B.DiagnosticBinding.csv"),
        "vendor": ("vendor", "refs/vendor/catalog.csv"),
    }
    builder, relative = locations[layer]
    live = c.root / relative
    checkpoint = (
        "diagnostic corpus"
        if layer == "corpus"
        else "external vocabularies"
        if layer == "vendor"
        else "rom:B"
    )
    c.graph.records.pop(checkpoint)
    original = c.builders[builder].load
    consumed = []

    def transient(driver, *args, **kwargs):
        target = None
        if layer == "corpus":
            target = args[0] / "pack/documents.csv"
        elif args[0] == "B" or layer == "vendor":
            if layer in ("claims", "bindings"):
                assert "l0_dir" in kwargs
                assert kwargs["l0_dir"] != c.root / "l0/b"
            target = {
                "maps": lambda: args[-1] / "rom-images/B.bin",
                "claims": lambda: args[1]["Func"],
                "bindings": lambda: args[1],
                "vendor": lambda: args[1],
            }[layer]()
        if target:
            before = live.read_bytes()
            live.write_bytes(b"transient incompatible bytes\n")
            consumed.append(target.read_bytes())
            live.write_bytes(before)
            assert target != live
            assert consumed[-1] == before
        return original(driver, *args, **kwargs)

    c.builders[builder].load = transient
    c.load()
    assert consumed
    assert checkpoint in c.graph.records


def test_an_unexpected_census_rebuilds_and_preserves_the_actual_builder_refusal(cohorts):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from memgraph import load_maps

    c = cohorts
    entry = {
        "kernel": "00000001",
        "wrapper": "00000002",
        "family": "1d",
        "width": "2",
        "height": "",
        "step": "",
        "storagetype": "uint16",
        "axistype_x": "uint16",
        "axistype_y": "",
    }
    c.builders["maps"].read_registry = lambda path: [entry]
    c.builders["maps"].census_path = load_maps.census_path
    for layout in ("a", "b"):
        (c.root / f"l0/{layout}/accessors.00000001.csv").unlink()
        write(c.root / f"l0/{layout}/accessors.1.csv", "wrapper\n00000002\n")
    original = c.builders["maps"].load

    def checked(driver, rom, outdir, registry, *args):
        load_maps.read_censuses(outdir, [entry], registry)
        return original(driver, rom, outdir, registry, *args)

    c.builders["maps"].load = checked
    c.load()
    retained = deepcopy(c.graph.records["rom:A"])
    c.calls.clear()
    write(c.root / "l0/b/accessors.2.csv", "unexpected\n")
    with pytest.raises(SystemExit, match="censuses outside the registry: accessors.2.csv"):
        c.load()
    assert c.calls == []
    assert "rom:B" not in c.graph.records
    assert c.graph.records["rom:A"] == retained
    assert c.graph.meta is None


def test_absent_optional_catalogs_remove_previous_outputs_and_bind_presence(cohorts):
    c = cohorts
    c.load()
    c.calls.clear()
    c.model.config["l0"]["census"].pop("b")
    c.paths["B"]["Func"].unlink()
    c.paths["B"]["DiagnosticBinding"].unlink()
    c.load()
    assert c.calls == []
    assert ("B", "Map") not in c.graph.facts
    assert ("B", "Axis") not in c.graph.facts
    assert ("B", "Func") not in c.graph.facts
    assert ("B", "Reg") not in c.graph.facts
    assert ("B", "DiagnosticBinding") not in c.graph.facts
    assert not any(edge == (("B", "Map"), ("B", "Func")) for edge in c.graph.edges)


def test_external_dependencies_rebuild_vendor_vocabulary(cohorts):
    c = cohorts
    c.load()
    c.calls.clear()
    write(c.root / "refs/vendor/catalog.csv", "changed\n")
    c.load()
    assert c.calls == [(None, "vendor")]


def test_removed_rom_is_cleaned_even_without_its_checkpoint(cohorts):
    c = cohorts
    c.load()
    c.graph.records.pop("rom:B")
    c.model.layouts.pop("b")
    c.calls.clear()
    c.load()
    assert c.calls == []
    assert not any(rom == "B" for rom, label in c.graph.facts)
    assert not any(any(part[0] == "B" for part in edge) for edge in c.graph.edges)


def test_force_full_native_load_clears_completion_before_compatibility(monkeypatch, tmp_path):
    projection = Projection()
    projection.records["rom:A"] = {"key": "rom:A", "kind": "rom"}
    model = SimpleNamespace(layouts={}, spaces={})
    held = fingerprint.Fingerprint("full", {})
    monkeypatch.setattr(graph, "ensure_schema", lambda source: None)
    monkeypatch.setattr(graph, "meta", lambda source: None)
    monkeypatch.setattr(
        graph,
        "structure_rows",
        lambda model, root: ({key: [] for key in ("Family", "Image", "Layout")}, []),
    )
    monkeypatch.setattr(graph.repo, "images", lambda root: {})
    monkeypatch.setattr(
        graph,
        "claim_rows",
        lambda model: {
            "meanings": [],
            "symbols": [],
            "has": [],
            "links": {},
            "symbol_links": {},
            "statuses": [],
            "analogs": [],
            "cites": {},
            "entities": [],
            "steps": [],
            "entity_links": {},
            "targets": [],
        },
    )
    monkeypatch.setattr(graph.retirement, "nodes", lambda model: [])
    monkeypatch.setattr(graph, "at_rows", lambda model: {})

    def load(*args):
        assert not projection.records
        return {}

    monkeypatch.setattr(compatibility, "load", load)
    monkeypatch.setattr(fingerprint, "compute", lambda root: held)
    monkeypatch.setattr(fingerprint, "head", lambda root: ("commit", {}))
    graph.load(
        cast("Any", projection),
        cast("Any", model),
        held,
        tmp_path,
        full=True,
        log=lambda text: None,
    )
    assert state.LABEL in graph.LABELS
    assert state.LABEL not in graph.CLAIM_LABELS
    assert projection.meta is not None
    assert projection.meta["fingerprint"] == held.value


def test_exact_code_sibling_shares_canonical_code_graph_and_reloads_with_it(cohorts, monkeypatch):
    c = cohorts
    c.sources["A2"] = Source("A2", "A")
    c.paths["A2"] = {
        label: c.root / f"defs/registries/A2.{label}.csv"
        for label in ("Func", "Reg", "Map", "Axis", "Interp", "DiagnosticBinding")
    }
    for path in c.paths["A2"].values():
        write(path)
    sibling_bin = write(c.root / "rom-images/A2.bin")
    orig_images = compatibility.repo.images
    monkeypatch.setattr(
        compatibility.repo,
        "images",
        lambda root: {
            **orig_images(root),
            "A2": SimpleNamespace(path=root / sibling_bin.relative_to(c.root)),
        },
    )
    c.model.layouts["a"] = SimpleNamespace(id="a", image="A", images=["A2", "A"])
    # Allow sibling maps/claims/bindings to check canonical A's Reg/Func in mock loader.
    orig_maps = c.builders["maps"].load
    orig_code = c.builders["code"].load
    orig_bindings = c.builders["bindings"].load
    seen_code_roms = []

    def wrap(fn, label):
        def inner(driver, *args, **kwargs):
            rom = args[0]
            if rom == "A2":
                code_rom = args[-1]
                seen_code_roms.append((label, code_rom))
                assert (code_rom, "Func") in c.graph.facts
                assert (code_rom, "Reg") in c.graph.facts
                if label in ("claims", "bindings"):
                    assert "l0_dir" in kwargs
                c.calls.append((rom, label))
                if label == "maps":
                    c.graph.facts[(rom, "Map")] = {"value": 99}
                elif label == "claims":
                    c.graph.edges.add(((rom, "Map"), (code_rom, "Func")))
                elif label == "bindings":
                    c.graph.facts[(rom, "DiagnosticBinding")] = {"did": "0100"}
                    c.graph.edges.add(((rom, "DiagnosticBinding"), (code_rom, "Reg")))
                return {"facts": 1}
            return fn(driver, *args, **kwargs)

        return inner

    c.builders["maps"].load = wrap(orig_maps, "maps")
    c.builders["code"].load = wrap(orig_code, "claims")
    c.builders["bindings"].load = wrap(orig_bindings, "bindings")

    c.load()
    # Canonical A loads before sibling A2; A2 runs maps/claims/bindings against canonical A.
    assert c.calls.index(("A", "claims")) < c.calls.index(("A2", "maps"))
    assert ("A2", "Func") not in c.graph.facts
    assert ("A2", "Reg") not in c.graph.facts
    assert seen_code_roms == [("maps", "A"), ("claims", "A"), ("bindings", "A")]
    assert any(
        "CODE_FROM" in query and params.get("rom") == "A2" and params.get("code_rom") == "A"
        for query, params in c.graph.events
    )

    # Reloading canonical A invalidates and reloads sibling A2 automatically.
    c.calls.clear()
    seen_code_roms.clear()
    write(c.root / "l0/a/xrefs.csv", "changed\n")
    c.load()
    assert ("A", "claims") in c.calls
    assert ("A2", "maps") in c.calls
    assert ("A2", "claims") in c.calls
    assert ("A2", "bindings") in c.calls
    assert seen_code_roms == [("maps", "A"), ("claims", "A"), ("bindings", "A")]


@pytest.mark.parametrize(
    "source_model", [Source("A3", "A3", kind="canonical"), Source("A3", "A", kind="exact-code")]
)
def test_catalog_free_exact_code_sibling_skips_maps_and_emits_only_code_from(
    cohorts, monkeypatch, source_model
):
    c = cohorts
    c.sources["A3"] = source_model
    c.paths["A3"] = {
        label: c.root / f"defs/registries/A3.{label}.csv"
        for label in ("Func", "Reg", "Map", "Axis", "Interp", "DiagnosticBinding")
    }
    sibling_bin = write(c.root / "rom-images/A3.bin", "sibling bytes\n")
    orig_images = compatibility.repo.images
    monkeypatch.setattr(
        compatibility.repo,
        "images",
        lambda root: {
            **orig_images(root),
            "A3": SimpleNamespace(path=root / sibling_bin.relative_to(c.root)),
        },
    )
    c.model.layouts["a"] = SimpleNamespace(id="a", image="A", images=["A3", "A"])

    c.load()
    assert ("A", "maps") in c.calls
    assert ("A3", "maps") not in c.calls
    assert ("A3", "claims") not in c.calls
    assert ("A3", "bindings") not in c.calls
    assert ("A3", "Map") not in c.graph.facts
    assert ("A3", "Axis") not in c.graph.facts
    assert ("A3", "Func") not in c.graph.facts
    assert ("A3", "Reg") not in c.graph.facts
    assert "rom:A3" in c.graph.records
    assert c.graph.records["rom:A3"]["version"] == state.VERSION
    assert any(
        "CODE_FROM" in query and params.get("rom") == "A3" and params.get("code_rom") == "A"
        for query, params in c.graph.events
    )

    # Sibling image bytes are not bound when load_maps, claims, and bindings are all absent.
    c.calls.clear()
    c.graph.events.clear()
    write(sibling_bin, "different sibling bytes\n")
    c.load()
    assert c.calls == []
    assert not any("MERGE (r)-[e:CODE_FROM]->(c)" in query for query, _ in c.graph.events)


@pytest.mark.parametrize("trigger", ["stale-version", "legacy-edges"])
def test_version_3_migration_drains_legacy_code_layer_and_drops_single_property_indexes(
    cohorts, trigger
):
    c = cohorts
    c.graph.facts[("A", "Func")] = {"addr": "00000001", "legacy": True}
    c.graph.facts[("A", "Reg")] = {"addr": "ffff0000", "legacy": True}
    c.graph.indexes = {
        ("Func", ("addr",)),
        ("Reg", ("addr",)),
        ("Map", ("addr",)),
        ("Axis", ("addr",)),
        ("Interp", ("addr",)),
        ("Func", ("rom", "addr")),
        ("Func", ("rom",)),
        ("Reg", ("rom", "addr")),
        ("Reg", ("rom",)),
        ("Map", ("rom", "addr")),
        ("Map", ("rom",)),
    }
    if trigger == "stale-version":
        c.graph.records["rom:A"] = {
            "key": "rom:A",
            "digest": "old",
            "version": 2,
            "kind": "rom",
            "rom": "A",
        }
        c.graph.records["rom:B"] = {
            "key": "rom:B",
            "digest": "old",
            "version": 2,
            "kind": "rom",
            "rom": "B",
        }
    else:
        c.graph.legacy_edges = True

    c.load()
    drained = [query for query, _ in c.graph.events if query in ("MATCH (n:Func)", "MATCH (n:Reg)")]
    assert drained == ["MATCH (n:Func)", "MATCH (n:Reg)"]
    for label in ("Func", "Reg", "Map", "Axis", "Interp"):
        assert (label, ("addr",)) not in c.graph.indexes
    assert ("Func", ("rom", "addr")) in c.graph.indexes
    assert ("Func", ("rom",)) in c.graph.indexes
    assert ("Reg", ("rom", "addr")) in c.graph.indexes
    assert ("Map", ("rom", "addr")) in c.graph.indexes
    assert all(row["version"] == state.VERSION for row in c.graph.records.values())
    assert ("A", "maps") in c.calls and ("B", "maps") in c.calls

    # Subsequent load under VERSION=3 does not re-drain or rebuild.
    c.calls.clear()
    c.graph.events.clear()
    c.load()
    assert c.calls == []
    assert not any(query in ("MATCH (n:Func)", "MATCH (n:Reg)") for query, _ in c.graph.events)


def test_existing_roms_detects_rom_with_code_from_and_clears_retired_sibling(cohorts, monkeypatch):
    c = cohorts
    c.sources["A3"] = Source("A3", "A3", kind="canonical")
    c.paths["A3"] = {
        label: c.root / f"defs/registries/A3.{label}.csv"
        for label in ("Func", "Reg", "Map", "Axis", "Interp", "DiagnosticBinding")
    }
    sibling_bin = write(c.root / "rom-images/A3.bin", "sibling bytes\n")
    orig_images = compatibility.repo.images
    monkeypatch.setattr(
        compatibility.repo,
        "images",
        lambda root: {
            **orig_images(root),
            "A3": SimpleNamespace(path=root / sibling_bin.relative_to(c.root)),
        },
    )
    c.model.layouts["a"] = SimpleNamespace(id="a", image="A", images=["A3", "A"])
    c.load()
    assert "A3" in compatibility.existing_roms(c.graph)
    assert any(
        "MATCH (r:Rom) WHERE r.code_rom IS NOT NULL OR r.annotation_source IS NOT NULL "
        "OR (r)-[:CODE_FROM|ANNOTATIONS_FROM]->() RETURN DISTINCT r.id AS rom" in query
        for query, _ in c.graph.events
    )

    # Simulate --full clearing CompatibilityState while retiring sibling A3.
    c.graph.records.pop("rom:A3")
    c.model.layouts["a"] = SimpleNamespace(id="a", image="A", images=["A"])
    c.graph.events.clear()
    c.load()
    assert "A3" not in c.graph.rom_links
    assert any(
        "ANNOTATIONS_FROM|CODE_FROM" in query and params.get("rom") == "A3"
        for query, params in c.graph.events
    )


def test_drain_ignores_non_rom_version_mismatch_and_always_drops_legacy_single_indexes(cohorts):
    c = cohorts
    c.load()
    retained_a = deepcopy(c.graph.records["rom:A"])
    retained_b = deepcopy(c.graph.records["rom:B"])
    # Simulate late-stage failure leaving non-rom record at VERSION=2 and a lingering legacy index.
    c.graph.records["external vocabularies"]["version"] = 2
    c.graph.indexes = {("Func", ("addr",)), ("Map", ("addr",)), ("Func", ("rom", "addr"))}
    c.calls.clear()
    c.graph.events.clear()

    c.load()
    assert not any(query in ("MATCH (n:Func)", "MATCH (n:Reg)") for query, _ in c.graph.events)
    assert c.calls == [(None, "vendor")]
    assert c.graph.records["rom:A"] == retained_a
    assert c.graph.records["rom:B"] == retained_b
    assert ("Func", ("addr",)) not in c.graph.indexes
    assert ("Map", ("addr",)) not in c.graph.indexes
    assert ("Func", ("rom", "addr")) in c.graph.indexes


def test_load_code_populates_metadata_on_preexisting_accessor_func_stubs(tmp_path):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "memgraph"))
    load_code = importlib.import_module("load_code")
    bindings = importlib.import_module("load_diagnostic_bindings")

    l0_dir = tmp_path / "l0"
    l0_dir.mkdir()
    (l0_dir / "funcs.csv").write_text(
        "addr,size,is_thunk,is_external\n00020000,64,false,false\n00035856,48,true,false\n",
        encoding="utf-8",
    )
    (l0_dir / "xrefs.csv").write_text("func_addr,periph_addr,kind\n", encoding="utf-8")

    # Pre-existing bare accessor :Func stub created by load_maps (size is None).
    nodes: dict[str, dict[str, Any]] = {
        "00020000": {"addr": "00020000", "size": None, "is_thunk": None, "is_external": None},
        "00035856": {"addr": "00035856", "size": None, "is_thunk": None, "is_external": None},
    }

    class StubResult(list[Any]):
        def consume(self):
            return None

    class StubTx:
        def __init__(self):
            self.queries = []

        def run(self, query, **params):
            self.queries.append(query)
            if "MATCH (n:Func {rom:$rom}) WHERE n.addr IN $addrs AND n.size IS NOT NULL" in query:
                return StubResult(
                    {"addr": addr}
                    for addr in params["addrs"]
                    if addr in nodes and nodes[addr]["size"] is not None
                )
            if "MERGE (n:Func {rom:$rom, addr:r.addr})" in query:
                assert "ON CREATE SET" not in query
                for row in params["rows"]:
                    nodes[row["addr"]] = {
                        "addr": row["addr"],
                        "size": int(row["size"]),
                        "is_thunk": row["is_thunk"] == "true",
                        "is_external": row["is_external"] == "true",
                    }
            return StubResult()

    tx = StubTx()
    load_code.ensure_sources(
        tx, "TEST", [{"addr": "00020000"}], [], [], [], claims=[], l0_dir=l0_dir
    )
    assert nodes["00020000"] == {
        "addr": "00020000",
        "size": 64,
        "is_thunk": False,
        "is_external": False,
    }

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
                "evidence": "consumer:00035856@structural",
                "note": "",
            }
        ],
        "fixture.csv",
    )
    bindings.ensure_structural_targets(tx, "TEST", rows, l0_dir)
    assert nodes["00035856"] == {
        "addr": "00035856",
        "size": 48,
        "is_thunk": True,
        "is_external": False,
    }
