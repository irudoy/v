# Five-slot map switching

This document defines the five-slot map-switching runtime contract across the
supported ROMs, with canonical addresses, payload details, and vehicle captures
scoped to the exact `7MFK` (`JK08A`) code base. The runtime provides five
calibration slots, steering-wheel (ASCD) and optional cruise-free (brake/APP)
selection, atomic limiter publication, optional MIL confirmation on `0x551`
byte 3 bit 5, stationary slot display on the tachometer (`0x180`/`0x1F9`),
and optional two-copy external EEPROM slot persistence.

The authoritative storage, hook, family, and payload metadata is held in:

- `map-switching-layout.toml` for canonical `7MFK` ROM/RAM ownership and runtime
  structure;
- `map-switching-payloads.toml` for exact canonical `7MFK` assembled payload
  bytes;
- `../rom-address-profiles.toml`, `../runtime_targets.py`, and
  `../runtime-target-payloads.toml` for the eight relocated profiles (`JK00C`,
  `JK00D`, `JK78C`, `1ND0A`, `1ND3B`, `JU66B`, `1ME3B`, `1EK7A`);
- `map_switching_selector.py`, `map_switching_cruise_free.py`, and
  `map_switching_eeprom.py` for the independent state, publication, and
  persistence models;
- `../hardware-results.toml` for immutable historical image identities and
  hardware outcomes.

This document does not define a concrete tuned image. Calibration profiles,
derived ROM bytes, and active tune identities remain local and unversioned.
See `map-switching-cruise-free.md` for the stationary selection modes,
vehicle-speed guard, MIL and tachometer behavior, dual-page EEPROM persistence,
and cross-ROM stock evidence.

## Status and scope

Software verification is tracked per ROM and composition through
`tools/sh_elf_run/` and the repository verification gates; executable acceptance
and board results remain independent. Vehicle capture of `JK08A` firmware
`1.11` confirms Map 2 and Map 3 commits, serialized pulse counts, and selected
calibration effects. That firmware emits ASCD display state 6 during the ON
phase, and the exact target lights CRUISE at once and SET after a delay.
`hardware-results.toml` records state-4 pulses and the operator's observation
of SET together with CRUISE under
`map_switching.feedback_vehicle_2026_09_21` and
`map_switching.feedback_vehicle_2026_09_22`. Those observations belong to
their registered images and captured pulse timings. MSCF v2 uses the MIL as
its sole lamp feedback and leaves CRUISE and SET under stock control.
`hardware-results.toml` records hardware qualification for each exact image
and its tested scenarios.

On the canonical `JK08A` layout, the runtime switches these families:

| Family | Access path |
| --- | --- |
| DFCO hold | lookup adapter |
| DFCO cut | lookup adapter |
| DFCO full restore | lookup adapter |
| DFCO intermediate restore | lookup adapter |
| high-octane ignition timing-state surface | lookup adapter |
| high-detonation ignition timing-state surface | lookup adapter |
| default/post-transition timing-state addend (`0x12196`) | lookup adapter |
| warm DFCO-transition timing-state addend (`0x1219E`) | lookup adapter |
| exhaust CVTC target | lookup adapter |
| main fuel compensation | lookup adapter |
| fuel-cut limiter cluster | RAM shadow |
| throttle limiter cluster | RAM shadow |

Shared axes, sensor models, VTC/VVEL data, diagnostic controls, NATS data, and
all unlisted calibrations remain single-copy stock data.

## Slot contract

`map-switching-layout.toml` (and each relocated target in `runtime_targets.py`)
declares five one-based user slots. The runtime stores a zero-based active
index. Map 1 occupies each stock calibration address and serves as the fallback
slot whenever no valid persisted slot is restored; Maps 2 through 5 occupy
layout-owned ROM ranges. When EEPROM persistence is enabled, cold boot restores
the latest valid committed slot (`1..5`) before publishing the limiter shadows.

The production builder starts from the registered stock image and initializes
Maps 2 through 5 from Map 1. The calibration transfer of `rom-builder.md`
carries edited Map 1 through Map 5 bytes across builds and supported legacy
upgrades, while `build_rom.py` (`[map_switching]` profile parsing) carries
`MSCF`/`MSPE` selector, feedback, and EEPROM persistence settings. Extraction
rejects partial runtimes, unknown payloads, mixed hooks, and modifications to
protected code.

On the canonical `JK08A` layout, the ten adapter-backed families select a ROM
base for the active slot before entering the displaced stock lookup, and the
two limiter families use RAM shadows because their consumers read clusters
through several paths that cannot be changed independently. Relocated layouts
project their own switched family counts as tabulated in
`../../rom-images/support-matrix.md`.

## Selector input

### ASCD input and arbitration

The selector host runs after the stock ASCD input debounce and consumes the
stock previous/current one-hot button pair:

| Code | Meaning |
| --- | --- |
| `0x01` | MAIN |
| `0x02` | CANCEL |
| `0x08` | SET/COAST |
| `0x10` | RESUME/ACCEL |
| `0x20` | all buttons released |
| `0x00` | invalid, fail closed |

The pair exists only while bit 0 of the cruise control configuration byte
enables the steering switch decoder. Stock JK08A holds `0x2B`. JK00A, JK03A,
JK03B, JK00C, JK00D, 1ND0A, and 1ND3B hold `0x00`, so their decoder stores no
button code and ASCD button gestures remain inactive until the Cruise Control
Switch of their definitions selects ICC Switch (5 Buttons);
`cruise-control-switch.md` states the byte, the decoders, and the retrofit of
the ICC steering switch. With cruise-free selection enabled, brake/APP input
can still cycle slots when the stock steering switch decoder is disabled, and
EEPROM persistence can still restore a valid non-default slot at cold boot.

ASCD selection requires `MSCF` flag bit 0, a clear MAIN switch bit, a
structurally valid selector state, and access to the selector host when
Rolling Launch releases it. Entry also requires an idle MIL pulse queue. On
JK08A, the MAIN
switch block of the stock ASCD task copies bit 0 of the stable switch code into
the MAIN switch bit: bit 0 of the calibration byte `ROM8[0x8B28]` enables the
block, and its clear bit 7 selects the switch code as the source.

Bit 0 of the stable switch code is the MAIN code `0x01`, which the switch code
holds only while MAIN is pressed, so on JK08A the MAIN switch bit follows the
MAIN switch itself. The MAIN state that each press toggles, `0xFFFF4251.bit1`,
and `0xFFFF424E.bit1`, which select ASCD display states 5 and 4, are not
selector inputs. `hardware-results.toml` records the MAIN presses of the target
vehicle under `map_switching.ascd_main_vehicle_2026_09_21`.

Gestures are made with the cruise MAIN state off. A press of MAIN turns the
state on and lights the CRUISE lamp, and while it is on, a SET/COAST press
between approximately 40 and 144 km/h engages cruise control (2007 G35,
EC-57). The selector does not read the state, so with it on, the first SET of
a gesture in that speed range both arms the selector and engages cruise
control. The same rule covers the CANCEL hold of Rolling Launch.

### Mode 1: Stationary cruise menu

A fresh zero-speed CAN sample (`speed == 0`), a released accelerator, and an
idle selector allow a continuous CANCEL hold to open the menu after
`cancel_hold_ticks` (20 selector ticks, 1.024 s by default). The menu starts on
the active map, requests one MIL flash, and shows the candidate as
`1000..5000 RPM` when tachometer feedback is enabled. A fresh RESUME/ACCEL
edge advances one slot and a fresh SET/COAST edge moves back one slot, both
wrapping through Maps 1..5 and restarting the inactivity timer.

A fresh CANCEL press, `menu_timeout_ticks` of inactivity (586 ticks, about
30 s by default), or loss of the live stationary predicate commits the
candidate and requests one MIL flash. The original held CANCEL does not
count as a fresh press. Motion restores live tachometer output immediately
and leaves the candidate for the next selector tick to commit. Pressing
the accelerator aborts the menu and clears the tachometer override without
committing, giving Rolling Launch priority. Pressing ASCD MAIN or receiving
an invalid button code also aborts the menu.

### Mode 2: Moving cruise direct gesture

At `speed > 0`, SET plus CANCEL taps selects the slot directly. The
host routes to this gesture when the live stationary predicate is false and
the menu is idle. An armed direct gesture retains ownership until it commits
or resets.

```text
released -> SET                    arm, count = 0
SET -> CANCEL -> SET               add one completed pulse
SET -> released                    commit the counted slot
```

One through five completed CANCEL pulses select Maps 1 through 5. SET remains
held while CANCEL is tapped. Releasing SET after a completed pulse commits
the counted slot and requests that many MIL flashes. A release before the
first completed pulse does not commit a map. The tachometer displays live RPM
throughout the gesture.

The selector resets its transient state and retains the validated active map
for any of these conditions:

- the MAIN switch bit of the stock ASCD flag byte is set;
- RESUME, zero, or another unexpected code appears while armed;
- a transition does not match the current phase;
- the count exceeds the slot count;
- the gesture reaches its timeout;
- selector or feedback state is corrupt.

An invalid active index resolves to Map 1. The timeout is defined by the
reference model and exact assembly payload, not by a user-editable table.

### Mode 3: Stationary brake+APP selector

With `MSCF` cruise-free selection enabled, an idle selector accepts the
brake+APP gesture at `speed == 0` with both RPM readings equal to zero. With
the brake held and both APP readings plausible, a debounced accelerator
release followed by a debounced full press opens selection on the active
map, requests one MIL flash, and displays the slot on the tachometer when
enabled. Each subsequent debounced release and full press advances the
candidate (`1 -> 2 -> 3 -> 4 -> 5 -> 1`). Releasing the brake commits the
candidate, requests one MIL flash, and restores live tachometer output.

Only one selection mode owns the selector at a time. An active cruise menu
or a pending direct gesture blocks brake+APP selection, and an active
brake+APP selection blocks cruise menu entry. See
`map-switching-cruise-free.md` for the full `MSCF` contract and per-ROM stock
inputs.

## Atomic publication

Map publication executes under interrupt masking:

1. Normalize the requested index (out-of-range indices map to Map 1).
2. Save and mask interrupts (`SR.I = 15`).
3. Copy the requested fuel-cut and throttle limiter clusters into the published
   RAM shadows (and on `7MFK`/`8MFK`, the throttle runtime scalar), clear
   transient selector/feedback state, and publish the active index last.
4. Restore the processor status register.
5. Queue visual feedback only after the commit succeeds.

The canonical `JK08A` primary RAM reservation is:

| Range | Purpose |
| --- | --- |
| `0xFFFF5D00..0xFFFF5D07` | active index, selector state, and feedback state |
| `0xFFFF5D10..0xFFFF5D1B` | fuel-cut limiter shadow |
| `0xFFFF5D20..0xFFFF5D3B` | throttle limiter shadow and selected scalar |

Active `JK08A` extension RAM for cruise-free selection and EEPROM persistence
occupies `0xFFFF6000..0xFFFF605F` (see `runtime-reservations.md`); relocated
targets declare their primary and extension RAM spans in
`rom-address-profiles.toml`.

At cold boot, `startup_wrapper` sets a safe Map 1 index before calling the
displaced stock initializer, initializes cruise-free and EEPROM RAM state,
restores the latest valid persisted slot when EEPROM persistence is enabled,
and commits that slot's limiter shadows. On `7MFK` and relocated SH7058 targets
(`JK00C`, `JK00D`, `JK78C`), where the stock warm caller shares the startup
pointer, warm operational reinitialization retains the valid live active index
and cruise-free/EEPROM extension RAM, runs the stock initializer, and recommits
the live slot (normalizing an invalid index to Map 1 and clearing transient
primary selector/feedback state). On SH7059 (`1ND0A`, `1ND3B`, `1ME3B`,
`1EK7A`), the stock warm caller loads a separate ROM pointer and calls the
stock initializer directly. The stock fallback clear boundary remains
unchanged.

On canonical `JK08A`, the selected `0x942C` word is present both inside the
complete throttle-cluster shadow and at `0xFFFF1796`, the dynamic-threshold
state consumed by `FUN_0007584E`. The existing scalar hook at `0x77BAC` also
exposes the selected word to `FUN_00077892`, which calculates a
transmission-derived signed request. Its downstream selector `FFFF41A6.bit3`
is set during a gear change with TCM status 3 and for the 307.2 ms hold after
it, and the 2026-09-22 road captures show such episodes in 4-3 and 3-2
downshifts ([`../../defs/analysis/can/JK08A.can.md`](../../defs/analysis/can/JK08A.can.md#transmission-request-interface)).
A map with a lowered `0x942C` slot can therefore also lower the shared request
in those downshifts, and controlled `0x942C` A/B profiles compare the primary
limiter outside those episodes.

## VQ37 projected variant

1ND0A, 1ND3B, 1ME3B, and 1EK7A include the four 8x8 state-code ignition
surfaces that their coordinators read through a lookup and an adapter of their
own. The selector
aborts on the MAIN switch bit of the ASCD flag byte, which the entity files
state per layout as the named bit `main` of `ascd_state/ram`: bit 4 of
`0xFFFF450B` in JK78C, bit 5 in 1ND0A and 1ND3B, bit 1 in 1ME3B, and
bit 7 of `0xFFFEBD15` in 1EK7A. The stock
calibration of 1ND0A and 1ND3B clears bit 0 of `ROM8[0x8A11]`, which disables
the steering switch decoder and the MAIN switch block of their ASCD task until
the Cruise Control Switch sets it. On 1EK7A the same editor control selects
`0x2B` at `0x8AD9` to enable the decoder. The VQ37
layout retains the four DFCO rows and two ignition surfaces, provides a default
and an alternate family for both warm-idle timing and fuel compensation, and
replaces the canonical 2x2 fuel-cut table with two uint16 caps plus independent
eight-point activation and release curves. The duplicated pairs are read with
one index byte through one interpolator and carry no engine-bank identity, so
each family is named by the selector arm that reaches it. The throttle limiter remains one selected
uint16 scalar. The source exhaust-CVTC 16x16 surface is not projected because
the VQ37 architecture removes exhaust camshaft timing control. The declared
absent roles are owned by the target-native table registry; this surface has
no replacement exhaust-CVTC curve model.

The primary projected RAM allocation for `JK78C`, `1ND`, and `1ME3B` is:

| Range | Purpose |
| --- | --- |
| `0xFFFF0C00..0xFFFF0C07` | active index, selector state, and feedback state |
| `0xFFFF0C10..0xFFFF0C13` | activation and release fuel-cut caps |
| `0xFFFF0C14..0xFFFF0C33` | activation and release fuel-cut curves |
| `0xFFFF0C38..0xFFFF0C39` | selected throttle scalar |

`1EK7A` places the same primary RAM layout at base `0xFFFF5600`
(`0xFFFF5600..0xFFFF5639`). Across both VQ37 and `8MFK` (`JK00C`/`JK00D`)
relocated targets, cruise-free selection and EEPROM persistence add
profile-specific ROM/RAM spans and direct startup/CAN chaining bindings
documented in `map-switching-cruise-free.md` and `rom-address-profiles.toml`.

The limiter commit uses two-byte transfers because the 1ND stock containers
are only word-aligned. Target-specific literal hooks redirect the complete
stock 190-byte fuel-cut state machine to these shadows. JK78C binds one cap
pair and one adjacent curve pair; 1ND binds the activation and release curve
pointers independently. Exact stock coordinator, predicate, calibration, and
RAM bindings are recorded in `../../defs/registries/vq37-native-fuel-cut.toml`.

## Visual feedback

The feedback wrapper calls the stock CAN serializer first. When
`MSCF.flags.bit3` (`mil_enabled`) enables an active pulse sequence, the wrapper
sets CAN `0x551` byte 3 bit 5 (`0x20`) during the ON phase. During OFF,
canonical `7MFK` clears bit 5 and relocated targets preserve the stock MIL
request. Byte 5, including the stock CRUISE and SET display state, remains
exactly as the stock serializer writes it. The
[`0x551` serializer bindings](map-switching-cruise-free.md#stock-mil-request-0x551-byte-3-bit-5)
include the `0x2A` transmit record offset on `JK00C` and `JK00D`.

Each stationary mode requests one MIL flash on entry and one on commit.
The moving gesture requests the one-based map number in flashes on commit.
A pending sequence blocks new selector entry. Invalid feedback state clears
the queue and preserves the stock frame. Two zero phase counts disable
feedback. A configuration with only one zero phase count is invalid.

### Stock ASCD display-state encoding

The field is the stock ASCD display state. Scheduler `FUN_00020DFE` copies the
`0x58` bytes at `0xFFFF4124` to `0xFFFF40CC` through block copier `0x22038` at
`0x2132C`, so serializer source `0xFFFF40D0` is the latched copy of state
`0xFFFF4128`. `FUN_000CEABC` writes that state at `0xCEE1A` and drives SET-lamp
flag `0xFFFF4252.bit0`; `FUN_000CF020` reports CRUISE LAMP in DID `0x130E` for
states 4, 5, and 6.

| State | Stock condition | CRUISE | SET |
| ---: | --- | --- | --- |
| `0` | none of the conditions below | off | off |
| `4` | `0xFFFF424E.bit1` | on | on |
| `5` | `0xFFFF4251.bit1` | on | off |
| `6` | `0xFFFF41AD.bit1`, or `0xFFFF424C.bit0` with `0xFFFF4251.bit1` | on | inverted on a countdown reloaded with 20 |

State 6 has priority over state 4, and state 4 over state 5. The stock writer
produces no other value. Its display-state block executes only while
`ROM8[0x8B28]` has bit 0 set and bit 1 clear. Stock JK08A holds `0x2B`, and no
other store to the state exists in the decompiled image, so the stock frame
carries state 0; the saved target-vehicle captures agree.

The serializer transmits the state and not the SET-lamp flag. Exact-target
observations of injected state 6 show CRUISE lighting at the start of each ON
phase, SET following after a short delay, and both going dark together at
state 0; firmware `1.11` emits that state as byte 5 value `0x62`. The injected
field is constant for the whole ON phase, so the delay originates in the meter,
which is consistent with a meter-side blink timer for state 6. State 4 is the
only stock state with both lamps steadily lit, and exact-target observation of
the 2026-09-21 and 2026-09-22 map feedback pulses shows SET lighting together
with CRUISE; `hardware-results.toml` records it under
`map_switching.feedback_vehicle_2026_09_21` and
`map_switching.feedback_vehicle_2026_09_22`. The meter firmware is not
analyzed.

### Timing

The layout default is 20 ON invocations and 20 OFF invocations. On canonical
`JK08A` (where the `10.24 ms` serializer period and 10-tick transmit divider
are verified), frame `0x551` transmits every `10*Tcan = 102.4 ms`, so each
phase lasts about 205 ms and spans two transmitted frames (one pulse period
about 410 ms); on relocated targets, the `10.24 ms` serializer period is
verified while the per-target `0x551` transmit divider remains separate. Counts
that are multiples of ten give every phase the same number of transmitted
frames regardless of alignment on that divider. The locked assembly payload
keeps 10/10, and complete compositions write the layout default. On the exact
`JK08A` target, 10/10 is too fast to count and 30/30 is slower than needed.

In combined `7MFK` compositions that include Rolling Launch, the Rolling Launch
dashboard arbiter runs after this wrapper only when the pre-call feedback state
is idle. A queued map pulse has strict priority over Rolling Launch indication
for the complete serialized frame.

### Registered earlier engines

On exact `7MFK`/`JK08A` images, calibration extraction accepts complete images
whose feedback engine is one of the registered exact fingerprints that emit
state 6: the partial `0x9F` clear mask and the full `0x8F` clear mask, each
with 10/10, 15/15, or 30/30 phase counts. Firmware `1.11` carries the full-mask
engine with 30/30, unit SHA-256
`d64600dd5be497cf49df077956e2ac86159b0366ecc485b33c5633e146b4e66a`.

## Active calibration evidence

The firmware `1.11` moving capture is bound to its exact image and trace hashes
in `hardware-results.toml`. The input stream contains a two-pulse selector
gesture committed at trace offset `112.3953 s`, followed by exactly two
post-commit feedback pulses. A three-pulse gesture committed at `178.1622 s`
is followed by exactly three post-commit feedback pulses. The engine remains
at stationary idle across each commit without a fuel-inhibit transition or an
abrupt timing-coordinate discontinuity. This is consistent with the atomic
publication contract.

The same trace supplies a causal calibration check. Under warm lift-off below
`5000 RPM`, the initial stock-family segment contains 957 full `0x3F` fuel
inhibit samples among 1,534 selected samples. Map 2 contains zero among 2,132,
and Map 3 contains zero among 6,098. The six calculated injection words remain
nonzero in the selected-map intervals. Map 1, Map 4, and Map 5 have identical
bytes for every switched family in this exact image, so the initial segment is
a stock-family fingerprint rather than a unique in-band slot identifier.

Only six of the twelve switched families differ between Maps 2 and 3 in this
local image: all four warm DFCO threshold families, the `0x12196` timing-state
family, and the column-0 release cell of main fuel cut `0x0934E`. High-octane
timing state, high-detonation timing state, `0x1219E` warm transition timing,
exhaust CVTC target, the main fuel-compensation surface, and the
request-limiter scalar are
byte-identical between the two slots. They cannot explain an A/B difference in
this capture. Exact per-image calibration values remain local and unversioned.

Map 2 and Map 3 have the same fuel, high-octane timing state,
high-detonation timing state, idle-timing, and request-limiter content relevant
to the matched lift-off window. Their slot-specific `0x12196` content differs.
At `4000..4400 RPM`, matched warm
lift-off samples have the same median calculated injection value and nearly
identical BFS, while the median final timing coordinate changes from 14 on
Map 2 to -2 on Map 3. The exact 16-count output difference matches the
per-slot calibration difference. Exact selector analysis identifies `0x12196`
as the default/post-transition source and `0x1219E` as the warm transition
source while its 85-count timer is nonzero. This establishes that the
`0x12196` family is operational during warm deceleration and that its centered
result reaches the final software timing coordinate. The catalog-derived
`Cold Idle` label is retained only as provenance, not as the presentation name
or an exclusive physical qualifier. A crank-referenced degree scale remains
unverified.

The moving capture is also sufficient to isolate `0x12818` within the changed
restore pair. Every selected sample is in the stock speed-count-4-or-above
classifier, where exact code ignores upper/intermediate table `0x1298C` and
compares RPM only with the effective lower/full-restore threshold. Entry and
Hold changes are therefore unnecessary for the observed DFCO suppression.

This capture does not distinguish Map 2 from Map 3 through DFCO below
`5000 RPM`, because both calibrations intentionally suppress the state in that
region. It also does not reach the per-slot main fuel-limiter boundary. Those
specific slot differences remain unexercised.

## Diagnostic mirror

The selector mirrors default versus non-default map state into bit 7 of the
target's `diagnostic_state` byte (on canonical `JK08A`, `0xFFFF2A84`, exposed
through raw DID `0x130E`). The bit is custom instrumentation and has no factory
CONSULT status meaning. It is not required for normal selection or feedback.

## ROM composition

`../build_rom.py` is the production entry point. It composes the five-layer
runtime stack (`Map Switching -> Launch Control -> CAN Telemetry v3 ->
Rotational Idle -> Live Tuning`, scoped by layout capability), applies a
local calibration profile, recalculates checksums, and verifies a closed write
set. The pure composition modules bind exact input identity, anchors, hooks,
layouts, assembly payload digests, and allowed write ranges. On `7MFK`, the
production checksum dependency order is:

```text
self-test B -> self-test A -> SUM16 A -> SUM16 B
```

The builder preserves all calibration outside declared component ranges. See
`rom-builder.md` for the complete image and output contract.

On `JK08A`, the base `claimed_rom` range is a legacy compatibility envelope
that includes gaps and addresses assigned to other layers. Exclusive
ownership follows the exact active writes in `map_switching_compose.py`.
The extension claims are `[0x000D6800, 0x000D6D80)` for the cruise-free
configuration and helpers, `[0x000D6E20, 0x000D7000)` for the stationary menu
and shared commit helper, and `[0x000D7200, 0x000D7A00)` for EEPROM
persistence. Active extension RAM covers `[0xFFFF6000, 0xFFFF6060)`.
`runtime-reservations.md` lists the future reserves, and
`rom-address-profiles.toml` declares the relocated allocations.

## Implementation inventory

| Artifact | Responsibility |
| --- | --- |
| `map-switching-layout.toml` | canonical `7MFK` allocation, hooks, families, and defaults |
| `map-switching-payloads.toml` | canonical `7MFK` exact assembled payloads |
| `../rom-address-profiles.toml` | relocated per-layout target symbols, hooks, and spans |
| `../runtime_targets.py` | relocated runtime layout projection and payload assembly |
| `../runtime-target-payloads.toml` | locked assembled payloads for relocated targets |
| `map_switching_layout.py` | structural validation |
| `map_switching_selector.py` | independent ASCD selector and publication model |
| `map_switching_cruise_free.py` | independent cruise-free selector, stationary, and tach model |
| `map_switching_eeprom.py` | independent two-copy EEPROM persistence model |
| `map_switching_assembly.py` | payload validation and source-byte binding |
| `map_switching_compose.py` | pure in-memory composition |
| `map_switching_stage.py` | isolated diagnostic application |
| `../build_rom.py` | production composition and checksum closure |
| `../../tools/ghidra/EmulateMapSwitching*.java` | canonical `7MFK` SH-2E p-code execution |
| `../../tools/sh_elf_run/verify_map_switching.py` | canonical `7MFK` GNU SH-2E executable gate |
| `../../tools/sh_elf_run/verify_runtime_targets.py` | relocated targets GNU SH-2E executable gate |
| `../../tools/mapkit/` | project-native JSON definitions (`defs/rom-defs/`) |
| `../hardware-results.toml` | immutable hardware-result registry |

Generated JSON definitions are projections of `kb/` and the patch layouts. They
are not independent sources of semantics.

## Verification gates

A composition is software-valid only when all applicable checks pass:

1. Exact target ROM size, identity bytes, and input checksums match.
2. Stock anchors, hook words, and protected-code bytes match their declared
   values.
3. Exact active ROM writes, active RAM, and shared future reserves are
   disjoint from every other owner.
4. Assembly sources reproduce the exact payload bytes in the manifests
   (`map-switching-payloads.toml` for canonical `7MFK`,
   `runtime-target-payloads.toml` for relocated targets).
5. Every hook and pointer table has either the complete stock form or the exact
   current form; mixed states are rejected.
6. Every output difference is inside the closed component and checksum write
   sets, and layout/hook assertions pass across all targets (with custom
   profile extraction/upgrade round-trips verified across canonical `7MFK` and
   relocated family representatives).
7. The Python reference models cover valid transitions, abort paths, corrupt
   state, slot boundaries, atomic publication, stationary/APP guards,
   MIL and tachometer feedback, and two-copy EEPROM fault handling.
8. On canonical `7MFK`, the Ghidra composition p-code fixtures cover adapter,
   limiter, selector, and feedback scenarios; the repository executable
   acceptance gate is GNU SH-2E (`make verify-firmware`).
9. The GNU SH-2E runner (`verify_map_switching.py` for canonical `7MFK`,
   `verify_runtime_targets.py` for relocated targets) independently executes
   all changed entries, stationary/APP guards, feedback preservation, cold and
   non-cold startup (including CAN startup chaining), and EEPROM
   write-admission/fault paths (open executable coverage items for stock warm
   call sites and SH7059 Service `0xA0/01` coexistence are tracked in
   [`map-switching-cruise-free.md`](map-switching-cruise-free.md#open-work-before-hardware-testing)).
10. Definition generation and validation agree with the layout and source CSV.
11. `build_rom.py --verify-only` accepts the exact candidate input and profile.

Software verification does not authorize flashing. Hardware validation must
confirm physical controls (ASCD and/or stop-switch/APP polarity), all five
selections, limiter isolation, map-family behavior, cluster feedback timing and
receiver coexistence (`0x551` MIL and `0x180`/`0x1F9` tach where used),
external EEPROM part/write-protection and power-loss recovery, warm
reinitialization, diagnostic/DTC coexistence, and normal stock operation. Final
semantic claims require CONSULT3P or bench evidence and engine validation.
