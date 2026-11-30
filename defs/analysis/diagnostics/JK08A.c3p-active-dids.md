# JK08A Active Service 0x22 DID Audit Against Nissan CONSULT-III Plus

## Scope and Ground Truth Basis

This specification records the cross-check of the active Service `0x22`
Data Identifiers (DIDs) of `23710-JK08A` (`sh7058_7mfkavn86`) against
Nissan CONSULT-III Plus (`C3P_V202.10.00`, `family_id = 1` ENGINE).

- **Active DID gating in silicon:** `JK08A` publishes 13 four-byte DID support
  bitmasks (`0x1100`..`0x1620` at ROM `0x00011D89`..`0x00011DB9`). Across the
  276 entries decoded by `tools/diagnostics/sid22_inventory.py`, 109 support
  bits are set: 6 mask pointers and 103 active data DIDs (160 entries have
  support bit `0`).
- **Authoritative C3P gasoline VQ HR profiles:** To prevent diesel or hybrid
  DID collisions, definitions are taken strictly from the matching gasoline VQ
  HR engine variants:
  - `EV_147` (`PR_DiagOnCANSpecA`, dual-bank B1/B2, VVEL-capable, non-diesel)
  - `EV_762` (`PR_DiagOnCANSpecB`, dual-bank B1/B2, Freeze Frame Data `0x14xx`)
  - `EV_516` (`PR_DDL2`, legacy DDL2 monitor coverage)
- **Cross-check of already-named sources:** All 39 active DIDs that already
  pointed to semantic meanings in the repository KB agree with `EV_147`
  formulas, and two existing semantic meanings gain resolved physical units and
  scales (`0x121A` and `0x112E`).

## Refinements to Existing Semantic Meanings

| DID | Slot (`7mfk`) | Source (`7mfk`) | Width | Existing KB meaning | C3P EV | C3P name | Formula | Unit |
|---|---|---|---|---|---|---|---|---|
| `0x112E` | `00022764` | `ffff5690` | 1 | `work_support_idle_adjustment_snapshot` | `EV_147` | `CRRCT IDL RPM` | `x * 12.5` | `rpm` |
| `0x121A` | `00022904` | `ffff1152` | 2 | `signed_surface_secondary_coordinate_base_word` | `EV_147` | `VEHICLE SPEED` | `x / 10` | `km/h` |

## Active Scalar RAM and ROM Sources (Previously Unnamed)

| DID | Slot (`7mfk`) | Source (`7mfk`) | Kind | Width | Stock ROM bytes | C3P EV | C3P name / signal | Formula | Unit |
|---|---|---|---|---|---|---|---|---|---|
| `0x1110` | `000226ec` | `ffff235a` | `ram` | 1 | - | `EV_147` | `PURG VOL C/V` (`_CID_3D_1110H_PURG_VOL_C_2F_V2`) | `x / 2` | `percent` |
| `0x111A` | `00022714` | `ffff118c` | `ram` | 1 | - | `EV_147` | `HO2S2 (B1)` (`_CID_3D_111AH_HO2S2__28_B1_29_`) | `x / 100` | `V` |
| `0x111B` | `00022718` | `ffff118d` | `ram` | 1 | - | `EV_147` | `HO2S2 (B2)` (`_CID_3D_111BH_HO2S2__28_B2_29_`) | `x / 100` | `V` |
| `0x1147` | `000227c8` | `00008ad1` | `tbl` | 1 | `0x58` (`88`) | `EV_147` | `MALPRVL` (idle A/F correction lower limit) | `x` | `percent` |
| `0x1148` | `000227cc` | `00008ad2` | `tbl` | 1 | `0x70` (`112`) | `EV_147` | `MALPRVU` (idle A/F correction upper limit) | `x` | `percent` |
| `0x114E` | `000227e4` | `ffff3a2a` | `ram` | 1 | - | `EV_147` | `A/F S1 HTR(B1)` (`_CID_3D_114EH_A_2F_F_S1_HTR_28_B1_29_`) | `x * 0.4` | `percent` |
| `0x114F` | `000227e8` | `ffff3a2b` | `ram` | 1 | - | `EV_147` | `A/F S1 HTR(B2)` (`_CID_3D_114FH_A_2F_F_S2_HTR_28_B2_29_`) | `x * 0.4` | `percent` |
| `0x1178` | `0002288c` | `ffff2366` | `ram` | 1 | - | `EV_147` | `FAN DUTY` (`_CID_3D_1178H_MFDTY`) | `x` | `percent` |
| `0x1179` | `00022890` | `ffff1f1b` | `ram` | 1 | - | `EV_147` | `AC EVA TEMP` (`_CID_3D_1179H_AC_EVA_TEMP`) | `(x - 90) / 3` | `degC` |
| `0x117A` | `00022894` | `ffff1fa6` | `ram` | 1 | - | `EV_147` | `AC EVA TARGET` (`_CID_3D_117AH_AC_EVA_TARGET`) | `(x - 90) / 3` | `degC` |
| `0x117B` | `00022898` | `ffff2332` | `ram` | 1 | - | `EV_147` | `ALT DUTY` (`_CID_3D_117BH_ALTDUTY`) | `x * 0.5` | `percent` |
| `0x1219` | `00022900` | `ffff1156` | `ram` | 2 | - | `EV_147` | `I/P PULLY SPD` (`_CID_3D_1219H_I_2F_P_PULLY_SPD`) | `x` | `rpm` |
| `0x121B` | `00022908` | `00009548` | `tbl` | 2 | `0x0f41` (`3905` = `1.907 ms`) | `EV_147` | `TPRVL` (`_CID_3D_121BH_MM_TPRVL`) | `x / 2048` | `ms` |
| `0x121C` | `0002290c` | `0000954a` | `tbl` | 2 | `0x164c` (`5708` = `2.787 ms`) | `EV_147` | `TPRVU` (`_CID_3D_121CH_MM_TPRVU`) | `x / 2048` | `ms` |
| `0x1221` | `00022920` | `0000958e` | `tbl` | 2 | `0x00a9` (`169` = `0.845 V`) | `EV_147` | `USRVL` (`_CID_3D_1221H_MM_USRVL`) | `x / 200` | `V` |
| `0x1222` | `00022924` | `00009590` | `tbl` | 2 | `0x00c7` (`199` = `0.995 V`) | `EV_147` | `USRVU` (`_CID_3D_1222H_MM_USRVU`) | `x / 200` | `V` |
| `0x1223` | `00022928` | `ffff1006` | `ram` | 2 | - | `EV_147` | `AC PRESS SEN` (`_CID_3D_1223H_AC_PRESS_SEN`) | `x / 200` | `V` |
| `0x122A` | `00022944` | `ffff3544` | `ram` | 2 | - | `EV_147` | `VHCL SPEED SE` (`_CID_3D_122AH_VHCL_SPEED_SE`) | `x * 0.05625` | `km/h` |
| `0x1246` | `000229b4` | `ffff1128` | `ram` | 2 | - | `EV_147` | `BAT CUR SEN` (`_CID_3D_1246H_BAT_CUR_SEN`) | `x * 5` | `mV` |

## Active Status Bitfield DIDs (`0x1302`..`0x1313`)

Each status DID returns two bytes: the runtime status byte (`src0`) and its
enablement/support mask byte (`src1`). The active bits on `JK08A` are fixed by
the ROM mask bytes in `0x00011E41`..`0x00011E44` and `0x00011A36`..`0x00011A3C`:

| DID | Status RAM (`7mfk`) | Mask ROM (`7mfk`) | Mask value | Active `JK08A` bits (`EV_147`) |
|---|---|---|---|---|
| `0x1302` | `ffff3342` (`did_1302_first_status_byte`) | `00011e41` | `0x3F` | bit5 `LOAD SIGNAL`, bit4 `AIR COND SIG`, bit3 `PW/ST SIGNAL`, bit2 `P/N POSI SW`, bit1..0 switches |
| `0x1303` | `ffff3343` | `00011e42` | `0x30` | bit5 `HO2S2 MNTR(B1)`, bit4 `HO2S2 MNTR(B2)` |
| `0x1304` | `ffff3344` | `00011e43` | `0x90` | bit7 `IGNITION SW`, bit4 `HEATER FAN SW` |
| `0x1305` | `ffff3345` | `00011e44` | `0x44` | bit6 `IDL A/V LEARN`, bit2 `BRAKE SW` |
| `0x1307` | `ffff2c53` | `00011a36` | `0x42` | bit6 `AIR COND RLY`, bit1 output flag |
| `0x1308` | `ffff2c54` | `00011a37` | `0x08` | bit3 `FUEL PUMP RLY` |
| `0x130A` | `ffff2c56` (`throttle_relay_did_130a_status_byte`) | `00011a39` | `0x10` | bit4 `THRTL RELAY` |
| `0x130B` | `ffff2c57` (`rear_oxygen_heater_did_130b_status_byte`) | `00011a3a` | `0x03` | bit1 `HO2S2 HTR (B1)`, bit0 `HO2S2 HTR (B2)` |
| `0x1311` | `ffff2c58` (`did_1311_runtime_status_byte`) | `00011a3b` | `0x18` | bit4 output flag, bit3 `EXH V/T LEARN` |
| `0x1313` | `ffff2c59` | `00011a3c` | `0x08` | bit3 `ALT DUTY SIG` |

## Active Freeze Frame Data DIDs (`0x1401`..`0x141D`, `EV_762`)

All 17 active Freeze Frame Data (FFD) slots read contiguous 1-byte snapshots in
`0xFFFF56D8`..`0xFFFF56EA` (cleared by `diagnostic_state_reset` `0x00080b54`):

| DID | RAM (`7mfk`) | C3P `EV_762` name / signal | Formula | Unit |
|---|---|---|---|---|
| `0x1401` | `ffff56e2` | `_FFD_NG_code_Higher_order_byte` | `x` | `raw` |
| `0x1402` | `ffff56e3` | `_FFD_NG_code_lower_order_byte` | `x` | `raw` |
| `0x1403` | `ffff56de` | `FUEL SYS-B1` (`_FFD_Fuel_system_status__bank1_`) | `x` | `raw` |
| `0x1404` | `ffff56df` | `FUEL SYS-B2` (`_FFD_Fuel_system_status__bank2_`) | `x` | `raw` |
| `0x1406` | `ffff56e9` | `COOLANT TEMP` (`_FFD_water_temperature`) | `x - 40` | `degC` |
| `0x1407` | `ffff56e0` | `L-FUEL TRM-B1` (`_FFD_KBLRC__bank1_`) | `x * 100 / 128` | `percent` |
| `0x1408` | `ffff56e1` | `L-FUEL TRM-B2` (`_FFD_KBLRC__bank2_`) | `x * 100 / 128` | `percent` |
| `0x1409` | `ffff56d8` | `S-FUEL TRM-B1` (`_FFD_ALPHA__bank1_`) | `x * 100 / 128` | `percent` |
| `0x140A` | `ffff56d9` | `S-FUEL TRM-B2` (`_FFD_ALPHA__bank2_`) | `x * 100 / 128` | `percent` |
| `0x140B` | `ffff56e4` | `ENGINE SPEED` high byte (`_FFD_engine_speed_higher_order_byte`) | `x * 64` | `rpm` |
| `0x140C` | `ffff56e5` | `ENGINE SPEED` low byte (`_FFD_engine_speed_lower_order_byte`) | `x * 0.25` | `rpm` |
| `0x140D` | `ffff56ea` | `VEHICL SPEED` (`_FFD_Vehicle_speed`) | `x` | `km/h` |
| `0x140F` | `ffff56e8` | `ABSOL TH-P/S` (`_FFD_throttle_valve_opening`) | `x * 0.35` | `percent` |
| `0x1410` | `ffff56e7` | `B/FUEL SCHDL` high byte (`_FFD_TP__Higher_order_byte_`) | `x * 0.125` | `ms` |
| `0x1411` | `ffff56e6` | `INT/A TEMP SE` (`_FFD_Intake_air_temperature`) | `x - 50` | `degC` |
| `0x141C` | `ffff56dc` | `_FFD_identification_code_higher_order_byte` | `x` | `raw` |
| `0x141D` | `ffff56dd` | `_FFD_identification_code_lower_order_byte` | `x` | `raw` |

## Active Dual-Bank AN1 Multiplexed ADC Voltage DIDs (`0x1159`, `0x115A`)

Both `0x1159` and `0x115A` are enabled in the `0x1140` support bitmask on
`JK08A`, absent from `EV_147`/`EV_762`/`EV_516` (other EV variants assign
unrelated diesel/alternator/battery-temperature meanings). In `JK08A` L0 code,
both bytes are published solely for diagnostics by `0x0003c80c`:

- `cyclic_adc_mux_scan_update` (`0x000280d8`) scans external 3-bit MUX phases
  `0..7` on `ADDR0` (`AN0`, `0xfffff800`) and `ADDR1` (`AN1`, `0xfffff802`):
  - Phase 6 stores `AN0 >> 6` into `0xffff1d76` (copied by `0x0003c67c` and
    scaled with `>> 1` by `0x0003c6b4(0)` to `HO2S2 (B1)` `0xffff118c`,
    DID `0x111A`, `x / 100 V`) and stores `AN1 >> 6` into `0xffff1d72`.
  - Phase 7 stores `AN0 >> 6` into `0xffff1d78` (gated by
    `(*0x00008b2a & 4) == 0` -> `HO2S2 (B2)` `0xffff118d`, DID `0x111B`) and
    stores `AN1 >> 6` into `0xffff1d74`.
- `0x0003c80c` applies the exact same Q1.15 trim guard (`0x00067188`) and
  scaler (`0x000671d8`) used by `0x0003c6b4` to `0xffff1d72` (Bank 1) and,
  under the same `(*0x00008b2a & 4) == 0` Bank-2 gate, to `0xffff1d74`
  (Bank 2), shifting right by 2 (`>> 2`, clamping at `0xFF`). Because `>> 1`
  through `0x000671d8` yields `0.01 V/count` (`x / 100 V`), `>> 2` yields
  `0.02 V/count` (`x / 50 V`, `0..5.10 V`).

| DID | Slot (`7mfk`) | RAM (`7mfk`) | Width | Writer (`7mfk`) | ADC source (`7mfk`) | Formula | Unit |
|---|---|---|---|---|---|---|---|
| `0x1159` | `00022810` | `ffff2826` | 1 | `0003c80c` | `ffff1d72` (`ADDR1` mux phase 6) | `x / 50` | `V` |
| `0x115A` | `00022814` | `ffff2827` | 1 | `0003c80c` | `ffff1d74` (`ADDR1` mux phase 7, gated by `ROM8[0x8b2a] & 4 == 0`) | `x / 50` | `V` |

## Active CAN Communication Diagnostic Support Monitor DIDs (`0x1601`..`0x162B`)

All 15 active `0x16xx` data DIDs implement Nissan's `CAN DIAG SUPPORT MNTR`
table (named in `EV_516` `MM_KWPECCS_16_xx_0` and exported as hex bytes
`_DATA_62_16xx_1` in `EV_147`). Each runtime byte encodes per-node CAN
communication status (`0x00` = OK, `0x01..0x3F` = past fault counter via
`x & 0x3F`, `0x80` = current NG fault, `0xFF` = UNKWN). Four active slots
point to fixed program-ROM constants (`0x00022bac`..`0x00022baf`), where
`0x00022baf` (`0xFF`) is the shared `UNKWN` sentinel referenced by `0x1603`
(`BUSOFF DIAG`) and 47 unsupported `0x16xx` slots.

| DID | Slot (`7mfk`) | Source (`7mfk`) | Kind | ROM byte | C3P `EV_516` / `EV_147` name | Meaning |
|---|---|---|---|---|---|---|
| `0x1601` | `00022bb4` | `00022bae` | `const` | `0x52` (`'R'`) | `_DATA_62_1601_1` | CAN diag spec byte 1 |
| `0x1602` | `00022bb8` | `00022bad` | `const` | `0x46` (`'F'`) | `_DATA_62_1602_1` | CAN diag spec byte 2 |
| `0x1603` | `00022bbc` | `00022baf` | `const` | `0xFF` | `BUSOFF DIAG` (`MM_KWPECCS_16_03_0`) | Shared `0xFF` UNKWN sentinel |
| `0x1604` | `00022bc0` | `ffff565d` | `ram` | - | `TRANSMIT DIAG` (`MM_KWPECCS_16_04_0`) | CAN transmit diagnostic counter/status |
| `0x1605` | `00022bc4` | `00022bac` | `const` | `0x00` | `_DATA_62_1605_1` | CAN diag reserved zero constant |
| `0x1606` | `00022bc8` | `ffff565f` | `ram` | - | `VDC/TCS/ABS` (`MM_KWPECCS_16_06_0`) | CAN RX diag status from VDC/TCS/ABS |
| `0x1607` | `00022bcc` | `ffff565c` | `ram` | - | `METER/M&A` (`MM_KWPECCS_16_07_0`) | CAN RX diag status from Meter / M&A |
| `0x1608` | `00022bd0` | `ffff5657` | `ram` | - | `BCM/SEC` (`MM_KWPECCS_16_08_0`) | CAN RX diag status from BCM / SEC |
| `0x160B` | `00022bdc` | `ffff5655` | `ram` | - | `ICC/ADAS` (`MM_KWPECCS_16_0B_0`) | CAN RX diag status from ICC / ADAS |
| `0x160C` | `00022be0` | `ffff565a` | `ram` | - | `HVAC` (`MM_KWPECCS_16_0C_0`) | CAN RX diag status from HVAC |
| `0x160D` | `00022be4` | `ffff5656` | `ram` | - | `TCM` (`MM_KWPECCS_16_0D_0`) | CAN RX diag status from TCM |
| `0x1616` | `00022c08` | `ffff5658` | `ram` | - | `EPS` (`MM_KWPECCS_16_16_0`) | CAN RX diag status from EPS |
| `0x1618` | `00022c10` | `ffff565e` | `ram` | - | `IPDM E/R` (`MM_KWPECCS_16_18_0`) | CAN RX diag status from IPDM E/R |
| `0x1623` | `00022c3c` | `ffff565b` | `ram` | - | `e4WD` (`MM_KWPECCS_16_23_0`) | CAN RX diag status from e4WD |
| `0x162B` | `00022c5c` | `ffff5659` | `ram` | - | `AWD/4WD` (`MM_KWPECCS_16_2B_0`) | CAN RX diag status from AWD/4WD |
