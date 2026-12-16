"""What a tile will look like from above, worked out from the tiler's inputs in seconds, without building it.

    python -m tiler.core.tile_preview projects/Alaska/project.toml --tile 3 --out tile_03.npz

Only what lies near the tile is read. Heights, coast and the order of the colours follow the tiler's own rules; colour borders are as fine as the
pixels. The file says what each pixel is and how steep, not its colour: picture() adds filament colours and vertical exaggeration, so
those can be changed without reading anything again."""
import argparse
import json
from pathlib import Path
from typing import NamedTuple

import geopandas as gpd
import numpy as np
import rasterio
import shapely
from rasterio.features import rasterize
from rasterio.transform import from_origin
from shapely.geometry import box

from tiler.core.common import utf8_output
from tiler.core.config import load_config

PIXEL_MM, MAX_PIXELS = 0.1, 3000   # on the print; a big tile gets coarser pixels
# What a pixel can be, as the setting with its filament slot; 0 = outside the tile. Later ones are painted over earlier ones, like in paint_tile
MATERIALS = ("", "BAMBU_SEA_FILAMENT", "LAND_BASE_FILAMENT", "CROPS_FILAMENT", "ALL_VEG_FILAMENT", "FOREST_FILAMENT", "SURFACE_WATER_FILAMENT",
             "SURFACE_ICE_FILAMENT", "UNMAPPED_FILAMENT")
SEA, LAND = 1, 2
PAINTED = (("CROPS_PATH", 3), ("ALL_VEG_PATH", 4), ("FOREST_PATH", 5), ("SURFACE_WATER_PATH", 6), ("SURFACE_ICE_PATH", 7), ("UNMAPPED_PATH", 8))
LIGHT = np.array([-0.5, 0.5, np.sqrt(0.5)])          # east, north, up: from the north-west, 45 degrees high
SHADE, FLAT = 0.3, 0.9             # light that reaches every slope; brightness of flat ground, which leaves room for slopes in the light


class TilePicture(NamedTuple):
    material: np.ndarray           # number in MATERIALS for each pixel, north up
    east: np.ndarray               # slope on the ground (m per m), up to the east / north; 0 at sea
    north: np.ndarray
    pixel_mm: float
    highest_m: float               # highest land in the tile
    mm_per_m: float                # print height of a metre without exaggeration
    step_mm: float                 # what all land is raised by

    def highest_mm(self, exaggeration):
        """How far the highest land rises above the sea on the print."""
        return self.highest_m * self.mm_per_m * exaggeration + self.step_mm if self.highest_m > 0 else 0.0

    @property
    def size_mm(self):
        return self.material.shape[1] * self.pixel_mm, self.material.shape[0] * self.pixel_mm


def _near(cfg, path, window):
    """The polygons of a file inside the window, cut to it."""
    where = gpd.GeoSeries([shapely.segmentize(window, max(window.length / 100, 1.0))], crs=cfg.CRS)        # its sides can be curves in the file's projection
    g = gpd.read_file(path, bbox=where).to_crs(cfg.CRS).geometry
    g = shapely.make_valid(np.asarray(g[g.notna() & ~g.is_empty].values, dtype=object))
    g = shapely.get_parts(shapely.get_parts(shapely.clip_by_rect(g, *window.bounds)))                      # twice: a collection can hold multipolygons
    return g[(shapely.get_type_id(g) == 3) & ~shapely.is_empty(g)]


def _between(a, xs, ys, x, y):
    """Values of the lattice a (rows at ys, columns at xs, evenly spaced) at the crossings of y and x, straight between its points."""
    def place(at, known):
        f = np.clip((at - known[0]) / (known[1] - known[0]), 0, len(known) - 1)
        i = np.minimum(f.astype(int), len(known) - 2)
        return i, (f - i).astype(np.float32)
    (j, v), (i, u) = place(y, ys), place(x, xs)
    rows = a[j] * (1 - v)[:, None] + a[j + 1] * v[:, None]
    return rows[:, i] * (1 - u) + rows[:, i + 1] * u


def read_tile(cfg, name):
    """TilePicture of one tile, given by its name in the grid or the name of its file."""
    from tiler.core import build_tiles as tiler                     # not for the app, which only draws: it is big, and can't be loaded without a console
    tiler.input_files(cfg)                                          # stops if one isn't there
    job = tiler.load_grid(cfg)
    idx = tiler.pick_tiles(job, [name])[0]
    tiler._load_outline(cfg, job)
    tile = job.areas[idx].intersection(job.outline_union) if job.areas.get(idx) is not None else None
    if tile is None or tile.is_empty or not job.areas[idx].intersects(job.ocean_union):
        raise SystemExit("There is nothing to build in this tile: it lies outside the ocean border")
    x0, y0, x1, y1 = tile.bounds
    with rasterio.open(cfg.DEM_PATH) as src:
        z, any_valid, xs, ys, z_land, land_ok = tiler.read_dem_lattice(cfg, src, x0, y0, x1, y1)
    if not any_valid:
        raise SystemExit("There is nothing to build in this tile: the DEM has no data there")

    pixel_mm = max(PIXEL_MM, max(x1 - x0, y1 - y0) / cfg.MM_TO_M / MAX_PIXELS)
    pixel = pixel_mm * cfg.MM_TO_M
    shape = max(1, int(np.ceil((y1 - y0) / pixel))), max(1, int(np.ceil((x1 - x0) / pixel)))
    x, y = x0 + (np.arange(shape[1]) + 0.5) * pixel, y1 - (np.arange(shape[0]) + 0.5) * pixel

    def inside(polygons):
        polygons = [p for p in polygons if p is not None and not p.is_empty]
        if not polygons:
            return np.zeros(shape, dtype=bool)
        return rasterize(polygons, out_shape=shape, transform=from_origin(x0, y1, pixel, pixel), dtype="uint8").astype(bool)

    # the land, as in the tiler's build() and _process_tile()
    unmapped = None
    if cfg.LAND_MASK_PATH:
        window = box(xs[0], ys[-1], xs[-1], ys[0]).buffer(abs(xs[1] - xs[0]), join_style=2)
        mask = shapely.union_all(_near(cfg, cfg.LAND_MASK_PATH, window))
        if cfg.UNMAPPED_PATH:
            unmapped = _near(cfg, cfg.UNMAPPED_PATH, window)
            if len(unmapped):                                       # close hairline gaps along the shared border
                eps = 0.01 * cfg.MM_TO_M
                mask = mask.union(shapely.union_all(unmapped)).buffer(eps, join_style=2).buffer(-eps, join_style=2)
        mask = tiler.polys_only(mask)
        z, _, _, land_in, _ = tiler.apply_land_mask(cfg, z, xs, ys, mask, z_land, land_ok)
    z = np.where(z <= cfg.SEA_THRESHOLD_M, 0.0, z).astype(np.float32)
    if cfg.LAND_MASK_PATH:
        if land_in.any():                                           # continued out to sea: the coast is a wall, not a slope
            z, known = tiler._extrapolate_into(z, ~land_in, tiler.FLAT_BAND_RINGS)
            z = np.where(known, z, np.float32(0.0))
        land = inside([mask])
    else:
        land = _between(z, xs, ys, x, y) > 0
    in_tile = inside([tile])
    land &= in_tile

    material = np.where(land, LAND, np.where(in_tile, SEA, 0)).astype("uint8")
    if cfg.OUTPUT_FORMAT == "3mf":                                  # painting only exists there
        for key, number in PAINTED:
            path = getattr(cfg, key)
            if path:
                g = unmapped if key == "UNMAPPED_PATH" and unmapped is not None else _near(cfg, path, box(x0, y0, x1, y1))
                if key == "SURFACE_WATER_PATH" and cfg.SURFACE_WATER_MIN_WIDTH_MM > 0 and len(g):
                    r, whole = cfg.SURFACE_WATER_MIN_WIDTH_MM / 2 * cfg.MM_TO_M, shapely.union_all(g)
                    g = [whole, whole.difference(whole.buffer(-r).buffer(r)).buffer(r)]
                material[land & inside(g)] = number
    else:
        material[land] = SEA                                        # one filament

    north, east = np.gradient(z, ys, xs)
    east, north = (np.where(land, _between(a, xs, ys, x, y), 0).astype(np.float16) for a in (east, north))
    heights = _between(z, xs, ys, x, y)[land]
    return TilePicture(material, east, north, pixel_mm, float(heights.max()) if heights.size else 0.0, 1 / cfg.MM_TO_M, cfg.COAST_STEP_MM)


def picture(tile, colours, exaggeration):
    """The tile in colour, lit from the north-west: an array of RGBA pixels, see-through outside it. colours: {setting in MATERIALS: (r, g, b)}.
    Slopes are as steep as on the print, so a flat map looks flat."""
    table = np.array([colours.get(m, (128, 128, 128)) for m in MATERIALS], dtype=np.float32)
    e, n = (a.astype(np.float32) * np.float32(exaggeration) for a in (tile.east, tile.north))
    lit = (-e * LIGHT[0].astype(np.float32) - n * LIGHT[1].astype(np.float32) + LIGHT[2].astype(np.float32)) / np.sqrt(e * e + n * n + 1)
    light = (SHADE + (1 - SHADE) * np.maximum(lit, 0)) * np.float32(FLAT / (SHADE + (1 - SHADE) * LIGHT[2]))
    out = np.empty((*tile.material.shape, 4), dtype="uint8")
    for i in range(3):
        out[..., i] = np.minimum(table[:, i][tile.material] * light, 255)
    out[..., 3] = np.where(tile.material, 255, 0)
    return out


def save(tile, path):
    with open(path, "wb") as f:                                     # a file, or numpy adds an ending of its own
        np.savez(f, **tile._asdict())


def load(path):
    with np.load(path) as f:
        return TilePicture(*(f[k] if f[k].ndim else f[k].item() for k in TilePicture._fields))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Work out what a tile will look like from above, without building it.")
    ap.add_argument("config", help="project TOML file")
    ap.add_argument("--tile", required=True, help="its name in the grid, or the name of its file (3 or tile_03)")
    ap.add_argument("--out", required=True, help="file to write (.npz)")
    ap.add_argument("--with", dest="settings", default="{}", help="settings to use instead of those in the file, as JSON: {\"BULLNOSE_ENABLED\": true}")
    ap.add_argument("--events", action="store_true", help="accepted like in the other commands; there is nothing to tell")
    a = ap.parse_args(argv)
    utf8_output()
    save(read_tile(load_config(Path(a.config).resolve(), **json.loads(a.settings)), a.tile), a.out)


if __name__ == "__main__":
    main()
