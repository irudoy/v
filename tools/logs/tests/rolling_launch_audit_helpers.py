"""Shared fixtures and simulation helpers for Rolling Launch hold audit tests."""

import contextlib
import io
from dataclasses import replace
from pathlib import Path
from unittest import mock

from patches.launch_control import launch_control as model
from tools.logs import rolling_launch_audit as audit

SLOT = model.Slot(rolling_ki=3)
MODEL_CALIBRATION = replace(
    model.Calibration(),
    stationary_enable_mask=0x01,
    rolling_enable_mask=0x01,
    stationary_trim_band_native=0,
    u_rate_limit=50,
    slots=(SLOT,) * model.SLOT_COUNT,
)
TABLE = model.EfficiencyTable()
# A shared table whose trim of 20 delivers 82.4 percent of the torque.
TRIM_TABLE = model.EfficiencyTable(
    tuple(model.U_ONE - 9 * trim if trim < 20 else 824 for trim in range(41))
)


def current_calibration(calibration=MODEL_CALIBRATION, table=TABLE):
    """The audit settings of the current record of a model calibration."""
    return audit.endpoint_calibration(calibration.to_bytes(), "current", table.to_bytes())


def historical_calibration(calibration=MODEL_CALIBRATION, slots=None, hold=True):
    """The settings of a schema 5 endpoint whose speed hold is the speed
    regulator of a model calibration."""
    return audit.HoldCalibration(
        endpoint="schema-5-fixed-trim",
        hold=hold,
        window_top=calibration.window_top,
        window_width=calibration.window_width,
        u_rate_limit=calibration.u_rate_limit,
        integrator_limit=calibration.integrator_limit,
        abort_above=calibration.abort_above,
        abort_below=calibration.abort_below,
        slots=slots or tuple(audit.HoldSlot(slot.rolling_ki) for slot in calibration.slots),
        schema=5,
    )


CALIBRATION = current_calibration()
HISTORICAL = historical_calibration()
# Native RPM counts of 12.5 RPM: 4000 RPM.
RPM = 320
SPEEDS = (500, 505, 512, 520, 526, 530, 528, 522, 515, 510, 506, 503, 500, 498)
# The RPM regulator: a standing launch at the target of the slot.
RPM_SLOT = model.Slot(
    rolling_ki=3,
    stationary_trim=10,
    floor_command=120,
    stationary_rpm_native=300,
    stationary_soft_width_native=40,
)
RPM_CALIBRATION = replace(MODEL_CALIBRATION, slots=(RPM_SLOT,) * model.SLOT_COUNT)
RPMS = (320, 310, 302, 299, 290, 281, 268, 275, 288, 297, 301, 305)
# The schema 6 views of every snapshot, and the historical slots.
VIEWS = (
    *audit.CURRENT_VIEWS,
    "integrator",
    "speed_error",
    "torque_fraction",
    "cut_requests",
    "dwell",
)
# A dwell of 88 degrees, whose reset arming follows the spark of every
# command of the simulated runs.
DWELL = 88


def inputs(
    speed,
    button=model.BUTTON_CANCEL,
    active_index=0,
    rpm=RPM,
    *,
    brake_pressed=False,
    pedal=100,
):
    return model.Inputs(
        button=button,
        active_index=active_index,
        speed=speed,
        rpm_native=rpm,
        pedal=pedal,
        coolant=120,
        brake_pressed=brake_pressed,
        hcan1_state=model.HCAN1_INITIALIZED_MASK,
        port_input_state=model.PL4_READY_MASK,
        speed_wire_word=speed * 10,
    )


def simulate(
    speeds,
    *,
    rpms=None,
    idle_before=2,
    released_after=9,
    calibration=MODEL_CALIBRATION,
    table=TABLE,
    active_index=0,
    stock_command=90,
    dwell=DWELL,
    brake=False,
):
    """Snapshots of the model with the spark actuator and the ignition
    adapter between ticks.

    The events of the interval before a snapshot see the state of the
    previous tick, and their count follows the engine speed of the tick.
    """
    rpms = rpms or (RPM,) * len(speeds)
    state = model.RuntimeState()
    cut = model.SparkCutState(accumulators=model.SPARK_CYLINDER_OFFSETS)
    active_button = model.BUTTON_RELEASED if brake else model.BUTTON_CANCEL
    active_pedal = 200 if brake else 100
    schedule = (
        [inputs(speeds[0], model.BUTTON_RELEASED, active_index, rpms[0])] * idle_before
        + [
            inputs(
                speed,
                button=active_button,
                active_index=active_index,
                rpm=rpm,
                brake_pressed=brake,
                pedal=active_pedal,
            )
            for speed, rpm in zip(speeds, rpms, strict=True)
        ]
        + [inputs(speeds[-1], model.BUTTON_RELEASED, active_index, rpms[-1])] * released_after
    )
    samples = []
    pending = 0.0
    cylinder = 0
    for tick, step_inputs in enumerate(schedule):
        pending += step_inputs.rpm_native * audit.EVENTS_PER_COUNT_TICK
        while pending >= 1:
            pending -= 1
            event = model.SparkEvent(cylinder=cylinder % 6 + 1)
            cut = model.spark_event(state, cut, event).state
            cylinder += 1
        state = model.ignition_step(state, stock_command, calibration, table)
        state = model.step(state, step_inputs, calibration, table).state
        samples.append(sample(tick, step_inputs, state, cut, dwell))
    return samples


def sample(tick, step_inputs, state, cut, dwell=DWELL):
    rpm = step_inputs.rpm_native
    return audit.Sample(
        tick=tick,
        button=None,
        dashboard=None,
        speed_kmh=step_inputs.speed / 10,
        coolant_raw=None,
        rpm_raw=rpm,
        rpm_low=rpm - audit.STOCK_RPM_MARGIN,
        rpm_high=rpm + audit.STOCK_RPM_MARGIN,
        fuel_inhibit_mask=0,
        final_timing_raw=20,
        app1_raw=600,
        bfs_raw=1000,
        knock_surface_state=0,
        exhaust_cvtc_target_raw=0,
        phase=int(state.phase),
        abort_reason=int(state.abort_reason),
        integrator=state.integrator,
        speed_error=state.speed_error,
        torque_fraction=state.torque_fraction,
        cut_requests=cut.cut_count,
        control_error=state.control_error,
        law_output=state.law_output,
        mode_trim=state.wire_mode_trim,
        consumed_q_sum=cut.consumed_q_sum,
        cut_fraction=state.cut_fraction,
        efficiency=state.wire_efficiency,
        speed_sample=state.speed_sample,
        selected_target=state.selected_target,
        status=state.wire_status,
        rpm_sample=state.rpm_sample_native,
        stock_command=state.stock_command,
        effective_command=state.effective_command,
        accepted_button=state.accepted_button,
        speed_age=state.speed_age,
        dwell=dwell,
        map_index=step_inputs.active_index,
    )


def configure(samples, *groups, offset=0):
    """The snapshots of a configuration whose groups alternate per tick:
    each group is its configuration byte and the views it carries."""
    result = []
    for s in samples:
        selector, names = groups[(s.tick + offset) % len(groups)]
        result.append(
            replace(
                s,
                configuration=selector,
                **{name: None for name in VIEWS if name not in names},
            )
        )
    return result


LAUNCH_LAW = ((1, {"speed_error", "torque_fraction", "cut_requests", "dwell"}),)
LAUNCH_LAW_INTEGRATOR = (
    (2, {"speed_error", "torque_fraction", "cut_requests", "dwell"}),
    (0x82, {"integrator", "cut_requests"}),
)
RL6_LAW = ((3, {"control_error", "law_output", "cut_requests", "mode_trim"}),)
RL6_ACTUATION = (
    (4, {"consumed_q_sum", "cut_requests", "mode_trim"}),
    (0x84, {"cut_fraction", "law_output", "efficiency"}),
)
RL6_INPUTS = (
    (5, {"speed_sample", "selected_target", "status", "dwell"}),
    (0x85, {"rpm_sample", "stock_command", "effective_command", "accepted_button", "speed_age"}),
)
RL6_RELEASE = ((6, {"cut_fraction", "cut_requests", "accepted_button", "status", "speed_age"}),)
# The default configuration 0, whose page carries no Rolling Launch slot.
DEFAULT_PAGE = (0, set())


def launch_law(samples):
    """The snapshots of configuration 1, which lacks the integrator."""
    return configure(samples, *LAUNCH_LAW)


def launch_law_integrator(samples, offset=0):
    """The snapshots of configuration 2, whose groups alternate per tick:
    group 0 carries the error and the fraction, group 1 the integrator, and
    both the cut counter."""
    return configure(samples, *LAUNCH_LAW_INTEGRATOR, offset=offset)


def failed_ticks(run):
    return {tick for tick, _failure in run.failures}


TRIM_SLOT = model.Slot(rolling_ki=3, rolling_trim=20, floor_command=120)
TRIM_CALIBRATION = replace(MODEL_CALIBRATION, slots=(TRIM_SLOT,) * model.SLOT_COUNT)


def speed_run(**options):
    """Snapshots of a speed-regulator run with the trim of 20 degrees."""
    return simulate(SPEEDS, calibration=TRIM_CALIBRATION, table=TRIM_TABLE, **options)


def rpm_run(**options):
    """Snapshots of a standing RPM-regulator run."""
    return simulate((0,) * len(RPMS), rpms=RPMS, calibration=RPM_CALIBRATION, brake=True, **options)


SPEED_SETTINGS = current_calibration(TRIM_CALIBRATION, TRIM_TABLE)
RPM_SETTINGS = current_calibration(RPM_CALIBRATION)
KINDS = {
    "SPEED": (speed_run, SPEED_SETTINGS, model.Branch.ROLLING),
    "RPM": (rpm_run, RPM_SETTINGS, model.Branch.STATIONARY),
}


def changed(samples, index, **values):
    samples = list(samples)
    samples[index] = replace(samples[index], **values)
    return samples


def active_indices(samples):
    return [i for i, s in enumerate(samples) if s.phase == model.Phase.ACTIVE]


def with_target(samples, target):
    """The snapshots with one target in every ACTIVE snapshot that carries
    it."""
    return [
        replace(s, selected_target=target)
        if s.selected_target is not None and s.phase == model.Phase.ACTIVE
        else s
        for s in samples
    ]


def run_main(samples, calibration):
    capture = audit.Capture(Path("hold.mlg"), "0" * 64, tuple(samples))
    with (
        mock.patch.object(audit, "read_calibration", return_value=calibration),
        mock.patch.object(audit, "read_capture", return_value=capture),
        contextlib.redirect_stdout(io.StringIO()) as output,
    ):
        status = audit.main(["--image", "image.bin", "hold.mlg"])
    return status, output.getvalue()
