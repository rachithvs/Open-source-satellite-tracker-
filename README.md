# EO Satellite Planner

Open-source Earth-observation satellite tracker and observation planner. Given any point on Earth,
it shows which satellites can observe it, when, with what sensor, and where to get the data.

**Status: Phases 0–2 built** (foundation, 3D tracker, pass predictor). Phase 3 (data discovery,
API-key vault, fast downloads) is next. See the design doc for the full roadmap.

## Quick start (local)

```bash
cd backend
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

python -m satplat.cli ingest        # download current orbital elements from CelesTrak (needs internet)
python -m satplat.cli resolve       # which catalogue satellites matched elements
python -m satplat.cli passes --lat 12.9716 --lon 77.5946 --days 7 \
    --categories sar,optical,hyperspectral,gnss_r,altimetry

uvicorn satplat.main:app --reload   # then open http://localhost:8000
```

Or with Docker: `docker compose up --build` and open http://localhost:8000.
`docker compose --profile full up` also starts PostGIS and Redis (used from Phase 3).

## What it does now

- **3D globe (CesiumJS)**: live positions for ~50 EO satellites in 8 categories, colour-coded;
  past and future ground tracks; 3D orbit path; multi-select (Shift-click); search; base maps
  (Natural Earth, Esri World Imagery, OpenStreetMap); time controls (1x, 60x, 600x, any time on the timeline).
- **Satellite pages**: orbit (from current elements), instruments and modes, resolution, swath,
  incidence range, day/night capability, data portals and access class, acquisition-plan links.
- **Pass predictor**: click the globe or search a place, choose 24 h / 3 / 7 / 15 days or a custom
  range and any mix of categories. Results are grouped by category with a timeline, next-pass cards,
  overlapping windows, sorting, footprints on the globe and CSV/JSON export.
  Each result is a real *observation* test, not just "above the horizon":
  - optical / multispectral: point inside the swath, and the sun high enough (configurable)
  - SAR: point between near and far range on the look side (incidence angle reported)
  - altimetry / lidar: point within a tolerance of the nadir track (configurable, default 10 km)
  - SWOT: inside either KaRIn swath, outside the nadir gap
  - agile satellites (EnMAP, PRISMA, LISS-IV): "possible if tasked" within max off-nadir angle
  - GNSS-R: approximate envelope where specular points fall (true specular solution: Phase 4)
  - geostationary: continuous coverage if the satellite is above the horizon
  AOS, LOS, duration, max elevation, closest range, ascending/descending and swath-edge flags are included.

## Layout

```
backend/satplat/        Python package
  catalogue.py          YAML catalogue -> validated models -> observing assets
  elements.py           CelesTrak download (polite, cached), TLE parsing, catalogue matching
  orbit/astro.py        time, frames, geodesy, sun position, side-looking geometry
  orbit/propagator.py   SGP4 (production) and circular-orbit (tests/previews) propagators
  orbit/passes.py       pass + footprint engine
  service.py            all platform logic, framework-free
  main.py               FastAPI app (/api/v1) + static web client
  cli.py                ingest / resolve / passes
backend/tests/          pytest suite
catalogue/missions/     mission YAML (add missions here; see catalogue/README.md)
web/                    CesiumJS client; pass-engine.js is a browser port of the pass engine
db/schema.sql           PostGIS schema for Phase 3+
preview/                single-file preview builder (illustrative orbits / pasted TLEs)
```

## API (v1)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/satellites?category=sar,optical&q=` | catalogue list |
| GET | `/api/v1/satellites/{id}` | details, current elements, provenance |
| GET | `/api/v1/satellites/{id}/groundtrack` | GeoJSON ground track (split at the antimeridian) |
| GET | `/api/v1/elements/bundle` | all current TLEs for client-side animation |
| POST | `/api/v1/passes?format=json\|csv` | opportunities for a point (body: lat, lon, start, days, categories, ...) |
| GET | `/api/v1/geocode?q=` | place search via Nominatim (cached, 1 req/s) |
| GET | `/api/v1/meta/sources` | element source, fetch time, unmatched satellites |

Interactive docs at `/api/v1/docs` once running.

## Accuracy and honesty notes

- Orbits: SGP4 from CelesTrak GP elements, refreshed at most every 2 h. Expect ~1 km error at epoch,
  growing a few km per day; results warn when elements are > 3 days old and drop them after 14.
- Sensor geometry in the catalogue is **approximate and marked `verified: false`** until each value is
  checked against the agency source. Verify before relying on swath edges or incidence limits.
- A geometric opportunity means the satellite *can* see the point, not that it *will* acquire.
  Sentinel-1/2 publish acquisition plans; ingesting those is planned so plans outrank geometry.
- CYGNSS is scheduled to end in December 2026.

## Tests

```bash
cd backend && pytest
```
The suite checks GMST against Vallado's worked example, geodetic round trips, sun position,
side-looking geometry, antimeridian splitting, pass detection on synthetic orbits (overhead pass,
SAR near-range gap and look side, week-long counts, overlaps, nadir tolerance), catalogue loading,
TLE parsing/checksums, name/NORAD matching, and the service layer end to end.
