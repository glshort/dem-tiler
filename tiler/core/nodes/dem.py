"""DEM: height rasters on one grid, sea at 0 m, holes on land filled."""
import math
import os
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
import shapely
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.fill import fillnodata
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.windows import Window

from tiler.core import relief
from tiler.core.dem_sources import dem_layers
from tiler.core.nodes import heights
from tiler.core.nodes.base import In, Node, Out
from tiler.core.prep_tools import (PerThread, _mask_to_gdf, _profile, _windows, chunk_progress, detail, in_threads, info, listed, replace_file, step, unpack,
                                   warn, write_layers)
from tiler.core.settings import Setting

NODATA = -9999.0


def grid(bounds, res):
    """(transform, width, height) of the output grid: cell edges on multiples of the cell size, covering the outermost border."""
    x0, y0, x1, y1 = bounds
    x0, y0 = math.floor(x0 / res) * res, math.floor(y0 / res) * res
    x1, y1 = math.ceil(x1 / res) * res, math.ceil(y1 / res) * res
    return from_origin(x0, y1, res, res), int(round((x1 - x0) / res)), int(round((y1 - y0) / res))


SEAM_CELLS = 8                     # where one source gives way to the next, the two are blended over this many cells
SEAM_MIN_SAMPLES = 100             # cells where both have data, at least, for a shift


class _Nothing:
    def __enter__(self):
        return None

    def __exit__(self, *_):
        return False


def source_shifts(pairs, n, names):
    """Metres to add to each source so that it meets the first one: their vertical datums differ (NAVD88, EGM2008, ...). A source is compared
    with the earlier one it shares the most cells with, which is itself shifted already. pairs: {(earlier, later): [arrays of earlier - later]}."""
    shift = [0.0] * n
    for k in range(1, n):
        best = max(((j, np.concatenate(d)) for (j, o), d in pairs.items() if o == k and j < k), key=lambda jd: len(jd[1]), default=None)
        if best is None or len(best[1]) < SEAM_MIN_SAMPLES:
            info(f"  {names[k]}: shares too few cells with the sources before it to be compared; used as it is")
            continue
        j, d = best
        shift[k] = shift[j] + float(np.median(d))
        info(f"  {names[k]}: {shift[k]:+.1f} m to meet {names[0]} (median difference over {len(d):,} cells where "
             f"{'both' if j == 0 else 'it and ' + names[j]} have data)")
    return np.array(shift)


def _dilate(m):
    """Cells next to a True cell, the diagonals too, become True."""
    out = m.copy()
    out[1:, :] |= m[:-1, :]
    out[:-1, :] |= m[1:, :]
    grown = out.copy()
    grown[:, 1:] |= out[:, :-1]
    grown[:, :-1] |= out[:, 1:]
    return grown


def blend_seams(tmp, extra, out, owner_of, shift, transform, W, H, nd, rcrs):
    """Shift every cell by its source's shift; then, near where a source gives way to a later one, fade from the later one's values (shifted
    too) to its own over SEAM_CELLS cells, so there is no step."""
    b = SEAM_CELLS
    windows = list(_windows(W, H))
    with rasterio.open(tmp) as src, rasterio.open(extra) as aux, rasterio.open(out, "w", **_profile(transform, W, H, float(nd), rcrs)) as dst:
        for i, win in enumerate(windows, 1):
            r0, c0 = max(0, win.row_off - b), max(0, win.col_off - b)
            r1, c1 = min(H, win.row_off + win.height + b), min(W, win.col_off + win.width + b)
            big = Window(c0, r0, c1 - c0, r1 - r0)
            z = src.read(1, window=big)
            won, under, below = aux.read(window=big)
            ow, ob = owner_of[won.astype(np.uint8)], owner_of[below.astype(np.uint8)]
            has, low = z != nd, under != nd
            z[has] += shift[ow[has]]
            under[low] += shift[ob[low]]
            for j in np.unique(ow[has]):
                lower = ow > j                             # cells where a later source won
                if not lower.any():
                    continue
                dist = np.full(z.shape, b, np.int16)
                grown = lower
                for step in range(1, b):
                    grown = _dilate(grown)
                    dist[grown & (dist == b)] = step
                near = (ow == j) & (dist < b) & low & (ob > j)
                w = dist[near].astype(np.float32) / b
                z[near] = w * z[near] + (1 - w) * under[near]
            ir, ic = win.row_off - r0, win.col_off - c0
            dst.write(z[ir:ir + win.height, ic:ic + win.width], 1, window=win)
            chunk_progress(i, len(windows), "Blending the seams")


def build(C, files, border, masks, res, scale, how, nodata, out, mosaic_path, dbg, put, res_from=""):
    """files: the height rasters (files, folders of tiles), first = wins; border: the outermost border; masks: files that together say what is land;
    res: cell (m); how: resampling, fill_max_dist_km, fill_smoothing; put(tmp, out): puts the finished DEM in its place."""
    crs, nd = C["CRS"], np.float32(nodata)
    rcrs = C["RIO_CRS"]
    transform, W, H = grid(border.bounds, res)
    info(f"Elevation model: {W:,} x {H:,} cells at {res:g} m ({res * 1000.0 / scale:.3f} mm on the print{', ' + res_from if res_from else ''}) "
         f"from {len(files)} source(s)")

    owners = []
    layers = dem_layers(files, border.bounds, rcrs, float(nd), info, lambda f: unpack(C, f),
                        listed=lambda folder: listed(C, folder), owners=owners)
    seams = len(set(owners)) > 1                          # several sources: each is shifted to meet the first, and blended in at the seams
    owner_of = np.full(256, -1, np.int16)                 # source by layer number; 255 = no layer
    owner_of[:len(owners)] = owners
    pairs = {}                                            # {(owner that won, owner below): [samples of their difference]}
    # ---- 1) mosaic: every source warped onto the grid; the first source with data wins per cell
    windows = list(_windows(W, H))
    counts = [0] * len(layers)
    for name, p, _ in layers:
        with rasterio.open(p) as s:
            if s.crs is None:
                raise SystemExit(f"{p} has no CRS")
            if s.crs.is_projected and s.crs.linear_units in ("metre", "meter") and max(s.res) > res * 1.05:
                warn(f"{name} has {max(s.res):g} m cells, coarser than the {res:g} m output: the print will be "
                     f"no sharper than the source there")
            detail(f"    {name}: EPSG {s.crs.to_epsg()}, {s.res[0]:g} m cells, nodata {s.nodata}")

    opened = []

    def warped(path):
        s = rasterio.open(path)
        opened.append(s)
        return WarpedVRT(s, crs=rcrs, transform=transform, width=W, height=H,
                         resampling=Resampling[how.resampling], src_nodata=s.nodata if s.nodata is not None else nd, nodata=nd, dtype="float32",
                         tolerance=0.001)                 # cells; GDAL's default (0.125) moves the terrain by metres, differently per window

    readers = [PerThread(lambda p=p: warped(p)) for _, p, _ in layers]

    def read(win):
        """Heights, cells per layer and, with seams: the winning layer, and the value and layer of the next source below it."""
        shape = (win.height, win.width)
        z, used = np.full(shape, nd, dtype=np.float32), [0] * len(readers)
        won, under, below, found = np.full(shape, 255, np.uint8), np.full(shape, nd, np.float32), np.full(shape, 255, np.uint8), {}
        for k, r in enumerate(readers):
            hole = (z == nd)
            if not hole.any() and not seams:
                break
            a = r.get().read(1, window=win).astype(np.float32)
            ok = (a != nd) & np.isfinite(a)
            take = hole & ok
            if seams:
                both = ok & ~hole & (owner_of[won] != owners[k])
                for j in np.unique(owner_of[won][both]):
                    d = (z - a)[both & (owner_of[won] == j)]
                    found.setdefault((int(j), owners[k]), []).append(d[np.linspace(0, len(d) - 1, min(len(d), 5000)).astype(int)])
                new = both & (below == 255)
                under[new], below[new] = a[new], k
                won[take] = k
            z[take] = a[take]
            used[k] = int(take.sum())
        return z, used, (won, under, below, found)

    tmp = str(mosaic_path) + ".part.tif"
    extra = str(mosaic_path) + ".seams.part.tif"           # winning layer, value below, its layer
    try:
        with rasterio.open(tmp, "w", **_profile(transform, W, H, float(nd), rcrs)) as dst, \
                (rasterio.open(extra, "w", **{**_profile(transform, W, H, float(nd), rcrs), "count": 3}) if seams else _Nothing()) as aux:
            for i, (win, (z, used, (won, under, below, found))) in enumerate(zip(windows, in_threads(read, windows)), 1):
                counts = [a + b for a, b in zip(counts, used)]
                dst.write(z, 1, window=win)
                if seams:
                    aux.write(np.stack([won.astype(np.float32), under, below.astype(np.float32)]), window=win)
                    for key, d in found.items():
                        pairs.setdefault(key, []).extend(d)
                chunk_progress(i, len(windows), "Mosaicking")
    finally:
        for f in [v for r in readers for v in r.all] + opened:
            f.close()
    for (name, _, _), n in zip(layers, counts):
        info(f"  {name}: {n:,} cells ({n * res * res / 1e6:,.0f} km2)")
    if seams:
        shift = source_shifts(pairs, max(owners) + 1, [str(Path(s).name) for s in files])
        blended = str(mosaic_path) + ".blended.part.tif"
        blend_seams(tmp, extra, blended, owner_of, shift, transform, W, H, nd, rcrs)
        os.remove(tmp)
        os.remove(extra)
        replace_file(blended, mosaic_path)
    else:
        replace_file(tmp, mosaic_path)

    # ---- 2) clip to the outermost border, set everything that is not land to 0 m, then fill the holes that are left (all on land)
    def cells_in(geoms):
        """Cells with their centre inside, like the tiler. The same rule for the border and the masks: where land runs up to the
        border, a looser border would leave a rim of 0 m cells that drags the filled terrain down."""
        shps = [(g, 1) for g in geoms if not g.is_empty]
        if not shps:
            return np.zeros((H, W), dtype=bool)
        return rasterize(shps, out_shape=(H, W), transform=transform, fill=0, dtype="uint8").astype(bool)

    with step("Rasterizing the outermost border and the land masks"):
        inside = cells_in(shapely.get_parts(border))
        land = cells_in([g for p in masks for g in shapely.get_parts(gpd.read_file(p).to_crs(crs).geometry.values)])
    dist_px = max(1, int(math.ceil(how.fill_max_dist_km * 1000.0 / res)))
    halo = dist_px + int(how.fill_smoothing) + 2     # a filled cell only depends on cells this close: chunks match at their seams
    filled_all = np.zeros((H, W), dtype=bool)
    empty_all = np.zeros((H, W), dtype=bool)
    tmp = str(out) + ".part.tif"
    with rasterio.open(mosaic_path) as src, rasterio.open(tmp, "w", **_profile(transform, W, H, float(nd), rcrs)) as dst:
        for i, win in enumerate(windows, 1):
            r0, c0 = max(0, win.row_off - halo), max(0, win.col_off - halo)
            r1, c1 = min(H, win.row_off + win.height + halo), min(W, win.col_off + win.width + halo)
            big = src.read(1, window=Window(c0, r0, c1 - c0, r1 - r0))
            in_border, on_land = inside[r0:r1, c0:c1], land[r0:r1, c0:c1]
            big[~in_border] = nd
            big[in_border & ~on_land] = 0.0
            ir, ic = win.row_off - r0, win.col_off - c0
            inner = (slice(ir, ir + win.height), slice(ic, ic + win.width))
            whole = (slice(win.row_off, win.row_off + win.height), slice(win.col_off, win.col_off + win.width))
            z = big[inner].copy()
            hole = (z == nd) & in_border[inner]
            if hole.any():
                valid = big != nd
                if valid.any():
                    f = fillnodata(big.copy(), mask=valid.astype(np.uint8), max_search_distance=dist_px,
                                   smoothing_iterations=int(how.fill_smoothing))[inner]
                    got = hole & (f != nd)
                    z[got] = f[got]
                    filled_all[whole] = got
                empty_all[whole] = (z == nd) & in_border[inner]
            dst.write(z, 1, window=win)
            chunk_progress(i, len(windows), "Clipping and filling")
    put(tmp, out)
    n_f, n_e = int(filled_all.sum()), int(empty_all.sum())
    info(f"  filled {n_f:,} empty cells ({n_f * res * res / 1e6:,.0f} km2) on land")

    with step(f"Writing {dbg.name}"):
        write_layers(dbg, {"filled": _mask_to_gdf(filled_all, transform, crs),
                           "still_empty": _mask_to_gdf(empty_all, transform, crs)}, crs)
    if n_e:
        warn(f"{n_e:,} cells ({n_e * res * res / 1e6:,.0f} km2) of land are still empty: farther than "
             f"the largest fill distance from any data (see the still_empty layer in {dbg.name}); add a source that covers them "
             f"or raise that distance")


class Dem(Node):
    type, label, menu = "dem", "Elevation Model", "Terrain"
    purpose = "terrain heights"
    about = "Height rasters on one grid; sea 0 m; land holes filled."
    inputs = (In("data", "dataset.heights"), In("extents", "mask", many=True))
    was = {"extents": "land"}
    outputs = (Out("heights", "heights", "dem.tif"),)
    others = ("dem_mosaic.tif", "dem_debug.gpkg")
    needs_frame = True
    settings = (
        Setting("resampling", "Resampling", "choice", "average for sources finer than the elevation model's cell", default="average",
                choices=("average", "bilinear", "cubic", "cubic_spline", "lanczos", "nearest", "med", "mode", "min", "max")),
        Setting("fill_max_dist_km", "Max. fill distance", "number", "From nearest data", "km", default=25.0),
        Setting("fill_smoothing", "Fill smoothing", "whole", "Filled cells only; 0 leaves streaks in large holes", "", "none", 5, 100),
    )

    def sources(self, ctx):
        return heights.files_of(ctx, ctx.inputs["data"])

    def params(self, ctx):
        return {"seams": [SEAM_CELLS, SEAM_MIN_SAMPLES]} if len(self.sources(ctx)) > 1 else {}

    def run(self, ctx):
        f, out = ctx.frame, ctx.out("dem.tif")
        build(ctx.C, self.sources(ctx), f.shape, ctx.inputs["extents"], f.cell_m, f.scale, ctx.s, NODATA, out, ctx.out("dem_mosaic.tif"),
              ctx.out("dem_debug.gpkg"), ctx.put, "the mesh cell")
        if found := relief.suggest(out, f.scale):
            info(f"  suggested exaggeration: {found.text}")
