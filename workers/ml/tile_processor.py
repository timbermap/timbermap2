import logging
import os
import numpy as np
# Use rasterio instead of GDAL directly to avoid _gdal_array issues
import rasterio
import rasterio.windows
from shapely.geometry import box
from osgeo import gdal, osr

log = logging.getLogger(__name__)


def _clip_tile_window(col: int, row: int, tile_size: int, W: int, H: int):
    """A requested tile[col:col+tile_size, row:row+tile_size] can run off any
    edge of the raster — negative col/row (an offset grid starting before the
    image) just as much as the usual right/bottom overhang. Returns the
    portion that's actually inside the raster, plus where that portion lands
    inside the model_input_size tile buffer (buf_x/buf_y — nonzero exactly
    when the tile's own top-left corner is outside the raster), or None if
    the tile doesn't overlap the raster at all."""
    read_col = max(col, 0)
    read_row = max(row, 0)
    read_end_col = min(col + tile_size, W)
    read_end_row = min(row + tile_size, H)
    read_w = read_end_col - read_col
    read_h = read_end_row - read_row
    if read_w <= 0 or read_h <= 0:
        return None
    return read_col, read_row, read_w, read_h, read_col - col, read_row - row


def run_tile_inference(
    src_path: str,
    model,
    means: np.ndarray,
    stds: np.ndarray,
    tile_size: int,
    model_input_size: int,
    n_bands: int,
    n_output_bands: int,
    job_id: str,
    progress_callback=None,
    offset: tuple[int, int] = (0, 0),
    out_suffix: str = "probabilities",
    aoi_geom=None,
    batch_size: int = 32,
) -> str:
    """
    Runs U-Net inference tile by tile using rasterio for reading
    and GDAL for writing the output raster.

    offset shifts where the tile grid starts (e.g. (-125, -125) to run the
    same image through a grid staggered by half a tile from the default
    (0, 0) — see run_multi_pass_tile_inference, which uses this to average
    out the seam artifacts a single fixed non-overlapping grid produces at
    tile boundaries).

    aoi_geom, if given, is a shapely geometry in this raster's pixel
    coordinates (see geo_utils.build_aoi_pixel_geom) — a tile with zero
    overlap with it is skipped entirely (left at 0 in the output), since
    the AOI clip downstream would discard it anyway. A tile that merely
    straddles the AOI boundary still intersects and is processed in full.

    batch_size groups this many tiles into one model.predict() call instead
    of one tile at a time — each tile is processed completely independently
    (no cross-tile normalization or attention), so this changes nothing
    about the output, only how efficiently the same math runs: per-call
    overhead (mainly TF graph re-entry) that used to be paid once per tile
    is now paid once per batch_size tiles. 32 keeps memory bounded
    (32 × model_input_size² × n_bands × 4 bytes is a few hundred MB at
    most) while still cutting call overhead by >30x on a typical job.
    """
    # Use rasterio to read — avoids gdal_array dependency
    with rasterio.open(src_path) as src:
        W = src.width
        H = src.height
        crs = src.crs
        transform = src.transform

    log.info("Image size: %dx%d  bands=%d  tile_size=%d  model_input=%d  offset=%s",
             W, H, n_bands, tile_size, model_input_size, offset)

    # Write output with rasterio too
    out_path = f"/tmp/{job_id}_{out_suffix}.tif"
    out_profile = {
        "driver": "GTiff",
        "dtype": "uint8",
        "width": W,
        "height": H,
        "count": n_output_bands,
        "crs": crs,
        "transform": transform,
        "compress": "deflate",
        "tiled": True,
        "blockxsize": 256,
        "blockysize": 256,
        "bigtiff": "YES",
    }

    ox, oy = offset
    cols = list(range(ox, W, tile_size))
    rows = list(range(oy, H, tile_size))
    total = len(cols) * len(rows)
    done  = 0
    skipped_outside_aoi = 0

    means_f = means.astype(np.float32)
    stds_f  = stds.astype(np.float32)

    def _flush_batch(dst, batch_tiles, batch_meta):
        """Runs one predict() call over the whole accumulated batch, then
        writes each tile's slice back to its own window — identical output
        to doing this one tile at a time, just one model call instead of
        len(batch_tiles)."""
        if not batch_tiles:
            return
        inp = np.stack(batch_tiles, axis=0)  # (n, model_input_size, model_input_size, n_bands)
        pred = model.predict(inp, batch_size=len(batch_tiles), verbose=0)
        for i, (window, rw, rh, buf_x, buf_y) in enumerate(batch_meta):
            for b in range(n_output_bands):
                result = (pred[i, buf_y:buf_y + rh, buf_x:buf_x + rw, b] * 255).clip(0, 255).astype(np.uint8)
                dst.write(result, b + 1, window=window)

    with rasterio.open(src_path) as src, rasterio.open(out_path, "w", **out_profile) as dst:
        batch_tiles: list = []
        batch_meta: list = []

        for row in rows:
            for col in cols:
                done += 1

                if aoi_geom is not None and not box(col, row, col + tile_size, row + tile_size).intersects(aoi_geom):
                    skipped_outside_aoi += 1
                    if progress_callback and done % 50 == 0:
                        progress_callback(done, total)
                    continue

                clipped = _clip_tile_window(col, row, tile_size, W, H)
                if clipped is None:
                    # Only reachable with offset — grid cell fell entirely
                    # off the raster (e.g. the first row/col of a negative
                    # offset, before accounting for tile_size).
                    continue
                read_col, read_row, rw, rh, buf_x, buf_y = clipped

                # Read tile — shape: (n_bands, rh, rw)
                window = rasterio.windows.Window(read_col, read_row, rw, rh)
                tile_data = src.read(window=window)  # (bands, h, w)

                # Pad to model_input_size and reshape to (h, w, bands) — the
                # real pixels land at [buf_y:buf_y+rh, buf_x:buf_x+rw],
                # offset from the buffer's origin whenever this tile's own
                # corner sits outside the raster.
                tile = np.zeros(
                    (model_input_size, model_input_size, n_bands),
                    dtype=np.float32
                )
                for b in range(min(n_bands, tile_data.shape[0])):
                    tile[buf_y:buf_y + rh, buf_x:buf_x + rw, b] = tile_data[b].astype(np.float32)

                # Normalize
                tile = (tile - means_f) / stds_f

                batch_tiles.append(tile)
                batch_meta.append((window, rw, rh, buf_x, buf_y))

                if len(batch_tiles) >= batch_size:
                    _flush_batch(dst, batch_tiles, batch_meta)
                    batch_tiles, batch_meta = [], []

                if progress_callback and done % 50 == 0:
                    progress_callback(done, total)

        _flush_batch(dst, batch_tiles, batch_meta)  # leftover partial batch

    log.info("Tile inference complete — %d tiles (%d skipped outside AOI, batch_size=%d) → %s",
              total, skipped_outside_aoi, batch_size, out_path)
    return out_path


def _edge_weight(coords: np.ndarray, offset: int, tile_size: int) -> np.ndarray:
    """Hann-window taper along one axis: 1.0 at the center of whichever tile
    (in this pass's grid) a coordinate falls in, ~0 at that tile's edge.
    Used so the multi-pass merge favors, pixel by pixel, whichever pass put
    that pixel furthest from a seam — instead of a flat average that gives a
    seam-adjacent pixel equal say even in the one pass where it sits dead
    center."""
    local = (coords - offset) % tile_size
    return 0.5 - 0.5 * np.cos(2 * np.pi * (local + 0.5) / tile_size)


def run_multi_pass_tile_inference(
    src_path: str,
    model,
    means: np.ndarray,
    stds: np.ndarray,
    tile_size: int,
    model_input_size: int,
    n_bands: int,
    n_output_bands: int,
    job_id: str,
    progress_callback=None,
    aoi_geom=None,
) -> str:
    """
    Runs inference on 4 grids — the normal grid, and the same grid shifted
    by half a tile along x only, along y only, and along both — then merges
    the 4 probability rasters with a Hann-window taper per pixel instead of
    a flat average: each pass contributes in proportion to how close that
    pixel sits to the center of its own tile in that pass (near 0 right at
    a tile edge). The normal grid alone has zero overlap between tiles, so
    a crown straddling a boundary gets split across two reads, each missing
    the context the other half had; every pixel here is near the edge in at
    most one of the 4 passes, so the weighted merge always leans on the
    pass(es) that saw it with full context. 4x the inference cost of a
    single pass — this is "Conteo V2"'s whole reason to exist, not the
    default.
    """
    half = tile_size // 2
    offsets = [(0, 0), (-half, 0), (0, -half), (-half, -half)]

    def scaled_cb(pass_index: int):
        if not progress_callback:
            return None
        def cb(done, total):
            # Each pass reports its own 0..100%; map all 4 onto one smooth
            # 0..100% for the job so later passes don't look stalled picking
            # up where a milestone-gated progress bar left off.
            progress_callback(pass_index * 25 + int(done / total * 25), 100)
        return cb

    paths = [
        run_tile_inference(
            src_path, model, means, stds, tile_size, model_input_size,
            n_bands, n_output_bands, job_id,
            progress_callback=scaled_cb(i), offset=off, out_suffix=f"probabilities_{i}",
            aoi_geom=aoi_geom,
        )
        for i, off in enumerate(offsets)
    ]

    out_path = f"/tmp/{job_id}_probabilities.tif"
    srcs = [rasterio.open(p) for p in paths]
    try:
        profile = srcs[0].profile
        W, H = srcs[0].width, srcs[0].height
        block = 2048
        with rasterio.open(out_path, "w", **profile) as dst:
            for row0 in range(0, H, block):
                h = min(block, H - row0)
                window = rasterio.windows.Window(0, row0, W, h)
                xs = np.arange(0, W)
                ys = np.arange(row0, row0 + h)
                num = np.zeros((profile["count"], h, W), dtype=np.float32)
                den = np.zeros((h, W), dtype=np.float32)
                for src, off in zip(srcs, offsets):
                    data = src.read(window=window).astype(np.float32)
                    # Tiny epsilon keeps the merge well-defined even where
                    # every pass happens to land right on a tile seam.
                    w = _edge_weight(ys, off[1], tile_size)[:, None] * \
                        _edge_weight(xs, off[0], tile_size)[None, :] + 1e-6
                    num += data * w[None, :, :]
                    den += w
                avg = np.round(num / den[None, :, :]).clip(0, 255).astype(np.uint8)
                dst.write(avg, window=window)
    finally:
        for src in srcs:
            src.close()

    for p in paths:
        try: os.remove(p)
        except OSError: pass

    log.info("Multi-pass inference complete (%d passes, Hann-weighted merge) → %s",
              len(offsets), out_path)
    return out_path


def get_epsg(src_path: str) -> int:
    """Extracts the EPSG code from a raster file using rasterio."""
    with rasterio.open(src_path) as src:
        crs = src.crs
    if crs and crs.to_epsg():
        return crs.to_epsg()
    return 4326


def get_geotransform_info(src_path: str) -> dict:
    """Returns extent and pixel size for a raster using rasterio."""
    with rasterio.open(src_path) as src:
        W = src.width
        H = src.height
        t = src.transform
        bounds = src.bounds
    return {
        "width":  W,
        "height": H,
        "ulx": bounds.left,
        "uly": bounds.top,
        "lrx": bounds.right,
        "lry": bounds.bottom,
        "pixel_size_x": abs(t.a),
        "pixel_size_y": abs(t.e),
    }
