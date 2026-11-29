"""Time scales, reference frames, geodesy and sun position (vectorised with numpy).

Accuracy notes
- TEME -> ECEF uses GMST (IAU-82) only; polar motion and UT1-UTC are ignored. The resulting
  error (< ~30 m) is far below TLE/SGP4 error (~1 km at epoch).
- Sun position uses the Astronomical Almanac low-precision formula (~0.01 deg), ample for
  day/night decisions.
"""
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np

# WGS-84
WGS84_A = 6378.137  # km
WGS84_F = 1 / 298.257223563
WGS84_E2 = WGS84_F * (2 - WGS84_F)
R_MEAN = 6371.0088  # km, mean Earth radius for great-circle work

JD_UNIX_EPOCH = 2440587.5


# ---------------------------------------------------------------- time
def datetime_to_jd(dt: datetime) -> float:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return JD_UNIX_EPOCH + dt.timestamp() / 86400.0


def jd_to_datetime(jd: float) -> datetime:
    return datetime.fromtimestamp((jd - JD_UNIX_EPOCH) * 86400.0, tz=timezone.utc)


def split_jd(jd: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Split a Julian date into whole and fractional parts (as sgp4 expects) to keep precision."""
    jd = np.asarray(jd, dtype=float)
    whole = np.floor(jd)
    return whole, jd - whole


def gmst_rad(jd_ut1: np.ndarray) -> np.ndarray:
    """Greenwich mean sidereal time, IAU-82 (Vallado eq. 3-47)."""
    t = (np.asarray(jd_ut1, dtype=float) - 2451545.0) / 36525.0
    sec = (
        67310.54841
        + (876600.0 * 3600.0 + 8640184.812866) * t
        + 0.093104 * t**2
        - 6.2e-6 * t**3
    )
    return np.deg2rad(np.mod(sec, 86400.0) / 240.0)


# ---------------------------------------------------------------- frames
def teme_to_ecef(r_teme: np.ndarray, jd: np.ndarray) -> np.ndarray:
    """Rotate TEME position vectors (..., 3) about z by GMST. jd broadcasts over leading dims."""
    g = gmst_rad(jd)
    c, s = np.cos(g), np.sin(g)
    x, y, z = r_teme[..., 0], r_teme[..., 1], r_teme[..., 2]
    return np.stack([c * x + s * y, -s * x + c * y, z], axis=-1)


def ecef_to_geodetic(r: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """ECEF (km) -> geodetic latitude, longitude (deg) and height (km), WGS-84, iterative."""
    x, y, z = r[..., 0], r[..., 1], r[..., 2]
    lon = np.arctan2(y, x)
    p = np.hypot(x, y)
    lat = np.arctan2(z, p * (1 - WGS84_E2))
    for _ in range(5):
        sl = np.sin(lat)
        n = WGS84_A / np.sqrt(1 - WGS84_E2 * sl**2)
        h = p / np.maximum(np.cos(lat), 1e-12) - n
        lat = np.arctan2(z, p * (1 - WGS84_E2 * n / (n + h)))
    sl = np.sin(lat)
    n = WGS84_A / np.sqrt(1 - WGS84_E2 * sl**2)
    h = p / np.maximum(np.cos(lat), 1e-12) - n
    return np.rad2deg(lat), np.rad2deg(lon), h


def geodetic_to_ecef(lat_deg, lon_deg, h_km=0.0) -> np.ndarray:
    lat, lon = np.deg2rad(lat_deg), np.deg2rad(lon_deg)
    n = WGS84_A / np.sqrt(1 - WGS84_E2 * np.sin(lat) ** 2)
    return np.stack(
        [
            (n + h_km) * np.cos(lat) * np.cos(lon),
            (n + h_km) * np.cos(lat) * np.sin(lon),
            (n * (1 - WGS84_E2) + h_km) * np.sin(lat),
        ],
        axis=-1,
    )


def look_angles(r_sat_ecef: np.ndarray, lat_deg: float, lon_deg: float, h_km: float = 0.0):
    """Elevation (deg), azimuth (deg) and slant range (km) of satellites seen from an observer."""
    obs = geodetic_to_ecef(lat_deg, lon_deg, h_km)
    d = r_sat_ecef - obs
    lat, lon = np.deg2rad(lat_deg), np.deg2rad(lon_deg)
    sl, cl, so, co = np.sin(lat), np.cos(lat), np.sin(lon), np.cos(lon)
    e = -so * d[..., 0] + co * d[..., 1]
    n = -sl * co * d[..., 0] - sl * so * d[..., 1] + cl * d[..., 2]
    u = cl * co * d[..., 0] + cl * so * d[..., 1] + sl * d[..., 2]
    rng = np.sqrt(e**2 + n**2 + u**2)
    el = np.rad2deg(np.arcsin(np.clip(u / rng, -1, 1)))
    az = np.mod(np.rad2deg(np.arctan2(e, n)), 360.0)
    return el, az, rng


# ---------------------------------------------------------------- sun
def sun_elevation_deg(jd: np.ndarray, lat_deg: float, lon_deg: float) -> np.ndarray:
    """Solar elevation at a ground point (Astronomical Almanac low-precision formula)."""
    n = np.asarray(jd, dtype=float) - 2451545.0
    L = np.deg2rad(np.mod(280.460 + 0.9856474 * n, 360.0))
    g = np.deg2rad(np.mod(357.528 + 0.9856003 * n, 360.0))
    lam = L + np.deg2rad(1.915) * np.sin(g) + np.deg2rad(0.020) * np.sin(2 * g)
    eps = np.deg2rad(23.439 - 0.0000004 * n)
    ra = np.arctan2(np.cos(eps) * np.sin(lam), np.cos(lam))
    dec = np.arcsin(np.sin(eps) * np.sin(lam))
    ha = gmst_rad(jd) + np.deg2rad(lon_deg) - ra
    lat = np.deg2rad(lat_deg)
    s = np.sin(lat) * np.sin(dec) + np.cos(lat) * np.cos(dec) * np.cos(ha)
    return np.rad2deg(np.arcsin(np.clip(s, -1, 1)))


# ---------------------------------------------------------------- great-circle geodesy (sphere)
def haversine_km(lat1, lon1, lat2, lon2) -> np.ndarray:
    p1, p2 = np.deg2rad(lat1), np.deg2rad(lat2)
    dp, dl = p2 - p1, np.deg2rad(np.asarray(lon2) - np.asarray(lon1))
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * R_MEAN * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def bearing_deg(lat1, lon1, lat2, lon2) -> np.ndarray:
    p1, p2 = np.deg2rad(lat1), np.deg2rad(lat2)
    dl = np.deg2rad(np.asarray(lon2) - np.asarray(lon1))
    y = np.sin(dl) * np.cos(p2)
    x = np.cos(p1) * np.sin(p2) - np.sin(p1) * np.cos(p2) * np.cos(dl)
    return np.mod(np.rad2deg(np.arctan2(y, x)), 360.0)


def destination(lat, lon, bearing, dist_km):
    """Point reached travelling dist_km from (lat, lon) on an initial bearing. Returns (lat, lon)."""
    p1, l1 = np.deg2rad(lat), np.deg2rad(lon)
    b, d = np.deg2rad(bearing), np.asarray(dist_km) / R_MEAN
    p2 = np.arcsin(np.sin(p1) * np.cos(d) + np.cos(p1) * np.sin(d) * np.cos(b))
    l2 = l1 + np.arctan2(np.sin(b) * np.sin(d) * np.cos(p1), np.cos(d) - np.sin(p1) * np.sin(p2))
    return np.rad2deg(p2), (np.rad2deg(l2) + 540.0) % 360.0 - 180.0


# ---------------------------------------------------------------- side-looking geometry
def ground_range_for_incidence(inc_deg: float, alt_km: float) -> float:
    """Ground distance from nadir to the point seen at a given local incidence angle."""
    th = np.deg2rad(inc_deg)
    alpha = np.arcsin(R_MEAN * np.sin(th) / (R_MEAN + alt_km))  # off-nadir angle
    return float(R_MEAN * (th - alpha))


def ground_range_for_off_nadir(off_nadir_deg: float, alt_km: float) -> float:
    a = np.deg2rad(off_nadir_deg)
    s = (R_MEAN + alt_km) / R_MEAN * np.sin(a)
    if s >= 1:  # beyond the horizon
        return float(R_MEAN * np.arccos(R_MEAN / (R_MEAN + alt_km)))
    th = np.arcsin(s)
    return float(R_MEAN * (th - a))


def incidence_for_ground_range(ground_km: float, alt_km: float) -> float:
    """Local incidence angle (deg) at a point ground_km from nadir."""
    gam = ground_km / R_MEAN
    rs = R_MEAN + alt_km
    rho = np.sqrt(R_MEAN**2 + rs**2 - 2 * R_MEAN * rs * np.cos(gam))
    alpha = np.arcsin(np.clip(R_MEAN * np.sin(gam) / rho, -1, 1))
    return float(np.rad2deg(alpha + gam))
