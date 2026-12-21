(async () => {
  "use strict";

  const root = document.getElementById("romviz");
  const loader = window.RomAtlasLoader;
  loader.setPreloader(true, "Loading ROM Atlas", "Reading atlas manifest…", 20);
  const manifest = await loader.loadManifest();
  const atlas = loader.createStore(manifest);
  const svgNS = "http://www.w3.org/2000/svg";
  const layerColors = {
    structure: "var(--structure)",
    maps: "var(--maps)",
    axes: "var(--axes)",
    diagnostics: "var(--diagnostics)",
    patches: "var(--patches)",
    integrity: "var(--integrity)",
  };
  const laneWeights = {
    structure: 1.05,
    maps: 0.9,
    axes: 0.72,
    diagnostics: 0.9,
    patches: 1.65,
    integrity: 0.92,
  };

  const elements = {
    romIdentity: document.getElementById("rom-identity"),
    headerStats: document.getElementById("header-stats"),
    romInfoContent: document.getElementById("rom-info-content"),
    romPickerLabel: document.getElementById("rom-picker-label"),
    romPicker: document.getElementById("rom-picker"),
    search: $("search"),
    searchField: $("address-search"),
    addressResults: $("address-results"),
    addressResultsPanel: $("address-results-panel"),
    addressResultsEmpty: $("address-results-empty"),
    addressResultsMore: $("address-results-more"),
    address: document.getElementById("address"),
    zoomIn: document.getElementById("zoom-in"),
    zoomOut: document.getElementById("zoom-out"),
    fullView: document.getElementById("full-view"),
    layerFilters: document.getElementById("layer-filters"),
    semanticOnly: document.getElementById("semantic-only"),
    overview: document.getElementById("overview"),
    searchStatus: document.getElementById("search-status"),
    viewportLabel: document.getElementById("viewport-label"),
    addressMap: document.getElementById("address-map"),
    addressMapDesc: document.getElementById("address-map-desc"),
    detailsEmpty: document.getElementById("details-empty"),
    detailsContent: document.getElementById("details-content"),
    copyReference: $("address-copy-reference"),
    detailKind: document.getElementById("detail-kind"),
    detailLabel: document.getElementById("detail-label"),
    detailRange: document.getElementById("detail-range"),
    detailBadges: document.getElementById("detail-badges"),
    detailMeta: document.getElementById("detail-meta"),
    detailRomComparison: $("detail-rom-comparison"),
    openArchitecture: $("open-object-in-architecture"),
    noArchitectureNode: $("object-architecture-unavailable"),
    detailDescription: document.getElementById("detail-description"),
    detailNote: document.getElementById("detail-note"),
    detailRelated: document.getElementById("detail-related"),
    detailSource: document.getElementById("detail-source"),
    closeDetails: document.getElementById("close-details"),
    warnings: document.getElementById("warnings"),
    warningList: document.getElementById("warning-list"),
    warningsDismiss: document.getElementById("warnings-dismiss"),
    tooltip: document.getElementById("tooltip"),
    viewAddress: document.getElementById("view-address"),
    viewArchitecture: document.getElementById("view-architecture"),
    addressView: document.getElementById("address-view"),
  };

  const state = {
    view: "address",
    romIndex: 0,
    rom: null,
    objectById: new Map(),
    searchIndex: new Map(),
    rows: new Map(),
    rowCounts: new Map(),
    visibleLayers: new Set(atlas.layers.map((layer) => layer.id)),
    semanticOnly: false,
    query: "",
    matches: new Set(),
    orderedMatches: [],
    activeResult: -1,
    resultLimit: 0,
    selectedId: null,
    viewStart: 0,
    viewEnd: 1,
    drag: null,
    overviewDrag: null,
    gestureScale: null,
    framePending: false,
    recent: new Map(),
    restoring: false,
    loadSeq: 0,
  };

  function svgElement(name, attributes = {}) {
    const node = document.createElementNS(svgNS, name);
    for (const [key, value] of Object.entries(attributes)) {
      node.setAttribute(key, String(value));
    }
    return node;
  }

  function formatAddress(value, size = state.rom.size) {
    const width = Math.max(8, Math.ceil(Math.log2(Math.max(2, size)) / 4));
    return `0x${Math.round(value).toString(16).toUpperCase().padStart(width, "0")}`;
  }

  const infoLabels = {
    xmlid: "XML ID",
    internalidaddress: "Internal ID address",
    internalidstring: "Internal ID string",
    ecuid: "ECU ID",
    caseid: "Case ID",
    make: "Make",
    model: "Model",
    submodel: "Engine (submodel)",
    market: "Market",
    transmission: "Transmission",
    memmodel: "Memory model",
    endian: "Byte order",
    filesize: "File size",
    path: "Registry path",
    rom: "ROM",
    sha256: "SHA-256",
    note: "Note",
    family: "Family",
    kind: "Kind",
    members: "Members",
    canonical: "Canonical image",
    mcu: "MCU",
    flash_size: "Flash size",
    software_ids: "Software IDs",
    same_address_inheritance: "Same-address inheritance",
    direct_address_inheritance: "Direct address inheritance",
    layouts: "Layouts",
    calibration_region: "Calibration region",
    exact_ranges: "Exact ranges",
    evidence: "Evidence",
  };
  const proseInfoFields = new Set(["evidence", "note"]);

  function formatInfoValue(key, value) {
    if ((key === "flash_size" || key === "filesize") && Number.isInteger(value)) {
      return `${formatAddress(value, value)} (${formatBytes(value)})`;
    }
    if (key === "internalidaddress" && Number.isInteger(value)) {
      return formatAddress(value);
    }
    if (Array.isArray(value)) {
      return value.map((item) => formatInfoValue("", item)).join(", ");
    }
    if (typeof value === "boolean") {
      return value ? "yes" : "no";
    }
    if (value && typeof value === "object") {
      return Object.entries(value)
        .map(([name, item]) => `${name}: ${formatInfoValue("", item)}`)
        .join(", ");
    }
    return String(value);
  }

  function formatBytes(value) {
    if (value >= 1024 * 1024 && value % (1024 * 1024) === 0) {
      return `${value / (1024 * 1024)} MiB`;
    }
    if (value >= 1024) {
      const digits = value % 1024 === 0 ? 0 : 1;
      return `${(value / 1024).toFixed(digits)} KiB`;
    }
    return `${value} B`;
  }

  function clamp(value, minimum, maximum) {
    return Math.max(minimum, Math.min(maximum, value));
  }

  function normalizeQuery(value) {
    return value.trim().toLowerCase();
  }

  function parseAddress(value) {
    const match = value.trim().match(/^(?:0x)?([0-9a-f]+)$/i);
    if (!match) {
      return null;
    }
    const parsed = Number.parseInt(match[1], 16);
    return Number.isSafeInteger(parsed) ? parsed : null;
  }

  function searchableText(item) {
    const metadata = item.meta.map((entry) => `${entry.label} ${entry.value}`).join(" ");
    const binding = item.binding || {};
    return [
      item.label,
      item.description,
      item.note,
      item.source,
      item.kind,
      item.role,
      item.confidence,
      item.patch,
      item.patchStatus,
      item.tags.join(" "),
      metadata,
      binding.meaning,
      binding.name,
      binding.reference,
      ...(binding.former || []),
      ...(binding.symbols || []).map((symbol) => symbol.name || ""),
      formatAddress(item.start),
      item.start.toString(16),
    ].join(" ").toLowerCase();
  }

  function assignRows() {
    state.rows.clear();
    state.rowCounts.clear();
    for (const layer of atlas.layers) {
      const rowsEnd = [];
      const objects = state.rom.objects
        .filter((item) => item.layer === layer.id)
        .sort((left, right) => left.start - right.start || left.end - right.end);
      for (const item of objects) {
        let row = rowsEnd.findIndex((end) => end <= item.start);
        if (row < 0) {
          row = rowsEnd.length;
          rowsEnd.push(item.end);
        } else {
          rowsEnd[row] = item.end;
        }
        state.rows.set(item.id, row);
      }
      state.rowCounts.set(layer.id, Math.max(1, rowsEnd.length));
    }
  }

  async function setupRom(index, {preserveHash = false, preload = false} = {}) {
    const seq = ++state.loadSeq;
    const nextIndex = clamp(index, 0, atlas.roms.length - 1);
    const summary = atlas.roms[nextIndex];
    if (preload) {
      loader.setPreloader(true, `Loading ${summary.id}`, "Loading flash objects and patch map…", 55);
    }
    const rom = await atlas.ensureRom(summary.id, {showBar: !preload});
    if (seq !== state.loadSeq) return false;
    const binding = rom.architecture;
    if (binding && atlas.chunks.architectures[binding.source]) {
      if (preload) {
        loader.setPreloader(true, `Loading ${summary.id}`, "Loading architecture model…", 82);
      }
      await atlas.ensureArchitecture(binding.source, {showBar: !preload});
      if (seq !== state.loadSeq) return false;
    }
    state.romIndex = nextIndex;
    state.rom = rom;
    state.objectById = new Map(state.rom.objects.map((item) => [item.id, item]));
    state.searchIndex = new Map(state.rom.objects.map((item) => [item.id, searchableText(item)]));
    state.selectedId = null;
    state.query = "";
    state.matches.clear();
    state.orderedMatches = [];
    state.viewStart = 0;
    state.viewEnd = state.rom.size;
    elements.romPicker.value = String(state.romIndex);
    elements.search.value = "";
    elements.searchStatus.textContent = "";
    elements.address.value = "";
    elements.address.setCustomValidity("");
    hideAddressResults();
    elements.addressResults.replaceChildren();
    assignRows();
    renderRomMetadata();
    renderLayerFilters();
    renderWarnings();
    clearDetails(false);
    architecture.setRom(state.rom);
    elements.viewArchitecture.disabled = !architectureAvailable();
    if (state.view === "architecture" && !architectureAvailable()) {
      await showView("address", false);
    }
    if (preserveHash) {
      await restoreHash();
    }
    scheduleRender();
    return true;
  }

  function architectureAvailable() {
    const binding = state.rom?.architecture;
    return Boolean(binding && atlas.chunks.architectures && atlas.chunks.architectures[binding.source]);
  }

  async function showView(view, updateLocation = true) {
    const next = view === "architecture" && architectureAvailable() ? "architecture" : "address";
    const changed = next !== state.view;
    const showArchitecture = next === "architecture";
    if (showArchitecture && state.rom?.architecture) {
      await Promise.all([
        atlas.ensureArchitecture(state.rom.architecture.source),
        atlas.ensureCoverage({showBar: false}),
      ]);
      architecture.setRom(state.rom);
    }
    state.view = next;
    root.dataset.view = next;
    elements.addressView.hidden = showArchitecture;
    elements.viewAddress.setAttribute("aria-selected", String(!showArchitecture));
    elements.viewArchitecture.setAttribute("aria-selected", String(showArchitecture));
    elements.viewAddress.tabIndex = showArchitecture ? -1 : 0;
    elements.viewArchitecture.tabIndex = showArchitecture ? 0 : -1;
    if (showArchitecture) {
      hideAddressResults();
      hideTooltip();
      architecture.activate();
    } else {
      architecture.deactivate();
      scheduleRender();
    }
    if (updateLocation && changed) {
      updateHash(true);
    }
  }

  function renderRomMetadata() {
    document.title = `${state.rom.id} | ROM Atlas`;
    const {rom} = state;
    const id = document.createElement("span");
    id.className = "identity-chip";
    id.textContent = rom.id;
    const secondary = document.createElement("span");
    secondary.className = "identity-secondary";
    secondary.textContent = [rom.layout, rom.identity.memmodel].filter(Boolean).join(" · ");
    elements.romIdentity.replaceChildren(id, secondary);
    elements.romPickerLabel.dataset.fullLabel = [rom.id, secondary.textContent].filter(Boolean).join(" · ");
    renderRomInfo();
    const reviewed = rom.reviewedFunctions;
    const structural = rom.structuralFunctions;
    const percentage = structural ? (100 * reviewed / structural).toFixed(1) + "%" : "N/A";
    const stats = [
      ["Functions", structural.toLocaleString()],
      ["Maps", (rom.counts.maps || 0).toLocaleString()],
      ["Patches", (rom.counts.patches || 0).toLocaleString()],
      ["Reviewed functions", `${reviewed.toLocaleString()} / ${structural.toLocaleString()}`,
        `${reviewed.toLocaleString()} reviewed of ${structural.toLocaleString()} structural functions${structural ? " (" + percentage + ")" : ""}`],
    ];
    elements.headerStats.replaceChildren();
    for (const [label, value, hint] of stats) {
      const wrapper = document.createElement("div");
      const term = document.createElement("dt");
      const definition = document.createElement("dd");
      term.textContent = label;
      definition.textContent = value;
      if (hint) wrapper.title = hint;
      wrapper.append(term, definition);
      elements.headerStats.append(wrapper);
    }
  }

  function infoSection(title, entries) {
    const section = document.createElement("section");
    section.className = "rom-info-section";
    const heading = document.createElement("h2");
    heading.textContent = title;
    const list = document.createElement("dl");
    list.className = "rom-info-list";
    for (const [key, value] of entries) {
      const term = document.createElement("dt");
      const definition = document.createElement("dd");
      term.textContent = infoLabels[key] || key;
      definition.textContent = formatInfoValue(key, value);
      if (proseInfoFields.has(key)) definition.className = "rom-info-prose";
      list.append(term, definition);
    }
    section.append(heading, list);
    return section;
  }

  function renderRomInfo() {
    const rom = state.rom;
    const groups = [
      ["Identity", Object.entries(rom.identity)],
      ["Image", [
        ...Object.entries(rom.registry),
        ["Size", `${formatAddress(rom.size, rom.size)} (${formatBytes(rom.size)})`],
        ["Layout", rom.layout],
        ["Annotation source", rom.metadata["Annotation source"]],
      ]],
    ];
    if (rom.family) {
      groups.push([`Family ${rom.family.key}`, Object.entries(rom.family.fields)]);
      for (const relationship of rom.family.relationships) {
        groups.push([
          `Relationship with ${relationship.family}`,
          Object.entries(relationship).filter(([key]) => key !== "family"),
        ]);
      }
    } else {
      groups.push(["Family", [["Homology family", "none declared"]]]);
    }
    if (rom.warnings?.length) {
      groups.push(["Source warnings", rom.warnings.map((warning, idx) => [`Warning ${idx + 1}`, warning])]);
    }
    elements.romInfoContent.replaceChildren(...groups
      .map(([title, entries]) => [title, entries.filter(([, value]) => value !== "")])
      .filter(([, entries]) => entries.length)
      .map(([title, entries]) => infoSection(title, entries)));
  }

  function renderLayerFilters() {
    elements.layerFilters.replaceChildren();
    for (const layer of atlas.layers) {
      const label = document.createElement("label");
      label.className = "layer-filter";
      label.style.setProperty("--layer-color", layerColors[layer.id]);
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = state.visibleLayers.has(layer.id);
      checkbox.dataset.layer = layer.id;
      const text = document.createElement("span");
      text.textContent = layer.label;
      const count = document.createElement("strong");
      count.textContent = (state.rom.counts[layer.id] || 0).toLocaleString();
      label.append(checkbox, text, count);
      elements.layerFilters.append(label);
    }
  }

  let warningsTimer = null;

  function dismissWarnings() {
    clearTimeout(warningsTimer);
    warningsTimer = null;
    elements.warnings.hidden = true;
  }

  function scheduleWarningsDismiss() {
    clearTimeout(warningsTimer);
    if (elements.warnings.hidden) return;
    warningsTimer = window.setTimeout(() => {
      elements.warnings.hidden = true;
      warningsTimer = null;
    }, 6000);
  }

  function renderWarnings() {
    clearTimeout(warningsTimer);
    warningsTimer = null;
    elements.warningList.replaceChildren();
    if (!state.rom.warnings.length) {
      elements.warnings.hidden = true;
      return;
    }
    for (const warning of state.rom.warnings) {
      const item = document.createElement("li");
      item.textContent = warning;
      elements.warningList.append(item);
    }
    elements.warnings.hidden = false;
    scheduleWarningsDismiss();
  }

  elements.warningsDismiss?.addEventListener("click", dismissWarnings);
  elements.warnings?.addEventListener("pointerenter", () => clearTimeout(warningsTimer));
  elements.warnings?.addEventListener("pointerleave", scheduleWarningsDismiss);
  elements.warnings?.addEventListener("focusin", () => clearTimeout(warningsTimer));
  elements.warnings?.addEventListener("focusout", scheduleWarningsDismiss);

  function objectVisible(item) {
    if (!state.visibleLayers.has(item.layer)) {
      return false;
    }
    if (state.semanticOnly && item.kind === "function-structure") {
      return false;
    }
    return item.end > state.viewStart && item.start < state.viewEnd;
  }

  function scoreMatch(item, query) {
    let score = 100;
    const label = item.label.toLowerCase();
    if (label === query) score -= 45;
    else if (label.startsWith(query)) score -= 30;
    else if (label.includes(query)) score -= 18;
    if (item.reviewed) score -= 5;
    if (item.patch) score -= 2;
    return score;
  }

  const ADDRESS_RESULTS_STEP = 12;
  const RESULT_GROUPS = ["Exact start", "Contains address", "Text matches"];

  function addressMatchGroup(item, address) {
    if (address === null) return 2;
    if (item.start === address) return 0;
    return item.start < address && address < item.end ? 1 : 2;
  }

  function updateSearch(addressOnly = false) {
    state.query = normalizeQuery(elements.search.value);
    state.matches.clear();
    state.orderedMatches = [];
    state.resultLimit = ADDRESS_RESULTS_STEP;
    state.activeResult = -1;
    if (!state.query) {
      elements.searchStatus.textContent = "";
      hideAddressResults();
      scheduleRender();
      return;
    }

    const address = parseAddress(state.query);
    const candidates = [];
    for (const item of state.rom.objects) {
      const group = addressMatchGroup(item, address);
      if (group === 2 && (addressOnly || !state.searchIndex.get(item.id).includes(state.query))) continue;
      state.matches.add(item.id);
      candidates.push({item, group, score: scoreMatch(item, state.query)});
    }
    candidates.sort((left, right) => left.group - right.group || left.score - right.score
      || (left.group === 1 ? (left.item.end - left.item.start) - (right.item.end - right.item.start) : 0)
      || left.item.start - right.item.start);
    state.orderedMatches = candidates;
    state.activeResult = candidates.length ? 0 : -1;
    elements.searchStatus.textContent = `${state.matches.size.toLocaleString()} match${state.matches.size === 1 ? "" : "es"}`;
    renderAddressResults();
    scheduleRender();
  }

  function renderAddressResults() {
    if (!state.query) return;
    const list = elements.addressResults;
    list.replaceChildren();
    let group = null;
    let previousGroup = -1;
    state.orderedMatches.slice(0, state.resultLimit).forEach(({item, group: rank}, index) => {
      if (rank !== previousGroup) {
        previousGroup = rank;
        group = document.createElement("div");
        group.setAttribute("role", "group");
        group.setAttribute("aria-label", RESULT_GROUPS[rank]);
        const heading = document.createElement("div");
        heading.className = "result-group-label";
        heading.textContent = RESULT_GROUPS[rank];
        heading.setAttribute("aria-hidden", "true");
        group.append(heading);
        list.append(group);
      }

      const option = document.createElement("button");
      option.type = "button";
      option.tabIndex = -1;
      option.id = "address-result-" + index;
      option.className = "address-result";
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", String(index === state.activeResult));
      option.addEventListener("mousedown", (event) => event.preventDefault());
      option.addEventListener("click", () => chooseAddressResult(index));

      const name = document.createElement("strong");
      name.textContent = item.label;
      const address = document.createElement("span");
      address.className = "mono address-result-range";
      address.textContent = item.exactExtent ? `${formatAddress(item.start)} - ${formatAddress(item.end)}` : formatAddress(item.start);
      const metadata = document.createElement("span");
      metadata.className = "address-result-meta";
      const kind = document.createElement("span");
      kind.style.color = layerColors[item.layer];
      kind.textContent = item.kind.replaceAll("-", " ");
      const evidence = item.confidence
        || item.binding?.symbols.find((symbol) => symbol.ref === item.binding.reference)?.level;
      const details = document.createElement("span");
      const filtered = !state.visibleLayers.has(item.layer) || (state.semanticOnly && item.kind === "function-structure");
      details.textContent = [evidence ? "Evidence: " + evidence : "No evidence level",
        item.exactExtent ? "" : "Extent unknown", filtered ? "Hidden by filters" : ""].filter(Boolean).join(" · ");
      metadata.append(kind, details);
      option.append(name, address, metadata);
      group.append(option);
    });

    const hasResults = state.orderedMatches.length > 0;
    list.hidden = !hasResults;
    elements.addressResultsEmpty.hidden = hasResults;
    elements.addressResultsMore.hidden = state.resultLimit >= state.orderedMatches.length;
    elements.addressResultsPanel.hidden = false;
    elements.search.setAttribute("aria-expanded", String(hasResults));
    if (hasResults) elements.search.setAttribute("aria-activedescendant", "address-result-" + state.activeResult);
    else elements.search.removeAttribute("aria-activedescendant");
  }

  function hideAddressResults() {
    elements.addressResultsPanel.hidden = true;
    elements.search.setAttribute("aria-expanded", "false");
    elements.search.removeAttribute("aria-activedescendant");
  }

  function setActiveAddressResult(index) {
    if (!state.orderedMatches.length) return;
    state.activeResult = clamp(index, 0, state.orderedMatches.length - 1);
    if (state.activeResult >= state.resultLimit) {
      state.resultLimit = state.activeResult + ADDRESS_RESULTS_STEP;
      renderAddressResults();
    }
    const option = $("address-result-" + state.activeResult);
    if (!option) return;
    elements.addressResults.querySelector('[aria-selected="true"]')?.setAttribute("aria-selected", "false");
    option.setAttribute("aria-selected", "true");
    elements.search.setAttribute("aria-activedescendant", option.id);
    option.scrollIntoView({block: "nearest"});
  }

  function showAddressObjectLayer(item) {
    if (!state.visibleLayers.has(item.layer)) {
      state.visibleLayers.add(item.layer);
      renderLayerFilters();
    }
    if (state.semanticOnly && item.kind === "function-structure") {
      state.semanticOnly = false;
      elements.semanticOnly.checked = false;
    }
  }

  function revealAddressObject(item) {
    showAddressObjectLayer(item);
    selectObject(item.id, true);
  }

  function chooseAddressResult(index) {
    const result = state.orderedMatches[index];
    if (!result) return;
    state.activeResult = index;
    revealAddressObject(result.item);
    hideAddressResults();
  }

  function submitAddressJump() {
    const address = parseAddress(elements.address.value);
    if (address === null || address >= state.rom.size) {
      jumpToAddress(address);
      return;
    }
    const matching = state.rom.objects.filter((item) => addressMatchGroup(item, address) < 2);
    jumpToAddress(address, false);
    if (matching.length > 1) {
      elements.search.value = formatAddress(address);
      updateSearch(true);
      elements.search.focus({preventScroll: true});
    } else if (matching.length === 1) {
      selectObject(matching[0].id);
    }
  }

  function setView(start, end, updateLocation = true) {
    const minimumSpan = Math.min(0x80, state.rom.size);
    let span = clamp(end - start, minimumSpan, state.rom.size);
    let center = (start + end) / 2;
    center = clamp(center, span / 2, state.rom.size - span / 2);
    state.viewStart = Math.max(0, center - span / 2);
    state.viewEnd = Math.min(state.rom.size, state.viewStart + span);
    if (state.viewEnd - state.viewStart < span) {
      state.viewStart = state.viewEnd - span;
    }
    if (updateLocation) {
      updateHash();
    }
    scheduleRender();
  }

  function zoom(factor, anchor = (state.viewStart + state.viewEnd) / 2) {
    const span = state.viewEnd - state.viewStart;
    const nextSpan = clamp(span * factor, 0x80, state.rom.size);
    const ratio = span ? (anchor - state.viewStart) / span : 0.5;
    setView(anchor - nextSpan * ratio, anchor + nextSpan * (1 - ratio));
  }

  function zoomToObject(item) {
    const size = item.end - item.start;
    const span = clamp(Math.max(size * 18, 0x800), 0x800, Math.min(state.rom.size, 0x20000));
    const center = (item.start + item.end) / 2;
    setView(center - span / 2, center + span / 2);
  }

  function jumpToAddress(address, selectContaining = true) {
    if (address === null || address < 0 || address >= state.rom.size) {
      elements.address.setCustomValidity(`Enter an address from ${formatAddress(0)} to ${formatAddress(state.rom.size - 1)}.`);
      elements.address.reportValidity();
      return;
    }
    elements.address.setCustomValidity("");
    const currentSpan = state.viewEnd - state.viewStart;
    const span = currentSpan === state.rom.size ? Math.min(0x10000, state.rom.size) : currentSpan;
    setView(address - span / 2, address + span / 2);
    if (selectContaining) {
      const containing = state.rom.objects
        .filter((item) => item.start <= address && item.end > address)
        .sort((left, right) => {
          const reviewOrder = Number(right.reviewed) - Number(left.reviewed);
          return reviewOrder || (left.end - left.start) - (right.end - right.start);
        });
      if (containing.length) {
        selectObject(containing[0].id, false);
      }
    }
  }

  function updateHash(push = false) {
    if (!state.rom || state.restoring || $("romviz").hidden) return;
    const parameters = new URLSearchParams();
    parameters.set("rom", state.rom.id);
    if (themeChoice !== "system") parameters.set("theme", themeChoice);
    if (state.visibleLayers.size !== atlas.layers.length) parameters.set("layers", [...state.visibleLayers].join(","));
    if (state.semanticOnly) parameters.set("reviewed", "1");
    parameters.set("start", Math.round(state.viewStart).toString(16));
    parameters.set("end", Math.round(state.viewEnd).toString(16));
    if (state.selectedId) {
      parameters.set("object", state.selectedId);
    }
    if (state.view === "architecture") {
      parameters.set("view", "arch");
      for (const [key, value] of architecture.hashParams()) {
        parameters.set(key, value);
      }
    }
    const hash = `#${parameters.toString()}`;
    writeFragment(hash, push);
  }

  async function restoreHash({initial = false} = {}) {
    hideAddressResults();
    const parameters = routeFromFragment();
    const requestedTheme = parameters.get("theme");
    if (requestedTheme && requestedTheme !== themeChoice) applyTheme(requestedTheme);
    state.restoring = true;
    try {
      const requestedRom = parameters.get("rom");
      let index = atlas.roms.findIndex((rom) => rom.id === requestedRom);
      if (index < 0 && !state.rom) {
        const preferred = atlas.roms.findIndex((rom) => rom.id === "JK08A");
        index = preferred >= 0 ? preferred : 0;
      }
      if (!state.rom || (index >= 0 && index !== state.romIndex)) {
        const ready = await setupRom(index >= 0 ? index : 0, {preload: initial});
        if (!ready) return;
      }
      const layers = parameters.get("layers");
      state.visibleLayers = new Set(layers === null ? atlas.layers.map((layer) => layer.id) : layers.split(",").filter(Boolean));
      renderLayerFilters();
      state.semanticOnly = parameters.get("reviewed") === "1";
      elements.semanticOnly.checked = state.semanticOnly;
      const start = Number.parseInt(parameters.get("start"), 16);
      const end = Number.parseInt(parameters.get("end"), 16);
      if (Number.isFinite(start) && Number.isFinite(end) && start < end) setView(start, end, false);
      else setView(0, state.rom.size, false);
      const objectId = parameters.get("object");
      if (objectId && state.objectById.has(objectId)) selectObject(objectId, false);
      else clearDetails(false);
      const targetView = parameters.get("view") === "arch" ? "architecture" : "address";
      if (targetView === "architecture" && state.rom?.architecture) {
        if (initial) {
          loader.setPreloader(true, `Loading ${state.rom.id}`, "Loading cross-layout coverage…", 92);
        }
        await atlas.ensureCoverage({showBar: !initial});
        architecture.setRom(state.rom);
      }
      architecture.restore(parameters);
      await showView(targetView, false);
      document.title = `${state.rom.id} | ROM Atlas`;
    } finally {
      state.restoring = false;
      if (initial) {
        loader.setPreloader(true, "Ready", `${state.rom?.id || "ROM Atlas"} loaded`, 100);
        loader.setPreloader(false);
      }
    }
    updateHash();
  }

  function niceStep(span, plotWidth) {
    const targetTicks = clamp(Math.floor(plotWidth / 115), 3, 9);
    const raw = span / targetTicks;
    const exponent = Math.floor(Math.log2(Math.max(1, raw)));
    const base = 2 ** exponent;
    const multiplier = raw / base;
    if (multiplier <= 1) return base;
    if (multiplier <= 2) return base * 2;
    if (multiplier <= 4) return base * 4;
    return base * 8;
  }

  function laneLayout(height) {
    const axisHeight = 38;
    const activeLayers = atlas.layers.filter((layer) => state.visibleLayers.has(layer.id));
    const totalWeight = activeLayers.reduce((sum, layer) => sum + laneWeights[layer.id], 0) || 1;
    const available = Math.max(100, height - axisHeight - 46);
    const result = new Map();
    let top = axisHeight;
    for (const layer of activeLayers) {
      const laneHeight = available * laneWeights[layer.id] / totalWeight;
      result.set(layer.id, {top, height: laneHeight});
      top += laneHeight;
    }
    return {axisHeight, lanes: result};
  }

  function renderDensity(group, objects, layer, lane, plotLeft, plotWidth, xScale, measure) {
    const binWidth = 2;
    const binCount = Math.max(1, Math.floor(plotWidth / binWidth));
    const bins = new Uint16Array(binCount);
    let maximum = 0;
    for (const item of objects) {
      const index = clamp(Math.floor((xScale(item.start) - plotLeft) / binWidth), 0, binCount - 1);
      bins[index] += 1;
      maximum = Math.max(maximum, bins[index]);
    }
    const y = lane.top + 16;
    const height = Math.max(8, lane.height - 30);
    for (let index = 0; index < bins.length; index += 1) {
      if (!bins[index]) continue;
      const opacity = 0.14 + 0.7 * Math.sqrt(bins[index] / maximum);
      const mark = svgElement("rect", {
        x: plotLeft + index * binWidth,
        y,
        width: binWidth,
        height,
        fill: layerColors[layer.id],
        opacity: opacity.toFixed(3),
      });
      group.append(mark);
    }
    const label = svgElement("text", {
      x: plotLeft + 6,
      y: y + Math.min(height - 3, 13),
      class: "density-label",
    });
    const fullLabel = `${objects.length.toLocaleString()} function marks · density view`;
    setSvgLabel(label, fitSvgLabel(fullLabel, plotWidth - 12, measure), fullLabel);
    group.append(label);
  }

  function renderAddressMap() {
    const svg = elements.addressMap;
    const width = Math.max(1, Math.round(svg.clientWidth));
    const height = Math.max(300, Math.round(svg.clientHeight));
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.replaceChildren();

    const {plotLeft, plotWidth} = mapGeometry(width);
    const measure = svgLabelMetrics(["tick-label", "lane-label", "lane-count", "mark-label", "density-label"]);
    const span = state.viewEnd - state.viewStart;
    const xScale = (address) => plotLeft + (address - state.viewStart) / span * plotWidth;
    const layout = laneLayout(height);

    const plotBottom = height - 46;
    svg.append(svgElement("rect", {width, height: layout.axisHeight, class: "ruler-bg"}));
    let laneNumber = 0;
    for (const lane of layout.lanes.values()) {
      svg.append(svgElement("rect", {
        x: 0, y: lane.top, width, height: lane.height, class: `lane-bg${laneNumber++ % 2 ? " is-alt" : ""}`,
      }));
      svg.append(svgElement("rect", {
        x: 0, y: lane.top, width: plotLeft, height: lane.height, class: "lane-header",
      }));
    }
    svg.append(svgElement("line", {
      x1: plotLeft, y1: 0, x2: plotLeft, y2: plotBottom, class: "axis-line",
    }));
    const laneTitle = svgElement("text", {x: 16, y: 21, class: "lane-count"});
    laneTitle.textContent = "FLASH OFFSET";
    svg.append(laneTitle);

    const step = niceStep(span, plotWidth);
    const firstTick = Math.ceil(state.viewStart / step) * step;
    let previousLabelRight = plotLeft;
    for (let tick = firstTick; tick <= state.viewEnd; tick += step) {
      const x = xScale(tick);
      svg.append(svgElement("line", {
        x1: x,
        y1: layout.axisHeight - 7,
        x2: x,
        y2: plotBottom,
        class: "tick-line",
      }));
      const text = formatAddress(tick);
      const labelWidth = Math.ceil(measure["tick-label"](text));
      const left = clamp(x - labelWidth / 2, plotLeft + 4, plotLeft + plotWidth - labelWidth - 4);
      if (left >= previousLabelRight + 4 && labelWidth + 8 <= plotWidth) {
        const label = svgElement("text", {x:left, y:19, class:"tick-label"});
        label.textContent = text;
        svg.append(label);
        previousLabelRight = left + labelWidth;
      }
    }
    svg.append(svgElement("line", {
      x1: plotLeft,
      y1: layout.axisHeight - 7,
      x2: plotLeft + plotWidth,
      y2: layout.axisHeight - 7,
      class: "axis-line",
    }));

    let visibleCount = 0;
    for (const layer of atlas.layers) {
      const lane = layout.lanes.get(layer.id);
      if (!lane) continue;
      svg.append(svgElement("line", {
        x1: 0,
        y1: lane.top + lane.height,
        x2: width,
        y2: lane.top + lane.height,
        class: "lane-divider",
      }));
      const laneLabel = svgElement("text", {
        x: 24,
        y: lane.top + Math.min(22, lane.height - 6),
        class: "lane-label",
      });
      setSvgLabel(laneLabel, fitSvgLabel(layer.label, plotLeft - 30, measure["lane-label"]), layer.label);
      svg.append(svgElement("circle", {cx: 14, cy: lane.top + Math.min(18, lane.height - 10), r: 3.5, fill: layerColors[layer.id]}), laneLabel);

      const layerObjects = state.rom.objects.filter((item) => item.layer === layer.id && objectVisible(item));
      visibleCount += layerObjects.length;
      const laneCount = svgElement("text", {x: 24, y: lane.top + 37, class: "lane-count"});
      const countLabel = layerObjects.length.toLocaleString() + " in view";
      setSvgLabel(laneCount, fitSvgLabel(countLabel, plotLeft - 30, measure["lane-count"]), countLabel);
      if (lane.height >= 48) svg.append(laneCount);
      const group = svgElement("g", {"data-lane": layer.id});
      svg.append(group);
      const densityMode = layer.id === "structure" && layerObjects.length > 750 && !state.query;
      if (densityMode) {
        renderDensity(group, layerObjects, layer, lane, plotLeft, plotWidth, xScale, measure["density-label"]);
        continue;
      }

      const rowCount = state.rowCounts.get(layer.id) || 1;
      const inset = Math.min(26, lane.height * .33);
      const usableTop = lane.top + inset;
      const usableHeight = Math.max(4, lane.height - inset - 6);
      const maxRows = Math.max(1, Math.floor(usableHeight / 11));
      const rowHeight = usableHeight / Math.min(rowCount, maxRows);
      for (const item of layerObjects) {
        const globalRow = state.rows.get(item.id) || 0;
        const row = globalRow % Math.min(rowCount, maxRows);
        const rawX = xScale(Math.max(item.start, state.viewStart));
        const rawEnd = xScale(Math.min(item.end, state.viewEnd));
        const pointWidth = item.exactExtent ? 1.5 : 3;
        const markWidth = Math.max(pointWidth, rawEnd - rawX);
        const markGap = markWidth >= 8 ? 2 : markWidth >= 4 ? 1 : 0;
        const markX = rawX + markGap / 2;
        const drawnWidth = Math.min(Math.max(pointWidth, markWidth - markGap), plotLeft + plotWidth - markX);
        if (drawnWidth <= 0) continue;
        const markHeight = clamp(rowHeight - 2, 4, 10);
        const y = usableTop + row * rowHeight + Math.max(0, (rowHeight - markHeight) / 2);
        const classes = ["mark"];
        const isMatch = state.matches.has(item.id);
        if (state.query && !isMatch) classes.push("is-muted");
        if (isMatch) classes.push("is-match");
        if (state.selectedId === item.id) classes.push("is-selected");
        const mark = svgElement("rect", {
          x: markX,
          y,
          width: drawnWidth,
          height: markHeight,
          rx: markWidth > 5 ? 1.5 : 0,
          class: classes.join(" "),
          "data-object-id": item.id,
          "data-layer": item.layer,
          "data-kind": item.kind,
          "data-patch": item.patch,
          "data-patch-status": item.patchStatus,
          "aria-label": `${item.label}, ${formatAddress(item.start)}`,
          tabindex: state.selectedId === item.id ? "0" : "-1",
          role: "button",
        });
        group.append(mark);
        if (drawnWidth >= 86 && markHeight >= 8 && !classes.includes("is-muted")) {
          const text = svgElement("text", {
            x: markX + 4,
            y: y + markHeight - 1.5,
            class: "mark-label",
          });
          text.textContent = fitSvgLabel(item.label, drawnWidth - 8, measure["mark-label"]);
          group.append(text);
        }
      }
    }

    const selected = state.objectById.get(state.selectedId);
    if (selected && selected.end > state.viewStart && selected.start < state.viewEnd) {
      const x = xScale(Math.max(selected.start, state.viewStart));
      svg.append(svgElement("line", {
        x1: x,
        y1: layout.axisHeight - 7,
        x2: x,
        y2: plotBottom,
        class: "selection-guide",
      }));
      const lane = layout.lanes.get(selected.layer);
      if (lane && lane.height >= 40 && selected.start >= state.viewStart && objectVisible(selected)) {
        const label = formatAddress(selected.start);
        const left = clamp(x - 108, plotLeft + 4, width - 112);
        const y = lane.top + 4;
        const callout = svgElement("g", {class: "address-callout"});
        callout.append(svgElement("rect", {x: left, y, width: 100, height: 21, rx: 3}));
        const text = svgElement("text", {x: left + 8, y: y + 14});
        text.textContent = label;
        callout.append(text);
        svg.append(callout);
      }
    }

    $("address-footnote").textContent = `${visibleCount.toLocaleString()} objects in view`;
    const extent = document.createElement("span");
    extent.textContent = `${formatAddress(state.viewStart)} - ${formatAddress(state.viewEnd)}`;
    const size = document.createElement("span");
    size.textContent = "· " + formatBytes(Math.round(span));
    elements.viewportLabel.replaceChildren(extent, size);
    elements.addressMapDesc.textContent = `${visibleCount.toLocaleString()} visible objects from ${formatAddress(state.viewStart)} through ${formatAddress(state.viewEnd)}.`;
  }

  function cssColor(name) {
    return getComputedStyle(root).getPropertyValue(name).trim();
  }

  function drawOverview() {
    const canvas = elements.overview;
    const logicalWidth = canvas.clientWidth;
    const logicalHeight = canvas.clientHeight;
    const ratio = window.devicePixelRatio || 1;
    const width = Math.max(1, Math.round(logicalWidth * ratio));
    const height = Math.max(1, Math.round(logicalHeight * ratio));
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    const context = canvas.getContext("2d");
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, logicalWidth, logicalHeight);
    context.fillStyle = cssColor("--bg");
    context.fillRect(0, 0, logicalWidth, logicalHeight);

    const rgb = cssColor("--overview-rgb");
    const pages = state.rom.pageMetrics.pages;
    const pageWidth = logicalWidth / pages.length;
    const plotHeight = logicalHeight - 15;
    const plotTop = 5;
    const entropyFloor = Math.max(plotTop + 6, plotHeight - 7);
    context.beginPath();
    context.moveTo(0, entropyFloor);
    pages.forEach((page, index) => {
      const height = page.erased > .98 ? 1 : Math.max(1, (entropyFloor - plotTop) * page.entropy);
      context.lineTo(index * pageWidth, entropyFloor - height);
    });
    context.lineTo(logicalWidth, entropyFloor);
    context.closePath();
    context.fillStyle = `rgba(${rgb}, .32)`;
    context.fill();
    context.strokeStyle = `rgba(${rgb}, .85)`;
    context.lineWidth = 1;
    context.stroke();

    const patchObjects = state.rom.objects.filter((item) => item.layer === "patches" && !["patch-hook", "patch-anchor", "patch-site"].includes(item.kind));
    for (const item of patchObjects) {
      const x = item.start / state.rom.size * logicalWidth;
      const end = item.end / state.rom.size * logicalWidth;
      context.fillStyle = item.patchStatus === "candidate" ? cssColor("--candidate") : cssColor("--patches");
      context.fillRect(x, entropyFloor + 2, Math.max(1, end - x), 3);
    }

    const viewportX = state.viewStart / state.rom.size * logicalWidth;
    const viewportEnd = state.viewEnd / state.rom.size * logicalWidth;
    context.fillStyle = `rgba(${rgb}, .12)`;
    context.fillRect(viewportX, 2, Math.max(2, viewportEnd - viewportX), plotHeight - 2);
    context.strokeStyle = cssColor("--selection");
    context.lineWidth = 1;
    context.strokeRect(viewportX + 0.5, 2.5, Math.max(1, viewportEnd - viewportX - 1), plotHeight - 3);
    context.fillStyle = cssColor("--selection");
    const handleY = Math.round(plotHeight / 2) - 5;
    context.fillRect(Math.max(0, viewportX - 1), handleY, 3, 11);
    context.fillRect(Math.min(logicalWidth - 3, viewportEnd - 2), handleY, 3, 11);
    canvas.setAttribute("aria-valuenow", String(Math.round((state.viewStart + state.viewEnd) / state.rom.size * 50)));
    canvas.setAttribute("aria-valuetext", `${formatAddress(state.viewStart)} through ${formatAddress(state.viewEnd)}`);

    const selected = state.objectById.get(state.selectedId);
    if (selected) {
      const selectedX = selected.start / state.rom.size * logicalWidth;
      context.strokeStyle = cssColor("--patches");
      context.beginPath();
      context.moveTo(selectedX + 0.5, 0);
      context.lineTo(selectedX + 0.5, plotHeight);
      context.stroke();
    }

    context.fillStyle = cssColor("--muted");
    context.font = `11px ${cssColor("--font-mono")}`;
    context.textBaseline = "bottom";
    const labelY = logicalHeight - 3;
    context.textAlign = "left";
    context.fillText(formatAddress(0), 3, labelY);
    context.textAlign = "right";
    context.fillText(formatAddress(state.rom.size), logicalWidth - 3, labelY);
  }

  function scheduleRender() {
    if (!state.rom || state.framePending || state.view !== "address") return;
    state.framePending = true;
    requestAnimationFrame(() => {
      state.framePending = false;
      if (!state.rom || state.view !== "address") return;
      renderAddressMap();
      drawOverview();
    });
  }

  function badge(text) {
    const item = document.createElement("span");
    item.className = "badge";
    item.textContent = text;
    return item;
  }

  function addressComparisonAction(item, romSummary, symbol) {
    const start = Number.parseInt(symbol.address, 16);
    if (!Number.isFinite(start) || start >= romSummary.size) return null;
    return async () => {
      state.restoring = true;
      try {
        const romIndex = atlas.roms.findIndex((entry) => entry.id === romSummary.id);
        if (romIndex < 0) return;
        const ready = await setupRom(romIndex);
        if (!ready) return;
        const peers = state.rom.objects.filter(
          (peer) => peer.start === start && peer.binding?.meaning === item.binding.meaning
        );
        const target = peers.find((peer) => peer.kind === item.kind) || peers.find((peer) => peer.reviewed) || peers[0];
        if (target) revealAddressObject(target);
        else jumpToAddress(start, true);
      } finally {
        state.restoring = false;
      }
      updateHash(true);
      elements.detailRomComparison.querySelector("summary")?.focus({preventScroll: true});
    };
  }

  function selectObject(objectId, zoomTo = false) {
    const item = state.objectById.get(objectId);
    if (!item) return;
    state.selectedId = item.id;
    if (zoomTo) {
      zoomToObject(item);
    }
    elements.detailsEmpty.hidden = true;
    elements.detailsContent.hidden = false;
    elements.copyReference.hidden = false;
    elements.detailKind.textContent = [atlas.layers.find((layer) => layer.id === item.layer)?.label, item.kind.replaceAll("-", " ")].filter(Boolean).join(" / ");
    elements.detailKind.style.color = layerColors[item.layer];
    elements.detailBadges.style.setProperty("--detail-tone", layerColors[item.layer]);
    state.recent.delete(item.id);
    state.recent.set(item.id, item);
    elements.detailLabel.textContent = item.label;
    elements.detailRange.textContent = `${formatAddress(item.start)} - ${formatAddress(item.end)}`;
    $("detail-size").textContent = item.exactExtent ? formatBytes(item.end - item.start) : "Point mark";
    $("detail-range").title = item.exactExtent ? "End address is exclusive" : "Exact extent is unknown";
    elements.detailBadges.replaceChildren();
    for (const text of [item.confidence, item.patchStatus, item.role, item.exactExtent ? "Exact range" : "Unknown extent"].filter(Boolean)) {
      elements.detailBadges.append(badge(text));
    }
    elements.detailMeta.replaceChildren();
    const metadata = [
      {label: "Start", value: formatAddress(item.start)},
      {label: "End", value: formatAddress(item.end)},
      {label: "Size", value: formatBytes(item.end - item.start)},
      ...item.meta,
      ...(item.binding ? [
        {label: "Meaning", value: item.binding.meaning},
        {label: "Symbol", value: item.binding.reference},
        {label: "Applicable images", value: item.binding.images.length
          ? item.binding.images.join(", ") : "all images of the layout"},
        ...item.binding.symbols.map((symbol) => ({label: symbol.layout,
          value: `${symbol.ref}${symbol.images.length ? ` (${symbol.images.join(", ")})` : ""}`})),
        ...item.binding.statuses.map((status) => ({label: status.layout,
          value: `${status.state}${status.note ? `: ${status.note}` : ""}`})),
        ...item.binding.analogs.map((analog) => ({label: "Analog", value: `${analog.to}: ${analog.note}`})),
      ] : []),
    ];
    for (const entry of metadata) {
      const term = document.createElement("dt");
      const definition = document.createElement("dd");
      term.textContent = entry.label;
      definition.textContent = entry.value;
      elements.detailMeta.append(term, definition);
    }
    const description = item.description || (item.patch ? "This range is recorded in the patch layout." : "");
    elements.detailDescription.textContent = description;
    elements.detailDescription.hidden = !description;
    elements.detailNote.textContent = item.note;
    elements.detailNote.hidden = !item.note;
    $("detail-description-section").hidden = !description && !item.note;
    elements.detailRelated.replaceChildren();
    let relations = item.related;
    $("detail-related-title").textContent = "Related addresses";
    if (!relations.length && item.patch) {
      relations = state.rom.objects.filter((peer) => peer.id !== item.id && peer.patch === item.patch
        && ["patch-code", "patch-data", "patch-hook"].includes(peer.kind))
        .sort((left, right) => Math.abs(left.start - item.start) - Math.abs(right.start - item.start))
        .slice(0, 4).map((peer) => ({label: peer.label.split(": ").at(-1), address: peer.start, id: peer.id}));
      $("detail-related-title").textContent = "Other objects in this patch";
    }
    $("detail-related-section").hidden = !relations.length;
    for (const relation of relations) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = `${formatAddress(relation.address)} · ${relation.label}`;
      button.addEventListener("click", () => {
        if (relation.id) selectObject(relation.id, true);
        else jumpToAddress(relation.address);
      });
      elements.detailRelated.append(button);
    }
    elements.detailSource.textContent = `Source · ${item.source}`;
    const architectureNode = architecture.addressObjectNode(item);
    elements.openArchitecture.hidden = !architectureNode;
    elements.noArchitectureNode.hidden = Boolean(architectureNode);
    elements.detailRomComparison.replaceChildren(
      renderRomComparison(item.binding, atlas.roms, state.rom.id, (rom, symbol) => addressComparisonAction(item, rom, symbol))
    );
    updateHash();
    scheduleRender();
  }

  function clearDetails(updateLocation = true) {
    state.selectedId = null;
    elements.detailsEmpty.hidden = false;
    elements.detailsContent.hidden = true;
    elements.copyReference.hidden = true;
    const recent = $("recent-jumps");
    recent.replaceChildren();
    const jumps = [...state.recent.values()].reverse().filter((item) => state.objectById.has(item.id)).slice(0, 5);
    if (jumps.length) {
      const heading = document.createElement("h3");
      heading.className = "eyebrow";
      heading.textContent = "Recent jumps";
      recent.append(heading);
      for (const item of jumps) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = `${formatAddress(item.start)} · ${item.label}`;
        button.addEventListener("click", () => selectObject(item.id, true));
        recent.append(button);
      }
    }
    if (updateLocation) updateHash();
    scheduleRender();
  }

  setupReferenceCopy(elements.copyReference, () => {
    const item = state.objectById.get(state.selectedId);
    if (!item) return null;
    const visible = item.start >= state.viewStart && item.start < state.viewEnd;
    const start = visible ? state.viewStart : Math.max(0, item.start - 0x400);
    const end = visible ? state.viewEnd : Math.min(state.rom.size, item.end + 0x400);
    const params = new URLSearchParams({
      rom: state.rom.id, object: item.id,
      start: Math.round(start).toString(16), end: Math.round(end).toString(16),
    });
    const address = item.exactExtent
      ? `${formatAddress(item.start)} - ${formatAddress(item.end)} (end exclusive)`
      : formatAddress(item.start);
    return formatRomReference(state.rom, item.kind, item.label, [
      ["ID", item.id], ["Address", address], ["Meaning", item.binding?.meaning],
      ["Symbol", item.binding?.reference], ["Source", item.source],
    ], params);
  });

  function showTooltip(item, event) {
    elements.tooltip.replaceChildren();
    const title = document.createElement("strong");
    const range = document.createElement("span");
    title.textContent = item.label;
    range.textContent = `${formatAddress(item.start)} - ${formatAddress(item.end)}`;
    elements.tooltip.append(title, range);
    placeAtlasTooltip(elements.tooltip, event);
  }

  function hideTooltip() {
    elements.tooltip.hidden = true;
  }

  function mapGeometry(width) {
    const rect = elements.addressMap.getBoundingClientRect();
    const available = width ?? rect.width;
    const plotLeft = available < 520 ? 104 : 120;
    const plotRight = 16;
    return {rect, plotLeft, plotWidth: Math.max(1, available - plotLeft - plotRight)};
  }

  function addressAtClientX(clientX) {
    const geometry = mapGeometry();
    const fraction = clamp((clientX - geometry.rect.left - geometry.plotLeft) / geometry.plotWidth, 0, 1);
    return state.viewStart + fraction * (state.viewEnd - state.viewStart);
  }

  function wheelPixels(value, mode, pageSize) {
    if (mode === 1) return value * 16;
    if (mode === 2) return value * pageSize;
    return value;
  }

  function panByPixels(deltaPixels) {
    const geometry = mapGeometry();
    const span = state.viewEnd - state.viewStart;
    const addressDelta = deltaPixels / geometry.plotWidth * span;
    setView(state.viewStart + addressDelta, state.viewEnd + addressDelta);
  }

  elements.layerFilters.addEventListener("change", (event) => {
    const checkbox = event.target.closest("input[data-layer]");
    if (!checkbox) return;
    if (checkbox.checked) state.visibleLayers.add(checkbox.dataset.layer);
    else state.visibleLayers.delete(checkbox.dataset.layer);
    if (!elements.addressResultsPanel.hidden) renderAddressResults();
    updateHash();
    scheduleRender();
  });

  elements.semanticOnly.addEventListener("change", () => {
    state.semanticOnly = elements.semanticOnly.checked;
    if (!elements.addressResultsPanel.hidden) renderAddressResults();
    updateHash();
    scheduleRender();
  });

  elements.search.addEventListener("input", () => updateSearch());
  for (const event of ["focus", "click"]) {
    elements.search.addEventListener(event, () => {
      if (elements.addressResultsPanel.hidden) renderAddressResults();
    });
  }

  elements.search.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.key === "Escape" && !elements.addressResultsPanel.hidden) {
      event.preventDefault();
      hideAddressResults();
      return;
    }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (!state.orderedMatches.length) return;
      event.preventDefault();
      if (elements.addressResultsPanel.hidden) {
        renderAddressResults();
        setActiveAddressResult(state.activeResult);
      } else {
        setActiveAddressResult(state.activeResult + (event.key === "ArrowDown" ? 1 : -1));
      }
    } else if (event.key === "Enter" && !elements.addressResultsPanel.hidden && state.activeResult >= 0) {
      event.preventDefault();
      chooseAddressResult(state.activeResult);
    }
  });

  elements.addressResultsMore.addEventListener("click", () => {
    const firstNewResult = state.resultLimit;
    state.resultLimit += ADDRESS_RESULTS_STEP;
    renderAddressResults();
    elements.search.focus({preventScroll: true});
    setActiveAddressResult(firstNewResult);
  });
  elements.searchField.addEventListener("focusout", (event) => {
    if (!elements.searchField.contains(event.relatedTarget)) hideAddressResults();
  });
  document.addEventListener("pointerdown", (event) => {
    if (!elements.searchField.contains(event.target)) hideAddressResults();
  });

  elements.address.addEventListener("input", () => elements.address.setCustomValidity(""));
  elements.address.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      submitAddressJump();
    }
  });

  elements.zoomIn.addEventListener("click", () => zoom(0.5));
  elements.zoomOut.addEventListener("click", () => zoom(2));
  elements.fullView.addEventListener("click", () => setView(0, state.rom.size));
  elements.openArchitecture.addEventListener("click", async () => {
    const item = state.objectById.get(state.selectedId);
    const id = architecture.addressObjectNode(item);
    if (!id) return;
    await showView("architecture");
    if (!architecture.openNode(id)) return;
    updateHash(true);
    const heading = $("arch-details").querySelector(".details-heading h2");
    if (heading?.getClientRects().length) {
      heading.tabIndex = -1;
      heading.focus({preventScroll: true});
    } else {
      elements.viewArchitecture.focus({preventScroll: true});
    }
  });
  elements.closeDetails.addEventListener("click", () => {
    clearDetails();
    elements.addressMap.focus();
  });
  elements.addressMap.addEventListener("keydown", (event) => {
    const mark = event.target.closest("[data-object-id]");
    if (mark && ["Enter", " "].includes(event.key)) selectObject(mark.dataset.objectId);
    else if (event.key === "+" || event.key === "=") zoom(.5);
    else if (event.key === "-") zoom(2);
    else if (event.key === "0") setView(0, state.rom.size);
    else if (event.key === "ArrowLeft") panByPixels(-64);
    else if (event.key === "ArrowRight") panByPixels(64);
    else return;
    event.preventDefault();
  });

  elements.addressMap.addEventListener("wheel", (event) => {
    event.preventDefault();
    const geometry = mapGeometry();
    let deltaX = wheelPixels(event.deltaX, event.deltaMode, geometry.rect.width);
    let deltaY = wheelPixels(event.deltaY, event.deltaMode, geometry.rect.height);
    if (event.shiftKey && Math.abs(deltaX) < Math.abs(deltaY)) {
      deltaX = deltaY;
      deltaY = 0;
    }
    const anchor = addressAtClientX(event.clientX);
    if (event.ctrlKey) {
      zoom(Math.exp(deltaY * 0.01), anchor);
    } else if (Math.abs(deltaX) > Math.abs(deltaY)) {
      panByPixels(deltaX);
    } else if (deltaY) {
      zoom(Math.exp(deltaY * 0.0015), anchor);
    }
  }, {passive: false});

  elements.addressMap.addEventListener("gesturestart", (event) => {
    event.preventDefault();
    state.gestureScale = event.scale || 1;
  }, {passive: false});

  elements.addressMap.addEventListener("gesturechange", (event) => {
    event.preventDefault();
    const scale = event.scale || 1;
    const previous = state.gestureScale || scale;
    state.gestureScale = scale;
    zoom(previous / scale, addressAtClientX(event.clientX));
  }, {passive: false});

  elements.addressMap.addEventListener("gestureend", () => {
    state.gestureScale = null;
  });

  elements.addressMap.addEventListener("pointerdown", (event) => {
    const mark = event.target.closest(".mark[data-object-id]");
    if (mark) {
      selectObject(mark.dataset.objectId);
      return;
    }
    const geometry = mapGeometry();
    state.drag = {
      pointerId: event.pointerId,
      clientX: event.clientX,
      start: state.viewStart,
      end: state.viewEnd,
      plotWidth: geometry.plotWidth,
    };
    elements.addressMap.setPointerCapture(event.pointerId);
    elements.addressMap.classList.add("is-dragging");
  });

  elements.addressMap.addEventListener("pointermove", (event) => {
    const mark = event.target.closest(".mark[data-object-id]");
    const fullName = event.target.closest("[data-full-label]")?.dataset.fullLabel;
    if (state.drag) hideTooltip();
    else if (fullName) showAtlasLabel(fullName, event);
    else if (mark) showTooltip(state.objectById.get(mark.dataset.objectId), event);
    else hideTooltip();
    if (!state.drag || state.drag.pointerId !== event.pointerId) return;
    const span = state.drag.end - state.drag.start;
    const delta = (event.clientX - state.drag.clientX) / state.drag.plotWidth * span;
    setView(state.drag.start - delta, state.drag.end - delta);
  });

  function endMapDrag(event) {
    if (!state.drag || state.drag.pointerId !== event.pointerId) return;
    state.drag = null;
    elements.addressMap.classList.remove("is-dragging");
    if (elements.addressMap.hasPointerCapture(event.pointerId)) {
      elements.addressMap.releasePointerCapture(event.pointerId);
    }
  }

  elements.addressMap.addEventListener("pointerup", endMapDrag);
  elements.addressMap.addEventListener("pointercancel", endMapDrag);
  elements.addressMap.addEventListener("pointerleave", hideTooltip);

  function overviewAddress(event) {
    const rect = elements.overview.getBoundingClientRect();
    const fraction = clamp((event.clientX - rect.left) / rect.width, 0, 1);
    return fraction * state.rom.size;
  }

  function centerOverviewAt(address) {
    const span = state.viewEnd - state.viewStart;
    setView(address - span / 2, address + span / 2);
  }

  elements.overview.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    const address = overviewAddress(event);
    const span = state.viewEnd - state.viewStart;
    const slop = state.rom.size / elements.overview.clientWidth * 5;
    const nearStart = Math.abs(address - state.viewStart) < slop;
    const nearEnd = Math.abs(address - state.viewEnd) < slop;
    const edge = nearStart && !nearEnd ? "start" : nearEnd && !nearStart ? "end" : null;
    const offset = !edge && address >= state.viewStart && address <= state.viewEnd ? address - state.viewStart : span / 2;
    state.overviewDrag = {pointerId: event.pointerId, edge, offset, span, start:state.viewStart, end:state.viewEnd};
    elements.overview.setPointerCapture(event.pointerId);
    if (!edge && (address < state.viewStart || address > state.viewEnd)) centerOverviewAt(address);
  });
  elements.overview.addEventListener("pointermove", (event) => {
    const drag = state.overviewDrag;
    if (drag?.pointerId !== event.pointerId) return;
    const address = overviewAddress(event);
    if (drag.edge === "start") setView(Math.min(address, drag.end - 128), drag.end);
    else if (drag.edge === "end") setView(drag.start, Math.max(address, drag.start + 128));
    else setView(address - drag.offset, address - drag.offset + drag.span);
  });
  elements.overview.addEventListener("keydown", (event) => {
    const span = state.viewEnd - state.viewStart;
    if (event.key === "ArrowLeft") centerOverviewAt(state.viewStart + span * .4);
    else if (event.key === "ArrowRight") centerOverviewAt(state.viewStart + span * .6);
    else if (event.key === "Home") setView(0, span);
    else if (event.key === "End") setView(state.rom.size - span, state.rom.size);
    else return;
    event.preventDefault();
  });
  function endOverviewDrag(event) {
    if (state.overviewDrag?.pointerId !== event.pointerId) return;
    state.overviewDrag = null;
    if (elements.overview.hasPointerCapture(event.pointerId)) {
      elements.overview.releasePointerCapture(event.pointerId);
    }
  }
  elements.overview.addEventListener("pointerup", endOverviewDrag);
  elements.overview.addEventListener("pointercancel", endOverviewDrag);

  function addressObjectForNode(rom, selection, address, binding, options = null) {
    const exactIds = [
      options?.addressObjectId,
      ...(options?.addressObjectIds || []),
    ].filter(Boolean);
    if (exactIds.length) {
      if (selection && exactIds.includes(selection.id)) return selection;
      for (const id of exactIds) {
        const found = state.objectById.get(id);
        if (found) return found;
      }
    }
    if (!binding?.reference || !binding.meaning) return null;
    const matches = (item) => item?.start === address && item.binding?.reference === binding.reference
      && item.binding?.meaning === binding.meaning;
    if (matches(selection)) return selection;
    const candidates = rom.objects.filter(matches);
    return candidates.find((item) => item.reviewed) || candidates[0] || null;
  }

  function returnToAddressMap(address, binding, options = null) {
    const previous = state.objectById.get(state.selectedId);
    const target = addressObjectForNode(state.rom, previous, address, binding, options);
    if (!target || target !== previous) {
      state.restoring = true;
      try {
        if (target) {
          showAddressObjectLayer(target);
          selectObject(target.id, true);
        } else {
          if (address < state.viewStart || address >= state.viewEnd) {
            const span = state.viewEnd - state.viewStart;
            setView(address - span / 2, address + span / 2, false);
          }
          elements.address.value = formatAddress(address);
          clearDetails(false);
        }
      } finally {
        state.restoring = false;
      }
    }
    showView("address");
    if (target && elements.detailLabel.getClientRects().length) {
      elements.detailLabel.tabIndex = -1;
      elements.detailLabel.focus({preventScroll: true});
    } else {
      elements.addressMap.focus({preventScroll: true});
    }
  }

  const architecture = window.RomAtlasArchitecture.create({
    atlas,
    showAddress: returnToAddressMap,
    async selectRom(id) {
      const index = atlas.roms.findIndex((rom) => rom.id === id);
      if (index < 0 || index === state.romIndex) return;
      const ready = await setupRom(index);
      if (!ready) return;
      if (state.view === "architecture") {
        await atlas.ensureCoverage({showBar: false});
        architecture.setRom(state.rom);
      }
      updateHash(true);
    },
    updateHash,
  });

  const familyGroups = new Map();
  for (const [index, rom] of atlas.roms.entries()) {
    const option = document.createElement("option");
    const details = [rom.layout, rom.identity.memmodel, rom.identity.submodel].filter(Boolean);
    option.value = String(index);
    option.textContent = [rom.id, ...details].join(" · ");
    if (!rom.family) {
      elements.romPicker.append(option);
      continue;
    }
    let group = familyGroups.get(rom.family.key);
    if (!group) {
      group = document.createElement("optgroup");
      group.label = [rom.identity.memmodel, rom.family.key.replace(/^sh\d+_/, "")].filter(Boolean).join(" · ");
      familyGroups.set(rom.family.key, group);
      elements.romPicker.append(group);
    }
    group.append(option);
  }
  elements.romPickerLabel.hidden = false;
  elements.romPicker.addEventListener("change", async () => {
    const ready = await setupRom(Number(elements.romPicker.value));
    if (ready) updateHash();
  });

  const tabs = [elements.viewAddress, elements.viewArchitecture];
  for (const tab of tabs) {
    tab.addEventListener("click", () => {
      showView(tab === elements.viewArchitecture ? "architecture" : "address");
    });
    tab.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === "Home" ? tabs[0]
        : event.key === "End" ? tabs[tabs.length - 1]
          : tabs[(tabs.indexOf(tab) + 1) % tabs.length];
      if (next.disabled) return;
      next.focus();
      next.click();
    });
  }
  window.addEventListener("hashchange", () => {
    restoreHash();
  });

  const resizeObserver = new ResizeObserver(scheduleRender);
  resizeObserver.observe(elements.addressMap);
  resizeObserver.observe(elements.overview);
  window.addEventListener("atlas-theme", scheduleRender);
  await restoreHash({initial: true});
})().catch((error) => {
  window.RomAtlasLoader?.setPreloader(false);
  const message = $("boot-error");
  message.hidden = false;
  message.textContent = "The atlas data could not be loaded in this browser.";
  console.error(error);
});

