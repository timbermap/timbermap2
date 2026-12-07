"""
workers/raster/main.py
Raster ingest + COG worker — memory-optimized via GDAL disk-based processing.
For large files (>1GB): reads directly from GCS via /vsigs/ without downloading.
"""

import os
import json
import math
import logging
import tempfile
import numpy as np
from fastapi import FastAPI, HTTPException, BackgroundTasks
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel
from typing import Optional
from dotenv import load_dotenv
from google.cloud import storage, pubsub_v1
import psycopg2
import psycopg2.extras

from ingest_errors import friendly_ingest_error, validate_georeferencing

load_dotenv()

app = FastAPI(title="Timbermap Raster Worker")

GCS_BUCKET     = os.getenv("GCS_BUCKET", "timbermap-data")
GCP_PROJECT    = os.getenv("GCP_PROJECT", "timbermap-prod")

# Configure GDAL for GCS access via /vsigs/ using GCE metadata server
from osgeo import gdal as _gdal
_gdal.UseExceptions()
_gdal.SetConfigOption("CPL_VSIL_USE_TEMP_FILE_FOR_RANDOM_WRITE", "YES")
_gdal.SetConfigOption("GDAL_HTTP_TIMEOUT", "120")
_gdal.SetConfigOption("CPL_GCE_CREDENTIALS_URL",
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token")

# Files larger than this are processed directly from GCS via /vsigs/
LARGE_FILE_THRESHOLD_BYTES = 500 * 1024 * 1024  # 500 MB


# ── DB helpers ────────────────────────────────────────────────────────────────

def get_conn():
    return psycopg2.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=os.getenv("DB_PORT", 5432),
        dbname=os.getenv("DB_NAME", "timbermap"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD"),
        cursor_factory=psycopg2.extras.RealDictCursor,
    )


_jobs_updated_at_ensured = False

def ensure_jobs_updated_at_column():
    """updated_at is a heartbeat, not a created/started timestamp — every
    progress write (update_job, below) bumps it. Lets fail_stale_running_jobs
    key off silence duration instead of total runtime, so a job that's still
    actively reporting progress is never killed no matter how long it's been
    running, while a genuinely dead one (no write in 30min) is caught fast."""
    global _jobs_updated_at_ensured
    if _jobs_updated_at_ensured:
        return
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS updated_at timestamptz")
    conn.commit()
    cur.close()
    conn.close()
    _jobs_updated_at_ensured = True


def update_job(job_id: str, status: str, message: str):
    ensure_jobs_updated_at_column()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE jobs
        SET status      = %s,
            message     = %s,
            started_at  = CASE WHEN status = 'queued' THEN NOW() ELSE started_at END,
            finished_at = CASE WHEN %s IN ('done','failed') THEN NOW() ELSE NULL END,
            updated_at  = NOW()
        WHERE id = %s
        """,
        (status, message, status, job_id),
    )
    conn.commit()
    cur.close()
    conn.close()


def get_image_name(image_id: str) -> str:
    """Filename stem (no extension) — used to prefix output labels/filenames
    so a client with several jobs running can tell which output belongs to
    which image, instead of a generic label repeated across every job."""
    try:
        conn = get_conn()
        cur  = conn.cursor()
        cur.execute("SELECT filename FROM images WHERE id = %s", (image_id,))
        row  = cur.fetchone()
        cur.close(); conn.close()
        if row and row["filename"]:
            return row["filename"].rsplit(".", 1)[0]
    except Exception:
        pass
    return "output"


def is_cancelled(job_id: str) -> bool:
    try:
        conn = get_conn()
        cur  = conn.cursor()
        cur.execute("SELECT status FROM jobs WHERE id = %s", (job_id,))
        row  = cur.fetchone()
        cur.close(); conn.close()
        return bool(row and row["status"] == "cancelled")
    except Exception:
        return False


def get_job_status(job_id: str) -> Optional[str]:
    conn = get_conn()
    cur  = conn.cursor()
    cur.execute("SELECT status FROM jobs WHERE id = %s", (job_id,))
    row  = cur.fetchone()
    cur.close(); conn.close()
    return row["status"] if row else None


# Cloud Tasks retries a dispatch it considers timed out (dispatch_deadline,
# see enqueue_raster_analysis) even if this worker is still processing it —
# with max-instances=3 that retry can land on a second instance and run the
# same job concurrently. If a job instead dies without ever reaching the
# except block (OOM, container killed), it's left in "running" forever with
# no explanation. This sweeps both cases: called once at the top of each
# /analyze/* handler, before that request's own idempotency check. Keyed off
# silence (no progress update via update_job), not total runtime, so a job
# that's still actively reporting progress is never killed no matter how
# long it's been running — see ensure_jobs_updated_at_column.
STALE_JOB_SILENCE_SECONDS = 1800

def fail_stale_running_jobs(threshold_seconds: int = STALE_JOB_SILENCE_SECONDS):
    ensure_jobs_updated_at_column()
    message = (
        f"Process stopped automatically after {threshold_seconds // 60} minutes "
        f"with no progress update — likely a worker crash or restart. Try running it again."
    )
    try:
        conn = get_conn()
        cur  = conn.cursor()
        cur.execute("""
            UPDATE jobs j SET status = 'failed', message = %s, finished_at = now(), updated_at = now()
            WHERE j.status = 'running'
              AND COALESCE(j.updated_at, j.started_at) < now() - (%s || ' seconds')::interval
              AND (
                    j.type = 'raster_transform'
                    OR EXISTS (
                        SELECT 1 FROM models m
                        WHERE m.id = j.model_id AND m.type = 'raster' AND j.type = 'ml_inference'
                    )
                  )
        """, (message, threshold_seconds))
        conn.commit()
        cur.close(); conn.close()
    except Exception as e:
        logging.error("fail_stale_running_jobs failed: %s", e)


def update_job_summary(job_id: str, summary: dict):
    import json as _json
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("UPDATE jobs SET summary = %s WHERE id = %s", (_json.dumps(summary), job_id))
    conn.commit()
    cur.close()
    conn.close()


def update_image(image_id: str, **kwargs):
    if not kwargs:
        return
    fields = ", ".join(f"{k} = %s" for k in kwargs)
    values = list(kwargs.values()) + [image_id]
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(f"UPDATE images SET {fields} WHERE id = %s", values)
    conn.commit()
    cur.close()
    conn.close()


_image_error_columns_ensured = False

def mark_image_failed(image_id: str, exc) -> str:
    """Marks the image failed with a client-facing message (returned) and
    keeps the raw error in error_detail for admins."""
    global _image_error_columns_ensured
    raw = str(exc)
    msg = friendly_ingest_error(exc)
    try:
        if not _image_error_columns_ensured:
            conn = get_conn()
            cur = conn.cursor()
            cur.execute("""
                ALTER TABLE images
                    ADD COLUMN IF NOT EXISTS error_message text,
                    ADD COLUMN IF NOT EXISTS error_detail text
            """)
            conn.commit()
            cur.close()
            conn.close()
            _image_error_columns_ensured = True
        update_image(image_id, status="failed", error_message=msg, error_detail=raw[:4000])
    except Exception as e:
        logging.warning("Could not store error text for image %s: %s", image_id, e)
        update_image(image_id, status="failed")
    return msg


# ── Pub/Sub ───────────────────────────────────────────────────────────────────

def publish_status(job_id: str, status: str, message: str):
    try:
        publisher = pubsub_v1.PublisherClient()
        topic = f"projects/{GCP_PROJECT}/topics/job-status"
        publisher.publish(
            topic,
            json.dumps({"job_id": job_id, "status": status, "message": message}).encode(),
        )
    except Exception:
        pass


# ── GCS helpers ───────────────────────────────────────────────────────────────

def get_gcs_file_size(gcs_path: str) -> int:
    """Returns file size in bytes without downloading."""
    blob = storage.Client().bucket(GCS_BUCKET).blob(gcs_path)
    blob.reload()
    return blob.size or 0


def download_from_gcs(gcs_path: str, local_path: str):
    """Download from GCS using large chunk size for faster transfer."""
    blob = storage.Client().bucket(GCS_BUCKET).blob(gcs_path)
    blob.chunk_size = 32 * 1024 * 1024  # 32MB chunks
    blob.download_to_filename(local_path)


def upload_to_gcs(local_path: str, gcs_path: str, cache_seconds: int = None):
    """cache_seconds sets Cache-Control on the object — worth it for
    map-viewed COGs/thumbnails, which the maplibre-cog-protocol reads via
    HTTP range requests: without it GCS serves signed-URL objects as
    'private, max-age=0', so the browser re-fetches the same byte ranges
    from scratch on every pan back to an already-viewed area or page
    reload. 'public' is safe here even though these are private objects —
    the signed URL's embedded signature is the actual access control, the
    same way a cache key already gates a CDN-fronted signed URL elsewhere."""
    blob = storage.Client().bucket(GCS_BUCKET).blob(gcs_path)
    if cache_seconds:
        blob.cache_control = f"public, max-age={cache_seconds}"
    blob.upload_from_filename(local_path)


def vsigs_path(gcs_path: str) -> str:
    """Returns GDAL virtual filesystem path for direct GCS access."""
    return f"/vsigs/{GCS_BUCKET}/{gcs_path}"


# ── Raster processing ─────────────────────────────────────────────────────────

def _is_empty_band(ds, band_index: int) -> bool:
    """True if a band is alpha-tagged or has no real data (constant value) —
    covers RGBA exports where band 4 is a transparency mask, and rasters
    with an unused all-zero/placeholder trailing band."""
    from osgeo import gdal
    band = ds.GetRasterBand(band_index)
    if band.GetColorInterpretation() == gdal.GCI_AlphaBand:
        return True
    bmin, bmax, _mean, _std = band.GetStatistics(True, True)
    return bmax <= bmin


def _effective_band_count(tif_path: str) -> int:
    """Real band count, excluding any trailing alpha/empty bands — a photo
    exported as RGBA, or with an unused constant 4th band, should read as
    3 bands, not 4."""
    from osgeo import gdal
    gdal.UseExceptions()
    ds = gdal.Open(tif_path)
    if ds is None:
        return 0
    count = ds.RasterCount
    while count > 1 and _is_empty_band(ds, count):
        count -= 1
    ds = None
    return count


def extract_metadata(tif_path: str) -> dict:
    """Read metadata without loading pixel data into memory.
    Works with both local paths and /vsigs/ paths."""
    import rasterio
    from rasterio.warp import transform_bounds
    with rasterio.open(tif_path) as src:
        epsg      = src.crs.to_epsg() if src.crs else None
        num_bands = _effective_band_count(tif_path)
        pixel_x   = abs(src.transform.a)
        pixel_y   = abs(src.transform.e)
        width, height = src.width, src.height
        if epsg == 4326:
            area_ha = round(111320 * 111320 * pixel_x * pixel_y * width * height / 10000, 2)
        else:
            area_ha = round(pixel_x * pixel_y * width * height / 10000, 2)
        bounds = src.bounds
        if src.crs and src.crs.to_epsg() != 4326:
            left, bottom, right, top = transform_bounds(
                src.crs, "EPSG:4326",
                bounds.left, bounds.bottom, bounds.right, bounds.top
            )
        else:
            left, bottom, right, top = bounds.left, bounds.bottom, bounds.right, bounds.top
        return {
            "epsg":         str(epsg) if epsg else None,
            "num_bands":    num_bands,
            "pixel_size_x": pixel_x,
            "pixel_size_y": pixel_y,
            "area_ha":      area_ha,
            "bbox":         {"minx": left, "miny": bottom, "maxx": right, "maxy": top},
        }


def strip_alpha_gdal(input_path: str, output_path: str) -> str:
    """Strip alpha band using gdal_translate — disk-based."""
    from osgeo import gdal
    gdal.UseExceptions()
    ds = gdal.Open(input_path)
    if ds is None:
        raise RuntimeError(f"Cannot open {input_path}")
    num_bands = ds.RasterCount
    ds = None

    if num_bands != 4:
        return input_path

    opts = gdal.TranslateOptions(
        bandList=[1, 2, 3],
        format="GTiff",
        creationOptions=["COMPRESS=LZW", "TILED=YES", "BLOCKXSIZE=512", "BLOCKYSIZE=512", "BIGTIFF=YES"],
    )
    result = gdal.Translate(output_path, input_path, options=opts)
    if result is None:
        raise RuntimeError(f"gdal.Translate strip alpha failed for {input_path}")
    result.FlushCache()
    result = None
    return output_path


def generate_thumbnail(tif_path: str, thumb_path: str, size: int = 256):
    """Generate thumbnail from a local COG file (has internal overviews — always fast)."""
    import rasterio
    from rasterio.enums import Resampling
    from PIL import Image

    with rasterio.open(tif_path) as src:
        scale = min(size / src.width, size / src.height)
        new_w = max(1, int(src.width * scale))
        new_h = max(1, int(src.height * scale))

        if src.count >= 3:
            data = src.read([1, 2, 3], out_shape=(3, new_h, new_w),
                            resampling=Resampling.nearest)
            img_array = np.moveaxis(data, 0, -1)
        else:
            data = src.read(1, out_shape=(1, new_h, new_w),
                            resampling=Resampling.nearest)
            img_array = np.stack([data[0], data[0], data[0]], axis=-1)

        img_array = img_array.astype(np.float32)
        mn, mx = float(img_array.min()), float(img_array.max())
        if mx > mn:
            img_array = (img_array - mn) / (mx - mn) * 255
        Image.fromarray(img_array.astype(np.uint8), "RGB").save(thumb_path, "JPEG", quality=85)


def convert_to_cog(input_path: str, output_path: str, extra_warp_args: Optional[list] = None):
    """Convert raster to Cloud-Optimized GeoTIFF in EPSG:3857 using subprocess.

    input_path can be a local path or a /vsigs/ GCS path.
    Uses subprocess GDAL tools to avoid Python heap memory pressure.
    Passes GCS auth env vars so subprocesses can read /vsigs/ paths.
    extra_warp_args lets callers fold a resolution override (e.g. "-tr" for
    a transform request) into this single warp instead of resampling twice.
    """
    import subprocess
    from osgeo import gdal
    gdal.UseExceptions()

    # Env vars for subprocess GCS access via /vsigs/
    gdal_env = os.environ.copy()
    gdal_env.update({
        "CPL_VSIL_USE_TEMP_FILE_FOR_RANDOM_WRITE": "YES",
        "GDAL_HTTP_TIMEOUT": "300",
        "CPL_GCE_CREDENTIALS_URL": (
            "http://metadata.google.internal/computeMetadata/v1/"
            "instance/service-accounts/default/token"
        ),
    })

    # Detect data bands — exclude alpha bands and any trailing band that's
    # genuinely empty (e.g. an unused constant 4th band with no alpha tag)
    ds = gdal.Open(input_path)
    if ds is None:
        raise RuntimeError(f"Cannot open {input_path}")
    data_bands = list(range(1, ds.RasterCount + 1))
    while len(data_bands) > 1 and _is_empty_band(ds, data_bands[-1]):
        data_bands.pop()
    ds = None

    band_args = []
    for b in data_bands:
        band_args += ["-b", str(b)]

    is_vsigs = input_path.startswith("/vsigs/")

    # Step 1: reproject to EPSG:3857 (required for map tile rendering)
    # Output is always local — /tmp has 32GB on gen2
    warped_path = os.path.join(tempfile.gettempdir(), os.path.basename(output_path) + "_3857.tif")
    cmd_warp = [
        "gdalwarp",
        "-t_srs", "EPSG:3857",
        "-r", "bilinear",
        "-of", "GTiff",
        "-co", "COMPRESS=DEFLATE",
        "-co", "TILED=YES",
        "-co", "BLOCKXSIZE=512",
        "-co", "BLOCKYSIZE=512",
        "-co", "BIGTIFF=YES",
        "-wm", "2000",
        "-multi",
        "--config", "GDAL_CACHEMAX", "1024",
    ] + (extra_warp_args or []) + band_args + [input_path, warped_path]

    r1 = subprocess.run(cmd_warp, capture_output=True, text=True, timeout=7200, env=gdal_env)
    if r1.returncode != 0:
        # A negative returncode means the process was killed by a signal
        # (e.g. -9 = SIGKILL from an OOM kill) rather than exiting on its
        # own — stderr is typically empty in that case since it never got a
        # chance to write anything, so surface stdout too and call out the
        # signal instead of leaving a blank, unusable message.
        detail = f"stdout={r1.stdout[:300]} stderr={r1.stderr[:300]}"
        if r1.returncode < 0:
            detail = f"killed by signal {-r1.returncode} (likely out of memory) — {detail}"
        raise RuntimeError(f"gdalwarp reproject failed (rc={r1.returncode}): {detail}")

    # Delete local source to free disk (skip for /vsigs/ — nothing to delete)
    if not is_vsigs and os.path.exists(input_path):
        os.remove(input_path)

    # Step 2: build overviews externally (low RAM — sequential tile reads)
    cmd_addo = [
        "gdaladdo",
        "--config", "GDAL_CACHEMAX", "1024",
        "--config", "COMPRESS_OVERVIEW", "DEFLATE",
        "-r", "nearest",
        warped_path,
        "2", "4", "8", "16", "32", "64", "128",
    ]
    r2 = subprocess.run(cmd_addo, capture_output=True, text=True, timeout=7200, env=gdal_env)
    if r2.returncode != 0:
        if os.path.exists(warped_path):
            os.remove(warped_path)
        detail = f"stdout={r2.stdout[:300]} stderr={r2.stderr[:300]}"
        if r2.returncode < 0:
            detail = f"killed by signal {-r2.returncode} (likely out of memory) — {detail}"
        raise RuntimeError(f"gdaladdo overviews failed (rc={r2.returncode}): {detail}")

    # Step 3: translate to COG reusing prebuilt overviews (no recompute = low RAM)
    cmd_cog = [
        "gdal_translate",
        "-of", "COG",
        "-co", "BLOCKSIZE=256",
        "-co", "COMPRESS=DEFLATE",
        "-co", "OVERVIEWS=FORCE_USE_EXISTING",
        "-co", "BIGTIFF=YES",
        "--config", "GDAL_CACHEMAX", "1024",
        warped_path, output_path,
    ]
    r3 = subprocess.run(cmd_cog, capture_output=True, text=True, timeout=7200, env=gdal_env)
    if os.path.exists(warped_path):
        os.remove(warped_path)
    if r3.returncode != 0:
        detail = f"stdout={r3.stdout[:300]} stderr={r3.stderr[:300]}"
        if r3.returncode < 0:
            detail = f"killed by signal {-r3.returncode} (likely out of memory) — {detail}"
        raise RuntimeError(f"gdal_translate COG failed (rc={r3.returncode}): {detail}")


def generate_display_cog(cog_path: str, display_path: str) -> bool:
    """Lightweight JPEG-compressed raster for map display.

    8-bit imagery: re-encodes the first 3 bands as JPEG.
    Non-8-bit imagery (e.g. UInt16 multispectral sensors — real values often
    occupy a small slice of the range, e.g. 0-5000 of 0-65535, so displaying
    them un-stretched renders as solid black): stretch each of the first 3
    bands to 0-255 using their actual min/max (nodata-aware, approximate —
    fast even on huge rasters) before JPEG-encoding.

    Two gdal_translate/gdaladdo steps, not a single `-of COG` call: the COG
    driver silently ignores PHOTOMETRIC and always writes YCbCr-subsampled
    JPEG, but the map viewer's transparency check (a plain nodata color-key
    match against raw pixel values) only works against true RGB — under
    YCbCr, black (0,0,0) encodes as (Y=0,Cb=128,Cr=128), which a
    single-value nodata check never matches, so masked/nodata areas render
    as solid black instead of transparent (San Ramon / ElMinero incidents).
    A plain tiled GeoTIFF with overviews is just as HTTP-range-read
    friendly as a COG for our purposes, so skipping the COG driver costs
    nothing.
    """
    import subprocess
    from osgeo import gdal
    gdal.UseExceptions()

    ds = gdal.Open(cog_path)
    if ds is None:
        return False
    nbands = ds.RasterCount
    dtype  = ds.GetRasterBand(1).DataType
    is_byte = dtype == gdal.GDT_Byte
    if nbands not in (1, 2, 3, 4):
        ds = None
        return False
    # Band 4 on a 4-band source is only a transparency mask if it's really
    # tagged as alpha — on multispectral imagery it's a real spectral band
    # (e.g. NIR) and must not be treated as one.
    has_alpha = nbands == 4 and ds.GetRasterBand(4).GetColorInterpretation() == gdal.GCI_AlphaBand
    mask_args = ["-mask", "4"] if has_alpha else []
    display_bands = 3 if has_alpha else min(nbands, 3)

    if is_byte:
        band_args = []
        for i in range(1, display_bands + 1):
            band_args += ["-b", str(i)]
        ot_args = []
    else:
        band_args = []
        for i in range(1, display_bands + 1):
            band = ds.GetRasterBand(i)
            bmin, bmax, _mean, _std = band.GetStatistics(True, True)
            if bmax <= bmin:
                bmax = bmin + 1
            band_args += ["-b", str(i), f"-scale_{i}", str(bmin), str(bmax), "0", "255"]
        ot_args = ["-ot", "Byte"]
    ds = None

    gdal_env = os.environ.copy()
    gdal_env.update({
        "CPL_VSIL_USE_TEMP_FILE_FOR_RANDOM_WRITE": "YES",
        "GDAL_HTTP_TIMEOUT": "300",
        "GDAL_TIFF_INTERNAL_MASK": "YES",
    })

    base_cmd = [
        "gdal_translate", "-of", "GTiff",
        *band_args, *ot_args, *mask_args,
        "-co", "COMPRESS=JPEG", "-co", "PHOTOMETRIC=RGB", "-co", "JPEG_QUALITY=82",
        "-co", "TILED=YES", "-co", "BLOCKXSIZE=256", "-co", "BLOCKYSIZE=256",
        "-co", "BIGTIFF=YES",
        "--config", "GDAL_CACHEMAX", "1024",
        cog_path, display_path,
    ]
    r = subprocess.run(base_cmd, capture_output=True, text=True, timeout=3600, env=gdal_env)
    if r.returncode != 0:
        logging.warning("Display raster generation failed for %s: %s", cog_path, r.stderr[:300])
        return False

    addo_cmd = [
        "gdaladdo",
        "--config", "COMPRESS_OVERVIEW", "JPEG",
        "--config", "PHOTOMETRIC_OVERVIEW", "RGB",
        "--config", "JPEG_QUALITY_OVERVIEW", "82",
        "--config", "GDAL_CACHEMAX", "1024",
        "-r", "average",
        display_path, "2", "4", "8", "16", "32", "64", "128",
    ]
    r2 = subprocess.run(addo_cmd, capture_output=True, text=True, timeout=3600, env=gdal_env)
    if r2.returncode != 0:
        logging.warning("Display overview build failed for %s: %s", display_path, r2.stderr[:300])
        return False
    return True


def _warp_metadata(input_path: str, target_epsg: Optional[str], target_resolution_m: Optional[float]) -> dict:
    """Metadata-only reprojection via a VRT (no pixel data materialized) —
    reports accurate epsg/pixel-size/area for a transform request without
    paying for a second full-resolution resample of the actual raster."""
    from osgeo import gdal
    gdal.UseExceptions()
    warp_opts = gdal.WarpOptions(
        dstSRS=f"EPSG:{target_epsg}" if target_epsg else None,
        xRes=target_resolution_m,
        yRes=target_resolution_m,
        resampleAlg=gdal.GRA_Bilinear,
        format="VRT",
    )
    with tempfile.TemporaryDirectory() as vrt_dir:
        vrt_path = os.path.join(vrt_dir, "meta.vrt")
        result = gdal.Warp(vrt_path, input_path, options=warp_opts)
        if result is None:
            raise RuntimeError(f"gdal.Warp (metadata VRT) failed for {input_path}")
        result = None
        return extract_metadata(vrt_path)


def _mercator_center_lat(input_path: str) -> float:
    """Center latitude (WGS84 degrees) of a raster, used to correct a true
    ground resolution into the equivalent EPSG:3857 resolution — Web
    Mercator stretches distances by 1/cos(lat) relative to the ground."""
    import rasterio
    from rasterio.warp import transform_bounds
    with rasterio.open(input_path) as src:
        if src.crs and src.crs.to_epsg() != 4326:
            left, bottom, right, top = transform_bounds(src.crs, "EPSG:4326", *src.bounds)
        else:
            left, bottom, right, top = src.bounds
    return (bottom + top) / 2


# ── Endpoints ─────────────────────────────────────────────────────────────────

class IngestJob(BaseModel):
    job_id: str
    image_id: str
    gcs_path: str
    filename: str
    clerk_id: str = ""


class TransformJob(BaseModel):
    job_id: str
    image_id: str
    target_epsg: Optional[str] = None
    target_resolution_m: Optional[float] = None
    clerk_id: str = ""


@app.get("/health")
def health():
    return {"status": "ok", "service": "raster-worker"}


# Mirrors ingest_job.py's own pre-flight check (28GB = safe /tmp budget on a
# 32GB container, 1.5x factor for warped+overviews+COG intermediates).
# SAFE_TARGET is what we downsample the *COG only* down to when asking the
# client to confirm — comfortably under the cap, not right at the edge.
INGEST_SIZE_HARD_CAP_GB   = 28
INGEST_SIZE_SAFE_TARGET_GB = 22


class CheckSizeRequest(BaseModel):
    gcs_path: str


@app.post("/check-size")
def check_size(req: CheckSizeRequest):
    """Header-only inspection (no download — reads via /vsigs/) so the
    client can be asked to confirm a downsample *before* a heavy ingest is
    triggered, instead of just rejecting oversized uploads outright. Only
    ever affects the COG/thumbnail/display artifacts generated for map
    viewing — the original upload is never touched, so nothing is lost for
    any future GSD-sensitive processing that reads the original directly
    (see hough_lines.py, which already does this)."""
    import math
    import rasterio
    path = vsigs_path(req.gcs_path)
    try:
        with rasterio.open(path) as src:
            w, h = src.width, src.height
            nbands = src.count
            dtype_size = src.dtypes[0]
            bytes_per_px = int(dtype_size[4:]) // 8 if dtype_size.startswith(("uint", "int")) else 4
            pixel_x = abs(src.transform.a)
            is_geographic = src.crs.is_geographic if src.crs else False
    except Exception as e:
        raise HTTPException(status_code=404, detail=f"Could not read source file: {e}")

    uncompressed_gb   = w * h * nbands * bytes_per_px / 1e9
    estimated_disk_gb = round(uncompressed_gb * 1.5, 1)
    needs_downsample  = estimated_disk_gb > INGEST_SIZE_HARD_CAP_GB

    # Native ground resolution in metres — degrees have no fixed ground
    # size, so approximate at the equator (111320 m/deg); good enough for
    # the go/no-go + suggested-target estimate here, not a survey figure.
    native_res_m = pixel_x * 111320 if is_geographic else pixel_x

    result = {
        "width": w, "height": h, "bands": nbands,
        "uncompressed_gb": round(uncompressed_gb, 1),
        "estimated_disk_gb": estimated_disk_gb,
        "needs_downsample": needs_downsample,
        "native_gsd_cm": round(native_res_m * 100, 2),
        "target_resolution_m": None,
    }

    if needs_downsample:
        # Shrink linearly (area scales with the square) down to a safe
        # target, then express that ground resolution in EPSG:3857 metres —
        # the same Mercator-lat correction convert_to_cog itself applies
        # when it warps to 3857, so this is the exact -tr value it needs.
        scale = (INGEST_SIZE_SAFE_TARGET_GB / estimated_disk_gb) ** 0.5
        target_res_m = native_res_m / scale
        lat = _mercator_center_lat(path)
        result["target_resolution_m"] = round(target_res_m / math.cos(math.radians(lat)), 4)

    return result


def _do_ingest(job: IngestJob):
    """Background processing — runs after Cloud Tasks already got its 200.
    Reads directly from GCS via /vsigs/ — no download needed."""
    try:
        file_size = get_gcs_file_size(job.gcs_path)
    except Exception as e:
        if "404" in str(e) or "NotFound" in type(e).__name__:
            msg = f"File not found in GCS: {job.gcs_path}"
            logging.error(msg)
            update_job(job.job_id, "failed", msg)
            update_image(job.image_id, status="failed")
            return
        raise

    size_mb = file_size / 1024 / 1024

    with tempfile.TemporaryDirectory() as tmpdir:
        thumb_path = os.path.join(tmpdir, "thumb.jpg")
        cog_path   = os.path.join(tmpdir, "cog.tif")

        try:
            # Download with gsutil -m (parallel, ~1-2 min for 1GB vs 10-15 min with Python client)
            update_job(job.job_id, "running", f"Downloading ({size_mb:.0f} MB)...")
            publish_status(job.job_id, "running", f"Downloading ({size_mb:.0f} MB)...")
            src_path = os.path.join(tmpdir, job.filename)
            download_from_gcs(job.gcs_path, src_path)
            validate_georeferencing(src_path)

            if is_cancelled(job.job_id): return
            update_job(job.job_id, "running", "Reading metadata...")
            meta = extract_metadata(src_path)

            if is_cancelled(job.job_id): return
            update_job(job.job_id, "running", f"Converting to COG ({size_mb:.0f} MB)...")
            publish_status(job.job_id, "running", f"Converting to COG ({size_mb:.0f} MB)...")
            cog_gcs_dest = f"users/{job.clerk_id}/cogs/{job.image_id}.tif"
            convert_to_cog(src_path, cog_path)
            upload_to_gcs(cog_path, cog_gcs_dest, cache_seconds=3600)

            # Thumbnail from local COG (has overviews) — always fast
            update_job(job.job_id, "running", "Generating thumbnail...")
            generate_thumbnail(cog_path if os.path.exists(cog_path) else src_path, thumb_path)
            upload_to_gcs(thumb_path, f"users/{job.clerk_id}/thumbnails/{job.image_id}.jpg", cache_seconds=3600)

            # Lightweight display COG for map viewing — non-fatal if skipped
            display_path = os.path.join(tmpdir, "display.tif")
            has_display = generate_display_cog(cog_path, display_path)
            if has_display:
                upload_to_gcs(display_path, f"users/{job.clerk_id}/cogs_display/{job.image_id}.tif", cache_seconds=3600)

            bbox = meta.get("bbox", {})
            update_image(
                job.image_id,
                status="ready",
                epsg=meta["epsg"],
                num_bands=meta["num_bands"],
                pixel_size_x=meta["pixel_size_x"],
                pixel_size_y=meta["pixel_size_y"],
                area_ha=meta["area_ha"],
                bbox_minx=bbox.get("minx"),
                bbox_miny=bbox.get("miny"),
                bbox_maxx=bbox.get("maxx"),
                bbox_maxy=bbox.get("maxy"),
                has_display_cog=has_display,
            )

            update_job(job.job_id, "done", "Ingest complete")
            publish_status(job.job_id, "done", "Ingest complete")

        except Exception as e:
            logging.error("Ingest failed for job %s: %s", job.job_id, e)
            msg = mark_image_failed(job.image_id, e)
            update_job(job.job_id, "failed", msg)
            publish_status(job.job_id, "failed", msg)


@app.post("/ingest")
async def ingest_raster(job: IngestJob, background_tasks: BackgroundTasks):
    """Accept immediately — Cloud Tasks gets 200 right away, no 30-min timeout."""
    update_job(job.job_id, "running", "Accepted — processing in background...")
    publish_status(job.job_id, "running", "Accepted — processing in background...")
    background_tasks.add_task(_do_ingest, job)
    return {"status": "accepted"}


def _do_transform(job: TransformJob):
    """Background processing for transform."""
    try:
        update_job(job.job_id, "running", "Checking file size...")
        publish_status(job.job_id, "running", "Starting raster transform...")

        cog_gcs_path = f"users/{job.clerk_id}/cogs/{job.image_id}.tif"
        file_size    = get_gcs_file_size(cog_gcs_path)
        size_mb      = file_size / 1024 / 1024

        with tempfile.TemporaryDirectory() as tmpdir:
            cog_path = os.path.join(tmpdir, "cog.tif")

            # Always download locally for transform — vsigs streaming breaks on long warp operations
            update_job(job.job_id, "running", f"Downloading ({size_mb:.0f} MB)...")
            src_path = os.path.join(tmpdir, "source.tif")
            download_from_gcs(cog_gcs_path, src_path)

            if is_cancelled(job.job_id): return

            # Auto-select UTM if metric resolution requested but CRS is geographic (degrees)
            target_epsg = job.target_epsg
            center_lat = _mercator_center_lat(src_path)
            if job.target_resolution_m:
                import rasterio
                with rasterio.open(src_path) as ds:
                    crs = ds.crs
                    is_geographic = crs.is_geographic if crs else False
                    if is_geographic and (not target_epsg or target_epsg in ("4326","4269","4258","4230")):
                        bounds = ds.bounds
                        lon = (bounds.left + bounds.right) / 2
                        lat = (bounds.bottom + bounds.top) / 2
                        zone = int((lon + 180) / 6) + 1
                        target_epsg = str(32600 + zone if lat >= 0 else 32700 + zone)
                        update_job(job.job_id, "running", f"Geographic CRS detected — auto-selecting UTM EPSG:{target_epsg}...")

            epsg_label = f"EPSG:{target_epsg}" if target_epsg else "current CRS"
            update_job(job.job_id, "running", f"Resampling to {epsg_label}...")

            # Single real resample straight to EPSG:3857 (map-render CRS),
            # with the requested ground resolution corrected for Web
            # Mercator's cos(lat) scale distortion — replaces the previous
            # two full-resolution warps (target_epsg, then 3857) with one.
            extra_warp_args = None
            if job.target_resolution_m:
                res_3857 = job.target_resolution_m / math.cos(math.radians(center_lat))
                extra_warp_args = ["-tr", str(res_3857), str(res_3857)]

            # Metadata (epsg/pixel size/area) in the user's requested CRS —
            # computed via a VRT, no pixel data materialized.
            meta_warped = _warp_metadata(src_path, target_epsg, job.target_resolution_m)

            if is_cancelled(job.job_id): return

            update_job(job.job_id, "running", "Converting to COG (EPSG:3857)...")
            cog_gcs_dest = f"users/{job.clerk_id}/cogs/{job.image_id}.tif"
            convert_to_cog(src_path, cog_path, extra_warp_args=extra_warp_args)
            upload_to_gcs(cog_path, cog_gcs_dest, cache_seconds=3600)

            # Lightweight display COG for map viewing — non-fatal if skipped
            display_path = os.path.join(tmpdir, "display.tif")
            has_display = generate_display_cog(cog_path, display_path)
            if has_display:
                upload_to_gcs(display_path, f"users/{job.clerk_id}/cogs_display/{job.image_id}.tif", cache_seconds=3600)

            meta_cog = extract_metadata(cog_path)
            bbox = meta_cog.get("bbox", {})
            update_image(
                job.image_id,
                status="ready",
                epsg=meta_warped["epsg"],
                num_bands=meta_cog["num_bands"],
                pixel_size_x=meta_warped["pixel_size_x"],
                pixel_size_y=meta_warped["pixel_size_y"],
                area_ha=meta_warped["area_ha"],
                bbox_minx=bbox.get("minx"),
                bbox_miny=bbox.get("miny"),
                bbox_maxx=bbox.get("maxx"),
                bbox_maxy=bbox.get("maxy"),
                has_display_cog=has_display,
            )

            msg = f"Transform complete → EPSG:{job.target_epsg}" + \
                  (f" @ {job.target_resolution_m}m" if job.target_resolution_m else "")
            update_job(job.job_id, "done", msg)
            publish_status(job.job_id, "done", msg)

    except Exception as e:
        logging.error("Transform failed for job %s: %s", job.job_id, str(e))
        update_job(job.job_id, "failed", str(e))
        publish_status(job.job_id, "failed", str(e))
        update_image(job.image_id, status="failed")


@app.post("/transform")
async def transform_raster(job: TransformJob):
    """Runs synchronously within the request — Cloud Run's 3600s timeout on this
    service comfortably covers a warp+COG pass. BackgroundTasks looked async but
    Cloud Run can scale the instance to zero the moment the HTTP response is
    sent (it only sees an idle instance, not a task still running inside it),
    silently killing the job mid-transform and leaving it stuck in "running"
    forever. Cloud Tasks' dispatch_deadline (enqueue_raster_transform) is set
    to cover this same window so it doesn't consider the call itself timed out
    — but on a very large file it can still fire a retry before this finishes,
    or the instance can die outright (OOM/signal kill) with no chance to
    write its own failure; fail_stale_running_jobs catches the latter, the
    idempotency check below catches the former."""
    fail_stale_running_jobs()
    if get_job_status(job.job_id) in ("done", "failed", "cancelled"):
        return {"status": "skipped_duplicate_dispatch"}
    await run_in_threadpool(_do_transform, job)
    return {"status": "done"}


# ── Land cover segmentation ────────────────────────────────────────────────────

def _geojson_to_shp(geojson_path: str, tmpdir: str, target_epsg: int) -> str:
    """Convert GeoJSON to shapefile reprojected to target_epsg."""
    import json, fiona, fiona.crs
    from shapely.geometry import shape, mapping
    from shapely.ops import unary_union
    from fiona.crs import from_epsg as fiona_epsg
    from pyproj import Transformer

    with open(geojson_path) as f:
        gj = json.load(f)
    if gj.get("type") == "FeatureCollection":
        feats = gj["features"]
    elif gj.get("type") == "Feature":
        feats = [gj]
    else:
        feats = [{"type": "Feature", "geometry": gj, "properties": {}}]

    geoms = [shape(f["geometry"]) for f in feats if f.get("geometry")]
    merged = unary_union(geoms)

    # Reproject from 4326 to target_epsg if needed
    if target_epsg and target_epsg != 4326:
        transformer = Transformer.from_crs(4326, target_epsg, always_xy=True)
        from shapely.ops import transform as shp_transform
        merged = shp_transform(transformer.transform, merged)

    out_shp = os.path.join(tmpdir, "aoi_reproj.shp")
    crs = fiona_epsg(target_epsg or 4326)
    schema = {"geometry": merged.geom_type, "properties": {}}
    with fiona.open(out_shp, "w", driver="ESRI Shapefile", crs=crs, schema=schema) as dst:
        dst.write({"geometry": mapping(merged), "properties": {}})
    return out_shp


def _geojson_features_to_shp(geojson_path: str, out_shp: str, epsg: Optional[int]):
    """Convert a multi-feature GeoJSON (with 'class'/'area_ha' properties) to
    a shapefile, preserving per-feature attributes — unlike _geojson_to_shp
    above, which unions everything into one blank-attribute polygon (built
    for AOI clipping, not for a labeled multi-patch output)."""
    import json, fiona
    from fiona.crs import from_epsg as fiona_epsg
    from shapely.geometry import shape, mapping

    with open(geojson_path) as f:
        gj = json.load(f)

    schema = {"geometry": "Polygon", "properties": {"class": "str:20", "area_ha": "float"}}
    crs = fiona_epsg(epsg or 4326)
    with fiona.open(out_shp, "w", driver="ESRI Shapefile", crs=crs, schema=schema) as dst:
        for feat in gj.get("features", []):
            props = feat.get("properties", {})
            dst.write({
                "geometry": mapping(shape(feat["geometry"])),
                "properties": {"class": props.get("class", ""), "area_ha": props.get("area_ha", 0.0)},
            })


def _zip_shapefile(shp_path: str, zip_path: str):
    import zipfile
    base = os.path.splitext(shp_path)[0]
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for ext in (".shp", ".shx", ".dbf", ".prj", ".cpg"):
            p = base + ext
            if os.path.exists(p):
                zf.write(p, arcname=os.path.basename(p))


def _download_vector_to_shp(gcs_path: str, tmpdir: str, job_id: str, target_epsg: int) -> str:
    """Download vector from GCS and return path to shapefile in target_epsg."""
    import zipfile, fiona
    from pyproj import Transformer
    from shapely.geometry import shape, mapping
    from shapely.ops import unary_union, transform as shp_transform
    from fiona.crs import from_epsg as fiona_epsg
    from pathlib import Path

    if gcs_path.lower().endswith('.geojson') or gcs_path.lower().endswith('.json'):
        local = os.path.join(tmpdir, "vec.geojson")
        download_from_gcs(gcs_path, local)
        return _geojson_to_shp(local, tmpdir, target_epsg)

    local_zip = os.path.join(tmpdir, "vec.zip")
    download_from_gcs(gcs_path, local_zip)
    extract_dir = os.path.join(tmpdir, "vec_extracted")
    os.makedirs(extract_dir, exist_ok=True)
    with zipfile.ZipFile(local_zip) as zf:
        zf.extractall(extract_dir)
    shp_files = list(Path(extract_dir).glob("**/*.shp"))
    if not shp_files:
        raise ValueError(f"No .shp in {gcs_path}")
    shp = str(shp_files[0])

    # Reproject if needed
    with fiona.open(shp) as src:
        src_epsg = src.crs.get("init", "").replace("epsg:", "") if src.crs else None
        src_epsg = int(src_epsg) if src_epsg else 4326
    if src_epsg == target_epsg:
        return shp

    with fiona.open(shp) as src:
        geoms = [shape(f["geometry"]) for f in src if f.get("geometry")]
    merged = unary_union(geoms)
    transformer = Transformer.from_crs(src_epsg, target_epsg, always_xy=True)
    merged = shp_transform(transformer.transform, merged)
    out_shp = os.path.join(tmpdir, "vec_reproj.shp")
    crs = fiona_epsg(target_epsg)
    schema = {"geometry": merged.geom_type, "properties": {}}
    with fiona.open(out_shp, "w", driver="ESRI Shapefile", crs=crs, schema=schema) as dst:
        dst.write({"geometry": mapping(merged), "properties": {}})
    return out_shp


class SegmentationJob(BaseModel):
    job_id: str
    image_id: str
    params: dict = {}
    clerk_id: str = ""


def _fetch_source_raster(job_id: str, clerk_id: str, image_id: str, tmpdir: str, cog_gcs_path: str,
                          filename: str = "source.tif") -> str:
    """Downloads (or streams via /vsigs/ if large) the image's COG,
    returning a local or /vsigs/ path — shared by every raster-analysis job.
    filename lets callers that fetch two images into the same tmpdir (e.g.
    change detection) avoid collisions."""
    file_size = get_gcs_file_size(cog_gcs_path)
    size_mb   = file_size / 1024 / 1024
    if file_size > LARGE_FILE_THRESHOLD_BYTES:
        update_job(job_id, "running", f"Large file ({size_mb:.0f} MB) — streaming from GCS...")
        return vsigs_path(cog_gcs_path)
    update_job(job_id, "running", f"Downloading ({size_mb:.0f} MB)...")
    src_path = os.path.join(tmpdir, filename)
    download_from_gcs(cog_gcs_path, src_path)
    return src_path


def _apply_aoi_clip(src_path: str, cog_gcs_path: str, params: dict, tmpdir: str, job_id: str) -> str:
    """Clips src_path to an AOI (GeoJSON pasted in params, or a vector_id
    reference) if either is present in params — otherwise returns src_path
    unchanged. Shared by every raster-analysis job that accepts an AOI."""
    aoi_geojson = params.get("aoi_geojson")
    vector_id   = params.get("vector_id")
    if not (aoi_geojson or vector_id):
        return src_path

    import json as _json
    import rasterio as _rio
    import fiona as _fiona2
    from osgeo import gdal as _gdal

    full_path = src_path if not src_path.startswith("/vsigs/") else f"/vsigs/{GCS_BUCKET}/{cog_gcs_path}"
    with _rio.open(full_path) as _src:
        raster_epsg = _src.crs.to_epsg() if _src.crs else 3857

    aoi_shp_path = os.path.join(tmpdir, "aoi.shp")
    if aoi_geojson:
        update_job(job_id, "running", "Applying AOI clip (GeoJSON)...")
        gj_path = os.path.join(tmpdir, "aoi.geojson")
        gj_data = aoi_geojson if isinstance(aoi_geojson, dict) else _json.loads(aoi_geojson)
        with open(gj_path, "w") as _f:
            _json.dump(gj_data, _f)
        aoi_shp_path = _geojson_to_shp(gj_path, tmpdir, raster_epsg)
    elif vector_id:
        update_job(job_id, "running", "Applying AOI clip (vector)...")
        conn = get_conn(); cur = conn.cursor()
        cur.execute("SELECT gcs_path FROM vectors WHERE id = %s", (vector_id,))
        vec = cur.fetchone(); cur.close(); conn.close()
        if vec:
            aoi_shp_path = _download_vector_to_shp(vec["gcs_path"], tmpdir, job_id, raster_epsg)

    with _fiona2.open(aoi_shp_path) as _v:
        minx, miny, maxx, maxy = _v.bounds
    clipped_path = os.path.join(tmpdir, "clipped.tif")
    _gdal.Warp(clipped_path, full_path,
        format="GTiff", outputBounds=[minx, miny, maxx, maxy],
        creationOptions=["COMPRESS=LZW", "TILED=YES", "BIGTIFF=YES"])
    return clipped_path


def _upload_patch_outputs(job_id: str, tmpdir: str, geojson_path: str, base_name: str,
                           geojson_label: str, shapefile_label: str, epsg: Optional[int],
                           image_name: str = "output") -> None:
    """Uploads a patches/polygons GeoJSON + a derived zipped shapefile to
    GCS and registers both as job_outputs. Shared by every raster-analysis
    job whose output is a set of labeled polygons — callers already have
    epsg (from extract_metadata or their own working CRS) for the caller's
    own job-summary bbox, so it isn't re-derived here.

    image_name prefixes both the label (so a client with several jobs
    running can tell outputs apart) and the shapefile's own internal
    component filenames — _zip_shapefile names every file inside the
    archive after the local shp path's stem, so the LOCAL filename (not
    just the GCS path) has to carry it too."""
    update_job(job_id, "running", "Uploading results...")

    gj_gcs = f"jobs/{job_id}/{image_name}_{base_name}.geojson"
    upload_to_gcs(geojson_path, gj_gcs, cache_seconds=3600)

    shp_path = os.path.join(tmpdir, f"{image_name}_{base_name}.shp")
    _geojson_features_to_shp(geojson_path, shp_path, epsg)
    zip_path = os.path.join(tmpdir, f"{image_name}_{base_name}.zip")
    _zip_shapefile(shp_path, zip_path)
    zip_gcs = f"jobs/{job_id}/{image_name}_{base_name}.zip"
    upload_to_gcs(zip_path, zip_gcs)

    conn = get_conn()
    cur  = conn.cursor()
    cur.execute("""
        INSERT INTO job_outputs (job_id, output_type, label, gcs_path, file_size_bytes, is_visualizable, layer_type, epsg)
        VALUES (%s, 'geojson', %s, %s, %s, true, 'vector', %s)
    """, (job_id, f"{image_name} — {geojson_label}", gj_gcs, os.path.getsize(geojson_path), epsg))
    cur.execute("""
        INSERT INTO job_outputs (job_id, output_type, label, gcs_path, file_size_bytes, is_visualizable, layer_type)
        VALUES (%s, 'shapefile', %s, %s, %s, false, NULL)
    """, (job_id, f"{image_name} — {shapefile_label}", zip_gcs, os.path.getsize(zip_path)))
    conn.commit()
    cur.close()
    conn.close()


def _do_segment_landcover(job: SegmentationJob):
    update_job(job.job_id, "running", "Starting environment segmentation...")
    publish_status(job.job_id, "running", "Starting environment segmentation...")

    cog_gcs_path = f"users/{job.clerk_id}/cogs/{job.image_id}.tif"

    with tempfile.TemporaryDirectory() as tmpdir:
        geojson_path = os.path.join(tmpdir, "environments.geojson")

        try:
            src_path = _fetch_source_raster(job.job_id, job.clerk_id, job.image_id, tmpdir, cog_gcs_path)
            src_path = _apply_aoi_clip(src_path, cog_gcs_path, job.params or {}, tmpdir, job.job_id)

            from landcover_segmenter import segment_landcover

            def _update(msg):
                update_job(job.job_id, "running", msg)
                publish_status(job.job_id, "running", msg)

            stats = segment_landcover(
                src_path=src_path,
                geojson_path=geojson_path,
                job_id=job.job_id,
                update_job_fn=_update,
            )

            img_meta = extract_metadata(src_path)
            epsg = int(img_meta["epsg"]) if img_meta.get("epsg") else None
            _upload_patch_outputs(
                job.job_id, tmpdir, geojson_path, "environments",
                "Environment patches (GeoJSON)", "Environment patches (shapefile)", epsg,
                image_name=get_image_name(job.image_id),
            )

            veg_pct = stats["classes"]["vegetation"]["pct"]
            summary_msg = f"Segmentation complete — {stats['patch_count']} patches, {veg_pct}% vegetation cover"
            bbox = img_meta.get("bbox", {})
            update_job_summary(job.job_id, {
                **stats,
                "bbox": [bbox.get("minx"), bbox.get("miny"), bbox.get("maxx"), bbox.get("maxy")]
                if bbox else None
            })
            update_job(job.job_id, "done", summary_msg)
            publish_status(job.job_id, "done", summary_msg)

        except Exception as e:
            update_job(job.job_id, "failed", str(e))
            publish_status(job.job_id, "failed", str(e))
            logging.error("Environment segmentation failed for job %s: %s", job.job_id, str(e))


@app.post("/analyze/segment")
async def analyze_segment(job: SegmentationJob):
    """Runs synchronously within the request — see the identical note on
    /transform above. BackgroundTasks here let Cloud Run scale the instance
    down the moment the "accepted" response was sent, silently killing the
    job mid-run and leaving it stuck in "running" forever. Cloud Tasks'
    dispatch_deadline (enqueue_raster_analysis) covers this window — but on
    a slow job it can still fire a retry before this finishes; skip it if
    this job_id is already terminal instead of reprocessing it."""
    fail_stale_running_jobs()
    if get_job_status(job.job_id) in ("done", "failed", "cancelled"):
        return {"status": "skipped_duplicate_dispatch"}
    await run_in_threadpool(_do_segment_landcover, job)
    return {"status": "done"}


# ── Vegetation Coverage & Gaps ──────────────────────────────────────────────

def _do_vegetation_gaps(job: SegmentationJob):
    update_job(job.job_id, "running", "Starting vegetation coverage analysis...")
    publish_status(job.job_id, "running", "Starting vegetation coverage analysis...")

    cog_gcs_path = f"users/{job.clerk_id}/cogs/{job.image_id}.tif"

    with tempfile.TemporaryDirectory() as tmpdir:
        geojson_path = os.path.join(tmpdir, "vegetation_gaps.geojson")

        try:
            src_path = _fetch_source_raster(job.job_id, job.clerk_id, job.image_id, tmpdir, cog_gcs_path)
            src_path = _apply_aoi_clip(src_path, cog_gcs_path, job.params or {}, tmpdir, job.job_id)

            from vegetation_gaps import detect_vegetation_gaps

            def _update(msg):
                update_job(job.job_id, "running", msg)
                publish_status(job.job_id, "running", msg)

            stats = detect_vegetation_gaps(
                src_path=src_path,
                geojson_path=geojson_path,
                job_id=job.job_id,
                update_job_fn=_update,
            )

            img_meta = extract_metadata(src_path)
            epsg = int(img_meta["epsg"]) if img_meta.get("epsg") else None
            _upload_patch_outputs(
                job.job_id, tmpdir, geojson_path, "vegetation_gaps",
                "Vegetation & gaps (GeoJSON)", "Vegetation & gaps (shapefile)", epsg,
                image_name=get_image_name(job.image_id),
            )

            summary_msg = (f"Done — {stats['vegetation_pct']}% vegetation cover, "
                            f"{stats['gap_count']} gaps ({stats['gap_area_ha']} ha)")
            bbox = img_meta.get("bbox", {})
            update_job_summary(job.job_id, {
                **stats,
                "bbox": [bbox.get("minx"), bbox.get("miny"), bbox.get("maxx"), bbox.get("maxy")]
                if bbox else None
            })
            update_job(job.job_id, "done", summary_msg)
            publish_status(job.job_id, "done", summary_msg)

        except Exception as e:
            update_job(job.job_id, "failed", str(e))
            publish_status(job.job_id, "failed", str(e))
            logging.error("Vegetation gaps analysis failed for job %s: %s", job.job_id, str(e))


@app.post("/analyze/vegetation-gaps")
async def analyze_vegetation_gaps(job: SegmentationJob):
    """Runs synchronously within the request — see the identical note on
    /transform above, and the duplicate-dispatch note on /analyze/segment."""
    fail_stale_running_jobs()
    if get_job_status(job.job_id) in ("done", "failed", "cancelled"):
        return {"status": "skipped_duplicate_dispatch"}
    await run_in_threadpool(_do_vegetation_gaps, job)
    return {"status": "done"}


# ── Crop Row & Gap Analysis ─────────────────────────────────────────────────

def _do_crop_rows(job: SegmentationJob):
    update_job(job.job_id, "running", "Starting crop row analysis...")
    publish_status(job.job_id, "running", "Starting crop row analysis...")

    cog_gcs_path = f"users/{job.clerk_id}/cogs/{job.image_id}.tif"

    with tempfile.TemporaryDirectory() as tmpdir:
        geojson_path = os.path.join(tmpdir, "crop_rows.geojson")

        try:
            src_path = _fetch_source_raster(job.job_id, job.clerk_id, job.image_id, tmpdir, cog_gcs_path)
            src_path = _apply_aoi_clip(src_path, cog_gcs_path, job.params or {}, tmpdir, job.job_id)

            from crop_rows import analyze_crop_rows

            def _update(msg):
                update_job(job.job_id, "running", msg)
                publish_status(job.job_id, "running", msg)

            stats = analyze_crop_rows(
                src_path=src_path,
                geojson_path=geojson_path,
                job_id=job.job_id,
                update_job_fn=_update,
            )

            img_meta = extract_metadata(src_path)
            epsg = int(img_meta["epsg"]) if img_meta.get("epsg") else None
            _upload_patch_outputs(
                job.job_id, tmpdir, geojson_path, "crop_rows",
                "Crop rows & gaps (GeoJSON)", "Crop rows & gaps (shapefile)", epsg,
                image_name=get_image_name(job.image_id),
            )

            rows_msg = f"{stats['estimated_row_count']} rows @ {stats['row_spacing_m']}m spacing" \
                if stats["row_spacing_m"] else "no clear row pattern found"
            summary_msg = f"Done — {rows_msg}, {stats['gap_count']} gaps ({stats['gap_area_ha']} ha)"
            bbox = img_meta.get("bbox", {})
            update_job_summary(job.job_id, {
                **stats,
                "bbox": [bbox.get("minx"), bbox.get("miny"), bbox.get("maxx"), bbox.get("maxy")]
                if bbox else None
            })
            update_job(job.job_id, "done", summary_msg)
            publish_status(job.job_id, "done", summary_msg)

        except Exception as e:
            update_job(job.job_id, "failed", str(e))
            publish_status(job.job_id, "failed", str(e))
            logging.error("Crop row analysis failed for job %s: %s", job.job_id, str(e))


@app.post("/analyze/crop-rows")
async def analyze_crop_rows_endpoint(job: SegmentationJob):
    """Runs synchronously within the request — see the identical note on
    /transform above, and the duplicate-dispatch note on /analyze/segment."""
    fail_stale_running_jobs()
    if get_job_status(job.job_id) in ("done", "failed", "cancelled"):
        return {"status": "skipped_duplicate_dispatch"}
    await run_in_threadpool(_do_crop_rows, job)
    return {"status": "done"}


# ── Change Detection ──────────────────────────────────────────────────────────

class ChangeDetectionJob(BaseModel):
    job_id: str
    image_id: str
    image_id_2: str
    params: dict = {}
    clerk_id: str = ""


def _do_change_detection(job: ChangeDetectionJob):
    update_job(job.job_id, "running", "Starting change detection...")
    publish_status(job.job_id, "running", "Starting change detection...")

    cog_gcs_before = f"users/{job.clerk_id}/cogs/{job.image_id}.tif"
    cog_gcs_after  = f"users/{job.clerk_id}/cogs/{job.image_id_2}.tif"

    with tempfile.TemporaryDirectory() as tmpdir:
        geojson_path = os.path.join(tmpdir, "change.geojson")

        try:
            path_before = _fetch_source_raster(job.job_id, job.clerk_id, job.image_id, tmpdir,
                                                cog_gcs_before, filename="before.tif")
            path_after  = _fetch_source_raster(job.job_id, job.clerk_id, job.image_id_2, tmpdir,
                                                cog_gcs_after, filename="after.tif")

            from change_detection import detect_change

            def _update(msg):
                update_job(job.job_id, "running", msg)
                publish_status(job.job_id, "running", msg)

            stats = detect_change(
                path_before=path_before,
                path_after=path_after,
                geojson_path=geojson_path,
                job_id=job.job_id,
                tmpdir=tmpdir,
                update_job_fn=_update,
            )

            import rasterio as _rio
            with _rio.open(path_before) as _src:
                epsg = _src.crs.to_epsg() if _src.crs else None

            _upload_patch_outputs(
                job.job_id, tmpdir, geojson_path, "change",
                "Change detection (GeoJSON)", "Change detection (shapefile)", epsg,
                image_name=f"{get_image_name(job.image_id)}_vs_{get_image_name(job.image_id_2)}",
            )

            bbox4326 = None
            ob = stats.get("bbox")
            if ob:
                if epsg and epsg != 4326:
                    from rasterio.warp import transform_bounds
                    l, b, r, t = transform_bounds(f"EPSG:{epsg}", "EPSG:4326",
                                                   ob["minx"], ob["miny"], ob["maxx"], ob["maxy"])
                    bbox4326 = [l, b, r, t]
                else:
                    bbox4326 = [ob["minx"], ob["miny"], ob["maxx"], ob["maxy"]]

            summary_msg = (f"Done — {stats['high_confidence_area_ha']} ha high-confidence change "
                            f"({stats['loss_area_ha']} ha loss, {stats['gain_area_ha']} ha gain)")
            update_job_summary(job.job_id, {**stats, "bbox": bbox4326})
            update_job(job.job_id, "done", summary_msg)
            publish_status(job.job_id, "done", summary_msg)

        except Exception as e:
            update_job(job.job_id, "failed", str(e))
            publish_status(job.job_id, "failed", str(e))
            logging.error("Change detection failed for job %s: %s", job.job_id, str(e))


@app.post("/analyze/change-detection")
async def analyze_change_detection(job: ChangeDetectionJob):
    """Runs synchronously within the request — see the identical note on
    /transform above, and the duplicate-dispatch note on /analyze/segment."""
    fail_stale_running_jobs()
    if get_job_status(job.job_id) in ("done", "failed", "cancelled"):
        return {"status": "skipped_duplicate_dispatch"}
    await run_in_threadpool(_do_change_detection, job)
    return {"status": "done"}


# ── Anotación (etapa 2): muestra de una celda lista / descarga de una ronda ──
# Síncronos a propósito (igual que /transform): Cloud Run puede apagar la
# instancia apenas se responde, así que no se usan BackgroundTasks.
import annotation_samples as _anot


@app.post("/annotation/sample")
def annotation_sample(req: dict):
    out = _anot.process_sample_request(req, get_conn, GCS_BUCKET)
    if out["status"] != "ok":
        # 500 → Cloud Tasks reintenta según la política de la cola; el visor
        # ya muestra el error y permite reintentar a mano.
        raise HTTPException(status_code=500, detail=out["error"])
    return out


@app.post("/annotation/export")
def annotation_export(req: dict):
    out = _anot.process_export_request(req, get_conn, GCS_BUCKET)
    if out["status"] != "ok":
        raise HTTPException(status_code=500, detail=out["error"])
    return out

