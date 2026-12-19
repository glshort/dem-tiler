"""The outline of the whole map (the outermost border), made from the land: a smooth line some way off the coast that bridges bays and straits.

Buffer out, buffer part of the way back, simplify, round the corners. That alone also rounds the places where a coast meets a surveyed
border (Alaska and Canada along 141 W): the outline would cut the corner instead of following the border right up to the sea. So long
straight stretches of the land's own outline are looked up first, and there the map edge is exactly parallel to them, with sharp corners.

Everything here is in metres on the map."""
import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import substring

MAX_TURN_DEG = 5.0                 # edges that turn less than this still count as one straight line (a parallel is slightly curved on most maps)
CORNER_SHARE = 0.3                 # a line's end is a corner if the land turns away there (by about 22 degrees or more), see _corner
CLEAR_SHARE = 0.5                  # the smoothed outline keeps at least this share of the margin off the land, see map_outline
SMOOTH_TRIES = 4                   # the smoothing asked for, then halved this many times less one, then none


def polygons(g):
    return [p for p in shapely.get_parts(g) if p.geom_type == "Polygon" and not p.is_empty]


def smooth_line(points, passes):
    """Chaikin corner cutting of an open line; its two ends stay where they are."""
    p = np.asarray(points, dtype=float)
    for _ in range(passes):
        if len(p) < 3:
            break
        a, b = p[:-1], p[1:]
        cut = np.stack([0.75 * a + 0.25 * b, 0.25 * a + 0.75 * b], axis=1).reshape(-1, 2)
        p = np.vstack([p[:1], cut[1:-1], p[-1:]])
    return p


def straight_lines(land, min_length):
    """Long straight stretches of the land's outline, as lines with the land on their left. land: already simplified."""
    out = []
    for poly in polygons(land):
        c = shapely.get_coordinates(shapely.geometry.polygon.orient(poly).exterior)[:-1]
        if len(c) < 3 or poly.length < min_length:
            continue
        d = np.roll(c, -1, axis=0) - c
        length, angle = np.hypot(*d.T), np.degrees(np.arctan2(d[:, 1], d[:, 0]))
        long = length >= min_length / 4                   # a coast that only happens to run straight is made of short edges
        turn = np.abs((angle - np.roll(angle, 1) + 180) % 360 - 180)
        joined = long & np.roll(long, 1) & (turn <= MAX_TURN_DEG)             # edge i goes on from edge i - 1
        starts = np.flatnonzero(long & ~joined)
        for i in starts:
            n = 1
            while n < len(c) and joined[(i + n) % len(c)]:
                n += 1
            line = LineString(c[[(i + k) % len(c) for k in range(n + 1)]])
            if line.length >= min_length:
                out.append(line)
    return out


def _side(line, dist):
    """The strip along the right-hand side (away from the land) of a line."""
    return shapely.buffer(line, -dist, single_sided=True, join_style="mitre", cap_style="flat")


def _parallel(line, dist):
    """The edge of _side: a nearly straight line moved to the right, in one piece (offset_curve sometimes returns several)."""
    c = shapely.get_coordinates(shapely.remove_repeated_points(line, 0.01))
    d = np.diff(c, axis=0)
    right = np.column_stack([d[:, 1], -d[:, 0]]) / np.hypot(*d.T)[:, None]
    both = np.vstack([right[:1], right]) + np.vstack([right, right[-1:]])          # at a bend: half way between its two sides, a bit further out
    return LineString(c + both * (2 * dist / (both ** 2).sum(axis=1))[:, None])


def _extend(line, start, end):
    """The line made longer, straight on, at its start and end."""
    c = shapely.get_coordinates(line)
    a, b = c[0] - c[1], c[-1] - c[-2]
    first, last = c[0] + a / np.hypot(*a) * start, c[-1] + b / np.hypot(*b) * end
    return LineString(np.vstack([first[None], c, last[None]] if start and end else [first[None], c] if start else [c, last[None]] if end else [c]))


def _corner(line, plain, margin):
    """(True/False at the start, at the end): does the land turn away there? Measured where the map edge would go on straight."""
    out = []
    c = shapely.get_coordinates(line)
    for before, end, right in ((c[1], c[0], -1), (c[-2], c[-1], 1)):      # seen from the line, "away from the land" is left of its start
        u = (end - before) / np.hypot(*(end - before))
        away = np.array([u[1], -u[0]]) * right
        out.append(plain.distance(Point(end + (u + away) * margin)) > CORNER_SHARE * margin)
    return tuple(out)


def _free_part(line, plain, margin, tol, reach):
    """(from, to) along the line: the longest part where the buffered land does not reach past the parallel line, for instance because other
    land joins there (the Alaskan panhandle)."""
    beyond = polygons(plain.intersection(_side(line, reach).difference(_side(line, margin + 2 * tol))))
    busy = []
    for p in beyond:
        if p.area < tol * tol:                            # rounding
            continue
        at = [line.project(Point(q)) for q in shapely.get_coordinates(shapely.segmentize(p.exterior, margin / 4))]
        busy.append((min(at), max(at)))
    best, at = (0.0, 0.0), 0.0
    for a, b in sorted(busy) + [(line.length, line.length)]:
        if a - at > best[1] - best[0]:
            best = (at, a)
        at = max(at, b)
    return 0.0 if best[0] < tol else best[0], line.length if best[1] > line.length - tol else best[1]


def _with_points(ring, points):
    """The ring's coordinates (not closed), with a point added wherever one of `points` lies on it."""
    c = shapely.get_coordinates(ring)
    at = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(c, axis=0).T))])
    new = [(ring.project(p), p) for p in points if ring.distance(p) < 1.0]
    new = [(d, p) for d, p in new if np.abs(at - d).min() > 1.0]
    c, at = np.vstack([c[:-1], *([p.x, p.y] for _, p in new)]), np.concatenate([at[:-1], [d for d, _ in new]])
    return c[np.argsort(at, kind="stable")]


def _smooth_piece(piece, guides, simplify, passes):
    """A stretch between pinned ones, simplified and rounded. Where it begins or ends along a guide (the straight line going on), that bit stays
    straight before the rounding, so the curve leaves the pinned stretch in its direction."""
    on = shapely.distance(guides, shapely.points(piece)) < 1.0
    a = int(np.argmin(on)) - 1 if not on.all() else 0              # last point of the first bit, first point of the last one
    b = len(piece) - int(np.argmin(on[::-1])) if not on.all() else len(piece) - 1
    a, b = max(a, 0), min(b, len(piece) - 1)
    middle = shapely.get_coordinates(LineString(piece[a:b + 1]).simplify(simplify))
    return smooth_line(np.vstack([piece[:1] if a else piece[:0], middle, piece[-1:] if b < len(piece) - 1 else piece[:0]]), passes)


def _smooth_outline(poly, pinned, guides, simplify, passes):
    """Simplify and round the outline, except where it runs along the pinned lines; guides: the same lines in full length."""
    c = _with_points(poly.exterior, [Point(p) for line in pinned for p in (line.coords[0], line.coords[-1])])
    n = len(c)
    if not pinned:
        fixed = np.zeros(n, dtype=bool)
    else:
        lines = shapely.union_all(pinned)
        mid = (c + np.roll(c, -1, axis=0)) / 2
        near = shapely.distance(lines, shapely.points(c)) < 1.0
        fixed = near & np.roll(near, -1) & (shapely.distance(lines, shapely.points(mid)) < 1.0)      # edge i, from point i to i + 1
    if not fixed.any():
        # cut open at the two points farthest apart, so the result doesn't depend on where the ring happens to start
        i = int(np.argmin(c[:, 0]))
        j = int(np.argmax(np.hypot(*(c - c[i]).T)))
        ring = np.roll(c, -i, axis=0)
        j = (j - i) % n
        simple = [shapely.get_coordinates(LineString(p).simplify(simplify)) for p in (ring[:j + 1], np.vstack([ring[j:], ring[:1]]))]
        p = np.vstack([simple[0][:-1], simple[1][:-1]])
        for _ in range(passes):
            q = np.roll(p, -1, axis=0)
            p = np.stack([0.75 * p + 0.25 * q, 0.25 * p + 0.75 * q], axis=1).reshape(-1, 2)
        return Polygon(p)
    first = int(np.flatnonzero(fixed & ~np.roll(fixed, 1))[0])        # start at the beginning of a pinned stretch
    c, fixed = np.roll(c, -first, axis=0), np.roll(fixed, -first)
    c = np.vstack([c, c[:1]])
    out, i = [], 0
    while i < n:
        j = i
        while j < n and fixed[j] == fixed[i]:
            j += 1
        piece = c[i:j + 1]
        if not fixed[i] and len(piece) > 2:
            piece = _smooth_piece(piece, shapely.union_all(guides), simplify, passes)
        out.append(piece[:-1])
        i = j
    return Polygon(np.vstack(out))


def joined_outline(land, others, join, smallest):
    """The land's own outline -> (outline, pieces left out). Water up to twice `join` wide between islands, or in a bay, becomes part of it, but
    none of `others` (the neighbours' land). Pieces that are still on their own and smaller than `smallest` (m2) are left out."""
    if join > 0:
        solid = shapely.simplify(np.asarray(polygons(land), dtype=object), join / 50)
        grown = shapely.union_all(shapely.buffer(shapely.make_valid(solid), join))
        bridged = shapely.buffer(grown, -join)
        if not others.is_empty:
            bridged = bridged.difference(others)
        # slivers along the borders, where the neighbour's line is drawn a little differently, go
        sliver = join / 20
        bridged = bridged.intersection(shapely.buffer(shapely.buffer(bridged, -sliver, join_style="mitre"), sliver, join_style="mitre"))
        whole = shapely.union_all([land, *(p for p in polygons(bridged.difference(land)) if p.area > sliver * sliver)])
        pieces = [p for p in polygons(whole) if p.intersection(land).area > 0]                              # no water on its own
        shut_in = shapely.union_all([Polygon(r) for p in pieces for r in p.interiors])                      # a sound behind joined islands
        land = shapely.union_all([*pieces, *polygons(shut_in.difference(others))])
    parts = sorted(polygons(land), key=lambda p: -p.area)
    keep = [p for i, p in enumerate(parts) if i == 0 or p.area >= smallest]
    return shapely.union_all(keep), parts[len(keep):]


def _nearer_to(others, outline, width, step):
    """The area that is nearer to `others` than to the outline, as far as `width` off the outline."""
    def points(g):
        return shapely.get_coordinates(shapely.segmentize(shapely.simplify(g, step / 4).boundary, step)).round(1)
    theirs = points(others)
    at = shapely.points(theirs)
    shapely.prepare(outline)
    # along a shared border the two lines are the same one: no sea there to divide
    theirs = np.unique(theirs[shapely.dwithin(outline, at, 2.5 * width) & ~shapely.dwithin(outline, at, step / 2)], axis=0)
    if not len(theirs):
        return Polygon()
    every, at = np.unique(np.vstack([theirs, points(outline)]), axis=0, return_inverse=True)
    cells = shapely.get_parts(shapely.voronoi_polygons(shapely.multipoints(every), extend_to=shapely.box(*outline.bounds).buffer(3 * width), ordered=True))
    cells = shapely.make_valid(cells[np.unique(np.ravel(at)[:len(theirs)])])          # points in regular rows give cells with hair-thin folds
    return shapely.union_all(cells, grid_size=step / 1000)


def with_sea(outline, land, others, width, smallest):
    """joined_outline's result with a strip of sea along its coasts -> (outline, pieces left out). The strip is `width` wide, bays narrower than that
    are filled; it has none of `others` (the neighbours' land), and where they are near, it ends half way: the edge leaves the coast where the border
    does, and runs down the middle of a strait. Pieces with less land than `smallest` (m2) get no sea of their own: they are part of the map where
    they lie in the sea of the others, else left out."""
    step, sliver = width / 25, width / 20
    parts = sorted(polygons(outline), key=lambda p: -p.area)
    big = [p for i, p in enumerate(parts) if i == 0 or p.intersection(land).area >= smallest]
    small = parts[len(big):]
    main = shapely.union_all(big)
    grown = shapely.buffer(shapely.buffer(shapely.simplify(main, step / 4), 1.5 * width), -0.5 * width)
    grown = shapely.union_all([Polygon(p.exterior) for p in polygons(grown)])
    # rocks too small to see would only make dents in the edge
    others = shapely.union_all([p for p in polygons(others.intersection(shapely.box(*grown.bounds).buffer(2 * width))) if p.area > (width / 10) ** 2])
    sea = grown.difference(shapely.union_all([main, others]))
    if not others.is_empty:
        sea = sea.difference(_nearer_to(others, main, width, step))
    # two sources never draw a border quite the same: no sea in the cracks between them
    sea = shapely.buffer(shapely.buffer(sea, -sliver), 1.5 * sliver).intersection(sea)
    whole = [p for p in polygons(shapely.union_all([main, *polygons(sea)])) if p.intersection(main).area > 0]
    inside = shapely.union_all(whole)
    whole = shapely.union_all([*whole, *(p for p in small if p.intersects(inside))])
    old = shapely.union_all([Polygon(r) for p in big for r in p.interiors])
    holes = [h for p in polygons(whole) for h in map(Polygon, p.interiors)
             if h.area < (width / 10) ** 2 or h.area < max(smallest, width ** 2 / 4) and not old.intersects(h.representative_point())]
    return shapely.union_all([whole, *holes]), [p for p in small if not p.intersects(inside)]


def map_outline(land, margin, close, simplify, passes, min_straight, tol, min_part=0.0):
    """land -> (outline, report). margin: from the coast to the outline; close: bays and straits up to twice this wide are bridged;
    simplify, passes: smoothing; min_straight: shortest straight border to follow exactly (0 = none); tol: how far from straight it may be;
    min_part: separate pieces of the map with less than this share of the land are left out.
    report: dict with dropped (outlines left out) and straight (the straight map edges)."""
    land = shapely.union_all(shapely.make_valid(shapely.simplify(np.asarray(polygons(land), dtype=object), tol)))

    def grown(g):
        solid = np.asarray([Polygon(p.exterior) for p in polygons(g)], dtype=object)
        # one by one: ten times as fast as the whole land at once
        return shapely.union_all(polygons(shapely.buffer(shapely.union_all(shapely.buffer(solid, margin + close)), -close)))
    plain = grown(land)
    parts = [Polygon(p.exterior) for p in polygons(plain)]
    shares = [land.intersection(p).area / land.area for p in parts]
    keep = [s >= min_part or s == max(shares) for s in shares]
    dropped = [p for p, k in zip(parts, keep) if not k]
    if dropped:
        land = shapely.union_all([p for p in polygons(land) if not any(d.intersects(p) for d in dropped)])
        plain = grown(land)

    # The smoothing is in print mm, but its pull inwards is not tied to the margin: rounding a corner cut off by the simplification can come
    # further in than `simplify` itself (a 10 mm margin with 5 mm smoothing crossed the NE corner of New York). So it is halved until the line
    # stays at least CLEAR_SHARE of the margin off the land, and dropped at last.
    tries = [simplify / 2 ** k for k in range(SMOOTH_TRIES)] + [0.0] if simplify > 0 else [0.0]
    for i, smooth in enumerate(tries):
        outline, report = _drawn(land, plain, dropped, margin, close, smooth, passes, min_straight, tol, grown)
        if outline.buffer(-CLEAR_SHARE * margin).covers(land):
            break
        if i == len(tries) - 1 and passes:
            outline, report = _drawn(land, plain, dropped, margin, close, 0.0, 0, min_straight, tol, grown)
            smooth = None
    # share of the smoothing asked for that was used: less than 1 when the margin left no room (None = no rounding either)
    report["smooth_share"] = None if smooth is None else smooth / simplify if simplify > 0 else 1.0
    return outline, report


def _drawn(land, plain, dropped, margin, close, simplify, passes, min_straight, tol, grown):
    """map_outline with one amount of smoothing."""
    report = {"dropped": dropped, "straight": []}
    strips, cuts, bands, pinned, guides = [], [], [], [], []
    width = 2.5 * margin                                  # how far the land is continued past a straight border
    for line in straight_lines(land, min_straight) if min_straight > 0 else []:
        at = _corner(line, plain, margin)
        a, b = _free_part(line, plain, margin, tol, width + 1.2 * margin)
        # the land continued past the border must not change the outline where other land joins
        s0 = 0.0 if at[0] and a == 0 else None
        s1 = line.length if at[1] and b == line.length else None
        gap = 2 * close + margin
        if s0 is not None and s1 is not None:
            strip = (s0, s1)
        elif s0 is not None:
            strip = (s0, b - gap)
        elif s1 is not None:
            strip = (a + gap, s1)
        else:
            strip = (0, 0)
        if b - a < min_straight / 2:
            continue
        sharp = strip[1] - strip[0] >= margin
        if sharp:
            strips.append(_side(substring(line, *strip), width))
        used = substring(line, a, b)
        longer = _extend(used, 1.5 * margin if sharp and s0 is not None else 0, 1.5 * margin if sharp and s1 is not None else 0)
        # shrunk and grown again by 1 m: the two strips end on the same line, and rounding can leave a hairline along it, all the way to the land
        cut = _side(longer, width + 1.2 * margin).difference(_side(longer, margin))
        cuts.append(shapely.buffer(shapely.buffer(cut, -1, join_style="mitre"), 1, join_style="mitre"))
        bands.append(_side(used, margin))
        # where it doesn't end in a sharp corner, the last bit is left to the smoothing, which then goes over into the curve without a kink
        ends = sharp and s0 is not None, sharp and s1 is not None
        exact = substring(longer, 0 if ends[0] else 2 * simplify, longer.length - (0 if ends[1] else 2 * simplify))
        if exact.length > margin:
            pinned.append(_parallel(exact, margin))
            guides.append(_parallel(longer, margin))
    raw = grown(shapely.union_all([land, *strips])) if strips else plain
    if cuts:
        raw = shapely.union_all([raw, *bands]).difference(shapely.union_all(cuts))
        # crumbs of the continued land outside the cut
        raw = shapely.union_all([p for p in polygons(raw) if p.intersects(land)])
    outline = []
    for p in polygons(raw):
        s = _smooth_outline(Polygon(p.exterior), pinned, guides, simplify, passes)
        outline += [Polygon(q.exterior) for q in polygons(s if s.is_valid else shapely.make_valid(s)) if q.intersects(land)]
    outline = shapely.remove_repeated_points(shapely.union_all(outline), 0.01)
    edge = outline.boundary
    for line in pinned:
        on_edge = shapely.line_merge(shapely.intersection(line, shapely.buffer(edge, 1.0)))
        pieces = [q for q in shapely.get_parts(on_edge) if q.length > margin]
        report["straight"] += pieces
    return outline, report
