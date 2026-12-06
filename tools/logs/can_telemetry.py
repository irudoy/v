#!/usr/bin/env python3
"""Decode CAN Telemetry v3 Multi-ID staggered frames and Dynamic Watch."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import enum
import json
import math
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.logs import can_telemetry_schema

DEFAULT_SCHEMA = ROOT / "patches" / "can-telemetry-schema.json"
DEFAULT_WATCH_CATALOG = ROOT / "patches" / "can-telemetry-watch-catalog.json"
CANDUMP_COMPACT = re.compile(
    r"(?:^|\s)(?P<can_id>[0-9A-Fa-f]{3})#(?P<data>[0-9A-Fa-f]{16})(?:\s|$)"
)
TICK_SECONDS = 0.01024
RESTART_GAP_SECONDS = 0.5
PRODUCER_RUN_TICK_MAX = 0x10
QUEUE_TOLERANCE_SECONDS = 1.0
STREAM_GAP_SECONDS = 0.1
STREAM_FLOOR_SECONDS = 1.0
DASHBOARD_KEYS = frozenset({
    "label", "digits", "unit", "hexadecimal", "group", "panel", "panel_label",
    "order", "description", "feed",
})
FEED_KEYS = frozenset({"key", "name", "format", "minimum", "maximum", "step"})
FEED_KEY = re.compile(r"[a-z][a-z0-9_]*")
DISPLAY_UNITS = {"percent": "%", "ratio": "", "count": "cnt"}


class TickStep(enum.Enum):
    """The relation of one tick's seq8 to the previous accepted tick."""

    FORWARD = "forward"
    RESTART = "restart"
    STALE = "stale"


def tick_step(previous_seq8, seq8, elapsed=None, *, modulus=256):
    """Classify ``seq8`` (0..modulus-1) against the previous accepted tick.

    ``elapsed`` is the receive time in seconds since that tick, or None when
    the input carries no receive times.
    """
    mask = modulus - 1
    half = modulus >> 1
    restart_window = PRODUCER_RUN_TICK_MAX if modulus <= 256 else 0x100
    delta = (seq8 - previous_seq8) & mask
    timed = (
        elapsed is not None
        and math.isfinite(elapsed)
        and elapsed >= 0
    )
    if delta == 0:
        if timed and elapsed > RESTART_GAP_SECONDS:
            return TickStep.RESTART
        return TickStep.STALE
    if delta >= half:
        if timed and elapsed > RESTART_GAP_SECONDS:
            return TickStep.RESTART
        if seq8 <= restart_window:
            return TickStep.RESTART
        return TickStep.STALE
    if timed and delta > (elapsed + QUEUE_TOLERANCE_SECONDS) / TICK_SECONDS + 1:
        return TickStep.RESTART
    return TickStep.FORWARD


def receive_gap(previous_time, time):
    """The receive time between two snapshots, or None without both times."""
    if previous_time is None or time is None:
        return None
    try:
        gap = float(time) - float(previous_time)
    except (TypeError, ValueError):
        return None
    return gap if math.isfinite(gap) else None


def stream_pauses(ticks, times, tick_seconds):
    """Return the recorded pause time that precedes each snapshot."""
    count = len(times)
    lag = [time - tick * tick_seconds for tick, time in zip(ticks, times)]
    candidates = [
        index
        for index in range(1, count)
        if times[index] - times[index - 1] > STREAM_GAP_SECONDS
    ]
    pauses = [0.0] * count
    stream_start = 0
    for position, start in enumerate(candidates):
        end = candidates[position + 1] if position + 1 < len(candidates) else count
        first = start - 1
        while (
            first > stream_start
            and (ticks[start - 1] - ticks[first - 1]) * tick_seconds
            <= STREAM_FLOOR_SECONDS
        ):
            first -= 1
        span = times[start] - times[start - 1] + STREAM_FLOOR_SECONDS
        last = start + 1
        while last < end and (ticks[last] - ticks[start]) * tick_seconds <= span:
            last += 1
        rise = min(lag[start:last]) - min(lag[first:start])
        if rise > STREAM_GAP_SECONDS:
            pauses[start] = rise
            stream_start = start
    return pauses


class DecodeError(ValueError):
    """Raised when a telemetry schema or frame is invalid."""


@dataclass(frozen=True)
class WatchSession:
    """Host-side manifest of an active Dynamic Watch configuration."""

    generation: int
    divider: int
    groups: tuple[tuple[can_telemetry_schema.WatchSlotSpec, ...], ...]

    @property
    def slots(self) -> tuple[can_telemetry_schema.WatchSlotSpec, ...]:
        return tuple(slot for group in self.groups for slot in group)

    def decode_frame(self, payload: bytes) -> tuple[int, int, dict[str, int]] | None:
        """Decode one 0x6F9 Dynamic Watch frame if its generation matches."""
        if len(payload) != 8:
            return None
        header = payload[0]
        gen = header & 0x3F
        sub_group = (header >> 6) & 0x03
        if gen != self.generation or sub_group >= len(self.groups):
            return None
        group = self.groups[sub_group]
        offset = 1
        values: dict[str, int] = {}
        for slot in group:
            end = offset + slot.width
            if end > 8:
                return None
            values[slot.name] = int.from_bytes(
                payload[offset:end], "big", signed=slot.signed
            )
            offset = end
        if any(payload[offset:8]):
            return None
        return gen, sub_group, values

    def to_dict(self) -> dict:
        return {
            "generation": self.generation,
            "divider": self.divider,
            "groups": [
                [
                    {
                        "name": slot.name,
                        "address": f"0x{slot.address:08X}",
                        "width": slot.width,
                        "signed": slot.signed,
                        "scale": slot.scale,
                        "label": slot.label or slot.name,
                        "unit": slot.unit,
                        "digits": slot.digits,
                        "group": slot.group,
                        "description": slot.description,
                    }
                    for slot in group
                ]
                for group in self.groups
            ],
        }

    @classmethod
    def from_dict(cls, data: dict) -> WatchSession:
        groups = tuple(
            tuple(
                can_telemetry_schema.WatchSlotSpec(
                    name=row["name"],
                    address=int(row["address"], 0) if isinstance(row["address"], str) else int(row["address"]),
                    width=int(row["width"]),
                    signed=bool(row["signed"]),
                    scale=str(row.get("scale", "raw count")),
                    label=str(row.get("label", row["name"])),
                    unit=str(row.get("unit", "")),
                    digits=int(row.get("digits", 0)),
                    group=str(row.get("group", "Watch")),
                    description=str(row.get("description", "")),
                )
                for row in group
            )
            for group in data["groups"]
        )
        return cls(
            generation=int(data["generation"]),
            divider=int(data.get("divider", 1)),
            groups=groups,
        )


def watch_sidecar_path(path: Path) -> Path:
    """Return the companion ``.watch.json`` path for a TRC or MLG capture."""
    path = Path(path)
    return path.with_name(path.name + ".watch.json")


def save_watch_sidecar(path: Path, session: WatchSession) -> Path:
    """Persist ``session`` beside ``path`` and return the written sidecar path."""
    sidecar = watch_sidecar_path(path)
    sidecar.write_text(
        json.dumps(session.to_dict(), indent=2) + "\n", encoding="utf-8"
    )
    return sidecar


def load_watch_sidecar(path: Path) -> WatchSession | None:
    """Load a companion ``.watch.json`` sidecar for ``path`` when present."""
    path = Path(path)
    for candidate in (watch_sidecar_path(path), path.with_suffix(".watch.json")):
        if candidate.is_file():
            return WatchSession.from_dict(
                json.loads(candidate.read_text(encoding="utf-8"))
            )
    return None


@dataclass(frozen=True)
class Snapshot:
    seq8: int
    phase: int
    run: int
    unwrapped_tick: int
    fields: dict[str, int]
    schema_verified: bool
    timestamp: float | None
    watch_fields: dict[str, int]
    watch_generation: int | None = None
    watch_sub_group: int | None = None


_SCHEMA_CACHE: dict[tuple[str, int, int], dict] = {}
_CATALOG_CACHE: dict[tuple[str, int, int], dict] = {}


def load_schema(path=DEFAULT_SCHEMA):
    """Load and validate a v3 wire schema document."""
    path = Path(path)
    try:
        resolved = path.resolve()
        st = resolved.stat()
    except OSError as error:
        raise DecodeError(f"cannot load telemetry schema {path}: {error}") from error
    cache_key = (str(resolved), st.st_mtime_ns, st.st_size)
    cached = _SCHEMA_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise DecodeError(f"cannot load telemetry schema {path}: {error}") from error
    parsed = parse_schema(raw)
    if len(_SCHEMA_CACHE) >= 32:
        _SCHEMA_CACHE.clear()
    _SCHEMA_CACHE[cache_key] = parsed
    return parsed


def load_watch_catalog(path=DEFAULT_WATCH_CATALOG):
    """Load the generated Dynamic Watch RAM parameter catalog."""
    path = Path(path)
    try:
        resolved = path.resolve()
        st = resolved.stat()
    except OSError as error:
        raise DecodeError(f"cannot load watch catalog {path}: {error}") from error
    cache_key = (str(resolved), st.st_mtime_ns, st.st_size)
    cached = _CATALOG_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise DecodeError(f"cannot load watch catalog {path}: {error}") from error
    if (
        not isinstance(raw, dict)
        or raw.get("schema_version") != can_telemetry_schema.SCHEMA_VERSION
        or raw.get("protocol_version") != can_telemetry_schema.PROTOCOL_VERSION
        or not isinstance(raw.get("parameters"), list)
    ):
        raise DecodeError(f"invalid watch catalog contract in {path}")
    if len(_CATALOG_CACHE) >= 16:
        _CATALOG_CACHE.clear()
    _CATALOG_CACHE[cache_key] = raw
    return raw


def parse_schema(raw):
    """Validate a CAN Telemetry v3 schema document and attach derived lookup tables."""
    if not isinstance(raw, dict):
        raise DecodeError("telemetry schema root must be an object")
    protocol_version = raw.get("protocol_version")
    frame = raw.get("frame")
    frames = raw.get("frames")
    fields = raw.get("fields")
    watch = raw.get("watch")
    try:
        crc16 = int(raw.get("schema_crc16"), 0)
    except (TypeError, ValueError) as error:
        raise DecodeError("telemetry schema has an invalid schema_crc16") from error
    if (
        raw.get("schema_version") != can_telemetry_schema.SCHEMA_VERSION
        or protocol_version != can_telemetry_schema.PROTOCOL_VERSION
        or raw.get("byte_order") != "big"
        or not 0 <= crc16 <= 0xFFFF
        or not isinstance(frame, dict)
        or frame.get("format") != "standard_11_bit_classical_can"
        or frame.get("dlc") != 8
        or not isinstance(frames, list)
        or not frames
        or not isinstance(fields, list)
        or not fields
        or not isinstance(watch, dict)
    ):
        raise DecodeError("telemetry v3 schema transport contract differs")

    frame_by_index = {}
    for index, row in enumerate(frames):
        ctx = f"frames[{index}]"
        if (
            not isinstance(row, dict)
            or set(row) != {"frame", "name", "rate_div", "phase"}
            or type(row["frame"]) is not int
            or not 0 <= row["frame"] < len(frames)
            or not _text(row["name"])
            or row["rate_div"] not in (1, 2, 4, 8)
            or type(row["phase"]) is not int
            or not 0 <= row["phase"] < row["rate_div"]
        ):
            raise DecodeError(f"{ctx} has an invalid frame schedule")
        if row["frame"] in frame_by_index:
            raise DecodeError(f"{ctx} duplicates frame index {row['frame']}")
        frame_by_index[row["frame"]] = row
    if set(frame_by_index) != set(range(len(frames))):
        raise DecodeError("frames must be numbered contiguously from 0")

    occupied = {}
    field_names = set()
    by_frame: dict[int, list[dict]] = {idx: [] for idx in frame_by_index}
    for index, field in enumerate(fields):
        ctx = f"fields[{index}]"
        _validate_schema_field(field, ctx)
        frame_idx = field.get("frame")
        offset = field.get("offset")
        width = field["width"]
        if (
            type(frame_idx) is not int
            or frame_idx not in frame_by_index
            or type(offset) is not int
            or not 0 <= offset <= 7
            or offset + width > 8
        ):
            raise DecodeError(f"{ctx} has invalid frame placement")
        if field["name"] in field_names:
            raise DecodeError(f"duplicate field name {field['name']!r}")
        field_names.add(field["name"])
        for byte_offset in range(offset, offset + width):
            key = (frame_idx, byte_offset)
            if key in occupied:
                raise DecodeError(f"{ctx} overlaps {occupied[key]}")
            occupied[key] = field["name"]
        by_frame[frame_idx].append(field)

    for frame_idx in frame_by_index:
        missing = [
            offset for offset in range(8) if (frame_idx, offset) not in occupied
        ]
        if missing:
            raise DecodeError(f"frame {frame_idx} lacks bytes {missing}")

    if "seq8" not in field_names or occupied.get((0, 0)) != "seq8":
        raise DecodeError("frame 0 byte 0 must carry seq8")
    health_frame = next(
        (row["frame"] for row in frames if row["name"] == "health"), None
    )
    if health_frame is None:
        raise DecodeError("schema must define a health frame")
    health_names = {field["name"] for field in by_frame[health_frame]}
    if not {"protocol_version", "schema_crc16"} <= health_names:
        raise DecodeError("health frame lacks protocol_version or schema_crc16")

    if can_telemetry_schema.schema_crc16(raw) != crc16:
        raise DecodeError("schema_crc16 does not match the canonical wire layout")
    _validate_presentation(fields, "schema")

    # Precompute expected core frames and terminator for each of the 8 phases.
    phase_frames: dict[int, tuple[int, ...]] = {}
    for phase in range(8):
        due = tuple(
            idx
            for idx in sorted(frame_by_index)
            if phase % frame_by_index[idx]["rate_div"] == frame_by_index[idx]["phase"]
        )
        phase_frames[phase] = due

    document = dict(raw)
    document["_crc16"] = crc16
    document["_health_frame"] = health_frame
    document["_frame_by_index"] = frame_by_index
    document["_fields_by_frame"] = {
        idx: tuple(sorted(rows, key=lambda f: f["offset"]))
        for idx, rows in by_frame.items()
    }
    document["_phase_frames"] = phase_frames
    document["_watch_offset"] = int(watch.get("frame_offset", can_telemetry_schema.WATCH_FRAME_OFFSET))
    return document


def _validate_schema_field(field, context):
    if not isinstance(field, dict):
        raise DecodeError(f"{context} must be an object")
    name = field.get("name")
    width = field.get("width")
    signed = field.get("signed")
    scale = field.get("scale")
    if (
        not isinstance(name, str)
        or not name
        or type(width) is not int
        or not 1 <= width <= 4
        or type(signed) is not bool
        or not isinstance(scale, str)
        or not scale
    ):
        raise DecodeError(f"{context} has an invalid field contract")
    try:
        terms = can_telemetry_schema.scale_terms(scale)
    except ValueError as error:
        raise DecodeError(f"{context}: {error}") from error
    stated = {
        key: field[key]
        for key in ("conversion", "candidate", "unit", "values", "bits", "field")
        if key in field
    }
    if stated != terms:
        raise DecodeError(
            f"{context} differs from the conversion, unit, values, or bits of its scale"
        )
    dashboard = field.get("dashboard")
    if dashboard is not None:
        _validate_dashboard(dashboard, terms, f"{context}.dashboard")


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _number(value):
    return type(value) in (int, float)


def _validate_dashboard(dashboard, terms, context):
    if not isinstance(dashboard, dict) or not set(dashboard) <= DASHBOARD_KEYS:
        raise DecodeError(f"{context} must be an object of presentation keys")
    optional_text = ("unit", "panel", "panel_label", "description")
    if (
        not _text(dashboard.get("label"))
        or not _text(dashboard.get("group"))
        or type(dashboard.get("digits")) is not int
        or not 0 <= dashboard["digits"] <= 9
        or any(
            key in dashboard and not _text(dashboard[key])
            for key in optional_text
        )
        or type(dashboard.get("hexadecimal", False)) is not bool
        or ("order" in dashboard) != ("panel" in dashboard)
        or ("panel_label" in dashboard and "panel" not in dashboard)
        or ("order" in dashboard and type(dashboard["order"]) is not int)
    ):
        raise DecodeError(f"{context} has an invalid presentation")
    if ("unit" in terms or "unit" in terms.get("field", {})) and "unit" in dashboard:
        raise DecodeError(f"{context} states a unit that the scale states")
    feed = dashboard.get("feed")
    if feed is None:
        return
    if "conversion" not in terms:
        raise DecodeError(f"{context}.feed publishes a field without a conversion")
    if (
        not isinstance(feed, dict)
        or set(feed) != FEED_KEYS
        or not isinstance(feed["key"], str)
        or not FEED_KEY.fullmatch(feed["key"])
        or not _text(feed["name"])
        or not _text(feed["format"])
        or not all(_number(feed[key]) for key in ("minimum", "maximum", "step"))
        or not feed["minimum"] < feed["maximum"]
        or not feed["step"] > 0
    ):
        raise DecodeError(f"{context}.feed has an invalid feed channel")


def _validate_presentation(fields, context):
    seen = {"label": set(), "key": set(), "name": set()}
    for field in fields:
        dashboard = field.get("dashboard")
        if dashboard is None:
            continue
        feed = dashboard.get("feed")
        values = {"label": dashboard["label"]}
        if feed is not None:
            values.update(key=feed["key"], name=feed["name"])
        for key, value in values.items():
            if value in seen[key]:
                raise DecodeError(f"{context} repeats the presentation {key} {value!r}")
            seen[key].add(value)


def _decode_value(payload, field):
    start = field["offset"]
    end = start + field["width"]
    if start < 0 or end > len(payload):
        raise DecodeError(f"field {field['name']} lies outside its frame")
    return int.from_bytes(payload[start:end], "big", signed=field["signed"])


class Decoder:
    """Strictly assemble Multi-ID CAN Telemetry v3 tick snapshots (`0x6F0..0x6F9`)."""

    def __init__(
        self,
        can_id=0x6F0,
        schema_path=DEFAULT_SCHEMA,
        *,
        watch_session: WatchSession | None = None,
    ):
        self.schema = load_schema(schema_path)
        if type(can_id) is not int or not 1 <= can_id <= can_telemetry_schema.MAX_BASE_CAN_ID:
            raise DecodeError(
                f"base CAN ID must be in 0x001..0x{can_telemetry_schema.MAX_BASE_CAN_ID:03X}"
            )
        self.can_id = can_id
        self.core_frame_count = len(self.schema["frames"])
        self.watch_offset = self.schema["_watch_offset"]
        self.watch_session = watch_session
        self.calibrations = calibrations(self.schema)
        self._fields_by_frame = self.schema["_fields_by_frame"]
        self._phase_frames = self.schema["_phase_frames"]
        self._health_frame = self.schema["_health_frame"]

        self._open_seq8: int | None = None
        self._open_phase: int | None = None
        self._open_expected: tuple[int, ...] = ()
        self._open_frames: dict[int, bytes] = {}
        self._open_watch: bytes | None = None
        self._seen_frame_zero = False

        self._last_seq8: int | None = None
        self._last_time: float | None = None
        self._unwrapped_tick: int | None = None
        self._run = 0
        self._schema_verified = False
        self.reported_identity: tuple[int, int] | None = None
        self._identity_run = 0

        self.incomplete_groups = 0
        self.malformed_frames = 0
        self.schema_mismatches = 0
        self.completed_groups = 0
        self.producer_restarts = 0
        self.unknown_watch_frames = 0

    @property
    def schema_verified(self):
        return self._schema_verified

    @property
    def expected_identity(self):
        """(protocol_version, schema_crc16) of the loaded v3 schema."""
        return (self.schema["protocol_version"], self.schema["_crc16"])

    @property
    def data_can_ids(self):
        """All 10 CAN IDs consumed by this decoder (`base + 0..9`)."""
        return tuple(self.can_id + offset for offset in range(self.watch_offset + 1))

    @property
    def pending_frame_count(self):
        return len(self._open_frames) + (1 if self._open_watch is not None else 0)

    def _discard(self):
        if self._open_frames or self._open_watch is not None:
            self.incomplete_groups += 1
        self._open_seq8 = None
        self._open_phase = None
        self._open_expected = ()
        self._open_frames = {}
        self._open_watch = None

    def feed(self, can_id, payload, timestamp=None):
        """Consume one CAN frame and return a complete ``Snapshot`` or ``None``."""
        offset = can_id - self.can_id
        if not 0 <= offset <= self.watch_offset:
            return None
        payload = bytes(payload)
        if len(payload) != 8:
            self.malformed_frames += 1
            self._discard()
            return None

        if offset == 0:
            self._seen_frame_zero = True
            self._discard()
            seq8 = payload[0]
            phase = seq8 & 7
            self._open_seq8 = seq8
            self._open_phase = phase
            self._open_expected = self._phase_frames[phase]
            self._open_frames = {0: payload}
            self._open_watch = None
            return None

        if not self._seen_frame_zero:
            return None

        if self._open_seq8 is None:
            self.malformed_frames += 1
            return None

        if offset == self.watch_offset:
            if self._open_watch is not None:
                self.malformed_frames += 1
                self._discard()
                return None
            self._open_watch = payload
            return None

        if offset not in self._open_expected or offset in self._open_frames:
            self.malformed_frames += 1
            self._discard()
            return None

        self._open_frames[offset] = payload
        terminator = self._open_expected[-1]
        if offset != terminator:
            return None

        if len(self._open_frames) != len(self._open_expected):
            self._discard()
            return None

        seq8 = self._open_seq8
        phase = self._open_phase
        frames = self._open_frames
        watch_payload = self._open_watch
        self._open_seq8 = None
        self._open_phase = None
        self._open_expected = ()
        self._open_frames = {}
        self._open_watch = None
        return self._decode_tick(seq8, phase, frames, watch_payload, timestamp)

    def _decode_tick(self, seq8, phase, frames, watch_payload, timestamp):
        run = self._run
        if self._last_seq8 is None:
            unwrapped = seq8
        else:
            step = tick_step(
                self._last_seq8, seq8, receive_gap(self._last_time, timestamp)
            )
            if step is TickStep.STALE:
                self.malformed_frames += 1
                return None
            if step is TickStep.RESTART:
                run = self._run + 1
                unwrapped = seq8
            else:
                unwrapped = self._unwrapped_tick + ((seq8 - self._last_seq8) & 0xFF)

        if run != self._run:
            self._schema_verified = False
        if run != self._identity_run:
            self.reported_identity = None
            self._identity_run = run

        values = {}
        for frame_idx, payload in frames.items():
            for field in self._fields_by_frame[frame_idx]:
                values[field["name"]] = _decode_value(payload, field)

        if self._health_frame in frames:
            self.reported_identity = (
                values["protocol_version"],
                values["schema_crc16"],
            )
            if self.reported_identity != self.expected_identity:
                self.schema_mismatches += 1
                self._schema_verified = False
                return None
            self._schema_verified = True

        watch_fields: dict[str, int] = {}
        watch_gen: int | None = None
        watch_sub: int | None = None
        if watch_payload is not None:
            if self.watch_session is not None:
                decoded = self.watch_session.decode_frame(watch_payload)
                if decoded is not None:
                    watch_gen, watch_sub, watch_fields = decoded
                else:
                    self.unknown_watch_frames += 1
            else:
                self.unknown_watch_frames += 1

        if run != self._run:
            self._run = run
            self.producer_restarts += 1
        self._last_seq8 = seq8
        self._last_time = timestamp
        self._unwrapped_tick = unwrapped
        self.completed_groups += 1
        return Snapshot(
            seq8=seq8,
            phase=phase,
            run=run,
            unwrapped_tick=unwrapped,
            fields=values,
            schema_verified=self._schema_verified,
            timestamp=timestamp,
            watch_fields=watch_fields,
            watch_generation=watch_gen,
            watch_sub_group=watch_sub,
        )


@dataclass(frozen=True)
class Calibration:
    """Affine conversion of one raw telemetry field to engineering units."""

    target: str
    factor: float = 1.0
    offset: float = 0.0

    def apply(self, raw):
        return raw * self.factor + self.offset


def engineering_key(name):
    return name.removesuffix("_raw")


def schema_fields(schema):
    """Return every core field of a v3 schema in frame/offset order."""
    return tuple(schema["fields"])


def profile_fields(schema):
    """Alias for ``schema_fields``."""
    return schema_fields(schema)


def calibrations(schema):
    """The affine calibration of every core field whose scale states a conversion."""
    return {
        field["name"]: Calibration(
            engineering_key(field["name"]),
            field["conversion"]["factor"],
            field["conversion"]["offset"],
        )
        for field in schema_fields(schema)
        if "conversion" in field
    }


def watch_calibrations(session: WatchSession):
    """Affine calibrations for active Dynamic Watch slots whose scale states a conversion."""
    result = {}
    for slot in session.slots:
        try:
            terms = can_telemetry_schema.scale_terms(slot.scale)
        except ValueError:
            continue
        if "conversion" in terms:
            result[slot.name] = Calibration(
                engineering_key(slot.name),
                terms["conversion"]["factor"],
                terms["conversion"]["offset"],
            )
    return result


def display_unit(field):
    unit = DISPLAY_UNITS.get(field.get("unit", ""), field.get("unit", ""))
    if field.get("candidate"):
        unit += "*"
    return unit or field.get("dashboard", {}).get("unit", "")


def engineering_values(snapshot, cals):
    if not snapshot.schema_verified:
        raise DecodeError("wire schema is not verified for this snapshot")
    raw = snapshot.fields
    return {
        calibration.target: calibration.apply(raw[name])
        for name, calibration in cals.items()
        if name in raw
    }


def parse_candump_line(line):
    match = CANDUMP_COMPACT.search(line)
    if match is None:
        return None
    timestamp = None
    stripped = line.lstrip()
    if stripped.startswith("("):
        close = stripped.find(")")
        if close > 1:
            try:
                timestamp = float(stripped[1:close])
            except ValueError:
                timestamp = None
    return int(match.group("can_id"), 16), bytes.fromhex(match.group("data")), timestamp


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", type=Path, help="candump log; default is stdin")
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    parser.add_argument("--can-id", type=lambda value: int(value, 0), default=0x6F0)
    args = parser.parse_args(argv)
    decoder = Decoder(args.can_id, args.schema)
    source = args.input.open("r", encoding="utf-8") if args.input else sys.stdin
    try:
        for line in source:
            parsed = parse_candump_line(line)
            if parsed is None:
                continue
            snapshot = decoder.feed(*parsed)
            if snapshot is None:
                continue
            row = {
                "seq8": snapshot.seq8,
                "phase": snapshot.phase,
                "run": snapshot.run,
                "unwrapped_tick": snapshot.unwrapped_tick,
                "timestamp": snapshot.timestamp,
                "schema_verified": snapshot.schema_verified,
                **snapshot.fields,
            }
            if snapshot.watch_fields:
                row["watch"] = snapshot.watch_fields
            if snapshot.schema_verified:
                row["engineering"] = engineering_values(snapshot, decoder.calibrations)
            print(json.dumps(row, sort_keys=True, separators=(",", ":")))
    finally:
        if args.input:
            source.close()
    print(
        "CAN_TELEMETRY_DECODE"
        f" completed={decoder.completed_groups}"
        f" incomplete={decoder.incomplete_groups}"
        f" malformed={decoder.malformed_frames}"
        f" schema_mismatches={decoder.schema_mismatches}"
        f" producer_restarts={decoder.producer_restarts}"
        f" unknown_watch_frames={decoder.unknown_watch_frames}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
