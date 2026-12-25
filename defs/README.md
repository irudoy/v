# ECU definition sources and projections

`defs/` contains the project-native [`nulz`](https://github.com/nulz-org/studio)
(`nulz.vq`) sharded definition pack (`rom-defs/`) and its configuration. Machine-readable
ledgers and cross-ROM correspondences live under [registries/](registries/);
subsystem mechanism specifications live under [analysis/](analysis/).

## Authority model

CSV files and technical TOML registries in this table live under `registries/`.
Editor outputs and top-level configuration files live directly in `defs/`.

| File | Responsibility | Edit directly |
|---|---|---|
| `*.interp.csv` | Per-layout interpolation entries and recovered geometry | no, `kb` projection |
| `JK08A-*.interp-correspondence.csv` | Reviewed cross-family interpolation wrapper pairs and explicit source-only contracts | no, `kb` projection |
| `1ND0A-1ME3B.census-correspondence.csv`, `1ME3B-1EK7A.census-correspondence.csv` | Table-level accessor census homology | no, regenerate |
| `JK08A.{findings,axes,funcs,vars}.csv` | Canonical `7mfk` map, axis, function, and RAM/peripheral semantics | no, `kb` projection |
| `JK08A.diagnostic-bindings.csv` | Reviewed firmware-to-diagnostic claims | no, `kb` projection |
| `JK08A.tuning-signals.toml` | Tuning-observation coverage and gaps | no, `kb` projection |
| `JK08A.architecture.toml` | Functional stages, blocks, endpoints, and calculation chains | no, `kb` projection |
| `JK08A.dtc.csv` | Canonical `7mfk` DTC descriptor and attribute edit ranges | no, `kb` projection |
| `<ROM>.dtc.csv` (relocated targets) | Relocated DTC edit ranges read from each target image | no, regenerate |
| `JK08A.overrides.toml` | Editor presentation, visibility, categories, views, switches, and checksum declarations | no, `kb` projection |
| `calibrator-descriptions.toml` | Calibrator-oriented table, parameter, switch, and axis descriptions | yes |
| `rom-identities.toml` | Target-specific ROM identity metadata | yes |
| `rom-supersessions.toml` | Single-hop factory ROM supersessions (`source -> target`) and bootloader allowlists | yes |
| `definition-projections.toml` | SHA-bound relocated definition targets, capability gates, switches, and evidence | no, `kb` projection |
| `JK08A-*.definition-addresses.csv` | Reviewed source-to-target map and axis addresses | no, `kb` projection |
| `vq37-native-fuel-cut.toml` | Target-native VQ37 fuel-cut coordinator, state-machine, cap, curve, and RAM bindings | no, `kb` projection |
| `vq37-native-tables.toml` | Target-native VQ37 calibration tables, axes, accessor bindings, and absent roles | no, `kb` projection |
| `JK08A.maps.csv` | Catalog ledger projected from Memgraph | no, regenerate |
| `rom-defs/` | Project-native sharded multi-ROM definition pack (`index.json`, `<layout>.romdef.json`, `supersessions.romdef.json`) for `nulz` (`nulz.vq`) | no, regenerate |

The exact stock ROM supplies every map and axis value during ingestion;
handwritten files must not duplicate image values. `tools/kb/projections.toml`
declares the generator and consistency check for every generated file. Use
`uv run kb` to inspect or update `kb`-owned facts and `uv run kb project` to
regenerate their projections.

## Canonical exact-code layer

Exact-code families are declared in `../rom-images/homology.toml`
(`kind = "exact-code"`, `same_address_inheritance = true`, `exact_ranges`) and
verified against image hashes in `../rom-images/roms.csv`. `JK08A` is the
canonical live annotation and presentation source for the `7MFKAVN86` family
(`JK00A`, `JK03A`, `JK03B`, `JK08A`). Inherited siblings retain their own stock
images, identities, and value measurements without copying semantic CSV or
presentation files.

See `../tools/map-analysis-pipeline.md` and `../tools/memgraph/README.md` for
the full ingest and validation contract.

## Cross-family correspondence

Non-inheriting families carry independent calibration layouts and cannot reuse
`JK08A` addresses directly:

- **Interpolation registries and correspondences (`*.interp.csv`,
  `JK08A-*.interp-correspondence.csv`):** projections of `fn` meanings with
  `[interp]` in `kb/fn/`. Split-wrapper libraries (SH7058 and SH7059 `1ND`)
  pair wrappers with `JK08A` contracts by reviewed library code and geometry;
  source-only contracts remain explicitly `unsupported`. Fused-leaf libraries
  (`1ME3B`, `1EK7A`, and derived SH7059 layouts) fuse wrapper, kernel, and axis
  search into one leaf per access, so pairing is recorded per map and axis in
  their definition-address correspondences.
- **Definition projections (`definition-projections.toml`,
  `JK08A-*.definition-addresses.csv`):** projections of `kb/feature/definitions.toml`
  and `tbl`/`axis` meanings. Every target is SHA-bound to its stock image; each
  visible source map and required axis is either relocated with reviewed
  evidence or recorded explicitly as `unsupported`.
- **Census and structural matching (`tools/rom_correspondence.py`,
  `tools/census_homology.py`):** produce deterministic candidate pairings from
  L0 function signatures, call ordinals, and accessor censuses. Candidates do
  not establish semantics on their own; promoted target claims stay in `kb`.
- **Target-native registries (`vq37-native-tables.toml`,
  `vq37-native-fuel-cut.toml`):** projections of target-only calibration tables,
  axes, VVEL surfaces, executed mode-selected ignition surfaces, and native
  fuel-cut state machines that have no `JK08A` counterpart. Tables may declare
  a contiguous bit `mask` or `constant_content = true` (explicitly allowing an
  all-`0xFF` stock block rather than rejecting it as erased flash).

Per-layout addresses, accessor sites, and layout comparisons belong in `kb`
(`uv run kb where <ref>`, `uv run kb show <ref>`) and subsystem specifications
under [analysis/](analysis/), not in this README.

## Functional architecture

`registries/JK08A.architecture.toml` is a `kb` projection of stages, blocks,
endpoints, and calculation chains over the reviewed ledgers.
`tools/romviz/architecture.py check` (run by `make check`) requires every
reviewed function to sit in one block, every non-`dead` code-confidence map to
reach a block, and every chain step to bind to recorded ledger or specification
relations.

## Evidence specifications

Mechanism specifications and claim manifests live under [analysis/](analysis/),
grouped by subsystem (`calibration/`, `can/`, `diagnostics/`, `fuel/`,
`ignition/`, `limits/`, `throttle/`, `valve-timing/`, `arithmetic/`, etc.).
Run `uv run kb coverage` for current research coverage by ROM image and
subsystem.

These documents explain complete relationships and safety boundaries; addressed
facts and evidence stay in `kb` and the generated registries.

## Generated definitions

`tools/mapkit/definition_model.py` resolves each registered ROM through either
exact-code inheritance (`../rom-images/homology.toml`) or a SHA-bound relocated
definition projection (`definition-projections.toml`), combining the Memgraph
projection, DTC manifest, `JK08A.overrides.toml`, `rom-identities.toml`, stock
image bytes, and patch layout manifests into a validated `TargetDefinitionModel`.
`tools/mapkit/build_rom_defs.py` writes every registered model into
`defs/rom-defs/` (with `index.json`, per-layout `<layout>.romdef.json` shards,
`supersessions.romdef.json`, `1D` scalar parameters, synchronized mirrors,
atomic multi-segment DTC switches, and single-hop `inherits_tables_from`
deduplication across exact-code siblings):

```bash
make defs-generate
```

The generator validates ROM identity, hashes, map geometry, scaling,
visibility, DTC stock bytes, writable extents (`tools/mapkit/editor_ranges.py`),
and every enabled target capability (`checksum`, `map_switching`,
`rolling_launch`, `rotational_idle`, `live_tuning`). Presentation text uses the
`{target_rom}` token where a target label is needed; source labels and evidence
filenames are never rewritten. A definition-only target remains ineligible for
flashing until it also passes the builder and checksum gates in
`../patches/rom-builder.md`.

## DTC controls

`registries/JK08A.dtc.csv` carries exact twelve-byte descriptor, four-byte
attribute pointer, and two-byte stock attribute `rom-bytes` evidence verified by
`kb check --only image-bytes` across `7mfk` images. Each image's own pointer
table locates its attribute addresses directly, so `tools/mapkit/dtc_projection.py`
reads target bindings straight from the target binary and matches canonical
records uniquely after masking the descriptor byte-8 calibration-policy bits
(`BYTE8_POLICY_MASK = 0x14`: Mode 0A permanent-queue clearing and
monitor-completion-gated healing).

`defs/rom-defs/` exposes atomic multi-segment switches covering both
descriptor and attribute storage for each record (distinct paths with duplicate
public codes stay separate; there is no implicit all-DTC switch). A descriptor
and its attribute reach different readers of the same record index, so neither
switch covers the readers of the other: in canonical `7mfk` code (`JK08A`),
`FUN_0003614C` and `FUN_00036E2C` publish a record's code only while its
attribute has bit 7 (`0x80`) set together with bit 2 or bit 3 of byte 2 of its
runtime state at `0xFFFF5718 + 3*index`, whereas `FUN_00032C7C`,
`FUN_0007FD10`, and `FUN_00098A18` select records by runtime state and read the
descriptor without the attribute (`FUN_0008C366` walks the attribute pointer
table at `0x1A14C` and clears stored-fault byte 1 bit 7 via `FUN_0008C348`
where attribute bit 5 `0x20` is set).

Definition-controlled data switches (rather than instruction patches) are
documented beside the patch specs:
- Developer Immobilizer flag: `../patches/immo-off-developer-flag.md`
- Cruise Control Switch: `../patches/cruise-control-switch.md`

## Verification

```bash
uv run pytest -q tools/mapkit/tests tools/memgraph/tests
```

Regenerating `defs/rom-defs/` requires a synced Memgraph projection
(`uv run kb sync`). Use `uv run python -m tools.mapkit.build_rom_defs --check`
to verify the tracked pack matches current sources without rewriting it.
