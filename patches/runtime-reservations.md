# Exact-family runtime ownership and growth reserves

`jk08a-runtime-reservations.toml` is the canonical cross-runtime ownership
ledger for Map Switching, Rolling Launch, custom CAN telemetry, Rotational
Idle, and Live Tuning in the exact JK00A/JK03A/JK03B/JK08A family. The
corresponding validator is `jk08a_runtime_reservations.py`; the unified ROM
builder loads it before composing an image.

Each runtime layout remains authoritative for its active code, hooks, tables,
configuration, and RAM records. The shared ledger adds two guarantees that an
individual layout cannot provide:

- active RAM records from different runtimes do not overlap;
- every runtime has an exclusive, erased ROM and RAM reserve for future schema
  revisions.

## Current allocation

| Runtime | Active RAM | Future RAM | Future ROM |
| --- | ---: | ---: | ---: |
| Map Switching | `0xFFFF5D00..0xFFFF5D3C`, `0xFFFF6000..0xFFFF6060` | `0xFFFF6060..0xFFFF6100` | `0x000D6D80..0x000D6E20`, `0x000D7A00..0x000D8000` |
| Rolling Launch | `0xFFFF5D40..0xFFFF5D6C`, `0xFFFF6100..0xFFFF6120`, `0xFFFF6120..0xFFFF6140` | `0xFFFF6140..0xFFFF6200` | `0x000D9EC0..0x000DA000` |
| CAN telemetry | `0xFFFF5E00..0xFFFF5FA0` | `0xFFFF5FA0..0xFFFF6000` | `0x000D5400..0x000D6000` |
| Rotational Idle | `0xFFFF6200..0xFFFF6240` | `0xFFFF6240..0xFFFF6280` | `0x000D8D00..0x000D9000` |
| Live Tuning | `0xFFFF6280..0xFFFF6FC0` | `0xFFFF6FC0..0xFFFF7000` | `0x000DC000..0x000DC400` |

A runtime may own several disjoint spans. Unassigned gaps remain unowned and
are not silently available to a patch. `patches/jk08a_runtime_reservations.py`
prints the active RAM, future RAM, and future ROM totals.

Live Tuning claims `0x000DA000..0x000DC400` (`0x000DA000..0x000DC000` active
code, `LTCF v1` configuration, and scalar descriptor table;
`0x000DC000..0x000DC400` exclusive erased `future_rom`) and
`0xFFFF6280..0xFFFF7000` (`3,392 B` active RAM spanning control state, scalar
shadow block, redirect table and metadata, staging buffer, and the `3,008 B`
dynamic pool, plus `64 B` exclusive `future_ram` at `0xFFFF6FC0..0xFFFF7000`).

CAN telemetry v3 uses the active RAM allocation `[0xFFFF5E00..0xFFFF5FA0)` for
its Multi-ID staggered frame buffers (`0x6F0..0x6F8`), state/event/knock-latch
records, and Dynamic Watch (`0x6F9`) slot configuration. Its pointer table and
`CTCF` v3 configuration live in the CAN telemetry ROM span declared in
`can_telemetry/can-telemetry-layout.toml`, while the adjacent `future_rom`
(`[0x000D5400..0x000D6000)`) and `future_ram` (`[0xFFFF5FA0..0xFFFF6000)`)
reserves remain erased and outside the active write set.

The original Map Switching `claimed_rom` interval is a compatibility envelope
used by its historical layout checks. It includes gaps and overlaps later
layer addresses, so it is not an exclusive ownership claim. Cross-runtime
validation uses the exact composition write sets instead. Every future ROM
reserve must be inside an audited free region, outside all exact write sets and
checksum fields, and erased in the complete current composition.

Changing a reserve requires updating the ledger and the owning runtime layout
when that layout exposes the same boundary. Consuming reserved bytes requires
a new schema version, a narrowed active write-set update, and the applicable
static and executable verification gates.
