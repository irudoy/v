# JK08A bounded closed-loop input conversion

The complete stock entry at `0003edb4` calls the natural coordinate conditioner
at `0003ef74` and nine real lookup or division helpers. Hardware
readiness is NO. Source producers, physical units, permission cadence and the
joint feedback cycle require separate evidence and hardware observation.

## Coordinate conditioning

Let `b` be the channel in 0..1. Bit 3 of `ROM8[00008978]` selects the unsigned
word at `ffff2882+2*b` when set. When clear, the source is
`uint16(2*RAM16[ffff267c+2*b])`; the word wrap precedes every signed operation.
Let this selected source be `X`, and let `H = ROM16[00008f98]`.
The first difference is `D = sat_s16(X-H)`.

The real byte-curve wrapper at `000264a0` reads the coefficient table at
`00012292` over the byte axis at `00011b47`, using the high byte of the unsigned
word at `ffff4524`. With positive coefficient `C`, the real signed division
helper at `00021bbc` computes `trunc0(128*D/C)` and the second signed16 clamp
produces `Q`. The zero-coefficient branch performs no division and forms the
signed boundary from the sign of `D`.

Admission requires `ROM16[000095c6] < RAM16[ffff110a] < 65280`,
`RAM16[ffff4524] > ROM16[00009384]` or
`RAM16[ffff4524] < ROM16[00009386]`, and `C > 0`.
Admission publishes `uint16(max(0,H+Q))` as the coordinate. Bypass retains `X`.
The coefficient is copied to `ffff2f8e`; the two coordinates are copied to
`ffff322c` and `ffff322e` by the natural caller.

The stock midpoint is 880. With admitted raw source 65534 and coefficient 136,
the first clamp produces 32767, signed division produces 30839 and the
published coordinate is 31719. Omitting the first clamp yields 33647.

## Exact lookup and output arithmetic

The real axis searches scan downward, choose the last axis point no greater
than the input, and clamp below the first and at or above the last point.
Exact points and clamped endpoints have fraction zero. An interior fraction is
`floor(65536*(X-axis[i])/(axis[i+1]-axis[i]))`.
For an ascending segment the real linear helper returns
`left+floor((right-left)*fraction/65536)`; for a descending segment it returns
`left-floor((left-right)*fraction/65536)`.
This integer rounding applies to both byte and word curves.

The word wrapper at `000264f8` looks up the common conversion curve at
`000148fa` over its 16-word axis at `00015d20` using each published coordinate.
`lookup(0x000148fa,Z)` in a chain equation denotes this exact bounded lookup.
The paired word surfaces at `0000c10e` and `0000c18e` use the shared eight-word
axes at `00013d54` and `00013d94`. The complete `00026270` wrapper interpolates
the column before the row with the same directional integer rounding.
Zero fractions avoid the corresponding neighboring surface reads.

For each channel let `Y` be the conversion-curve result, `A` the unsigned
surface result, and `O = int16(RAM16[ffff45a0+2*b])`.
Bit `b` of the independent byte at `ffff2b4d` selects
`P = int16(ROM16[00008ea4])` or zero. The caller publishes `P` to
`ffff2b54+2*b`, then writes
`min(65535,max(0,Y+A+O+P-32768))` to `ffff29e2+2*b`.
The surface results are retained as unsigned words at `ffff8544+14-2*b`.
Their positive output influence and the signed-state influence refer to these
declared software values. The stock optional offset is zero.

## Engineering scale

The conversion chain operates in a shared `0.002 AFR` (`raw / 500`) count
domain (`scale_level = "code"`):

- Common conversion curve `000148fa` holds 16 unsigned words from `5000`
  (`10.000 AFR`) to `30000` (`60.000 AFR`) over the 16-word coordinate axis
  `00015d20` (`0..1960`). At the stock conditioning midpoint `H = 880`
  (`2.200 V` at `raw / 400 V`, matching the `2.20 V` stoichiometric reference
  of `ffff2780`/`ffff2782` at `raw / 200 V`), the curve reads `7387`
  (`14.774 AFR`).
- Signed adjustment words `ffff45a0` and `ffff45a2` (DIDs `0x1249` and
  `0x124A`, `A/F ADJ-B1`/`B2`) enter `Y + A + O + P - 32768` with unity count
  weight and carry the authoritative Nissan CONSULT-III Plus diagnostic
  conversion `raw * 0.002` (`-500..+500` counts = `-1.000..+1.000 AFR`).
- Downstream closed-loop feedback compares `ffff29e2`/`ffff29e4` against
  nominal targets `ffff28b8`/`ffff28ba`, which initialize to `7350` (`0x1cb6`,
  `7350 * 0.002 = 14.700 AFR`), with hysteresis bounds `ROM16[000092ee]` and
  `ROM16[000092f0]` equal to `150` (`0.300 AFR`).

Together, the exact addition arithmetic in `0003edb4`, the stoichiometric
nominal `7350`, the factory sensor curve, and the CONSULT-III Plus DID
`0x1249`/`0x124A` conversion close the `0.002 AFR` scale at `code` level.
