# Launch Control runtime (`LCCF` v1)

Launch Control is a unified spark-only runtime layered on the five-slot Map
Switching (`MSCF` v2) composition. It exposes two user-facing branches over a
single ignition-cut actuator, shared P030 misfire-monitor gating, and a clean
`LCCF` v1 binary configuration contract (with no legacy schema compatibility or
`observe` mode):

| Branch | Speed domain | Activation | Hold target | Launch release |
| --- | --- | --- | --- | --- |
| **Stationary** | `speed < stationary_max_speed` (any gear including `P/N`) | Simultaneous **brake + accelerator pedal** (`>= stationary_min_pedal`) | Per-map base RPM + live RAM offset (`RES/+`, `SET/-`) | Release **brake** while keeping pedal pressed |
| **Rolling** | `rolling_min_speed <= speed <= rolling_max_speed` | Hold steering-wheel **`CANCEL`** with `ASCD MAIN` off | Vehicle speed captured on the `CANCEL` rising edge (`CAN 0x284` / `0xFFFF113C`) | Release **`CANCEL`** while keeping pedal pressed |

The runtime writes no fuel-cut request and does not close the electronic
throttle. The stock fuel-inhibit coordinator (`0x0004ED88`), stock fuel-cut
conditions, and stock rev limiter remain active unchanged.

## Authoritative architecture and composition

Canonical exact-code `7mfk` (`JK08A`, `JK00A`, `JK03A`, `JK03B`) entry points
and RAM anchors preserve the external interface consumed by `can_telemetry` v3
and `rotational_idle` (`RICF` v2):

- `0x000D3860` (`periodic_wrapper`), `0x000D3880` (`selector_arbiter`),
  `0x000D38A0` (`startup_wrapper`), `0x000D3EA0` (`ignition_adapter`),
  `0x000D41E0` (`feedback_arbiter`), `0x000D60C0` (`spark_cut` at dwell-arming
  divider literal `0x000296C0`).
- Stationary tachometer wrappers chain after `MSCF` v2 on `0x000C3F98` (`0x180`)
  and `0x000C3FA8` (`0x1F9`).
- RAM ownership within `patches/jk08a-runtime-reservations.toml`:
  - `0xFFFF5D40..0xFFFF5D6B` (44 bytes): base runtime state, counters, and six
    Bresenham cylinder accumulators (`+0x00` holds `phase`, preserving the
    `u8[0xFFFF5D40] == 0` idle check read by `rotational_idle`).
  - `0xFFFF6100..0xFFFF611F` (32 bytes): sampled inputs, actuation diagnostics,
    and event integrals.
  - `0xFFFF6120..0xFFFF613F` (32 bytes, from the existing `0xFFFF6120..0xFFFF6200`
    reserve): per-map live Stationary RPM offsets in RAM, tachometer display
    timer and target, button edge state, and live-adjust status flags.

The independent Python reference model is `patches/launch_control/launch_control.py`. Cross-ROM
porting follows the ordered target roadmap: `7mfk` first, then `8MFK`
(`JK00C`, `JK00D`), then `VQ37` (`JK78C`, `1ND0A`, `1ND3B`, `JU66B`, `1ME3B`, `1EK7A`).

## Functional model

### Phases

```text
IDLE -> ACTIVE (STATIONARY or ROLLING) -> COOLDOWN -> IDLE
```

- **`IDLE`:** samples inputs, services Stationary live-RPM adjustment while
  stationary with brake held and accelerator released, and evaluates entry
  gates for the branch selected by the current vehicle speed:
  - `speed < stationary_max_speed` selects **Stationary**;
  - `speed >= stationary_max_speed` selects **Rolling** (which further requires
    `speed >= rolling_min_speed` and, when nonzero, `speed <= rolling_max_speed`).
- **`ACTIVE`:** latches the active map index (`0..4`), branch, captured RPM,
  and target (`effective_target_rpm` for Stationary; `captured_speed + offset`
  for Rolling). Runs the latched branch regulator every `10.24 ms` tick. Any
  failed gate or timeout publishes `q = 0`, clears `actuation_ready`, and
  enters `COOLDOWN`.
- **`COOLDOWN`:** retains the branch and controller diagnostics for inspection,
  keeps `q = 0` and stock ignition timing, and counts `rearm_ticks` while the
  branch trigger release condition holds:
  - after **Rolling**: `button == BUTTON_RELEASED` (`0x20`);
  - after **Stationary**: `brake_pressed == False` or
    `pedal < stationary_min_pedal` (so either releasing the brake to launch or
    releasing the accelerator while holding the brake rearms back to `IDLE`,
    while holding both brake and accelerator after `TIMEOUT` keeps `rearm_ticks`
    at `0`);
  - after **`Branch.NONE`** (e.g. `STATE_CORRUPT`):
    `button == BUTTON_RELEASED` and `brake_pressed == False`.
  - Returning to `IDLE` clears `branch`, `run_ticks`, `rearm_ticks`,
    `active_max_trim`, and `flags`.

Invalid runtime state restores Map 1 through the limiter commit path, clears
engine state and extension diagnostics (while keeping live-adjust offsets
reset to zero and preserving base spark counters/accumulators), and enters
`COOLDOWN` with `AbortReason.STATE_CORRUPT`.

## Branch contracts

### 1. Stationary Launch (`Branch.STATIONARY`)

- **Gear scope:** allowed in any gear, including `P/N`, `D`, and `M1` (and
  neutral / 1st on manual transmissions). On automatic transmissions (`5AT` /
  `7AT`), holding brake + accelerator in `D`/`M1` loads the torque converter
  near its stall speed and heats ATF rapidly, so `stationary_timeout_ticks`
  provides an independent shorter default timeout (`488` ticks = `~5.0 s`).
- **Entry and hold gates (in priority order):**
  1. Valid `LCCF` v1 configuration and derived efficiency table `E[0..40]`.
  2. Active map index in `0..4`.
  3. Active map enabled in `stationary_enable_mask`.
  4. Map-switching selector idle (`selector_phase == selection_count == selector_elapsed == 0`)
     and stationary menu closed (`menu_open == False`).
  5. Map-switching visual feedback idle.
  6. Brake switch asserted (`0xFFFF2451.bit7 == 1` on `7mfk`).
  7. Vehicle speed source ready (`HCAN1` initialized and `PL4` ready), raw wire
     word `!= 0xFFFF`, and receive age `<= speed_frame_age_limit`.
  8. Vehicle speed strictly below `stationary_max_speed`.
  9. Engine speed valid (`0..32767`) and `>= min_rpm_native`.
  10. Pedal (`0xFFFF2672`) `>= stationary_min_pedal` (prevents accidental
      triggering during minor pedal overlap in traffic).
  11. Coolant temperature inside `[coolant_min, coolant_max]`.
  12. Run timer `< stationary_timeout_ticks`.
- **Release:** clearing `brake_pressed` while `ACTIVE` aborts immediately with
  `AbortReason.BRAKE_RELEASED`, restoring full torque on the next ignition
  arming event.
- **RPM regulator (`p` firing fraction):**
  ```text
  error = rpm_native - target_rpm_native
  p = 0                        if error >= 0
  p = 1000                     if error < 0 and (W == 0 or error <= -W)
  p = (-error * 1000) // W     otherwise
  q = 1000 - p
  ```
  where `W = slot.stationary_soft_width_native`.
- **Approach-band ignition retard (`stationary_trim_band_native`):**
  To avoid bogging engine acceleration from idle (especially with `30..40 deg`
  retard in `P/N` or under converter load in `D`/`M1`), `active_max_trim` is
  gated to an RPM approach band below `target_rpm_native`:
  ```text
  if stationary_trim_band_native == 0 or error >= -stationary_trim_band_native:
      active_max_trim = slot.stationary_trim
  else:
      active_max_trim = 0
  ```
  Below `target_rpm_native - stationary_trim_band_native`, the engine spools on
  full stock ignition timing (`P = S`, `applied_trim = 0`). Once RPM enters the
  approach band, `slot.stationary_trim` (clamped by `slot.floor_command`)
  engages cleanly.

### 2. Rolling Launch (`Branch.ROLLING`)

- **Entry and hold gates:** identical safety foundation, with:
  - active map enabled in `rolling_enable_mask`;
  - `ASCD MAIN` released (`(ascd_status & 0x80) == 0`);
  - `button == BUTTON_CANCEL` (`0x02`);
  - valid `CANCEL` speed capture (`captured_speed + target_speed_offset >= rolling_min_speed`);
  - in `IDLE`, `rolling_min_speed <= speed <= rolling_max_speed` (upper check
    disabled when `rolling_max_speed == 0`) and initial error within
    `[-abort_below, +abort_above]`;
  - in `ACTIVE`, `speed - target_speed` within `[-abort_below, +abort_above]`;
  - pedal `>= rolling_min_pedal`;
  - run timer `< rolling_timeout_ticks` (default `781` ticks = `~8.0 s`).
- **Release:** `button == BUTTON_RELEASED` aborts with
  `AbortReason.BUTTON_RELEASED`; `button == BUTTON_SET` aborts with
  `AbortReason.MAP_REQUEST`.
- **SPEED PI regulator with non-positive integrator clamp (`I <= 0`):**
  Holding road speed at WOT always requires torque reduction (`I <= 0`).
  Clamping the upper integrator bound to `0` prevents positive windup during
  pre-throttle deceleration right after pressing `CANCEL`, eliminating initial
  upward speed overshoot while preserving full downward authority and normal
  unwinding back toward `0`:
  ```text
  e = speed - target_speed
  u_p = clamp((window_top - e) * 1000 // window_width, 0, 1000)
  step = -(slot.rolling_ki * e)
  if (u_p + (I >> 4) <= 0 and step < 0) or (u_p + (I >> 4) >= 1000 and step > 0):
      step = 0
  I = clamp(I + step, -(integrator_limit << 4), 0)
  command = clamp(u_p + (I >> 4), 0, 1000)
  u = clamp(command, u - u_rate_limit, u + u_rate_limit)
  q = 1000 - min(1000, 1000 * u // E[applied_trim])
  ```

## Live Stationary RPM adjustment and tachometer feedback

Drivers can adjust the active map's Stationary Launch target RPM on the fly in
RAM (reset to the ROM map default on every ECU restart):

- **Conditions (`adjust_permitted`):**
  1. Valid `LCCF` v1 configuration with `rpm_step_native > 0`.
  2. Active map in `0..4` and enabled in `stationary_enable_mask`.
  3. `phase == Phase.IDLE`.
  4. Vehicle strictly stationary (`stationary_live == True`, reusing `MSCF` v2
     `cf_stationary_live`: fresh `0x284` raw speed `== 0`).
  5. Engine running (`rpm_native > 0`, disjoint from `MSCF` v2 brake+APP at
     `RPM == 0`).
  6. `ASCD MAIN` off, `MSCF` v2 selector idle, and stationary cruise menu
     closed (`menu_open == False`).
  7. Brake pedal held (`brake_pressed == True`) and accelerator released
     (`accel_pressed == False`).
- **Button edges (one step per press, via `prev_adjust_button`):**
  - `BUTTON_RES` (`0x10`) rising edge:
    `target = min(live_rpm_max_native, current_target + rpm_step_native)`
  - `BUTTON_SET` (`0x08`) rising edge:
    `target = max(live_rpm_min_native, current_target - rpm_step_native)`
  - Stores `live_rpm_offsets[map] = target - slot.stationary_rpm_native` and
    arms `tach_display_timer = 195` (`~2.0 s`), `tach_display_rpm_native = target`.
  - Pressing `RES/+` or `SET/-` at a clamp boundary refreshes the display timer
    so the tachometer confirms the limit.
- **Tachometer interlock (`0x180` / `0x1F9`):**
  - Active only while `MSCF` v2 `tach_mode == 0`, `phase == Phase.IDLE`,
    `tach_display_timer > 0`, `stationary_live == True`, and
    `accel_pressed == False`.
  - Publishes exact big-endian wire value `tach_display_rpm_native * 100`
    (`12.5 RPM/count * 8 wire/RPM = 100`, exact integer multiplication).
  - Any accelerator press, motion (`!stationary_live`), or leaving `IDLE`
    clears `tach_display_timer` immediately so real engine RPM returns before
    launch begins.

## Coexistence with `MSCF` v2, `RICF` v2, and stock Brake Override

- **`MSCF` v2 (`Map Switching`):**
  - Cruise-free brake+APP selection runs strictly at `RPM == 0`, whereas
    Stationary Launch requires `RPM >= min_rpm_native`.
  - While the stationary cruise menu (`CANCEL` hold) is open (`menu_open == True`),
    `RES/+` and `SET/-` belong to the menu and live RPM adjustment is inhibited;
    pressing the accelerator aborts the menu so Launch Control has priority.
- **`RICF` v2 (`Rotational Idle`):**
  - Exits within one tick (`10.24 ms`) when brake or accelerator is pressed and
    requires `u8[0xFFFF5D40] == 0` (`IDLE`), preventing any contention with
    either live RPM adjustment or Stationary Launch.
- **Stock Brake Override audit (`JK08A` `7mfk`):**
  - Static SH-2E review of `0006ec68` (`accelerator_pedal_pair_selector`) and
    `00075590` (`accelerator_pedal_request_preprocessor`) shows that on a
    healthy ECU (`0xFFFF24C8.bit2 == 0`, `0xFFFF24CC.bit0 == 0`) the brake
    switch `0xFFFF2451.bit7` does not zero `pedal` (`0xFFFF2672`) or the
    primary normalized request (`0xFFFF1E6C`).
  - However, `0006efbc` + `00072882` + `000763b6` can assert `0xFFFF2459.bit5`
    (`CLOSED THROTTLE POSITION`) and clamp auxiliary offset `0xFFFF1CA4 <= 0`
    while `0xFFFF2451.bit7` and `0008c3fa` hold (stationary DFCO entry remains
    blocked by `vehicle_speed >= 4`). A short live brake+APP vehicle probe on
    `JK08A` (`P/N` and `D/M1`) confirms whether any bypass hook is needed
    during Stationary Launch.

## Binary configuration format (`LCCF` v1, 110 bytes, big-endian)

### Header (48 bytes, offsets `0x00..0x2F`)

| Offset | Size | Type | Field | Contract / Default |
| --- | ---: | --- | --- | --- |
| `+0x00` | 4 | `4s` | `magic` | `LCCF` (`0x4C434346`) |
| `+0x04` | 1 | `B` | `schema_version` | `1` |
| `+0x05` | 1 | `B` | `stationary_enable_mask` | `0..0x1F` (`0x00`) |
| `+0x06` | 1 | `B` | `rolling_enable_mask` | `0..0x1F` (`0x00`) |
| `+0x07` | 1 | `B` | `coolant_min` | `0..255` (`0`) |
| `+0x08` | 1 | `B` | `coolant_max` | `coolant_min..255` (`255`) |
| `+0x09` | 1 | `B` | `speed_frame_age_limit` | `1..254` (`10`) |
| `+0x0A` | 2 | `H` | `stationary_max_speed` | `1..65535` (`50` = `5.0 km/h`) |
| `+0x0C` | 2 | `H` | `rolling_min_speed` | `stationary_max_speed..65535` (`200` = `20.0 km/h`) |
| `+0x0E` | 2 | `H` | `rolling_max_speed` | `0` or `>= rolling_min_speed` (`1200` = `120.0 km/h`) |
| `+0x10` | 2 | `H` | `min_rpm_native` | `1..654` (`40` = `500 RPM`, strictly above `0` so `MSCF` v2 `RPM == 0` stays disjoint) |
| `+0x12` | 2 | `H` | `stationary_min_pedal` | `1..65535` (`100`) |
| `+0x14` | 2 | `H` | `rolling_min_pedal` | `0..65535` (`1`) |
| `+0x16` | 2 | `H` | `stationary_trim_band_native` | `0..32767` (`32` = `400 RPM`) |
| `+0x18` | 2 | `H` | `rpm_step_native` | `0..32767` (`8` = `100 RPM`) |
| `+0x1A` | 2 | `H` | `live_rpm_min_native` | `> min_rpm_native`, `<= 655` (`144` = `1800 RPM`) |
| `+0x1C` | 2 | `H` | `live_rpm_max_native` | `>= live_rpm_min_native`, `<= 655` (`440` = `5500 RPM`; guarantees `target * 100 <= 65500`) |
| `+0x1E` | 2 | `h` | `target_speed_offset` | `-abort_above < x < abort_below` (`0`) |
| `+0x20` | 1 | `B` | `window_width` | `1..255` (`40`) |
| `+0x21` | 1 | `B` | `window_top` | `0..255` (`20`) |
| `+0x22` | 2 | `H` | `u_rate_limit` | `1..1000` (`20`) |
| `+0x24` | 2 | `H` | `integrator_limit` | `0..1000` (`500`) |
| `+0x26` | 1 | `B` | `abort_above` | `1..255` (`150`) |
| `+0x27` | 1 | `B` | `abort_below` | `1..255` (`100`) |
| `+0x28` | 2 | `H` | `stationary_timeout_ticks` | `1..32767` (`488` = `~5.0 s`) |
| `+0x2A` | 2 | `H` | `rolling_timeout_ticks` | `1..32767` (`781` = `~8.0 s`) |
| `+0x2C` | 2 | `H` | `rearm_ticks` | `1..32767` (`98` = `~1.0 s`) |
| `+0x2E` | 2 | `H` | `head_sentinel` | `0xA55A` |

### Map slots (`5 * 12 = 60` bytes, offsets `0x30..0x6B`) + tail sentinel (`0x6C..0x6D`)

| Slot offset | Size | Type | Field | Contract / Default |
| --- | ---: | --- | --- | --- |
| `+0x00` | 2 | `H` | `stationary_rpm_native` | `live_rpm_min_native..live_rpm_max_native` (`320` = `4000 RPM`) |
| `+0x02` | 2 | `H` | `stationary_soft_width_native` | `0..32767`, `< live_rpm_min_native - min_rpm_native` (`20` = `250 RPM`) |
| `+0x04` | 2 | `H` | `rolling_ki` | `0..32767` (`4`) |
| `+0x06` | 1 | `B` | `stationary_trim` | `0..40` (`20`) |
| `+0x07` | 1 | `B` | `rolling_trim` | `0..40` (`20`) |
| `+0x08` | 1 | `B` | `floor_command` | `0..120` (`120` = `10 deg ATDC`) |
| `+0x09` | 1 | `B` | `reserved_09` | `0` |
| `+0x0A` | 2 | `H` | `reserved_0a` | `0` |

Tail sentinel at `+0x6C`: `0xA55A`. Derived efficiency table `E[0..40]` (82
bytes, `>41H`, derived from stock `F` table `0x00011D24`/`0x0001199E`) resides
adjacent to the configuration record.

## Spark-cut actuator and P030 gating

The spark-cut actuator and P030 misfire latch preserve the verified `7mfk`
hardware contract:

- Dwell-start veto (`0xFFFF8511.bit7`) is decided at dwell-arming countdown
  expiry (`0x000296C0 -> 0x000D60C0 -> 0x00021CE0`), failing safe toward a
  fired spark.
- Six per-cylinder Bresenham accumulators (`acc[c] += 6 * q`, threshold
  `6000`, initial offsets `1000 * k + 250` for `k = (0, 2, 4, 1, 3, 5)`).
- P030 misfire latch `0xFFFF436F` receives marker `0x01` when zero during
  `ACTIVE` and clears back to `0x00` in `IDLE` after `14` quiet armed events
  only while it still equals `0x01` (preflash rejects `ROM8[0x00008C2E] == 1`).
