# 23710-1PN5A source evidence

The stock flash image was imported on 2026-11-29 and promoted to `stage=active`
as the canonical member of the lightweight non-L0 exact-code definitions family
`sh7059_1pn5a` (layout `1pn5a`, with exact-code siblings `1PN5B` and `1PP9A`).
The package carries the flash binary alone: no ECU label transcription, no
Hitachi hardware number (`MECxxx`), no PCMFlash identification record, and no
external EEPROM read.

Application assignment (`catalog match`): Infiniti M37x (Y51), VQ37VHR, 7AT, 4WD, ASCD,
RUS.

ROM strings report calibration `11PN5A00000`, software identifier(s)
`2FZ35YN21`, and MCU marking `SH705927N` (1572864 bytes).
Factory checksums pass (`runtime_a` 0x986c/0x9870 (vector_sum16 retained on 2FZ35YN21)).

Initial `tools/rom_triage.py` classification: Branch B.
Closest registered anchor: `1EK7A` (85.0% symmetric 64-byte code windows).
Interpolation-kernel relocation: `1ME3B` 37/37 kernels.
DTC probe: 26/357 records matched.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
