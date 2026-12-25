"""Unit tests for Rotational Idle configuration, rotator uniformity, FSM, and composition."""

from __future__ import annotations

import unittest
from dataclasses import replace
from typing import Any
from unittest import mock

from romcore import rom_checksums

from patches import (
    build_rom,
    extract_calibration,
    runtime_endpoints,
    runtime_targets,
)
from patches.rotational_idle import rotational_idle as ri
from patches.rotational_idle import (
    rotational_idle_assembly,
    rotational_idle_compose,
    rotational_idle_layout,
)


def _base_inputs(**overrides: Any) -> ri.TickInputs:
    defaults: dict[str, Any] = {
        "current_map_slot": 0,
        "ascd_main_on": False,
        "rl_phase": 0,
        "menu_open": False,
        "resume_accel_held": False,
        "stationary_ok": True,
        "pedal_pressed": False,
        "brake_pressed": False,
        "pn_ok": True,
        "rpm_native": 96,  # 1200 RPM
        "p0335_fault": False,
    }
    defaults.update(overrides)
    return ri.TickInputs(**defaults)


def _active_cal(**overrides: Any) -> ri.Calibration:
    slots = (
        ri.SlotConfig(target_rpm_native=56, air_add_native=180, fixed_ign_cmd=100),
        ri.SlotConfig(target_rpm_native=88, air_add_native=240, fixed_ign_cmd=95),
        ri.SlotConfig(target_rpm_native=64, air_add_native=140, fixed_ign_cmd=105),
        ri.SlotConfig(target_rpm_native=56, air_add_native=180, fixed_ign_cmd=100),
        ri.SlotConfig(target_rpm_native=56, air_add_native=180, fixed_ign_cmd=100),
    )
    defaults: dict[str, Any] = {
        "enabled_maps": 0b00011,  # Maps 1 and 2 enabled
        "q_max": 192,
        "kp_q8": 32,
        "ki_q8": 8,
        "slots": slots,
    }
    defaults.update(overrides)
    return ri.Calibration(**defaults)


class RotationalIdleConfigTests(unittest.TestCase):
    def test_roundtrip_default_and_custom_calibration(self):
        for cal in (ri.Calibration(), _active_cal()):
            raw = cal.to_bytes()
            self.assertEqual(len(raw), ri.CONFIG_SIZE)
            decoded = ri.Calibration.from_bytes(raw)
            self.assertEqual(decoded, cal)

    def test_rejects_bad_sentinels_magic_and_bounds(self):
        raw = bytearray(_active_cal().to_bytes())
        bad_magic = bytes(b"XXXX" + raw[4:])
        with self.assertRaises(ValueError):
            ri.Calibration.from_bytes(bad_magic)
        bad_head = bytearray(raw)
        bad_head[ri.HEAD_SENTINEL_OFFSET] ^= 0x01
        with self.assertRaises(ValueError):
            ri.Calibration.from_bytes(bytes(bad_head))
        bad_tail = bytearray(raw)
        bad_tail[ri.TAIL_SENTINEL_OFFSET] ^= 0x01
        with self.assertRaises(ValueError):
            ri.Calibration.from_bytes(bytes(bad_tail))
        self.assertFalse(replace(_active_cal(), q_max=218).is_valid())
        self.assertFalse(replace(_active_cal(), kp_q8=1025).is_valid())
        bad_slot = replace(_active_cal().slots[0], fixed_ign_cmd=121)
        self.assertFalse(
            replace(_active_cal(), slots=(bad_slot, *_active_cal().slots[1:])).is_valid()
        )
        bad_air = replace(_active_cal().slots[0], air_add_native=501)
        self.assertFalse(
            replace(_active_cal(), slots=(bad_air, *_active_cal().slots[1:])).is_valid()
        )
        bad_rpm = replace(_active_cal().slots[0], target_rpm_native=31)
        self.assertFalse(
            replace(_active_cal(), slots=(bad_rpm, *_active_cal().slots[1:])).is_valid()
        )


class RotatorUniformityTests(unittest.TestCase):
    def test_exact_cut_fraction_and_six_cylinder_symmetry(self):
        # Verify EVERY single valid q in 0..217 (including 1/6, 1/3, 1/2, 2/3, 5/6).
        for q in range(ri.MAX_Q_LIMIT + 1):
            rot = ri.RotatorState()
            cyl_cuts = [0] * 6
            max_streak = [0] * 6
            cur_streak = [0] * 6
            total_cycles = 6 * 256
            for step_idx in range(total_cycles * 6):
                cyl = step_idx % 6
                mask = 1 << cyl
                cut = rot.step(mask, True, q)
                if cut:
                    cyl_cuts[cyl] += 1
                    cur_streak[cyl] += 1
                    max_streak[cyl] = max(max_streak[cyl], cur_streak[cyl])
                else:
                    cur_streak[cyl] = 0
            expected_per_cyl = (total_cycles * q) // 256
            # Exact zero-skew balance across all 6 cylinders and both banks for every q!
            self.assertEqual(cyl_cuts, [expected_per_cyl] * 6, f"skew at q={q}: {cyl_cuts}")
            bank1 = cyl_cuts[0] + cyl_cuts[2] + cyl_cuts[4]
            bank2 = cyl_cuts[1] + cyl_cuts[3] + cyl_cuts[5]
            self.assertEqual(bank1, bank2, f"bank imbalance at q={q}")
            if q == 128:
                # At 50% cut, no cylinder ever skips two consecutive firing events!
                self.assertEqual(max(max_streak), 1)

    def test_inactive_never_cuts_and_counts_quiet_events(self):
        rot = ri.RotatorState()
        for i in range(20):
            self.assertFalse(rot.step(1 << (i % 6), False, 200))
        self.assertEqual(rot.total_events, 20)
        self.assertEqual(rot.total_cuts, 0)
        self.assertEqual(rot.quiet_events, 20)


class StateMachineTests(unittest.TestCase):
    def _hold_to_toggle(self, cal, state, **inp_overrides):
        for _ in range(ri.HOLD_TICKS):
            ri.step_tick(cal, state, _base_inputs(resume_accel_held=True, **inp_overrides))
        ri.step_tick(cal, state, _base_inputs(resume_accel_held=False, **inp_overrides))

    def test_toggle_on_active_ramp_pi_and_toggle_off(self):
        cal = _active_cal()
        state = ri.RuntimeState()
        self._hold_to_toggle(cal, state, rpm_native=80)
        self.assertEqual(state.phase, ri.Phase.ACTIVE)
        self.assertEqual(state.ri_cut_enable, 1)
        self.assertEqual(state.ri_ign_active, 1)
        self.assertEqual(state.ri_ign_cmd, 100)
        self.assertEqual(state.ri_suppress_trims, 1)
        self.assertEqual(state.misfire_owned, 1)

        # Let air ramp reach 180 (step 4 -> 45 ticks) and PI build q above 0.
        for _ in range(50):
            ri.step_tick(cal, state, _base_inputs(rpm_native=80))
        self.assertEqual(state.ri_air_cmd, 180)
        self.assertGreater(state.ri_q_cmd, 0)

        # Toggle off -> immediate cut=0, ign=0, air ramps down, then cooldown.
        self._hold_to_toggle(cal, state, rpm_native=80)
        self.assertEqual(state.phase, ri.Phase.RAMP_OUT)
        self.assertEqual(state.abort_reason, ri.AbortReason.USER_TOGGLE_OFF)
        self.assertEqual(state.ri_cut_enable, 0)
        self.assertEqual(state.ri_q_cmd, 0)
        self.assertEqual(state.ri_ign_active, 0)
        self.assertEqual(state.misfire_release_req, 1)

        for _ in range(35):
            ri.step_tick(cal, state, _base_inputs(rpm_native=60))
        self.assertEqual(state.phase, ri.Phase.COOLDOWN)
        self.assertEqual(state.ri_air_cmd, 0)
        self.assertEqual(state.ri_suppress_trims, 1)

        # Simulate ISR clearing misfire ownership after 14 quiet events.
        state.misfire_owned = 0
        state.misfire_release_req = 0
        for _ in range(ri.COOLDOWN_TICKS + 5):
            ri.step_tick(cal, state, _base_inputs(rpm_native=60))
        self.assertEqual(state.phase, ri.Phase.IDLE)
        self.assertEqual(state.ri_suppress_trims, 0)

    def test_empty_enabled_maps_denies_with_mode_off(self):
        cal = _active_cal(enabled_maps=0)
        state = ri.RuntimeState()
        self._hold_to_toggle(cal, state, rpm_native=80)
        self.assertEqual(state.phase, ri.Phase.IDLE)
        self.assertEqual(state.abort_reason, ri.AbortReason.MODE_OFF)

    def test_live_slot_switch_and_menu_arbitration(self):
        cal = _active_cal()
        state = ri.RuntimeState()
        self._hold_to_toggle(cal, state, current_map_slot=0)
        self.assertEqual(state.active_slot, 0)
        # While menu is open, slot changes and RESUME/ACCEL holds do not disturb RI.
        for _ in range(ri.HOLD_TICKS + 5):
            ri.step_tick(
                cal,
                state,
                _base_inputs(current_map_slot=1, menu_open=True, resume_accel_held=True),
            )
        self.assertEqual(state.phase, ri.Phase.ACTIVE)
        self.assertEqual(state.active_slot, 0)
        # Menu closes on enabled Map 2 (0-based index 1) -> smooth transition.
        ri.step_tick(cal, state, _base_inputs(current_map_slot=1, menu_open=False))
        self.assertEqual(state.phase, ri.Phase.ACTIVE)
        self.assertEqual(state.active_slot, 1)
        self.assertEqual(state.target_rpm_native, 88)
        self.assertEqual(state.ri_ign_cmd, 95)
        # Menu closes on disabled Map 3 (0-based index 2) -> safe exit to RAMP_OUT.
        ri.step_tick(cal, state, _base_inputs(current_map_slot=2, menu_open=False))
        self.assertEqual(state.phase, ri.Phase.RAMP_OUT)
        self.assertEqual(state.abort_reason, ri.AbortReason.SLOT_DISABLED)

    def test_zero_based_slot_bounds_and_map5_access(self):
        cal = _active_cal(enabled_maps=0b11110)  # Maps 2..5 enabled, Map 1 disabled
        state = ri.RuntimeState()
        self._hold_to_toggle(cal, state, current_map_slot=0)
        self.assertEqual(state.phase, ri.Phase.IDLE)
        self.assertEqual(state.abort_reason, ri.AbortReason.SLOT_DISABLED)
        state = ri.RuntimeState()
        self._hold_to_toggle(cal, state, current_map_slot=1)
        self.assertEqual(state.phase, ri.Phase.ACTIVE)
        self.assertEqual(state.active_slot, 1)
        ri.step_tick(cal, state, _base_inputs(current_map_slot=4))
        self.assertEqual(state.phase, ri.Phase.ACTIVE)
        self.assertEqual(state.active_slot, 4)
        ri.step_tick(cal, state, _base_inputs(current_map_slot=5))
        self.assertEqual(state.phase, ri.Phase.RAMP_OUT)
        self.assertEqual(state.abort_reason, ri.AbortReason.SLOT_DISABLED)

    def test_safety_gates_fail_closed(self):
        cal = _active_cal()
        cases = (
            ({"ascd_main_on": True}, ri.AbortReason.ASCD_MAIN_ON),
            ({"rl_phase": 1}, ri.AbortReason.RL_NOT_IDLE),
            ({"stationary_ok": False}, ri.AbortReason.NOT_STATIONARY),
            ({"pedal_pressed": True}, ri.AbortReason.PEDAL_PRESSED),
            ({"brake_pressed": True}, ri.AbortReason.BRAKE_PRESSED),
            ({"pn_ok": False}, ri.AbortReason.NOT_PN),
            ({"rpm_native": 31}, ri.AbortReason.RPM_LOW),
            ({"rpm_native": 241}, ri.AbortReason.RPM_HIGH),
            ({"p0335_fault": True}, ri.AbortReason.ECU_FAULT),
        )
        for overrides, expected in cases:
            state = ri.RuntimeState()
            self._hold_to_toggle(cal, state)
            self.assertEqual(state.phase, ri.Phase.ACTIVE)
            ri.step_tick(cal, state, _base_inputs(**overrides))
            self.assertEqual(state.phase, ri.Phase.RAMP_OUT, f"overrides={overrides}")
            self.assertEqual(state.abort_reason, expected)
            self.assertEqual(state.ri_cut_enable, 0)
            self.assertEqual(state.ri_q_cmd, 0)
            self.assertEqual(state.ri_ign_active, 0)


class RotationalIdleCompositionTests(unittest.TestCase):
    def test_layout_assembly_and_composition(self):
        layout = rotational_idle_layout.load_layout()
        rotational_idle_assembly.validate_assembly_sources(layout)
        comp = rotational_idle_compose.compose(layout=layout)
        self.assertEqual(len(comp.data), 0x100000)
        self.assertEqual(comp.diagnostic_count, 5)
        self.assertEqual(comp.code_entry_count, 12)
        self.assertEqual(comp.sha256, layout.expected_composition_sha256)


class RotationalIdleBuilderAndTransferTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.target = runtime_targets.load_runtime_target("JK08A")
        cls.stock = cls.target.stock_image.data

    def test_profile_parse_build_extract_and_apply_round_trip(self):
        base = build_rom.builtin_profile("JK08A")
        custom_ri = ri.Calibration(
            enabled_maps=0x03,
            q_max=180,
            kp_q8=40,
            ki_q8=10,
            slots=(
                ri.SlotConfig(target_rpm_native=56, air_add_native=150, fixed_ign_cmd=100),
                ri.SlotConfig(target_rpm_native=88, air_add_native=260, fixed_ign_cmd=96),
                ri.SlotConfig(),
                ri.SlotConfig(),
                ri.SlotConfig(),
            ),
        )
        text = build_rom.profile_text(
            "ri-custom",
            "JK08A",
            base.calibration,
            base.telemetry,
            rotational_idle_cfg=custom_ri,
        )
        self.assertIn("[rotational_idle]", text)
        parsed = build_rom.parse_profile(text.encode("utf-8"), "ri.toml")
        self.assertEqual(parsed.rotational_idle, custom_ri)
        self.assertTrue(parsed.rotational_idle_explicit)

        built = build_rom.build_image(self.stock, rom="JK08A", profile=parsed)
        self.assertEqual(built.rotational_idle_configuration, custom_ri.to_bytes())
        self.assertGreater(built.rotational_idle_instruction_count, 1000)
        self.assertEqual(built.rotational_idle_diagnostic_count, 5)

        extraction = extract_calibration.extract(built.data, rom="JK08A")
        self.assertEqual(extraction.rotational_idle, custom_ri)
        extracted_text = extract_calibration.profile_bytes(extraction, "extracted")
        self.assertEqual(
            build_rom.parse_profile(extracted_text, "extracted").rotational_idle,
            custom_ri,
        )

        upgraded = build_rom.upgrade_image(built.data, rom="JK08A")
        self.assertEqual(upgraded.data, built.data)

    def test_pre_rotational_idle_image_upgrades_cleanly(self):
        built = build_rom.build_image(self.stock, rom="JK08A").data
        without_lt = runtime_endpoints.strip_live_tuning_endpoint(
            built,
            self.target.live_tuning_layout,
            "current",
            self.target.checksum_layout,
        )
        assert self.target.rotational_idle_layout is not None
        legacy = runtime_endpoints.strip_rotational_idle_endpoint(
            without_lt,
            self.target.rotational_idle_layout,
            "current",
            self.target.checksum_layout,
        )
        classification = runtime_endpoints.classify_runtime(legacy, self.target, "legacy")
        self.assertEqual(classification.rotational_idle, "absent")
        self.assertEqual(classification.telemetry, "current")
        upgraded = build_rom.upgrade_image(legacy, rom="JK08A")
        self.assertEqual(upgraded.data, built)

    def test_damaged_rotational_idle_is_rejected(self):
        assert self.target.rotational_idle_layout is not None
        built = bytearray(build_rom.build_image(self.stock, rom="JK08A").data)
        built[self.target.rotational_idle_layout.configuration.start] ^= 0xFF
        damaged = bytes(rom_checksums.recalculate(built, self.target.checksum_layout))
        with self.assertRaisesRegex(
            extract_calibration.ExtractionError,
            "partial or unknown Rotational Idle state",
        ):
            extract_calibration.extract(damaged, rom="JK08A")

    def test_historical_rotational_idle_endpoint_classifies_and_upgrades(self):
        layout = self.target.rotational_idle_layout
        assert layout is not None
        unit_keys = {u.key for u in layout.assembly_units}
        registered = runtime_endpoints.HISTORICAL_ROTATIONAL_IDLE_ENDPOINTS
        self.assertIn("ricf-v2-pre-can-pn", registered)
        self.assertIn("ricf-v2-can-pn", registered)
        self.assertIn("ricf-v2-isc-freeze", registered)
        for key, digests in registered.items():
            self.assertEqual(set(digests), unit_keys, key)
            for digest in digests.values():
                self.assertEqual(len(digest), 64, key)
        # Reconstruct a pre-ISC-freeze historical image (erased isc_freeze,
        # pre-tail-jump ri_startup_wrapper, and stock ISC hooks) on top of a
        # pre-Live-Tuning base, and verify both classification and upgrade.
        built_5layer = build_rom.build_image(self.stock, rom="JK08A").data
        base_4layer = runtime_endpoints.strip_live_tuning_endpoint(
            built_5layer,
            self.target.live_tuning_layout,
            "current",
            self.target.checksum_layout,
        )
        built_pre_isc = bytearray(base_4layer)
        isc_unit = layout.assembly_unit_by_key["isc_freeze"]
        built_pre_isc[isc_unit.span.start : isc_unit.span.end] = bytes([0xFF]) * isc_unit.span.size
        wrappers_unit = layout.assembly_unit_by_key["wrappers"]
        pre_tail_jump_startup = bytes.fromhex(
            "4f22d106e000e2102102710442108bfbd003400b00094f26000b0009ffff6200"
            "000d42f0ffffffffffffffffffffffff"
        )
        built_pre_isc[
            wrappers_unit.span.start : wrappers_unit.span.start + len(pre_tail_jump_startup)
        ] = pre_tail_jump_startup
        self.assertEqual(layout.byte_order, "big")
        for hook_key in ("isc_learning", "isc_feedback"):
            hook = layout.hook_by_key[hook_key]
            built_pre_isc[hook.address : hook.address + hook.width] = hook.stock.to_bytes(
                hook.width, "big"
            )
        pre_isc_image = bytes(rom_checksums.recalculate(built_pre_isc, self.target.checksum_layout))
        pre_isc_digests = {
            u.key: runtime_endpoints.sha256(pre_isc_image[u.span.start : u.span.end])
            for u in layout.assembly_units
        }
        with (
            mock.patch.dict(
                runtime_endpoints.HISTORICAL_ROTATIONAL_IDLE_ENDPOINTS,
                {"ricf-v2-pre-isc-synthetic": pre_isc_digests},
            ),
            mock.patch.dict(
                runtime_endpoints.HISTORICAL_ROTATIONAL_IDLE_STOCK_HOOKS,
                {"ricf-v2-pre-isc-synthetic": runtime_endpoints.PRE_ISC_FREEZE_STOCK_HOOKS},
            ),
        ):
            can_pn_cls = runtime_endpoints.classify_runtime(
                pre_isc_image, self.target, "ricf-v2-pre-isc-synthetic"
            )
            self.assertEqual(can_pn_cls.rotational_idle, "ricf-v2-pre-isc-synthetic")
            self.assertEqual(can_pn_cls.rolling, "current")
            self.assertEqual(can_pn_cls.telemetry, "current")
            self.assertEqual(
                build_rom.upgrade_image(pre_isc_image, rom="JK08A").data,
                built_5layer,
            )

        # Verify synthetic historical endpoint with all current hooks too.
        built = bytearray(base_4layer)
        engine = layout.assembly_unit_by_key["engine"]
        built[engine.span.start] ^= 0x01
        historical_image = bytes(rom_checksums.recalculate(built, self.target.checksum_layout))
        fake_digests = {
            u.key: runtime_endpoints.sha256(historical_image[u.span.start : u.span.end])
            for u in layout.assembly_units
        }
        with mock.patch.dict(
            runtime_endpoints.HISTORICAL_ROTATIONAL_IDLE_ENDPOINTS,
            {"ricf-v2-synthetic": fake_digests},
        ):
            classification = runtime_endpoints.classify_runtime(
                historical_image, self.target, "historical"
            )
            self.assertEqual(classification.rotational_idle, "ricf-v2-synthetic")
            self.assertEqual(classification.rolling, "current")
            self.assertEqual(classification.telemetry, "current")
            upgraded = build_rom.upgrade_image(historical_image, rom="JK08A")
            self.assertEqual(upgraded.data, built_5layer)

    def test_relocated_rom_rejects_custom_rotational_idle_profile(self):
        jk00d = runtime_targets.load_runtime_target("JK00D")
        base = build_rom.builtin_profile("JK00D")
        custom_ri = ri.Calibration(enabled_maps=0x01)
        profile = build_rom.Profile(
            name="unsupported",
            rom="JK00D",
            calibration=base.calibration,
            telemetry=base.telemetry,
            source="test",
            sha256=None,
            rotational_idle=custom_ri,
            rotational_idle_explicit=True,
        )
        with self.assertRaisesRegex(
            build_rom.BuildError, "Rotational Idle settings are not supported"
        ):
            build_rom.build_image(jk00d.stock_image.data, rom="JK00D", profile=profile)


if __name__ == "__main__":
    unittest.main()
