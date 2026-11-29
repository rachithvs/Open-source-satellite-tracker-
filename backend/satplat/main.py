"""FastAPI app: thin HTTP layer over satplat.service.Platform, plus the static web client."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .api_data import build_router, require_token
from .api_plan import build_router as build_plan_router
from .service import Platform

ROOT = Path(__file__).resolve().parents[2]
CATALOGUE_DIR = Path(os.getenv("SATPLAT_CATALOGUE_DIR", ROOT / "catalogue" / "missions"))
DATA_DIR = Path(os.getenv("SATPLAT_DATA_DIR", ROOT / "data"))
WEB_DIR = Path(os.getenv("SATPLAT_WEB_DIR", ROOT / "web"))
REFRESH_CHECK_MIN = float(os.getenv("SATPLAT_REFRESH_CHECK_MIN", "30"))
NOMINATIM = os.getenv("SATPLAT_GEOCODER", "https://nominatim.openstreetmap.org/search")

logging.basicConfig(level=logging.INFO)
platform = Platform(CATALOGUE_DIR, DATA_DIR)


async def _refresher():
    while True:
        try:
            await asyncio.to_thread(platform.refresh_elements)
        except Exception:  # never let the loop die
            logging.exception("element refresh failed")
        await asyncio.sleep(REFRESH_CHECK_MIN * 60)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(_refresher())
    yield
    task.cancel()


app = FastAPI(title="EO Satellite Platform", version="0.6.0", lifespan=lifespan)
api = FastAPI(title="EO Satellite Platform API", version="0.2.0")


def _cats(category: Optional[str]) -> Optional[list[str]]:
    return [c for c in category.split(",") if c] if category else None


@api.get("/satellites")
def satellites(category: Optional[str] = None, q: str = ""):
    return platform.list_satellites(_cats(category), q)


@api.get("/satellites/{asset_id}")
def satellite(asset_id: str):
    try:
        return platform.satellite_detail(asset_id)
    except KeyError:
        raise HTTPException(404, f"unknown satellite {asset_id}")


@api.get("/satellites/{asset_id}/groundtrack")
def groundtrack(asset_id: str, at: Optional[datetime] = None, before_min: float = Query(50, le=1440),
                after_min: float = Query(200, le=2880), step_s: float = Query(30, ge=5, le=300)):
    try:
        return platform.groundtrack(asset_id, at, before_min, after_min, step_s)
    except KeyError as exc:
        raise HTTPException(404, str(exc))


@api.get("/elements/bundle")
def elements_bundle(category: Optional[str] = None):
    return platform.elements_bundle(_cats(category))


class PassRequest(BaseModel):
    lat: Optional[float] = Field(None, ge=-90, le=90)
    lon: Optional[float] = Field(None, ge=-180, le=180)
    geometry: Optional[dict] = None  # GeoJSON Point or Polygon (AOI); overrides lat/lon
    start: Optional[datetime] = None
    days: float = Field(7, gt=0, le=31)
    categories: Optional[list[str]] = None
    satellites: Optional[list[str]] = None
    all_modes: bool = False
    min_elevation_deg: float = 0
    sun_min_deg: float = 10
    usable_only: bool = False
    include_tasking: bool = True
    footprints: bool = True
    nadir_tolerance_km: Optional[float] = Field(None, gt=0, le=500)


@api.post("/passes")
def passes(req: PassRequest, format: str = Query("json", pattern="^(json|csv)$")):
    try:
        result = platform.passes(
            req.lat, req.lon, req.start, req.days, req.categories, req.satellites, req.all_modes,
            req.min_elevation_deg, req.sun_min_deg, req.usable_only, req.include_tasking,
            req.footprints and format == "json", req.nadir_tolerance_km, req.geometry,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if format == "csv":
        return PlainTextResponse(platform.passes_csv(result), media_type="text/csv",
                                 headers={"Content-Disposition": "attachment; filename=passes.csv"})
    return result


_geo_cache: dict[str, list] = {}
_geo_last = [0.0]


@api.get("/geocode")
def geocode(q: str = Query(min_length=2, max_length=200)):
    key = q.strip().lower()
    if key in _geo_cache:
        return _geo_cache[key]
    wait = 1.0 - (time.time() - _geo_last[0])  # Nominatim policy: max 1 request/second
    if wait > 0:
        time.sleep(wait)
    _geo_last[0] = time.time()
    try:
        r = requests.get(NOMINATIM, params={"q": q, "format": "jsonv2", "limit": 6},
                         headers={"User-Agent": "eo-sat-platform/0.2"}, timeout=15)
        r.raise_for_status()
    except Exception as exc:
        raise HTTPException(502, f"geocoder unavailable: {exc}")
    out = [{"name": p["display_name"], "lat": float(p["lat"]), "lon": float(p["lon"])} for p in r.json()]
    _geo_cache[key] = out
    return out


@api.get("/meta/sources")
def meta():
    return platform.meta()


class TleBody(BaseModel):
    text: str = Field(min_length=10, max_length=30_000_000)


@api.post("/admin/import-tle", dependencies=[Depends(require_token)])
def import_tle(b: TleBody):
    try:
        n = platform.import_tle(b.text)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"imported": n, "tracked": len(platform._row), **platform.meta()["elements"]}


@api.post("/admin/refresh", dependencies=[Depends(require_token)])
def refresh(force: bool = False):
    updated = platform.refresh_elements(force=force)
    return {"updated": updated, "tracked": len(platform._row), **platform.meta()["elements"]}


api.include_router(build_router(platform))
api.include_router(build_plan_router(platform))
app.mount("/api/v1", api)
app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
