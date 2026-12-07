import logging
import math
import os
import numpy as np
import cv2
from pathlib import Path
import rasterio
from shapely.geometry import Point
import geopandas as gpd

try:
    from skimage.morphology import skeletonize_3d
except ImportError:
    from skimage.morphology import skeletonize as skeletonize_3d
from skimage.transform import hough_line, hough_line_peaks

import db
import geo_utils

log = logging.getLogger(__name__)


def run(job_id: str, prob_raster: str, cfg: dict, aoi_shp: str | None,
        epsg: int, geo_info: dict, clerk_id: str = "",
        image_name: str = "output") -> tuple[list, dict]:

    log.info("Hough lines — job=%s  config=%s", job_id, cfg)

    threshold       = int(cfg.get("threshold", 200))
    morph_kernel    = int(cfg.get("morph_kernel", 11))
    cellsize        = int(cfg.get("cellsize", 250))
    hough_min_dist  = int(cfg.get("hough_min_distance", 9))
    hough_min_angle = int(cfg.get("hough_min_angle", 10))
    hough_peaks     = int(cfg.get("hough_num_peaks", 100))
    dist_min_m      = float(cfg.get("dist_min_m", 1.7))
    dist_max_m      = float(cfg.get("dist_max_m", 7.0))

    # ── Load probabilities raster ─────────────────────────────────────────────
    with rasterio.open(prob_raster) as src:
        img = src.read(1).astype(np.uint8)
        transform = src.transform
        W, H = src.width, src.height
        ulx  = transform.c
        uly  = transform.f
        xres = abs(transform.a)
        yres = abs(transform.e)

    gt = (ulx, xres, 0, uly, 0, -yres)

    # ── Phase 2a: binarize → morph close → skeletonize ───────────────────────
    _, img = cv2.threshold(img, threshold, 255, cv2.THRESH_BINARY)
    kernel = np.ones((morph_kernel, morph_kernel), np.uint8)
    img    = cv2.morphologyEx(img, cv2.MORPH_CLOSE, kernel)

    if np.amax(img) == 0:
        raise ValueError("Empty output after thresholding")

    img = (skeletonize_3d(img / 255) * 255).astype(np.uint8)

    # Skeleton feeds the Hough step below AND is now also registered as a
    # downloadable/visible output (client request) — see its COG upload
    # further down, alongside the rest of "Register outputs".
    skeleton_path = f"/tmp/{job_id}_skeleton.tif"
    _save_raster(skeleton_path, img, gt, W, H, epsg)

    # ── Hough line detection ──────────────────────────────────────────────────
    # Ported faithfully from 4_Skeleton_to_line_V2019_final_Transecta.ipynb's
    # findlines()/findpoints() — the earlier port here lost two things that
    # made real measurements: (1) each cell keeps only ONE line orientation
    # (whichever the cell's average line angle is closer to — horizontal or
    # vertical), discarding any line that doesn't match; the previous version
    # kept every Hough peak regardless of orientation, letting stray
    # near-perpendicular detections mix into what should be a single-axis
    # measurement per cell. (2) each line is measured against its NEAREST
    # neighbor only (not every other line in the cell within a pixel-space
    # range) — the previous version paired every roughly-parallel pair,
    # which double/over-counts distances between non-adjacent rows.
    im_size = (H, W)
    points = _find_points(img, im_size, cellsize, hough_min_dist, hough_min_angle, hough_peaks)
    log.info("Hough detected %d transect points (pre-scaling)", len(points))

    if not points:
        raise ValueError("No lines detected")

    pixel_size_avg = (xres + yres) / 2
    geo_points = _scale_points(points, ulx, uly, W, H, xres, yres, pixel_size_avg)

    # Distance-range filter — applied AFTER scaling to real-world metres
    # (matching the reference, which filters at shapefile-write time, not on
    # the raw pixel-space nearest-neighbor distance). A fixed pixel-space
    # threshold doesn't mean the same thing across images at different GSD;
    # a metres threshold does.
    geo_points = [p for p in geo_points if dist_min_m < p[2] < dist_max_m]
    if not geo_points:
        raise ValueError("No lines within the expected row-spacing range")

    # ── Build points GeoDataFrame ─────────────────────────────────────────────
    gdf = gpd.GeoDataFrame(
        [{"geometry": Point(p[0], p[1]), "dist": p[2]} for p in geo_points],
        crs=f"EPSG:{epsg}",
    )

    # ── AOI processing: clip points + per-parcel stats ────────────────────────
    rodal_gdf = None
    if aoi_shp:
        gdf, rodal_gdf = _clip_and_build_stats(gdf, aoi_shp, epsg)

    # ── Percentile filter (remove extreme outliers) ───────────────────────────
    if len(gdf) > 10:
        p25  = gdf["dist"].quantile(0.025)
        p975 = gdf["dist"].quantile(0.975)
        gdf  = gdf[(gdf["dist"] > p25) & (gdf["dist"] < p975)]

    # ── Register outputs ──────────────────────────────────────────────────────
    bbox = geo_utils.get_bbox_4326(prob_raster)
    # Per-job work dir so the ZIP-internal shapefile component names
    # (.shp/.dbf/.shx) come from the image name, not the job's UUID —
    # zip_shapefile() names every file after Path(shp_path).stem, so the
    # local path's basename IS what a client sees after unzipping.
    work_dir = f"/tmp/{job_id}"
    os.makedirs(work_dir, exist_ok=True)

    # Output 1 — Points: GeoJSON (map-viewable) + zipped Shapefile
    # (download) — a shapefile ZIP was previously registered directly as
    # the visualizable output, but the map only ever knows how to fetch+
    # render GeoJSON, so points never actually rendered. Same fix as every
    # other model here: GeoJSON for the map, Shapefile for download.
    # Fields: geometry, dist  (+ CD_USO_SOLO, GE_ABREV when shape is present)
    geojson_path = f"{work_dir}/{image_name}_transectas.geojson"
    gdf.to_file(geojson_path, driver="GeoJSON")
    geojson_gcs = f"users/{clerk_id}/jobs/{job_id}/{image_name}_transectas.geojson"
    geo_utils.upload_to_gcs(geojson_path, geojson_gcs)
    db.insert_job_output(
        job_id=job_id, output_type="geojson",
        label=f"{image_name} — Transectas (GeoJSON)", gcs_path=geojson_gcs,
        file_size=Path(geojson_path).stat().st_size,
        is_visualizable=True, layer_type="vector", epsg=epsg, bbox=bbox,
    )

    shp_path = f"{work_dir}/{image_name}_transectas.shp"
    gdf.to_file(shp_path)
    zip_path = f"{work_dir}/{image_name}_transectas.zip"
    geo_utils.zip_shapefile(shp_path, zip_path)
    zip_gcs = f"users/{clerk_id}/jobs/{job_id}/{image_name}_transectas.zip"
    geo_utils.upload_to_gcs(zip_path, zip_gcs)
    db.insert_job_output(
        job_id=job_id, output_type="shapefile",
        label=f"{image_name} — Transectas (Shapefile)", gcs_path=zip_gcs,
        file_size=Path(zip_path).stat().st_size,
        is_visualizable=False, layer_type=None, epsg=epsg, bbox=bbox,
    )

    # Output 2 — Per-parcel (rodal) stats: same GeoJSON + Shapefile
    # pairing, only when shape is provided — one row per ORIGINAL AOI
    # polygon (not a regular grid cell), matching what the client's
    # original pipeline (run_model.py) produced.
    if rodal_gdf is not None and len(rodal_gdf) > 0:
        rodal_geojson = f"{work_dir}/{image_name}_rodal.geojson"
        rodal_gdf.to_file(rodal_geojson, driver="GeoJSON")
        rodal_geojson_gcs = f"users/{clerk_id}/jobs/{job_id}/{image_name}_rodal.geojson"
        geo_utils.upload_to_gcs(rodal_geojson, rodal_geojson_gcs)
        db.insert_job_output(
            job_id=job_id, output_type="geojson",
            label=f"{image_name} — Estadísticas por rodal (GeoJSON)",
            gcs_path=rodal_geojson_gcs,
            file_size=Path(rodal_geojson).stat().st_size,
            is_visualizable=True, layer_type="vector", epsg=epsg, bbox=bbox,
        )

        rodal_shp = f"{work_dir}/{image_name}_rodal.shp"
        rodal_gdf.to_file(rodal_shp)
        rodal_zip = f"{work_dir}/{image_name}_rodal.zip"
        geo_utils.zip_shapefile(rodal_shp, rodal_zip)
        rodal_gcs = f"users/{clerk_id}/jobs/{job_id}/{image_name}_rodal.zip"
        geo_utils.upload_to_gcs(rodal_zip, rodal_gcs)
        db.insert_job_output(
            job_id=job_id, output_type="shapefile",
            label=f"{image_name} — Estadísticas por rodal (Shapefile)",
            gcs_path=rodal_gcs,
            file_size=Path(rodal_zip).stat().st_size,
            is_visualizable=False, layer_type=None, epsg=epsg, bbox=bbox,
        )

    # Output 3 — Lines raster (skeleton): the binarized/skeletonized raster
    # the Hough step reads from, reprojected to a COG so it's viewable on
    # the map the same way as any other raster layer.
    skeleton_cog = geo_utils.convert_to_cog(skeleton_path, job_id, suffix="skeleton_cog")
    skeleton_gcs = f"users/{clerk_id}/jobs/{job_id}/{image_name}_lineas.tif"
    geo_utils.upload_to_gcs(skeleton_cog, skeleton_gcs)
    db.insert_job_output(
        job_id=job_id, output_type="raster_cog",
        label=f"{image_name} — Líneas (raster)", gcs_path=skeleton_gcs,
        file_size=Path(skeleton_cog).stat().st_size,
        is_visualizable=True, layer_type="raster", epsg=3857, bbox=bbox,
    )

    mean_dist = float(gdf["dist"].mean()) if len(gdf) > 0 else 0
    return [], {
        "point_count": len(gdf),
        "mean_dist_m": round(mean_dist, 2),
        "bbox": bbox,
    }


# ── Hough helpers ─────────────────────────────────────────────────────────────

def _find_points(img, im_size, cellsize, min_dist, min_angle, num_peaks):
    """Runs the cell-by-cell Hough detection + nearest-neighbor distance
    measurement over the whole image. Returns a list of
    (px, py, dist_px) in absolute pixel coordinates."""
    H, W = im_size
    tested_angles = np.linspace(-np.pi / 2, np.pi / 2, 360)
    points = []
    for i in range(H // cellsize):
        for j in range(W // cellsize):
            clip = img[i*cellsize:(i+1)*cellsize, j*cellsize:(j+1)*cellsize]
            if np.amax(clip) == 0:
                continue
            lines = _find_lines_in_cell(clip, tested_angles, min_dist, min_angle, num_peaks)
            if len(lines) > 1:
                points.extend(_points_from_cell_lines(lines, i*cellsize, j*cellsize))
    return points


def _find_lines_in_cell(img_clip, tested_angles, min_dist, min_angle, num_peaks):
    """
    Ported from findlines() in 4_Skeleton_to_line_V2019_final_Transecta.ipynb.

    Detects Hough line peaks in a single cell, then keeps ONLY the lines
    matching the cell's dominant orientation (whichever side of the 45°
    threshold most of the cell's own peaks fall on) — a cell with mostly
    horizontal rows should never contribute a "vertical" measurement, which
    is what the previous port was missing.

    Returns a list of (p0, p1, point, border, avg_angle) tuples, where p0/p1
    are the line's two endpoints on the cell boundary (cell-local pixel
    coords), point is the line's representative midpoint, border is 1 when
    that midpoint sits strictly inside the cell (not degenerate/on-edge),
    and avg_angle is the cell's own average |angle| (shared by every line
    returned, kept per-line to match the reference's tuple shape).
    """
    _, img_bin = cv2.threshold(img_clip, 127, 255, cv2.THRESH_BINARY)
    h, theta, d = hough_line(img_bin, theta=tested_angles)
    accum, angles, dists = hough_line_peaks(
        h, theta, d, min_distance=min_dist, min_angle=min_angle,
        threshold=None, num_peaks=num_peaks,
    )
    if angles.size == 0:
        return []

    # origin uses the CLIP's own width, not a fixed cellsize constant — the
    # last row/col of cells in an image whose size isn't an exact multiple
    # of cellsize is narrower than the rest, same as the reference.
    origin = np.array((0, img_clip.shape[1]))
    lim0, lim1 = origin[0], origin[1]

    angles_deg = np.degrees(angles)
    avg_abs_angle = float(np.mean(np.abs(angles_deg)))

    lines = []
    for angle, rho, angle_deg in zip(angles, dists, angles_deg):
        if avg_abs_angle > 45:
            # Cell is dominantly "steep" — keep only lines also > 45°.
            if not (angle_deg < -45 or angle_deg > 45):
                continue
            y0, y1 = (rho - origin * np.cos(angle)) / np.sin(angle)
            x = (origin[1] + origin[0]) / 2
            y = (y1 + y0) / 2
            border = 1 if (y > lim0 and y < lim1) else 0
            p0, p1 = (float(origin[0]), float(y0)), (float(origin[1]), float(y1))
        else:
            # Cell is dominantly "shallow" — keep only lines also < 45°.
            if not (-45 < angle_deg < 45):
                continue
            rot_angle = angle - (np.pi / 2)
            x0, x1 = (rho - origin * np.cos(rot_angle)) / np.sin(rot_angle)
            y = (origin[1] + origin[0]) / 2
            x = (x1 + x0) / 2
            border = 1 if (-x > lim0 and -x < lim1) else 0
            p0, p1 = (float(x0), float(origin[0])), (float(x1), float(origin[1]))

        lines.append((p0, p1, (float(x), float(y)), border, avg_abs_angle))

    return lines


def _points_from_cell_lines(lines, row_offset: int, col_offset: int):
    """
    Ported from the per-cell body of runlines()/findpoints(): for every line
    in the cell except the single most extreme outlier (used only as a
    comparison target, never as the line a measurement is anchored to),
    measure the perpendicular distance to every other valid line ahead of
    it, and keep only the NEAREST one — not every pairwise combination,
    which is what let the previous port report distances between
    non-adjacent rows as if they were adjacent.
    """
    # Outlier line — whichever has the most extreme x or y — is excluded as
    # a *self* line, same as the reference (a noise-suppression heuristic:
    # the most extreme line in a cell is disproportionately likely to be a
    # partial/edge artifact rather than a real interior row).
    x_out, y_out = 0.0, 0.0
    for _, _, (x1, y1), _, _ in lines:
        if abs(x1) > abs(x_out):
            x_out = x1
        if y1 > y_out:
            y_out = y1

    points = []
    for p00, p01, point, border1, avg1 in lines:
        x1, y1 = point
        if x_out == x1 and y_out == y1:
            continue

        result = []
        for p10, p11, point2, _border2, _avg2 in lines:
            if p00 == p10:
                continue
            x2_tar, y2_tar = point2
            cmp_x1  = abs(x1) if avg1 < 45 else x1
            cmp_x2t = abs(x2_tar) if avg1 < 45 else x2_tar
            # Matches run_model.py's direction (x2_tar < x1), not notebook
            # 4's (the two references disagree here — going with run_model.py
            # per explicit instruction, since that was the one actually
            # deployed to serve real clients).
            if (cmp_x2t < cmp_x1 or y2_tar > y1) and border1 > 0:
                result.append(_point_to_line_distance(point, p10, p11))

        if not result:
            continue
        nearest = min(result)

        y = y1 + row_offset
        x = abs(x1) + col_offset
        points.append((x, y, nearest))

    return points


def _point_to_line_distance(pt, p1, p2) -> float:
    """Perpendicular distance from `pt` to the infinite line through p1, p2."""
    x_diff = p2[0] - p1[0]
    y_diff = p2[1] - p1[1]
    num = abs(y_diff * pt[0] - x_diff * pt[1] + p2[0] * p1[1] - p2[1] * p1[0])
    den = math.sqrt(y_diff ** 2 + x_diff ** 2)
    return num / den if den > 1e-9 else 0.0


def _scale_points(points, ulx, uly, W, H, xres, yres, pixel_size):
    """Convert (pixel_col, pixel_row, dist_px) → (geo_x, geo_y, dist_m)."""
    result = []
    for px, py, dist_px in points:
        x_geo  = ulx + px * xres
        y_geo  = uly - py * yres
        dist_m = dist_px * pixel_size      # pixels × m/pixel = metres
        result.append((x_geo, y_geo, round(dist_m, 2)))
    return result


# ── AOI / rodal helpers ─────────────────────────────────────────────────────────

def _clip_and_build_stats(
    gdf: gpd.GeoDataFrame,
    aoi_shp: str,
    epsg: int,
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame | None]:
    """
    1. Reproject AOI to match points CRS.
    2. Clip points to AOI; attach CD_USO_SOLO / GE_ABREV when available.
    3. Compute per-ORIGINAL-POLYGON statistics — one row per parcel in the
       client's own AOI shapefile (matching run_model.py's per-rodal stats).

    Returns
    -------
    clipped_points : GeoDataFrame
        Points inside AOI.  Fields: geometry, dist [, CD_USO_SOLO, GE_ABREV]
    rodal : GeoDataFrame | None
        One row per original AOI polygon, or None when no points intersect
        any polygon. Fields: geometry, RODAL, CD_SGF, CD_USO_SOLO, GE_ABREV,
        n_puntos, Dist_media, Desv_estan, Dist_max, Dist_min
    """
    aoi = gpd.read_file(aoi_shp)
    if aoi.crs is None:
        aoi = aoi.set_crs(epsg=epsg)
    elif aoi.crs.to_epsg() != epsg:
        aoi = aoi.to_crs(epsg=epsg)

    # The classic Shapefile/.dbf format caps attribute names at 10 chars —
    # "CD_USO_SOLO" (11 chars) routinely comes back truncated to
    # "CD_USO_SOL" in real client shapefiles. Resolve whichever variant is
    # actually present and rename it, so the rest of this function (and the
    # output the client downloads) can keep using the full, correct name.
    uso_solo_col = "CD_USO_SOLO" if "CD_USO_SOLO" in aoi.columns else (
        "CD_USO_SOL" if "CD_USO_SOL" in aoi.columns else None)
    if uso_solo_col and uso_solo_col != "CD_USO_SOLO":
        aoi = aoi.rename(columns={uso_solo_col: "CD_USO_SOLO"})

    has_forest_cols = ("CD_USO_SOLO" in aoi.columns and "RODAL" in aoi.columns)

    # ── 1. Clip points + attach AOI attributes ────────────────────────────────
    joined = gpd.sjoin(gdf, aoi, how="inner", predicate="intersects")
    joined = joined[~joined.index.duplicated(keep="first")]

    point_cols = ["geometry", "dist"]
    if has_forest_cols:
        if "CD_USO_SOLO" in joined.columns:
            point_cols.append("CD_USO_SOLO")
        if "GE_ABREV" in joined.columns:
            point_cols.append("GE_ABREV")

    clipped = joined[[c for c in point_cols if c in joined.columns]].copy()

    # ── 2. Per-original-polygon (rodal) statistics ────────────────────────────
    rodal_stats = None
    pts_in_aoi = gpd.sjoin(clipped[["geometry", "dist"]], aoi, how="inner", predicate="intersects")
    pts_in_aoi = pts_in_aoi[~pts_in_aoi.index.duplicated(keep="first")]
    if len(pts_in_aoi) > 0:
        d = pts_in_aoi["dist"]
        if len(d) > 10:
            lo, hi = d.quantile(0.025), d.quantile(0.975)
            pts_in_aoi = pts_in_aoi[(d > lo) & (d < hi)]

        rodal_rows = []
        for idx, orig in aoi.iterrows():
            in_poly = pts_in_aoi[pts_in_aoi.geometry.intersects(orig.geometry)]
            row = {
                "geometry":   orig.geometry,
                "RODAL":      orig["RODAL"] if "RODAL" in aoi.columns else str(idx),
                "CD_SGF":     orig["CD_SGF"] if "CD_SGF" in aoi.columns else "",
                "CD_USO_SOLO": orig["CD_USO_SOLO"] if "CD_USO_SOLO" in aoi.columns else "",
                "GE_ABREV":   orig["GE_ABREV"] if "GE_ABREV" in aoi.columns else "",
                "n_puntos":   int(len(in_poly)),
            }
            if len(in_poly) > 0:
                dists = in_poly["dist"]
                row.update({
                    "Dist_media": round(float(dists.mean()), 2),
                    "Desv_estan": round(float(dists.std(ddof=0)), 2),
                    "Dist_max":   round(float(dists.max()), 2),
                    "Dist_min":   round(float(dists.min()), 2),
                })
            else:
                row.update({"Dist_media": None, "Desv_estan": None, "Dist_max": None, "Dist_min": None})
            rodal_rows.append(row)

        if rodal_rows:
            # Every original AOI polygon gets a row here — including the
            # ones with n_puntos == 0 (no line detected inside them). Do NOT
            # filter those out: a parcel dropped instead of shown with empty
            # stats reads as "this rodal doesn't exist" on the map, not "no
            # lines here" — the whole point of a per-parcel layer is that
            # every parcel from the client's AOI shows up.
            rodal_stats = gpd.GeoDataFrame(rodal_rows, crs=f"EPSG:{epsg}")

    return clipped, rodal_stats


# ── Raster I/O helper ─────────────────────────────────────────────────────────

def _save_raster(path: str, arr: np.ndarray, gt: tuple, W: int, H: int, epsg: int):
    from rasterio.transform import Affine
    from rasterio.crs import CRS
    transform = Affine(gt[1], gt[2], gt[0], gt[4], gt[5], gt[3])
    with rasterio.open(
        path, "w", driver="GTiff",
        height=H, width=W, count=1, dtype="uint8",
        crs=CRS.from_epsg(epsg), transform=transform,
        compress="deflate",
    ) as dst:
        dst.write(arr[:H, :W], 1)
