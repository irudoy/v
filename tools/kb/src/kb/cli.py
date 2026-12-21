"""The `kb` command line: `uv run kb <command>`."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import subprocess
import sys
from contextlib import ExitStack, redirect_stdout
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from kb import (
    answer,
    catalog,
    checks,
    cluster,
    compile,  # noqa: A004
    family,
    fingerprint,
    graph,
    guard,
    instance,
    lock,
    match,
    passes,
    project,
    publication,
    read,
    reader,
    refs,
    repo,
    sites,
    spec,
    store,
    suggest,
    write,
)
from kb.answer import Answer, fit
from kb.repo import KbError, Layout

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping, Sequence

    from kb.model import Issue, Model


class _CommandHandler(Protocol):
    def __call__(self, args: argparse.Namespace, root: Path = ...) -> int: ...


def _model_check(
    name: str,
    table: Mapping[str, Callable[[Model], Sequence[Issue]]] = checks.CHECKS,
) -> Callable[[Path], list[str]]:
    def run(root: Path) -> list[str]:
        return [
            f"{issue.path}: {issue.subject}: {issue.message}"
            for issue in table[name](compile.cached(root))
        ]

    return run


def _l0_check(root: Path) -> list[str]:
    return [str(item) for item in checks.check_l0(root)]


# Supported checks, in execution order.
CHECKS: dict[str, Callable[[Path], list[str]]] = {
    "l0": _l0_check,
    "sites": sites.check,
    **{name: _model_check(name) for name in checks.CHECKS},
    "projections": project.check,
    "guard": guard.check,
}
# Reports of a check that do not fail it.
NOTES: dict[str, Callable[[Path], list[str]]] = {
    name: _model_check(name, checks.NOTES) for name in checks.NOTES
}
LOCATION_RE = re.compile(r"(?:(?P<layout>[0-9a-z]{2,8}):)?(?:0x)?(?P<address>[0-9a-fA-F]{1,8})")


def budget_of(args: argparse.Namespace, command: str, root: Path = repo.ROOT) -> int | None:
    if getattr(args, "full", False):
        return None
    budget = getattr(args, "budget", None)
    if isinstance(budget, int) and not isinstance(budget, bool) and budget:
        return budget
    configured = repo.config(root).get("budget", {}).get(command)
    return configured if isinstance(configured, int) and not isinstance(configured, bool) else None


def _source_read(command: _CommandHandler) -> _CommandHandler:
    """Keep source-only answers coherent and publish only a checked result."""

    @wraps(command)
    def run(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
        with lock.held(root, shared=True):
            before = fingerprint.compute(root)
            output = io.StringIO()
            with redirect_stdout(output):
                code = command(args, root)
            if fingerprint.compute(root) != before:
                raise KbError("the source fingerprint changes during the isolated read", code=6)
            text = output.getvalue()
        sys.stdout.write(text)
        return code

    return run


def parse_location(
    text: str,
    layout_option: str | None = None,
    root: Path = repo.ROOT,
) -> tuple[Layout, int]:
    found = LOCATION_RE.fullmatch(text.strip())
    if not found:
        raise KbError(f"{text!r} is not <layout>:<address>", code=2)
    matched_layout = found.group("layout")
    layout_id = matched_layout or layout_option
    if layout_id is None or not layout_id:
        raise KbError(f"{text!r} names no layout; use <layout>:<address> or --layout", code=2)
    if matched_layout and layout_option is not None and layout_option != layout_id:
        raise KbError(f"{text!r} and --layout {layout_option} disagree", code=2)
    return repo.layout(layout_id, root), int(found.group("address"), 16)


def containing_function(layout: Layout, address: int, root: Path = repo.ROOT) -> str:
    """The L0 function entry at or containing an instruction address."""
    if not repo.has_l0(layout):
        raise KbError(f"layout {layout.id!r} has no L0 export", code=5)
    wanted = f"{address:08x}"
    with (root / repo.L0 / layout.id / "funcs.csv").open(newline="", encoding="utf-8") as source:
        if any(row["addr"] == wanted for row in csv.DictReader(source)):
            return wanted
    owners = sorted({entry for entry, _, _ in read.instructions_at(layout.id, address, root)})
    if not owners:
        raise KbError(f"{layout.id}:{wanted} is not an instruction of an L0 function", code=5)
    return f"{owners[0]:08x}"


def _resolve_code_target(
    args: argparse.Namespace,
    root: Path = repo.ROOT,
    *,
    held: bool = False,
) -> tuple[str, int, str | None, str | None]:
    """Resolve `kb code` target into `(layout_id, address, symbol, meta_fp)`."""
    if refs.LOCATION.fullmatch(args.ref.strip()):
        layout, address = parse_location(args.ref, args.layout, root)
        return layout.id, address, None, None
    with reader.graph_session(root, args.no_sync, held=held) as session:
        ref = refs.resolve(session, args.ref, args.layout, root)
        if ref.kind == "meaning" and args.layout is None and ref.node.get("home"):
            ref = refs.resolve(session, args.ref, ref.node["home"], root)
        raw_meta = graph.meta(session) or {}
        raw_fp = raw_meta.get("fingerprint")
        meta_fp = raw_fp if isinstance(raw_fp, str) else None
    if ref.kind == "location":
        return str(ref.layout), int(ref.address), None, meta_fp
    if ref.kind == "meaning" and ref.node["kind"] == "fn":
        raise KbError(f"{ref.text} has no symbol on {ref.layout or 'its home layout'}", code=5)
    if ref.kind != "symbol" or ref.node["kind"] != "fn":
        raise KbError(
            f"{ref.text} is no function; kb code shows the code of a function (kb show {ref.text})",
            code=2,
        )
    return str(ref.node["layout"]), int(ref.node["address"]), str(ref.text), meta_fp


def code_target(
    args: argparse.Namespace,
    root: Path = repo.ROOT,
    *,
    held: bool = False,
) -> tuple[Layout, int, str | None]:
    """The layout and the address that `kb code` shows, with the reference of
    their symbol."""
    layout_id, address, symbol, _ = _resolve_code_target(args, root, held=held)
    return repo.layout(layout_id, root), address, symbol


def command_code(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    is_location = bool(refs.LOCATION.fullmatch(args.ref.strip()))
    layout_id: str | None = None
    address = 0
    symbol: str | None = None
    meta_fp: str | None = None
    if not is_location:
        # Resolve symbolic refs before entering LOCK_SH so stale-graph sync runs
        # through reader.graph_session's safe LOCK_SH -> LOCK_EX DCL upgrade.
        layout_id, address, symbol, meta_fp = _resolve_code_target(args, root, held=False)
    with lock.held(root, shared=True):
        before = fingerprint.compute(root)
        if meta_fp is not None and before.value != meta_fp:
            raise KbError("the source fingerprint changes during the isolated read", code=6)
        if is_location:
            layout, address = parse_location(args.ref, args.layout, root)
        else:
            assert layout_id is not None  # noqa: S101
            layout = repo.layout(layout_id, root)
        entry = containing_function(layout, address, root)
        command = [str(root / "tools/ghidra/decompile.sh"), "-r", layout.image]
        if args.listing:
            command.append("-l")
        if args.force:
            command.append("-f")
        command.append(entry)
        # Serialize per-ROM decompile + file read so promote_directory in a
        # concurrent cache-miss decompile cannot race with path.read_text().
        with lock.cache_lock(root / repo.STATE / "cache" / f"decompile-{layout.image}"):
            result = subprocess.run(  # noqa: S603
                command, cwd=root, capture_output=True, text=True, check=False
            )
            if result.returncode != 0:
                raise KbError(result.stderr.strip() or "decompile.sh failed", code=6)
            paths = [Path(line) for line in result.stdout.splitlines() if line.strip()]
            parts = [symbol] if symbol is not None and symbol else []
            parts.append(
                f"{layout.id}:{entry}  fn  [l0] Ghidra {repo.ghidra_version(root)}, "
                f"program of {layout.image}"
            )
            if entry != f"{address:08x}":
                parts.append(f"  {layout.id}:{address:08x} lies in the body of {layout.id}:{entry}")
            for path in paths:
                parts.append(f"--- {path.name}")
                parts.append(path.read_text(encoding="utf-8").rstrip("\n"))
        text = "\n".join(parts) + "\n"
        rendered = fit(
            text, budget_of(args, "code", root), f"kb code {layout.id}:{entry} --budget <tokens>"
        )
        if fingerprint.compute(root) != before:
            raise KbError("the source fingerprint changes during the isolated read", code=6)
    sys.stdout.write(rendered)
    return 0


def command_check(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    selected = args.only or list(CHECKS)
    unknown = sorted(set(selected) - set(CHECKS))
    if unknown:
        raise KbError(f"unknown or inactive checks {unknown}; active: {', '.join(CHECKS)}", code=2)
    return _checked_sources(args, root)


@_source_read
def _checked_sources(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    selected = args.only or list(CHECKS)
    record = passes.Passes(root)
    failed = 0
    with ExitStack() as stack:
        if any(name in checks.CHECKS for name in selected):
            stack.enter_context(match.verification_cache(compile.cached(root)))
        for name in selected:
            failures = record.run(name, CHECKS[name], args.changed)
            if failures is None:
                print(f"check {name}: PASS, its inputs are those of its last pass")
                continue
            for failure in failures:
                print(f"{name}: {failure}")
            for note in NOTES[name](root) if name in NOTES else ():
                print(f"{name}: note: {note}")
            print(f"check {name}: {'FAIL ' + str(len(failures)) if failures else 'PASS'}")
            failed += len(failures)
    record.save()
    return 1 if failed else 0


def command_sync(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    model, _ = graph.sync(root, full=args.full)
    print(
        f"model: {len(model.meanings)} meanings, {len(model.symbols)} symbols, "
        f"{len(model.links)} links"
    )
    return 0


def command_instance(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    if args.action == "status":
        print("\n".join(instance.status(root)))
    else:
        getattr(instance, args.action)(root)
    return 0


def command_guard(args: argparse.Namespace, root: Path | None = None) -> int:
    """Manage only the saved guard override of one project and root session."""
    resolved = Path(root or repo.ROOT).resolve()
    try:
        path = project.hook.session_state_path(resolved, args.session)
        if args.action == "status":
            mode = project.hook.session_mode(resolved, args.session)
        else:
            path = project.hook.set_session_mode(resolved, args.session, args.action)
            mode = args.action
    except ValueError as error:
        raise KbError(str(error), code=2) from error
    except OSError as error:
        raise KbError(f"cannot update KB guard session state: {error}", code=6) from error
    state = {
        "project": str(resolved),
        "session_id": path.stem,
        "mode": mode,
        "state_path": str(path),
    }
    if args.json:
        print(json.dumps(state, sort_keys=True))
    else:
        saved = mode if mode is not None else "unset (hook environment fallback)"
        print(f"KB guard {saved}: session {path.stem} in {resolved}")
    return 0


def stderr(text: str) -> None:
    print(text, file=sys.stderr)


_stderr = stderr


def _json_default(item: object) -> object:
    if isinstance(item, (set, frozenset, tuple)):
        return sorted(item)
    return str(item)


def _answer(
    args: argparse.Namespace,
    command: str,
    build: Callable[[reader.ReadGraph], Answer],
    root: Path = repo.ROOT,
) -> int:
    """Print the answer of a read command within its budget, or its data."""
    with reader.graph_session(root, args.no_sync) as session:
        found = build(session)
        if args.json:
            text = json.dumps(found.data, default=_json_default, indent=1, sort_keys=True) + "\n"
        else:
            text = found.text(budget_of(args, command, root))
    sys.stdout.write(text)
    return 0


def command_at(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    return _answer(
        args, "at", lambda g: read.at(g, args.ref, args.layout, root, literal=args.literal), root
    )


def command_show(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    return _answer(args, "show", lambda g: read.show(g, args.ref, args.layout, root), root)


def command_where(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    return _answer(args, "where", lambda g: read.where(g, args.ref, root), root)


def command_impact(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    return _answer(
        args,
        "impact",
        lambda g: read.impact(
            g, args.ref, args.layout, args.expand, root, include_flags=args.include_flags
        ),
        root,
    )


def command_path(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    return _answer(
        args,
        "path",
        lambda g: read.path(
            g,
            args.first,
            args.second,
            args.layout,
            args.expand,
            args.limit,
            root,
            include_flags=args.include_flags,
        ),
        root,
    )


def command_cluster(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    return _answer(
        args,
        "cluster",
        lambda g: cluster.block(
            g,
            args.block,
            args.layout,
            algorithm=args.algorithm,
            resolution=args.resolution,
            include_flags=args.include_flags,
            include_bus=args.include_bus,
            auto=args.auto,
            root=root,
        ),
        root,
    )


def command_find(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    return _answer(args, "find", lambda g: read.find(g, args.words, args.limit, root), root)


def command_brief(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    return _answer(args, "brief", lambda g: read.brief(g, root), root)


def command_gaps(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    if args.census_axes:
        if args.feature or args.catalog:
            raise KbError("gaps --census-axes takes neither --feature nor --catalog", code=2)
        return _answer(args, "gaps", lambda g: read.census_axes(g, args.layout, root), root)
    if args.catalog:
        if args.feature:
            raise KbError("gaps --catalog does not take --feature", code=2)
        return _answer(
            args, "gaps", lambda _g: catalog.report(compile.cached(root), args.layout), root
        )
    return _answer(args, "gaps", lambda g: read.gaps(g, args.feature, args.layout, root), root)


def command_log(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    return _answer(args, "log", lambda g: read.log(g, args.ref, root), root)


def command_raw(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    return _answer(args, "raw", lambda g: read.raw(g, args.ref, root), root)


def command_suggest(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    if bool(args.blocks) == bool(args.ref):
        raise KbError("suggest takes a reference or --blocks", code=2)
    return _answer(
        args,
        "suggest",
        lambda g: (
            suggest.blocks(g, args.layout, root)
            if args.blocks
            else suggest.symbols(g, args.ref, args.layout, root)
        ),
        root,
    )


@_source_read
def command_audit(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    found = checks.audit(compile.cached(root), args.section or checks.AUDIT_SECTIONS)
    for section, issues in found.items():
        for issue in issues:
            print(f"{section}: {issue.path}: {issue.subject}: {issue.message}")
    print("audit: " + ", ".join(f"{len(issues)} {section}" for section, issues in found.items()))
    return 0


@_source_read
def command_coverage(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    del args
    from kb import research_coverage  # noqa: PLC0415

    sys.stdout.write(research_coverage.report(root))
    return 0


def command_project(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    if args.check:
        with lock.held(root, shared=True):
            found = project.write(root, args.paths, check=True)
        for path, changed in found:
            print(f"{path}: {'differs from its rendering' if changed else 'current'}")
        return 1 if any(changed for _, changed in found) else 0
    with lock.held(root):
        for path, changed in project.write(root, args.paths):
            print(f"{path}: {'written' if changed else 'current'}")
    return 0


def command_fmt(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    with lock.held(root):
        for path in store.fmt(root, args.paths):
            print(f"{path.as_posix()}: rewritten")
    return 0


def command_recover(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    result = publication.recover(root, dry_run=args.dry_run, status=args.status)
    if args.json:
        print(json.dumps(result))
    elif result["id"] is None:
        print("recovery: no incomplete publication")
    else:
        action = "pending" if args.status else "would restore" if args.dry_run else "restored"
        print(f"recovery: {result['id']}: {action}")
        for path in result["paths"]:
            print(f"  {path}")
        for conflict in result["conflicts"]:
            print(f"  conflict: {conflict}")
    return 3 if result["conflicts"] else 0


def command_mcp(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    del args, root
    from kb import mcp  # noqa: PLC0415

    return int(mcp.serve_stdio())


from kb._cli_parser import build_parser  # noqa: E402
from kb._cli_query import (  # noqa: E402
    _plain,
    baseline_tokens,
    command_bench,
    command_cypher,
    render,
)
from kb._cli_write import (  # noqa: E402
    _link_keys,
    _write,
    command_absent,
    command_apply,
    command_bind,
    command_family,
    command_link,
    command_merge,
    command_move,
    command_new,
    command_rebase_reviews,
    command_rename,
    command_retire,
    command_select,
    command_set,
    command_set_link,
    command_unlink,
    command_unresolved,
)

__all__ = [
    "CHECKS",
    "LOCATION_RE",
    "NOTES",
    "_link_keys",
    "_plain",
    "_stderr",
    "_write",
    "answer",
    "baseline_tokens",
    "budget_of",
    "build_parser",
    "code_target",
    "command_absent",
    "command_apply",
    "command_at",
    "command_audit",
    "command_bench",
    "command_bind",
    "command_brief",
    "command_check",
    "command_cluster",
    "command_code",
    "command_coverage",
    "command_cypher",
    "command_family",
    "command_find",
    "command_fmt",
    "command_gaps",
    "command_guard",
    "command_impact",
    "command_instance",
    "command_link",
    "command_log",
    "command_mcp",
    "command_merge",
    "command_move",
    "command_new",
    "command_path",
    "command_project",
    "command_raw",
    "command_rebase_reviews",
    "command_recover",
    "command_rename",
    "command_retire",
    "command_select",
    "command_set",
    "command_set_link",
    "command_show",
    "command_suggest",
    "command_sync",
    "command_unlink",
    "command_unresolved",
    "command_where",
    "containing_function",
    "family",
    "main",
    "parse_location",
    "render",
    "spec",
    "stderr",
    "write",
]


def main(argv: Sequence[str] | None = None) -> int:
    from neo4j.exceptions import DriverError  # noqa: PLC0415

    # The console script lives in the virtual environment. Repository tools
    # used by commands such as `family` live alongside the workspace package.
    source_root = str(repo.ROOT)
    if source_root not in sys.path:
        sys.path.insert(0, source_root)
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        independent = args.command in ("recover", "instance") or (
            args.command == "guard" and args.action == "status"
        )
        if not independent and publication.pending(repo.ROOT):
            # Wait for a live writer first. Once its lock is available, an
            # outstanding journal means the publication needs recovery.
            with lock.held(repo.ROOT, shared=True):
                pass
        return int(args.handler(args))
    except KbError as error:
        print(f"error: {error}", file=sys.stderr)
        return error.code
    except DriverError as error:
        print(
            f"error: graph connection or configuration failed ({error}); "
            "check KB_BOLT and the working-tree instance",
            file=sys.stderr,
        )
        return 6
    except BrokenPipeError:
        # A reader such as `head` closed the output; the rest of it is discarded.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


if __name__ == "__main__":
    sys.exit(main())
