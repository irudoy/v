# VQ HR ECU Tuning - agent rules

Reverse-engineering and firmware verification for Hitachi CAN ECUs (VQ25HR,
VQ35HR, VQ37VHR on Renesas SH7058/SH7059 SH-2E). Active target: owned
`23710-JK08A` ECU (V36 Skyline 250GT).

- If `AGENTS.local.md` exists in the repository root, read and apply it as
  machine-local rules alongside this file (re-read it after context compaction).

## Workspace boundary

- Repository artifacts, docs, comments, commit messages, and generated text are
  technical and in English.
- Private and human-readable Russian project knowledge lives in the Obsidian
  vault at `~/Library/Mobile Documents/iCloud~md~obsidian/Documents/Vault/Electronics/VQ HR ECU Tuning`
  (entry point: `VQ HR ECU Tuning`). Never mention the vault or its path
  anywhere else in public repository content.
- Use the vault strictly for: (1) private data, (2) owner vehicle state,
  flashed images, diagnostics, and checklists, (3) concise current overviews
  and decisions. Replace outdated text in place; never write chronological
  logs, commit digests, pytest/CI logs or timings, KB migration notes,
  address-level dumps, or duplicates of GitHub issues or repo specs.
- Track stock ROMs, evidence, assembly, patch mechanisms, definitions,
  generators, and verification in Git. Never commit tuned images, per-image
  profiles/recipes, active tune identities, logs, or generated test outputs.

## Evidence and safety

- Ground truth is in the silicon; graph structure is not semantics. Treat
  Memgraph as a reproducible derived index; durable claims belong in tracked
  CSV, TOML, assembly, or narrow specs.
- Verify hardware-affecting claims with CONSULT-III Plus live data or a bench
  before flashing; validate final behavior in the engine when applicable.
- Every patch changing executable instructions must extend and pass
  `tools/sh-elf-run/`, binding exact ROM instruction bytes to an independently
  assembled/reconstructed SH-2E fixture across all changed entries, branch
  outcomes, delay slots, call/return paths, and boundaries. Document
  simulator-only relocations and stubs without altering tested bytes. Any
  simulator limitation blocks hardware testing until equivalent coverage
  exists. Software gates complement static audit and hardware validation,
  never replace either.

## Work approach

- Scope work as small scenario-sized packages (one subsystem, not one table,
  field, or address), stating the user scenario and capability/knowledge
  changed. Survey the full subsystem first, then write, project, test, review,
  and commit once; leave items needing separate reasoning unresolved inside the
  package.
- Run affected tests immediately (no deferred acceptance after source-only
  prep). Run full verification before track closure and `make preflash` before
  flashing.
- Stop and ask the user if a package doubles estimated size or active time, or
  changes direction.
- Knowledge representation transfer and documented unresolved reconciliations
  are accepted. Do not create executable proofs of stock code unless a named
  patch obligation or calibration decision requires one and the user agrees.
- Use the `kb` CLI directly for ordinary reads. Do not create one-off duplicate
  runners. Never use `caffeinate` or alter system sleep settings.
- Keep issues and planning notes focused on results, decisions, and open
  questions; keep receipts, hashes, exit codes, and timings in local results
  and Git.

## Gates and commits

- Gates (`make help` lists all targets): `make check`, `make test`,
  `make test-changed`, `make test-full`, `make verify-firmware`, `make verify`.
  Changes to instruction bytes, address profiles, or runtime allocation require
  `make verify` for acceptance; full checks also run before track closure.
  Local commits record source state, not acceptance.
- Before flashing, `make preflash INPUT=<image> ROM=<ROM>` (or `make flash-kit`)
  qualifies the image via byte-identical rebuild, clean tracked firmware paths
  (`patches/`, `tools/sh-elf-run/`, `rom-images/`), and a green `Verify` CI run
  covering the latest firmware commit (`--local-gates` is opt-in; CI `Verify`
  runs on every push to `master` except exclusions in `README.md`).
- Keep machine facts in TOML/CSV owners (no hardcoded counts in prose; one
  generator and one consistency check per generated section; never parse prose
  to recover machine facts).
- Test hygiene:
  - Assert structural invariants, contracts, and exact affected entries (no
    hardcoded repo-wide counts or prose wording outside generator tests).
  - Do not duplicate `make check`/`kb check` gates or add unreferenced
    byte-flip mutation matrices in `tools/kb/tests/`.
  - In `tools/kb/tests/`, pass `subjects=...` to `levels.check` and
    `checks.homology` against the real KB model and reuse `conftest.py`
    session fixtures.
  - Mark tests with `@pytest.mark.graph`, `@pytest.mark.hardware_record`, and
    `@pytest.mark.slow` (when exceeding `fast_test_budget` in `pyproject.toml`).
  - Prefer targeted edge cases over redundant Cartesian `parametrize` matrices.
- Reviews adding functions, maps, or calculations update
  `defs/registries/JK08A.architecture.toml` in the same commit
  (`tools/romviz/architecture.py suggest|check`; enforced by `make check`).
- `VQ CAN Telemetry` (`tools/can_dashboard/`) follows SemVer owned by
  `tools/can_dashboard/__init__.py` (`__version__`) and `tools/README.md`:
  bump `__version__` and update `tools/README.md` in the same commit for every
  release-bound change (`MAJOR` incompatible contracts, `MINOR` features,
  `PATCH` fixes/perf/refactors).
- Commit coherent single-subsystem changes locally on `master` without waiting
  (explain cross-subsystem exceptions in the body; leave unrelated/other-session
  changes unstaged). Use Conventional Commits (`type(scope): concise
  present-tense English description`, details in body after blank line; no `!`,
  `BREAKING CHANGE`, or agent/tool/model/session attribution).

## Issues

- Track unfixed problems and planned work as GitHub issues in `irudoy/vhrev`
  (English, no vault mentions). Search open issues first and extend matches
  instead of duplicating.
- State observed behavior, relevant paths, impact, proposed fix, and checkable
  acceptance criteria. Assign type (`Bug`/`Task`/`Feature`), `area:` and
  `priority:` labels, and attach as sub-issue of the track `epic`.
- Read open subsystem issues before changing a subsystem; update criteria and
  close resolved (or not-planned) issues with the resolving commit.

## Authorized project operations

Permitted without separate confirmation:
- Tracked Memgraph loaders and migrations when required by the task (no ad hoc
  durable graph mutations).
- Tracked Memgraph SMB/NAS backups (`tools/memgraph/README.md`): check backup
  interval only after graph data/schema changes and run when due (force only on
  explicit request).
- `irudoy/vhrev` issue management under the Issues section.
- Pushing reviewed local commits on `master` to `origin` (force push, history
  rewrites, and other remote branches/tags require confirmation).

## Working conventions

- Read `README.md` and the narrow README beside the subsystem being changed.
- Preserve user changes and unrelated dirty worktree content.
- Generated JSON/XML definitions, ledgers, and projections are outputs; edit
  their declared sources and regenerate. Keep text declarative and current.
- For SID `0x22` DIDs, scaling, units, bitfields, DTC texts, Active Tests /
  Work Supports, and `.dat` repro chains: query CONSULT-III Plus KB with
  `uv run python tools/consult_kb.py` (`--family 1`, gasoline `--ev 147`/`762`/
  `516` for VQ HR; pair with ROM bitmasks and `l0` accessors; see
  `tools/README.md`).
- For ICE/EFI physics, calibration theory, control coupling, and OEM
  cross-checks: consult `engine-calibration-kb` MCP and pair with target ROM
  bytes and `kb` evidence.

<!-- kb:begin -->

## Knowledge access

Generated by `uv run kb project AGENTS.md#kb` from `tools/kb/contracts.toml` and
`tools/kb/bench.toml`.

- Start with `uv run kb brief`: the graph, the layouts, the owners,
  and the open gaps. `uv run kb` answers what the repository knows
  about the symbols, meanings, links, statuses, and evidence of every
  layout, and the MCP server `kb` serves the same read commands as the
  tools `kb_<command>`. Ask `kb` before searching the registries or reading
  `l0/`.
- The access guard `tools/kb/hook.py` denies reading, searching, and editing
  `kb/` and `l0/`, reading the guarded projections, and editing the files
  that `tools/kb/projections.toml` registers as generated; its reason names
  the command to use. `uv run kb guard off --session <id>` disables it
  for one root session; `on` enables it and `status` shows its saved override.
  `KB_GUARD=off` in the hook environment is the fallback without an override.
- The table below names the current owner of each fact. Change a fact in
  its owner, then regenerate its projections.

| Question | Command |
|---|---|
| What is at an address of another layout | `uv run kb at jk00d:ffff1034` |
| Where a meaning is on every layout | `uv run kb where normalized_load/ram` |
| What depends on a table | `uv run kb impact 7mfk:0000a4aa` |
| How coolant temperature reaches the intake-cam target | `uv run kb path 7mfk:ffff1079 7mfk:ffff2326` |
| Which telemetry sources lack a symbol on a layout | `uv run kb gaps --feature can_telemetry --layout 1me3b` |
| Candidates for a producer on another family | `uv run kb suggest 7mfk:0008bff0 --layout jk78c` |
| Find entities by words | `uv run kb find knock threshold` |
| The code of a function | `uv run kb code jk78c:000564a4` |
| The history of a symbol through its corrections | `uv run kb log apc_output` |
| The state of the knowledge base | `uv run kb brief` |
| Why telemetry fields are unavailable on a layout | `uv run kb gaps --feature can_telemetry --layout jk78c` |
| The block and chain steps of a function | `uv run kb show 7mfk:0003deec` |
| The reviewed function facts of a JK08A ledger address | `uv run kb show 7mfk:0003c3ac` |

| Registry | Facts | Owner |
|---|---|---|
| `rom-images/roms.csv` | Images and digests | itself |
| `rom-images/homology.toml` | Families, relationships and layouts | itself |
| `defs/rom-identities.toml`, `defs/rom-inheritance.toml` | Image identities and definition inheritance | themselves |
| Ghidra export directories | Code structure | `l0/<layout>/` |
| `tools/ghidra/symbols/7mfk.csv` | Curated function names of `7mfk` | Names of `fn` meanings |
| `tools/ghidra/symbols/1nd.csv` | Curated function names of `1nd` | Names of `fn` meanings |
| `kb/names.csv` | Generated names of decoder-owned symbols and permanent inactive reservations | itself, with exact owner declarations in `tools/kb/owners.toml` |
| `patches/rom-address-profiles.toml` | Target symbols, hooks, DIDs, telemetry sources and their unavailability, runtime allocations and variants, and their evidence | Meanings and statuses; targets of `runtime`, `map_switching`, `rolling_launch`, and `can_telemetry` |
| `patches/*-runtime-correspondence.csv` | Correspondence of source and target symbols by feature domain | Symbols and statuses |
| Symbol and hook-key tables of `patches/runtime_targets.py` | `7mfk` symbols of the feature meanings and the per-layout hook keys | Symbols and feature targets |
| `defs/definition-projections.toml`, `defs/registries/JK08A-*.definition-addresses.csv` | Relocated definition settings and table addresses | Targets of `definitions`; `tbl` and `axis` meanings and their statuses |
| `defs/registries/*.interp.csv`, `defs/registries/*.interp-correspondence.csv` | Interpolation kernels and wrappers | `fn` meanings with `[interp]` |
| `defs/registries/vq37-native-tables.toml`, `defs/registries/vq37-native-fuel-cut.toml` | Native tables of the VQ37VHR and 8MFK layouts and the fuel-cut mechanism of the VQ37VHR layouts | Meanings with symbols on `jk78c`, `1nd`, `1me3b`, `jk00c`, and `jk00d` |
| `tools/diagnostics/sid22_inventory.py` | The decoder of the JK08A service 0x22 tables | itself; the `did` symbols of `7mfk` and their `source` links derive from it and the image bytes |
| `defs/registries/JK08A.tuning-signals.toml` | Observation needs | `kb/signal/` |
| `patches/can-telemetry-profile.toml` | Fields, contexts, and wire constants | `kb/field/`; `can_telemetry` |
| `defs/JK08A.overrides.toml` | Editor presentation, logger parameters, checksums, and switches | `[editor]` and `[logparam]` tables; `definitions` |
| Generated telemetry copies: the schema, payload bindings, the host decoder, and dashboard metadata | Placement, conversions, units, names of values and bits, and host presentation of the fields | Generated from fields and meanings |
| `defs/registries/JK08A.funcs.csv`, `defs/registries/JK08A.vars.csv`, `defs/registries/JK08A.findings.csv`, `defs/registries/JK08A.axes.csv` | Code knowledge of `7mfk` | `kb/fn/`, `kb/ram/`, `kb/reg/`, `kb/tbl/`, `kb/axis/` |
| `defs/registries/JK08A.dtc.csv` | DTC descriptors of `7mfk` | `kb/dtc/` |
| `defs/registries/JK08A.diagnostic-bindings.csv` | Diagnostic bindings | `[[diagnostic]]` tables |
| `defs/registries/JK08A.architecture.toml` | Stages, blocks, endpoints, and chains | `kb/stage/`, `kb/block/`, `kb/endpoint/`, `kb/chain/` |
| Code graph of the `tools/memgraph/` loaders | Derived index | The compiler |
| `defs/analysis/valve-timing/JK78C.vvel.md`, `defs/analysis/can/JK78C.can.md` | Typed function anchors and selected RAM roles of the VVEL and CAN specifications, including explicit layout comparisons | Meanings with declared-layout symbols and exact `[[source]]` bindings |
| `defs/registries/JK08A.maps.csv` | Map tracker | `tools/maps/build_tracker.py`, which reads the graph |
| `defs/registries/1ND0A-1ME3B.census-correspondence.csv` | Census output | Input of `kb family new` and `kb suggest` |
| `defs/vq-rom-defs.json`, `defs/<ROM>.xml`, the host decoder | Primary dashboard ROM definitions, compatibility-only RomRaider XML, and host telemetry decoder | Their generators, which read `kb` |
| `patches/hardware-results.toml` | Hardware records | itself; `hardware` evidence cites it |
| `patches/map-switching-layout.toml`, `patches/launch-control-layout.toml`, `patches/can-telemetry-layout.toml`, `patches/jk08a-runtime-reservations.toml`, `patches/checksum-layouts.toml`, `patches/runtime-target-payloads.toml` | Patch design; the `7mfk` hook words, map families, DID slots, and the RAM that each feature allocates, which the adapters read | themselves |
| Source packs under `refs/` | External corpora | themselves; `manual` and `diagnostic` evidence cites them |
| Narrow specifications under `defs/` | Mechanisms in prose | themselves; `specs` keys and `spec` evidence cite them |

<!-- kb:end -->
