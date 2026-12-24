"""Builds the print tiles of one map: one 3MF (or STL) per tile of the grid. Run by the node Build Tiles (nodes/tiles.py), which makes its
Config from the graph:

    python -m tiler.core.graph <project> --to build_tiles                # every tile that isn't there yet
    python -m tiler.core.graph <project> --to build_tiles --tiles 3 7    # only these, also if they are there but out of date

What each finished tile was built with is recorded next to the tiles' folder, in OUTPUT_FOLDER.built.json."""
import gc
import hashlib
import json
import re
import contextlib
import os
import sys
import time
import shutil
import threading
import traceback
import multiprocessing
import multiprocessing.connection
from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np
import pandas as pd
import rasterio
from rasterio.windows import Window
import geopandas as gpd
import shapely
from shapely.affinity import translate, scale as shp_scale, rotate as shp_rotate
from shapely.geometry import Polygon, MultiPolygon, GeometryCollection, box
from shapely.geometry.polygon import orient
from shapely.ops import linemerge
import trimesh
from matplotlib.textpath import TextPath
from matplotlib.font_manager import FontProperties
try:
    import manifold3d as m3d
except Exception:
    m3d = None
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import NamedTuple

from tiler.core import common
from tiler.core.common import KEYS, LAYOUT, crs_label, file_bytes_id, map_extent_m, vector_id
from tiler.core import filaments, relief
from tiler.core.config import IN_UNMAPPED, SLICERS, UNMAPPED_CUT
from tiler.core.layout import (BULLNOSE_ANGLE_DEG, bowtie_pockets, key_shapes, load_bowties, _rot_bounds, _rot_cs, _tpl_values, best_plate_angle, bullnose_levels, dual_zone_x,
                               grid_clip_box, load_mount_points, load_outline, mount_circles, template_bed_size, tile_areas, tower_box,
                                unprinted_parts_mm2)
from tiler.core import layout

# ---------------------------------------------------------------- console output
# info(): always shown. detail(): only with VERBOSE = true. warn(): always shown, each distinct message once.
# Only the main process prints; a tile's messages come back from the workers with its result (see captured()).
# While a progress bar is on screen, messages are printed above it and the bar is redrawn underneath.
_IS_MAIN = multiprocessing.current_process().name == "MainProcess"
_TTY = sys.stdout is not None and sys.stdout.isatty()     # None: a worker of an app started without a console (pythonw)
_VERBOSE = False                                 # show detail() messages; set by build() from the config
_BAR = None                                      # the progress bar currently on screen
_STEP = None                                     # [text, interrupted] of a step() line still waiting for its "done"
_SEEN_WARN = set()
_CAPTURE = None                                  # list collecting ("warn"|"detail", msg) inside captured(); None = print as usual


_TELL = None                                     # where tell() sends what it is told: None = nowhere, the app didn't ask (--events)


def speak(events=False):
    """Let this process print, though it isn't the main one: the process of a node. events: also tell the app."""
    global _IS_MAIN, _TTY, _TELL
    _IS_MAIN, _TTY, _TELL = True, sys.stdout.isatty(), _tell_app if events else None


def tell(**what):
    """Something for the app to know. What a worker has to say goes through the main process, which writes it for the app (_tell_app)."""
    if _TELL is not None:
        _TELL(what)


def _tell_app(what):
    """One line for the app: \\x1e (the 'record separator' of JSON text sequences), then JSON; like event() in prep_tools.py."""
    sys.stdout.write("\x1e" + json.dumps(what) + "\n")
    sys.stdout.flush()


def _can_print(s):
    try:
        s.encode(sys.stdout.encoding or "ascii")
        return True
    except Exception:
        return False


_BAR_FULL, _BAR_EMPTY = ("█", "░") if _can_print("█░") else ("#", "-")


def _fmt_dur(s):
    s = int(round(s))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{s % 3600 // 60:02d}m"


def _emit(msg):
    if not _IS_MAIN:
        return
    if _BAR is not None:
        _BAR._clear()
    if _STEP is not None and _TTY and not _STEP[1]:
        print()                                  # end the half-written "Loading ..." line first
        _STEP[1] = True
    print(msg, flush=True)
    if _BAR is not None:
        _BAR._draw(force=True)


def info(msg):
    _emit(msg)


def detail(msg):
    if _CAPTURE is not None:
        _CAPTURE.append(("detail", msg))
        return
    if _VERBOSE:
        _emit(msg)


def warn(msg, once=True):
    if _CAPTURE is not None:
        _CAPTURE.append(("warn", msg))
        return
    if once:
        if msg in _SEEN_WARN:
            return
        _SEEN_WARN.add(msg)
    _emit(f"WARNING: {msg}")


@contextlib.contextmanager
def captured(warns, details):
    """Collect warn()/detail() messages into the given lists instead of printing them (worker processes cannot print, so a tile
    hands its messages back with its result and the main process prints them under the tile's name)."""
    global _CAPTURE
    prev, _CAPTURE = _CAPTURE, []
    try:
        yield
    finally:
        got, _CAPTURE = _CAPTURE, prev
        for kind, m in got:
            (warns if kind == "warn" else details).append(m.strip())


class step:
    """with step("Loading land mask"): ...  ->  'Loading land mask ... done (3s)' on one line."""
    def __init__(self, text):
        self.text = text

    def __enter__(self):
        global _STEP
        self.t0 = time.time()
        if _IS_MAIN:
            tell(event="step", text=self.text)
        if _IS_MAIN and _TTY:
            print(f"{self.text} ...", end="", flush=True)
        _STEP = [self.text, False]
        return self

    def __exit__(self, exc_type, *_):
        global _STEP
        interrupted = _STEP[1]
        _STEP = None
        if not _IS_MAIN or exc_type is not None:
            if _IS_MAIN and _TTY and not interrupted:
                print()
            return False
        done = f"done ({_fmt_dur(time.time() - self.t0)})"
        if _TTY and not interrupted:
            print(f" {done}", flush=True)
        else:
            print(f"{self.text} ... {done}", flush=True)
        return False


class Progress:
    """Single-line progress bar: label |█████░░░░░| 12/40  ~3m10s left  tile_07. Only drawn on a real terminal;
    when output goes to a file only the closing summary line is written."""
    def __init__(self, total, label):
        self.total, self.label, self.n, self.cur = max(int(total), 0), label, 0, ""
        self.t0 = self._last = time.time()
        self._len = 0

    def __enter__(self):
        global _BAR
        if _IS_MAIN:
            _BAR = self
            self._draw(force=True)
        return self

    def __exit__(self, exc_type, *_):
        global _BAR
        if _BAR is self:
            if _TTY:
                self._draw(force=True)
                print(flush=True)
            elif exc_type is None:
                print(f"{self.label}: {self.n}/{self.total} in {_fmt_dur(time.time() - self.t0)}", flush=True)
            _BAR = None
        return False

    def set(self, current):
        self.cur = current
        self._draw()

    def update(self, n=1, current=None):
        self.n += n
        if current is not None:
            self.cur = current
        self._draw(force=self.n >= self.total)
        if _IS_MAIN and _BAR is self:
            tell(event="progress", label=self.label, done=self.n, total=self.total)

    def _line(self):
        el = time.time() - self.t0
        if 0 < self.n < self.total:
            when = f"~{_fmt_dur(el / self.n * (self.total - self.n))} left"
        else:
            when = _fmt_dur(el)
        cols = shutil.get_terminal_size((100, 20)).columns
        head = f"{self.label} "
        tail = f" {self.n}/{self.total}  {when}" + (f"  {self.cur}" if self.cur else "")
        width = max(10, min(40, cols - len(head) - len(tail) - 3))
        fill = int(round(width * (self.n / self.total if self.total else 1.0)))
        return (head + "|" + _BAR_FULL * fill + _BAR_EMPTY * (width - fill) + "|" + tail)[:cols - 1]

    def _clear(self):
        if _TTY and self._len:
            sys.stdout.write("\r" + " " * self._len + "\r")
            self._len = 0

    def _draw(self, force=False):
        if not (_TTY and _IS_MAIN and _BAR is self):
            return
        now = time.time()
        if not force and now - self._last < 0.1:
            return
        self._last = now
        line = self._line()
        sys.stdout.write("\r" + line + " " * max(0, self._len - len(line)))     # pad over a longer previous line (no ANSI codes: some consoles print them as text)
        sys.stdout.flush()
        self._len = len(line)


def progress_iter(items, label, name=None):
    """Iterate over items with a progress bar; name(item) -> text shown beside the bar while that item is worked on."""
    items = list(items)
    with Progress(len(items), label) as bar:
        for it in items:
            if name is not None:
                bar.set(name(it))
            yield it
            bar.update(1)


# Colouring: every tile is ONE mesh. The object's default filament is the sea (BAMBU_SEA_FILAMENT). Everything above sea level is then
# PAINTED per triangle (paint_color), each layer over the one before:
#   stone (LAND_BASE_FILAMENT, every face above sea level, walls included) -> the layers of cfg.PAINT, in that order -> unmapped land
# (tiles only; never the layout templates or the dovetail keys). Faces that cross sea level are first cut exactly at sea level, so the
# stone paint starts on the sea-level layer boundary. The land modifier box only sets the top surface pattern / wall order, not the colour.

def paint_code(filament):
    """Bambu/Prusa TriangleSelector encoding of ONE un-split triangle painted with filament slot n (n = 1..18), as written in
    paint_color=\"...\". Nibbles are stored last-first: slots 1, 2 -> one nibble (n << 2); slot n >= 3 -> an 'extended' marker
    nibble C plus a second nibble (n - 3), i.e. 3 -> '0C', 4 -> '1C', 6 -> '3C', 7 -> '4C'."""
    return format(filament << 2, "X") if filament < 3 else f"{filament - 3:X}C"


# Full TriangleSelector format (checked against a Studio-painted sample): paint_color is a bit stream, written as hex with the LAST nibble
# first, bits taken LSB-first within each nibble. One node, depth first:
#   2 bits  number of split sides (0 = leaf; 3 = split into 4 children; 1 and 2 are only used by Studio's own conforming splits)
#   split : 2 bits special side (0 here), then the children in REVERSE order (child 3, 2, 1, 0)
#   leaf  : state 0..2 in 2 bits, or '11' + 4 bits (state - 3) for states 3..18. State = filament slot, 0 = unpainted.
# A 4-way split of triangle (a, b, c) with midpoints m_ab, m_bc, m_ca gives children
#   0: (a, m_ab, m_ca)   1: (m_ab, b, m_bc)   2: (m_bc, c, m_ca)   3: (m_ab, m_bc, m_ca)
def paint_tree_code(state, child0, root):
    """Serialize the paint tree rooted at node `root`. state[n] = filament slot of a leaf (0 = unpainted) or -1 for a 4-way split
    whose children are nodes child0[n] .. child0[n] + 3."""
    bits = []
    stack = [root]
    while stack:
        n = stack.pop()
        s = int(state[n])
        if s < 0:
            bits += (1, 1, 0, 0)
            c = int(child0[n])
            stack += (c, c + 1, c + 2, c + 3)        # popped as child 3 first: Studio stores children in reverse order
        elif s < 3:
            bits += (0, 0, s & 1, s >> 1)               # 0 split sides, then the state
        else:
            bits += (0, 0, 1, 1) + tuple(((s - 3) >> i) & 1 for i in range(4))
    bits += [0] * (-len(bits) % 4)
    nib = [bits[i] | bits[i + 1] << 1 | bits[i + 2] << 2 | bits[i + 3] << 3 for i in range(0, len(bits), 4)]
    return "".join("0123456789ABCDEF"[v] for v in reversed(nib))


# ---------------------------------------------------------------- one run's loaded inputs
# Every function gets what it needs as arguments: cfg = the settings (tiler.core.config.Config, read-only), job = the inputs loaded by
# build(). Nothing project-specific is kept in module globals, so several projects can be built one after the other in one process.
@dataclass
class Job:
    grid: object = None                                    # tile grid (GeoDataFrame in cfg.CRS)
    border_union: object = None                             # outermost border polygon (projected metres, like everything below)
    outline_union: object = None                           # tile outline: the outermost border, grown by the bullnose if it is on
    areas: dict = None                                     # {row: what its tile may fill}: the grid cell, and room for the bullnose where that ends too soon
    id_field: object = None                                # grid column holding the tile ID, or None
    tile_tags: dict = field(default_factory=dict)          # tile index -> file stem
    landmask_by_tile: dict = field(default_factory=dict)   # tile index -> land-mask polygons near that tile cell; a tile missing from it has no land
    unmapped_by_tile: dict = field(default_factory=dict)   # tile index -> unmapped land (e.g. Canada) clipped to the cell
    paint_by_tile: dict = field(default_factory=dict)      # key of a paint layer (cfg.PAINT) -> the same for its polygons
    mount_points: list = field(default_factory=list)       # shapely Points
    dovetail_pockets: dict = field(default_factory=dict)   # tile index -> list of pocket polygons
    meshes: dict = field(default_factory=dict)             # an output node's: tag -> {file, sig, state, text} of the tile made by Build Tiles (write_files)

    def layers_of(self, *tiles):
        """The *_by_tile layers with only these tiles in them, for dataclasses.replace: by far the biggest part of a job."""
        pick = lambda layer: {i: g for i, g in layer.items() if i in tiles}
        return {"landmask_by_tile": pick(self.landmask_by_tile), "unmapped_by_tile": pick(self.unmapped_by_tile),
                "paint_by_tile": {key: pick(layer) for key, layer in self.paint_by_tile.items()}}


# ---------------------------------------------------------------- helpers
def polys_only(g):
    if isinstance(g, (Polygon, MultiPolygon)):
        return g
    if isinstance(g, GeometryCollection):
        parts = [p for p in g.geoms if isinstance(p, (Polygon, MultiPolygon)) and not p.is_empty]
        return MultiPolygon([q for p in parts for q in (p.geoms if isinstance(p, MultiPolygon) else [p])]) if parts else Polygon()
    return Polygon()


BULLNOSE_APEX_MM = 0.01    # the cutters leave a vertical wall of 2 x this at the border, so the upper and lower cutters never touch
BULLNOSE_FLAT_MM = 0.01    # the cutters reach this far past the flat top/bottom at d_c, so they never graze those faces exactly


def bullnose_profile(cfg, R, d):
    """Cutter half-height f (mm above/below H/2) at each breakpoint d: the exact arc, nudged at the two ends (see the two
    constants above). Between breakpoints the profile is a straight facet."""
    f = np.sqrt(np.maximum(2.0 * R * d - d * d, 0.0))
    f[0] = BULLNOSE_APEX_MM
    f[-1] = cfg.BASE_MM / 2.0 + BULLNOSE_FLAT_MM
    return f


def bullnose_height(dist_mm, d, f):
    """Piecewise-linear cutter half-height at signed distance(s) dist_mm from the border (negative = outside the border);
    beyond the first/last breakpoint the first/last facet simply continues."""
    x = np.asarray(dist_mm, dtype=np.float64)
    y = np.interp(x, d, f)
    y = np.where(x < d[0], f[0] + (x - d[0]) * (f[1] - f[0]) / (d[1] - d[0]), y)
    return np.where(x > d[-1], f[-1] + (x - d[-1]) * (f[-1] - f[-2]) / (d[-1] - d[-2]), y)


def _signed_border_dist(cfg, border_local, minx, miny):
    """f(x_mm, y_mm) -> signed distance in model mm from tile-local points to the outermost border (negative outside it)."""
    segs = []
    for g in shapely.get_parts(border_local.boundary):
        c = np.asarray(g.coords)
        if len(c) >= 2:
            segs.append(np.stack([c[:-1], c[1:]], axis=1))
    S = np.concatenate(segs)
    S = S[np.any(S[:, 0] != S[:, 1], axis=1)]
    tree = shapely.STRtree(shapely.linestrings(S))
    shapely.prepare(border_local)

    def f(x, y):
        xm = np.asarray(x, dtype=np.float64) * cfg.MM_TO_M + minx
        ym = np.asarray(y, dtype=np.float64) * cfg.MM_TO_M + miny
        _, dist = tree.query_nearest(shapely.points(xm, ym), return_distance=True, all_matches=False)
        dist = np.asarray(dist, dtype=np.float64) / cfg.MM_TO_M
        return np.where(shapely.contains_xy(border_local, xm, ym), dist, -dist)
    return f


def sloped_cutter(cfg, ring_m, minx, miny, upper, sdist, d, f):
    """One bullnose cutter: the ring (projected metres) extruded as a prism whose cutting face is not flat but follows the facet
    profile. upper=True: removes everything above z = H/2 + h(dist) (bottom face sloped, top flat at CUT_TOP_MM);
    upper=False: removes everything below z = H/2 - h(dist) (top face sloped, bottom flat at -1). The height of every vertex
    depends only on its distance from the border, so neighbouring rings meet exactly and the cut surface has no risers."""
    geom = to_local_mm(cfg, ring_m, minx, miny)
    polys = [g for g in getattr(geom, "geoms", [geom]) if g.geom_type == "Polygon" and not g.is_empty and g.area > 1e-4]
    h2 = cfg.BASE_MM / 2.0
    meshes = []
    for p in polys:
        m = trimesh.creation.extrude_polygon(p, height=1.0)          # bottom vertices at z = 0, top vertices at z = 1
        V = np.array(m.vertices, dtype=np.float64)
        low = V[:, 2] < 0.5
        h = bullnose_height(sdist(V[:, 0], V[:, 1]), d, f)
        if upper:
            V[:, 2] = np.where(low, h2 + h, cfg.CUT_TOP_MM)
        else:
            V[:, 2] = np.where(low, -1.0, h2 - h)
        meshes.append(trimesh.Trimesh(vertices=V, faces=np.asarray(m.faces), process=False))
    if not meshes:
        return None
    return meshes[0] if len(meshes) == 1 else trimesh.util.concatenate(meshes)


BULLNOSE_SKIRT_EPS_MM = 0.001   # the skirt is cut flat this far above sea level, so the cut never sits exactly on the flat sea surface


def build_bullnose_cutters(cfg, job, tile_area, minx, miny):
    """Bullnose along the whole outer edge, applied to every tile. It GROWS OUT from the outermost border: the tile outline is the outer
    border pushed out by d_c (OUTLINE_UNION), and the arc runs from that outer edge (d = 0) back in to the outermost border itself (d = d_c),
    where it meets the flat top. So the top edge of the bullnose lies exactly on outer_border.
    Each row is an exact OUTWARD offset ring of the outermost border (outward distance d_c - d[j] .. d_c - d[j+1]); its two cutters (one from
    above, one from below) have sloped faces following the arc's facet for that row, so the boolean itself produces the smooth facets.
    One more cutter flattens the whole skirt (outside the outermost border) to sea level, so terrain that runs off the map edge stops in a
    vertical cliff on the outermost border and never reaches the bullnose."""
    R, d_c, d = bullnose_levels(cfg)
    f = bullnose_profile(cfg, R, d)
    m = (d_c + cfg.FILLET_PAD_MM + 2.0) * cfg.MM_TO_M
    bx0, by0, bx1, by1 = tile_area.bounds
    border_local = polys_only(shapely.clip_by_rect(job.border_union, bx0 - m, by0 - m, bx1 + m, by1 + m))
    if border_local.is_empty or border_local.boundary.distance(tile_area) > (d_c + cfg.FILLET_PAD_MM) * cfg.MM_TO_M:
        return []
    sdist_border = _signed_border_dist(cfg, border_local, minx, miny)            # + inside the outermost border, - outside
    sdist = lambda x, y: sdist_border(x, y) + d_c                          # d coordinate: 0 at the outer (grown) edge, d_c on the outermost border
    grown = [border_local.buffer((d_c + cfg.FILLET_PAD_MM) * cfg.MM_TO_M, join_style=1)]
    for k in range(1, len(d)):
        out = d_c - d[k]
        grown.append(border_local.buffer(out * cfg.MM_TO_M, join_style=1) if out > 1e-9 else border_local)
    cutters = []
    for j in range(len(d) - 1):
        ring = polys_only(grown[j].difference(grown[j + 1]).intersection(tile_area))
        if ring.is_empty:
            continue
        for upper in (True, False):
            c = sloped_cutter(cfg, ring, minx, miny, upper, sdist, d, f)
            if c is not None:
                cutters.append(c)
    skirt = polys_only(grown[0].difference(border_local).intersection(tile_area))
    if not skirt.is_empty:
        top = cfg.BASE_MM + BULLNOSE_SKIRT_EPS_MM
        c = extrude_any_poly(cfg, skirt, minx, miny, height=cfg.CUT_TOP_MM - top, z_offset=top)
        if c is not None:
            cutters.append(c)
    return cutters


# ---- adaptive top surface: flat areas merge into big triangles, detail stays full-res ----


def _loop_ccw(used, lat, i0, i1, j0, j1):
    """Used vertices around block boundary, CCW seen from +Z (x east, rows grow south)."""
    w = np.flatnonzero(used[i0:i1 + 1, j0]) + i0
    s = np.flatnonzero(used[i1, j0:j1 + 1]) + j0
    e = np.flatnonzero(used[i0:i1 + 1, j1]) + i0
    n = np.flatnonzero(used[i0, j0:j1 + 1]) + j0
    return np.concatenate([
        lat[w, j0][:-1],
        lat[i1, s][:-1],
        lat[e, j1][::-1][:-1],
        lat[i0, n][::-1][:-1],
    ])


def build_adaptive_block(cfg, col_coords, row_coords, z_mm):
    rows, cols = z_mm.shape
    R, C = rows - 1, cols - 1
    n_pts = rows * cols
    lat = np.arange(n_pts, dtype=np.int64).reshape(rows, cols)
    z = z_mm.astype(np.float32)

    # ---- flatness pyramid (aligned power-of-two blocks) ----
    cur_max = np.maximum.reduce([z[:-1, :-1], z[:-1, 1:], z[1:, :-1], z[1:, 1:]])
    cur_min = np.minimum.reduce([z[:-1, :-1], z[:-1, 1:], z[1:, :-1], z[1:, 1:]])
    flats = [(cur_max - cur_min) <= cfg.FLAT_TOL_MM]
    max_level = int(np.log2(cfg.MAX_MERGE_CELLS))
    for k in range(1, max_level + 1):
        nr, nc = cur_max.shape[0] // 2, cur_max.shape[1] // 2
        if nr == 0 or nc == 0:
            break
        a = cur_max
        cur_max = np.maximum.reduce([a[0:2*nr:2, 0:2*nc:2], a[1:2*nr:2, 0:2*nc:2],
                                     a[0:2*nr:2, 1:2*nc:2], a[1:2*nr:2, 1:2*nc:2]])
        b = cur_min
        cur_min = np.minimum.reduce([b[0:2*nr:2, 0:2*nc:2], b[1:2*nr:2, 0:2*nc:2],
                                     b[0:2*nr:2, 1:2*nc:2], b[1:2*nr:2, 1:2*nc:2]])
        flats.append((cur_max - cur_min) <= cfg.FLAT_TOL_MM)
    del cur_max, cur_min

    # ---- maximal flat blocks ----
    cover = np.zeros((R, C), dtype=bool)
    blocks = []
    for k in range(1, len(flats)):
        s = 1 << k
        f = flats[k]
        if k + 1 < len(flats):
            pf = np.repeat(np.repeat(flats[k + 1], 2, axis=0), 2, axis=1)
            parent = np.zeros_like(f)
            parent[:pf.shape[0], :pf.shape[1]] = pf
            sel = f & ~parent
        else:
            sel = f
        bi, bj = np.nonzero(sel)
        if bi.size == 0:
            continue
        blocks.append((s, bi * s, bj * s))
        exp = np.repeat(np.repeat(sel, s, axis=0), s, axis=1)
        cover[:exp.shape[0], :exp.shape[1]] |= exp

    # ---- used vertices ----
    used = np.zeros((rows, cols), dtype=bool)
    ri, ci = np.nonzero(~cover)
    used[ri, ci] = used[ri + 1, ci] = used[ri, ci + 1] = used[ri + 1, ci + 1] = True
    for s, I0, J0 in blocks:
        used[I0, J0] = used[I0 + s, J0] = used[I0, J0 + s] = used[I0 + s, J0 + s] = True

    # ---- regular cells: shorter 3D diagonal ----
    t00, t10 = lat[ri, ci], lat[ri, ci + 1]
    t01, t11 = lat[ri + 1, ci], lat[ri + 1, ci + 1]
    z00, z10, z01, z11 = z[ri, ci], z[ri, ci + 1], z[ri + 1, ci], z[ri + 1, ci + 1]
    diag_a = (np.abs(z00 - z11) <= np.abs(z10 - z01))[:, None]
    f1 = np.where(diag_a, np.column_stack([t00, t01, t11]), np.column_stack([t00, t01, t10]))
    f2 = np.where(diag_a, np.column_stack([t00, t11, t10]), np.column_stack([t10, t01, t11]))
    face_chunks = [f1, f2]

    # ---- flat blocks: centre fans (no degenerate slivers, no T-junctions) ----
    cx, cy, cz = [], [], []
    n_c = 0
    for s, I0, J0 in blocks:
        for i0, j0 in zip(I0.tolist(), J0.tolist()):
            i1, j1 = i0 + s, j0 + s
            loop = _loop_ccw(used, lat, i0, i1, j0, j1)
            L = loop.size
            cid = n_pts + n_c
            face_chunks.append(np.column_stack([np.full(L, cid, dtype=np.int64), loop, np.roll(loop, -1)]))
            cx.append(0.5 * (col_coords[j0] + col_coords[j1]))
            cy.append(0.5 * (row_coords[i0] + row_coords[i1]))
            cz.append(0.25 * (z[i0, j0] + z[i1, j0] + z[i0, j1] + z[i1, j1]))
            n_c += 1

    # ---- vertex compaction ----
    used_idx = np.flatnonzero(used.ravel())
    U = used_idx.size
    remap = np.full(n_pts + n_c, -1, dtype=np.int64)
    remap[used_idx] = np.arange(U)
    remap[n_pts:] = U + np.arange(n_c)
    top_faces = remap[np.vstack(face_chunks)]

    xx_u = col_coords[used_idx % cols]
    yy_u = row_coords[used_idx // cols]
    zz_u = z.ravel()[used_idx]
    top_verts = np.column_stack([
        np.concatenate([xx_u, np.asarray(cx, dtype=np.float32)]),
        np.concatenate([yy_u, np.asarray(cy, dtype=np.float32)]),
        np.concatenate([zz_u, np.asarray(cz, dtype=np.float32)]),
    ]).astype(np.float32)

    # ---- perimeter, walls, bottom ----
    perim = np.concatenate([
        lat[np.flatnonzero(used[:, 0]), 0][:-1],
        lat[rows - 1, np.flatnonzero(used[rows - 1, :])][:-1],
        lat[np.flatnonzero(used[:, cols - 1]), cols - 1][::-1][:-1],
        lat[0, np.flatnonzero(used[0, :])][::-1][:-1],
    ])
    P = perim.size
    top_id = remap[perim]
    base_b = U + n_c
    bot_id = base_b + np.arange(P)
    bc_id = base_b + P
    nxt = np.roll(np.arange(P), -1)

    wall1 = np.column_stack([top_id, bot_id, bot_id[nxt]])
    wall2 = np.column_stack([top_id, bot_id[nxt], top_id[nxt]])
    bottom = np.column_stack([np.full(P, bc_id, dtype=np.int64), bot_id[nxt], bot_id])

    bot_verts = np.column_stack([
        col_coords[perim % cols], row_coords[perim // cols], np.zeros(P, dtype=np.float32)
    ])
    bc = np.array([[0.5 * (col_coords[0] + col_coords[-1]),
                    0.5 * (row_coords[0] + row_coords[-1]), 0.0]], dtype=np.float32)

    verts = np.vstack([top_verts, bot_verts.astype(np.float32), bc]).astype(np.float32)
    faces = np.vstack([top_faces, wall1, wall2, bottom]).astype(np.int32)
    return verts, faces


def to_local_mm(cfg, g_m, minx, miny):
    """Projected metres -> tile-local mm (origin at the tile's lower-left bound)."""
    return shp_scale(translate(g_m, xoff=-minx, yoff=-miny),
                     xfact=1000.0 / cfg.SCALE, yfact=1000.0 / cfg.SCALE, origin=(0, 0))


def extrude_any_poly(cfg, geom_m, minx, miny, height, z_offset):
    return extrude_local_mm(to_local_mm(cfg, geom_m, minx, miny), height, z_offset)


SPLIT_TOUCHING_MM = 1e-6   # rings that touch at a point are pulled this far apart before extruding again


def _extrude_solid(p, height):
    """trimesh's extrusion of one polygon, as a closed solid. Rings that touch at a single point (two islands meeting corner to corner,
    as coastlines traced from a raster have them) give an open, inside-out mesh, which a boolean cut silently ignores (Greenland: the
    coast cut did nothing, and the land stood two cells out into the sea). Such a polygon is shrunk by a hair, which splits the touching
    points, and extruded again; polygons that come out right are left exactly as they were."""
    m = trimesh.creation.extrude_polygon(p, height=height)
    if m.is_watertight and m.volume > 0:
        return [m]
    longest = max(float(np.max(np.hypot(*np.diff(np.asarray(r.coords)[:, :2], axis=0).T))) for r in (p.exterior, *p.interiors))
    q = p.buffer(-SPLIT_TOUCHING_MM, join_style=2)
    q = shapely.segmentize(q, longest) if longest > 0 else q          # the buffer drops points on straight lines; the caller may want them
    parts = [g for g in getattr(q, "geoms", [q]) if isinstance(g, Polygon) and not g.is_empty and g.area > 1e-4]
    out = [trimesh.creation.extrude_polygon(g, height=height) for g in parts]
    if not all(o.is_watertight and o.volume > 0 for o in out):
        warn(f"a polygon of {p.area:.1f} mm2 could not be made into a closed solid; cuts with it may go wrong")
    return out


def extrude_local_mm(geom_mm, height, z_offset):
    if isinstance(geom_mm, Polygon):
        polys = [geom_mm]
    elif isinstance(geom_mm, (MultiPolygon, GeometryCollection)):
        polys = [g for g in geom_mm.geoms if isinstance(g, Polygon) and not g.is_empty and g.area > 1e-4]
    else:
        return None

    meshes = []
    for p in polys:
        for m in _extrude_solid(p, height):
            m.apply_translation([0, 0, z_offset])
            meshes.append(m)

    if not meshes:
        return None
    if len(meshes) == 1:
        return meshes.pop()
    return trimesh.util.concatenate(meshes)


# ---- final orientation + back markings ----
def min_mbr_frame(footprint_mm):
    """Rotation (rad, CCW, about the local origin) and shift that put the footprint's minimum-area bounding
    rectangle on the axes: long side along X, lower-left corner at (0, 0). Turns the tile by at most 90 deg."""
    rot = 0.0
    rect = footprint_mm.minimum_rotated_rectangle
    if rect.geom_type == "Polygon":
        c = np.asarray(rect.exterior.coords)
        e0, e1 = c[1] - c[0], c[2] - c[1]
        e = e0 if np.hypot(*e0) >= np.hypot(*e1) else e1
        ang = np.arctan2(e[1], e[0])
        rot = -((ang + np.pi / 2) % np.pi - np.pi / 2)
    x0, y0, _, _ = shp_rotate(footprint_mm, rot, origin=(0, 0), use_radians=True).bounds
    return rot, (-x0, -y0)


def to_final(g_mm, rot, shift):
    return translate(shp_rotate(g_mm, rot, origin=(0, 0), use_radians=True), xoff=shift[0], yoff=shift[1])


def from_final(g_mm, rot, shift):
    return shp_rotate(translate(g_mm, xoff=-shift[0], yoff=-shift[1]), -rot, origin=(0, 0), use_radians=True)


def pick_id_field(cfg, job):
    return common.tile_id_column([c for c in job.grid.columns if c != job.grid.geometry.name], cfg.TILE_ID_FIELD)


def tile_label(job, idx):
    return common.tile_label(None if job.id_field is None else job.grid.at[idx, job.id_field], idx)


def _tile_tags(job):
    """File stem per tile from its ID (numeric IDs zero-padded to 2 digits); duplicates get the row number appended."""
    tags, repeated = common.tile_tags({i: tile_label(job, i) for i in job.grid.index})
    for name, n in repeated:
        warn(f"tile ID {name!r} is used by {n} tiles; appending the row number to their file names")
    return tags


def load_grid(cfg):
    """A Job with just the tile grid and the tiles' names."""
    if not cfg.GRID_PATH or not os.path.isfile(cfg.GRID_PATH):
        raise SystemExit(f"There is no tile grid yet (GRID_PATH: {cfg.GRID_PATH or 'not set'}). "
                         f"Run the node Tile Grid first, or connect a File node with a grid of your own.")
    job = Job(grid=gpd.read_file(cfg.GRID_PATH).to_crs(cfg.CRS))
    job.id_field = pick_id_field(cfg, job)
    job.tile_tags = _tile_tags(job)
    return job


_MARK_FONT = FontProperties(family="DejaVu Sans", weight="bold")
STENCIL_BRIDGE = 0.1               # width of the bridges in the layout's numbers, as a fraction of their height; at least 2.5 nozzles
_CAP_HEIGHT = 0.729                # DejaVu Sans digit/capital height as a fraction of the font size


def id_text_mm(text, height_mm, mirror=True):
    """Outline of `text` centred on the origin, in mm. mirror=True (tile back marks): reads correctly from the back;
    mirror=False (templates): reads correctly from the top."""
    big = 1000.0                   # build large: matplotlib flattens curves with a fixed absolute tolerance
    tp = TextPath((0, 0), text, size=big, prop=_MARK_FONT)
    g = Polygon()
    for ring in tp.to_polygons(closed_only=True):
        if len(ring) >= 3:
            g = g.symmetric_difference(Polygon(ring).buffer(0))      # even-odd fill keeps the holes in 0, 6, 8, 9
    if g.is_empty:
        return g
    k = height_mm / (_CAP_HEIGHT * big)
    g = shp_scale(g, xfact=-k if mirror else k, yfact=k, origin=(0, 0)).simplify(0.01)   # negative x = mirror
    x0, y0, x1, y1 = g.bounds
    return translate(g, xoff=-(x0 + x1) / 2, yoff=-(y0 + y1) / 2)


def stencil(text_mm, bridge_mm):
    """Letters to cut right through a sheet: what they enclose (in 0, 4, 6, 8, 9...) is held by a bridge above and one below, or it would fall out."""
    _, y0, _, y1 = text_mm.bounds
    cuts = []
    for letter in shapely.get_parts(text_mm):
        for ring in letter.interiors:
            inner = Polygon(ring)
            x, left, right = inner.centroid.x, inner.bounds[0], inner.bounds[2]
            half = min(bridge_mm, 0.8 * (right - left)) / 2
            column = letter.intersection(box(x - half, y0 - 1, x + half, y1 + 1))
            cuts += [p for p in shapely.get_parts(column) if p.distance(inner) < 1e-6]         # up to the next opening only: the rest of the stroke stays
    return polys_only(text_mm.difference(shapely.union_all(cuts).buffer(1e-6, join_style=2))) if cuts else text_mm


def north_arrow_mm(cfg, f, rot):
    """Block arrow pointing at map north (+Y of the pre-rotation frame) as seen in the final frame; centred on the origin."""
    L, W = cfg.ARROW_LENGTH_MM * f, cfg.ARROW_WIDTH_MM * f
    sw, hl = 0.4 * W, 0.5 * L
    pts = [(-sw / 2, -L / 2), (sw / 2, -L / 2), (sw / 2, L / 2 - hl), (W / 2, L / 2 - hl),
           (0.0, L / 2), (-W / 2, L / 2 - hl), (-sw / 2, L / 2 - hl)]
    g = shp_rotate(Polygon(pts), rot, origin=(0, 0), use_radians=True)
    x0, y0, x1, y1 = g.bounds
    return translate(g, xoff=-(x0 + x1) / 2, yoff=-(y0 + y1) / 2)


def find_mark_spot(cfg, zone, w, h, ref):
    """Centre of the axis-aligned w x h box that fits inside `zone`, nearest to `ref`; None if none fits."""
    if zone.is_empty:
        return None
    x0, y0, x1, y1 = zone.bounds
    xs = np.arange(x0 + w / 2, x1 - w / 2 + 1e-9, cfg.MARK_SEARCH_STEP_MM)
    ys = np.arange(y0 + h / 2, y1 - h / 2 + 1e-9, cfg.MARK_SEARCH_STEP_MM)
    if xs.size == 0 or ys.size == 0:
        return None
    X, Y = (a.ravel() for a in np.meshgrid(xs, ys))
    ok = shapely.contains(zone, shapely.box(X - w / 2, Y - h / 2, X + w / 2, Y + h / 2))
    if not ok.any():
        return None
    X, Y = X[ok], Y[ok]
    k = int(np.argmin(np.hypot(X - ref[0], Y - ref[1])))
    return float(X[k]), float(Y[k])


def place_mark(cfg, make, zone, ref):
    """Largest size in MARK_SCALES whose bounding box fits in `zone`; returns the placed polygon or None."""
    for f in cfg.MARK_SCALES:
        g = make(f)
        if g.is_empty:
            return None
        x0, y0, x1, y1 = g.bounds
        spot = find_mark_spot(cfg, zone, x1 - x0, y1 - y0, ref)
        if spot is not None:
            return translate(g, xoff=spot[0], yoff=spot[1])
    return None


def marks_mm(cfg, job, idx, footprint, footprint_mm, rot, shift, minx, miny, label):
    """(polygon or None, note): tile ID and north arrow on the back, tile-local mm, pre-rotation frame."""
    solid = footprint
    zone_m = polys_only(solid.buffer(-cfg.MARK_EDGE_MARGIN_MM * cfg.MM_TO_M, join_style=1))
    pockets = job.dovetail_pockets.get(idx, [])
    if pockets:
        zone_m = polys_only(zone_m.difference(
            shapely.union_all(pockets).buffer(cfg.MARK_EDGE_MARGIN_MM * cfg.MM_TO_M, join_style=2)))
    holes = mount_circles(cfg, job.mount_points, footprint, cfg.MOUNT_HOLE_DIAMETER_MM)
    if holes:
        zone_m = polys_only(zone_m.difference(shapely.union_all(holes).buffer(cfg.MARK_EDGE_MARGIN_MM * cfg.MM_TO_M, join_style=1)))
    zone = polys_only(to_final(to_local_mm(cfg, zone_m, minx, miny), rot, shift))   # work in the final frame
    if zone.is_empty:
        return None, " [no solid back area for ID/arrow]"
    shapely.prepare(zone)
    c = to_final(footprint_mm, rot, shift).centroid
    placed, missing = place_id_and_arrow(cfg, zone, (c.x, c.y), lambda f: id_text_mm(label, cfg.ID_TEXT_HEIGHT_MM * f), rot)
    note = f" [no room for {' + '.join(missing)} on back]" if missing else ""
    return (from_final(placed, rot, shift) if placed is not None else None), note


def place_id_and_arrow(cfg, zone, ref, number, rot):
    """(polygon or None, names of the marks that found no room): those of tile ID and north arrow that are switched on (MARK_ID_ENABLED,
    MARK_ARROW_ENABLED), the ID first, the arrow beside it, both near `ref`."""
    text = place_mark(cfg, number, zone, ref) if cfg.MARK_ID_ENABLED else None
    arrow = None
    if cfg.MARK_ARROW_ENABLED:
        arrow_zone = polys_only(zone.difference(text.envelope.buffer(cfg.MARK_GAP_MM))) if text is not None else zone
        if not arrow_zone.is_empty:
            shapely.prepare(arrow_zone)
        arrow = place_mark(cfg, lambda f: north_arrow_mm(cfg, f, rot), arrow_zone, ref)
    missing = [n for n, on, g in (("ID", cfg.MARK_ID_ENABLED, text), ("arrow", cfg.MARK_ARROW_ENABLED, arrow)) if on and g is None]
    placed = [g for g in (text, arrow) if g is not None]
    return (shapely.union_all(placed) if placed else None), missing


def build_marks(cfg, job, idx, footprint, footprint_mm, rot, shift, minx, miny, label):
    """(cutter, inlay, note), tile-local mm, pre-rotation frame. The cutter recesses the tile ID and north arrow;
    the inlay is the matching separate mesh that fills the recess flush (printed in the MARK_FILAMENT part colour)."""
    marks_local, note = marks_mm(cfg, job, idx, footprint, footprint_mm, rot, shift, minx, miny, label)
    if marks_local is None:
        return None, None, note
    cut = extrude_local_mm(marks_local, cfg.MARK_DEPTH_MM + 1.0, -1.0)      # recess (overshoots the back face)
    inlay = extrude_local_mm(marks_local, cfg.MARK_DEPTH_MM, 0.0)            # exact fill: z = 0 .. MARK_DEPTH_MM
    return cut, inlay, note


def template_marks_mm(cfg, area_mm, rot, label):
    """Tile ID + north arrow as a through-cut for a template, in the template's rotated frame (same sizes as the tile's back marks; the ID is NOT mirrored, so it reads from the top). `area_mm` already has pockets and holes removed, so shrinking it by MARK_EDGE_MARGIN_MM also keeps
    the marks that far from them. Returns (polygon or None, note)."""
    zone = polys_only(area_mm.buffer(-cfg.MARK_EDGE_MARGIN_MM, join_style=1))
    if zone.is_empty:
        return None, " [no room for ID/arrow]"
    shapely.prepare(zone)
    c = area_mm.centroid
    ref = (c.x, c.y)
    def number(f):
        height = cfg.ID_TEXT_HEIGHT_MM * f
        return stencil(id_text_mm(label, height, mirror=False), max(STENCIL_BRIDGE * height, 2.5 * cfg.NOZZLE_MM))
    placed, missing = place_id_and_arrow(cfg, zone, ref, number, rot)
    note = f" [no room for {' + '.join(missing)}]" if missing else ""
    return placed, note


def _to_manifold(verts, faces):
    return m3d.Manifold(m3d.Mesh(vert_properties=np.ascontiguousarray(verts, dtype=np.float32),
                                 tri_verts=np.ascontiguousarray(faces, dtype=np.uint32)))


def boolean_chain(verts, faces, prism, cutters, pre_cuts=(), flat_fill=None):
    """((terrain ∩ prism) − pre_cuts + flat_fill) − (all cutters), converting to/from manifold only once.
    pre_cuts: the sea (cut down to sea level), which gives an exact vertical wall on the land-mask coast; flat_fill (may be None):
    a solid added before the cutters (currently unused). Falls back to trimesh's own boolean wrappers if the direct call fails."""
    if m3d is not None:
        try:
            res = _to_manifold(verts, faces)
            if res.is_empty():
                raise RuntimeError("terrain mesh rejected by manifold")
            res = res ^ _to_manifold(prism.vertices, prism.faces)
            for c in pre_cuts:
                if not res.is_empty():
                    res = res - _to_manifold(c.vertices, c.faces)
            if flat_fill is not None:
                res = res + _to_manifold(flat_fill.vertices, flat_fill.faces)
            if cutters and not res.is_empty():
                parts = [_to_manifold(c.vertices, c.faces) for c in cutters]
                while len(parts) > 1:                  # balanced pairwise union of the cutters
                    parts = [parts[i] + parts[i + 1] if i + 1 < len(parts) else parts[i]
                             for i in range(0, len(parts), 2)]
                res = res - parts[0]
            out = res.to_mesh()
            return (trimesh.Trimesh(vertices=np.asarray(out.vert_properties)[:, :3],
                                    faces=np.asarray(out.tri_verts), process=False), "")
        except Exception as e:
            note = f" [direct manifold failed: {e!r}; used trimesh fallback]"
    else:
        note = " [manifold3d unavailable; used trimesh fallback]"
    raw = trimesh.Trimesh(vertices=verts, faces=faces, process=False)
    res = raw.intersection(prism, engine="manifold")
    for c in pre_cuts:
        if not res.is_empty:
            res = res.difference(c, engine="manifold")
    if flat_fill is not None:
        res = res.union(flat_fill, engine="manifold")
    if cutters and not res.is_empty:
        cut = cutters[0] if len(cutters) == 1 else trimesh.boolean.union(cutters, engine="manifold")
        res = res.difference(cut, engine="manifold")
    return res, note


def height_shift(cfg):
    """Metres every land height is lowered by: 0 with heights from sea level; with HEIGHTS_FROM_LOWEST_LAND, so far that the lowest land of the
    whole map (not of the tile) sits at MIN_LAND_ELEV_M. The sea stays at 0 m."""
    if not cfg.HEIGHTS_FROM_LOWEST_LAND or not cfg.DEM_PATH:
        return 0.0
    return relief.shift(cfg.DEM_PATH, cfg.SEA_THRESHOLD_M, cfg.MIN_LAND_ELEV_M)


def map_top(cfg):
    """The whole map's highest land above the reference (after height_shift), in metres: where HEIGHT_CURVE leaves heights as they are.
    None if there is no land."""
    high = relief.highest_land(cfg.DEM_PATH, cfg.SEA_THRESHOLD_M) if cfg.DEM_PATH else None
    return None if high is None else max(high - height_shift(cfg), cfg.MIN_LAND_ELEV_M)


def bend(cfg, z):
    """Land heights in metres above the reference, bent by HEIGHT_CURVE; the sea (0) stays."""
    return z if cfg.HEIGHT_CURVE == 1 else relief.curve(z, cfg.HEIGHT_CURVE, map_top(cfg))


def read_dem_lattice(cfg, src, minx, miny, maxx, maxy):
    """Read the DEM on a lattice aligned to the DEM's own pixel grid (identical for every tile,
    so neighbouring tiles match at shared edges) and block-average STEP x STEP pixels."""
    t = src.transform
    if t.b or t.d or t.e > 0:
        raise ValueError("DEM must be north-up")
    ox, oy = t.c, t.f
    rx, ry = abs(t.a), abs(t.e)
    pad_px = (2 + LAND_FILL_RINGS + FLAT_BAND_RINGS) * cfg.STEP     # every fill/extrapolation sees the same cells in neighbouring tiles
    c0 = int(np.floor((minx - ox) / rx)) - pad_px
    c1 = int(np.ceil((maxx - ox) / rx)) + pad_px
    r0 = int(np.floor((oy - maxy) / ry)) - pad_px
    r1 = int(np.ceil((oy - miny) / ry)) + pad_px
    c0, r0 = (c0 // cfg.STEP) * cfg.STEP, (r0 // cfg.STEP) * cfg.STEP
    c1, r1 = -(-c1 // cfg.STEP) * cfg.STEP, -(-r1 // cfg.STEP) * cfg.STEP

    z = src.read(1, window=Window(c0, r0, c1 - c0, r1 - r0), boundless=True,
                 fill_value=cfg.NODATA).astype(np.float32)
    valid = (z != cfg.NODATA) & np.isfinite(z)
    if src.nodata is not None and np.isfinite(src.nodata):
        valid &= (z != np.float32(src.nodata))
    if down := height_shift(cfg):                          # heights from the map's lowest land: the same for every tile, so seams meet
        z = np.where(valid & (z > cfg.SEA_THRESHOLD_M), z - np.float32(down), z).astype(np.float32)

    nr, nc = z.shape[0] // cfg.STEP, z.shape[1] // cfg.STEP
    zb = np.where(valid, z, 0.0).reshape(nr, cfg.STEP, nc, cfg.STEP)
    vb = valid.reshape(nr, cfg.STEP, nc, cfg.STEP)
    cnt = vb.sum(axis=(1, 3))
    z_avg = (zb.sum(axis=(1, 3)) / np.maximum(cnt, 1)).astype(np.float32)   # no-data blocks -> 0
    # the same average over LAND pixels only (valid and above sea level): used inside the land mask, so a block that straddles the
    # DEM's own edge (no-data or 0 m pixels just inside the mask, e.g. along the Canadian border) is not dragged down towards 0 m
    pos = valid & (z > cfg.SEA_THRESHOLD_M)
    pb = pos.reshape(nr, cfg.STEP, nc, cfg.STEP)
    cnt_pos = pb.sum(axis=(1, 3))
    z_land = (np.where(pos, z, 0.0).reshape(nr, cfg.STEP, nc, cfg.STEP).sum(axis=(1, 3)) / np.maximum(cnt_pos, 1)).astype(np.float32)
    xs_m = ox + (c0 + cfg.STEP * (np.arange(nc) + 0.5)) * rx
    ys_m = oy - (r0 + cfg.STEP * (np.arange(nr) + 0.5)) * ry
    return z_avg, bool(cnt.any()), xs_m, ys_m, z_land, cnt_pos > 0


# ---------------------------------------------------------------- single mesh + writers
# A tile is ONE closed mesh. There is no sea/land split: the sea surface is exactly flat at SEA_Z (z_avg is clamped to 0), so sea
# level is a layer boundary, and colour comes only from painting (see paint_tile):
#   - everything unpainted prints in the object's default filament, BAMBU_SEA_FILAMENT (flat ocean, bullnose, back, lower walls)
#   - every face above sea level is painted LAND_BASE_FILAMENT (stone), then vegetation, forest, water and ice on top
SEA_EPS = 1e-4


def has_land(cfg, V):
    """True if the mesh rises above sea level anywhere (a tile that is all ocean gets no layer ranges and no top-surface modifier)."""
    return float(np.asarray(V)[:, 2].max()) > cfg.SEA_Z + SEA_EPS


# Bambu Studio only skips its colour-import wizard for 3MFs it believes it wrote itself, so we mimic its package:
# Application metadata + Metadata/model_settings.config (object extruder = filament slot).
# BAMBU_APP_VERSION, BAMBU_SEA_FILAMENT: set in the config

# --- VARIABLE LAYER HEIGHT (written to Metadata/layer_heights_profile.txt for every object) ---
# Below sea level: a constant OCEAN_LAYER_MM (0.20 mm) all the way up, first layer included (boundaries at 0.20, 0.40, ... 10.00).
# BASE_MM is 50 x 0.20 = 10.0, so the last ocean layer ends exactly at sea level. If you change BASE_MM or OCEAN_LAYER_MM,
# keep BASE_MM an exact multiple of OCEAN_LAYER_MM.
# At and above sea level (z >= SEA_Z): a constant LAYER_HEIGHT_ABOVE_SEA_MM, with a sharp step from 0.20 to it at sea level
# (two profile points at the same z). The land then starts on 10.00, 10.08, 10.16, 10.24 (= first land step, COAST_STEP_MM).
# Pairs are (z from the bottom of the object in mm, layer height in mm). Keep this in step with the printer profile:
# min_layer_height <= LAYER_HEIGHT_ABOVE_SEA_MM and max_layer_height >= OCEAN_LAYER_MM.
# VARIABLE_LAYER_HEIGHT, LAYER_HEIGHT_ABOVE_SEA_MM: set in the config


def layer_profile_pairs(cfg, height):
    """Layer-height profile [(z, h), ...] for an object `height` mm tall (bottom at z = 0).
    Bambu discards a profile whose last z is not the object's height (1e-3 tolerance), so the last pair is exactly that."""
    height = float(height)
    pts = [(z, h) for z, h in cfg.BELOW_SEA_LAYER_PROFILE if z < min(height, cfg.SEA_Z) - 1e-6]
    if height > cfg.SEA_Z + 1e-6:
        pts += [(cfg.SEA_Z, cfg.BELOW_SEA_LAYER_PROFILE[-1][1]),        # sharp step: ocean layers up to sea level ...
                (cfg.SEA_Z, cfg.LAYER_HEIGHT_ABOVE_SEA_MM),             # ... then the fine land layers
                (height, cfg.LAYER_HEIGHT_ABOVE_SEA_MM)]
    else:                                   # object ends below sea level: cut the example profile off at the top
        h_top = cfg.BELOW_SEA_LAYER_PROFILE[-1][1]
        for (z1, h1), (z2, h2) in zip(cfg.BELOW_SEA_LAYER_PROFILE, cfg.BELOW_SEA_LAYER_PROFILE[1:]):
            if z1 <= height <= z2:
                h_top = h1 + (h2 - h1) * (height - z1) / (z2 - z1)
                break
        pts.append((height, h_top))
    return pts


def layer_profile_text(cfg, profiles):
    """profiles = [height_mm of object 1, of object 2, ...] (object index = order of the model objects, 1-based)
    -> text of Metadata/layer_heights_profile.txt."""
    lines = []
    for i, height in enumerate(profiles, start=1):
        flat = ";".join(f"{v:.6f}" for z, h in layer_profile_pairs(cfg, height) for v in (z, h))
        lines.append(f"object_id={i}|{flat}")
    return "\n".join(lines) + "\n"


def read_template_app_version(cfg, template=None):
    """The Application string (e.g. 'BambuStudio-02.09.01.70') from the template's 3D/3dmodel.model, or None."""
    import zipfile
    template = template or cfg.BAMBU_TEMPLATE_3MF
    if not (template and os.path.exists(template)):
        return None
    try:
        with zipfile.ZipFile(template) as tz:
            head = tz.read("3D/3dmodel.model")[:4000].decode("utf-8", "ignore")
        m = re.search(r'<metadata name="Application">([^<]+)</metadata>', head)
        return m.group(1).strip() if m else None
    except Exception:
        return None


def _bambu_model_header(cfg, app_version=None):
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
            'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021">\n'
            f'<metadata name="Application">{app_version or cfg.BAMBU_APP_VERSION}</metadata>\n'
            '<metadata name="BambuStudio:3mfVersion">1</metadata>\n')


def _bambu_ct_rels():
    ct = ('<?xml version="1.0" encoding="UTF-8"?>\n'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
          '<Default Extension="config" ContentType="text/xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel-1" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    return ct, rels


def _tile_extruder(cfg):
    """Object (default) filament of a tile: the sea. Everything above sea level is painted."""
    return cfg.BAMBU_SEA_FILAMENT


def _modifier_box(cfg, V):
    """Box covering the tile footprint from SEA_Z + MODIFIER_ABOVE_SEA_MM up past the highest terrain -> (verts, faces).
    It sets only the land's top surface pattern and wall order; the land colour is painted (paint_tile)."""
    lo, hi = np.asarray(V).min(axis=0), np.asarray(V).max(axis=0)
    x0, y0 = lo[0] - cfg.MODIFIER_PAD_MM, lo[1] - cfg.MODIFIER_PAD_MM
    x1, y1 = hi[0] + cfg.MODIFIER_PAD_MM, hi[1] + cfg.MODIFIER_PAD_MM
    z0, z1 = cfg.SEA_Z + cfg.MODIFIER_ABOVE_SEA_MM, max(hi[2], cfg.SEA_Z) + 1.0
    Vb = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0), (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    Fb = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
          (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    return Vb, Fb


def _triangle_lines(Fl, ml=None, attr="paint_color"):
    """<triangle> elements for Fl (list of (v1, v2, v3)); ml = per-triangle paint_color string ('' = unpainted) or None.
    attr: the attribute the painting goes in (PAINT_ATTR: Bambu Studio and PrusaSlicer use the same code under different names)."""
    if ml is None:
        return "\n".join(f'<triangle v1="{p}" v2="{q}" v3="{r}"/>' for p, q, r in Fl)
    out = []
    for (p, q, r), m in zip(Fl, ml):
        if m:
            out.append(f'<triangle v1="{p}" v2="{q}" v3="{r}" {attr}="{m}"/>')
        else:
            out.append(f'<triangle v1="{p}" v2="{q}" v3="{r}"/>')
    return "\n".join(out)


def _mesh_object_xml(oid, V, F, otype="model", paint=None):
    """<object> element holding one mesh. Tiles carry paint_color on their painted triangles when paint = array of paint_color
    strings per triangle ('' = unpainted)."""
    vx = "\n".join(f'<vertex x="{x:.6f}" y="{y:.6f}" z="{z:.6f}"/>' for x, y, z in np.asarray(V).tolist())
    ml = None if paint is None else [str(c) for c in paint]
    tr = _triangle_lines(np.asarray(F).tolist(), ml if ml and any(ml) else None)
    return (f'<object id="{oid}" type="{otype}"><mesh>\n<vertices>\n{vx}\n</vertices>\n<triangles>\n{tr}\n</triangles>\n'
            '</mesh></object>\n')


def _assembly_object_xml(oid, tile_id, mod_id=None, inlay_id=None):
    """Object made of the tile (normal part) + optional marks inlay (normal part) + optional modifier (modifier part),
    as Bambu Studio writes multi-part objects."""
    comps = [tile_id] + ([inlay_id] if inlay_id else []) + ([mod_id] if mod_id else [])
    return (f'<object id="{oid}" type="model"><components>\n' +
            "".join(f'<component objectid="{c}"/>\n' for c in comps) +
            '</components></object>\n')


def _bambu_multipart_cfg(cfg, oid, name, ext, tile_id=1, mod_id=None, inlay_id=None, mark_ext=None):
    """model_settings.config <object> for tile (+ marks inlay) (+ modifier) parts (part ids = component object ids)."""
    from xml.sax.saxutils import quoteattr
    ident = "1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"
    out = (f' <object id="{oid}">\n'
           f'  <metadata key="name" value={quoteattr(name)}/>\n'
           f'  <metadata key="extruder" value="{ext}"/>\n'
           f'  <part id="{tile_id}" subtype="normal_part">\n'
           f'   <metadata key="name" value={quoteattr(name)}/>\n'
           f'   <metadata key="matrix" value="{ident}"/>\n'
           f'  </part>\n')
    if inlay_id:
        out += (f'  <part id="{inlay_id}" subtype="normal_part">\n'
                f'   <metadata key="name" value="marks"/>\n'
                f'   <metadata key="matrix" value="{ident}"/>\n'
                f'   <metadata key="extruder" value="{mark_ext or cfg.MARK_FILAMENT}"/>\n'
                f'  </part>\n')
    if mod_id:
        out += (f'  <part id="{mod_id}" subtype="modifier_part">\n'
                f'   <metadata key="name" value="land_top_surface"/>\n'
                f'   <metadata key="matrix" value="{ident}"/>\n'
                f'   <metadata key="top_surface_pattern" value="{cfg.LAND_TOP_PATTERN}"/>\n'
                + (f'   <metadata key="wall_sequence" value="{cfg.LAND_WALL_SEQUENCE}"/>\n' if cfg.LAND_WALL_SEQUENCE else "") +
                f'  </part>\n')
    return out + ' </object>'


# ---------------------------------------------------------------- PrusaSlicer's way of writing the same project (SLICER = "prusa")
# No settings file of its own: PrusaSlicer slices with the printer, filaments and print settings picked in it. What a tile needs beyond that
# is carried by the object itself (PRUSA_OBJECT_SETTINGS) and by its modifier part. One mesh per object; its parts (volumes) are ranges of
# its triangles, listed in Metadata/Slic3r_PE_model.config. Checked against a project saved by PrusaSlicer 2.9.8.
PRUSA_NS = "http://schemas.slic3r.org/3mf/2017/06"
PRUSA_PAINT = "slic3rpe:mmu_segmentation"
PRUSA_OBJECT_SETTINGS = {                      # what the built-in Bambu templates set beyond Studio's own profiles
    "perimeter_generator": "arachne", "fill_pattern": "gyroid", "wipe_into_infill": "0", "wipe_into_objects": "0", "support_material": "0"}
PRUSA_TOP_PATTERNS = {"zig-zag": "rectilinear", "monotonicline": "monotoniclines"}      # Bambu name -> Prusa name, where they differ
PRUSA_WALLS_FIRST = {"outer wall/inner wall": "1", "inner wall/outer wall": "0"}       # LAND_WALL_SEQUENCE -> external_perimeters_first


def is_prusa(cfg):
    return getattr(cfg, "SLICER", "bambu") == "prusa"


def slicer_tag(cfg):
    """For signatures: () for Bambu Studio, so signatures from before the choice stay as they were."""
    return () if not is_prusa(cfg) else ("slicer", cfg.SLICER)


def _prusa_model_header():
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:slic3rpe="{PRUSA_NS}">\n'
            '<metadata name="slic3rpe:Version3mf">1</metadata>\n'
            '<metadata name="slic3rpe:MmPaintingVersion">1</metadata>\n'
            '<metadata name="Application">DEM-Tiler</metadata>\n')


def _prusa_volume(first, last, name, kind="ModelPart", extruder=0, settings=()):
    from xml.sax.saxutils import quoteattr
    return (f'  <volume firstid="{first}" lastid="{last}">\n'
            f'   <metadata type="volume" key="name" value={quoteattr(name)}/>\n'
            f'   <metadata type="volume" key="volume_type" value="{kind}"/>\n'
            + ('   <metadata type="volume" key="modifier" value="1"/>\n' if kind == "ParameterModifier" else "") +
            '   <metadata type="volume" key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>\n'
            f'   <metadata type="volume" key="extruder" value="{extruder}"/>\n'
            + "".join(f'   <metadata type="volume" key="{k}" value={quoteattr(str(v))}/>\n' for k, v in settings) +
            '   <mesh edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/>\n'
            '  </volume>\n')


def _prusa_modifier_settings(cfg):
    """The land modifier's settings in PrusaSlicer's words; a wall order it has no word for is left out, with a warning."""
    out = [("top_fill_pattern", PRUSA_TOP_PATTERNS.get(cfg.LAND_TOP_PATTERN, cfg.LAND_TOP_PATTERN))]
    if cfg.LAND_WALL_SEQUENCE:
        if cfg.LAND_WALL_SEQUENCE in PRUSA_WALLS_FIRST:
            out.append(("external_perimeters_first", PRUSA_WALLS_FIRST[cfg.LAND_WALL_SEQUENCE]))
        else:
            warn(f"PrusaSlicer has no wall order like {cfg.LAND_WALL_SEQUENCE!r}: left to the print settings")
    return out


def _prusa_object_cfg(cfg, oid, name, extruder, volumes):
    """Slic3r_PE_model.config <object>: volumes = [(first, last, name, kind, extruder, settings)]."""
    from xml.sax.saxutils import quoteattr
    return (f' <object id="{oid}" instances_count="1">\n'
            f'  <metadata type="object" key="name" value={quoteattr(name)}/>\n'
            f'  <metadata type="object" key="extruder" value="{extruder}"/>\n'
            + "".join(f'  <metadata type="object" key="{k}" value="{v}"/>\n' for k, v in PRUSA_OBJECT_SETTINGS.items()) +
            "".join(_prusa_volume(*v) for v in volumes) + ' </object>')


def _prusa_volumes(path):
    """{object id: [(first, last, name, volume_type)]} from a PrusaSlicer project's Slic3r_PE_model.config; {} if there is none."""
    import zipfile
    with zipfile.ZipFile(path) as z:
        if "Metadata/Slic3r_PE_model.config" not in z.namelist():
            return {}
        text = z.read("Metadata/Slic3r_PE_model.config").decode("utf-8")
    out = {}
    for oid, body in re.findall(r'<object id="(\d+)"[^>]*>(.*?)</object>', text, re.S):
        out[int(oid)] = [(int(a), int(b), re.search(r'key="name" value="([^"]*)"', v).group(1), re.search(r'key="volume_type" value="([^"]*)"', v).group(1))
                         for a, b, v in re.findall(r'<volume firstid="(\d+)" lastid="(\d+)">(.*?)</volume>', body, re.S)]
    return out


# ---------------------------------------------------------------- Bambu projects (tiles: one plate each; keys; templates)
def read_tile_3mf(path):
    """Read back a tile 3MF (write_tile_project, Bambu Studio's or PrusaSlicer's way) -> (V float64, F int32, flag, paint (paint_color strings) or None).
    flag marks it as a tile (keys/templates pass None): (V, F) of the marks inlay if the tile has one, else True. The modifier box is regenerated, not read."""
    import zipfile
    with zipfile.ZipFile(path) as z:
        text = z.read("3D/3dmodel.model").decode("utf-8")
    parts = text.split("</object>")

    def mesh(t):
        tris = re.findall(rf'<triangle v1="(\d+)" v2="(\d+)" v3="(\d+)"(?: (?:paint_color|{PRUSA_PAINT})="([^"]*)")?/>', t)
        return (np.array(re.findall(r'<vertex x="([^"]+)" y="([^"]+)" z="([^"]+)"/>', t), dtype=np.float64),
                np.array([q[:3] for q in tris], dtype=np.int32),
                np.array([q[3] for q in tris], dtype=object))
    V, T, mask = mesh(parts[0])                              # first object = the tile mesh (mask = paint_color string per triangle)
    flag = True
    volumes = _prusa_volumes(path)
    if volumes:                                              # PrusaSlicer: the parts are ranges of one mesh
        vols = volumes[int(re.search(r'<object id="(\d+)"', parts[0]).group(1))]
        first, last = vols[0][:2]
        inlay = next((v for v in vols if v[2] == "marks"), None)
        if inlay:
            Fi = T[inlay[0]:inlay[1] + 1]
            lo = Fi.min()
            flag = (V[lo:Fi.max() + 1], Fi - lo)
        T, mask = T[first:last + 1], mask[first:last + 1]
        V = V[:T.max() + 1]                                  # the tile's vertices come first
    elif len(parts) > 1 and '<mesh>' in parts[1] and 'type="model"' in parts[1]:    # second normal mesh = the marks inlay
        flag = mesh(parts[1])[:2]
    return V, T, flag, (mask if any(mask) else None)


def read_tile_angle(cfg, path):
    """Turn (rad, CCW) the tile got on its plate, read from the build item transform of its 3MF; None if there is no such file.
    The build section is at the very end of the model, so only the tail of the (large) model part is kept while reading."""
    import zipfile
    if cfg.OUTPUT_FORMAT != "3mf" or not os.path.exists(path):
        return None
    try:
        tail = b""
        with zipfile.ZipFile(path) as z, z.open("3D/3dmodel.model") as f:
            while True:
                chunk = f.read(16 << 20)
                if not chunk:
                    break
                tail = (tail + chunk)[-(256 << 10):]
        m = re.search(rb'<item objectid="\d+" printable="1" transform="([^"]+)"', tail)
        if not m:
            return None
        v = [float(x) for x in m.group(1).split()]
        return float(np.arctan2(v[1], v[0]))
    except Exception:
        return None


def write_tile_project(cfg, path, name, V, F, inlay=None, paint=None):
    """One tile as a complete, ready-to-print Bambu project with ONE plate: the template's settings, the plate's filament-to-nozzle
    map, the variable layer height, the tile turned/centred inside the dual-nozzle zone and the prime tower moved clear of it
    (sliding the tile if needed) -- exactly what the old combined project did per plate.
    inlay = (V, F) of the marks inlay or None; paint = paint_color string per triangle of F or None."""
    bed_w, bed_d = template_bed_size(parse_template_settings(read_template_raw(cfg)), cfg.BED_W_MM, cfg.BED_D_MM)
    flag = inlay if inlay is not None else True
    plate = dict(name=name, items=[dict(name=name, load=lambda: (V, F, flag, paint))])
    write_bambu_project(cfg, path, [plate], bed_w, bed_d, bar_label=None)


def _plates_of_keys(cfg, groups, template):
    """(bed width, bed depth, plates as layout_key_plates gives them)"""
    bed_w, bed_d = template_bed_size(parse_template_settings(read_template_raw(cfg, template)), cfg.BED_W_MM, cfg.BED_D_MM)
    return bed_w, bed_d, layout_key_plates(groups, bed_w, bed_d, cfg.PLATE_MARGIN_MM, cfg.KEYS_SPACING_MM)


def write_keys_project(cfg, path, groups):
    """Every dovetail key on as many plates as needed (centred, near-square blocks), with the template's settings."""
    bed_w, bed_d, key_plates = _plates_of_keys(cfg, groups, cfg.BAMBU_TEMPLATE_3MF)
    plates = [dict(name="dovetail_keys" if len(key_plates) == 1 else f"dovetail_keys_{i + 1}", items=items)
              for i, items in enumerate(key_plates)]
    write_plates(cfg, path, plates, bed_w, bed_d, bar_label=None, slots=(cfg.BAMBU_SEA_FILAMENT,))
    return len(plates)


def _plate_origin(i, n_plates, bed_w, bed_d):
    """Where Bambu Studio puts plate i in its shared plate grid (columns ~ sqrt(count), 20% gap)."""
    v = np.sqrt(float(n_plates))
    cols = max(1, int(round(v)) + (1 if v > round(v) else 0))
    r, c = divmod(i, cols)
    return c * bed_w * 1.2, -r * bed_d * 1.2


def _shelf_pack(sizes, row_w, gap):
    """Pack (w, h) boxes into rows no wider than row_w. Returns ({index: (x, y)}, block_w, block_h); rows and boxes are
    centred within the block, so a short last row sits in the middle rather than against the left edge."""
    rows, cur, x = [], [], 0.0
    for i, (w, h) in enumerate(sizes):
        if cur and x + w > row_w:
            rows.append(cur)
            cur, x = [], 0.0
        cur.append(i)
        x += w + gap
    if cur:
        rows.append(cur)
    rw = [sum(sizes[i][0] for i in r) + gap * (len(r) - 1) for r in rows]
    rh = [max(sizes[i][1] for i in r) for r in rows]
    bw, bh = max(rw), sum(rh) + gap * (len(rows) - 1)
    pos, y = {}, 0.0
    for r, w_r, h_r in zip(rows, rw, rh):
        x = (bw - w_r) / 2.0
        for i in r:
            pos[i] = (x, y + (h_r - sizes[i][1]) / 2.0)
            x += sizes[i][0] + gap
        y += h_r + gap
    return pos, bw, bh


def layout_key_plates(groups, bed_w, bed_d, margin, gap):
    """groups = [(name, mesh, count)] -> list of plates, each a list of key items with a `place` on that plate.
    Keys are first dealt onto plates by capacity, then each plate's keys are re-packed into the most nearly square block
    that fits, centred on the plate."""
    maxw, maxd = bed_w - 2 * margin, bed_d - 2 * margin
    items = []
    for name, mesh, count in groups:
        V = np.asarray(mesh.vertices, dtype=np.float64)
        F = np.asarray(mesh.faces, dtype=np.int32)
        ext = V.max(axis=0) - V.min(axis=0)
        for k in range(count):
            items.append(dict(name=f"{name}_{k + 1}", V=V, F=F, w=float(ext[0]), h=float(ext[1])))
    # 1) which keys go on which plate: full-width rows, new plate when the next row would not fit
    members, cur = [], []
    x = y = rowh = 0.0
    for i, it in enumerate(items):
        if x > 0 and x + it["w"] > maxw:
            x, y, rowh = 0.0, y + rowh + gap, 0.0
        if cur and y + it["h"] > maxd:
            members.append(cur)
            cur, x, y, rowh = [], 0.0, 0.0, 0.0
        cur.append(i)
        x += it["w"] + gap
        rowh = max(rowh, it["h"])
    if cur:
        members.append(cur)
    # 2) per plate: try every row width, keep the block closest to square (then the smallest), centre it
    plates = []
    for idxs in members:
        sizes = [(items[i]["w"], items[i]["h"]) for i in idxs]
        widest = max(w for w, _ in sizes)
        best = None
        for row_w in list(np.arange(widest, maxw, 1.0)) + [maxw]:
            pos, bw, bh = _shelf_pack(sizes, row_w, gap)
            if bw > maxw + 1e-6 or bh > maxd + 1e-6:
                continue
            score = (round(abs(bw - bh), 3), bw * bh)
            if best is None or score < best[0]:
                best = (score, pos, bw, bh)
        if best is None:                                  # a key bigger than the plate: keep the plain full-width packing
            _, pos, bw, bh = (None,) + _shelf_pack(sizes, maxw, gap)
        else:
            _, pos, bw, bh = best
        ox, oy = (bed_w - bw) / 2.0, (bed_d - bh) / 2.0
        plate = []
        for j, i in enumerate(idxs):
            it = items[i]
            plate.append(dict(name=it["name"], load=(lambda V=it["V"], F=it["F"]: (V, F, None)),
                              place=(ox + pos[j][0], oy + pos[j][1])))
        plates.append(plate)
    return plates


def read_template_raw(cfg, template=None):
    """Raw bytes of the settings in a template (None = BAMBU_TEMPLATE_3MF); None if there is no usable one."""
    return layout.read_template_raw(template or cfg.BAMBU_TEMPLATE_3MF, warn)


def parse_template_settings(raw):
    return layout.parse_template_settings(raw, warn)


def read_template_plate_meta(cfg, template=None):
    """The filament-to-nozzle metadata Studio keeps on each plate (filament_map_mode, filament_maps, filament_volume_maps),
    taken from the first plate of the template's model_settings.config -> [(key, value)] ([] if absent)."""
    import zipfile
    template = template or cfg.BAMBU_TEMPLATE_3MF
    if not (template and os.path.exists(template)):
        return []
    try:
        with zipfile.ZipFile(template) as tz:
            text = tz.read("Metadata/model_settings.config").decode("utf-8", "ignore")
        plate = re.search(r"<plate>(.*?)</plate>", text, re.S)
        found = dict(re.findall(r'<metadata key="(filament_map_mode|filament_maps|filament_volume_maps)" value="([^"]*)"', plate.group(1))) if plate else {}
        return [(k, found[k]) for k in ("filament_map_mode", "filament_maps", "filament_volume_maps") if k in found]
    except Exception:
        return []


def _item_tf(r, ox, oy, dx, dy):
    """3MF transform string for a placed item (record r), plus an extra sideways shift (dx, dy) within its plate.
    r["ang"] = rotation about Z (rad, CCW); r["mn"] = lower-left corner of the rotated footprint (before translation)."""
    px, py, lo = r["px"] + dx, r["py"] + dy, r["lo"]
    c, s = _rot_cs(r["ang"])
    mnx, mny = r["mn"]
    return (f"{c:.6f} {s:.6f} 0 {-s + 0.0:.6f} {c:.6f} 0 0 0 1 "
            f"{ox + px - mnx:.4f} {oy + py - mny:.4f} {-lo[2]:.4f}")


def find_prime_tower_spot(cfg, footprints, bed_w, bed_d, label, w, d, clearance, quiet=False, movable=(), no_go=None):
    """(x, y, dx, dy), see layout.find_prime_tower_spot; says so if a tile has to move or nothing is clear."""
    x, y, dx, dy, clear = layout.find_prime_tower_spot(cfg, footprints, bed_w, bed_d, w, d, clearance, movable, no_go)
    if not quiet and (dx, dy) != (0.0, 0.0):
        detail(f"  {label}: tile shifted {dx:+.1f}, {dy:+.1f} mm to make room for the prime tower")
    if not quiet and not clear:
        warn(f"no clear spot for the prime tower on plate {label}; using the spot farthest from the tile")
    return x, y, dx, dy


def write_bambu_project(cfg, path, plates, bed_w, bed_d, template=None, profile=True, tower=True, bar_label="Writing plates", slots=None):
    """plates = [dict(name, items=[dict(name, load()->(V, F, is_tile|None), place=(x, y)|None)])]. is_tile True = a tile (dual-nozzle zone, layer ranges, modifier).
    Streams one multi-plate Bambu-style 3MF; each item is its own object on its own plate (place None = centred).
    template = project 3MF to take the settings from (None = BAMBU_TEMPLATE_3MF); profile = write the variable layer height
    profile; tower = autoplace the prime tower. The mounting templates pass profile=False, tower=False.
    bar_label None = no progress bar (single-tile projects, written inside the tile workers).
    slots = the filaments it uses, if fewer than the map (keys, layout). An output node's files have only those, in slots 1, 2, 3, ... (filaments.py)."""
    import zipfile
    from xml.sax.saxutils import quoteattr
    n = len(plates)
    builds, objs_cfg, plates_cfg = [], [], []
    tpl_raw = read_template_raw(cfg, template)                     # global settings (prime tower, printer, filaments, ...) come from the template
    tpl = parse_template_settings(tpl_raw)
    plate_meta = read_template_plate_meta(cfg, template)
    used = getattr(cfg, "FILAMENTS", None) and not filaments.is_mixed(tpl) and (slots or cfg.FILAMENTS)      # else every slot stays where it is
    new = (lambda slot: used.index(slot) + 1) if used else (lambda slot: slot)
    all_tpl = tpl
    if used and tpl:
        plate_meta, tpl = filaments.compact_plate(plate_meta, tpl, used), filaments.compact(tpl, used)
    tower_size = tower_box(cfg, tpl) if tower else None
    tower_on = tower_size is not None
    tower_w, tower_d, tower_brim = tower_size or (None, None, None)
    no_go = layout.template_exclude(tpl)               # X1 / P1: a corner of the plate the printer keeps for itself
    if tower and cfg.PRIME_TOWER_AUTOPLACE and tpl and not tower_on:
        detail("  prime tower is disabled in the template: positions left as in the template")
    if profile and cfg.VARIABLE_LAYER_HEIGHT and tpl:      # the layer profile must stay inside the template's layer-height limits
        lo_ok, hi_need = cfg.LAYER_HEIGHT_ABOVE_SEA_MM, max(h for _, h in cfg.BELOW_SEA_LAYER_PROFILE)
        if _tpl_values(tpl, "min_layer_height") and max(_tpl_values(tpl, "min_layer_height")) > lo_ok + 1e-9:
            warn(f"template min_layer_height {max(_tpl_values(tpl, 'min_layer_height')):g} is above the {lo_ok:g} mm layers used above sea level")
        if _tpl_values(tpl, "max_layer_height") and min(_tpl_values(tpl, "max_layer_height")) < hi_need - 1e-9:
            warn(f"template max_layer_height {min(_tpl_values(tpl, 'max_layer_height')):g} is below the {hi_need:g} mm layers used below sea level")
    placed_angles = {}                                # item name -> rotation about Z (rad) actually used
    tower_xy = []                                     # prime tower lower-left corner per plate (plate-local mm)
    obj_heights = []                                  # z-extent of each model object, in object order (profile object_id = index + 1)
    used_paint = set()                                # filament slots that may be painted on any tile
    CH = 100000
    oid = 0
    prusa = is_prusa(cfg)
    paint_attr = PRUSA_PAINT if prusa else "paint_color"
    ct, rels = _bambu_ct_rels()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", rels)
        with z.open("3D/3dmodel.model", "w", force_zip64=True) as f:
            def w(txt):
                f.write(txt.encode("utf-8"))
            w(_prusa_model_header() if prusa else      # Bambu: same Studio version as the template, so Studio doesn't treat it as an older file
              _bambu_model_header(cfg, read_template_app_version(cfg, template)))
            w("<resources>\n")
            plate_iter = plates if bar_label is None else progress_iter(plates, bar_label, name=lambda p: p["name"])
            for pi, plate in enumerate(plate_iter):
                ox, oy = _plate_origin(pi, n, bed_w, bed_d)
                inst = []
                fp = []                                       # footprints (plate-local) of everything on this plate
                recs = []                                     # placement record per item (to re-issue transforms after a tile shift)
                has_tile = False                              # key-only plates are single-filament: no tower is printed there
                for it in plate["items"]:
                    _res = it["load"]()
                    V, F, tile_obj = _res[:3]
                    paint = _res[3] if len(_res) > 3 else None          # painted triangles: filament slot per triangle (tiles only)
                    inlay = tile_obj if isinstance(tile_obj, tuple) else None      # (V, F) of the marks inlay
                    tile_obj = tile_obj is not None
                    oid += 1
                    mesh_id = oid
                    with_mod = cfg.LAND_MODIFIER_ENABLED and tile_obj and has_land(cfg, V)
                    # PrusaSlicer: the inlay and the modifier box are more triangles of the same mesh (volumes = ranges of them)
                    extra = ([inlay] if prusa and inlay is not None else []) + ([_modifier_box(cfg, V)] if prusa and with_mod else [])
                    w(f'<object id="{oid}" type="model"><mesh>\n<vertices>\n')
                    for a in range(0, len(V), CH):
                        w("\n".join(f'<vertex x="{x:.6f}" y="{y:.6f}" z="{zz:.6f}"/>' for x, y, zz in V[a:a + CH].tolist()) + "\n")
                    for Ve, _ in extra:
                        w("\n".join(f'<vertex x="{x:.6f}" y="{y:.6f}" z="{zz:.6f}"/>' for x, y, zz in np.asarray(Ve).tolist()) + "\n")
                    w("</vertices>\n<triangles>\n")
                    if paint is not None:
                        used_paint.update(cfg.PAINT_SLOTS)
                    for a in range(0, len(F), CH):                 # as Python numbers a mesh takes about eight times the room
                        some = None if paint is None else paint[a:a + CH]
                        w(_triangle_lines(F[a:a + CH].tolist(), filaments.recode(some, used) if used and some is not None else some, paint_attr) + "\n")
                    ranges, nv, nf = [(0, len(F) - 1)], len(V), len(F)
                    for Ve, Fe in extra:
                        w(_triangle_lines((np.asarray(Fe) + nv).tolist()) + "\n")
                        ranges.append((nf, nf + len(Fe) - 1))
                        nv, nf = nv + len(Ve), nf + len(Fe)
                    w("</triangles>\n</mesh></object>\n")
                    inlay_id = mod_id = None
                    if not prusa and inlay is not None:     # marks inlay: its own part with its own filament
                        oid += 1
                        inlay_id = oid
                        w(_mesh_object_xml(inlay_id, *inlay))
                    if not prusa and with_mod:              # modifier part
                        oid += 1
                        mod_id = oid
                        Vb, Fb = _modifier_box(cfg, V)
                        w(_mesh_object_xml(mod_id, Vb, Fb, otype="other"))
                    multi = not prusa and (with_mod or inlay is not None)
                    if multi:                         # assembly object (tile + inlay + modifier)
                        oid += 1
                        w(_assembly_object_xml(oid, mesh_id, mod_id, inlay_id))   # oid now = assembly id (the build item / settings object)
                    lo, hi = V.min(axis=0), V.max(axis=0)
                    obj_heights.append(float(hi[2] - lo[2]))
                    ex, ey = hi[0] - lo[0], hi[1] - lo[1]
                    ang = 0.0                           # rotation about Z, radians CCW
                    xy = V[:, :2]
                    hull_xy = np.asarray(shapely.convex_hull(shapely.multipoints(xy)).exterior.coords)[:-1]
                    # tiles use both nozzles -> dual-nozzle zone; keys are single-filament -> whole bed
                    zw, zd = (cfg.DUAL_W_MM, cfg.DUAL_D_MM) if tile_obj else (bed_w, bed_d)
                    has_tile = has_tile or tile_obj
                    is_tile = tile_obj and it.get("place") is None      # centred tiles may be turned for balance and slid for the tower
                    zone_name = "dual-nozzle zone" if tile_obj else "bed"
                    if it.get("force_ang") is not None:             # a template: same turn as its tile on the tile's plate
                        ang = float(it["force_ang"])
                        if ang:
                            detail(f"  {it['name']}: turned {np.degrees(ang):+.1f} deg to match its tile")
                    else:
                        # any angle: the turn that leaves the most room, then the most even margins on all four sides
                        # (placed items, i.e. keys, and ROTATE_FOR_BALANCE = false: turned only when they don't fit as is)
                        ang, mx, my, fits = best_plate_angle(hull_xy, zw, zd, balance=cfg.ROTATE_FOR_BALANCE and is_tile,
                                                             min_gain=cfg.ROTATE_MIN_GAIN_MM)
                        if tile_obj:
                            detail(f"  {it['name']}: turned {np.degrees(ang):+.1f} deg; margins in the {zone_name}: "
                                   f"{mx:.1f} mm left/right, {my:.1f} mm front/back")
                        if not fits:
                            warn(f"{it['name']} is {ex:.1f} x {ey:.1f} mm, larger than the {zw:g} x {zd:g} mm {zone_name} at every angle "
                                 f"(best turn {np.degrees(ang):+.1f} deg still overhangs by {-min(mx, my):.1f} mm per side)")
                    x0f, y0f, x1f, y1f = _rot_bounds(hull_xy, ang)
                    ex, ey = x1f - x0f, y1f - y0f
                    if it.get("force_ang") is not None and (ex > zw or ey > zd):
                        warn(f"{it['name']} is {ex:.1f} x {ey:.1f} mm after matching its tile's turn, larger than the {zw:g} x {zd:g} mm {zone_name}")
                    mnx, mny, _, _ = _rot_bounds(hull_xy, ang)
                    px, py = it.get("place") or (((sum(dual_zone_x(cfg, bed_w)) if tile_obj else bed_w) - ex) / 2.0, (bed_d - ey) / 2.0)
                    c_, s_ = _rot_cs(ang)
                    pts = np.column_stack([c_ * hull_xy[:, 0] - s_ * hull_xy[:, 1] + px - mnx,
                                           s_ * hull_xy[:, 0] + c_ * hull_xy[:, 1] + py - mny])
                    fp.append(shapely.convex_hull(shapely.multipoints(pts)))
                    placed_angles[it["name"]] = ang
                    recs.append(dict(bi=len(builds), oid=oid, ang=ang, mn=(mnx, mny), px=px, py=py, lo=lo, hi=hi, fi=len(fp) - 1, tile=is_tile))
                    tf = _item_tf(recs[-1], ox, oy, 0.0, 0.0)
                    builds.append(f'<item objectid="{oid}" printable="1" transform="{tf}"/>')
                    if prusa:
                        vols = [(*ranges[0], it["name"], "ModelPart", 0, ())]
                        if inlay is not None:
                            vols.append((*ranges[1], "marks", "ModelPart", new(cfg.MARK_FILAMENT), ()))
                        if with_mod:
                            vols.append((*ranges[-1], "land_top_surface", "ParameterModifier", 0, _prusa_modifier_settings(cfg)))
                        objs_cfg.append(_prusa_object_cfg(cfg, oid, it["name"], new(_tile_extruder(cfg) if tile_obj else cfg.BAMBU_SEA_FILAMENT), vols))
                    elif multi:
                        objs_cfg.append(_bambu_multipart_cfg(cfg, oid, it["name"], new(_tile_extruder(cfg)), mesh_id, mod_id, inlay_id, inlay_id and new(cfg.MARK_FILAMENT)))
                    else:
                        ext = new(cfg.BAMBU_SEA_FILAMENT)             # keys / templates stay single colour
                        objs_cfg.append(f' <object id="{oid}">\n  <metadata key="name" value={quoteattr(it["name"])}/>\n'
                                        f'  <metadata key="extruder" value="{ext}"/>\n </object>')
                    inst.append(f'  <model_instance>\n   <metadata key="object_id" value="{oid}"/>\n'
                                f'   <metadata key="instance_id" value="0"/>\n'
                                f'   <metadata key="identify_id" value="{1000 + oid}"/>\n  </model_instance>')
                    del V, F, inlay
                if not no_go.is_empty and fp:          # everything on the plate slides together, the least it takes
                    shift = layout.clear_shift(fp, no_go, layout.zone_limits(cfg, bed_w, bed_d, tiles=has_tile), cfg.TILE_SHIFT_STEP_MM)
                    if shift is None:
                        warn(f"plate {plate['name']}: no room beside the corner of the plate the printer keeps for itself; Studio will ask to move it")
                    elif shift != (0.0, 0.0):
                        detail(f"  {plate['name']}: shifted {shift[0]:+.1f}, {shift[1]:+.1f} mm, off the corner of the plate the printer keeps for itself")
                        fp = [translate(f, *shift) for f in fp]
                        for r in recs:
                            r["px"], r["py"] = r["px"] + shift[0], r["py"] + shift[1]
                            builds[r["bi"]] = f'<item objectid="{r["oid"]}" printable="1" transform="{_item_tf(r, ox, oy, 0.0, 0.0)}"/>'
                if tower_on:
                    tx, ty, sdx, sdy = find_prime_tower_spot(cfg, fp, bed_w, bed_d, plate["name"], tower_w, tower_d,
                                                             tower_brim + cfg.PRIME_TOWER_GAP_MM, quiet=not has_tile,
                                                             movable={r["fi"] for r in recs if r["tile"]}, no_go=no_go)
                    tower_xy.append((tx, ty))
                    if sdx or sdy:                    # slide the tiles; the tower spot was chosen for the shifted position
                        for r in recs:
                            if r["tile"]:
                                builds[r["bi"]] = (f'<item objectid="{r["oid"]}" printable="1" '
                                                   f'transform="{_item_tf(r, ox, oy, sdx, sdy)}"/>')
                plates_cfg.append(f' <plate>\n  <metadata key="plater_id" value="{pi + 1}"/>\n'
                                  f'  <metadata key="plater_name" value={quoteattr(plate["name"])}/>\n'
                                  f'  <metadata key="locked" value="false"/>\n' +
                                  "".join(f'  <metadata key="{k}" value={quoteattr(v)}/>\n' for k, v in plate_meta) +
                                  "\n".join(inst) + "\n </plate>")
            w("</resources>\n<build>\n" + "\n".join(builds) + "\n</build>\n</model>")
        if prusa:
            z.writestr("Metadata/Slic3r_PE_model.config", '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n' + "\n".join(objs_cfg) + "\n</config>\n")
        else:
            z.writestr("Metadata/model_settings.config",
                       '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n' + "\n".join(objs_cfg) + "\n" +
                       "\n".join(plates_cfg) + "\n</config>")
        if profile and cfg.VARIABLE_LAYER_HEIGHT and obj_heights:
            z.writestr("Metadata/Slic3r_PE_layer_heights_profile.txt" if prusa else "Metadata/layer_heights_profile.txt", layer_profile_text(cfg, obj_heights))
        if prusa:                                         # no settings: PrusaSlicer uses those picked in it; the wipe tower goes where we found room
            conf = layout.read_prusa_config(getattr(cfg, "PRUSA_CONFIG", None))
            painted = used_paint & set(used or used_paint)
            if len(tower_xy) == 1 and has_tile:            # one bed, with colours to change (keys alone print in one)
                x, y = tower_xy[0]
                z.writestr("Metadata/Prusa_Slicer_wipe_tower_information.xml", '<?xml version="1.0" encoding="utf-8"?>\n'
                           f'<wipe_tower_information bed_idx="0" position_x="{x:.2f}" position_y="{y:.2f}" rotation_deg="0"/>\n')
                detail(f"  wipe tower ({tower_w:g} mm wide, " + ("from the PrusaSlicer config" if conf else "PrusaSlicer's default assumed") + ") placed clear of the tile")
            if used_paint and (tools := layout.prusa_tools(conf)) and (need := max(map(new, painted | {cfg.BAMBU_SEA_FILAMENT}))) > tools:
                warn(f"painting uses tools up to {need}, but the PrusaSlicer config has {tools}. Use fewer colours, or a printer with more tools "
                     f"(tool {new(cfg.BAMBU_SEA_FILAMENT)} = sea, tools {sorted(map(new, painted))} = painted, tool {new(cfg.LAND_BASE_FILAMENT)} = stone).")
        elif tpl_raw is not None:
            out = tpl_raw                                 # default: the template's settings byte for byte
            if used_paint and tpl:                        # colours come from the template; just check it has enough filament slots
                cols = all_tpl.get("filament_colour")
                need = max(used_paint & set(used or used_paint) | {cfg.BAMBU_SEA_FILAMENT})
                if not (isinstance(cols, list) and len(cols) >= need):
                    warn(f"painting uses filament slots up to {need}, but the template has "
                         f"{len(cols) if isinstance(cols, list) else 'no'} filaments. Add filaments in Studio and re-save the template "
                         f"(slot {cfg.BAMBU_SEA_FILAMENT} = sea, slots {sorted(used_paint)} = painted, slot {cfg.LAND_BASE_FILAMENT} = stone).")
            if tpl is not all_tpl:
                out = json.dumps(tpl, indent=4, ensure_ascii=False).encode("utf-8")
            if tower_xy and tpl:                          # beside the filaments only the tower position changes; every other setting is kept
                tpl["wipe_tower_x"] = [f"{x:.2f}" for x, _ in tower_xy]      # one entry per plate
                tpl["wipe_tower_y"] = [f"{y:.2f}" for _, y in tower_xy]
                out = json.dumps(tpl, indent=4, ensure_ascii=False).encode("utf-8")
                detail(f"  prime tower ({tower_w:g} mm wide, brim {tower_brim:g} mm, from the template) placed clear of the tile on {len(tower_xy)} plates")
            z.writestr("Metadata/project_settings.config", out)
            detail(f"  project settings (printer, filaments, prime tower, ...) taken from {template or cfg.BAMBU_TEMPLATE_3MF}")
        else:
            warn("no template 3MF found, so Studio may load the objects without creating the plates")
    return placed_angles


def layout_shape(cfg, job, idx, ov, pockets):
    """One tile's sheet of the layout: (its shape in mm, empty if there is none; the angle it is turned by; the place on the map, in metres, it is
    measured from and turned about; a note if number or arrow found no room). Everything in it is cut all the way through."""
    cell, nothing = job.grid.at[idx, "geometry"], (Polygon(), 0.0, (0.0, 0.0), "")
    area = polys_only(cell.intersection(ov))
    if cfg.TEMPLATES_DOVETAILS and pockets.get(idx):                   # bow-tie pockets
        area = polys_only(area.difference(shapely.union_all(pockets[idx])))
    holes = mount_circles(cfg, job.mount_points, cell, cfg.TEMPLATES_MOUNT_HOLE_DIAMETER_MM)
    if holes:
        area = polys_only(area.difference(shapely.union_all(holes)))
    if area.is_empty:
        return nothing
    tile_poly = job.areas[idx].intersection(job.outline_union)               # the tile's own footprint (bullnose skirt included) decides its orientation
    foot = tile_poly if not tile_poly.is_empty else area
    minx, miny, _, _ = foot.bounds
    rot, _ = min_mbr_frame(to_local_mm(cfg, polys_only(foot), minx, miny))     # same turn as the matching tile, so they line up
    area_mm, note = shp_rotate(to_local_mm(cfg, area, minx, miny), rot, origin=(0, 0), use_radians=True), ""
    if cfg.MARKS_ENABLED:                                              # tile ID + north arrow
        marks, note = template_marks_mm(cfg, area_mm, rot, tile_label(job, idx))
        if marks is not None:
            area_mm = polys_only(area_mm.difference(marks))
    return area_mm, rot, (minx, miny), note


def build_templates(cfg, job, ov, pockets, key_groups, path):
    """Layout templates (with the bow-tie pockets cut through): every tile's grid cell clipped to ov, the layout border, extruded straight up
    TEMPLATES_HEIGHT_MM (plain vertical walls). One plate per tile in the file `path`, settings from TEMPLATES_BAMBU_TEMPLATE_3MF.
    Returns the number of plates; 0 = nothing to make, no file."""
    plates, skipped, no_marks, n_cut, n_holes, n_marks = [], [], [], 0, 0, 0
    for idx in progress_iter(job.grid.index, "Template shapes", name=lambda i: job.tile_tags[i]):
        cell = job.grid.at[idx, "geometry"]
        if cell is None or cell.is_empty:
            continue
        area_mm, _rot, _corner, mnote = layout_shape(cfg, job, idx, ov, pockets)
        if mnote:
            no_marks.append(job.tile_tags[idx])
            detail(f"  {job.tile_tags[idx]}_template:{mnote}")
        if area_mm.is_empty:
            skipped.append(job.tile_tags[idx])
            continue
        n_cut += len(pockets.get(idx, [])) if cfg.TEMPLATES_DOVETAILS else 0
        n_holes += len(mount_circles(cfg, job.mount_points, cell, cfg.TEMPLATES_MOUNT_HOLE_DIAMETER_MM))
        n_marks += cfg.MARKS_ENABLED and not (mnote and (" + " in mnote or "/" in mnote or cfg.MARK_ID_ENABLED != cfg.MARK_ARROW_ENABLED))   # unless none found room

        def load(g=area_mm):
            m = extrude_local_mm(g, cfg.TEMPLATES_HEIGHT_MM, 0.0)
            lo = m.bounds[0]
            m.apply_translation([-lo[0], -lo[1], 0.0])
            return np.asarray(m.vertices, dtype=np.float64), np.asarray(m.faces, dtype=np.int32), None

        name = job.tile_tags[idx] + "_template"
        tile_ang = read_tile_angle(cfg, os.path.join(cfg.OUTPUT_FOLDER, job.tile_tags[idx] + ".3mf"))   # same turn as the tile got on its own plate
        plates.append(dict(name=name, items=[dict(name=name, load=load, force_ang=tile_ang)]))
    if skipped:
        detail("Templates: no overhang area in " + ", ".join(skipped) + " (no template made)")
    if no_marks:
        warn("templates without room for the full ID/arrow: " + ", ".join(no_marks))
    if not plates:
        return 0
    tpl_path = cfg.TEMPLATES_BAMBU_TEMPLATE_3MF
    if tpl_path and not os.path.exists(tpl_path):
        warn(f"{tpl_path} not found; templates are written without project settings")
        tpl_path = None
    bed_w, bed_d = template_bed_size(parse_template_settings(read_template_raw(cfg, tpl_path)), cfg.BED_W_MM, cfg.BED_D_MM)
    n_tpl_keys = n_key_plates = 0
    if cfg.TEMPLATES_DOVETAILS and key_groups:        # extra plate(s) with the bow-tie keys, as thick as the templates
        key_plates = _plates_of_keys(cfg, key_groups, tpl_path)[2]
        for i, items in enumerate(key_plates):
            plates.append(dict(name="template_keys" if len(key_plates) == 1 else f"template_keys_{i + 1}", items=items))
        n_key_plates, n_tpl_keys = len(key_plates), sum(c for _, _, c in key_groups)
    write_plates(cfg, path, plates, bed_w, bed_d, template=tpl_path, profile=False, tower=False, bar_label="Templates", slots=(cfg.BAMBU_SEA_FILAMENT,))
    if n_tpl_keys:
        detail(f"  {n_tpl_keys} template keys ({cfg.TEMPLATES_HEIGHT_MM:g} mm thick) on {n_key_plates} extra plate(s)")
    detail(f"  templates: {cfg.TEMPLATES_HEIGHT_MM:g} mm tall, {n_cut} bow-tie cut-outs, {n_holes} mounting holes, {n_marks} ID/arrow cut-outs (all through)")
    return len(plates)


def save_mesh(path, V, F, inlay=None, paint=None):
    """A tile as no slicer writes it (OUTPUT_FORMAT "mesh"): the arrays write_tile_project gets, so a file written from them later is the same,
    byte for byte. Paint as an index into a table of its strings: no pickle."""
    found = {"V": np.asarray(V, dtype=np.float32), "F": np.asarray(F, dtype=np.int32)}
    if inlay is not None:
        found["inlay_V"], found["inlay_F"] = np.asarray(inlay[0], dtype=np.float32), np.asarray(inlay[1], dtype=np.int32)
    if paint is not None:
        table = sorted(set(paint))                       # as text end to end: an array of strings gives each the room of the longest, tens of GB on a big flat tile
        place = {text: k for k, text in enumerate(table)}
        found["paint"] = np.fromiter((place[text] for text in paint), dtype=np.int32, count=len(paint))
        found["paint_text"] = np.frombuffer("".join(table).encode("ascii"), dtype=np.uint8)
        found["paint_ends"] = np.cumsum([0, *map(len, table)], dtype=np.int64)
    with open(path, "wb") as fh:
        np.savez_compressed(fh, **found)


def load_mesh(path):
    """(V float32, F int32, inlay (V, F) or None, paint strings or None) of save_mesh's file."""
    with np.load(path, allow_pickle=False) as z:
        inlay = (z["inlay_V"], z["inlay_F"]) if "inlay_V" in z else None
        if "paint" not in z:
            return z["V"], z["F"], inlay, None
        if "paint_table" in z:                               # files from before 2026-12-21
            table = z["paint_table"].tolist()
        else:
            text, ends = z["paint_text"].tobytes().decode("ascii"), z["paint_ends"].tolist()
            table = [text[a:b] for a, b in zip(ends, ends[1:])]
        return z["V"], z["F"], inlay, [table[k] for k in z["paint"].tolist()]


def export_tile(cfg, mesh, out_base, inlay=None, paint=None):
    """Write the tile in OUTPUT_FORMAT. The tile is one mesh; the marks inlay (if any) is a separate closed shell.
    3MF: a complete one-plate Bambu project (write_tile_project). mesh: save_mesh's file, for the output nodes of a graph."""
    if cfg.OUTPUT_FORMAT == "stl":
        tmp = out_base + ".stl.part"
        (trimesh.util.concatenate([mesh, inlay]) if inlay is not None else mesh).export(tmp, file_type="stl")
        os.replace(tmp, out_base + ".stl")
    elif cfg.OUTPUT_FORMAT == "mesh":
        tmp = out_base + ".npz.part"
        save_mesh(tmp, mesh.vertices, mesh.faces, None if inlay is None else (inlay.vertices, inlay.faces), paint)
        os.replace(tmp, out_base + ".npz")
    else:
        tmp = part_path(cfg, out_base + ".3mf")
        write_tile_project(cfg, tmp, os.path.basename(out_base), np.asarray(mesh.vertices, dtype=np.float32),
                           np.asarray(mesh.faces, dtype=np.int32),
                           None if inlay is None else (np.asarray(inlay.vertices, dtype=np.float32),
                                                       np.asarray(inlay.faces, dtype=np.int32)),
                           paint=paint)
        os.replace(tmp, out_base + ".3mf")


def output_path(cfg, tag):
    """The file of a tile, the keys or the layout. For PrusaSlicer, which keeps no plates apart in one file, the keys and the layout are
    folders instead, with a file per plate (`write_plates`)."""
    if tag in (KEYS, LAYOUT):
        name = cfg.DOVETAIL_KEYS_FILE if tag == KEYS else LAYOUT + ".3mf"
        return os.path.join(cfg.OUTPUT_FOLDER, os.path.splitext(name)[0] if is_prusa(cfg) else name)
    return os.path.join(cfg.OUTPUT_FOLDER, tag + {"3mf": ".3mf", "stl": ".stl", "mesh": ".npz"}[cfg.OUTPUT_FORMAT])


def output_exists(cfg, tag):
    return os.path.exists(output_path(cfg, tag))


def remove_output(path):
    if os.path.isdir(path):
        shutil.rmtree(path)
    elif os.path.exists(path):
        os.remove(path)


def output_bytes(path):
    """Size of a file, or of all the files in a folder of them."""
    return sum(f.stat().st_size for f in Path(path).iterdir()) if os.path.isdir(path) else os.path.getsize(path)


def part_path(cfg, path):
    """Where a file is written before it replaces path: next to it, or in PART_FOLDER (an output node's interim folder), so a run that is stopped
    leaves no half file in the user's folder. Both are in the project folder: os.replace moves it."""
    if not getattr(cfg, "PART_FOLDER", None):
        return path + ".part"
    os.makedirs(cfg.PART_FOLDER, exist_ok=True)
    return os.path.join(cfg.PART_FOLDER, os.path.basename(path) + ".part")


def write_plates(cfg, path, plates, bed_w, bed_d, **kw):
    """write_bambu_project into `path` by way of a .part. PrusaSlicer: `path` is a folder with one project per plate, each on its first bed:
    where it puts the other beds depends on the printer's bed model, which isn't known here."""
    tmp = part_path(cfg, path)
    remove_output(tmp)
    if is_prusa(cfg):
        os.makedirs(tmp)
        for plate in plates:
            write_bambu_project(cfg, os.path.join(tmp, plate["name"] + ".3mf"), [plate], bed_w, bed_d, **(kw | {"bar_label": None}))
    else:
        write_bambu_project(cfg, tmp, plates, bed_w, bed_d, **kw)
    remove_output(path)
    os.replace(tmp, path)


def check_replaceable(path):
    """Windows doesn't let go of a file another program has open: better said now than after an hour's work."""
    for p in [path, *(map(str, Path(path).iterdir()) if os.path.isdir(path) else ())]:
        try:
            if os.path.exists(p):
                os.replace(p, p)
        except OSError as e:
            raise SystemExit(f"{p} can't be replaced: {e.strerror}. Close the program that has it open and run again.")


class TileRecord:
    """What every tile in OUTPUT_FOLDER was built with (OUTPUT_FOLDER.built.json), so some can be built anew while the others stay as they are.

    {file name: {"sig", "fit": fingerprints of what it was built with and how it was put on its plate; "empty": why there is no file;
    "coming": [sig, fit, stamp of the file then]: is being replaced}}. The last is written before a tile is built: a run can be stopped between
    putting a file in place and writing that down, and then the file's stamp tells which one it is."""

    def __init__(self, cfg):
        self.cfg, self.path, self.files = cfg, cfg.OUTPUT_FOLDER + ".built.json", {}
        try:
            with open(self.path, encoding="utf-8") as fh:
                self.files = json.load(fh)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            warn(f"{self.path} can't be read ({e}): the tiles that are there count as out of date")
        for name, rec in self.files.items():
            sig, fit, before = rec.pop("coming", (None, None, None))
            now = self._stamp(name)
            if sig and now and now != before:
                self.files[name] = {"sig": sig, "fit": fit}

    def _stamp(self, name):
        try:
            s = os.stat(os.path.join(self.cfg.OUTPUT_FOLDER, name))
            return [s.st_size, s.st_mtime_ns]
        except OSError:
            return None

    def name(self, tag):
        return os.path.basename(output_path(self.cfg, tag))

    def of(self, tag):
        return self.files.get(self.name(tag), {})

    def there(self, tags):
        """Files of tiles in the folder: of these tiles, and those of other grids built before."""
        apart = {f(n) for n in (LAYOUT + ".3mf", self.cfg.DOVETAIL_KEYS_FILE) for f in (str, lambda n: os.path.splitext(n)[0])}     # either slicer's
        return sorted(n for n in {*self.files, *map(self.name, tags)} - apart if self._stamp(n))

    def starts(self, tags, sig, fit):
        for name in map(self.name, tags):
            self.files.setdefault(name, {})["coming"] = [sig, fit, self._stamp(name)]
        self.save()

    def done(self, tag, sig, fit):
        self.files[self.name(tag)] = {"sig": sig, "fit": fit}
        self.save()

    def empty(self, tag, sig, why):
        """Nothing to build here. A file from before is of no use any more."""
        remove_output(output_path(self.cfg, tag))
        self.files[self.name(tag)] = {"sig": sig, "empty": why}
        self.save()

    def failed(self, tag):
        self.files[self.name(tag)].pop("coming", None)
        self.save()

    def save(self):
        tmp = self.path + ".part"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.files, fh, indent=1, sort_keys=True)
        os.replace(tmp, self.path)


def paint_eligible(cfg, mesh):
    """bool array per face: upward-facing LAND triangles, the only ones lakes, rivers and glaciers may be painted on.
    Walls, the back, the bullnose and the flat sea are never painted with them."""
    if len(mesh.faces) == 0:
        return np.zeros(0, dtype=bool)
    ctr = mesh.triangles_center
    z_min = cfg.SEA_Z + max(cfg.COAST_STEP_MM * 0.5, 0.01)
    return (ctr[:, 2] > z_min) & (mesh.face_normals[:, 2] > 0.1)


def _boundary_dist_fn(poly):
    """f(x, y) -> unsigned distance (mm) from points to the outline of poly (same frame), via an STRtree of its segments."""
    segs = []
    for g in shapely.get_parts(poly.boundary):
        c = np.asarray(g.coords)[:, :2]
        if len(c) >= 2:
            segs.append(np.stack([c[:-1], c[1:]], axis=1))
    if not segs:
        f = lambda x, y, upto=None: np.full(np.shape(x), np.inf)
        f.crosses = lambda corners: np.zeros(len(corners), dtype=bool)
        f.within = lambda x, y, r: np.zeros(len(x), dtype=bool)
        return f
    S = np.concatenate(segs)
    S = S[np.any(S[:, 0] != S[:, 1], axis=1)]
    tree = shapely.STRtree(shapely.linestrings(S))

    def f(x, y, upto=None):
        """upto: only distances up to this matter, farther ones come back as inf. The search then stays near each point: without it,
        points far from every outline (inside the Greenland ice sheet) made the nearest search take 94% of a 33 min tile."""
        if upto is None:
            _, d = tree.query_nearest(shapely.points(x, y), return_distance=True, all_matches=False)
            return np.asarray(d, dtype=np.float64)
        out = np.full(np.shape(x), np.inf)
        if np.size(x):
            (qi, _), d = tree.query_nearest(shapely.points(x, y), max_distance=float(upto), return_distance=True, all_matches=False)
            out[qi] = d
        return out

    def crosses(corners):
        """bool per triangle (corners (n, 3, 2), seen from above): does the outline touch it? Walls are nearly upright, so these
        triangles are slivers: grown by a hair, so that one with no width still counts what crosses it."""
        hit = np.zeros(len(corners), dtype=bool)
        if len(corners):
            lo, hi = corners.min(axis=1) - 2e-6, corners.max(axis=1) + 2e-6
            near = np.unique(tree.query(shapely.box(lo[:, 0], lo[:, 1], hi[:, 0], hi[:, 1]))[0])     # growing them is slow: only those with an outline near
            c = corners[near]
            rings = shapely.linestrings(np.concatenate([c, c[:, :1]], axis=1))
            qi, _ = tree.query(shapely.buffer(rings, 1e-6, quad_segs=1), predicate="intersects")
            hit[near[qi]] = True
        return hit

    def within(x, y, r):
        """bool per point: does the outline come within r (one per point) of it? Small r: every piece that near is looked up, which is up to 3
        times faster than finding the nearest one; around a big face that could be the whole outline, so there the nearest one it is."""
        hit = np.zeros(len(x), dtype=bool)
        small = r <= 1.0
        k = np.flatnonzero(small)
        if len(k):
            hit[k[tree.query(shapely.points(x[k], y[k]), predicate="dwithin", distance=r[k])[0]]] = True
        k = np.flatnonzero(~small)
        if len(k):
            hit[k] = f(x[k], y[k], r[k].max()) <= r[k]
        return hit
    f.crosses, f.within = crosses, within
    return f


# ---------------------------------------------------------------- painting (polygon masks)
# First every face that crosses sea level is cut exactly at SEA_Z, and every face above sea level (walls and steep faces included) gets
# LAND_BASE_FILAMENT (stone) as its base colour. Paint layers are then polygons in the final tile frame, in the order of
# cfg.PAINT (later wins), on upward-facing land only. Every vertex gets one signed-distance "field" per polygon (<= 0 inside). Triangles with an edge longer than PAINT_SPLIT_MIN_EDGE_MM
# (big flat blocks) are cut exactly along each field's zero contour (new vertices on the existing surface: the shape does not change, the
# mesh stays watertight); small terrain triangles are not cut. Then every triangle is painted as a TriangleSelector subdivision tree
# (paint_trees): where a polygon outline crosses it, it is split 4 ways (paint only, no new geometry) down to PAINT_LEAF_MM, and each leaf
# takes the colour of the topmost layer containing its centre. Land no layer covers keeps the stone base.
PAINT_SNAP_MM = 1e-3
STONE_MIN_ABOVE_SEA_MM = 0.01   # a face is stone if it lies at/above sea level and reaches more than this above it (the bullnose skirt sits
                                # only 0.001 mm above sea level and must stay sea-coloured; the first land layer is sliced 0.04 mm up)   # a contour cut closer than this to an existing vertex reuses that vertex (no near-duplicate vertices or sliver triangles)


def _upward_land(cfg, P, F, chunk=1000000):
    """bool per face: upward-facing land (the only faces painting can touch), same test as paint_eligible.
    Worked out `chunk` faces at a time, so a big tile never holds a full (faces x 3 x 3) array."""
    out = np.empty(len(F), dtype=bool)
    z_min = cfg.SEA_Z + max(cfg.COAST_STEP_MM * 0.5, 0.01)
    for a in range(0, len(F), chunk):
        tri = P[F[a:a + chunk]]
        nz = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        nrm = np.linalg.norm(nz, axis=1)
        out[a:a + chunk] = (nz[:, 2] > 0.1 * np.maximum(nrm, 1e-30)) & (tri[:, :, 2].mean(axis=1) > z_min)
    return out


def _split_by_field(cfg, P, Fld, F, col, min_edge=0.0, land_only=True, only=None):
    """Cut triangles of F along the zero contour of Fld[:, col] (sides: > 0 and <= 0). Only triangles whose longest edge exceeds
    min_edge (mm; 0 = all) are cut along the contour; the neighbours that share a cut edge are subdivided just enough to use the
    same new vertex (a fan from it), so the mesh stays watertight (no T-junctions) and the cutting never spreads along the contour.
    New vertices are appended to P and Fld (all fields interpolated linearly along the cut edge). land_only=False cuts every crossing
    face (used for the sea-level cut), not only paintable land; only = bool per face: cut none but these. Returns (P, Fld, F)."""
    f = Fld[:, col]
    pos = f[F] > 0
    cnt = pos.sum(axis=1)
    sel = np.nonzero((cnt == 1) | (cnt == 2))[0]
    if len(sel) == 0:
        return P, Fld, F
    ps = pos[sel]
    odd = np.where(cnt[sel] == 1, ps.argmax(axis=1), (~ps).argmax(axis=1))      # the vertex alone on its side of the contour
    ar = np.arange(len(sel))
    a = F[sel][ar, odd]
    b = F[sel][ar, (odd + 1) % 3]
    c = F[sel][ar, (odd + 2) % 3]
    n = len(P)
    if min_edge > 0:
        nrm = lambda u, v: np.linalg.norm(P[u] - P[v], axis=1)
        big = np.maximum(np.maximum(nrm(a, b), nrm(b, c)), nrm(c, a)) > min_edge
    else:
        big = np.ones(len(sel), dtype=bool)
    if land_only:
        big &= _upward_land(cfg, P, F[sel])                                            # only paintable land is cut (never walls, bottom, sea)
    if only is not None:
        big &= only[sel]
    if not big.any():
        return P, Fld, F
    key = lambda u, v: np.minimum(u, v).astype(np.int64) * n + np.maximum(u, v)
    kab, kac = key(a, b), key(a, c)                                               # the two edges that cross the contour
    uk = np.unique(np.concatenate([kab[big], kac[big]]))                          # cut edges: crossing edges of the big triangles
    cab, cac = np.isin(kab, uk), np.isin(kac, uk)
    ulo, uhi = uk // n, uk % n
    flo, fhi = f[ulo], f[uhi]
    t = flo / (flo - fhi)                                                         # flo and fhi are on different sides, so never equal
    elen = np.linalg.norm(P[uhi] - P[ulo], axis=1)
    at_lo = (t * elen < PAINT_SNAP_MM) | (t < 1e-9)                               # contour passes (nearly) through an existing vertex: reuse it
    at_hi = ~at_lo & (((1.0 - t) * elen < PAINT_SNAP_MM) | (t > 1 - 1e-9))
    make = ~(at_lo | at_hi)
    mid = np.where(at_lo, ulo, uhi)
    mid[make] = n + np.arange(int(make.sum()))
    tm = t[make][:, None]
    newP = P[ulo[make]] + tm * (P[uhi[make]] - P[ulo[make]])
    newF = Fld[ulo[make]] + tm * (Fld[uhi[make]] - Fld[ulo[make]])
    newF[:, col] = 0.0
    P = np.concatenate([P, newP])
    Fld = np.concatenate([Fld, newF])
    mab = mid[np.minimum(np.searchsorted(uk, kab), len(uk) - 1)]
    mac = mid[np.minimum(np.searchsorted(uk, kac), len(uk) - 1)]
    both, one_ab, one_ac = cab & cac, cab & ~cac, cac & ~cab
    S = lambda *cols: np.stack(cols, 1)
    # contour cut: tip (a, mab, mac) + quad (mab, b, c, mac). The quad gets the shorter diagonal, except that when the cut snapped onto a
    # itself (mab == a or mac == a) only one diagonal avoids a zero-area triangle folded back onto edge c-a / a-b (a non-manifold edge)
    alt = np.linalg.norm(P[b] - P[mac], axis=1) < np.linalg.norm(P[mab] - P[c], axis=1)
    alt = (alt | (mab == a)) & (mac != a)
    q1, q2 = both & ~alt, both & alt
    tris = np.concatenate([
        S(a[both], mab[both], mac[both]),
        S(mab[q1], b[q1], c[q1]), S(mab[q1], c[q1], mac[q1]),
        S(mab[q2], b[q2], mac[q2]), S(b[q2], c[q2], mac[q2]),
        S(a[one_ab], mab[one_ab], c[one_ab]), S(mab[one_ab], b[one_ab], c[one_ab]),                           # fan from the cut edge a-b
        S(c[one_ac], mac[one_ac], b[one_ac]), S(mac[one_ac], a[one_ac], b[one_ac])])                          # fan from the cut edge c-a
    tris = tris[(tris[:, 0] != tris[:, 1]) & (tris[:, 1] != tris[:, 2]) & (tris[:, 0] != tris[:, 2])]
    keep = np.ones(len(F), dtype=bool)
    keep[sel[both | one_ab | one_ac]] = False
    return P, Fld, np.concatenate([F[keep], tris]).astype(F.dtype)


def _polygon_field(P, F, poly, min_edge):
    """Signed distance (mm) from each vertex to the outline of poly (final tile frame): > 0 outside, <= 0 inside. Used as an extra
    paint field so that triangles with an edge longer than min_edge (mostly big merged flat blocks, e.g. a lake surface or a
    coastal flat) are cut along the polygon outline instead of being painted all-or-nothing from their centre. Within one big
    triangle the outline is approximated by a straight cut. Only vertices of big triangles need the real distance; the others
    only need the right sign."""
    inside = shapely.contains_xy(poly, P[:, 0], P[:, 1])
    fld = np.where(inside, -1.0, 1.0)
    if len(F) == 0:
        return fld
    if min_edge > 0:
        e = lambda i, j: np.linalg.norm(P[F[:, i]] - P[F[:, j]], axis=1)
        big = np.maximum(np.maximum(e(0, 1), e(1, 2)), e(2, 0)) > min_edge
        vi = np.unique(F[big])
    else:
        vi = np.arange(len(P))
    if len(vi):
        d = _boundary_dist_fn(poly)(P[vi, 0], P[vi, 1])
        fld[vi] = np.where(inside[vi], -d, d)
    return fld


PAINT_FACES = 200_000     # faces painted at a time ...
PAINT_NODES = 200_000     # ... and pieces of them looked at at a time: one big face can have thousands


def paint_trees(cfg, P, F, layers, base=None):
    """Paint every triangle as a TriangleSelector tree (see paint_tree_code), so colour borders run THROUGH triangles instead of
    stepping from one whole triangle to the next. layers = [(polygon, filament, eligible-per-face)] in paint order (later wins). A triangle (or sub-triangle) is split 4 ways while a colour border
    crosses it, down to PAINT_LEAF_MM (at most PAINT_MAX_DEPTH levels); each leaf takes the colour at its centre, or the face's
    base colour (base = filament slot per face, 0 = unpainted; None = all 0) where no layer covers it.
    Returns (codes, n_trees, n_leaves): codes = paint_color string per face."""
    lay = []
    for g, slot, elig in layers:
        if g is None or g.is_empty or not elig.any():
            continue
        shapely.prepare(g)
        lay.append((g, slot, elig, _boundary_dist_fn(g)))
    if base is None:
        base = np.zeros(len(F), dtype=np.int32)

    def node_state(X, cx, root, ask):
        st = np.asarray(base, dtype=np.int32)[root]                # the face's base colour unless a layer covers the centre
        clear = np.ones(len(cx), dtype=bool)                      # no layer outline crosses the node
        if lay:
            R = np.max(np.linalg.norm(X[:, :, :2] - cx[:, None, :2], axis=2), axis=1)
            for g, slot, elig, dist in lay:
                k = np.nonzero(elig[root])[0]
                if len(k):
                    st[k[shapely.contains_xy(g, cx[k, 0], cx[k, 1])]] = slot
                    k = k[ask[k] & clear[k]]
                    clear[k] = ~dist.within(cx[k, 0], cx[k, 1], R[k])
        return st, clear

    return _tree_paint(cfg, P, F, node_state)


def _tree_paint(cfg, P, F, node_state):
    """Generic TriangleSelector painting: node_state(X, cx, root, ask) -> (state per node, clear per node), where X = node corners (n, 3, 3),
    cx = node centres (n, 3), root = face index of each node, ask = the nodes whose `clear` counts (the others are not split anyway, and
    they are most of them: working it out for those too took most of the time). A node is split 4 ways unless `clear` (its colour cannot
    change inside it) or it is PAINT_LEAF_MM small / PAINT_MAX_DEPTH deep. Returns (codes per face, n_trees, n_leaves).
    Every face is painted by itself, so PAINT_FACES and PAINT_NODES only decide how much memory it takes."""
    codes = np.empty(len(F), dtype=object)
    plain = {}                                                    # state -> code of a face that isn't split
    n_trees = n_leaves = 0
    for first in range(0, len(F), PAINT_FACES):
        state, child = _paint_nodes(cfg, P, F[first:first + PAINT_FACES], lambda X, cx, root, ask: node_state(X, cx, root + first, ask))
        for i in range(min(PAINT_FACES, len(F) - first)):
            s = int(state[i])
            if s < 0:
                codes[first + i] = paint_tree_code(state, child, i)
                n_trees += 1
            else:
                if s not in plain:
                    plain[s] = paint_code(s) if s else ""
                codes[first + i] = plain[s]
        n_leaves += int((state >= 0).sum())
    return codes, n_trees, n_leaves


def _paint_nodes(cfg, P, F, node_state):
    """The trees of the faces F -> (state, first child) per node, for paint_tree_code; the first len(F) nodes are the faces."""
    nf = len(F)
    tri = P[F]
    edge = np.max(np.linalg.norm(tri - np.roll(tri, -1, axis=1), axis=2), axis=1)
    maxd = np.clip(np.ceil(np.log2(np.maximum(edge, 1e-9) / cfg.PAINT_LEAF_MM)), 0, cfg.PAINT_MAX_DEPTH).astype(np.int32)
    del tri, edge
    state, child, total = np.zeros(nf, dtype=np.int32), np.full(nf, -1, dtype=np.int64), nf
    # still to be looked at: (node ids, face of each, corners as barycentric weights of that face, depth). The newest (deepest) first, so few wait
    todo = [(np.arange(nf), np.arange(nf), np.broadcast_to(np.eye(3), (nf, 3, 3)), 0)]
    while todo:
        ids, root, bc, depth = todo.pop()
        if len(ids) > PAINT_NODES:
            todo.append((ids[PAINT_NODES:], root[PAINT_NODES:], bc[PAINT_NODES:], depth))
            ids, root, bc = ids[:PAINT_NODES], root[:PAINT_NODES], bc[:PAINT_NODES]
        X = np.einsum("nkw,nwd->nkd", bc, P[F[root]])             # corner positions (n, 3, 3)
        last = depth >= maxd[root]
        st, clear = node_state(X, X.mean(axis=1), root, ~last)
        del X
        leaf = clear | last
        state[ids[leaf]] = st[leaf]
        sp = np.nonzero(~leaf)[0]
        state[ids[sp]] = -1
        if not len(sp):
            continue
        new = total + 4 * np.arange(len(sp))
        child[ids[sp]] = new
        total += 4 * len(sp)
        if total > len(state):                                    # room for half as many again, so it doesn't grow with every block
            more = max(total, len(state) * 3 // 2) - len(state)
            state = np.concatenate([state, np.zeros(more, dtype=np.int32)])
            child = np.concatenate([child, np.full(more, -1, dtype=np.int64)])
        a_, b_, c_ = bc[sp, 0], bc[sp, 1], bc[sp, 2]
        mab, mbc, mca = (a_ + b_) / 2, (b_ + c_) / 2, (c_ + a_) / 2
        kids = np.stack([np.stack(t, axis=1) for t in ((a_, mab, mca), (mab, b_, mbc), (mbc, c_, mca), (mab, mbc, mca))], axis=1)
        todo.append(((new[:, None] + np.arange(4)).ravel(), np.repeat(root[sp], 4), kids.reshape(-1, 3, 3), depth + 1))
    return state[:total], child[:total]


WALL_SAMPLE_IN_MM = 0.05  # wall colours are read this far inside the solid (seen from above), off the cell outline the paint polygons share
WALL_TOP_TOL_MM = 0.02   # a wall point takes the colour on top only if a top edge lies within this distance of it (seen from above)
# a wall piece that reaches less than PAINT_LEAF_MM across the colour line counts as on its side: the cut is straight within a face, the line
# (top edge minus WALL_COLOR_DEPTH_MM) may bend inside a tall narrow one; the 4-way splits before drew it no finer than that either


def _wall_faces(P, F, stone, up):
    """bool per face: near-vertical land faces (seams, coast and cliff walls)."""
    tri = P[F]
    nz = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    return stone & ~up & (np.abs(nz[:, 2]) <= 0.1 * np.maximum(np.linalg.norm(nz, axis=1), 1e-30))


def _wall_inward(P, wf):
    """Per wall face: WALL_SAMPLE_IN_MM against its outward horizontal normal (x, y). The paint polygons are clipped to the tile cell, so a
    seam wall lies exactly ON their outline and a test at the wall itself is a coin toss (that gave stone walls with random coloured
    stripes). Colours are therefore read a little way INSIDE the solid, under the top surface."""
    tri = P[wf]
    nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])[:, :2]
    nrm /= np.maximum(np.linalg.norm(nrm, axis=1), 1e-30)[:, None]
    return -WALL_SAMPLE_IN_MM * nrm


def _wall_tops(P, F, walls, up):
    """z_top(x, y): height of the nearest top edge of a wall (an edge it shares with upward land faces) above (x, y); NaN where none
    is within WALL_TOP_TOL_MM."""
    wf = F[walls]
    upv = np.zeros(len(P), dtype=bool)
    upv[F[up].ravel()] = True
    E = np.concatenate([wf[:, [0, 1]], wf[:, [1, 2]], wf[:, [2, 0]]])
    E = E[upv[E[:, 0]] & upv[E[:, 1]]]
    E = np.unique(np.sort(E, axis=1), axis=0)
    A, B = P[E[:, 0]], P[E[:, 1]]
    ok = np.hypot(B[:, 0] - A[:, 0], B[:, 1] - A[:, 1]) > 1e-9
    A, B = A[ok], B[ok]
    tree = shapely.STRtree(shapely.linestrings(np.stack([A[:, :2], B[:, :2]], axis=1))) if len(A) else None

    def z_top(x, y):
        out = np.full(len(x), np.nan)
        if tree is None or not len(x):
            return out
        (qi, ti), d = tree.query_nearest(shapely.points(x, y), max_distance=WALL_TOP_TOL_MM, return_distance=True, all_matches=False)
        a, b = A[ti], B[ti]
        ab = b[:, :2] - a[:, :2]
        t = np.clip(((x[qi] - a[:, 0]) * ab[:, 0] + (y[qi] - a[:, 1]) * ab[:, 1]) / np.einsum("ij,ij->i", ab, ab), 0.0, 1.0)
        z = a[:, 2] + t * (b[:, 2] - a[:, 2])
        out[qi] = np.where(d <= WALL_TOP_TOL_MM, z, np.nan)
        return out
    return z_top


def _cut_walls(cfg, P, F, sea=None):
    """Cut the walls (not the coast walls, which take the top colour all the way down) along the line WALL_COLOR_DEPTH_MM under their
    top, where the colour on top gives way to stone. Each piece is then all one colour. Painted instead, a tall, narrow wall face was
    split 4 ways (in width too) down to PAINT_LEAF_MM: thousands of leaves each, and half an hour a tile on Greenland's ice-sheet seams.
    Returns (P, F)."""
    zf = P[:, 2][F]
    stone = (zf.min(axis=1) >= cfg.SEA_Z - 2 * PAINT_SNAP_MM) & (zf.max(axis=1) > cfg.SEA_Z + STONE_MIN_ABOVE_SEA_MM)
    up = _upward_land(cfg, P, F)
    walls = _wall_faces(P, F, stone, up)
    if not walls.any():
        return P, F
    z_top = _wall_tops(P, F, walls, up)
    cut = walls.copy()
    if sea is not None and not sea.is_empty:
        shapely.prepare(sea)
        wi = np.flatnonzero(walls)
        c, inward = P[F[wi]].mean(axis=1), _wall_inward(P, F[wi])
        cut[wi[shapely.contains_xy(sea, c[:, 0] - 2 * inward[:, 0], c[:, 1] - 2 * inward[:, 1])]] = False
    v = np.unique(F[cut])
    field = np.ones(len(P))
    f = P[v, 2] - (z_top(P[v, 0], P[v, 1]) - cfg.WALL_COLOR_DEPTH_MM)
    field[v] = np.where(np.isnan(f), 1.0, f)
    P, _, F = _split_by_field(cfg, P, field[:, None], F, 0, 0.0, land_only=False, only=cut)
    return P, F


def paint_walls(cfg, P, F, walls, up, layers, unmapped, sea=None):
    """Vertical walls (tile seams, coast and cliff walls): the colour on top runs straight down the wall for WALL_COLOR_DEPTH_MM, stone
    below, so the slicer never pulls a knife-edge of stone up to the top surface. Coast walls (those that face the sea polygon `sea`)
    take it all the way down to the sea: on a tall cliff a band of colour over stone looked wrong. The top of a wall = the edges it shares with upward
    land faces; the colour at a wall point = the topmost paint layer containing it (seen from above), the same test the top uses.
    layers = [(polygon, slot)] in paint order; unmapped = (polygon, slot) or None, painted over the whole wall height.
    Returns (codes for the faces `walls`, n_trees, n_leaves)."""
    wf = F[walls]
    inward = _wall_inward(P, wf)
    z_top = _wall_tops(P, F, walls, up)
    lay = []
    for g, slot in layers:
        if g is not None and not g.is_empty:
            shapely.prepare(g)
            lay.append((g, slot, _boundary_dist_fn(g)))
    if unmapped is not None and unmapped[0] is not None and not unmapped[0].is_empty:
        shapely.prepare(unmapped[0])
        unm = (unmapped[0], unmapped[1], _boundary_dist_fn(unmapped[0]))
    else:
        unm = None
    if sea is not None and not sea.is_empty:
        shapely.prepare(sea)
    else:
        sea = None

    def node_state(X, cx, root, ask):
        n = len(cx)
        Rn = np.max(np.linalg.norm(X - cx[:, None, :], axis=2), axis=1)
        col = np.full(n, cfg.LAND_BASE_FILAMENT, dtype=np.int32)      # the colour on top at this point (seen from above)
        clear = np.ones(n, dtype=bool)
        sx, sy = cx[:, 0] + inward[root, 0], cx[:, 1] + inward[root, 1]    # sample point just inside the solid
        # the colour can change inside a node only where an outline crosses the strip its points are sampled in (the node seen from
        # above, moved inward like the sample point). Not "an outline nearer than the node's radius": outlines run ALONG the walls
        # (paint clipped to the coast and the tile edge), so that split every coloured wall face 8 levels deep (Greenland: 30 min a tile).
        strip = X[:, :, :2] + inward[root][:, None, :]
        for g, slot, dist in lay:
            col[shapely.contains_xy(g, sx, sy)] = slot
            k = np.flatnonzero(ask & clear)
            clear[k] = ~dist.crosses(strip[k])
        zt = z_top(cx[:, 0], cx[:, 1])
        line = zt - cfg.WALL_COLOR_DEPTH_MM                             # the top colour runs down to here
        if sea is not None:                                             # coast walls: all the way down (the point just outside is sea)
            coast = shapely.contains_xy(sea, cx[:, 0] - 2 * inward[root, 0], cx[:, 1] - 2 * inward[root, 1])
            line = np.where(coast, -np.inf, line)
        above = np.nan_to_num(cx[:, 2] - line, nan=-1.0) > 0
        st = np.where(above, col, cfg.LAND_BASE_FILAMENT).astype(np.int32)
        coloured = col != cfg.LAND_BASE_FILAMENT
        crosses = np.abs(np.nan_to_num(cx[:, 2] - line, nan=1e9)) <= 2.0 * Rn
        # where the line is known at all three corners: it crosses only if they lie on both sides of it. The walls were cut along it
        # (_cut_walls), so their pieces just touch it; the test above would still split them 8 levels deep (Greenland: 30 min a tile).
        k = np.flatnonzero(ask)
        line_c = z_top(X[k, :, 0].ravel(), X[k, :, 1].ravel()).reshape(len(k), 3) - cfg.WALL_COLOR_DEPTH_MM
        if sea is not None:
            line_c = np.where(coast[k, None], -np.inf, line_c)
        dz = X[k, :, 2] - line_c
        known = ~np.isnan(dz).any(axis=1)
        crosses[k[known]] = (dz[known].max(axis=1) > cfg.PAINT_LEAF_MM) & (dz[known].min(axis=1) < -cfg.PAINT_LEAF_MM)
        clear &= ~(coloured & crosses)
        clear |= ~crosses & ~above                                  # wholly below the line (or no top edge above it): plain stone
        if unm is not None:
            g, slot, dist = unm
            st[shapely.contains_xy(g, sx, sy)] = slot
            k = np.flatnonzero(ask & clear)
            clear[k] = ~dist.crosses(strip[k])
        return st, clear

    return _tree_paint(cfg, P, wf, node_state)


def unmapped_paint(cfg, unmapped, layers):
    """Where the unmapped colour goes: the unmapped land less the layers drawn there too (PaintLayer.in_unmapped), which then show as on mapped land.
    layers: {key of a paint layer: polygon or None}. With none of them drawn there: `unmapped` as it is."""
    on = [g for la in cfg.PAINT if la.in_unmapped and (g := layers.get(la.key)) is not None and not g.is_empty]
    if unmapped is None or unmapped.is_empty or not on:
        return unmapped
    left = polys_only(unmapped.difference(shapely.union_all(on)))
    return None if left.is_empty else left


def paint_tile(cfg, mesh, layers, unmapped=None, sea=None):
    """Cut the tile's big triangles along the paint outlines, then paint every triangle as a subdivision tree (paint_trees).
    layers: {key of a paint layer: its polygon in the frame of the mesh}. Returns (mesh, paint, note): paint = paint_color string per face of the
    returned mesh ('' = unpainted: sea). Order: stone on every face above sea level (faces crossing sea level are first cut exactly at SEA_Z), then
    the layers in the order of cfg.PAINT, then unmapped land (e.g. Canada) on top of everything: every face above sea level
    inside it, slopes and cliffs included, is painted UNMAPPED_FILAMENT, so only the colour changes at the border, not the terrain."""
    P = np.asarray(mesh.vertices, dtype=np.float64)
    F = np.asarray(mesh.faces, dtype=np.int64)
    n_in = len(F)
    # 1) cut every face that crosses sea level exactly at SEA_Z (seam walls, bullnose, cliffs), so the stone starts on the layer boundary
    P, _, F = _split_by_field(cfg, P, (P[:, 2] - cfg.SEA_Z)[:, None], F, 0, 0.0, land_only=False)
    n_sea_cut = len(F) - n_in
    painted = [(la, g) for la in cfg.PAINT if (g := layers.get(la.key)) is not None and not g.is_empty]
    outlines = [(la.cut, g) for la, g in painted] + ([(UNMAPPED_CUT, unmapped)] if unmapped is not None and not unmapped.is_empty else [])
    Fld = np.zeros((len(P), 0))
    for _, g in sorted(outlines, key=lambda o: o[0]):    # cut big triangles along every paint outline
        shapely.prepare(g)
        Fld = np.column_stack([Fld, _polygon_field(P, F, g, cfg.PAINT_SPLIT_MIN_EDGE_MM)])
    n0 = len(F)
    for col in range(Fld.shape[1]):
        P, Fld, F = _split_by_field(cfg, P, Fld, F, col, cfg.PAINT_SPLIT_MIN_EDGE_MM)
    if cfg.WALL_COLOR_DEPTH_MM > 0:
        P, F = _cut_walls(cfg, P, F, sea)
    out = trimesh.Trimesh(vertices=P, faces=F, process=False)
    elig = _upward_land(cfg, P, F)
    zf = P[:, 2][F]                                      # z only: (faces x 3), not (faces x 3 x 3)
    stone = (zf.min(axis=1) >= cfg.SEA_Z - 2 * PAINT_SNAP_MM) & (zf.max(axis=1) > cfg.SEA_Z + STONE_MIN_ABOVE_SEA_MM)
    base = np.where(stone, cfg.LAND_BASE_FILAMENT, 0).astype(np.int32)
    del zf
    eligible = [(g, la.filament, elig) for la, g in painted]
    # The walls get their own colours below. Left out here: unmapped land ends at the coast, at tile edges and at a frame's rim, so its outline runs
    # along them, and each was split 8 levels deep for nothing (minutes for a tile with much of such an edge)
    walls = _wall_faces(P, F, stone, elig) if cfg.WALL_COLOR_DEPTH_MM > 0 else np.zeros(len(F), dtype=bool)
    if unmapped is not None:
        eligible.append((unmapped, cfg.UNMAPPED_FILAMENT, stone & ~walls))             # every land face
    codes, n_trees, n_leaves = paint_trees(cfg, P, F, eligible, base)
    n_wall = 0
    if walls.any():
        wc, wt, wl = paint_walls(cfg, P, F, walls, elig, [(g, la.filament) for la, g in painted], (unmapped, cfg.UNMAPPED_FILAMENT), sea)
        codes[walls] = wc
        n_wall = int(walls.sum())
    note = (f" [paint: {n_sea_cut:+,} triangles from the sea-level cut, {len(F) - n0:+,} from outline cuts, "
            f"{int(stone.sum()):,} stone base, {int(sum(1 for c in codes if c)):,} painted, "
            f"{n_trees:,} subdivided ({n_leaves:,} leaves), {n_wall:,} wall faces coloured from the top]")
    return out, codes, note


def _lattice_inside(geom, xs_m, ys_m, shape):
    """bool array on the DEM lattice: True where the block centre lies inside geom (None or empty -> all False)."""
    from rasterio.features import rasterize
    from rasterio.transform import Affine
    if geom is None or geom.is_empty:
        return np.zeros(shape, dtype=bool)
    dx = float(xs_m[1] - xs_m[0]) if len(xs_m) > 1 else 1.0
    dy = float(ys_m[0] - ys_m[1]) if len(ys_m) > 1 else 1.0
    tf = Affine(dx, 0.0, float(xs_m[0]) - dx / 2, 0.0, -dy, float(ys_m[0]) + dy / 2)
    return rasterize([(geom, 1)], out_shape=shape, transform=tf, fill=0, all_touched=False, dtype="uint8").astype(bool)


FLAT_BAND_RINGS = 2   # lattice cells the land is continued out to sea before the coast cut (see _process_tile)
LAND_FILL_RINGS = 8   # lattice cells inside the land mask with no land data in the DEM are filled from land up to this many cells away


def _extrapolate_into(z, hole, rings):
    """Fill up to `rings` cells into `hole` (bool array) from the cells outside it, one ring at a time: each new cell takes the mean of
    its known 8-neighbours. Returns (z, known): known = outside the hole or filled."""
    z, known, _ = _fill_from(z, ~hole, hole, rings)
    return z, known


def _fill_from(z, known, target, rings):
    """Fill cells of `target` from the `known` cells, one ring at a time (each new cell = mean of its known 8-neighbours), at most `rings`
    rings. Cells in neither set are ignored. Returns (z, known, filled)."""
    z = z.astype(np.float32).copy()
    known = known.copy()
    filled = np.zeros(z.shape, dtype=bool)
    hole = target
    H, W = z.shape
    for _ in range(rings):
        zp = np.pad(np.where(known, z, 0.0), 1)
        kp = np.pad(known, 1)
        acc = np.zeros((H, W), dtype=np.float64)
        cnt = np.zeros((H, W), dtype=np.int32)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dy or dx:
                    acc += zp[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
                    cnt += kp[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
        new = hole & ~known & (cnt > 0)
        if not new.any():
            break
        z[new] = (acc[new] / cnt[new]).astype(np.float32)
        known = known | new
        filled |= new
    return z, known, filled


def apply_land_mask(cfg, z_avg, xs_m, ys_m, mask_geom, z_land=None, land_ok=None):
    """Land mask on the DEM lattice (one value per STEP x STEP block, sampled at the block centre): cells outside the mask become
    exactly 0 (sea), cells inside become at least MIN_LAND_ELEV_M (higher DEM values are left untouched). mask_geom = None or empty
    -> no land in this tile. The same lattice and the same polygons are used by neighbouring tiles, so shared edges match.
    Inside the mask the height is the average of the block's LAND pixels only (z_land, where land_ok); cells with no land pixel at all
    (the DEM ends or reads 0 m short of the mask, e.g. along the Canadian border) are filled from the land around them
    (LAND_FILL_RINGS) instead of dropping to MIN_LAND_ELEV_M, which used to leave a saw-toothed ramp down to the border.
    Returns (z_avg, n_raised, n_zeroed, inside, n_filled)."""
    inside = _lattice_inside(mask_geom, xs_m, ys_m, z_avg.shape)
    z_in, n_filled = z_avg, 0
    if z_land is not None:
        z_in = np.where(land_ok, z_land, z_avg).astype(np.float32)
        hole = inside & ~land_ok
        src = inside & land_ok
        if hole.any() and src.any():
            z_in, _, filled = _fill_from(z_in, src, hole, LAND_FILL_RINGS)
            n_filled = int(filled.sum())
    n_zeroed = int(((~inside) & (z_avg != 0)).sum())
    n_raised = int((inside & (z_in < cfg.MIN_LAND_ELEV_M)).sum())
    z_new = np.where(inside, np.maximum(z_in, np.float32(cfg.MIN_LAND_ELEV_M)), np.float32(0.0)).astype(np.float32)
    return z_new, n_raised, n_zeroed, inside, n_filled


def _process_tile(cfg, job, idx):
    t_start = time.time()
    tag = job.tile_tags[idx]
    out_base = os.path.join(cfg.OUTPUT_FOLDER, tag)

    def at(text):
        tell(event="tile", tag=tag, state="running", text=text)
    at("Reading terrain")
    row = job.grid.loc[idx]
    if row.geometry is None or row.geometry.is_empty:
        return ("skip", tag, "empty grid cell", [], [])
    area = job.areas[idx]
    border_poly = area.intersection(job.border_union)   # inside the outermost border: terrain, flat back, marks
    if border_poly.is_empty:
        return ("skip", tag, "tile outside the outermost border", [], [])
    tile_poly = area.intersection(job.outline_union)  # whole tile: outermost border + the bullnose skirt grown out from it

    minx, miny, maxx, maxy = tile_poly.bounds
    with rasterio.open(cfg.DEM_PATH) as src:
        z_avg, any_valid, xs_m, ys_m, z_land, land_ok = read_dem_lattice(cfg, src, minx, miny, maxx, maxy)
    if not any_valid:
        return ("skip", tag, "no DEM data", [], [])

    col_coords = ((xs_m - minx) * 1000.0 / cfg.SCALE).astype(np.float32)
    row_coords = ((ys_m - miny) * 1000.0 / cfg.SCALE).astype(np.float32)

    warns, details = [], []                           # shown always / only with VERBOSE
    if cfg.LAND_MASK_PATH:                               # outside the land mask -> 0 m; inside -> at least MIN_LAND_ELEV_M
        z_avg, n_raised, n_zeroed, land_in, n_filled = apply_land_mask(cfg, z_avg, xs_m, ys_m, job.landmask_by_tile.get(idx), z_land, land_ok)
        details.append(f"land mask: {n_zeroed:,} cells set to 0 m, {n_filled:,} without DEM land filled from their neighbours, "
                       f"{n_raised:,} raised to {cfg.MIN_LAND_ELEV_M:g} m")
    del z_land, land_ok
    n_flattened = int(((z_avg > 0) & (z_avg <= cfg.SEA_THRESHOLD_M)).sum())     # near-zero positive cells (noise) -> sea
    z_avg = np.where(z_avg <= cfg.SEA_THRESHOLD_M, 0.0, z_avg).astype(np.float32)   # sea -> exactly flat at SEA_Z
    z_avg = bend(cfg, z_avg)                               # HEIGHT_CURVE: the same rule for every tile, so seams meet
    z_mm = ((z_avg * 1000.0 / cfg.SCALE) * cfg.VERT_EXAG + cfg.SEA_Z).astype(np.float32)
    if cfg.COAST_STEP_MM > 0:
        z_mm = np.where(z_avg > 0, z_mm + cfg.COAST_STEP_MM, z_mm).astype(np.float32)
    del z_avg
    cell_m = float(abs(xs_m[1] - xs_m[0])) if len(xs_m) > 1 else 250.0 * cfg.STEP
    # land mask coast: the land is continued FLAT_BAND_RINGS cells out to sea, then cut back to sea level
    # outside the mask (below), so the coast step ends in a sheer wall exactly on the mask outline instead of a one-cell ramp past it.
    land_win = job.landmask_by_tile.get(idx) if cfg.LAND_MASK_PATH else None
    if land_win is not None and not land_win.is_empty and land_in.any():
        z_mm, _known = _extrapolate_into(z_mm, ~land_in, FLAT_BAND_RINGS)
        z_mm = np.where(_known, z_mm, np.float32(cfg.SEA_Z)).astype(np.float32)
        del _known

    at("Building mesh")
    verts, faces = build_adaptive_block(cfg, col_coords, row_coords, z_mm)
    del z_mm
    gc.collect()

    prism = extrude_any_poly(cfg, tile_poly, minx, miny, height=100.0 + (cfg.RAISE_MM or 0), z_offset=-10.0)
    if prism is None:
        return ("skip", tag, "could not build clip prism", [], [])

    footprint = polys_only(tile_poly)
    footprint_mm = to_local_mm(cfg, footprint, minx, miny)
    rot, shift = min_mbr_frame(footprint_mm)          # final orientation, applied after the booleans
    label = tile_label(job, idx)

    cutters = []
    tile_area = area.buffer(1.0 * cfg.MM_TO_M, join_style=2)   # grown 1 mm: cuts never sit coplanar with a tile wall

    # full bullnose grown out from the outermost border (top edge on the border); off -> the clip prism leaves a plain vertical wall on the outermost border
    if cfg.BULLNOSE_ENABLED:
        cutters.extend(build_bullnose_cutters(cfg, job, tile_area, minx, miny))

    for pocket_poly in job.dovetail_pockets.get(idx, []):
        pocket = extrude_any_poly(cfg, pocket_poly, minx, miny, height=cfg.DOVETAIL_HEIGHT_MM + 1.0, z_offset=-1.0)
        if pocket is not None:
            cutters.append(pocket)

    for hole in mount_circles(cfg, job.mount_points, tile_poly, cfg.MOUNT_HOLE_DIAMETER_MM):     # mounting holes, open to the bed
        hc = extrude_any_poly(cfg, hole, minx, miny, height=cfg.MOUNT_HOLE_DEPTH_MM + 1.0, z_offset=-1.0)
        if hc is not None:
            cutters.append(hc)

    mark_inlay = None
    if cfg.MARKS_ENABLED:
        mark_cut, mark_inlay, mark_note = build_marks(cfg, job, idx, polys_only(border_poly), footprint_mm, rot, shift, minx, miny, label)   # flat back = inside the outermost border
        if mark_cut is not None:
            cutters.append(mark_cut)
        if mark_note:
            warns.append(_bare(mark_note))

    coast_cut = sea = None
    if land_win is not None and land_win.intersects(tile_area.buffer((FLAT_BAND_RINGS + 3) * cell_m, join_style=2)):
        # coast: everything outside the land mask (which includes the unmapped land) is cut down to sea level. Only the continued cells and the
        # ramp behind them reach above it. A band along the coast would do, but growing one took 43 GB on a tile full of fjords.
        sea = polys_only(shapely.segmentize(polys_only(tile_area.difference(land_win)), 0.5 * cfg.MM_TO_M))
        if not sea.is_empty:
            coast_cut = extrude_any_poly(cfg, sea, minx, miny, height=cfg.CUT_TOP_MM - cfg.SEA_Z, z_offset=cfg.SEA_Z)

    rim_cut = None
    if cfg.RAISE_MM:                                     # the map is raised, its rim is not
        rim = polys_only(tile_area.difference(terrain_box(cfg)))
        if not rim.is_empty:
            rim_cut = extrude_any_poly(cfg, rim, minx, miny, height=cfg.CUT_TOP_MM - cfg.BASE_MM, z_offset=cfg.BASE_MM)

    at("Trimming mesh")
    clean_tile, note = boolean_chain(verts, faces, prism, cutters, [c for c in (coast_cut, rim_cut) if c is not None])
    if note:
        warns.append(_bare(note))
    del verts, faces, prism, cutters, coast_cut, rim_cut
    gc.collect()

    if len(clean_tile.faces) == 0:
        return ("skip", tag, "empty after clipping", warns, details)

    # final orientation: minimum-area bounding rectangle on the axes, long side along X, corner at (0, 0)
    cr, sr = np.cos(rot), np.sin(rot)
    T_final = np.array([[cr, -sr, 0.0, shift[0]], [sr, cr, 0.0, shift[1]],
                        [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]])
    clean_tile.apply_transform(T_final)
    lo = clean_tile.bounds[0]
    clean_tile.apply_translation([-lo[0], -lo[1], 0.0])
    if mark_inlay is not None:                       # the inlay gets exactly the same transform as the tile
        mark_inlay.apply_transform(T_final)
        mark_inlay.apply_translation([-lo[0], -lo[1], 0.0])
    ext = clean_tile.extents
    mbr_area = shapely.MultiPoint(clean_tile.vertices[:, :2]).convex_hull.minimum_rotated_rectangle.area
    if mbr_area > 0 and ext[0] * ext[1] > mbr_area * 1.001:
        warns.append("not at its minimum bounding rectangle")
    if n_flattened:
        details.append(f"{n_flattened:,} near-zero DEM cells (0 < z <= {cfg.SEA_THRESHOLD_M:g} m) flattened to sea")
    paint = None
    if cfg.OUTPUT_FORMAT != "stl" and has_land(cfg, clean_tile.vertices):
        def _fin(g):                                 # paint polygons -> the same final frame as clean_tile
            if g is None or g.is_empty:
                return None
            return translate(to_final(to_local_mm(cfg, g, minx, miny), rot, shift), xoff=-lo[0], yoff=-lo[1])
        layers = {la.key: _fin(job.paint_by_tile.get(la.key, {}).get(idx)) for la in cfg.PAINT}
        unmapped = unmapped_paint(cfg, _fin(job.unmapped_by_tile.get(idx)), layers)
        at("Painting")
        clean_tile, paint, paint_note = paint_tile(cfg, clean_tile, layers, unmapped, _fin(sea))      # sea: coast walls face it, so they are painted down to it
        details.append(_bare(paint_note))
    watertight = bool(clean_tile.is_watertight)
    at("Writing file")
    with captured(warns, details):                   # plate fitting messages (turns, tower moves, template problems)
        export_tile(cfg, clean_tile, out_base, mark_inlay, paint)
    n_faces = len(clean_tile.faces)
    del clean_tile
    gc.collect()
    if not watertight:
        warns.append("NOT WATERTIGHT - check this tile before printing")
    details.append(f"ID {label}, turned {np.degrees(rot):+.1f} deg")
    return ("ok", tag, f"{n_faces:,} faces, {ext[0]:.0f} x {ext[1]:.0f} mm, {_fmt_dur(time.time() - t_start)}", warns, details)


def _bare(note):
    """' [some note]' -> 'some note' (the helper functions return their notes bracketed)."""
    note = note.strip()
    return note[1:-1] if note.startswith("[") and note.endswith("]") else note


def process_tile(cfg, job, idx):
    """-> (status, tag, text, warnings, details); status is ok / skip / fail."""
    try:
        return _process_tile(cfg, job, idx)
    except Exception as e:
        return ("fail", job.tile_tags.get(idx, str(idx)), f"{e!r}\n{traceback.format_exc()}", [], [])


def _refit_tile(cfg, job, idx):
    """Re-write an existing tile 3MF as a fitted one-plate project (same geometry and paint): used for tiles built before the
    plate fitting existed, or when the template / plate settings changed. Much faster than rebuilding the tile."""
    t0 = time.time()
    tag = job.tile_tags[idx]
    path = os.path.join(cfg.OUTPUT_FOLDER, tag + ".3mf")
    tell(event="tile", tag=tag, state="running", text="Fitting to plate")
    if not os.path.exists(path):
        return ("skip", tag, "no tile file", [], [])
    V, F, flag, paint = read_tile_3mf(path)
    warns, details = [], []
    tmp = part_path(cfg, path)
    with captured(warns, details):
        write_tile_project(cfg, tmp, tag, V, F, flag if isinstance(flag, tuple) else None, paint)
    os.replace(tmp, path)
    return ("ok", tag, f"re-fitted to its plate, {_fmt_dur(time.time() - t0)}", warns, details)


def refit_tile(cfg, job, idx):
    try:
        return _refit_tile(cfg, job, idx)
    except Exception as e:
        return ("fail", job.tile_tags.get(idx, str(idx)), f"{e!r}\n{traceback.format_exc()}", [], [])


def _write_from_mesh(cfg, job, idx):
    """An output node's file of a tile, from the mesh Build Tiles made (save_mesh): what export_tile would have written then."""
    t0, tag = time.time(), job.tile_tags[idx]
    tell(event="tile", tag=tag, state="running", text="Writing file")
    V, F, inlay, paint = load_mesh(job.meshes[tag]["file"])
    path = output_path(cfg, tag)
    tmp, warns, details = part_path(cfg, path), [], []
    with captured(warns, details):
        write_tile_project(cfg, tmp, tag, V, F, inlay, paint)
    os.replace(tmp, path)
    return ("ok", tag, f"{len(F):,} faces, {_fmt_dur(time.time() - t0)}", warns, details)


def write_from_mesh(cfg, job, idx):
    try:
        return _write_from_mesh(cfg, job, idx)
    except Exception as e:
        return ("fail", job.tile_tags.get(idx, str(idx)), f"{e!r}\n{traceback.format_exc()}", [], [])


def plate_fit_signature(cfg):
    """Everything the plate fitting depends on; when it changes, existing tile files are re-fitted (not rebuilt). None for meshes: no plate."""
    if cfg.OUTPUT_FORMAT == "mesh":
        return None
    tpl = cfg.BAMBU_TEMPLATE_3MF if cfg.BAMBU_TEMPLATE_3MF and os.path.exists(cfg.BAMBU_TEMPLATE_3MF) else None
    return repr(("plate-fit-v2-any-angle", file_bytes_id(tpl) if tpl else None, cfg.BAMBU_APP_VERSION, cfg.BED_W_MM, cfg.BED_D_MM,
                 cfg.DUAL_W_MM, cfg.DUAL_D_MM, cfg.DUAL_X_MM, cfg.PRIME_TOWER_AUTOPLACE, cfg.PRIME_TOWER_DEPTH_MM, cfg.PRIME_TOWER_GAP_MM, cfg.PRIME_TOWER_CORNER,
                 cfg.TILE_SHIFT_FOR_TOWER, cfg.TILE_SHIFT_STEP_MM, cfg.ROTATE_FOR_BALANCE, cfg.ROTATE_MIN_GAIN_MM, cfg.PLATE_MARGIN_MM)
                + layout.exclude_tag(parse_template_settings(read_template_raw(cfg))) + slicer_tag(cfg) + prusa_config_tag(cfg) + filaments_tag(cfg))


def filaments_tag(cfg):
    """For signatures: the slots an output node's files leave out or move (filaments.py)."""
    return ("filaments-v1", cfg.FILAMENTS) if getattr(cfg, "FILAMENTS", None) else ()


def prusa_config_tag(cfg):
    """What of a PrusaSlicer config the plate fit depends on (its wipe tower), in the signature only when there is one."""
    conf = layout.read_prusa_config(getattr(cfg, "PRUSA_CONFIG", None)) if getattr(cfg, "SLICER", None) == "prusa" else {}
    return ("prusa-config", *(conf.get(k) for k in ("wipe_tower", "wipe_tower_width", "wipe_tower_brim_width"))) if conf else ()


def _need_connectors(cfg):
    if cfg.DOVETAIL_ENABLED and not cfg.BOWTIES_PATH:          # from before they were a stage: never build without them unasked
        raise SystemExit("DOVETAIL_ENABLED is set but there are no connectors: connect a Connectors node")


def input_files(cfg):
    """{setting: the file it points to, or None}; stops if one isn't there."""
    _need_connectors(cfg)
    vectors = ["GRID_PATH", "BORDER_PATH", "MOUNT_POINTS_PATH", "SURFACE_ICE_PATH", "SURFACE_WATER_PATH", "LAND_MASK_PATH", "UNMAPPED_PATH",
               "ALL_VEG_PATH", "FOREST_PATH"] + [k for k in ("CROPS_PATH", "BOWTIES_PATH") if getattr(cfg, k)]   # in the signature only when used
    files = {key: getattr(cfg, key) for key in ["DEM_PATH"] + vectors}
    for key, path in [*files.items(), *((la.name, la.path) for la in cfg.PAINT)]:
        if path and not os.path.exists(path):
            raise SystemExit(f"{key} not found: {path}")
    return files


def input_ids(cfg):
    """{setting: fingerprint of the file it points to}. Contents only, no paths or file times, so a project can be copied or moved."""
    return {key: (file_bytes_id if key == "DEM_PATH" else vector_id)(path) if path else None for key, path in input_files(cfg).items()}


def _edge_grows_past_cells(cfg):
    if not cfg.BULLNOSE_ENABLED:
        return False
    grid = gpd.read_file(cfg.GRID_PATH).to_crs(cfg.CRS)
    areas = tile_areas(cfg, grid, load_outline(cfg, cfg.BORDER_PATH, grid_clip_box(cfg, grid.total_bounds)))
    return any(areas[i] is not cell for i, cell in grid.geometry.items())


def tile_signature(cfg):
    """Fingerprint of everything the shape and the colours of the tiles depend on; a tile built with another one is out of date."""
    parts = (cfg.BELOW_SEA_LAYER_PROFILE, cfg.LAYER_HEIGHT_ABOVE_SEA_MM, "bullnose-outward-v2", cfg.BULLNOSE_ENABLED, cfg.MARK_FILAMENT, cfg.PAINT_SPLIT_MIN_EDGE_MM, "no-paint-rules-v1", cfg.LAND_MODIFIER_ENABLED, cfg.LAND_TOP_PATTERN, cfg.LAND_BASE_FILAMENT, "land-base-v1", "stone-paint-v1", cfg.LAND_WALL_SEQUENCE, cfg.MODIFIER_ABOVE_SEA_MM, cfg.MODIFIER_PAD_MM, cfg.SEA_THRESHOLD_M, cfg.OUTPUT_FORMAT, cfg.SEA_COLOR, cfg.MARKS_ENABLED, cfg.TILE_ID_FIELD, cfg.MARK_DEPTH_MM, cfg.MOUNT_HOLE_DIAMETER_MM, cfg.MOUNT_HOLE_DEPTH_MM, cfg.TEMPLATES_MOUNT_HOLE_DIAMETER_MM, "mount-holes-v1", cfg.GLACIER_FILAMENT, "glacier-paint-v2", cfg.SURFACE_WATER_FILAMENT, "surface-water-v2", cfg.PAINT_LEAF_MM, cfg.PAINT_MAX_DEPTH, cfg.SURFACE_WATER_MIN_WIDTH_MM, "paint-tree-v1", cfg.MIN_LAND_ELEV_M, "land-mask-v1", cfg.UNMAPPED_FILAMENT, "unmapped-paint-v1", cfg.WALL_COLOR_DEPTH_MM, "wall-colour-v3", "coast-wall-v1", "land-fill-v1", LAND_FILL_RINGS, cfg.SURFACE_ICE_FILAMENT, cfg.ALL_VEG_FILAMENT, cfg.FOREST_FILAMENT, "veg-paint-v1", "tile-settings-v1", "paint-cut-v2", cfg.ID_TEXT_HEIGHT_MM, cfg.ARROW_LENGTH_MM,
                cfg.ARROW_WIDTH_MM, cfg.MARK_EDGE_MARGIN_MM, cfg.MARK_GAP_MM, cfg.MARK_SCALES,
                BULLNOSE_ANGLE_DEG, cfg.STEP, cfg.SCALE, cfg.CRS.to_wkt(), cfg.BASE_MM, cfg.VERT_EXAG, cfg.COAST_STEP_MM,
                cfg.BULLNOSE_ROWS, cfg.FILLET_PAD_MM, cfg.SIMPLIFY_MM, cfg.FLAT_TOL_MM,
                cfg.MAX_MERGE_CELLS, cfg.BAMBU_SEA_FILAMENT, cfg.VARIABLE_LAYER_HEIGHT, input_ids(cfg))
    if cfg.BOWTIES_PATH:
        parts += ("bowties-v1", cfg.DOVETAIL_HEIGHT_MM, cfg.DOVETAIL_CLEARANCE_MM)
    if cfg.HEIGHTS_FROM_LOWEST_LAND:                       # only then: tiles from sea level keep their signature
        parts += ("from-lowest-land-v1",)
    if cfg.MARK_ID_ENABLED != cfg.MARK_ARROW_ENABLED:      # only one of the marks: both or neither keep their signature
        parts += ("one-mark-v1", cfg.MARK_ID_ENABLED)
    if cfg.RIM_MM:                                         # only then: maps without a rim keep their signature
        parts += ("rim-v1", cfg.RIM_MM, cfg.RAISE_MM)
    if cfg.HEIGHT_CURVE != 1:                              # only then: straight tiles keep their signature
        parts += ("height-curve-v1", cfg.HEIGHT_CURVE)
    if on := [p for p, path in IN_UNMAPPED.items() if getattr(cfg, f"{p}_IN_UNMAPPED") and getattr(cfg, path) and cfg.UNMAPPED_PATH]:
        parts += ("in-unmapped-v1", tuple(on))             # only then: tiles with the unmapped colour over everything keep their signature
    if cfg.PAINT_ORDERED:                                  # a graph: which layers there are, and their order. Those of a project file are in the parts above
        parts += ("paint-order-v1", tuple((vector_id(la.path), la.filament, la.min_width_mm, bool(la.in_unmapped and cfg.UNMAPPED_PATH)) for la in cfg.PAINT))
    if cfg.CROPS_PATH:                                     # only then: tiles without cropland keep their signature
        parts += ("crops-paint-v1", cfg.CROPS_FILAMENT)
    if _edge_grows_past_cells(cfg):                        # only then do the tiles differ from those of earlier versions
        parts += ("bullnose-past-cells-v1",)
    return hashlib.sha256(repr(parts).encode("utf-8", "replace")).hexdigest()


def layout_files(cfg):
    """{setting: the file it points to, or None} for the layout templates, which need far less than the tiles; stops if one isn't there."""
    if not cfg.OVERHANG_PATH:
        raise SystemExit("The layout needs its outline: connect a Layout Border node")
    _need_connectors(cfg)
    files = {key: getattr(cfg, key) for key in ("GRID_PATH", "BORDER_PATH", "OVERHANG_PATH", "MOUNT_POINTS_PATH", "BOWTIES_PATH")}
    for key, path in files.items():
        if path and not os.path.exists(path):
            raise SystemExit(f"{key} not found: {path}")
    return files


def layout_signature(cfg):
    """Fingerprint of everything the layout templates depend on."""
    tpl = cfg.TEMPLATES_BAMBU_TEMPLATE_3MF
    return hashlib.sha256(repr((
        "layout-v3", {k: vector_id(p) if p else None for k, p in layout_files(cfg).items()}, file_bytes_id(tpl) if tpl and os.path.exists(tpl) else None,
        cfg.TEMPLATES_HEIGHT_MM, cfg.TEMPLATES_DOVETAILS, cfg.TEMPLATES_MOUNT_HOLE_DIAMETER_MM, cfg.MOUNT_HOLE_DIAMETER_MM, cfg.SCALE, cfg.CRS.to_wkt(),
        cfg.SIMPLIFY_MM, cfg.BULLNOSE_ENABLED, cfg.BASE_MM, cfg.DOVETAIL_CLEARANCE_MM,
        cfg.MARKS_ENABLED, cfg.TILE_ID_FIELD, cfg.ID_TEXT_HEIGHT_MM, cfg.ARROW_LENGTH_MM, cfg.ARROW_WIDTH_MM, cfg.MARK_EDGE_MARGIN_MM, cfg.MARK_GAP_MM,
        cfg.MARK_SCALES, cfg.MARK_SEARCH_STEP_MM, cfg.BED_W_MM, cfg.BED_D_MM, cfg.PLATE_MARGIN_MM, cfg.KEYS_SPACING_MM,
        cfg.BAMBU_APP_VERSION) + (("one-mark-v1", cfg.MARK_ID_ENABLED) if cfg.MARK_ID_ENABLED != cfg.MARK_ARROW_ENABLED else ()) + layout.exclude_tag(parse_template_settings(read_template_raw(cfg, tpl))) + slicer_tag(cfg)).encode("utf-8", "replace")).hexdigest()


def keys_files(cfg):
    """{setting: the file it points to} for the keys of the connectors; stops if one isn't there."""
    if not cfg.BOWTIES_PATH:
        raise SystemExit("There are no connectors: connect a Connectors node")
    files = {key: getattr(cfg, key) for key in ("GRID_PATH", "BORDER_PATH", "BOWTIES_PATH")}
    for key, path in files.items():
        if not path or not os.path.exists(path):
            raise SystemExit(f"{key} not found: {path}")
    return files


def keys_signature(cfg):
    """Fingerprint of everything the file with the keys depends on."""
    tpl = cfg.BAMBU_TEMPLATE_3MF
    return hashlib.sha256(repr((
        "keys-v1", {k: vector_id(p) for k, p in keys_files(cfg).items()}, file_bytes_id(tpl) if tpl and os.path.exists(tpl) else None, cfg.DOVETAIL_HEIGHT_MM,
        cfg.DOVETAIL_HEIGHT_CLEARANCE_MM, cfg.SCALE, cfg.CRS.to_wkt(), cfg.BED_W_MM, cfg.BED_D_MM, cfg.PLATE_MARGIN_MM, cfg.KEYS_SPACING_MM,
        cfg.BAMBU_SEA_FILAMENT, cfg.BAMBU_APP_VERSION) + layout.exclude_tag(parse_template_settings(read_template_raw(cfg))) + slicer_tag(cfg) + filaments_tag(cfg)[:1]).encode("utf-8", "replace")).hexdigest()


def _keys_status(cfg, record):
    """Like _layout_status."""
    try:
        sig = keys_signature(cfg)
    except SystemExit as e:
        return "unavailable", f"blocked: {e}", None
    return *_tile_state(cfg, record, KEYS, sig, None), sig


def _layout_status(cfg, record):
    """(state, text, fingerprint) of the layout templates; off = it has no outline, so it isn't wanted; unavailable = its files aren't there."""
    if not cfg.OVERHANG_PATH:
        return "off", "not used: it needs a Layout Border node", None
    try:
        layout_files(cfg)
    except SystemExit as e:
        return "unavailable", f"blocked: {e}", None
    sig = layout_signature(cfg)
    return *_tile_state(cfg, record, LAYOUT, sig, None), sig


class TileStatus(NamedTuple):
    tag: str                       # name of its file, without the ending
    label: str                     # its name in the grid
    state: str                     # new, current, empty (nothing to build), outdated, refit (only has to be put on its plate again), unknown,
                                   # or, only layout and keys: off (not used), unavailable (its files aren't there)
    text: str
    sig: str | None                # fingerprint of what it would be built from now; None if that isn't known


def tile_status(cfg):
    """([TileStatus], what keeps the tiles from being built or ""); the last one is the layout, before it the keys of the
    connectors if there are any. Changes nothing."""
    job, record, problem, sig, fit = load_grid(cfg), TileRecord(cfg), "", None, None
    try:
        input_files(cfg)
        if any(record.name(tag) in record.files or output_exists(cfg, tag) for tag in job.tile_tags.values()):       # else it makes no difference, and it takes a few seconds
            sig, fit = tile_signature(cfg), plate_fit_signature(cfg)
    except SystemExit as e:
        problem = str(e)
    return [TileStatus(tag, tile_label(job, i), *_tile_state(cfg, record, tag, sig, fit), sig and f"{sig} {fit}") for i, tag in job.tile_tags.items()] + \
        _extras_status(cfg, record), problem


def _extras_status(cfg, record):
    """Keys and layout, after the tiles; none for meshes (the output nodes make them, on their plates)."""
    if cfg.OUTPUT_FORMAT == "mesh":
        return []
    return [TileStatus(KEYS, "Bowties", *_keys_status(cfg, record))] * bool(cfg.BOWTIES_PATH) + [TileStatus(LAYOUT, "Layout", *_layout_status(cfg, record))]


def mesh_record(cfg):
    """{tag: {file, sig, state, text}} of a Build Tiles node's meshes (cfg: its Config), as the output nodes after it take them."""
    record, out = TileRecord(cfg), {}
    for t in tile_status(cfg)[0]:
        rec = record.of(t.tag)
        out[t.tag] = {"file": output_path(cfg, t.tag), "label": t.label, "state": t.state, "text": t.text, "sig": rec.get("sig") if t.state in ("current", "empty") else None}
    return out


def output_status(cfg, meshes):
    """Like tile_status, for an output node (cfg: its Config): its files of the tiles, as against the meshes they are written from
    (mesh_record), then keys and layout."""
    job, record, fit = load_grid(cfg), TileRecord(cfg), plate_fit_signature(cfg)
    out = []
    for i, tag in job.tile_tags.items():
        m = meshes.get(tag) or {}
        if m.get("state") == "empty":
            state = ("empty", m["text"])
        elif m.get("sig") is None:                                         # its mesh isn't built, or is out of date
            state = ("outdated", "out of date") if output_exists(cfg, tag) else ("new", "pending")
        else:
            state = _tile_state(cfg, record, tag, m["sig"], fit)
        out.append(TileStatus(tag, tile_label(job, i), *state, m.get("sig") and f"{m['sig']} {fit}"))
    return out + _extras_status(cfg, record), ""


def write_files(cfg, meshes, tiles=None, rebuild=False):
    """An output node's files (cfg: its Config): the tiles from their meshes (mesh_record), on its plates, then keys and layout as build() makes
    them. tiles: names, as for build(); None = all, the keys too. A tile whose mesh isn't built is said to have failed."""
    global _VERBOSE
    _VERBOSE = cfg.VERBOSE
    _SEEN_WARN.clear()
    t_run = time.time()
    job = load_grid(cfg)
    job.meshes = meshes
    with_layout = tiles is not None and LAYOUT in tiles
    with_keys = bool(cfg.BOWTIES_PATH) if tiles is None else KEYS in tiles
    if with_layout:
        layout_files(cfg)
        check_replaceable(output_path(cfg, LAYOUT))
    if with_keys:
        keys_files(cfg)
        check_replaceable(output_path(cfg, KEYS))
    wanted = list(job.grid.index) if tiles is None else pick_tiles(job, [t for t in tiles if t not in (KEYS, LAYOUT)])
    info(f"Writing {SLICERS.get(cfg.SLICER, cfg.SLICER)} files into {os.path.basename(cfg.OUTPUT_FOLDER)}")
    if moved := filaments.in_words(getattr(cfg, "FILAMENTS", None) or ()):
        info(f"  only the {len(cfg.FILAMENTS)} filaments the map uses: {moved}")
    record, fit = TileRecord(cfg), plate_fit_signature(cfg)
    _ready_folder(cfg, record)
    keep = cfg.RESUME and not (rebuild and tiles is not None)
    counts, failed, todo = {"ok": 0, "exists": 0, "skip": 0, "fail": 0}, [], []
    for i in wanted:
        tag = job.tile_tags[i]
        m = meshes.get(tag) or {}
        if m.get("state") == "empty":
            if record.of(tag).get("empty") is None or record.of(tag).get("sig") != m["sig"]:
                record.empty(tag, m["sig"], m["text"].removeprefix("skipped: "))
            tell(event="tile", tag=tag, state="skip", text=m["text"].removeprefix("skipped: "), warnings=[])
            counts["skip"] += 1
        elif m.get("sig") is None:
            failed.append(tag)
            warn(f"{tag}: its mesh isn't built: run Build Tiles", once=False)
            tell(event="tile", tag=tag, state="fail", text="mesh not built", warnings=[])
        elif keep and _tile_state(cfg, record, tag, m["sig"], fit)[0] == "current":
            counts["exists"] += 1
            tell(event="tile", tag=tag, state="ok", text="up to date", warnings=[])
        else:
            todo.append(i)

    def report(res):
        status, tag, text, warns, details = res
        counts[status] += 1
        if status == "ok":
            record.done(tag, meshes[tag]["sig"], fit)
            info(f"  {tag}  {text}")
        else:
            record.failed(tag)
            failed.append(tag)
            warn(f"{tag} FAILED: {text}", once=False)
        tell(event="tile", tag=tag, state=status, text=text.split("\n")[0], warnings=warns)
        for w_ in warns:
            warn(f"{tag}: {w_}", once=False)
        for d in details:
            detail(f"      {d}")
        return tag

    if todo:
        for i in todo:
            check_replaceable(output_path(cfg, job.tile_tags[i]))
        for i in todo:
            record.starts([job.tile_tags[i]], meshes[job.tile_tags[i]]["sig"], fit)
        run_jobs(cfg, job, write_from_mesh, todo, "Writing", "writing", report)
    info(f"  {counts['ok']} written" + (f" ({counts['exists']} up to date)" if counts["exists"] else "")
         + (f", {counts['skip']} skipped (nothing to build)" if counts["skip"] else ""))
    if with_keys:
        build_keys(cfg, job, record, rebuild and tiles is not None)
    if with_layout:                                                      # after the tiles: it is turned on its plates as they are
        build_layout(cfg, job, record, rebuild)
    info(f"\nDone in {_fmt_dur(time.time() - t_run)}." + (f" Not written: {', '.join(failed)}" if failed else ""))
    return failed


def _tile_state(cfg, record, tag, sig, fit):
    rec, there = record.of(tag), output_exists(cfg, tag)
    if sig is None:
        return ("unknown", "unknown: input file missing") if there else ("new", "pending")
    if not there:
        return ("empty", f"skipped: {rec['empty']}") if "empty" in rec and rec["sig"] == sig else ("new", "pending")
    if rec.get("sig") != sig:
        return "outdated", "out of date"
    if cfg.OUTPUT_FORMAT == "3mf" and rec["fit"] != fit:
        return "refit", "needs plate fitting"
    return "current", "up to date"


def _pass_on(queue):
    while (what := queue.get()) is not None:
        tell(**what)


def run_jobs(cfg, job, fn, indices, label, verb, report):
    """Run fn(cfg, job, idx) for every index (in N_WORKERS processes if > 1), with a progress bar; report(result) -> text for the bar."""
    if cfg.N_WORKERS > 1 and len(indices) > 1:
        for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
            os.environ.setdefault(_v, "2")             # children inherit this; stops each worker from grabbing every core
        ctx = multiprocessing.get_context("spawn")     # the same on every system; each gets cfg and job once, via _init_worker, and a tile's layers with the tile
        queue = ctx.SimpleQueue() if _TELL else None       # what the workers tell the app
        listener = threading.Thread(target=_pass_on, args=(queue,), daemon=True)
        if queue:
            listener.start()
        try:
            with Progress(len(indices), label) as bar, ProcessPoolExecutor(
                    max_workers=cfg.N_WORKERS, mp_context=ctx, initializer=_init_worker, initargs=(cfg, replace(job, **job.layers_of()), queue)) as ex:
                bar.set(f"starting {min(cfg.N_WORKERS, len(indices))} workers")
                futures = [ex.submit(_in_worker, fn, i, job.layers_of(i)) for i in indices]
                for fut in as_completed(futures):
                    bar.update(1, f"last: {report(fut.result())}")
            if queue:
                queue.put(None)
                listener.join()
                tell(event="workers_gone")
        except Exception as e:
            warn(f"a worker stopped ({e!r}), perhaps out of memory: if so, lower N_WORKERS (in the app: App settings) and re-run; "
                 f"finished tiles are skipped because RESUME is on.")
            raise
    else:
        with Progress(len(indices), label) as bar:
            for i in indices:
                bar.set(f"{verb} {job.tile_tags[i]}")
                report(fn(cfg, job, i))
                bar.update(1)


# ---------------------------------------------------------------- dovetails
# ---------------------------------------------------------------- worker state (workers are spawned: they share no memory with the main process)
_WORKER = None                                   # (cfg, job without layers) of a worker process, so they are not sent again with every tile


def _end_with_parent():
    """A worker doesn't notice by itself that the main process was stopped: it would finish its tile, which can take an hour."""
    multiprocessing.connection.wait([multiprocessing.parent_process().sentinel])
    os._exit(1)


def _init_worker(cfg, job, queue=None):
    """queue: takes what tell() is told to the main process, if the app wants to know."""
    global _WORKER, _TELL
    _WORKER = (cfg, job)
    threading.Thread(target=_end_with_parent, daemon=True).start()
    if queue is not None:
        _TELL = queue.put
        tell(event="worker", pid=os.getpid())


def _in_worker(fn, idx, layers):
    cfg, job = _WORKER
    return fn(cfg, replace(job, **layers), idx)


def report_min_bounding_rect(cfg, label, geom):
    """Print the minimum-area (rotated) bounding rectangle of a border, at model scale (mm), for sizing a backer board."""
    if geom is None or geom.is_empty:
        info(f"  {label}: empty, nothing to measure")
        return
    rect = geom.minimum_rotated_rectangle
    pts = list(rect.exterior.coords)[:4]
    e0 = float(np.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]))
    e1 = float(np.hypot(pts[2][0] - pts[1][0], pts[2][1] - pts[1][1]))
    (ax, ay), long_e, short_e = ((pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]), e0, e1) if e0 >= e1 else \
                                ((pts[2][0] - pts[1][0], pts[2][1] - pts[1][1]), e1, e0)
    ang = float(np.degrees(np.arctan2(ay, ax))) % 180.0          # long side, CCW from +X (map east)
    to_mm = 1.0 / cfg.MM_TO_M                                         # projected metres -> model mm
    bx0, by0, bx1, by1 = geom.bounds
    info(f"  {label}: {long_e * to_mm:,.0f} x {short_e * to_mm:,.0f} mm (min rectangle, long side {ang:.0f} deg from east)")
    detail(f"    axis-aligned box (X x Y): {(bx1 - bx0) * to_mm:,.1f} x {(by1 - by0) * to_mm:,.1f} mm; "
           f"footprint fills {geom.area / rect.area * 100:.1f}% of the rectangle")


def pick_tiles(job, wanted):
    """Rows of the grid for these tiles, each given by its name in the grid or the name of its file."""
    out = []
    for name in wanted:
        rows = [i for i, tag in job.tile_tags.items() if name in (tag, tile_label(job, i))]
        if not rows:
            raise SystemExit(f"There is no tile {name!r} in the grid. It has: {', '.join(tile_label(job, i) for i in job.tile_tags)}")
        out += rows
    return [i for i in job.grid.index if i in set(out)]


def _ready_folder(cfg, record):
    os.makedirs(cfg.OUTPUT_FOLDER, exist_ok=True)
    record.save()
    for folder in {cfg.OUTPUT_FOLDER, getattr(cfg, "PART_FOLDER", None) or cfg.OUTPUT_FOLDER}:
        for leftover in os.listdir(folder) if os.path.isdir(folder) else ():
            if leftover.endswith(".part"):
                remove_output(os.path.join(folder, leftover))


def terrain_box(cfg):
    """What the flat rim along the outermost border (RIM_MM, a frame's backer) leaves for the map; None without a rim."""
    if not cfg.RIM_MM:
        return None
    (x0, y0, x1, y1), r = gpd.read_file(cfg.BORDER_PATH).to_crs(cfg.CRS).total_bounds, cfg.RIM_MM * cfg.MM_TO_M
    return box(x0 + r, y0 + r, x1 - r, y1 - r)


def _load_outline(cfg, job):
    """Outermost border, tile outline and what each tile may fill -> job. Returns the box around the grid that all layers are cut to."""
    with step(f"Loading outermost border ({os.path.basename(cfg.BORDER_PATH)})"):
        clip_box = grid_clip_box(cfg, job.grid.total_bounds)
        job.border_union = load_outline(cfg, cfg.BORDER_PATH, clip_box)
        # Tile outline: the outermost border, grown outward by the bullnose depth d_c when the bullnose is on (its top edge then lies on the border).
        if cfg.BULLNOSE_ENABLED:
            _skirt_mm = bullnose_levels(cfg)[1]
            job.outline_union = job.border_union.buffer(_skirt_mm * cfg.MM_TO_M, join_style=1)
            detail(f"Bullnose: grows {_skirt_mm:.2f} mm out from the outermost border (its top edge sits on the border)")
        else:
            job.outline_union = job.border_union
        job.areas = tile_areas(cfg, job.grid, job.border_union)
        _left = unprinted_parts_mm2(cfg, job.grid, load_outline(cfg, cfg.BORDER_PATH))
        if _left:
            _sizes = ", ".join(f"{a:,.0f}" for a in _left[:5]) + (", ..." if len(_left) > 5 else "")
            warn(f"{len(_left)} part{'s' if len(_left) > 1 else ''} of the outermost border ({_sizes} mm2) in no grid cell: not printed. "
                 f"Add cells there to print {'them' if len(_left) > 1 else 'it'}")
    return clip_box


def _load_holes(cfg, job):
    job.mount_points = []
    if cfg.MOUNT_POINTS_PATH:
        if not os.path.exists(cfg.MOUNT_POINTS_PATH):
            raise SystemExit(f"MOUNT_POINTS_PATH not found: {cfg.MOUNT_POINTS_PATH} (delete the key in the config to build without mounting holes)")
        job.mount_points = load_mount_points(cfg)
        detail(f"Mounting holes: {len(job.mount_points)} points; tiles {cfg.MOUNT_HOLE_DIAMETER_MM:g} mm dia x {cfg.MOUNT_HOLE_DEPTH_MM:g} mm deep "
              f"from the back, templates {cfg.TEMPLATES_MOUNT_HOLE_DIAMETER_MM:g} mm dia all the way through")
        n_hit = sum(1 for p in job.mount_points if any(p.within(c) for c in job.grid.geometry if c is not None and not c.is_empty))
        if n_hit < len(job.mount_points):
            warn(f"{len(job.mount_points) - n_hit} mounting points lie outside every tile cell and are ignored")


def _load_connectors(cfg, job):
    """The bow-tie connectors that join two tiles; a word about the others."""
    keys = load_bowties(cfg)
    _, used, lone = bowtie_pockets(cfg, job.grid, keys)
    if lone:
        warn(f"{len(lone)} bow-tie connector{'s' if len(lone) > 1 else ''} in {os.path.basename(cfg.BOWTIES_PATH)} in fewer than two tiles: left out")
    past = sum(not k.within(job.border_union) for k in used)
    if past:
        warn(f"{past} bow-tie connector{'s reach' if past > 1 else ' reaches'} past the outermost border: the pocket is open there")
    return used


def _key_groups(cfg, keys, name, height):
    """[(name, mesh, how many)] of the keys to print: one group for each shape."""
    shapes_ = key_shapes(cfg, keys)
    return [(name if len(shapes_) == 1 else f"{name}_{i}", trimesh.creation.extrude_polygon(s, height=height), n) for i, (s, n) in enumerate(shapes_, 1)]


def _tile_key_groups(cfg, keys):
    return _key_groups(cfg, keys, "dovetail_key", cfg.DOVETAIL_HEIGHT_MM - cfg.DOVETAIL_HEIGHT_CLEARANCE_MM)


def build_keys(cfg, job, record, rebuild=False):
    """Make the file with the keys of the bow-tie connectors, unless it is up to date."""
    sig = keys_signature(cfg)
    if cfg.RESUME and not rebuild and _tile_state(cfg, record, KEYS, sig, None)[0] in ("current", "empty"):
        info("Bow-tie keys: up to date")
        tell(event="tile", tag=KEYS, state="ok", text="up to date", warnings=[])
        return
    tell(event="tile", tag=KEYS, state="running", text="")
    if job.border_union is None:
        _load_outline(cfg, job)
    path = output_path(cfg, KEYS)
    check_replaceable(path)
    record.starts([KEYS], sig, None)
    groups = _tile_key_groups(cfg, _load_connectors(cfg, job))
    if not groups:
        record.empty(KEYS, sig, "no connector joins two tiles")
        tell(event="tile", tag=KEYS, state="skip", text="no connector joins two tiles", warnings=[])
        return
    n, plates = sum(c for _, _, c in groups), write_keys_project(cfg, path, groups)
    record.done(KEYS, sig, None)
    text = f"{n} key{'s' if n > 1 else ''} on {plates} plate{'s' if plates > 1 else ''}"
    info(f"  -> {os.path.basename(path)}: {text}")
    tell(event="tile", tag=KEYS, state="ok", text=text, warnings=[])


def keys_on_plates(cfg):
    """For the preview: [(bed width, bed depth, thickness in mm, [plates: lists of the outlines of the keys, where they lie on it])], those for the
    tiles and, where there is a layout, those that go with it (thickness None: that of the layout)."""
    keys_files(cfg)
    job = load_grid(cfg)
    _load_outline(cfg, job)

    def outlines(plate):
        for item in plate:
            V, F, _ = item["load"]()
            flat = V[F][np.ptp(V[F][:, :, 2], axis=1) < 1e-9]
            shape = shapely.union_all(shapely.polygons(flat[flat[:, 0, 2] == V[:, 2].min()][:, :, :2]), grid_size=1e-6)
            x, y, _, _ = shape.bounds
            yield translate(shape, item["place"][0] - x, item["place"][1] - y)
    sets = [(cfg.DOVETAIL_HEIGHT_MM - cfg.DOVETAIL_HEIGHT_CLEARANCE_MM, _tile_key_groups(cfg, _load_connectors(cfg, job)), cfg.BAMBU_TEMPLATE_3MF)]
    if cfg.OVERHANG_PATH and os.path.exists(cfg.OVERHANG_PATH) and cfg.TEMPLATES_DOVETAILS:
        shown = _layout_connectors(cfg, job, load_outline(cfg, cfg.OVERHANG_PATH, grid_clip_box(cfg, job.grid.total_bounds)))
        tpl = cfg.TEMPLATES_BAMBU_TEMPLATE_3MF
        sets.append((None, _key_groups(cfg, shown, "template_key", cfg.TEMPLATES_HEIGHT_MM), tpl if tpl and os.path.exists(tpl) else None))
    out = []
    for thick, groups, template in sets:
        if groups:
            bed_w, bed_d, plates = _plates_of_keys(cfg, groups, template)
            no_go = layout.template_exclude(parse_template_settings(read_template_raw(cfg, template)))
            shown = []
            for p in plates:
                keys = list(outlines(p))
                shift = layout.clear_shift([shapely.convex_hull(k) for k in keys], no_go, (0.0, 0.0, bed_w, bed_d), cfg.TILE_SHIFT_STEP_MM)
                shown.append([translate(k, *shift) for k in keys] if shift and shift != (0.0, 0.0) else keys)    # as write_bambu_project puts them
            out.append((bed_w, bed_d, thick, shown))
    return out


def _warn_collisions(cfg, job, pocket_map, diameter_mm, what):
    """Warn for every mounting hole (of the given diameter) that overlaps a bow-tie pocket."""
    r = diameter_mm / 2.0 * cfg.MM_TO_M
    hits = []
    for k, p in enumerate(job.mount_points):
        c = p.buffer(r, quad_segs=32)
        for idx, polys in pocket_map.items():
            if any(c.intersects(pk) for pk in polys):
                hits.append(f"point #{k + 1} ({p.x:.1f}, {p.y:.1f}) / {job.tile_tags[idx]}")
    if hits:
        warn(f"{len(hits)} mounting hole(s) collide with a bow-tie pocket in the {what}: " + "; ".join(hits))


LAYOUT_POCKET_WALL_MM = 1.0        # a pocket closer than this to the edge of the layout would break out
LAYOUT_WALL_MM = 3.0               # less than this between a mounting hole and the edge of the layout is too little


def _warn_holes_at_edge(cfg, job, ov):
    """Warn for mounting holes that the layout can't show well: cut off by its edge, outside it, or so close that the rest would break."""
    r, close, outside = cfg.TEMPLATES_MOUNT_HOLE_DIAMETER_MM / 2, {}, {}
    for p in job.mount_points:
        tile = next((i for i, cell in job.grid.geometry.items() if cell is not None and p.within(cell)), None)
        if tile is not None and not p.buffer((r + LAYOUT_WALL_MM) * cfg.MM_TO_M).within(ov):
            found = close if p.buffer(r * cfg.MM_TO_M).within(ov) else outside
            found[tile] = found.get(tile, 0) + 1
    for found, what in ((outside, "cut off by the edge of the layout, or outside it"), (close, f"less than {LAYOUT_WALL_MM:g} mm from the edge of the layout")):
        if found:
            n = sum(found.values())
            warn(f"{n} mounting hole{'s' if n > 1 else ''} {what}: tile {', '.join(tile_label(job, i) for i in found)}. Use a smaller setback for the "
                 f"layout border, or move {'them' if n > 1 else 'it'} inward")


def _grid_part(cfg, job, path):
    """What the grid covers of the outline in this file, as it is there."""
    return gpd.read_file(path).to_crs(cfg.CRS).geometry.union_all().intersection(job.grid.geometry.union_all())


def _layout_connectors(cfg, job, ov):
    inside = ov.buffer(-LAYOUT_POCKET_WALL_MM * cfg.MM_TO_M)
    every = _load_connectors(cfg, job)
    shown = [k for k in every if k.buffer(cfg.DOVETAIL_CLEARANCE_MM * cfg.MM_TO_M, join_style=2).within(inside)]
    if len(shown) < len(every):
        warn(f"{len(every) - len(shown)} of {len(every)} bow-tie connectors lie too close to the edge of the layout: left out of it")
    return shown


def layout_shapes(cfg):
    """(job, {tile: its sheet, as layout_shape gives it}) for the preview."""
    layout_files(cfg)
    job = load_grid(cfg)
    _load_outline(cfg, job)
    _load_holes(cfg, job)
    ov = load_outline(cfg, cfg.OVERHANG_PATH, grid_clip_box(cfg, job.grid.total_bounds))
    pockets = bowtie_pockets(cfg, job.grid, _layout_connectors(cfg, job, ov))[0] if cfg.BOWTIES_PATH and cfg.TEMPLATES_DOVETAILS else {}
    shapes = {idx: layout_shape(cfg, job, idx, ov, pockets) for idx, cell in job.grid.geometry.items() if cell is not None and not cell.is_empty}
    return job, {idx: s for idx, s in shapes.items() if not s[0].is_empty}


def _make_layout(cfg, job):
    """-> (status, tag, text, warnings, details), as for a tile."""
    t0, warns, details = time.time(), [], []
    if job.border_union is None:
        _load_outline(cfg, job)
    if not job.mount_points:
        _load_holes(cfg, job)
    with step(f"Loading layout border ({os.path.basename(cfg.OVERHANG_PATH)})"):
        ov = load_outline(cfg, cfg.OVERHANG_PATH, grid_clip_box(cfg, job.grid.total_bounds))
    report_min_bounding_rect(cfg, "layout border", _grid_part(cfg, job, cfg.OVERHANG_PATH))
    pockets, keys = {}, []
    with captured(warns, details):
        if cfg.BOWTIES_PATH and cfg.TEMPLATES_DOVETAILS:               # the same as in the tiles, but not those that reach the edge of the layout
            shown = _layout_connectors(cfg, job, ov)
            pockets = bowtie_pockets(cfg, job.grid, shown)[0]
            detail(f"pockets: {len(shown)}")
            _warn_collisions(cfg, job, pockets, cfg.TEMPLATES_MOUNT_HOLE_DIAMETER_MM, "layout")
            keys = _key_groups(cfg, shown, "template_key", cfg.TEMPLATES_HEIGHT_MM)      # one per pocket, as thick as the templates
        _warn_holes_at_edge(cfg, job, ov)
        path = output_path(cfg, LAYOUT)
        n = build_templates(cfg, job, ov, pockets, keys, path)
    if not n:
        return ("skip", LAYOUT, "the layout border is in no grid cell", warns, details)
    return ("ok", LAYOUT, f"{n} plates, {output_bytes(path) / 1e6:.1f} MB, {_fmt_dur(time.time() - t0)}", warns, details)


def build_layout(cfg, job, record, rebuild=False):
    """Make the layout templates, unless they are up to date. Returns False if that failed."""
    sig = layout_signature(cfg)
    if cfg.RESUME and not rebuild and _tile_state(cfg, record, LAYOUT, sig, None)[0] in ("current", "empty"):
        info("Layout: up to date")
        tell(event="tile", tag=LAYOUT, state="ok", text="up to date", warnings=[])
        return True
    info("Building the layout")
    tell(event="tile", tag=LAYOUT, state="running", text="")         # seconds: no steps to tell apart
    record.starts([LAYOUT], sig, None)
    try:
        status, _, text, warns, details = _make_layout(cfg, job)
    except Exception as e:
        status, text, warns, details = "fail", f"{e!r}\n{traceback.format_exc()}", [], []
    if status == "ok":
        record.done(LAYOUT, sig, None)
        info(f"  -> {os.path.basename(output_path(cfg, LAYOUT))}: {text}")
    elif status == "skip":
        record.empty(LAYOUT, sig, text)
        info(f"  nothing to build: {text}")
    else:
        record.failed(LAYOUT)
        warn(f"the layout FAILED: {text}", once=False)
    tell(event="tile", tag=LAYOUT, state=status, text=text.split("\n")[0], warnings=warns)
    for w_ in warns:
        warn(f"layout: {w_}", once=False)
    for d in details:
        detail(f"      {d}")
    return status != "fail"


def build(cfg, rebuild=False, tiles=None):
    """Build the tiles of the project described by cfg (tiler.core.config.Config).
    tiles=None: all that aren't there yet. If settings or inputs changed since those in OUTPUT_FOLDER were built, it stops, unless rebuild is
    True: then that folder is deleted first.
    tiles=[names]: only these, unless they are up to date; rebuild: also then. The other tiles stay as they are, whatever they were built with.
    The name "layout" stands for the layout templates, which are only built when asked for; "bowties" for the keys of the connectors."""
    global _VERBOSE
    _VERBOSE = cfg.VERBOSE
    _SEEN_WARN.clear()
    if (cfg.PAINT or cfg.UNMAPPED_PATH) and cfg.OUTPUT_FORMAT == "stl":
        info("config: note - painting only exists in 3MF output; OUTPUT_FORMAT = 'stl' ignores every paint mask.")
    t_run = time.time()
    job = load_grid(cfg)
    with_layout = tiles is not None and LAYOUT in tiles
    with_keys = bool(cfg.BOWTIES_PATH) if tiles is None else KEYS in tiles
    tiles = None if tiles is None else [t for t in tiles if t not in (KEYS, LAYOUT)]
    if cfg.OUTPUT_FORMAT == "mesh":                                      # the output nodes make keys and layout, on their plates
        with_layout = with_keys = False
    if with_layout:
        layout_files(cfg)                                                # said now, not after the tiles
        check_replaceable(output_path(cfg, LAYOUT))
    if with_keys:
        keys_files(cfg)
        check_replaceable(output_path(cfg, KEYS))
    wanted = list(job.grid.index) if tiles is None else pick_tiles(job, tiles)
    info(f"{Path(__file__).name}: {cfg.CONFIG_PATH.name} -> {os.path.basename(cfg.OUTPUT_FOLDER)}"
         + ("  (verbose)" if cfg.VERBOSE else ""))
    _w_mm, _h_mm = (v * 1000.0 / cfg.SCALE for v in map_extent_m(cfg.BORDER_PATH, cfg.CRS))
    info(f"Map: {crs_label(cfg.CRS)}, scale 1 : {cfg.SCALE:,.0f}" + (f" (from PRINT_SIZE_MM, {cfg.PRINT_SIZE_AXIS})" if cfg.SCALE_FROM_SIZE else " (fixed SCALE)")
         + f"; outermost border {_w_mm:,.0f} x {_h_mm:,.0f} mm")
    if not (wanted or with_layout or with_keys):                                        # an output node asked only for its keys or layout
        info("No tiles to build")
        return
    if (with_layout or with_keys) and not wanted:                                       # needs no more than the outlines, and no layer of the tiles
        record = TileRecord(cfg)
        _ready_folder(cfg, record)
        if with_keys:
            build_keys(cfg, job, record, rebuild)
        if with_layout:
            build_layout(cfg, job, record, rebuild)
        info(f"\nDone in {_fmt_dur(time.time() - t_run)}.")
        return
    with rasterio.open(cfg.DEM_PATH) as _src:
        _dem_res = abs(_src.transform.a)
        if _src.crs is not None and not cfg.CRS.equals(_src.crs.to_wkt(), ignore_axis_order=True):
            warn(f"DEM_PATH is in {_src.crs.to_string()}, not the map CRS: run Elevation Model again")
    _cell_m = _dem_res * cfg.STEP
    info(f"Mesh cell: {_cell_m:g} m = {_cell_m * 1000.0 / cfg.SCALE:.3f} mm on the print "
         f"(target {cfg.CELL_NOZZLE_RATIO:g} x {cfg.NOZZLE_MM:g} mm nozzle = {cfg.TARGET_CELL_M:g} m)")
    if abs(_cell_m / cfg.TARGET_CELL_M - 1.0) > 0.1:
        warn(f"the DEM cell ({_dem_res:g} m) x STEP ({cfg.STEP}) is {_cell_m:g} m, not the {cfg.TARGET_CELL_M:g} m the print size and nozzle "
             f"call for: run Elevation Model again (and set STEP = 1) or change STEP")
    if cfg.IGNORED_KEYS:
        info(f"config: {', '.join(cfg.IGNORED_KEYS)} no longer used; ignored.")
    # ---------------------------------------------------------------- setup
    sig, fit, record = tile_signature(cfg), plate_fit_signature(cfg), TileRecord(cfg)
    if tiles is None:
        old = record.there(job.tile_tags.values())
        stale = [n for n in old if record.files.get(n, {}).get("sig") != sig]
        if stale and cfg.RESUME and not rebuild:
            raise SystemExit(f"Stopped: settings or input files changed since {len(stale)} of the {len(old)} tiles in {cfg.OUTPUT_FOLDER} were built.\n"
                             f"  To keep those files: set another OUTPUT_FOLDER, or move them somewhere else.\n"
                             f"  To build only some tiles again: run again with --tiles and their names.\n"
                             f"  To delete that folder and build every tile again: run again with --rebuild.")
        if (stale or not cfg.RESUME) and os.path.exists(cfg.OUTPUT_FOLDER):
            info("Settings or input files changed since the last run: rebuilding every tile" if cfg.RESUME else "RESUME is off: rebuilding every tile")
            shutil.rmtree(cfg.OUTPUT_FOLDER)
            record.files = {}
    _ready_folder(cfg, record)
    keep = cfg.RESUME and not (rebuild and tiles is not None)            # tiles that are up to date
    if keep and not (with_keys or with_layout) and all(_tile_state(cfg, record, job.tile_tags[i], sig, fit)[0] in ("current", "empty") for i in wanted):
        for i in wanted:                                                 # loading the layers takes minutes on a big map: not for nothing
            tell(event="tile", tag=job.tile_tags[i], state="ok", text="up to date", warnings=[])
        info(f"All {len(wanted)} tiles up to date")
        return
    clip_box = _load_outline(cfg, job)
    if (terrain := terrain_box(cfg)) is not None:         # no land and no paint on the rim
        clip_box = clip_box.intersection(terrain)

    job.unmapped_by_tile = {}
    _unm = None
    if cfg.UNMAPPED_PATH:
        if not os.path.exists(cfg.UNMAPPED_PATH):
            raise SystemExit(f"UNMAPPED_PATH not found: {cfg.UNMAPPED_PATH} (delete the key in the config to build without it)")
        with step(f"Loading unmapped land ({os.path.basename(cfg.UNMAPPED_PATH)})"):
            _fl = gpd.read_file(cfg.UNMAPPED_PATH).to_crs(cfg.CRS)
            _fl = _fl[_fl.geometry.notna() & ~_fl.geometry.is_empty]
            _unm = polys_only(shapely.union_all(shapely.make_valid(_fl.geometry.values)).intersection(clip_box))   # not simplified: it shares its border with the land mask
            shapely.prepare(_unm)
            for _i, _cell in job.grid.geometry.items():           # paint polygons: clipped to each tile cell, like the other paint masks
                if _cell is not None and not _cell.is_empty and _unm.intersects(_cell):
                    _part = polys_only(_unm.intersection(_cell))
                    if not _part.is_empty:
                        job.unmapped_by_tile[_i] = _part
            detail(f"  unmapped land: {len(_fl):,} polygons from {os.path.basename(cfg.UNMAPPED_PATH)}; {len(job.unmapped_by_tile)} of {len(job.grid)} tiles "
                   f"touch it; real DEM terrain, painted filament slot {cfg.UNMAPPED_FILAMENT} over every other colour")
            del _fl

    job.landmask_by_tile = {}
    if cfg.LAND_MASK_PATH:
        if not os.path.exists(cfg.LAND_MASK_PATH):
            raise SystemExit(f"LAND_MASK_PATH not found: {cfg.LAND_MASK_PATH} (delete the key in the config to build without a land mask)")
        with step(f"Loading land mask ({os.path.basename(cfg.LAND_MASK_PATH)})"):
            _lm = gpd.read_file(cfg.LAND_MASK_PATH).to_crs(cfg.CRS)
            _lm = _lm[_lm.geometry.notna() & ~_lm.geometry.is_empty]
            _lmu = shapely.union_all(shapely.make_valid(_lm.geometry.values))
            _lmu = polys_only(_lmu.intersection(clip_box))
            if _unm is not None and not _unm.is_empty:    # land = land mask OR unmapped land; only what is outside both becomes sea
                _eps = 0.01 * cfg.MM_TO_M                     # close hairline gaps along the shared border (they would become sea-level slits)
                _lmu = polys_only(_lmu.union(_unm).buffer(_eps, join_style=2).buffer(-_eps, join_style=2))
            shapely.prepare(_lmu)
            _pad = 10000.0                                # metres: more than the DEM lattice padding around a tile
            for _i, _cell in job.grid.geometry.items():
                if _cell is None or _cell.is_empty:
                    continue
                _win = box(*_cell.bounds).buffer(_pad, join_style=2)
                if _lmu.intersects(_win):
                    _part = polys_only(shapely.intersection(_lmu, _win))
                    if not _part.is_empty:
                        job.landmask_by_tile[_i] = _part
            detail(f"  land mask: {len(_lm):,} polygons from {os.path.basename(cfg.LAND_MASK_PATH)}"
                   + (f" + unmapped land" if _unm is not None else "") + f"; {len(job.landmask_by_tile)} of {len(job.grid)} tiles "
                   f"touch land; outside = 0 m, inside >= {cfg.MIN_LAND_ELEV_M:g} m")
            del _lm, _lmu
    del _unm

    def load_paint_mask(la, place):
        """The polygons of a paint layer, reprojected, repaired, clipped and simplified once, then clipped to every tile cell."""
        with step(f"Loading {la.name.lower()} ({os.path.basename(la.path)})"):
            gdf = gpd.read_file(la.path).to_crs(cfg.CRS)
            gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty]
            u = polys_only(shapely.union_all(shapely.make_valid(gdf.geometry.values)).intersection(clip_box))      # make_valid: survey shapefiles often have bad rings
            if cfg.SIMPLIFY_MM > 0:
                u = u.simplify(cfg.SIMPLIFY_MM * cfg.MM_TO_M, preserve_topology=True)
            if la.min_width_mm > 0:                           # widen only the parts narrower than this (rivers); wide lakes keep their outline
                r = la.min_width_mm / 2.0 * cfg.MM_TO_M
                narrow = u.difference(u.buffer(-r).buffer(r))
                u = polys_only(u.union(narrow.buffer(r)))
                u = u if terrain is None else polys_only(u.intersection(terrain))
                detail(f"  {la.name.lower()}: parts narrower than {la.min_width_mm:g} mm widened to it")
            shapely.prepare(u)
            out = {}
            for i, cell in job.grid.geometry.items():
                if cell is not None and not cell.is_empty and u.intersects(cell):
                    part = polys_only(u.intersection(cell))
                    if not part.is_empty:
                        out[i] = part
            detail(f"  {la.name.lower()}: {len(gdf):,} polygons from {os.path.basename(la.path)}; {len(out)} of {len(job.grid)} tiles touch it; "
                   f"painted filament slot {la.filament}, {place} of {len(cfg.PAINT)}, later over earlier")
            return out

    job.paint_by_tile = {la.key: load_paint_mask(la, n) for n, la in enumerate(cfg.PAINT, 1)} if cfg.OUTPUT_FORMAT != "stl" else {}
    gc.collect()
    # ---- minimum bounding rectangles (as built: borders cut to the tile grid), for fitting a backer board ----
    with step("Measuring backer board"):
        _border_raw = _grid_part(cfg, job, cfg.BORDER_PATH)
    report_min_bounding_rect(cfg, "outer_border", _border_raw)
    del _border_raw


    if cfg.MARKS_ENABLED:
        detail(f"Tile ID field: {job.id_field!r}" if job.id_field else
               "Tile ID field: none found in the grid gpkg (set TILE_ID_FIELD); using row number")
        id_text_mm("0", 5.0)           # warm up matplotlib's font cache before the workers start


    _load_holes(cfg, job)

    job.dovetail_pockets = {}      # tile index -> list of pocket polygons (projected metres)
    if cfg.BOWTIES_PATH:
        keys = _load_connectors(cfg, job)
        job.dovetail_pockets = bowtie_pockets(cfg, job.grid, keys)[0]
        _warn_collisions(cfg, job, job.dovetail_pockets, cfg.MOUNT_HOLE_DIAMETER_MM, "tiles")
        n_shapes = len(key_shapes(cfg, keys))
        info(f"  {len(keys)} bow-tie connectors in {n_shapes} size{'s' if n_shapes != 1 else ''}")
    if with_keys:
        build_keys(cfg, job, record, rebuild and tiles is not None)


    # ---------------------------------------------------------------- run
    keep = cfg.RESUME and not (rebuild and tiles is not None)            # tiles that are up to date
    pre_existing = [i for i in wanted if keep and _tile_state(cfg, record, job.tile_tags[i], sig, fit)[0] in ("current", "refit")]
    indices = [i for i in wanted if i not in set(pre_existing)]
    counts = {"ok": 0, "exists": len(pre_existing), "skip": 0, "fail": 0}
    failed = []

    def make_report(counts, failed, refit=False):
        def report(res):
            status, tag, text, warns, details = res
            counts[status] += 1
            if status == "ok":
                record.done(tag, sig, fit)
            elif not refit:
                record.empty(tag, sig, text) if status == "skip" else record.failed(tag)
            tell(event="tile", tag=tag, state=status, text=text.split("\n")[0], warnings=warns)
            if status == "ok":
                info(f"  {tag}  {text}")
            elif status == "fail":
                failed.append(tag)
                warn(f"{tag} FAILED: {text}", once=False)
            else:
                detail(f"  {tag}: skipped ({text})")
            for w_ in warns:
                warn(f"{tag}: {w_}", once=False)
            for d in details:
                detail(f"      {d}")
            return tag
        return report

    # plate fitting: tiles already on disk from an earlier run are re-fitted (not rebuilt) when the fitting or the template changed
    to_fit = [i for i in pre_existing if _tile_state(cfg, record, job.tile_tags[i], sig, fit)[0] == "refit"]

    info(f"Building {len(indices)} tiles" + (f" ({counts['exists']} already built)" if counts["exists"] else "")
         + (f" on {cfg.N_WORKERS} workers" if cfg.N_WORKERS > 1 and indices else ""))
    t_tiles = time.time()
    if indices:
        for i in indices:
            check_replaceable(output_path(cfg, job.tile_tags[i]))
        record.starts([job.tile_tags[i] for i in indices], sig, fit)
        run_jobs(cfg, job, process_tile, indices, "Tiles", "building", make_report(counts, failed))
        info(f"  {counts['ok']} built" + (f", {counts['skip']} skipped (nothing to build)" if counts["skip"] else "")
             + (f", {counts['fail']} FAILED ({', '.join(failed)})" if counts["fail"] else "")
             + f" in {_fmt_dur(time.time() - t_tiles)}")

    refit_failed = []
    if to_fit:
        info(f"Re-fitting {len(to_fit)} existing tiles to their plates (template or plate settings changed)")
        rc = {"ok": 0, "exists": 0, "skip": 0, "fail": 0}
        t_fit = time.time()
        run_jobs(cfg, job, refit_tile, to_fit, "Re-fitting", "re-fitting", make_report(rc, refit_failed, refit=True))
        info(f"  {rc['ok']} re-fitted" + (f", {rc['fail']} FAILED ({', '.join(refit_failed)})" if rc["fail"] else "")
             + f" in {_fmt_dur(time.time() - t_fit)}")

    if with_layout:                                                      # after the tiles: it is turned on its plates as they are
        build_layout(cfg, job, record, rebuild)
    info(f"\nDone in {_fmt_dur(time.time() - t_run)}."
         + (f" {counts['fail']} tile(s) failed: {', '.join(failed)}" if counts["fail"] else ""))

