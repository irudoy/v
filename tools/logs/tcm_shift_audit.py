"""Audit the JK08A transmission interface frames in road TRC captures.

The TCM sends frames 0x174, 0x176, and 0x177 back to back every 10 ms. The
audit replays a PEAK TRC through the dashboard model into verified
snapshots, groups the three TCM frames, and pairs snapshot j with the 0x180 and
0x160 frames that follow the first page of snapshot j + 1, which carry the
values of the same scheduler pass. Per capture it reports:

- the 0x174 byte 4 rolling counter in bits 0..3, bit 4, and the status field
  in bits 5..7 with its value-3 episodes;
- the packed torque-domain words A and B of 0x174 bytes 0..2 and the
  restarts and ramps of word B after the episodes;
- the shift events of the 0x174 byte 3 gear pair with the 0x177 byte 5 shift
  code, the 0x177 byte 4 bursts, and the divergence of the 0x180 actual-torque
  word from the 0x160 parallel word;
- the identity of the 0x180 request word with the packed bounded request
  0xFFFF19C6, the passes in which the packed 0xFFFF19C6 lies above that word,
  and the passes in which 0xFFFF19C6 equals the unpacked word B;
- the agreement of the current gear with the 0x176 speed ratio, of the
  0x177 gear phase with the current gear, and of the 0x421 manual position with
  the target gear;
- the shared throttle target in closed-pedal downshifts;
- the pedal class of each downshift: closed, pressed, or full pedal in D and
  DS, and manual in M1..M5, with the 0x180 pedal word that the TCM receives;
- the effective transmission reduction state 0xFFFF1866 against the 0x177
  byte 4 of the TCM groups before each snapshot, and the runs in which it
  holds another value;
- the runs of the Q8 transition state 0xFFFF23C2 with the burst or reduction
  run that precedes them in time, their peak, and final-timing dip, and how
  far the dynamic page covers each burst window.

A shift event starts where the 0x174 target nibble changes to a gear that
differs from the current nibble, ends where the current nibble reaches it or
the target changes again, and its window closes on the first frame at or after
the target change whose 0x177 byte 5 holds idle code 0x78. The packed torque
domain is the one of the ECU packer FUN 00079E70:
word = clamp(trunc0(raw / 5) + 800, 0, 4094), so a word unpacks to
5 * (word - 800).

Before the captures are read, `interface_code` checks the exact instruction
bytes of the path from the TCM frames to the shared request 0xFFFF19C6 in the
ROM and derives its addresses, tables, and options from the literals of those
instructions; the `code_` keys report them. The floor passes of the status
episodes use the floor table read from the same ROM. `scalar_source` is the
address from which FUN_00077892 reads the throttle-limit scalar that caps its
gear-indexed target: 0x942C in the stock ROM and the selected-map copy in a
map-switching image, so it stays outside the stock comparison.

Both state fields are optional: a snapshot without them, such as one whose
dynamic page carries another configuration than the default, leaves them
unobserved, and an unobserved snapshot ends a run.

The output is one `key = value` line per figure in TOML syntax. `--events`
also writes one CSV row per shift event.
"""

from __future__ import annotations

import argparse
import csv
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.logs import (  # noqa: E402
    can_telemetry,
    mlg_relation_audit,
    peak_trc_audit,
)
from tools.logs.tcm_shift_analyze import audit_capture  # noqa: E402
from tools.logs.tcm_shift_capture import (  # noqa: E402
    ACTUAL_ID,
    BINDING_FRAMES,
    BINDING_WINDOW_S,
    BURST_MARGIN_S,
    BURST_REFERENCE_S,
    BURST_ZERO_GAP,
    CLOSED_PEDAL_APP1,
    DIVERGENCE_TAIL_S,
    DRIVE_SELECTORS,
    EPISODE_GAP_S,
    EPISODE_MARGIN_S,
    GEAR_ID,
    IDLE_SHIFT_CODE,
    LIMITED_ID,
    MANUAL_SELECTORS,
    PACK_DIVISOR,
    PACK_MAX,
    PACK_ZERO,
    PHASE_ID,
    RAMP_SETTLE_FRAMES,
    RATIO_MIN_OUTPUT,
    RATIO_MIN_TURBINE,
    RATIO_TOLERANCE,
    REDUCTION_FIELD,
    SELECTOR_ID,
    SNAPSHOT_FIELDS,
    SPEED_ID,
    STATUS_EPISODE_VALUE,
    TCM_GROUP_MS,
    TELEMETRY_ID,
    TRANSITION_FIELD,
    TRANSITION_GAP_S,
    Capture,
    Episode,
    Pass,
    ShiftEvent,
    Snapshot,
    TcmFrame,
    _before,
    _between,
    _frame_at,
    _optional,
    _rounded,
    _run_count,
    _snapshot_at,
    join_passes,
    mechanical_gear,
    pack,
    pedal_class,
    read_trc,
    reduction_bursts,
    reduction_relation,
    selector_name,
    sha256_file,
    shift_events,
    snapshot_runs,
    status_episodes,
    unpack,
)
from tools.logs.tcm_shift_code import (  # noqa: E402
    CODE_WINDOWS,
    HOLD_BLOCK_BYTES,
    IDLE_CODE_INDEX,
    LATCH_BYTES,
    SCALAR_LOAD,
    SCHEDULER_PASS_S,
    STATUS_LATCH_BYTES,
    STOCK_ROM,
    Hex,
    _pc_literal,
    _pc_word,
    _same,
    _u16,
    interface_code,
    shift_code_index,
)
from tools.logs.telemetry_model import (  # noqa: E402
    RPM_PER_COUNT,
    DashboardModel,
    FrameRecord,
)
from tools.logs.torque_scale_audit import FULL_PEDAL_APP1, RE5R05A_RATIOS  # noqa: E402

__all__ = [
    "ACTUAL_ID",
    "BINDING_FRAMES",
    "BINDING_WINDOW_S",
    "BURST_MARGIN_S",
    "BURST_REFERENCE_S",
    "BURST_UPSHIFT_KEYS",
    "BURST_ZERO_GAP",
    "CLOSED_PEDAL_APP1",
    "CODE_WINDOWS",
    "DIVERGENCE_TAIL_S",
    "DRIVE_SELECTORS",
    "EPISODE_GAP_S",
    "EPISODE_KEYS",
    "EPISODE_MARGIN_S",
    "EVENT_COLUMNS",
    "FULL_PEDAL_APP1",
    "GEAR_ID",
    "HOLD_BLOCK_BYTES",
    "IDLE_CODE_INDEX",
    "IDLE_SHIFT_CODE",
    "LATCH_BYTES",
    "LIMITED_ID",
    "MANUAL_SELECTORS",
    "PACK_DIVISOR",
    "PACK_MAX",
    "PACK_ZERO",
    "PER_CAPTURE_KEYS",
    "PHASE_ID",
    "RAMP_SETTLE_FRAMES",
    "RATIO_MIN_OUTPUT",
    "RATIO_MIN_TURBINE",
    "RATIO_TOLERANCE",
    "RE5R05A_RATIOS",
    "REDUCTION_FIELD",
    "REDUCTION_RUN_KEYS",
    "ROOT",
    "RPM_PER_COUNT",
    "SCALAR_LOAD",
    "SCHEDULER_PASS_S",
    "SELECTOR_ID",
    "SNAPSHOT_FIELDS",
    "SPEED_ID",
    "STATE_KEYS",
    "STATUS_EPISODE_VALUE",
    "STATUS_LATCH_BYTES",
    "STOCK_ROM",
    "TCM_GROUP_MS",
    "TELEMETRY_ID",
    "TRANSITION_FIELD",
    "TRANSITION_GAP_S",
    "TRANSITION_RUN_KEYS",
    "Capture",
    "DashboardModel",
    "Episode",
    "FrameRecord",
    "Hex",
    "Pass",
    "ShiftEvent",
    "Snapshot",
    "TcmFrame",
    "_before",
    "_between",
    "_frame_at",
    "_optional",
    "_pc_literal",
    "_pc_word",
    "_rounded",
    "_run_count",
    "_same",
    "_snapshot_at",
    "_u16",
    "audit",
    "audit_capture",
    "can_telemetry",
    "combine",
    "interface_code",
    "join_passes",
    "main",
    "mechanical_gear",
    "mlg_relation_audit",
    "pack",
    "peak_trc_audit",
    "pedal_class",
    "read_trc",
    "reduction_bursts",
    "reduction_relation",
    "result_lines",
    "selector_name",
    "sha256_file",
    "shift_code_index",
    "shift_events",
    "snapshot_runs",
    "status_episodes",
    "unpack",
    "write_events",
]

PER_CAPTURE_KEYS = (
    "snapshot_count",
    "pass_count",
    "tcm_group_count",
    "counter_pair_count",
    "counter_step_count",
    "status_bit4_count",
    "status_value_3_frames",
    "word_b_other_frames",
    "word_b_other_outside_episodes",
    "event_count",
    "upshift_count",
    "downshift_count",
    "incomplete_event_count",
    "event_shift_code_constant_count",
    "shift_code_changes_outside_events",
    "burst_count",
    "burst_frames",
    "bursts_outside_events",
    "burst_upshift_count",
    "burst_downshift_count",
    "burst_upshift_divergence_count",
    "burst_downshift_divergence_passes",
    "upshift_without_burst_count",
    "upshift_without_burst_divergence_passes",
    "divergence_passes",
    "divergence_below_parallel_passes",
    "divergence_in_burst_passes",
    "divergence_in_status_passes",
    "divergence_other_passes",
    "fuel_inhibit_passes",
    "request_identity_passes",
    "request_mismatch_passes",
    "request_mismatch_above_passes",
    "request_mismatch_runs",
    "request_mismatch_outside_episodes",
    "request_mismatch_without_status",
    "request_mismatch_status_lag_max_s",
    "limited_equals_request_passes",
    "binding_passes",
    "binding_equal_passes",
    "binding_unequal_s",
    "phase_frames",
    "phase_equal_frames",
    "ratio_frames",
    "ratio_matched_frames",
    "ratio_other_gear_frames",
    "manual_frames",
    "manual_equal_frames",
    "closed_pedal_downshift_count",
    "closed_pedal_target_rise_max",
    "closed_pedal_target_max",
)
EPISODE_KEYS = (
    "shift",
    "selector",
    "rpm",
    "start_s",
    "value_frames",
    "gap_frames",
    "start_delay_s",
    "seconds",
    "end_lead_s",
    "word_b_during",
    "word_b_restart",
    "word_b_steps",
    "ramp_s",
    "request_mismatch_passes",
    "shift_code",
    "floor_passes",
    "floor_tick_span",
    "floor_start_s",
    "floor_request_range",
)
BURST_UPSHIFT_KEYS = (
    "shift",
    "onset_lag_s",
    "app1_before",
    "app1_min",
    "timing_base",
    "timing_min",
    "word_gap_min",
)
# Per-capture figures of the optional state fields. The recorded figures of
# captures without these fields keep PER_CAPTURE_KEYS only.
STATE_KEYS = (
    "reduction_observed_snapshots",
    "reduction_unbound_snapshots",
    "reduction_direct_zero_snapshots",
    "reduction_direct_nonzero_snapshots",
    "reduction_cleared_snapshots",
    "reduction_other_snapshots",
    "reduction_other_run_count",
    "reduction_low_byte_snapshots",
    "reduction_lag_counts",
    "burst_reduction_followed_count",
    "transition_observed_snapshots",
    "transition_unobserved_snapshots",
    "transition_run_count",
    "transition_after_burst_runs",
    "transition_after_reduction_runs",
    "transition_unpreceded_runs",
    "transition_peak_high_max",
    "burst_transition_full_count",
    "burst_transition_partial_count",
    "burst_transition_none_count",
)
REDUCTION_RUN_KEYS = (
    "start_s",
    "passes",
    "peak",
    "low_byte",
    "non_increasing",
    "burst",
    "event",
    "selector",
    "gear",
)
TRANSITION_RUN_KEYS = (
    "start_s",
    "passes",
    "peak_high",
    "end",
    "preceding",
    "onset_lag_s",
    "preceding_gap_s",
    "timing_base",
    "timing_min",
)
EVENT_COLUMNS = (
    "capture",
    "start_s",
    "shift",
    "completed",
    "selector",
    "class",
    "rpm",
    "app1_start",
    "app1_max",
    "pedal_word_start",
    "pedal_word_max",
    "shift_code",
    "burst_frames",
    "episode",
    "request_word_min",
    "actual_word_min",
    "divergence_passes",
    "fuel_inhibit_passes",
    "reduction_peak",
    "reduction_observed",
    "transition_peak_high",
    "transition_observed",
    "snapshots",
    "timing_base",
    "timing_min",
    "window_s",
)


def _column(value: object) -> object:
    return _rounded(value) if isinstance(value, float) else value


def combine(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Figures of several captures in the order given."""
    episodes = [(index, row) for index, result in enumerate(results) for row in result["episodes"]]
    upshifts = [
        (index, row) for index, result in enumerate(results) for row in result["burst_upshifts"]
    ]
    downshifts = [row for result in results for row in result["downshifts"]]
    status_downshifts = [row for row in downshifts if row["episode"]]
    status_types = {row["shift"] for row in status_downshifts}
    same_type = [row for row in downshifts if row["shift"] in status_types and not row["episode"]]
    other_type = [row for row in downshifts if row["shift"] not in status_types]
    drive = [row for row in downshifts if row["selector"] in DRIVE_SELECTORS]
    codes: dict[str, set[int]] = {}
    for result in results:
        for shift, values in result["shift_codes"].items():
            codes.setdefault(shift, set()).update(values)
    ordered = sorted(codes, key=lambda shift: (min(codes[shift]), shift))
    medians = []
    for gear in RE5R05A_RATIOS:
        values = [ratio for result in results for ratio in result["ratios"][gear]]
        medians.append(_rounded(statistics.median(values), 4) if values else 0.0)
    combined = {
        "captures": [result["capture"].path.name for result in results],
        "capture_sha256": [result["capture"].sha256 for result in results],
    }
    combined.update({key: [result[key] for result in results] for key in PER_CAPTURE_KEYS})
    combined.update({key: [result[key] for result in results] for key in STATE_KEYS})
    combined.update(
        {
            "status_values": sorted({v for result in results for v in result["status_values"]}),
            "word_a_values": sorted({v for result in results for v in result["word_a_values"]}),
            "word_b_default": sorted({result["word_b_default"] for result in results}),
            "phase_gears": sorted({g for result in results for g in result["phase_gears"]}),
            "manual_positions": sorted(
                {p for result in results for p in result["manual_positions"]}
            ),
            "episode_capture_index": [index for index, _ in episodes],
        }
    )
    combined.update(
        {f"episode_{key}": [_column(row[key]) for _, row in episodes] for key in EPISODE_KEYS}
    )
    combined["burst_upshift_capture_index"] = [index for index, _ in upshifts]
    combined.update(
        {
            f"burst_upshift_{key}": [_column(row[key]) for _, row in upshifts]
            for key in BURST_UPSHIFT_KEYS
        }
    )
    combined.update(
        {
            "status_downshift_count": len(status_downshifts),
            "status_downshift_rpm_range": [
                min((row["rpm"] for row in status_downshifts), default=0.0),
                max((row["rpm"] for row in status_downshifts), default=0.0),
            ],
            "same_type_downshift_count": len(same_type),
            "same_type_downshift_rpm_range": [
                min((row["rpm"] for row in same_type), default=0.0),
                max((row["rpm"] for row in same_type), default=0.0),
            ],
            "other_type_downshift_count": len(other_type),
            "drive_downshift_count": len(drive),
            "drive_downshift_app1_max": max((row["app1"] for row in drive), default=0),
            "drive_downshift_closed_count": sum(1 for row in drive if row["class"] == "closed"),
            "drive_downshift_pressed_count": sum(1 for row in drive if row["class"] == "pressed"),
            "drive_downshift_full_count": sum(1 for row in drive if row["class"] == "full"),
            "manual_downshift_count": sum(1 for row in downshifts if row["class"] == "manual"),
            "shift_code_shifts": ordered,
            "shift_code_values": [
                sorted(value >> 3 for value in codes[shift]) for shift in ordered
            ],
            "ratio_medians": medians,
        }
    )
    for name, keys in (
        ("reduction_run", REDUCTION_RUN_KEYS),
        ("transition_run", TRANSITION_RUN_KEYS),
    ):
        rows = [(index, row) for index, result in enumerate(results) for row in result[f"{name}s"]]
        combined[f"{name}_capture_index"] = [index for index, _ in rows]
        combined.update({f"{name}_{key}": [_column(row[key]) for _, row in rows] for key in keys})
    return combined


def write_events(results: list[dict[str, Any]], path: Path) -> None:
    """One CSV row per shift event of every capture; an existing file is refused."""
    with Path(path).open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(EVENT_COLUMNS)
        for result in results:
            for row in result["events"]:
                values = {"capture": result["capture"].path.name, **row}
                writer.writerow(
                    "" if values[key] is None else _column(values[key]) for key in EVENT_COLUMNS
                )


def result_lines(result: dict[str, Any]) -> list[str]:
    return [f"{key} = {mlg_relation_audit.format_value(value)}" for key, value in result.items()]


def audit(
    captures: list[Path], rom: Path = STOCK_ROM, events: Path | None = None
) -> dict[str, Any]:
    """ROM identity, the path facts of that ROM, and the combined capture
    figures; `events` names the CSV of the shift events."""
    data = Path(rom).read_bytes()
    code = interface_code(data)
    result = {
        "rom_sha256": sha256_file(rom),
        "code_matches_stock": code == interface_code(STOCK_ROM.read_bytes()),
        "scalar_source": Hex(_pc_literal(data, SCALAR_LOAD)),
    }
    result.update(code)
    results = [audit_capture(path, code) for path in captures]
    if events is not None:
        write_events(results, events)
    result.update(combine(results))
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", nargs="+", type=Path)
    parser.add_argument(
        "--rom",
        type=Path,
        default=STOCK_ROM,
        help="ROM image that ran during the captures (default: the stock JK08A ROM)",
    )
    parser.add_argument(
        "--events",
        type=Path,
        help="write one CSV row per shift event to this new file",
    )
    args = parser.parse_args(argv)
    for line in result_lines(audit(args.captures, args.rom, args.events)):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
