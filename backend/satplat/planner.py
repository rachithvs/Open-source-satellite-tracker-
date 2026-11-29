"""Mission planner: rank missions for an AOI, period and application requirements.

Score (0-100) = revisit fit 40 + resolution fit 25 + category priority 15 + weather fit 10 + data access 10,
then x0.6 for missions that only see the AOI if tasked (unless the application accepts tasking).
Every score comes with plain-language reasons so the ranking can be checked, not just trusted.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml

ALL_WEATHER_CATS = {"sar", "microwave", "gnss_r", "altimetry"}
ACCESS_SCORE = {"open": 10, "open_registration": 8, "restricted": 3, "commercial": 2}


def load_presets(path: Path) -> dict:
    return yaml.safe_load(Path(path).read_text())


def resolve_requirements(presets: dict, application: str, overrides: dict) -> dict:
    base = dict(presets.get(application) or presets["custom"])
    base.update({k: v for k, v in overrides.items() if v is not None})
    base["application"] = application
    return base


def _ts(iso: str) -> float:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def rank(missions: dict[str, dict], events_by_mission: dict[str, list[dict]], req: dict,
         start_ts: float, end_ts: float) -> list[dict]:
    """missions: id -> {name, agency, category, resolution_m, day_night, access_class, tasking, portals}
    events_by_mission: id -> usable events (dicts with t_tca, aoi_coverage, ...)."""
    cats: list[str] = req["categories"]
    days = max((end_ts - start_ts) / 86400, 1e-6)
    out = []
    for mid, m in missions.items():
        if m["category"] not in cats:
            continue
        evs = sorted(events_by_mission.get(mid, []), key=lambda e: e["t_tca"])
        reasons: list[str] = []
        times = [_ts(e["t_tca"]) for e in evs]
        if times:
            edges = [start_ts] + times + [end_ts]
            gaps = [(b - a) / 86400 for a, b in zip(edges, edges[1:])]
            mean_gap, max_gap = days / len(times), max(gaps)
        else:
            mean_gap = max_gap = None
        need = float(req["revisit_days"])
        if not times:
            s_rev = 0.0
            reasons.append("no usable opportunity in the period")
        else:
            s_rev = 40 * min(1.0, need / max(mean_gap, 1e-6))
            reasons.append(f"{len(times)} opportunities, one every {mean_gap:.1f} days on average "
                           f"({'meets' if mean_gap <= need else 'slower than'} the {need:g}-day need; longest gap {max_gap:.1f} days)")
        res, max_res = m.get("resolution_m"), float(req["max_resolution_m"])
        if res:
            s_res = 25.0 if res <= max_res else 25 * (max_res / res) ** 0.5
            reasons.append(f"{res:g} m resolution ({'within' if res <= max_res else 'coarser than'} {max_res:g} m)")
        else:
            s_res = 10.0
        s_cat = 15 * (1 - cats.index(m["category"]) / max(len(cats), 1))
        if req.get("all_weather"):
            aw = m["category"] in ALL_WEATHER_CATS and m.get("day_night") == "day_night"
            s_w = 10.0 if aw else 3.0
            reasons.append("works through cloud and at night" if aw else "needs clear daytime skies")
        else:
            s_w = 10.0
        s_acc = ACCESS_SCORE.get(m.get("access_class", "open"), 5)
        reasons.append({"open": "open data", "open_registration": "free with registration",
                        "restricted": "restricted access", "commercial": "commercial licence"}.get(m.get("access_class"), ""))
        score = s_rev + s_res + s_cat + s_w + s_acc
        if m.get("tasking") and not req.get("tasking_ok"):
            score *= 0.6
            reasons.append("acquires only on request (tasking)")
        cov = [e.get("aoi_coverage") for e in evs if e.get("aoi_coverage") is not None]
        out.append({
            "mission_id": mid, **{k: m.get(k) for k in ("name", "agency", "category", "resolution_m", "access_class", "portals")},
            "score": round(score, 1), "opportunities": len(times),
            "mean_revisit_days": round(mean_gap, 2) if mean_gap else None,
            "max_gap_days": round(max_gap, 2) if max_gap else None,
            "next": evs[0]["t_tca"] if evs else None,
            "mean_aoi_coverage": round(sum(cov) / len(cov), 2) if cov else None,
            "reasons": [r for r in reasons if r],
            "parts": {"revisit": round(s_rev, 1), "resolution": round(s_res, 1), "category": round(s_cat, 1),
                      "weather": round(s_w, 1), "access": s_acc},
        })
    out.sort(key=lambda r: -r["score"])
    return out


def combined_revisit(events: list[dict], start_ts: float, end_ts: float) -> Optional[dict]:
    """Revisit statistics when the top missions are used together."""
    t = sorted(_ts(e["t_tca"]) for e in events)
    if not t:
        return None
    edges = [start_ts] + t + [end_ts]
    gaps = sorted((b - a) / 86400 for a, b in zip(edges, edges[1:]))
    return {"opportunities": len(t), "mean_gap_days": round((end_ts - start_ts) / 86400 / len(t), 2),
            "median_gap_days": round(gaps[len(gaps) // 2], 2), "max_gap_days": round(gaps[-1], 2)}
