import contextlib
from dataclasses import replace
import io
from pathlib import Path
import unittest
from unittest import mock

from patches import launch_control as model
from tools.logs import rolling_launch_audit as audit
from tools.logs.tests.rolling_launch_audit_helpers import (
    CALIBRATION,
    DEFAULT_PAGE,
    DWELL,
    HISTORICAL,
    KINDS,
    LAUNCH_LAW,
    LAUNCH_LAW_INTEGRATOR,
    MODEL_CALIBRATION,
    RL6_ACTUATION,
    RL6_INPUTS,
    RL6_LAW,
    RL6_RELEASE,
    RPM,
    RPM_CALIBRATION,
    RPM_SETTINGS,
    RPM_SLOT,
    RPMS,
    SLOT,
    SPEED_SETTINGS,
    SPEEDS,
    TABLE,
    TRIM_CALIBRATION,
    TRIM_SLOT,
    TRIM_TABLE,
    VIEWS,
    active_indices,
    changed,
    configure,
    current_calibration,
    failed_ticks,
    historical_calibration,
    inputs,
    launch_law,
    launch_law_integrator,
    rpm_run,
    run_main,
    sample,
    simulate,
    speed_run,
    with_target,
)


class HoldAuditTest(unittest.TestCase):
    """The speed hold of a historical endpoint."""

    def test_a_model_run_passes_every_law(self):
        samples = simulate(SPEEDS)
        (run,) = audit.audit_hold(samples, HISTORICAL)
        self.assertEqual(run.start_tick, 2)
        self.assertEqual(run.end_tick, 2 + len(SPEEDS) - 1)
        self.assertEqual(run.law_ticks, len(SPEEDS))
        self.assertEqual(run.failures, ())
        self.assertEqual(run.abort_reason, model.AbortReason.BUTTON_RELEASED)
        self.assertEqual(run.target_speed, (500.0, 500.0))
        self.assertGreater(run.requested_cuts, 0)
        self.assertTrue(run.requested_cuts_inside)

    def test_the_one_group_configuration_replays_every_step(self):
        samples = launch_law(simulate(SPEEDS))
        (run,) = audit.audit_hold(samples, HISTORICAL)
        self.assertEqual(run.law_ticks, len(SPEEDS))
        self.assertEqual(run.failures, ())
        self.assertTrue(run.requested_cuts_inside)

    def test_the_one_group_configuration_catches_a_fraction_off_the_model(self):
        samples = launch_law(simulate(SPEEDS))
        index = 9
        samples[index] = replace(samples[index], torque_fraction=samples[index].torque_fraction - 1)
        (run,) = audit.audit_hold(samples, HISTORICAL)
        self.assertIn(samples[index].tick, failed_ticks(run))

    def test_the_two_group_configuration_bounds_two_tick_steps(self):
        for offset in (0, 1):
            with self.subTest(offset=offset):
                samples = launch_law_integrator(simulate(SPEEDS), offset)
                (run,) = audit.audit_hold(samples, HISTORICAL)
                self.assertEqual(run.law_ticks, len(SPEEDS) // 2)
                self.assertEqual(run.failures, ())
                self.assertEqual(run.target_speed, (500.0, 500.0))
                self.assertTrue(run.requested_cuts_inside)

    def test_the_two_group_configuration_catches_a_fraction_off_the_model(self):
        samples = launch_law_integrator(simulate(SPEEDS))
        index = 6
        self.assertIsNotNone(samples[index].torque_fraction)
        samples[index] = replace(
            samples[index],
            torque_fraction=samples[index].torque_fraction + 3 * HISTORICAL.u_rate_limit,
        )
        (run,) = audit.audit_hold(samples, HISTORICAL)
        self.assertIn(samples[index].tick, failed_ticks(run))

    def test_the_configuration_byte_selects_the_current_slots(self):
        legacy_profile = {
            "dynamic_page": {"configuration_field": "telemetry_page_configuration"},
            "configurations": [
                {"id": 0, "groups": [[]]},
                {
                    "id": 1,
                    "groups": [[k for k, v in audit.HOLD_SOURCES.items() if v in LAUNCH_LAW[0][1]]],
                },
                {
                    "id": 2,
                    "groups": [
                        [
                            k
                            for k, v in audit.HOLD_SOURCES.items()
                            if v in LAUNCH_LAW_INTEGRATOR[0][1]
                        ],
                        [
                            k
                            for k, v in audit.HOLD_SOURCES.items()
                            if v in LAUNCH_LAW_INTEGRATOR[1][1]
                        ],
                    ],
                },
                {
                    "id": 3,
                    "groups": [[k for k, v in audit.HOLD_SOURCES.items() if v in RL6_LAW[0][1]]],
                },
                {
                    "id": 4,
                    "groups": [
                        [k for k, v in audit.HOLD_SOURCES.items() if v in RL6_ACTUATION[0][1]],
                        [k for k, v in audit.HOLD_SOURCES.items() if v in RL6_ACTUATION[1][1]],
                    ],
                },
                {
                    "id": 5,
                    "groups": [
                        [k for k, v in audit.HOLD_SOURCES.items() if v in RL6_INPUTS[0][1]],
                        [k for k, v in audit.HOLD_SOURCES.items() if v in RL6_INPUTS[1][1]],
                    ],
                },
                {
                    "id": 6,
                    "groups": [
                        [k for k, v in audit.HOLD_SOURCES.items() if v in RL6_RELEASE[0][1]]
                    ],
                },
            ],
        }
        page = audit.DynamicPage.of(legacy_profile)
        self.assertEqual(page.field, "telemetry_page_configuration")
        values = {name: 7 for name in (*audit.TELEMETRY_SOURCES, *audit.HOLD_SOURCES)}
        expected = {
            0: set(),
            1: LAUNCH_LAW[0][1],
            2: LAUNCH_LAW_INTEGRATOR[0][1],
            0x82: LAUNCH_LAW_INTEGRATOR[1][1],
            3: RL6_LAW[0][1],
            4: RL6_ACTUATION[0][1],
            0x84: RL6_ACTUATION[1][1],
            5: RL6_INPUTS[0][1],
            0x85: RL6_INPUTS[1][1],
            6: RL6_RELEASE[0][1],
        }
        for selector, carried in expected.items():
            with self.subTest(configuration=selector):
                values[page.field] = selector
                sample_row = audit._sample(0, lambda name: values.get(name), RPM, page)
                self.assertEqual(sample_row.configuration, selector)
                self.assertEqual(sample_row.phase, 7)
                self.assertEqual(
                    {name for name in VIEWS if getattr(sample_row, name) is not None},
                    carried,
                )

    def test_the_integrator_reaches_the_published_fraction(self):
        samples = simulate(SPEEDS)
        integrators = [s.integrator for s in samples if s.phase == model.Phase.ACTIVE]
        self.assertTrue(any(integrators))

    def test_a_fraction_off_the_model_fails(self):
        samples = simulate(SPEEDS)
        index = 6
        samples[index] = replace(samples[index], torque_fraction=samples[index].torque_fraction + 1)
        (run,) = audit.audit_hold(samples, HISTORICAL)
        # The next step starts from the published fraction, so the rate limit
        # may hold it; the changed tick fails in every case.
        self.assertIn(samples[index].tick, failed_ticks(run))

    def test_an_integrator_off_the_model_fails(self):
        samples = simulate(SPEEDS)
        index = 8
        samples[index] = replace(samples[index], integrator=samples[index].integrator - 16)
        (run,) = audit.audit_hold(samples, HISTORICAL)
        self.assertIn(
            (
                samples[index].tick,
                f"integrator {samples[index].integrator}, model {samples[index].integrator + 16}",
            ),
            run.failures,
        )

    def test_an_error_outside_the_window_fails(self):
        samples = simulate(SPEEDS)
        index = 5
        samples[index] = replace(samples[index], speed_error=HISTORICAL.abort_above + 1)
        (run,) = audit.audit_hold(samples, HISTORICAL)
        self.assertIn(
            (samples[index].tick, "speed error outside the abort window"),
            run.failures,
        )

    def test_missing_cuts_fall_below_the_owed_bound(self):
        samples = simulate(SPEEDS)
        frozen = samples[2].cut_requests
        samples = [replace(s, cut_requests=frozen) if s.tick >= 2 else s for s in samples]
        (run,) = audit.audit_hold(samples, HISTORICAL)
        self.assertEqual(run.requested_cuts, 0)
        self.assertFalse(run.requested_cuts_inside)

    def test_extra_cuts_exceed_the_owed_bound(self):
        samples = simulate(SPEEDS)
        end = 2 + len(SPEEDS)
        samples = [
            replace(s, cut_requests=(s.cut_requests + 8) & 0xFF) if s.tick >= end else s
            for s in samples
        ]
        (run,) = audit.audit_hold(samples, HISTORICAL)
        self.assertFalse(run.requested_cuts_inside)

    def test_a_gap_skips_the_step_and_the_cut_bound(self):
        samples = simulate(SPEEDS)
        del samples[7]
        first, second = audit.audit_hold(samples, HISTORICAL)
        self.assertEqual(first.failures + second.failures, ())
        # Ticks 2..6 and 8..15; tick 8 lacks its predecessor.
        self.assertEqual(first.law_ticks, 5)
        self.assertEqual(second.law_ticks, len(SPEEDS) - 7)
        self.assertIsNone(first.requested_cuts)
        self.assertIsNone(first.abort_reason)
        self.assertIsNone(second.requested_cuts)

    def test_observe_mode_has_no_cut_bound(self):
        samples = simulate(SPEEDS)
        (run,) = audit.audit_hold(samples, replace(HISTORICAL, hold=False))
        self.assertIsNone(run.requested_cuts)
        self.assertIsNone(run.requested_cuts_inside)

    def test_a_run_without_the_hold_fields_is_a_coverage_gap(self):
        samples = [replace(s, integrator=None, speed_error=None) for s in simulate(SPEEDS)]
        (run,) = audit.audit_hold(samples, HISTORICAL)
        active = len(active_indices(samples))
        self.assertEqual(run.gap, audit.CoverageGap(active, active, (None,)))
        self.assertEqual(run.checked_ticks, 0)
        self.assertEqual(run.failures, ())
        samples = [replace(s, phase=None) for s in samples]
        with self.assertRaisesRegex(ValueError, "no Rolling Launch phase"):
            audit.audit_hold(samples, HISTORICAL)

    def test_a_capture_with_a_tick_divisor_is_refused(self):
        samples = [replace(s, tick=2 * s.tick) for s in simulate(SPEEDS)]
        with self.assertRaisesRegex(ValueError, "step by 2 ticks"):
            audit.audit_hold(samples, HISTORICAL)

    def test_a_run_without_its_idle_predecessor_checks_no_fraction(self):
        samples = launch_law(simulate(SPEEDS))[2:]
        (run,) = audit.audit_hold(samples, HISTORICAL)
        self.assertEqual(run.law_ticks, 0)
        self.assertEqual(run.failures, ())

    def test_an_audit_that_checks_nothing_fails(self):
        cases = {
            "model run": (simulate(SPEEDS), HISTORICAL, 0),
            "no fraction checked": (launch_law(simulate(SPEEDS))[2:], HISTORICAL, 1),
            "no ACTIVE run": (simulate(SPEEDS)[:2], HISTORICAL, 1),
            "current runtime": (configure(simulate(SPEEDS), *RL6_INPUTS), CALIBRATION, 0),
            # A hold-mode capture of the current runtime without the inputs
            # configuration is a coverage gap of the classification.
            "current runtime without the veto geometry": (
                configure(simulate(SPEEDS), *RL6_LAW),
                CALIBRATION,
                0,
            ),
            "current runtime under the default configuration": (
                configure(simulate(SPEEDS), DEFAULT_PAGE),
                CALIBRATION,
                1,
            ),
        }
        for name, (samples, calibration, status) in cases.items():
            with self.subTest(name):
                capture = audit.Capture(Path("hold.mlg"), "0" * 64, tuple(samples))
                with (
                    mock.patch.object(audit, "read_calibration", return_value=calibration),
                    mock.patch.object(audit, "read_capture", return_value=capture),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(audit.main(["--image", "image.bin", "hold.mlg"]), status)

    def test_the_run_uses_the_slot_of_the_selected_map(self):
        trimmed = model.Slot(rolling_ki=2, rolling_trim=20, floor_command=120)
        model_calibration = replace(
            MODEL_CALIBRATION,
            stationary_enable_mask=0x08,
            rolling_enable_mask=0x08,
            slots=(SLOT,) * 3 + (trimmed, SLOT),
        )
        calibration = historical_calibration(
            model_calibration,
            slots=((audit.HoldSlot(3),) * 3 + (audit.HoldSlot(2, 20, 120, 824), audit.HoldSlot(3))),
        )
        samples = simulate(
            SPEEDS,
            calibration=model_calibration,
            table=TRIM_TABLE,
            active_index=3,
        )
        (run,) = audit.audit_hold(samples, calibration)
        self.assertEqual(run.failures, ())
        self.assertGreater(run.law_ticks, 0)
        self.assertTrue(run.requested_cuts_inside)
        # A stock command of 90 plus the trim stays below the floor of 120.
        self.assertEqual(run.floor_ticks, 0)

        # The replay with the gain of Map 1 disagrees with the integrator.
        (wrong,) = audit.audit_hold([replace(s, map_index=0) for s in samples], calibration)
        self.assertNotEqual(wrong.failures, ())

        with self.assertRaisesRegex(ValueError, "one selected map"):
            audit.audit_hold([replace(s, map_index=None) for s in samples], calibration)

    def test_floor_ticks_count_the_clipped_trim(self):
        calibration = historical_calibration(
            slots=(audit.HoldSlot(3, 20, 120, 824),) * model.SLOT_COUNT
        )
        samples = simulate(SPEEDS)
        active = sum(s.phase == model.Phase.ACTIVE for s in samples)
        # A final timing of 5 is the stock command 105, past the floor of
        # 120 by 5 with the trim of 20.
        clipped = [replace(s, final_timing_raw=5) for s in samples]
        (run,) = audit.audit_hold(clipped, calibration)
        self.assertEqual(run.floor_ticks, active)
        # A stock command whose full trim reaches the floor is not clipped.
        (run,) = audit.audit_hold([replace(s, final_timing_raw=10) for s in samples], calibration)
        self.assertEqual(run.floor_ticks, 0)

    def test_the_stock_command_follows_the_final_timing(self):
        self.assertEqual(audit.stock_apc_command(20), 90)
        self.assertEqual(audit.stock_apc_command(0), 110)
        # A final timing past the base wraps modulo 256, as the command byte.
        self.assertEqual(audit.stock_apc_command(120), 246)

    def test_the_owed_cuts_follow_the_trim_efficiency(self):
        samples = simulate(SPEEDS)
        (stock,) = audit.audit_hold(samples, HISTORICAL)
        trimmed = historical_calibration(
            slots=(audit.HoldSlot(3, 20, 120, 824),) * model.SLOT_COUNT
        )
        (run,) = audit.audit_hold(samples, trimmed)
        self.assertLess(run.owed[1], stock.owed[1])

    def test_cut_bounds_follow_the_accumulator_offsets(self):
        self.assertAlmostEqual(audit.CUTS_BELOW, 2.75 - 6 - 1)
        self.assertAlmostEqual(audit.CUTS_ABOVE, 2.75 + 1)
        self.assertAlmostEqual(audit.EVENTS_PER_COUNT_TICK, 0.0064)


class CurrentRunTest(unittest.TestCase):
    """The schema 6 views of the current runtime."""

    def test_the_packed_views_follow_the_model(self):
        state = next(
            model.decode_state(
                *model.encode_state(
                    replace(
                        model.RuntimeState(),
                        **{
                            "phase": model.Phase.ACTIVE,
                            "branch": model.Branch.ROLLING,
                            "run_ticks": 3,
                            "target_speed": 500,
                            "selected_target": 500,
                            "law_output": 700,
                            "torque_fraction": 700,
                            "applied_trim": 20,
                            "active_max_trim": 20,
                            "stock_command": 90,
                            "effective_command": 110,
                            "applied_efficiency": 824,
                            "actuation_ready": True,
                            "cut_fraction": model.cut_fraction(700, 824),
                            "input_status": 7,
                            "accepted_button": model.BUTTON_CANCEL,
                        },
                    ),
                    model.SparkCutState(),
                )
            )
            for _ in (0,)
        )[0]
        self.assertEqual(state.wire_mode_trim & audit.MODE_TRIM_VALUE_MASK, 20)
        self.assertTrue(state.wire_mode_trim >> audit.MODE_TRIM_SPEED_BIT & 1)
        self.assertTrue(state.wire_mode_trim >> audit.MODE_TRIM_READY_BIT & 1)
        self.assertEqual(state.wire_efficiency & audit.EFFICIENCY_VALUE_MASK, 824)
        self.assertTrue(state.wire_efficiency >> audit.EFFICIENCY_SPEED_BIT & 1)
        self.assertTrue(state.wire_efficiency >> audit.EFFICIENCY_READY_BIT & 1)
        self.assertEqual(state.wire_status & audit.STATUS_KIND_MASK, model.Branch.ROLLING)
        self.assertEqual(state.wire_status & audit.STATUS_INPUTS_MASK, audit.STATUS_INPUTS_MASK)
        self.assertEqual(state.wire_status & audit.STATUS_BUTTON_MASK, 1 << audit.STATUS_CANCEL_BIT)
        self.assertTrue(state.wire_status >> audit.STATUS_READY_BIT & 1)
        released = replace(state, accepted_button=model.BUTTON_RELEASED)
        self.assertEqual(
            released.wire_status & audit.STATUS_BUTTON_MASK, 1 << audit.STATUS_RELEASED_BIT
        )

    def test_the_regulator_configuration_replays_both_kinds(self):
        for name, (simulation, settings, kind) in KINDS.items():
            with self.subTest(name):
                samples = configure(simulation(), *RL6_LAW)
                (run,) = audit.audit_hold(samples, settings)
                self.assertEqual(run.kind, kind)
                self.assertEqual(run.failures, ())
                self.assertEqual(run.law_ticks, run.end_tick - run.start_tick + 1)
                expected_abort = (
                    model.AbortReason.BUTTON_RELEASED
                    if kind == model.Branch.ROLLING
                    else model.AbortReason.BRAKE_RELEASED
                )
                self.assertEqual(run.abort_reason, expected_abort)
                self.assertEqual(run.floor_ticks, 0)
                if kind == model.Branch.ROLLING:
                    self.assertEqual(run.target_speed, (500.0, 500.0))
                else:
                    self.assertIsNone(run.target_speed)

    def test_an_output_off_the_model_fails_in_both_kinds(self):
        for name, (simulation, settings, _kind) in KINDS.items():
            with self.subTest(name):
                samples = configure(simulation(), *RL6_LAW)
                index = 7
                samples = changed(samples, index, law_output=(samples[index].law_output + 7) % 1000)
                (run,) = audit.audit_hold(samples, settings)
                self.assertIn(samples[index].tick, failed_ticks(run))

    def test_an_rpm_error_off_the_stock_engine_speed_fails(self):
        samples = configure(rpm_run(), *RL6_LAW)
        index = 6
        samples = changed(samples, index, rpm_low=400, rpm_high=410)
        (run,) = audit.audit_hold(samples, RPM_SETTINGS)
        self.assertIn(samples[index].tick, failed_ticks(run))

    def test_a_speed_run_without_its_idle_predecessor_checks_no_output(self):
        samples = configure(speed_run(), *RL6_LAW)[2:]
        (run,) = audit.audit_hold(samples, SPEED_SETTINGS)
        self.assertEqual(run.law_ticks, 0)
        self.assertEqual(run.failures, ())

    def test_a_trim_above_the_trim_of_the_regulator_fails(self):
        samples = configure(speed_run(), *RL6_LAW)
        index = 6
        samples = changed(samples, index, mode_trim=samples[index].mode_trim + 1)
        (run,) = audit.audit_hold(samples, SPEED_SETTINGS)
        self.assertIn(samples[index].tick, failed_ticks(run))

    def test_the_actuation_configuration_checks_q_and_the_consumed_q_sum(self):
        for name, (simulation, settings, _kind) in KINDS.items():
            for offset in (0, 1):
                with self.subTest(name, offset=offset):
                    samples = configure(simulation(), *RL6_ACTUATION, offset=offset)
                    (run,) = audit.audit_hold(samples, settings)
                    self.assertEqual(run.failures, ())
                    self.assertGreater(run.actuation_ticks, 0)
                    self.assertGreater(run.requested_cuts, 0)
                    self.assertTrue(run.requested_cuts_inside)

    def test_a_published_q_off_the_output_and_efficiency_fails(self):
        for name, (simulation, settings, _kind) in KINDS.items():
            with self.subTest(name):
                samples = configure(simulation(), *RL6_ACTUATION)
                index = next(
                    i
                    for i, s in enumerate(samples)
                    if s.phase == model.Phase.ACTIVE and s.cut_fraction
                )
                samples = changed(samples, index, cut_fraction=samples[index].cut_fraction - 1)
                (run,) = audit.audit_hold(samples, settings)
                self.assertIn(samples[index].tick, failed_ticks(run))

    def test_cut_requests_off_the_consumed_q_sum_fail(self):
        samples = configure(speed_run(), *RL6_ACTUATION)
        frozen = samples[2].cut_requests
        missing = [
            replace(s, cut_requests=frozen) if s.tick >= 2 and s.cut_requests is not None else s
            for s in samples
        ]
        (run,) = audit.audit_hold(missing, SPEED_SETTINGS)
        self.assertEqual(run.requested_cuts, 0)
        self.assertFalse(run.requested_cuts_inside)
        # Between two snapshots the requests stay within six of the owed cuts.
        index = next(
            i
            for i, s in enumerate(samples)
            if s.phase == model.Phase.ACTIVE and s.consumed_q_sum is not None and i > 6
        )
        jump = changed(samples, index, cut_requests=(samples[index].cut_requests + 7) & 0xFF)
        (run,) = audit.audit_hold(jump, SPEED_SETTINGS)
        self.assertIn(samples[index].tick, failed_ticks(run))
        end = 2 + len(SPEEDS)
        extra = [
            replace(s, cut_requests=(s.cut_requests + 8) & 0xFF)
            if s.tick >= end and s.cut_requests is not None
            else s
            for s in samples
        ]
        (run,) = audit.audit_hold(extra, SPEED_SETTINGS)
        self.assertFalse(run.requested_cuts_inside)

    def test_a_gap_leaves_the_consumed_q_bound_open(self):
        samples = configure(speed_run(), *RL6_ACTUATION)
        del samples[7]
        runs = audit.audit_hold(samples, SPEED_SETTINGS)
        self.assertTrue(all(run.requested_cuts is None for run in runs))

    def test_the_inputs_configuration_checks_sources_targets_and_command(self):
        for name, (simulation, settings, _kind) in KINDS.items():
            with self.subTest(name):
                samples = configure(simulation(), *RL6_INPUTS)
                (run,) = audit.audit_hold(samples, settings)
                self.assertEqual(run.failures, ())
                self.assertEqual(run.input_ticks, run.end_tick - run.start_tick + 1)
        samples = configure(speed_run(), *RL6_INPUTS, offset=1)
        group0 = next(
            i
            for i, s in enumerate(samples)
            if s.phase == model.Phase.ACTIVE and s.status is not None and i > 4
        )
        group1 = group0 + 1
        cases = {
            "effective command": changed(
                samples,
                group1,
                effective_command=samples[group1].effective_command + 1,
            ),
            "RPM sample": changed(samples, group1, rpm_sample=samples[group1].rpm_sample + 40),
            "target": changed(
                samples,
                group0,
                selected_target=samples[group0].selected_target + 1,
            ),
            "speed inputs": changed(
                samples,
                group0,
                status=samples[group0].status & ~audit.STATUS_INPUTS_MASK,
            ),
            "speed frame age": changed(
                samples, group1, speed_age=MODEL_CALIBRATION.speed_frame_age_limit + 1
            ),
            "accepted button": changed(samples, group1, accepted_button=model.BUTTON_SET),
        }
        for name, changed_samples in cases.items():
            with self.subTest(name):
                (run,) = audit.audit_hold(changed_samples, SPEED_SETTINGS)
                self.assertNotEqual(run.failures, ())

    def test_the_release_configuration_checks_the_accepted_release(self):
        for name, (simulation, settings, _kind) in KINDS.items():
            with self.subTest(name):
                samples = configure(simulation(), *RL6_RELEASE)
                (run,) = audit.audit_hold(samples, settings)
                self.assertEqual(run.failures, ())
                self.assertEqual(run.release_cuts, 0)
                self.assertGreater(run.input_ticks, 0)
        samples = configure(speed_run(), *RL6_RELEASE)
        release = 2 + len(SPEEDS)
        late = [
            replace(s, cut_requests=(s.cut_requests + 1) & 0xFF) if s.tick > release else s
            for s in samples
        ]
        (run,) = audit.audit_hold(late, SPEED_SETTINGS)
        self.assertEqual(run.release_cuts, 1)
        self.assertIn(release + 1, failed_ticks(run))
        (run,) = audit.audit_hold(changed(samples, release, cut_fraction=5), SPEED_SETTINGS)
        self.assertIn(release, failed_ticks(run))

    def test_the_release_check_covers_the_inactive_interval(self):
        samples = configure(speed_run(released_after=12), *RL6_RELEASE)
        release = 2 + len(SPEEDS)
        (run,) = audit.audit_hold(samples, SPEED_SETTINGS)
        self.assertEqual(run.failures, ())
        self.assertEqual(run.release_cuts, 0)
        restored = [
            replace(s, cut_fraction=model.U_ONE) if s.tick > release else s for s in samples
        ]
        (run,) = audit.audit_hold(restored, SPEED_SETTINGS)
        self.assertEqual(run.release_cuts, 0)
        self.assertEqual(failed_ticks(run), set(range(release + 1, len(samples))))
        self.assertEqual(run_main(restored, SPEED_SETTINGS)[0], 1)
        late = [
            replace(s, cut_requests=(s.cut_requests + 1) & 0xFF) if s.tick >= release + 7 else s
            for s in samples
        ]
        (run,) = audit.audit_hold(late, SPEED_SETTINGS)
        self.assertEqual(run.release_cuts, 1)
        self.assertEqual(failed_ticks(run), {release + 7})
        self.assertEqual(run_main(late, SPEED_SETTINGS)[0], 1)
        # A gap ends the interval that the release snapshot bounds.
        gap = late[: release + 5] + late[release + 6 :]
        (run,) = audit.audit_hold(gap, SPEED_SETTINGS)
        self.assertEqual(run.release_cuts, 0)
        self.assertEqual(run.failures, ())

    def test_no_cut_request_follows_the_release_snapshot(self):
        # The runtime takes no veto decision after RELEASED, so the counter
        # holds after the release snapshot.
        for name, (simulation, settings, _kind) in KINDS.items():
            with self.subTest(name):
                samples = configure(simulation(), *RL6_RELEASE)
                release = next(
                    index
                    for index in range(len(samples))
                    if index
                    and samples[index - 1].phase == model.Phase.ACTIVE
                    and samples[index].phase != model.Phase.ACTIVE
                )
                successor = [
                    replace(s, cut_requests=(s.cut_requests + 1) & 0xFF) if index > release else s
                    for index, s in enumerate(samples)
                ]
                (run,) = audit.audit_hold(successor, settings)
                self.assertEqual(run.release_cuts, 1)
                self.assertEqual(failed_ticks(run), {samples[release + 1].tick})
                self.assertEqual(run_main(successor, settings)[0], 1)
                # A cut request up to the release snapshot belongs to the run:
                # the tooth handlers of the release tick precede the engine
                # pass that accepts RELEASED.
                boundary = [
                    replace(s, cut_requests=(s.cut_requests + 1) & 0xFF) if index >= release else s
                    for index, s in enumerate(samples)
                ]
                (run,) = audit.audit_hold(boundary, settings)
                self.assertEqual(run.release_cuts, 0)
                self.assertEqual(run.failures, ())

    def test_a_speed_sample_outside_the_decoded_range_fails(self):
        samples = configure(speed_run(), *RL6_INPUTS)
        active = active_indices(samples)
        tampered = [
            replace(s, speed_sample=0xFFFF) if i in active and s.speed_sample is not None else s
            for i, s in enumerate(samples)
        ]
        (run,) = audit.audit_hold(tampered, SPEED_SETTINGS)
        self.assertEqual(
            failed_ticks(run),
            {samples[i].tick for i in active if samples[i].speed_sample is not None},
        )
        self.assertEqual(run_main(tampered, SPEED_SETTINGS)[0], 1)
        # A snapshot after the CANCEL edge, whose speed bounds no target.
        later = [i for i in active if samples[i].speed_sample is not None][2]
        largest = changed(samples, later, speed_sample=audit.SPEED_SAMPLE_MAX)
        (run,) = audit.audit_hold(largest, SPEED_SETTINGS)
        self.assertEqual(run.failures, ())

    def test_the_speed_target_follows_the_cancel_capture_and_offset(self):
        for target_offset in (0, -15):
            calibration = replace(TRIM_CALIBRATION, target_speed_offset=target_offset)
            settings = current_calibration(calibration, TRIM_TABLE)
            samples = configure(
                simulate(SPEEDS, calibration=calibration, table=TRIM_TABLE), *RL6_INPUTS
            )
            with self.subTest(offset=target_offset):
                self.assertEqual(settings.target_speed_offset, target_offset)
                (run,) = audit.audit_hold(samples, settings)
                self.assertEqual(run.failures, ())
                self.assertEqual(run.target_check, "checked")
        samples = configure(speed_run(), *RL6_INPUTS)
        edge = active_indices(samples)[0]
        self.assertEqual(samples[edge].speed_sample, SPEEDS[0])
        (run,) = audit.audit_hold(with_target(samples, 12345), SPEED_SETTINGS)
        self.assertEqual(run.target_check, "checked")
        self.assertTrue(any("SPEED target 12345" in failure for _tick, failure in run.failures))
        self.assertEqual(run_main(with_target(samples, 12345), SPEED_SETTINGS)[0], 1)
        # A run without its CANCEL edge leaves the target unchecked.
        (run,) = audit.audit_hold(samples[edge:], SPEED_SETTINGS)
        self.assertEqual(run.target_check, "unchecked")

    def test_an_edge_of_group_1_brackets_the_speed_target(self):
        # The edge snapshot carries no speed sample in group 1; the group-0
        # snapshots around it sample SPEEDS[0] before and SPEEDS[1] after.
        samples = configure(speed_run(), *RL6_INPUTS, offset=1)
        edge = active_indices(samples)[0]
        self.assertIsNone(samples[edge].speed_sample)
        self.assertEqual(
            (samples[edge - 1].speed_sample, samples[edge + 1].speed_sample),
            SPEEDS[:2],
        )
        (run,) = audit.audit_hold(samples, SPEED_SETTINGS)
        self.assertEqual(run.failures, ())
        self.assertEqual(run.target_check, "bracketed")
        for target in SPEEDS[0], (SPEEDS[0] + SPEEDS[1]) // 2, SPEEDS[1]:
            with self.subTest(inside=target):
                (run,) = audit.audit_hold(with_target(samples, target), SPEED_SETTINGS)
                self.assertEqual(run.failures, ())
                self.assertEqual(run.target_check, "bracketed")
        for target in SPEEDS[0] - 1, SPEEDS[1] + 1:
            with self.subTest(outside=target):
                tampered = with_target(samples, target)
                (run,) = audit.audit_hold(tampered, SPEED_SETTINGS)
                self.assertEqual(run.target_check, "bracketed")
                self.assertIn(samples[edge].tick, failed_ticks(run))
                self.assertEqual(run_main(tampered, SPEED_SETTINGS)[0], 1)
        # The offset shifts the bracket.
        calibration = replace(TRIM_CALIBRATION, target_speed_offset=-15)
        settings = current_calibration(calibration, TRIM_TABLE)
        (run,) = audit.audit_hold(with_target(samples, SPEEDS[1] - 15), settings)
        self.assertEqual(run.failures, ())
        (run,) = audit.audit_hold(with_target(samples, SPEEDS[1]), settings)
        self.assertNotEqual(run.failures, ())
        # A missing neighbour or a gap leaves the target unchecked.
        missing = changed(with_target(samples, 12345), edge - 1, speed_sample=None)
        (run,) = audit.audit_hold(missing, SPEED_SETTINGS)
        self.assertEqual(run.failures, ())
        self.assertEqual(run.target_check, "unchecked")
        # The gap after the edge splits the run: the edge snapshot of group 1
        # publishes no target, and the run after the gap has no edge.
        gap = with_target(samples, 12345)
        del gap[edge + 1]
        runs = audit.audit_hold(gap, SPEED_SETTINGS)
        self.assertEqual([run.target_check for run in runs], [None, "unchecked"])
        self.assertTrue(all(run.failures == () for run in runs))

    def test_an_rpm_target_changing_in_run_fails(self):
        samples = configure(rpm_run(), *RL6_INPUTS)
        (run,) = audit.audit_hold(samples, RPM_SETTINGS)
        self.assertEqual(run.target_check, "checked")
        first_active = next(
            i
            for i, s in enumerate(samples)
            if s.selected_target is not None and s.phase == model.Phase.ACTIVE
        )
        tampered = changed(
            samples, first_active, selected_target=RPM_SLOT.stationary_rpm_native + 5
        )
        (run,) = audit.audit_hold(tampered, RPM_SETTINGS)
        self.assertNotEqual(run.failures, ())

    def test_a_trace_checks_the_speed_samples_against_0x284(self):
        samples = configure(speed_run(), *RL6_INPUTS)

        def timing(word_of_tick):
            frames = tuple(
                (
                    s.tick * audit.TICK_MS + 1.0,
                    bytes(4) + word_of_tick(s.tick, s).to_bytes(2, "big"),
                )
                for s in samples
            )
            return audit.TraceTiming(
                first_page_ms=tuple(s.tick * audit.TICK_MS + 5.0 for s in samples),
                last_page_ms=tuple(s.tick * audit.TICK_MS + 8.0 for s in samples),
                button_frames=(),
                dashboard_frames=(),
                bus_frames={0x284: frames},
            )

        recorded = timing(lambda _tick, s: round(s.speed_kmh * 10) * 10 + 3)
        (run,) = audit.audit_hold(samples, SPEED_SETTINGS, timing=recorded)
        checked = sum(samples[i].speed_sample is not None for i in active_indices(samples))
        self.assertEqual(run.failures, ())
        self.assertEqual(run.speed_source_ticks, checked)
        self.assertIsNone(audit.audit_hold(samples, SPEED_SETTINGS)[0].speed_source_ticks)
        # A snapshot after the CANCEL edge, whose speed bounds no target.
        index = [i for i in active_indices(samples) if samples[i].speed_sample is not None][2]
        tick = samples[index].tick
        mismatch = changed(samples, index, speed_sample=samples[index].speed_sample + 40)
        (run,) = audit.audit_hold(mismatch, SPEED_SETTINGS, timing=recorded)
        self.assertEqual(failed_ticks(run), {tick})
        # The receiver maps the invalid word to zero; a zero sample of an
        # invalid frame matches no valid frame.
        window = range(tick - MODEL_CALIBRATION.speed_frame_age_limit - 2, tick + 1)
        invalid = timing(
            lambda frame_tick, s: 0xFFFF if frame_tick in window else round(s.speed_kmh * 10) * 10
        )
        zero = changed(samples, index, speed_sample=0)
        (run,) = audit.audit_hold(zero, SPEED_SETTINGS, timing=invalid)
        self.assertIn(tick, failed_ticks(run))

    def test_a_q_without_an_applied_command_fails(self):
        samples = configure(speed_run(), *RL6_RELEASE)
        index = next(
            i for i, s in enumerate(samples) if s.phase == model.Phase.ACTIVE and s.cut_fraction
        )
        status = samples[index].status & ~(1 << audit.STATUS_READY_BIT)
        (run,) = audit.audit_hold(changed(samples, index, status=status), SPEED_SETTINGS)
        self.assertIn(samples[index].tick, failed_ticks(run))

    def test_a_run_without_the_hold_views_is_a_coverage_gap(self):
        # The ECU installs configuration 0 at every start; a run before the
        # host selects a hold configuration again carries no hold view.
        default = configure(speed_run(), DEFAULT_PAGE)
        audited = configure(speed_run(), *RL6_INPUTS)
        active = active_indices(default)
        (reference,) = audit.audit_hold(audited, SPEED_SETTINGS)
        shift = default[-1].tick + 1
        cases = {
            "default configuration before an audited run": (
                default + [replace(s, tick=s.tick + shift) for s in audited],
                audit.CoverageGap(len(active), len(active), (0,)),
                1,
            ),
            "historical configuration": (
                launch_law(speed_run()),
                audit.CoverageGap(len(active), len(active), (1,)),
                0,
            ),
            "page change inside the run": (
                default[: active[3]] + audited[active[3] :],
                audit.CoverageGap(3, len(active), (0,)),
                0,
            ),
        }
        for name, (samples, gap, audited_runs) in cases.items():
            with self.subTest(name):
                run, *others = audit.audit_hold(samples, SPEED_SETTINGS)
                self.assertEqual(run.gap, gap)
                self.assertEqual(run.checked_ticks, 0)
                self.assertEqual(run.failures, ())
                self.assertIsNotNone(run.abort_reason)
                self.assertEqual(run.abort_reason, reference.abort_reason)
                self.assertEqual(len(others), audited_runs)
                for other in others:
                    self.assertIsNone(other.gap)
                    self.assertEqual(other.failures, ())
                    self.assertEqual(other.input_ticks, reference.input_ticks)

    def test_the_report_continues_after_a_coverage_gap(self):
        default = audit.Capture(
            Path("default.mlg"), "0" * 64, tuple(configure(speed_run(), DEFAULT_PAGE))
        )
        hold = audit.Capture(Path("hold.mlg"), "1" * 64, tuple(configure(speed_run(), *RL6_INPUTS)))
        with (
            mock.patch.object(audit, "read_calibration", return_value=SPEED_SETTINGS),
            mock.patch.object(audit, "read_capture", side_effect=[default, hold]),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            status = audit.main(["--image", "image.bin", "default.mlg", "hold.mlg"])
        active = len(active_indices(default.samples))
        text = output.getvalue()
        self.assertEqual(status, 1)
        self.assertIn(
            f"coverage gap: {active} of {active} ACTIVE snapshots carry no hold"
            " field, configuration 0; the run is unchecked",
            text,
        )
        self.assertIn(f"hold.mlg sha256={'1' * 64} runs=1", text)
        self.assertEqual(text.count("coverage gap:"), 1)


if __name__ == "__main__":
    unittest.main()
