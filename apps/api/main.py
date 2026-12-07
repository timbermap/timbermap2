import os
import json
import time
import requests as http_requests
from datetime import timedelta
from fastapi import FastAPI, HTTPException, Response, Header, Depends
from fastapi.middleware.cors import CORSMiddleware
from google.cloud import storage
import google.auth.transport.requests
import google.oauth2.id_token
from pydantic import BaseModel
from typing import Optional
from dotenv import load_dotenv

from webhooks import router as webhook_router
from stats import router as stats_router
from superadmin import router as superadmin_router, models_router
from account import router as account_router
from annotation import router as annotation_router
from annotation_round import router as annotation_round_router

from database import (
    ensure_user, get_user_id, get_conn, get_tiles_conn, TilesBusy, get_quota_status,
    insert_image, insert_vector,
    get_images, get_vectors, get_jobs,
    insert_job,
    get_model_by_id,
    get_image_by_id,
    get_vector_bbox_wgs84,
    check_model_permission,
    insert_job_ml,
    get_job_outputs,
    delete_job,
    ensure_is_public_column,
    reconcile_stale_raster_ingest_jobs,
)
from tasks import (
    enqueue_raster_ingest, enqueue_vector_ingest,
    enqueue_raster_transform, enqueue_vector_transform,
    enqueue_ml_job, enqueue_raster_analysis,
    run_raster_ingest_job,
)

load_dotenv()

app = FastAPI(title="Timbermap API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "https://timbermap.com",
        "https://www.timbermap.com",
        "https://app.timbermap.com",
        "https://new.timbermap.com",
        "https://timbermap-web-tjrp7tcqaa-uc.a.run.app",
        "https://timbermap-web-788407107542.us-central1.run.app",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(webhook_router)
app.include_router(stats_router, prefix="/stats", tags=["stats"])
app.include_router(superadmin_router)
app.include_router(models_router)
app.include_router(account_router)
app.include_router(annotation_router)
app.include_router(annotation_round_router)

CLEANUP_WORKER_URL = os.getenv("CLEANUP_WORKER_URL", "https://timbermap-cleanup-worker-tjrp7tcqaa-uc.a.run.app")
CLEANUP_INTERNAL_SECRET = os.getenv("CLEANUP_INTERNAL_SECRET")


def cleanup_worker_headers() -> dict:
    """Auth headers for calling the cleanup worker: an OIDC identity token
    (required now that the service is IAM-restricted to this service account)
    plus the app-level shared secret it also checks."""
    headers = {}
    if CLEANUP_INTERNAL_SECRET:
        headers["x-internal-secret"] = CLEANUP_INTERNAL_SECRET
    try:
        auth_req = google.auth.transport.requests.Request()
        token = google.oauth2.id_token.fetch_id_token(auth_req, CLEANUP_WORKER_URL)
        headers["Authorization"] = f"Bearer {token}"
    except Exception as e:
        print(f"Failed to fetch OIDC token for cleanup worker: {e}")
    return headers


RASTER_WORKER_URL = os.getenv("RASTER_WORKER_URL", "https://timbermap-raster-worker-tjrp7tcqaa-uc.a.run.app")


def raster_worker_headers() -> dict:
    """OIDC identity token for calling the raster worker directly (it's
    IAM-restricted to this service account, --no-allow-unauthenticated)."""
    headers = {}
    try:
        auth_req = google.auth.transport.requests.Request()
        token = google.oauth2.id_token.fetch_id_token(auth_req, RASTER_WORKER_URL)
        headers["Authorization"] = f"Bearer {token}"
    except Exception as e:
        print(f"Failed to fetch OIDC token for raster worker: {e}")
    return headers


GCS_BUCKET = os.getenv("GCS_BUCKET", "timbermap-data")


def get_db_conn():
    from database import get_conn
    return get_conn()


# ── Pydantic models ───────────────────────────────────────────────────────────

class SignedUrlRequest(BaseModel):
    filename: str
    content_type: str
    clerk_id: str
    # Optional: Clerk's client-side user object can transiently have an
    # empty emailAddresses array (seen in production — a real account,
    # "laboreomdp", hit this and got a hard 422 on every upload attempt).
    # ensure_user() is only a fallback for a user row that doesn't exist yet
    # anyway — an existing user doesn't need email/username re-sent on
    # every upload.
    email: Optional[str] = None
    username: Optional[str] = None
    file_type: str = "raster"
    filesize: Optional[int] = 0

class ConfirmUploadRequest(BaseModel):
    clerk_id: str
    filename: str
    gcs_path: str
    filesize: Optional[int] = 0
    file_type: str = "raster"
    file_id: Optional[str] = None
    # Set only when the client confirmed a downsample after /upload/check-size
    # flagged this file as too large to convert at native resolution — see
    # enqueue_raster_ingest. Never affects the original upload, only the
    # COG/thumbnail/display artifacts generated for map viewing.
    target_resolution_m: Optional[float] = None


class CheckUploadSizeRequest(BaseModel):
    gcs_path: str

class TransformImageRequest(BaseModel):
    clerk_id: str
    image_id: str
    new_epsg: Optional[str] = None
    new_resolution_x: Optional[float] = None
    new_resolution_y: Optional[float] = None

class TransformVectorRequest(BaseModel):
    clerk_id: str
    vector_id: str
    new_epsg: str

class AoiRequest(BaseModel):
    clerk_id: str
    name: str
    geojson: dict

class RunModelRequest(BaseModel):
    clerk_id: str
    model_id: str
    image_id: str
    image_id_2: Optional[str] = None
    vector_id: Optional[str] = None
    params: Optional[dict] = None


# ── Health ────────────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    return {"status": "ok", "service": "timbermap-api"}


# ── Upload ────────────────────────────────────────────────────────────────────

@app.post("/upload/signed-url")
def get_signed_url(req: SignedUrlRequest):
    try:
        import uuid as _uuid
        if req.email and req.username:
            ensure_user(req.clerk_id, req.email, req.username)
        elif not get_user_id(req.clerk_id):
            raise HTTPException(
                status_code=400,
                detail="Account not fully loaded yet — refresh the page and try again.",
            )

        quota = get_quota_status(req.clerk_id)
        if quota and quota["storage_limit_gb"] is not None:
            limit_bytes = quota["storage_limit_gb"] * 1e9
            if quota["storage_bytes"] + (req.filesize or 0) > limit_bytes:
                raise HTTPException(
                    status_code=403,
                    detail=f"Storage limit reached ({quota['storage_limit_gb']} GB on your plan). "
                           f"Delete something or upgrade to free up space.",
                )

        client = storage.Client()
        bucket = client.bucket(GCS_BUCKET)
        if req.file_type == "raster":
            # Use a UUID as the GCS filename to avoid collisions on same-name uploads.
            # The original filename is preserved in the DB.
            ext = "." + req.filename.rsplit(".", 1)[-1] if "." in req.filename else ""
            file_id = str(_uuid.uuid4())
            gcs_path = f"users/{req.clerk_id}/rasters/{file_id}{ext}"
        else:
            file_id = None
            gcs_path = f"users/{req.clerk_id}/vectors/{req.filename}"
        blob = bucket.blob(gcs_path)
        # Signed URL PUT — GCS supports up to 5TB, 6h expiration for large files
        url = blob.generate_signed_url(
            version="v4", expiration=timedelta(hours=6),
            method="PUT", content_type=req.content_type,
        )
        return {"url": url, "gcs_path": gcs_path, "file_id": file_id}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/upload/check-size")
def check_upload_size(req: CheckUploadSizeRequest):
    """Header-only size check (no download) run right after the raw file
    lands in GCS, before /upload/confirm triggers the heavy ingest — lets
    the frontend ask the client to confirm a downsample instead of just
    rejecting an oversized file. Proxies to the raster worker, which has
    the GDAL/rasterio setup for reading via /vsigs/.

    One retry on failure: this worker is capped at max-instances=3, so a
    burst of concurrent uploads/transforms can transiently leave "no
    available instance" for this call specifically — that's a should-retry
    condition, not a real failure, and giving up here silently costs the
    client the whole downsample offer (falls back to the old hard
    rejection in ingest_job.py instead)."""
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            r = http_requests.post(
                f"{RASTER_WORKER_URL}/check-size",
                json={"gcs_path": req.gcs_path},
                headers=raster_worker_headers(), timeout=60,
            )
            r.raise_for_status()
            return r.json()
        except http_requests.HTTPError as e:
            last_exc = e
            body = e.response.text if e.response is not None else str(e)
            status = e.response.status_code if e.response is not None else 500
            if attempt == 0 and status in (404, 429, 500, 503):
                time.sleep(2)
                continue
            raise HTTPException(status_code=status, detail=body)
        except Exception as e:
            last_exc = e
            if attempt == 0:
                time.sleep(2)
                continue
            raise HTTPException(status_code=500, detail=str(e))
    raise HTTPException(status_code=500, detail=str(last_exc))


@app.post("/upload/confirm")
def confirm_upload(req: ConfirmUploadRequest):
    try:
        user_id = get_user_id(req.clerk_id)
        if not user_id:
            raise HTTPException(status_code=404, detail="User not found")
        if req.file_type == "raster":
            file_id = insert_image(user_id, req.filename, req.gcs_path, req.filesize, req.file_id)
            job_id = insert_job(user_id, "raster_ingest", {
                "image_id": str(file_id), "gcs_path": req.gcs_path, "filename": req.filename
            })
            enqueue_raster_ingest(str(job_id), str(file_id), req.gcs_path, req.filename, req.clerk_id,
                                   target_resolution_m=req.target_resolution_m)
        else:
            file_id = insert_vector(user_id, req.filename, req.gcs_path, req.filesize)
            job_id = insert_job(user_id, "vector_ingest", {
                "vector_id": str(file_id), "gcs_path": req.gcs_path, "filename": req.filename
            })
            enqueue_vector_ingest(str(job_id), str(file_id), req.gcs_path, req.filename)
        return {"file_id": str(file_id), "job_id": str(job_id), "status": "queued"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def require_internal_secret(x_internal_secret: str = Header(None, alias="x-internal-secret")) -> None:
    if not CLEANUP_INTERNAL_SECRET or x_internal_secret != CLEANUP_INTERNAL_SECRET:
        raise HTTPException(status_code=403, detail="Forbidden")


class TriggerRasterIngestRequest(BaseModel):
    job_id: str
    image_id: str
    gcs_path: str
    filename: str
    clerk_id: str = ""
    target_resolution_m: Optional[float] = None


@app.post("/internal/trigger-raster-ingest", dependencies=[Depends(require_internal_secret)])
def trigger_raster_ingest(req: TriggerRasterIngestRequest):
    """Cloud Tasks calls this once a slot on the raster-ingest-trigger queue
    frees up (max-concurrent-dispatches caps how many run at once — see
    enqueue_raster_ingest in tasks.py) and this actually starts the Cloud
    Run Job execution. Kept as a separate near-instant endpoint rather than
    doing the ingest itself here, since this service is publicly reachable
    (--allow-unauthenticated) and can't hold a request open for a
    multi-minute/hour ingest the way the internal-only workers do."""
    reconcile_stale_raster_ingest_jobs()
    run_raster_ingest_job(req.job_id, req.image_id, req.gcs_path, req.filename, req.clerk_id,
                           target_resolution_m=req.target_resolution_m)
    return {"triggered": True, "job_id": req.job_id}


# ── Images ────────────────────────────────────────────────────────────────────

@app.get("/images/{clerk_id}")
def list_images(clerk_id: str):
    user_id = get_user_id(clerk_id)
    if not user_id:
        return {"images": []}
    images = get_images(user_id)
    for img in images:
        if img.get('created_at'):
            img['created_at'] = img['created_at'].isoformat()
    return {"images": images}


@app.post("/images/transform")
def transform_image(req: TransformImageRequest):
    try:
        user_id = get_user_id(req.clerk_id)
        if not user_id:
            raise HTTPException(status_code=404, detail="User not found")
        job_id = insert_job(user_id, "raster_transform", {
            "image_id": req.image_id, "new_epsg": req.new_epsg,
            "new_resolution_x": req.new_resolution_x, "new_resolution_y": req.new_resolution_y,
        })
        res_m = req.new_resolution_x or req.new_resolution_y or None
        if req.new_epsg or res_m:
            target_epsg = req.new_epsg
            if not target_epsg:
                conn = get_db_conn()
                cur = conn.cursor()
                cur.execute("SELECT epsg, bbox_minx, bbox_miny, bbox_maxx, bbox_maxy FROM images WHERE id = %s", (req.image_id,))
                row = cur.fetchone()
                cur.close(); conn.close()
                current_epsg = row["epsg"] if row and row["epsg"] else None
                # If image is in a geographic CRS (degrees) and user wants metric resolution,
                # auto-select the UTM zone from the image centroid
                if res_m and current_epsg in ("4326", "4269", "4258", "4230") :
                    minx = row["bbox_minx"]; maxx = row["bbox_maxx"]
                    miny = row["bbox_miny"]; maxy = row["bbox_maxy"]
                    if minx is not None and miny is not None:
                        lon = (minx + maxx) / 2
                        lat = (miny + maxy) / 2
                        zone = int((lon + 180) / 6) + 1
                        target_epsg = str(32600 + zone if lat >= 0 else 32700 + zone)
                    else:
                        target_epsg = current_epsg
                else:
                    target_epsg = current_epsg
            enqueue_raster_transform(str(job_id), req.image_id, target_epsg, res_m, req.clerk_id)
        return {"job_id": str(job_id), "status": "queued", "target_epsg": target_epsg if (req.new_epsg or res_m) else None}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/images/{image_id}/thumbnail")
def thumbnail_image(image_id: str, clerk_id: str):
    user_id = get_user_id(clerk_id)
    if not user_id:
        raise HTTPException(status_code=404, detail="User not found")
    images = get_images(user_id)
    if not any(str(i["id"]) == image_id for i in images):
        raise HTTPException(status_code=403, detail="Not found")
    try:
        client = storage.Client()
        bucket = client.bucket(GCS_BUCKET)
        url = _cached_signed_url(
            bucket, f"users/{clerk_id}/thumbnails/{image_id}.jpg",
            expiration=timedelta(hours=1), cache_ttl=2700,
        )
        return {"url": url}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/images/{image_id}")
def delete_image(image_id: str, clerk_id: str):
    user_id = get_user_id(clerk_id)
    if not user_id:
        raise HTTPException(status_code=404, detail="User not found")
    images = get_images(user_id)
    if not any(str(i["id"]) == image_id for i in images):
        raise HTTPException(status_code=403, detail="Not authorized or not found")
    try:
        r = http_requests.delete(f"{CLEANUP_WORKER_URL}/raster/{image_id}", headers=cleanup_worker_headers(), timeout=60)
        r.raise_for_status()
        return {"deleted": "image", "image_id": image_id}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/images/{image_id}/download")
def download_image(image_id: str, clerk_id: str):
    user_id = get_user_id(clerk_id)
    if not user_id:
        raise HTTPException(status_code=404, detail="User not found")
    images = get_images(user_id)
    img = next((i for i in images if str(i["id"]) == image_id), None)
    if not img:
        raise HTTPException(status_code=404, detail="Image not found")
    try:
        client = storage.Client()
        bucket = client.bucket(GCS_BUCKET)
        blob = bucket.blob(img["gcs_path"])
        url = blob.generate_signed_url(version="v4", expiration=timedelta(hours=1), method="GET")
        return {"url": url}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ── Vectors ───────────────────────────────────────────────────────────────────

@app.get("/vectors/{clerk_id}")
def list_vectors(clerk_id: str):
    user_id = get_user_id(clerk_id)
    if not user_id:
        return {"vectors": []}
    vectors = get_vectors(user_id)
    for v in vectors:
        if v.get('created_at'):
            v['created_at'] = v['created_at'].isoformat()
    return {"vectors": vectors}


@app.post("/vectors/transform")
def transform_vector(req: TransformVectorRequest):
    try:
        user_id = get_user_id(req.clerk_id)
        if not user_id:
            raise HTTPException(status_code=404, detail="User not found")
        job_id = insert_job(user_id, "vector_transform", {
            "vector_id": req.vector_id, "new_epsg": req.new_epsg,
        })
        enqueue_vector_transform(str(job_id), req.vector_id, req.new_epsg)
        return {"job_id": str(job_id), "status": "queued"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/vectors/{vector_id}")
def delete_vector(vector_id: str, clerk_id: str):
    user_id = get_user_id(clerk_id)
    if not user_id:
        raise HTTPException(status_code=404, detail="User not found")
    vectors = get_vectors(user_id)
    if not any(str(v["id"]) == vector_id for v in vectors):
        raise HTTPException(status_code=403, detail="Not authorized or not found")
    try:
        r = http_requests.delete(f"{CLEANUP_WORKER_URL}/vector/{vector_id}", headers=cleanup_worker_headers(), timeout=60)
        r.raise_for_status()
        return {"deleted": "vector", "vector_id": vector_id}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/vectors/{vector_id}/download")
def download_vector(vector_id: str, clerk_id: str):
    user_id = get_user_id(clerk_id)
    if not user_id:
        raise HTTPException(status_code=404, detail="User not found")
    vectors = get_vectors(user_id)
    vec = next((v for v in vectors if str(v["id"]) == vector_id), None)
    if not vec:
        raise HTTPException(status_code=404, detail="Vector not found")
    try:
        client = storage.Client()
        bucket = client.bucket(GCS_BUCKET)
        blob = bucket.blob(vec["gcs_path"])
        url = blob.generate_signed_url(version="v4", expiration=timedelta(hours=1), method="GET")
        return {"url": url}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/vectors/{vector_id}/preview")
def preview_vector(vector_id: str, clerk_id: str):
    user_id = get_user_id(clerk_id)
    if not user_id:
        raise HTTPException(status_code=404, detail="User not found")
    vectors = get_vectors(user_id)
    if not any(str(v["id"]) == vector_id for v in vectors):
        raise HTTPException(status_code=403, detail="Not found")
    table = f"vec_{vector_id.replace('-', '_')}"
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(f'SELECT GeometryType(geometry) AS gtype, count(*) AS n FROM vectors."{table}" GROUP BY 1 ORDER BY 2 DESC LIMIT 1')
        gtype_row = cur.fetchone()
        is_point = bool(gtype_row) and gtype_row["gtype"] in ("POINT", "MULTIPOINT")
        n_rows = int(gtype_row["n"]) if gtype_row else 0

        cur.execute(f"""
            SELECT
                ST_XMin(ST_Extent(ST_Transform(geometry, 4326))) AS minx,
                ST_YMin(ST_Extent(ST_Transform(geometry, 4326))) AS miny,
                ST_XMax(ST_Extent(ST_Transform(geometry, 4326))) AS maxx,
                ST_YMax(ST_Extent(ST_Transform(geometry, 4326))) AS maxy
            FROM vectors."{table}"
        """)
        ext = cur.fetchone()
        if not ext or ext["minx"] is None:
            raise HTTPException(status_code=404, detail="No geometry")
        minx, miny, maxx, maxy = float(ext["minx"]), float(ext["miny"]), float(ext["maxx"]), float(ext["maxy"])
        w = maxx - minx
        h = maxy - miny
        # Make square with padding to center smaller dimension
        size = max(w, h) or 0.0001
        pad  = size * 0.10
        cx, cy = (minx + maxx) / 2, (miny + maxy) / 2
        half = size / 2 + pad
        sw = size * 0.006

        # ST_AsSVG has no representation for POINT/MULTIPOINT as a <path d>
        # (it emits raw cx/cy fragments meant for <circle>) — buffer points
        # into small circles instead. Huge point clouds are randomly sampled
        # for the thumbnail; only the preview is approximate.
        if is_point:
            src = (
                f'(SELECT geometry FROM vectors."{table}" ORDER BY random() LIMIT 2000) g'
                if n_rows > 2000 else f'vectors."{table}" g'
            )
            geom_sql = f"ST_Buffer(ST_Transform(g.geometry, 4326), {size * 0.006}, 4)"
        else:
            src = f'vectors."{table}" g'
            geom_sql = "ST_Transform(g.geometry, 4326)"

        cur.execute(f"""
            SELECT ST_AsSVG(ST_Collect({geom_sql}), 0, 4) AS path
            FROM {src}
        """)
        row = cur.fetchone()
    finally:
        cur.close(); conn.close()
    if not row or not row["path"]:
        raise HTTPException(status_code=404, detail="No geometry")
    # ST_AsSVG flips Y (SVG Y↓, geo Y↑) — viewBox must account for that
    vb_x  = cx - half
    vb_y  = -(cy + half)   # negate because ST_AsSVG negates Y
    vb_w  = half * 2
    vb_h  = half * 2
    # ST_AsSVG joins the paths of a heterogeneous collection (multiple
    # features) with ";" — valid only inside <animate values="...">, not as
    # a single <path d="..."> value. Split into one <path> per sub-geometry.
    subpaths = [p.strip() for p in row["path"].split(";") if p.strip()]
    path_elements = "".join(
        f'<path d="{p}" fill="#6AA8A0" fill-opacity="0.40" stroke="#3D7A72" '
        f'stroke-width="{sw}" stroke-linejoin="round"/>'
        for p in subpaths
    )
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb_x} {vb_y} {vb_w} {vb_h}" '
        f'preserveAspectRatio="xMidYMid meet">'
        f'{path_elements}'
        f'</svg>'
    )
    return Response(
        content=svg, media_type="image/svg+xml",
        headers={"X-Bbox": f"{minx},{miny},{maxx},{maxy}", "Access-Control-Expose-Headers": "X-Bbox"},
    )


@app.post("/vectors/from-aoi")
def create_vector_from_aoi(req: AoiRequest):
    import json as json_lib
    try:
        user_id = get_user_id(req.clerk_id)
        if not user_id:
            raise HTTPException(status_code=404, detail="User not found")

        name     = req.name.strip() or "AOI"
        filename = f"{name}.geojson"
        gcs_path = f"users/{req.clerk_id}/vectors/{name}.geojson"

        file_id = insert_vector(user_id, filename, gcs_path, 0)
        table   = f"vec_{str(file_id).replace('-', '_')}"
        geojson_str = json_lib.dumps(req.geojson)

        conn = get_db_conn()
        cur  = conn.cursor()

        cur.execute('CREATE SCHEMA IF NOT EXISTS "vectors"')
        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS "vectors"."{table}" (
                id SERIAL PRIMARY KEY,
                name TEXT,
                geometry geometry(Geometry, 4326)
            )
        """)
        cur.execute(f"""
            INSERT INTO "vectors"."{table}" (name, geometry)
            VALUES (%s, ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326))
        """, (name, geojson_str))

        cur.execute("SELECT ST_Area(ST_Transform(ST_GeomFromGeoJSON(%s), 3857)) / 10000 AS area_ha", (geojson_str,))
        area_ha = round(cur.fetchone()["area_ha"], 2)

        cur.execute("""
            UPDATE vectors SET status = 'ready', epsg = '4326',
            geometry_type = 'Polygon', area_ha = %s WHERE id = %s
        """, (area_ha, file_id))

        conn.commit()
        cur.close()
        conn.close()

        # Upload GeoJSON to GCS so ML worker can download it as AOI
        client = storage.Client()
        blob = client.bucket(GCS_BUCKET).blob(gcs_path)
        feature = {"type": "Feature", "geometry": req.geojson, "properties": {"name": name}}
        geojson_fc = json_lib.dumps({"type": "FeatureCollection", "features": [feature]})
        blob.upload_from_string(geojson_fc, content_type="application/json")

        return {"vector_id": str(file_id), "name": filename, "area_ha": area_ha}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/vectors/{vector_id}/tiles/{z}/{x}/{y}")
def vector_tiles(vector_id: str, z: int, x: int, y: int, clerk_id: str):
    # Tile requests come in bursts (a vector layer loads dozens of z/x/y
    # tiles in parallel) and this instance's Postgres connection ceiling is
    # small — a dedicated pool (get_tiles_conn(), separate from the
    # one every other endpoint shares) means a tile burst can only ever
    # exhaust its own small slice, not starve uploads/job-listing/etc. One
    # connection covers both the ownership check and the MVT query, instead
    # of the get_user_id() + get_vectors() round trips this used to make
    # against the main pool before even reaching here.
    table = f"vec_{vector_id.replace('-', '_')}"

    conn = None
    try:
        conn = get_tiles_conn()
        cur  = conn.cursor()
        cur.execute("""
            SELECT v.id FROM vectors v JOIN users u ON u.id = v.owner_id
            WHERE v.id = %s AND u.clerk_id = %s
        """, (vector_id, clerk_id))
        if not cur.fetchone():
            raise HTTPException(status_code=403, detail="Not authorized or not found")

        cur.execute(f"""
            SELECT ST_AsMVT(tile, 'layer', 4096, 'geom') AS mvt
            FROM (
                SELECT
                    ST_AsMVTGeom(
                        ST_Transform(geometry, 3857),
                        ST_TileEnvelope(%s, %s, %s),
                        4096, 64, true
                    ) AS geom,
                    *
                FROM "vectors"."{table}"
                WHERE geometry IS NOT NULL
                  AND ST_Intersects(
                      ST_Transform(geometry, 3857),
                      ST_TileEnvelope(%s, %s, %s)
                  )
            ) tile
            WHERE geom IS NOT NULL
        """, (z, x, y, z, x, y))
        row = cur.fetchone()
        cur.close()

        mvt_data = bytes(row["mvt"]) if row and row["mvt"] else b""
        return Response(
            content=mvt_data,
            media_type="application/x-protobuf",
            headers={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "public, max-age=3600",
            }
        )
    except HTTPException:
        raise
    except TilesBusy:
        return Response(status_code=503, headers={"Retry-After": "2", "Access-Control-Allow-Origin": "*"})
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn is not None:
            conn.close()


# (output_id, clerk_id) → fila de job_outputs ya autorizada, 60 s. Evita repetir
# el JOIN de permiso en cada uno de las decenas de tiles que pide el mapa.
_JOB_OUTPUT_TILE_AUTH: dict[tuple[str, str], tuple[float, dict]] = {}


@app.get("/job-outputs/{output_id}/tiles/{z}/{x}/{y}")
def job_output_tiles(output_id: str, z: int, x: int, y: int, clerk_id: str):
    """Same MVT-serving mechanism as /vectors/{id}/tiles, but for job
    outputs stored in the 'job_vectors' schema (e.g. the crown-count grid) —
    job_outputs has no owner_id of its own, so permission is checked via
    job_outputs.job_id -> jobs.owner_id instead of the vectors table.

    Uses the dedicated tiles pool (get_tiles_conn()), not the main
    one — see its docstring. The ownership check runs on the same
    connection as the MVT query, one checkout per request."""
    conn = None
    try:
        conn = get_tiles_conn()   # espera conexión libre en vez de fallar (ver database.py)
        cur  = conn.cursor()
        hit = _JOB_OUTPUT_TILE_AUTH.get((output_id, clerk_id))
        if hit and hit[0] > time.time():
            out = hit[1]
        else:
            cur.execute("""
                SELECT jo.id, jo.job_id, jo.layer_type, jo.gcs_path, jo.output_type
                FROM job_outputs jo
                JOIN jobs j ON j.id = jo.job_id
                JOIN users u ON u.id = j.owner_id
                WHERE jo.id = %s AND u.clerk_id = %s
            """, (output_id, clerk_id))
            out = cur.fetchone()
            if not out:
                raise HTTPException(status_code=403, detail="Not authorized or not found")
            out = dict(out)
            if len(_JOB_OUTPUT_TILE_AUTH) > 5000:
                _JOB_OUTPUT_TILE_AUTH.clear()
            _JOB_OUTPUT_TILE_AUTH[(output_id, clerk_id)] = (time.time() + 60, out)

        # gcs_path holds the bare job_vectors table name for outputs created
        # after this endpoint stopped assuming one tiled layer per job (a job
        # can now have both the count grid and a raw-points layer) — rows from
        # before that still have gcs_path empty, so fall back to the original
        # job_id-derived grid table name for those.
        table = out.get("gcs_path") or f"grid_{str(out['job_id']).replace('-', '_')}"

        # Raw detection points have no natural per-tile cap the way grid cells
        # do (a grid is at most a few thousand cells for the whole image; a
        # point layer can be 200k+ features) — at low zoom, one tile can cover
        # the entire image, so cap rows per tile or a wide-zoom view ships the
        # whole point cloud in one response. Plain LIMIT, no ORDER BY — an
        # ORDER BY random() here has to sort every matching row on every tile
        # request, which for a wide low-zoom tile over a 200k+ row table is
        # expensive. The rows themselves are pre-shuffled on disk at write
        # time (see blob_detection.py), so a cheap unordered LIMIT already
        # returns an unbiased spread instead of one dense corner.
        row_limit_clause = "LIMIT 5000" if out.get("output_type") == "points_tiles" else ""

        cur.execute(f"""
            SELECT ST_AsMVT(tile, 'layer', 4096, 'geom') AS mvt
            FROM (
                SELECT
                    ST_AsMVTGeom(
                        ST_Transform(geometry, 3857),
                        ST_TileEnvelope(%s, %s, %s),
                        4096, 64, true
                    ) AS geom,
                    *
                FROM "job_vectors"."{table}"
                WHERE geometry IS NOT NULL
                  AND ST_Intersects(
                      ST_Transform(geometry, 3857),
                      ST_TileEnvelope(%s, %s, %s)
                  )
                {row_limit_clause}
            ) tile
            WHERE geom IS NOT NULL
        """, (z, x, y, z, x, y))
        row = cur.fetchone()
        cur.close()

        mvt_data = bytes(row["mvt"]) if row and row["mvt"] else b""
        return Response(
            content=mvt_data,
            media_type="application/x-protobuf",
            headers={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "public, max-age=3600",
            }
        )
    except HTTPException:
        raise
    except TilesBusy:
        return Response(status_code=503, headers={"Retry-After": "2", "Access-Control-Allow-Origin": "*"})
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        # Always return the connection to the pool, including on a query
        # failure — this used to only run on the success path, so any
        # exception here leaked a connection until Python's GC happened to
        # collect it, compounding exactly the pool-exhaustion failure above.
        if conn is not None:
            conn.close()


# ── Jobs ──────────────────────────────────────────────────────────────────────

@app.get("/jobs/{clerk_id}")
def list_jobs(clerk_id: str):
    user_id = get_user_id(clerk_id)
    if not user_id:
        return {"jobs": []}
    conn = get_db_conn()
    cur  = conn.cursor()
    cur.execute("""
        SELECT
            j.id, j.type, j.status, j.message,
            j.input_ref, j.output_ref,
            j.model_id, j.input_image_id, j.input_vector_id,
            j.input_params, j.summary,
            j.started_at, j.finished_at, j.created_at,
            m.name  AS model_name,
            m.pipeline_type AS pipeline_type,
            i.filename AS image_filename,
            v.filename AS vector_filename
        FROM jobs j
        LEFT JOIN models m  ON m.id  = j.model_id
        LEFT JOIN images i  ON i.id  = j.input_image_id
        LEFT JOIN vectors v ON v.id  = j.input_vector_id
        WHERE j.owner_id = %s AND j.deleted_at IS NULL
        ORDER BY j.created_at DESC
        LIMIT 200
    """, (str(user_id),))
    rows = cur.fetchall()
    cur.close(); conn.close()
    jobs = []
    for j in rows:
        d = dict(j)
        for field in ['created_at', 'started_at', 'finished_at']:
            if d.get(field):
                d[field] = d[field].isoformat()
        for field in ['input_ref', 'output_ref', 'input_params', 'summary']:
            if d.get(field) and isinstance(d[field], str):
                try: d[field] = json.loads(d[field])
                except: pass
        jobs.append(d)
    return {"jobs": jobs}




@app.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, clerk_id: str):
    """Marks a queued/running job as cancelled so workers stop at next checkpoint."""
    user_id = get_user_id(clerk_id)
    if not user_id:
        raise HTTPException(status_code=404, detail="User not found")
    conn = get_db_conn()
    cur  = conn.cursor()
    # Get job info before cancelling so we can restore related resources
    cur.execute("SELECT input_ref, type, input_image_id, input_vector_id FROM jobs WHERE id = %s AND owner_id = %s", (job_id, str(user_id)))
    job_row = cur.fetchone()
    cur.execute("""
        UPDATE jobs SET status = 'cancelled', message = 'Cancelled by user', finished_at = now()
        WHERE id = %s AND owner_id = %s AND status IN ('queued', 'running')
    """, (job_id, str(user_id)))
    updated = cur.rowcount
    # Restore related image/vector to 'ready' so they're not stuck
    if updated and job_row:
        input_ref = job_row["input_ref"] or {}
        if isinstance(input_ref, str):
            import json as _j; input_ref = _j.loads(input_ref)
        job_type = job_row["type"] or ""
        # ML jobs store image/vector id directly; ingest/transform jobs use input_ref
        image_id = job_row.get("input_image_id") or input_ref.get("image_id")
        vector_id = job_row.get("input_vector_id") or input_ref.get("vector_id")
        if image_id:
            cur.execute("UPDATE images SET status = 'ready' WHERE id = %s AND owner_id = %s", (image_id, str(user_id)))
        if vector_id:
            cur.execute("UPDATE vectors SET status = 'ready' WHERE id = %s AND owner_id = %s", (vector_id, str(user_id)))
    conn.commit()
    cur.close()
    conn.close()
    if not updated:
        raise HTTPException(status_code=404, detail="Job not found or already finished")
    return {"status": "cancelled"}


@app.delete("/jobs/{job_id}")
def remove_job(job_id: str, clerk_id: str):
    """Deletes a job, its DB outputs, and GCS files."""
    user_id = get_user_id(clerk_id)
    if not user_id:
        raise HTTPException(status_code=404, detail="User not found")
    try:
        gcs_paths = delete_job(job_id, str(user_id))
        # Delete GCS files
        client = storage.Client()
        bucket = client.bucket(GCS_BUCKET)
        deleted_files = []
        for path in gcs_paths:
            try:
                bucket.blob(path).delete()
                deleted_files.append(path)
            except Exception:
                pass
        return {"deleted": True, "job_id": job_id, "files_deleted": len(deleted_files)}
    except ValueError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _validate_image_for_model(model: dict, image: dict, label: str = "The selected image"):
    """Raises HTTPException if image doesn't meet model's declared band/
    resolution requirements. Shared between the primary image and (for
    two-image models like change detection) the second image."""
    min_bands = model.get("min_bands")
    if min_bands and image.get("num_bands") is not None and image["num_bands"] < min_bands:
        raise HTTPException(
            status_code=400,
            detail=f"This model requires at least {min_bands} bands (e.g. RGB+NIR) — "
                   f"{label.lower()} only has {image['num_bands']}.",
        )

    required_gsd = model.get("required_gsd_cm")
    if required_gsd:
        image_gsd_cm = _image_gsd_cm(image)
        # Finer imagery than required is fine (more detail, not less) —
        # only block when the image is meaningfully coarser than what the
        # model was designed for.
        if image_gsd_cm and image_gsd_cm > float(required_gsd) * 1.5:
            raise HTTPException(
                status_code=400,
                detail=f"This model requires imagery at ~{required_gsd}cm/px or finer — "
                       f"{label.lower()} is ~{image_gsd_cm:.0f}cm/px, too coarse to process reliably.",
            )


def _image_gsd_cm(image: dict) -> Optional[float]:
    """Average pixel size in cm, converting degrees to meters for
    geographic-CRS images (pixel_size_x/y is stored in the source file's
    native CRS units, which is only meters if it was already projected)."""
    px, py = image.get("pixel_size_x"), image.get("pixel_size_y")
    if px is None or py is None:
        return None
    if image.get("epsg") == "4326":
        import math
        lat = ((image.get("bbox_miny") or 0) + (image.get("bbox_maxy") or 0)) / 2
        m_per_deg_lat = 111320.0
        m_per_deg_lon = 111320.0 * math.cos(math.radians(lat))
        px, py = px * m_per_deg_lon, py * m_per_deg_lat
    return (px + py) / 2 * 100


@app.post("/jobs/run-model")
def run_model(req: RunModelRequest):
    """Enqueues an inference job. Routes to raster or ML worker based on model type."""
    try:
        user_id = get_user_id(req.clerk_id)
        if not user_id:
            raise HTTPException(status_code=404, detail="User not found")

        model = get_model_by_id(req.model_id)
        if not model:
            raise HTTPException(status_code=404, detail="Model not found or inactive")

        if not check_model_permission(str(user_id), req.model_id):
            raise HTTPException(status_code=403, detail="No permission to run this model")

        quota = get_quota_status(req.clerk_id)
        if quota and quota["weekly_job_limit"] is not None and quota["jobs_this_week"] >= quota["weekly_job_limit"]:
            raise HTTPException(
                status_code=403,
                detail=f"Weekly processing limit reached ({quota['weekly_job_limit']} jobs on your plan). "
                       f"Try again next week or upgrade your plan.",
            )

        required_input = model.get("required_vector_input")
        if isinstance(required_input, str):
            try: required_input = json.loads(required_input)
            except Exception: required_input = None
        if required_input and required_input.get("required", True) is not False and not req.vector_id:
            raise HTTPException(
                status_code=400,
                detail=f"This model requires a {required_input.get('label', 'vector')} input",
            )

        # Reject up front if the image doesn't meet the model's declared
        # band/resolution requirements — instead of queuing a job that a
        # worker would either crash on or silently produce garbage from.
        image = get_image_by_id(req.image_id)
        if not image:
            raise HTTPException(status_code=404, detail="Image not found")
        _validate_image_for_model(model, image, label="The selected image")

        if model.get("requires_second_image"):
            if not req.image_id_2:
                raise HTTPException(status_code=400, detail="This model requires two images to compare")
            image_2 = get_image_by_id(req.image_id_2)
            if not image_2:
                raise HTTPException(status_code=404, detail="Second image not found")
            _validate_image_for_model(model, image_2, label="The second image")

        # If a vector is being used (AOI or required input), reject up front
        # if it doesn't even overlap the image — instead of queuing a job
        # that would just clip to nothing and fail (or silently no-op) deep
        # inside the worker.
        if req.vector_id:
            img_bbox = None
            if image and all(image.get(k) is not None for k in ["bbox_minx", "bbox_miny", "bbox_maxx", "bbox_maxy"]):
                img_bbox = [image["bbox_minx"], image["bbox_miny"], image["bbox_maxx"], image["bbox_maxy"]]
            vec_bbox = get_vector_bbox_wgs84(req.vector_id)
            if img_bbox and vec_bbox:
                overlaps = not (
                    vec_bbox[2] < img_bbox[0] or vec_bbox[0] > img_bbox[2] or
                    vec_bbox[3] < img_bbox[1] or vec_bbox[1] > img_bbox[3]
                )
                if not overlaps:
                    raise HTTPException(
                        status_code=400,
                        detail="The selected shapefile doesn't overlap the image — nothing to process.",
                    )

        job_id = insert_job_ml(
            owner_id=str(user_id),
            model_id=req.model_id,
            image_id=req.image_id,
            vector_id=req.vector_id,
            params=req.params or {},
        )

        model_type = model.get("type", "ml")
        print(f"run_model: model_type={model_type} model_id={req.model_id}")

        if model_type == "raster":
            raster_params = {**(req.params or {})}
            if req.vector_id:
                raster_params["vector_id"] = req.vector_id
            enqueue_raster_analysis(
                job_id=job_id,
                model_id=req.model_id,
                image_id=req.image_id,
                params=raster_params,
                clerk_id=req.clerk_id,
                pipeline_type=model.get("pipeline_type", ""),
                image_id_2=req.image_id_2 if model.get("requires_second_image") else None,
            )
        else:
            enqueue_ml_job(
                job_id=job_id,
                model_id=req.model_id,
                image_id=req.image_id,
                vector_id=req.vector_id,
                params=req.params or {},
            )

        return {"job_id": job_id, "status": "queued", "model_id": req.model_id}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/jobs/{job_id}/outputs")
def list_job_outputs(job_id: str, clerk_id: str):
    """Returns all outputs of an ML job with signed URLs."""
    user_id = get_user_id(clerk_id)
    if not user_id:
        raise HTTPException(status_code=404, detail="User not found")

    outputs = get_job_outputs(job_id)
    if not outputs:
        return {"outputs": []}

    client = storage.Client()
    bucket = client.bucket(GCS_BUCKET)
    api_url = os.getenv("API_PUBLIC_URL", "https://timbermap-api-tjrp7tcqaa-uc.a.run.app")

    result = []
    for out in outputs:
        item = dict(out)
        if item.get('created_at'):
            item['created_at'] = item['created_at'].isoformat()

        # A vector_tiles output lives in PostGIS, not GCS — no gcs_path to
        # sign, and it's viewed via the tile endpoint instead of a view_url.
        if out.get('layer_type') == 'vector_tiles':
            item['download_url'] = None
            item['tiles_url'] = f"{api_url}/job-outputs/{out['id']}/tiles/{{z}}/{{x}}/{{y}}?clerk_id={clerk_id}"
            result.append(item)
            continue

        try:
            item['download_url'] = bucket.blob(out['gcs_path']).generate_signed_url(
                version="v4", expiration=timedelta(hours=1), method="GET"
            )
        except Exception:
            item['download_url'] = None

        if out.get('is_visualizable'):
            try:
                item['view_url'] = bucket.blob(out['gcs_path']).generate_signed_url(
                    version="v4", expiration=timedelta(days=7), method="GET"
                )
            except Exception:
                item['view_url'] = None

        result.append(item)

    return {"outputs": result}


@app.get("/jobs/{job_id}/outputs/download-all")
def download_all_outputs(job_id: str, clerk_id: str):
    """Returns signed URLs for all outputs. Frontend bundles with JSZip."""
    user_id = get_user_id(clerk_id)
    if not user_id:
        raise HTTPException(status_code=404, detail="User not found")

    outputs = get_job_outputs(job_id)
    client = storage.Client()
    bucket = client.bucket(GCS_BUCKET)

    files = []
    for out in outputs:
        try:
            url = bucket.blob(out['gcs_path']).generate_signed_url(
                version="v4", expiration=timedelta(hours=1), method="GET"
            )
            files.append({
                "filename": out['gcs_path'].split("/")[-1],
                "label":    out['label'],
                "url":      url,
            })
        except Exception:
            pass

    return {"files": files, "job_id": job_id}


# ── Layers ────────────────────────────────────────────────────────────────────

# Signed URLs are valid 7 days, but generating a fresh one on every /layers
# call means the query string (and therefore the browser cache key) changes
# on every page load — so the same COG bytes get re-downloaded from scratch
# every time the map opens. Cache the URL string itself for a while so
# repeat loads within that window reuse the same URL and actually hit the
# browser's HTTP cache. Per-instance only (no shared cache), which is fine:
# it just needs to survive across a user's own repeat page loads.
_SIGNED_URL_CACHE: dict[str, tuple[str, float]] = {}


def _cached_signed_url(bucket, path: str, expiration=timedelta(days=7), cache_ttl: int = 3600) -> str:
    now = time.time()
    cached = _SIGNED_URL_CACHE.get(path)
    if cached and cached[1] > now:
        return cached[0]
    url = bucket.blob(path).generate_signed_url(
        version="v4", expiration=expiration, method="GET"
    )
    _SIGNED_URL_CACHE[path] = (url, now + cache_ttl)
    return url


@app.get("/layers/{clerk_id}")
def get_layers(clerk_id: str):
    user_id = get_user_id(clerk_id)
    if not user_id:
        return {"layers": []}

    images  = get_images(user_id)
    vectors = get_vectors(user_id)
    layers  = []
    client  = storage.Client()
    bucket  = client.bucket(GCS_BUCKET)

    for img in images:
        if img.get("status") == "ready":
            try:
                cog_subdir = "cogs_display" if img.get("has_display_cog") else "cogs"
                cog_path = f"users/{clerk_id}/{cog_subdir}/{img['id']}.tif"
                signed_url = _cached_signed_url(bucket, cog_path)
                bbox = None
                if all(img.get(k) is not None for k in ["bbox_minx", "bbox_miny", "bbox_maxx", "bbox_maxy"]):
                    bbox = [
                        float(img["bbox_minx"]), float(img["bbox_miny"]),
                        float(img["bbox_maxx"]), float(img["bbox_maxy"]),
                    ]
                layers.append({
                    "id":         img["id"],
                    "name":       img["filename"],
                    "type":       "raster",
                    "cog_url":    signed_url,
                    "epsg":       img.get("epsg"),
                    "bbox":       bbox,
                    "num_bands":  img.get("num_bands"),
                })
            except Exception:
                pass

    api_url = os.getenv("API_PUBLIC_URL", "https://timbermap-api-tjrp7tcqaa-uc.a.run.app")
    for vec in vectors:
        if vec.get("status") == "ready":
            bbox = None
            try:
                table = f"vec_{str(vec['id']).replace('-', '_')}"
                conn = get_db_conn()
                cur = conn.cursor()
                cur.execute(f"""
                    SELECT ST_Extent(ST_Transform(geometry, 4326)) as ext
                    FROM "vectors"."{table}"
                    WHERE geometry IS NOT NULL
                """)
                row = cur.fetchone()
                cur.close(); conn.close()
                if row and row["ext"]:
                    import re
                    nums = re.findall(r"[-0-9.]+", str(row["ext"]))
                    if len(nums) == 4:
                        bbox = [float(nums[0]), float(nums[1]), float(nums[2]), float(nums[3])]
            except Exception:
                pass
            layers.append({
                "id":        vec["id"],
                "name":      vec["filename"],
                "type":      "vector",
                "tiles_url": f"{api_url}/vectors/{vec['id']}/tiles/{{z}}/{{x}}/{{y}}?clerk_id={clerk_id}",
                "epsg":      vec.get("epsg"),
                "bbox":      bbox,
            })

    return {"layers": layers}
# ── Add to apps/api/main.py ───────────────────────────────────────────────────
# These 3 endpoints power the catalog page

from fastapi import Header, Query
import resend  # already used in webhooks

UPGRADE_EMAIL = "sebastian@timbermap.com"
RESEND_API_KEY = os.getenv("RESEND_API_KEY")


_PUBLIC_MODEL_SELECT = """
    SELECT
        m.id, m.name, m.slug, m.description, m.pipeline_type,
        COALESCE(m.output_types, '[]'::jsonb) AS output_types,
        COALESCE(m.is_free, false) AS is_free,
        m.required_gsd_cm,
        m.image_type_note,
        m.required_vector_input,
        m.product_card,
        (SELECT gcs_path FROM model_artifacts ma
         WHERE ma.model_id = m.id AND ma.artifact_key = 'sample_image_small') AS small_path,
        (SELECT gcs_path FROM model_artifacts ma
         WHERE ma.model_id = m.id AND ma.artifact_key = 'sample_image_large') AS large_path
    FROM models m
    WHERE m.is_active = true AND m.is_public = true
"""


def _public_model_rows_to_dicts(rows):
    bucket = storage.Client().bucket(GCS_BUCKET)
    result = []
    for r in rows:
        d = dict(r)
        small_path = d.pop("small_path")
        large_path = d.pop("large_path")
        d["sample_image_small_url"] = _cached_signed_url(bucket, small_path, expiration=timedelta(hours=1), cache_ttl=2700) if small_path else None
        d["sample_image_large_url"] = _cached_signed_url(bucket, large_path, expiration=timedelta(hours=1), cache_ttl=2700) if large_path else None
        result.append(d)
    return result


@app.get("/public/models")
async def get_public_models():
    """Unauthenticated — powers the marketing Landing page's model showcase
    and the public model catalog. No per-user fields (has_access,
    is_visible, etc.), just what's safe to show anyone. Custom
    (is_public=false) models are excluded unconditionally here — there's no
    user context to check an exception against on a public page."""
    ensure_is_public_column()
    conn = get_db_conn()
    cur  = conn.cursor()
    cur.execute(_PUBLIC_MODEL_SELECT + " ORDER BY m.is_free DESC, m.name")
    rows = cur.fetchall()
    cur.close(); conn.close()
    return _public_model_rows_to_dicts(rows)


@app.get("/public/models/{slug}")
async def get_public_model_detail(slug: str):
    """Unauthenticated — powers the public per-model detail page. Same
    is_public exclusion as get_public_models — a direct/guessed link to a
    custom model's slug 404s the same as a nonexistent one."""
    ensure_is_public_column()
    conn = get_db_conn()
    cur  = conn.cursor()
    cur.execute(_PUBLIC_MODEL_SELECT + " AND m.slug = %s", (slug,))
    row = cur.fetchone()
    cur.close(); conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Model not found")
    return _public_model_rows_to_dicts([row])[0]


@app.get("/catalog/models")
async def get_catalog_models(x_clerk_id: str = Header(None)):
    """All models in DB with whether this user has access and has requested
    upgrade. Custom (is_public=false) models are excluded UNLESS the
    requesting user already has a user_model_permissions row for them —
    that's what keeps a custom model out of catalog browsing/discovery for
    everyone else while still letting the client it was assigned to see and
    run it (the run page reads from this same endpoint)."""
    if not x_clerk_id:
        raise HTTPException(status_code=401)
    ensure_is_public_column()
    conn = get_db_conn()
    cur  = conn.cursor()
    cur.execute("""
        SELECT
            m.id,
            m.name,
            m.slug,
            m.description,
            m.pipeline_type,
            COALESCE(m.output_types, '[]'::jsonb) AS output_types,
            COALESCE(m.is_free, false) AS is_free,
            COALESCE(m.is_public, true) AS is_public,
            m.required_vector_input,
            m.required_gsd_cm,
            m.min_bands,
            m.requires_second_image,
            m.image_type_note,
            m.product_card,
            EXISTS(
                SELECT 1 FROM user_model_permissions um
                JOIN users u ON u.id = um.user_id
                WHERE um.model_id = m.id AND u.clerk_id = %s
            ) AS has_access,
            COALESCE((
                SELECT um.is_visible FROM user_model_permissions um
                JOIN users u ON u.id = um.user_id
                WHERE um.model_id = m.id AND u.clerk_id = %s
            ), true) AS is_visible,
            EXISTS(
                SELECT 1 FROM upgrade_requests ur
                JOIN users u ON u.id = ur.user_id
                WHERE ur.model_id = m.id AND u.clerk_id = %s
                AND ur.status = 'pending'
            ) AS upgrade_requested,
            (SELECT gcs_path FROM model_artifacts ma
             WHERE ma.model_id = m.id AND ma.artifact_key = 'sample_image_small') AS sample_image_path
        FROM models m
        WHERE m.is_active = true
          AND (
              m.is_public = true
              OR EXISTS(
                  SELECT 1 FROM user_model_permissions um
                  JOIN users u ON u.id = um.user_id
                  WHERE um.model_id = m.id AND u.clerk_id = %s
              )
          )
        ORDER BY m.is_free DESC, m.name
    """, (x_clerk_id, x_clerk_id, x_clerk_id, x_clerk_id))
    rows = cur.fetchall()
    cur.close(); conn.close()
    bucket = storage.Client().bucket(GCS_BUCKET)
    result = []
    for r in rows:
        d = dict(r)
        path = d.pop("sample_image_path")
        d["sample_image_url"] = _cached_signed_url(bucket, path, expiration=timedelta(hours=1), cache_ttl=2700) if path else None
        result.append(d)
    return result


@app.post("/catalog/activate")
async def activate_free_model(
    body: dict,
    x_clerk_id: str = Header(None),
):
    """Grant a free model to the user instantly."""
    if not x_clerk_id:
        raise HTTPException(status_code=401)
    model_id = body.get("model_id")
    conn = get_db_conn()
    cur  = conn.cursor()
    cur.execute("SELECT org_role FROM users WHERE clerk_id = %s", (x_clerk_id,))
    row = cur.fetchone()
    if row and row["org_role"] == "member":
        cur.close(); conn.close()
        raise HTTPException(status_code=403, detail="Ask your team admin to grant you access to this model")
    # Verify model is free
    cur.execute("SELECT id FROM models WHERE id = %s AND is_free = true AND is_active = true", (model_id,))
    if not cur.fetchone():
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail="Model is not free or does not exist")
    # Grant access
    cur.execute("""
        INSERT INTO user_model_permissions (user_id, model_id)
        SELECT u.id, %s FROM users u WHERE u.clerk_id = %s
        ON CONFLICT DO NOTHING
    """, (model_id, x_clerk_id))
    conn.commit()
    cur.close(); conn.close()
    return {"status": "activated"}


@app.post("/catalog/request-upgrade")
async def request_upgrade(
    body: dict,
    x_clerk_id: str = Header(None),
):
    """Log upgrade request in DB and send emails to user + admin."""
    if not x_clerk_id:
        raise HTTPException(status_code=401)

    model_id   = body.get("model_id")
    model_name = body.get("model_name", "")
    message    = body.get("message", "")

    conn = get_db_conn()
    cur  = conn.cursor()

    # Get user info
    cur.execute("""
        SELECT u.id, u.email, u.username, u.org_role FROM users u WHERE u.clerk_id = %s
    """, (x_clerk_id,))
    user = cur.fetchone()
    if not user:
        cur.close(); conn.close()
        raise HTTPException(status_code=404, detail="User not found")
    if user["org_role"] == "member":
        cur.close(); conn.close()
        raise HTTPException(status_code=403, detail="Ask your team admin to grant you access to this model")

    # Record request in DB
    cur.execute("""
        CREATE TABLE IF NOT EXISTS upgrade_requests (
            id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id    UUID REFERENCES users(id),
            model_id   UUID REFERENCES models(id),
            message    TEXT,
            status     TEXT DEFAULT 'pending',
            created_at TIMESTAMPTZ DEFAULT NOW()
        )
    """)
    cur.execute("""
        INSERT INTO upgrade_requests (user_id, model_id, message)
        VALUES (%s, %s, %s)
        ON CONFLICT DO NOTHING
    """, (user["id"], model_id, message))
    conn.commit()
    cur.close(); conn.close()

    # Send email to admin
    if RESEND_API_KEY:
        resend.api_key = RESEND_API_KEY
        try:
            # Email to admin
            resend.Emails.send({
                "from": "Timbermap <contact@timbermap.com>",
                "to": [UPGRADE_EMAIL],
                "subject": f"Upgrade request: {model_name}",
                "html": f"""
                    <h2>New upgrade request</h2>
                    <p><b>User:</b> {user['username']} ({user['email']})</p>
                    <p><b>Model:</b> {model_name}</p>
                    <p><b>Message:</b><br>{message}</p>
                    <p><a href="https://timbermap-web-tjrp7tcqaa-uc.a.run.app/dashboard/admin">
                        Open admin panel →
                    </a></p>
                """
            })
            # Confirmation email to user
            resend.Emails.send({
                "from": "Timbermap <contact@timbermap.com>",
                "to": [user["email"]],
                "subject": f"We received your request for {model_name}",
                "html": f"""
                    <h2>Request received</h2>
                    <p>Hi {user['username']},</p>
                    <p>We received your request for access to <b>{model_name}</b>.</p>
                    <p>We'll review it and get back to you within 24 hours.</p>
                    <p>Your message:<br><em>{message}</em></p>
                    <br>
                    <p>— The Timbermap team</p>
                """
            })
        except Exception as e:
            print(f"Email error: {e}")

    return {"status": "requested"}

@app.post("/catalog/toggle-visibility")
async def toggle_model_visibility(
    body: dict,
    x_clerk_id: str = Header(None),
):
    """Show or hide a model from the user models page."""
    if not x_clerk_id:
        raise HTTPException(status_code=401)
    model_id = body.get("model_id")
    visible  = body.get("visible", True)
    conn = get_db_conn()
    cur  = conn.cursor()
    cur.execute("""
        UPDATE user_model_permissions
        SET is_visible = %s
        WHERE model_id = %s
          AND user_id = (SELECT id FROM users WHERE clerk_id = %s)
    """, (visible, model_id, x_clerk_id))
    conn.commit()
    cur.close(); conn.close()
    return {"status": "updated", "visible": visible}


@app.post("/catalog/contact")
async def catalog_contact(
    body: dict,
    x_clerk_id: str = Header(None),
):
    """Send a custom model inquiry email to admin."""
    if not x_clerk_id:
        raise HTTPException(status_code=401)

    message = body.get("message", "")

    conn = get_db_conn()
    cur  = conn.cursor()
    cur.execute("SELECT email, username FROM users WHERE clerk_id = %s", (x_clerk_id,))
    user = cur.fetchone()
    cur.close(); conn.close()

    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if RESEND_API_KEY:
        resend.api_key = RESEND_API_KEY
        try:
            resend.Emails.send({
                "from": "Timbermap <contact@timbermap.com>",
                "to": [UPGRADE_EMAIL],
                "subject": "Custom model inquiry",
                "html": f"""
                    <h2>Custom model inquiry</h2>
                    <p><b>From:</b> {user['username']} ({user['email']})</p>
                    <p><b>Message:</b><br>{message}</p>
                """
            })
            resend.Emails.send({
                "from": "Timbermap <contact@timbermap.com>",
                "to": [user["email"]],
                "subject": "We received your inquiry",
                "html": f"""
                    <h2>Message received</h2>
                    <p>Hi {user['username']},</p>
                    <p>Thanks for reaching out. We'll get back to you shortly.</p>
                    <p>Your message:<br><em>{message}</em></p>
                    <br>
                    <p>— The Timbermap team</p>
                """
            })
        except Exception as e:
            print(f"Email error: {e}")

    return {"status": "sent"}


# ── Superadmin: Upgrade Requests ──────────────────────────────────────────────

@app.get("/superadmin/upgrade-requests")
async def list_upgrade_requests(x_clerk_id: str = Header(None)):
    """List all upgrade requests (superadmin only)."""
    if not x_clerk_id:
        raise HTTPException(status_code=401)
    conn = get_db_conn()
    cur  = conn.cursor()
    # Check superadmin
    cur.execute("SELECT is_superadmin FROM users WHERE clerk_id = %s", (x_clerk_id,))
    row = cur.fetchone()
    if not row or not row["is_superadmin"]:
        cur.close(); conn.close()
        raise HTTPException(status_code=403)
    cur.execute("""
        SELECT ur.id, ur.status, ur.message, ur.created_at,
               u.email AS user_email, u.username AS user_username,
               m.id AS model_id, m.name AS model_name
        FROM upgrade_requests ur
        JOIN users u ON u.id = ur.user_id
        JOIN models m ON m.id = ur.model_id
        ORDER BY ur.created_at DESC
    """)
    rows = cur.fetchall()
    cur.close(); conn.close()
    result = []
    for r in rows:
        d = dict(r)
        if d.get("created_at"):
            d["created_at"] = d["created_at"].isoformat()
        result.append(d)
    return {"requests": result}


@app.post("/superadmin/upgrade-requests/{request_id}/approve")
async def approve_upgrade_request(request_id: str, x_clerk_id: str = Header(None)):
    """Approve upgrade request: grant model access + notify user."""
    if not x_clerk_id:
        raise HTTPException(status_code=401)
    conn = get_db_conn()
    cur  = conn.cursor()
    # Check superadmin
    cur.execute("SELECT is_superadmin FROM users WHERE clerk_id = %s", (x_clerk_id,))
    row = cur.fetchone()
    if not row or not row["is_superadmin"]:
        cur.close(); conn.close()
        raise HTTPException(status_code=403)
    # Get request info
    cur.execute("""
        SELECT ur.id, ur.user_id, ur.model_id,
               u.email, u.username, m.name AS model_name
        FROM upgrade_requests ur
        JOIN users u ON u.id = ur.user_id
        JOIN models m ON m.id = ur.model_id
        WHERE ur.id = %s
    """, (request_id,))
    req = cur.fetchone()
    if not req:
        cur.close(); conn.close()
        raise HTTPException(status_code=404)
    # Grant model access
    cur.execute("""
        INSERT INTO user_model_permissions (user_id, model_id)
        VALUES (%s, %s)
        ON CONFLICT DO NOTHING
    """, (req["user_id"], req["model_id"]))
    # Update status
    cur.execute("UPDATE upgrade_requests SET status = 'approved' WHERE id = %s", (request_id,))
    conn.commit()
    cur.close(); conn.close()
    # Send email to user
    if RESEND_API_KEY:
        resend.api_key = RESEND_API_KEY
        try:
            resend.Emails.send({
                "from": "Timbermap <contact@timbermap.com>",
                "to": [req["email"]],
                "subject": f"Access granted: {req['model_name']}",
                "html": f"""
                    <h2>Your request was approved!</h2>
                    <p>Hi {req['username']},</p>
                    <p>You now have access to <b>{req['model_name']}</b>.</p>
                    <p>Head to your <a href="https://timbermap-web-tjrp7tcqaa-uc.a.run.app/dashboard/models">models page</a> to start using it.</p>
                    <br>
                    <p>— The Timbermap team</p>
                """
            })
        except Exception as e:
            print(f"Email error: {e}")
    return {"status": "approved"}


@app.post("/superadmin/upgrade-requests/{request_id}/reject")
async def reject_upgrade_request(request_id: str, x_clerk_id: str = Header(None)):
    """Reject upgrade request + notify user."""
    if not x_clerk_id:
        raise HTTPException(status_code=401)
    conn = get_db_conn()
    cur  = conn.cursor()
    # Check superadmin
    cur.execute("SELECT is_superadmin FROM users WHERE clerk_id = %s", (x_clerk_id,))
    row = cur.fetchone()
    if not row or not row["is_superadmin"]:
        cur.close(); conn.close()
        raise HTTPException(status_code=403)
    # Get request info
    cur.execute("""
        SELECT ur.id, u.email, u.username, m.name AS model_name
        FROM upgrade_requests ur
        JOIN users u ON u.id = ur.user_id
        JOIN models m ON m.id = ur.model_id
        WHERE ur.id = %s
    """, (request_id,))
    req = cur.fetchone()
    if not req:
        cur.close(); conn.close()
        raise HTTPException(status_code=404)
    # Update status
    cur.execute("UPDATE upgrade_requests SET status = 'rejected' WHERE id = %s", (request_id,))
    conn.commit()
    cur.close(); conn.close()
    # Send email to user
    if RESEND_API_KEY:
        resend.api_key = RESEND_API_KEY
        try:
            resend.Emails.send({
                "from": "Timbermap <contact@timbermap.com>",
                "to": [req["email"]],
                "subject": f"Update on your request: {req['model_name']}",
                "html": f"""
                    <h2>Request update</h2>
                    <p>Hi {req['username']},</p>
                    <p>Unfortunately we're not able to grant access to <b>{req['model_name']}</b> at this time.</p>
                    <p>Feel free to reach out if you have questions or want to discuss your use case.</p>
                    <br>
                    <p>— The Timbermap team</p>
                """
            })
        except Exception as e:
            print(f"Email error: {e}")
    return {"status": "rejected"}
