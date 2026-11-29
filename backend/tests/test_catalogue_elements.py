from pathlib import Path

from satplat.catalogue import CATEGORIES, build_assets, load_missions
from satplat.elements import ElementStore, parse_tle_text, tle_checksum_ok

ROOT = Path(__file__).resolve().parents[2]

# ISS TLE from the CelesTrak/Vallado SGP4 documentation (format sample; checksums valid)
ISS = """ISS (ZARYA)
1 25544U 98067A   08264.51782528 -.00002182  00000-0 -11606-4 0  2927
2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537
"""


def test_catalogue_loads_and_covers_requested_categories():
    missions = load_missions(ROOT / "catalogue" / "missions")
    assets = build_assets(missions)
    cats = {a.category for a in assets}
    for needed in ("sar", "optical", "hyperspectral", "gnss_r", "altimetry"):
        assert needed in cats
    assert cats <= set(CATEGORIES)
    assert len({a.id for a in assets}) == len(assets)
    for a in assets:
        assert a.default_mode is not None


def test_tle_parsing_and_checksum():
    tles = parse_tle_text(ISS)
    assert len(tles) == 1
    t = tles[0]
    assert t.name == "ISS (ZARYA)" and t.norad_id == 25544
    assert t.epoch.year == 2008
    bad = ISS.replace("2927", "2928")
    assert not tle_checksum_ok(bad.splitlines()[1])
    assert parse_tle_text(bad) == []


def test_resolve_by_name_and_id(tmp_path):
    missions = load_missions(ROOT / "catalogue" / "missions")
    assets = [a for a in build_assets(missions) if a.mission.id == "emit"]
    store = ElementStore(cache_dir=tmp_path)
    store.tles = {t.norad_id: t for t in parse_tle_text(ISS)}
    resolved, missing = store.resolve(assets)
    assert list(resolved) == ["emit--iss-emit"] and missing == []
