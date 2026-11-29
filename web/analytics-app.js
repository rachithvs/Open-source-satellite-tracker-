/* Wires the analytics panel to the API and draws the coverage heatmap on the Cesium globe. */
{
const { viewer, state, getJSON, API, COLOR, LABEL } = window.EOApp;
const post = (path, body) => getJSON(`${API}${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
let cells = [];
const ui = AnalyticsUI.mount({
  root: document.getElementById("analytics-root"), colors: COLOR, labels: LABEL,
  getGeometry: () => window.EOApp.getGeometry(),
  computeRevisit: body => post("/analytics/revisit", body),
  computeCoverage: body => post("/analytics/coverage", body),
  getViewBBox: () => {
    const aoi = window.EOApp.getAOI && window.EOApp.getAOI();
    if (aoi) { const r = aoi.coordinates[0]; return [Math.min(...r.map(p => p[0])), Math.min(...r.map(p => p[1])), Math.max(...r.map(p => p[0])), Math.max(...r.map(p => p[1]))]; }
    const rect = viewer.camera.computeViewRectangle(viewer.scene.globe.ellipsoid);
    if (!rect) return null;
    const d = Cesium.Math.toDegrees;
    const w = d(rect.west), s = d(rect.south), e = d(rect.east), n = d(rect.north);
    return e > w ? [w, s, e, n] : null; // views spanning the antimeridian are not supported
  },
  showCoverage: gj => {
    cells.splice(0).forEach(x => viewer.entities.remove(x));
    if (!gj) return;
    for (const f of gj.features) {
      const [[x0, y0], , [x1, y1]] = f.geometry.coordinates[0];
      cells.push(viewer.entities.add({ rectangle: { coordinates: Cesium.Rectangle.fromDegrees(x0, y0, x1, y1),
        material: Cesium.Color.fromCssColorString(f.properties.color).withAlpha(0.55), height: 0 },
        description: `${f.properties.count} opportunities` }));
    }
  },
  plans: { summary: () => getJSON(`${API}/plans`), upload: (name, kml) => post("/plans", { name, kml }) },
});
document.addEventListener("target", () => ui.refreshWhere());
document.addEventListener("aoi", () => ui.refreshWhere());
}
