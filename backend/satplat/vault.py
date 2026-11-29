"""Encrypted credential vault (envelope encryption, AES-256-GCM).

Each secret is encrypted with its own random data key (DEK); the DEK is wrapped by a master key
that never touches the vault file. Master key source, in order:
  1. SATPLAT_MASTER_KEY  (base64 of 32 bytes; recommended for servers / containers)
  2. <data_dir>/master.key (generated on first use, permissions 0600; fine for a personal machine)

The API never returns secrets: callers get provider, hint (last 4 chars), status and expiry only.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

b64e = lambda b: base64.b64encode(b).decode()  # noqa: E731
b64d = lambda s: base64.b64decode(s)  # noqa: E731


@dataclass(frozen=True)
class ProviderSpec:
    key: str
    label: str
    fields: tuple[str, ...]
    help_url: str
    note: str = ""
    optional: tuple[str, ...] = field(default_factory=tuple)


PROVIDERS: dict[str, ProviderSpec] = {p.key: p for p in [
    ProviderSpec("earthdata", "NASA Earthdata Login", ("token",),
                 "https://urs.earthdata.nasa.gov/documentation/for_users/user_token",
                 "User token (preferred). Covers CMR downloads, all DAACs, ASF and Harmony.",
                 optional=("username", "password")),
    ProviderSpec("cdse", "Copernicus Data Space Ecosystem", ("username", "password"),
                 "https://dataspace.copernicus.eu",
                 "Exchanged for short-lived OAuth tokens. Quota is per account."),
    ProviderSpec("bhoonidhi", "ISRO Bhoonidhi", ("access_token",), "https://bhoonidhi.nrsc.gov.in/bhoonidhi-api/",
                 "API access is granted on request (bhoonidhi@nrsc.gov.in). Paste the token from their login API.",
                 optional=("username",)),
    ProviderSpec("eumetsat", "EUMETSAT Data Store", ("consumer_key", "consumer_secret"),
                 "https://api.eumetsat.int/api-key/", "Consumer key and secret from your EUMETSAT API key page."),
    ProviderSpec("usgs", "USGS M2M", ("username", "token"), "https://m2m.cr.usgs.gov",
                 "Application token from your ERS profile (M2M access must be requested)."),
    ProviderSpec("spacetrack", "Space-Track.org", ("identity", "password"), "https://www.space-track.org/auth/createAccount",
                 "Used server-side only, for historical orbital elements."),
    ProviderSpec("planetary", "Microsoft Planetary Computer", (), "https://planetarycomputer.microsoft.com",
                 "Optional subscription key; anonymous signing works without one.", optional=("subscription_key",)),
]}


def _jwt_exp(token: str) -> Optional[datetime]:
    """Expiry of a JWT (Earthdata and CDSE tokens are JWTs); None if not a JWT."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        exp = json.loads(base64.urlsafe_b64decode(payload)).get("exp")
        return datetime.fromtimestamp(exp, tz=timezone.utc) if exp else None
    except Exception:
        return None


class Vault:
    def __init__(self, path: Path, master_key: bytes):
        if len(master_key) != 32:
            raise ValueError("master key must be 32 bytes")
        self.path = Path(path)
        self._master = AESGCM(master_key)
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, data_dir: Path) -> "Vault":
        data_dir = Path(data_dir)
        env = os.getenv("SATPLAT_MASTER_KEY")
        if env:
            key = b64d(env)
        else:
            kf = data_dir / "master.key"
            if kf.exists():
                key = b64d(kf.read_text().strip())
            else:
                data_dir.mkdir(parents=True, exist_ok=True)
                key = secrets.token_bytes(32)
                fd = os.open(kf, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as fh:
                    fh.write(b64e(key))
        return cls(data_dir / "vault.json", key)

    # ------------------------------------------------------------ storage
    def _load(self) -> dict:
        return json.loads(self.path.read_text()) if self.path.exists() else {}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=1)
        os.replace(tmp, self.path)

    # ------------------------------------------------------------ public
    def put(self, provider: str, secret: dict[str, str], user: str = "local") -> dict:
        spec = PROVIDERS.get(provider)
        if spec is None:
            raise KeyError(f"unknown provider {provider}")
        missing = [f for f in spec.fields if not secret.get(f)]
        if missing:
            raise ValueError(f"missing fields for {provider}: {', '.join(missing)}")
        allowed = set(spec.fields) | set(spec.optional)
        clean = {k: str(v) for k, v in secret.items() if k in allowed and v}
        dek = secrets.token_bytes(32)
        n1, n2 = secrets.token_bytes(12), secrets.token_bytes(12)
        aad = f"{user}:{provider}".encode()
        blob = AESGCM(dek).encrypt(n1, json.dumps(clean).encode(), aad)
        wrapped = self._master.encrypt(n2, dek, aad)
        main = next((clean[f] for f in spec.fields), "") or next(iter(clean.values()), "")
        exp = None
        for v in clean.values():
            exp = exp or _jwt_exp(v)
        rec = {
            "kind": "+".join(sorted(clean)), "ciphertext": b64e(blob), "nonce": b64e(n1),
            "wrapped_dek": b64e(wrapped), "dek_nonce": b64e(n2), "hint": main[-4:] if len(main) >= 8 else "",
            "expires_at": exp.isoformat() if exp else None,
            "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "last_test_ok": None, "last_test_msg": None, "last_tested_at": None,
        }
        with self._lock:
            data = self._load()
            data.setdefault(user, {})[provider] = rec
            self._save(data)
        return self._public(provider, rec)

    def get(self, provider: str, user: str = "local") -> Optional[dict[str, str]]:
        """Decrypted secret, for server-side use only. Never return this from the API."""
        rec = self._load().get(user, {}).get(provider)
        if not rec:
            return None
        aad = f"{user}:{provider}".encode()
        dek = self._master.decrypt(b64d(rec["dek_nonce"]), b64d(rec["wrapped_dek"]), aad)
        return json.loads(AESGCM(dek).decrypt(b64d(rec["nonce"]), b64d(rec["ciphertext"]), aad))

    def delete(self, provider: str, user: str = "local") -> bool:
        with self._lock:
            data = self._load()
            existed = data.get(user, {}).pop(provider, None) is not None
            self._save(data)
        return existed

    def record_test(self, provider: str, ok: bool, msg: str, user: str = "local",
                    expires_at: Optional[datetime] = None) -> None:
        with self._lock:
            data = self._load()
            rec = data.get(user, {}).get(provider)
            if rec:
                rec.update(last_test_ok=ok, last_test_msg=msg[:300],
                           last_tested_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
                if expires_at:
                    rec["expires_at"] = expires_at.isoformat()
                self._save(data)

    def list(self, user: str = "local") -> list[dict]:
        recs = self._load().get(user, {})
        out = []
        for key, spec in PROVIDERS.items():
            rec = recs.get(key)
            item = {"provider": key, "label": spec.label, "fields": list(spec.fields), "optional": list(spec.optional),
                    "help_url": spec.help_url, "note": spec.note, "configured": rec is not None}
            if rec:
                item.update(self._public(key, rec))
            out.append(item)
        return out

    @staticmethod
    def _public(provider: str, rec: dict) -> dict:
        exp = rec.get("expires_at")
        days_left = None
        if exp:
            days_left = round((datetime.fromisoformat(exp) - datetime.now(timezone.utc)).total_seconds() / 86400, 1)
        return {"provider": provider, "configured": True, "hint": rec["hint"], "kind": rec["kind"],
                "expires_at": exp, "days_left": days_left, "expiring_soon": days_left is not None and days_left < 7,
                "saved_at": rec["saved_at"], "last_test_ok": rec["last_test_ok"], "last_test_msg": rec["last_test_msg"],
                "last_tested_at": rec["last_tested_at"]}
