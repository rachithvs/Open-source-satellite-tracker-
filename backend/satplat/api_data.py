"""Phase 3 HTTP routes: API-key vault, data discovery, downloads, manifests, AOI clips."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import tempfile
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import clip
from .auth import AuthError

API_TOKEN = os.getenv("SATPLAT_API_TOKEN")  # set this whenever the server is reachable by others


def require_token(authorization: Optional[str] = Header(None), x_api_token: Optional[str] = Header(None)):
    if not API_TOKEN:
        return
    given = x_api_token or (authorization[7:] if authorization and authorization.startswith("Bearer ") else None)
    if not given or not secrets.compare_digest(given, API_TOKEN):
        raise HTTPException(401, "API token required (X-API-Token header)")


def build_router(platform) -> APIRouter:
    r = APIRouter()
    guarded = [Depends(require_token)]

    # ------------------------------------------------------------ keys
    @r.get("/keys", dependencies=guarded)
    def keys():
        return platform.vault.list()

    class KeyBody(BaseModel):
        fields: dict[str, str]

    @r.put("/keys/{provider}", dependencies=guarded)
    def put_key(provider: str, body: KeyBody):
        try:
            pub = platform.vault.put(provider, body.fields)
        except (KeyError, ValueError) as exc:
            raise HTTPException(400, str(exc))
        ok, msg = platform.auth.test(provider)
        return {**pub, "last_test_ok": ok, "last_test_msg": msg}

    @r.post("/keys/{provider}/test", dependencies=guarded)
    def test_key(provider: str):
        ok, msg = platform.auth.test(provider)
        return {"provider": provider, "ok": ok, "message": msg}

    @r.delete("/keys/{provider}", dependencies=guarded)
    def delete_key(provider: str):
        return {"deleted": platform.vault.delete(provider)}

    # ------------------------------------------------------------ discovery
    class DiscoverBody(BaseModel):
        geometry: Optional[dict] = None
        lat: Optional[float] = Field(None, ge=-90, le=90)
        lon: Optional[float] = Field(None, ge=-180, le=180)
        start: str
        end: str
        missions: Optional[list[str]] = None
        categories: Optional[list[str]] = None
        limit_per_source: int = Field(25, ge=1, le=200)
        max_cloud: Optional[float] = Field(None, ge=0, le=100)

    @r.post("/discover")
    def discover(b: DiscoverBody):
        geom = b.geometry or ({"type": "Point", "coordinates": [b.lon, b.lat]} if b.lat is not None and b.lon is not None else None)
        if not geom:
            raise HTTPException(400, "give geometry (GeoJSON) or lat/lon")
        missions = b.missions or sorted({a.mission.id for a in platform.assets if not b.categories or a.category in b.categories})
        try:
            return platform.discovery.search(missions, geom, b.start, b.end, b.limit_per_source, b.max_cloud)
        except AuthError as exc:
            raise HTTPException(400, str(exc))

    @r.get("/discover/sources")
    def sources():
        return {m: sorted({s["provider"] for s in specs}) for m, specs in platform.discovery.config.items() if specs}

    @r.get("/discover/collections")
    def collections(provider: str = Query(pattern="^(planetary|cdse|bhoonidhi)$"), match: str = ""):
        cols = platform.discovery.stac(provider).collections()
        m = match.lower()
        return [c for c in cols if not m or m in c["id"].lower() or m in c["title"].lower()]

    # ------------------------------------------------------------ downloads
    class DlItem(BaseModel):
        href: str
        provider: Optional[str] = None
        granule_id: Optional[str] = None
        filename: Optional[str] = None
        checksum: Optional[str] = None
        bytes_total: Optional[int] = None

    class DlBody(BaseModel):
        items: list[DlItem] = Field(min_length=1, max_length=2000)
        subdir: Optional[str] = None

    @r.post("/downloads", dependencies=guarded)
    def create_download(b: DlBody):
        job = platform.downloads.create([i.model_dump() for i in b.items], subdir=b.subdir)
        return job.summary()

    @r.get("/downloads", dependencies=guarded)
    def list_downloads():
        return [{k: v for k, v in j.summary().items() if k != "items"} for j in reversed(list(platform.downloads.jobs.values()))]

    @r.get("/downloads/{jid}", dependencies=guarded)
    def get_download(jid: str):
        job = platform.downloads.jobs.get(jid)
        if not job:
            raise HTTPException(404, "no such job")
        return job.summary()

    @r.get("/downloads/{jid}/events")
    async def events(jid: str, token: Optional[str] = None):
        if API_TOKEN and not (token and secrets.compare_digest(token, API_TOKEN)):  # EventSource cannot send headers
            raise HTTPException(401, "API token required (?token=)")
        if jid not in platform.downloads.jobs:
            raise HTTPException(404, "no such job")

        async def stream():
            while True:
                s = platform.downloads.jobs[jid].summary()
                yield f"data: {json.dumps(s)}\n\n"
                if s["status"] not in ("running", "queued"):
                    break
                await asyncio.sleep(1)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @r.post("/downloads/{jid}/cancel", dependencies=guarded)
    def cancel(jid: str):
        platform.downloads.cancel(jid)
        return {"cancelled": jid}

    @r.post("/downloads/{jid}/resume", dependencies=guarded)
    def resume(jid: str):
        if jid not in platform.downloads.jobs:
            raise HTTPException(404, "no such job")
        return platform.downloads.resume(jid).summary()

    @r.post("/downloads/manifest")
    def make_manifest(b: DlBody, format: str = Query("aria2", pattern="^(aria2|wget|python)$")):
        from .downloads import manifest

        text = manifest([i.model_dump() for i in b.items], format, b.subdir or "downloads")
        ext = {"aria2": "txt", "wget": "sh", "python": "py"}[format]
        return PlainTextResponse(text, headers={"Content-Disposition": f"attachment; filename=download_manifest.{ext}"})

    # ------------------------------------------------------------ AOI clip
    class ClipBody(BaseModel):
        href: str
        geometry: dict
        format: str = Field("tif", pattern="^(tif|png)$")
        provider: Optional[str] = None
        bands: Optional[list[int]] = None

    @r.post("/images/clip", dependencies=guarded)
    def clip_image(b: ClipBody):
        if not clip.available():
            raise HTTPException(501, 'AOI clipping needs rasterio: pip install -e ".[clip]"')
        prov = b.provider or platform.auth.provider_for_url(b.href)
        href = platform.auth.sign_planetary(b.href) if prov == "planetary" else b.href
        try:
            headers = platform.auth.headers(prov)
        except AuthError as exc:
            raise HTTPException(400, str(exc))
        out = Path(tempfile.mkdtemp()) / f"clip.{b.format}"
        try:
            clip.clip_to_aoi(href, b.geometry, out, headers, b.format, b.bands)
        except Exception as exc:
            raise HTTPException(502, f"clip failed: {type(exc).__name__}: {exc}")
        return FileResponse(out, media_type="image/png" if b.format == "png" else "image/tiff", filename=out.name)

    @r.get("/capabilities")
    def capabilities() -> dict[str, Any]:
        return {"clip": clip.available(), "api_token_required": bool(API_TOKEN),
                "download_dir": str(platform.downloads.out_dir)}

    return r
