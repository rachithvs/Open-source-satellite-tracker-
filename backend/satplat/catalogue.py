"""Mission catalogue: YAML files -> validated models -> flat list of observing assets.

An *asset* is one satellite carrying one mission's instruments. The same spacecraft can appear in
two missions (e.g. Sentinel-3A as altimetry and as ocean colour); each is its own asset.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, Field

Category = Literal[
    "optical", "sar", "gnss_r", "altimetry", "hyperspectral", "atmospheric", "microwave", "other"
]
CATEGORIES: list[str] = list(Category.__args__)  # type: ignore[attr-defined]
CATEGORY_LABELS = {
    "optical": "Optical",
    "sar": "SAR",
    "gnss_r": "GNSS-R",
    "altimetry": "Altimetry",
    "hyperspectral": "Hyperspectral",
    "atmospheric": "Atmospheric & weather",
    "microwave": "Microwave & passive",
    "other": "Other EO",
}

Model = Literal["swath", "nadir", "access", "tasking", "specular", "geo", "none"]


class Mode(BaseModel):
    name: str
    model: Model
    swath_km: Optional[float] = None
    resolution_m: Optional[float] = None
    incidence_deg: Optional[tuple[float, float]] = None
    ground_range_km: Optional[tuple[float, float]] = None
    look_side: Literal["left", "right", "both"] = "right"
    max_off_nadir_deg: Optional[float] = None
    min_elevation_deg: float = 10.0
    day_night: Literal["day_only", "day_night"] = "day_night"
    default: bool = False


class Instrument(BaseModel):
    name: str
    band: Optional[str] = None
    modes: list[Mode]


class SatelliteRef(BaseModel):
    name: str
    norad_id: Optional[int] = None
    match: list[str] = Field(default_factory=list)
    launch_date: Optional[str] = None


class Portal(BaseModel):
    name: str
    url: str


class Product(BaseModel):
    short_name: str
    level: Optional[str] = None
    format: Optional[str] = None
    cog: bool = False


class DataInfo(BaseModel):
    access_class: Literal["open", "open_registration", "restricted", "commercial"] = "open"
    portals: list[Portal] = Field(default_factory=list)
    products: list[Product] = Field(default_factory=list)


class Mission(BaseModel):
    id: str
    name: str
    agency: str
    status: str
    category: Category
    subcategory: Optional[str] = None
    objectives: Optional[str] = None
    website: Optional[str] = None
    satellites: list[SatelliteRef]
    instruments: list[Instrument]
    data: DataInfo = Field(default_factory=DataInfo)
    acquisition_plans: Optional[str] = None
    verified: bool = False
    verified_at: Optional[str] = None


class Asset(BaseModel):
    """One satellite in one mission: the unit the tracker and pass engine work on."""

    id: str
    name: str
    mission: Mission
    sat: SatelliteRef
    category: Category

    @property
    def modes(self) -> list[Mode]:
        return [m for ins in self.mission.instruments for m in ins.modes]

    @property
    def default_mode(self) -> Mode:
        modes = self.modes
        return next((m for m in modes if m.default), modes[0])

    def summary(self) -> dict:
        m, d = self.mission, self.default_mode
        return {
            "id": self.id,
            "name": self.name,
            "mission_id": m.id,
            "mission": m.name,
            "agency": m.agency,
            "status": m.status,
            "category": self.category,
            "category_label": CATEGORY_LABELS[self.category],
            "subcategory": m.subcategory,
            "norad_id": self.sat.norad_id,
            "default_mode": d.name,
            "model": d.model,
            "swath_km": d.swath_km,
            "resolution_m": d.resolution_m,
            "day_night": d.day_night,
            "access_class": m.data.access_class,
            "verified": m.verified,
        }


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def load_missions(directory: Path) -> list[Mission]:
    missions: list[Mission] = []
    for path in sorted(Path(directory).glob("*.yaml")):
        for raw in yaml.safe_load(path.read_text()) or []:
            missions.append(Mission.model_validate(raw))
    ids = [m.id for m in missions]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"duplicate mission ids: {sorted(dupes)}")
    return missions


def build_assets(missions: list[Mission]) -> list[Asset]:
    assets = []
    for m in missions:
        for s in m.satellites:
            assets.append(
                Asset(id=f"{m.id}--{slug(s.name)}", name=s.name, mission=m, sat=s, category=m.category)
            )
    return assets
