# Rotational Idle Runtime Specification

## Purpose and Scope

Rotational Idle is a stationary-only idle regulation feature for Hitachi
SH7058 and SH7059 VQ HR / VHR ECUs. It serves two operational scenarios on
de-catted vehicles:

1. Distinct rhythmic idle cadence / demonstration mode on a stationary vehicle.
2. Accelerated stationary engine cooldown by combining elevated idle RPM
   (higher water-pump and oil-pump flow) with rotating cylinder fuel cuts
   (pumping cool intake air through skipped cylinders and the exhaust tract).

The canonical implementation targets the exact `7MFKAVN86` family (`JK08A`,
`JK00A`, `JK03A`, `JK03B`) and layers cleanly on top of the complete
`Map Switching -> Rolling Launch -> CAN Telemetry` composition without editing
any existing runtime bytes. Every stock modification is a 4-byte pointer hook
in a vector table, scheduler table, or literal pool.

Cross-ROM projection across `JK00C`, `JK00D`, `JK78C`, `1ND0A`, `1ND3B`,
`1ME3B`, and `1EK7A` follows `patches/runtime_targets.py` and
`patches/rom-address-profiles.toml`.

## Safety Contract and Fail-Closed Gates

Rotational Idle is evaluated once per `10.24 ms` scheduler tick and fails
closed on any violated gate:

- **Valid configuration:** `RICF` v2 magic, schema version (`2`), header and
  tail sentinels (`0xA55A`), reserved-zero fields, and all parameter bounds
  must hold. No internal checksum is embedded so the ROM editor and RomRaider
  can edit parameters directly alongside the whole-ROM checksums.
- **Per-map enable:** Active Map Switching slot (`0..4`) must have its bit
  set in `enabled_maps` (`bits 0..4`). `enabled_maps == 0x00` disables
  Rotational Idle globally (`abort_reason = MODE_OFF`).
- **No coolant-temperature gate and no run timeout:** Rotational Idle has no
  coolant window and runs indefinitely until explicitly toggled off or a
  safety gate opens.
- **Always OFF after ignition restart:** `ri_startup_wrapper` zeroes the
  entire `0xFFFF6200..0xFFFF623F` RAM block on every ECU startup.
- **Mutual exclusion with ASCD and Rolling Launch:**
  - ASCD `MAIN` must be OFF (`(u8[0xFFFF41AE] & 0x80) == 0` on `7mfk`).
  - Rolling Launch must be `IDLE` (`u8[0xFFFF5D40] == 0`).
- **Stationary vehicle gate:** Reuses the verified live stationary predicate
  `cf_stationary_live` (`0x000D6D1C` on `7mfk`), requiring HCAN1 initialized
  and port ready, CAN `0x284` observed/valid, fresh age within limit, and
  raw speed `== 0`.
- **Pedal released gate:** Reuses `cf_accel_pressed` (`0x000D6D5C` on `7mfk`),
  requiring both `APP1` and `APP2` at or below `app_release_max`.
- **Brake released gate:** `STOP LAMP SW` (`0xFFFF2451.bit7` on `7mfk`, from
  `PH1`) must be `0`.
- **Park / Neutral gate:** `P/N` is always required. On `7mfk` (all four
  `7MFKAVN86` targets are 5AT), `ri_sample_inputs` requires both the discrete
  port input (`(u8[0xFFFF4217] & 0x02) == 0`, updated from `PH4` by
  `discrete_switch_input_state_builder` `0x00038618`) and live TCM CAN `0x174`
  Park/Neutral confirmation (`u8[0xFFFF266A] == 0x0A && u8[0xFFFF27DE] == 0x0A`,
  the target and current gear nibbles decoded from `0x174` byte 3 by
  `can_174_transmission_payload_decoder` `0x000C47EA`). On 5AT vehicles, the
  discrete `PH4` bit remains clear across `P`, `N`, `D`, and `R`, while CAN
  `0x174` byte 3 publishes `0xAA` in `P`/`N`, `0x99` in `R`, and `0x11..0x55`
  in `D`/`M`. On TCM timeout or invalid `0x174`, `can_174_invalid_fallback`
  (`0x000C5CB2`) zeroes both bytes to `0x00`, so the gate fails closed.
- **RPM bounds:** `32 <= actual_rpm_native <= 240` (`400..3000 RPM`, where
  `actual_rpm_native = u16[0xFFFF11F4]` at `12.5 RPM/count`). This prevents
  engine stall on the low side while supporting stock-like `675..750 RPM`
  targets, and prevents runaway RPM on the high side.
- **ECU fault gate:** P0335 APC fallback (`0xFFFF24C9.bit6`) must be `0`.

## User Interface, Map Switching Arbitration, and Dashboard Feedback

### Activation and Toggle

- **Gesture:** Hold steering wheel `RESUME/ACCEL` (`u8[0xFFFF2A85] == 0x10`)
  for `50` scheduler ticks (`~0.51 s`) while ASCD `MAIN` is OFF and the Map
  Switching stationary menu is closed (`u8[0xFFFF600A] == 0`).
- **One toggle per press:** `btn_latched` prevents re-triggering until
  `RESUME/ACCEL` is released. A fixed `100`-tick (`~1.02 s`) rearm cooldown
  follows every toggle or abort.
- **Vehicles without factory cruise:** Require enabling the ICC Switch in ROM
  calibration (identical to Rolling Launch). No cruise-free gesture is added.

### Live Slot Change via Map Switching

- While the stationary Map Switching menu is open (`u8[0xFFFF600A] != 0`),
  `RESUME/ACCEL` belongs exclusively to the menu and Rotational Idle holds its
  latched `active_slot`.
- When the menu closes and the committed Map Switching slot (`u8[0xFFFF5D00]`)
  differs from `active_slot`:
  - If the new slot is enabled in `enabled_maps`, Rotational Idle smoothly
    transitions `target_rpm_native`, `fixed_ign_cmd`, and ramps `ri_air_cmd`
    toward the new slot's `air_add_native`.
  - If the new slot is disabled in `enabled_maps`, Rotational Idle enters
    `RAMP_OUT` (`abort_reason = SLOT_DISABLED`).

### CAN `0x551` Dashboard Feedback

`ri_feedback_arbiter` chains after `rolling_launch_feedback_arbiter`
(`0x000D41E0`). When Map Switching (`u32[0xFFFF5D04] == 0` and
`u8[0xFFFF600A] == 0`) and Rolling Launch (`u8[0xFFFF5D40] == 0` and no RL
failed-hold display) are idle:

- **MIL pulse (`0xFFFF3AD8.bit5`):** Asserted for `30` scheduler ticks
  (`~0.31 s`) on toggle ON and toggle OFF.
- **ASCD display state (`0xFFFF3ADA`, bits 4..6):**
  - `ACTIVE`: state `6` (`0x60` - `CRUISE` + blinking `SET`).
  - `IDLE` with failed held `RESUME/ACCEL` attempt: state `5` (`0x50` -
    `CRUISE` alone).
  - `RAMP_OUT` / `COOLDOWN`: state `0` (`0x00`).

## Control Loop and Actuators

### 1. Idle Airflow Addition and Trustful ETC Consistency

On `7mfk`, the idle air pipeline executes in sequential table order at
`0x00041F20..0x00041F24`:

1. `0x00041F20` -> `0x000475A2` (`idle_air_target_floor_apply` `0x000474A4`),
   which writes `u16[0xFFFF122A]`.
2. `0x00041F24` -> `0x00047732` (`opening_area_upper_builder` `0x000476A0`),
   which computes `0xFFFF133E = sat_u16((u16[0xFFFF122A] * ROM16[0x92FC]) >> 13)`.
3. Both the primary throttle builder (`0x000476D2`) and the trustful ETC
   monitor (`0x00072378`) read the same live word `0xFFFF133E` and cap it with
   byte-identical warm-idle ceiling tables (`0x1465A == 0x18C96 == 567` raw
   area counts at `60..110 degC`).

Hooking `0x00041F24` (`ri_idle_air_wrapper`) adds `ri_air_cmd` to
`u16[0xFFFF122A]` (capped at `min(0xFFFF, stock + ri_air_cmd)` with slot
`air_add_native <= air_cap_native <= 567`) right before `0x00047732`. Because
both primary and trustful ETC paths consume the resulting `0xFFFF133E`, ETC
rationality stays 100% consistent without touching monitor calibrations.

### 2. PI Cut-Fraction Controller (`q` in `0..q_max`)

Every `10.24 ms` in `ACTIVE`:

- `err = int(actual_rpm_native) - int(target_rpm_native)` (`12.5 RPM/count`).
  Positive `err` means engine speed is above target and requires more cut.
- Proportional term: `p = (err * kp_q8) >> 4` (arithmetic shift toward
  -inf / floor, bounded).
- Integral update with anti-windup:
  - `integ_next = clamp(integrator + err * ki_q8, 0, q_max << 8)`
  - `q_raw = clamp(p + (integ_next >> 8), 0, q_max)`
  - Anti-windup holds `integrator` if `q_raw` saturates at `0` with `err < 0`
    or at `q_max` with `err > 0`.
- Rate limiting: `ri_q_cmd` moves toward `q_raw` by at most `8` (`Q_RATE_LIMIT`)
  per tick, clamped to `0..q_max`.

### 3. Event-Domain Rotating Fuel Cut (No 6-Cylinder Aliasing)

On `7mfk`, `injector_event_isr` (`0x0002BE40`, vector `0x00020184`) runs once
per sequential cylinder injection event. All three control paths in
`0x0002BE40` call `0x00054D3E` via the single literal pointer `0x0002C0C0`
immediately before reading the one-hot pending cylinder mask `u8[0xFFFF2228]`
at `0x0002BEAC` and invoking `bsr 0x0002C13C` (`injector_oneshot_mask_scheduler`).

Hooking `0x0002C0C0` (`ri_injector_hook`):

1. Calls stock `0x00054D3E` with incoming `r4` preserved.
2. Reads `mask = u8[0xFFFF2228]`. If `mask == 0`, returns immediately.
3. Increments `total_events` (`u16`).
4. If `ri_cut_enable == 0`:
   - Increments `quiet_events` (saturating at `255`).
   - If `misfire_release_req != 0`, `quiet_events >= 14`, and Rolling Launch is
     `IDLE` (`u8[0xFFFF5D40] == 0`), atomically clears `0xFFFF436F` from `0x02`
     to `0x00` under `I = 15` and clears `misfire_release_req` and
     `flags_status.bit6`.
   - Returns with `0xFFFF2228` untouched (100% stock firing).
5. If `ri_cut_enable != 0`:
   - Executes one step of the **6-cylinder rotated-cycle quantizer**:
     - When `rot_k == 0`:
       - `sum = rot_acc + 6 * ri_q_cmd` (`0..1785`)
       - `n_cut = sum >> 8` (`0..6`), `rot_acc = sum & 0xFF`
       - Selects the next `n_cut` cylinder bits from the bank-alternating
         opposite-pair ring `ORDER_MASKS = [0x01, 0x08, 0x04, 0x20, 0x10, 0x02]`
         starting at `rot_offset`, advancing `rot_offset = (rot_offset + 1) % 6`
         on each selected bit, and stores their union in `rot_mask`
     - Tests bit `rot_k` of `rot_mask`:
       - Advances `rot_k = (rot_k + 1) % 6`
       - If bit is `1` (**CUT**):
         - Writes `0` to `u8[0xFFFF2228]` (suppresses `DCNT8x`, `DSTR`, and
           leaves DFCO history `0xFFFF1935` untouched; active cylinders keep
           unchanged stock injection duration).
         - Sets `quiet_events = 0`, records `last_cut_cyl_mask = mask`,
           increments `total_cuts`.
       - If bit is `0` (**FIRE**):
         - Leaves `0xFFFF2228` unchanged, increments `quiet_events` (sat `255`).

**Uniformity guarantees:**
- Exact average cut fraction `q / 256` over every 256-cycle window (zero bias).
- Exact 1:1:1:1:1:1 per-cylinder and Bank 1 / Bank 2 symmetry over every
  `6 * 256` events.
- At `q = 128` (`50%`, `n_cut = 3`), Bank 1 (`0, 2, 4`) and Bank 2 (`1, 3, 5`)
  alternate every single 6-event cycle (maximum consecutive cuts on any
  cylinder is 1).
- At `q = 85` (`33.3%`, `n_cut = 2`) and `q = 171` (`66.7%`, `n_cut = 4`),
  every single cycle cuts symmetrically across both banks and rotates through
  all 6 cylinders in 3 cycles.

### 4. Fixed Absolute Idle Ignition Timing

`ri_ignition_adapter` replaces the primary APC command hook `0x0004E198`
(chaining into `rolling_launch_ignition_adapter` at `0x000D3EA0`).

- While `ri_ign_active != 0`, `u8[0xFFFF5D40] == 0` (Rolling Launch `IDLE`),
  `(u8[0xFFFF24C9] & 0x40) == 0` (no P0335 APC fallback), and
  `75 <= ri_ign_cmd <= 120`:
  - Stores `ri_ign_cmd` into `u8[0xFFFF2022]` (`apc_output`) and passes
    `r4 = ri_ign_cmd` directly to `0x0002A892`, eliminating closed-loop
    fighting with stock `idle_ignition`.
- Otherwise, tail-jumps to `0x000D3EA0` (Rolling Launch ignition adapter).

### 5. Side-Effect Suppression (`misfire`, `ISC`, `STFT`, `LTFT`, `IAVL`, `P0506/P0507`)

- **Misfire monitor (`P0300..P0306`):** `misfire_monitor_coordinator`
  (`0x00082C8A`) suspends monitoring and zeroes accumulators whenever
  `u8[0xFFFF436F] != 0`. Stock writes `0x32` and Rolling Launch uses marker
  `0x01` (clearing `0xFFFF436F` only when equal to `0x01`). Rotational Idle
  uses private marker **`0x02`**:
  - On entry to active actuation (under `I = 15`): if `0xFFFF436F == 0`, writes
    `0x02` and sets `flags_status.bit6` (`misfire_owned`).
  - Rolling Launch leaves `0x02` intact.
  - On exit (`RAMP_OUT`/`COOLDOWN`), `ri_engine` sets `misfire_release_req = 1`
    and `ri_injector_hook` clears `0x02 -> 0x00` under `I = 15` once
    `quiet_events >= 14` and Rolling Launch is `IDLE`.
- **STFT / Closed-Loop Fuel (`P0171`/`P0174` protection):** `ri_stft_wrapper`
  hooks scheduler slot `0x00021A48` (`0x0005C910`). While `ri_suppress_trims != 0`,
  it saves `u8[0xFFFF99C4]` and `u8[0xFFFF9925]`, sets `0xFFFF99C4 |= 0x02`
  and `0xFFFF9925 = 100` (`0x64`), calls stock `0x0005C910`, and immediately
  restores both bytes. Stock `0x0005C910` forces both closed-loop banks
  disabled (`0xFFFF1221 = 0`), freezes integrators via `0x0005DC24`, and
  publishes exact neutral `25600` (`100.00%`) to `stft_b1`/`stft_b2`
  (`0xFFFF22DC`/`0xFFFF22DE`). Because closed-loop is disabled and trims stay
  neutral, `P0171`/`P0174` (`0x0008A454`) cannot trip.
- **LTFT learning:** `ri_ltft_wrapper` hooks `0x00057E64` (`0x00058740`,
  `ltft_learning_permit_producer`) and returns `0` while
  `ri_suppress_trims != 0`.
- **IAVL (Idle Air Volume Learning):** `ri_iavl_wrapper` hooks scheduler slot
  `0x00021A98` (`0x00054134`). While `ri_suppress_trims != 0`, it saves
  `u16[0xFFFF5708]` and `u16[0xFFFF570A]`, runs stock `0x00054134`, and
  restores both words so IAVL cannot drift during elevated idle.
- **Closed-loop ISC feedback and learned ISC offset:** Without ISC freeze,
  targets below stock warm idle (`~715..750 RPM`) cause the stock idle-air
  dispatcher (`0x00041E84`) to wind up its live integrator (`s16[0xFFFF1230]`)
  and fast underspeed ratchet (`u8[0xFFFF13F7]`) against Rotational Idle until
  hitting the `567`-count opening-area ceiling, degrading below-stock RPM
  stability and causing exit RPM flare. Two wrappers in `isc_freeze`
  (`0x000D8040..0x000D8100`) suppress both ISC paths while
  `ri_suppress_trims != 0` (`ACTIVE`, `RAMP_OUT`, and `COOLDOWN`), while
  leaving open-loop feedforward adders (coolant, A/C, electrical, steering,
  and AT load) active:
  - `ri_isc_wrapper` hooks `0x00041F00` (`0x00044910`,
    `idle_air_periodic_map_lookup`). It runs stock `0x00044910` so unrelated
    flags, timers, and coolant-dependent bounds remain current, then restores
    `s16[0xFFFF1230]` (live closed-loop ISC feedback), `u16[0xFFFF121E]`
    (fractional RPM-error accumulator), `u8[0xFFFF13F7]` (fast underspeed
    peak-latch ratchet), and `u8[0xFFFF1722]` (underspeed lookup latch).
  - `ri_isc_learn_wrapper` hooks `0x00041EEC` (`0x00044408`, which calls
    `0x00043BF4` then tail-calls `0x00043E62`). It runs `0x00043BF4` normally
    so shared idle flags and timers update, clears the learned-ISC permit bit
    `u8[0xFFFF2491].bit6` (`0x40`), and tail-jumps to `0x00043E62` so
    `s32[0xFFFF4958]` / `s16[0xFFFF4960]` cannot integrate a frozen non-zero
    `s16[0xFFFF1230]` while preserving the inverted backup mirror
    `0xFFFF494C = ~0xFFFF4960` and diagnostic reset paths.
- **Idle Speed DTCs (`P0506`/`P0507`):** `0x000A40F4` triggers `P0507`
  (index `0xA6`) when actual RPM exceeds stock target idle by more than 200 RPM
  for `ROM8[0x8BD4] = 10` seconds. While `ri_suppress_trims != 0`, `ri_engine`
  reloads `u8[0xFFFF42CC] = ROM8[0x8BD4]` and `u8[0xFFFF42CD] = ROM8[0x8BD4]`
  on every `10.24 ms` tick, keeping both monitor countdowns reset without
  modifying `0x000A40F4`.

## State Machine (`phase`)

| Phase | Value | Behavior |
|---|---:|---|
| `IDLE` | `0` | All actuators stock. Polls `RESUME/ACCEL` hold (when `MAIN == 0`, `RL == IDLE`, `menu == 0`). On completed hold: enters `ACTIVE` if all gates pass, else sets `attempt_failed` (display state 5) and records `abort_reason`. |
| `ACTIVE` | `1` | Ramps `ri_air_cmd` toward `air_add[slot]` by `+4` / `-6` raw counts per tick; runs PI controller for `ri_q_cmd` bounded by global `q_max`; enables all actuators. Live slot commit from closed Map Switching menu smoothly updates slot or exits to `RAMP_OUT` if disabled. Any gate failure or second `RESUME/ACCEL` hold transitions immediately to `RAMP_OUT`. |
| `RAMP_OUT` | `2` | Immediately sets `ri_cut_enable = 0`, `ri_q_cmd = 0`, `ri_ign_active = 0`, and requests misfire latch release (`misfire_release_req = 1`). Ramps `ri_air_cmd` down by `6` counts per tick to `0` while keeping `ri_suppress_trims = 1`. When `ri_air_cmd == 0`, enters `COOLDOWN` with `cooldown_counter = 150`. |
| `COOLDOWN` | `3` | `ri_air_active = 0`; keeps `ri_suppress_trims = 1` and `P0506`/`P0507` reload while `cooldown_counter > 0`. When `cooldown_counter == 0` and `misfire_owned == 0`, clears `ri_suppress_trims = 0` and returns to `IDLE`. |

## Abort Reason Codes (`abort_reason`)

| Code | Name | Meaning |
|---:|---|---|
| `0` | `NONE` | No abort / active cleanly |
| `1` | `CONFIG_INVALID` | `RICF` magic, schema, sentinels, or bounds invalid |
| `2` | `MODE_OFF` | `enabled_maps == 0x00` (globally disabled) |
| `3` | `SLOT_DISABLED` | Active Map Switching slot not enabled in `enabled_maps` |
| `4` | `ASCD_MAIN_ON` | ASCD `MAIN` switch is ON |
| `5` | `RL_NOT_IDLE` | Rolling Launch phase is not `IDLE` |
| `6` | `MENU_OPEN` | Map Switching stationary menu is open |
| `7` | `NOT_STATIONARY` | `cf_stationary_live` failed (moving or stale/invalid `0x284`) |
| `8` | `PEDAL_PRESSED` | `cf_accel_pressed` true (`APP1` or `APP2 > app_release_max`) |
| `9` | `BRAKE_PRESSED` | Brake pedal switch (`0xFFFF2451.bit7`) is pressed |
| `10` | `NOT_PN` | Discrete `P/N` (`!(0xFFFF4217.bit1)`) is OFF or TCM `0x174` gear nibbles (`0xFFFF266A`/`0xFFFF27DE`) are not both `0x0A` |
| `11` | `RPM_LOW` | `actual_rpm_native < 32` (`400 RPM`, anti-stall guard) |
| `12` | `RPM_HIGH` | `actual_rpm_native > 240` (`3000 RPM`, overspeed guard) |
| `13` | `ECU_FAULT` | P0335 APC fallback (`0xFFFF24C9.bit6`) asserted |
| `14` | `USER_TOGGLE_OFF` | Driver held `RESUME/ACCEL` to deactivate |
| `15` | `REARM_ACTIVE` | Activation attempted during the `100`-tick rearm window |

## Binary Configuration Format (`RICF` v2, 48 bytes at `0x000D8000`)

All multi-byte fields are big-endian:

- `0x00..0x03`: `magic` = `b"RICF"` (`0x52494346`)
- `0x04`: `schema_version` (`u8` = `2`)
- `0x05`: `enabled_maps` (`u8` bitmask, bits `0..4`; `0x00` disables feature globally)
- `0x06`: `q_max` (`u8`, `0..217`, global cut-fraction ceiling, default `192` = `75.0%`)
- `0x07`: `reserved` (`u8` = `0`)
- `0x08..0x09`: `kp_q8` (`u16`, `0..1024`, scaled `/16`, default `32`)
- `0x0A..0x0B`: `ki_q8` (`u16`, `0..1024`, scaled `/256`, default `8`)
- `0x0C..0x0D`: `head_sentinel` (`u16` = `0xA55A`)
- `0x0E..0x0F`: `reserved_head` (`u16` = `0x0000`)
- `0x10..0x2D`: 5 slot records x 6 bytes (`slot 0..4`):
  - `+0..+1`: `target_rpm_native` (`u16`, `32..240` = `400..3000 RPM`)
  - `+2..+3`: `air_add_native` (`u16`, `0..500`, raw `0xFFFF122A` counts)
  - `+4`: `fixed_ign_cmd` (`u8`, `75..120`, `apc_output = 110 - degBTDC`)
  - `+5`: `reserved` (`u8` = `0`)
- `0x2E..0x2F`: `tail_sentinel` (`u16` = `0xA55A`)

## JK08A Memory Map, Hooks, and Diagnostics

### ROM and RAM Allocations (`7mfk`)

- **Owned ROM:** `0x000D8000..0x000D9000` (4,096 B)
  - `configuration`: `0x000D8000..0x000D8030` (48 B; `0x000D8030..0x000D8040` erased `0xFF`)
  - `isc_freeze`: `0x000D8040..0x000D8100` (192 B: `ri_isc_wrapper` + `ri_isc_learn_wrapper`)
  - `wrappers`: `0x000D8100..0x000D8240` (320 B)
  - `ignition_feedback`: `0x000D8240..0x000D8340` (256 B)
  - `injector_cut`: `0x000D8340..0x000D84E0` (416 B)
  - `engine`: `0x000D84E0..0x000D8D00` (2,080 B)
  - `future_rom`: `0x000D8D00..0x000D9000` (768 B erased reserve)
- **Owned RAM:** `0xFFFF6200..0xFFFF6280` (128 B)
  - `active_ram`: `0xFFFF6200..0xFFFF6240` (64 B)
  - `future_ram`: `0xFFFF6240..0xFFFF6280` (64 B reserve)

### RAM Record (`0xFFFF6200..0xFFFF623F`)

| Offset | Type | Field | Owner |
|---:|---|---|---|
| `+0x00` | `u8` | `phase` (`0..3`) | `ri_engine` |
| `+0x01` | `u8` | `abort_reason` (`0..15`) | `ri_engine` |
| `+0x02` | `u8` | `flags_status` | `ri_engine` / bit6 cleared by ISR |
| `+0x03` | `u8` | `active_slot` (`0..4`) | `ri_engine` |
| `+0x04` | `u8` | `ri_cut_enable` (`0/1`) | `ri_engine` (atomic read by ISR) |
| `+0x05` | `u8` | `ri_q_cmd` (`0..255`) | `ri_engine` (atomic read by ISR) |
| `+0x06` | `u8` | `ri_air_active` (`0/1`) | `ri_engine` |
| `+0x07` | `u8` | `ri_suppress_trims` (`0/1`) | `ri_engine` |
| `+0x08` | `u8` | `ri_ign_active` (`0/1`) | `ri_engine` |
| `+0x09` | `u8` | `ri_ign_cmd` (`75..120`) | `ri_engine` |
| `+0x0A` | `u16` | `ri_air_cmd` | `ri_engine` |
| `+0x0C` | `u16` | `target_rpm_native` | `ri_engine` |
| `+0x0E` | `s16` | `rpm_error` | `ri_engine` |
| `+0x10` | `s32` | `integrator` (Q8) | `ri_engine` |
| `+0x14` | `u16` | `hold_counter` | `ri_engine` |
| `+0x16` | `u16` | `rearm_counter` | `ri_engine` |
| `+0x18` | `u16` | `cooldown_counter` | `ri_engine` |
| `+0x1A` | `u16` | `mil_counter` | `ri_engine` |
| `+0x1C` | `u8` | `btn_latched` | `ri_engine` |
| `+0x1D` | `u8` | `attempt_failed` | `ri_engine` |
| `+0x1E` | `u16` | `last_rpm_native` | `ri_engine` |
| `+0x20` | `u8` | `rot_k` (`0..5`) | `ri_injector_hook` |
| `+0x21` | `u8` | `rot_offset` (`0..5`) | `ri_injector_hook` |
| `+0x22` | `u8` | `rot_acc` (`0..255`) | `ri_injector_hook` |
| `+0x23` | `u8` | `rot_mask` (6-bit mask) | `ri_injector_hook` |
| `+0x24` | `u8` | `quiet_events` (`0..255`) | `ri_injector_hook` |
| `+0x25` | `u8` | `last_cut_cyl_mask` | `ri_injector_hook` |
| `+0x26` | `u16` | `total_events` | `ri_injector_hook` |
| `+0x28` | `u16` | `total_cuts` | `ri_injector_hook` |
| `+0x2A` | `u8` | `misfire_release_req` (`0/1`) | `ri_engine` sets, ISR clears |
| `+0x2B` | `u8` | `ri_can_cmd` (`0=none, 1=OFF, 2=ON, 3=TOGGLE`) | `0x6FF` opcode `0x42` sets, `ri_engine` consumes |
| `+0x2C..+0x3F` | `20 B` | reserved | zeroed on startup |

`ri_engine` also mirrors its active state (`phase == 1`) into bit 6 (`0x40`) of CAN telemetry `telemetry_status` (`0xFFFF5E07`, broadcast in `0x6F8` byte 3) under `SR.I = 15`, clearing bit 6 fail-closed on non-active phases or invalid configuration.

### Service `0x22` Diagnostic DIDs and CAN Telemetry Dynamic Page

Five unused `0x12xx` pointer slots expose live Rotational Idle telemetry over
CONSULT-III / UDS without colliding with stock or Rolling Launch DIDs:

| DID | Pointer address | Target RAM | Width | Name |
|---|---:|---:|---:|---|
| `0x1233` | `0x00022968` | `0xFFFF6200` | 2 | `ri_phase_abort` |
| `0x1242` | `0x000229A4` | `0xFFFF6202` | 2 | `ri_flags_slot` |
| `0x124D` | `0x000229D0` | `0xFFFF6204` | 2 | `ri_cut_q` |
| `0x124E` | `0x000229D4` | `0xFFFF620A` | 2 | `ri_air_cmd` |
| `0x124F` | `0x000229D8` | `0xFFFF6228` | 2 | `ri_total_cuts` |

High-rate CAN telemetry observes the same `0xFFFF6200..0xFFFF6229` bytes via
the existing dynamic page (page 11) without altering the fixed CAN telemetry
frame layout.

## Cross-ROM Anchor Map

| Symbol / Role | `7mfk` | `jk00c` | `jk00d` | `jk78c` | `1nd` | `1me3b` | `1ek7a` |
|---|---|---|---|---|---|---|---|
| `injector_event_isr` | `0002BE40` | `0002CAC8` | `0002CAC8` | `0002ED44` | `0002FE14` | `00032B5C` | `00033880` |
| `injector_oneshot_mask_scheduler` | `0002C13C` | `0002CDC4` | `0002CDC4` | `0002F08C` | `000302B6` | `00032FFE` | `00033D22` |
| `idle_air_target_floor_apply` | `000474A4` | `0004842A` | `0004842E` | `00060872` | `0006B80A` (word `FFFE834A`) | `0006FC12` (word `FFFE831E`) | pending |
| `idle_air_periodic_map_lookup` (live ISC) | `00044910` | `000456FC` | `00045700` | `0005DB74` | `00068104` | `0006C3E0` | pending |
| `closed_loop_feedback_disabled` | `0005DC24` | `0005FCF0` | `0005FCEC` | `0007B566` | `0008703C` | `0008B958` | pending |
| `stft_diagnostic_word_publisher` | `0005C910` | `0005E9D8` | `0005E9D4` | `000795A4` | `000825BC` | `00086ED8` | `000889B0` |
| `ltft_learning_permit_producer` | `00058740` | `0005A65C` | `0005A658` | `00074D04` | `000819B8` | `000862EC` | `00087D88` |
| `discrete_switch_input_state_builder` | `00038618` | `00039134` | `00039134` | pending | pending | pending | pending |
| `p0506_p0507_timers` | `FFFF42CC/CD` | pending | pending | pending | pending | pending | pending |
| `misfire_suppress_latch` | `FFFF436F` (`0x02`) | pending | pending | pending | pending | pending | pending |
