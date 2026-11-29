"""Published acquisition plans (ESA Sentinel-1 / Sentinel-2 KML). Plans outrank geometry: when a plan
covers the target, the geometric guess for that satellite and time is replaced by the planned acquisition.

Get the KML files from the ESA acquisition-plan pages (Sentinel-1 files usually cover ~20 days,
Sentinel-2 ~10-15 days) and drop them in <data>/plans/, upload them in the app, or pass a URL to the CLI.
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .orbit.passes import point_in_polygon

KML_NS = "{http://www.opengis.net/kml/2.2}"


def _t(s: Optional[str]) -> Optional[str]:
    if not s:
        return None
    s = s.strip().replace(" ", "T")
    if not s.endswith("Z") and "+" not in s[10:]:
        s += "Z"
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except ValueError:
        return None


def _sat_from(text: str) -> Optional[str]:
    m = re.search(r"(?:SENTINEL-?|S)([12])([A-D])", text.upper())
    return f"SENTINEL-{m.group(1)}{m.group(2)}" if m else None


def parse_kml(text: str, source: str = "") -> list[dict]:
    """Segments: {satellite, mode, start, end, direction, polygon [[lon, lat]...], bbox, source}."""
    root = ET.fromstring(text.encode() if isinstance(text, str) else text)
    ns = KML_NS if root.tag.startswith(KML_NS) else ""
    default_sat = _sat_from(source)
    out = []
    for pm in root.iter(f"{ns}Placemark"):
        data = {}
        for d in pm.iter(f"{ns}Data"):
            v = d.find(f"{ns}value")
            data[(d.get("name") or "").lower()] = (v.text or "").strip() if v is not None else ""
        for sd in pm.iter(f"{ns}SimpleData"):
            data[(sd.get("name") or "").lower()] = (sd.text or "").strip()
        ts = pm.find(f".//{ns}TimeSpan")
        start = _t(ts.findtext(f"{ns}begin") if ts is not None else None) or _t(data.get("observationtimestart") or data.get("starttime"))
        end = _t(ts.findtext(f"{ns}end") if ts is not None else None) or _t(data.get("observationtimestop") or data.get("stoptime"))
        coords = pm.find(f".//{ns}Polygon//{ns}coordinates")
        if coords is None or not start or not end:
            continue
        ring = []
        for tok in coords.text.split():
            parts = tok.split(",")
            if len(parts) >= 2:
                ring.append([float(parts[0]), float(parts[1])])
        if len(ring) < 3:
            continue
        sat = _sat_from(data.get("satelliteid", "") or data.get("satellite", "") or (pm.findtext(f"{ns}name") or "")) or default_sat
        lons, lats = [p[0] for p in ring], [p[1] for p in ring]
        out.append({
            "satellite": sat, "mode": data.get("mode") or data.get("instrumentmode") or data.get("swath") or "",
            "start": start, "end": end, "direction": (data.get("orbitdirection") or data.get("pass") or "").lower(),
            "polygon": ring, "bbox": [min(lons), min(lats), max(lons), max(lats)], "source": source,
        })
    return out


class PlanStore:
    def __init__(self, data_dir: Path):
        self.dir = Path(data_dir) / "plans"
        self.index = self.dir / "index.json"
        self.segments: list[dict] = json.loads(self.index.read_text()) if self.index.exists() else []
        self._scan()

    def _scan(self):
        """Ingest any KML dropped into the plans folder that is not indexed yet."""
        if not self.dir.exists():
            return
        known = {s["source"] for s in self.segments}
        for f in sorted(self.dir.glob("*.kml")):
            if f.name not in known:
                self.add(f.read_text(errors="replace"), f.name, save_file=False)

    def add(self, kml_text: str, name: str, save_file: bool = True, now: Optional[datetime] = None) -> int:
        segs = parse_kml(kml_text, name)
        self.dir.mkdir(parents=True, exist_ok=True)
        if save_file:
            (self.dir / Path(name).name).write_text(kml_text)
        self.segments = [s for s in self.segments if s["source"] != name] + segs
        cutoff = (now or datetime.now(timezone.utc)).isoformat()[:10]
        self.segments = [s for s in self.segments if s["end"] >= cutoff]  # drop plans that are over
        self.index.write_text(json.dumps(self.segments))
        return len(segs)

    def summary(self) -> dict:
        by = {}
        for s in self.segments:
            k = s["satellite"] or "unknown"
            b = by.setdefault(k, {"segments": 0, "from": s["start"], "to": s["end"]})
            b["segments"] += 1
            b["from"], b["to"] = min(b["from"], s["start"]), max(b["to"], s["end"])
        return {"segments": len(self.segments), "satellites": by, "files": sorted({s["source"] for s in self.segments})}

    def covering(self, lat: float, lon: float, start_iso: str, end_iso: str, ring: Optional[list] = None) -> list[dict]:
        hits = []
        for s in self.segments:
            if s["end"] < start_iso or s["start"] > end_iso:
                continue
            x0, y0, x1, y1 = s["bbox"]
            pts = [(lon, lat)] + ([tuple(p[:2]) for p in ring[:-1]] if ring else [])
            inside = [p for p in pts if x0 <= p[0] <= x1 and y0 <= p[1] <= y1 and point_in_polygon(p[0], p[1], s["polygon"])]
            if inside:
                hits.append({**s, "aoi_coverage": round(len(inside) / len(pts), 2) if ring else None})
        return hits
