# Live Tuning (Dynamic RamTune) Runtime Specification

## Status and Scope

This document defines the architecture, memory ownership, hook and register ABI
contract, wire protocol, safety invariants, and verification plan for real-time
RAM-backed calibration editing (**Dynamic RamTune**) across the Hitachi CAN
SH7058 and SH7059 VQ HR / VHR ECU families.

- **Implementation status:** Canonical `7MFK` (`JK08A`, `JK00A`, `JK03A`,
  `JK03B`) 5-layer runtime (`MSCF -> LCCF -> CAN Telemetry -> RICF -> LTCF`)
  and standalone `1ME3B` (`SH7059`, VQ37VHR) 2-layer runtime (`MSCF -> LTCF`)
  are implemented with builder, extraction, upgrade, preflash, ROM definition,
  and GNU SH-2E execution gate coverage. Bench/vehicle qualification and ports
  to the remaining relocated targets remain open.
- **Canonical target:** Exact `7MFKAVN86` family (`JK08A`, `JK00A`, `JK03A`,
  `JK03B`), layered on top of the `Map Switching` (`MSCF v2`) ->
  `Launch Control` (`LCCF v1`) -> `CAN Telemetry v3` -> `Rotational Idle`
  (`RICF v2`) composition.
- **Standalone `1ME3B` target:** Exact `SH7059` (`1.5 MiB`) `1ME3B` image,
  layered directly on `Map Switching` (`MSCF v2`) using dedicated HCAN1
  mailboxes (`MB22` RX `0x6FF` / `MB26` TX `0x6FE`) without requiring
  `CAN Telemetry v3`.
- **Composition dependencies:**
  - On `7MFK`, `CAN Telemetry v3` is **required** (owns HCAN1 mailbox 26 ROM
    record, mailbox 31 initialization on `base + 0x0F`, `telemetry_config_valid`,
    `telemetry_crc16`, and `telemetry_handle_completion`). Live Tuning operates
    regardless of whether telemetry streaming is enabled (`enable = 0` or `1`).
  - On `1ME3B`, Live Tuning owns its own standalone HCAN1 mailbox pair (`MB22` /
    `MB26`), HCAN1 init wrappers, and CRC-16 helper, composing directly over
    `Map Switching` (`MSCF v2`).
  - `Map Switching` (`MSCF v2`) is **optional** on `7MFK` and **present** in
    the `1ME3B` 2-layer composition. When present, Live Tuning interoperates
    with slots `Map 1..5`, mirrors/reverts limiter shadows (`scalar_id 7, 8` on
    `7MFK`; `scalar_id 7, 8, 9` on `1ME3B`) through `limiter_commit`, and
    redirects the stock-lookup literals inside the `Map Switching` adapters.
    When absent, limiter scalar IDs return `ERR_UNAVAILABLE`.
- **Cross-ROM targets:** `1ME3B` (`SH7059`) is implemented; relocated SH7058
  layouts (`JK00C`, `JK00D`, `JK78C`) and remaining SH7059 layouts (`1ND0A`,
  `1ND3B`, `JU66B`, `1EK7A`) remain planned.

Every code redirection uses 4-byte pointer hooks in literal pools or vector
tables; no inline instruction patches are used in the canonical `7MFK` design,
and no existing runtime instruction bytes are modified.

## Hardware Constraints and Architectural Basis

Silicon behavior established from `refs/renesas-sh7059-sh7058s-hardware-manual.md`
and stock image audits rules out direct flash mutation and hardware RAM
emulation (`RAMER`) as primary live-tuning mechanisms:

1. **No engine-running flash programming:** The on-chip User MAT does not
   support read-while-write. Erasing one flash block takes `1.3..3.5 s`
   (`SH7058S`/`SH7059`) or up to `2..20 s` (`SH7058`), and programming takes
   `1..20 ms` per 128-byte page while CPU execution must stay in RAM. Flashing
   with the engine running stalls engine control and trips the external WDT.
2. **Hardware `RAMER` is unsuitable across families:**
   - On `SH7058S` (section 9.2.4 / 24.7), `RAMER` overlays only 4 KiB
     (`0xFFFF0000..0xFFFF0FFF`) onto one `EB0..EB7` block
     (`0x000000..0x007FFF`), whereas stock calibrations reside in `EB8`
     (`0x008000..0x01FFFF`).
   - On `SH7059` (Table 9.7 / section 25.4.4), `RAMER` overlays 16 KiB
     (`0xFFFE8000..0xFFFEBFFF`) onto `0x000000..0x003FFF` or
     `0x004000..0x007FFF` and **simultaneously** onto `0x100000..0x103FFF` or
     `0x104000..0x107FFF`. Both `0xFFFE8000..0xFFFEBFFF` (application RAM) and
     `0x100000..0x107FFF` (~97% occupied application code across `1ND0A`,
     `1ME3B`, and `1EK7A`) are actively used in stock firmware, and SH7059
     checksums cover `[0x006000, 0x008200)` and `[0x008200, 0x180000)`.
3. **External SPI EEPROM (`ST M95320`, 4 KiB) is too small for calibration
   tables:** After stock storage (`0x000..0x5AA`) and Map Switching persistence
   (`0x680..0x71F`), available space is insufficient for full surface tables.
4. **Software RAM redirection preserves all ROM self-test checksums:** Because
   no flash bytes change while live tuning is active, stock `SUM16` and
   background `Runtime XOR+SUM` integrity monitors (`patches/rom-selftest-checksum.md`)
   see unmodified flash and never raise `P0605`.
5. **Fast engine-off persistence geometry:** Every stock Map 1 calibration and
   both affected checksum domains (`SUM16 A` at `0x008200` and `Runtime A
   XOR/SUM` at `0x0096xx..0x0098xx`) lie inside a single 96 KiB erase block
   (`EB8`, `0x008000..0x01FFFF`). `SUM16 B` (`0x020000`) and `Runtime B` remain
   unchanged when only `EB8` calibrations are edited, enabling fast single-block
   commit when the engine is off (via exported `.bin` in PCMFlash or future
   CAN reflash).

### Background RAM March Test Concurrency Audit (`P0605`)

Stock `7MFK` executes periodic non-destructive RAM integrity tests across
`0xFFFF0000..0xFFFFBFFF` via `ram_march_test_primary_p0605_monitor`
(`0x0008CBA0`, called by `0x0008CB68`) and `0x0008CEEA`. Each pass saves one
32-bit RAM word, writes `0xAAAAAAAA`, writes `0x55555555`, verifies readback,
and restores the original word.

Exact SH-2E disassembly (`0x0008CBF8..0x0008CCC4`) proves both monitors are
safe with respect to interrupt- and DMA-level readers:

- Before touching the target word, the monitor saves `SR.I` and masks all
  maskable interrupts (`SR.I = 15` via `or 0xf0, r0; ldc r0, sr`).
- It calls `0x0008D0CC` to confirm all four DMAC channels are idle
  (`CHCR0..3 bit 0 == 0`) before modifying memory, skipping the word if any
  DMA channel is active.
- It restores the original word before restoring `SR.I`.

No maskable ISR (`ICI0A`, `GR11A/B`, `HCAN1 SLE1`) and no DMAC transfer can
observe the temporary test pattern. The Live RAM Pool requires no exclusion
from the stock RAM self-test on `7MFK`. Every relocated target requires the
same RAM march test concurrency audit before porting.

## Memory Layout (`7MFK` / `JK08A`)

### RAM Allocation (`0xFFFF6280..0xFFFF6FFF`, 3,456 Bytes)

The proven-free `7MFK` RAM span is `0xFFFF5D00..0xFFFF7000`
(`patches/jk08a-runtime-reservations.toml`). Existing runtimes and their
declared future reserves occupy `0xFFFF5D00..0xFFFF627F` (1,408 bytes),
leaving `0xFFFF6280..0xFFFF6FFF` (3,456 bytes) for `live_tuning`
(`3,392 B` active RAM + `64 B` exclusive `future_ram` reserve, matching the
ledger invariant in `patches/jk08a_runtime_reservations.py`):

| RAM range | Size | Purpose |
| --- | ---: | --- |
| `0xFFFF6280..0xFFFF62BF` | 64 B | Control state: unlock/lock flags, `scan_limit` (`0..16`), `active_count`, `prep` staging state, `stream` cursor / mode / `seq` / running CRC-16, `resp_pending`, `lt_tx_active`, `lt_tx_age` timeout counter, pending `0x6FE` response buffer (8 B), error/overrun counters |
| `0xFFFF62C0..0xFFFF62FF` | 64 B | **Scalar Shadow Block:** 18 B active MVP direct scalars + 46 B expansion reserve |
| `0xFFFF6300..0xFFFF637F` | 128 B | **Redirect Table (hot path):** 16 entries x 8 B `{u32 rom_addr, u32 ram_addr}` (`rom_addr == 0` marks an inactive slot) |
| `0xFFFF6380..0xFFFF63BF` | 64 B | **Redirect Metadata:** 16 entries x 4 B `{u16 length, u8 flags, u8 gen}` |
| `0xFFFF63C0..0xFFFF63FF` | 64 B | **Staging Buffer:** atomic multi-byte write staging (`<= 64 B`) for live-slot and axis updates |
| `0xFFFF6400..0xFFFF6FBF` | 3,008 B | **Dynamic Live RAM Pool:** dynamically allocated by host across any mapped 1D/2D tables and axes |
| `0xFFFF6FC0..0xFFFF6FFF` | 64 B | Exclusive erased `future_ram` reserve for `live_tuning` |

The 3,008-byte pool holds up to eleven `16x16 uint8` maps (2,816 B + 192 B
remaining) simultaneously, or a complete mixed working set (e.g., High-Octane
Timing, High-Detonation Timing, Fuel Compensation Main, Target AFR Main, Intake
CVTC, Exhaust CVTC, Engine Torque `512 B`, Dual MAF Bank 1 + Bank 2
`2 x 128 B = 256 B`, and eight 16-entry `u16` axes `256 B` = `2,560 B` with
`448 B` remaining). Tables can be unmapped and swapped on the fly without
reflashing.

### ROM Allocation (`0x000DA000..0x000DC400`, 9,216 Bytes)

Audited free ROM above `LCCF v1` (`0x000DA000`) runs through `0x000E1C2A`
(31,786 bytes). Live Tuning claims `0x000DA000..0x000DC400` (9,216 bytes),
split into `0x000DA000..0x000DC000` (`8,192 B` active executable code,
descriptor tables, and build configuration record) and
`0x000DC000..0x000DC400` (`1,024 B` exclusive erased `future_rom` reserve,
matching `patches/jk08a_runtime_reservations.py`), leaving ~22.6 KiB of free
ROM unassigned.

The fixed metadata records at the top of the active ROM block are:

- **`LTCF v1` configuration record (`0x000DBF00..0x000DBF7F`, 128 B):**
  - `+0x00..+0x03`: magic `b"LTCF"`
  - `+0x04..+0x07`: `u8 protocol_version` (`1`), `u8 max_slots` (`16`),
    `u8 scalar_count` (`7`), `u8 window_count` (`1..10`)
  - `+0x08..+0x0B`: `u16 pool_size`, `u16 cap_flags`
  - `+0x0C..+0x0F`: `u32 build_fingerprint` (non-zero, calibration-invariant)
  - `+0x10..+0x13`: `u32 session_key` (non-zero)
  - `+0x14..+0x17`: integrity tag `b"LT01"`
  - `+0x18..+0x1F`: 8 reserved zero bytes
  - `+0x20..+0x6F`: 10 x `{u32 start, u32 end}` allowed ROM calibration
    windows (first `window_count` sorted/disjoint non-empty spans, rest zero)
  - `+0x70..+0x7F`: 16 reserved zero bytes
- **Direct-scalar descriptor table (`0x000DBF80..0x000DBFFF`, 128 B):**
  - Up to 16 contiguous 8-byte 4-byte-aligned records (`7` active on `7MFK`
    for `scalar_id 0..6`): `{u32 rom_addr, u8 shadow_off, u8 total_bytes,
    u8 elem_width, u8 flags}`, where `flags bit0 = reject_zero`, zero-padded
    through `0x000DBFFF`. Used by `lt_startup_wrapper` for Flash-to-shadow
    initialization and by `LT_SCALAR_SET`/`LT_SCALAR_REVERT`.

## Firmware Redirection Architecture (`7MFK`)

### 1. Universal 2D Table Redirection (15 Finisher Literal Pools + 1 Inline Wrapper)

`7MFK` contains 16 2D lookup wrappers (`0x00026040..0x00026320` and
`0x000265F0..0x00026660`):

- **15 2D wrappers** tail-jump via 4-byte literal pools to one of five core
  finishers with `r4 = table_base`:

| Core finisher | Address | Wrapper literal pools | Covered surfaces |
| --- | ---: | ---: | --- |
| `interp_2d_u8` | `0x00026770` | 7 | Fuel Comp Main, Target AFR Main, Intake/Exhaust CVTC, 4x4/8x8/16x16 `u8` maps |
| `interp_2d_u7_preserve_flag` | `0x000267CC` | 1 | High-Octane, High-Detonation, Cold/Hot Ignition (`ignition_lookup`) |
| `interp_bilinear_u16_core` | `0x00026848` | 3 | Engine Torque, DBW/Throttle, Knock, 8x8/16x16 `u16` maps |
| `interp_bilinear_u16_core_copy2` | `0x00026B28` | 3 | Secondary 8x8/16x16 `u16` wrapper group |
| `interp_2d_u7_or_128` | `0x000268A4` | 1 | High-bit-sentinel 16x16 `u8` surfaces |

- **16th 2D wrapper (`0x000260BC`, 4x4 nearest-lower `u8`, single caller
  `0x00079538`):** Performs `mov.b @r4, r0` inline without a core finisher.
  Table-base redirection hooks its single caller literal pool `0x00079808`
  via `lt_r4_260bc`, and its axis-search pool `0x000260FC` points to
  `lt_axis_hook_26944` (axis-only redirection, avoiding any collision with
  pushed `Y_frac` at `@(0, r15)` during the second `jsr @r7`).

**2D Finisher Register ABI Contract (verified on exact SH-2E disassembly):**
- **Live-in registers:** `r0` (Y index), `r1` (Y frac), `r2` (X index), `r3` (X
  frac), `r4` (`table_base`), `r5` (row stride).
- **Free scratch registers:** `r6` and `r7` only.
- **Fast path (`scan_limit == 0`):** Uses only `r6` and `r7` with zero stack
  traffic (`mov.l`, `mov.b @r6, r7`, `tst r7, r7`, `bt` -> tail-jump to stock
  finisher; ~50..80 ns at 80 MHz).
- **Active path (`scan_limit > 0`):** Saves one scratch register (`mov.l r0, @-r15`),
  scans `scan_limit` entries of `redirect_table` at 8-byte stride comparing
  `rom_addr` against `r4` (skipping zero `rom_addr` entries naturally because
  valid `r4` is non-zero), replaces `r4` on match, restores `r0`, and tail-jumps
  to the stock finisher.

### 2. Universal Explicit Axis and Explicit 1D Table Redirection

All explicit-axis wrappers in `0x00026084..0x00026740` call one of six
axis-search cores (`0x00026944`, `0x00026984`, `0x000269C4`, `0x00026A0C`,
`0x00026B84`, `0x00026BC4`) through per-wrapper literal pools with the axis
base pointer in `r0` (`0x00026040` uses implicit shift helper `0x00026AE0` and
has no ROM axes).

All nine explicit 1D wrappers (`0x00026474`, `0x000264A0`, `0x000264CC`,
`0x000264F8`, `0x00026524`, `0x00026550`, `0x000266BC`, `0x000266E8`,
`0x00026714`) share an identical prologue:

```asm
sts.l pr, @-r15        ; SP+4 = saved PR
mov.l r4, @-r15        ; SP+0 = 1D table base pointer
mov   r5, r0           ; r0   = axis base pointer
mov.l @(pool, pc), r7  ; -> hooked axis search entry
jsr   @r7              ; entry sees r0 = axis_base, @(0, r15) = table_base
```

**Axis-Search and Explicit-1D Register ABI Contract (critical):**
- **Live-in registers:** `r0` (`axis_base`), `r4` (max byte/element index),
  `r5` (input value).
- **Callee-preserved registers across the first axis call in 2D wrappers:**
  - `r6` holds the **X-axis base pointer** (`0x00026204: mov r6, r0`).
  - `r7` holds the **function pointer** reused directly by the second
    `jsr @r7` without reloading in all same-axis-type 2D wrappers (`0x26084`,
    `0x260BC`, `0x26140`, `0x261B8`, `0x26270`, `0x262A8`, `0x26320`,
    `0x265F0`, `0x26628`).
- **Free scratch registers:** `r1`, `r2`, and `r3` only (all three are
  clobbered unconditionally by every stock axis-search core `0x26944..0x26BC4`).
- Therefore `lt_axis_hook_<core>` and `lt_1d_hook_<core>` MUST preserve `r6`
  and `r7` untouched and use only `r1`, `r2`, `r3` as scratch registers:
  zero stack usage on the fast path (`scan_limit == 0`), while the active
  path pushes scratch `r3` (preserving `r6`, `r7`) and restores `r15` before
  `jmp @r3`.

Because each wrapper owns its own literal-pool entry:
- **2D wrapper axis-search pools** target `lt_axis_hook_<core>`, which
  redirects `r0` only (2D table bases are redirected at the finisher).
- **Explicit 1D wrapper axis-search pools** target `lt_1d_hook_<core>`, which
  redirects both `r0` (axis base) and `@(0, r15)` (pushed 1D table base). Upon
  return, the wrapper pops the redirected RAM pointer into `r6` and reads the
  1D table directly from RAM.

### 3. Implicit 1D Table Redirection and `live_tunable` Coverage Boundary

Implicit 1D wrappers read `@(r4 + max)` directly on upper-clamp paths without
entering an internal finisher, so they are hooked at caller literal pools:

- **Dual MAF Transfer Curves (`2 x 64x1 uint16` = `256 B`):**
  `implicit_1d_u16_64_lookup` (`0x00026410`) has a single caller in `7MFK`,
  `dual_bank_maf_coordinator` (`0x0003A904`, shared literal `0x0003AB64`). One
  4-byte caller literal hook redirects both Bank 1 (`0x00014274`, 128 B) and
  Bank 2 (`0x000141F4`, 128 B) across the entire voltage range including upper
  clamp. Both banks must be mapped to keep Bank 1 and Bank 2 airflow balanced.
- **DFCO (`0x00026388`) and Idle Ignition (`0x00026370`):**
  - With `Map Switching` installed: Live Tuning redirects the 4-byte stock
    wrapper data literals inside `full_dfco_adapter` (`0x000D24C8`) and
    `idle_ignition_adapter` (`0x000D402C`) to thin `lt_redirect_r4` stubs
    (replacing only the 4-byte pointer literals, not instruction bytes) so
    `Map 1..5` DFCO and Idle Ignition bases redirect after slot selection.
  - Without `Map Switching`: Live Tuning hooks the stock caller literals
    (`0x0004FDD0`, `0x00050258`, `0x0004B224`) directly.
- **Other implicit 1D tables (`flash_only` in MVP):** The remaining implicit 1D
  wrappers (`0x26358`, `0x263A0`, `0x263BC`, `0x263D8`, `0x263F4`, `0x2642C`,
  `0x266A0`) and non-DFCO/non-idle-ignition callers of `0x26370`/`0x26388` are
  not hooked in the MVP. Host table metadata MUST classify every ROM definition
  with an explicit `live_tunable` capability (`2d_finisher`, `explicit_1d`,
  `explicit_axis`, `hooked_implicit_1d`, `direct_scalar`, `ms_limiter_shadow`,
  or `flash_only`) and refuse live mapping of `flash_only` tables rather than
  silently mapping a table the ECU still reads from Flash.

### 4. Composition with Map Switching and Startup Chain

- **Lookup composition:** `Map Switching` hooks external caller literal pools
  and loads the active slot's ROM base address (`Map 1..5`) into `r4`. Live
  Tuning hooks downstream and matches on the exact `rom_addr` in `r4`. A live
  overlay can target a specific slot (e.g., editing `Map 2` live while keeping
  `Map 1` as an unmodified Flash safety slot reachable instantly via
  steering-wheel switches).
- **Startup wrapper tail-jump contract:** `lt_startup_wrapper` hooks the
  startup chain (`0x00027D28`), zeroes `0xFFFF6280..0xFFFF6FBF`, populates the
  Scalar Shadow Block from Flash (straight-line loop, no `jsr`), and exits via
  **tail-jump (`jmp @r0`) without pushing `PR` onto the stack** (chaining to
  `0x000D8100`, `ri_startup_wrapper`, in the `v3-8` composition). This
  preserves the incoming `PR` and stack depth for downstream cold-vs-warm
  detection (`0x00027C4C`). On both cold boot and warm operational reinit,
  Live Tuning resets cleanly to unmodified Flash behavior (fail-closed).
- **Limiter shadow interaction:** When the driver changes the Map Switching
  slot via steering-wheel controls, `limiter_commit` (`0x000D3660`) reloads
  `0xFFFF5D10`, `0xFFFF5D20`, and `0xFFFF1796` from Flash. The host provider
  must observe `active_map_slot` from CAN telemetry and clear the live-synced
  badge on `scalar_id 7, 8` whenever the active slot changes.
- **Launch Control and Rotational Idle ignition priority:** Both `Launch
  Control` (`0x000D3EA0`) and `Rotational Idle` (`0x000D8240`) intercept
  ignition command downstream of `ignition_lookup`. While either mode is
  actively actuating, its ignition override takes priority over live ignition
  table edits until the mode disengages.

### 5. Direct Scalar RAM Shadows (Zero Runtime Overhead)

Direct scalars in `0x00008200..0x000097FF` are read through 4-byte literal
pools. Exact SH-2E disassembly confirms every listed reader performs direct
`@rN` or exact-span `GBR` loads with no out-of-span offsets (`0x5B7EC` reads
strictly `@(0, gbr)..@(6, gbr)`). Redirecting those reader literal pools to the
64-byte static **Scalar Shadow Block** (`0xFFFF62C0..0xFFFF62FF`), populated
from Flash by `lt_startup_wrapper` at boot, incurs zero runtime overhead and
preserves byte-exact stock behavior until edited.

Canonical `7MFK` MVP direct scalar set:

| Scalar ID | Meaning | Stock ROM | Required width & `sub_off` | Shadow address | Guard / mirror / revert rule | `7MFK` reader functions / pools |
| ---: | --- | ---: | --- | ---: | --- | --- |
| `0` | `maf_fuel_k_value` (K-Value) | `0x00009284` | `u16`, `sub_off == 0` | `0xFFFF62C0` (`+0x00`) | Reject `0` | 3 (`0x3B75C`, `0x82604`, `0x5E278`) |
| `1` | `maf_scaling_factor` (MAF Factor) | `0x00008A27` | `u8`, `sub_off == 0` | `0xFFFF62C2` (`+0x02`) | Reject `0` | 2 (`0x3B75C`, `0x82604`) |
| `2` | `base_fuel_schedule_reference` | `0x00009534` | `u16`, `sub_off == 0` | `0xFFFF62C4` (`+0x04`) | Reject `0` (divisor) | 6 (`0x3B75C`, `0x82604`, `0x65928`, `0x65C26`, `0x72E52`, `0x72F74`) |
| `3` | Injector Latency @ 14V (`A`) | `0x00008C9E` | `u8`, `sub_off == 0` | `0xFFFF62C6` (`+0x06`) | Full `u8` | 1 (`0x56FC0`, pool `0x57014`) |
| `4` | Injector Latency Voltage Slope (`Q`) | `0x000084F6` | `u8`, `sub_off == 0` | `0xFFFF62C7` (`+0x07`) | Full `u8` | 1 (`0x56FC0`, pool `0x57010`) |
| `5` | Injector Min Pulse Precursor | `0x000094E8` | `u16`, `sub_off == 0` | `0xFFFF62C8` (`+0x08`) | Full `u16` | 4 (`0x4E974`, `0x54D3E`, `0x56714`, `0x69374`) |
| `6` | Injector Min Pulse Affine Floor | `0x000091DA` | `u16`, `sub_off in {0,2,4,6}` | `0xFFFF62CA` (`+0x0A..+0x11`) | 4 x `u16` only | 1 (`0x5B7EC`, pool `0x5B884` `GBR`) |
| `7` | Fuel-Cut Limiter (`rev_limit_fuel_cut`) | Map Switching | `u16`, `sub_off in {0,2,4,6}` | `0xFFFF5D10..0xFFFF5D17` | Requires `MSCF`; excludes `fuel_cut_stock_tail` (`+0x08..+0x0B`); single-scalar revert copies 8 B from `fuel_cut_pointer_table[active_slot]` | Existing `Map Switching` RAM shadow |
| `8` | Throttle Limiter (`rev_limit_throttle_cut`) | Map Switching | `u16`, `sub_off == 8` | `0xFFFF5D28` (+ `0xFFFF1796`) | Requires `MSCF`; excludes surrounding stock cluster bytes; always mirrors `u16` to `0xFFFF1796`; single-scalar revert copies `u16` from `throttle_pointer_table[active_slot]` to both addresses | Existing `Map Switching` RAM shadow + `0xFFFF1796` |

Offsets `+0x12..+0x3F` (46 bytes) remain reserved in the Scalar Shadow Block
for future direct scalars without relocating the RAM map.

## Transport Protocol Layered on CAN Telemetry v3

`JK08A` and `JU66B` have no free HCAN1 mailboxes beyond the two already owned
by `CAN Telemetry v3` (TX mailbox 26 / RX mailbox 31 on `JK08A`; TX 31 / RX 15
on `JU66B`; TX 26 / RX 22 on `1ME3B`). Live Tuning multiplexes onto the
existing `CAN Telemetry v3` mailbox pair and 16-ID block (`base..base+0x0F`,
default `0x6F0..0x6FF`) **without modifying any `CAN Telemetry v3` instruction
or literal bytes** and without violating SH7058S/SH7059 Manual 17.7.6 (`STDID`
reconfiguration only while `TXPR == 0`).

### Clean Arbitration Without `TXPR[26]` Races

Live Tuning hooks two stock 4-byte vectors above `CAN Telemetry v3`:

1. **Main-loop hook (`0x00028090` -> `lt_main_wrapper`, `10.24 ms` scheduler
   boundary):**
   - Enters with `SR.I == 0` and calls stock `0x00020DFE`, which returns with
     interrupts masked (`SR.I == 15`); `lt_main_wrapper` executes all
     mailbox-31 dispatch and mailbox-26 arbitration under `SR.I == 15` and
     preserves `SR.I == 15` on exit.
   - **Mailbox 31 pre-dispatch (`base + 0x0F`, default `0x6FF`):** If
     `telemetry_config_valid() == 1`, `RXPR1[31] == 1`, `RFPR1[31] == 0` (data
     frame, not remote frame), `(CTRL0 & 0x000C) == 0` (`RTR == 0 && IDE == 0`,
     standard 11-bit data frame), and `(DLC & 0x0F) == 8`, reads the 8-byte
     payload via four 16-bit `mov.w` transfers (`@(8..14, mb31)` packed into
     `r4`/`r5`, per SH7058S HCAN-II Section 17.2.1 forbidding 32-bit `mov.l`
     accesses on 16-bit mailbox registers) and inspects `opcode = (r4 >> 24)`:
     - If `0x20 <= opcode <= 0x2F`: clears `RXPR1`/`RFPR1`/`UMSR1` for
       mailbox 31, verifies CRC-16/CCITT-FALSE via `telemetry_crc16`
       (`0x000D44C0`), dispatches `lt_control_dispatch`, and queues the 8-byte
       response (`resp_pending = 1`, latching `resp_overrun` if a prior
       response was still queued) **without touching `0xFFFF5EB0` Dynamic Watch
       state, `cmd_status`, or Mailbox 26**. Because `RXPR1[31]` is now
       cleared, `telemetry_control_poll` is a no-op on this tick.
     - Otherwise (including `opcode < 0x20`, `opcode > 0x2F`, `IDE == 1`,
       `DLC != 8`, or `RFPR1[31] == 1`): leaves `RXPR1[31]`/`RFPR1[31]` intact
       and calls `telemetry_control_poll` (`0x000D4E80`) unchanged.
   - **Mailbox 26 busy guard and self-healing:** If `lt_tx_active == 1`:
     - **State 1 (stale/reset after bus-off recovery):** If
       `(TXPR1 & mb26_mask) == 0 && (TXACK1 & mb26_mask) == 0 && (ABACK1 & mb26_mask) == 0`,
       clears `lt_tx_active = 0` and `lt_tx_age = 0` and continues normally.
     - **State 2 (transmission still pending):** If `(TXPR1 & mb26_mask) != 0`
       (a previous `0x6FE` is still awaiting bus ACK), increments `lt_tx_age`
       saturating at `3`; once `lt_tx_age >= 3` (~30 ms), writes
       `TXCR1 = mb26_mask` to request an asynchronous abort. Skips both
       `telemetry_capture` and post-capture `0x6FE` submit on this tick
       (including the tick on which `TXCR1` is asserted, because HCAN1 abort
       completes asynchronously after interrupts unmask) so Mailbox 26 cannot
       be overwritten while `TXPR == 1`.
     - **State 3 (completion pending ISR retirement):** If
       `(TXPR1 & mb26_mask) == 0 && ((TXACK1 & mb26_mask) != 0 || (ABACK1 & mb26_mask) != 0)`,
       a `0x6FE` TX/abort finished while `SR.I == 15` and awaits `lt_sle1_isr`.
       Skips both `telemetry_capture` and post-capture `0x6FE` submit on this
       tick until `lt_sle1_isr` retires the completion and clears `lt_tx_active`.
   - Calls `telemetry_capture` (`0x000D4340`).
   - **Post-capture immediate transmit:** After `telemetry_capture` returns,
     if `resp_pending == 1 && telemetry.tx_active == 0 && (TXPR1 & mb26_mask) == 0`,
     loads `base + 0x0E` (`0x6FE`) into Mailbox 26 (writing the 8-byte payload
     via four 16-bit `mov.w` transfers per SH7058S HCAN-II Section 17.2.1),
     sets `lt_tx_active = 1`, clears `lt_tx_age = 0` and `resp_pending = 0`, and
     sets `TXPR1[26] = 1`.

2. **HCAN1 `SLE1` ISR hook (`0x000203A0` -> `lt_sle1_isr`):**
   - Saves `r0..r7, pr`.
   - Whenever `lt_tx_active == 1`, skips `telemetry_handle_completion`
     (preventing both false telemetry `abort_count` increments and any Mailbox 26
     completion TOCTOU race while a `0x6FE` frame is in flight):
     - If `TXACK1[26] == 1` or `ABACK1[26] == 1`: clears `TXACK1[26]`/`ABACK1[26]`
       and `IRR1` (`0x0100`), clears `lt_tx_active = 0` and `lt_tx_age = 0`,
       then calls `lt_mb26_submit`.
     - If `(TXACK1[26] | ABACK1[26]) == 0` (ISR triggered by another mailbox
       while `0x6FE` is still pending): branches directly to register restore
       and tail-chains to the stock `SLE1` ISR without calling
       `telemetry_handle_completion` or `lt_mb26_submit`.
   - When `lt_tx_active == 0`, calls `telemetry_handle_completion` (`0x000D4880`),
     then calls `lt_mb26_submit`.
   - In `lt_mb26_submit`, if `resp_pending == 1 && lt_tx_active == 0 && telemetry.tx_active == 0 && (TXPR1 & mb26_mask) == 0`,
     loads the queued `0x6FE` frame into Mailbox 26 via four 16-bit `mov.w`
     writes, sets `lt_tx_active = 1`, clears `lt_tx_age = 0` and
     `resp_pending = 0`, and sets `TXPR1[26] = 1`.
   - Restores `r1..r7, pr` and **tail-chains directly to the stock `SLE1` ISR**
     (`0x000C7914` on `JK08A`, restoring `r0` in the `jmp @r0` delay slot,
     identical to the `CAN_COMPLETION_TAIL_CHAIN` branch of
     `patches/can_telemetry/can-telemetry-completion.s`), avoiding any
     duplicate Mailbox 28 logic.

- **Build-time CAN ID check:** Live Tuning composition MUST validate
  `base + 0x0E` (`0x6FE`) against all active stock HCAN1 mailbox records in
  addition to the `CAN Telemetry v3` checks on `base..base+9` and `base+0x0F`.
- **Throughput and lockstep flow control:** Every command on `0x6FF` returns
  exactly one `0x6FE` response. The host operates in strict request-response
  lockstep (waiting for `0x6FE` before sending the next `0x6FF` frame) so
  polled Mailbox 31 never overruns. Initial table population uses in-ECU
  Flash-to-RAM copy (`LT_MAP_COMMIT` with `copy_flash = 1`, ~3..8 us copy,
  ~10..20 ms round-trip). Single-cell edits (`LT_WRITE_SMALL`) complete in
  ~10..20 ms; 4x4 region edits (`LT_STREAM_*`, 4 data frames) complete in
  ~60..120 ms; full 256-byte table upload (66 frames in lockstep) completes in
  ~1.3..1.4 s.

### Command Set (`0x6FF` -> `0x6FE`)

Input frame (`0x6FF`): `[opcode:1] [arg0..arg4:5] [crc16:2]`.
Response frame (`0x6FE`): `[opcode | 0x80] [status:1] [d0..d3:4] [crc16:2]`.

Status codes: `0 = OK`, `1 = ERR_CRC`, `2 = ERR_OPCODE`, `3 = ERR_LOCKED`,
`4 = ERR_ARG`, `5 = ERR_BOUNDS`, `6 = ERR_SLOT_STATE`, `7 = ERR_SEQ`,
`8 = ERR_STREAM_CRC`, `9 = ERR_UNAVAILABLE`.

`seq` semantics: in idempotent absolute-write commands (`LT_WRITE_SMALL`,
`LT_SCALAR_SET`), `seq` is a correlation tag echoed in `d0` of the `0x6FE`
reply (retries after a dropped reply do not trigger `ERR_SEQ`). In `LT_READ`,
`arg4` (`seq`) is a client nonce covered by request CRC-16 (ignored by the
ECU) while `d0..d3` carry the 1..4 read bytes. In `LT_STREAM_DATA`, `seq` is a
strict monotonic counter (`0, 1, 2, ... mod 256`) enforced with `ERR_SEQ`.

Allowed `7MFK` ROM calibration windows validated by `LT_MAP_COMMIT` (stored in
the ROM build configuration table so code blocks between Map 2..5 copies are
excluded): `[0x00008200, 0x00020000)`, `[0x000D2400, 0x000D2480)`,
`[0x000D2500, 0x000D3500)`, `[0x000D3F80, 0x000D4000)`, and
`[0x000D4080, 0x000D40C0)`.

| Opcode | Name | Payload (`arg0..arg4`) | ECU behavior and `d0..d3` reply |
| ---: | --- | --- | --- |
| `0x20` | `LT_HELLO` | `page[1], 00 00 00 00` | Read-only info (allowed while locked): `page 0` -> `[proto_ver:1][pool_size:2][flags:3\|active_count:5]` (`flags`: `bit7 = locked`, `bit6 = stream_active`, `bit5 = resp_overrun_latched`); `page 1` -> `[build_fingerprint_32:4]`; `page 2` -> `[max_slots:1][scalar_count:1][cap_flags:2]` (`bit0 = mscf_present`, `bit1 = dual_maf`, `bit2 = axis_mono_check`) |
| `0x21` | `LT_UNLOCK` | `key[4], mode[1]` | Always clears `prep_valid = 0` and `stream_active = 0` (on unlock, `LOCK_KEEP_RAM`, and failed unlock). Validates 32-bit ROM-bound session key from config record. `mode = 0`: unlock mutating opcodes; `mode = 1`: lock session while keeping active RAM overlays intact (`LOCK_KEEP_RAM`). Invalid key/mode fails closed |
| `0x22` | `LT_REVERT_ALL` | `00 00 00 00 00` | Under `SR.I = 15`: sets `scan_limit = 0`, `active_count = 0`, zeroes `redirect_table` and `metadata` (including `gen`), clears `prep`/`stream` state, restores all direct scalar shadows (`0..6`) from Flash, invokes `limiter_commit(active_slot)` if `MSCF` is present, and relocks session |
| `0x23` | `LT_MAP_PREP` | `slot[1], rom_addr[3], flags[1]` | Requires unlock. Clears `prep_valid = 0` and `stream_active = 0` on entry. Validates `slot (0..15)` is inactive (`ERR_SLOT_STATE`), `rom_addr` is non-zero and not duplicated in any active slot, `(flags & 0xF8) == 0`, and `!(bit1 && bit2)` (`bit0 = copy_flash`, `bit1 = axis_u8_mono`, `bit2 = axis_u16_mono`). Stages `prep_valid = 1` |
| `0x24` | `LT_MAP_COMMIT` | `slot[1], pool_off[2], len[2]` | Requires unlock and `prep_valid && prep_slot == slot` (clears `prep_valid` and `stream_active` on exit). Validates `1 <= len <= 1024`, `(pool_off & 3) == 0`, `pool_off + len <= pool_size`, axis minimum length (`>= 2` for `u8`, `>= 4 && even` for `u16`), `[rom_addr, rom_addr + len)` lies entirely within one allowed ROM calibration window, and `[pool_off, pool_off + len)` does not overlap any active slot. If `copy_flash = 1`, copies `len` bytes from Flash into `pool[pool_off]`; if `copy_flash = 0` and an axis flag is set, validates non-decreasing order (`a[i] <= a[i+1]`) over `pool[pool_off..pool_off+len]`. Publishes `{rom_addr, ram_addr}`, metadata (incrementing `gen = (gen + 1) & 0xFF`), `active_count`, and `scan_limit` under `SR.I = 15` |
| `0x25` | `LT_UNMAP` | `slot[1], 00 00 00 00` | Requires unlock. Clears `stream_active = 0`. Under `SR.I = 15`: clears `redirect_table[slot]` (`rom_addr = 0`, `ram_addr = 0`) and `metadata[slot].length`/`flags` while preserving `metadata[slot].gen`, decrements `active_count`, and recomputes `scan_limit = max_active_slot + 1` (`0` when empty) |
| `0x26` | `LT_WRITE_SMALL` | `hdr[2] (off:15\|w2:1), seq[1], val[2]` | Requires unlock. Clears `stream_active = 0`. When `w2 = 0` (1-byte write), requires `val[1] == 0` (`ERR_ARG`). Atomically writes 1 byte (`w2 = 0`, `val[0]`) or 2 bytes (`w2 = 1`, big-endian `u16`, requires `(off & 1) == 0`) into `pool[off]` under `SR.I = 15` (`off + len <= pool_size`). Scans active slots and rejects any write intersecting a slot flagged `axis_u8_mono` / `axis_u16_mono` (`ERR_ARG`). Echoes `seq` in `d0` |
| `0x27` | `LT_STREAM_SET` | `pool_off[2], len[2], mode[1]` | Requires unlock. Clears `stream_active = 0` on entry. `mode = 0` (**staging atomic patch**): requires `1 <= len <= 64` and `pool_off + len <= pool_size`, writes into `0xFFFF63C0`. `mode = 1` (**inactive pool bulk / ping-pong**): requires `1 <= len <= 1024`, `(pool_off & 3) == 0`, `pool_off + len <= pool_size`, and non-overlap with all active slots, writes directly into `pool[pool_off]`. Resets `stream_seq = 0`, `stream_pos = 0`, and running CRC-16 (`0xFFFF`) |
| `0x28` | `LT_STREAM_DATA` | `seq[1], data[4]` | Requires unlock and active stream. Verifies `seq == stream_seq` (`ERR_SEQ`), writes `n = min(4, remaining)` bytes at cursor, updates running CRC-16 over exact `n` bytes (requiring unused tail bytes `data[n..3] == 0x00`), advances cursor and `stream_seq = (stream_seq + 1) & 0xFF`. Echoes `seq` in `d0` |
| `0x29` | `LT_STREAM_COMMIT` | `crc16[2], slot[1], commit_mode[1], 00` | Requires unlock, active stream at `remaining == 0`, and `running_crc16 == crc16` (clears `stream_active` on exit). `commit_mode = 0` (from `mode = 0` staging): if `slot == 0xFF`, requires `[pool_off, pool_off + len)` overlaps no active slot; otherwise requires `slot (0..15)` is active and `[pool_off, pool_off + len)` lies inside `slot`. If `slot` has an axis flag, requires full-axis replacement (`pool_off == slot_off && len == slot_len`) and validates non-decreasing order (`a[i] <= a[i+1]`). Copies staging into `pool[pool_off]` under `SR.I = 15`. `commit_mode = 1` (ping-pong from `mode = 1` pool span): verifies `slot` is active, `stream_len == metadata[slot].length`, and non-decreasing order if axis-flagged, then atomically swaps `redirect_table[slot].ram_addr = pool_base + pool_off` and increments `metadata[slot].gen = (gen + 1) & 0xFF` under `SR.I = 15`. `commit_mode = 2` (**verify-only** from `mode = 1` inactive span): requires `slot == 0xFF` (`ERR_ARG`), confirms CRC-16, and clears `stream_active` without modifying `redirect_table` (used before `LT_MAP_COMMIT` with `copy_flash = 0`) |
| `0x2A` | `LT_SCALAR_SET` | `scalar_id[1], sub_off[1], val[2], width_seq[1]` | Requires unlock. `width_seq`: `bit7 = width_is_2` (`0` -> 1 byte in `val[0]` and requires `val[1] == 0`, else `ERR_ARG`; `1` -> big-endian `u16` in `val[0..1]`), `bits 6..0 = seq` (echoed in `d0`). Enforces exact per-scalar width and `sub_off` rules from the Direct Scalar table (non-zero for `0, 1, 2`; `MSCF` required for `7, 8`). Writes atomically under `SR.I = 15`; for `scalar_id = 8` (`sub_off == 8`, `u16`), mirrors `val` to `0xFFFF1796` in the same critical section |
| `0x2B` | `LT_SCALAR_REVERT` | `scalar_id[1], 00 00 00 00` | Requires unlock. Under `SR.I = 15`: restores one direct scalar (`0..6`) from Flash; for `7` clamps `active_slot >= 5` to `0` fail-closed and copies only 8 B from `fuel_cut_pointer_table[slot]` into `0xFFFF5D10..0xFFFF5D17`; for `8` clamps `active_slot >= 5` to `0` fail-closed and copies only `u16` from `throttle_pointer_table[slot]` into `0xFFFF5D28` and `0xFFFF1796` (preserving the other limiter and cruise debounce); for `0xFF` restores `0..6` and invokes `limiter_commit(active_slot)` when `MSCF` is present |
| `0x2C` | `LT_READ` | `region[1], off[2], len[1], seq[1]` | Read-only (allowed while locked). Reads `len (1..4)` bytes into `d0..d3` (unused trailing bytes zeroed; `arg4` (`seq`) is a client nonce covered by request CRC-16 and ignored by the ECU) from `region 0` (pool `0..pool_size-1`), `region 1` (Scalar Shadow Block `0..63`), `region 2` (Map Switching limiter shadow span `0xFFFF5D10..0xFFFF5D3B`, `off = 0..43`, when `MSCF` is present), or `region 3` (`redirect_table` + `metadata`, `0..191`, enabling clean host reconnect discovery) and replies on `0x6FE` |

## Safety and Fail-Closed Invariants

1. **Strict memory sandbox:** The protocol never accepts arbitrary 32-bit RAM
   write addresses. Every write is bounds-checked against `0..pool_size-1`
   inside the Dynamic Live RAM Pool, the 64-byte Staging Buffer, or the
   explicit scalar/limiter shadow table.
2. **Alignment and monotonicity enforcement:** `LT_MAP_COMMIT` and
   `LT_STREAM_SET(mode=1)` enforce 4-byte alignment on `pool_off`, preventing
   SH-2E `mov.w` Address Error exceptions on `u16` tables and axes. Axis slots
   reject single-byte `LT_WRITE_SMALL` edits, require full-axis atomic
   replacement on `LT_STREAM_COMMIT`, and enforce non-decreasing order
   (`a[i] <= a[i+1]`) on both `LT_STREAM_COMMIT` and `LT_MAP_COMMIT(copy_flash=0)`,
   preventing zero or negative denominators in stock top-down axis-search
   division (`0x00026C78`/`0x00026D10`).
3. **Session lock and per-frame CRC-16:** Every frame on `0x6FF` must pass
   CRC-16/CCITT-FALSE; every mutating command additionally requires a valid
   `LT_UNLOCK` state, and `LT_UNLOCK(mode=1)` allows locking active RAM edits
   during road pulls without reverting them.
4. **Atomic publication:** All updates to `scan_limit`, `active_count`,
   `redirect_table`, `LT_WRITE_SMALL`, `LT_STREAM_COMMIT`, and `LT_SCALAR_SET`
   execute inside interrupt-masked context (`SR.I = 15`). Maximum single-slot
   copy length is capped at `1024 B` (using 32-bit `mov.l` copy when aligned,
   <= ~16 us).
5. **Cold-boot and warm-reinit clean slate:** `lt_startup_wrapper` zeroes
   `0xFFFF6280..0xFFFF6FBF` and copies every direct scalar shadow from Flash on
   every startup without pushing `PR`, guaranteeing unmodified Flash behavior
   after ignition cycle or warm reinit.
6. **Instant revert and reconnect:** `LT_REVERT_ALL` returns all maps, direct
   scalars, and Map Switching limiters to Flash atomically in one frame;
   `Map Switching` slot change provides an independent steering-wheel fallback
   to an unmodified Flash slot; `LT_READ(region=3)` allows a reconnecting host
   to recover active slot state without dropping edits.
7. **Host integration contract:** The companion host provider
   (`VqLiveTuningProvider` in `tools/nulz_vq_plugin/live_tuning.py`) validates
   the 32-bit ROM fingerprint (`LT_HELLO page=1`) before unlock, blocks live
   edits on `flash_only` tables, maps both MAF banks together on dual-MAF HR
   ROMs, tracks `active_map_slot` for limiter shadow sync, binds `RomSession`
   `ByteChange` transactions to `0x6FF`/`0x6FE` in lockstep, verifies readback,
   and exports checksum-closed `.bin` images for permanent flashing.

## Standalone 2-Layer Layout (`1ME3B` / `SH7059` VQ37VHR)

`1ME3B` composes Live Tuning directly on top of `Map Switching` (`MSCF v2`) as a
2-layer stack (`MSCF -> LT`) with standalone HCAN1 transport and the identical
`vq_ramtune_v1` (`0x20..0x2C`) wire protocol (`patches/live_tuning/live-tuning-1me3b-layout.toml`).

- **ROM allocation (`0x00140000..0x00142800`, 10,240 B):**
  - `0x00140000..0x00140500` (`hooks`): 39 fused interpolation hook stubs +
    shared `exp2d`/`exp1d`/`r4` redirect dispatchers.
  - `0x00140500..0x00140A00` (`wrappers`): startup/boot RAM init, standalone
    HCAN1 init (`MB22`/`MB26`), main-loop transport, `SLE1` ISR, `MB26` TX
    submit, and CRC-16/CCITT-FALSE.
  - `0x00140A00..0x00142300` (`protocol`): `lt_control_dispatch` (`0x20..0x2C`,
    16 KiB pool, 7 direct scalars + 3 VQ37 MSCF limiters).
  - `0x00142300..0x0014237F` (`128 B`): `LTCF v1` configuration record
    (`build_fingerprint = 0x314D4533`, `pool_size = 16384`, 6 windows).
  - `0x00142380..0x001423FF` (`128 B`): direct-scalar descriptor table
    (`scalar_id 0..6`).
  - `0x00142400..0x00142800` (`1,024 B`): exclusive erased `reserved_rom`
    reserve.
- **RAM allocation (`0xFFFF1000..0xFFFF51C0`, 16,832 B inside proven-free
  `0xFFFF1000..0xFFFF7000`):**
  - `0xFFFF1000..0xFFFF103F` (`64 B`): Control state.
  - `0xFFFF1040..0xFFFF107F` (`64 B`): Scalar Shadow Block (`scalar_id 0..6`).
  - `0xFFFF1080..0xFFFF10FF` (`128 B`): Redirect Table (16 entries x 8 B).
  - `0xFFFF1100..0xFFFF113F` (`64 B`): Redirect Metadata (16 entries x 4 B).
  - `0xFFFF1140..0xFFFF117F` (`64 B`): Staging Buffer.
  - `0xFFFF1180..0xFFFF517F` (`16,384 B` / `16 KiB`): Dynamic Live RAM Pool.
  - `0xFFFF5180..0xFFFF51BF` (`64 B`): Exclusive erased `future_ram` reserve.
- **Standalone HCAN1 transport (`base = 0x6F0`):**
  - Uses inactive stock HCAN1 mailboxes `MB22` (`0x00009820`, RX `0x6FF`) and
    `MB26` (`0x00009830`, TX `0x6FE`), validated at composition and endpoint
    classification time against all stock mailbox records and hardcoded
    diagnostic IDs (`0x7DF`, `0x7E8`, `0x7E0`, `0x7D0`).
  - Hooks both stock HCAN1 initializers (`0x00034A7C`, `0x001207B8` ->
    `lt_hcan1_init_wrapper`), the main-loop task (`0x0002E4D4` ->
    `lt_main_wrapper`), and the `SLE1` ISR vector (`0x000203A0` ->
    `lt_sle1_isr`, tail-chaining to stock `0x00127910`).
- **Cold-boot and warm-reinit hooks:**
  - Hooks `early_cold_ram_init` (`0x0002E048` -> `0x00140510`),
    `early_warm_ram_init` (`0x0002E184` -> `0x00140520`), `warm_startup_chain`
    (`0x0002E098` -> `0x00140500`), and `startup_chain` (`0x0002E18C` ->
    `0x00140500`, tail-jumping to `MSCF` `0x0013F5C0` without pushing `PR`),
    guaranteeing zeroed redirect state and Flash-seeded scalar shadows before
    any early interpolation or scalar reader executes.
- **Fused interpolation hooks (all 39 routines, 619 stock caller pools + 6
  `MSCF` adapter literals):**
  - Covers all 17 explicit 2D routines (`exp2d`), all 9 explicit 1D routines
    (`exp1d`), and all 13 `r4` routines (3 implicit 2D + 10 implicit 1D,
    including Dual MAF Bank 1 `0x00015996` / Bank 2 `0x00015916` via
    `0x0002ABEC`), plus the 6 `MSCF` lookup adapter literals
    (`ms_ignition_adapter_29ba8`, `ms_fuel_comp_adapter_298b4`,
    `ms_idle_ign_pool2_adapter_2a9f4`, `ms_full_dfco_adapter_2aa48`,
    `ms_idle_ign_adapter_2a9f4`, `ms_ign_state_adapter_293d8`).
- **Direct scalars (`0..6`) and VQ37 `MSCF` limiters (`7..9`):**
  - 7 Flash-backed direct scalars (`0x9170`, `0x8965`, `0x94D4`, `0x8B79`,
    `0x8493`, `0x9492`, `0x9096`) shadowed at `0xFFFF1040..0xFFFF1051` via 22
    reader literal pools.
  - 3 VQ37 `MSCF` limiter shadows in `0xFFFF0C10..0xFFFF0C3B` (`44 B`, Region
    2): `scalar_id 7` (`rev_limit_fuel_cut_caps`, `+0x00`, `sub_off in {0, 2}`,
    `4 B`), `scalar_id 8` (`rev_limit_throttle_cut`, `+0x28`, `sub_off == 0`,
    `2 B`), and `scalar_id 9` (`rev_limit_fuel_cut_curves`, `+0x04`,
    `sub_off in {0, 2, ..., 30}`, `32 B`).
- **Allowed ROM calibration windows (6):**
  `[0x00008200, 0x00020000)`, `[0x0013B400, 0x0013B480)`,
  `[0x0013B500, 0x0013C520)`, `[0x0013CF80, 0x0013D000)`,
  `[0x0013D080, 0x0013D0C0)`, and `[0x0013E180, 0x0013E580)`.

## Cross-ROM Portability Notes

Every non-`7MFK` port requires two mandatory pre-port gates before assembly:
1. Exact SH-2E audit of the target ROM's background RAM march test (`SR.I = 15`
   and DMAC-idle verification) and proven-free RAM boundaries (confirming no
   DMA, stack, or diagnostic consumer overlaps the pool span).
2. Build-time CAN ID collision validation including `base + 0x0E` (`0x6FE`).

The wire protocol (`off:15` in `LT_WRITE_SMALL`, `u16 pool_size` in
`LT_HELLO page=0`, `16-bit pool_off` in `LT_MAP_COMMIT`/`LT_STREAM_SET`) is
identical across all SH7058 (`1.5..3.0 KiB`) and SH7059 (`16..20 KiB`) pools:

| Layout family | MCU (RAM) | Interpolation library | Target Live RAM Pool | Porting strategy |
| --- | --- | --- | ---: | --- |
| `7MFK` (`JK08A` series) | SH7058 (48 KiB) | Modular | `3,008 B` (+ `64 B` future) | Canonical MVP |
| `8MFK` (`JK00C`/`JK00D`) | SH7058 (48 KiB) | Modular | `~2.4 KiB` | Same internal finisher/axis/MAF/scalar literal hooks |
| `JK78C` (VQ37VHR) | SH7058 (48 KiB) | Modular | `~1.5..1.8 KiB` | Same hooks; compact dynamic pool (5..6 `16x16` maps at a time) |
| `1ND` (`1ND0A`/`1ND3B`/`JU66B`) | SH7059 (80 KiB) | Modular | `16..20 KiB` | Same hooks; upper free RAM `0xFFFF1000..0xFFFF6FFF` supports full map set + VVEL + ping-pong |
| `1ME3B` (VQ37VHR) | SH7059 (80 KiB) | **Fused** (inlined finishers) | `16,384 B` (+ `64 B` future) | **Implemented** standalone 2-layer (`MSCF -> LT`), all 39 fused routines hooked, `MB22`/`MB26` standalone HCAN1 |
| `1EK7A` (VQ37VHR) | SH7059 (80 KiB) | **Fused** (inlined finishers) | `16..18 KiB` | Caller literal-pool redirection for fused interpolation routines (same pattern as `1ME3B`), identical `0x6FF`/`0x6FE` wire protocol |

## Verification Gate Plan

1. **GNU SH-2E execution gate (`tools/sh_elf_run/`):**
   - Stock parity when `scan_limit == 0` across all hooked 2D, explicit 1D,
     MAF, and direct-scalar paths, plus `r6`/`r7` preservation across
     dual-axis 2D wrappers (`0x26270`, `0x261F0`, `0x26084`) and `r0..r5`
     preservation across all 5 2D finishers.
   - Positive redirection for all 5 2D finishers, all 9 explicit 1D wrappers
     (`@(0, r15)` + `r0`), explicit axes (`r0`), dual MAF (`0x00026410` both
     banks including upper clamp), DFCO/Idle Ignition, and all 7 direct scalars
     + Map Switching limiter shadows (including `0xFFFF1796` mirror, isolated
     single-limiter revert for `7` vs `8`, and full `limiter_commit` revert).
   - Composition with `Map Switching` (per-slot isolation, `lt_startup_wrapper`
     tail-jump stack depth preservation) and `CAN Telemetry v3` (`0x6FF`
     `0x20..0x2F` standard-ID pre-dispatch without corrupting Dynamic Watch
     `cmd_status`/staging, `IDE == 1`/`opcode > 0x2F` passthrough, `TXPR1[26]`
     race prevention + `TXCR1` timeout abort, `0x6FE` emission both while
     telemetry streams and while stopped, `lt_tx_active` self-healing after
     bus-off recovery, and tail-chain to stock `0x000C7914`).
   - Negative / fail-closed tests: invalid CRC-16, locked-session write
     rejection, `LOCK_KEEP_RAM`, unaligned `pool_off` / `u16` offset,
     out-of-bounds `[rom_addr, rom_addr + len)` against the 5 allowed ROM
     windows and `pool_off + len`, duplicate `rom_addr`, busy slot overwrite,
     `LT_UNMAP` hole + `scan_limit` recomputation, overlapping active slots,
     partial-axis staging rejection, decreasing axis rejection (both
     `LT_STREAM_COMMIT` and `LT_MAP_COMMIT(copy_flash=0)`), non-decreasing
     axis acceptance, cross-slot `commit_mode=0` rejection, `commit_mode=2`
     verify-only flow (requiring `slot == 0xFF`), stream cancellation on
     `LT_MAP_*`/`LT_UNMAP`/`LT_WRITE_SMALL`/`LT_UNLOCK`, fail-closed non-zero
     `val[1]` rejection for 1-byte `LT_WRITE_SMALL`/`LT_SCALAR_SET`, `gen`
     preservation across `LT_UNMAP` and increment on `commit_mode=1`,
     zero-divisor scalar rejection (`scalar_id 0, 1, 2`), strict per-scalar
     width/`sub_off` enforcement (excluding `fuel_cut_stock_tail` and
     surrounding throttle cluster bytes), broken stream `seq`, non-multiple-of-4
     stream tail CRC, ping-pong length mismatch, bad stream CRC,
     `LT_READ(region=2..3)`, `LT_REVERT_ALL`, and IRQ boundary atomicity.
2. **Bench and vehicle qualification (`23710-JK08A` / `23710-JK00D`):**
   - End-to-end `LT_HELLO (page 0..2)` -> `LT_UNLOCK` -> `LT_MAP_PREP`/`COMMIT`
     (`copy_flash=1`) -> `LT_WRITE_SMALL` -> `LT_STREAM_*` -> `LT_READ`
     round-trip over PCAN-USB while `CAN Telemetry v3` streams.
   - Observable live response on a bounded safe calibration (e.g., idle
     ignition or stationary exhaust CVTC) with zero `P0605` (RAM march test /
     ROM checksum) and clean `LT_REVERT_ALL` + ignition-cycle reset.
