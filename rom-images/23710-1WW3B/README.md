# 23710-1WW3B source evidence

The stock flash image was imported on 2026-11-29 and promoted to `stage=active`
as the canonical member of the lightweight non-L0 exact-code definitions family
`sh7059_1ww3b` (layout `1ww3b`, with exact-code siblings `3EV2A` and `3EV3A`). The package carries the flash binary alone: no ECU label
transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match (drivetrain/trim unconfirmed)`): Infiniti FX37 (S51), VQ37VHR, 7AT, 4WD,
RUS / EUR.

ROM strings report calibration `11WW3B00000`, software identifier(s)
`2FZ35YN21`, and MCU marking `SH705927N` (1572864 bytes).
Factory checksums pass (`runtime_a` 0x9700/0x9708 (vector_sum16 retained on 2FZ35YN21)).

Initial `tools/rom_triage.py` classification: Branch C.
Closest registered anchor: `1ME3B` (44.1% symmetric 64-byte code windows).
Interpolation-kernel relocation: `1ME3B` 37/37 kernels.
DTC probe: 38/334 records matched.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
