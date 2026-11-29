/* Mission planner panel, shared by the app (server ranking) and the preview (in-browser ranking).
   PlannerUI.mount({ root, presets: () => Promise<presets>, compute(body) -> Promise<plan>, colors, labels,
                     getGeometry() -> GeoJSON|null, onShowPasses(missionId) })
   PlannerUI.rankLocal(...) is a JavaScript port of backend/satplat/planner.py for the preview.          */
window.PlannerUI = (() => {
  const CATS = ["optical", "sar", "gnss_r", "altimetry", "hyperspectral", "atmospheric", "microwave", "other"];
  const ALL_WEATHER = new Set(["sar", "microwave", "gnss_r", "altimetry"]);
  const ACCESS = { open: 10, open_registration: 8, restricted: 3, commercial: 2 };
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmt = iso => new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });

  function rankLocal(missions, eventsByMission, req, startMs, endMs) {
    const cats = req.categories, days = Math.max((endMs - startMs) / 864e5, 1e-6), out = [];
    for (const [mid, m] of Object.entries(missions)) {
      if (!cats.includes(m.category)) continue;
      const evs = (eventsByMission[mid] || []).slice().sort((a, b) => a.t_tca.localeCompare(b.t_tca));
      const t = evs.map(e => Date.parse(e.t_tca)), reasons = [];
      let mean = null, max = null;
      if (t.length) { const ed = [startMs, ...t, endMs]; const g = ed.slice(1).map((x, i) => (x - ed[i]) / 864e5); mean = days / t.length; max = Math.max(...g); }
      const need = +req.revisit_days;
      const sRev = t.length ? 40 * Math.min(1, need / Math.max(mean, 1e-6)) : 0;
      reasons.push(t.length ? `${t.length} opportunities, one every ${mean.toFixed(1)} days on average (${mean <= need ? "meets" : "slower than"} the ${need}-day need; longest gap ${max.toFixed(1)} days)` : "no usable opportunity in the period");
      const res = m.resolution_m, maxRes = +req.max_resolution_m;
      const sRes = res ? (res <= maxRes ? 25 : 25 * Math.sqrt(maxRes / res)) : 10;
      if (res) reasons.push(`${res} m resolution (${res <= maxRes ? "within" : "coarser than"} ${maxRes} m)`);
      const sCat = 15 * (1 - cats.indexOf(m.category) / Math.max(cats.length, 1));
      let sW = 10;
      if (req.all_weather) { const aw = ALL_WEATHER.has(m.category) && m.day_night === "day_night"; sW = aw ? 10 : 3; reasons.push(aw ? "works through cloud and at night" : "needs clear daytime skies"); }
      const sAcc = ACCESS[m.access_class] ?? 5;
      reasons.push({ open: "open data", open_registration: "free with registration", restricted: "restricted access", commercial: "commercial licence" }[m.access_class] || "");
      let score = sRev + sRes + sCat + sW + sAcc;
      if (m.tasking && !req.tasking_ok) { score *= 0.6; reasons.push("acquires only on request (tasking)"); }
      const cov = evs.map(e => e.aoi_coverage).filter(x => x != null);
      out.push({ mission_id: mid, name: m.name, agency: m.agency, category: m.category, resolution_m: res, access_class: m.access_class, portals: m.portals || [],
        score: +score.toFixed(1), opportunities: t.length, mean_revisit_days: mean && +mean.toFixed(2), max_gap_days: max && +max.toFixed(2),
        next: evs[0] ? evs[0].t_tca : null, mean_aoi_coverage: cov.length ? +(cov.reduce((a, b) => a + b, 0) / cov.length).toFixed(2) : null,
        reasons: reasons.filter(Boolean), parts: { revisit: +sRev.toFixed(1), resolution: +sRes.toFixed(1), category: +sCat.toFixed(1), weather: sW, access: sAcc } });
    }
    return out.sort((a, b) => b.score - a.score);
  }

  function mount(opt) {
    const { root, colors, labels } = opt;
    let presets = {}, plan = null;
    root.innerHTML = `<p class="muted">Loading planner presets...</p>`;
    opt.presets().then(p => { presets = p; renderForm("flood"); }).catch(e => { root.innerHTML = `<p class="pp-err">${esc(e.message)}</p>`; });

    function renderForm(app) {
      const p = presets[app];
      const today = new Date().toISOString().slice(0, 10);
      root.innerHTML = `
        <form class="pp-form" id="plan-form">
          <label>Application<select name="app">${Object.entries(presets).map(([k, v]) => `<option value="${esc(k)}" ${k === app ? "selected" : ""}>${esc(v.label)}</option>`).join("")}</select></label>
          ${p.note ? `<p class="muted pp-hint" style="margin:0">${esc(p.note)}</p>` : ""}
          <p class="muted pp-hint plan-where" style="margin:0"></p>
          <div class="pp-row"><label>Start<input name="start" type="date" value="${today}"></label>
            <label>Days<input name="days" type="number" min="1" max="60" value="30"></label></div>
          <fieldset class="pp-cats"><legend>Categories (priority order from the preset)</legend>
            ${CATS.map(c => `<label class="pp-chip"><input type="checkbox" name="cat" value="${c}" ${p.categories.includes(c) ? "checked" : ""}><span class="sw" style="background:${colors[c]}"></span>${esc(labels[c])}</label>`).join("")}</fieldset>
          <div class="pp-row"><label>Coarsest useful pixel (m)<input name="res" type="number" min="1" value="${p.max_resolution_m}"></label>
            <label>Needed revisit (days)<input name="rev" type="number" min="0.1" step="0.1" value="${p.revisit_days}"></label></div>
          <label class="pp-check"><input type="checkbox" name="aw" ${p.all_weather ? "checked" : ""}> Must work through cloud and at night</label>
          <label class="pp-check"><input type="checkbox" name="task" ${p.tasking_ok ? "checked" : ""}> Accept missions that acquire only on request</label>
          <button class="primary" type="submit">Rank missions</button>
        </form><div class="pp-out" id="plan-out"></div>`;
      where();
      const f = root.querySelector("#plan-form");
      f.app.onchange = () => renderForm(f.app.value);
      f.onsubmit = async e => {
        e.preventDefault();
        const geometry = opt.getGeometry();
        if (!geometry) { root.querySelector("#plan-out").innerHTML = `<p class="pp-err">Set a target or draw an area on the globe first.</p>`; return; }
        const order = presets[f.app.value].categories;
        const cats = [...f.querySelectorAll("input[name=cat]:checked")].map(i => i.value).sort((a, b) => (order.indexOf(a) + 1 || 99) - (order.indexOf(b) + 1 || 99));
        if (!cats.length) { root.querySelector("#plan-out").innerHTML = `<p class="pp-err">Pick at least one category.</p>`; return; }
        const body = { application: f.app.value, geometry, start: new Date(f.start.value + "T00:00:00").toISOString(), days: +f.days.value,
          categories: cats, max_resolution_m: +f.res.value, revisit_days: +f.rev.value, all_weather: f.aw.checked, tasking_ok: f.task.checked };
        root.querySelector("#plan-out").innerHTML = `<p class="muted">Computing ${body.days} days of opportunities and ranking missions...</p>`;
        f.querySelector("button[type=submit]").disabled = true;
        try { plan = await opt.compute(body); renderPlan(); }
        catch (err) { root.querySelector("#plan-out").innerHTML = `<p class="pp-err">${esc(err.message)}</p>`; }
        finally { f.querySelector("button[type=submit]").disabled = false; }
      };
    }
    function where() {
      const el = root.querySelector(".plan-where"); if (!el) return;
      const g = opt.getGeometry();
      el.textContent = !g ? "Click the globe or draw an area to choose where." : g.type === "Polygon" ? `Area of interest: drawn polygon (${g.coordinates[0].length - 1} vertices).` : `Point: ${g.coordinates[1].toFixed(4)}°, ${g.coordinates[0].toFixed(4)}°.`;
    }
    function renderPlan() {
      const out = root.querySelector("#plan-out"), r = plan.ranked, c = plan.combined_top;
      out.innerHTML = `
        <div class="pp-sum"><strong>${r.length}</strong> missions ranked for <strong>${esc(plan.requirements.label)}</strong> over ${plan.query.days} days
          <br><span class="muted">Computed in ${plan.compute_seconds} s. Score out of 100: revisit 40, resolution 25, category 15, weather 10, access 10.</span></div>
        ${c ? `<div class="plan-combo">Using the top ${c.missions.length} together: <strong>${c.opportunities}</strong> opportunities, one every <strong>${c.mean_gap_days}</strong> days, longest gap ${c.max_gap_days} days.</div>` : ""}
        ${plan.warnings.length ? `<details class="pp-warn"><summary>${plan.warnings.length} warning(s)</summary><ul>${plan.warnings.map(w => `<li>${esc(w)}</li>`).join("")}</ul></details>` : ""}
        <ol class="plan-list">${r.map(m => `<li>
          <div class="plan-head"><span class="sw" style="background:${colors[m.category]}"></span><strong>${esc(m.name)}</strong><span class="muted">${esc(labels[m.category])} · ${esc(m.agency)}</span>
            <span class="grow"></span><strong class="plan-score">${m.score}</strong></div>
          <div class="plan-bar" title="${esc(Object.entries(m.parts).map(([k, v]) => `${k} ${v}`).join(", "))}">${Object.entries(m.parts).map(([k, v]) => `<span class="pb-${k}" style="width:${v}%"></span>`).join("")}</div>
          <div class="muted plan-meta">${m.opportunities} opps${m.mean_revisit_days ? ` · every ${m.mean_revisit_days} d` : ""}${m.max_gap_days ? ` · max gap ${m.max_gap_days} d` : ""}${m.mean_aoi_coverage != null ? ` · ${Math.round(m.mean_aoi_coverage * 100)}% of area per pass` : ""}${m.next ? ` · next ${esc(fmt(m.next))}` : ""}</div>
          <details><summary>Why</summary><ul>${m.reasons.map(x => `<li>${esc(x)}</li>`).join("")}</ul>
            ${m.portals && m.portals.length ? `<p>Data: ${m.portals.map(p => `<a href="${esc(p.url)}" target="_blank" rel="noopener">${esc(p.name)}</a>`).join(" · ")}</p>` : ""}
            ${opt.onShowPasses ? `<button type="button" data-passes="${esc(m.mission_id)}">Show this mission's passes</button>` : ""}</details>
        </li>`).join("")}</ol>`;
    }
    root.addEventListener("click", e => { const b = e.target.closest("[data-passes]"); if (b && opt.onShowPasses) opt.onShowPasses(b.dataset.passes, plan); });
    return { refreshWhere: where };
  }
  return { mount, rankLocal };
})();
