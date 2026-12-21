"""Layout-specific architecture views read from the current kb graph.

An address belongs to an actual symbol of the selected layout and image.
A missing binding remains unavailable; no other image supplies it.
The address-map layers retain their stock-image and source-file gates; a
layout without ledgers also takes its function, table and axis annotations
from these bindings and the census geometry of its image.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Any, cast

from kb import carriers, graph, reader, repo, vocab
from kb import cluster as kb_cluster
from tools.romviz.graph_atlas_layout import (
    ANNOTATION_KINDS,
    EDITOR_FIELDS,
    LINK_RULES,
    NODE_KINDS,
    NON_VVEL_LAYOUTS,
    PREFIXES,
    LayoutArchitecture,
    identifier,
    node_title,
    readable_name,
    text,
)

__all__ = [
    "ANNOTATION_KINDS",
    "CLUSTER_MIN_FUNCTIONS",
    "COVERAGE_STATES",
    "EDITOR_FIELDS",
    "LEVEL_LETTERS",
    "LINK_RULES",
    "NODE_KINDS",
    "NON_VVEL_LAYOUTS",
    "PREFIXES",
    "Knowledge",
    "LayoutArchitecture",
    "identifier",
    "node_title",
    "readable_name",
    "repo",
    "snapshot",
    "text",
]

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

# The coverage letter of a bound symbol by its level; B is a symbol without one.
LEVEL_LETTERS = {"silicon": "S", "code": "C", "candidate": "D", "pattern": "P"}
COVERAGE_STATES = {
    "S": "silicon",
    "C": "code",
    "D": "candidate",
    "P": "pattern",
    "B": "bound",
    "A": "absent",
    "U": "unresolved",
    "R": "stale unresolved",
    ".": "no record",
}
CLUSTER_MIN_FUNCTIONS = 20


class Knowledge:
    """One consistent graph snapshot shared by all ROMs in an atlas build."""

    def __init__(self, rows: Mapping[str, Any]) -> None:
        self.fingerprint: str = rows.get("fingerprint", "")
        self.layouts: dict[str, dict[str, Any]] = {
            item["key"]: item for item in rows.get("layouts", [])
        }
        self.images: dict[str, str] = {
            item["image"]: item["layout"] for item in rows.get("images", [])
        }
        self.meanings: dict[str, dict[str, Any]] = {
            item["key"]: item for item in rows.get("meanings", [])
        }
        self.entities: dict[str, dict[str, Any]] = {
            item["key"]: item for item in rows.get("entities", [])
        }
        self.symbols: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        self.symbol_keys: dict[str, tuple[str, dict[str, Any]]] = {}
        self.statuses: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.analogs: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.refs: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        self.steps: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.step_refs: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        self.links: list[dict[str, Any]] = rows.get("links", [])
        self.axis_links: dict[str, list[str]] = defaultdict(list)
        self.calls: list[dict[str, Any]] = rows.get("calls", [])
        self.accesses: list[dict[str, Any]] = rows.get("accesses", [])
        self.census: dict[tuple[str, str, int], dict[str, Any]] = {}
        self._census_images: set[str] = set()
        self.census_uses: dict[tuple[str, str, int], frozenset[int]] = {}
        self._census_layout: dict[tuple[str, str, int], dict[str, Any]] = {}
        self._census_uses_layout: dict[tuple[str, str, int], frozenset[int]] = {}
        self._index_symbols_and_statuses(rows)
        self._index_refs_and_links(rows)
        self._index_census(rows)
        self.carriers: dict[str, dict[int, dict[str, Any]]] = rows.get("carriers", {})
        self.clusters: dict[tuple[str, str], dict[str, Any]] = rows.get("clusters", {})
        self.models: dict[tuple[str, tuple[str, ...]], LayoutArchitecture] = {}

    def _index_symbols_and_statuses(self, rows: Mapping[str, Any]) -> None:
        for row in rows.get("symbols", []):
            symbol = row["props"]
            self.symbols[row["meaning"]][symbol["layout"]] = symbol
            self.symbol_keys[symbol["key"]] = (row["meaning"], symbol)
        for row in rows.get("statuses", []):
            status = {"layout": row["layout"], **row["props"]}
            current = self.layouts.get(row["layout"], {}).get("l0", "")[:16]
            if status.get("state") == "unresolved" and current and status.get("l0") != current:
                status["stale"] = True
            self.statuses[row["meaning"]].append(status)
        for row in rows.get("analogs", []):
            self.analogs[row["from"]].append({"to": row["to"], **row["props"]})
            self.analogs[row["to"]].append({"to": row["from"], **row["props"]})

    def _index_refs_and_links(self, rows: Mapping[str, Any]) -> None:
        for row in rows.get("entity_refs", []):
            self.refs[row["from"]][row["kind"]].append(row["to"])
        for groups in self.refs.values():
            for targets in groups.values():
                targets.sort()
        for row in rows.get("steps", []):
            self.steps[row["chain"]].append(row)
        for row in sorted(
            rows.get("step_refs", []),
            key=lambda row: (row.get("order") or 0, row["from"], row["kind"], row["to"]),
        ):
            self.step_refs[row["from"]][row["kind"]].append(row["to"])
        for row in self.links:
            if row["kind"] == "AXIS":
                self.axis_links[row["from"]].append(row["to"])
                self.axis_links[row["to"]].append(row["from"])

    def _index_census(self, rows: Mapping[str, Any]) -> None:
        # Census geometry of each image, keyed by (image, kind, address), with
        # deterministic layout-level fallback from one census-bearing image per
        # layout for exact-code siblings whose census nodes are omitted.
        for row in rows.get("census_maps", []):
            addr = int(row["address"], 16)
            self._census_images.add(row["image"])
            self.census[(row["image"], "tbl", addr)] = {
                "cols": row["width"] or 1,
                "rows": row.get("height") or 1,
                "storage": row["storage"],
            }
        for row in rows.get("census_axes", []):
            addr = int(row["address"], 16)
            self._census_images.add(row["image"])
            self.census[(row["image"], "axis", addr)] = {
                "points": row["count"] or 1,
                "storage": row["storage"],
            }
        uses_raw: dict[tuple[str, str, int], set[int]] = defaultdict(set)
        for row in rows.get("census_axis_uses", []):
            table, axis = int(row["map"], 16), int(row["address"], 16)
            self._census_images.add(row["image"])
            uses_raw[(row["image"], "tbl", table)].add(axis)
            uses_raw[(row["image"], "axis", axis)].add(table)
        self.census_uses = {key: frozenset(values) for key, values in uses_raw.items()}
        layout_source: dict[str, str] = {}
        for image in sorted(self._census_images):
            layout = self.images.get(image)
            if layout is not None and layout not in layout_source:
                layout_source[layout] = image
        self._census_layout = {
            (layout, kind, addr): entry
            for (image, kind, addr), entry in self.census.items()
            for layout in (self.images.get(image),)
            if layout is not None and layout_source.get(layout) == image
        }
        self._census_uses_layout = {
            (layout, kind, addr): values
            for (image, kind, addr), values in self.census_uses.items()
            for layout in (self.images.get(image),)
            if layout is not None and layout_source.get(layout) == image
        }

    def census_entry(self, image: str, kind: str, address: int) -> dict[str, Any] | None:
        if image in self._census_images:
            return self.census.get((image, kind, address))
        layout = self.images.get(image)
        if layout is None:
            return None
        return self._census_layout.get((layout, kind, address))

    def census_related(self, image: str, kind: str, address: int) -> frozenset[int]:
        if image in self._census_images:
            return self.census_uses.get((image, kind, address), frozenset())
        layout = self.images.get(image)
        if layout is None:
            return frozenset()
        return self._census_uses_layout.get((layout, kind, address), frozenset())

    def binding(self, meaning: str, layout: str, image: str | None = None) -> dict[str, Any]:
        facts = self.meanings[meaning]
        candidate = self.symbols[meaning].get(layout)
        images = candidate.get("images", []) if candidate is not None else []
        excluded = bool(images) and image is not None and image not in images
        symbol = None if excluded else candidate
        return {
            "meaning": meaning,
            "name": facts["name"],
            "home": facts.get("home"),
            "former": sorted(
                set(facts.get("former", []))
                | set(symbol.get("former", []) if symbol is not None else [])
            ),
            "layout": layout,
            "symbol": symbol["key"] if symbol is not None else None,
            "image": image,
            "images": images,
            "availability": (
                "image-excluded" if excluded else "bound" if symbol is not None else "missing"
            ),
            "reference": (f"{symbol['name']}/{facts['kind']}/{layout}-{symbol['address']:08x}")
            if symbol is not None
            else None,
            "symbols": [
                {
                    "layout": key,
                    "address": f"{item['address']:08x}",
                    "name": item.get("name"),
                    "ref": f"{item['name']}/{facts['kind']}/{key}-{item['address']:08x}",
                    "level": item.get("level", facts.get("level")),
                    "images": item.get("images", []),
                }
                for key, item in sorted(self.symbols[meaning].items())
            ],
            "statuses": sorted(self.statuses[meaning], key=lambda item: item["layout"]),
            "analogs": [
                {**item, "name": self.meanings[item["to"]]["name"]}
                for item in sorted(self.analogs[meaning], key=lambda item: item["to"])
            ],
        }

    def address_annotations(self, layout: str, image: str) -> list[dict[str, Any]]:
        """Function, table and axis symbols applicable to one image, in address order."""
        found: list[dict[str, Any]] = []
        for meaning, symbols in self.symbols.items():
            symbol = symbols.get(layout)
            if symbol is None or symbol["kind"] not in ANNOTATION_KINDS:
                continue
            binding = self.binding(meaning, layout, image)
            if binding["availability"] != "bound":
                continue
            facts = self.meanings[meaning]
            found.append(
                {
                    "kind": symbol["kind"],
                    "address": symbol["address"],
                    "meaning": meaning,
                    "name": facts["name"],
                    "reference": binding["reference"],
                    "props": {**facts, **symbol},
                    "own": frozenset(symbol),
                    "summaryLayout": layout if "summary" in symbol else facts.get("home"),
                    "noteLayout": layout if "note" in symbol else facts.get("home"),
                    # A table links to its axes and an axis to the tables it serves.
                    "related": sorted(
                        {
                            self.symbol_keys[key][1]["address"]
                            for key in self.axis_links.get(symbol["key"], [])
                            if self._applies(key, layout, image)
                        }
                    ),
                }
            )
        return sorted(found, key=lambda item: (item["address"], item["kind"], item["meaning"]))

    def _applies(self, key: str, layout: str, image: str) -> bool:
        meaning, symbol = self.symbol_keys[key]
        return bool(
            symbol["layout"] == layout and self.binding(meaning, layout, image)["symbol"] == key
        )

    def coverage(self, layouts: Iterable[str]) -> dict[str, Any]:
        """The meanings of each block and the state of each on every layout.

        A state is one letter per layout: the level of a bound symbol, or the
        status of the meaning there (COVERAGE_STATES). A symbol restricted to
        images lists them, and a status note is kept with its layout.
        """
        layout_list = list(layouts)
        blocks: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for meaning, facts in sorted(self.meanings.items()):
            if not facts.get("block"):
                continue
            symbols = self.symbols[meaning]
            statuses = {item["layout"]: item for item in self.statuses[meaning]}
            states: list[str] = []
            images: dict[str, list[str]] = {}
            notes: dict[str, str] = {}
            for layout in layout_list:
                symbol = symbols.get(layout)
                status = statuses.get(layout)
                if symbol is not None:
                    states.append(LEVEL_LETTERS.get(symbol.get("level", facts.get("level")), "B"))
                    if symbol.get("images"):
                        images[layout] = sorted(symbol["images"])
                elif status is None:
                    states.append(".")
                else:
                    states.append(
                        "A"
                        if status.get("state") == "absent"
                        else "R"
                        if status.get("stale")
                        else "U"
                    )
                    if status.get("note"):
                        notes[layout] = text(status["note"])
            home = symbols.get(facts.get("home")) or next(iter(symbols.values()), {})
            entry: dict[str, Any] = {
                "meaning": meaning,
                "title": node_title(facts, home, meaning),
                "states": "".join(states),
            }
            if images:
                entry["images"] = images
            if notes:
                entry["notes"] = notes
            blocks[identifier(facts["block"])].append(entry)
        return {"layouts": layout_list, "states": COVERAGE_STATES, "blocks": dict(blocks)}

    def image_group(self, layout: str, image: str) -> tuple[str, ...]:
        """The images of a layout that every image-restricted symbol treats as it treats one."""
        restricted = [
            symbol["images"]
            for symbols in self.symbols.values()
            if (symbol := symbols.get(layout)) is not None and symbol.get("images")
        ]

        def applicability(key: str) -> tuple[bool, ...]:
            return tuple(key in images for images in restricted)

        own = applicability(image)
        return tuple(
            sorted(
                key
                for key, home in self.images.items()
                if home == layout and applicability(key) == own
            )
        )

    def model(self, layout: str, image: str | None = None) -> LayoutArchitecture:
        """The view of an image, shared by the images that keep the same symbols."""
        if image is not None and self.images.get(image) != layout:
            raise ValueError(f"{image} belongs to {self.images.get(image)}, not to {layout}")
        key = (layout, self.image_group(layout, image) if bool(image) else ())
        if key not in self.models:
            self.models[key] = LayoutArchitecture(self, layout, key[1])
        return self.models[key]


def _query_snapshot_rows(session: reader.ReadGraph) -> dict[str, Any]:
    def nodes(label: str) -> list[dict[str, Any]]:
        return [
            dict(row["node"])
            for row in session.run(f"MATCH (n:Kb:{label}) RETURN properties(n) AS node")
        ]

    meta = graph.meta(cast("graph.Graph", session))
    if meta is None:
        raise repo.KbError("kb graph metadata is missing")

    return {
        "fingerprint": meta["fingerprint"],
        "layouts": nodes("Layout"),
        "meanings": nodes("Meaning"),
        "entities": nodes("Entity"),
        "images": session.run(
            "MATCH (i:Kb:Image)-[:IN]->(l:Kb:Layout) RETURN i.key AS image, l.key AS layout"
        ),
        "symbols": [
            {"meaning": row["meaning"], "props": dict(row["symbol"])}
            for row in session.run(
                "MATCH (m:Kb:Meaning)-[:HAS]->(s:Kb:Symbol) "
                "RETURN m.key AS meaning, properties(s) AS symbol"
            )
        ],
        "statuses": [
            {"meaning": row["meaning"], "layout": row["layout"], "props": dict(row["relation"])}
            for row in session.run(
                "MATCH (m:Kb:Meaning)-[r:STATUS]->(l:Kb:Layout) "
                "RETURN m.key AS meaning, l.key AS layout, properties(r) AS relation"
            )
        ],
        "analogs": [
            {"from": row["from"], "to": row["to"], "props": dict(row["relation"])}
            for row in session.run(
                "MATCH (m:Kb:Meaning)-[r:ANALOG]->(n:Kb:Meaning) "
                "RETURN m.key AS from, n.key AS to, properties(r) AS relation"
            )
        ],
        "entity_refs": session.run(
            "MATCH (e:Kb:Entity)-[r:STAGE|BLOCK|REGISTER|FUNCTION|OUTPUT]->(t:Kb) "
            "RETURN e.key AS from, type(r) AS kind, t.key AS to"
        ),
        "steps": [
            {"chain": row["chain"], "order": row["order"], "props": dict(row["step"])}
            for row in session.run(
                'MATCH (e:Kb:Entity {kind: "chain"})-[r:STEP]->(s:Kb:Step) '
                "RETURN e.key AS chain, r.order AS order, properties(s) AS step"
            )
        ],
        "step_refs": session.run(
            "MATCH (s:Kb:Step)-[r:FROM|TO|THROUGH]->(m:Kb:Meaning) "
            "RETURN s.key AS from, type(r) AS kind, r.order AS order, m.key AS to"
        ),
        "links": [
            {
                "from": row["from"],
                "to": row["to"],
                "kind": row["kind"],
                "props": dict(row["relation"]),
            }
            for row in session.run(
                'MATCH (a:Kb:Symbol)-[r]->(b:Kb:Symbol) WHERE r.src = "links" '
                "RETURN a.key AS from, b.key AS to, type(r) AS kind, properties(r) AS relation"
            )
            if row["kind"].lower() in vocab.LINK_TYPES
        ],
        "calls": session.run(
            'MATCH (s:Kb:Symbol {kind: "fn"}) '
            "WITH collect([s.layout, s.address]) AS bound "
            "MATCH (a:Kb:Function)-[:CALL]->(b:Kb:Function) "
            "WHERE [a.layout, a.address] IN bound AND [a.layout, b.address] IN bound "
            "RETURN a.layout AS layout, a.address AS source, b.address AS target"
        ),
        "accesses": session.run(
            "MATCH (s:Kb:Symbol)-[:AT]->(:Kb:Location)<-[a:ACCESS]-(f:Kb:Function) "
            'MATCH (g:Kb:Symbol {kind: "fn"})-[:AT]->(f) '
            "RETURN g.key AS source, s.key AS target, "
            "a.modes AS modes, a.producer AS producer, "
            "a.read_mask AS read_mask, a.write_mask AS write_mask"
        ),
        "census_maps": session.run(
            "MATCH (m:Map) RETURN m.rom AS image, m.addr AS address, "
            "m.width AS width, m.height AS height, m.storagetype AS storage"
        ),
        "census_axes": session.run(
            "MATCH (a:Axis) RETURN a.rom AS image, a.addr AS address, "
            "a.len AS count, a.storagetype AS storage"
        ),
        "census_axis_uses": session.run(
            "MATCH (m:Map)-[:AXIS_X|AXIS_Y]->(a:Axis) "
            "RETURN m.rom AS image, m.addr AS map, a.addr AS address"
        ),
    }


def _index_cluster_inputs(
    rows: Mapping[str, Any],
) -> tuple[
    dict[str, dict[str, dict[int, str]]],
    dict[str, list[tuple[int, int]]],
    dict[str, dict[int, set[int]]],
]:
    meanings_by_key = {item["key"]: item for item in rows["meanings"]}
    fn_by_layout_block: dict[str, dict[str, dict[int, str]]] = defaultdict(
        lambda: defaultdict(dict)
    )
    sym_info: dict[str, tuple[str, str, int]] = {}
    for row in rows["symbols"]:
        props = row["props"]
        sym_info[props["key"]] = (props["layout"], props["kind"], props["address"])
        if props.get("kind") != "fn":
            continue
        meaning = meanings_by_key.get(row["meaning"], {})
        blk = meaning.get("block")
        if blk:
            fn_by_layout_block[props["layout"]][blk][props["address"]] = (
                meaning.get("name") or props.get("name") or f"fn_{props['address']:08x}"
            )
    calls_by_layout: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for row in rows["calls"]:
        calls_by_layout[row["layout"]].append((row["source"], row["target"]))
    rw_modes = set(carriers.RW_MODES)
    ram_users_by_layout: dict[str, dict[int, set[int]]] = defaultdict(lambda: defaultdict(set))
    for row in rows["accesses"]:
        if not (set(row.get("modes") or ()) & rw_modes):
            continue
        src = sym_info.get(row["source"])
        dst = sym_info.get(row["target"])
        if src and dst and src[0] == dst[0] and src[1] == "fn" and dst[1] == "ram":
            ram_users_by_layout[src[0]][dst[2]].add(src[2])
    return fn_by_layout_block, calls_by_layout, ram_users_by_layout


def _compute_carriers_and_clusters(
    session: reader.ReadGraph, rows: Mapping[str, Any]
) -> tuple[dict[str, dict[int, dict[str, Any]]], dict[tuple[str, str], dict[str, Any]]]:
    """Classify RAM carriers once per layout and derive MAGE auto-clusters for large blocks."""
    layout_carriers: dict[str, dict[int, dict[str, Any]]] = {}
    layout_clusters: dict[tuple[str, str], dict[str, Any]] = {}
    fn_by_layout_block, calls_by_layout, ram_users_by_layout = _index_cluster_inputs(rows)
    has_louvain = bool(
        session.run(
            "CALL mg.procedures() YIELD name, is_write "
            "WHERE name = $name AND NOT is_write RETURN name",
            name=kb_cluster.LOUVAIN_PROCEDURE,
        )
    )
    for item in rows["layouts"]:
        layout_id = item["key"]
        if not item.get("l0"):
            continue
        by_addr = carriers.classify_layout(session, layout_id)
        layout_carriers[layout_id] = by_addr
        if not has_louvain:
            continue
        layout_calls = calls_by_layout.get(layout_id, ())
        layout_ram_users = ram_users_by_layout.get(layout_id, {})
        for blk_key, fn_map in sorted(fn_by_layout_block.get(layout_id, {}).items()):
            if len(fn_map) < CLUSTER_MIN_FUNCTIONS:
                continue
            fn_set = set(fn_map)
            blk_calls = [(s, t) for s, t in layout_calls if s in fn_set and t in fn_set and s != t]
            blk_ram_users = {
                r_addr: users & fn_set
                for r_addr, users in layout_ram_users.items()
                if users & fn_set
            }
            part = kb_cluster.partition_block(
                session,
                layout_id,
                blk_key.split("/")[0],
                fn_map,
                blk_calls,
                blk_ram_users,
                by_addr,
            )
            layout_clusters[(layout_id, identifier(blk_key))] = {
                "clusters": [
                    {
                        "id": entry["id"],
                        "slug": entry["slug"],
                        "label": readable_name(entry["slug"]) or entry["slug"],
                        "curated": False,
                        "isolated": False,
                        "members": entry["members"],
                        "coordinators": entry["coordinators"],
                    }
                    for entry in part["clusters"]
                ],
                "isolated": part["isolated"],
                "bus_signals": part["bus_signals"],
            }
    return layout_carriers, layout_clusters


def snapshot(root: Path = repo.ROOT) -> Knowledge:
    """Read through the primary graph under an isolated shared read session."""
    with reader.graph_session(root) as session:
        rows = _query_snapshot_rows(session)
        rows["carriers"], rows["clusters"] = _compute_carriers_and_clusters(session, rows)
    return Knowledge(rows)
