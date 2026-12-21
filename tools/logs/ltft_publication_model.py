"""LTFT calibration, snapshot loading, publication relation, and cell-selector model."""

from __future__ import annotations

import hashlib
import itertools
import math
import struct
from collections import Counter
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tools.logs import can_telemetry, mlg_relation_audit, mlg_retime
from tools.mapkit import rom as romkit

if TYPE_CHECKING:
    from collections.abc import Sequence

NEUTRAL = 0x6400
TICK_SECONDS = 0.01024
TAG_COUNT = 5
LEARNED_TAG = 0
STFT_TAG = 1
PUBLISHED_TAG = 2
AF_ADJUSTMENT_B2_TAG = 3
PHASE_SOURCE = "measured_afr_b1_raw"
PHASE_SOURCES = ("measured_afr_b1_raw", "front_af_sensor_b1_word_raw")
BRACKET_BEFORE = 2
BRACKET_AFTER = 3
STABLE_VISIT = 5
GEAR_D = 0x20
GEAR_P = 0x08
FULL_FUEL_INHIBIT_MASK = 0x3F
CLOSED_LOOP_WINDOW = 98
MAF_SUMMARY_RPM_RAW = 0xC0
PUBLICATION_LOW_ADDRESS = 0x8E5B
PUBLICATION_HIGH_ADDRESS = 0x8E5A
CELL_LOW_ADDRESS = 0x8A9E
CELL_HIGH_ADDRESS = 0x8A9F
COOLANT_THRESHOLD_ADDRESS = 0x8CFD
GAIN_TABLE_ADDRESS = 0x129C6
GAIN_TABLE_POINTS = 3
FIRST_VISIT_GAIN_ADDRESS = 0x8A9D
BFS_AXIS_ADDRESS = 0x12592
RPM_AXIS_ADDRESS = 0x126DC
AXIS_POINTS = 8
BFS_HYSTERESIS_ADDRESS = 0x881B
RPM_HYSTERESIS_ADDRESS = 0x881A
TICK_RELOAD_ADDRESS = 0x57CA0
MOV_IMMEDIATE_R0 = 0xE0
AF_ADJUSTMENT_LOW_ADDRESS = 0x8ECC
AF_ADJUSTMENT_HIGH_ADDRESS = 0x8ECE
RPM_RAW_SCALE = 12.5
STABILITY_PERMIT = "fuel_learning_permit_a_raw"
COMPOSITE_PERMIT = "fuel_learning_permit_b_raw"
NEUTRAL_CONTROL = "ltft_publication_neutral_control_raw"
AF_ADJUSTMENT_TAGS = {1: PUBLISHED_TAG, 2: AF_ADJUSTMENT_B2_TAG}
COLUMNS = (
    "date",
    "elapsed",
    "bfs_raw",
    "vehicle_speed_kmh",
    "gear_raw",
    "coolant_raw",
    "fuel_inhibit_mask",
    "stft_b1_raw",
    "stft_b2_raw",
    "ltft_b1_raw",
    "ltft_b2_raw",
    "ltft_learned_b1_raw",
    "ltft_adjustment_b1_raw",
    "ltft_learned_b2_raw",
    "ltft_adjustment_b2_raw",
    "fuel_learning_permit_a_raw",
    "fuel_learning_permit_b_raw",
    "ltft_publication_neutral_control_raw",
    "af_adjustment_b1_raw",
    "af_adjustment_b2_raw",
    PHASE_SOURCE,
)
FLOAT_COLUMNS = ("date", "elapsed", "vehicle_speed_kmh")
OPTIONAL_COLUMNS = (
    "ltft_learned_b2_raw",
    "ltft_adjustment_b2_raw",
    "fuel_learning_permit_a_raw",
    "fuel_learning_permit_b_raw",
    "ltft_publication_neutral_control_raw",
)


@dataclass(frozen=True)
class Calibration:
    image_sha256: str
    publication_low: int
    publication_high: int
    cell_low: int
    cell_high: int
    coolant_threshold_raw: int
    gains: tuple[int, ...]
    first_visit_gain: int
    bfs_axis: tuple[int, ...]
    rpm_axis: tuple[int, ...]
    bfs_hysteresis: int
    rpm_hysteresis: int
    tick_revolutions: int
    af_adjustment_low: int
    af_adjustment_high: int


@dataclass(frozen=True)
class Snapshots:
    path: Path
    sha256: str
    record_count: int
    unverified_record_count: int
    bridge_record_count: int
    ticks: tuple[int, ...]
    columns: dict[str, list[Any]]

    def __len__(self) -> int:
        return len(self.ticks)

    @cached_property
    def pauses(self) -> tuple[float, ...]:
        """Recorded stream pause time that precedes each snapshot."""
        return tuple(can_telemetry.stream_pauses(self.ticks, self.columns["elapsed"], TICK_SECONDS))

    @cached_property
    def segments(self) -> tuple[int, ...]:
        """Stream segment of each snapshot; a stream pause starts a new one."""
        return tuple(itertools.accumulate(int(pause > 0) for pause in self.pauses))

    @cached_property
    def pause_offsets(self) -> tuple[float, ...]:
        """Recorded pause time that the held tick does not count."""
        return tuple(itertools.accumulate(self.pauses))

    def contiguous(self, index: int) -> bool:
        """Whether a snapshot directly follows the previous one in one stream."""
        return (
            index > 0
            and self.ticks[index] - self.ticks[index - 1] == 1
            and self.segments[index] == self.segments[index - 1]
        )

    def seconds(self, first: int, last: int) -> float:
        """Elapsed time from snapshot first through the tick of snapshot last."""
        return round(
            (self.ticks[last] - self.ticks[first] + 1) * TICK_SECONDS
            + self.pause_offsets[last]
            - self.pause_offsets[first],
            3,
        )


def load_calibration(rom: str = "JK08A", image: Path | None = None) -> Calibration:
    """Read the audit constants from the calibration image.

    Without an explicit image the hash-verified registered ROM is used.
    """
    data = romkit.load(rom).data if image is None else Path(image).read_bytes()
    if data[TICK_RELOAD_ADDRESS] != MOV_IMMEDIATE_R0:
        raise ValueError(f"no mov #imm,r0 tick reload at {TICK_RELOAD_ADDRESS:#x}")
    af_low, af_high = struct.unpack_from(">hh", data, AF_ADJUSTMENT_LOW_ADDRESS)
    return Calibration(
        image_sha256=hashlib.sha256(data).hexdigest(),
        publication_low=data[PUBLICATION_LOW_ADDRESS] << 8,
        publication_high=data[PUBLICATION_HIGH_ADDRESS] << 8,
        cell_low=data[CELL_LOW_ADDRESS] << 8,
        cell_high=data[CELL_HIGH_ADDRESS] << 8,
        coolant_threshold_raw=data[COOLANT_THRESHOLD_ADDRESS],
        gains=tuple(data[GAIN_TABLE_ADDRESS : GAIN_TABLE_ADDRESS + GAIN_TABLE_POINTS]),
        first_visit_gain=data[FIRST_VISIT_GAIN_ADDRESS],
        bfs_axis=tuple(data[BFS_AXIS_ADDRESS : BFS_AXIS_ADDRESS + AXIS_POINTS]),
        rpm_axis=tuple(data[RPM_AXIS_ADDRESS : RPM_AXIS_ADDRESS + AXIS_POINTS]),
        bfs_hysteresis=data[BFS_HYSTERESIS_ADDRESS],
        rpm_hysteresis=data[RPM_HYSTERESIS_ADDRESS] >> 2,
        tick_revolutions=data[TICK_RELOAD_ADDRESS + 1],
        af_adjustment_low=af_low,
        af_adjustment_high=af_high,
    )


def _value(value: float | None) -> int | None:
    if value is None or math.isnan(value):
        return None
    return round(value)


def _float_value(value: float | None) -> float | None:
    if value is None or math.isnan(value):
        return None
    return float(value)


def _select_column(
    columns: dict[str, list[float]], name: str, kept: list[int], record_count: int
) -> list[Any]:
    if name == "coolant_raw" and name not in columns and "coolant_551_c" in columns:
        coolant = columns["coolant_551_c"]
        return [None if math.isnan(coolant[i]) else round(coolant[i] + 40.0) for i in kept]
    if name == PHASE_SOURCE:
        phase_key = next((key for key in PHASE_SOURCES if key in columns), name)
        source: Sequence[float | None] = columns[phase_key]
    elif name in OPTIONAL_COLUMNS:
        source = columns.get(name, [None] * record_count)
    else:
        source = columns[name]
    if name in FLOAT_COLUMNS:
        return [_float_value(source[index]) for index in kept]
    return [_value(source[index]) for index in kept]


def read_snapshots(path: Path) -> Snapshots:
    """Return the verified snapshots of one MLG with unwrapped ticks."""
    recording = mlg_relation_audit.read_recording(Path(path))
    columns = recording.columns
    tick_key = "tick16" if "tick16" in columns else "seq8"
    tick_modulus = 65536 if tick_key == "tick16" else 256
    rows: list[int] = []
    unverified = 0
    for index, tick in enumerate(columns[tick_key]):
        if _value(tick) is None or _value(columns["schema_verified"][index]) != 1:
            unverified += 1
            continue
        rows.append(index)
    elapsed = columns.get("elapsed")
    ticks = mlg_retime.unwrap_ticks(
        (int(columns[tick_key][index]) for index in rows),
        None if elapsed is None else [elapsed[index] for index in rows],
        modulus=tick_modulus,
    )
    kept: list[int] = []
    kept_ticks: list[int] = []
    bridges = 0
    for index, tick in zip(rows, ticks, strict=True):
        if kept_ticks and tick == kept_ticks[-1]:
            bridges += 1
            continue
        kept.append(index)
        kept_ticks.append(tick)
    selected: dict[str, list[Any]] = {
        name: _select_column(columns, name, kept, recording.record_count) for name in COLUMNS
    }
    rpm = mlg_relation_audit.engine_speed_counts(recording)
    if rpm is None:
        raise ValueError(f"{Path(path).name}: the MLG carries no engine speed")
    selected["rpm_raw"] = [rpm[index] for index in kept]
    return Snapshots(
        Path(path),
        recording.sha256,
        recording.record_count,
        unverified,
        bridges,
        tuple(kept_ticks),
        selected,
    )


def refresh_phase(snapshots: Snapshots) -> dict[int, int]:
    """Map each context tag to the tick residue on which it refreshes."""
    residues: Counter[int] = Counter()
    words = snapshots.columns[PHASE_SOURCE]
    ticks = snapshots.ticks
    for index in range(1, len(snapshots)):
        previous, current = words[index - 1], words[index]
        if previous is not None and current is not None and previous != current:
            residues[ticks[index] % TAG_COUNT] += 1
    if len(residues) != 1:
        raise ValueError(
            f"{snapshots.path.name}: the tag-{PUBLISHED_TAG} word changes on "
            f"tick residues {dict(sorted(residues.items()))}"
        )
    (published,) = residues
    return {tag: (published + tag - PUBLISHED_TAG) % TAG_COUNT for tag in range(TAG_COUNT)}


def refreshes(snapshots: Snapshots, phase: dict[int, int], tag: int) -> list[int]:
    return [index for index, tick in enumerate(snapshots.ticks) if tick % TAG_COUNT == phase[tag]]


def published_value(calibration: Calibration, learned: int, adjustment: int) -> int:
    raw = learned + adjustment - NEUTRAL
    return min(max(raw, calibration.publication_low), calibration.publication_high)


def publication_relation(
    snapshots: Snapshots, phase: dict[int, int], calibration: Calibration, bank: int = 1
) -> Counter[str]:
    columns = snapshots.columns
    position = {tick: index for index, tick in enumerate(snapshots.ticks)}
    published = columns[f"ltft_b{bank}_raw"]
    learned = columns[f"ltft_learned_b{bank}_raw"]
    adjustment = columns[f"ltft_adjustment_b{bank}_raw"]
    result: Counter[str] = Counter()
    for index in refreshes(snapshots, phase, PUBLISHED_TAG):
        word = published[index]
        if word is None:
            continue
        tick = snapshots.ticks[index]
        before = position.get(tick - BRACKET_BEFORE)
        after = position.get(tick + BRACKET_AFTER)
        pairs = [
            (learned[i], adjustment[i])
            for i in (before, after)
            if i is not None and snapshots.segments[i] == snapshots.segments[index]
        ]
        if len(pairs) != 2 or any(None in pair for pair in pairs):
            result["unbracketed"] += 1
            continue
        if pairs[0] == pairs[1]:
            result["bracketed"] += 1
            expected = published_value(calibration, *pairs[0])
            if word == expected:
                result["exact"] += 1
                result["nonneutral_exact"] += expected != NEUTRAL
            elif word == NEUTRAL:
                result["forced_neutral"] += 1
            else:
                result["other"] += 1
        else:
            result["transition"] += 1
            candidates = {published_value(calibration, *pair) for pair in pairs}
            result["transition_bracket"] += word in candidates
    return result


def _select_axis_index(
    axis: tuple[int, ...],
    value: int,
    hysteresis: int,
    prior_index: int | None,
    *,
    shift: int = 0,
) -> int:
    index = 0
    while index < AXIS_POINTS - 1 and value >= axis[index + 1] << shift:
        index += 1
    if prior_index is not None and index != prior_index:
        if prior_index < index:
            if value < (axis[prior_index + 1] + hysteresis) << shift:
                index -= 1
        elif (axis[prior_index] - hysteresis) << shift < value:
            index += 1
    return index


def select_cell(calibration: Calibration, bfs: int, rpm_byte: int, prior: int | None) -> int:
    """Return the packed FUN 0005796C index row * 8 + column."""
    column = _select_axis_index(
        calibration.bfs_axis,
        bfs,
        calibration.bfs_hysteresis,
        None if prior is None else prior & 7,
        shift=8,
    )
    row = _select_axis_index(
        calibration.rpm_axis,
        rpm_byte,
        calibration.rpm_hysteresis,
        None if prior is None else prior >> 3,
    )
    return row * 8 + column


def replay_cells(snapshots: Snapshots, calibration: Calibration) -> list[int | None]:
    cells = []
    prior = None
    for index in range(len(snapshots)):
        bfs = snapshots.columns["bfs_raw"][index]
        rpm = snapshots.columns["rpm_raw"][index]
        if not snapshots.contiguous(index):
            prior = None
        if bfs is None or rpm is None:
            cells.append(None)
            prior = None
            continue
        prior = select_cell(calibration, bfs, min(255, rpm >> 2), prior)
        cells.append(prior)
    return cells


def in_hysteresis_band(calibration: Calibration, bfs: int | None, rpm: int | None) -> bool:
    """Return whether BFS or RPM lies inside a FUN 0005796C hysteresis band."""
    if bfs is not None:
        h_bfs = calibration.bfs_hysteresis << 8
        for threshold in calibration.bfs_axis[1:]:
            center = threshold << 8
            if center - h_bfs <= bfs <= center + h_bfs:
                return True
    if rpm is not None:
        rpm_byte = min(255, rpm >> 2)
        h_rpm = calibration.rpm_hysteresis
        for threshold in calibration.rpm_axis[1:]:
            if threshold - h_rpm <= rpm_byte <= threshold + h_rpm:
                return True
    return False


def update_bound(snapshots: Snapshots, calibration: Calibration, bank: int = 1) -> int:
    deviations: list[int] = [
        abs(int(value) - NEUTRAL)
        for value in snapshots.columns[f"stft_b{bank}_raw"]
        if value is not None
    ]
    gain = max(*calibration.gains, calibration.first_visit_gain)
    return (max(deviations, default=0) * gain) >> 8


def visit_changes(
    snapshots: Snapshots, phase: dict[int, int], cells: list[int | None], bank: int
) -> list[tuple[int, int]]:
    """Return the tag-0 sample pairs of one replayed cell visit whose word changes."""
    ticks = snapshots.ticks
    segments = snapshots.segments
    learned = snapshots.columns[f"ltft_learned_b{bank}_raw"]
    stable: list[int] = []
    visit_start = 0
    for index in range(len(snapshots)):
        if index and (cells[index] != cells[index - 1] or not snapshots.contiguous(index)):
            visit_start = index
        if (
            ticks[index] % TAG_COUNT == phase[LEARNED_TAG]
            and learned[index] is not None
            and cells[index] is not None
            and index - visit_start + 1 >= STABLE_VISIT
        ):
            stable.append(index)
    return [
        (first, second)
        for first, second in itertools.pairwise(stable)
        if cells[first] == cells[second]
        and ticks[second] - ticks[first] == TAG_COUNT
        and segments[second] == segments[first]
        and learned[first] != learned[second]
    ]


def learning_changes(
    snapshots: Snapshots, phase: dict[int, int], calibration: Calibration, bank: int = 1
) -> dict[str, int]:
    columns = snapshots.columns
    ticks = snapshots.ticks
    segments = snapshots.segments
    learned = columns[f"ltft_learned_b{bank}_raw"]
    stft = columns[f"stft_b{bank}_raw"]
    gear = columns["gear_raw"]
    samples = [i for i in refreshes(snapshots, phase, LEARNED_TAG) if learned[i] is not None]
    pairs = changes = park_pairs = park_changes = 0
    for first, second in itertools.pairwise(samples):
        if ticks[second] - ticks[first] == TAG_COUNT and segments[second] == segments[first]:
            pairs += 1
            changes += learned[first] != learned[second]
            if gear[first] == GEAR_P and gear[second] == GEAR_P:
                park_pairs += 1
                park_changes += learned[first] != learned[second]
    cells = replay_cells(snapshots, calibration)
    bound = update_bound(snapshots, calibration, bank)
    in_visit = updates = row0 = agree = neutral_stft = 0
    for first, second in visit_changes(snapshots, phase, cells, bank):
        in_visit += 1
        step = learned[second] - learned[first]
        if abs(step) > bound:
            continue
        updates += 1
        cell = cells[second]
        if cell is not None and cell < 8:
            row0 += 1
        if stft[second] is None or stft[second] == NEUTRAL:
            neutral_stft += 1
        else:
            agree += (step > 0) == (stft[second] > NEUTRAL)
    return {
        "learned_pair_count": pairs,
        "learned_change_count": changes,
        "gear_p_learned_pair_count": park_pairs,
        "gear_p_learned_change_count": park_changes,
        "update_bound": bound,
        "in_visit_change_count": in_visit,
        "in_visit_update_count": updates,
        "in_visit_over_bound_count": in_visit - updates,
        "row_0_update_count": row0,
        "update_stft_sign_agreement_count": agree,
        "update_stft_neutral_count": neutral_stft,
    }
