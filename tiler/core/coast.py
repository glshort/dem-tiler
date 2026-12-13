"""coast.py: make a neighbour's coastline meet the mapped coastline where their shared border runs into the sea.

Two sources rarely draw the coast at the same place, so the coast has a step at the border. `ease_coast` removes it by moving only the
neighbour's coast: by the whole step at the border, fading to nothing over `ratio` x the step. The mapped land is never changed.
"""
import numpy as np
import shapely
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.geometry.polygon import orient
from shapely.ops import substring

TOL_M = 0.01                  # shared edges don't match to the last digit
TURN_DEG = 45.0               # the mapped outline must turn at least this much where the border ends and its coast begins
STEP_DEG = (45.0, 135.0)      # angle between the step and the coast next to it; outside this it is a fjord or an ordinary slanting coast
EDGE_DEG = 20.0               # the neighbour's own cut edge may lean this much from the border's direction

OPEN_STEPS = 3.0              # the sea in front of the step must be open for this many times the step


def _polys(g):
    parts = [p for p in shapely.get_parts(shapely.make_valid(g)) if not p.is_empty]
    parts = [q for p in parts for q in shapely.get_parts(p) if q.geom_type == "Polygon" and not q.is_empty]
    return MultiPolygon(parts) if parts else Polygon()


def _walk(ring, start, forward):
    """The closed ring as an open line that starts at (the ring point nearest to) `start` and goes once round."""
    c = shapely.get_coordinates(ring)
    if not forward:
        c = c[::-1]
    line = LineString(c)
    s = line.project(start)
    if s <= 0 or s >= line.length:
        return line
    a, b = substring(line, s, line.length), substring(line, 0, s)
    return LineString(np.vstack([shapely.get_coordinates(a), shapely.get_coordinates(b)[1:]]))


def _angle(u, v):
    """Signed angle from u to v in degrees, counter-clockwise positive."""
    return np.degrees(np.arctan2(u[..., 0] * v[..., 1] - u[..., 1] * v[..., 0], (u * v).sum(axis=-1)))


def _pts(line, s):
    return shapely.get_coordinates(shapely.line_interpolate_point(line, s))


def _sea_ends(near, land, border):
    """Where a stretch of neighbour outline shared with the land ends at open water: [(point, neighbour ring, walk it forward?)]."""
    edge = border.boundary
    shapely.prepare(edge)
    corners = shapely.get_coordinates(land)
    x0, y0, x1, y1 = near.bounds
    corners = corners[(corners[:, 0] >= x0 - 1) & (corners[:, 0] <= x1 + 1) & (corners[:, 1] >= y0 - 1) & (corners[:, 1] <= y1 + 1)]
    tree = shapely.STRtree(shapely.points(corners))
    out = []
    for p in shapely.get_parts(near):
        for ring in (p.exterior, *p.interiors):
            c = shapely.get_coordinates(ring)[:-1]
            extra = corners[tree.query(ring, predicate="dwithin", distance=TOL_M)]      # a mapped corner in the middle of a straight edge
            if len(extra):
                along = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(shapely.get_coordinates(ring), axis=0).T))[:-1]])
                at = shapely.line_locate_point(ring, shapely.points(extra))
                new = np.abs(at[:, None] - along[np.clip(np.searchsorted(along, at)[:, None] + [-1, 0], 0, len(along) - 1)]).min(axis=1) > TOL_M
                new &= ring.length - at > TOL_M
                order = np.argsort(np.concatenate([along, at[new]]), kind="stable")
                c = np.vstack([c, extra[new]])[order]
            on = shapely.dwithin(land, shapely.points(c), TOL_M)
            if not on.any() or on.all() and len(c) < 3:
                continue
            mid = shapely.dwithin(land, shapely.points((c + np.roll(c, -1, axis=0)) / 2), TOL_M)
            shared = on & np.roll(on, -1) & mid                            # segment i runs from point i to i + 1
            before = np.roll(shared, 1)
            for i in np.nonzero(before != shared)[0]:
                pt = Point(c[i])
                if not shapely.dwithin(edge, pt, 1.0):
                    out.append((pt, ring, bool(before[i])))
    return out


def _corner(inland, coast, h, reach):
    """Where the mapped outline turns from the border to its coast: distance from the junction, + along `coast`, - back along `inland`.
    Headings are taken over `h` on both sides. The turn nearest to the junction counts; None if there is none."""
    ds = h / 40.0
    lo, hi = min(reach, inland.length - h), min(reach, coast.length - h)
    if lo < 0 or hi < 0:
        return None
    s = np.arange(-np.floor(lo / ds), np.floor(hi / ds) + 1) * ds

    def at(v):
        out = np.empty((len(v), 2))
        out[v < 0], out[v >= 0] = _pts(inland, -v[v < 0]), _pts(coast, v[v >= 0])
        return out
    here = at(s)
    turn = _angle(here - at(s - h), at(s + h) - here)
    top = (turn >= TURN_DEG) & (turn >= np.roll(turn, 1)) & (turn >= np.roll(turn, -1))
    # a peak must be the sharpest turn within h / 2, or every wiggle of the coast would count
    k = [i for i in np.nonzero(top)[0] if turn[i] >= turn[max(0, i - 20):i + 21].max()]
    if not k:
        return None
    return float(s[min(k, key=lambda i: abs(s[i]))])


def _join(pt, ring, forward, near, land, ratio, max_m):
    """Work out one junction. Returns None (nothing to do) or dict(point, step_m, how = "add" / "trim" / "skipped", why, shape)."""
    h, reach = max_m / 5.0, 3.0 * max_m
    win = box(pt.x - 2 * reach, pt.y - 2 * reach, pt.x + 2 * reach, pt.y + 2 * reach)
    parts = [orient(p) for p in shapely.get_parts(_polys(shapely.intersection(land, win))) if p.distance(pt) <= TOL_M]
    if len(parts) != 1:
        return None
    lring = min((parts[0].exterior, *parts[0].interiors), key=lambda r: r.distance(pt))
    ways = [_walk(lring, pt, f) for f in (True, False)]
    shared = [bool(shapely.dwithin(near, shapely.points(_pts(w, np.array([1.0, 5.0, 20.0]))), 5 * TOL_M).all()) for w in ways]
    if shared[0] == shared[1]:
        return None
    inland, coast = (ways[0], ways[1]) if shared[0] else (ways[1], ways[0])
    if not shared[1]:                                            # mirror, so that the neighbour is always on the right, the turn to the left
        flip = np.array([-1.0, 1.0])
    else:
        flip = np.array([1.0, 1.0])

    def mirrored(line):
        return LineString(shapely.get_coordinates(line) * flip)
    inland, coast, path = mirrored(inland), mirrored(coast), mirrored(_walk(ring, pt, forward))
    at_corner = _corner(inland, coast, h, reach)
    if at_corner is None:
        return None
    j = _pts(path, np.array([0.0]))[0]

    # the neighbour's outline from the junction on, as far as it stays away from the mapped land
    fine = np.arange(1, int(min(path.length / 2, (ratio + 4) * reach) / (h / 40.0))) * (h / 40.0)
    if not len(fine):
        return None
    back = shapely.dwithin(land, shapely.points(_pts(path, fine) * flip), TOL_M)
    free = float(fine[np.argmax(back)]) if back.any() else float(fine[-1])
    if at_corner > 0:                                            # the mapped land sticks out: the neighbour's coast starts at the junction
        how, start = "add", 0.0
        c = _pts(coast, np.array([at_corner]))[0]
        edge = shapely.get_coordinates(substring(coast, 0, at_corner))
    else:                                                        # the neighbour sticks out: its coast starts where its cut edge ends
        how = "trim"
        c = _pts(inland, np.array([-at_corner]))[0]
        edge = shapely.get_coordinates(substring(inland, 0, -at_corner))
        b = c - _pts(inland, np.array([-at_corner + h]))[0]      # the border's direction, seaward
        s = np.concatenate([[0.0], fine[fine < free]])
        v = _pts(path, s) - c
        past = (np.hypot(*v.T) > 1.0) & (_angle(b, v) < -EDGE_DEG)
        if not past.any():
            return None
        start = float(s[max(0, np.argmax(past) - 1)])
    k = _pts(path, np.array([start]))[0]
    move = c - k
    step = float(np.hypot(*move))
    if step < max_m / 100.0:
        return None
    res = {"point": Point(c * flip), "step_m": step, "how": how, "why": "", "shape": Polygon()}
    ahead = _pts(path, np.array([min(start + max(h, step), path.length)]))[0] - k
    if not STEP_DEG[0] <= abs(_angle(move if how == "add" else -move, ahead)) <= STEP_DEG[1]:
        return None
    if step > max_m:
        return {**res, "how": "skipped", "why": f"the step is over {max_m:g} m"}
    narrow = "the water there is narrow (an inlet, or an island just off the coast)"
    out, sea = (c, move / step) if how == "add" else (k, -move / step)
    ahead = LineString(np.array([out + 0.2 * step * sea, out + OPEN_STEPS * step * sea]) * flip)
    if shapely.intersects(land, ahead) or shapely.intersects(near, ahead):
        return {**res, "how": "skipped", "why": narrow}
    if how == "trim":                                            # the bank of an inlet can look like a cut edge: is there land across from it?
        side = np.array([-sea[1], sea[0]]) * step
        across = LineString(np.array([(c + k) / 2, (c + k) / 2 + side]) * flip)
        if shapely.intersects(land, across):
            return {**res, "how": "skipped", "why": narrow}
    length = min(ratio * step, free - start)
    if length < 2 * step:
        return {**res, "how": "skipped", "why": "the neighbour's coast is too short there"}

    old = shapely.get_coordinates(shapely.segmentize(substring(path, start, start + length), h / 20.0))
    s = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(old, axis=0).T))])
    new = old + move * np.clip(1.0 - s / length, 0.0, 1.0)[:, None]
    # everything the coast passes over on its way, plus what lies between the cut edges and the straight step
    quads = shapely.convex_hull(shapely.multipoints(np.stack([old[:-1], old[1:], new[1:], new[:-1]], axis=1)))
    lead = shapely.get_coordinates(substring(path, 0, start)) if start > 0 else np.empty((0, 2))
    loop = np.vstack([edge[::-1], lead, k[None], c[None]])
    sides = [Polygon(loop)] if len(loop) >= 4 else []
    shape = _polys(shapely.union_all(shapely.make_valid(np.array([*quads, *sides], dtype=object))))
    return {**res, "shape": _polys(shapely.transform(shape, lambda xy: xy * flip))}


def _closed_water(sea, win):
    """Pieces of water inside the window that have no way out of it."""
    return [p for p in shapely.get_parts(_polys(sea)) if not shapely.dwithin(win.boundary, p, TOL_M)]


def ease_coast(near, land, border, ratio, max_m):
    """near: the neighbour's land, already fitted to `land` (no overlap, shared edges); border: the map outline. Metres.
    ratio: the correction fades out over this many times the step; max_m: bigger steps are left alone.
    Returns (new near, [dict(point, step_m, how, why, shape)]), one dict per step found; `shape` = land added or trimmed."""
    found = []
    if ratio <= 0 or near.is_empty or land.is_empty:
        return near, found
    for g in (near, land):
        shapely.prepare(g)
    for pt, ring, forward in _sea_ends(near, land, border):
        r = _join(pt, ring, forward, near, land, ratio, max_m)
        if r is None:
            continue
        if r["how"] == "add":
            r["shape"] = _polys(r["shape"].intersection(border).difference(land).difference(near))
            # never cut water off from the sea
            win = box(*r["shape"].buffer(3 * r["step_m"]).bounds).intersection(border) if not r["shape"].is_empty else None
            if win is not None:
                sea = win.difference(shapely.union_all([land.intersection(win), near.intersection(win)]))
                before = shapely.union_all(_closed_water(sea, win))
                shut = [p for p in _closed_water(sea.difference(r["shape"]), win) if p.difference(before).area > 1.0]
                if sum(p.area for p in shut) > 0.1 * r["step_m"] ** 2:
                    r.update(how="skipped", why="it would close off water", shape=Polygon())
                elif shut:                                       # crumbs between the old and the new coast
                    r["shape"] = _polys(shapely.union_all([r["shape"], *shut]))
        elif r["how"] == "trim":
            r["shape"] = _polys(r["shape"].intersection(near))
        if r["how"] == "skipped" or not r["shape"].is_empty:
            found.append(r)
    add = shapely.union_all([r["shape"] for r in found if r["how"] == "add"])
    trim = shapely.union_all([r["shape"] for r in found if r["how"] == "trim"])
    if add.is_empty and trim.is_empty:
        return near, found
    return _polys(shapely.union(near, add).difference(trim)), found
