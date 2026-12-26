"""Actual per-layout bindings of graph-based architecture views."""

import tomllib
from copy import deepcopy
from pathlib import Path

import pytest

from tools.romviz import graph_atlas, model


def fixture_rows():
    def symbol(meaning, layout, kind, address, **props):
        return {
            "meaning": meaning,
            "props": {
                "key": f"{layout}-{address:08x}/{kind}",
                "layout": layout,
                "kind": kind,
                "address": address,
                "name": meaning.split("/")[0],
                **props,
            },
        }

    return {
        "fingerprint": "fixture",
        "layouts": [{"key": "7mfk"}, {"key": "jk00d"}],
        "images": [
            {"image": "JK08A", "layout": "7mfk"},
            {"image": "JK00A", "layout": "7mfk"},
            {"image": "JK00D", "layout": "jk00d"},
        ],
        "meanings": [
            {
                "key": "producer/fn",
                "name": "producer",
                "kind": "fn",
                "home": "7mfk",
                "title": "Producer",
                "level": "code",
                "block": "engine_speed/block",
            },
            {
                "key": "input/ram",
                "name": "input",
                "kind": "ram",
                "home": "7mfk",
                "width": 16,
                "summary": ["First statement.", "Second statement."],
            },
            {
                "key": "output/ram",
                "name": "output",
                "kind": "ram",
                "home": "7mfk",
                "width": 16,
                "former": ["old_speed"],
            },
            {"key": "alternative/ram", "name": "alternative", "kind": "ram"},
        ],
        "symbols": [
            symbol("producer/fn", "7mfk", "fn", 0x3000),
            symbol("producer/fn", "jk00d", "fn", 0x4000),
            symbol("input/ram", "7mfk", "ram", 0xFFFF1000),
            symbol("input/ram", "jk00d", "ram", 0xFFFF2000, width=32),
            symbol("output/ram", "7mfk", "ram", 0xFFFF1002),
            symbol("alternative/ram", "jk00d", "ram", 0xFFFF2002),
        ],
        "statuses": [
            {
                "meaning": "output/ram",
                "layout": "jk00d",
                "props": {"state": "unresolved", "count": 0},
            }
        ],
        "analogs": [
            {
                "from": "output/ram",
                "to": "alternative/ram",
                "props": {"note": "Separate mechanism."},
            }
        ],
        "entities": [
            {"key": "estimation/stage", "kind": "stage", "title": "Estimation"},
            {"key": "engine_speed/block", "kind": "block", "title": "Engine speed"},
            {"key": "speed/chain", "kind": "chain", "title": "Speed", "home": "7mfk"},
        ],
        "entity_refs": [
            {"from": "engine_speed/block", "kind": "STAGE", "to": "estimation/stage"},
            {"from": "speed/chain", "kind": "OUTPUT", "to": "output/ram"},
        ],
        "steps": [
            {
                "chain": "speed/chain",
                "order": 1,
                "props": {
                    "key": "speed#1",
                    "effect": "converts",
                    "sign": "negative",
                    "note": "y = 100 / x",
                },
            }
        ],
        "step_refs": [
            {"from": "speed#1", "kind": "FROM", "to": "input/ram"},
            {"from": "speed#1", "kind": "TO", "to": "output/ram"},
            {"from": "speed#1", "kind": "THROUGH", "order": 2, "to": "producer/fn"},
            {"from": "speed#1", "kind": "THROUGH", "order": 1, "to": "producer/fn"},
        ],
        "links": [
            {
                "from": "7mfk-ffff1002/ram",
                "to": "7mfk-00003000/fn",
                "kind": "WRITER",
                "props": {"verified": True},
            }
        ],
    }


def test_foreign_layout_uses_only_its_actual_symbol_addresses():
    knowledge = graph_atlas.Knowledge(fixture_rows())
    home, foreign = knowledge.model("7mfk"), knowledge.model("jk00d")
    assert {node.addr for node in home.nodes.values()} == {"00003000", "ffff1000", "ffff1002"}
    assert {node.addr for node in foreign.nodes.values()} == {"00004000", "ffff2000", "ffff2002"}
    shape = foreign.nodes["signal:ffff2000"].meta["shape"]
    assert isinstance(shape, dict)
    assert shape["width"] == 32
    assert foreign.nodes["signal:ffff2000"].meta["summaryLayout"] == "7mfk"
    assert foreign.nodes["function:00004000"].block == "engine-speed"
    assert len(home.chains) == 1
    assert not foreign.chains
    unavailable = foreign.chain_availability[0]
    assert (unavailable["bound"], unavailable["total"]) == (0, 1)
    assert unavailable["missing"][0]["meaning"] == "output/ram"
    assert unavailable["missing"][0]["symbol"] is None
    assert unavailable["missing"][0]["statuses"][0]["state"] == "unresolved"


def test_layout_specific_block_appears_where_its_members_are_bound():
    rows = fixture_rows()
    rows["entities"].append(
        {"key": "local_control/block", "kind": "block", "home": "jk00d", "title": "Local control"}
    )
    rows["entity_refs"].append(
        {"from": "local_control/block", "kind": "STAGE", "to": "estimation/stage"}
    )
    rows["meanings"][-1]["block"] = "local_control/block"
    knowledge = graph_atlas.Knowledge(rows)
    assert "local-control" not in {block.id for block in knowledge.model("7mfk").blocks}
    foreign = knowledge.model("jk00d")
    assert foreign.nodes["signal:ffff2002"].block == "local-control"
    assert "local-control" in {block.id for block in foreign.blocks}


def test_chain_scope_limits_projection_even_with_complete_foreign_bindings():
    rows = fixture_rows()
    rows["symbols"].append(
        {
            "meaning": "output/ram",
            "props": {
                "key": "jk00d-ffff2004/ram",
                "layout": "jk00d",
                "kind": "ram",
                "address": 0xFFFF2004,
                "name": "output",
            },
        }
    )
    assert graph_atlas.Knowledge(rows).model("jk00d").chains
    rows["entities"][-1]["layouts"] = ["7mfk"]
    knowledge = graph_atlas.Knowledge(rows)
    assert knowledge.model("7mfk").chains
    assert not knowledge.model("jk00d").chains
    assert not knowledge.model("jk00d").chain_availability


def test_chain_catalog_excludes_foreign_and_duplicate_chains():
    rows = fixture_rows()
    for name, home, layouts in [
        ("ignition-advance", "7mfk", None),
        ("vvel-lift", "7mfk", ["7mfk", "jk00c", "jk00d", "jk78c"]),
        ("airflow-jk78c", "jk78c", None),
        ("fuel-pulse-1me3b", "1me3b", ["1me3b", "1nd"]),
        ("fuel-pulse-1nd", "1nd", ["1nd"]),
    ]:
        key = f"{name}/chain"
        entity = {"key": key, "kind": "chain", "title": name, "home": home}
        if layouts is not None:
            entity["layouts"] = layouts
        rows["entities"].append(entity)
        output = "alternative/ram" if home == "jk78c" else "output/ram"
        rows["entity_refs"].append({"from": key, "kind": "OUTPUT", "to": output})
        rows["steps"].append({**rows["steps"][0], "chain": key})
    knowledge = graph_atlas.Knowledge(rows)

    def catalog(layout):
        return {
            chain["id"]: chain for chain in knowledge.model(layout).export()["chainAvailability"]
        }

    for layout in ("7mfk", "jk00c", "jk00d"):
        assert set(catalog(layout)) == {"ignition-advance", "speed"}
    assert catalog("jk78c")["vvel-lift"]["domain"] == "CVTC / VVEL"
    assert catalog("jk78c")["airflow-jk78c"]["bound"] == 0
    assert set(catalog("1nd")) == {"fuel-pulse-1nd", "ignition-advance", "speed"}
    assert set(catalog("1me3b")) == {"fuel-pulse-1me3b", "ignition-advance", "speed"}
    assert catalog("1nd")["fuel-pulse-1nd"]["domain"] == "Fuel"
    assert {
        chain["id"]: chain["domain"] for chain in knowledge.model("7mfk").export()["chains"]
    } == {
        "ignition-advance": "Ignition",
        "speed": "Sensors",
    }


def test_block_inventory_exports_bound_maps_and_axes_without_functions():
    rows = fixture_rows()
    rows["entities"].append({"key": "limiters/block", "kind": "block", "title": "Limiters"})
    rows["entity_refs"].append(
        {"from": "limiters/block", "kind": "STAGE", "to": "estimation/stage"}
    )
    for kind, address, shape in [
        ("tbl", 0x1200, {"cols": 8, "rows": 4}),
        ("axis", 0x1240, {"points": 8}),
    ]:
        meaning = f"limit/{kind}"
        rows["meanings"].append(
            {
                "key": meaning,
                "name": "limit",
                "kind": kind,
                "block": "limiters/block",
                "level": "code",
                "unit": "rpm",
            }
        )
        rows["symbols"].append(
            {
                "meaning": meaning,
                "props": {
                    "key": f"7mfk-{address:08x}/{kind}",
                    "layout": "7mfk",
                    "kind": kind,
                    "address": address,
                    "name": "limit",
                    **shape,
                },
            }
        )
    knowledge = graph_atlas.Knowledge(rows)
    view = knowledge.model("7mfk").export()
    blocks = {block["id"]: block for block in view["blocks"]}
    assert "inventory" not in blocks["engine-speed"]
    items = [view["nodes"][index] for index in blocks["limiters"]["inventory"]]
    assert [
        (item["kind"], item["addr"], item["meta"]["shape"], item["units"], item["confidence"])
        for item in items
    ] == [
        ("map", "00001200", {"cols": 8, "rows": 4}, "rpm", "code"),
        ("axis", "00001240", {"points": 8}, "rpm", "code"),
    ]
    foreign = knowledge.model("jk00d").export()
    assert (
        next(block for block in foreign["blocks"] if block["id"] == "limiters")["inventory"] == []
    )


def test_node_labels_prefer_editor_names_and_carry_editor_metadata():
    rows = fixture_rows()
    rows["meanings"] += [
        {
            "key": "timing_surface/tbl",
            "name": "timing_surface",
            "kind": "tbl",
            "home": "7mfk",
            "title": "Timing surface",
            "summary": ["Surface statement."],
            "editor": {
                "name": "Ignition Timing Surface",
                "category": "Ignition Timing / Surfaces",
                "view": "Surface view",
                "emit": True,
                "order": 4,
                "mask": "7F",
            },
        },
        {
            "key": "quiet-otter/tbl",
            "name": "quiet-otter",
            "kind": "tbl",
            "home": "7mfk",
            "summary": ["Unidentified 4x4 table. Its output is a byte."],
        },
    ]
    rows["symbols"] += [
        {
            "meaning": "timing_surface/tbl",
            "props": {
                "key": "7mfk-00009a1a/tbl",
                "layout": "7mfk",
                "kind": "tbl",
                "address": 0x9A1A,
                "name": "timing_surface",
                "cols": 16,
                "rows": 16,
                "storage": "uint8",
            },
        },
        {
            "meaning": "quiet-otter/tbl",
            "props": {
                "key": "7mfk-00009b1a/tbl",
                "layout": "7mfk",
                "kind": "tbl",
                "address": 0x9B1A,
                "name": "quiet-otter",
            },
        },
    ]
    view = graph_atlas.Knowledge(rows).model("7mfk")
    surface = view.nodes["map:00009a1a"]
    # The editor name precedes the title; presentation-only keys stay out.
    assert surface.label == "Ignition Timing Surface"
    assert surface.meta["editor"] == {
        "name": "Ignition Timing Surface",
        "category": "Ignition Timing / Surfaces",
        "view": "Surface view",
        "emit": True,
    }
    assert surface.meta["shape"] == {"cols": 16, "rows": 16, "storage": "uint8"}
    assert view.nodes["function:00003000"].label == "Producer"
    # A semantic name reads as words before the summary sentence.
    assert view.nodes["signal:ffff1000"].label == "Input"
    # A generated name gives way to the first summary sentence.
    unnamed = view.nodes["map:00009b1a"]
    assert unnamed.label == "Unidentified 4x4 table."
    assert unnamed.meta["editor"] == {}
    assert graph_atlas.readable_name("quiet-otter") == ""
    assert graph_atlas.readable_name("rev_limit_fuel_cut_caps") == "Rev limit fuel cut caps"


def test_bindings_show_siblings_formers_and_analogs_without_joining_them():
    knowledge = graph_atlas.Knowledge(fixture_rows())
    binding = knowledge.binding("output/ram", "7mfk")
    assert binding["former"] == ["old_speed"]
    assert binding["symbols"][0]["address"] == "ffff1002"
    assert binding["analogs"] == [
        {"to": "alternative/ram", "name": "alternative", "note": "Separate mechanism."}
    ]
    assert knowledge.binding("alternative/ram", "jk00d")["analogs"][0]["to"] == "output/ram"
    assert "alternative/ram" not in knowledge.model("7mfk").by_meaning


def test_steps_keep_repeated_call_order_and_layouts_share_one_snapshot():
    knowledge = graph_atlas.Knowledge(fixture_rows())
    home = knowledge.model("7mfk")
    assert knowledge.model("7mfk") is home
    assert home.chains[0].steps[0].via == ("function:00003000", "function:00003000")
    assert home.export()["fingerprint"] == "fixture"


def test_missing_intermediate_step_does_not_create_a_partial_chain():
    rows = deepcopy(fixture_rows())
    rows["symbols"] = [
        item
        for item in rows["symbols"]
        if item["meaning"] != "producer/fn" or item["props"]["layout"] != "7mfk"
    ]
    home = graph_atlas.Knowledge(rows).model("7mfk")
    assert not home.chains
    assert home.chain_availability[0]["missing"][0]["meaning"] == "producer/fn"


def test_l0_accesses_join_actual_symbols_and_distinguish_a_parameter_from_a_load():
    rows = fixture_rows()
    rows["accesses"] = [
        {
            "source": "7mfk-00003000/fn",
            "target": "7mfk-ffff1000/ram",
            "modes": ["param"],
            "producer": "l0",
        },
        {
            "source": "7mfk-00003000/fn",
            "target": "7mfk-ffff1002/ram",
            "modes": ["store", "load"],
            "producer": "derived",
        },
        {
            "source": "jk00d-00004000/fn",
            "target": "7mfk-ffff1002/ram",
            "modes": ["store"],
            "producer": "l0",
        },
    ]
    knowledge = graph_atlas.Knowledge(rows)
    home = knowledge.model("7mfk")
    assert home.chains[0].steps[0].support == "graph"
    reference = home.edges[("signal:ffff1000", "function:00003000", "access")]
    assert reference.roles == {"references"} and reference.origins == {"L0 export"}
    write = home.edges[("function:00003000", "signal:ffff1002", "data")]
    assert "L0 derived" in write.origins
    assert ("signal:ffff1002", "function:00003000", "data") in home.edges
    assert knowledge.model("jk00d").edges == {}


def test_endpoint_layout_scope_filters_a_shared_function_binding():
    rows = fixture_rows()
    rows["entities"].append(
        {
            "key": "sensor/endpoint",
            "kind": "endpoint",
            "title": "Sensor",
            "home": "7mfk",
            "layouts": ["7mfk"],
        }
    )
    rows["entity_refs"].extend(
        [
            {"from": "sensor/endpoint", "kind": "BLOCK", "to": "engine_speed/block"},
            {"from": "sensor/endpoint", "kind": "FUNCTION", "to": "producer/fn"},
        ]
    )
    knowledge = graph_atlas.Knowledge(rows)
    assert len(knowledge.model("7mfk").endpoints) == 1
    foreign = knowledge.model("jk00d")
    assert "producer/fn" in foreign.by_meaning
    assert not foreign.endpoints


def test_image_restriction_filters_nodes_relations_endpoints_and_complete_chains():
    rows = fixture_rows()
    rows["symbols"][0]["props"]["images"] = ["JK08A"]
    rows["entities"].append({"key": "sensor/endpoint", "kind": "endpoint", "title": "Sensor"})
    rows["entity_refs"].extend(
        [
            {"from": "sensor/endpoint", "kind": "BLOCK", "to": "engine_speed/block"},
            {"from": "sensor/endpoint", "kind": "FUNCTION", "to": "producer/fn"},
        ]
    )
    rows["accesses"] = [
        {
            "source": "7mfk-00003000/fn",
            "target": "7mfk-ffff1000/ram",
            "modes": ["load"],
            "producer": "l0",
        }
    ]
    knowledge = graph_atlas.Knowledge(rows)
    included = knowledge.model("7mfk", "JK08A")
    excluded = knowledge.model("7mfk", "JK00A")
    assert len(included.chains) == len(included.endpoints) == 1
    assert included.edges
    assert not excluded.chains and not excluded.endpoints and not excluded.edges
    assert set(excluded.by_meaning) == {"input/ram", "output/ram"}
    missing = excluded.chain_availability[0]["missing"]
    assert len(missing) == 1 and missing[0]["meaning"] == "producer/fn"
    assert missing[0]["symbol"] is None and missing[0]["reference"] is None
    assert missing[0]["availability"] == "image-excluded"
    assert missing[0]["image"] == "JK00A" and missing[0]["images"] == ["JK08A"]
    assert missing[0]["symbols"][0]["images"] == ["JK08A"]
    assert included is knowledge.model("7mfk", "JK08A")
    assert excluded is knowledge.model("7mfk", "JK00A") and excluded is not included
    assert included.export()["image"] == "JK08A" and included.export()["images"] == ["JK08A"]
    assert excluded.export()["image"] == "JK00A" and excluded.export()["images"] == ["JK00A"]
    foreign = knowledge.binding("output/ram", "jk00d", "JK00D")
    assert foreign["availability"] == "missing"
    assert foreign["former"] == ["old_speed"]
    assert foreign["statuses"][0]["state"] == "unresolved"
    assert foreign["analogs"][0]["to"] == "alternative/ram"


def test_coverage_states_every_block_meaning_on_every_layout():
    rows = fixture_rows()
    rows["meanings"][2]["block"] = "engine_speed/block"
    rows["statuses"][0]["props"]["note"] = "Search found no writer."
    rows["statuses"].append(
        {"meaning": "producer/fn", "layout": "jk78c", "props": {"state": "absent"}}
    )
    rows["symbols"][1]["props"].update(level="candidate", images=["JK00D"])
    rows["layouts"].append({"key": "jk78c"})
    found = graph_atlas.Knowledge(rows).coverage(["7mfk", "jk00d", "jk78c"])
    assert found["layouts"] == ["7mfk", "jk00d", "jk78c"]
    assert found["states"]["U"] == "unresolved" and found["states"]["."] == "no record"
    entries = {item["meaning"]: item for item in found["blocks"]["engine-speed"]}
    assert entries == {
        "producer/fn": {
            "meaning": "producer/fn",
            "title": "Producer",
            "states": "CDA",
            "images": {"jk00d": ["JK00D"]},
        },
        "output/ram": {
            "meaning": "output/ram",
            "title": "Output",
            "states": "BU.",
            "notes": {"jk00d": "Search found no writer."},
        },
    }


def test_images_with_the_same_applicable_symbols_share_one_view():
    rows = fixture_rows()
    rows["symbols"][0]["props"]["images"] = ["JK08A", "JK00A"]
    knowledge = graph_atlas.Knowledge(rows)
    shared = knowledge.model("7mfk", "JK08A")
    assert shared is knowledge.model("7mfk", "JK00A")
    assert knowledge.image_group("7mfk", "JK00A") == ("JK00A", "JK08A")
    found = shared.export()
    assert found["id"] == "JK00A+JK08A" and found["image"] is None
    assert found["images"] == ["JK00A", "JK08A"]
    assert (
        found["summary"]
        == "Architecture from symbols applicable to JK00A and JK08A in layout 7mfk."
    )
    bindings = [node["meta"]["binding"] for node in found["nodes"]]
    assert bindings and all(item["image"] is None for item in bindings)
    assert bindings[0]["images"] == ["JK08A", "JK00A"]


@pytest.mark.parametrize("image", ["JK00D", "unknown"])
def test_image_model_refuses_wrong_or_unregistered_layout_membership(image):
    knowledge = graph_atlas.Knowledge(fixture_rows())
    with pytest.raises(ValueError, match="belongs to .*not to 7mfk"):
        knowledge.model("7mfk", image)
    assert not knowledge.models


def annotation_rows():
    """A layout without ledgers: KB functions, tables and axes beside definition objects."""
    rows = deepcopy(fixture_rows())

    def symbol(meaning, kind, address, **props):
        return {
            "meaning": meaning,
            "props": {
                "key": f"jk00d-{address:08x}/{kind}",
                "layout": "jk00d",
                "kind": kind,
                "address": address,
                "name": meaning.split("/")[0],
                **props,
            },
        }

    rows["images"].append({"image": "JK00E", "layout": "jk00d"})
    rows["meanings"].extend(
        [
            {"key": "excluded/fn", "name": "excluded", "kind": "fn", "home": "jk00d"},
            {
                "key": "curve/tbl",
                "name": "curve",
                "kind": "tbl",
                "home": "7mfk",
                "level": "code",
                "role": "table",
                "cols": 8,
                "storage": "uint8",
                "editor": {"emit": False},
                "summary": "Curve read on the home layout.",
            },
            {"key": "census_only/tbl", "name": "census_only", "kind": "tbl", "home": "jk00d"},
            {
                "key": "published/tbl",
                "name": "published",
                "kind": "tbl",
                "home": "jk00d",
                "cols": 4,
                "rows": 2,
                "storage": "uint16",
                "editor": {"name": "Published"},
            },
            {
                "key": "declared/tbl",
                "name": "declared",
                "kind": "tbl",
                "home": "jk00d",
                "cols": 2,
                "storage": "uint8",
                "editor": {"name": "Declared"},
            },
            {"key": "bare/tbl", "name": "bare", "kind": "tbl", "home": "jk00d"},
            {
                "key": "grouped/tbl",
                "name": "grouped",
                "kind": "tbl",
                "home": "jk00d",
                "cols": 8,
                "rows": 2,
                "storage": "uint16",
            },
            {
                "key": "curve_axis/axis",
                "name": "curve_axis",
                "kind": "axis",
                "home": "jk00d",
                "points": 8,
                "storage": "uint8",
            },
            {
                "key": "published_axis/axis",
                "name": "published_axis",
                "kind": "axis",
                "home": "jk00d",
                "points": 4,
                "storage": "uint16",
            },
            {
                "key": "dual_table/tbl",
                "name": "dual_table",
                "kind": "tbl",
                "home": "jk00d",
                "cols": 4,
                "storage": "uint16",
                "editor": {"emit": False},
            },
            {
                "key": "dual_axis/axis",
                "name": "dual_axis",
                "kind": "axis",
                "home": "jk00d",
                "points": 4,
                "storage": "uint16",
            },
        ]
    )
    rows["symbols"].extend(
        [
            symbol("excluded/fn", "fn", 0x4100, images=["JK00E"]),
            symbol("curve/tbl", "tbl", 0x5000, note="Target note."),
            symbol("census_only/tbl", "tbl", 0x5100),
            symbol("published/tbl", "tbl", 0x5200),
            symbol("declared/tbl", "tbl", 0x5300),
            symbol("bare/tbl", "tbl", 0x5400),
            symbol("grouped/tbl", "tbl", 0x5800),
            symbol("curve_axis/axis", "axis", 0x5500),
            symbol("published_axis/axis", "axis", 0x5600),
            # One range in both roles: a table at a published axis, an axis at a published map.
            symbol("dual_table/tbl", "tbl", 0x5600),
            symbol("dual_axis/axis", "axis", 0x5200),
        ]
    )
    rows["links"].append(
        {"from": "jk00d-00005000/tbl", "to": "jk00d-00005500/axis", "kind": "AXIS", "props": {}}
    )
    rows["census_maps"] = [
        {"image": "JK00D", "address": "00005000", "width": 8, "height": None, "storage": "uint8"},
        {"image": "JK00D", "address": "00005100", "width": 8, "height": None, "storage": "uint16"},
        {"image": "JK00D", "address": "00005800", "width": 8, "height": None, "storage": "uint16"},
        {"image": "JK00D", "address": "00005810", "width": 8, "height": None, "storage": "uint16"},
    ]
    rows["census_axes"] = [
        {"image": "JK00D", "address": "00005600", "count": 4, "storage": "uint16"}
    ]
    rows["census_axis_uses"] = [
        {"image": "JK00D", "map": "00005100", "address": "00005600"},
        {"image": "JK00D", "map": "00005800", "address": "00005880"},
        {"image": "JK00D", "map": "00005810", "address": "00005880"},
    ]
    return rows


def definition_objects():
    return [
        {
            "id": "definition-map:0:00005200",
            "kind": "definition-map",
            "layer": "maps",
            "start": 0x5200,
            "end": 0x5210,
        },
        {
            "id": "definition-axis:00005600",
            "kind": "definition-axis",
            "layer": "axes",
            "start": 0x5600,
            "end": 0x5608,
        },
    ]


def meta(item):
    return {entry["label"]: entry["value"] for entry in item["meta"]}


def test_kb_tables_and_axes_fill_the_address_map_without_duplicating_definitions():
    knowledge = graph_atlas.Knowledge(annotation_rows())
    annotations = knowledge.address_annotations("jk00d", "JK00D")
    found, conflicts = model._kb_calibration_objects(
        annotations, definition_objects(), knowledge, "JK00D", "jk00d", 0x10000
    )
    by_id = {item["id"]: item for item in found}

    assert conflicts == []
    assert set(by_id) == {
        "kb-map:00005000",
        "kb-map:00005100",
        "kb-map:00005300",
        "kb-map:00005400",
        "kb-map:00005800",
        "kb-map:00005600",
        "kb-axis:00005500",
        "kb-axis:00005200",
    }
    curve = by_id["kb-map:00005000"]
    assert (curve["label"], curve["layer"], curve["kind"]) == ("curve", "maps", "kb-map")
    assert (curve["end"] - curve["start"], curve["exactExtent"]) == (8, True)
    assert {"hidden", "kb", "map"} <= set(curve["tags"])
    assert curve["description"] == "Curve read on the home layout."
    assert curve["note"] == "Target note."
    assert meta(curve)["Editor"] == "emit = false"
    assert meta(curve)["Geometry"] == "kb meaning"
    assert meta(curve)["Summary layout"] == "7mfk"
    assert "Note layout" not in meta(curve)
    assert meta(curve)["Symbol"] == "curve/tbl/jk00d-00005000"
    assert curve["related"] == [{"label": "Axis 0x005500", "address": 0x5500}]
    census = by_id["kb-map:00005100"]
    assert (census["end"] - census["start"], meta(census)["Geometry"]) == (16, "census")
    assert meta(census)["Editor"] == "no editor declaration"
    assert census["related"] == [{"label": "Axis 0x005600", "address": 0x5600}]
    assert meta(by_id["kb-map:00005300"])["Editor"] == "declared, not published for JK00D"
    bare = by_id["kb-map:00005400"]
    assert (bare["end"] - bare["start"], bare["exactExtent"]) == (1, False)
    assert meta(bare)["Geometry"] == "unknown"
    # Two adjacent 8x1 census curves on one census axis form the grouped 8x2 table.
    assert by_id["kb-map:00005800"]["end"] - 0x5800 == 32
    axis = by_id["kb-axis:00005500"]
    assert (axis["layer"], axis["end"] - axis["start"]) == ("axes", 8)
    assert axis["related"] == [{"label": "Map 0x005000", "address": 0x5000}]
    # A dual role is published through the definition object of its other kind.
    dual_table, dual_axis = by_id["kb-map:00005600"], by_id["kb-axis:00005200"]
    assert "hidden" not in dual_table["tags"] and "hidden" not in dual_axis["tags"]
    assert meta(dual_table)["Editor"] == (
        "published as definition-axis:00005600 through published_axis"
    )
    assert meta(dual_axis)["Editor"] == ("published as definition-map:0:00005200 through published")
    assert (dual_table["end"] - dual_table["start"], dual_axis["end"] - dual_axis["start"]) == (
        8,
        8,
    )


def test_published_objects_receive_the_kb_binding_and_keep_their_geometry():
    knowledge = graph_atlas.Knowledge(annotation_rows())
    objects = definition_objects()
    model._bind_objects(objects, {"layout": "jk00d", "image": "JK00D"}, knowledge)
    assert [item["binding"]["reference"] for item in objects] == [
        "published/tbl/jk00d-00005200",
        "published_axis/axis/jk00d-00005600",
    ]
    assert [(item["start"], item["end"]) for item in objects] == [
        (0x5200, 0x5210),
        (0x5600, 0x5608),
    ]


def row(rows, group, field, value):
    return next(item for item in rows[group] if item[field] == value)


@pytest.mark.parametrize(
    ("change", "reported"),
    [
        (
            lambda rows: row(rows, "meanings", "key", "published/tbl").update(rows=4),
            "published/tbl",
        ),
        (lambda rows: row(rows, "census_maps", "address", "00005000").update(width=4), "curve/tbl"),
        (
            lambda rows: row(rows, "census_maps", "address", "00005810").update(storage="uint8"),
            "grouped/tbl",
        ),
        # Equal size, other shape.
        (
            lambda rows: row(rows, "census_maps", "address", "00005000").update(width=4, height=2),
            "curve/tbl",
        ),
        # One wide table cannot run over adjacent census curves.
        (
            lambda rows: row(rows, "meanings", "key", "grouped/tbl").update(cols=16, rows=1),
            "grouped/tbl",
        ),
        # Grouped curves share one census axis set.
        (
            lambda rows: row(rows, "census_axis_uses", "map", "00005810").update(
                address="00005890"
            ),
            "grouped/tbl",
        ),
    ],
)
def test_geometry_conflicts_are_reported(change, reported):
    rows = annotation_rows()
    change(rows)
    knowledge = graph_atlas.Knowledge(rows)
    _found, conflicts = model._kb_calibration_objects(
        knowledge.address_annotations("jk00d", "JK00D"),
        definition_objects(),
        knowledge,
        "JK00D",
        "jk00d",
        0x10000,
    )
    assert len(conflicts) == 1 and conflicts[0].startswith(f"{reported}/jk00d-")


def test_kb_functions_become_reviewed_objects_for_their_images(tmp_path, monkeypatch):
    (tmp_path / "funcs.csv").write_text(
        "addr,size,is_external,is_thunk\n00004000,64,false,false\n00004100,32,false,false\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(model.rom_sources, "l0_dir", lambda rom: tmp_path)
    monkeypatch.setattr(model.rom_sources, "function_names", lambda rom: {})
    knowledge = graph_atlas.Knowledge(annotation_rows())
    manifest = {"rom": "JK00D"}
    for image, kb_entries in (("JK00D", {0x4000}), ("JK00E", {0x4000, 0x4100})):
        warnings = []
        objects = model._function_objects(
            manifest, 0x10000, warnings, knowledge.address_annotations("jk00d", image), "jk00d"
        )
        reviewed = {item["start"] for item in objects if item["reviewed"]}
        assert reviewed == kb_entries
        assert warnings == []
    producer = objects[0]
    assert (producer["kind"], producer["label"]) == ("reviewed-function", "producer")
    assert producer["confidence"] == "code"
    assert "kb" in producer["tags"]
    assert meta(producer)["Meaning"] == "producer/fn"
    assert meta(producer)["Block"] == "engine_speed/block"
    assert producer["source"].endswith("funcs.csv:2")
    excluded = model._function_objects(
        manifest, 0x10000, [], knowledge.address_annotations("jk00d", "JK00D"), "jk00d"
    )[1]
    assert (excluded["kind"], excluded["label"]) == ("function-structure", "FUN_00004100")


class AnnotationSpy:
    def __init__(self):
        self.calls = []

    def address_annotations(self, layout, image):
        self.calls.append((layout, image))
        return []


def test_ledger_manifests_never_request_kb_annotations():
    spy = AnnotationSpy()
    architecture = {"layout": "7mfk", "image": "JK08A"}
    for fields in (
        {"reviewed_functions": "f"},
        {"map_ledger": "m"},
        {"reviewed_functions": "f", "map_ledger": "m"},
    ):
        assert model._kb_annotations({"rom": "JK08A", **fields}, spy, architecture) is None
    assert spy.calls == []
    assert model._kb_annotations({"rom": "JK78C"}, spy, {"layout": "jk78c"}) == []
    assert spy.calls == [("jk78c", "JK78C")]


@pytest.mark.parametrize("images", [None, [], ["JK08A"], ["JK08A", "JK00A"]])
def test_semantic_object_binding_respects_image_scope_and_preserves_geometry(images):
    rows = fixture_rows()
    if images is not None:
        rows["symbols"][0]["props"]["images"] = images
    knowledge = graph_atlas.Knowledge(rows)
    original: dict[str, object] = {
        "id": "function:00003000",
        "kind": "reviewed-function",
        "start": 0x3000,
        "end": 0x3100,
        "layer": "functions",
        "label": "Producer",
    }
    for image in ("JK08A", "JK00A"):
        item: dict[str, object] = deepcopy(original)
        architecture = {"layout": "7mfk", "image": image}
        model._bind_objects([item], architecture, knowledge)
        expected = not images or image in images
        assert ("binding" in item) == expected
        assert {key: value for key, value in item.items() if key != "binding"} == original
        if expected:
            binding = item["binding"]
            assert isinstance(binding, dict)
            assert binding["availability"] == "bound"
            assert binding["image"] == image
            assert binding["reference"] == "producer/fn/7mfk-00003000"


def test_sibling_image_inherits_layout_census_while_preserving_own_entries():
    rows = annotation_rows()
    rows["images"].append({"image": "JK00F", "layout": "jk00d"})
    rows["census_maps"].append(
        {"image": "JK00E", "address": "00005100", "width": 4, "height": 2, "storage": "uint8"}
    )
    rows["census_axis_uses"].append({"image": "JK00E", "map": "00005100", "address": "00005900"})
    knowledge = graph_atlas.Knowledge(rows)

    # Catalog-free sibling JK00F has no own census rows and inherits deterministically from JK00D.
    assert knowledge.census_entry("JK00F", "tbl", 0x5000) == {
        "cols": 8,
        "rows": 1,
        "storage": "uint8",
    }
    assert knowledge.census_entry("JK00F", "axis", 0x5600) == {"points": 4, "storage": "uint16"}
    assert knowledge.census_related("JK00F", "tbl", 0x5100) == frozenset({0x5600})
    assert knowledge.census_related("JK00F", "tbl", 0x5800) == frozenset({0x5880})
    assert knowledge.census_related("JK00F", "axis", 0x5880) == frozenset({0x5800, 0x5810})

    # Census-bearing images stay isolated without hybrid union or cross-image leakage.
    assert knowledge.census_entry("JK00E", "tbl", 0x5100) == {
        "cols": 4,
        "rows": 2,
        "storage": "uint8",
    }
    assert knowledge.census_related("JK00E", "tbl", 0x5100) == frozenset({0x5900})
    assert knowledge.census_entry("JK00D", "tbl", 0x5100) == {
        "cols": 8,
        "rows": 1,
        "storage": "uint16",
    }
    assert knowledge.census_related("JK00D", "tbl", 0x5100) == frozenset({0x5600})
    assert knowledge.census_related("JK00D", "axis", 0x5900) == frozenset()

    # Unrelated layout or unregistered image gets no fallback from jk00d.
    assert knowledge.census_entry("JK08A", "tbl", 0x5000) is None
    assert knowledge.census_related("JK08A", "tbl", 0x5800) == frozenset()
    assert knowledge.census_entry("UNKNOWN", "tbl", 0x5000) is None
    assert knowledge.census_related("UNKNOWN", "tbl", 0x5800) == frozenset()


def test_kb_diagnostic_objects_build_from_knowledge_snapshot():
    rows = fixture_rows()
    rows["diagnostic_bindings"] = [
        {
            "rom": "JK08A",
            "id": "b-2",
            "firmware_addr": "ffff11f4",
            "diagnostic_label": "DID 0x1201",
            "kind": "runtime_value",
            "confidence": "code",
            "note": "RPM word.",
            "src": ["kb/ram/rpm.toml"],
        },
        {
            "rom": "JK08A",
            "id": "b-1",
            "firmware_addr": "ffff11f4",
            "diagnostic_label": "Engine Speed",
            "kind": "runtime_value",
            "confidence": "silicon",
            "note": "",
            "src": ["kb/ram/rpm.toml", "kb/ram/rpm_extra.toml"],
        },
        {
            "rom": "JK08A",
            "id": "b-0",
            "firmware_addr": "ffff11f4",
            "diagnostic_label": "Engine Speed",
            "kind": "runtime_value",
            "confidence": "code",
            "note": "",
            "src": [],
        },
        {
            "rom": "JK00A",
            "id": "other",
            "firmware_addr": "ffff11f4",
            "diagnostic_label": "Other",
            "kind": "runtime_value",
            "confidence": "code",
            "note": "",
            "src": "kb/ram/other.toml",
        },
        {
            "rom": "JK08A",
            "id": "oob",
            "firmware_addr": "ffffffff",
            "diagnostic_label": "Out of ROM",
            "kind": "runtime_value",
            "confidence": "code",
            "note": "",
            "src": "kb/ram/oob.toml",
        },
    ]
    knowledge = graph_atlas.Knowledge(rows)
    found = model._kb_diagnostic_objects(knowledge, "JK08A", 0xFFFF8000)
    assert len(found) == 1
    obj = found[0]
    assert obj["id"] == "diagnostic-binding:ffff11f4"
    assert obj["layer"] == "diagnostics"
    assert obj["kind"] == "diagnostic-binding"
    assert obj["label"] == "3 diagnostic bindings"
    assert obj["description"] == "DID 0x1201; Engine Speed"
    assert obj["confidence"] == "code, silicon"
    assert obj["note"] == "RPM word."
    assert obj["source"] == "kb graph; kb/ram/rpm.toml; kb/ram/rpm_extra.toml"
    assert obj["exactExtent"] is False
    assert model._kb_diagnostic_objects(knowledge, "UNKNOWN", 0xFFFF8000) == []


def test_non_vvel_layouts_cover_all_non_vq37_registered_layouts():
    root = Path(__file__).resolve().parents[3]
    homology = tomllib.loads((root / "rom-images/homology.toml").read_text(encoding="utf-8"))[
        "family"
    ]
    identities = tomllib.loads((root / "defs/rom-identities.toml").read_text(encoding="utf-8"))[
        "rom"
    ]
    expected_non_vvel = {
        layout_id
        for row in homology.values()
        for layout_id, image in row["layouts"].items()
        if "VQ37" not in identities[image].get("submodel", "")
    }
    assert expected_non_vvel == graph_atlas.NON_VVEL_LAYOUTS
