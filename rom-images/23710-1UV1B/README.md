# 23710-1UV1B source evidence

The stock flash image was imported on 2026-11-29 and promoted to `stage=active`
as an exact-code member of family `sh7058_1nh0c` (layout `1nh0c`, canonical
`1NH0C`). The package carries the flash binary alone: no ECU label
transcription, no Hitachi hardware number (`MECxxx`), no PCMFlash
identification record, and no external EEPROM read.

Application assignment (`catalog match`): Infiniti EX25 (J50), VQ25HR, 7AT, 4WD,
VDC, ACC, RUS.

ROM strings report calibration `11UV1B00000`, software identifier `11MF67N3`,
and MCU marking `SH705828N` (1048576 bytes). Factory four-domain checksums pass
(`runtime_a` 0x9544/0x954c, `runtime_b` 0x2040c..0x22444, `sum16_a` 0xc333,
`sum16_b` 0xf259).

Executable code matches `1NH0C` byte-for-byte across `0x000000:0x007000`,
`0x007030:0x008200`, and `0x020000:0x100000` (100.0% code-window identity);
differences are confined to the `0x007000` identity slot and calibration region
`0x008200:0x020000`. Definitions inherit the `1nh0c` layout bindings. DTC
projection matches 46/304 records.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
