# 23710-1MH2A source evidence

The stock flash image was imported on 2026-11-29 and promoted to `stage=active`
as the canonical member of the lightweight non-L0 definitions family
`sh7059_1mh2a` (layout `1mh2a`). The package carries the flash binary alone: no ECU label
transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match (drivetrain/trim unconfirmed)`): Infiniti M37 (Y51, 2010-2011), VQ37VHR, 7AT,
General / Export / RUS.

ROM strings report calibration `11MH2A00000`, software identifier(s)
`1FZ3W9N11`, and MCU marking `SH705927N` (1572864 bytes).
Factory checksums pass (`runtime_a` 0x9740/0x9748).

Initial `tools/rom_triage.py` classification: Branch C.
Closest registered anchor: `1ME3B` (42.8% symmetric 64-byte code windows).
Interpolation-kernel relocation: `1ME3B` 37/37 kernels.
DTC probe: 38/334 records matched.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
