"""AOI clipping of cloud-optimised rasters: read only the tiles that cover the AOI via HTTP range requests.

Optional dependency: `pip install -e ".[clip]"` (rasterio). Without it the API reports that clipping
is unavailable and full-file downloads still work.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional


def available() -> bool:
    try:
        import rasterio  # noqa: F401
        return True
    except ImportError:
        return False


def clip_to_aoi(href: str, geometry: dict, out_path: Path, headers: Optional[dict] = None,
                fmt: str = "tif", bands: Optional[list[int]] = None, max_px: int = 4096) -> Path:
    """Write the AOI window of a remote raster as GeoTIFF (analysis) or PNG (8-bit preview)."""
    import numpy as np
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.features import geometry_window
    from rasterio.warp import transform_geom

    env = {"GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.tiff,.TIF,.jp2,.nc,.h5",
           "GDAL_HTTP_MULTIRANGE": "YES", "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES", "VSI_CACHE": "TRUE"}
    if headers:
        env["GDAL_HTTP_HEADERS"] = "\r\n".join(f"{k}: {v}" for k, v in headers.items())
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    src_path = href if href.startswith("/vsi") else "/vsicurl/" + href
    with rasterio.Env(**env), rasterio.open(src_path) as src:
        geom = transform_geom("EPSG:4326", src.crs, geometry) if src.crs else geometry
        win = geometry_window(src, [geom], pad_x=1, pad_y=1).intersection(rasterio.windows.Window(0, 0, src.width, src.height))
        idx = bands or list(range(1, min(src.count, 3 if fmt == "png" else src.count) + 1))
        scale = max(1.0, max(win.width, win.height) / max_px)
        shape = (len(idx), max(1, int(win.height / scale)), max(1, int(win.width / scale)))
        data = src.read(idx, window=win, out_shape=shape, resampling=Resampling.bilinear)
        transform = src.window_transform(win) * rasterio.Affine.scale(win.width / shape[2], win.height / shape[1])
        if fmt == "png":
            from PIL import Image

            valid = data[np.isfinite(data)]
            lo, hi = (np.percentile(valid, [2, 98]) if valid.size else (0, 1))
            img = np.clip((data - lo) / max(hi - lo, 1e-9) * 255, 0, 255).astype("uint8")
            img = np.moveaxis(img, 0, -1)
            Image.fromarray(img[..., 0] if img.shape[-1] == 1 else img[..., :3]).save(out_path)
        else:
            profile = {**src.profile, "driver": "GTiff", "height": shape[1], "width": shape[2], "count": len(idx),
                       "transform": transform, "compress": "deflate", "tiled": True, "blockxsize": 256, "blockysize": 256}
            with rasterio.open(out_path, "w", **profile) as dst:
                dst.write(data)
    return out_path
