import os
import logging
import zipfile
from pathlib import Path
import numpy as np
import rasterio
import rasterio.warp
from rasterio.crs import CRS
from pyproj import Transformer
from osgeo import gdal, osr, ogr
import fiona
import fiona.transform
from google.cloud import storage

log = logging.getLogger(__name__)

GCS_BUCKET = os.getenv("GCS_BUCKET", "timbermap-data")
gdal.UseExceptions()


def download_from_gcs(gcs_path: str, local_path: str):
    client = storage.Client()
    client.bucket(GCS_BUCKET).blob(gcs_path).download_to_filename(local_path)
    log.info("Downloaded gs://%s/%s → %s", GCS_BUCKET, gcs_path, local_path)


def upload_to_gcs(local_path: str, gcs_path: str, cache_seconds: int = None) -> int:
    """cache_seconds sets Cache-Control on the object — worth it for
    map-viewed COGs, which the browser reads via HTTP range requests:
    without it GCS serves signed-URL objects as 'private, max-age=0', so
    every pan back to an already-viewed area re-fetches from scratch."""
    client = storage.Client()
    blob = client.bucket(GCS_BUCKET).blob(gcs_path)
    if cache_seconds:
        blob.cache_control = f"public, max-age={cache_seconds}"
    blob.upload_from_filename(local_path)
    size = Path(local_path).stat().st_size
    log.info("Uploaded %s → gs://%s/%s (%d bytes)", local_path, GCS_BUCKET, gcs_path, size)
    return size


def get_raster_epsg(raster_path: str) -> int:
    """Returns the EPSG code of a raster."""
    with rasterio.open(raster_path) as src:
        epsg = src.crs.to_epsg() if src.crs else None
    return epsg or 4326


def reproject_vector_to_epsg(input_shp: str, target_epsg: int, job_id: str) -> str:
    """
    Reprojects a shapefile to the target EPSG.
    Returns path to reprojected shapefile in /tmp/.
    """
    out_path = f"/tmp/{job_id}_vector_reproj.shp"
    target_crs = CRS.from_epsg(target_epsg)

    with fiona.open(input_shp) as src:
        src_crs  = src.crs
        src_epsg = CRS.from_user_input(src_crs).to_epsg() if src_crs else None

        if src_epsg == target_epsg:
            log.info("Vector already in EPSG:%d, no reprojection needed", target_epsg)
            return input_shp

        log.info("Reprojecting vector from EPSG:%d → EPSG:%d", src_epsg, target_epsg)

        out_meta = src.meta.copy()
        out_meta['crs'] = target_crs.to_wkt()

        with fiona.open(out_path, 'w', **out_meta) as dst:
            for feature in src:
                geom = fiona.transform.transform_geom(
                    src_crs, target_crs.to_wkt(), feature['geometry']
                )
                dst.write({**feature, 'geometry': geom})

    log.info("Reprojected vector → %s", out_path)
    return out_path


def clip_raster_to_vector(input_tiff: str, vector_path: str, job_id: str) -> str:
    """
    Clips a raster to the bounding box of a vector.
    Automatically reprojects the vector to match the raster CRS.
    """
    out_path = f"/tmp/{job_id}_clipped.tif"

    # Get raster EPSG
    raster_epsg = get_raster_epsg(input_tiff)

    # Reproject vector to raster EPSG if needed
    aligned_vector = reproject_vector_to_epsg(vector_path, raster_epsg, job_id)

    with fiona.open(aligned_vector) as src:
        minx, miny, maxx, maxy = src.bounds

    result = gdal.Warp(
        out_path, input_tiff,
        format="GTiff",
        outputBounds=[minx, miny, maxx, maxy],
        creationOptions=["BLOCKXSIZE=512", "BLOCKYSIZE=512", "BIGTIFF=YES",
                         "TILED=YES", "COMPRESS=LZW"],
    )
    result = None
    log.info("Clipped → %s  (EPSG:%d)", out_path, raster_epsg)
    return out_path


def build_aoi_pixel_geom(vector_path: str, raster_path: str, job_id: str):
    """
    Returns the AOI (every feature in vector_path, unioned) as a shapely
    geometry in PIXEL coordinates of raster_path — used by tile_processor
    to skip inference tiles that have zero overlap with the AOI, instead of
    paying full model cost for every pixel inside the AOI's bounding box
    (clip_raster_to_vector above only crops to that bbox, which can hold a
    lot of dead space for an irregular or elongated shape). Deliberately
    uses `intersects`, not `contains`, wherever this geometry is tested
    against a tile's box — a tile straddling the AOI boundary still counts
    as overlapping, so it's still processed in full and nothing right at
    the edge gets lost; only tiles entirely outside the AOI are skipped.
    Returns None (caller should just skip the optimization) if the vector
    has no features.
    """
    from shapely.geometry import shape
    from shapely.ops import unary_union
    from shapely import affinity

    raster_epsg = get_raster_epsg(raster_path)
    aligned_vector = reproject_vector_to_epsg(vector_path, raster_epsg, job_id)

    with fiona.open(aligned_vector) as src:
        geoms = [shape(feat["geometry"]) for feat in src]
    if not geoms:
        return None
    geom = unary_union(geoms)

    with rasterio.open(raster_path) as rsrc:
        inv = ~rsrc.transform

    # shapely's affine matrix order is [a, b, d, e, xoff, yoff]
    return affinity.affine_transform(geom, [inv.a, inv.b, inv.d, inv.e, inv.c, inv.f])


def _center_latitude(raster_path: str):
    """The raster's center latitude in degrees — directly for a geographic
    CRS, or by projecting an EPSG:3857 raster's center back to EPSG:4326.
    None for any other projected CRS (not the Web-Mercator-style distortion
    this is for, and not a CRS this pipeline expects as a direct upload)."""
    with rasterio.open(raster_path) as src:
        crs = src.crs
        bounds = src.bounds
    cx = (bounds.left + bounds.right) / 2
    cy = (bounds.top + bounds.bottom) / 2
    if crs.is_geographic:
        return cy
    if crs.to_epsg() == 3857:
        from pyproj import Transformer
        transformer = Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True)
        _, lat = transformer.transform(cx, cy)
        return lat
    return None


def web_mercator_scale_factor(raster_path: str) -> float:
    """1.0 for any raster except one that is, or is about to become
    (resample_to_gsd_if_needed reprojecting a geographic source), EPSG:3857
    — Web Mercator's scale factor there is 1/cos(lat), ~1.19-1.22x at
    Uruguay's latitude: a map-unit distance there overstates true ground
    distance by that much, purely as a function of how far the location is
    from the equator (has nothing to do with resolution or warping choices
    — every EPSG:3857 raster has this, uniformly across the frame at the
    scale real orthomosaics span). Multiply a TRUE-meters value by this to
    get the equivalent distance/resolution in the raster's own map units;
    divide a raw map-unit distance by this to get true meters. Used by
    get_pixel_size_cm (reading) and resample_to_gsd_if_needed (writing) so
    neither silently treats "3857 meters" as true ground meters — the same
    distortion get_pixel_size_cm already corrected for geographic (degree)
    rasters, just via a different formula since 3857 is nominally metric."""
    lat = _center_latitude(raster_path)
    if lat is None:
        return 1.0
    import math
    return 1.0 / math.cos(math.radians(lat))


def get_pixel_size_cm(raster_path: str) -> float:
    """Real-world ground sample distance in cm/pixel — geodesically
    accurate even for rasters in a geographic (degrees) CRS, where the raw
    pixel_size in degrees isn't directly comparable to a cm target, and for
    EPSG:3857 rasters, where the raw pixel_size in map-meters overstates
    true ground distance by web_mercator_scale_factor's latitude-dependent
    amount."""
    with rasterio.open(raster_path) as src:
        transform = src.transform
        crs = src.crs
        x0, y0 = transform * (0, 0)
        x1, y1 = transform * (1, 0)
    if crs.is_geographic:
        from pyproj import Geod
        geod = Geod(ellps="WGS84")
        _, _, dist_m = geod.inv(x0, y0, x1, y1)
    else:
        dist_m = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
        if crs.to_epsg() == 3857:
            dist_m /= web_mercator_scale_factor(raster_path)
    return dist_m * 100


def resample_to_gsd_if_needed(input_tiff: str, target_gsd_cm: float, job_id: str,
                               tolerance: float = 0.05) -> tuple[str, dict]:
    """Resamples to target_gsd_cm/pixel if the raster's actual GSD differs
    by more than `tolerance` (default 5%) — models are trained at a
    specific resolution and degrade on mismatched input. Returns
    (path_to_use, info) where info is safe to store on the job for
    auditability, e.g. {"resampled": true, "from_gsd_cm": 8.2, "to_gsd_cm": 10}."""
    actual_cm = get_pixel_size_cm(input_tiff)
    info = {"resampled": False, "from_gsd_cm": round(actual_cm, 3), "to_gsd_cm": target_gsd_cm}
    if actual_cm <= 0 or abs(actual_cm - target_gsd_cm) / target_gsd_cm <= tolerance:
        return input_tiff, info

    out_path = f"/tmp/{job_id}_resampled.tif"
    target_m = target_gsd_cm / 100
    with rasterio.open(input_tiff) as src:
        crs = src.crs
    # xRes/yRes are in the *destination* CRS's units. The destination is
    # EPSG:3857 either because the source already is, or (geographic
    # source) because we're about to reproject it there — either way, a
    # straight target_m would make each pixel target_m *map* units wide,
    # which is NOT target_m of true ground distance once Web Mercator's
    # scale factor is in play. web_mercator_scale_factor is 1.0 for every
    # other CRS, so this is a no-op there.
    k = web_mercator_scale_factor(input_tiff)
    warp_kwargs = dict(
        xRes=target_m * k, yRes=target_m * k, resampleAlg="bilinear",
        creationOptions=["BIGTIFF=YES", "TILED=YES", "COMPRESS=LZW"],
    )
    if crs.is_geographic:
        # A geographic source has no meaningful "meters" resolution at all
        # (degrees aren't comparable to a cm target), so reproject to a
        # metric CRS (Web Mercator) as part of the same warp.
        warp_kwargs["dstSRS"] = "EPSG:3857"
    result = gdal.Warp(out_path, input_tiff, **warp_kwargs)
    result = None
    info["resampled"] = True
    log.info("Resampled %s: %.2fcm/px → %.2fcm/px (%s)", input_tiff, actual_cm, target_gsd_cm, out_path)
    return out_path, info


def convert_to_cog(input_tiff: str, job_id: str, suffix: str = "cog") -> str:
    """Converts a GeoTIFF to COG using GDAL."""
    out_path = f"/tmp/{job_id}_{suffix}.tif"
    result = gdal.Warp(
        out_path, input_tiff,
        format="COG",
        creationOptions=["BLOCKSIZE=256", "COMPRESS=DEFLATE",
                         "TILING_SCHEME=GoogleMapsCompatible", "BIGTIFF=YES"],
    )
    result = None
    log.info("COG → %s", out_path)
    return out_path


def extract_vector_to_shp(vector_gcs_path: str, job_id: str) -> str:
    """Downloads a vector from GCS and returns path to a .shp file.
    Handles both zip shapefiles and GeoJSON files."""
    # GeoJSON case
    if vector_gcs_path.lower().endswith('.geojson') or vector_gcs_path.lower().endswith('.json'):
        local_geojson = f"/tmp/{job_id}_vector.geojson"
        download_from_gcs(vector_gcs_path, local_geojson)
        return geojson_to_shp(local_geojson, job_id)
    # Zip shapefile case
    local_zip = f"/tmp/{job_id}_vector.zip"
    download_from_gcs(vector_gcs_path, local_zip)
    extract_dir = f"/tmp/{job_id}_vector_extracted"
    os.makedirs(extract_dir, exist_ok=True)
    with zipfile.ZipFile(local_zip, "r") as zf:
        zf.extractall(extract_dir)
    shp_files = list(Path(extract_dir).glob("**/*.shp"))
    if not shp_files:
        raise ValueError(f"No .shp file found in {vector_gcs_path}")
    return str(shp_files[0])


def zip_shapefile(shp_path: str, output_zip: str) -> str:
    """Zips all files belonging to a shapefile."""
    base = Path(shp_path).stem
    folder = Path(shp_path).parent
    extensions = [".shp", ".shx", ".dbf", ".prj", ".cpg", ".sbn", ".sbx"]
    with zipfile.ZipFile(output_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for ext in extensions:
            f = folder / (base + ext)
            if f.exists():
                zf.write(f, f.name)
    log.info("Zipped shapefile → %s", output_zip)
    return output_zip


def get_bbox_4326(src_path: str) -> list[float]:
    """Returns [minx, miny, maxx, maxy] in EPSG:4326 using rasterio."""
    with rasterio.open(src_path) as src:
        bounds  = src.bounds
        src_crs = src.crs

    if src_crs and src_crs.to_epsg() == 4326:
        return [bounds.left, bounds.bottom, bounds.right, bounds.top]

    dst_crs = CRS.from_epsg(4326)
    left, bottom, right, top = rasterio.warp.transform_bounds(
        src_crs, dst_crs, bounds.left, bounds.bottom, bounds.right, bounds.top
    )
    return [left, bottom, right, top]


def _build_engine():
    """Same connection convention as workers/vector's own _build_engine —
    kept as a separate copy here rather than a shared import since the two
    workers are deployed independently.

    NullPool + explicit dispose() in every caller: the Cloud SQL instance
    backing this project (db-f1-micro) has a very low max_connections
    ceiling shared by every worker's own psycopg2 pool. A pooled SQLAlchemy
    engine created fresh per call and never disposed leaves connections
    open on a warm Cloud Run instance for as long as it stays alive between
    jobs — on this instance size that's enough to intermittently starve
    other services of a connection slot."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool
    host     = os.getenv("DB_HOST", "127.0.0.1")
    password = os.getenv("DB_PASSWORD")
    dbname   = os.getenv("DB_NAME", "timbermap")
    user     = os.getenv("DB_USER", "postgres")
    if host.startswith("/cloudsql"):
        url = f"postgresql+psycopg2://{user}:{password}@/{dbname}?host={host}"
    else:
        port = os.getenv("DB_PORT", "5432")
        url  = f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{dbname}"
    return create_engine(url, poolclass=NullPool)


def push_grid_to_postgis(gdf, schema: str, table: str):
    """Pushes a grid GeoDataFrame to PostGIS so it can be served as vector
    tiles instead of shipped to the browser as a flat file — needed for any
    result that can have far more features than a browser should download
    at once (e.g. a per-cell crown count grid over a large image)."""
    from sqlalchemy import text
    engine = _build_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
            conn.commit()
        gdf.to_postgis(table, engine, schema=schema, if_exists="replace", index=False)
    finally:
        engine.dispose()


def build_count_grid(features: list, prob_raster: str, aoi_shp: str | None,
                      epsg: int, cell_size_m: float = 20.0):
    """
    Aggregates point features into a cell_size_m x cell_size_m fishnet grid,
    counting how many points fall in each cell. Used instead of shipping raw
    points to the browser when a single image can produce hundreds of
    thousands of detections (e.g. tree crown counting) — a few thousand grid
    cells render far better than that many individual point features, and
    the count-per-cell is arguably the more useful signal anyway.

    Clipped to aoi_shp when given (same AOI already applied to the points
    themselves), otherwise built over the full raster extent. Cells with a
    zero count are dropped — with a real crown count layer most of a large
    image's grid is typically non-empty forest, but any bare/empty area
    would otherwise pad the tile payload with meaningless cells.

    Returns a GeoDataFrame with columns [cell_id, count, geometry] in the
    raster's own CRS (matching `epsg`), or an empty GeoDataFrame if nothing
    to aggregate.
    """
    import geopandas as gpd
    import pandas as pd
    import numpy as np
    from shapely.geometry import box, shape

    with rasterio.open(prob_raster) as src:
        raster_crs = src.crs
        minx, miny, maxx, maxy = src.bounds

    aoi_union = None
    if aoi_shp:
        aoi = gpd.read_file(aoi_shp)
        if aoi.crs is None:
            aoi = aoi.set_crs(raster_crs)
        elif raster_crs and aoi.crs.to_epsg() != raster_crs.to_epsg():
            aoi = aoi.to_crs(raster_crs)
        aoi_union = aoi.unary_union
        minx, miny, maxx, maxy = aoi_union.bounds

    if raster_crs and raster_crs.is_geographic:
        # cell_size_m is real-world meters — convert to degrees at this
        # extent's latitude (same approximation used in points_to_density_cog).
        center_lat = miny + (maxy - miny) / 2
        meter_per_deg_lat = 111320.0
        meter_per_deg_lon = 111320.0 * np.cos(np.radians(center_lat))
        cell_x = cell_size_m / meter_per_deg_lon
        cell_y = cell_size_m / meter_per_deg_lat
    else:
        cell_x = cell_y = cell_size_m

    xs = np.arange(minx, maxx, cell_x)
    ys = np.arange(miny, maxy, cell_y)
    if len(xs) == 0 or len(ys) == 0:
        return gpd.GeoDataFrame({"cell_id": [], "count": []}, geometry=[], crs=raster_crs)

    cells = [box(x, y, x + cell_x, y + cell_y) for x in xs for y in ys]
    grid = gpd.GeoDataFrame({"cell_id": range(len(cells))}, geometry=cells, crs=raster_crs)

    if aoi_union is not None:
        grid = grid[grid.geometry.intersects(aoi_union)].copy()
        grid["geometry"] = grid.geometry.intersection(aoi_union)
        grid = grid[~grid.geometry.is_empty]

    if features:
        pts = gpd.GeoDataFrame(
            geometry=[shape(f["geometry"]) for f in features], crs=f"EPSG:{epsg}",
        )
        if raster_crs and pts.crs.to_epsg() != raster_crs.to_epsg():
            pts = pts.to_crs(raster_crs)
        joined = gpd.sjoin(pts, grid[["cell_id", "geometry"]], how="inner", predicate="within")
        counts = joined.groupby("cell_id").size()
    else:
        counts = pd.Series(dtype=int)

    grid["count"] = grid["cell_id"].map(counts).fillna(0).astype(int)
    grid = grid[grid["count"] > 0].reset_index(drop=True)
    return grid


def geojson_to_shp(geojson_path: str, job_id: str) -> str:
    """
    Converts a GeoJSON file to a shapefile (.shp) for use as AOI clip.
    Reprojects to EPSG:4326 if needed, then returns path to .shp.
    """
    import os
    import fiona
    import fiona.crs
    from shapely.geometry import shape, mapping
    from shapely.ops import unary_union
    import json

    out_dir = f"/tmp/{job_id}_aoi_shp"
    os.makedirs(out_dir, exist_ok=True)
    out_shp = os.path.join(out_dir, "aoi.shp")

    with open(geojson_path) as f:
        gj = json.load(f)

    # Handle FeatureCollection, Feature, or raw geometry
    if gj.get("type") == "FeatureCollection":
        features = gj["features"]
    elif gj.get("type") == "Feature":
        features = [gj]
    else:
        # Raw geometry
        features = [{"type": "Feature", "geometry": gj, "properties": {}}]

    if not features:
        raise ValueError("GeoJSON has no features")

    # Merge all geometries into a single polygon (union)
    geoms = [shape(f["geometry"]) for f in features if f.get("geometry")]
    merged = unary_union(geoms)

    crs = fiona.crs.from_epsg(4326)
    schema = {"geometry": merged.geom_type, "properties": {}}

    with fiona.open(out_shp, "w", driver="ESRI Shapefile", crs=crs, schema=schema) as dst:
        dst.write({"geometry": mapping(merged), "properties": {}})

    return out_shp
