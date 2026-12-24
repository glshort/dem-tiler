"""Frame Picker: the map as a box of a picture frame's proportions, placed on the region; takes the place of Outer Border.

The terrain fills the frame's opening. Around it there can be a backer: a flat rim that sits behind the frame. The border it gives is the whole
print, rim included; where the terrain ends within it the nodes after it get from Frame.terrain."""
import json
import math
from types import SimpleNamespace

import numpy as np
import shapely
from pyproj import Transformer

from tiler.core.common import parse_crs
from tiler.core.config import defaults
from tiler.core.nodes.base import In, Node, Out, polygons_of
from tiler.core.nodes.grid import largest_print
from tiler.core.nodes.region import Outline
from tiler.core.prep_tools import (FIRST_LOOK, RASTER_CELLS_ACROSS, info, need_files, open_path, raster_box, read_raster_union, read_union, step, warn)
from tiler.core.settings import Setting

LAYER_MM = defaults()["OCEAN_LAYER_MM"]
ROOM = 1.05                        # fit to region: the box is this many times as big as the land needs
EDGE_GROWS = 0.207                 # x base thickness: how far a rounded outer edge reaches past the border (layout.bullnose_levels)
NEW = {"clearance_mm": 0.0, "backer_mm": 5.0, "raise_mm": 1.0}         # what a new node starts with. Not the settings' defaults: a node that doesn't name them keeps its size
PLACED = "frame.json"              # next to the border: the sizes it was made with


def sizes(s):
    """Of a frame with these settings, in mm: terrain and whole print (width, height), rim (from the terrain to the print's edge; 0 = no backer) and
    how far the map is raised above the backer, in whole layers."""
    c, backer = s.clearance_mm, s.backer_mm
    rim = c + backer if backer > 0 else 0.0
    terrain = s.width_mm - 2 * c, s.height_mm - 2 * c
    return SimpleNamespace(terrain=terrain, rim=rim, whole=(terrain[0] + 2 * rim, terrain[1] + 2 * rim), up=round(round(s.raise_mm / LAYER_MM) * LAYER_MM, 6) if rim else 0.0)


def center_of(text):
    """(latitude, longitude) of the setting; None if it is empty. Raises ValueError."""
    if not text.strip():
        return None
    lat, lon = (float(x) for x in text.replace(",", " ").split())
    if not (-90 <= lat <= 90 and -360 <= lon <= 360):
        raise ValueError(text)
    return lat, lon


def place(s, crs, land):
    """(x, y of the middle, width) of the terrain on the ground, in metres on the map. land: bounds of the region's land; not read if both are set."""
    center, wide = center_of(s.center), s.ground_width_km * 1000.0
    ratio = sizes(s).terrain[1] / sizes(s).terrain[0]
    if center:
        x, y = Transformer.from_crs(4326, crs, always_xy=True).transform(center[1], center[0])
        if not (math.isfinite(x) and math.isfinite(y)):
            raise SystemExit("the Center is outside what the map's projection can show")
    else:
        x, y = (land[0] + land[2]) / 2, (land[1] + land[3]) / 2
    if not wide:
        half_w, half_h = max(x - land[0], land[2] - x), max(y - land[1], land[3] - y)
        wide = 2 * max(half_w, half_h / ratio) * ROOM
    return x, y, wide


def box_of(x, y, wide, size):
    """The box of these proportions, `wide` metres wide, around x, y."""
    high = wide * size[1] / size[0]
    return shapely.box(x - wide / 2, y - high / 2, x + wide / 2, y + high / 2)


def center_text(x, y, crs):
    lon, lat = Transformer.from_crs(crs, 4326, always_xy=True).transform(x, y)
    return f"{lat:.6f}, {(lon + 180) % 360 - 180:.6f}"


class FramePicker(Node):
    type, label, menu = "frame_picker", "Frame Picker", "Map"
    about = "Map cut to fit a picture frame: a box of the frame's proportions, placed on the region. Sets outline, scale and print size. Replaces Outer Border."
    inputs = (In("outline", "outline"), In("print", "print"))
    outputs = (Out("frame", "frame", "outer_border.gpkg"),)
    others = (PLACED,)
    read_in_params = ("outline", "print")
    sizes_print = True
    suits = {"tile_grid": {"lines": "rectangular"}}
    settings = (
        Setting("width_mm", "Opening width", "number", "Measure the opening from the front. Frames are usually sold by the recess at the back, which is larger", "mm", "not set"),
        Setting("height_mm", "Opening height", "number", "Measure the opening from the front. Frames are usually sold by the recess at the back, which is larger", "mm",
                "not set"),
        Setting("clearance_mm", "Clearance", "number", "Per side. Terrain = opening \u2212 2\u00d7 this", "mm", "none", 1.0),
        Setting("backer_mm", "Backer", "number", "Flat rim behind the frame, per side, from the opening's edge. Opening + 2\u00d7 this must fit the frame's recess", "mm", "none"),
        Setting("raise_mm", "Raise map above backer", "number", f"Lifts everything in the opening, sea included. The backer stays at its height. Rounded to whole layers ({LAYER_MM:g} mm)",
                "mm", "none", maximum=50, only=("backer_mm", ">0")),
        Setting("center", "Center", "text", "Latitude, longitude; empty = the region's middle", default=""),
        Setting("ground_width_km", "Ground width", "number", "Terrain's width on the ground; 0 = fits the region", "km", "fit to region"),
    )

    def prefill(self, graph, node_id, connected=None):
        """A new one: NEW, and the biggest opening whose print, backer included, is one tile on the printer; that also once Print Settings is connected."""
        values, s = {} if connected else dict(NEW), graph.settings(node_id)
        source = graph.source_of(node_id, "print") or next((i for i in graph.ids if (k := graph.kind(i)) and k.type == "print"), None)
        if s["width_mm"] or s["height_mm"] or connected not in (None, "print") or not source:
            return values
        ctx = graph.ctx(source)
        try:
            backer = {**s, **values}["backer_mm"]
            size = None if ctx.graph.kind(source).problems(ctx) else largest_print(graph.folder, SimpleNamespace(**graph.kind(source).made(ctx)))
            if size and min(size) > 2 * backer:
                values |= {"width_mm": size[0] - 2 * backer, "height_mm": size[1] - 2 * backer}
        except (SystemExit, TypeError):                             # Print Settings can't be used as it is: the node there says why
            pass
        return values

    def positioned(self, ctx):
        """Whether the box is where it is whatever the land is like."""
        return bool(ctx.s.center.strip() and ctx.s.ground_width_km)

    def problems(self, ctx):
        s, out = ctx.s, []
        if not s.width_mm or not s.height_mm:
            out.append("the frame's opening is not set: width and height in mm")
        elif min(sizes(s).terrain) <= 0:
            out.append("Clearance leaves nothing of the opening")
        try:
            center_of(s.center)
        except ValueError:
            out.append("Center must be latitude, longitude in degrees, e.g. 41.88, -93.10")
        return out

    def sources(self, ctx):
        return [] if self.positioned(ctx) else Outline.load(ctx)[0].at(None)

    def params(self, ctx):
        found = ctx.json("outline")
        return {"crs": found["crs"]} if self.positioned(ctx) else {"outline": found}

    def _land(self, ctx, outline, within=None):
        """The region's land, all of it or only inside a box."""
        C, paths = ctx.C, outline.at(None)
        need_files(C, "Land source", paths)
        with step("Reading the land"):
            if outline.raster:
                area = within.bounds if within else raster_box(C, paths)
                cell = max(area[2] - area[0], area[3] - area[1]) / RASTER_CELLS_ACROSS
                land, _ = read_raster_union(C, paths, outline.checked_values(), cell, area, FIRST_LOOK)
            else:
                land, _ = read_union([open_path(C, p) for p in paths], C["CRS"], outline.layer, outline.where, touching=within, cut=within is not None)
        return outline.cut(land, C["CRS"])

    def run(self, ctx):
        outline, crs = Outline.load(ctx)
        ctx.crs, s, page = parse_crs(crs), ctx.s, ctx.json("print")
        size, land = sizes(s), None
        info(f"Frame on {outline.name}")
        if not self.positioned(ctx):
            land = self._land(ctx, outline)
            if land.is_empty:
                raise SystemExit(f"there is no land in {outline.name} with these settings of the region")
        x, y, wide = place(s, ctx.crs, land and land.bounds)
        terrain = box_of(x, y, wide, size.terrain)
        inside = self._land(ctx, outline, terrain) if land is None else land
        seen = inside.intersection(terrain).area
        if not seen:
            raise SystemExit("no land of the region in the box: move it, or make it bigger")
        mm = wide / size.terrain[0]
        ctx.write_polygons("outer_border.gpkg", [box_of(x, y, size.whole[0] * mm, size.whole)])
        ctx.write_json(PLACED, {"size_mm": size.whole[0], "height_mm": size.whole[1], "rim_mm": size.rim, "raise_mm": size.up})
        info(f"  terrain {size.terrain[0]:g} x {size.terrain[1]:g} mm = {wide / 1000:,.1f} x {wide * size.terrain[1] / size.terrain[0] / 1000:,.1f} km around "
             f"{center_text(x, y, ctx.crs)}" + (f"; backer {s.backer_mm:g} mm" if size.rim else "") + (f"; map raised by {size.up:g} mm" if size.up else ""))
        if seen < 0.999 * terrain.area and ctx.graph and not any(ctx.graph.raw(i).get("type") == "unmapped_land" and not ctx.graph.muted(i) for i in ctx.graph.ids):
            info(f"  {100 * (1 - seen / terrain.area):.0f}% of the box is outside the region: it prints as sea (add an Unmapped Land Mask for land there)")
        grows = EDGE_GROWS * page.get("base_mm", 10.0) if page.get("rounded_edge") else 0
        if grows and size.rim:
            warn(f"Rounded outer edge makes the backer about {grows:.1f} mm bigger on each side")
        elif grows > s.clearance_mm:
            warn(f"Rounded outer edge reaches about {grows:.1f} mm out on each side: more than the clearance ({s.clearance_mm:g} mm)")
        info(f"Map: scale 1 : {mm * 1000:,.0f}; whole print {size.whole[0]:g} x {size.whole[1]:g} mm")

    def page(self, ctx, page):
        """Print size and rim as the border on disk was made with, not as set now: the two belong together."""
        try:
            made = json.loads(ctx.out(PLACED).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise SystemExit(f"{ctx.graph.label(ctx.id) if ctx.graph else self.label} has to run again")
        page.size_mm, page.axis, page.rim_mm, page.raise_mm = made["size_mm"], "width", made["rim_mm"], made["raise_mm"]
        page.print_mm = (made["size_mm"], made["height_mm"])

    def print_size(self, s):
        """(width, height) of the print with these settings, before anything has run; None if they don't say."""
        return sizes(s).whole if s.width_mm and s.height_mm and min(sizes(s).terrain) > 0 else None

    def has_sea(self, ctx, masks):
        """Any of the terrain in none of the land masks (files)?"""
        frame = ctx.graph.frame()
        land = [g for path in masks for g in polygons_of(path, frame.crs)]
        free = frame.terrain.difference(shapely.union_all(np.array(land, dtype=object)))
        return free.area > (0.5 * frame.scale / 1000) ** 2         # not the slivers between two masks
