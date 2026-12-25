# Unified ROM builder

`build_rom.py` is the production entry point for constructing a complete ROM.
Its default input is the registered stock image of the selected ROM. It installs every
current firmware runtime registered for the selected series, closes its
registered checksum fields, verifies the final closed write set, and creates one ROM with
digest sidecars and a machine-readable manifest. Calibration of an existing
image moves to a fresh build through the [calibration transfer](#calibration-transfer).

Registered builder series, ROM membership, and active vs planned runtimes live
in `../rom-images/support-matrix.md#feature-targets`, `features.toml`, and
`rom-address-profiles.toml`. Every member retains its own stock identity,
calibration, and checksum layout (`1EK7A` also preserves the exact stock prefix
below `0x8200`, recorded in `audit.retained_checksums`).

The `apply_*.py` scripts are isolated diagnostic stages for one runtime each.
They are not the production image workflow, and the composition and assembly
modules behind them operate in memory without a flashable output path.

The command has two selection modes:

```bash
make rom-build INPUT=STOCK.bin OUTPUT=OUTPUT.bin
make rom-build INPUT=STOCK.bin OUTPUT=OUTPUT.bin ROM=JK08A
make rom-build INPUT=STOCK.bin OUTPUT=OUTPUT.bin ROM=JK00C
make rom-build INPUT=STOCK.bin OUTPUT=OUTPUT.bin ROM=JK78C
make rom-build INPUT=STOCK.bin OUTPUT=OUTPUT.bin ROM=1ND0A
```

The default `--rom auto` mode identifies the exact member from the registered
image size and immutable identity bytes at `0x8204..0x8219`. It does not inspect
the file name. An explicit selector bypasses selection ambiguity but does not
bypass image validation. Without `UPGRADE=1` or `--allow-supersession`, both
modes require the input to be byte-identical to the registered stock image of
the selected member. A built, calibrated, or otherwise modified image is
rejected before composition, and the message names the calibration transfer
commands.

## Fail-closed ROM supersession (`--allow-supersession`)

When moving an ECU from a superseded factory revision (`v1`/`v2`) to its
declared latest active baseline (`v3`) in `../defs/rom-supersessions.toml`,
pass `--allow-supersession` with the vehicle's full ECU readback backup:

```bash
uv run python -m patches.build_rom tmp/v2-backup.bin \
  --allow-supersession --discard-source-calibrations \
  --output tmp/v3-spliced.bin
```

Without `--allow-supersession`, the builder remains strictly 1-to-1 and
fail-closed. With `--allow-supersession`:

1. **Registry and bootloader gate:** The dual embedded ROM ID stamps at
   `0x8204..0x8219` (both copies identical) must match a declared
   `source -> target` entry in `../defs/rom-supersessions.toml`, and `--rom`
   (if specified) must equal `target`. The registry is checked for single-hop
   acyclicity, both `source` and target stock images must satisfy `flash_size`,
   non-blank low-ROM bootloader, `key32@0x5FE0` in `required_key32`, and
   `sha256([0x0000..0x6EFE))` in `allowed_bootloader_sha256`, and `source` must
   pass low-ROM `boot_sum16` (`0x0000..0x5FFE` against `0x5FFE`) and boot
   header flags at `0x8000`/`0x8080`.
2. **Non-stock and unverified calibration guard:** The builder scans
   `backup[0x8200:]` for runtime magic headers (`MSCF`, `MSPE`, `LCCF`, `CTCF`,
   `RICF`, `LTCF`, `TEL3`) and compares against registered stock when `source`
   exists in `rom-images/roms.csv`. When `source` is unregistered (the normal
   supersession case) or carries non-stock bytes or runtime headers, the build
   refuses to proceed unless `--discard-source-calibrations` is passed
   explicitly.
3. **Target runtime build and low-ROM splice:** The builder runs the normal
   stock composition and preservation checks on the registered stock `target`
   (`stock_v3 -> built_v3`), then splices `backup_v2[0x0000:0x8200] +
   built_v3[0x8200:]`. For layouts with a pinned `build_stock_prefix` (such as
   `2FZ35YN21` retained `vector_sum16`), the builder verifies `prefix.end <=
   0x8200` and matching retained `vector_sum16` at `0x6EFE`, then rebinds the
   prefix SHA-256 to `backup_v2[:prefix.end]` before final checksum
   verification across all writable and low-ROM domains.
4. **Manifest provenance:** Output manifests include a `supersession` object
   recording `source_rom_id`, `target_rom_id`, `source_sha256`,
   `bootloader_sha256`, `bootloader_preserved = true`,
   `required_write_mode = "full"`, `discard_source_calibrations`, and the
   intermediate `target_stock_sha256` / `target_built_sha256` digests. Spliced
   images must be written in `full` mode (`34 82`); `cal_only` (`34 81`)
   rejects any embedded ROM ID change.

An existing complete image upgrades in one invocation of the same builder:

```bash
make rom-build INPUT=tmp/in-car-profile7.bin OUTPUT=tmp/current-runtime.bin \
  UPGRADE=1 PROFILE=tmp/launch-profile.toml
make rom-build INPUT=tmp/in-car-profile7.bin OUTPUT=tmp/current-runtime.bin \
  UPGRADE=1 DISABLE_LAUNCH_CONTROL=1
```

`UPGRADE=1` selects `--upgrade`. The builder validates the source through the
calibration extractor, builds the current runtime from the registered stock
image, and applies every calibration element through the calibration writer.
The Launch Control settings of the output come from one of three sources:

- without `PROFILE`, the extracted settings of a current record, which the
  output must match;
- `PROFILE` (`--profile`), whose Launch Control settings replace those of the
  source (and whose optional `[map_switching]`, `[rotational_idle]`, or
  `[live_tuning]` sections override the extracted ones when present); the
  profile scope must include the source ROM;
- `DISABLE_LAUNCH_CONTROL=1` (`--disable-launch-control`), the built-in
  disabled profile with every map disabled; it requires `UPGRADE=1` and no
  `PROFILE`.

A registered historical Rolling Launch endpoint has no profile schema 5 form,
so its upgrade requires `PROFILE` or `DISABLE_LAUNCH_CONTROL=1`. The CAN
telemetry settings always come from the source and must match; the command
uses no `REPLACE_SETTINGS` bypass. Its manifest records source runtime
identities, the settings match or replacement, the fresh runtime stage, and
the calibration transfer. The output remains untested on hardware.

Every invocation validates `rom-images/roms.csv` and
`rom-images/homology.toml`. The selected stock image must match its registered
SHA-256 identity and its family contract before any composition is accepted.

Use `--verify-only` to run the complete in-memory composition and verification
without creating files:

```bash
make rom-verify INPUT=STOCK.bin
make rom-verify INPUT=STOCK.bin ROM=JK00D
```

## Registered-family pipeline

The common handler performs these operations in one invocation:

1. Validate image size and immutable identity, require the input to equal the
   registered stock image, and verify every stored checksum value declared by
   the selected layout in `checksum-layouts.toml`.
2. Validate either the exact-family ownership ledger or the SHA-bound relocated
   address profile, erased allocation, capabilities, and target payload registry.
3. Apply the current Map Switching composition (including cruise-free selector
   and optional EEPROM persistence) from the canonical payload manifest or the
   selected target section of `runtime-target-payloads.toml`. Each Map 2
   through Map 5 slot starts as a copy of the stock Map 1 values.
4. Apply the current Launch Control (`LCCF v1`) composition from the applicable
   payload registry and selected local profile when the target supports it. The
   `sh7058_7mfkavn86` family has the Launch Control stage; the relocated
   families have none.
5. Apply the current CAN Telemetry v3 composition when the target enables
   `can_telemetry`. CAN Telemetry v3 is active on `sh7058_7mfkavn86` (installed
   in fail-closed disabled-at-startup mode by default, using mailbox 26 for
   transmit and mailbox 31 for polled CRC-16 control) and `planned` on the
   relocated targets (`capabilities.can_telemetry = false`). `can-telemetry.md`
   defines the preserved stock reception and the primary/recovery
   initialization boundaries.
6. Apply the current Rotational Idle (`RICF v2`) composition when the target
   supports it (`sh7058_7mfkavn86`, layered above CAN Telemetry v3).
   `rotational-idle.md` defines its per-map idle regulation, safety gates, and
   ignition/airflow control loop.
7. Apply the current Live Tuning (`LTCF v1`) composition when the target
   supports it: layered on top of Rotational Idle / CAN Telemetry v3 on
   `sh7058_7mfkavn86`, and standalone on top of Map Switching on `1ME3B`
   (owning dedicated HCAN1 mailboxes `MB22` RX `0x6FF` / `MB26` TX `0x6FE`).
   `live-tuning.md` defines the RAM pool, redirect contract, and lockstep
   wire protocol.
8. Recalculate the selected layout's checksum domains in their declared
   dependency order, then verify every stored value again. The SH7058 layout
   uses self-test B, self-test A, SUM16 A, and SUM16 B; the SH7059 layouts use
   their declared SUM16 fields and runtime XOR/SUM domains.
9. Require every final difference from the input to be inside the union of the
   enabled component write sets and the checksum fields.

Calibration edits, including Map 1 through Map 5 tables, the Developer
Immobilizer bit, and the cruise control configuration byte of the Cruise
Control Switch, are made on a built image through `defs/rom-defs/`.
Map 1 and the initial Map 2 through Map 5
copies come from the selected stock image, never from JK08A. The builder does
not call an Immobilizer patcher. Historical image identities and hardware
outcomes are retained in `hardware-results.toml`; the production path imports
only the current composition modules.

## Calibration transfer

`UPGRADE=1` performs the transfer in memory through the unified builder. The
same stages are available as an explicit local workflow: extraction into
local files, then application over a build of the stock image.

```bash
make rom-extract INPUT=tmp/tuned.bin \
  CALIBRATION=tmp/tuned-calibration.toml PROFILE=tmp/tuned-profile.toml
make rom-build INPUT=STOCK.bin OUTPUT=tmp/fresh.bin \
  PROFILE=tmp/tuned-profile.toml
make rom-calibrate INPUT=tmp/fresh.bin \
  CALIBRATION=tmp/tuned-calibration.toml OUTPUT=tmp/calibrated.bin
```

`calibration_ranges.py` declares the calibration ranges of each registered
ROM: the compatible window `0x8200..0x20000` without the ROM identity, the
builder write sets, the checksum fields, and every byte that a build layout
pins to its stock value, plus each Map 2 through Map 5 slot. The Rolling
Launch and CAN telemetry configuration records are builder write sets; their
settings travel in a build profile. Editor elements outside these ranges, such
as the load axis of the Engine Torque Map, are rejected by address.

`extract_calibration.py` accepts a registered stock image or an image built
from one: a calibrated stock image, a current builder output, or a registered
historical runtime endpoint of the selected ROM. It requires valid checksums
and every difference from the stock image inside the calibration ranges, the
builder write sets, or the checksum fields; any other difference is rejected
by address. The builder write sets must hold no runtime or one complete
runtime. The CAN telemetry layer must be wholly absent or match the current v3 payload,
configuration, mailbox record, and hooks. After removing a validated telemetry
layer in memory, the Rolling Launch layer, when supported, must be wholly
absent, match the exact current payload and configuration schema, or match one
registered historical endpoint. An endpoint places its
unit fingerprints, hook values, DID slots and record by its own addresses and
validates the record against the frozen contract of its schema; every other
offset of the current Rolling Launch layout and of the other registered
Rolling Launch and CAN telemetry endpoints of the ROM must hold the bytes below
the Rolling Launch layer: stock bytes, and the Map Switching replacement at the
hook words that both layers share.
Extraction and `UPGRADE` admit the writes of the registered endpoints of the selected ROM. A current telemetry layer is accepted only above the current Rolling
Launch endpoint or above a registered complete endpoint explicitly marked
compatible with that telemetry contract. The previous guarded ignition
controller remains a registered endpoint on every ROM that accepts a complete
Rolling Launch layer, including the JK08A ASCD state-6/7 arbiter variant. A
target without Rolling Launch must contain no Rolling Launch artifacts. Mixed
hooks or DIDs, unknown payload bytes, partial pointer tables, and invalid
configuration records are rejected as partial or unknown states.

The calibration file is local TOML schema 1. It binds the exact ROM and the
SHA-256 of its registered stock image, records the SHA-256 and runtime states
of the source, and lists each contiguous run of calibration bytes that differs
from a fresh stock build: the stock bytes for the window and the Map 1 bytes
for each Map 2 through Map 5 slot. No run crosses a range boundary. Its
`[settings]` table binds configuration settings by SHA-256; it is a check,
not a second source. CAN telemetry uses the configuration record bytes. The
Launch Control binding is the SHA-256 of the current `LCCF` v1 record, which
holds only logical settings. The derived efficiency table lies outside the
record, so the binding holds when a calibrated F table changes it; the F bytes
travel as calibration elements.
The historical telemetry wire identity is omitted from that settings binding;
its enabled state, CAN ID, and divisor transfer through the current profile
format. The
extracted profile carries the settings in the strict profile format below and
is read back through the profile loader before it is written. A source without
Launch Control settings yields the calibration file only. Every registered
historical Rolling Launch record has no profile schema 5 form: it is reported
with its fields, and the command then writes the calibration file only and
exits with status 3.

`apply_calibration.py` accepts only an image that a rebuild of the registered
stock image with the settings of its own configuration records reproduces byte
for byte. Each configuration record that the calibration file binds must hold
the extracted settings, so a transfer cannot fall back to the built-in profile
unnoticed; `REPLACE_SETTINGS=1` (`--replace-settings`) replaces them
explicitly. The command writes the calibration elements, derives the Rolling
Launch efficiency table again from F of the result, recalculates every
checksum, requires every difference from the build to lie inside the
calibration ranges, the efficiency table or checksum fields, and requires
the output to remain an extraction input. It creates the ROM with SHA-256,
MD5, and JSON manifest
sidecars under the same publication rules as the builder. Its manifest binds
the input, the calibration file and the result of its settings check, and the
output, which is marked `hardware_status=UNTESTED`.

Calibration files, profiles, and calibrated images are local artifacts. Both
commands write only outside the repository or to a path that Git ignores, such
as `tmp/`.

### Map calibration copy

`copy_map_slot.py` gives other maps the calibration of one map of an image
with the current Map Switching runtime:

```bash
uv run python -m patches.copy_map_slot tmp/upgraded.bin --source-map 3 \
  --output tmp/map-3-base.bin
uv run python -m patches.copy_map_slot tmp/upgraded.bin --source-map 3 \
  --target-maps 1 5 --output tmp/maps-1-5-from-3.bin
```

For every Map Switching family of the layout of the ROM, the command copies
the slot of `--source-map` over the slot of each target map; Map 1 is the
canonical stock table. `--target-maps` defaults to every other map. The
command recalculates the checksum fields and requires every changed byte to
lie in a target slot or a checksum field, and the result to remain an
extraction input that a build of the registered stock image followed by its
calibration reproduces byte for byte. It refuses an image without the current
Map Switching runtime, a source map among the targets, and an output path
equal to the input. It writes the ROM with SHA-256, MD5, and JSON manifest
sidecars under the publication rules of the builder; the manifest names the
families whose target slots changed and the changed byte count, and marks the
output `hardware_status=UNTESTED`. The Rolling Launch flash gates and the
commit and CI qualification remain those of `make preflash`.

## Pre-flash qualification and flash-kit assembly

`preflash.py` (`make preflash`) accepts an image for flashing only when the
builder reproduces it byte for byte in memory from the registered stock image.
An image without a runtime must equal the stock image with its calibration
elements and recalculated checksums. An image with the current runtime must
equal a build with the Launch Control, CAN telemetry, Map Switching,
Rotational Idle, and Live Tuning settings of its own configuration records,
followed by the application of its calibration elements. A registered
historical runtime endpoint
and settings that the profile schema cannot express are refused. The Launch
Control efficiency table must equal the table derived from F of the image; a
stale table is refused with the refresh command of the editor section below. A
record that enables a map while the target layout declares no hold actuator is
refused.

By default, `preflash.py` checks that tracked firmware paths (`patches/`,
`defs/telemetry/`, `defs/rom-supersessions.toml`,
`defs/registries/vq37-native-fuel-cut.toml`, `tools/romcore/`,
`tools/protocols/`, `tools/rom_supersessions.py`, `tools/sh_elf_run/`,
`rom-images/`) have no uncommitted edits and that a green
CI `Verify` run covers the latest firmware commit (unrelated edits in dashboard,
KB, or mapkit tools do not block qualification, and local gates are not
re-executed unless `--local-gates` is passed). Pass `--image-only` for the
offline in-memory rebuild check alone.

`flash_kit.py` (`make flash-kit`) combines stock build, calibration transfer
(from `--calibration` or directly from a previous ROM via `--from-image`),
`preflash` qualification, rollback images, optional GitHub Release dashboard
and definition packaging (`--release`), optional dashboard session/guide files,
and `SHA256SUMS.txt` into a single output directory without intermediate base
images or staging directories.

## Relocated address profiles

`rom-address-profiles.toml` records the exact stock addresses, capabilities,
and runtime allocations of the relocated targets.
`rom_address_profiles.py` binds every profile to its registered stock image,
verifies all original hook words, requires the complete erased ROM envelope,
preserves occupied stock mailboxes, and rejects incomplete variant contracts or
semantic tables. The registry has no implicit ROM selector.

The 8MFK runtime uses a uniform ROM relocation of `0xC700` and a RAM relocation
of `0x300`, while retaining explicit nonuniform stock hooks and application-RAM
sources. It switches an intake-cam target family and an exhaust-cam target
family independently. The intake family reuses the canonical CVTC allocation;
the exhaust family adds a second adapter and four map copies at the beginning
of the former telemetry future reserve. The target limiter copies the
two-byte-aligned stock throttle container with `MOV.W`; using the canonical
`MOV.L` loop would fault on SH-2E.
The planned telemetry design for 8MFK uses stock-inactive mailbox 26 and a
completion ISR that handles that mailbox before tail-chaining to the complete
stock ISR (currently `capabilities.can_telemetry = false` until `7mfk` v3 road
qualification completes). Its final `JMP` delay
slot restores `r0`, preserving the interrupted register file at the stock ISR
boundary. JK00C and JK00D telemetry binds the ECU-RAM fields to target source
symbols, whose meanings hold the producer correspondence of each binding, for
example `uv run kb show alpha_n_flow/ram`;
`uv run kb gaps --feature can_telemetry --layout jk00c` lists any unavailable
field.

The 1ND runtime uses a uniform ROM relocation of `0x60000` and a RAM relocation
of `-0x5100`, with explicit nonuniform SH7059 stock hooks and application-RAM
sources. Separate adapters cover both fuel-compensation banks and both warm-idle
banks. Its limiter atomically publishes two native fuel-cut caps, independent
eight-point activation and release curves, and the selected throttle scalar.
Exact pointer redirects feed those RAM shadows to the stock 190-byte hysteresis
state machine.
Its planned telemetry design uses mailbox 26 and a register-preserving
completion wrapper that tail-chains to the complete stock ISR
(`capabilities.can_telemetry = false` in active builds).

The 1ME3B runtime uses a uniform ROM relocation of `0x69000` and a RAM
relocation of `-0x5100`, with explicit nonuniform SH7059 stock hooks and
application-RAM sources. The audited erased ROM envelope is
`0x00139DC4..0x0013FF00`, of which the Map Switching runtime claims
`0x0013B108..0x0013F000`; the audited Map Switching RAM allocation is
`0xFFFF0C00..0xFFFF1000`, of which Map Switching claims
`0xFFFF0C00..0xFFFF0F00`. Standalone Live Tuning (`LTCF v1`, see
`live_tuning/live-tuning.md`) layers directly above Map Switching on `1ME3B`
using dedicated HCAN1 mailboxes (`MB22` RX `0x6FF`, `MB26` TX `0x6FE`). The
adapter, limiter, and planned telemetry contract equals the 1ND contract
(`capabilities.can_telemetry = false` in active builds). The compiler lays out
the bitfield status
bytes of this image independently: the active and armed flags of the native
fuel-cut state byte are bits 3 and 2, and the MAIN switch bit of the ASCD flag
byte `0xFFFEB985` is bit 1. Bytes tested through explicit masks keep the 1ND
layout. Planned telemetry uses mailbox 26 and the same register-preserving
completion wrapper.

The JK78C runtime uses a uniform ROM relocation of `-0xB5600` from the VQ37
assembly layout and a RAM relocation of `-0x5100`, with explicit nonuniform
stock hooks and SH7058 application-RAM sources. The audited erased ROM envelope
is `0x0001CAAC..0x00020000`; active generated units end at `0x0001FA80`, leaving
a `0x580`-byte reserve. The audited RAM allocation is
`0xFFFF0C00..0xFFFF1000`, of which the runtime claims
`0xFFFF0C00..0xFFFF0F00`. Separate adapters cover both fuel-compensation banks
and both warm-idle banks. The limiter publishes the same native cap, curve, and
throttle contract as 1ND through JK78C-specific pointers and state bits.
Planned telemetry uses mailbox 26 and a register-preserving
completion wrapper that tail-chains to the complete stock ISR
(`capabilities.can_telemetry = false` in active builds).

Every telemetry-profiled target binds the knock margin wrapper to its own slice
evaluator through hook `knock_margin_latch`, the only literal of that
evaluator, and reads the target selector byte, both channel bytes, the metric
array, and the threshold array through profile symbols. The wrapper tests
selector bit 3 at run time, so one source serves the stock primary selection
of JK08A and the stock alternate selection of the other targets:

| Target | Evaluator | Literal | Selector byte and stock value | Channel primary, alternate | Metric base | Threshold base |
| --- | ---: | ---: | --- | --- | ---: | ---: |
| JK08A | `0x04A238` | `0x04A9C0` | `0x8B3D` = `0x82` | `FFFF11DE`, `FFFF2143` | `FFFF21D8` | `FFFF2144` |
| JK00C | `0x04B27C` | `0x04BA04` | `0x8B70` = `0x8A` | `FFFF11EE`, `FFFF21B3` | `FFFF2248` | `FFFF21B4` |
| JK00D | `0x04B280` | `0x04BA08` | `0x8B71` = `0x8A` | `FFFF11EE`, `FFFF21BB` | `FFFF2250` | `FFFF21BC` |
| JK78C | `0x063AC8` | `0x06429C` | `0x8965` = `0xBA` | `FFFF11C8`, `FFFF2097` | `FFFF212C` | `FFFF2098` |
| 1ND0A, 1ND3B, JU66B | `0x06EA18` | `0x06F17C` | `0x8A2B` = `0xBA` | `FFFE81D6`, `FFFE9137` | `FFFE91CC` | `FFFE9138` |
| 1ME3B | `0x072920` | `0x07308C` | `0x8A7C` = `0xBA` | `FFFE81BC`, `FFFE90FF` | `FFFE9194` | `FFFE9100` |

`runtime_targets.py` renders every target source through explicit stock and RAM
bindings. The JK08A values of the key tables of the feature targets and the
hook keys of each map target come from the entity files through `kb.targets`.
The selector host tests the named bit `main` of `ascd_state/ram` on each
layout, and the Launch Control engine tests it on JK08A: bit 7 on JK08A, JK00C,
and JK00D, bit 4 of
`0xFFFF450B` on JK78C, bit 5 on 1ND0A, 1ND3B, and JU66B, and bit 1 on 1ME3B.
`runtime-target-payloads.toml` locks the GNU-assembled unit bytes and
the capability-specific stage hashes for each exact relocated stock image.
Regenerate the registry only through:

```bash
make runtime-targets-generate
```

The production builder and executable gate consume the same projected layouts
and locked payloads for every relocated target.

## SH7059 1ND correspondence

`1nd-runtime-correspondence.csv` records the reviewed 1ND0A runtime allocation,
stock hooks, target-specific map topology, CAN bindings, and all 60 ECU-RAM
telemetry fields (planned for CAN Telemetry v3). 1ND3B and JU66B share the
exact executable image and therefore the same addresses. The file distinguishes
direct mappings from target-specific adapters and unsupported source semantics.

The 1ND knock function `0x06D948` stores the signed Q8 knock timing state
`0xFFFE8214` at `0x06DD78` only while bit 5 of `ROM8[0x8A2B]` is clear.
`knock_timing_state_raw` reads that word, which the stock configuration never
stores and so leaves at its start value. Bit 6 of `0xFFFE9488`, which the target
correction paths also consume, selects the high- or low-octane surface only
inside the gated half of the ignition coordinator `0x074D98`. Stock `ROM8[0x8A2B]` = `0xBA` (bit 5 set) executes the
mode-selected half instead, which picks its surface by the state code derived
from the VVEL mode.

The two ignition families are the executed 16x16 surfaces `0x00A410` and
`0x00A510` of that half. They reuse the geometry, slot storage, and pointer
tables of the two canonical 16x16 ignition families. The three surfaces of the
gated half, `0x009880`, `0x009980`, and `0x009A80`, hold equal stock bytes and
belong to no family. The ignition hook at `0x0757B8` serves a literal that only
the gated half reads, so every call through it passes through the adapter to
the stock lookup. The profile validator requires bit 5
of the stock configuration byte, equal stock bytes in the three gated
surfaces, and their absence from the family set.

The four 8x8 state-code surfaces `0x00A610`, `0x00A710`, `0x00A690`, and
`0x00A6D0` are four further ignition families. The coordinator reads them
through the separate 8x8 lookup `0x0285B4`, whose pointer it takes from the
single literal `0x074FB0`; the hook `ignition_state_lookup` redirects that
literal to the adapter `ignition_state_adapter`. The lookup takes `r4` to `r7`
and one stack argument, so the adapter substitutes only `r4`, leaves `r15` and
`PR` untouched, and tail-jumps to the stock lookup; any other table base
passes through unchanged. Its slot selection is local because the shared
helper lies outside `BRA` range. The second literal of the lookup, `0x075570`,
serves only the reference surface `0x00A650` of the stock-inert path and stays
stock. The adapter, four pointer tables, and sixteen 64-byte slot copies occupy
`0x135080..0x135580`, directly behind the fuel-cut coordinator wrapper, and the
telemetry reserve starts at `0x135580`. The profile table
`ignition_state_storage` declares that allocation, and the target validator
requires each of the four table bases to occur exactly once in the stock
image, inside the literal pool of the hooked literal.

The 1ND address profile binds eighteen switched families: four DFCO rows, the
two executed 16x16 ignition surfaces, the four 8x8 state-code ignition
surfaces, shared cold-idle timing, default and alternate warm-idle
timing, default and alternate fuel compensation, native fuel-cut caps and
curves, and the throttle-limiter scalar. Custom CAN telemetry binds the schema
fields to 1ND0A source symbols, which hold the evidence of each binding. The two
intake CVTC duty command fields read 8-bit command cells: in the 16-bit duty
scheme that the stock calibration selects, the BFR programmer writes BFR7B and
BFR7A from 16-bit duty words, and the cells hold their high bytes after two
scheduler copies. The source symbols record the cell scale of that scheme
(`uv run kb show intake_cvtc_duty_command_b1/ram`,
[`JK78C.cvtc.md`](../defs/analysis/valve-timing/JK78C.cvtc.md)). The knock branch field reads the
target direct-difference inhibit state in its role, and the knock branch and
LTFT neutral control bytes keep their bit in another bit than 7mfk; the
capture moves each bit into the bit that the wire contract decodes and clears
the other bits of the byte. A field whose source meaning has a
status on the layout is encoded from cleared reserved RAM and remains
identified as unavailable in metadata;
`uv run kb gaps --feature can_telemetry --layout 1nd` lists those fields with
the evidence of each status.
1ND0A, 1ND3B, and JU66B share executable payload bytes but retain separate
stock identities, stage hashes, and six-field checksum closure.

## SH7059 1ME3B correspondence

`1me3b-runtime-correspondence.csv` records the reviewed 1ME3B runtime
allocation, stock hooks, target-specific map topology, CAN bindings, and all 60
ECU-RAM telemetry fields. It distinguishes direct mappings from
target-specific adapters and unsupported source semantics, and its test
requires every target and stock word to equal the validated address profile.

The 1ME3B address profile binds the eighteen 1ND families. Stock
`ROM8[0x8A7D]` = `0x1C` has bit 3 set for the state-code dispatch. The two
16x16 surfaces `0x00A344` and `0x00A444` use lookup `0x029BA8` through five
aligned literals: `0x079420`, `0x0796F4`, `0x0799A4`, `0x079CAC`, and
`0x079E24`. Each literal redirects to the adapter at `0x13B340`. The four
8x8 state-code surfaces `0x00A544`, `0x00A644`, `0x00A5C4`, and `0x00A604`
use lookup `0x0293D8` through literals `0x079404` and `0x079994`, both of
which redirect to the adapter at `0x13E080`. The state adapter, four pointer
tables, and sixteen 64-byte slot copies occupy `0x13E080..0x13E580`.

Positive call-window obligations bind each lookup load, its actual indirect
JSR register, delay slot, table and axis operands, and any intervening stack
argument store. The executable gate reconstructs these stock instructions
independently and observes the changed lookup paths through the adapters.
The unchanged interpolation body is an observing simulator stub; interpolation
arithmetic, scheduler reachability, arbitrary computed consumers, and hardware
behavior remain outside this boundary. The reference surface `0x00A584`
remains outside the switched families.

The legacy profile key `ignition_unreferenced_routine` names
`0x0791A4..0x0797CB` for a bounded image scan. That scan rejects aligned
inbound pointer values and direct PC-relative branch encodings to the entry.
It does not establish absence of interior or computed control-flow entries.
No lookup pointer is excluded from coverage because of this region key.

Planned CAN Telemetry v3 binds the ECU-RAM fields to 1ME3B source symbols,
which hold the evidence of each binding (inactive until `7mfk` v3 road
qualification completes; standalone Live Tuning is active on `1ME3B` via
`MB22`/`MB26`). The two intake solenoid duty command fields
use the 16-bit duty scheme of 1ND. The knock surface and LTFT neutral control
fields read target bytes that keep their bit in another bit than 7mfk; the
capture moves each bit into the bit that the wire contract decodes and clears
the other bits of the byte (`uv run kb show knock_surface_state/ram`,
`uv run kb show ltft_publication_neutral_control/ram`). A field whose source meaning has a
status on the layout is encoded from cleared reserved RAM and remains
identified as unavailable in metadata;
`uv run kb gaps --feature can_telemetry --layout 1me3b` lists those fields with
the evidence of each status.

## SH7059 1EK7A correspondence

`1ek7a-runtime-correspondence.csv` records the stock hooks, native map
families, CAN bindings, and supported telemetry sources. The runtime uses
its own SH7059 flash and RAM reservations. The fused ignition coordinator
routes the hot and cold surfaces and the four state-code surfaces through
target-specific lookup literals. The executable fixture binds every redirected
lookup and checks pass-through calls using the original table and axis operands.
The stock CAN completion ISR remains the tail-call target for planned CAN
Telemetry v3 (`capabilities.can_telemetry = false` in active builds), where
mailbox 26 carries payloads and mailbox 31 accepts control commands.

The on-request service `0xA0` mode `0x01` (`0x0013339C` loop `0x00133678..0x001337EE`
on 1ME3B; `0x00154458` loop `0x00154736..0x001548B6` on 1EK7A) tests
`[0xFFFE8000, 0xFFFFC000)` longword by longword with `0x55555555` and
`0xAAAAAAAA`, which covers the runtime RAM allocations
`[0xFFFF0C00, 0xFFFF0F00)` on 1ME3B (`free_ram` `[0xFFFF0C00, 0xFFFF1000)`)
and `[0xFFFF5600, 0xFFFF5900)` on 1EK7A (`free_ram` `[0xFFFF5600, 0xFFFF5A00)`).
For each tested longword the routine polls `CHCR0.DE`, `CHCR1.DE`, and
`CHCR2.DE` (`0xFFFFECCC`, `0xFFFFECDC`, `0xFFFFECEC`), masks ordinary
interrupts (`SR.IMASK = 0xF`), writes the test patterns, and restores the
original word before unmasking on success and on either mismatch path.

Both stock images set the active application `VBR` to `0x00020004` during boot
(`0x00002682` on 1ME3B, `0x000024D8` on 1EK7A) and again at application startup
(`0x00022362`, `0x000223F6`), initializing `R15` to `0xFFFF7FFC`. Along the
scheduled RAM-test path, `R15` sits at `0xFFFF7F40` (`0xFFFF7F2C` via cold boot
`TRAPA #62`) on 1ME3B and `0xFFFF7F38` (`0xFFFF7F28` via cold boot) on 1EK7A.
The active application NMI vector at `VBR + 0x2C = 0x00020030` selects
`0x0002E194` on 1ME3B and `0x0002EE9C` on 1EK7A. Both 106-byte NMI handlers are
byte-identical and access only a 40-byte stack frame on `R15` (32 bytes pushed
by the handler plus the 8-byte CPU exception frame), `SYSCR1` (`0xFFFFF708`,
toggling `RAME` around a register-only delay loop selected by `SYSCR2`
`0xFFFFF70B` bit 7 `CKSEL`), and `DMAOR` (`0xFFFFECB0`, clearing `NMIF` bit 1).
Neither NMI handler reads or writes any ECU RAM outside its 40-byte stack
frame, which remains more than 28 KiB above the 1ME3B allocation and more than
9 KiB above the 1EK7A allocation. Low-ROM `VBR = 0x00000000` maps NMI
(`0x0000002C`) to the reset entry (`0x00002614` / `0x00002470`) and is entered
only on reset or reflash handoff (`0x0012B634` / `0x0014BE7A`).

An exhaustive scan of all 32-bit literals, 16-bit `mov.w` literals, and
`0xFFFFEC00`/`0xFFFFED00` register-base sequences across both 1.5 MiB stock
images shows that only DMAC channel 2 is configured or enabled. Startup
(`0x0002DEB4` and `0x0002DFAE` on 1ME3B; `0x0002EBBC` and `0x0002ECB6` on
1EK7A) clears `TE` (`&= ~0x02`, preserving `DE` and `RS`) in all four channel
control registers `CHCR0..CHCR3`, `0x0002F3E4` / `0x00030100` enables
`DMAOR = 0x0001`, and `0x000D9310` / `0x000E3580` performs a separate read-only
`DE` check across all four channels. Channel 2 (`0x00072D4C` / `0x00074334`,
`DEI2` at `0x00020134` -> `0x00072E0E` / `0x000743F6`) writes only two
128-byte ADC2 knock buffers (`DMATCR2 = 0x80`, bank index 0/1) at
`[0xFFFEE1B8, 0xFFFEE2B8)` on 1ME3B and `[0xFFFEE718, 0xFFFEE818)` on 1EK7A,
both disjoint from the runtime allocations and polled by `CHCR2.DE` before each
tested word. Channels 0, 1, and 3 have no `SAR`, `DAR`, `DMATCR`, or
`CHCR.DE = 1` writes anywhere in either stock image, and their interrupt
vectors (`DEI0`/`DEI1`/`DEI3` at `0x00020124`, `0x0002012C`, `0x0002013C`)
point to the default startup stub (`0x00022358` / `0x000223EC`). Thus no stock
NMI or DMA context reaches the reserved runtime RAM while the `0xA0` mode
`0x01` test patterns are present. The executable patch fixtures cover their
declared simulator contexts. Live bench RAM-test state preservation, live DMAC
register state, and reinitialization after an asynchronous reset during the
diagnostic remain hardware validation items.

## SH7058 JK78C correspondence

`jk78c-runtime-correspondence.csv` records the reviewed JK78C runtime
allocation, stock hooks, VQ37 map topology, CAN bindings, and all 60 ECU-RAM
telemetry fields. It distinguishes direct mappings from target-specific
adapters and unsupported source semantics.

The JK78C address profile binds fourteen families, the 1ND set without the
four state-code ignition surfaces that the JK78C coordinator does not carry,
while retaining independent SH7058 addresses and stock code. Its two ignition families
are the executed surfaces `0x00A10A` and `0x00A20A` of the mode-selected half of
the coordinator `0x069AB8`, which stock `ROM8[0x8965]` = `0xBA` (bit 5 set)
executes and which picks the surface by coolant temperature. The three
equal-byte surfaces of the gated half, `0x0095CA`, `0x0096CA`, and `0x0097CA`,
belong to no family and pass through the adapter under the same validator
rules as 1ND. The ignition hooks at `0x062F10` and `0x069DB0` serve the knock
path and the gated half only, so every call through them passes through. Planned CAN Telemetry v3 binds the schema fields to JK78C source symbols
(`capabilities.can_telemetry = false` in active builds), which hold the
evidence of each binding. Under the stock calibration the knock timing field carries the
start value of its word (`uv run kb show knock_timing_state/ram`), and the Fuel
Compensation Main column field reads the column word of the target Fuel
Compensation surfaces in place of the JK08A coordinate cell
(`uv run kb show fuel_compensation_column_coordinate_snapshot/ram`). The knock branch field reads the
target direct-difference inhibit state in its role, and the capture moves the
bits of the knock branch and LTFT neutral control bytes into the bits that the
wire contract decodes. The profile also binds both SUM16 regions and both runtime SUM/XOR
regions to the independently reproduced stock checksum values.

The flash-envelope audit distinguishes comparison operands from executable
address references. The reviewed literal loads have these uses:

| Value | Load instructions | Use |
| --- | --- | --- |
| `0x1E30C` | `0x0DA356`, `0x0DA462` | Unsigned comparison limit at `0x0DA35C` and `0x0DA468` |
| `0x1FFFE` | `0x088196` | Saturation comparisons at `0x0881A0` and `0x0881B0` |
| `0x1FFFF` | `0x001816`, `0x002C98` | Unsigned range bounds at `0x001818` and `0x002C9E` |

These sites compare the loaded values rather than dereferencing them or
transferring control to them. A numeric operand equal to a flash address does
not by itself establish a memory access. The reference exclusion check covers
the combined Map Switching and CAN telemetry write ranges.
It conservatively preserves the disjoint audit candidates `0x1FE00`,
`0x1FFFE`, and `0x1FFFF`. The exported 32-bit load query has no exact match for
`0x1FE00`; its use remains unclassified, and absence of a match does not
establish absence of runtime access.

A full instruction and p-code RAM audit found no stock access to the claimed RAM
range. These static results establish software ownership only; JK78C remains
`UNTESTED` on bench and vehicle hardware.

## Build profile (schema 5)

Without `--profile`, every target uses the built-in disabled `LCCF` v1 record
with every Stationary and Rolling map disabled, CAN telemetry disabled, default
Map Switching cruise-free/EEPROM settings, Rotational Idle disabled, and the
target's default Live Tuning configuration where supported. It is a valid
disabled record, not a hardware test profile. `make preflash` refuses an enabled
map while the Launch Control layout declares no hold actuator. The relocated
targets carry Map Switching (plus standalone Live Tuning on `1ME3B`); Launch
Control, CAN Telemetry v3, and Rotational Idle remain active on
`sh7058_7mfkavn86` and planned on relocated targets. A separate local TOML file
of profile schema 5 configures Launch Control and any optional `[can_telemetry]`,
`[map_switching]`, `[rotational_idle]`, and `[live_tuning]` sections. The values
below show the format and are not recommended settings:

```toml
schema_version = 5
rom = "sh7058_7mfkavn86"
name = "launch-maps-2-3"

[launch_control]
stationary_enabled_maps = [2, 3]
rolling_enabled_maps = [2, 3]
coolant_min = 10
coolant_max = 220
stationary_max_speed = 30
stationary_min_pedal = 150
stationary_trim_band_native = 32
rolling_min_speed = 200
rolling_max_speed = 1200
min_rpm_native = 160
rolling_min_pedal = 3
target_speed_offset = 0
window_width = 40
window_top = 20
u_rate_limit = 50
integrator_limit = 500
abort_above = 150
abort_below = 100
stationary_timeout_ticks = 488
rolling_timeout_ticks = 781
rearm_ticks = 98
speed_frame_age_limit = 10
live_rpm_min_native = 200
live_rpm_max_native = 440
rpm_step_native = 8
stationary_rpm_native = [320, 320, 360, 320, 320]
stationary_soft_width_native = [0, 16, 16, 0, 0]
stationary_trim = [0, 10, 10, 0, 0]
rolling_ki = [0, 2, 2, 0, 0]
rolling_trim = [0, 20, 20, 0, 0]
floor_command = [0, 120, 120, 0, 0]

[can_telemetry]
enabled = false
can_id = 0x6F0
tick_divisor = 1
```

Run it with:

```bash
make rom-build INPUT=INPUT.bin OUTPUT=OUTPUT.bin \
  PROFILE=LOCAL-PROFILE.toml
```

`stationary_enabled_maps` and `rolling_enabled_maps` use one-based map numbers.
`stationary_rpm_native`, `stationary_soft_width_native`, `stationary_trim`,
`rolling_ki`, `rolling_trim`, and `floor_command` are map-slot fields: a scalar
sets all five maps, and a list of five values sets Maps 1 through 5 in order.
Omitted fields in `[launch_control]` fall back to `launch_control.Calibration()`
defaults; unknown fields and legacy `[rolling_launch]` profiles (schemas 1
through 4) are rejected. Every slot must satisfy its field
contract whether or not its map is enabled, and the resulting 108-byte `LCCF`
v1 configuration must pass the independent fail-closed model.
The builder writes the efficiency table from F of the image it builds; the
table is not a profile field.
`rom` may name an applicable registered family or one exact member. Enabled
Launch Control settings require a member of `sh7058_7mfkavn86`. A relocated
target uses the disabled Launch Control record.
Optional root tables in schema 5 profiles:

- `[can_telemetry]`: strict keys `enabled`, `can_id`, and `tick_divisor`.
- `[map_switching]`: cruise-free selector flags (`ascd_enabled`,
  `cruise_free_enabled`, `tach_allowed`, `mil_enabled`), thresholds/timers, and
  optional EEPROM persistence fields (`eeprom_persistence`,
  `eeprom_write_delay_ticks`, `eeprom_wip_timeout_ticks`,
  `eeprom_max_retries`).
- `[rotational_idle]`: `sh7058_7mfkavn86` only: `enabled_maps`, controller
  fields (`q_max`, `kp_q8`, `ki_q8`), and per-map slot fields
  (`target_rpm_native`, `air_add_native`, `fixed_ign_cmd`).
- `[live_tuning]`: `sh7058_7mfkavn86` and `1ME3B` only: optional
  `build_fingerprint` and `session_key` overrides.
Speeds and the window and abort fields are km/h*10; `rolling_min_speed = 0` and
`rolling_max_speed = 0` disable their side of the Rolling activation range, and
`rolling_min_pedal = 0` disables the Rolling pedal-position activation gate.
RPM fields are native counts of 12.5 RPM, `stationary_max_speed` is km/h*10,
the trims and the floor are APC command counts, the controller fractions are
thousandths, the timers count runtime ticks, and `launch-control.md` states the
branches and the contract of every field.
Concrete profiles remain local and are not versioned.

### Editor changes to map slots

The ROM editor (`defs/rom-defs/`) exposes
each map's Stationary RPM target and soft width in RPM, the Stationary and
Rolling trims in degrees, the Rolling integral gain, and the timing floor in
degrees ATDC. A zero soft width is the hard two-step.
The floor display is `floor_command - 110`; a negative ATDC value is before TDC.
The unsigned stored gain has the runtime's signed-positive limit of 32767. Each
trim is limited to 0..40 degrees. The efficiency table is hidden from the
editors. A map-slot edit leaves the table current.

After editing the F table, normalize the image into a new file:

```bash
uv run python -m patches.build_rom tmp/edited.bin \
  --refresh-launch-control \
  --output tmp/ready.bin
make preflash INPUT=tmp/ready.bin ROM=JK08A
```

The command rewrites only the efficiency table from F of the edited image and
the checksum fields. It rejects invalid independent settings, unknown or
partial runtimes, illegal calibration changes, and a result that does not
rebuild byte for byte. It never replaces the input. The image remains
`UNTESTED`; the firmware-scoped clean-commit and CI `Verify` checks of preflash
remain mandatory. A direct editor save of F with a stale table is refused by
preflash with the normalization command.

The efficiency table covers every retard count 0..40 of the F axis, so no
slot field depends on it, and an editor never computes it. Calibration
extraction and `rom-calibrate` preserve all logical map-slot settings and
derive the table again after F-table calibration bytes are applied.

Rolling Launch and CAN telemetry settings edited in a built image through an
editor travel in the extracted profile of the calibration transfer. Application
of a calibration file refuses a build whose configuration records differ from
the extracted settings and names the differing components, such as
`rolling_launch` or `can_telemetry`. Disabling Map 1 Rolling Launch through an
editor therefore carries over only through the extracted profile or an explicit
replacement. On a Rolling Launch layout with the spark-cut hold actuator, the
application also refuses a calibration that sets the misfire-latch byte
`ROM8[0x00008C2E]` to the actuator marker `0x01`, and `make preflash` refuses
such an image through its rebuild.

## CAN telemetry v3 configuration

The optional `[can_telemetry]` table is strict: `enabled`, `can_id`
(`0x001..0x6F0`, reserving the 16-ID block `can_id..can_id + 0x0F`), and
`tick_divisor` (`1..255`). Omitting it selects the disabled default
(`enabled = false`, `can_id = 0x6F0`, `tick_divisor = 1`). CAN Telemetry v3 is
active on `7mfk` (`JK08A`, `JK00A`, `JK03A`, `JK03B`) and `planned` on the
relocated non-`7mfk` targets until JK08A v3 road validation completes.

On `7mfk`, the builder configures stock-inactive mailbox 26 (`0x000097BE`) as
interrupt-enabled transmit type 4 for `can_id` (reprogrammed per frame across
`can_id + 0..9` at runtime) and configures mailbox 31 for polled CRC-16
control on `can_id + 0x0F` (`0x6FF`). `enabled` controls ROM byte `0x000D4E03`
(default `00`); persistent startup streaming is managed via EEPROM record v2
(`AUTOSTART_ON`/`AUTOSTART_OFF`), and `START`/`STOP` override streaming until
reset.

The 16-byte runtime configuration record binds magic `0x4354`, protocol
version `3`, enable state, schema version `3`, core frame count `9`, divisor,
base CAN ID, schema CRC-16 (`0x94E7`), and integrity word `0x54454C33`
(`TEL3`). The current active and future allocations are listed in
`runtime-reservations.md`.

## Output contract

One successful file build creates four non-overwriting artifacts:

- `OUTPUT.bin`;
- `OUTPUT.bin.sha256`;
- `OUTPUT.bin.md5`;
- `OUTPUT.bin.manifest.json`.

An existing byte-identical set is accepted as idempotent. A conflicting file
found before staging causes the invocation to fail before any missing artifact
is created. Missing artifacts are written to temporary sibling files, flushed,
synchronized, and read back before publication. Sidecars are published before
the ROM, using atomic links that cannot replace existing files. An ordinary
publication failure removes only unchanged files created by that invocation;
identical files from an earlier attempt remain available for a retry. An
interruption can leave complete sidecars or temporary files, but cannot expose
a partially written ROM at its final path. The default output is adjacent to
the input; inputs under `rom-images/` require an explicit `--output`.

The JSON manifest binds the stock input, all enabled runtime stages (Map
Switching, Launch Control, CAN Telemetry, Rotational Idle, and Live Tuning),
their runtime configurations, CAN mailbox record, final output, checksum
values, write-set counts, exact instruction audit counts, and any
`calibration_transfer` or `supersession` provenance. Manifest schema 6 records
both the series and exact member. Every new image is marked
`hardware_status=UNTESTED`; software verification does not make it eligible for
flashing without target-specific bench and vehicle gates.

Manifest input and output paths are resolved absolute paths. Relative and
absolute spellings of the same paths produce byte-identical manifests.

The `input` section holds the path, SHA-256, and checksum values of the stock
image. `output.configuration` contains the `rolling_launch` and `can_telemetry`
records (each `null` when unsupported by the target), their decoded settings,
the Launch Control efficiency table of the output as `efficiency_hex`, the
telemetry mailbox record, and `rotational_idle` / `live_tuning` records when
enabled on the target. The `profile` section describes the selected output
profile.
