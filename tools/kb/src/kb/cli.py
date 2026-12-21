"""The `kb` command line: `uv run kb <command>`."""

import argparse
import csv
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tomllib
from contextlib import ExitStack, redirect_stdout
from functools import wraps
from pathlib import Path

from kb import (
    answer,
    catalog,
    checks,
    cluster,
    compile,
    family,
    fingerprint,
    graph,
    guard,
    instance,
    l0,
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
    vocab,
    write,
)
from kb.answer import fit
from kb.repo import KbError


def _model_check(name, table=checks.CHECKS):
    def run(root):
        return [
            f"{issue.path}: {issue.subject}: {issue.message}"
            for issue in table[name](compile.cached(root))
        ]

    return run


# Supported checks, in execution order.
CHECKS = {
    "l0": checks.check_l0,
    "sites": sites.check,
    **{name: _model_check(name) for name in checks.CHECKS},
    "projections": project.check,
    "guard": guard.check,
}
# Reports of a check that do not fail it.
NOTES = {name: _model_check(name, checks.NOTES) for name in checks.NOTES}
LOCATION_RE = re.compile(r"(?:(?P<layout>[0-9a-z]{2,8}):)?(?:0x)?(?P<address>[0-9a-fA-F]{1,8})")


def budget_of(args, command, root=repo.ROOT):
    if getattr(args, "full", False):
        return None
    if getattr(args, "budget", None):
        return args.budget
    return repo.config(root).get("budget", {}).get(command)


def _source_read(command):
    """Keep source-only answers coherent and publish only a checked result."""

    @wraps(command)
    def run(args, root=repo.ROOT):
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


def parse_location(text, layout_option=None, root=repo.ROOT):
    match = LOCATION_RE.fullmatch(text.strip())
    if not match:
        raise KbError(f"{text!r} is not <layout>:<address>", code=2)
    layout_id = match.group("layout") or layout_option
    if not layout_id:
        raise KbError(f"{text!r} names no layout; use <layout>:<address> or --layout", code=2)
    if match.group("layout") and layout_option and layout_option != layout_id:
        raise KbError(f"{text!r} and --layout {layout_option} disagree", code=2)
    return repo.layout(layout_id, root), int(match.group("address"), 16)


def containing_function(layout, address, root=repo.ROOT):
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


def _resolve_code_target(args, root=repo.ROOT, held=False):
    """Resolve `kb code` target into `(layout_id, address, symbol, meta_fp)`."""
    if refs.LOCATION.fullmatch(args.ref.strip()):
        layout, address = parse_location(args.ref, args.layout, root)
        return layout.id, address, None, None
    with reader.graph_session(root, args.no_sync, held=held) as session:
        ref = refs.resolve(session, args.ref, args.layout, root)
        if ref.kind == "meaning" and args.layout is None and ref.node.get("home"):
            ref = refs.resolve(session, args.ref, ref.node["home"], root)
        meta_fp = (graph.meta(session) or {}).get("fingerprint") if session is not None else None
    if ref.kind == "location":
        return ref.layout, ref.address, None, meta_fp
    if ref.kind == "meaning" and ref.node["kind"] == "fn":
        raise KbError(f"{ref.text} has no symbol on {ref.layout or 'its home layout'}", code=5)
    if ref.kind != "symbol" or ref.node["kind"] != "fn":
        raise KbError(
            f"{ref.text} is no function; kb code shows the code of a function (kb show {ref.text})",
            code=2,
        )
    return ref.node["layout"], ref.node["address"], ref.text, meta_fp


def code_target(args, root=repo.ROOT, held=False):
    """The layout and the address that `kb code` shows, with the reference of
    their symbol."""
    layout_id, address, symbol, _ = _resolve_code_target(args, root, held=held)
    return repo.layout(layout_id, root), address, symbol


def command_code(args, root=repo.ROOT):
    is_location = bool(refs.LOCATION.fullmatch(args.ref.strip()))
    layout_id = address = symbol = meta_fp = None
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
            result = subprocess.run(command, cwd=root, capture_output=True, text=True)
            if result.returncode != 0:
                raise KbError(result.stderr.strip() or "decompile.sh failed", code=6)
            paths = [Path(line) for line in result.stdout.splitlines() if line.strip()]
            parts = [symbol] if symbol else []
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


def command_check(args, root=repo.ROOT):
    selected = args.only or list(CHECKS)
    unknown = sorted(set(selected) - set(CHECKS))
    if unknown:
        raise KbError(f"unknown or inactive checks {unknown}; active: {', '.join(CHECKS)}", code=2)
    return _checked_sources(args, root)


@_source_read
def _checked_sources(args, root=repo.ROOT):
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


def command_sync(args, root=repo.ROOT):
    model, _ = graph.sync(root, full=args.full)
    print(
        f"model: {len(model.meanings)} meanings, {len(model.symbols)} symbols, "
        f"{len(model.links)} links"
    )
    return 0


def command_instance(args, root=repo.ROOT):
    if args.action == "status":
        print("\n".join(instance.status(root)))
    else:
        getattr(instance, args.action)(root)
    return 0


def command_guard(args, root=None):
    """Manage only the saved guard override of one project and root session."""
    root = Path(root or repo.ROOT).resolve()
    try:
        path = project.hook.session_state_path(root, args.session)
        if args.action == "status":
            mode = project.hook.session_mode(root, args.session)
        else:
            path = project.hook.set_session_mode(root, args.session, args.action)
            mode = args.action
    except ValueError as error:
        raise KbError(str(error), code=2) from error
    except OSError as error:
        raise KbError(f"cannot update KB guard session state: {error}", code=6) from error
    state = {"project": str(root), "session_id": path.stem, "mode": mode, "state_path": str(path)}
    if args.json:
        print(json.dumps(state, sort_keys=True))
    else:
        saved = mode if mode is not None else "unset (hook environment fallback)"
        print(f"KB guard {saved}: session {path.stem} in {root}")
    return 0


def _stderr(text):
    print(text, file=sys.stderr)


def render(item):
    """A value of a query result in one line: nodes and relationships by key."""
    from neo4j.graph import Node, Relationship
    from neo4j.graph import Path as GraphPath

    if isinstance(item, Node):
        labels = ":".join(sorted(item.labels - {"Kb"}))
        return f"({labels} {item.get('key', item.element_id)})"
    if isinstance(item, Relationship):
        return f"[{item.type} {render(item.start_node)} -> {render(item.end_node)}]"
    if isinstance(item, GraphPath):
        return " ".join(
            [render(item.start_node)]
            + [f"-[{rel.type}]- {render(rel.end_node)}" for rel in item.relationships]
        )
    if isinstance(item, (list, dict)):
        return json.dumps(item, default=str, separators=(",", ":"), sort_keys=True)
    return str(item)


def _plain(item):
    from neo4j.graph import Node, Relationship
    from neo4j.graph import Path as GraphPath

    if isinstance(item, Node):
        return {"labels": sorted(item.labels - {"Kb"}), **dict(item)}
    if isinstance(item, Relationship):
        return {
            "type": item.type,
            "from": item.start_node.get("key"),
            "to": item.end_node.get("key"),
            **dict(item),
        }
    if isinstance(item, GraphPath):
        return [_plain(node) for node in item.nodes]
    if isinstance(item, list):
        return [_plain(entry) for entry in item]
    if isinstance(item, dict):
        return {key: _plain(entry) for key, entry in item.items()}
    return item


def command_cypher(args, root=repo.ROOT):
    params = {}
    for pair in args.param or ():
        name, sep, text = pair.partition("=")
        if not sep or not name:
            raise KbError(f"--param {pair!r} is not <name>=<json value>", code=2)
        try:
            params[name] = json.loads(text)
        except ValueError:
            params[name] = text
    reason = graph.refusal(args.query)
    if reason:
        raise KbError(reason, code=2)
    with reader.session(root, args.no_sync) as session:
        result = session.run(args.query, params)
        keys, records = result.keys(), list(result)
        if args.json:
            text = (
                json.dumps(
                    [{key: _plain(record[key]) for key in keys} for record in records],
                    default=str,
                    indent=1,
                )
                + "\n"
            )
        else:
            lines = ["\t".join(keys)]
            lines.extend("\t".join(render(record[key]) for key in keys) for record in records)
            lines.append(f"{len(records)} rows")
            text = fit(
                "\n".join(lines) + "\n",
                budget_of(args, "cypher", root),
                "a narrower query, LIMIT, --budget <tokens>,",
            )
    sys.stdout.write(text)
    return 0


def _json_default(item):
    if isinstance(item, (set, frozenset, tuple)):
        return sorted(item)
    return str(item)


def _answer(args, command, build, root=repo.ROOT):
    """Print the answer of a read command within its budget, or its data."""
    with reader.graph_session(root, args.no_sync) as session:
        found = build(session)
        if args.json:
            text = json.dumps(found.data, default=_json_default, indent=1, sort_keys=True) + "\n"
        else:
            text = found.text(budget_of(args, command, root))
    sys.stdout.write(text)
    return 0


def command_at(args, root=repo.ROOT):
    return _answer(
        args, "at", lambda g: read.at(g, args.ref, args.layout, root, literal=args.literal), root
    )


def command_show(args, root=repo.ROOT):
    return _answer(args, "show", lambda g: read.show(g, args.ref, args.layout, root), root)


def command_where(args, root=repo.ROOT):
    return _answer(args, "where", lambda g: read.where(g, args.ref, root), root)


def command_impact(args, root=repo.ROOT):
    return _answer(
        args,
        "impact",
        lambda g: read.impact(
            g, args.ref, args.layout, args.expand, root, include_flags=args.include_flags
        ),
        root,
    )


def command_path(args, root=repo.ROOT):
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


def command_cluster(args, root=repo.ROOT):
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


def command_find(args, root=repo.ROOT):
    return _answer(args, "find", lambda g: read.find(g, args.words, args.limit, root), root)


def command_brief(args, root=repo.ROOT):
    return _answer(args, "brief", lambda g: read.brief(g, root), root)


def command_gaps(args, root=repo.ROOT):
    if args.census_axes:
        if args.feature or args.catalog:
            raise KbError("gaps --census-axes takes neither --feature nor --catalog", code=2)
        return _answer(args, "gaps", lambda g: read.census_axes(g, args.layout, root), root)
    if args.catalog:
        if args.feature:
            raise KbError("gaps --catalog does not take --feature", code=2)
        return _answer(
            args, "gaps", lambda g: catalog.report(compile.cached(root), args.layout), root
        )
    return _answer(args, "gaps", lambda g: read.gaps(g, args.feature, args.layout, root), root)


def command_log(args, root=repo.ROOT):
    return _answer(args, "log", lambda g: read.log(g, args.ref, root), root)


def command_raw(args, root=repo.ROOT):
    return _answer(args, "raw", lambda g: read.raw(g, args.ref, root), root)


def command_suggest(args, root=repo.ROOT):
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


def baseline_tokens(steps, root=repo.ROOT):
    """Tokens of the output of a question's baseline steps."""
    total = 0
    for step in steps:
        result = subprocess.run(step["run"], cwd=root, capture_output=True)
        if result.returncode not in (0, 1):
            raise KbError(
                f"baseline {shlex.join(step['run'])} failed: "
                f"{result.stderr.decode(errors='replace').strip()}"
            )
        if step.get("read"):
            for line in result.stdout.decode().splitlines():
                if line.strip():
                    total += answer.tokens((root / line.strip()).read_text(encoding="utf-8"))
        else:
            total += answer.tokens(result.stdout.decode(errors="replace"))
    return total


def command_bench(args, root=repo.ROOT):
    config = read.bench(root)
    questions = [
        (question, spec.expectations(question), spec.needs(question))
        for question in config["question"]
    ]
    known = {question["id"] for question, _, _ in questions}
    if args.only and (unknown := sorted(set(args.only) - known)):
        raise KbError(f"no benchmark questions {unknown}; known ids: {sorted(known)}", code=2)
    selected = [
        (question, expected, needs)
        for question, expected, needs in questions
        if not args.only or question["id"] in args.only
    ]
    # The check answers from the graph alone; a question that needs more is
    # answered by the complete benchmark and never counts as checked.
    unrun = [(question, needs) for question, _, needs in selected if args.check and needs]
    selected = [
        (question, expected) for question, expected, needs in selected if not (args.check and needs)
    ]
    for question, needs in unrun:
        print(
            f"{question['id']:>2}  NOT RUN  needs {', '.join(needs)}; `kb bench` answers it  "
            f"{question['command']}"
        )
    if not selected:
        raise KbError(
            "no benchmark questions selected"
            + ("; the selected questions need capabilities that `--check` omits" if unrun else ""),
            code=2,
        )
    failed = 0
    for question, expected in selected:
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(shlex.split(question["command"])[1:] + ["--full"])
        rendered = out.getvalue()
        used = answer.tokens(rendered)
        # The baselines measure the alternative search with external tools;
        # `--check` keeps the outcome a function of the graph alone.
        base = None if args.check else baseline_tokens(question["baseline"], root)
        missing = [pattern.pattern for pattern in expected if pattern.search(rendered) is None]
        passed = (
            code == 0
            and not missing
            and used <= question["budget"]
            and (base is None or used < base)
        )
        failed += not passed
        print(
            f"{question['id']:>2}  {'PASS' if passed else 'FAIL'}  {used:>5} tokens, budget "
            f"{question['budget']:>5}, baseline {'-' if base is None else base:>6}  "
            f"{question['command']}"
            + ("" if code == 0 else f"  exit {code}")
            + (f"  missing expected content: {missing!r}" if missing else "")
        )
    return 1 if failed else 0


@_source_read
def command_audit(args, root=repo.ROOT):
    found = checks.audit(compile.cached(root), args.section or checks.AUDIT_SECTIONS)
    for section, issues in found.items():
        for issue in issues:
            print(f"{section}: {issue.path}: {issue.subject}: {issue.message}")
    print("audit: " + ", ".join(f"{len(issues)} {section}" for section, issues in found.items()))
    return 0


@_source_read
def command_coverage(args, root=repo.ROOT):
    from kb import research_coverage

    sys.stdout.write(research_coverage.report(root))
    return 0


def command_project(args, root=repo.ROOT):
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


def command_fmt(args, root=repo.ROOT):
    with lock.held(root):
        for path in store.fmt(root, args.paths):
            print(f"{path.as_posix()}: rewritten")
    return 0


def command_recover(args, root=repo.ROOT):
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


def command_mcp(args, root=repo.ROOT):
    from kb import mcp

    return mcp.serve_stdio()


from kb._cli_parser import build_parser  # noqa: E402
from kb._cli_write import (  # noqa: E402, F401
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


def main(argv=None):
    from neo4j.exceptions import DriverError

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
        return args.handler(args)
    except KbError as error:
        print(f"error: {error}", file=sys.stderr)
        return error.code
    except DriverError as error:
        print(
            f"error: graph connection or configuration failed ({error}); check KB_BOLT and the working-tree instance",
            file=sys.stderr,
        )
        return 6
    except BrokenPipeError:
        # A reader such as `head` closed the output; the rest of it is discarded.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


if __name__ == "__main__":
    sys.exit(main())
