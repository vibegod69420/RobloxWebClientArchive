(() => {
  "use strict";

  const state = {
    catalog: null,
    filter: "all",
    search: "",
    sort: "newest",
    activeVersion: null,
    activeTab: "overview",
    manifestCache: new Map(),
    diffCache: new Map(),
    vfsQuery: "",
    vfsPrefix: "all",
    vfsPage: 1,
  };

  const els = {
    repoLink: document.getElementById("repo-link"),
    latestDlLink: document.getElementById("latest-dl-link"),
    statTotal: document.getElementById("stat-total"),
    statBreakdown: document.getElementById("stat-breakdown"),
    statLatestVer: document.getElementById("stat-latest-ver"),
    statLatestHash: document.getElementById("stat-latest-hash"),
    statLatestWasm: document.getElementById("stat-latest-wasm"),
    statLatestDate: document.getElementById("stat-latest-date"),
    statTotalSize: document.getElementById("stat-total-size"),
    statUpdated: document.getElementById("stat-updated"),
    searchInput: document.getElementById("search-input"),
    sortSelect: document.getElementById("sort-select"),
    filterPills: document.querySelectorAll(".filter-pills .pill"),
    versionsList: document.getElementById("versions"),
    footerGenerated: document.getElementById("footer-generated"),
    modal: document.getElementById("inspector-modal"),
    modalTitle: document.getElementById("modal-title"),
    modalStatusBadge: document.getElementById("modal-status-badge"),
    modalSubtitle: document.getElementById("modal-subtitle"),
    modalClose: document.getElementById("modal-close"),
    modalTabs: document.querySelectorAll(".modal-tabs .tab-btn"),
    modalBody: document.getElementById("modal-body"),
    toast: document.getElementById("toast"),
  };

  function fmtBytes(bytes) {
    if (bytes === null || bytes === undefined || Number.isNaN(bytes)) return "—";
    const sign = bytes < 0 ? "-" : "";
    let n = Math.abs(bytes);
    if (n < 1024) return `${sign}${n} B`;
    const units = ["KB", "MB", "GB", "TB"];
    let idx = -1;
    do {
      n /= 1024;
      idx++;
    } while (n >= 1024 && idx < units.length - 1);
    return `${sign}${n.toFixed(n >= 100 ? 1 : 2)} ${units[idx]}`;
  }

  function fmtDeltaBytes(delta) {
    if (!delta) return "±0 B";
    return (delta > 0 ? "+" : "") + fmtBytes(delta);
  }

  function fmtNum(n) {
    return typeof n === "number" ? n.toLocaleString("en-US") : "—";
  }

  function fmtDate(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toISOString().replace("T", " ").replace(".000Z", " UTC").replace("Z", " UTC");
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  let toastTimer = null;
  function showToast(msg) {
    els.toast.textContent = msg;
    els.toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      els.toast.hidden = true;
    }, 2400);
  }

  async function copyText(text, label) {
    try {
      await navigator.clipboard.writeText(text);
      showToast(`Copied ${label}`);
    } catch {
      showToast("Clipboard unavailable in this browser");
    }
  }

  async function fetchArchiveAsset(versionHash, filename) {
    // Pages workflow stages archive/ at ./archive/; local dev from docs/ can fall back to ../archive/
    const candidates = [
      `./archive/${versionHash}/${filename}`,
      `../archive/${versionHash}/${filename}`,
    ];
    let lastStatus = 0;
    for (const url of candidates) {
      const resp = await fetch(url);
      if (resp.ok) return { resp, url };
      lastStatus = resp.status;
    }
    throw new Error(`Could not load ${filename} (HTTP ${lastStatus})`);
  }

  function parseFsIndex(text) {
    const lines = text.split(/\r?\n/);
    if (!lines.length || lines[0] !== "rbxfsindex 1") {
      throw new Error("Unsupported WebClient.fsindex.txt header");
    }
    const out = [];
    let prev = "";
    for (let i = 1; i < lines.length; i++) {
      const line = lines[i];
      if (!line) continue;
      const parts = line.split("\t");
      if (parts.length !== 3) continue;
      const plen = Number(parts[0]);
      const path = prev.slice(0, plen) + parts[1];
      prev = path;
      out.push({ path, size: Number(parts[2]) });
    }
    return out;
  }

  async function loadManifestEntries(v) {
    const key = v.versionHash;
    if (state.manifestCache.has(key)) return state.manifestCache.get(key);
    if (!v.manifestFile) return [];
    const { resp } = await fetchArchiveAsset(v.versionHash, v.manifestFile);
    let entries = [];
    if (v.manifestFormat === "fsindex" || v.manifestFile.endsWith(".txt")) {
      entries = parseFsIndex(await resp.text());
    } else {
      entries = await resp.json();
    }
    state.manifestCache.set(key, entries);
    return entries;
  }

  async function loadDiff(v) {
    const key = v.versionHash;
    if (state.diffCache.has(key)) return state.diffCache.get(key);
    if (!v.diffSummary) return null;
    const { resp } = await fetchArchiveAsset(v.versionHash, "manifest-diff.json");
    const data = await resp.json();
    state.diffCache.set(key, data);
    return data;
  }

  function renderStats() {
    const cat = state.catalog;
    const s = cat.stats;
    if (cat.repositoryUrl) {
      els.repoLink.href = cat.repositoryUrl;
    }
    const latest = cat.versions[0];
    if (latest) {
      els.latestDlLink.href = latest.downloads.full.url;
      els.latestDlLink.textContent = `Download ${latest.robloxVersion}`;
      els.statLatestVer.textContent = latest.robloxVersion;
      els.statLatestHash.textContent = latest.versionHash;
      els.statLatestWasm.textContent = fmtBytes(latest.sizes.wasmBytes);
      els.statLatestDate.textContent = `Released ${fmtDate(latest.releaseDate)}`;
    }
    els.statTotal.textContent = fmtNum(s.totalVersions);
    els.statBreakdown.textContent = `${s.completeVersions} complete CDN · ${s.waybackVersions} Wayback`;
    els.statTotalSize.textContent = fmtBytes(s.totalFullZipBytes + s.totalCoreZipBytes);
    els.statUpdated.textContent = `Catalog updated ${fmtDate(cat.generatedAt)}`;
    els.footerGenerated.textContent = `Catalog: ${cat.generatedAt}`;
  }

  function getFilteredVersions() {
    if (!state.catalog) return [];
    const q = state.search.trim().toLowerCase();
    let list = state.catalog.versions.filter((v) => {
      if (state.filter === "complete" && v.status !== "complete") return false;
      if (state.filter === "wayback" && v.source !== "wayback") return false;
      if (state.filter === "fsindex" && v.manifestFormat !== "fsindex") return false;
      if (state.filter === "metadata" && v.manifestFormat !== "metadata") return false;
      if (q) {
        const hay = `${v.versionHash} ${v.robloxVersion} ${v.manifestFile || ""} ${v.releaseDate || ""} ${v.source}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    list = [...list];
    if (state.sort === "oldest") {
      list.sort((a, b) => (a.releaseDate || "").localeCompare(b.releaseDate || ""));
    } else if (state.sort === "wasm-desc") {
      list.sort((a, b) => (b.sizes?.wasmBytes || 0) - (a.sizes?.wasmBytes || 0));
    } else if (state.sort === "files-desc") {
      list.sort((a, b) => (b.counts?.vfsDeclaredFiles || 0) - (a.counts?.vfsDeclaredFiles || 0));
    } else {
      list.sort((a, b) => (b.releaseDate || "").localeCompare(a.releaseDate || ""));
    }
    return list;
  }

  function renderVersions() {
    const list = getFilteredVersions();
    const latestHash = state.catalog.stats.latestVersionHash;

    if (!list.length) {
      els.versionsList.innerHTML = `<div class="empty-state">No archived versions match your current search/filter.</div>`;
      return;
    }

    els.versionsList.innerHTML = list
      .map((v) => {
        const isLatest = v.versionHash === latestHash;
        const isComplete = v.status === "complete";
        const statusClass = isComplete ? "badge-complete" : "badge-partial";
        const statusText = isComplete
          ? "Complete · CDN"
          : v.source === "wayback"
          ? "Partial · Wayback Machine"
          : "Partial";

        const wasmDelta = v.diffSummary?.wasmDelta;
        const wasmDeltaHtml =
          wasmDelta !== undefined && wasmDelta !== null
            ? `<span class="metric-sub ${wasmDelta > 0 ? "delta-pos" : wasmDelta < 0 ? "delta-neg" : ""}">${fmtDeltaBytes(wasmDelta)} vs prev</span>`
            : `<span class="metric-sub">Initial archived build</span>`;

        const diffHtml = v.diffSummary
          ? `<span class="delta-pos">+${fmtNum(v.diffSummary.addedCount)}</span> / <span class="delta-neg">-${fmtNum(v.diffSummary.removedCount)}</span> / <span class="delta-mod">~${fmtNum(v.diffSummary.changedCount)}</span>`
          : `Baseline`;

        const diffSub = v.diffSummary
          ? `vs ${esc(v.diffSummary.previousRobloxVersion)}`
          : `Earliest archived build`;

        const fullDl = v.downloads.full;
        const coreDl = v.downloads.core;

        return `
          <article class="version-card ${isLatest ? "is-latest" : ""}" data-version="${esc(v.versionHash)}">
            <div class="card-top">
              <div>
                <div class="version-id-group">
                  <h2 class="version-num">${esc(v.robloxVersion)}</h2>
                  <button class="hash-chip" data-copy="${esc(v.versionHash)}" data-label="version hash" title="Click to copy version hash">
                    ${esc(v.versionHash)}
                  </button>
                  <div class="badges-row">
                    ${isLatest ? `<span class="badge badge-latest">LATEST</span>` : ""}
                    <span class="badge ${statusClass}">${esc(statusText)}</span>
                    ${v.manifestFile ? `<span class="badge badge-manifest">${esc(v.manifestFile)}</span>` : ""}
                  </div>
                </div>
              </div>
              <div class="release-date">
                <div>Released <span class="mono">${esc(fmtDate(v.releaseDate))}</span></div>
                <div>Archived ${esc(fmtDate(v.archivedAt))}</div>
              </div>
            </div>

            <div class="metrics-strip">
              <div class="metric">
                <span class="metric-label">WebClient.wasm</span>
                <span class="metric-val">${fmtBytes(v.sizes.wasmBytes)}</span>
                ${wasmDeltaHtml}
              </div>
              <div class="metric">
                <span class="metric-label">VFS Assets</span>
                <span class="metric-val">${fmtNum(v.counts.vfsDownloadedFiles)} / ${fmtNum(v.counts.vfsDeclaredFiles)}</span>
                <span class="metric-sub">${fmtBytes(v.sizes.vfsDeclaredBytes)} declared</span>
              </div>
              <div class="metric">
                <span class="metric-label">Core Runtime</span>
                <span class="metric-val">${fmtNum(v.counts.coreFiles)} files</span>
                <span class="metric-sub">${Object.keys(v.coreFiles || {}).filter((k) => k.endsWith(".js")).length} JS · ${v.coreFiles?.["WebClient.wasm"] ? "WASM OK" : "No WASM"}</span>
              </div>
              <div class="metric">
                <span class="metric-label">Manifest Diff</span>
                <span class="metric-val">${diffHtml}</span>
                <span class="metric-sub">${diffSub}</span>
              </div>
            </div>

            ${v.notes ? `<p class="wayback-note">${esc(v.notes)}</p>` : ""}

            <div class="card-actions">
              <div class="download-group">
                <a class="btn btn-primary" href="${esc(fullDl.url)}" rel="noopener">
                  Download Full ZIP
                  <span class="btn-size-tag">${fmtBytes(fullDl.size)}</span>
                </a>
                <a class="btn btn-secondary" href="${esc(coreDl.url)}" rel="noopener">
                  WASM + Core ZIP
                  <span class="btn-size-tag">${fmtBytes(coreDl.size)}</span>
                </a>
              </div>

              <div class="inspect-group">
                <button class="btn btn-ghost btn-sm" data-inspect="${esc(v.versionHash)}">
                  Inspect Files &amp; Diff
                </button>
                <button class="btn btn-ghost btn-sm" data-copy="${esc(fullDl.sha256)}" data-label="Full ZIP SHA-256">
                  Copy SHA-256
                </button>
                <a class="btn btn-ghost btn-sm" href="${esc(v.releasePageUrl)}" target="_blank" rel="noopener">
                  Release
                </a>
              </div>
            </div>
          </article>
        `;
      })
      .join("");
  }

  // Modal Inspector
  function openInspector(versionHash, tab = "overview") {
    const v = state.catalog.versions.find((x) => x.versionHash === versionHash);
    if (!v) return;
    state.activeVersion = v;
    state.activeTab = tab;
    state.vfsQuery = "";
    state.vfsPrefix = "all";
    state.vfsPage = 1;

    els.modalTitle.textContent = `${v.robloxVersion} (${v.versionHash})`;
    const isComplete = v.status === "complete";
    els.modalStatusBadge.className = `badge ${isComplete ? "badge-complete" : "badge-partial"}`;
    els.modalStatusBadge.textContent = isComplete ? "Complete · CDN" : "Partial · Wayback Machine";
    els.modalSubtitle.textContent = `Released ${fmtDate(v.releaseDate)} · Source: ${v.source.toUpperCase()} · ${fmtNum(v.counts.totalDownloadedFiles)} archived files`;

    els.modalTabs.forEach((btn) => {
      const active = btn.dataset.tab === tab;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", String(active));
    });

    els.modal.hidden = false;
    document.body.style.overflow = "hidden";
    renderModalTab();
  }

  function closeInspector() {
    els.modal.hidden = true;
    document.body.style.overflow = "";
  }

  async function renderModalTab() {
    const v = state.activeVersion;
    if (!v) return;
    const tab = state.activeTab;

    if (tab === "overview") {
      const dirs = Object.entries(v.directoryBreakdown || {}).sort((a, b) => b[1].bytes - a[1].bytes);
      const maxBytes = Math.max(1, ...dirs.map(([, d]) => d.bytes));
      const wasmSha = v.coreFiles?.["WebClient.wasm"]?.sha256 || "—";

      els.modalBody.innerHTML = `
        <div class="kv-grid">
          <div class="kv-box">
            <div class="kv-label">Full Archive ZIP (${fmtBytes(v.downloads.full.size)})</div>
            <div class="kv-val">${esc(v.downloads.full.filename)}</div>
            <div class="kv-label" style="margin-top:8px">SHA-256</div>
            <div class="kv-val">${esc(v.downloads.full.sha256)}</div>
          </div>
          <div class="kv-box">
            <div class="kv-label">WASM + Core ZIP (${fmtBytes(v.downloads.core.size)})</div>
            <div class="kv-val">${esc(v.downloads.core.filename)}</div>
            <div class="kv-label" style="margin-top:8px">SHA-256</div>
            <div class="kv-val">${esc(v.downloads.core.sha256)}</div>
          </div>
          <div class="kv-box">
            <div class="kv-label">WebClient.wasm SHA-256 (${fmtBytes(v.sizes.wasmBytes)})</div>
            <div class="kv-val">${esc(wasmSha)}</div>
          </div>
          <div class="kv-box">
            <div class="kv-label">Origin CDN Prefix</div>
            <div class="kv-val">${esc(v.cdnBaseUrl)}</div>
          </div>
        </div>

        <h3 class="diff-section-title">VFS Directory Breakdown (${fmtNum(v.counts.vfsDeclaredFiles)} declared files · ${fmtBytes(v.sizes.vfsDeclaredBytes)})</h3>
        <div class="dir-bars">
          ${dirs
            .map(([name, info]) => {
              const pct = Math.max(2, Math.round((info.bytes / maxBytes) * 100));
              return `
                <div class="dir-bar-row">
                  <span class="mono">/${esc(name)}</span>
                  <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
                  <span class="mono" style="text-align:right">${fmtBytes(info.bytes)} (${fmtNum(info.files)})</span>
                </div>
              `;
            })
            .join("")}
        </div>

        <div style="margin-top:18px;display:flex;gap:10px;flex-wrap:wrap">
          <a class="btn btn-primary btn-sm" href="${esc(v.downloads.full.url)}" rel="noopener">Download Full ZIP</a>
          <a class="btn btn-secondary btn-sm" href="${esc(v.downloads.core.url)}" rel="noopener">Download WASM + Core ZIP</a>
          <a class="btn btn-ghost btn-sm" href="./archive/${esc(v.versionHash)}/download-report.json" target="_blank" rel="noopener">View download-report.json</a>
          <a class="btn btn-ghost btn-sm" href="./archive/${esc(v.versionHash)}/version.json" target="_blank" rel="noopener">View version.json</a>
        </div>
      `;
      return;
    }

    if (tab === "core") {
      const entries = Object.entries(v.coreFiles || {});
      els.modalBody.innerHTML = `
        <p style="margin-top:0;color:var(--text-muted);font-size:0.84rem">
          Core runtime files live at the root of the CDN deployment. Lightweight JS scripts, manifests, and flags are committed directly in Git and viewable below; <code>WebClient.wasm</code> is packaged in both ZIP releases.
        </p>
        <table class="data-table">
          <thead>
            <tr>
              <th>File</th>
              <th>Source</th>
              <th style="text-align:right">Size</th>
              <th>SHA-256 (prefix)</th>
              <th>Raw</th>
            </tr>
          </thead>
          <tbody>
            ${entries
              .map(([name, info]) => {
                const rawCell = info.trackedInGit
                  ? `<a href="./archive/${esc(v.versionHash)}/${esc(name)}" target="_blank" rel="noopener">View</a>`
                  : `<a href="${esc(v.downloads.core.url)}" rel="noopener">In Core ZIP</a>`;
                return `
                  <tr>
                    <td class="path-cell">${esc(name)}</td>
                    <td class="mono">${esc(info.sourceType)}</td>
                    <td class="num">${fmtBytes(info.size)}</td>
                    <td class="mono" title="${esc(info.sha256)}">${esc((info.sha256 || "").slice(0, 16))}…</td>
                    <td>${rawCell}</td>
                  </tr>
                `;
              })
              .join("")}
          </tbody>
        </table>
      `;
      return;
    }

    if (tab === "vfs") {
      els.modalBody.innerHTML = `<div class="loading-state">Loading ${esc(v.manifestFile || "manifest")}…</div>`;
      try {
        const entries = await loadManifestEntries(v);
        renderVfsExplorer(v, entries);
      } catch (err) {
        els.modalBody.innerHTML = `<div class="empty-state">Failed to load manifest: ${esc(err.message)}</div>`;
      }
      return;
    }

    if (tab === "diff") {
      if (!v.diffSummary) {
        els.modalBody.innerHTML = `<div class="empty-state">This is the earliest archived build, so there is no previous version to diff against.</div>`;
        return;
      }
      els.modalBody.innerHTML = `<div class="loading-state">Loading manifest-diff.json…</div>`;
      try {
        const diff = await loadDiff(v);
        renderDiffView(diff);
      } catch (err) {
        els.modalBody.innerHTML = `<div class="empty-state">Failed to load diff: ${esc(err.message)}</div>`;
      }
    }
  }

  function renderVfsExplorer(v, allEntries) {
    const prefixes = ["all", ...Object.keys(v.directoryBreakdown || {}).sort()];
    const q = state.vfsQuery.trim().toLowerCase();
    const filtered = allEntries.filter((e) => {
      if (state.vfsPrefix !== "all" && !e.path.startsWith(`/${state.vfsPrefix}/`)) return false;
      if (q && !e.path.toLowerCase().includes(q)) return false;
      return true;
    });

    const PAGE_SIZE = 100;
    const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
    if (state.vfsPage > totalPages) state.vfsPage = totalPages;
    const start = (state.vfsPage - 1) * PAGE_SIZE;
    const slice = filtered.slice(start, start + PAGE_SIZE);

    els.modalBody.innerHTML = `
      <div class="explorer-toolbar">
        <input id="vfs-search" type="search" value="${esc(state.vfsQuery)}" placeholder="Search ${fmtNum(allEntries.length)} VFS paths (e.g. shaders, Arimo, rbxm, lua)…" />
        <select id="vfs-prefix">
          ${prefixes
            .map((p) => `<option value="${esc(p)}" ${state.vfsPrefix === p ? "selected" : ""}>${p === "all" ? "All directories" : "/" + p}</option>`)
            .join("")}
        </select>
        <span class="mono" style="font-size:0.78rem;color:var(--text-muted)">${fmtNum(filtered.length)} matches</span>
      </div>
      <table class="data-table">
        <thead>
          <tr>
            <th>VFS Path</th>
            <th style="text-align:right">Declared Size</th>
          </tr>
        </thead>
        <tbody>
          ${slice
            .map(
              (e) => `
              <tr>
                <td class="path-cell">${esc(e.path)}</td>
                <td class="num">${fmtBytes(e.size)}</td>
              </tr>`
            )
            .join("")}
        </tbody>
      </table>
      <div class="pager">
        <span>Showing ${filtered.length ? fmtNum(start + 1) : 0}–${fmtNum(Math.min(start + PAGE_SIZE, filtered.length))} of ${fmtNum(filtered.length)}</span>
        <div style="display:flex;gap:8px">
          <button class="btn btn-ghost btn-sm" id="vfs-prev" ${state.vfsPage <= 1 ? "disabled" : ""}>Prev</button>
          <span class="mono" style="align-self:center">Page ${state.vfsPage} / ${totalPages}</span>
          <button class="btn btn-ghost btn-sm" id="vfs-next" ${state.vfsPage >= totalPages ? "disabled" : ""}>Next</button>
        </div>
      </div>
    `;

    const searchEl = document.getElementById("vfs-search");
    searchEl.addEventListener("input", (ev) => {
      state.vfsQuery = ev.target.value;
      state.vfsPage = 1;
      renderVfsExplorer(v, allEntries);
      const nextInput = document.getElementById("vfs-search");
      nextInput.focus();
      nextInput.setSelectionRange(state.vfsQuery.length, state.vfsQuery.length);
    });
    document.getElementById("vfs-prefix").addEventListener("change", (ev) => {
      state.vfsPrefix = ev.target.value;
      state.vfsPage = 1;
      renderVfsExplorer(v, allEntries);
    });
    document.getElementById("vfs-prev").addEventListener("click", () => {
      if (state.vfsPage > 1) {
        state.vfsPage--;
        renderVfsExplorer(v, allEntries);
      }
    });
    document.getElementById("vfs-next").addEventListener("click", () => {
      if (state.vfsPage < totalPages) {
        state.vfsPage++;
        renderVfsExplorer(v, allEntries);
      }
    });
  }

  function renderDiffView(diff) {
    const s = diff.summary;
    const renderList = (items, kind, truncated) => {
      if (!items.length) return `<p style="color:var(--text-dim);font-size:0.82rem">None</p>`;
      return `
        <table class="data-table">
          <thead>
            <tr>
              <th>Path</th>
              <th style="text-align:right">${kind === "changed" ? "Size Change" : "Size"}</th>
            </tr>
          </thead>
          <tbody>
            ${items
              .slice(0, 200)
              .map((it) => {
                if (kind === "changed") {
                  return `<tr><td class="path-cell">${esc(it.path)}</td><td class="num">${fmtBytes(it.oldSize)} &rarr; ${fmtBytes(it.newSize)} (<span class="${it.delta > 0 ? "delta-pos" : "delta-neg"}">${fmtDeltaBytes(it.delta)}</span>)</td></tr>`;
                }
                return `<tr><td class="path-cell">${esc(it.path)}</td><td class="num">${fmtBytes(it.size)}</td></tr>`;
              })
              .join("")}
          </tbody>
        </table>
        ${items.length > 200 || truncated > 0 ? `<p style="color:var(--text-dim);font-size:0.78rem">Showing first 200 entries (${fmtNum(items.length + truncated)} total; download <code>manifest-diff.json</code> for full diff).</p>` : ""}
      `;
    };

    els.modalBody.innerHTML = `
      <div class="kv-grid">
        <div class="kv-box">
          <div class="kv-label">Compared Against</div>
          <div class="kv-val">${esc(diff.previousRobloxVersion)} (${esc(diff.previousVersionHash)})</div>
        </div>
        <div class="kv-box">
          <div class="kv-label">VFS Size Delta / WASM Delta</div>
          <div class="kv-val">VFS: ${fmtDeltaBytes(s.sizeDelta)} · WASM: ${fmtDeltaBytes(s.wasmDelta)}</div>
        </div>
      </div>

      <h3 class="diff-section-title">Core Runtime Changes (${diff.coreDiff.length})</h3>
      ${
        diff.coreDiff.length
          ? `<table class="data-table">
              <thead><tr><th>File</th><th>Change</th><th style="text-align:right">Size</th></tr></thead>
              <tbody>
                ${diff.coreDiff
                  .map(
                    (c) => `
                  <tr>
                    <td class="path-cell">${esc(c.file)}</td>
                    <td class="mono">${esc(c.change)}</td>
                    <td class="num">${fmtBytes(c.oldSize)} &rarr; ${fmtBytes(c.newSize)}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>`
          : `<p style="color:var(--text-dim);font-size:0.82rem">No core runtime file changes.</p>`
      }

      <h3 class="diff-section-title"><span class="delta-pos">+ Added VFS Files (${fmtNum(s.addedCount)})</span></h3>
      ${renderList(diff.added, "added", diff.addedTruncated || 0)}

      <h3 class="diff-section-title"><span class="delta-mod">~ Modified VFS Files (${fmtNum(s.changedCount)})</span></h3>
      ${renderList(diff.changed, "changed", diff.changedTruncated || 0)}

      <h3 class="diff-section-title"><span class="delta-neg">- Removed VFS Files (${fmtNum(s.removedCount)})</span></h3>
      ${renderList(diff.removed, "removed", diff.removedTruncated || 0)}
    `;
  }

  // Event wiring
  els.searchInput.addEventListener("input", (ev) => {
    state.search = ev.target.value;
    renderVersions();
  });

  els.sortSelect.addEventListener("change", (ev) => {
    state.sort = ev.target.value;
    renderVersions();
  });

  els.filterPills.forEach((btn) => {
    btn.addEventListener("click", () => {
      state.filter = btn.dataset.filter;
      els.filterPills.forEach((b) => b.classList.toggle("active", b === btn));
      renderVersions();
    });
  });

  els.versionsList.addEventListener("click", (ev) => {
    const copyBtn = ev.target.closest("[data-copy]");
    if (copyBtn) {
      copyText(copyBtn.dataset.copy, copyBtn.dataset.label || "value");
      return;
    }
    const inspectBtn = ev.target.closest("[data-inspect]");
    if (inspectBtn) {
      openInspector(inspectBtn.dataset.inspect);
    }
  });

  els.modalClose.addEventListener("click", closeInspector);
  els.modal.addEventListener("click", (ev) => {
    if (ev.target === els.modal) closeInspector();
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && !els.modal.hidden) closeInspector();
  });

  els.modalTabs.forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeTab = btn.dataset.tab;
      els.modalTabs.forEach((b) => {
        const active = b === btn;
        b.classList.toggle("active", active);
        b.setAttribute("aria-selected", String(active));
      });
      renderModalTab();
    });
  });

  async function init() {
    try {
      const resp = await fetch("./data/versions.json", { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      state.catalog = await resp.json();
      renderStats();
      renderVersions();
    } catch (err) {
      els.versionsList.innerHTML = `<div class="empty-state">Unable to load <code>data/versions.json</code>: ${esc(err.message)}</div>`;
    }
  }

  init();
})();
