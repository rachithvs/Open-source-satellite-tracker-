"""Federated data discovery: one query -> STAC APIs + NASA CMR -> one normalised item list.

Items carry `access`: "open" (download needs no account), "account" (free registration) so the UI can
say which keys are needed before a download is attempted.
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

import requests
import yaml

log = logging.getLogger(__name__)
UA = {"User-Agent": "eo-sat-platform/0.3"}

STAC_PROVIDERS = {
    "planetary": {"url": "https://planetarycomputer.microsoft.com/api/stac/v1", "label": "Microsoft Planetary Computer",
                  "access": "open", "auth": "planetary"},
    "cdse": {"url": "https://stac.dataspace.copernicus.eu/v1", "label": "Copernicus Data Space", "access": "account", "auth": "cdse"},
    "bhoonidhi": {"url": "https://bhoonidhi-api.nrsc.gov.in/data", "label": "ISRO Bhoonidhi", "access": "account",
                  "auth": "bhoonidhi", "search_needs_auth": True},
}
CMR = "https://cmr.earthdata.nasa.gov/search"


@dataclass
class Asset:
    key: str
    href: str
    title: Optional[str] = None
    type: Optional[str] = None
    roles: list[str] = field(default_factory=list)
    size: Optional[int] = None


@dataclass
class Item:
    id: str
    provider: str
    collection: str
    datetime: Optional[str]
    geometry: Optional[dict]
    assets: list[Asset]
    thumbnail: Optional[str] = None
    cloud_cover: Optional[float] = None
    platform: Optional[str] = None
    access: str = "open"
    mission_id: Optional[str] = None
    size: Optional[int] = None

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------- STAC
def normalise_stac(feature: dict, provider: str, access: str) -> Item:
    props = feature.get("properties", {})
    assets = []
    thumb = None
    for k, a in (feature.get("assets") or {}).items():
        roles = a.get("roles") or []
        if "thumbnail" in roles or k in ("thumbnail", "rendered_preview", "QUICKLOOK", "quicklook"):
            thumb = thumb or (a.get("href") if str(a.get("href", "")).startswith("http") else None)
            continue
        assets.append(Asset(k, a.get("href", ""), a.get("title"), a.get("type"), roles,
                            a.get("file:size") or a.get("size")))
    sizes = [a.size for a in assets if a.size]
    return Item(
        id=feature.get("id", ""), provider=provider, collection=feature.get("collection", ""),
        datetime=props.get("datetime") or props.get("start_datetime"), geometry=feature.get("geometry"),
        assets=assets, thumbnail=thumb, cloud_cover=props.get("eo:cloud_cover"),
        platform=props.get("platform"), access=access, size=sum(sizes) if sizes else None,
    )


class StacClient:
    def __init__(self, provider: str, http: Optional[requests.Session] = None, headers: Optional[dict] = None):
        cfg = STAC_PROVIDERS[provider]
        self.provider, self.url, self.access = provider, cfg["url"], cfg["access"]
        self.http = http or requests.Session()
        self.headers = {**UA, **(headers or {})}
        self._collections: Optional[list[dict]] = None
        self._collections_at = 0.0

    def collections(self) -> list[dict]:
        if self._collections is not None and time.time() - self._collections_at < 6 * 3600:
            return self._collections
        out, url = [], f"{self.url}/collections"
        while url and len(out) < 2000:
            r = self.http.get(url, headers=self.headers, timeout=30)
            r.raise_for_status()
            j = r.json()
            out += [{"id": c["id"], "title": c.get("title", "")} for c in j.get("collections", [])]
            url = next((l["href"] for l in j.get("links", []) if l.get("rel") == "next"), None)
        self._collections, self._collections_at = out, time.time()
        return out

    def resolve(self, collections: list[str] | None, keyword: str | None) -> list[str]:
        ids = list(collections or [])
        if keyword:
            kw = keyword.lower()
            ids += [c["id"] for c in self.collections() if kw in c["id"].lower() or kw in c["title"].lower()][:6]
        return list(dict.fromkeys(ids))

    def search(self, collections: list[str], geometry: dict, start: str, end: str, limit: int = 50,
               max_cloud: Optional[float] = None) -> list[Item]:
        body: dict[str, Any] = {"collections": collections, "intersects": geometry, "datetime": f"{start}/{end}",
                                "limit": min(limit, 100)}
        if max_cloud is not None:
            body["query"] = {"eo:cloud_cover": {"lte": max_cloud}}
        items: list[Item] = []
        url, method, payload = f"{self.url}/search", "POST", body
        while url and len(items) < limit:
            r = self.http.request(method, url, json=payload if method == "POST" else None, headers=self.headers, timeout=60)
            if r.status_code == 400 and "query" in body:  # server lacks the query extension: retry without it
                body.pop("query")
                r = self.http.request(method, url, json=body, headers=self.headers, timeout=60)
            r.raise_for_status()
            j = r.json()
            items += [normalise_stac(f, self.provider, self.access) for f in j.get("features", [])]
            nxt = next((l for l in j.get("links", []) if l.get("rel") == "next"), None)
            if not nxt:
                break
            url, method = nxt["href"], nxt.get("method", "GET").upper()
            payload = {**body, **(nxt.get("body") or {})} if method == "POST" else None
        if max_cloud is not None:
            items = [i for i in items if i.cloud_cover is None or i.cloud_cover <= max_cloud]
        return items[:limit]


# ---------------------------------------------------------------- NASA CMR
def _cmr_size(umm: dict) -> Optional[int]:
    total = 0
    for a in (umm.get("DataGranule") or {}).get("ArchiveAndDistributionInformation") or []:
        if a.get("SizeInBytes"):
            total += int(a["SizeInBytes"])
        elif a.get("Size"):
            mult = {"KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}.get(str(a.get("SizeUnit", "MB")).upper(), 1e6)
            total += int(float(a["Size"]) * mult)
    return total or None


def _cmr_geometry(umm: dict) -> Optional[dict]:
    geo = ((umm.get("SpatialExtent") or {}).get("HorizontalSpatialDomain") or {}).get("Geometry") or {}
    polys = geo.get("GPolygons") or []
    if polys:
        ring = [[p["Longitude"], p["Latitude"]] for p in polys[0]["Boundary"]["Points"]]
        return {"type": "Polygon", "coordinates": [ring]}
    rects = geo.get("BoundingRectangles") or []
    if rects:
        b = rects[0]
        w, e, s, n = b["WestBoundingCoordinate"], b["EastBoundingCoordinate"], b["SouthBoundingCoordinate"], b["NorthBoundingCoordinate"]
        return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}
    return None


def normalise_cmr(entry: dict, collection: str) -> Item:
    umm, meta = entry.get("umm", {}), entry.get("meta", {})
    assets, thumb = [], None
    for u in umm.get("RelatedUrls") or []:
        t, url = u.get("Type", ""), u.get("URL", "")
        if t == "GET RELATED VISUALIZATION" and url.startswith("http"):
            thumb = thumb or url
        elif t in ("GET DATA", "GET DATA VIA DIRECT ACCESS") and url.startswith("http"):
            assets.append(Asset(url.rsplit("/", 1)[-1], url, u.get("Description"), u.get("MimeType"), ["data"]))
    rng = (umm.get("TemporalExtent") or {}).get("RangeDateTime") or {}
    plats = umm.get("Platforms") or []
    return Item(
        id=umm.get("GranuleUR") or meta.get("concept-id", ""), provider="cmr", collection=collection,
        datetime=rng.get("BeginningDateTime") or (umm.get("TemporalExtent") or {}).get("SingleDateTime"),
        geometry=_cmr_geometry(umm), assets=assets, thumbnail=thumb, cloud_cover=umm.get("CloudCover"),
        platform=plats[0].get("ShortName") if plats else None, access="account", size=_cmr_size(umm),
    )


def _cmr_spatial(geometry: dict) -> dict:
    if geometry["type"] == "Point":
        lon, lat = geometry["coordinates"]
        return {"point": f"{lon},{lat}"}
    ring = geometry["coordinates"][0]
    lons, lats = [p[0] for p in ring], [p[1] for p in ring]
    return {"bounding_box": f"{min(lons)},{min(lats)},{max(lons)},{max(lats)}"}


class CmrClient:
    def __init__(self, http: Optional[requests.Session] = None):
        self.http = http or requests.Session()

    def find_collections(self, spec: dict, geometry: dict, start: str, end: str, max_collections: int = 4) -> list[tuple[str, str]]:
        params: dict[str, Any] = {"has_granules": "true", "temporal": f"{start},{end}", "page_size": max_collections,
                                  "sort_key": "-usage_score", **_cmr_spatial(geometry)}
        for k in ("platform", "instrument", "keyword"):
            if spec.get(k):
                params[k] = spec[k]
        if spec.get("short_names"):
            params["short_name"] = spec["short_names"]
        r = self.http.get(f"{CMR}/collections.json", params=params, headers=UA, timeout=30)
        r.raise_for_status()
        return [(e["id"], e.get("short_name") or e.get("title", "")) for e in r.json().get("feed", {}).get("entry", [])]

    def granules(self, concept_id: str, name: str, geometry: dict, start: str, end: str, limit: int) -> list[Item]:
        params = {"collection_concept_id": concept_id, "temporal": f"{start},{end}", "page_size": min(limit, 200),
                  "sort_key": "-start_date", **_cmr_spatial(geometry)}
        r = self.http.get(f"{CMR}/granules.umm_json", params=params, headers=UA, timeout=60)
        r.raise_for_status()
        return [normalise_cmr(e, name) for e in r.json().get("items", [])]


# ---------------------------------------------------------------- orchestration
class Discovery:
    def __init__(self, config_path: Path, auth=None, http: Optional[requests.Session] = None):
        self.config: dict[str, list[dict]] = yaml.safe_load(Path(config_path).read_text()) or {}
        self.auth = auth
        self.http = http or requests.Session()
        self._stac: dict[str, StacClient] = {}
        self.cmr = CmrClient(self.http)

    def stac(self, provider: str) -> StacClient:
        if provider not in self._stac:
            hdr = {}
            if STAC_PROVIDERS[provider].get("search_needs_auth") and self.auth:
                hdr = self.auth.headers(STAC_PROVIDERS[provider]["auth"])
            self._stac[provider] = StacClient(provider, self.http, hdr)
        return self._stac[provider]

    def sources_for(self, mission_ids: list[str]) -> list[tuple[str, dict]]:
        return [(m, spec) for m in mission_ids for spec in self.config.get(m, [])]

    def search(self, mission_ids: list[str], geometry: dict, start: str, end: str, limit_per_source: int = 25,
               max_cloud: Optional[float] = None) -> dict:
        jobs = self.sources_for(mission_ids)
        errors, items = [], []

        def run(job):
            mission, spec = job
            prov = spec["provider"]
            label = f"{mission} via {prov}"
            try:
                if prov == "cmr":
                    out = []
                    for cid, name in self.cmr.find_collections(spec, geometry, start, end):
                        out += self.cmr.granules(cid, name, geometry, start, end, limit_per_source)
                else:
                    client = self.stac(prov)
                    cols = client.resolve(spec.get("collections"), spec.get("keyword"))
                    if not cols:
                        return [], f"{label}: no matching collections"
                    out = client.search(cols, geometry, start, end, limit_per_source, max_cloud)
                for it in out:
                    it.mission_id = mission
                return out, None
            except Exception as exc:
                return [], f"{label}: {type(exc).__name__}: {str(exc)[:200]}"

        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=8) as pool:
            for out, err in pool.map(run, jobs):
                items += out
                if err:
                    errors.append(err)
        missing = [m for m in mission_ids if not self.config.get(m)]
        items.sort(key=lambda i: i.datetime or "", reverse=True)
        return {
            "count": len(items), "items": [i.to_dict() for i in items], "errors": errors,
            "no_source": missing, "sources_queried": len(jobs), "seconds": round(time.perf_counter() - t0, 2),
        }
