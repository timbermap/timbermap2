"""
Anotación — etapa 2: ciclo de vida de las rondas, entrenamientos manuales,
muestras recortadas (una por celda lista) y descargas.

Estados de una ronda (annotation_rounds.state):
  en_curso → (Cerrar) cerrada → (Marcar en entrenamiento) en_entrenamiento
           → (Marcar entrenada) entrenada;  cerrada/entrenada → archivada.
  - Cerrar congela la ronda: solo las celdas LISTAS quedan en ella; las demás
    (sin revisar / en edición / descartadas) pasan a la ronda nueva 'en_curso'
    que se abre automáticamente para el mismo modelo.
  - Reabrir: solo si la ronda nunca se entrenó y la ronda en curso que la
    reemplazó no tiene celdas listas (sus celdas vuelven a la reabierta).
El entrenamiento NO corre acá: se registra a mano (round_trainings).
"""
from __future__ import annotations

import json
import os
import re
from datetime import timedelta
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import database
import annotation as _ann
import annotation_metrics as _met
import training_store as _store
from annotation import (AnnotatorContext, require_annotator, ensure_annotation_tables,
                        _round_out, _get_or_create_open_round)
from fastapi.responses import FileResponse

router = APIRouter(prefix="/annotation", tags=["annotation"])

TRAINING_BUCKET = os.getenv("TRAINING_BUCKET", "timbermap-training")
UUID_RE = r"[0-9a-fA-F-]{36}"


def _require_superadmin(ctx: AnnotatorContext):
    # Cerrar/reabrir/archivar/entrenar: decisiones de la ronda entera → solo
    # superadmin (también en etapa 3; un anotador de cuenta no las ve).
    if not ctx.is_superadmin:
        raise HTTPException(403, "Solo superadmin puede cambiar el estado de una ronda")


def _uuid(v: str, what: str):
    if not re.fullmatch(UUID_RE, v or ""):
        raise HTTPException(400, f"{what} inválido")


def _load_round(cur, round_id: str, lock: bool = False) -> dict:
    _uuid(round_id, "round_id")
    cur.execute("SELECT * FROM annotation_rounds WHERE id = %s" + (" FOR UPDATE" if lock else ""), (round_id,))
    r = cur.fetchone()
    if not r:
        raise HTTPException(404, "Ronda no encontrada")
    return dict(r)


def _was_trained(cur, round_id: str) -> bool:
    cur.execute("SELECT 1 FROM round_trainings WHERE round_id = %s LIMIT 1", (round_id,))
    return cur.fetchone() is not None


# ── Detalle de ronda (visor) ─────────────────────────────────────────────────

@router.get("/rounds/{round_id}/detail")
def round_detail(round_id: str, ctx: AnnotatorContext = Depends(require_annotator)):
    """Todo lo que necesita el visor: la ronda, el modelo, entrenamientos,
    celdas (listas + el resto para cobertura) con muestra y métricas."""
    acct_sql, acct_vals = ("", []) if ctx.can_annotate_anything else (" AND c.account_id::text = %s", [ctx.account_id])
    conn = database.get_conn(); cur = conn.cursor()
    try:
        rnd = _load_round(cur, round_id)
        cur.execute("SELECT name FROM models WHERE id = %s", (rnd["model_id"],))
        m = cur.fetchone()
        cur.execute("SELECT * FROM round_trainings WHERE round_id = %s ORDER BY created_at", (round_id,))
        trainings = []
        for t in cur.fetchall():
            d = dict(t)
            d["id"], d["round_id"] = str(d["id"]), str(d["round_id"])
            for k in ("created_at", "updated_at"):
                d[k] = d[k].isoformat() if d.get(k) else None
            trainings.append(d)
        cur.execute(f"""
            SELECT c.id, c.job_id, c.image_id, c.image_name, c.account_id, c.ix, c.iy, c.status, c.purpose,
                   c.start_mode, c.prod_count, c.n_added, c.n_deleted, c.annotator, c.version, c.updated_at,
                   c.metrics, COALESCE(jsonb_array_length(c.points), 0) AS n_points, c.points,
                   ST_AsGeoJSON(c.geom, 8) AS geom, ST_AsText(c.geom) AS wkt,
                   COALESCE(NULLIF(u.email, ''), u.username, c.annotator) AS annotator_label,
                   s.status AS sample_status, s.gcs_prefix AS sample_prefix, s.error AS sample_error
            FROM annotation_cells c
            LEFT JOIN users u ON u.clerk_id = c.annotator
            LEFT JOIN LATERAL (
                SELECT status, gcs_prefix, error FROM annotation_samples s
                WHERE s.cell_id = c.id ORDER BY cell_version DESC LIMIT 1) s ON true
            WHERE c.round_id = %s {acct_sql}
            ORDER BY c.image_name, c.iy, c.ix
        """, (round_id, *acct_vals))
        cells = []
        for c in cur.fetchall():
            d = dict(c)
            for k in ("id", "job_id", "account_id"):
                d[k] = str(d[k]) if d.get(k) else None
            d["updated_at"] = d["updated_at"].isoformat() if d.get("updated_at") else None
            for k in ("geom", "metrics", "points"):
                if isinstance(d.get(k), str):
                    d[k] = json.loads(d[k])
            cells.append(d)
        # Fracción dentro del AOI (descarga: se excluyen las < MIN_AOI_FRACTION_EXPORT)
        # y recálculo perezoso de métricas guardadas con otra distancia de emparejamiento.
        recomputed = 0
        for job_id in {c["job_id"] for c in cells}:
            jc = [c for c in cells if c["job_id"] == job_id]
            job = _ann._load_job(job_id)
            aoi = _ann._aoi_wkt(cur, job)
            fr = _aoi_fractions(cur, job_id, {c["id"]: c["wkt"] for c in jc if c.get("wkt")}, aoi)
            for c in jc:
                c["aoi_fraction"] = round(fr.get(c["id"], 1.0), 4)
                c["in_export"] = c["status"] == "lista" and c["aoi_fraction"] >= _met.MIN_AOI_FRACTION_EXPORT
                if c["status"] == "lista" and _met.metrics_stale(c["metrics"]):
                    try:
                        c["metrics"] = _compute_cell_metrics(cur, c, job, aoi)
                        cur.execute("UPDATE annotation_cells SET metrics = %s::jsonb WHERE id = %s", (json.dumps(c["metrics"]), c["id"]))
                        conn.commit(); recomputed += 1
                    except Exception:
                        conn.rollback()
        for c in cells:
            c.pop("wkt", None)
            if c["status"] != "lista":
                c["points"] = None   # el visor solo dibuja las listas
    finally:
        cur.close(); conn.close()
    listas = [c for c in cells if c["status"] == "lista"]
    outl = _met.density_outliers([{"id": c["id"], "job_id": c["job_id"], "ix": c["ix"], "iy": c["iy"],
                                   "n_ann": (c["metrics"] or {}).get("n_ann", c["n_points"])} for c in listas])
    for c in cells:
        c["density_outlier"] = c["id"] in outl
        c["thumb_url"] = _store.signed_url(f"{c['sample_prefix']}/thumb.png") if c.get("sample_status") == "ok" and c.get("sample_prefix") else None
    out = _round_out(rnd)
    out["model_name"] = m["name"] if m else None
    out["was_trained"] = bool(trainings)
    listas_ex = [c for c in listas if not c["in_export"]]
    return {"round": out, "trainings": trainings, "cells": cells, "training_bucket": TRAINING_BUCKET,
            "match_dist_m": _met.MATCH_DIST_M, "min_aoi_fraction_export": _met.MIN_AOI_FRACTION_EXPORT,
            "export_excluded": len(listas_ex), "metrics_recomputed": recomputed}


# ── Acciones de ronda ────────────────────────────────────────────────────────

@router.post("/rounds/{round_id}/close")
def close_round(round_id: str, ctx: AnnotatorContext = Depends(require_annotator)):
    _require_superadmin(ctx)
    conn = database.get_conn(); cur = conn.cursor()
    try:
        rnd = _load_round(cur, round_id, lock=True)
        if rnd["state"] != "en_curso":
            raise HTTPException(409, "Solo se puede cerrar una ronda en curso")
        cur.execute("SELECT count(*) AS n FROM annotation_cells WHERE round_id = %s AND status = 'lista'", (round_id,))
        if cur.fetchone()["n"] == 0:
            raise HTTPException(409, "La ronda no tiene celdas listas; no hay nada que cerrar")
        cur.execute("UPDATE annotation_rounds SET state = 'cerrada', closed_at = now(), closed_by = %s WHERE id = %s",
                    (ctx.clerk_id, round_id))
        new = _get_or_create_open_round(cur, str(rnd["model_id"]))
        # Lo que no está listo sigue su vida en la ronda nueva (con sus puntos)
        cur.execute("UPDATE annotation_cells SET round_id = %s WHERE round_id = %s AND status <> 'lista'",
                    (new["id"], round_id))
        moved = cur.rowcount
        conn.commit()
    finally:
        cur.close(); conn.close()
    return {"closed": round_id, "new_round": _round_out(new), "moved_cells": moved}


@router.post("/rounds/{round_id}/reopen")
def reopen_round(round_id: str, ctx: AnnotatorContext = Depends(require_annotator)):
    _require_superadmin(ctx)
    conn = database.get_conn(); cur = conn.cursor()
    try:
        rnd = _load_round(cur, round_id, lock=True)
        if rnd["state"] != "cerrada":
            raise HTTPException(409, "Solo se puede reabrir una ronda cerrada")
        if _was_trained(cur, round_id):
            raise HTTPException(409, "La ronda ya se usó para entrenar; no se puede reabrir")
        cur.execute("SELECT * FROM annotation_rounds WHERE model_id = %s AND state = 'en_curso' FOR UPDATE", (rnd["model_id"],))
        cur_open = cur.fetchone()
        if cur_open:
            cur.execute("SELECT count(*) AS n FROM annotation_cells WHERE round_id = %s AND status = 'lista'", (cur_open["id"],))
            if cur.fetchone()["n"] > 0:
                raise HTTPException(409, f"La ronda {cur_open['number']} en curso ya tiene celdas listas; cerrala o devolvé esas celdas a edición primero")
            # celdas en la ronda en curso que choquen con una de la reabierta (misma celda): queda la más nueva
            cur.execute("""
                DELETE FROM annotation_cells o USING annotation_cells n
                WHERE o.round_id = %s AND n.round_id = %s AND o.job_id = n.job_id AND o.ix = n.ix AND o.iy = n.iy
                  AND o.status <> 'lista'
            """, (round_id, cur_open["id"]))
            cur.execute("UPDATE annotation_cells SET round_id = %s WHERE round_id = %s", (round_id, cur_open["id"]))
            cur.execute("DELETE FROM annotation_rounds WHERE id = %s", (cur_open["id"],))
        cur.execute("UPDATE annotation_rounds SET state = 'en_curso', closed_at = NULL, closed_by = NULL WHERE id = %s", (round_id,))
        conn.commit()
    finally:
        cur.close(); conn.close()
    return {"reopened": round_id}


@router.post("/rounds/{round_id}/archive")
def archive_round(round_id: str, ctx: AnnotatorContext = Depends(require_annotator)):
    _require_superadmin(ctx)
    conn = database.get_conn(); cur = conn.cursor()
    try:
        rnd = _load_round(cur, round_id, lock=True)
        if rnd["state"] in ("en_curso", "en_entrenamiento"):
            raise HTTPException(409, "No se puede archivar una ronda en curso o en entrenamiento")
        cur.execute("UPDATE annotation_rounds SET state = 'archivada' WHERE id = %s", (round_id,))
        conn.commit()
    finally:
        cur.close(); conn.close()
    return {"archived": round_id}


class TrainingStart(BaseModel):
    note: Optional[str] = Field(default=None, max_length=4000)
    weights_version: Optional[str] = Field(default=None, max_length=200)


class TrainingUpdate(BaseModel):
    state: Optional[Literal["en_entrenamiento", "entrenada"]] = None
    note: Optional[str] = Field(default=None, max_length=4000)
    weights_version: Optional[str] = Field(default=None, max_length=200)
    result: Optional[str] = Field(default=None, max_length=8000)
    published: Optional[bool] = None


@router.post("/rounds/{round_id}/trainings")
def start_training(round_id: str, req: TrainingStart, ctx: AnnotatorContext = Depends(require_annotator)):
    _require_superadmin(ctx)
    conn = database.get_conn(); cur = conn.cursor()
    try:
        rnd = _load_round(cur, round_id, lock=True)
        if rnd["state"] not in ("cerrada", "entrenada"):
            raise HTTPException(409, "Primero cerrá la ronda")
        cur.execute("""INSERT INTO round_trainings (round_id, note, weights_version, created_by)
                       VALUES (%s, %s, %s, %s) RETURNING id""", (round_id, req.note, req.weights_version, ctx.clerk_id))
        tid = str(cur.fetchone()["id"])
        cur.execute("UPDATE annotation_rounds SET state = 'en_entrenamiento' WHERE id = %s", (round_id,))
        conn.commit()
    finally:
        cur.close(); conn.close()
    return {"training_id": tid}


@router.put("/trainings/{training_id}")
def update_training(training_id: str, req: TrainingUpdate, ctx: AnnotatorContext = Depends(require_annotator)):
    _require_superadmin(ctx)
    _uuid(training_id, "training_id")
    conn = database.get_conn(); cur = conn.cursor()
    try:
        cur.execute("SELECT * FROM round_trainings WHERE id = %s FOR UPDATE", (training_id,))
        t = cur.fetchone()
        if not t:
            raise HTTPException(404, "Entrenamiento no encontrado")
        sets, vals = [], []
        for k in ("state", "note", "weights_version", "result", "published"):
            v = getattr(req, k)
            if v is not None:
                sets.append(f"{k} = %s"); vals.append(v)
        if sets:
            cur.execute(f"UPDATE round_trainings SET {', '.join(sets)}, updated_at = now() WHERE id = %s", (*vals, training_id))
        if req.state == "entrenada":
            cur.execute("UPDATE annotation_rounds SET state = 'entrenada' WHERE id = %s AND state = 'en_entrenamiento'", (t["round_id"],))
        conn.commit()
    finally:
        cur.close(); conn.close()
    return {"ok": True}


# ── Muestras: al marcar una celda LISTA ──────────────────────────────────────

def _dispatch(endpoint: str, payload: dict):
    """Encola en el raster-worker. Las pruebas locales lo reemplazan por una
    llamada directa (SAMPLE_DISPATCH)."""
    from tasks import enqueue_annotation_task
    enqueue_annotation_task(endpoint, payload)


SAMPLE_DISPATCH = _dispatch

# Cloud Tasks rechaza tareas grandes ("400 Task size too large"): un AOI muy
# detallado (p. ej. Los Charabones) no entraba entero en el payload. Al worker
# solo le sirve el AOI alrededor de lo que recorta → se recorta a la zona de
# las celdas (+ margen) y, si igual quedara grande, se simplifica (≤ ~10 cm).
AOI_CLIP_MARGIN_DEG = 0.0003       # ≈ 30 m, sobra para el margen de contexto del recorte
AOI_PAYLOAD_MAX_CHARS = 200_000


def _clip_aoi(cur, aoi_wkt: Optional[str], region_wkts: list) -> Optional[str]:
    if not aoi_wkt or not region_wkts:
        return aoi_wkt
    cur.execute("""
        WITH r AS (SELECT ST_Expand(ST_Envelope(ST_Collect(ST_GeomFromText(w, 4326))), %s) AS g
                   FROM unnest(%s::text[]) w)
        SELECT ST_AsText(ST_CollectionExtract(ST_Intersection(ST_MakeValid(ST_GeomFromText(%s, 4326)), r.g), 3), 8) AS w FROM r
    """, (AOI_CLIP_MARGIN_DEG, list(region_wkts), aoi_wkt))
    w = cur.fetchone()["w"]
    for tol in (2e-7, 1e-6):
        if not w or len(w) <= AOI_PAYLOAD_MAX_CHARS:
            break
        cur.execute("SELECT ST_AsText(ST_SimplifyPreserveTopology(ST_GeomFromText(%s, 4326), %s), 8) AS w", (w, tol))
        w = cur.fetchone()["w"]
    return w


def _filter_in_aoi(cur, pts: list, aoi_wkt: Optional[str]) -> list:
    if not aoi_wkt or not pts:
        return pts
    cur.execute("""
        SELECT i FROM unnest(%s::float8[], %s::float8[]) WITH ORDINALITY AS t(x, y, i)
        WHERE ST_Intersects(ST_SetSRID(ST_MakePoint(x, y), 4326), ST_MakeValid(ST_GeomFromText(%s, 4326)))
    """, ([p[0] for p in pts], [p[1] for p in pts], aoi_wkt))
    keep = {int(r["i"]) - 1 for r in cur.fetchall()}
    return [p for i, p in enumerate(pts) if i in keep]


def _inner_flags(cur, pts_ll: list, cell_wkt: str) -> list:
    """True si el punto cae DENTRO de la celda (False = banda de borde)."""
    if not pts_ll:
        return []
    cur.execute("""
        SELECT i, ST_Intersects(ST_SetSRID(ST_MakePoint(x, y), 4326), ST_GeomFromText(%s, 4326)) AS inside
        FROM unnest(%s::float8[], %s::float8[]) WITH ORDINALITY AS t(x, y, i) ORDER BY i
    """, (cell_wkt, [p[0] for p in pts_ll], [p[1] for p in pts_ll]))
    return [bool(r["inside"]) for r in cur.fetchall()]


def _compute_cell_metrics(cur, c: dict, job: dict, aoi: Optional[str]) -> dict:
    """Métricas modelo vs anotación de una celda (c necesita points y wkt).
    Usa _met.MATCH_DIST_M (queda guardada en metrics.match_m)."""
    pts = c["points"] if isinstance(c["points"], list) else json.loads(c["points"] or "[]")
    # Modelo en la celda + banda de borde (para emparejar a través del borde)
    cur.execute("SELECT ST_AsText(ST_Buffer(ST_GeomFromText(%s, 4326)::geography, %s)::geometry) AS w",
                (c["wkt"], _met.BAND_M))
    band_wkt = cur.fetchone()["w"]
    prod = _ann._prod_points_in_cell(cur, job, band_wkt)
    prod_ll = _filter_in_aoi(cur, [(p["lon"], p["lat"]) for p in prod], aoi)
    ann_ll = _filter_in_aoi(cur, [(p["lon"], p["lat"]) for p in pts], aoi)
    pin, ain = _inner_flags(cur, prod_ll, c["wkt"]), _inner_flags(cur, ann_ll, c["wkt"])
    return _met.cell_metrics_band([p for p, f in zip(prod_ll, pin) if f], [p for p, f in zip(prod_ll, pin) if not f],
                                  [p for p, f in zip(ann_ll, ain) if f], [p for p, f in zip(ann_ll, ain) if not f],
                                  n_ann_total=len(pts))


def _aoi_fractions(cur, job_id: str, cell_wkts: dict, aoi: Optional[str]) -> dict:
    """{clave: fracción del área de la celda (tile completo) dentro del AOI}.
    Sin AOI → 1. Mismo cálculo que /grid (área en grados, celda chica)."""
    if not cell_wkts:
        return {}
    if not aoi:
        return {k: 1.0 for k in cell_wkts}
    keys = list(cell_wkts)
    cur.execute("""
        WITH a AS (SELECT ST_MakeValid(ST_GeomFromText(%s, 4326)) AS g)
        SELECT t.i, ST_Area(ST_Intersection(ST_GeomFromText(t.w, 4326), a.g)) / NULLIF(ST_Area(ST_GeomFromText(t.w, 4326)), 0) AS f
        FROM unnest(%s::text[]) WITH ORDINALITY AS t(w, i) CROSS JOIN a
    """, (aoi, [cell_wkts[k] for k in keys]))
    return {keys[int(r["i"]) - 1]: float(r["f"] or 0.0) for r in cur.fetchall()}


def handle_cell_ready(cell_id: str, force: bool = False) -> dict:
    """Métricas (modelo vs anotación, solo dentro del AOI) + muestra recortada.
    Nunca hace fallar el 'lista': cualquier error queda en annotation_samples."""
    conn = database.get_conn(); cur = conn.cursor()
    sample_id = None
    try:
        cur.execute("""
            SELECT c.*, ST_AsText(c.geom) AS wkt, r.number AS round_number, r.model_id AS r_model
            FROM annotation_cells c JOIN annotation_rounds r ON r.id = c.round_id WHERE c.id = %s
        """, (cell_id,))
        c = cur.fetchone()
        if not c or c["status"] != "lista":
            return {"skipped": True}
        c = dict(c)
        cur.execute("""INSERT INTO annotation_samples (cell_id, round_id, cell_version) VALUES (%s, %s, %s)
                       ON CONFLICT (cell_id, cell_version) DO UPDATE SET updated_at = now()
                       RETURNING id, status""", (cell_id, c["round_id"], c["version"]))
        srow = cur.fetchone(); sample_id = str(srow["id"])
        if srow["status"] == "ok" and not force:
            conn.commit(); return {"sample_id": sample_id, "status": "ok"}
        if force:
            cur.execute("UPDATE annotation_samples SET status = 'pending', error = NULL WHERE id = %s", (sample_id,))
        conn.commit()
        job = _ann._load_job(str(c["job_id"]))
        aoi = _ann._aoi_wkt(cur, job)
        grid = _ann._tile_grid(cur, job, aoi)
        pts = c["points"] if isinstance(c["points"], list) else json.loads(c["points"] or "[]")
        metrics = _compute_cell_metrics(cur, c, job, aoi)
        # Copas de las vecinas cerca del borde: también dibujan su disco en esta
        # muestra (como el Fase 0, que usa TODOS los puntos de la imagen), sin
        # duplicar las que ya marcó esta celda.
        neigh = _ann.neighbor_points(cur, c["round_id"], c["job_id"], c["ix"], c["iy"], c["wkt"])
        own_flags = _inner_flags(cur, [(p["lon"], p["lat"]) for p in pts], c["wkt"])
        merged = _met.dedupe_cross_cells(
            [{"lon": p["lon"], "lat": p["lat"], "cell": "self", "inner": f, "src": p.get("src", "new")} for p, f in zip(pts, own_flags)]
            + [{"lon": q["lon"], "lat": q["lat"], "cell": q["cell"], "inner": False, "src": "vecina"} for q in neigh])
        # las propias se quedan siempre (aunque la vecina tenga una igual adentro)
        sample_pts = [[p["lon"], p["lat"], p.get("src", "new")] for p in pts] + \
                     [[q["lon"], q["lat"], "vecina"] for q in merged if q["cell"] != "self"]
        cur.execute("UPDATE annotation_cells SET metrics = %s::jsonb WHERE id = %s", (json.dumps(metrics), cell_id))
        cur.execute("SELECT * FROM models WHERE id = %s", (c["model_id"],))
        m = dict(cur.fetchone() or {})
        folder = re.sub(r"[^A-Za-z0-9_-]+", "_", m.get("slug") or str(c["model_id"]))
        prefix = f"{folder}/ronda_{c['round_number']}/{str(c['job_id'])[:8]}_{c['ix']}_{c['iy']}_v{c['version']}"
        g = grid.to_dict()
        payload = {
            "sample_id": sample_id, "image_gcs_path": job.get("image_gcs_path"),
            "grid": {k: g[k] for k in ("epsg", "origin_x", "origin_y", "res_x", "res_y", "tile_size")},
            "ix": c["ix"], "iy": c["iy"], "points": sample_pts,
            "aoi_wkt": _clip_aoi(cur, aoi, [c["wkt"]]), "prefix": prefix,
            "meta": {"cell_id": cell_id, "cell_version": c["version"], "round_id": str(c["round_id"]),
                     "round_number": c["round_number"], "model_id": str(c["model_id"]), "model_slug": m.get("slug"),
                     "job_id": str(c["job_id"]), "image_id": c["image_id"], "image_name": c["image_name"],
                     "purpose": c["purpose"], "start_mode": c["start_mode"], "annotator": c["annotator"],
                     "metrics": {k: v for k, v in metrics.items() if k != "prod"}},
        }
        conn.commit()
        if not job.get("image_gcs_path"):
            raise RuntimeError("la imagen original del job ya no existe")
        SAMPLE_DISPATCH("/annotation/sample", payload)
        return {"sample_id": sample_id, "status": "pending", "metrics": metrics}
    except Exception as e:
        conn.rollback()
        if sample_id:
            cur.execute("UPDATE annotation_samples SET status = 'error', error = %s, updated_at = now() WHERE id = %s",
                        (f"no se pudo encolar el recorte: {e}"[:500], sample_id))
            conn.commit()
        return {"sample_id": sample_id, "status": "error", "error": str(e)}
    finally:
        cur.close(); conn.close()


@router.post("/rounds/{round_id}/samples/retry")
def retry_samples(round_id: str, ctx: AnnotatorContext = Depends(require_annotator)):
    _require_superadmin(ctx)
    conn = database.get_conn(); cur = conn.cursor()
    try:
        _load_round(cur, round_id)
        cur.execute("""
            SELECT c.id FROM annotation_cells c
            LEFT JOIN LATERAL (SELECT status FROM annotation_samples s WHERE s.cell_id = c.id
                               ORDER BY cell_version DESC LIMIT 1) s ON true
            WHERE c.round_id = %s AND c.status = 'lista' AND COALESCE(s.status, 'pending') <> 'ok'
        """, (round_id,))
        ids = [str(r["id"]) for r in cur.fetchall()]
    finally:
        cur.close(); conn.close()
    res = [handle_cell_ready(i, force=True) for i in ids]
    return {"retried": len(ids), "errors": sum(1 for r in res if r.get("status") == "error")}


@router.get("/_store/{path:path}")
def local_store_file(path: str):
    """Solo en pruebas locales (TRAINING_STORE_DIR): sirve las muestras."""
    if not _store.is_local() or ".." in path:
        raise HTTPException(404, "no disponible")
    full = os.path.join(_store.LOCAL_DIR, path)
    if not os.path.isfile(full):
        raise HTTPException(404, "no existe")
    return FileResponse(full)


# ── Descargar ronda (se arma en el raster-worker) ────────────────────────────

def _export_out(row) -> dict:
    if not row:
        return {"status": "none"}
    d = {"status": row["status"], "error": row["error"],
         "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None}
    if row["status"] == "ok" and row["gcs_key"]:
        d["url"] = _store.signed_url(row["gcs_key"], hours=24 * 7 - 1, download_name=os.path.basename(row["gcs_key"]))
    return d


@router.get("/rounds/{round_id}/download")
def download_status(round_id: str, format: Literal["qgis", "npy"], ctx: AnnotatorContext = Depends(require_annotator)):
    _uuid(round_id, "round_id")
    conn = database.get_conn(); cur = conn.cursor()
    try:
        cur.execute("SELECT * FROM annotation_exports WHERE round_id = %s AND format = %s", (round_id, format))
        row = cur.fetchone()
        # Zip vencido (tmp/ se borra a los 7 días) o ronda cambiada después de
        # armarlo (reabierta / vuelta a cerrar / celdas editadas): no devolver
        # el link viejo, que el visor ofrezca generar uno nuevo.
        if row and row["status"] == "ok":
            cur.execute("""
                SELECT (now() - %s::timestamptz) > interval '6 days 12 hours'
                    OR COALESCE((SELECT closed_at FROM annotation_rounds WHERE id = %s) > %s::timestamptz, false)
                    OR EXISTS (SELECT 1 FROM annotation_cells WHERE round_id = %s AND updated_at > %s::timestamptz) AS stale
            """, (row["updated_at"], round_id, row["updated_at"], round_id, row["updated_at"]))
            if cur.fetchone()["stale"]:
                return {"status": "none", "expired": True}
        return _export_out(row)
    finally:
        cur.close(); conn.close()


@router.post("/rounds/{round_id}/download")
def download_build(round_id: str, format: Literal["qgis", "npy"], ctx: AnnotatorContext = Depends(require_annotator)):
    """Encola el armado del zip. Solo rondas cerradas o posteriores (contenido
    congelado). El zip va a tmp/ del bucket (se borra a los 7 días)."""
    _require_superadmin(ctx)
    conn = database.get_conn(); cur = conn.cursor()
    try:
        rnd = _load_round(cur, round_id)
        if rnd["state"] == "en_curso":
            raise HTTPException(409, "Cerrá la ronda antes de descargarla")
        # sample_*: último recorte OK guardado de la celda (gs://timbermap-training);
        # se usa si la imagen original del job ya no existe.
        cur.execute("""
            SELECT c.id, c.job_id, c.ix, c.iy, c.purpose, c.points, c.image_name, ST_AsText(c.geom) AS wkt,
                   s.gcs_prefix AS sample_prefix, s.cell_version AS sample_version
            FROM annotation_cells c
            LEFT JOIN LATERAL (SELECT gcs_prefix, cell_version FROM annotation_samples s
                               WHERE s.cell_id = c.id AND s.status = 'ok' AND s.gcs_prefix IS NOT NULL
                               ORDER BY cell_version DESC LIMIT 1) s ON true
            WHERE c.round_id = %s AND c.status = 'lista' ORDER BY c.image_name, c.job_id, c.iy, c.ix
        """, (round_id,))
        rows = cur.fetchall()
        if not rows:
            raise HTTPException(409, "La ronda no tiene celdas listas")
        by_job: dict = {}
        for r in rows:
            by_job.setdefault(str(r["job_id"]), []).append(r)
        images = []
        excluded = []
        for job_id, all_cells in by_job.items():
            # Imagen o AOI borrados por el cliente: no frenar toda la descarga.
            try:
                job = _ann._load_job(job_id)
            except HTTPException:
                job = {"id": job_id}
            try:
                aoi = _ann._aoi_wkt(cur, job) if job.get("input_params") is not None or job.get("input_vector_id") else None
            except HTTPException:
                conn.rollback(); aoi = None
            g = None
            if job.get("image_gcs_path"):
                try:
                    g = _ann._tile_grid(cur, job, aoi).to_dict()
                except HTTPException:
                    conn.rollback(); g = None
            missing = not job.get("image_gcs_path") or g is None
            # Celdas con < MIN_AOI_FRACTION_EXPORT dentro del AOI: fuera de la descarga
            fr = _aoi_fractions(cur, job_id, {(cc["ix"], cc["iy"]): cc["wkt"] for cc in all_cells}, aoi)
            cells = [cc for cc in all_cells if fr[(cc["ix"], cc["iy"])] >= _met.MIN_AOI_FRACTION_EXPORT]
            out_cells = [cc for cc in all_cells if fr[(cc["ix"], cc["iy"])] < _met.MIN_AOI_FRACTION_EXPORT]
            excluded += [{"job_id": job_id, "image_name": cc["image_name"], "ix": cc["ix"], "iy": cc["iy"],
                          "reason": "menos del 50 % dentro del AOI", "aoi_fraction": round(fr[(cc["ix"], cc["iy"])], 4)}
                         for cc in out_cells]
            if missing:
                lost = [cc for cc in cells if not cc["sample_prefix"]]
                excluded += [{"job_id": job_id, "image_name": cc["image_name"], "ix": cc["ix"], "iy": cc["iy"],
                              "reason": "imagen original borrada y sin recorte guardado"} for cc in lost]
                cells = [cc for cc in cells if cc["sample_prefix"]]
                out_cells = out_cells + lost
            if not cells:
                continue
            # Puntos de todas las celdas listas (adentro + banda de borde), sin
            # repetir una copa del borde marcada en dos celdas (queda la interior).
            allp = []
            for cc in all_cells:
                cp = cc["points"] if isinstance(cc["points"], list) else json.loads(cc["points"] or "[]")
                flags = _inner_flags(cur, [(p["lon"], p["lat"]) for p in cp], cc["wkt"])
                allp += [{"lon": p["lon"], "lat": p["lat"], "cell": (cc["ix"], cc["iy"]), "inner": f} for p, f in zip(cp, flags)]
            kept = _met.dedupe_cross_cells(allp)
            # Las copas anotadas en una celda excluida que está pegada a una
            # incluida siguen dibujando su disco en el borde de esa (como el
            # Fase 0, que usa todos los puntos de la imagen): se pasan a la
            # incluida vecina si caen a ≤ BAND_M de ella.
            inc = {(cc["ix"], cc["iy"]): cc for cc in cells}
            extra: dict = {}
            for p in kept:
                if p["cell"] in inc:
                    continue
                ex, ey = p["cell"]
                for k in sorted(inc, key=lambda k: max(abs(k[0] - ex), abs(k[1] - ey))):
                    if max(abs(k[0] - ex), abs(k[1] - ey)) > 1:
                        break
                    cur.execute("SELECT ST_DWithin(ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, ST_GeomFromText(%s, 4326)::geography, %s) AS n",
                                (p["lon"], p["lat"], inc[k]["wkt"], _met.BAND_M))
                    if cur.fetchone()["n"]:
                        extra.setdefault(k, []).append([p["lon"], p["lat"]]); break
            images.append({"job_id": job_id, "image_name": job.get("image_name") or cells[0]["image_name"],
                           "missing_image": missing,
                           "image_gcs_path": job.get("image_gcs_path"), "aoi_wkt": _clip_aoi(cur, aoi, [cc["wkt"] for cc in cells]),
                           "grid": {k: g[k] for k in ("epsg", "origin_x", "origin_y", "res_x", "res_y", "tile_size")} if g else None,
                           "dedup_removed": len(allp) - len(kept),
                           "excluded_cells": len(out_cells),
                           "cells": [{"ix": cc["ix"], "iy": cc["iy"], "purpose": cc["purpose"],
                                      "points": [[p["lon"], p["lat"]] for p in kept if p["cell"] == (cc["ix"], cc["iy"])]
                                                + extra.get((cc["ix"], cc["iy"]), []),
                                      "sample_prefix": cc["sample_prefix"], "sample_version": cc["sample_version"]}
                                     for cc in cells]})
        if not images:
            raise HTTPException(409, f"No hay celdas para descargar: todas tienen menos de {int(_met.MIN_AOI_FRACTION_EXPORT * 100)} % "
                                     "dentro del AOI o su imagen original se borró sin recorte guardado")
        cur.execute("SELECT * FROM models WHERE id = %s", (rnd["model_id"],))
        m = dict(cur.fetchone() or {})
        folder = re.sub(r"[^A-Za-z0-9_-]+", "_", m.get("slug") or str(rnd["model_id"]))
        from datetime import datetime as _dt
        key = f"tmp/exports/{folder}_ronda_{rnd['number']}_{format}_{_dt.utcnow().strftime('%Y%m%d_%H%M%S')}.zip"
        cur.execute("""INSERT INTO annotation_exports (round_id, format, status, created_by) VALUES (%s, %s, 'pending', %s)
                       ON CONFLICT (round_id, format) DO UPDATE SET status = 'pending', error = NULL, gcs_key = NULL,
                         created_by = EXCLUDED.created_by, updated_at = now() RETURNING id""", (round_id, format, ctx.clerk_id))
        export_id = str(cur.fetchone()["id"])
        conn.commit()
        payload = {"export_id": export_id, "format": format, "round_number": rnd["number"], "model": m.get("name"),
                   "key": key, "images": images, "excluded_cells": excluded,
                   "min_aoi_fraction_export": _met.MIN_AOI_FRACTION_EXPORT}
        try:
            SAMPLE_DISPATCH("/annotation/export", payload)
        except Exception as e:
            cur.execute("UPDATE annotation_exports SET status = 'error', error = %s WHERE id = %s",
                        (f"no se pudo encolar: {e}"[:500], export_id))
            conn.commit()
        cur.execute("SELECT * FROM annotation_exports WHERE id = %s", (export_id,))
        return dict(_export_out(cur.fetchone()), excluded=len(excluded))
    finally:
        cur.close(); conn.close()
