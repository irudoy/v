"""CLI subcommands for validating and querying the firmware architecture model."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

from tools.romviz.architecture_schema import (
    DEFAULT_SOURCE,
    UNATTRIBUTED_STAGE,
    ArchitectureError,
    _display_path,
)


def _describe(architecture, node_id):
    node = architecture.nodes[node_id]
    block = f" [{node.block}]" if node.block else ""
    return f"{node.kind} {node.addr}{block}: {node.label}"


def _print_check(architecture):
    steps = [step for chain in architecture.chains for step in chain.steps]
    support = Counter(step.support for step in steps)
    kinds = Counter(node.kind for node in architecture.nodes.values())
    owned = Counter(node.kind for node in architecture.nodes.values() if node.block)
    print(
        f"architecture {architecture.rom}: {len(architecture.stages)} stages, "
        f"{len(architecture.blocks)} blocks, {len(architecture.endpoints)} endpoints, "
        f"{len(architecture.chains)} chains"
    )
    print(
        f"  functions placed: {owned['function']}/{kinds['function']}; "
        f"maps attributed: {owned['map']}/{kinds['map']}; "
        f"signals attributed: {owned['signal']}/{kinds['signal']}"
    )
    pending = {block.id for block in architecture.blocks if block.stage == UNATTRIBUTED_STAGE}
    maps = [node for node in architecture.nodes.values() if node.kind == "map"]
    open_maps = [node for node in maps if node.block in pending]
    unowned = [node for node in maps if node.block is None]
    print(
        f"  maps without a functional role: {len(open_maps)} in stage "
        f"{UNATTRIBUTED_STAGE} ({sum(node.confidence == 'code' for node in open_maps)} "
        f"at code confidence), {len(unowned)} without a block "
        f"({sum(node.role == 'dead' for node in unowned)} dead)"
    )
    print(
        f"  chain steps: {len(steps)} ({support['ledger']} ledger-bound, "
        f"{support['specification']} specification-bound); "
        f"relations: {len(architecture.edges)}; inter-block flows: {len(architecture.flows)}"
    )


def _command_check(architecture, _args):
    if architecture.errors:
        for error in architecture.errors:
            print(error, file=sys.stderr)
        print(f"architecture gate failed with {len(architecture.errors)} errors", file=sys.stderr)
        return 1
    _print_check(architecture)
    return 0


def _command_blocks(architecture, _args):
    for stage in architecture.stages:
        print(f"{stage.id} ({stage.lane}): {stage.name}")
        for block in architecture.blocks:
            if block.stage != stage.id:
                continue
            members = Counter(node.kind for node in architecture.members(block.id))
            print(
                f"  {block.id}: {block.name} - {members['function']} functions, "
                f"{members['map']} maps, {members['signal'] + members['register']} signals"
            )
    return 0


def _command_block(architecture, args):
    try:
        block = architecture.block(args.block)
    except KeyError:
        print(f"unknown block {args.block}", file=sys.stderr)
        return 1
    print(f"{block.id}: {block.name} (stage {block.stage})")
    print(f"  {block.summary}")
    if block.specs:
        print(f"  specs: {', '.join(block.specs)}")
    for kind in ("function", "map", "axis", "signal", "register", "ram", "io"):
        members = [node for node in architecture.members(block.id) if node.kind == kind]
        if members:
            print(f"  {kind}s:")
            for node in members:
                print(f"    {node.addr}  {node.label}")
    inbound = sorted(
        (flow["weight"], source)
        for (source, target), flow in architecture.flows.items()
        if target == block.id
    )
    outbound = sorted(
        (flow["weight"], target)
        for (source, target), flow in architecture.flows.items()
        if source == block.id
    )
    if inbound:
        print(
            "  inputs from: "
            + ", ".join(f"{name} ({weight})" for weight, name in reversed(inbound))
        )
    if outbound:
        print(
            "  outputs to: "
            + ", ".join(f"{name} ({weight})" for weight, name in reversed(outbound))
        )
    return 0


def _resolve_query(architecture, text):
    matches = architecture.lookup(text)
    if not matches:
        print(f"{text} names no node", file=sys.stderr)
        return None
    return matches[0]


def _command_node(architecture, args):
    node_id = _resolve_query(architecture, args.address)
    if node_id is None:
        return 1
    node = architecture.nodes[node_id]
    print(_describe(architecture, node_id))
    for label, value in (
        ("confidence", node.confidence),
        ("units", node.units),
        ("source", node.source),
    ):
        if value:
            print(f"  {label}: {value}")
    if node.text:
        print(f"  {node.text}")
    for title, edges, pick in (
        ("inputs", architecture.incoming.get(node_id, ()), lambda edge: edge.source),
        ("outputs", architecture.outgoing.get(node_id, ()), lambda edge: edge.target),
    ):
        if edges:
            print(f"  {title}:")
            for edge in sorted(edges, key=lambda edge: (edge.kind, pick(edge))):
                print(
                    f"    {edge.kind:7} {'+'.join(sorted(edge.roles)):18} {_describe(architecture, pick(edge))}"
                )
    return 0


def _command_impact(architecture, args):
    node_id = _resolve_query(architecture, args.address)
    if node_id is None:
        return 1
    print(_describe(architecture, node_id))
    found = False
    for chain in architecture.chains:
        members = {node for step in chain.steps for node in (step.source, step.target, *step.via)}
        if node_id not in members:
            continue
        found = True
        output = architecture.nodes[chain.output].addr
        if node_id == chain.output:
            print(f"  chain {chain.id}: this node is the output ({chain.quantity})")
            continue
        impact = chain.impact.get(node_id)
        if not impact:
            print(f"  chain {chain.id}: no step path from this node reaches output {output}")
            continue
        print(f"  chain {chain.id} ({chain.quantity}): {impact['sign']}")
        for index in impact["steps"]:
            step = chain.steps[index]
            via = (
                f" via {', '.join(architecture.nodes[node].addr for node in step.via)}"
                if step.via
                else ""
            )
            print(
                f"    {architecture.nodes[step.source].addr} -{step.effect}/{step.sign}-> "
                f"{architecture.nodes[step.target].addr}{via}"
                + (f"  ({step.note})" if step.note else "")
            )
    if not found:
        print("  no chain step names this node")
    reach = architecture.downstream(node_id)
    if reach["endpoints"]:
        print(
            "  derived reach, unsigned (relations to the nearest register): "
            + ", ".join(
                f"{endpoint} ({reach['endpointDistance'][endpoint]})"
                for endpoint in reach["endpoints"]
            )
        )
    if reach["blocks"]:
        print(
            "  downstream blocks: "
            + ", ".join(f"{block} ({count})" for block, count in reach["blocks"].most_common(12))
        )
    return 0


def _command_path(architecture, args):
    source = _resolve_query(architecture, args.start)
    target = _resolve_query(architecture, args.end)
    if source is None or target is None:
        return 1
    steps = architecture.path(source, target)
    if steps is None:
        print("no directed data or control path", file=sys.stderr)
        return 1
    print(_describe(architecture, source))
    for edge in steps:
        print(
            f"  -{edge.kind}/{'+'.join(sorted(edge.roles))}-> {_describe(architecture, edge.target)}"
        )
    return 0


def _command_chains(architecture, args):
    for chain in architecture.chains:
        if args.chain and chain.id != args.chain:
            continue
        print(
            f"{chain.id}: {chain.name} -> {chain.quantity} at {architecture.nodes[chain.output].addr}"
        )
        if args.chain:
            print(f"  {chain.summary}")
            for number, step in enumerate(chain.steps, 1):
                via = (
                    f" via {', '.join(architecture.nodes[node].addr for node in step.via)}"
                    if step.via
                    else ""
                )
                print(
                    f"  {number:2}. {_describe(architecture, step.source)}\n"
                    f"      -{step.effect}/{step.sign} [{step.support}]{via}-> "
                    f"{_describe(architecture, step.target)}"
                )
                if step.note:
                    print(f"      {step.note}")
    return 0


def _command_suggest(architecture, args):
    node_ids = None
    if args.address:
        node_ids = []
        for text in args.address:
            node_id = _resolve_query(architecture, text)
            if node_id is None:
                return 1
            node_ids.append(node_id)
    suggestions = architecture.suggestions(node_ids)
    if not suggestions:
        print("every reviewed function is placed")
    for node_id, ranked in suggestions.items():
        print(_describe(architecture, node_id))
        for block, score, reasons in ranked:
            print(f"    {block:24} {score:3}  {', '.join(reasons)}")
        if not ranked:
            print("    no coupled block")
    return 0


def _command_json(architecture, args):
    text = json.dumps(architecture.export(), indent=1, ensure_ascii=False) + "\n"
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


def run_cli(architecture_cls, argv=None, default_source=DEFAULT_SOURCE):
    parser = argparse.ArgumentParser(
        description="Validate and query the firmware architecture model."
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=default_source,
        help=f"architecture source (default: {_display_path(default_source)})",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="run the architecture gate")
    commands.add_parser("blocks", help="list stages and blocks")
    block = commands.add_parser("block", help="show one block")
    block.add_argument("block")
    node = commands.add_parser("node", help="show one node and its relations")
    node.add_argument("address")
    impact = commands.add_parser(
        "impact", help="show the chain impact and downstream reach of a node"
    )
    impact.add_argument("address")
    path = commands.add_parser("path", help="shortest data or control path between two nodes")
    path.add_argument("start", metavar="FROM")
    path.add_argument("end", metavar="TO")
    chains = commands.add_parser("chains", help="list chains or show one chain")
    chains.add_argument("chain", nargs="?")
    suggest = commands.add_parser("suggest", help="rank candidate blocks for unplaced functions")
    suggest.add_argument("address", nargs="*")
    export = commands.add_parser("json", help="write the exported model")
    export.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        architecture = architecture_cls(args.source)
    except ArchitectureError as error:
        for message in error.errors:
            print(message, file=sys.stderr)
        return 1
    handler = {
        "check": _command_check,
        "blocks": _command_blocks,
        "block": _command_block,
        "node": _command_node,
        "impact": _command_impact,
        "path": _command_path,
        "chains": _command_chains,
        "suggest": _command_suggest,
        "json": _command_json,
    }[args.command]
    if args.command not in {"check", "suggest"} and architecture.errors:
        print(
            f"warning: the architecture gate reports {len(architecture.errors)} errors; "
            "run the check command",
            file=sys.stderr,
        )
    return handler(architecture, args)
