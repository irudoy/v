"""Argument parser construction for `kb.cli`."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TYPE_CHECKING

from kb import checks, cluster, vocab

if TYPE_CHECKING:
    from types import ModuleType

_REFERENCE = ("ref", "a reference (tools/kb/SPEC.md, section 5.2)")
_MEANING = ("meaning", "the meaning, or its symbol that a search starts from")
_EVIDENCE = "an evidence item as a TOML inline table; repeatable"
_SOURCE = "the layout of the symbol of the meaning that the search starts from"
_ENDS = (
    ("meaning", "the meaning whose file states the link"),
    ("type", "the link type (tools/kb/SPEC.md, section 7.5)"),
    ("to", "the meaning that the link names"),
)


def _add_reader(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    name: str,
    help_text: str,
    *positional: tuple[str, str],
    layout: bool = True,
) -> argparse.ArgumentParser:
    command = commands.add_parser(name, help=help_text)
    for argument, argument_help in positional:
        command.add_argument(argument, help=argument_help)
    if layout:
        command.add_argument("--layout", help="restrict the answer to one layout")
    command.add_argument("--budget", type=int, help="output budget in tokens")
    command.add_argument("--full", action="store_true", help="no budget")
    command.add_argument("--json", action="store_true", help="structured output, no budget")
    command.add_argument(
        "--no-sync", action="store_true", help="fail instead of syncing a stale graph"
    )
    return command


def _add_writer(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    name: str,
    help_text: str,
    *positional: tuple[str, str],
) -> argparse.ArgumentParser:
    command = commands.add_parser(name, help=help_text)
    for argument, argument_help in positional:
        command.add_argument(argument, help=argument_help)
    command.add_argument(
        "--dry-run",
        action="store_true",
        help="check the change and print its diff without writing",
    )
    return command


def _add_admin_commands(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    cli: ModuleType,
) -> None:
    recover = commands.add_parser(
        "recover", help="restore the exact previous files of an incomplete publication"
    )
    mode = recover.add_mutually_exclusive_group()
    mode.add_argument(
        "--status", action="store_true", help="inspect the journal without restoring files"
    )
    mode.add_argument(
        "--dry-run", action="store_true", help="validate recovery without restoring files"
    )
    recover.add_argument("--json", action="store_true")
    recover.set_defaults(handler=cli.command_recover)

    check = commands.add_parser("check", help="run supported model and source checks")
    check.add_argument(
        "--changed",
        action="store_true",
        help="run the checks whose inputs differ from those of their last pass",
    )
    check.add_argument("--only", action="append", help="run one check; repeatable")
    check.set_defaults(handler=cli.command_check)

    sync = commands.add_parser("sync", help="compile the inputs and load the graph")
    sync.add_argument("--full", action="store_true", help="reload every element")
    sync.set_defaults(handler=cli.command_sync)

    manage = commands.add_parser("instance", help="the graph instance of the working tree")
    manage.add_argument("action", choices=("up", "down", "status", "prune"))
    manage.set_defaults(handler=cli.command_instance)

    access = commands.add_parser("guard", help="the saved KB guard override of one session")
    access.add_argument("action", choices=("on", "off", "status"))
    access.add_argument("--session", required=True, help="explicit root session UUID")
    access.add_argument("--json", action="store_true", help="structured saved state")
    access.set_defaults(handler=cli.command_guard)

    cypher = commands.add_parser("cypher", help="a read-only Cypher query")
    cypher.add_argument("query")
    cypher.add_argument(
        "--param", action="append", help="<name>=<value>, the value as JSON or text; repeatable"
    )
    cypher.add_argument("--json", action="store_true", help="structured output, no budget")
    cypher.add_argument("--budget", type=int)
    cypher.add_argument("--full", action="store_true")
    cypher.add_argument(
        "--no-sync", action="store_true", help="fail instead of syncing a stale graph"
    )
    cypher.set_defaults(handler=cli.command_cypher)

    audit = commands.add_parser(
        "audit", help="registry disagreements, claim levels, and chain arithmetic"
    )
    audit.add_argument(
        "--section",
        action="append",
        choices=checks.AUDIT_SECTIONS,
        help="compute and print one section; repeatable",
    )
    audit.set_defaults(handler=cli.command_audit)


def _add_read_commands(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    cli: ModuleType,
) -> None:
    at = _add_reader(commands, "at", "the symbol at an address and the L0 facts there", _REFERENCE)
    at.add_argument(
        "--literal",
        action="store_true",
        help="also list exact exported 32-bit load values equal to the address",
    )
    at.set_defaults(handler=cli.command_at)
    _add_reader(
        commands, "show", "an entity with its symbols, links, and evidence", _REFERENCE
    ).set_defaults(handler=cli.command_show)
    _add_reader(
        commands,
        "where",
        "the symbol or status of a meaning on every layout",
        _REFERENCE,
        layout=False,
    ).set_defaults(handler=cli.command_where)
    impact = _add_reader(commands, "impact", "every entity that depends on a reference", _REFERENCE)
    impact.add_argument("--expand", action="append", help="expand a hub; repeatable")
    impact.add_argument(
        "--include-flags",
        action="store_true",
        help="traverse packed flag bytes and struct base pointers",
    )
    impact.set_defaults(handler=cli.command_impact)
    route = _add_reader(
        commands,
        "path",
        "the shortest typed paths between two entities",
        ("first", "a reference"),
        ("second", "a reference"),
    )
    route.add_argument("--expand", action="append", help="expand a hub; repeatable")
    route.add_argument("--limit", type=int, default=3, help="paths to list (default 3)")
    route.add_argument(
        "--include-flags",
        action="store_true",
        help="traverse packed flag bytes and struct base pointers",
    )
    route.set_defaults(handler=cli.command_path)
    grouped = _add_reader(
        commands,
        "cluster",
        "MAGE community outline of one architecture block",
        ("block", "a block slug or key (e.g. ignition-timing)"),
    )
    grouped.add_argument(
        "--algorithm",
        choices=cluster.ALGORITHMS,
        default="louvain",
        help="community algorithm: louvain (default) or leiden",
    )
    grouped.add_argument(
        "--resolution", type=float, help="resolution parameter for leiden (default 0.05)"
    )
    grouped.add_argument(
        "--include-flags",
        action="store_true",
        help="include packed flag bytes in the clustering subgraph",
    )
    grouped.add_argument(
        "--include-bus",
        action="store_true",
        help="include global broadcast bus signals in the clustering subgraph",
    )
    grouped.add_argument(
        "--auto",
        action="store_true",
        help="ignore curated subblocks and run MAGE community detection",
    )
    grouped.set_defaults(handler=cli.command_cluster)


def _add_query_and_tool_commands(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    cli: ModuleType,
) -> None:
    search = _add_reader(
        commands, "find", "entities ranked by name, former name, title, and summary", layout=False
    )
    search.add_argument("words", nargs="+")
    search.add_argument("--limit", type=int, default=15, help="results to list (default 15)")
    search.set_defaults(handler=cli.command_find)
    _add_reader(commands, "brief", "the state of the knowledge base", layout=False).set_defaults(
        handler=cli.command_brief
    )
    gap = _add_reader(
        commands, "gaps", "required meanings unavailable on a layout, grouped by status"
    )
    gap.add_argument("--feature", help="the meanings that one feature requires")
    gap.add_argument("--catalog", action="store_true", help="parity acceptance and target status")
    gap.add_argument(
        "--census-axes",
        action="store_true",
        help="census axes of tables with a symbol that hold no symbol",
    )
    gap.set_defaults(handler=cli.command_gaps)
    _add_reader(
        commands,
        "log",
        "the history of an entity through renames and redirects",
        _REFERENCE,
        layout=False,
    ).set_defaults(handler=cli.command_log)
    _add_reader(
        commands, "raw", "the registry records of an entity", _REFERENCE, layout=False
    ).set_defaults(handler=cli.command_raw)
    candidates = _add_reader(
        commands,
        "suggest",
        "candidate symbols by evidence channel or architecture blocks",
        layout=False,
    )
    candidates.add_argument("ref", nargs="?", help="the source symbol or meaning")
    candidates.add_argument("--blocks", action="store_true")
    candidates.add_argument("--layout", required=True, help="the target layout")
    candidates.set_defaults(handler=cli.command_suggest)

    bench = commands.add_parser("bench", help="answer the acceptance questions (bench.toml)")
    bench.add_argument("--only", type=int, action="append", help="one question id; repeatable")
    bench.add_argument(
        "--check",
        action="store_true",
        help="exit codes, required content, and budgets of the questions that "
        "need only the graph, without the baselines",
    )
    bench.set_defaults(handler=cli.command_bench)

    code = commands.add_parser("code", help="decompilation or listing of a function")
    code.add_argument(
        "ref",
        help="a function, its meaning, or <layout>:<address> of an "
        "instruction (tools/kb/SPEC.md, section 5.2)",
    )
    code.add_argument("--layout", help="the layout of the symbol of a meaning, or of an address")
    code.add_argument("-l", "--listing", action="store_true", help="add the listing")
    code.add_argument("-f", "--force", action="store_true", help="rerun Ghidra")
    code.add_argument("--budget", type=int)
    code.add_argument("--full", action="store_true")
    code.add_argument(
        "--no-sync", action="store_true", help="fail instead of syncing a stale graph"
    )
    code.set_defaults(handler=cli.command_code)

    coverage = commands.add_parser(
        "coverage", help="render research coverage by image and subsystem"
    )
    coverage.set_defaults(handler=cli.command_coverage)

    render = commands.add_parser("project", help="render the projections that kb generates")
    render.add_argument("paths", nargs="*", help="projection paths of tools/kb/projections.toml")
    render.add_argument(
        "--check",
        action="store_true",
        help="write nothing; exit 1 when a projection differs from its rendering",
    )
    render.set_defaults(handler=cli.command_project)

    rewrite = commands.add_parser("fmt", help="rewrite entity files in canonical form")
    rewrite.add_argument("paths", nargs="*", help="entity files; every file by default")
    rewrite.set_defaults(handler=cli.command_fmt)


def _add_entity_write_commands(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    cli: ModuleType,
) -> None:
    start = _add_writer(
        commands,
        "new",
        "a meaning with the symbol at a location, or a designed entity",
        ("kind", "the kind of the meaning or of the designed entity"),
        ("ref", "<layout>:<address> of the symbol, or the slug of the designed entity"),
    )
    start.add_argument(
        "--name",
        help="the semantic name of the meaning; by default the generated name of the symbol",
    )
    start.add_argument(
        "--evidence",
        action="append",
        help=f"{_EVIDENCE} of the identity of the symbol on its layout; a symbol requires it",
    )
    start.add_argument("--level", choices=vocab.LEVELS, help="the level of the symbol")
    start.add_argument("--note", help="prose about the symbol")
    start.set_defaults(handler=cli.command_new)

    assign = _add_writer(
        commands,
        "set",
        "keys of a meaning, a symbol, a designed entity, or a feature target",
        ("ref", "the meaning, its symbol, or the designed entity"),
    )
    assign.add_argument(
        "assignments",
        nargs="+",
        metavar="key=value",
        help="a TOML value or else a string; an empty value unsets the key, "
        "and a dotted key names a key of a table",
    )
    assign.add_argument(
        "--layout", help="the symbol of a meaning, or the target of a feature, on this layout"
    )
    assign.set_defaults(handler=cli.command_set)

    bind = _add_writer(
        commands,
        "bind",
        "a symbol of a meaning on another layout, with evidence",
        _MEANING,
        ("symbol", "<layout>:<address> of the symbol"),
    )
    bind.add_argument(
        "--evidence",
        action="append",
        help=f"{_EVIDENCE}; by default the strongest item of the candidate at the "
        "symbol that the search finds, as `kb suggest` lists it",
    )
    bind.add_argument("--from", dest="source", help=_SOURCE)
    bind.add_argument("--level", choices=vocab.LEVELS, help="the level of the symbol")
    bind.add_argument("--note", help="prose about the symbol")
    bind.set_defaults(handler=cli.command_bind)

    absent = _add_writer(
        commands, "absent", "status absent with the evidence that removes the mechanism", _MEANING
    )
    absent.add_argument("--layout", required=True)
    absent.add_argument("--evidence", action="append", required=True, help=_EVIDENCE)
    absent.add_argument("--note", help="prose about the status")
    absent.set_defaults(handler=cli.command_absent)

    unresolved = _add_writer(
        commands,
        "unresolved",
        "status unresolved with the method and target of the search",
        _MEANING,
    )
    unresolved.add_argument("--layout", required=True)
    unresolved.add_argument("--from", dest="source", help=_SOURCE)
    unresolved.add_argument(
        "--method", choices=tuple(vocab.EVIDENCE_KINDS), help="the evidence kind of a stated search"
    )
    unresolved.add_argument(
        "--target", help="the location or reference that a stated search looked for"
    )
    unresolved.add_argument("--count", type=int, help="the matches of a stated search")
    unresolved.add_argument(
        "--candidate",
        help="the location of the one match, which cannot be bound; the note states why",
    )
    unresolved.add_argument("--note", help="prose about the status")
    unresolved.set_defaults(handler=cli.command_unresolved)


def _add_relation_write_commands(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    cli: ModuleType,
) -> None:
    link = _add_writer(commands, "link", "a typed link of a meaning to another meaning", *_ENDS)
    link.add_argument(
        "assignments",
        nargs="*",
        metavar="key=value",
        help="a key of the link as a TOML value or else a string",
    )
    link.add_argument("--evidence", action="append", help=_EVIDENCE)
    link.set_defaults(handler=cli.command_link)

    unlink = _add_writer(commands, "unlink", "remove a link from the file of a meaning", *_ENDS)
    unlink.add_argument(
        "assignments",
        nargs="*",
        metavar="key=value",
        help="slot or offset, which choose among the links of one type and target",
    )
    unlink.set_defaults(handler=cli.command_unlink)

    amend = _add_writer(
        commands, "set-link", "mutable properties of one existing owned native link", *_ENDS
    )
    amend.add_argument(
        "assignments",
        nargs="+",
        metavar="key=value",
        help="mutable link keys; an empty value unsets its key",
    )
    amend.add_argument("--slot", help="the exact held slot; absent selects an absent slot")
    amend.add_argument(
        "--offset",
        type=lambda text: int(text, 0),
        help="the exact held integer offset; absent selects an absent offset",
    )
    amend.set_defaults(handler=cli.command_set_link)

    select = _add_writer(
        commands,
        "select",
        "select an existing native relation in an owned ledger row",
        _MEANING,
        ("registry", "the existing ledger registry"),
    )
    select.add_argument("order", type=int, help="the existing nonnegative ledger row order")
    select.add_argument(
        "assignments",
        nargs="+",
        metavar="key=value",
        help="keys of ledger.dependency as TOML values or strings",
    )
    select.set_defaults(handler=cli.command_select)

    merge = _add_writer(
        commands,
        "merge",
        "join another meaning, or another file of one meaning, into a meaning",
        ("meaning", "the meaning that keeps its name, or its symbol that a search starts from"),
        ("other", "the meaning or the meaning file that joins it"),
    )
    merge.add_argument(
        "--evidence",
        action="append",
        help=f"{_EVIDENCE} at the layout of a symbol of the other meaning; by "
        "default the evidence of the search",
    )
    merge.add_argument("--from", dest="source", help=_SOURCE)
    merge.set_defaults(handler=cli.command_merge)

    rename = _add_writer(
        commands,
        "rename",
        "give a meaning a semantic name",
        ("meaning", "the meaning"),
        ("name", "the semantic name"),
    )
    rename.set_defaults(handler=cli.command_rename)


def _add_maintenance_write_commands(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    cli: ModuleType,
) -> None:
    move = _add_writer(
        commands,
        "move",
        "correct the address of a symbol on its layout, or its meaning",
        ("symbol", "the symbol"),
        ("to", "<layout>:<address> of the symbol, or the meaning that it joins"),
    )
    move.add_argument(
        "--legacy-reservation",
        action="store_true",
        help="preserve an existing generated function name after a reviewed "
        "legacy-owner and L0 entry repair; no entity adoption",
    )
    move.add_argument(
        "--evidence", action="append", help=f"{_EVIDENCE}; by default the evidence of the search"
    )
    move.add_argument(
        "--from",
        dest="source",
        help="the layout of the symbol that the search "
        "starts from, of the meaning of the symbol or of the meaning that it "
        "joins; by default the home symbol",
    )
    move.add_argument("--level", choices=vocab.LEVELS, help="the level of the symbol")
    move.add_argument("--note", help="prose about the symbol")
    move.set_defaults(handler=cli.command_move)

    _add_writer(
        commands,
        "apply",
        "a batch of write operations as one change",
        ("batch", "a TOML file of [[op]] tables"),
    ).set_defaults(handler=cli.command_apply)

    retiring = _add_writer(
        commands,
        "retire",
        "make an unused owned entity inactive and reserve its names",
        _REFERENCE,
    )
    retiring.add_argument(
        "--withdraw-ledger",
        action="append",
        metavar="registry:order",
        help="explicitly withdraw every owned ledger selector of a vanished L0 function entry",
    )
    retiring.set_defaults(handler=cli.command_retire)

    rebase = _add_writer(
        commands, "rebase-reviews", "rebind exact unresolved reviews after an L0 export"
    )
    rebase.add_argument("--layout", required=True, help="the layout whose reviews may change")
    rebase.add_argument("--from-l0", required=True, help="the previous exported-data digest")
    rebase.add_argument(
        "--reasons-reviewed",
        action="store_true",
        help="include custom reasons after reviewing their code dependencies",
    )
    rebase.set_defaults(handler=cli.command_rebase_reviews)


def _add_family_command(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    cli: ModuleType,
) -> None:
    onboarding = commands.add_parser(
        "family", help="record a family or image with a stock-bound census"
    )
    operations = onboarding.add_subparsers(dest="operation", required=True)
    for name in ("new", "add"):
        command = operations.add_parser(name)
        command.add_argument("family", help="the stable family id")
        command.add_argument("--image", required=True, help="the registered target image")
        command.add_argument("--layout", required=name == "new", help="a new stable layout id")
        command.add_argument(
            "--dry-run", action="store_true", help="show the publication diff without writing"
        )
        if name == "new":
            mode = command.add_mutually_exclusive_group(required=True)
            mode.add_argument("--census", help="the source-target census report under defs/")
            mode.add_argument(
                "--draft", action="store_true", help="print the proposed family for L0 export"
            )
            command.add_argument(
                "--batch", type=Path, help="initial native symbol bindings for the new layout"
            )
            command.add_argument(
                "--kind",
                choices=("exact-code", "near-code", "distinct-code"),
                default="distinct-code",
            )
            command.add_argument("--mcu", required=True, choices=("SH7058", "SH7059"))
            command.add_argument("--flash-size", required=True, type=lambda text: int(text, 0))
            command.add_argument("--software-id", action="append", required=True)
            command.add_argument("--calibration-region")
            command.add_argument("--exact-range", action="append")
        else:
            command.add_argument(
                "--census", required=True, help="the source-target census report under defs/"
            )
        command.set_defaults(handler=cli.command_family)


def build_parser() -> argparse.ArgumentParser:
    from kb import cli  # noqa: PLC0415

    parser = argparse.ArgumentParser(
        prog="kb", description="Knowledge model and entry point (tools/kb/SPEC.md)."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    _add_admin_commands(commands, cli)
    _add_read_commands(commands, cli)
    _add_query_and_tool_commands(commands, cli)
    _add_entity_write_commands(commands, cli)
    _add_relation_write_commands(commands, cli)
    _add_maintenance_write_commands(commands, cli)
    _add_family_command(commands, cli)
    serve = commands.add_parser(
        "mcp", help="serve the read commands and kb_apply over MCP on stdio"
    )
    serve.set_defaults(handler=cli.command_mcp)
    return parser
