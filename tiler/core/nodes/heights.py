"""Elevation Data: finds the height rasters for the map's land and downloads them, or takes your own."""
import json
from pathlib import Path

import rasterio
from rasterio.warp import transform_bounds

from tiler.core import dem_catalog, fetch
from tiler.core.dem_sources import files_in
from tiler.core.nodes.base import In, Node, Out, polygons_of
from tiler.core.prep_tools import info, step, warn
from tiler.core.settings import Setting
from tiler.core.sources import shared_folder


def kind_of(kind, scale):
    """(bare ground or surface, why)."""
    if kind != "automatic":
        return kind, "as set"
    kind = dem_catalog.automatic_kind(scale)
    return kind, (f"automatic: {dem_catalog.CANOPY_M:g} m of trees would be {dem_catalog.CANOPY_M * dem_catalog.DEFAULT_EXAG * 1000.0 / scale:.2f} mm "
                  f"on the print at x {dem_catalog.DEFAULT_EXAG:g}")


def find(C, masks, border, cell, scale, kind, label="Elevation Data"):
    """The plan (see dem_catalog.plan): which tiles of which sources cover the land in these mask files. cell: the DEM's (m)."""
    kind, why = kind_of(kind, scale)
    target, margin = cell / dem_catalog.FINER, cell * dem_catalog.MARGIN_CELLS
    info(f"{label}: {kind} ({why}), cells of {target:g} m or less (half the DEM's {cell:g} m)")
    with step("Reading the land"):
        parts = [g for p in masks for g in polygons_of(p, C["CRS"])]
        within = border.buffer(margin)

    def points(spacing):
        lon, lat = dem_catalog.area_points(parts, C["CRS"], spacing, margin, within)
        if not len(lon):
            raise SystemExit(f"{label}: there is no land inside the outermost border")
        return lon, lat
    found = dem_catalog.plan(points, target, kind, info)
    for w in found["warnings"]:
        warn(w)
    if not found["tiles"]:
        raise SystemExit(f"{label}: no source has heights for this map")
    return found


def tell(found):
    for s in found["sources"]:
        tiles = [t for t in found["tiles"] if t["source"] == s["name"]]
        size = sum(t["size"] or 0 for t in tiles)
        info(f"  {s['label']} ({s['cell_m']:g} m, {s['kind']}): {len(tiles):,} tiles, {fetch.size_text(size)}")


def files_of(ctx, plan):
    """The files and folders a heights plan names, in their order (first = wins where they overlap). Of the folders only the plan's own tiles count:
    another Elevation Data node may have tiles in the same ones."""
    found = json.loads(Path(plan).read_text(encoding="utf-8"))
    root = shared_folder(ctx.project)
    for s in found["sources"]:
        ctx.only[str(root / s["folder"])] = {root / t["path"] for t in found["tiles"] if t["source"] == s["name"]}
    return [ctx.path(f) for f in found.get("files", [])] + [str(root / s["folder"]) for s in found["sources"]]


class HeightsData(Node):
    type, label, menu = "heights_data", "Elevation Data", "Data Sources"
    about = ("Finds and downloads height rasters for the map's land, cells ≤ ½ elevation model cell. Bare ground where canopy would show at print scale, else "
             "surface; Copernicus fills gaps.")
    inputs = (In("extents", "mask", many=True),)
    was = {"extents": "land"}
    outputs = (Out("data", "dataset.heights", "plan.json"),)
    needs_frame = True
    settings = (
        Setting("kind", "Model type", "choice", "Automatic: bare ground finer than 1 : 750,000 (30 m canopy > 0.08 mm at × 2), else surface. "
                "Others: that type first", default="automatic", choices=dem_catalog.KINDS),
        Setting("files", "Own files", "rasters", "Files or tile folders, used instead of a search. First with data wins", default=[]),
    )

    def params(self, ctx):
        return {} if ctx.s.files else {"catalogue": dem_catalog.VERSION, "kind": kind_of(ctx.s.kind, ctx.frame.scale)[0]}

    def sources(self, ctx):
        return [ctx.path(f) for f in ctx.s.files]

    def brings(self, ctx):
        return files_of(ctx, ctx.out("plan.json"))

    def preview(self, ctx):
        return [("tiles", ctx.out("plan.json"))]

    def areas(self, ctx):
        """[(box in degrees or None, is it there, its source's label)] of the files the last run found; those of your own as they are."""
        found, root = json.loads(ctx.out("plan.json").read_text(encoding="utf-8")), shared_folder(ctx.project)
        labels = {s["name"]: f"{s['label']}, {s['kind']}" for s in found["sources"]}
        out = [(t.get("around"), (root / t["path"]).is_file(), labels[t["source"]]) for t in found["tiles"]]
        for f in found.get("files", []):
            for path in files_in(ctx.path(f)):
                with rasterio.open(path) as src:
                    out.append((transform_bounds(src.crs, "EPSG:4326", *src.bounds), True, "own files"))
        return out

    def run(self, ctx):
        if ctx.s.files:
            found = {"files": ctx.s.files, "sources": [], "tiles": [], "warnings": []}
            info(f"Elevation Data: {len(ctx.s.files)} source(s) of your own")
        else:
            found = find(ctx.C, ctx.inputs["extents"], ctx.frame.shape, ctx.frame.cell_m, ctx.frame.scale, ctx.s.kind)
        ctx.write_json("plan.json", found)
        tell(found)
