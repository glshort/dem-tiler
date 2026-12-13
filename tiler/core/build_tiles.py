import gc
import re
import contextlib
import os
import sys
import time
import shutil
import traceback
import multiprocessing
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
from pathlib import Path
try:
    import tomllib
except ModuleNotFoundError:        # Python < 3.11: pip install tomli
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[2]   # repository folder
from tiler.core.common import parse_crs, crs_label, check_print_settings, print_scale, cell_size_m, map_extent_m

# --- CONFIGURATION ---
# Every tunable value lives in the project's TOML file (see configs/defaults.toml for what each one does). Run from the repository folder:
#     python -m tiler.core.build_tiles projects/alaska.toml        (no argument = projects/alaska.toml)
# This runs at import time on purpose: Windows worker processes ("spawn") re-import this file and need the same values.
CONFIG_PATH = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "projects" / "alaska.toml"

_REQUIRED_KEYS = (
    "DEM_PATH", "GRID_PATH", "OCEAN_PATH", "OVERHANG_PATH", "OUTPUT_FOLDER", "CRS", "STEP",
    "PRINT_SIZE_MM", "PRINT_SIZE_AXIS", "NOZZLE_MM", "CELL_NOZZLE_RATIO",
    "OCEAN_LAYER_MM", "BASE_MM", "VERT_EXAG", "COAST_STEP_MM", "NODATA", "SEA_THRESHOLD_M", "OUTPUT_FORMAT",
    "SEA_COLOR", "LAND_MODIFIER_ENABLED", "LAND_TOP_PATTERN", "LAND_BASE_FILAMENT", "MODIFIER_ABOVE_SEA_MM",
    "MODIFIER_PAD_MM", "BAMBU_APP_VERSION", "BAMBU_SEA_FILAMENT", "VARIABLE_LAYER_HEIGHT",
    "LAYER_HEIGHT_ABOVE_SEA_MM", "BED_W_MM", "BED_D_MM", "DUAL_W_MM", "DUAL_D_MM", "PRIME_TOWER_AUTOPLACE",
    "PRIME_TOWER_DEPTH_MM", "PRIME_TOWER_GAP_MM", "PRIME_TOWER_CORNER", "TILE_SHIFT_FOR_TOWER", "TILE_SHIFT_STEP_MM",
    "ROTATE_FOR_BALANCE", "ROTATE_MIN_GAIN_MM", "PLATE_MARGIN_MM", "DOVETAIL_ENABLED", "DOVETAIL_WIDTH_MM", "DOVETAIL_WAIST_MM",
    "DOVETAIL_LENGTH_MM", "DOVETAIL_HEIGHT_MM", "DOVETAIL_CLEARANCE_MM", "DOVETAIL_HEIGHT_CLEARANCE_MM",
    "DOVETAIL_EDGE_MARGIN_MM", "DOVETAIL_KEYS_FILE", "KEYS_SPACING_MM",
    "DOVETAIL_TWO_KEY_RATIO", "DOVETAIL_FALLBACK_SCALES", "MARKS_ENABLED", "ID_TEXT_HEIGHT_MM", "ARROW_LENGTH_MM",
    "ARROW_WIDTH_MM", "MARK_FILAMENT", "MARK_EDGE_MARGIN_MM", "MARK_GAP_MM", "MARK_SCALES", "MARK_SEARCH_STEP_MM", "BULLNOSE_ROWS", "FILLET_PAD_MM", "CUT_TOP_MM",
    "SIMPLIFY_MM", "FLAT_TOL_MM", "MAX_MERGE_CELLS", "N_WORKERS", "RESUME", "TEMPLATES_HEIGHT_MM", "TEMPLATES_DOVETAILS",
    "MOUNT_HOLE_DIAMETER_MM", "TEMPLATES_MOUNT_HOLE_DIAMETER_MM",
    "PAINT_SPLIT_MIN_EDGE_MM", "MIN_LAND_ELEV_M",
)
_OPTIONAL_KEYS = ("SCALE", "VERBOSE", "TILE_ID_FIELD", "MARK_DEPTH_MM", "LAND_WALL_SEQUENCE", "DOVETAIL_TWO_KEY_INSET", "COMBINED_3MF", "BAMBU_TEMPLATE_3MF", "TEMPLATES_3MF", "TEMPLATES_BAMBU_TEMPLATE_3MF", "MOUNT_POINTS_PATH", "MOUNT_HOLE_DEPTH_MM", "SURFACE_ICE_PATH", "LAND_MASK_PATH", "SURFACE_WATER_PATH", "SURFACE_WATER_FILAMENT", "PAINT_LEAF_MM", "PAINT_MAX_DEPTH", "SURFACE_WATER_MIN_WIDTH_MM", "BULLNOSE_ENABLED", "UNMAPPED_PATH", "UNMAPPED_FILAMENT", "SURFACE_ICE_FILAMENT", "ALL_VEG_PATH", "ALL_VEG_FILAMENT", "FOREST_PATH", "FOREST_FILAMENT", "WALL_COLOR_DEPTH_MM", "KEYS_PLATE_WIDTH_MM",)   # may be omitted in the file -> None
_PATH_KEYS = ("DEM_PATH", "GRID_PATH", "OCEAN_PATH", "OVERHANG_PATH", "OUTPUT_FOLDER", "BAMBU_TEMPLATE_3MF", "TEMPLATES_3MF", "TEMPLATES_BAMBU_TEMPLATE_3MF", "MOUNT_POINTS_PATH", "SURFACE_ICE_PATH", "LAND_MASK_PATH", "SURFACE_WATER_PATH", "UNMAPPED_PATH", "ALL_VEG_PATH", "FOREST_PATH",)   # relative paths are resolved against the config file's folder


def _load_config(path):
    try:
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
    except FileNotFoundError:
        raise SystemExit(f"Config file not found: {path}")
    except tomllib.TOMLDecodeError as e:
        raise SystemExit(f"Config file {path} is not valid TOML: {e}")
    flat = {}
    for section, table in raw.items():
        if not isinstance(table, dict):
            raise SystemExit(f"{path}: '{section}' must be inside a [section] header")
        for key, value in table.items():
            if key in flat:
                raise SystemExit(f"{path}: key {key} appears more than once")
            flat[key] = value
    known = set(_REQUIRED_KEYS) | set(_OPTIONAL_KEYS)
    missing, unknown = sorted(set(_REQUIRED_KEYS) - set(flat)), sorted(set(flat) - known)
    if missing or unknown:
        raise SystemExit(f"Config file {path}:" + (f" missing keys: {', '.join(missing)}." if missing else "")
                         + (f" unknown keys (typo?): {', '.join(unknown)}." if unknown else ""))
    for key in _OPTIONAL_KEYS:
        if flat.get(key) in (None, ""):
            flat[key] = None
    for key in _PATH_KEYS:
        if flat[key]:
            flat[key] = str(path.parent / flat[key])
    return {k: (tuple(v) if isinstance(v, list) else v) for k, v in flat.items()}


globals().update(_load_config(CONFIG_PATH))
if VERBOSE is None:
    VERBOSE = False                              # omitted -> short output (see [logging] in the config)

# Projection and print scale (rules shared with prep_inputs.py). SCALE omitted -> worked out from PRINT_SIZE_MM; the main process
# computes it once and hands it to the workers through an environment variable (they re-import this file).
CRS = parse_crs(CRS)
check_print_settings(PRINT_SIZE_MM, PRINT_SIZE_AXIS, NOZZLE_MM, CELL_NOZZLE_RATIO)
SCALE_FROM_SIZE = SCALE is None
if SCALE_FROM_SIZE:
    SCALE = print_scale(OCEAN_PATH, CRS, PRINT_SIZE_MM, PRINT_SIZE_AXIS, env_key="BUILD_TILES_SCALE")
elif not SCALE > 0:
    raise SystemExit("config: SCALE must be > 0 (or omit it to work it out from PRINT_SIZE_MM)")
TARGET_CELL_M = cell_size_m(SCALE, NOZZLE_MM, CELL_NOZZLE_RATIO)
# Old keys that are still accepted but no longer do anything: every tile 3MF is now its own fitted one-plate project.
_IGNORED_KEYS = [k for k in ("COMBINED_3MF", "KEYS_PLATE_WIDTH_MM") if globals().get(k) is not None]


# ---------------------------------------------------------------- console output
# info(): always shown. detail(): only with VERBOSE = true. warn(): always shown, each distinct message once.
# Only the main process prints: Windows workers re-import this file and would otherwise repeat every note.
# While a progress bar is on screen, messages are printed above it and the bar is redrawn underneath.
_IS_MAIN = multiprocessing.current_process().name == "MainProcess"
_TTY = sys.stdout.isatty()
_BAR = None                                      # the progress bar currently on screen
_STEP = None                                     # [text, interrupted] of a step() line still waiting for its "done"
_SEEN_WARN = set()
_CAPTURE = None                                  # list collecting ("warn"|"detail", msg) inside captured(); None = print as usual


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
    if VERBOSE:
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
        sys.stdout.write("\r" + line + " " * max(0, self._len - len(line)))     # pad over a longer previous line (no ANSI codes: old Windows consoles)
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


if MARK_DEPTH_MM is None:
    MARK_DEPTH_MM = OCEAN_LAYER_MM               # inlay depth = exactly 1 layer (OCEAN_LAYER_MM, see BELOW_SEA_LAYER_PROFILE)

if MOUNT_HOLE_DEPTH_MM is None:
    MOUNT_HOLE_DEPTH_MM = DOVETAIL_HEIGHT_MM     # mounting holes as deep as the bow-tie pockets

# Colouring: every tile is ONE mesh. The object's default filament is the sea (BAMBU_SEA_FILAMENT). Everything above sea level is then
# PAINTED per triangle (paint_color), each layer over the one before:
#   stone (LAND_BASE_FILAMENT, every face above sea level, walls included) -> all vegetation -> forest -> surface water -> glaciers -> unmapped land
# (tiles only; never the layout templates or the dovetail keys). Faces that cross sea level are first cut exactly at sea level, so the
# stone paint starts on the sea-level layer boundary. The land modifier box only sets the top surface pattern / wall order, not the colour.
if OUTPUT_FORMAT not in ("3mf", "stl"):
    raise SystemExit(f"config: OUTPUT_FORMAT must be '3mf' or 'stl', got {OUTPUT_FORMAT!r} (the 'stl_pair' sea/land split no longer exists).")
if PAINT_LEAF_MM is None:
    PAINT_LEAF_MM = 0.05                         # target size of the smallest painted sub-triangle (mm)
if PAINT_MAX_DEPTH is None:
    PAINT_MAX_DEPTH = 8                          # deepest subdivision level written (Studio's own brush goes to 8)
if SURFACE_WATER_MIN_WIDTH_MM is None:
    SURFACE_WATER_MIN_WIDTH_MM = 0.0
if not (isinstance(PAINT_MAX_DEPTH, int) and 0 <= PAINT_MAX_DEPTH <= 12):
    raise SystemExit("config: PAINT_MAX_DEPTH must be a whole number from 0 to 12 (0 = whole triangles only, the old behaviour).")
if not PAINT_LEAF_MM > 0:
    raise SystemExit("config: PAINT_LEAF_MM must be > 0.")
if PAINT_SPLIT_MIN_EDGE_MM < 0:
    raise SystemExit("config: PAINT_SPLIT_MIN_EDGE_MM must be >= 0 (0 = cut every triangle along the contours).")
if SURFACE_ICE_PATH and not (isinstance(SURFACE_ICE_FILAMENT, int) and 1 <= SURFACE_ICE_FILAMENT <= 18):
    raise SystemExit("config: SURFACE_ICE_PATH needs SURFACE_ICE_FILAMENT, a filament slot from 1 to 18.")
GLACIER_FILAMENT = SURFACE_ICE_FILAMENT
for _p, _k in (("ALL_VEG_PATH", "ALL_VEG_FILAMENT"), ("FOREST_PATH", "FOREST_FILAMENT")):
    if globals()[_p] and not (isinstance(globals()[_k], int) and 1 <= globals()[_k] <= 18):
        raise SystemExit(f"config: {_p} needs {_k}, a filament slot number from 1 to 18.")
if SURFACE_WATER_FILAMENT is None:
    SURFACE_WATER_FILAMENT = BAMBU_SEA_FILAMENT  # lakes and rivers default to the sea colour
if not (isinstance(SURFACE_WATER_FILAMENT, int) and 1 <= SURFACE_WATER_FILAMENT <= 18):
    raise SystemExit("config: SURFACE_WATER_FILAMENT must be a filament slot number from 1 to 18.")
if not (isinstance(LAND_BASE_FILAMENT, int) and 1 <= LAND_BASE_FILAMENT <= 18):
    raise SystemExit("config: LAND_BASE_FILAMENT must be a filament slot number from 1 to 18.")
if WALL_COLOR_DEPTH_MM is None:
    WALL_COLOR_DEPTH_MM = 0.4                    # the top colour runs this far down vertical walls (5 x 0.08 mm land layers); 0 = off
if not WALL_COLOR_DEPTH_MM >= 0:
    raise SystemExit("config: WALL_COLOR_DEPTH_MM must be >= 0 (0 = walls stay stone).")
if UNMAPPED_FILAMENT is None:
    UNMAPPED_FILAMENT = LAND_BASE_FILAMENT       # unmapped land colour: omitted -> stone
if UNMAPPED_PATH and not (isinstance(UNMAPPED_FILAMENT, int) and 1 <= UNMAPPED_FILAMENT <= 18):
    raise SystemExit("config: UNMAPPED_FILAMENT must be a filament slot number from 1 to 18.")
if LAND_MODIFIER_ENABLED:
    # Studio slices each layer at its middle. The modifier floor must sit ABOVE sea level (so the sea keeps the default top pattern) and
    # BELOW the slice plane of the lowest land's top layer (land is always at least COAST_STEP_MM above sea), so every top surface of the
    # relief gets LAND_TOP_PATTERN.
    _mod_hi = COAST_STEP_MM - LAYER_HEIGHT_ABOVE_SEA_MM / 2
    if not 0.0 < MODIFIER_ABOVE_SEA_MM < _mod_hi:
        raise SystemExit(f"config: MODIFIER_ABOVE_SEA_MM ({MODIFIER_ABOVE_SEA_MM:g}) must be above 0 and below {_mod_hi:g}: Studio slices "
                         f"each layer at its middle, so the lowest land's top layer (sliced at {_mod_hi:g} mm above sea level) must be "
                         f"inside the modifier.")
if BULLNOSE_ENABLED is None:
    BULLNOSE_ENABLED = True                      # omitted -> bullnose on (the old behaviour)
if not isinstance(BULLNOSE_ENABLED, bool):
    raise SystemExit("config: BULLNOSE_ENABLED must be true or false.")
if not (isinstance(BULLNOSE_ROWS, int) and 2 <= BULLNOSE_ROWS <= 40):
    raise SystemExit("config: BULLNOSE_ROWS must be a whole number from 2 to 40.")
if LAND_MASK_PATH and not MIN_LAND_ELEV_M > SEA_THRESHOLD_M:
    raise SystemExit(f"config: MIN_LAND_ELEV_M ({MIN_LAND_ELEV_M}) must be greater than SEA_THRESHOLD_M ({SEA_THRESHOLD_M}), otherwise masked land would be flattened back to sea.")


if (SURFACE_ICE_PATH or SURFACE_WATER_PATH or ALL_VEG_PATH or FOREST_PATH or UNMAPPED_PATH) and OUTPUT_FORMAT != "3mf":
    info("config: note - painting only exists in 3MF output; OUTPUT_FORMAT = 'stl' ignores every paint mask.")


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



MM_TO_M = SCALE / 1000.0
PAINT_SLOTS = ({LAND_BASE_FILAMENT, SURFACE_WATER_FILAMENT, GLACIER_FILAMENT}
               | ({UNMAPPED_FILAMENT} if UNMAPPED_PATH else set()) | ({ALL_VEG_FILAMENT} if ALL_VEG_PATH else set())
               | ({FOREST_FILAMENT} if FOREST_PATH else set())) - {None}
LANDMASK_BY_TILE = {}                            # tile index -> land-mask polygons near that tile cell (projected metres); filled in main(). A tile missing from it has no land
UNMAPPED_BY_TILE = {}                            # tile index -> unmapped-land polygons (e.g. Canada) clipped to that tile cell, painted UNMAPPED_FILAMENT; filled in main()
GLACIER_BY_TILE = {}                             # tile index -> glacier polygons clipped to that tile cell (projected metres); filled in main()
WATER_BY_TILE = {}                               # tile index -> lake/river polygons clipped to that tile cell (projected metres); filled in main()
ALLVEG_BY_TILE = {}                              # tile index -> all-vegetation polygons clipped to that tile cell; filled in main()
FOREST_BY_TILE = {}                              # tile index -> forest polygons clipped to that tile cell; filled in main()
MOUNT_POINTS = []                                # shapely Points (projected metres); filled in main()


# ---------------------------------------------------------------- helpers
def polys_only(g):
    if isinstance(g, (Polygon, MultiPolygon)):
        return g
    if isinstance(g, GeometryCollection):
        parts = [p for p in g.geoms if isinstance(p, (Polygon, MultiPolygon)) and not p.is_empty]
        return MultiPolygon([q for p in parts for q in (p.geoms if isinstance(p, MultiPolygon) else [p])]) if parts else Polygon()
    return Polygon()


BULLNOSE_ANGLE_DEG = 45.0   # the bullnose arc meets the flat top and bottom at this angle (45 -> R = BASE_MM / sqrt(2))


def bullnose_levels(angle_deg=BULLNOSE_ANGLE_DEG):
    """Full bullnose on a wall of height H = BASE_MM: one circular arc centred at mid-height (H/2), whose apex touches the
    border at z = H/2. It meets the flat top and the flat bottom at `angle_deg` to the horizontal, so
    R = (H/2) / sin(90 - angle) (45 deg -> R = H / sqrt(2)); the arc reaches both flats d_c = R (1 - cos(90 - angle)) inward.
    The arc is divided into equal angular steps: BULLNOSE_ROWS rows across the whole bullnose, half above and half below mid-height
    (an odd count is rounded up to the next even number).
    Returns (R, d_c, d): the row breakpoints d (mm inward from the border, d[0] = 0, d[-1] = d_c)."""
    if not (0.0 < angle_deg < 90.0):
        raise ValueError("BULLNOSE_ANGLE_DEG must be in (0, 90)")
    phi = np.radians(90.0 - angle_deg)                  # radius direction above horizontal where the arc meets a flat
    R = (BASE_MM / 2.0) / np.sin(phi)
    d_c = R * (1.0 - np.cos(phi))
    n = max(1, -(-int(BULLNOSE_ROWS) // 2))             # rows per half
    d = R * (1.0 - np.cos(np.linspace(0.0, phi, n + 1)))
    d[-1] = d_c
    return R, d_c, d


BULLNOSE_APEX_MM = 0.01    # the cutters leave a vertical wall of 2 x this at the border, so the upper and lower cutters never touch
BULLNOSE_FLAT_MM = 0.01    # the cutters reach this far past the flat top/bottom at d_c, so they never graze those faces exactly


def bullnose_profile(R, d):
    """Cutter half-height f (mm above/below H/2) at each breakpoint d: the exact arc, nudged at the two ends (see the two
    constants above). Between breakpoints the profile is a straight facet."""
    f = np.sqrt(np.maximum(2.0 * R * d - d * d, 0.0))
    f[0] = BULLNOSE_APEX_MM
    f[-1] = BASE_MM / 2.0 + BULLNOSE_FLAT_MM
    return f


def bullnose_height(dist_mm, d, f):
    """Piecewise-linear cutter half-height at signed distance(s) dist_mm from the border (negative = outside the border);
    beyond the first/last breakpoint the first/last facet simply continues."""
    x = np.asarray(dist_mm, dtype=np.float64)
    y = np.interp(x, d, f)
    y = np.where(x < d[0], f[0] + (x - d[0]) * (f[1] - f[0]) / (d[1] - d[0]), y)
    return np.where(x > d[-1], f[-1] + (x - d[-1]) * (f[-1] - f[-2]) / (d[-1] - d[-2]), y)


def _signed_border_dist(ocean_local, minx, miny):
    """f(x_mm, y_mm) -> signed distance in model mm from tile-local points to the ocean border (negative outside the ocean)."""
    segs = []
    for g in shapely.get_parts(ocean_local.boundary):
        c = np.asarray(g.coords)
        if len(c) >= 2:
            segs.append(np.stack([c[:-1], c[1:]], axis=1))
    S = np.concatenate(segs)
    S = S[np.any(S[:, 0] != S[:, 1], axis=1)]
    tree = shapely.STRtree(shapely.linestrings(S))
    shapely.prepare(ocean_local)

    def f(x, y):
        xm = np.asarray(x, dtype=np.float64) * MM_TO_M + minx
        ym = np.asarray(y, dtype=np.float64) * MM_TO_M + miny
        _, dist = tree.query_nearest(shapely.points(xm, ym), return_distance=True, all_matches=False)
        dist = np.asarray(dist, dtype=np.float64) / MM_TO_M
        return np.where(shapely.contains_xy(ocean_local, xm, ym), dist, -dist)
    return f


def sloped_cutter(ring_m, minx, miny, upper, sdist, d, f):
    """One bullnose cutter: the ring (projected metres) extruded as a prism whose cutting face is not flat but follows the facet
    profile. upper=True: removes everything above z = H/2 + h(dist) (bottom face sloped, top flat at CUT_TOP_MM);
    upper=False: removes everything below z = H/2 - h(dist) (top face sloped, bottom flat at -1). The height of every vertex
    depends only on its distance from the border, so neighbouring rings meet exactly and the cut surface has no risers."""
    geom = to_local_mm(ring_m, minx, miny)
    polys = [g for g in getattr(geom, "geoms", [geom]) if g.geom_type == "Polygon" and not g.is_empty and g.area > 1e-4]
    h2 = BASE_MM / 2.0
    meshes = []
    for p in polys:
        m = trimesh.creation.extrude_polygon(p, height=1.0)          # bottom vertices at z = 0, top vertices at z = 1
        V = np.array(m.vertices, dtype=np.float64)
        low = V[:, 2] < 0.5
        h = bullnose_height(sdist(V[:, 0], V[:, 1]), d, f)
        if upper:
            V[:, 2] = np.where(low, h2 + h, CUT_TOP_MM)
        else:
            V[:, 2] = np.where(low, -1.0, h2 - h)
        meshes.append(trimesh.Trimesh(vertices=V, faces=np.asarray(m.faces), process=False))
    if not meshes:
        return None
    return meshes[0] if len(meshes) == 1 else trimesh.util.concatenate(meshes)


BULLNOSE_SKIRT_EPS_MM = 0.001   # the skirt is cut flat this far above sea level, so the cut never sits exactly on the flat sea surface


def build_bullnose_cutters(tile_area, minx, miny):
    """Bullnose along the whole outer edge, applied to every tile. It GROWS OUT from the ocean border: the tile outline is the ocean
    border pushed out by d_c (OUTLINE_UNION), and the arc runs from that outer edge (d = 0) back in to the ocean border itself (d = d_c),
    where it meets the flat top. So the top edge of the bullnose lies exactly on ocean_border.
    Each row is an exact OUTWARD offset ring of the ocean border (outward distance d_c - d[j] .. d_c - d[j+1]); its two cutters (one from
    above, one from below) have sloped faces following the arc's facet for that row, so the boolean itself produces the smooth facets.
    One more cutter flattens the whole skirt (outside the ocean border) to sea level, so terrain that runs off the map edge stops in a
    vertical cliff on the ocean border and never reaches the bullnose."""
    R, d_c, d = bullnose_levels()
    f = bullnose_profile(R, d)
    m = (d_c + FILLET_PAD_MM + 2.0) * MM_TO_M
    bx0, by0, bx1, by1 = tile_area.bounds
    ocean_local = polys_only(shapely.clip_by_rect(ocean_union, bx0 - m, by0 - m, bx1 + m, by1 + m))
    if ocean_local.is_empty or ocean_local.boundary.distance(tile_area) > (d_c + FILLET_PAD_MM) * MM_TO_M:
        return []
    sdist_ocean = _signed_border_dist(ocean_local, minx, miny)            # + inside the ocean border, - outside
    sdist = lambda x, y: sdist_ocean(x, y) + d_c                          # d coordinate: 0 at the outer (grown) edge, d_c on the ocean border
    grown = [ocean_local.buffer((d_c + FILLET_PAD_MM) * MM_TO_M, join_style=1)]
    for k in range(1, len(d)):
        out = d_c - d[k]
        grown.append(ocean_local.buffer(out * MM_TO_M, join_style=1) if out > 1e-9 else ocean_local)
    cutters = []
    for j in range(len(d) - 1):
        ring = polys_only(grown[j].difference(grown[j + 1]).intersection(tile_area))
        if ring.is_empty:
            continue
        for upper in (True, False):
            c = sloped_cutter(ring, minx, miny, upper, sdist, d, f)
            if c is not None:
                cutters.append(c)
    skirt = polys_only(grown[0].difference(ocean_local).intersection(tile_area))
    if not skirt.is_empty:
        top = SEA_Z + BULLNOSE_SKIRT_EPS_MM
        c = extrude_any_poly(skirt, minx, miny, height=CUT_TOP_MM - top, z_offset=top)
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


def build_adaptive_block(col_coords, row_coords, z_mm):
    rows, cols = z_mm.shape
    R, C = rows - 1, cols - 1
    n_pts = rows * cols
    lat = np.arange(n_pts, dtype=np.int64).reshape(rows, cols)
    z = z_mm.astype(np.float32)

    # ---- flatness pyramid (aligned power-of-two blocks) ----
    cur_max = np.maximum.reduce([z[:-1, :-1], z[:-1, 1:], z[1:, :-1], z[1:, 1:]])
    cur_min = np.minimum.reduce([z[:-1, :-1], z[:-1, 1:], z[1:, :-1], z[1:, 1:]])
    flats = [(cur_max - cur_min) <= FLAT_TOL_MM]
    max_level = int(np.log2(MAX_MERGE_CELLS))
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
        flats.append((cur_max - cur_min) <= FLAT_TOL_MM)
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


def mount_circles(footprint, diameter_mm):
    """Circles (projected metres) of the given diameter around every mounting point that touches `footprint`."""
    if not MOUNT_POINTS or diameter_mm <= 0:
        return []
    r = diameter_mm / 2.0 * MM_TO_M
    out = []
    for p in MOUNT_POINTS:
        c = p.buffer(r, quad_segs=32)
        if footprint.intersects(c):
            out.append(c)
    return out


def to_local_mm(g_m, minx, miny):
    """Projected metres -> tile-local mm (origin at the tile's lower-left bound)."""
    return shp_scale(translate(g_m, xoff=-minx, yoff=-miny),
                     xfact=1000.0 / SCALE, yfact=1000.0 / SCALE, origin=(0, 0))


def extrude_any_poly(geom_m, minx, miny, height, z_offset):
    return extrude_local_mm(to_local_mm(geom_m, minx, miny), height, z_offset)


def extrude_local_mm(geom_mm, height, z_offset):
    if isinstance(geom_mm, Polygon):
        polys = [geom_mm]
    elif isinstance(geom_mm, (MultiPolygon, GeometryCollection)):
        polys = [g for g in geom_mm.geoms if isinstance(g, Polygon) and not g.is_empty and g.area > 1e-4]
    else:
        return None

    meshes = []
    for p in polys:
        m = trimesh.creation.extrude_polygon(p, height=height)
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


def pick_id_field():
    cols = [c for c in grid.columns if c != grid.geometry.name]
    if TILE_ID_FIELD:
        if TILE_ID_FIELD not in cols:
            raise ValueError(f"TILE_ID_FIELD {TILE_ID_FIELD!r} not found; grid columns are {cols}")
        return TILE_ID_FIELD
    lower = {str(c).lower(): c for c in cols}
    for cand in ("tile_id", "tileid", "tile_no", "tile", "grid_id", "id", "fid"):
        if cand in lower:
            return lower[cand]
    return None


def tile_label(idx):
    if ID_FIELD is None:
        return str(idx + 1)
    v = grid.at[idx, ID_FIELD]
    if pd.isna(v):
        return str(idx + 1)
    if isinstance(v, (float, np.floating)) and float(v).is_integer():
        v = int(v)
    return str(v)


def _safe_name(label):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", label).strip("._") or "x"


def _tile_tags():
    """File stem per tile from its ID (numeric IDs zero-padded to 2 digits); duplicates get the row number appended."""
    tags, seen = {}, {}
    for i in grid.index:
        lab = tile_label(i)
        base = "tile_" + (f"{int(lab):02d}" if lab.isdigit() else _safe_name(lab))
        tags[i] = base
        seen.setdefault(base, []).append(i)
    for base, ids in seen.items():
        if len(ids) > 1:
            warn(f"tile ID {base[5:]!r} is used by {len(ids)} tiles; appending the row number to their file names")
            for i in ids:
                tags[i] = f"{base}_r{i + 1}"
    return tags


_MARK_FONT = FontProperties(family="DejaVu Sans", weight="bold")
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


def north_arrow_mm(f, rot):
    """Block arrow pointing at map north (+Y of the pre-rotation frame) as seen in the final frame; centred on the origin."""
    L, W = ARROW_LENGTH_MM * f, ARROW_WIDTH_MM * f
    sw, hl = 0.4 * W, 0.5 * L
    pts = [(-sw / 2, -L / 2), (sw / 2, -L / 2), (sw / 2, L / 2 - hl), (W / 2, L / 2 - hl),
           (0.0, L / 2), (-W / 2, L / 2 - hl), (-sw / 2, L / 2 - hl)]
    g = shp_rotate(Polygon(pts), rot, origin=(0, 0), use_radians=True)
    x0, y0, x1, y1 = g.bounds
    return translate(g, xoff=-(x0 + x1) / 2, yoff=-(y0 + y1) / 2)


def find_mark_spot(zone, w, h, ref):
    """Centre of the axis-aligned w x h box that fits inside `zone`, nearest to `ref`; None if none fits."""
    if zone.is_empty:
        return None
    x0, y0, x1, y1 = zone.bounds
    xs = np.arange(x0 + w / 2, x1 - w / 2 + 1e-9, MARK_SEARCH_STEP_MM)
    ys = np.arange(y0 + h / 2, y1 - h / 2 + 1e-9, MARK_SEARCH_STEP_MM)
    if xs.size == 0 or ys.size == 0:
        return None
    X, Y = (a.ravel() for a in np.meshgrid(xs, ys))
    ok = shapely.contains(zone, shapely.box(X - w / 2, Y - h / 2, X + w / 2, Y + h / 2))
    if not ok.any():
        return None
    X, Y = X[ok], Y[ok]
    k = int(np.argmin(np.hypot(X - ref[0], Y - ref[1])))
    return float(X[k]), float(Y[k])


def place_mark(make, zone, ref):
    """Largest size in MARK_SCALES whose bounding box fits in `zone`; returns the placed polygon or None."""
    for f in MARK_SCALES:
        g = make(f)
        if g.is_empty:
            return None
        x0, y0, x1, y1 = g.bounds
        spot = find_mark_spot(zone, x1 - x0, y1 - y0, ref)
        if spot is not None:
            return translate(g, xoff=spot[0], yoff=spot[1])
    return None


def build_marks(idx, footprint, footprint_mm, rot, shift, minx, miny, label):
    """(cutter, inlay, note), tile-local mm, pre-rotation frame. The cutter recesses the tile ID and north arrow;
    the inlay is the matching separate mesh that fills the recess flush (printed in the MARK_FILAMENT part colour)."""
    solid = footprint
    zone_m = polys_only(solid.buffer(-MARK_EDGE_MARGIN_MM * MM_TO_M, join_style=1))
    pockets = DOVETAIL_POCKETS.get(idx, [])
    if pockets:
        zone_m = polys_only(zone_m.difference(
            shapely.union_all(pockets).buffer(MARK_EDGE_MARGIN_MM * MM_TO_M, join_style=2)))
    holes = mount_circles(footprint, MOUNT_HOLE_DIAMETER_MM)
    if holes:
        zone_m = polys_only(zone_m.difference(shapely.union_all(holes).buffer(MARK_EDGE_MARGIN_MM * MM_TO_M, join_style=1)))
    zone = polys_only(to_final(to_local_mm(zone_m, minx, miny), rot, shift))   # work in the final frame
    if zone.is_empty:
        return None, None, " [no solid back area for ID/arrow]"
    shapely.prepare(zone)
    c = to_final(footprint_mm, rot, shift).centroid
    ref = (c.x, c.y)
    text = place_mark(lambda f: id_text_mm(label, ID_TEXT_HEIGHT_MM * f), zone, ref)
    arrow_zone = polys_only(zone.difference(text.envelope.buffer(MARK_GAP_MM))) if text is not None else zone
    if not arrow_zone.is_empty:
        shapely.prepare(arrow_zone)
    arrow = place_mark(lambda f: north_arrow_mm(f, rot), arrow_zone, ref)
    missing = [n for n, g in (("ID", text), ("arrow", arrow)) if g is None]
    note = f" [no room for {' + '.join(missing)} on back]" if missing else ""
    placed = [g for g in (text, arrow) if g is not None]
    if not placed:
        return None, None, note
    marks_local = from_final(shapely.union_all(placed), rot, shift)
    cut = extrude_local_mm(marks_local, MARK_DEPTH_MM + 1.0, -1.0)      # recess (overshoots the back face)
    inlay = extrude_local_mm(marks_local, MARK_DEPTH_MM, 0.0)            # exact fill: z = 0 .. MARK_DEPTH_MM
    return cut, inlay, note


def template_marks_mm(area_mm, rot, label):
    """Tile ID + north arrow as a through-cut for a template, in the template's rotated frame (same sizes as the tile's back marks; the ID is NOT mirrored, so it reads from the top). `area_mm` already has pockets and holes removed, so shrinking it by MARK_EDGE_MARGIN_MM also keeps
    the marks that far from them. Returns (polygon or None, note)."""
    zone = polys_only(area_mm.buffer(-MARK_EDGE_MARGIN_MM, join_style=1))
    if zone.is_empty:
        return None, " [no room for ID/arrow]"
    shapely.prepare(zone)
    c = area_mm.centroid
    ref = (c.x, c.y)
    text = place_mark(lambda f: id_text_mm(label, ID_TEXT_HEIGHT_MM * f, mirror=False), zone, ref)
    arrow_zone = polys_only(zone.difference(text.envelope.buffer(MARK_GAP_MM))) if text is not None else zone
    if not arrow_zone.is_empty:
        shapely.prepare(arrow_zone)
    arrow = place_mark(lambda f: north_arrow_mm(f, rot), arrow_zone, ref)
    missing = [n for n, g in (("ID", text), ("arrow", arrow)) if g is None]
    note = f" [no room for {' + '.join(missing)}]" if missing else ""
    placed = [g for g in (text, arrow) if g is not None]
    return (shapely.union_all(placed) if placed else None), note


def _to_manifold(verts, faces):
    return m3d.Manifold(m3d.Mesh(vert_properties=np.ascontiguousarray(verts, dtype=np.float32),
                                 tri_verts=np.ascontiguousarray(faces, dtype=np.uint32)))


def boolean_chain(verts, faces, prism, cutters, pre_cuts=(), flat_fill=None):
    """((terrain ∩ prism) − pre_cuts + flat_fill) − (all cutters), converting to/from manifold only once.
    pre_cuts: the coast band (cut down to sea level), which gives an exact vertical wall on the land-mask coast; flat_fill (may be None):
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


def read_dem_lattice(src, minx, miny, maxx, maxy):
    """Read the DEM on a lattice aligned to the DEM's own pixel grid (identical for every tile,
    so neighbouring tiles match at shared edges) and block-average STEP x STEP pixels."""
    t = src.transform
    if t.b or t.d or t.e > 0:
        raise ValueError("DEM must be north-up")
    ox, oy = t.c, t.f
    rx, ry = abs(t.a), abs(t.e)
    pad_px = (2 + LAND_FILL_RINGS + FLAT_BAND_RINGS) * STEP     # every fill/extrapolation sees the same cells in neighbouring tiles
    c0 = int(np.floor((minx - ox) / rx)) - pad_px
    c1 = int(np.ceil((maxx - ox) / rx)) + pad_px
    r0 = int(np.floor((oy - maxy) / ry)) - pad_px
    r1 = int(np.ceil((oy - miny) / ry)) + pad_px
    c0, r0 = (c0 // STEP) * STEP, (r0 // STEP) * STEP
    c1, r1 = -(-c1 // STEP) * STEP, -(-r1 // STEP) * STEP

    z = src.read(1, window=Window(c0, r0, c1 - c0, r1 - r0), boundless=True,
                 fill_value=NODATA).astype(np.float32)
    valid = (z != NODATA) & np.isfinite(z)
    if src.nodata is not None and np.isfinite(src.nodata):
        valid &= (z != np.float32(src.nodata))

    nr, nc = z.shape[0] // STEP, z.shape[1] // STEP
    zb = np.where(valid, z, 0.0).reshape(nr, STEP, nc, STEP)
    vb = valid.reshape(nr, STEP, nc, STEP)
    cnt = vb.sum(axis=(1, 3))
    z_avg = (zb.sum(axis=(1, 3)) / np.maximum(cnt, 1)).astype(np.float32)   # no-data blocks -> 0
    # the same average over LAND pixels only (valid and above sea level): used inside the land mask, so a block that straddles the
    # DEM's own edge (no-data or 0 m pixels just inside the mask, e.g. along the Canadian border) is not dragged down towards 0 m
    pos = valid & (z > SEA_THRESHOLD_M)
    pb = pos.reshape(nr, STEP, nc, STEP)
    cnt_pos = pb.sum(axis=(1, 3))
    z_land = (np.where(pos, z, 0.0).reshape(nr, STEP, nc, STEP).sum(axis=(1, 3)) / np.maximum(cnt_pos, 1)).astype(np.float32)
    xs_m = ox + (c0 + STEP * (np.arange(nc) + 0.5)) * rx
    ys_m = oy - (r0 + STEP * (np.arange(nr) + 0.5)) * ry
    return z_avg, bool(cnt.any()), xs_m, ys_m, z_land, cnt_pos > 0


# ---------------------------------------------------------------- single mesh + writers
# A tile is ONE closed mesh. There is no sea/land split: the sea surface is exactly flat at BASE_MM (z_avg is clamped to 0), so sea
# level is a layer boundary, and colour comes only from painting (see paint_tile):
#   - everything unpainted prints in the object's default filament, BAMBU_SEA_FILAMENT (flat ocean, bullnose, back, lower walls)
#   - every face above sea level is painted LAND_BASE_FILAMENT (stone), then vegetation, forest, water and ice on top
SEA_Z = BASE_MM
SEA_EPS = 1e-4


def has_land(V):
    """True if the mesh rises above sea level anywhere (a tile that is all ocean gets no layer ranges and no top-surface modifier)."""
    return float(np.asarray(V)[:, 2].max()) > SEA_Z + SEA_EPS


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
BELOW_SEA_LAYER_PROFILE = [(0.0, OCEAN_LAYER_MM), (BASE_MM, OCEAN_LAYER_MM)]


def layer_profile_pairs(height):
    """Layer-height profile [(z, h), ...] for an object `height` mm tall (bottom at z = 0).
    Bambu discards a profile whose last z is not the object's height (1e-3 tolerance), so the last pair is exactly that."""
    height = float(height)
    pts = [(z, h) for z, h in BELOW_SEA_LAYER_PROFILE if z < min(height, SEA_Z) - 1e-6]
    if height > SEA_Z + 1e-6:
        pts += [(SEA_Z, BELOW_SEA_LAYER_PROFILE[-1][1]),        # sharp step: ocean layers up to sea level ...
                (SEA_Z, LAYER_HEIGHT_ABOVE_SEA_MM),             # ... then the fine land layers
                (height, LAYER_HEIGHT_ABOVE_SEA_MM)]
    else:                                   # object ends below sea level: cut the example profile off at the top
        h_top = BELOW_SEA_LAYER_PROFILE[-1][1]
        for (z1, h1), (z2, h2) in zip(BELOW_SEA_LAYER_PROFILE, BELOW_SEA_LAYER_PROFILE[1:]):
            if z1 <= height <= z2:
                h_top = h1 + (h2 - h1) * (height - z1) / (z2 - z1)
                break
        pts.append((height, h_top))
    return pts


def layer_profile_text(profiles):
    """profiles = [height_mm of object 1, of object 2, ...] (object index = order of the model objects, 1-based)
    -> text of Metadata/layer_heights_profile.txt."""
    lines = []
    for i, height in enumerate(profiles, start=1):
        flat = ";".join(f"{v:.6f}" for z, h in layer_profile_pairs(height) for v in (z, h))
        lines.append(f"object_id={i}|{flat}")
    return "\n".join(lines) + "\n"


def read_template_app_version(template=None):
    """The Application string (e.g. 'BambuStudio-02.09.01.70') from the template's 3D/3dmodel.model, or None."""
    import zipfile
    template = template or BAMBU_TEMPLATE_3MF
    if not (template and os.path.exists(template)):
        return None
    try:
        with zipfile.ZipFile(template) as tz:
            head = tz.read("3D/3dmodel.model")[:4000].decode("utf-8", "ignore")
        m = re.search(r'<metadata name="Application">([^<]+)</metadata>', head)
        return m.group(1).strip() if m else None
    except Exception:
        return None


def _bambu_model_header(app_version=None):
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
            'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021">\n'
            f'<metadata name="Application">{app_version or BAMBU_APP_VERSION}</metadata>\n'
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


def _tile_extruder():
    """Object (default) filament of a tile: the sea. Everything above sea level is painted."""
    return BAMBU_SEA_FILAMENT


def _modifier_box(V):
    """Box covering the tile footprint from SEA_Z + MODIFIER_ABOVE_SEA_MM up past the highest terrain -> (verts, faces).
    It sets only the land's top surface pattern and wall order; the land colour is painted (paint_tile)."""
    lo, hi = np.asarray(V).min(axis=0), np.asarray(V).max(axis=0)
    x0, y0 = lo[0] - MODIFIER_PAD_MM, lo[1] - MODIFIER_PAD_MM
    x1, y1 = hi[0] + MODIFIER_PAD_MM, hi[1] + MODIFIER_PAD_MM
    z0, z1 = SEA_Z + MODIFIER_ABOVE_SEA_MM, max(hi[2], SEA_Z) + 1.0
    Vb = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0), (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    Fb = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
          (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    return Vb, Fb


def _triangle_lines(Fl, ml=None, a=0, b=None):
    """<triangle> elements for Fl[a:b] (list of (v1, v2, v3)); ml = per-triangle paint_color string ('' = unpainted) or None."""
    b = len(Fl) if b is None else b
    if ml is None:
        return "\n".join(f'<triangle v1="{p}" v2="{q}" v3="{r}"/>' for p, q, r in Fl[a:b])
    out = []
    for (p, q, r), m in zip(Fl[a:b], ml[a:b]):
        if m:
            out.append(f'<triangle v1="{p}" v2="{q}" v3="{r}" paint_color="{m}"/>')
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


def _bambu_multipart_cfg(oid, name, ext, tile_id=1, mod_id=None, inlay_id=None):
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
                f'   <metadata key="extruder" value="{MARK_FILAMENT}"/>\n'
                f'  </part>\n')
    if mod_id:
        out += (f'  <part id="{mod_id}" subtype="modifier_part">\n'
                f'   <metadata key="name" value="land_top_surface"/>\n'
                f'   <metadata key="matrix" value="{ident}"/>\n'
                f'   <metadata key="top_surface_pattern" value="{LAND_TOP_PATTERN}"/>\n'
                + (f'   <metadata key="wall_sequence" value="{LAND_WALL_SEQUENCE}"/>\n' if LAND_WALL_SEQUENCE else "") +
                f'  </part>\n')
    return out + ' </object>'


# ---------------------------------------------------------------- Bambu projects (tiles: one plate each; keys; templates)
def read_tile_3mf(path):
    """Read back a tile 3MF (write_tile_project) -> (V float64, F int32, flag, paint (paint_color strings) or None). flag marks it as a tile (keys/templates pass None):
    (V, F) of the marks inlay if the tile has one, else True. The modifier box is regenerated, not read."""
    import zipfile
    with zipfile.ZipFile(path) as z:
        text = z.read("3D/3dmodel.model").decode("utf-8")
    parts = text.split("</object>")

    def mesh(t):
        tris = re.findall(r'<triangle v1="(\d+)" v2="(\d+)" v3="(\d+)"(?: paint_color="([^"]*)")?/>', t)
        return (np.array(re.findall(r'<vertex x="([^"]+)" y="([^"]+)" z="([^"]+)"/>', t), dtype=np.float64),
                np.array([q[:3] for q in tris], dtype=np.int32),
                np.array([q[3] for q in tris], dtype=object))
    V, T, mask = mesh(parts[0])                              # first object = the tile mesh (mask = paint_color string per triangle)
    flag = True
    if len(parts) > 1 and '<mesh>' in parts[1] and 'type="model"' in parts[1]:    # second normal mesh = the marks inlay
        flag = mesh(parts[1])[:2]
    return V, T, flag, (mask if any(mask) else None)


def read_tile_angle(path):
    """Turn (rad, CCW) the tile got on its plate, read from the build item transform of its 3MF; None if there is no such file.
    The build section is at the very end of the model, so only the tail of the (large) model part is kept while reading."""
    import zipfile
    if OUTPUT_FORMAT != "3mf" or not os.path.exists(path):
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


def write_tile_project(path, name, V, F, inlay=None, paint=None):
    """One tile as a complete, ready-to-print Bambu project with ONE plate: the template's settings, the plate's filament-to-nozzle
    map, the variable layer height, the tile turned/centred inside the dual-nozzle zone and the prime tower moved clear of it
    (sliding the tile if needed) -- exactly what the old combined project did per plate.
    inlay = (V, F) of the marks inlay or None; paint = paint_color string per triangle of F or None."""
    bed_w, bed_d = template_bed_size(parse_template_settings(read_template_raw()), BED_W_MM, BED_D_MM)
    flag = inlay if inlay is not None else True
    plate = dict(name=name, items=[dict(name=name, load=lambda: (V, F, flag, paint))])
    write_bambu_project(path, [plate], bed_w, bed_d, bar_label=None)


def write_keys_project(path, groups):
    """Every dovetail key on as many plates as needed (centred, near-square blocks), with the template's settings."""
    bed_w, bed_d = template_bed_size(parse_template_settings(read_template_raw()), BED_W_MM, BED_D_MM)
    key_plates = layout_key_plates(groups, bed_w, bed_d, PLATE_MARGIN_MM, KEYS_SPACING_MM)
    plates = [dict(name="dovetail_keys" if len(key_plates) == 1 else f"dovetail_keys_{i + 1}", items=items)
              for i, items in enumerate(key_plates)]
    tmp = path + ".part"
    write_bambu_project(tmp, plates, bed_w, bed_d, bar_label=None)
    os.replace(tmp, path)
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


def read_template_raw(template=None):
    """Raw bytes of Metadata/project_settings.config from BAMBU_TEMPLATE_3MF; None if there is no usable template."""
    import zipfile
    template = template or BAMBU_TEMPLATE_3MF
    if not (template and os.path.exists(template)):
        return None
    try:
        with zipfile.ZipFile(template) as tz:
            return tz.read("Metadata/project_settings.config")
    except Exception as e:
        warn(f"could not read project_settings.config from {os.path.basename(template)} ({e!r})")
        return None


def parse_template_settings(raw):
    """The settings as a dict, or {} if they can't be parsed. The raw bytes are still copied into the project either way,
    so a parse problem only means the script can't read values from the template (defaults are used)."""
    import json
    if raw is None:
        return {}
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except Exception as e:
        warn(f"could not parse the template's project settings ({e!r}); copying them unchanged, "
             f"prime tower / bed size / layer limits fall back to the script's values")
        return {}


def read_template_plate_meta(template=None):
    """The filament-to-nozzle metadata Studio keeps on each plate (filament_map_mode, filament_maps, filament_volume_maps),
    taken from the first plate of the template's model_settings.config -> [(key, value)] ([] if absent)."""
    import zipfile
    template = template or BAMBU_TEMPLATE_3MF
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


def _tpl_values(cfg, key):
    """All numeric values of a template setting (per-extruder settings are lists); [] if missing or non-numeric."""
    v = cfg.get(key)
    out = []
    for x in (v if isinstance(v, list) else [v]):
        try:
            out.append(float(x))
        except (TypeError, ValueError):
            pass
    return out


def template_bed_size(cfg, default_w, default_d):
    """Bed size from the template's printable_area (e.g. ["0x0","350x0","350x320","0x320"]); falls back to the defaults."""
    try:
        pts = [tuple(float(c) for c in str(q).lower().split("x")) for q in cfg["printable_area"]]
        return (max(x for x, _ in pts) - min(x for x, _ in pts), max(y for _, y in pts) - min(y for _, y in pts))
    except Exception:
        return default_w, default_d


def _rot_cs(ang):
    """cos/sin of a Z rotation, snapped so 0/90/45 deg give clean numbers (and never -0.0)."""
    return round(float(np.cos(ang)), 9) + 0.0, round(float(np.sin(ang)), 9) + 0.0


def _rot_bounds(xy, ang):
    """(min_x, min_y, max_x, max_y) of the points xy after a CCW rotation by ang (rad) about the origin."""
    c, s = _rot_cs(ang)
    rx, ry = c * xy[:, 0] - s * xy[:, 1], s * xy[:, 0] + c * xy[:, 1]
    return float(rx.min()), float(ry.min()), float(rx.max()), float(ry.max())


ROTATE_STEP_DEG = 0.5      # plate fitting: coarse angle search step (deg) ...
ROTATE_FINE_DEG = 0.02     # ... then refined to this step around the best coarse angle
ROTATE_MARGIN_TOL_MM = 0.1 # smallest margins within this of each other count as equal; the most even margins then win


def _margins(hull_xy, angs, zw, zd):
    """Per angle (rad, CCW): (x margin per side, y margin per side) of the rotated hull centred in a zw x zd zone."""
    c, s = np.cos(angs)[:, None], np.sin(angs)[:, None]
    x, y = hull_xy[None, :, 0], hull_xy[None, :, 1]
    rx, ry = c * x - s * y, s * x + c * y
    return (zw - (rx.max(axis=1) - rx.min(axis=1))) / 2.0, (zd - (ry.max(axis=1) - ry.min(axis=1))) / 2.0


def _best_of(hull_xy, angs, zw, zd):
    """Index of the angle with the largest smallest margin; among those (within ROTATE_MARGIN_TOL_MM), the most even
    left/right vs front/back margins. Returns (index, x margins, y margins)."""
    mx, my = _margins(hull_xy, angs, zw, zd)
    mn = np.minimum(mx, my)
    near = mn >= mn.max() - ROTATE_MARGIN_TOL_MM
    k = int(np.argmin(np.where(near, np.abs(mx - my), np.inf)))
    return k, mx, my


def best_plate_angle(hull_xy, zw, zd, balance=True, min_gain=0.0):
    """Turn (rad, CCW, in (-90, 90] deg) for an item whose footprint hull is hull_xy, centred in a zw x zd zone.
    balance=True: any angle; the one that leaves the largest smallest margin, then the most even margins on all four sides.
    An angle other than 0/90 deg is used only if it beats the better of 0/90 deg by at least min_gain mm on the smallest margin.
    balance=False: 0 if the item fits as is, otherwise the angle with the most room.
    Returns (ang, x margin, y margin, fits)."""
    hull_xy = np.asarray(hull_xy, dtype=np.float64)
    hull_xy = hull_xy - hull_xy.mean(axis=0)
    axis = np.array([0.0, np.pi / 2])
    ka, mxa, mya = _best_of(hull_xy, axis, zw, zd)
    if not balance and min(mxa[0], mya[0]) >= -1e-6:
        return 0.0, float(mxa[0]), float(mya[0]), True
    coarse = np.radians(np.arange(0.0, 180.0, ROTATE_STEP_DEG))
    kc, _, _ = _best_of(hull_xy, coarse, zw, zd)
    fine = coarse[kc] + np.radians(np.arange(-ROTATE_STEP_DEG, ROTATE_STEP_DEG + 1e-9, ROTATE_FINE_DEG))
    kf, mxf, myf = _best_of(hull_xy, fine, zw, zd)
    ang, mx, my = float(fine[kf]), float(mxf[kf]), float(myf[kf])
    a_mn = min(mxa[ka], mya[ka])
    if min(mx, my) - a_mn < max(min_gain, 0.05):                            # 0/90 deg is (nearly) as good: keep the square turn
        ang, mx, my = float(axis[ka]), float(mxa[ka]), float(mya[ka])
    ang = (ang + np.pi / 2) % np.pi - np.pi / 2                              # same footprint every 180 deg: smallest turn
    if abs(ang + np.pi / 2) < 1e-9:
        ang = np.pi / 2
    return ang, mx, my, min(mx, my) >= -1e-6


def _item_tf(r, ox, oy, dx, dy):
    """3MF transform string for a placed item (record r), plus an extra sideways shift (dx, dy) within its plate.
    r["ang"] = rotation about Z (rad, CCW); r["mn"] = lower-left corner of the rotated footprint (before translation)."""
    px, py, lo = r["px"] + dx, r["py"] + dy, r["lo"]
    c, s = _rot_cs(r["ang"])
    mnx, mny = r["mn"]
    return (f"{c:.6f} {s:.6f} 0 {-s + 0.0:.6f} {c:.6f} 0 0 0 1 "
            f"{ox + px - mnx:.4f} {oy + py - mny:.4f} {-lo[2]:.4f}")


def find_prime_tower_spot(footprints, bed_w, bed_d, label, w, d, clearance, quiet=False, movable=()):
    """Lower-left corner (plate-local mm) of a w x d prime-tower box (clearance = brim + gap) inside the dual-nozzle zone that stays clear of every
    footprint polygon, as near as possible to PRIME_TOWER_CORNER. footprints[k] with k in `movable` (the tiles) may be slid sideways, staying
    inside the dual-nozzle zone, if that is the only way to clear the tower; the smallest such shift is used.
    Returns (x, y, dx, dy): tower corner and the shift to apply to the movable footprints. If nothing is clear, returns the spot
    farthest from the footprints with no shift."""
    zx0 = (bed_w - DUAL_W_MM) / 2.0 + PLATE_MARGIN_MM
    zx1 = (bed_w + DUAL_W_MM) / 2.0 - PLATE_MARGIN_MM
    zy0, zy1 = PLATE_MARGIN_MM, DUAL_D_MM - PLATE_MARGIN_MM
    xs = np.arange(zx0, zx1 - w + 1e-6, 2.5)
    ys = np.arange(zy0, zy1 - d + 1e-6, 2.5)
    if len(xs) == 0 or len(ys) == 0:
        return zx0, zy0, 0.0, 0.0
    X, Y = np.meshgrid(xs, ys)
    boxes = shapely.box(X, Y, X + w, Y + d)
    mov = [f for k, f in enumerate(footprints) if k in movable]
    fix = [f for k, f in enumerate(footprints) if k not in movable]
    obs_mov = shapely.union_all(mov).buffer(clearance) if mov else Polygon()
    obs_fix = shapely.union_all(fix).buffer(clearance) if fix else Polygon()
    shapely.prepare(obs_mov)
    shapely.prepare(obs_fix)
    right, rear = "right" in PRIME_TOWER_CORNER, "rear" in PRIME_TOWER_CORNER
    cx, cy = (zx1 if right else zx0), (zy1 if rear else zy0)
    dist = np.hypot((X + (w if right else 0.0)) - cx, (Y + (d if rear else 0.0)) - cy)

    # candidate tile shifts: none first, then growing in length; limited so the tile stays inside the dual-nozzle zone
    shifts = [(0.0, 0.0)]
    if TILE_SHIFT_FOR_TOWER and mov:
        bx0, by0, bx1, by1 = shapely.total_bounds(shapely.union_all(mov))
        lim_x0, lim_x1 = (bed_w - DUAL_W_MM) / 2.0 - bx0, (bed_w + DUAL_W_MM) / 2.0 - bx1     # allowed dx range (<= 0 .. >= 0)
        lim_y0, lim_y1 = (bed_d - DUAL_D_MM) / 2.0 - by0, (bed_d + DUAL_D_MM) / 2.0 - by1
        st = TILE_SHIFT_STEP_MM
        dxv = sorted({round(v, 6) for v in list(np.arange(0.0, lim_x1 + 1e-9, st)) + list(-np.arange(0.0, -lim_x0 + 1e-9, st))})
        dyv = sorted({round(v, 6) for v in list(np.arange(0.0, lim_y1 + 1e-9, st)) + list(-np.arange(0.0, -lim_y0 + 1e-9, st))})
        cand = [(dx, dy) for dx in dxv for dy in dyv if (dx, dy) != (0.0, 0.0)]
        cand.sort(key=lambda t: (np.hypot(*t), abs(t[0]) + abs(t[1])))
        shifts += cand
    for dx, dy in shifts:
        hit = shapely.intersects(boxes, obs_fix)
        if mov:
            hit |= shapely.intersects(shapely.box(X - dx, Y - dy, X - dx + w, Y - dy + d), obs_mov)   # tile moved by +s == tower moved by -s
        clear = ~hit
        if clear.any():
            k = np.argmin(np.where(clear, dist, np.inf))
            if (dx, dy) != (0.0, 0.0) and not quiet:
                detail(f"  {label}: tile shifted {dx:+.1f}, {dy:+.1f} mm to make room for the prime tower")
            return float(X.flat[k]), float(Y.flat[k]), float(dx), float(dy)
    if not quiet:
        warn(f"no clear spot for the prime tower on plate {label}; using the spot farthest from the tile")
    obstacle = shapely.union_all(footprints) if footprints else Polygon()
    k = np.argmax(shapely.distance(boxes, obstacle))
    return float(X.flat[k]), float(Y.flat[k]), 0.0, 0.0


def write_bambu_project(path, plates, bed_w, bed_d, template=None, profile=True, tower=True, bar_label="Writing plates"):
    """plates = [dict(name, items=[dict(name, load()->(V, F, is_tile|None), place=(x, y)|None)])]. is_tile True = a tile (dual-nozzle zone, layer ranges, modifier).
    Streams one multi-plate Bambu-style 3MF; each item is its own object on its own plate (place None = centred).
    template = project 3MF to take the settings from (None = BAMBU_TEMPLATE_3MF); profile = write the variable layer height
    profile; tower = autoplace the prime tower. The mounting templates pass profile=False, tower=False.
    bar_label None = no progress bar (single-tile projects, written inside the tile workers)."""
    import zipfile
    from xml.sax.saxutils import quoteattr
    n = len(plates)
    builds, objs_cfg, plates_cfg = [], [], []
    tpl_raw = read_template_raw(template)                     # global settings (prime tower, printer, filaments, ...) come from the template
    tpl = parse_template_settings(tpl_raw)
    plate_meta = read_template_plate_meta(template)
    tower_on = tower and PRIME_TOWER_AUTOPLACE and bool(tpl) and str(tpl.get("enable_prime_tower", "1")).lower() not in ("0", "false")
    tower_w = (_tpl_values(tpl, "prime_tower_width") or [35.0])[0]
    tower_brim = max((_tpl_values(tpl, "prime_tower_brim_width") or [3.0])[0], 3.0)   # template uses -1 for "auto" brim; assume >= 3 mm
    if tower and PRIME_TOWER_AUTOPLACE and tpl and not tower_on:
        detail("  prime tower is disabled in the template: positions left as in the template")
    if profile and VARIABLE_LAYER_HEIGHT and tpl:      # the layer profile must stay inside the template's layer-height limits
        lo_ok, hi_need = LAYER_HEIGHT_ABOVE_SEA_MM, max(h for _, h in BELOW_SEA_LAYER_PROFILE)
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
    ct, rels = _bambu_ct_rels()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", rels)
        with z.open("3D/3dmodel.model", "w", force_zip64=True) as f:
            def w(txt):
                f.write(txt.encode("utf-8"))
            w(_bambu_model_header(read_template_app_version(template)))   # same Studio version as the template, so Studio doesn't treat it as an older file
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
                    w(f'<object id="{oid}" type="model"><mesh>\n<vertices>\n')
                    for a in range(0, len(V), CH):
                        w("\n".join(f'<vertex x="{x:.6f}" y="{y:.6f}" z="{zz:.6f}"/>' for x, y, zz in V[a:a + CH].tolist()) + "\n")
                    w("</vertices>\n<triangles>\n")
                    Fl = F.tolist()
                    ml = list(paint) if paint is not None else None
                    if ml is not None:
                        used_paint.update(PAINT_SLOTS)
                    for a in range(0, len(Fl), CH):
                        w(_triangle_lines(Fl, ml, a, a + CH) + "\n")
                    w("</triangles>\n</mesh></object>\n")
                    with_mod = LAND_MODIFIER_ENABLED and tile_obj and has_land(V)
                    inlay_id = mod_id = None
                    if inlay is not None:             # marks inlay: its own part with its own filament
                        oid += 1
                        inlay_id = oid
                        w(_mesh_object_xml(inlay_id, *inlay))
                    if with_mod:                      # modifier part
                        oid += 1
                        mod_id = oid
                        Vb, Fb = _modifier_box(V)
                        w(_mesh_object_xml(mod_id, Vb, Fb, otype="other"))
                    multi = with_mod or inlay is not None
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
                    zw, zd = (DUAL_W_MM, DUAL_D_MM) if tile_obj else (bed_w, bed_d)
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
                        ang, mx, my, fits = best_plate_angle(hull_xy, zw, zd, balance=ROTATE_FOR_BALANCE and is_tile,
                                                             min_gain=ROTATE_MIN_GAIN_MM)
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
                    px, py = it.get("place") or ((bed_w - ex) / 2.0, (bed_d - ey) / 2.0)
                    c_, s_ = _rot_cs(ang)
                    pts = np.column_stack([c_ * hull_xy[:, 0] - s_ * hull_xy[:, 1] + px - mnx,
                                           s_ * hull_xy[:, 0] + c_ * hull_xy[:, 1] + py - mny])
                    fp.append(shapely.convex_hull(shapely.multipoints(pts)))
                    placed_angles[it["name"]] = ang
                    recs.append(dict(bi=len(builds), oid=oid, ang=ang, mn=(mnx, mny), px=px, py=py, lo=lo, hi=hi, fi=len(fp) - 1, tile=is_tile))
                    tf = _item_tf(recs[-1], ox, oy, 0.0, 0.0)
                    builds.append(f'<item objectid="{oid}" printable="1" transform="{tf}"/>')
                    if multi:
                        objs_cfg.append(_bambu_multipart_cfg(oid, it["name"], _tile_extruder(), mesh_id, mod_id, inlay_id))
                    else:
                        ext = BAMBU_SEA_FILAMENT                  # keys / templates stay single colour
                        objs_cfg.append(f' <object id="{oid}">\n  <metadata key="name" value={quoteattr(it["name"])}/>\n'
                                        f'  <metadata key="extruder" value="{ext}"/>\n </object>')
                    inst.append(f'  <model_instance>\n   <metadata key="object_id" value="{oid}"/>\n'
                                f'   <metadata key="instance_id" value="0"/>\n'
                                f'   <metadata key="identify_id" value="{1000 + oid}"/>\n  </model_instance>')
                    del V, F, Fl, inlay
                if tower_on:
                    tx, ty, sdx, sdy = find_prime_tower_spot(fp, bed_w, bed_d, plate["name"], tower_w, max(PRIME_TOWER_DEPTH_MM, tower_w),
                                                             tower_brim + PRIME_TOWER_GAP_MM, quiet=not has_tile,
                                                             movable={r["fi"] for r in recs if r["tile"]})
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
        z.writestr("Metadata/model_settings.config",
                   '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n' + "\n".join(objs_cfg) + "\n" +
                   "\n".join(plates_cfg) + "\n</config>")
        if profile and VARIABLE_LAYER_HEIGHT and obj_heights:
            z.writestr("Metadata/layer_heights_profile.txt", layer_profile_text(obj_heights))
        if tpl_raw is not None:
            out = tpl_raw                                 # default: the template's settings byte for byte
            if used_paint and tpl:                        # colours come from the template; just check it has enough filament slots
                cols = tpl.get("filament_colour")
                need = max(used_paint | {BAMBU_SEA_FILAMENT})
                if not (isinstance(cols, list) and len(cols) >= need):
                    warn(f"painting uses filament slots up to {need}, but the template has "
                         f"{len(cols) if isinstance(cols, list) else 'no'} filaments. Add filaments in Studio and re-save the template "
                         f"(slot {BAMBU_SEA_FILAMENT} = sea, slots {sorted(used_paint)} = painted, slot {LAND_BASE_FILAMENT} = stone).")
            if tower_xy and tpl:                          # only the tower position changes; every other setting is kept
                import json
                tpl["wipe_tower_x"] = [f"{x:.2f}" for x, _ in tower_xy]      # one entry per plate
                tpl["wipe_tower_y"] = [f"{y:.2f}" for _, y in tower_xy]
                out = json.dumps(tpl, indent=4, ensure_ascii=False).encode("utf-8")
                detail(f"  prime tower ({tower_w:g} mm wide, brim {tower_brim:g} mm, from the template) placed clear of the tile on {len(tower_xy)} plates")
            z.writestr("Metadata/project_settings.config", out)
            detail(f"  project settings (printer, filaments, prime tower, ...) taken from {template or BAMBU_TEMPLATE_3MF}")
        else:
            warn("no template 3MF found, so Studio may load the objects without creating the plates")
    return placed_angles


def build_templates(ov, pockets):
    """Mounting templates (with the bow-tie pockets cut through): every tile's grid cell clipped to overhang_border, extruded straight up TEMPLATES_HEIGHT_MM
    (plain vertical walls, nothing cut). One plate per tile in TEMPLATES_3MF, settings from TEMPLATES_BAMBU_TEMPLATE_3MF.
    Always uses the overhang border; the tiles themselves never do."""
    if not TEMPLATES_3MF:
        return
    plates, skipped, no_marks, n_cut, n_holes, n_marks = [], [], [], 0, 0, 0
    for idx in progress_iter(grid.index, "Template shapes", name=lambda i: TILE_TAGS[i]):
        cell = grid.at[idx, "geometry"]
        if cell is None or cell.is_empty:
            continue
        area = polys_only(cell.intersection(ov))
        if area.is_empty:
            skipped.append(TILE_TAGS[idx])
            continue
        if TEMPLATES_DOVETAILS and pockets.get(idx):               # bow-tie pockets, cut all the way through
            area = polys_only(area.difference(shapely.union_all(pockets[idx])))
            if area.is_empty:
                skipped.append(TILE_TAGS[idx])
                continue
            n_cut += len(pockets[idx])
        holes = mount_circles(cell, TEMPLATES_MOUNT_HOLE_DIAMETER_MM)   # mounting holes, all the way through
        if holes:
            area = polys_only(area.difference(shapely.union_all(holes)))
            if area.is_empty:
                skipped.append(TILE_TAGS[idx])
                continue
            n_holes += len(holes)
        tile_poly = cell.intersection(OUTLINE_UNION)               # the tile's own footprint (bullnose skirt included) decides its orientation
        minx, miny, _, _ = (tile_poly if not tile_poly.is_empty else area).bounds
        foot_mm = to_local_mm(polys_only(tile_poly if not tile_poly.is_empty else area), minx, miny)
        rot, _ = min_mbr_frame(foot_mm)                            # same turn as the matching tile, so they line up
        area_mm = shp_rotate(to_local_mm(area, minx, miny), rot, origin=(0, 0), use_radians=True)
        if MARKS_ENABLED:                                          # tile ID + north arrow, cut straight through
            marks_mm, mnote = template_marks_mm(area_mm, rot, tile_label(idx))
            if marks_mm is not None:
                area_mm = polys_only(area_mm.difference(marks_mm))
                n_marks += 1
            if mnote:
                no_marks.append(TILE_TAGS[idx])
                detail(f"  {TILE_TAGS[idx]}_template:{mnote}")
            if area_mm.is_empty:
                skipped.append(TILE_TAGS[idx])
                continue

        def load(g=area_mm):
            m = extrude_local_mm(g, TEMPLATES_HEIGHT_MM, 0.0)
            lo = m.bounds[0]
            m.apply_translation([-lo[0], -lo[1], 0.0])
            return np.asarray(m.vertices, dtype=np.float64), np.asarray(m.faces, dtype=np.int32), None

        name = TILE_TAGS[idx] + "_template"
        tile_ang = read_tile_angle(os.path.join(OUTPUT_FOLDER, TILE_TAGS[idx] + ".3mf"))   # same turn as the tile got on its own plate
        plates.append(dict(name=name, items=[dict(name=name, load=load, force_ang=tile_ang)]))
    if skipped:
        detail("Templates: no overhang area in " + ", ".join(skipped) + " (no template made)")
    if no_marks:
        warn("templates without room for the full ID/arrow: " + ", ".join(no_marks))
    if not plates:
        info("Templates: nothing to package.")
        return
    tpl_path = TEMPLATES_BAMBU_TEMPLATE_3MF
    if tpl_path and not os.path.exists(tpl_path):
        warn(f"{tpl_path} not found; templates are written without project settings")
        tpl_path = None
    bed_w, bed_d = template_bed_size(parse_template_settings(read_template_raw(tpl_path)), BED_W_MM, BED_D_MM)
    n_tpl_keys = n_key_plates = 0
    tpl_key_groups = globals().get("TEMPLATE_KEY_GROUPS") or []
    if TEMPLATES_DOVETAILS and tpl_key_groups:        # extra plate(s) with the bow-tie keys, as thick as the templates
        key_plates = layout_key_plates(tpl_key_groups, bed_w, bed_d, PLATE_MARGIN_MM, KEYS_SPACING_MM)
        for i, items in enumerate(key_plates):
            plates.append(dict(name="template_keys" if len(key_plates) == 1 else f"template_keys_{i + 1}", items=items))
        n_key_plates, n_tpl_keys = len(key_plates), sum(c for _, _, c in tpl_key_groups)
    tmp = TEMPLATES_3MF + ".part"
    write_bambu_project(tmp, plates, bed_w, bed_d, template=tpl_path, profile=False, tower=False, bar_label="Templates")
    os.replace(tmp, TEMPLATES_3MF)
    if n_tpl_keys:
        detail(f"  {n_tpl_keys} template keys ({TEMPLATES_HEIGHT_MM:g} mm thick) on {n_key_plates} extra plate(s)")
    detail(f"  templates: {TEMPLATES_HEIGHT_MM:g} mm tall, {n_cut} bow-tie cut-outs, {n_holes} mounting holes, {n_marks} ID/arrow cut-outs (all through)")
    info(f"  -> {os.path.basename(TEMPLATES_3MF)}: {len(plates)} plates, {os.path.getsize(TEMPLATES_3MF) / 1e6:.1f} MB")


def export_tile(mesh, out_base, inlay=None, paint=None):
    """Write the tile in OUTPUT_FORMAT. The tile is one mesh; the marks inlay (if any) is a separate closed shell.
    3MF: a complete one-plate Bambu project (write_tile_project)."""
    if OUTPUT_FORMAT == "stl":
        tmp = out_base + ".stl.part"
        (trimesh.util.concatenate([mesh, inlay]) if inlay is not None else mesh).export(tmp, file_type="stl")
        os.replace(tmp, out_base + ".stl")
    else:
        tmp = out_base + ".3mf.part"
        write_tile_project(tmp, os.path.basename(out_base), np.asarray(mesh.vertices, dtype=np.float32),
                           np.asarray(mesh.faces, dtype=np.int32),
                           None if inlay is None else (np.asarray(inlay.vertices, dtype=np.float32),
                                                       np.asarray(inlay.faces, dtype=np.int32)),
                           paint=paint)
        os.replace(tmp, out_base + ".3mf")


def output_exists(out_base):
    return os.path.exists(out_base + (".3mf" if OUTPUT_FORMAT == "3mf" else ".stl"))


def paint_eligible(mesh):
    """bool array per face: upward-facing LAND triangles, the only ones lakes, rivers and glaciers may be painted on.
    Walls, the back, the bullnose and the flat sea are never painted with them."""
    if len(mesh.faces) == 0:
        return np.zeros(0, dtype=bool)
    ctr = mesh.triangles_center
    z_min = SEA_Z + max(COAST_STEP_MM * 0.5, 0.01)
    return (ctr[:, 2] > z_min) & (mesh.face_normals[:, 2] > 0.1)


def _boundary_dist_fn(poly):
    """f(x, y) -> unsigned distance (mm) from points to the outline of poly (same frame), via an STRtree of its segments."""
    segs = []
    for g in shapely.get_parts(poly.boundary):
        c = np.asarray(g.coords)[:, :2]
        if len(c) >= 2:
            segs.append(np.stack([c[:-1], c[1:]], axis=1))
    if not segs:
        return lambda x, y: np.full(np.shape(x), np.inf)
    S = np.concatenate(segs)
    S = S[np.any(S[:, 0] != S[:, 1], axis=1)]
    tree = shapely.STRtree(shapely.linestrings(S))

    def f(x, y):
        _, d = tree.query_nearest(shapely.points(x, y), return_distance=True, all_matches=False)
        return np.asarray(d, dtype=np.float64)
    return f


# ---------------------------------------------------------------- painting (polygon masks)
# First every face that crosses sea level is cut exactly at SEA_Z, and every face above sea level (walls and steep faces included) gets
# LAND_BASE_FILAMENT (stone) as its base colour. Paint layers are then polygons in the final tile frame: all vegetation, forest, surface
# water, glaciers (later wins), on upward-facing land only. Every vertex gets one signed-distance "field" per polygon (<= 0 inside). Triangles with an edge longer than PAINT_SPLIT_MIN_EDGE_MM
# (big flat blocks) are cut exactly along each field's zero contour (new vertices on the existing surface: the shape does not change, the
# mesh stays watertight); small terrain triangles are not cut. Then every triangle is painted as a TriangleSelector subdivision tree
# (paint_trees): where a polygon outline crosses it, it is split 4 ways (paint only, no new geometry) down to PAINT_LEAF_MM, and each leaf
# takes the colour of the topmost layer containing its centre. Land no layer covers keeps the stone base.
PAINT_SNAP_MM = 1e-3
STONE_MIN_ABOVE_SEA_MM = 0.01   # a face is stone if it lies at/above sea level and reaches more than this above it (the bullnose skirt sits
                                # only 0.001 mm above sea level and must stay sea-coloured; the first land layer is sliced 0.04 mm up)   # a contour cut closer than this to an existing vertex reuses that vertex (no near-duplicate vertices or sliver triangles)


def _upward_land(P, F, chunk=1000000):
    """bool per face: upward-facing land (the only faces painting can touch), same test as paint_eligible.
    Worked out `chunk` faces at a time, so a big tile never holds a full (faces x 3 x 3) array."""
    out = np.empty(len(F), dtype=bool)
    z_min = SEA_Z + max(COAST_STEP_MM * 0.5, 0.01)
    for a in range(0, len(F), chunk):
        tri = P[F[a:a + chunk]]
        nz = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        nrm = np.linalg.norm(nz, axis=1)
        out[a:a + chunk] = (nz[:, 2] > 0.1 * np.maximum(nrm, 1e-30)) & (tri[:, :, 2].mean(axis=1) > z_min)
    return out


def _split_by_field(P, Fld, F, col, min_edge=0.0, land_only=True):
    """Cut triangles of F along the zero contour of Fld[:, col] (sides: > 0 and <= 0). Only triangles whose longest edge exceeds
    min_edge (mm; 0 = all) are cut along the contour; the neighbours that share a cut edge are subdivided just enough to use the
    same new vertex (a fan from it), so the mesh stays watertight (no T-junctions) and the cutting never spreads along the contour.
    New vertices are appended to P and Fld (all fields interpolated linearly along the cut edge). land_only=False cuts every crossing
    face (used for the sea-level cut), not only paintable land. Returns (P, Fld, F)."""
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
        big &= _upward_land(P, F[sel])                                            # only paintable land is cut (never walls, bottom, sea)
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
        d = shapely.distance(poly.boundary, shapely.points(P[vi, 0], P[vi, 1]))
        fld[vi] = np.where(inside[vi], -d, d)
    return fld


def paint_trees(P, F, layers, base=None, chunk=200000):
    """Paint every triangle as a TriangleSelector tree (see paint_tree_code), so colour borders run THROUGH triangles instead of
    stepping from one whole triangle to the next. layers = [(polygon, filament, eligible-per-face)] in paint order (later wins). A triangle (or sub-triangle) is split 4 ways while a colour border
    crosses it, down to PAINT_LEAF_MM (at most PAINT_MAX_DEPTH levels); each leaf takes the colour at its centre, or the face's
    base colour (base = filament slot per face, 0 = unpainted; None = all 0) where no layer covers it.
    Faces are handled `chunk` at a time to bound memory. Returns (codes, n_trees, n_leaves): codes = paint_color string per face."""
    lay = []
    for g, slot, elig in layers:
        if g is None or g.is_empty or not elig.any():
            continue
        shapely.prepare(g)
        lay.append((g, slot, elig, _boundary_dist_fn(g)))
    if base is None:
        base = np.zeros(len(F), dtype=np.int32)
    codes = np.empty(len(F), dtype=object)
    n_trees = n_leaves = 0
    for a in range(0, len(F), chunk):
        sub = slice(a, a + chunk)
        c, t, l = _paint_trees_chunk(P, F[sub], [(g, slot, e[sub], d) for g, slot, e, d in lay], base[sub])
        codes[sub] = c
        n_trees += t
        n_leaves += l
    return codes, n_trees, n_leaves


def _paint_trees_chunk(P, F, lay, base):
    nf = len(F)
    tri = P[F]                                                    # (nf, 3, 3)
    edge = np.max(np.linalg.norm(tri - np.roll(tri, -1, axis=1), axis=2), axis=1)
    maxd = np.clip(np.ceil(np.log2(np.maximum(edge, 1e-9) / PAINT_LEAF_MM)), 0, PAINT_MAX_DEPTH).astype(np.int32)
    del tri, edge

    ids = np.arange(nf)
    root = np.arange(nf)
    bc = np.broadcast_to(np.eye(3), (nf, 3, 3)).copy()            # node corners as barycentric weights of the root triangle
    depth, total = 0, nf
    state_all = np.zeros(nf, dtype=np.int32)
    child_all = np.full(nf, -1, dtype=np.int64)
    while len(ids):
        X = np.einsum("nkw,nwd->nkd", bc, P[F[root]])             # corner positions (n, 3, 3)
        cx = X.mean(axis=1)
        st = np.asarray(base, dtype=np.int32)[root]                # the face's base colour unless a layer covers the centre
        clear = np.ones(len(ids), dtype=bool)                     # no layer outline crosses the node
        if lay:
            R = np.max(np.linalg.norm(X[:, :, :2] - cx[:, None, :2], axis=2), axis=1)
            for g, slot, elig, dist in lay:
                e = elig[root]
                if not e.any():
                    continue
                k = np.nonzero(e)[0]
                inside = np.zeros(len(ids), dtype=bool)
                inside[k] = shapely.contains_xy(g, cx[k, 0], cx[k, 1])
                st[inside] = slot
                far = np.ones(len(ids), dtype=bool)
                far[k] = dist(cx[k, 0], cx[k, 1]) > R[k]
                clear &= far
        leaf = clear | (depth >= maxd[root])
        state_all[ids[leaf]] = st[leaf]
        sp = np.nonzero(~leaf)[0]
        state_all[ids[sp]] = -1
        if not len(sp):
            break
        new = total + 4 * np.arange(len(sp))
        child_all[ids[sp]] = new
        total += 4 * len(sp)
        a_, b_, c_ = bc[sp, 0], bc[sp, 1], bc[sp, 2]
        mab, mbc, mca = (a_ + b_) / 2, (b_ + c_) / 2, (c_ + a_) / 2
        kids = np.stack([np.stack(t, axis=1) for t in ((a_, mab, mca), (mab, b_, mbc), (mbc, c_, mca), (mab, mbc, mca))], axis=1)
        bc = kids.reshape(-1, 3, 3)
        root = np.repeat(root[sp], 4)
        ids = (new[:, None] + np.arange(4)).ravel()
        state_all = np.concatenate([state_all, np.zeros(len(ids), dtype=np.int32)])
        child_all = np.concatenate([child_all, np.full(len(ids), -1, dtype=np.int64)])
        depth += 1

    codes = np.empty(nf, dtype=object)
    leafcode = {}
    n_trees = 0
    for i in range(nf):
        s = state_all[i]
        if s >= 0:
            if s not in leafcode:
                leafcode[s] = paint_code(int(s)) if s else ""
            codes[i] = leafcode[s]
        else:
            codes[i] = paint_tree_code(state_all, child_all, i)
            n_trees += 1
    return codes, n_trees, int((state_all >= 0).sum())


def _tree_paint(P, F, node_state):
    """Generic TriangleSelector painting: node_state(X, cx, R, root) -> (state per node, clear per node), where X = node corners (n, 3, 3),
    cx = node centres (n, 3), R = node radius (n,), root = face index of each node. A node is split 4 ways unless `clear` (its colour cannot
    change inside it) or it is PAINT_LEAF_MM small / PAINT_MAX_DEPTH deep. Returns (codes per face, n_trees, n_leaves)."""
    nf = len(F)
    tri = P[F]
    edge = np.max(np.linalg.norm(tri - np.roll(tri, -1, axis=1), axis=2), axis=1)
    maxd = np.clip(np.ceil(np.log2(np.maximum(edge, 1e-9) / PAINT_LEAF_MM)), 0, PAINT_MAX_DEPTH).astype(np.int32)
    del tri, edge
    ids, root = np.arange(nf), np.arange(nf)
    bc = np.broadcast_to(np.eye(3), (nf, 3, 3)).copy()
    depth, total = 0, nf
    state_all = np.zeros(nf, dtype=np.int32)
    child_all = np.full(nf, -1, dtype=np.int64)
    while len(ids):
        X = np.einsum("nkw,nwd->nkd", bc, P[F[root]])
        cx = X.mean(axis=1)
        Rn = np.max(np.linalg.norm(X - cx[:, None, :], axis=2), axis=1)
        st, clear = node_state(X, cx, Rn, root)
        leaf = clear | (depth >= maxd[root])
        state_all[ids[leaf]] = st[leaf]
        sp = np.nonzero(~leaf)[0]
        state_all[ids[sp]] = -1
        if not len(sp):
            break
        new = total + 4 * np.arange(len(sp))
        child_all[ids[sp]] = new
        total += 4 * len(sp)
        a_, b_, c_ = bc[sp, 0], bc[sp, 1], bc[sp, 2]
        mab, mbc, mca = (a_ + b_) / 2, (b_ + c_) / 2, (c_ + a_) / 2
        bc = np.stack([np.stack(t, axis=1) for t in ((a_, mab, mca), (mab, b_, mbc), (mbc, c_, mca), (mab, mbc, mca))], axis=1).reshape(-1, 3, 3)
        root = np.repeat(root[sp], 4)
        ids = (new[:, None] + np.arange(4)).ravel()
        state_all = np.concatenate([state_all, np.zeros(len(ids), dtype=np.int32)])
        child_all = np.concatenate([child_all, np.full(len(ids), -1, dtype=np.int64)])
        depth += 1
    codes = np.empty(nf, dtype=object)
    n_trees = 0
    for i in range(nf):
        s_ = int(state_all[i])
        if s_ >= 0:
            codes[i] = paint_code(s_) if s_ else ""
        else:
            codes[i] = paint_tree_code(state_all, child_all, i)
            n_trees += 1
    return codes, n_trees, int((state_all >= 0).sum())


WALL_SAMPLE_IN_MM = 0.05  # wall colours are read this far inside the solid (seen from above), off the cell outline the paint polygons share
WALL_TOP_TOL_MM = 0.02   # a wall point takes the colour on top only if a top edge lies within this distance of it (seen from above)


def paint_walls(P, F, walls, up, layers, unmapped):
    """Vertical walls (tile seams, coast and cliff walls): the colour on top runs straight down the wall for WALL_COLOR_DEPTH_MM, stone
    below, so the slicer never pulls a knife-edge of stone up to the top surface. The top of a wall = the edges it shares with upward
    land faces; the colour at a wall point = the topmost paint layer containing it (seen from above), the same test the top uses.
    layers = [(polygon, slot)] in paint order; unmapped = (polygon, slot) or None, painted over the whole wall height.
    Returns (codes for the faces `walls`, n_trees, n_leaves)."""
    wf = F[walls]
    # The paint polygons are clipped to the tile cell, so a seam wall lies exactly ON their outline and a test at the wall itself is a
    # coin toss (that gave stone walls with random coloured stripes). Colours are therefore read a little way INSIDE the solid, under
    # the top surface: the wall point moved WALL_SAMPLE_IN_MM against the wall's outward horizontal normal.
    tri = P[wf]
    nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])[:, :2]
    nrm /= np.maximum(np.linalg.norm(nrm, axis=1), 1e-30)[:, None]
    inward = -WALL_SAMPLE_IN_MM * nrm
    del tri, nrm
    upv = np.zeros(len(P), dtype=bool)
    upv[F[up].ravel()] = True
    E = np.concatenate([wf[:, [0, 1]], wf[:, [1, 2]], wf[:, [2, 0]]])
    E = E[upv[E[:, 0]] & upv[E[:, 1]]]
    E = np.unique(np.sort(E, axis=1), axis=0)
    A, B = P[E[:, 0]], P[E[:, 1]]
    ok = np.hypot(B[:, 0] - A[:, 0], B[:, 1] - A[:, 1]) > 1e-9
    A, B = A[ok], B[ok]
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
    if len(A):
        tree = shapely.STRtree(shapely.linestrings(np.stack([A[:, :2], B[:, :2]], axis=1)))

    def z_top(x, y):
        """Height of the nearest top edge above (x, y); NaN where no top edge is within WALL_TOP_TOL_MM."""
        out = np.full(len(x), np.nan)
        if not len(A) or not len(x):
            return out
        (qi, ti), d = tree.query_nearest(shapely.points(x, y), max_distance=WALL_TOP_TOL_MM, return_distance=True, all_matches=False)
        a, b = A[ti], B[ti]
        ab = b[:, :2] - a[:, :2]
        t = np.clip(((x[qi] - a[:, 0]) * ab[:, 0] + (y[qi] - a[:, 1]) * ab[:, 1]) / np.einsum("ij,ij->i", ab, ab), 0.0, 1.0)
        z = a[:, 2] + t * (b[:, 2] - a[:, 2])
        out[qi] = np.where(d <= WALL_TOP_TOL_MM, z, np.nan)
        return out

    def node_state(X, cx, Rn, root):
        n = len(cx)
        col = np.full(n, LAND_BASE_FILAMENT, dtype=np.int32)      # the colour on top at this point (seen from above)
        clear = np.ones(n, dtype=bool)
        R2 = np.max(np.linalg.norm(X[:, :, :2] - cx[:, None, :2], axis=2), axis=1)
        sx, sy = cx[:, 0] + inward[root, 0], cx[:, 1] + inward[root, 1]    # sample point just inside the solid
        for g, slot, dist in lay:
            col[shapely.contains_xy(g, sx, sy)] = slot
            clear &= dist(sx, sy) > R2
        zt = z_top(cx[:, 0], cx[:, 1])
        line = zt - WALL_COLOR_DEPTH_MM                             # the top colour runs down to here
        above = np.nan_to_num(cx[:, 2] - line, nan=-1.0) > 0
        st = np.where(above, col, LAND_BASE_FILAMENT).astype(np.int32)
        coloured = col != LAND_BASE_FILAMENT
        crosses = np.abs(np.nan_to_num(cx[:, 2] - line, nan=1e9)) <= 2.0 * Rn
        clear &= ~(coloured & crosses)
        clear |= ~crosses & ~above                                  # wholly below the line (or no top edge above it): plain stone
        if unm is not None:
            g, slot, dist = unm
            st[shapely.contains_xy(g, sx, sy)] = slot
            clear &= dist(sx, sy) > R2
        return st, clear

    return _tree_paint(P, wf, node_state)


def paint_tile(mesh, allveg_final=None, forest_final=None, water_final=None, glacier_final=None, unmapped_final=None):
    """Cut the tile's big triangles along the paint outlines, then paint every triangle as a subdivision tree (paint_trees).
    Returns (mesh, paint, note): paint = paint_color string per face of the returned mesh ('' = unpainted: sea). Order: stone on every
    face above sea level (faces crossing sea level are first cut exactly at SEA_Z), then all vegetation, then forest, then surface water
    (lakes, rivers), then glaciers, then unmapped land (unmapped_final, e.g. Canada) on top of everything: every face above sea level
    inside it, slopes and cliffs included, is painted UNMAPPED_FILAMENT, so only the colour changes at the border, not the terrain."""
    P = np.asarray(mesh.vertices, dtype=np.float64)
    F = np.asarray(mesh.faces, dtype=np.int64)
    n_in = len(F)
    # 1) cut every face that crosses sea level exactly at SEA_Z (seam walls, bullnose, cliffs), so the stone starts on the layer boundary
    P, _, F = _split_by_field(P, (P[:, 2] - SEA_Z)[:, None], F, 0, 0.0, land_only=False)
    n_sea_cut = len(F) - n_in
    extra = [g for g in (allveg_final, forest_final, water_final, glacier_final, unmapped_final) if g is not None and not g.is_empty]
    Fld = np.zeros((len(P), 0))
    for g in extra:                                      # cut big triangles along every paint outline
        shapely.prepare(g)
        Fld = np.column_stack([Fld, _polygon_field(P, F, g, PAINT_SPLIT_MIN_EDGE_MM)])
    n0 = len(F)
    for col in range(Fld.shape[1]):
        P, Fld, F = _split_by_field(P, Fld, F, col, PAINT_SPLIT_MIN_EDGE_MM)
    out = trimesh.Trimesh(vertices=P, faces=F, process=False)
    elig = _upward_land(P, F)
    zf = P[:, 2][F]                                      # z only: (faces x 3), not (faces x 3 x 3)
    stone = (zf.min(axis=1) >= SEA_Z - 2 * PAINT_SNAP_MM) & (zf.max(axis=1) > SEA_Z + STONE_MIN_ABOVE_SEA_MM)
    base = np.where(stone, LAND_BASE_FILAMENT, 0).astype(np.int32)
    del zf
    layers = [(allveg_final, ALL_VEG_FILAMENT, elig), (forest_final, FOREST_FILAMENT, elig),          # later wins:
              (water_final, SURFACE_WATER_FILAMENT, elig), (glacier_final, GLACIER_FILAMENT, elig),     # veg < forest < water < ice
              (unmapped_final, UNMAPPED_FILAMENT, stone)]                                                # < unmapped (every land face)
    codes, n_trees, n_leaves = paint_trees(P, F, layers, base)
    n_wall = 0
    if WALL_COLOR_DEPTH_MM > 0:
        tri = P[F]
        nz = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        walls = stone & ~elig & (np.abs(nz[:, 2]) <= 0.1 * np.maximum(np.linalg.norm(nz, axis=1), 1e-30))   # near-vertical land faces
        del tri, nz
        if walls.any():
            wc, wt, wl = paint_walls(P, F, walls, elig,
                                     [(allveg_final, ALL_VEG_FILAMENT), (forest_final, FOREST_FILAMENT),
                                      (water_final, SURFACE_WATER_FILAMENT), (glacier_final, GLACIER_FILAMENT)],
                                     (unmapped_final, UNMAPPED_FILAMENT))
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


def apply_land_mask(z_avg, xs_m, ys_m, mask_geom, z_land=None, land_ok=None):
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
    n_raised = int((inside & (z_in < MIN_LAND_ELEV_M)).sum())
    z_new = np.where(inside, np.maximum(z_in, np.float32(MIN_LAND_ELEV_M)), np.float32(0.0)).astype(np.float32)
    return z_new, n_raised, n_zeroed, inside, n_filled


def _process_tile(idx):
    t_start = time.time()
    tag = TILE_TAGS[idx]
    out_base = os.path.join(OUTPUT_FOLDER, tag)
    if RESUME and output_exists(out_base):
        return ("exists", tag, "already built", [], [])

    row = grid.loc[idx]
    if row.geometry is None or row.geometry.is_empty:
        return ("skip", tag, "empty grid cell", [], [])
    ocean_poly = row.geometry.intersection(ocean_union)   # inside the ocean border: terrain, flat back, marks
    if ocean_poly.is_empty:
        return ("skip", tag, "no ocean in tile", [], [])
    tile_poly = row.geometry.intersection(OUTLINE_UNION)  # whole tile: ocean border + the bullnose skirt grown out from it

    minx, miny, maxx, maxy = tile_poly.bounds
    with rasterio.open(DEM_PATH) as src:
        z_avg, any_valid, xs_m, ys_m, z_land, land_ok = read_dem_lattice(src, minx, miny, maxx, maxy)
    if not any_valid:
        return ("skip", tag, "no DEM data", [], [])

    col_coords = ((xs_m - minx) * 1000.0 / SCALE).astype(np.float32)
    row_coords = ((ys_m - miny) * 1000.0 / SCALE).astype(np.float32)

    warns, details = [], []                           # shown always / only with VERBOSE
    if LAND_MASK_PATH:                               # outside the land mask -> 0 m; inside -> at least MIN_LAND_ELEV_M
        z_avg, n_raised, n_zeroed, land_in, n_filled = apply_land_mask(z_avg, xs_m, ys_m, LANDMASK_BY_TILE.get(idx), z_land, land_ok)
        details.append(f"land mask: {n_zeroed:,} cells set to 0 m, {n_filled:,} without DEM land filled from their neighbours, "
                       f"{n_raised:,} raised to {MIN_LAND_ELEV_M:g} m")
    del z_land, land_ok
    n_flattened = int(((z_avg > 0) & (z_avg <= SEA_THRESHOLD_M)).sum())     # near-zero positive cells (noise) -> sea
    z_avg = np.where(z_avg <= SEA_THRESHOLD_M, 0.0, z_avg).astype(np.float32)   # sea -> exactly flat at BASE_MM
    z_mm = ((z_avg * 1000.0 / SCALE) * VERT_EXAG + BASE_MM).astype(np.float32)
    if COAST_STEP_MM > 0:
        z_mm = np.where(z_avg > 0, z_mm + COAST_STEP_MM, z_mm).astype(np.float32)
    del z_avg
    cell_m = float(abs(xs_m[1] - xs_m[0])) if len(xs_m) > 1 else 250.0 * STEP
    # land mask coast: the land is continued FLAT_BAND_RINGS cells out to sea, then cut back to sea level
    # outside the mask (below), so the coast step ends in a sheer wall exactly on the mask outline instead of a one-cell ramp past it.
    land_win = LANDMASK_BY_TILE.get(idx) if LAND_MASK_PATH else None
    if land_win is not None and not land_win.is_empty and land_in.any():
        z_mm, _known = _extrapolate_into(z_mm, ~land_in, FLAT_BAND_RINGS)
        z_mm = np.where(_known, z_mm, np.float32(SEA_Z)).astype(np.float32)
        del _known

    verts, faces = build_adaptive_block(col_coords, row_coords, z_mm)
    del z_mm
    gc.collect()

    prism = extrude_any_poly(tile_poly, minx, miny, height=100.0, z_offset=-10.0)
    if prism is None:
        return ("skip", tag, "could not build clip prism", [], [])

    footprint = polys_only(tile_poly)
    footprint_mm = to_local_mm(footprint, minx, miny)
    rot, shift = min_mbr_frame(footprint_mm)          # final orientation, applied after the booleans
    label = tile_label(idx)

    cutters = []
    tile_area = row.geometry.buffer(1.0 * MM_TO_M, join_style=2)   # grown 1 mm: cuts never sit coplanar with a tile wall

    # full bullnose grown out from the ocean border (top edge on the border); off -> the clip prism leaves a plain vertical wall on the ocean border
    if BULLNOSE_ENABLED:
        cutters.extend(build_bullnose_cutters(tile_area, minx, miny))

    for pocket_poly in DOVETAIL_POCKETS.get(idx, []):
        pocket = extrude_any_poly(pocket_poly, minx, miny, height=DOVETAIL_HEIGHT_MM + 1.0, z_offset=-1.0)
        if pocket is not None:
            cutters.append(pocket)

    for hole in mount_circles(tile_poly, MOUNT_HOLE_DIAMETER_MM):     # mounting holes, open to the bed
        hc = extrude_any_poly(hole, minx, miny, height=MOUNT_HOLE_DEPTH_MM + 1.0, z_offset=-1.0)
        if hc is not None:
            cutters.append(hc)

    mark_inlay = None
    if MARKS_ENABLED:
        mark_cut, mark_inlay, mark_note = build_marks(idx, polys_only(ocean_poly), footprint_mm, rot, shift, minx, miny, label)   # flat back = inside the ocean border
        if mark_cut is not None:
            cutters.append(mark_cut)
        if mark_note:
            warns.append(_bare(mark_note))

    coast_cut = None
    band_m = (FLAT_BAND_RINGS + 3) * cell_m                   # covers the continued cells plus the ramp down to the sea
    dens = 0.5 * MM_TO_M
    if land_win is not None and not land_win.is_empty:
        # coast: in a band just outside the land mask (which includes the unmapped land), cut everything down to sea level
        edge = land_win.boundary.intersection(tile_area.buffer(2 * band_m, join_style=2))
        sea_band = edge.buffer(band_m, join_style=2).difference(land_win)
        sea_band = polys_only(shapely.segmentize(polys_only(sea_band.intersection(tile_area)), dens))
        if not sea_band.is_empty:
            coast_cut = extrude_any_poly(sea_band, minx, miny, height=CUT_TOP_MM - SEA_Z, z_offset=SEA_Z)

    clean_tile, note = boolean_chain(verts, faces, prism, cutters, [c for c in (coast_cut,) if c is not None])
    if note:
        warns.append(_bare(note))
    del verts, faces, prism, cutters, coast_cut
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
        details.append(f"{n_flattened:,} near-zero DEM cells (0 < z <= {SEA_THRESHOLD_M:g} m) flattened to sea")
    paint = None
    if OUTPUT_FORMAT == "3mf" and has_land(clean_tile.vertices):
        def _fin(by_tile, path):                     # paint polygons -> the same final frame as clean_tile
            g = by_tile.get(idx) if path else None
            if g is None or g.is_empty:
                return None
            return translate(to_final(to_local_mm(g, minx, miny), rot, shift), xoff=-lo[0], yoff=-lo[1])
        av_fin, fo_fin = _fin(ALLVEG_BY_TILE, ALL_VEG_PATH), _fin(FOREST_BY_TILE, FOREST_PATH)
        w_fin, g_fin = _fin(WATER_BY_TILE, SURFACE_WATER_PATH), _fin(GLACIER_BY_TILE, SURFACE_ICE_PATH)
        u_fin = _fin(UNMAPPED_BY_TILE, UNMAPPED_PATH)
        clean_tile, paint, paint_note = paint_tile(clean_tile, av_fin, fo_fin, w_fin, g_fin, u_fin)
        details.append(_bare(paint_note))
    watertight = bool(clean_tile.is_watertight)
    with captured(warns, details):                   # plate fitting messages (turns, tower moves, template problems)
        export_tile(clean_tile, out_base, mark_inlay, paint)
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


def process_tile(idx):
    """-> (status, tag, text, warnings, details); status is ok / exists / skip / fail."""
    try:
        return _process_tile(idx)
    except Exception as e:
        return ("fail", TILE_TAGS.get(idx, str(idx)), f"{e!r}\n{traceback.format_exc()}", [], [])


def _refit_tile(idx):
    """Re-write an existing tile 3MF as a fitted one-plate project (same geometry and paint): used for tiles built before the
    plate fitting existed, or when the template / plate settings changed. Much faster than rebuilding the tile."""
    t0 = time.time()
    tag = TILE_TAGS[idx]
    path = os.path.join(OUTPUT_FOLDER, tag + ".3mf")
    if not os.path.exists(path):
        return ("skip", tag, "no tile file", [], [])
    V, F, flag, paint = read_tile_3mf(path)
    warns, details = [], []
    tmp = path + ".part"
    with captured(warns, details):
        write_tile_project(tmp, tag, V, F, flag if isinstance(flag, tuple) else None, paint)
    os.replace(tmp, path)
    return ("ok", tag, f"re-fitted to its plate, {_fmt_dur(time.time() - t0)}", warns, details)


def refit_tile(idx):
    try:
        return _refit_tile(idx)
    except Exception as e:
        return ("fail", TILE_TAGS.get(idx, str(idx)), f"{e!r}\n{traceback.format_exc()}", [], [])


def plate_fit_signature():
    """Everything the plate fitting depends on; when it changes, existing tile files are re-fitted (not rebuilt)."""
    tpl = BAMBU_TEMPLATE_3MF if BAMBU_TEMPLATE_3MF and os.path.exists(BAMBU_TEMPLATE_3MF) else None
    return repr(("plate-fit-v2-any-angle", tpl, os.path.getmtime(tpl) if tpl else None, BAMBU_APP_VERSION, BED_W_MM, BED_D_MM,
                 DUAL_W_MM, DUAL_D_MM, PRIME_TOWER_AUTOPLACE, PRIME_TOWER_DEPTH_MM, PRIME_TOWER_GAP_MM, PRIME_TOWER_CORNER,
                 TILE_SHIFT_FOR_TOWER, TILE_SHIFT_STEP_MM, ROTATE_FOR_BALANCE, ROTATE_MIN_GAIN_MM, PLATE_MARGIN_MM))


def run_jobs(fn, indices, label, verb, state, report):
    """Run fn(idx) for every index (in N_WORKERS processes if > 1), with a progress bar; report(result) -> text for the bar."""
    if N_WORKERS > 1 and len(indices) > 1:
        for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
            os.environ.setdefault(_v, "2")             # children inherit this; stops each worker from grabbing every core
        ctx = multiprocessing.get_context("spawn")     # Windows has no fork; workers get the loaded geometries via _init_worker
        try:
            with Progress(len(indices), label) as bar, ProcessPoolExecutor(
                    max_workers=N_WORKERS, mp_context=ctx, initializer=_init_worker, initargs=(state,)) as ex:
                bar.set(f"starting {min(N_WORKERS, len(indices))} workers")
                futures = [ex.submit(fn, i) for i in indices]
                for fut in as_completed(futures):
                    bar.update(1, f"last: {report(fut.result())}")
        except Exception as e:
            warn(f"a worker stopped ({e!r}), most likely out of memory. Lower N_WORKERS and re-run; "
                 f"finished tiles are skipped because RESUME is on.")
            raise
    else:
        with Progress(len(indices), label) as bar:
            for i in indices:
                bar.set(f"{verb} {TILE_TAGS[i]}")
                report(fn(i))
                bar.update(1)


# ---------------------------------------------------------------- dovetails
def bowtie_points_mm(f=1.0):
    """Double dovetail outline in mm (scaled by f): u along the key axis (across the seam), v along the seam."""
    hl, hw, hn = f * DOVETAIL_LENGTH_MM / 2.0, f * DOVETAIL_WIDTH_MM / 2.0, f * DOVETAIL_WAIST_MM / 2.0
    return [(-hl, -hw), (-hl, hw), (0.0, hn), (hl, hw), (hl, -hw), (0.0, -hn)]


def _line_parts(g):
    if g.is_empty:
        return []
    if g.geom_type == "LineString":
        return [g]
    if hasattr(g, "geoms"):
        return [l for part in g.geoms for l in _line_parts(part)]
    return []


def find_dovetail_spot(line, pair_area, fit_zone, pocket_pts_mm, width_mm, center_only=False, frac=0.5):
    """Spot at the middle of `line` (the solid part of a shared edge); only if the pocket doesn't fit
    there does it search outward along the line for the closest spot where it does."""
    L = line.length
    half_m = (width_mm / 2.0) * MM_TO_M
    step = 1.0 * MM_TO_M
    for k in ([0.0] if center_only else np.arange(0.0, L / 2.0 + step, step)):
        for s_pos in ((L / 2.0 + k, L / 2.0 - k) if k > 0 else (L * frac,)):
            if s_pos < 0 or s_pos > L:
                continue
            c = line.interpolate(s_pos)
            a = line.interpolate(max(s_pos - half_m, 0.0))
            b = line.interpolate(min(s_pos + half_m, L))
            t = np.array([b.x - a.x, b.y - a.y])
            norm = np.hypot(*t)
            if norm == 0:
                continue
            t /= norm
            n = np.array([-t[1], t[0]])                    # across the seam
            poly = orient(Polygon([(c.x + (u * n[0] + v * t[0]) * MM_TO_M,
                                    c.y + (u * n[1] + v * t[1]) * MM_TO_M) for u, v in pocket_pts_mm]), 1.0)
            if fit_zone.contains(poly) and pair_area.contains(poly):
                return poly
    return None




# ---------------------------------------------------------------- worker state (Windows uses "spawn", not "fork")
_STATE_KEYS = ("grid", "ocean_union", "OUTLINE_UNION", "ID_FIELD", "TILE_TAGS", "DOVETAIL_POCKETS", "MOUNT_POINTS", "GLACIER_BY_TILE", "LANDMASK_BY_TILE", "WATER_BY_TILE", "UNMAPPED_BY_TILE", "ALLVEG_BY_TILE", "FOREST_BY_TILE")


def _init_worker(state):
    globals().update(state)


def report_min_bounding_rect(label, geom):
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
    to_mm = 1.0 / MM_TO_M                                         # projected metres -> model mm
    bx0, by0, bx1, by1 = geom.bounds
    info(f"  {label}: {long_e * to_mm:,.0f} x {short_e * to_mm:,.0f} mm (min rectangle, long side {ang:.0f} deg from east)")
    detail(f"    axis-aligned box (X x Y): {(bx1 - bx0) * to_mm:,.1f} x {(by1 - by0) * to_mm:,.1f} mm; "
           f"footprint fills {geom.area / rect.area * 100:.1f}% of the rectangle")


def main():
    global grid, ocean_union, OUTLINE_UNION, ID_FIELD, TILE_TAGS, DOVETAIL_POCKETS, MOUNT_POINTS, TEMPLATE_KEY_GROUPS, GLACIER_BY_TILE, LANDMASK_BY_TILE, WATER_BY_TILE, UNMAPPED_BY_TILE, ALLVEG_BY_TILE, FOREST_BY_TILE
    t_run = time.time()
    info(f"{Path(__file__).name}: {CONFIG_PATH.name} -> {os.path.basename(OUTPUT_FOLDER)}"
         + ("  (verbose)" if VERBOSE else ""))
    _w_mm, _h_mm = (v * 1000.0 / SCALE for v in map_extent_m(OCEAN_PATH, CRS))
    info(f"Map: {crs_label(CRS)}, scale 1 : {SCALE:,.0f}" + (f" (from PRINT_SIZE_MM, {PRINT_SIZE_AXIS})" if SCALE_FROM_SIZE else " (fixed SCALE)")
         + f"; ocean border {_w_mm:,.0f} x {_h_mm:,.0f} mm")
    with rasterio.open(DEM_PATH) as _src:
        _dem_res = abs(_src.transform.a)
        if _src.crs is not None and not CRS.equals(_src.crs.to_wkt(), ignore_axis_order=True):
            warn(f"DEM_PATH is in {_src.crs.to_string()}, not the map CRS; run prep_inputs.py or reproject it")
    _cell_m = _dem_res * STEP
    info(f"Mesh cell: {_cell_m:g} m = {_cell_m * 1000.0 / SCALE:.3f} mm on the print "
         f"(target {CELL_NOZZLE_RATIO:g} x {NOZZLE_MM:g} mm nozzle = {TARGET_CELL_M:g} m)")
    if abs(_cell_m / TARGET_CELL_M - 1.0) > 0.1:
        warn(f"the DEM cell ({_dem_res:g} m) x STEP ({STEP}) is {_cell_m:g} m, not the {TARGET_CELL_M:g} m the print size and nozzle "
             f"call for; run prep_inputs.py (and set STEP = 1) or change STEP")
    if _IGNORED_KEYS:
        info(f"config: {', '.join(_IGNORED_KEYS)} no longer used (every tile 3MF is its own fitted plate; keys get their own plates); ignored.")
    TEMPLATE_KEY_GROUPS = []   # bow-tie keys for the layout templates (same count/sizes as the template pockets, TEMPLATES_HEIGHT_MM thick)
    # ---------------------------------------------------------------- setup
    sig = repr((BELOW_SEA_LAYER_PROFILE, LAYER_HEIGHT_ABOVE_SEA_MM, "bullnose-outward-v2", BULLNOSE_ENABLED, MARK_FILAMENT, PAINT_SPLIT_MIN_EDGE_MM, "no-paint-rules-v1", LAND_MODIFIER_ENABLED, LAND_TOP_PATTERN, LAND_BASE_FILAMENT, "land-base-v1", "stone-paint-v1", LAND_WALL_SEQUENCE, MODIFIER_ABOVE_SEA_MM, MODIFIER_PAD_MM, SEA_THRESHOLD_M, OUTPUT_FORMAT, SEA_COLOR, MARKS_ENABLED, TILE_ID_FIELD, MARK_DEPTH_MM, MOUNT_POINTS_PATH, MOUNT_HOLE_DIAMETER_MM, MOUNT_HOLE_DEPTH_MM, TEMPLATES_MOUNT_HOLE_DIAMETER_MM, "mount-holes-v1", SURFACE_ICE_PATH, GLACIER_FILAMENT, "glacier-paint-v2", SURFACE_WATER_PATH, SURFACE_WATER_FILAMENT, "surface-water-v2", PAINT_LEAF_MM, PAINT_MAX_DEPTH, SURFACE_WATER_MIN_WIDTH_MM, "paint-tree-v1", LAND_MASK_PATH, MIN_LAND_ELEV_M, "land-mask-v1", UNMAPPED_PATH, UNMAPPED_FILAMENT, "unmapped-paint-v1", WALL_COLOR_DEPTH_MM, "wall-colour-v2", "coast-wall-v1", "land-fill-v1", LAND_FILL_RINGS, SURFACE_ICE_FILAMENT, ALL_VEG_PATH, ALL_VEG_FILAMENT, FOREST_PATH, FOREST_FILAMENT, "veg-paint-v1", "tile-settings-v1", "paint-cut-v2", ID_TEXT_HEIGHT_MM, ARROW_LENGTH_MM,
                ARROW_WIDTH_MM, MARK_EDGE_MARGIN_MM, MARK_GAP_MM, MARK_SCALES,
                DOVETAIL_ENABLED, DOVETAIL_FALLBACK_SCALES, DOVETAIL_WIDTH_MM, DOVETAIL_WAIST_MM, DOVETAIL_LENGTH_MM,
                DOVETAIL_HEIGHT_MM, DOVETAIL_CLEARANCE_MM, DOVETAIL_EDGE_MARGIN_MM, DOVETAIL_TWO_KEY_RATIO, DOVETAIL_TWO_KEY_INSET, BULLNOSE_ANGLE_DEG, STEP, SCALE, CRS.to_wkt(), BASE_MM, VERT_EXAG, COAST_STEP_MM,
                BULLNOSE_ROWS, FILLET_PAD_MM, SIMPLIFY_MM, FLAT_TOL_MM,
                MAX_MERGE_CELLS, [os.path.getmtime(p) for p in ((DEM_PATH, GRID_PATH, OCEAN_PATH) + ((OVERHANG_PATH,) if TEMPLATES_3MF else ()) + ((MOUNT_POINTS_PATH,) if MOUNT_POINTS_PATH else ()) + ((SURFACE_ICE_PATH,) if SURFACE_ICE_PATH else ()) + ((SURFACE_WATER_PATH,) if SURFACE_WATER_PATH else ()) + ((LAND_MASK_PATH,) if LAND_MASK_PATH else ()) + ((UNMAPPED_PATH,) if UNMAPPED_PATH else ()) + ((ALL_VEG_PATH,) if ALL_VEG_PATH else ()) + ((FOREST_PATH,) if FOREST_PATH else ()))]))
    SIG_PATH = OUTPUT_FOLDER + ".sig"
    stale = True
    if RESUME and os.path.exists(SIG_PATH) and os.path.exists(OUTPUT_FOLDER):
        with open(SIG_PATH) as fh:
            stale = fh.read() != sig
    if stale and os.path.exists(OUTPUT_FOLDER):
        info("Settings or input files changed since the last run: rebuilding every tile")
        shutil.rmtree(OUTPUT_FOLDER)
    os.makedirs(OUTPUT_FOLDER, exist_ok=True)
    with open(SIG_PATH, "w") as fh:
        fh.write(sig)
    for leftover in os.listdir(OUTPUT_FOLDER):
        if leftover.endswith(".part"):
            os.remove(os.path.join(OUTPUT_FOLDER, leftover))

    with step(f"Loading tile grid and ocean border ({os.path.basename(OCEAN_PATH)})"):
        grid = gpd.read_file(GRID_PATH).to_crs(CRS)
        gx0, gy0, gx1, gy1 = grid.total_bounds
        clip_m = (BASE_MM + 12.0) * MM_TO_M
        clip_box = box(gx0 - clip_m, gy0 - clip_m, gx1 + clip_m, gy1 + clip_m)


        def load_union(path):
            """Read, reproject, clip to the grid extent once, then simplify."""
            g = gpd.read_file(path).to_crs(CRS).geometry.union_all()
            g = g.intersection(clip_box)
            if SIMPLIFY_MM > 0:
                g = g.simplify(SIMPLIFY_MM * MM_TO_M, preserve_topology=True)
            return g


        ocean_union = load_union(OCEAN_PATH)
        # Tile outline: the ocean border, grown outward by the bullnose depth d_c when the bullnose is on (its top edge then lies on the border).
        if BULLNOSE_ENABLED:
            _skirt_mm = bullnose_levels()[1]
            OUTLINE_UNION = ocean_union.buffer(_skirt_mm * MM_TO_M, join_style=1)
            _uncovered = OUTLINE_UNION.difference(ocean_union).difference(grid.geometry.union_all())
            _unc_mm2 = _uncovered.area / MM_TO_M ** 2
            detail(f"Bullnose: grows {_skirt_mm:.2f} mm out from the ocean border (its top edge sits on the border)")
            if _unc_mm2 > 0.01:
                warn(f"{_unc_mm2:,.1f} mm2 of the bullnose skirt lies outside every grid cell and is lost there; "
                     f"extend the grid cells at least {_skirt_mm:.2f} mm past the ocean border")
        else:
            OUTLINE_UNION = ocean_union

    UNMAPPED_BY_TILE = {}
    _unm = None
    if UNMAPPED_PATH:
        if not os.path.exists(UNMAPPED_PATH):
            raise SystemExit(f"UNMAPPED_PATH not found: {UNMAPPED_PATH} (delete the key in the config to build without it)")
        with step(f"Loading unmapped land ({os.path.basename(UNMAPPED_PATH)})"):
            _fl = gpd.read_file(UNMAPPED_PATH).to_crs(CRS)
            _fl = _fl[_fl.geometry.notna() & ~_fl.geometry.is_empty]
            _unm = polys_only(shapely.union_all(shapely.make_valid(_fl.geometry.values)).intersection(clip_box))   # not simplified: it shares its border with the land mask
            shapely.prepare(_unm)
            for _i, _cell in grid.geometry.items():           # paint polygons: clipped to each tile cell, like the other paint masks
                if _cell is not None and not _cell.is_empty and _unm.intersects(_cell):
                    _part = polys_only(_unm.intersection(_cell))
                    if not _part.is_empty:
                        UNMAPPED_BY_TILE[_i] = _part
            detail(f"  unmapped land: {len(_fl):,} polygons from {os.path.basename(UNMAPPED_PATH)}; {len(UNMAPPED_BY_TILE)} of {len(grid)} tiles "
                   f"touch it; real DEM terrain, painted filament slot {UNMAPPED_FILAMENT} over every other colour")
            del _fl

    LANDMASK_BY_TILE = {}
    if LAND_MASK_PATH:
        if not os.path.exists(LAND_MASK_PATH):
            raise SystemExit(f"LAND_MASK_PATH not found: {LAND_MASK_PATH} (delete the key in the config to build without a land mask)")
        with step(f"Loading land mask ({os.path.basename(LAND_MASK_PATH)})"):
            _lm = gpd.read_file(LAND_MASK_PATH).to_crs(CRS)
            _lm = _lm[_lm.geometry.notna() & ~_lm.geometry.is_empty]
            _lmu = shapely.union_all(shapely.make_valid(_lm.geometry.values))
            _lmu = polys_only(_lmu.intersection(clip_box))
            if _unm is not None and not _unm.is_empty:    # land = land mask OR unmapped land; only what is outside both becomes sea
                _eps = 0.01 * MM_TO_M                     # close hairline gaps along the shared border (they would become sea-level slits)
                _lmu = polys_only(_lmu.union(_unm).buffer(_eps, join_style=2).buffer(-_eps, join_style=2))
            shapely.prepare(_lmu)
            _pad = 10000.0                                # metres: more than the DEM lattice padding around a tile
            for _i, _cell in grid.geometry.items():
                if _cell is None or _cell.is_empty:
                    continue
                _win = box(*_cell.bounds).buffer(_pad, join_style=2)
                if _lmu.intersects(_win):
                    _part = polys_only(shapely.intersection(_lmu, _win))
                    if not _part.is_empty:
                        LANDMASK_BY_TILE[_i] = _part
            detail(f"  land mask: {len(_lm):,} polygons from {os.path.basename(LAND_MASK_PATH)}"
                   + (f" + unmapped land" if _unm is not None else "") + f"; {len(LANDMASK_BY_TILE)} of {len(grid)} tiles "
                   f"touch land; outside = 0 m, inside >= {MIN_LAND_ELEV_M:g} m")
            del _lm, _lmu
    del _unm

    GLACIER_BY_TILE = {}
    if SURFACE_ICE_PATH and OUTPUT_FORMAT == "3mf":
        if not os.path.exists(SURFACE_ICE_PATH):
            raise SystemExit(f"SURFACE_ICE_PATH not found: {SURFACE_ICE_PATH} (delete the key in the config to build without glacier painting)")
        with step(f"Loading glaciers ({os.path.basename(SURFACE_ICE_PATH)})"):
            _gl = gpd.read_file(SURFACE_ICE_PATH).to_crs(CRS)
            _gl = _gl[_gl.geometry.notna() & ~_gl.geometry.is_empty]
            _glu = shapely.union_all(shapely.make_valid(_gl.geometry.values)).intersection(clip_box)    # make_valid: survey shapefiles often have bad rings
            if SIMPLIFY_MM > 0:
                _glu = _glu.simplify(SIMPLIFY_MM * MM_TO_M, preserve_topology=True)
            shapely.prepare(_glu)
            for _i, _cell in grid.geometry.items():
                if _cell is not None and not _cell.is_empty and _glu.intersects(_cell):
                    _part = polys_only(_glu.intersection(_cell))
                    if _part is not None and not _part.is_empty:
                        GLACIER_BY_TILE[_i] = _part
            detail(f"  glaciers: {len(_gl):,} glacier polygons from {os.path.basename(SURFACE_ICE_PATH)}; {len(GLACIER_BY_TILE)} of {len(grid)} tiles "
                  f"touch glaciers; painted white (filament slot {GLACIER_FILAMENT})")
            del _gl, _glu

    WATER_BY_TILE = {}
    if SURFACE_WATER_PATH and OUTPUT_FORMAT == "3mf":
        if not os.path.exists(SURFACE_WATER_PATH):
            raise SystemExit(f"SURFACE_WATER_PATH not found: {SURFACE_WATER_PATH} (delete the key in the config to build without water painting)")
        with step(f"Loading surface water ({os.path.basename(SURFACE_WATER_PATH)})"):
            _wt = gpd.read_file(SURFACE_WATER_PATH).to_crs(CRS)
            _wt = _wt[_wt.geometry.notna() & ~_wt.geometry.is_empty]
            _wtu = polys_only(shapely.union_all(shapely.make_valid(_wt.geometry.values)).intersection(clip_box))
            if SIMPLIFY_MM > 0:
                _wtu = _wtu.simplify(SIMPLIFY_MM * MM_TO_M, preserve_topology=True)
            if SURFACE_WATER_MIN_WIDTH_MM > 0:            # widen only the parts narrower than this (rivers); wide lakes keep their outline
                _r = SURFACE_WATER_MIN_WIDTH_MM / 2.0 * MM_TO_M
                _narrow = _wtu.difference(_wtu.buffer(-_r).buffer(_r))
                _wtu = polys_only(_wtu.union(_narrow.buffer(_r)))
                detail(f"  surface water: parts narrower than {SURFACE_WATER_MIN_WIDTH_MM:g} mm widened to it")
            shapely.prepare(_wtu)
            for _i, _cell in grid.geometry.items():
                if _cell is not None and not _cell.is_empty and _wtu.intersects(_cell):
                    _part = polys_only(_wtu.intersection(_cell))
                    if _part is not None and not _part.is_empty:
                        WATER_BY_TILE[_i] = _part
            detail(f"  surface water: {len(_wt):,} polygons from {os.path.basename(SURFACE_WATER_PATH)}; {len(WATER_BY_TILE)} of {len(grid)} tiles "
                  f"touch water; painted filament slot {SURFACE_WATER_FILAMENT}, under the glaciers")
            del _wt, _wtu

    def load_paint_mask(path, key, what, slot, order):
        """Paint-mask polygons, reprojected, repaired, clipped and simplified once, then clipped to every tile cell."""
        if not os.path.exists(path):
            raise SystemExit(f"{key} not found: {path} (delete the key in the config to build without it)")
        with step(f"Loading {what.lower()} ({os.path.basename(path)})"):
            gdf = gpd.read_file(path).to_crs(CRS)
            gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty]
            u = polys_only(shapely.union_all(shapely.make_valid(gdf.geometry.values)).intersection(clip_box))
            if SIMPLIFY_MM > 0:
                u = u.simplify(SIMPLIFY_MM * MM_TO_M, preserve_topology=True)
            shapely.prepare(u)
            out = {}
            for i, cell in grid.geometry.items():
                if cell is not None and not cell.is_empty and u.intersects(cell):
                    part = polys_only(u.intersection(cell))
                    if not part.is_empty:
                        out[i] = part
            detail(f"  {what.lower()}: {len(gdf):,} polygons from {os.path.basename(path)}; {len(out)} of {len(grid)} tiles touch it; "
                  f"painted filament slot {slot}, {order}")
            return out

    ALLVEG_BY_TILE = {}
    if ALL_VEG_PATH and OUTPUT_FORMAT == "3mf":
        ALLVEG_BY_TILE = load_paint_mask(ALL_VEG_PATH, "ALL_VEG_PATH", "All vegetation", ALL_VEG_FILAMENT, "under forest, water and ice")
    FOREST_BY_TILE = {}
    if FOREST_PATH and OUTPUT_FORMAT == "3mf":
        FOREST_BY_TILE = load_paint_mask(FOREST_PATH, "FOREST_PATH", "Forest", FOREST_FILAMENT, "over all vegetation, under water and ice")
    gc.collect()
    # Tiles are bounded by the ocean border only: the whole grid counts as solid-to-bed (dovetails/marks can use all of it).
    # overhang_border is used only by the mounting templates, which get their own pocket placement inside it.
    tile_solid = clip_box
    real_ov = None
    if TEMPLATES_3MF:
        with step(f"Loading overhang border ({os.path.basename(OVERHANG_PATH)})"):
            real_ov = load_union(OVERHANG_PATH)
    TEMPLATE_POCKETS = None       # pockets for the templates only; None = same as the tiles'
    gc.collect()


    # ---- minimum bounding rectangles (as built: borders cut to the tile grid), for fitting a backer board ----
    with step("Measuring backer board"):
        _grid_u = grid.geometry.union_all()
        _ocean_raw = gpd.read_file(OCEAN_PATH).to_crs(CRS).geometry.union_all().intersection(_grid_u)
        _ov_raw = (gpd.read_file(OVERHANG_PATH).to_crs(CRS).geometry.union_all().intersection(_grid_u)
                   if TEMPLATES_3MF else None)
    report_min_bounding_rect("ocean_border", _ocean_raw)
    if _ov_raw is not None:
        report_min_bounding_rect("overhang_border", _ov_raw)
    del _grid_u, _ocean_raw, _ov_raw


    ID_FIELD = pick_id_field()
    TILE_TAGS = _tile_tags()
    if MARKS_ENABLED:
        detail(f"Tile ID field: {ID_FIELD!r}" if ID_FIELD else
               "Tile ID field: none found in the grid gpkg (set TILE_ID_FIELD); using row number")
        id_text_mm("0", 5.0)           # warm up matplotlib's font cache before the workers start


    MOUNT_POINTS = []
    if MOUNT_POINTS_PATH:
        if not os.path.exists(MOUNT_POINTS_PATH):
            raise SystemExit(f"MOUNT_POINTS_PATH not found: {MOUNT_POINTS_PATH} (delete the key in the config to build without mounting holes)")
        _mp = gpd.read_file(MOUNT_POINTS_PATH).to_crs(CRS).geometry
        for g in _mp:
            if g is None or g.is_empty:
                continue
            MOUNT_POINTS.extend(shapely.get_parts(g) if g.geom_type == "MultiPoint" else [g])
        MOUNT_POINTS = [p for p in MOUNT_POINTS if p.geom_type == "Point"]
        detail(f"Mounting holes: {len(MOUNT_POINTS)} points; tiles {MOUNT_HOLE_DIAMETER_MM:g} mm dia x {MOUNT_HOLE_DEPTH_MM:g} mm deep "
              f"from the back, templates {TEMPLATES_MOUNT_HOLE_DIAMETER_MM:g} mm dia all the way through")
        n_hit = sum(1 for p in MOUNT_POINTS if any(p.within(c) for c in grid.geometry if c is not None and not c.is_empty))
        if n_hit < len(MOUNT_POINTS):
            warn(f"{len(MOUNT_POINTS) - n_hit} mounting points lie outside every tile cell and are ignored")

    DOVETAIL_POCKETS = {}      # tile index -> list of pocket polygons (projected metres)
    if DOVETAIL_ENABLED:
        hl, hw, hn = DOVETAIL_LENGTH_MM / 2.0, DOVETAIL_WIDTH_MM / 2.0, DOVETAIL_WAIST_MM / 2.0
        flank = np.degrees(np.arctan2(hw - hn, hl))

        # the key itself (nominal size, a little shorter than the pocket is deep)
        # full size, plus smaller ones for edges too short for the full key
        sizes = [("full", 1.0, None)]
        for f in DOVETAIL_FALLBACK_SCALES:
            sizes.append((f"{f:g}x", float(f), None))
        key_polys, pocket_pts = {}, {}
        for name, f, _ in sizes:
            key_polys[name] = orient(Polygon(bowtie_points_mm(f)), 1.0)
            pocket_pts[name] = list(orient(key_polys[name].buffer(DOVETAIL_CLEARANCE_MM, join_style=2), 1.0).exterior.coords)[:-1]
        for stale_name in os.listdir(OUTPUT_FOLDER):                # old per-size key STLs from earlier runs
            if stale_name.startswith("dovetail_connector") and stale_name.endswith(".stl"):
                os.remove(os.path.join(OUTPUT_FOLDER, stale_name))
        def plan(ov_geom, label):
            """Place the pockets for every shared edge, inside ov_geom (the solid-to-bed border) and the ocean.
            Returns (pockets per tile, keys used per size, unplaced edge pairs, number of shared edges)."""
            fit_zone = ov_geom.intersection(ocean_union).buffer(-DOVETAIL_EDGE_MARGIN_MM * MM_TO_M, join_style=1)
            if MOUNT_POINTS:      # keep pockets (and keys) clear of the mounting holes, using the larger of the two hole sizes
                _holes = shapely.union_all(mount_circles(fit_zone.envelope.buffer(1e9), max(MOUNT_HOLE_DIAMETER_MM, TEMPLATES_MOUNT_HOLE_DIAMETER_MM)))
                fit_zone = fit_zone.difference(_holes.buffer(DOVETAIL_EDGE_MARGIN_MM * MM_TO_M, join_style=1))
            shapely.prepare(fit_zone)
            # Where a shared edge ends for centering purposes: the edge is cut off at the solid border passed in
            # (the ocean border for tiles, overhang border for templates). Not eroded: this is the true end of the edge.
            solid_zone = ov_geom.intersection(ocean_union).buffer(0.02 * MM_TO_M)
            shapely.prepare(solid_zone)

            geoms = list(grid.geometry)
            labels = list(grid.index)
            tree = shapely.STRtree(geoms)
            tol = 0.02 * MM_TO_M
            pockets = {lab: [] for lab in labels}
            n_edges = 0
            n_used = {name: 0 for name, _, _ in sizes}
            unplaced = []
            for p, gi in progress_iter(list(enumerate(geoms)), label):
                if gi is None or gi.is_empty:
                    continue
                for q in sorted(int(x) for x in tree.query(gi.buffer(tol))):
                    gj = geoms[q]
                    if q <= p or gj is None or gj.is_empty:
                        continue
                    near = gi.boundary.intersection(gj.buffer(tol))
                    lines = [l for l in _line_parts(near) if l.length > 1.0 * MM_TO_M]
                    if not lines:
                        continue                                    # corner contact only
                    n_edges += 1
                    solid_parts = _line_parts(linemerge(lines).intersection(solid_zone))
                    if not solid_parts:
                        unplaced.append((tile_label(labels[p]), tile_label(labels[q])))
                        continue
                    parts = sorted(_line_parts(linemerge(solid_parts)), key=lambda g: -g.length)
                    pair_area = shapely.union_all([gi.buffer(tol), gj.buffer(tol)])
                    # centred full, centred 2nd size, off-centre full, off-centre 2nd size; then each further
                    # (smaller) size is a last resort: centred first, then off-centre
                    attempts = ([(True, z) for z in sizes[:2]] + [(False, z) for z in sizes[:2]] +
                                [(c, z) for z in sizes[2:] for c in (True, False)])
                    # long usable edge: two full keys, one near each end (inset a fraction of the usable length)
                    if DOVETAIL_TWO_KEY_INSET is not None and parts:
                        name0, f0, _ = sizes[0]
                        line0 = parts[0]
                        if line0.length / MM_TO_M > DOVETAIL_TWO_KEY_RATIO * f0 * DOVETAIL_WIDTH_MM:
                            two = [find_dovetail_spot(line0, pair_area, fit_zone, pocket_pts[name0],
                                                      f0 * DOVETAIL_WIDTH_MM, True, fr)
                                   for fr in (DOVETAIL_TWO_KEY_INSET, 1.0 - DOVETAIL_TWO_KEY_INSET)]
                            if all(sp is not None for sp in two):
                                for sp in two:
                                    pockets[labels[p]].append(sp)
                                    pockets[labels[q]].append(sp)
                                n_used[name0] += 2
                                continue                            # else: fall through to the single-key logic
                    spot = used = None
                    for center_only, (name, f, _) in attempts:
                        for line in parts:
                            spot = find_dovetail_spot(line, pair_area, fit_zone, pocket_pts[name],
                                                      f * DOVETAIL_WIDTH_MM, center_only)
                            if spot is not None:
                                used = name
                                break
                        if spot is not None:
                            break
                    if spot is None:
                        unplaced.append((tile_label(labels[p]), tile_label(labels[q])))
                        continue
                    pockets[labels[p]].append(spot)
                    pockets[labels[q]].append(spot)
                    n_used[used] += 1
            return pockets, n_used, unplaced, n_edges

        DOVETAIL_POCKETS, n_used, unplaced, n_edges = plan(tile_solid, "Placing dovetails")
        if real_ov is not None and TEMPLATES_DOVETAILS:
            TEMPLATE_POCKETS, t_used, t_unplaced, t_edges = plan(real_ov, "Template dovetails")
            detail(f"Template pockets (overhang border): {sum(t_used.values())} of {t_edges} shared edges, "
                  f"{t_used['full']} full-size, {sum(t_used.values()) - t_used['full']} smaller")
            if t_unplaced:
                warn("no template dovetail fits between " + ", ".join(f"{a}/{b}" for a, b in t_unplaced))
        def _warn_collisions(pocket_map, diameter_mm, what):
            """Warn for every mounting hole (of the given diameter) that overlaps a bow-tie pocket."""
            r = diameter_mm / 2.0 * MM_TO_M
            hits = []
            for k, p in enumerate(MOUNT_POINTS):
                c = p.buffer(r, quad_segs=32)
                for idx, polys in pocket_map.items():
                    if any(c.intersects(pk) for pk in polys):
                        hits.append(f"point #{k + 1} ({p.x:.1f}, {p.y:.1f}) / {TILE_TAGS[idx]}")
            if hits:
                warn(f"{len(hits)} mounting hole(s) collide with a bow-tie pocket in the {what}: " + "; ".join(hits))
        if MOUNT_POINTS:
            _warn_collisions(DOVETAIL_POCKETS, MOUNT_HOLE_DIAMETER_MM, "tiles")
            if TEMPLATES_3MF and TEMPLATES_DOVETAILS:
                _warn_collisions(TEMPLATE_POCKETS if TEMPLATE_POCKETS is not None else DOVETAIL_POCKETS,
                                 TEMPLATES_MOUNT_HOLE_DIAMETER_MM, "templates")
        n_placed = sum(n_used.values())
        info(f"  {n_placed} of {n_edges} shared edges keyed ({n_used['full']} full-size keys)")
        detail(f"  keys: {DOVETAIL_WIDTH_MM:g} mm ends, {DOVETAIL_WAIST_MM:g} mm waist, {flank:.1f} deg flanks")
        key_groups = [(f"dovetail_key_{name}", trimesh.creation.extrude_polygon(
                           key_polys[name], height=DOVETAIL_HEIGHT_MM - DOVETAIL_HEIGHT_CLEARANCE_MM), n_used[name])
                      for name, _, _ in sizes if n_used[name] > 0]
        if TEMPLATES_3MF and TEMPLATES_DOVETAILS:      # keys for the layout templates: as many as the template pockets, as thick as the template
            tpl_counts = t_used if TEMPLATE_POCKETS is not None else n_used
            TEMPLATE_KEY_GROUPS = [(f"template_key_{name}", trimesh.creation.extrude_polygon(
                                        key_polys[name], height=TEMPLATES_HEIGHT_MM), tpl_counts[name])
                                   for name, _, _ in sizes if tpl_counts[name] > 0]
        keys_path = os.path.join(OUTPUT_FOLDER, DOVETAIL_KEYS_FILE)
        if key_groups:
            n_kp = write_keys_project(keys_path, key_groups)
            detail(f"  keys to print (one file, {n_placed} keys on {n_kp} plate(s)): {keys_path}")
            for name, _, _ in sizes[1:]:
                if n_used[name]:
                    detail(f"    includes {n_used[name]} keys at {name} size (same thickness)")
        elif os.path.exists(keys_path):
            os.remove(keys_path)
        if unplaced:
            warn("no dovetail fits between " + ", ".join(f"{a}/{b}" for a, b in unplaced))


    # ---------------------------------------------------------------- run
    state = {k: globals()[k] for k in _STATE_KEYS}
    indices = [i for i in grid.index if not (RESUME and output_exists(os.path.join(OUTPUT_FOLDER, TILE_TAGS[i])))]
    counts = {"ok": 0, "exists": len(grid.index) - len(indices), "skip": 0, "fail": 0}
    failed = []

    def make_report(counts, failed):
        def report(res):
            status, tag, text, warns, details = res
            counts[status] += 1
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
    FIT_SIG_PATH = OUTPUT_FOLDER + ".fit.sig"
    fit_sig = plate_fit_signature()
    fit_stale = True
    if os.path.exists(FIT_SIG_PATH):
        with open(FIT_SIG_PATH) as fh:
            fit_stale = fh.read() != fit_sig
    pre_existing = [i for i in grid.index if i not in set(indices)]

    info(f"Building {len(indices)} tiles" + (f" ({counts['exists']} already built)" if counts["exists"] else "")
         + (f" on {N_WORKERS} workers" if N_WORKERS > 1 and indices else ""))
    t_tiles = time.time()
    if indices:
        run_jobs(process_tile, indices, "Tiles", "building", state, make_report(counts, failed))
        info(f"  {counts['ok']} built" + (f", {counts['skip']} skipped (nothing to build)" if counts["skip"] else "")
             + (f", {counts['fail']} FAILED ({', '.join(failed)})" if counts["fail"] else "")
             + f" in {_fmt_dur(time.time() - t_tiles)}")

    refit_failed = []
    if OUTPUT_FORMAT == "3mf" and fit_stale and pre_existing:
        info(f"Re-fitting {len(pre_existing)} existing tiles to their plates (template or plate settings changed)")
        rc = {"ok": 0, "exists": 0, "skip": 0, "fail": 0}
        t_fit = time.time()
        run_jobs(refit_tile, pre_existing, "Re-fitting", "re-fitting", state, make_report(rc, refit_failed))
        info(f"  {rc['ok']} re-fitted" + (f", {rc['fail']} FAILED ({', '.join(refit_failed)})" if rc["fail"] else "")
             + f" in {_fmt_dur(time.time() - t_fit)}")
    if not refit_failed:
        with open(FIT_SIG_PATH, "w") as fh:
            fh.write(fit_sig)

    build_templates(real_ov, TEMPLATE_POCKETS if TEMPLATE_POCKETS is not None else DOVETAIL_POCKETS)
    info(f"\nDone in {_fmt_dur(time.time() - t_run)}."
         + (f" {counts['fail']} tile(s) failed: {', '.join(failed)}" if counts["fail"] else ""))


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
