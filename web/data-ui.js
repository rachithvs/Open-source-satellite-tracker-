/* Phase 3 UI: data search, downloads with live progress, manifests, AOI clips, API-key vault. */
{
const { viewer, state, getJSON, API, COLOR, LABEL, esc, authed, apiToken, showTab } = window.EOApp;
const $ = id => document.getElementById(id);
const fmtBytes = b => b == null ? "?" : b < 1e6 ? `${(b / 1e3).toFixed(0)} kB` : b < 1e9 ? `${(b / 1e6).toFixed(1)} MB` : `${(b / 1e9).toFixed(2)} GB`;
const NEEDS = { cmr: "earthdata", cdse: "cdse", bhoonidhi: "bhoonidhi", planetary: null };
const dataRoot = $("data-root"), keysRoot = $("keys-root");
let keys = [], sources = {}, missions = [], results = null, footprints = [], caps = {}, formShown = false;

// ------------------------------------------------------------------ keys tab
async function loadKeys() {
  try { keys = await getJSON(`${API}/keys`); renderKeys(); }
  catch (e) { if (e.status === 401) renderTokenGate(); else keysRoot.innerHTML = `<p class="pp-err">${esc(e.message)}</p>`; }
}
function renderTokenGate(msg) {
  keysRoot.innerHTML = `<h2>Server access token</h2><p class="muted">This server requires its API token (SATPLAT_API_TOKEN) for keys and downloads.</p>
    <form class="pp-form" id="tok-form"><label>Token<input type="password" name="t" autocomplete="off"></label><button class="primary">Unlock</button></form>${msg ? `<p class="pp-err">${esc(msg)}</p>` : ""}`;
  $("tok-form").onsubmit = e => { e.preventDefault(); try { sessionStorage.setItem("satplat-token", e.target.t.value); } catch {} loadKeys(); };
}
function renderKeys() {
  keysRoot.innerHTML = `<h2>API keys</h2>
    <p class="muted">Keys are encrypted on the server (AES-256-GCM) and never sent back to the browser. Only the last 4 characters are shown.</p>
    ${keys.map(k => `<details class="key ${k.configured ? "set" : ""}" ${k.expiring_soon || (k.configured && k.last_test_ok === false) ? "open" : ""}>
      <summary><span class="dot" style="background:${k.configured ? (k.last_test_ok === false ? "#ff6b6b" : "#4ade80") : "#55707a"}"></span>
        <strong>${esc(k.label)}</strong> <span class="muted">${k.configured ? `saved${k.hint ? " …" + esc(k.hint) : ""}${k.days_left != null ? ` · ${k.days_left < 0 ? "expired" : Math.floor(k.days_left) + " days left"}` : ""}` : "not set"}</span></summary>
      <p class="muted">${esc(k.note)} <a href="${esc(k.help_url)}" target="_blank" rel="noopener">How to get it</a></p>
      ${k.last_test_msg ? `<p class="${k.last_test_ok ? "" : "pp-err"}">Last test: ${esc(k.last_test_msg)}</p>` : ""}
      <form class="pp-form" data-provider="${esc(k.provider)}">
        ${[...k.fields, ...k.optional].map(f => `<label>${esc(f.replace("_", " "))}${k.optional.includes(f) ? " (optional)" : ""}
          <input name="${esc(f)}" type="${/pass|secret|token|key/.test(f) ? "password" : "text"}" autocomplete="off" ${k.fields.includes(f) && !k.configured ? "required" : ""}></label>`).join("")}
        <div class="pp-row"><button class="primary" type="submit">${k.configured ? "Replace" : "Save"} and test</button>
          ${k.configured ? `<button type="button" data-act="test">Test</button><button type="button" data-act="delete">Delete</button>` : ""}</div>
      </form></details>`).join("")}
    <h3>Orbital elements</h3>
    <div id="elem-status" class="muted">Loading...</div>
    <div class="pp-row" style="margin-top:8px"><button type="button" id="elem-refresh">Refresh now</button>
      <label class="file-btn">Import TLE file<input type="file" id="elem-file" accept=".tle,.txt,.3le" hidden></label></div>
    <p class="muted" style="font-size:12px">If CelesTrak is blocked on your network the app falls back to Space-Track (save its key above), SatNOGS and the TLE API. You can also download a TLE file in any browser that can reach a source and import it here.</p>`;
  loadElemStatus();
}
async function loadElemStatus() {
  const el = $("elem-status"); if (!el) return;
  try {
    const m = await getJSON(`${API}/meta/sources`), e = m.elements;
    el.innerHTML = `<strong>${m.tracked}</strong> of ${m.assets} catalogue satellites tracked · source: ${esc(e.source)}${e.fetched_at ? ` · fetched ${esc(new Date(e.fetched_at).toLocaleString())}` : ""}
      · GNSS transmitters: ${m.gnss_transmitters}${e.last_error ? `<br><span class="pp-err">${esc(e.last_error)}</span>` : ""}${m.unresolved.length ? `<br>Not matched: ${m.unresolved.map(esc).join(", ")}` : ""}`;
  } catch (err) { el.textContent = err.message; }
}
keysRoot.addEventListener("change", async e => {
  if (e.target.id !== "elem-file" || !e.target.files[0]) return;
  const el = $("elem-status"); el.textContent = "Importing...";
  try { const r = await getJSON(`${API}/admin/import-tle`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: await e.target.files[0].text() }) });
    el.textContent = `Imported ${r.imported} element sets. Reload the page to see them on the globe.`; setTimeout(loadElemStatus, 1500); }
  catch (err) { el.innerHTML = `<span class="pp-err">${esc(err.message)}</span>`; }
});
keysRoot.addEventListener("submit", async e => {
  e.preventDefault();
  const f = e.target, p = f.dataset.provider;
  const fields = Object.fromEntries([...new FormData(f)].filter(([, v]) => v));
  try { await getJSON(`${API}/keys/${p}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ fields }) }); }
  catch (err) { alertIn(f, err.message); return; }
  loadKeys();
});
keysRoot.addEventListener("click", async e => {
  if (e.target.id === "elem-refresh") {
    const el = $("elem-status"); el.textContent = "Fetching from all sources (can take a minute)...";
    try { const r = await getJSON(`${API}/admin/refresh?force=true`, { method: "POST" });
      el.textContent = r.updated ? `Updated from ${r.source}: ${r.tracked} satellites tracked. Reload the page to see them.` : `Not updated: ${r.last_error || "no change"}`;
      setTimeout(loadElemStatus, 2500); }
    catch (err) { el.innerHTML = `<span class="pp-err">${esc(err.message)}</span>`; }
    return;
  }
  const b = e.target.closest("[data-act]"); if (!b) return;
  const p = b.closest("form").dataset.provider;
  b.disabled = true;
  try {
    if (b.dataset.act === "test") await getJSON(`${API}/keys/${p}/test`, { method: "POST" });
    else await getJSON(`${API}/keys/${p}`, { method: "DELETE" });
  } catch (err) { alertIn(b.closest("form"), err.message); }
  loadKeys();
});
const alertIn = (el, msg) => { const p = document.createElement("p"); p.className = "pp-err"; p.textContent = msg; el.appendChild(p); };

// ------------------------------------------------------------------ data search
function renderDataForm(pre = {}) {
  formShown = true;
  const today = new Date(), back = new Date(Date.now() - 30 * 864e5);
  const iso = d => d.toISOString().slice(0, 10);
  const t = state.target;
  const byCat = {};
  for (const m of missions) (byCat[m.category] = byCat[m.category] || []).push(m);
  dataRoot.innerHTML = `
    <form class="pp-form" id="data-form">
      <p class="muted pp-hint" style="margin:0">${t ? `Searching around the target ${t.lat.toFixed(4)}°, ${t.lon.toFixed(4)}°.` : "Click the globe or search a place to set the location."}</p>
      <div class="pp-row"><label>Area<select name="area"><option value="point">Target point</option><option value="5">Target ±5 km</option><option value="25">Target ±25 km</option><option value="100">Target ±100 km</option></select></label>
        <label>Max cloud %<input name="cloud" type="number" min="0" max="100" placeholder="any"></label></div>
      <div class="pp-row"><label>From<input name="start" type="date" value="${pre.start || iso(back)}" required></label><label>To<input name="end" type="date" value="${pre.end || iso(today)}" required></label></div>
      <fieldset class="pp-cats"><legend>Missions with searchable data</legend>
        ${Object.entries(byCat).map(([c, ms]) => ms.map(m => `<label class="pp-chip" title="${esc((sources[m.id] || []).join(", "))}"><input type="checkbox" name="m" value="${esc(m.id)}" ${(pre.missions || []).includes(m.id) ? "checked" : ""}>
          <span class="sw" style="background:${COLOR[c]}"></span>${esc(m.name)}</label>`).join("")).join("")}
      </fieldset>
      <button class="primary" type="submit">Search data</button>
    </form>
    <div id="data-out" class="pp-out"></div>
    <h3>Downloads</h3><div id="jobs" class="jobs"><p class="muted">No downloads yet.</p></div>`;
  $("data-form").onsubmit = search;
  loadJobs();
}

function areaGeometry(area) {
  const t = state.target;
  if (!t) return null;
  if (area === "point") return { type: "Point", coordinates: [t.lon, t.lat] };
  const km = +area, dlat = km / 111.2, dlon = km / (111.2 * Math.max(0.1, Math.cos(t.lat * Math.PI / 180)));
  return { type: "Polygon", coordinates: [[[t.lon - dlon, t.lat - dlat], [t.lon + dlon, t.lat - dlat], [t.lon + dlon, t.lat + dlat], [t.lon - dlon, t.lat + dlat], [t.lon - dlon, t.lat - dlat]]] };
}

async function search(e) {
  e.preventDefault();
  const f = e.target, out = $("data-out");
  const geometry = state.aoi?.geometry || areaGeometry(f.area.value);
  if (!geometry) { out.innerHTML = `<p class="pp-err">Set a target on the globe first.</p>`; return; }
  const ms = [...f.querySelectorAll("input[name=m]:checked")].map(i => i.value);
  if (!ms.length) { out.innerHTML = `<p class="pp-err">Pick at least one mission.</p>`; return; }
  out.innerHTML = `<p class="muted">Searching ${ms.length} mission(s)...</p>`;
  try {
    results = await getJSON(`${API}/discover`, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ geometry, start: f.start.value + "T00:00:00Z", end: f.end.value + "T23:59:59Z", missions: ms,
        max_cloud: f.cloud.value ? +f.cloud.value : null }) });
    results.geometry = geometry;
    renderResults();
  } catch (err) { out.innerHTML = `<p class="pp-err">${esc(err.message)}</p>`; }
}

function keyState(provider) {
  const need = NEEDS[provider];
  if (!need) return { ok: true, label: "open" };
  const k = keys.find(x => x.provider === need);
  return k && k.configured ? { ok: true, label: `${need} key saved` } : { ok: false, label: `needs ${need} key` };
}

function renderResults() {
  const out = $("data-out"), r = results;
  const mName = id => (missions.find(m => m.id === id) || {}).name || id;
  out.innerHTML = `
    <div class="pp-sum"><strong>${r.count}</strong> products from ${r.sources_queried} source(s) in ${r.seconds} s</div>
    ${r.errors.length ? `<details class="pp-warn"><summary>${r.errors.length} source error(s)</summary><ul>${r.errors.map(x => `<li>${esc(x)}</li>`).join("")}</ul></details>` : ""}
    ${r.no_source.length ? `<p class="muted">No searchable source configured for: ${r.no_source.map(m => esc(mName(m))).join(", ")}</p>` : ""}
    ${r.count ? `<div class="pp-row pp-tools"><label class="pp-check"><input type="checkbox" id="sel-all"> Select all</label><span class="grow"></span>
      <select id="dl-mode"><option value="server">Download on server</option><option value="aria2">aria2 manifest</option><option value="wget">wget script</option><option value="python">Python script</option></select>
      <button type="button" class="primary" id="dl-go">Get selected</button></div>
      <div class="pp-row pp-tools"><label>Assets<select id="asset-filter"><option value="all">All data files</option><option value="first">First data file only</option></select></label>
      ${caps.clip ? `<button type="button" id="clip-go" title="Crop the first raster of each selected product to the search area">Clip selected to area</button><select id="clip-fmt"><option value="tif">GeoTIFF</option><option value="png">PNG</option></select>` : `<span class="muted" title='pip install -e ".[clip]"'>AOI clipping: install rasterio</span>`}</div>` : ""}
    <div class="items">${r.items.map((it, i) => { const ks = keyState(it.provider); return `
      <label class="item-card" data-i="${i}">
        <input type="checkbox" class="sel" value="${i}">
        ${it.thumbnail ? `<img src="${esc(it.thumbnail)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()">` : `<span class="noimg">no preview</span>`}
        <span class="meta"><strong>${esc(mName(it.mission_id))}</strong> · ${esc(it.collection)}<br>
          ${it.datetime ? esc(new Date(it.datetime).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })) : ""}
          ${it.cloud_cover != null ? ` · ${Math.round(it.cloud_cover)}% cloud` : ""} · ${fmtBytes(it.size)} · ${it.assets.length} file(s)<br>
          <span class="badge ${ks.ok ? "" : "warn"}">${esc(ks.label)}</span><small class="muted">${esc(it.id)}</small></span>
      </label>`; }).join("")}</div>`;
  drawFootprints(r.items);
  const all = $("sel-all"); if (all) all.onchange = () => out.querySelectorAll(".sel").forEach(c => { c.checked = all.checked; });
  const go = $("dl-go"); if (go) go.onclick = startDownload;
  const cg = $("clip-go"); if (cg) cg.onclick = clipSelected;
}

function selectedItems() {
  const filt = $("asset-filter").value;
  const files = [];
  for (const c of document.querySelectorAll("#data-out .sel:checked")) {
    const it = results.items[+c.value];
    const assets = it.assets.filter(a => a.href.startsWith("http"));
    for (const a of filt === "first" ? assets.slice(0, 1) : assets) {
      files.push({ href: a.href, granule_id: it.id, bytes_total: a.size || null,
        provider: { cmr: "earthdata", cdse: "cdse", planetary: "planetary", bhoonidhi: "bhoonidhi" }[it.provider],
        filename: `${it.id}${assets.length > 1 ? "__" + a.key : ""}${(a.href.split("?")[0].match(/\.[a-z0-9]{2,5}$/i) || [""])[0]}` });
    }
  }
  return files;
}

async function startDownload() {
  const items = selectedItems(), mode = $("dl-mode").value;
  if (!items.length) { alertIn($("data-out"), "Select at least one product."); return; }
  if (mode === "server") {
    try { const job = await getJSON(`${API}/downloads`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ items }) }); watch(job.id); loadJobs(); }
    catch (err) { alertIn($("data-out"), err.status === 401 ? "Unlock the server in the API keys tab first." : err.message); }
    return;
  }
  const r = await fetch(`${API}/downloads/manifest?format=${mode}`, authed({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ items }) }));
  const text = await r.text();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
  a.download = { aria2: "download_manifest.txt", wget: "download.sh", python: "download.py" }[mode];
  a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

async function clipSelected() {
  const fmt = $("clip-fmt").value;
  for (const c of document.querySelectorAll("#data-out .sel:checked")) {
    const it = results.items[+c.value];
    const a = it.assets.find(x => /\.(tif|tiff)(\?|$)/i.test(x.href) || (x.type || "").includes("tiff"));
    if (!a) { alertIn($("data-out"), `${it.id}: no GeoTIFF/COG asset to clip`); continue; }
    const geometry = results.geometry.type === "Point" ? areaGeometry("5") : results.geometry;
    const r = await fetch(`${API}/images/clip`, authed({ method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ href: a.href, geometry, format: fmt, provider: { cmr: "earthdata", cdse: "cdse", planetary: "planetary" }[it.provider] }) }));
    if (!r.ok) { alertIn($("data-out"), `${it.id}: ${await r.text()}`); continue; }
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await r.blob()); link.download = `${it.id}__${a.key}_clip.${fmt}`; link.click();
  }
}

// ------------------------------------------------------------------ download jobs with live progress
const watching = new Set();
async function loadJobs() {
  let jobs;
  try { jobs = await getJSON(`${API}/downloads`); } catch { return; }
  const el = $("jobs"); if (!el) return;
  el.innerHTML = jobs.length ? jobs.slice(0, 15).map(j => jobRow(j)).join("") : `<p class="muted">No downloads yet.</p>`;
  jobs.filter(j => j.status === "running").forEach(j => watch(j.id));
}
function jobRow(j) {
  const pct = j.bytes_total ? Math.min(100, 100 * j.bytes_done / j.bytes_total) : (j.files ? 100 * j.files_done / j.files : 0);
  return `<div class="job" id="job-${esc(j.id)}"><div class="pp-row"><strong>${esc(j.status)}</strong>
    <span class="muted">${j.files_done}/${j.files} files · ${fmtBytes(j.bytes_done)}${j.bytes_total ? " of " + fmtBytes(j.bytes_total) : ""}${j.speed_bps ? ` · ${fmtBytes(j.speed_bps)}/s` : ""}${j.files_failed ? ` · ${j.files_failed} failed` : ""}</span>
    <span class="grow"></span>${j.status === "running" ? `<button type="button" data-job="${esc(j.id)}" data-do="cancel">Cancel</button>` : ["failed", "partial", "cancelled", "interrupted"].includes(j.status) ? `<button type="button" data-job="${esc(j.id)}" data-do="resume">Resume</button>` : ""}</div>
    <div class="bar"><span style="width:${pct.toFixed(1)}%"></span></div><small class="muted">${esc(j.out_dir)}</small>
    ${(j.items || []).filter(i => i.error).slice(0, 3).map(i => `<small class="pp-err" style="display:block">${esc(i.error)}</small>`).join("")}</div>`;
}
function watch(id) {
  if (watching.has(id)) return;
  watching.add(id);
  const tok = apiToken();
  const es = new EventSource(`${API}/downloads/${id}/events${tok ? `?token=${encodeURIComponent(tok)}` : ""}`);
  es.onmessage = ev => {
    const j = JSON.parse(ev.data), el = document.getElementById(`job-${j.id}`);
    if (el) el.outerHTML = jobRow(j); else loadJobs();
    if (!["running", "queued"].includes(j.status)) { es.close(); watching.delete(id); }
  };
  es.onerror = () => { es.close(); watching.delete(id); };
}
dataRoot.addEventListener("click", async e => {
  const b = e.target.closest("[data-job]"); if (!b) return;
  await getJSON(`${API}/downloads/${b.dataset.job}/${b.dataset.do}`, { method: "POST" }).catch(err => alertIn(b.parentElement, err.message));
  if (b.dataset.do === "resume") watch(b.dataset.job);
  setTimeout(loadJobs, 500);
});

// ------------------------------------------------------------------ footprints of found products
function drawFootprints(items) {
  footprints.splice(0).forEach(en => viewer.entities.remove(en));
  for (const it of items.slice(0, 200)) {
    const g = it.geometry; if (!g) continue;
    const polys = g.type === "Polygon" ? [g.coordinates] : g.type === "MultiPolygon" ? g.coordinates : [];
    const m = missions.find(x => x.id === it.mission_id);
    const col = Cesium.Color.fromCssColorString(COLOR[m ? m.category : "other"]);
    for (const p of polys) footprints.push(viewer.entities.add({ polygon: { hierarchy: Cesium.Cartesian3.fromDegreesArray(p[0].flat()), height: 0,
      material: col.withAlpha(0.08), outline: true, outlineColor: col.withAlpha(0.7) } }));
  }
}

// ------------------------------------------------------------------ boot + links from other tabs
async function boot() {
  try {
    const [sats, src, cp] = await Promise.all([getJSON(`${API}/satellites`), getJSON(`${API}/discover/sources`), getJSON(`${API}/capabilities`)]);
    sources = src; caps = cp;
    const seen = new Map();
    for (const s of sats) if (sources[s.mission_id] && !seen.has(s.mission_id)) seen.set(s.mission_id, { id: s.mission_id, name: s.mission, category: s.category });
    missions = [...seen.values()];
  } catch (e) { dataRoot.innerHTML = `<p class="pp-err">Data search unavailable: ${esc(e.message)}</p>`; return; }
  renderDataForm();
  loadKeys();
}
document.addEventListener("tab", e => { if (e.detail === "keys") loadKeys(); if (e.detail === "data" && !formShown && missions.length) renderDataForm(); });
document.addEventListener("target", () => { const f = $("data-form"); if (f && !results) { const p = f.querySelector(".pp-hint"); const t = state.target; if (p && t) p.textContent = `Searching around the target ${t.lat.toFixed(4)}°, ${t.lon.toFixed(4)}°.`; } });
window.EOApp.findData = (missionId, isoDate) => {
  const d = new Date(isoDate), iso = x => x.toISOString().slice(0, 10);
  results = null;
  renderDataForm({ missions: [missionId], start: iso(new Date(d - 3 * 864e5)), end: iso(new Date(+d + 3 * 864e5)) });
  showTab("data");
};
boot();
}
