"""Where things go before anything is built: do the tiles fit on the printer's plate, and where the bow-tie connectors between them sit.

Used by the tiler, the prep stages and the app's map, so nothing here prints: callers pass warn."""
import json
import os
import zipfile
from pathlib import Path
from typing import NamedTuple

import geopandas as gpd
import numpy as np
import shapely
from shapely import affinity
from shapely.geometry import Polygon, box
from shapely.geometry.polygon import orient
from shapely.ops import linemerge


def _silent(_msg):
    pass


# ---------------------------------------------------------------- outline
def grid_clip_box(cfg, bounds):
    """The area the tiler looks at: the tile grid with some room around it."""
    x0, y0, x1, y1 = bounds
    clip_m = (cfg.BASE_MM + 12.0) * cfg.MM_TO_M
    return box(x0 - clip_m, y0 - clip_m, x1 + clip_m, y1 + clip_m)


def load_outline(cfg, path, clip_box=None):
    """Read, reproject, clip to the grid extent once (if given), then simplify."""
    g = gpd.read_file(path).to_crs(cfg.CRS).geometry.union_all()
    if clip_box is not None:
        g = g.intersection(clip_box)
    if cfg.SIMPLIFY_MM > 0:
        g = g.simplify(cfg.SIMPLIFY_MM * cfg.MM_TO_M, preserve_topology=True)
    return g


def load_mount_points(cfg):
    """Points of MOUNT_POINTS_PATH, multipoints taken apart."""
    points = []
    for g in gpd.read_file(cfg.MOUNT_POINTS_PATH).to_crs(cfg.CRS).geometry:
        if g is None or g.is_empty:
            continue
        points.extend(shapely.get_parts(g) if g.geom_type == "MultiPoint" else [g])
    return [p for p in points if p.geom_type == "Point"]


BULLNOSE_ANGLE_DEG = 45.0   # the bullnose arc meets the flat top and bottom at this angle (45 -> R = BASE_MM / sqrt(2))


def bullnose_levels(cfg, angle_deg=BULLNOSE_ANGLE_DEG):
    """Full bullnose on a wall of height H = BASE_MM: one circular arc centred at mid-height (H/2), whose apex touches the
    border at z = H/2. It meets the flat top and the flat bottom at `angle_deg` to the horizontal, so
    R = (H/2) / sin(90 - angle) (45 deg -> R = H / sqrt(2)); the arc reaches both flats d_c = R (1 - cos(90 - angle)) inward.
    The arc is divided into equal angular steps: BULLNOSE_ROWS rows across the whole bullnose, half above and half below mid-height
    (an odd count is rounded up to the next even number).
    Returns (R, d_c, d): the row breakpoints d (mm inward from the border, d[0] = 0, d[-1] = d_c)."""
    if not (0.0 < angle_deg < 90.0):
        raise ValueError("BULLNOSE_ANGLE_DEG must be in (0, 90)")
    phi = np.radians(90.0 - angle_deg)                  # radius direction above horizontal where the arc meets a flat
    R = (cfg.BASE_MM / 2.0) / np.sin(phi)
    d_c = R * (1.0 - np.cos(phi))
    n = max(1, -(-int(cfg.BULLNOSE_ROWS) // 2))             # rows per half
    d = R * (1.0 - np.cos(np.linspace(0.0, phi, n + 1)))
    d[-1] = d_c
    return R, d_c, d


# ---------------------------------------------------------------- the template's settings
def read_template_raw(template, warn=_silent):
    """Raw bytes of Metadata/project_settings.config from a template 3MF; None if there is no usable template."""
    if not (template and os.path.exists(template)):
        return None
    try:
        with zipfile.ZipFile(template) as tz:
            return tz.read("Metadata/project_settings.config")
    except Exception as e:
        warn(f"could not read project_settings.config from {os.path.basename(template)} ({e!r})")
        return None


def parse_template_settings(raw, warn=_silent):
    """The settings as a dict, or {} if they can't be parsed. The raw bytes are still copied into the project either way,
    so a parse problem only means the script can't read values from the template (defaults are used)."""
    if raw is None:
        return {}
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except Exception as e:
        warn(f"could not parse the template's project settings ({e!r}); copying them unchanged, "
             f"prime tower / bed size / layer limits fall back to the script's values")
        return {}


def _tpl_values(tpl, key):
    """All numeric values of a template setting (per-extruder settings are lists); [] if missing or non-numeric."""
    v = tpl.get(key)
    out = []
    for x in (v if isinstance(v, list) else [v]):
        try:
            out.append(float(x))
        except (TypeError, ValueError):
            pass
    return out


def template_bed_size(tpl, default_w, default_d):
    """Bed size from the template's printable_area (e.g. ["0x0","350x0","350x320","0x320"]); falls back to the defaults."""
    try:
        pts = [tuple(float(c) for c in str(q).lower().split("x")) for q in tpl["printable_area"]]
        return (max(x for x, _ in pts) - min(x for x, _ in pts), max(y for _, y in pts) - min(y for _, y in pts))
    except Exception:
        return default_w, default_d


EXCLUDE_GAP_MM = 1.0           # what is put on a plate keeps this far from the part the printer keeps for itself


def template_exclude(tpl):
    """The part of the plate the printer keeps for itself (bed_exclude_area; X1 and P1: 18 x 28 mm front left), a polygon in plate mm;
    empty if there is none."""
    try:
        pts = [tuple(float(c) for c in str(q).lower().split("x")) for q in (tpl or {}).get("bed_exclude_area") or []]
        p = shapely.make_valid(Polygon(pts)) if len(pts) >= 3 else Polygon()
    except Exception:
        return Polygon()
    return p if p.area > 0 else Polygon()


def exclude_tag(tpl):
    """For signatures: () if the template keeps no part of the plate, so those of other printers stay as they were."""
    no_go = template_exclude(tpl)
    return () if no_go.is_empty else (("bed-exclude-v1", no_go.wkt),)


def clear_shift(footprints, no_go, limits, step):
    """Smallest (dx, dy), in steps of `step` mm, that moves all footprints together clear of no_go (EXCLUDE_GAP_MM away) while they stay
    within limits (x0, y0, x1, y1); (0, 0) if they are clear already, None if no shift does it."""
    if no_go.is_empty or not footprints:
        return 0.0, 0.0
    obs = no_go.buffer(EXCLUDE_GAP_MM, join_style=2)
    items = shapely.union_all(footprints)
    if not items.intersects(obs):
        return 0.0, 0.0
    bx0, by0, bx1, by1 = items.bounds
    x0, y0, x1, y1 = limits
    dxv = np.concatenate([np.arange(0.0, x1 - bx1 + 1e-9, step), -np.arange(step, bx0 - x0 + 1e-9, step)])
    dyv = np.concatenate([np.arange(0.0, y1 - by1 + 1e-9, step), -np.arange(step, by0 - y0 + 1e-9, step)])
    if not (len(dxv) and len(dyv)):
        return None
    DX, DY = (a.ravel() for a in np.meshgrid(dxv, dyv))
    order = np.lexsort((np.abs(DX) + np.abs(DY), np.hypot(DX, DY)))
    shapely.prepare(items)
    for k in order:                                       # the obstacle moved by -s == the items moved by +s
        if not items.intersects(affinity.translate(obs, -DX[k], -DY[k])):
            return float(DX[k]), float(DY[k])
    return None


def zone_limits(cfg, bed_w, bed_d, tiles=True):
    """(x0, y0, x1, y1) on the plate that what is put there stays within: the dual-nozzle zone for tiles, else the bed."""
    if not tiles:
        return 0.0, 0.0, bed_w, bed_d
    x0, x1 = dual_zone_x(cfg, bed_w)
    return x0, (bed_d - cfg.DUAL_D_MM) / 2.0, x1, (bed_d + cfg.DUAL_D_MM) / 2.0


# ---------------------------------------------------------------- plate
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


def dual_zone_x(cfg, bed_w):
    """(left, right) edge of the dual-nozzle zone on the plate: centred on the bed unless DUAL_X_MM says where it starts."""
    if cfg.DUAL_X_MM is None:
        return (bed_w - cfg.DUAL_W_MM) / 2.0, (bed_w + cfg.DUAL_W_MM) / 2.0
    return cfg.DUAL_X_MM, cfg.DUAL_X_MM + cfg.DUAL_W_MM


RIB_TOWER_MM = 60.0                # room for a ribbed prime tower: in the Saving mode 7 filaments in a 0.08 mm layer (it is up to 56 mm wide then) ...
RIB_TOWER_MM3 = 30.0               # ... in the Default one 5, if each needs this much (filament_prime_volume). Measured in Studio 02.09.02


PRUSA_TOWER_MM, PRUSA_TOWER_BRIM_MM = 60.0, 2.0      # PrusaSlicer's default wipe tower width and brim: no settings of its own are in the files to read


def read_prusa_config(path):
    """{key: text} of a PrusaSlicer config (File > Export > Export Config: lines `key = value`); {} without one."""
    if not path:
        return {}
    out = {}
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        key, eq, value = line.partition("=")
        if eq and not line.lstrip().startswith("#"):
            out[key.strip()] = value.strip()
    return out


def prusa_list(conf, key):
    """A list setting of a PrusaSlicer config: texts are split at ';' (colours), numbers at ','."""
    value = conf.get(key, "")
    return [v.strip() for v in value.split(";" if ";" in value or value.startswith("#") else ",") if v.strip()]


def prusa_colours(conf):
    """The colour of each tool ("#rrggbb"): the extruder's own if it has one, else its filament's; [] if it doesn't say."""
    filament, extruder = prusa_list(conf, "filament_colour"), prusa_list(conf, "extruder_colour")
    n = max(len(filament), len(extruder))
    return [(extruder[i] if i < len(extruder) and len(extruder[i]) == 7 else filament[i] if i < len(filament) else "#808080")[:7] for i in range(n)]


def prusa_tools(conf):
    """How many tools (extruders or tool heads) a PrusaSlicer config has; None if it doesn't say."""
    return len(prusa_list(conf, "nozzle_diameter")) or None


def tower_box(cfg, tpl):
    """(width, depth, brim) in mm of the prime tower to make room for; None if the template has none or it stays where the template has it.
    PrusaSlicer (no template): its wipe tower, as its config says (PRUSA_CONFIG), else its default one."""
    if getattr(cfg, "SLICER", "bambu") == "prusa":
        conf = read_prusa_config(getattr(cfg, "PRUSA_CONFIG", None))
        if not cfg.PRIME_TOWER_AUTOPLACE or conf.get("wipe_tower", "1") == "0":
            return None
        w, brim = float(conf.get("wipe_tower_width") or PRUSA_TOWER_MM), float(conf.get("wipe_tower_brim_width") or PRUSA_TOWER_BRIM_MM)
        return w, max(cfg.PRIME_TOWER_DEPTH_MM, w), brim
    if not (cfg.PRIME_TOWER_AUTOPLACE and tpl) or str(tpl.get("enable_prime_tower", "1")).lower() in ("0", "false"):
        return None
    w = (_tpl_values(tpl, "prime_tower_width") or [35.0])[0]
    if str(tpl.get("prime_tower_rib_wall", "0")).lower() in ("1", "true"):      # Studio ignores the width then: as big as the filaments need it
        volume = 0.0 if tpl.get("prime_volume_mode") == "Saving" else max(_tpl_values(tpl, "filament_prime_volume") or [RIB_TOWER_MM3])
        w = max(w, RIB_TOWER_MM, round(RIB_TOWER_MM * (volume / RIB_TOWER_MM3) ** 0.5, 1))
    brim = max((_tpl_values(tpl, "prime_tower_brim_width") or [3.0])[0], 3.0)   # template uses -1 for "auto" brim; assume >= 3 mm
    return w, max(cfg.PRIME_TOWER_DEPTH_MM, w), brim


def find_prime_tower_spot(cfg, footprints, bed_w, bed_d, w, d, clearance, movable=(), no_go=None):
    """Lower-left corner (plate-local mm) of a w x d prime-tower box (clearance = brim + gap) inside the dual-nozzle zone that stays clear of every
    footprint polygon, as near as possible to PRIME_TOWER_CORNER. footprints[k] with k in `movable` (the tiles) may be slid sideways, staying
    inside the dual-nozzle zone, if that is the only way to clear the tower; the smallest such shift is used. no_go (template_exclude): the
    part of the plate the printer keeps for itself; neither the tower nor a shifted tile goes there.
    Returns (x, y, dx, dy, clear): tower corner and the shift to apply to the movable footprints. If nothing is clear, returns the spot
    farthest from the footprints with no shift, and clear is False."""
    dual_x0, dual_x1 = dual_zone_x(cfg, bed_w)
    zx0, zx1 = dual_x0 + cfg.PLATE_MARGIN_MM, dual_x1 - cfg.PLATE_MARGIN_MM
    zy0, zy1 = cfg.PLATE_MARGIN_MM, cfg.DUAL_D_MM - cfg.PLATE_MARGIN_MM
    xs = np.arange(zx0, zx1 - w + 1e-6, 2.5)
    ys = np.arange(zy0, zy1 - d + 1e-6, 2.5)
    if len(xs) == 0 or len(ys) == 0:
        return zx0, zy0, 0.0, 0.0, True              # as before: no word about a zone smaller than the tower
    X, Y = np.meshgrid(xs, ys)
    boxes = shapely.box(X, Y, X + w, Y + d)
    mov = [f for k, f in enumerate(footprints) if k in movable]
    fix = [f for k, f in enumerate(footprints) if k not in movable]
    obs_mov = shapely.union_all(mov).buffer(clearance) if mov else Polygon()
    obs_fix = shapely.union_all(fix).buffer(clearance) if fix else Polygon()
    no_go = Polygon() if no_go is None else no_go
    if not no_go.is_empty:
        obs_fix = obs_fix.union(no_go.buffer(EXCLUDE_GAP_MM, join_style=2))
    shapely.prepare(obs_mov)
    shapely.prepare(obs_fix)
    right, rear = "right" in cfg.PRIME_TOWER_CORNER, "rear" in cfg.PRIME_TOWER_CORNER
    cx, cy = (zx1 if right else zx0), (zy1 if rear else zy0)
    dist = np.hypot((X + (w if right else 0.0)) - cx, (Y + (d if rear else 0.0)) - cy)

    # candidate tile shifts: none first, then growing in length; limited so the tile stays inside the dual-nozzle zone
    shifts = [(0.0, 0.0)]
    if cfg.TILE_SHIFT_FOR_TOWER and mov:
        bx0, by0, bx1, by1 = shapely.total_bounds(shapely.union_all(mov))
        lim_x0, lim_x1 = dual_x0 - bx0, dual_x1 - bx1     # allowed dx range (<= 0 .. >= 0)
        lim_y0, lim_y1 = (bed_d - cfg.DUAL_D_MM) / 2.0 - by0, (bed_d + cfg.DUAL_D_MM) / 2.0 - by1
        st = cfg.TILE_SHIFT_STEP_MM
        dxv = sorted({round(v, 6) for v in list(np.arange(0.0, lim_x1 + 1e-9, st)) + list(-np.arange(0.0, -lim_x0 + 1e-9, st))})
        dyv = sorted({round(v, 6) for v in list(np.arange(0.0, lim_y1 + 1e-9, st)) + list(-np.arange(0.0, -lim_y0 + 1e-9, st))})
        cand = [(dx, dy) for dx in dxv for dy in dyv if (dx, dy) != (0.0, 0.0)]
        cand.sort(key=lambda t: (np.hypot(*t), abs(t[0]) + abs(t[1])))
        shifts += cand
        # A box is clear of a convex shape if it lies beyond one of its sides, and the spot farthest out to any side is a corner of the zone.
        # So a shift that leaves no corner clear leaves nothing clear, and needs no look at the thousands of other spots
        if shapely.convex_hull(obs_mov).area - obs_mov.area <= 1e-9 * obs_mov.area:
            s = np.array(shifts)
            cx0, cy0 = (a[np.ix_([0, -1], [0, -1])].ravel()[None, :] - s[:, [k]] for k, a in enumerate((X, Y)))
            some = ~shapely.intersects(shapely.box(cx0, cy0, cx0 + w, cy0 + d), obs_mov).all(axis=1)
            shifts = [shift for shift, ok in zip(shifts, some) if ok]
    if mov and not no_go.is_empty:                        # a shift that puts a tile where the printer keeps the plate for itself is none
        tiles, keep = shapely.union_all(mov), no_go.buffer(EXCLUDE_GAP_MM, join_style=2)
        shapely.prepare(tiles)
        shifts = [(dx, dy) for dx, dy in shifts if (dx, dy) == (0.0, 0.0) or not tiles.intersects(affinity.translate(keep, -dx, -dy))]
    hit_fix = shapely.intersects(boxes, obs_fix)
    for dx, dy in shifts:
        hit = hit_fix.copy()
        if mov:
            hit |= shapely.intersects(shapely.box(X - dx, Y - dy, X - dx + w, Y - dy + d), obs_mov)   # tile moved by +s == tower moved by -s
        clear = ~hit
        if clear.any():
            k = np.argmin(np.where(clear, dist, np.inf))
            return float(X.flat[k]), float(Y.flat[k]), float(dx), float(dy), True
    obstacle = shapely.union_all(footprints) if footprints else Polygon()
    k = np.argmax(shapely.distance(boxes, obstacle))
    return float(X.flat[k]), float(Y.flat[k]), 0.0, 0.0, False


# ---------------------------------------------------------------- bow-tie connectors
def mount_circles(cfg, points, footprint, diameter_mm):
    """Circles (projected metres) of the given diameter around every one of the points that touches `footprint`."""
    if not points or diameter_mm <= 0:
        return []
    r = diameter_mm / 2.0 * cfg.MM_TO_M
    out = []
    for p in points:
        c = p.buffer(r, quad_segs=32)
        if footprint.intersects(c):
            out.append(c)
    return out


class Bowtie(NamedTuple):
    """The connectors as the prep stage is told to make them, in mm on the print."""
    width: float                   # at the two ends
    waist: float                   # at the seam
    length: float                  # across the seam, half in each tile
    wall: float                    # least plastic between a pocket and the edge of the map
    clearance: float = 0.0         # the pocket is this much larger than the key on every side
    smaller: tuple = (0.5, 0.25)   # sizes to try in turn where the full one doesn't fit
    two_from: float = 5.0          # edges longer than this x the width get two; 0 = never
    two_inset: float = 0.25        # these sit this part of the edge in from its ends


def bowtie_points_mm(b, f=1.0):
    """Double dovetail outline in mm (scaled by f): u along the key axis (across the seam), v along the seam."""
    hl, hw, hn = f * b.length / 2.0, f * b.width / 2.0, f * b.waist / 2.0
    return [(-hl, -hw), (-hl, hw), (0.0, hn), (hl, hw), (hl, -hw), (0.0, -hn)]


def _line_parts(g):
    if g.is_empty:
        return []
    if g.geom_type == "LineString":
        return [g]
    if hasattr(g, "geoms"):
        return [l for part in g.geoms for l in _line_parts(part)]
    return []


def _find_spot(line, pair_area, fit_zone, pocket_pts, width_mm, mm, center_only=False, frac=0.5):
    """Where the pocket fits, as a function that puts points in mm on the map there, or None. At the middle of `line` (the solid part of a shared
    edge); only if it doesn't fit there does it search outward along the line for the closest spot where it does."""
    L = line.length
    half_m = (width_mm / 2.0) * mm
    step = 1.0 * mm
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

            def put(points, c=c, n=n, t=t):
                return orient(Polygon([(c.x + (u * n[0] + v * t[0]) * mm, c.y + (u * n[1] + v * t[1]) * mm) for u, v in points]), 1.0)
            poly = put(pocket_pts)
            if fit_zone.contains(poly) and pair_area.contains(poly):
                return put
    return None


def _grown(polygon, by):
    return polygon.buffer(by, join_style=2) if by else polygon


class Connector(NamedTuple):
    shape: Polygon                 # outline of the key, on the map
    size: str                      # full, 0.5x, ...
    rows: tuple                    # the two rows of the grid it joins


def place_bowties(mm, b, grid, border, each=iter):
    """A connector, or two, for every edge that two cells of the grid share, inside the outermost border. mm: how long that is on the map;
    b: Bowtie; each = progress bar. Returns ([Connector], pairs of rows where none fits, number of shared edges)."""
    sizes = [("full", 1.0)] + [(f"{f:g}x", float(f)) for f in b.smaller]
    keys = {name: bowtie_points_mm(b, f) for name, f in sizes}
    pockets = {name: list(orient(_grown(orient(Polygon(p), 1.0), b.clearance), 1.0).exterior.coords)[:-1] for name, p in keys.items()}
    fit_zone = border.buffer(-b.wall * mm, join_style=1)
    shapely.prepare(fit_zone)
    solid_zone = border.buffer(0.02 * mm)                   # where a shared edge ends, for centring: not eroded, this is its true end
    shapely.prepare(solid_zone)

    geoms, labels = list(grid.geometry), list(grid.index)
    tree = shapely.STRtree(geoms)
    tol = 0.02 * mm
    found, unplaced, n_edges = [], [], 0
    for p, gi in each(list(enumerate(geoms))):
        if gi is None or gi.is_empty:
            continue
        for q in sorted(int(x) for x in tree.query(gi.buffer(tol))):
            gj = geoms[q]
            if q <= p or gj is None or gj.is_empty:
                continue
            rows = labels[p], labels[q]
            near = gi.boundary.intersection(gj.buffer(tol))
            lines = [l for l in _line_parts(near) if l.length > 1.0 * mm]
            if not lines:
                continue                                    # corner contact only
            n_edges += 1
            solid_parts = _line_parts(linemerge(lines).intersection(solid_zone))
            if not solid_parts:
                unplaced.append(rows)
                continue
            parts = sorted(_line_parts(linemerge(solid_parts)), key=lambda g: -g.length)
            pair_area = shapely.union_all([gi.buffer(tol), gj.buffer(tol)])
            # long usable edge: two full keys, one near each end (inset a fraction of the usable length)
            if b.two_from and parts and parts[0].length / mm > b.two_from * b.width:
                two = [_find_spot(parts[0], pair_area, fit_zone, pockets["full"], b.width, mm, True, fr) for fr in (b.two_inset, 1.0 - b.two_inset)]
                if all(two):
                    found += [Connector(put(keys["full"]), "full", rows) for put in two]
                    continue                                # else: fall through to the single-key logic
            # centred full, centred 2nd size, off-centre full, off-centre 2nd size; then each further
            # (smaller) size is a last resort: centred first, then off-centre
            attempts = ([(True, z) for z in sizes[:2]] + [(False, z) for z in sizes[:2]] +
                        [(c, z) for z in sizes[2:] for c in (True, False)])
            for center_only, (name, f) in attempts:
                put = next((s for line in parts if (s := _find_spot(line, pair_area, fit_zone, pockets[name], f * b.width, mm, center_only))), None)
                if put:
                    found.append(Connector(put(keys[name]), name, rows))
                    break
            else:
                unplaced.append(rows)
    return found, unplaced, n_edges


def load_bowties(cfg):
    """Polygons of BOWTIES_PATH, one for each connector: the outline of its key on the map, the prep stage's or drawn by hand."""
    g = gpd.read_file(cfg.BOWTIES_PATH).to_crs(cfg.CRS).geometry
    return [p for geom in g if geom is not None and not geom.is_empty for part in shapely.get_parts(geom)
            for p in shapely.get_parts(_polys(shapely.make_valid(part))) if p.area > 0]


def bowtie_pockets(cfg, grid, keys):
    """({row of the grid: [pockets in its tile]}, the keys that join tiles, those that don't). A pocket is the key plus the clearance."""
    pockets, used, lone = {i: [] for i in grid.index}, [], []
    cells = {i: c for i, c in grid.geometry.items() if c is not None and not c.is_empty}
    for key in keys:
        rows = [i for i, c in cells.items() if c.intersects(key) and c.intersection(key).area > 0.02 * key.area]        # less than that is no hold
        (used if len(rows) > 1 else lone).append(key)
        if len(rows) > 1:
            pocket = _grown(key, cfg.DOVETAIL_CLEARANCE_MM * cfg.MM_TO_M)
            for i in rows:
                pockets[i].append(pocket)
    return pockets, used, lone


def _upright(polygon, mm):
    """The polygon in mm, its middle at 0, 0 and the tightest rectangle around it along x and y."""
    xy = shapely.get_coordinates(polygon)
    a, b = shapely.get_coordinates(shapely.minimum_rotated_rectangle(polygon))[:2]
    t = (b - a) / np.hypot(*(b - a))
    flat = shapely.Polygon((xy - xy[0]) @ np.array([[t[0], -t[1]], [t[1], t[0]]]) / mm)
    x0, y0, x1, y1 = flat.bounds
    return orient(affinity.translate(flat, -(x0 + x1) / 2, -(y0 + y1) / 2), 1.0)


def key_shapes(cfg, keys):
    """[[outline in mm, how many of them]]: the different keys to print, the most frequent first. The same shape at another angle is the same key."""
    out = []
    for key in keys:
        shape = _upright(key, cfg.MM_TO_M)
        turned = [shape] + [affinity.rotate(shape, a, origin=(0, 0)) for a in (90, 180, 270)]
        same = next((kind for kind in out if any(kind[0].symmetric_difference(s).area < 0.01 * shape.area for s in turned)), None)
        if same:
            same[1] += 1
        else:
            out.append([shape, 1])
    return sorted(out, key=lambda kind: -kind[1])


# ---------------------------------------------------------------- the rounded edge where the cells end too soon
EDGE_TOL_MM = 0.05             # cells drawn along the outermost border may miss it by this much
EDGE_EXTRA_MM = 1.0            # an area reaches this far past the rounded edge, so only the tile outline itself cuts there


def _polys(g):
    """Only the polygons of an overlay's result: lines and points left where shapes touch upset the next one."""
    return shapely.union_all([p for part in shapely.get_parts(g) for p in shapely.get_parts(part) if p.geom_type == "Polygon" and p.area > 0])


def _thick(g, width):
    """The parts of g that are wider than this somewhere."""
    return shapely.union_all([p for p in shapely.get_parts(_polys(g)) if not p.buffer(-width / 2).is_empty])


def _beside(seam_end, back, cell):
    """The side of the line from back through seam_end, going on past it, where the cell is: a large rectangle."""
    e, t = np.array(seam_end), np.array(seam_end) - np.array(back)
    size = np.hypot(*t)
    n = np.array([-t[1], t[0]])
    c = shapely.Point(seam_end).buffer(size).intersection(cell).centroid
    if not c.is_empty and np.dot([c.x - e[0], c.y - e[1]], n) < 0:
        n = -n
    return Polygon([e - 50 * t, e + 50 * t, e + 50 * t + 50 * n, e - 50 * t + 50 * n])


def _share(cfg, overlap, a, b):
    """The part of the overlap that goes to cell a: the edge between a and b simply goes on, straight. All of it if they share no edge."""
    mm = cfg.MM_TO_M
    tol = 0.02 * mm
    near = a.boundary.intersection(b.buffer(tol))
    lines = _line_parts(near)
    lines = [l for l in (_line_parts(linemerge(lines)) if len(lines) > 1 else lines) if l.length > 4 * tol]
    mine = []
    for part in shapely.get_parts(overlap):
        ends = []
        for line in lines:
            back = min(1.0 * mm, line.length / 2)
            for l in (line, shapely.reverse(line)):
                # a little before the end: there the line already follows the corner
                ends.append((shapely.Point(l.coords[0]).distance(part), l.interpolate(1.5 * tol).coords[0], l.interpolate(1.5 * tol + back).coords[0]))
        gap, end, back = min(ends, default=(np.inf, None, None))
        mine.append(_polys(part.intersection(_beside(end, back, a))) if gap < 2 * EDGE_EXTRA_MM * mm else part)
    return shapely.union_all(mine)


def tile_areas(cfg, grid, border):
    """{row of the grid: the area its tile may fill}: the cell itself and, where it ends too close to the outermost border for the rounded edge
    (bullnose), the room for that edge. Edges shared with another tile stay where they are. Cells that reach far enough are returned as they are."""
    areas = dict(grid.geometry.items())
    if not cfg.BULLNOSE_ENABLED:
        return areas
    mm = cfg.MM_TO_M
    reach, tol = bullnose_levels(cfg)[1] * mm, EDGE_TOL_MM * mm
    sea = {i: c.intersection(border) for i, c in areas.items() if c is not None and not c.is_empty}
    sea = {i: g for i, g in sea.items() if g.area > 0}                  # the others have no tile
    if not sea:
        return areas
    cells = shapely.union_all([areas[i] for i in sea])
    unprinted = border.difference(cells).buffer(-tol, join_style=2).buffer(tol, join_style=2)      # the map goes on there, so a tile ends straight at its cell
    inside = shapely.union_all([border.buffer(-tol), cells])
    lost = _thick(border.buffer(reach, join_style=1).difference(inside).difference(unprinted.buffer(reach + tol)), 2 * tol)
    if lost.is_empty:
        return areas
    far = reach + EDGE_EXTRA_MM * mm
    room = border.buffer(far, join_style=1).difference(inside).difference(unprinted)
    beside = unprinted.buffer(far + tol, join_style=1)
    more = {}
    for i, g in sea.items():
        near = g.buffer(far, join_style=1)
        if near.intersects(lost) and not _thick(g.buffer(reach, join_style=1).intersection(lost), 2 * tol).is_empty:
            more[i] = _polys(room.intersection(near))
            overlap = _polys(more[i].intersection(beside))
            if not overlap.is_empty:
                more[i] = _polys(more[i].difference(_polys(overlap.difference(_share(cfg, overlap, areas[i], unprinted)))))
    rows = list(more)
    for n, i in enumerate(rows):
        for j in rows[n + 1:]:
            overlap = _thick(more[i].intersection(more[j]), 1e-3 * mm)
            if not overlap.is_empty:
                to_i = _share(cfg, overlap, areas[i], areas[j])
                more[i] = _polys(more[i].difference(_polys(overlap.difference(to_i))))
                more[j] = _polys(more[j].difference(to_i))
    for i, g in more.items():
        cell = areas[i]
        parts = [p for p in shapely.get_parts(g) if p.distance(cell) < tol]
        # rounded to 0.0001 mm: no hair-thin leftovers where the pieces meet
        areas[i] = shapely.set_precision(shapely.union_all([shapely.make_valid(cell), *parts]), 1e-4 * mm)
    return areas


def unprinted_parts_mm2(cfg, grid, border):
    """Size of each part of the outermost border that lies in no cell, the largest first."""
    tol = EDGE_TOL_MM * cfg.MM_TO_M
    cells = shapely.union_all([c for c in grid.geometry if c is not None and not c.is_empty])
    parts = [p for p in shapely.get_parts(border.difference(cells)) if not p.buffer(-tol).is_empty]
    return sorted((p.area / cfg.MM_TO_M ** 2 for p in parts), reverse=True)


# ---------------------------------------------------------------- the whole grid, before building
class GridCheck(NamedTuple):
    fits: dict                     # {row of the grid: True, False, or None for a cell the tiler leaves out, outside the outermost border}
    why: dict                      # {row: what is wrong} of those that don't fit


def check_grid(cfg, grid, border_path):
    """What the tiler will make of this grid (in the map projection)."""
    return GridCheck(*_check_fit(cfg, grid, load_outline(cfg, border_path, grid_clip_box(cfg, grid.total_bounds))))


def plate_check(cfg, border):
    """A function: area of a tile -> what keeps it from being printed, empty if nothing does, None if there is no tile in it. A rounded edge
    (bullnose) is part of the tiles, like on the print. border: from load_outline."""
    outline = border.buffer(bullnose_levels(cfg)[1] * cfg.MM_TO_M, join_style=1) if cfg.BULLNOSE_ENABLED else border
    tpl = parse_template_settings(read_template_raw(cfg.BAMBU_TEMPLATE_3MF))
    bed_w, bed_d = template_bed_size(tpl, cfg.BED_W_MM, cfg.BED_D_MM)
    tower = tower_box(cfg, tpl)
    no_go = template_exclude(tpl)

    def problem(area):
        empty = area is None or area.is_empty or border.intersection(area).is_empty
        tile = None if empty else shapely.convex_hull(outline.intersection(area))
        if tile is None or tile.geom_type != "Polygon":
            return None
        return tile_problem(cfg, shapely.get_coordinates(tile.exterior)[:-1] / cfg.MM_TO_M, bed_w, bed_d, tower, no_go)
    return problem


def _check_fit(cfg, grid, border):
    """(fits, why) of GridCheck."""
    problem = plate_check(cfg, border)
    fits, why = {}, {}
    for i, area in tile_areas(cfg, grid, border).items():
        why_not = problem(area)
        fits[i] = None if why_not is None else not why_not
        if why_not:
            why[i] = why_not
    return fits, why


def tile_problem(cfg, hull_mm, bed_w, bed_d, tower, no_go=None):
    """What keeps a tile with this outline from being printed, empty if nothing does; the same rules as for its plate.
    no_go: the part of the plate the printer keeps for itself (template_exclude)."""
    hull = hull_mm - hull_mm.mean(axis=0)
    zw, zd = cfg.DUAL_W_MM, cfg.DUAL_D_MM
    ang, mx, my, fits = best_plate_angle(hull, zw, zd, balance=cfg.ROTATE_FOR_BALANCE, min_gain=cfg.ROTATE_MIN_GAIN_MM)
    x0, y0, x1, y1 = _rot_bounds(hull, ang)
    if not fits:
        return f"{x1 - x0:.0f} x {y1 - y0:.0f} mm at its best turn, more than the {zw:g} x {zd:g} mm the printer can do"
    no_go = Polygon() if no_go is None else no_go
    if tower is None and no_go.is_empty:
        return ""
    c, s = _rot_cs(ang)
    x, y = c * hull[:, 0] - s * hull[:, 1], s * hull[:, 0] + c * hull[:, 1]
    on_plate = shapely.convex_hull(shapely.multipoints(np.column_stack([x + sum(dual_zone_x(cfg, bed_w)) / 2 - (x0 + x1) / 2, y + bed_d / 2 - (y0 + y1) / 2])))
    shift = clear_shift([on_plate], no_go, zone_limits(cfg, bed_w, bed_d), cfg.TILE_SHIFT_STEP_MM)
    if shift is None:
        return f"{x1 - x0:.0f} x {y1 - y0:.0f} mm at its best turn: always on the corner of the plate the printer keeps for itself"
    on_plate = affinity.translate(on_plate, *shift)
    if tower is None:
        return ""
    w, d, brim = tower
    clear = find_prime_tower_spot(cfg, [on_plate], bed_w, bed_d, w, d, brim + cfg.PRIME_TOWER_GAP_MM, movable={0}, no_go=no_go)[4]
    return "" if clear else f"{x1 - x0:.0f} x {y1 - y0:.0f} mm at its best turn: fits, but leaves no room for the prime tower"
