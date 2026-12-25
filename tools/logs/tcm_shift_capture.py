"""Capture decoding, dataclasses, and shift-event helpers for ``tcm_shift_audit``."""

from __future__ import annotations

import bisect
import hashlib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from tools.logs import can_telemetry, can_telemetry_schema, peak_trc_audit
from tools.logs.telemetry_model import DashboardModel, FrameRecord
from tools.logs.torque_scale_audit import FULL_PEDAL_APP1, RE5R05A_RATIOS

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

_T = TypeVar("_T")

TELEMETRY_ID = can_telemetry_schema.MAX_BASE_CAN_ID
GEAR_ID = 0x174
SPEED_ID = 0x176
PHASE_ID = 0x177
ACTUAL_ID = 0x180
LIMITED_ID = 0x160
SELECTOR_ID = 0x421
TCM_GROUP_MS = 2.0
SNAPSHOT_FIELDS = (
    "app1_raw",
    "engine_torque_state_raw",
    "throttle_request_bounded_raw",
    "throttle_target_shared_raw",
    "final_timing_raw",
    "fuel_inhibit_mask",
)
# Optional snapshot fields: 0xFFFF1866 on a fixed page, 0xFFFF23C2 on the
# dynamic page in the default configuration only.
REDUCTION_FIELD = "transmission_reduction_state_raw"
TRANSITION_FIELD = "torque_transition_state_raw"
PACK_DIVISOR = 5
PACK_ZERO = 800
PACK_MAX = 4094
IDLE_SHIFT_CODE = 0x78
STATUS_EPISODE_VALUE = 3
# Frames of one status episode lie at most this far apart.
EPISODE_GAP_S = 0.1
# Word B is back at its default after this many consecutive default frames.
RAMP_SETTLE_FRAMES = 10
# Episode windows run from this long before the first value-3 frame to this
# long after word B settles.
EPISODE_MARGIN_S = (0.03, 0.05)
# A burst of nonzero 0x177 byte 4 frames tolerates this many zero frames.
BURST_ZERO_GAP = 1
# Burst windows run from this long before the first to this long after the
# last nonzero frame of the burst.
BURST_MARGIN_S = (0.03, 0.5)
# Upshift divergence is counted up to this long after the shift window closes.
DIVERGENCE_TAIL_S = 0.3
# Timing and pedal references of a burst come from this span before it.
BURST_REFERENCE_S = 0.3
# Word B of a TCM frame at most this old binds a pass.
BINDING_WINDOW_S = 0.03
BINDING_FRAMES = 4
CLOSED_PEDAL_APP1 = 160
# A transition run follows a burst or a nonzero reduction run that starts by
# its start and ends at most this long before it. The relation is temporal:
# 0xFFFF23C2 also has inputs that no stream carries.
TRANSITION_GAP_S = BINDING_WINDOW_S
# 0x421 byte 0 codes of the drive and manual positions (defs/analysis/can/JK08A.can.md).
DRIVE_SELECTORS = {0x20: "D", 0x28: "DS"}
MANUAL_SELECTORS = {0x80: 1, 0x88: 2, 0x90: 3, 0x98: 4, 0xA0: 5}
RATIO_TOLERANCE = 0.02
RATIO_MIN_TURBINE = 800
RATIO_MIN_OUTPUT = 300


@dataclass(frozen=True)
class Snapshot:
    tick: int
    first_page_s: float
    rpm_raw: int
    app1_raw: int
    torque_state_raw: int
    request_raw: int
    throttle_target_raw: int
    timing_raw: int
    fuel_inhibit_mask: int
    reduction_raw: int | None = None
    transition_raw: int | None = None


@dataclass(frozen=True)
class TcmFrame:
    seconds: float
    gear: bytes
    speed: bytes
    phase: bytes
    selector: int | None

    @property
    def target(self) -> int:
        return self.gear[3] >> 4

    @property
    def current(self) -> int:
        return self.gear[3] & 0x0F

    @property
    def counter(self) -> int:
        return self.gear[4] & 0x0F

    @property
    def status(self) -> int:
        return self.gear[4] >> 5

    @property
    def word_a(self) -> int:
        return self.gear[0] << 4 | self.gear[1] >> 4

    @property
    def word_b(self) -> int:
        return (self.gear[1] & 0x0F) << 8 | self.gear[2]

    @property
    def output_speed(self) -> int:
        return int.from_bytes(self.speed[0:2], "big")

    @property
    def turbine_speed(self) -> int:
        return int.from_bytes(self.speed[2:4], "big")

    @property
    def gear_phase(self) -> int:
        return self.phase[2] & 0x07

    @property
    def reduction(self) -> int:
        return self.phase[4]

    @property
    def shift_code(self) -> int:
        return self.phase[5]


@dataclass(frozen=True)
class Pass:
    snapshot: Snapshot
    actual_word: int
    request_word: int
    limited_word: int
    parallel_word: int
    # 0x180 byte 5 and bits 7..6 of byte 6: the pedal word that the TCM
    # receives.
    pedal_word: int | None = None

    @property
    def seconds(self) -> float:
        return self.snapshot.first_page_s

    @property
    def diverged(self) -> bool:
        return self.actual_word != self.parallel_word


@dataclass(frozen=True)
class Capture:
    path: Path
    sha256: str
    snapshots: tuple[Snapshot, ...]
    tcm: tuple[TcmFrame, ...]
    passes: tuple[Pass, ...]
    selector_frames: tuple[tuple[float, int], ...]


@dataclass(frozen=True)
class ShiftEvent:
    target_index: int
    end_index: int
    window_end_index: int
    completed: bool
    source: int
    destination: int

    @property
    def upshift(self) -> bool:
        return self.destination > self.source

    @property
    def name(self) -> str:
        return f"{self.source}-{self.destination}"


@dataclass(frozen=True)
class Episode:
    start_index: int
    end_index: int
    settled_index: int
    value_frames: int


def pack(raw: int) -> int:
    """The ECU packer: clamp(trunc0(raw / 5) + 800, 0, 4094)."""
    quotient = abs(raw) // PACK_DIVISOR
    if raw < 0:
        quotient = -quotient
    return max(0, min(PACK_MAX, quotient + PACK_ZERO))


def unpack(word: int) -> int:
    return PACK_DIVISOR * (word - PACK_ZERO)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _optional(raw: Mapping[str, Any], name: str) -> int | None:
    value = raw.get(name)
    return None if value is None else int(value)


def join_passes(
    snapshots: Sequence[Snapshot], ecu: Mapping[int, Sequence[tuple[float, bytes]]]
) -> tuple[Pass, ...]:
    """Pair snapshot j with the last ECU frames after the first page of snapshot j + 1."""
    starts = [snapshot.first_page_s for snapshot in snapshots]
    latest: dict[int, dict[int, bytes]] = {}
    for can_id, frames in ecu.items():
        by_snapshot: dict[int, bytes] = {}
        for seconds, data in frames:
            index = bisect.bisect_right(starts, seconds) - 1
            if index >= 0:
                by_snapshot[index] = data
        latest[can_id] = by_snapshot
    passes = []
    for index, snapshot in enumerate(snapshots[:-1]):
        if snapshots[index + 1].tick != snapshot.tick + 1:
            continue
        actual = latest[ACTUAL_ID].get(index + 1)
        limited = latest[LIMITED_ID].get(index + 1)
        if actual is None or limited is None:
            continue
        passes.append(
            Pass(
                snapshot,
                actual_word=actual[2] << 4 | actual[3] >> 4,
                request_word=(actual[3] & 0x0F) << 8 | actual[4],
                limited_word=limited[0] << 4 | limited[1] >> 4,
                parallel_word=(limited[1] & 0x0F) << 8 | limited[2],
                pedal_word=actual[5] << 2 | actual[6] >> 6 if len(actual) >= 7 else None,
            )
        )
    return tuple(passes)


def _collect_tcm_frame(
    pending: dict[int, tuple[float, bytes]],
    frame_id: int,
    seconds: float,
    data: bytes,
    path: Path,
) -> tuple[float, bytes, bytes, bytes] | None:
    if len(data) < 6:
        raise ValueError(f"{path}: short TCM frame 0x{frame_id:03X} at {seconds:.3f} s")
    if frame_id == GEAR_ID:
        if pending:
            raise ValueError(f"{path}: incomplete TCM group at {pending[GEAR_ID][0]:.3f} s")
        pending[GEAR_ID] = (seconds, data)
    else:
        if GEAR_ID not in pending or frame_id in pending:
            raise ValueError(f"{path}: TCM frame 0x{frame_id:03X} outside a group")
        if (seconds - pending[GEAR_ID][0]) * 1000.0 >= TCM_GROUP_MS:
            raise ValueError(f"{path}: late TCM frame 0x{frame_id:03X}")
        pending[frame_id] = (seconds, data)
    if len(pending) < 3:
        return None
    group = (
        pending[GEAR_ID][0],
        pending[GEAR_ID][1],
        pending[SPEED_ID][1],
        pending[PHASE_ID][1],
    )
    pending.clear()
    return group


def _build_snapshot(
    model: DashboardModel,
    tick: int,
    group_start: float,
    pedal_180: int | None,
    watch_fields: Mapping[str, Any] | None,
) -> Snapshot | None:
    raw = {**model.raw, **model.watch_raw}
    if "app1_raw" not in raw and pedal_180 is not None:
        raw["app1_raw"] = pedal_180
    if "engine_torque_state_raw" not in raw and "request_flow_raw" in raw:
        raw["engine_torque_state_raw"] = raw["request_flow_raw"]
    if "throttle_target_shared_raw" not in raw and "throttle_target_channel_0_raw" in raw:
        raw["throttle_target_shared_raw"] = raw["throttle_target_channel_0_raw"]
    if any(name not in raw for name in SNAPSHOT_FIELDS):
        return None
    rpm_raw = model.engine_speed_counts
    if rpm_raw is None:
        return None
    transition_source = raw if watch_fields is None else watch_fields
    return Snapshot(
        tick=tick,
        first_page_s=group_start,
        rpm_raw=rpm_raw,
        app1_raw=int(raw["app1_raw"]),
        torque_state_raw=int(raw["engine_torque_state_raw"]),
        request_raw=int(raw["throttle_request_bounded_raw"]),
        throttle_target_raw=int(raw["throttle_target_shared_raw"]),
        timing_raw=int(raw["final_timing_raw"]),
        fuel_inhibit_mask=int(raw["fuel_inhibit_mask"]),
        reduction_raw=_optional(raw, REDUCTION_FIELD),
        transition_raw=_optional(transition_source, TRANSITION_FIELD),
    )


def _backfill_pedal(
    snapshots: list[Snapshot],
    ecu: Mapping[int, Sequence[tuple[float, bytes]]],
    model: DashboardModel,
) -> tuple[list[Snapshot], tuple[Pass, ...]]:
    passes = join_passes(snapshots, ecu)
    if "app1_raw" not in model.raw and "app1_raw" not in model.watch_raw:
        pedal_by_tick = {
            item.snapshot.tick: item.pedal_word for item in passes if item.pedal_word is not None
        }
        snapshots = [
            replace(snap, app1_raw=pedal_by_tick.get(snap.tick, snap.app1_raw))
            for snap in snapshots
        ]
        passes = join_passes(snapshots, ecu)
    return snapshots, passes


@dataclass
class _TraceBusState:
    ecu: dict[int, list[tuple[float, bytes]]]
    tcm: list[TcmFrame]
    selector_frames: list[tuple[float, int]]
    pending: dict[int, tuple[float, bytes]]
    group_start: float | None = None
    selector: int | None = None
    pedal_180: int | None = None

    def observe(
        self,
        frame_id: int,
        seconds: float,
        data: bytes,
        can_id: int,
        path: Path,
    ) -> None:
        if frame_id == can_id and len(data) == 8:
            self.group_start = seconds
        elif frame_id == SELECTOR_ID and data:
            self.selector = data[0]
            self.selector_frames.append((seconds, self.selector))
        elif frame_id in self.ecu and len(data) >= 5:
            self.ecu[frame_id].append((seconds, data))
            if frame_id == ACTUAL_ID and len(data) >= 7:
                self.pedal_180 = (data[5] << 2) | (data[6] >> 6)
        elif frame_id in (GEAR_ID, SPEED_ID, PHASE_ID):
            group = _collect_tcm_frame(self.pending, frame_id, seconds, data, path)
            if group is not None:
                self.tcm.append(TcmFrame(*group, self.selector))


def read_trc(
    path: Path,
    *,
    profile: str = "tuning",
    can_id: int = TELEMETRY_ID,
    tick_divisor: int = 1,
    watch_session: can_telemetry.WatchSession | None = None,
) -> Capture:
    """Replay a PEAK TRC into snapshots, TCM groups, and joined passes."""
    path = Path(path)
    trace = peak_trc_audit.load_trace(path)
    if watch_session is None:
        watch_session = can_telemetry.load_watch_sidecar(path)
    has_transition_watch = watch_session is not None and any(
        s.name == TRANSITION_FIELD for s in watch_session.slots
    )
    model = DashboardModel(can_id=can_id, tick_divisor=tick_divisor, watch_session=watch_session)
    snapshots: list[Snapshot] = []
    bus = _TraceBusState(
        ecu={ACTUAL_ID: [], LIMITED_ID: []},
        tcm=[],
        selector_frames=[],
        pending={},
    )
    run: int | None = None
    for frame in trace.frames:
        seconds = frame.offset_ms / 1000.0
        if not frame.extended and not frame.remote:
            bus.observe(frame.can_id, seconds, bytes(frame.data), can_id, path)
        snapshot = model.process_frame(
            FrameRecord(
                arbitration_id=frame.can_id,
                data=frame.data,
                timestamp=seconds,
                received_monotonic=seconds,
                is_extended_id=frame.extended,
                is_remote_frame=frame.remote,
            ),
            now=seconds,
        )
        if snapshot is None or not model.schema_verified or bus.group_start is None:
            continue
        built = _build_snapshot(
            model,
            snapshot.unwrapped_tick,
            bus.group_start,
            bus.pedal_180,
            snapshot.watch_fields if has_transition_watch else None,
        )
        if built is None:
            continue
        if run is None:
            run = snapshot.run
        elif snapshot.run != run:
            raise ValueError(f"{path}: the capture spans more than one producer run")
        snapshots.append(built)
    if not snapshots:
        raise ValueError(f"{path}: no verified snapshot of telemetry profile {profile!r}")
    snapshots, passes = _backfill_pedal(snapshots, bus.ecu, model)
    return Capture(
        path,
        sha256_file(path),
        tuple(snapshots),
        tuple(bus.tcm),
        passes,
        tuple(bus.selector_frames),
    )


def shift_events(tcm: Sequence[TcmFrame]) -> list[ShiftEvent]:
    events = []
    count = len(tcm)
    for index in range(1, count):
        frame = tcm[index]
        if frame.target == tcm[index - 1].target:
            continue
        if not (1 <= frame.target <= 7 and 1 <= frame.current <= 7):
            continue
        if frame.target == frame.current:
            continue
        end = index
        completed = False
        while end < count:
            if tcm[end].current == frame.target:
                completed = True
                break
            if tcm[end].target != frame.target:
                break
            end += 1
        window_end = next(
            (k for k in range(index, count) if tcm[k].shift_code == IDLE_SHIFT_CODE), count - 1
        )
        events.append(
            ShiftEvent(
                index, min(end, count - 1), window_end, completed, frame.current, frame.target
            )
        )
    return events


def status_episodes(tcm: Sequence[TcmFrame], default_word_b: int) -> list[Episode]:
    runs: list[list[int]] = []
    for index, frame in enumerate(tcm):
        if frame.status != STATUS_EPISODE_VALUE:
            continue
        if runs and frame.seconds - tcm[runs[-1][1]].seconds <= EPISODE_GAP_S:
            runs[-1][1] = index
            runs[-1][2] += 1
        else:
            runs.append([index, index, 1])
    episodes = []
    for start, end, value_frames in runs:
        settled = end + 1
        while settled < len(tcm) - RAMP_SETTLE_FRAMES and not all(
            tcm[settled + step].word_b == default_word_b for step in range(RAMP_SETTLE_FRAMES)
        ):
            settled += 1
        episodes.append(Episode(start, end, min(settled, len(tcm) - 1), value_frames))
    return episodes


def reduction_bursts(tcm: Sequence[TcmFrame]) -> list[tuple[int, int]]:
    """Index ranges of nonzero 0x177 byte 4 runs that tolerate BURST_ZERO_GAP zeros."""
    bursts = []
    index = 0
    count = len(tcm)
    while index < count:
        if not tcm[index].reduction:
            index += 1
            continue
        end = index
        while True:
            ahead = next(
                (
                    step
                    for step in range(1, BURST_ZERO_GAP + 2)
                    if end + step < count and tcm[end + step].reduction
                ),
                None,
            )
            if ahead is None:
                break
            end += ahead
        bursts.append((index, end))
        index = end + 1
    return bursts


def selector_name(selector: int | None) -> str:
    if selector in DRIVE_SELECTORS:
        return DRIVE_SELECTORS[selector]
    if selector in MANUAL_SELECTORS:
        return f"M{MANUAL_SELECTORS[selector]}"
    return "" if selector is None else f"0x{selector:02X}"


def pedal_class(event: ShiftEvent, selector: int | None, app1: int) -> str:
    """Upshift, manual downshift, or the pedal class of a D or DS downshift by APP1."""
    if event.upshift:
        return "upshift"
    if selector in MANUAL_SELECTORS:
        return "manual"
    if selector not in DRIVE_SELECTORS:
        return "other"
    if app1 <= CLOSED_PEDAL_APP1:
        return "closed"
    return "full" if app1 >= FULL_PEDAL_APP1 else "pressed"


def reduction_relation(
    snapshots: Sequence[Snapshot], tcm: Sequence[TcmFrame], tcm_times: Sequence[float]
) -> list[tuple[str, int | None]]:
    """(kind, lag) of each snapshot against the 0x177 byte 4 of the TCM groups
    at most BINDING_WINDOW_S before its first page, newest first.

    `direct`: the state equals byte 4 << 8 of a group; the lag is the index of
    the newest such group when the groups differ, else None. `cleared`: the
    state is zero while every group carries a nonzero byte 4. `other`: another
    nonzero state. `unbound`: no group lies in the window. `unobserved`: the
    snapshot carries no state.
    """
    relation = []
    for snapshot in snapshots:
        state = snapshot.reduction_raw
        if state is None:
            relation.append(("unobserved", None))
            continue
        index = _frame_at(tcm_times, snapshot.first_page_s)
        groups = [
            tcm[k]
            for k in range(index, max(-1, index - BINDING_FRAMES), -1)
            if snapshot.first_page_s - tcm[k].seconds <= BINDING_WINDOW_S
        ]
        if not groups:
            relation.append(("unbound", None))
            continue
        lags = [lag for lag, frame in enumerate(groups) if frame.reduction << 8 == state]
        if lags:
            varied = len({frame.reduction for frame in groups}) > 1
            relation.append(("direct", lags[0] if varied else None))
        elif state == 0:
            relation.append(("cleared", None))
        else:
            relation.append(("other", None))
    return relation


def snapshot_runs(
    snapshots: Sequence[Snapshot], member: Callable[[int], bool]
) -> list[tuple[int, int]]:
    """Index ranges of consecutive-tick snapshots for which `member` holds."""
    runs: list[list[int]] = []
    for index, snapshot in enumerate(snapshots):
        if not member(index):
            continue
        if runs and runs[-1][1] == index - 1 and snapshots[index - 1].tick + 1 == snapshot.tick:
            runs[-1][1] = index
        else:
            runs.append([index, index])
    return [(start, end) for start, end in runs]


def mechanical_gear(output_speed: int, turbine_speed: int) -> int | None:
    """Gear whose inverse RE5R05A ratio matches output / turbine within the tolerance."""
    if turbine_speed <= 0:
        return None
    ratio = output_speed / turbine_speed
    for gear, gear_ratio in RE5R05A_RATIOS.items():
        inverse = 1.0 / gear_ratio
        if abs(ratio - inverse) <= RATIO_TOLERANCE * inverse:
            return gear
    return 0


def _frame_at(times: Sequence[float], seconds: float) -> int:
    return bisect.bisect_right(times, seconds) - 1


def _snapshot_at(
    snapshots: Sequence[Snapshot], starts: Sequence[float], seconds: float
) -> Snapshot:
    return snapshots[max(0, bisect.bisect_right(starts, seconds) - 1)]


def _between(items: Sequence[_T], times: Sequence[float], start: float, end: float) -> Sequence[_T]:
    return items[bisect.bisect_left(times, start) : bisect.bisect_right(times, end)]


def _before(items: Sequence[_T], times: Sequence[float], start: float, end: float) -> Sequence[_T]:
    return items[bisect.bisect_left(times, start) : bisect.bisect_left(times, end)]


def _run_count(times: Sequence[float], gap: float) -> int:
    runs = 0
    previous = None
    for seconds in times:
        if previous is None or seconds - previous > gap:
            runs += 1
        previous = seconds
    return runs


def _rounded(value: float, digits: int = 3) -> float:
    return round(value, digits)
