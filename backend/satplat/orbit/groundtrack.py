"""Ground tracks as GeoJSON, split at the antimeridian."""
from __future__ import annotations

import numpy as np

from .astro import ecef_to_geodetic, teme_to_ecef
from .propagator import Propagator


def subsatellite(prop: Propagator, idx: int, jd: np.ndarray):
    r, ok = prop.position_one(idx, jd)
    lat, lon, h = ecef_to_geodetic(teme_to_ecef(r, jd))
    return lat, lon, h, ok


def split_antimeridian(lat: np.ndarray, lon: np.ndarray) -> list[list[list[float]]]:
    """Split a lon/lat polyline wherever it jumps across +-180, interpolating the crossing."""
    segs: list[list[list[float]]] = []
    cur = [[float(lon[0]), float(lat[0])]]
    for i in range(1, len(lon)):
        l0, l1, p0, p1 = lon[i - 1], lon[i], lat[i - 1], lat[i]
        if abs(l1 - l0) > 180:
            edge = 180.0 if l0 > 0 else -180.0
            l1u = l1 + 360 if l0 > 0 else l1 - 360
            f = (edge - l0) / (l1u - l0) if l1u != l0 else 0.5
            pm = p0 + f * (p1 - p0)
            cur.append([edge, float(pm)])
            segs.append(cur)
            cur = [[-edge, float(pm)]]
        cur.append([float(l1), float(p1)])
    segs.append(cur)
    return [s for s in segs if len(s) >= 2]


def ground_track_geojson(prop: Propagator, idx: int, jd0: float, minutes_before: float,
                         minutes_after: float, step_s: float = 30.0) -> dict:
    jd = jd0 + np.arange(-minutes_before * 60, minutes_after * 60 + step_s, step_s) / 86400.0
    lat, lon, _h, ok = subsatellite(prop, idx, jd)
    lat, lon = lat[ok], lon[ok]
    past = jd[ok] <= jd0
    features = []
    for label, mask in (("past", past), ("future", ~past)):
        if mask.sum() >= 2:
            features.append({
                "type": "Feature",
                "properties": {"part": label},
                "geometry": {"type": "MultiLineString", "coordinates": split_antimeridian(lat[mask], lon[mask])},
            })
    return {"type": "FeatureCollection", "features": features}
