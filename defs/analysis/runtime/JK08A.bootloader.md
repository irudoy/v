# JK08A (`7mfk`) Boot Sector (`0x00000..0x05FFF`) Architecture

This specification documents the SH7058 primary bootloader and reprogramming
kernel located in ROM bank 0 (`0x00000..0x05FFF`, 129 executable functions).

## Exception Vector Table and Entry Points

- **Power-On Reset / Default Vector (`0x0000261C`, `boot_power_on_reset_entry`):**
  Target of 226 entries in the base SH7058 vector table at `0x00000000`.
  Configures `SYSCR1` (`0xFFFFF708`) and `SYSCR2` (`0xFFFFF70A`), verifies the
  application validity header, and either jumps directly to the main
  application (`application_startup_and_periodic_dispatch_loop`, `0x00027E24`,
  which switches `VBR` to `0x020004`) or brings up bootloader hardware via
  `boot_hardware_init_sequence` (`0x00002B8E`) and enters `boot_main_loop_entry`
  (`0x000003A0`).
- **Diagnostic Reprogramming Handoff (`0x000026C8`, `boot_can_diag_reprog_entry`,
  vector 62 at `0x000000F8`):** Invoked by `can_diag_bootloader_reprog_handoff`
  (`0x000CA8A0`) when the main application receives a programming-session
  request; inspects `hcan1_mb29_data2_3` (`0xFFFFDCAA`) to preserve session
  context (`0x81` vs `0x40`/`0x04`), runs `boot_hardware_init_sequence`, and
  enters `boot_main_loop_entry`.
- **Periodic Boot Tick ISR (`0x00000E14`, `boot_atu2_ch1b_tick_isr`, vector 96
  at `0x00000180`):** Configured on ATU-II channel 1B (`0x00000DD0`). Toggles
  the external supervisory watchdog (`PLDR.bit5` via `0x00000E9A`), advances
  protocol timeout counters (`0x00000ECA`), and ticks the SCI1 K-Line FSM
  (`0x00000F66`, `0x00004988`), CAN ISO-TP transport (`0x0000379A`), and
  session monitor (`0x00002AFC`).

## Hardware Bring-Up (`0x00002B8E`)

`boot_hardware_init_sequence` runs a deterministic SH7058 bring-up order:
1. `boot_sci3_subcpu_link_init_handshake` (`0x0000272C`): SCI3 SPI handshake
   (`0x41`) with the supervisory sub-CPU.
2. `boot_sh7058_bsc_bus_control_init` (`0x00002910`): `BCR1=0x000F`, `BCR2`,
   `WCR`, `RAMER=0`.
3. `boot_sci1_kline_uart_init` (`0x00002924`): `SMR1=0x20`, `BRR1=0x0F`.
4. `boot_sh7058_intc_priorities_clear` (`0x00002930`): zeroes `IPRA..IPRL`.
5. `boot_atu2_ch1_ch2_timers_reset` (`0x0000298A`) and `boot_atu2_ch1b_timer_init`
   (`0x00000DD0`).
6. `boot_sh7058_pfc_and_gpio_init` (`0x0000258C`): configures all SH7058 ports
   (`A..L`).
7. `boot_hcan1_peripheral_init_dispatch` (`0x00002562` -> `0x00002478`,
   `0x000024C2`): configures HCAN1 controller and mailboxes (`MB28` TX, `MB29` RX).
8. `boot_ram_bss_zero_and_data_init` (`0x0000284E`) and
   `boot_diag_session_workspace_init` (`0x00002A34`).
9. `boot_adc0_and_atu2_timer_start` (`0x00002AC8`) and
   `boot_hcan1_tx_queue_state_init` (`0x000042CA`).

## Transport and Reprogramming Protocols

- **CAN ISO-TP (ISO 15765-2) & KWP/UDS (`0x00002D1C..0x000043CE`):**
  Full single/first/consecutive/flow-control transport over HCAN1 `MB28` TX
  (`0x00004244`, `0x000042D6`) and `MB29` RX (`0x000043CE` -> `0x00002ED6`),
  periodic timer/TX FSM (`0x00003260`), `NRC 0x78` ResponsePending
  (`0x00002EA0`), and KWP/UDS service dispatcher (`0x0000354C`, `0x00003C84`)
  supporting DiagnosticSessionControl `0x10` (`0x00003FBA`, `0x00004038`..
  `0x000041C0`), SecurityAccess `0x27` (`0x00001E46`), RequestDownload `0x34`
  (`0x00001C5C`), TransferData `0x36` (`0x000016FC`), and ECU ID lookup
  (`0x000012FC`).
- **K-Line SCI1 (ISO 14230) Flash Kernel Loader (`0x00000F66..0x00001082`,
  `0x000047CA..0x00004B26`):**
  Byte-level SCI1 RX/TX framing with additive checksums (`0x0000492C`,
  `0x00004ABE`), fast-init wakeup (`0x00004988`), and flash kernel download/
  handoff (`0x00001082`) interacting with `sh7058_fccs` (`0xFFFFE800`) and
  `sh7058_wdt_rstcsr` (`0xFFFFEC12`).

## Cryptographic Integrity and Security Primitives

- **Application ROM Checksum (`0x00002CAE`, `boot_app_rom_checksum_verify`):**
  Verifies additive 16-bit checksum across application ROM (`0x00020000..0x00100000`).
- **CRC-16 (`0x000015CC`, `boot_crc16_ccitt_compute`):** Bitwise CRC-16 used by
  TransferData blocks and Seed-Key derivation.
- **Nissan SecurityAccess (`0x00001E46`, `0x00002040`, `0x00002082`,
  `0x00002BE0`, `0x00002C22`, `0x000051EC`, `0x000053D6`):** Generates 32-bit
  seeds from `atu2_tcnt0` (`0xFFFFF430`) + CRC-16, derives keys through dual
  Park-Miller LCG transforms and CRC-16, plus bit-permutation key verification
  (`0x000051EC`).
- **4-Round Nissan Feistel Block Decryption (`0x000044B8` -> `0x00004556`,
  `0x00004576`, `0x00004580`):** Decrypts incoming TransferData (`0x36`)
  reprogramming payloads in 32-bit blocks.
- **RSA Montgomery BigInt Engine (`0x000057E2..0x00005D28` + hash helpers
  `0x00000580..0x00000B7C`):** Complete multi-precision modular exponentiation
  (`boot_rsa_montgomery_modexp`, `boot_rsa_montgomery_reduce`, Knuth D
  `boot_bignum_div_mod`, multiply/add/sub/compare/shift kernels) verifying
  firmware signatures.
