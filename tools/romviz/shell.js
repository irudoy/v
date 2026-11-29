const $ = (id) => document.getElementById(id);
const themeMedia = matchMedia("(prefers-color-scheme: dark)");
const themeChoices = ["system", "light", "dark"];
let themeChoice = "system";
try {
  const saved = localStorage.getItem("rom-atlas-theme");
  if (themeChoices.includes(saved)) themeChoice = saved;
} catch {}

function applyTheme(choice, remember = false) {
  themeChoice = themeChoices.includes(choice) ? choice : "system";
  document.documentElement.dataset.theme = themeChoice === "system" ? (themeMedia.matches ? "dark" : "light") : themeChoice;
  document.querySelectorAll("[data-theme-choice]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.themeChoice === themeChoice));
  });
  if (remember) {
    try { localStorage.setItem("rom-atlas-theme", themeChoice); } catch {}
  }
  window.dispatchEvent(new Event("atlas-theme"));
}

function writeFragment(hash, push = false) {
  if (location.hash === hash) return;
  try {
    if (push) history.pushState(null, "", hash);
    else history.replaceState(null, "", hash);
  } catch {}
}

function atlasIcon(name) {
  const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  icon.setAttribute("class", "od-icon");
  icon.setAttribute("aria-hidden", "true");
  icon.setAttribute("focusable", "false");
  const use = document.createElementNS(icon.namespaceURI, "use");
  use.setAttribute("href", "#i-" + name);
  icon.append(use);
  return icon;
}

function formatRomReference(rom, kind, label, fields, params) {
  const layout = rom.architecture?.layout || rom.layout;
  const base = location.protocol === "https:" || location.protocol === "http:"
    ? location.origin + location.pathname : "";
  return [
    `ROM Atlas | ${kind}: ${label}`,
    `ROM: ${rom.id}${layout ? ` | Layout: ${layout}` : ""}`,
    ...fields.filter(([, value]) => value).map(([key, value]) => `${key}: ${value}`),
    `Open in ROM Atlas: ${base}#${params}`,
  ].join("\n");
}

function setupReferenceCopy(button, getReference) {
  const label = button.querySelector("span");
  const status = $("reference-status");
  let reset;
  button.addEventListener("click", async () => {
    const reference = getReference();
    if (!reference) return;
    status.textContent = "";
    try {
      await navigator.clipboard.writeText(reference);
    } catch {
      const dialog = $("reference-dialog");
      const field = $("reference-text");
      field.value = reference;
      if (!dialog.open) dialog.showModal();
      field.focus();
      field.select();
      return;
    }
    label.textContent = "Copied";
    button.classList.add("is-copied");
    status.textContent = "Reference copied.";
    clearTimeout(reset);
    reset = setTimeout(() => {
      label.textContent = "Copy ref";
      button.classList.remove("is-copied");
    }, 1600);
  });
}

function routeFromFragment() {
  return new URLSearchParams(location.hash.slice(1));
}

function svgLabelMetrics(classes) {
  const namespace = "http://www.w3.org/2000/svg";
  const probe = document.createElementNS(namespace, "svg");
  const sample = document.createElementNS(namespace, "text");
  const context = document.createElement("canvas").getContext("2d");
  probe.setAttribute("aria-hidden", "true");
  probe.style.cssText = "position:absolute;width:0;height:0;visibility:hidden;pointer-events:none";
  probe.append(sample);
  document.body.append(probe);
  const measure = Object.fromEntries(classes.map((className) => {
    sample.setAttribute("class", className);
    const style = getComputedStyle(sample);
    const font = [style.fontStyle, style.fontWeight, style.fontSize, style.fontFamily].join(" ");
    const spacing = parseFloat(style.letterSpacing) || 0;
    const cache = new Map();
    return [className, (text) => {
      if (!cache.has(text)) {
        context.font = font;
        cache.set(text, context.measureText(text).width + Math.max(0, text.length - 1) * spacing);
      }
      return cache.get(text);
    }];
  }));
  probe.remove();
  return measure;
}

function fitSvgLabel(value, width, measure) {
  const text = String(value || "");
  if (measure(text) <= width) return text;
  const ellipsis = "…";
  if (measure(ellipsis) > width) return "";
  const chars = Array.from(text);
  let left = 0;
  let right = chars.length - 1;
  while (left < right) {
    const mid = Math.ceil((left + right) / 2);
    if (measure(chars.slice(0, mid).join("").trimEnd() + ellipsis) <= width) left = mid;
    else right = mid - 1;
  }
  return chars.slice(0, left).join("").trimEnd() + ellipsis;
}

function wrapSvgLabel(value, width, measure) {
  const text = String(value || "").trim();
  if (measure(text) <= width) return [text];
  const words = text.split(/\s+/);
  let first = "";
  while (words.length) {
    const next = first ? first + " " + words[0] : words[0];
    if (measure(next) > width) break;
    first = next;
    words.shift();
  }
  if (!first) return [fitSvgLabel(text, width, measure)];
  return [first, fitSvgLabel(words.join(" "), width, measure)];
}

function placeAtlasTooltip(tooltip, event) {
  tooltip.hidden = false;
  const inset = 12;
  const offset = 14;
  const {width, height} = tooltip.getBoundingClientRect();
  const windowWidth = document.documentElement.clientWidth;
  const windowHeight = document.documentElement.clientHeight;
  const x = event.clientX + offset + width + inset <= windowWidth ? event.clientX + offset : event.clientX - width - offset;
  const y = event.clientY + offset + height + inset <= windowHeight ? event.clientY + offset : event.clientY - height - offset;
  tooltip.style.left = Math.max(inset, Math.min(x, windowWidth - width - inset)) + "px";
  tooltip.style.top = Math.max(inset, Math.min(y, windowHeight - height - inset)) + "px";
}

function setSvgLabel(label, visible, full) {
  label.textContent = visible;
  if (visible && visible !== full) label.dataset.fullLabel = full;
}

function showAtlasLabel(name, point) {
  const tooltip = $("tooltip");
  const text = document.createElement("strong");
  text.textContent = name;
  tooltip.replaceChildren(text);
  placeAtlasTooltip(tooltip, point);
}

function setupLabelTooltips() {
  const root = $("romviz");
  let activeLabel = null;

  function dismiss() {
    if (!activeLabel) return;
    activeLabel = null;
    $("tooltip").hidden = true;
  }

  function reveal(event) {
    const target = event.target.closest("[data-full-label]");
    if (!(target instanceof HTMLElement) || !target.dataset.fullLabel) return;
    const candidates = target.querySelectorAll(".od-truncate, .identity-secondary, .arch-result-label, .arch-result-detail");
    const labels = candidates.length ? [...candidates] : [target];
    const clipped = labels.some((label) => label.scrollWidth > label.clientWidth
      || (label.classList.contains("identity-secondary") && label.clientWidth === 0));
    if (!clipped) return;

    activeLabel = target;
    const anchor = target.getBoundingClientRect();
    const point = event.type === "focusin"
      ? {clientX: anchor.left, clientY: anchor.bottom}
      : event;
    showAtlasLabel(target.dataset.fullLabel, point);
  }

  function leave(event) {
    if (activeLabel?.contains(event.target) && !activeLabel.contains(event.relatedTarget)) dismiss();
  }

  root.addEventListener("pointerover", reveal);
  root.addEventListener("pointerout", leave);
  root.addEventListener("focusin", reveal);
  root.addEventListener("focusout", leave);
  root.addEventListener("pointerdown", dismiss);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") dismiss();
  });
}

function setupShell() {
  setupLabelTooltips();
  const popovers = [...document.querySelectorAll(".top-popover")];
  document.addEventListener("pointerdown", (event) => {
    popovers.forEach((popover) => { if (popover.open && !popover.contains(event.target)) popover.open = false; });
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      popovers.forEach((popover) => {
        if (!popover.open) return;
        popover.open = false;
        popover.querySelector("summary").focus();
      });
      return;
    }
    if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey || $("romviz").hidden
        || event.target.closest?.("input, textarea, select, [contenteditable]")) return;
    event.preventDefault();
    ($("arch-view").hidden ? $("search") : $("arch-search")).focus();
  });
  $("theme-menu").addEventListener("click", (event) => {
    const button = event.target.closest("[data-theme-choice]");
    if (!button) return;
    applyTheme(button.dataset.themeChoice, true);
    const params = new URLSearchParams(location.hash.slice(1));
    if (themeChoice === "system") params.delete("theme");
    else params.set("theme", themeChoice);
    writeFragment("#" + params.toString());
    const menu = $("theme-menu");
    menu.open = false;
    menu.querySelector("summary").focus();
  });

  const configs = {
    address: {id:"details", min:340, max:380, width:344, closed:false},
    arch: {id:"architecture-inspector", min:360, max:400, width:360, closed:false}
  };
  for (const [key, config] of Object.entries(configs)) {
    const panel = $(config.id);
    const workspace = panel.parentElement;
    const separator = panel.querySelector(".inspector-resizer");
    const toggles = [...workspace.querySelectorAll("[data-panel]")];
    function resize(width) {
      config.width = Math.round(Math.max(config.min, Math.min(config.max, width)));
      $("romviz").style.setProperty("--" + key + "-width", config.width + "px");
      separator.setAttribute("aria-valuenow", String(config.width));
    }
    toggles.forEach((button) => button.addEventListener("click", () => {
      config.closed = !config.closed;
      panel.hidden = config.closed;
      workspace.classList.toggle("is-closed", config.closed);
      toggles.forEach((toggle) => toggle.setAttribute("aria-expanded", String(!config.closed)));
      toggles.find((toggle) => toggle.classList.contains("inspector-reopen") === config.closed)?.focus();
    }));
    let drag = null;
    separator.addEventListener("pointerdown", (event) => {
      if (event.button !== 0) return;
      drag = {pointerId:event.pointerId, x:event.clientX, width:config.width};
      separator.setPointerCapture(event.pointerId);
      separator.classList.add("is-resizing");
    });
    separator.addEventListener("pointermove", (event) => {
      if (drag?.pointerId === event.pointerId) resize(drag.width + drag.x - event.clientX);
    });
    separator.addEventListener("lostpointercapture", () => {
      drag = null;
      separator.classList.remove("is-resizing");
    });
    separator.addEventListener("keydown", (event) => {
      const keys = {ArrowLeft:config.width+4, ArrowRight:config.width-4, Home:config.min, End:config.max};
      if (!(event.key in keys)) return;
      event.preventDefault();
      resize(keys[event.key]);
    });
  }
}

const bootParams = new URLSearchParams(location.hash.slice(1));
applyTheme(bootParams.get("theme") || themeChoice);
themeMedia.addEventListener("change", () => {
  if (themeChoice === "system") applyTheme("system");
});
setupShell();

function romComparisonRows(binding, roms, currentId) {
  const ordered = [...roms].sort((left, right) => Number(right.id === currentId) - Number(left.id === currentId));
  return ordered.map((rom) => {
    const layout = rom.architecture?.layout || rom.layout;
    const symbols = binding.symbols.filter((symbol) => symbol.layout === layout);
    const symbol = symbols.find((entry) => !entry.images.length || entry.images.includes(rom.id));
    const recorded = binding.statuses.find((entry) => entry.layout === layout);
    if (symbol) return {rom, symbol, state: "Bound", note: symbol.ref};
    if (symbols.length) {
      const images = [...new Set(symbols.flatMap((entry) => entry.images))];
      return {rom, state: "Image excluded", note: "Symbol applies to " + images.join(", ")};
    }
    if (recorded) {
      const note = [recorded.note, recorded.stale ? "Stale search" : ""].filter(Boolean).join(" · ");
      const state = recorded.state[0].toUpperCase() + recorded.state.slice(1);
      return {rom, state, note};
    }
    return {rom, state: "No record", note: "No binding or status is recorded for this layout."};
  });
}

function renderRomComparison(binding, roms, currentId, actionFor) {
  if (!binding?.meaning) {
    const empty = document.createElement("p");
    empty.className = "detail-copy secondary rom-compare-empty";
    empty.textContent = "No cross-ROM meaning is registered for this object.";
    return empty;
  }
  const rows = romComparisonRows(binding, roms, currentId);
  const details = document.createElement("details");
  details.className = "rom-compare";
  details.open = true;
  const summary = document.createElement("summary");
  const count = document.createElement("span");
  count.className = "badge mono";
  count.textContent = rows.filter((row) => row.symbol).length + " / " + rows.length + " bound";
  summary.append("Compare ROMs", count);

  const scroll = document.createElement("div");
  scroll.className = "rom-compare-scroll";
  scroll.tabIndex = 0;
  scroll.setAttribute("role", "region");
  scroll.setAttribute("aria-label", "Cross-ROM bindings");
  const table = document.createElement("table");
  const caption = table.createCaption();
  caption.className = "sr-only";
  caption.textContent = "Bindings for " + (binding.name || binding.meaning);
  const heading = table.createTHead().insertRow();
  for (const label of ["ROM", "Address", "Level", "Binding"]) {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = label;
    heading.append(cell);
  }
  const body = table.createTBody();
  for (const {rom, symbol, state, note} of rows) {
    const row = body.insertRow();
    const romCell = document.createElement("th");
    romCell.scope = "row";
    romCell.className = "mono";
    const current = rom.id === currentId;
    if (current) row.setAttribute("aria-current", "true");
    const onOpen = symbol && !current ? actionFor(rom, symbol) : null;
    if (onOpen) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "rom-compare-link";
      button.textContent = rom.id;
      button.setAttribute("aria-label", "Open on " + rom.id);
      button.addEventListener("click", onOpen);
      romCell.append(button);
    } else {
      romCell.textContent = rom.id;
    }
    row.append(romCell);

    const address = row.insertCell();
    address.className = "mono rom-compare-address";
    address.textContent = symbol ? "0x" + symbol.address.toUpperCase().padStart(8, "0") : "–";
    const level = row.insertCell();
    level.textContent = symbol?.level || "–";
    const status = row.insertCell();
    status.textContent = state;
    status.dataset.state = state;
    if (note) status.title = note;
  }
  scroll.append(table);
  details.append(summary, scroll);
  return details;
}
