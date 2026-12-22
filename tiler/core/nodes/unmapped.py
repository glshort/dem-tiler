"""Unmapped land: neighbouring land within the border that isn't the map's own, printed in one plain colour."""
import os
from types import SimpleNamespace

import geopandas as gpd
import shapely
from shapely.geometry import Polygon

from tiler.core.coast import ease_coast
from tiler.core.nodes.base import In, Node, Out
from tiler.core.prep_tools import as_list, info, open_path, parts_gdf, polys_only, read_union, step, warn
from tiler.core.settings import Setting


def file_names(paths):
    return " and ".join(os.path.basename(p) for p in paths)


def km2(geoms):
    return sum(p.area for p in geoms) / 1e6


def make(C, files, layer, where, land_path, border, s, hint, edit=None):
    """files: polygons of the neighbouring land; where: one filter, or one per file; s: min_island_km2, ease_ratio, ease_max_m; hint: what to check when
    there is none; edit: geometry -> (it with hand edits, added, removed). Returns final, gaps, overlap, dropped, joins, features, added, removed."""
    crs = C["CRS"]
    with step("Reading and dissolving the neighbouring land"):
        near, features = read_union([open_path(C, p) for p in files], crs, layer, where, touching=border, cut=True)
        near = polys_only(near.intersection(border))
    if near.is_empty:
        warn(f"no neighbouring land inside the outermost border: check {hint}")
    with step("Fitting it to the land mask"):
        land = polys_only(gpd.read_file(land_path).to_crs(crs).geometry.union_all().intersection(border))
        # islands are judged before the land mask is cut out, so pieces of mainland cut off along the shared border stay
        min_island = s.min_island_km2 * 1e6
        parts = [p for p in shapely.get_parts(near) if not p.is_empty]
        kept = [p for p in parts if p.area >= min_island]
        dropped = [p for p in parts if p.area < min_island]
        near = shapely.union_all(kept)
        overlap = polys_only(near.intersection(land))         # the two sources draw the shared border differently: the land mask wins
        near = polys_only(near.difference(land))
        # gaps along the shared border: areas in neither mask, closed in by land all around and touching both. Water that is open
        # to the sea (a fjord on the border) is never one of them, however narrow.
        free = shapely.get_parts(polys_only(border.difference(shapely.union_all([land, near]))))
        edge = border.boundary
        for g in (land, near, edge):
            shapely.prepare(g)
        tol = 0.01                                            # metres: shared edges don't match to the last digit
        gaps = [p for p in free if shapely.dwithin(land, p, tol) and shapely.dwithin(near, p, tol) and not shapely.dwithin(edge, p, tol)]
        near = polys_only(shapely.union_all([near, *gaps]))
    added = removed = Polygon()
    with step("Easing its coast into the mapped coast"):
        near, joins = ease_coast(near, land, border, s.ease_ratio, s.ease_max_m)
        near = polys_only(near)
        if edit:
            edited, added, removed = edit(near)
            if not (added.is_empty and removed.is_empty):     # the land mask and the outermost border still win over anything drawn
                edited = polys_only(edited.intersection(border).difference(land))
                added, removed, near = polys_only(edited.difference(near)), polys_only(near.difference(edited)), edited
    return SimpleNamespace(final=[p for p in shapely.get_parts(near) if not p.is_empty], gaps=gaps, overlap=overlap, dropped=dropped, joins=joins,
                           features=features, added=added, removed=removed)


def debug_layers(made, crs):
    done = [r for r in made.joins if r["how"] != "skipped"]
    return {"filled_gaps": parts_gdf(made.gaps, crs), "overlap_removed": parts_gdf(shapely.get_parts(made.overlap), crs),
            "dropped_islands": parts_gdf(made.dropped, crs),
            "coast_eased": parts_gdf([r["shape"] for r in done], crs, change=[r["how"] for r in done], step_m=[r["step_m"] for r in done]),
            "coast_steps": gpd.GeoDataFrame({k: [r[k] for r in made.joins] for k in ("how", "step_m", "why")}, geometry=[r["point"] for r in made.joins], crs=crs)}


def tell(made, s, note=""):
    info(f"  {made.features:,} source features -> {len(made.final):,} polygons, {km2(made.final):,.0f} km2; removed {made.overlap.area / 1e6:,.1f} km2 of overlap "
         f"with the land mask, filled {len(made.gaps):,} gaps along the shared border ({km2(made.gaps):,.1f} km2)"
         + (f", dropped {len(made.dropped):,} islands < {s.min_island_km2:g} km2 ({km2(made.dropped):,.1f} km2)" if made.dropped else "") + note)
    for r in made.joins:
        if r["how"] != "skipped":
            info(f"  coast step of {r['step_m']:,.0f} m at {r['point'].x:.0f}, {r['point'].y:.0f}: "
                 f"{'added' if r['how'] == 'add' else 'trimmed'} {r['shape'].area / 1e6:,.3f} km2 of unmapped land to ease it into the mapped coast")
    for where, why in {(round(r["point"].x), round(r["point"].y)): r["why"] for r in made.joins if r["how"] == "skipped"}.items():
        info(f"  possible coast step at {where[0]}, {where[1]} left alone: {why}")


class UnmappedLand(Node):
    type, label, menu = "unmapped_land", "Unmapped Land Mask", "Map"
    purpose = "neighbouring land"
    about = "Neighbouring land inside the outermost border: what lies around the region, or your own source. Connect it to a layer to draw that layer there."
    inputs = (In("mapped_land", "mask"),)
    was = {"mapped_land": "land"}
    outputs = (Out("mask", "mask", "unmapped_land.gpkg"),)
    others = ("unmapped_land_debug.gpkg",)
    needs_frame = True
    settings = (
        Setting("source", "Own source", "vectors", "Neighbouring land; files are merged. Empty = the states and countries around the region", default=""),
        Setting("layer", "Layer", "layers", "Of your own source. Comma-separated; empty = first layer", default=""),
        Setting("where", "Filter", "filters", "Of your own source. SQL WHERE: one for all files, or one per file separated by ; (empty = all)", default=""),
        Setting("min_island_km2", "Min. island", "number", "Smaller dropped", "km²", "keep all", 3.0),
        Setting("ease_ratio", "Coast step easing", "number", "Where coasts don't meet at the border, unmapped coast is bent to the mapped one over this "
                "multiple of the step (≥ 2)", "× step", "off", 10.0),
        Setting("ease_max_m", "Max. step eased", "number", "Larger steps reported, not eased", "m", default=1000.0),
    )

    def around(self, ctx):
        """The land around the region of the map's border, as its Region node knows it: [(file, filter, entry)]; None = not known yet."""
        graph = ctx.graph
        border = next(iter(graph.frames()), None) if graph else None
        region = border and graph.source_of(border, "outline")
        if not region:
            return None                                       # said at the border
        node = graph.kind(region)
        return node.around(graph.ctx(region)) if hasattr(node, "around") else []

    def problems(self, ctx):
        s, files = ctx.s, as_list(ctx.s.source)
        out = []
        if not files:
            if self.around(ctx) == []:
                out.append("no own source, and none known for the region")
            if s.where or s.layer:
                out.append("Layer and Filter need an own source")
        elif isinstance(s.where, list) and len(s.where) != len(files):
            out.append(f"{len(s.where)} filters for {len(files)} files: one for all, or one per file")
        if 0 < s.ease_ratio < 2:
            out.append("Coast step easing must be 0 (off), or 2 or more")
        return out

    def sources(self, ctx):
        return [ctx.path(f) for f in as_list(ctx.s.source)] or [path for path, _, _ in self.around(ctx) or []]

    def params(self, ctx):
        return {} if as_list(ctx.s.source) else {"filters": [where for _, where, _ in self.around(ctx) or []]}

    def listing(self, ctx):
        return "" if as_list(ctx.s.source) else "\n\n".join(entry for _, _, entry in self.around(ctx) or [] if entry)

    def run(self, ctx):
        s, files = ctx.s, self.sources(ctx)
        info(f"Unmapped land from {file_names(files)}")
        picked = bool(ctx.graph and ctx.graph.sizer())     # a box, not a border around the land
        where, hint = s.where or None, "Own source and Filter, and " + ("the box of the Frame Picker" if picked else "the border's Coast margin")
        if not as_list(s.source):
            where, hint = [w for _, w, _ in self.around(ctx)], ("the box of the Frame Picker (within the region there is none)" if picked
                                                                  else "the border's Coast margin (0 = the map ends at its own land)")
        made = make(ctx.C, files, s.layer or None, where, ctx.inputs["mapped_land"], ctx.frame.shape, s, hint)
        made.final = ctx.frame.cut(made.final)
        ctx.write_polygons("unmapped_land.gpkg", made.final)
        ctx.write_debug("unmapped_land_debug.gpkg", debug_layers(made, ctx.crs))
        tell(made, s)
        if not made.final and not made.overlap.is_empty:      # nothing at all: said by make()
            warn(f"no neighbouring land left besides the map's own: check {hint}")
