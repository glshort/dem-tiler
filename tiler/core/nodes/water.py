"""Surface Water Data, and the layer made from it: lakes and rivers, joined up and widened so they show on the print."""
import math
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pyogrio
import shapely
from shapely.geometry import Polygon

from tiler.core import water_catalog
from tiler.core.nodes.base import In, Node, Out
from tiler.core.nodes.cover import layer_settings
from tiler.core.nodes.datasets import area, areas_of, checked, read_plan, tell_sources, tiles_of
from tiler.core.nodes.unmapped import file_names
from tiler.core.polygons import _pieces, buffer_parts, close_parts, connected, read_area, widen_narrow
from tiler.core.prep_tools import as_list, info, open_path, parts_gdf, polys_only, read_lines, read_raster_union, read_union, step, union_in_blocks, warn
from tiler.core.print_sizes import size_setting
from tiler.core.settings import Setting
from tiler.core.sources import shared_folder
from tiler.core.us_states import RIVER_MM2

EXTRA_VERSION = 2                  # of the way extra water from a raster is added (add_extra)
EXTRA_GAP_CELLS = 2                # extra water within this many raster cells of the polygons is theirs (at least; or the polygons' own detail)


# ---------------------------------------------------------------- the data
def find(C, masks, border, cell, which, extra, label="Surface Water Data"):
    """The plan (see water_catalog.plan) for the land in these mask files. cell: the DEM's (m)."""
    info(f"{label}: {which}")
    points = area(C, masks, border, cell, label)
    return checked(water_catalog.plan(points, which, info, cell_m=cell, extra=extra), f"{label}: no lake and river data found for this map")


def extra_sources(cell, extra):
    """For a signature: the rasters that can add water, None if none is considered at this cell."""
    return {**water_catalog.EXTRAS, "ccap_water": [1]} if any(water_catalog.extra_wanted(k, cell, extra) for k in water_catalog.DETAIL_M) else None


def polygons_in(root, found, layer=None, where=None):
    """What to read of a plan's files: files, layers, wheres (one per file), several (are there providers side by side, each with a layer and filter of
    its own), extra (None, or the raster that adds water: paths, values, label, cell_m, detail_m). root: the shared folder; layer, where: these
    instead of the plan's."""
    all_groups = water_catalog.polygon_groups(found)
    files, layers, wheres = [], [], []
    for name, its_layer, its_where, inner in all_groups:
        for t in found["tiles"]:
            if t.get("source", found["provider"]) == name:
                files.append(str(root / t["path"]) + (f"/{inner}" if inner else ""))
                layers.append(layer or its_layer)
                wheres.append(where or its_where)
    extra = None
    if more := found.get("extra"):
        about = next(s for s in found["sources"] if s["name"] == more["source"])
        extra = {"paths": [str(root / t["path"]) for t in found["tiles"] if t.get("source") == more["source"]], "values": more["values"],
                 "label": about["label"], "cell_m": about.get("cell_m"), "detail_m": water_catalog.detail_of(found)}
    return SimpleNamespace(files=files, layers=layers, wheres=wheres, several=len(all_groups) > 1, extra=extra)


class WaterData(Node):
    type, label, menu = "water_data", "Surface Water Data", "Data Sources"
    about = "Finds and downloads lake and river polygons for the map's land, or takes your own."
    inputs = (In("extents", "mask", many=True),)
    was = {"extents": "land"}
    outputs = (Out("data", "dataset.water", "plan.json"),)
    needs_frame = True
    settings = (
        Setting("provider", "Provider", "choice", "Automatic: NHD in US states, OpenStreetMap elsewhere", default="automatic", choices=water_catalog.PROVIDERS),
        Setting("extra", "Extra water", "choice", "Automatic: cells < 2× the polygons' detail (NHD 12 m, OSM 10 m): adds a finer raster's water where the "
                "polygons have none. None: polygons only", default="automatic", choices=water_catalog.EXTRA),
        Setting("files", "Own files", "vectors", "Lake and river polygons, used instead of a search. Files are merged", default=""),
        Setting("layer", "Layer", "layers", "Own files only. Comma-separated; empty = first layer", default=""),
        Setting("where", "Filter", "text", "Own files only. SQL WHERE, e.g. kind IN ('Lake', 'River'); empty = all", default=""),
    )

    def params(self, ctx):
        return {} if ctx.s.files else {"catalogue": water_catalog.VERSION, "extra": extra_sources(ctx.frame.cell_m, ctx.s.extra)}

    def sources(self, ctx):
        return [ctx.path(f) for f in as_list(ctx.s.files)]

    def brings(self, ctx):
        found = read_plan(ctx.out("plan.json"))
        if found.get("files"):
            return []
        what = polygons_in(shared_folder(ctx.project), found)
        return what.files + (what.extra["paths"] if what.extra else [])

    def preview(self, ctx):
        return [("tiles", ctx.out("plan.json"))]

    def areas(self, ctx):
        return areas_of(ctx, self.sources(ctx))

    def run(self, ctx):
        s = ctx.s
        if files := as_list(s.files):
            info(f"Surface Water Data: {len(files)} file(s) of your own")
            ctx.write_json("plan.json", {"files": files, "layer": s.layer or None, "where": s.where or None, "sources": [], "tiles": [], "warnings": []})
            return
        found = find(ctx.C, ctx.inputs["extents"], ctx.frame.shape, ctx.frame.cell_m, s.provider, s.extra)
        ctx.write_json("plan.json", found)
        tell_sources(found)


# ---------------------------------------------------------------- the layer
def add_extra(water, extra, cell, min_area=0.0, detail=0.0, land=None):
    """The polygons `water` plus the raster's `extra` water where they have none. Within 2 x gap of the polygons (gap: their detail on the
    ground, at least EXTRA_GAP_CELLS cells) the water is theirs: their outlines win, and a shore the raster draws a little elsewhere adds
    nothing. Of the rest, pieces of at least min_area m2 are added, grown back over that strip within the raster's water so a creek still
    reaches its lake (taking the raster's shore only right there). With `land`, the coastline is treated the same way: the raster's water off the
    land is sea, and what lies along it is only another drawing of the shore. Returns (water, the pieces added)."""
    sea = Polygon()
    if land is not None and not extra.is_empty:
        sea, extra = polys_only(shapely.difference(extra, land)), polys_only(shapely.intersection(extra, land))
    if extra.is_empty:
        return water, []
    reach = 2 * max(EXTRA_GAP_CELLS * cell, detail)
    theirs = shapely.union_all([g.buffer(reach, quad_segs=4) for g in (water, sea) if not g.is_empty])
    own = polys_only(extra.difference(theirs)) if not theirs.is_empty else extra
    pieces = np.array([p for p in shapely.get_parts(own) if p.area >= max(min_area, cell * cell)], dtype=object)
    if not len(pieces):
        return water, []
    grown = polys_only(shapely.intersection(shapely.union_all(shapely.buffer(pieces, reach + cell, quad_segs=2)), extra))
    added = polys_only(shapely.difference(grown, water)) if not water.is_empty else grown
    added = [p for p in shapely.get_parts(added) if p.intersects(shapely.union_all(pieces))]
    return polys_only(shapely.union_all([water, *added])), added


def big_rivers(path, layer, where, catchment):
    """The filter `where` (or None) plus that on the catchment: (attribute, km2), None = no limit. Lines without that attribute are all kept."""
    if not catchment:
        return where
    field, km2 = catchment
    name = next((f for f in pyogrio.read_info(path, layer=layer)["fields"] if f.lower() == field.lower()), None)
    if name is None:
        warn(f"River lines: {file_names([path])} has no attribute {field or '(Catchment field is empty)'}: Min. catchment not applied")
        return where
    big = f'"{name}" >= {km2!r}'
    return f"({where}) AND {big}" if where else big


def river_lines(C, rivers, land, border, min_length):
    """The lines of `rivers` (files, layer, where, catchment) on land that belong to something at least min_length m long, and how many lines there were."""
    found = []
    for p in rivers.files:
        path = open_path(C, p)
        for layer in rivers.layer if isinstance(rivers.layer, list) else [rivers.layer]:
            found.append(read_lines(path, C["CRS"], layer, big_rivers(path, layer, rivers.where, rivers.catchment), touching=border))
    lines = np.concatenate(found)
    n = len(lines)
    # a river comes in many pieces, from one confluence to the next: what counts is the length of everything that hangs together
    group = connected(lines)
    length = np.bincount(group, weights=shapely.length(lines), minlength=1)
    lines = lines[length[group] >= min_length] if n else lines
    shapely.prepare(land)
    inside = shapely.contains_properly(land, lines)
    cut = shapely.get_parts(shapely.intersection(lines[~inside], land)) if (~inside).any() else np.array([], dtype=object)
    cut = shapely.get_parts(cut)                              # a collection can hold multi-part lines
    return np.concatenate([lines[inside], cut[shapely.length(cut) > 0]]), n


def make(C, polygons, rivers, masks, border, cell, s, hints, edit=None):
    """Lake and river polygons -> the big ones, joined up, small pieces and islands dropped, widened so they show on the print.
    polygons: as from polygons_in; rivers: lines (files, layer, where, catchment); either can have no files. cell: that the extra raster is traced on. s: the
    sizes on the ground and join_by; hints: what to check when there are no polygons, no lines, too many lines; edit: as in unmapped.make."""
    crs, extra = C["CRS"], polygons.extra
    water, features, lines, n_lines = Polygon(), 0, [], 0
    with step("Reading and dissolving the lakes and rivers"):
        if polygons.files:
            water, features = read_union([open_path(C, p) for p in polygons.files], crs, polygons.layers[0],
                                         polygons.wheres if polygons.several else polygons.wheres[0], touching=border, min_km2=s.min_source_km2, in_blocks=True,
                                         join_by=s.join_by, layers=polygons.layers if polygons.several else None)
            water = polys_only(shapely.force_2d(water))
    if polygons.files and water.is_empty:
        warn(f"no lakes or rivers on this map: check {hints[0]}")
    extra_added, land = [], read_area(masks, crs)
    if extra:
        raster, _ = read_raster_union(C, extra["paths"], extra["values"], cell, border.bounds, f"Reading the water of {extra['label']}")
        with step(f"Adding water the polygons lack, from {extra['label']}"):
            cell = max(cell, extra["cell_m"] or 0)            # read_raster_union never traces finer than the raster
            water, extra_added = add_extra(water, raster, cell, s.min_source_km2 * 1e6, extra["detail_m"], land)
        more = sum(p.area for p in extra_added)
        info(f"  {len(extra_added):,} pieces of water added from {extra['label']}, "
             + (f"{more / 1e6:,.2f} km2" if more >= 1e5 else f"{more:,.0f} m2"))
    with step("Clipping to the land mask" + (" and the unmapped land" if len(masks) > 1 else "")):
        source = [p for p in shapely.get_parts(polys_only(water.intersection(land))) if not p.is_empty]
    if rivers.files:
        with step("Reading the rivers drawn as lines"):
            lines, n_lines = river_lines(C, rivers, land, border, s.lines_min_length_m)
        if not len(lines):
            warn(f"no rivers drawn as lines on this map: check {hints[1]}")
    with step("Closing gaps"):
        parts = close_parts(source, s.close_gaps_m)
    with step("Dropping small pieces, filling islands and widening"):
        min_area, min_hole, filled, kept = s.min_area_km2 * 1e6, s.fill_holes_km2 * 1e6, [], []
        dropped = [p for p in parts if p.area < min_area]
        for p in parts:
            if p.area >= min_area:
                holes = [Polygon(r) for r in p.interiors]
                filled += [h for h in holes if h.area < min_hole]
                kept.append(Polygon(p.exterior, [h.exterior for h in holes if h.area >= min_hole]))
        # not clipped to the land again: the tiler never paints the sea, and a river that stops exactly on the coastline would leave
        # specks of land colour along its mouth
        parts = buffer_parts(kept, s.grow_m, 5)
    if s.min_width_m and parts:
        with step("Widening what is too narrow to print"):
            parts = widen_narrow(parts, s.min_width_m, known=2 * s.grow_m)
    if len(lines) and s.lines_width_m:                        # they have their width already: not widened with the others
        with step("Giving the lines their width"):
            drawn = shapely.buffer(lines, s.lines_width_m / 2, quad_segs=5)
            parts = _pieces(union_in_blocks(np.concatenate([np.asarray(parts, dtype=object), drawn])))
    if s.min_land_m and parts:
        with step("Filling land too narrow to print"):        # last: widening makes the land between two channels narrower
            parts = close_parts(parts, s.min_land_m / 2)
    added = removed = Polygon()
    water = polys_only(shapely.union_all(parts))
    if edit:
        with step("Applying hand edits"):
            water, added, removed = edit(water)
    if len(lines) and water.area > 0.2 * land.area:
        warn(f"{water.area / land.area:.0%} of the land is water now: too many rivers for this scale? Keep the bigger ones with {hints[2]}, "
             "e.g. by stream order or discharge")
    return SimpleNamespace(final=[p for p in shapely.get_parts(water) if not p.is_empty], source=source, lines=lines, n_lines=n_lines, dropped=dropped,
                           filled=filled, extra_added=extra_added if extra else None, features=features, added=added, removed=removed)


def debug_layers(made, crs):
    return {"source_on_land": parts_gdf(made.source, crs), **({} if made.extra_added is None else {"extra_added": parts_gdf(made.extra_added, crs)}),
            "lines_on_land": gpd.GeoDataFrame(geometry=list(made.lines), crs=crs), "dropped_small": parts_gdf(made.dropped, crs),
            "filled_islands": parts_gdf(made.filled, crs)}


def tell(made, s, note=""):
    if made.n_lines:
        info(f"  {made.n_lines:,} river lines, {float(shapely.length(made.lines).sum()) / 1e3:,.0f} km of them used")
    info(f"  {made.features:,} lakes and rivers of {s.min_source_km2:g} km2 and up ({sum(p.area for p in made.source) / 1e6:,.0f} km2 on land) -> "
         f"{len(made.final):,} polygons, {sum(p.area for p in made.final) / 1e6:,.0f} km2; dropped {len(made.dropped):,} small pieces, "
         f"filled {len(made.filled):,} islands" + note)


def catchment_km2(mm2, scale):
    """The catchment of mm2 on the print at 1 : scale, in km2, to two digits (2,000 rather than 1,994)."""
    km2 = mm2 * (scale / 1e6) ** 2
    return round(km2, 1 - math.floor(math.log10(km2)))


def _size(key, *text):
    return size_setting("water", key, *text)


class SurfaceWater(Node):
    type, label, menu = "surface_water", "Surface Water", "Layers"
    purpose = "lakes and rivers"
    about = "Printable lakes and rivers, joined and widened. Polygons, rivers drawn as lines, or both."
    inputs = (In("data", "dataset.water", required=False), In("extents", "mask", many=True))
    was = {"extents": "land"}
    outputs = (Out("layer", "layer", "surface_water.gpkg"),)
    others = ("debug.gpkg",)
    needs_frame = True
    for_others = ("filament",)
    settings = (
        *layer_settings(1),
        Setting("join_by", "Group by", "text", "Attribute (river name / ID); grouped polygons count as one for Min. source polygon; empty = none", default=""),
        _size("min_source_mm2", "Min. source polygon", "Smaller dropped", "keep all"),
        _size("close_gaps_mm", "Close gaps", "Gaps ≤ 2× this"),
        _size("min_area_mm2", "Min. piece", "Smaller dropped, after closing gaps", "keep all"),
        _size("fill_holes_mm2", "Fill islands below", "Smaller islands filled"),
        _size("grow_mm", "Widen", "On each side"),
        _size("min_width_mm", "Min. river width", "Narrower water widened to this", "off"),
        _size("min_land_mm", "Min. land width", "Narrower land between water filled", "off"),
        Setting("rivers", "River lines", "vectors", "Line source; same-schema files merged. Optional", default=""),
        Setting("rivers_layer", "Line layer", "layers", "Comma-separated; empty = first layer", default=""),
        Setting("rivers_where", "Line filter", "text", "SQL WHERE, e.g. ORD_STRA >= 5; empty = all", default=""),
        Setting("rivers_catchment_mm2", "Min. catchment", "number", "Rivers draining less, on the print, dropped: Catchment field ≥ this × scale². "
                "Follows the print size", "mm²", "off", RIVER_MM2),
        Setting("rivers_catchment_field", "Catchment field", "text", "Line attribute: catchment in km² (HydroRIVERS: UPLAND_SKM)", default="UPLAND_SKM"),
        _size("lines_width_mm", "Line width", "Painted width", "off"),
        _size("lines_min_length_mm", "Min. line length", "Connected lines count as one; shorter dropped", "keep all"),
    )

    def problems(self, ctx):
        return [] if "data" in ctx.inputs or ctx.s.rivers else ["input data is not connected, and no River lines are set: one of them is needed"]

    def _polygons(self, ctx):
        if "data" not in ctx.inputs:
            return SimpleNamespace(files=[], extra=None)
        found = read_plan(ctx.inputs["data"])
        if files := found.get("files"):
            return SimpleNamespace(files=[ctx.path(f) for f in files], layers=[found["layer"]], wheres=[found["where"]], several=False, extra=None)
        for s in found["sources"]:
            tiles_of(ctx, found, s)
        return polygons_in(shared_folder(ctx.project), found)

    def _rivers(self, ctx):
        s = ctx.s
        return SimpleNamespace(files=[ctx.path(f) for f in as_list(s.rivers)], layer=s.rivers_layer or None, where=s.rivers_where or None)

    def _catchment(self, ctx):
        """(attribute, km2) of the smallest river drawn from lines, None = no limit."""
        s = ctx.s
        return (s.rivers_catchment_field, catchment_km2(s.rivers_catchment_mm2, ctx.frame.scale)) if s.rivers and s.rivers_catchment_mm2 else None

    def sources(self, ctx):
        polygons = self._polygons(ctx)
        return polygons.files + self._rivers(ctx).files + (polygons.extra["paths"] if polygons.extra else [])

    def uses(self, ctx):
        lines = self._rivers(ctx).files
        return (super().uses(ctx) if "data" in ctx.inputs else []) + ([("rivers drawn as lines", None, lines)] if lines else [])

    def params(self, ctx):
        catchment = self._catchment(ctx)
        return {"ground": self.ground(ctx), "extra": EXTRA_VERSION if self._polygons(ctx).extra else None, **({"catchment": catchment} if catchment else {})}

    def run(self, ctx):
        s, polygons, rivers = self.sized(ctx), self._polygons(ctx), self._rivers(ctx)
        info(f"Surface water from {file_names(polygons.files + rivers.files)}")
        info(self.size_note(ctx))
        rivers.catchment = self._catchment(ctx)
        if rivers.catchment:
            info(f"  river lines: catchment of {rivers.catchment[1]:g} km2 and up ({rivers.catchment[0]})")
        made = make(ctx.C, polygons, rivers, ctx.inputs["extents"], ctx.frame.shape, ctx.frame.mask_cell, s,
                    ("the water data and Min. source polygon", "River lines, Min. catchment, Line filter and Min. line length", "Min. catchment or Line filter"))
        ctx.write_polygons("surface_water.gpkg", made.final)
        ctx.write_debug("debug.gpkg", debug_layers(made, ctx.crs))
        tell(made, s)
