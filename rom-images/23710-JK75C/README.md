# 23710-JK75C source evidence

The stock flash image was imported on 2026-11-29 and registered under
`stage=parked`. The package carries the flash binary alone: no ECU label
transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match`): Infiniti G37 Coupe (CV36, 2008), VQ37VHR, 6MT, 2WD, ASCD,
USA.

ROM strings report calibration `1JK75C00000`, software identifier(s)
`7MFVHJNQ`, and MCU marking `SH705822N` (1048576 bytes).
Factory checksums pass (`runtime_a` 0x93b0/0x93b8, runtime_b end 0x225b0).

Initial `tools/rom_triage.py` classification: Branch C.
Closest registered anchor: `JK78C` (45.2% symmetric 64-byte code windows).
Interpolation-kernel relocation: `JK08A` 14/14 kernels.
DTC probe: 40/305 records matched.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
