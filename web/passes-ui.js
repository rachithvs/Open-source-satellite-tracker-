/* Pass predictor panel. Framework-free; used by the Cesium app and the preview page.
   PassesUI.mount({ root, compute, map, canDownload, getTarget, colors, labels })
   - compute(query) -> Promise<result>  (result has the /api/v1/passes JSON shape)
   - map: { showFootprints(rows), highlight(row), clear() }                                    */
window.PassesUI = (() => {
  const CATS = ["optical", "sar", "gnss_r", "altimetry", "hyperspectral", "atmospheric", "microwave", "other"];
  const DEFAULT_CATS = ["sar", "optical", "hyperspectral", "gnss_r", "altimetry"];
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtLocal = iso => new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });
  const fmtUTC = iso => iso.slice(0, 16).replace("T", " ") + " UTC";
  const SORTS = {
    next: (a, b) => a.t_tca.localeCompare(b.t_tca),
    elevation: (a, b) => b.max_elevation_deg - a.max_elevation_deg,
    resolution: (a, b) => (a.resolution_m ?? 1e9) - (b.resolution_m ?? 1e9),
    xtrack: (a, b) => a.cross_track_km - b.cross_track_km,
  };

  function mount(opt) {
    const { root, compute, map, colors, labels } = opt;
    let result = null, sort = "next", activeKey = null;
    root.innerHTML = `
      <form class="pp-form" novalidate>
        <div class="pp-row">
          <label>Latitude<input name="lat" type="number" step="any" min="-90" max="90" required></label>
          <label>Longitude<input name="lon" type="number" step="any" min="-180" max="180" required></label>
        </div>
        <p class="muted pp-hint">Click the globe or search a place to fill these.</p>
        <label>Window
          <select name="window">
            <option value="1">Next 24 hours</option><option value="3">Next 3 days</option>
            <option value="7" selected>Next 7 days</option><option value="15">Next 15 days</option>
            <option value="custom">Custom range</option>
          </select></label>
        <div class="pp-row pp-custom" hidden>
          <label>From<input name="from" type="datetime-local"></label>
          <label>To<input name="to" type="datetime-local"></label>
        </div>
        <fieldset class="pp-cats"><legend>Categories</legend>
          ${CATS.map(c => `<label class="pp-chip"><input type="checkbox" name="cat" value="${c}" ${DEFAULT_CATS.includes(c) ? "checked" : ""}>
            <span class="sw" style="background:${colors[c]}"></span>${esc(labels[c])}</label>`).join("")}
          <div class="pp-row"><button type="button" data-all="1">All</button><button type="button" data-all="0">None</button></div>
        </fieldset>
        <div class="pp-row">
          <label>Min elevation (°)<input name="minel" type="number" value="0" min="0" max="89" step="1"></label>
          <label>Sun above (°)<input name="sun" type="number" value="10" min="-18" max="60" step="1"></label>
          <label title="How far from the nadir track still counts for altimeters and lidar">Altimetry tolerance (km)<input name="nadir" type="number" value="10" min="1" max="500" step="1"></label>
        </div>
        <label class="pp-check"><input type="checkbox" name="usable" checked> Hide unusable (e.g. optical at night)</label>
        <label class="pp-check"><input type="checkbox" name="tasking" checked> Include agile satellites (possible if tasked)</label>
        <button type="submit" class="primary">Find passes</button>
      </form>
      <div class="pp-out"></div>`;
    const form = root.querySelector("form"), out = root.querySelector(".pp-out");
    const f = name => form.elements[name];

    form.elements.window.addEventListener("change", () => {
      root.querySelector(".pp-custom").hidden = f("window").value !== "custom";
      if (f("window").value === "custom" && !f("from").value) {
        const now = new Date(); now.setMinutes(now.getMinutes() - now.getTimezoneOffset());
        f("from").value = now.toISOString().slice(0, 16);
        f("to").value = new Date(now.getTime() + 5 * 864e5).toISOString().slice(0, 16);
      }
    });
    form.addEventListener("click", e => {
      const b = e.target.closest("[data-all]"); if (!b) return;
      form.querySelectorAll("input[name=cat]").forEach(i => { i.checked = b.dataset.all === "1"; });
    });
    form.addEventListener("submit", async e => {
      e.preventDefault();
      const lat = parseFloat(f("lat").value), lon = parseFloat(f("lon").value);
      if (!(lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180)) { out.innerHTML = `<p class="pp-err">Enter a latitude between -90 and 90 and a longitude between -180 and 180, or click the globe.</p>`; return; }
      const cats = [...form.querySelectorAll("input[name=cat]:checked")].map(i => i.value);
      if (!cats.length) { out.innerHTML = `<p class="pp-err">Pick at least one category.</p>`; return; }
      let start = new Date(), days = parseFloat(f("window").value);
      if (f("window").value === "custom") {
        start = new Date(f("from").value); const end = new Date(f("to").value);
        days = (end - start) / 864e5;
        if (!(days > 0 && days <= 31)) { out.innerHTML = `<p class="pp-err">Custom range must be between 1 hour and 31 days.</p>`; return; }
      }
      const q = { lat, lon, start: start.toISOString(), days, categories: cats,
        min_elevation_deg: +f("minel").value || 0, sun_min_deg: +f("sun").value,
        usable_only: f("usable").checked, include_tasking: f("tasking").checked, footprints: true,
        nadir_tolerance_km: +f("nadir").value || null };
      out.innerHTML = `<p class="muted">Computing passes for ${days < 2 ? Math.round(days * 24) + " hours" : Math.round(days) + " days"}...</p>`;
      form.querySelector("button[type=submit]").disabled = true;
      try { result = await compute(q); activeKey = null; render(); map.showFootprints(allRows()); }
      catch (err) { out.innerHTML = `<p class="pp-err">Could not compute passes: ${esc(err.message)}</p>`; }
      finally { form.querySelector("button[type=submit]").disabled = false; }
    });

    const allRows = () => Object.values(result.groups).flat();
    const key = r => `${r.asset_id}|${r.t_tca}`;

    function timeline() {
      const s = new Date(result.query.start).getTime(), e = new Date(result.query.end).getTime();
      const cats = Object.keys(result.groups).filter(c => result.groups[c].length);
      if (!cats.length) return "";
      const W = Math.max(300, Math.round(out.clientWidth || 360)), rowH = 20, left = 96, H = cats.length * rowH + 24;
      const x = t => left + (t - s) / (e - s) * (W - left - 10);
      const days = [];
      for (let d = new Date(s); d.getTime() <= e; d.setDate(d.getDate() + 1)) { const dd = new Date(d); dd.setHours(0, 0, 0, 0); if (dd.getTime() >= s) days.push(dd.getTime()); }
      return `<svg class="pp-tl" viewBox="0 0 ${W} ${H}" role="img" aria-label="Timeline of opportunities by category">
        ${days.map(d => `<line x1="${x(d)}" x2="${x(d)}" y1="0" y2="${H - 18}" stroke="#1f3a47"/><text x="${x(d) + 3}" y="${H - 4}" font-size="11" fill="#93aab1">${new Date(d).toLocaleDateString(undefined, { day: "numeric", month: "short" })}</text>`).join("")}
        ${cats.map((c, i) => `<text x="2" y="${i * rowH + 14}" font-size="11" fill="#e8efe6">${esc(labels[c])}</text>
          ${result.groups[c].map(r => `<rect data-key="${esc(key(r))}" x="${x(new Date(r.t_tca).getTime()) - 2}" y="${i * rowH + 3}" width="4" height="${rowH - 6}" rx="1"
            fill="${colors[c]}" opacity="${r.usable ? 1 : 0.35}"><title>${esc(r.name)} · ${esc(fmtLocal(r.t_tca))}</title></rect>`).join("")}`).join("")}
      </svg>`;
    }

    function render() {
      const groups = result.groups;
      const n = result.count;
      const cats = Object.keys(groups);
      const firstBy = c => groups[c].slice().sort(SORTS.next)[0];
      out.innerHTML = `
        <div class="pp-sum"><strong>${n}</strong> opportunities · ${esc(result.query.lat.toFixed(4))}°, ${esc(result.query.lon.toFixed(4))}°
          · ${esc(fmtLocal(result.query.start))} to ${esc(fmtLocal(result.query.end))}<br>
          <span class="muted">Computed in ${result.compute_seconds} s from ${esc(result.elements_source)}. Times in your local time zone.</span></div>
        ${result.warnings.length ? `<details class="pp-warn"><summary>${result.warnings.length} warning${result.warnings.length > 1 ? "s" : ""}</summary><ul>${result.warnings.map(w => `<li>${esc(w)}</li>`).join("")}</ul></details>` : ""}
        <div class="pp-next">${cats.map(c => { const r = firstBy(c); return `<div class="pp-next-c" style="border-color:${colors[c]}"><span>${esc(labels[c])}</span><strong>${r ? esc(fmtLocal(r.t_tca)) : "none"}</strong>${r ? `<small>${esc(r.name)}</small>` : ""}</div>`; }).join("")}</div>
        ${timeline()}
        <div class="pp-row pp-tools">
          <label>Sort <select class="pp-sort">
            <option value="next">Next pass</option><option value="elevation">Max elevation</option>
            <option value="resolution">Resolution</option><option value="xtrack">Closest to nadir</option></select></label>
          <span class="grow"></span>
          <button type="button" data-export="csv">${opt.canDownload ? "Download" : "Copy"} CSV</button>
          <button type="button" data-export="json">${opt.canDownload ? "Download" : "Copy"} JSON</button>
        </div>
        ${result.overlaps.length ? `<details class="pp-ov"><summary>${result.overlaps.length} overlapping windows (2+ satellites within 1 hour)</summary><ul>
          ${result.overlaps.map(o => `<li>${esc(fmtLocal(o.start))}: ${o.assets.map(a => esc(nameOf(a))).join(", ")}</li>`).join("")}</ul></details>` : ""}
        ${cats.map(c => `<details class="pp-group" open><summary><span class="sw" style="background:${colors[c]}"></span>${esc(labels[c])} <span class="muted">(${groups[c].length})</span></summary>
          ${groups[c].length ? `<div class="pp-tbl"><table><thead><tr><th>Satellite</th><th>Time (local)</th><th>Geometry</th><th class="num">Max el.</th></tr></thead><tbody>
          ${groups[c].slice().sort(SORTS[sort]).map(r => `<tr data-key="${esc(key(r))}" class="${activeKey === key(r) ? "on" : ""} ${r.usable ? "" : "dim"}">
            <td>${esc(r.name)}<br><small class="muted">${esc(r.mode)}${r.resolution_m ? ` · ${r.resolution_m >= 1000 ? (r.resolution_m / 1000) + " km" : r.resolution_m + " m"}` : ""}${r.tasking ? " · if tasked" : ""}${r.marginal ? " · swath edge" : ""}</small></td>
            <td title="${esc(fmtUTC(r.t_tca))}">${esc(fmtLocal(r.t_tca))}${r.duration_s && r.method !== "geostationary" ? `<br><small class="muted">${Math.round(r.duration_s / 60)} min visible</small>` : ""}</td>
            <td>${esc(r.direction === "n/a" ? "continuous" : r.direction === "ascending" ? "Asc." : "Desc.")}<br><small class="muted">${r.method === "geostationary" ? "" : `${Math.round(r.cross_track_km)} km ${esc(r.side)}${r.incidence_deg != null ? ` · ${Math.round(r.incidence_deg)}° inc.` : ""}`}</small></td>
            <td class="num">${Math.round(r.max_elevation_deg)}°</td></tr>
            ${r.usable ? "" : `<tr class="dim note"><td colspan="4"><small>${esc(r.reason)}</small></td></tr>`}
            ${activeKey === key(r) && opt.onFindData ? `<tr class="note"><td colspan="4"><button type="button" class="pp-find" data-find="${esc(key(r))}">Find data from ${esc(r.name)} near this date</button></td></tr>` : ""}`).join("")}
          </tbody></table></div>` : `<p class="muted">No opportunities in this window.</p>`}</details>`).join("")}
        <p class="muted pp-foot">Geometric predictions from orbital elements and approximate sensor geometry. A pass shows the satellite <em>can</em> see the point, not that the sensor was switched on; check official acquisition plans where available.</p>`;
      out.querySelector(".pp-sort").value = sort;
    }
    const nameOf = id => (allRows().find(r => r.asset_id === id) || {}).name || id;

    out.addEventListener("change", e => { if (e.target.classList.contains("pp-sort")) { sort = e.target.value; render(); } });
    out.addEventListener("click", async e => {
      const ex = e.target.closest("[data-export]");
      if (ex) {
        const text = ex.dataset.export === "csv" ? toCSV(allRows()) : JSON.stringify(stripFootprints(result), null, 2);
        if (opt.canDownload) {
          const a = document.createElement("a");
          a.href = URL.createObjectURL(new Blob([text], { type: ex.dataset.export === "csv" ? "text/csv" : "application/json" }));
          a.download = `passes_${result.query.lat.toFixed(3)}_${result.query.lon.toFixed(3)}.${ex.dataset.export}`;
          a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
        } else {
          try { await navigator.clipboard.writeText(text); ex.textContent = "Copied"; } catch { ex.textContent = "Copy blocked"; }
          setTimeout(() => render(), 1500);
        }
        return;
      }
      const fd = e.target.closest("[data-find]");
      if (fd) { const row = allRows().find(r => key(r) === fd.dataset.find); if (row) opt.onFindData(row); return; }
      const hit = e.target.closest("[data-key]");
      if (!hit) return;
      activeKey = hit.dataset.key;
      const row = allRows().find(r => key(r) === activeKey);
      if (row) { map.highlight(row); render(); }
    });

    return {
      setTarget(t) { f("lat").value = t.lat.toFixed(5); f("lon").value = t.lon.toFixed(5); },
      get result() { return result; },
    };
  }

  const COLS = ["category", "name", "mission", "mode", "method", "t_tca", "t_aos", "t_los", "duration_s", "max_elevation_deg", "min_range_km",
    "cross_track_km", "side", "direction", "incidence_deg", "sun_elevation_deg", "usable", "marginal", "tasking", "reason", "resolution_m", "access_class", "elements_epoch"];
  function toCSV(rows) {
    const cell = v => { const s = v == null ? "" : String(v); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
    return [COLS.join(","), ...rows.map(r => COLS.map(c => cell(r[c])).join(","))].join("\n");
  }
  function stripFootprints(res) {
    const g = Object.fromEntries(Object.entries(res.groups).map(([k, v]) => [k, v.map(({ footprint, ...r }) => r)]));
    return { ...res, groups: g };
  }
  return { mount, toCSV };
})();
