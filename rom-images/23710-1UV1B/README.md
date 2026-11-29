# 23710-1UV1B source evidence

The stock flash image was imported on 2026-11-29 and registered under
`stage=parked`. The package carries the flash binary alone: no ECU label
transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match`): Infiniti EX25 (J50), VQ25HR, 7AT, 4WD, VDC, ACC,
RUS.

ROM strings report calibration `11UV1B00000`, software identifier(s)
`11MF67N3`, and MCU marking `SH705828N` (1048576 bytes).
Factory checksums pass (`runtime_a` 0x9544/0x954c, runtime_b end 0x22444).

Initial `tools/rom_triage.py` classification: Branch E.
Closest registered anchor: `JK78C` (1.1% symmetric 64-byte code windows).
Interpolation-kernel relocation: `JK08A` 14/14 kernels.
DTC probe: no standard 12-byte table in 0x18000..0x22000 (no descriptor table found).

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
