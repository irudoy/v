"""Curated structure loading, validation, and block attribution for Architecture."""

from __future__ import annotations

from collections import Counter, defaultdict, deque

from tools.romviz.architecture_schema import (
    BLOCK_KEYS,
    CHAIN_KEYS,
    DIRECTIONS,
    EFFECTS,
    ENDPOINT_KEYS,
    FLOW_KINDS,
    LANES,
    REFERENCE_RE,
    REVIEWED_KINDS,
    SIGNS,
    STAGE_KEYS,
    STEP_KEYS,
    UNATTRIBUTED_STAGE,
    Block,
    Chain,
    Endpoint,
    Stage,
    Step,
    _repo_path,
    first_sentence,
    spec_addresses,
)


class _ArchitectureLoaderMixin:
    """Mixin implementing curated structure loading, coverage, and block derivation."""

    def _load_stages(self):
        stages = []
        seen = set()
        for index, value in enumerate(self.raw.get("stage", [])):
            context = f"stage[{index}]"
            value = self._table(context, value, STAGE_KEYS, STAGE_KEYS)
            if value is None:
                continue
            identifier = self._identifier(context, value, seen)
            lane = value.get("lane")
            if lane not in LANES:
                self._error(f"{context}.lane {lane!r} is not one of {list(LANES)}")
            stages.append(
                Stage(
                    identifier,
                    self._text(context, value, "name"),
                    lane,
                    self._text(context, value, "summary"),
                )
            )
        return stages

    def _resolve(self, context, text, kinds=None, allow_unreviewed=False):
        """Resolve a source reference to a node id."""
        match = REFERENCE_RE.fullmatch(text or "")
        if not match:
            self._error(f"{context}: {text!r} is not an eight-digit lowercase address")
            return None
        prefix, addr = match.groups()
        if prefix:
            node_id = f"{prefix}:{addr}"
            if node_id not in self.nodes:
                self._error(f"{context}: {text} is not a reviewed {prefix}")
                return None
            if kinds and prefix not in kinds:
                self._error(f"{context}: {text} is a {prefix}, expected {'/'.join(kinds)}")
                return None
            return node_id
        node_id = self._reviewed_id(addr, kinds or REVIEWED_KINDS)
        if node_id:
            return node_id
        if allow_unreviewed:
            return self._unreviewed(addr)
        other = self._reviewed_id(addr)
        if other:
            self._error(
                f"{context}: {text} is a {self.nodes[other].kind}, expected {'/'.join(kinds)}"
            )
        else:
            expected = "/".join(kinds or REVIEWED_KINDS)
            self._error(f"{context}: {text} is not a reviewed {expected} in the ledgers")
        return None

    def _load_blocks(self):
        blocks = []
        seen = set()
        stage_ids = {stage.id for stage in self.stages}
        for index, value in enumerate(self.raw.get("block", [])):
            context = f"block[{index}]"
            value = self._table(
                context, value, BLOCK_KEYS, {"id", "name", "stage", "summary", "functions"}
            )
            if value is None:
                continue
            identifier = self._identifier(context, value, seen)
            context = f"block {identifier}"
            stage = value.get("stage")
            if stage not in stage_ids:
                self._error(f"{context}.stage {stage!r} is not a declared stage")
            generic = value.get("generic", False)
            if type(generic) is not bool:
                self._error(f"{context}.generic must be a boolean")
            functions = tuple(
                node_id
                for text in self._list(context, value, "functions")
                if (node_id := self._resolve(f"{context}.functions", text, ("function",)))
            )
            maps = tuple(
                node_id
                for text in self._list(context, value, "maps")
                if (node_id := self._resolve(f"{context}.maps", text, ("map", "axis")))
            )
            signals = tuple(
                node_id
                for text in self._list(context, value, "signals")
                if (node_id := self._resolve(f"{context}.signals", text, ("signal", "register")))
            )
            for name, items in (("functions", functions), ("maps", maps), ("signals", signals)):
                repeated = sorted(item for item, count in Counter(items).items() if count > 1)
                if repeated:
                    self._error(f"{context}.{name} repeats {repeated}")
            blocks.append(
                Block(
                    identifier,
                    self._text(context, value, "name"),
                    stage,
                    self._text(context, value, "summary"),
                    self._specs(context, value),
                    functions,
                    maps,
                    signals,
                    bool(generic),
                )
            )
        return blocks

    def _load_endpoints(self):
        endpoints = []
        seen = set()
        block_ids = {block.id for block in self.blocks}
        for index, value in enumerate(self.raw.get("endpoint", [])):
            context = f"endpoint[{index}]"
            value = self._table(
                context,
                value,
                ENDPOINT_KEYS,
                {"id", "name", "direction", "block", "peripheral", "summary"},
            )
            if value is None:
                continue
            identifier = self._identifier(context, value, seen)
            context = f"endpoint {identifier}"
            direction = value.get("direction")
            if direction not in DIRECTIONS:
                self._error(f"{context}.direction {direction!r} is not one of {list(DIRECTIONS)}")
            block = value.get("block")
            if block not in block_ids:
                self._error(f"{context}.block {block!r} is not a declared block")
            registers = tuple(
                node_id
                for text in self._list(context, value, "registers")
                if (node_id := self._resolve(f"{context}.registers", text, ("register", "signal")))
            )
            functions = tuple(
                node_id
                for text in self._list(context, value, "functions")
                if (node_id := self._resolve(f"{context}.functions", text, ("function",)))
            )
            if not registers and not functions:
                self._error(f"{context} names neither registers nor functions")
            endpoints.append(
                Endpoint(
                    identifier,
                    self._text(context, value, "name"),
                    direction,
                    block,
                    self._text(context, value, "peripheral"),
                    self._text(context, value, "summary"),
                    registers,
                    functions,
                    self._specs(context, value),
                )
            )
        return endpoints

    def _spec_index(self, spec):
        if spec not in self._spec_cache:
            self._spec_cache[spec] = spec_addresses(_repo_path(spec).read_text(encoding="utf-8"))
        return self._spec_cache[spec]

    def _connected(self, nodes):
        """Return true when ledger relations join the step inside its node set."""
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

    def _load_chains(self):
        chains = []
        seen = set()
        for index, value in enumerate(self.raw.get("chain", [])):
            context = f"chain[{index}]"
            value = self._table(
                context,
                value,
                CHAIN_KEYS,
                {"id", "name", "summary", "quantity", "output", "step"},
            )
            if value is None:
                continue
            identifier = self._identifier(context, value, seen)
            context = f"chain {identifier}"
            specs = self._specs(context, value)
            output = self._resolve(f"{context}.output", value.get("output"), allow_unreviewed=True)
            steps = []
            raw_steps = value.get("step", [])
            if not isinstance(raw_steps, list) or not raw_steps:
                self._error(f"{context} declares no steps")
                raw_steps = []
            pairs = set()
            for number, raw in enumerate(raw_steps, 1):
                step_context = f"{context} step {number}"
                raw = self._table(step_context, raw, STEP_KEYS, {"from", "to", "effect", "sign"})
                if raw is None:
                    continue
                source = self._resolve(
                    f"{step_context}.from", raw.get("from"), allow_unreviewed=True
                )
                target = self._resolve(f"{step_context}.to", raw.get("to"), allow_unreviewed=True)
                via = tuple(
                    node_id
                    for text in self._list(step_context, raw, "via")
                    if (
                        node_id := self._resolve(f"{step_context}.via", text, allow_unreviewed=True)
                    )
                )
                effect = raw.get("effect")
                sign = raw.get("sign")
                if effect not in EFFECTS:
                    self._error(f"{step_context}.effect {effect!r} is not one of {list(EFFECTS)}")
                if sign not in SIGNS:
                    self._error(f"{step_context}.sign {sign!r} is not one of {list(SIGNS)}")
                note = raw.get("note", "")
                if not isinstance(note, str):
                    self._error(f"{step_context}.note must be a string")
                    note = ""
                step_specs = self._specs(step_context, raw)
                if not source or not target:
                    continue
                if source == target:
                    self._error(f"{step_context} joins {raw.get('from')} to itself")
                    continue
                if (source, target) in pairs:
                    self._error(f"{step_context} repeats {raw.get('from')} -> {raw.get('to')}")
                pairs.add((source, target))
                step = Step(source, target, effect, sign, via, " ".join(note.split()), step_specs)
                if "research" in raw:
                    from kb import research

                    record = raw["research"]
                    if (
                        not isinstance(record, dict)
                        or set(record) != research.KEYS
                        or record.get("state") != "unresolved"
                    ):
                        self._error(
                            f"{step_context}.research needs one unresolved source-bound record"
                        )
                    else:
                        step.research = record
                members = (source, target, *via)
                if self._connected(members):
                    step.support = "ledger"
                else:
                    named = step_specs + specs
                    addresses = {self.nodes[node].addr for node in members}
                    backing = [spec for spec in named if addresses <= self._spec_index(spec)]
                    if backing:
                        step.support = "specification"
                    else:
                        self._error(
                            f"{step_context} ({raw.get('from')} -> {raw.get('to')}) has no "
                            "ledger relation inside its from/to/via nodes, and no named "
                            "specification states all of them"
                        )
                steps.append(step)
            chain = Chain(
                identifier,
                self._text(context, value, "name"),
                self._text(context, value, "summary"),
                self._text(context, value, "quantity"),
                output,
                specs,
                steps,
            )
            if (
                output
                and steps
                and output not in {node for step in steps for node in (step.source, step.target)}
            ):
                self._error(f"{context}.output is not a node of its steps")
            if self._cyclic(steps):
                self._error(f"{context} steps form a cycle")
            chains.append(chain)
        return chains

    @staticmethod
    def _cyclic(steps):
        following = defaultdict(list)
        for step in steps:
            following[step.source].append(step.target)
        state = {}

        def visit(node):
            state[node] = 1
            for target in following[node]:
                if state.get(target) == 1:
                    return True
                if target not in state and visit(target):
                    return True
            state[node] = 2
            return False

        return any(node not in state and visit(node) for node in list(following))

    def _check_coverage(self):
        placed = Counter(function for block in self.blocks for function in block.functions)
        repeated = sorted(node for node, count in placed.items() if count > 1)
        for node in repeated:
            owners = [block.id for block in self.blocks if node in block.functions]
            self._error(f"{self.nodes[node].addr} is placed in several blocks: {owners}")
        unplaced = sorted(
            node_id
            for node_id, node in self.nodes.items()
            if node.kind == "function" and node_id not in placed
        )
        for node_id in unplaced:
            node = self.nodes[node_id]
            self._error(
                f"reviewed function {node.addr} has no block: {first_sentence(node.text, limit=72)}"
            )
        if unplaced:
            self._error(
                "place each reviewed function in one block; "
                "`uv run python tools/romviz/architecture.py suggest` ranks candidate blocks"
            )
        for block in self.blocks:
            if (
                block.stage != UNATTRIBUTED_STAGE
                and not block.functions
                and not any(endpoint.block == block.id for endpoint in self.endpoints)
            ):
                self._error(f"block {block.id} has neither functions nor endpoints")

    @staticmethod
    def _vote(owners, order, generic):
        """Return the block with most owners; shared kernels own no derived node."""
        votes = Counter(owner for owner in owners if owner and owner not in generic)
        if not votes:
            return None
        return min(votes, key=lambda owner: (-votes[owner], order[owner]))

    def _derive_blocks(self):
        order = {block.id: index for index, block in enumerate(self.blocks)}
        generic = {block.id for block in self.blocks if block.generic}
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

        def function_owner(node_id):
            node = self.nodes[node_id]
            return node.block if node.kind == "function" else None

        for node in self.nodes.values():
            if node.pinned or node.kind != "map":
                continue
            readers = [
                function_owner(edge.target)
                for edge in self.outgoing.get(node.id, ())
                if edge.kind in FLOW_KINDS
            ]
            node.block = self._vote(readers, order, generic) or self._vote(
                [function_owner(other) for other in self.adjacent.get(node.id, ())],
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
                [function_owner(other) for other in self.adjacent.get(node.id, ())],
                order,
                generic,
            )
        data_kinds = {"signal", "register", "ram", "io"}
        pending = []
        for node in self.nodes.values():
            if node.pinned or node.kind not in data_kinds:
                continue
            writers = [
                function_owner(edge.source)
                for edge in self.incoming.get(node.id, ())
                if edge.kind == "data"
            ]
            node.block = self._vote(writers, order, generic)
            if node.block is None:
                pending.append(node)
        # A copy written only by a generic block, such as a scheduler snapshot,
        # belongs to the block that owns the value it copies.
        changed = True
        while changed:
            changed = False
            for node in pending:
                if node.block:
                    continue
                sources = [
                    self.nodes[edge.source].block
                    for edge in self.incoming.get(node.id, ())
                    if edge.kind == "data" and self.nodes[edge.source].kind in data_kinds
                ]
                owner = self._vote(sources, order, generic)
                if owner:
                    node.block = owner
                    changed = True
        for node in pending:
            if node.block is None and node.kind in {"register", "io"}:
                node.block = self._vote(
                    [
                        function_owner(edge.target)
                        for edge in self.outgoing.get(node.id, ())
                        if edge.kind in FLOW_KINDS
                    ],
                    order,
                    generic,
                )

    def _check_map_attribution(self):
        """Every code-confidence map outside the dead role reaches a block."""
        orphans = sorted(
            (
                node
                for node in self.nodes.values()
                if node.kind == "map"
                and node.block is None
                and node.confidence == "code"
                and node.role != "dead"
            ),
            key=lambda node: node.addr,
        )
        for node in orphans:
            self._error(f"code-confidence map {node.addr} has no block: {node.label}")
        if orphans:
            self._error(
                "place a function that reads each such map in a block, "
                "or pin the map in the maps array of a block"
            )
