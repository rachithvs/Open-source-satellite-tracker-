/* Wires the planner panel to /api/v1/planner, and adds GNSS-R specular tracks and past ground tracks. */
{
const { viewer, state, getJSON, API, COLOR, LABEL, showTab, esc } = window.EOApp;
const planner = PlannerUI.mount({
  root: document.getElementById("planner-root"),
  presets: () => getJSON(`${API}/planner/presets`),
  compute: body => getJSON(`${API}/planner/rank`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  colors: COLOR, labels: LABEL,
  getGeometry: () => window.EOApp.getGeometry(),
  onShowPasses: missionId => {
    const sat = state.sats.find(s => s.mission_id === missionId);
    showTab("passes");
    if (sat) window.EOApp.select(sat.id, false, true);
  },
});
document.addEventListener("target", () => planner.refreshWhere());
document.addEventListener("aoi", () => planner.refreshWhere());

// ------------------------------------------------------------------ GNSS-R specular point tracks
const specEnts = {};
document.addEventListener("track-drawn", async e => {
  const s = e.detail;
  (specEnts[s.id] || []).forEach(x => viewer.entities.remove(x));
  specEnts[s.id] = [];
  if (s.category !== "gnss_r") return;
  const at = Cesium.JulianDate.toIso8601(viewer.clock.currentTime);
  let gj;
  try { gj = await getJSON(`${API}/satellites/${encodeURIComponent(s.id)}/specular?minutes=20&at=${encodeURIComponent(at)}`); } catch { return; }
  const col = Cesium.Color.fromCssColorString(COLOR.gnss_r);
  for (const f of gj.features) for (const line of f.geometry.coordinates) {
    specEnts[s.id].push(viewer.entities.add({ polyline: { positions: Cesium.Cartesian3.fromDegreesArray(line.flat()), width: 2,
      material: new Cesium.PolylineDashMaterialProperty({ color: col, dashLength: 6 }), arcType: Cesium.ArcType.GEODESIC } }));
  }
});
document.addEventListener("track-removed", e => { (specEnts[e.detail] || []).forEach(x => viewer.entities.remove(x)); delete specEnts[e.detail]; });

// ------------------------------------------------------------------ past ground tracks (Space-Track)
let histEnts = [];
document.addEventListener("detail-shown", e => {
  const id = e.detail, body = document.getElementById("panel-body");
  const box = document.createElement("div");
  box.innerHTML = `<h3>Past ground track</h3><form class="pp-row" id="hist-form"><label>Day<input type="date" name="d" max="${new Date().toISOString().slice(0, 10)}" required></label>
    <button type="submit">Show</button></form><p class="muted" id="hist-msg" style="font-size:12px">Uses historical elements from Space-Track (add the key under API keys).</p>`;
  body.appendChild(box);
  box.querySelector("form").onsubmit = async ev => {
    ev.preventDefault();
    const msg = document.getElementById("hist-msg");
    msg.textContent = "Fetching historical elements...";
    try {
      const gj = await getJSON(`${API}/satellites/${encodeURIComponent(id)}/history?day=${ev.target.d.value}`);
      histEnts.forEach(x => viewer.entities.remove(x)); histEnts = [];
      const s = state.byId[id], col = s ? s.color : Cesium.Color.WHITE;
      for (const f of gj.features) for (const line of f.geometry.coordinates)
        histEnts.push(viewer.entities.add({ polyline: { positions: Cesium.Cartesian3.fromDegreesArray(line.flat()), width: 1.5, material: col.withAlpha(0.5), arcType: Cesium.ArcType.GEODESIC } }));
      msg.textContent = `Shown: ${ev.target.d.value}, elements epoch ${esc(gj.properties.elements_epoch.slice(0, 16))}`;
    } catch (err) { msg.textContent = err.message; }
  };
});
}
