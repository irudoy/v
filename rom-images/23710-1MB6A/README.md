# 23710-1MB6A source evidence

The stock flash image was imported on 2026-11-29 and promoted to `stage=active`
under the lightweight non-L0 definitions layout `1mb6a` (`sh7058_1mb6a`),
derived from the `1nh0c` L0 anchor. The package carries the flash binary alone:
no ECU label transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match`): Infiniti M25 (Y51), VQ25HR, 7AT, 2WD,
ASCD-ASL, RUS.

ROM strings report calibration `11MB6A00000`, software identifier `11MFYQN2`,
and MCU marking `SH705828N` (1048576 bytes). Factory four-domain checksums pass
(`runtime_a` 0x9544/0x954c, `runtime_b` 0x2040c..0x22444, `sum16_a` 0x24d3,
`sum16_b` 0x6d35).

Definitions bindings are anchored directly against the stock binary from the
`1nh0c` L0 anchor (`0.5%` symmetric 64-byte code-window similarity against
`1NH0C`, facelift `SH705828N` VQ25HR 7AT codebase). DTC projection matches
46/304 records.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
