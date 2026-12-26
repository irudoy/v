# Custom CAN telemetry v3 and JK08A producer

## Status and objective

This document specifies the ROM-neutral CAN Telemetry v3 wire contract
(`protocol_version = 3`, `schema_version = 3`, `schema_crc16 = 0x94E7`) and its
exact JK08A firmware producer. The firmware, generated source-pointer table,
strict host decoder, dashboard, MLVLG recorder, ROM builder, and GNU SH-2E
executable gate share the same schema identity.

The generated host schema (`defs/telemetry/can-telemetry-schema.json`) contains only
transport layout, field semantics, host presentation, and wire identity. It
contains no ROM name, producer RAM address, physical mailbox, or patch
location. Host tools load that file directly and do not import the JK08A
producer manifest. The schema CRC-16/CCITT-FALSE covers the wire layout alone:
protocol version, schema version, frame schedule (`frame`, `rate_div`, `phase`),
and the frame, byte offset, width, and signedness of every core field. ROM
identity, source addresses, producer storage kinds, field names, scale strings,
and host presentation stay outside the wire CRC.

The endpoint is disabled by default (persistent startup streaming is controlled
via EEPROM record v2). The complete SH-2E software gate passes (`make
verify-firmware`). Vehicle validation of the v3 Multi-ID transport, Dynamic
Watch (`0x6F9`), and unified `0x6FF` control on `23710-JK08A` is pending a
bounded road capture; the earlier schema-2 vehicle record
`can_telemetry.schema2_profile10_vehicle_2026_12_05` in
`patches/hardware-results.toml` confirms physical mailbox 26/31 operation,
EEPROM v2 autostart persistence, and whole-bus capacity on the same ECU, while
not validating v3 wire framing. Relocated non-`7mfk` targets (`JK00C`, `JK00D`,
`JK78C`, `1ND0A`, `1ND3B`, `JU66B`, `1ME3B`, `1EK7A`) are marked `planned` for
CAN telemetry until v3 is road-validated on JK08A.

The objective is a coherent, low-overhead, loss-detectable tuning stream over
stock HCAN1 without diagnostic polling. Sampling occurs immediately after the
stock periodic scheduler while interrupts are already masked. The natural
cadence is `204800 / Pphi`. With the measured `Pphi = 20 MHz`, this is
`10.24 ms` or `97.65625 Hz`. Signals are staggered across nine dedicated CAN
IDs at their natural physical rate (`97.66 Hz`, `48.83 Hz`, `12.21 Hz`), while
signals already present on the stock CAN bus (RPM, 10-bit pedal, coolant
temperature, wheel speeds, steering angle, lateral G, yaw rate, brake pressure)
are decoded directly on the host without spending custom ECU bandwidth.

## Architecture

```text
main-loop wrapper
  -> stock FUN_00020DFE and its periodic tasks
  -> poll control mailbox 31 on base_can_id + 0x0F (0x6FF) for unified CRC-16 commands
  -> coherent capture into inactive 72-byte core bank + optional 7-byte watch payload
  -> atomic active/pending publication
  -> staggered Multi-ID DLC-8 frames on base_can_id + 0..8 (0x6F0..0x6F8)
     + optional Dynamic Watch on base_can_id + 9 (0x6F9)
  -> single HCAN1 physical TX mailbox 26 (ID reprogrammed per frame in ISR/request_frame)
  -> combined SLE1 completion handler
  -> next scheduled frame of tick or newest pending snapshot
```

The JK08A implementation preserves the stock CAN transmit scan, stock
serializers, all stock receive mailboxes, and the complete mailbox-28 SLE1
behavior. It uses stock-inactive mailbox 26 as the single Multi-ID transmitter
and converts stock-inactive mailbox 31 into a polled receive mailbox after
every primary or recovery HCAN1 initialization.

## Exact integration points

| Integration point | Stock value | Implemented behavior |
| --- | ---: | --- |
| mailbox-26 record at `0x000097BE` | `05 00 00 00` | type 4, DLC 8, build-selected base data ID; remains idle while streaming is disabled |
| main-loop call literal at `0x00028090` | `0x00020DFE` | call stock scheduler, poll control on mailbox 31, capture, return |
| periodic table entry at `0x00021A70` | `0x000493E8` | latch knock count and mask before the stock consumer clears them |
| knock slice evaluator literal at `0x0004A9C0` | `0x0004A238` | call the stock evaluator, then fold `threshold - metric` of the evaluated channel into its minimum latch |
| HCAN1 SLE1 vector at `0x000203A0` | `0x000C7914` | service mailbox 26 (advancing scheduled frame IDs) and reproduce mailbox-28 success and abort behavior |
| composed startup wrapper | existing wrapper chain | clear the complete active telemetry RAM allocation (`0xFFFF5E00..0xFFFF5FA0`) and arm the knock margin latches |
| primary HCAN1 initializer pointer at `0x0002D7FC` | `0x000C338A` | call the stock initializer, preserve its result, then configure mailbox 31 for `base_can_id + 0x0F` |
| recovery HCAN1 initializer pointer at `0x000C3B10` | `0x000C338A` | restore mailbox 31 after the stock recovery path reinitializes HCAN1 |

The default base standard ID is `0x6F0`. The base ID is a build parameter in
`0x001..0x6F0` so that the 16-ID block `base..base + 0x0F` stays strictly below
`0x700`:

- `base + 0..8` (`0x6F0..0x6F8`): nine staggered core telemetry frames;
- `base + 9` (`0x6F9`): optional Dynamic Watch frame;
- `base + 0x0F` (`0x6FF`): unified CRC-16 control receive ID on mailbox 31.

For `base = 0x6F0`, the enabled mailbox-26 ROM record is `04 08 DE 00` because
the stock table stores `STDID << 5`. Physical mailbox 26 uses control base
`0xFFFFDC40`, data bytes `0xFFFFDC48..0xFFFFDC4F`, and bit `0x0400` in HCAN1
`TXPR1`, `TXACK1`, `ABACK1`, and `MBIMR1`. Before each transmission,
`request_frame` writes `(base + frame_offset) << 4` into mailbox-26 control
bytes `0..1`, loads 8 data bytes, and sets `TXPR1`.

Physical mailbox 31 uses control base `0xFFFFDCE0`, data bytes
`0xFFFFDCE8..0xFFFFDCEF`, and bit `0x8000` in HCAN1 `RXPR1`, `RFPR1`, `MBIMR1`,
and `UMSR1`. Its mailbox activity interrupt remains masked; the main wrapper
polls it at the base scheduler boundary. Its control register word stores
`(base + 0x0F) << 4` (`0x6FF0` for `base = 0x6F0`).

## Build-time CAN ID checks

Image construction requires `base_can_id` in `0x001..0x6F0` (so the full block
`base..base + 0x0F` stays below `0x700`) and rejects any ID in the telemetry
data (`base..base + 9`) or control (`base + 0x0F`) set that collides with an
active stock HCAN1 ROM-table record of the selected image. Inactive type-5
records reserve no ID. Direct diagnostic initialization IDs (`0x7DF`, `0x7E0`,
`0x7E8`, `0x7D0`) lie in the excluded `0x700..0x7FF` band. IDs of other vehicle
modules require a passive whole-bus capture before transmission is enabled.

## Coherent capture boundary

The main loop calls the pointer at `0x00028090` while interrupts are masked.
`FUN_00020DFE` performs its snapshot copies and periodic tasks before returning.
The wrapper calls the stock function first and copies all scheduled sources
immediately afterward without another interrupt-state transition.

All multi-byte values retain ECU big-endian representation. Firmware performs
no engineering conversion. `FUN_000493E8` consumes and clears the knock
interval count before the final capture boundary, so the wrapper at periodic
entry 65 latches `0xFFFF2142` and `0xFFFF2150` before calling the stock
function.

## Knock margin latches

Slice evaluator `0x0004A238` has one reference in the image, literal
`0x0004A9C0` of `FUN_0004A8D4`, and no `BSR` caller. The wrapper at
`0x000D4600` calls the stock evaluator first and then repeats the stock channel
selection (`ROM8[0x8B3D]` bit 3 selects `0xFFFF11DE` or `0xFFFF2143`). For the
evaluated channel `1..6`, it reads the offset-binary metric at
`int32[0xFFFF21D8 + 4 * (channel - 1)]` and the threshold at
`uint16[0xFFFF2144 + 2 * (channel - 1)]`, folding `threshold - metric`
(clamped at `-32768`, idle value `32767`) into the per-channel minimum word at
`0xFFFF5E10 + 2 * (channel - 1)`.

Frame 4 (`0x6F4`, `48.83 Hz`, phase 1) publishes the four active evaluator
channels (channels `1, 2, 4, 6`, because stock threshold rows 3 and 5 hold
`0xFFFF` and never evaluate below `32767` in normal operation) and rearms all
six latch words to `32767` directly inside the same interrupt-masked capture.

## ROM and RAM layout

The runtime owns `0x000D4280..0x000D6000` inside the audited free ROM region.

| ROM range | Size | Purpose |
| ---: | ---: | --- |
| `0x000D4280..0x000D4340` | 192 | main, knock, and startup wrappers |
| `0x000D4340..0x000D4800` | 1,216 | capture, `watch_slot` parser, `build_bank`, knock margin wrapper (`0x000D4600`), and Multi-ID `request_frame` |
| `0x000D4800..0x000D4A70` | 624 | combined SLE1 ISR and Multi-ID frame queue |
| `0x000D4A70..0x000D4C00` | 400 | unified `0x6FF` CRC-16 control and Dynamic Watch command handler |
| `0x000D4C00..0x000D4E00` | 512 | generated v3 source-pointer table plus erased tail |
| `0x000D4E00..0x000D4E10` | 16 | fail-closed v3 build configuration |
| `0x000D4E10..0x000D5040` | 560 | HCAN1 mailbox-31 initialization wrapper, 16-bit MB31 control poller, and shared configuration guard |
| `0x000D5040..0x000D5400` | 960 | extended ECU Control `0x40..0x42` command dispatcher (`MAP_SELECT`, `LAUNCH_RPM_ADJ`, `ROTATIONAL_IDLE`) |
| `0x000D5400..0x000D6000` | 3,072 | exclusive erased future ROM reserve (untouched) |

The active RAM allocation is `0xFFFF5E00..0xFFFF5FA0`:

| RAM range | Size | Purpose |
| ---: | ---: | --- |
| `0xFFFF5E00..0xFFFF5E20` | 32 | queue state, runtime enable override, `seq8`, status, overrun/abort counters, knock latches, and knock margin words (`0xFFFF5E10..0xFFFF5E1C`) |
| `0xFFFF5E20..0xFFFF5E68` | 72 | core frame bank A (nine 8-byte slots) |
| `0xFFFF5E68..0xFFFF5EB0` | 72 | core frame bank B (nine 8-byte slots) |
| `0xFFFF5EB0..0xFFFF5FA0` | 240 | Dynamic Watch state (`watch_state`, `cmd_status`, divider, active and staged slot tables for up to 4 sub-groups, plus watch TX buffer) |
| `0xFFFF5FA0..0xFFFF6000` | 96 | exclusive future telemetry RAM reserve |

The main path constructs the scheduled frames in the inactive bank before
publication. The ISR never reads a bank that the main path may overwrite.

## Configuration contract

The 16-byte configuration record at `0x000D4E00` contains:

| Offset | Width | Field |
| ---: | ---: | --- |
| 0 | 2 | magic `0x4354` (`CT`) |
| 2 | 1 | protocol version `3` |
| 3 | 1 | enable byte `0` or `1` |
| 4 | 1 | schema version `3` |
| 5 | 1 | core frame count `9` |
| 6 | 1 | tick divisor `1..255` |
| 7 | 1 | reserved zero |
| 8 | 2 | base standard CAN ID (`0x001..0x6F0`, default `0x6F0`) |
| 10 | 2 | schema CRC-16/CCITT-FALSE (`TELEMETRY_SCHEMA_CRC`, `0x94E7`) |
| 12 | 4 | integrity word `0x54454C33` (`TEL3`) |

`can_telemetry_profile.py` generates `can-telemetry-identity.h`, the pointer
table, `can-telemetry-schema.json`, `can-telemetry-watch-catalog.json`, and the
slot table below. Firmware validates every configuration field before
incrementing `seq8`, touching the queue, or accepting a control frame. ROM byte
`0x000D4E03` defaults to `00` (disabled); persistent startup streaming is
controlled via EEPROM record v2 (`AUTOSTART_ON`/`AUTOSTART_OFF`).

## Runtime control (`base + 0x0F`, default `0x6FF`)

Every command frame on `base + 0x0F` is standard 11-bit classical CAN with
DLC 8 and a big-endian CRC-16/CCITT-FALSE over bytes `0..5` stored in bytes
`6..7`:

| Command | Opcode (`byte 0`) | Bytes `1..5` | Behavior |
| --- | ---: | --- | --- |
| `START` | `0x01` | `00 00 00 00 00` | Force streaming on until reset (`0xFFFF5E0B = 1`) |
| `STOP` | `0x02` | `00 00 00 00 00` | Force streaming off until reset (`0xFFFF5E0B = 2`); lets active tick finish |
| `AUTOSTART` | `0x03` | `enable 00 00 00 00` | `enable = 0/1`: update `telemetry_status` bit 4 and persist to EEPROM record v2 |
| `WATCH_CLEAR` | `0x10` | `00 00 00 00 00` | Disable Dynamic Watch (`watch_gen = 0`) and clear staging |
| `WATCH_SLOT` | `0x11` | `gen meta a2 a1 a0` | Stage one RAM slot for generation `gen` (`1..63`) |
| `WATCH_COMMIT` | `0x12` | `gen div_grp n01 n23 00` | Atomically activate staged watch layout (`1..4` sub-groups, divider `1/2/4/8`) |
| `MAP_SELECT` | `0x40` | `slot persist 00 00 00` | Select active Map Switching slot `0..4` (`persist` in `0..1`) via atomic `limiter_commit` while cruise-free menu is closed (`0xFFFF600A == 0`) |
| `LAUNCH_RPM_ADJ` | `0x41` | `mode delta_steps 00 00 00` | Adjust active map's Stationary Launch live RPM offset in `0xFFFF6120` (`mode = 0`: add signed `delta_steps` in `-20..20`, non-zero; `mode = 1`: reset offset to `0` with `delta_steps = 0`) when `LCCF` is valid and `phase == IDLE` |
| `ROTATIONAL_IDLE` | `0x42` | `mode 00 00 00 00` | Queue Rotational Idle request (`0 = OFF`, `1 = ON`, `2 = TOGGLE`) into `0xFFFF622B` for `ri_engine` when `RICF` is present at `0x000D8000` (all `RICF` safety gates apply; active phase mirrors to `telemetry_status` bit 6) |

Opcode range `0x20..0x2F` is reserved for Live Tuning (`lt_main_wrapper` pre-dispatches it before `telemetry_control_poll`).

Exact static payloads:

- `START`: `01 00 00 00 00 00 4B B0`
- `STOP`: `02 00 00 00 00 00 85 50`
- `AUTOSTART_OFF`: `03 00 00 00 00 00 C0 F0`
- `AUTOSTART_ON`: `03 01 00 00 00 00 6A A1`
- `WATCH_CLEAR`: `10 00 00 00 00 00 14 94`

`cmd_status` (`0xFFFF5EB1`, published in frame `0x6F8` byte 7) exposes command
diagnostics: bits `0..3` hold the last error code (`0` OK, `1` BAD_CRC, `2`
BAD_OPCODE, `3` BAD_ARG, `4` BAD_SLOT, `5` BAD_COMMIT) and bits `4..7` hold a
wrapping 4-bit reject counter. Any rejected frame consumes mailbox 31, clears
staging, increments the reject counter, and leaves the active watch layout
unchanged.

## Wire protocol (Multi-ID staggered schedule)

Core telemetry uses nine standard 11-bit DLC-8 frames (`base + 0..8`, 72 data
bytes, 0 padding bytes). Frame 0 (`base + 0`) carries the wrapping 8-bit base
scheduler counter `seq8` in byte 0. Its low 3 bits (`phase = seq8 & 7`) select
the staggered subset of frames emitted on each tick:

| Phase (`seq8 & 7`) | Emitted core frames | Core frames/tick |
| ---: | --- | ---: |
| `0` | `0, 1, 2, 3, 5` | 5 |
| `1` | `0, 1, 2, 4, 6` | 5 |
| `2` | `0, 1, 2, 3, 5` | 5 |
| `3` | `0, 1, 2, 4, 6, 7` | 6 |
| `4` | `0, 1, 2, 3, 5` | 5 |
| `5` | `0, 1, 2, 4, 6` | 5 |
| `6` | `0, 1, 2, 3, 5` | 5 |
| `7` | `0, 1, 2, 4, 6, 8` | 6 |

Average core emission is `5.25 frames/tick` (`512.7 frames/s` at divisor 1), less
than half the `1,074.2 frames/s` of the retired 11-frame single-ID protocol.
When Dynamic Watch is active, frame `base + 9` (`0x6F9`) is appended at its
configured divider (`1/2/4/8`) before the closing core frame of the tick.

Frame `base + 8` (`0x6F8`, emitted every 8th tick at phase 7, `12.21 Hz`)
carries `protocol_version`, `schema_crc16`, `telemetry_status`,
`snapshot_overrun_count`, `tx_abort_count`, `watch_state`, and `cmd_status`.
Engineering conversions remain disabled on the host until frame `0x6F8`
confirms `protocol_version == 3` and the expected `schema_crc16`.

### Core frame layout

`can_telemetry_profile.py` renders the table below from
`can-telemetry-profile.toml`: the frame offset, default CAN ID, nominal rate at
divisor 1, phase, byte span, field name, type (`u` unsigned, `s` signed), exact
JK08A source, and scale.

<!-- telemetry-slots:begin -->

Core Multi-ID frames (`base_can_id + 0..8`, 72 data bytes, 0 padding):

| Frame | CAN ID (default) | Rate | Phase | Bytes | Field | Type | Source | Scale |
| ---: | --- | ---: | ---: | ---: | --- | --- | --- | --- |
| 0 | `0x6F0` | 97.66 Hz | 0 | 0 | `seq8` | u8 | `can_telemetry` RAM `0xFFFF5E09` | wrapping 8-bit base scheduler tick counter; low 3 bits select phase 0..7 |
| 0 | `0x6F0` | 97.66 Hz | 0 | 1..2 | `bfs_raw` | u16 | ECU RAM `0xFFFF1026` | raw / 2048 ms |
| 0 | `0x6F0` | 97.66 Hz | 0 | 3 | `normalized_load_raw` | u8 | ECU RAM `0xFFFF102C` | raw * 100 / 128 percent |
| 0 | `0x6F0` | 97.66 Hz | 0 | 4 | `apc_command_raw` | u8 | ECU RAM `0xFFFF2022` | 110 - raw degBTDC |
| 0 | `0x6F0` | 97.66 Hz | 0 | 5 | `final_timing_raw` | s8 | ECU RAM `0xFFFF11D4` | raw degBTDC |
| 0 | `0x6F0` | 97.66 Hz | 0 | 6..7 | `knock_timing_state_raw` | s16 | ECU RAM `0xFFFF121A` | raw / 256 deg |
| 1 | `0x6F1` | 97.66 Hz | 0 | 0..1 | `maf_total_raw` | u16 | ECU RAM `0xFFFF3852` | raw / 100 g/s |
| 1 | `0x6F1` | 97.66 Hz | 0 | 2..3 | `throttle_target_channel_0_raw` | u16 | ECU RAM `0xFFFF28BC` | raw * 34285 / 1114112 percent |
| 1 | `0x6F1` | 97.66 Hz | 0 | 4 | `absolute_throttle_raw` | u8 | ECU RAM `0xFFFF1075` | raw * 100 / 255 percent |
| 1 | `0x6F1` | 97.66 Hz | 0 | 5 | `fuel_inhibit_mask` | u8 | ECU RAM `0xFFFF22E0` | bits: 0 CYLINDER_1, 1 CYLINDER_2, 2 CYLINDER_3, 3 CYLINDER_4, 4 CYLINDER_5, 5 CYLINDER_6 |
| 1 | `0x6F1` | 97.66 Hz | 0 | 6 | `knock_count_latched` | u8 | `can_telemetry` RAM `0xFFFF5E0C` | saturating event count |
| 1 | `0x6F1` | 97.66 Hz | 0 | 7 | `knock_channel_mask_latched` | u8 | `can_telemetry` RAM `0xFFFF5E0D` | six-position bit mask; bit c - 1 is knock channel c |
| 2 | `0x6F2` | 97.66 Hz | 0 | 0..1 | `injection_0_raw` | u16 | ECU RAM `0xFFFF23C8` | raw / 100 ms |
| 2 | `0x6F2` | 97.66 Hz | 0 | 2..3 | `injection_1_raw` | u16 | ECU RAM `0xFFFF23CA` | raw / 100 ms |
| 2 | `0x6F2` | 97.66 Hz | 0 | 4..5 | `request_flow_raw` | u16 | ECU RAM `0xFFFF1980` | raw count |
| 2 | `0x6F2` | 97.66 Hz | 0 | 6 | `knock_surface_state` | u8 | ECU RAM `0xFFFF2466` | bits: 6 HIGH_DETONATION |
| 2 | `0x6F2` | 97.66 Hz | 0 | 7 | `rolling_launch_phase` | u8 | `launch_control` RAM `0xFFFF5D40` | enumeration: 0 IDLE, 1 ACTIVE, 2 COOLDOWN |
| 3 | `0x6F3` | 48.83 Hz | 0 | 0..1 | `measured_afr_b1_raw` | u16 | ECU RAM `0xFFFF29E2` | raw * 0.002 AFR |
| 3 | `0x6F3` | 48.83 Hz | 0 | 2..3 | `measured_afr_b2_raw` | u16 | ECU RAM `0xFFFF29E4` | raw * 0.002 AFR |
| 3 | `0x6F3` | 48.83 Hz | 0 | 4..5 | `af_state_factor_raw` | u16 | ECU RAM `0xFFFF22E8` | raw / 16384 ratio |
| 3 | `0x6F3` | 48.83 Hz | 0 | 6 | `alpha_n_flow_raw` | u8 | ECU RAM `0xFFFF1170` | raw count |
| 3 | `0x6F3` | 48.83 Hz | 0 | 7 | `active_map_index` | u8 | `map_switching` RAM `0xFFFF5D00` | raw + 1; 0 through 4 select Maps 1 through 5, and any other value selects Map 1 |
| 4 | `0x6F4` | 48.83 Hz | 1 | 0..1 | `knock_margin_min_ch1_raw` | s16 | `can_telemetry` RAM `0xFFFF5E10` | threshold minus metric in evaluator units, minimum since the previous capture of this context; 32767 without an evaluation or for a margin of 32767 or more |
| 4 | `0x6F4` | 48.83 Hz | 1 | 2..3 | `knock_margin_min_ch2_raw` | s16 | `can_telemetry` RAM `0xFFFF5E12` | threshold minus metric in evaluator units, minimum since the previous capture of this context; 32767 without an evaluation or for a margin of 32767 or more |
| 4 | `0x6F4` | 48.83 Hz | 1 | 4..5 | `knock_margin_min_ch4_raw` | s16 | `can_telemetry` RAM `0xFFFF5E16` | threshold minus metric in evaluator units, minimum since the previous capture of this context; 32767 without an evaluation or for a margin of 32767 or more |
| 4 | `0x6F4` | 48.83 Hz | 1 | 6..7 | `knock_margin_min_ch6_raw` | s16 | `can_telemetry` RAM `0xFFFF5E1A` | threshold minus metric in evaluator units, minimum since the previous capture of this context; 32767 without an evaluation or for a margin of 32767 or more |
| 5 | `0x6F5` | 48.83 Hz | 0 | 0 | `intake_cvtc_target_raw` | u8 | ECU RAM `0xFFFF2326` | raw * 0.5 - 64 degCA |
| 5 | `0x6F5` | 48.83 Hz | 0 | 1 | `intake_cvtc_actual_b1_raw` | u8 | ECU RAM `0xFFFF2442` | raw * 0.5 - 64 degCA |
| 5 | `0x6F5` | 48.83 Hz | 0 | 2 | `intake_cvtc_actual_b2_raw` | u8 | ECU RAM `0xFFFF2443` | raw * 0.5 - 64 degCA |
| 5 | `0x6F5` | 48.83 Hz | 0 | 3 | `intake_cvtc_duty_b1_raw` | u8 | ECU RAM `0xFFFF2440` | raw * 39 / 100 percent |
| 5 | `0x6F5` | 48.83 Hz | 0 | 4 | `intake_cvtc_duty_b2_raw` | u8 | ECU RAM `0xFFFF2441` | raw * 39 / 100 percent |
| 5 | `0x6F5` | 48.83 Hz | 0 | 5 | `exhaust_cvtc_target_raw` | u8 | ECU RAM `0xFFFF2327` | raw * 0.5 - 64 degCA |
| 5 | `0x6F5` | 48.83 Hz | 0 | 6 | `exhaust_cvtc_actual_b1_raw` | u8 | ECU RAM `0xFFFF2324` | raw * 0.5 - 64 degCA |
| 5 | `0x6F5` | 48.83 Hz | 0 | 7 | `exhaust_cvtc_actual_b2_raw` | u8 | ECU RAM `0xFFFF2325` | raw * 0.5 - 64 degCA |
| 6 | `0x6F6` | 48.83 Hz | 1 | 0..1 | `maf_b1_raw` | u16 | ECU RAM `0xFFFF101C` | raw / 200 V |
| 6 | `0x6F6` | 48.83 Hz | 1 | 2..3 | `maf_b2_raw` | u16 | ECU RAM `0xFFFF101E` | raw / 200 V |
| 6 | `0x6F6` | 48.83 Hz | 1 | 4..5 | `stft_b1_raw` | s16 | ECU RAM `0xFFFF22DC` | raw / 256 - 100 percent |
| 6 | `0x6F6` | 48.83 Hz | 1 | 6..7 | `stft_b2_raw` | s16 | ECU RAM `0xFFFF22DE` | raw / 256 - 100 percent |
| 7 | `0x6F7` | 12.21 Hz | 3 | 0 | `iat_raw` | u8 | ECU RAM `0xFFFF2837` | raw - 50 degC |
| 7 | `0x6F7` | 12.21 Hz | 3 | 1 | `oil_temperature_did_source_raw` | u8 | ECU RAM `0xFFFF2876` | raw - 50 degC |
| 7 | `0x6F7` | 12.21 Hz | 3 | 2 | `battery_voltage_raw` | u8 | ECU RAM `0xFFFF1188` | raw * 0.08 V |
| 7 | `0x6F7` | 12.21 Hz | 3 | 3 | `rolling_launch_abort_reason` | u8 | `launch_control` RAM `0xFFFF5D41` | enumeration: 0 NONE, 1 CONFIG_INVALID, 2 MAP_INDEX_INVALID, 3 MAP_DISABLED, 4 SELECTOR_BUSY, 5 FEEDBACK_BUSY, 6 MAIN_PRESSED, 7 BUTTON_RELEASED, 8 BUTTON_INVALID, 9 SPEED_LOW, 10 RPM_LOW, 11 PEDAL_LOW, 12 COOLANT_OUTSIDE, 13 SPEED_FRAME_STALE, 14 TIMEOUT, 15 MAP_REQUEST, 16 STATE_CORRUPT, 17 MAP_CHANGED, 18 BRAKE_RELEASED, 19 SPEED_HIGH, 20 SPEED_ABOVE_WINDOW, 21 SPEED_BELOW_WINDOW, 22 SPEED_VALUE_INVALID, 23 SPEED_SOURCE_NOT_READY, 24 RPM_INPUT_INVALID, 25 CANCEL_CAPTURE_INVALID, 26 MENU_OPEN |
| 7 | `0x6F7` | 12.21 Hz | 3 | 4..5 | `ltft_b1_raw` | s16 | ECU RAM `0xFFFF2302` | raw / 256 - 100 percent |
| 7 | `0x6F7` | 12.21 Hz | 3 | 6..7 | `ltft_b2_raw` | s16 | ECU RAM `0xFFFF2304` | raw / 256 - 100 percent |
| 8 | `0x6F8` | 12.21 Hz | 7 | 0 | `protocol_version` | u8 | ROM configuration `0x000D4E02` | identity |
| 8 | `0x6F8` | 12.21 Hz | 7 | 1..2 | `schema_crc16` | u16 | ROM configuration `0x000D4E0A` | CRC-16/CCITT-FALSE |
| 8 | `0x6F8` | 12.21 Hz | 7 | 3 | `telemetry_status` | u8 | `can_telemetry` RAM `0xFFFF5E07` | bit mask |
| 8 | `0x6F8` | 12.21 Hz | 7 | 4 | `snapshot_overrun_count` | u8 | `can_telemetry` RAM `0xFFFF5E0E` | saturating count |
| 8 | `0x6F8` | 12.21 Hz | 7 | 5 | `tx_abort_count` | u8 | `can_telemetry` RAM `0xFFFF5E0F` | saturating count |
| 8 | `0x6F8` | 12.21 Hz | 7 | 6 | `watch_state` | u8 | `can_telemetry` RAM `0xFFFF5EB0` | bits 0..5 active watch generation (0=off, 1..63); bits 6..7 sub-group count minus 1 |
| 8 | `0x6F8` | 12.21 Hz | 7 | 7 | `cmd_status` | u8 | `can_telemetry` RAM `0xFFFF5EB1` | bits 0..3 last command error (0 OK, 1 CRC, 2 OPCODE, 3 ARG, 4 SLOT, 5 COMMIT); bits 4..7 wrapping reject count |

<!-- telemetry-slots:end -->

## Dynamic Watch (`base + 9`, default `0x6F9`)

Dynamic Watch replaces fixed dynamic page configurations with a single
on-the-fly configurable watch channel. Up to 4 sub-groups, each carrying up to
7 payload bytes (total up to 28 bytes of arbitrary on-chip RAM), rotate across
`base + 9` (`0x6F9`) at a selectable divider (`1`, `2`, `4`, or `8` base ticks):

```text
byte 0: ((sub_group & 0x03) << 6) | (watch_gen & 0x3F)
bytes 1..7: big-endian packed RAM slots (unused tail bytes zero)
```

### Commands

- `WATCH_SLOT` (`0x11 gen meta a2 a1 a0 crc16`): `gen` in `1..63`,
  `meta = (grp << 6) | (idx << 3) | width` (`grp` in `0..3`, `idx` in `0..6`,
  `width` in `{1, 2, 4}`), `address = 0xFF000000 | a2a1a0`. Address must lie
  inside the SH7058 on-chip RAM window (`0xFFFF0000..0xFFFFC000 - width`) and
  be naturally aligned to `width`. Starting a new `gen` resets staging.
- `WATCH_COMMIT` (`0x12 gen div_grp n01 n23 00 crc16`):
  `div_grp = (div_pow2 << 4) | groups` (`div_pow2` in `0..3` for divider
  `1/2/4/8`, `groups` in `1..4`), `n01 = (cnt0 << 4) | cnt1`,
  `n23 = (cnt2 << 4) | cnt3`. Commits atomically when staged slots `0..cnt-1`
  are contiguous and each active group fits in `<= 7` bytes.
- `WATCH_CLEAR` (`0x10 00 00 00 00 00 crc16`): disables Dynamic Watch
  immediately (`watch_gen = 0`).

The host spaces control frames by `>= 20 ms` because mailbox 31 is polled once
per `10.24 ms` tick. Frame `0x6F8` byte 6 (`watch_state`) echoes
`((groups - 1) << 6) | watch_gen` (or `0x00` when disabled), and byte 7
(`cmd_status`) reports any rejection code and wrapping reject counter.

### Watch catalog and sidecars

`defs/telemetry/can-telemetry-watch-catalog.json` is auto-generated from the KB RAM
meanings and runtime state records (`can_telemetry_profile.py`), exposing the
full verified RAM parameter catalog and nine starter presets (`lc_regulator`,
`lc_actuation`, `lc_inputs`, `lc_live_adjust`, `rotational_idle`,
`rotational_idle_isc`, `ltft_learning`, `throttle_pedal_sensors`,
`eeprom_persistence`).
Recordings with an active Dynamic Watch session store a companion `.watch.json`
sidecar beside the TRC/MLG file so offline tools (`tools/logs/trc_to_mlg.py`,
`tools/logs/telemetry_acceptance.py`, and `tools/protocols/can_telemetry.py`)
decode `0x6F9` frames deterministically.

## Free stock CAN bus signals

Signals already transmitted on primary HCAN1 by stock ECUs are decoded directly
on the host from the declarative telemetry definition (`defs/telemetry/nissan-stock-can.toml` -> `defs/telemetry/vq-telemetry-def.json`) rather than duplicated in custom
ECU frames:

- `0x180`: engine speed (`RPM * 8`), 10-bit accelerator pedal position (`app_180_pct`);
- `0x182`: stock throttle position (`tps_182_pct`);
- `0x551`: coolant temperature (`coolant_551_c`, `raw - 40 degC`) and dashboard state;
- `0x280`, `0x284`, `0x285`: vehicle speed and four individual wheel speeds (enabling derived `rear_wheel_slip_pct` and `longitudinal_g`);
- `0x002`, `0x2A0`, `0x2B4`, `0x354`: steering wheel angle/rate, lateral G, yaw rate, master cylinder brake pressure, and VDC/brake lamps;
- `0x174`, `0x176`, `0x177`, `0x160`, `0x239`, `0x421`: transmission gear/ratio, torque reduction words, ASCD switches, and PRND selector.

## Rate, bandwidth, and vehicle acceptance boundary

At divisor 1 (`97.65625 Hz`), the staggered v3 core schedule averages `5.25
frames/tick` (`512.7 frames/s`), occupying `11.38%..13.84%` theoretical load at
`500 kbit/s` (111..135 bits/frame). Adding an active Dynamic Watch at divider 1
adds `97.66 frames/s` (`+2.17%..2.64%`), keeping combined core + watch below
`16.5%` – roughly half the `23.8%..29.0%` footprint of the retired 11-frame
single-ID stream.

A v3 JK08A image requires a bounded vehicle capture before normal road use:

- all 9 core Multi-ID frames (`0x6F0..0x6F8`) in schedule order with exact `seq8` continuity;
- `0x6F8` confirming `protocol_version == 3` and `schema_crc16 == 0x94E7`;
- zero sustained incomplete groups, overruns, TX aborts, CAN warnings, or CAN errors;
- stock periodic cadence and whole-bus utilization within passive baseline bounds;
- live `0x6FF` Dynamic Watch `WATCH_SLOT`/`WATCH_COMMIT`/`WATCH_CLEAR` round-trip verified via `watch_state` and `0x6F9` frames.

## Verification gates and lock update

`make verify-firmware` runs the repository-contained GNU SH-2E execution gate
(`tools/sh_elf_run/verify_can_telemetry.py`), independently assembling all
injected SH-2E instructions, proving byte identity with `can-telemetry-payloads.toml`,
and exercising every changed entry, branch outcome, delay slot, Multi-ID
schedule phase `0..7`, single-mailbox ID reprogramming, `0x6FF` CRC-16 commands
(`START`/`STOP`/`AUTOSTART`/`WATCH_CLEAR`/`WATCH_SLOT`/`WATCH_COMMIT`),
Dynamic Watch validation/rejection/rotation, knock margin latches, EEPROM v2
autostart persistence, and the combined SLE1 ISR.

After an intentional change to `patches/can_telemetry/can-telemetry-profile.toml` or telemetry
assembly sources, regenerate projections and derive SHA-256 locks with:

```sh
uv run kb project patches/can_telemetry/can-telemetry-profile.toml
uv run python -m patches.can_telemetry.can_telemetry_profile
make telemetry-update
make verify-firmware
```


## Artifact inventory

| Artifact | Responsibility |
| --- | --- |
| `can-telemetry-profile.toml` | `kb` projection of v3 wire fields and exact JK08A producer bindings (`kb/field/`) |
| `can_telemetry_profile.py` | validator and generator of the pointer table, `defs/telemetry/can-telemetry-schema.json`, `defs/telemetry/can-telemetry-watch-catalog.json`, `can-telemetry-identity.h`, and the slot table in this document |
| `../../defs/telemetry/can-telemetry-schema.json` | generated ROM-neutral v3 host wire contract |
| `../../defs/telemetry/can-telemetry-watch-catalog.json` | generated on-chip RAM Dynamic Watch catalog and starter presets |
| `can-telemetry-identity.h` | generated protocol version, schema version, frame count, CRC-16, and harness configuration record |
| `can-telemetry-layout.toml` | ROM, RAM, hook, configuration, reserve, and SHA-256 unit lock contract |
| `can-telemetry-*.s` | wrappers, capture, Multi-ID bank builder, `0x6FF` control/Dynamic Watch handler, SLE1 ISR, and generated tables |
| `can-telemetry-payloads.toml` | SHA-locked independently assembled bytes |
| `can_telemetry_locks.py` | unit and composition locks of the layout, derived from the assembled bytes |
| `can_telemetry.py` | fail-closed configuration and mailbox encoding |
| `can_telemetry_compose.py` | deterministic non-flashable composition |
| `can_telemetry_stage.py` | checksum-closing application stage |
| `../build_rom.py` | complete five-runtime image composition (`MS -> LC -> CAN -> RI -> LT`) |
| `../../tools/protocols/can_telemetry.py` | strict v3 Multi-ID and Dynamic Watch decoder |
| `../../tools/logs/trc_to_mlg.py` | PEAK TRC to MLVLG converter (with `.watch.json` sidecar support) |
| `../../tools/nulz_vq_plugin/` | external `nulz.vq` plugin for [`nulz`](https://github.com/nulz-org/studio) providing CAN v3 decoding, Dynamic Watch configuration, Live Tuning, and bundled VQ data packs |
| `../../tools/sh_elf_run/verify_can_telemetry.py` | executable instruction gate |
| `../jk08a-runtime-reservations.toml` | cross-runtime ownership and future budgets |
