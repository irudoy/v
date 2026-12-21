"""Cypher and benchmark command handlers for `kb.cli`."""

from __future__ import annotations

import io
import json
import shlex
import subprocess
import sys
from contextlib import redirect_stdout
from typing import TYPE_CHECKING

from kb import repo
from kb.answer import fit
from kb.repo import KbError

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping, Sequence
    from pathlib import Path


def render(item: object) -> str:
    """A value of a query result in one line: nodes and relationships by key."""
    from neo4j.graph import Node, Relationship  # noqa: PLC0415
    from neo4j.graph import Path as GraphPath  # noqa: PLC0415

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


def _plain(item: object) -> object:
    from neo4j.graph import Node, Relationship  # noqa: PLC0415
    from neo4j.graph import Path as GraphPath  # noqa: PLC0415

    if isinstance(item, Node):
        return {"labels": sorted(item.labels - {"Kb"}), **dict(item)}
    if isinstance(item, Relationship):
        return {
            "type": item.type,
            "from": item.start_node.get("key") if item.start_node is not None else None,
            "to": item.end_node.get("key") if item.end_node is not None else None,
            **dict(item),
        }
    if isinstance(item, GraphPath):
        return [_plain(node) for node in item.nodes]
    if isinstance(item, list):
        return [_plain(entry) for entry in item]
    if isinstance(item, dict):
        return {key: _plain(entry) for key, entry in item.items()}
    return item


def command_cypher(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    from kb import cli  # noqa: PLC0415

    params: dict[str, object] = {}
    for pair in args.param or ():
        name, sep, text = pair.partition("=")
        if not sep or not name:
            raise KbError(f"--param {pair!r} is not <name>=<json value>", code=2)
        try:
            params[name] = json.loads(text)
        except ValueError:
            params[name] = text
    reason = cli.graph.refusal(args.query)
    if reason is not None and reason:
        raise KbError(reason, code=2)
    with cli.reader.session(root, args.no_sync) as session:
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
                cli.budget_of(args, "cypher", root),
                "a narrower query, LIMIT, --budget <tokens>,",
            )
    sys.stdout.write(text)
    return 0


def baseline_tokens(steps: Sequence[Mapping[str, object]], root: Path = repo.ROOT) -> int:
    """Tokens of the output of a question's baseline steps."""
    from kb import cli  # noqa: PLC0415

    total = 0
    for step in steps:
        run_cmd = step["run"]
        if not isinstance(run_cmd, list):
            raise KbError("baseline step requires a command list")
        argv = [str(part) for part in run_cmd]
        result = subprocess.run(argv, cwd=root, capture_output=True, check=False)  # noqa: S603
        if result.returncode not in (0, 1):
            raise KbError(
                f"baseline {shlex.join(argv)} failed: "
                f"{result.stderr.decode(errors='replace').strip()}"
            )
        if step.get("read"):
            for line in result.stdout.decode().splitlines():
                if line.strip():
                    total += cli.answer.tokens((root / line.strip()).read_text(encoding="utf-8"))
        else:
            total += cli.answer.tokens(result.stdout.decode(errors="replace"))
    return total


def command_bench(args: argparse.Namespace, root: Path = repo.ROOT) -> int:
    from kb import cli  # noqa: PLC0415

    config = cli.read.bench(root)
    questions = [
        (question, cli.spec.expectations(question), cli.spec.needs(question))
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
    runnable = [
        (question, expected) for question, expected, needs in selected if not (args.check and needs)
    ]
    for question, needs in unrun:
        sys.stdout.write(
            f"{question['id']:>2}  NOT RUN  needs {', '.join(needs)}; `kb bench` answers it  "
            f"{question['command']}\n"
        )
    if not runnable:
        raise KbError(
            "no benchmark questions selected"
            + ("; the selected questions need capabilities that `--check` omits" if unrun else ""),
            code=2,
        )
    failed = 0
    for question, expected in runnable:
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main([*shlex.split(question["command"])[1:], "--full"])
        rendered = out.getvalue()
        used = cli.answer.tokens(rendered)
        # The baselines measure the alternative search with external tools;
        # `--check` keeps the outcome a function of the graph alone.
        base = None if args.check else cli.baseline_tokens(question["baseline"], root)
        missing = [pattern.pattern for pattern in expected if pattern.search(rendered) is None]
        passed = (
            code == 0
            and not missing
            and used <= question["budget"]
            and (base is None or used < base)
        )
        failed += not passed
        sys.stdout.write(
            f"{question['id']:>2}  {'PASS' if passed else 'FAIL'}  {used:>5} tokens, budget "
            f"{question['budget']:>5}, baseline {'-' if base is None else base:>6}  "
            f"{question['command']}"
            + ("" if code == 0 else f"  exit {code}")
            + (f"  missing expected content: {missing!r}" if missing else "")
            + "\n"
        )
    return 1 if failed else 0
