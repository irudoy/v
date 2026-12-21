"""Layout-specific architecture view constructed from one kb graph snapshot."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Any, cast

from kb import cluster as kb_cluster
from kb import graph, repo, vocab
from tools.romviz import architecture as architecture_model

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from tools.romviz.graph_atlas import Knowledge

EDITOR_FIELDS = ("name", "category", "view", "emit")
ANNOTATION_KINDS = frozenset({"fn", "tbl", "axis"})
NON_VVEL_LAYOUTS = frozenset({"7mfk", "jk00c", "jk00d", "jl20a"})
NODE_KINDS = {
    "fn": "function",
    "ram": "signal",
    "reg": "register",
    "tbl": "map",
    "axis": "axis",
    "const": "rom",
    "hook": "rom",
    "did": "rom",
    "dtc": "rom",
}
PREFIXES = {"fn": "function", "ram": "signal", "reg": "register", "tbl": "map", "axis": "axis"}
LINK_RULES = {
    "WRITER": (True, "data", "writes"),
    "READER": (False, "data", "consumer"),
    "INPUT": (True, "data", "input"),
    "COPY": (True, "data", "copy"),
    "INDEX": (True, "data", "index"),
    "AXIS": (True, "data", "axis"),
    "LOOKUP": (True, "data", "lookup"),
    "SELECTOR": (True, "control", "selector"),
    "THRESHOLD": (True, "control", "threshold"),
    "BASE": (False, "pair", "base"),
    "TARGET": (False, "control", "target"),
    "SOURCE": (True, "data", "source"),
    "MONITOR": (True, "control", "monitor"),
}


def identifier(key: str) -> str:
    return key.split("/", maxsplit=1)[0].replace("_", "-")


def text(value: str | list[str] | None) -> str:
    return "\n".join(value) if isinstance(value, list) else value or ""


def readable_name(name: str) -> str:
    """A semantic meaning name as words; a generated name reads as nothing."""
    if not name or vocab.GENERATED_NAME.fullmatch(name):
        return ""
    words = name.replace("_", " ")
    return words[:1].upper() + words[1:]


def node_title(facts: Mapping[str, Any], symbol: Mapping[str, Any], meaning: str) -> str:
    """The editor name, the title, a semantic meaning name, or the first summary sentence."""
    props = {**facts, **symbol}
    editor = props.get("editor") or {}
    # The editor name is the name a tuner knows; a summary sentence is the
    # last resort because it rarely fits a diagram box.
    return text(
        editor.get("name")
        or props.get("title")
        or readable_name(facts["name"])
        or architecture_model.first_sentence(
            text(props.get("summary", "")), symbol.get("name") or meaning
        )
    )


def _maps_by_function(found: Mapping[str, Any]) -> dict[int, set[int]]:
    maps_by_fn: dict[int, set[int]] = defaultdict(set)
    for src, dst, kind_idx, _role_idx in found["edges"]:
        if (
            architecture_model.EDGE_KINDS[kind_idx] in ("data", "control")
            and found["nodes"][src]["kind"] in ("map", "axis")
            and found["nodes"][dst]["kind"] == "function"
        ):
            maps_by_fn[dst].add(src)
    return maps_by_fn


def _standalone_cluster(
    block_row: Mapping[str, Any],
    nodes: list[dict[str, Any]],
    assigned: set[int],
    maps_by_fn: Mapping[int, set[int]],
) -> dict[str, Any] | None:
    standalone = [
        idx
        for idx in block_row["members"]
        if nodes[idx]["kind"] == "function" and idx not in assigned
    ]
    if not standalone:
        return None
    maps = sorted({mp for fn in standalone for mp in maps_by_fn.get(fn, ())})
    return {
        "id": "isolated",
        "slug": "standalone",
        "label": "Standalone functions",
        "curated": False,
        "isolated": True,
        "members": standalone,
        "coordinators": standalone[:1],
        "maps": maps,
    }


def _auto_clusters(
    raw_clusters: Mapping[str, Any],
    index_by_id: Mapping[str, int],
    member_set: set[int],
    maps_by_fn: Mapping[int, set[int]],
) -> tuple[list[dict[str, Any]], set[int]]:
    clusters_out: list[dict[str, Any]] = []
    assigned: set[int] = set()
    for entry in raw_clusters["clusters"]:
        members = [
            index_by_id[f"function:{addr:08x}"]
            for addr in entry["members"]
            if f"function:{addr:08x}" in index_by_id
            and index_by_id[f"function:{addr:08x}"] in member_set
        ]
        if not members:
            continue
        assigned.update(members)
        coordinators = [
            index_by_id[f"function:{addr:08x}"]
            for addr in entry["coordinators"]
            if f"function:{addr:08x}" in index_by_id
            and index_by_id[f"function:{addr:08x}"] in member_set
        ]
        maps = sorted({mp for fn in members for mp in maps_by_fn.get(fn, ())})
        clusters_out.append(
            {
                "id": entry["id"],
                "slug": entry["slug"],
                "label": entry["label"],
                "curated": bool(entry.get("curated")),
                "isolated": False,
                "members": members,
                "coordinators": coordinators or members[:1],
                "maps": maps,
            }
        )
    return clusters_out, assigned


class _EmptyLedgers(architecture_model.Ledgers):
    def __init__(self) -> None:
        self.paths: dict[str, Path] = {}


class LayoutArchitecture(architecture_model.Architecture):
    """The existing view schema with nodes from one layout's real symbols."""

    def __init__(self, knowledge: Knowledge, layout: str, images: Iterable[str] = ()) -> None:
        self.knowledge = knowledge
        self.rom = layout
        self.images = tuple(images)
        # One image of the group decides applicability for all of them; the
        # bindings of a shared view name no single image.
        self.probe = self.images[0] if self.images else None
        self.image = self.probe if len(self.images) == 1 else None
        self.view_key = "+".join(self.images) or layout
        self.source = repo.ROOT / "tools/kb"
        names = (
            ", ".join(self.images[:-1]) + f" and {self.images[-1]}"
            if len(self.images) > 1
            else "".join(self.images)
        )
        self.summary = (
            f"Architecture from symbols applicable to {names} in layout {layout}."
            if names
            else f"Architecture from the bound symbols of layout {layout}."
        )
        self.ledgers = _EmptyLedgers()
        self.errors: list[str] = []
        self.nodes: dict[str, architecture_model.Node] = {}
        self.edges: dict[tuple[str, str, str], architecture_model.Edge] = {}
        self._spec_cache: dict[str, set[str]] = {}
        self.by_meaning: dict[str, str] = {}
        self.by_symbol: dict[str, str] = {}
        self.access_masks: dict[tuple[str, str], tuple[int, int]] = {}
        self._build_nodes(knowledge, layout)
        self._graph_edges()
        self.edges = dict(sorted(self.edges.items()))
        self._index_edges()
        self.stages = [
            architecture_model.Stage(
                identifier(item["key"]),
                item.get("title", ""),
                item.get("lane", "flow"),
                text(item.get("summary")),
            )
            for item in self._entities("stage")
        ]
        self.endpoints = self._endpoints()
        self.blocks = self._blocks()
        self.chains, self.chain_availability = self._chains()
        self._derive_blocks()
        self.flows = self._derive_flows()
        for chain in self.chains:
            chain.impact = self._chain_impact(chain)

    def _build_nodes(self, knowledge: Knowledge, layout: str) -> None:
        for meaning, symbols in sorted(knowledge.symbols.items()):
            if layout not in symbols:
                continue
            symbol, facts = symbols[layout], knowledge.meanings[meaning]
            binding = self.binding(meaning)
            if binding["symbol"] is None:
                continue
            props = {**facts, **symbol}
            kind, address = symbol["kind"], f"{symbol['address']:08x}"
            node_id = f"{PREFIXES.get(kind, kind)}:{address}"
            editor = props.get("editor") or {}
            carrier_info = (
                knowledge.carriers.get(layout, {}).get(symbol["address"]) if kind == "ram" else None
            )
            self.nodes[node_id] = architecture_model.Node(
                node_id,
                NODE_KINDS[kind],
                address,
                node_title(facts, symbol, meaning),
                text(props.get("summary")),
                text(props.get("note")),
                props.get("level", ""),
                props.get("role", ""),
                props.get("unit", ""),
                ", ".join(facts.get("src", [])),
                meta={
                    "binding": binding,
                    "kbKind": kind,
                    "carrierRole": carrier_info["role"] if carrier_info is not None else None,
                    "summaryLayout": layout if "summary" in symbol else facts.get("home"),
                    "noteLayout": layout if "note" in symbol else facts.get("home"),
                    "scale": props.get("scale"),
                    "scaleConfidence": props.get("scale_level"),
                    "contract": props.get("contract"),
                    "contractConfidence": props.get("contract_level"),
                    "editor": {key: editor[key] for key in EDITOR_FIELDS if key in editor},
                    "shape": {
                        key: props[key]
                        for key in ("width", "signed", "storage", "cols", "rows", "points", "count")
                        if key in props
                    },
                },
                block=identifier(facts["block"]) if facts.get("block") else None,
            )
            self.by_meaning[meaning] = node_id
            self.by_symbol[symbol["key"]] = node_id

    def _entities(self, kind: str) -> list[dict[str, Any]]:
        return sorted(
            (row for row in self.knowledge.entities.values() if row["kind"] == kind),
            key=lambda row: (row.get("order", 0), row["key"]),
        )

    def _add_call_edges(self) -> None:
        for row in self.knowledge.calls:
            if row["layout"] != self.rom:
                continue
            first = self.by_symbol.get(f"{self.rom}-{row['source']:08x}/fn")
            second = self.by_symbol.get(f"{self.rom}-{row['target']:08x}/fn")
            if first is not None and second is not None:
                self._add_edge(first, second, "call", "calls", "L0")

    def _add_access_edges(self) -> None:
        store_modes = set(graph.STORE_MODES)
        load_modes = set(graph.LOAD_MODES)
        for row in self.knowledge.accesses:
            first, second = self.by_symbol.get(row["source"]), self.by_symbol.get(row["target"])
            if first is None or second is None:
                continue
            modes = set(row.get("modes") or [])
            rm, wm = row.get("read_mask"), row.get("write_mask")
            if rm is not None or wm is not None:
                prev_r, prev_w = self.access_masks.get((first, second), (0, 0))
                self.access_masks[(first, second)] = (prev_r | (rm or 0), prev_w | (wm or 0))
            producer = row.get("producer", "access")
            origin = "L0 export" if producer == "l0" else f"L0 {producer}"
            if modes & store_modes:
                self._add_edge(first, second, "data", "writes", origin)
            if modes & load_modes:
                # A literal or a parameter proves a reference, not a load
                # from the referenced address or a physical computation.
                actual_load = modes & {"load", "read", "update", "read_write"}
                self._add_edge(
                    second,
                    first,
                    "data" if actual_load else "access",
                    "reads" if actual_load else "references",
                    origin,
                )

    def _add_link_edges(self) -> None:
        for row in self.knowledge.links:
            if row["from"] not in self.by_symbol or row["to"] not in self.by_symbol:
                continue
            first, second = self.by_symbol[row["from"]], self.by_symbol[row["to"]]
            rule = LINK_RULES.get(row["kind"])
            origin = "verified claim" if row["props"].get("verified") else "unverified claim"
            if row["kind"] == "DEPENDS":
                for role in row["props"].get("role", []):
                    dep_rule = self._edge_rule(
                        self.nodes[first].kind, role, self.nodes[second].kind
                    )
                    if dep_rule:
                        reverse, kind = dep_rule
                        self._add_edge(
                            second if reverse else first,
                            first if reverse else second,
                            kind,
                            role,
                            origin,
                        )
            elif rule:
                reverse, kind, role = rule
                self._add_edge(
                    second if reverse else first, first if reverse else second, kind, role, origin
                )

    def _graph_edges(self) -> None:
        self._add_call_edges()
        self._add_access_edges()
        self._add_link_edges()

    def _blocks(self) -> list[architecture_model.Block]:
        found: list[architecture_model.Block] = []
        endpoint_blocks = {endpoint.block for endpoint in self.endpoints}
        for item in self._entities("block"):
            block = identifier(item["key"])
            members = [node for node in self.nodes.values() if node.block == block]
            if (
                item.get("home", "7mfk") not in ("7mfk", self.rom)
                and not members
                and block not in endpoint_blocks
            ):
                continue
            stages = self.knowledge.refs[item["key"]]["STAGE"]
            found.append(
                architecture_model.Block(
                    block,
                    item.get("title", ""),
                    identifier(stages[0]),
                    text(item.get("summary")),
                    tuple(item.get("specs", [])),
                    tuple(node.id for node in members if node.kind == "function"),
                    tuple(node.id for node in members if node.kind in ("map", "axis")),
                    tuple(node.id for node in members if node.kind in ("signal", "register")),
                    bool(item.get("generic")),
                )
            )
        return found

    def _endpoints(self) -> list[architecture_model.Endpoint]:
        found: list[architecture_model.Endpoint] = []
        for item in self._entities("endpoint"):
            if "layouts" in item and self.rom not in item["layouts"]:
                continue
            refs = self.knowledge.refs[item["key"]]
            registers = tuple(
                self.by_meaning[key] for key in refs["REGISTER"] if key in self.by_meaning
            )
            functions = tuple(
                self.by_meaning[key] for key in refs["FUNCTION"] if key in self.by_meaning
            )
            if not registers and not functions:
                continue
            found.append(
                architecture_model.Endpoint(
                    identifier(item["key"]),
                    item.get("title", ""),
                    item.get("direction", "input"),
                    identifier(refs["BLOCK"][0]),
                    item.get("peripheral", ""),
                    text(item.get("summary")),
                    registers,
                    functions,
                    tuple(item.get("specs", [])),
                )
            )
        return found

    def _chain_applicable(
        self, item: Mapping[str, Any], chain_id: str, local_ids: set[str]
    ) -> bool:
        if self.rom in NON_VVEL_LAYOUTS and "vvel" in chain_id.split("-"):
            return False
        if "layouts" in item and self.rom not in item["layouts"]:
            return False
        return not (
            self.rom == "1nd"
            and chain_id.endswith("-1me3b")
            and (chain_id.removesuffix("-1me3b") + "-1nd" in local_ids)
        )

    def _build_chain_steps(
        self, item: Mapping[str, Any], rows: list[dict[str, Any]]
    ) -> tuple[list[architecture_model.Step], set[str]]:
        steps: list[architecture_model.Step] = []
        missing: set[str] = set()
        for row in rows:
            props, refs = row["props"], self.knowledge.step_refs[row["props"]["key"]]
            required = [*refs["FROM"], *refs["TO"], *refs["THROUGH"]]
            absent = [key for key in required if key not in self.by_meaning]
            missing.update(absent)
            if absent or not refs["FROM"] or not refs["TO"]:
                continue
            step = architecture_model.Step(
                self.by_meaning[refs["FROM"][0]],
                self.by_meaning[refs["TO"][0]],
                props["effect"],
                props["sign"],
                tuple(self.by_meaning[key] for key in refs["THROUGH"]),
                text(props.get("note")),
                tuple(props.get("specs", [])),
                "claim",
                props.get("research"),
            )
            members = (step.source, step.target, *step.via)
            if self._connected(members):
                step.support = "graph"
            elif self.rom == item.get("home", "7mfk"):
                addresses = {self.nodes[key].addr for key in members}
                if any(
                    addresses <= self._spec_index(spec)
                    for spec in (*step.specs, *item.get("specs", []))
                ):
                    step.support = "specification"
            steps.append(step)
        return steps, missing

    def _chains(self) -> tuple[list[architecture_model.Chain], list[dict[str, Any]]]:
        found: list[architecture_model.Chain] = []
        availability: list[dict[str, Any]] = []
        items = self._entities("chain")
        local_ids = {
            identifier(item["key"])
            for item in items
            if item.get("home") == self.rom and self.rom in item.get("layouts", [self.rom])
        }
        for item in items:
            chain_id = identifier(item["key"])
            if not self._chain_applicable(item, chain_id, local_ids):
                continue
            home = item.get("home", "7mfk")
            rows = sorted(self.knowledge.steps[item["key"]], key=lambda row: row["order"])
            steps, missing = self._build_chain_steps(item, rows)
            outputs = self.knowledge.refs[item["key"]]["OUTPUT"]
            missing.update(key for key in outputs if key not in self.by_meaning)
            complete = not missing and len(steps) == len(rows) and len(outputs) == 1
            foreign = home not in ("7mfk", self.rom)
            if (
                not complete
                and foreign
                and ("layouts" not in item or (home == "jk78c" and self.rom in NON_VVEL_LAYOUTS))
            ):
                continue
            availability.append(
                {
                    "id": chain_id,
                    "name": item.get("title", ""),
                    "domain": architecture_model.chain_domain(chain_id),
                    "home": home,
                    "bound": len(steps),
                    "total": len(rows),
                    "missing": [self.binding(key) for key in sorted(missing)],
                }
            )
            # An incomplete calculation is reported as unavailable, never as a
            # complete chain assembled from a subset of its steps.
            if not complete:
                continue
            found.append(
                architecture_model.Chain(
                    chain_id,
                    item.get("title", ""),
                    text(item.get("summary")),
                    item.get("quantity", ""),
                    self.by_meaning[outputs[0]],
                    tuple(item.get("specs", [])),
                    steps,
                )
            )
        return found, availability

    def binding(self, meaning: str) -> dict[str, Any]:
        return {**self.knowledge.binding(meaning, self.rom, self.probe), "image": self.image}

    def _curated_clusters(
        self,
        curated_defs: list[dict[str, Any]],
        index_by_id: Mapping[str, int],
        member_set: set[int],
        edge_context: tuple[list[tuple[int, int]], Mapping[int, set[int]]],
    ) -> tuple[list[dict[str, Any]], set[int]]:
        calls_by_fn, maps_by_fn = edge_context
        clusters_out: list[dict[str, Any]] = []
        assigned: set[int] = set()
        for idx, entry in enumerate(curated_defs, 1):
            members = [
                index_by_id[self.by_meaning[m_key]]
                for m_key in (entry.get("members") or ())
                if m_key in self.by_meaning
                and self.by_meaning[m_key] in index_by_id
                and index_by_id[self.by_meaning[m_key]] in member_set
                and index_by_id[self.by_meaning[m_key]] not in assigned
            ]
            if not members:
                continue
            assigned.update(members)
            ordered = kb_cluster.rank_coordinators(members, calls_by_fn, {})
            coords = ordered[:2] if len(ordered) >= 4 else ordered[:1]
            maps = sorted({mp for fn in ordered for mp in maps_by_fn.get(fn, ())})
            sub_id = entry.get("id") or f"s{idx}"
            clusters_out.append(
                {
                    "id": sub_id,
                    "slug": sub_id,
                    "label": entry.get("title") or readable_name(sub_id) or sub_id,
                    "summary": entry.get("summary") or "",
                    "curated": True,
                    "isolated": False,
                    "members": ordered,
                    "coordinators": coords,
                    "maps": maps,
                }
            )
        return clusters_out, assigned

    def _attach_block_clusters(self, found: dict[str, Any], index_by_id: Mapping[str, int]) -> None:
        maps_by_fn = _maps_by_function(found)
        block_entities = {
            identifier(item["key"]): item
            for item in self.knowledge.entities.values()
            if item.get("kind") == "block"
        }
        calls_by_fn = [
            (src, dst)
            for src, dst, kind_idx, _role_idx in found["edges"]
            if architecture_model.EDGE_KINDS[kind_idx] == "call"
        ]
        for block_row in found["blocks"]:
            raw_clusters = self.knowledge.clusters.get((self.rom, block_row["id"]))
            block_entity = block_entities.get(block_row["id"]) or {}
            curated_defs = block_entity.get("subblock") or []
            member_set = set(block_row["members"])
            clusters_out: list[dict[str, Any]] = []
            assigned: set[int] = set()
            if curated_defs:
                clusters_out, assigned = self._curated_clusters(
                    curated_defs, index_by_id, member_set, (calls_by_fn, maps_by_fn)
                )
            elif raw_clusters is not None:
                clusters_out, assigned = _auto_clusters(
                    raw_clusters, index_by_id, member_set, maps_by_fn
                )
            if clusters_out:
                standalone = _standalone_cluster(block_row, found["nodes"], assigned, maps_by_fn)
                if standalone is not None:
                    clusters_out.append(standalone)
            if len(clusters_out) >= 2:
                block_row["clusters"] = clusters_out
            if raw_clusters is not None:
                bus_indices = [
                    index_by_id[f"signal:{addr:08x}"]
                    for addr in raw_clusters.get("bus_signals", ())
                    if f"signal:{addr:08x}" in index_by_id
                ]
                if bus_indices:
                    block_row["busSignals"] = bus_indices

    def _export_bitmasks(self, index_by_id: Mapping[str, int]) -> dict[str, list[int]]:
        bitmasks_out: dict[str, list[int]] = {}
        for (fn_id, ram_id), (rm, wm) in sorted(self.access_masks.items()):
            if ((0 < rm < 0xFF) or (0 < wm < 0xFF)) and (
                fn_id in index_by_id and ram_id in index_by_id
            ):
                bitmasks_out[f"{index_by_id[fn_id]}:{index_by_id[ram_id]}"] = [rm, wm]
        return bitmasks_out

    def export(self) -> dict[str, Any]:
        found = cast("dict[str, Any]", super().export())
        index_by_id = {row["id"]: position for position, row in enumerate(found["nodes"])}
        self._attach_block_clusters(found, index_by_id)
        bitmasks_out = self._export_bitmasks(index_by_id)
        found.update(
            {
                "id": self.view_key,
                "layout": self.rom,
                "image": self.image,
                "images": list(self.images),
                "fingerprint": self.knowledge.fingerprint,
                "source": "kb graph",
                "chainAvailability": self.chain_availability,
                **({"bitmasks": bitmasks_out} if bitmasks_out else {}),
                "edgeEvidence": [
                    {
                        "from": edge.source,
                        "to": edge.target,
                        "kind": edge.kind,
                        "origins": sorted(edge.origins),
                    }
                    for edge in sorted(
                        self.edges.values(), key=lambda edge: (edge.source, edge.target, edge.kind)
                    )
                ],
            }
        )
        return found
