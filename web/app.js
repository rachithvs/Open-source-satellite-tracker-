/* EO Satellite Planner — web client (CesiumJS + satellite.js). Phase 1: tracker. */
{
const API = "/api/v1";
const CATS = ["optical", "sar", "gnss_r", "altimetry", "hyperspectral", "atmospheric", "microwave", "other"];
const LABEL = { optical: "Optical", sar: "SAR", gnss_r: "GNSS-R", altimetry: "Altimetry", hyperspectral: "Hyperspectral",
  atmospheric: "Atmospheric & weather", microwave: "Microwave & passive", other: "Other EO" };
const css = getComputedStyle(document.documentElement);
const COLOR = Object.fromEntries(CATS.map(c => [c, css.getPropertyValue(`--c-${c}`).trim()]));

const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const $ = id => document.getElementById(id);
const apiToken = () => { try { return sessionStorage.getItem("satplat-token") || ""; } catch { return ""; } };
const authed = (opts = {}) => ({ ...opts, headers: { ...(opts.headers || {}), ...(apiToken() ? { "X-API-Token": apiToken() } : {}) } });
const getJSON = async (url, opts) => {
  const r = await fetch(url, authed(opts));
  if (!r.ok) { let m = await r.text(); try { m = JSON.parse(m).detail || m; } catch {} const e = new Error(`${r.status}: ${m}`); e.status = r.status; throw e; }
  return r.json();
};

// ------------------------------------------------------------------ viewer
const viewer = new Cesium.Viewer("globe", {
  baseLayer: Cesium.ImageryLayer.fromProviderAsync(
    Cesium.TileMapServiceImageryProvider.fromUrl(Cesium.buildModuleUrl("Assets/Textures/NaturalEarthII"))),
  baseLayerPicker: false, geocoder: false, homeButton: true, sceneModePicker: true,
  navigationHelpButton: false, fullscreenButton: false, infoBox: false, selectionIndicator: false,
  animation: true, timeline: true,
});
viewer.scene.globe.enableLighting = true; // day/night terminator helps optical planning
viewer.clock.shouldAnimate = true;
viewer.clock.multiplier = 1;
const points = viewer.scene.primitives.add(new Cesium.PointPrimitiveCollection());
const labels = viewer.scene.primitives.add(new Cesium.LabelCollection());

const IMAGERY = {
  ne: () => Cesium.ImageryLayer.fromProviderAsync(
    Cesium.TileMapServiceImageryProvider.fromUrl(Cesium.buildModuleUrl("Assets/Textures/NaturalEarthII"))),
  esri: () => Cesium.ImageryLayer.fromProviderAsync(
    Cesium.ArcGisMapServerImageryProvider.fromUrl("https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer")),
  osm: () => new Cesium.ImageryLayer(new Cesium.OpenStreetMapImageryProvider({ url: "https://tile.openstreetmap.org/" })),
};
$("imagery").addEventListener("change", e => {
  viewer.imageryLayers.removeAll();
  viewer.imageryLayers.add(IMAGERY[e.target.value]());
});

// ------------------------------------------------------------------ state
const state = { sats: [], byId: {}, enabled: new Set(CATS), selected: new Set(), focus: null, query: "",
  tracks: {}, target: null, targetEntity: null, meta: null };

function addSat(item) {
  const satrec = satellite.twoline2satrec(item.line1, item.line2);
  const color = Cesium.Color.fromCssColorString(COLOR[item.category] || "#fff");
  const s = { ...item, satrec, color, tracked: true,
    point: points.add({ pixelSize: 7, color, outlineColor: Cesium.Color.BLACK, outlineWidth: 1, id: item.id }),
    label: labels.add({ text: item.name, font: "12px Overpass, sans-serif", fillColor: Cesium.Color.WHITE,
      outlineColor: Cesium.Color.BLACK, outlineWidth: 3, style: Cesium.LabelStyle.FILL_AND_OUTLINE,
      pixelOffset: new Cesium.Cartesian2(9, -9), show: false, id: item.id }) };
  state.sats.push(s);
  state.byId[s.id] = s;
}

function ecfAt(satrec, date) {
  const pv = satellite.propagate(satrec, date);
  if (!pv || !pv.position) return null;
  return satellite.eciToEcf(pv.position, satellite.gstime(date));
}

let lastUpdate = 0;
function updatePositions(force) {
  const now = performance.now();
  if (!force && now - lastUpdate < 200) return;
  lastUpdate = now;
  const date = Cesium.JulianDate.toDate(viewer.clock.currentTime);
  const allLabels = $("opt-labels").checked;
  for (const s of state.sats) {
    const visible = state.enabled.has(s.category) && matches(s);
    const p = visible ? ecfAt(s.satrec, date) : null;
    s.point.show = !!p;
    s.label.show = !!p && (allLabels || state.selected.has(s.id));
    if (p) {
      const c = new Cesium.Cartesian3(p.x * 1000, p.y * 1000, p.z * 1000);
      s.point.position = c;
      s.label.position = c;
      s.point.pixelSize = state.selected.has(s.id) ? 11 : 7;
    }
  }
}
viewer.clock.onTick.addEventListener(() => updatePositions(false));

const matches = s => !state.query || `${s.name} ${s.mission} ${s.agency}`.toLowerCase().includes(state.query);

// ------------------------------------------------------------------ tracks
function trackPositions(s, centre, beforeMin, afterMin, stepS, withHeight) {
  const out = [];
  for (let t = -beforeMin * 60; t <= afterMin * 60; t += stepS) {
    const d = new Date(centre.getTime() + t * 1000);
    const pv = satellite.propagate(s.satrec, d);
    if (!pv || !pv.position) continue;
    const g = satellite.eciToGeodetic(pv.position, satellite.gstime(d));
    out.push({ t, lon: Cesium.Math.toDegrees(g.longitude), lat: Cesium.Math.toDegrees(g.latitude), h: g.height });
  }
  return out;
}

function periodMin(s) { return (2 * Math.PI) / s.satrec.no; } // satrec.no is rad/min

function drawTrack(s) {
  removeTrack(s.id);
  const centre = Cesium.JulianDate.toDate(viewer.clock.currentTime);
  const per = periodMin(s);
  const pts = trackPositions(s, centre, per * 0.5, per * 2, 30, false);
  const past = pts.filter(p => p.t <= 0), future = pts.filter(p => p.t >= 0);
  const ents = [];
  const line = (arr, material, width) => arr.length > 1 && ents.push(viewer.entities.add({
    polyline: { positions: Cesium.Cartesian3.fromDegreesArray(arr.flatMap(p => [p.lon, p.lat])),
      width, material, arcType: Cesium.ArcType.GEODESIC, clampToGround: false } }));
  line(past, new Cesium.PolylineDashMaterialProperty({ color: s.color.withAlpha(0.7), dashLength: 12 }), 1.5);
  line(future, s.color.withAlpha(0.95), 2.5);
  if ($("opt-orbit").checked) {
    const orbit = trackPositions(s, centre, 0, per, 60, true);
    ents.push(viewer.entities.add({ polyline: {
      positions: orbit.map(p => Cesium.Cartesian3.fromDegrees(p.lon, p.lat, p.h * 1000)),
      width: 1, material: s.color.withAlpha(0.45), arcType: Cesium.ArcType.NONE } }));
  }
  state.tracks[s.id] = { ents, at: centre.getTime() };
  document.dispatchEvent(new CustomEvent("track-drawn", { detail: s }));
}
function removeTrack(id) {
  for (const e of state.tracks[id]?.ents || []) viewer.entities.remove(e);
  delete state.tracks[id];
  document.dispatchEvent(new CustomEvent("track-removed", { detail: id }));
}
// keep tracks centred on the clock as time moves
setInterval(() => {
  const now = Cesium.JulianDate.toDate(viewer.clock.currentTime).getTime();
  for (const id of state.selected) {
    if (!state.tracks[id] || Math.abs(now - state.tracks[id].at) > 10 * 60 * 1000) drawTrack(state.byId[id]);
  }
}, 2000);

// ------------------------------------------------------------------ selection + details
function showTab(name) {
  document.querySelectorAll(".tabs [data-tab]").forEach(b => b.setAttribute("aria-selected", String(b.dataset.tab === name)));
  $("panel-body").hidden = name !== "details";
  for (const t of ["passes", "data", "keys", "planner", "analytics"]) { const el = $(`${t}-root`); if (el) el.hidden = name !== t; }
  document.dispatchEvent(new CustomEvent("tab", { detail: name }));
}
document.querySelector(".tabs").addEventListener("click", e => { const b = e.target.closest("[data-tab]"); if (b) showTab(b.dataset.tab); });

function select(id, additive, quiet) {
  const s = state.byId[id];
  if (!quiet) showTab("details");
  if (!s) { showDetail(id); return; }
  if (!additive) for (const other of [...state.selected]) if (other !== id) { state.selected.delete(other); removeTrack(other); }
  if (additive && state.selected.has(id)) { state.selected.delete(id); removeTrack(id); }
  else { state.selected.add(id); drawTrack(s); }
  state.focus = id;
  renderList();
  updatePositions(true);
  showDetail(id);
}

async function showDetail(id) {
  const body = $("panel-body");
  body.innerHTML = `<p class="muted">Loading...</p>`;
  let d;
  try { d = await getJSON(`${API}/satellites/${encodeURIComponent(id)}`); }
  catch (e) { body.innerHTML = `<p>Could not load details: ${esc(e.message)}</p>`; return; }
  const m = d.mission_detail, el = d.elements;
  const orbit = el ? orbitSummary(el.line2) : null;
  const modes = m.instruments.flatMap(i => i.modes.map(md => ({ ins: i.name, ...md })));
  body.innerHTML = `
    <h2 style="font-size:20px">${esc(d.name)}</h2>
    <p><span class="badge" style="border-color:${COLOR[d.category]}">${esc(LABEL[d.category])}</span>
       <span class="badge">${esc(m.agency)}</span><span class="badge">${esc(m.status)}</span>
       ${m.verified ? "" : `<span class="badge warn" title="Values are approximate until checked against the agency source">unverified specs</span>`}</p>
    <p>${esc(m.objectives || "")}</p>
    <h3>Orbit</h3>
    ${el ? `<dl class="kv">
      <dt>NORAD ID</dt><dd>${el.norad_id}</dd>
      <dt>Altitude</dt><dd>~${orbit.alt.toFixed(0)} km</dd>
      <dt>Inclination</dt><dd>${orbit.inc.toFixed(2)}°</dd>
      <dt>Period</dt><dd>${orbit.period.toFixed(1)} min</dd>
      <dt>Elements epoch</dt><dd>${esc(el.epoch.slice(0, 16).replace("T", " "))} UTC (${el.age_days} d old)</dd>
      <dt>Source</dt><dd>${esc(el.source)}</dd></dl>`
      : `<p class="muted">No current orbital elements matched this satellite. Check its NORAD ID or name in the catalogue.</p>`}
    <h3>Sensors and modes</h3>
    <div style="overflow-x:auto"><table><thead><tr><th>Instrument / mode</th><th>Model</th><th class="num">Swath km</th><th class="num">Res. m</th><th>Light</th></tr></thead><tbody>
      ${modes.map(x => `<tr><td>${esc(x.ins)} · ${esc(x.name)}${x.incidence_deg ? `<br><small class="muted">incidence ${x.incidence_deg.join("–")}°, ${esc(x.look_side)}-looking</small>` : ""}${x.max_off_nadir_deg ? `<br><small class="muted">off-nadir up to ${x.max_off_nadir_deg}°</small>` : ""}</td>
        <td>${esc(x.model)}</td><td class="num">${x.swath_km ?? "–"}</td><td class="num">${x.resolution_m ?? "–"}</td><td>${x.day_night === "day_only" ? "day" : "day + night"}</td></tr>`).join("")}
    </tbody></table></div>
    <h3>Data access</h3>
    <p><span class="badge">${esc(m.data.access_class.replace("_", " "))}</span></p>
    <ul>${m.data.portals.map(p => `<li><a href="${esc(p.url)}" target="_blank" rel="noopener">${esc(p.name)}</a></li>`).join("")}</ul>
    ${m.data.products.length ? `<p class="muted">Products: ${m.data.products.map(p => esc(`${p.short_name} (${p.level || ""} ${p.format || ""})`)).join(", ")}</p>` : ""}
    ${m.acquisition_plans ? `<p><a href="${esc(m.acquisition_plans)}" target="_blank" rel="noopener">Official acquisition plans</a></p>` : ""}
    ${m.website ? `<p><a href="${esc(m.website)}" target="_blank" rel="noopener">Mission website</a></p>` : ""}`;
  document.dispatchEvent(new CustomEvent("detail-shown", { detail: id }));
}

function orbitSummary(line2) {
  const inc = parseFloat(line2.slice(8, 16));
  const n = parseFloat(line2.slice(52, 63)); // rev/day
  const period = 1440 / n;
  const a = Math.cbrt(398600.4418 * (period * 60 / (2 * Math.PI)) ** 2);
  return { inc, period, alt: a - 6378.137 };
}

// ------------------------------------------------------------------ sidebar
function renderCats() {
  const counts = Object.fromEntries(CATS.map(c => [c, state.sats.filter(s => s.category === c).length]));
  $("cats").innerHTML = CATS.map(c => `
    <label class="cat ${state.enabled.has(c) ? "" : "off"}">
      <input type="checkbox" data-cat="${c}" ${state.enabled.has(c) ? "checked" : ""}>
      <span class="sw" style="background:${COLOR[c]}"></span><span>${LABEL[c]}</span><span class="muted">${counts[c]}</span>
    </label>`).join("");
}
$("cats").addEventListener("change", e => {
  const c = e.target.dataset.cat; if (!c) return;
  e.target.checked ? state.enabled.add(c) : state.enabled.delete(c);
  renderCats(); renderList(); updatePositions(true);
});

function renderList() {
  const rows = state.all.filter(s => state.enabled.has(s.category) && matches(s));
  $("sat-count").textContent = `(${rows.length})`;
  $("sat-list").innerHTML = rows.map(s => `
    <button type="button" class="sat-item ${state.selected.has(s.id) ? "sel" : ""} ${state.byId[s.id] ? "" : "untracked"}" data-id="${esc(s.id)}">
      <span class="dot" style="background:${COLOR[s.category]}"></span>
      <span>${esc(s.name)}<small>${esc(s.agency)} · ${esc(s.mission)}${state.byId[s.id] ? "" : " · no elements"}</small></span>
    </button>`).join("");
}
$("sat-list").addEventListener("click", e => {
  const b = e.target.closest(".sat-item"); if (!b) return;
  select(b.dataset.id, e.shiftKey);
  const s = state.byId[b.dataset.id];
  if (s && s.point.show) viewer.camera.flyTo({ destination: Cesium.Cartesian3.multiplyByScalar(s.point.position, 3.2, new Cesium.Cartesian3()), duration: 1.2 });
});
$("sat-search").addEventListener("input", e => { state.query = e.target.value.toLowerCase().trim(); renderList(); updatePositions(true); });
$("opt-labels").addEventListener("change", () => updatePositions(true));
$("opt-orbit").addEventListener("change", () => state.selected.forEach(id => drawTrack(state.byId[id])));
$("clear-sel").addEventListener("click", () => { [...state.selected].forEach(removeTrack); state.selected.clear(); renderList(); updatePositions(true); });

// ------------------------------------------------------------------ globe clicks: satellites or target location
const handler = new Cesium.ScreenSpaceEventHandler(viewer.scene.canvas);
handler.setInputAction(click => {
  if (state.drawing) return; // aoi.js owns clicks while an area is being drawn
  const picked = viewer.scene.pick(click.position);
  if (picked && typeof picked.id === "string" && state.byId[picked.id]) { select(picked.id, false); return; }
  const cart = viewer.camera.pickEllipsoid(click.position, viewer.scene.globe.ellipsoid);
  if (!cart) return;
  const c = Cesium.Cartographic.fromCartesian(cart);
  setTarget(Cesium.Math.toDegrees(c.latitude), Cesium.Math.toDegrees(c.longitude));
}, Cesium.ScreenSpaceEventType.LEFT_CLICK);
handler.setInputAction(click => {
  const picked = viewer.scene.pick(click.position);
  if (picked && typeof picked.id === "string" && state.byId[picked.id]) select(picked.id, true);
}, Cesium.ScreenSpaceEventType.LEFT_CLICK, Cesium.KeyboardEventModifier.SHIFT);

function setTarget(lat, lon, name) {
  state.target = { lat, lon, name };
  if (state.targetEntity) viewer.entities.remove(state.targetEntity);
  state.targetEntity = viewer.entities.add({
    position: Cesium.Cartesian3.fromDegrees(lon, lat),
    point: { pixelSize: 12, color: Cesium.Color.fromCssColorString("#d6127e"), outlineColor: Cesium.Color.WHITE, outlineWidth: 2 },
    label: { text: name ? name.split(",")[0] : `${lat.toFixed(4)}, ${lon.toFixed(4)}`, font: "13px Overpass, sans-serif",
      pixelOffset: new Cesium.Cartesian2(0, -20), outlineWidth: 3, style: Cesium.LabelStyle.FILL_AND_OUTLINE },
  });
  $("status-target").textContent = `Target: ${lat.toFixed(4)}°, ${lon.toFixed(4)}°${name ? " · " + name.split(",")[0] : ""}`;
  document.dispatchEvent(new CustomEvent("target", { detail: state.target }));
}

// ------------------------------------------------------------------ place search
const latLonRe = /^\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*$/;
$("place-form").addEventListener("submit", async e => {
  e.preventDefault();
  const q = $("place-search").value.trim(); if (!q) return;
  const box = $("place-results");
  const ll = q.match(latLonRe);
  if (ll) { goTo(+ll[1], +ll[2]); return; }
  box.hidden = false; box.innerHTML = `<button type="button" disabled>Searching...</button>`;
  try {
    const res = await getJSON(`${API}/geocode?q=${encodeURIComponent(q)}`);
    box.innerHTML = res.length ? res.map((r, i) => `<button type="button" data-i="${i}">${esc(r.name)}</button>`).join("")
      : `<button type="button" disabled>No places found</button>`;
    box.onclick = ev => { const b = ev.target.closest("button[data-i]"); if (!b) return; const r = res[+b.dataset.i]; goTo(r.lat, r.lon, r.name); };
  } catch (err) { box.innerHTML = `<button type="button" disabled>Geocoder unavailable</button>`; }
});
function goTo(lat, lon, name) {
  $("place-results").hidden = true;
  setTarget(lat, lon, name);
  viewer.camera.flyTo({ destination: Cesium.Cartesian3.fromDegrees(lon, lat, 2.5e6), duration: 1.5 });
}
document.addEventListener("click", e => { if (!e.target.closest(".place")) $("place-results").hidden = true; });

// ------------------------------------------------------------------ clock controls
document.querySelectorAll("[data-speed]").forEach(b => b.addEventListener("click", () => {
  viewer.clock.multiplier = +b.dataset.speed; viewer.clock.shouldAnimate = true; }));
$("now").addEventListener("click", () => { viewer.clock.currentTime = Cesium.JulianDate.now(); viewer.clock.multiplier = 1; viewer.clock.shouldAnimate = true; });

// ------------------------------------------------------------------ boot
async function boot() {
  const start = Cesium.JulianDate.now();
  viewer.clock.startTime = Cesium.JulianDate.addDays(start, -1, new Cesium.JulianDate());
  viewer.clock.stopTime = Cesium.JulianDate.addDays(start, 15, new Cesium.JulianDate());
  viewer.clock.currentTime = start;
  viewer.clock.clockRange = Cesium.ClockRange.UNBOUNDED;
  viewer.timeline.zoomTo(viewer.clock.startTime, Cesium.JulianDate.addDays(start, 2, new Cesium.JulianDate()));
  try {
    const [bundle, all, meta] = await Promise.all([
      getJSON(`${API}/elements/bundle`), getJSON(`${API}/satellites`), getJSON(`${API}/meta/sources`)]);
    state.all = all; state.meta = meta;
    bundle.items.forEach(addSat);
    const fetched = bundle.fetched_at ? new Date(bundle.fetched_at) : null;
    $("status-elements").textContent = bundle.count
      ? `Elements: ${bundle.source}${fetched ? `, fetched ${fetched.toLocaleString()}` : ""} · ${bundle.count} tracked of ${all.length}`
      : "No orbital elements yet: run `python -m satplat.cli ingest` (needs internet)";
  } catch (e) {
    state.all = [];
    $("status-elements").textContent = `API unavailable: ${e.message}`;
  }
  renderCats(); renderList(); updatePositions(true);
}
window.EOApp = { viewer, state, select, setTarget, showTab, authed, apiToken, COLOR, LABEL, CATS, esc, getJSON, API };
boot();
}
