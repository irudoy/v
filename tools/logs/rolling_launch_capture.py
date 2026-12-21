"""Constants, sample dataclasses, and MLG/TRC capture readers for ``rolling_launch_audit``."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import hashlib
import math
from pathlib import Path

from patches import launch_control as rolling_launch
from tools.logs import can_telemetry
from tools.logs import mlg_relation_audit
from tools.logs import mlg_retime
from tools.logs import peak_trc_audit
from tools.logs.telemetry_model import (
    ASCD_BUTTON_ID,
    BASE_TICK_SECONDS,
    DASHBOARD_STATE_ID,
    DashboardModel,
    FrameRecord,
)

# The coordinate of a snapshot lies between the stock frames recorded with it
# and with the next snapshot apart from the update jitter that registry entry
# can_telemetry.stock_speed_bracket_2026_09_22 bounds; the margin exceeds it.
STOCK_RPM_MARGIN = 8
TELEMETRY_SOURCES = (
    "fuel_inhibit_mask",
    "final_timing_raw",
    "app1_raw",
    "bfs_raw",
    "knock_surface_state",
    "exhaust_cvtc_target_raw",
)
CONTEXT_SOURCES = (
    "ascd_button_raw",
    "dashboard_state_raw",
    "vehicle_speed_kmh",
    "coolant_raw",
)
# The Rolling Launch fields of the hold audit and their sample attributes.
# The phase and the abort reason are fixed and context fields; the others are
# slots of the dynamic page.
HOLD_SOURCES = {
    "rolling_launch_phase": "phase",
    "rolling_launch_abort_reason": "abort_reason",
    "rolling_launch_integrator_raw": "integrator",
    "rolling_launch_speed_error_raw": "speed_error",
    "rolling_launch_torque_fraction_raw": "torque_fraction",
    "rolling_launch_cut_counter": "cut_requests",
    "rolling_launch_control_error_raw": "control_error",
    "rolling_launch_law_output_raw": "law_output",
    "rolling_launch_mode_trim": "mode_trim",
    "rolling_launch_consumed_q_sum_raw": "consumed_q_sum",
    "rolling_launch_cut_fraction_raw": "cut_fraction",
    "rolling_launch_efficiency": "efficiency",
    "rolling_launch_speed_sample_raw": "speed_sample",
    "rolling_launch_selected_target_raw": "selected_target",
    "rolling_launch_status": "status",
    "rolling_launch_rpm_sample_raw": "rpm_sample",
    "rolling_launch_stock_command_raw": "stock_command",
    "rolling_launch_effective_command_raw": "effective_command",
    "rolling_launch_accepted_button_raw": "accepted_button",
    "rolling_launch_speed_age_raw": "speed_age",
    "ignition_dwell_angle_raw": "dwell",
}
WATCH_HOLD_ALIASES = {
    "rolling_launch_control_error_raw": ("lc_control_error", "rl_control_error"),
    "rolling_launch_law_output_raw": ("lc_law_output", "rl_law_output"),
    "rolling_launch_mode_trim": ("lc_mode_trim", "rl_mode_trim"),
    "rolling_launch_consumed_q_sum_raw": ("lc_consumed_q_sum", "rl_consumed_q_sum"),
    "rolling_launch_cut_fraction_raw": ("lc_cut_fraction", "rl_cut_fraction"),
    "rolling_launch_cut_counter": ("lc_cut_counter", "rl_cut_counter"),
    "rolling_launch_efficiency": ("lc_efficiency", "rl_efficiency"),
    "rolling_launch_speed_sample_raw": ("lc_speed_sample", "rl_speed_sample"),
    "rolling_launch_selected_target_raw": ("lc_selected_target", "lc_target_rpm", "rl_selected_target"),
    "rolling_launch_status": ("lc_status", "rl_status"),
    "rolling_launch_rpm_sample_raw": ("lc_rpm_sample", "rl_rpm_sample"),
    "rolling_launch_stock_command_raw": ("lc_stock_timing", "rl_stock_timing"),
    "rolling_launch_effective_command_raw": ("lc_effective_timing", "rl_effective_timing"),
    "rolling_launch_accepted_button_raw": ("lc_accepted_button", "rl_accepted_button"),
    "rolling_launch_speed_age_raw": ("lc_speed_age", "rl_speed_age"),
    "ignition_dwell_angle_raw": ("ignition_dwell_angle",),
}
# The sample attributes of the schema 6 views of the current runtime.
CURRENT_VIEWS = (
    "control_error", "law_output", "mode_trim", "consumed_q_sum",
    "cut_fraction", "efficiency", "speed_sample", "selected_target", "status",
    "rpm_sample", "stock_command", "effective_command", "accepted_button",
    "speed_age",
)
# The sample attributes of the hold fields of a historical endpoint.
HISTORICAL_VIEWS = ("speed_error", "integrator")
# The packed views of the runtime extension: wire_mode_trim, wire_efficiency
# and wire_status of patches/launch_control.py.
MODE_TRIM_VALUE_MASK = 0x3F
MODE_TRIM_SPEED_BIT = 6
MODE_TRIM_READY_BIT = 7
EFFICIENCY_VALUE_MASK = 0x3FF
EFFICIENCY_SPEED_BIT = 14
EFFICIENCY_READY_BIT = 15
STATUS_KIND_MASK = 0x03
# Value valid, frame age within the limit, and speed source ready.
STATUS_INPUTS_MASK = 0x1C
STATUS_CANCEL_BIT = 5
STATUS_RELEASED_BIT = 6
STATUS_BUTTON_MASK = 1 << STATUS_CANCEL_BIT | 1 << STATUS_RELEASED_BIT
STATUS_READY_BIT = 7
# Engine speed of one native count.
RPM_PER_COUNT = 12.5
# The receiver of 0x284 divides the speed word by ten and maps the invalid
# word 0xFFFF to zero (decode_speed_word), so a speed sample above this is
# no decoded speed.
SPEED_SAMPLE_MAX = 0xFFFE // 10
TICK_MS = BASE_TICK_SECONDS * 1000
# Spark events per tick and native RPM count: three events per revolution,
# 12.5 RPM per count, and 10.24 ms per tick.
EVENTS_PER_COUNT_TICK = 3 * RPM_PER_COUNT / 60 * 0.01024
# The six accumulators start a run at offsets that sum to 2.75 cuts, and each
# truncates less than one cut, so a run that owes E cuts makes more than
# E - 3.25 and at most E + 2.75. One event of phase uncertainty at each end of
# the run widens both sides by one cut.
_OFFSET_CUTS = (
    sum(rolling_launch.SPARK_CYLINDER_OFFSETS) / rolling_launch.SPARK_CUT_ONE
)
CUTS_BELOW = _OFFSET_CUTS - rolling_launch.SPARK_CYLINDER_COUNT - 1
CUTS_ABOVE = _OFFSET_CUTS + 1
# Frame 7 carries rolling_launch_abort_reason every 8 ticks in CAN telemetry v3
# (rate_div = 8); legacy v2 rotating context refreshed every 5 ticks.
CONTEXT_REFRESH_SNAPSHOTS_V2 = 5
CONTEXT_REFRESH_SNAPSHOTS_V3 = 8
CONTEXT_REFRESH_SNAPSHOTS = CONTEXT_REFRESH_SNAPSHOTS_V3
BRAKE_FRAME_ID = 0x354
BUS_IDS = {0x160, 0x174, 0x176, 0x177, 0x180, 0x280, 0x284, BRAKE_FRAME_ID, 0x421}


def _context_refresh_snapshots(samples, index):
    return (
        CONTEXT_REFRESH_SNAPSHOTS_V3
        if samples[index].configuration is None
        else CONTEXT_REFRESH_SNAPSHOTS_V2
    )


# Geometry of the dwell-start veto. Angles are crank degrees after tooth 7 of
# the event of cylinder n, and a command is such an angle.
# Tooth 7 is 110 degrees before compression TDC and starts every 120-degree
# event; the plate carries ten teeth per event, at 30, 40, ..., 120 degrees
# after it (defs/analysis/fuel/JK08A.fuel.md, Reference tooth and cylinder order).
EVENT_DEGREES = 120
EVENT_TEETH = 10
FIRST_TOOTH_DEGREES = 30
TOOTH_PITCH_DEGREES = 10
# The command of an advance is 110 - advance, so command 120 is 10 degrees
# after TDC (defs/analysis/ignition/JK08A.ignition-output.md, Crank reference and output edges).
# Builder 0x0004E080 places the GR11B reset edge, the dwell start of the
# successor cylinder n + 1, `120 - 0xFFFF237A` degrees after the command that
# 0xFFFF2022 holds (defs/analysis/ignition/JK08A.ignition-output.md, Secondary compare and
# overflow proof).
RESET_OFFSET_BASE = 120
# Normal scheduler 0x0002ACBA splits the reset command by ten at 0x0002AE24 and
# removes one decade at 0x0002AE34..0x0002AE3E, which adds ten degrees to the
# remainder: the reset compare is armed at a tooth 10..19 degrees before its
# edge. The arming reads the veto: the countdowns of tooth handler 0x00028EA2
# at 0x00029480..0x000295B6 and the immediate path at 0x0002AEDA..0x0002AEF2
# enable the POPCR reset action only while 0xFFFF8511 bit 7 is clear, and a
# later veto cannot withdraw an enabled action. Normalizer 0x00028DC8 at
# 0x0002AF14 converts the remaining 10-degree steps into tooth events across
# the gap: steps 1 and 2 arm on tooth 7 itself, 3..12 on event `steps - 2`, 13
# and 14 on event 10, and 15..24 on event `steps - 4` (defs/analysis/fuel/JK08A.fuel.md,
# Reference tooth and cylinder order).
NORMALIZED_GAP_STEPS = {1: 0, 2: 0, 13: 10, 14: 10}
# The configurations whose snapshots carry the veto geometry: the inputs
# configuration of the current runtime, and the launch-law configurations of
# a historical endpoint, whose commands come from the final timing.
CURRENT_VETO_CONFIGURATIONS = frozenset((5,))
HISTORICAL_VETO_CONFIGURATIONS = frozenset((1, 2))
CONFIGURATION_ID_MASK = 0x7F


@dataclass(frozen=True)
class Sample:
    tick: int
    button: int | None
    dashboard: int | None
    speed_kmh: float | None
    coolant_raw: int | None
    rpm_raw: int
    rpm_low: int
    rpm_high: int
    fuel_inhibit_mask: int
    final_timing_raw: int
    app1_raw: int
    bfs_raw: int
    knock_surface_state: int
    exhaust_cvtc_target_raw: int
    phase: int | None = None
    abort_reason: int | None = None
    integrator: int | None = None
    speed_error: int | None = None
    torque_fraction: int | None = None
    # The wrapping count of cut requests of the spark actuator.
    cut_requests: int | None = None
    # The schema 6 views of the runtime extension; see HOLD_SOURCES.
    control_error: int | None = None
    law_output: int | None = None
    mode_trim: int | None = None
    consumed_q_sum: int | None = None
    cut_fraction: int | None = None
    efficiency: int | None = None
    speed_sample: int | None = None
    selected_target: int | None = None
    status: int | None = None
    rpm_sample: int | None = None
    stock_command: int | None = None
    effective_command: int | None = None
    accepted_button: int | None = None
    speed_age: int | None = None
    # The coil dwell angle 0xFFFF237A in crank degrees.
    dwell: int | None = None
    # The configuration byte of the dynamic page.
    configuration: int | None = None
    # The selected map index of the rotating context, 0 for Map 1.
    map_index: int | None = None


@dataclass(frozen=True)
class DynamicPage:
    """The fields that the configuration byte of a snapshot makes current.

    A field outside the dynamic page is current in every snapshot. A slot
    field is current only when the configuration and group of the byte name
    it, because the dashboard holds the last value of a slot that the
    snapshot does not carry.
    """

    field: str | None
    dynamic: frozenset
    groups: dict

    @classmethod
    def of(cls, profile):
        if not profile or "configurations" not in profile:
            return cls(None, frozenset(), {})
        field = profile.get("dynamic_page", {}).get("configuration_field")
        dynamic = frozenset(
            name
            for row in profile.get("configurations", ())
            for names in row["groups"]
            for name in names
        )
        return cls(
            field,
            dynamic,
            {
                row["id"] | index << 7: frozenset(names)
                for row in profile.get("configurations", ())
                for index, names in enumerate(row["groups"])
            },
        )

    def carries(self, selector, name):
        return name not in self.dynamic or name in self.groups.get(selector, ())


@dataclass(frozen=True)
class TraceTiming:
    """Frame times of a TRC in milliseconds from the trace start.

    The page times align with the verified snapshots; the context frames hold
    byte 3 of every 0x239 frame and byte 5 of every 0x551 frame.
    `bus_frames` retains standard data frames by ID for the raw bus audit.
    """

    first_page_ms: tuple[float, ...]
    last_page_ms: tuple[float, ...]
    button_frames: tuple[tuple[float, int], ...]
    dashboard_frames: tuple[tuple[float, int], ...]
    bus_frames: dict[int, tuple[tuple[float, bytes], ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Capture:
    path: Path
    sha256: str
    samples: tuple[Sample, ...]
    timing: TraceTiming | None = None
    incomplete_tail: peak_trc_audit.IncompleteTail | None = None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _optional_int(value) -> int | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    return int(value)


def _optional_float(value) -> float | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    return float(value)


def _sample(tick: int, value, rpm_raw: int, page: DynamicPage) -> Sample:
    selector = None if page.field is None else _optional_int(value(page.field))
    return Sample(
        tick=tick,
        button=_optional_int(value("ascd_button_raw")),
        dashboard=_optional_int(value("dashboard_state_raw")),
        speed_kmh=_optional_float(value("vehicle_speed_kmh")),
        coolant_raw=_optional_int(value("coolant_raw")),
        rpm_raw=rpm_raw,
        rpm_low=rpm_raw,
        rpm_high=rpm_raw,
        **{name: int(value(name)) for name in TELEMETRY_SOURCES},
        **{
            attribute: (
                _optional_int(value(name)) if page.carries(selector, name) else None
            )
            for name, attribute in HOLD_SOURCES.items()
        },
        configuration=selector,
        map_index=_optional_int(value("active_map_index")),
    )


def stock_speed_pairs(samples) -> list[tuple[int, int]]:
    """Return the lower and upper word of the stock frames around each snapshot.

    The stock frame recorded with a snapshot precedes its group, and the frame
    recorded with the next snapshot follows it. A snapshot without a next one
    keeps its own frame.
    """
    pairs = []
    for index, sample in enumerate(samples):
        words = [sample.rpm_raw]
        if index + 1 < len(samples) and samples[index + 1].tick == sample.tick + 1:
            words.append(samples[index + 1].rpm_raw)
        pairs.append((min(words), max(words)))
    return pairs


def _stock_speed_bounds(samples: list[Sample]) -> list[Sample]:
    """Widen each stock-frame word to the words its snapshot can carry."""
    return [
        replace(
            sample,
            rpm_low=max(0, low - STOCK_RPM_MARGIN),
            rpm_high=high + STOCK_RPM_MARGIN,
        )
        for sample, (low, high) in zip(samples, stock_speed_pairs(samples))
    ]


def _watch_extra_sources(watch_session=None) -> dict[str, str]:
    """Map Dynamic Watch MLG column labels and slot names back to canonical slot names.

    Never shadows fixed telemetry or stock context channel names.
    """
    fixed = mlg_relation_audit._source_by_channel_name()
    hold_aliases = {
        alias
        for aliases in WATCH_HOLD_ALIASES.values()
        for alias in aliases
    }
    extra: dict[str, str] = {}
    try:
        catalog = can_telemetry.load_watch_catalog()
    except (OSError, ValueError):
        catalog = None
    if isinstance(catalog, dict):
        for entry in catalog.get("parameters", ()):
            name = entry.get("name")
            if not name or name not in hold_aliases:
                continue
            if name not in fixed:
                extra[name] = name
            label = entry.get("label")
            if label and label not in fixed:
                extra[label] = name
    if watch_session is not None:
        for slot in watch_session.slots:
            if slot.name not in fixed:
                extra[slot.name] = slot.name
            if slot.label and slot.label not in fixed:
                extra[slot.label] = slot.name
    return extra


def read_mlg(path: Path, *, watch_session=None) -> Capture:
    """Read the verified snapshots of one dashboard MLVLG recording."""
    path = Path(path)
    if watch_session is None:
        watch_session = can_telemetry.load_watch_sidecar(path)
    extra_sources = _watch_extra_sources(watch_session)
    recording_ = mlg_relation_audit.read_recording(path, extra_sources=extra_sources)
    columns = recording_.columns
    tick_key = "tick16" if "tick16" in columns else "seq8"
    tick_modulus = 65536 if tick_key == "tick16" else 256
    app1_from_stock = "app1_raw" not in columns and "app_180_pct" in columns
    coolant_from_stock = "coolant_raw" not in columns and "coolant_551_c" in columns
    required_telemetry = tuple(
        name for name in TELEMETRY_SOURCES
        if not (app1_from_stock and name == "app1_raw")
    )
    required_context = tuple(
        name for name in CONTEXT_SOURCES
        if not (coolant_from_stock and name == "coolant_raw")
    )
    required = (tick_key, "schema_verified", *required_telemetry, *required_context)
    missing = mlg_relation_audit.missing_channels(recording_, required)
    rpm = mlg_relation_audit.engine_speed_counts(recording_)
    if rpm is None:
        missing.append("engine speed")
    if missing:
        raise ValueError(f"{path}: missing channels {', '.join(missing)}")
    ticks = mlg_retime.unwrap_ticks(
        columns[tick_key], columns.get("elapsed"), modulus=tick_modulus
    )
    page = DynamicPage.of(can_telemetry.load_schema())
    samples = []
    previous = None
    for index, tick in enumerate(ticks):
        # A bridge record repeats the preceding snapshot, tick included.
        if tick == previous or columns["schema_verified"][index] != 1:
            continue
        previous = tick
        if rpm[index] is None:
            continue

        def value(name, idx=index):
            if name in columns:
                return columns[name][idx]
            for alias in WATCH_HOLD_ALIASES.get(name, ()):
                if alias in columns:
                    return columns[alias][idx]
            if name == "app1_raw" and app1_from_stock:
                pct = _optional_float(columns["app_180_pct"][idx])
                return None if pct is None else int(round(pct * 8.0))
            if name == "coolant_raw" and coolant_from_stock:
                deg = _optional_float(columns["coolant_551_c"][idx])
                return None if deg is None else int(round(deg + 40.0))
            return None

        if any(_optional_int(value(name)) is None for name in TELEMETRY_SOURCES):
            continue
        samples.append(_sample(tick, value, rpm[index], page))
    return Capture(
        Path(path), recording_.sha256, tuple(_stock_speed_bounds(samples))
    )


def read_trc(
    path: Path,
    *,
    profile: str = "tuning",
    can_id: int = 0x6F0,
    tick_divisor: int = 1,
    watch_session=None,
) -> Capture:
    """Replay a PEAK TRC through the dashboard model into verified snapshots."""
    path = Path(path)
    digest = _sha256_file(path)
    trace = peak_trc_audit.load_trace(path)
    if watch_session is None:
        watch_session = can_telemetry.load_watch_sidecar(path)
    model = DashboardModel(
        can_id=can_id, tick_divisor=tick_divisor, watch_session=watch_session
    )
    page = DynamicPage.of(model.decoder.schema)
    samples = []
    first_pages = []
    last_pages = []
    buttons = []
    dashboard = []
    bus = {can_id: [] for can_id in BUS_IDS}
    group_start = None
    pedal_180 = None
    run = None
    core_sources = tuple(s for s in TELEMETRY_SOURCES if s != "app1_raw")
    for frame in trace.frames:
        timestamp = frame.offset_ms / 1000.0
        standard = not frame.extended and not frame.remote
        if standard and frame.can_id in bus:
            bus[frame.can_id].append((frame.offset_ms, bytes(frame.data)))
        if standard and frame.can_id == 0x180 and len(frame.data) >= 7:
            pedal_180 = (frame.data[5] << 2) | (frame.data[6] >> 6)
        if standard and frame.can_id == can_id and len(frame.data) == 8:
            group_start = frame.offset_ms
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
        if standard and frame.can_id == ASCD_BUTTON_ID and len(frame.data) >= 4:
            buttons.append((frame.offset_ms, model.ascd_button_raw))
        elif (
            standard and frame.can_id == DASHBOARD_STATE_ID and len(frame.data) >= 6
        ):
            dashboard.append((frame.offset_ms, model.dashboard_state_raw))
        if snapshot is None or not model.schema_verified or group_start is None:
            continue
        if any(name not in model.raw for name in core_sources):
            continue
        app1 = model.raw.get("app1_raw", model.watch_raw.get("app1_raw", pedal_180))
        if app1 is None:
            continue
        rpm_raw = model.engine_speed_counts
        if rpm_raw is None:
            continue
        if run is None:
            run = snapshot.run
        elif snapshot.run != run:
            raise ValueError(f"{path}: the capture spans more than one producer run")

        def value(name):
            if name in snapshot.watch_fields:
                return snapshot.watch_fields[name]
            for alias in WATCH_HOLD_ALIASES.get(name, ()):
                if alias in snapshot.watch_fields:
                    return snapshot.watch_fields[alias]
            if name in model.raw:
                return model.raw[name]
            if name == "app1_raw":
                return app1
            if name == "coolant_raw" and model.coolant_551_c is not None:
                return int(round(model.coolant_551_c + 40.0))
            return getattr(model, name, None)

        samples.append(_sample(snapshot.unwrapped_tick, value, rpm_raw, page))
        first_pages.append(group_start)
        last_pages.append(frame.offset_ms)
    timing = TraceTiming(
        tuple(first_pages), tuple(last_pages), tuple(buttons), tuple(dashboard),
        {can_id: tuple(frames) for can_id, frames in bus.items()},
    )
    return Capture(
        path, digest, tuple(_stock_speed_bounds(samples)), timing, trace.incomplete_tail
    )


def read_capture(path: Path, **options) -> Capture:
    if Path(path).suffix.lower() == ".trc":
        return read_trc(path, **options)
    return read_mlg(path)
