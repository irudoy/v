(() => {
  "use strict";

  const chunks = new Map();
  const waiters = new Map();
  const loading = new Map();

  window.__ROMVIZ_CHUNK__ = function registerChunk(key, payload) {
    chunks.set(key, payload);
    const pending = waiters.get(key);
    if (pending) {
      waiters.delete(key);
      for (const entry of pending) {
        entry.resolve(payload);
      }
    }
  };

  function loadChunk(key, src) {
    if (chunks.has(key)) return Promise.resolve(chunks.get(key));
    if (loading.has(key)) return loading.get(key);
    if (!src) return Promise.reject(new Error(`No chunk path declared for ${key}`));

    const promise = new Promise((resolve, reject) => {
      const list = waiters.get(key) || [];
      const waiter = {resolve, reject};
      list.push(waiter);
      waiters.set(key, list);

      const script = document.createElement("script");
      script.async = true;
      script.src = src;
      script.addEventListener("load", () => {
        if (chunks.has(key)) {
          script.remove();
          return;
        }
        cleanup(new Error(`Chunk ${key} loaded without registering payload`));
      });
      script.addEventListener("error", () => {
        cleanup(new Error(`Failed to load chunk ${key} from ${src}`));
      });

      function cleanup(error) {
        script.remove();
        loading.delete(key);
        const queued = waiters.get(key);
        if (queued) {
          waiters.delete(key);
          for (const item of queued) item.reject(error);
        }
      }

      document.head.append(script);
    });

    loading.set(key, promise);
    promise.then(() => loading.delete(key), () => loading.delete(key));
    return promise;
  }

  function setPreloader(visible, title = "", detail = "", progress = null) {
    const overlay = document.getElementById("atlas-preloader");
    if (!overlay) return;
    if (title) {
      const heading = document.getElementById("preloader-title");
      if (heading) heading.textContent = title;
    }
    if (detail !== undefined) {
      const caption = document.getElementById("preloader-detail");
      if (caption) caption.textContent = detail;
    }
    if (progress !== null) {
      const bar = document.getElementById("preloader-progress");
      if (bar) bar.style.width = `${Math.max(4, Math.min(100, progress))}%`;
    }
    if (!visible) {
      overlay.classList.add("is-hidden");
      overlay.setAttribute("aria-busy", "false");
      window.setTimeout(() => {
        if (overlay.classList.contains("is-hidden")) overlay.hidden = true;
      }, 220);
    } else {
      overlay.hidden = false;
      overlay.classList.remove("is-hidden");
      overlay.setAttribute("aria-busy", "true");
    }
  }

  let busyCount = 0;
  function setLoadingBar(active, message = "") {
    busyCount = Math.max(0, busyCount + (active ? 1 : -1));
    const bar = document.getElementById("atlas-loading-bar");
    const status = document.getElementById("atlas-loading-status");
    if (bar) bar.hidden = busyCount === 0;
    if (status) {
      status.textContent = busyCount > 0 ? message : "";
      status.hidden = busyCount === 0 || !message;
    }
  }

  function compareObjects(left, right) {
    if (left.start !== right.start) return left.start - right.start;
    if (left.end !== right.end) return left.end - right.end;
    if (left.layer !== right.layer) return left.layer < right.layer ? -1 : 1;
    if (left.id !== right.id) return left.id < right.id ? -1 : 1;
    return 0;
  }

  function createStore(manifest) {
    const roms = manifest.roms.map((summary) => ({...summary, _loaded: false}));
    const romIndexById = new Map(roms.map((rom, index) => [rom.id, index]));
    const architectures = {};
    const store = {
      schemaVersion: manifest.schemaVersion,
      buildHash: manifest.buildHash || "",
      layers: manifest.layers,
      roms,
      architectures,
      coverage: null,
      chunks: manifest.chunks,
      isRomLoaded(id) {
        const index = romIndexById.get(id);
        return index !== undefined && Boolean(roms[index]._loaded);
      },
      isArchitectureLoaded(sourceKey) {
        return Boolean(sourceKey && architectures[sourceKey]);
      },
      async ensureRom(id, {showBar = true} = {}) {
        const index = romIndexById.get(id);
        if (index === undefined) throw new Error(`Unknown ROM ${id}`);
        if (roms[index]._loaded) return roms[index];
        const src = manifest.chunks.roms[id];
        if (showBar) setLoadingBar(true, `Loading ${id} data…`);
        try {
          const full = await loadChunk(`rom:${id}`, src);
          let objects = full.objects || [];
          const fnLayout = full.functionsChunk;
          const fnSrc = fnLayout && manifest.chunks.functions?.[fnLayout];
          if (fnSrc) {
            const shared = await loadChunk(`functions:${fnLayout}`, fnSrc);
            const hydrated = shared.map((item) => (
              item.binding
                ? {...item, binding: {...item.binding, image: id}}
                : {...item}
            ));
            objects = [...objects, ...hydrated].sort(compareObjects);
          }
          roms[index] = {...full, objects, _loaded: true};
          return roms[index];
        } finally {
          if (showBar) setLoadingBar(false);
        }
      },
      async ensureArchitecture(sourceKey, {showBar = true} = {}) {
        if (!sourceKey) return null;
        if (architectures[sourceKey]) return architectures[sourceKey];
        const src = manifest.chunks.architectures[sourceKey];
        if (!src) return null;
        if (showBar) setLoadingBar(true, `Loading ${sourceKey} architecture…`);
        try {
          const model = await loadChunk(`arch:${sourceKey}`, src);
          architectures[sourceKey] = model;
          return model;
        } finally {
          if (showBar) setLoadingBar(false);
        }
      },
      async ensureCoverage({showBar = false} = {}) {
        if (store.coverage) return store.coverage;
        const src = manifest.chunks.coverage;
        if (!src) return null;
        if (showBar) setLoadingBar(true, "Loading cross-layout coverage…");
        try {
          const coverage = await loadChunk("coverage", src);
          store.coverage = coverage;
          return coverage;
        } finally {
          if (showBar) setLoadingBar(false);
        }
      },
    };
    return store;
  }

  async function loadManifest() {
    if (chunks.has("manifest")) return chunks.get("manifest");
    const tag = document.querySelector("script[data-romviz-manifest]");
    const src = tag ? tag.getAttribute("data-romviz-manifest") : "data/manifest.js";
    return loadChunk("manifest", src);
  }

  window.RomAtlasLoader = {
    loadChunk,
    loadManifest,
    createStore,
    setPreloader,
    setLoadingBar,
  };
})();
