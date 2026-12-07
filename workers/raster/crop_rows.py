"""
workers/raster/crop_rows.py
Crop Row & Gap Analysis — free-tier model.
Detects dominant row orientation and spacing (no training — a projection/
autocorrelation method on the vegetation mask, see row_spacing.py), then
reports vegetation/gap patches within the cropped area the same way
Vegetation Coverage & Gaps does. Together: a stand-uniformity number (row
spacing, estimated row count) plus a coverage/gaps breakdown, in one pass.
"""

import json
import numpy as np
from spectral_utils import otsu_threshold, compute_vegetation_index, sieve_and_vectorize
from row_spacing import estimate_row_spacing

# Rows sit closer together than open-field vegetation gaps, so a missing
# section within a row is a much smaller area than a canopy-scale gap.
DEFAULT_MIN_GAP_AREA_M2 = 20.0

CLASS_VEGETATION = 1
CLASS_GAP        = 2

CLASS_NAMES = {
    CLASS_VEGETATION: "vegetation",
    CLASS_GAP:        "gap",
}


def analyze_crop_rows(
    src_path: str,
    geojson_path: str,
    job_id: str,
    update_job_fn=None,
    min_gap_area_m2: float = DEFAULT_MIN_GAP_AREA_M2,
) -> dict:
    """Main entry point. src_path can be local or /vsigs/ path.
    Writes a GeoJSON of vegetation/gap patches to geojson_path and returns
    a stats dict including row spacing/orientation."""
    import rasterio

    def _log(msg):
        if update_job_fn:
            update_job_fn(msg)

    _log("Opening image...")
    with rasterio.open(src_path) as src:
        idx = compute_vegetation_index(src, update_job_fn=_log)

    veg_index, use_nir = idx["veg_index"], idx["use_nir"]
    width, height = idx["width"], idx["height"]
    transform, crs = idx["transform"], idx["crs"]
    pixel_area_m2 = idx["pixel_area_m2"]
    pixel_x = abs(transform.a)
    pixel_y = abs(transform.e)

    _log("Picking per-image threshold (Otsu)...")
    sample = veg_index[::4, ::4].ravel()
    veg_threshold = otsu_threshold(sample)
    veg_mask = veg_index >= veg_threshold
    class_map = np.where(veg_mask, CLASS_VEGETATION, CLASS_GAP).astype(np.uint8)

    _log("Detecting row orientation and spacing...")
    row_info = estimate_row_spacing(veg_mask, pixel_x, pixel_y)

    _log("Removing noise-sized patches and vectorizing gaps...")
    features, class_map = sieve_and_vectorize(
        class_map, CLASS_NAMES, transform, crs, pixel_area_m2,
        idx["meter_per_deg_lon"], idx["meter_per_deg_lat"], min_gap_area_m2,
    )

    with open(geojson_path, "w") as f:
        json.dump({"type": "FeatureCollection", "features": features}, f)

    _log("Computing stats...")
    total_pixels = width * height
    veg_px = int((class_map == CLASS_VEGETATION).sum())
    gap_px = int((class_map == CLASS_GAP).sum())
    gap_features = [feat for feat in features if feat["properties"]["class"] == "gap"]
    gap_areas = [feat["properties"]["area_ha"] for feat in gap_features]

    stats = {
        "row_spacing_m": row_info["spacing_m"],
        "row_angle_deg": row_info["angle_deg"],
        "estimated_row_count": row_info["row_count"],
        "crop_coverage_pct": round(veg_px / total_pixels * 100, 2) if total_pixels else 0,
        "gap_pct": round(gap_px / total_pixels * 100, 2) if total_pixels else 0,
        "gap_count": len(gap_features),
        "gap_area_ha": round(gap_px * pixel_area_m2 / 10000, 4),
        "largest_gap_area_ha": round(max(gap_areas), 4) if gap_areas else 0,
        "vegetation_index": "NDVI" if use_nir else "ExG",
    }

    rows_msg = f"{stats['estimated_row_count']} rows @ {stats['row_spacing_m']}m" \
        if stats["row_spacing_m"] else "no clear row pattern"
    _log(f"Done — {rows_msg}, {stats['gap_count']} gaps ({stats['gap_area_ha']} ha)")

    return stats
