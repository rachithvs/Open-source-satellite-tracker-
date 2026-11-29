"""Service-level test using synthetic elements (the circular-orbit propagator) so it runs without sgp4."""
from datetime import datetime, timezone
from pathlib import Path

from satplat.elements import TLE
from satplat.orbit.astro import datetime_to_jd
from satplat.orbit.propagator import CircularOrbit, CircularOrbitPropagator
from satplat.service import Platform

ROOT = Path(__file__).resolve().parents[2]
START = datetime(2026, 3, 20, 0, 0, tzinfo=timezone.utc)


def _fake_tle(norad: int) -> TLE:
    # epoch 2026 day 79 (= 20 March); content beyond epoch is unused by the fake propagator
    l1 = f"1 {norad:05d}U 00000A   26079.00000000  .00000000  00000-0  00000-0 0  9990"
    l2 = f"2 {norad:05d}  98.0000   0.0000 0001000   0.0000   0.0000 14.50000000    00"
    return TLE(f"SAT {norad}", l1, l2)


def make_platform(tmp_path):
    def factory(pairs):
        # one illustrative sun-synchronous-ish orbit per tracked asset, spread in RAAN
        orbits = [CircularOrbit(700, 98.2, (i * 37) % 360, (i * 53) % 360, datetime_to_jd(START)) for i in range(len(pairs))]
        return CircularOrbitPropagator(orbits)

    plat = Platform(ROOT / "catalogue" / "missions", tmp_path, propagator_factory=factory)
    plat.store.tles = {}
    for n, a in enumerate(plat.assets):
        t = _fake_tle(10000 + n)
        plat.store.tles[t.norad_id] = t
        a.sat.norad_id = t.norad_id
    plat._rebuild()
    return plat


def test_passes_grouped_by_category(tmp_path, monkeypatch):
    import satplat.service as svc

    monkeypatch.setattr(svc, "staleness_days", lambda t, now=None: 0.5)
    plat = make_platform(tmp_path)
    res = plat.passes(12.9716, 77.5946, start=START, days=3,
                      categories=["sar", "optical", "hyperspectral", "gnss_r", "altimetry"])
    assert set(res["groups"]) == {"sar", "optical", "hyperspectral", "gnss_r", "altimetry"}
    assert res["count"] > 0
    rows = [r for g in res["groups"].values() for r in g]
    assert all(r["category"] in res["groups"] for r in rows)
    assert any("ending" in w for w in res["warnings"])  # CYGNSS
    csv_text = plat.passes_csv(res)
    assert csv_text.splitlines()[0].startswith("category,name,mission")
    assert len(csv_text.splitlines()) == res["count"] + 1
    gt = plat.groundtrack(rows[0]["asset_id"], START)
    assert gt["type"] == "FeatureCollection" and gt["features"]
    bundle = plat.elements_bundle(["sar"])
    assert bundle["count"] == len([a for a in plat.assets if a.category == "sar"])


def test_planner_batch_and_aoi(tmp_path, monkeypatch):
    import satplat.service as svc

    monkeypatch.setattr(svc, "staleness_days", lambda t, now=None: 0.5)
    plat = make_platform(tmp_path)
    aoi = {"type": "Polygon", "coordinates": [[[77.4, 12.8], [77.8, 12.8], [77.8, 13.1], [77.4, 13.1], [77.4, 12.8]]]}
    res = plat.passes(geometry=aoi, start=START, days=2, categories=["optical", "sar"])
    rows = [r for g in res["groups"].values() for r in g]
    assert rows and all(0 < r["aoi_coverage"] <= 1 for r in rows)
    plan = plat.plan("flood", aoi, start=START, days=10)
    ranked = plan["ranked"]
    assert ranked and all(r["category"] in ("sar", "optical", "gnss_r") for r in ranked)
    assert ranked == sorted(ranked, key=lambda r: -r["score"])
    assert all(r["reasons"] for r in ranked)
    top_sar = next(r for r in ranked if r["category"] == "sar")
    assert "cloud" in " ".join(top_sar["reasons"])
    b = plat.batch_passes([{"lat": 12.97, "lon": 77.59, "name": "BLR"}, {"lat": 28.6, "lon": 77.2}, {"lat": 99, "lon": 0}],
                          start=START, days=2, categories=["optical"])
    assert [p["name"] for p in b["points"]] == ["BLR", "point 2", "point 3"]
    assert b["points"][2]["error"] and b["count"] == len(b["rows"]) > 0
    a = plat.save_aoi("Bengaluru lakes", aoi)
    assert plat.list_aois()[0]["name"] == "Bengaluru lakes" and plat.delete_aoi(a["id"])
