"""Space-Track.org client for historical orbital elements (gp_history), used for past ground tracks.

Rules respected: login session, <= 30 requests/minute and <= 300/hour, results cached on disk, and raw
element sets are used server-side only (the user agreement restricts redistribution).
"""
from __future__ import annotations

import threading
import time
from collections import deque
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

import requests

from .elements import TLE, parse_tle_text

BASE = "https://www.space-track.org"


class RateLimiter:
    def __init__(self, per_minute=25, per_hour=250):
        self.limits = [(60, per_minute), (3600, per_hour)]
        self.calls: deque[float] = deque()
        self.lock = threading.Lock()

    def wait(self):
        while True:
            with self.lock:
                now = time.time()
                while self.calls and now - self.calls[0] > 3600:
                    self.calls.popleft()
                blocked = 0.0
                for window, limit in self.limits:
                    recent = [c for c in self.calls if now - c < window]
                    if len(recent) >= limit:
                        blocked = max(blocked, window - (now - recent[0]) + 0.1)
                if blocked == 0:
                    self.calls.append(now)
                    return
            time.sleep(min(blocked, 5))


class SpaceTrack:
    def __init__(self, vault, cache_dir: Path, http: Optional[requests.Session] = None):
        self.vault, self.cache = vault, Path(cache_dir)
        self.http = http or requests.Session()
        self.limiter = RateLimiter()
        self._logged_in = False

    def _login(self):
        sec = self.vault.get("spacetrack")
        if not sec:
            raise RuntimeError("Space-Track credentials not saved (API keys tab)")
        self.limiter.wait()
        r = self.http.post(f"{BASE}/ajaxauth/login", data={"identity": sec["identity"], "password": sec["password"]}, timeout=30)
        if r.status_code != 200 or "Failed" in r.text:
            raise RuntimeError(f"Space-Track login failed ({r.status_code})")
        self._logged_in = True

    def elements_near(self, norad_id: int, day: date) -> Optional[TLE]:
        """Element set with epoch closest to the given day (searches +-3 days)."""
        f = self.cache / f"{norad_id}_{day.isoformat()}.tle"
        if f.exists():
            t = parse_tle_text(f.read_text())
            return t[0] if t else None
        if not self._logged_in:
            self._login()
        lo, hi = day - timedelta(days=3), day + timedelta(days=4)
        url = (f"{BASE}/basicspacedata/query/class/gp_history/NORAD_CAT_ID/{norad_id}/EPOCH/{lo}--{hi}"
               f"/orderby/EPOCH asc/format/3le")
        self.limiter.wait()
        r = self.http.get(url, timeout=60)
        if r.status_code == 401:
            self._logged_in = False
            self._login()
            self.limiter.wait()
            r = self.http.get(url, timeout=60)
        r.raise_for_status()
        sets = parse_tle_text(r.text)
        if not sets:
            return None
        target = day.toordinal() + 0.5
        best = min(sets, key=lambda t: abs(t.epoch.toordinal() + t.epoch.hour / 24 - target))
        self.cache.mkdir(parents=True, exist_ok=True)
        f.write_text(f"{best.name}\n{best.line1}\n{best.line2}\n")
        return best
