"""Border: the map's outline around the land, which sets the scale."""
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import shapely
from shapely.geometry import MultiPolygon, Polygon

from tiler.core.common import cell_size_m, map_extent_m, parse_crs
from tiler.core.nodes.base import In, Node, Out
from tiler.core.nodes.region import Outline
from tiler.core.outline import CLEAR_SHARE, joined_outline, map_outline, with_sea
from tiler.core.prep_tools import (FIRST_LOOK, RASTER_CELLS_ACROSS, info, need_files, open_path, parts_gdf, polys_only, raster_box, read_raster_union,
                                   read_union, step, warn)
from tiler.core.settings import Setting


def sea_strip_mm(s):
    """Width of the strip of sea along the land's own outline; with a distance from the coast there is sea anyway."""
    return s.sea_mm if not s.margin_mm else 0


def read_neighbours(C, outline, land, reach, sea):
    """Land that isn't the map's, up to `reach` (m) around it: the rest of the land source, and for a strip of sea the outline's neighbours."""
    crs, area, found = C["CRS"], shapely.box(*land.bounds).buffer(reach, join_style="mitre"), []
    if outline.where:
        found.append(read_union(open_path(C, outline.files[0]), crs, outline.layer, f"NOT ({outline.where})", touching=area)[0])
    if sea and outline.neighbours:
        path = open_path(C, outline.neighbours)
        own = gpd.read_file(path, rows=1).crs
        if own is None:
            raise SystemExit(f"{path} has no CRS; set one in QGIS (Layer Properties -> Source) and save again")
        # cut out in the file's own projection: a whole world doesn't survive being reprojected to a map of one state
        window = gpd.GeoSeries([shapely.segmentize(area.buffer(reach), reach)], crs=crs).to_crs(own).iloc[0]
        gdf = gpd.read_file(path, bbox=window.bounds, **({"where": outline.neighbours_where} if outline.neighbours_where else {}))
        cut = shapely.intersection(shapely.make_valid(np.array(gdf.geometry.values, dtype=object)), shapely.box(*window.bounds))
        found.append(polys_only(shapely.union_all(shapely.make_valid(gpd.GeoSeries(cut, crs=own).to_crs(crs).values))))
    return polys_only(shapely.union_all(found)) if found else Polygon()


def land_from_raster(C, outline, s, page, scale_of):
    """The land from a raster: a first look at the whole raster (RASTER_CELLS_ACROSS cells), which gives the scale; then, where the border is the
    land's own outline, the land again on the cells the nodes after it use."""
    values, paths = outline.checked_values(), outline.at(None)
    with step("Reading the land raster, a first look"):
        x0, y0, x1, y1 = raster_box(C, paths)
        rough = max(x1 - x0, y1 - y0) / RASTER_CELLS_ACROSS
        land, _ = read_raster_union(C, paths, values, rough, (x0, y0, x1, y1), FIRST_LOOK)
    if land.is_empty or s.margin_mm:
        return land                                       # a border off the coast is smooth on the scale of millimetres: the first look will do
    cell = cell_size_m(scale_of(land), page.nozzle_mm, page.cell_nozzle_ratio) / 2
    if cell >= rough * 0.9:
        return land
    paths = outline.at(cell)                              # with {cell} in it: the size the nodes after use, downloaded now if need be
    need_files(C, "Land source", paths)
    with step("Reading the land raster"):
        return read_raster_union(C, paths, values, cell, land.buffer(2 * rough).bounds, "Reading the land raster")[0]


def draw(C, outline, s, page):
    """Land polygons -> one smooth outline around them, see outline.py. Its sizes are millimetres on the print, and the print's scale depends
    on the outline: so the scale is worked out from the land and the margin first. s: the node's settings; page: size_mm, axis, nozzle_mm,
    cell_nozzle_ratio, and scale for a fixed one (else None). Returns line, land, scale, report."""
    def scale_of(g):
        if page.scale:
            return page.scale
        x0, y0, x1, y1 = g.bounds
        real = {"long": max(x1 - x0, y1 - y0), "width": x1 - x0, "height": y1 - y0}[page.axis]
        return real * 1000.0 / (page.size_mm - 2 * s.margin_mm)
    if outline.raster:
        land = land_from_raster(C, outline, s, page, scale_of)
    else:
        with step("Reading and dissolving the land polygons"):
            land, _ = read_union(open_path(C, outline.files[0]), C["CRS"], outline.layer, outline.where)
    land = outline.cut(land, C["CRS"])
    if land.is_empty:
        raise SystemExit(f"there are no polygons in {outline.files[0]}" + (" that match the land filter" if outline.where else "")
                         + (" within the land box" if outline.box else "") + (" with the land's raster values" if outline.raster else ""))
    with step("Drawing the outline"):
        scale = scale_of(land)
        if s.margin_mm == 0:                               # the land's own outline (a state, a country without a coast): all of it, as it is
            line, report = land, {"straight": [], "dropped": []}
            sea = sea_strip_mm(s)
            others = None
            # again with a strip of sea (the same print size then covers more), or when small far-off land is left out (it then covers less, and
            # what is small has to be judged again: the NW Hawaiian Islands at first make Kauai look too small)
            for _ in range(5):
                line, mm = land, scale / 1000.0
                join, smallest = s.join_islands_mm * mm, s.min_part_mm2 * mm ** 2
                if others is None:                        # land of the neighbours, not water to bridge
                    others = read_neighbours(C, outline, land, 4 * sea * mm, sea) if join or sea else Polygon()
                if join or smallest:
                    line, report["dropped"] = joined_outline(land, others, join, 0 if sea else smallest)
                if sea:
                    line, report["dropped"] = with_sea(line, land, others, sea * mm, smallest)
                elif not smallest:
                    break
                before, scale = scale, scale_of(line)
                if abs(scale / before - 1) < 0.001:
                    break
        for _ in range(3 if s.margin_mm else 0):           # again when far-off land is left out: the same print size then covers less
            mm = scale / 1000.0
            line, report = map_outline(land, s.margin_mm * mm, s.close_gaps_mm * mm, s.smooth_mm * mm, int(s.smooth_passes), s.straight_min_mm * mm,
                                       0.25 * mm, s.min_part_percent / 100.0)
            before, scale = scale, scale_of(MultiPolygon([p for p in shapely.get_parts(land) if p.intersects(line)]))
            if abs(scale / before - 1) < 0.001:
                break
    return SimpleNamespace(line=line, land=land, scale=scale, report=report)


def parts(line):
    return [p for p in shapely.get_parts(line) if not p.is_empty]


def debug_layers(drawn, crs):
    straight = drawn.report["straight"]
    return {"left_out": parts_gdf(drawn.report["dropped"], crs),
            "straight_edges": gpd.GeoDataFrame({"length_km": [g.length / 1000 for g in straight]}, geometry=straight, crs=crs)}


def tell(drawn, line, s, debug_name, note=""):
    """What came of it, for the log. line: the outline as written (hand edits may have changed it)."""
    report, scale, n, sea = drawn.report, drawn.scale, len(parts(line)), sea_strip_mm(s)
    info(f"  {n} outline{'s' if n != 1 else ''}, {line.area / 1e6:,.0f} km2, "
         + (f"about {s.margin_mm * scale / 1e6:,.0f} km off the coast" if s.margin_mm else
            "the land's own outline" + (f" and {sea * scale / 1e6:,.0f} km of sea along its coasts" if sea else "")) + note)
    if s.margin_mm and report.get("smooth_share", 1.0) != 1.0:
        share = report["smooth_share"]
        info("  smoothing " + (f"cut to {share * s.smooth_mm:g} mm" if share else "left out" if share == 0 else "and rounding left out")
             + f": more would bring the border within {CLEAR_SHARE * s.margin_mm:g} mm of the land (the margin is {s.margin_mm:g} mm)")
    for g in report["straight"]:
        x0, y0, x1, y1 = g.bounds
        info(f"  follows a straight land border for {g.length / 1000:,.0f} km, around {(x0 + x1) / 2:.0f}, {(y0 + y1) / 2:.0f}")
    if report["dropped"] and not s.margin_mm:
        info(f"  left out {len(report['dropped'])} pieces smaller than {s.min_part_mm2:g} mm2 on the print (left_out layer in {debug_name})")
    elif report["dropped"]:
        info(f"  left out {len(report['dropped'])} far-off pieces with less than {s.min_part_percent:g}% of the land each (left_out layer in {debug_name})")
    if s.margin_mm and sum(p.area for p in shapely.get_parts(drawn.land) if p.intersects(line) and not p.within(line)):
        warn("the outline crosses land: raise the margin or lower the smoothing")


class Border(Node):
    type, label, menu = "border", "Outer Border", "Map"
    about = ("Map outline: smoothed hull of the land; bridges bays, follows straight borders exactly. Sets the scale (its bounding box = print size). "
             "Hand edits are kept. Sizes in print mm.")
    inputs = (In("outline", "outline"), In("print", "print"))
    outputs = (Out("frame", "frame", "outer_border.gpkg"),)
    others = ("outer_border_debug.gpkg",)
    editable = True
    read_in_params = ("print",)       # another printer leaves the border up to date
    settings = (
        Setting("margin_mm", "Coast margin", "number", "0 = land outline is the border; only Outline: settings apply then", "mm", "none (land outline)", 20.0),
        Setting("join_islands_mm", "Outline: island join", "number", "Margin 0 only. Water ≤ 2× this between islands or in bays becomes map. "
                "Neighbouring land never does", "mm", "none", 2.0),
        Setting("min_part_mm2", "Outline: min. part", "number", "Margin 0 only. Smaller separate parts dropped", "mm²", "keep all", 25.0),
        Setting("sea_mm", "Outline: sea strip", "number", "Margin 0 only. Sea band along coasts; stops at neighbouring land, halfway across straits",
                "mm", "none", 0.0),
        Setting("close_gaps_mm", "Bridge bays", "number", "Bays / straits ≤ 2× this", "mm", "none", 55.0),
        Setting("smooth_mm", "Smooth bends below", "number", "Smaller bends removed", "mm", "none", 5.0),
        Setting("smooth_passes", "Smoothing passes", "whole", "Chaikin passes; each doubles the vertices", "", "none", 4, 6),
        Setting("straight_min_mm", "Min. straight border", "number", "Straight land edges this long or more are followed exactly, sharp corners", "mm",
                "never", 60.0),
        Setting("min_part_percent", "Min. part share", "number", "Far-off islands below this share of land dropped", "% of the land", "keep all", 5.0, 100),
    )

    def sources(self, ctx):
        outline, _ = Outline.load(ctx)
        return outline.at(None) + ([outline.neighbours] if sea_strip_mm(ctx.s) and outline.neighbours else [])

    def uses(self, ctx):
        outline, _ = Outline.load(ctx)
        return [("neighbouring countries (where the sea stops)", None, [outline.neighbours])] if sea_strip_mm(ctx.s) and outline.neighbours else []

    def listing(self, ctx):
        if not sea_strip_mm(ctx.s) or not ctx.graph:
            return ""
        source = ctx.graph.source_of(ctx.id, "outline")
        node = source and ctx.graph.kind(source)
        return node.neighbours_listing(ctx.graph.ctx(source)) if hasattr(node, "neighbours_listing") else ""

    def params(self, ctx):
        page = ctx.json("print")
        return {k: page[k] for k in ("size_mm", "axis", "nozzle_mm", "cell_nozzle_ratio")}

    def has_sea(self, ctx, masks):
        return bool(ctx.s.margin_mm or ctx.s.sea_mm)

    def run(self, ctx):
        outline, crs = Outline.load(ctx)
        ctx.crs = parse_crs(crs)
        page = SimpleNamespace(**ctx.json("print"), scale=None)
        if page.size_mm <= 2 * max(ctx.s.margin_mm, sea_strip_mm(ctx.s)):
            raise SystemExit("the print size must be more than twice the margin and the sea strip")
        info(f"Outermost border around the land in {outline.name}")
        drawn = draw(ctx.C, outline, ctx.s, page)
        out = ctx.out("outer_border.gpkg")
        ctx.write_polygons(out.name, parts(drawn.line))
        ctx.write_debug("outer_border_debug.gpkg", debug_layers(drawn, ctx.crs))
        tell(drawn, drawn.line, ctx.s, "outer_border_debug.gpkg")
        w, h = map_extent_m(out, ctx.crs)
        scale = {"long": max(w, h), "width": w, "height": h}[page.axis] * 1000.0 / page.size_mm
        info(f"Map: scale 1 : {scale:,.0f}; outermost border {w * 1000 / scale:,.0f} x {h * 1000 / scale:,.0f} mm")
