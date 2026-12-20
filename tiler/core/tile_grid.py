"""A first tile grid for a map outline: rows and columns along parallels and meridians, of tiles that fit on the printer. Meant to be refined by
hand afterwards.

Lengths are metres on the map unless a name says mm."""
import math

import numpy as np
import shapely
from pyproj import CRS, Transformer
from shapely.geometry import Polygon

TURNS = np.radians(np.arange(0.0, 180.0, 0.5))                # the turns tried to fit a tile on the plate
SLIDES = [k / 6 for k in range(-5, 6)]                        # the places tried for the grid: the share of a column or row that lies outside the map
SLIDE_BEST = 4                                                # so many numbers of rows and columns are tried in all those places


def largest_tile_mm(zone_w, zone_d, margin, tower):
    """(width, depth) a tile may have on the print, the largest area first: the zone the nozzles reach, less a margin on every side and
    (tower > 0) a strip along one side for the prime tower. Both ways round, since a tile can be turned on its plate."""
    w, d = zone_w - 2 * margin, zone_d - 2 * margin
    sizes = {(w - tower, d), (w, d - tower)}
    sizes = sorted(((a, b) for a, b in sizes if a > 0 and b > 0), key=lambda s: -s[0] * s[1])
    return sizes


def _fits(g, sizes):
    """Whether g fits one of the sizes, turned on the plate any way."""
    xy = shapely.get_coordinates(shapely.convex_hull(g))
    xy = xy - xy.mean(axis=0)
    c, s = np.cos(TURNS), np.sin(TURNS)
    w = np.ptp(np.outer(xy[:, 0], c) - np.outer(xy[:, 1], s), axis=0) * (1 - 1e-9)
    h = np.ptp(np.outer(xy[:, 0], s) + np.outer(xy[:, 1], c), axis=0) * (1 - 1e-9)
    return any(((w <= a) & (h <= b)).any() for a, b in sizes)          # half a circle of turns: b x a is in it too


class MapLines:
    """Grid lines along the map's own x and y."""
    def to_map(self, u, v):
        return np.column_stack([u, v])

    def bounds(self, g):
        return g.bounds

    def per_metre(self, bounds):
        """Roughly how much u and v change over a metre."""
        return 1.0, 1.0


class Graticule(MapLines):
    """Grid lines along meridians (u = longitude) and parallels (v = latitude). Longitudes go on past 180 where the map does."""
    def __init__(self, crs, outline):
        crs = CRS.from_user_input(crs)
        self._to_map = Transformer.from_crs(crs.geodetic_crs, crs, always_xy=True)
        c = outline.representative_point()
        self.middle = self._to_map.transform(c.x, c.y, direction="INVERSE")[0]

    def to_map(self, u, v):
        return np.column_stack(self._to_map.transform((np.asarray(u) + 180.0) % 360.0 - 180.0, np.asarray(v)))

    def bounds(self, g):
        """None if it can't be said: the shape lies around a pole, or reaches where the projection ends."""
        x0, y0, x1, y1 = g.bounds
        step, found = math.hypot(x1 - x0, y1 - y0) / 500, []
        for part in shapely.get_parts(g):
            ring = shapely.get_coordinates(shapely.segmentize(part.exterior, step))
            lon, lat = self._to_map.transform(ring[:, 0], ring[:, 1], direction="INVERSE")
            if not (np.isfinite(lon).all() and np.isfinite(lat).all()):
                return None
            lon = np.unwrap(lon, period=360.0)
            if abs(lon[-1] - lon[0]) > 180:
                return None
            lon += 360.0 * round((self.middle - (lon.min() + lon.max()) / 2) / 360.0)
            found.append((lon.min(), lat.min(), lon.max(), lat.max()))
        a = np.array(found)
        return a[:, 0].min(), a[:, 1].min(), a[:, 2].max(), a[:, 3].max()

    def per_metre(self, bounds):
        far = min(max(abs(bounds[1]), abs(bounds[3])), 89.0)
        return 1 / (111_000.0 * math.cos(math.radians(far))), 1 / 111_000.0


def _corners(lines, us, vs):
    """Corners of the grid on the map: [row from the top][column]."""
    u, v = np.meshgrid(us, vs)
    return lines.to_map(u.ravel(), v.ravel()).reshape(len(vs), len(us), 2)


def _ring(at):
    return Polygon(np.vstack([at[0], at[1:, -1], at[-1, -2::-1], at[-2:0:-1, 0]]))


def _cells(lines, bounds, nx, ny, cover, reach):
    """(cells, from the top left, row by row; size of a usual one) or None if these lines don't make a grid there. The spacing is even within
    the bounds; the outer lines lie further out, until the straight edges between the corners leave nothing of `cover` outside."""
    u0, v0, u1, v1 = bounds
    us, vs = np.linspace(u0, u1, nx + 1), np.linspace(v1, v0, ny + 1)
    inner = _corners(lines, us, vs)
    if not np.isfinite(inner).all():
        return None
    usual = np.median([Polygon([inner[j, i], inner[j, i + 1], inner[j + 1, i + 1], inner[j + 1, i]]).area for j in range(ny) for i in range(nx)])
    du, dv = (2 * reach * k for k in lines.per_metre(bounds))
    for _ in range(30):
        us[0], us[-1], vs[0], vs[-1] = u0 - du, u1 + du, v1 + dv, v0 - dv
        at = _corners(lines, us, vs)
        if not np.isfinite(at).all() or (isinstance(lines, Graticule) and (max(abs(vs[0]), abs(vs[-1])) >= 90 or us[-1] - us[0] >= 360)):
            return None
        ring = _ring(at)
        if ring.is_valid and ring.covers(cover):
            break
        du, dv = du * 1.3, dv * 1.3
    else:
        return None
    cells = [Polygon([at[j, i], at[j, i + 1], at[j + 1, i + 1], at[j + 1, i]]) for j in range(ny) for i in range(nx)]
    if not all(c.is_valid and c.area > 0 for c in cells) or abs(sum(c.area for c in cells) - ring.area) > 1e-6 * ring.area:
        return None
    a, b = np.linalg.norm(inner[ny // 2, (nx + 1) // 2] - inner[ny // 2, (nx - 1) // 2]), np.linalg.norm(inner[(ny + 1) // 2, nx // 2] - inner[(ny - 1) // 2, nx // 2])
    return cells, usual, max(a, b) / min(a, b)


def make_grid(outline, sizes, reach, small, crs=None, printable=None):
    """outline -> (cells, what each cell holds of the outline, whether the lines follow meridians and parallels), from the top left, row by row.
    Separate outlines (far-off islands) that fit on a plate get a tile each, after the others; the biggest one always goes by rows and columns.
    sizes: what fits, see largest_tile_mm (in metres on the map); reach: how far the tiles may grow outside the outline (a rounded edge), so
    the outer cells go further out; small: pieces under this share of a usual tile are joined to a neighbour where that still fits.
    crs: of the map. Without it, or where meridians and parallels make no grid (around a pole), the lines follow the map's own x and y.
    printable: cell -> whether the printer can do its tile, for what a size alone doesn't say (is there room for the prime tower?).
    None if there is no such grid."""
    def fits(held, cell):
        return _fits(held, sizes) and (printable is None or printable(cell))
    if crs is not None:
        made = _make_grid(Graticule(crs, outline), outline, sizes, reach, small, fits)
        if made is not None:
            return *made, True
    made = _make_grid(MapLines(), outline, sizes, reach, small, fits)
    return made and (*made, False)


def _groups(outline, apart):
    """The outline's separate parts, those less than `apart` from each other taken together (islands off a coast drawn without a margin): a tile
    of its own is only for a group that stands apart."""
    parts = list(shapely.get_parts(outline))
    blobs = list(shapely.get_parts(shapely.union_all(shapely.buffer(np.array(parts), apart / 2, join_style="mitre"))))
    if len(blobs) == len(parts):
        return parts
    tree, groups = shapely.STRtree(blobs), {}
    for p in parts:
        groups.setdefault(int(tree.query(p.representative_point(), predicate="intersects")[0]), []).append(p)
    return [shapely.union_all(g) if len(g) > 1 else g[0] for g in groups.values()]


def _make_grid(lines, outline, sizes, reach, small, fits):
    parts = sorted(_groups(outline, 2 * reach), key=lambda p: -p.area)
    alone = [p for p in parts[1:] if fits(room := p.buffer(reach, join_style="mitre"), room)]
    if alone:
        made = _rows_and_columns(lines, shapely.union_all([p for p in parts if p not in alone]), sizes, reach, small, fits)
        if made is None:
            return None
        cells, held = made
        for p in sorted(alone, key=lambda p: (-p.bounds[3], p.bounds[0])):
            others = shapely.union_all([q for q in parts if q is not p]).buffer(2 * reach)
            room = p.buffer(reach, join_style="mitre")
            bounds = lines.bounds(room)
            one = bounds and _cells(lines, bounds, 1, 1, room, reach)
            if not one:
                return None
            cell = one[0][0]
            if cell.intersects(others):
                cell = p.buffer(2 * reach, join_style="mitre").difference(others)
            cells = [c.difference(cell) if c.intersects(cell) else c for c in cells] + [cell]
            held.append(room.intersection(cell))
        return cells, held
    return _rows_and_columns(lines, outline, sizes, reach, small, fits)


def _slid(bounds, nx, ny, right, up):
    """The bounds for nx columns and ny rows of which a share of one (-1 to 1) lies outside the map: to the right (< 0: left) and above (< 0: below)."""
    u0, v0, u1, v1 = bounds
    du, dv = (u1 - u0) / (nx - abs(right)), (v1 - v0) / (ny - abs(up))
    return u0 + min(right, 0) * du, v0 + min(up, 0) * dv, u1 + max(right, 0) * du, v1 + max(up, 0) * dv


def _rows_and_columns(lines, outline, sizes, reach, small, fits):
    """The regular grid with the fewest tiles that all fit. First every number of rows and columns, the grid just as big as the map; then the best
    few of those, and one row or column more, slid over the map in steps (SLIDES)."""
    whole = outline.buffer(reach, join_style="mitre")
    bounds = lines.bounds(whole)
    if bounds is None:
        return None
    x0, y0, x1, y1 = whole.bounds
    most = math.ceil(2 * math.hypot(x1 - x0, y1 - y0) / min(min(s) for s in sizes)) + 2
    largest = max(a * b for a, b in sizes)
    rough = whole.simplify(reach)                             # quick to cut: sorts out most of the grids before the real outline is cut
    shapely.prepare(whole)
    shapely.prepare(rough)

    def attempt(nx, ny, right, up, limit):
        """(rank, tiles); None if a tile doesn't fit, "many" if there are more than `limit` tiles."""
        made = _cells(lines, _slid(bounds, nx, ny, right, up), nx, ny, whole, reach)
        if made is None:
            return None
        cells, usual, stretched = made
        areas = shapely.area(shapely.intersection(rough, np.array(cells)))
        if (areas > 1.05 * small * usual).sum() > limit:
            return "many"
        if areas.max() > 1.05 * largest:
            return None
        held = shapely.intersection(whole, np.array(cells))
        areas = shapely.area(held)
        if areas.max() > largest or not all(fits(held[i], cells[i]) for i in np.argsort(-areas) if not held[i].is_empty):
            return None
        tiles = _join_crumbs([[c, g] for c, g in zip(cells, held) if not g.is_empty], fits, small * usual)
        tiles = [(c, g) for c, g in tiles if not outline.intersection(c).is_empty]
        # fewest tiles; then no crumbs; then the squarest
        return (len(tiles), sum(g.area < small * usual for _, g in tiles), round(stretched, 6), abs(right) + abs(up), right, up, nx, ny), tiles

    found = []
    for nx in range(1, most + 1):
        for ny in range(1, most + 1):
            made = attempt(nx, ny, 0, 0, 1.5 * min((r[0] for r, _ in found), default=math.inf))
            if made == "many":                                # and more rows only mean more
                break
            if made is not None:
                found.append(made)
                break
    if not found:
        return None
    found.sort(key=lambda f: f[0])
    best = found[0]
    for nx, ny in sorted({(r[-2] + i, r[-1] + j) for r, _ in found[:SLIDE_BEST] for i in (0, 1) for j in (0, 1)}):
        for right in SLIDES:
            for up in SLIDES:
                made = attempt(nx, ny, right, up, best[0][0])
                if made not in (None, "many") and made[0] < best[0]:
                    best = made
    return [c for c, _ in best[1]], [g for _, g in best[1]]


def _join_crumbs(tiles, fits, crumb):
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
            both, joined = shapely.union_all([held, tiles[k][1]]), shapely.union_all([cell, tiles[k][0]])
            if fits(both, joined):
                tiles[k] = [joined, both]
                del tiles[i]
                break
        else:
            shared = 0
        if len(tiles) > i and tiles[i][0] is cell:        # nowhere to go: left for the user
            stuck.add(id(tiles[i]))
    return tiles
