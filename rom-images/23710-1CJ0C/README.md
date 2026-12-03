# 23710-1CJ0C source evidence

The stock flash image was imported on 2026-11-29 and promoted to `stage=active`
as the canonical member of the lightweight non-L0 definitions family
`sh7058_1cj0c` (layout `1cj0c`). The package carries the flash binary alone: no ECU label
transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match (drivetrain/trim unconfirmed)`): Infiniti FX35 (S51), VQ35HR, 7AT,
RUS / EUR / General.

ROM strings report calibration `11CJ0C00000`, software identifier(s)
`9MFKNUN41, 9MFKXSN42`, and MCU marking `SH705822N` (1048576 bytes).
Factory checksums pass (`runtime_a` 0x9900/0x9908, runtime_b end 0x225bc).

Initial `tools/rom_triage.py` classification: Branch C.
Closest registered anchor: `JK00D` (15.0% symmetric 64-byte code windows).
Interpolation-kernel relocation: `JK08A` 14/14 kernels.
DTC probe: 47/306 records matched.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
