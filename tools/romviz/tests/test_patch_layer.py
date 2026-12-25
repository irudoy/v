"""Contract tests for the Architecture patch layer and Address map linking."""

from __future__ import annotations

import pytest

from tools.romviz import model, patch_layer


@pytest.mark.slow
@pytest.mark.graph
def test_jk08a_patch_layer_acceptance_objects_and_explicit_links(rom_models, knowledge):
    rom = rom_models["JK08A"]
    layer = rom["patchLayer"]
    by_node = {node["id"]: node for node in layer["nodes"]}
    by_obj = {item["id"]: item for item in rom["objects"]}

    assert layer["defaultProfile"] == "composed"
    assert [profile["id"] for profile in layer["profiles"]] == ["stock", "composed"]
    assert {patch["id"] for patch in layer["patches"]} == {
        "map-switching",
        "launch-control",
        "can-telemetry",
        "rotational-idle",
        "live-tuning",
    }

    # Auto-discovered Rotational Idle layout is linked end-to-end without manual manifest entries.
    ri_engine_id = "patch:rotational-idle:patch-code:engine"
    assert ri_engine_id in by_node
    assert by_node[ri_engine_id]["roms"] == ["JK00A", "JK03A", "JK03B", "JK08A"]
    assert by_obj[ri_engine_id]["patchNodeId"] == ri_engine_id
    ri_hook_id = "patch:rotational-idle:patch-hook:displaced_periodic_task"
    assert any(
        edge["from"] == ri_hook_id
        and edge["to"] == "patch:rotational-idle:patch-code:periodic_wrapper"
        and edge["role"] == "redirects"
        for edge in layer["edges"]
    )
    assert any(
        edge["from"] == ri_hook_id
        and edge["to"] == "patch:launch-control:patch-code:periodic_wrapper"
        and edge["role"] == "displaces"
        for edge in layer["edges"]
    )
    ri_did_id = "patch:rotational-idle:patch-diagnostic-pointer:did-1233"
    assert any(
        edge["from"] == ri_did_id
        and edge["to"] == "patch:rotational-idle:patch-ram-data:active"
        and edge["role"] == "reads-ram"
        for edge in layer["edges"]
    )
    lt_scalar_id = "patch:live-tuning:patch-data:scalar-table"
    assert by_node[lt_scalar_id]["addressObjectId"] == lt_scalar_id
    assert by_obj[lt_scalar_id]["patchNodeId"] == lt_scalar_id

    # 1. Displaced periodic task -> hook point
    hook_id = "patch:launch-control:patch-hook:displaced_periodic_task"
    hook = by_node[hook_id]
    assert hook["kind"] == "patch-hook"
    assert hook["marker"] == "hook"
    assert hook["patch"] == "launch-control"
    assert hook["label"] == "Displaced periodic task"
    assert hook["roms"] == ["JK00A", "JK03A", "JK03B", "JK08A"]
    assert hook["profiles"] == ["composed"]
    assert (hook["start"], hook["end"]) == (0x00021970, 0x00021974)
    assert hook["source"] == "patches/launch_control/launch-control-layout.toml"
    assert hook["addressObjectId"] == hook_id
    assert by_obj[hook_id]["patchNodeId"] == hook_id

    hook_edges = [edge for edge in layer["edges"] if edge["from"] == hook_id]
    assert any(
        edge["role"] == "redirects"
        and edge["to"] == "patch:launch-control:patch-code:periodic_wrapper"
        and "0x000D3860" in edge["binding"]
        for edge in hook_edges
    )

    # 2. Launch Control: Engine -> injected code
    engine_id = "patch:launch-control:patch-code:engine"
    engine = by_node[engine_id]
    assert engine["kind"] == "patch-code"
    assert engine["marker"] == "injected"
    assert engine["patch"] == "launch-control"
    assert engine["label"] == "Launch Control: Engine"
    assert engine["roms"] == ["JK00A", "JK03A", "JK03B", "JK08A"]
    assert engine["profiles"] == ["composed"]
    assert (engine["start"], engine["end"]) == (0x000D9400, 0x000D9B00)
    assert engine["source"] == "patches/launch_control/launch-control-layout.toml"
    assert engine["addressObjectId"] == engine_id
    assert by_obj[engine_id]["patchNodeId"] == engine_id

    # 3. DFCO Entry RPM Threshold - Map 2 -> bank copy linked to separate stock map
    copy_id = "patch:map-switching:patch-map-copy:over_run_fuel_cut-map-2"
    custom_id = "custom-map:map-switching:over_run_fuel_cut:map-2"
    copy = by_node[copy_id]
    assert copy["kind"] == "patch-map-copy"
    assert copy["marker"] == "injected"
    assert copy["patch"] == "map-switching"
    assert copy["label"] == "DFCO Entry RPM Threshold - Map 2"
    assert copy["roms"] == ["JK00A", "JK03A", "JK03B", "JK08A"]
    assert copy["profiles"] == ["composed"]
    assert (copy["start"], copy["end"]) == (0x000D2400, 0x000D2410)
    assert copy["source"] == "patches/map_switching/map-switching-layout.toml"
    assert copy["addressObjectId"] == copy_id
    assert set(copy["addressObjectIds"]) == {copy_id, custom_id}
    assert by_obj[copy_id]["patchNodeId"] == copy_id
    assert by_obj[custom_id]["patchNodeId"] == copy_id

    # Explicit bank-copy-of binding to the stock DFCO Entry RPM Threshold node.
    copy_edges = [edge for edge in layer["edges"] if edge["from"] == copy_id]
    bank_links = [edge for edge in copy_edges if edge["role"] == "bank-copy-of"]
    assert len(bank_links) == 1
    assert bank_links[0]["to"] == "map:00012718"
    assert "0x012718" in bank_links[0]["binding"]

    # Stock DFCO Entry RPM Threshold remains an independent stock node.
    stock_arch = knowledge.model("7mfk", "JK08A")
    assert "map:00012718" in stock_arch.nodes
    assert "map:00012718" not in by_node
    dfco_obj = next(
        item
        for item in rom["objects"]
        if item["kind"] == "definition-map" and item["start"] == 0x00012718
    )
    assert dfco_obj.get("patchNodeId") is None

    # All required categories are represented on JK08A.
    kinds = {node["kind"] for node in layer["nodes"]}
    assert {
        "patch-hook",
        "patch-code",
        "patch-flash-data",
        "patch-ram-data",
        "patch-map-copy",
        "patch-parameter",
        "patch-did",
    } <= kinds

    # Every patch node exports the required schema fields.
    for node in layer["nodes"]:
        assert node["id"]
        assert node["kind"]
        assert node["patch"]
        assert node["roms"]
        assert node["profiles"]
        assert isinstance(node["start"], int) and isinstance(node["end"], int)
        assert node["source"]


@pytest.mark.slow
@pytest.mark.graph
def test_rom_without_patch_profile_exposes_only_stock_profile(
    tmp_path, monkeypatch, architecture_cache
):
    source = model.resolve_manifest("1EK7A").read_text(encoding="utf-8")
    stripped = (
        source.split("[[patch]]", 1)[0].rstrip()
        + "\n\n[metadata]\n"
        + source.split("[metadata]\n", 1)[1]
    )
    manifest = tmp_path / "1EK7A.toml"
    manifest.write_text(stripped, encoding="utf-8")
    monkeypatch.setattr(
        patch_layer,
        "discover_patch_specs",
        lambda m, *_args, **_kwargs: [dict(item) for item in m.get("patch", ())],
    )

    rom = model.build_rom_model(manifest, architecture_cache)
    layer = rom["patchLayer"]

    assert layer["defaultProfile"] == "stock"
    assert layer["profiles"] == [
        {"id": "stock", "label": "Stock", "hasPatches": False, "patches": []}
    ]
    assert layer["patches"] == []
    assert layer["blocks"] == []
    assert layer["nodes"] == []
    assert layer["edges"] == []
    assert all(item.get("patchNodeId") is None for item in rom["objects"])


@pytest.mark.slow
@pytest.mark.graph
def test_omitted_manifest_patch_is_auto_discovered(tmp_path, architecture_cache):
    source = model.resolve_manifest("1EK7A").read_text(encoding="utf-8")
    stripped = (
        source.split("[[patch]]", 1)[0].rstrip()
        + "\n\n[metadata]\n"
        + source.split("[metadata]\n", 1)[1]
    )
    manifest = tmp_path / "1EK7A.toml"
    manifest.write_text(stripped, encoding="utf-8")

    rom = model.build_rom_model(manifest, architecture_cache)
    layer = rom["patchLayer"]
    assert layer["defaultProfile"] == "composed"
    assert {patch["id"] for patch in layer["patches"]} == {"map-switching"}


@pytest.mark.slow
@pytest.mark.graph
@pytest.mark.parametrize(("rom_id", "expected_families"), (("1EK7A", 18), ("JK78C", 14)))
def test_address_profile_rom_builds_full_projected_patch_layer(
    rom_id, expected_families, rom_models
):
    rom = rom_models[rom_id]
    layer = rom["patchLayer"]
    by_node = {node["id"]: node for node in layer["nodes"]}
    by_obj = {item["id"]: item for item in rom["objects"]}

    assert layer["defaultProfile"] == "composed"
    assert [profile["id"] for profile in layer["profiles"]] == ["stock", "composed"]
    assert {patch["id"] for patch in layer["patches"]} == {"map-switching"}

    hook_id = "patch:runtime-address-profile:patch-hook:map-selector_host_call"
    assert hook_id in by_node
    assert by_node[hook_id]["patch"] == "map-switching"
    assert by_node[hook_id]["roms"] == [rom_id]
    assert by_node[hook_id]["addressObjectId"] == hook_id
    assert by_obj[hook_id]["patchNodeId"] == hook_id
    assert any(
        edge["from"] == hook_id
        and edge["to"] == "patch:map-switching:patch-code:selector_host"
        and edge["role"] == "redirects"
        for edge in layer["edges"]
    )

    copy_nodes = [node for node in layer["nodes"] if node["kind"] == "patch-map-copy"]
    assert len(copy_nodes) == expected_families * 4
    # Relocated bank copies link bidirectionally to both patch-map-copy and
    # JSON definition-map objects.
    for copy in copy_nodes:
        assert copy["addressObjectId"] == copy["id"]
        assert any(obj_id.startswith("definition-map:") for obj_id in copy["addressObjectIds"])
        for obj_id in copy["addressObjectIds"]:
            assert by_obj[obj_id]["patchNodeId"] == copy["id"]

    assert any(edge["role"] == "bank-copy-of" for edge in layer["edges"])
    assert any(edge["role"] == "indexes-copy" for edge in layer["edges"])
    assert not any(node["patch"] == "can-telemetry" for node in layer["nodes"])


@pytest.mark.slow
@pytest.mark.graph
def test_1me3b_live_tuning_uses_layout_spec_without_projected_duplicates(rom_models):
    rom = rom_models["1ME3B"]
    layer = rom["patchLayer"]
    by_patch = {patch["id"]: patch for patch in layer["patches"]}
    by_node = {node["id"]: node for node in layer["nodes"]}
    by_obj = {item["id"]: item for item in rom["objects"]}

    assert set(by_patch) == {"map-switching", "live-tuning"}
    lt_patch = by_patch["live-tuning"]
    assert lt_patch["kind"] == "layout"
    assert lt_patch["source"] == "patches/live_tuning/live-tuning-1me3b-layout.toml"

    lt_hooks = [
        node
        for node in layer["nodes"]
        if node["patch"] == "live-tuning" and node["kind"] == "patch-hook"
    ]
    assert len(lt_hooks) == 655
    assert all(
        node["source"] == "patches/live_tuning/live-tuning-1me3b-layout.toml" for node in lt_hooks
    )

    lt_blocks = [block for block in layer["blocks"] if block["patch"] == "live-tuning"]
    assert len(lt_blocks) == 1
    assert lt_blocks[0]["source"] == "patches/live_tuning/live-tuning-1me3b-layout.toml"

    lt_nodes = [node for node in layer["nodes"] if node["patch"] == "live-tuning"]
    assert all(
        node["source"] == "patches/live_tuning/live-tuning-1me3b-layout.toml" for node in lt_nodes
    )
    lt_flash = [node for node in lt_nodes if node["kind"] == "patch-flash-data"]
    lt_ram = [node for node in lt_nodes if node["kind"] == "patch-ram-data"]
    assert len(lt_flash) == 2
    assert len(lt_ram) == 1

    lt_objs = [item for item in rom["objects"] if item.get("patch") == "live-tuning"]
    assert all(
        item["source"] == "patches/live_tuning/live-tuning-1me3b-layout.toml" for item in lt_objs
    )
    assert sum(1 for item in lt_objs if item["kind"] == "patch-claim") == 1

    lt_scalar_id = "patch:live-tuning:patch-data:scalar-table"
    assert by_node[lt_scalar_id]["addressObjectId"] == lt_scalar_id
    assert by_obj[lt_scalar_id]["patchNodeId"] == lt_scalar_id
