# 23710-1BU4A source evidence

The stock flash image was imported on 2026-11-29 and promoted to `stage=active`
as the canonical member of the lightweight non-L0 exact-code definitions family
`sh7059_1bu4a` (layout `1bu4a`, with exact-code siblings `1BU5A`, `1WW2A`, and
`1WW3A`). The package carries the flash binary alone: no ECU label
transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match (drivetrain/trim unconfirmed)`): Infiniti EX37 (J50), VQ37VHR, 7AT, 4WD,
RUS / EUR.

ROM strings report calibration `11BU4A00000`, software identifier(s)
`9FZ3TJDA3`, and MCU marking `SH705927N` (1572864 bytes).
Factory checksums pass (`runtime_a` 0x96c0/0x96c8).

Initial `tools/rom_triage.py` classification: Branch C.
Closest registered anchor: `1ME3B` (42.4% symmetric 64-byte code windows).
Interpolation-kernel relocation: `1ME3B` 37/37 kernels.
DTC probe: 38/334 records matched.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
