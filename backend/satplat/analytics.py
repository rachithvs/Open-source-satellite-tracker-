"""Revisit statistics and coverage heatmaps built on the shared pass search."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

import numpy as np


def revisit_stats(events: list[dict], start: datetime, end: datetime, key: str) -> list[dict]:
    """Per group (key = 'mission' or 'category'): count, mean/median/max gap in days, per-day rate.
    Gaps include the waits from the window start to the first opportunity and from the last to the end,
    so mean <= max always holds."""
    groups: dict[str, list[float]] = {}
    for e in events:
        groups.setdefault(e[key], []).append(datetime.fromisoformat(e["t_tca"].replace("Z", "+00:00")).timestamp())
    s, en = start.timestamp(), end.timestamp()
    days = (en - s) / 86400
    out = []
    for g, ts in groups.items():
        ts.sort()
        edges = [s] + ts + [en]
        gaps = np.diff(edges) / 86400
        out.append({key: g, "opportunities": len(ts), "per_day": round(len(ts) / days, 2),
                    "mean_gap_days": round(float(gaps.mean()), 2), "median_gap_days": round(float(np.median(gaps)), 2),
                    "max_gap_days": round(float(gaps.max()), 2)})
    return sorted(out, key=lambda r: r["mean_gap_days"])


def coverage_grid(search, bbox: list[float], cell_deg: float, start: datetime, days: float,
                  max_cells: int = 900) -> dict:
    """Count usable opportunities per grid cell centre. Returns cells as GeoJSON with `count`."""
    w, s, e, n = bbox
    if not (-180 <= w < e <= 180 and -90 <= s < n <= 90):
        raise ValueError("bbox must be west,south,east,north with west<east and south<north")
    nx, ny = int(np.ceil((e - w) / cell_deg)), int(np.ceil((n - s) / cell_deg))
    if nx * ny > max_cells:
        raise ValueError(f"{nx * ny} cells; use a coarser cell size or smaller box (max {max_cells})")
    feats, counts = [], []
    for j in range(ny):
        for i in range(nx):
            x0, y0 = w + i * cell_deg, s + j * cell_deg
            x1, y1 = min(x0 + cell_deg, e), min(y0 + cell_deg, n)
            c = len(search.events((y0 + y1) / 2, (x0 + x1) / 2)) if search else 0
            counts.append(c)
            feats.append({"type": "Feature", "properties": {"count": c},
                          "geometry": {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}})
    return {"type": "FeatureCollection", "features": feats,
            "properties": {"cells": len(feats), "min": min(counts) if counts else 0, "max": max(counts) if counts else 0,
                           "days": days, "start": start.isoformat(), "cell_deg": cell_deg}}
