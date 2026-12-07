"""
workers/raster/ingest_errors.py
User-facing messages for raster ingest failures.

Raw GDAL errors ("no affine transformation and no GCPs", "JPEGLib: Not a
JPEG file: starts with 0x00 0x00", ...) mean nothing to a client. Each
ingest path (ingest_job.py — the Cloud Run Job — and main.py's _do_ingest)
runs the early check below right after the file is local, and maps any
exception through friendly_ingest_error() before writing it to the DB. The
raw text still goes to the logs and to images.error_detail (admin only).
"""

import re


class IngestUserError(Exception):
    """Failure whose message is already written for the end user."""


MSG_NOT_GEOREFERENCED = (
    "La imagen no está georreferenciada (no tiene coordenadas). Subí un "
    "GeoTIFF; si tenés el JPG con su archivo .jgw/.aux.xml, convertilo "
    "antes a GeoTIFF (por ej. en QGIS: clic derecho › Exportar › Guardar como)."
)
# NOTE: the web uploader can't send sidecars today (each file gets its own
# UUID name in GCS and its own image row/ingest, and the picker only accepts
# .tif) — so the message asks for a GeoTIFF instead of "upload the .jgw too".

MSG_CORRUPT = (
    "El archivo está dañado o incompleto (bloques internos ilegibles). "
    "Volvé a exportar el ortomosaico, idealmente con compresión LZW o DEFLATE."
)

MSG_UNREADABLE = (
    "No se pudo leer el archivo como imagen raster. Verificá que sea un "
    "GeoTIFF válido."
)

MSG_TOO_LARGE = (
    "La imagen es demasiado grande para procesarla. Reducí la resolución o "
    "el área antes de subirla."
)

MSG_OUT_OF_RESOURCES = (
    "El procesamiento se quedó sin memoria o disco. Probá subir la imagen "
    "con menor resolución o recortada."
)

MSG_GENERIC = (
    "No se pudo procesar la imagen. Si el problema persiste, escribinos a "
    "soporte."
)

# Read errors that mean the file's internal blocks are broken: truncated
# upload, zeroed tiles, half-written export.
_CORRUPT_PATTERNS = [
    r"JPEGLib",
    r"Not a JPEG file",
    r"TIFFReadEncodedTile",
    r"TIFFReadEncodedStrip",
    r"TIFFFillTile",
    r"TIFFFillStrip",
    r"Read error at",
    r"truncated",
    r"premature end",
    r"IReadBlock failed",
    r"LZWDecode",
    r"ZIPDecode",
    r"Decoding error",
    r"Corrupt",
    r"Seek error",
    r"Cannot read TIFF directory",
]

_NOT_GEOREF_PATTERNS = [
    r"no affine transformation and no GCPs",
    r"Unable to compute a transformation between pixel/line",
    r"no geotransform",
]

_UNREADABLE_PATTERNS = [
    r"not recognized as (a )?(being in a )?supported (file|dataset) format",
    r"not recognised as a supported",
    r"Cannot open ",
]


def _matches(raw: str, patterns) -> bool:
    return any(re.search(p, raw, re.IGNORECASE) for p in patterns)


def friendly_ingest_error(exc_or_msg) -> str:
    """Raw exception/message → Spanish text for the client."""
    if isinstance(exc_or_msg, IngestUserError):
        return str(exc_or_msg)
    raw = str(exc_or_msg or "")
    if _matches(raw, _NOT_GEOREF_PATTERNS):
        return MSG_NOT_GEOREFERENCED
    if _matches(raw, _CORRUPT_PATTERNS):
        return MSG_CORRUPT
    if raw.startswith("Image too large to process"):
        return MSG_TOO_LARGE
    if "killed by signal" in raw or "No space left on device" in raw:
        return MSG_OUT_OF_RESOURCES
    if _matches(raw, _UNREADABLE_PATTERNS):
        return MSG_UNREADABLE
    return MSG_GENERIC


def validate_georeferencing(path: str) -> None:
    """Fail fast (before the heavy gdalwarp) when the raster has no CRS,
    no geotransform and no GCPs — e.g. a bare JPG exported without its
    .jgw world file. GDAL picks up .jgw/.aux.xml/.prj sidecars sitting next
    to the file automatically, so this only fires when there is truly
    nothing to place the image on the map."""
    from osgeo import gdal
    gdal.UseExceptions()
    try:
        ds = gdal.Open(path)
    except RuntimeError as e:
        raise IngestUserError(friendly_ingest_error(e)) from e
    if ds is None:
        raise IngestUserError(MSG_UNREADABLE)

    # GetGeoTransform(can_return_null=True) returns None when the dataset
    # has no real geotransform, instead of the (0,1,0,0,0,1) default.
    gt = ds.GetGeoTransform(can_return_null=True)
    has_gt = gt is not None and tuple(gt) != (0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    has_crs = bool(ds.GetProjection())
    has_gcps = ds.GetGCPCount() > 0
    ds = None

    if has_gcps:
        return
    if not has_gt:
        raise IngestUserError(MSG_NOT_GEOREFERENCED)
    if not has_crs:
        # Geotransform without CRS (e.g. .jgw but no .prj/.aux.xml): gdalwarp
        # can't reproject to 3857 without a source SRS.
        raise IngestUserError(MSG_NOT_GEOREFERENCED)
