"""Pruebas locales de annotation_samples (raster-worker). Necesita GDAL y,
para la comparación exacta, OpenCV + el fase0_local.py original de Sebas:
    cd workers/raster && python3 -m pytest -q tests/test_annotation_samples.py"""
import csv, importlib.util, io, json, os, sys, tempfile
import numpy as np, pytest, rasterio
from rasterio.transform import from_origin

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import annotation_samples as A  # noqa: E402

FASE0 = "/Users/snojekba/Documents/00_AI_Timbermap/_prueba_01_MdP_RGB/fase0_local.py"


def _img(path, w=900, h=800, x0=443000.0, y0=6414500.0, res=0.1):
    rng = np.random.default_rng(3)
    with rasterio.open(path, "w", driver="GTiff", width=w, height=h, count=3, dtype="uint8", crs="EPSG:32721",
                       transform=from_origin(x0, y0, res, res)) as d:
        d.write(rng.integers(0, 255, (3, h, w), dtype=np.uint8))


def test_stencils_match_cv2():
    cv2 = pytest.importorskip("cv2")
    for r in range(7):
        c = np.zeros((15, 15), np.uint8)
        for j in range(r + 1):
            cv2.circle(c, (7, 7), r - j, 1)
        ys, xs = np.nonzero(c)
        assert sorted((int(x - 7), int(y - 7)) for x, y in zip(xs, ys)) == sorted(A.STENCILS[r])


@pytest.mark.skipif(not os.path.exists(FASE0), reason="fase0_local.py no disponible")
def test_fase0_identico_al_script_de_sebas(tmp_path):
    pytest.importorskip("cv2")
    spec = importlib.util.spec_from_file_location("fase0_local", FASE0); f0 = importlib.util.module_from_spec(spec); spec.loader.exec_module(f0)
    sub = tmp_path / "subida"; (sub / "0_traindata").mkdir(parents=True); (sub / "1_trainshapes").mkdir()
    tif = str(sub / "0_traindata" / "IMG7.tif"); _img(tif)
    # celdas de 25 m (250 px a 10 cm) a partir de esquinas arbitrarias; puntos de clases 0/1/2/3
    cells = [(443010.37, 6414480.21), (443035.37, 6414480.21), (443010.37, 6414455.21), (443041.9, 6414451.7)]
    rng = np.random.default_rng(5)
    pts = [(443000 + rng.uniform(5, 85), 6414500 - rng.uniform(5, 75), int(rng.integers(0, 4))) for _ in range(400)]
    with open(sub / "1_trainshapes" / "modelo_grid_extent_full.csv", "w") as fh:
        fh.write("id,ImageId\n7,IMG7\n")
    with open(sub / "1_trainshapes" / "modelo_fishnet_grid_extent.csv", "w") as fh:
        w = csv.writer(fh); w.writerow(["id", "left", "top", "right", "bottom", "train", "image"])
        for i, (x, y) in enumerate(cells):
            w.writerow([i, x, y, x + 25, y - 25, 1, 7])
    with open(sub / "1_trainshapes" / "modelo_xy_deadtree.csv", "w") as fh:
        w = csv.writer(fh); w.writerow(["X", "Y", "id", "clase"])
        for x, y, c in pts:
            w.writerow([x, y, 7, c])
    Xr, Yr = f0.generar(str(sub), "7", px=250, radios=(5, 4, 3))
    Xm, Ym, _ = A.fase0_arrays(tif, cells, pts, 250, (5, 4, 3))
    assert np.array_equal(Xr, np.array(Xm)) and np.array_equal(Yr, np.array(Ym))
    assert int(np.array(Ym).sum()) > 0


def test_sample_local_store(tmp_path, monkeypatch):
    store = tmp_path / "store"; monkeypatch.setattr(A, "STORE_DIR", str(store))
    src = str(tmp_path / "orig.tif"); _img(src, res=0.08)          # original a 8 cm → la grilla es a 10 cm
    grid = {"epsg": 32721, "origin_x": 443004.0, "origin_y": 6414493.0, "res_x": 0.1, "res_y": 0.1, "tile_size": 250}
    # puntos en lon/lat dentro de la celda (1,1)
    from pyproj import Transformer
    tr = Transformer.from_crs("EPSG:32721", "EPSG:4326", always_xy=True)
    pts = [list(tr.transform(443004 + 25 + dx, 6414493 - 25 - dy)) + ["new"] for dx, dy in [(3, 3), (10, 12), (20, 4)]]
    aoi = "POLYGON((%s))" % ",".join("%f %f" % tr.transform(x, y) for x, y in
                                     [(443000, 6414500), (443041, 6414500), (443041, 6414420), (443000, 6414420), (443000, 6414500)])
    out = A.sample({"sample_id": "s1", "src": src, "grid": grid, "ix": 1, "iy": 1, "points": pts, "aoi_wkt": aoi,
                    "prefix": "mod/ronda_1/job_1_1_v3", "meta": {"cell_version": 3}})
    d = store / "mod/ronda_1/job_1_1_v3"
    for f in ("cell.tif", "mask.tif", "thumb.png", "points.geojson", "meta.json", "input_array_3bands_v3.npy",
              "output_array_3bands_v3.npy", "valid_array_3bands_v3.npy"):
        assert (d / f).exists(), f
    with rasterio.open(d / "cell.tif") as c:
        assert (c.width, c.height) == (250, 250) and abs(c.transform.a - 0.1) < 1e-9
        assert abs(c.transform.c - (443004 + 25)) < 1e-6 and abs(c.transform.f - (6414493 - 25)) < 1e-6
    X = np.load(d / "input_array_3bands_v3.npy"); Y = np.load(d / "output_array_3bands_v3.npy"); V = np.load(d / "valid_array_3bands_v3.npy")
    assert X.shape == (1, 250, 250, 3) and Y.shape == (1, 250, 250, 1) and V.shape == (1, 250, 250, 1)
    assert set(np.unique(Y)) == {0, 1} and int(Y.sum()) == 3 * len(A.STENCILS[5])
    meta = json.load(open(d / "meta.json"))
    assert 0.3 < meta["aoi_fraction"] < 1 and meta["n_points"] == 3        # el AOI corta la celda
    assert 0 < V.mean() < 1


def test_cell_identico_al_original_si_la_grilla_coincide(tmp_path, monkeypatch):
    """Original ya a 10 cm y grilla con el mismo origen → el recorte debe ser
    exactamente la ventana del original (sin interpolación que lo altere)."""
    monkeypatch.setattr(A, "STORE_DIR", str(tmp_path / "store"))
    src = str(tmp_path / "o.tif"); _img(src, res=0.1)
    grid = {"epsg": 32721, "origin_x": 443000.0, "origin_y": 6414500.0, "res_x": 0.1, "res_y": 0.1, "tile_size": 250}
    A.sample({"sample_id": "s", "src": src, "grid": grid, "ix": 2, "iy": 1, "points": [], "aoi_wkt": None,
              "prefix": "p", "meta": {"cell_version": 1}})
    with rasterio.open(src) as s, rasterio.open(tmp_path / "store" / "p" / "cell.tif") as c:
        assert np.array_equal(s.read(window=((250, 500), (500, 750))), c.read())
    # El npy del Fase 0 (réplica exacta de fase0_local) recorta con el
    # redondeo de get_scalers (w·w/(w+1)) + ceil: queda corrido ≤1 px de la
    # celda. Imagen y máscara se corren JUNTAS (mismo r0, c0).
    X = np.load(tmp_path / "store" / "p" / "input_array_3bands_v1.npy")
    with rasterio.open(src) as s:
        full = np.moveaxis(s.read(), 0, -1)
    offs = [(dr, dc) for dr in (0, 1) for dc in (0, 1) if np.array_equal(full[250 + dr:500 + dr, 500 + dc:750 + dc], X[0])]
    assert offs, "el npy no coincide con la celda corrida ≤1 px"
    print("desplazamiento Fase 0 (filas, columnas):", offs[0])


def test_copa_del_borde_entra_en_parte_a_la_celda(tmp_path, monkeypatch):
    """Una copa marcada 0,3 m FUERA de la celda (en la banda) dibuja la parte
    de su disco que cae adentro, igual que el Fase 0 (que usa todos los puntos
    de la imagen); una a 1 m ya no llega (radio 5 px = 0,5 m)."""
    monkeypatch.setattr(A, "STORE_DIR", str(tmp_path / "store"))
    src = str(tmp_path / "o.tif"); _img(src, res=0.1)
    grid = {"epsg": 32721, "origin_x": 443000.0, "origin_y": 6414500.0, "res_x": 0.1, "res_y": 0.1, "tile_size": 250}
    from pyproj import Transformer
    tr = Transformer.from_crs("EPSG:32721", "EPSG:4326", always_xy=True)
    x_right = 443000 + 3 * 25.0                       # borde derecho de la celda (2, 1)
    def run(dx, name):
        pts = [list(tr.transform(x_right + dx, 6414500 - 37.5)) + ["new"]]
        A.sample({"sample_id": "s", "src": src, "grid": grid, "ix": 2, "iy": 1, "points": pts, "aoi_wkt": None,
                  "prefix": name, "meta": {"cell_version": 1}})
        return np.load(tmp_path / "store" / name / "output_array_3bands_v1.npy")
    near, far = run(0.3, "cerca"), run(1.0, "lejos")
    assert 0 < int(near.sum()) < len(A.STENCILS[5]) and int(near[0, :, -3:, 0].sum()) > 0
    assert int(far.sum()) == 0


def test_export_con_imagen_borrada_usa_recortes_guardados(tmp_path, monkeypatch):
    """Si la imagen original de un job se borró, la descarga arma esa parte con
    el recorte guardado (cell.tif + npy) y lista las celdas excluidas."""
    import zipfile
    store = tmp_path / "store"; monkeypatch.setattr(A, "STORE_DIR", str(store))
    src = str(tmp_path / "o.tif"); _img(src, res=0.1)
    grid = {"epsg": 32721, "origin_x": 443000.0, "origin_y": 6414500.0, "res_x": 0.1, "res_y": 0.1, "tile_size": 250}
    from pyproj import Transformer
    tr = Transformer.from_crs("EPSG:32721", "EPSG:4326", always_xy=True)
    pts = [list(tr.transform(443000 + 25 + 5, 6414500 - 25 - 5)) + ["new"]]
    A.sample({"sample_id": "s", "src": src, "grid": grid, "ix": 1, "iy": 1, "points": pts, "aoi_wkt": None,
              "prefix": "mod/ronda_1/borrada_1_1_v4", "meta": {"cell_version": 4}})
    x_npy = np.load(store / "mod/ronda_1/borrada_1_1_v4" / "input_array_3bands_v4.npy")
    os.remove(src)                                   # el cliente borra la imagen
    src2 = str(tmp_path / "viva.tif"); _img(src2, res=0.1)
    cell_pts = [[p[0], p[1]] for p in pts]
    for fmt in ("npy", "qgis"):
        key = f"tmp/exp_{fmt}.zip"
        A.build_export({"format": fmt, "round_number": 1, "model": "m", "key": key, "images": [
            {"job_id": "j-viva", "image_name": "viva.tif", "src": src2, "aoi_wkt": None, "grid": grid,
             "cells": [{"ix": 0, "iy": 0, "purpose": "train", "points": cell_pts}]},
            {"job_id": "j-borrada", "image_name": "borrada.tif", "missing_image": True, "src": None, "aoi_wkt": None,
             "grid": None, "cells": [{"ix": 1, "iy": 1, "purpose": "train", "points": cell_pts,
                                      "sample_prefix": "mod/ronda_1/borrada_1_1_v4", "sample_version": 4}]}],
            "excluded_cells": [{"job_id": "j-borrada", "image_name": "borrada.tif", "ix": 2, "iy": 1,
                                "reason": "imagen original borrada y sin recorte guardado"}]})
        z = zipfile.ZipFile(store / key)
        names = z.namelist()
        txt = z.read("ronda_1/EXCLUIDAS_Y_RESPALDO.txt").decode()
        assert "celda 2,1" in txt and "2_borrada_celda_1_1" in txt
        fish = z.read("ronda_1/1_trainshapes/modelo_fishnet_grid_extent.csv").decode().splitlines()
        assert any(r.endswith(",2,1") for r in fish[1:])          # celda de la imagen 2, train=1
        if fmt == "npy":
            allx = np.load(io.BytesIO(z.read("ronda_1/3_train_array/input_array_3bands_v1.npy")))
            assert allx.shape[0] == 2 and np.array_equal(allx[1:2], x_npy)          # viva (fila 0) + borrada (fila 1)
            assert "ronda_1/3_train_array/input_array_3bands_v2.npy" not in names
            assert "borrada.tif,j-borrada,1,2,0,0" in z.read("ronda_1/3_train_array/imagenes_npy.csv").decode()
        else:
            assert "ronda_1/0_traindata/2_borrada_celda_1_1.tif" in names


def test_export_npy_un_par_por_ronda(tmp_path, monkeypatch):
    """Dos imágenes, una con dos zonas → un solo par npy (+ control) con todas las celdas."""
    import zipfile
    store = tmp_path / "store"; monkeypatch.setattr(A, "STORE_DIR", str(store))
    src = str(tmp_path / "o.tif"); _img(src, w=3000, h=800, res=0.1)
    grid = {"epsg": 32721, "origin_x": 443000.0, "origin_y": 6414500.0, "res_x": 0.1, "res_y": 0.1, "tile_size": 250}
    cells = [{"ix": 0, "iy": 0, "purpose": "train", "points": []}, {"ix": 10, "iy": 0, "purpose": "train", "points": []},
             {"ix": 11, "iy": 0, "purpose": "control", "points": []}]
    A.build_export({"format": "npy", "round_number": 1, "model": "m", "key": "k.zip", "images": [
        {"job_id": "j", "image_name": "img.tif", "src": src, "aoi_wkt": None, "grid": grid, "cells": cells},
        {"job_id": "j2", "image_name": "img2.tif", "src": src, "aoi_wkt": None, "grid": grid,
         "cells": [{"ix": 5, "iy": 1, "purpose": "train", "points": []}]}]})
    z = zipfile.ZipFile(store / "k.zip"); names = z.namelist()
    arr = [n for n in names if n.endswith(".npy")]
    assert sorted(arr) == sorted(f"ronda_1/3_train_array/{k}_array_3bands{s}_v1.npy" for k in ("input", "output", "valid") for s in ("", "_control"))
    assert np.load(io.BytesIO(z.read("ronda_1/3_train_array/input_array_3bands_v1.npy"))).shape[0] == 3
    idx = z.read("ronda_1/3_train_array/imagenes_npy.csv").decode()
    assert "img.tif,j,0,2,0,1" in idx and "img2.tif,j2,2,3,1,1" in idx
