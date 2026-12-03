# 23710-1BF0A source evidence

The stock flash image was imported on 2026-11-29 and promoted to `stage=active`
as the canonical member of the lightweight non-L0 definitions family
`sh7058_1bf0a` (layout `1bf0a`, with exact-code sibling `1BF2A`). The package carries the flash binary alone: no ECU label
transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match`): Infiniti EX35 (J50, 2008-2009), VQ35HR, 5AT, 4WD, VDC, ASCD,
EUR / RUS.

ROM strings report calibration `11BF0A00000`, software identifier(s)
`8MFKGGN4`, and MCU marking `SH705822N` (1048576 bytes).
Factory checksums pass (`runtime_a` 0x9818/0x9820, runtime_b end 0x22574).

Initial `tools/rom_triage.py` classification: Branch C.
Closest registered anchor: `JK00D` (19.9% symmetric 64-byte code windows).
Interpolation-kernel relocation: `JK08A` 14/14 kernels.
DTC probe: 48/294 records matched.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
