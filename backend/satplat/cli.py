"""Command line: refresh elements, check catalogue matching, predict passes.

    python -m satplat.cli ingest
    python -m satplat.cli resolve
    python -m satplat.cli passes --lat 12.9716 --lon 77.5946 --days 7 --categories sar,optical,altimetry
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .service import Platform

ROOT = Path(__file__).resolve().parents[2]


def main(argv=None):
    p = argparse.ArgumentParser(prog="satplat")
    p.add_argument("--catalogue", default=ROOT / "catalogue" / "missions", type=Path)
    p.add_argument("--data", default=ROOT / "data", type=Path)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ingest", help="fetch latest elements from CelesTrak (respects the 2 h cadence)")
    sub.add_parser("resolve", help="show which catalogue satellites matched orbital elements")
    pc = sub.add_parser("collections", help="list live STAC collection ids (to fix data_collections.yaml)")
    pc.add_argument("--provider", required=True, choices=["planetary", "cdse", "bhoonidhi"])
    pc.add_argument("--match", default="")
    pk = sub.add_parser("keys", help="list saved API keys (masked) or test one")
    pk.add_argument("--test", default=None, help="provider to test, e.g. earthdata")
    pv = sub.add_parser("validate", help="check the mission catalogue (exit 1 on errors)")
    pv.add_argument("--warnings", action="store_true", help="also print warnings")
    pp = sub.add_parser("plans", help="ingest an acquisition-plan KML (file or https URL) and show loaded plans")
    pp.add_argument("source", nargs="?", help="path or https URL of a Sentinel-1/2 KML")
    ps = sub.add_parser("passes", help="predict observation opportunities for a point")
    ps.add_argument("--lat", type=float, required=True)
    ps.add_argument("--lon", type=float, required=True)
    ps.add_argument("--days", type=float, default=7)
    ps.add_argument("--categories", default="")
    ps.add_argument("--usable-only", action="store_true")
    ps.add_argument("--json", action="store_true")
    a = p.parse_args(argv)

    if a.cmd == "validate":
        import sys
        import yaml
        from .catalogue import load_missions, validate
        dc_path = a.catalogue.parent / "data_collections.yaml"
        issues = validate(load_missions(a.catalogue), yaml.safe_load(dc_path.read_text()) if dc_path.exists() else None)
        errors = [i for i in issues if i[0] == "error"]
        for level, mid, msg in issues:
            if level == "error" or a.warnings:
                print(f"{level.upper():7s} {mid:24s} {msg}")
        print(f"{len(errors)} errors, {len(issues) - len(errors)} warnings")
        sys.exit(1 if errors else 0)
    plat = Platform(a.catalogue, a.data)
    if a.cmd == "ingest":
        print("updated" if plat.refresh_elements(force=True) else f"not updated: {plat.store.last_error}")
        print(f"{len(plat.store.tles)} element sets; {len(plat._row)} catalogue satellites tracked")
    elif a.cmd == "resolve":
        for aid, t in sorted(plat.resolved.items()):
            print(f"OK   {aid:45s} NORAD {t.norad_id:<6} {t.name:24s} epoch {t.epoch:%Y-%m-%d %H:%M}")
        for aid in plat.unresolved:
            print(f"MISS {aid}  (add norad_id or a match name in the catalogue)")
    elif a.cmd == "plans":
        if a.source:
            if a.source.startswith("https://"):
                import requests
                text, name = requests.get(a.source, timeout=120).text, a.source.rsplit("/", 1)[-1]
            else:
                p = Path(a.source)
                text, name = p.read_text(errors="replace"), p.name
            print(f"{plat.plans.add(text, name)} segments added from {name}")
        print(json.dumps(plat.plans.summary(), indent=2))
    elif a.cmd == "collections":
        for c in plat.discovery.stac(a.provider).collections():
            if not a.match or a.match.lower() in (c["id"] + c["title"]).lower():
                print(f"{c['id']:45s} {c['title']}")
    elif a.cmd == "keys":
        if a.test:
            ok, msg = plat.auth.test(a.test)
            print("OK" if ok else "FAILED", msg)
        for k in plat.vault.list():
            state = f"saved ...{k['hint']}" if k["configured"] else "not set"
            exp = f", expires {k['expires_at'][:10]}" if k.get("expires_at") else ""
            print(f"{k['provider']:12s} {state}{exp}")
    elif a.cmd == "passes":
        cats = [c for c in a.categories.split(",") if c] or None
        res = plat.passes(a.lat, a.lon, days=a.days, categories=cats, usable_only=a.usable_only, footprints=False)
        if a.json:
            print(json.dumps(res, indent=2))
            return
        print(f"{res['count']} opportunities, computed in {res['compute_seconds']} s ({res['elements_source']})")
        for w in res["warnings"]:
            print("  !", w)
        for cat, rows in res["groups"].items():
            if not rows:
                continue
            print(f"\n== {res['category_labels'][cat]} ({len(rows)})")
            for r in rows:
                flag = "" if r["usable"] else f"  [{r['reason']}]"
                inc = f" inc {r['incidence_deg']:.0f}" if r["incidence_deg"] else ""
                print(f"  {r['t_tca']}  {r['name']:16s} {r['mode']:10s} {r['direction'][:4]:4s} "
                      f"xtrack {r['cross_track_km']:6.1f} km {r['side']:5s}{inc} el {r['max_elevation_deg']:4.1f}{flag}")


if __name__ == "__main__":
    main()
