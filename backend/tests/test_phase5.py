"""Phase 5: acquisition plans, constellations, catalogue validation, revisit analytics, coverage grid."""
from datetime import datetime, timezone
from pathlib import Path

import yaml

from satplat.catalogue import load_missions, validate
from satplat.elements import TLE
from satplat.plans import PlanStore, parse_kml
from test_service import START, make_platform

ROOT = Path(__file__).resolve().parents[2]

KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
<Placemark><name>S1C IW</name>
  <TimeSpan><begin>2026-03-20T00:40:00</begin><end>2026-03-20T00:41:30</end></TimeSpan>
  <ExtendedData><Data name="SatelliteId"><value>S1C</value></Data><Data name="Mode"><value>IW</value></Data>
    <Data name="OrbitDirection"><value>DESCENDING</value></Data></ExtendedData>
  <Polygon><outerBoundaryIs><LinearRing><coordinates>
    77.0,12.0,0 78.5,12.2,0 78.3,13.8,0 76.8,13.6,0 77.0,12.0,0
  </coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark>
<Placemark><name>no geometry</name><TimeSpan><begin>2026-03-21T00:00:00</begin><end>2026-03-21T00:01:00</end></TimeSpan></Placemark>
</Document></kml>"""


def test_parse_kml():
    segs = parse_kml(KML, "S1C_plan.kml")
    assert len(segs) == 1
    s = segs[0]
    assert s["satellite"] == "SENTINEL-1C" and s["mode"] == "IW" and s["direction"] == "descending"
    assert s["start"] == "2026-03-20T00:40:00Z" and len(s["polygon"]) == 5


def test_plan_outranks_geometry(tmp_path, monkeypatch):
    import satplat.service as svc

    monkeypatch.setattr(svc, "staleness_days", lambda t, now=None: 0.5)
    plat = make_platform(tmp_path)
    store = PlanStore(tmp_path)
    assert store.add(KML, "S1C_plan.kml", now=datetime(2026, 3, 1, tzinfo=timezone.utc)) == 1
    plat._plans = store
    res = plat.passes(12.97, 77.59, start=START, days=1, categories=["sar"])
    planned = [r for r in res["groups"]["sar"] if r["method"] == "acquisition_plan"]
    assert len(planned) == 1 and planned[0]["name"] == "Sentinel-1C" and planned[0]["mode"] == "IW"
    assert store.summary()["satellites"]["SENTINEL-1C"]["segments"] == 1
    # outside the plan polygon: no planned event
    res2 = plat.passes(20.0, 77.59, start=START, days=1, categories=["sar"])
    assert not [r for r in res2["groups"]["sar"] if r["method"] == "acquisition_plan"]


def test_constellation_expansion(tmp_path, monkeypatch):
    import satplat.service as svc

    monkeypatch.setattr(svc, "staleness_days", lambda t, now=None: 0.5)
    plat = make_platform(tmp_path)
    for n, name in enumerate(["ICEYE-X10", "ICEYE-X11", "CAPELLA-14 (ACADIA-4)"]):
        l1 = f"1 {90000 + n:05d}U 00000A   26079.00000000  .00000000  00000-0  00000-0 0  9990"
        l2 = f"2 {90000 + n:05d}  97.0000   0.0000 0001000   0.0000   0.0000 15.00000000    00"
        plat.store.tles[90000 + n] = TLE(name, l1, l2)
    plat._rebuild()
    iceye = [a for a in plat.assets if a.mission.id == "iceye"]
    assert [a.name for a in iceye] == ["ICEYE-X10", "ICEYE-X11"]
    assert [a.name for a in plat.assets if a.mission.id == "capella"] == ["CAPELLA-14 (ACADIA-4)"]
    plat._rebuild()  # idempotent
    assert len([a for a in plat.assets if a.mission.id == "iceye"]) == 2
    assert all(a.id in plat.resolved for a in iceye)


def test_catalogue_validates_without_errors():
    missions = load_missions(ROOT / "catalogue" / "missions")
    dc = yaml.safe_load((ROOT / "catalogue" / "data_collections.yaml").read_text())
    errors = [i for i in validate(missions, dc) if i[0] == "error"]
    assert errors == [], errors


def test_revisit_and_coverage(tmp_path, monkeypatch):
    import satplat.service as svc

    monkeypatch.setattr(svc, "staleness_days", lambda t, now=None: 0.5)
    plat = make_platform(tmp_path)
    rv = plat.revisit({"type": "Point", "coordinates": [77.59, 12.97]}, START, 7, ["optical", "sar"])
    assert rv["by_mission"] and rv["all"]["opportunities"] >= sum(m["opportunities"] for m in rv["by_category"]) - 0
    assert all(m["max_gap_days"] >= m["median_gap_days"] for m in rv["by_mission"])
    cov = plat.coverage([76, 12, 79, 14], 1.0, START, 1, ["optical"])
    assert cov["properties"]["cells"] == 6 and cov["properties"]["max"] >= cov["properties"]["min"] >= 0
    import pytest

    with pytest.raises(ValueError):
        plat.coverage([0, 0, 90, 60], 0.5, START, 1)
