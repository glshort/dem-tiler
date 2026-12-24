"""Tile grid: rows and columns of tiles that fit the printer's plate."""
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import shapely

from tiler.core.common import tile_id_column, tile_label
from tiler.core.config import defaults, template_file
from tiler.core.layout import (bullnose_levels, check_grid, exclude_tag, load_outline, parse_template_settings, plate_check, read_template_raw, template_bed_size,
                               template_exclude, tile_problem, tower_box)
from tiler.core.nodes.base import Node, Out
from tiler.core.prep_tools import info, parts_gdf, step, warn
from tiler.core.settings import Setting
from tiler.core.tile_grid import largest_tile_mm, make_grid

VERSION = "grid-v4"                # of the way a grid is made
LATLON, RECTANGULAR = "latlon", "rectangular"          # along parallels and meridians, or straight along the map's x and y

# how a tile is put on its plate: no settings of any node. The tiles are built with the same ones
PLATE = {k: defaults()[k] for k in ("PRIME_TOWER_AUTOPLACE", "PRIME_TOWER_DEPTH_MM", "PRIME_TOWER_GAP_MM", "PRIME_TOWER_CORNER", "TILE_SHIFT_FOR_TOWER",
                                    "TILE_SHIFT_STEP_MM", "ROTATE_FOR_BALANCE", "ROTATE_MIN_GAIN_MM", "PLATE_MARGIN_MM", "BASE_MM", "BULLNOSE_ROWS", "SIMPLIFY_MM")}


LAYER_MM = defaults()["OCEAN_LAYER_MM"]                # of the base: its thickness and the automatic depths are whole ones
AUTO_DEPTH = 0.74                  # of the base: connector pockets, and holes on a map without connectors


def base_of(page):
    """Thickness of the tiles up to the sea (mm), as Print Settings ran with it; not in a print.json from before it was a setting."""
    return getattr(page, "base_mm", PLATE["BASE_MM"])


def base_set(ctx):
    """The same as it is set now, for the checks of the nodes after it: known before anything has run."""
    g = ctx.graph
    node = g.source_of(g.frames()[0], "print") if g and g.frames() else None
    base = g.settings(node).get("base_mm") if node else None
    return base if isinstance(base, float) and base > 0 else PLATE["BASE_MM"]      # a text there is said at Print Settings


def connector_depth(depth_mm, base_mm):
    """How deep the pockets of the connectors are: as set, or by the base."""
    return depth_mm or round(max(1, round(AUTO_DEPTH * base_mm / LAYER_MM)) * LAYER_MM, 6)


def connector_depth_problems(ctx, depth_mm, gap_mm):
    """What is wrong with a depth and a height clearance of connectors, on this map's base."""
    base = base_set(ctx)
    deep = connector_depth(depth_mm, base)
    if deep >= base:
        return [f"Depth must be below the base's {base:g} mm (Print Settings), or 0 = automatic"]
    return [f"Height clearance must be below the depth, {deep:g} mm"] if gap_mm and gap_mm >= deep else []


def hole_depth_problems(ctx, depth_mm):
    base = base_set(ctx)
    return [f"Hole depth must be below the base's {base:g} mm (Print Settings)"] if depth_mm >= base else []


def printer_settings(project, page):
    """The bed, the slicer and what else the Print node says about a plate, under the tiler's names. page: its print.json."""
    (w, d), (tw, td) = page.bed_mm, page.tile_zone_mm
    return {"SLICER": page.slicer, "BED_W_MM": w, "BED_D_MM": d, "DUAL_W_MM": tw, "DUAL_D_MM": td, "DUAL_X_MM": page.tile_zone_from_left_mm,
            "BULLNOSE_ENABLED": getattr(page, "rounded_edge", False),              # not in a print.json from before it was a setting
            "BAMBU_TEMPLATE_3MF": template_file("BAMBU_TEMPLATE_3MF", page.template, project, page.printer, page.slicer)}


def plate_settings(project, frame, **more):
    """The print, its printer and the map's scale the way layout.py asks for them."""
    return SimpleNamespace(**PLATE | {"BASE_MM": base_of(frame.page)}, CRS=frame.crs, MM_TO_M=frame.scale / 1000.0, **printer_settings(project, frame.page), **more)


def names_of(grid, column=None):
    """{row: the tile's id as text} of a grid's file; column: the one with the ids, None = found by its name."""
    column = tile_id_column([c for c in grid.columns if c != grid.geometry.name], column)
    return {i: tile_label(None if column is None else grid.at[i, column], i) for i in grid.index}


def _upright_size(g, mm):
    """(width, height) in mm of the tightest rectangle around a tile, which may lie at an angle: the width is the side nearest to the map's x."""
    a, b, c = shapely.get_coordinates(shapely.minimum_rotated_rectangle(g))[:3]
    one, two = np.abs(b - a), np.abs(c - b)
    if one[0] * two[1] < one[1] * two[0]:
        one, two = two, one
    return float(np.hypot(*one)) / mm, float(np.hypot(*two)) / mm


def tower_strip(cfg, tpl):
    """Without a template nobody knows how big the prime tower is, and the tiler doesn't place it: a strip for it. With one, every tile is tried on the plate."""
    return cfg.PRIME_TOWER_DEPTH_MM + cfg.PRIME_TOWER_GAP_MM if cfg.PRIME_TOWER_AUTOPLACE and not tpl else 0.0


def edge_room(base_mm):
    """How far around the map (mm) a new grid keeps room for: a bullnose edge grows about 0.21 x the base's thickness out of the border."""
    return max(3.0, 0.25 * base_mm)


def largest_print(project, page):
    """(width, height) in whole mm of the biggest rectangular map that is a single tile of a new Tile Grid, prime tower included; None if there is none.
    page: a print.json."""
    cfg = SimpleNamespace(**PLATE | {"BASE_MM": base_of(page)}, **printer_settings(project, page))
    tpl = parse_template_settings(read_template_raw(cfg.BAMBU_TEMPLATE_3MF))
    bed, tower, no_go = template_bed_size(tpl, cfg.BED_W_MM, cfg.BED_D_MM), tower_box(cfg, tpl), template_exclude(tpl)
    edge = 2 * bullnose_levels(cfg)[1] if cfg.BULLNOSE_ENABLED else 0.0       # a rounded edge grows out of the border

    def fits(w, d):
        w, d = w + edge, d + edge
        return not tile_problem(cfg, np.array([(0.0, 0.0), (w, 0.0), (w, d), (0.0, d)]), *bed, tower, no_go)

    found = []
    margin = next(s.default for s in TileGrid.settings if s.key == "margin_mm")
    for size in largest_tile_mm(cfg.DUAL_W_MM, cfg.DUAL_D_MM, margin, tower_strip(cfg, tpl)):
        w, d = (int(v - 2 * edge_room(cfg.BASE_MM)) for v in size)
        for high, of in ((w, lambda v: (v, d)), (d, lambda v: (w, v))):       # the tower beside it, or behind it
            low = 0
            while low < high:
                v = (low + high + 1) // 2
                low, high = (v, high) if fits(*of(v)) else (low, v - 1)
            found.append(of(low))
    w, d = max(found, key=lambda s: s[0] * s[1], default=(0, 0))
    return (w, d) if w > 0 and d > 0 else None


def make(cfg, border_path, border, s, margin_name="Plate margin"):
    """As few tiles as the printer allows, by the same rules as the tiler (layout.plate_check). s: lines, margin_mm, join_below_percent;
    margin_name: that setting's, for messages. Returns grid (tile_id), shapes (tile_id, width_mm, height_mm), held."""
    mm, crs = cfg.MM_TO_M, cfg.CRS
    tpl = parse_template_settings(read_template_raw(cfg.BAMBU_TEMPLATE_3MF))
    tower = tower_box(cfg, tpl)
    strip = tower_strip(cfg, tpl)
    sizes = largest_tile_mm(cfg.DUAL_W_MM, cfg.DUAL_D_MM, s.margin_mm, strip)
    if not sizes:
        raise SystemExit(f"config: no room for a tile on the plate: lower {margin_name}")
    info(f"Tile grid for a {cfg.DUAL_W_MM:g} x {cfg.DUAL_D_MM:g} mm plate: tiles up to {' or '.join(f'{w:g} x {d:g}' for w, d in sizes)} mm"
         + (" (the rest is for the prime tower)" if strip else f", with room for a prime tower of {tower[0]:g} x {tower[1]:g} mm" if tower else ""))
    problem = plate_check(cfg, load_outline(cfg, border_path))
    reach = edge_room(cfg.BASE_MM) * mm
    latlon = s.lines == LATLON
    with step("Trying grids on the plate"):
        found = make_grid(border, [(w * mm, d * mm) for w, d in sizes], reach, s.join_below_percent / 100.0, crs if latlon else None,
                          lambda cell: not problem(cell))
    if found is None:
        raise SystemExit(f"No grid was found whose tiles all fit the printer: lower {margin_name}, or check the sizes of the printer")
    cells, held, graticule = found
    if latlon and not graticule:
        info("  meridians and parallels make no grid here (the map lies around a pole, or where its projection ends): the lines follow the map's own x and y")
    size, ids = [_upright_size(g, mm) for g in held], list(range(1, len(cells) + 1))
    shapes = gpd.GeoDataFrame({"tile_id": ids, "width_mm": [round(w, 1) for w, _ in size], "height_mm": [round(h, 1) for _, h in size]}, geometry=held, crs=crs)
    return SimpleNamespace(grid=gpd.GeoDataFrame({"tile_id": ids}, geometry=cells, crs=crs), shapes=shapes, held=held, size=size)


def tell(cfg, made, border_path, debug_name):
    grid, size = made.grid, made.size
    areas = [g.area / cfg.MM_TO_M ** 2 / 100 for g in made.held]
    info(f"  {len(grid)} tiles of {min(areas):,.0f} to {max(areas):,.0f} cm2, the widest {max(w for w, _ in size):.0f} mm, the highest {max(h for _, h in size):.0f} mm "
         f"(sizes in the tile_shapes layer of {debug_name})")
    split = [str(i) for i, g in zip(grid["tile_id"], made.held) if len(shapely.get_parts(g)) > 1]
    if split:
        info(f"  in more than one piece: tile {', '.join(split)}")
    check = check_grid(cfg, grid, border_path)                # once more, as the app and the tiler do it: the grid as a whole
    for i, why in check.why.items():
        warn(f"tile {grid.at[i, 'tile_id']} does not fit the printer: {why}")
    info("  a first version: move the lines in QGIS as you like, your version is kept")


def plate_params(cfg):
    """For a signature: what decides whether a tile fits."""
    tpl = parse_template_settings(read_template_raw(cfg.BAMBU_TEMPLATE_3MF))
    return {**{k: v for k, v in vars(cfg).items() if k not in ("CRS", "MM_TO_M", "BAMBU_TEMPLATE_3MF")}, "TEMPLATE": bool(tpl), "TOWER": tower_box(cfg, tpl),
            "EXCLUDE": exclude_tag(tpl)}


def fits(ctx, path):
    """(grid, {row: True, False, None = outside the border}, {row: why not}, {row: name}) of a grid's file, on this map's plate."""
    grid = gpd.read_file(path).to_crs(ctx.crs)
    check = check_grid(plate_settings(ctx.project, ctx.frame), grid, ctx.frame.path)
    return grid, check.fits, check.why, names_of(grid)


class TileGrid(Node):
    type, label, menu = "tile_grid", "Tile Grid", "Tiles"
    about = "Fewest tiles that fit the plate, with room for the prime tower. A first version: hand edits are kept."
    outputs = (Out("grid", "grid", "tile_grid.gpkg"),)
    others = ("debug.gpkg",)
    needs_frame = True
    editable = True
    settings = (
        Setting("lines", "Grid layout", "choice", "Latitude / longitude: parallels and meridians (may curve or slant). Rectangular: straight, along map x / y",
                default=LATLON, choices=(LATLON, RECTANGULAR), texts=("Latitude / longitude", "Rectangular")),
        Setting("margin_mm", "Plate margin", "number", "Clearance around each tile", "mm", "none", 5.0),
        Setting("join_below_percent", "Merge pieces below", "number", "Into a neighbour, if it still fits", "% of tile", "never", 10.0, 100),
    )

    def params(self, ctx):
        return {"grid": VERSION, "plate": plate_params(plate_settings(ctx.project, ctx.frame))}

    def fits(self, ctx, path):
        return fits(ctx, path)

    def run(self, ctx):
        cfg = plate_settings(ctx.project, ctx.frame)
        made = make(cfg, ctx.frame.path, ctx.frame.shape, ctx.s)
        ctx.write_table("tile_grid.gpkg", made.grid)
        ctx.write_debug("debug.gpkg", {"tile_shapes": made.shapes})
        tell(cfg, made, ctx.frame.path, "debug.gpkg")


# ---------------------------------------------------------------- the sheets behind the tiles
def inner_border(border, setback_mm, mm, name):
    """The outermost border moved inward, as parts, and how many of its own parts are lost; name: of the setting, for messages."""
    from tiler.core.prep_tools import polys_only
    inner = polys_only(border.buffer(-setback_mm * mm, quad_segs=16))
    parts = [p for p in shapely.get_parts(inner) if not p.is_empty]
    if not parts:
        raise SystemExit(f"config: nothing is left of the outermost border: lower {name}")
    return parts, sum(not p.intersects(inner) for p in shapely.get_parts(border))


def tell_lost(lost):
    if lost:
        warn(f"{lost} part{'s' if lost > 1 else ''} of the outermost border too narrow for it: no layout there")


class LayoutBorder(Node):
    type, label, menu = "layout_border", "Layout Border", "Tiles"
    about = "Outline of the layout sheets: the outermost border, moved inward so they stay hidden behind the tiles."
    outputs = (Out("sheet", "sheet", "layout_border.gpkg"),)
    needs_frame = True
    settings = (Setting("setback_mm", "Setback", "number", "Inset from the outermost border. Mounting holes that get this sheet keep clear of its edge", "mm", "none", 5.0),)

    def run(self, ctx):
        info(f"Layout border {ctx.s.setback_mm:g} mm inside the outermost border")
        parts, lost = inner_border(ctx.frame.shape, ctx.s.setback_mm, ctx.frame.scale / 1000.0, "Setback")
        ctx.write_table("layout_border.gpkg", parts_gdf(parts, ctx.crs))
        tell_lost(lost)
