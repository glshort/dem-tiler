"""What a tile will look like, worked out from the tiler's inputs in seconds, without building it.

    python -m tiler.core.tile_preview <node project> --node build_tiles --tile 3 --out tile_03.npz

Only what lies near the tile is read. Heights, coast and the order of the colours follow the tiler's own rules; colour borders are as fine as the
pixels. The file holds heights in metres and what each pixel is, not its colour: the app adds filament colours and vertical exaggeration when it
draws the tile in 3D (tiler.ui.solid), or from above with picture(), so those can be changed without reading anything again.

--tile layout: all sheets of the layout together (LayoutPicture); --tile bowties: the keys of the connectors on their plates (KeysPicture)."""
import argparse
from pathlib import Path
from typing import NamedTuple

import geopandas as gpd
import numpy as np
import rasterio
import shapely
from rasterio.features import rasterize, shapes
from rasterio.transform import from_origin
from shapely.geometry import box

from tiler.core.common import KEYS, LAYOUT, utf8_output
from tiler.core.layout import bowtie_pockets, bullnose_levels, load_bowties, mount_circles
from tiler.core.relief import curve

PIXEL_MM, MAX_PIXELS = 0.1, 3000   # on the print; a big tile gets coarser pixels
# What a pixel can be, as the setting with its filament slot; 0 = outside the tile. The layers of a graph have numbers from OWN on, see TilePicture.layers
MATERIALS = ("", "BAMBU_SEA_FILAMENT", "LAND_BASE_FILAMENT", "CROPS_FILAMENT", "ALL_VEG_FILAMENT", "FOREST_FILAMENT", "SURFACE_WATER_FILAMENT",
             "SURFACE_ICE_FILAMENT", "UNMAPPED_FILAMENT", "BAMBU_SEA_FILAMENT", "MARK_FILAMENT")
SEA, LAND, UNMAPPED, UNPAINTED, MARK = 1, 2, 8, 9, 10            # unpainted: land in one filament with the sea
OWN, MOST_LAYERS = len(MATERIALS), 16
LIGHT = np.array([-0.5, 0.5, np.sqrt(0.5)])          # east, north, up: from the north-west, 45 degrees high
SHADE, FLAT = 0.3, 0.9             # light that reaches every slope; brightness of flat ground, which leaves room for slopes in the light


RIM_MM, WALL_MM = 0.2, 0.03        # squares the rounded edge is made of; how far a drawn coast may be from the real one
OTHERS_MM = 0.15                   # the same for the lines that show the other tiles


class TilePicture(NamedTuple):
    """Places are mm on the print from the tile's south-west corner, x east, y north."""
    material: np.ndarray           # number in MATERIALS for each pixel, north up
    heights: np.ndarray            # of the land in metres, at the points of the tiler's lattice, north up; goes on past the coast
    lattice: np.ndarray            # x, y of its first point (north-west), distance between its columns and rows
    walls: np.ndarray              # along the edge of the land, n x 2 ends x (x, y, metres); the land is on the left
    sides: np.ndarray              # along the edge of the tile, n x 2 ends x (x, y, mm past the outermost border); the tile is on the left
    rim: np.ndarray                # points of the rounded edge: x, y, mm past the outermost border, direction away from it (x, y)
    rim_squares: np.ndarray        # n x 4 numbers of such points
    sea: np.ndarray                # triangles of all that is flat at sea level, under the land too: n x 3 x (x, y)
    back: np.ndarray               # triangles of the underside, n x 3 x (x, y, z): the flat back, and the ends of holes and pockets
    back_walls: np.ndarray         # of holes and pockets, and above a pocket that is open at the side: n x 2 corners x (x, y, z), opposite ones
    marks: np.ndarray              # triangles of those of number and north arrow on the back that are switched on: n x 3 x (x, y)
    others: np.ndarray             # pieces of line along the outermost border and between the tiles, without this one's own: n x 2 ends x (x, y)
    posts: np.ndarray              # where a seam between two tiles ends, at the outermost border or at other seams, not on this tile: n x (x, y)
    base_mm: float                 # thickness up to the sea, or to the rim with raise_mm
    rim_mm: float                  # width of the rounded edge, 0 = none
    wall_colour_mm: float          # how far the colour on top runs down a wall
    pixel_mm: float
    highest_m: float               # highest land in the tile
    mm_per_m: float                # print height of a metre without exaggeration
    step_mm: float                 # what all land is raised by
    coast: np.ndarray              # for each of `walls`: True = it faces the sea (colour down to it), False = a seam (colour wall_colour_mm down)
    top_m: float = 0.0             # the whole map's highest land, which HEIGHT_CURVE leaves where it is; 0 = none
    curve: float = 1.0             # HEIGHT_CURVE the heights are bent by; read_tile leaves them straight, bent() bends them
    layers: np.ndarray = np.empty(0, dtype=str)      # a graph's paint layers: names of the materials OWN, OWN + 1, ...
    raise_mm: float = 0.0          # the map lies this much above its flat rim, which is at base_mm; `sea` is then only the map's, without the rim
    flat: np.ndarray = np.empty((0, 3, 2), dtype=np.float32)       # with raise_mm: triangles of that rim, n x 3 x (x, y)
    raised: np.ndarray = np.empty((0, 2, 2), dtype=np.float32)     # with raise_mm: edge of the raised part, n x 2 ends x (x, y); it is on the left

    def highest_mm(self, exaggeration):
        """How far the highest land rises above the sea on the print."""
        return self.highest_m * self.mm_per_m * exaggeration + self.step_mm if self.highest_m > 0 else 0.0

    def bent(self, power):
        """The same tile with its heights bent by HEIGHT_CURVE = power (from straight ones), as the tiler does it."""
        if power == self.curve:
            return self
        if self.curve != 1:
            raise ValueError("bent() starts from straight heights")
        bend = lambda z: curve(z, power, self.top_m)
        walls = self.walls.copy()
        walls[..., 2] = bend(walls[..., 2])
        return self._replace(heights=bend(self.heights), walls=walls, highest_m=float(bend(np.float32(self.highest_m))), curve=power)

    @property
    def materials(self):
        """Name of each material: a setting, or the node of a layer."""
        return MATERIALS + tuple(map(str, self.layers))

    @property
    def size_mm(self):
        return self.material.shape[1] * self.pixel_mm, self.material.shape[0] * self.pixel_mm


class LayoutPicture(NamedTuple):
    """All sheets of the layout, where they go behind the tiles. Places are mm on the print from the south-west corner of the map, x east, y north."""
    faces: np.ndarray              # triangles of the sheets, n x 3 x (x, y)
    edges: np.ndarray              # all their edges, those of holes too: n x 2 ends x (x, y); the sheet is on the left
    outlines: np.ndarray           # only those around each sheet
    others: np.ndarray             # of all tiles: see TilePicture
    posts: np.ndarray
    base_mm: float                 # thickness of the tiles up to the sea
    width_mm: float
    height_mm: float
    sheets: int

    @property
    def size_mm(self):
        return self.width_mm, self.height_mm


class KeysPicture(NamedTuple):
    """The keys of the bow-tie connectors on the plates they are printed on, side by side, in mm. Those that go with the layout are as thick as that."""
    faces: np.ndarray              # as in LayoutPicture: the keys for the tiles
    edges: np.ndarray
    outlines: np.ndarray
    layout_faces: np.ndarray       # the same for those of the layout
    layout_edges: np.ndarray
    layout_outlines: np.ndarray
    others: np.ndarray             # the edges of the plates
    high_mm: float                 # thickness of those for the tiles
    width_mm: float
    height_mm: float
    tile_keys: int
    layout_keys: int
    plates: int

    @property
    def size_mm(self):
        return self.width_mm, self.height_mm


def _near(cfg, path, window):
    """The polygons of a file inside the window, cut to it."""
    where = gpd.GeoSeries([shapely.segmentize(window, max(window.length / 100, 1.0))], crs=cfg.CRS)        # its sides can be curves in the file's projection
    g = gpd.read_file(path, bbox=where).to_crs(cfg.CRS).geometry
    g = shapely.make_valid(np.asarray(g[g.notna() & ~g.is_empty].values, dtype=object))
    g = shapely.get_parts(shapely.get_parts(shapely.clip_by_rect(g, *window.bounds)))                      # twice: a collection can hold multipolygons
    return g[(shapely.get_type_id(g) == 3) & ~shapely.is_empty(g)]


def _between(a, xs, ys, x, y):
    """Values of the lattice a (rows at ys, columns at xs, evenly spaced) at the crossings of y and x, straight between its points."""
    def place(at, known):
        f = np.clip((at - known[0]) / (known[1] - known[0]), 0, len(known) - 1)
        i = np.minimum(f.astype(int), len(known) - 2)
        return i, (f - i).astype(np.float32)
    (j, v), (i, u) = place(y, ys), place(x, xs)
    rows = a[j] * (1 - v)[:, None] + a[j + 1] * v[:, None]
    return rows[:, i] * (1 - u) + rows[:, i + 1] * u


def _at(a, xs, ys, x, y):
    """Like _between, for single points."""
    f, g = (np.clip((at - known[0]) / (known[1] - known[0]), 0, len(known) - 1) for at, known in ((x, xs), (y, ys)))
    i, j = np.minimum(f.astype(int), len(xs) - 2), np.minimum(g.astype(int), len(ys) - 2)
    u, v = f - i, g - j
    return (a[j, i] * (1 - u) + a[j, i + 1] * u) * (1 - v) + (a[j + 1, i] * (1 - u) + a[j + 1, i + 1] * u) * v


def _edge(polygons, longest):
    """Their outlines in pieces no longer than that: n x 2 ends x (x, y), the inside on the left."""
    out = [np.empty((0, 2, 2))]
    for p in shapely.get_parts(polygons):
        if p.geom_type == "Polygon" and not p.is_empty:
            for ring in shapely.get_rings(shapely.segmentize(shapely.geometry.polygon.orient(p), longest)):
                c = shapely.get_coordinates(ring)
                out.append(np.stack([c[:-1], c[1:]], axis=1))
    return np.concatenate(out)


def _pieces(edge, longest):
    """The same, cut into pieces no longer than that."""
    n = np.maximum(np.ceil(np.hypot(*(edge[:, 1] - edge[:, 0]).T) / longest), 1).astype(int)
    i = np.repeat(np.arange(len(edge)), n)
    k = np.arange(len(i)) - np.repeat(np.cumsum(n) - n, n)
    a, ab = edge[i, 0], edge[i, 1] - edge[i, 0]
    return np.stack([a + ab * (k / n[i])[:, None], a + ab * ((k + 1) / n[i])[:, None]], axis=1)


def _nearest(edge, p):
    """The nearest place on these pieces of line to each of the points p."""
    _, i = shapely.STRtree(shapely.linestrings(edge)).query_nearest(shapely.points(p), all_matches=False)
    a, ab = edge[i, 0], edge[i, 1] - edge[i, 0]
    t = np.clip(((p - a) * ab).sum(axis=1) / np.maximum((ab * ab).sum(axis=1), 1e-12), 0, 1)
    return a + t[:, None] * ab


def _rim(tile, border, mm):
    """(points, squares) of the rounded edge, the part of the tile outside the outermost border: squares whose corners are moved onto its outlines where
    they lie past them. Points: x, y, distance from the border, direction away from it."""
    ring = tile.difference(border)
    if ring.is_empty or ring.area < (0.01 * mm) ** 2:
        return np.empty((0, 5)), np.empty((0, 4), dtype=np.uint32)
    s, (x0, y0, x1, y1) = RIM_MM * mm, tile.bounds
    shape = int(np.ceil((y1 - y0) / s)) + 2, int(np.ceil((x1 - x0) / s)) + 2
    left, top = x0 - s, y1 + s
    row, col = np.nonzero(rasterize([ring], out_shape=shape, transform=from_origin(left, top, s, s), all_touched=True, dtype="uint8"))
    corners = np.stack([(row + j) * (shape[1] + 1) + col + i for j, i in ((0, 0), (1, 0), (1, 1), (0, 1))], axis=1)
    used, squares = np.unique(corners, return_inverse=True)
    p = np.stack([left + used % (shape[1] + 1) * s, top - used // (shape[1] + 1) * s], axis=1)
    outside = ~shapely.intersects_xy(tile, p)
    p[outside] = _nearest(_edge(tile, np.inf), p[outside])
    at_border = _nearest(_edge(border, np.inf), p)
    away = p - at_border
    inland = shapely.contains_xy(border, p)
    p[inland], away[inland] = at_border[inland], -away[inland]
    far = np.hypot(*away.T)
    return np.column_stack([p, np.where(inland, 0, far), away / np.maximum(far, 1e-9)[:, None]]), squares.reshape(-1, 4).astype(np.uint32)


def _triangles(polygons):
    """n x 3 x (x, y)"""
    return shapely.get_coordinates(shapely.get_parts(shapely.constrained_delaunay_triangles(polygons))).reshape(-1, 4, 2)[:, :3]


def _underside(tile, flat, cuts, base_mm, mm):
    """(sides that go all the way down, back, back_walls) of TilePicture, in metres, heights in mm. cuts: [(polygon, depth)], holes and pockets."""
    def level(g, z):
        t = _triangles(g)
        return np.dstack([t, np.full(t.shape[:2], z)])
    line, tol = tile.boundary, 0.001 * mm
    shapely.prepare(line)

    def at_edge(edge):
        return shapely.dwithin(line, shapely.points(edge.mean(axis=1)), tol)

    def walls(edge, z0, z1):
        return np.dstack([edge, np.tile([z0, z1], (len(edge), 1))])
    cuts = [(g, depth) for p, depth in cuts if (g := p.intersection(tile)).area > 0]
    whole = shapely.union_all([g for g, _ in cuts]).buffer(tol)      # a hair more: rounding would leave a thin wall across a pocket that is open at the side
    back, sides = [level(flat.difference(whole), 0.0)], _edge(tile.difference(whole), np.inf)
    out = []
    for g, depth in cuts:
        edge = _edge(g, np.inf)
        open_ = at_edge(edge)
        back.append(level(g, depth))
        out += [walls(edge[~open_][:, ::-1], 0.0, depth), walls(edge[open_], depth, base_mm)]
    return sides[at_edge(sides)], np.concatenate(back), np.concatenate(out) if out else np.empty((0, 2, 3))


def _other_tiles(areas, idx, border, mm):
    """(others, posts) of TilePicture, in metres. idx None: of all tiles."""
    parts = {i: g.intersection(border) for i, g in areas.items() if g is not None and not g.is_empty}
    own = parts[idx].boundary.buffer(2 * OTHERS_MM * mm) if idx is not None else shapely.Polygon()
    every = shapely.line_merge(shapely.union_all([g.boundary for g in parts.values() if not g.is_empty], grid_size=0.01 * mm))
    ends = [c[k] for c in map(shapely.get_coordinates, shapely.get_parts(every)) if len(c) for k in (0, -1)]
    places, n = np.unique(np.round(np.reshape(ends, (-1, 2)) / (0.02 * mm)), axis=0, return_counts=True)
    posts = places[n != 2] * 0.02 * mm                               # two: just where the line round a tile begins, or goes on
    posts = posts[~shapely.intersects_xy(own, posts)]
    lines = every.difference(own)
    out = [np.empty((0, 2, 2))]
    for line in shapely.get_parts(shapely.simplify(shapely.line_merge(lines), OTHERS_MM * mm)):
        if line.geom_type == "LineString" and line.length > 4 * OTHERS_MM * mm:
            c = shapely.get_coordinates(line)
            out.append(np.stack([c[:-1], c[1:]], axis=1))
    return np.concatenate(out), posts


def read_tile(cfg, name):
    """TilePicture of one tile, given by its name in the grid or the name of its file."""
    from tiler.core import build_tiles as tiler                     # not for the app, which only draws: it is big, and can't be loaded without a console
    tiler.input_files(cfg)                                          # stops if one isn't there
    job = tiler.load_grid(cfg)
    idx = tiler.pick_tiles(job, [name])[0]
    tiler._load_outline(cfg, job)
    tile = job.areas[idx].intersection(job.outline_union) if job.areas.get(idx) is not None else None
    if tile is None or tile.is_empty or not job.areas[idx].intersects(job.border_union):
        raise SystemExit("There is nothing to build in this tile: it lies outside the outermost border")
    x0, y0, x1, y1 = tile.bounds
    with rasterio.open(cfg.DEM_PATH) as src:
        z, any_valid, xs, ys, z_land, land_ok = tiler.read_dem_lattice(cfg, src, x0, y0, x1, y1)
    if not any_valid:
        raise SystemExit("There is nothing to build in this tile: the DEM has no data there")

    pixel_mm = max(PIXEL_MM, max(x1 - x0, y1 - y0) / cfg.MM_TO_M / MAX_PIXELS)
    pixel = pixel_mm * cfg.MM_TO_M
    shape = max(1, int(np.ceil((y1 - y0) / pixel))), max(1, int(np.ceil((x1 - x0) / pixel)))
    x, y = x0 + (np.arange(shape[1]) + 0.5) * pixel, y1 - (np.arange(shape[0]) + 0.5) * pixel

    def inside(polygons):
        polygons = [p for p in polygons if p is not None and not p.is_empty]
        if not polygons:
            return np.zeros(shape, dtype=bool)
        return rasterize(polygons, out_shape=shape, transform=from_origin(x0, y1, pixel, pixel), dtype="uint8").astype(bool)

    # the land, as in the tiler's build() and _process_tile()
    unmapped, terrain = None, tiler.terrain_box(cfg)
    if cfg.LAND_MASK_PATH:
        window = box(xs[0], ys[-1], xs[-1], ys[0]).buffer(abs(xs[1] - xs[0]), join_style=2)
        mask = shapely.union_all(_near(cfg, cfg.LAND_MASK_PATH, window))
        if cfg.UNMAPPED_PATH:
            unmapped = _near(cfg, cfg.UNMAPPED_PATH, window)
            if len(unmapped):                                       # close hairline gaps along the shared border
                eps = 0.01 * cfg.MM_TO_M
                mask = mask.union(shapely.union_all(unmapped)).buffer(eps, join_style=2).buffer(-eps, join_style=2)
        mask = tiler.polys_only(mask if terrain is None else mask.intersection(terrain))
        z, _, _, land_in, _ = tiler.apply_land_mask(cfg, z, xs, ys, mask, z_land, land_ok)
    z = np.where(z <= cfg.SEA_THRESHOLD_M, 0.0, z).astype(np.float32)
    if cfg.LAND_MASK_PATH:
        if land_in.any():                                           # continued out to sea: the coast is a wall, not a slope
            z, known = tiler._extrapolate_into(z, ~land_in, tiler.FLAT_BAND_RINGS)
            z = np.where(known, z, np.float32(0.0))
        land = inside([mask])
    else:
        land = _between(z, xs, ys, x, y) > 0
    in_tile = inside([tile])
    flat = tiler.polys_only(tile.intersection(job.border_union))      # the tile without its rounded edge, where there is no land
    land &= inside([flat])

    material = np.where(land, LAND, np.where(in_tile, SEA, 0)).astype("uint8")
    if cfg.OUTPUT_FORMAT != "stl":                                  # painting only exists there
        drawn_there = np.zeros(shape, dtype=bool)                   # layers drawn on unmapped land too: the unmapped colour leaves them be
        for la in cfg.PAINT:
            g = _near(cfg, la.path, box(x0, y0, x1, y1))
            if la.min_width_mm > 0 and len(g):
                r, whole = la.min_width_mm / 2 * cfg.MM_TO_M, shapely.union_all(g)
                g = [whole, whole.difference(whole.buffer(-r).buffer(r)).buffer(r)]
            here = land & inside(g)
            if la.in_unmapped:
                drawn_there |= here
            material[here] = la.material
        if cfg.UNMAPPED_PATH:
            g = unmapped if unmapped is not None else _near(cfg, cfg.UNMAPPED_PATH, box(x0, y0, x1, y1))
            material[land & inside(g) & ~drawn_there] = UNMAPPED
    else:
        material[land] = UNPAINTED

    # its shape, in metres
    mm = cfg.MM_TO_M
    if cfg.LAND_MASK_PATH:
        ground = mask.intersection(flat)
    else:
        ground = shapely.union_all([shapely.geometry.shape(g) for g, _ in shapes(land.astype("uint8"), mask=land, transform=from_origin(x0, y1, pixel, pixel))])
    walls = _edge(tiler.polys_only(ground).simplify(WALL_MM * mm), abs(xs[1] - xs[0]))
    walls = np.dstack([walls, np.maximum(_at(z, xs, ys, walls[..., 0], walls[..., 1]), 0)])
    d = walls[:, 1, :2] - walls[:, 0, :2]                              # the land is on the left: a step to the right leads out of it,
    d = d / np.maximum(np.hypot(*d.T), 1e-9)[:, None]                   # into the tile's sea (a coast, as the tiler's paint_walls says) or out of the tile (a seam)
    out = walls[:, :, :2].mean(axis=1) + np.column_stack([d[:, 1], -d[:, 0]]) * (0.1 * mm)
    coast = shapely.contains_xy(tile, out[:, 0], out[:, 1]) if len(walls) else np.zeros(0, dtype=bool)
    rim_mm = bullnose_levels(cfg)[1] if cfg.BULLNOSE_ENABLED else 0.0
    tiler._load_holes(cfg, job)
    job.dovetail_pockets = bowtie_pockets(cfg, job.grid, load_bowties(cfg))[0] if cfg.BOWTIES_PATH else {}
    cuts = [(p, cfg.DOVETAIL_HEIGHT_MM) for p in job.dovetail_pockets.get(idx, [])]
    cuts += [(p, cfg.MOUNT_HOLE_DEPTH_MM) for p in mount_circles(cfg, job.mount_points, tile, cfg.MOUNT_HOLE_DIAMETER_MM)]
    sides, back, back_walls = _underside(tile, flat, cuts, cfg.BASE_MM, mm)
    sides = _pieces(sides, (RIM_MM if rim_mm else 5) * mm)
    local = tiler.to_local_mm(cfg, tiler.polys_only(tile), x0, y0)
    turn, shift = tiler.min_mbr_frame(local)
    marks, _ = tiler.marks_mm(cfg, job, idx, flat, local, turn, shift, x0, y0, tiler.tile_label(job, idx))
    marks = _triangles(marks) * mm + (x0, y0) if marks is not None else np.empty((0, 3, 2))
    ends, past = sides.reshape(-1, 2), np.zeros(sides.shape[:2])
    if rim_mm:
        past = np.hypot(*(ends - _nearest(_edge(job.border_union, np.inf), ends)).T)
        past = np.where(shapely.contains_xy(job.border_union, ends), 0, np.minimum(past / mm, rim_mm)).reshape(sides.shape[:2])
        outer = (past > rim_mm - 0.01).all(axis=1)                  # the outer edge itself, which is no wall but a line
        sides, past = sides[~outer], past[~outer]
    rim, squares = _rim(tile, job.border_union, mm) if rim_mm else (np.empty((0, 5)), np.empty((0, 4), dtype=np.uint32))
    map_part = tiler.polys_only(flat.intersection(terrain)) if cfg.RAISE_MM else flat
    around = _triangles(tiler.polys_only(flat.difference(terrain))) if cfg.RAISE_MM else np.empty((0, 3, 2))
    raised = _edge(map_part, np.inf) if cfg.RAISE_MM else np.empty((0, 2, 2))
    sea = _triangles(map_part.simplify(0.01 * mm))

    others, posts = _other_tiles(job.areas, idx, job.border_union, mm)

    def on_print(a, *more):                                         # y as the pixels count it: their last row can reach a little past the tile
        return np.concatenate([(a[..., :1] - x0) / mm, shape[0] * pixel_mm - (y1 - a[..., 1:2]) / mm, a[..., 2:], *more], axis=-1).astype(np.float32)
    rim[:, 2] = np.minimum(rim[:, 2] / mm, rim_mm)
    heights = _between(z, xs, ys, x, y)[land]
    return TilePicture(material, z, np.array([(xs[0] - x0) / mm, shape[0] * pixel_mm - (y1 - ys[0]) / mm, (xs[1] - xs[0]) / mm, (ys[0] - ys[1]) / mm]),
                       on_print(walls), on_print(sides, past[..., None]), on_print(rim), squares, on_print(sea),
                       on_print(back), on_print(back_walls), on_print(marks),
                       on_print(others), on_print(posts), cfg.BASE_MM, float(rim_mm),
                       cfg.WALL_COLOR_DEPTH_MM, pixel_mm, float(heights.max()) if heights.size else 0.0, 1 / mm, cfg.COAST_STEP_MM, coast,
                       tiler.map_top(cfg) or 0.0,
                       layers=np.array([la.key for la in cfg.PAINT if la.material >= OWN], dtype=str),
                       raise_mm=float(cfg.RAISE_MM or 0), flat=on_print(around), raised=on_print(raised))      # heights straight: HEIGHT_CURVE is put on when drawing, like VERT_EXAG


def _flat(shapes):
    """(faces, edges, outlines) of flat things with straight walls: see LayoutPicture."""
    nothing = [np.empty((0, 2, 2))]
    return (np.concatenate([np.empty((0, 3, 2))] + [_triangles(g) for g in shapes]), np.concatenate(nothing + [_edge(g, np.inf) for g in shapes]),
            np.concatenate(nothing + [_edge(shapely.polygons(shapely.get_exterior_ring(shapely.get_parts(g))), np.inf) for g in shapes]))


def read_keys(cfg):
    from tiler.core import build_tiles as tiler                     # as in read_tile
    sets = tiler.keys_on_plates(cfg)
    if not sets:
        raise SystemExit("There is nothing to build: no connector joins two tiles")
    n = sum(len(plates) for _, _, _, plates in sets)
    bed_w, bed_d = (max(s[i] for s in sets) for i in (0, 1))
    places = np.array([tiler._plate_origin(i, n, bed_w, bed_d) for i in range(n)])          # like in Bambu Studio, those for the layout last
    places -= places.min(axis=0)
    keys, beds, i = {True: [], False: []}, [], 0
    for w, d, thick, plates in sets:
        for plate in plates:
            beds.append(box(0, 0, w, d) if not places[i].any() else shapely.transform(box(0, 0, w, d), lambda p: p + places[i]))
            keys[thick is not None] += [shapely.transform(k, lambda p: p + places[i]) for k in plate]
            i += 1
    _, _, right, top = shapely.total_bounds(beds)
    return KeysPicture(*(a.astype(np.float32) for a in (*_flat(keys[True]), *_flat(keys[False]), _edge(beds, np.inf))),
                       max([s[2] for s in sets if s[2] is not None], default=0.0), float(right), float(top), len(keys[True]), len(keys[False]), n)


def read_layout(cfg):
    from tiler.core import build_tiles as tiler                     # as in read_tile
    job, shapes = tiler.layout_shapes(cfg)
    if not shapes:
        raise SystemExit("There is nothing to build: the layout border is in no grid cell")
    mm = cfg.MM_TO_M
    sheets = []
    for area, turn, corner, _note in shapes.values():               # back to where it lies on the map
        c, s = np.cos(-turn), np.sin(-turn)
        sheets.append(shapely.transform(area, lambda p: p @ np.array([[c, s], [-s, c]]) * mm + corner))
    others, posts = _other_tiles(job.areas, None, job.border_union, mm)
    faces, edges, around = _flat(sheets)
    every = np.concatenate([edges.reshape(-1, 2), others.reshape(-1, 2)])
    corner = every.min(axis=0)
    w, h = np.ptp(every, axis=0) / mm
    return LayoutPicture(*(((a - corner) / mm).astype(np.float32) for a in (faces, edges, around, others, posts)), cfg.BASE_MM, float(w), float(h), len(sheets))


def layout_picture(layout, sheet, line):
    """Like picture(), of LayoutPicture or KeysPicture, in these two colours."""
    faces, outlines = layout.faces, layout.outlines
    if isinstance(layout, KeysPicture):
        faces, outlines = np.concatenate([faces, layout.layout_faces]), np.concatenate([outlines, layout.layout_outlines])
    (w, h), pixel = layout.size_mm, max(layout.size_mm) / MAX_PIXELS
    how = dict(out_shape=(int(np.ceil(h / pixel)), int(np.ceil(w / pixel))), transform=from_origin(0, h, pixel, pixel), dtype="uint8")
    what = rasterize(shapely.polygons(faces), **how)
    what[rasterize(shapely.linestrings(np.concatenate([outlines, layout.others])), all_touched=True, **how) > 0] = 2
    return np.array([(0, 0, 0, 0), (*sheet, 255), (*line, 255)], dtype="uint8")[what]


def picture(tile, colours, exaggeration):
    """The tile from above in colour, lit from the north-west: an array of RGBA pixels, see-through outside it. colours: {name in tile.materials: (r, g, b)}.
    Slopes are as steep as on the print, so a flat map looks flat."""
    table = np.array([colours.get(m, (128, 128, 128)) for m in tile.materials], dtype=np.float32)
    left, top, dx, dy = tile.lattice
    h, w = tile.material.shape
    x, y = (np.arange(w) + 0.5) * tile.pixel_mm, (h - np.arange(h) - 0.5) * tile.pixel_mm
    xs, ys = left + np.arange(tile.heights.shape[1]) * dx, top - np.arange(tile.heights.shape[0]) * dy
    land = tile.material > SEA
    n, e = (np.where(land, _between(a, xs, ys, x, y), 0) for a in np.gradient(tile.heights * np.float32(tile.mm_per_m * exaggeration), -dy, dx))
    lit = (-e * LIGHT[0].astype(np.float32) - n * LIGHT[1].astype(np.float32) + LIGHT[2].astype(np.float32)) / np.sqrt(e * e + n * n + 1)
    light = (SHADE + (1 - SHADE) * np.maximum(lit, 0)) * np.float32(FLAT / (SHADE + (1 - SHADE) * LIGHT[2]))
    out = np.empty((*tile.material.shape, 4), dtype="uint8")
    for i in range(3):
        out[..., i] = np.minimum(table[:, i][tile.material] * light, 255)
    out[..., 3] = np.where(tile.material, 255, 0)
    return out


def save(tile, path):
    with open(path, "wb") as f:                                     # a file, or numpy adds an ending of its own
        np.savez(f, **tile._asdict())


def load(path):
    with np.load(path) as f:
        kind = LayoutPicture if "sheets" in f else KeysPicture if "plates" in f else TilePicture
        return kind(*(f[k] if f[k].ndim else f[k].item() for k in kind._fields if k in f))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Work out what a tile will look like, without building it.")
    ap.add_argument("folder", help="the folder of a node project")
    ap.add_argument("--node", required=True, help="its Build Tiles node")
    ap.add_argument("--tile", required=True, help="its name in the grid, or the name of its file (3 or tile_03), or layout, or bowties")
    ap.add_argument("--out", required=True, help="file to write (.npz)")
    ap.add_argument("--events", action="store_true", help="accepted like in the other commands; there is nothing to tell")
    a = ap.parse_args(argv)
    utf8_output()
    from tiler.core.nodes.tiles import graph_config                    # here: the nodes use this module
    cfg = graph_config(Path(a.folder).resolve(), a.node)
    save(read_layout(cfg) if a.tile == LAYOUT else read_keys(cfg) if a.tile == KEYS else read_tile(cfg, a.tile), a.out)


if __name__ == "__main__":
    main()
