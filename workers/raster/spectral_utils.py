"""
workers/raster/spectral_utils.py
Shared, no-training spectral-index building blocks used by several raster
models (Environment Segmentation, Vegetation Coverage & Gaps, ...):
- Per-image Otsu thresholding (adapts to each image's own histogram instead
  of a fixed cutoff).
- Tile-based NDVI/NDWI (NIR available) or ExG (RGB-only) computation, with
  the RGBA/empty-band-4 guard already fought for in Environment Segmentation.
- Sieve + vectorize: turns a per-pixel class raster into discrete polygons,
  merging away single/few-pixel noise first.
"""

import numpy as np

TILE_SIZE = 512


def otsu_threshold(values: np.ndarray, bins: int = 256) -> float:
    """Picks the threshold that maximizes between-class variance, i.e. the
    split that best separates the image's own histogram into two modes —
    adapts per-image instead of relying on one fixed cutoff for every image."""
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return 0.0
    lo, hi = float(finite.min()), float(finite.max())
    if hi <= lo:
        return lo
    hist, edges = np.histogram(finite, bins=bins, range=(lo, hi))
    hist = hist.astype(np.float64)
    total = hist.sum()
    if total == 0:
        return (lo + hi) / 2

    bin_centers = (edges[:-1] + edges[1:]) / 2
    weight_bg = np.cumsum(hist)
    weight_fg = total - weight_bg
    sum_all = np.sum(hist * bin_centers)
    sum_bg = np.cumsum(hist * bin_centers)

    with np.errstate(divide="ignore", invalid="ignore"):
        mean_bg = np.where(weight_bg > 0, sum_bg / weight_bg, 0)
        mean_fg = np.where(weight_fg > 0, (sum_all - sum_bg) / weight_fg, 0)
        between_var = weight_bg * weight_fg * (mean_bg - mean_fg) ** 2

    best_idx = int(np.nanargmax(between_var))
    return float(bin_centers[best_idx])


def compute_vegetation_index(src, update_job_fn=None) -> dict:
    """Tile-by-tile NDVI/NDWI (if real NIR is present) or ExG (RGB-only),
    plus the per-pixel area (m²) needed to turn pixel counts into hectares —
    handling both projected (meters) and geographic (degrees) CRSes.

    Returns a dict: veg_index, water_index (or None), use_nir, width,
    height, transform, crs, pixel_area_m2, meter_per_deg_lon/lat (or None
    for a projected CRS, where they're not needed)."""
    import math
    import rasterio
    from rasterio.enums import ColorInterp

    def _log(msg):
        if update_job_fn:
            update_job_fn(msg)

    num_bands = src.count
    width     = src.width
    height    = src.height
    transform = src.transform
    crs       = src.crs
    pixel_x   = abs(transform.a)
    pixel_y   = abs(transform.e)

    # A 4th band isn't necessarily NIR — plain RGB photos are commonly
    # exported as RGBA, where band 4 is a transparency mask (constant 255)
    # rather than spectral data, and some rasters carry an unused
    # constant/empty 4th band with no alpha tag at all. Only treat it as
    # NIR if it's neither flagged as alpha nor empty (cheap check via a
    # low-res overview read — no full-band load needed).
    def _band4_has_data() -> bool:
        sample = src.read(4, out_shape=(min(512, height), min(512, width)))
        return bool(sample.max() > sample.min())

    use_nir = num_bands >= 4 and src.colorinterp[3] != ColorInterp.alpha and _band4_has_data()
    _log(f"Image: {width}x{height}px, {num_bands} bands — using {'NDVI/NDWI (NIR)' if use_nir else 'ExG (RGB)'}")

    if crs and crs.is_geographic:
        center_lat = src.bounds.bottom + (src.bounds.top - src.bounds.bottom) / 2
        meter_per_deg_lat = 111320.0
        meter_per_deg_lon = 111320.0 * math.cos(math.radians(center_lat))
        pixel_area_m2 = pixel_x * meter_per_deg_lon * pixel_y * meter_per_deg_lat
    else:
        meter_per_deg_lat = meter_per_deg_lon = None
        pixel_area_m2 = pixel_x * pixel_y

    _log("Computing spectral indices tile by tile...")
    veg_index   = np.zeros((height, width), dtype=np.float32)
    water_index = np.zeros((height, width), dtype=np.float32) if use_nir else None

    for row_off in range(0, height, TILE_SIZE):
        row_end = min(row_off + TILE_SIZE, height)
        h = row_end - row_off
        for col_off in range(0, width, TILE_SIZE):
            col_end = min(col_off + TILE_SIZE, width)
            w = col_end - col_off
            window = rasterio.windows.Window(col_off, row_off, w, h)

            if use_nir:
                r   = src.read(1, window=window).astype(np.float32)
                g   = src.read(2, window=window).astype(np.float32)
                nir = src.read(4, window=window).astype(np.float32)
                denom_ndvi = nir + r
                denom_ndvi[denom_ndvi == 0] = 1e-6
                veg_index[row_off:row_end, col_off:col_end] = (nir - r) / denom_ndvi

                denom_ndwi = g + nir
                denom_ndwi[denom_ndwi == 0] = 1e-6
                water_index[row_off:row_end, col_off:col_end] = (g - nir) / denom_ndwi
            else:
                r = src.read(1, window=window).astype(np.float32)
                g = src.read(2, window=window).astype(np.float32)
                b = src.read(3, window=window).astype(np.float32)
                if src.dtypes[0] == 'uint8':
                    r, g, b = r / 255.0, g / 255.0, b / 255.0
                elif src.dtypes[0] == 'uint16':
                    r, g, b = r / 65535.0, g / 65535.0, b / 65535.0
                veg_index[row_off:row_end, col_off:col_end] = 2 * g - r - b

    return {
        "veg_index": veg_index, "water_index": water_index, "use_nir": use_nir,
        "width": width, "height": height, "transform": transform, "crs": crs,
        "pixel_area_m2": pixel_area_m2,
        "meter_per_deg_lon": meter_per_deg_lon, "meter_per_deg_lat": meter_per_deg_lat,
    }


def sieve_and_vectorize(
    class_map: np.ndarray,
    class_names: dict,
    transform,
    crs,
    pixel_area_m2: float,
    meter_per_deg_lon: float | None,
    meter_per_deg_lat: float | None,
    min_patch_area_m2: float,
    extra_properties: dict | None = None,
) -> list:
    """Merges away noise-sized patches (sieve), then vectorizes the cleaned
    class raster into discrete polygons — one Feature per connected patch,
    tagged with its class name and area. Returns a list of GeoJSON Features."""
    from rasterio.features import sieve, shapes
    from shapely.geometry import shape as shapely_shape, mapping

    min_patch_px = max(4, int(round(min_patch_area_m2 / pixel_area_m2))) if pixel_area_m2 > 0 else 4
    cleaned = sieve(class_map, size=min_patch_px, connectivity=8)

    def _polygon_area_ha(poly) -> float:
        if crs and crs.is_geographic:
            return round(poly.area * meter_per_deg_lon * meter_per_deg_lat / 10000, 4)
        return round(poly.area / 10000, 4)

    features = []
    for geom, value in shapes(cleaned, transform=transform):
        code = int(value)
        name = class_names.get(code)
        if not name:
            continue
        poly = shapely_shape(geom)
        props = {"class": name, "area_ha": _polygon_area_ha(poly)}
        if extra_properties:
            props.update(extra_properties)
        features.append({"type": "Feature", "geometry": mapping(poly), "properties": props})

    return features, cleaned
