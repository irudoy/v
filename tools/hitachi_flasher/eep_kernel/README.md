# Serial EEPROM CAN RAM-Kernel (`10 FA` / `34 80` / `31 82`)

Minimal, self-contained SH-2E RAM-kernel for reading and write-gated
programming of the on-board **ST M95320** 4 KiB SPI Serial EEPROM over the
native Hitachi low-ROM CAN RAM-kernel loader (`10 FA -> 27 FA/FB -> 34 80 ->
31 82`), shared across SH7058 (`JK08A`, `JK00C`, `JK00D`, `JK78C`) and SH7059
(`1ME3B`, `1ND0A`, `1EK7A`) ECUs.

This kernel contains **no internal flash erase or programming code** (`FCCS`
`0xFFFFE800` is never referenced).

## Silicon-Verified Hardware Parity (`JK08A` SH7058 and `1ME3B` SH7059)

Disassembly of stock `23710-JK08A` (`7mfk`) and `23710-1ME3B` (`1me3b`) shows
identical Serial EEPROM hardware, pinout, and low-ROM loader ABI across both
MCU families:

| Subsystem | Register / Address | Value / Meaning | Stock Evidence (`JK08A` / `1ME3B`) |
|---|---|---|---|
| EEPROM device | ST M95320 (4 KiB, 32-byte page) | 16-bit byte-addressed SPI (`0x06` WREN, `0x04` WRDI, `0x05` RDSR, `0x03` READ, `0x02` WRITE) | `7mfk:000669fa`, `1me3b:00099560`, `23710-JK03A/ST95320-20260715-nats-sync.bin` |
| SPI controller | `SCI2` (`0xFFFFF010..0xFFFFF016`) | `SMR2=0x80` (sync, Pphi/1), `BRR2=0x01`, `SDCR2=0xFA` (MSB-first), `SCR2=0x30` (`TE|RE`) | `7mfk:000670c2`, `1me3b:00099f7c` |
| EEPROM CS (active-low) | `PCDR` (`0xFFFFF73E`) bit 4 (`0x0010`) | Assert `&= 0xFFEF`, deassert `|= 0x0010` | `7mfk:00068952`, `1me3b:0009bac2` |
| Port C PFC (TXD2/RXD2/CS) | `PCIOR` (`0xFFFFF73A`), `PCCR` (`0xFFFFF73C`), `PCDR` (`0xFFFFF73E`) | App sets `0x0015` / `0x0055` / `0x0015`; low-ROM `0x258C` only sets `0x0001` / `0x0005` / `0x0001` | `7mfk:00028cdc`, `1me3b:0002f534`, low-ROM `0x0000258C` |
| Port L PFC (`SCK2` on PL7) | `PLIOR` (`0xFFFFF756`), `PLCRL` (`0xFFFFF75A`), `PLIR` (`0xFFFFF75C`) | `PLIOR |= 0x0080`, `PLCRL = (PLCRL & 0x3FFF) | 0x4000` (`PL7=SCK2`), `PLIR &= 0xFF7F`; low-ROM `0x258C` leaves `PLCRL=0x0000` | `7mfk:00028cea`, `1me3b:0002f546`, low-ROM `0x0000258C` |
| Supervisory WDT | `PLDR` (`0xFFFFF75E`) bit 5 (`0x0020`) | Toggled at 1 ms cadence driven by ATU-II ch1B (`TCNT1B` `0xFFFFF442`, `GR1B=0x04E2`, `TSR1B` `0xFFFFF460`) | Low-ROM `0x00000DD0`, `0x00000E08`, `0x00000E9A`, `0x0000047A` |
| HCAN1 (500 kbps) | `0xFFFFD800` | Already configured by low-ROM `0x2478`/`0x24C2`: `MB28` (`0xFFFFDC80`) TX `0x7E8`, `MB29` (`0xFFFFDCA0`) RX `0x7E0`; `TXPR0` `0xFFFFD820` bit 12 (`0x1000`), `TXACK0` `0xFFFFD830` bit 12 (`0x1000`), `RXPR0` `0xFFFFD840` bit 13 (`0x2000`) | Low-ROM `0x00002478`, `0x000024C2`, `0x00004244`, `0x00004344`, `0x000043F8` |

## Low-ROM `10 FA` Loader ABI (`0x0000154E` and `0x00001C5C`)

1. `34 80 <A2 A1 A0> <len> <data> <crc16>` (`0x00001C5C`) writes raw bytes into
   `0xFFFF8500..0xFFFFBD00` (14 KiB window; CRC-16-CCITT reflected, residual
   `0xF0B8`).
2. Image framing:
   - `0xFFFF8500`: big-endian `u32 image_len`
   - `0xFFFF8504..0xFFFF88FF`: 255-entry exception vector table (`VBR = 0xFFFF8504`)
   - `0xFFFF85FC` (`VBR + 62 * 4`): `trapa #62` entry vector (`_eep_kernel_entry`)
   - `0xFFFF8500 + image_len`: 20-byte standard RIPEMD-160 digest of
     `[0xFFFF8500, 0xFFFF8500 + image_len)` verified by `31 82 00` (`0x00000400`)
3. Launch handoff (`31 82 01` post-TX callback at `0x0000154E`):
   - Sets `IPRL |= 0x000F` (`0xFFFFED16`, HCAN1 priority 15) while `IPRD`
     (`0xFFFFED06`, ATU-II ch1B vector 96) is still priority 15.
   - Sets `SR.I[3:0] = 0xE` (priority-15 interrupts remain enabled).
   - Sets `VBR = 0xFFFF8504` and executes `trapa #62`.
4. Vector table safety:
   - Because ATU-II ch1B (vector 96, `0xFFFF8684`) and HCAN1 (vectors 228..231,
     `0xFFFF8894..0xFFFF88A0`) are enabled at priority 15 during the
     2-instruction window between `ldc r2, vbr` and `_eep_kernel_entry`, the
     kernel populates vectors `0..254` with safe `rte` stubs (`_eep_early_atu2_isr`
     with read-1-then-write-0 `TSR1B` clear on vector 96, `_eep_early_hcan1_isr`
     on vectors 228..231).
   - `_eep_kernel_entry` immediately masks all interrupts (`SR.I = 0xF`),
     switches `SP = 0xFFFFBD00`, zeroes `.bss`, disables `IPRD`/`IPRL` and
     HCAN1 interrupt masks, initializes Port C/L + `SCI2`, and runs a
     deterministic polling loop that services the supervisory WDT on every
     `TSR1B` 1 ms tick.

## CAN Wire Protocol (`0x7E0` -> `0x7E8`, ISO 15765-2 SF / MF, DLC = 8)

All commands are standard ISO 15765-2 Single Frames (`1..7` B, zero-padded to
DLC = 8). Responses use Single Frames for `0xA0..0xA7`, `0xA9`, and `0xA8`
(`1..5` B), and standard ISO 15765-2 Multi-Frame TX (`FF` -> `FC CTS/WAIT/OVFLW`
-> `CF`, `BS=0/>0`, `STmin`, `N_Bs=1000 ms`) for `0xA8 READ_MEM` (`6..496` B).
The same `PduTransport` runs both the `10 FA` upload and all kernel commands
across hardware `candlelight-isotp`, software `IsoTpTransport` (`PCAN`, stock
`gs_usb`, `socketcan`), and `J2534` adapters (`cmd | 0x40` on success,
`0x7F <cmd> <err>` on error):

| Cmd | Name | Request PDU (`1..7` B) | Positive Response PDU |
|---|---|---|---|
| `0xA0` | `PING` | `A0` | `E0 00 'E' 'E' 'P' ver_nibbles(0x11) flags` (`bit2 = MEM_READ_MF`) |
| `0xA1` | `READ_SR` | `A1` | `E1 00 sr pcdr_hi pcdr_lo ssr2` |
| `0xA2` | `READ_CHUNK` | `A2 len(1..5) addr_hi addr_lo` | `E2 len d0..d(len-1)` |
| `0xA3` | `CRC16_RANGE` | `A3 addr_hi addr_lo len_hi len_lo` | `E3 00 crc_hi crc_lo` |
| `0xA4` | `ARM_WRITE` | Arm: `A4 01 'W' 'R' 'E' 'N' 5A`; Disarm: `A4 00` | `E4 00 armed` |
| `0xA5` | `STAGE_PAGE` | `A5 off(0..31) len(1..4) d0..d(len-1)` | `E5 00 off len` |
| `0xA6` | `COMMIT_PAGE` | `A6 len(1..32) addr_hi addr_lo crc_hi crc_lo` | `E6 00 addr_hi addr_lo len sr_after` |
| `0xA7` | `REBOOT` | `A7 5A A5` | `E7 00` (followed by WDT reset) |
| `0xA8` | `READ_MEM` | `A8 addr2 addr1 addr0 len_hi len_lo` (`len 1..496`, `addr+len <= 0x180000`) | `E8 00 d0..d(len-1)` (SF for `1..5` B; ISO-TP MF for `6..496` B) |
| `0xA9` | `CRC16_MEM` | `A9 addr2 addr1 addr0 len2 len1 len0` (`addr+len <= 0x180000`) | `E9 00 crc_hi crc_lo` |

`COMMIT_PAGE` enforces fail-closed checks in order: `write_armed == 1`, single
32-byte page bounds (`(addr & 0x1F) + len <= 32`, `addr + len <= 4096`),
complete staged bitmask, CRC-16-CCITT over `[addr_hi, addr_lo, len, data[0..len-1]]`,
`RDSR` `WIP == 0` and non-protected `BP1:BP0` range, `WREN` + `WEL == 1` check,
`WRITE`, WDT-serviced `WIP` polling, `WRDI` + `WEL == 0` check, and immediate
byte-for-byte `READ` verification.
