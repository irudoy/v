# Hitachi SH7058 / SH7059 Native CAN Flashing Library (`tools/hitachi_flasher`)

Transport-agnostic, zero-Qt, zero-driver-dependency flashing protocol library
and silicon-faithful ECU simulator for Hitachi/Nissan SH7058 (1 MiB, e.g.
`JK08A`/`JK00D`/`JK78C`) and SH7059 (1.5 MiB, e.g. `1ME3B`/`1ND0A`) CAN ECUs.

Protocol specification: `defs/analysis/runtime/JK08A.bootloader.md`.

## Architecture

- **Protocol library in `nulz-org/vq`:** `tools/hitachi_flasher/` owns the
  Nissan/Hitachi wire protocols (`protocol*.py`, `crypto.py`, `eep_kernel_*`,
  pure `isotp.py` abstractions) and the in-memory `HitachiEcuSimulator`
  (`simulator*.py`) used by offline tests and fault-recovery verification.
- **Host adapter transports in `nulz-org/studio`:** live hardware CAN and
  ISO-TP drivers (`python-can`, `gs_usb` / `candlelight-isotp`, `sm2`,
  `j2534`, `serial-kline`) and the interactive flashing UI live in
  [`nulz studio`](https://github.com/nulz-org/studio).
- **Plugin bridge (`nulz.vq`):** `tools/nulz_vq_plugin/flashers.py` bundles
  this package into the `nulz.vq` plugin archive and connects
  `HitachiCanFlasher` strictly through `nulz_studio_sdk.TransportConnection` and
  `nulz_studio_sdk.IsoTpRequestClient`.

## Capabilities

- **Identify (`identify`):** reads `21 10/81/83/FE/F1`, auto-detects flash size
  via the `NHU\xF9` tail signature (`0x07FF84`/`0x0FFF84`/`0x13FF84`/`0x17FF84`),
  reads low-ROM security words (`key32@0x5FE0`, `a@0x6F2E`, `0x6080`/`0x6280`),
  and detects when an ECU is stuck in low-ROM bootloader (`in_bootloader=True`,
  where `SID 0x23` returns NRC `0x11`).
- **Read (`read_rom`, `read_eeprom`, `run_eeprom_kernel_read`):** fast `10 FA`
  RAM-kernel v1.1 ISO-TP Multi-Frame ROM read (`0xA8 READ_MEM` up to 496 B/PDU
  + `0xA9 CRC16_MEM` verification + clean `0xA7` WDT reboot) with automatic
  fallback to native CAN Application `10 FB -> SID 0x23` (63 bytes max per
  request), plus 4 KiB Serial EEPROM read/write via RAM-kernel or virtual
  mirror (`0xFFFE0000`/`0xFFF50000`), chunk retry, and atomic SHA-256-verified
  backups.
- **Write (`write_rom`, `write_calibrations`):** native low-ROM NERS protocol
  (`10 85 -> 27 81/82 -> 31 81 82/81 F0 5A -> 34 82/81 -> 31 82 -> 34 83 ->
  10 81`) with 2-round Feistel encryption using the ECU's live `key32@0x5FE0`
  (logging an advisory warning when the target image carries a different
  low-ROM key), CRC-16-CCITT (`0xF0B8`), idempotent same-address block retry
  (`addr == prev_addr`), immutable low-ROM `[0x0000..0x81FF]` preservation,
  dual-`SUM16` verification, synthetic `.dat` donor-prefix and blank
  `23710-1UX0E` (`6GG*`) fail-closed safety guards, and fast calibrations-only
  mode (`34 81`, `[0x8200..0x1FFFF]`) gated by live `10 FB -> 0x23` preflight
  verification across the full calibration header `[0x008202..0x008219]` and
  code-region probes (`SUM16_B`/code head, dynamic patch magics, MSCF addresses,
  and optional `runtime32` layout fields).
- **Recovery (`recover_ecu`):** recovers an ECU stuck in low-ROM bootloader
  after an interrupted erase/write using `key32@0x5FE0` extracted from a local
  known-good backup image.
- **RAM-kernel loader (`upload_ram_kernel`):** native `10 FA -> 27 FA/FB ->
  34 80 -> 31 82` uploader with RIPEMD-160 trailer framing
  (`0xFFFF8500..0xFFFFBD00`).

## Verification

```bash
# Run offline Hitachi flasher protocol, EEPROM RAM-kernel, and fault-recovery tests
uv run pytest -q tools/hitachi_flasher/tests tools/tests/test_nulz_vq_flashers.py

# Build the self-contained nulz.vq plugin archive for nulz studio
uv run python -m tools.nulz_vq_plugin.build_plugin_zip --output tmp/nulz-plugin-vq
```
