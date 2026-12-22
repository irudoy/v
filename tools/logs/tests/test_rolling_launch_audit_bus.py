"""Veto geometry, endpoint calibration, demo recording, bus join, and release timing tests."""

import contextlib
import io
import json
import statistics
import struct
import tempfile
import unittest
from dataclasses import replace
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from patches import build_rom, rom_checksums, runtime_endpoints, runtime_targets
from patches.launch_control import launch_control as model
from patches.tests import rolling_endpoint_images as endpoint_images
from tools.logs import can_telemetry, can_telemetry_schema, raw_log
from tools.logs import rolling_launch_audit as audit
from tools.logs import telemetry_model as dashboard
from tools.logs.tests.rolling_launch_audit_helpers import (
    CALIBRATION,
    DWELL,
    HISTORICAL,
    KINDS,
    MODEL_CALIBRATION,
    RL6_ACTUATION,
    RL6_INPUTS,
    RL6_LAW,
    RPM,
    SPEED_SETTINGS,
    SPEEDS,
    TRIM_CALIBRATION,
    TRIM_TABLE,
    active_indices,
    changed,
    configure,
    current_calibration,
    historical_calibration,
    launch_law,
    launch_law_integrator,
    run_main,
    simulate,
    speed_run,
)


class VetoTest(unittest.TestCase):
    """The reset arming of cylinder n + 1 against the spark of cylinder n."""

    def test_the_reset_arming_lies_one_decade_before_its_edge(self):
        for command in range(40, 140):
            with self.subTest(command=command):
                arming = audit.reset_arming(command)
                self.assertEqual(arming, 10 * (command // 10 - 1))
                self.assertTrue(10 <= command - arming <= 19)

    def test_the_tooth_gap_moves_the_arming_earlier(self):
        cases = {
            0: 0,
            15: 0,
            20: 0,
            39: 0,
            140: 120,
            150: 120,
            159: 120,
            160: 150,
            170: 160,
            255: 240,
        }
        for command, arming in cases.items():
            with self.subTest(command=command):
                self.assertEqual(audit.reset_arming(command), arming)
        for command in (-1, 256):
            with self.subTest(command=command), self.assertRaises(ValueError):
                audit.reset_arming(command)

    def test_the_margin_orders_the_flashed_and_the_shared_command(self):
        # The flashed adapter of #101 passes the stock command 81 to the
        # reset builder while the spark moves to 101.
        self.assertEqual(audit.veto_margin(81, 81, 88), 19)
        self.assertEqual(audit.veto_margin(101, 81, 88), -1)
        self.assertEqual(audit.veto_margin(101, 81, 94), -11)
        # The shared command moves the reset edge with the spark.
        self.assertEqual(audit.veto_margin(101, 101, 88), 19)
        # The gap arms the reset of command 120 at dwell 90 on the tooth 7
        # of the next event, coincident with the spark.
        self.assertEqual(audit.veto_margin(120, 120, 90), 0)
        self.assertEqual(audit.veto_margin(119, 119, 90), 1)
        # Under the shared command 110 a dwell above 110 arms first.
        self.assertEqual(audit.veto_margin(110, 110, 110), 0)
        self.assertEqual(audit.veto_margin(110, 110, 111), -10)

    def test_the_inputs_configuration_checks_every_snapshot(self):
        for name, (simulation, settings, _kind) in KINDS.items():
            with self.subTest(name):
                samples = configure(simulation(), *RL6_INPUTS)
                (run,) = audit.audit_hold(samples, settings)
                veto = run.veto
                assert veto is not None
                active = run.end_tick - run.start_tick + 1
                self.assertTrue(veto.shared_command)
                self.assertEqual((veto.active_ticks, veto.covered_ticks), (active, active))
                self.assertEqual(veto.on_time, active)
                self.assertEqual(veto.classified, 0)
                self.assertEqual(veto.classified_share, 0)
                self.assertIsNone(veto.classified_rpm)
                self.assertIsNone(veto.requests)
                assert veto.minimum is not None
                self.assertEqual(veto.minimum.dwell, DWELL)
        (run,) = audit.audit_hold(configure(speed_run(), *RL6_INPUTS), SPEED_SETTINGS)
        # The trim of 20 takes the stock command 90 to 110: the reset edge
        # 142 arms on the tooth at 120, ten degrees after the spark.
        assert run.veto is not None
        point = run.veto.minimum
        assert point is not None
        self.assertEqual((point.margin, point.primary, point.stock), (10, 110, 90))
        self.assertEqual(point.rpm_raw, RPM)

    def test_a_dwell_one_tick_away_pairs_with_both_groups(self):
        samples = configure(speed_run(), *RL6_INPUTS)
        active = active_indices(samples)
        group0 = next(i for i in active[2:-2] if samples[i].dwell is not None)
        late = changed(samples, group0, dwell=112)
        (run,) = audit.audit_hold(late, SPEED_SETTINGS)
        assert run.veto is not None
        assert run.veto.minimum is not None
        self.assertEqual(run.veto.late, 3)
        self.assertEqual(run.veto.classified, 3)
        self.assertEqual(
            run.veto.classified_ticks,
            {samples[index].tick for index in (group0 - 1, group0, group0 + 1)},
        )
        self.assertEqual(run.veto.classified_rpm, (RPM, RPM))
        self.assertEqual(run.veto.minimum.margin, -10)
        self.assertEqual(run.failures, ())
        coincident = [replace(s, dwell=105) if s.dwell is not None else s for s in samples]
        (run,) = audit.audit_hold(coincident, SPEED_SETTINGS)
        assert run.veto is not None
        self.assertEqual(run.veto.coincident, run.veto.covered_ticks)
        self.assertEqual(run.veto.classified, run.veto.covered_ticks)
        self.assertEqual(run.veto.classified_share, 1)

    def test_a_snapshot_without_its_geometry_is_missing(self):
        samples = configure(speed_run(), *RL6_INPUTS)
        active = active_indices(samples)
        group1 = next(i for i in active[2:-2] if samples[i].effective_command is not None)
        (run,) = audit.audit_hold(changed(samples, group1, effective_command=None), SPEED_SETTINGS)
        assert run.veto is not None
        self.assertEqual(run.veto.missing, 1)
        # A missing pair is a coverage gap: it leaves the share of the placed
        # snapshots and the verdict of the run.
        self.assertEqual(run.veto.classified, 0)
        self.assertEqual(run.veto.classified_share, 0)
        self.assertEqual(run.failures, ())

    def test_coverage_counts_the_snapshots_of_the_inputs_configuration(self):
        simulated = speed_run()
        active = active_indices(simulated)
        middle = active[len(active) // 2]
        samples = (
            configure(simulated, *RL6_LAW)[:middle] + configure(simulated, *RL6_INPUTS)[middle:]
        )
        (run,) = audit.audit_hold(samples, SPEED_SETTINGS)
        assert run.veto is not None
        self.assertEqual(run.veto.covered_ticks, active[-1] - middle + 1)
        self.assertEqual(run.veto.active_ticks, len(active))
        self.assertEqual(run.veto.classified, 0)
        (run,) = audit.audit_hold(configure(simulated, *RL6_LAW), SPEED_SETTINGS)
        assert run.veto is not None
        self.assertEqual(run.veto.covered_ticks, 0)
        self.assertIsNone(run.veto.classified_share)

    def test_observe_mode_has_no_veto(self):
        observe = replace(SPEED_SETTINGS, hold=False)
        samples = configure(speed_run(), *RL6_INPUTS)
        (run,) = audit.audit_hold(samples, observe)
        self.assertIsNone(run.veto)

    def test_a_historical_endpoint_resets_from_the_stock_command(self):
        trimmed = historical_calibration(
            slots=(audit.HoldSlot(3, 20, 120, 824),) * model.SLOT_COUNT
        )
        cases = {"on_time": 60, "coincident": 88, "late": 94}
        for name, dwell in cases.items():
            for configuration in (launch_law, launch_law_integrator):
                with self.subTest(name, configuration=configuration.__name__):
                    samples = configuration(simulate(SPEEDS, dwell=dwell))
                    (run,) = audit.audit_hold(samples, trimmed)
                    veto = run.veto
                    assert veto is not None
                    assert veto.minimum is not None
                    assert veto.requests is not None
                    self.assertFalse(veto.shared_command)
                    self.assertEqual(getattr(veto, name), veto.covered_ticks)
                    self.assertEqual(veto.covered_ticks, veto.active_ticks)
                    self.assertEqual(veto.minimum.stock, 90)
                    self.assertEqual(veto.minimum.primary, 110)
                    self.assertEqual(sum(veto.requests.values()), run.requested_cuts)
                    self.assertEqual(veto.requests[name], run.requested_cuts)

    def test_the_current_classification_is_a_report(self):
        status, output = run_main(configure(speed_run(), *RL6_INPUTS), SPEED_SETTINGS)
        self.assertEqual(status, 0, output)
        self.assertIn("id5 coverage=14/14 classified=0 share=0.000", output)
        late = [replace(s, dwell=112) for s in configure(speed_run(), *RL6_INPUTS)]
        status, output = run_main(late, SPEED_SETTINGS)
        self.assertEqual(status, 0, output)
        self.assertIn("id5 coverage=14/14 classified=14 share=1.000 rpm=4000.0..4000.0", output)
        status, output = run_main(configure(speed_run(), *RL6_LAW), SPEED_SETTINGS)
        self.assertEqual(status, 0, output)
        self.assertIn("id5 coverage gap: no ACTIVE snapshot of configuration 5", output)
        # The counter bounds of configuration 4 remain the verdict.
        samples = configure(speed_run(), *RL6_ACTUATION)
        chain = [
            index for index in active_indices(samples) if samples[index].consumed_q_sum is not None
        ]
        extra = [
            replace(s, cut_requests=(s.cut_requests + 6) & 0xFF)
            if s.cut_requests is not None and index >= chain[2]
            else s
            for index, s in enumerate(samples)
        ]
        self.assertEqual(run_main(extra, SPEED_SETTINGS)[0], 1)
        # The stock reset command of a historical endpoint is reported alone.
        status, output = run_main(launch_law(simulate(SPEEDS, dwell=112)), HISTORICAL)
        self.assertEqual(status, 0, output)
        self.assertIn("veto=FAIL (historical stock reset command, informational)", output)

    def test_the_regulation_compares_the_classified_and_the_other_snapshots(self):
        for name, (simulation, settings, kind) in KINDS.items():
            with self.subTest(name):
                samples = configure(simulation(), *RL6_INPUTS)
                active = active_indices(samples)
                later = set(active[len(active) // 2 :])
                samples = [
                    replace(s, dwell=112) if index in later and s.dwell is not None else s
                    for index, s in enumerate(samples)
                ]
                (run,) = audit.audit_hold(samples, settings)
                self.assertEqual(run.failures, ())
                assert run.veto is not None
                classified = run.veto.classified_ticks
                self.assertTrue(classified)
                rpm = kind == model.Branch.STATIONARY
                target = (
                    settings.slot(0).stationary_rpm_native
                    if rpm
                    else next(
                        samples[index].selected_target
                        for index in active
                        if samples[index].selected_target is not None
                    )
                )

                def errors(members, *, rpm=rpm, target=target):
                    values = (
                        [s.rpm_raw - target for s in members]
                        if rpm
                        else [
                            s.speed_sample - target for s in members if s.speed_sample is not None
                        ]
                    )
                    return min(values), statistics.fmean(values), max(values)

                members = [samples[index] for index in active]
                inside = [s for s in members if s.tick in classified]
                outside = [s for s in members if s.tick not in classified]
                regulation = run.regulation
                assert regulation is not None
                self.assertEqual(regulation["classified"].ticks, len(inside))
                self.assertEqual(regulation["other"].ticks, len(outside))
                for key, group in (("classified", inside), ("other", outside)):
                    expected = errors(group)
                    reg_error = regulation[key].error
                    assert reg_error is not None
                    for actual, wanted in zip(reg_error, expected, strict=True):
                        self.assertAlmostEqual(actual, wanted)
                    # Configuration 5 publishes no q.
                    self.assertIsNone(regulation[key].q)
                status, output = run_main(samples, settings)
                self.assertEqual(status, 0, output)
                self.assertIn("regulation classified ticks=", output)
                self.assertIn("rpm_error=" if rpm else "speed_error=", output)
        # A published control error and a published q enter the other class.
        for configuration in (RL6_LAW, RL6_ACTUATION):
            samples = configure(speed_run(), *configuration)
            (run,) = audit.audit_hold(samples, SPEED_SETTINGS)
            assert run.regulation is not None
            other = run.regulation["other"]
            members = [samples[index] for index in active_indices(samples)]
            self.assertEqual(run.regulation["classified"].ticks, 0)
            self.assertEqual(other.ticks, len(members))
            control_errors = [s.control_error for s in members if s.control_error is not None]
            fractions = [s.cut_fraction for s in members if s.cut_fraction is not None]
            if control_errors:
                self.assertEqual(
                    other.error,
                    (min(control_errors), statistics.fmean(control_errors), max(control_errors)),
                )
            if fractions:
                self.assertEqual(
                    other.q, (min(fractions), statistics.fmean(fractions), max(fractions))
                )
            else:
                self.assertIsNone(other.q)

    def test_a_historical_run_has_no_regulation_report(self):
        (run,) = audit.audit_hold(launch_law(simulate(SPEEDS)), HISTORICAL)
        self.assertIsNone(run.regulation)

    def test_the_speed_regulation_prefers_speed_sample_over_meter_offset(self):
        samples = [
            replace(s, speed_kmh=s.speed_kmh + 2.0) if s.speed_kmh is not None else s
            for s in configure(speed_run(), *RL6_INPUTS)
        ]
        (run,) = audit.audit_hold(samples, SPEED_SETTINGS)
        self.assertEqual(run.failures, ())
        active = [samples[index] for index in active_indices(samples)]
        target = next(s.selected_target for s in active if s.selected_target is not None)
        expected = [s.speed_sample - target for s in active if s.speed_sample is not None]
        assert run.regulation is not None
        self.assertEqual(
            run.regulation["other"].error,
            (min(expected), statistics.fmean(expected), max(expected)),
        )


# The endpoints of the flashed hold images: one integral gain for every map,
# and per-map slots with the fixed ignition trim.
FLASHED_ENDPOINTS = ("schema-4-uniform-gain", "schema-5-fixed-trim")


def endpoint_record(key, slots=None, **head):
    """The fixture record of a flashed endpoint with changed head fields
    and, by slot index, changed map slots."""
    schema = runtime_endpoints.historical_endpoint(key).configuration_schema_version
    layout = runtime_endpoints.SPEED_HOLD_SCHEMA_FORMATS[schema]
    values = list(struct.unpack(layout, endpoint_images.record(key)))
    for name, value in head.items():
        values[runtime_endpoints.SPEED_HOLD_HEAD_FIELDS.index(name)] = value
    width = len(runtime_endpoints.SPEED_HOLD_SLOT_FIELDS)
    for index, slot in (slots or {}).items():
        start = len(runtime_endpoints.SPEED_HOLD_HEAD_FIELDS) + width * index
        values[start : start + width] = slot
    return struct.pack(layout, *values)


@cache
def endpoint_image(key):
    """The current JK08A build with a flashed endpoint in place of the
    current Rolling Launch layer."""
    target = runtime_targets.load_runtime_target("JK08A")
    built = build_rom.build_image(target.stock_image.data, source_name="JK08A stock").data
    source = endpoint_images.with_endpoint(target, built, key, endpoint_images.record(key))
    return bytes(rom_checksums.recalculate(bytearray(source), target.checksum_layout))


class EndpointCalibrationTest(unittest.TestCase):
    def test_the_current_record_holds_its_slots_and_table(self):
        calibration = current_calibration(TRIM_CALIBRATION, TRIM_TABLE)
        self.assertEqual(calibration.endpoint, "current")
        self.assertEqual(calibration.schema, model.CONFIG_SCHEMA_VERSION)
        self.assertTrue(calibration.hold)
        self.assertEqual(calibration.slots, TRIM_CALIBRATION.slots)
        self.assertEqual(calibration.table, TRIM_TABLE)
        self.assertEqual(calibration.speed_frame_age_limit, TRIM_CALIBRATION.speed_frame_age_limit)

    def test_a_uniform_gain_record_holds_its_gain_in_every_map(self):
        key = "schema-4-uniform-gain"
        record = endpoint_record(key, mode=1, gain_word=3)
        calibration = audit.endpoint_calibration(record, key)
        fields = runtime_endpoints.historical_configuration_fields(record, 4)
        self.assertEqual(calibration.endpoint, key)
        self.assertTrue(calibration.hold)
        self.assertEqual(
            calibration.slots,
            (audit.HoldSlot(integral_gain=3),) * runtime_endpoints.SPEED_HOLD_SLOT_COUNT,
        )
        for name in (
            "window_top",
            "window_width",
            "u_rate_limit",
            "integrator_limit",
            "abort_above",
            "abort_below",
        ):
            self.assertEqual(getattr(calibration, name), fields[name], name)

    def test_a_fixed_trim_record_keeps_the_trim_of_each_map(self):
        key = "schema-5-fixed-trim"
        record = endpoint_record(key, slots={3: (2, 20, 120, 824)})
        calibration = audit.endpoint_calibration(record, key)
        self.assertFalse(calibration.hold)
        self.assertEqual(calibration.slot(3), audit.HoldSlot(2, 20, 120, 824))
        fixture = audit.endpoint_calibration(endpoint_images.record(key), key)
        for index in (0, 1, 2, 4):
            self.assertEqual(calibration.slot(index), fixture.slot(index))

    def test_a_record_off_its_contract_is_refused(self):
        for key in FLASHED_ENDPOINTS:
            with self.subTest(key):
                record = endpoint_record(key, magic=0)
                with self.assertRaisesRegex(ValueError, "no valid schema"):
                    audit.endpoint_calibration(record, key)
        with self.assertRaisesRegex(ValueError, "record is invalid"):
            audit.endpoint_calibration(b"\xff" * model.CONFIG_SIZE, "current")
        with self.assertRaisesRegex(ValueError, "efficiency table is invalid"):
            audit.endpoint_calibration(
                MODEL_CALIBRATION.to_bytes(), "current", b"\xff" * model.EFFICIENCY_TABLE_SIZE
            )
        earlier = next(
            endpoint
            for endpoint in runtime_endpoints.HISTORICAL_ROLLING_ENDPOINTS
            if endpoint.configuration_schema_version
            not in runtime_endpoints.SPEED_HOLD_SCHEMA_FORMATS
        )
        with self.assertRaisesRegex(ValueError, "has no speed hold"):
            audit.endpoint_calibration(b"", earlier.key)

    def test_a_flashed_image_reads_the_record_of_its_endpoint(self):
        target = runtime_targets.load_runtime_target("JK08A")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.bin"
            for key in FLASHED_ENDPOINTS:
                with self.subTest(key):
                    image = endpoint_image(key)
                    path.write_bytes(image)
                    calibration = audit.read_calibration(path)
                    state = runtime_endpoints.classify_runtime(image, target, key).rolling
                    # A current runtime that composes the endpoint classifies
                    # as current and reads the same settings.
                    self.assertIn(state, (key, "current"))
                    self.assertEqual(calibration.endpoint, state)
                    self.assertEqual(
                        replace(calibration, endpoint=key),
                        audit.endpoint_calibration(endpoint_images.record(key), key),
                    )
            path.write_bytes(target.stock_image.data)
            with self.assertRaisesRegex(ValueError, "no Rolling Launch runtime"):
                audit.read_calibration(path)


# The demo source reaches the end of its first ACTIVE run by this tick.
DEMO_TICKS = 215


def demo_trc(directory, preset_id):
    """A TRC of the v3 demo source whose Dynamic Watch selects a preset
    from tick 10, one control frame per tick, or none for None."""
    generator = dashboard.DemoGenerator()
    session = None
    commands = ()
    if preset_id is not None:
        catalog = json.loads(can_telemetry.DEFAULT_WATCH_CATALOG.read_text(encoding="utf-8"))
        params = {row["name"]: row for row in catalog["parameters"]}
        preset = next(p for p in catalog["presets"] if p["id"] == preset_id)
        specs = tuple(
            can_telemetry_schema.WatchSlotSpec(
                name=params[name]["name"],
                address=int(params[name]["address"], 16),
                width=int(params[name]["width"]),
                signed=bool(params[name]["signed"]),
                scale=str(params[name].get("scale", "raw count")),
            )
            for name in preset["slots"]
        )
        groups = can_telemetry_schema.pack_watch_slots(specs)
        session = can_telemetry.WatchSession(
            generation=1, divider=int(preset["divider"]), groups=groups
        )
        _ctrl_id, commands = can_telemetry_schema.watch_commands(
            generator.can_id, session.generation, groups, divider=session.divider
        )
    pending = [payload for _name, payload in commands]
    path = Path(directory) / f"demo-{preset_id}.trc"
    number = 0
    with path.open("w", encoding="ascii") as trc:
        trc.write(raw_log.header(1_776_000_000))
        for tick in range(1, DEMO_TICKS + 1):
            if tick >= 10 and pending:
                generator.control(pending.pop(0))
            elapsed = tick * dashboard.BASE_TICK_SECONDS
            context = (
                generator.stock_context(tick, elapsed, bus_detail=True)
                if tick == 1 or tick % 10 == 0
                else ()
            )
            for frame in (*context, *generator.group(tick, elapsed)):
                number += 1
                trc.write(raw_log.row(number, elapsed, frame))
    if session is not None:
        can_telemetry.save_watch_sidecar(path, session)
    return path


class DemoRecordingTest(unittest.TestCase):
    def test_a_selected_hold_configuration_leaves_no_coverage_gap(self):
        settings = current_calibration()
        with tempfile.TemporaryDirectory() as directory:
            for preset_id in (None, "lc_regulator", "lc_actuation", "lc_inputs"):
                with self.subTest(preset=preset_id):
                    capture = audit.read_trc(demo_trc(directory, preset_id))
                    (run,) = audit.audit_hold(capture.samples, settings, timing=capture.timing)
                    if preset_id is None:
                        self.assertIsNotNone(run.gap)
                    else:
                        self.assertIsNone(run.gap)
                        active = [s for s in capture.samples if s.phase == model.Phase.ACTIVE]
                        self.assertGreater(len(active), 0)
                        if preset_id == "lc_regulator":
                            # 1-subgroup preset carries control_error + law_output on every tick.
                            self.assertTrue(
                                all(
                                    s.control_error is not None and s.law_output is not None
                                    for s in active
                                )
                            )
                        elif preset_id == "lc_actuation":
                            self.assertGreater(run.actuation_ticks, 0)
                        else:
                            self.assertGreater(run.input_ticks, 0)
                            assert run.veto is not None
                            self.assertGreater(run.veto.covered_ticks, 0)

    def test_read_mlg_decodes_dynamic_watch_channels_from_sidecar(self):
        from tools.logs import trc_to_mlg

        settings = current_calibration()
        with tempfile.TemporaryDirectory() as directory:
            trc_path = demo_trc(directory, "lc_regulator")
            mlg_path = Path(directory) / "demo-lc_regulator.mlg"
            trc_to_mlg.convert_trace(trc_path, mlg_path)
            capture = audit.read_mlg(mlg_path)
            (run,) = audit.audit_hold(capture.samples, settings)
            self.assertIsNone(run.gap)
            active = [s for s in capture.samples if s.phase == model.Phase.ACTIVE]
            self.assertGreater(len(active), 0)
            self.assertTrue(
                all(s.control_error is not None and s.law_output is not None for s in active)
            )


class BusJoinTest(unittest.TestCase):
    @staticmethod
    def capture(samples=None):
        samples = tuple(simulate(SPEEDS) if samples is None else samples)
        times = tuple(sample.tick * 10.0 for sample in samples)
        # 0x180 and 0x160 agree even while the independent spark veto acts.
        bus = {
            0x180: tuple((t + 5, bytes.fromhex("7d004b04b0000000")) for t in times),
            0x160: tuple((t + 4.8, bytes.fromhex("4b04b000000000")) for t in times),
        }
        release = (2 + len(SPEEDS)) * 10.0
        timing = audit.TraceTiming(
            times,
            tuple(t + 3 for t in times),
            (
                (0, model.BUTTON_RELEASED),
                (10, model.BUTTON_CANCEL),
                (release, model.BUTTON_RELEASED),
            ),
            (),
            bus,
        )
        return audit.Capture(Path("test.trc"), "0" * 64, samples, timing)

    def test_speed_decoder_truncates_big_endian_and_handles_invalid_word(self):
        self.assertEqual(audit.decode_speed_word(bytes.fromhex("00000000138d")), 500)
        self.assertEqual(audit.decode_speed_word(bytes.fromhex("00000000ffff")), 0)
        with self.assertRaisesRegex(ValueError, "bytes 4 and 5"):
            audit.decode_speed_word(b"\x00" * 5)

    def test_trc_reader_keeps_standard_bus_frames_without_telemetry(self):
        frames = (
            audit.peak_trc_audit.Frame(1, 10, "Rx", 0x284, b"\x00" * 8),
            audit.peak_trc_audit.Frame(2, 11, "Rx", 0x284, b"\x01" * 8, is_extended=True),
            audit.peak_trc_audit.Frame(3, 12, "Rx", 0x284, b"", remote=True),
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bus.trc"
            path.write_bytes(b"")
            with mock.patch.object(
                audit.peak_trc_audit,
                "load_trace",
                return_value=SimpleNamespace(frames=frames, incomplete_tail=None),
            ):
                capture = audit.read_trc(path)
        assert capture.timing is not None
        self.assertEqual(capture.timing.bus_frames[0x284], ((10, b"\x00" * 8),))

    def test_a_cut_last_trc_row_is_excluded_and_reported(self):
        rows = [";$FILEVERSION=1.1", ";$STARTTIME=46250.0", ";"] + [
            f"{number:6d}) {number * 10.0:11.1f}  Rx         0284  8  00 00 00 00 00 00 00 00"
            for number in (1, 2)
        ]
        cut = "     3)        30.0  Rx         0284  8  00 0"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bus.trc"
            path.write_text("\n".join(rows) + "\n" + cut, encoding="ascii")
            with self.assertWarns(audit.peak_trc_audit.IncompleteTailWarning):
                capture = audit.read_trc(path)
        assert capture.timing is not None
        assert capture.incomplete_tail is not None
        self.assertEqual(len(capture.timing.bus_frames[0x284]), 2)
        self.assertEqual(
            (capture.incomplete_tail.line_number, capture.incomplete_tail.size), (6, len(cut))
        )
        capture = replace(self.capture(), incomplete_tail=capture.incomplete_tail)
        with (
            mock.patch.object(audit, "read_calibration", return_value=CALIBRATION),
            mock.patch.object(audit, "read_capture", return_value=capture),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            audit.main(["--image", "image.bin", "test.trc"])
        self.assertIn(f"  incomplete last row 6 of {len(cut)} bytes excluded\n", output.getvalue())

    def test_equal_estimates_do_not_establish_physical_torque_recovery(self):
        capture = self.capture()
        runs = audit.audit_hold(capture.samples, CALIBRATION)
        (row,) = audit.audit_bus(capture, runs)["holds"]
        self.assertTrue(row["covered"])
        self.assertGreater(row["parallel_pairs"], 0)
        self.assertEqual(row["parallel_equal"], row["parallel_pairs"])
        self.assertIsNone(row["torque_recovery_ms"])
        self.assertIsNone(row["torque_recovery_cycles"])
        self.assertEqual(row["release_rpm"], 4000)
        self.assertEqual(row["next_torque_frame_ms"], 5)
        self.assertAlmostEqual(row["next_torque_frame_cycles"], 1 / 6)
        cut = row["cut_request_release"]
        self.assertEqual(cut["ecu_release_inferred_ms_bounds"], [150, 160])
        self.assertEqual(cut["requested_cuts_after_phase_exit_snapshot"], 0)
        self.assertLessEqual(cut["last_cut_request_after_ecu_release_upper_cycles"], 1)

    def test_pedal_abort_precedes_acceptance_of_the_stable_release(self):
        capture = self.capture()
        (run,) = audit.audit_hold(capture.samples, CALIBRATION)
        run = replace(run, abort_reason=model.AbortReason.PEDAL_LOW)
        (row,) = audit.audit_bus(capture, (run,))["holds"]
        cut = row["cut_request_release"]
        self.assertNotIn("ecu_release_inferred_ms_bounds", cut)
        self.assertEqual(cut["ecu_release_inferred_not_before_ms"], 160)
        self.assertEqual(cut["last_cut_request_after_ecu_release_upper_cycles"], 0)

    def test_reference_join_survives_a_tick_wrap_before_the_mlg_starts(self):
        reference = self.capture()
        wrapped = replace(
            reference, samples=tuple(replace(s, tick=s.tick + 65536) for s in reference.samples)
        )
        runs = audit.audit_hold(reference.samples, CALIBRATION)
        (row,) = audit.audit_bus(wrapped, runs, reference=reference)["holds"]
        self.assertTrue(row["covered"])
        self.assertEqual(row["start_ms"], 20)

    def test_hold_ratio_uses_the_same_stable_gear_reference_as_tcm_audit(self):
        capture = self.capture()
        bus = dict(capture.timing.bus_frames)
        times = capture.timing.first_page_ms
        speed = (850).to_bytes(2, "big") + (2000).to_bytes(2, "big") + b"\x00" * 4
        selector = next(iter(audit.tcm_shift_audit.DRIVE_SELECTORS))
        bus.update(
            {
                0x174: tuple((t + 0.2, bytes.fromhex("ffffff2200000000")) for t in times),
                0x176: tuple((t + 0.4, speed) for t in times),
                0x177: tuple((t + 0.6, bytes.fromhex("0000010000780000")) for t in times),
                0x421: tuple((t, bytes([selector])) for t in times),
            }
        )
        capture = replace(capture, timing=replace(capture.timing, bus_frames=bus))
        runs = audit.audit_hold(capture.samples, CALIBRATION)
        result = audit.audit_bus(capture, runs)
        self.assertEqual(result["gear_ratio_medians"], {"2": 0.425})
        (row,) = result["holds"]
        self.assertEqual(row["gears"], [2])
        self.assertEqual(row["ratio_min_median_max"], [0.425] * 3)
        self.assertEqual(row["ratio_reference_median"], 0.425)

    def test_reference_join_reports_a_hold_missing_from_a_truncated_trace(self):
        reference = self.capture()
        truncated = self.capture(reference.samples[5:])
        runs = audit.audit_hold(reference.samples, CALIBRATION)
        (row,) = audit.audit_bus(truncated, runs, reference=reference)["holds"]
        self.assertFalse(row["covered"])
        self.assertNotIn("release_ms", row)

    def test_reference_join_refuses_another_run_or_ambiguous_ticks(self):
        reference = self.capture()
        different = replace(
            reference, samples=(replace(reference.samples[0], rpm_raw=99), *reference.samples[1:])
        )
        with self.assertRaisesRegex(ValueError, "snapshots differ"):
            audit.audit_bus(different, (), reference=reference)
        ambiguous = replace(
            reference, samples=(*reference.samples, replace(reference.samples[0], tick=65536))
        )
        with self.assertRaisesRegex(ValueError, "ambiguous repeated tick"):
            audit.audit_bus(ambiguous, (), reference=reference)
        unrelated = replace(
            reference, samples=tuple(replace(s, tick=s.tick + 1000) for s in reference.samples)
        )
        with self.assertRaisesRegex(ValueError, "no matching snapshots"):
            audit.audit_bus(unrelated, (), reference=reference)

    def test_speed_error_selects_the_constant_target_of_284(self):
        samples = [
            replace(s, speed_error=e)
            for s, e in zip(simulate(SPEEDS)[:3], (0, 10, 20), strict=True)
        ]

        def speed(word):
            return b"\x00" * 4 + word.to_bytes(2, "big")

        bus = {
            0x284: audit._BusIndex([(0, speed(5000)), (20, speed(5100)), (40, speed(5200))]),
            0x280: audit._BusIndex([(0, speed(6000)), (20, speed(6000)), (40, speed(6000))]),
        }
        result = audit._speed_targets(samples, (1, 21, 41), bus)
        self.assertEqual(result["0x284"]["target_intersection_raw"], [500, 500])
        self.assertEqual(result["0x284"]["target_candidates_raw"], [500])
        self.assertTrue(result["0x284"]["compatible"])
        self.assertFalse(result["0x280"]["compatible"])
        stale = audit._speed_targets(samples, (101, 121, 141), bus)
        self.assertIsNone(stale["0x284"]["compatible"])

    def test_source_needs_a_common_discrete_word_not_only_overlapping_ranges(self):
        samples = [replace(s, speed_error=0) for s in simulate(SPEEDS)[:3]]
        frames = [
            (time, b"\x00" * 4 + word.to_bytes(2, "big"))
            for time, word in [(0, 1000), (10, 3000), (20, 2000), (30, 1000)]
        ]
        bus = {can_id: audit._BusIndex(frames) for can_id in (0x280, 0x284)}
        result = audit._speed_targets(samples, (11, 21, 31), bus)["0x284"]
        self.assertEqual(result["target_intersection_raw"], [200, 200])
        self.assertEqual(result["target_candidates_raw"], [])
        self.assertFalse(result["compatible"])


class ReleaseCutTimingTest(unittest.TestCase):
    def capture(self, *, late_cut=False, next_hold=False):
        base = simulate(SPEEDS)[:12]
        counters = [250, 251, 252, 254, 255, 0, 2, 2, 2, 2, 2, 2]
        if late_cut:
            counters[8:] = [3] * 4
        samples = tuple(
            replace(
                s,
                phase=1 if 1 <= i < 6 or (next_hold and i >= 10) else 2,
                button=2 if i < 3 else 32,
                cut_requests=counters[i],
            )
            for i, s in enumerate(base)
        )
        return BusJoinTest.capture(samples)

    def result(self, capture, release=25):
        return audit.release_cut_request_timing(
            capture,
            1,
            6,
            release,
            audit._BusIndex(capture.timing.bus_frames[0x180]),
        )

    def test_transition_interval_counts_are_not_cuts_after_inactive_snapshot(self):
        result = self.result(self.capture())
        self.assertEqual(result["host_release_snapshot_first_page_ms"], 30)
        self.assertEqual(result["host_release_snapshot_ms"], 33)
        self.assertIsNone(result["ecu_release_snapshot_ms"])
        self.assertEqual(result["phase_exit_snapshot_ms"], 60)
        self.assertEqual(result["last_increment_snapshot_ms"], 60)
        self.assertEqual(result["phase_exit_counter_increment"], 2)
        self.assertEqual(result["requested_cuts_after_phase_exit_snapshot"], 0)
        # The counter wraps, and two cuts straddle the raw release frame.
        self.assertEqual(result["requested_cuts_after_release_bounds"], [4, 6])
        self.assertEqual(result["last_cut_request_offset_ms_bounds"], [25, 35])
        self.assertEqual(result["raw_release_one_cycle"], "straddles_one_cycle")

    def test_a_veto_after_the_inactive_snapshot_is_detected(self):
        result = self.result(self.capture(late_cut=True))
        self.assertEqual(result["requested_cuts_after_phase_exit_snapshot"], 1)
        self.assertEqual(result["last_increment_snapshot_ms"], 80)
        self.assertEqual(result["last_cut_request_cycles_bounds"], [1.5, 55 / 30])
        self.assertEqual(result["raw_release_one_cycle"], "beyond_snapshot_bound")

    def test_a_later_hold_is_outside_the_quiet_observation_window(self):
        capture = self.capture(next_hold=True)
        samples = list(capture.samples)
        samples[10] = replace(samples[10], cut_requests=7)
        result = self.result(replace(capture, samples=tuple(samples)))
        self.assertEqual(result["requested_cuts_after_phase_exit_snapshot"], 0)
        self.assertEqual(result["inactive_snapshots_checked"], 3)

    def test_missing_counter_coverage_does_not_pass_the_release_bound(self):
        capture = self.capture()
        samples = list(capture.samples)
        samples[7] = replace(samples[7], cut_requests=None)
        result = self.result(replace(capture, samples=tuple(samples)))
        self.assertFalse(result["counter_window_complete"])
        self.assertIsNone(result["requested_cuts_after_phase_exit_snapshot"])

    def test_the_last_cut_can_precede_the_raw_button_release(self):
        result = self.result(self.capture(), release=85)
        self.assertEqual(result["requested_cuts_after_release_bounds"], [0, 0])
        self.assertEqual(result["last_cut_request_offset_ms_bounds"], [-35, -25])
        self.assertEqual(result["raw_release_one_cycle"], "within_snapshot_bound")

    def test_a_stream_pause_does_not_form_continuous_counter_coverage(self):
        capture = self.capture()
        times = tuple(
            t + (100 if i >= 7 else 0) for i, t in enumerate(capture.timing.first_page_ms)
        )
        capture = replace(capture, timing=replace(capture.timing, first_page_ms=times))
        result = self.result(capture)
        self.assertFalse(result["counter_window_complete"])
        self.assertIsNone(result["requested_cuts_after_phase_exit_snapshot"])

    def test_stationary_brake_release_checks_release_cuts_and_complete_floor_clip(self):
        cal = current_calibration()
        # stock_command=125 >= floor_command=120 -> complete floor clipping (applied=0).
        samples = simulate(
            (0,) * 12,
            rpms=(320,) * 12,
            brake=True,
            stock_command=125,
            active_index=0,
        )
        (run,) = audit.audit_hold(samples, cal)
        self.assertEqual(run.failures, ())
        self.assertEqual(run.kind, model.Branch.STATIONARY)
        self.assertEqual(run.abort_reason, model.AbortReason.BRAKE_RELEASED)
        self.assertEqual(run.release_cuts, 0)
        self.assertGreater(run.floor_ticks, 0)

        # Bus join extracts brake-release timestamp from CAN 0x354 byte 6 bit 4.
        times = tuple(s.tick * 10.0 for s in samples)
        release_ms = (run.end_tick + 0.5) * 10.0
        bus = {
            0x180: tuple((t + 5, bytes.fromhex("7d004b04b0000000")) for t in times),
            0x160: tuple((t + 4.8, bytes.fromhex("4b04b000000000")) for t in times),
            0x354: (
                (times[0], bytes.fromhex("0000000000001000")),
                (release_ms, bytes.fromhex("0000000000000000")),
            ),
        }
        timing = audit.TraceTiming(times, tuple(t + 3 for t in times), (), (), bus)
        capture = audit.Capture(Path("stat.trc"), "0" * 64, tuple(samples), timing)
        bus_report = audit.audit_bus(capture, (run,))
        self.assertEqual(bus_report["holds"][0]["release_ms"], release_ms)
        self.assertIn(
            "ecu_release_inferred_ms_bounds", bus_report["holds"][0]["cut_request_release"]
        )


if __name__ == "__main__":
    unittest.main()
