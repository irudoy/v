# Hitachi SH7058 / SH7059 (`JK08A` / `1ME3B`) Boot Sector (`0x00000..0x07FFF`) and CAN Reprogramming Architecture

This specification documents the Hitachi/Nissan primary low-ROM bootloader
(`0x00000..0x05FFF` code and tables, `0x00006000..0x00007FFF` slots/history),
the CAN Application `0x23` read path, and both low-ROM CAN reprogramming
protocols shared across SH7058 (`JK08A`, `JK00C`, `JK00D`, `JK78C`) and SH7059
(`1ME3B`, `1ND0A`). All protocol details below are verified against stock ROM
disassembly (`JK08A` and `1ME3B`) and passive bench CAN captures on `1ME3B`.

## Exception Vector Table and Entry Points

- **Power-On Reset / Default Vector (`0x0000261C` on SH7058, `0x00002614` on
  SH7059, `boot_power_on_reset_entry`):**
  Target of 226 entries in the base vector table at `0x00000000`.
  Configures `SYSCR1` (`0xFFFFF708`) and `SYSCR2` (`0xFFFFF70A`), then verifies
  application validity before booting:
  1. Checks `r6 = *(u8*)0x00008000 & (*(u8*)0x00008080 | 0xF0)`; stays in
     bootloader if `r6 == 0xFF` or `r6 < 0xF0`.
  2. Checks the ROM tail signature `*(u32*)(ROM_END - 0x7C) == 0x4E4855F9`
     (`"NHU\xF9"`, at `0x000FFF84` on 1 MiB SH7058 and `0x0017FF84` on 1.5 MiB
     SH7059); if absent and `(*(u8*)(ROM_END - 0x80) & 1) != 0` (erased flash),
     stays in bootloader.
  3. On valid application: sets `VBR = 0x00020004` and executes `trapa #62`
     (dispatching through vector `*(u32*)0x000200FC`).
  4. On invalid/incomplete flash: runs `boot_hardware_init_sequence`
     (`0x00002B8E`) and enters `boot_main_loop_entry` (`0x000003A0`), providing
     built-in CAN recovery whenever `0x00000..0x07FFF` is intact.
- **Diagnostic Reprogramming Handoff (`0x000026C8` on `JK08A`, `0x000026C0` on
  `1ME3B`, `boot_can_diag_reprog_entry`, vector 62 at `0x000000F8`):**
  Invoked by `can_diag_bootloader_reprog_handoff` (`0x000CA8A0` on `JK08A`,
  `0x0012B53C` on `1ME3B`) when CAN Application receives `27 81` (after `10 85`)
  or `27 FA` (after `10 FA`) and vehicle preconditions pass (ignition on,
  RPM = 0, vehicle speed = 0, battery voltage >= `*(0x8D47)` on `JK08A`). Inspects the
  subfunction byte in HCAN1 MB29 (`*(u8*)0xFFFFDCAA`), selects session bitmask
  `0x40` (`27 FA`) or `0x04` (`27 81`), runs `boot_hardware_init_sequence`,
  replies with `67 FA <seed4>` or `67 81 <seed4>`, and enters
  `boot_main_loop_entry` (`0x000003A0`).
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

### 1. CAN Application Memory Read (`10 FB` + `SID 0x23`)

Full flash, Serial EEPROM, and RAM reading does not require entering the
low-ROM bootloader or performing `0x27` SecurityAccess:

- Enter engineering session `10 FB` -> `50 FB` on `0x7E0` / `0x7E8`.
- Issue `23 <addr:u32be> <len:u16be>` -> `63 <data[len]>` (handler `0x000C8D50`
  on `JK08A`, `0x00129570` on `1ME3B`).
- Enforced length bounds: `1 <= len <= 0x003F` (63 bytes max per request;
  total positive response 64 bytes).
- Permitted address windows (`0x000C8FD2` on `JK08A`, `0x00129800..0x00129914`
  on `1ME3B`):
  - Internal flash: `[0x00000000 .. ROM_END)` (`0x00100000` on SH7058,
    `0x00180000` on SH7059).
  - Serial EEPROM virtual mirror (4 KiB): `[0xFFFE0000 .. 0xFFFE0FFF]` on
    SH7058 (`1 MiB`), `[0xFFF50000 .. 0xFFF50FFF]` on SH7059 (`1.5 MiB`),
    routed via async SPI FSM (`can_diag_eeprom_block_read_fsm`, `0x000CA47C`
    on `JK08A`). While the SPI transfer is in progress, the ECU replies with
    `7F 23 23` (`NRC 0x23` `routineNotComplete`); repeating the exact same
    `23` request returns `63 <data>` once complete (~500 ms per 63-byte chunk
    on `1ME3B`).
  - On-chip RAM and MMIO registers: `[0xFFFF0000 .. 0xFFFFFFFF]` on SH7058,
    `[0xFFFE8000 .. 0xFFFFFFFF]` on SH7059.
- ROM size autodetection probes 4 bytes at `0x07FF84` (512 KiB), `0x0FFF84`
  (1 MiB), `0x13FF84` (1.25 MiB), and `0x17FF84` (1.5 MiB) for the tail magic
  `4E 48 55 F9`.

### 2. Low-ROM CAN ISO-TP Transport (`0x00002D1C..0x000043CE`)

- **HCAN1 (`0xFFFFD800`, 500 kbps):** `BCR1 = 0xF220`, `BCR0 = 0x0001`;
  11-bit standard IDs `MB28` TX = `0x7E8`, `MB29` RX = `0x7E0` (physical),
  `MB30` RX = `0x7D0` (functional), `DLC = 8` with zero padding.
- **ISO-TP (`0x00002D1C`, `0x0000305E`):** 512-byte RX buffer (`0x200`); ECU
  Flow Control default is `30 01 00` (`BS = 1`, `STmin = 0`).
- **Low-ROM service table (`0x00004E78` on `JK08A`, `0x00004E84` on `1ME3B`):**
  `0x10` (`0x3FBA`, post-TX `0x4038` on `JK08A`; `0x3FB2`, post-TX `0x4030` on
  `1ME3B`), `0x21` (`0x22E8`), `0x27` (`0x22AC`), `0x31` (`0x1586`, post-TX
  `0x154E`), `0x34` (`0x1D64`), `0x35` (`0x1620`, reads `[0x008200..0x01FFFF]`),
  `0x3E` (`0x41F2` on `JK08A`, `0x41EA` on `1ME3B`). Service `0x36` is not
  present in the low-ROM CAN dispatcher.
- **Session exit / reboot (`0x00004038`, `0x00004198`, `0x000041C0`):**
  While the low-ROM session bitmask is `0x04` (`10 85`) or `0x40` (`10 FA`),
  switching to any other session (`10 81`, `10 C0`, `10 FB`, or
  `10 85` <-> `10 FA`) calls the supervisory WDT hardware reset (`0x0000047A`:
  `SR |= 0xF0; bra .`) immediately after sending `50 <subfunc>`; normal CAN
  broadcast resumes ~217 ms after `50 81`. Re-sending the already-active
  `10 85` or `10 FA`, or sending `10 81` from non-programming sessions such as
  `0x01`/`0x02`/`0x80`, does not trigger `0x0000047A`. After a WDT reset on
  erased flash, the ECU re-enters low-ROM in the default session (`0x81`,
  bitmask `0x01`).

### 3. Low-ROM NERS / CONSULT-III Flash Programming (`10 85`, session mask `0x04`)

Programs `[0x008200..ROM_END)` directly from low-ROM without a RAM kernel;
low-ROM `[0x000000..0x0081FF]` is never erased:

1. `10 85` -> `50 85` (CAN Application).
2. `27 81` -> `67 81 <seed4>` (handoff via `trapa #62` to low-ROM; application
   CAN broadcast stops).
3. `27 82 <key4>` -> `67 82` (unlocks session; see SecurityAccess below).
4. Erase: `31 81 82 F0 5A` (full `[0x008200..ROM_END)`) or `31 81 81 F0 5A`
   (calibrations only `[0x008200..0x01FFFF]`) -> `71 81 01`; poll `31 81 01`
   until `71 81 02` (~10.2 s on `1ME3B`).
5. Write 128-byte blocks (`0x000016FC` on both `JK08A` and `1ME3B`):
   `34 82 <A2 A1 A0> 80 <128B Feistel-encrypted> <crc16>` (or `34 81` for
   calibrations only) -> `74 02` (OK), `74 04` (write error), `74 0A` (CRC
   error). Addresses must advance monotonically by `+0x80`; re-sending the
   exact previous address (`addr == prev_addr`, `0x000017C6`) is idempotent and
   returns `74 02` without double-programming.
6. Verify checksums: `31 82 00` -> `71 82 01`, then `31 82 01` -> `71 82 02`
   (status `0x04` = calibration `SUM16` mismatch, `0x08` = main code `SUM16`
   mismatch).
7. Optional reprogramming log (`0x000019C8`): `34 83 00 00 00 30 <48B> <crc16>`
   -> `74 02` (writes 48 bytes padded with `0xFF` to the next `0x100` slot in
   `0x6F00..0x7FFF`; all-`0xFF` leaves flash cells untouched; not required by
   `10 81`).
8. Reboot: `10 81` -> `50 81`.

### 4. Low-ROM Native CAN RAM-Kernel Loader (`10 FA`, session mask `0x40`)

Identical across `JK08A` (SH7058) and `1ME3B` (SH7059):

1. `10 FA` -> `50 FA`, `27 FA` -> `67 FA <seed4>`, `27 FB <key4>` -> `67 FB`.
2. `34 80 <A2 A1 A0> <len> <raw_data> <crc16>` (`0x00001C5C` on both `JK08A`
   and `1ME3B`) -> `74 02`: writes unencrypted bytes into the
   14 KiB RAM window **`0xFFFF8500..0xFFFFBD00`** (destination
   `0xFF000000 | (A2<<16) | (A1<<8) | A0`, CRC-16 residual `0xF0B8`).
3. Image layout: big-endian `u32 len` at `0xFFFF8500`, kernel body including
   entry vector at `*(u32*)0xFFFF85FC`, followed immediately at
   `0xFFFF8500 + len` by the 20-byte standard **RIPEMD-160** digest of
   `[0xFFFF8500, 0xFFFF8500 + len)`.
4. `31 82 00` -> `71 82 01` triggers RIPEMD-160 verification (`0x00000830`,
   main loop `0x00000400`; sets `*(0xFFFF827D)` to `2` on match, `8` on
   mismatch).
5. `31 82 01` -> `71 82 02`, then post-TX `0x0000154E` sets `SR |= 0xE0`,
   `VBR = 0xFFFF8504`, and executes `trapa #62` (jumping to
   `*(u32*)0xFFFF85FC`).

### 5. K-Line SCI1 (ISO 14230) Flash Kernel Loader (`0x00000F66..0x00001082`, `0x000047CA..0x00004B26`)

- Byte-level SCI1 RX/TX framing with additive checksums (`0x0000492C`,
  `0x00004ABE`), fast-init wakeup (`0x00004988`), and flash kernel download/
  handoff (`0x00001082`) interacting with `sh7058_fccs` (`0xFFFFE800`) and
  `sh7058_wdt_rstcsr` (`0xFFFFEC12`).

## Cryptographic Integrity and Security Primitives

- **Dual `SUM16` Application Checksum (`0x00002C68` on SH7058, `0x00002C60` on
  SH7059, `boot_app_rom_checksum_verify`):**
  Computes big-endian `u16` additive sums over both `[0x020002..ROM_END)`
  (compared against `*(u16*)0x020000`, failure status `0x08`) and
  `[0x008202..0x01FFFF)` (compared against `*(u16*)0x008200`, failure status
  `0x04`). Main application runtime additionally checks `runtime32` domains
  (`patches/checksum-layouts.toml`).
- **CRC-16-CCITT Reflected (`0x000015CC`, `boot_crc16_ccitt_compute`):**
  LSB-first polynomial `0x8408`, init `0xFFFF`. Used in two ways:
  - Raw (uninverted) return value for `0x27` key derivation.
  - PDU integrity on `34 80/81/82/83/88`: append `~crc` little-endian so the
    CRC over the entire PDU starting at `0x34` equals the residue `0xF0B8`.
- **CAN SecurityAccess (`0x00002082`, `boot_security_key_lcg_crc16_derive`):**
  Shared by `27 FA/FB` and `27 81/82` across SH7058 and SH7059:
  - `f1(x) = (170 * x) % 30323` (`0x00002BE0`),
    `f2(x) = (171 * x) % 30269` (`0x00002C22`).
  - `a = *(u16*)(0x12FC(0xF1) + 22)` (`0x00006F2E`); `c = *(u16*)0x00006080`
    (`27 FA/FB`) or the last consecutive non-`0xFFFF` word in
    `0x6280` -> `0x6300` -> `0x6380` (`27 81/82`, stopping at the first
    `0xFFFF` as in `0x00002A34`).
  - `key_hi = crc16_raw(pack(">HHH", f1(seed_hi), f2(seed_lo), c))`,
    `key_lo = crc16_raw(pack(">HHH", a, f1(seed_lo), f2(c)))`.
  - When `c == 0xFFFF` (all stock `JK08A`, `1ME3B`, `1ND0A`, `JK78C` images),
    `27 FB` (`0x2208`) and `27 82` (`0x1F0E`) accept any 4-byte key.
  - Live-verified on `1ME3B`: `seed = 58 F6 05 8C` -> `key = 9D 11 74 67`
    (`a = 0xFFFF`, `c = 0x6543`).
- **2-Round Nissan Feistel Block Cipher (`0x000044B8` on SH7058, `0x000044B0` on
  SH7059, `boot_feistel_block_decrypt`):**
  Operates on 32-bit big-endian words `(L, R)` using per-ROM key
  `key32 = *(u32*)0x00005FE0` (`k_hi = key32 >> 16`, `k_lo = key32 & 0xFFFF`;
  stock values: `JK08A = 0xCA908466`, `1ME3B = 0x04C9BD9F`,
  `1ND0A = 0x6E6C2EE9`, `JK78C = 0x7B793BF7`):
  - `F1(r, k_hi)`: `x = (r + k_hi) & 0xFFFF`; return `(rol16(x, 2) + x - 1) & 0xFFFF`.
  - `F2(r, k_lo)`: `x = (r + k_lo) & 0xFFFF`; `y = (rol16(x, 1) + x - 1) & 0xFFFF`; return `y ^ rol16(y, 4)`.
  - ECU decryption (`34 81`/`34 82`): `L ^= F2(R, k_lo)`; `swap(L, R)`; `L ^= F1(R, k_hi)`.
  - Host encryption (exact inverse): `L ^= F1(R, k_hi)`; `swap(L, R)`; `L ^= F2(R, k_lo)`.
  - Live-verified bit-for-bit across all 12,028 blocks (`1,539,584` bytes) of a
    full `1ME3B` write trace.
- **Standard RIPEMD-160 (`0x00000830`) and Montgomery BigInt Helpers
  (`0x000057E2..0x00005D28`):**
  `0x00000830` implements unkeyed standard RIPEMD-160 (IV
  `67452301 EFCDAB89 98BADCFE 10325476 C3D2E1F0`) used by `10 FA` `31 82` to
  authenticate RAM-kernel images at `0xFFFF8500`. Multi-precision modular
  exponentiation helpers exist at `0x000057E2..0x00005D28`, though stock
  `10 85` flash verification (`31 82`) only checks dual `SUM16`.
