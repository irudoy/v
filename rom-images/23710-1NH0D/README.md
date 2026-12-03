# 23710-1NH0D source evidence

The stock flash image was imported on 2026-11-29 and promoted to `stage=active`
under the lightweight non-L0 definitions layout `1nh0d` (`sh7058_1nh0d`),
derived from the `1nh0c` L0 anchor. The package carries the flash binary alone:
no ECU label transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match`): Infiniti G25 (V36), VQ25HR, 7AT, 2WD,
VDC, ASCD, RUS.

ROM strings report calibration `11NH0D00000`, software identifier `11MF67N3`,
and MCU marking `SH705828N` (1048576 bytes). Factory four-domain checksums pass
(`runtime_a` 0x9548/0x9550, `runtime_b` 0x2040c..0x22444, `sum16_a` 0xb56b,
`sum16_b` 0x65d2).

Definitions bindings are anchored directly against the stock binary from the
`1nh0c` L0 anchor (`1.3%` symmetric 64-byte code-window similarity against
`1NH0C`, same `11MF67N3` facelift VQ25HR 7AT codebase). DTC projection matches
46/304 records.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
