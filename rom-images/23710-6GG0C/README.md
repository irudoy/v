# 23710-6GG0C

- **File:** `16GG0C-20261220-stock.bin`
- **Source:** Nissan CONSULT-III Plus `237106GG0C.dat` (`23710-1UX0E` -> `23710-6GG0C`)
- **Layout Role:** `L0 sh7059_6gg0c canonical`
- **Vehicle:** Nissan 370Z CZ34 Coupe (2018), VQ37VHR, 7AT, 2WD, ASCD, USDM
- **CONSULT Description:** `Z34(COUPE)_18MY_VQ37VHR_NAM_AT_2WD_2WD_ASCD`
- **CONSULT SWID:** `8VQVC2N3` (calibration ID `16GG0C00000`)
- **MCU / Flash:** SH7059 (`1.5 MiB`)
- **Key32 (`0x5FE0`):** `0xF8F6B875`
- **Bootloader Provenance:** Donor `1UX0A` `[0x0000..0x8200)` from `1PN5A` (`[0x0000..0x6EFE)` SHA-256 `3acb6fac1464b8da9f4b497aaf437899faf852784f3384b5b3a7a129df9c4564`, prefix SHA-256 `a260abb3de9907b916ea9f856006c71133743ca3fda3ac6e3e2e374df2666f5a`). Never flash raw without preserving/splicing the target ECU's own `[0x0000..0x8200)`.
- **Unverified Bootloader Caveat:** blank 23710-1UX0E; synthetic 1UX0A low-ROM prefix for static analysis/definitions only; physical 1UX0E full dump required before flashing.
- **SHA-256:** `5e0355f2470536f1d4df5883169f1f6f1888ff0a8c7fae208c4a3a605d793fb4`
- **MD5:** `2f07e3e7f8655896f0c7a0f7ea552fd4`
- **Code SHA-256 (`0x020000..0x180000`):** `c57e1f5ffa3a1b8e7c351d5dab846063cbcecce82e3fb25d66cfe469854a5f90`
- **Runtime A:** `sh7059` `xor=0x9AC4`, `sum=0x9AD4`
