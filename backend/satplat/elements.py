"""Orbital elements: fetch from CelesTrak (politely), cache on disk, resolve catalogue satellites.

CelesTrak refreshes GP data about every 2 hours and may answer HTTP 403 to repeat downloads of
unchanged data, so we never fetch more often than `min_age_hours` and always keep the last good file.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .catalogue import Asset

log = logging.getLogger(__name__)

CELESTRAK_ACTIVE = "https://celestrak.org/NORAD/elements/gp.php?GROUP=active&FORMAT=tle"
CELESTRAK_GPS = "https://celestrak.org/NORAD/elements/gp.php?GROUP=gps-ops&FORMAT=tle"
USER_AGENT = "eo-sat-platform/0.2 (open-source EO satellite planner)"


@dataclass
class TLE:
    name: str
    line1: str
    line2: str

    @property
    def norad_id(self) -> int:
        return int(self.line1[2:7].replace(" ", "0")) if self.line1[2:7].strip().isdigit() else _alpha5(self.line1[2:7])

    @property
    def epoch(self) -> datetime:
        yy = int(self.line1[18:20])
        day = float(self.line1[20:32])
        year = 2000 + yy if yy < 57 else 1900 + yy
        return datetime(year, 1, 1, tzinfo=timezone.utc) + timedelta(days=day - 1)


def _alpha5(s: str) -> int:
    """Alpha-5 catalogue numbers (A0000 = 100000)."""
    s = s.strip()
    letters = "ABCDEFGHJKLMNPQRSTUVWXYZ"  # I and O are skipped
    return (letters.index(s[0]) + 10) * 10000 + int(s[1:])


def tle_checksum_ok(line: str) -> bool:
    if len(line) < 69 or not line[68].isdigit():
        return False
    total = sum(int(c) if c.isdigit() else (1 if c == "-" else 0) for c in line[:68])
    return total % 10 == int(line[68])


def parse_tle_text(text: str) -> list[TLE]:
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    out: list[TLE] = []
    i = 0
    while i < len(lines):
        if lines[i].startswith("1 ") and i + 1 < len(lines) and lines[i + 1].startswith("2 "):
            name, l1, l2 = f"SAT {lines[i][2:7].strip()}", lines[i], lines[i + 1]
            i += 2
        elif i + 2 < len(lines) and lines[i + 1].startswith("1 ") and lines[i + 2].startswith("2 "):
            name = lines[i].strip()
            name = name[2:] if name.startswith("0 ") else name  # Space-Track 3LE prefix
            l1, l2 = lines[i + 1], lines[i + 2]
            i += 3
        else:
            i += 1
            continue
        if tle_checksum_ok(l1) and tle_checksum_ok(l2):
            out.append(TLE(name, l1, l2))
        else:
            log.warning("TLE checksum failed for %s", name)
    return out


def norm(name: str) -> str:
    return re.sub(r"[\s\-_()]+", "", name.upper())


@dataclass
class ElementStore:
    cache_dir: Path
    url: str = CELESTRAK_ACTIVE
    min_age_hours: float = 2.0
    name: str = "active"
    tles: dict[int, TLE] = field(default_factory=dict)
    fetched_at: datetime | None = None
    source: str = "none"
    last_error: str | None = None

    @property
    def cache_file(self) -> Path:
        return self.cache_dir / f"celestrak_{self.name}.tle"

    @property
    def meta_file(self) -> Path:
        return self.cache_dir / f"celestrak_{self.name}.json"

    def load_cache(self) -> None:
        if self.cache_file.exists():
            src = "cache"
            if self.meta_file.exists():
                meta = json.loads(self.meta_file.read_text())
                self.fetched_at = datetime.fromisoformat(meta["fetched_at"])
                src = f"{meta.get('source', 'celestrak')} (cache)"
            self._ingest(self.cache_file.read_text(), src)
        self.load_extra()
        if not self.tles:
            self.source = "none"
        elif not self.cache_file.exists():
            self.source = "manual import"

    def refresh(self, force: bool = False, wanted=None, creds_provider=None, http=None) -> bool:
        """Fetch elements if the cache is older than min_age_hours, trying each source in
        element_sources.source_order() until the catalogue is covered. Returns True if updated."""
        if not force and self.fetched_at and datetime.now(timezone.utc) - self.fetched_at < timedelta(hours=self.min_age_hours):
            return False
        import requests

        from . import element_sources as es

        http = http or requests.Session()
        group = "active" if self.name == "active" else self.name
        merged: dict[int, TLE] = {}
        used, errors = [], []
        for src in es.source_order():
            try:
                if src == "celestrak":
                    text = es.celestrak(http, group)
                elif src == "celestrak-com":
                    text = es.celestrak(http, group, "celestrak.com")
                elif src == "spacetrack":
                    creds = None
                    if creds_provider:
                        try:
                            creds = creds_provider()
                        except Exception:
                            creds = None
                    text = es.spacetrack(http, group, creds or es.spacetrack_creds_from_env())
                elif src == "satnogs":
                    text = es.satnogs(http, group)
                elif src == "tleapi":
                    text = es.tleapi(http, group, wanted, set(merged), {norm(t.name) for t in merged.values()}, norm)
                else:
                    raise ValueError(f"unknown source {src}")
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if src.startswith("celestrak") and status == 403 and self.tles:
                    self.last_error = "CelesTrak 403: data unchanged since last download; keeping cache"
                    return False
                errors.append(f"{src}: {type(exc).__name__}: {str(exc)[:160]}")
                log.info("element source %s failed: %s", src, exc)
                continue
            parsed = parse_tle_text(text)
            for t in parsed:
                old = merged.get(t.norad_id)
                if old is None or t.epoch > old.epoch:
                    merged[t.norad_id] = t
            used.append(f"{src}({len(parsed)})")
            if self._covers(merged, wanted, src):
                break
        if not merged:
            self.last_error = "no element source reachable: " + "; ".join(errors)
            log.warning(self.last_error)
            return False
        text = "".join(f"{t.name}\n{t.line1}\n{t.line2}\n" for t in merged.values())
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.cache_file.write_text(text)
        self.fetched_at = datetime.now(timezone.utc)
        source = "+".join(used)
        self.meta_file.write_text(json.dumps({"fetched_at": self.fetched_at.isoformat(), "source": source, "errors": errors}))
        self._ingest(text, source)
        self.load_extra()
        self.last_error = "; ".join(errors) or None
        return True

    @staticmethod
    def _covers(merged: dict, wanted, src: str) -> bool:
        """Stop trying sources once everything the catalogue needs is present."""
        if wanted is None:
            return src in ("celestrak", "celestrak-com", "spacetrack")
        names = {norm(t.name) for t in merged.values()}
        if any(i and i not in merged for i in wanted.norad_ids):
            return False
        if any(norm(n) not in names for n in wanted.names):
            # name-only satellites may legitimately be absent (not launched yet); bulk sources are complete
            return src in ("celestrak", "celestrak-com", "spacetrack")
        return True

    def load_extra(self) -> None:
        extra = self.cache_dir / ("extra.tle" if self.name == "active" else f"extra_{self.name}.tle")  # manual / offline
        if extra.exists():
            for t in parse_tle_text(extra.read_text()):
                old = self.tles.get(t.norad_id)
                if old is None or t.epoch >= old.epoch:
                    self.tles[t.norad_id] = t

    def _ingest(self, text: str, source: str) -> None:
        parsed = parse_tle_text(text)
        self.tles = {t.norad_id: t for t in parsed}
        self.source = source
        log.info("loaded %d element sets from %s", len(parsed), source)

    def resolve(self, assets: list[Asset]) -> tuple[dict[str, TLE], list[str]]:
        """Map asset id -> TLE. Returns (resolved, unresolved asset ids)."""
        by_name: dict[str, TLE] = {}
        for t in self.tles.values():
            by_name.setdefault(norm(t.name), t)
        resolved, missing = {}, []
        for a in assets:
            t = self.tles.get(a.sat.norad_id) if a.sat.norad_id else None
            if t is None:
                for pat in a.sat.match:
                    t = by_name.get(norm(pat))
                    if t:
                        break
            if t is None:
                missing.append(a.id)
                continue
            if a.sat.norad_id and a.sat.match and norm(t.name) not in {norm(p) for p in a.sat.match}:
                log.warning("NORAD %s is named %r in CelesTrak; catalogue expects %s", a.sat.norad_id, t.name, a.sat.match)
            resolved[a.id] = t
        return resolved, missing


def staleness_days(t: TLE, now: datetime | None = None) -> float:
    now = now or datetime.now(timezone.utc)
    return (now - t.epoch).total_seconds() / 86400.0


def now_ts() -> float:
    return time.time()
