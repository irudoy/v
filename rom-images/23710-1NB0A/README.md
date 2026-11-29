# 23710-1NB0A source evidence

The stock flash image was imported on 2026-11-29 and registered under
`stage=parked`. The package carries the flash binary alone: no ECU label
transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match`): Infiniti G35x (V36), VQ35HR, 5AT, 4WD, VDC, ASCD,
RUS / EUR.

ROM strings report calibration `11NB0A00000`, software identifier(s)
`8MFKFMN12`, and MCU marking `SH705822N` (1048576 bytes).
Factory checksums pass (`runtime_a` 0x9778/0x9780, runtime_b end 0x225e4).

Initial `tools/rom_triage.py` classification: Branch C.
Closest registered anchor: `JK00C` (47.4% symmetric 64-byte code windows).
Interpolation-kernel relocation: `JK08A` 14/14 kernels.
DTC probe: 48/294 records matched.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
