"""Replay the JK08A intake-CVTC operating and idle-source bits against an MLG.

FUN_000BD20A writes intake operating bit 0xFFFF246B bit 6 at 0xBD9D6 and
idle-source bit 0xFFFF24A7 bit 1 at 0xBD994, 0xBD9C0, or 0xBD9C6 on every
call. While bit 6 is clear, FUN_000BDC66 stores neutral 0x80 to 0xFFFF2326
through 0xBDCF6 unless active test IOLID 0x19 runs; while it is set, the
function conditions the coolant-selected map byte, and while bit 1 is also set
it conditions replayed byte 0xFFFF1553 instead and raises the target one count
per rise countdown period.

The audit rebuilds both bits for each verified snapshot of a dashboard MLG
recording from its telemetry and dashboard channels and partitions the intake
comparisons of cvtc_target_audit.py by the predicted path. The pedal idle
position, the vehicle-speed byte, the start terms, the fault and inhibit
terms, the re-arm decrementer, and coolant latch 0xFFFF5B2C bit 6 are not in
the recording: the closed-throttle term uses an APP1 bound, the speed byte
uses the 0x280 speed of the dashboard, the unobservable terms are taken as
passing, the re-arm delay is an argument in snapshots, and the latch is
replayed from each initial state.
"""

from __future__ import annotations

import argparse
import math
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.logs import cvtc_target_audit, mlg_relation_audit  # noqa: E402
from tools.logs.cvtc_intake_state_replay import (  # noqa: E402
    BATTERY_MAX_ADDRESS,
    BATTERY_MIN_EXCLUSIVE_ADDRESS,
    CLASSES,
    CLOSED_THROTTLE_OPTION_ADDRESS,
    COOLANT_CEILING_ADDRESS,
    COOLANT_LATCHED_MIN_ADDRESS,
    COOLANT_UNLATCHED_MIN_ADDRESS,
    ENGINE_SPEED_MIN_ADDRESS,
    ENGINE_SPEED_OFFSET,
    IDLE_BFS_MIN_ADDRESS,
    IDLE_COOLANT_MAX_ADDRESS,
    IDLE_COOLANT_MIN_ADDRESS,
    IDLE_IAT_MAX_ADDRESS,
    IDLE_IAT_MIN_ADDRESS,
    IDLE_IAT_OPTION_ADDRESS,
    IDLE_OIL_MAX_ADDRESS,
    IDLE_OIL_MIN_ADDRESS,
    IDLE_OIL_OPTION_ADDRESS,
    IDLE_REARM_RELOAD_ADDRESS,
    IDLE_RPM_HOLD_ADDRESS,
    IDLE_RPM_SET_OFFSET_ADDRESS,
    IDLE_SPEED_BYTE_MAX_ADDRESS,
    IDLE_TEMPERATURE_OFFSET,
    LATCH_CLEAR_COOLANT,
    LATCH_SET_COOLANT,
    LATCH_STATES,
    RISE_MIN_STEPS,
    RISE_OPTION_ADDRESS,
    RISE_RELOAD_ADDRESS,
    RISE_RELOAD_ALTERNATE_ADDRESS,
    RISE_RELOAD_POINTS,
    SPEED_BYTE_DIVISOR,
    STATE_FIELDS,
    BandPartition,
    BandSpan,
    Discrimination,
    IntakeState,
    IntakeStateAudit,
    LatchReplay,
    StateCalibration,
    StateInput,
    classify,
    comparison_indices,
    load_state_calibration,
    replay_states,
    rise_indices,
    speed_byte,
    start_unresolved,
)
from tools.mapkit import rom as romkit  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from typing import Protocol

    from tools.logs.cvtc_target_replay import CvtcSample, ReplayPoint
    from tools.logs.mlg_relation_model import Recording

    class _SpanSample(Protocol):
        @property
        def timestamp(self) -> float: ...

        @property
        def coolant_raw(self) -> int: ...

    class _TargetSample(Protocol):
        @property
        def reference_a_raw(self) -> int: ...

    class _DiscriminationPoint(Protocol):
        @property
        def coolant_selected_raw(self) -> int: ...

        @property
        def main_selected_raw(self) -> int: ...

        @property
        def alternate_source_raw(self) -> int | None: ...


__all__ = [
    "BATTERY_MAX_ADDRESS",
    "BATTERY_MIN_EXCLUSIVE_ADDRESS",
    "CLASSES",
    "CLOSED_THROTTLE_OPTION_ADDRESS",
    "COOLANT_CEILING_ADDRESS",
    "COOLANT_LATCHED_MIN_ADDRESS",
    "COOLANT_UNLATCHED_MIN_ADDRESS",
    "ENGINE_SPEED_MIN_ADDRESS",
    "ENGINE_SPEED_OFFSET",
    "IDLE_BFS_MIN_ADDRESS",
    "IDLE_COOLANT_MAX_ADDRESS",
    "IDLE_COOLANT_MIN_ADDRESS",
    "IDLE_IAT_MAX_ADDRESS",
    "IDLE_IAT_MIN_ADDRESS",
    "IDLE_IAT_OPTION_ADDRESS",
    "IDLE_OIL_MAX_ADDRESS",
    "IDLE_OIL_MIN_ADDRESS",
    "IDLE_OIL_OPTION_ADDRESS",
    "IDLE_REARM_RELOAD_ADDRESS",
    "IDLE_RPM_HOLD_ADDRESS",
    "IDLE_RPM_SET_OFFSET_ADDRESS",
    "IDLE_SPEED_BYTE_MAX_ADDRESS",
    "IDLE_TEMPERATURE_OFFSET",
    "LATCH_CLEAR_COOLANT",
    "LATCH_SET_COOLANT",
    "LATCH_STATES",
    "RISE_MIN_STEPS",
    "RISE_OPTION_ADDRESS",
    "RISE_RELOAD_ADDRESS",
    "RISE_RELOAD_ALTERNATE_ADDRESS",
    "RISE_RELOAD_POINTS",
    "SPEED_BYTE_DIVISOR",
    "STATE_FIELDS",
    "BandPartition",
    "BandSpan",
    "Discrimination",
    "IntakeState",
    "IntakeStateAudit",
    "LatchReplay",
    "StateCalibration",
    "StateInput",
    "audit_recording",
    "classify",
    "comparison_indices",
    "load_state_calibration",
    "main",
    "replay_states",
    "rise_indices",
    "romkit",
    "speed_byte",
    "start_unresolved",
]


@dataclass(frozen=True)
class _PartitionContext:
    samples: Sequence[CvtcSample]
    points: Sequence[ReplayPoint]
    states: Sequence[IntakeState]
    rises: Collection[int]
    unresolved: Collection[int]


def _partition(
    band: str,
    rows: Sequence[int],
    context: _PartitionContext,
) -> BandPartition:
    samples = context.samples
    points = context.points
    states = context.states
    rises = context.rises
    unresolved = context.unresolved
    classes: Counter[str] = Counter()
    differ_alternate: Counter[str] = Counter()
    differ: Counter[str] = Counter()
    blockers: Counter[str] = Counter()
    map_active: list[int] = []
    for index in rows:
        name = classify(index, samples, points, states, rises, unresolved)
        classes[name] += 1
        target = samples[index].reference_a_raw
        point = points[index - 1]
        if target != point.alternate_source_raw:
            differ_alternate[name] += 1
            if target != point.coolant_selected_raw:
                differ[name] += 1
        state = states[index - 1]
        if name.startswith("neutral_") and point.alternate_source_raw != 0x80:
            blockers["+".join(state.failing_idle_terms)] += 1
        if (
            index not in unresolved
            and state.operating_bit
            and not state.idle_bit
            and point.coolant_selected_raw != 0x80
        ):
            map_active.append(index)
    predicted_neutral = [
        index for index in rows if index not in unresolved and not states[index - 1].operating_bit
    ]
    cold_dependent = [
        index
        for index in map_active
        if points[index - 1].coolant_selected_raw != points[index - 1].main_selected_raw
    ]
    neutralized = [
        index
        for index in rows
        if points[index - 1].coolant_selected_raw != 0x80 and samples[index].reference_a_raw == 0x80
    ]

    def equal(indices: Sequence[int], attribute: str) -> int:
        return sum(
            samples[index].reference_a_raw == getattr(points[index - 1], attribute)
            for index in indices
        )

    return BandPartition(
        band=band,
        comparisons=len(rows),
        classes=tuple((name, classes[name]) for name in CLASSES),
        predicted_neutral=len(predicted_neutral),
        predicted_neutral_target_0x80=sum(
            samples[index].reference_a_raw == 0x80 for index in predicted_neutral
        ),
        map_active=len(map_active),
        map_active_exact=equal(map_active, "coolant_selected_raw"),
        map_active_target_0x80=sum(samples[index].reference_a_raw == 0x80 for index in map_active),
        map_cold_dependent=len(cold_dependent),
        map_cold_dependent_exact=equal(cold_dependent, "coolant_selected_raw"),
        map_cold_dependent_main_exact=equal(cold_dependent, "main_selected_raw"),
        map_cold_dependent_alternate_exact=equal(cold_dependent, "alternate_source_raw"),
        audit_neutralization=len(neutralized),
        audit_neutralization_predicted=sum(
            index not in unresolved and not states[index - 1].operating_bit for index in neutralized
        ),
        neutral_idle_blockers=tuple(blockers.most_common()),
        differ_from_alternate=tuple(
            (name, differ_alternate[name]) for name in CLASSES if differ_alternate[name]
        ),
        differ_from_both=tuple((name, differ[name]) for name in CLASSES if differ[name]),
    )


def _band_span(
    band: str,
    rows: Sequence[int],
    samples: Sequence[_SpanSample],
    inputs: Sequence[StateInput],
) -> BandSpan:
    sources = [index - 1 for index in rows]
    if not sources:
        return BandSpan(band, 0, None, None, None)
    return BandSpan(
        band=band,
        comparisons=len(rows),
        elapsed_range=(
            min(samples[index].timestamp for index in sources),
            max(samples[index].timestamp for index in sources),
        ),
        coolant_raw_range=(
            min(samples[index].coolant_raw for index in sources),
            max(samples[index].coolant_raw for index in sources),
        ),
        vehicle_speed_kmh_max=max(inputs[index].vehicle_speed_kmh for index in sources),
    )


def _discrimination(  # noqa: PLR0913, PLR0917
    band: str,
    rows: Sequence[int],
    samples: Sequence[_TargetSample],
    points: Sequence[_DiscriminationPoint],
    inputs: Sequence[StateInput],
    app1_released_max: int,
    cells: Collection[int],
) -> Discrimination:
    """Count comparisons whose coolant-selected byte is unlike every other path.

    The selected byte differs from 0x80, from the main-surface byte, and from
    replayed 0xFFFF1553, so a target equal to it follows the cold path of the
    band without any reconstructed bit. An equal target whose byte is no cell
    value of the cold surface also follows its interpolation.
    """
    counts: Counter[str] = Counter()
    for index in rows:
        point = points[index - 1]
        selected = point.coolant_selected_raw
        if selected in (0x80, point.main_selected_raw, point.alternate_source_raw):
            continue
        target = samples[index].reference_a_raw
        if target == selected:
            counts["selected"] += 1
            source = inputs[index - 1]
            counts["selected_moving"] += source.vehicle_speed_kmh > 0
            counts["selected_pedal_applied"] += source.app1_raw > app1_released_max
            counts["selected_off_cell"] += selected not in cells
        elif target == 0x80:
            counts["neutral"] += 1
        elif target == point.alternate_source_raw:
            counts["alternate"] += 1
        elif target == point.main_selected_raw:
            counts["main"] += 1
        else:
            counts["other"] += 1
        counts["comparisons"] += 1
    return Discrimination(
        band=band,
        comparisons=counts["comparisons"],
        selected=counts["selected"],
        selected_moving=counts["selected_moving"],
        selected_pedal_applied=counts["selected_pedal_applied"],
        selected_off_cell=counts["selected_off_cell"],
        neutral=counts["neutral"],
        alternate=counts["alternate"],
        main=counts["main"],
        other=counts["other"],
    )


def _state_inputs(recording: Recording, samples: Sequence[CvtcSample]) -> list[StateInput]:
    columns = recording.columns
    missing = mlg_relation_audit.missing_channels(recording, STATE_FIELDS)
    if missing:
        raise ValueError(f"{recording.path}: MLG lacks {', '.join(missing)}")
    inputs: list[StateInput] = []
    for sample in samples:
        index = sample.record_index
        if index is None:
            raise ValueError(f"{recording.path}: CVTC snapshot lacks MLG record index")
        values = {name: columns[name][index] for name in STATE_FIELDS}
        for name, value in values.items():
            if not math.isfinite(value) or (
                name != "vehicle_speed_kmh" and not float(value).is_integer()
            ):
                raise ValueError(f"{recording.path}: record {index} carries {name}={value!r}")
        inputs.append(
            StateInput(
                run=sample.run,
                tick=sample.tick,
                rpm_raw=sample.rpm_raw,
                bfs_raw=sample.bfs_raw,
                coolant_raw=sample.coolant_raw,
                oil_raw=int(values["oil_temperature_did_source_raw"]),
                iat_raw=int(values["iat_raw"]),
                battery_raw=int(values["battery_voltage_raw"]),
                app1_raw=int(values["app1_raw"]),
                vehicle_speed_kmh=values["vehicle_speed_kmh"],
            )
        )
    return inputs


def audit_recording(  # noqa: PLR0913
    source: Path,
    *,
    rom: str = "JK08A",
    calibration_image: Path | None = None,
    app1_released_max: int = 153,
    rearm_snapshots: int = 988,
    latch_initial: tuple[str, ...] = LATCH_STATES,
    coolant_bands: tuple[str, ...] = cvtc_target_audit.COOLANT_BANDS,
) -> IntakeStateAudit:
    source = Path(source)
    if not cvtc_target_audit.is_mlg(source):
        raise ValueError(f"{source}: the state replay needs a dashboard MLG")
    if any(band not in cvtc_target_audit.COOLANT_BANDS for band in coolant_bands):
        raise ValueError(
            f"coolant bands must be drawn from {','.join(cvtc_target_audit.COOLANT_BANDS)}"
        )
    if any(state not in LATCH_STATES for state in latch_initial):
        raise ValueError(f"latch states must be drawn from {','.join(LATCH_STATES)}")
    if rearm_snapshots < 0:
        raise ValueError("the re-arm delay must be nonnegative")
    source_sha256 = cvtc_target_audit.sha256_file(source)
    recording = mlg_relation_audit.read_recording(source)
    if recording.sha256 != source_sha256:
        raise ValueError(f"{source}: capture changed while it was being parsed")
    _events, bridge_records, samples = cvtc_target_audit.recording_samples(recording, "tuning")
    if len(samples) < 3:
        raise ValueError(f"{source}: fewer than three verified CVTC snapshots")
    replay = cvtc_target_audit.load_calibration(rom, calibration_image, "intake")
    calibration = load_state_calibration(rom, calibration_image)
    points = [cvtc_target_audit.replay_point(replay, sample) for sample in samples]
    inputs = _state_inputs(recording, samples)
    rises = rise_indices(samples, calibration.rise_period)
    rows_by_band = {band: comparison_indices(samples, (band,), points) for band in coolant_bands}
    bands = tuple(_band_span(band, rows, samples, inputs) for band, rows in rows_by_band.items())
    cells = frozenset(value for row in replay.cold.table for value in row)
    discrimination = tuple(
        _discrimination(band, rows, samples, points, inputs, app1_released_max, cells)
        for band, rows in rows_by_band.items()
    )
    replays: list[LatchReplay] = []
    for name in latch_initial:
        states = replay_states(
            inputs,
            calibration,
            app1_released_max=app1_released_max,
            rearm_snapshots=rearm_snapshots,
            latch_initial=name == "set",
        )
        unresolved = start_unresolved(samples, states, rises)
        context = _PartitionContext(samples, points, states, rises, unresolved)
        replays.append(
            LatchReplay(
                latch_initial=name,
                first_idle_activation=next(
                    (index for index, state in enumerate(states) if state.idle_bit),
                    None,
                ),
                partitions=tuple(
                    _partition(band, rows, context) for band, rows in rows_by_band.items()
                ),
            )
        )
    return IntakeStateAudit(
        source=source,
        source_sha256=source_sha256,
        calibration_image_source=replay.image_source,
        calibration_image_sha256=replay.image_sha256,
        records=recording.record_count,
        bridge_records=bridge_records,
        analyzed_snapshots=len(samples),
        runs=len({sample.run for sample in samples}),
        first_rpm_raw=samples[0].rpm_raw,
        app1_released_max=app1_released_max,
        rearm_snapshots=rearm_snapshots,
        calibration=calibration,
        bands=bands,
        discrimination=discrimination,
        replays=tuple(replays),
    )


def _counts(pairs: Sequence[tuple[str, int]]) -> str:
    return ", ".join(f"{name}={count}" for name, count in pairs)


def _tail(pairs: Sequence[tuple[str, int]]) -> str:
    return f", {_counts(pairs)}" if pairs else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument(
        "--calibration-image",
        type=Path,
        help="exact full ROM image whose constants and surfaces are replayed",
    )
    parser.add_argument(
        "--app1-released-max",
        type=int,
        default=153,
        help="largest APP1 raw value (V*200) taken as CLSD THL POS",
    )
    parser.add_argument(
        "--rearm-snapshots",
        type=int,
        default=988,
        help="re-arm wait of 0xFFFF2527 in snapshot ticks after a failing pass",
    )
    parser.add_argument(
        "--latch",
        choices=("set", "clear", "both"),
        default="both",
        help="initial state of coolant latch 0xFFFF5B2C bit 6",
    )
    parser.add_argument(
        "--coolant-bands",
        type=lambda value: tuple(value.split(",")),
        default=cvtc_target_audit.COOLANT_BANDS,
        help="comma-separated coolant bands of the source snapshot",
    )
    args = parser.parse_args(argv)
    latch = LATCH_STATES if args.latch == "both" else (args.latch,)
    try:
        for source in args.inputs:
            result = audit_recording(
                source,
                calibration_image=args.calibration_image,
                app1_released_max=args.app1_released_max,
                rearm_snapshots=args.rearm_snapshots,
                latch_initial=latch,
                coolant_bands=args.coolant_bands,
            )
            cal = result.calibration
            print(result.source)
            print(f"  capture_sha256={result.source_sha256}")
            print(
                f"  calibration={result.calibration_image_source}, "
                f"sha256={result.calibration_image_sha256}"
            )
            print(
                f"  records={result.records}, bridge={result.bridge_records}, "
                f"analyzed={result.analyzed_snapshots}, runs={result.runs}, "
                f"first_rpm_raw={result.first_rpm_raw}"
            )
            print(
                f"  idle_terms: rpm_hold={cal.idle_rpm_hold}, "
                f"rpm_set={cal.idle_rpm_hold + cal.idle_rpm_set_offset}, "
                f"bfs_min=0x{cal.idle_bfs_min:04X}, coolant="
                f"{cal.idle_coolant_min + 1}..{cal.idle_coolant_max}, "
                "oil="
                + (f"{cal.idle_oil_min + 1}..{cal.idle_oil_max}" if cal.idle_oil_enabled else "off")
                + ", iat="
                + (f"{cal.idle_iat_min}..{cal.idle_iat_max - 1}" if cal.idle_iat_enabled else "off")
                + f", speed_byte_max={cal.idle_speed_byte_max}, "
                f"battery={cal.battery_min_exclusive + 1}..{cal.battery_max}, "
                f"rearm_reload={cal.idle_rearm_reload}"
            )
            print(
                "  operating_terms: closed_throttle_clears="
                f"{'yes' if cal.closed_throttle_clears_operating else 'no'}, "
                f"coolant_ceiling={cal.coolant_ceiling}, "
                f"coolant_latched_min={cal.coolant_latched_min + 1}, "
                f"coolant_unlatched_min={cal.coolant_unlatched_min + 1}, "
                f"engine_speed_min={cal.engine_speed_min}, "
                f"latch_set>={LATCH_SET_COOLANT}, latch_clear<{LATCH_CLEAR_COOLANT}"
            )
            print(
                f"  proxies: app1_released_max={result.app1_released_max}, "
                "speed_byte=floor(10*vehicle_speed_kmh)//20, "
                f"rearm_snapshots={result.rearm_snapshots}, "
                f"rise_period={cal.rise_period}"
            )
            for span in result.bands:
                if span.elapsed_range is None or span.coolant_raw_range is None:
                    print(f"  band={span.band}: n=0")
                    continue
                print(
                    f"  band={span.band}: n={span.comparisons}, "
                    f"elapsed={span.elapsed_range[0]:.3f}.."
                    f"{span.elapsed_range[1]:.3f} s, coolant_raw="
                    f"{span.coolant_raw_range[0]}..{span.coolant_raw_range[1]}, "
                    f"vehicle_speed_kmh_max={span.vehicle_speed_kmh_max!r}"
                )
            for item in result.discrimination:
                print(
                    f"  discriminating band={item.band}: n={item.comparisons}, "
                    f"selected={item.selected} (moving={item.selected_moving}, "
                    f"pedal_applied={item.selected_pedal_applied}, "
                    f"off_cell={item.selected_off_cell}), "
                    f"neutral={item.neutral}, ffff1553={item.alternate}, "
                    f"main={item.main}, other={item.other}"
                )
            for replay in result.replays:
                first_idle = (
                    "none" if replay.first_idle_activation is None else replay.first_idle_activation
                )
                print(f"  latch_initial={replay.latch_initial}: first_idle_activation={first_idle}")
                for part in replay.partitions:
                    print(f"    band={part.band}: n={part.comparisons}")
                    print(f"      classes: {_counts(part.classes)}")
                    print(
                        f"      predicted_neutral={part.predicted_neutral}, "
                        f"target_0x80={part.predicted_neutral_target_0x80}"
                    )
                    print(
                        f"      map_active: n={part.map_active}, "
                        f"exact={part.map_active_exact}, "
                        f"target_0x80={part.map_active_target_0x80}"
                    )
                    print(
                        f"      map_cold_dependent: n={part.map_cold_dependent}, "
                        f"exact={part.map_cold_dependent_exact}, "
                        f"main_exact={part.map_cold_dependent_main_exact}, "
                        f"ffff1553_exact={part.map_cold_dependent_alternate_exact}"
                    )
                    print(
                        "      audit_neutralization: "
                        f"n={part.audit_neutralization}, "
                        f"predicted_neutral={part.audit_neutralization_predicted}"
                    )
                    print(
                        "      neutral_with_active_ffff1553_by_failing_idle_terms: "
                        f"n={sum(count for _name, count in part.neutral_idle_blockers)}"
                        + _tail(part.neutral_idle_blockers)
                    )
                    for label, pairs in (
                        ("differ_from_ffff1553", part.differ_from_alternate),
                        ("differ_from_both_replays", part.differ_from_both),
                    ):
                        print(
                            f"      {label}: "
                            f"n={sum(count for _name, count in pairs)}" + _tail(pairs)
                        )
    except (OSError, ValueError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
