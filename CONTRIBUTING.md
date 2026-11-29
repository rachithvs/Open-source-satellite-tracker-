# Contributing

Thanks for helping map the world's Earth-observation satellites. The most valuable contributions are
**verified mission specifications** and **new missions**.

## Add or fix a mission (no Python needed)

1. Find the mission in `catalogue/missions/*.yaml`, or add an entry to the file for its category.
   The fields are documented in `catalogue/README.md`; copy a similar mission as a template.
2. Every number you add or change (swath, resolution, incidence range, off-nadir limit) must come from an
   agency or operator source. Put the link in the mission's `website` or in your pull request.
3. When you have checked **all** of a mission's values against the source, set `verified: true` and
   `verified_at: YYYY-MM-DD`. Leave `verified: false` otherwise; the app shows those specs as approximate.
4. If the mission's data can be searched, add it to `catalogue/data_collections.yaml`. Use
   `python -m satplat.cli collections --provider cdse --match <name>` to find real collection ids.
5. Run the checks:
   ```bash
   cd backend
   python -m satplat.cli validate --warnings
   python -m satplat.cli resolve     # after `ingest`: does the satellite match current orbital elements?
   pytest -q
   ```
6. Open a pull request describing your sources.

## Code changes

- Backend: Python 3.11+, FastAPI, numpy. Keep logic in `satplat/service.py` or plain modules, not in route
  handlers, so it stays testable without a web server.
- Pass engine changes must keep `web/pass-engine.js` (browser port) in agreement with
  `satplat/orbit/passes.py`.
- Add a test for every bug fix and feature. Tests must run offline (use `CircularOrbitPropagator`, local
  HTTP servers or fixtures, never live services).
- Never commit credentials, `data/vault.json` or `data/master.key`.

## Accuracy principles

- A geometric opportunity is a *possible* observation, not a confirmed acquisition: label it as such.
- Published acquisition plans outrank geometry.
- Show provenance: element epochs, data sources and verification status stay visible in the UI and API.
