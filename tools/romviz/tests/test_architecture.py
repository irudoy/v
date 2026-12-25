"""Contract of the graph-backed firmware architecture views and their atlas binding."""

import subprocess

import pytest

from kb import api as kb_api
from tools.romviz import build, graph_atlas, graph_atlas_schema, model


# ROM -> layout bindings and shared architecture views derived from homology.toml.
# Images of one layout share a view while every image-restricted symbol treats
# them alike; the exact-mode byte table keeps JK08A apart from JK00A+JK03A+JK03B,
# and the mailbox-26 ICC record keeps JU66B apart from 1ND0A+1ND3B.
def _derive_rom_bindings_and_views():
    from tools.mapkit import native_targets

    by_layout = native_targets.layout_members()
    bindings = {rom: layout for layout, members in by_layout.items() for rom in members}
    views = set()
    for layout, members in by_layout.items():
        if layout == "7mfk":
            views.add("JK08A")
            views.add("+".join(sorted(m for m in members if m != "JK08A")))
        elif layout == "1nd":
            views.add("JU66B")
            views.add("+".join(sorted(m for m in members if m != "JU66B")))
        else:
            views.add("+".join(sorted(members)))
    return bindings, views


ROM_BINDINGS, SHARED_VIEWS = _derive_rom_bindings_and_views()


def test_sign_composition():
    assert graph_atlas_schema.combine_sign("positive", "positive") == "positive"
    assert graph_atlas_schema.combine_sign("negative", "negative") == "positive"
    assert graph_atlas_schema.combine_sign("positive", "negative") == "negative"
    assert graph_atlas_schema.combine_sign("none", "positive") == "none"
    assert graph_atlas_schema.merge_signs(["positive", "positive"]) == "positive"
    assert graph_atlas_schema.merge_signs(["positive", "negative"]) == "mixed"
    assert graph_atlas_schema.merge_signs(["positive", "none"]) == "mixed"
    assert graph_atlas_schema.merge_signs([]) is None


@pytest.mark.slow
@pytest.mark.graph
def test_atlas_ships_the_gated_architecture(atlas, knowledge):
    assert set(atlas["architectures"]) == SHARED_VIEWS
    home = atlas["architectures"]["JK08A"]
    home_view = knowledge.model("7mfk", "JK08A")
    entity_stages = {
        graph_atlas.identifier(key)
        for key, item in knowledge.entities.items()
        if item["kind"] == "stage"
    }
    home_blocks = {
        graph_atlas.identifier(key)
        for key, item in knowledge.entities.items()
        if item["kind"] == "block" and item.get("home", "7mfk") == "7mfk"
    }
    assert {stage["id"] for stage in home["stages"]} == entity_stages
    assert home_blocks <= {block["id"] for block in home["blocks"]}
    assert len(home["blocks"]) == len(home_view.blocks)
    assert len(home["endpoints"]) == len(home_view.endpoints)
    assert len(home["chains"]) == len(home_view.chains)
    assert sum(len(chain["steps"]) for chain in home["chains"]) == sum(
        len(chain.steps) for chain in home_view.chains
    )
    assert f"JK08A={len(home['blocks'])} blocks, {len(home['chains'])} chains" in build.summary(
        atlas
    )
    document, files, manifest = build.build_bundle_files(atlas)
    assert "arch-canvas" in document
    assert set(manifest["chunks"]["architectures"]) == SHARED_VIEWS
    for rel_path in manifest["chunks"]["architectures"].values():
        assert rel_path in files


@pytest.mark.slow
@pytest.mark.graph
def test_every_rom_binds_the_architecture(atlas):
    bindings = {rom["id"]: rom["architecture"] for rom in atlas["roms"]}
    assert set(bindings) == set(ROM_BINDINGS)
    for rom, layout in ROM_BINDINGS.items():
        view = atlas["architectures"][bindings[rom]["source"]]
        assert bindings[rom] == {
            "source": view["id"],
            "mode": "layout",
            "layout": layout,
            "image": rom,
        }
        assert view["id"] == "+".join(view["images"]) and rom in view["images"]
        assert view["image"] == (rom if view["images"] == [rom] else None)
        assert view["layout"] == layout
        for node in view["nodes"]:
            binding = node["meta"]["binding"]
            assert binding["layout"] == layout
            assert binding["image"] == view["image"]
            assert not binding["images"] or rom in binding["images"]
            assert binding["symbol"] == f"{layout}-{node['addr']}/{node['meta']['kbKind']}"
        for chain in view["chainAvailability"]:
            if chain["missing"]:
                assert chain["id"] not in {item["id"] for item in view["chains"]}


@pytest.mark.slow
@pytest.mark.graph
def test_catalog_scope_and_map_only_blocks_on_registered_roms(atlas):
    for view in atlas["architectures"].values():
        ids = {chain["id"] for chain in view["chainAvailability"]}
        if view["layout"] in {"7mfk", "jk00c", "jk00d"}:
            assert all("vvel" not in chain_id.split("-") for chain_id in ids)
            assert all(
                chain["home"] != "jk78c" for chain in view["chainAvailability"] if chain["missing"]
            )
        if view["layout"] == "1nd":
            assert all(
                f"{chain_id.removesuffix('-1me3b')}-1nd" not in ids
                for chain_id in ids
                if chain_id.endswith("-1me3b")
            )

    # JK78C vvel and 1EK7A limiters have bound functions and render as graph blocks,
    # while JL20A fuel-closed-loop remains a map-only inventory block.
    for rom, block_id in [("JK78C", "vvel"), ("1EK7A", "limiters")]:
        view = atlas["architectures"][rom]
        block = next(block for block in view["blocks"] if block["id"] == block_id)
        assert "inventory" not in block
        assert any(view["nodes"][i]["kind"] == "function" for i in block["members"])
        assert any(view["nodes"][i]["kind"] == "map" for i in block["members"])

    view = atlas["architectures"]["JL20A"]
    block = next(block for block in view["blocks"] if block["id"] == "fuel-closed-loop")
    assert any(view["nodes"][index]["kind"] == "map" for index in block["inventory"])


@pytest.mark.parametrize("script", build.SCRIPTS)
def test_browser_script_syntax(script):
    result = subprocess.run(
        ["node", "--check", build.HERE / script], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.slow
@pytest.mark.graph
def test_coverage_agrees_with_the_bound_nodes_of_each_view(atlas):
    coverage = atlas["coverage"]
    assert coverage["layouts"] == sorted(set(ROM_BINDINGS.values()))
    bound = set("SCDPB")
    for rom in atlas["roms"]:
        view = atlas["architectures"][rom["architecture"]["source"]]
        column = coverage["layouts"].index(view["layout"])
        nodes = {(node.get("block"), node["meta"]["binding"]["meaning"]) for node in view["nodes"]}
        # A block member keeps the block of its meaning; other nodes take a derived block.
        members = {
            (node["block"], node["meta"]["binding"]["meaning"])
            for node in view["nodes"]
            if node.get("pinned") and node["kind"] in ("function", "map", "axis", "signal")
        }
        listed = set()
        for block, entries in coverage["blocks"].items():
            for entry in entries:
                assert len(entry["states"]) == len(coverage["layouts"])
                assert set(entry["states"]) <= set(coverage["states"])
                images = entry.get("images", {}).get(view["layout"])
                if entry["states"][column] in bound and (not images or rom["id"] in images):
                    listed.add((block, entry["meaning"]))
        assert members <= listed <= nodes


@pytest.mark.slow
@pytest.mark.graph
def test_chain_steps_carry_their_unresolved_semantic_review(atlas):
    for view in atlas["architectures"].values():
        steps = [step for chain in view["chains"] for step in chain["steps"]]
        research = [step["research"] for step in steps if "research" in step]
        assert all(item["state"] == "unresolved" for item in research)


@pytest.mark.slow
@pytest.mark.graph
def test_same_layout_images_keep_exact_mode_byte_applicability(atlas):
    sources = {rom["id"]: rom["architecture"]["source"] for rom in atlas["roms"]}
    for rom in ("JK08A", "JK00A", "JK03A", "JK03B"):
        view = atlas["architectures"][sources[rom]]
        nodes = {node["meta"]["binding"]["meaning"]: node for node in view["nodes"]}
        assert ("bfs_mode_flags/tbl" in nodes) == (rom == "JK08A")
        if rom == "JK08A":
            assert nodes["bfs_mode_flags/tbl"]["meta"]["binding"]["images"] == ["JK08A"]
        assert "bfs_upper_limit_raw/ram" in nodes
        objects = next(item["objects"] for item in atlas["roms"] if item["id"] == rom)
        for item in objects:
            binding = item.get("binding")
            if binding:
                assert binding["availability"] == "bound"
                assert not binding["images"] or rom in binding["images"]


def test_manifest_architecture_table_is_validated():
    valid = {"layout": "7mfk"}
    model._check_architecture_table("manifest.toml", valid)
    for table, message in (
        ([], "must be a table"),
        ({}, "fields differ"),
        ({**valid, "extra": 1}, "fields differ"),
        ({"layout": " "}, "layout"),
        ({"layout": 7}, "layout"),
        ({"source": "defs/registries/JK08A.architecture.toml", "mode": "exact"}, "fields differ"),
    ):
        with pytest.raises(model.ModelError, match=message):
            model._check_architecture_table("manifest.toml", table)


@pytest.mark.slow
@pytest.mark.graph
def test_a_manifest_cannot_borrow_another_layout(tmp_path, architecture_cache):
    manifest = model.ROOT / "tools" / "romviz" / "roms" / "JK00A.toml"
    text = manifest.read_text(encoding="utf-8")
    broken = tmp_path / manifest.name
    broken.write_text(
        text.replace('layout = "7mfk"', 'layout = "jk78c"'),
        encoding="utf-8",
    )
    with pytest.raises(model.ModelError, match="belongs to 7mfk, not to jk78c"):
        model.build_rom_model(broken, architecture_cache)


def test_an_unavailable_graph_refuses_the_atlas_without_a_legacy_fallback(monkeypatch):
    def unavailable(*args, **kwargs):
        raise kb_api.KbError("no graph answers", code=6)

    monkeypatch.setattr(graph_atlas, "snapshot", unavailable)
    with pytest.raises(model.ModelError, match="no graph answers"):
        model.build_rom_model(model.resolve_manifest("JK78C"))
