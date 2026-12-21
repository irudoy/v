"""Layout-specific architecture views read from the current kb graph.

An address belongs to an actual symbol of the selected layout and image.
A missing binding remains unavailable; no other image supplies it.
The address-map layers retain their stock-image and source-file gates; a
layout without ledgers also takes its function, table and axis annotations
from these bindings and the census geometry of its image.
"""

from collections import defaultdict
from types import SimpleNamespace

from kb import carriers, graph, reader, repo, vocab
from kb import cluster as kb_cluster
from tools.romviz import architecture as architecture_model


def identifier(key):
    return key.split("/")[0].replace("_", "-")


def text(value):
    return "\n".join(value) if isinstance(value, list) else value or ""


def readable_name(name):
    """A semantic meaning name as words; a generated name reads as nothing."""
    if not name or vocab.GENERATED_NAME.fullmatch(name):
        return ""
    words = name.replace("_", " ")
    return words[:1].upper() + words[1:]


EDITOR_FIELDS = ("name", "category", "view", "emit")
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


def node_title(facts, symbol, meaning):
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


class Knowledge:
    """One consistent graph snapshot shared by all ROMs in an atlas build."""

    def __init__(self, rows):
        self.fingerprint = rows.get("fingerprint", "")
        self.layouts = {item["key"]: item for item in rows.get("layouts", [])}
        self.images = {item["image"]: item["layout"] for item in rows.get("images", [])}
        self.meanings = {item["key"]: item for item in rows.get("meanings", [])}
        self.entities = {item["key"]: item for item in rows.get("entities", [])}
        self.symbols = defaultdict(dict)
        self.symbol_keys = {}
        for row in rows.get("symbols", []):
            symbol = row["props"]
            self.symbols[row["meaning"]][symbol["layout"]] = symbol
            self.symbol_keys[symbol["key"]] = (row["meaning"], symbol)
        self.statuses = defaultdict(list)
        for row in rows.get("statuses", []):
            status = {"layout": row["layout"], **row["props"]}
            current = self.layouts.get(row["layout"], {}).get("l0", "")[:16]
            if status.get("state") == "unresolved" and current and status.get("l0") != current:
                status["stale"] = True
            self.statuses[row["meaning"]].append(status)
        self.analogs = defaultdict(list)
        for row in rows.get("analogs", []):
            self.analogs[row["from"]].append({"to": row["to"], **row["props"]})
            self.analogs[row["to"]].append({"to": row["from"], **row["props"]})
        self.refs = defaultdict(lambda: defaultdict(list))
        for row in rows.get("entity_refs", []):
            self.refs[row["from"]][row["kind"]].append(row["to"])
        for groups in self.refs.values():
            for targets in groups.values():
                targets.sort()
        self.steps = defaultdict(list)
        for row in rows.get("steps", []):
            self.steps[row["chain"]].append(row)
        self.step_refs = defaultdict(lambda: defaultdict(list))
        for row in sorted(
            rows.get("step_refs", []),
            key=lambda row: (row.get("order") or 0, row["from"], row["kind"], row["to"]),
        ):
            self.step_refs[row["from"]][row["kind"]].append(row["to"])
        self.links = rows.get("links", [])
        self.axis_links = defaultdict(list)
        for row in self.links:
            if row["kind"] == "AXIS":
                self.axis_links[row["from"]].append(row["to"])
                self.axis_links[row["to"]].append(row["from"])
        self.calls = rows.get("calls", [])
        self.accesses = rows.get("accesses", [])
        # Census geometry of each image, keyed by (image, kind, address), with
        # deterministic layout-level fallback from one census-bearing image per
        # layout for exact-code siblings whose census nodes are omitted.
        self.census = {}
        self._census_images = set()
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
        uses_raw = defaultdict(set)
        for row in rows.get("census_axis_uses", []):
            table, axis = int(row["map"], 16), int(row["address"], 16)
            self._census_images.add(row["image"])
            uses_raw[(row["image"], "tbl", table)].add(axis)
            uses_raw[(row["image"], "axis", axis)].add(table)
        self.census_uses = {key: frozenset(values) for key, values in uses_raw.items()}
        layout_source = {}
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
        self.carriers = rows.get("carriers", {})
        self.clusters = rows.get("clusters", {})
        self.models = {}

    def census_entry(self, image, kind, address):
        if image in self._census_images:
            return self.census.get((image, kind, address))
        return self._census_layout.get((self.images.get(image), kind, address))

    def census_related(self, image, kind, address):
        if image in self._census_images:
            return self.census_uses.get((image, kind, address), frozenset())
        return self._census_uses_layout.get((self.images.get(image), kind, address), frozenset())

    def binding(self, meaning, layout, image=None):
        facts = self.meanings[meaning]
        candidate = self.symbols[meaning].get(layout)
        images = candidate.get("images", []) if candidate else []
        excluded = bool(images) and image is not None and image not in images
        symbol = None if excluded else candidate
        return {
            "meaning": meaning,
            "name": facts["name"],
            "home": facts.get("home"),
            "former": sorted(
                set(facts.get("former", [])) | set(symbol.get("former", []) if symbol else [])
            ),
            "layout": layout,
            "symbol": symbol["key"] if symbol else None,
            "image": image,
            "images": images,
            "availability": "image-excluded" if excluded else "bound" if symbol else "missing",
            "reference": (f"{symbol['name']}/{facts['kind']}/{layout}-{symbol['address']:08x}")
            if symbol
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

    def address_annotations(self, layout, image):
        """Function, table and axis symbols applicable to one image, in address order."""
        found = []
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

    def _applies(self, key, layout, image):
        meaning, symbol = self.symbol_keys[key]
        return symbol["layout"] == layout and self.binding(meaning, layout, image)["symbol"] == key

    def coverage(self, layouts):
        """The meanings of each block and the state of each on every layout.

        A state is one letter per layout: the level of a bound symbol, or the
        status of the meaning there (COVERAGE_STATES). A symbol restricted to
        images lists them, and a status note is kept with its layout.
        """
        blocks = defaultdict(list)
        for meaning, facts in sorted(self.meanings.items()):
            if not facts.get("block"):
                continue
            symbols = self.symbols[meaning]
            statuses = {item["layout"]: item for item in self.statuses[meaning]}
            states, images, notes = [], {}, {}
            for layout in layouts:
                symbol = symbols.get(layout)
                status = statuses.get(layout)
                if symbol:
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
            entry = {
                "meaning": meaning,
                "title": node_title(facts, home, meaning),
                "states": "".join(states),
            }
            if images:
                entry["images"] = images
            if notes:
                entry["notes"] = notes
            blocks[identifier(facts["block"])].append(entry)
        return {"layouts": list(layouts), "states": COVERAGE_STATES, "blocks": dict(blocks)}

    def image_group(self, layout, image):
        """The images of a layout that every image-restricted symbol treats as it treats one."""
        restricted = [
            symbol["images"]
            for symbols in self.symbols.values()
            if (symbol := symbols.get(layout)) and symbol.get("images")
        ]

        def applicability(key):
            return tuple(key in images for images in restricted)

        own = applicability(image)
        return tuple(
            sorted(
                key
                for key, home in self.images.items()
                if home == layout and applicability(key) == own
            )
        )

    def model(self, layout, image=None):
        """The view of an image, shared by the images that keep the same symbols."""
        if image is not None and self.images.get(image) != layout:
            raise ValueError(f"{image} belongs to {self.images.get(image)}, not to {layout}")
        key = (layout, self.image_group(layout, image) if image else ())
        if key not in self.models:
            self.models[key] = LayoutArchitecture(self, layout, key[1])
        return self.models[key]


def snapshot(root=repo.ROOT):
    """Read through the primary graph under an isolated shared read session."""
    with reader.graph_session(root) as session:

        def nodes(label):
            return [
                dict(row["node"])
                for row in session.run(f"MATCH (n:Kb:{label}) RETURN properties(n) AS node")
            ]

        rows = {
            "fingerprint": graph.meta(session)["fingerprint"],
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
        # Classify RAM carriers once per layout and derive deterministic MAGE
        # auto-clusters for large blocks (>= CLUSTER_MIN_FUNCTIONS bound funcs).
        layout_carriers = {}
        layout_clusters = {}
        meanings_by_key = {item["key"]: item for item in rows["meanings"]}
        fn_by_layout_block = defaultdict(lambda: defaultdict(dict))
        sym_info = {}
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
        calls_by_layout = defaultdict(list)
        for row in rows["calls"]:
            calls_by_layout[row["layout"]].append((row["source"], row["target"]))
        rw_modes = set(carriers.RW_MODES)
        ram_users_by_layout = defaultdict(lambda: defaultdict(set))
        for row in rows["accesses"]:
            if not (set(row.get("modes") or ()) & rw_modes):
                continue
            src = sym_info.get(row["source"])
            dst = sym_info.get(row["target"])
            if src and dst and src[0] == dst[0] and src[1] == "fn" and dst[1] == "ram":
                ram_users_by_layout[src[0]][dst[2]].add(src[2])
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
                blk_calls = [
                    (s, t) for s, t in layout_calls if s in fn_set and t in fn_set and s != t
                ]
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
        rows["carriers"] = layout_carriers
        rows["clusters"] = layout_clusters
    return Knowledge(rows)


CLUSTER_MIN_FUNCTIONS = 20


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


class LayoutArchitecture(architecture_model.Architecture):
    """The existing view schema with nodes from one layout's real symbols."""

    def __init__(self, knowledge, layout, images=()):
        self.knowledge, self.rom, self.images = knowledge, layout, tuple(images)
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
        self.ledgers = SimpleNamespace(paths={})
        self.errors, self.nodes, self.edges, self._spec_cache = [], {}, {}, {}
        self.by_meaning, self.by_symbol, self.access_masks = {}, {}, {}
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
                    "carrierRole": carrier_info["role"] if carrier_info else None,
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

    def _entities(self, kind):
        return sorted(
            (row for row in self.knowledge.entities.values() if row["kind"] == kind),
            key=lambda row: (row.get("order", 0), row["key"]),
        )

    def _graph_edges(self):
        for row in self.knowledge.calls:
            if row["layout"] != self.rom:
                continue
            first = self.by_symbol.get(f"{self.rom}-{row['source']:08x}/fn")
            second = self.by_symbol.get(f"{self.rom}-{row['target']:08x}/fn")
            if first is not None and second is not None:
                self._add_edge(first, second, "call", "calls", "L0")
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
            if modes & set(graph.STORE_MODES):
                self._add_edge(first, second, "data", "writes", origin)
            if modes & set(graph.LOAD_MODES):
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
        for row in self.knowledge.links:
            if row["from"] not in self.by_symbol or row["to"] not in self.by_symbol:
                continue
            first, second = self.by_symbol[row["from"]], self.by_symbol[row["to"]]
            rule = LINK_RULES.get(row["kind"])
            origin = "verified claim" if row["props"].get("verified") else "unverified claim"
            if row["kind"] == "DEPENDS":
                for role in row["props"].get("role", []):
                    rule = self._edge_rule(self.nodes[first].kind, role, self.nodes[second].kind)
                    if rule:
                        reverse, kind = rule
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

    def _blocks(self):
        found = []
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

    def _endpoints(self):
        found = []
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

    def _chains(self):
        found, availability = [], []
        items = self._entities("chain")
        local_ids = {
            identifier(item["key"])
            for item in items
            if item.get("home") == self.rom and self.rom in item.get("layouts", [self.rom])
        }
        for item in items:
            chain_id = identifier(item["key"])
            home = item.get("home", "7mfk")
            if self.rom in NON_VVEL_LAYOUTS and "vvel" in chain_id.split("-"):
                continue
            if "layouts" in item and self.rom not in item["layouts"]:
                continue
            if (
                self.rom == "1nd"
                and chain_id.endswith("-1me3b")
                and (chain_id.removesuffix("-1me3b") + "-1nd" in local_ids)
            ):
                continue
            steps, missing = [], set()
            rows = sorted(self.knowledge.steps[item["key"]], key=lambda row: row["order"])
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

    def binding(self, meaning):
        return {**self.knowledge.binding(meaning, self.rom, self.probe), "image": self.image}

    def export(self):
        found = super().export()
        index_by_id = {row["id"]: position for position, row in enumerate(found["nodes"])}
        maps_by_fn = defaultdict(set)
        for src, dst, kind_idx, _role_idx in found["edges"]:
            if architecture_model.EDGE_KINDS[kind_idx] in ("data", "control"):
                if (
                    found["nodes"][src]["kind"] in ("map", "axis")
                    and found["nodes"][dst]["kind"] == "function"
                ):
                    maps_by_fn[dst].add(src)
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
            clusters_out = []
            assigned = set()
            if curated_defs:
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
            elif raw_clusters:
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
            standalone = [
                idx
                for idx in block_row["members"]
                if found["nodes"][idx]["kind"] == "function" and idx not in assigned
            ]
            if standalone and clusters_out:
                maps = sorted({mp for fn in standalone for mp in maps_by_fn.get(fn, ())})
                clusters_out.append(
                    {
                        "id": "isolated",
                        "slug": "standalone",
                        "label": "Standalone functions",
                        "curated": False,
                        "isolated": True,
                        "members": standalone,
                        "coordinators": standalone[:1],
                        "maps": maps,
                    }
                )
            if len(clusters_out) >= 2:
                block_row["clusters"] = clusters_out
            if raw_clusters:
                bus_indices = [
                    index_by_id[f"signal:{addr:08x}"]
                    for addr in raw_clusters.get("bus_signals", ())
                    if f"signal:{addr:08x}" in index_by_id
                ]
                if bus_indices:
                    block_row["busSignals"] = bus_indices
        bitmasks_out = {}
        for (fn_id, ram_id), (rm, wm) in sorted(self.access_masks.items()):
            if (0 < rm < 0xFF) or (0 < wm < 0xFF):
                if fn_id in index_by_id and ram_id in index_by_id:
                    bitmasks_out[f"{index_by_id[fn_id]}:{index_by_id[ram_id]}"] = [rm, wm]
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
