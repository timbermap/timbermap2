"""
workers/raster/change_detection.py
Change Detection — free-tier model. Compares two images of the same area
(before/after) and reports where vegetation cover meaningfully changed.

- Both rasters are warped onto one shared grid over their overlap extent,
  at the coarser of the two resolutions — comparing pixel-for-pixel only
  makes sense once they line up exactly.
- The signal is the DIFFERENCE in vegetation index (NDVI or ExG) between
  the two dates, not raw pixel differences — robust to the mismatched
  brightness/color balance any two independently-captured images have.
- Dual-threshold (hysteresis-style): a looser Otsu cutoff on |delta| marks
  "potential" change, a stricter one marks "high confidence". Only drawing
  high-confidence changes by default avoids the classic change-detection
  failure mode — shadows, illumination, and seasonal drift flood a
  single-threshold map with false positives.
- Each patch is tagged 'gain' (vegetation increased) or 'loss' (decreased).
"""

import json
import numpy as np
from spectral_utils import otsu_threshold, sieve_and_vectorize

DEFAULT_MIN_PATCH_AREA_M2 = 100.0

CLASS_LOSS_HIGH = 1
CLASS_LOSS_POT  = 2
CLASS_GAIN_HIGH = 3
CLASS_GAIN_POT  = 4

CLASS_NAMES = {
    CLASS_LOSS_HIGH: "loss",
    CLASS_LOSS_POT:  "loss",
    CLASS_GAIN_HIGH: "gain",
    CLASS_GAIN_POT:  "gain",
}
CONFIDENCE_BY_CODE = {
    CLASS_LOSS_HIGH: "high", CLASS_LOSS_POT: "potential",
    CLASS_GAIN_HIGH: "high", CLASS_GAIN_POT: "potential",
}


def _vegetation_index_from_path(path: str) -> dict:
    """Loads a single-window (already-aligned) raster and computes its
    vegetation index in one shot — no tiling needed since alignment already
    downsamples to a shared, comparison-sized grid."""
    import rasterio
    from rasterio.enums import ColorInterp

    with rasterio.open(path) as src:
        num_bands = src.count
        use_nir = False
        if num_bands >= 4:
            band4 = src.read(4)
            use_nir = src.colorinterp[3] != ColorInterp.alpha and bool(band4.max() > band4.min())

        if use_nir:
            r = src.read(1).astype(np.float32)
            nir = src.read(4).astype(np.float32)
            denom = nir + r
            denom[denom == 0] = 1e-6
            veg_index = (nir - r) / denom
        else:
            r = src.read(1).astype(np.float32)
            g = src.read(2).astype(np.float32)
            b = src.read(3).astype(np.float32)
            if src.dtypes[0] == 'uint8':
                r, g, b = r / 255.0, g / 255.0, b / 255.0
            elif src.dtypes[0] == 'uint16':
                r, g, b = r / 65535.0, g / 65535.0, b / 65535.0
            veg_index = 2 * g - r - b

        return {"veg_index": veg_index, "use_nir": use_nir, "transform": src.transform,
                "crs": src.crs, "width": src.width, "height": src.height}


def _align_to_common_grid(path_a: str, path_b: str, tmpdir: str) -> tuple[str, str, dict]:
    """Warps both rasters onto the same grid (shared CRS, resolution, and
    extent = their overlap) so the two vegetation indices are pixel-for-
    pixel comparable. Returns the two aligned paths and the overlap bbox
    (in the working CRS)."""
    import os
    from osgeo import gdal
    gdal.UseExceptions()

    ds_a = gdal.Open(path_a)
    ds_b = gdal.Open(path_b)
    gt_a, gt_b = ds_a.GetGeoTransform(), ds_b.GetGeoTransform()

    def _bounds(ds, gt):
        w, h = ds.RasterXSize, ds.RasterYSize
        x0, y1 = gt[0], gt[3]
        x1, y0 = x0 + w * gt[1], y1 + h * gt[5]
        return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)

    ax0, ay0, ax1, ay1 = _bounds(ds_a, gt_a)
    bx0, by0, bx1, by1 = _bounds(ds_b, gt_b)
    ox0, oy0, ox1, oy1 = max(ax0, bx0), max(ay0, by0), min(ax1, bx1), min(ay1, by1)
    ds_a = ds_b = None

    if ox1 <= ox0 or oy1 <= oy0:
        raise ValueError("The two images don't overlap — nothing to compare.")

    # Coarser (larger) of the two resolutions — comparing at the finer one
    # would fabricate detail the coarser image never had.
    res = max(abs(gt_a[1]), abs(gt_a[5]), abs(gt_b[1]), abs(gt_b[5]))

    aligned_a = os.path.join(tmpdir, "aligned_a.tif")
    aligned_b = os.path.join(tmpdir, "aligned_b.tif")
    warp_opts = dict(
        format="GTiff", outputBounds=[ox0, oy0, ox1, oy1], xRes=res, yRes=res,
        resampleAlg=gdal.GRA_Bilinear,
        creationOptions=["COMPRESS=LZW", "TILED=YES", "BIGTIFF=YES"],
    )
    gdal.Warp(aligned_a, path_a, **warp_opts)
    gdal.Warp(aligned_b, path_b, **warp_opts)

    return aligned_a, aligned_b, {"minx": ox0, "miny": oy0, "maxx": ox1, "maxy": oy1}


def detect_change(
    path_before: str,
    path_after: str,
    geojson_path: str,
    job_id: str,
    tmpdir: str,
    update_job_fn=None,
    min_patch_area_m2: float = DEFAULT_MIN_PATCH_AREA_M2,
) -> dict:
    def _log(msg):
        if update_job_fn:
            update_job_fn(msg)

    _log("Aligning both images to a shared grid...")
    aligned_before, aligned_after, overlap_bbox = _align_to_common_grid(path_before, path_after, tmpdir)

    _log("Computing vegetation index for both dates...")
    idx_before = _vegetation_index_from_path(aligned_before)
    idx_after = _vegetation_index_from_path(aligned_after)

    transform, crs = idx_before["transform"], idx_before["crs"]
    width, height = idx_before["width"], idx_before["height"]

    import math
    if crs and crs.is_geographic:
        center_lat = (overlap_bbox["miny"] + overlap_bbox["maxy"]) / 2
        meter_per_deg_lat = 111320.0
        meter_per_deg_lon = 111320.0 * math.cos(math.radians(center_lat))
        pixel_area_m2 = abs(transform.a) * meter_per_deg_lon * abs(transform.e) * meter_per_deg_lat
    else:
        meter_per_deg_lat = meter_per_deg_lon = None
        pixel_area_m2 = abs(transform.a) * abs(transform.e)

    _log("Computing change signal...")
    delta = idx_after["veg_index"] - idx_before["veg_index"]
    abs_delta = np.abs(delta)

    sample = abs_delta[::4, ::4].ravel()
    potential_threshold = otsu_threshold(sample)
    # Second pass restricted to already-above-threshold values isolates the
    # "clearly changed, not just noisy" tail — the hysteresis high bar.
    above = sample[sample >= potential_threshold]
    high_threshold = otsu_threshold(above) if above.size > 20 else potential_threshold * 1.8

    is_potential = abs_delta >= potential_threshold
    is_high = abs_delta >= high_threshold
    is_loss = delta < 0
    is_gain = delta > 0

    class_map = np.zeros((height, width), dtype=np.uint8)
    class_map[is_potential & is_loss] = CLASS_LOSS_POT
    class_map[is_high & is_loss] = CLASS_LOSS_HIGH
    class_map[is_potential & is_gain] = CLASS_GAIN_POT
    class_map[is_high & is_gain] = CLASS_GAIN_HIGH

    _log("Removing noise-sized patches and vectorizing...")
    features, class_map = sieve_and_vectorize(
        class_map, CLASS_NAMES, transform, crs, pixel_area_m2,
        meter_per_deg_lon, meter_per_deg_lat, min_patch_area_m2,
        extra_properties=None,
    )
    # Tag confidence tier per feature — sieve_and_vectorize only knows the
    # merged class name (loss/gain), not which original code it came from,
    # so recover it from the pixel underneath each polygon's representative point.
    from rasterio.features import geometry_mask
    for feat in features:
        from shapely.geometry import shape as _shp
        poly = _shp(feat["geometry"])
        pt = poly.representative_point()
        col = int((pt.x - transform.c) / transform.a)
        row = int((pt.y - transform.f) / transform.e)
        code = int(class_map[max(0, min(height - 1, row)), max(0, min(width - 1, col))])
        feat["properties"]["confidence"] = CONFIDENCE_BY_CODE.get(code, "potential")

    with open(geojson_path, "w") as f:
        json.dump({"type": "FeatureCollection", "features": features}, f)

    _log("Computing stats...")
    high_px = int(is_high.sum())
    potential_px = int(is_potential.sum())
    loss_px = int((is_potential & is_loss).sum())
    gain_px = int((is_potential & is_gain).sum())
    total_pixels = width * height

    stats = {
        "total_area_ha": round(total_pixels * pixel_area_m2 / 10000, 2),
        "changed_pct": round(potential_px / total_pixels * 100, 2) if total_pixels else 0,
        "high_confidence_area_ha": round(high_px * pixel_area_m2 / 10000, 4),
        "potential_area_ha": round(potential_px * pixel_area_m2 / 10000, 4),
        "loss_area_ha": round(loss_px * pixel_area_m2 / 10000, 4),
        "gain_area_ha": round(gain_px * pixel_area_m2 / 10000, 4),
        "patch_count": len(features),
        "bbox": overlap_bbox,
    }

    _log(f"Done — {stats['high_confidence_area_ha']} ha high-confidence change "
         f"({stats['loss_area_ha']} ha loss, {stats['gain_area_ha']} ha gain)")

    return stats
