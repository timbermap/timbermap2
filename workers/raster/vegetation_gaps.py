"""
workers/raster/vegetation_gaps.py
Vegetation Coverage & Gaps — free-tier model.
Splits an image into vegetation vs. gap (non-vegetated area within the
canopy/crop extent) using the same spectral-index + per-image Otsu approach
as Environment Segmentation, then reports gap patches individually — count,
sizes, total affected area — instead of just a coverage percentage. Water
(when NIR is available) is excluded from both classes: a river or pond
running through the frame isn't a "gap".
"""

import json
import numpy as np
from spectral_utils import otsu_threshold, compute_vegetation_index, sieve_and_vectorize

# A real management-relevant gap starts around here — small enough to catch
# genuine dead patches, large enough that single-pixel radiometric noise
# doesn't get counted as a gap.
DEFAULT_MIN_GAP_AREA_M2 = 50.0

CLASS_VEGETATION = 1
CLASS_GAP        = 2
CLASS_WATER      = 3

CLASS_NAMES = {
    CLASS_VEGETATION: "vegetation",
    CLASS_GAP:        "gap",
    CLASS_WATER:      "water",
}


def detect_vegetation_gaps(
    src_path: str,
    geojson_path: str,
    job_id: str,
    update_job_fn=None,
    min_gap_area_m2: float = DEFAULT_MIN_GAP_AREA_M2,
) -> dict:
    """Main entry point. src_path can be local or /vsigs/ path.
    Writes a GeoJSON of vegetation/gap patches to geojson_path and returns
    a stats dict."""
    import rasterio

    def _log(msg):
        if update_job_fn:
            update_job_fn(msg)

    _log("Opening image...")

    with rasterio.open(src_path) as src:
        idx = compute_vegetation_index(src, update_job_fn=_log)

    veg_index, water_index, use_nir = idx["veg_index"], idx["water_index"], idx["use_nir"]
    width, height = idx["width"], idx["height"]
    transform, crs = idx["transform"], idx["crs"]
    pixel_area_m2 = idx["pixel_area_m2"]

    _log("Picking per-image threshold (Otsu)...")
    sample = veg_index[::4, ::4].ravel()
    veg_threshold = otsu_threshold(sample)

    class_map = np.where(veg_index >= veg_threshold, CLASS_VEGETATION, CLASS_GAP).astype(np.uint8)

    if use_nir:
        # Same McFeeters NDWI>0 criterion as Environment Segmentation —
        # water is neither vegetation nor a gap, it's a different environment.
        class_map[water_index > 0.0] = CLASS_WATER

    _log("Removing noise-sized patches and vectorizing gaps...")
    features, class_map = sieve_and_vectorize(
        class_map, CLASS_NAMES, transform, crs, pixel_area_m2,
        idx["meter_per_deg_lon"], idx["meter_per_deg_lat"], min_gap_area_m2,
    )

    with open(geojson_path, "w") as f:
        json.dump({"type": "FeatureCollection", "features": features}, f)

    _log("Computing coverage stats...")

    valid_pixels = int((class_map != CLASS_WATER).sum()) if use_nir else width * height
    veg_px = int((class_map == CLASS_VEGETATION).sum())
    gap_px = int((class_map == CLASS_GAP).sum())
    water_px = int((class_map == CLASS_WATER).sum()) if use_nir else 0

    gap_features = [f for f in features if f["properties"]["class"] == "gap"]
    gap_areas = [f["properties"]["area_ha"] for f in gap_features]

    stats = {
        "vegetation_pct": round(veg_px / valid_pixels * 100, 2) if valid_pixels else 0,
        "gap_pct": round(gap_px / valid_pixels * 100, 2) if valid_pixels else 0,
        "vegetation_area_ha": round(veg_px * pixel_area_m2 / 10000, 4),
        "gap_area_ha": round(gap_px * pixel_area_m2 / 10000, 4),
        "gap_count": len(gap_features),
        "largest_gap_area_ha": round(max(gap_areas), 4) if gap_areas else 0,
        "water_area_ha": round(water_px * pixel_area_m2 / 10000, 4) if use_nir else None,
        "vegetation_index": "NDVI" if use_nir else "ExG",
        "water_detected": use_nir,
    }

    _log(f"Done — {stats['vegetation_pct']}% vegetation, {stats['gap_count']} gaps "
         f"({stats['gap_area_ha']} ha)")

    return stats
