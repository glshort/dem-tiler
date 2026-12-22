"""File: a file of your own in place of what a node would make, e.g. a tile grid drawn by hand."""
import shutil
from pathlib import Path

import geopandas as gpd
import rasterio

from tiler.core.nodes.base import Node, Out
from tiler.core.nodes.grid import connector_depth_problems, fits, hole_depth_problems
from tiler.core.nodes.joints import Connectors, MountingHoles
from tiler.core.prep_tools import info, is_raster, open_path
from tiler.core.settings import Setting

KINDS = {"mask": "Mask", "grid": "Tile Grid", "connectors": "Connectors", "holes": "Mounting Holes", "sheet": "Layout Border", "heights": "Heights"}
SHAPES = {"holes": ("Point", "MultiPoint")}            # anything else: polygons


def _out(kind):
    return Out(kind, kind, "heights.tif" if kind == "heights" else f"{kind}.gpkg")


class File(Node):
    type, label, menu = "file", "File", "Data Sources"
    about = "A file of your own as a mask, tile grid, connectors, mounting holes, layout border or heights. The file itself is never changed."
    outputs = tuple(_out(k) for k in KINDS)                # of one node: only the one that is picked, see set_up
    settings = (
        Setting("kind", "Kind", "choice", "What the file is used as", default="mask", choices=tuple(KINDS), texts=tuple(KINDS.values())),
        Setting("path", "File", "mask", "Vector file; heights: raster in metres", default=""),
        Setting("layer", "Layer", "text", "Empty = first layer", default=""),
        # what the nodes after it have to know about such a file, called as in the node that would make it
        Setting("clearance_mm", "Side clearance", "number", "Pocket oversize, all around, in tiles and layout sheets", "mm", "none (exact fit)", only=("kind", "connectors")),
        *(s._replace(only=("kind", "connectors")) for s in Connectors.settings if s.key in Connectors.for_others),
        *(s._replace(only=("kind", "holes")) for s in MountingHoles.settings if s.key in ("diameter_mm", "sheet_diameter_mm", *MountingHoles.for_others)),
        Setting("setback_mm", "Setback", "number", "How far the outline lies inside the outermost border. Mounting holes that get it keep clear of its edge", "mm", "none",
                only=("kind", "sheet")),
    )
    for_others = ("clearance_mm", "diameter_mm", "sheet_diameter_mm", "setback_mm", *Connectors.for_others, *MountingHoles.for_others)

    def set_up(self, raw):
        self.outputs = (_out(raw["kind"] if raw.get("kind") in KINDS else "mask"),)
        return self

    @classmethod
    def start_with(cls, wanted):
        return {"kind": wanted}

    def problems(self, ctx):
        s = ctx.s
        if not s.path:
            return ["no file set yet"]
        if (s.kind == "heights") != is_raster(ctx.path(s.path)):
            return ["heights have to be a raster" if s.kind == "heights" else f"{KINDS[s.kind].lower()}: a vector file is needed, not a raster"]
        if s.kind == "connectors":
            return connector_depth_problems(ctx, s.depth_mm, s.height_clearance_mm)
        return hole_depth_problems(ctx, s.hole_depth_mm) if s.kind == "holes" else []

    def sources(self, ctx):
        return [ctx.path(ctx.s.path)]

    def uses(self, ctx):
        """Heights and masks are cited, by what the nodes after it take them for; a grid, holes and the like are no data."""
        if ctx.s.kind == "heights":
            return [("terrain heights", None, self.sources(ctx))]
        if ctx.s.kind != "mask":
            return []
        g = ctx.graph
        beyond = any(g.source_of(i, x.name) == ctx.id for i in g.ids for x in g.kind(i).inputs if x.name == "unmapped")
        return [("neighbouring land" if beyond else "land and coastline", None, self.sources(ctx))]

    def fits(self, ctx, path):
        return fits(ctx, path)

    def run(self, ctx):
        s, out = ctx.s, ctx.out(self.outputs[0].file)
        path, name = open_path(ctx.base, ctx.path(s.path)), Path(s.path).name
        if s.kind == "heights":
            with rasterio.open(path) as src:
                if src.crs is None:
                    raise SystemExit(f"{name} has no CRS; set one in QGIS (Layer Properties -> Source) and save again")
                size = f"{src.width:,} x {src.height:,} cells"
            tmp = out.with_name(out.name + ".part.tif")
            shutil.copyfile(path, tmp)
            ctx.put(tmp, out)
            info(f"File: {name}, {size}")
            return
        found = gpd.read_file(path, **({"layer": s.layer} if s.layer else {}))
        if found.crs is None:
            raise SystemExit(f"{name} has no CRS; set one in QGIS (Layer Properties -> Source) and save again")
        want = SHAPES.get(s.kind, ("Polygon", "MultiPolygon"))
        good = found[found.geometry.notna() & found.geom_type.isin(want)]
        if not len(good):
            raise SystemExit(f"{name} has no {'points' if s.kind in SHAPES else 'polygons'}")
        ctx.write_table(out.name, good.reset_index(drop=True))
        left = len(found) - len(good)
        info(f"File: {name}, {len(good):,} {'points' if s.kind in SHAPES else 'polygons'}" + (f"; {left:,} other features left out" if left else ""))
