"""
workers/raster/landcover_segmenter.py
Simple, no-training environment segmentation for a single image.
- Classifies every pixel into broad environment types using spectral
  indices (NDVI/NDWI if NIR available, ExG otherwise), same as before.
- Threshold is picked per-image with Otsu's method instead of a fixed
  cutoff, so the split adapts to each image's actual value distribution
  (a fixed threshold miscalibrated for a given image's radiometry can
  misclassify the whole frame — the failure mode this replaces).
- Unlike a plain per-pixel classification, the result is turned into
  discrete environment PATCHES: a sieve filter merges away single/few-
  pixel salt-and-pepper noise, then the cleaned raster is vectorized into
  polygons — actual segmentation, not just a colored raster.
- Tile-based index computation — no full multi-band array in RAM.
- Outputs: vector polygons (one per environment patch) + per-class stats.
"""

import json
from spectral_utils import otsu_threshold, compute_vegetation_index, sieve_and_vectorize

# Below this, a patch is noise, not a real environment unit — merged into
# whichever neighboring patch surrounds it. ~3 typical drone-image pixels
# wide, small enough to keep genuine detail, large enough to kill speckle
# regardless of the source GSD.
DEFAULT_MIN_PATCH_AREA_M2 = 100.0

CLASS_VEGETATION = 1
CLASS_BARE_SOIL  = 2
CLASS_WATER      = 3

CLASS_NAMES = {
    CLASS_VEGETATION: "vegetation",
    CLASS_BARE_SOIL:  "bare_soil",
    CLASS_WATER:      "water",
}


def segment_landcover(
    src_path: str,
    geojson_path: str,
    job_id: str,
    update_job_fn=None,
    min_patch_area_m2: float = DEFAULT_MIN_PATCH_AREA_M2,
) -> dict:
    """Main entry point. src_path can be local or /vsigs/ path.
    Writes a GeoJSON of environment patches to geojson_path and returns a
    stats dict."""
    import numpy as np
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

    _log("Picking per-image thresholds (Otsu)...")

    # Sample for threshold estimation — full array is unnecessary and slow
    # for the histogram step on very large rasters.
    sample = veg_index[::4, ::4].ravel()
    veg_threshold = otsu_threshold(sample)

    class_map = np.where(veg_index >= veg_threshold, CLASS_VEGETATION, CLASS_BARE_SOIL).astype(np.uint8)

    if use_nir:
        # Unlike vegetation vigor (which varies a lot by crop/season/region
        # and genuinely needs a per-image Otsu split), water's NDWI signature
        # is a stable physical criterion: green reflectance exceeding NIR
        # (McFeeters' NDWI > 0). An Otsu split on NDWI alone isn't safe here —
        # on an image with no real water, it just re-finds the vegetation/
        # bare-soil boundary a second time and mislabels part of that
        # continuum as "water" even though its NDWI is still negative.
        is_water = water_index > 0.0
        class_map[is_water] = CLASS_WATER

    _log("Removing noise-sized patches and vectorizing...")
    features, class_map = sieve_and_vectorize(
        class_map, CLASS_NAMES, transform, crs, pixel_area_m2,
        idx["meter_per_deg_lon"], idx["meter_per_deg_lat"], min_patch_area_m2,
    )

    with open(geojson_path, "w") as f:
        json.dump({"type": "FeatureCollection", "features": features}, f)

    _log("Computing coverage stats...")

    total_pixels = width * height
    total_area_ha = round(total_pixels * pixel_area_m2 / 10000, 2)

    stats = {"total_area_ha": total_area_ha, "patch_count": len(features), "classes": {}}
    for code, name in CLASS_NAMES.items():
        if code == CLASS_WATER and not use_nir:
            continue
        px = int((class_map == code).sum())
        area_ha = round(px * pixel_area_m2 / 10000, 4)
        pct = round(px / total_pixels * 100, 2) if total_pixels > 0 else 0
        patch_count = sum(1 for feat in features if feat["properties"]["class"] == name)
        stats["classes"][name] = {"area_ha": area_ha, "pct": pct, "patch_count": patch_count}

    stats["vegetation_index"] = "NDVI" if use_nir else "ExG"
    stats["water_detected"] = use_nir

    veg_pct = stats["classes"]["vegetation"]["pct"]
    _log(f"Segmented — {len(features)} patches, {veg_pct}% vegetation cover")

    return stats
