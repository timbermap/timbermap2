"""
Verifica que annotation_grid.reconstruct_grid reproduce EXACTAMENTE la grilla
de tiles del ml-worker, corriendo las funciones reales del worker
(workers/ml/geo_utils.resample_to_gsd_if_needed + clip_raster_to_vector) con
GDAL local sobre GeoTIFFs sintéticos.

Solo para desarrollo local (necesita rasterio/fiona/pyproj/GDAL, que la API
no tiene en producción):
    cd apps/api && python3 -m pytest -q tests/test_annotation_grid.py
"""
import json
import math
import os
import sys
import tempfile
import uuid

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from pyproj import Geod, Transformer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))                                   # apps/api
sys.path.insert(0, os.path.join(HERE, "..", "..", "..", "workers", "ml"))   # workers/ml

import annotation_grid as ag   # noqa: E402
import geo_utils               # noqa: E402  (worker real)

_GEOD = Geod(ellps="WGS84")


class PyprojGeo:
    def __init__(self, aoi_geojson=None):
        self.aoi = aoi_geojson

    def transform(self, x, y, f, t):
        return Transformer.from_crs(f"EPSG:{f}", f"EPSG:{t}", always_xy=True).transform(x, y)

    def geod_distance_m(self, lon1, lat1, lon2, lat2):
        return _GEOD.inv(lon1, lat1, lon2, lat2)[2]

    def aoi_bounds(self, epsg):
        if not self.aoi:
            return None
        tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
        xs, ys = [], []
        for x, y in self.aoi["coordinates"][0]:
            a, b = tr.transform(x, y)
            xs.append(a); ys.append(b)
        return min(xs), min(ys), max(xs), max(ys)


def _make_tif(path, epsg, x0, y0, px, py, w, h, bigtiff=False, point=False):
    prof = dict(driver="GTiff", width=w, height=h, count=3, dtype="uint8",
                crs=f"EPSG:{epsg}", transform=from_origin(x0, y0, px, py),
                tiled=True, compress="deflate")
    if bigtiff:
        prof["BIGTIFF"] = "YES"
    with rasterio.open(path, "w", **prof) as dst:
        dst.write(np.random.randint(0, 255, (3, h, w), dtype=np.uint8))
        if point:
            dst.update_tags(AREA_OR_POINT="Point")


def _worker_grid(path, gsd, aoi, tmp):
    jid = uuid.uuid4().hex[:8]
    cwd = os.getcwd(); os.chdir(tmp)
    try:
        out, info = geo_utils.resample_to_gsd_if_needed(path, gsd, f"anotest_{jid}")
        if aoi:
            gj = f"{tmp}/{jid}_aoi.geojson"
            with open(gj, "w") as f:
                json.dump({"type": "Feature", "geometry": aoi, "properties": {}}, f)
            shp = geo_utils.geojson_to_shp(gj, f"anotest_{jid}")
            out = geo_utils.clip_raster_to_vector(out, shp, f"anotest_{jid}")
    finally:
        os.chdir(cwd)
    with rasterio.open(out) as s:
        return s.crs.to_epsg(), s.transform, s.width, s.height, info["resampled"]


def _reader(path):
    def rr(off, n):
        with open(path, "rb") as f:
            f.seek(off); return f.read(n)
    return rr


AOI = {"type": "Polygon", "coordinates": [[
    [-57.6012, -32.4021], [-57.5978, -32.4019], [-57.5975, -32.4049],
    [-57.6009, -32.4052], [-57.6012, -32.4021]]]}

# (nombre, epsg, x0, y0, px, py, w, h, kwargs)
CASES = [
    ("utm_8cm_resample",   32721, 443000.0, 6414500.0, 0.08, 0.08, 6000, 5000, {}),
    ("utm_10cm_sin_resample", 32721, 443000.0, 6414500.0, 0.1015, 0.1015, 5000, 4500, {}),
    ("utm_5cm_bigtiff",    32721, 443010.3, 6414480.7, 0.05, 0.05, 9000, 8000, {"bigtiff": True}),
    ("utm_pixel_is_point", 32721, 443000.0, 6414500.0, 0.07, 0.07, 6000, 6000, {"point": True}),
    ("mercator_5cm",       3857, -6412300.0, -3816600.0, 0.06, 0.06, 7000, 7000, {}),
    ("geographic_deg",     4326, -57.6030, -32.4000, 7.0e-7, 7.0e-7, 6000, 6000, {}),
]


@pytest.mark.parametrize("aoi", [None, AOI], ids=["sin_aoi", "con_aoi"])
@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_grid_matches_worker(case, aoi, tmp_path):
    name, epsg, x0, y0, px, py, w, h, kw = case
    path = str(tmp_path / f"{name}.tif")
    _make_tif(path, epsg, x0, y0, px, py, w, h, **kw)

    hdr = ag.read_geotiff_header(_reader(path))
    with rasterio.open(path) as s:
        assert hdr.width == s.width and hdr.height == s.height
        assert hdr.epsg == s.crs.to_epsg()
        assert math.isclose(hdr.x0, s.transform.c, abs_tol=1e-9)
        assert math.isclose(hdr.y0, s.transform.f, abs_tol=1e-9)

    w_epsg, w_t, w_w, w_h, w_res = _worker_grid(path, 10, aoi, str(tmp_path))
    g = ag.reconstruct_grid(hdr, 10, 250, PyprojGeo(aoi), has_aoi=aoi is not None)

    assert g.epsg == w_epsg
    assert g.resampled == w_res
    assert (g.width, g.height) == (w_w, w_h), (g.width, g.height, w_w, w_h)
    # Error de origen en fracción de píxel (lo que importa para alinear tiles)
    assert abs(g.origin_x - w_t.c) / abs(w_t.a) < 0.01, (g.origin_x, w_t.c)
    assert abs(g.origin_y - w_t.f) / abs(w_t.e) < 0.01, (g.origin_y, w_t.f)
    # Deriva acumulada en el último tile < 0.05 px
    span = g.ncols * g.tile_size
    assert abs(g.res_x - abs(w_t.a)) * span / abs(w_t.a) < 0.05
    assert abs(g.res_y - abs(w_t.e)) * g.nrows * g.tile_size / abs(w_t.e) < 0.05


def test_no_tiff_rejected():
    with pytest.raises(ag.GridUnavailable):
        ag.read_geotiff_header(lambda o, n: b"\xff\xd8\xff\xe0" + b"\0" * 100)
