# 23710-1CJ0A source evidence

The stock flash image was imported on 2026-11-29 and promoted to `stage=active`
as an exact-code sibling in the lightweight non-L0 definitions family
`sh7058_1ca4a` (layout `1ca4a`, canonical `1CA4A`). The package carries the flash binary alone: no ECU label
transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match (drivetrain/trim unconfirmed)`): Infiniti FX35 (S51, 2009+), VQ35HR, 7AT,
RUS / EUR / General.

ROM strings report calibration `11CJ0A00000`, software identifier(s)
`9MFKLLN4`, and MCU marking `SH705822N` (1048576 bytes).
Factory checksums pass (`runtime_a` 0x98fc/0x9904, runtime_b end 0x225bc).

Initial `tools/rom_triage.py` classification: Branch C.
Closest registered anchor: `JK00D` (14.6% symmetric 64-byte code windows).
Interpolation-kernel relocation: `JK08A` 14/14 kernels.
DTC probe: 47/306 records matched.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
