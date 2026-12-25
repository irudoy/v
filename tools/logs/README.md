# Logging tools

Operational utilities for PEAK PCAN-View TRC 1.1 captures, MLVLG v2 recordings,
and CAN Telemetry v3 wire-schema verification. Wire protocol decoding and schema
validation live in [`../protocols/can_telemetry.py`](../protocols/can_telemetry.py),
and the canonical schema lives in
[`../../defs/telemetry/can-telemetry-schema.json`](../../defs/telemetry/can-telemetry-schema.json).

| Module | Purpose |
|---|---|
| `build_telemetry_def.py` | Build `defs/telemetry/vq-telemetry-def.json` from the wire schema and `defs/telemetry/nissan-stock-can.toml` |
| `telemetry_def.py` | Shared declarative `TelemetryDef v1` loader and stock Nissan CAN frame decoder |
| `peak_trc.py` | Streaming PEAK PCAN-View TRC 1.1 reader and bus-load calculator |
| `mlg_bindings.py` | MLVLG channel bindings, streaming `TelemetryStreamTracker`, `TelemetryMlgRecorder`, and MLG column reader |
| `trc_to_mlg.py` | Convert TRC 1.1 captures to MLVLG v2 in constant memory |
| `csv_to_mlg.py` | Convert diagnostic semicolon-delimited CSV logs to MLVLG v2 |
| `mlvlg.py` | Big-endian MLVLG v2 encoder, decoder, and structural validator |
| `mlg_restamp.py` | Rewrite MLVLG field descriptors from the current wire schema without touching data blocks |
| `mlg_retime.py` | Rebuild MLVLG record times from the telemetry tick channel while preserving pauses |
| `telemetry_acceptance.py` | Verify transport, pairing, cadence, Dynamic Watch, and map selection for a paired TRC and MLG capture |

## Telemetry definition generation

`build_telemetry_def.py` combines
[`../../defs/telemetry/can-telemetry-schema.json`](../../defs/telemetry/can-telemetry-schema.json)
and [`../../defs/telemetry/nissan-stock-can.toml`](../../defs/telemetry/nissan-stock-can.toml)
into [`../../defs/telemetry/vq-telemetry-def.json`](../../defs/telemetry/vq-telemetry-def.json)
(`schema = "nulz.telemetry.v1"`), which `telemetry_def.py` loads for stock-bus
frame decoding.

## PEAK TRC parsing and bus load

`peak_trc.py` parses strict PCAN-View TRC 1.1 classical-CAN captures following
the official
[PEAK trace format specification](https://www.peak-system.com/produktcd/Develop/PC%20interfaces/Windows/PCAN-Basic%20API/PCAN-Parameter_Documentation.pdf#page=130).
`iter_records` streams one row at a time and checks numbering and timestamp
order as rows arrive. Record rows are strict ASCII; comment rows are decoded as
CP1251 so Cyrillic PCAN-View headers never reject a capture.

A final row without a line terminator that fails to parse is treated as a cut
tail: the reader stops before it, emits `IncompleteTailWarning`, and records
`incomplete_tail` on the stream and returned `Trace`. Any other unparseable row
raises `TraceError`.

Because TRC 1.1 does not store the nominal bitrate, `audit_trace` computes
average and rolling-window (100 ms and 1,000 ms) bus-load bounds only when
`bitrate` is supplied explicitly. The lower bound excludes bit stuffing; the
upper bound applies the conservative maximum stuffing count.

## MLVLG bindings and streaming recorder

`mlg_bindings.py` defines the MLVLG field layout backed by
`tools.protocols.can_telemetry`, `tools.protocols.can_telemetry_schema`,
`telemetry_def.py`, and `mlvlg.py`:

- `build_bindings` produces the ordered channel specs for `Date`, `Elapsed`,
  `Schema verified`, wire-schema fields, derived channels, stock-bus context,
  and optional Dynamic Watch slots.
- `TelemetryStreamTracker` ingests CAN Telemetry v3 frames
  (`base_can_id..base_can_id+9`) and stock Nissan CAN frames without dashboard
  dependencies.
- `TelemetryMlgRecorder` writes atomic MLVLG v2 recordings with held-value
  bridge rows after `MAX_GAP_SECONDS` (0.3 s).
- `read_mlg_recording` decodes MLVLG v2 data blocks into raw float columns by
  canonical source name, including legacy channel aliases.

## PEAK TRC telemetry to MLG

`trc_to_mlg.py` converts a strict PEAK PCAN-View TRC 1.1 capture directly to
MLVLG v2 in constant memory, emitting one MLG record per complete telemetry
snapshot and retaining the latest stock-bus context.

```bash
uv run python tools/logs/trc_to_mlg.py \
  --schema defs/telemetry/can-telemetry-schema.json \
  --can-id 0x6F0 \
  --tick-divisor 1 \
  capture.trc
```

The MLG start timestamp prefers the `Unix start seconds` header comment and
falls back to PCAN-View's OLE Automation `$STARTTIME` interpreted in
`--timezone` (default `Asia/Vladivostok`). Ambiguous and nonexistent local
times are rejected. Existing outputs are rejected unless `--force` is given,
and the output path may never resolve to the source trace.

## Paired telemetry acceptance

`telemetry_acceptance.py` reports transport, pairing, cadence, Dynamic Watch,
and map-selection acceptance for the TRC and MLG of one CAN Telemetry v3
capture. It validates the Multi-ID stream (`0x6F0..0x6F8`, optional Dynamic
Watch `0x6F9` with a `.watch.json` sidecar or `--watch-manifest`) against
`--schema` (`defs/telemetry/can-telemetry-schema.json`).

```bash
uv run python tools/logs/telemetry_acceptance.py drive.trc drive.mlg \
  --bitrate 500000
```

Map selection is observed directly from `0x239` SET/CANCEL gestures, `0x551`
feedback pulses (MIL lamp bit in byte 3 bit 5 or ASCD display state-4 in byte
5), and fresh verified `active_map_index` values. `--expect-map NUMBER`
declares planned selector cases.

Without a reference trace, cadence is reported as `NOT_ASSESSED`. Supply a
distinct `--baseline reference.trc` and `--cadence-tolerance-ms` to compare
periodic stock RX IDs (diagnostic IDs `0x700..0x7FF` are excluded from cadence
judging). Exit status `0` means all sections pass, `1` reports a failure, and
`2` reports invalid input or incomplete coverage.

## MLG field restamping

`mlg_restamp.py` rewrites field descriptors of an existing MLVLG v2 file from
the current wire schema without touching data blocks. Channels are matched by
name with candidate markers (`*`) removed; undeclared channels are kept as
recorded.

```bash
uv run python tools/logs/mlg_restamp.py --dry-run tmp/*.mlg
uv run python tools/logs/mlg_restamp.py tmp/*.mlg
```

## MLG record retiming

`mlg_retime.py` rebuilds record times from the `Telemetry tick` (or
`Sequence tick`) channel using `tools.protocols.can_telemetry.TICK_SECONDS` so
drained host bursts recover their true tick spacing while STOP pauses keep
their recorded duration.

```bash
uv run python tools/logs/mlg_retime.py --dry-run tmp/drive.mlg
uv run python tools/logs/mlg_retime.py tmp/drive.mlg --output tmp/drive-retimed.mlg
```

The tool writes a new file and refuses logs with repeated ticks or producer
restarts.

## Diagnostic CSV to MLG

`csv_to_mlg.py` converts semicolon-delimited diagnostic logs
(`SECONDS;PID;VALUE;UNITS;LATITUDE;LONGTITUDE`) to MLVLG v2 files, inserting
hold-last bridge records whenever updates are farther than 0.3 s apart.

```bash
uv run python tools/logs/csv_to_mlg.py \
  --timezone Asia/Vladivostok \
  --output-dir tmp/mlg \
  tmp/logs/*.csv
```

## MLVLG v2 format helper

`mlvlg.py` is the common big-endian MLVLG v2 encoder, decoder, and structural
validator used by `trc_to_mlg.py`, `csv_to_mlg.py`, `mlg_bindings.py`,
`mlg_restamp.py`, and `mlg_retime.py`. MegaLogViewer evaluates a channel as
`(raw + transform) * scale` and rejects `*` in channel names, so candidate
transforms place `*` in channel units.

## Tests

```bash
uv run pytest -q tools/logs/tests
```
