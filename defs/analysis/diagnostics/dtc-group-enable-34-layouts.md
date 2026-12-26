# 34-Layout Hitachi SH7058/SH7059 DTC Storage and Native `group_enable` Policy

This specification documents the stock ECM diagnostic trouble code (DTC) storage
layout and monitor-enable bitmap verified across all 34 registered Hitachi
SH7058 and SH7059 VQ HR/VHR firmware layouts (187 active stock ROM images).

Machine-owned data and validation gates:

- 34-layout geometry and safety policy:
  `defs/diagnostics/dtc-group-enable-policy.toml`
- 306/306 ECM and 6 adjacent-module English descriptions:
  `defs/diagnostics/vq-dtc-catalog.json`
- Extracted 35-ROM descriptor corpus (11,348 descriptors):
  `refs/diagnostics/rom-dtc/layouts.toml`,
  `refs/diagnostics/rom-dtc/rom_dtc_descriptors.csv`
- Generator and CI validator: `tools/mapkit/dtc_group_enable.py`

## On-ROM Descriptor, Attribute, and Runtime Structures

Every layout stores three parallel ROM structures plus a 3-byte-per-DTC runtime
state array `rt[i]` in ECU RAM:

1. **Descriptor table (`desc[i]`, 12 bytes per entry, big-endian):**
   - `byte 0`: byte offset into `group_enable[]` (`0 .. group_enable_length - 1`)
   - `byte 1`: bit position within `group_enable[byte 0]` (`0 .. 7`)
   - `bytes 2..5`: diagnostic monitor routing/class bytes
   - `bytes 6..7`: packed 16-bit SAE J2012 DTC code (`0x0000` is unused; zero
     `P0000` descriptors exist across all 187 active ROMs)
   - `byte 8`: monitor policy and readiness class flags (bit 7 fuel system,
     bit 6 misfire, bit 5 component, bit 4 healing gate, bit 2 Mode 0A clear)
   - `bytes 9..11`: zero padding / auxiliary monitor indices
2. **Attribute pointer table (`ptr[i]`, 4 bytes per entry):** immediately follows
   the descriptor table and points to a 16-bit attribute word `attr[15..0]` in
   calibration ROM:
   - `attr.bit7` (`0x0080`): MIL / fault-reporting enable flag
   - `attr.bit5` (`0x0020`): stored/pending fault logging class
   - Remaining bits select trip count, freeze-frame priority, and heater/drive
     cycle maturation behavior.
3. **OEM monitor-enable bitmap (`group_enable[]`, 76..175 bytes):** contiguous
   calibration-flash byte array indexed by `(desc[i][0], desc[i][1])`. Zero
   duplicate `(byte_offset, bit)` pairs exist across all 34 canonical layouts
   and all 187 active ROMs, and exact-code siblings share 100% identical
   `(index, byte_offset, bit, code)` tuples.
4. **Runtime fault state (`rt[i]`, 3 bytes per entry in RAM):** tracks active,
   pending, confirmed, and healing counters updated by `dtc_fault_state_dispatcher`
   and reported by OBD Mode 03/07/0A and Nissan NCS SID `0x17`.

## Native `group_enable` `BitwiseSwitch` Publication Policy

Clearing a bit in `group_enable[]` disables the corresponding monitor natively
through the factory calibration bitmap without corrupting descriptor bytes or
creating phantom `P0000` entries. Because `BitwiseSwitch` computes an effective
mask from listed bit positions only, any unlisted bit in a byte is preserved
untouched across read, write, dirty tracking, and revert.

SH-2E reader dataflow across all 34 layouts partitions every descriptor bit into
four safety classes enforced fail-closed by `tools/mapkit/dtc_group_enable.py`:

| Class | Scope | Bits / Codes | Policy |
|---|---|---|---|
| **Category A** | All 34 layouts | Standard diagnostic-only monitors | Published as `BitwiseSwitch` bits |
| **Category C1 (Overheat coupling)** | All 34 layouts | `P1217` (`+0x01` bit 0) | Published with explicit `WARNING`: clearing this bit also bypasses `engine_overtemperature_fuel_inhibit`, disabling emergency overheat fuel-cut protection |
| **Category C2 (Control coupling)** | 16 post-`1nd` SH7059 layouts (`1bu4a`..`6gg0c`) | `P0011` (`+0x37` bit 3), `P0021` (`+0x37` bit 2) | Published with explicit `WARNING`: clearing BOTH shifts the VVEL bank-diff / LTFT threshold from `428` to `367` |
| **Category C3 (Fuel trim coupling)** | All 34 layouts | `P0420` (`+0x06` bit 6), `P0430` (`+0x06` bit 5) | Published with explicit `WARNING`: disables catalyst-coupled rear-O2 sub-feedback A/F trim where enabled in stock |
| **Category B (Untested)** | 34 layouts + per-layout variants | Universal: `P1211` (`+0x00` bit 1), `P0301..P0306` (`+0x05` bits 0..5, gated by `P0300` `+0x06` bit 7), `P0170`, `P0335`, `P0173`, `P0455` (gated by `P0456`), `P0605` (`+0x1B` bit 1 / `+0x26` bit 4, gated by `+0x1B` bit 6 / `+0x25` bit 6), `P0505`, `P1127`, `P1129`, `P0101`/`P010B` (`+0x64` bits 4/3 on `1pn5a`..`6gg0c`, gated by bits 6/5). Layout-specific: `P1421` (`+0x46` bit 0 on `3wj0c`/`6ga0b`/`6gc0b`/`6ge0c`/`6gg0c`/`6wa0b`), `P0524` (`+0x55` bits 7/6 on `6gg0c`) | **Excluded** from `BitwiseSwitch`; master-bit and exclusion guidance attached to the controlling byte description |

## Unlisted Secondary ROM Checksum Bit (`+0x26` bit 7)

Across all 34 layouts, the sole set bit in `group_enable[]` with no
corresponding DTC descriptor is `+0x26` bit 7 (`0x80`, making byte `+0x26`
equal `0x90` in 22/34 layouts: all 17 SH7059 layouts, all 4 facelift
SH705828N layouts, and SH7058 `1bf0a`). All periodic ROM checksum and
background calibration CVN verifiers test `(+0x25 bit 7) || (+0x26 bit 7)`.
Because `+0x26` bit 7 is omitted from `BitwiseSwitch`, it is preserved untouched,
and `+0x25` bit 7 (`P0605`) carries a note on those 22 layouts stating that
clearing `+0x25` bit 7 alone does not disable periodic checksum verification.
