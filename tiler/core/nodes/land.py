"""Land mask: the region's land polygons, clipped to the outermost border."""
from types import SimpleNamespace

import shapely
from shapely.geometry import Polygon

from tiler.core.nodes.base import In, Node, Out
from tiler.core.nodes.region import Outline
from tiler.core.prep_tools import info, parts_gdf, polys_only, step
from tiler.core.settings import Setting


def make(C, outline, border, cell, s):
    """kept, clipped, dropped, filled: [polygons]; features: how many were read. cell: that a raster source is traced on (m); s: clip_pad_km,
    min_island_km2, fill_holes_km2."""
    aoi = border.buffer(s.clip_pad_km * 1000.0, join_style=2)
    with step("Reading and dissolving the land polygons"):
        land, features = outline.read(C, cell, aoi.bounds)
    with step("Clipping to the outermost border"):
        clipped = [p for p in shapely.get_parts(polys_only(shapely.difference(land, aoi))) if not p.is_empty]
        land = polys_only(shapely.intersection(land, aoi))
    parts = [p for p in shapely.get_parts(land) if not p.is_empty]
    smallest, min_hole, filled = s.min_island_km2 * 1e6, s.fill_holes_km2 * 1e6, []
    kept, dropped = [p for p in parts if p.area >= smallest], [p for p in parts if p.area < smallest]
    if min_hole > 0:
        new = []
        for p in kept:
            keep_rings = []
            for r in p.interiors:
                h = Polygon(r)
                if h.area >= min_hole:
                    keep_rings.append(r)
                else:
                    filled.append(h)
            new.append(Polygon(p.exterior, keep_rings))
        kept = new
    return SimpleNamespace(kept=kept, clipped=clipped, dropped=dropped, filled=filled, features=features)


def debug_layers(made, crs):
    return {"clipped_away": parts_gdf(made.clipped, crs), "dropped_islands": parts_gdf(made.dropped, crs), "filled_holes": parts_gdf(made.filled, crs)}


def tell(made, s, debug_name, note=""):
    info(f"  {made.features:,} source features -> {len(made.kept):,} polygons, {sum(p.area for p in made.kept) / 1e6:,.0f} km2 of land"
         + (f"; dropped {len(made.dropped):,} islands < {s.min_island_km2:g} km2" if made.dropped else "")
         + (f"; filled {len(made.filled):,} holes < {s.fill_holes_km2:g} km2" if made.filled else "") + note)
    if made.clipped:
        info(f"  left out {len(made.clipped):,} pieces of land ({sum(p.area for p in made.clipped) / 1e6:,.0f} km2) more than "
             f"{s.clip_pad_km:g} km outside the outermost border (clipped_away layer in {debug_name})")


class LandMask(Node):
    type, label, menu = "land_mask", "Mapped Land Mask", "Map"
    about = "Land polygons, clipped to the outermost border."
    inputs = (In("outline", "outline"),)
    outputs = (Out("mask", "mask", "land_mask.gpkg"),)
    others = ("land_mask_debug.gpkg",)
    needs_frame = True
    settings = (
        Setting("min_island_km2", "Min. island", "number", "Smaller dropped", "km²", "keep all"),
        Setting("fill_holes_km2", "Fill holes below", "number", "Lagoons, lakes", "km²", "none"),
        Setting("clip_pad_km", "Clip margin", "number", "Land kept this far outside the outermost border", "km", default=20.0),
    )

    def sources(self, ctx):
        return Outline.load(ctx)[0].at(ctx.frame.mask_cell)

    def run(self, ctx):
        outline, _ = Outline.load(ctx)
        info(f"Land mask from {outline.name}")
        made = make(ctx.C, outline, ctx.frame.shape, ctx.frame.mask_cell, ctx.s)
        made.kept = ctx.frame.cut(made.kept)               # exactly, with a rim: that stays flat
        ctx.write_polygons("land_mask.gpkg", made.kept)
        ctx.write_debug("land_mask_debug.gpkg", debug_layers(made, ctx.crs))
        tell(made, ctx.s, "land_mask_debug.gpkg")
