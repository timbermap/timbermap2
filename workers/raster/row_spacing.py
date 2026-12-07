"""
workers/raster/row_spacing.py
Detects dominant row orientation and spacing from a binary vegetation mask
via a projection/autocorrelation method — no training, works on any
row-planted crop regardless of row color/contrast as long as the vegetation
index separates plant from soil.

Method: for each candidate angle, project all vegetation pixels onto the
perpendicular axis and bin them — rows produce a periodic profile, and the
angle whose profile has the highest variance is the one best aligned with
the row direction (parallel rows summed along their own length turn into
tall, narrow bins; any other angle blurs bins together, flattening variance).
At the winning angle, the profile's autocorrelation's first strong peak
past lag 0 is the row spacing.
"""

import numpy as np


def estimate_row_spacing(mask: np.ndarray, pixel_x: float, pixel_y: float,
                          angle_step_deg: float = 1.0, max_dim: int = 1000) -> dict:
    """mask: 2D boolean/0-1 array, vegetation=True. pixel_x/y: pixel size in
    the raster's native CRS units (already assumed ~meters — raster ingest
    always warps to EPSG:3857). Returns angle_deg (0-180, from the x-axis),
    spacing_m, and a rough row_count estimate, or None fields if no clear
    periodic pattern is found (e.g. broadcast/non-row vegetation)."""
    h, w = mask.shape

    scale = min(1.0, max_dim / max(h, w))
    if scale < 1.0:
        # Area-average downsample (like cv2.INTER_AREA) via scipy, which is
        # already a dependency here — avoids adding opencv just for this.
        from scipy.ndimage import zoom
        small = (zoom(mask.astype(np.float32), scale, order=1) > 0.5).astype(np.uint8)
    else:
        small = mask.astype(np.uint8)

    ys, xs = np.nonzero(small)
    if len(xs) < 100:
        return {"angle_deg": None, "spacing_m": None, "row_count": None}

    best_angle, best_score, best_profile = 0.0, -1.0, None
    for angle_deg in np.arange(0, 180, angle_step_deg):
        theta = np.radians(angle_deg)
        u = xs * np.cos(theta) + ys * np.sin(theta)
        u_min, u_max = float(u.min()), float(u.max())
        if u_max <= u_min:
            continue
        bins = max(10, int(u_max - u_min))
        hist, _ = np.histogram(u, bins=bins, range=(u_min, u_max))
        score = float(np.var(hist))
        if score > best_score:
            best_score, best_angle, best_profile = score, float(angle_deg), hist

    if best_profile is None or len(best_profile) < 6:
        return {"angle_deg": None, "spacing_m": None, "row_count": None}

    profile = best_profile.astype(np.float64) - best_profile.mean()
    autocorr = np.correlate(profile, profile, mode="full")
    autocorr = autocorr[len(autocorr) // 2:]

    spacing_px_small = None
    for lag in range(2, len(autocorr) - 1):
        if autocorr[lag] > autocorr[lag - 1] and autocorr[lag] >= autocorr[lag + 1] and autocorr[lag] > 0:
            spacing_px_small = lag
            break

    if not spacing_px_small:
        return {"angle_deg": round(best_angle, 1), "spacing_m": None, "row_count": None}

    pixel_size_avg = (pixel_x + pixel_y) / 2
    spacing_px_full = spacing_px_small / scale
    spacing_m = round(spacing_px_full * pixel_size_avg, 3)

    perp_extent_px = w * abs(np.sin(np.radians(best_angle))) + h * abs(np.cos(np.radians(best_angle)))
    row_count = int(round(perp_extent_px / spacing_px_full)) if spacing_px_full > 0 else None

    return {"angle_deg": round(best_angle, 1), "spacing_m": spacing_m, "row_count": row_count}
