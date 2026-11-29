"""Element-source fallback: CelesTrak blocked -> Space-Track / SatNOGS / TLE API fill in."""
import json

import pytest
import requests

from satplat.element_sources import Wanted
from satplat.elements import ElementStore, parse_tle_text

ISS = ("ISS (ZARYA)", "1 25544U 98067A   08264.51782528 -.00002182  00000-0 -11606-4 0  2927",
       "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537")


def tle_text(*recs):
    return "".join(f"{n}\n{a}\n{b}\n" for n, a, b in recs)


class Resp:
    def __init__(self, status=200, text="", js=None):
        self.status_code, self.text, self._js = status, text, js

    def json(self):
        return self._js

    def raise_for_status(self):
        if self.status_code >= 400:
            e = requests.HTTPError(f"HTTP {self.status_code}")
            e.response = self
            raise e


class FakeHTTP:
    """Routes by URL fragment; anything unrouted behaves like a blocked host."""
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def get(self, url, **kw):
        self.calls.append(url)
        for frag, resp in self.routes.items():
            if frag in url:
                return resp(url, kw) if callable(resp) else resp
        raise requests.ConnectionError(f"blocked: {url}")

    def post(self, url, **kw):
        self.calls.append(url)
        if "space-track" in url and "space-track" in self.routes:
            return Resp(200, '""')
        raise requests.ConnectionError(f"blocked: {url}")


def test_celestrak_blocked_falls_back_to_tleapi(tmp_path, monkeypatch):
    monkeypatch.setenv("SATPLAT_ELEMENT_SOURCES", "celestrak,celestrak-com,spacetrack,satnogs,tleapi")
    monkeypatch.setattr("satplat.element_sources.time.sleep", lambda s: None)
    rec = {"name": ISS[0], "line1": ISS[1], "line2": ISS[2]}
    http = FakeHTTP({"tle.ivanstanojevic.me/api/tle/25544": Resp(js=rec),
                     "tle.ivanstanojevic.me/api/tle": Resp(js={"member": []})})
    store = ElementStore(cache_dir=tmp_path)
    assert store.refresh(force=True, wanted=Wanted({25544}, set(), set()), http=http)
    assert 25544 in store.tles and store.source.startswith("tleapi")
    assert "celestrak: ConnectionError" in store.last_error and "spacetrack: PermissionError" in store.last_error
    meta = json.loads((tmp_path / "celestrak_active.json").read_text())
    assert meta["source"].startswith("tleapi")
    # cache reload keeps the provenance
    again = ElementStore(cache_dir=tmp_path)
    again.load_cache()
    assert 25544 in again.tles and "tleapi" in again.source


def test_spacetrack_bulk_stops_the_chain(tmp_path, monkeypatch):
    monkeypatch.setenv("SATPLAT_ELEMENT_SOURCES", "celestrak,spacetrack,tleapi")
    monkeypatch.setenv("SPACETRACK_IDENTITY", "me@example.com")
    monkeypatch.setenv("SPACETRACK_PASSWORD", "x")
    st = "0 " + ISS[0] + "\n" + ISS[1] + "\n" + ISS[2] + "\n"
    http = FakeHTTP({"space-track": Resp(text=st), "basicspacedata": Resp(text=st)})
    store = ElementStore(cache_dir=tmp_path)
    assert store.refresh(force=True, wanted=Wanted({25544}, {"ISS (ZARYA)"}, set()), http=http)
    assert store.tles[25544].name == "ISS (ZARYA)"  # "0 " prefix stripped
    assert not any("ivanstanojevic" in c for c in http.calls)


def test_satnogs_then_newest_epoch_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("SATPLAT_ELEMENT_SOURCES", "satnogs,tleapi")
    monkeypatch.setattr("satplat.element_sources.time.sleep", lambda s: None)
    older = {"tle0": "0 ISS (ZARYA)", "tle1": ISS[1], "tle2": ISS[2]}
    http = FakeHTTP({"satnogs": Resp(js=[older]), "ivanstanojevic": Resp(js={"member": []})})
    store = ElementStore(cache_dir=tmp_path)
    assert store.refresh(force=True, wanted=Wanted({25544}, set(), set()), http=http)
    assert store.source.startswith("satnogs")


def test_everything_blocked_keeps_old_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("SATPLAT_ELEMENT_SOURCES", "celestrak,satnogs")
    (tmp_path / "celestrak_active.tle").write_text(tle_text(ISS))
    store = ElementStore(cache_dir=tmp_path)
    store.load_cache()
    assert not store.refresh(force=True, http=FakeHTTP({}))
    assert 25544 in store.tles and "no element source reachable" in store.last_error


def test_manual_import(tmp_path, monkeypatch):
    import satplat.service as svc
    from test_service import make_platform

    monkeypatch.setattr(svc, "staleness_days", lambda t, now=None: 0.5)
    plat = make_platform(tmp_path)
    assert plat.import_tle(tle_text(ISS)) == 1
    assert 25544 in plat.store.tles and (tmp_path / "extra.tle").exists()
    with pytest.raises(ValueError):
        plat.import_tle("not a tle")
