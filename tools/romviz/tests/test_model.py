import csv
import json
import tomllib
from pathlib import Path

import pytest

from tools.romviz import build, model

ROOT = Path(__file__).resolve().parents[3]


def _load_registered_roms():
    with (ROOT / "rom-images" / "roms.csv").open(newline="", encoding="utf-8") as handle:
        active = sorted(
            row["rom"].strip()
            for row in csv.DictReader(handle)
            if row.get("rom", "").strip() and row.get("stage", "").strip() == "active"
        )
    homology = tomllib.loads((ROOT / "rom-images" / "homology.toml").read_text(encoding="utf-8"))
    sh7059 = {
        rom
        for family in homology["family"].values()
        if family.get("mcu") == "SH7059"
        for rom in family.get("members", ())
        if rom in active
    }
    return tuple(active), sh7059


REGISTERED_ROMS, SH7059_ROMS = _load_registered_roms()


def test_dimension_contract():
    assert model._dimension("1D-16") == (16, 1)
    assert model._dimension("4x3") == (4, 3)
    with pytest.raises(model.ModelError, match="unsupported map dimension"):
        model._dimension("16 by 16")


def test_all_selection_covers_every_registered_flash_rom():
    assert model.registered_roms() == REGISTERED_ROMS
    assert tuple(path.stem for path in model.registered_manifests()) == REGISTERED_ROMS
    assert model.validate_manifest_completeness() == REGISTERED_ROMS
    assert tuple(Path(value).stem for value in model.expand_manifest_values([])) == REGISTERED_ROMS
    assert (
        tuple(Path(value).stem for value in model.expand_manifest_values(["all"]))
        == REGISTERED_ROMS
    )
    with pytest.raises(model.ModelError, match="cannot be combined"):
        model.expand_manifest_values(["all", "JK08A"])


def test_manifest_completeness_fails_when_address_profile_or_status_drifts(tmp_path):
    source = model.resolve_manifest("1EK7A").read_text(encoding="utf-8")
    stripped = tmp_path / "1EK7A-no-patch.toml"
    stripped.write_text(
        source.split("[[patch]]", 1)[0].rstrip()
        + "\n\n[metadata]\n"
        + source.split("[metadata]\n", 1)[1],
        encoding="utf-8",
    )
    with pytest.raises(model.ModelError, match="no address-profile"):
        model.validate_manifest_completeness([stripped])

    stale_status = tmp_path / "1EK7A-candidate.toml"
    stale_status.write_text(
        source.replace('status = "composed"', 'status = "candidate"'),
        encoding="utf-8",
    )
    with pytest.raises(model.ModelError, match="expected 'composed'"):
        model.validate_manifest_completeness([stale_status])


def test_family_carries_its_fields_and_both_sides_of_its_relationships():
    family = model._family("JK78C")
    assert family is not None

    assert family["key"] == "sh7058_jk78c"
    assert family["fields"]["members"] == ["JK78C"]
    assert family["fields"]["flash_size"] == 0x100000
    assert family["fields"]["same_address_inheritance"] is False
    assert family["fields"]["layouts"] == {"jk78c": "JK78C"}
    assert {
        relationship["family"]: relationship["kind"] for relationship in family["relationships"]
    } == {
        "sh7059_1nd": "cross-generation-engine-homolog",
        "sh7059_1me3b": "cross-generation-engine-homolog",
        "sh7058_jk71b": "same-generation-divergent-code",
        "sh7058_jk75c": "same-generation-divergent-code",
    }
    assert all(
        relationship["evidence"]
        and "left_family" not in relationship
        and "right_family" not in relationship
        for relationship in family["relationships"]
    )
    jk00c = model._family("JK00C")
    jk00d = model._family("JK00D")
    assert jk00c is not None and jk00d is not None
    assert jk00c["key"] == jk00d["key"] == "sh7058_8mfk"
    assert model._family("XXXXX") is None


PUBLISHED_DEFINITION = json.dumps(
    {
        "schema_version": 1,
        "roms": [
            {
                "rom_id": {"xmlid": "JK08A"},
                "tables": [
                    {
                        "name": "Timing",
                        "category": "Ignition / Main",
                        "type": "3D",
                        "address": 0x9A1A,
                        "storage_type": "uint8",
                        "size_x": 16,
                        "size_y": 16,
                        "x_axis": {
                            "kind": "rom",
                            "name": "Engine Speed",
                            "address": 0x11000,
                            "storage_type": "uint8",
                            "length": 16,
                        },
                        "y_axis": {
                            "kind": "rom",
                            "name": "Load",
                            "address": 0x11010,
                            "storage_type": "uint8",
                            "length": 16,
                        },
                    },
                    {
                        "name": "Fuel",
                        "category": "Fuel",
                        "type": "2D",
                        "address": 0x9B00,
                        "storage_type": "uint8",
                        "size_x": 16,
                        "size_y": 1,
                        "x_axis": {
                            "kind": "rom",
                            "name": "Engine Speed",
                            "address": 0x11000,
                            "storage_type": "uint8",
                            "length": 16,
                        },
                        "y_axis": None,
                    },
                    {
                        "name": "Enable",
                        "category": "Switches",
                        "type": "Switch",
                        "address": 0x8300,
                        "storage_type": "uint8",
                        "states": [
                            {"name": "Off", "data_hex": "00"},
                            {"name": "On", "data_hex": "01"},
                        ],
                    },
                ],
            }
        ],
    }
)


def test_published_definition_names_tables_and_the_tables_of_each_axis(tmp_path, monkeypatch):
    root = (tmp_path / "repository").resolve()
    path = root / "defs" / "vq-rom-defs.json"
    path.parent.mkdir(parents=True)
    path.write_text(PUBLISHED_DEFINITION)
    monkeypatch.setattr(model, "ROOT", root)
    published = model._published_tables({"rom": "JK08A", "published_definition": str(path)})
    assert published is not None

    assert published["source"] == "defs/vq-rom-defs.json"
    assert published["tables"] == {
        "00009a1a": [{"name": "Timing", "category": "Ignition / Main"}],
        "00009b00": [{"name": "Fuel", "category": "Fuel"}],
        "00011000": [{"name": "Engine Speed", "axisOf": ["Timing", "Fuel"]}],
        "00011010": [{"name": "Load", "axisOf": ["Timing"]}],
    }
    assert model._published_tables({"rom": "JK08A"}) is None
    with pytest.raises(model.ModelError, match="definition identity"):
        model._published_tables({"rom": "JK03A", "published_definition": str(path)})


def test_published_definition_outside_the_repository_keeps_its_absolute_source(
    tmp_path, monkeypatch
):
    root = (tmp_path / "repository").resolve()
    root.mkdir()
    path = tmp_path / "vq-rom-defs.json"
    path.write_text(PUBLISHED_DEFINITION)
    monkeypatch.setattr(model, "ROOT", root)
    published = model._published_tables({"rom": "JK08A", "published_definition": str(path)})
    assert published is not None

    assert published["source"] == str(path)


def test_published_definition_conflicts_with_a_definition_source(tmp_path):
    manifest = tmp_path / "1ND0A.toml"
    source = model.resolve_manifest("1ND0A").read_text()
    manifest.write_text(
        source.replace(
            'definition_pack = "defs/rom-defs"\n',
            'definition_pack = "defs/rom-defs"\npublished_definition = "defs/rom-defs"\n',
        )
    )
    with pytest.raises(model.ModelError, match="published_definition conflicts"):
        model._load_manifest(manifest)


def test_definition_pack_objects_handles_mirrors_static_axes_switches_and_bitwise(
    tmp_path, monkeypatch
):
    root = (tmp_path / "repository").resolve()
    path = root / "defs" / "vq-rom-defs.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "roms": [
                    {
                        "rom_id": {"xmlid": "SYN1"},
                        "tables": [
                            {
                                "name": "Mirrored Surface",
                                "category": "ETC / Torque",
                                "type": "3D",
                                "address": 0x1000,
                                "mirrors": [0x2000],
                                "storage_type": "uint16",
                                "size_x": 4,
                                "size_y": 2,
                                "scaling": {"units": "Nm", "expression": "x"},
                                "x_axis": {
                                    "kind": "rom",
                                    "name": "Pedal",
                                    "address": 0x1100,
                                    "mirrors": [0x2100],
                                    "storage_type": "uint16",
                                    "length": 4,
                                },
                                "y_axis": {
                                    "kind": "static",
                                    "name": "Static Index",
                                    "address": None,
                                    "length": 2,
                                    "static_values": [0.0, 1.0],
                                },
                            },
                            {
                                "name": "DTC P0420 - Catalyst",
                                "category": "Diagnostics / DTC",
                                "type": "Switch",
                                "address": 0x3000,
                                "storage_type": "uint8",
                                "states": [
                                    {
                                        "name": "Enabled (Stock)",
                                        "segments": [
                                            {"address": 0x3000, "data_hex": "06 06 0C 00"},
                                            {"address": 0x3200, "data_hex": "00 A0"},
                                        ],
                                    },
                                    {
                                        "name": "Disabled",
                                        "segments": [
                                            {"address": 0x3000, "data_hex": "00 00 00 00"},
                                            {"address": 0x3200, "data_hex": "00 00"},
                                        ],
                                    },
                                ],
                            },
                            {
                                "name": "Enable Bits",
                                "category": "Launch Control / Map Enable",
                                "type": "BitwiseSwitch",
                                "address": 0x4000,
                                "storage_type": "uint8",
                                "size_x": 1,
                                "size_y": 1,
                                "bits": [
                                    {"name": "Map 1", "position": 0},
                                    {"name": "Map 2", "position": 1},
                                ],
                            },
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(model, "ROOT", root)
    maps, axes, switches = model._definition_pack_objects(
        {"rom": "SYN1", "definition_pack": str(path)}, rom_size=0x10000
    )

    assert [(m["start"], m["end"], m["label"]) for m in maps] == [
        (0x1000, 0x1010, "Mirrored Surface"),
        (0x2000, 0x2010, "Mirrored Surface"),
    ]
    assert maps[0]["related"] == [{"label": "Pedal", "address": 0x1100}]
    assert maps[1]["related"] == [{"label": "Pedal", "address": 0x2100}]
    assert [(a["start"], a["end"], a["label"]) for a in axes] == [
        (0x1100, 0x1108, "Pedal"),
        (0x2100, 0x2108, "Pedal"),
    ]
    assert [(s["start"], s["end"], s["label"]) for s in switches] == [
        (0x3000, 0x3004, "DTC P0420 - Catalyst"),
        (0x3200, 0x3202, "DTC P0420 - Catalyst"),
        (0x4000, 0x4001, "Enable Bits"),
    ]


@pytest.mark.parametrize(
    ("switch_table", "match"),
    [
        (
            {"name": "Empty", "type": "Switch", "address": 0x1000, "states": []},
            "has no states",
        ),
        (
            {
                "name": "Mixed",
                "type": "Switch",
                "address": 0x1000,
                "states": [
                    {"name": "A", "segments": [{"address": 0x1000, "data_hex": "01"}]},
                    {"name": "B", "data_hex": "00"},
                ],
            },
            "missing non-empty segments",
        ),
        (
            {
                "name": "DiffLen",
                "type": "Switch",
                "address": 0x1000,
                "states": [
                    {
                        "name": "A",
                        "segments": [
                            {"address": 0x1000, "data_hex": "01"},
                            {"address": 0x1010, "data_hex": "02"},
                        ],
                    },
                    {"name": "B", "segments": [{"address": 0x1000, "data_hex": "00"}]},
                ],
            },
            "mismatched segment counts",
        ),
        (
            {
                "name": "DiffAddr",
                "type": "Switch",
                "address": 0x1000,
                "states": [
                    {"name": "A", "segments": [{"address": 0x1000, "data_hex": "01"}]},
                    {"name": "B", "segments": [{"address": 0x1004, "data_hex": "00"}]},
                ],
            },
            "addresses differ",
        ),
        (
            {
                "name": "BadHex",
                "type": "Switch",
                "address": 0x1000,
                "states": [{"name": "A", "data_hex": "ZZ"}],
            },
            "invalid data_hex",
        ),
    ],
)
def test_definition_pack_objects_rejects_malformed_switch_states(
    tmp_path, monkeypatch, switch_table, match
):
    root = (tmp_path / "repository").resolve()
    path = root / "defs" / "bad.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "roms": [{"rom_id": {"xmlid": "SYN1"}, "tables": [switch_table]}],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(model, "ROOT", root)
    with pytest.raises(model.ModelError, match=match):
        model._definition_pack_objects(
            {"rom": "SYN1", "definition_pack": str(path)}, rom_size=0x10000
        )


@pytest.mark.slow
@pytest.mark.graph
def test_all_models_build_with_exact_registered_identities(atlas):
    by_id = {rom["id"]: rom for rom in atlas["roms"]}

    assert tuple(by_id) == REGISTERED_ROMS
    assert all(by_id[rom]["size"] == 0x180000 for rom in SH7059_ROMS)
    assert all(by_id[rom]["size"] == 0x100000 for rom in set(REGISTERED_ROMS) - SH7059_ROMS)
    assert by_id["JK78C"]["warnings"]
    assert by_id["JK78C"]["structuralFunctions"] > by_id["JK78C"]["reviewedFunctions"] > 0


def kb_expected(knowledge, rom):
    """Count the KB functions and the KB tables and axes that no definition publishes."""
    layout = rom["architecture"]["layout"]
    bound = {"fn": set(), "tbl": set(), "axis": set()}
    for meaning, symbols in knowledge.symbols.items():
        symbol = symbols.get(layout)
        if (
            symbol
            and symbol["kind"] in bound
            and knowledge.binding(meaning, layout, rom["id"])["symbol"]
        ):
            bound[symbol["kind"]].add(symbol["address"])
    published = {
        kind: {item["start"] for item in rom["objects"] if item["kind"] == source}
        for kind, source in (("tbl", "definition-map"), ("axis", "definition-axis"))
    }
    return (
        len(bound["fn"]),
        len(bound["tbl"] - published["tbl"]),
        len(bound["axis"] - published["axis"]),
    )


# One bound function and one hidden table of each layout without ledgers.
KB_ANCHORS = (
    ("JK78C", 0x42882, "dual_curve_word_converter", 0x13608, "timing_compositor_byte_multiplier"),
    ("1ND0A", 0x44C70, "base_fuel_schedule_producer", 0x085B0, "bfs_correction_gain"),
    ("1ND3B", 0x44C70, "base_fuel_schedule_producer", 0x085B0, "bfs_correction_gain"),
    ("1ME3B", 0x48298, "base_fuel_schedule_producer", 0x085B0, "bfs_correction_gain"),
    ("JK00C", 0x20E30, "coherent_snapshot", 0x094CE, "speed_limiter_filter_blend_gain_q10"),
    ("JK00D", 0x20E30, "coherent_snapshot", 0x094DC, "speed_limiter_filter_blend_gain_q10"),
)


@pytest.mark.slow
@pytest.mark.graph
@pytest.mark.parametrize(("rom_id", "function", "function_name", "table", "table_name"), KB_ANCHORS)
def test_ledgerless_models_carry_kb_functions_and_hidden_tables(
    rom_id, function, function_name, table, table_name, rom_models, knowledge
):
    rom = rom_models[rom_id]
    by_id = {item["id"]: item for item in rom["objects"]}

    reviewed = by_id[f"function:{function:08x}"]
    assert (reviewed["kind"], reviewed["label"]) == ("reviewed-function", function_name)
    assert reviewed["reviewed"] and "kb" in reviewed["tags"]
    assert reviewed["binding"]["meaning"] == f"{function_name}/fn"
    hidden = by_id[f"kb-map:{table:08x}"]
    assert hidden["label"] == table_name and "hidden" in hidden["tags"]
    assert hidden["binding"]["meaning"] == f"{table_name}/tbl"
    assert not any("Reviewed function annotations" in item for item in rom["warnings"])

    functions, tables, axes = kb_expected(knowledge, rom)
    kinds = [item["kind"] for item in rom["objects"]]
    assert rom["reviewedFunctions"] == functions
    assert kinds.count("kb-map") == tables
    assert kinds.count("kb-axis") == axes
    assert rom["counts"]["maps"] == tables + sum(
        item["layer"] == "maps" and item["kind"] != "kb-map" for item in rom["objects"]
    )
    assert rom["counts"]["axes"] == axes + sum(
        item["layer"] == "axes" and item["kind"] != "kb-axis" for item in rom["objects"]
    )


@pytest.mark.slow
@pytest.mark.graph
def test_1me3b_model_carries_definition_structure_and_checksum_layers(rom_models):
    """The Branch D image publishes its projection beside its own structure."""
    rom = rom_models["1ME3B"]

    assert rom["size"] == 0x180000
    assert rom["metadata"]["ECU ID"] == "11ME3B"
    assert rom["metadata"]["Engine"] == "VQ37VHR"
    assert rom["metadata"]["MCU"] == "SH7059"
    assert rom["identity"]["ecuid"] == "11ME3B"
    assert rom["identity"]["submodel"] == "VQ37VHR"
    assert rom["registry"] == {
        "path": "23710-1ME3B/11ME3B-20260825-stock.bin",
        "rom": "1ME3B",
        "stage": "active",
        "sha256": rom["sha256"],
        "note": rom["registry"]["note"],
    }
    assert rom["registry"]["note"].startswith("owned bench read")
    assert rom["layout"] == "1me3b"
    assert rom["family"]["key"] == "sh7059_1me3b"
    assert rom["published"]["source"] == "defs/rom-defs"
    assert rom["family"]["fields"]["canonical"] == "1ME3B"
    assert {item["family"] for item in rom["family"]["relationships"]} == {
        "sh7059_1nd",
        "sh7058_jk78c",
        "sh7059_1bu4a",
        "sh7059_1ww3b",
        "sh7059_1mh2a",
    }
    assert rom["counts"]["diagnostics"] > 0
    assert rom["counts"]["integrity"] > 0
    assert {item["id"] for item in rom["objects"] if item["kind"] == "checksum-field"} == {
        "checksum-field:boot_sum16",
        "checksum-field:vector_sum16",
        "checksum-field:sum16_a",
        "checksum-field:sum16_b",
        "checksum-field:runtime_a_xor",
        "checksum-field:runtime_a_sum",
        "checksum-field:runtime_b_xor",
        "checksum-field:runtime_b_sum",
    }
    maf_factor = next(item for item in rom["objects"] if item["label"] == "MAF Factor")
    assert maf_factor["start"] == 0x8965
    assert maf_factor["source"] == "defs/rom-defs"
    immobilizer = next(item for item in rom["objects"] if item["label"] == "Developer Immobilizer")
    assert immobilizer["start"] == 0x8671
    running_duration = next(
        item
        for item in rom["objects"]
        if item["label"] == "VVEL Duration Target - Running [stored count]"
    )
    assert running_duration["start"] == 0x17276
    assert running_duration["source"] == "defs/rom-defs"
    assert all(
        item["source"] == "defs/diagnostics/dtc-group-enable-policy.toml:[layout.1me3b]"
        for item in rom["objects"]
        if item["kind"] in {"dtc-record", "dtc-attribute", "dtc-group-enable"}
    )
    assert rom["structuralFunctions"] > rom["reviewedFunctions"] > 0
    assert not any("checksum layout is not registered" in warning for warning in rom["warnings"])
    by_id = {item["id"]: item for item in rom["objects"]}
    runtime = by_id["patch:runtime-address-profile:patch-claim:injected-rom"]
    assert runtime["patchStatus"] == "composed"
    assert runtime["start"] == 0x0013B108
    assert runtime["end"] == 0x0013F000
    assert "patch:runtime-address-profile:patch-hook:map-selector_host_call" in by_id
    assert ("patch:runtime-address-profile:patch-hook:map-ignition_state_lookup") in by_id
    assert not any(
        key.startswith("patch:runtime-address-profile:patch-hook:rolling-") for key in by_id
    )
    assert "patch:runtime-address-profile:patch-hook:can-hcan1_primary_init" in by_id
    for address, stock in (
        (0x79404, 0x293D8),
        (0x79420, 0x29BA8),
        (0x796F4, 0x29BA8),
        (0x799A4, 0x29BA8),
    ):
        [hook] = [
            item
            for item in rom["objects"]
            if item["id"].startswith("patch:runtime-address-profile:patch-hook:map-")
            and item["start"] == address
        ]
        assert hook["start"] == address and hook["end"] == address + 4
        metadata = {item["label"]: item["value"] for item in hook["meta"]}
        assert int(metadata["Stock"], 16) == stock
        assert runtime["start"] <= int(metadata["Replacement"], 16) < runtime["end"]
    assert not any("Rolling Launch" in (item.get("label") or "") for item in rom["objects"])
    assert not any("runtime address profile" in warning for warning in rom["warnings"])


@pytest.mark.slow
@pytest.mark.graph
@pytest.mark.parametrize("rom_id", REGISTERED_ROMS)
def test_every_registered_rom_carries_its_dtc_registry(rom_id, rom_models):
    """The DTC layer precedes analysis, so no target leaves it undeclared."""
    manifest = model._load_manifest(model.resolve_manifest(rom_id))
    registry = manifest["dtc"]
    assert registry == "defs/diagnostics/dtc-group-enable-policy.toml"
    layout = manifest["architecture"]["layout"]
    policy = tomllib.loads(model._repo_path(registry).read_text(encoding="utf-8"))
    lp = policy["layout"][layout]
    rom = rom_models[rom_id]
    by_id = {item["id"]: item for item in rom["objects"]}
    expected_source = f"{registry}:[layout.{layout}]"

    ge_item = by_id[f"dtc-group-enable:{int(lp['group_enable_start']):08x}"]
    assert ge_item["layer"] == "diagnostics"
    assert ge_item["source"] == expected_source
    assert ge_item["end"] - ge_item["start"] == int(lp["group_enable_length"])

    dtc_records = [item for item in rom["objects"] if item["kind"] == "dtc-record"]
    assert len(dtc_records) == int(lp["descriptor_count"])
    assert all(item["source"] == expected_source for item in dtc_records)


@pytest.mark.slow
@pytest.mark.graph
def test_jk78c_model_includes_target_runtime_and_checksum_evidence(rom_models):
    rom = rom_models["JK78C"]
    by_id = {item["id"]: item for item in rom["objects"]}

    assert rom["metadata"]["ECU ID"] == "1JK78C"
    assert rom["metadata"]["MCU"] == "SH7058"
    assert any(
        item["label"] == "Map 1 - Fuel Compensation - Main - Default" and item["start"] == 0x09EBA
        for item in rom["objects"]
    )
    assert any(
        item["label"] == "Map 1 - Engine Speed Limit - Fuel Cut Caps" and item["start"] == 0x09040
        for item in rom["objects"]
    )
    assert any(
        item["label"] == "Map 1 - Engine Speed Limit - Fuel Cut Curves" and item["start"] == 0x16BF4
        for item in rom["objects"]
    )
    assert not any("Rolling Launch" in (item.get("label") or "") for item in rom["objects"])
    runtime = by_id["patch:runtime-address-profile:patch-claim:injected-rom"]
    assert runtime["patchStatus"] == "composed"
    assert runtime["start"] == 0x0001CB08
    assert runtime["end"] == 0x00020000
    assert "patch:runtime-address-profile:patch-hook:map-selector_host_call" in by_id
    assert not any(
        key.startswith("patch:runtime-address-profile:patch-hook:rolling-") for key in by_id
    )
    assert "patch:runtime-address-profile:patch-hook:can-hcan1_primary_init" in by_id
    assert "checksum-field:runtime_b_xor" in by_id
    assert "checksum-domain:runtime_b" in by_id
    assert "function:0006af76" in by_id
    # The census supplies the extent of a KB table without KB geometry.
    multiplier = by_id["kb-map:00013608"]
    assert (multiplier["end"] - multiplier["start"], multiplier["exactExtent"]) == (8, True)
    assert not any("checksum layout" in warning for warning in rom["warnings"])
    assert not any("runtime address profile" in warning for warning in rom["warnings"])


@pytest.mark.slow
@pytest.mark.graph
def test_jk08a_publication_names_the_editor_tables_of_its_definition(rom_models):
    rom = rom_models["JK08A"]

    assert rom["published"]["source"] == "defs/rom-defs"
    names = [entry["name"] for entry in rom["published"]["tables"]["00009a1a"]]
    assert "Map 1 - Ignition Timing Surface - High-Octane State" in names


@pytest.mark.slow
@pytest.mark.graph
def test_jk08a_model_covers_reviewed_sources_and_composed_patches(rom_models):
    rom = rom_models["JK08A"]

    assert rom["size"] == 0x100000
    assert rom["reviewedFunctions"] > 0
    assert rom["structuralFunctions"] >= rom["reviewedFunctions"]
    assert rom["counts"]["maps"] > 0
    assert rom["counts"]["axes"] > 0
    # JK08A uses definition_pack alongside native KB annotations and diagnostics.
    assert any(item["kind"] == "definition-map" for item in rom["objects"])
    assert any(item["kind"] == "definition-axis" for item in rom["objects"])
    assert any(item["kind"] == "diagnostic-binding" for item in rom["objects"])
    assert any(item["kind"].startswith("kb-") for item in rom["objects"])

    by_id = {item["id"]: item for item in rom["objects"]}
    assert by_id["definition-switch:0:00008725"]["label"] == "Developer Immobilizer"
    assert by_id["patch:map-switching:patch-code:selector_host"]["start"] == 0xD2108
    assert by_id["custom-map:map-switching:exhaust_cvtc_target:map-2"]["start"] == 0xD2D00
    assert by_id["custom-map:map-switching:exhaust_cvtc_target:map-2"]["layer"] == "maps"
    assert by_id["patch:launch-control:patch-code:engine"]["end"] == 0xD9B00
    assert by_id["checksum-field:sum16_a"]["start"] == 0x8200


@pytest.mark.slow
@pytest.mark.graph
def test_jk08a_object_ids_and_ranges_are_valid(rom_models):
    rom = rom_models["JK08A"]
    ids = [item["id"] for item in rom["objects"]]

    assert len(ids) == len(set(ids))
    assert all(0 <= item["start"] < item["end"] <= rom["size"] for item in rom["objects"])
    assert all(item["layer"] in {entry[0] for entry in model.LAYERS} for item in rom["objects"])


@pytest.mark.slow
@pytest.mark.graph
@pytest.mark.parametrize("rom_id", ("1ND0A", "1ND3B"))
def test_1nd_models_include_definition_identity_and_all_checksum_fields(rom_id, rom_models):
    rom = rom_models[rom_id]
    maf_factor = next(item for item in rom["objects"] if item["label"] == "MAF Factor")
    checksum_fields = {item["id"] for item in rom["objects"] if item["kind"] == "checksum-field"}
    checksum_domains = {item["id"] for item in rom["objects"] if item["kind"] == "checksum-domain"}

    assert rom["metadata"]["ECU ID"] == f"1{rom_id}"
    assert rom["metadata"]["MCU"] == "SH7059"
    assert maf_factor["start"] == 0x08939
    assert maf_factor["source"] == "defs/rom-defs"
    assert any(
        item["label"] == "Map 1 - Engine Speed Limit - Fuel Cut Caps" and item["start"] == 0x091D2
        for item in rom["objects"]
    )
    assert any(
        item["label"] == "Map 1 - Engine Speed Limit - Fuel Cut Curves" and item["start"] == 0x17202
        for item in rom["objects"]
    )
    assert not any("Rolling Launch" in (item.get("label") or "") for item in rom["objects"])
    by_id = {item["id"]: item for item in rom["objects"]}
    profile = by_id["patch:runtime-address-profile:patch-claim:injected-rom"]
    assert profile["patchStatus"] == "composed"
    assert profile["start"] == 0x132108
    assert profile["end"] == 0x136000
    assert not any(key.endswith(":00134e03") for key in by_id)
    assert any(key.startswith("definition-switch:") and key.endswith(":00008668") for key in by_id)
    assert any(
        item["id"].startswith("patch:runtime-address-profile:patch-hook:map-")
        for item in rom["objects"]
    )
    assert any(
        item["id"].startswith("patch:runtime-address-profile:patch-hook:can-")
        for item in rom["objects"]
    )
    assert not any(
        key.startswith("patch:runtime-address-profile:patch-hook:rolling-") for key in by_id
    )
    assert checksum_fields == {
        "checksum-field:sum16_a",
        "checksum-field:sum16_b",
        "checksum-field:boot_sum16",
        "checksum-field:vector_sum16",
        "checksum-field:runtime_a_sum",
        "checksum-field:runtime_a_xor",
        "checksum-field:runtime_b_sum",
        "checksum-field:runtime_b_xor",
    }
    assert checksum_domains == {
        "checksum-domain:sum16_a",
        "checksum-domain:sum16_b",
        "checksum-domain:boot_sum16",
        "checksum-domain:vector_sum16",
        "checksum-domain:runtime_a",
        "checksum-domain:runtime_b",
    }


@pytest.mark.slow
@pytest.mark.graph
def test_exact_family_uses_definition_pack_for_switches(rom_models):
    rom = rom_models["JK00A"]
    switch = next(item for item in rom["objects"] if item["label"] == "Developer Immobilizer")

    assert rom["metadata"]["ECU ID"] == "1JK00A"
    assert switch["start"] == 0x8725
    assert switch["source"] == "defs/rom-defs"


@pytest.mark.slow
@pytest.mark.graph
@pytest.mark.parametrize(
    ("rom_id", "intake_address", "exhaust_address"),
    (("JK00C", 0x0B7BE, 0x0B6BE), ("JK00D", 0x0B7CE, 0x0B6CE)),
)
def test_relocated_definitions_use_target_map_addresses(
    rom_id, intake_address, exhaust_address, rom_models
):
    rom = rom_models[rom_id]
    intake = next(
        item for item in rom["objects"] if item["label"] == "Map 1 - Intake CVTC Target - Main"
    )
    exhaust = next(
        item for item in rom["objects"] if item["label"] == "Map 1 - Exhaust CVTC Target - Main"
    )
    profile = next(
        item
        for item in rom["objects"]
        if item["id"] == "patch:runtime-address-profile:patch-claim:injected-rom"
    )

    assert intake["start"] == intake_address
    assert intake["source"] == "defs/rom-defs"
    assert exhaust["start"] == exhaust_address
    assert exhaust["source"] == "defs/rom-defs"
    assert profile["patchStatus"] == "composed"
    assert profile["label"] == "Unified production runtime profile composed allocation"
    assert profile["description"] == (
        "Exact target allocation emitted by the current production builder."
    )
    assert any(item["id"] == "checksum-field:sum16_a" for item in rom["objects"])


@pytest.mark.slow
@pytest.mark.graph
def test_map_and_axis_extents_are_derived_from_geometry(rom_models):
    rom = rom_models["JK08A"]

    exhaust_cvtc_target = next(
        item
        for item in rom["objects"]
        if item["kind"] == "definition-map" and item["start"] == 0x0000B33A
    )
    assert exhaust_cvtc_target["end"] - exhaust_cvtc_target["start"] == 16 * 16

    rpm_axis = next(
        item
        for item in rom["objects"]
        if item["kind"] == "definition-axis" and item["start"] == 0x00012F3E
    )
    assert rpm_axis["exactExtent"] is True
    assert rpm_axis["end"] - rpm_axis["start"] == 16


def _parse_chunk(text, key):
    prefix = f"window.__ROMVIZ_CHUNK__({json.dumps(key)},"
    assert text.startswith(prefix)
    assert text.endswith(");\n")
    return json.loads(text[len(prefix) : -3])


def _reconstruct_objects(rom_payload, shared_functions):
    rom_id = rom_payload["id"]
    hydrated = []
    for item in shared_functions:
        if item.get("binding"):
            hydrated.append({**item, "binding": {**item["binding"], "image": rom_id}})
        else:
            hydrated.append(dict(item))
    merged = list(rom_payload["objects"]) + hydrated
    merged.sort(key=lambda item: (item["start"], item["end"], item["layer"], item["id"]))
    return merged


def test_build_bundle_files_deduplicates_shared_functions_per_layout():
    def make_rom(rom_id, layout, objects):
        return {
            "id": rom_id,
            "label": rom_id,
            "size": 0x100000,
            "sha256": "0" * 64,
            "image": f"rom-images/{rom_id}.bin",
            "metadata": {},
            "identity": {},
            "registry": {},
            "layout": layout,
            "family": None,
            "counts": {},
            "reviewedFunctions": 1,
            "structuralFunctions": 2,
            "warnings": [],
            "architecture": None,
            "objects": objects,
        }

    def reviewed_fn(rom_id):
        return {
            "id": "function:00020000",
            "layer": "structure",
            "kind": "reviewed-function",
            "start": 0x20000,
            "end": 0x20040,
            "label": "shared_fn",
            "binding": {
                "meaning": "shared_fn/fn",
                "layout": "syn",
                "image": rom_id,
                "images": [],
            },
        }

    struct_fn = {
        "id": "function:00020100",
        "layer": "structure",
        "kind": "function-structure",
        "start": 0x20100,
        "end": 0x20120,
        "label": "FUN_00020100",
    }
    restricted_fn = {
        "id": "function:00020200",
        "layer": "structure",
        "kind": "reviewed-function",
        "start": 0x20200,
        "end": 0x20220,
        "label": "only_a_fn",
        "binding": {
            "meaning": "only_a_fn/fn",
            "layout": "syn",
            "image": "SYN_A",
            "images": ["SYN_A"],
        },
    }
    map_a = {
        "id": "map:00009000",
        "layer": "maps",
        "kind": "definition-map",
        "start": 0x9000,
        "end": 0x9100,
        "label": "Map A",
    }
    map_b = {
        "id": "map:00009000",
        "layer": "maps",
        "kind": "definition-map",
        "start": 0x9000,
        "end": 0x9100,
        "label": "Map B",
    }

    orig_a = [map_a, reviewed_fn("SYN_A"), struct_fn, restricted_fn]
    orig_b = [map_b, reviewed_fn("SYN_B"), struct_fn]
    orig_non_l0 = [map_a]
    atlas = {
        "layers": [{"id": "maps", "label": "Maps"}, {"id": "structure", "label": "Structure"}],
        "roms": [
            make_rom("SYN_A", "syn", list(orig_a)),
            make_rom("SYN_B", "syn", list(orig_b)),
            make_rom("SYN_NOL0", "nol0", list(orig_non_l0)),
        ],
        "architectures": {},
    }

    _, files, manifest = build.build_bundle_files(atlas)

    assert manifest["schemaVersion"] == 2
    assert manifest["chunks"]["functions"] == {"syn": "data/functions/syn.js"}
    assert "data/functions/syn.js" in files
    assert "data/functions/nol0.js" not in files

    # Input atlas objects remain untouched.
    assert atlas["roms"][0]["objects"] == orig_a
    assert atlas["roms"][1]["objects"] == orig_b
    assert "functionsChunk" not in atlas["roms"][0]

    shared = _parse_chunk(files["data/functions/syn.js"], "functions:syn")
    assert [item["id"] for item in shared] == ["function:00020000", "function:00020100"]
    assert "image" not in shared[0]["binding"]
    assert "binding" not in shared[1]

    payload_a = _parse_chunk(files["data/roms/SYN_A.js"], "rom:SYN_A")
    payload_b = _parse_chunk(files["data/roms/SYN_B.js"], "rom:SYN_B")
    payload_nol0 = _parse_chunk(files["data/roms/SYN_NOL0.js"], "rom:SYN_NOL0")

    assert payload_a["functionsChunk"] == "syn"
    assert [item["id"] for item in payload_a["objects"]] == ["map:00009000", "function:00020200"]
    assert payload_b["functionsChunk"] == "syn"
    assert [item["id"] for item in payload_b["objects"]] == ["map:00009000"]
    assert "functionsChunk" not in payload_nol0
    assert payload_nol0["objects"] == orig_non_l0

    assert _reconstruct_objects(payload_a, shared) == orig_a
    assert _reconstruct_objects(payload_b, shared) == orig_b


@pytest.mark.slow
@pytest.mark.graph
def test_generated_bundle_uses_lazy_script_chunks(tmp_path, atlas):
    jk08a_rom = next(rom for rom in atlas["roms"] if rom["id"] == "JK08A")
    jk08a_atlas = {
        **atlas,
        "roms": [jk08a_rom],
        "architectures": {"JK08A": atlas["architectures"]["JK08A"]},
    }
    output = tmp_path / "rom-atlas"
    html_text, files, _ = build.build_bundle_files(jk08a_atlas, asset_prefix="")
    build._write_directory_bundle(output, "index.html", html_text, files)
    written = output
    entry = written / "index.html"
    text = entry.read_text(encoding="utf-8")

    assert written == output
    assert jk08a_rom["id"] == "JK08A"
    assert "__ROMVIZ_ASSET_PREFIX__" not in text
    assert "__ROMVIZ_MANIFEST_SRC__" not in text
    assert 'id="atlas-preloader"' in text
    assert 'id="design-sheet"' not in text
    assert 'href="assets/app.css"' in text
    assert 'src="data/manifest.js"' in text

    for asset in build.ASSETS:
        asset_path = written / "assets" / asset
        assert asset_path.exists()
        assert "fetch(" not in asset_path.read_text(encoding="utf-8")

    manifest_js = (written / "data" / "manifest.js").read_text(encoding="utf-8")
    manifest = _parse_chunk(manifest_js, "manifest")
    assert manifest["schemaVersion"] == 2
    assert manifest["roms"][0]["id"] == "JK08A"
    assert "objects" not in manifest["roms"][0]
    assert (written / manifest["chunks"]["roms"]["JK08A"]).exists()
    assert manifest["chunks"]["functions"]["7mfk"] == "data/functions/7mfk.js"
    assert (written / manifest["chunks"]["functions"]["7mfk"]).exists()
    assert (written / manifest["chunks"]["architectures"]["JK08A"]).exists()
    assert (written / manifest["chunks"]["coverage"]).exists()

    rom_js = (written / manifest["chunks"]["roms"]["JK08A"]).read_text(encoding="utf-8")
    rom_payload = _parse_chunk(rom_js, "rom:JK08A")
    assert rom_payload["objects"]
    assert rom_payload["functionsChunk"] == "7mfk"
    assert rom_payload["patchLayer"]["nodes"]

    fn_js = (written / manifest["chunks"]["functions"]["7mfk"]).read_text(encoding="utf-8")
    shared_functions = _parse_chunk(fn_js, "functions:7mfk")
    assert shared_functions
    shared_ids = {item["id"] for item in shared_functions}
    assert not any(item["id"] in shared_ids for item in rom_payload["objects"])
    assert _reconstruct_objects(rom_payload, shared_functions) == jk08a_rom["objects"]


@pytest.mark.slow
@pytest.mark.graph
def test_telemetry_layout_is_labeled_composed(rom_models):
    rom = rom_models["JK08A"]
    telemetry = [item for item in rom["objects"] if item["patch"] == "can-telemetry"]
    assert telemetry
    assert {item["patchStatus"] for item in telemetry} == {"composed"}


@pytest.mark.slow
@pytest.mark.graph
def test_custom_map_copies_remain_visible_as_patch_allocations_and_maps(rom_models):
    rom = rom_models["JK08A"]
    custom_maps = [item for item in rom["objects"] if item["kind"] == "custom-map"]
    patch_copies = [item for item in rom["objects"] if item["kind"] == "patch-map-copy"]

    assert len(custom_maps) > 0
    assert len(patch_copies) == len(custom_maps)
    assert {item["patch"] for item in custom_maps} == {"map-switching"}
