"""Audit JK08A long-term fuel-trim publication and learning in dashboard MLGs.

The tuning telemetry profile carries the published LTFT words
0xFFFF2302/0xFFFF2304 in context tag 2 and learned cells 0xFFFF2306/0xFFFF2308
and adjustment terms 0xFFFF5648/0xFFFF564A in context tag 0. Earlier profiles
carry only the bank 1 summands. An MLG retains every context
value between its refreshes and stores no tag, so the audit derives the
refresh phase from the tick residue on which tag-2 measured_afr_b1_raw
(0xFFFF29E2, or front A/F word 0xFFFF2780 on profiles before 10) changes. A
recording whose changes fall on more than one residue is refused.

At each tag-2 refresh the audit brackets each published bank with the tag-0 refreshes
two snapshots before and three snapshots after it. When both brackets hold the
same learned and adjustment words, FUN 00057B26 publishes
clamp(learned + adjustment - 0x6400) unless one of its neutralizing conditions
holds, so exact matches, forced neutral words, and other values are counted
separately. A neutralizing condition is visible only where the predicted word
differs from neutral, so exact matches with a non-neutral prediction are counted
as well. The audit clamps unconditionally; FUN 00057B26 skips the clamp while
bit b of 0xFFFF230E is set or while uint16[0xFFFF15FC] <= int16[0xFFFF15FE],
which changes the word only when the sum leaves the clamp range and then counts
as another value.

Learning is counted as a change of the learned word between tag-0 refreshes
five snapshots apart. The audit replays the FUN 0005796C cell selector from
the captured Base Fuel Schedule word and the RPM/12.5 word, whose right shift
by two equals the selector's engine-speed byte, and counts the changes inside
one replayed cell visit. The RPM/12.5 word comes from the stock engine-speed
frame, which carries the word it is a shift of. A single FUN 00057D1E update cannot exceed the
largest captured STFT deviation times the largest gain divided by 256, so a
larger in-visit change marks a cell switch that the replay does not reproduce.
Near idle the Base Fuel Schedule word lies inside the column hysteresis band of
row 0, where the selected column depends on history that precedes the
recording.

The warm window starts at the first tag-0 refresh whose coolant word reaches
the ROM8[0x8CFD] learning threshold. FUN 0004F736 makes the fuel-inhibit
coordinator publish the full mask while MAF diagnostic summary snapshot bit
0xFFFF2448.bit7 is set and 0xFFFF11B2 >= 0xC0, so every fueled snapshot whose
RPM/12.5 word reaches 0xC0 is a snapshot in which that bit is clear. Runtime
record 0x129 behind that bit also resets the learned grid in FUN 0005796C and
neutralizes the publication in FUN 00057B26.

Profile 8 carries the permit bytes 0xFFFF1458 and 0xFFFF1457 and the
neutralization byte 0xFFFF41B5 on page 3 of every snapshot. Profiles 9 and
later make page 3 dynamic: only default configuration 0 carries the three
bytes, and a snapshot of another configuration leaves them unobserved. The audit treats
a missing byte as unknown, never as a clear bit: a missing byte ends a permit
interval, and the figures that look for a set or a clear bit inside a window
count a window without the byte separately. FUN 00057C78 sets the tick
flag on one coordinator pass when revolution counter 0xFFFF25FA reaches zero
and reloads it with the immediate at 0x57CA0; FUN 000208F8 decrements the
counter once per crank revolution. FUN 00058740 sets bit b of 0xFFFF1457 only
on tick passes and holds bit b of 0xFFFF1458 while its eligibility counter
exceeds one and the stability bounds hold. A permit interval therefore
expects one 0xFFFF1457 pulse per tick, counted from the stock engine-speed
word; fewer pulses mean that snapshots miss the one-pass pulse. Bit b of
0xFFFF1458 requires coolant at ROM8[0x8CFD] or above and af_adjustment
0xFFFF45A0+2b inside the bounds ROM16[0x8ECC] < value <= ROM16[0x8ECE]. A
decrease of the latched af_adjustment copy fails the composite gate for one
pass, which clears the eligibility counter and bit b of 0xFFFF1458. The
updater FUN 00057D1E requires bit b of both bytes, so an in-visit update
expects bit b of 0xFFFF1458 between its two tag-0 samples. A bounded in-visit
change across a window where 0xFFFF1458.bit(b) is observed clear on every
snapshot cannot be a FUN 00057D1E update: it is classified as either a neutral
reset (when 0xFFFF41B5.bit0 pulses in the window and the cell returns to
0x6400) or a boundary replay mismatch (an offline cell-selector hysteresis
discrepancy between adjacent static cells). A pulse of 0xFFFF41B5.bit0 refills
the learned grid with 0x6400 in FUN 0005796C.
"""

from __future__ import annotations

import argparse
import itertools
import statistics
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.logs import can_telemetry, mlg_relation_audit, mlg_retime  # noqa: E402
from tools.logs.ltft_publication_model import (  # noqa: E402
    AF_ADJUSTMENT_B2_TAG,
    AF_ADJUSTMENT_HIGH_ADDRESS,
    AF_ADJUSTMENT_LOW_ADDRESS,
    AF_ADJUSTMENT_TAGS,
    AXIS_POINTS,
    BFS_AXIS_ADDRESS,
    BFS_HYSTERESIS_ADDRESS,
    BRACKET_AFTER,
    BRACKET_BEFORE,
    CELL_HIGH_ADDRESS,
    CELL_LOW_ADDRESS,
    CLOSED_LOOP_WINDOW,
    COLUMNS,
    COMPOSITE_PERMIT,
    COOLANT_THRESHOLD_ADDRESS,
    FIRST_VISIT_GAIN_ADDRESS,
    FLOAT_COLUMNS,
    FULL_FUEL_INHIBIT_MASK,
    GAIN_TABLE_ADDRESS,
    GAIN_TABLE_POINTS,
    GEAR_D,
    GEAR_P,
    LEARNED_TAG,
    MAF_SUMMARY_RPM_RAW,
    MOV_IMMEDIATE_R0,
    NEUTRAL,
    NEUTRAL_CONTROL,
    OPTIONAL_COLUMNS,
    PHASE_SOURCE,
    PHASE_SOURCES,
    PUBLICATION_HIGH_ADDRESS,
    PUBLICATION_LOW_ADDRESS,
    PUBLISHED_TAG,
    RPM_AXIS_ADDRESS,
    RPM_HYSTERESIS_ADDRESS,
    RPM_RAW_SCALE,
    STABILITY_PERMIT,
    STABLE_VISIT,
    STFT_TAG,
    TAG_COUNT,
    TICK_RELOAD_ADDRESS,
    TICK_SECONDS,
    Calibration,
    Snapshots,
    _value,
    in_hysteresis_band,
    learning_changes,
    load_calibration,
    publication_relation,
    published_value,
    read_snapshots,
    refresh_phase,
    refreshes,
    replay_cells,
    select_cell,
    update_bound,
    visit_changes,
)
from tools.mapkit import rom as romkit  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

__all__ = [
    "AF_ADJUSTMENT_B2_TAG",
    "AF_ADJUSTMENT_HIGH_ADDRESS",
    "AF_ADJUSTMENT_LOW_ADDRESS",
    "AF_ADJUSTMENT_TAGS",
    "AXIS_POINTS",
    "BFS_AXIS_ADDRESS",
    "BFS_HYSTERESIS_ADDRESS",
    "BRACKET_AFTER",
    "BRACKET_BEFORE",
    "CELL_HIGH_ADDRESS",
    "CELL_LOW_ADDRESS",
    "CLOSED_LOOP_WINDOW",
    "COLUMNS",
    "COMPOSITE_PERMIT",
    "COOLANT_THRESHOLD_ADDRESS",
    "FIRST_VISIT_GAIN_ADDRESS",
    "FLOAT_COLUMNS",
    "FULL_FUEL_INHIBIT_MASK",
    "GAIN_TABLE_ADDRESS",
    "GAIN_TABLE_POINTS",
    "GEAR_D",
    "GEAR_P",
    "LEARNED_TAG",
    "MAF_SUMMARY_RPM_RAW",
    "MOV_IMMEDIATE_R0",
    "NEUTRAL",
    "NEUTRAL_CONTROL",
    "OPTIONAL_COLUMNS",
    "PHASE_SOURCE",
    "PHASE_SOURCES",
    "PUBLICATION_HIGH_ADDRESS",
    "PUBLICATION_LOW_ADDRESS",
    "PUBLISHED_TAG",
    "ROOT",
    "RPM_AXIS_ADDRESS",
    "RPM_HYSTERESIS_ADDRESS",
    "RPM_RAW_SCALE",
    "STABILITY_PERMIT",
    "STABLE_VISIT",
    "STFT_TAG",
    "TAG_COUNT",
    "TICK_RELOAD_ADDRESS",
    "TICK_SECONDS",
    "Calibration",
    "Snapshots",
    "_value",
    "audit",
    "can_telemetry",
    "drive_profile",
    "in_hysteresis_band",
    "learning_changes",
    "learning_controls",
    "load_calibration",
    "main",
    "mlg_relation_audit",
    "mlg_retime",
    "permit_behavior",
    "publication_relation",
    "published_value",
    "read_snapshots",
    "refresh_phase",
    "refreshes",
    "replay_cells",
    "romkit",
    "select_cell",
    "update_bound",
    "visit_changes",
    "warm_window",
]


def _intervals(flags: list[bool], snapshots: Snapshots) -> list[tuple[int, int]]:
    out = []
    start = None
    for index, flag in enumerate(flags):
        contiguous = snapshots.contiguous(index)
        if flag and (start is None or not contiguous):
            if start is not None:
                out.append((start, index - 1))
            start = index
        elif not flag and start is not None:
            out.append((start, index - 1))
            start = None
    if start is not None:
        out.append((start, len(flags) - 1))
    return out


def _seconds(interval: tuple[int, int], snapshots: Snapshots) -> float:
    return snapshots.seconds(*interval)


def warm_window(
    snapshots: Snapshots, phase: dict[int, int], calibration: Calibration
) -> dict[str, Any]:
    """Report the capture after coolant first reaches the learning threshold."""
    columns = snapshots.columns
    ticks = snapshots.ticks
    coolant = columns["coolant_raw"]
    warm = [
        index
        for index in refreshes(snapshots, phase, LEARNED_TAG)
        if coolant[index] is not None and coolant[index] >= calibration.coolant_threshold_raw
    ]
    if not warm:
        return {"warm_elapsed_seconds": None}
    first = warm[0]
    stft = columns["stft_b1_raw"]
    mask = columns["fuel_inhibit_mask"]
    closed_loop = 0
    changed_at = None
    for index in range(first, len(snapshots)):
        if index and snapshots.segments[index] != snapshots.segments[index - 1]:
            # Closed loop is unknown after a pause until STFT moves again.
            changed_at = None
        if index and stft[index] != stft[index - 1]:
            changed_at = ticks[index]
        closed_loop += (
            changed_at is not None
            and ticks[index] - changed_at <= CLOSED_LOOP_WINDOW
            and mask[index] == 0
        )
    in_d = sum(1 for index in range(first, len(snapshots)) if columns["gear_raw"][index] == GEAR_D)
    rpm = columns["rpm_raw"]
    fueled_above_gate = sum(
        1
        for index in range(first, len(snapshots))
        if rpm[index] is not None and rpm[index] >= MAF_SUMMARY_RPM_RAW and mask[index] == 0
    )
    return {
        "warm_elapsed_seconds": round(columns["elapsed"][first], 3),
        "warm_capture_seconds": _seconds((first, len(snapshots) - 1), snapshots),
        "warm_gear_d_seconds": round(in_d * TICK_SECONDS, 3),
        "warm_closed_loop_seconds": round(closed_loop * TICK_SECONDS, 3),
        "warm_gear_p_seconds": round(
            sum(1 for index in range(first, len(snapshots)) if columns["gear_raw"][index] == GEAR_P)
            * TICK_SECONDS,
            3,
        ),
        "warm_fueled_above_maf_gate_count": fueled_above_gate,
    }


def drive_profile(snapshots: Snapshots, band: tuple[float, float]) -> dict[str, Any]:
    """Report the longest D interval, the speed band inside D, and the final P."""
    columns = snapshots.columns
    gear = columns["gear_raw"]
    speed = columns["vehicle_speed_kmh"]
    low, high = band
    d_runs = _intervals([value == GEAR_D for value in gear], snapshots)
    p_runs = _intervals([value == GEAR_P for value in gear], snapshots)
    band_runs = _intervals(
        [
            gear[index] == GEAR_D and speed[index] is not None and low <= speed[index] <= high
            for index in range(len(snapshots))
        ],
        snapshots,
    )
    result = {
        "speed_band_kmh": [low, high],
        "longest_gear_d_seconds": max((_seconds(run, snapshots) for run in d_runs), default=0.0),
        "speed_band_seconds": round(sum(_seconds(run, snapshots) for run in band_runs), 3),
        "speed_band_interval_count": len(band_runs),
        "speed_band_longest_seconds": max(
            (_seconds(run, snapshots) for run in band_runs), default=0.0
        ),
        "final_gear_p_seconds": 0.0,
        "final_gear_p_stft_b1_median_raw": None,
    }
    if p_runs and p_runs[-1][1] == len(snapshots) - 1:
        first, last = p_runs[-1]
        stft = [value for value in columns["stft_b1_raw"][first : last + 1] if value is not None]
        result["final_gear_p_seconds"] = _seconds(p_runs[-1], snapshots)
        result["final_gear_p_stft_b1_median_raw"] = statistics.median_low(stft) if stft else None
    full_mask = _intervals(
        [
            gear[index] == GEAR_D and columns["fuel_inhibit_mask"][index] == FULL_FUEL_INHIBIT_MASK
            for index in range(len(snapshots))
        ],
        snapshots,
    )
    result["gear_d_full_fuel_inhibit_interval_count"] = len(full_mask)
    return result


def learning_controls(snapshots: Snapshots) -> dict[str, Any]:
    """Count observed control bits without assigning physical gate causes."""
    columns = snapshots.columns
    a = columns["fuel_learning_permit_a_raw"]
    b = columns["fuel_learning_permit_b_raw"]
    neutral = columns["ltft_publication_neutral_control_raw"]
    paired = [
        (first, second)
        for first, second in zip(a, b, strict=True)
        if first is not None and second is not None
    ]
    result: dict[str, Any] = {
        "learning_permits_available": bool(paired),
        "learning_permit_sample_count": len(paired),
        "neutral_control_sample_count": sum(1 for value in neutral if value is not None),
        "neutral_control_bit0_set_count": sum(
            1 for value in neutral if value is not None and bool(value & 1)
        ),
    }
    for bank in (1, 2):
        mask = 1 << (bank - 1)
        result[f"permit_a_b{bank}_set_count"] = sum(
            1 for value in a if value is not None and bool(value & mask)
        )
        result[f"permit_b_b{bank}_set_count"] = sum(
            1 for value in b if value is not None and bool(value & mask)
        )
        result[f"both_permits_b{bank}_set_count"] = sum(
            bool(first & mask and second & mask) for first, second in paired
        )
    return result


def _since(snapshots: Snapshots, first: int, last: int) -> float:
    """Elapsed time from the tick of snapshot first to the tick of snapshot last."""
    return round(
        (snapshots.ticks[last] - snapshots.ticks[first]) * TICK_SECONDS
        + snapshots.pause_offsets[last]
        - snapshots.pause_offsets[first],
        3,
    )


def _bits(values: Sequence[int | None], mask: int) -> list[bool | None]:
    """Bit of each snapshot; None where the snapshot does not carry the byte."""
    return [None if value is None else bool(value & mask) for value in values]


def _rising(flags: list[bool | None], snapshots: Snapshots) -> list[int]:
    return [
        index
        for index, flag in enumerate(flags)
        if flag is True and (not snapshots.contiguous(index) or flags[index - 1] is not True)
    ]


def _seen(flags: list[bool | None], indices: Iterable[int]) -> set[bool | None]:
    """The bit states that a window of snapshots observes; None marks a gap."""
    return {flags[index] for index in indices}


@dataclass(frozen=True)
class _PermitContext:
    phase: dict[int, int]
    calibration: Calibration
    warm: int | None
    cells: list[int | None]
    neutral: list[bool | None]


def _af_adjustment_drops(
    snapshots: Snapshots,
    phase: dict[int, int],
    held: list[bool | None],
    on: list[bool],
    bank: int,
) -> Counter[str]:
    count = len(snapshots)
    ticks = snapshots.ticks
    segments = snapshots.segments
    af = snapshots.columns[f"af_adjustment_b{bank}_raw"]
    samples = [
        index
        for index in refreshes(snapshots, phase, AF_ADJUSTMENT_TAGS[bank])
        if af[index] is not None
    ]
    drops: Counter[str] = Counter()
    for before, after in itertools.pairwise(samples):
        if (
            ticks[after] - ticks[before] != TAG_COUNT
            or segments[after] != segments[before]
            or af[after] >= af[before]
            or not on[before]
        ):
            continue
        # The latch follows within three coordinator passes; the context
        # sample can lag the change by one tag period.
        window = [
            i
            for i in range(before + 1, min(count, after + TAG_COUNT + 1))
            if segments[i] == segments[before]
        ]
        seen = _seen(held, window)
        drops["with_clear" if False in seen else "unobserved" if None in seen else "held"] += 1
    return drops


def _in_visit_permit_updates(
    snapshots: Snapshots,
    ctx: _PermitContext,
    held: list[bool | None],
    pulse: list[bool | None],
    bank: int,
) -> Counter[str]:
    columns = snapshots.columns
    bfs = columns["bfs_raw"]
    rpm = columns["rpm_raw"]
    learned = columns[f"ltft_learned_b{bank}_raw"]
    bound = update_bound(snapshots, ctx.calibration, bank)
    updates: Counter[str] = Counter()
    for before, after in visit_changes(snapshots, ctx.phase, ctx.cells, bank):
        if abs(learned[after] - learned[before]) > bound:
            continue
        window = range(before + 1, after + 1)
        stable = _seen(held, window)
        pulsed = _seen(pulse, window)
        if True in stable:
            updates["with_stability"] += 1
        elif None in stable:
            updates["unobserved"] += 1
        else:
            updates["without_stability"] += 1
            if True in _seen(ctx.neutral, window) and learned[after] == NEUTRAL:
                updates["neutral_reset"] += 1
            else:
                updates["boundary_mismatch"] += 1
                if any(
                    in_hysteresis_band(ctx.calibration, bfs[i], rpm[i])
                    for i in range(before, after + 1)
                ):
                    updates["boundary_mismatch_hysteresis"] += 1
        updates["with_pulse"] += True in pulsed
    return updates


def _bank_permit_behavior(
    snapshots: Snapshots,
    ctx: _PermitContext,
    bank: int,
) -> dict[str, Any]:
    columns = snapshots.columns
    count = len(snapshots)
    rpm = columns["rpm_raw"]
    speed = columns["vehicle_speed_kmh"]
    coolant = columns["coolant_raw"]
    af = columns[f"af_adjustment_b{bank}_raw"]
    calibration = ctx.calibration
    threshold = calibration.coolant_threshold_raw
    mask = 1 << (bank - 1)
    held = _bits(columns[STABILITY_PERMIT], mask)
    pulse = _bits(columns[COMPOSITE_PERMIT], mask)
    on = [flag is True for flag in held]
    runs = _intervals(on, snapshots)
    edges = _rising(pulse, snapshots)
    first = (
        None
        if ctx.warm is None
        else next((index for index in range(ctx.warm, count) if on[index]), None)
    )
    revolutions = sum(
        rpm[i] * RPM_RAW_SCALE / 60 * TICK_SECONDS
        for i in range(count)
        if on[i] and rpm[i] is not None
    )
    drops = _af_adjustment_drops(snapshots, ctx.phase, held, on, bank)
    updates = _in_visit_permit_updates(snapshots, ctx, held, pulse, bank)
    prefix = f"stability_permit_b{bank}_"
    return {
        prefix + "interval_count": len(runs),
        prefix + "seconds": round(sum(_seconds(run, snapshots) for run in runs), 3),
        prefix + "longest_seconds": max((_seconds(run, snapshots) for run in runs), default=0.0),
        prefix + "standstill_seconds": round(
            TICK_SECONDS * sum(on[i] and speed[i] == 0 for i in range(count)), 3
        ),
        prefix + "moving_seconds": round(
            TICK_SECONDS
            * sum(on[i] and speed[i] is not None and speed[i] > 0 for i in range(count)),
            3,
        ),
        prefix + "expected_tick_count": round(revolutions / calibration.tick_revolutions, 1),
        f"composite_permit_b{bank}_pulse_count": len(edges),
        f"composite_permit_b{bank}_pulse_with_stability_count": sum(on[index] for index in edges),
        prefix + "first_warm_seconds": (
            None if ctx.warm is None or first is None else _since(snapshots, ctx.warm, first)
        ),
        # Unobserved snapshots before the first permit make its time an upper bound.
        prefix + "first_warm_unobserved_count": (
            None if ctx.warm is None or first is None else held[ctx.warm : first].count(None)
        ),
        prefix + "below_coolant_threshold_count": sum(
            on[i] and coolant[i] is not None and coolant[i] < threshold for i in range(count)
        ),
        prefix + "af_adjustment_out_of_bounds_count": sum(
            on[i]
            and af[i] is not None
            and not calibration.af_adjustment_low < af[i] <= calibration.af_adjustment_high
            for i in range(count)
        ),
        f"af_adjustment_b{bank}_drop_with_stability_count": sum(drops.values()),
        f"af_adjustment_b{bank}_drop_with_clear_count": drops["with_clear"],
        f"af_adjustment_b{bank}_drop_unobserved_count": drops["unobserved"],
        f"in_visit_update_b{bank}_with_stability_count": updates["with_stability"],
        f"in_visit_update_b{bank}_with_pulse_count": updates["with_pulse"],
        f"in_visit_update_b{bank}_unobserved_count": updates["unobserved"],
        f"in_visit_update_b{bank}_without_stability_count": updates["without_stability"],
        f"in_visit_update_b{bank}_neutral_reset_count": updates["neutral_reset"],
        f"in_visit_update_b{bank}_boundary_mismatch_count": updates["boundary_mismatch"],
        f"in_visit_update_b{bank}_boundary_mismatch_hysteresis_count": updates[
            "boundary_mismatch_hysteresis"
        ],
    }


def permit_behavior(
    snapshots: Snapshots, phase: dict[int, int], calibration: Calibration
) -> dict[str, Any]:
    """Relate the permit bits of each bank to ticks, gates, and learned updates."""
    columns = snapshots.columns
    stability = columns[STABILITY_PERMIT]
    composite = columns[COMPOSITE_PERMIT]
    if all(value is None for value in stability) or all(value is None for value in composite):
        return {}
    segments = snapshots.segments
    coolant = columns["coolant_raw"]
    threshold = calibration.coolant_threshold_raw
    warm = next(
        (
            index
            for index in refreshes(snapshots, phase, LEARNED_TAG)
            if coolant[index] is not None and coolant[index] >= threshold
        ),
        None,
    )
    neutral = _bits(columns[NEUTRAL_CONTROL], 1)
    ctx = _PermitContext(phase, calibration, warm, replay_cells(snapshots, calibration), neutral)
    observed = [
        first is not None and second is not None
        for first, second in zip(stability, composite, strict=True)
    ]
    result: dict[str, Any] = {"permit_unobserved_snapshot_count": observed.count(False)}
    for bank in (1, 2):
        result.update(_bank_permit_behavior(snapshots, ctx, bank))
    edges = _rising(neutral, snapshots)
    learned_refreshes = refreshes(snapshots, phase, LEARNED_TAG)
    refilled = 0
    for edge in edges:
        following = next((index for index in learned_refreshes if index > edge), None)
        if following is None or segments[following] != segments[edge]:
            continue
        words = [columns[f"ltft_learned_b{bank}_raw"][following] for bank in (1, 2)]
        refilled += all(word in (None, NEUTRAL) for word in words)
    result["neutral_control_pulse_count"] = len(edges)
    result["neutral_control_pulse_learned_neutral_count"] = refilled
    return result


def audit(
    path: Path, calibration: Calibration, band: tuple[float, float] = (80.0, 100.0)
) -> dict[str, Any]:
    snapshots = read_snapshots(path)
    phase = refresh_phase(snapshots)
    columns = snapshots.columns
    result: dict[str, Any] = {
        "capture_name": snapshots.path.name,
        "capture_sha256": snapshots.sha256,
        "calibration_image_sha256": calibration.image_sha256,
        "record_count": snapshots.record_count,
        "unverified_record_count": snapshots.unverified_record_count,
        "bridge_record_count": snapshots.bridge_record_count,
        "snapshot_count": len(snapshots),
        "learned_tag_residue": phase[LEARNED_TAG],
    }
    samples = {
        "learned_b1": (LEARNED_TAG, "ltft_learned_b1_raw"),
        "adjustment_b1": (LEARNED_TAG, "ltft_adjustment_b1_raw"),
        "learned_b2": (LEARNED_TAG, "ltft_learned_b2_raw"),
        "adjustment_b2": (LEARNED_TAG, "ltft_adjustment_b2_raw"),
        "published_b1": (PUBLISHED_TAG, "ltft_b1_raw"),
        "published_b2": (PUBLISHED_TAG, "ltft_b2_raw"),
    }
    for name, (tag, column) in samples.items():
        values = [columns[column][index] for index in refreshes(snapshots, phase, tag)]
        if name.startswith("published"):
            low, high = calibration.publication_low, calibration.publication_high
        else:
            low, high = calibration.cell_low, calibration.cell_high
        result[f"{name}_sample_count"] = sum(1 for value in values if value is not None)
        result[f"{name}_neutral_count"] = sum(1 for value in values if value == NEUTRAL)
        result[f"{name}_upper_bound_count"] = sum(1 for value in values if value == high)
        result[f"{name}_lower_bound_count"] = sum(1 for value in values if value == low)
    for bank, tag in ((1, PUBLISHED_TAG), (2, AF_ADJUSTMENT_B2_TAG)):
        column = f"af_adjustment_b{bank}_raw"
        values = [columns[column][index] for index in refreshes(snapshots, phase, tag)]
        result[f"af_adjustment_b{bank}_nonzero_count"] = sum(
            1 for value in values if value is not None and value != 0
        )
    for bank in (1, 2):
        available = all(
            any(value is not None for value in columns[f"ltft_{term}_b{bank}_raw"])
            for term in ("learned", "adjustment")
        )
        result[f"summands_b{bank}_available"] = available
        if not available:
            continue
        relation = publication_relation(snapshots, phase, calibration, bank)
        # Retain the bank 1 output keys used by historical capture reports.
        prefix = "" if bank == 1 else "b2_"
        for key in (
            "bracketed",
            "exact",
            "nonneutral_exact",
            "forced_neutral",
            "other",
            "transition",
            "transition_bracket",
            "unbracketed",
        ):
            result[f"{prefix}relation_{key}_count"] = relation[key]
        result.update(
            {
                prefix + key: value
                for key, value in learning_changes(snapshots, phase, calibration, bank).items()
            }
        )
    result.update(learning_controls(snapshots))
    result.update(permit_behavior(snapshots, phase, calibration))
    result.update(warm_window(snapshots, phase, calibration))
    result.update(drive_profile(snapshots, band))
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path)
    parser.add_argument("--rom", default="JK08A")
    parser.add_argument("--calibration-image", type=Path)
    parser.add_argument("--speed-band", type=float, nargs=2, default=(80.0, 100.0))
    args = parser.parse_args(argv)
    calibration = load_calibration(args.rom, args.calibration_image)
    for index, log in enumerate(args.logs):
        if index:
            print()
        for key, value in audit(log, calibration, tuple(args.speed_band)).items():
            if value is not None:
                print(f"{key} = {mlg_relation_audit.format_value(value)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
