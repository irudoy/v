# Tool index

The canonical reverse-engineering path is headless:

```text
stock ROM + tracked annotations
  -> Ghidra structure exports, normalized as L0 in ../l0/
  -> reproducible Memgraph query index
  -> reviewed definition and ledger projections
```

Ghidra projects, third-party applications, and research exports are
machine-local; the L0 exports of every layout are tracked in `../l0/`, and the
loaders read them. Loaders never promote graph structure to firmware semantics;
durable claims remain in tracked CSV, TOML, assembly, and specifications.

## Navigation

| Area | Responsibility | Contract |
|---|---|---|
| Ghidra | Import ROMs, recover structure, export calls/xrefs, inspect addresses, and run p-code fixtures | [`ghidra/README.md`](ghidra/README.md) |
| Memgraph | Validate tracked sources, ingest ROM and diagnostic layers, audit provenance, query relationships, and back up graph state | [`memgraph/README.md`](memgraph/README.md) |
| Knowledge model | Specify the per-layout symbols, meanings, links, and evidence, the `kb` entry point, and the transition from the current registries | [`kb/SPEC.md`](kb/SPEC.md), [`kb/README.md`](kb/README.md) |
| Map analysis | Inputs, graph schema, current analysis stages, confidence, provenance, and reproducibility | [`map-analysis-pipeline.md`](map-analysis-pipeline.md) |
| Definitions | Project reviewed facts into `defs/vq-rom-defs.json`, compatibility RomRaider XML, and the map ledger | [`mapkit/README.md`](mapkit/README.md) |
| Diagnostics | Build, validate, ingest, and query factory and community diagnostic evidence | [`diagnostics/README.md`](diagnostics/README.md) |
| SH-2E execution | Independently assemble exact patch bytes and execute firmware behavior fixtures | [`sh-elf-run/README.md`](sh-elf-run/README.md) |
| Logs | Audit PEAK CAN traces and convert CONSULT-style CSV recordings to MegaLogViewer MLG | [`logs/README.md`](logs/README.md) |
| CAN dashboard | Display VQ custom telemetry through PCAN-USB on Windows and macOS | [`can_dashboard/README.md`](can_dashboard/README.md) |
| Hitachi CAN flasher | Standalone SH7058/SH7059 native CAN flasher (`10 FB`/`0x23` read, `10 85`/`34 81-82` write & recovery) | [`hitachi_flasher/README.md`](hitachi_flasher/README.md) |
| Pin tracer | Record reviewed ECM terminal-to-board-to-MCU continuity observations | [`pin-tracer/README.md`](pin-tracer/README.md) |
| ROM atlas | Generate an interactive flash layout from reviewed evidence and patch manifests | [`romviz/README.md`](romviz/README.md) |
| ROM homology | Measure exact ranges, fixed-address deltas, and relocated exact code windows across stock images | [`../rom-images/README.md#homology-baseline`](../rom-images/README.md#homology-baseline) |
| Vendor catalog | Rebuild the machine-readable vendor vocabulary used by map analysis | [`../refs/vendor/README.md`](../refs/vendor/README.md) |
| ROM composition | Build and verify complete exact-family runtime images | [`../patches/rom-builder.md`](../patches/rom-builder.md) |

## Tracked components

| Path | Role |
|---|---|
| `rom_sources.py` | Resolve ROM identities, canonical annotation inheritance, exact images, the L0 of each ROM's layout, curated function names, and the research export root |
| `diagnostic_context.py` | Render reviewed diagnostic bindings for definition and ledger projections |
| `ghidra/*.java` | Deterministic GhidraScript extraction, inspection, and p-code fixtures |
| `ghidra/export-l0.sh` | Export, normalize, and compare the L0 of one layout |
| `kb/src/kb/` | The `kb` entry point: the `l0` check, literal pairing, `site:` reproduction, and `kb code` |
| `memgraph/ingest.py` | Complete preflight and ordered ingestion for one ROM |
| `memgraph/ingest_diagnostics.py` | Validate and ingest the global diagnostic corpus |
| `mapkit/build_rom_defs.py` | Emit the primary `defs/vq-rom-defs.json` definition pack from shared target models |
| `mapkit/emit_def.py` | Build shared target definition models and emit compatibility-only RomRaider XML |
| `mapkit/definition_targets.py` | Bind target editor identity and stock ROM to canonical exact-code definition sources |
| `mapkit/definition_projections.py` | Validate and apply SHA-bound relocated map and axis correspondences |
| `census_homology.py` | Pair the accessor census of two ROMs at table level from L0 and validate the tracked ledger |
| `maps/build_tracker.py` | Emit the reviewable map ledger projection |
| `diagnostics/*.py` | Source-preserving diagnostic import and read-only query layer |
| `can_dashboard/app.py` | PySide6 workbench entry point for strict custom telemetry, replay, stock CAN context, and `--mcp-stdio` proxy |
| `can_dashboard/mcp/` | Toolkit-free local Streamable HTTP MCP server, stdio proxy, raw CAN monitor/confirmed TX tools, mutating workbench/ROM tools, and optional read-only repo proxies |
| `hitachi_flasher/` | Standalone Hitachi SH7058/SH7059 native CAN flashing library, CLI, silicon-faithful ECU simulator, and fault-recovery test suite |
| `can_dashboard/agent/` | Toolkit-free embedded chat agent core, session store, and 6 local CLI engine adapters (`codex`, `claude`, `antigravity`, `cursor`, `opencode`, `kimi`) |
| `can_dashboard/qt_ui/` | Pure QPainter telemetry widgets, grid canvas, ROM calibration workbench with Live Tuning / Dynamic RamTune sync UI, docks (including left-side AI Chat dock), replay transport, and configuration dialogs |
| `can_dashboard/rom/live_tuning.py` | Toolkit-free Live Tuning (Dynamic RamTune `vq_ramtune_v1`) session manager, fail-closed capability enforcement, readback verification, and CAN transport binding |
| `can_dashboard/windows_launcher.py` | Windows `pythonw.exe` startup supervisor writing `startup.log` and showing Win32 error dialogs |
| `can_dashboard/package_windows.py` | Native Windows x64 PyInstaller and Inno Setup installer builder |
| `can_dashboard/package_locks.py` | Hash-locked dependency sets of the dashboard packages, resolved per platform from their requirement files |
| `can_dashboard/package_macos.py` | Native arm64 macOS application and ZIP generator |
| `can_dashboard/updater.py` | Toolkit-free GitHub Releases update checker, mandatory SHA-256 verifier, safety gate, and Windows/macOS installer hand-off |
| `sh-elf-run/run.sh` | Repository-contained instruction execution gate |
| `sh-elf-run/run-npkern.sh` | Optional exact-revision external npkern gate |
| `romviz/build.py` | Self-contained interactive ROM address-space atlas generator |
| `romviz/architecture.py` | Firmware architecture gate, model export, and block, impact, path, and chain queries |
| `rom_homology.py` | Validate declared ROM families and regenerate pairwise homology measurements |
| `rom_triage.py` | Triage candidate stock ROMs: identity, checksum audit, `O(N*K)` anchor homology, interpolation-kernel relocation, and DTC probing |
| `consult_dat.py` | Parse, verify, decrypt, and convert Nissan CONSULT-III Plus `.dat` reprogramming files (Hitachi CAN ECM, Bosch MPC555 5AT TCM, and Renesas M32186 5AT/7AT TCM) into raw `.bin` images |
| `consult_kb.py` | Build and query a local SQLite + FTS5 factory diagnostic knowledge base (`~/tools/consult-kb/c3p_v202.sqlite`) from extracted CONSULT-III Plus assets and reprogramming catalogs |
| `version_index.py` | Validate execution-image bindings and dashboard locks, and provide version readers used by packagers |
| `single_source.py` | Check executable constants and ROM registry bindings against their machine owners |
| `changed_tests.py` | Run the fast tests that `test-map.toml` selects for the changed paths, or `make test` for an unmapped path |

The full Python contract is configured in `../pyproject.toml` and runs with
`uv run pytest -q`. JavaScript tests belong to the pin tracer and are documented
there. Firmware execution tests belong to `sh-elf-run/README.md`.

## Local deployment

Build and dependency files own the version pins used by their consumers.
This table describes the local deployment and tool locations.

| Component | Version | Local location or source |
|---|---|---|
| Ghidra | Release pinned in `ghidra/headless-analyze.sh`, with JDK 21 or newer | `GHIDRA_HOME` and `GHIDRA_JAVA_HOME` select installations on Linux and macOS; unset paths use Homebrew |
| Ghidra project | Local project | `~/tools/ghidra-projects/vq-hr` |
| CONSULT-III Plus local KB | Machine-local SQLite + FTS5 index | `~/tools/consult-kb/c3p_v202.sqlite` (`CONSULT_KB_PATH` overrides default) |
| Memgraph MAGE | 3.11.0 | `memgraph/docker-compose.yml` |
| Memgraph Lab | 3.11.0 | `memgraph/docker-compose.yml` |
| Memgraph MCP connection | Configured locally | `../.mcp.json`; ignored machine-local connection settings |
| GNU SH toolchain | GCC 13.3.0, binutils 2.44, GDB SH simulator 16.3 | Image built from `sh-elf-run/Dockerfile`; the simulator version is required by `sh-elf-run/verify_map_switching.py` |
| Python | 3.11 | `../pyproject.toml` and `../uv.lock` |
| Poppler | 26.09.0 | Reference extraction release, installed through Homebrew; `pdftotext` and `pdfinfo` on PATH; `diagnostics/extract_esm.py` reports this reference and the installed releases; every release must meet inventory and projection checks |
| CAN dashboard | 14.23.0 | `can_dashboard/__init__.py` |
| `PySide6-Essentials`, `shiboken6` | 6.11.2 | `can_dashboard/requirements-qt.txt` and all platform `can_dashboard/requirements-*.txt` pins |
| `PySide6-QtAds` | 5.1.1 | `can_dashboard/requirements-qt.txt` and all platform `can_dashboard/requirements-*.txt` pins |
| PyInstaller | 6.21.0 | `can_dashboard/requirements-macos-build.txt` |
| `python-can` | 4.6.1 | `can_dashboard/requirements-{windows,macos,macos-build}.txt` |
| `gs-usb`, `pyusb`, `libusb-package`, `pyserial` | 0.3.0, 1.3.1, 1.0.26.3, 3.5 | `can_dashboard/requirements-{windows,macos,macos-build}.txt`; bundles `gs_usb` / `candleLight` (including hardware ISO-TP), `libusb`, and `slcan` support into packaged macOS/Windows apps |
| `tzdata` | 2026.3 | `can_dashboard/requirements-windows.txt` |
| `setuptools` | 84.2.1 | `can_dashboard/requirements-windows.txt` and `requirements-macos-build.txt`; builds the `uptime` source distribution |
| `pip` | 26.2.2 | `can_dashboard/requirements-windows.txt`; installs the Windows lock |
| Dashboard dependency locks | Generated | `can_dashboard/requirements-*.lock` from `can_dashboard/package_locks.py --write` |
| External npkern source | Revision locked by `run-npkern.sh` | Default `../../oss/npkern` |

The headless Ghidra wrapper preserves explicit installation paths and checks
the pinned Ghidra release. Its installation contract is in
[`ghidra/README.md`](ghidra/README.md). GNU execution uses a local image in the
`default` Docker context; its input-label checks and daemon selection are in
[`sh-elf-run/README.md`](sh-elf-run/README.md#run-the-patch-gate).

| Variable | Use |
|---|---|
| `GHIDRA_HOME`, `GHIDRA_JAVA_HOME` | Ghidra and JDK installation roots; each unset path uses its Homebrew installation; the inherited `JAVA_HOME` is ignored |
| `VQ_SH_ELF_IMAGE` | GNU gate image tag in the local `default` Docker context |
| `VQ_SH_ELF_SKIP_BUILD` | `1` reuses the image after the input-label check |
| `VQ_SH_ELF_STOCK_TIMEOUT_SECONDS` | Timeout of the bounded ignition-consumer invocation; `sh-elf-run/run.sh` owns and validates the supported values |

## Local services and ports

| Endpoint | Purpose | Boundary |
|---|---|---|
| `127.0.0.1:7687` | Main working-tree Memgraph Bolt | Empty local authentication; published by `memgraph/docker-compose.yml` |
| `[instances].ports` in [`kb/config.toml`](kb/config.toml) | Linked working-tree Memgraph Bolt | A free loopback port from the configured range, whose upper bound is exclusive; selected port is recorded in `.kb/instance.toml` |
| `127.0.0.1:7444` | Memgraph log stream | Loopback mapping of the main Compose instance |
| `127.0.0.1:47821` | CAN dashboard local MCP server (`/mcp`, `/health`, `/agent-mcp/*`) | Loopback-only, bearer-token authenticated (`mcp-auth.json`), automatic ephemeral port fallback |
| `127.0.0.1:3100` | Memgraph Lab | Optional local browser UI |
| `127.0.0.1:8765` | Pin tracer static server | Local browser UI started on demand |

`kb instance` uses the caller's Docker daemon selection. The local macOS
deployment uses `desktop-linux` for Memgraph; Linux uses its configured Docker
daemon without requiring that context name. Use the same daemon selection for
instance management and the same working tree for knowledge queries. The GNU
gate selects `default` independently. The complete graph startup, recovery and
ingestion contract is in [`memgraph/README.md`](memgraph/README.md).

## Headless inspection

The pipeline does not use a Ghidra GUI. Function decompilation and listings on
demand come from `ghidra/decompile.sh`, which runs headless Ghidra against the
local project and caches its output in the machine-local export directory; a
request for functions that are not cached yet completes in seconds. The
project-scoped `mcp-memgraph` server is read-only and is suitable for headless
queries after tracked loaders build the graph.

## CONSULT-III Plus local diagnostic KB (`consult_kb.py`)

`tools/consult_kb.py` queries the machine-local SQLite + FTS5 database built
from official Nissan CONSULT-III Plus diagnostic packages and `ReproProgramming`
catalogs (default path `~/tools/consult-kb/c3p_v202.sqlite`, overridable via
`--db` or `CONSULT_KB_PATH`). The database stays outside Git; the builder and
CLI live in Git.

### When to use it

- Treat CONSULT-III Plus as the authoritative factory diagnostic reference
  (ground truth) for Nissan/Infiniti SID `0x22` DID/CID names, scaling formulas,
  engineering units, bitfields, DTC texts, Active Tests, Work Supports, and
  factory `.dat` upgrade chains.
- Query `consult_kb.py` whenever identifying or verifying SID `0x22` parameters,
  scaling/units of RAM/ROM diagnostic sources, DTC descriptions, Active Tests /
  Work Supports, or factory ROM/TCM reprogramming candidates.
- Always pair C3P DID lookup with the target ROM's own support bitmasks and
  `l0` accessors before attributing a DID to a specific layout: C3P stores all
  Nissan/Infiniti variants (gasoline, diesel, hybrid, non-VQ) side by side, and
  the same DID number can carry different meanings across ECU variants.

### Query semantics

All query subcommands accept `--limit <N>`, `--json`, and `--db <path>`.
Full-text subcommands (`monitor`, `dtc` by words, `atws`, `repro`) quote each
whitespace-separated token and combine them with SQLite FTS5 `AND` matching.
For hyphenated part numbers in `repro`, search the suffix or chassis tokens
separately (for example `"VQ25HR V36"` or `"JK03D"`).

| Command | Semantics | Key filters / notes |
|---|---|---|
| `did <0xHHHH\|dec>` | Exact lookup of SID `0x22` DID/CID definitions, formulas, units, and support masks | Use `--family 1` (`ENGINE`) and VQ HR gasoline variants (`--ev 147` `PR_DiagOnCANSpecA`, `--ev 762` `PR_DiagOnCANSpecB`, `--ev 516` `PR_DDL2`) to avoid diesel/hybrid DID collisions |
| `monitor <words>` | FTS5 search over Data Monitor names (EN/RU), signal names, `param_id`, units, formulas, and support expressions | Supports `--family` and `--ev`; common families: `1`=ENGINE, `9`=TRANSMISSION, `2`=ABS/VDC, `4`=BCM, `3`=METER/M&A |
| `dtc <Pxxxx\|words>` | Exact lookup when given a `P/B/C/U` + 4-hex code; FTS5 search over EN/RU names and short tags otherwise | Supports `--family`; results are ordered by variant frequency (`ev_count`) |
| `atws <words>` | FTS5 search over Active Tests (`AT`) and Work Supports (`WS`) by EN/RU display name, template (`TCS_*`/`CSI_*`), DLL name, or formula | Filter with `--family <id>` and `--kind AT\|WS` |
| `repro <words>` | FTS5 search over `BLNK_*` and `REPR_*` reprogramming catalogs (`source_pn`, `target_pn`, `dat_file`, `script_ini`, `description`) | Reports whether the `.dat` file exists and its size (`dat_exists`, `dat_size`) |
| `vehicle <query>` | Substring (`LIKE`) search on chassis `type_name` or `diag_code` (`V36`, `CV36`, `Z34`, `VI_418`) | Case-insensitive |
| `stats` | Table row counts and schema version of the local SQLite database | Read-only health check |

## Data boundaries

- `tools/memgraph/data/` is ignored persistent database state. Tracked loaders
  are the reproducibility boundary; do not edit the bind mount manually.
- Ghidra projects and exports remain outside Git under local project paths.
- `defs/vq-rom-defs.json`, compatibility XML, the map ledger, and diagnostic tables are generated projections.
- Hardware-result identities belong in `../patches/hardware-results.toml`, not
  in command documentation.
- Concrete tuned images and local profiles remain outside the repository.
- `.mcp.json` and `.claude/settings.local.json` are ignored machine-local
  configuration. `.claude/settings.json`, `.codex/hooks.json`, and
  `.agents/hooks.json` are tracked registrations of the knowledge access guard;
  `.agents/mcp_config.json` registers the project `kb` MCP server for
  Antigravity.
