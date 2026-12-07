"""
Anotación online (etapa 1) — corrección de puntos de conteo por celda de la
grilla de tiles del modelo, para juntar datos de reentrenamiento.

Etapa 1: solo SUPERADMIN anota, sobre cualquier job de conteo terminado de
cualquier cuenta. Los permisos pasan por AnnotatorContext / can_annotate_job
para poder sumar en la etapa 3 los roles "anotador global" (cualquier cuenta)
y "anotador de cuenta" (solo jobs de su account_id) sin tocar los endpoints.

Esquema (idempotente, mismo estilo que database.py: CREATE ... IF NOT EXISTS
la primera vez que se usa, recordado en memoria por instancia):
  annotation_rounds  — una ronda 'en_curso' por modelo (índice único parcial)
  annotation_cells   — una fila por (ronda, job, ix, iy); image_id es TEXT sin
                       FK para sobrevivir al borrado de la imagen.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field

import database
import annotation_grid as ag

router = APIRouter(prefix="/annotation", tags=["annotation"])

GCS_BUCKET = os.getenv("GCS_BUCKET", "timbermap-data")

# Pipelines de conteo que se pueden anotar. blob_detection_dual (Conteo V2)
# corre 4 pasadas desplazadas; la grilla que se usa es la de la pasada 0.
COUNTING_PIPELINES = {"blob_detection", "blob_detection_dual"}
MAX_GRID_CELLS = 80_000
MAX_POINTS_PER_CELL = 5_000

# ── 1d: sugerencias de celdas a revisar ──
# Una celda se marca si su densidad (conteo / fracción de la celda dentro del
# AOI) se aparta mucho de la MEDIANA de sus 8 vecinas.
FLAG_LOW_RATIO = 0.6           # < 0,6× la mediana de las vecinas → "bajo"
FLAG_HIGH_RATIO = 1.5          # > 1,5× → "alto"
FLAG_MIN_NEIGHBOURS = 4        # vecinas válidas necesarias para opinar
FLAG_MIN_FRACTION = 0.5        # celdas con <50 % dentro del AOI no se juzgan ni sirven de vecinas
FLAG_EMPTY_MIN_NONEMPTY = 5    # "vacía" si tiene 0 y ≥5 vecinas con copas
SUGGESTED_TOP = 20
# Tiles de puntos del modelo: sin tope desde este zoom (celda de 25 m visible);
# por debajo, muestra (la tabla está barajada al escribirla → muestra pareja).
MVT_FULL_FROM_ZOOM = 16
MVT_SAMPLE_LIMIT = {13: 4000, 14: 8000, 15: 15000}
MVT_HARD_CAP = 80_000

ROUND_STATES = ("en_curso", "cerrada", "en_entrenamiento", "entrenada", "archivada")
# "descartada" (etapa 1c): editada pero NO entra en la ronda ni en el export;
# conserva los puntos y se puede reabrir. Solo "lista" cuenta para entrenar.
CELL_STATUSES = ("sin_revisar", "en_edicion", "lista", "descartada")


# ── Esquema ───────────────────────────────────────────────────────────────────

_tables_ensured = False
_tables_lock = threading.Lock()

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS annotation_rounds (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    model_id    uuid NOT NULL,
    number      int  NOT NULL,
    state       text NOT NULL DEFAULT 'en_curso'
                CHECK (state IN ('en_curso','cerrada','en_entrenamiento','entrenada','archivada')),
    created_at  timestamptz NOT NULL DEFAULT now(),
    closed_at   timestamptz,
    closed_by   text,
    UNIQUE (model_id, number)
);
CREATE UNIQUE INDEX IF NOT EXISTS annotation_rounds_one_open_per_model
    ON annotation_rounds (model_id) WHERE state = 'en_curso';

CREATE TABLE IF NOT EXISTS annotation_cells (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    round_id    uuid NOT NULL REFERENCES annotation_rounds(id),
    model_id    uuid NOT NULL,
    job_id      uuid NOT NULL,
    image_id    text,
    image_name  text,
    account_id  uuid,
    ix          int  NOT NULL,
    iy          int  NOT NULL,
    geom        geometry(Polygon, 4326),
    purpose     text NOT NULL DEFAULT 'train' CHECK (purpose IN ('train','control')),
    start_mode  text CHECK (start_mode IN ('modelo','cero')),
    status      text NOT NULL DEFAULT 'sin_revisar'
                CHECK (status IN ('sin_revisar','en_edicion','lista','descartada')),
    points      jsonb,
    prod_count  int,
    n_added     int NOT NULL DEFAULT 0,
    n_deleted   int NOT NULL DEFAULT 0,
    annotator   text,
    version     int NOT NULL DEFAULT 0,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (round_id, job_id, ix, iy)
);
CREATE INDEX IF NOT EXISTS annotation_cells_job_idx   ON annotation_cells (job_id);
CREATE INDEX IF NOT EXISTS annotation_cells_round_idx ON annotation_cells (round_id, status);

-- 1c: total de celdas de la grilla de cada job (se guarda al calcular /grid),
-- para mostrar "listas / total" en la lista de jobs sin recalcular grillas.
CREATE TABLE IF NOT EXISTS annotation_job_grid (
    job_id     uuid PRIMARY KEY,
    n_cells    int NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
-- 1d: conteo del modelo por celda {"ix_iy": n}, calculado una vez por job
ALTER TABLE annotation_job_grid ADD COLUMN IF NOT EXISTS cell_counts jsonb;

-- Etapa 2: entrenamientos manuales de una ronda (el entrenamiento corre en la VM)
CREATE TABLE IF NOT EXISTS round_trainings (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    round_id        uuid NOT NULL REFERENCES annotation_rounds(id),
    state           text NOT NULL DEFAULT 'en_entrenamiento' CHECK (state IN ('en_entrenamiento','entrenada')),
    note            text,
    weights_version text,
    result          text,
    published       boolean NOT NULL DEFAULT false,
    created_by      text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);
-- Etapa 2: muestra recortada por cada celda lista (una por version de la celda)
CREATE TABLE IF NOT EXISTS annotation_samples (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cell_id     uuid NOT NULL REFERENCES annotation_cells(id),
    round_id    uuid NOT NULL REFERENCES annotation_rounds(id),
    cell_version int NOT NULL,
    status      text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','ok','error')),
    gcs_prefix  text,
    error       text,
    attempts    int NOT NULL DEFAULT 0,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (cell_id, cell_version)
);
CREATE INDEX IF NOT EXISTS annotation_samples_round_idx ON annotation_samples (round_id, status);
-- Etapa 2: descargas armadas de una ronda (la ultima por formato)
CREATE TABLE IF NOT EXISTS annotation_exports (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    round_id    uuid NOT NULL REFERENCES annotation_rounds(id),
    format      text NOT NULL CHECK (format IN ('qgis','npy')),
    status      text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','ok','error')),
    gcs_key     text,
    error       text,
    created_by  text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (round_id, format)
);
-- Etapa 2: metricas de la celda (prod vs anotacion), calculadas al marcar lista
ALTER TABLE annotation_cells ADD COLUMN IF NOT EXISTS metrics jsonb;
"""


def ensure_annotation_tables():
    global _tables_ensured
    if _tables_ensured:
        return
    with _tables_lock:
        if _tables_ensured:
            return
        conn = database.get_conn(); cur = conn.cursor()
        try:
            cur.execute(SCHEMA_SQL)
            # Migración 1c (idempotente): tablas creadas en etapa 1 tienen el
            # CHECK de status sin 'descartada' → reemplazarlo solo si falta.
            cur.execute("""
                SELECT pg_get_constraintdef(c.oid) AS def FROM pg_constraint c
                WHERE c.conrelid = 'annotation_cells'::regclass AND c.contype = 'c'
                  AND pg_get_constraintdef(c.oid) LIKE '%%sin_revisar%%'
            """)
            defs = [r["def"] for r in cur.fetchall()]
            if not any("descartada" in d for d in defs):
                cur.execute("""
                    DO $$ DECLARE r record; BEGIN
                      FOR r IN SELECT conname FROM pg_constraint
                               WHERE conrelid = 'annotation_cells'::regclass AND contype = 'c'
                                 AND pg_get_constraintdef(oid) LIKE '%sin_revisar%' LOOP
                        EXECUTE format('ALTER TABLE annotation_cells DROP CONSTRAINT %I', r.conname);
                      END LOOP;
                    END $$;
                    ALTER TABLE annotation_cells ADD CONSTRAINT annotation_cells_status_check
                      CHECK (status IN ('sin_revisar','en_edicion','lista','descartada'));
                """)
            conn.commit()
        finally:
            cur.close(); conn.close()
        _tables_ensured = True


# ── Permisos ──────────────────────────────────────────────────────────────────

@dataclass
class AnnotatorContext:
    clerk_id: str
    account_id: Optional[str]
    is_superadmin: bool
    # Etapa 3: roles = {"global"} | {"account"} — hoy siempre vacío.
    roles: frozenset = frozenset()

    @property
    def can_annotate_anything(self) -> bool:
        return self.is_superadmin or "global" in self.roles


def require_annotator(clerk_id: str = Header(..., alias="x-clerk-id")) -> AnnotatorContext:
    conn = database.get_conn(); cur = conn.cursor()
    cur.execute("SELECT is_superadmin, account_id FROM users WHERE clerk_id = %s", (clerk_id,))
    row = cur.fetchone(); cur.close(); conn.close()
    if not row:
        raise HTTPException(403, "Usuario no encontrado")
    ctx = AnnotatorContext(clerk_id, str(row["account_id"]) if row["account_id"] else None,
                           bool(row["is_superadmin"]))
    # Etapa 1: solo superadmin. Etapa 3: aceptar también ctx.roles no vacío.
    if not ctx.is_superadmin:
        raise HTTPException(403, "Solo superadmin puede anotar (etapa 1)")
    ensure_annotation_tables()
    return ctx


def can_annotate_job(ctx: AnnotatorContext, job: dict) -> bool:
    if ctx.can_annotate_anything:
        return True
    if "account" in ctx.roles:
        return ctx.account_id is not None and str(job.get("account_id")) == ctx.account_id
    return False


# ── Helpers de DB ─────────────────────────────────────────────────────────────

def _load_job(job_id: str) -> dict:
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", job_id or ""):
        raise HTTPException(400, "job_id inválido")
    conn = database.get_conn(); cur = conn.cursor()
    cur.execute("""
        SELECT j.id, j.status, j.model_id, j.input_image_id, j.input_vector_id,
               j.input_params, j.input_ref, j.summary, j.owner_id,
               u.account_id, u.clerk_id AS owner_clerk_id,
               COALESCE(NULLIF(u.email, ''), u.username) AS owner_label,
               m.name AS model_name, m.pipeline_type, m.inference_config, m.required_gsd_cm,
               i.id AS image_id, i.filename AS image_name, i.gcs_path AS image_gcs_path,
               i.bbox_minx, i.bbox_miny, i.bbox_maxx, i.bbox_maxy
        FROM jobs j
        JOIN users u ON u.id = j.owner_id
        LEFT JOIN models m ON m.id = j.model_id
        LEFT JOIN images i ON i.id::text = COALESCE(j.input_image_id::text, j.input_ref->>'image_id')
        WHERE j.id = %s
    """, (job_id,))
    row = cur.fetchone(); cur.close(); conn.close()
    if not row:
        raise HTTPException(404, "Job no encontrado")
    job = dict(row)
    for k in ("input_params", "summary", "inference_config", "input_ref"):
        if isinstance(job.get(k), str):
            try:
                job[k] = json.loads(job[k])
            except Exception:
                job[k] = {}
    return job


def _check_job(ctx: AnnotatorContext, job: dict):
    if not can_annotate_job(ctx, job):
        raise HTTPException(403, "No tenés permiso para anotar este job")
    if job["status"] != "done":
        raise HTTPException(409, "El job todavía no terminó")
    if job.get("pipeline_type") not in COUNTING_PIPELINES:
        raise HTTPException(409, "Solo se pueden anotar jobs de modelos de conteo")


def _get_or_create_open_round(cur, model_id: str) -> dict:
    cur.execute("SELECT * FROM annotation_rounds WHERE model_id = %s AND state = 'en_curso'", (model_id,))
    r = cur.fetchone()
    if r:
        return dict(r)
    cur.execute("""
        INSERT INTO annotation_rounds (model_id, number)
        SELECT %s, COALESCE(MAX(number), 0) + 1 FROM annotation_rounds WHERE model_id = %s
        ON CONFLICT DO NOTHING
        RETURNING *
    """, (model_id, model_id))
    r = cur.fetchone()
    if not r:  # carrera: otra request la creó
        cur.execute("SELECT * FROM annotation_rounds WHERE model_id = %s AND state = 'en_curso'", (model_id,))
        r = cur.fetchone()
    return dict(r)


# ── Operaciones geo vía PostGIS (la API no tiene pyproj/GDAL) ────────────────

class PostgisGeo:
    def __init__(self, cur, aoi_wkt_4326: Optional[str]):
        self.cur = cur
        self.aoi = aoi_wkt_4326

    def transform(self, x, y, f, t):
        self.cur.execute("SELECT ST_X(p) AS x, ST_Y(p) AS y FROM "
                         "(SELECT ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), %s), %s) AS p) s",
                         (x, y, f, t))
        r = self.cur.fetchone()
        return float(r["x"]), float(r["y"])

    def geod_distance_m(self, lon1, lat1, lon2, lat2):
        self.cur.execute("SELECT ST_Distance(ST_MakePoint(%s,%s)::geography, ST_MakePoint(%s,%s)::geography, true) AS d",
                         (lon1, lat1, lon2, lat2))
        return float(self.cur.fetchone()["d"])

    def aoi_bounds(self, epsg):
        # Igual que reproject_vector_to_epsg + fiona bounds: se reproyectan los
        # vértices y se toma el extent.
        if not self.aoi:
            return None
        self.cur.execute("""
            SELECT ST_XMin(g) AS a, ST_YMin(g) AS b, ST_XMax(g) AS c, ST_YMax(g) AS d
            FROM (SELECT ST_Transform(ST_GeomFromText(%s, 4326), %s) AS g) s
        """, (self.aoi, epsg))
        r = self.cur.fetchone()
        return float(r["a"]), float(r["b"]), float(r["c"]), float(r["d"])


def _aoi_wkt(cur, job: dict) -> Optional[str]:
    """AOI del job en WKT EPSG:4326 (unión de todas las features) — inline
    GeoJSON tiene prioridad sobre vector_id, igual que el ml-worker."""
    params = job.get("input_params") or {}
    gj = params.get("aoi_geojson")
    if gj:
        if isinstance(gj, str):
            gj = json.loads(gj)
        if gj.get("type") == "FeatureCollection":
            geoms = [f["geometry"] for f in gj.get("features", []) if f.get("geometry")]
        elif gj.get("type") == "Feature":
            geoms = [gj["geometry"]]
        else:
            geoms = [gj]
        if not geoms:
            return None
        cur.execute("""
            SELECT ST_AsText(ST_UnaryUnion(ST_Collect(ST_SetSRID(ST_GeomFromGeoJSON(g), 4326)))) AS w
            FROM unnest(%s::text[]) g
        """, ([json.dumps(g) for g in geoms],))
        return cur.fetchone()["w"]
    vid = job.get("input_vector_id")
    if vid:
        table = f"vec_{str(vid).replace('-', '_')}"
        try:
            cur.execute(f"""
                SELECT ST_AsText(ST_UnaryUnion(ST_Collect(ST_Transform(geometry, 4326)))) AS w
                FROM "vectors"."{table}" WHERE geometry IS NOT NULL
            """)
            return cur.fetchone()["w"]
        except Exception:
            cur.connection.rollback()
            raise HTTPException(409, "No se encontró la geometría del AOI (vector) de este job")
    return None


def _gcs_range_reader(gcs_path: str):
    from google.cloud import storage
    blob = storage.Client().bucket(GCS_BUCKET).blob(gcs_path)

    def rr(off: int, n: int) -> bytes:
        return blob.download_as_bytes(start=off, end=off + n - 1)
    return rr


_grid_cache: "OrderedDict[str, ag.TileGrid]" = OrderedDict()


def _tile_grid(cur, job: dict, aoi_wkt: Optional[str]) -> ag.TileGrid:
    jid = str(job["id"])
    if jid in _grid_cache:
        _grid_cache.move_to_end(jid)
        return _grid_cache[jid]
    inf = job.get("inference_config") or {}
    tile_size = int(inf.get("tile_size", 250))
    summary = job.get("summary") or {}
    params = job.get("input_params") or {}
    if summary.get("tile_grid"):
        grid = ag.grid_from_summary(summary["tile_grid"], tile_size)
    else:
        if not job.get("image_gcs_path"):
            raise HTTPException(409, "La imagen de entrada de este job ya no existe; no se puede reconstruir la grilla")
        try:
            hdr = ag.read_geotiff_header(_gcs_range_reader(job["image_gcs_path"]))
        except ag.GridUnavailable as e:
            raise HTTPException(409, str(e))
        gsd = params.get("override_gsd_cm") or job.get("required_gsd_cm")
        grid = ag.reconstruct_grid(hdr, float(gsd) if gsd else None, tile_size,
                                   PostgisGeo(cur, aoi_wkt), has_aoi=bool(aoi_wkt))
    _grid_cache[jid] = grid
    while len(_grid_cache) > 64:
        _grid_cache.popitem(last=False)
    return grid


def _cell_env_sql(grid: ag.TileGrid) -> str:
    """Expresión SQL de la celda (ix, iy) en 4326 — usa columnas ix, iy."""
    ts = grid.tile_size
    return (f"ST_Transform(ST_MakeEnvelope("
            f"{grid.origin_x!r} + ix*{ts}*{grid.res_x!r}, {grid.origin_y!r} - (iy+1)*{ts}*{grid.res_y!r}, "
            f"{grid.origin_x!r} + (ix+1)*{ts}*{grid.res_x!r}, {grid.origin_y!r} - iy*{ts}*{grid.res_y!r}, "
            f"{int(grid.epsg)}), 4326)")


def _cell_geom_4326(cur, grid: ag.TileGrid, ix: int, iy: int) -> str:
    cur.execute(f"SELECT ST_AsText({_cell_env_sql(grid)}) AS w FROM (SELECT %s AS ix, %s AS iy) s", (ix, iy))
    return cur.fetchone()["w"]


# ── Puntos de producción ──────────────────────────────────────────────────────

_geojson_cache: "OrderedDict[str, list]" = OrderedDict()


def _prod_points_in_cell(cur, job: dict, cell_wkt: str) -> list[dict]:
    jid = str(job["id"])
    cur.execute("""
        SELECT output_type, gcs_path FROM job_outputs
        WHERE job_id = %s AND output_type IN ('points_tiles', 'geojson')
    """, (jid,))
    outs = {r["output_type"]: r["gcs_path"] for r in cur.fetchall()}
    table = outs.get("points_tiles")
    if table and re.fullmatch(r"[A-Za-z0-9_]+", table):
        try:
            cur.execute(f'SELECT ST_SRID(geometry) AS s FROM "job_vectors"."{table}" LIMIT 1')
            r = cur.fetchone()
            if not r:
                return []
            srid = int(r["s"]) or 4326
            cur.execute(f"""
                SELECT ST_X(g) AS lon, ST_Y(g) AS lat FROM (
                    SELECT ST_Transform(geometry, 4326) AS g FROM "job_vectors"."{table}"
                    WHERE geometry && ST_Transform(ST_GeomFromText(%s, 4326), %s)
                      AND ST_Intersects(geometry, ST_Transform(ST_GeomFromText(%s, 4326), %s))
                    LIMIT %s
                ) s
            """, (cell_wkt, srid, cell_wkt, srid, MAX_POINTS_PER_CELL))
            return [{"lon": float(p["lon"]), "lat": float(p["lat"]), "src": "prod"} for p in cur.fetchall()]
        except HTTPException:
            raise
        except Exception:
            cur.connection.rollback()
    # Fallback: GeoJSON completo desde GCS (jobs sin tabla de puntos).
    gj_path = outs.get("geojson")
    if not gj_path:
        return []
    feats = _geojson_cache.get(jid)
    if feats is None:
        from google.cloud import storage
        data = json.loads(storage.Client().bucket(GCS_BUCKET).blob(gj_path).download_as_bytes())
        feats = [f["geometry"]["coordinates"][:2] for f in data.get("features", [])
                 if f.get("geometry", {}).get("type") == "Point"]
        epsg = (job.get("summary") or {}).get("tile_grid", {}).get("epsg")
        cur.execute("SELECT epsg FROM job_outputs WHERE job_id = %s AND output_type = 'geojson'", (jid,))
        r = cur.fetchone()
        epsg = int(r["epsg"]) if r and r["epsg"] else (epsg or 4326)
        if epsg != 4326 and feats:
            cur.execute("""
                SELECT ST_X(g) AS x, ST_Y(g) AS y FROM (
                  SELECT ST_Transform(ST_SetSRID(ST_MakePoint(x, y), %s), 4326) AS g
                  FROM unnest(%s::float8[], %s::float8[]) AS t(x, y)) s
            """, (epsg, [c[0] for c in feats], [c[1] for c in feats]))
            feats = [[float(r["x"]), float(r["y"])] for r in cur.fetchall()]
        _geojson_cache[jid] = feats
        while len(_geojson_cache) > 2:
            _geojson_cache.popitem(last=False)
    cur.execute("SELECT ST_XMin(g) a, ST_YMin(g) b, ST_XMax(g) c, ST_YMax(g) d, ST_AsText(g) w "
                "FROM (SELECT ST_GeomFromText(%s, 4326) g) s", (cell_wkt,))
    b = cur.fetchone()
    cand = [c for c in feats if b["a"] <= c[0] <= b["c"] and b["b"] <= c[1] <= b["d"]]
    return [{"lon": c[0], "lat": c[1], "src": "prod"} for c in cand[:MAX_POINTS_PER_CELL]]


def _points_table(cur, job_id: str) -> Optional[tuple[str, int]]:
    """(tabla, srid) de los puntos del job en job_vectors, o None."""
    cur.execute("SELECT gcs_path FROM job_outputs WHERE job_id = %s AND output_type = 'points_tiles' LIMIT 1", (job_id,))
    r = cur.fetchone()
    table = r["gcs_path"] if r else None
    if not table or not re.fullmatch(r"[A-Za-z0-9_]+", table):
        return None
    try:
        cur.execute(f'SELECT Find_SRID(\'job_vectors\', %s, \'geometry\') AS s', (table,))
        srid = int(cur.fetchone()["s"] or 0)
    except Exception:
        cur.connection.rollback()
        try:
            cur.execute(f'SELECT ST_SRID(geometry) AS s FROM "job_vectors"."{table}" LIMIT 1')
            r = cur.fetchone(); srid = int(r["s"]) if r else 0
        except Exception:
            cur.connection.rollback()
            return None
    return table, (srid or 4326)


def _cell_counts(cur, job_id: str, grid: ag.TileGrid) -> Optional[dict]:
    """Conteo de puntos del modelo por celda {"ix_iy": n}. Se calcula UNA vez
    por job (agregación en PostGIS, ~1 s con 372k puntos) y queda en
    annotation_job_grid.cell_counts."""
    cur.execute("SELECT cell_counts FROM annotation_job_grid WHERE job_id = %s", (job_id,))
    r = cur.fetchone()
    if r and r["cell_counts"] is not None:
        cc = r["cell_counts"]
        return json.loads(cc) if isinstance(cc, str) else cc
    pt = _points_table(cur, job_id)
    if not pt:
        return None
    table, srid = pt
    ts = grid.tile_size
    g = "geometry" if srid == grid.epsg else f"ST_Transform(geometry, {int(grid.epsg)})"
    cur.execute(f"""
        SELECT floor((ST_X(g) - %s) / %s)::int AS ix, floor((%s - ST_Y(g)) / %s)::int AS iy, count(*) AS n
        FROM (SELECT {g} AS g FROM "job_vectors"."{table}" WHERE geometry IS NOT NULL) s
        GROUP BY 1, 2
    """, (grid.origin_x, ts * grid.res_x, grid.origin_y, ts * grid.res_y))
    counts = {f"{r['ix']}_{r['iy']}": int(r["n"]) for r in cur.fetchall()}
    cur.execute("""INSERT INTO annotation_job_grid (job_id, n_cells, cell_counts) VALUES (%s, 0, %s::jsonb)
                   ON CONFLICT (job_id) DO UPDATE SET cell_counts = EXCLUDED.cell_counts, updated_at = now()""",
                (job_id, json.dumps(counts)))
    cur.connection.commit()
    return counts


def flag_cells(cells: list[dict]) -> None:
    """Marca in-place cells[i]['flag'] ∈ {None,'bajo','alto','vacia'}, 'ratio'
    y 'score'. Cada cell: {ix, iy, n, frac}. Puro Python, O(celdas)."""
    import statistics
    by = {(c["ix"], c["iy"]): c for c in cells}
    for c in cells:
        c["flag"], c["ratio"], c["score"] = None, None, 0.0
        if c["n"] is None or c["frac"] < FLAG_MIN_FRACTION:
            continue
        neigh = [by.get((c["ix"] + dx, c["iy"] + dy)) for dx in (-1, 0, 1) for dy in (-1, 0, 1) if dx or dy]
        neigh = [v for v in neigh if v and v["n"] is not None and v["frac"] >= FLAG_MIN_FRACTION]
        if len(neigh) < FLAG_MIN_NEIGHBOURS:
            continue
        dens = [v["n"] / v["frac"] for v in neigh]
        med = statistics.median(dens)
        if med <= 0:
            continue
        d = c["n"] / c["frac"]
        ratio = d / med
        c["ratio"] = round(ratio, 2)
        if c["n"] == 0:
            if sum(1 for v in neigh if v["n"] > 0) >= FLAG_EMPTY_MIN_NONEMPTY:
                c["flag"], c["score"] = "vacia", 10.0
        elif ratio < FLAG_LOW_RATIO:
            c["flag"], c["score"] = "bajo", round(abs(math.log(ratio)), 3)
        elif ratio > FLAG_HIGH_RATIO:
            c["flag"], c["score"] = "alto", round(abs(math.log(ratio)), 3)


from annotation_metrics import BAND_M  # noqa: E402


def neighbor_points(cur, round_id, job_id, ix: int, iy: int, cell_wkt: str) -> list:
    """Puntos guardados en las 8 celdas vecinas (misma ronda y job, no
    descartadas) que caen dentro de la banda de BAND_M alrededor de esta celda
    (o adentro de ella). Se muestran como referencia de solo lectura para no
    marcar dos veces la misma copa del borde."""
    cur.execute("""
        SELECT c2.ix, c2.iy, c2.status, (p->>'lon')::float8 AS lon, (p->>'lat')::float8 AS lat
        FROM annotation_cells c2, jsonb_array_elements(c2.points) p
        WHERE c2.round_id = %s AND c2.job_id = %s AND c2.points IS NOT NULL AND c2.status <> 'descartada'
          AND abs(c2.ix - %s) <= 1 AND abs(c2.iy - %s) <= 1 AND NOT (c2.ix = %s AND c2.iy = %s)
          AND ST_DWithin(ST_SetSRID(ST_MakePoint((p->>'lon')::float8, (p->>'lat')::float8), 4326)::geography,
                         ST_GeomFromText(%s, 4326)::geography, %s)
    """, (round_id, job_id, ix, iy, ix, iy, cell_wkt, BAND_M))
    return [{"lon": r["lon"], "lat": r["lat"], "cell": f"{r['ix']}_{r['iy']}", "status": r["status"]} for r in cur.fetchall()]


# ── Serialización ─────────────────────────────────────────────────────────────

def _cell_out(r: dict) -> dict:
    d = {k: r.get(k) for k in ("id", "round_id", "model_id", "job_id", "image_id", "image_name",
                               "account_id", "ix", "iy", "purpose", "start_mode", "status",
                               "points", "prod_count", "n_added", "n_deleted", "annotator", "version")}
    for k in ("id", "round_id", "model_id", "job_id", "account_id"):
        if d.get(k) is not None:
            d[k] = str(d[k])
    for k in ("created_at", "updated_at"):
        if r.get(k):
            d[k] = r[k].isoformat()
    if isinstance(d.get("points"), str):
        d["points"] = json.loads(d["points"])
    return d


def _round_out(r: dict) -> dict:
    d = dict(r)
    for k in ("id", "model_id"):
        d[k] = str(d[k])
    for k in ("created_at", "closed_at"):
        if d.get(k):
            d[k] = d[k].isoformat()
    return d


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/job")
def annotation_job(job_id: str, ctx: AnnotatorContext = Depends(require_annotator)):
    """Contexto para abrir el modo anotación: job, modelo, ronda abierta y
    la imagen de entrada (COG firmado) para el fondo del mapa."""
    job = _load_job(job_id)
    _check_job(ctx, job)
    from superadmin import resolve_job_input_layer
    conn = database.get_conn(); cur = conn.cursor()
    try:
        rnd = _get_or_create_open_round(cur, str(job["model_id"]))
        conn.commit()
    finally:
        cur.close(); conn.close()
    try:
        input_layer = resolve_job_input_layer(job_id)
    except Exception:
        input_layer = None
    return {
        "job": {"id": str(job["id"]), "model_id": str(job["model_id"]), "model_name": job["model_name"],
                "pipeline_type": job["pipeline_type"], "image_id": str(job["image_id"]) if job["image_id"] else None,
                "image_name": job["image_name"], "owner_label": job["owner_label"],
                "account_id": str(job["account_id"]) if job["account_id"] else None,
                "count": (job.get("summary") or {}).get("count")},
        "round": _round_out(rnd),
        "input_layer": input_layer,
    }


@router.get("/grid")
def annotation_grid_endpoint(job_id: str, ctx: AnnotatorContext = Depends(require_annotator)):
    """GeoJSON de las celdas (tiles del modelo) del job, recortadas al AOI
    (o a la extensión del raster procesado si no hay AOI), con el estado de
    las annotation_cells ya existentes en la ronda abierta del modelo."""
    job = _load_job(job_id)
    _check_job(ctx, job)
    conn = database.get_conn(); cur = conn.cursor()
    try:
        aoi = _aoi_wkt(cur, job)
        grid = _tile_grid(cur, job, aoi)
        if grid.ncols * grid.nrows > MAX_GRID_CELLS:
            raise HTTPException(413, f"La grilla tiene {grid.ncols * grid.nrows} celdas; demasiado grande para anotar en el mapa")
        rnd = _get_or_create_open_round(cur, str(job["model_id"]))
        conn.commit()
        # Extensión real del raster que vio el modelo (sin el sobrante del
        # último tile) — se usa para recortar cuando no hay AOI.
        ext_wkt = None
        cur.execute(f"""SELECT ST_AsText(ST_Transform(ST_MakeEnvelope(%s, %s, %s, %s, %s), 4326)) AS w""",
                    (grid.origin_x, grid.origin_y - grid.height * grid.res_y,
                     grid.origin_x + grid.width * grid.res_x, grid.origin_y, grid.epsg))
        ext_wkt = cur.fetchone()["w"]
        clip_wkt = aoi or ext_wkt
        # AOI que se sale de la imagen: el worker rellena con 0 fuera de la
        # imagen, esas celdas no tienen nada que anotar → recortar también al
        # bbox de la imagen (images.bbox_* en 4326) cuando está disponible.
        if aoi and all(job.get(k) is not None for k in ("bbox_minx", "bbox_miny", "bbox_maxx", "bbox_maxy")):
            cur.execute("SELECT ST_AsText(ST_Intersection(ST_MakeValid(ST_GeomFromText(%s, 4326)), "
                        "ST_MakeEnvelope(%s, %s, %s, %s, 4326))) AS w",
                        (aoi, job["bbox_minx"], job["bbox_miny"], job["bbox_maxx"], job["bbox_maxy"]))
            w = cur.fetchone()["w"]
            if w and not w.upper().endswith("EMPTY"):
                clip_wkt = w
        cur.execute(f"""
            WITH clip AS (SELECT ST_MakeValid(ST_GeomFromText(%s, 4326)) AS g),
            cells AS (
                SELECT ix, iy, {_cell_env_sql(grid)} AS env
                FROM generate_series(0, %s) ix, generate_series(0, %s) iy
            )
            SELECT c.ix, c.iy,
                   ST_AsGeoJSON(ST_Intersection(c.env, clip.g), 7) AS gj,
                   ST_Area(ST_Intersection(c.env, clip.g)) / NULLIF(ST_Area(c.env), 0) AS frac,
                   ac.id AS cell_id, ac.status, ac.purpose,
                   COALESCE(jsonb_array_length(ac.points), 0) AS n_points,
                   ac.n_added, ac.n_deleted
            FROM cells c CROSS JOIN clip
            LEFT JOIN annotation_cells ac
              ON ac.round_id = %s AND ac.job_id = %s AND ac.ix = c.ix AND ac.iy = c.iy
            WHERE ST_Intersects(c.env, clip.g)
              AND ST_Area(ST_Intersection(c.env, clip.g)) > 0
        """, (clip_wkt, grid.ncols - 1, grid.nrows - 1, rnd["id"], job_id))
        rows = cur.fetchall()
        try:
            counts = _cell_counts(cur, job_id, grid)
        except Exception:
            conn.rollback()
            counts = None
    finally:
        cur.close(); conn.close()
    cells = [{"ix": r["ix"], "iy": r["iy"], "frac": float(r["frac"] or 0),
              "n": (counts.get(f"{r['ix']}_{r['iy']}", 0) if counts is not None else None)} for r in rows]
    flag_cells(cells)
    cinfo = {(c["ix"], c["iy"]): c for c in cells}
    try:
        conn2 = database.get_conn(); cur2 = conn2.cursor()
        cur2.execute("""INSERT INTO annotation_job_grid (job_id, n_cells) VALUES (%s, %s)
                        ON CONFLICT (job_id) DO UPDATE SET n_cells = EXCLUDED.n_cells, updated_at = now()""",
                     (job_id, len(rows)))
        conn2.commit(); cur2.close(); conn2.close()
    except Exception:
        pass
    feats = []
    for r in rows:
        gj = json.loads(r["gj"])
        if gj["type"] not in ("Polygon", "MultiPolygon"):
            continue
        feats.append({"type": "Feature", "geometry": gj, "properties": {
            "ix": r["ix"], "iy": r["iy"], "key": f"{r['ix']}_{r['iy']}",
            "cell_id": str(r["cell_id"]) if r["cell_id"] else None,
            "status": r["status"] or "sin_revisar",
            "purpose": r["purpose"] or "train",
            "n_points": r["n_points"], "n_added": r["n_added"] or 0, "n_deleted": r["n_deleted"] or 0,
            "n_model": cinfo[(r["ix"], r["iy"])]["n"], "flag": cinfo[(r["ix"], r["iy"])]["flag"],
            "ratio": cinfo[(r["ix"], r["iy"])]["ratio"],
        }})
    suggested = sorted((c for c in cells if c["flag"]), key=lambda c: -c["score"])[:SUGGESTED_TOP]
    return {"type": "FeatureCollection", "features": feats, "grid": grid.to_dict(),
            "round": _round_out(rnd), "has_aoi": bool(aoi),
            "model_total": sum(c["n"] for c in cells) if counts is not None else None,
            "model_counts_available": counts is not None,
            "suggested": [{"ix": c["ix"], "iy": c["iy"], "n": c["n"], "flag": c["flag"], "ratio": c["ratio"]} for c in suggested],
            "flag_thresholds": {"low": FLAG_LOW_RATIO, "high": FLAG_HIGH_RATIO}}


@router.get("/cells")
def get_cell(job_id: str, ix: int, iy: int, ctx: AnnotatorContext = Depends(require_annotator)):
    """Devuelve (creándola si no existe) la celda de la ronda abierta. Siempre
    incluye los puntos de producción del job dentro de la celda
    (`prod_points`); `points` es lo guardado (null si nunca se editó)."""
    job = _load_job(job_id)
    _check_job(ctx, job)
    conn = database.get_conn(); cur = conn.cursor()
    try:
        aoi = _aoi_wkt(cur, job)
        grid = _tile_grid(cur, job, aoi)
        if not (0 <= ix < grid.ncols and 0 <= iy < grid.nrows):
            raise HTTPException(404, "Celda fuera de la grilla")
        rnd = _get_or_create_open_round(cur, str(job["model_id"]))
        cell_wkt = _cell_geom_4326(cur, grid, ix, iy)
        prod = _prod_points_in_cell(cur, job, cell_wkt)
        neighbor = neighbor_points(cur, rnd["id"], job_id, ix, iy, cell_wkt)
        cur.execute("""
            INSERT INTO annotation_cells (round_id, model_id, job_id, image_id, image_name, account_id,
                                          ix, iy, geom, prod_count)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, ST_GeomFromText(%s, 4326), %s)
            ON CONFLICT (round_id, job_id, ix, iy) DO NOTHING
        """, (rnd["id"], job["model_id"], job_id, str(job["image_id"]) if job["image_id"] else None,
              job["image_name"], job["account_id"], ix, iy, cell_wkt, len(prod)))
        cur.execute("SELECT * FROM annotation_cells WHERE round_id = %s AND job_id = %s AND ix = %s AND iy = %s",
                    (rnd["id"], job_id, ix, iy))
        row = dict(cur.fetchone())
        conn.commit()
        cur.execute("SELECT ST_AsGeoJSON(ST_GeomFromText(%s, 4326), 7) AS gj", (cell_wkt,))
        cell_gj = json.loads(cur.fetchone()["gj"])
        clip_gj = None
        if aoi:
            cur.execute("SELECT ST_AsGeoJSON(ST_Intersection(ST_GeomFromText(%s, 4326), ST_MakeValid(ST_GeomFromText(%s, 4326))), 7) AS gj",
                        (cell_wkt, aoi))
            clip_gj = json.loads(cur.fetchone()["gj"])
    finally:
        cur.close(); conn.close()
    out = _cell_out(row)
    out["prod_points"] = prod
    out["neighbor_points"] = neighbor
    out["band_m"] = BAND_M
    out["cell_geometry"] = cell_gj
    out["clip_geometry"] = clip_gj
    out["round"] = _round_out(rnd)
    return out


class Point(BaseModel):
    lon: float
    lat: float
    src: Literal["prod", "new"] = "new"


class CellUpdate(BaseModel):
    version: int
    points: Optional[list[Point]] = Field(default=None, max_length=MAX_POINTS_PER_CELL)
    purpose: Optional[Literal["train", "control"]] = None
    start_mode: Optional[Literal["modelo", "cero"]] = None
    status: Optional[Literal["sin_revisar", "en_edicion", "lista", "descartada"]] = None


def _load_cell_for_write(cur, cell_id: str, ctx: AnnotatorContext) -> dict:
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", cell_id or ""):
        raise HTTPException(400, "id de celda inválido")
    cur.execute("""
        SELECT c.*, r.state AS round_state FROM annotation_cells c
        JOIN annotation_rounds r ON r.id = c.round_id
        WHERE c.id = %s FOR UPDATE OF c
    """, (cell_id,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Celda no encontrada")
    row = dict(row)
    if not can_annotate_job(ctx, {"account_id": row["account_id"]}):
        raise HTTPException(403, "No tenés permiso para anotar esta celda")
    if row["round_state"] != "en_curso":
        raise HTTPException(409, "La ronda de esta celda ya está cerrada")
    return row


@router.put("/cells/{cell_id}")
def update_cell(cell_id: str, req: CellUpdate, ctx: AnnotatorContext = Depends(require_annotator)):
    conn = database.get_conn(); cur = conn.cursor()
    try:
        row = _load_cell_for_write(cur, cell_id, ctx)
        if req.version != row["version"]:
            current = _cell_out(row)
            conn.rollback()
            raise HTTPException(409, {"message": "La celda fue modificada en otra pestaña o por otra persona",
                                      "current": current})
        sets, vals = [], []
        if req.points is not None:
            pts = [p.model_dump() for p in req.points]
            prod_count = row["prod_count"] or 0
            n_prod_kept = sum(1 for p in pts if p["src"] == "prod")
            sets += ["points = %s::jsonb", "n_added = %s", "n_deleted = %s"]
            vals += [json.dumps(pts), sum(1 for p in pts if p["src"] == "new"), max(0, prod_count - n_prod_kept)]
        if req.purpose:
            sets.append("purpose = %s"); vals.append(req.purpose)
        if req.start_mode:
            sets.append("start_mode = %s"); vals.append(req.start_mode)
        status = req.status
        if status is None and req.points is not None and row["status"] == "sin_revisar":
            status = "en_edicion"
        if status == "lista" and (row["points"] is None and req.points is None):
            raise HTTPException(409, "No se puede marcar lista una celda sin puntos guardados")
        if status:
            sets.append("status = %s"); vals.append(status)
        sets += ["annotator = %s", "version = version + 1", "updated_at = now()"]
        vals.append(ctx.clerk_id)
        cur.execute(f"UPDATE annotation_cells SET {', '.join(sets)} WHERE id = %s RETURNING *", (*vals, cell_id))
        out = _cell_out(dict(cur.fetchone()))
        conn.commit()
    finally:
        cur.close(); conn.close()
    return out


def on_cell_ready(cell: dict):
    """Hook de 'Celda lista' (etapa 2): métricas modelo vs anotación + recorte
    de la muestra en el raster-worker. Nunca hace fallar el 'lista'."""
    try:
        from annotation_round import handle_cell_ready
        return handle_cell_ready(cell["id"])
    except Exception as e:  # noqa: BLE001
        print(f"[annotation] on_cell_ready {cell.get('id')}: {e}")
        return None


@router.post("/cells/{cell_id}/ready")
def mark_cell_ready(cell_id: str, ctx: AnnotatorContext = Depends(require_annotator)):
    conn = database.get_conn(); cur = conn.cursor()
    try:
        row = _load_cell_for_write(cur, cell_id, ctx)
        if row["points"] is None or not row["start_mode"]:
            raise HTTPException(409, "Primero elegí cómo empezar la celda y guardá los puntos")
        cur.execute("""UPDATE annotation_cells SET status = 'lista', annotator = %s,
                       version = version + 1, updated_at = now() WHERE id = %s RETURNING *""",
                    (ctx.clerk_id, cell_id))
        out = _cell_out(dict(cur.fetchone()))
        conn.commit()
    finally:
        cur.close(); conn.close()
    on_cell_ready(out)
    return out


@router.post("/cells/{cell_id}/discard")
def discard_cell(cell_id: str, ctx: AnnotatorContext = Depends(require_annotator)):
    """Descartar: la celda queda fuera de la ronda y del export (etapa 2),
    pero conserva sus puntos. Se reabre con PUT status='en_edicion'."""
    conn = database.get_conn(); cur = conn.cursor()
    try:
        _load_cell_for_write(cur, cell_id, ctx)
        cur.execute("""UPDATE annotation_cells SET status = 'descartada', annotator = %s,
                       version = version + 1, updated_at = now() WHERE id = %s RETURNING *""",
                    (ctx.clerk_id, cell_id))
        out = _cell_out(dict(cur.fetchone()))
        conn.commit()
    finally:
        cur.close(); conn.close()
    return out


@router.get("/rounds")
def list_rounds(model_id: str, ctx: AnnotatorContext = Depends(require_annotator)):
    """Rondas del modelo (la abierta primero) con conteos por estado y
    propósito, y las celdas de la ronda abierta para 'ir a la celda'."""
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", model_id or ""):
        raise HTTPException(400, "model_id inválido")
    acct_filter, acct_vals = "", []
    if not ctx.can_annotate_anything:  # etapa 3: anotador de cuenta
        acct_filter, acct_vals = " AND c.account_id = %s", [ctx.account_id]
    conn = database.get_conn(); cur = conn.cursor()
    try:
        _get_or_create_open_round(cur, model_id)
        conn.commit()
        cur.execute(f"""
            SELECT r.*,
              COUNT(c.id) FILTER (WHERE c.status = 'sin_revisar') AS n_sin_revisar,
              COUNT(c.id) FILTER (WHERE c.status = 'en_edicion')  AS n_en_edicion,
              COUNT(c.id) FILTER (WHERE c.status = 'lista')       AS n_lista,
              COUNT(c.id) FILTER (WHERE c.status = 'descartada')  AS n_descartada,
              COUNT(c.id) FILTER (WHERE c.status = 'lista' AND c.purpose = 'train')   AS n_lista_train,
              COUNT(c.id) FILTER (WHERE c.status = 'lista' AND c.purpose = 'control') AS n_lista_control,
              -- Totales: solo celdas LISTAS (lo que entra en la ronda)
              COALESCE(SUM(c.n_added)  FILTER (WHERE c.status = 'lista'), 0) AS total_added,
              COALESCE(SUM(c.n_deleted) FILTER (WHERE c.status = 'lista'), 0) AS total_deleted,
              COALESCE(SUM(c.prod_count) FILTER (WHERE c.status = 'lista'), 0) AS total_prod,
              COALESCE(SUM(jsonb_array_length(c.points)) FILTER (WHERE c.status = 'lista'), 0) AS total_points
            FROM annotation_rounds r
            LEFT JOIN annotation_cells c ON c.round_id = r.id {acct_filter}
            WHERE r.model_id = %s
            GROUP BY r.id
            ORDER BY (r.state = 'en_curso') DESC, r.number DESC
        """, (*acct_vals, model_id))
        rounds = []
        for r in cur.fetchall():
            d = _round_out(dict(r))
            for k, v in list(d.items()):
                if k.startswith(("n_", "total_")):
                    d[k] = int(v or 0)
            rounds.append(d)
        open_round = next((r for r in rounds if r["state"] == "en_curso"), None)
        cells = []
        if open_round:
            cur.execute(f"""
                SELECT c.id, c.job_id, c.image_name, c.ix, c.iy, c.status, c.purpose,
                       c.n_added, c.n_deleted, c.prod_count,
                       COALESCE(jsonb_array_length(c.points), 0) AS n_points, c.updated_at,
                       ST_X(ST_Centroid(c.geom)) AS lon, ST_Y(ST_Centroid(c.geom)) AS lat
                FROM annotation_cells c
                WHERE c.round_id = %s AND c.status <> 'sin_revisar' {acct_filter}
                ORDER BY c.updated_at DESC LIMIT 500
            """, (open_round["id"], *acct_vals))
            for c in cur.fetchall():
                d = dict(c)
                d["id"], d["job_id"] = str(d["id"]), str(d["job_id"])
                d["updated_at"] = d["updated_at"].isoformat() if d["updated_at"] else None
                cells.append(d)
    finally:
        cur.close(); conn.close()
    return {"rounds": rounds, "open_round_cells": cells}


# ── 1c: sección "Anotación" del menú ─────────────────────────────────────────

@router.get("/me")
def annotation_me(x_clerk_id: Optional[str] = Header(None, alias="x-clerk-id")):
    """Siempre 200: ¿mostrar la sección Anotación en el menú? (no 403-ea a un
    usuario normal, igual que /superadmin/am-i-admin)."""
    if not x_clerk_id:
        return {"can_annotate": False, "scope": None}
    conn = database.get_conn(); cur = conn.cursor()
    cur.execute("SELECT is_superadmin FROM users WHERE clerk_id = %s", (x_clerk_id,))
    row = cur.fetchone(); cur.close(); conn.close()
    is_sa = bool(row and row["is_superadmin"])
    # Etapa 3: anotador global → scope "all"; anotador de cuenta → "account".
    return {"can_annotate": is_sa, "scope": "all" if is_sa else None}


def _scope_filter(ctx: AnnotatorContext, col: str) -> tuple[str, list]:
    if ctx.can_annotate_anything:
        return "", []
    return f" AND {col} = %s", [ctx.account_id]


@router.get("/overview")
def annotation_overview(ctx: AnnotatorContext = Depends(require_annotator)):
    """Rondas de TODOS los modelos con su progreso (para la sección del menú)."""
    acct_sql, acct_vals = _scope_filter(ctx, "c.account_id::text")
    conn = database.get_conn(); cur = conn.cursor()
    try:
        cur.execute(f"""
            SELECT r.*, m.name AS model_name,
              COUNT(c.id) FILTER (WHERE c.status = 'sin_revisar') AS n_sin_revisar,
              COUNT(c.id) FILTER (WHERE c.status = 'en_edicion')  AS n_en_edicion,
              COUNT(c.id) FILTER (WHERE c.status = 'lista')       AS n_lista,
              COUNT(c.id) FILTER (WHERE c.status = 'descartada')  AS n_descartada,
              COUNT(c.id) FILTER (WHERE c.status = 'lista' AND c.purpose = 'train')   AS n_lista_train,
              COUNT(c.id) FILTER (WHERE c.status = 'lista' AND c.purpose = 'control') AS n_lista_control,
              COALESCE(SUM(c.n_added)  FILTER (WHERE c.status = 'lista'), 0) AS total_added,
              COALESCE(SUM(c.n_deleted) FILTER (WHERE c.status = 'lista'), 0) AS total_deleted,
              COUNT(DISTINCT c.job_id) AS n_jobs
            FROM annotation_rounds r
            LEFT JOIN models m ON m.id = r.model_id
            LEFT JOIN annotation_cells c ON c.round_id = r.id {acct_sql}
            GROUP BY r.id, m.name
            ORDER BY (r.state = 'en_curso') DESC, m.name, r.number DESC
        """, acct_vals)
        rounds = []
        for r in cur.fetchall():
            d = _round_out(dict(r))
            for k, v in list(d.items()):
                if k.startswith(("n_", "total_")):
                    d[k] = int(v or 0)
            rounds.append(d)
    finally:
        cur.close(); conn.close()
    return {"rounds": rounds}


@router.get("/jobs")
def annotatable_jobs(account_id: Optional[str] = None, model_id: Optional[str] = None,
                     q: Optional[str] = None, date_from: Optional[str] = None, date_to: Optional[str] = None,
                     limit: int = 300, ctx: AnnotatorContext = Depends(require_annotator)):
    """Jobs de conteo terminados que se pueden anotar — de TODAS las cuentas
    para superadmin/anotador global, solo de su cuenta para un anotador de
    cuenta (etapa 3) — con el progreso de anotación en la ronda abierta del
    modelo. Filtros: cuenta, modelo, texto (imagen / email / usuario), fechas."""
    uuid_re = r"[0-9a-fA-F-]{36}"
    clauses = ["j.status = 'done'", "m.pipeline_type = ANY(%s)", "j.deleted_at IS NULL"]
    vals: list = [list(COUNTING_PIPELINES)]
    acct_sql, acct_vals = _scope_filter(ctx, "u.account_id::text")
    if account_id:
        if not re.fullmatch(uuid_re, account_id):
            raise HTTPException(400, "account_id inválido")
        clauses.append("u.account_id::text = %s"); vals.append(account_id)
    if model_id:
        if not re.fullmatch(uuid_re, model_id):
            raise HTTPException(400, "model_id inválido")
        clauses.append("j.model_id::text = %s"); vals.append(model_id)
    if q:
        like = f"%{q}%"
        clauses.append("(COALESCE(i.filename, j.input_ref->>'filename') ILIKE %s OR u.email ILIKE %s OR u.username ILIKE %s)")
        vals += [like, like, like]
    if date_from:
        clauses.append("j.created_at >= %s::date"); vals.append(date_from)
    if date_to:
        clauses.append("j.created_at < (%s::date + 1)"); vals.append(date_to)
    where = " AND ".join(clauses) + acct_sql
    vals += acct_vals
    limit = max(1, min(int(limit), 1000))
    conn = database.get_conn(); cur = conn.cursor()
    try:
        cur.execute(f"""
            SELECT j.id, j.created_at, j.finished_at, j.model_id, m.name AS model_name,
                   (j.summary->>'count')::int AS n_detected,
                   COALESCE(i.filename, j.input_ref->>'filename') AS image_name,
                   u.account_id, COALESCE(NULLIF(u.email, ''), u.username) AS owner_label, u.email, u.username,
                   g.n_cells,
                   COUNT(c.id) FILTER (WHERE c.status = 'en_edicion') AS n_en_edicion,
                   COUNT(c.id) FILTER (WHERE c.status = 'lista')      AS n_lista,
                   COUNT(c.id) FILTER (WHERE c.status = 'descartada') AS n_descartada,
                   MAX(c.updated_at) AS last_annotated_at
            FROM jobs j
            JOIN users u ON u.id = j.owner_id
            JOIN models m ON m.id = j.model_id
            LEFT JOIN images i ON i.id::text = COALESCE(j.input_image_id::text, j.input_ref->>'image_id')
            LEFT JOIN annotation_job_grid g ON g.job_id = j.id
            LEFT JOIN annotation_rounds r ON r.model_id = j.model_id AND r.state = 'en_curso'
            LEFT JOIN annotation_cells c ON c.round_id = r.id AND c.job_id = j.id
            WHERE {where}
            GROUP BY j.id, m.name, i.filename, u.account_id, u.email, u.username, g.n_cells
            ORDER BY MAX(c.updated_at) DESC NULLS LAST, j.created_at DESC
            LIMIT %s
        """, (*vals, limit))
        jobs = []
        for r in cur.fetchall():
            d = dict(r)
            for k in ("id", "model_id", "account_id"):
                d[k] = str(d[k]) if d.get(k) else None
            for k in ("created_at", "finished_at", "last_annotated_at"):
                d[k] = d[k].isoformat() if d.get(k) else None
            for k in ("n_en_edicion", "n_lista", "n_descartada"):
                d[k] = int(d[k] or 0)
            jobs.append(d)
        # Facetas para los filtros (mismo alcance de permisos)
        cur.execute(f"""
            SELECT DISTINCT u.account_id, COALESCE(NULLIF(u.email, ''), u.username) AS label
            FROM jobs j JOIN users u ON u.id = j.owner_id JOIN models m ON m.id = j.model_id
            WHERE j.status = 'done' AND m.pipeline_type = ANY(%s) AND j.deleted_at IS NULL {acct_sql}
            ORDER BY label
        """, (list(COUNTING_PIPELINES), *acct_vals))
        accounts: dict = {}
        for r in cur.fetchall():
            aid = str(r["account_id"])
            accounts.setdefault(aid, []).append(r["label"])
        cur.execute("SELECT id, name FROM models WHERE pipeline_type = ANY(%s) ORDER BY name", (list(COUNTING_PIPELINES),))
        models = [{"id": str(r["id"]), "name": r["name"]} for r in cur.fetchall()]
    finally:
        cur.close(); conn.close()
    return {"jobs": jobs,
            "accounts": [{"id": k, "label": ", ".join(sorted(set(v)))} for k, v in accounts.items()],
            "models": models}


# ── 1d: puntos del modelo como vector tiles (vista general) ──────────────────

# MapLibre pide decenas de tiles en paralelo; database.get_tiles_conn() hace
# esperar (semáforo) cuando el pool de 5 está ocupado. Además se cachean el
# permiso por clerk_id y (cuenta, tabla, srid) por job, para no tocar el pool
# principal en cada tile.
import time as _time
_ctx_cache: dict[str, tuple[float, AnnotatorContext]] = {}
_job_tile_cache: dict[str, tuple] = {}


def _cached_annotator(clerk_id: str) -> AnnotatorContext:
    hit = _ctx_cache.get(clerk_id)
    if hit and hit[0] > _time.time():
        return hit[1]
    ctx = require_annotator(clerk_id)
    _ctx_cache[clerk_id] = (_time.time() + 60, ctx)
    return ctx


@router.get("/jobs/{job_id}/points/{z}/{x}/{y}")
def job_points_tiles(job_id: str, z: int, x: int, y: int, clerk_id: str):
    """MVT con TODOS los puntos del job desde z>=MVT_FULL_FROM_ZOOM (muestra
    por debajo). Usa el índice espacial de la tabla (transforma el tile al
    SRID de los puntos, no cada punto a 3857 como /job-outputs/.../tiles).
    clerk_id va en la query (MapLibre no manda headers), mismo patrón que los
    demás endpoints de tiles; el permiso se valida igual que el resto."""
    ctx = _cached_annotator(clerk_id)
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", job_id) or z < 0 or z > 24:
        raise HTTPException(400, "parámetros inválidos")
    if z < min(MVT_SAMPLE_LIMIT):
        return Response(status_code=204)
    try:
        conn = database.get_tiles_conn()   # espera conexión libre (semáforo en database.py)
    except database.TilesBusy:
        return Response(status_code=503, headers={"Retry-After": "2"})
    try:
        return _points_tile(conn, ctx, job_id, z, x, y)
    finally:
        conn.close()


def _points_tile(conn, ctx: AnnotatorContext, job_id: str, z: int, x: int, y: int) -> Response:
    cur = conn.cursor()
    try:
        info = _job_tile_cache.get(job_id)
        if info is None:
            cur.execute("SELECT u.account_id FROM jobs j JOIN users u ON u.id = j.owner_id WHERE j.id = %s", (job_id,))
            r = cur.fetchone()
            if not r:
                raise HTTPException(404, "Job no encontrado")
            info = (r["account_id"], _points_table(cur, job_id))
            _job_tile_cache[job_id] = info
        account_id, pt = info
        if not can_annotate_job(ctx, {"account_id": account_id}):
            raise HTTPException(403, "Sin permiso")
        if not pt:
            return Response(status_code=204)
        table, srid = pt
        limit = MVT_HARD_CAP if z >= MVT_FULL_FROM_ZOOM else MVT_SAMPLE_LIMIT.get(z, MVT_HARD_CAP)
        cur.execute(f"""
            SELECT ST_AsMVT(t, 'points', 4096, 'geom') AS mvt FROM (
              SELECT ST_AsMVTGeom(ST_Transform(geometry, 3857), ST_TileEnvelope(%s, %s, %s), 4096, 16, true) AS geom
              FROM "job_vectors"."{table}"
              WHERE geometry && ST_Transform(ST_TileEnvelope(%s, %s, %s), %s)
              LIMIT %s
            ) t WHERE geom IS NOT NULL
        """, (z, x, y, z, x, y, srid, limit))
        row = cur.fetchone()
        data = bytes(row["mvt"]) if row and row["mvt"] else b""
    finally:
        cur.close()
    return Response(content=data, media_type="application/x-protobuf",
                    headers={"Cache-Control": "private, max-age=3600"})


# ── Capas de referencia (vectores subidos) ───────────────────────────────────
# Se dibujan en el modo anotación entre la imagen y la grilla. Se pueden usar
# los vectores del anotador y los de cualquier usuario de la cuenta dueña del
# job (los vectores son por usuario, owner_id). Tiles propios bajo /annotation
# para validar el permiso de anotar (el /vectors/.../tiles general solo acepta
# al dueño).

REF_DISCARD_MAX_CELLS = 5_000
REF_DISCARD_MIN_FRACTION = 0.5   # celda descartada si ≥50 % de su parte útil cae dentro del polígono


def _vec_table(vector_id: str) -> str:
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", vector_id or ""):
        raise HTTPException(400, "vector_id inválido")
    return f"vec_{vector_id.replace('-', '_')}"


def _ref_vector_allowed(cur, ctx: AnnotatorContext, job_account_id, vector_id: str) -> bool:
    if ctx.can_annotate_anything:
        # Superadmin / anotador global: cualquier vector listo de cualquier cuenta.
        cur.execute("SELECT 1 FROM vectors WHERE id = %s AND status = 'ready'", (vector_id,))
        return cur.fetchone() is not None
    cur.execute("""
        SELECT 1 FROM vectors v JOIN users u ON u.id = v.owner_id
        WHERE v.id = %s AND v.status = 'ready'
          AND (u.clerk_id = %s OR (%s::uuid IS NOT NULL AND u.account_id = %s::uuid))
    """, (vector_id, ctx.clerk_id, job_account_id, job_account_id))
    return cur.fetchone() is not None


_vec_extent_cache: dict[str, Optional[tuple]] = {}


def _vec_extent(cur, vector_id: str) -> Optional[tuple]:
    """Extent WGS84 (minx, miny, maxx, maxy) de un vector, cacheado en memoria
    (un vector 'ready' no cambia de geometría)."""
    if vector_id in _vec_extent_cache:
        return _vec_extent_cache[vector_id]
    ext = None
    try:
        cur.execute(f"""
            SELECT ST_XMin(e) AS a, ST_YMin(e) AS b, ST_XMax(e) AS c, ST_YMax(e) AS d FROM (
              SELECT ST_Extent(ST_Transform(geometry, 4326))::geometry AS e
              FROM "vectors"."{_vec_table(vector_id)}" WHERE geometry IS NOT NULL) t
        """)
        r = cur.fetchone()
        if r and r["a"] is not None:
            ext = (float(r["a"]), float(r["b"]), float(r["c"]), float(r["d"]))
    except Exception:
        cur.connection.rollback()
    _vec_extent_cache[vector_id] = ext
    return ext


@router.get("/reference-vectors")
def reference_vectors(job_id: str, ctx: AnnotatorContext = Depends(require_annotator)):
    """Vectores que se pueden mostrar como referencia en este job. Anotador de
    cuenta: los míos y los de la cuenta dueña del job. Superadmin / anotador
    global: TODOS los vectores listos de todas las cuentas. Cada uno trae
    `group` (job = AOI de este conteo, mine, account = cuenta dueña del job,
    image = cuenta dueña de la imagen, other) y `overlaps` (si su extent toca
    el de la imagen; None si no se sabe), para agruparlos en la UI."""
    job = _load_job(job_id)
    _check_job(ctx, job)
    acc = str(job["account_id"]) if job["account_id"] else None
    conn = database.get_conn(); cur = conn.cursor()
    try:
        img_acc = None
        if job.get("image_id"):
            cur.execute("SELECT u.account_id FROM images i JOIN users u ON u.id = i.owner_id WHERE i.id = %s",
                        (str(job["image_id"]),))
            r = cur.fetchone()
            img_acc = str(r["account_id"]) if r and r["account_id"] else None
        scope = "" if ctx.can_annotate_anything else \
            "AND (u.clerk_id = %(me)s OR (%(acc)s::uuid IS NOT NULL AND u.account_id = %(acc)s::uuid))"
        cur.execute(f"""
            SELECT v.id, v.filename, v.geometry_type, v.area_ha, v.created_at,
                   (u.clerk_id = %(me)s) AS mine, u.account_id,
                   COALESCE(NULLIF(u.email, ''), u.username) AS owner_label
            FROM vectors v JOIN users u ON u.id = v.owner_id
            WHERE v.status = 'ready' {scope}
            ORDER BY v.created_at DESC
        """, {"me": ctx.clerk_id, "acc": acc})
        rows = cur.fetchall()
        bb = [job.get(k) for k in ("bbox_minx", "bbox_miny", "bbox_maxx", "bbox_maxy")]
        has_bb = all(x is not None for x in bb)
        job_vec = str(job["input_vector_id"]) if job.get("input_vector_id") else None
        out = []
        for r in rows:
            vid = str(r["id"]); vacc = str(r["account_id"]) if r["account_id"] else None
            if vid == job_vec:
                group = "job"
            elif r["mine"]:
                group = "mine"
            elif acc and vacc == acc:
                group = "account"
            elif img_acc and vacc == img_acc:
                group = "image"
            else:
                group = "other"
            overlaps = None
            if has_bb:
                e = _vec_extent(cur, vid)
                if e:
                    overlaps = not (e[2] < bb[0] or e[0] > bb[2] or e[3] < bb[1] or e[1] > bb[3])
            out.append({
                "id": vid, "name": r["filename"], "geometry_type": r["geometry_type"],
                "area_ha": float(r["area_ha"]) if r["area_ha"] is not None else None,
                "mine": bool(r["mine"]), "owner_label": r["owner_label"],
                "group": group, "overlaps": overlaps,
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            })
    finally:
        cur.close(); conn.close()
    order = {"job": 0, "mine": 1, "account": 2, "image": 3, "other": 4}
    out.sort(key=lambda v: (order[v["group"]], v["overlaps"] is not True))
    return {"vectors": out}


_ref_tile_ok: dict[tuple, float] = {}


@router.get("/jobs/{job_id}/ref-vectors/{vector_id}/{z}/{x}/{y}")
def reference_vector_tiles(job_id: str, vector_id: str, z: int, x: int, y: int, clerk_id: str):
    """MVT de un vector de referencia (source-layer 'layer'). clerk_id en la
    query porque MapLibre no manda headers."""
    ctx = _cached_annotator(clerk_id)
    table = _vec_table(vector_id)
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", job_id) or z < 0 or z > 24:
        raise HTTPException(400, "parámetros inválidos")
    try:
        conn = database.get_tiles_conn()
    except database.TilesBusy:
        return Response(status_code=503, headers={"Retry-After": "2"})
    try:
        cur = conn.cursor()
        key = (clerk_id, job_id, vector_id)
        if _ref_tile_ok.get(key, 0) < _time.time():
            cur.execute("SELECT u.account_id FROM jobs j JOIN users u ON u.id = j.owner_id WHERE j.id = %s", (job_id,))
            r = cur.fetchone()
            if not r or not can_annotate_job(ctx, {"account_id": r["account_id"]}):
                raise HTTPException(403, "Sin permiso")
            if not _ref_vector_allowed(cur, ctx, str(r["account_id"]) if r["account_id"] else None, vector_id):
                raise HTTPException(403, "Sin permiso sobre este vector")
            _ref_tile_ok[key] = _time.time() + 300
        # Detalle completo (extent 4096, buffer 64); sin simplificar más allá
        # de lo que hace ST_AsMVTGeom.
        cur.execute(f"""
            SELECT ST_AsMVT(t, 'layer', 4096, 'geom') AS mvt FROM (
              SELECT ST_AsMVTGeom(ST_Transform(geometry, 3857), ST_TileEnvelope(%s, %s, %s), 4096, 64, true) AS geom
              FROM "vectors"."{table}"
              WHERE geometry IS NOT NULL
                AND ST_Intersects(ST_Transform(geometry, 3857), ST_TileEnvelope(%s, %s, %s))
            ) t WHERE geom IS NOT NULL
        """, (z, x, y, z, x, y))
        row = cur.fetchone()
        data = bytes(row["mvt"]) if row and row["mvt"] else b""
        cur.close()
    finally:
        conn.close()
    return Response(content=data, media_type="application/x-protobuf",
                    headers={"Cache-Control": "private, max-age=3600"})


class DiscardInPolygon(BaseModel):
    vector_id: str
    lon: float
    lat: float
    dry_run: bool = True


@router.post("/jobs/{job_id}/discard-in-polygon")
def discard_in_polygon(job_id: str, req: DiscardInPolygon, ctx: AnnotatorContext = Depends(require_annotator)):
    """Descarta las celdas de la grilla que caen dentro del/los polígono(s) del
    vector que contienen el punto clickeado. Una celda cuenta como 'dentro' si
    ≥ REF_DISCARD_MIN_FRACTION de su parte dentro del AOI está en el polígono.
    Las celdas 'lista' NO se tocan (se informan aparte). dry_run=true solo
    cuenta, para pedir confirmación."""
    job = _load_job(job_id)
    _check_job(ctx, job)
    table = _vec_table(req.vector_id)
    acc = str(job["account_id"]) if job["account_id"] else None
    conn = database.get_conn(); cur = conn.cursor()
    try:
        if not _ref_vector_allowed(cur, ctx, acc, req.vector_id):
            raise HTTPException(403, "Sin permiso sobre este vector")
        cur.execute(f"""
            SELECT ST_AsText(ST_UnaryUnion(ST_Collect(ST_MakeValid(ST_Transform(geometry, 4326))))) AS w,
                   count(*) AS n
            FROM "vectors"."{table}"
            WHERE geometry IS NOT NULL AND ST_Dimension(geometry) = 2
              AND ST_Intersects(ST_Transform(geometry, 4326), ST_SetSRID(ST_MakePoint(%s, %s), 4326))
        """, (req.lon, req.lat))
        pr = cur.fetchone()
        if not pr or not pr["n"] or not pr["w"]:
            raise HTTPException(404, "No hay ningún polígono de esa capa en el punto clickeado")
        poly_wkt, n_polys = pr["w"], int(pr["n"])
        aoi = _aoi_wkt(cur, job)
        grid = _tile_grid(cur, job, aoi)
        rnd = _get_or_create_open_round(cur, str(job["model_id"]))
        conn.commit()
        cur.execute(f"""
            WITH poly AS (SELECT ST_GeomFromText(%s, 4326) AS g),
            clip AS (SELECT COALESCE(ST_MakeValid(ST_GeomFromText(%s, 4326)), (SELECT g FROM poly)) AS g),
            cells AS (
                SELECT ix, iy, {_cell_env_sql(grid)} AS env
                FROM generate_series(0, %s) ix, generate_series(0, %s) iy
            ),
            hit AS (
                SELECT c.ix, c.iy, c.env,
                       ST_Area(ST_Intersection(ST_Intersection(c.env, clip.g), poly.g))
                         / NULLIF(ST_Area(ST_Intersection(c.env, clip.g)), 0) AS frac
                FROM cells c CROSS JOIN poly CROSS JOIN clip
                WHERE ST_Intersects(c.env, poly.g) AND ST_Intersects(c.env, clip.g)
            )
            SELECT h.ix, h.iy, ST_AsText(h.env) AS cell_wkt, ac.id AS cell_id, ac.status
            FROM hit h
            LEFT JOIN annotation_cells ac
              ON ac.round_id = %s AND ac.job_id = %s AND ac.ix = h.ix AND ac.iy = h.iy
            WHERE h.frac >= %s
        """, (poly_wkt, aoi, grid.ncols - 1, grid.nrows - 1, rnd["id"], job_id, REF_DISCARD_MIN_FRACTION))
        rows = [dict(r) for r in cur.fetchall()]
        skip_lista = [r for r in rows if r["status"] == "lista"]
        already = [r for r in rows if r["status"] == "descartada"]
        todo = [r for r in rows if r["status"] not in ("lista", "descartada")]
        if len(todo) > REF_DISCARD_MAX_CELLS:
            raise HTTPException(413, f"El polígono abarca {len(todo)} celdas; máximo {REF_DISCARD_MAX_CELLS} por vez")
        out = {"n_polygons": n_polys, "n_cells": len(rows), "to_discard": len(todo),
               "already_discarded": len(already), "skipped_lista": len(skip_lista),
               "dry_run": req.dry_run, "discarded": 0,
               "polygon": json.loads(_wkt_to_geojson(cur, poly_wkt))}
        if req.dry_run or not todo:
            return out
        try:
            counts = _cell_counts(cur, job_id, grid) or {}
        except Exception:
            conn.rollback()
            counts = {}
        for r in todo:
            cur.execute("""
                INSERT INTO annotation_cells (round_id, model_id, job_id, image_id, image_name, account_id,
                                              ix, iy, geom, prod_count, status, annotator, version)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, ST_GeomFromText(%s, 4326), %s, 'descartada', %s, 1)
                ON CONFLICT (round_id, job_id, ix, iy) DO UPDATE
                  SET status = 'descartada', annotator = EXCLUDED.annotator,
                      version = annotation_cells.version + 1, updated_at = now()
                  WHERE annotation_cells.status NOT IN ('lista', 'descartada')
            """, (rnd["id"], job["model_id"], job_id, str(job["image_id"]) if job["image_id"] else None,
                  job["image_name"], job["account_id"], r["ix"], r["iy"], r["cell_wkt"],
                  counts.get(f"{r['ix']}_{r['iy']}"), ctx.clerk_id))
            out["discarded"] += cur.rowcount
        conn.commit()
    finally:
        cur.close(); conn.close()
    return out


def _wkt_to_geojson(cur, wkt: str) -> str:
    cur.execute("SELECT ST_AsGeoJSON(ST_GeomFromText(%s, 4326), 7) AS gj", (wkt,))
    return cur.fetchone()["gj"]
