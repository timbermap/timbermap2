"""
Grilla de anotación = la MISMA grilla de tiles que usó el ml-worker en la
fase 1 (inferencia) de un job de conteo.

Cómo arma la grilla el ml-worker (workers/ml/pipeline.py::run_pipeline):
  1. Descarga el raster ORIGINAL subido (images.gcs_path, en su CRS nativo —
     no el COG de display en EPSG:3857).
  2. geo_utils.resample_to_gsd_if_needed: si el GSD real difiere más de 5%
     del required_gsd_cm del modelo, gdal.Warp(xRes=yRes=gsd*k) — k es el
     factor de Web Mercator (1/cos(lat)) para rasters en 3857 o geográficos
     (estos últimos además se reproyectan a EPSG:3857). Si está dentro del
     5%, NO remuestrea y el raster queda tal cual.
  3. geo_utils.clip_raster_to_vector: si hay AOI, gdal.Warp(outputBounds=
     bbox del AOI reproyectado al CRS del raster) — recorta al BBOX del AOI,
     así que el origen de la grilla pasa a ser la esquina superior-izquierda
     de ese bbox (no la de la imagen).
  4. tile_processor.run_tile_inference: tiles de tile_size px (250 por
     default) desde el píxel (0,0) del raster resultante, sin solapamiento.

La API no tiene GDAL/rasterio, así que este módulo:
  * lee la cabecera GeoTIFF del original con lecturas por rango de GCS
    (parser TIFF/BigTIFF mínimo en Python puro), y
  * reproduce los pasos 2-4 con la misma aritmética que gdalwarp
    (nPixels = round(extent/res); con -te sin -tr, res = extent/nPixels).
Las reproyecciones de puntos/AOI se delegan a PostGIS (objeto `geo`).

Desde 2026-11 el ml-worker guarda además la grilla exacta en
jobs.summary.tile_grid — si está presente se usa directamente (exacta por
construcción) y todo lo de abajo es solo el fallback para jobs viejos.
Verificado localmente contra GDAL real: ver tests/test_annotation_grid.py.
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from typing import Callable, Optional, Protocol


class GridUnavailable(Exception):
    """No se puede reconstruir la grilla (formato no GeoTIFF, CRS sin EPSG,
    raster rotado, etc.). El mensaje es apto para mostrar al usuario."""


# ── Cabecera GeoTIFF ──────────────────────────────────────────────────────────

@dataclass
class RasterHeader:
    width: int
    height: int
    x0: float      # esquina sup-izq (borde del píxel, convención GDAL PixelIsArea)
    y0: float
    px: float      # tamaño de píxel en X (positivo)
    py: float      # tamaño de píxel en Y (positivo)
    epsg: int
    geographic: bool


_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8,
               11: 4, 12: 8, 16: 8, 17: 8, 18: 8}
_TYPE_FMT = {1: "B", 3: "H", 4: "I", 8: "h", 9: "i", 11: "f", 12: "d",
             16: "Q", 17: "q"}

_WANTED_TAGS = {256, 257, 33550, 33922, 34264, 34735}


def read_geotiff_header(read_range: Callable[[int, int], bytes]) -> RasterHeader:
    """read_range(offset, length) -> bytes. Solo lee el primer IFD (la imagen
    a resolución completa) y sus tags geo."""
    head = read_range(0, 65536)
    if len(head) < 16:
        raise GridUnavailable("El archivo original no es un GeoTIFF legible.")
    bo = head[:2]
    if bo == b"II":
        e = "<"
    elif bo == b"MM":
        e = ">"
    else:
        raise GridUnavailable("La imagen original no es GeoTIFF; no se puede reconstruir la grilla del modelo.")
    magic = struct.unpack(e + "H", head[2:4])[0]
    big = magic == 43
    if magic not in (42, 43):
        raise GridUnavailable("La imagen original no es GeoTIFF; no se puede reconstruir la grilla del modelo.")

    cache = {"buf": head, "start": 0}

    def get(off: int, n: int) -> bytes:
        b, s = cache["buf"], cache["start"]
        if off >= s and off + n <= s + len(b):
            return b[off - s: off - s + n]
        data = read_range(off, max(n, 65536))
        cache["buf"], cache["start"] = data, off
        return data[:n]

    if big:
        ifd_off = struct.unpack(e + "Q", get(8, 8))[0]
        n_entries = struct.unpack(e + "Q", get(ifd_off, 8))[0]
        entry_size, first, cnt_fmt, off_fmt, inline = 20, ifd_off + 8, "Q", "Q", 8
    else:
        ifd_off = struct.unpack(e + "I", get(4, 4))[0]
        n_entries = struct.unpack(e + "H", get(ifd_off, 2))[0]
        entry_size, first, cnt_fmt, off_fmt, inline = 12, ifd_off + 2, "I", "I", 4

    raw = get(first, n_entries * entry_size)
    tags: dict[int, tuple] = {}
    for i in range(n_entries):
        ent = raw[i * entry_size:(i + 1) * entry_size]
        tag, typ = struct.unpack(e + "HH", ent[:4])
        if tag not in _WANTED_TAGS:
            continue
        cnt_size = 8 if big else 4
        count = struct.unpack(e + cnt_fmt, ent[4:4 + cnt_size])[0]
        val_bytes = ent[4 + cnt_size:]
        size = _TYPE_SIZES.get(typ, 1) * count
        if size <= inline:
            data = val_bytes[:size]
        else:
            data = get(struct.unpack(e + off_fmt, val_bytes)[0], size)
        fmt = _TYPE_FMT.get(typ)
        if fmt is None:
            continue
        tags[tag] = struct.unpack(e + fmt * count, data)

    try:
        width, height = int(tags[256][0]), int(tags[257][0])
    except KeyError:
        raise GridUnavailable("Cabecera TIFF incompleta (sin tamaño de imagen).")

    if 34264 in tags:  # ModelTransformationTag (4x4)
        m = tags[34264]
        if abs(m[1]) > 1e-12 or abs(m[4]) > 1e-12:
            raise GridUnavailable("El raster original está rotado; no soportado para anotación.")
        px, py = m[0], -m[5]
        x0, y0 = m[3], m[7]
    elif 33550 in tags and 33922 in tags:
        sx, sy = tags[33550][0], tags[33550][1]
        ti, tj, _, tx, ty, _ = tags[33922][:6]
        px, py = sx, sy
        x0 = tx - ti * sx
        y0 = ty + tj * sy
    else:
        raise GridUnavailable("El TIFF original no tiene georreferenciación interna (¿usa .tfw/.aux.xml?).")

    keys = tags.get(34735)
    if not keys:
        raise GridUnavailable("El TIFF original no tiene GeoKeys (CRS desconocido).")
    geokeys = {}
    for k in range(keys[3]):
        kid, loc, _cnt, val = keys[4 + 4 * k: 8 + 4 * k]
        if loc == 0:
            geokeys[kid] = val
    model_type = geokeys.get(1024)
    raster_type = geokeys.get(1025, 1)
    if model_type == 2 or (model_type is None and 3072 not in geokeys):
        epsg = geokeys.get(2048)
        geographic = True
    else:
        epsg = geokeys.get(3072)
        geographic = False
    if not epsg or epsg == 32767:
        raise GridUnavailable("El CRS del raster original no tiene código EPSG; no soportado para anotación.")

    if raster_type == 2:  # PixelIsPoint → GDAL lo desplaza medio píxel
        x0 -= px / 2
        y0 += py / 2

    return RasterHeader(width, height, float(x0), float(y0), float(px), float(py),
                        int(epsg), geographic)


# ── Grilla ────────────────────────────────────────────────────────────────────

@dataclass
class TileGrid:
    epsg: int
    origin_x: float
    origin_y: float
    res_x: float
    res_y: float
    width: int
    height: int
    tile_size: int
    source: str            # "summary" (exacta, guardada por el worker) | "reconstruida"
    resampled: bool = False

    @property
    def ncols(self) -> int:
        return math.ceil(self.width / self.tile_size)

    @property
    def nrows(self) -> int:
        return math.ceil(self.height / self.tile_size)

    def cell_bounds(self, ix: int, iy: int) -> tuple[float, float, float, float]:
        """(minx, miny, maxx, maxy) del tile (ix, iy) en el CRS de la grilla.
        Igual que tile_processor: tile [col:col+ts] sin recortar al borde del
        raster — el último tile puede salirse, el worker lo rellena con 0."""
        ts = self.tile_size
        minx = self.origin_x + ix * ts * self.res_x
        maxx = self.origin_x + (ix + 1) * ts * self.res_x
        maxy = self.origin_y - iy * ts * self.res_y
        miny = self.origin_y - (iy + 1) * ts * self.res_y
        return minx, miny, maxx, maxy

    def to_dict(self) -> dict:
        return {"epsg": self.epsg, "origin_x": self.origin_x, "origin_y": self.origin_y,
                "res_x": self.res_x, "res_y": self.res_y, "width": self.width,
                "height": self.height, "tile_size": self.tile_size, "source": self.source,
                "resampled": self.resampled, "ncols": self.ncols, "nrows": self.nrows}


class GeoOps(Protocol):
    def transform(self, x: float, y: float, from_epsg: int, to_epsg: int) -> tuple[float, float]: ...
    def geod_distance_m(self, lon1: float, lat1: float, lon2: float, lat2: float) -> float: ...
    def aoi_bounds(self, epsg: int) -> Optional[tuple[float, float, float, float]]: ...


def grid_from_summary(tg: dict, default_tile_size: int) -> TileGrid:
    return TileGrid(int(tg["epsg"]), float(tg["origin_x"]), float(tg["origin_y"]),
                    float(tg["res_x"]), float(tg["res_y"]), int(tg["width"]), int(tg["height"]),
                    int(tg.get("tile_size") or default_tile_size), source="summary")


def _gdal_npix(extent: float, res: float) -> int:
    # gdalwarp_lib.cpp: nPixels = (int)((dfMaxX - dfMinX + dfXRes/2) / dfXRes)
    return max(1, int((extent + res / 2.0) / res))


def reconstruct_grid(hdr: RasterHeader, required_gsd_cm: Optional[float],
                     tile_size: int, geo: GeoOps, has_aoi: bool,
                     tolerance: float = 0.05) -> TileGrid:
    """Reproduce resample_to_gsd_if_needed + clip_raster_to_vector +
    la grilla de run_tile_inference (ver docstring del módulo)."""
    epsg, geographic = hdr.epsg, hdr.geographic
    x0, y0, px, py, W, H = hdr.x0, hdr.y0, hdr.px, hdr.py, hdr.width, hdr.height

    # ── web_mercator_scale_factor / _center_latitude ──
    lat = None
    if geographic:
        lat = y0 - H * py / 2
    elif epsg == 3857:
        _, lat = geo.transform(x0 + W * px / 2, y0 - H * py / 2, 3857, 4326)
    k = 1.0 / math.cos(math.radians(lat)) if lat is not None else 1.0

    resampled = False
    if required_gsd_cm:
        # ── get_pixel_size_cm ──
        if geographic:
            dist_m = geo.geod_distance_m(x0, y0, x0 + px, y0)
        else:
            dist_m = px
            if epsg == 3857:
                dist_m /= k
        actual_cm = dist_m * 100
        target = float(required_gsd_cm)
        if actual_cm > 0 and abs(actual_cm - target) / target > tolerance:
            tr = target / 100 * k
            if geographic:
                minX, maxY = geo.transform(x0, y0, epsg, 3857)
                maxX, minY = geo.transform(x0 + W * px, y0 - H * py, epsg, 3857)
                epsg, geographic = 3857, False
            else:
                minX, maxX, maxY, minY = x0, x0 + W * px, y0, y0 - H * py
            W = _gdal_npix(maxX - minX, tr)
            H = _gdal_npix(maxY - minY, tr)
            x0, y0, px, py = minX, maxY, tr, tr
            resampled = True

    if has_aoi:
        b = geo.aoi_bounds(epsg)
        if b:
            minx, miny, maxx, maxy = b
            # -te sin -tr: resolución sugerida por GDALSuggestedWarpOutput2
            # (identidad → la misma del raster), luego ajustada para que el
            # extent entre exacto en nPixels.
            nP = _gdal_npix(maxx - minx, px)
            nL = _gdal_npix(maxy - miny, py)
            px = (maxx - minx) / nP
            py = (maxy - miny) / nL
            x0, y0, W, H = minx, maxy, nP, nL

    return TileGrid(epsg, x0, y0, px, py, W, H, tile_size, source="reconstruida",
                    resampled=resampled)
