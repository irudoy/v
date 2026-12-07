# Live Tuning (Dynamic RamTune) Runtime Specification

## Status and Scope

This document defines the architecture, memory ownership, hook contract, wire
protocol, safety invariants, and verification plan for real-time RAM-backed
calibration editing (**Dynamic RamTune**) across the Hitachi CAN SH7058 and
SH7059 VQ HR / VHR ECU families.

- **Implementation status:** Specification approved; firmware implementation,
  GNU SH-2E execution gate (`tools/sh-elf-run/`), and host integration are
  planned.
- **Canonical target:** Exact `7MFKAVN86` family (`JK08A`, `JK00A`, `JK03A`,
  `JK03B`), layered cleanly on top of the complete `Map Switching` (`MSCF v2`)
  -> `Launch Control` (`LCCF v1`) -> `CAN Telemetry v3` -> `Rotational Idle`
  (`RICF v2`) composition without modifying existing runtime instruction bytes.
- **Cross-ROM targets:** Relocated SH7058 layouts (`JK00C`, `JK00D`, `JK78C`)
  and SH7059 layouts (`1ND0A`, `1ND3B`, `JU66B`, `1ME3B`, `1EK7A`), ported
  after canonical `JK08A` software and hardware acceptance.

Every stock modification uses 4-byte pointer hooks in literal pools or dispatch
tables; no inline instruction patches are used in the canonical `7MFK` design.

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
from the stock RAM self-test.

## Memory Layout (`7MFK` / `JK08A`)

### RAM Allocation (`0xFFFF6280..0xFFFF6FFF`, 3,456 Bytes)

The proven-free `7MFK` RAM span is `0xFFFF5D00..0xFFFF7000`
(`patches/jk08a-runtime-reservations.toml`). Existing runtimes and their
declared future reserves occupy `0xFFFF5D00..0xFFFF627F` (1,408 bytes),
leaving `0xFFFF6280..0xFFFF6FFF` (3,456 bytes) unassigned:

| RAM range | Size | Purpose |
| --- | ---: | --- |
| `0xFFFF6280..0xFFFF62BF` | 64 B | Control state: session/unlock flags, `active_count`, `seq`, stream cursor and running CRC-16, pending `0x6FE` response slot, error/stat counters |
| `0xFFFF62C0..0xFFFF62FF` | 64 B | **Scalar Shadow Block:** 18 B active MVP direct scalars + 46 B expansion reserve |
| `0xFFFF6300..0xFFFF637F` | 128 B | **Redirect Table (hot path):** 16 entries x 8 B `{u32 rom_addr, u32 ram_addr}` |
| `0xFFFF6380..0xFFFF63BF` | 64 B | **Redirect Metadata:** 16 entries x 4 B `{u16 length, u8 flags, u8 gen}` |
| `0xFFFF63C0..0xFFFF63FF` | 64 B | **Staging Buffer:** atomic multi-byte write staging for live-slot updates |
| `0xFFFF6400..0xFFFF6FFF` | 3,072 B | **Dynamic Live RAM Pool:** dynamically allocated by host across any mapped 1D/2D tables and axes |

The 3,072-byte pool holds up to twelve `16x16 uint8` maps (256 B each)
simultaneously, or a complete mixed working set (e.g., High-Octane Timing,
High-Detonation Timing, Fuel Compensation Main, Target AFR Main, Intake CVTC,
Exhaust CVTC, Engine Torque `512 B`, MAF Transfer `128 B`, and eight axes =
`2,304 B` with `768 B` remaining). Tables can be unmapped and swapped on the
fly without reflashing.

### ROM Allocation (`0x000DA000..0x000DB400`, 5,120 Bytes)

Audited free ROM above `LCCF v1` (`0x000DA000`) runs through `0x000E1C2A`
(31,786 bytes). Live Tuning claims `0x000DA000..0x000DB400` (5,120 bytes:
executable code, build configuration record, and `future_rom` growth reserve),
leaving ~26.6 KiB of free ROM unassigned.

## Firmware Redirection Architecture (`7MFK`)

### 1. Universal 2D Table Redirection (15 Literal-Pool Hooks)

Every 2D calibration lookup in `7MFK` passes through the modular interpolation
library (`0x00026040..0x000266B0`), where all 14 2D wrappers tail-jump via
4-byte literal pools to one of five core finishers with the table base address
in `r4` and scratch registers `r6`/`r7` free:

| Core finisher | Address | Wrapper literal pools | Covered surfaces |
| --- | ---: | ---: | --- |
| `interp_2d_u8` | `0x00026770` | 7 | Fuel Comp Main, Target AFR Main, Intake/Exhaust CVTC, 4x4/8x8/16x16 `u8` maps |
| `interp_2d_u7_preserve_flag` | `0x000267CC` | 1 | High-Octane, High-Detonation, Cold/Hot Ignition (`ignition_lookup`) |
| `interp_bilinear_u16_core` | `0x00026848` | 3 | Engine Torque, DBW/Throttle, Knock, 8x8/16x16 `u16` maps |
| `interp_bilinear_u16_core_copy2` | `0x00026B28` | 3 | Secondary 8x8/16x16 `u16` wrapper group |
| `interp_2d_u7_or_128` | `0x000268A4` | 1 | High-bit-sentinel 16x16 `u8` surfaces |

Each hooked finisher literal points to a thin per-finisher stub that runs
`lt_redirect_r4` and tail-jumps to the stock finisher:
- When `active_count == 0`, the fast path exits in 4 instructions (~50 ns at
  80 MHz).
- When `active_count > 0`, the 8-byte-stride loop checks `active_count`
  entries in 4 instructions per entry (~0.3..0.5 us for 4..8 active maps).

### 2. Universal Explicit Axis and Explicit 1D Table Redirection

All explicit-axis wrappers in `0x00026040..0x00026740` call one of six
axis-search cores (`0x00026944`, `0x00026984`, `0x000269C4`, `0x00026A0C`,
`0x00026B84`, `0x00026BC4`) through per-wrapper literal pools with the axis
base pointer in `r0`.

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

Because each wrapper owns its own literal-pool entry:
- **2D wrapper axis-search pools** target `lt_axis_hook_<core>`, which
  redirects `r0` only (2D table bases are redirected at the finisher).
- **Explicit 1D wrapper axis-search pools** target `lt_1d_hook_<core>`, which
  redirects both `r0` (axis base) and `@(0, r15)` (pushed 1D table base). Upon
  return, the wrapper pops the redirected RAM pointer into `r6` and reads the
  1D table directly from RAM.

### 3. Implicit 1D Table Redirection (MAF, DFCO, Idle Ignition)

Implicit 1D wrappers read `@(r4 + max)` directly on upper-clamp paths without
entering an internal finisher, so they are hooked at caller literal pools:

- **MAF Transfer Curve (`64x1 uint16`):** `implicit_1d_u16_64_lookup`
  (`0x00026410`) has a single caller in `7MFK`, `dual_bank_maf_coordinator`
  (`0x0003A904`). One 4-byte caller literal hook redirects both Bank 1 and
  Bank 2 MAF lookups across the entire voltage range including upper clamp.
- **DFCO (`0x00026388`) and Idle Ignition (`0x00026370`):** Already intercepted
  by `Map Switching` lookup adapters, which chain through `lt_redirect_r4`.

### 4. Composition with Map Switching

`Map Switching` hooks external caller literal pools and loads the active slot's
ROM base address (`Map 1..5`) into `r4`. Live Tuning hooks downstream inside
the interpolation library and matches on the exact `rom_addr` in `r4`. There
are zero hook collisions, and a live overlay can target a specific slot (for
example, editing `Map 2` live while keeping `Map 1` as an unmodified Flash
safety slot reachable instantly via steering-wheel switches).

### 5. Direct Scalar RAM Shadows (Zero Runtime Overhead)

Direct scalars in `0x00008200..0x000097FF` are read through 4-byte literal
pools. Redirecting those reader literal pools to the 64-byte static **Scalar
Shadow Block** (`0xFFFF62C0..0xFFFF62FF`), populated from Flash by
`lt_startup_wrapper` at cold boot, incurs zero runtime overhead and preserves
byte-exact stock behavior until edited.

Canonical `7MFK` MVP direct scalar set:

| Scalar ID | Meaning | Stock ROM | Width | Shadow offset | `7MFK` reader functions / pools |
| ---: | --- | ---: | --- | ---: | --- |
| `0` | `maf_fuel_k_value` (K-Value) | `0x00009284` | `u16` | `+0x00` | 3 (`0x3B75C`, `0x82604`, `0x5E278`) |
| `1` | `maf_scaling_factor` (MAF Factor) | `0x00008A27` | `u8` | `+0x02` | 2 (`0x3B75C`, `0x82604`) |
| `2` | `base_fuel_schedule_reference` | `0x00009534` | `u16` | `+0x04` | 6 (`0x3B75C`, `0x82604`, `0x65928`, `0x65C26`, `0x72E52`, `0x72F74`) |
| `3` | Injector Latency @ 14V (`A`) | `0x00008C9E` | `u8` | `+0x06` | 1 (`0x56FC0`, pool `0x57014`) |
| `4` | Injector Latency Voltage Slope (`Q`) | `0x000084F6` | `u8` | `+0x07` | 1 (`0x56FC0`, pool `0x57010`) |
| `5` | Injector Min Pulse Precursor | `0x000094E8` | `u16` | `+0x08` | 4 (`0x4E974`, `0x54D3E`, `0x56714`, `0x69374`) |
| `6` | Injector Min Pulse Affine Floor | `0x000091DA` | `4 x u16` | `+0x0A..+0x11` | 1 (`0x5B7EC`, pool `0x5B884` `GBR`) |
| `7` | Fuel-Cut Limiter Cluster | Map Switching | `12 B` | `0xFFFF5D10` | Existing `Map Switching` RAM shadow |
| `8` | Throttle Limiter Cluster | Map Switching | `28 B` | `0xFFFF5D20` | Existing `Map Switching` RAM shadow (+ `0xFFFF1796`) |

Offsets `+0x12..+0x3F` (46 bytes) remain reserved in the Scalar Shadow Block
for future direct scalars without relocating the RAM map.

## Transport Protocol Layered on CAN Telemetry v3

`JK08A` and `JU66B` have no free HCAN1 mailboxes beyond the two already owned
by `CAN Telemetry v3` (TX mailbox 26 / RX mailbox 31 on `JK08A`; TX 31 / RX 15
on `JU66B`; TX 26 / RX 22 on `1ME3B`). Live Tuning therefore multiplexes onto
the existing `CAN Telemetry v3` mailbox pair and 16-ID block (`base..base+0x0F`,
default `0x6F0..0x6FF`):

- **Command RX (`base + 0x0F`, default `0x6FF`):** Polled at the `10.24 ms`
  main-loop scheduler boundary (interrupts already masked) by
  `telemetry_control_poll`. CRC-16/CCITT-FALSE over bytes `0..5` against
  `bytes 6..7` is verified before dispatch. Live Tuning chains
  `telemetry_control_dispatch_entry` to handle opcodes `0x20..0x2F` and
  forwards all other opcodes (`0x11..0x12`) to stock
  `telemetry_control_dispatch`.
- **Response TX (`base + 0x0E`, default `0x6FE`):** Transmitted through
  physical TX mailbox 26 using the existing Multi-ID `STDID` reconfiguration
  contract (SH7058S/SH7059 manual 17.7.6, valid whenever `TXPR == 0`). When
  telemetry streaming is off, mailbox 26 transmits `0x6FE` immediately; when
  telemetry is active (~1.8 ms burst per `10.24 ms` tick, ~8.4 ms idle),
  mailbox 26 emits the queued `0x6FE` frame immediately after the last
  scheduled telemetry frame in `SLE1` completion.
- **Polling cadence and `LT_MAP_FLASH`:** Initial table population uses
  in-ECU Flash-to-RAM copy (`LT_MAP_FLASH`, ~3 us for 256 bytes, ~10 ms
  command latency) rather than uploading baseline tables over CAN. Single-cell
  edits (1..3 bytes) apply in one `10.24 ms` tick; 4x4 region edits apply in
  ~40..50 ms; full 256-byte table replacement streams in ~0.65 s without adding
  any new HCAN1 RX interrupt handler or inline main-loop hook.

### Command Set (`0x6FF` -> `0x6FE`)

Input frame (`0x6FF`): `[opcode:1] [arg0..arg4:5] [crc16:2]`.
Response frame (`0x6FE`): `[opcode | 0x80] [status:1] [d0..d3:4] [crc16:2]`.

| Opcode | Name | Payload (`arg0..arg4`) | ECU behavior |
| ---: | --- | --- | --- |
| `0x20` | `LT_HELLO` | `00 00 00 00 00` | Returns protocol version, pool size (`3072`), active slot count, lock state, and build fingerprint |
| `0x21` | `LT_UNLOCK` | `key[4], mode[1]` | Validates 32-bit ROM-bound session key; all mutating opcodes fail with `ERR_LOCKED` until unlocked |
| `0x22` | `LT_REVERT_ALL` | `00 00 00 00 00` | Under `SR.I = 15`: sets `active_count = 0`, restores all direct scalar shadows from Flash, relocks session |
| `0x23` | `LT_MAP_PREP` | `slot[1], rom_addr[3], flags[1]` | Stages `slot (0..15)`, 24-bit `rom_addr` (validated against calibration/map-slot ROM bounds), and flags (`bit0 = copy_flash`) |
| `0x24` | `LT_MAP_COMMIT` | `slot[1], pool_off[2], len[2]` | Validates `pool_off + len <= 3072` and non-overlap with active slots; if `copy_flash=1`, copies `len` bytes from Flash `rom_addr` into `pool[pool_off]`; publishes `{rom_addr, ram_addr}` under `SR.I = 15` |
| `0x25` | `LT_UNMAP` | `slot[1], 00 00 00 00` | Under `SR.I = 15`, removes `slot` from active redirect table (table reverts immediately to Flash) |
| `0x26` | `LT_WRITE_SMALL` | `hdr[2] (off:12, len_m1:2, seq:2), data[3]` | Atomically writes 1..3 bytes into `pool[off]` under `SR.I = 15` (`off + len <= 3072`) |
| `0x27` | `LT_STREAM_SET` | `pool_off[2], len[2], seq[1]` | Initializes bulk write cursor into inactive pool span or staging buffer and resets running CRC-16 |
| `0x28` | `LT_STREAM_DATA` | `seq[1], data[4]` | Appends up to 4 bytes at cursor with strict `seq` check and running CRC-16 update |
| `0x29` | `LT_STREAM_COMMIT` | `crc16[2], slot[1], mode[1], 00` | Verifies running CRC-16; under `SR.I = 15` either copies staging into active pool slot or atomically swaps `ram_addr` (ping-pong) |
| `0x2A` | `LT_SCALAR_SET` | `scalar_id[1], sub_off[1], val[2], width_seq[1]` | Atomically writes 1 or 2 bytes into whitelisted scalar shadow (`0..8`) under `SR.I = 15` |
| `0x2B` | `LT_SCALAR_REVERT` | `scalar_id[1], 00 00 00 00` | Restores one scalar (`0..6`) or all scalars (`0xFF`) from Flash under `SR.I = 15` |
| `0x2C` | `LT_READ` | `region[1], off[2], len[1], seq[1]` | Reads 1..4 bytes from pool (`0`), scalar shadow (`1`), or limiter shadow (`2`) and replies on `0x6FE` |

## Safety and Fail-Closed Invariants

1. **Strict memory sandbox:** The protocol never accepts arbitrary 32-bit RAM
   write addresses. Every write is bounds-checked against `0..3071` inside the
   Dynamic Live RAM Pool or against the explicit scalar/limiter shadow table.
2. **Session lock and per-frame CRC-16:** Every frame on `0x6FF` must pass
   CRC-16/CCITT-FALSE; every mutating command additionally requires a valid
   `LT_UNLOCK` state.
3. **Atomic publication:** All updates to `active_count`, `redirect_table`
   entries, `LT_WRITE_SMALL`, `LT_STREAM_COMMIT`, and `LT_SCALAR_SET` execute
   under `SR.I = 15`.
4. **Cold-boot clean slate:** `lt_startup_wrapper` zeroes
   `0xFFFF6280..0xFFFF6FFF` and copies every direct scalar shadow from Flash on
   every startup, guaranteeing unmodified Flash behavior after ignition cycle.
5. **Instant revert:** `LT_REVERT_ALL` returns all maps and scalars to Flash
   atomically in one frame, and `Map Switching` slot change provides an
   independent steering-wheel fallback to an unmodified Flash slot.
6. **Host integration contract:** The companion host provider (`LiveTuningProvider`,
   tracked in dashboard issue `#250`) validates ROM fingerprint match before
   unlock, binds `RomSession` `ByteChange` transactions to `0x6FF`/`0x6FE`,
   verifies readback, and exports checksum-closed `.bin` images for permanent
   flashing.

## Cross-ROM Portability Notes

| Layout family | MCU (RAM) | Interpolation library | Target Live RAM Pool | Porting strategy |
| --- | --- | --- | ---: | --- |
| `7MFK` (`JK08A` series) | SH7058 (48 KiB) | Modular | `3.0 KiB` | Canonical MVP |
| `8MFK` (`JK00C`/`JK00D`) | SH7058 (48 KiB) | Modular | `~2.5 KiB` | Same internal finisher/axis/MAF/scalar literal hooks |
| `JK78C` (VQ37VHR) | SH7058 (48 KiB) | Modular | `~1.5..1.8 KiB` | Same hooks; compact dynamic pool (5..6 `16x16` maps at a time) |
| `1ND` (`1ND0A`/`1ND3B`/`JU66B`) | SH7059 (80 KiB) | Modular | `16..20 KiB` | Same hooks; upper free RAM `0xFFFF1000..0xFFFF6FFF` supports full map set + VVEL + ping-pong |
| `1ME3B`, `1EK7A` | SH7059 (80 KiB) | **Fused** (inlined finishers) | `16..18 KiB` | Caller literal-pool redirection for key interpolation wrappers (same pattern as `Map Switching`), identical `0x6FF`/`0x6FE` wire protocol |

## Verification Gate Plan

1. **GNU SH-2E execution gate (`tools/sh-elf-run/`):**
   - Stock parity when `active_count == 0` across all hooked 2D, explicit 1D,
     MAF, and direct-scalar paths.
   - Positive redirection for all 5 2D finishers, all 9 explicit 1D wrappers
     (`@(0, r15)` + `r0`), explicit axes (`r0`), MAF (`0x00026410` including
     upper clamp), and all 7 direct scalars + Map Switching limiter shadows.
   - Composition with `Map Switching` (per-slot isolation) and `CAN Telemetry v3`
     (`0x6FE` response arbitration while telemetry is active and while stopped).
   - Negative / fail-closed tests: invalid CRC-16, locked-session write
     rejection, out-of-bounds `pool_off + len`, overlapping active slots,
     broken stream `seq`, bad stream CRC, `LT_REVERT_ALL`, and IRQ boundary
     atomicity.
2. **Bench and vehicle qualification (`23710-JK08A` / `23710-JK00D`):**
   - End-to-end `LT_HELLO` -> `LT_UNLOCK` -> `LT_MAP_FLASH` -> `LT_WRITE_SMALL`
     -> `LT_READ` round-trip over PCAN-USB while `CAN Telemetry v3` streams.
   - Observable live response on a bounded safe calibration (e.g., idle
     ignition or stationary exhaust CVTC) with zero `P0605` (RAM march test /
     ROM checksum) and clean `LT_REVERT_ALL` + ignition-cycle reset.
