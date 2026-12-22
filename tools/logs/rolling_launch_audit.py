"""Audit the Rolling Launch hold of a JK08A tuning MLG or TRC capture.

The reader returns the verified snapshots of a capture. Each snapshot carries
the stock button and dashboard frames, vehicle speed, coolant, the
fuel-inhibit, timing, pedal, BFS, knock-surface, and exhaust-CVTC telemetry
sources, and the Rolling Launch phase and abort reason. The other Rolling
Launch fields are slots of the page configurations of the dynamic page: a
snapshot carries the slots that the configuration and group of its
configuration byte name, and the others read None. A run with a snapshot
that carries none of the hold fields of the endpoint, such as a snapshot of
the default configuration 0 that the ECU installs at every start, is a
coverage gap: the audit reports the configurations of those snapshots and
the abort reason, checks nothing in the run, and continues with the other
runs.

The hold audit replays the runtime of `patches/launch_control/launch_control.py` with the
Rolling Launch record of the flashed image through every ACTIVE run: the
record of the current runtime with its efficiency table, or the record of
the registered historical endpoint that the image carries.

A historical endpoint carries the speed hold alone. The speed error of a
snapshot lies inside the abort window. The model integrator follows the
published errors from zero at the entry tick, or from a published
integrator; the model fraction follows from the previous fraction through
the rate limit. A snapshot without the speed error leaves the integrator
unknown, and one without the fraction widens the previous fraction by the
rate limit. Under configuration 1 every snapshot carries the error, the
fraction, and the cut-request counter, so every fraction equals its model
step. Under configuration 2 a snapshot of group 0 follows a published
integrator and a snapshot whose fraction is unknown, so its fraction lies in
the model range of the two-tick step. In hold mode the cut requests of a run
lie within the cuts that the delivered fractions owe the spark events of its
engine speed.

The current runtime selects the RPM or the speed regulator at activation;
the packed views name the kind of every snapshot, and a run keeps one kind.
Configuration 3 carries the control error, the law output, the
cut-request counter, and the applied trim with the actuation-ready bit at
every tick: the RPM fraction equals its model of the error and the soft
width of the map slot, the RPM error places the engine speed between the
stock frames, and the speed regulator replays from the IDLE predecessor
with a zero integrator and a full torque fraction. A run that starts
without its IDLE predecessor, or a gap, leaves the speed law unchecked.
Without the ready bit the applied trim is zero; with it the trim stays
within the trim of the regulator, and a smaller trim is clipped by the
floor. Group 1 of configuration 4 checks the published cut fraction q
against the law output and the efficiency, kind, and ready bit of the same
snapshot: q is zero without the ready bit, 1000 - p under the RPM regulator,
and the cut fraction of u at the efficiency under the speed regulator,
whose efficiency is a table value of a trim up to the trim of the
regulator. Group 0 carries the consumed q sum and the counter together:
between two such snapshots the cut requests lie strictly within six of the
owed cuts, the q sum difference over 1000, and from the reset of the
accumulators before a run they lie in (owed - 3.25, owed + 2.75].
Configuration 5 checks the speed-input bits, the accepted CANCEL, the speed
frame age, a speed sample in the decoded range, one target per run, the RPM
target of the map slot, the speed target of the CANCEL capture plus the
offset where the capture shows that edge or brackets it by the snapshots
around it, the RPM sample between the stock frames, and the shared command:
the effective command is the stock command or the stock command with the
trim, clipped by the floor. A TRC checks the
speed samples against its 0x284 frames. Configuration 6 adds the release:
the first snapshot that shows the accepted RELEASED and every inactive
snapshot after it up to the next run or a gap have no cut fraction, and the
counter holds from it.
A q derived from configuration 3 is not a published q; configurations 4
and 6 publish it.

The counter counts the cut requests of the spark actuator. A historical
endpoint sets a dwell-start veto at the spark of cylinder n, which the reset
arming of cylinder n + 1 reads, so a requested cut whose arming precedes the
spark still fires. Its veto check reconstructs the margin of that arming
after the spark for every ACTIVE snapshot of the launch-law configurations
and is informational; see `veto_check`. The current runtime decides the veto
of a cylinder at its dwell arming, before the stock permission check, and
consumes q there. The same reconstruction over the ACTIVE snapshots of
configuration 5 classifies the snapshots whose arming does not follow the
spark of the previous cylinder, where a dwell-start veto comes late. Each
hold-mode run reports their count, share, and engine-speed range, the
coverage of configuration 5, and the regulation of the classified and the
other snapshots: the error of the regulated quantity against its target and
the published q. The classification and the regulation are reports; a
missing pair or a capture without configuration 5 is a coverage gap. The
counter bounds of configuration 4 remain the verdict of the actuation.

The stock APC command of a snapshot is `110 - final_timing_raw` modulo 256,
the command before the ignition trim of the map slot.

Engine speed is the coordinate `0xFFFF11F4` in counts of 12.5 RPM, which is a
shift of the word that stock frame 0x180 carries. The frame is sampled at
another instant of the cycle, so every RPM bound spans the frames recorded
with the snapshot and with the next one, widened by `STOCK_RPM_MARGIN` counts.

A TRC adds frame times: the first and last page of every snapshot group and
the context frames of 0x239 and 0x551, plus the raw torque, transmission,
and speed frames for the optional bus join.

With a thresholds file the audit also reports the acceptance metrics of the
steady window of every run and the verdict of each run and of each series
of runs of one map, regulator kind and standstill state; see
`run_acceptance`. The file holds every window and threshold value, and the
report leaves the exit status unchanged.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import (  # noqa: E402
    build_rom,
    calibration_ranges,
    runtime_endpoints,
    runtime_targets,
)
from patches.launch_control import launch_control as rolling_launch  # noqa: E402
from tools.logs import (  # noqa: E402
    can_telemetry,
    mlg_relation_audit,
    mlg_retime,
    peak_trc_audit,
    tcm_shift_audit,
)
from tools.logs.rolling_launch_acceptance import (  # noqa: E402
    BAND_MIN_SECONDS,
    OPTIONAL_THRESHOLD_KEYS,
    THRESHOLD_KEYS,
    THRESHOLD_SCHEMA_VERSION,
    ZERO_TARGET_TOLERANCE,
    Acceptance,
    SeriesVerdict,
    Spread,
    Thresholds,
    _acceptance_summary,
    _floor_clipped,
    _kind_name,
    _longest_segment,
    _speed_error_kmh,
    _spread,
    _threshold_number,
    _zero_speed_target,
    band_rms,
    load_thresholds,
    run_acceptance,
    run_map,
    series_verdicts,
)
from tools.logs.rolling_launch_bus import (  # noqa: E402
    _BusIndex,
    _range,
    _reference_ticks,
    _speed_error,
    _speed_targets,
    _tcm_groups,
    audit_bus,
    decode_speed_word,
    release_cut_request_timing,
)
from tools.logs.rolling_launch_calibration import (  # noqa: E402
    CoverageGap,
    HoldCalibration,
    HoldRun,
    HoldSlot,
    Regulation,
    VetoCheck,
    VetoPoint,
    _bit,
    _predecessor,
    _reason_name,
    _statistics,
    endpoint_calibration,
    read_calibration,
    reset_arming,
    run_regulation,
    run_slot,
    stock_apc_command,
    veto_check,
    veto_margin,
)
from tools.logs.rolling_launch_capture import (  # noqa: E402
    _OFFSET_CUTS,
    BRAKE_FRAME_ID,
    BUS_IDS,
    CONFIGURATION_ID_MASK,
    CONTEXT_REFRESH_SNAPSHOTS,
    CONTEXT_REFRESH_SNAPSHOTS_V2,
    CONTEXT_REFRESH_SNAPSHOTS_V3,
    CONTEXT_SOURCES,
    CURRENT_VETO_CONFIGURATIONS,
    CURRENT_VIEWS,
    CUTS_ABOVE,
    CUTS_BELOW,
    EFFICIENCY_READY_BIT,
    EFFICIENCY_SPEED_BIT,
    EFFICIENCY_VALUE_MASK,
    EVENT_DEGREES,
    EVENT_TEETH,
    EVENTS_PER_COUNT_TICK,
    FIRST_TOOTH_DEGREES,
    HISTORICAL_VETO_CONFIGURATIONS,
    HISTORICAL_VIEWS,
    HOLD_SOURCES,
    MODE_TRIM_READY_BIT,
    MODE_TRIM_SPEED_BIT,
    MODE_TRIM_VALUE_MASK,
    NORMALIZED_GAP_STEPS,
    RESET_OFFSET_BASE,
    RPM_PER_COUNT,
    SPEED_SAMPLE_MAX,
    STATUS_BUTTON_MASK,
    STATUS_CANCEL_BIT,
    STATUS_INPUTS_MASK,
    STATUS_KIND_MASK,
    STATUS_READY_BIT,
    STATUS_RELEASED_BIT,
    STOCK_RPM_MARGIN,
    TELEMETRY_SOURCES,
    TICK_MS,
    TOOTH_PITCH_DEGREES,
    WATCH_HOLD_ALIASES,
    Capture,
    DynamicPage,
    Sample,
    TraceTiming,
    _context_refresh_snapshots,
    _optional_float,
    _optional_int,
    _sample,
    _sha256_file,
    _stock_speed_bounds,
    _watch_extra_sources,
    read_capture,
    read_mlg,
    read_trc,
    stock_speed_pairs,
)
from tools.logs.rolling_launch_current import (  # noqa: E402
    _accepted_cancel,
    _cancel_capture,
    _cancel_edge,
    _consumed_cuts,
    _current_run,
    _release_cuts,
    _released,
    _speed_sources,
    audit_hold,
    ready_status_consistent,
)
from tools.logs.rolling_launch_replay import (  # noqa: E402
    _abort_reason,
    _contiguous,
    _gap_run,
    _owed_cuts,
    _published_kinds,
    _replay,
    _run,
)
from tools.logs.telemetry_model import (  # noqa: E402
    ASCD_BUTTON_ID,
    BASE_TICK_SECONDS,
    DASHBOARD_STATE_ID,
    DashboardModel,
    FrameRecord,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "ASCD_BUTTON_ID",
    "BAND_MIN_SECONDS",
    "BASE_TICK_SECONDS",
    "BRAKE_FRAME_ID",
    "BUS_IDS",
    "CONFIGURATION_ID_MASK",
    "CONTEXT_REFRESH_SNAPSHOTS",
    "CONTEXT_REFRESH_SNAPSHOTS_V2",
    "CONTEXT_REFRESH_SNAPSHOTS_V3",
    "CONTEXT_SOURCES",
    "CURRENT_VETO_CONFIGURATIONS",
    "CURRENT_VIEWS",
    "CUTS_ABOVE",
    "CUTS_BELOW",
    "DASHBOARD_STATE_ID",
    "EFFICIENCY_READY_BIT",
    "EFFICIENCY_SPEED_BIT",
    "EFFICIENCY_VALUE_MASK",
    "EVENTS_PER_COUNT_TICK",
    "EVENT_DEGREES",
    "EVENT_TEETH",
    "FIRST_TOOTH_DEGREES",
    "HISTORICAL_VETO_CONFIGURATIONS",
    "HISTORICAL_VIEWS",
    "HOLD_SOURCES",
    "MODE_TRIM_READY_BIT",
    "MODE_TRIM_SPEED_BIT",
    "MODE_TRIM_VALUE_MASK",
    "NORMALIZED_GAP_STEPS",
    "OPTIONAL_THRESHOLD_KEYS",
    "RESET_OFFSET_BASE",
    "ROOT",
    "RPM_PER_COUNT",
    "SPEED_SAMPLE_MAX",
    "STATUS_BUTTON_MASK",
    "STATUS_CANCEL_BIT",
    "STATUS_INPUTS_MASK",
    "STATUS_KIND_MASK",
    "STATUS_READY_BIT",
    "STATUS_RELEASED_BIT",
    "STOCK_RPM_MARGIN",
    "TELEMETRY_SOURCES",
    "THRESHOLD_KEYS",
    "THRESHOLD_SCHEMA_VERSION",
    "TICK_MS",
    "TOOTH_PITCH_DEGREES",
    "WATCH_HOLD_ALIASES",
    "ZERO_TARGET_TOLERANCE",
    "_OFFSET_CUTS",
    "Acceptance",
    "Capture",
    "CoverageGap",
    "DashboardModel",
    "DynamicPage",
    "FrameRecord",
    "HoldCalibration",
    "HoldRun",
    "HoldSlot",
    "Regulation",
    "Sample",
    "SeriesVerdict",
    "Spread",
    "Thresholds",
    "TraceTiming",
    "VetoCheck",
    "VetoPoint",
    "_BusIndex",
    "_abort_reason",
    "_acceptance_summary",
    "_accepted_cancel",
    "_bit",
    "_cancel_capture",
    "_cancel_edge",
    "_consumed_cuts",
    "_context_refresh_snapshots",
    "_contiguous",
    "_current_run",
    "_floor_clipped",
    "_gap_run",
    "_gap_summary",
    "_kind_name",
    "_longest_segment",
    "_optional_float",
    "_optional_int",
    "_owed_cuts",
    "_predecessor",
    "_published_kinds",
    "_range",
    "_reason_name",
    "_reference_ticks",
    "_regulation_summary",
    "_release_cuts",
    "_released",
    "_replay",
    "_run",
    "_sample",
    "_sha256_file",
    "_speed_error",
    "_speed_error_kmh",
    "_speed_sources",
    "_speed_targets",
    "_spread",
    "_statistics",
    "_stock_speed_bounds",
    "_tcm_groups",
    "_threshold_number",
    "_veto_summary",
    "_watch_extra_sources",
    "_zero_speed_target",
    "audit_bus",
    "audit_hold",
    "band_rms",
    "build_rom",
    "calibration_ranges",
    "can_telemetry",
    "decode_speed_word",
    "endpoint_calibration",
    "load_thresholds",
    "main",
    "mlg_relation_audit",
    "mlg_retime",
    "peak_trc_audit",
    "read_calibration",
    "read_capture",
    "read_mlg",
    "read_trc",
    "ready_status_consistent",
    "release_cut_request_timing",
    "reset_arming",
    "rolling_launch",
    "run_acceptance",
    "run_map",
    "run_regulation",
    "run_slot",
    "runtime_endpoints",
    "runtime_targets",
    "series_verdicts",
    "stock_apc_command",
    "stock_speed_pairs",
    "tcm_shift_audit",
    "veto_check",
    "veto_margin",
]


def _veto_summary(veto: VetoCheck) -> str:
    """One line of the veto check of a run: the verdict of a historical
    dwell-start veto, or the classification of a current run."""
    if veto.shared_command:
        share = veto.classified_share
        text = (
            f"id5 coverage={veto.covered_ticks}/{veto.active_ticks}"
            f" classified={veto.classified}"
            f" share={'n/a' if share is None else f'{share:.3f}'}"
        )
        if veto.classified_rpm is not None:
            low, high = veto.classified_rpm
            text += f" rpm={low * RPM_PER_COUNT:.1f}..{high * RPM_PER_COUNT:.1f}"
    else:
        status = {None: "UNCHECKED", True: "PASS", False: "FAIL"}[veto.passed]
        text = (
            f"veto={status} (historical stock reset command, informational)"
            f" coverage={veto.covered_ticks}/{veto.active_ticks}"
        )
    text += (
        f" on_time={veto.on_time} coincident={veto.coincident}"
        f" late={veto.late} missing={veto.missing}"
    )
    if veto.requests is not None:
        text += " requests=" + ",".join(f"{name}:{count}" for name, count in veto.requests.items())
    point = veto.minimum
    if point is not None:
        text += (
            f" min_margin={point.margin} at tick {point.tick}"
            f" rpm={point.rpm_raw * RPM_PER_COUNT:.1f} dwell={point.dwell}"
            f" command={point.primary} stock={point.stock}"
        )
    return text


def _regulation_summary(run: HoldRun) -> str:
    """One line of the regulation of the classes of a current run."""
    if run.regulation is None:
        return "regulation none"
    rpm = run.kind == rolling_launch.Branch.STATIONARY
    name, scale, unit = ("rpm_error", RPM_PER_COUNT, "rpm") if rpm else ("speed_error", 0.1, "km/h")
    parts = []
    for key, regulation in run.regulation.items():
        part = f"{key} ticks={regulation.ticks}"
        if regulation.error is None:
            part += f" {name}=n/a"
        else:
            low, mean, high = (value * scale for value in regulation.error)
            part += f" {name}={low:+.1f}..{high:+.1f} mean={mean:+.1f} {unit}"
        if regulation.q is None:
            part += " q=n/a"
        else:
            low, mean, high = regulation.q
            part += f" q={low:.0f}..{high:.0f} mean={mean:.1f}"
        parts.append(part)
    return "regulation " + "; ".join(parts)


def _gap_summary(gap: CoverageGap) -> str:
    """One line of the coverage gap of a run."""
    configurations = ",".join("none" if item is None else str(item) for item in gap.configurations)
    return (
        f"coverage gap: {gap.ticks} of {gap.snapshots} ACTIVE snapshots carry"
        f" no hold field, configuration {configurations}; the run is unchecked"
    )


def _print_run_report(
    run: HoldRun,
    capture: Capture,
    positions: Mapping[int, int],
    calibration: HoldCalibration,
    thresholds: Thresholds | None,
) -> Acceptance | None:
    target = (
        "none"
        if run.target_speed is None
        else f"{run.target_speed[0]:.0f}..{run.target_speed[1]:.0f}"
    )
    requested = "n/a"
    if run.requested_cuts is not None and run.owed is not None:
        low, high = run.owed
        requested = f"{run.requested_cuts} owed ({low:.2f}, {high:.2f}]"
    kind = "unknown" if run.kind is None else rolling_launch.Branch(run.kind).name
    release = "n/a" if run.release_cuts is None else str(run.release_cuts)
    target_check = run.target_check or "n/a"
    sources = "n/a" if run.speed_source_ticks is None else str(run.speed_source_ticks)
    print(
        f"  ticks {run.start_tick}..{run.end_tick}"
        f" kind={kind}"
        f" abort={_reason_name(run.abort_reason)}"
        f" law_ticks={run.law_ticks}"
        f" actuation_ticks={run.actuation_ticks}"
        f" input_ticks={run.input_ticks}"
        f" failed_ticks={len({tick for tick, _ in run.failures})}"
        f" target={target}"
        f" selected_target={target_check}"
        f" speed_source_ticks={sources}"
        f" requested_cuts={requested}"
        f" floor_ticks={run.floor_ticks}"
        f" release_cuts={release}"
    )
    if run.gap is not None:
        print(f"    {_gap_summary(run.gap)}")
    for tick, failure in run.failures:
        print(f"    tick {tick}: {failure}")
    if run.veto is not None:
        print(f"    {_veto_summary(run.veto)}")
    if run.regulation is not None:
        print(f"    {_regulation_summary(run)}")
    if thresholds is None:
        return None
    item = run_acceptance(
        capture.samples,
        (positions[run.start_tick], positions[run.end_tick]),
        calibration,
        run.kind,
        thresholds,
    )
    print(f"    {_acceptance_summary(item)}")
    for reason in item.reasons:
        print(f"      acceptance: {reason}")
    return item


def _audit_capture(
    path: Path,
    calibration: HoldCalibration,
    thresholds: Thresholds | None,
    bus_json: Path | None,
    reference_mlg: Path | None,
) -> bool:
    capture = read_capture(path)
    runs = audit_hold(capture.samples, calibration, timing=capture.timing)
    print(f"{capture.path.name} sha256={capture.sha256} runs={len(runs)}")
    if capture.incomplete_tail is not None:
        tail = capture.incomplete_tail
        print(f"  incomplete last row {tail.line_number} of {tail.size} bytes excluded")
    # A capture without a run, or a run without a checked fraction,
    # checks nothing and cannot pass.
    failed = not runs
    positions = {sample.tick: index for index, sample in enumerate(capture.samples)}
    acceptances: list[Acceptance] = []
    for run in runs:
        item = _print_run_report(run, capture, positions, calibration, thresholds)
        if item is not None:
            acceptances.append(item)
        failed |= bool(run.failures) or run.requested_cuts_inside is False or not run.checked_ticks
    # The classification of the current runtime is a report: a capture
    # without configuration 5 is a coverage gap. The check of a
    # historical endpoint is informational.
    if thresholds is not None:
        for series in series_verdicts(acceptances, thresholds.repeats):
            label = "unknown" if series.map_index is None else str(series.map_index + 1)
            print(
                f"  series map={label} kind={_kind_name(series.kind)}"
                f" standstill={'yes' if series.standstill else 'no'}"
                f" runs={series.runs} judged={series.judged}"
                f" passed={series.passed} verdict={series.verdict}"
                f" (repeats {thresholds.repeats})"
            )
    checks = [run.veto for run in runs if run.veto is not None]
    if checks and checks[0].shared_command and not any(check.covered_ticks for check in checks):
        print("  id5 coverage gap: no ACTIVE snapshot of configuration 5")
    if bus_json is not None:
        reference = read_mlg(reference_mlg) if reference_mlg else capture
        reference_runs = audit_hold(reference.samples, calibration, timing=reference.timing)
        failed |= not reference_runs or any(
            run.failures or run.requested_cuts_inside is False or not run.checked_ticks
            for run in reference_runs
        )
        result = audit_bus(capture, reference_runs, reference=reference)
        bus_json.write_text(json.dumps(result, indent=2) + "\n")
    return failed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--image",
        type=Path,
        required=True,
        help="flashed image whose Rolling Launch configuration ran",
    )
    parser.add_argument("captures", type=Path, nargs="+")
    parser.add_argument("--bus-json", type=Path, help="write the raw CAN join of one TRC")
    parser.add_argument(
        "--reference-mlg", type=Path, help="join the TRC by tick to all holds of this MLG"
    )
    parser.add_argument(
        "--thresholds",
        type=Path,
        help="TOML acceptance window and thresholds; adds the"
        " acceptance report of every run and series",
    )
    args = parser.parse_args(argv)
    if (args.bus_json or args.reference_mlg) and len(args.captures) != 1:
        parser.error("the bus join requires exactly one TRC")
    if args.reference_mlg and not args.bus_json:
        parser.error("--reference-mlg requires --bus-json")
    calibration = read_calibration(args.image)
    thresholds = load_thresholds(args.thresholds) if args.thresholds else None
    print(f"{args.image.name} rolling_launch={calibration.endpoint}")
    failed = False
    for path in args.captures:
        failed |= _audit_capture(path, calibration, thresholds, args.bus_json, args.reference_mlg)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
