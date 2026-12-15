"""Unit tests for MapSelectionAudit on CAN Telemetry v3 Multi-ID captures."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from tools.logs import can_telemetry, telemetry_acceptance as audit
from tools.logs.tests.test_telemetry_acceptance import write_capture


DISPLAY_OFF = 0x02
DISPLAY_ON = 0x42
FRAME_0X551_PERIOD = 0.1024
PHASE_SECONDS = 0.205


def feedback_frames(released, pulses, *, delay=0.09, until=3.0):
    """0x551 frames with pulses ON/OFF phases after a release."""
    first = released + delay
    time = released + 0.03
    frames = []
    while time < released + until:
        offset = time - first
        on = (
            0 <= offset < 2 * PHASE_SECONDS * pulses
            and offset % (2 * PHASE_SECONDS) < PHASE_SECONDS
        )
        frames.append((time, DISPLAY_ON if on else DISPLAY_OFF))
        time += FRAME_0X551_PERIOD
    return frames


def scenario(
    wanted=2,
    *,
    pulses=None,
    actual_map=None,
    lose_index=False,
    lose_feedback=False,
    unexpected_change=False,
    steady_on=False,
    mil_feedback=False,
):
    """Modify the v3 wire demo with a map-selection gesture and bus feedback."""
    schema = can_telemetry.load_schema()
    map_field = next(f for f in schema["fields"] if f["name"] == "active_map_index")
    map_can_id = 0x6F0 + map_field["frame"]
    map_offset = map_field["offset"]

    button_events = [(1.0, 0x20), (1.2, 0x08)]
    for tap in range(wanted):
        button_events.extend(((1.4 + tap * 0.25, 0x02), (1.5 + tap * 0.25, 0x08)))
    released = 1.6 + (wanted - 1) * 0.25
    button_events.append((released, 0x20))
    button_times = [time for time, _code in button_events]
    feedback = feedback_frames(released, wanted if pulses is None else pulses, until=4)
    feedback_times = [time for time, _code in feedback]
    target = wanted if actual_map is None else actual_map

    def mutate(_tick, frames):
        time = frames[0].timestamp
        button = button_events[bisect_right(button_times, time) - 1][1]
        feedback_position = bisect_right(feedback_times, time) - 1
        display = feedback[feedback_position][1] if feedback_position >= 0 else 0x02
        if steady_on and time > released + 0.09:
            display = 0x42
        index = 0 if time < released + 0.02 else target - 1
        if unexpected_change and time > 6:
            index = 3
        result = []
        for frame in frames:
            data = bytearray(frame.data)
            if frame.arbitration_id == 0x239:
                data[3] = button
            elif frame.arbitration_id == 0x551:
                if lose_feedback and released < time < released + 1:
                    continue
                if mil_feedback:
                    data[3] = 0xA0 if ((display >> 4) & 0x07) == 4 else 0x80
                    data[5] = 0x02
                else:
                    data[5] = display
            elif frame.arbitration_id == map_can_id:
                if lose_index:
                    continue
                data[map_offset] = index & 0xFF
            result.append(replace(frame, data=bytes(data)))
        return result

    return mutate


class MapSelectionAuditV3Test(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def capture(self, name="sample", ticks=range(1, 701), **options):
        return write_capture(self.root / name, ticks=ticks, mutate=scenario(**options))

    def audit(self, files, **options):
        trc, mlg, baseline = files
        return audit.audit_capture(
            trc,
            mlg,
            bitrate=500000,
            baseline=baseline,
            cadence_tolerance_ms=0.001,
            can_capture_evidence="Synthetic fixture captures CAN notifications",
            **options,
        )

    def test_each_map_requires_both_pulses_and_the_verified_index(self):
        for wanted in range(1, 6):
            with self.subTest(wanted=wanted):
                result = self.audit(
                    self.capture(str(wanted), wanted=wanted),
                    expected_maps=[wanted],
                )
                section = result["map_selection"]
                self.assertEqual(section["status"], "PASS", section)
                self.assertEqual(section["covered_maps"], [wanted])
                row = section["gestures"][0]
                self.assertEqual(row["after_indices"], [wanted - 1])
                self.assertEqual(row["feedback"]["pulses"], wanted)
                self.assertEqual(result["status"], "PASS")

    def test_mil_feedback_confirms_map_selection(self):
        result = self.audit(
            self.capture("mil", wanted=3, mil_feedback=True),
            expected_maps=[3],
        )
        self.assertEqual(result["map_selection"]["status"], "PASS")

    def test_mismatched_feedback_is_a_failure(self):
        section = self.audit(self.capture(wanted=3, pulses=2))["map_selection"]
        self.assertEqual(section["status"], "FAIL")
        self.assertEqual(section["gestures"][0]["outcome"], "FEEDBACK_MISMATCH")

    def test_actual_index_disagrees_despite_correct_pulses(self):
        section = self.audit(self.capture(wanted=3, actual_map=2))["map_selection"]
        self.assertEqual(section["status"], "FAIL")
        self.assertEqual(section["gestures"][0]["outcome"], "INDEX_MISMATCH")

    def test_no_confirmation_distinguishes_no_acceptance_from_missing_feedback(self):
        for name, actual, outcome in (
            ("unchanged", 1, "NOT_ACCEPTED"),
            ("changed", 2, "FEEDBACK_MISSING"),
        ):
            with self.subTest(name=name):
                section = self.audit(
                    self.capture(name, pulses=0, actual_map=actual)
                )["map_selection"]
                self.assertEqual(section["gestures"][0]["outcome"], outcome)
                self.assertEqual(section["status"], "FAIL")

    def test_inferred_dashboard_map_does_not_replace_the_published_index(self):
        section = self.audit(self.capture(lose_index=True))["map_selection"]
        self.assertEqual(section["fresh_index_samples"], 0)
        self.assertEqual(section["status"], "INCOMPLETE")

    def test_missing_feedback_samples_and_cut_feedback_remain_incomplete(self):
        section = self.audit(self.capture(lose_feedback=True))["map_selection"]
        self.assertEqual(section["status"], "INCOMPLETE")
        section = self.audit(self.capture("tail", ticks=range(1, 111)))["map_selection"]
        self.assertEqual(section["status"], "INCOMPLETE")

    def test_steady_shared_display_state_is_not_counted_as_feedback(self):
        section = self.audit(self.capture(steady_on=True))["map_selection"]
        self.assertEqual(section["status"], "INCOMPLETE")
        self.assertEqual(section["gestures"][0]["feedback"]["status"], "uncountable")

    def test_invalid_index_is_not_folded_to_map_one(self):
        section = self.audit(self.capture(actual_map=7))["map_selection"]
        self.assertEqual(section["status"], "FAIL")
        self.assertEqual(section["gestures"][0]["outcome"], "INVALID_INDEX")

    def test_unrequested_index_change_and_missing_planned_map_are_visible(self):
        section = self.audit(self.capture(unexpected_change=True))["map_selection"]
        self.assertEqual(section["status"], "INCOMPLETE")
        self.assertEqual(len(section["unmatched_index_changes"]), 1)
        section = self.audit(
            self.capture("planned"), expected_maps=[1, 2]
        )["map_selection"]
        self.assertEqual(section["missing_expected_maps"], [1])
        self.assertEqual(section["status"], "INCOMPLETE")


if __name__ == "__main__":
    unittest.main()
