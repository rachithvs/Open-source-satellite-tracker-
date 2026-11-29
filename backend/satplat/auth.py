"""Turn stored credentials into request headers (with token caching) and test them.

Endpoint details are taken from provider documentation; verify on first use:
- Earthdata user tokens: https://urs.earthdata.nasa.gov/api/users/tokens|token (Basic auth)
- CDSE OAuth (Keycloak, public client "cdse-public")
- EUMETSAT: client-credentials token at https://api.eumetsat.int/token
- Planetary Computer: SAS signing at https://planetarycomputer.microsoft.com/api/sas/v1/sign
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Optional

import requests

from .vault import Vault, _jwt_exp

CDSE_TOKEN_URL = "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token"
EDL = "https://urs.earthdata.nasa.gov"
EUMETSAT_TOKEN_URL = "https://api.eumetsat.int/token"
PC_SIGN_URL = "https://planetarycomputer.microsoft.com/api/sas/v1/sign"
UA = {"User-Agent": "eo-sat-platform/0.3"}

# hosts whose downloads need each provider's credentials
HOST_PROVIDER = {
    "earthdata.nasa.gov": "earthdata", "asf.alaska.edu": "earthdata", "nsidc.org": "earthdata",
    "podaac": "earthdata", "lpdaac": "earthdata", "gesdisc": "earthdata", "laadsweb": "earthdata",
    "ornldaac": "earthdata", "ghrc": "earthdata", "obdaac": "earthdata", "oceandata.sci.gsfc.nasa.gov": "earthdata",
    "dataspace.copernicus.eu": "cdse", "eumetsat.int": "eumetsat", "nrsc.gov.in": "bhoonidhi",
    "planetarycomputer.microsoft.com": "planetary", "blob.core.windows.net": "planetary", "usgs.gov": "usgs",
}


class AuthError(RuntimeError):
    pass


class AuthManager:
    def __init__(self, vault: Vault, session: Optional[requests.Session] = None):
        self.vault = vault
        self.http = session or requests.Session()
        self._cache: dict[tuple[str, str], tuple[str, float]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def provider_for_url(url: str) -> Optional[str]:
        host = url.split("/")[2] if "://" in url else url
        for frag, prov in HOST_PROVIDER.items():
            if frag in host:
                return prov
        return None

    def headers(self, provider: Optional[str], user: str = "local") -> dict[str, str]:
        if not provider or provider == "planetary":
            return {}
        sec = self.vault.get(provider, user)
        if not sec:
            raise AuthError(f"no {provider} credentials saved; add them under API keys")
        if provider == "earthdata":
            return {"Authorization": f"Bearer {sec.get('token') or self._edl_token(sec)}"}
        if provider == "cdse":
            return {"Authorization": f"Bearer {self._cached(user, 'cdse', lambda: self._cdse_token(sec))}"}
        if provider == "eumetsat":
            return {"Authorization": f"Bearer {self._cached(user, 'eumetsat', lambda: self._eumetsat_token(sec))}"}
        if provider == "bhoonidhi":
            return {"Authorization": f"Bearer {sec['access_token']}"}
        if provider == "usgs":
            return {"X-Auth-Token": sec["token"]}
        return {}

    def _cached(self, user: str, key: str, fetch) -> str:
        with self._lock:
            tok = self._cache.get((user, key))
            if tok and tok[1] - 60 > time.time():
                return tok[0]
        value, ttl = fetch()
        with self._lock:
            self._cache[(user, key)] = (value, time.time() + ttl)
        return value

    def _cdse_token(self, sec) -> tuple[str, float]:
        r = self.http.post(CDSE_TOKEN_URL, data={"client_id": "cdse-public", "grant_type": "password",
                                                 "username": sec["username"], "password": sec["password"]},
                           headers=UA, timeout=30)
        if r.status_code != 200:
            raise AuthError(f"CDSE login failed ({r.status_code}): {r.text[:200]}")
        j = r.json()
        return j["access_token"], float(j.get("expires_in", 600))

    def _eumetsat_token(self, sec) -> tuple[str, float]:
        r = self.http.post(EUMETSAT_TOKEN_URL, data={"grant_type": "client_credentials"},
                           auth=(sec["consumer_key"], sec["consumer_secret"]), headers=UA, timeout=30)
        if r.status_code != 200:
            raise AuthError(f"EUMETSAT token request failed ({r.status_code}): {r.text[:200]}")
        j = r.json()
        return j["access_token"], float(j.get("expires_in", 3600))

    def _edl_token(self, sec) -> str:
        if not (sec.get("username") and sec.get("password")):
            raise AuthError("Earthdata needs a user token, or username and password to create one")
        auth = (sec["username"], sec["password"])
        r = self.http.get(f"{EDL}/api/users/tokens", auth=auth, headers=UA, timeout=30)
        if r.status_code == 200 and r.json():
            return r.json()[0]["access_token"]
        r = self.http.post(f"{EDL}/api/users/token", auth=auth, headers=UA, timeout=30)
        if r.status_code != 200:
            raise AuthError(f"Earthdata token creation failed ({r.status_code}): {r.text[:200]}")
        return r.json()["access_token"]

    def sign_planetary(self, href: str) -> str:
        if "blob.core.windows.net" not in href:
            return href
        sec = self.vault.get("planetary") or {}
        hdr = {**UA, **({"Ocp-Apim-Subscription-Key": sec["subscription_key"]} if sec.get("subscription_key") else {})}
        r = self.http.get(PC_SIGN_URL, params={"href": href}, headers=hdr, timeout=30)
        r.raise_for_status()
        return r.json()["href"]

    def test(self, provider: str, user: str = "local") -> tuple[bool, str]:
        """Validate credentials with the cheapest call each provider allows; result is stored."""
        exp: Optional[datetime] = None
        try:
            sec = self.vault.get(provider, user)
            if sec is None and provider != "planetary":
                return False, "not configured"
            if provider == "earthdata":
                tok = (sec or {}).get("token")
                if tok:
                    exp = _jwt_exp(tok)
                    if exp is None:
                        raise AuthError("token is not a valid Earthdata JWT")
                    if exp < datetime.now(timezone.utc):
                        raise AuthError(f"token expired on {exp:%Y-%m-%d}; generate a new one")
                    msg = f"token valid until {exp:%Y-%m-%d}"
                else:
                    self._edl_token(sec)
                    msg = "logged in and obtained a user token"
            elif provider == "cdse":
                self._cache.pop((user, "cdse"), None)
                self.headers("cdse", user)
                msg = "login OK"
            elif provider == "eumetsat":
                self._cache.pop((user, "eumetsat"), None)
                self.headers("eumetsat", user)
                msg = "token OK"
            elif provider == "spacetrack":
                r = self.http.post("https://www.space-track.org/ajaxauth/login",
                                   data={"identity": sec["identity"], "password": sec["password"]}, headers=UA, timeout=30)
                if r.status_code != 200 or "Failed" in r.text:
                    raise AuthError(f"login failed ({r.status_code})")
                msg = "login OK"
            elif provider == "bhoonidhi":
                exp = _jwt_exp(sec["access_token"])
                msg = f"token saved{f'; expires {exp:%Y-%m-%d}' if exp else ''} (validated on first use)"
            elif provider == "planetary":
                msg = "anonymous signing available" if not sec else "subscription key saved"
            else:
                msg = "saved (validated on first use)"
            ok = True
        except Exception as exc:
            ok, msg = False, str(exc)
        if self.vault.get(provider, user) is not None:
            self.vault.record_test(provider, ok, msg, user, exp)
        return ok, msg
