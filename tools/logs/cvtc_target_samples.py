"""Sample extraction and lag-alignment summaries for ``cvtc_target_audit``."""

from __future__ import annotations

import math
import statistics
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

from tools.logs import can_telemetry, mlg_relation_audit
from tools.logs.cvtc_target_replay import (
    COOLANT_BANDS,
    CVTC_INPUT_FIELDS,
    MLG_BRIDGE_TIME_SOURCES,
    MLG_SIGNATURE,
    AlignmentSummary,
    CvtcSample,
    ErrorSummary,
    ReplayPoint,
    StableActiveSummary,
)
from tools.logs.telemetry_model import DashboardModel, FrameRecord

if TYPE_CHECKING:
    from collections.abc import Sequence

    from tools.logs import peak_trc_audit
    from tools.logs.mlg_relation_model import Recording


def _percentile_nearest_rank(values: list[int], percentile: float) -> int:
    if not values:
        raise ValueError("at least one value is required")
    index = max(0, math.ceil(percentile * len(values)) - 1)
    return sorted(values)[index]


def _error_summary(errors: list[int]) -> ErrorSummary:
    if not errors:
        raise ValueError("at least one comparison is required")
    absolute = [abs(error) for error in errors]
    return ErrorSummary(
        comparisons=len(errors),
        exact=sum(error == 0 for error in errors),
        within_one=sum(value <= 1 for value in absolute),
        within_two=sum(value <= 2 for value in absolute),
        mean_signed=statistics.fmean(errors),
        mean_absolute=statistics.fmean(absolute),
        median_absolute=statistics.median(absolute),
        p95_absolute=_percentile_nearest_rank(absolute, 0.95),
        maximum_absolute=max(absolute),
        common_signed_errors=tuple(Counter(errors).most_common(5)),
    )


def _optional_error_summary(errors: list[int]) -> ErrorSummary | None:
    return _error_summary(errors) if errors else None


def _trace_samples(
    trace: peak_trc_audit.Trace,
    can_id: int,
    tick_divisor: int,
) -> tuple[DashboardModel, list[CvtcSample]]:
    model = DashboardModel(can_id=can_id, tick_divisor=tick_divisor)
    samples: list[CvtcSample] = []
    for frame in trace.frames:
        timestamp = frame.offset_ms / 1000.0
        snapshot = model.process_frame(
            FrameRecord(
                arbitration_id=frame.can_id,
                data=frame.data,
                timestamp=timestamp,
                received_monotonic=timestamp,
                is_extended_id=frame.extended,
                is_remote_frame=frame.remote,
            ),
            now=timestamp,
        )
        if snapshot is None or not model.schema_verified:
            continue
        if not all(name in model.raw for name in CVTC_INPUT_FIELDS if name != "coolant_raw"):
            continue
        if "coolant_raw" in model.raw:
            coolant_raw = model.raw["coolant_raw"]
            coolant_updated = model.updated_at["coolant_raw"]
        elif model.coolant_551_c is not None:
            coolant_raw = round(model.coolant_551_c + 40.0)
            coolant_updated = timestamp
        else:
            continue
        rpm_raw = model.engine_speed_counts
        if rpm_raw is None:
            continue
        samples.append(
            CvtcSample(
                timestamp=timestamp,
                run=snapshot.run,
                tick=snapshot.unwrapped_tick,
                bfs_raw=model.raw["bfs_raw"],
                rpm_raw=rpm_raw,
                coolant_raw=coolant_raw,
                coolant_age_ms=(timestamp - coolant_updated) * 1000,
                knock_surface_state=model.raw["knock_surface_state"],
                reference_a_raw=model.raw["intake_cvtc_target_raw"],
                reference_b_raw=model.raw["exhaust_cvtc_target_raw"],
                intake_actual_b1_raw=model.raw["intake_cvtc_actual_b1_raw"],
                intake_actual_b2_raw=model.raw["intake_cvtc_actual_b2_raw"],
            )
        )
    return model, samples


def is_mlg(path: Path) -> bool:
    """Report whether a capture starts with the MLVLG signature."""
    with Path(path).open("rb") as source:
        return source.read(len(MLG_SIGNATURE)) == MLG_SIGNATURE


def _raw_limits() -> dict[str, tuple[int, int]]:
    """Return the wire range of every field the v3 schema carries."""
    schema = can_telemetry.load_schema(can_telemetry.DEFAULT_SCHEMA)
    limits: dict[str, tuple[int, int]] = {}
    for field in schema["fields"]:
        name = str(field["name"])
        bits = 8 * int(field["width"])
        if field["signed"]:
            limits[name] = (-(1 << (bits - 1)), (1 << (bits - 1)) - 1)
        else:
            limits[name] = (0, (1 << bits) - 1)
    limits.setdefault("tick16", (0, 0xFFFF))
    limits.setdefault("coolant_raw", (0, 0xFF))
    return limits


def _same_record_value(first: float, second: float) -> bool:
    return first == second or (math.isnan(first) and math.isnan(second))


def _raw_channel_int(
    recording: Recording,
    limits: dict[str, tuple[int, int]],
    profile: str,
    name: str,
    index: int,
) -> int:
    value = recording.columns[name][index]
    low, high = limits[name]
    if not (math.isfinite(value) and float(value).is_integer() and low <= value <= high):
        raise ValueError(
            f"{recording.path}: record {index} carries {name}={value!r}, "
            f"which is not a raw {profile} wire value"
        )
    return int(value)


def _advance_recording_tick(
    path: Path,
    index: int,
    tick16: int,
    time: float,
    state: tuple[int, float, int, int, int] | None,
) -> tuple[int, int]:
    if state is None:
        return 0, tick16
    last_tick16, last_time, run, tick, tick_modulus = state
    step = can_telemetry.tick_step(
        last_tick16,
        tick16,
        can_telemetry.receive_gap(last_time, time),
        modulus=tick_modulus,
    )
    if step is can_telemetry.TickStep.FORWARD:
        return run, tick + ((tick16 - last_tick16) & (tick_modulus - 1))
    if step is can_telemetry.TickStep.RESTART:
        return run + 1, tick16
    raise ValueError(
        f"{path}: record {index} steps tick {last_tick16} to {tick16}, which the decoder rejects"
    )


def _is_bridge_record(
    recording: Recording,
    repeated: Sequence[str],
    index: int,
    tick16: int,
) -> bool:
    columns = recording.columns
    if not all(
        _same_record_value(columns[name][index], columns[name][index - 1]) for name in repeated
    ):
        raise ValueError(
            f"{recording.path}: record {index} repeats tick {tick16} "
            "but not the preceding channel values"
        )
    return True


def recording_samples(
    recording: Recording,
    profile: str,
) -> tuple[int, int, list[CvtcSample]]:
    """Recover the verified snapshots of one dashboard MLG recording.

    The recorder stores every telemetry field as its raw wire integer in F32,
    which is exact for the 8- and 16-bit fields of the replay, and stores an
    absent field as NaN. It writes one event record per completed snapshot and,
    across a gap, hold-last bridge records that repeat every channel except
    Date and Elapsed. The decoder never accepts two consecutive groups with
    the same tick, so a record that repeats the preceding tick is a bridge
    record, and the decoder's own tick rule rebuilds run and unwrapped tick
    from the event records.
    """
    columns = recording.columns
    tick_key = "seq8" if "seq8" in columns else "tick16"
    tick_modulus = 256 if tick_key == "seq8" else 65536
    coolant_from_stock = "coolant_raw" not in columns and "coolant_551_c" in columns
    required_inputs = tuple(
        name for name in CVTC_INPUT_FIELDS if not (coolant_from_stock and name == "coolant_raw")
    )
    required = ("elapsed", "schema_verified", tick_key, *required_inputs)
    missing = mlg_relation_audit.missing_channels(recording, required)
    rpm = mlg_relation_audit.engine_speed_counts(recording)
    if rpm is None:
        missing.append("engine speed")
    if missing or rpm is None:
        raise ValueError(f"{recording.path}: MLG lacks {', '.join(missing)}")
    limits = _raw_limits()
    repeated = [name for name in columns if name not in MLG_BRIDGE_TIME_SOURCES]

    samples: list[CvtcSample] = []
    event_records = 0
    bridge_records = 0
    tick_state: tuple[int, float, int, int, int] | None = None
    for index in range(recording.record_count):
        tick16 = _raw_channel_int(recording, limits, profile, tick_key, index)
        if tick_state is not None and tick16 == tick_state[0]:
            _is_bridge_record(recording, repeated, index, tick16)
            bridge_records += 1
            continue
        time = columns["elapsed"][index]
        run, tick = _advance_recording_tick(recording.path, index, tick16, time, tick_state)
        tick_state = (tick16, time, run, tick, tick_modulus)
        event_records += 1
        rpm_raw = rpm[index]
        if (
            columns["schema_verified"][index] != 1.0
            or rpm_raw is None
            or any(math.isnan(columns[name][index]) for name in required_inputs)
            or (coolant_from_stock and math.isnan(columns["coolant_551_c"][index]))
        ):
            continue
        values = {
            name: _raw_channel_int(recording, limits, profile, name, index)
            for name in required_inputs
        }
        if coolant_from_stock:
            values["coolant_raw"] = round(columns["coolant_551_c"][index] + 40.0)
        samples.append(
            CvtcSample(
                timestamp=time,
                run=run,
                tick=tick,
                bfs_raw=values["bfs_raw"],
                rpm_raw=rpm_raw,
                coolant_raw=values["coolant_raw"],
                coolant_age_ms=math.nan,
                knock_surface_state=values["knock_surface_state"],
                reference_a_raw=values["intake_cvtc_target_raw"],
                reference_b_raw=values["exhaust_cvtc_target_raw"],
                intake_actual_b1_raw=values["intake_cvtc_actual_b1_raw"],
                intake_actual_b2_raw=values["intake_cvtc_actual_b2_raw"],
                record_index=index,
            )
        )
    return event_records, bridge_records, samples


_recording_samples = recording_samples


def _matched_alignment_rows(
    samples: Sequence[CvtcSample],
    points_by_source: Sequence[ReplayPoint],
    source_lag: int,
    tick_divisor: int,
    coolant_bands: tuple[str, ...],
) -> list[tuple[int, int, ReplayPoint, CvtcSample]]:
    rows: list[tuple[int, int, ReplayPoint, CvtcSample]] = []
    for target_index in range(source_lag, len(samples)):
        source_index = target_index - source_lag
        source = samples[source_index]
        target = samples[target_index]
        if target.run != source.run or target.tick - source.tick != source_lag * tick_divisor:
            continue
        point = points_by_source[source_index]
        if point.coolant_band not in coolant_bands:
            continue
        rows.append((source_index, target_index, point, target))
    if not rows:
        raise ValueError(
            f"no contiguous samples for source lag {source_lag} in coolant "
            f"bands {','.join(coolant_bands)}"
        )
    return rows


def _count_neutralized_runs(
    neutralized_rows: Sequence[tuple[int, int, int]],
    tick_divisor: int,
) -> int:
    runs = 0
    previous: tuple[int, int, int] | None = None
    for current in neutralized_rows:
        target_index, run, tick = current
        if (
            previous is None
            or target_index != previous[0] + 1
            or run != previous[1]
            or tick != previous[2] + tick_divisor
        ):
            runs += 1
        previous = current
    return runs


def _stable_active_summaries(  # noqa: PLR0913, PLR0917
    samples: Sequence[CvtcSample],
    points_by_source: Sequence[ReplayPoint],
    rows: Sequence[tuple[int, int, ReplayPoint, CvtcSample]],
    tick_divisor: int,
    stable_cycles: tuple[int, ...],
    conditioned_reference: str,
) -> tuple[StableActiveSummary, ...]:
    stable: list[StableActiveSummary] = []
    for cycles in stable_cycles:
        if type(cycles) is not int or cycles < 1:
            raise ValueError("stable cycles must be positive integers")
        errors: list[int] = []
        for source_index, _, point, target in rows:
            if source_index < cycles:
                continue
            first = source_index - cycles
            if (
                samples[source_index].run != samples[first].run
                or samples[source_index].tick - samples[first].tick != cycles * tick_divisor
            ):
                continue
            selected = point.coolant_selected_raw
            reference = getattr(target, conditioned_reference)
            if selected == 0x80 or reference == 0x80:
                continue
            if any(
                candidate.coolant_selected_raw != selected
                for candidate in points_by_source[first : source_index + 1]
            ):
                continue
            errors.append(selected - reference)
        if errors:
            stable.append(StableActiveSummary(cycles, _error_summary(errors)))
    return tuple(stable)


def _alignment_summary(  # noqa: PLR0913, PLR0917
    samples: list[CvtcSample],
    points_by_source: list[ReplayPoint],
    source_lag: int,
    tick_divisor: int,
    stable_cycles: tuple[int, ...],
    conditioned_reference: str = "reference_a_raw",
    coolant_bands: tuple[str, ...] = COOLANT_BANDS,
) -> AlignmentSummary:
    if source_lag < 0:
        raise ValueError("source lag must be nonnegative")
    if conditioned_reference not in ("reference_a_raw", "reference_b_raw"):
        raise ValueError("conditioned reference must be reference A or B")

    rows = _matched_alignment_rows(
        samples, points_by_source, source_lag, tick_divisor, coolant_bands
    )
    errors_a = [point.coolant_selected_raw - target.reference_a_raw for _, _, point, target in rows]
    errors_b = [point.coolant_selected_raw - target.reference_b_raw for _, _, point, target in rows]
    errors_actual_b1 = [
        point.coolant_selected_raw - target.intake_actual_b1_raw for _, _, point, target in rows
    ]
    errors_actual_b2 = [
        point.coolant_selected_raw - target.intake_actual_b2_raw for _, _, point, target in rows
    ]
    neutralized_rows = [
        (target_index, target.run, target.tick)
        for _, target_index, point, target in rows
        if point.coolant_selected_raw != 0x80 and getattr(target, conditioned_reference) == 0x80
    ]
    without_neutralization = [
        point.coolant_selected_raw - getattr(target, conditioned_reference)
        for _, _, point, target in rows
        if not (
            point.coolant_selected_raw != 0x80 and getattr(target, conditioned_reference) == 0x80
        )
    ]
    active_to_active = [
        point.coolant_selected_raw - getattr(target, conditioned_reference)
        for _, _, point, target in rows
        if point.coolant_selected_raw != 0x80 and getattr(target, conditioned_reference) != 0x80
    ]
    # The cold surface determines a prediction exactly where the
    # coolant-selected byte differs from the main-surface byte.
    cold_dependent_active_to_active = [
        point.coolant_selected_raw - getattr(target, conditioned_reference)
        for _, _, point, target in rows
        if point.coolant_selected_raw != 0x80
        and getattr(target, conditioned_reference) != 0x80
        and point.coolant_selected_raw != point.main_selected_raw
    ]
    alternate_source_errors = [
        point.alternate_source_raw - getattr(target, conditioned_reference)
        for _, _, point, target in rows
        if point.alternate_source_raw is not None
    ]
    alternate_active_to_active = [
        point.alternate_source_raw - getattr(target, conditioned_reference)
        for _, _, point, target in rows
        if point.alternate_source_raw is not None
        and point.alternate_source_raw != 0x80
        and getattr(target, conditioned_reference) != 0x80
    ]
    points = [point for _, _, point, _ in rows]
    return AlignmentSummary(
        source_lag=source_lag,
        comparisons=len(points),
        selected_to_reference_a=_error_summary(errors_a),
        selected_to_reference_b=_error_summary(errors_b),
        selected_to_intake_actual_b1=_error_summary(errors_actual_b1),
        selected_to_intake_actual_b2=_error_summary(errors_actual_b2),
        without_conditioned_neutralization=_optional_error_summary(without_neutralization),
        active_to_active=_optional_error_summary(active_to_active),
        conditioned_neutralization_count=len(neutralized_rows),
        conditioned_neutralization_runs=_count_neutralized_runs(neutralized_rows, tick_divisor),
        stable_active=_stable_active_summaries(
            samples,
            points_by_source,
            rows,
            tick_divisor,
            stable_cycles,
            conditioned_reference,
        ),
        correction_active_count=sum(point.correction_active for point in points),
        coolant_band_counts=tuple(sorted(Counter(point.coolant_band for point in points).items())),
        selected_raw_range=(
            min(point.coolant_selected_raw for point in points),
            max(point.coolant_selected_raw for point in points),
        ),
        alternate_source_to_reference=_optional_error_summary(alternate_source_errors),
        alternate_source_active_to_active=_optional_error_summary(alternate_active_to_active),
        cold_dependent_active_to_active=_optional_error_summary(cold_dependent_active_to_active),
    )
