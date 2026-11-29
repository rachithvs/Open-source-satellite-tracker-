/* Wires the pass predictor panel to the Cesium app and the /api/v1/passes endpoint. */
{
const { viewer, select, COLOR, LABEL, getJSON, API } = window.EOApp;
const fp = [];
const color = c => Cesium.Color.fromCssColorString(COLOR[c] || "#ffffff");

function addFootprint(r, strong) {
  const polys = r.footprint.type === "Polygon" ? [r.footprint.coordinates] : r.footprint.coordinates;
  for (const poly of polys) {
    fp.push(viewer.entities.add({
      polygon: { hierarchy: Cesium.Cartesian3.fromDegreesArray(poly[0].flat()), height: 0,
        material: color(r.category).withAlpha(strong ? 0.35 : 0.12), outline: true,
        outlineColor: color(r.category).withAlpha(strong ? 1 : 0.6) },
    }));
  }
}
const map = {
  clear() { fp.splice(0).forEach(e => viewer.entities.remove(e)); },
  showFootprints(rows) {
    this.clear();
    rows.filter(r => r.footprint && r.usable).slice(0, 400).forEach(r => addFootprint(r, false));
  },
  highlight(r) {
    this.clear();
    if (r.footprint) addFootprint(r, true);
    viewer.clock.currentTime = Cesium.JulianDate.fromIso8601(r.t_tca);
    viewer.clock.multiplier = 1;
    viewer.clock.shouldAnimate = false;
    select(r.asset_id, false, true);
    const t = window.EOApp.state.target;
    if (t) viewer.camera.flyTo({ destination: Cesium.Cartesian3.fromDegrees(t.lon, t.lat, 3.0e6), duration: 1.0 });
  },
};

const ui = PassesUI.mount({
  root: document.getElementById("passes-root"),
  compute: q => getJSON(`${API}/passes`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(q) }),
  map, canDownload: true, colors: COLOR, labels: LABEL,
  getAOI: () => window.EOApp.getAOI && window.EOApp.getAOI(),
  computeBatch: q => getJSON(`${API}/passes/batch`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(q) }),
  onFindData: row => window.EOApp.findData && window.EOApp.findData(row.asset_id.split("--")[0], row.t_tca),
});
document.addEventListener("target", e => { ui.setTarget(e.detail); window.EOApp.showTab("passes"); });
}
