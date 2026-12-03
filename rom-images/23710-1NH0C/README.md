# 23710-1NH0C source evidence

The stock flash image was imported on 2026-11-29 and promoted to `stage=active`
as the canonical L0 anchor of the exact-code family `sh7058_1nh0c` (layout
`1nh0c`). The package carries the flash binary alone: no ECU label
transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match`): Infiniti G25 (V36), VQ25HR, 7AT, 2WD,
VDC, ASCD, RUS.

ROM strings report calibration `11NH0C00000`, software identifier `11MF67N3`,
and MCU marking `SH705828N` (1048576 bytes). Factory four-domain checksums pass
(`runtime_a` 0x9544/0x954c, `runtime_b` 0x2040c..0x22444, `sum16_a` 0xf6d2,
`sum16_b` 0xf259).

Full L0 Ghidra export (`l0/1nh0c/`), interpolation library (37 wrappers across
15 kernel entries, relocating all 35 `JK08A` wrappers plus 2 `8MFK` wrappers),
and definitions bindings anchor the facelift `SH705828N` VQ25HR 7AT branch.
DTC projection matches 46/304 records.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
