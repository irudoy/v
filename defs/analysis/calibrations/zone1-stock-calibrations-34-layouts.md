# 34-Layout Stock Calibration Subsystems and DBW Mirrors

Machine owner: [`defs/registries/stock-calibrations-34.toml`](../../registries/stock-calibrations-34.toml)
Validator and builder: [`tools/mapkit/stock_calibrations.py`](../../../tools/mapkit/stock_calibrations.py)

## Scope

Publishes silicon-verified stock calibration tables, scalars, and Primary/Trustful
Drive-By-Wire (DBW) mirror bindings uniformly across all 34 Hitachi SH7058 and
SH7059 VQ HR / VQ37VHR firmware layouts (187 active stock ROMs) with zero
address overlaps against existing `kb`-projected tables and zero `MirrorParityError`
violations across the full stock ROM corpus.

## Covered Subsystems

1. **Cooling Fan Control (34/34):** 4x4 PWM duty surfaces (`Coolant`, `A/C Base`,
   `A/C Maximum`), ECT and vehicle-speed zone thresholds and hystereses, and the
   4-band A/C coolant temperature duty addend.
2. **Vehicle Speed Limiter / VMAX (34/34):** Unsigned `uint8` `x*2 km/h` fuel cut
   and restore scalars plus fuel-cut delay. Both SH7058 and SH7059 compare unsigned
   speed bytes cleanly up to `510 km/h`; stock calibrations enforce `restore < cut`
   (validated fail-closed across all 187 ROMs).
3. **Gear Ratio & Final Drive (34/34):** Primary 8-gear ratio table (`x/1024`,
   published on all 14 HR layouts without duplicating the existing 20 VQ37 tables),
   separate 5-gear sync table (`x/1024`, never folded into `mirrors` because
   factory calibrations carry distinct 5-gear sync values and `size_x` differs),
   and the 3 coupled Final Drive / Tire scalars (`VSS to Output Shaft RPM`,
   `Sync RPM`, `Torque-to-Wheel-Force`).
4. **Idle Control (34/34):** Target RPM (`Upper`, `Lower`, `Floor A`, VQ37-only
   `Floor B`, `Fast Cold Idle`, 4x4 `A/C Base and Cap`, 4-band `A/C IAT Addend`),
   ISC opening area (`Base vs Coolant`, `RPM Addend` with explicit 16-point RPM
   axis), and unpublished idle ignition tables (`Drive vs Coolant`,
   `Neutral vs Coolant`, `Neutral CL Subtraction`, `Neutral OL Post-Start Addition`,
   `Dual-Bank Base Surface`).
5. **Injectors & Fuel Common Gain (34/34):** Injector latency (`14V Base Offset`,
   `Voltage Slope`), 4-word minimum pulse affine coefficients (active on VQ25HR,
   pass-through identity `[16384, 16384, 0, 0]` on VQ35HR/VQ37VHR), cranking
   injection start margin, and common fuel gain base flow plus barometric slope
   and offset.
6. **Cranking Fuel (34/34):** 8-word Initial Pulse + axis, Steps 1 through 5 vs
   coolant, and Cranking RPM Compensation #1 (all 34) plus #2/#3 and coolant
   selector thresholds on multi-curve layouts.
7. **Closed-Loop Fueling / AF / O2 (34/34):** 16-word A/F sensor conversion curve
   and axis, STFT min/max clamps, LTFT published and learning-grid clamps, LTFT
   RPM/load learning breakpoints (including Mode-1 secondary grids on 2016-2018
   VQ37VHR `6gc0b`/`6ge0c`/`6gg0c`), and Open-Loop rich entry/exit thresholds.
8. **Transient Fueling (34/34):** Wall-wetting Comp B surface + speed/load
   multiplier (plus facelift HR additional Comp B surface), Comp C surface +
   coolant and load multipliers (plus VQ37 additional Comp C surface), tip-out
   deceleration negative-term gain, and wall-film decay factor.
9. **Knock Control & Rev-Cut Delay (34/34 + 14/14 HR):** All 3 Q7 (`x/128`) knock
   sensor channel gain scalars across all 34 layouts, 6 HR-specific knock control
   scalars (`Retard Step`, `Recovery Step`, `High-Detonation Entry/Recovery`,
   `Background Noise Filter Split/Weight`) across all 14 HR SH7058 layouts, and
   `Engine Speed Limit - Fuel Cut Delay` across all 34 layouts.
10. **Sensor Scaling & MAF Limits (34/34):** Shared coolant/intake and dedicated
    engine-oil 32-point NTC thermistor curves, MAF high/low-idle voltage
    diagnostic thresholds (`P0103`/`P010D` and `P0102`/`P010C`), and VQ37
    MAP/Baro multiplier, divisor, and offset scalars (20/20 VQ37). The
    diagnostic-only OBD calculated-load BFS reference (`7mfk:0x1491A`) remains
    excluded under `presentation_audit.NON_TUNING_TABLES`.
11. **Misfire Monitor (34/34):** Crank-drag threshold surfaces A/B/C across all
    34 layouts plus D/E on late 11 SH7059 layouts, coolant-indexed event count
    threshold and secondary ceiling curves (34/34), and per-cylinder count floor
    on 32/34 layouts. On 2016-2018 VQ37VHR layouts `6ge0c` and `6gg0c`, the fixed
    per-cylinder count floor is absent in firmware and replaced by a dynamic
    10%-share rule.
12. **HR Intake CVTC Cold Idle & Shift Torque Reduction (14/14 HR + 34/34):**
    HR intake CVTC cold-idle target curve and Q7 blend coefficient (removed on
    VVEL-equipped VQ37VHR), plus gear-indexed shift torque reduction curves
    `#1..#6` with explicit 8-point RPM axis across all 34 layouts (active on
    manual transmissions; zeroed fallback on automatic transmissions where TCM
    CAN shift torque reduction is gated on).
13. **Verified DBW Primary/Trustful Mirrors (600 mirror pairs across 34/34):**
    Accelerator pedal maps (Normal/Snow Fast/Slow on 14 pre-facelift HR and
    early VQ37 layouts; Mode 0..3 Fast/Slow on 20 facelift HR and 2009+ SH7059
    layouts), Reverse Gear Multiplier, Slow/Fast Crossfade Weight, Target
    Drive Force B, Throttle Target Upper Bound vs RPM, VQ37 Throttle Angle Cap
    Surface, Request Conditioning Surfaces A/B, Neutral-Gated Centered Surface +
    Companion Divisor, and Request Difference Intermediate/Final Caps (32/34;
    absent on early 2007 HR `7mfk`/`jl20a`).

## Structural Safety Rules and Silicon Refutations

- **6-Layout `Target Drive Force A` Non-Mirror Rule:** On SH7059 layouts `1nd`,
  `1pn5a`, `3wj0c`, `6wa0b`, `ey00e`, and `jl26b`, factory 6MT sibling stock ROMs
  intentionally differ between Primary and Validation copies of `Target Drive Force A`
  at 9 cells. Those 6 layouts expose `Target Drive Force A (Primary)` and
  `Target Drive Force A (Validation)` as separate non-mirrored tables while
  keeping their shared X/Y axes mutually mirrored in lockstep with `Target Drive Force B`;
  the remaining 28 layouts synchronize both table bytes and axes via `mirrors`.
- **Dual-MAF Flag Refutation (`7mfk:0x8657.bit2`):** Disassembly of the option
  byte containing `bit2` across all 34 layouts proves it is not a Dual-MAF enable
  switch; VQ HR / VQ37VHR firmware always runs dual-bank MAF hardware paths.
- **ASCD Mass Byte Refutation (`7mfk:0x94d0`):** Disassembly across all 34 layouts
  confirms `7mfk:0x94d0` is an unrelated calibration scalar, not an ASCD vehicle
  mass or cruise-control enable byte; factory cruise configuration is owned by
  `Cruise Control Switch` (`00`/`49`/`2B`/`3B`).
- **Live-Tuning Classification:** All tables emitted from
  `stock-calibrations-34.toml` are marked `live_tuning.mode = "flash_only"` on
  live-tuning-enabled ROMs because their firmware consumers read Flash directly
  outside the hooked RAM-overlay interpolation paths.
