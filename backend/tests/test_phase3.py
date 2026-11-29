"""Phase 3: vault, auth, discovery normalisation, downloads (against a local range-capable server), manifests."""
import base64
import http.server
import json
import os
import threading
from pathlib import Path

import pytest

from satplat.auth import AuthManager
from satplat.discovery import Discovery, normalise_cmr, normalise_stac
from satplat.downloads import Downloader, DownloadManager, manifest, verify_checksum
from satplat.vault import Vault

ROOT = Path(__file__).resolve().parents[2]


def jwt(exp: int) -> str:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{enc({'alg': 'none'})}.{enc({'exp': exp})}.sig"


# ---------------------------------------------------------------- vault
def test_vault_encrypts_and_masks(tmp_path):
    v = Vault.from_env(tmp_path)
    assert oct((tmp_path / "master.key").stat().st_mode & 0o777) == "0o600"
    tok = jwt(4102444800)  # 2100-01-01
    pub = v.put("earthdata", {"token": tok})
    raw = (tmp_path / "vault.json").read_text()
    assert tok not in raw and tok[:20] not in raw  # ciphertext only; hint is last 4 chars
    assert pub["hint"] == tok[-4:] and pub["expires_at"].startswith("2100")
    assert v.get("earthdata") == {"token": tok}
    listing = {p["provider"]: p for p in v.list()}
    assert listing["earthdata"]["configured"] and tok[:-4] not in json.dumps(listing)
    assert not listing["cdse"]["configured"]
    # a different master key cannot decrypt
    other = Vault(tmp_path / "vault.json", os.urandom(32))
    with pytest.raises(Exception):
        other.get("earthdata")
    assert v.delete("earthdata") and v.get("earthdata") is None


def test_vault_rejects_missing_fields(tmp_path):
    v = Vault.from_env(tmp_path)
    with pytest.raises(ValueError):
        v.put("cdse", {"username": "a"})
    with pytest.raises(KeyError):
        v.put("nope", {})


def test_auth_headers_and_test(tmp_path):
    v = Vault.from_env(tmp_path)
    a = AuthManager(v)
    v.put("earthdata", {"token": jwt(4102444800)})
    assert a.headers("earthdata")["Authorization"].startswith("Bearer ")
    ok, msg = a.test("earthdata")
    assert ok and "2100" in msg
    v.put("earthdata", {"token": jwt(1000)})
    ok, msg = a.test("earthdata")
    assert not ok and "expired" in msg
    assert a.provider_for_url("https://datapool.asf.alaska.edu/GRD/x.zip") == "earthdata"
    assert a.provider_for_url("https://download.dataspace.copernicus.eu/odata/v1/Products(1)/$value") == "cdse"
    assert a.headers("planetary") == {}


# ---------------------------------------------------------------- discovery normalisation
STAC_FEATURE = {
    "type": "Feature", "id": "S2B_MSIL2A_20261120", "collection": "sentinel-2-l2a",
    "geometry": {"type": "Polygon", "coordinates": [[[77, 12], [78, 12], [78, 13], [77, 13], [77, 12]]]},
    "properties": {"datetime": "2026-11-20T05:12:00Z", "eo:cloud_cover": 12.5, "platform": "sentinel-2b"},
    "assets": {"B04": {"href": "https://x.blob.core.windows.net/b04.tif", "type": "image/tiff", "roles": ["data"], "file:size": 1000},
               "rendered_preview": {"href": "https://pc/preview.png", "roles": ["overview"]}},
}
CMR_ENTRY = {
    "meta": {"concept-id": "G123-POCLOUD"},
    "umm": {"GranuleUR": "SWOT_L2_HR_PIXC_001", "TemporalExtent": {"RangeDateTime": {"BeginningDateTime": "2026-11-21T01:00:00Z"}},
            "SpatialExtent": {"HorizontalSpatialDomain": {"Geometry": {"BoundingRectangles": [
                {"WestBoundingCoordinate": 77, "EastBoundingCoordinate": 78, "SouthBoundingCoordinate": 12, "NorthBoundingCoordinate": 13}]}}},
            "RelatedUrls": [{"Type": "GET DATA", "URL": "https://archive.podaac.earthdata.nasa.gov/x.nc"},
                            {"Type": "GET DATA VIA DIRECT ACCESS", "URL": "s3://bucket/x.nc"},
                            {"Type": "GET RELATED VISUALIZATION", "URL": "https://thumb/x.png"}],
            "DataGranule": {"ArchiveAndDistributionInformation": [{"Size": 2.5, "SizeUnit": "MB"}]},
            "Platforms": [{"ShortName": "SWOT"}]},
}


def test_normalise_stac_and_cmr():
    it = normalise_stac(STAC_FEATURE, "planetary", "open")
    assert it.cloud_cover == 12.5 and it.thumbnail == "https://pc/preview.png"
    assert [a.key for a in it.assets] == ["B04"] and it.size == 1000
    g = normalise_cmr(CMR_ENTRY, "SWOT_L2_HR_PIXC")
    assert g.id == "SWOT_L2_HR_PIXC_001" and g.platform == "SWOT" and g.size == 2_500_000
    assert [a.href for a in g.assets] == ["https://archive.podaac.earthdata.nasa.gov/x.nc"]  # s3:// skipped
    assert g.geometry["type"] == "Polygon" and g.thumbnail == "https://thumb/x.png"


def test_discovery_config_covers_catalogue():
    from satplat.catalogue import load_missions

    d = Discovery(ROOT / "catalogue" / "data_collections.yaml")
    ids = {m.id for m in load_missions(ROOT / "catalogue" / "missions")}
    assert set(d.config) <= ids, set(d.config) - ids
    assert d.sources_for(["sentinel-2"])


# ---------------------------------------------------------------- downloads
class RangeHandler(http.server.BaseHTTPRequestHandler):
    payload = os.urandom(40 * 1024 * 1024 + 123)
    requests_seen: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.requests_seen.append((self.path, self.headers.get("Range"), self.headers.get("Authorization")))
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/file.bin")
            self.end_headers()
            return
        data = self.payload
        rng = self.headers.get("Range")
        if rng:
            lo, hi = rng.split("=")[1].split("-")
            lo, hi = int(lo), int(hi) if hi else len(data) - 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {lo}-{hi}/{len(data)}")
            body = data[lo:hi + 1]
        else:
            self.send_response(200)
            body = data
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_segmented_download_is_exact(server, tmp_path):
    import hashlib

    RangeHandler.requests_seen.clear()
    d = Downloader(connections=4)
    got = []
    out = d.fetch(server + "/redirect", tmp_path / "f.bin", {}, got.append, lambda: False)
    assert out.read_bytes() == RangeHandler.payload
    ranges = [r for _p, r, _a in RangeHandler.requests_seen if r and r != "bytes=0-0"]
    assert len(ranges) == 2  # 40 MB / 16 MB minimum segment -> 2 segments
    assert sum(got) == len(RangeHandler.payload)
    assert verify_checksum(out, "sha256:" + hashlib.sha256(RangeHandler.payload).hexdigest())
    assert not verify_checksum(out, "md5:00")


def test_resume_after_interruption(server, tmp_path):
    d = Downloader(connections=4)
    seen = [0]

    def stop_midway():
        return seen[0] > 20 * 1024 * 1024

    def prog(n):
        seen[0] += n

    with pytest.raises(InterruptedError):
        d.fetch(server + "/file.bin", tmp_path / "g.bin", {}, prog, stop_midway)
    assert (tmp_path / "g.bin.part").exists() and (tmp_path / "g.bin.state.json").exists()
    RangeHandler.requests_seen.clear()
    resumed = []
    out = d.fetch(server + "/file.bin", tmp_path / "g.bin", {}, resumed.append, lambda: False)
    assert out.read_bytes() == RangeHandler.payload
    assert resumed[0] > 0  # started from the checkpoint, not from zero


def test_manager_job_and_manifests(server, tmp_path):
    import time

    v = Vault.from_env(tmp_path)
    m = DownloadManager(tmp_path, AuthManager(v), out_dir=tmp_path / "out")
    job = m.create([{"href": server + "/file.bin", "filename": "a.bin"}, {"href": server + "/file.bin", "filename": "a.bin"},
                    {"href": server + "/missing-dir/"}])
    assert {i.filename for i in job.items[:2]} == {"a.bin", "a_1.bin"}
    for _ in range(200):
        if job.status not in ("running", "queued"):
            break
        time.sleep(0.05)
    s = job.summary()
    assert s["files_done"] >= 2 and all(Path(i["path"]).stat().st_size == len(RangeHandler.payload) for i in s["items"][:2])
    # reload from disk
    m2 = DownloadManager(tmp_path, AuthManager(v), out_dir=tmp_path / "out")
    assert job.id in m2.jobs
    items = [{"href": "https://download.dataspace.copernicus.eu/odata/v1/Products(abc)/$value", "granule_id": "S1C_X"},
             {"href": "https://archive.podaac.earthdata.nasa.gov/x.nc", "checksum": "md5:abc"}]
    a = manifest(items, "aria2")
    assert "out=S1C_X.zip" in a and "checksum=md5=abc" in a and "Bearer ey" not in a
    w = manifest(items, "wget")
    assert "${CDSE_TOKEN}" in w and "${EARTHDATA_TOKEN}" in w
    p = manifest(items, "python")
    compile(p, "dl.py", "exec")
