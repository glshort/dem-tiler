"""Sources that are one huge cloud-optimized GeoTIFF (a COG: stored in small tiles, with an index and coarser copies, so parts of it can be read
over the network). Instead of the whole file, the map's part of it is fetched in BLOCKS of a fixed grid, the same for every project, so a block
that another map has fetched already is used again and never downloaded twice.

A block is an exact piece of the source: same grid, cells, values, projection and nodata; only the compression is ours. What it was cut from
(address, the server's version, the window in cells, when) is written into the file itself as tags, so there is nothing else to keep next to it."""
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np

from tiler.core.dem_catalog import Source, Tile, at

BLOCK = 4096                       # cells a side: about 120 km at 30 m, about 37 MB
COARSE = 2048                      # at most this many cells a side when the coarse copy is read to see where there is data
OVERVIEW = 32                      # and at least this much coarser than the file (about 1 km at 30 m): the points are 3 km apart
BYTES_PER_CELL = 2.4               # about, compressed (float32 heights, deflate with a predictor)
READERS = 8                        # connections side by side for one block
ENV = {"GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES",
       "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.tiff", "GDAL_HTTP_MAX_RETRY": "4", "GDAL_HTTP_RETRY_DELAY": "1", "GDAL_CACHEMAX": "64"}
TAG = "DEM_TILER_"                 # the record of a block, in its tags


def _env():
    """GDAL's settings for reading over the network. Set for the whole process (as variables of its environment), so that the threads that read
    side by side have them too: a rasterio.Env holds only for its own thread."""
    import os

    import rasterio
    for key, value in ENV.items():
        os.environ.setdefault(key, value)
    return rasterio.Env()


def remote(url):
    return "/vsicurl/" + at(url)


class CogBlocks(Source):
    """A source of one COG at `url`, fetched in blocks. boxes: (west, south, east, north) where it may have data, so that maps elsewhere never ask."""

    def __init__(self, name, label, url, cell_m, kind, datum, info, boxes, block=BLOCK, spacing_m=3000.0, folder=None, bytes_per_cell=BYTES_PER_CELL,
                 empty=(), reach_m=0.0):
        """folder: below the shared one, if not elevation/<name>/ (land cover, say); bytes_per_cell: about, compressed (heights 2.4, classes 0.3);
        empty: values that mean no data besides the file's nodata (land cover padded with 0 outside its region);
        reach_m: a point counts as covered when data lies this near (layers whose 0 means both "none here" and "outside": a canopy layer)."""
        super().__init__(name, label, cell_m, kind, datum, info, spacing_m=spacing_m)
        self.url, self.boxes, self.block, self._folder, self.bytes_per_cell, self.empty = url, boxes, block, folder, bytes_per_cell, tuple(empty)
        self.reach_m = reach_m

    @property
    def folder(self):
        return self._folder or super().folder

    def stem(self):
        return self.url.rsplit("/", 1)[-1].rsplit(".", 1)[0]

    def covers(self, lon, lat):
        """The points it really has data at, read from its coarse copy (one request or a few). Outside its boxes: none, without asking."""
        lon, lat = np.asarray(lon, float), np.asarray(lat, float)
        out = np.zeros(len(lon), bool)
        near = np.any([(lon >= w) & (lon <= e) & (lat >= s) & (lat <= n) for w, s, e, n in self.boxes], axis=0) if len(lon) else out
        if not near.any():
            return out
        import rasterio
        from rasterio.windows import Window
        r, c, inside = self._cells(lon[near], lat[near])
        if not inside.any():
            return out
        data = np.zeros(len(r), bool)
        r0, r1, c0, c1 = r[inside].min(), r[inside].max() + 1, c[inside].min(), c[inside].max() + 1
        step = max(OVERVIEW, math.ceil(max(r1 - r0, c1 - c0) / COARSE))
        shape = (max(1, math.ceil((r1 - r0) / step)), max(1, math.ceil((c1 - c0) / step)))
        with _env(), rasterio.open(remote(self.url)) as d:
            coarse = d.read(1, window=Window(c0, r0, c1 - c0, r1 - r0), out_shape=shape, masked=True)
        have = ~np.ma.getmaskarray(coarse)
        if self.header["nodata"] is not None:
            have &= np.asarray(coarse.data) != self.header["nodata"]
        if self.empty:
            have &= ~np.isin(np.asarray(coarse.data), self.empty)
        if self.reach_m:
            have = _grow(have, round(self.reach_m / (step * abs(self.header["transform"].a))))
        rr = np.minimum((r[inside] - r0) * shape[0] // (r1 - r0), shape[0] - 1)
        cc = np.minimum((c[inside] - c0) * shape[1] // (c1 - c0), shape[1] - 1)
        data[inside] = have[rr, cc]
        out[near] = data
        return out

    @property
    def header(self):
        """Its grid, read once (one small request)."""
        if getattr(self, "_header", None) is None:
            import rasterio
            with _env(), rasterio.open(remote(self.url)) as d:
                self._header = {"crs": d.crs, "transform": d.transform, "shape": (d.height, d.width), "nodata": d.nodata}
        return self._header

    def _cells(self, lon, lat):
        """Row and column of each point in the full grid, and whether it lies in it."""
        from pyproj import Transformer
        h = self.header
        x, y = Transformer.from_crs("EPSG:4326", h["crs"], always_xy=True).transform(lon, lat)
        c, r = ~h["transform"] @ (np.asarray(x), np.asarray(y))
        r, c = np.floor(r).astype(np.int64), np.floor(c).astype(np.int64)
        return r, c, (r >= 0) & (r < h["shape"][0]) & (c >= 0) & (c < h["shape"][1])

    def tiles(self, lon, lat, say=print):
        """The blocks the points lie in. Only points it has data at are given here (see plan(): covers() first)."""
        r, c, inside = self._cells(np.asarray(lon, float), np.asarray(lat, float))
        r, c = r[inside], c[inside]
        height, width = self.header["shape"]
        blocks = {}
        for br, bc in zip((r // self.block).tolist(), (c // self.block).tolist()):
            blocks[br, bc] = blocks.get((br, bc), 0) + 1
        say(f"  {self.label}: {len(blocks):,} blocks of {self.block:,} x {self.block:,} cells")
        from rasterio.warp import transform_bounds
        out = []
        for br, bc in sorted(blocks):
            col, row = bc * self.block, br * self.block
            w, h = min(self.block, width - col), min(self.block, height - row)
            name = f"{self.stem()}_r{br:03d}_c{bc:03d}.tif"
            t = Tile(f"{self.folder}{name}", self.url, int(w * h * self.bytes_per_cell))
            t.window = (col, row, w, h)
            grid = self.header["transform"]
            (x0, y0), (x1, y1) = grid @ (col, row), grid @ (col + w, row + h)
            t.around = transform_bounds(self.header["crs"], "EPSG:4326", min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
            out.append(t)
        return out


def tile_has_data(url, lon, lat, reach, look_m=500.0):
    """The points a GeoTIFF in degrees has data at, or within `reach` (m) of, read from its coarse copy (cells of about look_m: a small request).
    None if it can't be read."""
    import rasterio
    try:
        with _env(), rasterio.open(remote(url)) as d:
            per_degree = 111_320.0
            shape = tuple(max(1, min(n, round(n * abs(size) * per_degree / look_m))) for n, size in ((d.height, d.transform.e), (d.width, d.transform.a)))
            have = ~np.ma.getmaskarray(d.read(1, out_shape=shape, masked=True))
            west, south, east, north = d.bounds
    except rasterio.errors.RasterioError:
        return None
    high, wide = (north - south) / shape[0], (east - west) / shape[1]          # one coarse cell, in degrees
    narrow = min(high, wide * np.cos(np.radians((south + north) / 2))) * per_degree
    pad = int(np.ceil(reach / narrow)) + 1                                     # + 1: the coast inside a coarse cell
    have = _grow(np.pad(have, pad), pad)
    lon = west + (np.asarray(lon, float) - west + 180) % 360 - 180             # on the tile's side of 180
    r, c = np.floor((north - np.asarray(lat, float)) / high).astype(int) + pad, np.floor((lon - west) / wide).astype(int) + pad
    out = (r >= 0) & (r < have.shape[0]) & (c >= 0) & (c < have.shape[1])
    out[out] = have[r[out], c[out]]
    return out


def _grow(a, cells):
    """True cells grown by `cells` in every direction (a square)."""
    out = a.copy()
    for _ in range(max(0, cells)):
        grown = out.copy()
        grown[1:] |= out[:-1]
        grown[:-1] |= out[1:]
        grown[:, 1:] |= grown[:, :-1].copy()
        grown[:, :-1] |= grown[:, 1:].copy()
        out = grown
    return out


def version(url):
    """The server's version of the file (ETag, else its date): written into each block."""
    from tiler.core.dem_catalog import ask
    status, headers, _ = ask(at(url), "HEAD")
    return (headers.get("ETag") or headers.get("Last-Modified") or "") if status == 200 else ""


def cut(url, window, part, progress=lambda share: None, stopping=None):
    """Write the block `window` (col, row, width, height) of the COG at `url` into `part`: its internal tiles read side by side, written as they
    come (the file grows, so other processes see it coming). Raises InterruptedError when `stopping` is set."""
    import rasterio
    from rasterio.windows import Window
    col, row, width, height = window
    local = threading.local()
    opened = []

    def read(piece):
        if not hasattr(local, "d"):
            local.d = rasterio.open(remote(url))
            opened.append(local.d)
        if stopping is not None and stopping.is_set():
            raise InterruptedError
        c, r, w, h = piece
        return piece, local.d.read(1, window=Window(col + c, row + r, w, h))

    with _env(), rasterio.open(remote(url)) as d:
        tile = d.block_shapes[0][0] if d.block_shapes else 512
        profile = {"driver": "GTiff", "dtype": d.dtypes[0], "count": 1, "width": width, "height": height, "crs": d.crs, "nodata": d.nodata,
                   "transform": d.window_transform(Window(col, row, width, height)), "tiled": True, "blockxsize": tile, "blockysize": tile,
                   "compress": "deflate", "predictor": 3 if d.dtypes[0].startswith("float") else 2, "BIGTIFF": "IF_SAFER"}
        pieces = [(c, r, min(tile, width - c), min(tile, height - r)) for r in range(0, height, tile) for c in range(0, width, tile)]
        tags = {TAG + "SOURCE": url, TAG + "VERSION": version(url), TAG + "WINDOW": ",".join(map(str, window)),
                TAG + "CUT": time.strftime("%Y-%m-%d")}
        try:
            with rasterio.open(part, "w", **profile) as out, ThreadPoolExecutor(READERS) as pool:
                out.update_tags(**tags)
                futures = [pool.submit(read, p) for p in pieces]
                try:
                    for i, f in enumerate(as_completed(futures), 1):
                        (c, r, w, h), a = f.result()
                        out.write(a, 1, window=Window(c, r, w, h))
                        progress(i / len(pieces))
                except BaseException:
                    for f in futures:
                        f.cancel()
                    raise
        finally:
            for one in opened:
                one.close()
