# JK08A tuning-observation coverage

## Scope

This specification defines the runtime observation set used to interpret JK08A
calibration behavior. The machine-readable authority is the `signal` entities
of `kb` under `kb/signal/`, which `JK08A.tuning-signals.toml` projects;
`tools/diagnostics/tuning_signal_coverage.py` validates the catalog against the
exact service-0x22 publisher and custom CAN Telemetry v3.

The catalog distinguishes:

1. exact runtime-source evidence;
2. service-0x22 availability;
3. fixed-rate or rotating custom-CAN coverage;
4. equivalent stock-CAN context;
5. quantities that still require firmware instrumentation or external
   measurement.

Service 0x22 is an address and semantic cross-check. Its request-response
transport is not the high-rate logging path.

## Custom CAN v3 Multi-ID core and Dynamic Watch

CAN Telemetry v3 (`protocol_version = 3`, `schema_version = 3`, `schema_crc16 =
0x94E7`) transmits nine staggered DLC-8 core frames on `base_can_id + 0..8`
(`0x6F0..0x6F8`, 51 fields, 72/72 data bytes, zero padding) plus an optional
on-the-fly configurable Dynamic Watch frame on `base_can_id + 9` (`0x6F9`, up
to 4 sub-groups x 7 bytes = 28 bytes of arbitrary on-chip RAM).

The staggered core schedule separates signals by physical bandwidth:

- **97.66 Hz (`0x6F0..0x6F2`, every tick):** `seq8`, Base Fuel Schedule,
  normalized load, APC command, final ignition timing, knock timing state,
  combined MAF, final throttle target channel 0, absolute throttle, cylinder
  fuel-inhibit mask, latched knock count and channel mask, cylinder 1 & 2
  injection pulsewidths, requested-torque flow coordinate `FFFF1980`,
  high-detonation surface state, and Rolling Launch phase.
- **48.83 Hz (`0x6F3..0x6F6`, alternating phases 0 and 1):** bank 1/2 measured
  AFR, commanded Q14 A/F factor, Alpha-N fuel column coordinate `FFFF1170`,
  active map index, minimum knock threshold margins for the four active
  evaluator channels (`ch 1, 2, 4, 6`), intake and exhaust CVTC targets and
  actual positions, live intake CVTC solenoid duty B1/B2, MAF B1/B2 sensor
  voltages, and STFT B1/B2.
- **12.21 Hz (`0x6F7..0x6F8`, phases 3 and 7):** IAT, oil temperature source,
  battery voltage, Rolling Launch abort reason, LTFT B1/B2, and transport
  health (`protocol_version`, `schema_crc16`, `telemetry_status`, overrun and
  TX abort counters, `watch_state`, `cmd_status`).

Stock CAN provides engine speed (`0x180`), 10-bit accelerator pedal (`0x180`),
coolant temperature (`0x551`), vehicle speed (`0x280`), four individual wheel
speeds (`0x284`/`0x285`), steering angle (`0x002`), lateral G and yaw rate
(`0x2A0`), brake pressure (`0x2B4`), VDC status (`0x354`), transmission gear
(`0x174`), selector position (`0x421`), ASCD switches (`0x239`), and dashboard
state (`0x551`). Additional diagnostic or subsystem variables (such as Rolling
Launch regulator internals, bank 1 LTFT summands, secondary TPS, or per-channel
knock diagnostics) are attached on demand via Dynamic Watch presets in
`defs/telemetry/can-telemetry-watch-catalog.json`.

## Closed control-loop coverage

Schema 2 carries the command and feedback sides needed for offline tuning
analysis:

| Control family | Command or target | Feedback or state |
| --- | --- | --- |
| electronic throttle | `FFFF19C6`, `FFFF19B2`, `FFFF28BC`, `FFFF28BE` | APP `FFFF269E/26A2`, primary TPS `FFFF2756/285C`, secondary TPS `FFFF275E/2864` |
| intake CVTC | common target `FFFF2326`, low- and high-resolution duty | actual B1/B2 `FFFF2442/2443` |
| exhaust CVTC | common target `FFFF2327`, high-resolution duty B1/B2 | actual B1/B2 `FFFF2324/2325` |
| fuel correction | Q14 factor, STFT, LTFT, A/F adjustment B1/B2 | front A/F sensor words |
| torque | bounded throttle request and target path | signed torque state `FFFF18CC` |

The airflow, coolant, intake-air, timing, vehicle-speed, and absolute-throttle
units are the ECU's own J1979 Mode 01 declarations, recorded in the
diagnostics note; they describe the firmware model, not a hardware measurement.
Code and ROM constants fix the remaining closed scales: MAF, pedal, and
throttle sensor voltage at `raw / 200 V`, Base Fuel Schedule at
`raw / 2048 ms`, normalized load at `raw * 100 / 128` percent of the Base Fuel
Schedule reference `ROM16[0x9534]`, the injection words at `raw / 100 ms`,
CVTC targets and positions at `raw * 0.5 - 64 degCA`, the intake duty command at
`raw * 39 / 100 percent`, exhaust duty at `raw * 100 / 1024 percent`, fuel and
oil temperature at `raw - 50 degC`, battery voltage at `raw * 0.08 V`, and the
end-of-injection angle at `raw * 2 - 590` degrees after intake TDC of the
injected cylinder, the APC command at `110 - raw` degrees BTDC, the final
channel throttle targets at `raw * 34285 / 1114112` percent of throttle opening
above the learned closed position, which is the J1979 PID 0x11 gradient of
their coordinate table `0x155A0`, and the front A/F sensor words at
`raw / 200 V`. The
command pair `FFFF23B4/23B5` is the scheduler block-copy latch of live duty
pair `FFFF2440/2441`, so the command conversion applies to both pairs. Engine
torque state, the bounded throttle request, the shared throttle target, and
the column coordinates `FFFF1980` and `FFFF1170` are displayed in stored
counts. Their owning meanings retain the hypotheses `x*0.1 Nm`,
`x*0.0008 cm2`, `x*0.00152588 percent`, and `x*0.390625 percent`, with their
origins and unresolved references. The gross torque state is distinct from
the net state; neither 0.1 nor 0.08 Nm/count is selected by the retained road
evidence. Direct map-coordinate equality does not establish a physical
percentage. The A/F adjustment states keep the signed candidate `raw * 0.002`
conversion, marked in the dashboard and MLG schema. Engineering
interpretations require synchronized target validation.

## Remaining semantic gaps

Commanded mixture is the Q14 word `FFFF22E8`: stage `0x5594A` forms it from
target mixture map `0xA9AA`, and `0x4000` is the closed-loop stoichiometric
target. Commanded lambda is `16384 / raw`. The gasoline AFR scale
`1881.6 / (raw / 128)` of the public HR A2L remains a candidate until a
wideband correlation is recorded.

The long-term trim words `FFFF2302` and `FFFF2304` in context tag 2 are the
sums `FUN_00057B26` forms from the selected learned cell and the adjustment
term of each bank, limited or neutralized as
[`JK08A.fuel.md`](../fuel/JK08A.fuel.md#long-term-trim-publication-and-neutralization)
describes. Context tag 0 carries the bank 1 summands, learned cell `FFFF2306`
and adjustment term `FFFF5648`, so offline captures can compare each bank 1
word directly with them. The bank 2 summands `FFFF2308` and `FFFF564A` are not
streamed, so a neutral bank 2 word does not distinguish a neutralized
publication from neutral summands.

The reviewed code and diagnostic layers do not establish a fuel-pressure
source or confirm that this ECU has a pressure sensor represented in software.

Knock margin fields `knock_margin_min_ch1_raw` through
`knock_margin_min_ch6_raw` publish the per-channel minimum of
`threshold - metric` as a signed word in evaluator units, latched by the
mechanism in
[`../../../patches/can_telemetry/can-telemetry.md`](../../../patches/can_telemetry/can-telemetry.md#knock-margin-latches).
A negative value is an evaluation that the stock comparison counts as a knock
event, limited at `-32768`. Context tag 4 publishes the six minimums and
rearms them with `32767`, which stands for an interval without an evaluation
of the channel or a margin of 32767 or more. Every channel is evaluated once
per engine cycle. Stock threshold rows 3 and 5 hold `0xFFFF`, so their
channels publish a value below `32767` only for a metric above 32768, and on
them `32767` does not distinguish an interval without an evaluation. The
metric is the sum of the three largest rises of the window values over the
channel reference and has no physical conversion. The channel index is the
cylinder number of the event that opens the window, which spans 10..60
degrees after compression TDC of the preceding cylinder in firing order; the
combustion event a window observes is not measured
([`JK08A.knock-detection.md`](../ignition/JK08A.knock-detection.md#channel-schedule)). A
tag-4 group that the queue replaces, preempts, or discards before
transmission takes its minimums with it.

The final ignition coordinate and APC command are software values. Neither is
independent feedback of spark delivery relative to the crankshaft. A physical
spark-angle claim requires external crank-referenced measurement.

The six injection words are compensated software calculations, and word `i`
belongs to cylinder `i + 1` by code. Their equality to electrical
injector-open duration is not measured at the injector terminals.

The end-of-injection angle word `FFFF192E` is a firmware coordinate:
`FUN_00056BD0` stores `2 * min(y, 209)` from tables `0x12302` and `0x1230A`,
and `raw * 2` is the delay in crank degrees after the reference tooth of the
scheduled cylinder. The intake-TDC anchor of `-590` degrees rests on the
reference-tooth and cylinder-order analysis in [`JK08A.fuel.md`](../fuel/JK08A.fuel.md);
the mechanical offset between the crank sensor and the signal plate is a
hardware boundary. JK00C, JK00D, JK78C, 1ND, and 1ME3B bind the word their
homologous stage writes and carry the same chain from the tooth-7 reference
with ignition constant `110` to the slot masks, so the anchor holds for them.
For 1ND and 1ME3B the identity of event index and cylinder number rests on the
misfire attribution map, which 1ME3B builds in RAM, because their misfire
metric is not decompiled. Diagnostic word `FFFF162E`
behind DIDs `0x1131`, `0x1132`, `0x1133`, and `0x113D` has no runtime producer
in JK08A, reads zero, and is not streamed.

## Transport boundary

CAN Telemetry v3 uses `protocol_version = 3`, `schema_version = 3`, and
`schema_crc16 = 0x94E7` from the generated
[`../../../patches/can_telemetry/can-telemetry-identity.h`](../../../patches/can_telemetry/can-telemetry-identity.h),
transmitting staggered Multi-ID frames `base + 0..8` (`0x6F0..0x6F8`) and
optional Dynamic Watch `base + 9` (`0x6F9`) through physical mailbox 26 while
receiving unified CRC-16 control commands on `base + 0x0F` (`0x6FF`) through
polled mailbox 31. The base ID range is `0x001..0x6F0`.

Startup streaming persistence is stored in the shared two-copy ping-pong
EEPROM record (`0x0680`/`0x0700`, record version 2) and controlled on `0x6FF`
via `AUTOSTART_ON` (`0301000000004786`) and `AUTOSTART_OFF` (`03000000000066A7`);
`telemetry_status` bits 4 and 5 report the desired and EEPROM-committed state.
`START` (`01000000000032F4`) and `STOP` (`0200000000005796`) override streaming
until reset.

The strict decoder (`tools/protocols/can_telemetry.py`), TRC converter, and
`nulz.vq` telemetry plugin implement v3 exclusively. The SH-2E firmware and
executable gate pass completely; bounded vehicle validation of v3 on
`23710-JK08A` is pending before porting v3 to the relocated non-`7mfk` targets
(`planned`).
