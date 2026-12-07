"""
Smoke test LOCAL de los endpoints /annotation contra un Postgres+PostGIS
efímero (nunca contra prod). Arma un esquema mínimo con las columnas que usa
annotation.py, un GeoTIFF sintético + puntos de "producción", y corre los
endpoints con TestClient. La grilla esperada se calcula con las funciones
REALES del ml-worker (resample_to_gsd_if_needed + clip_raster_to_vector).

Uso:
    DB_HOST=127.0.0.1 DB_PORT=55432 DB_USER=postgres DB_NAME=timbermap \
        python3 apps/api/tests/smoke_annotation_local.py
"""
import io
import json
import math
import os
import shutil
import sys
import tempfile
import types
import uuid

import numpy as np
import rasterio
from rasterio.transform import from_origin

assert os.getenv("DB_HOST") in ("127.0.0.1", "localhost"), "Solo contra una DB local"

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(HERE, "..", "..", "..", "workers", "ml"))

import psycopg2  # noqa: E402
import database  # noqa: E402
import annotation  # noqa: E402
import geo_utils  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

# superadmin.py arrastra Clerk/GCS; para el smoke alcanza un stub.
sys.modules["superadmin"] = types.SimpleNamespace(
    resolve_job_input_layer=lambda job_id: {"id": "input-x", "type": "raster", "cog_url": "https://example/cog.tif", "bbox": None})

raw = psycopg2.connect(host=os.environ["DB_HOST"], port=os.environ["DB_PORT"],
                       user=os.environ["DB_USER"], dbname=os.environ["DB_NAME"])
raw.autocommit = True
c = raw.cursor()
c.execute("""
DROP TABLE IF EXISTS annotation_cells, annotation_rounds, job_outputs, jobs, images, models, users, accounts CASCADE;
DROP SCHEMA IF EXISTS job_vectors CASCADE; CREATE SCHEMA job_vectors;
CREATE TABLE accounts (id uuid PRIMARY KEY DEFAULT gen_random_uuid());
CREATE TABLE users (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), clerk_id text UNIQUE, email text,
                    username text, account_id uuid REFERENCES accounts(id), is_superadmin boolean DEFAULT false);
CREATE TABLE models (id uuid PRIMARY KEY, name text, pipeline_type text, inference_config jsonb, required_gsd_cm float);
CREATE TABLE images (id uuid PRIMARY KEY, owner_id uuid, filename text, gcs_path text, has_display_cog boolean,
                     bbox_minx float, bbox_miny float, bbox_maxx float, bbox_maxy float);
CREATE TABLE jobs (id uuid PRIMARY KEY, owner_id uuid, status text, model_id uuid, input_image_id uuid,
                   input_vector_id uuid, input_params jsonb, input_ref jsonb, summary jsonb,
                   created_at timestamptz DEFAULT now(), finished_at timestamptz, deleted_at timestamptz);
CREATE TABLE job_outputs (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), job_id uuid, output_type text,
                          gcs_path text, epsg int, created_at timestamptz DEFAULT now());
""")

acc_admin, acc_client = str(uuid.uuid4()), str(uuid.uuid4())
c.execute("INSERT INTO accounts VALUES (%s),(%s)", (acc_admin, acc_client))
c.execute("INSERT INTO users (clerk_id, username, account_id, is_superadmin) VALUES ('admin', 'admin', %s, true) ", (acc_admin,))
c.execute("INSERT INTO users (clerk_id, username, email, account_id) VALUES ('cliente', 'planemdp', 'plane@mdp.uy', %s) RETURNING id", (acc_client,))
client_uid = c.fetchone()[0]
MODEL = "dfa7c522-faf0-465d-bf8a-ba585c66eaf1"
c.execute("INSERT INTO models VALUES (%s, 'Conteo 12 Meses MdP', 'blob_detection', '{\"tile_size\": 250}', 10)", (MODEL,))

# ── Raster sintético UTM 21S a 8 cm (fuerza remuestreo a 10 cm) ──
tmp = os.getenv("SMOKE_WORKDIR") or tempfile.mkdtemp()
os.makedirs(tmp, exist_ok=True)
tif = os.path.join(tmp, "orto.tif")
with rasterio.open(tif, "w", driver="GTiff", width=6000, height=5000, count=3, dtype="uint8",
                   crs="EPSG:32721", transform=from_origin(443000.0, 6414500.0, 0.08, 0.08)) as d:
    d.write(np.zeros((3, 5000, 6000), dtype=np.uint8))
AOI = {"type": "Polygon", "coordinates": [[
    [-57.6012, -32.4021], [-57.5978, -32.4019], [-57.5975, -32.4049],
    [-57.6009, -32.4052], [-57.6012, -32.4021]]]}

# Grilla verdadera según el worker
cwd = os.getcwd(); os.chdir(tmp)
res, _ = geo_utils.resample_to_gsd_if_needed(tif, 10, "smoke_ann")
gj = os.path.join(tmp, "aoi.geojson"); json.dump(AOI, open(gj, "w"))
shp = geo_utils.geojson_to_shp(gj, "smoke_ann")
clipped = geo_utils.clip_raster_to_vector(res, shp, "smoke_ann")
os.chdir(cwd)
with rasterio.open(clipped) as s:
    T, W, H = s.transform, s.width, s.height
print(f"worker: origen=({T.c:.3f},{T.f:.3f}) res={T.a:.6f} {W}x{H}")

# Puntos de "producción": 3 por tile en coordenadas UTM
rng = np.random.default_rng(0)
pts = []
for iy in range(0, H, 250):
    for ix in range(0, W, 250):
        for _ in range(3):
            px, py = ix + rng.uniform(5, 245), iy + rng.uniform(5, 245)
            pts.append((T.c + px * T.a, T.f + py * T.e))
c.execute('CREATE TABLE job_vectors.pts_smoke (geometry geometry(Point, 32721))')
c.executemany("INSERT INTO job_vectors.pts_smoke VALUES (ST_SetSRID(ST_MakePoint(%s, %s), 32721))", pts)

IMG, JOB = str(uuid.uuid4()), str(uuid.uuid4())
from rasterio.warp import transform_bounds
with rasterio.open(tif) as s_:
    bb = transform_bounds(s_.crs, "EPSG:4326", *s_.bounds)
c.execute("INSERT INTO images VALUES (%s, %s, 'orto.tif', %s, true, %s, %s, %s, %s)", (IMG, client_uid, f"users/cliente/rasters/{IMG}.tif", *bb))
c.execute("INSERT INTO jobs (id, owner_id, status, model_id, input_image_id, input_vector_id, input_params, input_ref, summary) VALUES (%s, %s, 'done', %s, %s, NULL, %s, NULL, '{\"count\": 1}')",
          (JOB, client_uid, MODEL, IMG, json.dumps({"aoi_geojson": AOI})))
c.execute("INSERT INTO job_outputs (job_id, output_type, gcs_path, epsg) VALUES (%s, 'points_tiles', 'pts_smoke', 32721)", (JOB,))


def local_reader(_path):
    def rr(off, n):
        with open(tif, "rb") as f:
            f.seek(off); return f.read(n)
    return rr


annotation._gcs_range_reader = local_reader

import annotation_round, training_store
# Etapa 2: el raster-worker REAL (annotation_samples) corre en proceso y guarda en una carpeta local
sys.path.insert(0, os.path.join(HERE, "..", "..", "..", "workers", "raster"))
import annotation_samples as worker_samples
STORE = os.path.join(tmp, "store"); os.makedirs(STORE, exist_ok=True)
worker_samples.STORE_DIR = STORE; training_store.LOCAL_DIR = STORE
def _worker_conn():
    return psycopg2.connect(host=os.environ["DB_HOST"], port=os.environ["DB_PORT"], user=os.environ["DB_USER"], dbname=os.environ["DB_NAME"])
DISPATCHED = []
def _dispatch_inline(endpoint, payload):
    DISPATCHED.append((endpoint, payload["sample_id"] if "sample_id" in payload else payload.get("export_id")))
    payload = dict(payload, src=tif)       # el original sintético en vez de /vsigs/
    if endpoint == "/annotation/sample":
        worker_samples.process_sample_request(payload, _worker_conn)
    else:
        worker_samples.process_export_request(payload, _worker_conn)
annotation_round.SAMPLE_DISPATCH = _dispatch_inline
app = FastAPI(); app.include_router(annotation.router); app.include_router(annotation_round.router)
cl = TestClient(app)
A = {"x-clerk-id": "admin"}
ok = 0


def check(cond, msg):
    global ok
    assert cond, msg
    ok += 1
    print("  ✓", msg)


r = cl.get(f"/annotation/grid?job_id={JOB}", headers={"x-clerk-id": "cliente"})
check(r.status_code == 403, "no-superadmin recibe 403")

r = cl.get(f"/annotation/job?job_id={JOB}", headers=A)
check(r.status_code == 200 and r.json()["round"]["number"] == 1, "/job crea ronda 1 en_curso")

r = cl.get(f"/annotation/grid?job_id={JOB}", headers=A)
g = r.json()
check(r.status_code == 200, f"/grid 200 ({len(g['features'])} celdas, fuente={g['grid']['source']})")
gr = g["grid"]
check(abs(gr["origin_x"] - T.c) < 1e-3 * abs(T.a) and abs(gr["origin_y"] - T.f) < 1e-3 * abs(T.a)
      and gr["width"] == W and gr["height"] == H, "grilla de la API == grilla del worker (origen, tamaño)")
check(gr["resampled"] is True, "detecta que el worker remuestreó 8cm → 10cm")
check(all(f["properties"]["status"] == "sin_revisar" for f in g["features"]), "todas sin_revisar")
check(0 < len(g["features"]) < gr["ncols"] * gr["nrows"], f"celdas recortadas al AOI ({len(g['features'])} de {gr['ncols'] * gr['nrows']})")
# AOI que se sale de la imagen: simular una imagen que cubre solo la mitad oeste del AOI
c.execute("UPDATE images SET bbox_minx=-57.61, bbox_miny=-32.41, bbox_maxx=-57.5993, bbox_maxy=-32.40 WHERE id=%s", (IMG,))
n_half = len(cl.get(f"/annotation/grid?job_id={JOB}", headers=A).json()["features"])
c.execute("UPDATE images SET bbox_minx=%s, bbox_miny=%s, bbox_maxx=%s, bbox_maxy=%s WHERE id=%s", (*bb, IMG))
check(0 < n_half < len(g["features"]), f"AOI ∩ huella de la imagen recorta celdas ({n_half} de {len(g['features'])})")

ix, iy = (lambda f: (f['properties']['ix'], f['properties']['iy']))(g['features'][len(g['features']) // 2])
r = cl.get(f"/annotation/cells?job_id={JOB}&ix={ix}&iy={iy}", headers=A)
cell = r.json()
check(r.status_code == 200 and cell["points"] is None and cell["version"] == 0, "/cells crea celda vacía")
check(len(cell["prod_points"]) == 3, f"prod_points dentro del tile = 3 (got {len(cell['prod_points'])})")

new_pts = cell["prod_points"][:2] + [{"lon": -57.599, "lat": -32.403, "src": "new"}]
r = cl.put(f"/annotation/cells/{cell['id']}", headers=A,
           json={"version": 0, "points": new_pts, "start_mode": "modelo", "purpose": "control"})
u = r.json()
check(r.status_code == 200 and u["status"] == "en_edicion" and u["version"] == 1, "PUT guarda y pasa a en_edicion")
check(u["n_added"] == 1 and u["n_deleted"] == 1, "conteo agregados/borrados vs prod")

r = cl.put(f"/annotation/cells/{cell['id']}", headers=A, json={"version": 0, "points": []})
check(r.status_code == 409 and "current" in r.json()["detail"], "PUT con versión vieja → 409 con estado actual")

r = cl.post(f"/annotation/cells/{cell['id']}/ready", headers=A)
check(r.status_code == 200 and r.json()["status"] == "lista", "ready → lista")
# ── Etapa 2 (b): muestra recortada + métricas al marcar lista ──
c.execute("SELECT status, gcs_prefix, error FROM annotation_samples WHERE cell_id = %s", (cell["id"],))
srow = c.fetchone()
check(srow and srow[0] == "ok", f"muestra recortada en el raster-worker ({srow})")
for fn in ("cell.tif", "mask.tif", "thumb.png", "points.geojson", "meta.json", "input_array_3bands_v2.npy", "output_array_3bands_v2.npy", "valid_array_3bands_v2.npy"):
    assert os.path.exists(os.path.join(STORE, srow[1], fn)), fn
check(True, f"archivos de la muestra en {srow[1]}/ (tif, máscara, miniatura, geojson, meta, 3 npy)")
c.execute("SELECT metrics FROM annotation_cells WHERE id = %s", (cell["id"],))
mt = c.fetchone()[0]
# la 3.ª copa "agregada" del test está en una coordenada fija FUERA de la celda: desde la etapa 2
# (borde) solo cuentan las de adentro → 2 anotadas adentro, ambas del modelo → R = 1
check(mt["n_prod"] == 3 and mt["n_ann"] == 2 and mt["tp_prod"] == 2 and mt["precision"] == round(2 / 3, 4) and mt["recall"] == 1.0,
      f"métricas modelo vs anotación, solo copas de adentro (P {mt['precision']}, R {mt['recall']})")
with rasterio.open(os.path.join(STORE, srow[1], "cell.tif")) as cs:
    tx = cs.transform
check(abs(tx.c - (T.c + ix * 250 * T.a)) < 1e-6 and abs(tx.f - (T.f + iy * 250 * T.e)) < 1e-6 and cs.width == 250,
      "cell.tif alineado exacto a la celda de la grilla del modelo")

r = cl.get(f"/annotation/grid?job_id={JOB}", headers=A)
st = {f["properties"]["key"]: f["properties"] for f in r.json()["features"]}
check(st[f"{ix}_{iy}"]["status"] == "lista" and st[f"{ix}_{iy}"]["purpose"] == "control", "grid refleja estado/propósito")

r = cl.get(f"/annotation/rounds?model_id={MODEL}", headers=A)
rd = r.json()
check(rd["rounds"][0]["n_lista"] == 1 and rd["rounds"][0]["n_lista_control"] == 1
      and len(rd["open_round_cells"]) == 1, "/rounds cuenta por estado y lista celdas")

# ── 1c: descartar / reabrir y migración del CHECK de status ──
f2 = g["features"][len(g["features"]) // 3]["properties"]
c2 = cl.get(f"/annotation/cells?job_id={JOB}&ix={f2['ix']}&iy={f2['iy']}", headers=A).json()
cl.put(f"/annotation/cells/{c2['id']}", headers=A, json={"version": 0, "points": c2["prod_points"][:1], "start_mode": "modelo"})
r = cl.post(f"/annotation/cells/{c2['id']}/discard", headers=A)
check(r.status_code == 200 and r.json()["status"] == "descartada" and len(r.json()["points"]) == 1,
      "descartar → status descartada, conserva los puntos")
rd2 = cl.get(f"/annotation/rounds?model_id={MODEL}", headers=A).json()["rounds"][0]
check(rd2["n_descartada"] == 1 and rd2["n_lista"] == 1 and rd2["total_added"] == 1 and rd2["total_deleted"] == 1,
      "/rounds: descartada contada aparte; totales solo de celdas listas")
r = cl.put(f"/annotation/cells/{c2['id']}", headers=A, json={"version": r.json()["version"], "status": "en_edicion"})
check(r.status_code == 200 and r.json()["status"] == "en_edicion", "reabrir (PUT status en_edicion)")
# Tabla creada con el CHECK de etapa 1 (sin 'descartada') → la migración lo reemplaza
c.execute("ALTER TABLE annotation_cells DROP CONSTRAINT IF EXISTS annotation_cells_status_check")
c.execute("""DO $$ DECLARE r record; BEGIN FOR r IN SELECT conname FROM pg_constraint WHERE conrelid='annotation_cells'::regclass
             AND contype='c' AND pg_get_constraintdef(oid) LIKE '%sin_revisar%' LOOP
             EXECUTE format('ALTER TABLE annotation_cells DROP CONSTRAINT %I', r.conname); END LOOP; END $$""")
c.execute("ALTER TABLE annotation_cells ADD CONSTRAINT annotation_cells_status_check1 CHECK (status IN ('sin_revisar','en_edicion','lista'))")
annotation._tables_ensured = False
r = cl.post(f"/annotation/cells/{c2['id']}/discard", headers=A)
check(r.status_code == 200 and r.json()["status"] == "descartada", "migración idempotente: tabla de etapa 1 acepta 'descartada'")
annotation._tables_ensured = False
cl.get(f"/annotation/rounds?model_id={MODEL}", headers=A)
c.execute("SELECT count(*) FROM pg_constraint WHERE conrelid='annotation_cells'::regclass AND contype='c' AND pg_get_constraintdef(oid) LIKE '%sin_revisar%'")
check(c.fetchone()[0] == 1, "re-ejecutar la migración no duplica el CHECK")

# ── 1c: sección Anotación del menú ──
check(cl.get("/annotation/me", headers=A).json()["can_annotate"] is True
      and cl.get("/annotation/me", headers={"x-clerk-id": "cliente"}).json()["can_annotate"] is False
      and cl.get("/annotation/me").status_code == 200, "/me: superadmin sí, cliente no, sin header 200")
check(cl.get("/annotation/jobs", headers={"x-clerk-id": "cliente"}).status_code == 403, "/jobs: no-superadmin → 403")
jl = cl.get("/annotation/jobs", headers=A).json()
j1 = next(x for x in jl["jobs"] if x["id"] == JOB)
check(j1["owner_label"] == "plane@mdp.uy" and j1["n_cells"] == len(g["features"]) and j1["n_lista"] == 1 and j1["n_descartada"] == 1,
      f"/jobs: dueño, total de celdas ({j1['n_cells']}) y progreso (lista 1, descartada 1)")
check(len(jl["models"]) == 1 and len(jl["accounts"]) == 1, "/jobs: facetas de modelo y cuenta")
check(len(cl.get("/annotation/jobs?q=orto", headers=A).json()["jobs"]) >= 1 and
      len(cl.get("/annotation/jobs?q=zzz", headers=A).json()["jobs"]) == 0 and
      len(cl.get(f"/annotation/jobs?account_id={acc_admin}", headers=A).json()["jobs"]) == 0 and
      len(cl.get("/annotation/jobs?date_from=2000-01-01&date_to=2099-01-01", headers=A).json()["jobs"]) >= 1,
      "/jobs: filtros por texto, cuenta y fecha")
ov = cl.get("/annotation/overview", headers=A).json()["rounds"][0]
check(ov["model_name"] == "Conteo 12 Meses MdP" and ov["n_lista"] == 1 and ov["n_descartada"] == 1 and ov["n_jobs"] == 1,
      "/overview: rondas de todos los modelos con progreso")

# Job nuevo con summary.tile_grid (ml-worker actualizado) → usa la grilla guardada
JOB2 = str(uuid.uuid4())
tg = {"epsg": 32721, "origin_x": T.c, "origin_y": T.f, "res_x": T.a, "res_y": -T.e, "width": W, "height": H, "tile_size": 250}
c.execute("INSERT INTO jobs (id, owner_id, status, model_id, input_image_id, input_vector_id, input_params, input_ref, summary) VALUES (%s, %s, 'done', %s, %s, NULL, %s, NULL, %s)",
          (JOB2, client_uid, MODEL, IMG, json.dumps({"aoi_geojson": AOI}), json.dumps({"tile_grid": tg})))
r = cl.get(f"/annotation/grid?job_id={JOB2}", headers=A)
check(r.status_code == 200 and r.json()["grid"]["source"] == "summary"
      and len(r.json()["features"]) == len(g["features"]), "summary.tile_grid → misma grilla, fuente=summary")

# ── 1d: conteo por celda + sugerencias + tiles de puntos ──
c.execute("INSERT INTO job_outputs (job_id, output_type, gcs_path, epsg) VALUES (%s, 'points_tiles', 'pts_smoke', 32721)", (JOB2,))
c.execute("CREATE INDEX IF NOT EXISTS pts_smoke_gix ON job_vectors.pts_smoke USING gist (geometry)")
def _tile_center(ix, iy):
    return (T.c + (ix * 250 + 125) * T.a, T.f + (iy * 250 + 125) * T.e)
hot, empty = (5, 5), (8, 8)
hx, hy = _tile_center(*hot)
c.executemany("INSERT INTO job_vectors.pts_smoke VALUES (ST_SetSRID(ST_MakePoint(%s, %s), 32721))",
              [(hx + i * 0.3, hy) for i in range(20)])
ex, ey = _tile_center(*empty)
c.execute("DELETE FROM job_vectors.pts_smoke WHERE ST_DWithin(geometry, ST_SetSRID(ST_MakePoint(%s, %s), 32721), 13)", (ex, ey))
annotation._grid_cache.clear()
g2 = cl.get(f"/annotation/grid?job_id={JOB2}", headers=A).json()
props = {f["properties"]["key"]: f["properties"] for f in g2["features"]}
check(props["5_5"]["n_model"] == 23 and props["5_5"]["flag"] == "alto", f"conteo por celda + marca 'alto' (5,5: {props['5_5']['n_model']} copas)")
check(props["8_8"]["n_model"] == 0 and props["8_8"]["flag"] == "vacia", "celda sin copas rodeada de llenas → 'vacia'")
sug = [(x["ix"], x["iy"]) for x in g2["suggested"]]
check(sug[0] == (8, 8) and (5, 5) in sug and len(sug) <= 20, f"lista de sugeridas ordenada ({len(sug)}: {sug[:4]})")
check(g2["model_total"] == sum(p["n_model"] or 0 for p in props.values()) or g2["model_total"] >= 600, f"total del modelo {g2['model_total']}")
c.execute("SELECT cell_counts IS NOT NULL FROM annotation_job_grid WHERE job_id=%s", (JOB2,))
check(c.fetchone()[0], "conteos cacheados en annotation_job_grid")
import math as _m
def _xyz(lon, lat, z):
    n = 2 ** z
    return z, int((lon + 180) / 360 * n), int((1 - _m.asinh(_m.tan(_m.radians(lat))) / _m.pi) / 2 * n)
f0 = g2["features"][len(g2["features"]) // 2]["geometry"]["coordinates"][0][0]
z, tx, ty = _xyz(f0[0], f0[1], 17)
r = cl.get(f"/annotation/jobs/{JOB2}/points/{z}/{tx}/{ty}?clerk_id=admin")
check(r.status_code == 200 and r.headers["content-type"] == "application/x-protobuf" and len(r.content) > 20,
      f"tiles de puntos del modelo (MVT z17: {len(r.content)} bytes)")
check(cl.get(f"/annotation/jobs/{JOB2}/points/{z}/{tx}/{ty}?clerk_id=cliente").status_code == 403, "tiles: no-superadmin → 403")
check(cl.get(f"/annotation/jobs/{JOB2}/points/10/1/1?clerk_id=admin").status_code == 204, "tiles: zoom muy bajo → vacío (204)")

c.execute("UPDATE jobs SET status='running' WHERE id=%s", (JOB2,))
r = cl.get(f"/annotation/grid?job_id={JOB2}", headers=A)
check(r.status_code == 409, "job no terminado → 409")

# ── Etapa 2 (borde): copa marcada en la banda de 1 m de A, que cae dentro de B ──
_props = {(f_["properties"]["ix"], f_["properties"]["iy"]): f_["properties"] for f_ in g["features"]}
_pair = next(((a_, b_) for a_, pa in _props.items() for b_ in [(a_[0] + 1, a_[1])]
              if b_ in _props and pa["status"] == "sin_revisar" and _props[b_]["status"] == "sin_revisar" and 2 <= a_[1] <= 10), None)
(_ax, _ay), (_bx, _by) = _pair
cA = cl.get(f"/annotation/cells?job_id={JOB}&ix={_ax}&iy={_ay}", headers=A).json()
rA = cA["cell_geometry"]["coordinates"][0]
_klon = 1 / (111320 * math.cos(math.radians(rA[0][1])))
_ex = (rA[2][0] + rA[3][0]) / 2; _ey = (rA[2][1] + rA[3][1]) / 2          # mitad del borde derecho de A
band_pt = {"lon": _ex + 0.3 * _klon, "lat": _ey, "src": "new"}            # 0,3 m afuera de A (= adentro de B)
cenA = {"lon": sum(q[0] for q in rA[:4]) / 4, "lat": sum(q[1] for q in rA[:4]) / 4, "src": "new"}
cl.put(f"/annotation/cells/{cA['id']}", headers=A, json={"version": cA["version"], "points": [cenA, band_pt], "start_mode": "cero", "purpose": "train"})
cB = cl.get(f"/annotation/cells?job_id={JOB}&ix={_bx}&iy={_by}", headers=A).json()
check(any(abs(q["lon"] - band_pt["lon"]) < 1e-9 for q in cB["neighbor_points"]) and cB["band_m"] == 1.0,
      "la celda vecina ve la copa del borde como referencia (neighbor_points)")
rB = cB["cell_geometry"]["coordinates"][0]
inB = {"lon": band_pt["lon"] + 0.2 * _klon, "lat": band_pt["lat"], "src": "new"}   # la misma copa, marcada otra vez desde B
cenB = {"lon": sum(q[0] for q in rB[:4]) / 4, "lat": sum(q[1] for q in rB[:4]) / 4, "src": "new"}
cl.put(f"/annotation/cells/{cB['id']}", headers=A, json={"version": cB["version"], "points": [cenB, inB], "start_mode": "cero", "purpose": "train"})
cl.post(f"/annotation/cells/{cA['id']}/ready", headers=A); cl.post(f"/annotation/cells/{cB['id']}/ready", headers=A)
c.execute("SELECT metrics FROM annotation_cells WHERE id = %s", (cA["id"],)); mA = c.fetchone()[0]
check(mA["n_ann"] == 1 and mA["n_ann_band"] == 1 and mA["band_m"] == 1.0, f"métricas de A: 1 copa adentro + 1 en la banda (n_ann {mA['n_ann']}, banda {mA['n_ann_band']})")
c.execute("SELECT gcs_prefix FROM annotation_samples s JOIN annotation_cells x ON x.id = s.cell_id WHERE x.id = %s", (cB["id"],))
gjB = json.load(open(os.path.join(STORE, c.fetchone()[0], "points.geojson")))
check(sum(1 for f_ in gjB["features"] if f_["properties"]["src"] == "vecina") == 0 and len(gjB["features"]) == 2,
      "muestra de B: la copa de la banda de A no se duplica (queda la que B marcó adentro)")
c.execute("SELECT gcs_prefix FROM annotation_samples s JOIN annotation_cells x ON x.id = s.cell_id WHERE x.id = %s", (cA["id"],))
gjA = json.load(open(os.path.join(STORE, c.fetchone()[0], "points.geojson")))
check(len(gjA["features"]) >= 2, f"muestra de A incluye su copa de la banda ({len(gjA['features'])} puntos, con vecinas)")
BORDER_XY = to_grid = None

# ── Etapa 2 (a): ciclo de vida de la ronda ──
# una celda de ENTRENAMIENTO más (lista) para que la descarga npy tenga train=1
_cands = [f_["properties"] for f_ in g["features"] if f_["properties"]["status"] == "sin_revisar"]
_f3 = next(p_ for p_ in _cands if 1 <= p_["ix"] <= 3 and 1 <= p_["iy"] <= 3 and (p_["ix"], p_["iy"]) != (ix, iy))
_c3 = cl.get(f"/annotation/cells?job_id={JOB}&ix={_f3['ix']}&iy={_f3['iy']}", headers=A).json()
cl.put(f"/annotation/cells/{_c3['id']}", headers=A, json={"version": _c3["version"], "points": _c3["prod_points"], "start_mode": "modelo", "purpose": "train"})
check(cl.post(f"/annotation/cells/{_c3['id']}/ready", headers=A).json()["status"] == "lista", "otra celda lista (entrenamiento)")
# ── Etapa 2c: celda de borde con ~30 % dentro del AOI → fuera de la descarga ──
_areas = {}
for f_ in g["features"]:
    c.execute("SELECT ST_Area(ST_GeomFromGeoJSON(%s))", (json.dumps(f_["geometry"]),)); _areas[(f_["properties"]["ix"], f_["properties"]["iy"])] = c.fetchone()[0]
_full = max(_areas.values())
_taken = {(ix, iy), (_ax, _ay), (_bx, _by), (_f3["ix"], _f3["iy"])}
_near = lambda k: any(max(abs(k[0] - t_[0]), abs(k[1] - t_[1])) <= 1 for t_ in _taken)
_xk = min((k for k, a_ in _areas.items() if 0.2 <= a_ / _full <= 0.4 and not _near(k)), key=lambda k: abs(_areas[k] / _full - 0.3))
_cx = cl.get(f"/annotation/cells?job_id={JOB}&ix={_xk[0]}&iy={_xk[1]}", headers=A).json()
_rx = _cx["clip_geometry"]["coordinates"][0]          # parte de la celda dentro del AOI
_px = {"lon": sum(q[0] for q in _rx[:-1]) / (len(_rx) - 1), "lat": sum(q[1] for q in _rx[:-1]) / (len(_rx) - 1), "src": "new"}
cl.put(f"/annotation/cells/{_cx['id']}", headers=A, json={"version": _cx["version"], "points": [_px], "start_mode": "cero", "purpose": "train"})
check(cl.post(f"/annotation/cells/{_cx['id']}/ready", headers=A).json()["status"] == "lista", f"celda de borde lista ({_xk}, ~{_areas[_xk] / _full:.0%} dentro del AOI)")
_dx = cl.get(f"/annotation/rounds/{cl.get(f'/annotation/rounds?model_id={MODEL}', headers=A).json()['rounds'][0]['id']}/detail", headers=A).json()
_cxd = next(x for x in _dx["cells"] if x["id"] == _cx["id"])
check(0.2 <= _cxd["aoi_fraction"] <= 0.4 and _cxd["in_export"] is False and _dx["export_excluded"] == 1
      and all(x["in_export"] for x in _dx["cells"] if x["status"] == "lista" and x["id"] != _cx["id"]),
      f"visor: la de {_cxd['aoi_fraction']:.0%} marcada 'no entra en la descarga', las demás sí ({_dx['export_excluded']} excluida)")
check(_dx["match_dist_m"] == 1.0 and _dx["min_aoi_fraction_export"] == 0.5, "visor recibe MATCH_DIST_M = 1,0 y el umbral 0,5 de la API")
# Métricas guardadas con la distancia vieja (1,5 m) → se recalculan solas con 1,0 m
c.execute("UPDATE annotation_cells SET metrics = jsonb_set(metrics, '{match_m}', '1.5') WHERE id = %s", (_c3["id"],))
_dr = cl.get(f"/annotation/rounds/{_dx['round']['id']}/detail", headers=A).json()
c.execute("SELECT metrics->>'match_m' FROM annotation_cells WHERE id = %s", (_c3["id"],))
check(_dr["metrics_recomputed"] == 1 and c.fetchone()[0] == "1.0"
      and next(x for x in _dr["cells"] if x["id"] == _c3["id"])["metrics"]["match_m"] == 1.0, "métricas con 1,5 m se recalculan con 1,0 m (y se guardan)")
check(cl.get(f"/annotation/rounds/{_dx['round']['id']}/detail", headers=A).json()["metrics_recomputed"] == 0, "recálculo idempotente (la 2.ª vez no recalcula)")
rid = cl.get(f"/annotation/rounds?model_id={MODEL}", headers=A).json()["rounds"][0]["id"]
det = cl.get(f"/annotation/rounds/{rid}/detail", headers=A).json()
n_lista = sum(1 for x in det["cells"] if x["status"] == "lista")
check(det["round"]["state"] == "en_curso" and n_lista >= 1, f"detalle de ronda ({len(det['cells'])} celdas, {n_lista} listas)")
check(cl.post(f"/annotation/rounds/{rid}/close", headers={"x-clerk-id": "cliente"}).status_code == 403, "cerrar: no-superadmin → 403")
r = cl.post(f"/annotation/rounds/{rid}/close", headers=A).json()
r2 = r["new_round"]["id"]
check(r["new_round"]["number"] == 2 and r["moved_cells"] == len(det["cells"]) - n_lista, f"cerrar → ronda 2 abierta, {r['moved_cells']} celdas no listas pasan a la 2")
d1 = cl.get(f"/annotation/rounds/{rid}/detail", headers=A).json()
check(d1["round"]["state"] == "cerrada" and all(x["status"] == "lista" for x in d1["cells"]), "la cerrada queda solo con sus listas")
check(cl.post(f"/annotation/rounds/{rid}/reopen", headers=A).status_code == 200, "reabrir (nunca entrenada, la 2 sin listas)")
rr = cl.get(f"/annotation/rounds?model_id={MODEL}", headers=A).json()["rounds"]
check(len(rr) == 1 and rr[0]["state"] == "en_curso" and rr[0]["number"] == 1, "al reabrir, la ronda 2 vacía se elimina y las celdas vuelven")
cl.post(f"/annotation/rounds/{rid}/close", headers=A)
t = cl.post(f"/annotation/rounds/{rid}/trainings", headers=A, json={"note": "VM gpu, 80 épocas"}).json()
check(cl.get(f"/annotation/rounds/{rid}/detail", headers=A).json()["round"]["state"] == "en_entrenamiento", "marcar en entrenamiento")
check(cl.post(f"/annotation/rounds/{rid}/reopen", headers=A).status_code == 409, "reabrir una ronda entrenada → 409")
cl.put(f"/annotation/trainings/{t['training_id']}", headers=A, json={"state": "entrenada", "result": "F1 0,91", "weights_version": "v2", "published": False})
d2 = cl.get(f"/annotation/rounds/{rid}/detail", headers=A).json()
check(d2["round"]["state"] == "entrenada" and d2["trainings"][0]["result"] == "F1 0,91", "marcar entrenada con resultado")
# ── Etapa 2 (d): descargar ronda ──
import zipfile, importlib.util, numpy as _np, csv as _csv_mod
check(cl.post(f"/annotation/rounds/{r2}/download?format=qgis", headers=A).status_code in (404, 409), "descargar una ronda en curso → rechazado")
zips = {}
for fmt in ("qgis", "npy"):
    dd = cl.post(f"/annotation/rounds/{rid}/download?format={fmt}", headers=A).json()
    st = cl.get(f"/annotation/rounds/{rid}/download?format={fmt}", headers=A).json()
    check(st["status"] == "ok" and st["url"].endswith(".zip"), f"zip {fmt} armado ({st.get('error') or st['url'].rsplit('/', 1)[-1]})")
    c.execute("SELECT gcs_key FROM annotation_exports WHERE round_id = %s AND format = %s", (rid, fmt))
    zips[fmt] = os.path.join(STORE, c.fetchone()[0])
# 2c: la celda de ~30 % no está en NINGUNO de los dos zips (ni train/control en la grilla ni su copa)
_ox, _oy = gr["origin_x"], gr["origin_y"]; _res = gr["res_x"]
_left, _top = _ox + _xk[0] * 250 * _res, _oy - _xk[1] * 250 * _res
from pyproj import Transformer as _Tr0
_pxx, _pxy = _Tr0.from_crs("EPSG:4326", "EPSG:32721", always_xy=True).transform(_px["lon"], _px["lat"])
for fmt in ("qgis", "npy"):
    _z = zipfile.ZipFile(zips[fmt]); _nm = _z.namelist()
    _fish = list(_csv_mod.DictReader(io.StringIO(_z.read(next(n for n in _nm if n.endswith("/modelo_fishnet_grid_extent.csv"))).decode())))
    _row = [r_ for r_ in _fish if abs(float(r_["left"]) - _left) < 0.01 and abs(float(r_["top"]) - _top) < 0.01]
    _xyr = list(_csv_mod.DictReader(io.StringIO(_z.read(next(n for n in _nm if n.endswith("/modelo_xy_deadtree.csv"))).decode())))
    check(all(r_["train"] == "0" for r_ in _row) and not any(math.hypot(float(r_["X"]) - _pxx, float(r_["Y"]) - _pxy) < 0.05 for r_ in _xyr),
          f"zip {fmt}: la celda con <50 % dentro del AOI queda fuera (grilla {'train 0' if _row else 'sin la celda'}, sin su copa)")
_ntr = sum(1 for x in _dx["cells"] if x["status"] == "lista" and x["in_export"] and x["purpose"] == "train")
_zn0 = zipfile.ZipFile(zips["npy"])
_nX = sum(_np.load(io.BytesIO(_zn0.read(n))).shape[0] for n in _zn0.namelist() if "/input_array_3bands_v" in n)
check(_nX == _ntr, f"npy: {_nX} muestras de entrenamiento = celdas train incluidas ({_ntr}), sin la excluida")
zq = zipfile.ZipFile(zips["qgis"]); names = zq.namelist()
check(any(n.endswith(".tif") and "/0_traindata/" in n for n in names) and all(any(n.endswith(f) for n in names) for f in
      ("modelo_grid_extent_full.csv", "modelo_fishnet_grid_extent.csv", "modelo_xy_deadtree.csv", "LEEME.txt")), f"zip QGIS con la estructura de subida ({len(names)} archivos)")
ex = os.path.join(tmp, "export_qgis"); zq.extractall(ex)
sub = os.path.join(ex, os.listdir(ex)[0])
import csv as _csv
rows = list(_csv.DictReader(open(os.path.join(sub, "1_trainshapes", "modelo_fishnet_grid_extent.csv"))))
check(sum(1 for r_ in rows if r_["train"] in ("1", "2")) >= 1 and set(r_["train"] for r_ in rows) <= {"0", "1", "2"}, "grilla con train 1 / control 2 / 0 resto")
FASE0 = "/Users/snojekba/Documents/00_AI_Timbermap/_prueba_01_MdP_RGB/fase0_local.py"
if os.path.exists(FASE0):
    sp = importlib.util.spec_from_file_location("fase0_local", FASE0); f0 = importlib.util.module_from_spec(sp); sp.loader.exec_module(f0)
    # El zip trae la grilla en el orden del SERVIDOR (…,image,train) y una copia _local (…,train,image)
    # para fase0_local.py, que lee por posición: la comparación usa la _local.
    _fn = os.path.join(sub, "1_trainshapes", "modelo_fishnet_grid_extent.csv")
    _hdr = open(_fn).readline().strip().split(",")
    check(_hdr == ["id", "left", "top", "right", "bottom", "image", "train"], f"CSV de grilla en el orden del servidor: {','.join(_hdr)}")
    _fl = os.path.join(sub, "1_trainshapes", "modelo_fishnet_grid_extent_local.csv")
    _hl = open(_fl).readline().strip().split(",")
    check(_hl == ["id", "left", "top", "right", "bottom", "train", "image"], f"y copia _local en el orden de fase0_local.py: {','.join(_hl)}")
    _srv = [r_[:5] + [r_[6], r_[5]] for r_ in list(_csv.reader(open(_fn)))[1:]]
    check(_srv == list(_csv.reader(open(_fl)))[1:], "las dos grillas tienen las mismas celdas (solo cambia el orden de columnas)")
    shutil.copyfile(_fl, _fn)   # fase0_local.py lee siempre modelo_fishnet_grid_extent.csv
    ids = [int(r_["id"]) for r_ in _csv.DictReader(open(os.path.join(sub, "1_trainshapes", "modelo_grid_extent_full.csv")))]
    zn = zipfile.ZipFile(zips["npy"])
    same = True; compared = 0
    for i_ in ids:
        if not any(n.endswith(f"input_array_3bands_v{i_}.npy") for n in zn.namelist()):
            continue
        Xr, Yr = f0.generar(sub, str(i_), px=250, radios=(5, 4, 3), solo_id=i_)
        Xn = _np.load(io.BytesIO(zn.read([n for n in zn.namelist() if n.endswith(f"input_array_3bands_v{i_}.npy")][0])))
        Yn = _np.load(io.BytesIO(zn.read([n for n in zn.namelist() if n.endswith(f"output_array_3bands_v{i_}.npy")][0])))
        same &= _np.array_equal(Xr, Xn) and _np.array_equal(Yr, Yn)
        compared = compared + 1 if "compared" in dir() else 1
        print(f"    imagen {i_}: X {Xn.shape}, Y suma {int(Yn.sum())}")
    _xy = list(_csv.DictReader(open(os.path.join(sub, "1_trainshapes", "modelo_xy_deadtree.csv"))))
    from pyproj import Transformer as _Tr
    _bx_, _by_ = _Tr.from_crs("EPSG:4326", "EPSG:32721", always_xy=True).transform(band_pt["lon"], band_pt["lat"])
    _near = [r_ for r_ in _xy if math.hypot(float(r_["X"]) - _bx_, float(r_["Y"]) - _by_) < 0.6]
    check(len(_near) == 1, f"export: la copa del borde marcada en A y en B sale una sola vez ({len(_near)})")
    check(same and compared >= 1, f"fase0_local.py ORIGINAL sobre el zip QGIS == arrays del zip npy ({compared} imagen/es con train)")

check(cl.post(f"/annotation/rounds/{rid}/archive", headers=A).status_code == 200, "archivar")

print(f"\nOK — {ok} chequeos")
print(f"JOB={JOB} JOB2={JOB2} TIF={tif}")
