"""Where the mounting holes of the tiles go: near the corners and the far ends, with as few holes as hold the tile well.

The rule: stretch a band around the holes of a tile; nothing of the tile that could take a hole may lie further outside that band than a
given overhang. Sharp corners get a hole first, so a rectangle has one in each corner; a long strip ends up with one at each end. Seams (edges
shared with another tile, or where the map is cut) keep the full distance; in narrow places the holes may come closer to the map's own
edge. Lengths are metres on the map."""
import numpy as np
import shapely
from shapely.geometry import MultiPoint, Point
from shapely.ops import nearest_points

LEAST_SHARE = 0.4                  # of the wanted distance: the nearest a hole may come to the map's edge where the tile is narrow
SMALLER = (1.0, 0.75, 0.5, 0.35)   # shares of the wanted distances tried on tiles too small for them
APART = 1.05                       # x the wanted distance: holes of a tile are at least this far from each other, on small tiles too
ARM_STEPS = 7
CORNER_DEG = 45.0


def _polygons(g):
    return [p for p in shapely.get_parts(g) if p.geom_type == "Polygon" and not p.is_empty]


def _room(shape, seam, taken, inset, least):
    """Where a hole may go: inset away from everything; in arms of the tile too narrow for that, as far from the map's edge as they allow."""
    free = shape.difference(shapely.union_all([seam.buffer(inset), taken]))
    room = shapely.Polygon()
    for d in np.linspace(inset, min(least, inset), ARM_STEPS):
        here = shape.buffer(-d, join_style="mitre").intersection(free)
        room = shapely.union_all([room, here if room.is_empty else here.difference(room.buffer(inset))])
    return shapely.union_all(_polygons(room))


def _corners(piece, window):
    """Sharp convex corners of the outline: it turns by CORNER_DEG or more within a short stretch, unlike a smoothed coast."""
    ring = shapely.geometry.polygon.orient(piece).exterior
    c = shapely.get_coordinates(ring)[:-1]
    s = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(c, axis=0).T))])
    def along(d):
        return shapely.get_coordinates(shapely.line_interpolate_point(ring, np.mod(s[:len(c)] + d, ring.length)))
    a, b = c - along(-window), along(window) - c
    turn = np.degrees(np.arctan2(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0], (a * b).sum(axis=1)))
    out = []
    for k in np.argsort(-turn):
        if turn[k] < CORNER_DEG:
            break
        if all(np.hypot(*(c[k] - q)) > window for q in out):           # the points next to a corner are the same corner
            out.append(c[k])
    return [Point(q) for q in out]


def _snap(room, p):
    return p if room.covers(p) else nearest_points(room, p)[0]


def _pick(room, corners, overhang, apart):
    """A hole for every corner, one for two that would nearly touch, then as few as keep all of room within overhang of the band."""
    c = np.unique(shapely.get_coordinates(shapely.segmentize(room.boundary, overhang / 5)), axis=0)
    at = shapely.points(c)
    if np.hypot(*np.ptp(c, axis=0)) <= apart:            # no room for two: one hole, in the middle
        return [_snap(room, MultiPoint(c).convex_hull.centroid)]
    holes = [_snap(room, p) for p in corners]
    while len(holes) > 1:
        gap, i, j = min((holes[i].distance(holes[j]), i, j) for i in range(len(holes)) for j in range(i))
        if gap >= apart:
            break
        a, b = holes.pop(i), holes.pop(j)
        holes.append(_snap(room, Point((a.x + b.x) / 2, (a.y + b.y) / 2)))

    def worst(points):
        return shapely.distance(at, MultiPoint(points).convex_hull).max()
    if not holes:                                        # round: begin with the two ends
        ends = shapely.get_coordinates(MultiPoint(c).convex_hull)
        far = np.hypot(*(ends[:, None] - ends[None]).transpose(2, 0, 1))
        holes = [Point(ends[k]) for k in np.unravel_index(np.argmax(far), far.shape)]
    fixed = len(holes)
    while len(holes) < 2 or worst(holes) > overhang:
        free = [p for p in at if all(p.distance(h) >= apart for h in holes)]
        if not free:
            break
        holes.append(min(free, key=lambda p: worst([*holes, p])))
    for h in holes[fixed:]:                              # an early one may have become superfluous
        rest = [p for p in holes if p is not h]
        if len(rest) > 1 and worst(rest) <= overhang:
            holes = rest
    return holes


def place_holes(shape, seam, taken, inset, overhang, least):
    """Holes of one tile. shape: its outline; seam: the part of its edge where it meets others; taken: where no hole may go (connectors);
    least: never nearer to an edge than this. Pieces that don't touch are held by holes of their own. -> (points, number of pieces without)."""
    holes, without = [], 0
    for piece in _polygons(shape):
        best, corners = [], _corners(piece, inset / 2)
        for share in SMALLER:
            near = max(LEAST_SHARE * inset * share, least)
            if inset * share < least:
                break
            room = _room(piece, seam, taken, inset * share, near)
            if room.is_empty:
                continue
            found = _pick(room, corners if share == 1 else [], overhang, APART * inset)           # on a small tile two opposite each other will do
            if len(found) > len(best):
                best = found
            if len(best) > 1:
                break
        holes += best
        without += not best
    return holes, without
