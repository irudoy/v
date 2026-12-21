"""Unit tests for CAN Telemetry v3 transport acceptance (TRC + MLG pairing)."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from tools.logs import can_telemetry, can_telemetry_schema, raw_log, trc_to_mlg
from tools.logs import telemetry_acceptance as audit
from tools.logs import telemetry_model as model
from tools.logs import telemetry_recording as recording

EPOCH = trc_to_mlg.trace_start_epoch(SimpleNamespace(start_time="46333.5"), "Asia/Vladivostok")
HEADER = raw_log.header(EPOCH)


def _active_identity(schema_path=can_telemetry.DEFAULT_SCHEMA):
    schema = can_telemetry.load_schema(schema_path)
    return [schema["protocol_version"], schema["_crc16"]]


def write_capture(
    root,
    *,
    ticks=range(1, 33),
    mutate=None,
    schema_path=None,
    pause_after=None,
    time_scale=1.0,
    mlg_mutate=None,
    watch_session=None,
    epoch=EPOCH,
):
    """Produce a paired v3 TRC, MLG, and stock-only baseline TRC on one clock."""
    root.mkdir(parents=True, exist_ok=True)
    schema = schema_path or can_telemetry.DEFAULT_SCHEMA
    generator = model.DemoGenerator(schema_path=schema)
    if watch_session is not None:
        _ctrl, cmds = can_telemetry_schema.watch_commands(
            generator.can_id,
            watch_session.generation,
            watch_session.groups,
            divider=watch_session.divider,
        )
        for _name, payload in cmds:
            generator.control(payload)
    dashboard = model.DashboardModel(schema_path=schema, watch_session=watch_session)
    trc, mlg, baseline = (root / name for name in ("drive.trc", "drive.mlg", "baseline.trc"))
    rows, stock_rows = [HEADER], [HEADER]
    frames = []
    for index, tick in enumerate(ticks):
        time = 1.0 + index * model.BASE_TICK_SECONDS * time_scale
        if pause_after is not None and index >= pause_after:
            time += 2.0
        group = [*generator.stock_context(tick, time), *generator.group(tick, time)]
        if mutate:
            group = mutate(tick, group)
        for offset, frame in enumerate(group):
            ts = time + offset * 0.00005
            stamped = replace(
                frame,
                timestamp=ts,
                received_monotonic=ts,
            )
            frames.append(stamped)
            rows.append(raw_log.row(len(frames), ts, stamped))
            if not dashboard.is_telemetry_id(stamped.arbitration_id):
                stock_rows.append(raw_log.row(len(stock_rows), ts, stamped))
    trc.write_text("".join(rows), encoding="ascii")
    baseline.write_text("".join(stock_rows), encoding="ascii")
    writer = recording.TelemetryMlgRecorder(
        mlg, epoch, schema_path=schema, watch_session=watch_session
    )
    for frame in frames:
        assert frame.timestamp is not None
        snapshot = dashboard.process_frame(frame, now=frame.timestamp)
        if snapshot is not None:
            if mlg_mutate is not None:
                mlg_mutate(dashboard)
            writer.append(dashboard, frame.timestamp)
    writer.close()
    if watch_session is not None:
        can_telemetry.save_watch_sidecar(mlg, watch_session)
    return trc, mlg, baseline


class TelemetryAcceptanceV3Test(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def capture(self, name="sample", **kwargs):
        return write_capture(self.root / name, **kwargs)

    def qualified(self, files, **extra):
        trc, mlg, baseline = files
        return audit.audit_capture(
            trc,
            mlg,
            bitrate=500000,
            baseline=baseline,
            cadence_tolerance_ms=0.001,
            can_capture_evidence="Synthetic fixture captures CAN notifications",
            **extra,
        )

    def test_registered_v3_identity_and_paired_capture(self):
        expected = _active_identity()
        report = self.qualified(self.capture())
        self.assertEqual(report["transport_status"], "PASS")
        self.assertEqual(report["status"], "INCOMPLETE")
        self.assertEqual(report["target"]["identity"], expected)
        self.assertEqual(report["groups"]["completed"], 32)
        self.assertEqual(set(report["groups"]["frame_counts"]), set(range(9)))
        self.assertEqual(report["pairing"]["matched_snapshots"], 32)
        self.assertGreater(report["can"]["load"]["average_max_percent"], 0)
        self.assertIn(f"0x{expected[1]:04X}", audit.format_report(report))

    def test_unknown_identity_fails_and_is_reported(self):
        expected = _active_identity()

        def mutate(_tick, frames):
            result = []
            for frame in frames:
                data = bytearray(frame.data)
                if frame.arbitration_id == 0x6F8:
                    data[1:3] = bytes(2)
                result.append(replace(frame, data=bytes(data)))
            return result

        report = self.qualified(self.capture(mutate=mutate))
        self.assertEqual(report["identity"]["observed"][0]["identity"], [expected[0], 0])
        self.assertGreater(report["groups"]["schema_mismatches"], 0)
        self.assertEqual(report["status"], "FAIL")

    def test_missing_frame_fails_transport(self):
        def drop(tick, frames):
            return frames if tick != 10 else [f for f in frames if f.arbitration_id != 0x6F1]

        report = self.qualified(self.capture(mutate=drop))
        self.assertGreater(report["groups"]["incomplete_groups"], 0)
        self.assertEqual(report["transport_status"], "FAIL")
        self.assertEqual(report["status"], "FAIL")

    def test_ecu_overrun_increment_fails_transport(self):
        def bump(tick, frames):
            result = []
            for frame in frames:
                data = bytearray(frame.data)
                if frame.arbitration_id == 0x6F8 and tick >= 16:
                    data[4] = 1
                result.append(replace(frame, data=bytes(data)))
            return result

        report = self.qualified(self.capture(mutate=bump))
        self.assertEqual(report["transport_status"], "FAIL")
        self.assertEqual(report["health_counters"]["status"], "FAIL")

    def test_mlg_value_mismatch_fails_pairing(self):
        def tamper(dashboard):
            if dashboard.raw.get("seq8") == 15:
                dashboard.raw["bfs_raw"] = (dashboard.raw["bfs_raw"] + 1) & 0xFFFF

        report = self.qualified(self.capture(mlg_mutate=tamper))
        self.assertEqual(report["pairing"]["status"], "FAIL")
        self.assertGreater(report["pairing"]["value_mismatches"], 0)
        self.assertEqual(report["status"], "FAIL")

    def test_pause_bridge_records_pass_pairing(self):
        report = self.qualified(self.capture(pause_after=15))
        self.assertEqual(report["pairing"]["status"], "PASS")
        self.assertGreater(report["pairing"]["bridge_records"], 0)
        self.assertEqual(report["pairing"]["matched_snapshots"], 32)

    def test_dynamic_watch_sidecar_pairs_watch_channels(self):
        specs = (
            can_telemetry_schema.WatchSlotSpec("rl_control_error", 0xFFFF6102, 2, True),
            can_telemetry_schema.WatchSlotSpec("rl_law_output", 0xFFFF6104, 2, False),
        )
        session = can_telemetry.WatchSession(generation=1, divider=1, groups=(specs,))
        report = self.qualified(self.capture("watch", watch_session=session))
        self.assertEqual(report["transport_status"], "PASS")
        self.assertEqual(report["pairing"]["status"], "PASS")
        self.assertIn("watch:rl_control_error", report["pairing"]["compared_channels"])
        self.assertIn("watch:rl_law_output", report["pairing"]["compared_channels"])
        self.assertEqual(report["groups"]["unknown_watch_frames"], 0)

    def test_cli_outputs_json_and_text(self):
        trc, mlg, baseline = self.capture()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = audit.main(
                [
                    str(trc),
                    str(mlg),
                    "--bitrate",
                    "500000",
                    "--baseline",
                    str(baseline),
                    "--cadence-tolerance-ms",
                    "0.001",
                    "--can-capture-evidence",
                    "Synthetic fixture",
                    "--json",
                ]
            )
        self.assertEqual(rc, 2)
        parsed = json.loads(out.getvalue())
        self.assertEqual(parsed["transport_status"], "PASS")


if __name__ == "__main__":
    unittest.main()
