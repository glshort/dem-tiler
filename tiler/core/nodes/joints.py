"""Connectors that join the tiles, and holes to mount them."""
from pathlib import Path
from types import SimpleNamespace

import geopandas as gpd
import shapely
from shapely.geometry import Polygon

from tiler.core.config import defaults
from tiler.core.layout import EDGE_TOL_MM, Bowtie, bowtie_pockets, grid_clip_box, load_bowties, load_outline, place_bowties
from tiler.core.mount_holes import place_holes
from tiler.core.nodes.base import In, Node, Out
from tiler.core.nodes.grid import connector_depth_problems, hole_depth_problems, names_of, plate_settings
from tiler.core.prep_tools import info, polys_only, step, warn
from tiler.core.settings import Setting

WALL_MM = 3.0                      # at least this much plastic between a hole and the edge of its tile


def with_grid(node, ctx):
    """Previews: on the lines of the grid they are made for."""
    grid = ctx.inputs.get("grid")
    return [*([("lines", Path(grid))] if grid else []), *Node.preview(node, ctx)]


# ---------------------------------------------------------------- connectors
def make_connectors(cfg, b, grid_path, border_path, id_column=None):
    """A key in the middle of every shared edge, two in a long one, smaller where the edge is short. b: Bowtie. Returns table (size, tiles), found,
    unplaced (pairs of tiles, as text), n_edges."""
    info(f"Bow-tie connectors, {b.width:g} mm wide ({b.waist:g} at the seam) and {b.length:g} mm long")
    grid = gpd.read_file(grid_path).to_crs(cfg.CRS)
    border = load_outline(cfg, border_path, grid_clip_box(cfg, grid.total_bounds))
    with step("Placing the connectors"):
        found, unplaced, n_edges = place_bowties(cfg.MM_TO_M, b, grid, border)
    names = names_of(grid, id_column)

    def pair(rows):
        return "/".join(names[i] for i in rows)
    table = gpd.GeoDataFrame({"size": [c.size for c in found], "tiles": [pair(c.rows) for c in found]}, geometry=[c.shape for c in found], crs=cfg.CRS)
    return SimpleNamespace(table=table, found=found, unplaced=[pair(rows) for rows in unplaced], n_edges=n_edges)


def tell_connectors(made):
    small = sum(c.size != "full" for c in made.found)
    info(f"  {len(made.found)} connectors on {made.n_edges - len(made.unplaced)} of {made.n_edges} shared edges"
         + (f", {small} of them smaller: the edge is short" if small else ""))
    if made.unplaced:
        warn(f"no connector fits between tiles {', '.join(made.unplaced)}")
    info("  move, add, resize or delete them in QGIS as you like, your version is kept")


class Connectors(Node):
    type, label, menu = "connectors", "Connectors", "Tiles"
    about = "Bow-tie keys across the shared edges of the tiles. Hand edits are kept."
    inputs = (In("grid", "grid"),)
    outputs = (Out("connectors", "connectors", "connectors.gpkg"),)
    needs_frame = True
    editable = True
    settings = (
        Setting("width_mm", "End width", "number", "Along the seam, widest point", "mm", default=20.0),
        Setting("waist_mm", "Waist width", "number", "At the seam; must be < end width", "mm", default=15.0),
        Setting("length_mm", "Length", "number", "Across the seam, half per tile", "mm", default=20.0),
        Setting("wall_mm", "Min. wall", "number", "Pocket to map edge", "mm", "none", 3.0),
        Setting("clearance_mm", "Side clearance", "number", "Pocket oversize, all around, in tiles and layout sheets", "mm", "none (exact fit)"),
        Setting("depth_mm", "Depth", "number", "Pocket depth from the back. 0 = automatic: about 3/4 of the base, in whole layers", "mm", "automatic", maximum=50),
        Setting("height_clearance_mm", "Height clearance", "number", "Keys thinner than the pocket is deep", "mm", "none", defaults()["DOVETAIL_HEIGHT_CLEARANCE_MM"], 50),
        Setting("smaller", "Smaller sizes", "classes", "Tried in turn on short edges, as fractions of the full size. Empty = none", default=[0.5, 0.25]),
        Setting("two_from_widths", "Two from", "number", "Edges longer than this get two", "× end width", "never", 5.0),
        Setting("two_inset", "Inset of two", "number", "From the ends of the edge, as a fraction of its length", default=0.25, maximum=0.49, minimum=0.01),
    )
    for_others = ("depth_mm", "height_clearance_mm")       # for the tiles: they don't move the connectors

    def problems(self, ctx):
        s, out = ctx.s, []
        if not 0 < s.waist_mm < s.width_mm:
            out.append("Waist width must be above 0 and below End width, or the connectors don't hold")
        if not s.length_mm:
            out.append("Length must be above 0")
        if not all(0 < f < 1 for f in s.smaller):
            out.append("Smaller sizes must be between 0 and 1")
        return out + connector_depth_problems(ctx, s.depth_mm, s.height_clearance_mm)

    def preview(self, ctx):
        return with_grid(self, ctx)

    def run(self, ctx):
        s = ctx.s
        b = Bowtie(s.width_mm, s.waist_mm, s.length_mm, s.wall_mm, s.clearance_mm, tuple(s.smaller), s.two_from_widths, s.two_inset)
        made = make_connectors(plate_settings(ctx.project, ctx.frame), b, ctx.inputs["grid"], ctx.frame.path)
        ctx.write_table("connectors.gpkg", made.table)
        tell_connectors(made)


# ---------------------------------------------------------------- mounting holes
def make_holes(cfg, grid_path, border_path, connectors, s, id_column=None):
    """A few screw holes in the back of every tile: in its corners and where it would stick out far, clear of the connectors. See mount_holes.py.
    connectors: is there a file of them (cfg.BOWTIES_PATH); s: edge_mm, overhang_mm, diameter_mm (the widest hole), connector_wall_mm, setback_mm (of
    the layout border). Returns table (tile), bare, loose (names of tiles without a hole, with a piece without one)."""
    crs, mm, radius = cfg.CRS, cfg.MM_TO_M, s.diameter_mm / 2
    info(f"Mounting holes {s.edge_mm:g} mm from the edges, nothing more than {s.overhang_mm:g} mm outside the holes")
    grid = gpd.read_file(grid_path).to_crs(crs)
    border = load_outline(cfg, border_path, grid_clip_box(cfg, grid.total_bounds))
    edge = border.boundary.buffer(EDGE_TOL_MM * mm)
    pockets = bowtie_pockets(cfg, grid, load_bowties(cfg))[0] if connectors else {i: [] for i in grid.index}
    names, points, tiles, bare, loose = names_of(grid, id_column), [], [], [], []
    with step("Placing the holes"):
        for i, cell in grid.geometry.items():
            shape = Polygon() if cell is None else polys_only(shapely.make_valid(cell).intersection(border))
            if shape.is_empty:
                continue
            taken = shapely.union_all(pockets[i]).buffer((radius + s.connector_wall_mm) * mm) if pockets[i] else Polygon()
            for setback in sorted({s.setback_mm, 0}, reverse=True):       # clear of the edge of the layout, too, if there is room
                found, without = place_holes(shape, shape.boundary.difference(edge), taken, s.edge_mm * mm, s.overhang_mm * mm, (radius + WALL_MM + setback) * mm)
                if found and not without:
                    break
            points += found
            tiles += [names[i]] * len(found)
            if not found:
                bare.append(names[i])
            elif without:
                loose.append(names[i])
    return SimpleNamespace(table=gpd.GeoDataFrame({"tile": tiles}, geometry=points, crs=crs), bare=bare, loose=loose)


def tell_holes(made):
    info(f"  {len(made.table)} holes in {made.table['tile'].nunique()} tiles")
    if made.bare:
        warn(f"no room for a mounting hole in tile {', '.join(made.bare)}")
    if made.loose:
        warn(f"a separate piece without a mounting hole in tile {', '.join(made.loose)}")
    info("  move, add or delete points in QGIS as you like, your version is kept")


class MountingHoles(Node):
    type, label, menu = "mounting_holes", "Mounting Holes", "Tiles"
    about = "Screw holes in the back of every tile: in its corners, and where it sticks out far. Hand edits are kept."
    inputs = (In("grid", "grid"), In("connectors", "connectors", required=False), In("sheet", "sheet", required=False))
    outputs = (Out("holes", "holes", "mounting_holes.gpkg"),)
    read_in_params = ("sheet",)
    needs_frame = True
    editable = True
    settings = (
        Setting("edge_mm", "Edge distance", "number", "Reduced on narrow or small tiles", "mm", default=30.0),
        Setting("overhang_mm", "Max. overhang", "number", "Beyond the holes. Lower = more holes", "mm", default=40.0),
        Setting("diameter_mm", "Hole diameter", "number", "In the tiles", "mm", default=defaults()["MOUNT_HOLE_DIAMETER_MM"], maximum=50, minimum=0.5),
        Setting("sheet_diameter_mm", "Layout hole diameter", "number", "In the layout sheets, cut through", "mm",
                default=defaults()["TEMPLATES_MOUNT_HOLE_DIAMETER_MM"], maximum=50, minimum=0.5),
        Setting("hole_depth_mm", "Hole depth", "number", "From the back. 0 = as deep as the connectors", "mm", "= connector depth", maximum=50),
        Setting("connector_wall_mm", "Connector wall", "number", "Hole to connector pocket", "mm", "none", 3.0),
    )
    for_others = ("hole_depth_mm",)

    def problems(self, ctx):
        return [f"{name} must be above 0" for name, v in (("Edge distance", ctx.s.edge_mm), ("Max. overhang", ctx.s.overhang_mm)) if not v] + hole_depth_problems(ctx, ctx.s.hole_depth_mm)

    def preview(self, ctx):
        return with_grid(self, ctx)

    def params(self, ctx):
        return {"clearance_mm": ctx.of("connectors", "clearance_mm", 0.0), "setback_mm": ctx.of("sheet", "setback_mm", 0.0)}

    def run(self, ctx):
        connectors, s = ctx.inputs.get("connectors"), ctx.s
        cfg = plate_settings(ctx.project, ctx.frame, BOWTIES_PATH=connectors, DOVETAIL_CLEARANCE_MM=ctx.of("connectors", "clearance_mm", 0.0))
        made = make_holes(cfg, ctx.inputs["grid"], ctx.frame.path, bool(connectors), SimpleNamespace(
            edge_mm=s.edge_mm, overhang_mm=s.overhang_mm, connector_wall_mm=s.connector_wall_mm, diameter_mm=max(s.diameter_mm, s.sheet_diameter_mm),
            setback_mm=ctx.of("sheet", "setback_mm", 0.0)))
        ctx.write_table("mounting_holes.gpkg", made.table)
        tell_holes(made)
