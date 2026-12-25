import copy
import textwrap
import tomllib
import unittest
from types import SimpleNamespace
from typing import Any, cast

import pytest
from kb.adapters import architecture, definitions, native, overrides, signals, telemetry
from kb.model import Builder, Ref, SymbolKey
from kb.repo import KbError

from kb import adapters, checks, names, repo, vocab
from kb import compile as kb_compile


def model():
    return kb_compile.cached(repo.ROOT)


def _readers(meaning, layout):
    """{accessor address: evidence} of the reader links of a meaning on a layout."""
    return {
        link.to.symbols[layout].address: link.evidence
        for link in meaning.links
        if link.type == "reader" and layout in link.to.symbols and layout in link.stated
    }


class NativeAdapterTest(unittest.TestCase):
    """The native facts that the entity files own from stage 3, and the
    adapter that states them from the registries."""

    def test_a_native_id_joins_its_targets_and_names_the_meaning(self):
        meaning = model().meaning_of(SymbolKey("jk78c", "tbl", 0x00009FBA))
        self.assertEqual(
            (meaning.key, meaning.tier, meaning.home),
            ("fuel_compensation_alternate/tbl", "file", "jk78c"),
        )
        expected = {
            "jk78c": 0x9FBA,
            "1nd": 0xA2C0,
            "1me3b": 0xA1F4,
            "1ek7a": 0xA2AC,
            "1pn5a": 0xA2AC,
            "1bu4a": 0xA1C0,
            "1ww3b": 0xA200,
            "1my2a": 0xA378,
            "1mh2a": 0xA240,
            "1nk6a": 0xA214,
            "jk71b": 0x9E8A,
            "jk75c": 0x9E96,
        }
        actual = {layout: symbol.address for layout, symbol in meaning.symbols.items()}
        self.assertEqual({k: actual.get(k) for k in expected}, expected)
        self.assertIn(
            "fuel_compensation_main_alternate", {name for name, _, _ in meaning.other_names}
        )
        self.assertEqual(
            (meaning.props["cols"], meaning.props["rows"], meaning.props["storage"]),
            (16, 16, "uint8"),
        )
        self.assertEqual(meaning.props["editor"]["order"], 21)

    def test_a_layout_that_differs_keeps_its_keys_as_overrides(self):
        meaning = model().meaning_of(SymbolKey("jk78c", "axis", 0x000160CA))
        self.assertEqual(
            (meaning.key, meaning.props["quantity"]),
            ("vvel_duration_hot_intake_idle_axis_x/axis", "rpm"),
        )
        self.assertNotIn("unit", meaning.props)
        own = meaning.symbols["1nd"].props
        self.assertEqual(
            (own["quantity"], own["editor"]["name"]), ("temp", "Coolant Temperature [degC]")
        )
        self.assertNotIn("scale", own)
        self.assertNotIn("unit", own)
        self.assertTrue(all("x-50 degC" in note for note in own["note"]))
        self.assertNotIn("quantity", meaning.symbols["jk78c"].props)

    def test_a_pointer_binding_gives_evidence_and_a_reader_link(self):
        m = model()
        axis = m.meaning_of(SymbolKey("jk78c", "axis", 0x000160CA))
        displaced = {
            "kind": "indirect",
            "supports": "identity",
            "at": "jk78c:00056678",
            "mode": "base",
            "value": 0xD0,
        }
        self.assertEqual(axis.symbols["jk78c"].evidence, [displaced])
        self.assertIn(displaced, _readers(axis, "jk78c")[0x000564A4])
        table = m.meaning_of(SymbolKey("jk78c", "tbl", 0x00009FBA))
        self.assertEqual(
            [item["at"] for item in table.symbols["jk78c"].evidence],
            ["jk78c:0002febc", "jk78c:00040f70"],
        )
        self.assertEqual(sorted(_readers(table, "jk78c")), [0x0002F596, 0x00040958])
        axes = {link.slot: link.to.key for link in table.links if link.type == "axis"}
        self.assertEqual(sorted(axes), ["x", "y"])

    def test_an_accessor_takes_evidence_at_its_first_census_call_of_a_bound_entry(self):
        accessor = model().symbols[SymbolKey("jk78c", "fn", 0x00040958)]
        self.assertFalse(accessor.implicit)
        self.assertEqual(
            accessor.evidence[0], {"kind": "l0", "supports": "identity", "at": "jk78c:00040e00"}
        )

    def test_an_axis_link_takes_evidence_at_the_first_census_call_that_passes_both(self):
        table = model().meaning_of(SymbolKey("jk78c", "tbl", 0x00009FBA))
        expected = {"1ek7a:00034a46", "1me3b:00033cec", "1nd:00030f7c", "jk78c:0002fd32"}
        for link in table.links:
            if link.type == "axis":
                with self.subTest(slot=link.slot):
                    actual = {item["at"] for item in link.evidence}
                    self.assertTrue(
                        expected <= actual, f"missing anchor sites: {expected - actual}"
                    )

    def test_values_sha256_must_equal_the_digest_of_the_image_block(self):
        catalog = repo.images()
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {})
        entry = {
            "id": "probe_surface",
            "address": 0xA000,
            "width": 2,
            "height": 1,
            "storagetype": "uint8",
            "values_sha256": "0" * 64,
        }
        native.declare_tables(
            b,
            {
                "schema_version": 3,
                "target": {"1ME3B": {"stock_sha256": catalog["1ME3B"].sha256, "table": [entry]}},
            },
            "probe.toml",
            catalog,
        )
        self.assertEqual(
            [(issue.check, issue.subject) for issue in b.issues],
            [("audit", "target.1ME3B.probe_surface")],
        )

    def test_text_that_the_images_of_a_layout_state_differently_names_its_image(self):
        meaning = model().meaning_of(SymbolKey("1nd", "tbl", 0x0000E6C8))
        self.assertEqual((meaning.key, meaning.home), ("vvel_duration_mode_14/tbl", "1nd"))
        self.assertTrue(meaning.props["summary"].startswith("Mode 14 duration surface"))
        notes = meaning.symbols["1nd"].props["note"]
        self.assertEqual(sorted({note.split(": ", 1)[0] for note in notes}), ["1ND0A", "1ND3B"])

    def test_a_target_whose_semantics_differ_keeps_its_summary_as_an_override(self):
        meaning = model().meaning_of(SymbolKey("1nd", "tbl", 0x0001B8DE))
        own = meaning.symbols["1nd"].props
        self.assertTrue(own["summary"].startswith("Second copy of monitor floor A"))
        self.assertNotEqual(own["summary"], meaning.props["summary"])
        self.assertNotIn(own["summary"], own.get("note", ()))
        self.assertNotIn("summary", meaning.symbols[meaning.home].props)

    def test_the_images_of_one_layout_state_one_semantics_text(self):
        catalog = repo.images()
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {})
        entry = {
            "id": "probe_surface",
            "address": 0xA000,
            "width": 2,
            "height": 1,
            "storagetype": "uint8",
            "semantics": "One text.",
        }
        native.declare_tables(
            b,
            {
                "schema_version": 3,
                "target": {
                    "1ND0A": {"stock_sha256": catalog["1ND0A"].sha256, "table": [entry]},
                    "1ND3B": {
                        "stock_sha256": catalog["1ND3B"].sha256,
                        "table": [{**entry, "semantics": "Another text."}],
                    },
                },
            },
            "probe.toml",
            catalog,
        )
        self.assertEqual(
            [(issue.check, issue.subject) for issue in b.issues], [("schema", "probe_surface@1nd")]
        )

    def test_an_absent_entry_gives_l0_evidence_at_the_function_its_text_names(self):
        meaning = model().meaning_of(SymbolKey("1nd", "tbl", 0x0000E6C8))
        found = {
            layout: (status.state, [item["at"] for item in status.evidence])
            for layout, status in meaning.statuses.items()
            if layout in {"jk78c", "1me3b"}
        }
        self.assertEqual(
            found,
            {"jk78c": ("absent", ["jk78c:000564a4"]), "1me3b": ("absent", ["1me3b:00062fac"])},
        )

    def test_the_fuel_cut_state_names_its_bits_on_each_layout(self):
        meaning = model().meaning_of(SymbolKey("jk78c", "ram", 0xFFFF23F5))

        def bits(value):
            return [(item["bit"], item["name"]) for item in value]

        self.assertEqual(
            (meaning.home, bits(meaning.props["bit"])), ("1me3b", [(2, "armed"), (3, "active")])
        )
        self.assertNotIn("bit", meaning.symbols["1me3b"].props)
        self.assertEqual(bits(meaning.symbols["jk78c"].props["bit"]), [(3, "armed"), (4, "active")])
        self.assertEqual(bits(meaning.symbols["1nd"].props["bit"]), [(4, "armed"), (5, "active")])

    def test_fuel_cut_keys_join_their_targets_and_bindings_read_the_function(self):
        m = model()
        axis = m.meaning_of(SymbolKey("jk78c", "axis", 0x00016A64))
        expected = {
            "jk78c": 0x16A64,
            "1nd": 0x17072,
            "1me3b": 0x17106,
            "1ek7a": 0x17B3E,
            "1pn5a": 0x17B3E,
            "1bu4a": 0x1749A,
            "1ww3b": 0x170FA,
            "1my2a": 0x17BDA,
            "1mh2a": 0x171B2,
            "1nk6a": 0x1710E,
            "jk71b": 0x16C88,
            "jk75c": 0x16CDC,
        }
        actual = {layout: symbol.address for layout, symbol in axis.symbols.items()}
        self.assertEqual({k: actual.get(k) for k in expected}, expected)
        function = m.meaning_of(SymbolKey("jk78c", "fn", 0x0006AEB8))
        call = function.symbols["jk78c"].evidence[-1]
        self.assertEqual((call["kind"], call["at"], call["value"]), ("l0", "jk78c:0006a9e8", 3))
        base = m.meaning_of(SymbolKey("jk78c", "ram", 0xFFFF1084))
        self.assertEqual(list(_readers(base, "jk78c")), [0x0006AEB8])
        self.assertEqual(
            base.symbols["jk78c"].evidence,
            [{"kind": "l0", "supports": "identity", "at": "jk78c:0006b044"}],
        )

    def test_the_fuel_cut_curves_take_the_axis_as_their_x_axis(self):
        m = model()
        curves = m.meaning_of(SymbolKey("jk78c", "tbl", _fuel_cut()["JK78C"]["curves_address"]))
        axis = m.meaning_of(SymbolKey("jk78c", "axis", 0x16A64))
        links = [link for link in curves.links if link.type == "axis"]
        self.assertEqual([(link.slot, link.to.key) for link in links], [("x", axis.key)])
        expected = {"1ek7a:0007c8ac", "1me3b:0007b1bc", "1nd:00076aee", "jk78c:0006aeea"}
        actual = {item["at"] for item in links[0].evidence}
        self.assertTrue(expected <= actual, f"missing anchor sites: {expected - actual}")

    def test_the_scheduler_word_gives_the_coordinator_rom_bytes_evidence(self):
        coordinator = model().symbols[SymbolKey("jk78c", "fn", 0x0006A9B0)]
        self.assertIn(
            {
                "kind": "rom-bytes",
                "supports": "identity",
                "at": "jk78c:00021ac8",
                "value": "0006a9b0",
            },
            coordinator.evidence,
        )

    def test_the_fuel_cut_values_give_the_geometry_of_their_symbols(self):
        m = model()
        target = _fuel_cut()["JK78C"]

        def geometry(kind, key):
            props = m.meaning_of(SymbolKey("jk78c", kind, target[key])).props
            return tuple(props.get(name) for name in ("points", "cols", "rows", "storage"))

        self.assertEqual(geometry("axis", "axis_address"), (8, None, None, "uint16"))
        self.assertEqual(geometry("tbl", "caps_address"), (None, 2, 1, "uint16"))
        self.assertEqual(geometry("tbl", "curves_address"), (None, 8, 2, "uint16"))
        self.assertEqual(geometry("tbl", "delay_calibration_address"), (None, 1, 1, "uint8"))

    def test_fuel_cut_values_that_differ_from_the_image_are_an_issue(self):
        targets = _fuel_cut()
        targets["1ME3B"]["curve_values"][0] += 1
        self.assertEqual(_fuel_cut_issues(targets), [("audit", "target.1ME3B.curve_values")])

    def test_each_fuel_cut_datum_takes_evidence_at_its_first_reference_in_the_function(self):
        m = model()

        def item(at):
            return {"kind": "l0", "supports": "identity", "at": at}

        # A correspondence row states its text as the note of the item.
        def stated(key):
            return [
                {name: value for name, value in found.items() if name != "note"}
                for found in m.symbols[key].evidence
            ]

        self.assertIn(item("jk78c:0006aedc"), stated(SymbolKey("jk78c", "ram", 0xFFFF10E5)))
        self.assertIn(item("1nd:00076b1e"), stated(SymbolKey("1nd", "ram", 0xFFFE94BA)))

    def test_a_call_site_off_its_instruction_ordinal_is_an_issue(self):
        targets = _fuel_cut()
        targets["JK78C"]["predicate_call_site"] += 2
        self.assertEqual(
            _fuel_cut_issues(targets), [("schema", "target.JK78C.predicate_call_site")]
        )

    def test_the_targets_of_one_layout_state_one_evidence_text(self):
        targets = _fuel_cut()
        targets["1ND3B"]["evidence"] = "Another text."
        self.assertEqual(_fuel_cut_issues(targets), [("schema", "target.1ND3B.evidence")])

    def test_the_registries_are_their_canonical_rendering(self):
        for path, render in (
            (native.TABLES, native.render_tables),
            (native.FUEL_CUT, native.render_fuel_cut),
        ):
            with self.subTest(path=path):
                text = (repo.ROOT / path).read_text(encoding="utf-8")
                self.assertEqual(render(tomllib.loads(text)), text)

    def test_the_registries_are_projections_of_the_files(self):
        m = model()
        files = {
            native.TABLES: native.render_tables(native.tables_document(m)),
            native.FUEL_CUT: native.render_fuel_cut(native.fuel_cut_document(m)),
        }
        for path, text in files.items():
            with self.subTest(path=path):
                self.assertEqual((repo.ROOT / path).read_text(encoding="utf-8"), text)
        self.assertNotIn(native, adapters.ADAPTERS)
        self.assertTrue(
            all(
                source.startswith("kb/")
                for source in m.symbols[SymbolKey("1nd", "tbl", 0x0000E6C8)].sources
            )
        )

    def test_an_entry_that_some_images_of_a_layout_carry_gives_the_symbol_images(self):
        catalog = repo.images()
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {})
        entry = {
            "id": "probe_surface",
            "address": 0xA000,
            "width": 2,
            "height": 1,
            "storagetype": "uint8",
        }
        native.declare_tables(
            b,
            {
                "schema_version": 3,
                "target": {
                    "1ND0A": {"stock_sha256": catalog["1ND0A"].sha256, "table": [entry]},
                    "1ND3B": {"stock_sha256": "0" * 64},
                },
            },
            "probe.toml",
            catalog,
        )
        meaning = b.finish().meaning_of(SymbolKey("1nd", "tbl", 0xA000))
        assert meaning is not None
        self.assertEqual(meaning.symbols["1nd"].props["images"], ["1ND0A"])
        self.assertEqual(
            [(issue.check, issue.subject) for issue in b.issues], [("audit", "target.1ND3B")]
        )


def _fuel_cut():
    return tomllib.loads((repo.ROOT / native.FUEL_CUT).read_text(encoding="utf-8"))["target"]


def _fuel_cut_issues(targets):
    """(check, subject) of the issues of a fuel-cut document of these targets."""
    b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {})
    native.declare_fuel_cut(
        b, repo.ROOT, {"schema_version": 1, "target": targets}, "probe.toml", repo.images()
    )
    return [(issue.check, issue.subject) for issue in b.issues]


def _sources(meaning):
    """{offset: (kind, address)} of the source links of a DID meaning on `7mfk`."""
    return {
        link.offset: (link.to.kind, link.to.symbols["7mfk"].address)
        for link in meaning.links
        if link.type == "source"
    }


class DidTableTest(unittest.TestCase):
    def test_a_did_is_its_table_slot_and_returns_its_source(self):
        meaning = model().meaning_of(SymbolKey("7mfk", "did", 0x000228A0))
        self.assertEqual(
            (meaning.props["number"], meaning.props["width"], meaning.props["level"]),
            (0x1201, 2, "code"),
        )
        self.assertEqual(
            meaning.symbols["7mfk"].evidence,
            [
                {
                    "kind": "did-table",
                    "supports": "identity",
                    "at": "7mfk:000228a0",
                    "value": "ffff11f4",
                }
            ],
        )
        self.assertEqual(_sources(meaning), {None: ("ram", 0xFFFF11F4)})

    def test_an_assembled_response_orders_its_bytes_by_offset(self):
        meaning = model().meaning_of(SymbolKey("7mfk", "did", 0x00022A48))
        self.assertEqual(meaning.props["number"], 0x130D)
        self.assertEqual(_sources(meaning), {0: ("ram", 0xFFFF2A83), 1: ("ram", 0xFFFF2A81)})

    def test_a_rom_source_is_a_table_inside_the_calibration_region(self):
        m = model()
        self.assertEqual(
            _sources(m.meaning_of(SymbolKey("7mfk", "did", 0x000227C8))),
            {None: ("tbl", 0x00008AD1)},
        )
        self.assertEqual(
            _sources(m.meaning_of(SymbolKey("7mfk", "did", 0x00022BB4))),
            {None: ("const", 0x00022BAE)},
        )

    def test_a_dynamic_did_has_no_source(self):
        meaning = model().meaning_of(SymbolKey("7mfk", "did", 0x000228C8))
        self.assertEqual((meaning.props["number"], _sources(meaning)), (0x120B, {}))
        self.assertIn("dedicated branch", meaning.props["note"][0])

    def test_every_image_of_the_layout_carries_the_table(self):
        m = model()
        self.assertEqual(
            [issue for issue in m.issues if issue.path.endswith("sid22_inventory.py")], []
        )
        numbers = [
            meaning.props["number"]
            for meaning in m.meanings
            if meaning.kind == "did"
            and "7mfk" in meaning.symbols
            and meaning.symbols["7mfk"].evidence
        ]
        self.assertGreater(len(numbers), 0)
        rolling = m.meaning_of(SymbolKey("7mfk", "did", 0x000228E0))
        self.assertEqual((rolling.props["number"], len(rolling.symbols)), (0x1211, 6))


def _probe(items):
    """A signal catalog of JK08A with the given signals."""
    return {
        "schema_version": 1,
        "rom": "JK08A",
        "telemetry_profile": "tuning",
        "full_rate_hz": 97.65625,
        "rotating_divisor": 5,
        "signal": items,
    }


def _signal(**keys):
    item = {
        "id": "probe",
        "domain": "engine",
        "label": "Probe",
        "priority": "core",
        "coverage": "fixed",
        "current_fields": [],
        "sources": [0xFFFF11F4],
        "widths": [2],
        "dids": [],
        "evidence": "exact-code",
        "note": "Probe.",
    }
    item.update(keys)
    return item


class SignalAdapterTest(unittest.TestCase):
    def test_a_signal_observes_the_meanings_of_its_sources(self):
        m = model()
        entity = m.entities[("signal", "engine_speed")]
        self.assertEqual(
            {key: entity.props[key] for key in ("title", "coverage", "basis")},
            {"title": "Engine speed", "coverage": "stock-can", "basis": "exact-code"},
        )
        self.assertEqual(entity.refs["observes"], [SymbolKey("7mfk", "ram", 0xFFFF11F4)])
        self.assertEqual(m.meaning_of(entity.refs["observes"][0]).props["width"], 16)
        margins = m.entities[("signal", "knock_margin")]
        allocations = [f"can_telemetry.knock_margin_min_ch{index}" for index in range(1, 7)]
        self.assertEqual(
            (margins.refs["observes"], margins.props["observes"]), (allocations, allocations)
        )
        self.assertNotIn(SymbolKey("7mfk", "ram", 0xFFFF5E10), m.symbols)

    def test_the_catalog_constants_are_keys_of_can_telemetry(self):
        props = model().entities[("feature", "can_telemetry")].props
        self.assertEqual(
            {key: props[key] for key in signals.FEATURE_KEYS},
            {"telemetry_profile": "v3", "full_rate_hz": 97.65625, "rotating_divisor": 8},
        )

    def test_the_catalog_is_the_projection_of_the_signal_files(self):
        m = model()
        text = (repo.ROOT / signals.SIGNALS).read_text(encoding="utf-8")
        self.assertEqual(signals.render_catalog(signals.catalog_document(m)), text)
        self.assertEqual(signals.render_catalog(tomllib.loads(text)), text)
        self.assertNotIn(signals, adapters.ADAPTERS)
        self.assertEqual(
            m.entities[("signal", "engine_speed")].sources, {"kb/signal/engine_speed.toml"}
        )

    def test_the_catalog_derives_the_fields_and_the_dids_of_each_signal(self):
        document = cast("dict[str, Any]", signals.catalog_document(model()))
        items = {item["id"]: item for item in document["signal"]}
        # The DIDs of each observed source in the order of the sources, and
        # the fields of each source in the order of the profile.
        self.assertEqual(
            (items["ignition_control_state"]["sources"], items["ignition_control_state"]["dids"]),
            ([0xFFFF2023, 0xFFFF564C], [0x1162, 0x112D]),
        )
        self.assertEqual(
            items["temperatures"]["current_fields"], ["iat_raw", "oil_temperature_did_source_raw"]
        )
        self.assertEqual(
            (
                items["knock_margin"]["current_fields"],
                items["knock_margin"]["sources"],
                items["knock_margin"]["widths"],
            ),
            (
                [f"knock_margin_min_ch{index}_raw" for index in (1, 2, 4, 6)],
                list(range(0xFFFF5E10, 0xFFFF5E1C, 2)),
                [2] * 6,
            ),
        )
        ranks = vocab.ENTITY_VOCABULARY["signal"]["priority"]
        order = [
            (item["domain"], ranks.index(item["priority"]), item["id"])
            for item in document["signal"]
        ]
        self.assertEqual(order, sorted(order))

    def test_a_source_without_a_catalog_form_refuses_the_projection(self):
        m = model()
        for item in (
            SymbolKey("jk00c", "ram", 0xFFFF11F4),
            SymbolKey("7mfk", "ram", 0xFFFF0001),
            "can_telemetry.probe",
        ):
            with self.subTest(source=item):
                entity = cast("Any", SimpleNamespace(key="probe/signal", refs={"observes": [item]}))
                with self.assertRaises(KbError) as error:
                    signals.observed(m, entity, {})
                self.assertEqual(error.exception.code, 3)

    def test_stored_dids_that_differ_from_the_derived_ones_go_to_the_audit(self):
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {})
        signals.declare_signals(
            b,
            _probe([_signal(dids=[0x1101]), _signal(id="exact", dids=[0x1106, 0x1101])]),
            "probe.toml",
        )
        b.stash["did_sources"] = {SymbolKey("7mfk", "ram", 0xFFFF11F4): {0x1101, 0x1106}}
        signals.relate(b, repo.ROOT)
        self.assertEqual(
            [(issue.check, issue.subject, issue.message) for issue in b.issues],
            [
                (
                    "audit",
                    "signal.probe",
                    "dids 1101 differ from the DIDs that return an observed meaning: 1101, 1106",
                )
            ],
        )

    def test_the_fields_of_a_signal_serve_it(self):
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {})
        signals.declare(b, repo.ROOT)
        self.assertEqual(b.stash["signal_fields"]["knock_count_latched"], "knock_event_latches")

    def test_current_fields_that_differ_from_the_fields_of_a_signal_go_to_the_audit(self):
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {})
        signals.declare_signals(
            b,
            _probe(
                [
                    _signal(current_fields=["probe_raw"]),
                    _signal(id="exact", current_fields=["exact_raw"]),
                ]
            ),
            "probe.toml",
        )
        for name in ("probe_raw", "exact_raw"):
            b.entity("field", name, "p.toml", refs={"signal": [Ref("exact/signal", "p.toml")]})
        signals.relate(b, repo.ROOT)
        self.assertEqual(
            [(issue.check, issue.subject, issue.message) for issue in b.issues],
            [
                (
                    "audit",
                    "signal.probe",
                    "current_fields ['probe_raw'] differ from the fields whose signal it is: []",
                ),
                (
                    "audit",
                    "signal.exact",
                    (
                        "current_fields ['exact_raw'] differ from the fields "
                        "whose signal it is: ['exact_raw', 'probe_raw']"
                    ),
                ),
            ],
        )

    def test_a_width_that_another_registry_states_differently_disagrees(self):
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {})
        signals.declare_signals(
            b, _probe([_signal(), _signal(id="other", widths=[1])]), "probe.toml"
        )
        signals.relate(b, repo.ROOT)
        b.finish()
        self.assertEqual(
            [(issue.check, issue.subject) for issue in b.issues], [("audit", "7mfk-ffff11f4/ram")]
        )

    def test_signal_keys_outside_their_vocabularies_fail_the_schema(self):
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {})
        signals.declare_signals(
            b, _probe([_signal(priority="urgent"), _signal(id="short", widths=[])]), "probe.toml"
        )
        signals.relate(b, repo.ROOT)
        m = b.finish()
        m.config = repo.config()
        self.assertEqual(
            [(issue.subject, issue.message) for issue in checks.schema(m)],
            [
                ("signal.short", "sources and widths differ in length"),
                ("probe/signal", "priority 'urgent'"),
            ],
        )


def _telemetry(fields):
    """A telemetry v3 profile of JK08A with the given stream fields."""
    return {
        "schema_version": 3,
        "rom": "JK08A",
        "mailbox": 26,
        "frame": [{"frame": 0, "name": "core_fast_0", "rate_div": 1, "phase": 0}],
        "field": fields,
    }


def _field(**keys):
    item = {
        "name": "probe_raw",
        "frame": 0,
        "offset": 1,
        "width": 2,
        "source": 0xFFFF11F4,
        "kind": "ecu_ram",
        "signed": False,
        "scale": "raw / 4 V",
    }
    item.update(keys)
    return item


def _declare_telemetry(document, owners):
    """The builder after the declaration of the telemetry profile `document`,
    with `owners` as the fields that signals list."""
    b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {}, repo.config())
    b.stash["signal_fields"] = owners
    b.stash["feature_ram"] = [(0xFFFF5E00, 0xFFFF5F00, "can_telemetry")]
    regions = {
        "telemetry_state": [(0xFFFF5E00, 0xFFFF5E20, "can_telemetry")],
        "rom_configuration": [(0x000D4E00, 0x000D4E10, "can_telemetry")],
        "runtime_state": [(0xFFFF5D00, 0xFFFF5D3C, "map_switching")],
    }
    telemetry.declare_profile(b, document, regions, "probe.toml")
    return b


class TelemetryAdapterTest(unittest.TestCase):
    def test_a_scale_splits_into_arithmetic_unit_level_and_prose(self):
        units = frozenset(repo.config()["vocab"]["unit"])
        cases = {
            "raw / 200 V": {"scale": "x/200", "unit": "V"},
            "110 - raw degBTDC": {"scale": "110-x", "unit": "degBTDC"},
            "candidate raw * 0.1 Nm signed request": {
                "scale": "x*0.1",
                "unit": "Nm",
                "scale_level": "candidate",
                "summary": "signed request",
            },
            "raw degBTDC": {"scale": "x", "unit": "degBTDC"},
            "raw / 16384 ratio": {"scale": "x/16384", "unit": "ratio"},
            "enumeration: 0 IDLE, 1 ACTIVE, 2 COOLDOWN": {
                "value": [
                    {"value": 0, "name": "idle"},
                    {"value": 1, "name": "active"},
                    {"value": 2, "name": "cooldown"},
                ]
            },
            "bits: 0 CYLINDER_1, 5 CYLINDER_6": {
                "bit": [{"bit": 0, "name": "cylinder_1"}, {"bit": 5, "name": "cylinder_6"}]
            },
            "raw * 2 - 590 deg after intake TDC; raw * 2 degCA after the tooth": None,
            "candidate raw * 0.002 A/F ADJ factor": None,
            "raw software coordinate": None,
            "bits: 6 high_detonation": None,
            "raw * raw V": None,
            "Q14 factor": None,
        }
        for text, keys in cases.items():
            with self.subTest(scale=text):
                self.assertEqual(telemetry.parse_scale(text, units), keys)

    def test_an_ecu_ram_field_carries_its_source_meaning_and_serves_its_signal(self):
        m = model()
        field = m.entities[("field", "maf_b1_raw")]
        self.assertEqual(
            (field.refs["source"], field.refs["signal"]),
            ([SymbolKey("7mfk", "ram", 0xFFFF101C)], [("signal", "airflow_banks")]),
        )
        self.assertEqual(
            {key: field.props[key] for key in ("origin", "width", "frame", "offset")},
            {"origin": "ecu_ram", "width": 2, "frame": 6, "offset": 0},
        )
        self.assertNotIn("scale", field.props)
        meaning = m.meaning_of(SymbolKey("7mfk", "ram", 0xFFFF101C))
        self.assertEqual(
            (meaning.key, meaning.props["scale"], meaning.props["unit"]),
            ("maf_b1/ram", "x/200", "V"),
        )
        stft = m.entities[("field", "stft_b1_raw")].props
        self.assertEqual((stft["frame"], stft["offset"]), (6, 4))

    def test_the_unit_of_a_telemetry_scale_wins_over_the_ledger_units(self):
        m = model()
        # The ledger states `signed Q8 state` for the knock timing state and
        # `bitfield` for the fuel inhibit mask, whose file states no unit.
        cases = {
            0xFFFF1075: ("x*100/255", "percent"),
            0xFFFF121A: ("x/256", "deg"),
            0xFFFF22E0: (None, "bitfield"),
        }
        for address, keys in cases.items():
            with self.subTest(address=f"{address:08x}"):
                props = m.meaning_of(SymbolKey("7mfk", "ram", address)).props
                self.assertEqual((props.get("scale"), props["unit"]), keys)

    def test_a_scale_that_the_parser_cannot_split_fails_the_fields_check(self):
        b = _declare_telemetry(
            _telemetry([_field(name="loose_raw", scale="Q14 factor")]), {"loose_raw": "probe"}
        )
        self.assertEqual(
            [(issue.check, issue.subject, issue.message) for issue in b.issues],
            [("fields", "field.loose_raw", "scale 'Q14 factor' gives the source meaning no keys")],
        )
        self.assertNotIn("scale", b.entities[("field", "loose_raw")].props)

    def test_a_host_count_view_declares_no_semantic_scale(self):
        b = _declare_telemetry(
            _telemetry([_field(name="count_raw", scale="raw count")]), {"count_raw": "probe"}
        )
        self.assertEqual(b.issues, [])
        source = b.entities[("field", "count_raw")].refs["source"][0]
        meaning = b.finish().meaning_of(source)
        self.assertFalse({"unit", "scale", "to_raw", "scale_level"} & meaning.props.keys())
        self.assertEqual(b.entities[("field", "count_raw")].props["scale"], "raw count")

    def test_a_field_carries_its_presentation_and_another_key_fails_the_schema(self):
        presentation = {"label": "Probe", "digits": 2, "group": "Probe"}
        b = _declare_telemetry(
            _telemetry(
                [
                    _field(name="shown_raw", dashboard=presentation),
                    _field(name="plain_raw", offset=3),
                    _field(name="loose_raw", offset=5, display={"label": "Loose"}),
                ]
            ),
            {"shown_raw": "probe", "plain_raw": "probe"},
        )
        self.assertEqual(
            [(issue.check, issue.subject, issue.message) for issue in b.issues],
            [("schema", "field.loose_raw", "missing []; unknown ['display']")],
        )
        self.assertEqual(b.entities[("field", "shown_raw")].props["dashboard"], presentation)
        self.assertNotIn("dashboard", b.entities[("field", "plain_raw")].props)

    def test_the_fields_of_the_model_pass_the_fields_and_widths_checks(self):
        m = model()
        self.assertEqual((checks.fields(m), checks.widths(m)), ([], []))

    def test_another_field_names_an_allocation_of_the_feature_that_owns_its_source(self):
        m = model()
        cases = {
            "seq8": ("can_telemetry", "seq8", "ffff5e09", 1),
            "protocol_version": ("can_telemetry", "protocol_version", "000d4e02", 1),
            "knock_margin_min_ch1_raw": ("can_telemetry", "knock_margin_min_ch1", "ffff5e10", 2),
            "active_map_index": ("map_switching", "active_map_index", "ffff5d00", 1),
            "rolling_launch_phase": ("rolling_launch", "rolling_launch_phase", "ffff5d40", 1),
        }
        for name, (feature, allocation, address, width) in cases.items():
            with self.subTest(field=name):
                field = m.entities[("field", name)]
                self.assertEqual(field.props["source"], f"{feature}.{allocation}")
                self.assertNotIn("source", field.refs)
                self.assertEqual(
                    m.targets[(feature, "7mfk")].props["allocations"][allocation],
                    {"address": address, "width": width},
                )
        self.assertEqual(
            m.entities[("field", "rolling_launch_phase")].props["scale"],
            "enumeration: 0 IDLE, 1 ACTIVE, 2 COOLDOWN",
        )

    def test_the_wire_constants_are_keys_of_the_feature_and_the_addresses_of_its_target(self):
        m = model()
        document = tomllib.loads((repo.ROOT / telemetry.PROFILE).read_text(encoding="utf-8"))
        feature = m.entities[("feature", "can_telemetry")].props
        self.assertEqual(
            {name: feature[name] for name in telemetry.WIRE_KEYS},
            {name: document[name] for name in telemetry.WIRE_KEYS},
        )
        self.assertEqual(feature["frames"], document["frame"])
        target = m.targets[("can_telemetry", "7mfk")].props
        self.assertEqual(
            {name: int(target[name], 16) for name in telemetry.ADDRESS_KEYS},
            {name: document[name] for name in telemetry.ADDRESS_KEYS},
        )
        self.assertEqual(target["mailbox_index"], document["mailbox"])
        fields = [item["name"] for item in document["field"]]
        self.assertEqual(
            sorted(slug for kind, slug in m.entities if kind == "field"), sorted(fields)
        )

    def test_a_source_outside_its_region_and_an_unlisted_ecu_ram_field_fail_the_fields(self):
        b = _declare_telemetry(
            _telemetry(
                [
                    _field(name="listed_raw"),
                    _field(name="unlisted_raw", offset=3),
                    _field(name="rom_raw", source=0x00001000),
                    _field(name="feature_raw", source=0xFFFF5E40),
                    _field(name="state", kind="telemetry_state", source=0xFFFF5E30),
                    _field(name="mode", kind="runtime_state", source=0xFFFF5D3B),
                    _field(name="map", kind="runtime_state", source=0xFFFF5D00, width=1),
                    _field(name="other", kind="host_state"),
                    {"name": "short", "width": 1},
                ]
            ),
            {
                "listed_raw": "probe",
                "rom_raw": "probe",
                "feature_raw": "probe",
                "absent_raw": "probe",
            },
        )
        self.assertEqual(
            sorted((issue.check, issue.subject) for issue in b.issues),
            [
                ("fields", "field.feature_raw"),
                ("fields", "field.mode"),
                ("fields", "field.rom_raw"),
                ("fields", "field.state"),
                ("fields", "field.unlisted_raw"),
                ("references", "signal.probe"),
                ("schema", "field.other"),
                ("schema", "field.short"),
            ],
        )
        self.assertEqual(
            b.targets[("map_switching", "7mfk")].props["allocations"],
            {"map": {"address": "ffff5d00", "width": 1}},
        )
        self.assertEqual(
            sorted(slug for kind, slug in b.entities if kind == "field"),
            ["listed_raw", "map", "unlisted_raw"],
        )

    def test_the_profile_is_its_canonical_rendering(self):
        text = (repo.ROOT / telemetry.PROFILE).read_text(encoding="utf-8")
        self.assertEqual(telemetry.render_profile(tomllib.loads(text)), text)

    def test_the_profile_is_the_projection_of_the_files(self):
        m = model()
        self.assertEqual(
            telemetry.render_profile(telemetry.profile_document(m)),
            (repo.ROOT / telemetry.PROFILE).read_text(encoding="utf-8"),
        )
        self.assertNotIn(telemetry, adapters.ADAPTERS)
        self.assertEqual(m.entities[("field", "maf_b1_raw")].sources, {"kb/field/maf_b1_raw.toml"})
        self.assertEqual(
            sorted(m.entities[("feature", "can_telemetry")].refs["requires"]),
            sorted(key for key in m.entities if key[0] == "field"),
        )

    def test_a_scale_renders_from_the_keys_of_its_meaning(self):
        cases = [
            ({"scale": "x/200", "unit": "V"}, "raw / 200 V"),
            ({"scale": "110-x", "unit": "degBTDC"}, "110 - raw degBTDC"),
            (
                {"scale": "x*0.1", "unit": "Nm", "scale_level": "candidate"},
                "candidate raw * 0.1 Nm",
            ),
            ({"scale": "x", "unit": "degBTDC"}, "raw degBTDC"),
            (
                {"value": [{"value": 0, "name": "idle"}, {"value": 1, "name": "active"}]},
                "enumeration: 0 IDLE, 1 ACTIVE",
            ),
            ({"bit": [{"bit": 6, "name": "high_detonation"}]}, "bits: 6 HIGH_DETONATION"),
            ({"scale": "x*(1/4)", "unit": "V"}, None),
            ({"unit": "V"}, None),
        ]
        units = frozenset(repo.config()["vocab"]["unit"])
        for props, text in cases:
            with self.subTest(props=props):
                self.assertEqual(telemetry.scale_text(props), text)
                if text is not None:
                    self.assertEqual(telemetry.parse_scale(text, units), props)
        # The named bits render by number with their names alone.
        bits = {
            "bit": [
                {"bit": 5, "name": "cylinder_6", "level": "candidate"},
                {"bit": 0, "name": "cylinder_1", "summary": "Channel 0"},
            ]
        }
        self.assertEqual(telemetry.scale_text(bits), "bits: 0 CYLINDER_1, 5 CYLINDER_6")

    def test_an_unscaled_ecu_source_has_only_a_host_count_view(self):
        key = SymbolKey("7mfk", "ram", 0xFFFF18CC)
        entity = SimpleNamespace(props={"origin": "ecu_ram"}, refs={"source": (key,)})
        for props, expected in (
            ({}, "raw count"),
            ({"unit": "Nm"}, None),
            ({"scale": "x"}, None),
            ({"scale": "x*(1/4)", "unit": "V"}, None),
        ):
            with self.subTest(props=props):
                held = dict(props)
                meaning = SimpleNamespace(props=props)
                source_model = cast("Any", SimpleNamespace(meaning_of=lambda source, m=meaning: m))
                self.assertEqual(
                    telemetry._source(source_model, cast("Any", entity), {}),
                    {"source": key.address, "scale": expected},
                )
                self.assertEqual(props, held)
                self.assertNotIn("scale_level", props)

    def test_an_explicit_count_view_keeps_the_native_unit_without_a_conversion(self):
        key = SymbolKey("7mfk", "ram", 0xFFFF23C2)
        entity = SimpleNamespace(
            props={"origin": "ecu_ram", "scale": "raw count"}, refs={"source": (key,)}
        )
        native_props = {"unit": "Q8 state"}
        source_model = cast(
            "Any", SimpleNamespace(meaning_of=lambda source: SimpleNamespace(props=native_props))
        )
        self.assertEqual(
            telemetry._source(source_model, cast("Any", entity), {}),
            {"source": key.address, "scale": "raw count"},
        )
        self.assertEqual(native_props, {"unit": "Q8 state"})

    def test_the_projection_changes_only_the_scales_of_ecu_ram_fields(self):
        text = (repo.ROOT / telemetry.PROFILE).read_text(encoding="utf-8")
        document = tomllib.loads(text)
        self.assertEqual(telemetry.scale_changes(text, document), [])
        scaled = copy.deepcopy(document)
        item = next(item for item in scaled["field"] if item["kind"] == "ecu_ram")
        old, item["scale"] = item["scale"], "raw / 2 V"
        self.assertEqual(telemetry.scale_changes(text, scaled), [(item["name"], old, "raw / 2 V")])
        other = copy.deepcopy(document)
        next(item for item in other["field"] if item["kind"] != "ecu_ram")["scale"] = "raw"
        moved = copy.deepcopy(document)
        moved["field"][0]["offset"] += 1
        for changed, form in ((other, text), (moved, text), (document, text + "\n")):
            with self.subTest(canonical=form == text):
                with self.assertRaises(KbError) as error:
                    telemetry.scale_changes(form, changed)
                self.assertEqual(error.exception.code, 3)


def _overrides():
    return tomllib.loads((repo.ROOT / overrides.OVERRIDES).read_text(encoding="utf-8"))


class OverridesAdapterTest(unittest.TestCase):
    def test_a_table_takes_its_editor_and_the_masked_views_of_its_source(self):
        document = _overrides()
        editor = model().meaning_of(SymbolKey("7mfk", "tbl", 0x0000991A)).props["editor"]
        views = [
            {
                overrides.VIEW_NAMES.get(key, key): value
                for key, value in item.items()
                if key != "source"
            }
            for item in document["masked_view"]
            if item["source"] == "0000991a"
        ]
        self.assertEqual(editor, {**document["table"]["0000991a"], "view": views})
        self.assertEqual(
            [(view["unit"], view["scale"], view["to_raw"]) for view in views],
            [("Enable flag (0: Off | 1: On)", "x", "x")],
        )

    def test_a_static_axis_operand_names_the_meaning_it_labels(self):
        m = model()
        editor = m.meaning_of(SymbolKey("7mfk", "tbl", 0x000126E4)).props["editor"]
        self.assertEqual(editor["static_axis_operand"], SymbolKey("7mfk", "ram", 0xFFFF106F))
        axis = m.meaning_of(SymbolKey("7mfk", "axis", 0x00011BFB)).props["editor"]
        self.assertEqual(axis, _overrides()["axis"]["00011bfb"])

    def test_a_telemetry_channel_takes_units_as_unit(self):
        meaning = model().meaning_of(SymbolKey("7mfk", "ram", 0xFFFF1980))
        self.assertEqual(
            meaning.props["channel"],
            {"key": "request_flow", "unit": "QH0 Flow Potential [count]", "scale": "x"},
        )

    def test_the_jk08a_entry_carries_the_keys_of_a_projection_entry(self):
        m = model()
        entry = m.targets[("definitions", "7mfk")].props["images"]["JK08A"]
        self.assertEqual((entry["map_switching"], entry["rolling_launch"]), (True, True))
        self.assertEqual(
            entry["switch"],
            {"developer_immobilizer": "00008725", "cruise_control_switch": "00008b28"},
        )
        self.assertTrue(entry["note"].startswith("Analysis and method"))
        self.assertIn("rom-images/roms.csv", entry["basis"])
        self.assertLessEqual(
            set(entry) - {"note", "basis"}, set(definitions.IMAGE_KEYS) | {"switch"}
        )
        feature = m.entities[("feature", "definitions")].props
        self.assertEqual(feature["default_emit"], True)
        self.assertEqual(
            sorted(feature["switches"]), sorted(overrides.switch_names(repo.ROOT).values())
        )
        self.assertNotIn("address", feature["switches"]["developer_immobilizer"])

    def test_an_address_without_a_symbol_and_an_unknown_key_fail_their_checks(self):
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {}, repo.config())
        b.symbol("7mfk", "tbl", 0x00009000, "probe")
        document = {
            "table": {"00009000": {"name": "Probe", "shade": 1}, "00009100": {"name": "Gap"}},
            "masked_view": [{"source": "00009000", "name": "View", "units": "flag", "colour": 1}],
            "channel": {"ffff0000": {"key": "probe_channel", "units": "u"}},
            "switch": [{"name": "Unknown Switch", "address": "0x9000"}],
            "palette": {},
        }
        overrides.declare_overrides(b, document, overrides.switch_names(repo.ROOT), "probe.toml")
        overrides.relate(b, repo.ROOT)
        self.assertEqual(
            sorted((issue.check, issue.subject, issue.message) for issue in b.issues),
            [
                ("references", "channel.ffff0000", "no ram or reg symbol of 7mfk at ffff0000"),
                ("references", "table.00009100", "no tbl symbol of 7mfk at 00009100"),
                ("schema", "masked_view.View", "unknown key colour"),
                ("schema", "palette", "unknown key"),
                (
                    "schema",
                    "switch.Unknown Switch",
                    f"no slug of SWITCH_NAMES in {overrides.PROJECTIONS}",
                ),
                ("schema", "table.00009000", "unknown key shade"),
            ],
        )

    def test_the_registry_entry_keeps_the_keys_of_the_files_that_it_lacks(self):
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {}, repo.config())
        target = b.target("definitions", "7mfk", "kb/feature/definitions.toml", status="supported")
        target.props["images"] = {"JK08A": {"basis": "Measured.", "map_switching": False}}
        document = {"map_switching": {"enabled": True}, "rom": {"comment": {"text": "Note."}}}
        overrides.declare_overrides(b, document, {}, "probe.toml")
        self.assertEqual(
            target.props["images"]["JK08A"],
            {"basis": "Measured.", "map_switching": True, "note": "Note."},
        )


class PresentationProjectionTest(unittest.TestCase):
    def test_the_projection_renders_the_file(self):
        text = (repo.ROOT / overrides.OVERRIDES).read_text(encoding="utf-8")
        rendered = overrides.render_presentation(overrides.presentation_document(model()))
        self.assertEqual(rendered, text)
        self.assertEqual(overrides.dropped(text, rendered), ([], []))

    def test_switches_render_by_order_and_tables_by_the_order_of_the_editor(self):
        m = model()
        document = cast("dict[str, Any]", overrides.presentation_document(m))
        switches = m.entities[("feature", "definitions")].props["switches"]
        self.assertEqual(
            [item["name"] for item in document["switch"]],
            [
                switches[slug]["name"]
                for slug in sorted(switches, key=lambda slug: switches[slug]["order"])
            ],
        )
        self.assertTrue(all("order" not in item for item in document["switch"]))
        places = [
            (item.get("order", overrides.LAST), address)
            for address, item in document["table"].items()
        ]
        self.assertEqual(places, sorted(places))
        self.assertEqual(document["table"]["000126e4"]["static_axis_operand"], "ffff106f")

    def test_a_note_renders_as_its_paragraph_wrapped_at_79_columns(self):
        m = model()
        note = m.targets[("definitions", "7mfk")].props["images"]["JK08A"]["note"]
        text = cast("dict[str, Any]", overrides.presentation_document(m))["rom"]["comment"]["text"]
        self.assertTrue(text.endswith("\n"))
        self.assertLessEqual(max(map(len, text.splitlines())), overrides.NOTE_WIDTH)
        self.assertEqual(" ".join(text.split()), note)

    def test_the_conversion_lists_dropped_comments_and_rewrapped_notes(self):
        text = (repo.ROOT / overrides.OVERRIDES).read_text(encoding="utf-8")
        note = tomllib.loads(text)["rom"]["comment"]["text"]
        narrow = textwrap.fill(" ".join(note.split()), 60, break_on_hyphens=False) + "\n"
        held = text.replace("[presentation]\n", "# A comment of the file.\n[presentation]\n", 1)
        held = held.replace(note, narrow, 1)
        comments, wrapped = overrides.dropped(held, text)
        self.assertEqual([line for _, line in comments], ["# A comment of the file."])
        self.assertEqual(wrapped, [("rom.comment.text", narrow, note)])
        changed = text.replace("default_emit = true", "default_emit = false", 1)
        self.assertNotEqual(changed, text)
        with self.assertRaises(KbError) as error:
            overrides.dropped(changed, text)
        self.assertEqual(error.exception.code, 3)


def _architecture():
    return tomllib.loads((repo.ROOT / architecture.ARCHITECTURE).read_text(encoding="utf-8"))


class ArchitectureAdapterTest(unittest.TestCase):
    def test_stages_blocks_and_endpoints_carry_their_keys_and_references(self):
        m = model()
        stage = m.entities[("stage", "estimation")]
        self.assertEqual(
            {key: stage.props[key] for key in ("title", "lane", "order")},
            {"title": "Engine state", "lane": "flow", "order": 2},
        )
        block = m.entities[("block", "engine_speed")]
        self.assertEqual(
            (block.refs["stage"], block.props["home"]), ([("stage", "estimation")], "7mfk")
        )
        endpoint = m.entities[("endpoint", "crank_sensor")]
        self.assertEqual(
            endpoint.refs,
            {
                "block": [("block", "crank_cam")],
                "registers": [SymbolKey("7mfk", "reg", 0xFFFFF434)],
                "functions": [SymbolKey("7mfk", "fn", 0x00028EA2)],
            },
        )

    def test_the_lists_of_a_block_become_the_block_key_of_their_meanings(self):
        m = model()
        for item in _architecture()["block"]:
            name = f"{architecture.slug(item['id'])}/block"
            for field, kinds in architecture.BLOCK_LISTS.items():
                for text in item.get(field, ()):
                    meaning = next(
                        m.meaning_of(SymbolKey("7mfk", kind, int(text, 16)))
                        for kind in kinds
                        if SymbolKey("7mfk", kind, int(text, 16)) in m.symbols
                    )
                    self.assertEqual(meaning.props["block"], name, text)

    def test_a_chain_keeps_its_steps_in_order_with_their_references(self):
        m = model()
        chain = m.entities[("chain", "engine_speed")]
        source = next(item for item in _architecture()["chain"] if item["id"] == "engine-speed")
        self.assertEqual(len(chain.steps), len(source["step"]))
        self.assertEqual(chain.refs["output"], [SymbolKey("7mfk", "ram", 0xFFFF1196)])
        step = chain.steps[3]
        self.assertEqual(
            {key: step[key] for key in ("from", "to", "effect", "sign", "via")},
            {
                "from": SymbolKey("7mfk", "ram", 0xFFFF22BC),
                "to": SymbolKey("7mfk", "ram", 0xFFFF114A),
                "effect": "converts",
                "sign": "negative",
                "via": [SymbolKey("7mfk", "fn", 0x0003DEEC)],
            },
        )
        self.assertEqual(step["note"], source["step"][3]["note"])
        self.assertRegex(step["note"], r"\Affff114a\s*=\s*floor\(0xA2C2\s*/\s*ffff22bc\)\Z")

    def test_a_prefix_selects_the_kind_and_a_reference_without_a_symbol_fails(self):
        b = Builder(
            repo.layouts(),
            kb_compile.spaces(repo.config()),
            {"7mfk": frozenset({0x00030000})},
            {"7mfk": (0x8200, 0x20000)},
            repo.config(),
        )
        for kind, address in (("tbl", 0x9000), ("axis", 0x9000), ("fn", 0x30000)):
            b.symbol("7mfk", kind, address, "probe")
        stage = {"id": "s", "name": "S", "lane": "flow", "summary": "Stage."}
        block = {
            "id": "b-one",
            "name": "B",
            "stage": "s",
            "summary": "Block.",
            "functions": ["00030000", "00031000"],
        }
        steps = [
            {
                "from": "00009000",
                "to": "ffff0010",
                "effect": "looks-up",
                "sign": "none",
                "via": ["00030000"],
                "note": "x",
            },
            {
                "from": "map:00009000",
                "to": "ffff0010",
                "effect": "guesses",
                "sign": "none",
                "via": ["00009000"],
            },
        ]
        chain = {
            "id": "c",
            "name": "C",
            "summary": "Chain.",
            "quantity": "Q",
            "output": "axis:00009000",
            "step": steps,
        }
        architecture.relate_architecture(
            b,
            {
                "schema_version": 1,
                "rom": "JK08A",
                "stage": [stage],
                "block": [block, {**block, "id": "b-two", "stage": "gone"}],
                "chain": [chain],
            },
            "probe.toml",
        )
        entity = b.entities[("chain", "c")]
        self.assertEqual(
            (entity.refs["output"], entity.steps[0]["from"], entity.steps[0]["to"]),
            (
                [SymbolKey("7mfk", "axis", 0x9000)],
                SymbolKey("7mfk", "tbl", 0x9000),
                SymbolKey("7mfk", "ram", 0xFFFF0010),
            ),
        )
        self.assertEqual(len(entity.steps), 1)
        b.finish()
        self.assertEqual(
            sorted((issue.check, issue.subject, issue.message) for issue in b.issues),
            [
                ("audit", "7mfk-00030000/fn", "block = 'b_two/block' disagrees with 'b_one/block'"),
                ("references", "block.b-one.functions", "no fn symbol of 7mfk at 00031000"),
                ("references", "block.b-two", "stage 'gone' is no stage"),
                ("references", "block.b-two.functions", "no fn symbol of 7mfk at 00031000"),
                ("references", "chain.c.step.2.via", "00009000 admits no fn symbol of 7mfk"),
                ("schema", "chain.c.step.2", "effect 'guesses'"),
            ],
        )


@pytest.mark.slow
@pytest.mark.xdist_group("kb-full")
class StageTwoChecksTest(unittest.TestCase):
    def test_every_symbol_has_a_name_and_names_are_stable(self):
        first, second = kb_compile.build(), kb_compile.build()
        self.assertEqual(names.missing(first, first.names), [])

        def by_key(m):
            return {key: symbol.name for key, symbol in m.symbols.items()}

        self.assertEqual(by_key(first), by_key(second))
        self.assertTrue(all(by_key(first).values()))


if __name__ == "__main__":
    unittest.main()
