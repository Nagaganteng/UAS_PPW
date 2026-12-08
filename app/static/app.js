// Interactive Citation Graph & Co-Citation Analyzer Frontend

const CLUSTER_COLORS = [
  "#d95d24", "#2563eb", "#0f766e", "#9333ea", "#ca8a04",
  "#db2777", "#0891b2", "#4f46e5", "#65a30d", "#dc2626",
];

const state = {
  mode: "cocitation_journal",
  view: "graph", // "graph" | "table"
  activeSubtab: "journals",
  data: null,
  nodes: [],
  edges: [],
  nodeMap: new Map(),
  selectedNodeId: null,
  hoveredNodeId: null,
  highlightCluster: null,
  camera: { x: 0, y: 0, zoom: 1 },
  dragNode: null,
  panning: false,
  panStart: { x: 0, y: 0 },
  simRunning: false,
  simTicks: 0,
};

const canvas = document.getElementById("graphCanvas");
const ctx = canvas.getContext("2d");

function clusterColor(node) {
  if (node.is_seed) return "#162238";
  const cid = Math.max(1, node.cluster || 1);
  return CLUSTER_COLORS[(cid - 1) % CLUSTER_COLORS.length];
}

function escapeHtml(s) {
  return String(s || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// ---------------------------------------------------------------------------
// API Fetching
// ---------------------------------------------------------------------------
function getQueryParams() {
  return new URLSearchParams({
    mode: state.mode,
    min_citations: document.getElementById("minCitations").value,
    min_cocitation: document.getElementById("minCocitation").value,
    min_coupling: document.getElementById("minCoupling").value,
    max_nodes: document.getElementById("maxNodes").value,
    keyword: document.getElementById("keywordInput").value.trim(),
  });
}

async function fetchGraph() {
  const params = getQueryParams();
  const res = await fetch(`/api/graph?${params.toString()}`);
  const data = await res.json();
  state.data = data;
  state.selectedNodeId = null;
  document.getElementById("inspector").classList.add("hidden");

  updateSidebar(data);
  prepareSimulation(data);
  if (state.view === "table") renderTableTab();
}

function updateSidebar(data) {
  const s = data.stats || {};
  const ov = data.overview || {};
  document.getElementById("kpiNodes").textContent = s.node_count ?? 0;
  document.getElementById("kpiEdges").textContent = s.edge_count ?? 0;
  document.getElementById("kpiDensity").textContent = s.density ?? 0;
  document.getElementById("kpiModularity").textContent = s.modularity ?? 0;
  document.getElementById("kpiClusters").textContent = s.cluster_count ?? 0;

  document.getElementById("corpusSummary").innerHTML =
    `Studi korpus: <strong>${ov.total_studies || 0}</strong> (${ov.studies_with_references || 0} punya referensi)<br/>` +
    `Tautan referensi: <strong>${ov.total_ref_links || 0}</strong> (${ov.unique_references || 0} unik, ${ov.unique_ref_journals || 0} jurnal)`;

  const topJ = ov.top_journal;
  const topR = ov.top_reference;
  const banner = document.getElementById("topBannerText");
  if (topJ && state.mode === "cocitation_journal") {
    banner.innerHTML = `Jurnal #1: <strong>${escapeHtml(topJ.journal)}</strong> (bobot ko-sitasi: <strong>${topJ.cocitation_weighted_degree}</strong>, dikutip ${topJ.corpus_citations}×)`;
  } else if (topR) {
    banner.innerHTML = `Referensi #1: <strong>${escapeHtml(topR.title.slice(0, 72))}</strong> (ko-sitasi: <strong>${topR.cocitation_weighted_degree}</strong>, dikutip ${topR.corpus_citations}×)`;
  } else {
    banner.textContent = "Belum ada data referensi terekstrak. Klik Ekstrak Referensi.";
  }

  // Cluster Legend
  const listEl = document.getElementById("clusterList");
  listEl.innerHTML = "";
  (data.clusters || []).forEach((c) => {
    const div = document.createElement("div");
    div.className = "cluster-item" + (state.highlightCluster === c.cluster ? " active" : "");
    const color = CLUSTER_COLORS[(c.cluster - 1) % CLUSTER_COLORS.length];
    div.innerHTML = `
      <span class="dot" style="background:${color}"></span>
      <span class="c-name" title="${escapeHtml(c.suggested_label)}">K${c.cluster}: ${escapeHtml(c.suggested_label)}</span>
      <span class="c-count">${c.size}</span>
    `;
    div.onclick = () => {
      state.highlightCluster = state.highlightCluster === c.cluster ? null : c.cluster;
      updateSidebar(state.data);
      draw();
    };
    listEl.appendChild(div);
  });

  // Empty state visibility
  const emptyEl = document.getElementById("emptyState");
  if ((data.nodes || []).length === 0) {
    emptyEl.classList.remove("hidden");
  } else {
    emptyEl.classList.add("hidden");
  }
}

// ---------------------------------------------------------------------------
// Force-Directed Layout & Canvas Renderer
// ---------------------------------------------------------------------------
function prepareSimulation(data) {
  const nodes = (data.nodes || []).map((n, idx) => {
    const angle = (idx / Math.max(1, data.nodes.length)) * Math.PI * 2;
    const cid = (n.cluster || 1) - 1;
    const cx = Math.cos(cid * 1.9) * 140;
    const cy = Math.sin(cid * 1.9) * 140;
    const r = Math.max(6, Math.min(26, 6 + Math.sqrt((n.weighted_degree || 0) + (n.citation_count || 1)) * 2.1));
    return {
      ...n,
      x: cx + Math.cos(angle) * (40 + (idx % 5) * 18),
      y: cy + Math.sin(angle) * (40 + (idx % 5) * 18),
      vx: 0,
      vy: 0,
      radius: r,
    };
  });

  const nodeMap = new Map(nodes.map((n) => [n.id, n]));
  const edges = (data.edges || [])
    .map((e) => ({
      ...e,
      sNode: nodeMap.get(e.source),
      tNode: nodeMap.get(e.target),
    }))
    .filter((e) => e.sNode && e.tNode);

  state.nodes = nodes;
  state.edges = edges;
  state.nodeMap = nodeMap;
  state.camera = { x: 0, y: 0, zoom: nodes.length > 60 ? 0.72 : 0.95 };
  state.simTicks = 0;
  state.simRunning = nodes.length > 0;
  if (state.simRunning) requestAnimationFrame(tickSimulation);
  else draw();
}

function tickSimulation() {
  if (!state.simRunning) return;
  const nodes = state.nodes;
  const edges = state.edges;
  const n = nodes.length;
  const alpha = Math.max(0.03, 0.85 * Math.pow(0.985, state.simTicks));

  // Repulsion (O(N^2) fine up to 350 nodes)
  for (let i = 0; i < n; i++) {
    const a = nodes[i];
    for (let j = i + 1; j < n; j++) {
      const b = nodes[j];
      let dx = b.x - a.x;
      let dy = b.y - a.y;
      let distSq = dx * dx + dy * dy + 0.01;
      let dist = Math.sqrt(distSq);
      let rep = (1800 * alpha) / distSq;
      if (dist < a.radius + b.radius + 14) rep *= 2.2;
      const fx = (dx / dist) * rep;
      const fy = (dy / dist) * rep;
      a.vx -= fx; a.vy -= fy;
      b.vx += fx; b.vy += fy;
    }
  }

  // Spring attraction on edges
  for (const e of edges) {
    const a = e.sNode;
    const b = e.tNode;
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const dist = Math.sqrt(dx * dx + dy * dy) || 1;
    const target = Math.max(45, 115 - Math.min(60, (e.weight || 1) * 8));
    const force = ((dist - target) / dist) * 0.09 * alpha * (1 + Math.log1p(e.weight || 1) * 0.35);
    const fx = dx * force;
    const fy = dy * force;
    a.vx += fx; a.vy += fy;
    b.vx -= fx; b.vy -= fy;
  }

  // Gentle cluster cohesion + centering gravity
  for (const node of nodes) {
    if (node === state.dragNode) continue;
    const cid = (node.cluster || 1) - 1;
    const cx = Math.cos(cid * 1.9) * 85;
    const cy = Math.sin(cid * 1.9) * 85;
    node.vx += (cx - node.x) * 0.012 * alpha;
    node.vy += (cy - node.y) * 0.012 * alpha;
    node.vx *= 0.78;
    node.vy *= 0.78;
    node.x += node.vx;
    node.y += node.vy;
  }

  draw();
  state.simTicks += 1;
  if (state.simTicks < 240) {
    requestAnimationFrame(tickSimulation);
  } else {
    state.simRunning = false;
  }
}

function resizeCanvas() {
  const rect = canvas.parentElement.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.max(1, Math.floor(rect.width * dpr));
  canvas.height = Math.max(1, Math.floor(rect.height * dpr));
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  draw();
}

function screenToWorld(sx, sy) {
  const rect = canvas.getBoundingClientRect();
  return {
    x: (sx - rect.width / 2) / state.camera.zoom - state.camera.x,
    y: (sy - rect.height / 2) / state.camera.zoom - state.camera.y,
  };
}

function draw() {
  const rect = canvas.getBoundingClientRect();
  const w = rect.width;
  const h = rect.height;
  ctx.clearRect(0, 0, w, h);

  ctx.save();
  ctx.translate(w / 2, h / 2);
  ctx.scale(state.camera.zoom, state.camera.zoom);
  ctx.translate(state.camera.x, state.camera.y);

  const focusId = state.hoveredNodeId || state.selectedNodeId;
  const neighborIds = new Set();
  if (focusId) {
    neighborIds.add(focusId);
    for (const e of state.edges) {
      if (e.source === focusId) neighborIds.add(e.target);
      if (e.target === focusId) neighborIds.add(e.source);
    }
  }

  // Draw Edges
  const directed = state.data && state.data.directed;
  for (const e of state.edges) {
    const a = e.sNode;
    const b = e.tNode;
    const isFocusEdge = !focusId || e.source === focusId || e.target === focusId;
    const clusterMatch = !state.highlightCluster || a.cluster === state.highlightCluster || b.cluster === state.highlightCluster;

    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.lineTo(b.x, b.y);
    const weight = e.weight || 1;
    ctx.lineWidth = Math.min(6, 0.8 + Math.sqrt(weight) * 0.9) / Math.sqrt(state.camera.zoom);
    ctx.strokeStyle = isFocusEdge && clusterMatch
      ? (focusId ? "rgba(217, 93, 36, 0.72)" : "rgba(100, 116, 139, 0.34)")
      : "rgba(150, 160, 175, 0.08)";
    ctx.stroke();

    if (directed && isFocusEdge) {
      const angle = Math.atan2(b.y - a.y, b.x - a.x);
      const ax = b.x - Math.cos(angle) * (b.radius + 4);
      const ay = b.y - Math.sin(angle) * (b.radius + 4);
      const len = 7;
      ctx.beginPath();
      ctx.moveTo(ax, ay);
      ctx.lineTo(ax - len * Math.cos(angle - 0.4), ay - len * Math.sin(angle - 0.4));
      ctx.lineTo(ax - len * Math.cos(angle + 0.4), ay - len * Math.sin(angle + 0.4));
      ctx.closePath();
      ctx.fillStyle = "rgba(100, 116, 139, 0.65)";
      ctx.fill();
    }
  }

  // Draw Nodes
  for (const n of state.nodes) {
    const dimmedByFocus = focusId && !neighborIds.has(n.id);
    const dimmedByCluster = state.highlightCluster && n.cluster !== state.highlightCluster;
    const alpha = dimmedByFocus || dimmedByCluster ? 0.16 : 1.0;

    ctx.globalAlpha = alpha;
    ctx.beginPath();
    ctx.arc(n.x, n.y, n.radius, 0, Math.PI * 2);
    ctx.fillStyle = clusterColor(n);
    ctx.fill();

    ctx.lineWidth = n.id === state.selectedNodeId ? 3 : 1.5;
    ctx.strokeStyle = n.id === state.selectedNodeId ? "#facc15" : "#ffffff";
    ctx.stroke();

    // Label important nodes or hovered/selected nodes
    const showLabel =
      n.id === focusId ||
      n.radius >= 12 ||
      state.camera.zoom >= 1.25 ||
      state.nodes.length <= 35;

    if (showLabel && alpha > 0.3) {
      const label = (n.label || "").slice(0, 34) + ((n.label || "").length > 34 ? "…" : "");
      ctx.font = `${n.id === focusId ? "700" : "600"} ${Math.max(9.5, 11 / Math.sqrt(state.camera.zoom))}px Inter, Segoe UI, sans-serif`;
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      ctx.fillStyle = "rgba(255,255,255,0.85)";
      const tw = ctx.measureText(label).width;
      ctx.fillRect(n.x - tw / 2 - 3, n.y + n.radius + 3, tw + 6, 14);
      ctx.fillStyle = "#162238";
      ctx.fillText(label, n.x, n.y + n.radius + 4);
    }
  }
  ctx.globalAlpha = 1.0;
  ctx.restore();
}

// ---------------------------------------------------------------------------
// Canvas Interactions (Hover, Click, Drag, Pan, Zoom)
// ---------------------------------------------------------------------------
function hitTest(wx, wy) {
  for (let i = state.nodes.length - 1; i >= 0; i--) {
    const n = state.nodes[i];
    const dx = wx - n.x;
    const dy = wy - n.y;
    if (dx * dx + dy * dy <= (n.radius + 4) * (n.radius + 4)) return n;
  }
  return null;
}

canvas.addEventListener("mousedown", (ev) => {
  const rect = canvas.getBoundingClientRect();
  const wPos = screenToWorld(ev.clientX - rect.left, ev.clientY - rect.top);
  const hit = hitTest(wPos.x, wPos.y);
  if (hit) {
    state.dragNode = hit;
  } else {
    state.panning = true;
    state.panStart = { x: ev.clientX, y: ev.clientY };
  }
});

window.addEventListener("mousemove", (ev) => {
  const rect = canvas.getBoundingClientRect();
  if (state.dragNode) {
    const wPos = screenToWorld(ev.clientX - rect.left, ev.clientY - rect.top);
    state.dragNode.x = wPos.x;
    state.dragNode.y = wPos.y;
    draw();
    return;
  }
  if (state.panning) {
    const dx = (ev.clientX - state.panStart.x) / state.camera.zoom;
    const dy = (ev.clientY - state.panStart.y) / state.camera.zoom;
    state.camera.x += dx;
    state.camera.y += dy;
    state.panStart = { x: ev.clientX, y: ev.clientY };
    draw();
    return;
  }

  // Hover detection
  if (ev.target !== canvas) return;
  const wPos = screenToWorld(ev.clientX - rect.left, ev.clientY - rect.top);
  const hit = hitTest(wPos.x, wPos.y);
  const tooltip = document.getElementById("hoverTooltip");
  if (hit) {
    state.hoveredNodeId = hit.id;
    tooltip.classList.remove("hidden");
    tooltip.style.left = `${Math.min(rect.width - 320, ev.clientX - rect.left + 14)}px`;
    tooltip.style.top = `${Math.min(rect.height - 95, ev.clientY - rect.top + 14)}px`;
    tooltip.innerHTML = `
      <strong>${escapeHtml(hit.title || hit.label)}</strong>
      <div class="tt-sub">
        ${hit.year ? `${hit.year} · ` : ""}${hit.journal ? escapeHtml(hit.journal) + " · " : ""}
        Klaster K${hit.cluster} · Weighted Degree: <b>${hit.weighted_degree}</b> · Kutipan: <b>${hit.citation_count}</b>
      </div>
    `;
    draw();
  } else {
    if (state.hoveredNodeId) {
      state.hoveredNodeId = null;
      draw();
    }
    tooltip.classList.add("hidden");
  }
});

window.addEventListener("mouseup", (ev) => {
  if (state.dragNode) {
    const rect = canvas.getBoundingClientRect();
    const wPos = screenToWorld(ev.clientX - rect.left, ev.clientY - rect.top);
    const hit = hitTest(wPos.x, wPos.y);
    if (hit && hit.id === state.dragNode.id) {
      openInspector(hit);
    }
    state.dragNode = null;
  }
  state.panning = false;
});

canvas.addEventListener("wheel", (ev) => {
  ev.preventDefault();
  const factor = ev.deltaY < 0 ? 1.12 : 0.89;
  state.camera.zoom = Math.max(0.18, Math.min(4.5, state.camera.zoom * factor));
  draw();
}, { passive: false });

function openInspector(node) {
  state.selectedNodeId = node.id;
  draw();
  const insp = document.getElementById("inspector");
  insp.classList.remove("hidden");
  document.getElementById("inspType").textContent =
    node.is_seed ? "Paper Seed (Korpus)" : node.node_type === "journal" ? "Jurnal / Venue" : "Referensi";
  document.getElementById("inspTitle").textContent = node.title || node.label;

  const metaParts = [];
  if (node.authors) metaParts.push(`Penulis: ${node.authors}`);
  if (node.year) metaParts.push(`Tahun: ${node.year}`);
  if (node.journal && node.node_type !== "journal") metaParts.push(`Jurnal: ${node.journal}`);
  document.getElementById("inspMeta").textContent = metaParts.join(" | ");

  document.getElementById("inspMetrics").innerHTML = `
    <div class="insp-metric-box"><span>Weighted Degree (Ko-sitasi)</span><strong>${node.weighted_degree}</strong></div>
    <div class="insp-metric-box"><span>Degree (Koneksi)</span><strong>${node.degree}</strong></div>
    <div class="insp-metric-box"><span>Kutipan di Korpus</span><strong>${node.citation_count}</strong></div>
    <div class="insp-metric-box"><span>Betweenness (Jembatan)</span><strong>${node.betweenness}</strong></div>
  `;

  document.getElementById("inspLinks").innerHTML = node.doi
    ? `<a href="https://doi.org/${encodeURIComponent(node.doi)}" target="_blank" rel="noopener">Buka DOI: ${escapeHtml(node.doi)} ↗</a>`
    : "";

  // Neighbor list
  const neighbors = [];
  for (const e of state.edges) {
    if (e.source === node.id) neighbors.push({ node: e.tNode, weight: e.weight || 1 });
    else if (e.target === node.id) neighbors.push({ node: e.sNode, weight: e.weight || 1 });
  }
  neighbors.sort((a, b) => b.weight - a.weight);

  const ul = document.getElementById("inspNeighbors");
  ul.innerHTML = "";
  neighbors.slice(0, 20).forEach((nb) => {
    const li = document.createElement("li");
    li.innerHTML = `<span>${escapeHtml((nb.node.title || nb.node.label).slice(0, 68))}</span><span class="neighbor-w">${nb.weight}</span>`;
    li.onclick = () => openInspector(nb.node);
    ul.appendChild(li);
  });
}

// ---------------------------------------------------------------------------
// Analytics Table View
// ---------------------------------------------------------------------------
async function renderTableTab() {
  if (!state.data) return;
  const r = state.data.rankings || {};
  const container = document.getElementById("tableContent");
  const tab = state.activeSubtab;

  if (tab === "journals") {
    const list = r.top_cocited_journals || [];
    const maxW = Math.max(1, ...(list.slice(0, 10).map((x) => x.cocitation_weighted_degree)));
    let html = `<h3>Top Jurnal dengan Ko-Sitasi Tertinggi (Venue Co-Citation)</h3>`;
    html += `<div class="rank-bars">` + list.slice(0, 10).map((j, i) => `
      <div class="bar-row">
        <div class="bar-label" title="${escapeHtml(j.journal)}">${i + 1}. ${escapeHtml(j.journal)}</div>
        <div class="bar-track"><div class="bar-fill" style="width:${(j.cocitation_weighted_degree / maxW) * 100}%"></div></div>
        <div class="bar-val">${j.cocitation_weighted_degree}</div>
      </div>
    `).join("") + `</div>`;
    html += `<table class="data-table"><thead><tr><th>#</th><th>Jurnal / Venue</th><th>Weighted Degree Ko-Sitasi</th><th>Partner Ko-Sitasi</th><th>Total Kutipan Korpus</th><th>Studi Mengutip</th><th>Betweenness</th><th>Klaster</th></tr></thead><tbody>` +
      list.map((j, i) => `<tr><td>${i + 1}</td><td><strong>${escapeHtml(j.journal)}</strong></td><td>${j.cocitation_weighted_degree}</td><td>${j.cocitation_partners}</td><td>${j.corpus_citations}</td><td>${j.citing_studies}</td><td>${j.betweenness}</td><td>K${j.cluster}</td></tr>`).join("") +
      `</tbody></table>`;
    container.innerHTML = html;
  } else if (tab === "journalPairs") {
    const list = r.top_journal_pairs || [];
    container.innerHTML = `<h3>Pasangan Jurnal yang Paling Sering Diko-Sitasi Bersama</h3>
      <table class="data-table"><thead><tr><th>#</th><th>Jurnal A</th><th>Jurnal B</th><th>Bobot Ko-Sitasi (Studi)</th><th>Intensitas Pasangan</th></tr></thead><tbody>` +
      list.map((p, i) => `<tr><td>${i + 1}</td><td><strong>${escapeHtml(p.journal_a)}</strong></td><td><strong>${escapeHtml(p.journal_b)}</strong></td><td>${p.cocitation_weight}</td><td>${p.pair_intensity}</td></tr>`).join("") +
      `</tbody></table>`;
  } else if (tab === "refs") {
    const list = r.top_cocited_references || [];
    container.innerHTML = `<h3>Top Referensi / Paper dengan Ko-Sitasi Tertinggi</h3>
      <table class="data-table"><thead><tr><th>#</th><th>Judul Referensi</th><th>Tahun</th><th>Jurnal</th><th>Weighted Degree</th><th>Kutipan Korpus</th><th>Betweenness</th></tr></thead><tbody>` +
      list.map((x, i) => `<tr><td>${i + 1}</td><td>${x.doi ? `<a href="https://doi.org/${encodeURIComponent(x.doi)}" target="_blank">${escapeHtml(x.title)}</a>` : escapeHtml(x.title)}</td><td>${escapeHtml(x.year)}</td><td>${escapeHtml(x.journal)}</td><td><strong>${x.cocitation_weighted_degree}</strong></td><td>${x.corpus_citations}</td><td>${x.betweenness}</td></tr>`).join("") +
      `</tbody></table>`;
  } else if (tab === "refPairs") {
    const rPairs = r.top_reference_pairs || [];
    const cPairs = r.top_coupled_papers || [];
    container.innerHTML = `<h3>Pasangan Referensi Ko-Sitasi Terkuat (w ≥ 2)</h3>
      <table class="data-table"><thead><tr><th>#</th><th>Referensi A</th><th>Referensi B</th><th>Bobot Ko-Sitasi</th></tr></thead><tbody>` +
      rPairs.slice(0, 25).map((p, i) => `<tr><td>${i + 1}</td><td>${escapeHtml(p.ref_a_title)} <small>(${escapeHtml(p.ref_a_year)})</small></td><td>${escapeHtml(p.ref_b_title)} <small>(${escapeHtml(p.ref_b_year)})</small></td><td><strong>${p.cocitation_weight}</strong></td></tr>`).join("") +
      `</tbody></table><h3 style="margin-top:22px">Hubungan Paper–Paper: Kopling Bibliografis Terkuat</h3>
      <table class="data-table"><thead><tr><th>#</th><th>Paper Korpus A</th><th>Paper Korpus B</th><th>Referensi Bersama (s)</th></tr></thead><tbody>` +
      cPairs.slice(0, 25).map((p, i) => `<tr><td>${i + 1}</td><td>${escapeHtml(p.study_a_title)} (${escapeHtml(p.study_a_year)})</td><td>${escapeHtml(p.study_b_title)} (${escapeHtml(p.study_b_year)})</td><td><strong>${p.shared_references}</strong></td></tr>`).join("") +
      `</tbody></table>`;
  } else if (tab === "studies") {
    const res = await fetch("/api/studies");
    const stData = await res.json();
    container.innerHTML = `<h3>Daftar Studi Korpus (${stData.total} Paper)</h3>
      <table class="data-table"><thead><tr><th>ID</th><th>Judul</th><th>Tahun</th><th>Jurnal</th><th>DOI</th><th>Jml Ref</th><th>Sumber Ekstraksi</th></tr></thead><tbody>` +
      (stData.studies || []).map((s) => `<tr><td>${escapeHtml(s.study_id)}</td><td>${escapeHtml(s.title)}</td><td>${escapeHtml(s.year)}</td><td>${escapeHtml(s.journal)}</td><td>${s.doi ? `<a href="https://doi.org/${encodeURIComponent(s.doi)}" target="_blank">${escapeHtml(s.doi)}</a>` : "-"}</td><td><strong>${s.ref_count || 0}</strong></td><td>${escapeHtml(s.ref_extraction_source || "-")}</td></tr>`).join("") +
      `</tbody></table>`;
  }
}

// ---------------------------------------------------------------------------
// Extraction & Upload Controls
// ---------------------------------------------------------------------------
let pollTimer = null;

async function triggerExtraction() {
  const email = document.getElementById("emailInput").value.trim();
  const fd = new FormData();
  fd.append("email", email);
  fd.append("use_apis", "true");
  const res = await fetch("/api/extract", { method: "POST", body: fd });
  if (!res.ok) {
    const err = await res.json();
    alert(err.detail || "Gagal memulai ekstraksi");
    return;
  }
  startProgressPolling();
}

function startProgressPolling() {
  const toast = document.getElementById("progressToast");
  toast.classList.remove("hidden");
  clearInterval(pollTimer);
  pollTimer = setInterval(async () => {
    const res = await fetch("/api/extract/status");
    const job = await res.json();
    const pct = job.total > 0 ? Math.round((job.progress / job.total) * 100) : 0;
    document.getElementById("progressCounter").textContent = `${job.progress} / ${job.total}`;
    document.getElementById("progressBar").style.width = `${pct}%`;
    document.getElementById("progressMsg").textContent = job.error || job.message || "";
    if (!job.running) {
      clearInterval(pollTimer);
      setTimeout(() => toast.classList.add("hidden"), 2500);
      await fetchGraph();
    }
  }, 800);
}

// ---------------------------------------------------------------------------
// Event Wiring
// ---------------------------------------------------------------------------
document.querySelectorAll(".mode-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".mode-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.mode = btn.dataset.mode;
    state.highlightCluster = null;

    document.getElementById("wrapMinCitations").classList.toggle("hidden", state.mode === "coupling");
    document.getElementById("wrapMinCocitation").classList.toggle("hidden", !state.mode.startsWith("cocitation"));
    document.getElementById("wrapMinCoupling").classList.toggle("hidden", state.mode !== "coupling");
    fetchGraph();
  });
});

["minCitations", "minCocitation", "minCoupling", "maxNodes"].forEach((id) => {
  const el = document.getElementById(id);
  const labelId = "val" + id.charAt(0).toUpperCase() + id.slice(1);
  el.addEventListener("input", () => {
    document.getElementById(labelId).textContent = el.value;
  });
  el.addEventListener("change", fetchGraph);
});

let kwTimer = null;
document.getElementById("keywordInput").addEventListener("input", () => {
  clearTimeout(kwTimer);
  kwTimer = setTimeout(fetchGraph, 280);
});

document.getElementById("btnViewToggle").addEventListener("click", (ev) => {
  const isGraph = state.view === "graph";
  state.view = isGraph ? "table" : "graph";
  document.getElementById("graphView").classList.toggle("hidden", isGraph);
  document.getElementById("tableView").classList.toggle("hidden", !isGraph);
  ev.target.textContent = isGraph ? "Kembali ke Graf" : "Tabel Analisis";
  if (state.view === "table") renderTableTab();
  else resizeCanvas();
});

document.querySelectorAll(".subtab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".subtab").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.activeSubtab = btn.dataset.tab;
    renderTableTab();
  });
});

document.getElementById("btnCloseInspector").addEventListener("click", () => {
  state.selectedNodeId = null;
  document.getElementById("inspector").classList.add("hidden");
  draw();
});

document.getElementById("btnZoomIn").onclick = () => { state.camera.zoom = Math.min(4.5, state.camera.zoom * 1.25); draw(); };
document.getElementById("btnZoomOut").onclick = () => { state.camera.zoom = Math.max(0.18, state.camera.zoom * 0.8); draw(); };
document.getElementById("btnZoomReset").onclick = () => { state.camera = { x: 0, y: 0, zoom: 0.9 }; draw(); };
document.getElementById("btnReheat").onclick = () => { if (state.data) prepareSimulation(state.data); };

document.getElementById("btnExtract").onclick = triggerExtraction;
document.getElementById("btnEmptyExtract").onclick = triggerExtraction;

document.getElementById("btnUploadOpen").onclick = () => document.getElementById("uploadModal").classList.remove("hidden");
document.getElementById("btnCloseModal").onclick = () => document.getElementById("uploadModal").classList.add("hidden");

document.getElementById("btnResetDefault").onclick = async () => {
  await fetch("/api/reset-default", { method: "POST" });
  document.getElementById("uploadModal").classList.add("hidden");
  fetchGraph();
};

document.getElementById("uploadForm").onsubmit = async (ev) => {
  ev.preventDefault();
  const fd = new FormData();
  const fileEl = document.getElementById("fileInput");
  if (fileEl.files.length > 0) fd.append("file", fileEl.files[0]);
  fd.append("text_input", document.getElementById("textInput").value);
  fd.append("email", document.getElementById("emailInput").value);
  fd.append("extract_now", "true");
  const res = await fetch("/api/upload", { method: "POST", body: fd });
  if (!res.ok) {
    const err = await res.json();
    alert(err.detail || "Upload gagal");
    return;
  }
  document.getElementById("uploadModal").classList.add("hidden");
  startProgressPolling();
};

document.getElementById("btnExportGraphml").onclick = () => {
  window.location.href = `/api/export/graphml?${getQueryParams().toString()}`;
};

window.addEventListener("resize", resizeCanvas);

// Init
resizeCanvas();
fetchGraph();
