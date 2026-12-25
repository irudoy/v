"""Replay JK08A intake- or exhaust-CVTC target maps against a tuning TRC or MLG."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.logs import (  # noqa: E402
    can_telemetry,
    can_telemetry_schema,
    mlg_relation_audit,
    peak_trc_audit,
)
from tools.logs.cvtc_target_replay import (  # noqa: E402
    COOLANT_BANDS,
    CVTC_COLD_LOAD_AXIS_ADDRESS,
    CVTC_COLD_MAP_ADDRESS,
    CVTC_COLD_RPM_AXIS_ADDRESS,
    CVTC_COLD_SIZE,
    CVTC_COLD_THRESHOLD_ADDRESS,
    CVTC_CORRECTION_LOAD_AXIS_ADDRESS,
    CVTC_CORRECTION_MAP_ADDRESS,
    CVTC_CORRECTION_RPM_AXIS_ADDRESS,
    CVTC_CORRECTION_SIZE,
    CVTC_CORRECTION_STATE_MASK,
    CVTC_INPUT_FIELDS,
    CVTC_MAIN_LOAD_AXIS_ADDRESS,
    CVTC_MAIN_MAP_ADDRESS,
    CVTC_MAIN_RPM_AXIS_ADDRESS,
    CVTC_MAIN_SIZE,
    CVTC_WARM_THRESHOLD_ADDRESS,
    EXHAUST_CVTC_COLD_LOAD_AXIS_ADDRESS,
    EXHAUST_CVTC_COLD_MAP_ADDRESS,
    EXHAUST_CVTC_COLD_RPM_AXIS_ADDRESS,
    EXHAUST_CVTC_CORRECTION_LOAD_AXIS_ADDRESS,
    EXHAUST_CVTC_CORRECTION_MAP_ADDRESS,
    EXHAUST_CVTC_CORRECTION_RPM_AXIS_ADDRESS,
    EXHAUST_CVTC_MAIN_LOAD_AXIS_ADDRESS,
    EXHAUST_CVTC_MAIN_MAP_ADDRESS,
    EXHAUST_CVTC_MAIN_RPM_AXIS_ADDRESS,
    INTAKE_ALTERNATE_AXIS_ADDRESS,
    INTAKE_ALTERNATE_POINTS,
    INTAKE_ALTERNATE_TABLE_ADDRESS,
    INTAKE_ALTERNATE_WEIGHT_ADDRESS,
    INTAKE_ALTERNATE_WEIGHT_POINTS,
    INTAKE_ALTERNATE_WEIGHT_STEP,
    INTERNAL_LOAD_SCALER_ADDRESS,
    MLG_BRIDGE_TIME_SOURCES,
    MLG_SIGNATURE,
    AlignmentSummary,
    CvtcCalibration,
    CvtcSample,
    ErrorSummary,
    ExplicitU8Map,
    IntakeAlternateSource,
    ReplayPoint,
    StableActiveSummary,
    TraceCvtcAudit,
    _axis_position,
    _linear_u8,
    _load_map,
    _require_u8,
    _require_u16,
    _sha256_file,
    _trunc_div,
    conditional_main_target,
    coolant_index,
    coolant_selected_target,
    explicit_axis_position,
    intake_alternate_target,
    interpolate_explicit_u8,
    load_calibration,
    replay_point,
    scaled_rpm_axis_position,
    sha256_file,
)
from tools.logs.cvtc_target_samples import (  # noqa: E402
    _alignment_summary,
    _error_summary,
    _optional_error_summary,
    _percentile_nearest_rank,
    _raw_limits,
    _recording_samples,
    _same_record_value,
    _trace_samples,
    is_mlg,
    recording_samples,
)
from tools.logs.load_axis_audit import (  # noqa: E402
    internal_load_raw,
    interpolate_implicit_u16,
)
from tools.logs.telemetry_model import DashboardModel, FrameRecord  # noqa: E402
from tools.mapkit import rom as romkit  # noqa: E402

__all__ = [
    "COOLANT_BANDS",
    "CVTC_COLD_LOAD_AXIS_ADDRESS",
    "CVTC_COLD_MAP_ADDRESS",
    "CVTC_COLD_RPM_AXIS_ADDRESS",
    "CVTC_COLD_SIZE",
    "CVTC_COLD_THRESHOLD_ADDRESS",
    "CVTC_CORRECTION_LOAD_AXIS_ADDRESS",
    "CVTC_CORRECTION_MAP_ADDRESS",
    "CVTC_CORRECTION_RPM_AXIS_ADDRESS",
    "CVTC_CORRECTION_SIZE",
    "CVTC_CORRECTION_STATE_MASK",
    "CVTC_INPUT_FIELDS",
    "CVTC_MAIN_LOAD_AXIS_ADDRESS",
    "CVTC_MAIN_MAP_ADDRESS",
    "CVTC_MAIN_RPM_AXIS_ADDRESS",
    "CVTC_MAIN_SIZE",
    "CVTC_WARM_THRESHOLD_ADDRESS",
    "EXHAUST_CVTC_COLD_LOAD_AXIS_ADDRESS",
    "EXHAUST_CVTC_COLD_MAP_ADDRESS",
    "EXHAUST_CVTC_COLD_RPM_AXIS_ADDRESS",
    "EXHAUST_CVTC_CORRECTION_LOAD_AXIS_ADDRESS",
    "EXHAUST_CVTC_CORRECTION_MAP_ADDRESS",
    "EXHAUST_CVTC_CORRECTION_RPM_AXIS_ADDRESS",
    "EXHAUST_CVTC_MAIN_LOAD_AXIS_ADDRESS",
    "EXHAUST_CVTC_MAIN_MAP_ADDRESS",
    "EXHAUST_CVTC_MAIN_RPM_AXIS_ADDRESS",
    "INTAKE_ALTERNATE_AXIS_ADDRESS",
    "INTAKE_ALTERNATE_POINTS",
    "INTAKE_ALTERNATE_TABLE_ADDRESS",
    "INTAKE_ALTERNATE_WEIGHT_ADDRESS",
    "INTAKE_ALTERNATE_WEIGHT_POINTS",
    "INTAKE_ALTERNATE_WEIGHT_STEP",
    "INTERNAL_LOAD_SCALER_ADDRESS",
    "MLG_BRIDGE_TIME_SOURCES",
    "MLG_SIGNATURE",
    "AlignmentSummary",
    "CvtcCalibration",
    "CvtcSample",
    "DashboardModel",
    "ErrorSummary",
    "ExplicitU8Map",
    "FrameRecord",
    "IntakeAlternateSource",
    "ReplayPoint",
    "StableActiveSummary",
    "TraceCvtcAudit",
    "_alignment_summary",
    "_axis_position",
    "_error_summary",
    "_linear_u8",
    "_load_map",
    "_optional_error_summary",
    "_percentile_nearest_rank",
    "_raw_limits",
    "_recording_samples",
    "_require_u8",
    "_require_u16",
    "_same_record_value",
    "_sha256_file",
    "_trace_samples",
    "_trunc_div",
    "audit_trace",
    "can_telemetry",
    "conditional_main_target",
    "coolant_index",
    "coolant_selected_target",
    "explicit_axis_position",
    "intake_alternate_target",
    "internal_load_raw",
    "interpolate_explicit_u8",
    "interpolate_implicit_u16",
    "is_mlg",
    "load_calibration",
    "main",
    "recording_samples",
    "replay_point",
    "romkit",
    "scaled_rpm_axis_position",
    "sha256_file",
]


def audit_trace(  # noqa: PLR0913
    source: Path,
    *,
    rom: str = "JK08A",
    calibration_image: Path | None = None,
    profile: str = "tuning",
    can_id: int = can_telemetry_schema.MAX_BASE_CAN_ID,
    tick_divisor: int = 1,
    source_lags: tuple[int, ...] = (0, 1, 2),
    stable_cycles: tuple[int, ...] = (1, 4, 8, 16),
    target: str = "intake",
    coolant_bands: tuple[str, ...] = COOLANT_BANDS,
) -> TraceCvtcAudit:
    """Audit a PEAK TRC capture or a dashboard MLG recording.

    Both inputs yield the same verified snapshot sequence. An MLG carries no
    CAN frames and no context tag, so its report omits the frame count and the
    age of retained context values; ``can_id`` applies only to a TRC.
    """
    source = Path(source)
    source_sha256 = sha256_file(source)
    if not coolant_bands or any(band not in COOLANT_BANDS for band in coolant_bands):
        raise ValueError(f"coolant bands must be drawn from {','.join(COOLANT_BANDS)}")
    if is_mlg(source):
        recording = mlg_relation_audit.read_recording(source)
        if recording.sha256 != source_sha256:
            raise ValueError(f"{source}: capture changed while it was being parsed")
        complete_snapshots, bridge_records, samples = recording_samples(recording, profile)
        source_format = "mlg"
        source_frames = None
        source_records = recording.record_count
    else:
        trace = peak_trc_audit.load_trace(source)
        if sha256_file(source) != source_sha256:
            raise ValueError(f"{source}: capture changed while it was being parsed")
        model, samples = _trace_samples(trace, can_id, tick_divisor)
        complete_snapshots = model.decoder.completed_groups
        source_format = "trc"
        source_frames = len(trace.frames)
        source_records = None
        bridge_records = None
    calibration = load_calibration(rom, calibration_image, target)
    if len(samples) < 3:
        raise ValueError(f"{source}: fewer than three verified CVTC snapshots")
    if not source_lags or any(type(lag) is not int or lag < 0 for lag in source_lags):
        raise ValueError("source lags must be nonnegative integers")
    points_by_source = [replay_point(calibration, sample) for sample in samples]
    alignments = tuple(
        _alignment_summary(
            samples,
            points_by_source,
            lag,
            tick_divisor,
            stable_cycles,
            calibration.conditioned_reference,
            coolant_bands,
        )
        for lag in source_lags
    )
    return TraceCvtcAudit(
        source=source,
        source_sha256=source_sha256,
        source_format=source_format,
        target=calibration.target,
        calibration_image_source=calibration.image_source,
        calibration_image_sha256=calibration.image_sha256,
        source_frames=source_frames,
        source_records=source_records,
        bridge_records=bridge_records,
        complete_snapshots=complete_snapshots,
        analyzed_snapshots=len(samples),
        coolant_bands=tuple(coolant_bands),
        load_scaler=calibration.load_scaler,
        cold_threshold=calibration.cold_threshold,
        warm_threshold=calibration.warm_threshold,
        coolant_raw_range=(
            min(sample.coolant_raw for sample in samples),
            max(sample.coolant_raw for sample in samples),
        ),
        coolant_age_max_ms=(
            None if source_format == "mlg" else max(sample.coolant_age_ms for sample in samples)
        ),
        reference_a_raw_range=(
            min(sample.reference_a_raw for sample in samples),
            max(sample.reference_a_raw for sample in samples),
        ),
        reference_b_raw_range=(
            min(sample.reference_b_raw for sample in samples),
            max(sample.reference_b_raw for sample in samples),
        ),
        intake_actual_b1_raw_range=(
            min(sample.intake_actual_b1_raw for sample in samples),
            max(sample.intake_actual_b1_raw for sample in samples),
        ),
        intake_actual_b2_raw_range=(
            min(sample.intake_actual_b2_raw for sample in samples),
            max(sample.intake_actual_b2_raw for sample in samples),
        ),
        alignments=alignments,
    )


def _format_errors(label: str, summary: ErrorSummary | None) -> str:
    if summary is None:
        return f"    {label}: n=0"
    exact = 100 * summary.exact / summary.comparisons
    within_one = 100 * summary.within_one / summary.comparisons
    within_two = 100 * summary.within_two / summary.comparisons
    common = ",".join(f"{error:+d}:{count}" for error, count in summary.common_signed_errors)
    return (
        f"    {label}: exact={summary.exact}/{summary.comparisons} "
        f"({exact:.3f}%), within1={summary.within_one} ({within_one:.3f}%), "
        f"within2={summary.within_two} ({within_two:.3f}%), "
        f"mean={summary.mean_signed:.6f}, MAE={summary.mean_absolute:.6f}, "
        f"median_abs={summary.median_absolute:g}, p95_abs={summary.p95_absolute}, "
        f"max_abs={summary.maximum_absolute}, common={common}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument(
        "--calibration-image",
        type=Path,
        help="exact full ROM image whose CVTC calibration should be replayed",
    )
    parser.add_argument(
        "--can-id", type=lambda value: int(value, 0), default=can_telemetry_schema.MAX_BASE_CAN_ID
    )
    parser.add_argument("--tick-divisor", type=int, default=1)
    parser.add_argument(
        "--target",
        choices=("intake", "exhaust"),
        default="intake",
        help="CVTC target family to replay",
    )
    parser.add_argument(
        "--source-lags",
        type=lambda value: tuple(int(item, 0) for item in value.split(",")),
        default=(0, 1, 2),
        help="comma-separated snapshot lags used as map inputs",
    )
    parser.add_argument(
        "--stable-cycles",
        type=lambda value: tuple(int(item, 0) for item in value.split(",")),
        default=(1, 4, 8, 16),
        help="comma-separated unchanged-map-input windows for active comparisons",
    )
    parser.add_argument(
        "--coolant-bands",
        type=lambda value: tuple(value.split(",")),
        default=COOLANT_BANDS,
        help=(
            "comma-separated coolant bands (cold, blend, warm) of the replayed "
            "source snapshot that enter the comparisons"
        ),
    )
    args = parser.parse_args(argv)
    if not 1 <= args.can_id <= 0x7FF:
        parser.error("CAN ID must be in 0x001..0x7FF")
    if not 1 <= args.tick_divisor <= 0xFF:
        parser.error("tick divisor must be in 1..255")

    try:
        for source in args.inputs:
            result = audit_trace(
                source,
                rom="JK08A",
                calibration_image=args.calibration_image,
                profile="tuning",
                can_id=args.can_id,
                tick_divisor=args.tick_divisor,
                source_lags=args.source_lags,
                stable_cycles=args.stable_cycles,
                target=args.target,
                coolant_bands=args.coolant_bands,
            )
            print(result.source)
            print(f"  target={result.target}")
            print(f"  capture_sha256={result.source_sha256}")
            print(
                f"  calibration={result.calibration_image_source}, "
                f"sha256={result.calibration_image_sha256}"
            )
            if result.source_format == "mlg":
                source_counts = f"records={result.source_records}, bridge={result.bridge_records}"
                context_age = "n/a"
            else:
                source_counts = f"frames={result.source_frames}"
                context_age = f"{result.coolant_age_max_ms:.3f}ms"
            print(
                f"  {source_counts}, "
                f"complete={result.complete_snapshots}, "
                f"analyzed={result.analyzed_snapshots}"
            )
            print(
                f"  load_scaler=0x{result.load_scaler:04X}, "
                f"coolant_thresholds={result.cold_threshold}.."
                f"{result.warm_threshold}, coolant_raw="
                f"{result.coolant_raw_range[0]}..{result.coolant_raw_range[1]}, "
                f"retained_context_max_age={context_age}"
            )
            if result.coolant_bands != COOLANT_BANDS:
                print(f"  compared_coolant_bands={','.join(result.coolant_bands)}")
            print(
                "  captured_ranges: "
                f"reference_a={result.reference_a_raw_range[0]}.."
                f"{result.reference_a_raw_range[1]}, "
                f"reference_b={result.reference_b_raw_range[0]}.."
                f"{result.reference_b_raw_range[1]}, "
                f"intake_actual_b1={result.intake_actual_b1_raw_range[0]}.."
                f"{result.intake_actual_b1_raw_range[1]}, "
                f"intake_actual_b2={result.intake_actual_b2_raw_range[0]}.."
                f"{result.intake_actual_b2_raw_range[1]}"
            )
            for alignment in result.alignments:
                bands = ",".join(f"{name}:{count}" for name, count in alignment.coolant_band_counts)
                print(
                    f"  source_lag={alignment.source_lag}: "
                    f"n={alignment.comparisons}, selected_raw="
                    f"{alignment.selected_raw_range[0]}.."
                    f"{alignment.selected_raw_range[1]}, "
                    f"correction_active={alignment.correction_active_count}, "
                    f"coolant_bands={bands}"
                )
                print(
                    _format_errors(
                        "selected_to_reference_a",
                        alignment.selected_to_reference_a,
                    )
                )
                print(
                    _format_errors(
                        "selected_to_reference_b",
                        alignment.selected_to_reference_b,
                    )
                )
                print(
                    _format_errors(
                        "selected_to_intake_actual_b1",
                        alignment.selected_to_intake_actual_b1,
                    )
                )
                print(
                    _format_errors(
                        "selected_to_intake_actual_b2",
                        alignment.selected_to_intake_actual_b2,
                    )
                )
                if alignment.alternate_source_to_reference is not None:
                    print(
                        _format_errors(
                            "alternate_ffff1553_to_reference_a",
                            alignment.alternate_source_to_reference,
                        )
                    )
                    print(
                        _format_errors(
                            "alternate_ffff1553_active_to_active",
                            alignment.alternate_source_active_to_active,
                        )
                    )
                print(
                    "    conditioned_neutralization: "
                    f"samples={alignment.conditioned_neutralization_count}, "
                    f"runs={alignment.conditioned_neutralization_runs}"
                )
                print(
                    _format_errors(
                        "without_conditioned_neutralization",
                        alignment.without_conditioned_neutralization,
                    )
                )
                print(
                    _format_errors(
                        "active_to_active",
                        alignment.active_to_active,
                    )
                )
                print(
                    _format_errors(
                        "cold_dependent_active_to_active",
                        alignment.cold_dependent_active_to_active,
                    )
                )
                for stable in alignment.stable_active:
                    print(
                        _format_errors(
                            f"active_unchanged_{stable.unchanged_source_cycles}_cycles",
                            stable.errors,
                        )
                    )
    except (OSError, ValueError, peak_trc_audit.TraceError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
