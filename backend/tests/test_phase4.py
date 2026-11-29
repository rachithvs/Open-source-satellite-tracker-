"""Phase 4: specular points, AOI search, batch, planner."""
from datetime import datetime, timezone

import numpy as np
import pytest

from satplat.catalogue import Mode
from satplat.orbit import astro
from satplat.orbit.passes import CoarseSearch, PassQuery, aoi_sample_points, point_in_polygon
from satplat.orbit.propagator import CircularOrbit, CircularOrbitPropagator
from satplat.orbit.specular import SpecularSolver, specular_points

T0 = astro.datetime_to_jd(datetime(2026, 3, 20, 5, 0, tzinfo=timezone.utc))


def test_specular_point_obeys_reflection_law():
    rng = np.random.default_rng(1)
    rx = astro.R_MEAN + 520
    tx = astro.R_MEAN + 20200
    for _ in range(20):
        a = rng.normal(size=3); a /= np.linalg.norm(a)
        b = a + rng.normal(scale=0.6, size=3); b /= np.linalg.norm(b)
        R, T = a * rx, b * tx
        s, inc = specular_points(R[None], T[None])
        s = s[0]
        n = s / np.linalg.norm(s)
        ur, ut = (R - s) / np.linalg.norm(R - s), (T - s) / np.linalg.norm(T - s)
        if ur @ n < 0.05 or ut @ n < 0.05:
            continue  # not mutually visible
        assert np.linalg.norm(s) == pytest.approx(astro.R_MEAN, rel=1e-9)
        assert np.degrees(np.arccos(ur @ n)) == pytest.approx(np.degrees(np.arccos(ut @ n)), abs=0.05)  # equal angles
        assert abs(np.cross(ur, ut) @ n) < 1e-3 or abs(np.cross(ur, n) @ ut) < 1e-3  # coplanar
        assert inc[0] == pytest.approx(np.degrees(np.arccos(ur @ n)), abs=1e-6)


def _gnss_constellation():
    # 6 planes x 4 satellites, 55 deg, ~20200 km: GPS-like
    return [CircularOrbit(20200, 55, p * 60, k * 90 + p * 15, T0) for p in range(6) for k in range(4)]


def test_specular_events_and_tracks():
    rx = CircularOrbitPropagator([CircularOrbit(520, 35, 40, 10, T0)])
    tx = CircularOrbitPropagator(_gnss_constellation())
    solver = SpecularSolver(rx, tx, [f"G{i:02d}" for i in range(24)])
    jd = T0 + np.arange(0, 600, 5) / 86400.0
    gj = solver.tracks(0, jd)
    assert 1 <= len(gj["features"]) <= 24
    # put the target exactly on a specular track; the search must find it near that time
    lon, lat = gj["features"][0]["geometry"]["coordinates"][0][len(gj["features"][0]["geometry"]["coordinates"][0]) // 2]
    mode = Mode(name="DDMI", model="specular", swath_km=1000, resolution_m=25000)
    q = PassQuery(lat=lat, lon=lon, jd_start=T0 - 0.005, days=0.03)
    cs = CoarseSearch(rx, ["cyg"], [mode], q)
    cs.specular = solver
    ev = cs.events(lat, lon)
    assert ev and ev[0].method == "specular_point" and ev[0].cross_track_km < 12.5 and ev[0].prn


def test_aoi_sampling_and_coverage():
    poly = [[77.4, 12.8], [77.8, 12.8], [77.8, 13.1], [77.4, 13.1], [77.4, 12.8]]
    pts = aoi_sample_points(poly, 25)
    assert len(pts) <= 25 and all(point_in_polygon(x, y, poly[:-1]) or (x, y) in [tuple(p) for p in poly] for x, y in pts[5:])
    from tests_helpers import orbit_over
    prop, _ = orbit_over(12.95, 77.6, T0)
    narrow = Mode(name="n", model="swath", swath_km=20)
    wide = Mode(name="w", model="swath", swath_km=400)
    q = PassQuery(lat=12.95, lon=77.6, jd_start=T0 - 0.01, days=0.05)
    cs = CoarseSearch(prop, ["n", "w"], [narrow, wide], q, sat_index=[0, 0])
    ev = {e.asset_id: e for e in cs.events_aoi(poly)}
    assert ev["w"].aoi_coverage == 1.0
    assert 0 < ev["n"].aoi_coverage < 1.0  # a 20 km strip covers part of a ~40 km AOI
