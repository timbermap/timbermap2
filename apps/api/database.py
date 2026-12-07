import os
import uuid
import json
import psycopg2
import psycopg2.extras
import psycopg2.pool
import threading
from dotenv import load_dotenv

load_dotenv()

_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_tiles_pool: psycopg2.pool.ThreadedConnectionPool | None = None

# This instance is db-f1-micro — Postgres's own max_connections there is 25,
# shared by every service (this API, the ml/raster/cleanup workers, Cloud
# SQL's own admin connections) AND by every Cloud Run instance the API scales
# to (--max-instances 10, each with its own independent in-process pool, so
# in principle up to 10x this many). 15 + 5 leaves real headroom instead of
# the previous 20 alone eating most of the 25 on a single instance.
_MAIN_POOL_MAXCONN  = 15
_TILES_POOL_MAXCONN = 5


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    global _pool
    if _pool is None:
        _pool = psycopg2.pool.ThreadedConnectionPool(
            minconn=1,
            maxconn=_MAIN_POOL_MAXCONN,
            host=os.getenv("DB_HOST", "127.0.0.1"),
            port=int(os.getenv("DB_PORT", 5432)),
            dbname=os.getenv("DB_NAME", "timbermap"),
            user=os.getenv("DB_USER", "postgres"),
            password=os.getenv("DB_PASSWORD"),
        )
    return _pool


def _get_tiles_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """A separate, small, dedicated pool for vector-tile serving (MapLibre
    fires dozens of parallel tile requests when a layer first loads) — on
    its own pool, a tile burst can only ever exhaust these 5 connections,
    never the main pool everything else (uploads, job listing, ...) depends
    on. Doesn't raise total capacity — it isolates one bursty, low-value-per-
    request consumer from the rest of the app; the DB itself is still capped
    at 25 connections total, shared across every instance and service."""
    global _tiles_pool
    if _tiles_pool is None:
        _tiles_pool = psycopg2.pool.ThreadedConnectionPool(
            minconn=1,
            maxconn=_TILES_POOL_MAXCONN,
            host=os.getenv("DB_HOST", "127.0.0.1"),
            port=int(os.getenv("DB_PORT", 5432)),
            dbname=os.getenv("DB_NAME", "timbermap"),
            user=os.getenv("DB_USER", "postgres"),
            password=os.getenv("DB_PASSWORD"),
        )
    return _tiles_pool


# ThreadedConnectionPool NO espera cuando se agota: lanza PoolError → 500.
# MapLibre pide decenas de tiles en paralelo (y FastAPI corre los endpoints
# sync en un threadpool de ~40 hilos), así que con 5 conexiones los tiles
# fallaban al azar. Este semáforo hace que el pedido número 6 ESPERE a que se
# libere una conexión (hasta _TILES_WAIT_S) en vez de fallar. Se libera en
# _PooledConn.close(). (2026-11, anotación 1d)
_TILES_SEM = threading.BoundedSemaphore(_TILES_POOL_MAXCONN)
_TILES_WAIT_S = 25


class TilesBusy(Exception):
    """No se liberó una conexión de tiles a tiempo (el endpoint responde 503)."""


class _PooledConn:
    """
    Transparent wrapper around a pooled psycopg2 connection.
    .close() returns the connection to the pool instead of closing it,
    so all existing call-sites (conn = get_conn() … conn.close()) work unchanged.
    __del__ is a safety net so connections are never permanently leaked if a
    caller forgets to call .close() or an exception bypasses it.
    """
    def __init__(self, pool: psycopg2.pool.ThreadedConnectionPool, conn, sem: threading.BoundedSemaphore | None = None):
        self._pool = pool
        self._conn = conn
        self._returned = False
        self._sem = sem

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        if not self._returned:
            self._returned = True
            # Roll back any open transaction so the connection is clean for reuse
            try:
                self._conn.rollback()
            except Exception:
                pass
            self._pool.putconn(self._conn)
            if self._sem is not None:
                self._sem.release()

    def __del__(self):
        self.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def get_conn() -> _PooledConn:
    pool = _get_pool()
    conn = pool.getconn()
    conn.cursor_factory = psycopg2.extras.RealDictCursor
    return _PooledConn(pool, conn)


def get_tiles_conn() -> _PooledConn:
    """Same as get_conn(), but from the small dedicated tiles pool — see
    _get_tiles_pool() for why this exists as a separate pool at all."""
    if not _TILES_SEM.acquire(timeout=_TILES_WAIT_S):
        raise TilesBusy("tiles pool busy")
    try:
        pool = _get_tiles_pool()
        conn = pool.getconn()
    except Exception:
        _TILES_SEM.release()
        raise
    conn.cursor_factory = psycopg2.extras.RealDictCursor
    return _PooledConn(pool, conn, _TILES_SEM)

# ── Users ────────────────────────────────────────────────────────────────────

def ensure_user(clerk_id: str, email: str, username: str):
    """Upsert, used as a fallback wherever a user might not exist yet (e.g. the
    Clerk webhook hasn't landed). New users need a personal account created
    alongside them — account_id is NOT NULL — same as webhooks.py user.created.

    The insert is ON CONFLICT (clerk_id) DO NOTHING — this function can race
    with the Clerk webhook itself landing at almost the same instant (both
    trying to provision the same brand-new user), and clerk_id is UNIQUE.
    Without conflict handling here, the loser of that race throws an
    unhandled IntegrityError instead of just falling back to the row the
    winner already created."""
    ensure_email_nullable()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id FROM users WHERE clerk_id = %s", (clerk_id,))
    existing = cur.fetchone()
    if existing:
        # Only overwrite email if we actually have one — a caller with a
        # transiently-empty client-side email (seen in production) must not
        # blank out a real address already on file.
        if email:
            cur.execute("UPDATE users SET email = %s WHERE clerk_id = %s", (email, clerk_id))
            conn.commit()
        cur.close()
        conn.close()
        return existing['id']

    cur.execute("INSERT INTO accounts DEFAULT VALUES RETURNING id")
    account_id = cur.fetchone()["id"]
    cur.execute("""
        INSERT INTO users (clerk_id, email, username, account_id)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (clerk_id) DO NOTHING
        RETURNING id
    """, (clerk_id, email or None, username, account_id))
    new_user = cur.fetchone()
    if new_user:
        # Free models are a base entitlement, not something anyone has to
        # activate — grant them immediately so they're already active/visible.
        cur.execute("""
            INSERT INTO user_model_permissions (user_id, model_id)
            SELECT %s, id FROM models WHERE is_free = true AND is_active = true
            ON CONFLICT DO NOTHING
        """, (new_user["id"],))
        conn.commit()
        cur.close()
        conn.close()
        return new_user['id']

    # Lost the race — the webhook (or a concurrent ensure_user call) already
    # created the row a moment earlier. The account row inserted just above
    # is an orphan, left behind (same accepted pattern as elsewhere in this
    # codebase, e.g. remove_teammate/leave_team's replacement accounts).
    conn.commit()
    cur.execute("SELECT id FROM users WHERE clerk_id = %s", (clerk_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row['id']

def get_quota_status(clerk_id: str):
    """Account-wide plan limits vs. current usage — the numbers that gate
    uploads and job runs. Returns None if the user doesn't exist."""
    ensure_derived_size_columns()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT u.account_id, a.plan, a.storage_limit_gb_override, a.weekly_job_limit_override
        FROM users u JOIN accounts a ON a.id = u.account_id
        WHERE u.clerk_id = %s
    """, (clerk_id,))
    me = cur.fetchone()
    if not me:
        cur.close(); conn.close()
        return None

    cur.execute("SELECT storage_limit_gb, weekly_job_limit FROM tier_limits WHERE tier = %s", (me["plan"],))
    tier_default = cur.fetchone() or {"storage_limit_gb": None, "weekly_job_limit": None}
    storage_limit_gb = me["storage_limit_gb_override"] if me["storage_limit_gb_override"] is not None else tier_default["storage_limit_gb"]
    weekly_job_limit = me["weekly_job_limit_override"] if me["weekly_job_limit_override"] is not None else tier_default["weekly_job_limit"]

    cur.execute("""
        SELECT
            (
                (SELECT COALESCE(SUM(i.filesize), 0)
                        + COALESCE(SUM(i.cog_filesize), 0)
                        + COALESCE(SUM(i.thumbnail_filesize), 0)
                        + COALESCE(SUM(i.display_cog_filesize), 0)
                 FROM images  i JOIN users u2 ON u2.id = i.owner_id WHERE u2.account_id = %(aid)s) +
                (SELECT COALESCE(SUM(v.filesize), 0) FROM vectors v JOIN users u2 ON u2.id = v.owner_id WHERE u2.account_id = %(aid)s) +
                (SELECT COALESCE(SUM(jo.file_size_bytes), 0) FROM job_outputs jo JOIN jobs j ON j.id = jo.job_id JOIN users u2 ON u2.id = j.owner_id WHERE u2.account_id = %(aid)s)
            ) AS storage_bytes,
            (SELECT COUNT(*) FROM jobs j JOIN users u2 ON u2.id = j.owner_id
             WHERE u2.account_id = %(aid)s AND j.created_at > now() - interval '7 days') AS jobs_this_week
    """, {"aid": me["account_id"]})
    usage = cur.fetchone()
    cur.close(); conn.close()
    return {
        "storage_limit_gb": storage_limit_gb,
        "storage_bytes": usage["storage_bytes"],
        "weekly_job_limit": weekly_job_limit,
        "jobs_this_week": usage["jobs_this_week"],
    }


def get_user_id(clerk_id: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id FROM users WHERE clerk_id = %s", (clerk_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row['id'] if row else None

def get_user_by_clerk_id(clerk_id: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE clerk_id = %s", (clerk_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return dict(row) if row else None

# ── Images ───────────────────────────────────────────────────────────────────

def insert_image(owner_id, filename, gcs_path, filesize, image_id=None):
    conn = get_conn()
    cur = conn.cursor()
    if image_id:
        cur.execute("""
            INSERT INTO images (id, owner_id, filename, gcs_path, filesize, status)
            VALUES (%s, %s, %s, %s, %s, 'uploaded')
            RETURNING id
        """, (image_id, owner_id, filename, gcs_path, filesize))
    else:
        cur.execute("""
            INSERT INTO images (owner_id, filename, gcs_path, filesize, status)
            VALUES (%s, %s, %s, %s, 'uploaded')
            RETURNING id
        """, (owner_id, filename, gcs_path, filesize))
    row = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    return row['id']

def get_images(owner_id):
    # error_message (client-facing ingest failure text) is added by
    # ensure_derived_size_columns — make sure it exists before selecting it.
    ensure_derived_size_columns()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT id, filename, gcs_path, epsg, num_bands,
               area_ha, filesize, status, created_at,
               bbox_minx, bbox_miny, bbox_maxx, bbox_maxy,
               pixel_size_x, pixel_size_y, has_display_cog,
               error_message
        FROM images WHERE owner_id = %s
        ORDER BY created_at DESC
    """, (owner_id,))
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return [dict(r) for r in rows]

def get_image_by_id(image_id: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT id, filename, gcs_path, epsg, num_bands, owner_id,
               area_ha, filesize, status, created_at,
               bbox_minx, bbox_miny, bbox_maxx, bbox_maxy,
               pixel_size_x, pixel_size_y, has_display_cog
        FROM images WHERE id = %s
    """, (image_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return dict(row) if row else None

# ── Vectors ──────────────────────────────────────────────────────────────────

def insert_vector(owner_id, filename, gcs_path, filesize):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO vectors (owner_id, filename, gcs_path, filesize, status)
        VALUES (%s, %s, %s, %s, 'uploaded')
        RETURNING id
    """, (owner_id, filename, gcs_path, filesize))
    row = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    return row['id']

_fields_column_ensured = False

def ensure_vector_fields_column():
    """Lazy schema change, same convention as ensure_is_public_column() —
    'fields' holds the attribute column names of an uploaded shapefile
    (e.g. ['RODAL', 'CD_USO_SOLO', ...]), captured at ingest time so the
    run panel can tell a client upfront whether their shapefile has what a
    model needs, instead of only finding out after the job finishes."""
    global _fields_column_ensured
    if _fields_column_ensured:
        return
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("ALTER TABLE vectors ADD COLUMN IF NOT EXISTS fields jsonb")
    conn.commit()
    cur.close()
    conn.close()
    _fields_column_ensured = True

def get_vectors(owner_id):
    ensure_vector_fields_column()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT id, filename, gcs_path, epsg, geometry_type,
               area_ha, filesize, status, created_at, fields
        FROM vectors WHERE owner_id = %s
        ORDER BY created_at DESC
    """, (owner_id,))
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return [dict(r) for r in rows]

def get_vector_bbox_wgs84(vector_id: str):
    """WGS84 bbox [minx,miny,maxx,maxy] of a vector's actual geometry, or None
    if it has no rows / doesn't exist. Used to pre-flight-check that an AOI
    vector actually overlaps the target image before queuing a job."""
    conn = get_conn()
    cur = conn.cursor()
    table = f"vec_{str(vector_id).replace('-', '_')}"
    try:
        cur.execute(f"""
            SELECT ST_Extent(ST_Transform(geometry, 4326)) AS ext
            FROM "vectors"."{table}"
            WHERE geometry IS NOT NULL
        """)
        row = cur.fetchone()
    except Exception:
        cur.close(); conn.close()
        return None
    cur.close(); conn.close()
    if not row or not row["ext"]:
        return None
    import re
    nums = re.findall(r"[-0-9.]+", str(row["ext"]))
    if len(nums) != 4:
        return None
    return [float(n) for n in nums]


# ── Jobs ─────────────────────────────────────────────────────────────────────

def get_jobs(owner_id):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT id, type, status, message, input_ref, output_ref,
               model_id, input_image_id, input_vector_id, input_params, summary,
               started_at, finished_at, created_at
        FROM jobs WHERE owner_id = %s AND deleted_at IS NULL
        ORDER BY created_at DESC
    """, (owner_id,))
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return [dict(r) for r in rows]

def insert_job(owner_id, job_type, input_ref):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO jobs (owner_id, type, status, input_ref)
        VALUES (%s, %s, 'queued', %s)
        RETURNING id
    """, (owner_id, job_type, psycopg2.extras.Json(input_ref)))
    row = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    return row['id']

_email_nullable_ensured = False

def ensure_email_nullable():
    """users.email is UNIQUE but was also NOT NULL — a user with no email
    yet has nothing valid to store: '' collides with any other empty-email
    row under the UNIQUE constraint, so NULL (exempt from UNIQUE) is the
    only option. Idempotent — DROP NOT NULL on an already-nullable column
    is a no-op, not an error. Mirrors the same fix in webhooks.py, which
    has its own separate DB connection."""
    global _email_nullable_ensured
    if _email_nullable_ensured:
        return
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("ALTER TABLE users ALTER COLUMN email DROP NOT NULL")
    conn.commit()
    cur.close()
    conn.close()
    _email_nullable_ensured = True


_derived_size_columns_ensured = False

def ensure_derived_size_columns():
    """cog_filesize/thumbnail_filesize/display_cog_filesize — same columns
    workers/raster/ingest_job.py populates at ingest time; storage-usage
    queries need them to exist regardless of which service runs first."""
    global _derived_size_columns_ensured
    if _derived_size_columns_ensured:
        return
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        ALTER TABLE images
            ADD COLUMN IF NOT EXISTS cog_filesize bigint,
            ADD COLUMN IF NOT EXISTS thumbnail_filesize bigint,
            ADD COLUMN IF NOT EXISTS display_cog_filesize bigint,
            ADD COLUMN IF NOT EXISTS error_message text,
            ADD COLUMN IF NOT EXISTS error_detail text
    """)
    conn.commit()
    cur.close()
    conn.close()
    _derived_size_columns_ensured = True


_jobs_updated_at_ensured = False

def ensure_jobs_updated_at_column():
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


def reconcile_stale_raster_ingest_jobs(threshold_seconds: int = 1800):
    """raster_ingest runs as a one-shot Cloud Run Job, not a shared service,
    so there's no natural "next job starts, sweep the last one" checkpoint
    inside the job itself the way ml-worker/raster-worker have — this runs
    from the ingest-trigger endpoint instead, the one place called every
    time a new ingest is about to start. Reconciles against the correlated
    image row when possible: the ingest can finish the image successfully
    and still get OOM-killed before writing its own final "done" (SIGKILL
    leaves no room for cleanup code to run), so a stale "running" job isn't
    necessarily a failed one."""
    ensure_jobs_updated_at_column()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT id, input_ref->>'image_id' AS image_id
        FROM jobs
        WHERE type = 'raster_ingest' AND status = 'running'
          AND COALESCE(updated_at, started_at, created_at) < now() - (%s || ' seconds')::interval
    """, (threshold_seconds,))
    stale = cur.fetchall()
    for row in stale:
        image_status = None
        if row["image_id"]:
            cur.execute("SELECT status FROM images WHERE id = %s", (row["image_id"],))
            img = cur.fetchone()
            image_status = img["status"] if img else None
        if image_status == "ready":
            cur.execute("""
                UPDATE jobs SET status='done', message=%s, finished_at=now(), updated_at=now()
                WHERE id=%s
            """, ("Ingest complete (recovered — image finished but the job record never closed out)", row["id"]))
        else:
            msg = (f"Process stopped automatically after {threshold_seconds // 60} minutes "
                   f"with no progress update — likely a worker crash or restart. Try uploading again.")
            cur.execute("""
                UPDATE jobs SET status='failed', message=%s, finished_at=now(), updated_at=now()
                WHERE id=%s
            """, (msg, row["id"]))
            if row["image_id"]:
                cur.execute("UPDATE images SET status='failed' WHERE id=%s AND status != 'ready'", (row["image_id"],))
    conn.commit()
    cur.close()
    conn.close()


def insert_job_ml(owner_id: str, model_id: str, image_id: str, vector_id: str | None, params: dict):
    conn = get_conn()
    cur = conn.cursor()
    job_id = str(uuid.uuid4())
    cur.execute("""
        INSERT INTO jobs (id, owner_id, type, status, model_id, input_image_id, input_vector_id, input_params)
        VALUES (%s, %s, 'ml_inference', 'queued', %s, %s, %s, %s)
        RETURNING id
    """, (job_id, owner_id, model_id, image_id, vector_id, json.dumps(params or {})))
    conn.commit()
    cur.close()
    conn.close()
    return job_id

def get_job_outputs(job_id: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM job_outputs WHERE job_id = %s ORDER BY created_at", (job_id,))
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return [dict(r) for r in rows]

def get_job_output_owned(output_id: str, owner_id):
    """Fetches a job_output row, but only if it belongs to a job owned by
    owner_id — job_outputs has no owner_id of its own, ownership flows
    through job_outputs.job_id -> jobs.owner_id. Used to permission-check
    the vector-tile endpoint the same way /vectors/{id}/tiles does for
    user-uploaded vectors."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT jo.id, jo.job_id, jo.layer_type, jo.gcs_path, jo.output_type
        FROM job_outputs jo
        JOIN jobs j ON j.id = jo.job_id
        WHERE jo.id = %s AND j.owner_id = %s
    """, (output_id, owner_id))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return dict(row) if row else None

# ── Models ───────────────────────────────────────────────────────────────────

def get_model_by_id(model_id: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM models WHERE id = %s AND is_active = true", (model_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return dict(row) if row else None

def get_models_for_user(user_id: str):
    """Returns models the user has permission to run."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT m.*
        FROM models m
        JOIN user_model_permissions p ON p.model_id = m.id
        WHERE p.user_id = %s AND m.is_active = true
        ORDER BY m.created_at
    """, (user_id,))
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return [dict(r) for r in rows]

def get_model_artifacts(model_id: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT * FROM model_artifacts WHERE model_id = %s ORDER BY artifact_key
    """, (model_id,))
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return [dict(r) for r in rows]

def check_model_permission(user_id: str, model_id: str) -> bool:
    """Check if user has permission to run a model (uses user_id uuid, not clerk_id)."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT 1 FROM user_model_permissions WHERE user_id = %s AND model_id = %s",
        (user_id, model_id)
    )
    exists = cur.fetchone() is not None
    cur.close()
    conn.close()
    return exists

# ── Superadmin — Users ───────────────────────────────────────────────────────

def superadmin_list_users():
    """Each row is still one user, but the usage numbers (storage/counts/
    has_paid_model) are rolled up across the whole account — teammates share
    one quota/tier even though each keeps their own images/vectors/jobs."""
    ensure_derived_size_columns()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT
            u.id, u.clerk_id, u.email, u.username, u.is_superadmin, u.created_at,
            u.account_id, u.org_role,
            a.plan, a.plan_expires_at, a.name AS team_name,
            (SELECT COUNT(*) FROM images  i JOIN users u2 ON u2.id = i.owner_id WHERE u2.account_id = u.account_id) AS image_count,
            (SELECT COUNT(*) FROM vectors v JOIN users u2 ON u2.id = v.owner_id WHERE u2.account_id = u.account_id) AS vector_count,
            (SELECT COUNT(*) FROM jobs    j JOIN users u2 ON u2.id = j.owner_id WHERE u2.account_id = u.account_id) AS job_count,
            (
                (SELECT COALESCE(SUM(i.filesize), 0)
                        + COALESCE(SUM(i.cog_filesize), 0)
                        + COALESCE(SUM(i.thumbnail_filesize), 0)
                        + COALESCE(SUM(i.display_cog_filesize), 0)
                 FROM images  i JOIN users u2 ON u2.id = i.owner_id WHERE u2.account_id = u.account_id) +
                (SELECT COALESCE(SUM(v.filesize), 0) FROM vectors v JOIN users u2 ON u2.id = v.owner_id WHERE u2.account_id = u.account_id) +
                (SELECT COALESCE(SUM(jo.file_size_bytes), 0) FROM job_outputs jo JOIN jobs j ON j.id = jo.job_id JOIN users u2 ON u2.id = j.owner_id WHERE u2.account_id = u.account_id)
            ) AS storage_bytes,
            EXISTS (
                SELECT 1 FROM user_model_permissions p
                JOIN models m ON m.id = p.model_id
                JOIN users u3 ON u3.id = p.user_id
                WHERE u3.account_id = u.account_id AND m.is_free = false
            ) AS has_paid_model
        FROM users u
        JOIN accounts a ON a.id = u.account_id
        ORDER BY u.created_at DESC
    """)
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return [dict(r) for r in rows]


def get_tier_limits():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT tier, storage_limit_gb, weekly_job_limit FROM tier_limits ORDER BY tier")
    rows = [dict(r) for r in cur.fetchall()]
    cur.close(); conn.close()
    return rows


def set_tier_limit(tier: str, storage_limit_gb, weekly_job_limit):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        UPDATE tier_limits SET storage_limit_gb = %s, weekly_job_limit = %s, updated_at = now()
        WHERE tier = %s
        RETURNING tier
    """, (storage_limit_gb, weekly_job_limit, tier))
    row = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    return row is not None


def superadmin_set_plan(clerk_id: str, plan: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        UPDATE accounts SET plan = %s
        WHERE id = (SELECT account_id FROM users WHERE clerk_id = %s)
        RETURNING id
    """, (plan, clerk_id))
    row = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    return row is not None


def superadmin_set_account_limits(clerk_id: str, storage_limit_gb, weekly_job_limit):
    """Per-account overrides — null means 'fall back to the tier default'."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        UPDATE accounts SET storage_limit_gb_override = %s, weekly_job_limit_override = %s
        WHERE id = (SELECT account_id FROM users WHERE clerk_id = %s)
        RETURNING id
    """, (storage_limit_gb, weekly_job_limit, clerk_id))
    row = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    return row is not None

def superadmin_set_account_features(clerk_id: str, teams_enabled, aliases_enabled):
    """Per-account overrides for the Teams and Share-account (email alias)
    features — null means 'fall back to the plan default' (enabled for
    pro/custom, disabled for basic). Mainly for custom accounts, where the
    feature set is negotiated per client rather than fixed by tier."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        UPDATE accounts SET teams_enabled = %s, aliases_enabled = %s
        WHERE id = (SELECT account_id FROM users WHERE clerk_id = %s)
        RETURNING id
    """, (teams_enabled, aliases_enabled, clerk_id))
    row = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    return row is not None

def superadmin_set_plan_expiration(clerk_id: str, plan_expires_at):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        UPDATE accounts SET plan_expires_at = %s
        WHERE id = (SELECT account_id FROM users WHERE clerk_id = %s)
        RETURNING id
    """, (plan_expires_at, clerk_id))
    row = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    return row is not None

def superadmin_get_user_detail(clerk_id: str):
    conn = get_conn()
    cur = conn.cursor()

    cur.execute("""
        SELECT u.*, a.plan AS account_plan, a.plan_expires_at, a.name AS team_name,
               a.storage_limit_gb_override, a.weekly_job_limit_override,
               a.teams_enabled AS teams_enabled_override, a.aliases_enabled AS aliases_enabled_override
        FROM users u JOIN accounts a ON a.id = u.account_id
        WHERE u.clerk_id = %s
    """, (clerk_id,))
    user = cur.fetchone()
    if not user:
        cur.close(); conn.close()
        return None
    user = dict(user)
    user["is_organization"] = user["team_name"] is not None

    cur.execute("SELECT storage_limit_gb, weekly_job_limit FROM tier_limits WHERE tier = %s", (user["account_plan"],))
    tier_default = cur.fetchone() or {"storage_limit_gb": None, "weekly_job_limit": None}
    user["tier_storage_limit_gb"] = tier_default["storage_limit_gb"]
    user["tier_weekly_job_limit"] = tier_default["weekly_job_limit"]
    plan_default_features = user["account_plan"] != "basic"
    user["teams_enabled"]   = user["teams_enabled_override"]   if user["teams_enabled_override"]   is not None else plan_default_features
    user["aliases_enabled"] = user["aliases_enabled_override"] if user["aliases_enabled_override"] is not None else plan_default_features

    owner_id = user['id']
    account_id = user['account_id']

    # This user's own activity (unaffected by teammates)
    cur.execute("""
        SELECT
            (SELECT COUNT(*) FROM images  i WHERE i.owner_id = %(uid)s) AS image_count,
            (SELECT COUNT(*) FROM vectors v WHERE v.owner_id = %(uid)s) AS vector_count,
            (SELECT COUNT(*) FROM jobs    j WHERE j.owner_id = %(uid)s) AS job_count,
            (SELECT COUNT(*) FROM jobs j WHERE j.owner_id = %(uid)s AND j.status = 'done')    AS jobs_done,
            (SELECT COUNT(*) FROM jobs j WHERE j.owner_id = %(uid)s AND j.status = 'failed')  AS jobs_failed,
            (SELECT COUNT(*) FROM jobs j WHERE j.owner_id = %(uid)s AND j.status = 'running') AS jobs_running,
            (
                (SELECT COALESCE(SUM(i.filesize), 0) FROM images  i WHERE i.owner_id = %(uid)s) +
                (SELECT COALESCE(SUM(v.filesize), 0) FROM vectors v WHERE v.owner_id = %(uid)s) +
                (SELECT COALESCE(SUM(jo.file_size_bytes), 0) FROM job_outputs jo JOIN jobs j ON j.id = jo.job_id WHERE j.owner_id = %(uid)s)
            ) AS storage_bytes
    """, {"uid": owner_id})
    user['stats'] = dict(cur.fetchone())

    # Rolled up across the whole account (shared quota) — what actually
    # counts against the account's plan limit.
    cur.execute("""
        SELECT
            (SELECT COUNT(*) FROM images  i JOIN users u2 ON u2.id = i.owner_id WHERE u2.account_id = %(aid)s) AS image_count,
            (SELECT COUNT(*) FROM jobs    j JOIN users u2 ON u2.id = j.owner_id WHERE u2.account_id = %(aid)s) AS job_count,
            (
                (SELECT COALESCE(SUM(i.filesize), 0) FROM images  i JOIN users u2 ON u2.id = i.owner_id WHERE u2.account_id = %(aid)s) +
                (SELECT COALESCE(SUM(v.filesize), 0) FROM vectors v JOIN users u2 ON u2.id = v.owner_id WHERE u2.account_id = %(aid)s) +
                (SELECT COALESCE(SUM(jo.file_size_bytes), 0) FROM job_outputs jo JOIN jobs j ON j.id = jo.job_id JOIN users u2 ON u2.id = j.owner_id WHERE u2.account_id = %(aid)s)
            ) AS storage_bytes
    """, {"aid": account_id})
    user['account_stats'] = dict(cur.fetchone())

    # Teammates sharing this account (invited users, or the admin if this is one)
    cur.execute("""
        SELECT id, clerk_id, email, username, org_role
        FROM users WHERE account_id = %s AND id != %s
        ORDER BY created_at
    """, (account_id, owner_id))
    user['teammates'] = [dict(r) for r in cur.fetchall()]

    # Recent jobs
    cur.execute("""
        SELECT j.id, j.type, j.status, j.message, j.created_at, j.finished_at,
               m.name AS model_name
        FROM jobs j
        LEFT JOIN models m ON m.id = j.model_id
        WHERE j.owner_id = %s
        ORDER BY j.created_at DESC
        LIMIT 10
    """, (owner_id,))
    user['recent_jobs'] = [dict(r) for r in cur.fetchall()]

    # Assigned models
    cur.execute("""
        SELECT m.id, m.name, m.slug, m.pipeline_type, m.is_active, m.is_free,
               p.granted_at, p.granted_by, p.config_override, p.max_runs_month
        FROM models m
        JOIN user_model_permissions p ON p.model_id = m.id
        WHERE p.user_id = %s
        ORDER BY p.granted_at DESC
    """, (owner_id,))
    user['models'] = [dict(r) for r in cur.fetchall()]

    cur.close(); conn.close()
    return user

# ── Superadmin — Models ──────────────────────────────────────────────────────

def superadmin_list_models():
    ensure_is_public_column()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT
            m.*,
            COUNT(DISTINCT p.user_id)  AS user_count,
            COUNT(DISTINCT j.id)       AS job_count,
            COUNT(DISTINCT a.id)       AS artifact_count
        FROM models m
        LEFT JOIN user_model_permissions p ON p.model_id = m.id
        LEFT JOIN jobs j   ON j.model_id = m.id
        LEFT JOIN model_artifacts a ON a.model_id = m.id
        GROUP BY m.id
        ORDER BY m.created_at DESC
    """)
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return [dict(r) for r in rows]

# No migration system in this repo — schema changes are applied lazily,
# inline, the same way upgrade_requests's own CREATE TABLE IF NOT EXISTS
# works elsewhere in this file. Guarded by an in-memory flag so it only
# actually hits the DB once per process, not once per request.
_is_public_column_ensured = False

def ensure_is_public_column():
    global _is_public_column_ensured
    if _is_public_column_ensured:
        return
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("ALTER TABLE models ADD COLUMN IF NOT EXISTS is_public boolean NOT NULL DEFAULT true")
    conn.commit()
    cur.close()
    conn.close()
    _is_public_column_ensured = True

def superadmin_create_model(data: dict):
    conn = get_conn()
    cur = conn.cursor()
    model_id = str(uuid.uuid4())
    cur.execute("""
        INSERT INTO models (
            id, name, type, slug, description, pipeline_type, worker_type,
            version, is_active, active, inference_config, phase2_config, output_types
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING *
    """, (
        model_id,
        data['name'],
        data.get('type', 'ml'),
        data['slug'],
        data.get('description', ''),
        data['pipeline_type'],
        data.get('worker_type', 'ml'),
        data.get('version', '1.0'),
        True,
        True,
        json.dumps(data.get('inference_config') or {}),
        json.dumps(data.get('phase2_config') or {}),
        json.dumps(data.get('output_types') or []),
    ))
    row = dict(cur.fetchone())
    conn.commit()
    cur.close()
    conn.close()
    return row

def superadmin_update_model(model_id: str, data: dict):
    ensure_is_public_column()
    conn = get_conn()
    cur = conn.cursor()
    fields = []
    values = []
    allowed = ['name', 'description', 'version', 'pipeline_type',
               'inference_config', 'phase2_config', 'output_types',
               'required_vector_input', 'required_gsd_cm', 'min_bands', 'requires_second_image',
               'image_type_note', 'is_active', 'active', 'product_card',
               'is_free', 'is_public']
    for key in allowed:
        if key in data:
            fields.append(f"{key} = %s")
            val = data[key]
            if key in ('inference_config', 'phase2_config', 'output_types', 'required_vector_input', 'product_card') and isinstance(val, (dict, list)):
                val = json.dumps(val)
            values.append(val)
    if not fields:
        cur.close(); conn.close()
        return None
    values.append(model_id)
    cur.execute(f"UPDATE models SET {', '.join(fields)} WHERE id = %s RETURNING *", values)
    row = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    return dict(row) if row else None

def superadmin_deactivate_model(model_id: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE models SET is_active = false, active = false WHERE id = %s RETURNING id",
        (model_id,)
    )
    row = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    return row is not None

# ── Superadmin — Artifacts ───────────────────────────────────────────────────

def superadmin_upsert_artifact(model_id: str, artifact_key: str, gcs_path: str,
                                file_size: int, checksum: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO model_artifacts (model_id, artifact_key, gcs_path, file_size_bytes, checksum)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (model_id, artifact_key)
        DO UPDATE SET
            gcs_path        = EXCLUDED.gcs_path,
            file_size_bytes = EXCLUDED.file_size_bytes,
            checksum        = EXCLUDED.checksum,
            uploaded_at     = now()
        RETURNING *
    """, (model_id, artifact_key, gcs_path, file_size, checksum))
    row = dict(cur.fetchone())
    conn.commit()
    cur.close()
    conn.close()
    return row

# ── Superadmin — Permissions ─────────────────────────────────────────────────

def superadmin_grant_model(user_id: str, model_id: str, granted_by_clerk_id: str,
                            config_override: dict = None, max_runs_month: int = None):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO user_model_permissions
            (user_id, model_id, granted_by, config_override, max_runs_month)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (user_id, model_id) DO UPDATE SET
            granted_by      = EXCLUDED.granted_by,
            granted_at      = now(),
            config_override = COALESCE(EXCLUDED.config_override, user_model_permissions.config_override),
            max_runs_month  = COALESCE(EXCLUDED.max_runs_month,  user_model_permissions.max_runs_month)
    """, (user_id, model_id, granted_by_clerk_id,
          json.dumps(config_override) if config_override else None,
          max_runs_month))
    conn.commit()
    cur.close()
    conn.close()

def superadmin_revoke_model(user_id: str, model_id: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "DELETE FROM user_model_permissions WHERE user_id = %s AND model_id = %s",
        (user_id, model_id)
    )
    deleted = cur.rowcount > 0
    conn.commit()
    cur.close()
    conn.close()
    return deleted

# ── Superadmin — Stats ───────────────────────────────────────────────────────

def superadmin_global_stats():
    conn = get_conn()
    cur = conn.cursor()

    cur.execute("SELECT COUNT(*) AS n FROM users")
    total_users = cur.fetchone()['n']

    cur.execute("""
        SELECT
            COUNT(*) AS total,
            COUNT(*) FILTER (WHERE status = 'queued')  AS queued,
            COUNT(*) FILTER (WHERE status = 'running') AS running,
            COUNT(*) FILTER (WHERE status = 'done')    AS done,
            COUNT(*) FILTER (WHERE status = 'failed')  AS failed
        FROM jobs
    """)
    jobs = dict(cur.fetchone())

    cur.execute("SELECT COALESCE(SUM(filesize), 0) AS n FROM images")
    storage_bytes = cur.fetchone()['n']

    # Jobs per model (last 30 days)
    cur.execute("""
        SELECT m.name, m.slug, COUNT(j.id) AS job_count
        FROM jobs j
        JOIN models m ON m.id = j.model_id
        WHERE j.created_at > now() - interval '30 days'
        GROUP BY m.id
        ORDER BY job_count DESC
    """)
    jobs_by_model = [dict(r) for r in cur.fetchall()]

    # Recent failures
    cur.execute("""
        SELECT j.id, j.status, j.message, j.created_at,
               u.email, m.name AS model_name
        FROM jobs j
        JOIN users u ON u.id = j.owner_id
        LEFT JOIN models m ON m.id = j.model_id
        WHERE j.status = 'failed'
          AND j.created_at > now() - interval '24 hours'
        ORDER BY j.created_at DESC
        LIMIT 10
    """)
    recent_failures = [dict(r) for r in cur.fetchall()]

    cur.close()
    conn.close()
    return {
        'total_users':     total_users,
        'jobs':            jobs,
        'storage_bytes':   storage_bytes,
        'jobs_by_model':   jobs_by_model,
        'recent_failures': recent_failures,
    }

def superadmin_list_queue():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT j.id, j.type, j.status, j.created_at, j.started_at,
               u.email, u.clerk_id,
               m.name AS model_name, m.pipeline_type,
               i.filename AS image_filename
        FROM jobs j
        JOIN users u ON u.id = j.owner_id
        LEFT JOIN models m ON m.id = j.model_id
        LEFT JOIN images i ON i.id = j.input_image_id
        WHERE j.status IN ('queued', 'running')
        ORDER BY j.created_at ASC
    """)
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return [dict(r) for r in rows]

def superadmin_cancel_job(job_id: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT input_ref, type, input_image_id, input_vector_id FROM jobs WHERE id = %s", (job_id,))
    job_row = cur.fetchone()
    cur.execute("""
        UPDATE jobs SET status = 'cancelled', message = 'Cancelled by superadmin',
        finished_at = now()
        WHERE id = %s AND status IN ('queued', 'running')
        RETURNING id
    """, (job_id,))
    row = cur.fetchone()
    if row and job_row:
        import json as _j
        input_ref = job_row["input_ref"] or {}
        if isinstance(input_ref, str): input_ref = _j.loads(input_ref)
        # ML jobs store image/vector id directly; ingest/transform jobs use input_ref
        image_id = job_row.get("input_image_id") or input_ref.get("image_id")
        vector_id = job_row.get("input_vector_id") or input_ref.get("vector_id")
        if image_id:
            cur.execute("UPDATE images SET status = 'ready' WHERE id = %s", (image_id,))
        if vector_id:
            cur.execute("UPDATE vectors SET status = 'ready' WHERE id = %s", (vector_id,))
    conn.commit()
    cur.close()
    conn.close()
    return row is not None

def superadmin_delete_image(image_id: str):
    """Returns gcs_path so the caller can also delete from GCS."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT gcs_path FROM images WHERE id = %s", (image_id,))
    row = cur.fetchone()
    if not row:
        cur.close(); conn.close()
        return None
    gcs_path = row['gcs_path']
    cur.execute("DELETE FROM images WHERE id = %s", (image_id,))
    conn.commit()
    cur.close()
    conn.close()
    return gcs_path

def superadmin_delete_job_output(output_id: str):
    """Returns gcs_path so the caller can also delete from GCS."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT gcs_path FROM job_outputs WHERE id = %s", (output_id,))
    row = cur.fetchone()
    if not row:
        cur.close(); conn.close()
        return None
    gcs_path = row['gcs_path']
    cur.execute("DELETE FROM job_outputs WHERE id = %s", (output_id,))
    conn.commit()
    cur.close()
    conn.close()
    return gcs_path


def create_team(clerk_id: str, name: str):
    """Turns the caller's personal account into a named team and makes them
    its admin. No-op-safe: fails if they're already on a named team, or on
    the free (basic) plan — teams are a paid-plan perk."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT u.id, u.account_id, a.name AS team_name, a.plan, a.teams_enabled
        FROM users u JOIN accounts a ON a.id = u.account_id
        WHERE u.clerk_id = %s
    """, (clerk_id,))
    me = cur.fetchone()
    if not me:
        cur.close(); conn.close()
        return False, "User not found"
    if me["team_name"]:
        cur.close(); conn.close()
        return False, "Already part of a team"
    teams_enabled = me["teams_enabled"] if me["teams_enabled"] is not None else me["plan"] != "basic"
    if not teams_enabled:
        cur.close(); conn.close()
        return False, "Teams aren't enabled on your account — contact us to enable it"
    cur.execute("UPDATE accounts SET name = %s WHERE id = %s", (name, me["account_id"]))
    cur.execute("UPDATE users SET org_role = 'admin' WHERE id = %s", (me["id"],))
    conn.commit()
    cur.close(); conn.close()
    return True, None


def rename_team(clerk_id: str, name: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT u.account_id FROM users u WHERE u.clerk_id = %s AND u.org_role = 'admin'
    """, (clerk_id,))
    me = cur.fetchone()
    if not me:
        cur.close(); conn.close()
        return False
    cur.execute("UPDATE accounts SET name = %s WHERE id = %s", (name, me["account_id"]))
    conn.commit()
    cur.close(); conn.close()
    return True


def create_team_invite(clerk_id: str, email: str, token: str, expires_at):
    """Admin-only. Returns (invite_id, team_name) or (None, error_message).
    Each email can only ever be tied to one account at a time — reject if
    it already has a pending invite anywhere (can't be invited by more than
    one person), or if it belongs to a user who's already part of a team."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT u.id, u.account_id, a.name AS team_name
        FROM users u JOIN accounts a ON a.id = u.account_id
        WHERE u.clerk_id = %s AND u.org_role = 'admin'
    """, (clerk_id,))
    me = cur.fetchone()
    if not me:
        cur.close(); conn.close()
        return None, "Only a team admin can invite"

    email_norm = email.strip().lower()
    cur.execute("SELECT id FROM team_invites WHERE lower(email) = %s AND status = 'pending'", (email_norm,))
    if cur.fetchone():
        cur.close(); conn.close()
        return None, "This email already has a pending invite"

    cur.execute("SELECT org_role FROM users WHERE lower(email) = %s", (email_norm,))
    existing = cur.fetchone()
    if existing and existing["org_role"] is not None:
        cur.close(); conn.close()
        return None, "This person is already part of a team"

    cur.execute("""
        INSERT INTO team_invites (account_id, email, invited_by, token, expires_at)
        VALUES (%s, %s, %s, %s, %s)
        RETURNING id
    """, (me["account_id"], email, me["id"], token, expires_at))
    invite_id = cur.fetchone()["id"]
    conn.commit()
    cur.close(); conn.close()
    return {"invite_id": str(invite_id), "team_name": me["team_name"]}, None


def get_team_invite(token: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT ti.id, ti.email, ti.status, ti.expires_at, ti.account_id, a.name AS team_name
        FROM team_invites ti JOIN accounts a ON a.id = ti.account_id
        WHERE ti.token = %s
    """, (token,))
    row = cur.fetchone()
    cur.close(); conn.close()
    return dict(row) if row else None


def accept_team_invite(clerk_id: str, token: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, account_id, email, status, expires_at FROM team_invites WHERE token = %s", (token,))
    invite = cur.fetchone()
    if not invite:
        cur.close(); conn.close()
        return False, "Invite not found"
    if invite["status"] != "pending":
        cur.close(); conn.close()
        return False, "This invite is no longer valid"
    import datetime
    if invite["expires_at"] < datetime.datetime.now(datetime.timezone.utc):
        cur.close(); conn.close()
        return False, "This invite has expired"
    cur.execute("""
        SELECT u.id, u.email, a.name AS team_name
        FROM users u JOIN accounts a ON a.id = u.account_id
        WHERE u.clerk_id = %s
    """, (clerk_id,))
    me = cur.fetchone()
    if not me:
        cur.close(); conn.close()
        return False, "User not found"
    if me["team_name"]:
        cur.close(); conn.close()
        return False, "You're already part of a team — leave it first to accept a different invite"
    if me["email"].strip().lower() != invite["email"].strip().lower():
        cur.close(); conn.close()
        return False, "This invite was sent to a different email address — sign in with that address to accept it"
    cur.execute(
        "UPDATE users SET account_id = %s, org_role = 'member' WHERE id = %s",
        (invite["account_id"], me["id"]),
    )
    # Members only get the models their team admin explicitly grants them —
    # wipe whatever they'd accumulated on their own (free-model auto-grant
    # at signup, self-service catalog activations, approved upgrade
    # requests) so joining a team doesn't smuggle in unreviewed access.
    cur.execute("DELETE FROM user_model_permissions WHERE user_id = %s", (me["id"],))
    cur.execute("UPDATE team_invites SET status = 'accepted' WHERE id = %s", (invite["id"],))
    conn.commit()
    cur.close(); conn.close()
    return True, None


def revoke_team_invite(clerk_id: str, invite_id: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        DELETE FROM team_invites ti USING users u
        WHERE ti.id = %s AND ti.account_id = u.account_id
          AND u.clerk_id = %s AND u.org_role = 'admin'
    """, (invite_id, clerk_id))
    ok = cur.rowcount > 0
    conn.commit()
    cur.close(); conn.close()
    return ok


def remove_teammate(admin_clerk_id: str, teammate_clerk_id: str):
    """Admin-only. Removes a teammate and gives them back a personal account."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT account_id, org_role FROM users WHERE clerk_id = %s", (admin_clerk_id,))
    admin = cur.fetchone()
    if not admin or admin["org_role"] != "admin":
        cur.close(); conn.close()
        return False, "Only a team admin can remove members"
    cur.execute("SELECT id, account_id FROM users WHERE clerk_id = %s", (teammate_clerk_id,))
    teammate = cur.fetchone()
    if not teammate or teammate["account_id"] != admin["account_id"]:
        cur.close(); conn.close()
        return False, "That user isn't on your team"
    cur.execute("INSERT INTO accounts DEFAULT VALUES RETURNING id")
    new_account_id = cur.fetchone()["id"]
    cur.execute(
        "UPDATE users SET account_id = %s, org_role = NULL WHERE id = %s",
        (new_account_id, teammate["id"]),
    )
    conn.commit()
    cur.close(); conn.close()
    return True, None


def leave_team(clerk_id: str):
    """Self-service — a non-admin member leaves their team and gets a fresh
    personal account back (defaults to the free/basic plan, same as
    remove_teammate). Admins can't leave this way since it would strand the
    team with no admin; they'd need to hand off admin or delete the team."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT u.id, u.org_role, a.name AS team_name
        FROM users u JOIN accounts a ON a.id = u.account_id
        WHERE u.clerk_id = %s
    """, (clerk_id,))
    me = cur.fetchone()
    if not me or not me["team_name"]:
        cur.close(); conn.close()
        return False, "You're not part of a team"
    if me["org_role"] == "admin":
        cur.close(); conn.close()
        return False, "Team admins can't leave — remove the team or hand off admin to another member first"
    cur.execute("INSERT INTO accounts DEFAULT VALUES RETURNING id")
    new_account_id = cur.fetchone()["id"]
    cur.execute(
        "UPDATE users SET account_id = %s, org_role = NULL WHERE id = %s",
        (new_account_id, me["id"]),
    )
    conn.commit()
    cur.close(); conn.close()
    return True, None


def get_account_info(clerk_id: str):
    """Self-service view of the caller's own account: who's on it, what plan,
    and (if the caller is org:admin) what models they can hand out."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT u.id, u.account_id, u.org_role, a.plan, a.plan_expires_at, a.name AS team_name,
               a.storage_limit_gb_override, a.weekly_job_limit_override,
               a.teams_enabled, a.aliases_enabled
        FROM users u JOIN accounts a ON a.id = u.account_id
        WHERE u.clerk_id = %s
    """, (clerk_id,))
    me = cur.fetchone()
    if not me:
        cur.close(); conn.close()
        return None
    me = dict(me)

    cur.execute("SELECT storage_limit_gb, weekly_job_limit FROM tier_limits WHERE tier = %s", (me["plan"],))
    tier_default = cur.fetchone() or {"storage_limit_gb": None, "weekly_job_limit": None}
    storage_limit_gb = me["storage_limit_gb_override"] if me["storage_limit_gb_override"] is not None else tier_default["storage_limit_gb"]
    weekly_job_limit = me["weekly_job_limit_override"] if me["weekly_job_limit_override"] is not None else tier_default["weekly_job_limit"]
    # Default: enabled for pro/custom, disabled for basic — overridable per
    # account (mainly for custom accounts, where the feature set is
    # negotiated per client).
    plan_default_features = me["plan"] != "basic"
    teams_enabled   = me["teams_enabled"]   if me["teams_enabled"]   is not None else plan_default_features
    aliases_enabled = me["aliases_enabled"] if me["aliases_enabled"] is not None else plan_default_features

    cur.execute("""
        SELECT clerk_id, email, username, org_role
        FROM users WHERE account_id = %s AND id != %s
        ORDER BY created_at
    """, (me["account_id"], me["id"]))
    teammates = [dict(r) for r in cur.fetchall()]

    # The account's own models (what an admin can hand out to teammates) —
    # union of every model granted to any current admin on the account.
    cur.execute("""
        SELECT DISTINCT m.id, m.name, m.pipeline_type
        FROM user_model_permissions p
        JOIN models m ON m.id = p.model_id
        JOIN users u2 ON u2.id = p.user_id
        WHERE u2.account_id = %s AND u2.org_role = 'admin' AND m.is_active = true
    """, (me["account_id"],))
    account_models = [dict(r) for r in cur.fetchall()]

    # Per-teammate model access, so the UI can show checkboxes
    cur.execute("""
        SELECT u2.clerk_id, p.model_id
        FROM user_model_permissions p
        JOIN users u2 ON u2.id = p.user_id
        WHERE u2.account_id = %s AND u2.id != %s
    """, (me["account_id"], me["id"]))
    teammate_models: dict = {}
    for r in cur.fetchall():
        teammate_models.setdefault(r["clerk_id"], []).append(str(r["model_id"]))

    # Account-wide usage — what actually counts against the plan's limits
    cur.execute("""
        SELECT
            (
                (SELECT COALESCE(SUM(i.filesize), 0)
                        + COALESCE(SUM(i.cog_filesize), 0)
                        + COALESCE(SUM(i.thumbnail_filesize), 0)
                        + COALESCE(SUM(i.display_cog_filesize), 0)
                 FROM images  i JOIN users u2 ON u2.id = i.owner_id WHERE u2.account_id = %(aid)s) +
                (SELECT COALESCE(SUM(v.filesize), 0) FROM vectors v JOIN users u2 ON u2.id = v.owner_id WHERE u2.account_id = %(aid)s) +
                (SELECT COALESCE(SUM(jo.file_size_bytes), 0) FROM job_outputs jo JOIN jobs j ON j.id = jo.job_id JOIN users u2 ON u2.id = j.owner_id WHERE u2.account_id = %(aid)s)
            ) AS storage_bytes,
            (SELECT COUNT(*) FROM jobs j JOIN users u2 ON u2.id = j.owner_id
             WHERE u2.account_id = %(aid)s AND j.created_at > now() - interval '7 days') AS jobs_this_week
    """, {"aid": me["account_id"]})
    usage = dict(cur.fetchone())

    pending_invites = []
    if me["org_role"] == "admin":
        cur.execute("""
            SELECT id, email, created_at, expires_at
            FROM team_invites WHERE account_id = %s AND status = 'pending'
            ORDER BY created_at DESC
        """, (me["account_id"],))
        pending_invites = [dict(r) for r in cur.fetchall()]
        for inv in pending_invites:
            inv["created_at"] = inv["created_at"].isoformat()
            inv["expires_at"] = inv["expires_at"].isoformat()

    cur.close(); conn.close()
    return {
        "org_role": me["org_role"],
        "account_plan": me["plan"],
        "plan_expires_at": me["plan_expires_at"].isoformat() if me["plan_expires_at"] else None,
        "is_organization": me["team_name"] is not None,
        "team_name": me["team_name"],
        "storage_limit_gb": storage_limit_gb,
        "weekly_job_limit": weekly_job_limit,
        "has_custom_limits": me["storage_limit_gb_override"] is not None or me["weekly_job_limit_override"] is not None,
        "teams_enabled": teams_enabled,
        "aliases_enabled": aliases_enabled,
        "storage_bytes": usage["storage_bytes"],
        "jobs_this_week": usage["jobs_this_week"],
        "teammates": teammates,
        "account_models": account_models,
        "teammate_models": teammate_models,
        "pending_invites": pending_invites,
    }


def admin_grant_model_to_teammate(admin_clerk_id: str, teammate_clerk_id: str, model_id: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, account_id, org_role FROM users WHERE clerk_id = %s", (admin_clerk_id,))
    admin = cur.fetchone()
    if not admin or admin["org_role"] != "admin":
        cur.close(); conn.close()
        return False, "Only an account admin can grant model access"

    cur.execute("SELECT id, account_id FROM users WHERE clerk_id = %s", (teammate_clerk_id,))
    teammate = cur.fetchone()
    if not teammate or teammate["account_id"] != admin["account_id"]:
        cur.close(); conn.close()
        return False, "That user isn't on your account"

    cur.execute(
        "SELECT 1 FROM user_model_permissions WHERE user_id = %s AND model_id = %s",
        (admin["id"], model_id),
    )
    if not cur.fetchone():
        cur.close(); conn.close()
        return False, "You don't have access to that model yourself"

    cur.execute("""
        INSERT INTO user_model_permissions (user_id, model_id, granted_by)
        VALUES (%s, %s, %s)
        ON CONFLICT (user_id, model_id) DO NOTHING
    """, (teammate["id"], model_id, admin_clerk_id))
    conn.commit(); cur.close(); conn.close()
    return True, None


def admin_revoke_model_from_teammate(admin_clerk_id: str, teammate_clerk_id: str, model_id: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT account_id, org_role FROM users WHERE clerk_id = %s", (admin_clerk_id,))
    admin = cur.fetchone()
    if not admin or admin["org_role"] != "admin":
        cur.close(); conn.close()
        return False, "Only an account admin can revoke model access"

    cur.execute("SELECT id, account_id FROM users WHERE clerk_id = %s", (teammate_clerk_id,))
    teammate = cur.fetchone()
    if not teammate or teammate["account_id"] != admin["account_id"]:
        cur.close(); conn.close()
        return False, "That user isn't on your account"

    cur.execute(
        "DELETE FROM user_model_permissions WHERE user_id = %s AND model_id = %s",
        (teammate["id"], model_id),
    )
    conn.commit(); cur.close(); conn.close()
    return True, None


def delete_job(job_id: str, owner_id: str) -> list:
    """Deletes a job's outputs (DB rows + returns gcs_paths for GCS cleanup)
    and hides it from the owner. The job row itself is soft-deleted, not
    dropped — it must still count against the account's weekly job quota,
    otherwise a user could run a job, delete it, and repeat indefinitely to
    bypass their tier's processing limit."""
    conn = get_conn()
    cur  = conn.cursor()
    cur.execute("SELECT id FROM jobs WHERE id=%s AND owner_id=%s AND deleted_at IS NULL", (job_id, owner_id))
    if not cur.fetchone():
        cur.close(); conn.close()
        raise ValueError("Job not found or not authorized")
    cur.execute("SELECT gcs_path, layer_type FROM job_outputs WHERE job_id=%s", (job_id,))
    outputs = cur.fetchall()
    paths = [r["gcs_path"] for r in outputs]
    # A vector_tiles output has no GCS file — it lives in its own PostGIS
    # table (job_vectors.grid_<job_id>), which the GCS cleanup below never
    # touches, so it has to be dropped explicitly or it's orphaned forever.
    if any(r["layer_type"] == "vector_tiles" for r in outputs):
        table = f"grid_{job_id.replace('-', '_')}"
        cur.execute(f'DROP TABLE IF EXISTS "job_vectors"."{table}"')
    cur.execute("DELETE FROM job_outputs WHERE job_id=%s", (job_id,))
    cur.execute("UPDATE jobs SET deleted_at = now() WHERE id=%s", (job_id,))
    conn.commit(); cur.close(); conn.close()
    return paths
