from datetime import datetime, timezone

import numpy as np
import pytest

from satplat.catalogue import Mode
from satplat.orbit import astro
from satplat.orbit.groundtrack import split_antimeridian
from satplat.orbit.passes import PassQuery, find_events, overlaps
from satplat.orbit.propagator import CircularOrbit, CircularOrbitPropagator


def test_gmst_vallado_example():
    # Vallado, Fundamentals of Astrodynamics, Example 3-5: 1992-08-20 12:14:00 UT1 -> 152.578787886 deg
    jd = astro.datetime_to_jd(datetime(1992, 8, 20, 12, 14, tzinfo=timezone.utc))
    assert np.rad2deg(astro.gmst_rad(jd)) == pytest.approx(152.578787886, abs=1e-4)


def test_geodetic_round_trip():
    for lat, lon, h in [(12.9716, 77.5946, 0.9), (-77.8, 166.7, 0.0), (89.9, -45, 700)]:
        r = astro.geodetic_to_ecef(lat, lon, h)
        la, lo, hh = astro.ecef_to_geodetic(r)
        assert la == pytest.approx(lat, abs=1e-7)
        assert lo == pytest.approx(lon, abs=1e-7)
        assert hh == pytest.approx(h, abs=1e-5)


def test_sun_elevation_june_solstice_noon():
    jd = astro.datetime_to_jd(datetime(2026, 6, 21, 12, 0, tzinfo=timezone.utc))
    # subsolar latitude ~ +23.44; seen from (0, 0) at ~noon the sun is ~66.5 deg high
    assert float(astro.sun_elevation_deg(jd, 0.0, 0.0)) == pytest.approx(66.5, abs=0.6)
    assert float(astro.sun_elevation_deg(jd, 23.44, 0.0)) > 88.5
    # midnight on the far side is dark
    assert float(astro.sun_elevation_deg(jd, 0.0, 180.0)) < -60


def test_haversine_and_destination():
    d = astro.haversine_km(0, 0, 0, 1)
    assert d == pytest.approx(111.19, abs=0.05)
    la, lo = astro.destination(12.97, 77.59, 90, 100)
    assert astro.haversine_km(12.97, 77.59, la, lo) == pytest.approx(100, abs=1e-6)


def test_sentinel1_iw_ground_ranges():
    near = astro.ground_range_for_incidence(29.1, 693)
    far = astro.ground_range_for_incidence(46.0, 693)
    assert 230 < far - near < 290  # IW swath is ~250 km
    assert astro.incidence_for_ground_range(near, 693) == pytest.approx(29.1, abs=1e-6)


def test_split_antimeridian():
    lat = np.array([0, 1, 2, 3])
    lon = np.array([178, 179.5, -179.0, -178])
    segs = split_antimeridian(lat, lon)
    assert len(segs) == 2
    assert segs[0][-1][0] == 180.0 and segs[1][0][0] == -180.0


# ---------------------------------------------------------------- pass engine on a synthetic orbit
T0 = astro.datetime_to_jd(datetime(2026, 3, 20, 5, 0, tzinfo=timezone.utc))
TARGET = (12.9716, 77.5946)  # Bengaluru


def _orbit_over_target():
    """Polar-ish circular orbit whose sub-satellite point is very near the target at T0."""
    alt, inc = 700.0, 98.0
    # search raan/arg_lat so the sub-satellite point at T0 is the target
    best = None
    for raan in np.arange(0, 360, 0.5):
        for u in (np.rad2deg(np.arcsin(np.sin(np.deg2rad(TARGET[0])) / np.sin(np.deg2rad(inc)))),):
            for uu in (u, 180 - u):
                p = CircularOrbitPropagator([CircularOrbit(alt, inc, raan, uu, T0)])
                r, _ = p.position_one(0, np.array([T0]))
                lat, lon, _ = astro.ecef_to_geodetic(astro.teme_to_ecef(r, np.array([T0])))
                d = float(astro.haversine_km(TARGET[0], TARGET[1], lat[0], lon[0]))
                if best is None or d < best[0]:
                    best = (d, raan, uu)
    return best


def test_pass_engine_finds_overhead_pass():
    d0, raan, u = _orbit_over_target()
    assert d0 < 40
    prop = CircularOrbitPropagator([CircularOrbit(700, 98, raan, u, T0)])
    mode = Mode(name="MSI", model="swath", swath_km=290, day_night="day_only")
    q = PassQuery(lat=TARGET[0], lon=TARGET[1], jd_start=T0 - 0.01, days=0.05)
    ev = find_events(prop, ["sat"], [mode], q)
    assert len(ev) == 1
    e = ev[0]
    tca = datetime.fromisoformat(e.t_tca.replace("Z", "+00:00"))
    assert abs((tca - astro.jd_to_datetime(T0)).total_seconds()) < 15
    assert e.cross_track_km < 40
    assert e.max_elevation_deg > 80
    assert e.t_aos < e.t_tca < e.t_los
    assert 300 < e.duration_s < 1000  # LEO horizon pass lasts ~10-15 min
    assert e.usable  # 05:00 UTC is ~10:10 local solar time in Bengaluru
    assert e.footprint["type"] == "Polygon"


def test_sar_access_excludes_nadir_and_wrong_side():
    d0, raan, u = _orbit_over_target()
    prop = CircularOrbitPropagator([CircularOrbit(700, 98, raan, u, T0)])
    sar = Mode(name="IW", model="access", incidence_deg=(29.1, 46.0), look_side="right")
    q = PassQuery(lat=TARGET[0], lon=TARGET[1], jd_start=T0 - 0.01, days=0.05)
    # target is almost at nadir: inside the SAR's near-range gap, so not observable
    assert find_events(prop, ["sat"], [sar], q) == []


def test_week_long_search_counts_are_plausible():
    d0, raan, u = _orbit_over_target()
    prop = CircularOrbitPropagator([CircularOrbit(700, 98, raan, u, T0)])
    wide = Mode(name="wide", model="swath", swath_km=2400)
    nadir = Mode(name="alt", model="nadir", swath_km=10)
    sar = Mode(name="IW", model="access", incidence_deg=(29.1, 46.0), look_side="right")
    q = PassQuery(lat=TARGET[0], lon=TARGET[1], jd_start=T0, days=7)
    ev = find_events(prop, ["w", "n", "s"], [wide, nadir, sar], q, sat_index=[0, 0, 0])
    by = {k: [e for e in ev if e.asset_id == k] for k in ("w", "n", "s")}
    # a 2400 km swath sees a low-latitude point roughly twice a day
    assert 8 <= len(by["w"]) <= 16
    # a nadir altimeter only rarely crosses the exact point
    assert len(by["n"]) <= 3
    # SAR sees it a few times a week, all on its right-hand side, with incidence in range
    assert 1 <= len(by["s"]) <= 8
    assert all(e.side == "right" and 29.0 <= e.incidence_deg <= 46.1 for e in by["s"])
    # ascending/descending both appear for the wide swath
    assert {e.direction for e in by["w"]} == {"ascending", "descending"}
    assert all(a.t_tca <= b.t_tca for a, b in zip(ev, ev[1:]))


def test_overlaps_groups_different_assets():
    d0, raan, u = _orbit_over_target()
    prop = CircularOrbitPropagator([
        CircularOrbit(700, 98, raan, u, T0),
        CircularOrbit(700, 98, raan, u - 3, T0),  # same plane, ~1 min behind
    ])
    m = Mode(name="m", model="swath", swath_km=300)
    q = PassQuery(lat=TARGET[0], lon=TARGET[1], jd_start=T0 - 0.01, days=0.05)
    ev = find_events(prop, ["a", "b"], [m, m], q)
    assert len(ev) == 2
    groups = overlaps(ev)
    assert groups and groups[0]["assets"] == ["a", "b"]


def test_nadir_tolerance_widens_altimetry_matches():
    d0, raan, u = _orbit_over_target()
    prop = CircularOrbitPropagator([CircularOrbit(700, 98, raan, u, T0)])
    nadir = Mode(name="alt", model="nadir", swath_km=10)
    narrow = find_events(prop, ["n"], [nadir], PassQuery(lat=TARGET[0], lon=TARGET[1], jd_start=T0, days=7))
    wide = find_events(prop, ["n"], [nadir], PassQuery(lat=TARGET[0], lon=TARGET[1], jd_start=T0, days=7, nadir_tolerance_km=150))
    assert len(wide) > len(narrow)
    assert all(e.cross_track_km <= 150 for e in wide)
