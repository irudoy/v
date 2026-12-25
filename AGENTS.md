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
  `tools/sh_elf_run/`, binding exact ROM instruction bytes to an independently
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
  runners.
- Keep issues and planning notes focused on results, decisions, and open
  questions; keep receipts, hashes, exit codes, and timings in local results
  and Git.

## Gates and commits

- Gates (`make help` lists all targets): `make static-check`, `make source-check`,
  `make graph-check`, `make check`, `make test`, `make test-full`,
  `make verify-firmware`, `make verify`.
  Changes to instruction bytes, address profiles, or runtime allocation require
  `make verify` for acceptance; full checks also run before track closure.
  Local commits record source state, not acceptance.
- Before flashing, `make preflash INPUT=<image> ROM=<ROM>` (or `make flash-kit`)
  qualifies the image via byte-identical rebuild, clean tracked firmware paths
  (`patches/`, `defs/telemetry/`, `defs/rom-supersessions.toml`,
  `defs/registries/vq37-native-fuel-cut.toml`, `tools/romcore/`,
  `tools/protocols/`, `tools/rom_supersessions.py`, `tools/sh_elf_run/`,
  `rom-images/`), and a green `Verify` CI run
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
- Reviews adding functions, maps, or calculations place them in the native `kb`
  architecture (`kb/block/`, `kb/stage/`, `kb/endpoint/`, `kb/chain/`; use
  `uv run kb suggest --blocks --layout 7mfk` and `uv run kb check --only blocks --only chains`).
- Any change to `tools/nulz_vq_plugin/` or its bundled data-pack assets
  (`defs/telemetry/`, `defs/rom-defs/`) must bump the
  plugin SemVer in both `tools/nulz_vq_plugin/plugin.toml` (`version`) and
  `tools/nulz_vq_plugin/plugin.py` (`VQ_PLUGIN_VERSION`) in the same
  commit/PR so `nulz studio` Plugin Manager offers the update cleanly.
- Commit coherent single-subsystem changes locally on a feature branch for a
  pull request into `master` (never commit directly to `master`; explain
  cross-subsystem exceptions in the body; leave unrelated/other-session
  changes unstaged). Use Conventional Commits (`type(scope): concise
  present-tense English description`, details in body after blank line; no `!`,
  `BREAKING CHANGE`, or agent/tool/model/session attribution).

## Issues

- Track unfixed problems and planned work as GitHub issues in `nulz-org/vq`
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
- `nulz-org/vq` issue management under the Issues section.

## Working conventions

- Read `README.md` and the narrow README beside the subsystem being changed.
- Preserve user changes and unrelated dirty worktree content.
- Generated JSON definitions, ledgers, and projections are outputs; edit
  their declared sources and regenerate. Keep text declarative and current.
- For SID `0x22` DIDs, scaling, units, bitfields, DTC texts, Active Tests /
  Work Supports, and `.dat` repro chains: query CONSULT-III Plus KB with
  `uv run python -m tools.consult_kb` (`--family 1`, gasoline `--ev 147`/`762`/
  `516` for VQ HR; pair with ROM bitmasks and `l0` accessors; see
  `tools/README.md`).
- For ICE/EFI physics, calibration theory, control coupling, and OEM
  cross-checks: consult `engine-calibration-kb` MCP and pair with target ROM
  bytes and `kb` evidence.

<!-- kb:begin -->

## Knowledge access

Generated by `uv run kb project AGENTS.md#kb`.

- Start with `uv run kb brief` for graph state, layouts, fact owners,
  and open gaps. `uv run kb` (and the `kb` MCP server) answers queries
  over symbols, meanings, links, statuses, and evidence across every
  layout. Ask `kb` before searching registries or reading `l0/`.
- `tools/kb/hook.py` denies reading, searching, and editing `kb/` and
  `l0/`, reading guarded projections, and editing generated files listed
  in `tools/kb/projections.toml`. `uv run kb guard off --session <id>`
  disables it for maintenance (`on` re-enables; `status` inspects).
- Edit facts in their owning source (`uv run kb brief` or
  `tools/kb/contracts.toml`) and regenerate projections with
  `uv run kb project`.

| Task | Command |
|---|---|
| Graph state, layouts, owners, and open gaps | `uv run kb brief` |
| Search entities by keywords | `uv run kb find <words>` |
| Inspect an entity, symbol, or layout address | `uv run kb show <ref>` / `uv run kb at <layout>:<addr>` |
| Trace a meaning across layouts, impact, or paths | `uv run kb where <ref>` / `uv run kb impact <ref>` / `uv run kb path <a> <b>` |
| Check feature gaps, candidates, or function code | `uv run kb gaps` / `uv run kb suggest <ref> --layout <l>` / `uv run kb code <ref>` |

<!-- kb:end -->
