# 23710-1MY2A source evidence

The stock flash image was imported on 2026-11-29 and registered under
`stage=parked`. The package carries the flash binary alone: no ECU label
transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match`): Infiniti M37 / M37x (Y51), VQ37VHR, 7AT, 4WD, ASCD,
RUS.

ROM strings report calibration `11MY2A00000`, software identifier(s)
`2FZ35YN21`, and MCU marking `SH705927N` (1572864 bytes).
Factory checksums pass (`runtime_a` 0x9874/0x987c (vector_sum16 retained on 2FZ35YN21)).

Initial `tools/rom_triage.py` classification: Branch C.
Closest registered anchor: `1EK7A` (27.5% symmetric 64-byte code windows).
Interpolation-kernel relocation: `1ME3B` 37/37 kernels.
DTC probe: 38/352 records matched.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
