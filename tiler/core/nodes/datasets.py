"""What the data nodes share: the map's area as points, and where the files of a plan lie."""
import json
from functools import lru_cache
from pathlib import Path

import rasterio
from rasterio.warp import transform_bounds

from tiler.core import dem_catalog, fetch
from tiler.core.nodes.base import polygons_of
from tiler.core.prep_tools import info, is_raster, step, warn
from tiler.core.sources import shared_folder

SPACING_M = 3000.0


def area(C, masks, border, cell, label):
    """(longitudes, latitudes) of points all over the land in these mask files, with a margin; cell: the DEM's (m)."""
    margin = cell * dem_catalog.MARGIN_CELLS
    with step("Reading the land"):
        parts = [g for p in masks for g in polygons_of(p, C["CRS"])]
        lon, lat = dem_catalog.area_points(parts, C["CRS"], SPACING_M, margin, border.buffer(margin))
    if not len(lon):
        raise SystemExit(f"{label}: there is no land inside the outermost border")
    return lon, lat


def checked(found, missing):
    """The plan, after its warnings; missing: what to say when it has no files."""
    for text in found["warnings"]:
        warn(f"  {text}")
    if not found["tiles"]:
        raise SystemExit(missing)
    return found


def tell_sources(found):
    for s in found["sources"]:
        mine = [t for t in found["tiles"] if t["source"] == s["name"]]
        info(f"  {s['label']}: {len(mine):,} file{'s' if len(mine) != 1 else ''}, {fetch.size_text(sum(t['size'] or 0 for t in mine))}")


def read_plan(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def tiles_of(ctx, found, source):
    """The files of one source of a plan. They alone count of that source's folder: another node may have files in the same one."""
    root = shared_folder(ctx.project)
    mine = {root / t["path"] for t in found["tiles"] if t["source"] == source["name"]}
    folder = str(root / source["folder"])
    ctx.only[folder] = ctx.only.get(folder, set()) | mine
    return sorted(str(p) for p in mine)


def bounds_of(path):
    """(west, south, east, north) of a raster in degrees; None if it can't be opened as it is, or is no raster."""
    if not is_raster(str(path)) or not Path(path).is_file():
        return None
    return _bounds_of(str(path), Path(path).stat().st_mtime_ns)


@lru_cache(4096)
def _bounds_of(path, changed):
    try:
        with rasterio.open(path) as src:
            return transform_bounds(src.crs, "EPSG:4326", *src.bounds) if src.crs else None
    except rasterio.errors.RasterioError:
        return None


def areas_of(ctx, own=()):
    """[(box in degrees or None, is it there, its source's label)] of the files the last run found; own: files of the user's."""
    found, root = read_plan(ctx.out("plan.json")), shared_folder(ctx.project)
    labels = {s["name"]: s["label"] for s in found["sources"]}
    return [*((t.get("around") or bounds_of(root / t["path"]), (root / t["path"]).is_file(), labels[t["source"]]) for t in found["tiles"]),
            *((bounds_of(f), Path(f).exists(), "own files") for f in own)]
