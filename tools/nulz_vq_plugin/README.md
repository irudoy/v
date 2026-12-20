# `nulz.vq` - Nissan VQ HR / Hitachi Platform Plugin

Self-contained external platform plugin (`id = "nulz.vq"`) implementing the
`nulz` Plugin API v1.0 contract for Nissan/Infiniti VQ25HR, VQ35HR, and
VQ37VHR vehicles (Hitachi SH7058/SH7059 ECUs and RE5R05A Bosch MPC555 5AT
TCMs).

## Capabilities

- **Protocols (`protocol`)**:
  - `vq-telemetry-v3` - High-rate CAN Telemetry v3 (`0x6F0..0x6F9`) plus stock
    Nissan powertrain/chassis CAN frames.
  - `nissan_ncs` - Nissan NCS / KWP2000 over ISO-TP CAN (`0x10 0xC0`, `0x22`
    DIDs, `0x21` LIDs, `0xAC` Dynamic LID fast-poll, `0x30` Active Tests,
    `0x3B` Work Support, `0x17`/`0x14` DTCs).
- **CAN Frame Decoder (`can_decoder`)**:
  - `nulz.vq.can_v3` - Schema-driven `0x6F0..0x6F8` telemetry, `0x6F9` Dynamic
    Watch, and stock Nissan CAN frame decoding (`0x002`, `0x160`, `0x174`,
    `0x176`, `0x177`, `0x180`, `0x182`, `0x239`, `0x280`, `0x284`, `0x285`,
    `0x2A0`, `0x2B4`, `0x354`, `0x421`, `0x551`).
- **ROM Checksums (`checksum`)**:
  - `hitachi-sh705x` - Authoritative Hitachi SH7058/SH7059 `sum16` +
    `runtime32` verification and recalculation.
  - `nissan-std` - RomRaider XML Nissan `std` / `alt` / `alt2` 32-bit SUM/XOR
    and SH705x dual `sum16` checksums.
- **ECU & TCM Flashers (`flash`)**:
  - `hitachi.can_native` - Bundled `hitachi_flasher` backend (`10 FB`/`0x23`
    ROM read, `10 85`/`34 81`/`34 82` write & low-ROM recovery, `10 FA` 4 KB
    ST M95320 EEPROM RAM-kernel, WDT reboot).
  - `nissan.tcm.re5r05a_mpc555` - Read-only RE5R05A Bosch MPC555 5AT TCM
    K-Line KWP2000 dumper (`448 KiB` flash).
- **Live Tuning (`live_tuning`)**:
  - `vq.ramtune_v1` (`VqLiveTuningProvider`) - Dynamic RamTune (`vq_ramtune_v1`)
    real-time RAM calibration over CAN (`base+0x0F` control / `base+0x0E`
    response, default `0x6FF`/`0x6FE`) with lockstep transport, `LTCF` build
    fingerprint verification, atomic redirect pool & paired Dual-MAF/mirror
    slot management, direct scalar and active Map Switching limiter shadows,
    readback verification, Region 0/1/2/3 reconnect recovery, and fail-closed
    bus disconnect / ECU reset disarming.
- **Workspace & Dyno Presets (`preset`)**:
  - `VQ HR Standard` 3-tab workspace layout (Primary, Extended, Dynamics),
    bank-average/delta virtuals, channel descriptions, and short formula
    aliases.
  - Road Dyno profiles: `vq25hr_v36_5at` (V36 Skyline 250GT 5AT) and
    `vq37vhr_370z_6mt` (Nissan 370Z 6MT).
- **Event Rules (`event_rule`)**: Knock retard, MAP switch, and Rolling Launch
  phase transition detectors.
- **Axis Bindings (`axis_binding`) & LogParam Aliases (`logparam_alias`)**:
  - Declarative QH0 Flow Quantity / Flow Potential live map-tracker rules.
  - `X_VQ_*` RomRaider logger parameter aliases.
- **Diagnostics (`diagnostics`)**: Nissan VQ HR / Hitachi manufacturer DTC
  descriptions (`P1078`, `P1084`, `P1148`, `P1168`, `P1212`, `P1610`, `P1614`,
  `U1000`, `U1001`, and related VTC/VVEL/NATS/TCM codes).
- **MCP Extension (`mcp_extension`)**: VQ HR platform prompt context plus
  optional read-only `vq_kb` and `vq_consult` proxy servers (activated only
  when a local `vq` repository checkout is configured or discovered).

## Building the Release Archive

Run from the `vq` repository root:

```bash
python3 tools/nulz_vq_plugin/build_plugin_zip.py --output dist/nulz-plugin-vq
```

This creates two deterministic release artifacts:

- `dist/nulz-plugin-vq/nulz-plugin-vq-v1.0.0.zip` - Self-contained plugin
  package bundling the Python plugin modules, relocatable `hitachi_flasher/`,
  self-contained `live_tuning_protocol.py`, and `data/` (`pack.toml`,
  `can-telemetry-schema.json`, `can-telemetry-watch-catalog.json`,
  `rom-defs/*.romdef.json`).
- `dist/nulz-plugin-vq/SHA256SUMS.txt` - Fail-closed SHA-256 manifest required
  by the `nulz` plugin catalog installer.

## Publishing to GitHub Releases

1. Bump `version` in `tools/nulz_vq_plugin/plugin.toml` and `VQ_PLUGIN_VERSION`
   in `tools/nulz_vq_plugin/plugin.py`.
2. Build the archive and checksums with `build_plugin_zip.py`.
3. Create a GitHub Release in `nulz-org/vq` (for example tag
   `nulz-plugin-vq-v1.0.0` or `v1.0.0`) and upload both
   `nulz-plugin-vq-v<version>.zip` and `SHA256SUMS.txt` as release assets.

## Installing in `nulz`

1. Open `nulz` and choose **Tools -> Plugins... -> Catalog**.
2. Select **Nissan VQ HR / VHR ECU Suite (`nulz.vq`)** and click **Install**.
3. `nulz` resolves the latest compatible GitHub Release in `nulz-org/vq`,
   verifies `SHA256SUMS.txt` (fail-closed), runs `verify_plugin_contract()`,
   unpacks the plugin atomically, and loads it immediately without restarting.

## Optional Local Overrides

- `NULZ_VQ_DATA_PACK` (or plugin setting `data_pack_path`): point to a custom
  data-pack directory or `pack.toml` overriding the bundled `data/` files.
- `NULZ_VQ_REPO_ROOT` (or plugin setting `vq_repo_root`): point to a local `vq`
  checkout to activate the read-only `vq_kb` and `vq_consult` MCP proxy servers.
