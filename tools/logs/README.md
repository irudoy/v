# Logging tools

## PEAK TRC bus audit

`peak_trc_audit.py` parses strict PCAN-View TRC 1.1 classical-CAN captures. It
validates every message number, timestamp, ID, DLC, and data length; inventories
IDs and DLCs; reports period percentiles and payload diversity; counts RTR,
warning, and error records; checks a candidate telemetry ID; and estimates
average and rolling-window bus load. The parser follows the official
[PEAK trace format specification](https://www.peak-system.com/produktcd/Develop/PC%20interfaces/Windows/PCAN-Basic%20API/PCAN-Parameter_Documentation.pdf#page=130).

The reader streams one row at a time: `iter_records` checks numbering and
timestamp order as rows arrive, so conversion and replay memory does not grow
with the capture. Record rows are strict ASCII. Comment rows are decoded as
CP1251, the Windows code page that PCAN-View writes on a Cyrillic system, and
an undecodable comment byte never rejects the capture.

A last row that ends without a line terminator and does not parse is a cut
tail, which an operating-system crash, a power loss, a full disk, or a copy of
a capture still being written leaves behind. The reader stops before it,
emits an `IncompleteTailWarning` that names its line and size, and records it
as `incomplete_tail` of the record stream and of `load_trace`. A row that
does not parse anywhere else, including a last row with its terminator,
rejects the capture. The Rolling Launch audit prints the excluded row under
its capture line.

TRC 1.1 does not record the configured nominal bitrate. Load calculation is
therefore disabled unless the bitrate is supplied explicitly:

```bash
python3 tools/logs/peak_trc_audit.py \
  --bitrate 500000 \
  --candidate-id 0x6F0 \
  --all-ids \
  tmp/can-dump/*.trc
```

The lower load bound counts every successful classical-CAN frame without bit
stuffing. Warning and error records are reported but are not converted into a
bit count because their four status bytes are not CAN payload. An audit with
such records therefore understates total physical occupancy.
The upper bound applies the conservative maximum stuffing count. Both include
intermission. The 100 ms and 1,000 ms peaks use rolling windows rather than
fixed timestamp buckets. A clean trace proves only absence during the recorded
states; it does not establish that an ID is unused in unrecorded vehicle or
diagnostic states. PCAN-View records error frames only when that optional trace
content is enabled, as described by the official
[PCAN-View trace documentation](https://www.peak-system.com/products/software/analysis-software/pcan-view/?no_cache=1&sword_list%5B0%5D=flexible&sword_list%5B1%5D=data&sword_list%5B2%5D=rate).

## Paired telemetry acceptance

`telemetry_acceptance.py` reports transport, map-selection, and Dynamic Watch
acceptance from the TRC and MLG of one CAN Telemetry v3 dashboard recording.
It verifies the Multi-ID stream (`0x6F0..0x6F8`, optional Dynamic Watch
`0x6F9` with companion `.watch.json` sidecar) against `--schema`
(`patches/can_telemetry/can-telemetry-schema.json`). It reports staggered frame schedule
completeness, `seq8` continuity, producer restarts, reconstructed stream
pauses, overrun and abort counters, CAN Warning/Error records, stock RX period
distributions, and bus-load bounds.

```bash
uv run python tools/logs/telemetry_acceptance.py drive.trc drive.mlg \
  --bitrate 500000
```

The map table joins completed SET/CANCEL gestures from `0x239`, feedback
observations on `0x551` (both `MSCF v2` MIL lamp pulses in byte 3 bit 5 and
legacy ASCD display state-4 pulses in byte 5), and fresh verified
`active_map_index` fields. The dashboard's inferred map does not establish
the ECU index. Rows distinguish a confirmed selection, an unchanged index
without feedback, missing feedback, mismatched indices or pulses, and
insufficient coverage. Sampling gaps that can hide a default feedback phase,
uncountable shared display states, a cut feedback sequence or a controller
restart leave correlation incomplete. Physical lamp behavior remains an
operator observation.

`--expect-map NUMBER` declares each planned selector case. Without any
complete request the map section remains incomplete; `covered_maps` names
only the cases confirmed by both observations. Unmatched index transitions
are reported separately.

The Dynamic Watch section tracks active `0x6F9` watch generations and
sub-groups when a companion `.watch.json` sidecar (or `--watch-manifest`) is
present, pairing decoded watch slots between TRC and MLG recordings.

The transport result is available separately as `transport_status`. The
overall status also requires the declared map cases and configuration
coverage; it does not imply coverage of undeclared cases.

`--json` emits the same observations as structured data. The pairing check
uses the shared recording clock of the dashboard: TRC offset milliseconds
divided by 1000 equals the MLG Elapsed channel at the final page of a group.
It compares the recorded raw channels and attributes, accounts for the
recorder's held-value bridge rows, and checks Date against the dashboard's
`Unix start seconds` anchor. `--timezone` (default `Asia/Vladivostok`) applies
to the PCAN-View `$STARTTIME` fallback. It does not fit a clock offset to
make unrelated recordings match. The unfinished group at the capture tail
and initial synchronization frames are reported separately from interior
group failures. An excluded cut TRC row leaves the recording incomplete.
PCAN-View TRC and the MLG recorder use independent clocks. Pairing of a
PCAN-View capture is `NOT_ASSESSED` even when its timestamps and payloads
match. `--trc-source pcan-view` declares that source when its header omits
the generator; automatic classification also leaves an unknown source
without a Unix anchor unassessed. The unshifted comparison remains in the
report as diagnostic data, and does not establish a shared recording clock.

Zero Warning/Error counts leave the CAN section `NOT_ASSESSED` unless
`--can-capture-evidence` records the operator's evidence that error/status
notification capture is enabled and supported. Merely requesting capture
does not establish delivery: the pinned
[python-can 4.6.1 PCAN backend](https://python-can.readthedocs.io/en/v4.6.1/_modules/can/interfaces/pcan/pcan.html)
ignores failure of `PCAN_ALLOW_ERROR_FRAMES` on Darwin. The dashboard TRC
writer preserves delivered error frames as Error rows and emits no Warng
rows. Delivery by the installed MacCAN library requires separate evidence.
Observed notifications fail the section regardless of the declaration.

Restart examples name the elapsed time and the old and new ticks. When a paired
MLG/TRC excerpt is trimmed to one engine run by shifting both files by the same
origin and moving the TRC Unix anchor with it, apply the report to the resulting
pair to assess that interval without treating another ignition cycle as an
interior failure.
At an excerpt's synchronization prefix, the report identifies the MLG row
whose raw group opens before the cut and reacquires held rotating and stock
context before comparing those channels. Known values and dates remain
checked during this bootstrap; a prefix without a fully comparable snapshot
does not pass pairing.

Without a cadence reference the command reports periods with
`cadence=NOT_ASSESSED`. Supply a distinct `--baseline reference.trc` and an
explicit `--cadence-tolerance-ms` to assess the absolute median drift and
the increase of p99 and maximum periods of every observed periodic stock RX ID;
non-periodic diagnostic CAN IDs (`0x700..0x7FF`) are excluded from cadence
judging and listed under `excluded_diagnostic_ids`.
The caller selects a reference recorded in comparable vehicle states and
the acceptable comparison limit. A baseline ID with fewer than two frames
in the recording fails cadence assessment. Unreferenced IDs remain unassessed.

Exit status 0 means all reported sections pass, 1 reports an observed
failure, and 2 reports invalid input or incomplete coverage, including a
missing bitrate, cadence reference or CAN capture evidence, or an unobserved
declared case.
A counter whose first value is
nonzero, or that has fewer than two health observations, remains incomplete
unless an observed increment establishes a failure. File parsing cannot
establish the physical ECU, the flashed image, enabled driver error capture
or an operator-confirmed clean stop; record those observations with the
hardware result.

## Custom CAN telemetry decoder

`can_telemetry.py` strictly reconstructs custom telemetry groups from a selected
wire-schema JSON. The decoder is ROM-agnostic: it does not import a firmware
manifest, inspect producer identity, or depend on RAM addresses. It accepts the
compact `ID#DATA` candump form, filters one configured standard ID, requires
page 0 followed by strictly increasing page IDs, verifies the four-bit header
sequence against `tick16`, discards incomplete or preempted groups, and unwraps
`tick16` modulo 65536. A capture may begin in the tail of a group already in
progress; frames before the first page 0 are ignored as initial synchronization
rather than classified as malformed.

Decode a capture to one JSON object per complete snapshot:

```bash
python3 tools/logs/can_telemetry.py \
  --schema patches/can_telemetry/can-telemetry-schema.json \
  --profile tuning \
  --can-id 0x6F0 \
  capture.log > snapshots.jsonl
```

The schema-2 `tuning` profile requires pages 0 through 10. It starts with
`schema_verified=false` and enables engineering-unit transforms only after
page 9 context tag 3 reports the exact protocol version, profile ID, and
profile CRC16 of the schema. A later health mismatch disables conversion and
increments the reported mismatch counter. Raw source values remain present in
every accepted snapshot under their field names, and a verified snapshot adds
`engineering`, the value of every field whose scale states a conversion, keyed
by the field name without the `_raw` suffix. The schema gives each field the
factor and offset, unit, candidate flag, values, or named bits that its scale
string states, and the decoder refuses a schema whose terms differ from its
scale strings.

The decoder retains the last reported `(protocol version, profile ID, CRC16)`
identity even when it rejects a mismatching health group. A producer restart
clears the previous run's identity until a health context reports another one.

Fuel-trim words retain the firmware's Q8.8 absolute-percent representation,
whose neutral value is 100.00%. The engineering correction emitted by the
decoder is therefore `raw / 256 - 100 percent`.

The producer keeps `tick16` in RAM and restarts it with the controller, so a
capture that spans an ignition cycle carries several producer runs.
`can_telemetry.tick_step` classifies each group against the previous accepted
group by tick and receive time under the rule of
[`../../patches/can_telemetry/can-telemetry.md`](../../patches/can_telemetry/can-telemetry.md): a tick
that falls back into the opening window `0x0000..0x00FF`, falls back after a
receive pause longer than 0.5 s, or steps forward further than the receive time
allows opens a new run. The decoder keeps decoding, restarts the unwrapped
tick, reports the run index on every snapshot, counts the restart, and requires
a fresh health context before it reports the wire contract as verified again.
A repeated tick and a backwards step outside the window within 0.5 s are
rejected as stale groups, and a 16-bit wrap stays inside the current run. A
restart whose first tick lies ahead of the old run by no more than the receive
pause allows stays in the old run. Snapshots of different runs are never
treated as adjacent, so the audits skip pairs that cross a restart.

STOP disables the producer and holds `tick16`, so the snapshot after START
carries the next tick and the tick does not count the time of the pause. The
time-based audits time snapshots by tick inside a running stream, where the
recorded frame time carries host queueing jitter, and add the recorded time of
each pause (using `STREAM_GAP_SECONDS` and `STREAM_FLOOR_SECONDS` in
`can_telemetry.py`).

The final stderr marker reports complete, incomplete, malformed, and
schema-mismatch counts together with the number of producer restarts. The
decoder never fills a missing page, combines different sequence groups, or
interpolates a dropped snapshot.

The standalone [`nulz`](https://github.com/nulz-org/studio) workbench with the
[`nulz.vq`](../nulz_vq_plugin/README.md) plugin uses the same wire schema and
decoder semantics. The generated schema also declares exact START, STOP,
AUTOSTART_ON, and AUTOSTART_OFF control frames on `data_can_id + 1`.
`can_telemetry_schema.py` validates their transport fields, payload length, and
CRC for live clients. Offline decoders and converters do not transmit CAN
frames.

## PEAK TRC telemetry to MLG

`trc_to_mlg.py` converts a strict PEAK PCAN-View TRC 1.1 capture directly to
MLVLG v2. It feeds every captured frame through the same telemetry model, emits
one MLG data record per complete custom-telemetry snapshot, and retains the
latest stock RPM, vehicle speed, selector, ASCD, and dashboard-state context.
It does not replay the capture in real time.

```bash
python3 tools/logs/trc_to_mlg.py \
  --schema patches/can_telemetry/can-telemetry-schema.json \
  --profile tuning \
  --can-id 0x6F0 \
  --tick-divisor 1 \
  schema2-capture.trc
```

The MLG start timestamp is the PEAK `$STARTTIME` plus the offset of the first
complete telemetry snapshot. PEAK stores its start as an OLE Automation local
date, so `--timezone Asia/Vladivostok` is the default and another IANA timezone
can be selected. Ambiguous and nonexistent local times are rejected rather
than assigned an implicit daylight-saving fold. Existing outputs are rejected
unless `--force` is supplied, and the output path may never resolve to the
source trace.

`mlvlg.py` is the common big-endian MLVLG v2 encoder, decoder, and structural
validator used by this converter and `csv_to_mlg.py`. It checks header layout,
descriptor-derived record size, block counters, complete records, and payload
CRC before an atomic output replacement. MegaLogViewer evaluates a channel as
`(raw + transform) * scale` and refuses to plot a channel whose name contains
`*`, so candidate transforms carry `*` in their channel units rather than
their names.

## Log replay and subsystem audit scripts

Subsystem-specific offline audits replay captured TRC/MLG logs against stock
calibration images and firmware formulas. Recorded vehicle-capture hashes and
acceptance outcomes belong in [`../../patches/hardware-results.toml`](../../patches/hardware-results.toml)
and the subsystem specs under [`../../defs/analysis/`](../../defs/analysis/),
not in this README.

| Script | Scope |
|---|---|
| `load_axis_audit.py` | Reconstruct internal Q7 map load coordinate and J1979 PID `0x04` Calculated Load against the stock ROM |
| `cvtc_target_audit.py` | Replay intake and exhaust CVTC base lookup surfaces and coolant selection against captured targets |
| `cvtc_intake_state_audit.py` | Audit intake-CVTC solenoid duty, bank tracking, and saturation boundaries |
| `ignition_surface_audit.py` | Compare live timing state, base timing, and APC output against stock timing surfaces |
| `mlg_relation_audit.py` | Replay firmware arithmetic relations between raw MLG channels using stock ROM constants and curves |
| `ltft_publication_audit.py` | Audit long-term fuel trim publication, learning state, and bank tracking |
| `rolling_launch_audit.py` | Audit Rolling Launch / Launch Control captures, trigger state, speed control, and cut behavior |
| `torque_scale_audit.py` | Compare ECU torque-model raw channels against physical acceleration and shift-torque bounds |
| `tcm_shift_audit.py` | Audit ECU/TCM CAN interface frames (`0x174`, `0x176`, `0x177`, `0x421`) during shifts |
| `map_selection_audit.py` | Correlate map-switching requests, dashboard feedback, and `active_map_index` transitions |

## MLG field restamping

`mlg_restamp.py` rewrites the field descriptors of an existing MLVLG file from
the current telemetry field table. Channel identity, units, display digits,
category, and MegaLogViewer scaling live in the header, so a recording adopts
corrected calibrations without touching its data blocks. Field types and record
layout are preserved, and a channel the current table does not declare keeps
its recorded descriptor.

```bash
python3 tools/logs/mlg_restamp.py --dry-run tmp/*.mlg
python3 tools/logs/mlg_restamp.py tmp/*.mlg
```

Channels are matched by name with the candidate marker removed. The rewritten
file is validated before it atomically replaces the original.

## MLG record retiming

`mlg_retime.py` rebuilds record times from the `Telemetry tick` channel so a
drained host burst recovers its true tick spacing while STOP pauses keep their
recorded duration.

```bash
python3 tools/logs/mlg_retime.py --dry-run tmp/drive.mlg
python3 tools/logs/mlg_retime.py tmp/drive.mlg --output tmp/drive-retimed.mlg
```

The tool writes a new file and never edits the source. Logs with repeated ticks
(bridge records) or producer restarts are refused because the tick index
cannot order them.

## Diagnostic CSV to MLG

`csv_to_mlg.py` converts semicolon-delimited, long-form diagnostic logs
(`SECONDS;PID;VALUE;UNITS;LATITUDE;LONGTITUDE`) to MLVLG v2 files accepted by
MegaLogViewer and UltraLog. It groups rows by timestamp, inserts hold-last
bridge records whenever updates are farther than 0.3 seconds apart to prevent
16-bit 10 us timestamp wrap ambiguity, and emits `Date`, `Elapsed`, and
optional `gps_lat`/`gps_lon` channels.

```bash
python3 tools/logs/csv_to_mlg.py tmp/logs/*.csv
python3 tools/logs/csv_to_mlg.py \
  --timezone Asia/Vladivostok \
  --output-dir tmp/mlg \
  tmp/logs/*.csv
```

Existing outputs are rejected unless `--force` is provided. The source date is
read from the `YYYY-MM-DD` filename prefix (Unix timestamps default to
`Asia/Vladivostok`). Each generated file is validated for header layout, record
size, rolling counters, and record CRC before it replaces the temporary output.

## Tests

```bash
uv run pytest -q tools/logs/tests
```
