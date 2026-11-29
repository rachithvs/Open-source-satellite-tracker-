"""Propagators returning TEME positions (km).

- SGP4Propagator: the real thing, from TLEs, via the `sgp4` package (vectorised SatrecArray).
- CircularOrbitPropagator: analytic circular orbit with J2 nodal regression. Used for tests and
  for illustrative previews when no live elements are available. Never use it for real predictions.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Sequence

import numpy as np

from .astro import split_jd

MU = 398600.4418  # km^3/s^2
J2 = 1.08262668e-3
RE = 6378.137


class Propagator(Protocol):
    def positions(self, jd: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """All satellites at times jd -> (r (n_sat, n_t, 3) km, ok mask (n_sat, n_t))."""

    def position_one(self, idx: int, jd: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """One satellite at times jd -> (r (n_t, 3) km, ok mask (n_t,))."""

    def __len__(self) -> int: ...


class SGP4Propagator:
    def __init__(self, tles: Sequence[tuple[str, str]]):
        from sgp4.api import Satrec, SatrecArray  # imported lazily so tests run without sgp4

        self._sats = [Satrec.twoline2rv(l1, l2) for l1, l2 in tles]
        self._array = SatrecArray(self._sats) if self._sats else None

    def __len__(self) -> int:
        return len(self._sats)

    def positions(self, jd):
        whole, frac = split_jd(jd)
        err, r, _v = self._array.sgp4(whole, frac)
        return r, err == 0

    def position_one(self, idx, jd):
        whole, frac = split_jd(jd)
        err, r, _v = self._sats[idx].sgp4_array(whole, frac)
        return r, err == 0


@dataclass
class CircularOrbit:
    altitude_km: float
    inclination_deg: float
    raan_deg: float
    arg_lat_deg: float  # argument of latitude at epoch
    epoch_jd: float


class CircularOrbitPropagator:
    def __init__(self, orbits: Sequence[CircularOrbit]):
        self.orbits = list(orbits)

    def __len__(self) -> int:
        return len(self.orbits)

    def _one(self, o: CircularOrbit, jd: np.ndarray) -> np.ndarray:
        a = RE + o.altitude_km
        n = np.sqrt(MU / a**3)  # rad/s
        inc = np.deg2rad(o.inclination_deg)
        raan_dot = -1.5 * n * J2 * (RE / a) ** 2 * np.cos(inc)
        dt = (np.asarray(jd, dtype=float) - o.epoch_jd) * 86400.0
        u = np.deg2rad(o.arg_lat_deg) + n * dt
        om = np.deg2rad(o.raan_deg) + raan_dot * dt
        cu, su, co, so, ci, si = np.cos(u), np.sin(u), np.cos(om), np.sin(om), np.cos(inc), np.sin(inc)
        return a * np.stack([co * cu - so * su * ci, so * cu + co * su * ci, su * si], axis=-1)

    def positions(self, jd):
        r = np.stack([self._one(o, jd) for o in self.orbits])
        return r, np.ones(r.shape[:2], dtype=bool)

    def position_one(self, idx, jd):
        r = self._one(self.orbits[idx], jd)
        return r, np.ones(r.shape[0], dtype=bool)
