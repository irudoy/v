# 23710-JK75C source evidence

The stock flash image was imported on 2026-11-29 and promoted to `stage=active`
under the lightweight non-L0 definitions layout `jk75c` (`sh7058_jk75c`). The
package carries the flash binary alone: no ECU label transcription, no Hitachi
hardware number (`MECxxx`), no PCMFlash identification record, and no external
EEPROM read.

Application assignment (`catalog match`): Infiniti G37 Coupe (CV36, 2008),
VQ37VHR, 6MT, 2WD, ASCD, USA.

ROM strings report calibration `1JK75C00000`, software identifier `7MFVHJNQ`,
and MCU marking `SH705822N` (1048576 bytes). Factory four-domain checksums pass
(`runtime_a` 0x93b0/0x93b8, `runtime_b` 0x2040c..0x225b0, `sum16_a` 0xd353,
`sum16_b` 0x2166).

Definitions, VQ37 native tables, and rev-limit fuel-cut bindings are anchored
directly against the stock binary (`45.2%` symmetric 64-byte code-window
similarity against `JK78C`; 14/14 `JK08A` interpolation kernels relocated; 2009+
centered ignition and hot-intake-idle model/floor surfaces explicitly marked
absent with stock-binary evidence). DTC projection matches 40/305 records.

Identity and stock hashes are authoritative in `../roms.csv` and
`../homology.csv`.
