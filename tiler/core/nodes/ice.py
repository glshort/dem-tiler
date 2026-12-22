"""Glacier Data, and the layer made from it: polygons (or a raster) of ice, as they are but for those too small to print."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import shapely
from shapely.geometry import MultiPolygon, Polygon

from tiler.core import glacier_catalog, print_sizes
from tiler.core.nodes.base import In, Node, Out
from tiler.core.nodes.cover import layer_settings
from tiler.core.nodes.datasets import area, areas_of, read_plan, tell_sources, tiles_of
from tiler.core.nodes.unmapped import file_names
from tiler.core.polygons import buffer_parts, close_parts, read_area
from tiler.core.prep_tools import as_list, filled_in, info, is_raster, parts_gdf, polys_only, read_sources, step, warn
from tiler.core.print_sizes import size_setting
from tiler.core.settings import Setting
from tiler.core.sources import shared_folder


def gap_m(nozzle_mm, scale):
    """Glaciers closer together than this count as one for the smallest size: the thinnest line that prints, on the ground."""
    return print_sizes.THIN_PER_NOZZLE * nozzle_mm * scale / 1000.0


def groups(parts, min_area, gap):
    """Which glaciers to keep: those in a group of at least min_area (m2), a group being glaciers less than `gap` (m) apart. Too small one by
    one, a field of small cirque glaciers still shows as a whole. Their outlines stay as they are: nothing is joined."""
    groups = np.asarray(buffer_parts(parts, gap / 2, quad_segs=2), dtype=object)
    inside, group = shapely.STRtree(groups).query(shapely.point_on_surface(np.asarray(parts, dtype=object)), predicate="within")
    of = np.full(len(parts), -1)
    of[inside] = group
    area = np.bincount(of[of >= 0], weights=shapely.area(np.asarray(parts, dtype=object))[of >= 0], minlength=len(groups))
    return np.array([o < 0 or area[o] >= min_area for o in of])                     # one not found (never seen): kept


def make(C, files, values, layer, masks, border, cell, s, gap, hint, edit=None):
    """files: polygons, or rasters whose `values` are ice, traced on `cell` m; s: close_gaps_m, min_area_km2; gap: see gap_m; hint, edit: as in
    unmapped.make. Returns final, off_land, dropped, features, added, removed."""
    with step("Reading and dissolving the glaciers"):
        ice, features = read_sources(C, files, values, cell, border.bounds, layer=layer, touching=border, in_blocks=True)
    parts = [p for p in shapely.get_parts(ice) if not p.is_empty]
    if not parts:
        warn(f"no glaciers on this map: check {hint}")
    if s.close_gaps_m and parts:
        with step("Closing gaps"):
            parts = close_parts(parts, s.close_gaps_m)
    min_area = s.min_area_km2 * 1e6                           # judged before clipping: a glacier cut by the coast is still a big glacier
    big = groups(parts, min_area, gap) if min_area and parts else np.ones(len(parts), bool)
    kept, dropped = [p for p, b in zip(parts, big) if b], [p for p, b in zip(parts, big) if not b]
    added = removed = Polygon()
    with step("Clipping to the land mask" + (" and the unmapped land" if len(masks) > 1 else "")):
        land = read_area(masks, C["CRS"])
        whole = MultiPolygon(kept)                            # pieces of a union: they don't overlap
        ice = polys_only(whole.intersection(land))
        off_land = polys_only(whole.difference(land))
        if edit:
            edited, added, removed = edit(ice)
            if not (added.is_empty and removed.is_empty):     # the land mask still wins over anything drawn
                edited = polys_only(edited.intersection(land))
                added, removed, ice = polys_only(edited.difference(ice)), polys_only(ice.difference(edited)), edited
    return SimpleNamespace(final=[p for p in shapely.get_parts(ice) if not p.is_empty], off_land=off_land, dropped=dropped, features=features,
                           added=added, removed=removed)


def debug_layers(made, crs):
    return {"off_land": parts_gdf(shapely.get_parts(made.off_land), crs), "dropped_small": parts_gdf(made.dropped, crs)}


def tell(made, s, gap, note=""):
    info(f"  {made.features:,} glaciers -> {len(made.final):,} polygons, {sum(p.area for p in made.final) / 1e6:,.0f} km2; "
         f"left out {made.off_land.area / 1e6:,.1f} km2 outside the land mask"
         + (f"; dropped {len(made.dropped):,} smaller than {s.min_area_km2:g} km2 together with the glaciers less than {gap:,.0f} m from them "
            f"({sum(p.area for p in made.dropped) / 1e6:,.1f} km2)" if made.dropped else "") + note)


class GlacierData(Node):
    type, label, menu = "glacier_data", "Glacier Data", "Data Sources"
    about = "Finds and downloads glacier outlines for the map's land. A map without glaciers gets none."
    inputs = (In("extents", "mask", many=True),)
    outputs = (Out("data", "dataset.glaciers", "plan.json"),)
    needs_frame = True
    settings = (
        Setting("provider", "Provider", "choice", "Automatic: Alaska's own outlines there; in Greenland GIMP 2020 (Earthdata login), else land cover; "
                "the American West inventory if already in Sources; else RGI 6.0. " + "; ".join(f"{k}: {v}" for k, v in glacier_catalog.ABOUT.items()),
                default="automatic", choices=glacier_catalog.PROVIDERS),
        Setting("year", "Year", "choice", "latest = provider's most recent. alaska: every second year, 1986-2020; gimp: 2020; land_cover: its provider's; others: latest only",
                default=glacier_catalog.LATEST, choices=(glacier_catalog.LATEST, *map(str, glacier_catalog.ALL_YEARS))),
        Setting("debris", "Debris-covered ice", "toggle", "alaska only. Off = only ice without rock debris on it", default=True),
    )

    def problems(self, ctx):
        why = glacier_catalog.year_problem(ctx.s.provider, ctx.s.year)
        return [why] if why else []

    def params(self, ctx):
        return {"catalogue": glacier_catalog.VERSION}

    def brings(self, ctx):
        root = shared_folder(ctx.project)
        return [str(root / t["path"]) for t in read_plan(ctx.out("plan.json"))["tiles"]]

    def preview(self, ctx):
        return [("tiles", ctx.out("plan.json"))]

    def areas(self, ctx):
        return areas_of(ctx)

    def run(self, ctx):
        info(f"Glacier Data: {ctx.s.provider}, {'the most recent year' if ctx.s.year == glacier_catalog.LATEST else ctx.s.year}")
        points = area(ctx.C, ctx.inputs["extents"], ctx.frame.shape, ctx.frame.cell_m, "Glacier Data")
        root = shared_folder(ctx.project)
        found = glacier_catalog.plan(points, ctx.s.provider, info, mask_cell=ctx.frame.mask_cell, have=lambda p: (root / p).is_file(),
                                     year=ctx.s.year, debris=ctx.s.debris)
        for text in found["warnings"]:
            warn(f"  {text}")
        ctx.write_json("plan.json", found)
        tell_sources(found)


class Glaciers(Node):
    type, label, menu = "glaciers", "Glaciers", "Layers"
    purpose = "glaciers"
    about = "Glacier outlines as in the source. Small ones are judged together with those next to them."
    inputs = (In("data", "dataset.glaciers", required=False), In("extents", "mask", many=True))
    was = {"extents": "land"}
    read_in_params = ("data",)         # there only with Glacier Data: a layer from a Source of its own keeps its signature
    outputs = (Out("layer", "layer", "glaciers.gpkg"),)
    others = ("debug.gpkg",)
    needs_frame = True
    for_others = ("filament",)
    settings = (
        *layer_settings(5),
        Setting("source", "Source", "masks", "Own files, instead of Glacier Data. Polygons, or raster / tile folder with Raster values. Merged", default=""),
        Setting("layer", "Layer", "layers", "Own files only. Comma-separated; empty = first layer", default=""),
        Setting("values", "Raster values", "classes", "Raster sources only: values meaning ice", default=[]),
        Setting("cells", "Cell sizes", "classes", "Rasters with {cell} in the path: available sizes (m)", default=[]),
        size_setting("ice", "min_area_mm2", "Min. glacier", "Smaller dropped, judged with those less than the thinnest line apart", "keep all"),
        size_setting("ice", "close_gaps_mm", "Close gaps", "Gaps ≤ 2× this. 0 keeps thin ridges of rock"),
    )

    def problems(self, ctx):
        files = as_list(ctx.s.source)
        if "data" in ctx.inputs:
            return ["both input data and Source are set: disconnect one or clear the other"] if files else []
        if not files:
            return ["input data is not connected, and no Source is set: one of them is needed"]
        return ["the source is a raster: set the Raster values that are ice, e.g. 1"] if not ctx.s.values and any(map(is_raster, self._files(ctx, None))) else []

    def _files(self, ctx, cell):
        return [filled_in(ctx.path(f), ctx.s.cells, cell, "the glacier source") for f in as_list(ctx.s.source)]

    def _picked(self, ctx):
        """(files or folders of tiles, their layer, raster values) of the data it is connected to, or of its own source."""
        if "data" not in ctx.inputs:
            return self._files(ctx, ctx.frame.mask_cell), ctx.s.layer or None, sorted(set(ctx.s.values)) or None
        found = read_plan(ctx.inputs["data"])
        if not found["tiles"]:
            return [], None, None
        source = found["sources"][0]
        files = tiles_of(ctx, found, source)
        if found["values"]:
            return [str(shared_folder(ctx.project) / source["folder"])], None, found["values"]
        return [f for f in files if Path(f).suffix.lower() in (".zip", ".shp")], None, None        # of a shapefile in parts: the one to open

    def sources(self, ctx):
        return self._picked(ctx)[0]

    def _gap(self, ctx):
        return gap_m(ctx.frame.page.nozzle_mm, ctx.frame.scale)

    def params(self, ctx):
        return {"ground": self.ground(ctx), "gap_m": round(self._gap(ctx), 3), **({"data": read_plan(ctx.inputs["data"])} if "data" in ctx.inputs else {})}

    def run(self, ctx):
        s, (files, layer, values), gap = self.sized(ctx), self._picked(ctx), self._gap(ctx)
        if not files:
            info("Glaciers: none on this map, an empty layer")
            ctx.write_polygons("glaciers.gpkg", [])
            ctx.write_debug("debug.gpkg", {k: parts_gdf([], ctx.crs) for k in ("off_land", "dropped_small")})
            return
        info(f"Glaciers from {file_names(files)}")
        info(self.size_note(ctx))
        made = make(ctx.C, files, values, layer, ctx.inputs["extents"], ctx.frame.shape, ctx.frame.mask_cell, s, gap, "Source" if s.source else "Glacier Data")
        ctx.write_polygons("glaciers.gpkg", made.final)
        ctx.write_debug("debug.gpkg", debug_layers(made, ctx.crs))
        tell(made, s, gap)
