/* In-browser pass engine: a JavaScript port of backend/satplat/orbit/passes.py.
   Used by the preview page (no server) and available as an offline fallback.
   PassEngine.compute({ sats, pos, q }) -> result with the /api/v1/passes JSON shape.
   - sats: [{ id, name, mission, agency, category, status, access_class, mode }]
   - pos(sat, ms) -> { lat, lon, alt } (deg, deg, km) or null                                  */
window.PassEngine = (() => {
  const R = 6371.0088, D2R = Math.PI / 180, STEP_S = 60, MARGINAL_KM = 5;
  const LABELS = { optical: "Optical", sar: "SAR", gnss_r: "GNSS-R", altimetry: "Altimetry", hyperspectral: "Hyperspectral",
    atmospheric: "Atmospheric & weather", microwave: "Microwave & passive", other: "Other EO" };
  const CATS = Object.keys(LABELS);

  function hav(la1, lo1, la2, lo2) {
    const p1 = la1 * D2R, p2 = la2 * D2R, dp = p2 - p1, dl = (lo2 - lo1) * D2R;
    const a = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(Math.min(1, Math.max(0, a))));
  }
  function bearing(la1, lo1, la2, lo2) {
    const p1 = la1 * D2R, p2 = la2 * D2R, dl = (lo2 - lo1) * D2R;
    return ((Math.atan2(Math.sin(dl) * Math.cos(p2), Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl)) / D2R) + 360) % 360;
  }
  function dest(la, lo, brg, d) {
    const p1 = la * D2R, l1 = lo * D2R, b = brg * D2R, a = d / R;
    const p2 = Math.asin(Math.sin(p1) * Math.cos(a) + Math.cos(p1) * Math.sin(a) * Math.cos(b));
    const l2 = l1 + Math.atan2(Math.sin(b) * Math.sin(a) * Math.cos(p1), Math.cos(a) - Math.sin(p1) * Math.sin(p2));
    return [((l2 / D2R + 540) % 360) - 180, p2 / D2R];
  }
  const grInc = (inc, h) => { const th = inc * D2R, al = Math.asin(R * Math.sin(th) / (R + h)); return R * (th - al); };
  const grOff = (off, h) => { const a = off * D2R, s = (R + h) / R * Math.sin(a); if (s >= 1) return R * Math.acos(R / (R + h)); return R * (Math.asin(s) - a); };
  const incAt = (g, h) => { const gam = g / R, rs = R + h, rho = Math.sqrt(R * R + rs * rs - 2 * R * rs * Math.cos(gam)); return (Math.asin(Math.min(1, R * Math.sin(gam) / rho)) + gam) / D2R; };

  function reach(m, h, tol) {
    if (m.model === "nadir" && tol) return [0, tol, "both"];
    if (["swath", "nadir", "specular"].includes(m.model)) return [0, (m.swath_km || 10) / 2, "both"];
    if (m.model === "access") {
      const [n, f] = m.ground_range_km || [grInc(m.incidence_deg[0], h), grInc(m.incidence_deg[1], h)];
      return [n, f, m.look_side];
    }
    if (m.model === "tasking") return [0, grOff(m.max_off_nadir_deg || 20, h) + (m.swath_km || 0) / 2, "both"];
    return [0, 0, "both"];
  }
  const METHOD = { swath: "swath_geometric", nadir: "nadir_track", access: "access_geometric", tasking: "access_tasking", specular: "specular_envelope_approx", geo: "geostationary" };

  // sun elevation (Astronomical Almanac low precision) and GMST (IAU-82)
  const jd = ms => ms / 864e5 + 2440587.5;
  function gmst(ms) { const T = (jd(ms) - 2451545) / 36525; const s = 67310.54841 + (876600 * 3600 + 8640184.812866) * T + 0.093104 * T * T - 6.2e-6 * T ** 3; return (((s % 86400) + 86400) % 86400) / 240 * D2R; }
  function sunEl(ms, lat, lon) {
    const n = jd(ms) - 2451545, L = (280.46 + 0.9856474 * n) * D2R, g = (357.528 + 0.9856003 * n) * D2R;
    const lam = L + 1.915 * D2R * Math.sin(g) + 0.02 * D2R * Math.sin(2 * g), eps = (23.439 - 4e-7 * n) * D2R;
    const ra = Math.atan2(Math.cos(eps) * Math.sin(lam), Math.cos(lam)), dec = Math.asin(Math.sin(eps) * Math.sin(lam));
    const ha = gmst(ms) + lon * D2R - ra, p = lat * D2R;
    return Math.asin(Math.sin(p) * Math.sin(dec) + Math.cos(p) * Math.cos(dec) * Math.cos(ha)) / D2R;
  }
  // elevation and range from an observer, spherical Earth (ample for pass windows)
  function look(p, lat, lon) {
    const v = (la, lo, r) => [r * Math.cos(la * D2R) * Math.cos(lo * D2R), r * Math.cos(la * D2R) * Math.sin(lo * D2R), r * Math.sin(la * D2R)];
    const s = v(p.lat, p.lon, R + p.alt), o = v(lat, lon, R), d = [s[0] - o[0], s[1] - o[1], s[2] - o[2]];
    const rng = Math.hypot(...d), up = (d[0] * o[0] + d[1] * o[1] + d[2] * o[2]) / R;
    return { el: Math.asin(up / rng) / D2R, rng };
  }
  const iso = ms => new Date(ms).toISOString().slice(0, 19) + "Z";

  function refine(sat, pos, msC, q) {
    const pts = [];
    for (let t = -90; t <= 90; t++) pts.push(pos(sat, msC + t * 1000));
    if (pts.some(p => !p)) return null;
    const d = pts.map(p => hav(q.lat, q.lon, p.lat, p.lon));
    let k = 0; for (let i = 1; i < d.length; i++) if (d[i] < d[k]) k = i;
    if (k === 0 || k === d.length - 1) return null;
    const m = sat.mode, p = pts[k], x = d[k], h = p.alt;
    const [inner, outer, rule] = reach(m, h, q.nadir_tolerance_km);
    const trk = bearing(pts[k - 1].lat, pts[k - 1].lon, pts[k + 1].lat, pts[k + 1].lon);
    const diff = ((bearing(p.lat, p.lon, q.lat, q.lon) - trk + 540) % 360) - 180;
    const side = x < 0.5 ? "nadir" : diff > 0 ? "right" : "left";
    if (!(x >= inner && x <= outer && (rule === "both" || side === rule || side === "nadir"))) return null;
    const ms = msC + (k - 90) * 1000;
    const sun = sunEl(ms, q.lat, q.lon);
    let usable = true, reason = "ok";
    if (m.day_night === "day_only" && sun < q.sun_min_deg) { usable = false; reason = `sun ${sun.toFixed(0)} deg below ${q.sun_min_deg} deg (optical needs daylight)`; }
    if (m.model === "tasking" && usable) reason = "possible only if the satellite is tasked";
    // horizon pass around TCA (10 s over +-20 min)
    const els = []; for (let t = -1200; t <= 1200; t += 10) { const pp = pos(sat, ms + t * 1000); els.push(pp ? look(pp, q.lat, q.lon) : { el: -90, rng: Infinity }); }
    const c = 120; let a = c, b = c;
    const maxEl = Math.max(...els.map(e => e.el)), minR = Math.min(...els.map(e => e.rng));
    let aos = null, los = null, dur = null;
    if (els[c].el >= q.min_elevation_deg) {
      while (a > 0 && els[a - 1].el >= q.min_elevation_deg) a--;
      while (b < els.length - 1 && els[b + 1].el >= q.min_elevation_deg) b++;
      aos = iso(ms + (a - c) * 10000); los = iso(ms + (b - c) * 10000); dur = (b - a) * 10;
    }
    const marginal = Math.min(Math.abs(x - outer), inner > 0 ? Math.abs(x - inner) : Infinity) < MARGINAL_KM;
    return {
      asset_id: sat.id, mode: m.name, method: METHOD[m.model], t_tca: iso(ms), t_aos: aos, t_los: los, duration_s: dur,
      max_elevation_deg: +maxEl.toFixed(1), min_range_km: +minR.toFixed(1), cross_track_km: +x.toFixed(1), side,
      direction: pts[k + 1].lat > pts[k - 1].lat ? "ascending" : "descending",
      incidence_deg: ["access", "tasking"].includes(m.model) ? +incAt(x, h).toFixed(1) : null,
      sun_elevation_deg: +sun.toFixed(1), usable, reason, marginal, tasking: m.model === "tasking",
      footprint: q.footprints ? footprint(sat, pos, ms, h, q.nadir_tolerance_km) : null,
    };
  }

  function footprint(sat, pos, ms, h, tol) {
    const pts = []; for (let t = -90; t <= 90; t += 10) { const p = pos(sat, ms + t * 1000); if (p) pts.push(p); }
    if (pts.length < 3) return null;
    const brg = pts.map((p, i) => i < pts.length - 1 ? bearing(p.lat, p.lon, pts[i + 1].lat, pts[i + 1].lon) : null);
    brg[brg.length - 1] = brg[brg.length - 2];
    const [inner, outer, rule] = reach(sat.mode, h, tol);
    const bands = ["swath", "nadir", "specular", "tasking"].includes(sat.mode.model) ? [[-outer, outer]]
      : ({ both: [-1, 1], right: [1], left: [-1] }[rule]).map(s => (s > 0 ? [inner, outer] : [-outer, -inner]));
    const off = (p, b, d) => dest(p.lat, p.lon, b + (d >= 0 ? 90 : -90), Math.abs(d));
    const unwrap = ring => { const o = [ring[0]]; for (let i = 1; i < ring.length; i++) { let [lo, la] = ring[i]; const pv = o[o.length - 1][0]; while (lo - pv > 180) lo -= 360; while (lo - pv < -180) lo += 360; o.push([lo, la]); } return o; };
    const polys = bands.map(([lo, hi]) => { const L = pts.map((p, i) => off(p, brg[i], lo)), Rr = pts.map((p, i) => off(p, brg[i], hi)); return [unwrap([...L, ...Rr.reverse(), L[0]])]; });
    return polys.length === 1 ? { type: "Polygon", coordinates: polys[0] } : { type: "MultiPolygon", coordinates: polys };
  }

  function geoEvent(sat, pos, q, msStart, msEnd) {
    const p = pos(sat, msStart); if (!p) return null;
    const { el, rng } = look(p, q.lat, q.lon);
    if (el < (sat.mode.min_elevation_deg ?? 10)) return null;
    return { asset_id: sat.id, mode: sat.mode.name, method: "geostationary", t_tca: iso(msStart), t_aos: iso(msStart), t_los: iso(msEnd),
      duration_s: (msEnd - msStart) / 1000, max_elevation_deg: +el.toFixed(1), min_range_km: +rng.toFixed(1), cross_track_km: 0, side: "n/a",
      direction: "n/a", incidence_deg: null, sun_elevation_deg: +sunEl(msStart, q.lat, q.lon).toFixed(1), usable: true,
      reason: "continuous coverage from geostationary orbit", marginal: false, tasking: false, footprint: null };
  }

  async function compute({ sats, pos, q, source }) {
    const t0 = performance.now();
    const msStart = new Date(q.start).getTime(), msEnd = msStart + q.days * 864e5;
    const cats = new Set(q.categories), events = [], warnings = new Set();
    const chosen = sats.filter(s => cats.has(s.category));
    for (let si = 0; si < chosen.length; si++) {
      const s = chosen[si], m = s.mode;
      if (s.status === "ending") warnings.add(`${s.mission}: mission is ending; check status before planning`);
      if (m.model === "none" || (m.model === "tasking" && !q.include_tasking)) continue;
      if (m.model === "geo") { const ev = geoEvent(s, pos, q, msStart, msEnd); if (ev) events.push(ev); continue; }
      const n = Math.floor((msEnd - msStart) / (STEP_S * 1000)) + 1, d = new Float64Array(n);
      let altSum = 0, altN = 0;
      for (let i = 0; i < n; i++) { const p = pos(s, msStart + i * STEP_S * 1000); d[i] = p ? hav(q.lat, q.lon, p.lat, p.lon) : Infinity; if (p) { altSum += p.alt; altN++; } }
      const [, outer] = reach(m, altN ? altSum / altN : 700, q.nadir_tolerance_km), slack = 7.8 * STEP_S / 2 + 20;
      let last = -Infinity;
      for (let i = 1; i < n - 1; i++) {
        if (!(d[i] <= d[i - 1] && d[i] <= d[i + 1] && d[i] < outer + slack)) continue;
        const ms = msStart + i * STEP_S * 1000;
        if (ms - last < 240000) continue;
        const ev = refine(s, pos, ms, q);
        if (!ev) continue;
        last = ms;
        if (ev.usable || !q.usable_only) events.push(ev);
      }
      if (si % 4 === 3) await new Promise(r => setTimeout(r, 0)); // keep the page responsive
    }
    events.sort((a, b) => a.t_tca.localeCompare(b.t_tca));
    const byId = Object.fromEntries(sats.map(s => [s.id, s]));
    const groups = Object.fromEntries(CATS.filter(c => cats.has(c)).map(c => [c, []]));
    for (const e of events) {
      const s = byId[e.asset_id];
      groups[s.category].push({ ...e, name: s.name, mission: s.mission, agency: s.agency, category: s.category,
        resolution_m: s.mode.resolution_m ?? null, access_class: s.access_class, elements_epoch: s.elements_epoch || null });
    }
    // overlaps: different satellites within 1 hour
    const ev = events.filter(e => e.usable && e.method !== "geostationary"), ov = [];
    for (let i = 0; i < ev.length;) {
      let j = i; const ti = Date.parse(ev[i].t_tca);
      while (j + 1 < ev.length && Date.parse(ev[j + 1].t_tca) - ti <= 3600e3) j++;
      const ids = [...new Set(ev.slice(i, j + 1).map(e => e.asset_id))].sort();
      if (ids.length > 1) ov.push({ start: ev[i].t_tca, end: ev[j].t_tca, assets: ids });
      i = j + 1;
    }
    return { query: { ...q, end: new Date(msEnd).toISOString() }, computed_at: new Date().toISOString(),
      compute_seconds: +((performance.now() - t0) / 1000).toFixed(2), elements_source: source || "in-browser",
      category_labels: LABELS, groups, count: events.length, overlaps: ov, warnings: [...warnings].sort() };
  }
  return { compute };
})();
