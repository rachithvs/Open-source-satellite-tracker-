"""Orbital-element sources with automatic fallback.

CelesTrak is the primary source, but some networks cannot reach it (blocked IP ranges, firewalls,
throttling). The ElementStore tries these in order and merges what it gets:

  celestrak      CelesTrak GP group (celestrak.org)
  celestrak-com  the same data via the legacy celestrak.com host
  spacetrack     Space-Track.org full active catalogue (free account: SPACETRACK_IDENTITY/SPACETRACK_PASSWORD
                 env vars, or the Space-Track key in the app's Keys tab)
  satnogs        SatNOGS DB latest TLEs (no account; partial coverage)
  tleapi         tle.ivanstanojevic.me (NASA-listed TLE API, mirrors CelesTrak daily); used per satellite to
                 fill whatever the bulk sources missed

Override the order with SATPLAT_ELEMENT_SOURCES, e.g. "spacetrack,tleapi". Standard HTTPS_PROXY / HTTP_PROXY
environment variables are honoured by every source.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

import requests

log = logging.getLogger(__name__)
UA = {"User-Agent": "eo-sat-platform/0.6 (+https://github.com/rachithvs/Open-source-satellite-tracker-)"}
TIMEOUT = (10, 90)  # connect, read

CELESTRAK_GROUP = "https://{host}/NORAD/elements/gp.php?GROUP={group}&FORMAT=tle"
SPACETRACK = "https://www.space-track.org"
SATNOGS = "https://db.satnogs.org/api/tle/?format=json"
TLEAPI = "https://tle.ivanstanojevic.me/api/tle"


@dataclass
class Wanted:
    """What the catalogue needs, so per-satellite sources can fill gaps."""
    norad_ids: set
    names: set  # match names (CelesTrak style)
    prefixes: set  # constellation prefixes


def _get(http: requests.Session, url: str, **kw) -> requests.Response:
    r = http.get(url, headers={**UA, **kw.pop("headers", {})}, timeout=TIMEOUT, **kw)
    r.raise_for_status()
    return r


def celestrak(http, group: str, host: str = "celestrak.org") -> str:
    r = _get(http, CELESTRAK_GROUP.format(host=host, group=group))
    if r.text.count("\n") < 10:
        raise ValueError(f"unexpected CelesTrak response: {r.text[:120]!r}")
    return r.text


def _st_login(http, creds: dict) -> None:
    r = http.post(f"{SPACETRACK}/ajaxauth/login", data={"identity": creds["identity"], "password": creds["password"]},
                  headers=UA, timeout=TIMEOUT)
    if r.status_code != 200 or "Failed" in r.text:
        raise PermissionError(f"Space-Track login failed (HTTP {r.status_code})")


def spacetrack(http, group: str, creds: Optional[dict]) -> str:
    if not creds:
        raise PermissionError("no Space-Track credentials (set SPACETRACK_IDENTITY/SPACETRACK_PASSWORD or add the key in the app)")
    _st_login(http, creds)
    if group == "gps-ops":
        q = "/basicspacedata/query/class/gp/OBJECT_NAME/~~NAVSTAR/decay_date/null-val/epoch/%3Enow-10/format/3le"
    else:  # the whole on-orbit catalogue with recent elements (Space-Track's recommended bulk query)
        q = "/basicspacedata/query/class/gp/decay_date/null-val/epoch/%3Enow-10/orderby/norad_cat_id/format/3le"
    r = _get(http, SPACETRACK + q)
    text = r.text
    # Space-Track 3LE names start with "0 "; normalise to CelesTrak style
    return "\n".join(ln[2:] if ln.startswith("0 ") else ln for ln in text.splitlines()) + "\n"


def satnogs(http, group: str) -> str:
    if group != "active":
        raise LookupError("SatNOGS has no GPS group")
    rows = _get(http, SATNOGS).json()
    out = []
    for r in rows:
        name = (r.get("tle0") or "").removeprefix("0 ").strip()
        if r.get("tle1") and r.get("tle2"):
            out += [name or f"SAT {r['tle1'][2:7].strip()}", r["tle1"], r["tle2"]]
    return "\n".join(out) + "\n"


def _tleapi_record(rec: dict) -> list[str]:
    return [rec.get("name", "").strip(), rec["line1"].strip(), rec["line2"].strip()]


def tleapi(http, group: str, wanted: Optional[Wanted], have_ids: set, have_names: set,
           norm: Callable[[str], str], pause: float = 0.2) -> str:
    """Fill gaps one satellite at a time (and by name search for constellations / GPS)."""
    out: list[str] = []
    if group == "gps-ops":
        searches = ["NAVSTAR"]
        ids: Iterable[int] = []
    else:
        if wanted is None:
            raise LookupError("tleapi needs the catalogue's wanted list")
        ids = sorted(i for i in wanted.norad_ids if i and i not in have_ids)
        searches = sorted({n for n in wanted.names if norm(n) not in have_names} | set(wanted.prefixes))
    for i in ids:
        try:
            out += _tleapi_record(_get(http, f"{TLEAPI}/{i}").json())
        except Exception as exc:
            log.info("tleapi %s: %s", i, exc)
        time.sleep(pause)
    for term in searches:
        page = 1
        while page <= 5:
            try:
                j = _get(http, TLEAPI, params={"search": term, "page-size": 100, "page": page}).json()
            except Exception as exc:
                log.info("tleapi search %s: %s", term, exc)
                break
            members = j.get("member") or []
            out += [x for m in members for x in _tleapi_record(m)]
            if len(members) < 100:
                break
            page += 1
            time.sleep(pause)
    if not out:
        raise LookupError("tleapi returned nothing")
    return "\n".join(out) + "\n"


DEFAULT_ORDER = ["celestrak", "celestrak-com", "spacetrack", "satnogs", "tleapi"]


def source_order() -> list[str]:
    env = os.getenv("SATPLAT_ELEMENT_SOURCES")
    return [s.strip() for s in env.split(",") if s.strip()] if env else list(DEFAULT_ORDER)


def spacetrack_creds_from_env() -> Optional[dict]:
    ident, pw = os.getenv("SPACETRACK_IDENTITY"), os.getenv("SPACETRACK_PASSWORD")
    return {"identity": ident, "password": pw} if ident and pw else None
