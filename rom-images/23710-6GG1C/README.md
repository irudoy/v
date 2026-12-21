# 23710-6GG1C

- **File:** `16GG1C-20261220-stock.bin`
- **Source:** Nissan CONSULT-III Plus `237106GG1C.dat` (`23710-1UX0E` -> `23710-6GG1C`)
- **Layout Role:** `L0 sh7059_6gg0c exact-code sibling`
- **Vehicle:** Nissan 370Z HZ34 Roadster (2018), VQ37VHR, 7AT, 2WD, ASCD, USDM
- **CONSULT Description:** `Z34(ROADSTAR)_18MY_VQ37VHR_NAM_AT_2WD_2WD_ASCD`
- **CONSULT SWID:** `8VQVC2N3` (calibration ID `16GG1C00000`)
- **MCU / Flash:** SH7059 (`1.5 MiB`)
- **Key32 (`0x5FE0`):** `0xF8F6B875`
- **Bootloader Provenance:** Donor `1UX0A` `[0x0000..0x8200)` from `1PN5A` (`[0x0000..0x6EFE)` SHA-256 `3acb6fac1464b8da9f4b497aaf437899faf852784f3384b5b3a7a129df9c4564`, prefix SHA-256 `a260abb3de9907b916ea9f856006c71133743ca3fda3ac6e3e2e374df2666f5a`). Never flash raw without preserving/splicing the target ECU's own `[0x0000..0x8200)`.
- **Unverified Bootloader Caveat:** blank 23710-1UX0E; synthetic 1UX0A low-ROM prefix for static analysis/definitions only; physical 1UX0E full dump required before flashing.
- **SHA-256:** `125ee3906beb83bcbb07b5268b801110d064d7b1f4d8cbd503d6c6f1f0eeebea`
- **MD5:** `1614a79b34335c2a40a8c2f82115ea08`
- **Code SHA-256 (`0x020000..0x180000`):** `c57e1f5ffa3a1b8e7c351d5dab846063cbcecce82e3fb25d66cfe469854a5f90`
- **Runtime A:** `sh7059` `xor=0x9AC4`, `sum=0x9AD4`
