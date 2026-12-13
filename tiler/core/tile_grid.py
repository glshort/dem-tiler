"""A first tile grid for a map outline: even rows and columns of tiles that fit on the printer. Meant to be refined by hand afterwards.

Lengths are metres on the map unless a name says mm."""
import math

import numpy as np
import shapely
from shapely.geometry import box


def largest_tile_mm(zone_w, zone_d, margin, tower):
    """(width, depth) a tile may have on the print, the largest area first: the zone the nozzles reach, less a margin on every side and
    (tower > 0) a strip along one side for the prime tower. Both ways round, since a tile can be turned on its plate."""
    w, d = zone_w - 2 * margin, zone_d - 2 * margin
    sizes = {(w - tower, d), (w, d - tower)}
    sizes = sorted(((a, b) for a, b in sizes if a > 0 and b > 0), key=lambda s: -s[0] * s[1])
    return sizes


def _fits(g, sizes):
    x0, y0, x1, y1 = g.bounds
    w, h = (x1 - x0) * (1 - 1e-9), (y1 - y0) * (1 - 1e-9)
    return any((w <= a and h <= b) or (w <= b and h <= a) for a, b in sizes)


def make_grid(outline, sizes, reach, small):
    """outline -> (cells, what each cell holds of the outline), from the top left, row by row. Separate outlines (far-off islands) that fit on
    a plate get a tile each, after the others; the biggest one always goes by rows and columns.
    sizes: what fits, see largest_tile_mm (in metres on the map); reach: how far the tiles may grow outside the outline (a rounded edge), so
    the outer cells go further out; small: pieces under this share of a full tile are joined to a neighbour where that still fits."""
    parts = sorted(shapely.get_parts(outline), key=lambda p: -p.area)
    alone = [p for p in parts[1:] if _fits(p.buffer(reach, join_style="mitre"), sizes)]
    if alone:
        cells, held = make_grid(shapely.union_all([p for p in parts if p not in alone]), sizes, reach, small)
        for p in sorted(alone, key=lambda p: (-p.bounds[3], p.bounds[0])):
            others = shapely.union_all([q for q in parts if q is not p]).buffer(2 * reach)
            cell = box(*p.buffer(2 * reach).bounds)
            if cell.intersects(others):
                cell = p.buffer(2 * reach, join_style="mitre").difference(others)
            cells = [c.difference(cell) if c.intersects(cell) else c for c in cells] + [cell]
            held.append(p.buffer(reach, join_style="mitre").intersection(cell))
        return cells, held
    whole = outline.buffer(reach, join_style="mitre")
    x0, y0, x1, y1 = whole.bounds
    best = None
    for a, b in {s for a, b in sizes for s in ((a, b), (b, a))}:
        for more_x in (0, 1):
            for more_y in (0, 1):
                nx, ny = math.ceil((x1 - x0) / a - 1e-9) + more_x, math.ceil((y1 - y0) / b - 1e-9) + more_y
                tiles = _tiles(outline, whole, (x0, y0, x1, y1), nx, ny, sizes, small * (x1 - x0) * (y1 - y0) / (nx * ny), reach)
                # fewest tiles; then no crumbs; then the squarest
                areas = [g.area for _, g in tiles]
                w, h = (x1 - x0) / nx, (y1 - y0) / ny
                rank = (len(tiles), sum(v < small * w * h for v in areas), round(max(w, h) / min(w, h), 6), nx, ny)
                if best is None or rank < best[0]:
                    best = rank, tiles
    return [c for c, _ in best[1]], [g for _, g in best[1]]


def _tiles(outline, whole, bounds, nx, ny, sizes, crumb, reach):
    x0, y0, x1, y1 = bounds
    xs, ys = np.linspace(x0, x1, nx + 1), np.linspace(y1, y0, ny + 1)
    out = 2 * reach                                       # the outer cells go past the edge, with room to spare
    xs[0], xs[-1], ys[0], ys[-1] = x0 - out, x1 + out, y1 + out, y0 - out
    cells = [box(xs[i], ys[j + 1], xs[i + 1], ys[j]) for j in range(ny) for i in range(nx)]
    tiles = [[c, whole.intersection(c)] for c in cells]
    tiles = [t for t in tiles if not t[1].is_empty]

    stuck = set()
    while True:                                           # the smallest piece first, to the neighbour it shares the longest edge with
        order = [i for i in sorted(range(len(tiles)), key=lambda i: tiles[i][1].area) if tiles[i][1].area < crumb and id(tiles[i]) not in stuck]
        if not order:
            break
        i = order[0]
        cell, held = tiles[i]
        near = sorted(((held.intersection(g).length, -g.area, k) for k, (c, g) in enumerate(tiles) if k != i), reverse=True)
        for shared, _, k in near:
            if shared <= 0:
                break
            both = shapely.union_all([held, tiles[k][1]])
            if _fits(both, sizes):
                tiles[k] = [shapely.union_all([cell, tiles[k][0]]), both]
                del tiles[i]
                break
        else:
            shared = 0
        if len(tiles) > i and tiles[i][0] is cell:        # nowhere to go: left for the user
            stuck.add(id(tiles[i]))
    return [(c, g) for c, g in tiles if not outline.intersection(c).is_empty]
