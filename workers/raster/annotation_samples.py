"""
Anotación — etapa 2: recorte de muestras y exportes de entrenamiento.

- sample(): cuando una celda se marca LISTA, recorta del raster ORIGINAL la
  ventana de esa celda en la grilla del modelo (mismo CRS, origen y resolución
  que usó el ml-worker: ver apps/api/annotation_grid.py) y escribe en el bucket
  de entrenamiento:  <modelo>/ronda_<n>/<celda>_v<k>/
      cell.tif · mask.tif (1 = dentro del AOI) · thumb.png · points.geojson ·
      meta.json · input/output/valid_array_3bands_v<k>.npy (Fase 0)
- build_export(): arma la descarga de una ronda (formato QGIS/subida o npy).

Fase 0: réplica de 00_AI_Timbermap/_prueba_01_MdP_RGB/fase0_local.py (perfil
01_MdP_RGB: 250 px, discos radio 5/4/3 por clase 0/1/2, npy v1.0 sin pickle).
cv2.circle no está en esta imagen: sus píxeles para radios 0..6 (grosor 1,
centro entero, invariante a traslación) se precalcularon con OpenCV 4.13 y
están en STENCILS — mismo resultado píxel a píxel.
Las zonas fuera del AOI NO se tratan como "sin copas": valid_array las marca
con 0 (Fase 1 actual no lo usa todavía; ver CAMBIOS_anotacion_etapa2.md).
"""
from __future__ import annotations

import csv
import io
import json
import logging
import math
import os
import shutil
import tempfile
import zipfile
from datetime import datetime, timezone

import numpy as np
from osgeo import gdal, ogr, osr

gdal.UseExceptions()
log = logging.getLogger(__name__)

TRAINING_BUCKET = os.getenv("TRAINING_BUCKET", "timbermap-training")
STORE_DIR = os.getenv("TRAINING_STORE_DIR")      # solo pruebas locales
PX = 250
RADIOS = (5, 4, 3)          # perfil 01_MdP_RGB (clase 0 → 5, 1 → 4, 2 → 3)
CTX_MARGIN = 8              # px de contexto alrededor de la celda para el Fase 0

# Píxeles de cv2.circle(r-j, grosor 1) para j=0..r, unidos — offsets (dx, dy)
STENCILS = {
    0: [(0, 0)],
    1: [(-1, 0), (0, -1), (0, 0), (0, 1), (1, 0)],
    2: [(-2, 0), (-1, -1), (-1, 0), (-1, 1), (0, -2), (0, -1), (0, 0), (0, 1), (0, 2), (1, -1), (1, 0), (1, 1), (2, 0)],
    3: [(-3, 0), (-2, -2), (-2, -1), (-2, 0), (-2, 1), (-2, 2), (-1, -2), (-1, -1), (-1, 0), (-1, 1), (-1, 2), (0, -3), (0, -2), (0, -1), (0, 0), (0, 1), (0, 2), (0, 3), (1, -2), (1, -1), (1, 0), (1, 1), (1, 2), (2, -2), (2, -1), (2, 0), (2, 1), (2, 2), (3, 0)],
    4: [(-4, 0), (-3, -2), (-3, -1), (-3, 0), (-3, 1), (-3, 2), (-2, -3), (-2, -2), (-2, -1), (-2, 0), (-2, 1), (-2, 2), (-2, 3), (-1, -3), (-1, -2), (-1, -1), (-1, 0), (-1, 1), (-1, 2), (-1, 3), (0, -4), (0, -3), (0, -2), (0, -1), (0, 0), (0, 1), (0, 2), (0, 3), (0, 4), (1, -3), (1, -2), (1, -1), (1, 0), (1, 1), (1, 2), (1, 3), (2, -3), (2, -2), (2, -1), (2, 0), (2, 1), (2, 2), (2, 3), (3, -2), (3, -1), (3, 0), (3, 1), (3, 2), (4, 0)],
    5: [(-5, 0), (-4, -3), (-4, -2), (-4, -1), (-4, 0), (-4, 1), (-4, 2), (-4, 3), (-3, -4), (-3, -2), (-3, -1), (-3, 0), (-3, 1), (-3, 2), (-3, 4), (-2, -4), (-2, -3), (-2, -2), (-2, -1), (-2, 0), (-2, 1), (-2, 2), (-2, 3), (-2, 4), (-1, -4), (-1, -3), (-1, -2), (-1, -1), (-1, 0), (-1, 1), (-1, 2), (-1, 3), (-1, 4), (0, -5), (0, -4), (0, -3), (0, -2), (0, -1), (0, 0), (0, 1), (0, 2), (0, 3), (0, 4), (0, 5), (1, -4), (1, -3), (1, -2), (1, -1), (1, 0), (1, 1), (1, 2), (1, 3), (1, 4), (2, -4), (2, -3), (2, -2), (2, -1), (2, 0), (2, 1), (2, 2), (2, 3), (2, 4), (3, -4), (3, -2), (3, -1), (3, 0), (3, 1), (3, 2), (3, 4), (4, -3), (4, -2), (4, -1), (4, 0), (4, 1), (4, 2), (4, 3), (5, 0)],
    6: [(-6, 0), (-5, -3), (-5, -2), (-5, -1), (-5, 0), (-5, 1), (-5, 2), (-5, 3), (-4, -4), (-4, -3), (-4, -2), (-4, -1), (-4, 0), (-4, 1), (-4, 2), (-4, 3), (-4, 4), (-3, -5), (-3, -4), (-3, -2), (-3, -1), (-3, 0), (-3, 1), (-3, 2), (-3, 4), (-3, 5), (-2, -5), (-2, -4), (-2, -3), (-2, -2), (-2, -1), (-2, 0), (-2, 1), (-2, 2), (-2, 3), (-2, 4), (-2, 5), (-1, -5), (-1, -4), (-1, -3), (-1, -2), (-1, -1), (-1, 0), (-1, 1), (-1, 2), (-1, 3), (-1, 4), (-1, 5), (0, -6), (0, -5), (0, -4), (0, -3), (0, -2), (0, -1), (0, 0), (0, 1), (0, 2), (0, 3), (0, 4), (0, 5), (0, 6), (1, -5), (1, -4), (1, -3), (1, -2), (1, -1), (1, 0), (1, 1), (1, 2), (1, 3), (1, 4), (1, 5), (2, -5), (2, -4), (2, -3), (2, -2), (2, -1), (2, 0), (2, 1), (2, 2), (2, 3), (2, 4), (2, 5), (3, -5), (3, -4), (3, -2), (3, -1), (3, 0), (3, 1), (3, 2), (3, 4), (3, 5), (4, -4), (4, -3), (4, -2), (4, -1), (4, 0), (4, 1), (4, 2), (4, 3), (4, 4), (5, -3), (5, -2), (5, -1), (5, 0), (5, 1), (5, 2), (5, 3), (6, 0)],
}


# ── Almacenamiento (GCS o carpeta local) ─────────────────────────────────────

def store_put(local_path: str, key: str):
    if STORE_DIR:
        dst = os.path.join(STORE_DIR, key)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(local_path, dst)
        return
    from google.cloud import storage
    storage.Client().bucket(TRAINING_BUCKET).blob(key).upload_from_filename(local_path)


def store_get(key: str, local_path: str):
    if STORE_DIR:
        shutil.copyfile(os.path.join(STORE_DIR, key), local_path)
        return
    from google.cloud import storage
    storage.Client().bucket(TRAINING_BUCKET).blob(key).download_to_filename(local_path)


# ── Geometría de la grilla ───────────────────────────────────────────────────

def cell_bounds(grid: dict, ix: int, iy: int, margin_px: int = 0):
    ts = int(grid["tile_size"]); rx, ry = float(grid["res_x"]), float(grid["res_y"])
    ox, oy = float(grid["origin_x"]), float(grid["origin_y"])
    minx = ox + (ix * ts - margin_px) * rx
    maxx = ox + ((ix + 1) * ts + margin_px) * rx
    maxy = oy - (iy * ts - margin_px) * ry
    miny = oy - ((iy + 1) * ts + margin_px) * ry
    return minx, miny, maxx, maxy


def warp_to_grid(src: str, dst: str, grid: dict, bounds, bands: int | None = 3):
    """Ventana del raster ORIGINAL llevada a la grilla del modelo (mismo CRS y
    resolución; bilinear, igual que resample_to_gsd_if_needed + clip)."""
    minx, miny, maxx, maxy = bounds
    w = int(round((maxx - minx) / float(grid["res_x"])))
    h = int(round((maxy - miny) / float(grid["res_y"])))
    kw = dict(dstSRS=f"EPSG:{int(grid['epsg'])}", outputBounds=(minx, miny, maxx, maxy), width=w, height=h,
              resampleAlg="bilinear", format="GTiff", creationOptions=["COMPRESS=DEFLATE", "TILED=YES"])
    if bands:
        n = gdal.Open(src).RasterCount
        kw["srcBands"] = list(range(1, min(n, bands) + 1))
    gdal.Warp(dst, src, **kw)
    return w, h


def to_grid_xy(lonlat: list, epsg: int):
    if not lonlat:
        return []
    s = osr.SpatialReference(); s.ImportFromEPSG(4326); s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    t = osr.SpatialReference(); t.ImportFromEPSG(int(epsg)); t.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    ct = osr.CoordinateTransformation(s, t)
    return [tuple(ct.TransformPoint(float(lo), float(la))[:2]) for lo, la in lonlat]


def aoi_mask(aoi_wkt_4326: str | None, tif: str, epsg: int) -> np.ndarray:
    """1 dentro del AOI, 0 fuera (sin AOI → todo 1)."""
    ds = gdal.Open(tif)
    if not aoi_wkt_4326:
        return np.ones((ds.RasterYSize, ds.RasterXSize), np.uint8)
    s = osr.SpatialReference(); s.ImportFromEPSG(4326); s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    t = osr.SpatialReference(); t.ImportFromEPSG(int(epsg)); t.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    g = ogr.CreateGeometryFromWkt(aoi_wkt_4326); g.Transform(osr.CoordinateTransformation(s, t))
    mem = gdal.GetDriverByName("MEM").Create("", ds.RasterXSize, ds.RasterYSize, 1, gdal.GDT_Byte)
    mem.SetGeoTransform(ds.GetGeoTransform()); mem.SetProjection(ds.GetProjection())
    vds = (ogr.GetDriverByName("MEM") or ogr.GetDriverByName("Memory")).CreateDataSource("aoi"); lyr = vds.CreateLayer("aoi", srs=t)
    f = ogr.Feature(lyr.GetLayerDefn()); f.SetGeometry(g); lyr.CreateFeature(f)
    gdal.RasterizeLayer(mem, [1], lyr, burn_values=[1])
    return mem.GetRasterBand(1).ReadAsArray().astype(np.uint8)


# ── Fase 0 (réplica de fase0_local.generar para UNA imagen) ──────────────────

def _get_scalers(H, W, xmax, xmin, ymax, ymin):
    w_ = 1 * W * W / (W + 1); h_ = 1 * H * H / (H + 1)
    return w_ / abs(xmax - xmin), h_ / abs(ymax - ymin)


def fase0_arrays(tif: str, cells: list, points: list, px: int = PX, radios=RADIOS, extra=None):
    """cells: [(MINX, MAXY), ...] (esquina sup-izq de cada celda, en el orden
    del CSV). points: [(X, Y, clase)]. extra: array (H,W) a recortar con la
    misma ventana (máscara de AOI). Devuelve X (n,px,px,3), Y (n,px,px,1) y el
    recorte de extra (n,px,px,1) — exactamente como generar() de fase0_local."""
    ds = gdal.Open(tif)
    W, H = ds.RasterXSize, ds.RasterYSize
    ulx, xres, _, uly, _, yres = ds.GetGeoTransform()
    xmin, xmax, ymax, ymin = float(ulx), float(ulx + W * xres), float(uly), float(uly + H * yres)
    xs_, ys_ = _get_scalers(H, W, xmax, xmin, ymax, ymin)
    # load_points: truncado a int como en el notebook (pandas astype(int) = trunc hacia 0)
    pts = []
    for X, Y, cl in points:
        xi = int(abs(X - xmin) * xs_)
        yi = int(-(int(abs(Y - ymin) * ys_) - float(H)))
        pts.append((xi, yi, int(cl)))
    pts = np.array(pts, dtype=int).reshape(-1, 3)
    bandas = [ds.GetRasterBand(b) for b in (1, 2, 3)]
    Xo, Yo, Eo = [], [], []
    m = max(radios)
    for MINX, MAXY in cells:
        c0 = int(np.ceil(abs(MINX - xmin) * xs_))
        r0 = int(np.ceil(-((abs(MAXY - ymin) * ys_) - float(H))))
        win = np.dstack([b.ReadAsArray(c0, r0, min(px, W - c0), min(px, H - r0)) for b in bandas])
        lienzo = np.zeros((px + 2 * m, px + 2 * m), np.uint8)
        if len(pts):
            sel = (pts[:, 0] >= c0 - m) & (pts[:, 0] < c0 + px + m) & (pts[:, 1] >= r0 - m) & (pts[:, 1] < r0 + px + m)
            for x, y, clase in pts[sel]:
                if clase >= 3:
                    continue
                r = radios[0] if clase == 0 else radios[1] if clase == 1 else radios[2]
                cx, cy = int(x - c0 + m), int(y - r0 + m)
                for dx, dy in STENCILS[r]:
                    yy, xx = cy + dy, cx + dx
                    if 0 <= yy < lienzo.shape[0] and 0 <= xx < lienzo.shape[1]:
                        lienzo[yy, xx] = 1
        Xo.append(win)
        Yo.append(lienzo[m:m + win.shape[0], m:m + win.shape[1]][:, :, None])
        if extra is not None:
            Eo.append(extra[r0:r0 + win.shape[0], c0:c0 + win.shape[1]][:, :, None])
    return Xo, Yo, Eo


def save_npy(path: str, arr: np.ndarray):
    np.save(path, arr.astype(np.uint8), allow_pickle=False)
    with open(path, "rb") as fh:
        assert np.lib.format.read_magic(fh) == (1, 0), f"{path}: se esperaba npy v1.0"


def thumb_png(tif: str, png: str, size: int = 250):
    ds = gdal.Open(tif)
    nb = 3 if ds.RasterCount >= 3 else 1
    opts = dict(format="PNG", bandList=list(range(1, nb + 1)), width=size, height=size)
    if ds.GetRasterBand(1).DataType != gdal.GDT_Byte:      # 16 bits, etc.: estirar a 0-255
        opts.update(outputType=gdal.GDT_Byte, scaleParams=[[]] * nb)
    ds = None
    gdal.Translate(png, tif, **opts)
    if os.path.exists(png + ".aux.xml"):
        os.remove(png + ".aux.xml")


# ── Muestra de UNA celda lista ───────────────────────────────────────────────

def sample(req: dict) -> dict:
    """req: {sample_id, src (ruta GDAL del original), grid, ix, iy,
    points [[lon,lat,src],...], aoi_wkt, prefix, meta}. Devuelve
    {gcs_prefix, files}. Lanza excepción si falla."""
    grid, ix, iy, prefix = req["grid"], int(req["ix"]), int(req["iy"]), req["prefix"].rstrip("/")
    epsg = int(grid["epsg"])
    tmp = tempfile.mkdtemp(prefix="anot_")
    try:
        ctx = os.path.join(tmp, "ctx.tif")
        warp_to_grid(req["src"], ctx, grid, cell_bounds(grid, ix, iy, CTX_MARGIN))
        cell = os.path.join(tmp, "cell.tif")
        gdal.Translate(cell, ctx, srcWin=[CTX_MARGIN, CTX_MARGIN, int(grid["tile_size"]), int(grid["tile_size"])],
                       creationOptions=["COMPRESS=DEFLATE"])
        mask_ctx = aoi_mask(req.get("aoi_wkt"), ctx, epsg)
        mask_cell = mask_ctx[CTX_MARGIN:CTX_MARGIN + int(grid["tile_size"]), CTX_MARGIN:CTX_MARGIN + int(grid["tile_size"])]
        mtif = os.path.join(tmp, "mask.tif")
        cds = gdal.Open(cell)
        md = gdal.GetDriverByName("GTiff").Create(mtif, cds.RasterXSize, cds.RasterYSize, 1, gdal.GDT_Byte, ["COMPRESS=DEFLATE"])
        md.SetGeoTransform(cds.GetGeoTransform()); md.SetProjection(cds.GetProjection())
        md.GetRasterBand(1).WriteArray(mask_cell); md = None; cds = None
        pts_ll = [(p[0], p[1]) for p in req["points"]]
        pts_xy = to_grid_xy(pts_ll, epsg)
        minx, miny, maxx, maxy = cell_bounds(grid, ix, iy)
        X, Y, E = fase0_arrays(ctx, [(minx, maxy)], [(x, y, 0) for x, y in pts_xy], PX, RADIOS, extra=mask_ctx)
        k = req["meta"].get("cell_version", 0)
        files = {}
        for name, arr in ((f"input_array_3bands_v{k}.npy", np.array(X)), (f"output_array_3bands_v{k}.npy", np.array(Y)),
                          (f"valid_array_3bands_v{k}.npy", np.array(E))):
            pth = os.path.join(tmp, name); save_npy(pth, arr); files[name] = pth
        png = os.path.join(tmp, "thumb.png"); thumb_png(cell, png)
        gj = {"type": "FeatureCollection", "crs_grid": f"EPSG:{epsg}", "features": [
            {"type": "Feature", "geometry": {"type": "Point", "coordinates": [p[0], p[1]]},
             "properties": {"src": p[2] if len(p) > 2 else "new", "x_grid": round(xy[0], 3), "y_grid": round(xy[1], 3), "clase": 0}}
            for p, xy in zip(req["points"], pts_xy)]}
        with open(os.path.join(tmp, "points.geojson"), "w") as fh:
            json.dump(gj, fh)
        meta = dict(req["meta"]); meta.update({
            "grid": grid, "ix": ix, "iy": iy, "cell_bounds_grid": [minx, miny, maxx, maxy], "epsg": epsg,
            "px": PX, "radios": RADIOS, "aoi_fraction": round(float(mask_cell.mean()), 4), "n_points": len(pts_xy),
            "fase0": "réplica de fase0_local.py (01_MdP_RGB), npy v1.0", "created_at": datetime.now(timezone.utc).isoformat()})
        with open(os.path.join(tmp, "meta.json"), "w") as fh:
            json.dump(meta, fh, ensure_ascii=False, indent=1)
        for fn in ("cell.tif", "mask.tif", "thumb.png", "points.geojson", "meta.json"):
            store_put(os.path.join(tmp, fn), f"{prefix}/{fn}")
        for name, pth in files.items():
            store_put(pth, f"{prefix}/{name}")
        return {"gcs_prefix": prefix, "files": sorted(["cell.tif", "mask.tif", "thumb.png", "points.geojson", "meta.json", *files])}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def process_sample_request(req: dict, get_conn, gcs_bucket: str = "timbermap-data") -> dict:
    """Corre sample() y deja el resultado en annotation_samples. Si falla, la
    celda sigue LISTA: la muestra queda en 'error' (se reintenta desde el
    visor o por la cola) con el mensaje visible."""
    sid = req["sample_id"]
    if not req.get("src"):
        req = dict(req, src=f"/vsigs/{gcs_bucket}/{req['image_gcs_path']}")
    conn = get_conn(); cur = conn.cursor()
    try:
        try:
            out = sample(req)
            cur.execute("""UPDATE annotation_samples SET status = 'ok', gcs_prefix = %s, error = NULL,
                           attempts = attempts + 1, updated_at = now() WHERE id = %s""", (out["gcs_prefix"], sid))
            conn.commit()
            return {"status": "ok", **out}
        except Exception as e:
            log.exception("annotation sample %s failed", sid)
            conn.rollback()
            cur.execute("""UPDATE annotation_samples SET status = 'error', error = %s, attempts = attempts + 1,
                           updated_at = now() WHERE id = %s""", (str(e)[:500], sid))
            conn.commit()
            return {"status": "error", "error": str(e)[:500]}
    finally:
        cur.close(); conn.close()


# ── Descarga de una ronda (formato QGIS/subida o npy) ────────────────────────

CLUSTER_GAP_TILES = 4       # celdas a ≤4 tiles se recortan juntas; más lejos → otra "imagen"


def _clusters(cells: list) -> list:
    """Agrupa celdas (ix, iy) cercanas para no recortar zonas enormes vacías."""
    parent = list(range(len(cells)))
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]; i = parent[i]
        return i
    for i in range(len(cells)):
        for j in range(i + 1, len(cells)):
            if max(abs(cells[i]["ix"] - cells[j]["ix"]), abs(cells[i]["iy"] - cells[j]["iy"])) <= CLUSTER_GAP_TILES:
                parent[find(i)] = find(j)
    groups: dict = {}
    for i, c in enumerate(cells):
        groups.setdefault(find(i), []).append(c)
    return sorted(groups.values(), key=lambda g: (min(c["iy"] for c in g), min(c["ix"] for c in g)))


README = """Ronda {n} del modelo {model} — exportada {date}
Formato: {fmt}

Estructura (la misma que arma armar_subida.py / lee fase0_local.py, perfil 01_MdP_RGB):
  0_traindata/<ImageId>.tif   recorte de la imagen ORIGINAL a la grilla del modelo (CRS EPSG:<epsg>, GSD del modelo),
                              cubriendo las celdas listas de cada zona (+{m} px de margen)
  1_trainshapes/modelo_grid_extent_full.csv     Id,ImageId
  1_trainshapes/modelo_fishnet_grid_extent.csv  id,left,top,right,bottom,image,train
                              train: 1 = lista para entrenamiento · 2 = lista como control · 0 = resto
                              Orden del Fase 0 V2 del SERVIDOR (lee por posición id,MINX,MAXY,MAXX,MINY,image,train).
  1_trainshapes/modelo_fishnet_grid_extent_local.csv  la MISMA grilla en el orden local id,left,top,right,bottom,train,image
                              (el que leen fase0_local.py / armar_subida.py). Para correr fase0_local.py, renombrarla a
                              modelo_fishnet_grid_extent.csv (o reemplazar la otra); para el servidor, usar la del orden servidor.
  1_trainshapes/modelo_xy_deadtree.csv          X,Y,id,clase  (copas anotadas de celdas listas, clase 0)
  3_train_array/ (solo formato npy) — UN solo par _v1 con TODAS las celdas de la ronda; renombrar v1 a la
                              versión libre del servidor. imagenes_npy.csv: qué filas son de cada imagen.
      input/output_array_3bands_v1.npy             celdas train=1 (Fase 0: 250 px, discos 5/4/3, npy v1.0)
      input/output_array_3bands_control_v1.npy    celdas train=2 (control; no entrenar con ellas)
      valid_array_3bands_v1.npy / _control_        1 = dentro del AOI del job, 0 = fuera (NO es "sin copas")
Las zonas fuera del AOI quedan con valid=0; el Fase 1 actual no lo usa todavía.
"""


def _index_npy(acc: dict, start: tuple, im: dict, index: list):
    """Filas [desde, hasta) del npy único que corresponden a esta imagen."""
    t1, c1 = len(acc[""][0]), len(acc["_control"][0])
    if (t1, c1) != start:
        index.append((im.get("image_name") or "", im.get("job_id") or "", start[0], t1, start[1], c1))


def build_export(req: dict) -> str:
    """req: {export_id, format ('qgis'|'npy'), round_number, model, key, images: [
        {src, image_name, job_id, grid, aoi_wkt, cells: [{ix, iy, purpose, points: [[lon,lat],...]}]}]}
    Arma el zip y lo sube a req['key']. Devuelve la key."""
    fmt = req["format"]
    tmp = tempfile.mkdtemp(prefix="anot_exp_")
    try:
        root = os.path.join(tmp, f"ronda_{req['round_number']}")
        td, ts, ta = (os.path.join(root, d) for d in ("0_traindata", "1_trainshapes", "3_train_array"))
        os.makedirs(td); os.makedirs(ts)
        if fmt == "npy":
            os.makedirs(ta)
        # Grilla en el orden que lee el Fase 0 V2 del SERVIDOR (por posición:
        # id,MINX,MAXY,MAXX,MINY,image,train). fase0_local.py lee …,train,image.
        grid_full, fishnet, xy = [("id", "ImageId")], [("id", "left", "top", "right", "bottom", "image", "train")], [("X", "Y", "id", "clase")]
        img_id, cell_id, epsg_seen = 0, 0, set()
        from_samples: list = []
        # npy: UN solo par input/output con TODAS las celdas de la ronda (como un
        # vNNN del servidor); imagenes_npy.csv dice qué filas son de cada imagen
        # (para poder separar una imagen como validación). Las zonas (clusters)
        # solo separan los tif de QGIS.
        npy_index = [("imagen", "job_id", "filas_train_desde", "filas_train_hasta", "filas_control_desde", "filas_control_hasta")]
        acc = {"": ([], [], []), "_control": ([], [], [])}
        for im in req["images"]:
            stem0 = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in os.path.splitext(im["image_name"] or im["job_id"])[0])
            start = (len(acc[""][0]), len(acc["_control"][0]))
            if im.get("missing_image"):
                # Imagen original borrada: una "imagen" por celda con el recorte
                # guardado al marcarla lista (cell.tif sin margen + npy Fase 0).
                for c in im["cells"]:
                    img_id += 1
                    pref = c["sample_prefix"].rstrip("/")
                    stem = f"{img_id}_{stem0}_celda_{c['ix']}_{c['iy']}"
                    grid = im.get("grid")
                    if not grid:
                        mp = os.path.join(tmp, f"meta_{img_id}.json"); store_get(f"{pref}/meta.json", mp)
                        with open(mp) as fh:
                            grid = json.load(fh)["grid"]
                    epsg_seen.add(int(grid["epsg"]))
                    store_get(f"{pref}/cell.tif", os.path.join(td, stem + ".tif"))
                    grid_full.append((img_id, stem))
                    tr = 2 if c["purpose"] == "control" else 1
                    cell_id += 1
                    a, b, cc, d = cell_bounds(grid, c["ix"], c["iy"])
                    fishnet.append((cell_id, f"{a:.6f}", f"{d:.6f}", f"{cc:.6f}", f"{b:.6f}", img_id, tr))
                    for x, y in to_grid_xy([(p[0], p[1]) for p in c["points"]], int(grid["epsg"])):
                        xy.append((f"{x:.6f}", f"{y:.6f}", img_id, 0))
                    if fmt == "npy":
                        k, suf = c.get("sample_version", 0), ("_control" if tr == 2 else "")
                        for j, kind in enumerate(("input", "output", "valid")):
                            lp = os.path.join(tmp, f"s_{img_id}_{kind}.npy")
                            store_get(f"{pref}/{kind}_array_3bands_v{k}.npy", lp)
                            acc[suf][j].extend(list(np.load(lp)))
                    from_samples.append(stem)
                _index_npy(acc, start, im, npy_index)
                continue
            grid = im["grid"]; ts_px = int(grid["tile_size"]); epsg_seen.add(int(grid["epsg"]))
            for k, group in enumerate(_clusters(im["cells"])):
                img_id += 1
                stem = f"{img_id}_{stem0}" + (f"_z{k + 1}" if len(im["cells"]) != len(group) else "")
                ix0, ix1 = min(c["ix"] for c in group), max(c["ix"] for c in group)
                iy0, iy1 = min(c["iy"] for c in group), max(c["iy"] for c in group)
                minx, _, _, maxy = cell_bounds(grid, ix0, iy0, CTX_MARGIN)
                _, miny, maxx, _ = cell_bounds(grid, ix1, iy1, CTX_MARGIN)
                tif = os.path.join(td, stem + ".tif")
                warp_to_grid(im["src"], tif, grid, (minx, miny, maxx, maxy))
                grid_full.append((img_id, stem))
                state = {(c["ix"], c["iy"]): (2 if c["purpose"] == "control" else 1) for c in group}
                cells_t, cells_c = [], []
                for iy in range(iy0, iy1 + 1):
                    for ix in range(ix0, ix1 + 1):
                        cell_id += 1
                        a, b, cc, d = cell_bounds(grid, ix, iy)
                        tr = state.get((ix, iy), 0)
                        fishnet.append((cell_id, f"{a:.6f}", f"{d:.6f}", f"{cc:.6f}", f"{b:.6f}", img_id, tr))
                        if tr == 1:
                            cells_t.append((a, d))
                        elif tr == 2:
                            cells_c.append((a, d))
                pts = []
                for c in group:
                    for x, y in to_grid_xy([(p[0], p[1]) for p in c["points"]], int(grid["epsg"])):
                        pts.append((x, y, 0)); xy.append((f"{x:.6f}", f"{y:.6f}", img_id, 0))
                if fmt == "npy":
                    valid = aoi_mask(im.get("aoi_wkt"), tif, int(grid["epsg"]))
                    for suf, cs in (("", cells_t), ("_control", cells_c)):
                        if not cs:
                            continue
                        X, Y, V = fase0_arrays(tif, cs, pts, PX, RADIOS, extra=valid)
                        acc[suf][0].extend(X); acc[suf][1].extend(Y); acc[suf][2].extend(V)
            _index_npy(acc, start, im, npy_index)
        if fmt == "npy":
            for suf, (X, Y, V) in acc.items():
                if not X:
                    continue
                save_npy(os.path.join(ta, f"input_array_3bands{suf}_v1.npy"), np.array(X))
                save_npy(os.path.join(ta, f"output_array_3bands{suf}_v1.npy"), np.array(Y))
                save_npy(os.path.join(ta, f"valid_array_3bands{suf}_v1.npy"), np.array(V))
            with open(os.path.join(ta, "imagenes_npy.csv"), "w", newline="") as fh:
                csv.writer(fh).writerows(npy_index)
        # Copia en el orden LOCAL (…,train,image) para fase0_local.py / armar_subida.py
        fishnet_local = [r[:5] + (r[6], r[5]) for r in fishnet]
        for name, rows in (("modelo_grid_extent_full.csv", grid_full), ("modelo_fishnet_grid_extent.csv", fishnet),
                           ("modelo_fishnet_grid_extent_local.csv", fishnet_local), ("modelo_xy_deadtree.csv", xy)):
            with open(os.path.join(ts, name), "w", newline="") as fh:
                csv.writer(fh).writerows(rows)
        with open(os.path.join(root, "LEEME.txt"), "w") as fh:
            fh.write(README.format(n=req["round_number"], model=req.get("model"), date=datetime.now().strftime("%Y-%m-%d %H:%M"),
                                   fmt="QGIS / subida" if fmt == "qgis" else "npy (Fase 0)", epsg="/".join(map(str, sorted(epsg_seen))) or "?",
                                   m=CTX_MARGIN))
        excl = req.get("excluded_cells") or []
        if excl or from_samples:
            with open(os.path.join(root, "EXCLUIDAS_Y_RESPALDO.txt"), "w") as fh:
                if from_samples:
                    fh.write("Imágenes armadas con el RECORTE GUARDADO de la celda (la imagen original se borró):\n"
                             "  250 px exactos, sin margen. Para entrenar usar el npy de 3_train_array (ya incluye el margen).\n")
                    fh.writelines(f"  {s_}\n" for s_ in from_samples)
                    fh.write("\n")
                if excl:
                    fh.write("Celdas listas que NO entraron en esta descarga:\n")
                    fh.writelines(f"  {e.get('image_name') or e.get('job_id')} · celda {e['ix']},{e['iy']} · "
                                  f"{e.get('reason', 'menos del 50 % dentro del AOI')}\n" for e in excl)
        zpath = os.path.join(tmp, "export.zip")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for dirpath, _, files in os.walk(root):
                for fn in files:
                    full = os.path.join(dirpath, fn)
                    if fmt == "npy" and "0_traindata" in full:
                        continue        # el npy ya trae los píxeles; no duplicar el tif
                    z.write(full, os.path.relpath(full, tmp))
        store_put(zpath, req["key"])
        return req["key"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def process_export_request(req: dict, get_conn, gcs_bucket: str = "timbermap-data") -> dict:
    for im in req["images"]:
        if not im.get("src") and not im.get("missing_image"):
            im["src"] = req.get("src") or f"/vsigs/{gcs_bucket}/{im['image_gcs_path']}"
    conn = get_conn(); cur = conn.cursor()
    try:
        try:
            key = build_export(req)
            cur.execute("UPDATE annotation_exports SET status = 'ok', gcs_key = %s, error = NULL, updated_at = now() WHERE id = %s",
                        (key, req["export_id"]))
            conn.commit(); return {"status": "ok", "key": key}
        except Exception as e:
            log.exception("annotation export %s failed", req.get("export_id"))
            conn.rollback()
            cur.execute("UPDATE annotation_exports SET status = 'error', error = %s, updated_at = now() WHERE id = %s",
                        (str(e)[:500], req["export_id"]))
            conn.commit(); return {"status": "error", "error": str(e)[:500]}
    finally:
        cur.close(); conn.close()
