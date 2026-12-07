import logging
import re
from osgeo import osr

import db
import geo_utils
import model_loader
import tile_processor
import stand_delineation_pipeline
from runners import blob_detection, hough_lines

log = logging.getLogger(__name__)

# Drone-survey exports often bake the tool's own boilerplate into the
# filename — Pix4D/Agisoft's "transparent_mosaic", a Spanish workflow's
# "ortomosaico" — which then leaks into every output filename this pipeline
# generates (e.g. "Pepe_ortomosaico_rodal.shp"). Strip those words so outputs
# read as the field/project name instead, e.g. "Pepe_rodal.shp". Split on
# separators and drop matching tokens, rather than a regex with \b — "_" (the
# separator these filenames actually use) counts as a word character, so \b
# never matches on either side of it.
_NOISE_WORDS = {"ortomosaico", "transparent", "mosaic"}
_SEP_RE = re.compile(r"[\s_\-]+")
# Pix4D/Agisoft append "group1", "group2"... when a project splits into
# several output tiles — same boilerplate as "transparent_mosaic", just
# numbered, so match the pattern rather than hardcode one number.
_GROUP_RE = re.compile(r"(?i)^group\d+$")


def _clean_image_name(name: str) -> str:
    parts = [p for p in _SEP_RE.split(name) if p]
    kept = [p for p in parts if p.lower() not in _NOISE_WORDS and not _GROUP_RE.match(p)]
    return "_".join(kept) if kept else name

# Maps pipeline_type → runner module
RUNNERS = {
    "blob_detection":      blob_detection,
    "hough_lines":         hough_lines,
    # "Conteo V2" — same blob-detection runner (it only cares about the
    # probability raster it's handed), the only difference is which
    # tile_processor function built that raster. See phase 1 below.
    "blob_detection_dual": blob_detection,
}

# pipeline_types that run inference on 4 shifted grids and merge them with
# a Hann-weighted average instead of the normal single pass — see
# tile_processor.run_multi_pass_tile_inference for why.
MULTI_PASS_PIPELINES = {"blob_detection_dual"}

# pipeline_types handled entirely by their own module instead of the
# Keras phase-1/phase-2 flow below (different framework — see
# stand_delineation_pipeline.py's module docstring for why it's kept
# fully separate rather than plugged into model_loader/tile_processor).
STANDALONE_PIPELINES = {
    "stand_delineation": stand_delineation_pipeline.run_pipeline,
}


def _run_phase2(job_id: str, pipeline_type: str, prob_raster: str,
                 aoi_shp: str | None, epsg: int, geo_info: dict, clerk_id: str,
                 image_name: str, phase2_cfg: dict, params: dict,
                 extra_cfg: dict | None = None):
    """Shared by run_pipeline and run_pipeline_reuse_prob — everything from
    'hand the probability raster to the pipeline_type's runner' onward."""
    runner = RUNNERS.get(pipeline_type)
    if not runner:
        raise ValueError(f"Unknown pipeline_type: {pipeline_type}")

    db.update_job_status(job_id, "running", "[2/2] Counting — 0%")

    # Merge user params into phase2_cfg (user can override blob detector params, etc.)
    # Strip internal params before passing to runner
    _user_params  = {k: v for k, v in (params or {}).items() if k not in ("aoi_geojson", "override_gsd_cm")}
    effective_cfg = {**phase2_cfg, **_user_params, **(extra_cfg or {})}

    import inspect as _inspect
    _runner_params = _inspect.signature(runner.run).parameters
    _run_kwargs = dict(
        job_id      = job_id,
        prob_raster = prob_raster,
        cfg         = effective_cfg,
        aoi_shp     = aoi_shp,
        epsg        = epsg,
        geo_info    = geo_info,
        clerk_id    = clerk_id,
    )
    if "image_name" in _runner_params:
        _run_kwargs["image_name"] = image_name

    if "progress_callback" in _runner_params:
        _last_phase2_pct = [-1]
        def _phase2_cb(done, total):
            pct = int(done / total * 100)
            milestone = (pct // 10) * 10
            if milestone > _last_phase2_pct[0]:
                _last_phase2_pct[0] = milestone
                db.update_job_status(job_id, "running", f"[2/2] Counting — {milestone}%")
        _run_kwargs["progress_callback"] = _phase2_cb

    return runner.run(**_run_kwargs)


async def run_pipeline_reuse_prob(job_id: str, model_id: str, image_id: str,
                                   vector_id: str | None, params: dict, source_job_id: str):
    """
    Re-runs ONLY phase 2 (detection/post-processing) against a probability
    raster an earlier job (source_job_id) already generated — for re-tuning
    detection (new blob detector, new cfg) without repeating phase 1's
    expensive inference. Downloads the source raster straight from GCS at
    the deterministic path phase 1 always writes it to
    (users/{image_owner_clerk_id}/jobs/{source_job_id}/{image_name}_probabilidad.tif)
    rather than through source_job_id's own job_outputs row — built to work
    around a real case of that row going missing despite the GCS object and
    the rest of that job's outputs existing fine (investigated 2026-10-21,
    root cause not found, but every such job still has its files on GCS,
    just no catalog row pointing at them).
    """
    model = db.get_model(model_id)
    db.update_job_status(job_id, "running", "Reusing existing probability raster...")

    image_record = db.get_image(image_id)
    image_name   = _clean_image_name(image_record["filename"].rsplit(".", 1)[0])
    clerk_id     = image_record["clerk_id"]

    source_prob_gcs = f"users/{clerk_id}/jobs/{source_job_id}/{image_name}_probabilidad.tif"
    prob_raster     = f"/tmp/{job_id}_probabilities.tif"
    geo_utils.download_from_gcs(source_prob_gcs, prob_raster)

    epsg     = tile_processor.get_epsg(prob_raster)
    geo_info = tile_processor.get_geotransform_info(prob_raster)

    aoi_shp = None
    if vector_id:
        db.update_job_status(job_id, "running", "Loading AOI...")
        vector_record = db.get_vector(vector_id)
        aoi_shp = geo_utils.extract_vector_to_shp(vector_record["gcs_path"], job_id)

    if db.is_cancelled(job_id):
        log.info("Job %s was cancelled before phase 2", job_id)
        return

    pipeline_type = model.get("pipeline_type", "blob_detection")
    phase2_cfg    = model.get("phase2_config") or {}

    _, summary = _run_phase2(job_id, pipeline_type, prob_raster, aoi_shp, epsg, geo_info,
                              clerk_id, image_name, phase2_cfg, params)

    summary["reprocessed_from_job"] = source_job_id
    db.update_job_summary(job_id, summary)
    log.info("Reprocess complete — job=%s source=%s summary=%s", job_id, source_job_id, summary)

    import os as _os
    try:
        _os.remove(prob_raster)
    except OSError:
        pass


async def run_pipeline(job_id: str, model_id: str, image_id: str,
                       vector_id: str | None, params: dict):
    """
    Full ML pipeline orchestrator.
    1. Load model artifacts (cached)
    2. Download image from GCS
    3. Optional: clip to AOI
    4. Phase 1: tile inference → probabilities raster
    5. Phase 2: pipeline-specific post-processing
    6. Register outputs in DB
    """
    model = db.get_model(model_id)
    standalone = STANDALONE_PIPELINES.get(model.get("pipeline_type"))
    if standalone:
        await standalone(job_id, model_id, image_id, vector_id, params)
        return

    db.update_job_status(job_id, "running", "Loading model artifacts...")

    # ── 1. Load model config + artifacts ─────────────────────────────────────
    artifacts = db.get_model_artifacts(model_id)

    if not artifacts:
        raise ValueError(f"No artifacts found for model {model_id}. "
                         "Upload weights, means and stds via superadmin first.")

    inf_cfg   = model.get("inference_config") or {}
    phase2_cfg = model.get("phase2_config") or {}
    pipeline_type = model.get("pipeline_type", "blob_detection")

    tile_size       = int(inf_cfg.get("tile_size", 250))
    model_input_size = int(inf_cfg.get("model_input_size", 250))
    n_bands         = int(inf_cfg.get("n_bands", 3))
    n_output_bands  = int(inf_cfg.get("n_output_bands", 1))

    loaded = model_loader.load_model_artifacts(model_id, artifacts)
    keras_model = loaded["model"]
    means       = loaded["means"]
    stds        = loaded["stds"]

    # ── 2. Download image ─────────────────────────────────────────────────────
    db.update_job_status(job_id, "running", "Downloading image...")
    image_record = db.get_image(image_id)
    image_name   = _clean_image_name(image_record["filename"].rsplit(".", 1)[0])  # "demo4" from "demo4.tif"
    clerk_id     = image_record["clerk_id"]
    local_image  = f"/tmp/{job_id}_input.tif"

    # The standard cogs/ path is always reprojected to EPSG:3857 for map
    # rendering, and Web Mercator's scale factor varies with latitude
    # (1/cos(lat) — ~1.19-1.22x at Uruguay's latitude) — treating its affine
    # transform's pixel size as true ground metres silently distorts by that
    # same factor. This used to only be worked around for hough_lines, which
    # reports a real-world DISTANCE as its actual deliverable — but
    # blob_detection is hit just as hard: its GSD-matching resample (2b,
    # right below) targets the model's trained resolution in these same
    # distorted units, so "resampled to 10cm" was actually ~8cm of true
    # ground GSD at this latitude, feeding the model finer imagery than it
    # was trained on and inflating detections. Same GSD-fidelity issue
    # stand_delineation_pipeline.py already works around by using the
    # original upload — every pipeline sharing this generic Keras phase-1/2
    # flow needs the same fix, not just hough_lines.
    geo_utils.download_from_gcs(image_record["gcs_path"], local_image)

    # ── 2b. Match the model's trained GSD ─────────────────────────────────────
    # Models are trained at a specific ground sample distance — feeding them
    # imagery off by more than a few % degrades results silently. Resample
    # once here (before the AOI clip, so the clip's own bounds don't need
    # adjusting) rather than per-tile inside inference.
    preprocessing_info = {"resampled": False}
    native_gsd_cm   = model.get("required_gsd_cm")
    # Per-job experiment override (e.g. testing a model trained at 10cm on
    # 5cm imagery to see if finer resolution resolves crowns that blurred
    # together at the native GSD) — never set on the model itself, so every
    # other job through this model keeps resampling to native_gsd_cm as before.
    override_gsd_cm = (params or {}).get("override_gsd_cm")
    required_gsd_cm = float(override_gsd_cm) if override_gsd_cm else native_gsd_cm
    if required_gsd_cm:
        db.update_job_status(job_id, "running", "Checking image resolution...")
        local_image, preprocessing_info = geo_utils.resample_to_gsd_if_needed(
            local_image, float(required_gsd_cm), job_id,
        )
        if preprocessing_info["resampled"]:
            db.update_job_status(
                job_id, "running",
                f"Resampling {preprocessing_info['from_gsd_cm']}cm/px → {preprocessing_info['to_gsd_cm']}cm/px...",
            )

    # ── 3. Optional AOI clip ──────────────────────────────────────────────────
    aoi_shp = None

    # Priority: inline GeoJSON > vector_id from DB
    aoi_geojson = (params or {}).get("aoi_geojson")

    if aoi_geojson:
        import json as _json
        db.update_job_status(job_id, "running", "Applying AOI clip (GeoJSON)...")
        geojson_path = f"/tmp/{job_id}_aoi.geojson"
        geojson_data = aoi_geojson if isinstance(aoi_geojson, dict) else _json.loads(aoi_geojson)
        with open(geojson_path, "w") as _f:
            _json.dump(geojson_data, _f)
        aoi_shp = geo_utils.geojson_to_shp(geojson_path, job_id)
        local_image = geo_utils.clip_raster_to_vector(local_image, aoi_shp, job_id)
        log.info("Clipped image to inline GeoJSON AOI: %s", local_image)

    elif vector_id:
        db.update_job_status(job_id, "running", "Applying AOI clip...")
        vector_record = db.get_vector(vector_id)
        try:
            aoi_shp = geo_utils.extract_vector_to_shp(vector_record["gcs_path"], job_id)
        except Exception as gcs_err:
            log.warning("GCS download failed for vector %s (%s): %s — falling back to DB geometry",
                        vector_id, vector_record["gcs_path"], gcs_err)
            import json as _json
            geojson_fc = db.get_vector_geojson(vector_id)
            geojson_path = f"/tmp/{job_id}_aoi_db.geojson"
            with open(geojson_path, "w") as _f:
                _json.dump(geojson_fc, _f)
            aoi_shp = geo_utils.geojson_to_shp(geojson_path, job_id)
        local_image = geo_utils.clip_raster_to_vector(local_image, aoi_shp, job_id)
        log.info("Clipped image to vector AOI: %s", local_image)

    # clip_raster_to_vector only crops to the AOI's bounding box, which can
    # still hold a lot of dead space for an irregular or elongated shape —
    # this builds the actual polygon in pixel space so phase 1 below can
    # skip tiles with zero overlap instead of paying full inference cost
    # for pixels the final AOI clip would discard anyway. Non-fatal: a
    # build failure just disables the skip, not the job.
    aoi_geom_px = None
    if aoi_shp:
        try:
            aoi_geom_px = geo_utils.build_aoi_pixel_geom(aoi_shp, local_image, job_id)
        except Exception as e:
            log.warning("Could not build AOI pixel geometry — tile-skip optimization disabled: %s", e)

    # ── 4. Phase 1: tile inference ────────────────────────────────────────────
    if db.is_cancelled(job_id):
        log.info("Job %s was cancelled before inference", job_id)
        return
    db.update_job_status(job_id, "running", "Running model inference...")

    _last_pct_written = [-1]

    def progress_cb(done, total):
        pct = int(done / total * 100)
        log.info("Inference progress: %d/%d tiles (%d%%)", done, total, pct)
        milestone = (pct // 5) * 5
        if milestone > _last_pct_written[0]:
            _last_pct_written[0] = milestone
            db.update_job_status(job_id, "running", f"[1/2] Inference — {milestone}%")

    inference_fn = (tile_processor.run_multi_pass_tile_inference
                     if pipeline_type in MULTI_PASS_PIPELINES
                     else tile_processor.run_tile_inference)
    prob_raster = inference_fn(
        src_path        = local_image,
        model           = keras_model,
        means           = means,
        stds            = stds,
        tile_size       = tile_size,
        model_input_size = model_input_size,
        n_bands         = n_bands,
        n_output_bands  = n_output_bands,
        job_id          = job_id,
        progress_callback = progress_cb,
        aoi_geom        = aoi_geom_px,
    )

    # ── 5. Get geo info for runners ───────────────────────────────────────────
    epsg     = tile_processor.get_epsg(local_image)
    geo_info = tile_processor.get_geotransform_info(local_image)

    # ── 6. Phase 2: pipeline-specific post-processing ─────────────────────────
    if db.is_cancelled(job_id):
        log.info("Job %s was cancelled before phase 2", job_id)
        return

    extra_cfg = {}
    if override_gsd_cm and native_gsd_cm:
        # Pixel-space blob-detector thresholds (min_area, min_dist_between_blobs)
        # were tuned for native_gsd_cm — rescale them so they keep the same
        # real-world meaning at the overridden GSD instead of silently
        # becoming more/less permissive just because the pixel grid changed.
        extra_cfg["_gsd_scale"] = float(native_gsd_cm) / float(override_gsd_cm)

    _, summary = _run_phase2(job_id, pipeline_type, prob_raster, aoi_shp, epsg, geo_info,
                              clerk_id, image_name, phase2_cfg, params, extra_cfg=extra_cfg)

    # ── 7. Finalize ───────────────────────────────────────────────────────────
    summary["preprocessing"] = preprocessing_info
    # Exact phase-1 tiling grid (after GSD resample + AOI bbox clip) — the
    # in-app annotation tool (apps/api/annotation_grid.py) reads this to draw
    # the SAME 250px cells the model saw. Older jobs without it fall back to
    # reconstructing the grid from the source raster header.
    summary["tile_grid"] = {
        "epsg": epsg,
        "origin_x": geo_info["ulx"], "origin_y": geo_info["uly"],
        "res_x": geo_info["pixel_size_x"], "res_y": geo_info["pixel_size_y"],
        "width": geo_info["width"], "height": geo_info["height"],
        "tile_size": tile_size,
    }
    db.update_job_summary(job_id, summary)
    log.info("Pipeline complete — job=%s summary=%s", job_id, summary)

    # ── 8. Cleanup temp files ─────────────────────────────────────────────────
    import os as _os
    for _path in [local_image, prob_raster]:
        try:
            _os.remove(_path)
        except OSError:
            pass
