"""Hold calibration loading, veto geometry, and regulation dataclasses for Rolling Launch."""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING

from patches import build_rom, calibration_ranges, runtime_endpoints, runtime_targets
from patches.launch_control import launch_control as rolling_launch
from tools.logs import mlg_relation_audit
from tools.logs.rolling_launch_capture import (
    CONFIGURATION_ID_MASK,
    CURRENT_VETO_CONFIGURATIONS,
    EVENT_DEGREES,
    EVENT_TEETH,
    FIRST_TOOTH_DEGREES,
    HISTORICAL_VETO_CONFIGURATIONS,
    NORMALIZED_GAP_STEPS,
    RESET_OFFSET_BASE,
    TOOTH_PITCH_DEGREES,
    _context_refresh_snapshots,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from tools.logs.rolling_launch_capture import Sample


@dataclass(frozen=True)
class VetoPoint:
    """The veto geometry of one snapshot: the margin in crank degrees of the
    reset arming of cylinder n + 1 after the spark of cylinder n, and the
    engine speed in counts of 12.5 RPM, the dwell, and the primary and stock
    commands that give it."""

    tick: int
    margin: int
    rpm_raw: int
    dwell: int
    primary: int
    stock: int


@dataclass(frozen=True)
class VetoCheck:
    """The order of the spark of cylinder n and the reset arming of cylinder
    n + 1 over the ACTIVE snapshots of one run.

    A dwell-start veto set at the spark withholds the cut only when that
    arming follows the spark. `active_ticks` counts the ACTIVE snapshots of
    the run and `covered_ticks` those of a veto configuration; each covered
    snapshot is on time, coincident, late, or missing, without a command or a
    dwell of its own or of a snapshot one tick away. `requests` counts the cut
    requests of each class, or is None when a snapshot lacks the counter;
    the requests up to the first inactive snapshot follow the last ACTIVE
    one. `minimum` is the snapshot with the smallest margin.
    `classified_ticks` are the ticks of the coincident and late snapshots,
    whose arming does not follow the spark, and `classified_rpm` their
    engine-speed range in counts of 12.5 RPM.
    `shared_command` marks the current runtime, whose effective command
    reaches both schedulers and which decides the veto at the dwell arming,
    so its classes are a report; a historical endpoint passes the stock
    command to the reset builder, and its classes are the verdict of its
    dwell-start veto.
    """

    active_ticks: int
    covered_ticks: int
    on_time: int
    coincident: int
    late: int
    missing: int
    requests: dict[str, int] | None
    minimum: VetoPoint | None
    shared_command: bool
    classified_ticks: frozenset[int] = frozenset()
    classified_rpm: tuple[int, int] | None = None

    @property
    def passed(self) -> bool | None:
        """None without a covered snapshot; otherwise every covered
        snapshot arms the reset after the spark."""
        if not self.covered_ticks:
            return None
        return not (self.late or self.coincident or self.missing)

    @property
    def classified(self) -> int:
        """The snapshots whose arming does not follow the spark."""
        return self.coincident + self.late

    @property
    def classified_share(self) -> float | None:
        """The classified share of the covered snapshots with a geometry, or
        None without one."""
        placed = self.covered_ticks - self.missing
        return self.classified / placed if placed else None


@dataclass(frozen=True)
class Regulation:
    """The regulation of one class of ACTIVE snapshots of a current run.

    `error` is the (minimum, mean, maximum) of the regulated quantity less
    its target over the snapshots that give it: engine speed less the launch
    RPM of the map slot in counts of 12.5 RPM under the RPM regulator, and
    vehicle speed less the selected target in km/h*10 under the speed
    regulator. A published control error gives it directly; otherwise the
    stock frame of the snapshot and the target of the run give it. `q` is
    the (minimum, mean, maximum) of the published cut fraction. Each is None
    without a value.
    """

    ticks: int
    error: tuple[float, float, float] | None
    q: tuple[float, float, float] | None


@dataclass(frozen=True)
class CoverageGap:
    """The ACTIVE snapshots of a run that carry none of the hold fields of
    the endpoint: their count, the snapshots of the run, and the page
    configuration IDs that they carry, None without a configuration byte."""

    ticks: int
    snapshots: int
    configurations: tuple[int | None, ...]


@dataclass(frozen=True)
class HoldRun:
    """One ACTIVE run of contiguous snapshots and its audit results.

    `law_ticks` counts the snapshots whose controller output was checked
    against the model law, `actuation_ticks` the snapshots whose published
    cut fraction was checked against the output and the trim efficiency of
    the same snapshot, and `input_ticks` the snapshots whose inputs, target,
    or shared ignition command were checked.
    `target_speed` is the range of the stock-frame speed minus the published
    speed error in km/h*10, which stays narrow while the speed word follows
    the frame; it is None under the RPM regulator. `requested_cuts` and
    `owed` are None outside hold mode and when the capture does not bound
    the cuts that the run owes. The owed cuts of a historical endpoint follow
    the delivered fractions, the engine speed, and the trim efficiency of
    the map slot; those of the current runtime are the consumed q sum that
    the spark actuator publishes, over 1000, from the reset of its
    accumulators before the run. `floor_ticks` counts the hold snapshots
    whose trim the floor command clips, so the applied retard is smaller
    than the trim of the slot. `release_cuts` counts the cut requests from
    the snapshot that shows the accepted release of the run to the next run
    or a gap, or is None without that snapshot or its counter. `veto` is the
    veto check of a hold-mode run, and `regulation` maps "classified" and
    "other" to the Regulation of the classified snapshots of the veto check
    of a current run and of its other ACTIVE snapshots; it is None for a
    historical endpoint, outside hold mode, and without one regulator kind.
    `target_check` is None
    without a published target, "checked" when the target follows the map
    slot or the speed sample of the accepted CANCEL edge, "bracketed" when
    it lies between the speed samples of the snapshots around an edge
    without its own, and "unchecked" when the capture lacks that evidence.
    `speed_source_ticks` counts the speed samples checked against the 0x284
    frames of a TRC, or is None without them. `gap` is the CoverageGap of a
    run with a snapshot that carries none of the hold fields, whose audit
    checks nothing, or None.
    """

    start_tick: int
    end_tick: int
    abort_reason: int | None
    law_ticks: int
    failures: tuple[tuple[int, str], ...]
    target_speed: tuple[float, float] | None
    requested_cuts: int | None
    owed: tuple[float, float] | None
    floor_ticks: int = 0
    kind: int | None = None
    actuation_ticks: int = 0
    input_ticks: int = 0
    release_cuts: int | None = None
    veto: VetoCheck | None = None
    target_check: str | None = None
    speed_source_ticks: int | None = None
    regulation: dict[str, Regulation] | None = None
    gap: CoverageGap | None = None

    @property
    def requested_cuts_inside(self) -> bool | None:
        if self.requested_cuts is None or self.owed is None:
            return None
        return self.owed[0] < self.requested_cuts <= self.owed[1]

    @property
    def checked_ticks(self) -> int:
        return self.law_ticks + self.actuation_ticks + self.input_ticks


@dataclass(frozen=True)
class HoldSlot:
    """The controller and spark-actuator settings of one map slot of a
    historical endpoint."""

    integral_gain: int
    max_trim: int = 0
    floor_command: int = 0
    trim_efficiency: int = rolling_launch.U_ONE


@dataclass(frozen=True)
class HoldCalibration:
    """The settings of a flashed Rolling Launch record that the hold audit
    replays. `endpoint` is "current" or the key of the registered historical
    endpoint whose record they come from, and `schema` the schema of the
    record. The slots of the current runtime are `rolling_launch.Slot`
    values beside its efficiency `table`; those of a historical endpoint are
    `HoldSlot` values. `target_speed_offset` is the offset of the current
    SPEED target over the speed captured at the accepted CANCEL edge."""

    endpoint: str
    hold: bool
    window_top: int
    window_width: int
    u_rate_limit: int
    integrator_limit: int
    abort_above: int
    abort_below: int
    slots: tuple[rolling_launch.Slot | HoldSlot, ...]
    schema: int = rolling_launch.CONFIG_SCHEMA_VERSION
    table: rolling_launch.EfficiencyTable | None = None
    speed_frame_age_limit: int | None = None
    target_speed_offset: int | None = None

    def slot(self, index: int) -> rolling_launch.Slot | HoldSlot:
        return self.slots[index]


def _bit(value: int, bit: int) -> bool:
    return bool(value >> bit & 1)


def _reason_name(reason: int | None) -> str:
    if reason is None:
        return "unknown"
    try:
        return rolling_launch.AbortReason(reason).name
    except ValueError:
        return str(reason)


def stock_apc_command(final_timing_raw: int) -> int:
    """The stock APC command of a final-timing byte, before the trim."""
    return (mlg_relation_audit.APC_COMMAND_BASE - final_timing_raw) & 0xFF


def reset_arming(command: int) -> int:
    """The angle of the tooth whose handler arms the GR11B compare of a
    reset command: one decade removed, the remaining 10-degree steps
    normalized into tooth events across the gap. Zero tooth events arm on
    tooth 7 itself, the earliest instant of the event."""
    if not 0 <= command <= 0xFF:
        raise ValueError(f"reset command {command} is outside the byte range")
    steps = max(command // TOOTH_PITCH_DEGREES - 1, 0)
    events = NORMALIZED_GAP_STEPS.get(steps)
    if events is None:
        events = steps - 2 if 3 <= steps <= 12 else max(steps - 4, 0)
    cycles, tooth = divmod(events, EVENT_TEETH)
    return cycles * EVENT_DEGREES + (
        FIRST_TOOTH_DEGREES + (tooth - 1) * TOOTH_PITCH_DEGREES if tooth else 0
    )


def veto_margin(primary: int, secondary: int, dwell: int) -> int:
    """Crank degrees from the spark of cylinder n at the primary command to
    the reset arming of cylinder n + 1, whose edge lies `120 - dwell`
    degrees after the secondary command. A positive margin lets the veto of
    the spark reach the arming; zero leaves the order to the interrupt
    service, and a negative margin arms the dwell before the veto."""
    return reset_arming(secondary + RESET_OFFSET_BASE - dwell) - primary


def _int_field(fields: Mapping[str, object], key: str) -> int:
    value = fields[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"historical field {key!r} is not an int")
    return value


def _hold_slots(fields: Mapping[str, object], schema: int) -> tuple[HoldSlot, ...]:
    if schema == 4:
        return (HoldSlot(_int_field(fields, "integral_gain")),) * (
            runtime_endpoints.SPEED_HOLD_SLOT_COUNT
        )
    raw_slots = fields["slots"]
    if not isinstance(raw_slots, (list, tuple)):
        raise TypeError("historical slots field is not a sequence")
    result: list[HoldSlot] = []
    for raw_slot in raw_slots:
        if not isinstance(raw_slot, dict):
            raise TypeError("historical slot entry is not a mapping")
        result.append(
            HoldSlot(
                integral_gain=_int_field(raw_slot, "integral_gain"),
                max_trim=_int_field(raw_slot, "max_trim"),
                floor_command=_int_field(raw_slot, "floor_command"),
                trim_efficiency=_int_field(raw_slot, "trim_efficiency"),
            )
        )
    return tuple(result)


def endpoint_calibration(record: bytes, state: str, table: bytes | None = None) -> HoldCalibration:
    """Return the hold settings of the Rolling Launch record of an endpoint
    state: "current" with the bytes of its efficiency table, or the key of a
    registered historical endpoint whose speed-hold record has one integral
    gain for every map (schema 4) or per-map slots with the fixed trim
    (schema 5)."""
    if state == "current":
        try:
            calibration = rolling_launch.Calibration.from_bytes(record)
        except ValueError:
            calibration = None
        if calibration is None or not calibration.is_valid() or calibration.to_bytes() != record:
            raise ValueError("the current Rolling Launch record is invalid")
        try:
            efficiency = rolling_launch.EfficiencyTable.from_bytes(table or b"")
        except ValueError:
            raise ValueError("the current efficiency table is invalid") from None
        return HoldCalibration(
            endpoint=state,
            hold=True,
            window_top=calibration.window_top,
            window_width=calibration.window_width,
            u_rate_limit=calibration.u_rate_limit,
            integrator_limit=calibration.integrator_limit,
            abort_above=calibration.abort_above,
            abort_below=calibration.abort_below,
            slots=calibration.slots,
            schema=calibration.schema_version,
            table=efficiency,
            speed_frame_age_limit=calibration.speed_frame_age_limit,
            target_speed_offset=calibration.target_speed_offset,
        )
    schema = runtime_endpoints.historical_endpoint(state).configuration_schema_version
    if schema not in runtime_endpoints.SPEED_HOLD_SCHEMA_FORMATS:
        raise ValueError(f"the schema {schema} record of endpoint {state!r} has no speed hold")
    fields = runtime_endpoints.historical_configuration_fields(record, schema)
    return HoldCalibration(
        endpoint=state,
        hold=fields["mode"] == "hold",
        window_top=_int_field(fields, "window_top"),
        window_width=_int_field(fields, "window_width"),
        u_rate_limit=_int_field(fields, "u_rate_limit"),
        integrator_limit=_int_field(fields, "integrator_limit"),
        abort_above=_int_field(fields, "abort_above"),
        abort_below=_int_field(fields, "abort_below"),
        slots=_hold_slots(fields, schema),
        schema=schema,
    )


def read_calibration(image: Path) -> HoldCalibration:
    """Read the hold settings of a flashed image from the Rolling Launch
    record of the runtime endpoint that the image carries, and for the
    current runtime from its efficiency table."""
    data = Path(image).read_bytes()
    try:
        rom, _detection = build_rom.select_rom(data, build_rom.AUTO_ROM)
    except build_rom.BuildError as error:
        raise ValueError(f"{image}: {error}") from None
    target = runtime_targets.load_runtime_target(rom)
    if target.rolling_layout is None:
        raise ValueError(f"{image}: {rom} has no Rolling Launch runtime")
    stock = target.stock_image.data
    if len(data) != len(stock):
        raise ValueError(f"{image}: image has {len(data)} bytes, expected {len(stock)}")
    if all(data[offset] == stock[offset] for offset in calibration_ranges.load(rom).write_offsets):
        state = "absent"
    else:
        state = runtime_endpoints.classify_runtime(data, target, str(image)).rolling
    if state == "absent":
        raise ValueError(f"{image}: the image carries no Rolling Launch runtime")
    record = runtime_endpoints.configuration_record(data, target.rolling_layout, state)
    table = None
    if state == "current":
        span = target.rolling_layout.efficiency
        table = bytes(data[span.start : span.end])
    try:
        return endpoint_calibration(record, state, table)
    except ValueError as error:
        raise ValueError(f"{image}: {error}") from None


def run_slot(
    samples: Sequence[Sample],
    start: int,
    end: int,
    calibration: HoldCalibration,
) -> rolling_launch.Slot | HoldSlot:
    """The map slot of an ACTIVE run: the slot of the selected map that the
    context refresh reports within the run and the snapshots before it."""
    slots = set(calibration.slots)
    if len(slots) == 1:
        return calibration.slots[0]
    first = max(0, start - _context_refresh_snapshots(samples, start))
    indices = {
        sample.map_index for sample in samples[first : end + 1] if sample.map_index is not None
    }
    if len(indices) != 1 or not 0 <= min(indices) < len(calibration.slots):
        raise ValueError(
            f"tick {samples[start].tick}: the capture lacks one selected map"
            " for the run of a configuration with per-map slots"
        )
    return calibration.slot(indices.pop())


def _predecessor(samples: Sequence[Sample], index: int) -> Sample | None:
    if index and samples[index - 1].tick == samples[index].tick - 1:
        return samples[index - 1]
    return None


def _veto_covered(sample: Sample, *, current: bool) -> bool:
    if sample.configuration is None:
        return current and (
            sample.dwell is not None
            or (sample.effective_command is not None and sample.stock_command is not None)
        )
    configurations = CURRENT_VETO_CONFIGURATIONS if current else HISTORICAL_VETO_CONFIGURATIONS
    return sample.configuration & CONFIGURATION_ID_MASK in configurations


def _veto_commands(
    sample: Sample,
    *,
    current: bool,
    slot: HoldSlot | None,
) -> tuple[int, int, int, int] | None:
    """(primary, secondary, stock, RPM) of a snapshot, or None."""
    if current:
        if sample.effective_command is None or sample.stock_command is None:
            return None
        rpm = sample.rpm_sample if sample.rpm_sample is not None else sample.rpm_raw
        # The effective command reaches the primary scheduler and,
        # through 0xFFFF2022, reset builder 0x0004E080.
        return sample.effective_command, sample.effective_command, sample.stock_command, rpm
    if slot is None:
        raise TypeError("historical veto check requires a HoldSlot")
    stock = stock_apc_command(sample.final_timing_raw)
    primary = max(stock, min(stock + slot.max_trim, slot.floor_command)) if slot.max_trim else stock
    # The adapter of a historical endpoint changes the primary command
    # alone; the reset builder reads the stock byte at 0xFFFF2022.
    return primary, stock, stock, sample.rpm_raw


def _veto_neighbours(
    samples: Sequence[Sample],
    index: int,
    *,
    current: bool,
) -> Iterator[Sample]:
    for other in (index - 1, index + 1):
        if (
            0 <= other < len(samples)
            and abs(samples[other].tick - samples[index].tick) == 1
            and _veto_covered(samples[other], current=current)
        ):
            yield samples[other]


def _veto_snapshot_point(
    samples: Sequence[Sample],
    index: int,
    *,
    current: bool,
    slot: HoldSlot | None,
) -> VetoPoint | None:
    sample = samples[index]
    own = _veto_commands(sample, current=current, slot=slot)
    pairs: list[tuple[tuple[int, int, int, int], int]] = []
    if own is not None and sample.dwell is not None:
        pairs.append((own, sample.dwell))
    else:
        for other in _veto_neighbours(samples, index, current=current):
            if own is not None and other.dwell is not None:
                pairs.append((own, other.dwell))
            elif own is None and sample.dwell is not None:
                found = _veto_commands(other, current=current, slot=slot)
                if found is not None:
                    pairs.append((found, sample.dwell))
    points: list[VetoPoint] = []
    for (primary, secondary, stock, rpm), dwell in pairs:
        try:
            margin = veto_margin(primary, secondary, dwell)
        except ValueError:
            continue
        points.append(VetoPoint(sample.tick, margin, rpm, dwell, primary, stock))
    return min(points, key=lambda item: item.margin) if points else None


def _veto_requests(
    samples: Sequence[Sample],
    start: int,
    end: int,
    classes: Mapping[int, str],
    count_keys: Sequence[str],
) -> dict[str, int] | None:
    if start <= 0 or end + 1 >= len(samples):
        return None
    raw_counters = [sample.cut_requests for sample in samples[start - 1 : end + 2]]
    counters = [counter for counter in raw_counters if counter is not None]
    if len(counters) != len(raw_counters):
        return None
    requests = dict.fromkeys((*count_keys, "unchecked"), 0)
    deltas = [(after - before) & 0xFF for before, after in pairwise(counters)]
    # The requests up to the first inactive snapshot follow the
    # geometry of the last ACTIVE one.
    exit_delta = deltas.pop()
    deltas[-1] += exit_delta
    for index, delta in zip(range(start, end + 1), deltas, strict=True):
        requests[classes.get(index, "unchecked")] += delta
    return requests


def veto_check(
    samples: Sequence[Sample],
    start: int,
    end: int,
    calibration: HoldCalibration,
) -> VetoCheck | None:
    """Place the reset arming of cylinder n + 1 against the spark of
    cylinder n for every ACTIVE snapshot of a hold-mode run of a veto
    configuration; None outside hold mode.

    Configuration 5 of the current runtime carries the dwell in group 0 and
    the engine speed and the stock and effective commands in group 1, so a
    snapshot pairs with each snapshot of the configuration one tick away
    and takes the smallest margin. The launch-law configurations of a
    historical endpoint carry the dwell in group 0; the stock command is the
    final timing of every snapshot, and the primary command adds the trim of
    the map slot up to its floor.
    """
    if not calibration.hold:
        return None
    current = calibration.table is not None
    raw_slot = None if current else run_slot(samples, start, end, calibration)
    slot = raw_slot if isinstance(raw_slot, HoldSlot) else None
    classes: dict[int, str] = {}
    counts = dict.fromkeys(("on_time", "coincident", "late", "missing"), 0)
    minimum: VetoPoint | None = None
    classified: dict[int, int] = {}
    for index in range(start, end + 1):
        sample = samples[index]
        if not _veto_covered(sample, current=current):
            continue
        point = _veto_snapshot_point(samples, index, current=current, slot=slot)
        if point is None:
            classes[index] = "missing"
            counts["missing"] += 1
            continue
        name = "late" if point.margin < 0 else "coincident" if point.margin == 0 else "on_time"
        classes[index] = name
        counts[name] += 1
        if name != "on_time":
            classified[sample.tick] = point.rpm_raw
        if minimum is None or point.margin < minimum.margin:
            minimum = point
    requests = _veto_requests(samples, start, end, classes, tuple(counts))
    return VetoCheck(
        active_ticks=end - start + 1,
        covered_ticks=sum(
            _veto_covered(sample, current=current) for sample in samples[start : end + 1]
        ),
        on_time=counts["on_time"],
        coincident=counts["coincident"],
        late=counts["late"],
        missing=counts["missing"],
        requests=requests,
        minimum=minimum,
        shared_command=current,
        classified_ticks=frozenset(classified),
        classified_rpm=(
            (min(classified.values()), max(classified.values())) if classified else None
        ),
    )


def _statistics(values: Sequence[float]) -> tuple[float, float, float] | None:
    if not values:
        return None
    return min(values), statistics.fmean(values), max(values)


def run_regulation(
    samples: Sequence[Sample],
    span: tuple[int, int],
    kind: int,
    target: int | None,
    classified_ticks: frozenset[int],
) -> dict[str, Regulation]:
    """The Regulation of the classified and the other ACTIVE snapshots of
    a current run of one regulator `kind` and `target`: the launch RPM of
    the map slot, or the selected speed target, or None when the run
    publishes none."""
    start, end = span
    rpm = kind == rolling_launch.Branch.STATIONARY
    has_speed_sample = not rpm and any(
        sample.speed_sample is not None for sample in samples[start : end + 1]
    )

    def error(sample: Sample) -> float | None:
        if sample.control_error is not None:
            return sample.control_error
        if target is None:
            return None
        if rpm:
            return sample.rpm_raw - target
        if has_speed_sample:
            return None if sample.speed_sample is None else sample.speed_sample - target
        if sample.speed_kmh is None:
            return None
        return sample.speed_kmh * 10 - target

    groups: dict[str, list[Sample]] = {"classified": [], "other": []}
    for sample in samples[start : end + 1]:
        name = "classified" if sample.tick in classified_ticks else "other"
        groups[name].append(sample)
    return {
        name: Regulation(
            ticks=len(members),
            error=_statistics([value for value in map(error, members) if value is not None]),
            q=_statistics(
                [member.cut_fraction for member in members if member.cut_fraction is not None]
            ),
        )
        for name, members in groups.items()
    }
