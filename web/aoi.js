/* Area of interest: draw a polygon on the globe, save and reload named areas. */
{
const { viewer, state, getJSON, API, esc } = window.EOApp;
const $ = id => document.getElementById(id);
const accent = Cesium.Color.fromCssColorString("#d6127e");
let verts = [], ents = [];

function clearDrawing() { ents.splice(0).forEach(e => viewer.entities.remove(e)); }
function drawShape(closed) {
  clearDrawing();
  const pos = verts.map(v => Cesium.Cartesian3.fromDegrees(v[0], v[1]));
  for (const p of pos) ents.push(viewer.entities.add({ position: p, point: { pixelSize: 7, color: accent } }));
  if (pos.length >= 2) ents.push(viewer.entities.add({ polyline: { positions: closed ? [...pos, pos[0]] : pos, width: 2, material: accent, arcType: Cesium.ArcType.GEODESIC } }));
  if (closed && pos.length >= 3) ents.push(viewer.entities.add({ polygon: { hierarchy: pos, material: accent.withAlpha(0.15), height: 0 } }));
}
function setAOI(geometry, name) {
  state.aoi = geometry ? { geometry, name } : null;
  verts = geometry ? geometry.coordinates[0].slice(0, -1) : [];
  drawShape(!!geometry);
  $("aoi-status").textContent = geometry ? `Area: ${name || `${verts.length} vertices`}` : "";
  $("aoi-clear").hidden = !geometry;
  document.dispatchEvent(new CustomEvent("aoi", { detail: state.aoi }));
}
function startDraw() {
  state.drawing = true; verts = []; clearDrawing();
  $("aoi-draw").textContent = "Finish area"; $("aoi-status").textContent = "Click points on Earth; double-click or Finish to close";
}
function finish() {
  state.drawing = false; $("aoi-draw").textContent = "Draw area";
  if (verts.length < 3) { setAOI(null); $("aoi-status").textContent = "An area needs at least 3 points"; return; }
  setAOI({ type: "Polygon", coordinates: [[...verts, verts[0]]] });
}
const h = new Cesium.ScreenSpaceEventHandler(viewer.scene.canvas);
h.setInputAction(c => {
  if (!state.drawing) return;
  const cart = viewer.camera.pickEllipsoid(c.position, viewer.scene.globe.ellipsoid); if (!cart) return;
  const g = Cesium.Cartographic.fromCartesian(cart);
  verts.push([+Cesium.Math.toDegrees(g.longitude).toFixed(5), +Cesium.Math.toDegrees(g.latitude).toFixed(5)]);
  drawShape(false);
}, Cesium.ScreenSpaceEventType.LEFT_CLICK);
h.setInputAction(() => { if (state.drawing) finish(); }, Cesium.ScreenSpaceEventType.LEFT_DOUBLE_CLICK);

$("aoi-draw").onclick = () => (state.drawing ? finish() : startDraw());
$("aoi-clear").onclick = () => setAOI(null);
$("aoi-save").onclick = async () => {
  if (!state.aoi) { $("aoi-status").textContent = "Draw an area first"; return; }
  const name = $("aoi-name").value.trim() || `Area ${new Date().toLocaleDateString()}`;
  try { await getJSON(`${API}/aois`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name, geometry: state.aoi.geometry }) }); loadSaved(); $("aoi-status").textContent = `Saved “${name}”`; }
  catch (e) { $("aoi-status").textContent = e.message; }
};
$("aoi-file").onchange = async e => {
  const f = e.target.files[0]; if (!f) return;
  try {
    const j = JSON.parse(await f.text());
    const feat = j.type === "FeatureCollection" ? j.features.find(x => x.geometry && x.geometry.type === "Polygon") : j.type === "Feature" ? j : { geometry: j };
    if (!feat || !feat.geometry || feat.geometry.type !== "Polygon") throw new Error("no Polygon found");
    setAOI(feat.geometry, (feat.properties && feat.properties.name) || f.name);
    flyToAOI();
  } catch (err) { $("aoi-status").textContent = `Could not read: ${err.message}`; }
};
async function loadSaved() {
  let list = [];
  try { list = await getJSON(`${API}/aois`); } catch { return; }
  $("aoi-saved").innerHTML = `<option value="">Saved areas (${list.length})</option>` + list.map(a => `<option value="${esc(a.id)}">${esc(a.name)}</option>`).join("");
  $("aoi-saved").onchange = () => { const a = list.find(x => x.id === $("aoi-saved").value); if (!a) return;
    if (a.geometry.type === "Polygon") { setAOI(a.geometry, a.name); flyToAOI(); } else window.EOApp.setTarget(a.geometry.coordinates[1], a.geometry.coordinates[0], a.name); };
}
function flyToAOI() {
  const lons = verts.map(v => v[0]), lats = verts.map(v => v[1]);
  viewer.camera.flyTo({ destination: Cesium.Rectangle.fromDegrees(Math.min(...lons) - 0.5, Math.min(...lats) - 0.5, Math.max(...lons) + 0.5, Math.max(...lats) + 0.5), duration: 1.2 });
}
window.EOApp.getAOI = () => (state.aoi ? state.aoi.geometry : null);
window.EOApp.getGeometry = () => state.aoi ? state.aoi.geometry : state.target ? { type: "Point", coordinates: [state.target.lon, state.target.lat] } : null;
loadSaved();
}
