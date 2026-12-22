"""Unit tests for CAN Telemetry v3 Multi-ID host decoder, CRC-16, and Dynamic Watch."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from patches.can_telemetry import can_telemetry_profile
from tools.logs import can_telemetry, can_telemetry_schema


def build_tick_frames(
    seq8: int,
    *,
    base_can_id: int = 0x6F0,
    overrides: dict[str, int] | None = None,
    watch_frame: bytes | None = None,
    health_valid: bool = True,
) -> list[tuple[int, bytes]]:
    """Build one v3 Multi-ID tick's exact wire frames for ``seq8``."""
    manifest = can_telemetry_profile.load_manifest()
    schema = can_telemetry.load_schema()
    phase = seq8 & 7
    due = schema["_phase_frames"][phase]
    overrides = dict(overrides or {})
    frames: list[tuple[int, bytes]] = []
    for idx in due:
        payload = bytearray(8)
        if idx == 0:
            payload[0] = seq8 & 0xFF
        for field in schema["_fields_by_frame"][idx]:
            name = field["name"]
            if name == "seq8":
                continue
            if name in overrides:
                val = overrides[name]
            elif name == "protocol_version":
                val = manifest.protocol_version
            elif name == "schema_crc16":
                val = manifest.schema_crc16 ^ (1 if not health_valid else 0)
            else:
                val = (idx * 17 + field["offset"] + 1) & ((1 << (8 * field["width"])) - 1)
                if field["signed"] and val >= (1 << (8 * field["width"] - 1)):
                    val = 0
            offset = field["offset"]
            width = field["width"]
            payload[offset : offset + width] = int(val).to_bytes(
                width, "big", signed=field["signed"]
            )
        frames.append((base_can_id + idx, bytes(payload)))
    if watch_frame is not None:
        # Insert 0x6F9 before the tick's terminator frame (same wire order as firmware).
        frames.insert(
            -1, (base_can_id + can_telemetry_schema.WATCH_FRAME_OFFSET, bytes(watch_frame))
        )
    return frames


def feed_tick(decoder: can_telemetry.Decoder, frames, timestamp=None):
    snapshot = None
    for can_id, payload in frames:
        result = decoder.feed(can_id, payload, timestamp)
        if result is not None:
            snapshot = result
    return snapshot


TICK_SECONDS = 0.01024
QUEUE_DELAYS = (0.0, 0.004, 0.001, 0.007, 0.002)


def stream_times(count, pauses=None, stalls=()):
    pauses = pauses or {}
    ticks = list(range(1, count + 1))
    stopped = 0.0
    times = []
    for index, tick in enumerate(ticks):
        stopped += pauses.get(tick, 0.0)
        times.append(tick * TICK_SECONDS + stopped + QUEUE_DELAYS[index % 5])
    for index, length in stalls:
        for held in range(index, index + length):
            times[held] = times[index + length]
    return ticks, times


class CanTelemetryV3DecoderTest(unittest.TestCase):
    def test_schema_crc_rejects_a_changed_wire_contract(self):
        document = json.loads(can_telemetry.DEFAULT_SCHEMA.read_text(encoding="utf-8"))
        document["fields"][0]["signed"] = not document["fields"][0]["signed"]
        with tempfile.TemporaryDirectory() as directory:
            schema_path = Path(directory) / "changed-schema.json"
            schema_path.write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaisesRegex(can_telemetry.DecodeError, "does not match"):
                can_telemetry.Decoder(0x6F0, schema_path)

    def test_schema_crc_accepts_restated_names_and_scales(self):
        document = json.loads(can_telemetry.DEFAULT_SCHEMA.read_text(encoding="utf-8"))
        field = next(f for f in document["fields"] if f["frame"] == 0 and f["offset"] > 0)
        field["name"] = "restated_" + field["name"]
        field["scale"] = "raw count"
        for key in ("conversion", "candidate", "unit", "values", "bits", "field", "dashboard"):
            field.pop(key, None)
        field.update(can_telemetry_schema.scale_terms("raw count"))
        with tempfile.TemporaryDirectory() as directory:
            schema_path = Path(directory) / "restated-schema.json"
            schema_path.write_text(json.dumps(document), encoding="utf-8")
            decoder = can_telemetry.Decoder(0x6F0, schema_path)
        self.assertEqual(
            decoder.schema["_crc16"],
            can_telemetry.Decoder(0x6F0).schema["_crc16"],
        )

    def test_eight_phase_schedule_and_health_verification(self):
        decoder = can_telemetry.Decoder(0x6F0)
        self.assertFalse(decoder.schema_verified)
        self.assertEqual(len(decoder.data_can_ids), 10)
        self.assertEqual(decoder.data_can_ids[0], 0x6F0)
        self.assertEqual(decoder.data_can_ids[-1], 0x6F9)

        seen_frames = set()
        for seq8 in range(8):
            tick_frames = build_tick_frames(seq8)
            for can_id, _ in tick_frames:
                seen_frames.add(can_id - 0x6F0)
            snap = feed_tick(decoder, tick_frames, timestamp=seq8 * TICK_SECONDS)
            self.assertIsNotNone(snap)
            self.assertEqual(snap.seq8, seq8)
            self.assertEqual(snap.phase, seq8 & 7)
            if seq8 < 7:
                self.assertFalse(snap.schema_verified)
            else:
                self.assertTrue(snap.schema_verified)
                self.assertEqual(snap.fields["protocol_version"], 3)
                self.assertEqual(snap.fields["schema_crc16"], decoder.schema["_crc16"])

        self.assertEqual(seen_frames, set(range(9)))
        self.assertTrue(decoder.schema_verified)
        self.assertEqual(decoder.incomplete_groups, 0)
        self.assertEqual(decoder.malformed_frames, 0)
        self.assertEqual(decoder.schema_mismatches, 0)

    def test_health_mismatch_is_rejected_and_counted(self):
        decoder = can_telemetry.Decoder(0x6F0)
        snap = feed_tick(decoder, build_tick_frames(7, health_valid=False), timestamp=0.1)
        self.assertIsNone(snap)
        self.assertFalse(decoder.schema_verified)
        self.assertEqual(decoder.schema_mismatches, 1)
        self.assertIsNotNone(decoder.reported_identity)
        self.assertNotEqual(decoder.reported_identity, decoder.expected_identity)

    def test_custom_base_can_id_and_unrelated_frames(self):
        decoder = can_telemetry.Decoder(0x6B0)
        # Unrelated frames are ignored cleanly.
        self.assertIsNone(decoder.feed(0x180, bytes(8), 0.0))
        self.assertIsNone(decoder.feed(0x6F0, bytes(8), 0.0))
        snap = feed_tick(decoder, build_tick_frames(7, base_can_id=0x6B0), timestamp=0.1)
        self.assertIsNotNone(snap)
        self.assertTrue(snap.schema_verified)

    def test_incomplete_reordered_and_short_frames_fail_closed(self):
        decoder = can_telemetry.Decoder(0x6F0)
        # Frame before any frame 0 is ignored during initial sync.
        self.assertIsNone(decoder.feed(0x6F1, bytes(8), 0.0))
        self.assertEqual(decoder.malformed_frames, 0)

        # Short DLC on frame 0 increments malformed.
        self.assertIsNone(decoder.feed(0x6F0, bytes(7), 0.01))
        self.assertEqual(decoder.malformed_frames, 1)

        # Missing intermediate frame causes incomplete group on terminator.
        full = build_tick_frames(0)
        self.assertIsNone(decoder.feed(full[0][0], full[0][1], 0.02))
        self.assertIsNone(decoder.feed(full[-1][0], full[-1][1], 0.021))
        self.assertEqual(decoder.incomplete_groups, 1)

        # Unexpected frame for phase (0x6F8 only belongs in phase 7) is malformed.
        phase1 = build_tick_frames(1)
        self.assertIsNone(decoder.feed(phase1[0][0], phase1[0][1], 0.03))
        self.assertIsNone(decoder.feed(0x6F8, bytes(8), 0.031))
        self.assertEqual(decoder.malformed_frames, 2)

    def test_tick_step_rollover_restart_and_stale(self):
        # 8-bit forward rollover 255 -> 0
        self.assertIs(can_telemetry.tick_step(255, 0, 0.01), can_telemetry.TickStep.FORWARD)
        self.assertIs(can_telemetry.tick_step(250, 2, 0.08), can_telemetry.TickStep.FORWARD)
        # Stale / duplicate within window
        self.assertIs(can_telemetry.tick_step(50, 50, 0.01), can_telemetry.TickStep.STALE)
        self.assertIs(can_telemetry.tick_step(100, 95, 0.01), can_telemetry.TickStep.STALE)
        # Producer restart: low seq8 after mid seq8 (delta >= 0x80) or long pause
        self.assertIs(can_telemetry.tick_step(100, 1, 0.01), can_telemetry.TickStep.RESTART)
        self.assertIs(can_telemetry.tick_step(50, 50, 1.0), can_telemetry.TickStep.RESTART)
        self.assertIs(can_telemetry.tick_step(100, 95, 1.0), can_telemetry.TickStep.RESTART)

    def test_decoder_unwraps_seq8_across_rollover_and_restart(self):
        decoder = can_telemetry.Decoder(0x6F0)
        snaps = []
        for idx, seq8 in enumerate((254, 255, 0, 1)):
            snaps.append(feed_tick(decoder, build_tick_frames(seq8), timestamp=idx * TICK_SECONDS))
        self.assertEqual([s.unwrapped_tick for s in snaps], [254, 255, 256, 257])
        self.assertEqual([s.run for s in snaps], [0, 0, 0, 0])

        # Jump back to seq8=1 after seq8=100 (delta=157 >= 128) -> producer restart opens run 1.
        for seq8 in range(2, 101):
            feed_tick(decoder, build_tick_frames(seq8), timestamp=(seq8 + 4) * TICK_SECONDS)
        restarted = feed_tick(decoder, build_tick_frames(1), timestamp=106 * TICK_SECONDS)
        self.assertIsNotNone(restarted)
        self.assertEqual(restarted.run, 1)
        self.assertEqual(restarted.unwrapped_tick, 1)
        self.assertEqual(decoder.producer_restarts, 1)

    def test_stream_pauses_separate_pauses_from_host_stalls(self):
        ticks, times = stream_times(300, pauses={150: 1.5}, stalls=[(40, 15)])
        pauses = can_telemetry.stream_pauses(ticks, times, TICK_SECONDS)
        nonzero = [(ticks[i], p) for i, p in enumerate(pauses) if p > 0]
        self.assertEqual(len(nonzero), 1)
        self.assertEqual(nonzero[0][0], 150)
        self.assertAlmostEqual(nonzero[0][1], 1.5, delta=0.05)


class DynamicWatchAndControlTest(unittest.TestCase):
    def test_control_crc16_and_static_commands(self):
        schema = can_telemetry.load_schema()
        for name in ("start", "stop", "autostart_off", "autostart_on", "watch_clear"):
            ctrl_id, payload = can_telemetry_schema.control_frame(schema, 0x6F0, name)
            self.assertEqual(ctrl_id, 0x6FF)
            self.assertEqual(len(payload), 8)
            self.assertTrue(can_telemetry_schema.verify_control_payload(payload))
            bad = bytearray(payload)
            bad[7] ^= 1
            self.assertFalse(can_telemetry_schema.verify_control_payload(bytes(bad)))
        with self.assertRaises(ValueError):
            can_telemetry_schema.control_frame(schema, 0x6F1, "start")

    def test_pack_watch_slots_commands_and_roundtrip_decode(self):
        specs = (
            can_telemetry_schema.WatchSlotSpec("w_u32", 0xFFFF3000, 4, False),
            can_telemetry_schema.WatchSlotSpec("w_u16", 0xFFFF3004, 2, False),
            can_telemetry_schema.WatchSlotSpec("w_s8", 0xFFFF3006, 1, True),
            can_telemetry_schema.WatchSlotSpec("w_g1", 0xFFFF3008, 2, False),
        )
        groups = can_telemetry_schema.pack_watch_slots(specs)
        self.assertEqual(len(groups), 2)
        self.assertEqual(sum(s.width for s in groups[0]), 7)
        self.assertEqual(sum(s.width for s in groups[1]), 2)

        ctrl_id, commands = can_telemetry_schema.watch_commands(0x6F0, 5, groups, divider=2)
        self.assertEqual(ctrl_id, 0x6FF)
        self.assertEqual(len(commands), len(specs) + 1)
        for _label, payload in commands:
            self.assertTrue(can_telemetry_schema.verify_control_payload(payload))
        self.assertEqual(commands[-1][1][0], can_telemetry_schema.OPCODE_WATCH_COMMIT)

        session = can_telemetry.WatchSession(generation=5, divider=2, groups=groups)
        decoder = can_telemetry.Decoder(0x6F0, watch_session=session)
        g0_wire = (
            bytes([0x05])
            + (0x11223344).to_bytes(4, "big")
            + (0x5566).to_bytes(2, "big")
            + bytes([0xFE])
        )
        g1_wire = bytes([0x45]) + (0xAABB).to_bytes(2, "big") + bytes(5)

        s0 = feed_tick(decoder, build_tick_frames(0, watch_frame=g0_wire), timestamp=0.0)
        s1 = feed_tick(decoder, build_tick_frames(1, watch_frame=g1_wire), timestamp=0.01)
        self.assertEqual(s0.watch_fields, {"w_u32": 0x11223344, "w_g1": 0x5566, "w_s8": -2})
        self.assertEqual(s1.watch_fields, {"w_u16": 0xAABB})
        self.assertEqual(decoder.unknown_watch_frames, 0)

        # Wrong generation increments unknown_watch_frames without failing core tick.
        wrong_gen = bytes([0x06]) + bytes(7)
        s2 = feed_tick(decoder, build_tick_frames(2, watch_frame=wrong_gen), timestamp=0.02)
        self.assertIsNotNone(s2)
        self.assertEqual(s2.watch_fields, {})
        self.assertEqual(decoder.unknown_watch_frames, 1)

    def test_watch_sidecar_roundtrip(self):
        specs = (
            can_telemetry_schema.WatchSlotSpec(
                "rl_control_error", 0xFFFF6102, 2, True, scale="raw count", label="RL error"
            ),
        )
        session = can_telemetry.WatchSession(generation=3, divider=1, groups=(specs,))
        with tempfile.TemporaryDirectory() as directory:
            capture = Path(directory) / "drive.trc"
            capture.write_text("", encoding="ascii")
            sidecar = can_telemetry.save_watch_sidecar(capture, session)
            self.assertTrue(sidecar.is_file())
            loaded = can_telemetry.load_watch_sidecar(capture)
            self.assertEqual(loaded, session)

    def test_watch_pack_rejects_unaligned_and_overflow(self):
        with self.assertRaises(ValueError):
            can_telemetry_schema.pack_watch_slots(
                (can_telemetry_schema.WatchSlotSpec("bad", 0xFFFF3001, 2, False),)
            )
        too_many = tuple(
            can_telemetry_schema.WatchSlotSpec(f"w{i}", 0xFFFF3000 + i * 4, 4, False)
            for i in range(8)
        )
        with self.assertRaises(ValueError):
            can_telemetry_schema.pack_watch_slots(too_many)

    def test_cli_decodes_candump_lines(self):
        lines = []
        for seq8 in range(8):
            for can_id, payload in build_tick_frames(seq8):
                lines.append(f"  can0  {can_id:03X}#{payload.hex().upper()}")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "stream.log"
            path.write_text("\n".join(lines) + "\n", encoding="ascii")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = can_telemetry.main([str(path)])
        self.assertEqual(rc, 0)
        decoded = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(decoded), 8)
        self.assertTrue(decoded[-1]["schema_verified"])

    def test_total_fuel_trim_uses_v3_zero_centered_schema(self):
        from tools.logs import telemetry_model as tm

        model = tm.DashboardModel()
        # Drive a full 8-tick cycle so schema identity (frame 8) and
        # STFT/LTFT (frames 6 & 7) decode.
        # 0x6400 = 25600 -> 25600/256 - 100 = 0.0% (nominal zero correction).
        # 0x6700 = 26368 -> +3.0%; 0x66CC = 26316 -> +2.796875%.
        # 0x6500 = 25856 -> +1.0%; 0x65B3 = 26035 -> +1.69921875%.
        f8_ident = (3, 0x94E7, 0x20, 0, 0, 0, 0)

        def feed_cycle(stft1_raw, stft2_raw, ltft1_raw, ltft2_raw, base_tick):
            import struct

            for t in range(8):
                seq8 = (base_tick + t) & 0xFF
                phase = seq8 & 7
                frames = {
                    0: struct.pack(">BHHBBB", seq8, 0, 0, 0, 0, 0),
                    1: bytes(8),
                    2: bytes(8),
                    3: bytes(8),
                    4: bytes(8),
                    5: bytes(8),
                    6: struct.pack(">HHHH", 0, 0, stft1_raw, stft2_raw),
                    7: struct.pack(">BBBBHH", 0x50, 0x50, 0xAA, 0, ltft1_raw, ltft2_raw),
                    8: struct.pack(">BHBBBBB", *f8_ident),
                }
                ts = (base_tick + t) * 0.01
                for offset in model.decoder._phase_frames[phase]:
                    model.process_frame_raw(0x6F0 + offset, frames[offset], ts, False, ts)

        feed_cycle(0x6400, 0x6400, 0x6400, 0x6400, 0)
        feed_cycle(0x6400, 0x6400, 0x6400, 0x6400, 8)
        self.assertTrue(model.schema_verified)
        stft_b1 = model.engineering["stft_b1"]
        ltft_b1 = model.engineering["ltft_b1"]
        assert isinstance(stft_b1, float)
        assert isinstance(ltft_b1, float)
        self.assertAlmostEqual(stft_b1, 0.0, places=4)
        self.assertAlmostEqual(ltft_b1, 0.0, places=4)
        assert model.total_fuel_trim_b1_pct is not None
        assert model.total_fuel_trim_b2_pct is not None
        self.assertAlmostEqual(model.total_fuel_trim_b1_pct, 0.0, places=4)
        self.assertAlmostEqual(model.total_fuel_trim_b2_pct, 0.0, places=4)
        derived_nom = model.derived_values()
        self.assertAlmostEqual(derived_nom["total_fuel_trim_b1_pct"], 0.0, places=4)
        self.assertAlmostEqual(derived_nom["total_fuel_trim_b2_pct"], 0.0, places=4)

        feed_cycle(0x6700, 0x6500, 0x66CC, 0x65B3, 16)
        assert model.total_fuel_trim_b1_pct is not None
        assert model.total_fuel_trim_b2_pct is not None
        self.assertAlmostEqual(
            model.total_fuel_trim_b1_pct, 3.0 + (0x66CC / 256.0 - 100.0), places=4
        )
        self.assertAlmostEqual(
            model.total_fuel_trim_b2_pct, 1.0 + (0x65B3 / 256.0 - 100.0), places=4
        )
        derived_pos = model.derived_values()
        self.assertAlmostEqual(
            derived_pos["total_fuel_trim_b1_pct"], model.total_fuel_trim_b1_pct, places=4
        )
        self.assertAlmostEqual(
            derived_pos["total_fuel_trim_b2_pct"], model.total_fuel_trim_b2_pct, places=4
        )


if __name__ == "__main__":
    unittest.main()
