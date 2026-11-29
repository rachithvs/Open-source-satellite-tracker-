"""GNSS-R specular points: where a navigation signal reflects off the Earth into the receiver.

The measurement location of a GNSS-R mission (CYGNSS, HydroGNSS) is the specular point, not the
receiver's sub-satellite point. For a spherical Earth the specular point S minimises the path
|R - S| + |T - S|; we solve it by projected gradient steps (vectorised over transmitters and time).
Receivers track only a few reflections at once; we keep up to `max_tracked` per epoch, preferring
low incidence angles (strongest antenna gain near nadir).
"""
from __future__ import annotations

from typing import Optional, Sequence

import numpy as np

from .astro import R_MEAN, haversine_km, jd_to_datetime, sun_elevation_deg, teme_to_ecef

MAX_INCIDENCE_DEG = 65.0


def _unit(v):
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def specular_points(rx: np.ndarray, tx: np.ndarray, iters: int = 60) -> tuple[np.ndarray, np.ndarray]:
    """Specular points (ECEF km, on a sphere of radius R_MEAN) and incidence angles (deg).
    rx, tx: (..., 3) broadcastable ECEF positions in km."""
    rx, tx = np.broadcast_arrays(rx, tx)
    s = R_MEAN * _unit(rx)  # start at the receiver nadir: the specular point lies close to it
    for _ in range(iters):
        dr_v, dt_v = rx - s, tx - s
        dr, dt = np.linalg.norm(dr_v, axis=-1, keepdims=True), np.linalg.norm(dt_v, axis=-1, keepdims=True)
        n = s / R_MEAN
        g = dr_v / dr + dt_v / dt
        gt = g - np.sum(g * n, axis=-1, keepdims=True) * n
        s = R_MEAN * _unit(s + (dr * dt / (dr + dt)) * gt)
    n = s / R_MEAN
    ur = _unit(rx - s)
    inc = np.rad2deg(np.arccos(np.clip(np.sum(ur * n, axis=-1), -1, 1)))
    return s, inc


def _latlon(s):
    return np.rad2deg(np.arcsin(np.clip(s[..., 2] / R_MEAN, -1, 1))), np.rad2deg(np.arctan2(s[..., 1], s[..., 0]))


class SpecularSolver:
    def __init__(self, rx_prop, tx_prop, tx_names: Sequence[str], max_tracked: int = 4):
        self.rx, self.tx, self.names, self.max_tracked = rx_prop, tx_prop, list(tx_names), max_tracked

    def _solve(self, rx_idx: int, jd: np.ndarray):
        r, ok = self.rx.position_one(rx_idx, jd)
        rx = teme_to_ecef(r, jd)  # (n_t, 3)
        tr, tok = self.tx.positions(jd)
        tx = teme_to_ecef(tr, jd[None, :])  # (n_tx, n_t, 3)
        s, inc = specular_points(rx[None, :, :], tx)
        n = s / R_MEAN
        vis = (np.sum(_unit(tx - s) * n, axis=-1) > 0.05) & (np.sum(_unit(rx[None] - s) * n, axis=-1) > 0.05)
        valid = vis & (inc <= MAX_INCIDENCE_DEG) & tok & ok[None, :]
        # keep the max_tracked lowest-incidence reflections per epoch
        rank = np.argsort(np.where(valid, inc, np.inf), axis=0)
        keep = np.zeros_like(valid)
        for k in range(min(self.max_tracked, valid.shape[0])):
            keep[rank[k], np.arange(valid.shape[1])] = True
        return s, inc, valid & keep

    def tracks(self, rx_idx: int, jd: np.ndarray) -> dict:
        """Specular point tracks as GeoJSON (one MultiLineString feature per transmitter)."""
        s, inc, valid = self._solve(rx_idx, jd)
        lat, lon = _latlon(s)
        feats = []
        for t in range(valid.shape[0]):
            segs, cur = [], []
            for k in range(valid.shape[1]):
                if valid[t, k] and not (cur and abs(lon[t, k] - cur[-1][0]) > 180):
                    cur.append([round(float(lon[t, k]), 4), round(float(lat[t, k]), 4)])
                elif cur:
                    segs.append(cur)
                    cur = [[round(float(lon[t, k]), 4), round(float(lat[t, k]), 4)]] if valid[t, k] else []
            if len(cur) > 1:
                segs.append(cur)
            segs = [g for g in segs if len(g) > 1]
            if segs:
                feats.append({"type": "Feature", "properties": {"transmitter": self.names[t]},
                              "geometry": {"type": "MultiLineString", "coordinates": segs}})
        return {"type": "FeatureCollection", "features": feats}

    def refine(self, rx_idx: int, aid: str, mode, jd_c: float, q):
        """Closest specular approach to the target around a coarse receiver candidate."""
        from .passes import Event, _horizon_pass, _iso

        jd = jd_c + np.arange(-300, 301, 2) / 86400.0
        s, inc, valid = self._solve(rx_idx, jd)
        if not valid.any():
            return None
        lat, lon = _latlon(s)
        d = np.where(valid, haversine_km(q.lat, q.lon, lat, lon), np.inf)
        t, k = np.unravel_index(int(np.argmin(d)), d.shape)
        radius = max((mode.resolution_m or 25000) / 2000.0, 5.0)
        if d[t, k] > radius:
            return None
        jd_tca = float(jd[k])
        aos, los, dur, max_el, min_rng = _horizon_pass(self.rx, rx_idx, jd_tca, q)
        ring = [[round(float(lon[t, k] + radius / (111.2 * np.cos(np.deg2rad(lat[t, k]))) * np.cos(a)), 5),
                 round(float(lat[t, k] + radius / 111.2 * np.sin(a)), 5)] for a in np.linspace(0, 2 * np.pi, 17)]
        return Event(
            asset_id=aid, mode=mode.name, method="specular_point", t_tca=_iso(jd_tca), t_aos=aos, t_los=los,
            duration_s=dur, max_elevation_deg=round(max_el, 1), min_range_km=round(min_rng, 1),
            cross_track_km=round(float(d[t, k]), 1), side="n/a",
            direction="ascending" if lat[t, min(k + 1, lat.shape[1] - 1)] > lat[t, max(k - 1, 0)] else "descending",
            incidence_deg=round(float(inc[t, k]), 1), sun_elevation_deg=round(float(sun_elevation_deg(jd_tca, q.lat, q.lon)), 1),
            usable=True, reason=f"specular point of {self.names[t]} passes {d[t, k]:.1f} km from the target",
            marginal=bool(d[t, k] > 0.8 * radius), tasking=False,
            footprint={"type": "Polygon", "coordinates": [ring]} if q.footprints else None, prn=self.names[t],
        )


def _when(jd: float) -> str:
    return jd_to_datetime(jd).isoformat()
