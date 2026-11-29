import numpy as np

from satplat.orbit import astro
from satplat.orbit.propagator import CircularOrbit, CircularOrbitPropagator


def orbit_over(lat, lon, jd0, alt=700.0, inc=98.0):
    """Circular orbit whose sub-satellite point is near (lat, lon) at jd0."""
    u0 = np.rad2deg(np.arcsin(np.sin(np.deg2rad(lat)) / np.sin(np.deg2rad(inc))))
    best = None
    for raan in np.arange(0, 360, 0.25):
        for u in (u0, 180 - u0):
            p = CircularOrbitPropagator([CircularOrbit(alt, inc, raan, u, jd0)])
            r, _ = p.position_one(0, np.array([jd0]))
            la, lo, _ = astro.ecef_to_geodetic(astro.teme_to_ecef(r, np.array([jd0])))
            d = float(astro.haversine_km(lat, lon, la[0], lo[0]))
            if best is None or d < best[0]:
                best = (d, raan, u)
    return CircularOrbitPropagator([CircularOrbit(alt, inc, best[1], best[2], jd0)]), best[0]
