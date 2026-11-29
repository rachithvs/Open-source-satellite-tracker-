"""Phase 4 HTTP routes: batch points, mission planner, GNSS-R specular tracks, history, saved AOIs."""
from __future__ import annotations

import csv
import io
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from .api_data import require_token


def build_router(platform) -> APIRouter:
    r = APIRouter()

    class Point(BaseModel):
        lat: float
        lon: float
        name: Optional[str] = None

    class BatchBody(BaseModel):
        points: list[Point] = Field(min_length=1, max_length=500)
        start: Optional[datetime] = None
        days: float = Field(3, gt=0, le=15)
        categories: Optional[list[str]] = None
        usable_only: bool = True
        include_tasking: bool = True
        nadir_tolerance_km: Optional[float] = Field(None, gt=0, le=500)

    @r.post("/passes/batch")
    def batch(b: BatchBody, format: str = Query("json", pattern="^(json|csv)$")):
        try:
            res = platform.batch_passes([p.model_dump() for p in b.points], b.start, b.days, b.categories,
                                        usable_only=b.usable_only, include_tasking=b.include_tasking,
                                        nadir_tolerance_km=b.nadir_tolerance_km)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        if format == "csv":
            cols = ["point", "point_lat", "point_lon", "category", "name", "mode", "method", "t_tca", "t_aos", "t_los",
                    "max_elevation_deg", "cross_track_km", "side", "direction", "incidence_deg", "usable", "reason", "resolution_m"]
            buf = io.StringIO()
            w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(res["rows"])
            return PlainTextResponse(buf.getvalue(), media_type="text/csv",
                                     headers={"Content-Disposition": "attachment; filename=batch_passes.csv"})
        return res

    class PlanBody(BaseModel):
        application: str = "custom"
        geometry: dict
        start: Optional[datetime] = None
        days: float = Field(30, ge=1, le=60)
        categories: Optional[list[str]] = None
        max_resolution_m: Optional[float] = Field(None, gt=0)
        revisit_days: Optional[float] = Field(None, gt=0)
        all_weather: Optional[bool] = None
        tasking_ok: Optional[bool] = None
        nadir_tolerance_km: Optional[float] = Field(None, gt=0, le=500)

    @r.post("/planner/rank")
    def plan(b: PlanBody):
        ov = b.model_dump(exclude={"application", "geometry", "start", "days"})
        try:
            return platform.plan(b.application, b.geometry, b.start, b.days, ov)
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @r.get("/planner/presets")
    def presets():
        from .planner import load_presets
        return load_presets(platform.catalogue_dir.parent / "applications.yaml")

    @r.get("/satellites/{asset_id}/specular")
    def specular(asset_id: str, at: Optional[datetime] = None, minutes: float = Query(15, gt=0, le=120)):
        try:
            return platform.specular_tracks(asset_id, at, minutes)
        except KeyError as exc:
            raise HTTPException(404, str(exc))

    @r.get("/satellites/{asset_id}/history", dependencies=[Depends(require_token)])
    def history(asset_id: str, day: date):
        try:
            return platform.history_track(asset_id, day)
        except KeyError as exc:
            raise HTTPException(404, str(exc))
        except RuntimeError as exc:
            raise HTTPException(400, str(exc))

    class AoiBody(BaseModel):
        name: str = Field(min_length=1, max_length=120)
        geometry: dict

    @r.get("/aois")
    def aois():
        return platform.list_aois()

    @r.post("/aois", dependencies=[Depends(require_token)])
    def add_aoi(b: AoiBody):
        try:
            return platform.save_aoi(b.name, b.geometry)
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @r.delete("/aois/{aoi_id}", dependencies=[Depends(require_token)])
    def del_aoi(aoi_id: str):
        return {"deleted": platform.delete_aoi(aoi_id)}

    return r
