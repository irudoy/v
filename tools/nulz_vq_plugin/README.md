# `nulz.vq` - Nissan VQ HR / Hitachi Platform Plugin

Self-contained external platform plugin (`id = "nulz.vq"`) implementing the
`nulz` Plugin API v1.0 contract (`nulz-studio-sdk` + `nulz-telemetry`) for
Nissan/Infiniti VQ25HR, VQ35HR, and VQ37VHR vehicles (Hitachi SH7058/SH7059
ECUs and RE5R05A Bosch MPC555 5AT TCMs).

## Capabilities

- **Protocols (`protocol`)**:
  - `vq-telemetry-v3` - High-rate CAN Telemetry v3 (`0x6F0..0x6F9`) plus stock
    Nissan powertrain/chassis CAN frames.
  - `nissan_ncs` - Nissan NCS / KWP2000 over ISO-TP CAN (`0x10 0xC0`, 72
    verified `0x22` DIDs, `0x21` LIDs, `0x2C` Dynamic LID fast-poll
    (`0xE0..0xEF`) across 9 SH7058/SH7059 layouts, `0x30` Active Tests,
    `0x31`/`0x32` Routine Control, `0x3B` Work Support incl. `3B 81` VIN
    write, `0x17`/`0x18`/`0x19`/`0x14` DTCs).
  - `nissan-tcm-kline` - Nissan RE5R05A Bosch MPC555 5AT TCM K-Line KWP2000
    diagnostics (`target 0x18`, `0x18`/`0x17` Read DTC, `0x14` Clear DTC,
    `0x1A` ECU ID).
- **CAN Frame Decoder (`can_decoder`)**:
  - `nulz.vq.can_v3` - Schema-driven `0x6F0..0x6F8` telemetry, `0x6F9` Dynamic
    Watch, and stock Nissan CAN frame decoding (`0x002`, `0x160`, `0x174`,
    `0x176`, `0x177`, `0x180`, `0x182`, `0x239`, `0x280`, `0x284`, `0x285`,
    `0x2A0`, `0x2B4`, `0x354`, `0x421`, `0x551`).
- **Synthetic Demo Source (`demo_source`)**:
  - `nulz.vq.can_v3_demo` (`VqDemoSourceProvider`) - RX-only deterministic
    32-second VQ HR drive cycle emitting valid `0x6F0..0x6F8` Telemetry v3
    frames (`schema_crc16 == 0x94E7`) and all 16 stock Nissan CAN frames
    through `VqCanFrameDecoder`, driving every widget, `fx:*` virtual, alert,
    and `VqEventRuleProvider` transition in `VQ HR Standard`.
- **ROM Checksums (`checksum`)**:
  - `hitachi-sh705x` - Authoritative Hitachi SH7058/SH7059 `sum16` +
    `runtime32` verification and recalculation.
  - `nissan-std` - RomRaider XML Nissan `std` / `alt` / `alt2` 32-bit SUM/XOR
    and SH705x dual `sum16` checksums.
- **ECU & TCM Flashers (`flash`)**:
  - `hitachi.can_native` - Bundled `hitachi_flasher` backend (`10 FB`/`0x23`
    ROM read, `10 85`/`34 81`/`34 82` write & low-ROM recovery with live ECU
    `key32@0x5FE0` cross-flash encryption, `_primed_baseline` precedence with
    live `probe_cal_only_eligible()` verification, synthetic `.dat` donor-prefix
    safety guards, `10 FA` 4 KB ST M95320 EEPROM RAM-kernel, WDT reboot).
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
- **Axis Bindings (`axis_binding`)**:
  - Declarative QH0 Flow Quantity / Flow Potential live map-tracker rules.
- **Diagnostics (`diagnostics`)**:
  - VQ HR / VHR diagnostic module targets (`diagnostic_targets()`) for the
    generic `nulz` DTC Manager: ECM (`0x7E0/0x7E8`), 7AT/CAN TCM
    (`0x7E1/0x7E9`), ABS/VDC/TCS (`0x740/0x760`), Combination Meter
    (`0x743/0x763`), BCM (`0x745/0x765`), IPDM E/R (`0x74D/0x76D`), and
    RE5R05A 5AT TCM K-Line (`0x18`).
  - Nissan VQ HR / Hitachi / RE5R05A / chassis / body / CAN manufacturer DTC
    description catalog (`P1xxx`/`P2xxx`, `C11xx`, `B2xxx`, `U1000`+).
- **Bundled Data Pack & ROM Definitions (`rom_definition_source`)**:
  - `data/pack.toml` declares the bundled data-pack metadata (`id`, `name`,
    `rom_defs_name`, `version`) and asset paths alongside the sharded
    `data/rom-defs/` bundle.
  - `nulz studio` resolves the sharded ROM definition source via
    `register_rom_definition_source()` and `data/pack.toml` (`rom_defs`);
    plugin identity (`id`, `name`, `version`) comes from `plugin.toml`
    (`PluginRecord.manifest`), and **Protocol & Schema Info** renders the
    active ROM definition pack name and version.
- **MCP Extension (`mcp_extension`)**: VQ HR platform prompt context plus
  optional read-only `vq_kb` and `vq_consult` proxy servers (activated only
  when a local `vq` repository checkout is configured via `NULZ_VQ_REPO_ROOT`
  or auto-discovered).

## Building the Release Archive

Run from the `vq` repository root:

```bash
uv run python -m tools.nulz_vq_plugin.build_plugin_zip --output dist/nulz-plugin-vq
```

For stdlib-only release environments without syncing the uv project, pass
`PYTHONPATH=tools/romcore/src`:

```bash
PYTHONPATH=tools/romcore/src uv run --no-project python -m tools.nulz_vq_plugin.build_plugin_zip --output dist/nulz-plugin-vq
```

This creates two deterministic release artifacts:

- `dist/nulz-plugin-vq/nulz-plugin-vq-v<version>.zip` - Self-contained plugin
  package bundling the Python plugin modules, relocatable `hitachi_flasher/`,
  relocatable `vq_protocols/` (`crc16.py`, `live_tuning_protocol.py`), and
  `data/` (`pack.toml`, `can-telemetry-schema.json`, `vq-telemetry-def.json`,
  `can-telemetry-watch-catalog.json`, `vq-dtc-catalog.json`,
  `rom-defs/*.romdef.json`).
- `dist/nulz-plugin-vq/SHA256SUMS.txt` - Fail-closed SHA-256 manifest required
  by the `nulz` plugin catalog installer.

## Versioning and Publishing to GitHub Releases

Every change to `tools/nulz_vq_plugin/` or its bundled `data/` assets
(`defs/telemetry/`, `defs/rom-defs/`) must bump the
plugin SemVer in both `tools/nulz_vq_plugin/plugin.toml` (`version`) and
`tools/nulz_vq_plugin/plugin.py` (`VQ_PLUGIN_VERSION`) before merging to
`master`:

1. Bump `version` in `tools/nulz_vq_plugin/plugin.toml` and `VQ_PLUGIN_VERSION`
   in `tools/nulz_vq_plugin/plugin.py` (patch for fixes, minor for features/data
   additions, major for breaking host compatibility).
2. Build the archive and checksums with `build_plugin_zip.py` (also automated
   by the `Release artifacts` GitHub Actions workflow on `master`).
3. Upload both `nulz-plugin-vq-v<version>.zip` and `SHA256SUMS.txt` as release
   assets.

## Installing in `nulz`

1. Open `nulz` and choose **Tools -> Plugins... -> Catalog**.
2. Select **Nissan VQ HR / VHR ECU Suite (`nulz.vq`)** and click **Install**.
3. `nulz` resolves the latest compatible GitHub Release in `nulz-org/vq`,
   verifies `SHA256SUMS.txt` (fail-closed), runs `verify_plugin_contract()`,
   unpacks the plugin atomically, and loads it immediately without restarting.

## Configuration and Developer Overrides

The CAN Telemetry v3 / Live Tuning wire contract (`0x6F0..0x6F9`, response
`0x6FE`, control `0x6FF`) is fixed by the firmware and shown read-only in
**Protocol & Schema Info** alongside the active ROM definition pack and bundled
asset status. The plugin does not register an editable end-user Settings tab.

Developer-only local overrides are supported via environment variables (and
repository auto-discovery):

- `NULZ_VQ_DATA_PACK`: point to a custom data-pack directory or `pack.toml`
  overriding the bundled `data/` files.
- `NULZ_VQ_REPO_ROOT`: point to a local `vq` checkout to activate the read-only
  `vq_kb` and `vq_consult` MCP proxy servers.
