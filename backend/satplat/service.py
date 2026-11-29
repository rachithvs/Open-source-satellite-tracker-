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
from .elements import ElementStore, TLE, staleness_days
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
        self._factory = propagator_factory
        self._lock = threading.Lock()
        self.resolved: dict[str, TLE] = {}
        self.unresolved: list[str] = []
        self._prop: Optional[Propagator] = None
        self._row: dict[str, int] = {}
        self.store.load_cache()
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
        if changed:
            self._rebuild()
        return changed

    def _rebuild(self) -> None:
        resolved, missing = self.store.resolve(self.assets)
        ids = [a for a in resolved if staleness_days(resolved[a]) <= STALE_EXCLUDE_DAYS]
        prop = self._factory([(resolved[a].line1, resolved[a].line2) for a in ids]) if ids else None
        with self._lock:
            self.resolved, self.unresolved = resolved, missing
            self._prop, self._row = prop, {a: i for i, a in enumerate(ids)}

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
    def passes(self, lat: float, lon: float, start: Optional[datetime] = None, days: float = 7,
               categories: Optional[list[str]] = None, asset_ids: Optional[list[str]] = None,
               all_modes: bool = False, min_elevation_deg: float = 0, sun_min_deg: float = 10,
               usable_only: bool = False, include_tasking: bool = True, footprints: bool = True,
               nadir_tolerance_km: Optional[float] = None) -> dict:
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("lat must be in [-90, 90] and lon in [-180, 180]")
        days = min(max(days, 1 / 24), MAX_WINDOW_DAYS)
        start = start or datetime.now(timezone.utc)
        cats = set(categories or CATEGORIES)
        with self._lock:
            prop, rows = self._prop, dict(self._row)
        chosen = [a for a in self.assets if a.category in cats and (not asset_ids or a.id in asset_ids)]
        warnings = []
        ids, modes, idx = [], [], []
        for a in chosen:
            if a.id not in rows:
                warnings.append(f"{a.name}: no current orbital elements; not predicted")
                continue
            t = self.resolved[a.id]
            age = staleness_days(t, start)
            if age > STALE_WARN_DAYS:
                warnings.append(f"{a.name}: elements are {age:.1f} days old; predictions less certain")
            if a.mission.status == "ending":
                warnings.append(f"{a.mission.name}: mission is ending; check status before planning")
            for m in (a.modes if all_modes else [a.default_mode]):
                ids.append(a.id)
                modes.append(m)
                idx.append(rows[a.id])
        q = PassQuery(lat=lat, lon=lon, jd_start=datetime_to_jd(start), days=days,
                      min_elevation_deg=min_elevation_deg, sun_min_deg=sun_min_deg,
                      usable_only=usable_only, include_tasking=include_tasking, footprints=footprints,
                      nadir_tolerance_km=nadir_tolerance_km)
        t0 = time.perf_counter()
        events = find_events(prop, ids, modes, q, sat_index=idx) if (prop and ids) else []
        elapsed = time.perf_counter() - t0
        groups: dict[str, list[dict]] = {c: [] for c in CATEGORIES if c in cats}
        for e in events:
            a = self.by_id[e.asset_id]
            row = {**e.to_dict(), "name": a.name, "mission": a.mission.name, "agency": a.mission.agency,
                   "category": a.category, "resolution_m": next((m.resolution_m for m in a.modes if m.name == e.mode), None),
                   "access_class": a.mission.data.access_class,
                   "elements_epoch": self.resolved[a.id].epoch.isoformat()}
            groups[a.category].append(row)
        return {
            "query": {"lat": lat, "lon": lon, "start": start.isoformat(), "end": (start + timedelta(days=days)).isoformat(),
                      "days": days, "categories": sorted(cats), "min_elevation_deg": min_elevation_deg,
                      "nadir_tolerance_km": nadir_tolerance_km},
            "computed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "compute_seconds": round(elapsed, 2),
            "elements_source": self.store.source,
            "category_labels": CATEGORY_LABELS,
            "groups": groups,
            "count": len(events),
            "overlaps": overlaps(events),
            "warnings": sorted(set(warnings)),
        }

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
            "elements": {
                "source": self.store.source, "url": self.store.url, "count": len(self.store.tles),
                "fetched_at": self.store.fetched_at.isoformat() if self.store.fetched_at else None,
                "last_error": self.store.last_error,
            },
            "categories": CATEGORY_LABELS,
        }
