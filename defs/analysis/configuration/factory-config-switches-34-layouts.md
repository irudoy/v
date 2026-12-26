# 34-Layout Factory Configuration Option Bytes and Switch Publication Policy

This specification documents the factory configuration option bytes verified
across all 34 registered Hitachi SH7058 and SH7059 VQ HR/VHR firmware layouts
(187 active stock ROMs, zero CAN mailbox discrepancies).

Machine-owned data and validation:

- Option-byte addresses and safe `BitwiseSwitch` definitions:
  `defs/registries/factory-config-switches.toml`
- Validator and generator: `tools/mapkit/factory_switches.py`
- KB constants: `developer_immobilizer_flag/const`,
  `ascd_and_torque_control_option_flags/const`,
  `vehicle_global_feature_option_flags/const`,
  `drivetrain_vdc_and_etc_option_flags/const`,
  `obd_monitor_config_flags/const`,
  `can_body_and_electrical_option_flags/const`,
  `asl_option_flags/const`,
  `syncrev_option_flags/const`,
  `bank_base_ltft_config/tbl`,
  `knock_selector_config/tbl`

## Classification Across All 34 Layouts (187 Active ROMs)

| Option Family | Coverage | Stock Distribution (187 ROMs) | Editor Publication | Safety Constraint |
| --- | --- | --- | --- | --- |
| **Developer Immobilizer** (`developer_immobilizer_flag`) | 34/34 | `0x01`: 187 | Full-byte `Switch` (`01`/`00`) | 11 bit-0 reads on SH7058, 13 on SH7059, 0 non-bit-0 reads |
| **Cruise Control Switch** (`ascd_and_torque_control_option_flags`) | 34/34 | `0x00`: 9, `0x49`: 127, `0x2B`: 2, `0x3B`: 49 | 4-state `Switch` (`00`/`49`/`2B`/`3B`) | All 8 bits belong to ASCD/ICC logic; full live ASCD<->ICC cruise conversion requires multi-byte preset (CAN `0x2B0`/`0x239`, DTC grp `0x28`, companion bytes) |
| **OBD / Emissions Monitor** (`obd_monitor_config_flags`) | 34/34 | `0xAE`: USDM CARB, `0x2A`: EOBD/RUS/JDM, `0x28`: Early JDM | `BitwiseSwitch` bits `[7, 2, 1]` ONLY | Bits `0` (IUMPR/reset), `3` (misfire), `5` (Mode 06/09 IPT), `6` (closed-loop) are locked and preserved untouched |
| **LTFT in Open Loop** (`bank_base_ltft_config`) | 34/34 | `bit1=0`: 7 early ROMs, `bit1=1`: 180 ROMs | `BitwiseSwitch` bit `1` ONLY | Shared fueling byte; all other bits preserved untouched |
| **Knock Sensor Bank Config** (`knock_selector_config`) | 34/34 | `bit3=0`: 9 VQ25HR, `bit3=1`: 178 VQ35HR/VQ37VHR | `BitwiseSwitch` bit `3` ONLY | Shared knock byte (`7mfk` mixed: `JK00A=0x8A`, `JK03A/B/JK08A=0x82`) |
| **AT/MT Master** (`vehicle_global_feature_option_flags`) | 34/34 | `0x18` AT: 140 (13 5AT `0x177` DLC=6 + 127 7AT DLC=8), `0x80` MT: 47 | `multi_byte_preset_only` (not standalone) | Shares bits `0..2` with MAF/LTFT/timing logic; swap couples 8-9 option bytes, 4 TCM RX CAN mailboxes (`0x174/176/177/560 -> 0x05`), 8 DTC groups, and ~380 calibrations. Calibration-only swap is proven across 10 SH7059 exact-code families; SH7058 (`7mfk`, no MT sibling) requires bench/simulator verification for PH4 neutral switch (`P0850`) and starter interlock. Never clear `7mfk:0x8B2A` (`dual_bank_catalyst_o2_option_flags`). |
| **2WD/4WD + VDC** (`drivetrain_vdc_and_etc_option_flags`) | 34/34 | `0x00` 2WD no-VDC: 2, `0x23` 2WD+VDC: 141, `0x63` 4WD+VDC: 44 | `multi_byte_preset_only` | Couples CAN RX `0x1A5`/`0x5C5` and ~18 torque/transfer-case tables; on SH7058 only, bit 7 has 5 ETC/rev-limit reads. Companion SH7059 byte `vdc-4` (`0x8AEB`) has zero code readers of bit 2 (4 reads of bit 6 only). |
| **Adjustable Speed Limiter** (`asl_option_flags`) | 21/34 (17 SH7059 + 4 facelift SH705828N) | `0x00` OFF: 145, `0xA1`/`0xAB` ON: 20 | `multi_byte_preset_only` | Coupled 100% with companion byte `v-10` (`{0x01,0x06,0x07}` vs `0x00`; 7 chained bit reads). |
| **SynchroRev Match** (`syncrev_option_flags`) | 17/34 (all SH7059) | `0xC9` ON: 16 ROMs across 8 families | `multi_byte_preset_only` | Couples `v-15` (shares MT clutch bits 7/6), `prim+2` bit 0, 3 CAN slots (`TX 0x421`, `RX 0x284/0x5C5`), DTC group `0x58`, and ~18 rev-match scalars. |
| **Body CAN & Electrical** (`can_body_and_electrical_option_flags`) | 34/34 | `0x0B` Z34 USDM, `0x0F` G37/JDM, `0x3F` Y51/IPDM | `multi_byte_preset_only` | Tightly coupled to physical hardware (cooling fan PWM bit 0, BCM CAN bit 1, PGVVC alternator bits 2/3, A/C bit 4, IPDM battery current sensor bit 5). |
| **FPCM / NISMO / IPL / Body-style** | `absent` | No discrete option byte | `absent` | Verified via sibling diffs (`1JT0E`/`1JT2E`, `3WJ0C`/`3WJ2C`: 0 code diff, 0 rail-pressure/DTC diff). |
