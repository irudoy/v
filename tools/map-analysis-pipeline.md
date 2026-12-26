# Map analysis pipeline

This guide summarizes the reproducible path from exact stock Hitachi SH7058 /
SH7059 ROMs to reviewed firmware semantics in `kb/`, the rebuildable Memgraph
query index, editor definitions in `defs/rom-defs/`, and the interactive ROM
atlas in `tools/romviz/`.

Memgraph is a rebuildable derived index, never the durable authority for a
claim. Ground truth lives in exact stock ROM bytes, normalized L0 exports in
`l0/<layout>/`, and native knowledge files in `kb/`.

## Data flow

```text
stock ROM (rom-images/) + Ghidra headless scripts (tools/ghidra/)
  -> normalized L0 structure & accessor census (l0/<layout>/)
  -> native semantic model (kb/{fn,ram,reg,tbl,axis,const,dtc,did,hook,signal,field,feature,stage,block,endpoint,chain}/)
  -> Memgraph graph compilation & validation (uv run kb sync && uv run kb check)
  -> projections (uv run kb project)
  -> sharded JSON editor definitions (defs/rom-defs/) & ROM atlas (tools/romviz/)
```

## Authoritative owners

| Layer | Owner | Contract |
| --- | --- | --- |
| Stock images & digests | `rom-images/roms.csv` | Exact SHA-256 locks and active/parked stages |
| Families & layouts | `rom-images/homology.toml` | Exact-code inheritance ranges and per-family layouts |
| ROM identities & supersessions | `defs/rom-identities.toml`, `defs/rom-supersessions.toml` | Target metadata and single-hop factory upgrade paths |
| Disassembly structure & census | `l0/<layout>/` | Normalized Ghidra functions, calls, xrefs, tokens, and interpolation accessor censuses |
| Firmware semantics & architecture | `kb/` | Meanings, per-layout symbols, links, evidence, statuses, stages, blocks, endpoints, chains, and feature targets |
| External diagnostic corpora | `refs/diagnostics/` | Source-preserving ESM, ROM DTC, and public logger/ecudocs datasets |
| Vendor vocabulary | `refs/vendor/` | Address-free EcuTek/UpRev catalog and anchor facts |
| Hardware records | `patches/hardware-results.toml` | Bench and vehicle qualification evidence |

The full schema, confidence ladder (`pattern`, `candidate`, `code`, `silicon`),
write commands (`kb apply`, `kb new`, `kb bind`, `kb link`, `kb set`), checks,
and projection rules are specified in [`kb/SPEC.md`](kb/SPEC.md) and
[`kb/contracts.toml`](kb/contracts.toml).

## Subsystem contracts

- **Headless Ghidra export & accessor census:** [`ghidra/README.md`](ghidra/README.md)
- **Native KB model, CLI, MCP, and checks:** [`kb/README.md`](kb/README.md), [`kb/SPEC.md`](kb/SPEC.md)
- **Memgraph container, backup, and read-only queries:** [`memgraph/README.md`](memgraph/README.md)
- **Editor definition generator (`defs/rom-defs/`):** [`mapkit/README.md`](mapkit/README.md)
- **Diagnostic corpora & SID `0x22` inventory:** [`diagnostics/README.md`](diagnostics/README.md)
- **Interactive ROM atlas:** [`romviz/README.md`](romviz/README.md)
- **SH-2E patch execution gate:** [`sh_elf_run/README.md`](sh_elf_run/README.md)

## Standard workflow

1. Inspect existing symbols, gaps, and candidates with `uv run kb brief`,
   `uv run kb show <ref>`, `uv run kb at <layout>:<addr>`, `uv run kb code <ref>`,
   and `uv run kb suggest <ref> --layout <layout>`.
2. Record verified claims, links, and statuses through `uv run kb apply` (or
   individual `kb` write commands), never by editing generated projections or
   mutating Memgraph directly.
3. Regenerate KB-managed projections (`uv run kb project`), sharded editor
   definitions (`make defs-generate`), and validate the full workspace with
   `make check` and `make test`.
