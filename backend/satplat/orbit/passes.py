"""Location-based observation opportunities.

A geometric *pass* (satellite above the horizon) is not an *observation*. For each satellite we
find ground-track approaches to the target, refine the time of closest approach (TCA) to ~1 s,
then apply the sensor's footprint model (swath, nadir, side-looking access, agile tasking,
GNSS-R envelope, geostationary) to decide whether the target can actually be imaged.

Every event carries `method` so users can tell geometry from published plans.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

import numpy as np

from ..catalogue import Mode
from .astro import (
    R_MEAN,
    bearing_deg,
    destination,
    ecef_to_geodetic,
    ground_range_for_incidence,
    ground_range_for_off_nadir,
    haversine_km,
    incidence_for_ground_range,
    jd_to_datetime,
    look_angles,
    sun_elevation_deg,
    teme_to_ecef,
)
from .propagator import Propagator

COARSE_STEP_S = 30.0
MARGINAL_KM = 5.0


@dataclass
class PassQuery:
    lat: float
    lon: float
    jd_start: float
    days: float = 7.0
    min_elevation_deg: float = 0.0  # mask for AOS/LOS of the geometric pass
    sun_min_deg: float = 10.0  # optical needs the sun at least this high
    usable_only: bool = False
    include_tasking: bool = True
    footprints: bool = True
    nadir_tolerance_km: Optional[float] = None  # overrides swath_km for nadir instruments


@dataclass
class Event:
    asset_id: str
    mode: str
    method: str
    t_tca: str
    t_aos: Optional[str]
    t_los: Optional[str]
    duration_s: Optional[float]
    max_elevation_deg: float
    min_range_km: float
    cross_track_km: float
    side: str
    direction: str
    incidence_deg: Optional[float]
    sun_elevation_deg: float
    usable: bool
    reason: str
    marginal: bool
    tasking: bool
    footprint: Optional[dict] = field(default=None)

    def to_dict(self) -> dict:
        return asdict(self)


def _iso(jd: float) -> str:
    return jd_to_datetime(jd).isoformat(timespec="seconds").replace("+00:00", "Z")


def _reach_km(mode: Mode, alt_km: float, nadir_tol: Optional[float] = None) -> tuple[float, float, str]:
    """(inner, outer) cross-track ground distance covered, and the side rule."""
    m = mode.model
    if m == "nadir" and nadir_tol:
        return 0.0, nadir_tol, "both"
    if m in ("swath", "nadir", "specular"):
        return 0.0, (mode.swath_km or 10.0) / 2, "both"
    if m == "access":
        if mode.ground_range_km:
            near, far = mode.ground_range_km
        else:
            near = ground_range_for_incidence(mode.incidence_deg[0], alt_km)
            far = ground_range_for_incidence(mode.incidence_deg[1], alt_km)
        return near, far, mode.look_side
    if m == "tasking":
        return 0.0, ground_range_for_off_nadir(mode.max_off_nadir_deg or 20, alt_km) + (mode.swath_km or 0) / 2, "both"
    return 0.0, 0.0, "both"


def _method(mode: Mode) -> str:
    return {
        "swath": "swath_geometric",
        "nadir": "nadir_track",
        "access": "access_geometric",
        "tasking": "access_tasking",
        "specular": "specular_envelope_approx",
        "geo": "geostationary",
    }[mode.model]


def find_events(prop: Propagator, asset_ids: list[str], modes: list[Mode], q: PassQuery,
                sat_index: Optional[list[int]] = None) -> list[Event]:
    """asset_ids/modes are parallel lists; sat_index[i] is the propagator row for entry i
    (defaults to i). Several entries may share one satellite (e.g. two modes)."""
    sat_index = sat_index if sat_index is not None else list(range(len(asset_ids)))
    n_t = int(q.days * 86400 / COARSE_STEP_S) + 1
    jd = q.jd_start + np.arange(n_t) * COARSE_STEP_S / 86400.0
    r_all, ok_all = prop.positions(jd)
    events: list[Event] = []
    for aid, mode, i in zip(asset_ids, modes, sat_index):
        if mode.model == "none":
            continue
        r = teme_to_ecef(r_all[i], jd)
        ok = ok_all[i]
        if mode.model == "geo":
            ev = _geo_event(aid, mode, r, ok, jd, q)
            if ev:
                events.append(ev)
            continue
        lat, lon, alt = ecef_to_geodetic(r)
        d = np.where(ok, haversine_km(q.lat, q.lon, lat, lon), np.inf)
        alt_typ = float(np.median(alt[ok])) if ok.any() else 700.0
        _inner, outer, _side = _reach_km(mode, alt_typ, q.nadir_tolerance_km)
        if mode.model == "tasking" and not q.include_tasking:
            continue
        # along-track spacing between coarse samples is ~ v * dt; a true minimum can hide half a step away
        slack = 7.8 * COARSE_STEP_S / 2 + 20
        cand = np.where((d[1:-1] <= d[:-2]) & (d[1:-1] <= d[2:]) & (d[1:-1] < outer + slack))[0] + 1
        last_tca = -np.inf
        for k in cand:
            if (jd[k] - last_tca) * 86400 < 240:  # same approach seen twice on a flat minimum
                continue
            ev = _refine(prop, i, aid, mode, jd[k], q)
            if ev is None:
                continue
            last_tca = jd[k]
            if ev.usable or not q.usable_only:
                events.append(ev)
    events.sort(key=lambda e: e.t_tca)
    return events


def _refine(prop: Propagator, idx: int, aid: str, mode: Mode, jd_c: float, q: PassQuery) -> Optional[Event]:
    # 1 s grid across +-60 s locates the TCA
    jd = jd_c + np.arange(-60, 61) / 86400.0
    r, ok = prop.position_one(idx, jd)
    if not ok.any():
        return None
    re = teme_to_ecef(r, jd)
    lat, lon, alt = ecef_to_geodetic(re)
    d = np.where(ok, haversine_km(q.lat, q.lon, lat, lon), np.inf)
    k = int(np.argmin(d))
    if k in (0, len(d) - 1):
        return None  # minimum not bracketed; a neighbouring candidate will catch it
    xtrack, h = float(d[k]), float(alt[k])
    inner, outer, side_rule = _reach_km(mode, h, q.nadir_tolerance_km)

    track = bearing_deg(lat[k - 1], lon[k - 1], lat[k + 1], lon[k + 1])
    to_target = bearing_deg(lat[k], lon[k], q.lat, q.lon)
    diff = (to_target - track + 540) % 360 - 180
    side = "nadir" if xtrack < 0.5 else ("right" if diff > 0 else "left")

    covered = inner <= xtrack <= outer and (side_rule == "both" or side == side_rule or side == "nadir")
    if not covered:
        return None
    marginal = min(abs(xtrack - outer), abs(xtrack - inner) if inner > 0 else np.inf) < MARGINAL_KM

    jd_tca = float(jd[k])
    direction = "ascending" if lat[k + 1] > lat[k - 1] else "descending"
    sun = float(sun_elevation_deg(jd_tca, q.lat, q.lon))
    usable, reason = True, "ok"
    if mode.day_night == "day_only" and sun < q.sun_min_deg:
        usable, reason = False, f"sun {sun:.0f} deg below {q.sun_min_deg:.0f} deg (optical needs daylight)"
    tasking = mode.model == "tasking"
    if tasking:
        reason = "possible only if the satellite is tasked" if usable else reason

    aos, los, dur, max_el, min_rng = _horizon_pass(prop, idx, jd_tca, q)
    inc = incidence_for_ground_range(xtrack, h) if mode.model in ("access", "tasking") else None
    fp = _footprint(prop, idx, jd_tca, mode, h, q.nadir_tolerance_km) if q.footprints else None
    return Event(
        asset_id=aid, mode=mode.name, method=_method(mode), t_tca=_iso(jd_tca),
        t_aos=aos, t_los=los, duration_s=dur, max_elevation_deg=round(max_el, 1),
        min_range_km=round(min_rng, 1), cross_track_km=round(xtrack, 1), side=side,
        direction=direction, incidence_deg=round(inc, 1) if inc is not None else None,
        sun_elevation_deg=round(sun, 1), usable=usable, reason=reason, marginal=bool(marginal),
        tasking=tasking, footprint=fp,
    )


def _horizon_pass(prop: Propagator, idx: int, jd_tca: float, q: PassQuery):
    """AOS/LOS above the elevation mask around the TCA (10 s scan over +-20 min)."""
    jd = jd_tca + np.arange(-1200, 1201, 10) / 86400.0
    r, ok = prop.position_one(idx, jd)
    el, _az, rng = look_angles(teme_to_ecef(r, jd), q.lat, q.lon)
    el = np.where(ok, el, -90)
    c = len(jd) // 2
    max_el, min_rng = float(el.max()), float(rng[ok].min()) if ok.any() else float("nan")
    if el[c] < q.min_elevation_deg:
        return None, None, None, max_el, min_rng
    a = c
    while a > 0 and el[a - 1] >= q.min_elevation_deg:
        a -= 1
    b = c
    while b < len(el) - 1 and el[b + 1] >= q.min_elevation_deg:
        b += 1
    return _iso(jd[a]), _iso(jd[b]), float((jd[b] - jd[a]) * 86400), max_el, min_rng


def _footprint(prop: Propagator, idx: int, jd_tca: float, mode: Mode, alt_km: float, nadir_tol: Optional[float] = None) -> dict:
    """Imaged strip around the TCA as a GeoJSON polygon (or two, for both-sided access)."""
    jd = jd_tca + np.arange(-90, 91, 10) / 86400.0
    r, _ok = prop.position_one(idx, jd)
    lat, lon, _ = ecef_to_geodetic(teme_to_ecef(r, jd))
    brg = np.empty_like(lat)
    brg[:-1] = bearing_deg(lat[:-1], lon[:-1], lat[1:], lon[1:])
    brg[-1] = brg[-2]
    inner, outer, side_rule = _reach_km(mode, alt_km, nadir_tol)
    sides = {"both": (-1, 1), "right": (1,), "left": (-1,)}[side_rule]
    if mode.model in ("swath", "nadir", "specular", "tasking"):
        bands = [(-outer, outer)]
    else:
        bands = [(s * inner, s * outer) if s > 0 else (s * outer, s * inner) for s in sides]
    polys = []
    for lo, hi in bands:
        left = [_offset(lat[j], lon[j], brg[j], lo) for j in range(len(lat))]
        right = [_offset(lat[j], lon[j], brg[j], hi) for j in range(len(lat))]
        ring = left + right[::-1] + [left[0]]
        polys.append([_unwrap(ring)])
    if len(polys) == 1:
        return {"type": "Polygon", "coordinates": polys[0]}
    return {"type": "MultiPolygon", "coordinates": polys}


def _offset(lat, lon, brg, dist):
    """Signed cross-track offset: positive = right of track."""
    b = brg + (90 if dist >= 0 else -90)
    la, lo = destination(lat, lon, b, abs(dist))
    return [float(lo), float(la)]


def _unwrap(ring):
    """Keep longitudes continuous so a strip crossing +-180 stays one shape (renderers accept >180)."""
    out = [ring[0]]
    for lo, la in ring[1:]:
        prev = out[-1][0]
        while lo - prev > 180:
            lo -= 360
        while lo - prev < -180:
            lo += 360
        out.append([round(lo, 5), round(la, 5)])
    out[0] = [round(out[0][0], 5), round(out[0][1], 5)]
    return out


def _geo_event(aid: str, mode: Mode, r_ecef, ok, jd, q: PassQuery) -> Optional[Event]:
    el, _az, rng = look_angles(r_ecef[ok], q.lat, q.lon)
    if el.size == 0 or float(np.median(el)) < mode.min_elevation_deg:
        return None
    return Event(
        asset_id=aid, mode=mode.name, method="geostationary", t_tca=_iso(float(jd[0])),
        t_aos=_iso(float(jd[0])), t_los=_iso(float(jd[-1])), duration_s=float((jd[-1] - jd[0]) * 86400),
        max_elevation_deg=round(float(el.max()), 1), min_range_km=round(float(rng.min()), 1),
        cross_track_km=0.0, side="n/a", direction="n/a", incidence_deg=None,
        sun_elevation_deg=round(float(sun_elevation_deg(jd[0], q.lat, q.lon)), 1),
        usable=True, reason="continuous coverage from geostationary orbit", marginal=False,
        tasking=False, footprint=None,
    )


def overlaps(events: list[Event], window_s: float = 3600.0) -> list[dict]:
    """Groups of different satellites observing within window_s of each other."""
    ev = sorted((e for e in events if e.method != "geostationary" and e.usable), key=lambda e: e.t_tca)
    from datetime import datetime

    ts = [datetime.fromisoformat(e.t_tca.replace("Z", "+00:00")).timestamp() for e in ev]
    groups, i = [], 0
    while i < len(ev):
        j = i
        while j + 1 < len(ev) and ts[j + 1] - ts[i] <= window_s:
            j += 1
        sats = sorted({e.asset_id for e in ev[i : j + 1]})
        if len(sats) > 1:
            groups.append({"start": ev[i].t_tca, "end": ev[j].t_tca, "assets": sats})
        i = j + 1
    return groups


EARTH_RADIUS_KM = R_MEAN
