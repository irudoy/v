"""Core schema types, helpers, block derivation, and export for layout architecture views."""

from __future__ import annotations

import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
SPEC_ADDRESS_RE = re.compile(
    r"(?<![0-9A-Za-z_])(?:0x([0-9A-Fa-f]{1,8})"
    r"|(?:thunk_FUN|FUN|DAT|LAB)_([0-9A-Fa-f]{4,8})"
    r"|([0-9A-Fa-f]{8}))(?![0-9A-Za-z_])"
)
EDGE_KINDS = ("data", "control", "call", "access", "pair")
FLOW_KINDS = frozenset({"data", "control"})
REVIEWED_KINDS = ("function", "map", "axis", "signal", "register")
NODE_KINDS = (*REVIEWED_KINDS, "ram", "io", "rom", "other")
KIND_ORDER = {kind: index for index, kind in enumerate(NODE_KINDS)}
_DATA_KINDS = frozenset({"signal", "register", "ram", "io"})


class ChainImpact(TypedDict):
    sign: str | None
    steps: list[int]


class Flow(TypedDict):
    weight: int
    carriers: Counter[str]


def _repo_path(value: str | Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else ROOT / path


def _display_path(path: str | Path) -> str:
    path = Path(path)
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def _normalize(address: str) -> str:
    return f"{int(address, 16):08x}"


def first_sentence(value: str | None, fallback: str = "", limit: int = 96) -> str:
    """Return the first sentence of a statement, shortened to a label."""
    text = " ".join((value or "").strip().split())
    if not text:
        return fallback
    match = re.search(r"(?<=[.!?])\s", text)
    sentence = text[: match.start()] if match is not None else text
    if len(sentence) <= limit:
        return sentence
    return sentence[: limit - 3].rstrip() + "..."


def spec_addresses(text: str) -> set[str]:
    """Return every address a specification names in normalized 8-hex form."""
    found: set[str] = set()
    for match in SPEC_ADDRESS_RE.finditer(text):
        value = next(group for group in match.groups() if group)
        if match.group(3) and not any(character.isdigit() for character in value):
            continue
        found.add(_normalize(value))
    return found


def combine_sign(first: str, second: str) -> str:
    """Compose the signs of two consecutive chain steps."""
    if "none" in (first, second):
        return "none"
    return "positive" if first == second else "negative"


def merge_signs(signs: Iterable[str]) -> str | None:
    """Collapse the composed signs of every path into one impact statement."""
    unique = set(signs)
    if not unique:
        return None
    if len(unique) == 1:
        return next(iter(unique))
    return "mixed"


def chain_domain(identifier: str) -> str:
    """Classify a chain by the subsystem named in its stable identifier."""
    words = set(identifier.split("-"))
    for domain, keywords in (
        ("CVTC / VVEL", {"cvtc", "vvel", "cam"}),
        ("Diagnostics / DTC", {"diagnostic", "diagnostics", "dtc", "monitor"}),
        ("Ignition", {"ignition", "knock", "spark", "dwell"}),
        ("Fuel", {"fuel", "injector", "injection", "lambda", "afr", "mixture"}),
        ("Airflow / MAF", {"airflow", "maf", "load", "apc"}),
        ("Sensors", {"sensor", "speed", "temperature", "pedal", "adc"}),
        ("Actuators", {"actuator", "throttle", "fan", "purge", "relay", "solenoid"}),
    ):
        if words & keywords:
            return domain
    return "Other"


@dataclass
class Node:
    id: str
    kind: str
    addr: str
    label: str
    text: str = ""
    note: str = ""
    confidence: str = ""
    role: str = ""
    units: str = ""
    source: str = ""
    meta: dict[str, object] = field(default_factory=dict)
    block: str | None = None
    pinned: bool = False

    @property
    def reviewed(self) -> bool:
        return self.kind in REVIEWED_KINDS


@dataclass
class Edge:
    source: str
    target: str
    kind: str
    roles: set[str] = field(default_factory=set)
    origins: set[str] = field(default_factory=set)


@dataclass
class Stage:
    id: str
    name: str
    lane: str
    summary: str


@dataclass
class Block:
    id: str
    name: str
    stage: str
    summary: str
    specs: tuple[str, ...]
    functions: tuple[str, ...]
    maps: tuple[str, ...]
    signals: tuple[str, ...]
    generic: bool


@dataclass
class Endpoint:
    id: str
    name: str
    direction: str
    block: str
    peripheral: str
    summary: str
    registers: tuple[str, ...]
    functions: tuple[str, ...]
    specs: tuple[str, ...]


@dataclass
class Step:
    source: str
    target: str
    effect: str
    sign: str
    via: tuple[str, ...]
    note: str
    specs: tuple[str, ...]
    support: str = ""
    research: dict[str, object] | None = None


@dataclass
class Chain:
    id: str
    name: str
    summary: str
    quantity: str
    output: str
    specs: tuple[str, ...]
    steps: list[Step]
    impact: dict[str, ChainImpact] = field(default_factory=dict)


class ArchitectureBase:
    """Shared graph derivation, connectivity, impact analysis, and export logic."""

    rom: str
    source: Path
    summary: str
    nodes: dict[str, Node]
    edges: dict[tuple[str, str, str], Edge]
    outgoing: defaultdict[str, list[Edge]]
    incoming: defaultdict[str, list[Edge]]
    adjacent: defaultdict[str, set[str]]
    stages: list[Stage]
    blocks: list[Block]
    endpoints: list[Endpoint]
    chains: list[Chain]
    flows: dict[tuple[str, str], Flow]
    _spec_cache: dict[str, set[str]]

    def _add_edge(self, source: str, target: str, kind: str, role: str, origin: str) -> None:
        if source == target:
            return
        edge = self.edges.get((source, target, kind))
        if edge is None:
            edge = self.edges[(source, target, kind)] = Edge(source, target, kind)
        edge.roles.add(role)
        edge.origins.add(origin)

    @staticmethod
    def _edge_rule(row_kind: str, role: str, target_kind: str) -> tuple[bool, str] | None:
        """Return (reverse, kind) for one relation role, or None to skip it."""
        target_class = (
            "code"
            if target_kind in {"function", "rom"}
            else "table"
            if target_kind in {"map", "axis"}
            else "data"
        )
        fixed: dict[str, tuple[bool, str]] = {
            "indexed_by": (True, "data"),
            "from_map": (True, "data"),
            "selector": (True, "control"),
            "threshold": (True, "control"),
            "base": (False, "pair"),
        }
        if role in fixed:
            return fixed[role]
        if row_kind == "function":
            function_rules: dict[str, tuple[bool, str]] = {
                "writes": (False, "data"),
                "trace": (False, "call"),
                "consumer": (False, "call") if target_class == "code" else (True, "data"),
            }
            return function_rules.get(role)
        other_rules: dict[str, tuple[bool, str]] = {
            "trace": (False, "access"),
            "writes": (True, "data") if target_class == "code" else (False, "data"),
            "consumer": (False, "data"),
        }
        return other_rules.get(role)

    def _index_edges(self) -> None:
        self.outgoing = defaultdict(list)
        self.incoming = defaultdict(list)
        self.adjacent = defaultdict(set)
        for edge in self.edges.values():
            self.outgoing[edge.source].append(edge)
            self.incoming[edge.target].append(edge)
            self.adjacent[edge.source].add(edge.target)
            self.adjacent[edge.target].add(edge.source)

    def _spec_index(self, spec: str) -> set[str]:
        if spec not in self._spec_cache:
            self._spec_cache[spec] = spec_addresses(_repo_path(spec).read_text(encoding="utf-8"))
        return self._spec_cache[spec]

    def _connected(self, nodes: Sequence[str]) -> bool:
        """Return true when graph relations join the step inside its node set."""
        allowed = set(nodes)
        start, goal = nodes[0], nodes[1]
        seen = {start}
        queue = deque([start])
        while queue:
            current = queue.popleft()
            if current == goal:
                return True
            for neighbor in self.adjacent.get(current, ()):
                if neighbor in allowed and neighbor not in seen:
                    seen.add(neighbor)
                    queue.append(neighbor)
        return False

    @staticmethod
    def _vote(
        owners: Iterable[str | None],
        order: Mapping[str, int],
        generic: set[str],
    ) -> str | None:
        votes = Counter(
            owner for owner in owners if owner is not None and owner and owner not in generic
        )
        if not votes:
            return None
        return min(votes, key=lambda owner: (-votes[owner], order[owner]))

    def _function_owner(self, node_id: str) -> str | None:
        node = self.nodes[node_id]
        return node.block if node.kind == "function" else None

    def _pin_declared_blocks(self) -> None:
        for block in self.blocks:
            for node_id in (*block.functions, *block.maps, *block.signals):
                node = self.nodes[node_id]
                node.block = block.id
                node.pinned = True
        for endpoint in self.endpoints:
            for node_id in endpoint.registers:
                node = self.nodes[node_id]
                if not node.pinned:
                    node.block = endpoint.block
                    node.pinned = True

    def _derive_map_and_axis_blocks(self, order: Mapping[str, int], generic: set[str]) -> None:
        for node in self.nodes.values():
            if node.pinned or node.kind != "map":
                continue
            readers = [
                self._function_owner(edge.target)
                for edge in self.outgoing.get(node.id, ())
                if edge.kind in FLOW_KINDS
            ]
            node.block = self._vote(readers, order, generic) or self._vote(
                [self._function_owner(other) for other in self.adjacent.get(node.id, ())],
                order,
                generic,
            )
        for node in self.nodes.values():
            if node.pinned or node.kind != "axis":
                continue
            owners = [
                self.nodes[edge.target].block
                for edge in self.outgoing.get(node.id, ())
                if self.nodes[edge.target].kind == "map"
            ]
            node.block = self._vote(owners, order, generic) or self._vote(
                [self._function_owner(other) for other in self.adjacent.get(node.id, ())],
                order,
                generic,
            )

    def _derive_data_blocks(self, order: Mapping[str, int], generic: set[str]) -> None:
        pending: list[Node] = []
        for node in self.nodes.values():
            if node.pinned or node.kind not in _DATA_KINDS:
                continue
            writers = [
                self._function_owner(edge.source)
                for edge in self.incoming.get(node.id, ())
                if edge.kind == "data"
            ]
            node.block = self._vote(writers, order, generic)
            if node.block is None:
                pending.append(node)
        changed = True
        while changed:
            changed = False
            for node in pending:
                if node.block is not None:
                    continue
                sources = [
                    self.nodes[edge.source].block
                    for edge in self.incoming.get(node.id, ())
                    if edge.kind == "data" and self.nodes[edge.source].kind in _DATA_KINDS
                ]
                owner = self._vote(sources, order, generic)
                if owner is not None:
                    node.block = owner
                    changed = True
        for node in pending:
            if node.block is None and node.kind in {"register", "io"}:
                node.block = self._vote(
                    [
                        self._function_owner(edge.target)
                        for edge in self.outgoing.get(node.id, ())
                        if edge.kind in FLOW_KINDS
                    ],
                    order,
                    generic,
                )

    def _derive_blocks(self) -> None:
        order = {block.id: index for index, block in enumerate(self.blocks)}
        generic = {block.id for block in self.blocks if block.generic}
        self._pin_declared_blocks()
        self._derive_map_and_axis_blocks(order, generic)
        self._derive_data_blocks(order, generic)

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
            downstream = ArchitectureBase._resolve_chain_signs(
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

    def members(self, block_id: str) -> list[Node]:
        return sorted(
            (node for node in self.nodes.values() if node.block == block_id),
            key=lambda node: (KIND_ORDER[node.kind], node.addr),
        )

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
            "ledgers": {},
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
