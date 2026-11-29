# Open-source satellite tracker (EO Satellite Planner)

Given any place on Earth, find which Earth-observation satellites can observe it, when, with what sensor,
and where to get the data. Then download it.

Built for researchers planning projects across SAR, optical, hyperspectral, GNSS-R, altimetry,
atmospheric and microwave missions from NASA, ESA, ISRO, NOAA, JAXA, EUMETSAT, USGS and commercial operators.

## Features

| Area | What you get |
|---|---|
| **3D tracker** | CesiumJS globe, live positions for ~60 EO satellites in 8 colour-coded categories (plus commercial constellations), past/future ground tracks, 3D orbit paths, multi-select, place search, time controls |
| **Pass predictor** | For a point or a drawn area: 24 h to 31 days, any mix of categories. Each result tests what the sensor can actually image (swath, SAR near/far range and look side, nadir altimetry tolerance, SWOT twin swaths, agile tasking, GNSS-R specular points, geostationary). Shows AOS/LOS, max elevation, incidence, ascending/descending, area coverage, timeline, overlaps, CSV/JSON export |
| **Batch** | Up to 500 points from CSV/GeoJSON in one run |
| **Acquisition plans** | Load ESA Sentinel-1/2 KML plans; planned acquisitions replace geometric guesses |
| **Mission planner** | 11 application presets (flood, agriculture, soil moisture, glacier/snow, GLOF, reservoir, oceanography, inland water, forest, disaster, urban) or custom requirements; missions ranked 0-100 with the reasons shown |
| **Analytics** | Revisit statistics (mean/median/longest gap) per mission and category; coverage heatmap for a region |
| **Data discovery** | One search across NASA CMR (all DAACs incl. ASF), Copernicus Data Space, Planetary Computer and ISRO Bhoonidhi, with previews, cloud cover, size and access requirements |
| **Downloads** | Your own API keys, encrypted on your server (AES-256-GCM). Parallel, segmented, resumable downloads within each provider's limits, live progress, checksum checks, aria2/wget/Python manifests, AOI clipping of cloud-optimised GeoTIFFs |
| **GNSS-R** | True specular-point tracks from GPS elements, not just the receiver's ground track |
| **History** | Past ground tracks from Space-Track historical elements |

## Quick start

```bash
git clone https://github.com/rachithvs/Open-source-satellite-tracker-.git
cd Open-source-satellite-tracker-/backend
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"            # add ",clip" for AOI clipping (installs rasterio)

python -m satplat.cli ingest       # current orbital elements (CelesTrak, with automatic fallbacks)
python -m satplat.cli fetch-web-assets   # optional: local CesiumJS + satellite.js (no CDN needed)
python -m satplat.cli resolve      # which catalogue satellites matched
uvicorn satplat.main:app --reload  # open http://localhost:8000
```

Then: click Earth (or search a place) and open **Passes**, **Planner** or **Analytics**; add keys under **Keys**
and use **Data** to search and download.

Docker: `docker compose up --build`. `docker compose --profile full up` also starts PostGIS and Redis.

### Command line

```bash
python -m satplat.cli passes --lat 12.9716 --lon 77.5946 --days 7 --categories sar,optical,hyperspectral,gnss_r,altimetry
python -m satplat.cli plans path/or/https/url/to/S1_plan.kml
python -m satplat.cli collections --provider cdse --match sentinel-3
python -m satplat.cli keys --test earthdata
python -m satplat.cli validate --warnings
```

## Troubleshooting: orbits or web libraries won't download

Some networks cannot reach CelesTrak. `ingest` then falls back automatically, in this order:
CelesTrak → celestrak.com → **Space-Track** → SatNOGS DB → **TLE API** (tle.ivanstanojevic.me, per satellite).

```bash
python -m satplat.cli check-network      # which orbit, data and CDN hosts are reachable
python -m satplat.cli ingest             # prints which source was used and what failed
```

- **Best fallback: a free Space-Track account** (https://www.space-track.org/auth/createAccount). Then either set
  `SPACETRACK_IDENTITY` and `SPACETRACK_PASSWORD` in the environment, or save the key in the app's **Keys** tab,
  and run `ingest` again. Space-Track is the original source of CelesTrak's data.
- **Manual import:** download any TLE file in a browser (for example CelesTrak's active list) and run
  `python -m satplat.cli import-tle file.tle`, or use **Keys → Orbital elements → Import TLE file**.
- **Proxy:** set `HTTPS_PROXY` / `HTTP_PROXY`; every request honours them.
- Choose sources explicitly with `SATPLAT_ELEMENT_SOURCES=spacetrack,tleapi`.
- **Web libraries without a CDN:** `python -m satplat.cli fetch-web-assets` downloads CesiumJS and satellite.js from
  the npm registry into `web/vendor/`. The page uses local copies when present, otherwise the jsDelivr CDN.

## Security

- **Run it on your own machine, or set `SATPLAT_API_TOKEN`** before exposing it to a network. The token protects keys,
  downloads, plan uploads and saved areas.
- Set `SATPLAT_MASTER_KEY` (base64 of 32 random bytes) on servers. Otherwise a key file is created in `data/` with
  owner-only permissions. Keys are never returned by the API or written to logs.
- `data/` is git-ignored. Never commit `vault.json` or `master.key`.

## API (v1)

Interactive docs: `http://localhost:8000/api/v1/docs`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/satellites`, `/satellites/{id}` | catalogue, details, current elements |
| GET | `/satellites/{id}/groundtrack`, `/specular`, `/history?day=` | tracks, GNSS-R specular tracks, past tracks |
| GET | `/elements/bundle` | current TLEs for client-side animation |
| POST | `/passes` (`?format=csv`) | opportunities for a point or `geometry` polygon |
| POST | `/passes/batch` | many points |
| POST | `/planner/rank`; GET `/planner/presets` | mission planner |
| POST | `/analytics/revisit`, `/analytics/coverage` | revisit statistics, coverage grid |
| GET/POST | `/plans` | acquisition plans |
| POST | `/discover`; GET `/discover/sources`, `/discover/collections` | data search |
| GET/PUT/DELETE | `/keys/{provider}`; POST `/keys/{provider}/test` | API-key vault |
| POST/GET | `/downloads`, `/downloads/{id}`, `/downloads/{id}/events`, `/cancel`, `/resume` | downloads |
| POST | `/downloads/manifest?format=aria2\|wget\|python`, `/images/clip` | manifests, AOI clips |
| GET/POST/DELETE | `/aois` | saved areas |

## Accuracy notes (please read)

- Orbits: SGP4 from CelesTrak elements, refreshed at most every 2 h. Expect ~1 km error at epoch, growing a few
  km per day. Results warn about elements older than 3 days and drop those older than 14 days.
- **Catalogue specs are approximate (`verified: false`) until checked against agency sources.** Run
  `python -m satplat.cli validate --warnings` to see what still needs verifying. Some NORAD IDs and data-collection
  ids are best guesses; `resolve` and `collections` show what matches.
- A geometric opportunity means the satellite *can* see the target, not that it *will* acquire. Load acquisition
  plans where they exist.
- CYGNSS is scheduled to end in December 2026.
- Provider endpoints (CDSE OAuth, EUMETSAT tokens, Bhoonidhi API) follow their documentation but were not tested
  live during development; report problems as issues.

## Development

```bash
cd backend && pytest -q                       # offline test suite
for f in ../web/*.js; do node --check "$f"; done
python ../preview/build_preview.py            # single-file preview page (illustrative orbits)
```

Layout: `backend/satplat/` (service, orbit engine, discovery, downloads, planner, analytics),
`catalogue/` (missions, data sources, planner presets), `web/` (CesiumJS client), `db/schema.sql`
(PostGIS schema for multi-user deployments), `preview/`. See `CONTRIBUTING.md`.

## Licence

Code: Apache-2.0. Mission catalogue: CC BY 4.0. See `LICENSE`.
