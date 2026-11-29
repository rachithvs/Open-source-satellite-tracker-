# Mission catalogue

Each YAML file holds a list of missions. Adding a mission means adding an entry; no code changes.

**Values marked `verified: false` are starting points only — approximate, from memory — and must be checked
against the agency page in `sources` before they are trusted.** Set `verified: true` and `verified_at` when done.

## Satellite matching

Orbital elements come from the CelesTrak `active` group. Each satellite is matched by `norad_id` when given,
otherwise by `match` (list of case-insensitive name patterns; spaces, hyphens and underscores are ignored).
Run `python -m satplat.cli resolve` to see which satellites matched and which did not.

## Footprint models (`modes[].model`)

| model | meaning | fields used |
|---|---|---|
| `swath` | Nadir-centred imager; point is covered when cross-track distance <= swath/2 | `swath_km` |
| `nadir` | Nadir instrument (altimeter, lidar); point within tolerance of the ground track | `swath_km` (acceptance width) |
| `access` | Side-looking (SAR, SWOT): covered between near and far ground range on the look side | `incidence_deg` or `ground_range_km`, `look_side` |
| `tasking` | Agile pointing; *possible if tasked* within max off-nadir angle | `max_off_nadir_deg` |
| `specular` | GNSS-R; approximate envelope where specular points fall (true specular solution: Phase 4) | `swath_km` |
| `geo` | Geostationary; continuous coverage when the satellite is above `min_elevation_deg` | `min_elevation_deg` |
| `none` | Catalogue only (e.g. gravity missions); no per-pass opportunity | |

`day_night`: `day_only` (optical/visible) or `day_night` (SAR, thermal, microwave, lidar).
