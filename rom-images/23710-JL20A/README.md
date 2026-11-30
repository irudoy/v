# 23710-JL20A source evidence

The stock flash image carries the flash binary alone: no ECU label
transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match`): Infiniti G35 (V36, 2007-2008), VQ35HR, 5AT, 2WD, VDC, ASCD,
General / Export.

ROM strings report calibration `1JL20A00000`, software identifier
`7MFKATN841`, and MCU marking `SH705822N` (1048576 bytes).
Factory checksums pass (`runtime_a` 0x96d4/0x96dc, `runtime_b` end 0x2259c).

Support tier: lightweight non-L0 `definitions` layout (`jl20a`, `l0 = false`).
Closest L0 anchor: `JK08A` (87.0% symmetric 64-byte code windows, 14/14
interpolation kernels shifted by +76..+112 bytes). All 294 `definitions`
tables and axes are verified directly against the stock binary via `bin-reader`
evidence, with 48 projected DTC records (`defs/registries/JL20A.dtc.csv`) and
generated `defs/JL20A.xml` / `defs/JL20A.xdf`.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
