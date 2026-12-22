"""Region: which land the map is of, and the map's projection. A region from a template (US states), or land of your own."""
import json
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import shapely

from tiler.core import us_states
from tiler.core.common import crs_label, parse_crs
from tiler.core.nodes.base import Node, Out
from tiler.core.prep_tools import (FIRST_LOOK, RASTER_CELLS_ACROSS, filled_in, info, is_raster, open_path, polys_only, raster_box,
                                   read_raster_union, read_sources)
from tiler.core.settings import Setting
from tiler.core.sources import shared_folder

FILE, US_STATES = "file", "us_states"
SHARED = "shared:"                 # in outline.json: a path below the shared sources folder
BAD_BOX = "Only within must be west, south, east, north in degrees"


@dataclass
class Outline:
    """Land polygons, not clipped: the files they are in and how to read them."""
    files: list                    # {cell} in one: a raster in several cell sizes
    layer: object = None
    where: str = None              # SQL filter on the attributes
    box: list = None               # only the land within [west, south, east, north] (degrees)
    values: list = None            # rasters: the cell values that are land
    cells: list = None             # the sizes {cell} stands for (m)
    neighbours: str = None         # land around it that isn't the map's
    neighbours_where: str = None

    def at(self, want):
        """The files, for a cell of `want` m (None = the coarsest there is)."""
        return [filled_in(f, self.cells, want, "the land source") for f in self.files]

    @property
    def raster(self):
        return is_raster(self.at(None)[0])

    @property
    def name(self):
        return Path(self.at(None)[0]).name

    def checked_values(self):
        if not self.raster:
            return None
        if not isinstance(self.values, list) or not self.values or not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in self.values):
            raise SystemExit("the land source is a raster: set the cell values that are land, e.g. [1]")
        return sorted(set(self.values))

    def read(self, C, cell, bounds):
        """(all of its land, number of features), in the map's projection C["CRS"]."""
        land, n = read_sources(C, self.at(cell), self.checked_values(), cell, bounds, None if self.raster else self.where or None, layer=self.layer or None)
        return self.cut(land, C["CRS"]), n

    def cut(self, land, crs):
        """The land cut to `box`, if set (west below -180 or east above 180 across the date line): far-off parts of a country (French Guiana, the
        Canaries) left out, or one part picked out of a bigger feature (Guadeloupe out of France)."""
        if not self.box:
            return land
        if len(self.box) != 4 or not self.box[0] < self.box[2] or not self.box[1] < self.box[3]:
            raise SystemExit(BAD_BOX)
        ring = shapely.segmentize(shapely.box(*self.box), 0.1)               # edges follow the curves they become in the map's projection
        cut = gpd.GeoSeries([ring], crs=4326).to_crs(crs).iloc[0]
        return polys_only(shapely.intersection(land, shapely.make_valid(cut)))

    @classmethod
    def load(cls, ctx, name="outline"):
        """(Outline, projection as text) of an input."""
        found = ctx.json(name)
        return cls.made(ctx, found), found["crs"]

    @classmethod
    def made(cls, ctx, found):
        """From what an outline.json holds."""
        found = {k: v for k, v in found.items() if k != "crs"}

        def path(p):
            return str(shared_folder(ctx.project) / p[len(SHARED):]) if p.startswith(SHARED) else ctx.path(p)
        found["files"] = [path(p) for p in found["files"]]
        found["neighbours"] = found["neighbours"] and path(found["neighbours"])
        return cls(**found)


class Region(Node):
    type, label, menu = "region", "Print Region", "Map"
    purpose = "land and coastline"
    about = "Land the map is of, and its projection."
    outputs = (Out("outline", "outline", "outline.json"),)
    settings = (
        Setting("template", "Template", "choice", "US states, or a land source of your own", default=FILE, choices=(FILE, US_STATES),
                texts=("Own land source", "US states")),
        Setting("places", "Places", "places", "One or more", default=[], only=("template", US_STATES)),
        Setting("crs", "Projection", "crs", "Projected CRS in metres: EPSG code or PROJ string; empty = from template", default=""),
        Setting("source", "Source", "mask", "Polygons (coastline, or the area if landlocked), or raster / tile folder with Raster values", default="",
                only=("template", FILE)),
        Setting("layer", "Layer", "layers", "Comma-separated; empty = first layer", default="",
                only=("template", FILE)),
        Setting("where", "Filter", "text", "SQL WHERE, e.g. STUSPS = 'IA'; empty = all", default="",
                only=("template", FILE)),
        Setting("values", "Raster values", "classes", "Raster sources only: values meaning land", default=[],
                only=("template", FILE)),
        Setting("cells", "Cell sizes", "classes", "Rasters with {cell} in the path: available sizes (m)", default=[],
                only=("template", FILE)),
        Setting("box", "Only within", "classes", "West, south, east, north in degrees; empty = all", default=[],
                only=("template", FILE)),
        Setting("neighbours", "Neighbours", "vector", "Neighbouring land, for Unmapped Land Mask and to keep the border's sea strip off it. Optional", default="",
                only=("template", FILE)),
        Setting("neighbours_where", "Neighbours filter", "text", "SQL WHERE excluding the map's own country; empty = all", default="",
                only=("template", FILE)),
    )

    def states(self, ctx):
        """State codes, by name."""
        names = us_states.names()
        return sorted((p.removeprefix("US-") for p in ctx.s.places), key=lambda c: names.get(c, c))

    def problems(self, ctx):
        s, out = ctx.s, []
        if s.template == US_STATES:
            unknown = [p for p in s.places if not p.startswith("US-") or p[3:] not in us_states.names()]
            if not s.places:
                out.append("no state picked yet")
            elif unknown:
                out.append(f"not a US state: {', '.join(unknown)}")
        else:
            if not s.source:
                out.append("no land source set yet")
            if not s.crs:
                out.append("no projection picked yet")
            if s.source and "{cell}" in s.source and not s.cells:
                out.append("the source has {cell} in it: set the Cell sizes it comes in, e.g. 90, 30, 15")
            elif s.source and is_raster(filled_in(ctx.path(s.source), s.cells, None)):
                if not s.values:
                    out.append("the source is a raster: set the Raster values that are land, e.g. 1")
                elif s.where:
                    out.append("the source is a raster: Filter is for attributes of polygons")
            b = s.box
            if b and (len(b) != 4 or not b[0] < b[2] or not b[1] < b[3]):
                out.append(BAD_BOX)
        if s.crs:
            try:
                parse_crs(s.crs)
            except SystemExit as e:
                out.append(str(e).removeprefix("config: "))
        return out

    def found(self, ctx):
        """What outline.json holds; paths as in the settings, or below the shared folder."""
        s = ctx.s
        if s.template == US_STATES:
            states = self.states(ctx)
            alone = us_states.alaska_alone(states)
            codes = ", ".join(f"'{c}'" for c in states)
            return {"crs": s.crs or us_states.projection(states), "files": [SHARED + (us_states.DNR if alone else us_states.OUTLINES)],
                    "layer": None, "where": None if alone else f"STUSPS IN ({codes})", "box": None, "values": None, "cells": None,
                    "neighbours": SHARED + us_states.COUNTRIES, "neighbours_where": "ADM0_A3 <> 'USA'"}
        return {"crs": s.crs, "files": [s.source], "layer": s.layer or None, "where": s.where or None, "box": s.box or None, "values": s.values or None,
                "cells": s.cells or None, "neighbours": s.neighbours or None, "neighbours_where": s.neighbours_where or None}

    def params(self, ctx):
        return {"found": self.found(ctx)}                  # a template's recipe may change without a new version

    def sources(self, ctx):
        found, root = self.found(ctx), shared_folder(ctx.project)
        paths = [str(root / f[len(SHARED):]) if f.startswith(SHARED) else ctx.path(f) for f in found["files"]]
        return [filled_in(p, found["cells"], None, "the land source") for p in paths]

    def listing(self, ctx):
        if ctx.s.template != US_STATES or self.problems(ctx):
            return ""
        return us_states.DNR_ENTRY if us_states.alaska_alone(self.states(ctx)) else us_states.OUTLINES_ENTRY

    def neighbours_listing(self, ctx):
        """For the Border node, which reads the neighbours only for a strip of sea."""
        return us_states.COUNTRIES_ENTRY if ctx.s.template == US_STATES else ""

    def around(self, ctx):
        """[(file, filter, its entry in a SOURCES.md or None)]: the land around it, for Unmapped Land. None = can't say before its settings are right."""
        s = ctx.s
        if self.problems(ctx):
            return None
        if s.template == US_STATES:
            root = shared_folder(ctx.project)
            return [(str(root / path), where, entry) for path, where, entry in us_states.land_around(self.states(ctx))]
        return [(ctx.path(s.neighbours), s.neighbours_where, None)] if s.neighbours else []

    def preview(self, ctx):
        return [("land", ctx.out("outline.json"))]

    def land(self, ctx):
        """Its polygons to look at, from the last run: not dissolved or repaired, in the map's projection."""
        found = json.loads(ctx.out("outline.json").read_text(encoding="utf-8"))
        ctx.crs = parse_crs(found["crs"])
        outline = Outline.made(ctx, found)
        files = outline.at(None)
        if outline.raster:
            box = raster_box(ctx.C, files)
            parts = [read_raster_union(ctx.C, files, outline.checked_values(), max(box[2] - box[0], box[3] - box[1]) / RASTER_CELLS_ACROSS, box, FIRST_LOOK)[0]]
        else:
            parts = []
            for path in files:
                layers = outline.layer if isinstance(outline.layer, list) else [outline.layer]
                for layer in layers:
                    found = gpd.read_file(open_path(ctx.base, path), **{k: v for k, v in (("layer", layer), ("where", outline.where)) if v})
                    parts += [polys_only(shapely.make_valid(g)) for g in found.to_crs(ctx.crs).geometry.values if g is not None]
        return gpd.GeoSeries([p for p in (outline.cut(g, ctx.crs) for g in parts) if not p.is_empty], crs=ctx.crs)

    def run(self, ctx):
        found = self.found(ctx)
        crs = parse_crs(found["crs"])
        for path in self.sources(ctx):
            if not is_raster(path):                        # opens at all, before the nodes after it try
                open_path(ctx.base, path)
        ctx.write_json("outline.json", found)
        info(f"Print Region: {us_states.in_words(self.states(ctx)) if ctx.s.template == US_STATES else Path(ctx.s.source).name}, {crs_label(crs)}")
