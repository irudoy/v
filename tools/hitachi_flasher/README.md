# Hitachi SH7058 / SH7059 Native CAN Flashing Suite (`tools/hitachi_flasher`)

Standalone, zero-Qt, zero-dashboard-dependency flashing library and CLI for
Hitachi/Nissan SH7058 (1 MiB, e.g. `JK08A`/`JK00D`/`JK78C`) and SH7059
(1.5 MiB, e.g. `1ME3B`/`1ND0A`) CAN ECUs.

Protocol specification: `defs/analysis/runtime/JK08A.bootloader.md`.

## Capabilities

- **Identify (`ident`):** reads `21 10/81/83/FE/F1`, auto-detects flash size via
  the `NHU\xF9` tail signature (`0x07FF84`/`0x0FFF84`/`0x13FF84`/`0x17FF84`),
  reads low-ROM security words (`key32@0x5FE0`, `a@0x6F2E`, `0x6080`/`0x6280`),
  and automatically detects when an ECU is stuck in low-ROM bootloader
  (`in_bootloader=True`, where `SID 0x23` returns NRC `0x11`).
- **Read (`read`, `read-eeprom`):** fast `10 FA` RAM-kernel v1.1 ISO-TP
  Multi-Frame ROM read (`0xA8 READ_MEM` up to 496 B/PDU + `0xA9 CRC16_MEM`
  verification + clean `0xA7` WDT reboot), with automatic fallback to native CAN
  Application `10 FB -> SID 0x23` (63 bytes max per request, also selectable via
  `--legacy-read`) if `10 FA` entry is rejected, plus the 4 KiB Serial EEPROM
  virtual mirror (`0xFFFE0000..0xFFFE0FFF`), automatic chunk retry, and atomic
  SHA-256-verified output files.
- **Write (`write`):** native low-ROM NERS protocol (`10 85 -> 27 81/82 ->
  31 81 82/81 F0 5A -> 34 82/81 -> 31 82 -> 34 83 -> 10 81`) with 2-round
  Feistel encryption (`key32@0x5FE0`), CRC-16-CCITT (`0xF0B8`), idempotent
  same-address block retry (`addr == prev_addr`), mandatory low-ROM
  `[0x0000..0x81FF]` immutability check, dual-`SUM16` verification, and fast
  calibrations-only mode (`--cal-only`, `34 81`, `[0x8200..0x1FFFF]`). Note:
  standalone CLI validates bootloader dual-`SUM16` and boot headers; ensure
  application `runtime32` checksums (`patches/checksum-layouts.toml`) are
  updated by your ROM editor before flashing.
- **Recovery (`recover`):** recovers an ECU stuck in low-ROM bootloader after
  an interrupted erase/write using `key32@0x5FE0` extracted from a local
  known-good backup image.
- **RAM-kernel loader (`upload_ram_kernel`):** native `10 FA -> 27 FA/FB ->
  34 80 -> 31 82` uploader with RIPEMD-160 trailer framing (`0xFFFF8500..0xFFFFBD00`).
- **Hardware ISO-TP (`gs_usb` / `candlelight-isotp`):** automatically detects
  patched `candleLight` firmware advertising `GS_USB_BREQ_ISOTP_INFO` (`0x50`)
  when opened with `--interface gs_usb`, offloading `FF/CF/FC` (`30 01 00`)
  turnarounds onto the adapter MCU while falling back to software ISO-TP on
  stock `candleLight` devices.

## Usage

```bash
# Simulated end-to-end check (no hardware required)
uv run python -m tools.hitachi_flasher --simulate ident
uv run python -m tools.hitachi_flasher --simulate read -o /tmp/sim.bin

# Live CAN (read-only by default; writes require --allow-write)
uv run python -m tools.hitachi_flasher --interface pcan --channel PCAN_USBBUS1 ident
uv run python -m tools.hitachi_flasher --interface gs_usb --channel 0 ident
uv run python -m tools.hitachi_flasher --interface pcan --channel PCAN_USBBUS1 read -o stock.bin
uv run python -m tools.hitachi_flasher --interface pcan --channel PCAN_USBBUS1 write tune.bin --dry-run
```
