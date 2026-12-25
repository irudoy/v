"""Unit and scenario tests for the LCCF v1 Launch Control reference model."""

from __future__ import annotations

from dataclasses import replace

import pytest

from patches.launch_control import launch_control as lc

STOCK_F_AXIS = (0, 3, 6, 9, 12, 15, 18, 21, 24, 27, 30, 33, 36, 39, 42, 45)
STOCK_F_VALUES = (0, 1, 4, 9, 16, 25, 36, 49, 64, 81, 100, 121, 144, 169, 196, 225)


def _table() -> lc.EfficiencyTable:
    return lc.EfficiencyTable.from_curve(STOCK_F_AXIS, STOCK_F_VALUES)


def _calibration(**overrides) -> lc.Calibration:
    slots = (
        lc.Slot(),
        lc.Slot(
            stationary_rpm_native=320,
            stationary_soft_width_native=20,
            rolling_ki=4,
            stationary_trim=40,
            rolling_trim=20,
            floor_command=120,
        ),
        lc.Slot(
            stationary_rpm_native=240,
            stationary_soft_width_native=0,
            rolling_ki=2,
            stationary_trim=30,
            rolling_trim=25,
            floor_command=120,
        ),
        lc.Slot(),
        lc.Slot(),
    )
    base = lc.Calibration(
        stationary_enable_mask=0b00110,  # Maps 2 & 3
        rolling_enable_mask=0b00110,  # Maps 2 & 3
        slots=slots,
    )
    return replace(base, **overrides)


def _stationary_inputs(**overrides) -> lc.Inputs:
    base = lc.Inputs(
        active_index=1,
        brake_pressed=True,
        stationary_live=True,
        accel_pressed=True,
        speed=0,
        speed_wire_word=0,
        speed_frame_age=1,
        hcan1_state=lc.HCAN1_INITIALIZED_MASK,
        port_input_state=lc.PL4_READY_MASK,
        rpm_native=160,  # 2000 RPM
        pedal=150,
        coolant=135,
    )
    return replace(base, **overrides)


def _rolling_inputs(**overrides) -> lc.Inputs:
    base = lc.Inputs(
        active_index=1,
        button=lc.BUTTON_CANCEL,
        brake_pressed=False,
        stationary_live=False,
        accel_pressed=True,
        speed=500,  # 50.0 km/h
        speed_wire_word=5000,
        speed_frame_age=1,
        hcan1_state=lc.HCAN1_INITIALIZED_MASK,
        port_input_state=lc.PL4_READY_MASK,
        rpm_native=280,  # 3500 RPM
        pedal=150,
        coolant=135,
    )
    return replace(base, **overrides)


def test_lccf_v1_binary_roundtrip_and_bounds():
    cal = _calibration()
    assert cal.is_valid()
    raw = cal.to_bytes()
    assert len(raw) == lc.CONFIG_SIZE == 110
    assert raw[:4] == b"LCCF"
    assert lc.Calibration.from_bytes(raw) == cal

    # Invalid magic, version, sentinels, and cross-field ordering must fail.
    assert not replace(cal, magic=b"RLCF").is_valid()
    assert not replace(cal, schema_version=2).is_valid()
    assert not replace(cal, head_sentinel=0x1234).is_valid()
    assert not replace(cal, tail_sentinel=0x1234).is_valid()
    assert not replace(cal, rolling_min_speed=cal.stationary_max_speed - 1).is_valid()
    assert not replace(cal, live_rpm_min_native=cal.min_rpm_native).is_valid()
    assert not replace(cal, live_rpm_max_native=lc.LIVE_RPM_MAX_CAP + 1).is_valid()
    # Soft width must stay strictly below live_rpm_min - min_rpm across all live offsets.
    bad_slot = replace(
        cal.slots[1], stationary_soft_width_native=cal.live_rpm_min_native - cal.min_rpm_native
    )
    assert not replace(cal, slots=(cal.slots[0], bad_slot, *cal.slots[2:])).is_valid()


def test_stationary_brake_gas_activation_approach_trim_and_brake_release():
    cal = _calibration(stationary_trim_band_native=32)  # 400 RPM approach band
    table = _table()
    state = lc.RuntimeState()

    # Activate at 2000 RPM (160 native), target 4000 RPM (320 native) -> below approach band.
    res = lc.step(state, _stationary_inputs(rpm_native=160), cal, table)
    state = res.state
    assert state.phase == lc.Phase.ACTIVE
    assert state.branch == lc.Branch.STATIONARY
    assert state.target_rpm_native == 320
    assert state.active_max_trim == 0  # full stock timing during spool-up

    # Ignition adapter must keep stock command while below approach band.
    state = lc.ignition_step(state, 80, cal, table)
    assert state.effective_command == 80
    assert state.applied_trim == 0
    assert state.cut_fraction == 0

    # Enter approach band at 3600 RPM (288 native == 320 - 32): 40 deg trim engages, cut still 0.
    res = lc.step(state, _stationary_inputs(rpm_native=288), cal, table)
    state = lc.ignition_step(res.state, 80, cal, table)
    assert state.active_max_trim == 40
    assert state.effective_command == 120  # 80 + 40 capped at floor 120
    assert state.applied_trim == 40
    assert state.cut_fraction == 0

    # Inside soft zone (310 native -> error = -10, width = 20 -> p = 500, q = 500).
    res = lc.step(state, _stationary_inputs(rpm_native=310), cal, table)
    state = lc.ignition_step(res.state, 80, cal, table)
    assert state.law_output == 500
    assert state.cut_fraction == 500
    assert state.applied_trim == 40

    # Release brake while keeping pedal WOT -> immediate release to COOLDOWN.
    res = lc.step(
        state, _stationary_inputs(rpm_native=315, brake_pressed=False, pedal=170), cal, table
    )
    state = res.state
    assert state.phase == lc.Phase.COOLDOWN
    assert state.abort_reason == lc.AbortReason.BRAKE_RELEASED
    assert state.cut_fraction == 0
    assert not state.actuation_ready

    # Rearm completes while brake remains released even with WOT pedal and rising vehicle speed.
    for _ in range(cal.rearm_ticks):
        res = lc.step(
            res.state,
            _stationary_inputs(
                brake_pressed=False,
                stationary_live=False,
                speed=300,
                speed_wire_word=3000,
                pedal=170,
            ),
            cal,
            table,
        )
    assert res.state.phase == lc.Phase.IDLE
    assert res.state.branch == lc.Branch.NONE


def test_stationary_timeout_requires_trigger_release_before_rearm():
    cal = _calibration(stationary_timeout_ticks=3, rearm_ticks=2)
    table = _table()
    state = lc.RuntimeState()
    inp = _stationary_inputs(rpm_native=200)

    # Tick 0 activates (run_ticks=0), ticks 1..2 continue, tick 3 hits timeout.
    for _ in range(4):
        state = lc.step(state, inp, cal, table).state
    assert state.phase == lc.Phase.COOLDOWN
    assert state.abort_reason == lc.AbortReason.TIMEOUT

    # Holding both brake and accelerator keeps rearm_ticks pinned at 0 (AT converter protection).
    state = lc.step(state, inp, cal, table).state
    assert state.phase == lc.Phase.COOLDOWN
    assert state.rearm_ticks == 0

    # Releasing brake while keeping pedal pressed allows rearm to finish in 2 ticks.
    released = _stationary_inputs(rpm_native=200, brake_pressed=False)
    state = lc.step(state, released, cal, table).state
    assert state.phase == lc.Phase.COOLDOWN and state.rearm_ticks == 1
    state = lc.step(state, released, cal, table).state
    assert state.phase == lc.Phase.IDLE


def test_stationary_cooldown_rearms_when_pedal_released_with_brake_held():
    cal = _calibration(rearm_ticks=3)
    table = _table()
    state = lc.RuntimeState()

    # Enter Stationary ACTIVE, then abort via PEDAL_LOW while keeping brake held.
    state = lc.step(state, _stationary_inputs(rpm_native=240, pedal=150), cal, table).state
    assert state.phase == lc.Phase.ACTIVE
    pedal_off = _stationary_inputs(
        rpm_native=240, brake_pressed=True, pedal=10, accel_pressed=False
    )
    state = lc.step(state, pedal_off, cal, table).state
    assert state.phase == lc.Phase.COOLDOWN
    assert state.abort_reason == lc.AbortReason.PEDAL_LOW

    # Holding brake with pedal exactly at stationary_min_pedal - 1 advances rearm_ticks.
    pedal_below = _stationary_inputs(
        rpm_native=240, brake_pressed=True, pedal=cal.stationary_min_pedal - 1, accel_pressed=False
    )
    state = lc.step(state, pedal_below, cal, table).state
    assert state.phase == lc.Phase.COOLDOWN and state.rearm_ticks == 1

    # Re-pressing pedal to exact stationary_min_pedal boundary resets rearm_ticks to 0.
    pedal_at_min = _stationary_inputs(
        rpm_native=240, brake_pressed=True, pedal=cal.stationary_min_pedal, accel_pressed=True
    )
    state = lc.step(state, pedal_at_min, cal, table).state
    assert state.phase == lc.Phase.COOLDOWN and state.rearm_ticks == 0

    # Keeping pedal released for full rearm_ticks returns to IDLE even with brake still held.
    for tick in range(1, cal.rearm_ticks):
        state = lc.step(state, pedal_off, cal, table).state
        assert state.phase == lc.Phase.COOLDOWN and state.rearm_ticks == tick
    state = lc.step(state, pedal_off, cal, table).state
    assert state.phase == lc.Phase.IDLE
    assert state.branch == lc.Branch.NONE

    # Immediate re-entry on next throttle press without ever releasing the brake.
    state = lc.step(
        state, _stationary_inputs(rpm_native=240, brake_pressed=True, pedal=150), cal, table
    ).state
    assert state.phase == lc.Phase.ACTIVE
    assert state.branch == lc.Branch.STATIONARY


def test_rolling_integrator_never_winds_up_positive():
    cal = _calibration()
    table = _table()
    state = lc.RuntimeState()

    # Press CANCEL at 50.0 km/h (500).
    state = lc.step(state, _rolling_inputs(speed=500, speed_wire_word=5000), cal, table).state
    state = lc.ignition_step(state, 80, cal, table)
    assert state.phase == lc.Phase.ACTIVE
    assert state.branch == lc.Branch.ROLLING
    assert state.target_speed == 500

    # Pre-throttle dip to 47.5 km/h (error = -25) for 20 ticks: integrator must stay strictly <= 0.
    for _ in range(20):
        state = lc.step(state, _rolling_inputs(speed=475, speed_wire_word=4750), cal, table).state
        assert state.integrator == 0

    # Above target (51.0 km/h, error = +10): integrator goes negative as required.
    state = lc.step(state, _rolling_inputs(speed=510, speed_wire_word=5100), cal, table).state
    assert state.integrator == -40  # -Ki(4) * e(10)

    # Below target again: negative integrator unwinds back toward 0, never exceeding 0.
    for _ in range(5):
        state = lc.step(state, _rolling_inputs(speed=480, speed_wire_word=4800), cal, table).state
    assert state.integrator == 0


def test_live_rpm_adjustment_res_set_tachometer_and_coexistence():
    cal = _calibration(rpm_step_native=8, live_rpm_min_native=144, live_rpm_max_native=336)
    table = _table()
    state = lc.RuntimeState()

    # Idle, stationary, running engine, brake held, accelerator released -> adjust permitted.
    idle_brake = _stationary_inputs(
        rpm_native=60,  # 750 RPM idle (below min_rpm_native=80, above 0)
        pedal=0,
        accel_pressed=False,
        brake_pressed=True,
        stationary_live=True,
        button=lc.BUTTON_RELEASED,
    )
    state = lc.step(state, idle_brake, cal, table).state
    assert state.adjust_status & lc.AdjustFlag.PERMITTED
    assert state.tach_display_timer == 0

    # Rising edge of RES/+ raises Map 2 target 320 -> 328 (4000 -> 4100 RPM) and arms tach.
    res_held = replace(idle_brake, button=lc.BUTTON_RES)
    state = lc.step(state, res_held, cal, table).state
    assert state.live_rpm_offsets[1] == 8
    assert state.tach_display_timer == lc.TACH_DISPLAY_TICKS
    assert state.tach_display_rpm_native == 328
    assert (
        lc.apply_tachometer_override(
            state, 6000, map_tach_active=False, stationary_live=True, accel_pressed=False
        )
        == 32800
    )

    # Holding RES/+ does not double-step.
    state = lc.step(state, res_held, cal, table).state
    assert state.live_rpm_offsets[1] == 8

    # Release then press RES/+ again -> hits clamp 336 (4200 RPM).
    state = lc.step(state, idle_brake, cal, table).state
    state = lc.step(state, res_held, cal, table).state
    assert state.live_rpm_offsets[1] == 16
    assert state.tach_display_rpm_native == 336
    assert state.adjust_status & lc.AdjustFlag.CLAMPED_MAX

    # Map Switching tach owns 0x180/0x1F9 ahead of Launch Control.
    assert (
        lc.apply_tachometer_override(
            state, 6000, map_tach_active=True, stationary_live=True, accel_pressed=False
        )
        == 6000
    )

    # Menu open blocks RES/SET and holding RES across menu close does not trigger a spurious edge.
    state = lc.step(
        state, replace(idle_brake, menu_open=True, button=lc.BUTTON_SET), cal, table
    ).state
    assert state.live_rpm_offsets[1] == 16
    state = lc.step(
        state, replace(idle_brake, menu_open=False, button=lc.BUTTON_SET), cal, table
    ).state
    assert state.live_rpm_offsets[1] == 16  # no false edge without release first

    # Fresh release + SET/- steps down 336 -> 328.
    state = lc.step(state, idle_brake, cal, table).state
    state = lc.step(state, replace(idle_brake, button=lc.BUTTON_SET), cal, table).state
    assert state.live_rpm_offsets[1] == 8
    assert state.tach_display_rpm_native == 328

    # Pressing accelerator clears tach override and enters Stationary Launch at 328 native.
    state = lc.step(
        state,
        _stationary_inputs(rpm_native=160, pedal=150, accel_pressed=True, brake_pressed=True),
        cal,
        table,
    ).state
    assert state.phase == lc.Phase.ACTIVE
    assert state.branch == lc.Branch.STATIONARY
    assert state.target_rpm_native == 328
    assert state.tach_display_timer == 0
    assert (
        lc.apply_tachometer_override(
            state, 16000, map_tach_active=False, stationary_live=True, accel_pressed=True
        )
        == 16000
    )


def test_stationary_failed_attempt_and_dashboard_feedback():
    cal = _calibration(stationary_enable_mask=0, rolling_enable_mask=0)  # Disabled on all maps
    table = _table()
    # Brake held with gas released -> normal traffic stop, TRIGGER_HELD clear (RICF v2 free).
    s_idle = lc.step(
        lc.RuntimeState(),
        _stationary_inputs(pedal=0, accel_pressed=False, brake_pressed=True),
        cal,
        table,
    ).state
    assert not (s_idle.flags & lc.Flag.TRIGGER_HELD)
    assert lc.apply_dashboard_feedback(s_idle, 0x02) == 0x02

    # Moving brake + light pedal without CANCEL -> must NOT assert TRIGGER_HELD or state 5!
    s_moving_brake = lc.step(
        lc.RuntimeState(),
        _rolling_inputs(button=lc.BUTTON_RELEASED, brake_pressed=True, pedal=20),
        cal,
        table,
    ).state
    assert not (s_moving_brake.flags & lc.Flag.TRIGGER_HELD)
    assert lc.apply_dashboard_feedback(s_moving_brake, 0x02) == 0x02

    # Brake + gas pressed on disabled map while stationary -> TRIGGER_HELD set, CRUISE-only (0x50).
    s_fail = lc.step(
        lc.RuntimeState(),
        _stationary_inputs(pedal=150, accel_pressed=True, brake_pressed=True),
        cal,
        table,
    ).state
    assert s_fail.abort_reason == lc.AbortReason.MAP_DISABLED
    assert s_fail.flags & lc.Flag.TRIGGER_HELD
    assert lc.apply_dashboard_feedback(s_fail, 0x02) == 0x52


def test_stationary_approach_band_exit_before_next_tooth_does_not_corrupt():
    cal = _calibration(stationary_trim_band_native=32)
    table = _table()
    # Enter ACTIVE inside approach band -> applied_trim becomes 40 on tooth ISR.
    s = lc.step(lc.RuntimeState(), _stationary_inputs(rpm_native=300), cal, table).state
    s = lc.ignition_step(s, 80, cal, table)
    assert s.active_max_trim == 40 and s.applied_trim == 40

    # Engine drops below approach band before next tooth ISR: active_max_trim drops to 0
    # while applied_trim is 40.
    s = lc.step(s, _stationary_inputs(rpm_native=250), cal, table).state
    assert s.phase == lc.Phase.ACTIVE
    assert s.active_max_trim == 0 and s.applied_trim == 40

    # Next engine tick before tooth ISR must remain structurally valid (no STATE_CORRUPT).
    s = lc.step(s, _stationary_inputs(rpm_native=255), cal, table).state
    assert s.phase == lc.Phase.ACTIVE
    assert s.abort_reason == lc.AbortReason.NONE

    # Next tooth ISR restores stock timing cleanly.
    s = lc.ignition_step(s, 80, cal, table)
    assert s.effective_command == 80 and s.applied_trim == 0


def test_spark_event_misfire_latch_and_state_roundtrip():
    cal = _calibration()
    table = _table()
    state = lc.step(lc.RuntimeState(), _stationary_inputs(rpm_native=320), cal, table).state
    state = lc.ignition_step(state, 80, cal, table)
    assert state.cut_fraction == 1000

    cut = lc.SparkCutState(accumulators=lc.SPARK_CYLINDER_OFFSETS)
    res = lc.spark_event(
        state, cut, lc.SparkEvent(armed=True, eligible=True, cylinder=1, misfire_latch=0)
    )
    assert res.cut_requested is True
    assert res.misfire_latch == lc.MISFIRE_MARKER

    # Binary RAM encode/decode round-trip of all three blocks (44 + 32 + 32 bytes).
    b, e, la = lc.encode_state(state, res.state)
    assert (len(b), len(e), len(la)) == (44, 32, 32)
    decoded_rt, decoded_sp = lc.decode_state(b, e, la)
    assert decoded_rt == state
    assert decoded_sp == res.state

    # Corrupt state fails closed and restores Map 1.
    corrupt = replace(state, phase=lc.Phase.IDLE, active_max_trim=20)
    corrupt_res = lc.step(corrupt, _stationary_inputs(), cal, table)
    assert corrupt_res.state.phase == lc.Phase.COOLDOWN
    assert corrupt_res.state.abort_reason == lc.AbortReason.STATE_CORRUPT
    assert corrupt_res.limiter_action == lc.LimiterAction.RESTORE_MAP_1
    assert corrupt_res.reset_event_instrumentation is True


def test_decode_state_rejects_reserved_tail_and_mismatched_branch():
    cal = _calibration()
    table = _table()
    state = lc.step(lc.RuntimeState(), _rolling_inputs(), cal, table).state
    state = lc.ignition_step(state, 80, cal, table)
    b, e, la = lc.encode_state(state, lc.SparkCutState(accumulators=lc.SPARK_CYLINDER_OFFSETS))

    bad_la = bytearray(la)
    bad_la[0x10] = 1
    with pytest.raises(ValueError):
        lc.decode_state(b, e, bytes(bad_la))

    bad_e = bytearray(e)
    bad_e[0] = int(lc.Branch.STATIONARY)
    with pytest.raises(ValueError):
        lc.decode_state(b, bytes(bad_e), la)


def test_launch_control_layout_and_payload_contract():
    from patches.launch_control import launch_control_assembly as lc_asm
    from patches.launch_control import launch_control_layout as lc_layout
    from patches.map_switching import map_switching_layout as ms_layout
    from patches.rotational_idle import rotational_idle_layout as ri_layout

    layout = lc_layout.load_layout()
    blobs = lc_asm.load_payloads(layout)
    assert set(blobs) == {u.key for u in layout.assembly_units}
    assert layout.configuration.size == lc.CONFIG_SIZE
    assert layout.efficiency.size == lc.EFFICIENCY_TABLE_SIZE
    assert layout.ram.base_state.size == lc.BASE_STATE_SIZE
    assert layout.ram.extension_state.size == lc.EXTENSION_STATE_SIZE
    assert layout.ram.live_adjust_state.size == lc.LIVE_ADJUST_STATE_SIZE

    # Launch Control ROM regions must be disjoint from Map Switching and Rotational Idle.
    lc_rom = [u.span for u in layout.assembly_units] + [layout.configuration, layout.efficiency]
    ms_l = ms_layout.load_layout()
    ri_l = ri_layout.load_layout()
    other_rom = (
        [u.span for u in ms_l.assembly_units]
        + [u.span for u in ri_l.assembly_units]
        + [ri_l.configuration]
    )
    for a in lc_rom:
        for b in other_rom:
            assert a.end <= b.start or b.end <= a.start, (
                f"ROM overlap: {a.start:#x}..{a.end:#x} vs {b.start:#x}..{b.end:#x}"
            )


def test_launch_control_assembly_sources_and_entries():
    from patches.launch_control import launch_control_assembly as lc_asm
    from patches.launch_control import launch_control_layout as lc_layout

    layout = lc_layout.load_layout()
    parsed = lc_asm.validate_assembly_sources(layout)
    assert len(parsed) == len(layout.assembly_units)
    total_insns = sum(
        1 for pu in parsed.values() for st in pu.statements if st.kind == "instruction"
    )
    assert total_insns == layout.assembled_instruction_count


def test_launch_control_composition_lock_and_closed_writes():
    from patches.launch_control import launch_control_compose as lc_compose
    from patches.launch_control import launch_control_layout as lc_layout

    layout = lc_layout.load_layout()
    result = lc_compose.compose(layout=layout)
    assert result.sha256 == layout.expected_composition_sha256
    assert result.instruction_count == layout.assembled_instruction_count
    assert result.diagnostic_count == len(layout.diagnostics)
    cfg = result.data[layout.configuration.start : layout.configuration.end]
    eff = result.data[layout.efficiency.start : layout.efficiency.end]
    assert len(cfg) == lc.CONFIG_SIZE
    assert len(eff) == lc.EFFICIENCY_TABLE_SIZE


def test_apply_launch_control_patches_and_verifies_checksums():
    from patches import jk08a_checksums as checksums
    from patches.launch_control import apply_launch_control
    from patches.launch_control import launch_control_compose as lc_compose

    base = bytes(checksums.recalculate(lc_compose.build_base_composition().data))
    cal = replace(
        lc.Calibration(),
        stationary_enable_mask=0x06,
        rolling_enable_mask=0x04,
    )
    efficiency = lc_compose.efficiency_table(base)
    result = apply_launch_control.patch_image(
        base,
        calibration=cal,
        efficiency=efficiency,
        expected_source_sha256=None,
    )
    from patches.launch_control import launch_control_layout as lc_layout

    assert checksums.verify(result.data).valid
    assert result.configuration == cal.to_bytes()
    assert result.efficiency == efficiency.to_bytes()
    assert result.instruction_count == lc_layout.load_layout().assembled_instruction_count


def test_refresh_launch_control_rebuilds_efficiency_after_f_table_edit(tmp_path):
    import json

    from patches import build_rom, preflash, runtime_targets
    from patches import jk08a_checksums as checksums
    from patches.launch_control import launch_control_layout as lc_layout

    target = runtime_targets.load_runtime_target("JK08A")
    built = build_rom.build_image(target.stock_image.data, rom="JK08A").data
    edited = bytearray(built)
    edited[build_rom.TRIM_TABLE_ADDRESS + 7] ^= 0x01
    edited = bytes(checksums.recalculate(edited))

    with pytest.raises(preflash.PreflashError, match="--refresh-launch-control"):
        preflash.check_image(edited, "JK08A")

    refreshed_data, _report = build_rom.refresh_launch_control(edited)
    assert checksums.verify(refreshed_data).valid
    span = lc_layout.load_layout().efficiency
    assert refreshed_data[span.start : span.end] == build_rom.efficiency_table(edited).to_bytes()
    assert preflash.check_image(refreshed_data, "JK08A").runtime == "current"

    input_path = tmp_path / "edited.bin"
    output_path = tmp_path / "ready.bin"
    input_path.write_bytes(edited)
    assert (
        build_rom.main([str(input_path), "--refresh-launch-control", "--output", str(output_path)])
        == 0
    )
    assert output_path.read_bytes() == refreshed_data
    for suffix in (".sha256", ".md5", ".manifest.json"):
        assert output_path.with_name(output_path.name + suffix).is_file()
    manifest = json.loads(output_path.with_name(output_path.name + ".manifest.json").read_text())
    assert manifest["tool"] == "patches/build_rom.py --refresh-launch-control"
    assert manifest["rom"] == "JK08A"
    assert manifest["hardware_status"] == "UNTESTED"

    with pytest.raises(SystemExit):
        build_rom.main([str(input_path), "--refresh-launch-control", "--output", str(input_path)])
    with pytest.raises(SystemExit):
        build_rom.main(
            [
                str(input_path),
                "--refresh-launch-control",
                "--upgrade",
                "--output",
                str(tmp_path / "u.bin"),
            ]
        )
    with pytest.raises(SystemExit):
        build_rom.main(
            [
                str(input_path),
                "--refresh-launch-control",
                "--verify-only",
                "--output",
                str(tmp_path / "v.bin"),
            ]
        )
    with pytest.raises(SystemExit):
        build_rom.main(
            [
                str(input_path),
                "--refresh-launch-control",
                "--disable-launch-control",
                "--output",
                str(tmp_path / "d.bin"),
            ]
        )
    with pytest.raises(SystemExit):
        build_rom.main(
            [
                str(input_path),
                "--refresh-launch-control",
                "--profile",
                str(tmp_path / "p.toml"),
                "--output",
                str(tmp_path / "p.bin"),
            ]
        )
    with pytest.raises(build_rom.RefreshError):
        build_rom.refresh_launch_control(edited, rom="JK00A")
    with pytest.raises(SystemExit):
        build_rom.main(
            [
                str(input_path),
                "--rom",
                "JK00A",
                "--refresh-launch-control",
                "--output",
                str(tmp_path / "wrong-rom.bin"),
            ]
        )
