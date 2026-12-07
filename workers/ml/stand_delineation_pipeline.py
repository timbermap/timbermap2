"""
workers/ml/stand_delineation_pipeline.py
Automatic Stand Delineation — a trained U-Net (PyTorch), not a phase-1/
phase-2 Keras pipeline like the rest of workers/ml. Kept as its own
self-contained module (own model loading, own inference, own
vectorization) rather than plugged into model_loader.py/tile_processor.py,
which are hardcoded to Keras/TensorFlow — this avoids touching code that
Tree Crown Detection and Tillage Line Detection depend on in production.

Ported from the training project's notebooks (unet_03_inferencia.ipynb,
unet_04b_poligonizar_simple.ipynb) and its src/rodal_*.py modules — the
"simple" postprocessing path specifically (no road detection, no
skeletonization, no corridor heuristics — see model.json's note).

Runs on the ORIGINAL uploaded raster (users/{clerk_id}/rasters/{file_id}.ext),
not the platform's EPSG:3857 display COG — the model was trained at a fixed
0.5m ground sample distance in a projected metric CRS (UTM), and Web
Mercator's scale factor varies with latitude, which would silently distort
each 128px tile's real-world footprint relative to training. Only the
final polygon output is reprojected, for map display.
"""

import logging
from pathlib import Path

import numpy as np
import rasterio
from rasterio.windows import Window
from rasterio.features import shapes
from shapely.geometry import Polygon, MultiPolygon, shape
import geopandas as gpd
from skimage.morphology import remove_small_objects

import db
import geo_utils

log = logging.getLogger(__name__)

GCS_BUCKET = __import__("os").getenv("GCS_BUCKET", "timbermap-data")

BAND_ORDER = "BGRNIR"  # SkySat/Planet Labs convention the checkpoint was trained on
TILE_SIZE = 128
OVERLAP = 96  # stride 32 — heavy overlap, deliberately: more averaging, smoother edges

MIN_POLYGON_AREA_M2 = 500
MIN_HOLE_AREA_M2 = 300
PRESERVE_HOLE_ELONGATION = True
HOLE_MIN_ELONGATION = 4.0
HOLE_MIN_LENGTH_M = 30.0
SMOOTH_ITERATIONS = 10
SIMPLIFY_TOL_M = 0.3

_model_cache: dict = {}  # {model_id: {"model", "device", "mean", "std", "threshold"}}


# ── Model definition (mirrors the training project's rodal_model.py) ───────────

def _best_device():
    import torch
    if torch.cuda.is_available():
        return "cuda"
    return "cpu"  # Cloud Run has no MPS; CPU is fine for this small a network


def _norm_layer(channels: int, norm: str = "batch"):
    import torch.nn as nn
    norm = norm.lower()
    if norm == "group":
        for groups in (8, 4, 2):
            if channels % groups == 0:
                return nn.GroupNorm(groups, channels)
        return nn.GroupNorm(1, channels)
    return nn.BatchNorm2d(channels)


def _build_light_unet(ckpt: dict):
    import torch
    import torch.nn as nn
    import torch.nn.functional as F

    class DoubleConv(nn.Module):
        def __init__(self, in_ch, out_ch, dropout=0.0, norm="batch", residual=False):
            super().__init__()
            self.residual = residual
            layers = [
                nn.Conv2d(in_ch, out_ch, 3, padding=1, bias=False),
                _norm_layer(out_ch, norm), nn.ReLU(inplace=True),
            ]
            if dropout > 0:
                layers.append(nn.Dropout2d(dropout))
            layers += [
                nn.Conv2d(out_ch, out_ch, 3, padding=1, bias=False),
                _norm_layer(out_ch, norm), nn.ReLU(inplace=True),
            ]
            self.net = nn.Sequential(*layers)
            self.proj = nn.Identity()
            if residual and in_ch != out_ch:
                self.proj = nn.Conv2d(in_ch, out_ch, kernel_size=1, bias=False)
            self.act = nn.ReLU(inplace=True)

        def forward(self, x):
            y = self.net(x)
            if self.residual:
                y = self.act(y + self.proj(x))
            return y

    class LightUNet(nn.Module):
        def __init__(self, in_channels, features, bottleneck, dropout, out_channels, norm, residual):
            super().__init__()
            self.pool = nn.MaxPool2d(2)
            self.encoders = nn.ModuleList()
            prev = in_channels
            for feat in features:
                self.encoders.append(DoubleConv(prev, feat, norm=norm, residual=residual))
                prev = feat
            self.bottleneck = DoubleConv(features[-1], bottleneck, dropout=dropout, norm=norm, residual=residual)
            self.decoders = nn.ModuleList()
            dec_in = bottleneck
            for feat in reversed(features):
                dec_dropout = dropout if feat >= 64 else 0.0
                self.decoders.append(DoubleConv(dec_in + feat, feat, dropout=dec_dropout, norm=norm, residual=residual))
                dec_in = feat
            self.head = nn.Conv2d(features[0], out_channels, kernel_size=1)

        def forward(self, x):
            skips = []
            for enc in self.encoders:
                x = enc(x)
                skips.append(x)
                x = self.pool(x)
            x = self.bottleneck(x)
            for dec, skip in zip(self.decoders, reversed(skips)):
                x = F.interpolate(x, size=skip.shape[2:], mode="bilinear", align_corners=False)
                x = dec(torch.cat([skip, x], dim=1))
            return self.head(x)

    model = LightUNet(
        in_channels=int(ckpt.get("in_channels", 4)),
        features=list(ckpt.get("features", [16, 32, 64])),
        bottleneck=int(ckpt.get("bottleneck", 128)),
        dropout=float(ckpt.get("dropout", 0.0)),
        out_channels=int(ckpt.get("out_channels", 1)),
        norm=str(ckpt.get("norm", "batch")),
        residual=bool(ckpt.get("residual", False)),
    )
    model.load_state_dict(ckpt["model_state"])
    return model


def _load_model(model_id: str, artifacts: list[dict]):
    if model_id in _model_cache:
        return _model_cache[model_id]

    import torch

    weights_art = next((a for a in artifacts if a["artifact_key"] == "weights_pth"), None)
    if not weights_art:
        raise ValueError(f"No 'weights_pth' artifact found for model {model_id}")

    local_path = f"/tmp/model_{model_id}_weights.pth"
    geo_utils.download_from_gcs(weights_art["gcs_path"], local_path)

    device = _best_device()
    ckpt = torch.load(local_path, map_location=device, weights_only=False)
    model = _build_light_unet(ckpt).to(device).eval()

    mean = np.array(ckpt["img_mean"], dtype=np.float32)
    std = np.maximum(np.array(ckpt["img_std"], dtype=np.float32), 1e-6)
    threshold = float(ckpt.get("threshold", 0.5))

    log.info("Stand delineation model loaded: device=%s epoch=%s val_iou=%s threshold=%.2f",
             device, ckpt.get("epoch"), ckpt.get("val_iou"), threshold)

    loaded = {"model": model, "device": device, "mean": mean, "std": std, "threshold": threshold}
    _model_cache[model_id] = loaded
    return loaded


# ── Tiled inference (mirrors rodal_inference.py) ────────────────────────────────

def _tile_starts(length: int, tile_size: int, stride: int) -> list[int]:
    starts = list(range(0, max(length - tile_size, 0) + 1, stride))
    last = max(length - tile_size, 0)
    if not starts or starts[-1] != last:
        starts.append(last)
    return sorted(set(starts))


def _cosine_weight(tile_size: int) -> np.ndarray:
    one_d = np.hanning(tile_size).astype(np.float32)
    one_d = np.maximum(one_d, 0.05)
    return np.outer(one_d, one_d).astype(np.float32)


class JobCancelled(Exception):
    pass


def _infer_tiled(tif_path: str, model, mean, std, device, tile_size, overlap,
                  progress_callback=None, cancel_check=None, nodata_skip_frac: float = 0.90):
    import torch

    stride = tile_size - overlap
    weight = _cosine_weight(tile_size)

    with rasterio.open(tif_path) as src:
        height, width = src.height, src.width
        transform = src.transform
        crs = src.crs
        nodata = src.nodata if src.nodata is not None else 0
        y_starts = _tile_starts(height, tile_size, stride)
        x_starts = _tile_starts(width, tile_size, stride)

        prob_sum = np.zeros((height, width), dtype=np.float32)
        weight_sum = np.zeros((height, width), dtype=np.float32)
        n_tiles = len(y_starts) * len(x_starts)
        done = 0

        for y0 in y_starts:
            for x0 in x_starts:
                # A job cancelled mid-run must actually stop processing —
                # not just get marked cancelled in the DB while this loop
                # keeps occupying the worker's single instance (max-instances=1)
                # for however long the rest of inference takes.
                if cancel_check and done % 25 == 0 and cancel_check():
                    raise JobCancelled()

                tile = src.read(window=Window(x0, y0, tile_size, tile_size)).transpose(1, 2, 0)
                valid = tile[:, :, 0] != nodata
                if valid.mean() < (1.0 - nodata_skip_frac):
                    done += 1
                    if progress_callback:
                        progress_callback(done, n_tiles)
                    continue

                inp = ((tile.astype(np.float32) - mean) / std).transpose(2, 0, 1)
                tensor = torch.from_numpy(inp).unsqueeze(0).to(device)
                with torch.no_grad():
                    prob = torch.sigmoid(model(tensor)).squeeze().detach().cpu().numpy().astype(np.float32)

                ys = slice(y0, y0 + tile_size)
                xs = slice(x0, x0 + tile_size)
                prob_sum[ys, xs] += prob * weight
                weight_sum[ys, xs] += weight

                done += 1
                if progress_callback:
                    progress_callback(done, n_tiles)

    prob = prob_sum / np.maximum(weight_sum, 1e-6)
    prob[weight_sum == 0] = 0
    return prob, transform, crs


# ── Vectorization (the "simple" subset of rodal_vectorize.py) ──────────────────

def _probability_to_mask(prob: np.ndarray, threshold: float, pixel_res_m: float) -> np.ndarray:
    mask = prob >= threshold
    min_px = max(int(MIN_POLYGON_AREA_M2 / pixel_res_m ** 2), 10)
    return remove_small_objects(mask, max_size=max(min_px - 1, 0))


def _chaikin_ring(coords, iterations: int, max_points: int = 50000):
    pts = [(float(x), float(y)) for x, y, *_ in coords]
    if len(pts) < 4:
        return pts
    if pts[0] == pts[-1]:
        pts = pts[:-1]
    for _ in range(max(iterations, 0)):
        if len(pts) * 2 > max_points:
            break
        smoothed = []
        for p0, p1 in zip(pts, pts[1:] + pts[:1]):
            q = (0.75 * p0[0] + 0.25 * p1[0], 0.75 * p0[1] + 0.25 * p1[1])
            r = (0.25 * p0[0] + 0.75 * p1[0], 0.25 * p0[1] + 0.75 * p1[1])
            smoothed.extend([q, r])
        pts = smoothed
    pts.append(pts[0])
    return pts


def _smooth_geometry(geom, iterations: int):
    if iterations <= 0 or geom is None or geom.is_empty:
        return geom
    if isinstance(geom, Polygon):
        try:
            exterior = _chaikin_ring(geom.exterior.coords, iterations)
            interiors = [_chaikin_ring(r.coords, iterations) for r in geom.interiors if len(r.coords) >= 4]
            smoothed = Polygon(exterior, interiors)
            return smoothed.buffer(0) if not smoothed.is_valid else smoothed
        except Exception:
            return geom
    if isinstance(geom, MultiPolygon):
        parts = [p for p in (_smooth_geometry(g, iterations) for g in geom.geoms) if p and not p.is_empty]
        return MultiPolygon(parts) if parts else geom
    return geom


def _polygon_long_side_m(geom) -> float:
    minx, miny, maxx, maxy = geom.bounds
    return max(maxx - minx, maxy - miny)


def _polygon_bbox_elongation(geom) -> float:
    minx, miny, maxx, maxy = geom.bounds
    w, h = max(maxx - minx, 1e-6), max(maxy - miny, 1e-6)
    return max(w, h) / max(min(w, h), 1e-6)


def _remove_small_holes(geom):
    if MIN_HOLE_AREA_M2 <= 0 or geom is None or geom.is_empty:
        return geom
    if isinstance(geom, Polygon):
        keep = []
        for ring in geom.interiors:
            hole = Polygon(ring)
            if not hole.is_valid:
                hole = hole.buffer(0)
            if hole.is_empty:
                continue
            preserve = (PRESERVE_HOLE_ELONGATION and hole.area > 0
                        and _polygon_bbox_elongation(hole) >= HOLE_MIN_ELONGATION
                        and _polygon_long_side_m(hole) >= HOLE_MIN_LENGTH_M)
            if hole.area >= MIN_HOLE_AREA_M2 or preserve:
                keep.append(ring.coords)
        cleaned = Polygon(geom.exterior.coords, keep)
        return cleaned.buffer(0) if not cleaned.is_valid else cleaned
    if isinstance(geom, MultiPolygon):
        parts = [p for p in (_remove_small_holes(g) for g in geom.geoms) if p and not p.is_empty]
        return MultiPolygon(parts) if parts else geom
    return geom


def _mask_to_polygons(mask: np.ndarray, transform, crs) -> gpd.GeoDataFrame:
    mask8 = mask.astype(np.uint8)
    polygons = [shape(geom) for geom, val in shapes(mask8, transform=transform) if val == 1]
    if not polygons:
        return gpd.GeoDataFrame({"rodal_id": [], "area_m2": []}, geometry=[], crs=crs)

    gdf = gpd.GeoDataFrame(geometry=polygons, crs=crs)
    gdf["area_m2"] = gdf.geometry.area
    gdf = gdf[gdf["area_m2"] >= MIN_POLYGON_AREA_M2].copy()
    if gdf.empty:
        return gpd.GeoDataFrame({"rodal_id": [], "area_m2": []}, geometry=[], crs=crs)

    gdf["geometry"] = gdf.geometry.apply(_remove_small_holes)
    if SMOOTH_ITERATIONS > 0:
        gdf["geometry"] = gdf.geometry.apply(lambda g: _smooth_geometry(g, SMOOTH_ITERATIONS))
    if SIMPLIFY_TOL_M > 0:
        gdf["geometry"] = gdf.geometry.simplify(SIMPLIFY_TOL_M, preserve_topology=True)
    gdf["geometry"] = gdf.geometry.apply(_remove_small_holes)

    gdf = gdf[~gdf.geometry.is_empty].copy()
    gdf["area_m2"] = gdf.geometry.area.round(1)
    gdf = gdf[gdf["area_m2"] >= MIN_POLYGON_AREA_M2].reset_index(drop=True)
    gdf["rodal_id"] = np.arange(1, len(gdf) + 1)
    return gdf[["rodal_id", "area_m2", "geometry"]]


# ── Orchestration ────────────────────────────────────────────────────────────

async def run_pipeline(job_id: str, model_id: str, image_id: str,
                        vector_id: str | None, params: dict):
    db.update_job_status(job_id, "running", "Loading model...")

    model_row = db.get_model(model_id)
    artifacts = db.get_model_artifacts(model_id)
    loaded = _load_model(model_id, artifacts)

    db.update_job_status(job_id, "running", "Downloading original image...")
    image_record = db.get_image(image_id)
    clerk_id = image_record["clerk_id"]

    # Deliberately the ORIGINAL raw upload (images.gcs_path — never
    # rewritten after ingest, only the derived cogs/ objects are), not the
    # platform's EPSG:3857 display COG — see module docstring.
    local_image = f"/tmp/{job_id}_input.tif"
    geo_utils.download_from_gcs(image_record["gcs_path"], local_image)

    required_gsd_cm = float(model_row.get("required_gsd_cm") or 50)
    local_image, preprocessing_info = geo_utils.resample_to_gsd_if_needed(
        local_image, required_gsd_cm, job_id,
    )
    if preprocessing_info["resampled"]:
        db.update_job_status(
            job_id, "running",
            f"Resampling {preprocessing_info['from_gsd_cm']}cm/px → {preprocessing_info['to_gsd_cm']}cm/px...",
        )

    aoi_geojson = (params or {}).get("aoi_geojson")
    if aoi_geojson:
        import json as _json
        db.update_job_status(job_id, "running", "Applying AOI clip (GeoJSON)...")
        geojson_path = f"/tmp/{job_id}_aoi.geojson"
        gj_data = aoi_geojson if isinstance(aoi_geojson, dict) else _json.loads(aoi_geojson)
        with open(geojson_path, "w") as f:
            _json.dump(gj_data, f)
        aoi_shp = geo_utils.geojson_to_shp(geojson_path, job_id)
        local_image = geo_utils.clip_raster_to_vector(local_image, aoi_shp, job_id)
    elif vector_id:
        db.update_job_status(job_id, "running", "Applying AOI clip...")
        vector_record = db.get_vector(vector_id)
        aoi_shp = geo_utils.extract_vector_to_shp(vector_record["gcs_path"], job_id)
        local_image = geo_utils.clip_raster_to_vector(local_image, aoi_shp, job_id)

    if db.is_cancelled(job_id):
        return

    with rasterio.open(local_image) as src:
        if src.count < 4:
            raise ValueError(f"This model needs 4 bands (BGR+NIR) — the image has {src.count}.")

    db.update_job_status(job_id, "running", "[1/2] Inference — 0%")
    _last_pct = [-1]

    def _progress(done, total):
        pct = int(done / total * 100)
        milestone = (pct // 5) * 5
        if milestone > _last_pct[0]:
            _last_pct[0] = milestone
            db.update_job_status(job_id, "running", f"[1/2] Inference — {milestone}%")

    try:
        prob, transform, crs = _infer_tiled(
            local_image, loaded["model"], loaded["mean"], loaded["std"], loaded["device"],
            tile_size=TILE_SIZE, overlap=OVERLAP, progress_callback=_progress,
            cancel_check=lambda: db.is_cancelled(job_id),
        )
    except JobCancelled:
        log.info("Job %s cancelled during inference", job_id)
        return

    if db.is_cancelled(job_id):
        return
    db.update_job_status(job_id, "running", "[2/2] Delineating stands...")

    pixel_res_m = abs(transform.a)
    mask = _probability_to_mask(prob, loaded["threshold"], pixel_res_m)
    gdf = _mask_to_polygons(mask, transform, crs)

    total_area_ha = float(gdf["area_m2"].sum()) / 10000 if len(gdf) else 0.0
    stand_count = len(gdf)

    db.update_job_status(job_id, "running", "Uploading results...")

    src_epsg = crs.to_epsg() if crs else None
    bbox = geo_utils.get_bbox_4326(local_image)

    if stand_count > 0:
        shp_path = f"/tmp/{job_id}_stands.shp"
        zip_path = f"/tmp/{job_id}_stands.zip"
        gdf.to_file(shp_path)
        geo_utils.zip_shapefile(shp_path, zip_path)
        zip_gcs = f"users/{clerk_id}/jobs/{job_id}/stands.zip"
        geo_utils.upload_to_gcs(zip_path, zip_gcs)
        db.insert_job_output(
            job_id=job_id, output_type="shapefile", label="Stand boundaries (shapefile)",
            gcs_path=zip_gcs, file_size=Path(zip_path).stat().st_size,
            is_visualizable=False, layer_type=None,
        )

    summary = {
        "stand_count": stand_count,
        "total_area_ha": round(total_area_ha, 2),
        "threshold": loaded["threshold"],
        "source_epsg": src_epsg,
        "preprocessing": preprocessing_info,
        "bbox": bbox,
    }
    db.update_job_summary(job_id, summary)
    log.info("Stand delineation complete — job=%s stands=%d area=%.1fha",
              job_id, stand_count, total_area_ha)

    import os as _os
    cleanup_paths = [local_image]
    if stand_count > 0:
        cleanup_paths += [shp_path, zip_path]
    for p in cleanup_paths:
        try:
            _os.remove(p)
        except OSError:
            pass
