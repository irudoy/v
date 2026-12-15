from dataclasses import replace
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from patches import can_telemetry
from patches import can_telemetry_assembly
from patches import can_telemetry_compose
from patches import can_telemetry_layout
from patches import can_telemetry_profile
from patches import jk08a_runtime_reservations
from patches import map_switching_assembly
from tools.logs import can_telemetry_schema


def _generated_identity():
    """The integer symbols of the generated identity header, read as the
    source dialect reads them, and its configuration record."""
    header = can_telemetry_profile.DEFAULT_IDENTITY
    symbols = map_switching_assembly._header_symbols(header.name, header, 0)
    (record,) = (
        match["value"]
        for line in header.read_text(encoding="utf-8").splitlines()
        if (match := map_switching_assembly.DEFINE_RE.fullmatch(line))
        and match["name"] == "TELEMETRY_CONFIGURATION"
    )
    return symbols, bytes(
        int(value, 16) for value in record.strip("{ }").split(",")
    )


class CanTelemetryContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = can_telemetry_profile.load_manifest()
        cls.layout = can_telemetry_layout.load_layout()
        cls.blobs = can_telemetry_assembly.load_payloads(cls.layout)
        symbols, cls.configuration_record = _generated_identity()
        cls.frame_count = symbols["TELEMETRY_CORE_FRAME_COUNT"]
        cls.crc16 = symbols["TELEMETRY_SCHEMA_CRC"]

    def test_rom_configuration_guard_follows_the_manifest_identity(self):
        base = can_telemetry_assembly._manifest_identity
        drifts = (
            ("crc16", self.crc16 ^ 1),
            ("can_id_max", can_telemetry.MAX_BASE_CAN_ID - 1),
            ("version", can_telemetry.CONFIG_VERSION + 1),
        )
        for field, value in drifts:
            with self.subTest(field=field):
                def drifted(manifest, _field=field, _value=value):
                    identity = base(manifest)
                    identity[_field] = _value
                    return identity

                can_telemetry_assembly._manifest_identity = drifted
                try:
                    with self.assertRaises(ValueError):
                        can_telemetry_assembly.validate_assembly_sources(
                            self.layout
                        )
                finally:
                    can_telemetry_assembly._manifest_identity = base
        self.assertEqual(
            base(self.manifest),
            {
                "magic": can_telemetry.CONFIG_MAGIC,
                "version": can_telemetry.CONFIG_VERSION,
                "can_id_max": can_telemetry.MAX_BASE_CAN_ID,
                "crc16": self.crc16,
            },
        )

    def test_rom_configuration_guard_takes_the_generated_identity(self):
        # A guard that spells a number of the identity instead of its symbol
        # fails, although the number equals the generated one.
        for unit_key, statement, spelled in (
            (
                "capture",
                "cmp/eq TELEMETRY_PROTOCOL_VERSION,r0",
                f"cmp/eq 0x{can_telemetry.CONFIG_VERSION:02X},r0",
            ),
            (
                "capture",
                ".word TELEMETRY_SCHEMA_CRC",
                f".word 0x{self.crc16:04X}",
            ),
            (
                "control",
                "add TELEMETRY_CONTROL_CAN_ID_OFFSET,r0",
                "add 0x0F,r0",
            ),
        ):
            with self.subTest(unit=unit_key, statement=statement):
                unit = self.layout.assembly_unit_by_key[unit_key]
                source = (
                    can_telemetry_layout.DEFAULT_MANIFEST.parent / unit.source
                ).read_text(encoding="utf-8")
                self.assertEqual(source.count(statement + "\n"), 1)
                drifted = replace(
                    self.layout,
                    source_texts=tuple(sorted({
                        **{
                            item.key: (
                                can_telemetry_layout.DEFAULT_MANIFEST.parent
                                / item.source
                            ).read_text(encoding="utf-8")
                            for item in self.layout.assembly_units
                        },
                        unit_key: source.replace(statement, spelled),
                    }.items())),
                )
                with self.assertRaisesRegex(ValueError, "generated"):
                    can_telemetry_assembly.validate_assembly_sources(drifted)

    def test_generated_v3_identity_and_complete_tables(self):
        self.assertEqual(self.manifest.protocol_version, 3)
        self.assertEqual(self.manifest.core_frame_count, self.frame_count)
        self.assertEqual(self.manifest.schema_crc16, self.crc16)
        self.assertEqual(
            4 * self.manifest.core_frame_count * 8,
            self.layout.assembly_unit_by_key["tables"].data_bytes,
        )
        names = {item.name for item in self.manifest.fields}
        self.assertTrue({
            "seq8",
            "bfs_raw",
            "normalized_load_raw",
            "rolling_launch_phase",
            "intake_cvtc_target_raw",
            "exhaust_cvtc_target_raw",
            "measured_afr_b1_raw",
            "measured_afr_b2_raw",
            "watch_state",
            "cmd_status",
        } <= names)
        self.assertEqual(
            can_telemetry_profile.render_tables(self.manifest),
            can_telemetry_profile.DEFAULT_TABLES.read_text(encoding="utf-8"),
        )
        self.assertEqual(
            can_telemetry_profile.render_schema(self.manifest),
            can_telemetry_profile.DEFAULT_SCHEMA.read_text(encoding="utf-8"),
        )
        self.assertEqual(
            can_telemetry_profile.render_identity(self.manifest),
            can_telemetry_profile.DEFAULT_IDENTITY.read_text(encoding="utf-8"),
        )
        host_schema = json.loads(
            can_telemetry_profile.DEFAULT_SCHEMA.read_text(encoding="utf-8")
        )
        self.assertNotIn("rom", host_schema)
        self.assertNotIn("mailbox", host_schema["frame"])
        self.assertEqual(host_schema["frame"]["default_base_can_id"], "0x6F0")
        self.assertEqual(host_schema["protocol_version"], 3)
        self.assertEqual(host_schema["control"]["can_id"], "base_can_id + 0x0F")
        self.assertEqual(host_schema["control"]["maximum_base_can_id"], "0x6F0")
        self.assertEqual(
            set(host_schema["control"]["commands"]),
            {"start", "stop", "autostart_off", "autostart_on", "watch_clear"},
        )
        self.assertTrue(host_schema["fields"])
        self.assertTrue(all("source" not in field for field in host_schema["fields"]))

    def test_schema_crc_covers_the_wire_layout_alone(self):
        document = json.loads(
            can_telemetry_profile.DEFAULT_SCHEMA.read_text(encoding="utf-8")
        )
        expected = self.manifest.schema_crc16
        self.assertEqual(can_telemetry_schema.schema_crc16(document), expected)

        relabelled = copy.deepcopy(document)
        for field in relabelled["fields"]:
            field["name"] += "_renamed"
            field["scale"] = "restated"
        relabelled["fields"].reverse()
        self.assertEqual(can_telemetry_schema.schema_crc16(relabelled), expected)

        def mutated(change):
            candidate = copy.deepcopy(document)
            change(candidate)
            return can_telemetry_schema.schema_crc16(candidate)

        wide = next(
            index for index, field in enumerate(document["fields"])
            if field["width"] == 2
        )
        mutations = {
            "protocol_version": lambda item: item.update(
                protocol_version=item["protocol_version"] + 1
            ),
            "rate_div": lambda item: item["frames"][0].update(rate_div=2),
            "phase": lambda item: item["frames"][0].update(phase=1),
            "width": lambda item: item["fields"][wide].update(width=1),
            "offset": lambda item: item["fields"][wide].update(
                offset=item["fields"][wide]["offset"] + 1
            ),
            "signed": lambda item: item["fields"][wide].update(
                signed=not item["fields"][wide]["signed"]
            ),
        }
        for name, change in mutations.items():
            with self.subTest(mutation=name):
                self.assertNotEqual(mutated(change), expected)

    def test_the_specification_slot_tables_follow_the_manifest(self):
        text = can_telemetry_profile.DEFAULT_SPECIFICATION.read_text(
            encoding="utf-8"
        )
        self.assertEqual(
            can_telemetry_profile.update_section(
                can_telemetry_profile.DEFAULT_SPECIFICATION,
                can_telemetry_profile.SPECIFICATION_SECTION,
                can_telemetry_profile.render_specification(self.manifest),
            ),
            text,
        )
        rows = can_telemetry_profile.render_specification(
            self.manifest
        ).splitlines()
        for field in self.manifest.fields:
            with self.subTest(field=field.name):
                (row,) = [row for row in rows if f"| `{field.name}` |" in row]
                self.assertIn(f"`0x{field.source:08X}` |", row)

    def test_a_stale_slot_row_fails_the_specification_check(self):
        text = can_telemetry_profile.DEFAULT_SPECIFICATION.read_text(
            encoding="utf-8"
        )
        begin = f"<!-- {can_telemetry_profile.SPECIFICATION_SECTION}:begin -->"
        end = f"<!-- {can_telemetry_profile.SPECIFICATION_SECTION}:end -->"
        head, rest = text.split(begin)
        section, tail = rest.split(end)
        field = self.manifest.fields[1]
        source = f"`0x{field.source:08X}`"
        self.assertEqual(section.count(source), 1)
        removed = (
            "| 0 | 1 | `removed_raw` | s16 | ECU RAM `0xFFFF1000` | raw count |\n"
        )
        drifts = {
            "edited source": section.replace(
                source, f"`0x{field.source + 2:08X}`"
            ),
            "removed field": section + removed,
        }
        with tempfile.TemporaryDirectory() as directory:
            tmp_root = Path(directory)
            path = tmp_root / can_telemetry_profile.DEFAULT_SPECIFICATION.name
            outputs = {
                "tables": tmp_root / can_telemetry_profile.DEFAULT_TABLES.name,
                "schema": tmp_root / can_telemetry_profile.DEFAULT_SCHEMA.name,
                "identity": tmp_root / can_telemetry_profile.DEFAULT_IDENTITY.name,
                "watch_catalog": tmp_root / can_telemetry_profile.DEFAULT_WATCH_CATALOG.name,
                "specification": path,
            }
            path.write_text(text, encoding="utf-8")
            if os.name != "nt":
                path.chmod(0o644)
            can_telemetry_profile.generate(**outputs)
            if os.name != "nt":
                self.assertEqual(outputs["tables"].stat().st_mode & 0o777, 0o644)
            for name, drifted in drifts.items():
                with self.subTest(drift=name):
                    path.write_text(head + begin + drifted + end + tail,
                                    encoding="utf-8")
                    if os.name != "nt":
                        path.chmod(0o644)
                    with self.assertRaisesRegex(
                        ValueError, "stale telemetry projections"
                    ):
                        can_telemetry_profile.generate(
                            **outputs, check=True
                        )
                    can_telemetry_profile.generate(**outputs)
                    self.assertEqual(path.read_text(encoding="utf-8"), text)
                    if os.name != "nt":
                        self.assertEqual(path.stat().st_mode & 0o777, 0o644)
            path.write_text(head + drifts["edited source"] + tail,
                            encoding="utf-8")
            with self.assertRaises(ValueError):
                can_telemetry_profile.generate(**outputs, check=True)

    def test_configuration_round_trip_and_mailbox_encoding(self):
        cases = (
            can_telemetry.default_configuration(),
            can_telemetry.Configuration(True, 0x001, 255),
            can_telemetry.Configuration(True, 0x6E0, 5),
            can_telemetry.Configuration(True, 0x6F0, 1),
        )
        for configuration in cases:
            with self.subTest(configuration=configuration):
                encoded = configuration.to_bytes(self.manifest)
                self.assertEqual(len(encoded), can_telemetry.CONFIG_SIZE)
                self.assertEqual(
                    can_telemetry.Configuration.from_bytes(
                        encoded, self.manifest
                    ),
                    configuration,
                )
                record = configuration.mailbox_record()
                self.assertEqual(len(record), 4)
                self.assertEqual(record[:2], bytes((0x04, 0x08)))
                self.assertEqual(
                    int.from_bytes(record[2:], "big"),
                    configuration.can_id << 5,
                )
                self.assertEqual(
                    configuration.control_can_id,
                    configuration.can_id + 0x0F,
                )

    def test_the_generated_header_holds_the_default_configuration(self):
        record = bytearray(self.configuration_record)
        self.assertEqual(record[3], 1)
        record[3] = 0
        self.assertEqual(
            can_telemetry.default_configuration().to_bytes(self.manifest),
            bytes(record),
        )

    def test_configuration_rejects_corruption_and_invalid_ranges(self):
        encoded = bytearray(can_telemetry.default_configuration().to_bytes())
        for index in (0, 2, 4, 5, 6, 7, 10, 12, 15):
            with self.subTest(index=index):
                damaged = bytearray(encoded)
                damaged[index] ^= 1
                with self.assertRaises(ValueError):
                    can_telemetry.Configuration.from_bytes(damaged)
        invalid = (
            can_telemetry.Configuration(True, 0, 1),
            can_telemetry.Configuration(True, 0x6F1, 1),
            can_telemetry.Configuration(True, 0x7FF, 1),
            can_telemetry.Configuration(True, 0x6F0, 0),
            can_telemetry.Configuration(1, 0x6F0, 1),
        )
        for configuration in invalid:
            with self.subTest(configuration=configuration):
                self.assertFalse(configuration.is_valid())
                with self.assertRaises(ValueError):
                    configuration.to_bytes()

    def test_layout_has_active_and_future_budgets(self):
        self.assertEqual(
            (self.layout.owned_rom.start, self.layout.owned_rom.end),
            (0xD4280, 0xD6000),
        )
        self.assertEqual(self.layout.reserved_rom.size, 0x1000)
        self.assertEqual(self.layout.ram.active.size, 0x1A0)
        self.assertEqual(self.layout.ram.future.size, 0x60)
        self.assertEqual(self.layout.assembled_instruction_count, 1241)
        self.assertEqual(self.layout.assembled_data_bytes, 578)

    def test_static_assembly_and_default_composition_are_locked(self):
        parsed = can_telemetry_assembly.validate_assembly_sources(
            self.layout
        )
        audit = can_telemetry_assembly.validate_instruction_semantics(
            self.layout, parsed, self.blobs
        )
        self.assertEqual(audit.instructions, 1241)
        composition = can_telemetry_compose.compose(
            layout=self.layout, blobs=self.blobs
        )
        self.assertEqual(
            composition.sha256,
            self.layout.expected_composition_sha256,
        )
        self.assertEqual(composition.instruction_count, 1241)
        self.assertEqual(composition.code_entry_count, 13)
        self.assertEqual(
            composition.data[
                self.layout.reserved_rom.start : self.layout.reserved_rom.end
            ],
            bytes([0xFF]) * self.layout.reserved_rom.size,
        )

    def test_layout_mutations_fail_closed(self):
        cases = (
            replace(
                self.layout,
                reserved_rom=replace(
                    self.layout.reserved_rom,
                    start=self.layout.reserved_rom.start + 1,
                ),
            ),
            replace(
                self.layout,
                mailbox_record_address=(
                    self.layout.mailbox_record_address + 4
                ),
            ),
            replace(
                self.layout,
                ram=replace(
                    self.layout.ram,
                    future=replace(
                        self.layout.ram.future,
                        end=self.layout.ram.future.end - 1,
                    ),
                ),
            ),
        )
        for item in cases:
            with self.subTest(item=item):
                with self.assertRaises(ValueError):
                    can_telemetry_layout.validate_structure(item)

    def test_shared_reservation_ledger_is_disjoint_and_erased(self):
        ledger = jk08a_runtime_reservations.load_ledger()
        self.assertEqual(
            {item.owner for item in ledger.future_rom},
            jk08a_runtime_reservations.OWNERS,
        )
        self.assertEqual(
            sum(item.span.size for item in ledger.future_rom), 6880
        )
        self.assertEqual(
            sum(item.span.size for item in ledger.future_ram), 512
        )


class RuntimeStateSpanTest(unittest.TestCase):
    ROWS = (
        ("map_switching", 0xFFFF5D00, 0xFFFF5D3C),
        ("rolling_launch", 0xFFFF5D40, 0xFFFF5D6C),
        ("rolling_launch", 0xFFFF6100, 0xFFFF6120),
        ("can_telemetry", 0xFFFF5E00, 0xFFFF5FA0),
    )

    @staticmethod
    def ledger(directory, rows):
        path = Path(directory) / "reservations.toml"
        path.write_text(
            "".join(
                f'[[active_ram]]\nowner = "{owner}"\n'
                f"start = 0x{start:08X}\nend = 0x{end:08X}\n\n"
                for owner, start, end in rows
            ),
            encoding="utf-8",
        )
        return path

    def test_a_runtime_may_own_several_state_spans(self):
        with tempfile.TemporaryDirectory() as directory:
            spans = can_telemetry_profile._runtime_state_spans(
                self.ledger(directory, self.ROWS)
            )
            self.assertEqual(spans, tuple(
                (start, end) for owner, start, end in self.ROWS
                if owner in can_telemetry_profile.RUNTIME_STATE_OWNERS
            ))
            for owner in can_telemetry_profile.RUNTIME_STATE_OWNERS:
                with self.subTest(missing=owner):
                    path = self.ledger(
                        directory, [row for row in self.ROWS if row[0] != owner]
                    )
                    with self.assertRaisesRegex(
                        ValueError, f"no active runtime state span of {owner}"
                    ):
                        can_telemetry_profile._runtime_state_spans(path)

    def test_a_state_field_reads_the_rolling_launch_extension(self):
        spans = can_telemetry_profile._runtime_state_spans()
        self.assertIn((0xFFFF6100, 0xFFFF6120), spans)
        raw = {
            "name": "extension_probe", "frame": 0, "offset": 1,
            "width": 2, "source": 0xFFFF6116,
            "kind": "runtime_state", "signed": False, "scale": "raw count",
        }
        config_addr = can_telemetry_layout.load_layout().configuration.start
        field = can_telemetry_profile._parse_field(
            raw,
            context="probe",
            core_frame_count=9,
            config_addr=config_addr,
            runtime_spans=spans,
        )
        self.assertEqual(field.source, 0xFFFF6116)
        with self.assertRaisesRegex(ValueError, "outside active runtime RAM"):
            can_telemetry_profile._parse_field(
                {**raw, "source": 0xFFFF611F},
                context="probe",
                core_frame_count=9,
                config_addr=config_addr,
                runtime_spans=spans,
            )


class DynamicWatchCatalogTest(unittest.TestCase):
    def test_rotational_idle_entries_and_presets_match_ricf_v2_layout(self):
        from patches import can_telemetry_watch_catalog
        from tools.logs import can_telemetry_schema

        catalog = can_telemetry_watch_catalog.build_catalog()
        params = {item["name"]: item for item in catalog["parameters"]}

        self.assertEqual(params["ri_cut_enable"]["address"], "0xFFFF6204")
        self.assertEqual(params["ri_cut_enable"]["width"], 1)
        self.assertFalse(params["ri_cut_enable"]["signed"])

        self.assertEqual(params["ri_cut_q"]["address"], "0xFFFF6205")
        self.assertEqual(params["ri_cut_q"]["width"], 1)
        self.assertFalse(params["ri_cut_q"]["signed"])
        self.assertAlmostEqual(
            params["ri_cut_q"]["conversion"]["factor"], 100.0 / 256.0
        )
        self.assertEqual(params["ri_cut_q"]["digits"], 1)

        self.assertEqual(
            [row["name"] for row in params["ri_phase"]["values"]],
            ["IDLE", "ACTIVE", "RAMP_OUT", "COOLDOWN"],
        )
        self.assertEqual(len(params["ri_abort_reason"]["values"]), 16)
        self.assertEqual(
            {row["bit"]: row["name"] for row in params["ri_flags"]["bits"]},
            {
                0: "ACTIVE_ACTUATING",
                2: "PN_OK",
                3: "STATIONARY_OK",
                4: "BUTTON_HELD",
                5: "ATTEMPT_FAILED",
                6: "MISFIRE_OWNED",
                7: "CONFIG_VALID",
            },
        )
        self.assertEqual(params["ri_slot"]["conversion"], {"factor": 1.0, "offset": 1.0})
        self.assertEqual(params["ri_integrator"]["address"], "0xFFFF6210")
        self.assertEqual(params["ri_integrator"]["width"], 4)
        self.assertTrue(params["ri_integrator"]["signed"])
        self.assertAlmostEqual(
            params["ri_integrator"]["conversion"]["factor"], 100.0 / 65536.0
        )

        expected_stock = {
            "isc_live_feedback": ("0xFFFF1230", 2, True),
            "isc_underspeed_latch": ("0xFFFF13F7", 1, False),
            "isc_learned_offset": ("0xFFFF4960", 2, True),
            "idle_air_target_raw": ("0xFFFF122A", 2, False),
            "idle_opening_area_raw": ("0xFFFF133E", 2, False),
            "tcm_174_target_gear": ("0xFFFF266A", 1, False),
            "tcm_174_current_gear": ("0xFFFF27DE", 1, False),
        }
        for name, (addr, width, signed) in expected_stock.items():
            with self.subTest(parameter=name):
                self.assertIn(name, params)
                self.assertEqual(params[name]["address"], addr)
                self.assertEqual(params[name]["width"], width)
                self.assertEqual(params[name]["signed"], signed)

        presets = {item["id"]: item for item in catalog["presets"]}
        for preset_id, expected_groups in (
            ("rotational_idle", 2),
            ("rotational_idle_isc", 2),
        ):
            with self.subTest(preset=preset_id):
                preset = presets[preset_id]
                slots = [
                    can_telemetry_schema.WatchSlotSpec(
                        name=slot_name,
                        address=int(params[slot_name]["address"], 16),
                        width=params[slot_name]["width"],
                        signed=params[slot_name]["signed"],
                    )
                    for slot_name in preset["slots"]
                ]
                groups = can_telemetry_schema.pack_watch_slots(slots)
                self.assertEqual(len(groups), expected_groups)


if __name__ == "__main__":
    unittest.main()
