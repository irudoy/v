# 1EK7A diagnostic descriptor variants

Thirteen JK08A editor records have a unique corresponding monitor in 1EK7A
whose twelve-byte descriptor matches the group, sub-index, monitor class, and
packed DTC code while differing only in descriptor byte 8 calibration-policy
bits (`0x04` and/or `0x10`). `tools/mapkit/dtc_projection.py` masks those
policy bits (`BYTE8_POLICY_MASK = 0x14`) when indexing and matching target
descriptors, so all thirteen primary indices project uniquely onto 1EK7A (and
its exact-layout siblings `1PN5A`, `1PN5B`, `1PP9A`) alongside the exact-byte
descriptors for 39 projected records and zero unresolved packed codes. The
target record and attribute addresses come directly from the stock descriptor
and attribute-pointer tables.

```bash
uv run python tools/mapkit/dtc_projection.py 1EK7A --check
```

The 1EK7A monitors pass every matching primary index below to the stock
diagnostic dispatcher at `0x000C7990`. A repeated packed code can also
identify a separate monitor record with a distinct group or sub-index; none of
those secondary records collide with the masked match key. Each target index
in the matrix has its own attribute cell with stock value `0x00A0`.

| DTC | JK08A index | 1EK7A matching index | Other 1EK7A indices | Byte 8, JK08A to 1EK7A | Call to `0x000C7990` |
| --- | ---: | ---: | --- | --- | --- |
| P0420 | 17 | 17 | | `10` to `14` | `0x00107EF6`, `0x001091BC` |
| P0430 | 18 | 18 | | `10` to `14` | `0x00107FBE`, `0x0010910C` |
| P0443 | 46 | 48 | 24 | `00` to `10` | `0x00114602` |
| P0455 | 48 | 50 | | `10` to `14` | `0x0011D402` |
| P0139 | 167 | 162 | 319 | `10` to `14` | `0x000DA2D2` |
| P0159 | 168 | 163 | 320 | `10` to `14` | `0x000DA2E2` |
| P0138 | 169 | 164 | 168 | `10` to `14` | `0x000DA5F6` |
| P0158 | 170 | 165 | 169 | `10` to `14` | `0x000DA60C` |
| P0137 | 171 | 166 | | `10` to `14` | `0x000DA446` |
| P0157 | 172 | 167 | | `10` to `14` | `0x000DA4B6` |
| P0441 | 214 | 203 | | `00` to `04` | `0x00114738` |
| P0456 | 216 | 205 | 218 | `10` to `14` | `0x0011D862` |
| P0442 | 218 | 207 | | `10` to `14` | `0x0011D166` |

The alternate P0443 monitor passes index 24 at `0x00116382`. The rear O2
secondary path reports index 168 at `0x000DA920` for bank 1. The coordinator
inlines the bank-2 path and reports index 169 at `0x000D8640`. The matching
rear O2 records use a separate dispatcher at `0x000DA182`.

The group-87 monitor at `0x000DBBDA` passes indices 319 and 320 at
`0x000DC366` and `0x000DC354`. The stock group byte `0x00` leaves both bank
enables clear. The [rear oxygen specification](SH7059.rear-o2.md) traces the
per-bank gates. The queue insertion routine `0x00104AF8` compares packed
codes when it checks for a duplicate, so the existing queue index matters
when two records share the same code.

The alternate P0456 monitor passes index 218 at `0x00120646`. The first
delegation from `0x000C7990` to `0x000DEB60` retains index 218 on the stock
image because bit 6 of `ROM8[0x88F6]` is clear (`0x34`). With that configuration
bit set, the dispatcher can instead delegate index 50, 205, or 207 according
to the current runtime record flags.

## Byte-8 bit semantics

Firmware inspection on `JK08A` (`7mfk`) and `1EK7A` (`1ek7a`) establishes the
two masked calibration-policy bits and separates them from the monitor-class
bits that remain exact-matched:

- Bit 2 (`0x04`): Mode 0A 8-slot Permanent DTC queue clearing policy
  (`1EK7A` `0x00104B9E` at `0x00104C46`, and `0x00105432` at `0x00105472`).
  In `1EK7A`, this descriptor bit encodes the per-DTC exception set that
  `1ME3B` stores in its 30-entry `uint32` table at `0x000250D8` (the first 18
  entries match the 18 `byte8 & 0x04` descriptors in `1EK7A`).
- Bit 4 (`0x10`): non-continuous monitor-completion-gated healing policy
  (`JK08A` `0x0007D3A2` at `0x0007D628` and `0x0007D724` at `0x0007D796`;
  `1EK7A` `0x000C6AC6` at `0x000C6FA2` with mask `0xD0`, and `0x000C723C` at
  `0x000C72B8`).
- Preserved bits: bit 7 (`0x80`, fuel system), bit 6 (`0x40`, misfire), bit 5
  (`0x20`), and bits `0x01`/`0x02`/`0x08` remain exact-matched in
  `_match_key`. Canonical evidence validation on `JK08A` checks all twelve raw
  descriptor bytes unmodified.

## Effects of the editor operation

For every projected DTC record, `tools/mapkit/definition_model.py` reads the target
image's actual stock twelve-byte descriptor and two-byte attribute word for
the `Enabled (Stock)` state, preserving the target calibration's stock byte-8
policy bits. The `Disabled` state clears the twelve-byte descriptor and sets
the attribute word to `0x0000`. The following effects follow directly from the
1EK7A code when a reader reaches a disabled record:

- `0x000E2E8E` gates Permanent DTC enqueue (`0x00104AF8`) on attribute bit 7
  (`0x0080`) at all 7 call sites. Setting the attribute to `0x0000` prevents
  the DTC from entering the Mode 0A Permanent DTC queue, so clearing descriptor
  byte 8 bit 2 (`0x04`) in `0x00104B9E` (`0x00104C46`/`0x00104C48`) has no
  active queue entry to remove via `0x00104978`.
- `0x000C72BA` tests descriptor byte 8 with mask `0xD0` while walking the
  first 51 runtime records, including both P0443 indices, and record walks in
  `0x000C723C` and `0x000C6AC6` (`0x000C6FA2`) consume the same mask. Clearing
  bit 4 (`0x10`) selects the non-gated healing branch for a disabled record.
- `0x00040384` and `0x0004142C` gate packed-code publication on attribute
  bit 7 (`0x0080`) and the corresponding runtime state. Clearing the attribute
  removes permission to publish via those paths. The delegated routine at
  `0x000DEB60` sets runtime record byte 1 bit 7 before reading the attribute.
- `0x000DECE2` tests attribute bit 5 during a scan of the complete pointer
  table. The scan clears runtime record byte 1 bit 7 only for attributes
  with that bit set. Changing `0x00A0` to `0x0000` skips this clearing path.

Because byte-8 bits `0x04` and `0x10` encode calibration policy rather than
monitor identity, `tools/mapkit/dtc_projection.py` projects every record with
a unique match under `BYTE8_POLICY_MASK = 0x14` and omits any record with zero
or multiple masked matches.
