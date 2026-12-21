(() => {
  "use strict";

  const svgNS = "http://www.w3.org/2000/svg";
  const FLOW_KINDS = new Set(["data", "control"]);
  const PATCH_FLASH_KINDS = new Set([
    "patch-hook",
    "patch-code",
    "patch-flash-data",
    "patch-map-copy",
    "patch-axis",
    "patch-parameter",
    "patch-did",
  ]);
  const PATCH_KINDS = new Set([...PATCH_FLASH_KINDS, "patch-ram-data"]);
  const CODE_KINDS = new Set(["function", "map", "axis", "rom", ...PATCH_FLASH_KINDS]);
  const DATA_KINDS = new Set(["signal", "register", "ram", "io", "patch-ram-data"]);
  const KIND_ORDER = [
    "function",
    "map",
    "axis",
    "signal",
    "register",
    "patch-hook",
    "patch-code",
    "patch-map-copy",
    "patch-axis",
    "patch-flash-data",
    "patch-ram-data",
    "patch-parameter",
    "patch-did",
    "ram",
    "io",
    "rom",
    "other",
  ];
  const KIND_LABELS = {
    function: "Function",
    map: "Map",
    axis: "Axis",
    signal: "Signal",
    register: "Register",
    "patch-hook": "Patch hook",
    "patch-code": "Injected code",
    "patch-flash-data": "Flash data",
    "patch-ram-data": "RAM data",
    "patch-map-copy": "Bank copy",
    "patch-axis": "Custom axis",
    "patch-parameter": "Patch parameter",
    "patch-did": "Patch DID",
    ram: "Unreviewed RAM",
    io: "Unreviewed I/O",
    rom: "Unreviewed ROM",
    other: "Unreviewed address",
  };
  const KIND_PLURALS = {
    function: "functions",
    map: "maps",
    axis: "axes",
    signal: "signals",
    register: "registers",
    "patch-hook": "hooks",
    "patch-code": "code regions",
    "patch-flash-data": "Flash data",
    "patch-ram-data": "RAM data",
    "patch-map-copy": "bank copies",
    "patch-axis": "custom axes",
    "patch-parameter": "parameters",
    "patch-did": "DIDs",
    ram: "RAM cells",
    io: "I/O registers",
    rom: "ROM items",
    other: "other",
  };
  const KIND_SHORT = {
    function: "fn",
    map: "map",
    axis: "axis",
    signal: "sig",
    register: "reg",
    "patch-hook": "hook",
    "patch-code": "code",
    "patch-flash-data": "flash",
    "patch-ram-data": "ram",
    "patch-map-copy": "copy",
    "patch-axis": "axis",
    "patch-parameter": "param",
    "patch-did": "did",
    ram: "ram",
    io: "io",
    rom: "rom",
    other: "addr",
  };
  // Levels below code: a box with one of them has a dashed frame.
  const TENTATIVE_LEVELS = new Set(["pattern", "candidate"]);
  // Level colors and the coverage states that count as bound.
  const LEVEL_TINTS = new Set(["silicon", "code", "candidate", "pattern"]);
  const BOUND_LETTERS = new Set(["S", "C", "D", "P", "B"]);
  const BOUND_STATES = new Set(["silicon", "code", "candidate", "pattern", "bound"]);
  const COVERAGE_LIMIT = 40;
  const TITLE_LINE = 13;
  const SECTION_STORAGE = "romviz-arch-open-sections";
  const SIGN_GLYPHS = {positive: "+", negative: "-", none: "0", mixed: "\u00B1"};
  const SIGN_PHRASES = {
    positive: "increases",
    negative: "decreases",
    none: "has no established signed effect on",
    mixed: "has path-dependent effects on",
  };
  const MODE_LABELS = {layout: "Layout"};
  const TRACE_DEPTH = 16;
  const READABLE_SCALE = 0.65;
  const MIN_DETAIL_FIT = 0.42;
  const MAX_DETAIL_FIT = 0.95;
  const NEIGHBOR_LIMIT = 28;
  const LIST_LIMIT = 12;
  const SYSTEM_BOX = {blockWidth: 188, blockHeight: 48, endpointWidth: 166, endpointHeight: 42 + TITLE_LINE, gap: 10};
  const DEFAULT_FLOW_LIMIT = 60;
  const MINIMAP_WIDTH = 180;
  const MINIMAP_HEIGHT = 120;

  function clamp(value, minimum, maximum) {
    return Math.max(minimum, Math.min(maximum, value));
  }

  function hex(value) {
    const digits = 8;
    return `0x${value.toString(16).toUpperCase().padStart(digits, "0")}`;
  }

  function truncate(text, limit) {
    const value = String(text || "");
    return value.length > limit ? `${value.slice(0, Math.max(1, limit - 3))}...` : value;
  }

  function firstSentence(text, limit = 180) {
    const value = String(text || "").trim();
    const sentence = value.split(/(?<=[.!?])\s/)[0] || "";
    return truncate(sentence, limit);
  }

  function svg(name, attributes = {}, text = null) {
    const node = document.createElementNS(svgNS, name);
    for (const [key, value] of Object.entries(attributes)) {
      if (value !== null && value !== undefined && value !== false) {
        node.setAttribute(key, String(value));
      }
    }
    if (text !== null) node.textContent = text;
    return node;
  }

  function html(tag, attributes = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attributes)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "className") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, String(value));
    }
    for (const child of children.flat()) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  function pushTo(map, key, value) {
    if (!map.has(key)) map.set(key, []);
    map.get(key).push(value);
  }

  function patchProvenance(item) {
    const patchNode = item?.meta?.patchNode;
    if (patchNode) {
      if (patchNode.marker === "hook" || item.kind === "patch-hook") {
        return {kind: "hook", tag: "PATCH HOOK", label: "Patch hook", sources: [item.source].filter(Boolean)};
      }
      if (item.kind === "patch-map-copy") {
        return {kind: "injected", tag: "BANK COPY", label: "Bank copy", sources: [item.source].filter(Boolean)};
      }
      if (item.kind === "patch-did") {
        return {kind: "injected", tag: "DID", label: "Patch DID", sources: [item.source].filter(Boolean)};
      }
      if (item.kind === "patch-parameter") {
        return {kind: "injected", tag: "PARAM", label: "Patch parameter", sources: [item.source].filter(Boolean)};
      }
      return {
        kind: "injected",
        tag: "INJECTED",
        label: KIND_LABELS[item.kind] || "Injected object",
        sources: [item.source].filter(Boolean),
      };
    }
    const sources = (item?.source || "").split(",").map((source) => source.trim()).filter((source) => source.startsWith("patches/"));
    if (!sources.length) return null;
    const hook = item.meta?.kbKind === "hook";
    return {kind: hook ? "hook" : "reference", tag: hook ? "PATCH HOOK" : "PATCH REF",
      label: hook ? "Patch hook" : "Patch reference", sources};
  }

  function composeRawWithPatches(baseRaw, rom, profileId, showPatches, enabledPatches) {
    const layer = rom?.patchLayer;
    if (!showPatches || !profileId || profileId === "stock" || !layer?.nodes?.length) {
      return baseRaw;
    }
    const activeNodes = layer.nodes.filter(
      (item) => item.profiles.includes(profileId) && (!enabledPatches.size || enabledPatches.has(item.patch))
    );
    if (!activeNodes.length) return baseRaw;

    const nodes = baseRaw.nodes.slice();
    const edgeKinds = baseRaw.edgeKinds.slice();
    const edgeRoles = baseRaw.edgeRoles.slice();
    const edges = baseRaw.edges.slice();
    const edgeEvidence = (baseRaw.edgeEvidence || []).slice();
    const stages = baseRaw.stages.slice();
    const blocks = baseRaw.blocks.slice();
    const flows = baseRaw.flows.slice();

    const kindIndex = (kind) => {
      const idx = edgeKinds.indexOf(kind);
      if (idx >= 0) return idx;
      edgeKinds.push(kind);
      return edgeKinds.length - 1;
    };
    const roleIndex = (role) => {
      const idx = edgeRoles.indexOf(role);
      if (idx >= 0) return idx;
      edgeRoles.push(role);
      return edgeRoles.length - 1;
    };

    const nodeIndexById = new Map(nodes.map((item, idx) => [item.id, idx]));
    const blockMembers = new Map();
    const blockFunctions = new Map();
    const blockMaps = new Map();
    const blockSignals = new Map();

    for (const pnode of activeNodes) {
      const idx = nodes.length;
      nodes.push({
        id: pnode.id,
        kind: pnode.kind,
        addr: pnode.addr,
        label: pnode.label,
        text: pnode.description || "",
        note: "",
        confidence: pnode.patchStatus || "",
        role: pnode.patchLabel || pnode.patch,
        units: "",
        source: pnode.source || "",
        meta: {patchNode: pnode},
        block: pnode.block,
        pinned: false,
      });
      nodeIndexById.set(pnode.id, idx);
      pushTo(blockMembers, pnode.block, idx);
      if (pnode.kind === "patch-hook" || pnode.kind === "patch-code") {
        pushTo(blockFunctions, pnode.block, idx);
      } else if (pnode.kind === "patch-map-copy" || pnode.kind === "patch-axis" || pnode.kind === "patch-parameter") {
        pushTo(blockMaps, pnode.block, idx);
      } else {
        pushTo(blockSignals, pnode.block, idx);
      }
    }

    const activeBlocks = (layer.blocks || []).filter(
      (block) => block.profiles.includes(profileId) && blockMembers.has(block.id)
    );
    if (activeBlocks.length) {
      stages.push({
        id: "patches",
        name: "Patches",
        lane: "patches",
        summary: `Active ${profileId} runtime patches for ${rom.id}.`,
      });
      for (const pblock of activeBlocks) {
        const members = blockMembers.get(pblock.id) || [];
        blocks.push({
          id: pblock.id,
          name: pblock.name,
          stage: "patches",
          summary: `${pblock.name} (${pblock.status}) · ${members.length} patch objects from ${pblock.source}.`,
          specs: [pblock.source],
          functions: blockFunctions.get(pblock.id) || [],
          maps: blockMaps.get(pblock.id) || [],
          signals: blockSignals.get(pblock.id) || [],
          members,
          inventory: members,
          generic: false,
          isPatchBlock: true,
          patch: pblock.patch,
          patchStatus: pblock.status,
        });
      }
    }

    const flowMap = new Map();
    const activeEdges = (layer.edges || []).filter(
      (edge) => edge.profiles.includes(profileId) && (!enabledPatches.size || enabledPatches.has(edge.patch))
    );
    for (const pedge of activeEdges) {
      const fromIdx = nodeIndexById.get(pedge.from);
      const toIdx = nodeIndexById.get(pedge.to);
      if (fromIdx === undefined || toIdx === undefined) continue;
      const mappedKind = pedge.kind === "patch-control" ? "control" : "data";
      edges.push([fromIdx, toIdx, kindIndex(mappedKind), roleIndex(pedge.role)]);
      edgeEvidence.push({
        from: pedge.from,
        to: pedge.to,
        kind: mappedKind,
        origins: [`patch: ${pedge.binding}`],
      });
      const fromBlock = nodes[fromIdx].block;
      const toBlock = nodes[toIdx].block;
      if (fromBlock && toBlock && fromBlock !== toBlock) {
        const flowKey = `${fromBlock}>${toBlock}`;
        let flow = flowMap.get(flowKey);
        if (!flow) {
          flow = {from: fromBlock, to: toBlock, weight: 0, carriers: [], isPatchFlow: true};
          flowMap.set(flowKey, flow);
        }
        flow.weight += 1;
        if (!flow.carriers.includes(fromIdx)) flow.carriers.push(fromIdx);
        if (!flow.carriers.includes(toIdx)) flow.carriers.push(toIdx);
      }
    }
    for (const flow of flowMap.values()) {
      flows.push(flow);
    }

    return {
      ...baseRaw,
      nodes,
      edgeKinds,
      edgeRoles,
      edges,
      edgeEvidence,
      stages,
      blocks,
      flows,
      activePatchCount: activeNodes.length,
    };
  }

  function prepare(raw) {
    const nodes = raw.nodes;
    const patchOrigins = nodes.map(patchProvenance);
    for (const [from, to] of raw.edges || []) {
      if (nodes[from]?.meta?.patchNode && !nodes[to]?.meta?.patchNode && !patchOrigins[to]) {
        const src = nodes[from].source || "";
        patchOrigins[to] = {
          kind: "reference",
          tag: "PATCH REF",
          label: "Referenced by active patch",
          sources: src ? [src] : [],
        };
      }
    }
    const count = nodes.length;
    const nodeById = new Map(nodes.map((node, index) => [node.id, index]));
    const relationOrigins = Array.from({length: count}, () => new Map());
    for (const edge of raw.edgeEvidence || []) {
      for (const id of [edge.from, edge.to]) {
        const index = nodeById.get(id);
        if (index === undefined) continue;
        for (const origin of edge.origins) {
          const counts = relationOrigins[index];
          counts.set(origin, (counts.get(origin) || 0) + 1);
        }
      }
    }
    const inFlow = Array.from({length: count}, () => []);
    const outFlow = Array.from({length: count}, () => []);
    const inOther = Array.from({length: count}, () => []);
    const outOther = Array.from({length: count}, () => []);
    for (const [source, target, kindIndex, roleIndex] of raw.edges) {
      const kind = raw.edgeKinds[kindIndex];
      const role = raw.edgeRoles[roleIndex];
      if (FLOW_KINDS.has(kind)) {
        outFlow[source].push({node: target, kind, role});
        inFlow[target].push({node: source, kind, role});
      } else {
        outOther[source].push({node: target, kind, role});
        inOther[target].push({node: source, kind, role});
      }
    }
    const blockCounts = new Map();
    for (const block of raw.blocks) {
      const counts = {};
      for (const member of block.members) {
        const kind = nodes[member].kind;
        counts[kind] = (counts[kind] || 0) + 1;
      }
      blockCounts.set(block.id, counts);
    }
    const chainsByNode = new Map();
    const chainBlocks = raw.chains.map(() => new Set());
    raw.chains.forEach((chain, chainIndex) => {
      const add = (node) => {
        if (!chainsByNode.has(node)) chainsByNode.set(node, new Set());
        chainsByNode.get(node).add(chainIndex);
        if (nodes[node].block) chainBlocks[chainIndex].add(nodes[node].block);
      };
      for (const step of chain.steps) {
        add(step.from);
        add(step.to);
        step.via.forEach(add);
      }
    });
    const endpointsByNode = new Map();
    for (const endpoint of raw.endpoints) {
      for (const node of [...endpoint.registers, ...endpoint.functions]) {
        pushTo(endpointsByNode, node, endpoint);
      }
    }
    const flowsOut = new Map();
    const flowsIn = new Map();
    for (const flow of raw.flows) {
      pushTo(flowsOut, flow.from, flow);
      pushTo(flowsIn, flow.to, flow);
    }
    // Shared kernels and the scheduler serve every block; a derived path
    // through them does not describe a data flow of the calling blocks.
    const generic = new Set(raw.blocks.filter((block) => block.generic).map((block) => block.id));
    const relays = nodes.map((node) => !(node.kind === "function" && generic.has(node.block)));
    return {
      raw,
      nodes,
      patchOrigins,
      relays,
      inFlow,
      outFlow,
      inOther,
      outOther,
      nodeById,
      byMeaning: new Map(nodes.map((node, index) => [node.meta?.binding?.meaning, index])
        .filter(([meaning]) => meaning)),
      relationOrigins,
      blockById: new Map(raw.blocks.map((block) => [block.id, block])),
      stageById: new Map(raw.stages.map((stage) => [stage.id, stage])),
      endpointById: new Map(raw.endpoints.map((endpoint) => [endpoint.id, endpoint])),
      chainById: new Map(raw.chains.map((chain, index) => [chain.id, index])),
      blockCounts,
      chainsByNode,
      chainBlocks,
      endpointsByNode,
      flowsOut,
      flowsIn,
      searchText: nodes.map((node, index) => [
        node.label,
        patchOrigins[index]?.label,
        ...(patchOrigins[index]?.sources || []).map((source) => source.replaceAll("-", " ")),
        node.addr,
        node.id,
        node.kind,
        node.block || "",
        node.role || "",
        node.units || "",
        node.text || "",
        node.meta?.binding?.meaning || "",
        node.meta?.binding?.name || "",
        node.meta?.binding?.reference || "",
        node.meta?.editor?.name || "",
        node.meta?.editor?.category || "",
        node.meta?.patchNode?.fullLabel || "",
        node.meta?.patchNode?.patch || "",
        node.meta?.patchNode?.patchLabel || "",
        node.meta?.patchNode?.patchStatus || "",
        node.meta?.patchNode?.source || "",
        ...(node.meta?.patchNode?.meta?.published || []).map((entry) => entry.name || ""),
        ...(node.meta?.binding?.former || []),
        ...(node.meta?.binding?.symbols || []).map((symbol) => symbol.name || ""),
      ].join(" ").toLowerCase()),
    };
  }

  function prepareBinding(binding, model) {
    const reverse = new Map();
    for (const [index, node] of model.nodes.entries()) {
      if (!reverse.has(node.addr)) reverse.set(node.addr, index);
    }
    return {...binding, reverse};
  }

  function bezier(a, b, orientation = "horizontal") {
    let points;
    if (orientation === "vertical") {
      const ax = a.x + a.w / 2;
      const bx = b.x + b.w / 2;
      if (b.y >= a.y + a.h - 1) {
        const y1 = a.y + a.h;
        const y2 = b.y;
        const dy = Math.max(24, (y2 - y1) * 0.48);
        points = [[ax, y1], [ax, y1 + dy], [bx, y2 - dy], [bx, y2]];
      } else if (b.y + b.h <= a.y + 1) {
        const y1 = a.y;
        const y2 = b.y + b.h;
        if (Math.abs(ax - bx) < 48) {
          const xr = Math.max(a.x + a.w, b.x + b.w) + 36 + Math.min(120, Math.abs(y1 - y2) * 0.12);
          points = [[a.x + a.w, a.y + a.h / 2], [xr, a.y + a.h / 2], [xr, b.y + b.h / 2], [b.x + b.w, b.y + b.h / 2]];
        } else {
          const dy = Math.max(24, (y1 - y2) * 0.48);
          points = [[ax, y1], [ax, y1 - dy], [bx, y2 + dy], [bx, y2]];
        }
      } else {
        const y1 = a.y + a.h;
        const y2 = b.y + b.h;
        const bulge = 26 + Math.min(90, Math.abs(bx - ax) * 0.14);
        const yb = Math.max(y1, y2) + bulge;
        points = [[ax, y1], [ax, yb], [bx, yb], [bx, y2]];
      }
    } else {
      const ay = a.y + a.h / 2;
      const by = b.y + b.h / 2;
      if (b.x >= a.x + a.w - 1) {
        const x1 = a.x + a.w;
        const x2 = b.x;
        const dx = Math.max(26, (x2 - x1) / 2);
        points = [[x1, ay], [x1 + dx, ay], [x2 - dx, by], [x2, by]];
      } else if (b.x + b.w <= a.x + 1) {
        const x1 = a.x;
        const x2 = b.x + b.w;
        const dx = Math.max(26, (x1 - x2) / 2);
        points = [[x1, ay], [x1 - dx, ay], [x2 + dx, by], [x2, by]];
      } else {
        const x1 = a.x + a.w;
        const x2 = b.x + b.w;
        const bulge = 34 + Math.min(140, Math.abs(by - ay) * 0.22);
        const xr = Math.max(x1, x2) + bulge;
        points = [[x1, ay], [xr, ay], [xr, by], [x2, by]];
      }
    }
    const [p0, p1, p2, p3] = points;
    const mid = [
      (p0[0] + 3 * p1[0] + 3 * p2[0] + p3[0]) / 8,
      (p0[1] + 3 * p1[1] + 3 * p2[1] + p3[1]) / 8,
    ];
    const d = `M${p0[0].toFixed(1)},${p0[1].toFixed(1)} C${p1[0].toFixed(1)},${p1[1].toFixed(1)} ${p2[0].toFixed(1)},${p2[1].toFixed(1)} ${p3[0].toFixed(1)},${p3[1].toFixed(1)}`;
    return {d, mid};
  }

  // Longest-path layering with barycentric ordering; tall layers wrap into
  // several columns (horizontal) or rows (vertical), and overly wide graphs
  // switch to top-down automatically when orientation is "auto".
  function layered(items, links, options = {}) {
    const {
      first = new Set(),
      last = new Set(),
      columnGap = 88,
      rowGap = 14,
      maxPerColumn = 14,
      orientation = "horizontal",
      maxPerRow = 6,
      verticalGap = 68,
      horizontalGap = 20,
      autoVerticalAspect = 2.4,
      autoVerticalMinLayers = 6,
    } = options;
    const index = new Map(items.map((item, position) => [item.key, position]));
    const successors = items.map(() => new Set());
    const predecessors = items.map(() => new Set());
    for (const link of links) {
      const source = index.get(link.from);
      const target = index.get(link.to);
      if (source === undefined || target === undefined || source === target) continue;
      if (first.has(link.to) || last.has(link.from)) continue;
      successors[source].add(target);
      predecessors[target].add(source);
    }
    const color = new Uint8Array(items.length);
    const back = new Set();
    for (let start = 0; start < items.length; start += 1) {
      if (color[start]) continue;
      const stack = [[start, [...successors[start]], 0]];
      color[start] = 1;
      while (stack.length) {
        const frame = stack[stack.length - 1];
        if (frame[2] >= frame[1].length) {
          color[frame[0]] = 2;
          stack.pop();
          continue;
        }
        const next = frame[1][frame[2]];
        frame[2] += 1;
        if (color[next] === 1) back.add(`${frame[0]}>${next}`);
        else if (!color[next]) {
          color[next] = 1;
          stack.push([next, [...successors[next]], 0]);
        }
      }
    }
    const layer = new Int32Array(items.length);
    const indegree = new Int32Array(items.length);
    const forward = items.map(() => []);
    successors.forEach((targets, source) => {
      for (const target of targets) {
        if (back.has(`${source}>${target}`)) continue;
        forward[source].push(target);
        indegree[target] += 1;
      }
    });
    const queue = [];
    indegree.forEach((value, position) => {
      if (!value) queue.push(position);
    });
    while (queue.length) {
      const node = queue.shift();
      for (const target of forward[node]) {
        layer[target] = Math.max(layer[target], layer[node] + 1);
        indegree[target] -= 1;
        if (!indegree[target]) queue.push(target);
      }
    }
    items.forEach((item, position) => {
      if (first.has(item.key)) layer[position] = 0;
      else if (first.size) layer[position] = Math.max(1, layer[position]);
    });
    let maximum = 0;
    items.forEach((item, position) => {
      if (!last.has(item.key)) maximum = Math.max(maximum, layer[position]);
    });
    items.forEach((item, position) => {
      if (last.has(item.key)) layer[position] = maximum + 1;
    });
    const layers = [];
    items.forEach((item, position) => {
      (layers[layer[position]] ||= []).push(position);
    });
    const compact = layers.filter(Boolean);
    const order = new Float64Array(items.length);
    compact.forEach((members) => members.forEach((node, position) => {
      order[node] = position;
    }));
    const sweep = (members, neighbors) => {
      const keyed = members.map((node) => {
        const values = [...neighbors[node]].map((other) => order[other]);
        const value = values.length
          ? values.reduce((sum, item) => sum + item, 0) / values.length
          : order[node];
        return [value, order[node], node];
      });
      keyed.sort((left, right) => left[0] - right[0] || left[1] - right[1]);
      keyed.forEach((entry, position) => {
        order[entry[2]] = position;
      });
      members.sort((left, right) => order[left] - order[right]);
    };
    for (let pass = 0; pass < 4; pass += 1) {
      for (let position = 1; position < compact.length; position += 1) {
        sweep(compact[position], predecessors);
      }
      for (let position = compact.length - 2; position >= 0; position -= 1) {
        sweep(compact[position], successors);
      }
    }
    const placeHorizontal = (layersList, interleavedSet) => {
      const columns = [];
      layersList.forEach((members, layerIndex) => {
        const count = Math.ceil(members.length / maxPerColumn);
        for (let column = 0; column < count; column += 1) {
          columns.push(interleavedSet.has(layerIndex)
            ? members.filter((_node, position) => position % count === column)
            : members.slice(column * maxPerColumn, (column + 1) * maxPerColumn));
        }
      });
      const heights = columns.map((members) => members.reduce(
        (sum, node, position) => sum + items[node].height + (position ? rowGap : 0),
        0,
      ));
      const height = Math.max(1, ...heights);
      const boxes = new Map();
      let x = 0;
      columns.forEach((members, column) => {
        const width = Math.max(...members.map((node) => items[node].width));
        let y = (height - heights[column]) / 2;
        for (const node of members) {
          const item = items[node];
          boxes.set(item.key, {x: x + (width - item.width) / 2, y, w: item.width, h: item.height});
          y += item.height + rowGap;
        }
        x += width + columnGap;
      });
      return {boxes, width: Math.max(1, x - columnGap), height, orientation: "horizontal"};
    };

    const placeVertical = (layersList, interleavedSet) => {
      const rows = [];
      layersList.forEach((members, layerIndex) => {
        const count = Math.ceil(members.length / maxPerRow);
        for (let row = 0; row < count; row += 1) {
          rows.push(interleavedSet.has(layerIndex)
            ? members.filter((_node, position) => position % count === row)
            : members.slice(row * maxPerRow, (row + 1) * maxPerRow));
        }
      });
      const widths = rows.map((members) => members.reduce(
        (sum, node, position) => sum + items[node].width + (position ? horizontalGap : 0),
        0,
      ));
      const width = Math.max(1, ...widths);
      const boxes = new Map();
      let y = 0;
      rows.forEach((members, row) => {
        const height = Math.max(...members.map((node) => items[node].height));
        let x = (width - widths[row]) / 2;
        for (const node of members) {
          const item = items[node];
          boxes.set(item.key, {x, y: y + (height - item.height) / 2, w: item.width, h: item.height});
          x += item.width + horizontalGap;
        }
        y += height + verticalGap;
      });
      return {boxes, width, height: Math.max(1, y - verticalGap), orientation: "vertical"};
    };

    const layoutIn = (mode) => {
      const working = compact.map((members) => members.slice());
      const interleaved = new Set();
      const place = mode === "vertical" ? placeVertical : placeHorizontal;
      const placed = place(working, interleaved);
      const center = (node) => {
        const box = placed.boxes.get(items[node].key);
        return mode === "vertical" ? box.x + box.w / 2 : box.y + box.h / 2;
      };
      const align = (members, neighbors) => {
        const keyed = members.map((node, position) => {
          const values = [...neighbors[node]].map(center);
          return [values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : center(node), position, node];
        });
        keyed.sort((left, right) => left[0] - right[0] || left[1] - right[1]);
        return keyed.map((entry) => entry[2]);
      };
      const ends = [];
      if (first.size && working.length && working[0].every((node) => first.has(items[node].key))) ends.push([0, successors]);
      const tail = working.length - 1;
      if (last.size && tail > 0 && working[tail].every((node) => last.has(items[node].key))) ends.push([tail, predecessors]);
      if (!ends.length) return placed;
      for (const [position, neighbors] of ends) {
        working[position] = align(working[position], neighbors);
        interleaved.add(position);
      }
      const aligned = place(working, interleaved);
      const fewer = crossings(items, successors, aligned, mode) < crossings(items, successors, placed, mode);
      return fewer ? aligned : placed;
    };

    if (orientation === "vertical") return layoutIn("vertical");
    const horizontal = layoutIn("horizontal");
    if (
      orientation === "auto"
      && compact.length >= autoVerticalMinLayers
      && horizontal.width / Math.max(1, horizontal.height) >= autoVerticalAspect
    ) {
      return layoutIn("vertical");
    }
    return horizontal;
  }

  // Crossings of the links of a layout, drawn as straight segments between
  // the source box exit edge and the target box entry edge.
  function crossings(items, successors, layout, orientation = "horizontal") {
    const segments = [];
    successors.forEach((targets, source) => {
      const a = layout.boxes.get(items[source].key);
      for (const target of targets) {
        const b = layout.boxes.get(items[target].key);
        if (orientation === "vertical") {
          segments.push([a.x + a.w / 2, a.y + a.h, b.x + b.w / 2, b.y]);
        } else {
          segments.push([a.x + a.w, a.y + a.h / 2, b.x, b.y + b.h / 2]);
        }
      }
    });
    const side = (x1, y1, x2, y2, x, y) => Math.sign((y - y1) * (x2 - x1) - (y2 - y1) * (x - x1));
    let total = 0;
    for (let left = 0; left < segments.length; left += 1) {
      const [x1, y1, x2, y2] = segments[left];
      for (let right = left + 1; right < segments.length; right += 1) {
        const [x3, y3, x4, y4] = segments[right];
        if (side(x3, y3, x4, y4, x1, y1) * side(x3, y3, x4, y4, x2, y2) < 0
          && side(x1, y1, x2, y2, x3, y3) * side(x1, y1, x2, y2, x4, y4) < 0) total += 1;
      }
    }
    return total;
  }

  // Order the members of fixed columns by exchanges of neighbors that reduce
  // the weighted crossings of the links, drawn as straight segments between
  // row centers. A crossing of two links weighs the product of their weights.
  // The search starts from the given order and keeps only improvements, so
  // the result never crosses more than the given order.
  function orderColumns(columns, links, rowOf, passes = 8) {
    const keys = columns.flat();
    const indexOf = new Map(keys.map((key, index) => [key, index]));
    const column = new Int32Array(keys.length);
    const row = new Float64Array(keys.length);
    const order = columns.map((members, position) => members.map((key) => {
      const index = indexOf.get(key);
      column[index] = position;
      return index;
    }));
    const place = (members) => members.forEach((index, position) => {
      row[index] = rowOf(keys[index], position);
    });
    order.forEach(place);
    const from = [];
    const to = [];
    const weight = [];
    for (const link of links) {
      const left = indexOf.get(link.from);
      const right = indexOf.get(link.to);
      if (left === undefined || right === undefined || column[left] === column[right]) continue;
      from.push(column[left] < column[right] ? left : right);
      to.push(column[left] < column[right] ? right : left);
      weight.push(link.weight);
    }
    const incident = keys.map(() => []);
    from.forEach((index, edge) => {
      incident[index].push(edge);
      incident[to[edge]].push(edge);
    });
    const count = from.length;
    const width = columns.length;
    const start = Int32Array.from(from, (index) => column[index]);
    const end = Int32Array.from(to, (index) => column[index]);
    // The row of every link at each column it spans.
    const height = new Float64Array(count * width);
    const trace = (edge) => {
      const a = row[from[edge]];
      const b = row[to[edge]];
      for (let position = start[edge]; position <= end[edge]; position += 1) {
        height[edge * width + position] = a + (b - a) * (position - start[edge]) / (end[edge] - start[edge]);
      }
    };
    for (let edge = 0; edge < count; edge += 1) trace(edge);
    const mark = new Uint8Array(count);
    // The crossings that involve a link of the two members, each pair once.
    const cost = (first, second) => {
      const own = [...new Set([...incident[first], ...incident[second]])];
      for (const edge of own) mark[edge] = 1;
      let total = 0;
      for (const edge of own) {
        for (let other = 0; other < count; other += 1) {
          if (other === edge || (mark[other] && other < edge)) continue;
          const low = Math.max(start[edge], start[other]);
          const high = Math.min(end[edge], end[other]);
          if (low >= high) continue;
          const before = height[edge * width + low] - height[other * width + low];
          const after = height[edge * width + high] - height[other * width + high];
          if (before * after < 0) total += weight[edge] * weight[other];
        }
      }
      for (const edge of own) mark[edge] = 0;
      return total;
    };
    const exchange = (members, position) => {
      [members[position], members[position + 1]] = [members[position + 1], members[position]];
      place(members);
      for (const member of members) for (const edge of incident[member]) trace(edge);
    };
    for (let pass = 0; pass < passes; pass += 1) {
      let improved = false;
      for (const members of order) {
        for (let position = 0; position + 1 < members.length; position += 1) {
          const [first, second] = [members[position], members[position + 1]];
          const before = cost(first, second);
          exchange(members, position);
          if (cost(first, second) < before) improved = true;
          else exchange(members, position);
        }
      }
      if (!improved) break;
    }
    return order.map((members) => members.map((index) => keys[index]));
  }

  const CHAIN_TRACE_MODES = new Set(["all", "upstream", "downstream", "both"]);

  function chainAnchor(chain, chainIndex, key) {
    const parts = key?.split(":") || [];
    if (parts[0] === "node" && parts.length === 2) {
      const index = Number(parts[1]);
      const inGraph = index === chain.output || chain.steps.some((step) => step.from === index || step.to === index);
      return inGraph ? {from: index, to: index} : null;
    }
    if (parts[0] === "step" && parts.length === 3 && Number(parts[1]) === chainIndex) {
      const position = Number(parts[2]);
      const step = chain.steps[position];
      return step ? {from: step.from, to: step.to, position} : null;
    }
    return null;
  }

  function chainPath(chain, anchor, mode) {
    if (!anchor || mode === "all") return null;
    const nodes = new Set([anchor.from, anchor.to]);
    const steps = new Set();
    if (anchor.position !== undefined) steps.add(anchor.position);

    function walk(start, from, to) {
      const adjacency = new Map();
      chain.steps.forEach((step, index) => {
        if (!adjacency.has(step[from])) adjacency.set(step[from], []);
        adjacency.get(step[from]).push({next: step[to], index});
      });
      const visited = new Set([start]);
      const queue = [start];
      for (const node of queue) {
        for (const {next, index} of adjacency.get(node) || []) {
          steps.add(index);
          nodes.add(next);
          if (visited.has(next)) continue;
          visited.add(next);
          queue.push(next);
        }
      }
    }

    if (mode === "upstream" || mode === "both") walk(anchor.from, "to", "from");
    if (mode === "downstream" || mode === "both") walk(anchor.to, "from", "to");
    return {nodes, steps};
  }

  function directedGraphPath(links, anchorNodes, anchorEdgeKeys, mode) {
    if (!anchorNodes || !anchorNodes.size || mode === "all") return null;
    const nodes = new Set(anchorNodes);
    const edges = new Set(anchorEdgeKeys || []);

    function walk(starts, fromProp, toProp) {
      const adjacency = new Map();
      for (const link of links) {
        if (!adjacency.has(link[fromProp])) adjacency.set(link[fromProp], []);
        adjacency.get(link[fromProp]).push({next: link[toProp], key: link.key});
      }
      const visited = new Set(starts);
      const queue = [...starts];
      for (const current of queue) {
        for (const {next, key} of adjacency.get(current) || []) {
          if (key) edges.add(key);
          nodes.add(next);
          if (visited.has(next)) continue;
          visited.add(next);
          queue.push(next);
        }
      }
    }

    if (mode === "upstream" || mode === "both") walk(anchorNodes, "to", "from");
    if (mode === "downstream" || mode === "both") walk(anchorNodes, "from", "to");
    return {nodes, edges};
  }

  function chainSupport(step) {
    if (step.support === "graph") return "Graph-backed";
    if (step.support === "specification") return "Specification";
    if (step.support === "declared") return "Declared";
    return "Support unknown";
  }

  function enclosingBox(a, b) {
    if (!a) return b;
    if (!b) return a;
    const x = Math.min(a.x, b.x);
    const y = Math.min(a.y, b.y);
    return {x, y, w: Math.max(a.x + a.w, b.x + b.w) - x, h: Math.max(a.y + a.h, b.y + b.h) - y};
  }

  function create(bridge) {
    const elements = {
      view: document.getElementById("arch-view"),
      crumbs: $("arch-crumbs"),
      chainNavigation: $("chain-navigation"),
      chainModes: $("chain-route-modes"),
      chainPathStatus: $("chain-route-status"),
      fitChainPath: $("chain-fit-path"),
      chainOutput: $("chain-show-output"),
      search: document.getElementById("arch-search"),
      results: document.getElementById("arch-results"),
      banner: document.getElementById("arch-banner"),
      chains: document.getElementById("arch-chains"),
      activeChain: document.getElementById("arch-active-chain"),
      catalogToggle: document.getElementById("arch-catalog-toggle"),
      catalog: document.getElementById("arch-catalog"),
      chainFilter: document.getElementById("arch-chain-filter"),
      chainGroups: document.getElementById("arch-chain-groups"),
      unavailableChains: document.getElementById("arch-unavailable-chains"),
      noChains: document.getElementById("arch-no-chains"),
      profileControl: document.getElementById("arch-profile-control"),
      profilePicker: document.getElementById("arch-profile-picker"),
      patchesMenu: document.getElementById("arch-patches-menu"),
      patchesToggle: document.getElementById("arch-patches-toggle"),
      patchesBadge: document.getElementById("arch-patches-badge"),
      patchesStatus: document.getElementById("arch-patches-status"),
      patchFilters: document.getElementById("arch-patch-filters"),
      title: document.getElementById("arch-title"),
      subtitle: document.getElementById("arch-subtitle"),
      options: document.getElementById("arch-options"),
      filters: document.getElementById("arch-filters"),
      support: document.getElementById("arch-support"),
      supportOption: document.getElementById("arch-support-option"),
      externals: document.getElementById("arch-externals"),
      externalsOption: document.getElementById("arch-externals-option"),
      clusters: document.getElementById("arch-clusters"),
      clustersOption: document.getElementById("arch-clusters-option"),
      flags: document.getElementById("arch-flags"),
      flagsOption: document.getElementById("arch-flags-option"),
      bus: document.getElementById("arch-bus"),
      busOption: document.getElementById("arch-bus-option"),
      layoutOption: document.getElementById("arch-layout-option"),
      coverage: document.getElementById("arch-coverage"),
      coverageOption: document.getElementById("arch-coverage-option"),
      levels: document.getElementById("arch-levels"),
      levelsOption: document.getElementById("arch-levels-option"),
      flowOption: document.getElementById("arch-flow-option"),
      flowLimit: document.getElementById("arch-flow-limit"),
      flowLimitValue: document.getElementById("arch-flow-limit-value"),
      canvas: document.getElementById("arch-canvas"),
      minimap: document.getElementById("arch-minimap"),
      inventory: document.getElementById("arch-block-inventory"),
      legend: document.getElementById("arch-legend"),
      table: document.getElementById("arch-table"),
      details: document.getElementById("arch-details"),
      copyReference: $("arch-copy-reference"),
      inspectorTabs: $("chain-inspector-tabs"),
      detailsTab: $("chain-details-tab"),
      stepsTab: $("chain-steps-tab"),
      stepsPanel: $("chain-steps-panel"),
      stepsList: $("chain-inspector-steps"),
      stepsSummary: $("chain-steps-summary"),
      zoomIn: document.getElementById("arch-zoom-in"),
      zoomOut: document.getElementById("arch-zoom-out"),
      fit: document.getElementById("arch-fit"),
      zoomSelection: document.getElementById("arch-zoom-selection"),
      tooltip: document.getElementById("tooltip"),
    };
    const models = new Map();
    const state = {
      active: false,
      rom: null,
      model: null,
      binding: null,
      route: {type: "system"},
      selection: null,
      transform: {x: 0, y: 0, k: 1},
      bounds: null,
      fitPending: true,
      restoredTransform: null,
      hoverKey: null,
      flowHoverIndex: [],
      hoverTarget: null,
      support: false,
      showExternals: true,
      showClusters: true,
      showFlags: false,
      showBus: false,
      coverage: false,
      levels: false,
      layoutDirection: "auto",
      profile: "composed",
      showPatches: true,
      enabledPatches: new Set(),
      notice: "",
      unresolvedStep: null,
      pending: null,
      lastRom: new Map(),
      stages: new Set(),
      focus: false,
      boxes: new Map(),
      minimap: null,
      minimapPointer: null,
      inventory: null,
      flowLimit: Number(elements.flowLimit.value) || DEFAULT_FLOW_LIMIT,
      hoverChain: null,
      chainTraceMode: "both",
      chainPath: null,
      graphPath: null,
      traceGraph: null,
      inspectorTab: "details",
      stepList: null,
      catalogReturn: null,
      blockRelations: null,
      results: [],
      resultIndex: -1,
      pointers: new Map(),
      drag: null,
      pinch: null,
      viewport: null,
      tips: new Map(),
      framePending: false,
      openSections: readOpenSections(),
    };

    function readOpenSections() {
      try {
        return new Set(JSON.parse(window.localStorage.getItem(SECTION_STORAGE) || "[]"));
      } catch {
        return new Set();
      }
    }

    function rememberSection(title, open) {
      if (open) state.openSections.add(title);
      else state.openSections.delete(title);
      try {
        window.localStorage.setItem(SECTION_STORAGE, JSON.stringify([...state.openSections]));
      } catch {
        // The open state is a convenience; the panel works without storage.
      }
    }

    function model() {
      return state.model;
    }

    function node(index) {
      return state.model.nodes[index];
    }

    function blockName(blockId) {
      const block = blockId && state.model.blockById.get(blockId);
      return block ? block.name : "Unassigned";
    }

    function emptyBlockMessage() {
      return `No functions, maps, axes, or signals are bound to this block on ${state.rom.id}.`;
    }

    function addressInfo(index) {
      const item = node(index);
      const patchNode = item.meta?.patchNode;
      if (patchNode) {
        const startText = hex(patchNode.start);
        const endText = hex(patchNode.end);
        const text = patchNode.exactExtent && patchNode.end > patchNode.start
          ? `${startText} - ${endText}`
          : startText;
        const inFlash = patchNode.space === "flash" && patchNode.start < state.rom.size;
        return {
          text,
          reference: startText,
          jump: inFlash ? patchNode.start : null,
          addressObjectId: patchNode.addressObjectId || null,
          addressObjectIds: patchNode.addressObjectIds || [],
          space: patchNode.space,
          status: patchNode.patchStatus || "composed",
        };
      }
      const value = Number.parseInt(item.addr, 16);
      const reference = hex(value);
      const inFlash = value < state.rom.size && CODE_KINDS.has(item.kind);
      return {text: reference, reference, jump: inFlash ? value : null, status: "bound"};
    }

    function nodeTitle(index) {
      return node(index).label;
    }

    function nodeSubtitle(index) {
      const item = node(index);
      const info = addressInfo(index);
      const block = item.block ? blockName(item.block) : KIND_LABELS[item.kind];
      return [info.relocated ? info.text.split(",")[0] : info.reference, item.units, block]
        .filter(Boolean).join(" | ");
    }

    // The names under which the published definition of the image shows a node.
    function published(index) {
      const tables = state.rom.published?.tables;
      return (tables && tables[node(index).addr]) || [];
    }

    function editable(index) {
      return published(index).some((entry) => !entry.axisOf);
    }

    function categoryText(category) {
      return String(category || "").split(" / ").map((part) => part.trim()).filter(Boolean).join(" / ");
    }

    function editorStatus(index) {
      const editor = node(index).meta?.editor;
      if (published(index).length) return `published in ${state.rom.published.source}`;
      if (editor?.emit === false) return "emit = false";
      if (!editor) return "no editor declaration";
      return `declared, not published for ${state.rom.id}`;
    }

    function editorLine(index) {
      const names = published(index).map((entry) => (entry.axisOf ? `${entry.name} (axis)` : entry.name));
      if (!names.length) return "";
      return `Editor: ${names.slice(0, 2).join("; ")}${names.length > 2 ? "; ..." : ""}`;
    }

    function nodeTip(index, detail) {
      const provenance = state.model.patchOrigins[index];
      return [nodeTitle(index), [provenance?.label, detail, editorLine(index)].filter(Boolean).join(" | ")];
    }

    const BOX_TEXT_LEFT = 14;
    const BOX_TEXT_RIGHT = 10;
    let labelWidths;
    let lineHeight;

    function nodeHeight(index, width, base, reserve = BOX_TEXT_RIGHT) {
      const usable = width - BOX_TEXT_LEFT - reserve;
      const lines = wrapSvgLabel(nodeTitle(index), usable, labelWidths["arch-box-title"]);
      return base + (lines.length - 1) * lineHeight;
    }

    function chainContext() {
      if (!state.model || state.route.type !== "chain") return null;
      const index = state.model.chainById.get(state.route.id);
      const chain = state.model.raw.chains[index];
      return chain ? {chain, index} : null;
    }

    function updateInspectorTabs(revealStep = false) {
      const context = chainContext();
      elements.inspectorTabs.hidden = !context;
      if (!context) state.inspectorTab = "details";
      const showSteps = context && state.inspectorTab === "steps";
      elements.details.hidden = Boolean(showSteps);
      elements.stepsPanel.hidden = !showSteps;
      if (context) {
        elements.details.setAttribute("role", "tabpanel");
        elements.details.setAttribute("aria-labelledby", elements.detailsTab.id);
        elements.stepsTab.textContent = `Steps (${context.chain.steps.length})`;
      } else {
        elements.details.removeAttribute("role");
        elements.details.removeAttribute("aria-labelledby");
      }
      for (const button of elements.inspectorTabs.children) {
        const active = button.dataset.inspectorTab === state.inspectorTab;
        button.setAttribute("aria-selected", String(active));
        button.tabIndex = active ? 0 : -1;
      }
      if (!showSteps) return;

      if (state.stepList?.chain !== context.chain || state.stepList?.rom !== state.rom.id) {
        const unresolved = context.chain.steps.filter((step) => step.research).length;
        elements.stepsSummary.textContent = unresolved ? `${unresolved} with unresolved semantics` : "";
        elements.stepsSummary.hidden = !unresolved;
        const buttons = context.chain.steps.map((step, position) => {
          const key = `step:${context.index}:${position}`;
          return html("button", {
            type: "button", className: "chain-inspector-step",
            onclick: () => showChainItem(key),
          }, html("span", {className: "chain-step-index mono", text: String(position + 1)}),
          html("span", {className: "chain-inspector-step-main"},
            html("strong", {text: nodeTitle(step.from)}),
            html("span", {className: "chain-step-target", text: "-> " + nodeTitle(step.to)}),
            html("small", {text: `${step.effect} · ${chainSupport(step)}${step.research ? " · Unresolved" : ""}`}),
          ),
          html("span", {className: `arch-sign-pill sign-${step.sign}`, title: step.sign, "aria-label": step.sign, text: SIGN_GLYPHS[step.sign]}));
        });
        state.stepList = {chain: context.chain, rom: state.rom.id, buttons};
        elements.stepsList.replaceChildren(...buttons.map((button) => html("li", {}, button)));
        elements.stepsPanel.scrollTop = 0;
        revealStep = true;
      }
      const selected = state.selection?.startsWith(`step:${context.index}:`)
        ? Number(state.selection.split(":")[2]) : -1;
      state.stepList.buttons.forEach((button, index) => {
        button.classList.toggle("is-path-step", Boolean(state.chainPath?.steps.has(index)));
        button.setAttribute("aria-pressed", String(index === selected));
      });
      if (revealStep) state.stepList.buttons[selected]?.scrollIntoView({block: "nearest"});
    }

    function selectInspectorTab(tab) {
      if (!chainContext()) return;
      state.inspectorTab = tab;
      updateInspectorTabs(true);
    }

    elements.inspectorTabs.addEventListener("click", (event) => {
      const tab = event.target.closest("[data-inspector-tab]");
      if (tab) selectInspectorTab(tab.dataset.inspectorTab);
    });
    elements.inspectorTabs.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === "Home" ? elements.detailsTab
        : event.key === "End" ? elements.stepsTab
        : document.activeElement === elements.detailsTab ? elements.stepsTab : elements.detailsTab;
      selectInspectorTab(next.dataset.inspectorTab);
      next.focus({preventScroll: true});
    });

    function blockBoxKey(itemKey) {
      if (itemKey.startsWith("cl:")) {
        return `cluster:${state.route.id}/${itemKey.slice(3)}`;
      }
      if (itemKey.startsWith("in:") || itemKey.startsWith("out:")) {
        const target = itemKey.replace(/^(in|out):/, "");
        if (target.startsWith("endpoint:")) return target;
        if (target.startsWith("cluster:")) return `cluster:${state.route.id}/${target.slice(8)}`;
        if (target === "ext:unassigned") return "ext:unassigned";
        return `block:${target.slice(4)}`;
      }
      return `node:${itemKey}`;
    }

    function blockCluster(block, clusterId) {
      return clusterId && (block?.clusters || []).find((entry) => entry.id === clusterId) || null;
    }

    function isCarrierVisible(index) {
      const role = node(index)?.meta?.carrierRole;
      if (!state.showFlags && (role === "flag_byte" || role === "struct_base")) return false;
      if (!state.showBus && role === "bus") return false;
      return true;
    }

    function recordHiddenCarrier(hidden, index) {
      const role = node(index)?.meta?.carrierRole;
      if (role === "flag_byte" || role === "struct_base" || role === "bus") {
        hidden[role].add(index);
      }
    }

    function bitmasksOverlap(writerIdx, readerIdx, carrierIdx) {
      const masks = state.model.raw.bitmasks;
      if (!masks) return true;
      const wPair = masks[`${writerIdx}:${carrierIdx}`];
      const rPair = masks[`${readerIdx}:${carrierIdx}`];
      if (!wPair && !rPair) return true;
      const wMask = wPair ? wPair[1] : 0xff;
      const rMask = rPair ? rPair[0] : 0xff;
      return (wMask & rMask) !== 0;
    }

    function blockVisibleGraph(block, clusterId = null) {
      const useOverview = !clusterId && state.showClusters && (block.clusters || []).length >= 2;
      const rel = useOverview ? clusterOverviewRelations(block) : blockRelations(block, clusterId);
      const visibleUpstream = state.showExternals ? rel.upstreamKeys : [];
      const visibleDownstream = state.showExternals ? rel.downstreamKeys : [];
      const visibleLinks = state.showExternals ? rel.links : rel.links.filter((link) => link.kind === "internal");
      return {...rel, visibleUpstream, visibleDownstream, visibleLinks};
    }

    function blockSelectionAnchors(graph, selection) {
      const anchors = new Set();
      const edgeKeys = new Set();
      if (!selection) return {anchors, edgeKeys};
      if (selection.startsWith("cluster:")) {
        const [, clusterId] = selection.slice(8).split("/");
        if (graph.mode === "clusters" && clusterId && (graph.clusters || []).some((item) => item.id === clusterId)) {
          anchors.add(`cl:${clusterId}`);
        } else {
          for (const extKey of [...graph.visibleUpstream, ...graph.visibleDownstream]) {
            if (blockBoxKey(extKey) === selection) anchors.add(extKey);
          }
        }
      } else if (selection.startsWith("node:")) {
        const nodeId = selection.slice(5);
        if (graph.mode === "clusters") {
          const targetIdx = Number(nodeId);
          for (const cluster of graph.clusters || []) {
            if (cluster.members.includes(targetIdx) || (cluster.maps || []).includes(targetIdx)) {
              anchors.add(`cl:${cluster.id}`);
            }
          }
        } else if (graph.functions.some((fn) => String(fn) === nodeId)) {
          anchors.add(nodeId);
        } else {
          const targetIdx = Number(nodeId);
          for (const [fn, maps] of graph.mapsOf.entries()) {
            if (maps.includes(targetIdx)) anchors.add(String(fn));
          }
        }
      } else if (selection.startsWith("edge:")) {
        const link = graph.visibleLinks.find((item) => item.key === selection);
        if (link) {
          anchors.add(link.from);
          anchors.add(link.to);
          edgeKeys.add(link.key);
        }
      } else {
        for (const extKey of [...graph.visibleUpstream, ...graph.visibleDownstream]) {
          if (blockBoxKey(extKey) === selection) anchors.add(extKey);
        }
      }
      return {anchors, edgeKeys};
    }

    function traceGraphFor(index, direction) {
      if (
        state.traceGraph
        && state.traceGraph.model === state.model
        && state.traceGraph.index === index
        && state.traceGraph.direction === direction
      ) {
        return state.traceGraph;
      }
      const result = trace(index, direction);
      const nodes = new Set([index]);
      const edges = new Set();
      for (const hit of result.paths) {
        hit.path.forEach((item, position) => {
          nodes.add(item);
          if (position) edges.add(`${hit.path[position - 1]}>${item}`);
        });
      }
      const endpointKeys = result.paths.map((hit) => `endpoint:${hit.endpoint.id}`);
      const links = [...edges].map((edge) => {
        const [from, to] = edge.split(">");
        return {from, to, key: `relation:node:${from}>node:${to}`};
      });
      for (const hit of result.paths) {
        if (direction === "down") {
          const from = String(hit.node);
          const to = `endpoint:${hit.endpoint.id}`;
          links.push({from, to, key: `relation:node:${from}>${to}`});
        } else {
          const from = `endpoint:${hit.endpoint.id}`;
          const to = String(hit.node);
          links.push({from, to, key: `relation:${from}>node:${to}`});
        }
      }
      state.traceGraph = {model: state.model, index, direction, result, nodes, endpointKeys, links};
      return state.traceGraph;
    }

    function traceSelectionAnchors(graph, selection) {
      const anchors = new Set();
      const edgeKeys = new Set();
      if (!selection) return {anchors, edgeKeys};
      if (selection.startsWith("node:")) {
        const idx = Number(selection.slice(5));
        if (graph.nodes.has(idx)) anchors.add(String(idx));
      } else if (selection.startsWith("endpoint:")) {
        if (graph.endpointKeys.includes(selection)) anchors.add(selection);
      } else if (selection.startsWith("relation:")) {
        const link = graph.links.find((item) => item.key === selection);
        if (link) {
          anchors.add(link.from);
          anchors.add(link.to);
          edgeKeys.add(link.key);
        }
      }
      return {anchors, edgeKeys};
    }

    function updateChainNavigation() {
      const route = state.route;
      const chainCtx = chainContext();
      const block = route.type === "block" ? state.model?.blockById.get(route.id) : null;
      const isGraphBlock = Boolean(block && !block.inventory);
      const isTrace = Boolean(state.model && route.type === "trace");
      const active = Boolean(chainCtx || isGraphBlock || isTrace);
      elements.chainNavigation.hidden = !active;
      elements.chainOutput.hidden = !chainCtx;
      state.chainPath = null;
      state.graphPath = null;
      if (!active) return;

      if (chainCtx) {
        const anchor = chainAnchor(chainCtx.chain, chainCtx.index, state.selection);
        const path = chainPath(chainCtx.chain, anchor, state.chainTraceMode);
        state.chainPath = path;
        for (const button of elements.chainModes.children) {
          const mode = button.dataset.chainDirection;
          button.setAttribute("aria-pressed", String(mode === (anchor ? state.chainTraceMode : "all")));
          button.disabled = !anchor && mode !== "all";
        }
        elements.fitChainPath.disabled = !path || !path.steps.size;
        const count = path?.steps.size;
        elements.chainPathStatus.textContent = !anchor ? "Select a node or link"
          : path ? `${count} of ${chainCtx.chain.steps.length} steps highlighted`
          : "All steps visible";
        return;
      }

      if (isGraphBlock) {
        const graph = blockVisibleGraph(block, state.route.cluster || null);
        const {anchors, edgeKeys} = blockSelectionAnchors(graph, state.selection);
        const hasAnchor = anchors.size > 0;
        const path = hasAnchor ? directedGraphPath(graph.visibleLinks, anchors, edgeKeys, state.chainTraceMode) : null;
        if (path) {
          path.boxKeys = new Set([...path.nodes].map(blockBoxKey));
          state.graphPath = path;
        }
        for (const button of elements.chainModes.children) {
          const mode = button.dataset.chainDirection;
          button.setAttribute("aria-pressed", String(mode === (hasAnchor ? state.chainTraceMode : "all")));
          button.disabled = !hasAnchor && mode !== "all";
        }
        elements.fitChainPath.disabled = !path || !path.nodes.size;
        elements.chainPathStatus.textContent = !hasAnchor ? "Select a function, neighbor, or link"
          : path ? `${path.nodes.size} nodes · ${path.edges.size} links highlighted`
          : "All block relations visible";
        return;
      }

      const graph = traceGraphFor(route.node, route.direction);
      const {anchors, edgeKeys} = traceSelectionAnchors(graph, state.selection);
      const hasAnchor = anchors.size > 0;
      const path = hasAnchor ? directedGraphPath(graph.links, anchors, edgeKeys, state.chainTraceMode) : null;
      if (path) {
        path.boxKeys = new Set([...path.nodes].map((key) => (key.startsWith("endpoint:") ? key : `node:${key}`)));
        state.graphPath = path;
      }
      for (const button of elements.chainModes.children) {
        const mode = button.dataset.chainDirection;
        button.setAttribute("aria-pressed", String(mode === (hasAnchor ? state.chainTraceMode : "all")));
        button.disabled = !hasAnchor && mode !== "all";
      }
      elements.fitChainPath.disabled = !path || !path.nodes.size;
      elements.chainPathStatus.textContent = !hasAnchor ? "Select a node, endpoint, or link"
        : path ? `${path.nodes.size} nodes · ${path.edges.size} links highlighted`
        : "All trace paths visible";
    }

    function showChainItem(key, focusInspector = false) {
      select(key);
      if (focusInspector) {
        const title = elements.details.querySelector(".details-heading h2");
        if (title) {
          title.tabIndex = -1;
          title.focus({preventScroll: true});
        }
      }
      const box = selectionBox();
      if (!state.viewport || state.fitPending || !box) return;
      const {clientWidth: width, clientHeight: height} = elements.canvas;
      const {x, y, k} = state.transform;
      const top = state.diagramTop;
      const margin = 18;
      if (x + box.x * k >= margin && x + (box.x + box.w) * k <= width - margin
          && y + box.y * k >= top + margin && y + (box.y + box.h) * k <= height - 52) return;
      const scale = clamp(Math.min(k, (width - 2 * margin) / box.w, (height - top - 70) / box.h), .12, 3.2);
      centerOn(box, scale);
    }

    elements.chainModes.addEventListener("click", (event) => {
      const mode = event.target.closest("button[data-chain-direction]")?.dataset.chainDirection;
      if (!CHAIN_TRACE_MODES.has(mode)) return;
      state.chainTraceMode = mode;
      if (state.route.type === "block" && state.focus) state.fitPending = true;
      updateChainNavigation();
      updateInspectorTabs();
      scheduleRender();
      bridge.updateHash();
    });
    elements.chainOutput.addEventListener("click", () => {
      const context = chainContext();
      if (context) showChainItem("node:" + context.chain.output);
    });
    elements.fitChainPath.addEventListener("click", () => {
      if (!state.viewport) return;
      let bounds;
      if (state.chainPath) {
        for (const index of state.chainPath.nodes) {
          bounds = enclosingBox(bounds, state.boxes.get("node:" + index)?.box);
        }
      } else if (state.graphPath?.boxKeys) {
        for (const key of state.graphPath.boxKeys) {
          bounds = enclosingBox(bounds, state.boxes.get(key)?.box);
        }
      }
      if (bounds) zoomTo(bounds);
    });

    // Selection and routing.

    function selectionKey() {
      return state.selection;
    }

    function select(key, updateLocation = true) {
      state.selection = key;
      if (state.unresolvedStep) {
        state.unresolvedStep = null;
        renderChrome();
      } else if (state.route.type === "chain" || state.route.type === "trace") {
        updateChainNavigation();
      } else if (state.route.type === "block") {
        if (state.focus) state.fitPending = true;
        updateChainNavigation();
        renderFilters();
      } else if (state.route.type === "system") {
        // The focus filter follows the selected block.
        if (state.focus) state.fitPending = true;
        renderFilters();
      }
      renderDetails();
      scheduleRender();
      if (updateLocation) bridge.updateHash(false);
    }

    function navigate(route, selection = null, push = true) {
      if (routeKey(route) === routeKey(state.route)) {
        if (selection !== state.selection) select(selection);
        hideResults();
        return;
      }
      state.route = route;
      state.selection = selection;
      state.focus = false;
      state.notice = "";
      state.unresolvedStep = null;
      state.fitPending = true;
      hideResults();
      renderChrome();
      renderDetails();
      scheduleRender();
      bridge.updateHash(push);
    }

    function routeKey(route) {
      if (route.type === "system") return "system";
      if (route.type === "trace") return `trace:${route.direction}:${state.model.nodes[route.node].id}`;
      if (route.type === "node") return `node:${state.model.nodes[route.node].id}`;
      if (route.type === "block" && route.cluster) return `block:${route.id}/${route.cluster}`;
      return `${route.type}:${route.id}`;
    }

    function parseRoute(text) {
      if (!text || text === "system") return {type: "system"};
      const [type, ...rest] = text.split(":");
      const value = rest.join(":");
      if (type === "block") {
        const [blockId, clusterId] = value.split("/");
        if (state.model.blockById.has(blockId)) {
          const block = state.model.blockById.get(blockId);
          if (clusterId && blockCluster(block, clusterId)) return {type, id: blockId, cluster: clusterId};
          return {type, id: blockId};
        }
      }
      if (type === "chain" && state.model.chainById.has(value)) return {type, id: value};
      if (type === "node" && state.model.nodeById.has(value)) {
        return {type, node: state.model.nodeById.get(value)};
      }
      if (type === "trace") {
        const [direction, ...idParts] = rest;
        const nodeId = idParts.join(":");
        if ((direction === "down" || direction === "up") && state.model.nodeById.has(nodeId)) {
          return {type, direction, node: state.model.nodeById.get(nodeId)};
        }
      }
      return {type: "system"};
    }

    function encodeSelection(key) {
      if (!key) return null;
      const [type, ...rest] = key.split(":");
      if (type === "node") {
        const item = state.model.nodes[Number(rest[0])];
        return item ? `node:${item.id}` : null;
      }
      if (type === "step") {
        const chain = state.model.raw.chains[Number(rest[0])];
        const step = chain?.steps[Number(rest[1])];
        if (!step) return null;
        return `step-ref:${JSON.stringify([chain.id, node(step.from).id, node(step.to).id])}`;
      }
      const value = rest.join(":");
      if (type === "edge") {
        const ends = value.split(">").map((end) => /^\d+$/.test(end) ? encodeSelection(`node:${end}`) : end);
        return ends.length === 2 && ends.every(Boolean) ? `edge-id:${ends.join(">")}` : null;
      }
      if (type === "relation") return `relation:${value.split(">").map(encodeSelection).join(">")}`;
      return key;
    }

    function decodeSelection(text) {
      if (!text) return null;
      const [type, ...rest] = text.split(":");
      const value = rest.join(":");
      if (type === "node") {
        const index = state.model.nodeById.get(value);
        return index === undefined ? null : `node:${index}`;
      }
      if (type === "block" && state.model.blockById.has(value)) return text;
      if (type === "cluster") {
        const [blockId, clusterId] = value.split("/");
        if (state.model.blockById.has(blockId) && blockCluster(state.model.blockById.get(blockId), clusterId)) return text;
      }
      if (type === "endpoint" && state.model.endpointById.has(value)) return text;
      if (type === "chain" && state.model.chainById.has(value)) return text;
      if (type === "unavailable" && state.model.raw.chainAvailability?.some((chain) => chain.id === value)) return text;
      if (type === "step-ref") {
        let ids;
        try {
          ids = JSON.parse(value);
        } catch {
          return null;
        }
        if (!Array.isArray(ids) || ids.length !== 3) return null;
        const [chainId, fromId, toId] = ids;
        const chainIndex = state.model.chainById.get(chainId);
        const chain = state.model.raw.chains[chainIndex];
        const from = state.model.nodeById.get(fromId);
        const to = state.model.nodeById.get(toId);
        if (!chain || from === undefined || to === undefined) return null;
        const matches = (step) => step.from === from && step.to === to;
        const position = chain.steps.findIndex(matches);
        return position >= 0 && position === chain.steps.findLastIndex(matches) ? `step:${chainIndex}:${position}` : null;
      }
      if (type === "edge-id" || type === "relation") {
        const ends = value.split(">");
        if (ends.length !== 2) return null;
        if (type === "edge-id") {
          const decoded = ends.map((end) => end.startsWith("node:") ? decodeSelection(end)?.slice(5) : end);
          return decoded.every(Boolean) ? `edge:${decoded.join(">")}` : null;
        }
        const decoded = ends.map((end) => /^(node|block|endpoint):/.test(end) ? decodeSelection(end) : null);
        return decoded.every(Boolean) ? `relation:${decoded.join(">")}` : null;
      }
      if (type === "flow" || type === "edge" || type === "ext") return text;
      return null;
    }

    // Coverage: the meanings of a block and their state on every layout.

    function coverageEntries(blockId) {
      const coverage = bridge.atlas.coverage;
      return coverage ? coverage.blocks[blockId] || [] : [];
    }

    // The state of an entry on a layout; a symbol of other images is
    // "image-excluded" on the selected image.
    function coverageState(entry, layout) {
      const coverage = bridge.atlas.coverage;
      const letter = entry.states[coverage.layouts.indexOf(layout)] || ".";
      if (!BOUND_LETTERS.has(letter)) return coverage.states[letter];
      const images = entry.images?.[layout];
      if (layout === state.model.raw.layout && images && !images.includes(state.rom.id)) return "image-excluded";
      return coverage.states[letter];
    }

    function coverageTally(blockId, layout = state.model.raw.layout) {
      const tally = {bound: 0, unresolved: 0, absent: 0, excluded: 0, none: 0, total: 0};
      for (const entry of coverageEntries(blockId)) {
        const value = coverageState(entry, layout);
        if (value === "absent") tally.absent += 1;
        else {
          tally.total += 1;
          if (BOUND_STATES.has(value)) tally.bound += 1;
          else if (value === "image-excluded") tally.excluded += 1;
          else if (value === "no record") tally.none += 1;
          else tally.unresolved += 1;
        }
      }
      return tally;
    }

    function coverageText(tally) {
      return [`${tally.bound} of ${tally.total} meanings bound`, tally.unresolved ? `${tally.unresolved} unresolved` : "",
        tally.excluded ? `${tally.excluded} on other images` : "", tally.none ? `${tally.none} without a record` : "",
        tally.absent ? `${tally.absent} absent` : ""].filter(Boolean).join("; ");
    }

    // The ROM that shows a symbol of `layout`: the selected ROM when it fits,
    // then the ROM last shown on that layout, then the first ROM of the layout
    // among `images`.
    function romFor(layout, images = []) {
      const fits = (rom) => rom.architecture?.layout === layout && (!images.length || images.includes(rom.id));
      if (fits(state.rom)) return state.rom;
      const last = state.lastRom.get(layout);
      if (last && fits(last)) return last;
      return bridge.atlas.roms.find(fits) || null;
    }

    function openOn(rom, meaning, label, block) {
      state.pending = {meaning, label, block};
      bridge.selectRom(rom.id);
    }

    function openButtons(meaning, label, block, symbols) {
      const buttons = [];
      const seen = new Set();
      for (const symbol of symbols) {
        const rom = romFor(symbol.layout, symbol.images || []);
        if (!rom || rom === state.rom || seen.has(rom.id)) continue;
        seen.add(rom.id);
        buttons.push(action(`Open on ${rom.id}`, () => openOn(rom, meaning, label, block)));
      }
      return actions(...buttons);
    }

    // The route of the previous model on the next one: the same block or
    // chain, the node of the same meaning, or the block of a meaning that the
    // new layout does not bind, with a notice.
    function carryRoute(previous, next) {
      const route = state.route;
      const pending = state.pending;
      state.pending = null;
      const system = {route: {type: "system"}, selection: null, notice: ""};
      let meaning = pending?.meaning;
      let label = pending?.label || "";
      let block = pending?.block || null;
      if (!pending) {
        if (!previous) return system;
        if (route.type === "block") {
          if (!next.blockById.has(route.id)) return system;
          const nextBlock = next.blockById.get(route.id);
          const carried = route.cluster && blockCluster(nextBlock, route.cluster)
            ? route : {type: "block", id: route.id};
          return {route: carried, selection: null, notice: ""};
        }
        if (route.type === "chain") {
          if (next.chainById.has(route.id)) return {route, selection: null, notice: ""};
          return {...system, selection: `unavailable:${route.id}`};
        }
        if (route.type !== "node" && route.type !== "trace") return system;
        const item = previous.nodes[route.node];
        if (item?.meta?.patchNode) {
          const samePatchNode = next.nodeById.get(item.id);
          if (samePatchNode !== undefined) {
            const carried = route.type === "trace" ? {...route, node: samePatchNode} : {type: "node", node: samePatchNode};
            return {route: carried, selection: `node:${samePatchNode}`, notice: ""};
          }
          const blockId = item.block;
          if (blockId && next.blockById.has(blockId)) {
            return {
              route: {type: "block", id: blockId},
              selection: null,
              notice: ` ${item.label} is not active in the current ROM/profile.`,
            };
          }
          return {
            ...system,
            notice: ` ${item.label} is not available on ${state.rom.id} (${state.profile} profile).`,
          };
        }
        meaning = item?.meta?.binding?.meaning;
        label = item?.label || "";
        block = item?.block || null;
      }
      const index = meaning ? next.byMeaning.get(meaning) : undefined;
      if (index !== undefined) {
        const carried = route.type === "trace" && !pending ? {...route, node: index} : {type: "node", node: index};
        return {route: carried, selection: `node:${index}`, notice: ""};
      }
      const notice = ` ${(label || meaning).replace(/\.$/, "")} is not bound on ${state.rom.id}.`;
      if (block && next.blockById.has(block)) {
        return {route: {type: "block", id: block}, selection: null, notice: `${notice} Its block is shown.`};
      }
      return {...system, notice};
    }

    function coverageSection(blockId) {
      const coverage = bridge.atlas.coverage;
      const entries = coverageEntries(blockId);
      if (!coverage || !entries.length) return null;
      const layout = state.model.raw.layout;
      const header = html("tr", {}, ...["Layout", "Bound", "Unresolved", "No record", "Absent"].map((text) => html("th", {text})));
      const rows = coverage.layouts.map((other) => {
        const tally = coverageTally(blockId, other);
        return html("tr", {className: other === layout ? "is-current" : ""},
          html("td", {text: other}), html("td", {}, html("div", {className: "coverage-cell"},
            html("span", {text: `${tally.bound}/${tally.total}`}),
            html("progress", {value: tally.bound, max: Math.max(1, tally.total), "aria-label": `Bound coverage on ${other}`})
          )),
          html("td", {text: String(tally.unresolved)}), html("td", {text: String(tally.none + tally.excluded)}),
          html("td", {text: String(tally.absent)}));
      });
      const missing = entries.filter((entry) => !BOUND_STATES.has(coverageState(entry, layout)));
      const list = html("ul", {className: "arch-coverage-list"}, ...missing.slice(0, COVERAGE_LIMIT).map((entry) => {
        const value = coverageState(entry, layout);
        const symbols = coverage.layouts.filter((other) => other !== layout && BOUND_LETTERS.has(entry.states[coverage.layouts.indexOf(other)]))
          .map((other) => ({layout: other, images: entry.images?.[other] || []}));
        if (value === "image-excluded") symbols.unshift({layout, images: entry.images[layout]});
        const note = entry.notes?.[layout];
        return html("li", {}, html("strong", {text: entry.title}), ` ${value}${note ? `: ${note}` : ""}`,
          html("span", {className: "arch-coverage-meaning", text: entry.meaning}),
          openButtons(entry.meaning, entry.title, blockId, symbols));
      }));
      return collapsible(`Coverage by layout`,
        html("table", {className: "arch-coverage-table"}, html("thead", {}, header), html("tbody", {}, ...rows)),
        missing.length ? html("p", {className: "detail-copy secondary", text: `Not bound on ${state.rom.id} (${missing.length})${missing.length > COVERAGE_LIMIT ? `; the first ${COVERAGE_LIMIT} are listed` : ""}:`}) : null,
        missing.length ? list : null);
    }

    // Chrome: banner, breadcrumbs, chain list, options.

    function renderChrome() {
      const binding = state.binding;
      const raw = state.model.raw;
      elements.banner.replaceChildren();
      elements.banner.dataset.mode = binding.mode;
      const lead = html("strong", {text: `${MODE_LABELS[binding.mode]}: `});
      const stepNotice = state.unresolvedStep?.startsWith("step-ref:")
        ? "The linked step is unavailable or ambiguous on this ROM."
        : state.unresolvedStep ? "This older link identifies a step by position. Select the step in the chain." : "";
      const message = stepNotice || state.notice;
      const notice = message ? html("span", {className: "arch-notice", text: message, role: "status"}) : null;
      const shared = (raw.images || []).filter((image) => image !== state.rom.id);
      const text = `${raw.layout}: ${raw.nodes.length.toLocaleString()} bound symbols for ${state.rom.id}. `
        + (shared.length ? `The same symbols apply to ${shared.join(", ")}. ` : "")
        + "Calculation chains require every binding for this image.";
      elements.banner.append(lead, text, notice || "");
      elements.banner.dataset.compact = String(!notice && binding.mode === "layout");

      const route = state.route;
      const crumbs = [["System map", () => navigate({type: "system"})]];
      if (route.type === "block") {
        const block = state.model.blockById.get(route.id);
        crumbs.push([state.model.stageById.get(block.stage)?.name || block.stage]);
        const activeCluster = blockCluster(block, route.cluster);
        if (activeCluster) {
          crumbs.push([block.name, () => navigate({type: "block", id: block.id}, `block:${block.id}`)]);
          crumbs.push([activeCluster.label]);
        } else {
          crumbs.push([block.name]);
        }
      } else if (route.type === "chain") {
        crumbs.push(["Calculation chains", (event) => {
          setCatalogOpen(elements.catalog.hidden, false, true, event.currentTarget);
          bridge.updateHash();
        }, true]);
        crumbs.push([raw.chains[state.model.chainById.get(route.id)].name]);
      } else if (route.type === "node" || route.type === "trace") {
        const item = node(route.node);
        if (item.block) crumbs.push([blockName(item.block), () => navigate({type: "block", id: item.block})]);
        crumbs.push([item.label, () => navigate({type: "node", node: route.node})]);
        if (route.type === "trace") {
          crumbs.push([route.direction === "down" ? "Trace to actuators" : "Trace from sensors"]);
        }
      }
      const list = html("ol", {className: "arch-crumb-list"});
      crumbs.forEach(([label, open, catalog], position) => {
        const current = position === crumbs.length - 1;
        const link = open && !current;
        const item = html(link ? "button" : "span", {
          className: `arch-crumb${current ? " is-current" : link ? "" : " is-plain"}`,
          type: link ? "button" : null,
          "aria-current": current ? "page" : null,
          "data-full-label": label,
          "data-chain-catalog-crumb": catalog ? "" : null,
          "aria-controls": catalog ? "arch-catalog" : null,
          onclick: link ? open : null,
        }, html("span", {className: "od-truncate", text: label}));
        list.append(html("li", {className: "arch-crumb-item"},
          position ? html("span", {className: "arch-crumb-separator", "aria-hidden": "true", text: "/"}) : null,
          item));
      });
      elements.crumbs.replaceChildren(list);

      const activeChain = route.type === "chain" ? raw.chains[state.model.chainById.get(route.id)] : null;
      elements.chains.hidden = false;
      elements.activeChain.textContent = activeChain ? `${activeChain.domain} / ${activeChain.name}` : "Calculation chains";
      elements.activeChain.title = elements.activeChain.textContent;
      const chainLabel = html("span", {className: "od-truncate", text: activeChain ? activeChain.name : `All chains (${raw.chains.length})`});
      elements.catalogToggle.replaceChildren(atlasIcon("graph"), chainLabel, atlasIcon("chevron"));
      elements.catalogToggle.dataset.fullLabel = activeChain ? activeChain.name : chainLabel.textContent;
      elements.catalogToggle.title = activeChain ? "" : "Open calculation chains";
      setCatalogOpen(false);
      const system = route.type === "system";
      const activeBlock = route.type === "block" ? state.model.blockById.get(route.id) : null;
      const isInventoryBlock = route.type === "block" && Boolean(activeBlock?.inventory);
      const isGraphBlock = route.type === "block" && !isInventoryBlock;
      const hasClusters = isGraphBlock && (activeBlock?.clusters || []).length >= 2;
      const layeredRoute = isGraphBlock
        || route.type === "node"
        || route.type === "chain"
        || route.type === "trace";
      elements.supportOption.hidden = !system;
      elements.externalsOption.hidden = !isGraphBlock;
      elements.externals.checked = state.showExternals;
      elements.clustersOption.hidden = !hasClusters;
      elements.clusters.checked = state.showClusters;
      elements.flagsOption.hidden = !isGraphBlock;
      elements.flags.checked = state.showFlags;
      elements.busOption.hidden = !isGraphBlock;
      elements.bus.checked = state.showBus;
      elements.flowOption.hidden = !system;
      elements.coverageOption.hidden = !system || !bridge.atlas.coverage;
      elements.layoutOption.hidden = !layeredRoute;
      for (const button of elements.layoutOption.querySelectorAll("[data-layout-dir]")) {
        button.setAttribute("aria-pressed", String(button.dataset.layoutDir === state.layoutDirection));
      }
      elements.levelsOption.hidden = false;
      renderPatchControls();
      renderFilters();
      updateChainNavigation();
    }

    function activeProfileRecord() {
      const profiles = state.rom?.patchLayer?.profiles || [{id: "stock", label: "Stock", hasPatches: false, patches: []}];
      return profiles.find((item) => item.id === state.profile) || profiles[0];
    }

    function defaultPatchProfileRecord() {
      const layer = state.rom?.patchLayer;
      const profiles = layer?.profiles || [];
      return profiles.find((item) => item.id === layer?.defaultProfile && item.hasPatches)
        || profiles.find((item) => item.hasPatches)
        || null;
    }

    function renderPatchControls() {
      const layer = state.rom?.patchLayer || {
        defaultProfile: "stock",
        profiles: [{id: "stock", label: "Stock", hasPatches: false, patches: []}],
        patches: [],
        nodes: [],
      };
      const profiles = layer.profiles || [];
      elements.profilePicker.replaceChildren();
      for (const profile of profiles) {
        elements.profilePicker.append(html("option", {value: profile.id, text: profile.label}));
      }
      elements.profilePicker.value = state.profile;
      elements.profilePicker.disabled = profiles.length <= 1;

      const currentProfile = activeProfileRecord();
      const fallbackPatchProfile = defaultPatchProfileRecord();
      const romHasAnyPatches = Boolean(fallbackPatchProfile);
      const profilePatches = (layer.patches || []).filter((item) => item.profiles.includes(currentProfile.id));
      const hasProfilePatches = Boolean(currentProfile.hasPatches && profilePatches.length);
      const activeCount = state.model?.raw?.activePatchCount || 0;

      elements.patchesToggle.disabled = !romHasAnyPatches;
      elements.patchesToggle.checked = hasProfilePatches && state.showPatches;
      elements.patchesMenu.dataset.available = romHasAnyPatches ? "true" : "false";
      elements.patchesMenu.dataset.active = hasProfilePatches && state.showPatches && activeCount > 0 ? "true" : "false";
      elements.patchesBadge.hidden = !romHasAnyPatches;
      elements.patchesBadge.textContent = activeCount > 0 ? String(activeCount) : "off";

      if (!romHasAnyPatches) {
        elements.patchesStatus.textContent = `No patch profile is declared for ${state.rom.id}.`;
      } else if (!currentProfile.hasPatches) {
        elements.patchesStatus.textContent = `Stock profile selected. Toggle on to switch to ${fallbackPatchProfile.label}.`;
      } else if (!state.showPatches) {
        elements.patchesStatus.textContent = `Patches layer hidden (${currentProfile.label} profile).`;
      } else {
        elements.patchesStatus.textContent = `${activeCount} patch objects active in ${currentProfile.label} profile.`;
      }

      elements.patchFilters.replaceChildren();
      if (hasProfilePatches) {
        const countsByPatch = new Map();
        for (const pnode of layer.nodes || []) {
          if (pnode.profiles.includes(currentProfile.id)) {
            countsByPatch.set(pnode.patch, (countsByPatch.get(pnode.patch) || 0) + 1);
          }
        }
        for (const patch of profilePatches) {
          const checked = !state.enabledPatches.size || state.enabledPatches.has(patch.id);
          const checkbox = html("input", {type: "checkbox", value: patch.id});
          checkbox.checked = checked;
          checkbox.disabled = !state.showPatches;
          checkbox.addEventListener("change", () => {
            if (!state.enabledPatches.size) {
              for (const entry of profilePatches) state.enabledPatches.add(entry.id);
            }
            if (checkbox.checked) state.enabledPatches.add(patch.id);
            else state.enabledPatches.delete(patch.id);
            if (state.enabledPatches.size === 0) {
              state.showPatches = false;
              for (const entry of profilePatches) state.enabledPatches.add(entry.id);
            }
            rebuildModel({updateLocation: true});
          });
          elements.patchFilters.append(
            html(
              "label",
              {className: "arch-patch-filter-item"},
              html("span", {}, checkbox, patch.label),
              html("code", {text: String(countsByPatch.get(patch.id) || 0)})
            )
          );
        }
      }
    }

    function effectiveModelFor(rom) {
      const binding = rom?.architecture;
      const baseRaw = binding && atlasModels()[binding.source];
      if (!baseRaw) return null;
      const profile = activeProfileRecord();
      const show = Boolean(state.showPatches && profile.hasPatches);
      const patchKey = show ? [...state.enabledPatches].sort().join(",") : "";
      const cacheKey = `${binding.source}|${rom.id}|${profile.id}|${show ? 1 : 0}|${patchKey}`;
      if (!models.has(cacheKey)) {
        const composed = composeRawWithPatches(baseRaw, rom, profile.id, show, state.enabledPatches);
        models.set(cacheKey, prepare(composed));
      }
      return models.get(cacheKey);
    }

    function rebuildModel({updateLocation = false, notice = ""} = {}) {
      if (!state.rom) return;
      const next = effectiveModelFor(state.rom);
      if (!next) return;
      const previous = state.model;
      if (previous !== next || state.pending) {
        const carried = carryRoute(previous, next);
        state.model = next;
        state.route = carried.route;
        state.selection = carried.selection;
        state.notice = notice || carried.notice;
        state.stages = new Set([...state.stages].filter((id) => next.stageById.has(id)));
        state.focus = false;
        state.blockRelations = null;
        state.traceGraph = null;
        state.inventory = null;
      } else if (notice) {
        state.notice = notice;
      }
      state.binding = prepareBinding(state.rom.architecture, next);
      state.fitPending = true;
      renderChrome();
      renderDetails();
      scheduleRender();
      if (updateLocation) bridge.updateHash(true);
    }

    elements.profilePicker.addEventListener("change", () => {
      state.profile = elements.profilePicker.value;
      const profile = activeProfileRecord();
      state.showPatches = Boolean(profile.hasPatches);
      state.enabledPatches = new Set(profile.patches || []);
      rebuildModel({updateLocation: true});
    });

    elements.patchesToggle.addEventListener("change", () => {
      state.showPatches = elements.patchesToggle.checked;
      if (state.showPatches && !activeProfileRecord().hasPatches) {
        const patchProfile = defaultPatchProfileRecord();
        if (patchProfile) {
          state.profile = patchProfile.id;
          state.enabledPatches = new Set(patchProfile.patches || []);
        }
      }
      if (state.showPatches && !state.enabledPatches.size) {
        state.enabledPatches = new Set(activeProfileRecord().patches || []);
      }
      rebuildModel({updateLocation: true});
    });

    elements.layoutOption.addEventListener("click", (event) => {
      const button = event.target.closest("[data-layout-dir]");
      if (!button) return;
      const nextDir = button.dataset.layoutDir;
      if (!["auto", "horizontal", "vertical"].includes(nextDir) || nextDir === state.layoutDirection) return;
      state.layoutDirection = nextDir;
      state.fitPending = true;
      renderChrome();
      scheduleRender();
      bridge.updateHash(true);
    });

    function clearChainPreview() {
      if (state.hoverChain === null) return;
      state.hoverChain = null;
      if (state.route.type === "system") scheduleRender();
    }

    function setCatalogOpen(open, restoreFocus = false, focusSearch = true, trigger = elements.catalogToggle) {
      elements.catalog.hidden = !open;
      elements.catalogToggle.setAttribute("aria-expanded", String(open));
      elements.crumbs.querySelector("[data-chain-catalog-crumb]")?.setAttribute("aria-expanded", String(open));
      clearChainPreview();
      if (open) {
        state.catalogReturn = trigger;
        elements.chainFilter.value = "";
        elements.unavailableChains.open = false;
        renderCatalog();
        elements.catalog.scrollTop = 0;
        if (focusSearch) elements.chainFilter.focus();
      } else if (restoreFocus) {
        const trigger = state.catalogReturn?.isConnected ? state.catalogReturn : elements.catalogToggle;
        trigger.focus();
      }
    }

    function renderCatalog() {
      const {raw, chainById} = state.model;
      const terms = elements.chainFilter.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
      const matches = (chain) => {
        const text = `${chain.name} ${chain.id} ${chain.domain}`.toLowerCase();
        return terms.every((term) => text.includes(term));
      };
      clearChainPreview();
      const groups = new Map();
      raw.chains.filter(matches).forEach((chain) => pushTo(groups, chain.domain, chain));
      elements.chainGroups.replaceChildren(...[...groups].map(([domain, chains]) => {
        return html("section", {className: "arch-catalog-group"},
          html("h3", {text: domain}),
          chains.map((chain) => {
            const active = state.route.type === "chain" && state.route.id === chain.id;
            const unresolved = chain.steps.filter((step) => step.research).length;
            return html("button", {
              type: "button",
              className: "arch-catalog-chain",
              "aria-current": active ? "true" : null,
              title: unresolved ? `${unresolved} of ${chain.steps.length} steps have unresolved semantics.` : null,
              onclick: () => {
                setCatalogOpen(false, true);
                navigate({type: "chain", id: chain.id}, `chain:${chain.id}`);
              },
              onmouseenter: () => {
                if (state.route.type !== "system") return;
                state.hoverChain = chainById.get(chain.id);
                scheduleRender();
              },
              onmouseleave: clearChainPreview,
            }, html("span", {className: "chain-name", text: chain.name}), unresolved ? html("span", {className: "arch-chain-count", text: String(unresolved)}) : null);
          }));
      }));
      const unavailable = (raw.chainAvailability || []).filter((chain) => !chainById.has(chain.id) && matches(chain));
      const [summary, list] = elements.unavailableChains.children;
      elements.unavailableChains.hidden = !unavailable.length;
      summary.textContent = `Unavailable chains (${unavailable.length})`;
      list.replaceChildren(...unavailable.map((chain) => html("button", {
        type: "button",
        className: "arch-catalog-chain",
        onclick: () => {
          setCatalogOpen(false, true);
          state.selection = `unavailable:${chain.id}`;
          renderDetails();
          bridge.updateHash(true);
        },
      }, html("span", {className: "chain-name", text: chain.name}), html("span", {className: "arch-chain-count", title: `${chain.bound} bound; ${chain.total - chain.bound} missing`,
        text: `${chain.bound} bound · ${chain.total - chain.bound} missing`}))));

      elements.noChains.hidden = Boolean(groups.size || unavailable.length);
      elements.noChains.textContent = terms.length ? "No chains match the filter." : "No chains are defined for this layout.";
    }

    elements.catalogToggle.addEventListener("click", () => {
      setCatalogOpen(elements.catalog.hidden);
      bridge.updateHash();
    });
    elements.chainFilter.addEventListener("input", renderCatalog);
    elements.chains.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || elements.catalog.hidden) return;
      event.preventDefault();
      setCatalogOpen(false, true);
      bridge.updateHash();
    });
    document.addEventListener("pointerdown", (event) => {
      if (!elements.catalog.hidden && !elements.chains.contains(event.target)
          && !event.target.closest("[data-chain-catalog-crumb]")) {
        setCatalogOpen(false);
        bridge.updateHash();
      }
    });

    // Stage chips and the focus on the selected block; the hash keeps both.
    function renderFilters() {
      const toolbar = elements.filters;
      const menu = $("arch-stage-menu");
      const options = $("arch-stage-options");
      const focusSlot = $("arch-focus");
      const focused = document.activeElement;
      const active = focused?.dataset.stageFilter;
      const activeGroup = focused?.parentElement;
      toolbar.replaceChildren();
      options.replaceChildren();
      focusSlot.replaceChildren();
      const isSystem = state.route.type === "system";
      const blockObj = state.route.type === "block" ? state.model?.blockById.get(state.route.id) : null;
      const isGraphBlock = Boolean(blockObj && !blockObj.inventory);
      toolbar.hidden = menu.hidden = !isSystem;
      if (!isSystem && !isGraphBlock) {
        menu.open = false;
        return;
      }
      const chip = (label, pressed, onclick, title, id, disabled = false) => html("button", {
        type: "button",
        className: `arch-filter-chip${pressed ? " is-active" : ""}`,
        "data-stage-filter": id,
        "aria-pressed": String(pressed),
        disabled,
        title,
        text: label,
        onclick,
      });
      const changed = () => {
        state.fitPending = true;
        renderFilters();
        updateChainNavigation();
        scheduleRender();
        bridge.updateHash(false);
      };
      if (isSystem) {
        const clearStages = () => {
          state.stages.clear();
          changed();
        };
        const all = !state.stages.size;
        toolbar.append(chip("All", all, clearStages, "Show the blocks of every stage", "all"));
        const allOption = chip("All stages", all, clearStages, "Show the blocks of every stage", "all");
        allOption.classList.add("stage-primary");
        options.append(allOption);
        const shortNames = {acquisition:"Inputs", estimation:"State", control:"Control", arbitration:"Protection", actuation:"Outputs"};
        let supportSelected = 0;
        for (const stage of state.model.raw.stages) {
          const pressed = state.stages.has(stage.id);
          const primary = stage.lane === "flow";
          const toggle = () => {
            if (pressed) state.stages.delete(stage.id);
            else state.stages.add(stage.id);
            changed();
          };
          const option = chip(stage.name, pressed, toggle, stage.summary, stage.id);
          if (primary) {
            option.classList.add("stage-primary");
            toolbar.append(chip(shortNames[stage.id] || stage.name, pressed, toggle, stage.name, stage.id));
          } else if (pressed) {
            supportSelected += 1;
          }
          options.append(option);
        }
        const count = $("arch-stage-count");
        count.textContent = String(state.stages.size);
        count.dataset.support = supportSelected ? String(supportSelected) : "";
        count.hidden = all;
      } else {
        menu.open = false;
      }
      const selection = state.selection || "";
      let focusable = false;
      let focusHint = "Select a block to focus on it";
      if (isSystem) {
        focusable = selection.startsWith("block:") || selection.startsWith("endpoint:");
        focusHint = focusable ? "Keep the selected block and its neighbors" : "Select a block to focus on it";
      } else if (isGraphBlock) {
        const graph = blockVisibleGraph(blockObj, state.route.cluster || null);
        focusable = blockSelectionAnchors(graph, selection).anchors.size > 0;
        focusHint = focusable
          ? "Keep only the selected function or neighbor and its connected branch"
          : "Select a function, neighbor, or link to focus on it";
      }
      focusSlot.append(chip("Focus selection", state.focus, () => {
        state.focus = !state.focus;
        changed();
      }, focusHint, "focus", !focusable && !state.focus));
      if (active && activeGroup) {
        [...activeGroup.children].find((button) => button.dataset.stageFilter === active)?.focus({preventScroll:true});
      }
    }

    // Scenes.

    // The rank of every flow-lane block and endpoint in its system-map column:
    // the crossing-reduced order of the whole model, shared by every filter.
    function systemOrder() {
      const raw = state.model.raw;
      const flowStages = raw.stages.filter((stage) => stage.lane === "flow");
      const flowStageIds = new Set(flowStages.map((stage) => stage.id));
      const flowBlocks = new Set(raw.blocks.filter((block) => flowStageIds.has(block.stage)).map((block) => block.id));
      const columns = [
        raw.endpoints.filter((endpoint) => endpoint.direction === "input").map((endpoint) => `endpoint:${endpoint.id}`),
        ...flowStages.map((stage) => raw.blocks.filter((block) => block.stage === stage.id).map((block) => `block:${block.id}`)),
        raw.endpoints.filter((endpoint) => endpoint.direction !== "input").map((endpoint) => `endpoint:${endpoint.id}`),
      ];
      const links = raw.flows
        .filter((flow) => flowBlocks.has(flow.from) && flowBlocks.has(flow.to))
        .map((flow) => ({from: `block:${flow.from}`, to: `block:${flow.to}`, weight: flow.weight}));
      // An endpoint link carries no relation count; it weighs as a median flow.
      const sorted = raw.flows.map((flow) => flow.weight).sort((left, right) => left - right);
      const median = sorted.length ? sorted[Math.floor(sorted.length / 2)] : 1;
      for (const endpoint of raw.endpoints) {
        if (flowBlocks.has(endpoint.block)) links.push({from: `endpoint:${endpoint.id}`, to: `block:${endpoint.block}`, weight: median});
      }
      const rowOf = (key, position) => {
        const height = key.startsWith("endpoint:") ? SYSTEM_BOX.endpointHeight : SYSTEM_BOX.blockHeight;
        return position * (height + SYSTEM_BOX.gap) + height / 2;
      };
      const rank = new Map();
      orderColumns(columns, links, rowOf).forEach((keys) => keys.forEach((key, position) => rank.set(key, position)));
      return rank;
    }

    // The blocks that the stage filter and the focus on the selection keep, or
    // null when every block shows.
    function systemFilter(focusBlock) {
      const raw = state.model.raw;
      const partners = state.focus && focusBlock ? new Set([focusBlock]) : null;
      if (partners) {
        for (const flow of raw.flows) {
          if (flow.from === focusBlock) partners.add(flow.to);
          if (flow.to === focusBlock) partners.add(flow.from);
        }
      }
      if (!partners && !state.stages.size) return null;
      return new Set(raw.blocks
        .filter((block) => (!state.stages.size || state.stages.has(block.stage)) && (!partners || partners.has(block.id)))
        .map((block) => block.id));
    }

    function relationHit(d, key, label, width = 12) {
      return svg("path", {d, class: "arch-flow-hit", "data-key": key, "stroke-width": width,
        role: "button", tabindex: 0, "aria-label": label, "aria-pressed": String(state.selection === key)});
    }

    function drawGraphRelation(group, d, from, to, attributes) {
      const key = `relation:${from}>${to}`;
      const title = `${referenceEntity(from).label} -> ${referenceEntity(to).label}`;
      const line = svg("path", {d, "pointer-events": "none", ...attributes});
      if (state.selection === key) {
        line.classList.add("is-selected");
        line.setAttribute("marker-end", "url(#arch-arrow-hot)");
      }
      group.append(relationHit(d, key, title), line);
      state.flowHoverIndex.push({line, key, ends: [from, to]});
      state.tips.set(key, () => [title, from.startsWith("endpoint:") || to.startsWith("endpoint:") ? "Peripheral binding" : "Unsigned graph relation"]);
    }

    function systemScene() {
      const raw = state.model.raw;
      const flowStages = raw.stages.filter((stage) => stage.lane === "flow");
      const supportStages = raw.stages.filter((stage) => stage.lane !== "flow" && stage.lane !== "patches");
      const patchStages = raw.stages.filter((stage) => stage.lane === "patches");
      const {blockWidth, blockHeight, endpointWidth, endpointHeight, gap} = SYSTEM_BOX;
      const columnGap = 46;
      const headerHeight = 34;
      const boxes = new Map();
      const columns = [];
      let x = 0;
      state.model.systemOrder ||= systemOrder();
      const rank = state.model.systemOrder;
      const byRank = (left, right) => (rank.get(left.key) ?? 0) - (rank.get(right.key) ?? 0);
      const selected = state.selection || "";
      const selectedBlock = selected.startsWith("block:") ? selected.slice(6) : null;
      const selectedEndpoint = selected.startsWith("endpoint:") ? state.model.endpointById.get(selected.slice(9)) : null;
      const focusBlock = selectedBlock || selectedEndpoint?.block || null;
      const kept = systemFilter(focusBlock);
      const shown = (blockId) => !kept || kept.has(blockId);
      const inputs = raw.endpoints.filter((endpoint) => endpoint.direction === "input" && shown(endpoint.block));
      const outputs = raw.endpoints.filter((endpoint) => endpoint.direction !== "input" && shown(endpoint.block));
      const endpointItems = (endpoints) => endpoints.map((endpoint) => ({key: `endpoint:${endpoint.id}`, h: endpointHeight})).sort(byRank);
      columns.push({label: "Input endpoints", width: endpointWidth, items: endpointItems(inputs)});
      for (const stage of flowStages) {
        const blocks = raw.blocks.filter((block) => block.stage === stage.id && shown(block.id));
        columns.push({label: stage.name, stage, width: blockWidth, items: blocks.map((block) => ({key: `block:${block.id}`, h: blockHeight})).sort(byRank)});
      }
      columns.push({label: "Output endpoints", width: endpointWidth, items: endpointItems(outputs)});
      // A filter leaves out the columns it empties.
      if (kept) columns.splice(0, columns.length, ...columns.filter((column) => column.items.length));
      let tallest = 0;
      for (const column of columns) {
        column.x = x;
        let y = headerHeight;
        for (const item of column.items) {
          boxes.set(item.key, {x, y, w: column.width, h: item.h});
          y += item.h + gap;
        }
        column.bottom = y;
        tallest = Math.max(tallest, y);
        x += column.width + columnGap;
      }
      const shownSupport = supportStages.filter((stage) => raw.blocks.some((block) => block.stage === stage.id && shown(block.id)));
      const shownPatches = patchStages.filter((stage) => raw.blocks.some((block) => block.stage === stage.id && shown(block.id)));
      const flowWidth = Math.max(blockWidth, x - columnGap);
      const supportTop = columns.length ? tallest + 46 : 0;
      // The support rows start after the room of their labels, the width of
      // the input column.
      const supportLeft = endpointWidth + columnGap;
      const supportWidth = Math.max(columns.length ? blockWidth : 4 * blockWidth + 3 * gap, flowWidth - supportLeft);
      const sceneWidth = Math.max(flowWidth, supportLeft + supportWidth);
      const perRow = Math.max(1, Math.floor((supportWidth + gap) / (blockWidth + gap)));
      const supportRows = [];
      let y = supportTop + 30;
      for (const stage of shownSupport) {
        const blocks = raw.blocks.filter((block) => block.stage === stage.id && shown(block.id));
        const rowTop = y;
        blocks.forEach((block, position) => {
          const column = position % perRow;
          const row = Math.floor(position / perRow);
          boxes.set(`block:${block.id}`, {
            x: supportLeft + column * (blockWidth + gap),
            y: rowTop + row * (blockHeight + gap),
            w: blockWidth,
            h: blockHeight,
          });
        });
        const rows = Math.max(1, Math.ceil(blocks.length / perRow));
        supportRows.push({stage, top: rowTop, height: rows * (blockHeight + gap) - gap});
        y = rowTop + rows * (blockHeight + gap) + 10;
      }
      const supportBottom = shownSupport.length ? y : tallest;
      const patchesTop = shownPatches.length ? (shownSupport.length ? supportBottom + 24 : supportTop) : supportBottom;
      const patchRows = [];
      let py = patchesTop + 30;
      for (const stage of shownPatches) {
        const blocks = raw.blocks.filter((block) => block.stage === stage.id && shown(block.id));
        const rowTop = py;
        blocks.forEach((block, position) => {
          const column = position % perRow;
          const row = Math.floor(position / perRow);
          boxes.set(`block:${block.id}`, {
            x: supportLeft + column * (blockWidth + gap),
            y: rowTop + row * (blockHeight + gap),
            w: blockWidth,
            h: blockHeight,
          });
        });
        const rows = Math.max(1, Math.ceil(blocks.length / perRow));
        patchRows.push({stage, top: rowTop, height: rows * (blockHeight + gap) - gap});
        py = rowTop + rows * (blockHeight + gap) + 10;
      }
      const height = shownPatches.length ? py : supportBottom;

      const supportIds = new Set(raw.blocks.filter((block) => {
        const stage = state.model.stageById.get(block.stage);
        return stage && stage.lane !== "flow" && stage.lane !== "patches";
      }).map((block) => block.id));
      const patchBlockIds = new Set(raw.blocks.filter((block) => block.isPatchBlock).map((block) => block.id));
      const chainBlocks = state.hoverChain !== null ? state.model.chainBlocks[state.hoverChain] : null;

      const drawable = raw.flows.filter((flow) => shown(flow.from) && shown(flow.to));
      const primary = drawable
        .filter((flow) => !flow.isPatchFlow && !supportIds.has(flow.from) && !supportIds.has(flow.to))
        .sort((left, right) => right.weight - left.weight)
        .slice(0, state.flowLimit);
      const secondary = state.support
        ? drawable
          .filter((flow) => !flow.isPatchFlow && (supportIds.has(flow.from) || supportIds.has(flow.to)))
          .sort((left, right) => right.weight - left.weight)
          .slice(0, state.flowLimit)
        : [];
      const patchFlows = drawable.filter((flow) => flow.isPatchFlow);
      const visible = new Set([...primary, ...secondary, ...patchFlows]);
      if (focusBlock) {
        for (const flow of drawable) {
          if (flow.from === focusBlock || flow.to === focusBlock) visible.add(flow);
        }
      }
      if (selected.startsWith("flow:")) {
        const [from, to] = selected.slice(5).split(">");
        const flow = drawable.find((item) => item.from === from && item.to === to);
        if (flow) visible.add(flow);
      }
      const maximum = Math.max(1, ...raw.flows.map((flow) => flow.weight));

      function draw(group) {
        const layers = {
          bands: svg("g", {class: "arch-bands"}),
          flows: svg("g", {class: "arch-flows"}),
          links: svg("g", {class: "arch-links"}),
          boxes: svg("g", {class: "arch-boxes"}),
        };
        Object.values(layers).forEach((layer) => group.append(layer));
        for (const column of columns) {
          const columnTitle = svg("text", {x: column.x, y: 14, class: "arch-column-label"});
          const uppercase = column.label.toUpperCase();
          const visible = fitSvgLabel(uppercase, column.width + 12, labelWidths["arch-column-label"]);
          columnTitle.textContent = visible;
          if (visible && visible !== uppercase) columnTitle.dataset.fullLabel = column.label;
          layers.bands.append(columnTitle);
          if (column.stage) {
            const subtitle = svg("text", {x: column.x, y: 28, class: "arch-column-sub"});
            const summary = column.stage.summary;
            setSvgLabel(subtitle, fitSvgLabel(summary, column.width + 12, labelWidths["arch-column-sub"]), summary);
            layers.bands.append(subtitle);
          }
        }
        if (shownSupport.length) {
          layers.bands.append(svg("rect", {
            x: -16,
            y: supportTop,
            width: sceneWidth + 32,
            height: supportBottom - supportTop + 8,
            rx: 10,
            class: "arch-support-band",
          }));
          layers.bands.append(svg("text", {x: 0, y: supportTop + 20, class: "arch-column-label"}, "SUPPORT SYSTEMS"));
          for (const row of supportRows) {
            const name = svg("text", {x: 0, y: row.top + 20, class: "arch-row-label"});
            const summary = svg("text", {x: 0, y: row.top + 35, class: "arch-column-sub"});
            const stage = row.stage;
            setSvgLabel(name, fitSvgLabel(stage.name, supportLeft - 12, labelWidths["arch-row-label"]), stage.name);
            setSvgLabel(summary, fitSvgLabel(stage.summary, supportLeft - 12, labelWidths["arch-column-sub"]), stage.summary);
            layers.bands.append(name, summary);
          }
        }
        if (shownPatches.length) {
          layers.bands.append(svg("rect", {
            x: -16,
            y: patchesTop,
            width: sceneWidth + 32,
            height: height - patchesTop + 8,
            rx: 10,
            class: "arch-patches-band",
          }));
          layers.bands.append(svg("text", {x: 0, y: patchesTop + 20, class: "arch-column-label"}, "PATCHES LAYER"));
          for (const row of patchRows) {
            const name = svg("text", {x: 0, y: row.top + 20, class: "arch-row-label"});
            const summary = svg("text", {x: 0, y: row.top + 35, class: "arch-column-sub"});
            const stage = row.stage;
            setSvgLabel(name, fitSvgLabel(`${state.profile.toUpperCase()} profile`, supportLeft - 12, labelWidths["arch-row-label"]), `${state.profile} profile`);
            setSvgLabel(summary, fitSvgLabel(stage.summary, supportLeft - 12, labelWidths["arch-column-sub"]), stage.summary);
            layers.bands.append(name, summary);
          }
        }
        const drawn = [...visible].sort((left, right) => left.weight - right.weight);
        for (const flow of drawn) {
          const a = boxes.get(`block:${flow.from}`);
          const b = boxes.get(`block:${flow.to}`);
          if (!a || !b) continue;
          const key = `flow:${flow.from}>${flow.to}`;
          const {d} = bezier(a, b);
          const touches = focusBlock && (flow.from === focusBlock || flow.to === focusBlock);
          const inChain = chainBlocks && chainBlocks.has(flow.from) && chainBlocks.has(flow.to);
          const classes = ["arch-flow"];
          if (flow.isPatchFlow || patchBlockIds.has(flow.from) || patchBlockIds.has(flow.to)) classes.push("is-patch-flow");
          else if (supportIds.has(flow.from) || supportIds.has(flow.to)) classes.push("is-support");
          if (selected === key) classes.push("is-selected");
          else if (touches || inChain) classes.push("is-hot");
          else if (focusBlock || chainBlocks) classes.push("is-dimmed");
          const width = 1 + 5 * Math.sqrt(flow.weight / maximum);
          layers.flows.append(relationHit(d, key, `${blockName(flow.from)} -> ${blockName(flow.to)}`, Math.max(10, width + 6)));
          const line = svg("path", {d, class: classes.join(" "), "stroke-width": width.toFixed(2),
            "marker-end": classes.includes("is-hot") || classes.includes("is-selected") ? "url(#arch-arrow-hot)" : "url(#arch-arrow)"});
          layers.flows.append(line);
          state.flowHoverIndex.push({line, key, ends:[`block:${flow.from}`, `block:${flow.to}`]});
          state.tips.set(key, () => {
            const carriers = flow.carriers.slice(0, 6).map((carrier) => node(carrier).label);
            return [`${blockName(flow.from)} -> ${blockName(flow.to)}`, `${flow.weight} relations; ${carriers.join("; ")}${flow.carriers.length > 6 ? "; ..." : ""}`];
          });
        }
        for (const endpoint of raw.endpoints) {
          const a = boxes.get(`endpoint:${endpoint.id}`);
          const b = boxes.get(`block:${endpoint.block}`);
          if (!a || !b) continue;
          const {d} = endpoint.direction === "input" ? bezier(a, b) : bezier(b, a);
          const hot = focusBlock === endpoint.block || selected === `endpoint:${endpoint.id}`;
          const ends = [`endpoint:${endpoint.id}`, `block:${endpoint.block}`];
          if (endpoint.direction !== "input") ends.reverse();
          drawGraphRelation(layers.links, d, ...ends, {
            class: `arch-link${endpoint.direction === "bidirectional" ? " is-bidirectional" : ""}${hot ? " is-hot" : focusBlock ? " is-dimmed" : ""}`,
            "marker-end": hot ? "url(#arch-arrow-hot)" : "url(#arch-arrow)",
          });
        }
        for (const endpoint of raw.endpoints) {
          const box = boxes.get(`endpoint:${endpoint.id}`);
          const key = `endpoint:${endpoint.id}`;
          const related = focusBlock === endpoint.block;
          drawBox(layers.boxes, box, {
            key,
            kind: `endpoint-${endpoint.direction}`,
            title: endpoint.name,
            subtitle: endpoint.peripheral,
            wrap: true,
            selected: selected === key,
            dimmed: Boolean(focusBlock) && !related && selected !== key,
            label: `${endpoint.name}, ${endpoint.direction} endpoint`,
          });
          state.tips.set(key, () => [endpoint.name, firstSentence(endpoint.summary)]);
        }
        for (const block of raw.blocks) {
          const box = boxes.get(`block:${block.id}`);
          if (!box) continue;
          const key = `block:${block.id}`;
          const counts = state.model.blockCounts.get(block.id) || {};
          const calibrations = (counts.map || 0) + (counts.axis || 0);
          const signals = (counts.signal || 0) + (counts.register || 0);
          const empty = (block.inventory?.length ?? block.members.length) === 0;
          const subtitle = block.isPatchBlock
            ? [
                counts["patch-hook"] ? `${counts["patch-hook"]} hooks` : "",
                counts["patch-code"] ? `${counts["patch-code"]} code` : "",
                counts["patch-map-copy"] ? `${counts["patch-map-copy"]} copies` : "",
                (counts["patch-flash-data"] || 0) + (counts["patch-ram-data"] || 0) ? `${(counts["patch-flash-data"] || 0) + (counts["patch-ram-data"] || 0)} data` : "",
                counts["patch-parameter"] ? `${counts["patch-parameter"]} params` : "",
                counts["patch-did"] ? `${counts["patch-did"]} DIDs` : "",
              ].filter(Boolean).slice(0, 3).join(" | ")
            : [
                counts.function ? `${counts.function} fn` : "",
                calibrations ? `${calibrations} maps/axes` : "",
                signals ? `${signals} signals` : "",
              ].filter(Boolean).join(" | ");
          const neighbor = focusBlock && raw.flows.some((flow) => (
            (flow.from === focusBlock && flow.to === block.id) || (flow.to === focusBlock && flow.from === block.id)
          ));
          const inChain = chainBlocks && chainBlocks.has(block.id);
          const tally = state.coverage && !block.isPatchBlock ? coverageTally(block.id) : null;
          const levels = new Map();
          if (state.levels) for (const index of (block.inventory || block.members)) {
            const level = node(index).confidence || "none";
            levels.set(level, (levels.get(level) || 0) + 1);
          }
          const leadingLevel = [...levels].sort((left, right) => right[1] - left[1])[0]?.[0];
          drawBox(layers.boxes, box, {
            key,
            kind: `block${block.generic ? " is-generic" : ""}${block.isPatchBlock ? " is-patch-block" : ""}${supportIds.has(block.id) ? " is-support" : ""}${empty ? " is-empty" : ""}`,
            title: block.name,
            subtitle: tally ? `${tally.bound}/${tally.total} bound on ${raw.layout}`
              : subtitle || "No bound members",
            meter: tally ? {fraction: tally.total ? tally.bound / tally.total : 0} : null,
            level: leadingLevel,
            selected: selected === key,
            related: neighbor || inChain,
            dimmed: (focusBlock && block.id !== focusBlock && !neighbor) || (chainBlocks && !inChain),
            label: `${block.name} block`,
          });
          state.tips.set(key, () => [
            block.name,
            empty ? emptyBlockMessage() : tally ? coverageText(tally) : firstSentence(block.summary),
          ]);
        }
      }

      const filters = [
        state.stages.size ? `stages ${[...state.stages].map((id) => state.model.stageById.get(id)?.name || id).join(", ")}` : "",
        state.focus && focusBlock ? `${blockName(focusBlock)} and its partners` : "",
      ].filter(Boolean);
      return {
        draw,
        title: `${state.rom.id} system map`,
        subtitle: `${kept ? `Showing ${kept.size} of ${raw.blocks.length} blocks: ${filters.join("; ")}. ` : ""}`
          + `${raw.blocks.length} blocks in ${raw.stages.length} stages; ${raw.endpoints.length} peripheral endpoints; `
          + `${visible.size} of ${raw.flows.length} inter-block flows drawn. Click a block to trace its flows; double-click to open it.`,
        legend: [
          ["swatch block", "Functional block"],
          ["swatch endpoint-input", "Sensor or input peripheral"],
          ["swatch endpoint-output", "Actuator or output peripheral"],
          ["line", "Data or control flow; width follows the relation count"],
          ...(state.coverage ? [["swatch meter", `Meanings of the block bound on ${raw.layout}`]] : []),
        ],
      };
    }

    function blockRelations(block, clusterId = null) {
      const cache = state.blockRelations;
      if (cache?.mode === "functions" && cache.block === block && cache.clusterId === (clusterId || null)
          && cache.showFlags === state.showFlags && cache.showBus === state.showBus) {
        return cache;
      }
      const blockId = block.id;
      const activeCluster = blockCluster(block, clusterId);
      const blockMembers = new Set(block.members);
      const allFunctions = block.members.filter((index) => node(index).kind === "function");
      const functions = activeCluster ? activeCluster.members.slice() : allFunctions;
      const scopeFns = new Set(functions);
      const clusterByFn = new Map();
      for (const cl of block.clusters || []) {
        for (const fn of cl.members) clusterByFn.set(fn, cl.id);
      }
      const internal = new Map();
      const incoming = new Map();
      const outgoing = new Map();
      const mapsOf = new Map();
      const hidden = {flag_byte: new Set(), struct_base: new Set(), bus: new Set()};
      const add = (map, key, carrier) => {
        if (!map.has(key)) map.set(key, new Set());
        if (carrier !== null) map.get(key).add(carrier);
      };
      const ownerKey = (index) => {
        if (activeCluster && blockMembers.has(index) && !scopeFns.has(index)) {
          const otherCl = clusterByFn.get(index);
          if (otherCl && otherCl !== activeCluster.id) return `cluster:${otherCl}`;
        }
        const owner = node(index).block;
        return owner ? `ext:${owner}` : "ext:unassigned";
      };
      for (const fn of functions) {
        const maps = [];
        for (const entry of state.model.inOther[fn] || []) {
          if (entry.kind !== "call" || node(entry.node).kind !== "function") continue;
          if (scopeFns.has(entry.node)) add(internal, `${entry.node}>${fn}`, null);
          else if (!activeCluster || !blockMembers.has(entry.node) || clusterByFn.get(entry.node)) {
            add(incoming, `${ownerKey(entry.node)}>${fn}`, null);
          }
        }
        for (const entry of state.model.outOther[fn] || []) {
          if (entry.kind !== "call" || node(entry.node).kind !== "function") continue;
          if (!scopeFns.has(entry.node)) add(outgoing, `${fn}>${ownerKey(entry.node)}`, null);
        }
        for (const entry of state.model.inFlow[fn]) {
          const source = node(entry.node);
          if (source.kind === "map" || source.kind === "axis") {
            maps.push(entry.node);
            continue;
          }
          if (source.kind === "function") {
            if (scopeFns.has(entry.node)) add(internal, `${entry.node}>${fn}`, null);
            else add(incoming, `${ownerKey(entry.node)}>${fn}`, null);
            continue;
          }
          if (!isCarrierVisible(entry.node)) {
            recordHiddenCarrier(hidden, entry.node);
            continue;
          }
          const writers = state.model.inFlow[entry.node].filter((writer) => node(writer.node).kind === "function");
          if (!writers.length) {
            const owner = source.block && source.block !== blockId ? `ext:${source.block}` : "ext:unassigned";
            add(incoming, `${owner}>${fn}`, entry.node);
            continue;
          }
          for (const writer of writers) {
            if (writer.node === fn) continue;
            if (!bitmasksOverlap(writer.node, fn, entry.node)) continue;
            if (scopeFns.has(writer.node)) add(internal, `${writer.node}>${fn}`, entry.node);
            else add(incoming, `${ownerKey(writer.node)}>${fn}`, entry.node);
          }
        }
        mapsOf.set(fn, maps.sort((left, right) => node(left).label.localeCompare(node(right).label)));
        for (const entry of state.model.outFlow[fn]) {
          const target = node(entry.node);
          if (target.kind === "function") {
            if (!scopeFns.has(entry.node)) add(outgoing, `${fn}>${ownerKey(entry.node)}`, null);
            continue;
          }
          if (!isCarrierVisible(entry.node)) {
            recordHiddenCarrier(hidden, entry.node);
            continue;
          }
          const endpoints = state.model.endpointsByNode.get(entry.node) || [];
          for (const endpoint of endpoints) {
            if (endpoint.direction !== "input") add(outgoing, `${fn}>endpoint:${endpoint.id}`, entry.node);
          }
          for (const reader of state.model.outFlow[entry.node]) {
            if (node(reader.node).kind !== "function" || scopeFns.has(reader.node)) continue;
            if (!bitmasksOverlap(fn, reader.node, entry.node)) continue;
            add(outgoing, `${fn}>${ownerKey(reader.node)}`, entry.node);
          }
        }
      }
      const external = new Set();
      for (const key of incoming.keys()) external.add(key.split(">")[0]);
      const downstream = new Set();
      for (const key of outgoing.keys()) downstream.add(key.split(">")[1]);
      const upstreamKeys = [...external].map((key) => `in:${key}`);
      const downstreamKeys = [...downstream].map((key) => `out:${key}`);
      const links = [];
      for (const [key, carriers] of internal) {
        const [from, to] = key.split(">");
        links.push({from, to, carriers, kind: "internal", key: `edge:${from}>${to}`});
      }
      for (const [key, carriers] of incoming) {
        const [from, to] = key.split(">");
        links.push({from: `in:${from}`, to, carriers, kind: "incoming", key: `edge:in:${from}>${to}`});
      }
      for (const [key, carriers] of outgoing) {
        const [from, to] = key.split(">");
        links.push({from, to: `out:${to}`, carriers, kind: "outgoing", key: `edge:${from}>out:${to}`});
      }
      state.blockRelations = {
        mode: "functions", block, clusterId: activeCluster ? activeCluster.id : null,
        showFlags: state.showFlags, showBus: state.showBus,
        functions, mapsOf, links, upstreamKeys, downstreamKeys, hidden,
        byKey: new Map(links.map((link) => [link.key, link])),
      };
      return state.blockRelations;
    }

    function clusterOverviewRelations(block) {
      const cache = state.blockRelations;
      if (cache?.mode === "clusters" && cache.block === block
          && cache.showFlags === state.showFlags && cache.showBus === state.showBus) {
        return cache;
      }
      const blockId = block.id;
      const clusters = block.clusters || [];
      const clusterByFn = new Map();
      for (const cl of clusters) {
        for (const fn of cl.members) clusterByFn.set(fn, cl.id);
      }
      const members = new Set(block.members);
      const internal = new Map();
      const incoming = new Map();
      const outgoing = new Map();
      const hidden = {flag_byte: new Set(), struct_base: new Set(), bus: new Set()};
      const add = (map, key, carrier) => {
        if (!map.has(key)) map.set(key, new Set());
        if (carrier !== null) map.get(key).add(carrier);
      };
      const ownerKey = (index) => {
        const owner = node(index).block;
        return owner ? `ext:${owner}` : "ext:unassigned";
      };
      for (const cl of clusters) {
        const selfKey = `cl:${cl.id}`;
        for (const fn of cl.members) {
          for (const entry of state.model.inOther[fn] || []) {
            if (entry.kind !== "call" || node(entry.node).kind !== "function") continue;
            const otherCl = clusterByFn.get(entry.node);
            if (otherCl) {
              if (otherCl !== cl.id) add(internal, `cl:${otherCl}>${selfKey}`, null);
            } else {
              add(incoming, `${ownerKey(entry.node)}>${selfKey}`, null);
            }
          }
          for (const entry of state.model.outOther[fn] || []) {
            if (entry.kind !== "call" || node(entry.node).kind !== "function") continue;
            if (!clusterByFn.has(entry.node)) add(outgoing, `${selfKey}>${ownerKey(entry.node)}`, null);
          }
          for (const entry of state.model.inFlow[fn]) {
            const source = node(entry.node);
            if (source.kind === "map" || source.kind === "axis") continue;
            if (source.kind === "function") {
              const otherCl = clusterByFn.get(entry.node);
              if (otherCl) {
                if (otherCl !== cl.id) add(internal, `cl:${otherCl}>${selfKey}`, null);
              } else {
                add(incoming, `${ownerKey(entry.node)}>${selfKey}`, null);
              }
              continue;
            }
            if (!isCarrierVisible(entry.node)) {
              recordHiddenCarrier(hidden, entry.node);
              continue;
            }
            const writers = state.model.inFlow[entry.node].filter((writer) => node(writer.node).kind === "function");
            if (!writers.length) {
              const owner = source.block && source.block !== blockId ? `ext:${source.block}` : "ext:unassigned";
              add(incoming, `${owner}>${selfKey}`, entry.node);
              continue;
            }
            for (const writer of writers) {
              if (!bitmasksOverlap(writer.node, fn, entry.node)) continue;
              const otherCl = clusterByFn.get(writer.node);
              if (otherCl) {
                if (otherCl !== cl.id) add(internal, `cl:${otherCl}>${selfKey}`, entry.node);
              } else {
                add(incoming, `${ownerKey(writer.node)}>${selfKey}`, entry.node);
              }
            }
          }
          for (const entry of state.model.outFlow[fn]) {
            const target = node(entry.node);
            if (target.kind === "function") {
              if (!members.has(entry.node)) add(outgoing, `${selfKey}>${ownerKey(entry.node)}`, null);
              continue;
            }
            if (!isCarrierVisible(entry.node)) {
              recordHiddenCarrier(hidden, entry.node);
              continue;
            }
            const endpoints = state.model.endpointsByNode.get(entry.node) || [];
            for (const endpoint of endpoints) {
              if (endpoint.direction !== "input") add(outgoing, `${selfKey}>endpoint:${endpoint.id}`, entry.node);
            }
            for (const reader of state.model.outFlow[entry.node]) {
              if (node(reader.node).kind !== "function" || members.has(reader.node)) continue;
              if (!bitmasksOverlap(fn, reader.node, entry.node)) continue;
              add(outgoing, `${selfKey}>${ownerKey(reader.node)}`, entry.node);
            }
          }
        }
      }
      const external = new Set();
      for (const key of incoming.keys()) external.add(key.split(">")[0]);
      const downstream = new Set();
      for (const key of outgoing.keys()) downstream.add(key.split(">")[1]);
      const upstreamKeys = [...external].map((key) => `in:${key}`);
      const downstreamKeys = [...downstream].map((key) => `out:${key}`);
      const links = [];
      for (const [key, carriers] of internal) {
        const [from, to] = key.split(">");
        links.push({from, to, carriers, kind: "internal", key: `edge:${from}>${to}`});
      }
      for (const [key, carriers] of incoming) {
        const [from, to] = key.split(">");
        links.push({from: `in:${from}`, to, carriers, kind: "incoming", key: `edge:in:${from}>${to}`});
      }
      for (const [key, carriers] of outgoing) {
        const [from, to] = key.split(">");
        links.push({from, to: `out:${to}`, carriers, kind: "outgoing", key: `edge:${from}>out:${to}`});
      }
      state.blockRelations = {
        mode: "clusters", block, clusterId: null,
        showFlags: state.showFlags, showBus: state.showBus,
        clusters, functions: [], mapsOf: new Map(), links, upstreamKeys, downstreamKeys, hidden,
        byKey: new Map(links.map((link) => [link.key, link])),
      };
      return state.blockRelations;
    }

    function hiddenCarrierSummary(hidden) {
      if (!hidden) return "";
      const parts = [];
      if (!state.showFlags && hidden.flag_byte.size) parts.push(`${hidden.flag_byte.size} flag bytes`);
      if (!state.showFlags && hidden.struct_base.size) parts.push(`${hidden.struct_base.size} struct bases`);
      if (!state.showBus && hidden.bus.size) parts.push(`${hidden.bus.size} bus signals`);
      return parts.length ? `Filtered ${parts.join(", ")} (Display to toggle).` : "";
    }

    function blockScene(blockId, clusterId = null) {
      const block = state.model.blockById.get(blockId);
      if (block.inventory) {
        return {
          title: block.name,
          subtitle: block.inventory.length ? `${block.inventory.length} bound items on ${state.rom.id}.` : "",
          inventory: block.inventory,
        };
      }
      const activeCluster = blockCluster(block, clusterId);
      const graph = blockVisibleGraph(block, activeCluster ? activeCluster.id : null);
      const {mode, clusters = [], functions, mapsOf, visibleUpstream, visibleDownstream, visibleLinks, hidden} = graph;
      const selected = state.selection || "";
      const {anchors, edgeKeys} = blockSelectionAnchors(graph, selected);
      const path = state.graphPath;
      let activeLinks = visibleLinks;
      let activeUpstream = visibleUpstream;
      let activeDownstream = visibleDownstream;
      let activeFunctions = functions;
      let activeClusters = clusters;
      if (state.focus && anchors.size) {
        let keptKeys;
        let keptLinkKeys;
        if (path) {
          keptKeys = path.nodes;
          keptLinkKeys = path.edges;
        } else {
          keptKeys = new Set(anchors);
          keptLinkKeys = new Set(edgeKeys);
          for (const link of visibleLinks) {
            if (anchors.has(link.from) || anchors.has(link.to)) {
              keptKeys.add(link.from);
              keptKeys.add(link.to);
              keptLinkKeys.add(link.key);
            }
          }
        }
        activeUpstream = visibleUpstream.filter((key) => keptKeys.has(key));
        activeDownstream = visibleDownstream.filter((key) => keptKeys.has(key));
        activeFunctions = functions.filter((index) => keptKeys.has(String(index)));
        activeClusters = clusters.filter((cl) => keptKeys.has(`cl:${cl.id}`));
        activeLinks = visibleLinks.filter((link) => keptLinkKeys.has(link.key) && keptKeys.has(link.from) && keptKeys.has(link.to));
      }
      const clusterById = new Map((block.clusters || []).map((cl) => [cl.id, cl]));
      const items = [
        ...activeUpstream.map((key) => ({key, width: 188, height: 44})),
        ...(mode === "clusters"
          ? activeClusters.map((cl) => {
              const coords = (cl.coordinators || []).slice(0, 2);
              const titleLines = wrapSvgLabel(cl.label, 248 - 22, labelWidths["arch-box-title"]).length;
              const height = Math.max(58, 34 + titleLines * lineHeight) + 15 * coords.length;
              return {key: `cl:${cl.id}`, width: 248, height};
            })
          : activeFunctions.map((index) => {
              const maps = mapsOf.get(index) || [];
              const height = nodeHeight(index, 224, 46) + 15 * Math.min(4, maps.length) + (maps.length > 4 ? 15 : 0);
              return {key: String(index), width: 224, height};
            })),
        ...activeDownstream.map((key) => ({key, width: 188, height: 44})),
      ];
      const layout = layered(items, activeLinks, {
        first: new Set(activeUpstream),
        last: new Set(activeDownstream),
        maxPerColumn: 12,
        columnGap: 84,
        orientation: state.layoutDirection,
        maxPerRow: 8,
        verticalGap: 72,
        horizontalGap: 18,
      });
      let hasEditableChip = false;
      for (const fn of activeFunctions) {
        if ((mapsOf.get(fn) || []).slice(0, 4).some((map) => editable(map))) {
          hasEditableChip = true;
          break;
        }
      }

      function externalLabel(key) {
        const target = key.replace(/^(in|out):/, "");
        if (target === "ext:unassigned") return ["No reviewed writer", "unassigned or unreviewed code"];
        if (target.startsWith("cluster:")) {
          const otherCl = clusterById.get(target.slice(8));
          return [otherCl ? otherCl.label : target, `${otherCl ? otherCl.members.length : 0} fn · sibling cluster`];
        }
        if (target.startsWith("endpoint:")) {
          const endpoint = state.model.endpointById.get(target.slice(9));
          return [endpoint.name, endpoint.peripheral];
        }
        const other = state.model.blockById.get(target.slice(4));
        return [other ? other.name : target, other ? state.model.stageById.get(other.stage)?.name || "" : ""];
      }

      function draw(group) {
        const edgeLayer = svg("g", {class: "arch-flows"});
        const boxLayer = svg("g", {class: "arch-boxes"});
        group.append(edgeLayer, boxLayer);
        const maximum = Math.max(1, ...activeLinks.map((link) => link.carriers.size || 1));
        for (const link of activeLinks) {
          const a = layout.boxes.get(link.from);
          const b = layout.boxes.get(link.to);
          if (!a || !b) continue;
          const {d} = bezier(a, b, layout.orientation);
          const onPath = Boolean(path?.edges.has(link.key));
          const touches = anchors.size > 0 && (anchors.has(link.from) || anchors.has(link.to));
          const classes = ["arch-flow", `is-${link.kind}`];
          if (selected === link.key) classes.push("is-selected");
          else if (onPath) classes.push("is-chain-path");
          else if (touches) classes.push("is-hot");
          else if (path && !state.focus) classes.push("is-dimmed");
          const width = 1 + 3.5 * Math.sqrt((link.carriers.size || 1) / maximum);
          const ends = [link.from, link.to].map(blockEdgeEnd);
          const endLabel = (end) => referenceEntity(end)?.label || end;
          edgeLayer.append(relationHit(d, link.key, `${endLabel(ends[0])} -> ${endLabel(ends[1])}`, Math.max(10, width + 6)));
          const line = svg("path", {d, class: classes.join(" "), "stroke-width": width.toFixed(2), "marker-end": onPath || touches || selected === link.key ? "url(#arch-arrow-hot)" : "url(#arch-arrow)"});
          edgeLayer.append(line);
          state.flowHoverIndex.push({line, key: link.key, ends});
          state.tips.set(link.key, () => {
            const carriers = [...link.carriers].slice(0, 6).map((carrier) => node(carrier).label);
            return [link.kind === "internal" ? "Internal data" : link.kind === "incoming" ? "Block input" : "Block output", carriers.length ? carriers.join("; ") : "direct call or function relation"];
          });
        }
        for (const item of items) {
          const box = layout.boxes.get(item.key);
          const onPath = Boolean(path?.nodes.has(item.key));
          const directNeighbor = anchors.size > 0 && !anchors.has(item.key) && activeLinks.some((link) => (
            (anchors.has(link.from) && link.to === item.key) || (anchors.has(link.to) && link.from === item.key)
          ));
          if (item.key.startsWith("in:") || item.key.startsWith("out:")) {
            const [title, subtitle] = externalLabel(item.key);
            const target = item.key.replace(/^(in|out):/, "");
            const key = blockBoxKey(item.key);
            drawBox(boxLayer, box, {
              key,
              kind: `${target.startsWith("endpoint:") ? "endpoint-output" : target.startsWith("cluster:") ? "kind-cluster external" : "external"}${onPath ? " is-chain-path" : ""}`,
              title,
              subtitle,
              selected: selected === key,
              related: onPath || directNeighbor,
              dimmed: Boolean(path && !state.focus && !onPath),
              label: `${title}, ${item.key.startsWith("in:") ? "upstream" : "downstream"}`,
            });
            state.tips.set(key, () => [title, subtitle]);
            continue;
          }
          if (item.key.startsWith("cl:")) {
            const cl = clusterById.get(item.key.slice(3));
            const key = `cluster:${blockId}/${cl.id}`;
            const coords = (cl.coordinators || []).slice(0, 2);
            const subtitle = `${cl.members.length} fn · ${(cl.maps || []).length} maps · ${cl.curated ? "curated" : cl.isolated ? "standalone" : "auto-cluster"}`;
            drawBox(boxLayer, box, {
              key,
              kind: `kind-cluster${cl.isolated ? " is-isolated" : ""}${onPath ? " is-chain-path" : ""}`,
              title: cl.label,
              subtitle,
              selected: selected === key,
              related: onPath || directNeighbor,
              dimmed: Boolean(path && !state.focus && !onPath),
              chips: coords.map((fn) => ({key: `node:${fn}`, text: node(fn).label, kind: "function"})),
              label: `${cl.label}, ${subtitle}`,
            });
            state.tips.set(key, () => [cl.label, `${subtitle}. Double-click to open cluster.`]);
            for (const fn of coords) {
              state.tips.set(`node:${fn}`, () => nodeTip(fn, nodeSubtitle(fn)));
            }
            continue;
          }
          const index = Number(item.key);
          const key = `node:${index}`;
          const maps = mapsOf.get(index) || [];
          drawBox(boxLayer, box, {
            key,
            kind: `node kind-function${onPath ? " is-chain-path" : ""}`,
            level: node(index).confidence || "",
            title: nodeTitle(index),
            subtitle: nodeSubtitle(index),
            selected: selected === key,
            related: onPath || directNeighbor,
            dimmed: Boolean(path && !state.focus && !onPath),
            chips: [
              ...maps.slice(0, 4).map((map) => ({key: `node:${map}`, text: node(map).label, kind: node(map).kind, editable: editable(map)})),
              ...(maps.length > 4 ? [{key: key, text: `+${maps.length - 4} more tables`, kind: "more"}] : []),
            ],
            label: `${nodeTitle(index)}, function`,
            node: index,
          });
          state.tips.set(key, () => nodeTip(index, `${nodeSubtitle(index)}${maps.length ? `; reads ${maps.length} tables` : ""}`));
          for (const map of maps.slice(0, 4)) {
            state.tips.set(`node:${map}`, () => nodeTip(map, nodeSubtitle(map)));
          }
        }
      }

      const counts = state.model.blockCounts.get(blockId) || {};
      const filterNotes = [];
      if (state.focus && anchors.size) {
        filterNotes.push(mode === "clusters"
          ? `Focused on ${activeClusters.length} of ${clusters.length} clusters`
          : `Focused on ${activeFunctions.length} of ${functions.length} functions`);
      }
      if (!state.showExternals) filterNotes.push("external neighbors hidden");
      const hiddenNote = hiddenCarrierSummary(hidden);
      if (mode === "clusters") {
        const totalFn = clusters.reduce((sum, cl) => sum + cl.members.length, 0);
        return {
          draw,
          title: block.name,
          subtitle: `${filterNotes.length ? filterNotes.join("; ") + ". " : ""}`
            + `${clusters.length} clusters (${totalFn} functions, ${counts.map || 0} maps); `
            + `${graph.upstreamKeys.length} clean upstream and ${graph.downstreamKeys.length} clean downstream neighbors. `
            + `${hiddenNote ? hiddenNote + " " : ""}Double-click a cluster to drill in.`,
          legend: [
            ["swatch kind-cluster", "Subsystem cluster (double-click to open)"],
            ["swatch kind-function", "Coordinator function"],
            ...(state.showExternals ? [["swatch external", "Clean neighbor block or peripheral"]] : []),
            ["line", "Clean inter-cluster data or call flow"],
          ],
        };
      }
      return {
        draw,
        title: activeCluster ? `${block.name} · ${activeCluster.label}` : block.name,
        subtitle: `${filterNotes.length ? filterNotes.join("; ") + ". " : ""}`
          + `${functions.length} functions${activeCluster ? ` in cluster` : `, ${counts.map || 0} maps, ${(counts.signal || 0) + (counts.register || 0)} signals`}; `
          + `${graph.upstreamKeys.length} upstream and ${graph.downstreamKeys.length} downstream neighbors. `
          + `${hiddenNote ? hiddenNote + " " : ""}Tables are listed inside the functions that read them.`,
        legend: [
          ["swatch kind-function", "Function"],
          ["swatch kind-map", "Table read by the function"],
          ...(hasEditableChip ? [["swatch is-editable", "Table published in the editor definition of this ROM"]] : []),
          ...(activeCluster && state.showExternals ? [["swatch kind-cluster", "Sibling cluster in this block"]] : []),
          ...(state.showExternals ? [["swatch external", "Neighbor block or peripheral"]] : []),
          ["line", "Clean data or call relation"],
        ],
      };
    }

    function neighborhood(entries, limit) {
      const unique = new Map();
      for (const entry of entries) {
        if (!unique.has(entry.node)) unique.set(entry.node, new Set());
        unique.get(entry.node).add(entry.role);
      }
      const sorted = [...unique.entries()].sort((left, right) => {
        const a = node(left[0]);
        const b = node(right[0]);
        return KIND_ORDER.indexOf(a.kind) - KIND_ORDER.indexOf(b.kind)
          || String(a.block || "~").localeCompare(String(b.block || "~"))
          || a.label.localeCompare(b.label);
      });
      return {shown: sorted.slice(0, limit), hidden: Math.max(0, sorted.length - limit), total: sorted.length};
    }

    function nodeScene(index) {
      const predecessors = neighborhood(state.model.inFlow[index], NEIGHBOR_LIMIT);
      const successors = neighborhood(state.model.outFlow[index], NEIGHBOR_LIMIT);
      const items = [];
      const links = [];
      const center = `c:${index}`;
      items.push({key: center, width: 250, height: nodeHeight(index, 250, 54)});
      for (const [other] of predecessors.shown) {
        items.push({key: `p:${other}`, width: 232, height: nodeHeight(other, 232, 44)});
        links.push({from: `p:${other}`, to: center});
      }
      if (predecessors.hidden) {
        items.push({key: "p:more", width: 232, height: 34});
        links.push({from: "p:more", to: center});
      }
      for (const [other] of successors.shown) {
        items.push({key: `s:${other}`, width: 232, height: nodeHeight(other, 232, 44)});
        links.push({from: center, to: `s:${other}`});
      }
      if (successors.hidden) {
        items.push({key: "s:more", width: 232, height: 34});
        links.push({from: center, to: "s:more"});
      }
      const first = new Set(items.filter((item) => item.key.startsWith("p:")).map((item) => item.key));
      const last = new Set(items.filter((item) => item.key.startsWith("s:")).map((item) => item.key));
      const layout = layered(items, links, {
        first,
        last,
        maxPerColumn: 14,
        columnGap: 110,
        orientation: state.layoutDirection,
        maxPerRow: 6,
        verticalGap: 76,
        horizontalGap: 20,
      });
      const selected = state.selection || "";

      function draw(group) {
        const edgeLayer = svg("g", {class: "arch-flows"});
        const boxLayer = svg("g", {class: "arch-boxes"});
        group.append(edgeLayer, boxLayer);
        for (const link of links) {
          const a = layout.boxes.get(link.from);
          const b = layout.boxes.get(link.to);
          const {d} = bezier(a, b, layout.orientation);
          const other = link.from === center ? link.to : link.from;
          const otherIndex = Number(other.slice(2));
          const hot = selected === `node:${otherIndex}`;
          const isPatchEdge = Boolean(
            node(index).meta?.patchNode || (!Number.isNaN(otherIndex) && node(otherIndex)?.meta?.patchNode)
          );
          const attributes = {
            class: `arch-flow${isPatchEdge ? " is-patch-edge" : ""}${hot ? " is-hot" : ""}`,
            "stroke-width": 1.6,
            "marker-end": hot ? "url(#arch-arrow-hot)" : "url(#arch-arrow)",
          };
          if (Number.isNaN(otherIndex)) edgeLayer.append(svg("path", {d, ...attributes}));
          else drawGraphRelation(edgeLayer, d, `node:${link.from.slice(2)}`, `node:${link.to.slice(2)}`, attributes);
        }
        for (const item of items) {
          const box = layout.boxes.get(item.key);
          if (item.key.endsWith(":more")) {
            const side = item.key.startsWith("p:") ? predecessors : successors;
            drawBox(boxLayer, box, {
              key: `node:${index}`,
              kind: "more",
              title: `+${side.hidden} more ${item.key.startsWith("p:") ? "inputs" : "outputs"}`,
              subtitle: "listed in the details panel",
              label: "More relations",
            });
            continue;
          }
          const other = Number(item.key.slice(2));
          const key = `node:${other}`;
          drawBox(boxLayer, box, {
            key,
            kind: `node kind-${node(other).kind}${item.key.startsWith("c:") ? " is-center" : ""}`,
            title: nodeTitle(other),
            subtitle: nodeSubtitle(other),
            selected: selected === key,
            label: `${nodeTitle(other)}, ${KIND_LABELS[node(other).kind]}`,
            node: other,
          });
          state.tips.set(key, () => nodeTip(other, `${KIND_LABELS[node(other).kind]} | ${nodeSubtitle(other)}`));
        }
      }

      return {
        draw,
        title: node(index).label,
        subtitle: `${KIND_LABELS[node(index).kind]} ${addressInfo(index).text}: ${predecessors.total} inputs and ${successors.total} outputs in the derived relation graph. Double-click a neighbor to move to it.`,
        legend: [
          ["swatch kind-function", "Function"],
          ["swatch kind-map", "Map"],
          ["swatch kind-signal", "Signal"],
          ["swatch kind-register", "Peripheral register"],
          ["swatch kind-ram", "Unreviewed address"],
        ],
      };
    }

    function chainScene(chainId) {
      const chainIndex = state.model.chainById.get(chainId);
      const chain = state.model.raw.chains[chainIndex];
      const nodes = new Set([chain.output]);
      chain.steps.forEach((step) => {
        nodes.add(step.from);
        nodes.add(step.to);
      });
      const items = [...nodes].map((index) => ({
        key: String(index), width: 224, height: nodeHeight(index, 224, 52, index === chain.output ? 46 : 36),
      }));
      const links = chain.steps.map((step, position) => ({from: String(step.from), to: String(step.to), step, position}));
      const layout = layered(items, links, {
        maxPerColumn: 7,
        columnGap: 104,
        rowGap: 20,
        orientation: state.layoutDirection,
        maxPerRow: 7,
        verticalGap: 48,
        horizontalGap: 18,
      });
      const selected = state.selection || "";
      const path = state.chainPath;

      function draw(group) {
        const edgeLayer = svg("g", {class: "arch-flows"});
        const labelLayer = svg("g", {class: "arch-edge-labels"});
        const boxLayer = svg("g", {class: "arch-boxes"});
        group.append(edgeLayer, labelLayer, boxLayer);
        const occupied = [...layout.boxes.values()];
        for (const link of links) {
          const a = layout.boxes.get(link.from);
          const b = layout.boxes.get(link.to);
          const {d, mid} = bezier(a, b, layout.orientation);
          const key = `step:${chainIndex}:${link.position}`;
          const onPath = path?.steps.has(link.position);
          const classes = ["arch-flow", `sign-${link.step.sign}`];
          if (link.step.support !== "graph") classes.push("is-spec");
          if (selected === key) classes.push("is-selected");
          if (onPath) classes.push("is-chain-path");
          else if (path) classes.push("is-dimmed");
          edgeLayer.append(relationHit(d, key, `Step ${link.position + 1}: ${node(link.step.from).label} -> ${node(link.step.to).label}`));
          const line = svg("path", {d, class: classes.join(" "), "stroke-width": 2, "marker-end": `url(#arch-arrow-${link.step.sign})`});
          edgeLayer.append(line);
          state.flowHoverIndex.push({line, key, ends:[`node:${link.step.from}`, `node:${link.step.to}`]});
          const text = `${link.step.effect} ${SIGN_GLYPHS[link.step.sign]}`;
          const width = Math.ceil(labelWidths["arch-edge-text"](text)) + 14;
          const area = {x: mid[0] - width / 2, y: mid[1] - 9, w: width, h: 18};
          const collision = occupied.some((box) => area.x < box.x + box.w + 3
            && area.x + area.w + 3 > box.x && area.y < box.y + box.h + 3 && area.y + area.h + 3 > box.y);
          if (!collision) {
            occupied.push(area);
            const label = svg("g", {class: `arch-edge-label sign-${link.step.sign}${path && !onPath ? " is-off-path" : ""}`,
              transform: `translate(${area.x.toFixed(1)},${area.y.toFixed(1)})`, "data-key": key});
            label.append(svg("rect", {width, height: area.h, rx: 4}));
            label.append(svg("text", {class: "arch-edge-text", x: width / 2, y: 12.5, "text-anchor": "middle"}, text));
            labelLayer.append(label);
          }
          state.tips.set(key, () => [`Step ${link.position + 1} · ${node(link.step.from).label} -> ${node(link.step.to).label}`,
            [link.step.effect + " " + SIGN_GLYPHS[link.step.sign], chainSupport(link.step), link.step.note].filter(Boolean).join(" · ")]);
        }
        for (const item of items) {
          const index = Number(item.key);
          const key = `node:${index}`;
          const impact = chain.impact[String(index)];
          const isOutput = index === chain.output;
          drawBox(boxLayer, layout.boxes.get(item.key), {
            key,
            kind: `node kind-${node(index).kind}${isOutput ? " is-output" : ""}${path?.nodes.has(index) ? " is-chain-path" : ""}`,
            title: nodeTitle(index),
            subtitle: nodeSubtitle(index),
            selected: selected === key,
            dimmed: Boolean(path) && !path.nodes.has(index),
            badge: isOutput ? {text: "OUT", sign: "output"} : {text: SIGN_GLYPHS[impact?.sign || "none"], sign: impact?.sign || "none"},
            label: `${nodeTitle(index)}${isOutput ? ", chain output" : impact ? `, ${impact.sign} effect on ${chain.quantity}` : ", no established sign"}`,
            node: index,
          });
          state.tips.set(key, () => nodeTip(index, isOutput ? `Output: ${chain.quantity}` : impact ? `Increase ${SIGN_PHRASES[impact.sign]} ${chain.quantity}` : "Delivery after the output"));
        }
      }

      const graphSteps = chain.steps.filter((step) => step.support === "graph").length;
      const specSteps = chain.steps.filter((step) => step.support === "specification").length;
      const claimSteps = chain.steps.length - graphSteps - specSteps;
      return {
        draw,
        title: chain.name,
        subtitle: `${chain.steps.length} steps to ${node(chain.output).label} (${chain.quantity}); ${graphSteps} graph-connected, ${specSteps} specification-bound, ${claimSteps} declared. `
          + "Node signs describe their effect on the chain output.",
        legend: [
          ["sign sign-positive", "An increase raises the output"],
          ["sign sign-negative", "An increase lowers the output"],
          ["sign sign-none", "No established sign: selection, gate, index, or closed loop"],
          ["sign sign-mixed", "Paths with different signs"],
          ["line is-dashed", "Step without a visible graph relation"],
          ["swatch is-editable", "Table published in the editor definition of this ROM"],
        ],
      };
    }

    function traceTargets(direction) {
      const targets = new Map();
      for (const endpoint of state.model.raw.endpoints) {
        const matches = direction === "down"
          ? endpoint.direction !== "input"
          : endpoint.direction !== "output";
        if (!matches) continue;
        const members = endpoint.registers.length ? endpoint.registers : endpoint.functions;
        for (const member of [...members, ...endpoint.functions]) pushTo(targets, member, endpoint);
      }
      return targets;
    }

    function trace(index, direction) {
      const adjacency = direction === "down" ? state.model.outFlow : state.model.inFlow;
      const targets = traceTargets(direction);
      const relays = state.model.relays;
      const parent = new Map([[index, null]]);
      const distance = new Map([[index, 0]]);
      const reached = new Map();
      const queue = [index];
      while (queue.length) {
        const current = queue.shift();
        const depth = distance.get(current);
        for (const endpoint of targets.get(current) || []) {
          if (!reached.has(endpoint.id)) reached.set(endpoint.id, {endpoint, node: current, depth});
        }
        if (depth >= TRACE_DEPTH || (current !== index && !relays[current])) continue;
        for (const entry of adjacency[current]) {
          if (distance.has(entry.node)) continue;
          distance.set(entry.node, depth + 1);
          parent.set(entry.node, current);
          queue.push(entry.node);
        }
      }
      const paths = [...reached.values()].sort((left, right) => left.depth - right.depth).map((hit) => {
        const path = [];
        for (let cursor = hit.node; cursor !== null; cursor = parent.get(cursor)) path.push(cursor);
        return {...hit, path: direction === "down" ? path.reverse() : path};
      });
      return {paths, visited: distance.size};
    }

    function traceScene(index, direction) {
      const {result, nodes, endpointKeys, links} = traceGraphFor(index, direction);
      const items = [
        ...[...nodes].map((item) => ({key: String(item), width: 232, height: nodeHeight(item, 232, 46)})),
        ...endpointKeys.map((key) => ({key, width: 196, height: 42})),
      ];
      const endpointSet = new Set(endpointKeys);
      const layout = layered(items, links, {
        first: direction === "up" ? endpointSet : new Set(),
        last: direction === "down" ? endpointSet : new Set(),
        maxPerColumn: 10,
        columnGap: 100,
        orientation: state.layoutDirection,
        maxPerRow: 7,
        verticalGap: 48,
        horizontalGap: 18,
      });
      const selected = state.selection || "";
      const path = state.graphPath;

      function draw(group) {
        const edgeLayer = svg("g", {class: "arch-flows"});
        const boxLayer = svg("g", {class: "arch-boxes"});
        group.append(edgeLayer, boxLayer);
        for (const link of links) {
          const a = layout.boxes.get(link.from);
          const b = layout.boxes.get(link.to);
          if (!a || !b) continue;
          const ends = [link.from, link.to].map((end) => end.startsWith("endpoint:") ? end : `node:${end}`);
          const onPath = Boolean(path?.edges.has(link.key));
          const edgeClasses = ["arch-flow"];
          if (onPath) edgeClasses.push("is-chain-path");
          else if (path) edgeClasses.push("is-dimmed");
          drawGraphRelation(edgeLayer, bezier(a, b, layout.orientation).d, ...ends,
            {class: edgeClasses.join(" "), "stroke-width": 1.8, "marker-end": onPath ? "url(#arch-arrow-hot)" : "url(#arch-arrow)"});
        }
        for (const item of items) {
          const box = layout.boxes.get(item.key);
          const onPath = Boolean(path?.nodes.has(item.key));
          if (item.key.startsWith("endpoint:")) {
            const endpoint = state.model.endpointById.get(item.key.slice(9));
            drawBox(boxLayer, box, {
              key: item.key,
              kind: `endpoint-${endpoint.direction}${onPath ? " is-chain-path" : ""}`,
              title: endpoint.name,
              subtitle: endpoint.peripheral,
              selected: selected === item.key,
              dimmed: Boolean(path && !onPath),
              label: endpoint.name,
            });
            state.tips.set(item.key, () => [endpoint.name, firstSentence(endpoint.summary)]);
            continue;
          }
          const other = Number(item.key);
          const key = `node:${other}`;
          drawBox(boxLayer, box, {
            key,
            kind: `node kind-${node(other).kind}${other === index ? " is-center" : ""}${onPath ? " is-chain-path" : ""}`,
            title: nodeTitle(other),
            subtitle: nodeSubtitle(other),
            selected: selected === key,
            dimmed: Boolean(path && !onPath),
            label: nodeTitle(other),
            node: other,
          });
          state.tips.set(key, () => nodeTip(other, nodeSubtitle(other)));
        }
      }

      const word = direction === "down" ? "actuator and link" : "sensor and input";
      return {
        draw,
        empty: result.paths.length ? null : `No derived relation path within ${TRACE_DEPTH} steps reaches a ${word} endpoint.`,
        title: `${direction === "down" ? "Trace to actuators" : "Trace from sensors"}: ${node(index).label}`,
        subtitle: `Shortest derived relation paths to ${result.paths.length} ${word} endpoints (${result.visited} nodes reachable within ${TRACE_DEPTH} steps). `
          + "Relations come from declared links, L0 calls, and L0 accesses and carry no sign; calculation signs come from declared steps.",
        legend: [
          ["swatch kind-function", "Function"],
          ["swatch kind-map", "Map"],
          ["swatch kind-signal", "Signal"],
          ["swatch endpoint-output", "Peripheral endpoint"],
        ],
        table: (container) => renderTraceTable(container, result, direction),
      };
    }

    function scene() {
      const route = state.route;
      if (route.type === "block") return blockScene(route.id, route.cluster || null);
      if (route.type === "chain") return chainScene(route.id);
      if (route.type === "node") return nodeScene(route.node);
      if (route.type === "trace") return traceScene(route.node, route.direction);
      return systemScene();
    }

    function drawBox(parent, box, options) {
      if (!box) return;
      const {key, kind, title, subtitle, selected, related, dimmed, badge, chips = [], label, meter} = options;
      state.boxes.set(key, {box, selected, dimmed});
      const index = options.node;
      const item = index === undefined ? null : node(index);
      const provenance = state.model.patchOrigins[index];
      const marked = index !== undefined && editable(index);
      const classes = ["arch-box", ...String(kind).split(" ")];
      if (item && TENTATIVE_LEVELS.has(item.confidence)) classes.push(`level-${item.confidence}`);
      // A block diagram draws its functions without node boxes and passes the level.
      const level = item ? item.confidence : options.level;
      if (state.levels && (item || "level" in options)) classes.push(`tint-${LEVEL_TINTS.has(level) ? level : "none"}`);
      if (marked) classes.push("is-editable");
      if (selected) classes.push("is-selected");
      if (related) classes.push("is-related");
      if (dimmed) classes.push("is-dimmed");
      const group = svg("g", {
        class: classes.join(" "),
        transform: `translate(${box.x.toFixed(1)},${box.y.toFixed(1)})`,
        "data-key": key,
        "data-patch-provenance": provenance?.kind,
        tabindex: 0,
        role: "button",
        "aria-label": [label || [title, subtitle].filter(Boolean).join(", "), provenance?.label].filter(Boolean).join(", "),
      });
      const radius = String(kind).startsWith("endpoint") ? 8 : 5;
      group.append(svg("rect", {class: "arch-box-frame", width: box.w, height: box.h, rx: radius}));
      group.append(svg("rect", {class: "arch-box-bar", width: 4, height: 14, x: 5, y: 9, rx: 2}));
      const reserve = badge ? (badge.text === "OUT" ? 46 : 36) : BOX_TEXT_RIGHT;
      const titleWidth = box.w - BOX_TEXT_LEFT - reserve;
      const measureTitle = labelWidths["arch-box-title"];
      const lines = item || options.wrap ? wrapSvgLabel(title, titleWidth, measureTitle)
        : [fitSvgLabel(title, titleWidth, measureTitle)];
      const offset = (lines.length - 1) * lineHeight;
      const titleText = svg("text", {class: "arch-box-title", x: BOX_TEXT_LEFT, y: 19});
      lines.forEach((line, position) => {
        titleText.append(svg("tspan", {x: BOX_TEXT_LEFT, y: 19 + position * lineHeight}, line));
      });
      group.append(titleText);
      const tag = item ? (marked ? "editor" : KIND_SHORT[item.kind]) : "";
      const patchTag = provenance ? (tag ? " · " : "") + provenance.tag : "";
      const fullTag = tag + patchTag;
      const tagWidth = fullTag ? Math.ceil(labelWidths["arch-box-tag"](fullTag)) + 10 : 0;
      const subtitleY = 35 + offset;
      if (fullTag) {
        const text = svg("text", {class: "arch-box-tag", x: box.w - BOX_TEXT_RIGHT, y: subtitleY, "text-anchor": "end"}, tag);
        if (patchTag) text.append(svg("tspan", {class: "arch-patch-tag"}, patchTag));
        group.append(text);
      }
      if (subtitle) {
        const room = box.w - BOX_TEXT_LEFT - BOX_TEXT_RIGHT - tagWidth;
        group.append(svg("text", {class: "arch-box-sub", x: BOX_TEXT_LEFT, y: subtitleY},
          fitSvgLabel(subtitle, room, labelWidths["arch-box-sub"])));
      }
      if (badge) {
        const width = reserve - 10;
        const badgeGroup = svg("g", {class: `arch-badge sign-${badge.sign}`, transform: `translate(${box.w - width - 6},6)`});
        badgeGroup.append(svg("rect", {width, height: 18, rx: 4}));
        badgeGroup.append(svg("text", {class: "arch-badge-label", x: width / 2, y: 13.5, "text-anchor": "middle"}, badge.text));
        group.append(badgeGroup);
      }
      if (meter) {
        const width = box.w - 22;
        group.append(svg("rect", {class: "arch-meter-track", x: 14, y: box.h - 7, width, height: 3, rx: 1.5}));
        if (meter.fraction > 0) {
          group.append(svg("rect", {class: "arch-meter-fill", x: 14, y: box.h - 7, width: Math.max(2, width * meter.fraction), height: 3, rx: 1.5}));
        }
      }
      chips.forEach((chip, position) => {
        const y = 44 + offset + position * 15;
        const chipOrigin = chip.key.startsWith("node:") ? state.model.patchOrigins[Number(chip.key.slice(5))] : null;
        const chipGroup = svg("g", {class: `arch-chip kind-${chip.kind}${chip.editable ? " is-editable" : ""}`, "data-key": chip.key,
          "data-patch-provenance": chipOrigin?.kind, transform: `translate(14,${y})`});
        chipGroup.append(svg("rect", {class: "arch-chip-dot", width: 7, height: 7, y: 2, rx: 1.5}));
        const badgeReserve = chip.editable ? 34 : 0;
        chipGroup.append(svg("text", {class: "arch-chip-label", x: 12, y: 9.5},
          fitSvgLabel(chip.text, box.w - BOX_TEXT_LEFT - 12 - BOX_TEXT_RIGHT - badgeReserve, labelWidths["arch-chip-label"])));
        if (chip.editable) {
          chipGroup.append(svg("text", {class: "arch-chip-badge", x: box.w - BOX_TEXT_LEFT - BOX_TEXT_RIGHT, y: 9.5, "text-anchor": "end"}, "editor"));
        }
        group.append(chipGroup);
      });
      parent.append(group);
    }

    function defs() {
      const root = svg("defs");
      for (const [id, className] of [
        ["arch-arrow", "arrow"],
        ["arch-arrow-hot", "arrow is-hot"],
        ["arch-arrow-positive", "arrow sign-positive"],
        ["arch-arrow-negative", "arrow sign-negative"],
        ["arch-arrow-none", "arrow sign-none"],
      ]) {
        const marker = svg("marker", {
          id,
          viewBox: "0 0 10 10",
          refX: 9,
          refY: 5,
          markerWidth: 7,
          markerHeight: 7,
          markerUnits: "userSpaceOnUse",
          orient: "auto-start-reverse",
        });
        marker.append(svg("path", {d: "M0,0 L10,5 L0,10 z", class: `arch-${className}`}));
        root.append(marker);
      }
      return root;
    }

    function renderLegend(entries) {
      elements.legend.replaceChildren();
      const levels = state.levels
        ? [...LEVEL_TINTS].map((level) => [`swatch tint-${level}`, `${level} level`]).concat([["swatch tint-none", "no level"]])
        : [];
      const patch = [];
      if (elements.canvas.querySelector('[data-patch-provenance="hook"]')) {
        patch.push(["patch-hook", "Patch hook point"]);
      }
      if (elements.canvas.querySelector('[data-patch-provenance="injected"]')) {
        patch.push(["patch-injected", "Injected patch object (code, data, bank copy, param, DID)"]);
      }
      if (elements.canvas.querySelector('[data-patch-provenance="reference"]')) {
        patch.push(["patch-reference", "Stock node referenced by patch source"]);
      }
      for (const [className, text] of [...(entries || []), ...levels, ...patch]) {
        const mark = html("span", {className: `arch-legend-mark ${className}`, "aria-hidden": "true"});
        const sign = className.match(/^sign sign-(\w+)$/);
        if (sign) mark.textContent = SIGN_GLYPHS[sign[1]] || "";
        if (className === "patch-hook") mark.textContent = "HOOK";
        if (className === "patch-injected") mark.textContent = "INJ";
        if (className === "patch-reference") mark.textContent = "REF";
        elements.legend.append(html("span", {className: "arch-legend-item"}, mark, text));
      }
    }

    function renderBlockInventory(members) {
      const container = elements.inventory;
      const block = state.model.blockById.get(state.route.id);
      if (state.inventory?.block !== block || state.inventory.rom !== state.rom.id) {
        state.inventory = {block, rom: state.rom.id, buttons: []};
        container.replaceChildren();
        if (!members.length) {
          container.append(html("p", {className: "arch-inventory-message", text: emptyBlockMessage()}));
          return;
        }
        const filter = html("input", {type:"search", autocomplete:"off", spellcheck:"false", placeholder:"Filter block members", "aria-label":"Filter block members"});
        const total = html("output", {className:"inventory-count", "aria-live":"polite"});
        const body = html("tbody");
        const missing = html("p", {className:"arch-inventory-message", role:"status", hidden:true, text:"No members match the filter."});
        const head = html("tr");
        const scroll = html("div", {className:"arch-inventory-table", tabindex:"0", "aria-label":"Block inventory table"},
          html("table", {"aria-label":block.name + " members"}, html("thead", {}, head), body));
        const rows = members.map((index) => {
          const item = node(index);
          const origin = state.model.patchOrigins[index] || null;
          const isEd = editable(index);
          const level = item.confidence || "";
          const values = [nodeTitle(index), KIND_LABELS[item.kind], addressInfo(index).reference, shapeDimension(item.meta?.shape), item.units, level]
            .map((value) => String(value || ""));
          const searchText = [...values, origin?.tag || "", origin?.label || "", isEd ? "editor" : ""].join(" ").toLowerCase();
          return {
            key: "node:" + index,
            kind: item.kind,
            origin,
            isEd,
            level,
            searchText,
            values,
          };
        });
        let sortColumn = 0;
        let direction = 1;
        let page = 0;
        const pageSize = 40;
        const pageStatus = html("span", {className:"mono inventory-count"});
        const previous = html("button", {type:"button", text:"Previous", onclick: () => changePage(page - 1)});
        const next = html("button", {type:"button", text:"Next", onclick: () => changePage(page + 1)});
        const pager = html("div", {className:"od-row inventory-pager"}, pageStatus, previous, next);
        const columns = ["Name", "Kind", "Address", "Shape", "Unit", "Evidence"];
        const headings = columns.map((label, index) => html("th", {scope:"col"}, html("button", {type:"button", text:label, onclick: () => {
          direction = sortColumn === index ? -direction : 1;
          sortColumn = index;
          changePage(0);
        }})));
        head.append(...headings);

        function changePage(position) {
          page = position;
          scroll.scrollTop = 0;
          renderRows();
        }

        function renderRows() {
          const query = filter.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
          const filtered = rows.filter(({searchText}) => query.every((term) => searchText.includes(term)))
            .sort((left, right) => direction * left.values[sortColumn].localeCompare(right.values[sortColumn], "en", {numeric:true}));
          const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
          page = Math.min(page, pages - 1);
          scroll.hidden = !filtered.length;
          missing.hidden = Boolean(filtered.length);
          pager.hidden = pages === 1;
          previous.disabled = page === 0;
          next.disabled = page >= pages - 1;
          const count = rows.length + (rows.length === 1 ? " member" : " members");
          total.textContent = query.length ? filtered.length + " / " + count : count;
          pageStatus.textContent = (page + 1) + " / " + pages;
          headings.forEach((heading, position) => {
            if (position === sortColumn) heading.setAttribute("aria-sort", direction > 0 ? "ascending" : "descending");
            else heading.removeAttribute("aria-sort");
          });
          state.inventory.buttons = [];
          body.replaceChildren(...filtered.slice(page * pageSize, (page + 1) * pageSize).map(({key, kind, origin, isEd, level, values}) => {
            const pills = [];
            if (isEd) pills.push(html("span", {className: "arch-inventory-pill is-editor", text: "editor"}));
            if (origin) {
              pills.push(html("span", {
                className: "arch-inventory-pill",
                "data-patch-provenance": origin.kind,
                title: origin.label,
                text: origin.tag,
              }));
            }
            const button = html("button", {
              type:"button", className:"arch-inventory-name", onclick: () => select(key),
              "aria-pressed": String(state.selection === key),
            }, html("span", {text: values[0]}), ...pills);
            const tint = state.levels ? `tint-${LEVEL_TINTS.has(level) ? level : "none"}` : "";
            const tr = html("tr", {className: tint},
              html("th", {scope:"row"}, button),
              ...values.slice(1).map((value, index) => html("td", {
                className: index === 0 ? "inventory-kind" : "mono",
                style: index === 0 && kind === "map" ? "--tone:var(--maps)" : index === 0 && kind === "axis" ? "--tone:var(--axes)" : null,
                text:value || "–",
              })));
            state.inventory.buttons.push({key, button, tr, level});
            return tr;
          }));
        }
        filter.addEventListener("input", () => changePage(0));
        container.append(html("div", {className:"inventory-tools"}, html("div", {className:"command-field"}, atlasIcon("search"), filter), total), scroll, missing, pager);
        renderRows();
      }
      for (const {key, button, tr, level} of state.inventory.buttons) {
        button.setAttribute("aria-pressed", String(state.selection === key));
        if (tr) {
          tr.className = state.levels ? `tint-${LEVEL_TINTS.has(level) ? level : "none"}` : "";
        }
      }
    }

    function render() {
      if (!state.active || !state.model) return;
      const canvas = elements.canvas;
      labelWidths = svgLabelMetrics(["arch-box-title", "arch-box-sub", "arch-box-tag", "arch-chip-label",
        "arch-badge-label", "arch-edge-text", "arch-column-label", "arch-column-sub", "arch-row-label", "arch-empty"]);
      lineHeight = parseFloat(getComputedStyle(canvas).getPropertyValue("--graph-line-height")) || 14;
      const current = scene();
      const diagram = Boolean(current.draw);
      canvas.closest(".arch-panel").dataset.scene = diagram ? state.route.type : "inventory";
      canvas.parentElement.hidden = !diagram;
      elements.inventory.hidden = diagram;
      elements.legend.hidden = !diagram;
      elements.levelsOption.hidden = !diagram;
      for (const control of [elements.zoomIn, elements.zoomOut, elements.fit]) control.disabled = !diagram;
      elements.title.textContent = current.title;
      elements.subtitle.textContent = !diagram && current.inventory.length
        ? "Bound maps and axes for this layout. Select a row to inspect its evidence."
        : current.subtitle;
      const mode = $("arch-mode-chip");
      mode.textContent = !diagram ? "Map-only" : state.route.type === "trace" || state.route.type === "node" ? "Unsigned relations"
        : state.route.type === "system" ? (state.coverage ? "Coverage on · " : "") + state.model.raw.layout
        : state.route.type === "chain" ? "Signed effects" : state.model.raw.layout;
      $("arch-step-drawer").hidden = !current.table;
      elements.table.replaceChildren();
      elements.table.hidden = !current.table;
      if (current.table) current.table(elements.table);
      if (!diagram) {
        canvas.replaceChildren();
        elements.zoomSelection.disabled = true;
        elements.minimap.hidden = true;
        state.viewport = null;
        state.minimap = null;
        renderBlockInventory(current.inventory);
        return;
      }
      state.inventory = null;
      const panel = canvas.closest(".arch-panel");
      const toolbar = panel.querySelector(".arch-toolbar");
      const heading = panel.querySelector(".arch-heading");
      panel.style.setProperty("--arch-toolbar-size", toolbar.offsetHeight + "px");
      const width = Math.max(1, Math.round(canvas.clientWidth));
      const height = Math.max(1, Math.round(canvas.clientHeight));
      const top = Math.min(height - 1, Math.max(0, Math.ceil(heading.getBoundingClientRect().bottom - canvas.getBoundingClientRect().top)));
      state.diagramTop = top;
      canvas.setAttribute("viewBox", `0 0 ${width} ${height}`);
      state.tips.clear();
      state.flowHoverIndex = [];
      state.hoverKey = null;
      state.boxes = new Map();
      const description = svg("desc", {id: "arch-canvas-desc"}, current.subtitle);
      const viewport = svg("g", {class: "arch-viewport"});
      const definitions = defs();
      const clip = svg("clipPath", {id:"arch-diagram-clip"});
      clip.append(svg("rect", {x:0, y:top, width, height:Math.max(1, height - top)}));
      definitions.append(clip);
      const drawable = svg("g", {"clip-path":"url(#arch-diagram-clip)"});
      drawable.append(viewport);
      const graphFocus = canvas.contains(document.activeElement)
        ? document.activeElement.dataset.key : null;
      canvas.replaceChildren(description, definitions, drawable);
      current.draw(viewport);
      if (current.empty) {
        const lines = wrapSvgLabel(current.empty, Math.max(80, width - 56), labelWidths["arch-empty"]);
        lines.forEach((line, i) => viewport.append(svg("text", {x:0, y:24 + i * lineHeight, class:"arch-empty"}, line)));
      }
      state.viewport = viewport;
      state.bounds = viewport.getBBox();
      renderLegend(current.legend);
      if (state.restoredTransform) {
        state.transform = state.restoredTransform;
        state.restoredTransform = null;
        state.fitPending = false;
        applyTransform();
      } else if (state.fitPending) {
        state.fitPending = false;
        fit(true);
      } else {
        applyTransform();
      }
      renderMinimap();
      elements.zoomSelection.disabled = !selectionBox();
      if (graphFocus) canvas.querySelector(`[data-key="${CSS.escape(graphFocus)}"][tabindex]`)?.focus({preventScroll: true});
    }

    function scheduleRender() {
      if (!state.active || state.framePending) return;
      state.framePending = true;
      requestAnimationFrame(() => {
        state.framePending = false;
        render();
      });
    }

    // Pan and zoom.

    function applyTransform() {
      if (!state.viewport) return;
      const {x, y, k} = state.transform;
      state.viewport.setAttribute("transform", `translate(${x.toFixed(1)},${y.toFixed(1)}) scale(${k.toFixed(4)})`);
      updateMinimap();
      $("arch-zoom-readout").textContent = Math.round(k * 100) + "%";
      bridge.updateHash();
    }

    function selectionBox() {
      const key = state.selection;
      if (!key) return null;
      if (state.boxes.has(key)) return state.boxes.get(key).box;
      if (key.startsWith("flow:")) {
        const [from, to] = key.slice(5).split(">");
        const a = state.boxes.get("block:" + from)?.box;
        const b = state.boxes.get("block:" + to)?.box;
        return a && b ? enclosingBox(a, b) : null;
      }
      const context = chainContext();
      if (!context || !key.startsWith("step:")) return null;
      const anchor = chainAnchor(context.chain, context.index, key);
      if (!anchor) return null;
      const a = state.boxes.get("node:" + anchor.from)?.box;
      const b = state.boxes.get("node:" + anchor.to)?.box;
      return enclosingBox(a, b);
    }

    function centerOn(box, k) {
      const rect = elements.canvas.getBoundingClientRect();
      state.transform = {k, x: rect.width / 2 - (box.x + box.w / 2) * k, y: (rect.height + state.diagramTop) / 2 - (box.y + box.h / 2) * k};
      applyTransform();
    }

    // Natural size, or smaller when the box does not fit.
    function zoomTo(box) {
      const rect = elements.canvas.getBoundingClientRect();
      const margin = rect.width < 560 ? 12 : 28;
      centerOn(box, clamp(Math.min(1, (rect.width - 2 * margin) / box.w, (rect.height - state.diagramTop - 2 * margin) / box.h), 0.12, 3.2));
    }

    // Minimap: the boxes of the scene and the visible rectangle. It hides
    // while the whole scene is in view.
    function renderMinimap() {
      const {x, y, width, height} = state.bounds;
      const scale = Math.min(MINIMAP_WIDTH / Math.max(1, width), MINIMAP_HEIGHT / Math.max(1, height));
      const w = Math.max(24, Math.round(width * scale));
      const h = Math.max(16, Math.round(height * scale));
      const root = svg("svg", {width: w, height: h, viewBox: `0 0 ${w} ${h}`, "aria-hidden": "true", focusable: "false"});
      for (const {box, selected, dimmed} of state.boxes.values()) {
        root.append(svg("rect", {
          x: ((box.x - x) * scale).toFixed(1),
          y: ((box.y - y) * scale).toFixed(1),
          width: Math.max(1, box.w * scale).toFixed(1),
          height: Math.max(1, box.h * scale).toFixed(1),
          class: `arch-minimap-box${selected ? " is-selected" : dimmed ? " is-dimmed" : ""}`,
        }));
      }
      state.minimap = {scale, view: svg("rect", {class: "arch-minimap-view"}), root};
      root.append(state.minimap.view);
      elements.minimap.replaceChildren(root);
      updateMinimap();
    }

    function updateMinimap() {
      const minimap = state.minimap;
      if (!minimap) return;
      const rect = elements.canvas.getBoundingClientRect();
      const {x, y, k} = state.transform;
      const bounds = state.bounds;
      const left = x + bounds.x * k;
      const top = y + bounds.y * k;
      const visibleTop = state.diagramTop || 0;
      elements.minimap.hidden = !state.boxes.size || (left >= -1 && top >= visibleTop - 1
        && left + bounds.width * k <= rect.width + 1 && top + bounds.height * k <= rect.height + 1);
      minimap.view.setAttribute("x", (-left / k * minimap.scale).toFixed(1));
      minimap.view.setAttribute("y", ((visibleTop - top) / k * minimap.scale).toFixed(1));
      minimap.view.setAttribute("width", (rect.width / k * minimap.scale).toFixed(1));
      minimap.view.setAttribute("height", ((rect.height - visibleTop) / k * minimap.scale).toFixed(1));
    }

    function minimapMove(event) {
      const bounds = state.minimap.root.getBoundingClientRect();
      const cx = state.bounds.x + (event.clientX - bounds.left) / state.minimap.scale;
      const cy = state.bounds.y + (event.clientY - bounds.top) / state.minimap.scale;
      centerOn({x: cx, y: cy, w: 0, h: 0}, state.transform.k);
    }

    function fit(initial = false) {
      if (!state.viewport) return;
      const rect = elements.canvas.getBoundingClientRect();
      const width = Math.max(1, rect.width);
      const height = Math.max(1, rect.height);
      const margin = width < 560 ? 12 : 28;
      const bounds = state.bounds;
      const top = state.diagramTop + (width < 560 ? 12 : 20);
      const fitScale = Math.min(
        (width - 2 * margin) / Math.max(1, bounds.width),
        Math.max(100, height - top - 54) / Math.max(1, bounds.height),
      );
      const route = state.route;
      const detail = route.type !== "system";
      const anchor = state.boxes.get(`node:${route.node}`)?.box;
      // Keep moderately sized diagrams in view. Start much larger diagrams
      // at a readable scale, with a node visible on the input side.
      const readable = initial && detail && fitScale < (anchor || route.type === "chain" ? READABLE_SCALE : MIN_DETAIL_FIT);
      const k = readable ? READABLE_SCALE : clamp(fitScale, 0.12, detail ? MAX_DETAIL_FIT : 1.15);
      state.transform = {
        k,
        x: Math.max(margin, (width - bounds.width * k) / 2) - bounds.x * k,
        y: (detail ? Math.max(top, top + (height - top - 56 - bounds.height * k) / 2) : top) - bounds.y * k,
      };
      if (readable) {
        const {x, y} = state.transform;
        const visible = (box) => x + box.x * k >= 0 && y + box.y * k >= state.diagramTop
          && x + (box.x + box.w) * k <= width && y + (box.y + box.h) * k <= height;
        if (anchor && !visible(anchor)) {
          centerOn(anchor, k);
          return;
        }
        const boxes = [...state.boxes.values()].map(({box}) => box);
        if (boxes.length && !boxes.some(visible)) {
          const score = (box) => Math.hypot(x + box.x * k - margin, y + box.y * k - margin);
          const first = boxes.reduce((best, box) => score(box) < score(best) ? box : best);
          centerOn(first, k);
          return;
        }
      }
      applyTransform();
    }

    function zoomAt(factor, clientX, clientY) {
      const rect = elements.canvas.getBoundingClientRect();
      const cx = clientX === undefined ? rect.width / 2 : clientX - rect.left;
      const cy = clientY === undefined ? rect.height / 2 : clientY - rect.top;
      const current = state.transform;
      const k = clamp(current.k * factor, 0.12, 3.2);
      const ratio = k / current.k;
      state.transform = {k, x: cx - (cx - current.x) * ratio, y: cy - (cy - current.y) * ratio};
      applyTransform();
    }

    function panBy(dx, dy) {
      state.transform = {...state.transform, x: state.transform.x + dx, y: state.transform.y + dy};
      applyTransform();
    }

    // Tooltip.

    function showTip(key, event) {
      const make = state.tips.get(key);
      if (!make) {
        hideTip();
        return;
      }
      const [title, detail] = make();
      elements.tooltip.replaceChildren(html("strong", {text: title}), html("span", {text: detail || ""}));
      placeAtlasTooltip(elements.tooltip, event);
    }

    function hideTip() {
      elements.tooltip.hidden = true;
    }

    // Activation.

    function activateKey(key, open = false) {
      if (!key) return;
      const [type, ...rest] = key.split(":");
      const value = rest.join(":");
      if (state.route.type === "chain" && (type === "node" || type === "step")) {
        if (open) showChainItem(key);
        else select(key);
        return;
      }
      if (type === "cluster") {
        const [blockId, clusterId] = value.split("/");
        if (open || state.selection === key) {
          navigate({type: "block", id: blockId, cluster: clusterId}, key);
        } else {
          select(key);
        }
        return;
      }
      if (type === "block") {
        if (open || state.selection === key) {
          navigate({type: "block", id: value}, key);
        } else {
          select(key);
        }
        return;
      }
      if (type === "node") {
        const index = Number(value);
        if (open || state.selection === key) navigate({type: "node", node: index}, key);
        else select(key);
        return;
      }
      if (type === "endpoint" || type === "flow" || type === "step" || type === "edge" || type === "relation" || type === "ext" || type === "chain") {
        select(key);
      }
    }

    function eventKey(event) {
      const target = event.target.closest?.("[data-key]");
      return target ? target.dataset.key : null;
    }

    elements.canvas.addEventListener("pointerdown", (event) => {
      state.pointers.set(event.pointerId, {x: event.clientX, y: event.clientY});
      if (state.pointers.size === 2) {
        const [first, second] = [...state.pointers.values()];
        state.pinch = {distance: Math.hypot(first.x - second.x, first.y - second.y) || 1};
        state.drag = null;
        return;
      }
      state.drag = {
        pointerId: event.pointerId,
        x: event.clientX,
        y: event.clientY,
        moved: false,
        key: eventKey(event),
      };
      elements.canvas.setPointerCapture(event.pointerId);
    });

    elements.canvas.addEventListener("pointermove", (event) => {
      if (state.pointers.has(event.pointerId)) {
        state.pointers.set(event.pointerId, {x: event.clientX, y: event.clientY});
      }
      if (state.pinch && state.pointers.size === 2) {
        const [first, second] = [...state.pointers.values()];
        const distance = Math.hypot(first.x - second.x, first.y - second.y) || 1;
        zoomAt(distance / state.pinch.distance, (first.x + second.x) / 2, (first.y + second.y) / 2);
        state.pinch.distance = distance;
        return;
      }
      const drag = state.drag;
      if (drag && drag.pointerId === event.pointerId) {
        const dx = event.clientX - drag.x;
        const dy = event.clientY - drag.y;
        if (!drag.moved && Math.hypot(dx, dy) > 4) {
          drag.moved = true;
          elements.canvas.classList.add("is-dragging");
          hideTip();
        }
        if (drag.moved) {
          panBy(dx, dy);
          drag.x = event.clientX;
          drag.y = event.clientY;
        }
        return;
      }
      const key = eventKey(event);
      const fullName = event.target.closest("[data-full-label]")?.dataset.fullLabel;
      highlightPath(key);
      if (fullName) showAtlasLabel(fullName, event);
      else if (key) showTip(key, event);
      else hideTip();
    });

    function endPointer(event) {
      state.pointers.delete(event.pointerId);
      if (state.pointers.size < 2) state.pinch = null;
      const drag = state.drag;
      if (!drag || drag.pointerId !== event.pointerId) return;
      state.drag = null;
      elements.canvas.classList.remove("is-dragging");
      if (elements.canvas.hasPointerCapture(event.pointerId)) {
        elements.canvas.releasePointerCapture(event.pointerId);
      }
      if (!drag.moved && event.type === "pointerup") {
        if (drag.key) activateKey(drag.key);
        else if (state.selection) select(null);
      }
    }

    elements.canvas.addEventListener("pointerup", endPointer);
    elements.canvas.addEventListener("pointercancel", endPointer);
    function highlightPath(key) {
      if (key === state.hoverKey) return;
      state.hoverKey = key;
      const touched = new Set(key ? [key] : []);
      for (const {line, key: edge, ends} of state.flowHoverIndex) {
        const active = Boolean(key) && (edge === key || ends.includes(key));
        if (active) ends.forEach((end) => touched.add(end));
        line.classList.toggle("is-hover-related", active);
        line.classList.toggle("is-hover-muted", Boolean(key) && !active && !line.classList.contains("is-chain-path"));
      }
      for (const box of elements.canvas.querySelectorAll(".arch-box[data-key]")) {
        box.classList.toggle("is-hover-related", Boolean(key) && touched.has(box.dataset.key));
      }
    }
    elements.canvas.addEventListener("pointerleave", () => {
      highlightPath(null);
      hideTip();
    });
    elements.canvas.addEventListener("focusin", (event) => highlightPath(eventKey(event)));
    elements.canvas.addEventListener("focusout", () => highlightPath(null));
    elements.canvas.addEventListener("dblclick", (event) => {
      const key = eventKey(event);
      if (key) activateKey(key, true);
    });
    elements.canvas.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      const key = eventKey(event);
      if (!key) return;
      event.preventDefault();
      activateKey(key, state.selection === key);
    });
    elements.canvas.addEventListener("wheel", (event) => {
      event.preventDefault();
      const scale = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 400 : 1;
      const dx = event.deltaX * scale;
      const dy = event.deltaY * scale;
      if (event.ctrlKey || event.metaKey) {
        zoomAt(Math.exp(-dy * 0.01), event.clientX, event.clientY);
      } else if (event.shiftKey) {
        panBy(-(dx || dy), 0);
      } else if (Math.abs(dx) > Math.abs(dy)) {
        panBy(-dx, 0);
      } else {
        zoomAt(Math.exp(-dy * 0.0016), event.clientX, event.clientY);
      }
    }, {passive: false});
    elements.canvas.addEventListener("gesturestart", (event) => {
      event.preventDefault();
      state.gesture = event.scale || 1;
    }, {passive: false});
    elements.canvas.addEventListener("gesturechange", (event) => {
      event.preventDefault();
      const scale = event.scale || 1;
      zoomAt(scale / (state.gesture || scale), event.clientX, event.clientY);
      state.gesture = scale;
    }, {passive: false});
    elements.canvas.addEventListener("gestureend", () => {
      state.gesture = null;
    });
    elements.zoomIn.addEventListener("click", () => zoomAt(1.25));
    elements.zoomOut.addEventListener("click", () => zoomAt(0.8));
    elements.fit.addEventListener("click", () => fit());
    elements.zoomSelection.addEventListener("click", () => {
      const box = selectionBox();
      if (box) zoomTo(box);
    });
    // + and - zoom, 0 fits; typing in a field keeps its keys.
    document.addEventListener("keydown", (event) => {
      if (!state.active || !state.viewport || event.defaultPrevented) return;
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.target.closest?.("input, textarea, select, [contenteditable]")) return;
      if (event.key === "+" || event.key === "=") zoomAt(1.25);
      else if (event.key === "-" || event.key === "_") zoomAt(0.8);
      else if (event.key === "0") fit();
      else return;
      event.preventDefault();
    });
    elements.minimap.addEventListener("pointerdown", (event) => {
      if (!state.minimap) return;
      event.preventDefault();
      elements.minimap.setPointerCapture(event.pointerId);
      state.minimapPointer = event.pointerId;
      minimapMove(event);
    });
    elements.minimap.addEventListener("pointermove", (event) => {
      if (state.minimapPointer === event.pointerId) minimapMove(event);
    });
    for (const type of ["pointerup", "pointercancel"]) {
      elements.minimap.addEventListener(type, (event) => {
        if (state.minimapPointer !== event.pointerId) return;
        state.minimapPointer = null;
        if (elements.minimap.hasPointerCapture(event.pointerId)) elements.minimap.releasePointerCapture(event.pointerId);
      });
    }
    elements.support.addEventListener("change", () => {
      state.support = elements.support.checked;
      scheduleRender();
      bridge.updateHash();
    });
    elements.externals.addEventListener("change", () => {
      state.showExternals = elements.externals.checked;
      state.fitPending = true;
      updateChainNavigation();
      renderFilters();
      scheduleRender();
      bridge.updateHash();
    });
    elements.clusters.addEventListener("change", () => {
      state.showClusters = elements.clusters.checked;
      state.blockRelations = null;
      if (!state.showClusters && state.route.type === "block" && state.route.cluster) {
        state.route = {type: "block", id: state.route.id};
      }
      state.fitPending = true;
      renderChrome();
      updateChainNavigation();
      renderFilters();
      renderDetails();
      scheduleRender();
      bridge.updateHash();
    });
    elements.flags.addEventListener("change", () => {
      state.showFlags = elements.flags.checked;
      state.blockRelations = null;
      state.fitPending = true;
      updateChainNavigation();
      renderFilters();
      scheduleRender();
      bridge.updateHash();
    });
    elements.bus.addEventListener("change", () => {
      state.showBus = elements.bus.checked;
      state.blockRelations = null;
      state.fitPending = true;
      updateChainNavigation();
      renderFilters();
      scheduleRender();
      bridge.updateHash();
    });
    elements.coverage.addEventListener("change", () => {
      state.coverage = elements.coverage.checked;
      scheduleRender();
      bridge.updateHash();
    });
    elements.levels.addEventListener("change", () => {
      state.levels = elements.levels.checked;
      scheduleRender();
      bridge.updateHash();
    });
    elements.flowLimit.addEventListener("input", () => {
      state.flowLimit = Number(elements.flowLimit.value) || DEFAULT_FLOW_LIMIT;
      elements.flowLimitValue.textContent = String(state.flowLimit);
      scheduleRender();
      bridge.updateHash();
    });

    // Search.

    function parseQueryAddress(text) {
      const match = text.trim().match(/^(?:(?:thunk_)?(?:fun|dat|lab)_|0x)?([0-9a-f]{3,8})$/i);
      return match ? match[1].toLowerCase().padStart(8, "0") : null;
    }

    function search(text) {
      const query = text.trim().toLowerCase();
      if (!query) return [];
      const results = [];
      const address = parseQueryAddress(query);
      const raw = state.model.raw;
      raw.blocks.forEach((block) => {
        const haystack = `${block.name} ${block.id} ${block.summary}`.toLowerCase();
        if (haystack.includes(query)) {
          results.push({score: block.name.toLowerCase().startsWith(query) ? 1 : 12, kind: "Block", label: block.name, detail: state.model.stageById.get(block.stage)?.name || "", key: `block:${block.id}`, route: {type: "block", id: block.id}});
        }
      });
      raw.chains.forEach((chain) => {
        const haystack = `${chain.name} ${chain.id} ${chain.quantity} ${chain.summary}`.toLowerCase();
        if (haystack.includes(query)) {
          results.push({score: 2, kind: "Chain", label: chain.name, detail: chain.quantity, key: `chain:${chain.id}`, route: {type: "chain", id: chain.id}});
        }
      });
      raw.endpoints.forEach((endpoint) => {
        const haystack = `${endpoint.name} ${endpoint.id} ${endpoint.peripheral} ${endpoint.summary}`.toLowerCase();
        if (haystack.includes(query)) {
          results.push({score: 6, kind: "Endpoint", label: endpoint.name, detail: endpoint.peripheral, key: `endpoint:${endpoint.id}`, route: {type: "system"}});
        }
      });
      if (address && state.binding.reverse.has(address)) {
        const index = state.binding.reverse.get(address);
        results.push({score: 0, kind: KIND_LABELS[node(index).kind], label: node(index).label, detail: `${state.rom.id} ${hex(Number.parseInt(address, 16))}`, key: `node:${index}`, route: {type: "node", node: index}});
      }
      state.model.searchText.forEach((textValue, index) => {
        const item = node(index);
        const names = [item.label, item.meta?.editor?.name || "", ...published(index).map((entry) => entry.name)];
        let score = null;
        if (address && item.addr === address) score = 0;
        else if (names.some((name) => name.toLowerCase().startsWith(query))) score = 4;
        else if (textValue.includes(query) || names.some((name) => name.toLowerCase().includes(query))) {
          score = 14 + KIND_ORDER.indexOf(item.kind);
        }
        if (score === null) return;
        if (item.kind === "map" || item.kind === "function") score -= 1;
        // An editor name that matched in place of the label leads the detail line.
        const matched = names.slice(1).find((name) => name && name !== item.label && name.toLowerCase().includes(query));
        const detail = matched ? `${matched} | ${nodeSubtitle(index)}` : nodeSubtitle(index);
        results.push({
          score,
          kind: KIND_LABELS[item.kind],
          label: item.label,
          detail,
          key: `node:${index}`,
          route: {type: "node", node: index},
          isPatch: Boolean(item.meta?.patchNode),
        });
      });
      results.sort((left, right) => left.score - right.score || left.label.localeCompare(right.label));
      const seen = new Set();
      return results.filter((result) => {
        if (seen.has(result.key)) return false;
        seen.add(result.key);
        return true;
      }).slice(0, 14).sort((left, right) => {
        const rank = (result) => {
          if (result.kind === "Block") return 0;
          if (result.kind === "Chain") return 1;
          if (result.isPatch) return 2;
          return 3;
        };
        return rank(left) - rank(right);
      });
    }

    function hideResults() {
      elements.results.hidden = true;
      elements.results.replaceChildren();
      elements.search.setAttribute("aria-expanded", "false");
      elements.search.removeAttribute("aria-activedescendant");
      state.results = [];
      state.resultIndex = -1;
    }

    function chooseResult(result) {
      if (!result) return;
      elements.search.value = "";
      if (result.key.startsWith("endpoint:")) navigate({type: "system"}, result.key);
      else navigate(result.route, result.key);
    }

    function renderResults() {
      elements.results.replaceChildren();
      let previousGroup;
      state.results.forEach((result, position) => {
        const group = result.kind === "Block" ? "Blocks" : result.kind === "Chain" ? "Calculation chains" : result.isPatch ? "Patches" : "Symbols & endpoints";
        if (group !== previousGroup) elements.results.append(html("div", {className:"result-group-label", role:"presentation", text: group}));
        previousGroup = group;
        const provenance = result.route.type === "node" ? state.model.patchOrigins[result.route.node] : null;
        const option = html("button", {
          type: "button",
          role: "option",
          "data-full-label": [result.label, result.detail, provenance?.label].filter(Boolean).join(" · "),
          tabindex: "-1",
          id: `arch-result-${position}`,
          className: `arch-result${position === state.resultIndex ? " is-active" : ""}`,
          "aria-selected": position === state.resultIndex ? "true" : "false",
          onmousedown: (event) => event.preventDefault(),
          onclick: () => chooseResult(result),
        },
        html("span", {className: "arch-result-kind"}, result.kind,
          provenance ? html("span", {className: "patch-result-label", text: provenance.tag}) : null),
        html("span", {className: "arch-result-label", text: result.label}),
        html("span", {className: "arch-result-detail", text: result.detail}));
        elements.results.append(option);
      });
      const hasQuery = Boolean(elements.search.value.trim());
      if (hasQuery && !state.results.length) elements.results.append(html("div", {className:"result-empty", role:"status",
        text:"No matching blocks, chains, symbols, or addresses."}));
      elements.results.hidden = !hasQuery;
      elements.search.setAttribute("aria-expanded", String(hasQuery));
      if (state.resultIndex >= 0) elements.search.setAttribute("aria-activedescendant", `arch-result-${state.resultIndex}`);
      else elements.search.removeAttribute("aria-activedescendant");
    }

    elements.search.addEventListener("input", () => {
      state.results = search(elements.search.value);
      state.resultIndex = state.results.length ? 0 : -1;
      renderResults();
    });
    elements.search.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        if (!state.results.length) return;
        event.preventDefault();
        const step = event.key === "ArrowDown" ? 1 : -1;
        state.resultIndex = (state.resultIndex + step + state.results.length) % state.results.length;
        renderResults();
      } else if (event.key === "Enter") {
        event.preventDefault();
        chooseResult(state.results[Math.max(0, state.resultIndex)]);
      } else if (event.key === "Escape") {
        hideResults();
      }
    });
    elements.search.addEventListener("blur", () => setTimeout(hideResults, 120));

    // Details.

    function section(title, ...content) {
      const items = content.flat().filter(Boolean);
      if (!items.length) return null;
      return html("section", {className: "arch-detail-section"}, html("h3", {text: title}), ...items);
    }

    function collapsible(title, ...content) {
      const items = content.flat().filter(Boolean);
      if (!items.length) return null;
      const summary = html("summary", {text: title});
      const element = html("details", {className: "arch-detail-section is-collapsible"}, summary, ...items);
      const key = title.replace(/ \(\d+\)$/, "");
      element.open = key === "Coverage by layout" || key === "Meaning bindings" || state.openSections.has(key);
      element.addEventListener("toggle", () => rememberSection(title.replace(/ \(\d+\)$/, ""), element.open));
      return element;
    }

    function shapeDimension(shape) {
      if (!shape) return "";
      if (shape.cols || shape.rows) return `${shape.cols || 1}x${shape.rows || 1}`;
      if (shape.points) return `${shape.points} points`;
      if (shape.count) return `${shape.count} elements`;
      return "";
    }

    function shapeStorage(shape) {
      if (!shape) return "";
      if (shape.storage) return shape.storage;
      if (!shape.width) return "";
      const sign = shape.signed === true ? " signed" : shape.signed === false ? " unsigned" : "";
      return `${shape.width}-bit${sign}`;
    }

    function editorSection(index) {
      const item = node(index);
      const editor = item.meta?.editor;
      const entries = published(index);
      if (!editor && !entries.length && item.kind !== "map" && item.kind !== "axis") return null;
      const tables = entries.filter((entry) => !entry.axisOf);
      const axes = entries.filter((entry) => entry.axisOf);
      return section("Editor",
        metaList([
          ["Name", editor?.name],
          ["Category", categoryText(editor?.category)],
          ["View", editor?.view],
          [`Status for ${state.rom.id}`, editorStatus(index)],
        ]),
        tables.length ? html("ul", {className: "arch-reach-list"}, ...tables.map((entry) => html("li", {},
          html("strong", {text: entry.name}), entry.category ? ` | ${categoryText(entry.category)}` : ""))) : null,
        axes.length ? html("ul", {className: "arch-reach-list"}, ...axes.map((entry) => html("li", {},
          html("strong", {text: entry.name}),
          ` axis of ${entry.axisOf.length} ${entry.axisOf.length === 1 ? "table" : "tables"}: ${entry.axisOf.slice(0, 4).join("; ")}${entry.axisOf.length > 4 ? "; ..." : ""}`))) : null);
    }

    function nodeButton(index, extra = "") {
      const item = node(index);
      return html("button", {
        type: "button",
        className: `arch-node-link kind-${item.kind}`,
        title: `${KIND_LABELS[item.kind]} ${addressInfo(index).text}`,
        onclick: () => navigate({type: "node", node: index}, `node:${index}`),
      }, html("span", {className: "arch-node-dot", "aria-hidden": "true"}), `${truncate(item.label, 64)}${extra}`);
    }

    function blockButton(blockId, extra = "") {
      return html("button", {
        type: "button",
        className: "arch-node-link kind-block",
        onclick: () => navigate({type: "block", id: blockId}, `block:${blockId}`),
      }, html("span", {className: "arch-node-dot", "aria-hidden": "true"}), `${blockName(blockId)}${extra}`);
    }

    function linkList(indices, limit = LIST_LIMIT, extra = () => "") {
      const list = html("div", {className: "arch-link-list"});
      indices.slice(0, limit).forEach((index) => list.append(nodeButton(index, extra(index))));
      if (indices.length > limit) {
        const more = html("button", {type: "button", className: "arch-more", text: `Show ${indices.length - limit} more`});
        more.addEventListener("click", () => {
          indices.slice(limit).forEach((index) => list.insertBefore(nodeButton(index, extra(index)), more));
          more.remove();
        });
        list.append(more);
      }
      return list;
    }

    function metaList(entries) {
      const list = html("dl", {className: "detail-meta"});
      for (const [label, value] of entries) {
        if (value === undefined || value === null || value === "") continue;
        list.append(html("dt", {text: label}), html("dd", {text: String(value)}));
      }
      return list.children.length ? list : null;
    }

    function actions(...buttons) {
      const items = buttons.filter(Boolean);
      return items.length ? html("div", {className: "arch-actions"}, ...items) : null;
    }

    function action(label, handler, primary = false) {
      return html("button", {type: "button", className: primary ? "is-primary" : "", text: label, onclick: handler});
    }

    function specList(specs) {
      if (!specs || !specs.length) return null;
      return html("ul", {className: "arch-spec-list"}, ...specs.map((spec) => html("li", {text: spec})));
    }

    function heading(eyebrow, title) {
      return html("div", {className: "details-heading"},
        html("div", {}, html("p", {className: "eyebrow", text: eyebrow}), html("h2", {text: title})),
        html("button", {type: "button", "aria-label": "Clear selection", text: "Clear", onclick: () => select(null)}));
    }

    function chainImpactSection(index) {
      const chains = [...(state.model.chainsByNode.get(index) || [])];
      if (!chains.length) return null;
      const items = chains.map((chainIndex) => {
        const chain = state.model.raw.chains[chainIndex];
        const impact = chain.impact[String(index)];
        let text;
        if (index === chain.output) text = `is the output: ${chain.quantity}.`;
        else if (impact) text = `an increase ${SIGN_PHRASES[impact.sign]} ${chain.quantity} (${impact.steps.length} steps).`;
        else text = `has no step path to the output ${node(chain.output).label}.`;
        return html("li", {className: impact ? `sign-${impact.sign}` : ""},
          html("button", {type: "button", className: "arch-inline-link", text: chain.name, onclick: () => navigate({type: "chain", id: chain.id}, `node:${index}`)}),
          impact ? html("span", {className: `arch-sign-pill sign-${impact.sign}`, text: SIGN_GLYPHS[impact.sign]}) : null,
          ` ${text}`);
      });
      return section("Calculation chains", html("ul", {className: "arch-impact-list"}, ...items));
    }

    function reachSection(index) {
      const result = trace(index, "down");
      if (!result.paths.length) return null;
      const list = html("ul", {className: "arch-reach-list"});
      for (const hit of result.paths.slice(0, 8)) {
        list.append(html("li", {}, html("strong", {text: hit.endpoint.name}), ` in ${hit.depth} relations via ${node(hit.node).label}`));
      }
      return section("Derived reach, unsigned",
        html("p", {className: "detail-copy secondary", text: "Shortest graph-relation paths to actuator and link registers. A relation records structural evidence; calculation signs come from declared steps."}),
        list,
        actions(action("Trace to actuators", () => navigate({type: "trace", direction: "down", node: index}, `node:${index}`))));
    }

    function bindingDetails(binding) {
      if (!binding) return null;
      return collapsible("Meaning bindings", metaList([
        ["Meaning", binding.meaning], ["Selected layout", binding.layout],
        ["Selected image", state.rom.id],
        ["Applicable images", binding.images.length ? binding.images.join(", ")
          : binding.availability === "missing" ? "unknown" : "all images of the layout"],
        ["Symbol", binding.reference || (binding.availability === "image-excluded"
          ? `not applicable to ${state.rom.id}`
          : binding.statuses.find((item) => item.layout === binding.layout)?.state || "unknown")],
        ["Home layout", binding.home],
        ...binding.symbols.map((symbol) => [symbol.layout,
          `${symbol.ref}${symbol.level ? ` [${symbol.level}]` : ""}${symbol.images.length ? ` (${symbol.images.join(", ")})` : ""}`]),
        ...binding.statuses.map((status) => [status.layout,
          `${status.state}${status.stale ? " (stale search)" : ""}${status.note ? `: ${status.note}` : ""}`]),
      ]), openButtons(binding.meaning, binding.name, null, binding.symbols
        .filter((symbol) => symbol.layout !== binding.layout || binding.availability === "image-excluded")),
      binding.analogs.length ? html("ul", {className: "arch-reach-list"},
        ...binding.analogs.map((analog) => html("li", {},
          html("strong", {text: `Analog: ${analog.to}`}), ` ${analog.note || ""}`))) : null);
    }

    function chainNodeButton(index) {
      return html("button", {
        type: "button",
        className: `arch-node-link kind-${node(index).kind}`,
        title: addressInfo(index).text,
        onclick: () => showChainItem("node:" + index, true),
      }, html("span", {className: "arch-node-dot", "aria-hidden": "true"}), nodeTitle(index));
    }

    function chainNeighbors(index) {
      const context = chainContext();
      if (!context || !chainAnchor(context.chain, context.index, "node:" + index)) return [];
      const incoming = [];
      const outgoing = [];
      context.chain.steps.forEach((step, position) => {
        if (step.to !== index && step.from !== index) return;
        const button = (peer) => html("button", {
          type: "button", className: "chain-adjacent-step",
          onclick: () => showChainItem(`step:${context.index}:${position}`, true),
        }, html("span", {className: `arch-sign-pill sign-${step.sign}`, text: SIGN_GLYPHS[step.sign], title: step.sign}),
        html("span", {className: "chain-step-copy"},
          html("strong", {text: nodeTitle(peer)}),
          html("small", {text: `Step ${position + 1} · ${step.effect} · ${chainSupport(step)}${step.research ? " · Unresolved" : ""}`})));
        if (step.to === index) incoming.push(button(step.from));
        if (step.from === index) outgoing.push(button(step.to));
      });
      return [
        actions(action("Chain overview", () => showChainItem("chain:" + context.chain.id, true))),
        incoming.length ? section(`Incoming steps (${incoming.length})`, html("div", {className: "chain-step-adjacency"}, incoming)) : null,
        outgoing.length ? section(`Outgoing steps (${outgoing.length})`, html("div", {className: "chain-step-adjacency"}, outgoing)) : null,
      ];
    }

    function nodeDetails(index) {
      const item = node(index);
      const provenance = state.model.patchOrigins[index];
      const info = addressInfo(index);
      const meta = item.meta || {};
      const patchNode = meta.patchNode || null;
      const inEntries = neighborhood(state.model.inFlow[index], Infinity).shown;
      const outEntries = neighborhood(state.model.outFlow[index], Infinity).shown;
      const inputs = inEntries.map(([other]) => other);
      const outputs = outEntries.map(([other]) => other);
      const inRoleMap = new Map(inEntries.map(([other, roles]) => [other, [...roles].join(", ")]));
      const outRoleMap = new Map(outEntries.map(([other, roles]) => [other, [...roles].join(", ")]));
      const calls = neighborhood(state.model.outOther[index].filter((entry) => entry.kind === "call"), Infinity).shown.map(([other]) => other);
      const callers = neighborhood(state.model.inOther[index].filter((entry) => entry.kind === "call"), Infinity).shown.map(([other]) => other);
      const endpoints = state.model.endpointsByNode.get(index) || [];
      const addressRows = [["Address", info.text]];
      if (meta.summaryLayout && meta.summaryLayout !== meta.binding?.layout) {
        addressRows.push(["Summary layout", meta.summaryLayout]);
      }
      if (item.note && meta.noteLayout && meta.noteLayout !== meta.binding?.layout) {
        addressRows.push(["Notes layout", meta.noteLayout]);
      }

      if (patchNode) {
        const pmeta = patchNode.meta || {};
        const sizeBytes = Math.max(0, patchNode.end - patchNode.start);
        const patchMetaRows = [
          ["Stable ID", patchNode.id],
          ["Type", KIND_LABELS[patchNode.kind] || patchNode.kind],
          ["Patch", `${patchNode.patchLabel} (${patchNode.patch})`],
          ["Applicable ROMs", (patchNode.roms || []).join(", ")],
          ["Profiles", (patchNode.profiles || []).join(", ")],
          ["Space", patchNode.space === "ram" ? "RAM" : "Flash"],
          ["Range", info.text],
          ["Size", sizeBytes ? `${sizeBytes.toLocaleString()} B` : ""],
          ["Entry", pmeta.entry || ""],
          ["Assembly", pmeta.assembly || ""],
          ["Stock target", pmeta.stock || ""],
          ["Replacement", pmeta.replacement || ""],
          ["Dimensions", pmeta.dimensions || ""],
          ["Storage", pmeta.storage || ""],
          ["Canonical base", pmeta.canonicalAddress || ""],
          ["DID", pmeta.did || ""],
          ["DID target", pmeta.target || ""],
          ["Category", pmeta.category || ""],
          ["Published editor", (pmeta.published || []).map((entry) => entry.name).join("; ")],
        ];
        return [
          heading(`${KIND_LABELS[item.kind]} / ${patchNode.patchLabel}`, item.label),
          html("p", {className: "detail-range", text: `${info.text} (${patchNode.space === "ram" ? "RAM" : "Flash"})`}),
          html(
            "div",
            {className: "detail-badges"},
            provenance ? html("span", {
              className: `badge patch-${provenance.kind}`,
              text: provenance.label,
              title: provenance.sources.join(", "),
            }) : null,
            html("span", {className: "badge", text: patchNode.patchStatus}),
            html("span", {className: "badge", text: patchNode.patchLabel})
          ),
          item.text ? html("p", {className: "detail-copy", text: item.text}) : null,
          actions(
            state.route.type === "node" && state.route.node === index ? null : action("Open neighborhood", () => navigate({type: "node", node: index}, `node:${index}`), true),
            info.jump !== null
              ? action("Show in address map", () => bridge.showAddress(info.jump, null, {
                  addressObjectId: info.addressObjectId,
                  addressObjectIds: info.addressObjectIds,
                }), state.route.type === "node" && state.route.node === index)
              : null
          ),
          info.jump === null
            ? html("p", {className: "detail-copy secondary", text: "RAM allocation (outside Flash address map)."})
            : null,
          metaList(patchMetaRows),
          outputs.length ? section(`Outgoing links (${outputs.length})`, linkList(outputs, LIST_LIMIT, (other) => {
            const role = outRoleMap.get(other);
            return role ? ` [${role}]` : "";
          })) : null,
          inputs.length ? section(`Incoming links (${inputs.length})`, linkList(inputs, LIST_LIMIT, (other) => {
            const role = inRoleMap.get(other);
            return role ? ` [${role}]` : "";
          })) : null,
          collapsible("Relation origins", metaList([...state.model.relationOrigins[index]])),
          item.source ? html("p", {className: "detail-source", text: `Source: ${item.source}`}) : null,
        ];
      }

      return [
        heading(`${KIND_LABELS[item.kind]}${item.block ? ` / ${blockName(item.block)}` : ""}`, item.label),
        html("p", {className: "detail-range", text: info.text}),
        html("div", {className: "detail-badges"},
          provenance ? html("span", {className: `badge patch-provenance patch-${provenance.kind}`, text: provenance.label,
            title: provenance.sources.join(", ")}) : null,
          ...[item.confidence, item.role, item.units, item.pinned ? "placed" : ""].filter(Boolean).map((text) => html("span", {className: "badge", text}))),
        ...chainNeighbors(index),
        item.text ? html("p", {className: "detail-copy", text: item.text}) : null,
        actions(
          state.route.type === "node" && state.route.node === index ? null : action("Open neighborhood", () => navigate({type: "node", node: index}, `node:${index}`), true),
          action(state.route.type === "chain" ? "Graph trace to actuators" : "Trace to actuators", () => navigate({type: "trace", direction: "down", node: index}, `node:${index}`)),
          action(state.route.type === "chain" ? "Graph trace from sensors" : "Trace from sensors", () => navigate({type: "trace", direction: "up", node: index}, `node:${index}`)),
          info.jump !== null ? action("Show in address map", () => bridge.showAddress(info.jump, meta.binding)) : null,
        ),
        metaList([
          ...addressRows,
          ["Block", item.block ? blockName(item.block) : ""],
          ["Dimension", shapeDimension(meta.shape)],
          ["Storage", shapeStorage(meta.shape)],
          ["Scale", meta.scale],
          ["Scale confidence", meta.scaleConfidence],
          ["Contract confidence", meta.contractConfidence],
        ]),
        renderRomComparison(meta.binding, bridge.atlas.roms, state.rom.id, (rom) => {
          if (!rom.architecture) return null;
          return () => {
            openOn(rom, meta.binding.meaning, item.label, item.block);
            elements.details.querySelector(".rom-compare > summary")?.focus({preventScroll: true});
          };
        }),
        editorSection(index),
        chainImpactSection(index),
        item.note ? html("p", {className: "detail-copy secondary", text: item.note}) : null,
        endpoints.length ? section("Peripheral endpoints", html("ul", {className: "arch-reach-list"}, ...endpoints.map((endpoint) => html("li", {}, html("strong", {text: endpoint.name}), ` ${endpoint.peripheral}`)))) : null,
        reachSection(index),
        inputs.length ? section(`Inputs (${inputs.length})`, linkList(inputs, LIST_LIMIT, (other) => {
          const role = inRoleMap.get(other);
          return node(other).meta?.patchNode && role ? ` [${role}]` : "";
        })) : null,
        outputs.length ? section(`Outputs (${outputs.length})`, linkList(outputs, LIST_LIMIT, (other) => {
          const role = outRoleMap.get(other);
          return node(other).meta?.patchNode && role ? ` [${role}]` : "";
        })) : null,
        bindingDetails(meta.binding),
        meta.contract ? collapsible("Contract", html("p", {className: "detail-copy secondary", text: meta.contract})) : null,
        calls.length ? collapsible(`Calls (${calls.length})`, linkList(calls)) : null,
        callers.length ? collapsible(`Called by (${callers.length})`, linkList(callers)) : null,
        collapsible("Relation origins", metaList([...state.model.relationOrigins[index]])),
        item.source ? html("p", {className: "detail-source", text: `Source: ${item.source}`}) : null,
      ];
    }

    function blockDetails(blockId) {
      const block = state.model.blockById.get(blockId);
      const counts = state.model.blockCounts.get(blockId) || {};
      const empty = block.inventory?.length === 0;
      const stage = state.model.stageById.get(block.stage);
      const upstream = (state.model.flowsIn.get(blockId) || []).slice().sort((left, right) => right.weight - left.weight);
      const downstream = (state.model.flowsOut.get(blockId) || []).slice().sort((left, right) => right.weight - left.weight);
      const members = block.members.slice();
      const byKind = (kind) => members.filter((index) => node(index).kind === kind);
      const chains = state.model.raw.chains.filter((_chain, chainIndex) => state.model.chainBlocks[chainIndex].has(blockId));
      const endpoints = state.model.raw.endpoints.filter((endpoint) => endpoint.block === blockId);
      const flowList = (flows, side) => html("div", {className: "arch-link-list"}, ...flows.slice(0, LIST_LIMIT).map((flow) => {
        const other = side === "in" ? flow.from : flow.to;
        return blockButton(other, ` (${flow.weight})`);
      }));
      return [
        heading(stage ? stage.name : block.stage, block.name),
        html("div", {className: "detail-badges"}, ...[block.generic ? "shared kernels" : "", `${block.members.length} members`].filter(Boolean).map((text) => html("span", {className: "badge", text}))),
        empty ? html("p", {className: "detail-copy secondary", text: emptyBlockMessage()}) : null,
        html("p", {className: "detail-copy", text: block.summary}),
        metaList(KIND_ORDER.filter((kind) => counts[kind]).map((kind) => [KIND_LABELS[kind], counts[kind]])),
        actions(
          state.route.type === "block" && state.route.id === blockId ? null : action("Open block", () => navigate({type: "block", id: blockId}, `block:${blockId}`), true),
          state.route.type === "system" ? null : action("Show on system map", () => navigate({type: "system"}, `block:${blockId}`)),
        ),
        coverageSection(blockId),
        (block.clusters || []).length ? section(
          `Subsystems / clusters (${block.clusters.length})`,
          html("div", {className: "arch-link-list"}, ...block.clusters.map((cl) => html("button", {
            type: "button",
            className: "arch-node-link kind-cluster",
            text: `${cl.label} (${cl.members.length} fn, ${(cl.maps || []).length} maps)`,
            onclick: () => navigate({type: "block", id: blockId, cluster: cl.id}, `cluster:${blockId}/${cl.id}`),
          })))
        ) : null,
        (block.busSignals || []).length ? section(`Global bus signals (${block.busSignals.length})`, linkList(block.busSignals, 15)) : null,
        chains.length ? section("Calculation chains", html("div", {className: "arch-link-list"}, ...chains.map((chain) => html("button", {type: "button", className: "arch-node-link kind-chain", text: chain.name, onclick: () => navigate({type: "chain", id: chain.id}, `chain:${chain.id}`)})))) : null,
        endpoints.length ? section("Peripheral endpoints", html("ul", {className: "arch-reach-list"}, ...endpoints.map((endpoint) => html("li", {}, html("strong", {text: endpoint.name}), ` ${endpoint.direction}, ${endpoint.peripheral}`)))) : null,
        upstream.length ? section(`Receives from (${upstream.length})`, flowList(upstream, "in")) : null,
        downstream.length ? section(`Feeds (${downstream.length})`, flowList(downstream, "out")) : null,
        byKind("map").length ? section(`Maps (${byKind("map").length})`, linkList(byKind("map"))) : null,
        byKind("function").length ? section(`Functions (${byKind("function").length})`, linkList(byKind("function"))) : null,
        byKind("signal").length + byKind("register").length ? section(`Signals (${byKind("signal").length + byKind("register").length})`, linkList([...byKind("signal"), ...byKind("register")])) : null,
        byKind("axis").length ? section(`Axes (${byKind("axis").length})`, linkList(byKind("axis"))) : null,
        byKind("patch-hook").length ? section(`Hook points (${byKind("patch-hook").length})`, linkList(byKind("patch-hook"))) : null,
        byKind("patch-code").length ? section(`Injected code (${byKind("patch-code").length})`, linkList(byKind("patch-code"))) : null,
        byKind("patch-map-copy").length ? section(`Bank copies (${byKind("patch-map-copy").length})`, linkList(byKind("patch-map-copy"))) : null,
        byKind("patch-axis").length ? section(`Custom axes (${byKind("patch-axis").length})`, linkList(byKind("patch-axis"))) : null,
        byKind("patch-flash-data").length ? section(`Flash data (${byKind("patch-flash-data").length})`, linkList(byKind("patch-flash-data"))) : null,
        byKind("patch-ram-data").length ? section(`RAM data (${byKind("patch-ram-data").length})`, linkList(byKind("patch-ram-data"))) : null,
        byKind("patch-parameter").length ? section(`Parameters (${byKind("patch-parameter").length})`, linkList(byKind("patch-parameter"))) : null,
        byKind("patch-did").length ? section(`DIDs (${byKind("patch-did").length})`, linkList(byKind("patch-did"))) : null,
        block.specs.length ? section("Specifications", specList(block.specs)) : null,
      ];
    }

    function endpointDetails(endpointId) {
      const endpoint = state.model.endpointById.get(endpointId);
      return [
        heading(`${endpoint.direction} endpoint`, endpoint.name),
        html("p", {className: "detail-range", text: endpoint.peripheral}),
        html("p", {className: "detail-copy", text: endpoint.summary}),
        actions(action("Open owning block", () => navigate({type: "block", id: endpoint.block}, `endpoint:${endpoint.id}`), true)),
        section("Owning block", html("div", {className: "arch-link-list"}, blockButton(endpoint.block))),
        endpoint.registers.length ? section(`Registers (${endpoint.registers.length})`, linkList(endpoint.registers)) : null,
        endpoint.functions.length ? section(`Functions (${endpoint.functions.length})`, linkList(endpoint.functions)) : null,
        endpoint.specs.length ? section("Specifications", specList(endpoint.specs)) : null,
      ];
    }

    function flowDetails(key) {
      const [from, to] = key.slice(5).split(">");
      const flow = state.model.raw.flows.find((item) => item.from === from && item.to === to);
      if (!flow) return null;
      return [
        heading("Inter-block flow", `${blockName(from)} -> ${blockName(to)}`),
        html("p", {className: "detail-copy", text: `${flow.weight} derived data and control relations cross from ${blockName(from)} to ${blockName(to)}. Carriers are ordered by relation count.`}),
        section("Blocks", html("div", {className: "arch-link-list"}, blockButton(from, " (source)"), blockButton(to, " (target)"))),
        section(`Carriers (${flow.carriers.length})`, linkList(flow.carriers, 20)),
      ];
    }

    function chainDetails(chainId) {
      const chainIndex = state.model.chainById.get(chainId);
      const chain = state.model.raw.chains[chainIndex];
      const impacts = Object.entries(chain.impact)
        .map(([index, value]) => [Number(index), value])
        .sort((left, right) => KIND_ORDER.indexOf(node(left[0]).kind) - KIND_ORDER.indexOf(node(right[0]).kind) || node(left[0]).label.localeCompare(node(right[0]).label));
      const tables = impacts.filter(([index]) => node(index).kind === "map" || node(index).kind === "axis");
      const others = impacts.filter(([index]) => node(index).kind !== "map" && node(index).kind !== "axis");
      const firstStep = new Map();
      chain.steps.forEach((step, position) => {
        for (const index of [step.from, ...step.via, step.to]) {
          if (!firstStep.has(index)) firstStep.set(index, position);
        }
      });
      const editableTables = tables.filter(([index]) => editable(index))
        .sort((left, right) => firstStep.get(left[0]) - firstStep.get(right[0]));
      const otherTables = tables.filter(([index]) => !editable(index));
      const impactItem = ([index, value]) => html("li", {className: `sign-${value.sign}`},
        html("span", {className: `arch-sign-pill sign-${value.sign}`, text: SIGN_GLYPHS[value.sign]}),
        html("button", {type: "button", className: "arch-inline-link", text: node(index).label, onclick: () => showChainItem(`node:${index}`, true)}),
        ` ${SIGN_PHRASES[value.sign]} the output`);
      const editableItem = ([index, value]) => html("li", {className: `sign-${value.sign}`},
        html("span", {className: `arch-sign-pill sign-${value.sign}`, text: SIGN_GLYPHS[value.sign]}),
        html("button", {type: "button", className: "arch-inline-link", text: published(index).find((entry) => !entry.axisOf).name, onclick: () => showChainItem(`node:${index}`, true)}),
        ` step ${firstStep.get(index) + 1}; ${SIGN_PHRASES[value.sign]} the output`);
      const unresolved = chain.steps.filter((step) => step.research).length;
      const graph = chain.steps.filter((step) => step.support === "graph").length;
      return [
        heading("Calculation chain", chain.name),
        html("div", {className: "detail-badges"},
          html("span", {className: "badge numeric", text: `${chain.steps.length} steps`}),
          html("span", {className: "badge numeric", text: `${unresolved} unresolved`}),
          html("span", {className: "badge numeric", text: `${graph} graph-backed`})),
        html("p", {className: "detail-copy", text: chain.summary}),
        metaList([["Quantity", chain.quantity], ["Output", `${node(chain.output).label} (${addressInfo(chain.output).text})`], ["Steps", chain.steps.length]]),
        actions(state.route.type === "chain" && state.route.id === chainId ? null : action("Open chain", () => navigate({type: "chain", id: chainId}, `chain:${chainId}`), true)),
        editableTables.length ? section(`Editable tables for ${state.rom.id}: effect of an increase`, html("ul", {className: "arch-impact-list"}, ...editableTables.map(editableItem))) : null,
        otherTables.length ? section(editableTables.length ? "Other tables and axes: effect of an increase" : "Tables and axes: effect of an increase", html("ul", {className: "arch-impact-list"}, ...otherTables.map(impactItem))) : null,
        others.length ? section("Signals and functions: effect of an increase", html("ul", {className: "arch-impact-list"}, ...others.map(impactItem))) : null,
        chain.specs.length ? section("Specifications", specList(chain.specs)) : null,
      ];
    }

    function stepDetails(key) {
      const [, chainText, stepText] = key.split(":");
      const chain = state.model.raw.chains[Number(chainText)];
      const step = chain && chain.steps[Number(stepText)];
      if (!step) return null;
      return [
        heading(`${chain.name}, step ${Number(stepText) + 1}`, `${node(step.from).label} -> ${node(step.to).label}`),
        html("div", {className: "detail-badges"}, html("span", {className: "badge", text: step.effect}),
          html("span", {className: `arch-sign-pill sign-${step.sign}`, text: SIGN_GLYPHS[step.sign], title: step.sign}),
          html("span", {className: "badge", text: chainSupport(step)})),
        actions(action("Chain overview", () => showChainItem("chain:" + chain.id, true)),
          chainContext()?.chain === chain ? action("Show in Steps", () => {
            selectInspectorTab("steps");
            state.stepList?.buttons[Number(stepText)]?.focus({preventScroll: true});
          }) : null),
        step.note ? html("p", {className: "detail-copy", text: step.note}) : null,
        step.research ? section("Unresolved semantics", html("p", {className: "detail-copy", text: JSON.parse(step.research.original).note})) : null,
        section("From", html("div", {className: "arch-link-list"}, chainNodeButton(step.from))),
        section("To", html("div", {className: "arch-link-list"}, chainNodeButton(step.to))),
        step.via.length ? section("Performed by", linkList(step.via)) : null,
        step.specs.length ? section("Specifications", specList(step.specs)) : null,
      ];
    }

    function clusterDetails(value) {
      const [blockId, clusterId] = value.split("/");
      const block = state.model.blockById.get(blockId);
      const cl = blockCluster(block, clusterId);
      if (!block || !cl) return null;
      const inThisCluster = state.route.type === "block" && state.route.id === blockId && state.route.cluster === clusterId;
      return [
        heading(`${block.name} · ${cl.curated ? "Curated subblock" : cl.isolated ? "Standalone" : "Auto-cluster"}`, cl.label),
        html("div", {className: "detail-badges"},
          html("span", {className: "badge", text: `${cl.members.length} functions`}),
          html("span", {className: "badge", text: `${(cl.maps || []).length} maps`}),
        ),
        cl.summary ? html("p", {className: "detail-copy", text: cl.summary}) : null,
        actions(
          inThisCluster
            ? action("Back to block overview", () => navigate({type: "block", id: blockId}, `block:${blockId}`), true)
            : action("Open cluster", () => navigate({type: "block", id: blockId, cluster: clusterId}, `cluster:${blockId}/${clusterId}`), true),
          action("Show block details", () => select(`block:${blockId}`)),
        ),
        (cl.coordinators || []).length ? section("Coordinators", linkList(cl.coordinators)) : null,
        (cl.maps || []).length ? section(`Maps (${cl.maps.length})`, linkList(cl.maps)) : null,
        section(`Functions (${cl.members.length})`, linkList(cl.members)),
      ];
    }

    function blockEdgeEnd(end) {
      const target = end.replace(/^(in|out):/, "");
      if (target === "ext:unassigned" || target.startsWith("endpoint:")) return target;
      if (target.startsWith("cl:")) return `cluster:${state.route.id}/${target.slice(3)}`;
      if (target.startsWith("cluster:")) return `cluster:${state.route.id}/${target.slice(8)}`;
      return target.startsWith("ext:") ? `block:${target.slice(4)}` : `node:${target}`;
    }

    const blockEdgeTitles = {internal: "Internal data", incoming: "Block input", outgoing: "Block output"};

    function blockEdge(key) {
      if (state.route.type !== "block") return null;
      const block = state.model.blockById.get(state.route.id);
      return block.inventory ? null : blockVisibleGraph(block, state.route.cluster || null).byKey.get(key);
    }

    function blockEdgeDetails(key) {
      const link = blockEdge(key);
      if (!link) return null;
      const [from, to] = [link.from, link.to].map((end) => referenceEntity(blockEdgeEnd(end)).label);
      const carriers = [...link.carriers];
      return [
        heading(blockEdgeTitles[link.kind], `${from} -> ${to}`),
        html("p", {className: "detail-copy", text: carriers.length
          ? "The source writes these signals and the target reads them."
          : "A direct function relation without a reviewed carrier signal."}),
        carriers.length ? section(`Carriers (${carriers.length})`, linkList(carriers)) : null,
      ];
    }

    function referenceEntity(key) {
      const separator = key.indexOf(":");
      const type = key.slice(0, separator);
      const id = key.slice(separator + 1);
      if (type === "node") {
        const index = Number(id);
        const item = node(index);
        if (item) return {kind: KIND_LABELS[item.kind] || item.kind, label: item.label, id: item.id,
          address: addressInfo(index).text, source: item.source, binding: item.meta?.binding};
      }
      if (type === "cluster") {
        const [blockId, clusterId] = id.split("/");
        const block = state.model.blockById.get(blockId);
        const cl = blockCluster(block, clusterId);
        if (cl) return {kind: cl.curated ? "Subblock" : "Cluster", label: cl.label, id};
      }
      if (type === "block") {
        const block = state.model.blockById.get(id);
        if (block) return {kind: "Block", label: block.name, id};
      }
      if (type === "endpoint") {
        const endpoint = state.model.endpointById.get(id);
        if (endpoint) return {kind: "Endpoint", label: endpoint.name, id, source: endpoint.specs.join(", ")};
      }
      if (type === "chain" || type === "unavailable") {
        const chain = type === "chain" ? state.model.raw.chains[state.model.chainById.get(id)]
          : state.model.raw.chainAvailability?.find((item) => item.id === id);
        if (chain) return {kind: type === "chain" ? "Calculation chain" : "Unavailable chain",
          label: chain.name, id, source: chain.specs?.join(", ")};
      }
      if (key === "ext:unassigned") return {kind: "Unbound input", label: "No reviewed writer", id: key};
      return null;
    }

    function connectionReference(kind, from, to, fields) {
      const title = (item) => item.address ? `${item.label} [${item.address}, ${item.id}]` : `${item.label} [${item.id}]`;
      return {kind, label: `${from.label} -> ${to.label}`, fields: [["From", title(from)], ["To", title(to)], ...fields]};
    }

    function graphRelation(key) {
      const [fromKey, toKey] = key.slice("relation:".length).split(">");
      if (!fromKey || !toKey) return null;
      const from = referenceEntity(fromKey);
      const to = referenceEntity(toKey);
      if (!from || !to) return null;
      if (fromKey.startsWith("node:") && toKey.startsWith("node:")) {
        const edges = state.model.outFlow[Number(fromKey.slice(5))].filter((edge) => edge.node === Number(toKey.slice(5)));
        if (!edges.length) return null;
        const roles = [...new Set(edges.map(({kind, role}) => [kind, role].filter(Boolean).join(" / ")))].join(", ");
        return connectionReference("Unsigned graph relation", from, to, [["Relation", roles]]);
      }
      const endpointFirst = fromKey.startsWith("endpoint:");
      const endpointKey = endpointFirst ? fromKey : toKey;
      const other = endpointFirst ? toKey : fromKey;
      const endpoint = state.model.endpointById.get(endpointKey.slice("endpoint:".length));
      if (!endpointKey.startsWith("endpoint:") || !endpoint) return null;
      if (other !== `block:${endpoint.block}`
          && ![...endpoint.registers, ...endpoint.functions].some((index) => other === `node:${index}`)) return null;
      return connectionReference("Peripheral binding", from, to, [["Endpoint direction", endpoint.direction], ["Source", endpoint.specs.join(", ")]]);
    }

    function referenceSelectionKey() {
      if (state.selection) return state.selection;
      const route = state.route;
      if (route.type === "node" || route.type === "trace") return `node:${route.node}`;
      if (route.type === "block" || route.type === "chain") return `${route.type}:${route.id}`;
      return null;
    }

    function referenceForSelection(key) {
      const entity = referenceEntity(key);
      if (entity) return {...entity, fields: [["ID", entity.id], ["Address", entity.address],
        ["Meaning", entity.binding?.meaning], ["Symbol", entity.binding?.reference], ["Source", entity.source]]};
      if (key.startsWith("relation:")) return graphRelation(key);
      if (key.startsWith("flow:")) {
        const [from, to] = key.slice(5).split(">");
        const flow = state.model.raw.flows.find((item) => item.from === from && item.to === to);
        return flow ? connectionReference("Inter-block flow", referenceEntity(`block:${from}`),
          referenceEntity(`block:${to}`), [["Relations", flow.weight]]) : null;
      }
      if (key.startsWith("edge:")) {
        const edge = blockEdge(key);
        return edge ? connectionReference(blockEdgeTitles[edge.kind], referenceEntity(blockEdgeEnd(edge.from)),
          referenceEntity(blockEdgeEnd(edge.to)), [["Carriers", [...edge.carriers].map((index) => node(index).id).join(", ")]]) : null;
      }
      if (key.startsWith("step:")) {
        const [, chainIndex, position] = key.split(":");
        const chain = state.model.raw.chains[chainIndex];
        const step = chain?.steps[position];
        if (step) return connectionReference("Calculation step", referenceEntity(`node:${step.from}`),
          referenceEntity(`node:${step.to}`), [
            ["Chain", `${chain.name} [${chain.id}]`], ["Step", Number(position) + 1],
            ["Effect", `${step.effect} ${SIGN_GLYPHS[step.sign]}`], ["Evidence", chainSupport(step)],
            ["Note", step.note], ["Source", step.specs.join(", ")],
          ]);
      }
      return null;
    }

    setupReferenceCopy(elements.copyReference, () => {
      const key = referenceSelectionKey();
      const reference = key && referenceForSelection(key);
      if (!reference) return null;
      const params = new URLSearchParams([["rom", state.rom.id], ["view", "arch"], ...hashParams()]);
      params.set("sel", encodeSelection(key));
      params.delete("catalog");
      return formatRomReference(state.rom, reference.kind, reference.label, reference.fields, params);
    });

    // The tuning entry: the published tables of this view by editor category.
    function editorTablesSection() {
      const groups = new Map();
      state.model.nodes.forEach((_item, index) => {
        for (const entry of published(index)) {
          if (entry.axisOf) continue;
          const category = categoryText(entry.category) || "Uncategorized";
          if (!groups.has(category)) groups.set(category, []);
          groups.get(category).push([index, entry.name]);
        }
      });
      if (!groups.size) return null;
      const categories = [...groups.keys()].sort((left, right) => left.localeCompare(right));
      return section(`Editor tables of ${state.rom.id}`,
        html("p", {className: "detail-copy secondary", text: "Published tables bound in this view, by editor category. A table opens with the sign of its effect on each calculation chain."}),
        ...categories.map((category) => {
          const entries = groups.get(category).sort((left, right) => left[1].localeCompare(right[1]));
          return collapsible(`${category} (${entries.length})`, html("div", {className: "arch-link-list"},
            ...entries.map(([index, name]) => {
              const chains = state.model.chainsByNode.get(index)?.size || 0;
              return html("button", {
                type: "button",
                className: `arch-node-link kind-${node(index).kind}`,
                title: `${KIND_LABELS[node(index).kind]} ${addressInfo(index).text}`,
                onclick: () => navigate({type: "node", node: index}, `node:${index}`),
              }, html("span", {className: "arch-node-dot", "aria-hidden": "true"}),
              `${name}${chains ? ` (${chains} ${chains === 1 ? "chain" : "chains"})` : ""}`);
            })));
        }));
    }

    function overviewDetails() {
      const route = state.route;
      if (route.type === "chain") return chainDetails(route.id);
      if (route.type === "block") return blockDetails(route.id);
      if (route.type === "node" || route.type === "trace") return nodeDetails(route.node);
      const raw = state.model.raw;
      return [
        html("div", {className: "details-heading"}, html("div", {}, html("p", {className: "eyebrow", text: "Architecture"}), html("h2", {text: `${state.rom.id} firmware`}))),
        html("p", {className: "detail-copy", text: raw.summary}),
        metaList([
          ["Stages", raw.stages.length],
          ["Blocks", raw.blocks.length],
          ["Endpoints", raw.endpoints.length],
          ["Chains", raw.chains.length],
          ["Nodes", raw.nodes.length],
          ["Relations", raw.edges.length],
          ["Source", raw.source],
        ]),
        html("p", {className: "detail-copy secondary", text: "Select a block to see its flows, members, and specifications. A calculation chain shows how an increase of each table and signal moves the actuator command."}),
        editorTablesSection(),
      ];
    }

    function renderDetails() {
      if (!state.model) return;
      const key = state.selection;
      let content = null;
      if (key) {
        const [type, ...rest] = key.split(":");
        const value = rest.join(":");
        if (type === "node") content = nodeDetails(Number(value));
        else if (type === "block") content = blockDetails(value);
        else if (type === "cluster") content = clusterDetails(value);
        else if (type === "endpoint") content = endpointDetails(value);
        else if (type === "flow") content = flowDetails(key);
        else if (type === "chain") content = chainDetails(value);
        else if (type === "unavailable") {
          const chain = state.model.raw.chainAvailability.find((item) => item.id === value);
          if (chain) content = [heading("Unavailable calculation chain", chain.name),
            html("p", {className: "detail-copy", text: `${chain.bound} of ${chain.total} steps are bound on ${state.model.raw.layout}.`}),
            ...chain.missing.map((binding) => bindingDetails(binding))];
        }
        else if (type === "step") content = stepDetails(key);
        else if (type === "edge") content = blockEdgeDetails(key);
        else if (type === "relation") {
          const relation = graphRelation(key);
          if (relation) content = [heading(relation.kind, relation.label), metaList(relation.fields)];
        }
        else if (type === "ext") content = [heading("Upstream", "No bound writer"), html("p", {className: "detail-copy", text: "These symbols have no writer function bound in this layout's graph. The view does not establish their producer."})];
      }
      elements.details.replaceChildren(...(content || overviewDetails()).filter(Boolean));
      const kinds = {node:"Node", block:"Block", cluster:"Cluster", endpoint:"Endpoint", flow:"Flow", chain:"Chain", unavailable:"Unavailable", step:"Step", edge:"Edge", relation:"Relation"};
      $("arch-inspector-type").textContent = kinds[key?.split(":")[0]] || (state.route.type === "chain" ? "Chain" : "Architecture");
      elements.copyReference.hidden = key ? !content : !referenceSelectionKey();
      elements.details.scrollTop = 0;
      updateInspectorTabs(true);
    }

    // Details of unsigned traces.

    function renderTraceTable(container, result, direction) {
      if (!result.paths.length) return;
      const list = html("ol", {className: "arch-trace-list"});
      for (const hit of result.paths) {
        list.append(html("li", {},
          html("strong", {text: hit.endpoint.name}),
          ` (${hit.depth} relations): `,
          ...hit.path.flatMap((item, position) => [position ? html("span", {className: "arch-trace-arrow", text: " -> "}) : null, nodeButton(item)])));
      }
      container.append(html("h3", {className: "arch-table-title", text: "Paths"}), list);
    }

    // Public interface.

    function addressObjectNode(item) {
      if (!item || !state.rom) return null;
      if (item.patchNodeId) {
        const exists = (state.rom.patchLayer?.nodes || []).some((entry) => entry.id === item.patchNodeId);
        if (exists) return item.patchNodeId;
      }
      const binding = item.binding;
      if (!binding?.meaning || !binding.reference || !state.model) return null;
      const index = state.model.byMeaning.get(binding.meaning);
      if (index === undefined) return null;
      const candidate = state.model.nodes[index];
      if (candidate.meta?.binding?.reference !== binding.reference || Number.parseInt(candidate.addr, 16) !== item.start) return null;
      return candidate.id;
    }

    function openNode(id) {
      if (!state.model) return false;
      let index = state.model.nodeById.get(id);
      if (index === undefined && state.rom?.patchLayer?.nodes) {
        const pnode = state.rom.patchLayer.nodes.find((entry) => entry.id === id);
        if (pnode) {
          const targetProfile = pnode.profiles[0] || state.rom.patchLayer.defaultProfile;
          state.profile = targetProfile;
          state.showPatches = true;
          const profile = activeProfileRecord();
          if (!state.enabledPatches.size) {
            state.enabledPatches = new Set(profile.patches || []);
          }
          state.enabledPatches.add(pnode.patch);
          rebuildModel({updateLocation: false});
          index = state.model?.nodeById.get(id);
        }
      }
      if (index === undefined) return false;
      navigate({type: "node", node: index}, "node:" + index, false);
      return true;
    }

    function setRom(rom) {
      const previousProfile = state.profile;
      const previousRomId = state.rom?.id;
      const previousHadPatchProfiles = Boolean(state.rom?.patchLayer?.profiles?.some((item) => item.hasPatches));
      state.rom = rom;
      state.unresolvedStep = null;
      if (rom.architecture) state.lastRom.set(rom.architecture.layout, rom);
      const binding = rom.architecture;
      const available = Boolean(binding && atlasModels()[binding.source]);
      elements.view.dataset.available = available ? "true" : "false";
      if (!available) {
        state.model = null;
        state.binding = null;
        elements.banner.textContent = "No architecture model is declared for this ROM.";
        elements.canvas.replaceChildren();
        elements.details.replaceChildren();
        elements.copyReference.hidden = true;
        elements.chains.hidden = true;
        updateChainNavigation();
        updateInspectorTabs();
        setCatalogOpen(false);
        elements.crumbs.replaceChildren();
        return;
      }

      const layer = rom.patchLayer || {
        defaultProfile: "stock",
        profiles: [{id: "stock", label: "Stock", hasPatches: false, patches: []}],
        patches: [],
        nodes: [],
      };
      const profileIds = new Set(layer.profiles.map((item) => item.id));
      let profileNotice = "";
      if (previousRomId && previousRomId !== rom.id) {
        if (!previousHadPatchProfiles && layer.defaultProfile && layer.defaultProfile !== "stock") {
          state.profile = layer.defaultProfile;
        } else if (profileIds.has(previousProfile)) {
          state.profile = previousProfile;
        } else {
          state.profile = layer.defaultProfile || "stock";
          if (previousProfile !== "stock") {
            profileNotice = ` No ${previousProfile} patch profile is declared for ${rom.id}; showing Stock.`;
          }
        }
      } else if (!profileIds.has(state.profile)) {
        state.profile = layer.defaultProfile || "stock";
      }
      const activeProfile = activeProfileRecord();
      if (!activeProfile.hasPatches) {
        state.showPatches = false;
        state.enabledPatches = new Set();
      } else {
        const validPatches = new Set(activeProfile.patches || []);
        const kept = [...state.enabledPatches].filter((id) => validPatches.has(id));
        state.enabledPatches = new Set(kept.length ? kept : validPatches);
        if (previousRomId !== rom.id) state.showPatches = true;
      }

      const next = effectiveModelFor(rom);
      if (state.model !== next || state.pending) {
        const carried = carryRoute(state.model, next);
        state.model = next;
        state.route = carried.route;
        state.selection = carried.selection;
        state.notice = [carried.notice, profileNotice].filter(Boolean).join("");
        state.stages = new Set([...state.stages].filter((id) => next.stageById.has(id)));
        state.focus = false;
      }
      state.binding = prepareBinding(binding, next);
      elements.flowLimit.max = "400";
      if (state.flowLimit > Number(elements.flowLimit.max)) {
        state.flowLimit = Number(elements.flowLimit.max);
        elements.flowLimit.value = String(state.flowLimit);
        elements.flowLimitValue.textContent = String(state.flowLimit);
      }
      state.fitPending = true;
      renderChrome();
      renderDetails();
      scheduleRender();
    }

    function atlasModels() {
      return bridge.atlas.architectures || {};
    }

    function activate() {
      state.active = true;
      elements.view.hidden = false;
      state.fitPending = true;
      scheduleRender();
    }

    function deactivate() {
      state.active = false;
      elements.view.hidden = true;
      hideTip();
      hideResults();
      setCatalogOpen(false);
    }

    function hashParams() {
      if (!state.model) return [];
      const entries = [["arch", routeKey(state.route)]];
      const selection = encodeSelection(state.selection) || state.unresolvedStep;
      if (selection) entries.push(["sel", selection]);
      const layer = state.rom?.patchLayer;
      if (layer && state.profile !== layer.defaultProfile) entries.push(["profile", state.profile]);
      const activeProfile = activeProfileRecord();
      if (activeProfile.hasPatches) {
        entries.push(["patches", state.showPatches ? "1" : "0"]);
        if (state.showPatches && state.enabledPatches.size && state.enabledPatches.size < (activeProfile.patches || []).length) {
          entries.push(["patch", [...state.enabledPatches].sort().join(",")]);
        }
      }
      if (state.stages.size) entries.push(["stages", [...state.stages].join(",")]);
      if (state.focus) entries.push(["focus", "1"]);
      if (state.route.type === "block" && !state.showExternals) entries.push(["ext", "0"]);
      if (state.route.type === "block" && !state.showClusters) entries.push(["clusters", "0"]);
      if (state.route.type === "block" && state.showFlags) entries.push(["flags", "1"]);
      if (state.route.type === "block" && state.showBus) entries.push(["bus", "1"]);
      if (["chain", "block", "trace"].includes(state.route.type) && state.chainTraceMode !== "both") entries.push(["chainTrace", state.chainTraceMode]);
      if (state.layoutDirection !== "auto") entries.push(["dir", state.layoutDirection === "vertical" ? "tb" : "lr"]);
      if (state.coverage) entries.push(["cov", "1"]);
      if (state.levels) entries.push(["levels", "1"]);
      if (state.support) entries.push(["support", "1"]);
      if (state.flowLimit !== DEFAULT_FLOW_LIMIT) entries.push(["flows", String(state.flowLimit)]);
      if (!elements.catalog.hidden) entries.push(["catalog", "1"]);
      const camera = state.restoredTransform || (!state.fitPending && state.viewport ? state.transform : null);
      if (camera) entries.push(["vp", [camera.x.toFixed(1), camera.y.toFixed(1), camera.k.toFixed(4)].join(",")]);
      return entries;
    }

    function restore(parameters) {
      if (!state.rom?.architecture || !atlasModels()[state.rom.architecture.source]) return;
      const layer = state.rom.patchLayer || {
        defaultProfile: "stock",
        profiles: [{id: "stock", label: "Stock", hasPatches: false, patches: []}],
        patches: [],
        nodes: [],
      };
      const requestedProfile = parameters.get("profile");
      if (requestedProfile && layer.profiles.some((item) => item.id === requestedProfile)) {
        state.profile = requestedProfile;
      } else {
        state.profile = layer.defaultProfile || "stock";
      }
      const activeProfile = activeProfileRecord();
      const requestedPatches = parameters.get("patches");
      state.showPatches = activeProfile.hasPatches && requestedPatches !== "0";
      const requestedPatchIds = (parameters.get("patch") || "").split(",").filter((id) => (activeProfile.patches || []).includes(id));
      state.enabledPatches = new Set(requestedPatchIds.length ? requestedPatchIds : (activeProfile.patches || []));

      const next = effectiveModelFor(state.rom);
      if (!next) return;
      state.model = next;
      state.binding = prepareBinding(state.rom.architecture, next);

      state.route = parseRoute(parameters.get("arch"));
      const selection = parameters.get("sel");
      state.selection = decodeSelection(selection);
      state.unresolvedStep = !state.selection && /^(step-ref|step-id|step):/.test(selection) ? selection : null;
      state.stages = new Set((parameters.get("stages") || "").split(",").filter((id) => state.model.stageById.has(id)));
      state.focus = parameters.get("focus") === "1";
      state.showExternals = parameters.get("ext") !== "0";
      state.showClusters = parameters.get("clusters") !== "0";
      state.showFlags = parameters.get("flags") === "1";
      state.showBus = parameters.get("bus") === "1";
      const chainMode = parameters.get("chainTrace");
      state.chainTraceMode = CHAIN_TRACE_MODES.has(chainMode) ? chainMode : "both";
      const dirParam = parameters.get("dir");
      state.layoutDirection = dirParam === "tb" ? "vertical" : dirParam === "lr" ? "horizontal" : "auto";
      state.coverage = parameters.get("cov") === "1" && Boolean(bridge.atlas.coverage);
      state.levels = parameters.get("levels") === "1";
      state.support = parameters.get("support") === "1";
      state.flowLimit = clamp(Number(parameters.get("flows")) || DEFAULT_FLOW_LIMIT, 10, 400);
      elements.flowLimit.value = String(state.flowLimit);
      elements.flowLimitValue.textContent = String(state.flowLimit);
      elements.support.checked = state.support;
      elements.externals.checked = state.showExternals;
      elements.clusters.checked = state.showClusters;
      elements.flags.checked = state.showFlags;
      elements.bus.checked = state.showBus;
      const camera = parameters.get("vp")?.split(",").map(Number);
      state.restoredTransform = camera?.length === 3 && camera.every(Number.isFinite)
        ? {x: camera[0], y: camera[1], k: clamp(camera[2], .12, 3.2)} : null;
      elements.coverage.checked = state.coverage;
      elements.levels.checked = state.levels;
      state.notice = "";
      state.fitPending = true;
      renderChrome();
      if (parameters.get("catalog") === "1") setCatalogOpen(true, false, false);
      renderDetails();
      scheduleRender();
    }

    function resize() {
      scheduleRender();
    }

    new ResizeObserver(() => {
      if (state.active) scheduleRender();
    }).observe(elements.canvas);

    return {setRom, activate, deactivate, hashParams, restore, resize, addressObjectNode, openNode, get model() {
      return model();
    }};
  }

  window.RomAtlasArchitecture = {create, layered, orderColumns, bezier};
})();
