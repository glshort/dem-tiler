"""Polygons of a whole map: growing, shrinking and joining them in pieces, which takes far less time and memory than all at once."""
import geopandas as gpd
import numpy as np
import shapely
from shapely.geometry import MultiPolygon, box

from tiler.core.prep_tools import THREADS, in_threads, polys_only, union_in_blocks


def connected(geoms):
    """For every geometry the number of the group it belongs to: those that touch, directly or through others."""
    group = list(range(len(geoms)))

    def top(i):
        while group[i] != i:
            group[i] = i = group[group[i]]
        return i

    for i, j in shapely.STRtree(geoms).query(geoms, predicate="intersects").T.tolist() if len(geoms) else ():
        a, b = top(i), top(j)
        if a != b:
            group[max(a, b)] = min(a, b)
    return np.array([top(i) for i in range(len(geoms))], dtype=int)


def read_area(masks, crs):
    """The union of the mask files: where a layer may be drawn."""
    each = [gpd.read_file(p).to_crs(crs).geometry.union_all() for p in masks]
    return polys_only(each[0] if len(each) == 1 else shapely.union_all(each))


def smooth_ring(ring, passes):
    """Chaikin corner cutting: every pass replaces each corner by two points, 1/4 and 3/4 along the edges that meet there."""
    p = shapely.get_coordinates(ring)[:-1]
    for _ in range(passes):
        q = np.roll(p, -1, axis=0)
        p = np.stack([0.75 * p + 0.25 * q, 0.25 * p + 0.75 * q], axis=1).reshape(-1, 2)
    return np.vstack([p, p[:1]])


def buffer_parts(parts, dist, quad_segs=4):
    """Buffer (dist > 0) of polygons that don't overlap, as a list of polygons that don't overlap. In pieces, in threads: the time and memory one
    polygon takes grow much faster than its number of points. To shrink: shrink_parts."""
    if dist == 0 or not len(parts):
        return [p for p in parts if not p.is_empty]
    g = np.asarray(cut_up(parts), dtype=object)
    g = g[np.argsort(-shapely.get_num_coordinates(g), kind="stable")]
    n = 8 * THREADS                                       # shares of about the same size
    g = np.concatenate(list(in_threads(lambda i: shapely.buffer(g[i::n], dist, quad_segs=quad_segs), range(n))))
    return _pieces(union_in_blocks(g))


PIECE_POINTS, PIECE_MIN_M = 10_000, 2_500.0


def _halves(x0, y0, x1, y1):
    x, y = (x0 + x1) / 2, (y0 + y1) / 2
    return ((x0, y0, x, y1), (x, y0, x1, y1)) if x1 - x0 > y1 - y0 else ((x0, y0, x1, y), (x0, y, x1, y1))


def _pieces(geom):
    return [q for q in shapely.get_parts(polys_only(geom)) if not q.is_empty]


def cut_up(parts):
    """The same area as smaller polygons that touch, halving whatever has more than PIECE_POINTS points. Growing one river system with millions
    of points in one go took 14 GB; in pieces, joined up again afterwards (see buffer_parts), 2 GB and a third of the time."""
    todo, out = list(parts), []
    while todo:
        p = todo.pop()
        x0, y0, x1, y1 = p.bounds
        if shapely.get_num_coordinates(p) <= PIECE_POINTS or max(x1 - x0, y1 - y0) < 2 * PIECE_MIN_M:
            out.append(p)
            continue
        todo += [q for h in _halves(x0, y0, x1, y1) for q in _pieces(shapely.intersection(p, box(*h)))]
    return out


def shrink_parts(parts, dist, quad_segs=4):
    """buffer_parts(parts, -dist), but polygons with many points are done block by block: 15 times as fast on the forest of Alaska. A block takes
    along a rim wider than `dist`, because the outline that far away counts; the rim is cut off afterwards. Gives pieces that touch where the
    blocks meet: grow them, or join them with a union."""
    if dist == 0:
        return [p for p in parts if not p.is_empty]
    rim, todo, out = 1.1 * dist, [(p, p.bounds) for p in parts if not p.is_empty], []
    while todo:
        p, block = todo.pop()
        x0, y0, x1, y1 = block
        if shapely.get_num_coordinates(p) <= PIECE_POINTS or max(x1 - x0, y1 - y0) < max(10 * rim, 2 * PIECE_MIN_M):
            g = shapely.buffer(p, -dist, quad_segs=quad_segs)
            out += _pieces(g if block == p.bounds else shapely.intersection(g, box(*block)))
            continue
        for h in _halves(*block):
            todo += [(q, h) for q in _pieces(shapely.intersection(p, box(h[0] - rim, h[1] - rim, h[2] + rim, h[3] + rim)))]
    return out


def close_parts(parts, dist, quad_segs=5):
    """Grown by `dist` and shrunk again: whatever lies between them and is narrower than twice that is filled."""
    return _pieces(shapely.union_all(shrink_parts(buffer_parts(parts, dist, quad_segs), dist, quad_segs))) if dist and len(parts) else list(parts)


def subtract_parts(parts, others):
    """What is left of `parts` outside `others`, in pieces and in threads."""
    if not len(parts) or not len(others):
        return list(parts)
    a, b = (np.asarray(cut_up(v), dtype=object) for v in (parts, others))
    i, j = shapely.STRtree(b).query(a, predicate="intersects")
    order = np.argsort(i, kind="stable")
    hits = np.split(j[order], np.searchsorted(i[order], np.arange(1, len(a))))
    left = in_threads(lambda k: shapely.difference(a[k], shapely.union_all(b[hits[k]])) if len(hits[k]) else a[k], range(len(a)))
    left = [q for g in left for q in _pieces(g)]
    return _pieces(union_in_blocks(np.asarray(left, dtype=object))) if left else []


def widen_narrow(parts, width, known=0.0, steps=4):
    """Make everything narrower than `width` about that wide (up to 1 / steps wider); the rest keeps its outline. known: nothing is narrower than
    this. Goes up in steps, so a stretch that is nearly wide enough is widened only a little."""
    out = list(parts)
    for n in range(1, steps + 1):
        to = width * n / steps
        if to <= known * 1.001 or not parts:
            continue
        at_least = max(known, width * (n - 1) / steps)                    # the steps before have taken care of what is narrower
        wide = buffer_parts(shrink_parts(parts, to / 2, 5), to / 2, 5)
        # the tips of corners are narrow too: too small to matter
        narrow = [p for p in subtract_parts(parts, wide) if p.area > 0.1 * width * width]
        out += buffer_parts(narrow, (width - at_least) / 2, 5)
    return _pieces(shapely.union_all(out)) if len(out) > len(parts) else out


def join_touching(polygons):
    """union_all for valid polygons that rarely touch: only those that do are worked on."""
    v = np.asarray(polygons, dtype=object)
    n = shapely.get_num_coordinates(v)
    i, j = shapely.STRtree(v).query(v)
    i, j = i[i < j], j[i < j]
    big, small = np.where(n[i] >= n[j], i, j), np.where(n[i] >= n[j], j, i)
    shapely.prepare(v)                                    # the big one of a pair is looked up in, the small one is gone through
    hit = shapely.intersects(v[big], v[small])
    touching = np.zeros(len(v), dtype=bool)
    touching[big[hit]] = touching[small[hit]] = True
    return MultiPolygon([*v[~touching], *(_pieces(shapely.union_all(v[touching])) if touching.any() else [])])
