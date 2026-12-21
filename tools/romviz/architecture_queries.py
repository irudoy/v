"""Flows, impact analysis, graph queries, and JSON export for Architecture."""

from __future__ import annotations

import re
from collections import Counter, defaultdict, deque
from typing import TYPE_CHECKING

from tools.romviz.architecture_schema import (
    EDGE_KINDS,
    FLOW_KINDS,
    KIND_ORDER,
    Block,
    Chain,
    ChainImpact,
    DownstreamResult,
    Edge,
    Endpoint,
    Flow,
    Ledgers,
    Node,
    Stage,
    Step,
    _display_path,
    _normalize,
    chain_domain,
    combine_sign,
    merge_signs,
)

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path


class _ArchitectureQueryMixin:
    """Mixin implementing derived flows, chain impact, graph queries, and export."""

    if TYPE_CHECKING:
        rom: str
        source: Path
        summary: str
        ledgers: Ledgers
        nodes: dict[str, Node]
        edges: dict[tuple[str, str, str], Edge]
        outgoing: defaultdict[str, list[Edge]]
        adjacent: defaultdict[str, set[str]]
        stages: list[Stage]
        blocks: list[Block]
        endpoints: list[Endpoint]
        chains: list[Chain]
        flows: dict[tuple[str, str], Flow]

        def _spec_index(self, spec: str) -> set[str]: ...

    def _derive_flows(self) -> dict[tuple[str, str], Flow]:
        generic = {block.id for block in self.blocks if block.generic}
        flows: dict[tuple[str, str], Flow] = {}
        for edge in self.edges.values():
            if edge.kind not in FLOW_KINDS:
                continue
            source = self.nodes[edge.source]
            target = self.nodes[edge.target]
            if source.block is None or target.block is None or source.block == target.block:
                continue
            if source.block in generic or target.block in generic:
                continue
            carrier = edge.source if source.kind != "function" else edge.target
            key = (source.block, target.block)
            flow = flows.setdefault(key, {"weight": 0, "carriers": Counter()})
            flow["weight"] += 1
            flow["carriers"][carrier] += 1
        return flows

    @staticmethod
    def _resolve_chain_signs(
        chain: Chain,
        following: defaultdict[str, list[tuple[int, Step]]],
        memo: dict[str, dict[str, set[int]]],
        node: str,
        stack: tuple[str, ...] = (),
    ) -> dict[str, set[int]]:
        if node == chain.output:
            return {"positive": set()}
        if node in memo:
            return memo[node]
        if node in stack:
            return {}
        result: defaultdict[str, set[int]] = defaultdict(set)
        for index, step in following[node]:
            downstream = _ArchitectureQueryMixin._resolve_chain_signs(
                chain, following, memo, step.target, (*stack, node)
            )
            for sign, used in downstream.items():
                composed = combine_sign(step.sign, sign)
                result[composed] |= used | {index}
        memo[node] = dict(result)
        return memo[node]

    def _chain_impact(self, chain: Chain) -> dict[str, ChainImpact]:
        following: defaultdict[str, list[tuple[int, Step]]] = defaultdict(list)
        for index, step in enumerate(chain.steps):
            following[step.source].append((index, step))
        memo: dict[str, dict[str, set[int]]] = {}
        collected: defaultdict[str, defaultdict[str, set[int]]] = defaultdict(
            lambda: defaultdict(set)
        )
        for index, step in enumerate(chain.steps):
            for node in (step.source, step.target):
                if node != chain.output:
                    for sign, used in self._resolve_chain_signs(
                        chain, following, memo, node
                    ).items():
                        collected[node][sign] |= used
            # A function named in `via` performs its step: its calibration acts
            # with the step sign composed with the downstream sign of the target.
            target_signs = self._resolve_chain_signs(chain, following, memo, step.target)
            for sign, used in target_signs.items():
                composed = combine_sign(step.sign, sign)
                for via_node in step.via:
                    if via_node != chain.output:
                        collected[via_node][composed] |= used | {index}
        return {
            node: {
                "sign": merge_signs(paths),
                "steps": sorted(set().union(*paths.values())),
            }
            for node, paths in sorted(collected.items())
            if paths
        }

    # Queries.

    def block(self, identifier: str) -> Block:
        for block in self.blocks:
            if block.id == identifier:
                return block
        raise KeyError(identifier)

    def members(self, block_id: str) -> list[Node]:
        return sorted(
            (node for node in self.nodes.values() if node.block == block_id),
            key=lambda node: (KIND_ORDER[node.kind], node.addr),
        )

    def lookup(self, text: str) -> list[str]:
        """Resolve a query token to node ids, accepting 0x and FUN_ forms."""
        text = text.strip()
        match = re.fullmatch(
            r"(?:(function|map|axis|signal|register|ram|io|rom|other):)?(?:0x|FUN_|DAT_)?([0-9A-Fa-f]{1,8})",
            text,
        )
        if not match:
            return []
        prefix, value = match.groups()
        addr = _normalize(value)
        if prefix:
            node_id = f"{prefix}:{addr}"
            return [node_id] if node_id in self.nodes else []
        return sorted(
            (node_id for node_id, node in self.nodes.items() if node.addr == addr),
            key=lambda node_id: KIND_ORDER[self.nodes[node_id].kind],
        )

    def _relay(self, node_id: str) -> bool:
        """Shared kernels and the scheduler serve every block, so a derived
        path through them does not describe a data flow of the callers."""
        node = self.nodes[node_id]
        if node.kind != "function" or node.block is None:
            return True
        return not any(block.generic for block in self.blocks if block.id == node.block)

    def downstream(self, node_id: str, limit: int = 40) -> DownstreamResult:
        """Breadth-first data and control reach toward the actuator endpoints."""
        endpoints: defaultdict[str, set[str]] = defaultdict(set)
        for endpoint in self.endpoints:
            if endpoint.direction in {"output", "bidirectional"}:
                for register in endpoint.registers:
                    endpoints[register].add(endpoint.id)
        distance = {node_id: 0}
        queue = deque([node_id])
        reached: list[str] = []
        while queue:
            current = queue.popleft()
            if distance[current] >= limit or (current != node_id and not self._relay(current)):
                continue
            for edge in self.outgoing.get(current, ()):
                if edge.kind not in FLOW_KINDS or edge.target in distance:
                    continue
                distance[edge.target] = distance[current] + 1
                queue.append(edge.target)
                reached.append(edge.target)
        blocks = Counter(block for node in reached if (block := self.nodes[node].block) is not None)
        hits: dict[str, int] = {}
        for node in reached:
            for endpoint in endpoints.get(node, ()):
                hits.setdefault(endpoint, distance[node])
        ordered = sorted(hits, key=lambda endpoint: (hits[endpoint], endpoint))
        return {
            "distance": distance,
            "blocks": blocks,
            "endpoints": ordered,
            "endpointDistance": hits,
        }

    def path(self, source: str, target: str) -> list[Edge] | None:
        previous: dict[str, tuple[str, Edge] | None] = {source: None}
        queue = deque([source])
        while queue:
            current = queue.popleft()
            if current == target:
                break
            if current != source and not self._relay(current):
                continue
            for edge in self.outgoing.get(current, ()):
                if edge.kind in FLOW_KINDS and edge.target not in previous:
                    previous[edge.target] = (current, edge)
                    queue.append(edge.target)
        if target not in previous:
            return None
        steps: list[Edge] = []
        current = target
        while (prev := previous[current]) is not None:
            parent, edge = prev
            steps.append(edge)
            current = parent
        return list(reversed(steps))

    def suggestions(
        self,
        node_ids: Iterable[str] | None = None,
    ) -> dict[str, list[tuple[str, int, list[str]]]]:
        """Rank candidate blocks for functions by ledger coupling and spec mentions."""
        placed = {node for block in self.blocks for node in block.functions}
        targets: Iterable[str] = (
            sorted(
                node_id
                for node_id, node in self.nodes.items()
                if node.kind == "function" and node_id not in placed
            )
            if node_ids is None
            else node_ids
        )
        generic = {block.id for block in self.blocks if block.generic}
        result: dict[str, list[tuple[str, int, list[str]]]] = {}
        for node_id in targets:
            votes: Counter[str] = Counter()
            reasons: defaultdict[str, list[str]] = defaultdict(list)
            for neighbor in self.adjacent.get(node_id, ()):
                other = self.nodes[neighbor]
                if other.block is None:
                    continue
                weight = 2 if other.kind == "function" else 1
                votes[other.block] += weight
                reasons[other.block].append(other.addr)
            addr = self.nodes[node_id].addr
            for block in self.blocks:
                if any(addr in self._spec_index(spec) for spec in block.specs):
                    votes[block.id] += 1
                    reasons[block.id].append("spec")
            ranked = sorted(
                votes.items(),
                key=lambda item: (item[0] in generic, -item[1], item[0]),
            )
            result[node_id] = [
                (block, score, sorted(set(reasons[block]))[:6]) for block, score in ranked[:3]
            ]
        return result

    # Export.

    def export(self) -> dict[str, object]:
        """Return the JSON model that the atlas and agents consume."""
        ordered = sorted(self.nodes.values(), key=lambda node: (KIND_ORDER[node.kind], node.addr))
        index = {node.id: position for position, node in enumerate(ordered)}
        edge_rows = sorted(
            (
                index[edge.source],
                index[edge.target],
                EDGE_KINDS.index(edge.kind),
                "+".join(sorted(edge.roles)),
            )
            for edge in self.edges.values()
        )
        roles = sorted({row[3] for row in edge_rows})
        role_index = {role: position for position, role in enumerate(roles)}
        stage_order = {stage.id: position for position, stage in enumerate(self.stages)}

        def node_row(node: Node) -> dict[str, object]:
            optional = {
                key: value
                for key, value in (
                    ("text", node.text),
                    ("note", node.note),
                    ("confidence", node.confidence),
                    ("role", node.role),
                    ("units", node.units),
                    ("source", node.source),
                    ("block", node.block),
                )
                if value is not None and value
            }
            row: dict[str, object] = {
                "id": node.id,
                "kind": node.kind,
                "addr": node.addr,
                "label": node.label,
                **optional,
            }
            meta = {key: value for key, value in node.meta.items() if value}
            if meta:
                row["meta"] = meta
            if node.pinned:
                row["pinned"] = True
            return row

        def block_row(block: Block) -> dict[str, object]:
            members = self.members(block.id)
            row: dict[str, object] = {
                "id": block.id,
                "name": block.name,
                "stage": block.stage,
                "summary": block.summary,
                "specs": list(block.specs),
                "generic": block.generic,
                "members": [index[node.id] for node in members],
            }
            if not any(node.kind == "function" for node in members):
                row["inventory"] = [
                    index[node.id]
                    for node in members
                    if node.kind in {"map", "axis", "signal", "register"}
                ]
            return row

        return {
            "id": self.rom,
            "source": _display_path(self.source),
            "summary": self.summary,
            "ledgers": {key: _display_path(path) for key, path in self.ledgers.paths.items()},
            "edgeKinds": list(EDGE_KINDS),
            "edgeRoles": roles,
            "stages": [
                {"id": stage.id, "name": stage.name, "lane": stage.lane, "summary": stage.summary}
                for stage in self.stages
            ],
            "blocks": [
                block_row(block)
                for block in sorted(self.blocks, key=lambda block: stage_order.get(block.stage, 0))
            ],
            "nodes": [node_row(node) for node in ordered],
            "edges": [
                [source, target, kind, role_index[role]] for source, target, kind, role in edge_rows
            ],
            "flows": [
                {
                    "from": source,
                    "to": target,
                    "weight": flow["weight"],
                    "carriers": [
                        index[node]
                        for node, _count in sorted(
                            flow["carriers"].items(),
                            key=lambda item: (-item[1], item[0]),
                        )
                    ],
                }
                for (source, target), flow in sorted(self.flows.items())
            ],
            "endpoints": [
                {
                    "id": endpoint.id,
                    "name": endpoint.name,
                    "direction": endpoint.direction,
                    "block": endpoint.block,
                    "peripheral": endpoint.peripheral,
                    "summary": endpoint.summary,
                    "registers": [index[node] for node in endpoint.registers],
                    "functions": [index[node] for node in endpoint.functions],
                    "specs": list(endpoint.specs),
                }
                for endpoint in self.endpoints
            ],
            "chains": [
                {
                    "id": chain.id,
                    "name": chain.name,
                    "domain": chain_domain(chain.id),
                    "summary": chain.summary,
                    "quantity": chain.quantity,
                    "output": index[chain.output],
                    "specs": list(chain.specs),
                    "steps": [
                        {
                            "from": index[step.source],
                            "to": index[step.target],
                            "effect": step.effect,
                            "sign": step.sign,
                            "via": [index[node] for node in step.via],
                            "note": step.note,
                            "support": step.support,
                            "specs": list(step.specs),
                            **(
                                {"research": step.research}
                                if step.research is not None and step.research
                                else {}
                            ),
                        }
                        for step in chain.steps
                    ],
                    "impact": {
                        str(index[node]): value for node, value in sorted(chain.impact.items())
                    },
                }
                for chain in self.chains
            ],
        }
