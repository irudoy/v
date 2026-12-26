<div align="center">

<img src="docs/assets/logo.svg" width="96" alt="nulz vq logo" />

# nulz vq

**Open-source ECU tuning, custom firmware patches, high-speed telemetry, and reverse-engineering platform for Nissan/Infiniti Hitachi CAN ECUs (VQ25HR, VQ35HR, VQ37VHR).**
Calibrate factory maps, switch maps in-vehicle, tune live in RAM, log high-rate engine data, build custom patched ROMs, and flash or clone ECUs directly through <a href="https://github.com/nulz-org/studio">nulz studio</a>.

<p>
  <a href="https://nulz-org.github.io/vq/">
    <img src="docs/assets/ecu-architecture.png" width="100%" alt="Hitachi SH7058 and SH7059 ECU firmware architecture graph derived from the nulz vq knowledge base" />
  </a>
</p>

</div>

> [!WARNING]
> This is a personal research project.
> Use it at your own risk. A bad flash or calibration can brick the ECU, damage
> the engine, or make the car unsafe to drive. Have all calibration work performed
> by a qualified tuner. Validate the exact image and ECU on a bench before road use.

**Contents:** [Features](#features) · [ECU and vehicle support](#ecu-and-vehicle-support) · [Engineering platform](#engineering-platform) · [Quick start](#quick-start) · [Build and verify](#build-and-verify) · [Continuous verification](#continuous-verification) · [Release artifacts](#release-artifacts) · [Repository map](#repository-map) · [Contributing](#contributing) · [License](#license)

## Features

Platform capabilities for Nissan and Infiniti VQ25HR, VQ35HR, and VQ37VHR Hitachi CAN ECUs. Status: ✅ Implemented · 🛠️ In development · ⏳ Planned. Plans may change; see [ECU and vehicle support](#ecu-and-vehicle-support) and the [full support matrix](rom-images/support-matrix.md#feature-targets) for per-ROM coverage.

| Feature | Status | What you can do |
| --- | :---: | --- |
| [**Map Switching**](patches/map_switching/map-switching-selector.md) | ✅ | Switch between 5 calibration slots using steering wheel buttons or pedals, with dashboard feedback and optional persistence across ignition cycles. |
| [**ECU Maps & Parameters**](defs/README.md) | ✅ | Edit factory engine maps (fuel, ignition, CVTC/VVEL, throttle, idle, torque, cooling fan PWM and relay staging, gear ratios and final drive), calibration parameters, configuration switches, and individual DTC controls. |
| [**Live Tuning**](patches/live_tuning/live-tuning.md) | ✅ | Edit maps and parameters in ECU RAM while the engine is running, without reflashing. |
| [**High-Speed Telemetry**](patches/can_telemetry/can-telemetry.md) | ✅ | Monitor and log high-rate engine data and custom memory watches in real time as you tune. |
| [**Launch Control**](patches/launch_control/launch-control.md) | ✅ | Set stationary two-step RPM from the steering wheel with tachometer feedback, or hold a target speed for a rolling launch. |
| [**Rotational Idle**](patches/rotational_idle/rotational-idle.md) | ✅ | Enable rotating cylinder fuel-cut idle per map with configurable target RPM, idle airflow addition, and fixed ignition timing. |
| [**ECU Flashing, Cloning & Immobilizer**](tools/hitachi_flasher/README.md) | ✅ | Read, write, and recover full ECU ROMs and 4 KiB Serial EEPROM over CAN for ECU cloning, plus toggle the factory [Developer Immobilizer](patches/immo-off-developer-flag.md) flag. |
| [**nulz studio integration**](tools/nulz_vq_plugin/README.md) | ✅ | Edit maps, tune live, log telemetry, diagnose faults across vehicle modules, and flash the ECU in one app via [`nulz studio`](https://github.com/nulz-org/studio). |
| [**Service Functions (Work Support & Active Tests)**](defs/analysis/diagnostics/service-procedures-34-layouts.md) | ✅ | Factory CAN `0x3B` Work Support (idle air volume learn, self-learn reset, VIN write), `0x30` Active Tests (power balance, cooling fan, CVTC), and `0x31`/`0x32` Routine Control protocol layer and 34-layout specification. |
| [**5AT TCM Read**](tools/nulz_vq_plugin/README.md) | 🛠️ | Read RE5R05A Bosch MPC555 5AT transmission control module flash and diagnostics over K-Line. |
| **ECU Logic Builder** | ⏳ | Build custom ECU functions by connecting available signals, conditions, maps, and actions. |
| **Custom ROM Builder** | ⏳ | Choose firmware features and build a custom ROM directly in `nulz studio`. |
| **Configurable ECU I/O** | ⏳ | Assign spare ECU pins or repurpose existing inputs and outputs for external sensors and actuators. |
| **Boost & Shift Torque Control** | ⏳ | Control turbocharger boost pressure through the factory ECU and adjust torque and boost during gear changes. |
| **Per-Gear Rev and Boost Limits** | ⏳ | Configure separate rev limits and boost limits for each gear. |
| **Simplified Ignition Module** | ⏳ | Set base ignition timing in degrees and adjust timing corrections directly. |
| **MT Swap** | ⏳ | Adapt a factory automatic-transmission ECU for a manual transmission swap. |
| **Gauge Hijack** | ⏳ | Drive factory instrument cluster gauges with live ECU telemetry channels. |

## ECU and vehicle support

Match the exact ECU part number and ROM identity. Vehicle applications describe
the registered images. See [ROM provenance](rom-images/README.md#provenance-and-confidence)
for the evidence behind each application.

| Engine family | MCU & flash | Vehicles covered | Software support |
| --- | --- | --- | --- |
| **VQ25HR** | SH7058 (1 MiB) | Nissan Skyline V36 250GT; Infiniti G25 (V36), EX25 (J50), M25 (Y51) | ✅ (`7mfk`: full 5-layer runtime; facelift `1nh0c`/`1nh0d`/`1nf2d`/`1mb6a`/`jl20a`: editor definitions only) |
| **VQ35HR** | SH7058 (1 MiB) | Nissan Skyline V36 / PV36 350GT; Infiniti G35 / G35x (V36), EX35 (J50), FX35 (S51) | ✅ (`8mfk`: Map Switching + editor defs; other SH7058 HR layouts: editor definitions only) |
| **VQ37VHR** (early) | SH7058 (1 MiB) | Infiniti G37 Coupe (CV36, 2008-2009) | ✅ (`jk78c`: Map Switching + editor defs; `jk71b`/`jk75c`: editor definitions only) |
| **VQ37VHR** (late) | SH7059 (1.5 MiB) | Nissan 370Z (Z34 / NISMO), Skyline Coupe CKV36, Fuga KY51; Infiniti G37 / Q40 / Q60 (V36 / CV36 / HV36 / IPL), EX37 (J50), FX37 / QX70 (S51), M37 / M37x (Y51) | ✅ (`1me3b`: Map Switching + Live Tuning; `1nd`/`1ek7a`: Map Switching; other 14 SH7059 layouts: editor definitions only) |

The full list of registered layouts, ROM IDs, and per-feature target statuses is
generated from `kb/` in the [full support matrix](rom-images/support-matrix.md#feature-targets).
See [hardware results](patches/hardware-results.toml) for per-image bench and
vehicle test evidence.

## Engineering platform

| Component | Details |
| --- | --- |
| **Agent-first firmware analysis** | Structured [knowledge base](tools/kb/README.md) (`kb` CLI and MCP), Memgraph index, cross-ROM anchor homology, and interactive [ROM atlas](https://nulz-org.github.io/vq/) designed to be driven directly by coding agents via [`AGENTS.md`](AGENTS.md) |
| **Generated editor definitions** | Sharded project-native JSON pack in [`defs/rom-defs/`](defs/README.md) for [`nulz studio`](https://github.com/nulz-org/studio) via the [`nulz.vq`](tools/nulz_vq_plugin/README.md) plugin, covering calibration tables, axes, switches, and DTC controls per registered ROM |
| **ROM builder & calibration transfer** | Deterministic [ROM builder](patches/rom-builder.md) with SH-2E patch composition, calibration extraction/transfer, checksum verification, runtime profiles, and reproducible build manifests |
| **GNU SH-2E firmware simulator** | Instruction-level [GNU SH-2E simulator](tools/sh_elf_run/README.md) binding exact ROM patch bytes to independently assembled fixtures across branch outcomes, delay slots, and call/return paths |

## Quick start

### 0. Use a coding agent (recommended)

The repository is built around an agent-first workflow. The fastest way to
investigate a firmware routine, onboard a new stock ROM, trace a calculation
chain, or build a custom patch is to open the repo in a coding agent and point
it at your task. The agent reads [`AGENTS.md`](AGENTS.md), queries the
structured knowledge base via `uv run kb`, and runs the repository checks and
generators automatically.

### 1. Prerequisites

Install Git, Make, [`uv`](https://docs.astral.sh/uv/), and Docker with Compose
for the analysis workspace. Install Node.js and npm for the atlas and pin-tracer
checks and Poppler (`pdftotext` and `pdfinfo`) for the diagnostic source checks.

### 2. Initialize the workspace

```sh
make setup
uv run kb brief
```

`make setup` installs the locked Python environment and builds the local
Memgraph index. The
[tool index](tools/README.md#local-deployment) lists task-specific dependencies,
including Ghidra with JDK 21 for new structure exports and the PEAK driver for
live PCAN-USB capture.

## Build and verify

Use a registered stock ROM and the definition for its exact identity.
[ROM intake](rom-images/new-rom-intake.md) describes how to register a new
stock read. [Definition generation](tools/mapkit/README.md) and the
[analysis pipeline](tools/map-analysis-pipeline.md) describe where to record
reviewed findings and how to regenerate their projections.

```sh
make rom-verify INPUT=STOCK.bin
make rom-build INPUT=STOCK.bin OUTPUT=tmp/output.bin
make rom-extract INPUT=tmp/tuned.bin \
  CALIBRATION=tmp/tuned-calibration.toml PROFILE=tmp/tuned-profile.toml
make rom-calibrate INPUT=tmp/output.bin \
  CALIBRATION=tmp/tuned-calibration.toml OUTPUT=tmp/calibrated.bin
make preflash INPUT=tmp/calibrated.bin ROM=JK08A
make flash-kit ROM=JK08A PROFILE=tmp/profile.toml FROM_IMAGE=tmp/prev.bin \
  OUTPUT_DIR=tmp/jk08a-flash-kit NAME=1JK08A-tune RELEASE=latest
```

The [builder guide](patches/rom-builder.md) covers runtime profiles, calibration
transfer, and supported targets. Keep tuned images and profiles outside Git.

Before flashing, run `make preflash` (or build directly with `make flash-kit`).
It rebuilds the image byte for byte in memory from the matching stock ROM and
verifies that tracked firmware paths (`patches/`, `defs/telemetry/`,
`defs/rom-supersessions.toml`, `defs/registries/vq37-native-fuel-cut.toml`,
`tools/romcore/`, `tools/protocols/`, `tools/rom_supersessions.py`,
`tools/sh_elf_run/`, `rom-images/`) are clean. Pass `PREFLASH_ARGS=--local-gates` to run the ROM
patch tests and SH-2E simulator gate locally, or `PREFLASH_ARGS=--image-only`
for the offline binary check alone (by default, `preflash` checks the latest
green `Verify` CI run via `gh` when authenticated). Actual flashing uses a
separate tool and its supported OBD interface.

```sh
make check
make test
make verify
```

- `make check` validates static analysis, tracked sources, generated
  projections, payload locks, and the ROM atlas (using a populated Memgraph
  instance). Use `make static-check`, `make source-check`, `make graph-check`,
  and `make payload-check` to run individual lanes.
- `make test` runs the fast offline Python tests (excluding `slow` and `graph`)
  and the pin-tracer tests. `make test-full` adds the slow and Memgraph-backed
  Python tests.
- `make verify` runs the firmware gate, checks, and full tests.

Run `make help` for targets and options, including definition generation and
the ROM atlas.

## Continuous verification

The [Verify workflow](.github/workflows/verify.yml) runs on pull requests
targeting `master`, on pushes to `master`, and on manual dispatch. Pull
requests always run `Static analysis` (`make static-check`) and `Source checks`
(`make source-check`), and route `Firmware gate`, `Graph checks and tests`,
offline test shards (excluding `@pytest.mark.slow`), and `Pin-tracer JS tests`
based on changed paths. Pushes to `master` and manual dispatch run the complete
verification contract across all shards, slow tests, firmware gate, and ROM
atlas publication. Select `full` on manual dispatch to rebuild the graph from
an empty instance. Run `make hooks-install` to enable the local pre-commit
checks.

| Check outside the standard CI run | Where to run it |
| --- | --- |
| Tests that use local road captures or images | Local `make verify` with the matching inputs |
| `uv run python -m tools.check_projection_contract --run` | Manual run with all registered sources, including `VQ_OBD2TOOLS_SOURCE` |

## Release artifacts

The [Release artifacts workflow](.github/workflows/release-artifacts.yml)
publishes the editor definitions archive (`vq-defs-<sha8>.zip`), the external
`nulz.vq` plugin archive (`nulz-plugin-vq-v<version>.zip`), and
`SHA256SUMS.txt` for a successful `Verify` run at the current `master` commit.
Manual dispatch on `master` requires a successful `Verify` run for the same
commit. The tag uses the commit's UTC timestamp and first eight SHA characters
in `build-YYYYMMDD-HHMMSS-<sha8>` format. The release notes include the changes
since the previous build tag and the download checksums.

The definitions ZIP preserves the `defs/` directory and includes its README and
the sharded `defs/rom-defs/` pack (`index.json`, `<layout>.romdef.json`, and
`supersessions.romdef.json`).
`VERSION.txt` records the source commit and `MANIFEST.json` lists the SHA-256
of each archived payload. Build the same ZIP locally with
`uv run python -m tools.ci.package_defs --output tmp/defs.zip`.

The `nulz.vq` plugin archive packages VQ HR telemetry, the Hitachi CAN flasher,
ROM checksums, Live Tuning, workspace presets, and the bundled VQ data pack for
the standalone [`nulz studio`](https://github.com/nulz-org/studio) workbench.
Build the same archive and checksum manifest locally with
`uv run python -m tools.nulz_vq_plugin.build_plugin_zip --output tmp/nulz-plugin`.

## Repository map

| Path | Contents |
| --- | --- |
| [`defs/`](defs/README.md) | Generated sharded editor definitions (`rom-defs/`), reviewed registries, and architecture maps |
| [`patches/`](patches/rom-builder.md) | SH-2E patch specifications, Map Switching, Launch Control, Live Tuning, Rotational Idle, CAN telemetry, ROM builder, and hardware test records |
| [`rom-images/`](rom-images/README.md) | Stock ROM catalog (`roms.csv`), provenance records, support matrix, intake guide, and homology data |
| [`refs/`](refs/README.md) | Reference manuals, diagnostic cross-checks, and extraction provenance |
| [`tools/`](tools/README.md) | Knowledge base CLI (`kb`), `mapkit`, `romviz` atlas, `nulz.vq` plugin builder, GNU SH-2E simulator (`sh_elf_run/`), Memgraph loaders, and log tools |
| [`Makefile`](Makefile) | Entry points for setup, ROM build/preflash/flash-kit, checks, test tiers, and full verification |

## Contributing

Pull requests and feedback are welcome. Small fixes, documentation,
reproducible firmware findings, and reports from bench or road tests are all
useful. For a ROM-specific report, include the ECU part number, ROM ID, and
the steps or conditions that reproduce the result. Open an
[issue](https://github.com/nulz-org/vq/issues) for feedback or a bug report.

## License

This project is **free for noncommercial use** under the
[PolyForm Noncommercial License 1.0.0](LICENSE):

- **You can** use, study, modify, and share the code for personal, hobby,
  research, educational, charitable, or other noncommercial purposes.
- **You must** include a copy of [LICENSE](LICENSE) (or its URL) and keep
  existing notices whenever you distribute copies or derivative works.
- **You can't** use, distribute, or bundle this project for commercial
  purposes, sell firmware or paid flashing/tuning services built from it, or
  include it in a for-profit product without separate written permission.

Third-party firmware and reference materials remain subject to their respective
terms.

> Required Notice: Copyright 2026 Ivan Rudoy
