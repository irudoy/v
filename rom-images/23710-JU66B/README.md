# 23710-JU66B source evidence

The stock flash image was imported on 2026-11-29 and onboarded into the
`sh7059_1nd` exact-code family under Branch A. The package carries the flash
binary alone: no ECU label transcription, no Hitachi hardware number (`MECxxx`),
no PCMFlash identification record, and no external EEPROM read.

Application assignment (`catalog match`): Infiniti G37 (V36), VQ37VHR, 7AT,
2WD, RUS.

ROM strings report calibration `1JU66B00000`, software identifier `8FZ35NEE6`,
and MCU marking `SH705927N` (1,572,864 bytes). The software identifier is shared
with `1ND0A` and `1ND3B`; the calibration string separates the images.

The image is byte-identical to `1ND0A` across both `0x000000:0x008200` and
`0x020000:0x180000`, differing at 4,022 byte positions from `0x008200` through
`0x01bafb`. It shares the `1nd` reviewed address layout, checksum layout,
relocated definitions, and runtime profiles while retaining its own stock
calibration and DTC bytes.

Identity and stock hashes are authoritative in `../roms.csv`,
`../homology.toml`, and `../homology.csv`.
