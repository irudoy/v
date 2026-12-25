# Memgraph projection and ingestion

Memgraph is a reproducible query index over tracked firmware, annotation, and
diagnostic evidence. It is not a handwritten authority. A complete ingest may
replace graph-owned nodes and relationships; durable claims must therefore live
in `kb/` entity files, tracked registries, assembly, or narrow specifications.

## Service

The primary knowledge API runs Memgraph MAGE for the current working tree:

```bash
uv run kb instance up
uv run kb sync
uv run kb instance down
```

The main working tree uses `bolt://127.0.0.1:7687` with empty local authentication.
Linked working trees use the instance and port selected by `kb instance`.
The port comes from `[instances].ports` in `../kb/config.toml`, with an
exclusive upper bound, and is recorded in that tree's `.kb/instance.toml`.
The main Compose instance also publishes Lab at `http://127.0.0.1:3100` and
the log-stream port. Linked working-tree instances publish their Bolt port.
The service and port index is in [`../README.md`](../README.md#local-services-and-ports).

`kb instance` invokes Docker through the caller's daemon selection. The local
macOS deployment uses the `desktop-linux` context; Linux can use its configured
Docker daemon without a context of that name. Keep instance management on the
same daemon. The GNU firmware gate has a separate fixed `default` context,
described in [`../sh_elf_run/README.md`](../sh_elf_run/README.md#run-the-patch-gate).

Persistent snapshots and WAL live in the gitignored `tools/memgraph/data/`
bind mount. Do not edit or replace this directory during normal ingestion.

## Input ownership

| Layer | Tracked inputs | Loader owner |
|---|---|---|
| Firmware structure (L0) | `l0/<layout>/` normalized exports (`funcs.csv`, `calls.csv`, `xrefs.csv`, `function_ranges.csv`) | `kb` compiler (`kb sync`) |
| Census maps, axes, and interpolators | `kb/` `[interp]` / manual `tbl` entries, `l0/<layout>/accessors.<kernel>.csv`, and stock ROM images | `kb.census_graph` (`kb sync`) |
| Meanings, symbols, links, architecture | `kb/` entity files, `rom-images/homology.toml`, `rom-images/roms.csv` | `kb` compiler (`kb sync`) |
| Native diagnostic bindings | `[[diagnostic]]` tables on `kb/` meanings | `kb._graph_external` (`kb sync`) |
| Global diagnostic corpus | `refs/diagnostics/` projections and source manifests | `kb.diagnostics_graph` (`kb sync`; CLI wrapper `ingest_diagnostics.py`) |
| Vendor vocabulary | `refs/vendor/` projections | `kb.vendor_graph` (`kb sync`; CLI wrapper `load_vendor.py`) |

`tools/rom_sources.py` resolves exact-code ROM inheritance, image hashes,
code-equality ranges, the layout whose L0 holds a ROM's code, and curated
function names.

## Diagnostic corpus

Validate all tracked diagnostic source packs without changing the graph:

```bash
uv run python -m tools.memgraph.ingest_diagnostics --dry-run
```

`uv run kb sync` refreshes the diagnostic corpus, native `:Kb:DiagnosticBinding`
nodes, and vendor vocabulary under the primary writer lock, tracking exact input
digests on `:Kb:LayerState` so unchanged external layers skip reload during
incremental syncs. `uv run kb sync --full` reconstructs every layer from scratch.
The source-preserving extraction and query contract is in
`../diagnostics/README.md`.

## Read-only agent access

The `kb` MCP server checks freshness before answering queries. Downstream
consumers (`tools/mapkit/`, `tools/romviz/`, `tools/diagnostics/`,
`tools/diagnostic_context.py`) read the graph through `kb.api` (`kb.api.read_session`,
`kb.api.calibration_facts`, `kb.api.atlas_snapshot`, `kb.api.map_diagnostic_bindings`),
which holds the primary lock, checks the fingerprint, rejects mutation clauses
and write procedures, and rolls back its read transaction. Schema discovery
requires the compose option `--schema-info-enabled=true`, which is already set.

Queries intended for repeatable review belong in `queries.cypher` or
`diagnostics_queries.cypher`. Ad hoc read-only queries may inspect the same
projection but do not create durable facts.

## Backup

`backup.py` reads the gitignored `backup.local.toml`; use
`backup.example.toml` as its schema. It validates an SMB mount, obtains a
project lock, creates a gzip-compressed `DUMP DATABASE` and native snapshot,
writes a manifest and SHA-256 files directly to temporary NAS paths, validates
the bundle, and publishes it atomically.

After a task changes graph data or schema, check the interval:

```bash
python3 -m tools.memgraph.backup --status
```

If `due=true`, create one interval-controlled backup:

```bash
python3 -m tools.memgraph.backup --if-due
```

Use `--force` only for an explicit immediate-backup request. Forced mode
bypasses the local and remote 24-hour interval checks but not locking, mount
validation, dump validation, hashes, or atomic publication. Source-only and
documentation-only tasks do not trigger the automatic check.

## Recovery boundary

Compose enables WAL and snapshot recovery at startup. If startup reports a
missing RocksDB `.ldb` only under metadata directories such as `settings`,
`auth`, `databases/.durability`, or `telemetry`, stop the service and preserve
the exact failing directory under a timestamped sibling name before restart.
Do not move or delete `snapshots/` or `wal/`. Confirm `RETURN 1` over Bolt and a
stable container restart count before running any loader.

## Tests

Memgraph domain and loader tests do not require a running database:

```bash
uv run pytest -q tools/memgraph/tests
```
