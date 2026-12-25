"""Decode CAN Telemetry v3 Multi-ID staggered frames and Dynamic Watch."""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.protocols import can_telemetry_schema  # noqa: E402
from tools.protocols.can_telemetry_wire import (  # noqa: E402
    _CATALOG_CACHE,
    _SCHEMA_CACHE,
    DASHBOARD_KEYS,
    DEFAULT_SCHEMA,
    DEFAULT_WATCH_CATALOG,
    DISPLAY_UNITS,
    PRODUCER_RUN_TICK_MAX,
    QUEUE_TOLERANCE_SECONDS,
    RESTART_GAP_SECONDS,
    STREAM_FLOOR_SECONDS,
    STREAM_GAP_SECONDS,
    TICK_SECONDS,
    DecodeError,
    Snapshot,
    TickStep,
    WatchSession,
    _decode_value,
    _number,
    _text,
    _validate_dashboard,
    _validate_presentation,
    _validate_schema_field,
    load_schema,
    load_watch_catalog,
    load_watch_sidecar,
    parse_schema,
    receive_gap,
    save_watch_sidecar,
    stream_pauses,
    tick_step,
    watch_sidecar_path,
)

__all__ = [
    "CANDUMP_COMPACT",
    "DASHBOARD_KEYS",
    "DEFAULT_SCHEMA",
    "DEFAULT_WATCH_CATALOG",
    "DISPLAY_UNITS",
    "PRODUCER_RUN_TICK_MAX",
    "QUEUE_TOLERANCE_SECONDS",
    "RESTART_GAP_SECONDS",
    "ROOT",
    "STREAM_FLOOR_SECONDS",
    "STREAM_GAP_SECONDS",
    "TICK_SECONDS",
    "_CATALOG_CACHE",
    "_SCHEMA_CACHE",
    "Calibration",
    "DecodeError",
    "Decoder",
    "Snapshot",
    "TickStep",
    "WatchSession",
    "_decode_value",
    "_number",
    "_text",
    "_validate_dashboard",
    "_validate_presentation",
    "_validate_schema_field",
    "calibrations",
    "display_unit",
    "engineering_key",
    "engineering_values",
    "load_schema",
    "load_watch_catalog",
    "load_watch_sidecar",
    "main",
    "parse_candump_line",
    "parse_schema",
    "profile_fields",
    "receive_gap",
    "save_watch_sidecar",
    "schema_fields",
    "stream_pauses",
    "tick_step",
    "watch_calibrations",
    "watch_sidecar_path",
]

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

CANDUMP_COMPACT = re.compile(
    r"(?:^|\s)(?P<can_id>[0-9A-Fa-f]{3})#(?P<data>[0-9A-Fa-f]{16})(?:\s|$)"
)


class Decoder:
    """Strictly assemble Multi-ID CAN Telemetry v3 tick snapshots (`0x6F0..0x6F9`)."""

    def __init__(
        self,
        can_id: int = can_telemetry_schema.MAX_BASE_CAN_ID,
        schema_path: Path | str = DEFAULT_SCHEMA,
        *,
        watch_session: WatchSession | None = None,
    ) -> None:
        self.schema = load_schema(schema_path)
        if type(can_id) is not int or not 1 <= can_id <= can_telemetry_schema.MAX_BASE_CAN_ID:
            raise DecodeError(
                f"base CAN ID must be in 0x001..0x{can_telemetry_schema.MAX_BASE_CAN_ID:03X}"
            )
        self.can_id = can_id
        self.core_frame_count = len(self.schema["frames"])
        self.watch_offset: int = self.schema["_watch_offset"]
        self.watch_session = watch_session
        self.calibrations = calibrations(self.schema)
        self._fields_by_frame: dict[int, tuple[dict[str, Any], ...]] = self.schema[
            "_fields_by_frame"
        ]
        self._phase_frames: dict[int, tuple[int, ...]] = self.schema["_phase_frames"]
        self._health_frame: int = self.schema["_health_frame"]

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
    def schema_verified(self) -> bool:
        return self._schema_verified

    @property
    def expected_identity(self) -> tuple[int, int]:
        """(protocol_version, schema_crc16) of the loaded v3 schema."""
        return (int(self.schema["protocol_version"]), int(self.schema["_crc16"]))

    @property
    def data_can_ids(self) -> tuple[int, ...]:
        """All 10 CAN IDs consumed by this decoder (`base + 0..9`)."""
        return tuple(self.can_id + offset for offset in range(self.watch_offset + 1))

    @property
    def pending_frame_count(self) -> int:
        return len(self._open_frames) + (1 if self._open_watch is not None else 0)

    def _discard(self) -> None:
        if self._open_frames or self._open_watch is not None:
            self.incomplete_groups += 1
        self._open_seq8 = None
        self._open_phase = None
        self._open_expected = ()
        self._open_frames = {}
        self._open_watch = None

    def _open_tick(self, payload: bytes) -> None:
        self._seen_frame_zero = True
        self._discard()
        seq8 = payload[0]
        phase = seq8 & 7
        self._open_seq8 = seq8
        self._open_phase = phase
        self._open_expected = self._phase_frames[phase]
        self._open_frames = {0: payload}
        self._open_watch = None

    def _consume_subframe(
        self,
        offset: int,
        payload: bytes,
        timestamp: float | None,
    ) -> Snapshot | None:
        if offset == self.watch_offset:
            if self._open_watch is not None:
                self.malformed_frames += 1
                self._discard()
            else:
                self._open_watch = payload
            return None

        if offset not in self._open_expected or offset in self._open_frames:
            self.malformed_frames += 1
            self._discard()
            return None

        self._open_frames[offset] = payload
        if offset != self._open_expected[-1]:
            return None

        if len(self._open_frames) != len(self._open_expected):
            self._discard()
            return None

        seq8 = self._open_seq8
        phase = self._open_phase
        if seq8 is None or phase is None:
            self._discard()
            return None
        frames = self._open_frames
        watch_payload = self._open_watch
        self._open_seq8 = None
        self._open_phase = None
        self._open_expected = ()
        self._open_frames = {}
        self._open_watch = None
        return self._decode_tick(seq8, phase, frames, watch_payload, timestamp)

    def feed(
        self,
        can_id: int,
        payload: bytes | bytearray | memoryview,
        timestamp: float | None = None,
    ) -> Snapshot | None:
        """Consume one CAN frame and return a complete ``Snapshot`` or ``None``."""
        offset = can_id - self.can_id
        if not 0 <= offset <= self.watch_offset:
            return None
        raw = bytes(payload)
        if len(raw) != 8:
            self.malformed_frames += 1
            self._discard()
            return None
        if offset == 0:
            self._open_tick(raw)
            return None
        if not self._seen_frame_zero:
            return None
        if self._open_seq8 is None:
            self.malformed_frames += 1
            return None
        return self._consume_subframe(offset, raw, timestamp)

    def _resolve_tick_run(self, seq8: int, timestamp: float | None) -> tuple[int, int] | None:
        if self._last_seq8 is None or self._unwrapped_tick is None:
            return self._run, seq8
        step = tick_step(self._last_seq8, seq8, receive_gap(self._last_time, timestamp))
        if step is TickStep.STALE:
            self.malformed_frames += 1
            return None
        if step is TickStep.RESTART:
            return self._run + 1, seq8
        return self._run, self._unwrapped_tick + ((seq8 - self._last_seq8) & 0xFF)

    def _decode_watch_payload(
        self,
        watch_payload: bytes | None,
    ) -> tuple[int | None, int | None, dict[str, int]]:
        if watch_payload is None:
            return None, None, {}
        if self.watch_session is not None:
            decoded = self.watch_session.decode_frame(watch_payload)
            if decoded is not None:
                return decoded
        self.unknown_watch_frames += 1
        return None, None, {}

    def _decode_tick(
        self,
        seq8: int,
        phase: int,
        frames: dict[int, bytes],
        watch_payload: bytes | None,
        timestamp: float | None,
    ) -> Snapshot | None:
        resolved = self._resolve_tick_run(seq8, timestamp)
        if resolved is None:
            return None
        run, unwrapped = resolved

        if run != self._run:
            self._schema_verified = False
        if run != self._identity_run:
            self.reported_identity = None
            self._identity_run = run

        values = {
            field["name"]: _decode_value(payload, field)
            for frame_idx, payload in frames.items()
            for field in self._fields_by_frame[frame_idx]
        }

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

        watch_gen, watch_sub, watch_fields = self._decode_watch_payload(watch_payload)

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

    def apply(self, raw: float) -> float:
        return raw * self.factor + self.offset


def engineering_key(name: str) -> str:
    return name.removesuffix("_raw")


def schema_fields(schema: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    """Return every core field of a v3 schema in frame/offset order."""
    return tuple(schema["fields"])


def profile_fields(schema: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    """Alias for ``schema_fields``."""
    return schema_fields(schema)


def calibrations(schema: Mapping[str, Any]) -> dict[str, Calibration]:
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


def watch_calibrations(session: WatchSession) -> dict[str, Calibration]:
    """Affine calibrations for active Dynamic Watch slots whose scale states a conversion."""
    result: dict[str, Calibration] = {}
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


def display_unit(field: Mapping[str, Any]) -> str:
    raw_unit = str(field.get("unit", ""))
    unit = DISPLAY_UNITS.get(raw_unit, raw_unit)
    if field.get("candidate"):
        unit += "*"
    if unit:
        return unit
    dashboard = field.get("dashboard")
    if isinstance(dashboard, dict):
        return str(dashboard.get("unit", ""))
    return ""


def engineering_values(
    snapshot: Snapshot,
    cals: Mapping[str, Calibration],
) -> dict[str, float]:
    if not snapshot.schema_verified:
        raise DecodeError("wire schema is not verified for this snapshot")
    raw = snapshot.fields
    return {
        calibration.target: calibration.apply(raw[name])
        for name, calibration in cals.items()
        if name in raw
    }


def parse_candump_line(line: str) -> tuple[int, bytes, float | None] | None:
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


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", type=Path, help="candump log; default is stdin")
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    parser.add_argument(
        "--can-id", type=lambda value: int(value, 0), default=can_telemetry_schema.MAX_BASE_CAN_ID
    )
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
