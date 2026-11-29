/* Analytics panel: revisit statistics, coverage heatmap, acquisition plans. Shared by app and preview.
   AnalyticsUI.mount({ root, colors, labels, getGeometry, computeRevisit(body), computeCoverage?(body),
                       getViewBBox?(), showCoverage?(geojson|null), plans?: { summary(), upload(name, kml) } })     */
window.AnalyticsUI = (() => {
  const CATS = ["optical", "sar", "gnss_r", "altimetry", "hyperspectral", "atmospheric", "microwave", "other"];
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  // sequential ramp (dark teal -> bright yellow), validated for contrast on the dark map
  const RAMP = ["#0b3c49", "#11616e", "#1f8a8a", "#4fb286", "#9ccf6a", "#f2e14e"];
  const rampColor = (v, lo, hi) => RAMP[Math.min(RAMP.length - 1, Math.floor((hi > lo ? (v - lo) / (hi - lo) : 0) * RAMP.length))];

  function mount(opt) {
    const { root, colors, labels } = opt;
    const today = new Date().toISOString().slice(0, 10);
    root.innerHTML = `
      <h2>Revisit statistics</h2>
      <form class="pp-form" id="rv-form">
        <p class="muted pp-hint rv-where" style="margin:0"></p>
        <div class="pp-row"><label>Start<input name="start" type="date" value="${today}"></label><label>Days<input name="days" type="number" min="1" max="60" value="30"></label></div>
        <fieldset class="pp-cats"><legend>Categories</legend>${CATS.map(c => `<label class="pp-chip"><input type="checkbox" name="cat" value="${c}" ${["sar", "optical", "altimetry"].includes(c) ? "checked" : ""}><span class="sw" style="background:${colors[c]}"></span>${esc(labels[c])}</label>`).join("")}</fieldset>
        <button class="primary" type="submit">Compute revisit</button>
      </form>
      <div id="rv-out" class="pp-out"></div>
      ${opt.computeCoverage ? `<h3>Coverage map</h3>
      <form class="pp-form" id="cv-form">
        <p class="muted pp-hint" style="margin:0">Counts usable opportunities per grid cell for the area in view (or the drawn area). Up to 900 cells.</p>
        <div class="pp-row"><label>Cell size<select name="cell"><option value="0.25">0.25°</option><option value="0.5">0.5°</option><option value="1" selected>1°</option><option value="2">2°</option><option value="5">5°</option></select></label>
          <label>Days<input name="days" type="number" min="1" max="7" value="3"></label></div>
        <div class="pp-row"><button class="primary" type="submit">Map coverage</button><button type="button" id="cv-clear">Clear map</button></div>
      </form><div id="cv-out" class="pp-out"></div>` : ""}
      ${opt.plans ? `<h3>Acquisition plans</h3><div id="pl-out" class="pp-out"></div>
      <form class="pp-form" id="pl-form"><label>Upload ESA Sentinel-1/2 plan (KML)<input type="file" name="f" accept=".kml"></label>
        <a class="muted" style="font-size:12px" href="https://sentinels.copernicus.eu/copernicus/sentinel-1/acquisition-plans" target="_blank" rel="noopener">Sentinel-1 plans</a>
        <a class="muted" style="font-size:12px" href="https://sentinels.copernicus.eu/copernicus/sentinel-2/acquisition-plans" target="_blank" rel="noopener">Sentinel-2 plans</a></form>` : ""}`;
    const where = () => { const g = opt.getGeometry(), el = root.querySelector(".rv-where");
      el.textContent = !g ? "Click the globe or draw an area to choose where." : g.type === "Polygon" ? "For the drawn area of interest." : `For ${g.coordinates[1].toFixed(4)}°, ${g.coordinates[0].toFixed(4)}°.`; };
    where();

    root.querySelector("#rv-form").onsubmit = async e => {
      e.preventDefault();
      const f = e.target, out = root.querySelector("#rv-out"), geometry = opt.getGeometry();
      if (!geometry) { out.innerHTML = `<p class="pp-err">Set a target or draw an area first.</p>`; return; }
      const categories = [...f.querySelectorAll("input[name=cat]:checked")].map(i => i.value);
      out.innerHTML = `<p class="muted">Computing...</p>`;
      try {
        const r = await opt.computeRevisit({ geometry, start: new Date(f.start.value + "T00:00:00").toISOString(), days: +f.days.value, categories });
        const maxGap = Math.max(1, ...r.by_mission.map(m => m.max_gap_days));
        out.innerHTML = `${r.all ? `<div class="pp-sum">All selected categories together: <strong>${r.all.opportunities}</strong> opportunities, one every <strong>${r.all.mean_gap_days}</strong> days (longest wait ${r.all.max_gap_days} days).</div>` : `<p class="muted">No usable opportunities.</p>`}
          <div class="rv-legend muted"><span><i class="rv-mean"></i>mean gap</span><span><i class="rv-max"></i>longest gap</span> (days; shorter is better)</div>
          <div class="rv-list">${r.by_mission.map(m => `<div class="rv-row"><span class="rv-name" title="${esc(m.mission)}">${esc(m.mission)}</span>
            <span class="rv-bars"><span class="rv-max" style="width:${(100 * m.max_gap_days / maxGap).toFixed(1)}%"></span><span class="rv-mean" style="width:${(100 * m.mean_gap_days / maxGap).toFixed(1)}%"></span></span>
            <span class="rv-num">${m.mean_gap_days} / ${m.max_gap_days}</span></div>`).join("")}</div>
          <p class="muted" style="font-size:12px">${r.by_mission.length} missions · computed in ${r.compute_seconds} s</p>`;
      } catch (err) { out.innerHTML = `<p class="pp-err">${esc(err.message)}</p>`; }
    };

    const cv = root.querySelector("#cv-form");
    if (cv) {
      cv.onsubmit = async e => {
        e.preventDefault();
        const out = root.querySelector("#cv-out"), bbox = opt.getViewBBox();
        if (!bbox) { out.innerHTML = `<p class="pp-err">Zoom in so the view covers a region, or draw an area.</p>`; return; }
        const categories = [...root.querySelectorAll("#rv-form input[name=cat]:checked")].map(i => i.value);
        out.innerHTML = `<p class="muted">Mapping coverage...</p>`;
        try {
          const gj = await opt.computeCoverage({ bbox, cell_deg: +cv.cell.value, days: +cv.days.value, categories, start: new Date().toISOString() });
          const p = gj.properties;
          gj.features.forEach(f => { f.properties.color = rampColor(f.properties.count, p.min, p.max); });
          opt.showCoverage(gj);
          out.innerHTML = `<div class="cv-legend"><span>${p.min}</span>${RAMP.map(c => `<i style="background:${c}"></i>`).join("")}<span>${p.max}</span></div>
            <p class="muted" style="font-size:12px">Usable opportunities per cell in ${p.days} days (${esc(p.categories.join(", "))}), ${p.cells} cells, ${p.compute_seconds} s.</p>`;
        } catch (err) { out.innerHTML = `<p class="pp-err">${esc(err.message)}</p>`; }
      };
      root.querySelector("#cv-clear").onclick = () => { opt.showCoverage(null); root.querySelector("#cv-out").innerHTML = ""; };
    }

    async function showPlans() {
      const out = root.querySelector("#pl-out");
      try {
        const s = await opt.plans.summary();
        out.innerHTML = s.segments ? `<p>${s.segments} planned segments loaded. Pass predictions use them in place of geometry.</p><ul>${Object.entries(s.satellites).map(([k, v]) =>
          `<li>${esc(k)}: ${v.segments} segments, ${esc(v.from.slice(0, 10))} to ${esc(v.to.slice(0, 10))}</li>`).join("")}</ul>` : `<p class="muted">No plans loaded. Upload the current KML files to use ESA's actual acquisition schedule.</p>`;
      } catch (err) { out.innerHTML = `<p class="pp-err">${esc(err.message)}</p>`; }
    }
    if (opt.plans) {
      showPlans();
      root.querySelector("#pl-form input[name=f]").onchange = async e => {
        const file = e.target.files[0]; if (!file) return;
        try { await opt.plans.upload(file.name, await file.text()); } catch (err) { root.querySelector("#pl-out").innerHTML = `<p class="pp-err">${esc(err.message)}</p>`; return; }
        showPlans();
      };
    }
    return { refreshWhere: where };
  }
  return { mount };
})();
