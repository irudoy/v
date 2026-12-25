import unittest

from kb import api as kb_api


def has_rom_bytes(row, at, value):
    return any(
        item.get("kind") == "rom-bytes" and item.get("at") == at and item.get("value") == value
        for item in row["evidence"]
    )


def has_trace(row, kind, addr, relies, note):
    target_addr = int(addr, 16)
    return any(
        item.get("kind") == "trace"
        and item.get("relies") == relies
        and item.get("note") == note
        and item.get("to") is not None
        and item["to"].layout == "7mfk"
        and item["to"].kind == kind
        and item["to"].address == target_addr
        for item in row["evidence"]
    )


class DiagnosticBindingsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = kb_api.diagnostic_bindings("7mfk")
        cls.by_id = {row["id"]: row for row in cls.rows}
        cls.inherited = [row for row in cls.rows if row["rom_scope"] == "exact-code"]

    def test_tracked_jk08a_projection_has_explicit_scope(self):
        rows = self.rows
        by_id = self.by_id
        inherited = self.inherited
        self.assertEqual(len(rows), 205)
        self.assertEqual(len(inherited), 60)
        self.assertEqual(sum(row["rom_scope"] == "exact-rom" for row in rows), 145)
        self.assertTrue(any(row["kind"] == "calibration_context" for row in rows))
        self.assertEqual(
            {
                row["id"]
                for row in rows
                if row["id"].startswith(
                    (
                        "ignition-timing-did-",
                        "short-term-fuel-trim-",
                        "long-term-fuel-trim-",
                        "injection-pulse-",
                        "intake-valve-timing-bank-",
                        "accelerator-pedal-position-",
                    )
                )
            },
            {
                "ignition-timing-did-1107",
                "ignition-timing-did-1108",
                "ignition-timing-did-1109",
                "ignition-timing-did-110a",
                "short-term-fuel-trim-bank-1-did-1123",
                "short-term-fuel-trim-bank-2-did-1124",
                "long-term-fuel-trim-bank-1-did-1125",
                "long-term-fuel-trim-bank-2-did-1126",
                "injection-pulse-bank-1",
                "injection-pulse-bank-2",
                "intake-valve-timing-bank-1",
                "accelerator-pedal-position-1",
                "accelerator-pedal-position-2",
            },
        )
        self.assertEqual(
            by_id["fuel-temperature-did-1104"]["firmware_addr"],
            "ffff1074",
        )
        self.assertEqual(
            by_id["engine-oil-temperature-did-111f"]["firmware_addr"],
            "ffff2876",
        )
        self.assertEqual(
            by_id["battery-voltage-did-1103"]["firmware_addr"],
            "ffff1188",
        )
        self.assertEqual(
            by_id["battery-voltage-did-1103"]["diagnostic_key"],
            "diagnostic-parameter:request:221103",
        )
        self.assertEqual(
            by_id["start-signal-did-1302-bit1"]["firmware_addr"],
            "ffff4185",
        )
        self.assertEqual(
            by_id["start-signal-did-1302-bit1"]["diagnostic_key"],
            "diagnostic-parameter:semantic:cid-1302h-bit1-start-signal",
        )
        self.assertTrue(
            has_rom_bytes(
                by_id["start-signal-did-1302-bit1"],
                "7mfk:000229f0",
                "ffff3342",
            )
        )
        self.assertEqual(
            by_id["power-balance-mask-iolid-0c"]["firmware_addr"],
            "ffff992f",
        )
        self.assertEqual(
            by_id["power-balance-mask-iolid-0c"]["source_claim_id"],
            "ecudocs-p32m-997c5a9:data:iolid-0ch-power-balance-param-c9761d97",
        )
        fuel_inhibit_dtc_targets = {
            "engine-overtemperature-inhibit-p1217": (
                "0004f494",
                "P1217",
                "jk08a:00019378",
            ),
            "etc-actuator-fault-mask-p2119": (
                "0005096c",
                "P2119",
                "jk08a:000198ac",
            ),
            "etc-actuator-fault-mask-p1238": (
                "0005096c",
                "P1238",
                "jk08a:0001a104",
            ),
            "intake-valve-timing-fault-inhibit-p0011": (
                "00050b3c",
                "P0011",
                "jk08a:00019d20",
            ),
            "intake-valve-timing-fault-inhibit-p0021": (
                "00050b3c",
                "P0021",
                "jk08a:00019d2c",
            ),
        }
        for binding_id, (
            firmware_addr,
            diagnostic_key,
            source_claim_id,
        ) in fuel_inhibit_dtc_targets.items():
            self.assertEqual(by_id[binding_id]["firmware_addr"], firmware_addr)
            self.assertEqual(by_id[binding_id]["diagnostic_key"], diagnostic_key)
            self.assertEqual(by_id[binding_id]["source_claim_id"], source_claim_id)
            self.assertEqual(by_id[binding_id]["rom_scope"], "exact-rom")
            self.assertEqual(by_id[binding_id]["applicability"], "exact_rom")
        maf_targets = {
            "mass-airflow-sensor-bank-1-did-1204": (
                "ffff101c",
                "diagnostic-parameter:request:221204",
            ),
            "mass-airflow-sensor-bank-2-did-1205": (
                "ffff101e",
                "diagnostic-parameter:request:221205",
            ),
            "mass-airflow-rate-did-1209": ("ffff3852", "diagnostic-parameter:request:221209"),
        }
        for binding_id, (firmware_addr, diagnostic_key) in maf_targets.items():
            self.assertEqual(by_id[binding_id]["firmware_addr"], firmware_addr)
            self.assertEqual(by_id[binding_id]["diagnostic_key"], diagnostic_key)
            self.assertEqual(by_id[binding_id]["rom_scope"], "exact-code")
            self.assertEqual(by_id[binding_id]["confidence"], "code")
        self.assertEqual(by_id["maf-transfer-bank-1"]["firmware_addr"], "00014274")
        self.assertEqual(by_id["maf-transfer-bank-2"]["firmware_addr"], "000141f4")
        misfire_ids = {
            *(f"misfire-result-dispatch-p030{cylinder}" for cylinder in range(7)),
            *(f"misfire-coordinator-p030{cylinder}" for cylinder in range(7)),
            *(f"misfire-detection-core-p030{cylinder}" for cylinder in range(7)),
            "misfire-aggregate-select-p0300",
            *(f"misfire-cylinder-select-p030{cylinder}" for cylinder in range(1, 7)),
        }
        self.assertEqual(
            {row["id"] for row in rows if row["id"].startswith("misfire-")},
            misfire_ids,
        )
        for binding_id in misfire_ids:
            self.assertEqual(by_id[binding_id]["rom_scope"], "exact-rom")
            self.assertEqual(by_id[binding_id]["applicability"], "exact_rom")
        self.assertEqual(
            by_id["misfire-result-dispatch-p0306"]["source_claim_id"],
            "jk08a:000193d8",
        )
        self.assertEqual(
            by_id["misfire-result-dispatch-p0300"]["source_claim_id"],
            "jk08a:00019420",
        )
        rear_o2_and_catalyst_ids = {
            "rear-o2-main-slow-response-p0139",
            "rear-o2-main-slow-response-p0159",
            "rear-o2-main-low-p0137",
            "rear-o2-main-low-p0157",
            "rear-o2-main-high-a-p0138",
            "rear-o2-main-high-a-p0158",
            "rear-o2-alt-high-b-p0138",
            "rear-o2-alt-high-b-p0158",
            "rear-o2-slow-metric-a-p0139",
            "rear-o2-slow-metric-a-p0159",
            "rear-o2-slow-metric-b-p0139",
            "rear-o2-slow-metric-b-p0159",
            "rear-o2-low-metric-p0137",
            "rear-o2-low-metric-p0157",
            "rear-o2-high-a-metric-p0138",
            "rear-o2-high-a-metric-p0158",
            "rear-o2-high-b-working-a-p0138",
            "rear-o2-high-b-working-a-p0158",
            "rear-o2-high-b-working-b-p0138",
            "rear-o2-high-b-working-b-p0158",
            "catalyst-result-dispatch-p0420",
            "catalyst-result-dispatch-p0430",
            "catalyst-limit-monitor-p0420",
            "catalyst-limit-monitor-p0430",
            "catalyst-limit-accessor-p0420",
            "catalyst-limit-accessor-p0430",
            "catalyst-limit-table-p0420",
            "catalyst-limit-table-p0430",
            "catalyst-limit-state-p0420",
            "catalyst-limit-state-p0430",
            "catalyst-metric-p0420",
            "catalyst-metric-p0430",
            "rear-o2-heater-monitor-high-p0038",
            "rear-o2-heater-monitor-high-p0058",
            "rear-o2-heater-monitor-low-p0037",
            "rear-o2-heater-monitor-low-p0057",
            "rear-o2-heater-feedback-high-p0038",
            "rear-o2-heater-feedback-high-p0058",
            "rear-o2-heater-feedback-low-p0037",
            "rear-o2-heater-feedback-low-p0057",
        }
        self.assertEqual(
            {row["id"] for row in rows if row["id"].startswith(("rear-o2-", "catalyst-"))},
            rear_o2_and_catalyst_ids,
        )
        for binding_id in rear_o2_and_catalyst_ids:
            self.assertEqual(by_id[binding_id]["rom_scope"], "exact-rom")
            self.assertEqual(by_id[binding_id]["applicability"], "exact_rom")
        self.assertEqual(
            by_id["rear-o2-main-high-a-p0138"]["source_claim_id"],
            "jk08a:00019b4c",
        )
        self.assertEqual(
            by_id["rear-o2-alt-high-b-p0138"]["source_claim_id"],
            "jk08a:00019b7c",
        )
        self.assertEqual(
            by_id["catalyst-limit-table-p0420"]["firmware_addr"],
            "00011fb6",
        )
        self.assertTrue(
            has_trace(
                by_id["catalyst-limit-table-p0420"],
                "fn",
                "000a2f56",
                "level",
                "consumer",
            )
        )
        heater_did_ids = {
            "ho2s2-heater-bank-1-did-130b",
            "ho2s2-heater-bank-2-did-130b",
        }
        self.assertTrue(heater_did_ids <= {row["id"] for row in inherited})
        self.assertEqual(
            by_id["ho2s2-heater-bank-1-did-130b"]["diagnostic_key"],
            "diagnostic-parameter:semantic:cid-130bh-bit1-ho2s2-htr-b1",
        )
        self.assertEqual(
            by_id["ho2s2-heater-bank-2-did-130b"]["source_claim_id"],
            "ecudocs-p32m-997c5a9:data:cid-130bh-bit0-ho2s2-htr-b2-6435fe15",
        )
        for binding_id in heater_did_ids:
            self.assertEqual(by_id[binding_id]["rom_scope"], "exact-code")
            self.assertEqual(by_id[binding_id]["firmware_addr"], "ffff2c57")
            self.assertTrue(
                has_rom_bytes(
                    by_id[binding_id],
                    "7mfk:00022a38",
                    "ffff2c57",
                )
            )
        evap_ids = {
            "evap-purge-circuit-p0443",
            "evap-vent-short-p0448",
            "evap-gross-leak-p0455",
            "evap-vent-open-a-p0447",
            "evap-pressure-range-p0451",
            "evap-purge-open-p0444",
            "evap-purge-short-p0445",
            "evap-pressure-low-p0452",
            "evap-pressure-high-p0453",
            "evap-purge-flow-p0441",
            "evap-vent-open-b-p0447",
            "evap-very-small-leak-result-p0456",
            "evap-small-leak-p0442",
            "evap-purge-circuit-producer-p0443",
            "evap-vent-short-state-p0448",
            "evap-gross-leak-metric-p0455",
            "evap-vent-open-a-state-p0447",
            "evap-pressure-range-metric-p0451",
            "evap-purge-open-state-p0444",
            "evap-purge-short-state-p0445",
            "evap-pressure-low-state-p0452",
            "evap-pressure-high-state-p0453",
            "evap-purge-flow-state-p0441",
            "evap-vent-open-b-input-p0447",
            "evap-very-small-leak-metric-p0456",
            "evap-small-leak-metric-p0442",
        }
        self.assertEqual(
            {row["id"] for row in rows if row["id"].startswith("evap-")},
            evap_ids,
        )
        for binding_id in evap_ids:
            self.assertEqual(by_id[binding_id]["rom_scope"], "exact-rom")
            self.assertEqual(by_id[binding_id]["applicability"], "exact_rom")
        self.assertEqual(
            by_id["evap-vent-open-a-p0447"]["source_claim_id"],
            "jk08a:000195ac",
        )
        self.assertEqual(
            by_id["evap-vent-open-b-p0447"]["source_claim_id"],
            "jk08a:00019d74",
        )
        self.assertTrue(
            has_rom_bytes(
                by_id["evap-vent-open-b-p0447"],
                "7mfk:00018700",
                "0x00",
            )
        )
        self.assertTrue(
            has_rom_bytes(
                by_id["evap-purge-short-state-p0445"],
                "7mfk:0000850a",
                "0x00",
            )
        )
        self.assertEqual(
            (
                by_id["evap-purge-circuit-producer-p0443"]["firmware_label"],
                by_id["evap-purge-circuit-producer-p0443"]["firmware_addr"],
            ),
            ("Func", "000acc54"),
        )
        self.assertFalse(
            any(
                row["diagnostic_key"] == "P0443"
                and row["firmware_label"] == "Reg"
                and row["firmware_addr"] == "ffff247f"
                for row in rows
            )
        )
        self.assertTrue(
            has_trace(
                by_id["evap-very-small-leak-result-p0456"],
                "fn",
                "000b4ef8",
                "structure",
                "consumer",
            )
        )
        self.assertFalse(
            has_trace(
                by_id["evap-very-small-leak-result-p0456"],
                "fn",
                "0007d8b8",
                "structure",
                "consumer",
            )
        )
        for binding_id in (
            "injection-pulse-bank-1",
            "injection-pulse-bank-2",
        ):
            self.assertTrue(has_trace(by_id[binding_id], "fn", "0004eba2", "structure", "writes"))
            self.assertTrue(
                has_trace(by_id[binding_id], "tbl", "000129c0", "structure", "from_map")
            )
        self.assertTrue(
            has_trace(
                by_id["intake-valve-timing-bank-1"],
                "fn",
                "000bd9f0",
                "structure",
                "writes",
            )
        )
        for binding_id in (
            "ignition-timing-did-1107",
            "ignition-timing-did-1108",
            "ignition-timing-did-1109",
            "ignition-timing-did-110a",
        ):
            self.assertEqual(by_id[binding_id]["firmware_addr"], "ffff2022")
            self.assertEqual(by_id[binding_id]["rom_scope"], "exact-code")
            self.assertTrue(has_trace(by_id[binding_id], "fn", "0004df82", "structure", "writes"))
            self.assertTrue(
                has_trace(by_id[binding_id], "tbl", "000147da", "structure", "from_map")
            )
        fuel_trim_targets = {
            "short-term-fuel-trim-bank-1-did-1123": ("ffff22dc", "0005c910"),
            "short-term-fuel-trim-bank-2-did-1124": ("ffff22de", "0005c910"),
            "long-term-fuel-trim-bank-1-did-1125": ("ffff2302", "00057b26"),
            "long-term-fuel-trim-bank-2-did-1126": ("ffff2304", "00057b26"),
        }
        for binding_id, (firmware_addr, writer) in fuel_trim_targets.items():
            self.assertEqual(by_id[binding_id]["firmware_addr"], firmware_addr)
            self.assertEqual(by_id[binding_id]["rom_scope"], "exact-code")
            self.assertTrue(has_trace(by_id[binding_id], "fn", writer, "structure", "writes"))
            self.assertTrue(has_trace(by_id[binding_id], "fn", "00035856", "structure", "consumer"))
        self.assertEqual(
            {row["id"] for row in inherited if row["id"].startswith("throttle-")},
            {
                "throttle-position-sensor-1-bank-1",
                "throttle-position-sensor-2-bank-1",
                "throttle-position-sensor-1-bank-2",
                "throttle-position-sensor-2-bank-2",
                "throttle-control-motor-relay",
            },
        )


if __name__ == "__main__":
    unittest.main()
