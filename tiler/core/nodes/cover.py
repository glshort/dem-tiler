"""Land Cover Data, and the layers made from it: all vegetation, cropland, forest. Classes -> share of each cell -> patches -> smooth outlines."""
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import rasterio
import shapely
from rasterio.features import shapes, sieve
from rasterio.transform import from_origin
from shapely.geometry import MultiPolygon, Polygon

from tiler.core import cover_catalog, fetch
from tiler.core.dem_sources import dem_layers
from tiler.core.nodes.base import In, Node, Out
from tiler.core.nodes.datasets import area, areas_of, checked, read_plan, tiles_of
from tiler.core.polygons import _pieces, buffer_parts, join_touching, read_area, shrink_parts, smooth_ring
from tiler.core.prep_tools import (_profile, _read_cover, _windows, info, listed, parts_gdf, polys_only, raster_files, replace_file, stage_signature,
                                   step, unpack, warn)
from tiler.core.print_sizes import size_setting
from tiler.core.settings import Setting, slot_setting
from tiler.core.sources import shared_folder

COVER_VERSION = "cover-v1"         # of the share-of-cell raster


# ---------------------------------------------------------------- the data
def find(C, masks, border, cell, which, year, crops_apart, label="Land Cover Data"):
    """The plan (see cover_catalog.plan) for the land in these mask files. cell: the DEM's (m); crops_apart: cropland is a layer of its own."""
    info(f"{label}: {which}, {'the most recent year' if year == cover_catalog.LATEST else year}")
    points = area(C, masks, border, cell, label)
    return checked(cover_catalog.plan(points, which, crops_apart, info, year=year, cell_m=cell), f"{label}: no land cover found for this map")


def tell_found(found):
    size = sum(t["size"] or 0 for t in found["tiles"])
    info(f"  {found['sources'][0]['label']}: {len(found['tiles']):,} files, {fetch.size_text(size)}; classes "
         + "; ".join(f"{role} {', '.join(map(str, c))}" for role, c in found["roles"].items()))


def fine_sources(which, cell):
    """For a signature: the regional sources that are considered, None if they aren't."""
    return [*cover_catalog.FINE, "ccap_canopy"] if which == "automatic" and cover_catalog.fine_wanted(cell) else None


OWN = "own "                       # classes_from: numbers of the user's own, for the source named after it


def suggested(found, role, join_crops=False):
    """(source, classes, name) a plan has for a role; a finer source for that role alone (forest: C-CAP canopy) goes first. join_crops: cropland
    counts as vegetation. name: what classes_from says of a layer filled in from it."""
    if finer := found.get(role):
        return finer["source"], finer["classes"], finer["source"]["name"]
    roles, source = found["roles"], found["sources"][0]
    if join_crops:
        return source, sorted(roles[role] + roles["crops"]), source["name"] + " with cropland"
    return source, roles[role], source["name"]


def picked(found, role, classes, join_crops=False, classes_from=""):
    """(the source of a plan a layer reads, its classes). classes: the layer's list, taken as it is: [] = nothing counts. Only where there is no
    list yet (None), or one filled in from another source (classes_from), whose numbers mean something else here: the plan's own."""
    source, theirs, name = suggested(found, role, join_crops)
    if classes is None or classes_from and not classes_from.startswith(OWN) and classes_from != name:
        return source, theirs
    return (source if classes_from.removeprefix(OWN) == name else found["sources"][0]), classes


def fill_classes(graph):
    """Write the classes of the data's provider into the layers that have no list yet, or one filled in from another source; a list of the user's
    own stays, an empty one, too. The ids of the layers that changed; the graph isn't saved."""
    changed = []
    for i in graph.ids:
        kind = graph.kind(i)
        if not isinstance(kind, CoverLayer):
            continue
        raw = graph.raw(i)
        note = raw.get("classes_from", "")
        if "classes" in raw and (not note or note.startswith(OWN)) or not (found := kind.plan(graph, i)):
            continue
        classes, name = (None, "") if found.get("files") else suggested(found, kind.role, kind.joins_crops(graph, i))[1:]
        if raw.get("classes") is None and classes is None or "classes" in raw and note == name:
            continue
        graph.set(i, "classes", classes)
        graph.note(i, "classes_from", name)
        changed.append(i)
    return changed


def _years(ys):
    return f"{ys[0]}-{ys[-1]}" if len(ys) > 2 and ys == tuple(range(ys[0], ys[-1] + 1)) else ", ".join(map(str, ys))


class CoverData(Node):
    type, label, menu = "cover_data", "Land Cover Data", "Data Sources"
    about = "Finds and downloads land cover rasters for the map's land, or takes your own. Supplies the classes for vegetation, forest and cropland."
    inputs = (In("extents", "mask", many=True),)
    was = {"extents": "land"}
    outputs = (Out("data", "dataset.cover", "plan.json"),)
    needs_frame = True
    settings = (
        Setting("provider", "Provider", "choice", "Automatic: national source covering the whole map (Annual NLCD, NLCD Alaska, NRCan), else ESA WorldCover. "
                "Cells < 60 m: first a regional source covering the whole map, the coarsest with cells ≤ half the map's. Esri: only if picked",
                default="automatic", choices=cover_catalog.PROVIDERS),
        Setting("year", "Year", "choice", "latest = provider's most recent. " + "; ".join(f"{k}: {_years(y)}" for k, y in cover_catalog.YEARS.items()),
                default=cover_catalog.LATEST, choices=(cover_catalog.LATEST, *map(str, cover_catalog.ALL_YEARS))),
        Setting("files", "Own files", "rasters", "Classified rasters or tile folders, used instead of a search. Set Classes in the layers", default=[]),
    )

    def problems(self, ctx):
        s = ctx.s
        if s.provider != "automatic" and not s.files and cover_catalog.year_of(s.provider, s.year) is None:
            return [f"{s.provider} has no {s.year}: {_years(cover_catalog.YEARS[s.provider])}"]
        return []

    def params(self, ctx):
        return {} if ctx.s.files else {"catalogue": cover_catalog.VERSION, "fine": fine_sources(ctx.s.provider, ctx.frame.cell_m)}

    def sources(self, ctx):
        return [ctx.path(f) for f in ctx.s.files]

    def brings(self, ctx):
        found = read_plan(ctx.out("plan.json"))
        for s in found["sources"]:
            tiles_of(ctx, found, s)
        return [str(shared_folder(ctx.project) / s["folder"]) for s in found["sources"]]

    def preview(self, ctx):
        return [("tiles", ctx.out("plan.json"))]

    def areas(self, ctx):
        return areas_of(ctx, self.sources(ctx))

    def run(self, ctx):
        s = ctx.s
        if s.files:
            info(f"Land Cover Data: {len(s.files)} source(s) of your own")
            ctx.write_json("plan.json", {"files": s.files, "sources": [], "tiles": [], "warnings": [], "roles": {r: [] for r in cover_catalog.ROLES}})
            return
        found = find(ctx.C, ctx.inputs["extents"], ctx.frame.shape, ctx.frame.cell_m, s.provider, s.year, True)
        ctx.write_json("plan.json", found)
        tell_found(found)


# ---------------------------------------------------------------- a layer
def share(C, sources, classes, res, pad, border, path, force=False, names=("cell size", "Classes")):
    """Write `path`: the share (0..1) of every `res` m cell that is covered by the wanted classes. Reused when the sources, classes and grid are
    unchanged (it is the slow part), so the settings after it are quick to try. pad: room for the buffers (m), so the map edge leaves no trace
    inside it; names: of the two settings, for warnings. Returns (cover, transform)."""
    classes = sorted(set(classes))
    x0, y0, x1, y1 = border.bounds
    x0, y0 = math.floor((x0 - pad) / res) * res, math.floor((y0 - pad) / res) * res
    W, H = math.ceil((x1 + pad - x0) / res), math.ceil((y1 + pad - y0) / res)
    transform = from_origin(x0, y0 + H * res, res, res)
    sig = stage_signature("cover", COVER_VERSION, {"classes": classes, "grid": [x0, y0, W, H, res], "crs": C["CRS"].to_wkt()}, raster_files(C, sources))
    path = Path(path)
    if path.exists() and not force:
        try:
            with rasterio.open(path) as src:
                if src.tags().get("PREP_SIGNATURE") == sig:
                    info(f"  {path.name}: unchanged, used again")
                    return src.read(1), transform
        except rasterio.errors.RasterioIOError:
            pass                                              # damaged: made again
    # files, or tiles (a folder, a packed file) joined into one virtual raster
    layers = dem_layers(sources, border.bounds, C["RIO_CRS"], -1.0, info, lambda f: unpack(C, f), heights=False, listed=lambda folder: listed(C, folder))
    out = np.zeros((H, W), dtype=np.float32)
    found = set()
    windows = list(_windows(W, H, 1024))
    for layer in layers:                                      # tiles in several projections (UTM zones): one after the other, the higher share wins
        _read_cover(C, names[0], layer, res, classes, transform, windows, out, found, len(layers) > 1)
    absent = [c for c in classes if c not in found]
    if absent:
        warn(f"{names[1]}: {', '.join(map(str, absent))} not found in {', '.join(l.label for l in layers)} on this map")
    tmp = str(path) + ".part.tif"
    with rasterio.open(tmp, "w", **_profile(transform, W, H, None, C["RIO_CRS"])) as dst:
        dst.write(out, 1)
        dst.update_tags(PREP_SIGNATURE=sig)
    replace_file(tmp, path)
    return out, transform


def pad_of(s):
    """Room around the map for the buffers of `outlines` (m)."""
    return s.close_gaps_m + s.grow_m + 2 * float(s.res_m)


def outlines(C, cover, transform, masks, s, label, hint, edit=None):
    """Smooth outlines of where the cover is at least min_cover, on the land in `masks`. s: res_m, min_cover, min_patch_km2, close_gaps_m, grow_m,
    fill_holes_km2, smooth_passes, min_piece_km2; hint: what to check when there is none; edit: as in unmapped.make. Returns final, patches, filled,
    dropped, added, removed."""
    res = float(s.res_m)
    with step("Outlining the patches"):
        mask = (cover >= s.min_cover).astype(np.uint8)
        min_cells = int(round(s.min_patch_km2 * 1e6 / (res * res)))
        if min_cells > 1:                                     # patches smaller than this go, and so do gaps in the vegetation
            mask = sieve(mask, min_cells, connectivity=8)
        # traced along cell edges only (4): patches that touch at a corner stay apart here, which keeps every polygon valid
        patches = [shapely.geometry.shape(g) for g, _ in shapes(mask, mask=mask.astype(bool), transform=transform, connectivity=4)]
    if not patches:
        warn(f"no {label.lower()} on this map: check {hint}")
    with step("Closing gaps"):
        parts = shrink_parts(buffer_parts(patches, s.close_gaps_m), s.close_gaps_m)
        parts = buffer_parts(parts, s.grow_m) if s.grow_m else _pieces(shapely.union_all(parts)) if parts else []
    with step("Filling holes and smoothing"):
        min_hole, filled, smooth, passes = s.fill_holes_km2 * 1e6, [], [], int(s.smooth_passes)
        for p in parts:
            holes = []
            for r in p.interiors:
                h = Polygon(r)
                if h.area < min_hole:
                    filled.append(h)
                else:
                    holes.append(smooth_ring(r, passes))
            smooth.append(Polygon(smooth_ring(p.exterior, passes), holes))
        valid = [q for g in shapely.make_valid(np.asarray(smooth, dtype=object)) for q in _pieces(g)] if smooth else []
        veg = join_touching(valid) if valid else Polygon()
    added = removed = Polygon()
    with step("Clipping to the land mask" + (" and the unmapped land" if len(masks) > 1 else "")):
        land = read_area(masks, C["CRS"])
        veg, dropped, min_piece = polys_only(veg.intersection(land)), [], s.min_piece_km2 * 1e6
        if min_piece:                                         # too small to print, also after everything that could be joined up is
            parts = _pieces(veg)
            dropped, veg = [p for p in parts if p.area < min_piece], MultiPolygon([p for p in parts if p.area >= min_piece])
        if edit:
            edited, added, removed = edit(veg)
            if not (added.is_empty and removed.is_empty):     # the land mask still wins over anything drawn
                edited = polys_only(edited.intersection(land))
                added, removed, veg = polys_only(edited.difference(veg)), polys_only(veg.difference(edited)), edited
    return SimpleNamespace(final=[p for p in shapely.get_parts(veg) if not p.is_empty], patches=patches, filled=filled, dropped=dropped,
                           added=added, removed=removed)


def debug_layers(made, crs):
    return {"patches": parts_gdf(made.patches, crs), "filled_holes": parts_gdf(made.filled, crs), "dropped_small": parts_gdf(made.dropped, crs)}


def tell(made, s, note=""):
    info(f"  {sum(p.area for p in made.patches) / 1e6:,.0f} km2 of patches -> {len(made.final):,} polygons, {sum(p.area for p in made.final) / 1e6:,.0f} km2"
         + (f"; filled {len(made.filled):,} holes < {s.fill_holes_km2:g} km2" if made.filled else "")
         + (f"; dropped {len(made.dropped):,} pieces < {s.min_piece_km2:g} km2" if made.dropped else "") + note)


def layer_settings(filament):
    """What every layer has: the filament slot it is painted with."""
    return (slot_setting("filament", "Filament", "Slot it is painted with", filament),)


class CoverLayer(Node):
    """One layer from land cover; role: its classes in the data's plan."""
    menu, role = "Layers", ""
    needs_frame = True
    inputs = (In("data", "dataset.cover"), In("extents", "mask", many=True))
    was = {"extents": "land"}
    others = ("debug.gpkg", "cover.tif")
    for_others = ("filament", "classes")                    # the classes are in params()
    notes = ("classes_from",)                               # the source its classes were filled in from; none: they are the user's own

    @staticmethod
    def options(role, filament, passes):
        def size(key, *text):
            return size_setting(role, key, *text)
        return (*layer_settings(filament),
                Setting("classes", "Classes", "classes", "Comma-separated; empty = nothing counts. Filled in from the data's provider", default=None),
                size("res_mm", "Cell size", "Land cover averaged to this", ""),
                Setting("min_cover", "Min. cell cover", "number", "Fraction, 0.5 = half", default=0.5, maximum=1, minimum=0.001),
                size("min_patch_mm2", "Min. patch", "Smaller patches and gaps dropped", "keep all"),
                size("close_gaps_mm", "Close gaps", "Gaps ≤ 2× this"),
                size("grow_mm", "Grow", "Outlines then grown by this"),
                size("fill_holes_mm2", "Fill holes below", "Smaller holes filled"),
                size("min_piece_mm2", "Min. piece", "Final pass; smaller pieces dropped (unprintable)", "keep all"),
                Setting("smooth_passes", "Smoothing passes", "whole", "Chaikin passes; each doubles the vertices", "", "none", passes, 5))

    def problems(self, ctx):
        s, out = ctx.s, []
        if s.res_mm == 0:
            out.append("Cell size must be above 0")
        if not all(isinstance(c, int) for c in s.classes or ()):
            out.append("Classes must be whole numbers")
        return out

    @staticmethod
    def joins_crops(graph, node_id):
        """Whether cropland counts as this layer's."""
        return False

    @staticmethod
    def plan(graph, node_id):
        """The plan of the data it is connected to; None if there is none yet."""
        source = graph.source_of(node_id, "data")
        try:
            return read_plan(graph.ctx(node_id).inputs["data"]) if source else None
        except (OSError, ValueError):
            return None

    def before_set(self, graph, node_id, key, value):
        """New classes are the user's own, unless they are what the data suggests. Those that change a list for a finer source stay for that one."""
        if key != "classes":
            return
        raw, note = graph.raw(node_id), ""
        found = self.plan(graph, node_id) if value is not None else None
        if found and not found.get("files"):
            source, theirs, name = suggested(found, self.role, self.joins_crops(graph, node_id))
            if value and sorted(value) == sorted(theirs):
                note = name
            elif source is not found["sources"][0] and source != found["sources"][0] and ("classes" not in raw or raw.get("classes_from")):
                note = OWN + name
        graph.note(node_id, "classes_from", note)

    def picked(self, ctx):
        """(raster sources, classes) of the data it is connected to."""
        found, note = read_plan(ctx.inputs["data"]), ctx.graph.raw(ctx.id).get("classes_from", "") if ctx.graph else ""
        if files := found.get("files"):
            if ctx.s.classes is None or note and not note.startswith(OWN):
                raise SystemExit("own land cover files say nothing about their classes: set Classes")
            return [ctx.path(f) for f in files], ctx.s.classes
        source, classes = picked(found, self.role, ctx.s.classes, self.joins_crops(ctx.graph, ctx.id), note)
        tiles_of(ctx, found, source)
        return [str(shared_folder(ctx.project) / source["folder"])], classes

    def sources(self, ctx):
        return self.picked(ctx)[0]

    def params(self, ctx):
        return {"classes": sorted(set(self.picked(ctx)[1])), "ground": self.ground(ctx)}

    def run(self, ctx):
        s = self.sized(ctx)
        files, classes = self.picked(ctx)
        info(f"{self.label} from {' and '.join(Path(f).name for f in files)}: classes {', '.join(map(str, sorted(set(classes)))) or 'none'}, {s.res_m:g} m cells")
        info(self.size_note(ctx))
        out = self.outputs[0].file
        # no classes: nothing counts, or a provider without this role (no cropland in a city's land cover)
        cover, transform = share(ctx.C, files, classes, float(s.res_m), pad_of(s), ctx.frame.shape, ctx.out("cover.tif"))
        made = outlines(ctx.C, cover, transform, ctx.inputs["extents"], s, self.label, "Classes")
        ctx.write_polygons(out, made.final)
        ctx.write_debug("debug.gpkg", debug_layers(made, ctx.crs))
        tell(made, s)


class AllVegetation(CoverLayer):
    type, label, role = "all_vegetation", "All Vegetation", "all_veg"
    purpose = "other vegetation"
    about = "Vegetation as smoothed patches. Without a Cropland node on the same data, cropland counts as vegetation."
    outputs = (Out("layer", "layer", "all_vegetation.gpkg"),)
    settings = CoverLayer.options("all_veg", 3, 2)

    @staticmethod
    def joins_crops(graph, node_id):
        source = graph and graph.source_of(node_id, "data")
        return not source or not any(getattr(graph.kind(i), "role", "") == "crops" and graph.source_of(i, "data") == source for i in graph.fed_by(source))


class Cropland(CoverLayer):
    type, label, role = "cropland", "Cropland", "crops"
    purpose = "cropland"
    about = "Cropland as smoothed patches. Goes below vegetation: natural patches lie among the fields."
    outputs = (Out("layer", "layer", "cropland.gpkg"),)
    settings = CoverLayer.options("crops", 6, 2)


class Forest(CoverLayer):
    type, label, role = "forest", "Forest", "forest"
    purpose = "forest"
    about = "Forest as smoothed patches. Goes above all vegetation."
    outputs = (Out("layer", "layer", "forest.gpkg"),)
    settings = CoverLayer.options("forest", 2, 3)
