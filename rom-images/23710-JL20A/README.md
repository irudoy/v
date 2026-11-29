# 23710-JL20A source evidence

The stock flash image was imported on 2026-11-29 and registered under
`stage=parked`. The package carries the flash binary alone: no ECU label
transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match`): Infiniti G35 (V36, 2007-2008), VQ35HR, 5AT, 2WD, VDC, ASCD,
General / Export.

ROM strings report calibration `1JL20A00000`, software identifier(s)
`7MFKATN841`, and MCU marking `SH705822N` (1048576 bytes).
Factory checksums pass (`runtime_a` 0x96d4/0x96dc, runtime_b end 0x2259c).

Initial `tools/rom_triage.py` classification: Branch B.
Closest registered anchor: `JK08A` (87.0% symmetric 64-byte code windows).
Interpolation-kernel relocation: `JK08A` 14/14 kernels.
DTC probe: 48/297 records matched.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
