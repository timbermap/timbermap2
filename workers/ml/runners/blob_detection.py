import logging
import os
import numpy as np
import cv2
import geojson
from pathlib import Path
import rasterio
import rasterio.windows
from scipy import ndimage as ndi
from scipy.spatial import cKDTree
from skimage.feature import peak_local_max
from skimage.segmentation import watershed
from osgeo import ogr, osr

import db
import geo_utils

log = logging.getLogger(__name__)

# Tile size for blob detection. Large enough to detect blobs well,
# small enough to keep memory bounded regardless of raster size.
BLOB_TILE_SIZE = 4096
# Overlap between tiles so blobs straddling a boundary are detected.
BLOB_OVERLAP   = 32
# Above this many detected points, the raw GeoJSON is too heavy for the
# browser to load directly (map.tsx fetches the whole file, reprojects every
# coordinate on the main thread, then hands it all to MapLibre as one
# in-memory source — with 200k+ crowns this hangs or crashes the tab). The
# aggregated count grid below is always visualizable regardless, so past this
# threshold the raw points stay download-only, same as the shapefile.
RAW_POINTS_VISUALIZABLE_LIMIT = 5000


def run(job_id: str, prob_raster: str, cfg: dict, aoi_shp: str | None,
        epsg: int, geo_info: dict, clerk_id: str = "",
        image_name: str = "output", progress_callback=None) -> tuple[list, dict]:

    log.info("Blob detection — job=%s  config=%s", job_id, cfg)

    # ── Build detector ────────────────────────────────────────────────────────
    # min_area/min_dist_between_blobs below are tuned in pixels for whatever
    # GSD the model normally resamples to — _gsd_scale (set by pipeline.py
    # only when a job overrides that GSD, e.g. a 5cm-vs-10cm experiment) keeps
    # their real-world meaning instead of silently becoming more/less
    # permissive just because the pixel grid got finer or coarser. 1.0 (the
    # default) keeps every normal job's behavior exactly as it was.
    gsd_scale = float(cfg.get("_gsd_scale", 1.0))

    min_area_px = float(cfg.get("min_area", 8)) * gsd_scale ** 2  # 31 → 8 (2026-11-04, ver NOTAS piloto)

    params = cv2.SimpleBlobDetector_Params()
    params.minThreshold        = float(cfg.get("min_threshold", 0))
    params.maxThreshold        = float(cfg.get("max_threshold", 250))
    params.filterByArea        = True
    params.minArea             = min_area_px
    # In pixels — imagery is resampled to 10 cm/px, so 15 px ≈ 1.5 m between centers.
    params.minDistBetweenBlobs = float(cfg.get("min_dist_between_blobs", 15)) * gsd_scale
    params.filterByCircularity = True
    params.minCircularity      = float(cfg.get("min_circularity", 0.1))
    params.filterByConvexity   = True
    params.minConvexity        = float(cfg.get("min_convexity", 0.1))
    params.filterByInertia     = True
    params.minInertiaRatio     = float(cfg.get("min_inertia_ratio", 0.1))
    detector = cv2.SimpleBlobDetector_create(params)

    # Raw probability-raster value (0-255) a detection's center must clear to
    # survive — shape filters above (circularity/convexity/inertia) can't
    # tell a weak, noisy blob from a confident one; this catches detections
    # that pass the shape filters on noise alone. 0 keeps every existing
    # model's behavior unchanged — only set explicitly for ones being tuned.
    min_confidence = float(cfg.get("min_confidence", 0))

    # "seeded_watershed" (default, every counting model as of 2026-10-21):
    # splits a merged blob by estimated crown count (area-based) and lets
    # watershed grow the split from markers placed along its principal axis
    # — see _seeded_watershed_centroids for why. "threshold" (plain
    # SimpleBlobDetector) and "watershed" (distance-transform peaks, no area
    # heuristic) stay available as a cfg override for comparison/rollback.
    detection_method = cfg.get("detection_method", "seeded_watershed")
    watershed_threshold    = float(cfg.get("watershed_threshold", 16))  # 127 → 16 (2026-11-04)
    watershed_min_distance = float(cfg.get("min_dist_between_blobs", 15)) * gsd_scale

    # seeded_watershed-only: no two final crowns closer than this (meters),
    # regardless of whether they came from the same split blob or two
    # separate components — see _min_distance_filter. 10px/m at the 10cm/px
    # native GSD these models resample to, scaled by gsd_scale the same way
    # every other distance param here is.
    min_crown_dist_m  = float(cfg.get("min_crown_dist_m", 1.2))  # 1.0 → 1.2, fusión al punto medio (2026-11-04)
    min_crown_dist_px = min_crown_dist_m * 10.0 * gsd_scale

    # ── Tiled blob detection ──────────────────────────────────────────────────
    features, n_filtered = _detect_tiled(
        prob_raster, detector, min_confidence=min_confidence,
        detection_method=detection_method,
        watershed_threshold=watershed_threshold,
        watershed_min_distance=watershed_min_distance,
        min_area=min_area_px,
        min_crown_dist_px=min_crown_dist_px,
        progress_callback=progress_callback,
    )
    log.info("Detected %d keypoints across all tiles (%d dropped by min_confidence=%s)",
              len(features), n_filtered, min_confidence)

    # ── Optional AOI clip ─────────────────────────────────────────────────────
    if aoi_shp and features:
        features = _clip_points_to_aoi(features, aoi_shp, points_epsg=epsg)
        log.info("After AOI clip: %d points", len(features))

    # ── Global min-distance safety net (see _global_min_distance_filter) ──────
    if detection_method == "seeded_watershed" and features:
        # Points are in prob_raster's own CRS — for EPSG:3857 that's Web
        # Mercator map-units, which overstate true ground distance by
        # web_mercator_scale_factor's latitude-dependent amount (1.0, a
        # no-op, for every other CRS). Scale the TRUE-meters radius up to
        # that many map-units so the filter enforces real-world meters,
        # not raw coordinate-difference "meters".
        _wm_scale = geo_utils.web_mercator_scale_factor(prob_raster)
        _before = len(features)
        features = _global_min_distance_filter(features, min_crown_dist_m * _wm_scale)
        if len(features) != _before:
            log.info("Global min-distance filter: %d -> %d points (wm_scale=%.4f)",
                      _before, len(features), _wm_scale)

    # Per-job work dir so the ZIP-internal shapefile component names
    # (.shp/.dbf/.shx — zip_shapefile() names every file after
    # Path(shp_path).stem) come from the image name, not the job's UUID.
    work_dir = f"/tmp/{job_id}"
    os.makedirs(work_dir, exist_ok=True)

    # ── Save GeoJSON ──────────────────────────────────────────────────────────
    geojson_path = f"{work_dir}/{image_name}_centroides.geojson"
    fc = geojson.FeatureCollection(features)
    with open(geojson_path, "w") as f:
        geojson.dump(fc, f)

    # ── Save Shapefile ────────────────────────────────────────────────────────
    shp_path = _save_point_shapefile(features, epsg, work_dir, image_name)
    zip_path = f"{work_dir}/{image_name}_centroides.zip"
    geo_utils.zip_shapefile(shp_path, zip_path)

    # ── bbox for map centering ────────────────────────────────────────────────
    bbox = geo_utils.get_bbox_4326(prob_raster)

    # ── Probability raster: stays in GCS at this deterministic path (used by
    # pipeline.run_pipeline_reuse_prob to re-run phase 2 without repeating
    # phase 1's expensive inference) but is NOT registered as a job_output —
    # it's an internal artifact of how the job works, not something a user
    # should see or download (2026-10-22: was briefly visualizable/
    # downloadable, explicitly walked back per user request).
    prob_cog = geo_utils.convert_to_cog(prob_raster, job_id, suffix="prob_cog")
    prob_gcs = f"users/{clerk_id}/jobs/{job_id}/{image_name}_probabilidad.tif"
    geo_utils.upload_to_gcs(prob_cog, prob_gcs)

    # ── Upload + register remaining outputs ────────────────────────────────
    gj_gcs  = f"users/{clerk_id}/jobs/{job_id}/{image_name}_centroides.geojson"
    gj_size = geo_utils.upload_to_gcs(geojson_path, gj_gcs)
    raw_points_visualizable = len(features) <= RAW_POINTS_VISUALIZABLE_LIMIT
    db.insert_job_output(
        job_id=job_id, output_type="geojson",
        label=f"{image_name} — Copas detectadas (GeoJSON)",
        gcs_path=gj_gcs, file_size=gj_size,
        is_visualizable=raw_points_visualizable,
        layer_type="vector" if raw_points_visualizable else None,
        epsg=epsg, bbox=bbox,
    )

    zip_gcs  = f"users/{clerk_id}/jobs/{job_id}/{image_name}_centroides.zip"
    zip_size = geo_utils.upload_to_gcs(zip_path, zip_gcs)
    db.insert_job_output(
        job_id=job_id, output_type="shapefile",
        label=f"{image_name} — Copas detectadas (Shapefile)",
        gcs_path=zip_gcs, file_size=zip_size,
        is_visualizable=False, layer_type=None,
    )

    # ── Crown-count grid (PostGIS, served as vector tiles) ────────────────────
    # A flat GeoJSON of raw points doesn't hold up past a few thousand
    # features, and this model can detect 200k+ crowns on a single image —
    # so instead of shipping every point to the browser, aggregate into a
    # 20x20m grid (count of crowns per cell, AOI-clipped the same as the
    # points) and serve THAT as vector tiles: a few thousand cells at most,
    # regardless of how many crowns were detected.
    if features:
        try:
            grid_gdf = geo_utils.build_count_grid(features, prob_raster, aoi_shp, epsg)
            if len(grid_gdf):
                grid_table = f"grid_{job_id.replace('-', '_')}"
                geo_utils.push_grid_to_postgis(grid_gdf, "job_vectors", grid_table)
                db.insert_job_output(
                    job_id=job_id, output_type="vector_tiles",
                    label=f"{image_name} — Grilla de conteo (20x20m)",
                    # gcs_path holds the bare job_vectors table name for this
                    # output — the tiles endpoint reads it to know which
                    # table to query, now that a job can have more than one
                    # tiled layer (this grid + the raw-points layer below).
                    gcs_path=grid_table, file_size=0,
                    is_visualizable=True, layer_type="vector_tiles", epsg=epsg, bbox=bbox,
                )
                log.info("Crown-count grid registered — %d cells (of %d points) → %s",
                          len(grid_gdf), len(features), grid_table)
            else:
                log.info("Crown-count grid empty after AOI clip — skipping")
        except Exception as e:
            log.warning("Crown-count grid generation failed (non-fatal): %s", e)

        # ── Raw detection points (PostGIS, served as vector tiles too) ─────────
        # The flat GeoJSON above is capped at RAW_POINTS_VISUALIZABLE_LIMIT for
        # direct browser loading — past that, this is the only way to actually
        # see individual points on the map instead of just the aggregated
        # grid. Tiled the same way as the grid so it holds up at any count;
        # the per-tile row cap in the tiles endpoint keeps a single low-zoom
        # tile from ever shipping hundreds of thousands of points at once.
        try:
            import random as _random
            from shapely.geometry import Point
            import geopandas as gpd
            # Shuffle before writing — `features` comes out of _detect_tiled
            # in raster scan order (top-left to bottom-right), so physically
            # adjacent rows in the table are spatially adjacent too. The
            # tiles endpoint caps rows per tile with a plain LIMIT (cheap —
            # no per-request ORDER BY over what can be 200k+ rows); on an
            # unshuffled table that LIMIT would silently keep only whichever
            # single corner the scan happened to start from. Shuffling once
            # here, at write time, makes that LIMIT an unbiased sample for
            # free instead of needing to sort on every tile request.
            shuffled = features.copy()
            _random.shuffle(shuffled)
            pts_gdf = gpd.GeoDataFrame(
                {"geometry": [Point(f["geometry"]["coordinates"]) for f in shuffled]},
                crs=f"EPSG:{epsg}",
            )
            pts_table = f"pts_{job_id.replace('-', '_')}"
            geo_utils.push_grid_to_postgis(pts_gdf, "job_vectors", pts_table)
            db.insert_job_output(
                job_id=job_id, output_type="points_tiles",
                label=f"{image_name} — Copas detectadas (puntos)",
                gcs_path=pts_table, file_size=0,
                is_visualizable=True, layer_type="vector_tiles", epsg=epsg, bbox=bbox,
            )
            log.info("Raw-point tiles registered — %d points → %s", len(features), pts_table)
        except Exception as e:
            log.warning("Raw-point tiles generation failed (non-fatal): %s", e)

    return [], {"count": len(features), "bbox": bbox}


def _global_min_distance_filter(features: list, min_dist_m: float) -> list:
    """Final safety net after _seeded_watershed_centroids' per-tile
    min-distance filter: two points straddling a tile's accept/reject
    boundary (one tile's own trailing overlap strip vs. the next tile's
    core) are each invisible to the OTHER tile's per-tile NMS pass, so a
    close pair can still survive if it lands exactly either side of that
    line — the 32px overlap guarantees each point gets detected by some
    tile, not that both members of a close pair are judged together by the
    same one. Runs once on the final, already-tile-deduplicated point list
    (geographic coordinates, assumed meters/projected CRS — same assumption
    the rest of this pipeline already makes), so there's no tile boundary
    left to straddle."""
    # 2026-11-04: close points are now MERGED into their midpoint (see
    # _merge_close_points) instead of keeping one and dropping the rest.
    if len(features) <= 1 or min_dist_m <= 0:
        return features
    coords = np.array([f["geometry"]["coordinates"] for f in features], dtype=float)
    merged, _ = _merge_close_points(coords, min_dist_m)
    return [geojson.Feature(geometry=geojson.Point((float(x), float(y)))) for x, y in merged]


def _merge_close_points(xy: np.ndarray, d_max: float, max_iter: int = 10):
    """Merge detections closer than d_max into the MIDPOINT of the group (2026-11-04,
    replaces "keep the strongest, drop the rest").

    Only mutual nearest neighbours are merged, iteratively, and only while the
    resulting group's diameter (max distance between any two of its ORIGINAL
    members) stays < d_max — so a chain A–B–C along a planting row with
    1.1 m steps is not collapsed into one point (A–C is 2.2 m): at most one
    pair of it merges. Pure function on an (N, 2) array (pixels or metres).
    Returns (merged_xy (M, 2), group_size (M,)).
    Validated on Ingral II (umbral 16 / área 8 / 1,2 m): 8.866 pares
    fusionados, 1 grupo de 3, 14 pares < 1,2 m restantes."""
    xy = np.asarray(xy, dtype=float)
    groups = [[i] for i in range(len(xy))]
    cent = xy.copy()
    for _ in range(max_iter):
        if len(cent) < 2:
            break
        d, nn = cKDTree(cent).query(cent, k=2)
        d, nn = d[:, 1], nn[:, 1]
        idx = np.arange(len(cent))
        cand = np.where((d < d_max) & (nn[nn] == idx) & (idx < nn))[0]
        if not len(cand):
            break
        used = np.zeros(len(cent), dtype=bool)
        new_groups = []
        for a in cand:
            b = nn[a]
            if used[a] or used[b]:
                continue
            members = groups[a] + groups[b]
            pts = xy[members]
            if np.max(np.linalg.norm(pts[:, None, :] - pts[None, :, :], axis=2)) >= d_max:
                continue
            used[a] = used[b] = True
            new_groups.append(members)
        if not new_groups:
            break
        groups = [groups[i] for i in range(len(cent)) if not used[i]] + new_groups
        cent = np.array([xy[g].mean(axis=0) for g in groups])
    return cent, np.array([len(g) for g in groups])


def _min_distance_filter(pts: list[tuple[float, float]], tile: np.ndarray,
                          min_dist_px: float) -> list[tuple[float, float]]:
    """Greedy non-max suppression: no two returned points closer than
    min_dist_px apart. Visits points highest-confidence first (the raw
    probability value at that pixel) so that when two detections conflict,
    the stronger one survives. Needed because seeded_watershed has no
    cross-component equivalent of SimpleBlobDetector's minDistBetweenBlobs —
    two separate (non-touching) components can still legitimately land
    closer together than makes physical sense for two crowns."""
    # 2026-11-04: merge into the midpoint instead of keeping the strongest
    # (see _merge_close_points). `tile` is no longer needed but kept in the
    # signature so callers don't change.
    if len(pts) <= 1 or min_dist_px <= 0:
        return pts
    merged, _ = _merge_close_points(np.array(pts, dtype=float), min_dist_px)
    return [(float(x), float(y)) for x, y in merged]


def _seeded_watershed_centroids(tile: np.ndarray, watershed_threshold: float,
                                 min_area: float, min_crown_dist_px: float = 0) -> list[tuple[float, float]]:
    """
    Default detection method (as of 2026-10-21) for every counting model
    through this runner. Splits a touching/merged blob using its AREA to
    decide how many crowns it should be (round(area / typical_single_crown_
    area), typical_area estimated per-tile from the component-size
    distribution) — not the distance transform's peaks, which collapse to
    one for a smooth merge with no neck (plain watershed's failure mode,
    see git history). Each of those N markers is placed at the deepest
    distance-transform pixel within its slice of the component's principal
    axis, then watershed grows the final split from those forced markers
    using the real distance field — so the boundary follows the component's
    actual shape instead of area_split's naive straight-line cut along the
    axis. Validated against real production probability rasters (not
    rendered screenshots, which looked better than they actually were) —
    ~+2% over plain SimpleBlobDetector on a real job, concentrated almost
    entirely in the minority of areas with genuine merges, matching visual
    inspection.

    watershed() itself runs at most once per tile (2026-11-02), not once per
    merged component — components never touch each other (they're separate
    connected components by definition), so flooding them all at once from
    one combined seed_mask with mask=bw gives identical splits to doing it
    one at a time, just without paying skimage's per-call setup cost
    thousands of times over on dense tiles (this was the entire reason a
    tile with ~7000 crowns took 7+ minutes instead of under a second).
    """
    bw = (tile > watershed_threshold).astype(np.uint8)
    n, labels, stats, centroids = cv2.connectedComponentsWithStats(bw, connectivity=8)
    if n <= 1:
        return []
    areas = stats[1:, cv2.CC_STAT_AREA].astype(np.float64)
    cap = np.percentile(areas, 90) if len(areas) else 1
    small = areas[areas <= cap]
    typical_area = float(np.median(small)) if len(small) else float(np.median(areas))
    if typical_area <= 0:
        typical_area = min_area

    dist_full = ndi.distance_transform_edt(bw)
    pts: list[tuple[float, float]] = []

    # First pass: every component either gets its centroid directly
    # (n_split == 1) or contributes its split markers to one tile-wide
    # seed_mask — nothing calls watershed yet.
    seed_mask = np.zeros_like(bw, dtype=np.int32)
    marker_id = 0
    comp_order = comp_start = None  # built lazily, only if some component needs splitting

    for i in range(1, n):
        area = stats[i, cv2.CC_STAT_AREA]
        if area < min_area:
            continue
        n_split = max(1, round(area / typical_area))

        if n_split == 1:
            cx, cy = centroids[i]
            pts.append((cx, cy))
            continue

        # Pixels of component i, row-major (same order np.where(labels == i)
        # gave) — from one stable argsort of the whole label image computed
        # once per tile, instead of scanning the full tile once PER merged
        # component (that O(n_components × tile) scan was the entire cost of
        # dense/low-threshold tiles; 2026-11-04).
        if comp_order is None:
            flat = labels.ravel()
            comp_order = np.argsort(flat, kind="stable")
            comp_start = np.concatenate(([0], np.cumsum(np.bincount(flat, minlength=n))))
        pix = comp_order[comp_start[i]:comp_start[i + 1]]
        ys, xs = np.divmod(pix, bw.shape[1])
        pts2d = np.stack([xs, ys], axis=1).astype(np.float64)
        mean = pts2d.mean(axis=0)
        centered = pts2d - mean
        cov = centered.T @ centered / len(pts2d)
        eigvals, eigvecs = np.linalg.eigh(cov)
        major = eigvecs[:, np.argmax(eigvals)]
        proj = centered @ major

        bins = np.linspace(proj.min(), proj.max(), n_split + 1)
        bin_idx = np.clip(np.digitize(proj, bins) - 1, 0, n_split - 1)
        comp_dist = dist_full[ys, xs]

        placed_before = marker_id
        for b in range(n_split):
            sel = bin_idx == b
            if not sel.any():
                continue
            local_idx = np.argmax(comp_dist[sel])
            marker_id += 1
            seed_mask[ys[sel][local_idx], xs[sel][local_idx]] = marker_id

        if marker_id - placed_before <= 1:
            # Collapsed to a single marker after binning — undo it and
            # fall back to the plain centroid, as before.
            if marker_id > placed_before:
                seed_mask[seed_mask == marker_id] = 0
                marker_id = placed_before
            cx, cy = centroids[i]
            pts.append((cx, cy))

    # Second pass: one watershed call for every component that needed
    # splitting, flooded together — safe since components don't touch, so
    # there's no cross-talk between their markers.
    if marker_id > 0:
        sub_labels = watershed(-dist_full, seed_mask, mask=bw.astype(bool))
        # Per-marker centroids in one pass (bincount) instead of one full-tile
        # scan per marker; same values, same order (label 1..marker_id).
        flat = sub_labels.ravel()
        cnt = np.bincount(flat, minlength=marker_id + 1)
        yy_all, xx_all = np.divmod(np.arange(flat.size), sub_labels.shape[1])
        sx = np.bincount(flat, weights=xx_all, minlength=marker_id + 1)
        sy = np.bincount(flat, weights=yy_all, minlength=marker_id + 1)
        for lbl in range(1, marker_id + 1):
            if cnt[lbl] == 0:
                continue
            pts.append((sx[lbl] / cnt[lbl], sy[lbl] / cnt[lbl]))

    return _min_distance_filter(pts, tile, min_crown_dist_px)


def _tile_centroids(tile: np.ndarray, detector, detection_method: str,
                     watershed_threshold: float, watershed_min_distance: float,
                     min_area: float = 31, min_crown_dist_px: float = 0) -> list[tuple[float, float]]:
    """Returns (x, y) centroids found within one tile, as local pixel
    coords — SimpleBlobDetector ("threshold"), plain distance-transform
    watershed ("watershed", kept for comparison — underperforms on real
    data, see git history), or the default ("seeded_watershed")."""
    if detection_method == "seeded_watershed":
        return _seeded_watershed_centroids(tile, watershed_threshold, min_area, min_crown_dist_px)
    if detection_method == "watershed":
        bw = tile > watershed_threshold
        if not bw.any():
            return []
        dist = ndi.distance_transform_edt(bw)
        coords = peak_local_max(dist, min_distance=max(1, int(round(watershed_min_distance))), labels=bw)
        if len(coords) == 0:
            return []
        peak_mask = np.zeros_like(dist, dtype=bool)
        peak_mask[tuple(coords.T)] = True
        markers, _ = ndi.label(peak_mask)
        labels = watershed(-dist, markers, mask=bw)
        n = labels.max()
        if n == 0:
            return []
        return [(x, y) for (y, x) in ndi.center_of_mass(bw, labels, range(1, n + 1))]
    return [kp.pt for kp in detector.detect(255 - tile)]


def _detect_tiled(prob_raster: str, detector, min_confidence: float = 0,
                   detection_method: str = "seeded_watershed",
                   watershed_threshold: float = 127, watershed_min_distance: float = 15,
                   min_area: float = 31, min_crown_dist_px: float = 0,
                   progress_callback=None) -> tuple[list, int]:
    """
    Run blob detection tile by tile, reading only one tile at a time from
    disk so memory stays bounded regardless of raster size.

    Tiles overlap by BLOB_OVERLAP pixels on each edge so blobs near a
    boundary are not missed. Centroids in the trailing overlap strip are
    discarded (they will be picked up by the adjacent tile) to avoid
    duplicate detections.

    Returns (features, n_filtered_by_confidence).
    """
    features = []
    n_filtered = 0

    with rasterio.open(prob_raster) as src:
        W = src.width
        H = src.height
        transform = src.transform
        ulx  = transform.c
        uly  = transform.f
        xres = transform.a
        yres = transform.e  # negative

        step = BLOB_TILE_SIZE - BLOB_OVERLAP

        col_starts = list(range(0, W, step))
        row_starts = list(range(0, H, step))
        total_tiles = len(col_starts) * len(row_starts)
        done = 0

        for row0 in row_starts:
            for col0 in col_starts:
                tw = min(BLOB_TILE_SIZE, W - col0)
                th = min(BLOB_TILE_SIZE, H - row0)

                window = rasterio.windows.Window(col0, row0, tw, th)
                tile = src.read(1, window=window).astype(np.uint8)

                centroids = _tile_centroids(tile, detector, detection_method,
                                             watershed_threshold, watershed_min_distance,
                                             min_area=min_area, min_crown_dist_px=min_crown_dist_px)

                # Whether this tile is the last in each direction
                last_col = (col0 + step) >= W
                last_row = (row0 + step) >= H

                for lx, ly in centroids:
                    # Skip keypoints in the trailing overlap strip —
                    # the next tile will detect them without the offset
                    if not last_col and lx >= step:
                        continue
                    if not last_row and ly >= step:
                        continue

                    if min_confidence > 0:
                        py = min(max(int(round(ly)), 0), th - 1)
                        px = min(max(int(round(lx)), 0), tw - 1)
                        if tile[py, px] < min_confidence:
                            n_filtered += 1
                            continue

                    # Convert to global pixel then to geographic coords
                    gx = ulx + (col0 + lx) * xres
                    gy = uly + (row0 + ly) * yres
                    features.append(geojson.Feature(geometry=geojson.Point((gx, gy))))

                done += 1
                log.info("Blob detection tile %d/%d  keypoints_this_tile=%d",
                         done, total_tiles, len(centroids))
                if progress_callback:
                    progress_callback(done, total_tiles)

    return features, n_filtered


def _clip_points_to_aoi(features: list, aoi_shp: str, points_epsg: int = None) -> list:
    from shapely.geometry import shape
    import geopandas as gpd
    aoi_gdf = gpd.read_file(aoi_shp)
    if points_epsg and aoi_gdf.crs and aoi_gdf.crs.to_epsg() != points_epsg:
        aoi_gdf = aoi_gdf.to_crs(epsg=points_epsg)
    aoi = aoi_gdf.unary_union
    return [f for f in features if shape(f["geometry"]).within(aoi)]


def _save_point_shapefile(features: list, epsg: int, work_dir: str, image_name: str) -> str:
    shp_path = f"{work_dir}/{image_name}_centroides.shp"
    driver = ogr.GetDriverByName("ESRI Shapefile")
    if Path(shp_path).exists():
        driver.DeleteDataSource(shp_path)
    ds    = driver.CreateDataSource(shp_path)
    srs   = osr.SpatialReference()
    srs.ImportFromEPSG(epsg)
    layer = ds.CreateLayer("centroids", srs, ogr.wkbPoint)
    feat_defn = layer.GetLayerDefn()
    for feat in features:
        coords = feat["geometry"]["coordinates"]
        geom   = ogr.Geometry(ogr.wkbPoint)
        geom.AddPoint(coords[0], coords[1])
        ogr_feat = ogr.Feature(feat_defn)
        ogr_feat.SetGeometry(geom)
        layer.CreateFeature(ogr_feat)
    ds.Destroy()
    return shp_path
