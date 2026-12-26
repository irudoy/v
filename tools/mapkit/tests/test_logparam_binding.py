import ast
import operator
import tomllib
import unittest
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from kb import api as kb_api
from patches import rom_address_profiles
from tools.mapkit import build_rom_defs, definition_model, definition_projections
from tools.protocols import can_telemetry

_BIN_OPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
_UNARY_OPS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _eval_scale_expr(expr: str, x: float) -> float:
    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.Name) and node.id == "x":
            return float(x)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return float(_UNARY_OPS[type(node.op)](_eval(node.operand)))
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            return float(_BIN_OPS[type(node.op)](_eval(node.left), _eval(node.right)))
        raise ValueError(f"Unsupported scaling expression node: {ast.dump(node)}")

    return _eval(ast.parse(expr, mode="eval"))


ROOT = Path(__file__).resolve().parents[3]
SOURCE_ROM = "JK08A"

STOCK_CAN_CHANNELS = frozenset({"stock_rpm", "coolant_551_c", "app_180_pct"})

BINDINGS = {
    "channel": {
        "ffff11ae": {"key": "stock_rpm", "units": "RPM"},
        "ffff102c": {"key": "normalized_load", "units": "Normalized BFS [%]"},
        "ffff106f": {
            "key": "coolant_551_c",
            "static_axis_name": "Coolant Temperature [deg C]",
        },
    }
}


def implicit_map(**changes):
    row = {
        "addr": "000126e4",
        "confidence": "code",
        "evidence": (
            "consumer:0004fbe2@structural;indexed_by:ffff106f@structural;"
            "indexed_by:ffff11b3@structural;site:0004fc02"
        ),
    }
    row.update(changes)
    return row


def labelled_table(**changes):
    row = {
        "static_axis": [-40, -30, -20, -10, 0, 10, 20, 30],
        "static_axis_name": "Coolant Temperature [deg C]",
        "static_axis_operand": "ffff106f",
    }
    row.update(changes)
    return row


def axis(**changes):
    row = {
        "addr": "00012f2e",
        "kind": "rpm",
        "units": "RPM",
        "scale_expr": "x*50",
        "to_byte": "x/50",
        "scale_conf": "code",
        "scale_evidence": ("site:000bfe1c;indexed_by:ffff11ae@confidence;spec:4*12.5=50"),
        "storagetype": "uint8",
        "len": 16,
    }
    row.update(changes)
    return row


def tracked_overrides():
    with (ROOT / "defs" / f"{SOURCE_ROM}.overrides.toml").open("rb") as stream:
        return tomllib.load(stream)


def _axis_lookup_operands(symbol):
    return sorted(
        link["other_addr"]
        for link in symbol["links"]
        if link["direction"] == "out"
        and link["offset"] is None
        and link["other_addr"] is not None
        and (
            link["type"] == "index" or (link["type"] == "depends" and "indexed_by" in link["roles"])
        )
    )


def tracked_axes():
    return {
        addr: {
            "addr": addr,
            "kind": row["quantity"],
            "units": row["unit"],
            "scale_expr": row["scale"],
            "to_byte": row["to_raw"],
            "scale_conf": row["scale_level"],
            "lookup_operands": _axis_lookup_operands(row),
        }
        for addr, row in kb_api.layout_symbols("7mfk", "axis").items()
    }


def stream_fields():
    """Return the fields of the telemetry profile."""
    path = ROOT / "patches" / "can_telemetry" / "can-telemetry-profile.toml"
    with path.open("rb") as stream:
        profile = tomllib.load(stream)
    return list(profile["field"])


def load_resolved_pack():
    from romcore import rom_defs_pack

    return rom_defs_pack.load_resolved_pack(ROOT / "defs" / "rom-defs")


class AxisChannelRuleTest(unittest.TestCase):
    def test_code_scaled_axis_names_the_channel_of_its_single_operand(self):
        self.assertEqual(definition_model.axis_channel(axis(), BINDINGS), "stock_rpm")

    def test_axis_without_a_declaration_section_stays_without_live_data(self):
        self.assertIsNone(definition_model.axis_channel(axis(), {}))

    def test_scaling_below_code_stays_without_live_data(self):
        self.assertIsNone(definition_model.axis_channel(axis(scale_conf="candidate"), BINDINGS))

    def test_axis_without_an_operand_stays_without_live_data(self):
        self.assertIsNone(
            definition_model.axis_channel(
                axis(scale_evidence="site:0004e250;spec:4*12.5=50"), BINDINGS
            )
        )
        self.assertIsNone(definition_model.axis_channel(axis(scale_evidence=None), BINDINGS))

    def test_undeclared_operand_stays_without_live_data(self):
        self.assertIsNone(
            definition_model.axis_channel(
                axis(scale_evidence="indexed_by:ffff11b6@structural"), BINDINGS
            )
        )

    def test_two_operands_stay_without_live_data(self):
        self.assertIsNone(
            definition_model.axis_channel(
                axis(
                    scale_evidence=("indexed_by:ffff11ae@structural;indexed_by:ffff102c@structural")
                ),
                BINDINGS,
            )
        )

    def test_operand_with_an_offset_stays_without_live_data(self):
        self.assertIsNone(
            definition_model.axis_channel(
                axis(scale_evidence="indexed_by:ffff11ae+2@structural"),
                BINDINGS,
            )
        )

    def test_units_other_than_the_declared_units_stay_without_live_data(self):
        self.assertIsNone(
            definition_model.axis_channel(
                axis(
                    units="Base Fuel Schedule (ms)",
                    scale_evidence="indexed_by:ffff102c@structural",
                ),
                BINDINGS,
            )
        )

    def test_a_declared_scale_binds_an_axis_of_any_confidence(self):
        declared = {
            "channel": {
                "ffff11ae": {
                    "key": "stock_rpm",
                    "units": "RPM",
                    "scale": "x*50",
                }
            }
        }
        self.assertEqual(
            definition_model.axis_channel(axis(scale_conf="candidate"), declared),
            "stock_rpm",
        )
        self.assertEqual(definition_model.axis_channel(axis(), declared), "stock_rpm")

    def test_a_scale_other_than_the_axis_expression_stays_without_live_data(self):
        declared = {
            "channel": {
                "ffff11ae": {
                    "key": "stock_rpm",
                    "units": "RPM",
                    "scale": "x*12.5",
                }
            }
        }
        for conf in ("candidate", "code"):
            with self.subTest(scale_conf=conf):
                self.assertIsNone(definition_model.axis_channel(axis(scale_conf=conf), declared))

    def test_malformed_scale_evidence_stops_generation(self):
        with self.assertRaises(SystemExit):
            definition_model.axis_channel(axis(scale_evidence="indexed_by:ffff11ae"), BINDINGS)

    def test_rom_axis_carries_channel_key_only_for_a_bound_axis(self):
        bound = build_rom_defs._build_rom_axis(axis(), BINDINGS)
        self.assertIsNone(bound["logparam"])
        self.assertEqual(bound["channel_key"], "stock_rpm")
        unbound = build_rom_defs._build_rom_axis(axis(scale_conf="candidate"), BINDINGS)
        self.assertIsNone(unbound["logparam"])
        self.assertIsNone(unbound["channel_key"])


class ChannelDeclarationTest(unittest.TestCase):
    def test_declaration_is_validated(self):
        rejected = (
            {"channel": []},
            {"channel": {"FFFF11AE": {"key": "a", "units": "RPM"}}},
            {"channel": {"ffff11ae": "a"}},
            {"channel": {"ffff11ae": {"key": "a"}}},
            {"channel": {"ffff11ae": {"units": "RPM"}}},
            {"channel": {"ffff11ae": {"key": "a", "static_axis_name": ""}}},
            {"channel": {"ffff11ae": {"key": "", "units": "RPM"}}},
            {"channel": {"ffff11ae": {"key": "a b", "units": "RPM"}}},
            {"channel": {"ffff11ae": {"key": "a", "units": 1}}},
            {"channel": {"ffff11ae": {"key": "a", "units": "RPM", "x": 1}}},
            {"channel": {"ffff11ae": {"key": "a", "units": "RPM", "scale": ""}}},
            {
                "channel": {
                    "ffff11ae": {
                        "key": "a",
                        "static_axis_name": "Engine Speed [RPM]",
                        "scale": "x*50",
                    }
                }
            },
        )
        for overrides in rejected:
            with self.subTest(overrides=overrides), self.assertRaises(SystemExit):
                definition_model.channel_bindings(overrides)
        self.assertEqual(definition_model.channel_bindings({}), {})
        binding = definition_model.channel_bindings(BINDINGS)["ffff102c"]
        self.assertEqual(binding.key, "normalized_load")
        self.assertEqual(binding.units, "Normalized BFS [%]")
        self.assertIsNone(binding.scale)
        self.assertIsNone(binding.static_axis_name)

    def test_tracked_declaration_names_known_channels(self):
        known = STOCK_CAN_CHANNELS | set(definition_projections.published_channel_fields())
        bindings = definition_model.channel_bindings(tracked_overrides())
        self.assertTrue(bindings)
        for operand, binding in bindings.items():
            with self.subTest(operand=operand):
                self.assertIn(binding.key, known)

    def test_tracked_declarations_publish_the_domain_of_their_axes(self):
        overrides = tracked_overrides()
        declarations = definition_model.channel_bindings(overrides)
        fields = {field["source"]: field["name"] for field in stream_fields() if "source" in field}
        published = definition_projections.published_channel_fields()
        schema = can_telemetry.load_schema(can_telemetry.DEFAULT_SCHEMA)
        calibrations = can_telemetry.calibrations(schema)
        checked = {}
        for row in tracked_axes().values():
            channel_key = definition_model.axis_channel(row, overrides)
            if channel_key is None or not channel_key:
                continue
            (operand,) = row["lookup_operands"]
            assert operand is not None
            field = fields.get(int(operand, 16))
            if field is None:
                continue
            with self.subTest(axis=row["addr"], operand=operand):
                source = published[channel_key]
                self.assertEqual(source, field)
                calibration = calibrations[source]
                self.assertEqual(calibration.offset, 0)
                point = _eval_scale_expr(row["scale_expr"], 1)
                multiplier = point / calibration.factor
                declared = declarations[operand].scale
                self.assertIn(
                    round(multiplier),
                    (1,) if declared is not None else tuple(1 << shift for shift in range(8)),
                )
                self.assertAlmostEqual(multiplier, round(multiplier))
                if declared is not None:
                    for raw in (0, 1, 1000, 3172):
                        self.assertAlmostEqual(
                            calibration.apply(raw),
                            _eval_scale_expr(declared, raw),
                        )
            checked[row["addr"]] = (operand, round(multiplier))
        count_sources = {"ffff1170", "ffff1980"}
        for operand in count_sources:
            self.assertEqual(declarations[operand].scale, "x")
            units = declarations[operand].units
            assert units is not None
            self.assertTrue(units.endswith("[count]"))
        self.assertEqual(
            {operand for operand, _ in checked.values()},
            {operand for operand in declarations if int(operand, 16) in fields} - count_sources,
        )
        self.assertIn("000155a0", checked)
        self.assertTrue(any(power > 1 for _, power in checked.values()))

    def test_count_flow_declarations_do_not_bind_percentage_axes(self):
        overrides = tracked_overrides()
        used = set()
        for row in tracked_axes().values():
            if definition_model.axis_channel(row, overrides) is not None:
                used.update(row["lookup_operands"])
        for table in overrides["table"].values():
            operand = table.get("static_axis_operand")
            if operand:
                used.add(operand)
        declarations = definition_model.channel_bindings(overrides)
        self.assertEqual(set(declarations) - used, {"ffff1170", "ffff1980"})
        for row in tracked_axes().values():
            if row["addr"] in {"00011d4c", "00014114"}:
                self.assertIsNone(definition_model.axis_channel(row, overrides))


class StaticAxisChannelRuleTest(unittest.TestCase):
    def test_labels_of_a_declared_operand_name_the_channel(self):
        self.assertEqual(
            definition_model.static_axis_channel(implicit_map(), labelled_table(), BINDINGS),
            "coolant_551_c",
        )

    def test_a_table_without_the_declaration_stays_without_live_data(self):
        self.assertIsNone(
            definition_model.static_axis_channel(
                implicit_map(),
                labelled_table(static_axis_operand=None),
                BINDINGS,
            )
        )

    def test_an_operand_outside_the_map_evidence_stops_generation(self):
        with self.assertRaises(SystemExit):
            definition_model.static_axis_channel(
                implicit_map(evidence="consumer:0004fbe2@structural"),
                labelled_table(),
                BINDINGS,
            )

    def test_an_undeclared_operand_stops_generation(self):
        with self.assertRaises(SystemExit):
            definition_model.static_axis_channel(implicit_map(), labelled_table(), {"channel": {}})

    def test_an_axis_name_other_than_the_declared_name_stops_generation(self):
        with self.assertRaises(SystemExit):
            definition_model.static_axis_channel(
                implicit_map(),
                labelled_table(static_axis_name="Coolant Temperature"),
                BINDINGS,
            )

    def test_a_rom_axis_declaration_does_not_reach_static_labels(self):
        with self.assertRaises(SystemExit):
            definition_model.static_axis_channel(
                implicit_map(evidence="indexed_by:ffff11ae@structural"),
                labelled_table(
                    static_axis_operand="ffff11ae",
                    static_axis_name="Engine Speed [RPM]",
                ),
                BINDINGS,
            )

    def test_a_relocated_map_keeps_its_labels_without_live_data(self):
        self.assertIsNone(
            definition_model.static_axis_channel(
                implicit_map(confidence="candidate"),
                labelled_table(),
                BINDINGS,
            )
        )

    def test_a_declaration_without_labels_stops_generation(self):
        table = labelled_table()
        del table["static_axis"]
        with self.assertRaises(SystemExit):
            definition_model.static_axis_channel(implicit_map(), table, BINDINGS)

    def test_static_axis_carries_channel_key_only_when_bound(self):
        bound = build_rom_defs._build_static_axis(
            [-40, -30],
            "Coolant Temperature [deg C]",
            channel_key="coolant_551_c",
        )
        self.assertIsNone(bound["logparam"])
        self.assertEqual(bound["channel_key"], "coolant_551_c")
        unbound = build_rom_defs._build_static_axis([-40, -30], "Index")
        self.assertIsNone(unbound["logparam"])
        self.assertIsNone(unbound["channel_key"])


class TrackedDefinitionChannelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.overrides = tracked_overrides()
        cls.axes = tracked_axes()
        cls.pack = load_resolved_pack()
        cls.rom = cls.pack[SOURCE_ROM]

    def axis_entries(self):
        for table in self.rom["tables"]:
            for axis_key in ("x_axis", "y_axis"):
                ax = table.get(axis_key)
                if ax and ax["kind"] == "rom" and ax["address"] is not None:
                    yield table, ax

    def test_every_rom_axis_follows_the_declared_rule(self):
        checked = 0
        for table, ax in self.axis_entries():
            address = f"{ax['address']:08x}"
            with self.subTest(table=table["name"], axis=address):
                self.assertIsNone(ax["logparam"])
                if address in self.axes:
                    self.assertEqual(
                        ax["channel_key"],
                        definition_model.axis_channel(self.axes[address], self.overrides),
                    )
                else:
                    self.assertIsNone(ax["channel_key"])
            checked += 1
        self.assertGreater(checked, 0)

    def test_every_static_axis_follows_the_declared_rule(self):
        bound = set()
        for table in self.rom["tables"]:
            for axis_key in ("x_axis", "y_axis"):
                ax = table.get(axis_key)
                if not ax or ax["kind"] != "static":
                    continue
                self.assertIsNone(ax.get("logparam"))
                if ax.get("channel_key"):
                    bound.add((table["name"], ax["channel_key"]))
                    self.assertTrue(ax.get("name"))
        channels = {ch for _name, ch in bound}
        self.assertEqual(
            channels,
            {"coolant_551_c", "stock_rpm", "normalized_load"},
        )

    def test_coolant_and_speed_curves_support_the_overlay(self):
        expected = {
            "Map 1 - DFCO Entry RPM Threshold": "coolant_551_c",
            "Map 5 - DFCO Hold RPM Threshold": "coolant_551_c",
            "Map 1 - Timing-State Addend - Default/Post-Transition": "stock_rpm",
            "End of Injection Angle - Base": "stock_rpm",
            "End of Injection Angle - Conditional": "stock_rpm",
        }
        found = {}
        for table in self.rom["tables"]:
            for axis_key in ("x_axis", "y_axis"):
                ax = table.get(axis_key)
                if ax and ax["kind"] == "static" and ax.get("channel_key"):
                    found[table["name"]] = ax["channel_key"]
        for name, channel_key in expected.items():
            with self.subTest(table=name):
                self.assertEqual(found.get(name), channel_key)

    def surface_channels(self):
        params = {}
        for table in self.rom["tables"]:
            if table["type"] == "3D":
                params[table["name"]] = (
                    table["x_axis"]["channel_key"] if table.get("x_axis") else None,
                    table["y_axis"]["channel_key"] if table.get("y_axis") else None,
                )
        return params

    def test_load_and_speed_surfaces_support_the_overlay(self):
        expected = {
            "Ignition Timing Surface - Cold State",
            "Map 1 - Ignition Timing Surface - High-Octane State",
            "Map 5 - Ignition Timing Surface - High-Detonation State",
            "Target Mixture - Main",
            "Intake CVTC Target - Main",
            "Engine Torque Surface",
        }
        params = self.surface_channels()
        for name in sorted(expected):
            with self.subTest(table=name):
                self.assertEqual(params[name], ("normalized_load", "stock_rpm"))

    def test_fuel_compensation_count_columns_do_not_bind_percentage_axes(self):
        params = self.surface_channels()
        for index in range(1, 6):
            name = f"Map {index} - Fuel Compensation - Main"
            with self.subTest(table=name):
                self.assertEqual(params[name], (None, "stock_rpm"))

    def test_requested_torque_count_columns_do_not_bind_percentage_axes(self):
        params = self.surface_channels()
        self.assertEqual(
            params["Requested Torque Conversion by QH0"],
            (None, "stock_rpm"),
        )


class ProjectedDefinitionChannelTest(unittest.TestCase):
    """A relocated target streams zero for a field it cannot bind."""

    @classmethod
    def setUpClass(cls):
        cls.overrides = tracked_overrides()
        cls.profiles = rom_address_profiles.load_registry()
        cls.published = definition_projections.published_channel_fields()
        cls.pack = load_resolved_pack()

    def test_a_channel_from_an_unavailable_field_loses_its_operands(self):
        expected_telemetry_operands = {
            operand
            for operand, entry in self.overrides["channel"].items()
            if entry["key"] in self.published
        }
        for rom in ("JK00C", "JK78C", "1ND0A"):
            with self.subTest(rom=rom):
                self.assertEqual(
                    definition_projections.unpublished_operands(rom, self.overrides),
                    expected_telemetry_operands,
                )
        unavailable_fields = ("normalized_load_raw", "alpha_n_flow_raw", "request_flow_raw")
        profile = self.profiles["1ND0A"]
        enabled = replace(
            profile,
            capabilities=replace(profile.capabilities, can_telemetry=True),
        )
        with patch.object(rom_address_profiles, "profile_for_rom", return_value=enabled):
            self.assertEqual(
                definition_projections.unpublished_operands("1ND0A", self.overrides),
                set(),
            )
        unavailable = replace(
            enabled,
            telemetry_sources=tuple(
                (name, address)
                for name, address in profile.telemetry_sources
                if name not in unavailable_fields
            ),
            telemetry_unavailable=(*profile.telemetry_unavailable, *unavailable_fields),
        )
        with patch.object(rom_address_profiles, "profile_for_rom", return_value=unavailable):
            self.assertEqual(
                definition_projections.unpublished_operands("1ND0A", self.overrides),
                {"ffff102c", "ffff15c4", "ffff1170", "ffff1980"},
            )

    def test_a_stock_bus_channel_stays_published(self):
        self.assertNotIn("stock_rpm", self.published)
        for rom in self.profiles:
            with self.subTest(rom=rom):
                unpublished = definition_projections.unpublished_operands(rom, self.overrides)
                self.assertNotIn("ffff11ae", unpublished)
                self.assertNotIn("ffff1702", unpublished)

    def test_1ek7a_and_1me3b_offer_the_same_channel_operands(self):
        self.assertEqual(
            definition_projections.unpublished_operands("1EK7A", self.overrides),
            definition_projections.unpublished_operands("1ME3B", self.overrides),
        )

    def test_1ek7a_mixture_overlay_keeps_stock_bus_engine_speed_while_telemetry_is_planned(self):
        mixture = next(
            table
            for table in self.pack["1EK7A"]["tables"]
            if table["name"] == "Target Mixture - Main"
        )
        self.assertIsNone(mixture["x_axis"]["logparam"])
        self.assertIsNone(mixture["x_axis"]["channel_key"])
        self.assertIsNone(mixture["y_axis"]["logparam"])
        self.assertEqual(mixture["y_axis"]["channel_key"], "stock_rpm")

    def test_no_projected_axis_names_an_unpublished_channel(self):
        checked = 0
        for rom, profile in sorted(self.profiles.items()):
            if profile.capabilities.can_telemetry:
                unavailable = set(profile.telemetry_unavailable)
                missing = {
                    channel_key
                    for channel_key, field in self.published.items()
                    if field in unavailable
                }
            else:
                missing = set(self.published)
            bound = {
                ax["channel_key"]
                for table in self.pack[rom]["tables"]
                for axis_key in ("x_axis", "y_axis")
                for ax in (table.get(axis_key),)
                if ax and ax.get("channel_key")
            }
            with self.subTest(rom=rom):
                self.assertFalse(bound & missing)
            checked += 1
        self.assertEqual(checked, 8)


if __name__ == "__main__":
    unittest.main()
