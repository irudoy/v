"""Speed-controller replay and historical hold-run audit helpers."""

from __future__ import annotations

from patches import launch_control as rolling_launch
from tools.logs.rolling_launch_calibration import (
    CoverageGap,
    HoldRun,
    _bit,
    _predecessor,
    run_slot,
    stock_apc_command,
    veto_check,
)
from tools.logs.rolling_launch_capture import (
    CONFIGURATION_ID_MASK,
    CUTS_ABOVE,
    CUTS_BELOW,
    EFFICIENCY_SPEED_BIT,
    EVENTS_PER_COUNT_TICK,
    MODE_TRIM_SPEED_BIT,
    STATUS_KIND_MASK,
    _context_refresh_snapshots,
)


def _replay(samples, start, end, calibration, slot, *, error="speed_error",
            fraction="torque_fraction"):
    """Replay the speed controller through one ACTIVE run.

    `error` and `fraction` name the sample attributes of the speed error and
    the torque fraction. Return the failures, the count of checked
    fractions, and the bounds of the torque fraction at every snapshot of
    the run, None where unknown.
    """
    unit = rolling_launch.U_ONE
    rate = calibration.u_rate_limit
    previous = _predecessor(samples, start)
    integrator = bounds_now = None
    if previous is not None and previous.phase == rolling_launch.Phase.IDLE:
        integrator, bounds_now = 0, (unit, unit)
    failures = []
    law_ticks = 0
    bounds = []
    for sample in samples[start : end + 1]:
        value = getattr(sample, error)
        command = None
        if value is None:
            integrator = None
        else:
            if not -calibration.abort_below <= value <= calibration.abort_above:
                failures.append(
                    (sample.tick, "speed error outside the abort window")
                )
            if integrator is not None:
                proportional = rolling_launch.proportional_fraction(
                    value, calibration
                )
                if calibration.endpoint == "current":
                    integrator = rolling_launch.update_integrator(
                        integrator, proportional, value, calibration,
                        slot.rolling_ki,
                    )
                else:
                    delta = -slot.integral_gain * value
                    total = proportional + (
                        integrator >> rolling_launch.INTEGRATOR_SHIFT
                    )
                    if (total <= 0 and delta < 0) or (
                        total >= unit and delta > 0
                    ):
                        delta = 0
                    limit = (
                        calibration.integrator_limit
                        << rolling_launch.INTEGRATOR_SHIFT
                    )
                    integrator = max(-limit, min(integrator + delta, limit))
                command = min(
                    max(
                        proportional
                        + (integrator >> rolling_launch.INTEGRATOR_SHIFT),
                        0,
                    ),
                    unit,
                )
        if bounds_now is not None:
            low, high = bounds_now
            if command is None:
                bounds_now = max(0, low - rate), min(unit, high + rate)
            else:
                bounds_now = (
                    min(max(command, low - rate), low + rate),
                    min(max(command, high - rate), high + rate),
                )
        if sample.integrator is not None:
            if integrator is not None and sample.integrator != integrator:
                failures.append(
                    (sample.tick,
                     f"integrator {sample.integrator}, model {integrator}")
                )
            integrator = sample.integrator
        published = getattr(sample, fraction)
        if published is not None:
            if command is not None and bounds_now is not None:
                law_ticks += 1
                low, high = bounds_now
                if not low <= published <= high:
                    model = low if low == high else f"{low}..{high}"
                    failures.append(
                        (sample.tick,
                         f"torque fraction {published}, model {model}")
                    )
            bounds_now = published, published
        bounds.append(bounds_now)
    return failures, law_ticks, bounds


def _abort_reason(samples, end):
    """The abort reason of the snapshot that the context refresh makes
    fresh after the run, or None when the capture lacks it."""
    refresh = _context_refresh_snapshots(samples, end)
    tick = samples[end].tick + refresh
    for sample in samples[end + 1 : end + 1 + refresh]:
        if sample.phase != rolling_launch.Phase.COOLDOWN:
            return None
        if sample.tick == tick:
            return sample.abort_reason
    return None


def _owed_cuts(samples, start, end, bounds, efficiency):
    """The bounds of the cuts owed from the IDLE snapshot before the run
    through the snapshot after it, or None without both of them or with a
    fraction of the run unknown."""
    before = _predecessor(samples, start)
    after = end + 1 < len(samples) and samples[end + 1].tick == samples[end].tick + 1
    if before is None or not after or None in bounds:
        return None
    unit = rolling_launch.U_ONE
    low = high = 0.0
    for index in range(start, end + 2):
        sample = samples[index]
        fractions = []
        if index <= end:
            fractions.append(bounds[index - start])
        if index > start:
            fractions.append(bounds[index - start - 1])
        # Before the update of the entry tick the phase is IDLE, and after the
        # update of the tick that ends the run it is COOLDOWN; both cut nothing.
        if index in (start, end + 1):
            fractions.append((unit, unit))
        # The cut fraction falls as the torque fraction rises.
        low += sample.rpm_low * EVENTS_PER_COUNT_TICK * min(
            rolling_launch.cut_fraction(fraction, efficiency)
            for _low, fraction in fractions
        )
        high += sample.rpm_high * EVENTS_PER_COUNT_TICK * max(
            rolling_launch.cut_fraction(fraction, efficiency)
            for fraction, _high in fractions
        )
    return max(0.0, low / unit + CUTS_BELOW), high / unit + CUTS_ABOVE


def _gap_run(samples, start, end, views):
    """The run `start`..`end` as a coverage gap when one of its snapshots
    carries none of the hold `views`, or None."""
    lacking = [
        sample for sample in samples[start : end + 1]
        if all(getattr(sample, name) is None for name in views)
    ]
    if not lacking:
        return None
    configurations = {
        None if sample.configuration is None
        else sample.configuration & CONFIGURATION_ID_MASK
        for sample in lacking
    }
    return HoldRun(
        start_tick=samples[start].tick,
        end_tick=samples[end].tick,
        abort_reason=_abort_reason(samples, end),
        law_ticks=0,
        failures=(),
        target_speed=None,
        requested_cuts=None,
        owed=None,
        gap=CoverageGap(
            len(lacking),
            end - start + 1,
            tuple(sorted(configurations, key=lambda item: -1 if item is None else item)),
        ),
    )


def _run(samples, start, end, calibration):
    """Audit one run of a historical speed-hold endpoint."""
    run = samples[start : end + 1]
    slot = run_slot(samples, start, end, calibration)
    failures, law_ticks, bounds = _replay(samples, start, end, calibration, slot)
    targets = [
        sample.speed_kmh * 10 - sample.speed_error
        for sample in run
        if sample.speed_kmh is not None and sample.speed_error is not None
    ]
    requested = owed = None
    floor_ticks = 0
    if calibration.hold:
        if slot.max_trim:
            floor_ticks = sum(
                stock_apc_command(sample.final_timing_raw) + slot.max_trim
                > slot.floor_command
                for sample in run
            )
        owed = _owed_cuts(
            samples, start, end, bounds, slot.trim_efficiency
        )
        if owed is not None:
            counters = [
                sample.cut_requests for sample in samples[start - 1 : end + 2]
            ]
            if None in counters:
                owed = None
            else:
                requested = sum(
                    (after - before) & 0xFF
                    for before, after in zip(counters, counters[1:])
                )
    return HoldRun(
        start_tick=samples[start].tick,
        end_tick=samples[end].tick,
        abort_reason=_abort_reason(samples, end),
        law_ticks=law_ticks,
        failures=tuple(failures),
        target_speed=(min(targets), max(targets)) if targets else None,
        requested_cuts=requested,
        owed=owed,
        floor_ticks=floor_ticks,
        kind=rolling_launch.Branch.ROLLING,
        veto=veto_check(samples, start, end, calibration),
    )


def _published_kinds(sample):
    """The regulator kinds that the packed views of a snapshot publish."""
    kinds = set()
    if sample.mode_trim is not None:
        kinds.add(2 if _bit(sample.mode_trim, MODE_TRIM_SPEED_BIT) else 1)
    if sample.efficiency is not None:
        kinds.add(2 if _bit(sample.efficiency, EFFICIENCY_SPEED_BIT) else 1)
    if sample.status is not None:
        kinds.add(sample.status & STATUS_KIND_MASK)
    return kinds


def _contiguous(samples, first, last):
    return all(
        samples[index + 1].tick == samples[index].tick + 1
        for index in range(first, last)
    )
