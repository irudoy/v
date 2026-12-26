# 34-Layout Hitachi SH7058/SH7059 CAN Diagnostic Service Procedures (`0x30`, `0x31`/`0x32`, `0x3B`, `0x2C`, `0x22`)

This specification documents the CAN ISO-TP (`0x7E0` / `0x7E8`) Application
diagnostic service architecture, support bitmaps, preconditions, conflict rules,
and VIN write checksum verified across all 34 registered Hitachi SH7058 and
SH7059 VQ HR/VHR layouts (188 stock ROM images) and cross-referenced against
CONSULT-III Plus V202 `.Obj` / ODX `INT_*.Obj` / `ATWS_GUI_File/*.dat` data.

Primary implementation and test owners:

- CAN protocol helpers, 72-DID catalog, and multi-layout watch catalog:
  `tools/nulz_vq_plugin/protocols_ncs.py`,
  `tools/nulz_vq_plugin/protocols_ncs_dids.py`,
  `tools/nulz_vq_plugin/protocols_ncs_services.py`,
  `tools/nulz_vq_plugin/watch_catalog.py`
- CRC-16/X-25 VIN encoder/verifier: `tools/protocols/crc16.py`
- Stateful ECU simulator: `tools/hitachi_flasher/simulator_app_diag.py`
- Structural C3P parser: `tools/_consult_kb_obj.py`, `tools/consult_kb.py`

## Universal CAN Application Invariants (34 / 34 Layouts)

Across all 34 canonical layouts and all 188 scanned stock ROMs:

- **Mapped CAN dynamic LID service:** `t_lo[0x2C] = 0x09` (dynamic LIDs
  `0xE0..0xEF`, max 62 bytes total, max 99 bytes per request, chaining via
  mode `0x01`, common DIDs `0x11/0x12/0x13/0x15` via mode `0x02`, RAM spans via
  mode `0x03`, clear via exact 2-byte `2C <lid> 04`, read via exact 2-byte
  `21 <lid>`).
- **Unmapped legacy K-Line services on CAN:** `t_hi[0xAC - 0x80] = 0xFF` and
  `t_lo[0x33] = 0xFF` (both return NRC `0x11` on CAN; only `0xA0` is mapped in
  `t_hi[0x80..0xBF]`). Routine status polling on CAN uses `31 <RID> 01`.
- **Session gating & S3 timeout:** `0x12`, `0x17`, `0x22`, `0x2C`, `0x30`,
  `0x31`, `0x32`, and `0x3B` require after-sales session `0x10 0xC0` (wrong
  session returns NRC `0x80`). `0x14` and `0x23` accept `0xC0` or `0xFB`.
  `0x3E` accepts strictly `3E 01` (response `7E`) or `3E 02` (suppress).
  S3 timeout is 5.0 s (Gen1: `488 * 10.24 ms = 4.997 s`; Gen2:
  `4883 * 1.024 ms = 5.000 s`); expiration or `10 81` invokes full output and
  work-support reset (`JK08A:0x0002E81A`).
- **Gen1 vs Gen2 CAN App & Bootloader:**
  - **Gen1** (18 layouts: `7mfk`, `jl20a`, `jk00c`, `jk00d`, `1ba0a`, `1bf0a`,
    `1ca4a`, `1cj0c`, `1cj1b`, `1nb0a`, `jk71b`, `jk75c`, `jk78c`, `1mb6a`,
    `1bu4a`, `1me3b`, `1mh2a`, `1nd`): 5 App sessions
    (`0x81`, `0xC0`, `0x85`, `0xFA`, `0xFB`), Gen1 bootloader (`0x4E78` SH7058
    / `0x4E84` SH7059).
  - **Gen2** (16 layouts: `1nf2d`, `1nh0c`, `1nh0d`, `1ek7a`, `1my2a`, `1nk6a`,
    `1pn5a`, `1ww3b`, `3wj0c`, `6ga0b`, `6gc0b`, `6ge0c`, `6gg0c`, `6wa0b`,
    `ey00e`, `jl26b`): adds 6th session `0xDA` (flag bit `0x8000`, bootloader
    `31 A2`), shifts session flag bits right by 1 bit, Gen2 bootloader
    (`0x4C0C`).
- **NATS authorization gate:** enabled (`= 1`) in 188 / 188 stock ROMs. Without
  NATS authorization (bench without BCM/key), the ECU returns NRC `0x22` on all
  `0x30` (including bitmaps `30 00/20/40/60`), all `0x3B` (including `3B 00`),
  `0x2C`, and `0x31` RID `>= 0x02` (`31 00` and `31 01` INIECU bypass NATS).
- **Calibration-resident bitmaps:** `bm30`, `bm31` (`bm32_ptr == bm31_ptr`), and
  `bm3b` reside in calibration flash (`0x008200..0x020000`), not shared code.
  Exact-code siblings frequently differ by transmission, market, chassis, and
  cruise control option; runtime discovery must always query live ECU bitmaps.

## SID `0x30` – Active Tests (`InputOutputControlByLocalIdentifier`)

- **Wire format:** bitmap query `30 <00|20|40|60>` -> `70 <base> <4B MSB-first>`
  (bit 0 of byte 3 indicates continuation bank); short-term control
  `30 <LID> 20 <u8>` (LID `0x01..0x60`) or `30 <LID> 20 <u16_be>` (LID
  `0x61..0x80`) -> `70 <LID> 01`; status `30 <LID> 01` -> `70 <LID> <01|11>`;
  return control to ECU `30 <LID> 11` -> `70 <LID> 11`.
- **Dispatch table sizes (`disp30`):** 51 (`jk71b`/`jk75c`/`jk78c`: no `0x1D`
  EXH VTC, no `0x28` FPCM), 52 (early VQ25/35HR with `0x1D`, no `0x28`; SH7059
  VQ37VHR without `0x1D`, with `0x28`), or 53 (facelift SH705828N
  `1mb6a`/`1nf2d`/`1nh0c`/`1nh0d` with both `0x1D` and `0x28`).
- **Destructive mutual-exclusion conflict matrix (identical 32-byte table across
  34 / 34 layouts, e.g. `JK08A:0x022DE8`, `1EK7A:0x02331C`):**
  - **Group 1 concurrent allowlist (13 exact IOLIDs):** `0x05`, `0x06`, `0x0C`
    (Power Balance), `0x0D`, `0x0E`, `0x0F`, `0x2B`, `0x33`, `0x34`, `0x41`,
    `0x42`, `0x61`, `0x62`. Group 1 LIDs may run concurrently only with other
    Group 1 LIDs.
  - **Group 0 (all other IOLIDs, including `0x01`, `0x02`, `0x03`, `0x09`,
    `0x19`, `0x1D`, `0x22`, `0x2D`, `0x35`, `0x36`, `0x3A`, `0x4E`, `0x4F`,
    `0x63`):** strict single-slot. Launching any conflicting IOLID returns NRC
    `0x22` AND immediately invokes `service_30_output_control_state_reset`
    (`JK08A:0x0002E76E`), resetting ALL currently active `0x30` outputs.

| IOLID | C3P / ESM Name | Payload & Units | Clamp / Preconditions | Scope |
|---|---|---|---|---|
| `0x01` | `ENG COOLANT TEMP` | `u8`, `x - 50` degC | Full u8 range | 34 / 34 |
| `0x02` | `FUEL INJECTION` | `u8`, `x - 100` % | Clamped `[75..125]` (`-25%..+25%`), inhibits LTFT | 34 / 34 |
| `0x03` | `IGNITION TIMING` | `s8`, deg | Clamped `[-10..0]` deg (retard only) | 34 / 34 |
| `0x09` | `PURG VOL CONT/V` | `u8 * 0.5` % | `0..100%`, DTC chain gated, inhibits CL/LTFT | 34 / 34 |
| `0x0C` | `POWER BALANCE` | `u8` bitmask | Bits `0..5` inhibit Cyl `1..6` injectors (Group 1) | 34 / 34 |
| `0x19` | `INT/V TIM` | `s8`, degCA | Clamped `[-20..+20]`, VSS `<= 4` km/h, ECT `[60..120]` degC | 34 / 34 |
| `0x1D` | `EXH/V TIM` | `s8`, degCA | Clamped `[-20..+20]` | 14 HR only (absent on 20 VQ37VHR) |
| `0x2D` | `FUEL PUMP RELAY` / `FUEL PRESSURE RELEASE` | `u8` (`0`=OFF, `1`=ON) | Stops fuel pump for fuel-rail depressurization | 34 / 34 |
| `0x36` | `VENT CONTROL/V` / `EVAP SYSTEM CLOSE` | `u8` (`0`/`1`) | Advertised on USDM EVAP calibrations (hidden in dispatch on non-USDM) | USDM siblings |
| `0x3A` | `HO2S2 HEATER` | `u8` (`0`=OFF, `1`=ON) | Rear O2 heater drive | 34 / 34 |
| `0x4E` | `COOLING FAN` (`MFDTY`) | `u8`, `0..100` % | Clamped `<= 100` (`1%/cnt`) | 34 / 34 |
| `0x4F` | `ALTERNATOR DUTY` | `u8 * 0.5` % | Clamped `<= 200` (`100%`); dropped on 2011+ USDM 370Z | Most layouts (off on 370Z) |
| `0x63` | `QSISC` (Idle Air Offset) | `u16_be` (5-byte PDU) | Advertised on early SH7058 ASCD (`1BF0A`, `7mfk`, `jk00c/d`, `jk71b/75c/78c`, `1ba0a`, `1nb0a`, `jl20a`); cleared on ICC (`1BF2A`) and SH7059 | Early SH7058 ASCD |

## SID `0x31` / `0x32` – Core Work Support Routines (`StartRoutine` / `StopRoutine`)

Most CONSULT-III Plus Work Support procedures execute over SID `0x31`/`0x32`
rather than `0x3B`:

- **Wire format:** bitmap `31 00` / `32 00` -> `71 00 <4B>` / `72 00 <4B>`;
  start `31 <RID> 00 [params]` -> `71 <RID> 01`; poll `31 <RID> 01` ->
  `71 <RID> <01=in_progress | 02=complete | 04=aborted>`; stop `32 <RID> 00` ->
  `72 <RID> 00` (NRC `0x23` while stopping; concurrent second routine returns
  NRC `0x21`).
- **RID `0x04` cannot be inferred solely from Gen1 vs Gen2:** `1mb6a` and
  `1mh2a` are Gen1 yet advertise RID `0x04`, while `1ww3b` is Gen2 yet clears
  RID `0x04`. Always read `31 00`.

| RID | C3P Op | Name | Silicon Behavior & Preconditions | Support Across 34 Layouts / 188 ROMs |
|---|---|---|---|---|
| `0x01` | `INIECU` | NATS / ECM Init | Takes 2-byte param (`31 01 00 <u16>`); bypasses NATS gate | 34 / 34 |
| `0x03` / `0x07` | `RTASC` / `RTASCP` | `IDLE AIR VOL LEARN` (IAVL) | Shared FSM (`JK08A:0x0538FC`): ECT `[70..100]` degC, VBatt `>= 12.88 V`, RPM `target +- 50`, VSS `0`, Fan `0%`, P/N, CTP learned, no electrical/AC load, no conflicting `0x30` | 34 / 34 |
| `0x04` | `WSRB04` | `CLSD THL POS LEARN` | Dual-bank ETC TPS1/TPS2 closed-throttle relearn (`1EK7A:0x112EC0` clears `0xFFFED1AC &= 0xFC`, `0xFFFEDEC3 &= 0xFB`; `1NH0C:0x0B3E44` clears `0xFFFF57C0 &= 0xFC`, `0xFFFF60DA &= 0xBF`). On older Gen1 where unadvertised (`JK08A:0x0AA400`), RID `0x04` is a 50-step EEPROM test FSM | Advertised on 15 Gen2 + Gen1 `1mb6a`/`1mh2a` |
| `0x05` | – | EDR / Hidden Freeze-Frame Erase | Erases EEPROM EDR block (`JK08A:0x0A8A5A`, `1EK7A:0x1109A2`) | 34 / 34 |
| `0x06` | – | `SELF-LEARNING CONT` | Resets A/F LTFT adaptation (`JK08A:0x057900`) | 34 / 34 |
| `0x0C` | – | `EXH V/T CONTROL LEARN` | Resets exhaust CVTC adaptive words (`JK08A:0xFFFF4838/3C`) | 14 HR only (absent on VQ37VHR) |
| `0x0F` | – | `VVEL POS SEN ADJ PREP` | Sets 50-tick timer and VVEL sub-controller CAN TX command bit (`1EK7A:0x00145468`) | 20 VQ37VHR only |
| `0x10` | `WSRB10` | `M/T NEUTRAL POS LEARN` | 6MT SyncRev Match dual-channel hall sensor 10-sample trimmed-mean calibration (`1EK7A:0x000BE3CC`), writes value + `~value` to EEPROM RAM pairs (`0xFFFED5BD..BE`, `0xFFFED5AD..AE`) | 6MT SyncRev 370Z siblings (`bm31 = be038000`) |
| `0x11` | `DC057_2` / `DC505` | `PURG FLOW P0441` | Resets EVAP P0441 diagnostic monitor state block (`1EK7A:0x00116CE8`, `1NH0C:0x000B703E`) | All 2011–2018 USDM SH7059 siblings (`bm31` bit 17) |
| `0x14` | `W014_S` | Extended Routine (`rid_max=21`) | Expanded dispatch table (`rid_max=21`) on late 2016–2018 370Z | `6gc0b`, `6ge0c`, `6gg0c` |

## SID `0x3B` – Write Work Support & VIN Registration (`WriteDataByLocalIdentifier`)

- **Bitmap banks:** early/mid layouts expose 1 bank (`3B 00 -> C0 00 00 00`:
  LID `0x01`, `0x02`). 2014–2018 USDM SH7059 layouts (`3wj0c`, `6ga0b`, `6gc0b`,
  `6ge0c`, `6gg0c`, `6wa0b`) expand `0x3B` to 4 banks (`0x00`, `0x20`, `0x40`,
  `0x60`) adding Bank 3 LID `0x63` (`WS215`, 5-byte PDU `3B 63 <u16_be> <ctrl>`).
- **Control byte (`0x01..0x03`, `0x63`):** `0x00` = Apply (volatile RAM),
  `0x55` = Store (commit to EEPROM), `0xFF` = Finish / Clear (bypasses
  precondition status byte). Precondition failures normalize to NRC `0x22`;
  EEPROM read failure returns NRC `0x87`.
- **LID `0x01` (`TARGET IGN TIM ADJ`):** signed `int8`, clamped `[-5..0]` deg
  (retard only), active at `1200..3000` RPM, ECT `>= 60` degC; EEPROM record `0x74`.
- **LID `0x02` (`TARGET IDLE RPM ADJ`):** unsigned `u8`, clamped `[0..20]`
  counts * `12.5 RPM` = `0..+250 RPM` (raise only); EEPROM record `0x74`.
- **LID `0x03` (unadvertised MAF trim):** present in dispatch on 34 / 34,
  disabled in stock calibrations; EEPROM record `0x7E`.
- **LID `0x81` (`VIN REGISTRATION`, unadvertised):** 21-byte PDU
  `3B 81 <17B uppercase ASCII VIN> <crc_lo> <crc_hi>` -> `7B 81`.
  - **ECU silicon behavior:** zero CRC verification; copies all 19 bytes
    verbatim to EEPROM-backed RAM (`JK08A`: `0xFFFF5564..74` + `0xFFFF47F4..F5`,
    EEPROM records `0xE0..0xE8` + `0xF3`; `1EK7A`: `0xFFFED9E8..F8` +
    `0xFFFEC44A..4B` with write-guard `0xFFFEADB2 = 0xAA`). `21 81` returns
    `61 81` + 19 bytes verbatim; OBD `09 02` returns the 17-byte ASCII VIN.
  - **Host CRC-16 algorithm (verified from C3P `PluginScrManeger.dll` and
    `CommonData.dll`):** **CRC-16/X-25** (poly `0x1021` reflected `0x8408`,
    init `0xFFFF`, RefIn=True, RefOut=True, XorOut=`0xFFFF`, check
    `crc16_x25(b"123456789") == 0x906E`), computed over the 17 ASCII VIN bytes
    only (excluding `3B 81`) and appended **little-endian** (`[crc & 0xFF, crc >> 8]`,
    e.g. `6E 90`). Distinct from `crc16_ccitt_false` (`0x29B1`) used by CAN
    Telemetry v3 and Live Tuning.

## SID `0x22` – Verified 72-DID Catalog, Exclusions & Unadvertised Probes

- **Catalog (`tools/nulz_vq_plugin/protocols_ncs_dids.py`):** 72 silicon-verified
  `UdsDidSpec`s across `0x11xx` and `0x12xx` (16 core + 31 Tier-1 universal +
  13 Tier-2 engine-family HR/VHR + 12 Tier-3 trim/market/Work-Support offsets).
- **Mandatory exclusions (`NISSAN_NCS_EXCLUDED_DIDS`):** `0x1231`, `0x1232`,
  `0x1233` (return a 6-byte VVEL controller ID string `'V' + 5B` on SH7059 CAN,
  not numeric telemetry) and `0x1159`, `0x115A` (unverified ADC-mux scaling).
- **Unadvertised direct-probe overrides (`NISSAN_NCS_UNADVERTISED_PROBE_OVERRIDES`):**
  `0x1166` (`exhaust_cvtc_target`, clear in 34 / 34 bitmaps yet populated on
  14 / 14 HR when `0x1164`/`0x1165` are advertised) and `0x1209` (`maf_total`),
  `0x1117` (`calculated_load`), `0x1203` (`mil_distance`) (clear in JDM
  `7mfk`/`jk00c`/`jk00d` bitmaps yet populated in RAM).

## Cross-Repository Studio Contract Boundary

All silicon specifications, C3P structural `.Obj`/ODX/`ATWS` parsers, 2013 G37
ESM fixes, CRC-16/X-25 VIN framing, 72-DID catalog, 9-layout `0x2C` watch
catalog, `0x30`/`0x31`/`0x32`/`0x3B` session protocol helpers, keepalive/cleanup
guards, and stateful `HitachiEcuSimulator` App coverage live in `nulz-org/vq`.
Interactive GUI procedure runners, declarative `ActiveTest`/`WorkSupport`
procedure providers in `PluginContext`, and per-target `DtcDescriptionCatalog`
disambiguation (`P1815` ECM vs TCM) depend on a `nulz-studio-sdk` Plugin API
v1.1 extension in `nulz-org/studio`.
