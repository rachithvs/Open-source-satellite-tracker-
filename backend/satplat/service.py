"""Platform service: everything the HTTP API and CLI need, with no web framework imports
(so it can be tested and reused directly)."""
from __future__ import annotations

import csv
import io
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional

from .catalogue import CATEGORIES, CATEGORY_LABELS, Asset, build_assets, load_missions
from .elements import CELESTRAK_GPS, ElementStore, TLE, staleness_days
from .orbit.astro import datetime_to_jd
from .orbit.groundtrack import ground_track_geojson
from .orbit.passes import PassQuery, find_events, overlaps
from .orbit.propagator import Propagator, SGP4Propagator

log = logging.getLogger(__name__)

STALE_WARN_DAYS = 3.0
STALE_EXCLUDE_DAYS = 14.0
MAX_WINDOW_DAYS = 31.0


class Platform:
    def __init__(self, catalogue_dir: Path, data_dir: Path, propagator_factory=SGP4Propagator):
        self.catalogue_dir = Path(catalogue_dir)
        self.data_dir = Path(data_dir)
        self._vault = self._auth = self._discovery = self._downloads = None
        self.missions = load_missions(self.catalogue_dir)
        self.assets: list[Asset] = build_assets(self.missions)
        self.by_id = {a.id: a for a in self.assets}
        self.store = ElementStore(cache_dir=Path(data_dir))
        self.gnss_store = ElementStore(cache_dir=Path(data_dir), url=CELESTRAK_GPS, name="gps-ops", min_age_hours=12)
        self._specular = None
        self._factory = propagator_factory
        self._lock = threading.Lock()
        self.resolved: dict[str, TLE] = {}
        self.unresolved: list[str] = []
        self._prop: Optional[Propagator] = None
        self._row: dict[str, int] = {}
        self.store.load_cache()
        self.gnss_store.load_cache()
        self._rebuild()

    # ------------------------------------------------------------ Phase 3 services (created on first use)
    @property
    def vault(self):
        if self._vault is None:
            from .vault import Vault
            self._vault = Vault.from_env(self.data_dir)
        return self._vault

    @property
    def auth(self):
        if self._auth is None:
            from .auth import AuthManager
            self._auth = AuthManager(self.vault)
        return self._auth

    @property
    def discovery(self):
        if self._discovery is None:
            from .discovery import Discovery
            self._discovery = Discovery(self.catalogue_dir.parent / "data_collections.yaml", self.auth)
        return self._discovery

    @property
    def downloads(self):
        if self._downloads is None:
            from .downloads import DownloadManager
            self._downloads = DownloadManager(self.data_dir, self.auth)
        return self._downloads

    # ------------------------------------------------------------ elements
    def refresh_elements(self, force: bool = False) -> bool:
        changed = self.store.refresh(force=force)
        changed = self.gnss_store.refresh(force=force) or changed
        if changed:
            self._rebuild()
        return changed

    def _rebuild(self) -> None:
        resolved, missing = self.store.resolve(self.assets)
        ids = [a for a in resolved if staleness_days(resolved[a]) <= STALE_EXCLUDE_DAYS]
        prop = self._factory([(resolved[a].line1, resolved[a].line2) for a in ids]) if ids else None
        spec = None
        gnss = [t for t in self.gnss_store.tles.values() if staleness_days(t) <= STALE_EXCLUDE_DAYS]
        if prop is not None and gnss:
            from .orbit.specular import SpecularSolver
            try:
                spec = SpecularSolver(prop, self._factory([(t.line1, t.line2) for t in gnss]), [t.name for t in gnss])
            except Exception:
                log.exception("could not build GNSS-R specular solver")
        with self._lock:
            self.resolved, self.unresolved = resolved, missing
            self._prop, self._row, self._specular = prop, {a: i for i, a in enumerate(ids)}, spec

    # ------------------------------------------------------------ catalogue
    def list_satellites(self, categories: Optional[Iterable[str]] = None, q: str = "") -> list[dict]:
        cats = set(categories or CATEGORIES)
        ql = q.lower().strip()
        out = []
        for a in self.assets:
            if a.category not in cats:
                continue
            if ql and ql not in f"{a.name} {a.mission.name} {a.mission.agency}".lower():
                continue
            s = a.summary()
            t = self.resolved.get(a.id)
            s["tracked"] = t is not None
            s["elements_epoch"] = t.epoch.isoformat() if t else None
            out.append(s)
        return out

    def satellite_detail(self, asset_id: str) -> dict:
        a = self.by_id[asset_id]
        t = self.resolved.get(asset_id)
        d = a.summary()
        d["mission_detail"] = a.mission.model_dump()
        d["elements"] = (
            {
                "norad_id": t.norad_id, "name": t.name, "line1": t.line1, "line2": t.line2,
                "epoch": t.epoch.isoformat(), "age_days": round(staleness_days(t), 2),
                "source": self.store.source,
                "fetched_at": self.store.fetched_at.isoformat() if self.store.fetched_at else None,
            }
            if t else None
        )
        return d

    def elements_bundle(self, categories: Optional[Iterable[str]] = None) -> dict:
        cats = set(categories or CATEGORIES)
        items = []
        for a in self.assets:
            t = self.resolved.get(a.id)
            if a.category in cats and t:
                items.append({**a.summary(), "line1": t.line1, "line2": t.line2, "epoch": t.epoch.isoformat()})
        return {
            "source": self.store.source,
            "fetched_at": self.store.fetched_at.isoformat() if self.store.fetched_at else None,
            "count": len(items), "items": items,
        }

    def groundtrack(self, asset_id: str, at: Optional[datetime] = None, before_min: float = 50,
                    after_min: float = 200, step_s: float = 30) -> dict:
        with self._lock:
            prop, row = self._prop, self._row.get(asset_id)
        if prop is None or row is None:
            raise KeyError(f"no current elements for {asset_id}")
        jd0 = datetime_to_jd(at or datetime.now(timezone.utc))
        return ground_track_geojson(prop, row, jd0, before_min, after_min, step_s)

    # ------------------------------------------------------------ passes
    def _search(self, start: datetime, days: float, categories=None, asset_ids=None, all_modes=False, **qargs):
        """Build one CoarseSearch for the chosen satellites; returns (search or None, warnings)."""
        from .orbit.passes import CoarseSearch

        cats = set(categories or CATEGORIES)
        with self._lock:
            prop, rows, spec = self._prop, dict(self._row), self._specular
        chosen = [a for a in self.assets if a.category in cats and (not asset_ids or a.id in asset_ids)]
        warnings, ids, modes, idx = [], [], [], []
        for a in chosen:
            if a.id not in rows:
                warnings.append(f"{a.name}: no current orbital elements; not predicted")
                continue
            age = staleness_days(self.resolved[a.id], start)
            if age > STALE_WARN_DAYS:
                warnings.append(f"{a.name}: elements are {age:.1f} days old; predictions less certain")
            if a.mission.status == "ending":
                warnings.append(f"{a.mission.name}: mission is ending; check status before planning")
            for m in (a.modes if all_modes else [a.default_mode]):
                if m.model == "specular" and spec is None:
                    warnings.append(f"{a.name}: GNSS transmitter elements unavailable; using the approximate specular envelope")
                ids.append(a.id)
                modes.append(m)
                idx.append(rows[a.id])
        if not (prop and ids):
            return None, warnings
        q = PassQuery(lat=0.0, lon=0.0, jd_start=datetime_to_jd(start), days=days, **qargs)
        cs = CoarseSearch(prop, ids, modes, q, sat_index=idx)
        cs.specular = spec
        return cs, warnings

    def _fmt(self, e) -> dict:
        a = self.by_id[e.asset_id]
        return {**e.to_dict(), "name": a.name, "mission": a.mission.name, "mission_id": a.mission.id,
                "agency": a.mission.agency, "category": a.category,
                "resolution_m": next((m.resolution_m for m in a.modes if m.name == e.mode), None),
                "access_class": a.mission.data.access_class, "elements_epoch": self.resolved[a.id].epoch.isoformat()}

    def passes(self, lat: Optional[float] = None, lon: Optional[float] = None, start: Optional[datetime] = None, days: float = 7,
               categories: Optional[list[str]] = None, asset_ids: Optional[list[str]] = None,
               all_modes: bool = False, min_elevation_deg: float = 0, sun_min_deg: float = 10,
               usable_only: bool = False, include_tasking: bool = True, footprints: bool = True,
               nadir_tolerance_km: Optional[float] = None, geometry: Optional[dict] = None,
               aoi_points: int = 25) -> dict:
        if geometry and geometry.get("type") == "Polygon":
            ring = geometry["coordinates"][0]
            lon = sum(p[0] for p in ring[:-1]) / max(len(ring) - 1, 1)
            lat = sum(p[1] for p in ring[:-1]) / max(len(ring) - 1, 1)
        elif geometry and geometry.get("type") == "Point":
            lon, lat = geometry["coordinates"][:2]
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("give lat/lon (lat in [-90, 90], lon in [-180, 180]) or a Point/Polygon geometry")
        days = min(max(days, 1 / 24), MAX_WINDOW_DAYS)
        start = start or datetime.now(timezone.utc)
        cats = set(categories or CATEGORIES)
        t0 = time.perf_counter()
        cs, warnings = self._search(start, days, cats, asset_ids, all_modes, min_elevation_deg=min_elevation_deg,
                                    sun_min_deg=sun_min_deg, usable_only=usable_only, include_tasking=include_tasking,
                                    footprints=footprints, nadir_tolerance_km=nadir_tolerance_km)
        events = []
        if cs:
            events = cs.events_aoi(geometry["coordinates"][0], aoi_points) if geometry and geometry.get("type") == "Polygon" else cs.events(lat, lon)
            events += self._plan_events(lat, lon, start, days, cats, asset_ids, geometry)
            events.sort(key=lambda e: e.t_tca)
        elapsed = time.perf_counter() - t0
        groups: dict[str, list[dict]] = {c: [] for c in CATEGORIES if c in cats}
        for e in events:
            groups[self.by_id[e.asset_id].category].append(self._fmt(e))
        return {
            "query": {"lat": lat, "lon": lon, "start": start.isoformat(), "end": (start + timedelta(days=days)).isoformat(),
                      "days": days, "categories": sorted(cats), "min_elevation_deg": min_elevation_deg,
                      "nadir_tolerance_km": nadir_tolerance_km, "geometry": geometry},
            "computed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "compute_seconds": round(elapsed, 2),
            "elements_source": self.store.source,
            "category_labels": CATEGORY_LABELS,
            "groups": groups,
            "count": len(events),
            "overlaps": overlaps(events),
            "warnings": sorted(set(warnings)),
        }

    def _plan_events(self, lat, lon, start, days, cats, asset_ids, geometry) -> list:
        """Published acquisition plans (Phase 5); empty until plans are ingested."""
        return []

    def batch_passes(self, points: list[dict], start: Optional[datetime] = None, days: float = 3,
                     categories: Optional[list[str]] = None, **qargs) -> dict:
        if len(points) > 500:
            raise ValueError("at most 500 points per batch")
        start = start or datetime.now(timezone.utc)
        days = min(max(days, 1 / 24), 15)
        t0 = time.perf_counter()
        cs, warnings = self._search(start, days, categories, footprints=False, **qargs)
        out, rows = [], []
        for i, p in enumerate(points):
            lat, lon, name = float(p["lat"]), float(p["lon"]), str(p.get("name") or f"point {i + 1}")
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                out.append({"name": name, "lat": lat, "lon": lon, "error": "invalid coordinates"})
                continue
            evs = [self._fmt(e) for e in cs.events(lat, lon)] if cs else []
            by_cat: dict[str, Optional[str]] = {}
            for r in evs:
                by_cat.setdefault(r["category"], r["t_tca"])
            out.append({"name": name, "lat": lat, "lon": lon, "count": len(evs), "next_by_category": by_cat,
                        "next": evs[0]["t_tca"] if evs else None})
            rows += [{**r, "point": name, "point_lat": lat, "point_lon": lon} for r in evs]
        return {"points": out, "rows": rows, "count": len(rows), "warnings": sorted(set(warnings)),
                "compute_seconds": round(time.perf_counter() - t0, 2),
                "query": {"start": start.isoformat(), "days": days, "categories": sorted(categories or CATEGORIES)}}

    def plan(self, application: str, geometry: dict, start: Optional[datetime] = None, days: float = 30,
             overrides: Optional[dict] = None) -> dict:
        from .planner import combined_revisit, load_presets, rank, resolve_requirements

        presets = load_presets(self.catalogue_dir.parent / "applications.yaml")
        if application not in presets:
            raise ValueError(f"unknown application {application}; choose from {', '.join(presets)}")
        req = resolve_requirements(presets, application, overrides or {})
        start = start or datetime.now(timezone.utc)
        days = min(max(days, 1), 60)
        res = self.passes(geometry=geometry, start=start, days=days, categories=req["categories"], usable_only=True,
                          include_tasking=True, footprints=False, nadir_tolerance_km=req.get("nadir_tolerance_km"),
                          sun_min_deg=float(req.get("sun_min_deg", 10)), aoi_points=9)
        by_mission: dict[str, list[dict]] = {}
        for rows in res["groups"].values():
            for r in rows:
                by_mission.setdefault(r["mission_id"], []).append(r)
        missions = {}
        for a in self.assets:
            m = a.mission
            if m.id in missions or a.category not in req["categories"]:
                continue
            d = a.default_mode
            missions[m.id] = {"name": m.name, "agency": m.agency, "category": a.category, "resolution_m": d.resolution_m,
                              "day_night": d.day_night, "access_class": m.data.access_class, "tasking": d.model == "tasking",
                              "portals": [p.model_dump() for p in m.data.portals]}
        s_ts, e_ts = start.timestamp(), (start + timedelta(days=days)).timestamp()
        ranked = rank(missions, by_mission, req, s_ts, e_ts)
        top = [r["mission_id"] for r in ranked if r["score"] >= 50][:5]
        combo = combined_revisit([e for m in top for e in by_mission.get(m, [])], s_ts, e_ts)
        return {"requirements": req, "ranked": ranked, "combined_top": {"missions": top, **(combo or {})} if top else None,
                "warnings": res["warnings"], "compute_seconds": res["compute_seconds"],
                "query": {"geometry": geometry, "start": start.isoformat(), "days": days, "application": application},
                "presets": {k: v["label"] for k, v in presets.items()}}

    def specular_tracks(self, asset_id: str, at: Optional[datetime] = None, minutes: float = 15) -> dict:
        with self._lock:
            spec, row = self._specular, self._row.get(asset_id)
        if spec is None:
            raise KeyError("GNSS transmitter elements not loaded (run ingest with internet access)")
        if row is None:
            raise KeyError(f"no current elements for {asset_id}")
        jd0 = datetime_to_jd(at or datetime.now(timezone.utc))
        import numpy as np

        return spec.tracks(row, jd0 + np.arange(0, minutes * 60 + 1, 5) / 86400.0)

    def history_track(self, asset_id: str, day) -> dict:
        """Ground track for a past day from Space-Track historical elements."""
        from .spacetrack import SpaceTrack

        a = self.by_id[asset_id]
        norad = (self.resolved.get(asset_id).norad_id if self.resolved.get(asset_id) else a.sat.norad_id)
        if not norad:
            raise KeyError(f"{a.name}: NORAD id unknown")
        if not hasattr(self, "_spacetrack"):
            self._spacetrack = SpaceTrack(self.vault, self.data_dir / "history")
        t = self._spacetrack.elements_near(norad, day)
        if t is None:
            raise KeyError(f"no historical elements for {a.name} near {day}")
        prop = self._factory([(t.line1, t.line2)])
        jd0 = datetime_to_jd(datetime(day.year, day.month, day.day, tzinfo=timezone.utc))
        gj = ground_track_geojson(prop, 0, jd0 + 0.5, 720, 720, 30)
        gj["properties"] = {"elements_epoch": t.epoch.isoformat(), "source": "space-track gp_history"}
        return gj

    # ------------------------------------------------------------ saved AOIs
    def _aoi_file(self) -> Path:
        return self.data_dir / "aois.json"

    def list_aois(self) -> list[dict]:
        import json
        f = self._aoi_file()
        return json.loads(f.read_text()) if f.exists() else []

    def save_aoi(self, name: str, geometry: dict) -> dict:
        import json
        import uuid
        if geometry.get("type") not in ("Point", "Polygon"):
            raise ValueError("AOI must be a GeoJSON Point or Polygon")
        aois = self.list_aois()
        rec = {"id": uuid.uuid4().hex[:10], "name": name[:120], "geometry": geometry,
               "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        aois.append(rec)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._aoi_file().write_text(json.dumps(aois, indent=1))
        return rec

    def delete_aoi(self, aoi_id: str) -> bool:
        import json
        aois = self.list_aois()
        keep = [a for a in aois if a["id"] != aoi_id]
        self._aoi_file().write_text(json.dumps(keep, indent=1))
        return len(keep) != len(aois)

    @staticmethod
    def passes_csv(result: dict) -> str:
        cols = ["category", "name", "mission", "mode", "method", "t_tca", "t_aos", "t_los", "duration_s",
                "max_elevation_deg", "min_range_km", "cross_track_km", "side", "direction", "incidence_deg",
                "sun_elevation_deg", "usable", "marginal", "tasking", "reason", "resolution_m", "access_class",
                "elements_epoch"]
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for rows in result["groups"].values():
            for r in rows:
                w.writerow(r)
        return buf.getvalue()

    def meta(self) -> dict:
        return {
            "missions": len(self.missions), "assets": len(self.assets),
            "tracked": len(self._row), "unresolved": self.unresolved,
            "gnss_transmitters": len(self.gnss_store.tles), "specular": self._specular is not None,
            "elements": {
                "source": self.store.source, "url": self.store.url, "count": len(self.store.tles),
                "fetched_at": self.store.fetched_at.isoformat() if self.store.fetched_at else None,
                "last_error": self.store.last_error,
            },
            "categories": CATEGORY_LABELS,
        }
