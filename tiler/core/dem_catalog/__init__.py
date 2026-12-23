"""Where heights can be downloaded, one module per source, and the rule that picks them for a map (see plan()).

Each source says how fine its cells are, whether it is bare ground (the ground itself) or a surface model (the tops of trees and buildings), its
vertical datum, where it has data, and how to list its tiles for an area. The rule: cells at most half the map's output cell; bare ground first
where asked for, the coarsest that is fine enough; each source covers what it can, and the next one fills what is left. Copernicus covers the
world and comes last.

The area is given as points in longitude and latitude that cover it densely (see area_points): that works across the antimeridian, where a
polygon in degrees would wrap the wrong way round."""
import json
import math
import os
import re
import ssl
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from tiler.core import fetch

VERSION = 3                        # of the rule and the catalogue: a new one puts plans out of date
BARE, SURFACE = "bare ground", "surface"
KINDS = ("automatic", BARE, SURFACE)
CANOPY_M, LAYER_MM, DEFAULT_EXAG = 30.0, 0.08, 2.0          # automatic: bare ground where 30 m of trees would be more than a layer, at the default exaggeration
FINER = 2.0                        # source cells at most 1 / FINER of the output cell
AT_ONCE = 16                       # questions to a server side by side
TRIES = 4
PAUSE_S = 1.0                      # before trying again, doubled each time
MARGIN_CELLS = 5                   # around the land, in output cells: enough for averaging at the coast
STAND_IN = "DEM_TILER_CATALOGUE"   # tests: a server on this computer that stands in for all others (its address; the host becomes the first folder)


def at(url):
    """The address to ask: the real one, or the stand-in's."""
    base = os.environ.get(STAND_IN)
    return re.sub(r"^https?://", base.rstrip("/") + "/", url) if base else url


@dataclass
class Tile:
    path: str                      # below the shared sources folder
    url: str
    size: int = None
    cell: tuple = None             # (south, west) of a 1 x 1 degree tile
    window: tuple = None           # (col, row, width, height): a block cut out of one huge file (see cog.py), not a file of its own
    around: tuple = None           # (west, south, east, north), about: to show it on a map before it is there

    def __post_init__(self):
        if self.cell and not self.around:
            south, west = self.cell
            self.around = (west, south, west + 1, south + 1)


@dataclass
class Source:
    name: str                      # its folder below elevation/ in the shared folder
    label: str
    cell_m: float                  # about, at the equator
    kind: str                      # BARE or SURFACE
    datum: str
    info: dict = field(default_factory=dict)       # what, licence, cite, page: as in a SOURCES.md
    world: bool = False            # has data everywhere (on land)
    spacing_m: float = 3000.0      # points of the area at most this far apart: well below the size of its tiles

    @property
    def folder(self):
        return f"elevation/{self.name}/"

    def covers(self, lon, lat):
        """True for the points it has data at (roughly: the tiles say the rest)."""
        return np.ones(len(lon), bool)

    def tiles(self, lon, lat, say=print):
        """[Tile] for the area these points cover."""
        raise NotImplementedError

    def has_data(self, tile, lon, lat, reach):
        """The points one of its tiles really has data at, or within `reach` (m) of; None if it can't look into a tile without downloading it."""
        return None

    def about(self):
        return {"name": self.name, "label": self.label, "folder": self.folder, "cell_m": self.cell_m, "kind": self.kind, "datum": self.datum,
                "info": self.info}


def automatic_kind(scale):
    return BARE if CANOPY_M * DEFAULT_EXAG * 1000.0 / scale > LAYER_MM else SURFACE


def sources():
    """All sources, finest last within each kind."""
    from tiler.core.dem_catalog import copernicus, nrcan, usgs
    return [*copernicus.SOURCES, *nrcan.SOURCES, *usgs.SOURCES]     # at equal cells the first wins: MRDEM knows exactly where it has data, 3DEP doesn't


def choose(target_m, kind, catalogue=None):
    """The sources to use, in order of priority: those of the kind asked for that are fine enough, the coarsest first (smaller downloads, and
    still fine enough; each one fills what the ones before leave), then the coarsest world-wide one that is fine enough behind them, or the
    finest there is, with a warning. Returns ([Source], [(name of the source a warning is about, its text)])."""
    catalogue = catalogue if catalogue is not None else sources()
    fine = sorted((s for s in catalogue if s.cell_m <= target_m), key=lambda s: -s.cell_m)
    picked, warnings = [], []
    for s in (s for s in fine if s.kind == kind):
        picked.append(s)
        if s.world:                                        # covers everything: nothing after it would be used
            return picked, []
    of_kind = sorted((s for s in catalogue if s.kind == kind), key=lambda s: (s.cell_m, s.world))
    if not picked and of_kind:                             # none is fine enough: the finest there is
        picked = of_kind[:1]
        warnings.append((picked[0].name, f"no {kind} source has cells of {target_m:g} m or less: {picked[0].label} ({picked[0].cell_m:g} m) is the finest; "
                        f"the print will be no sharper than that"))
        if picked[0].world:
            return picked, warnings
    fill = [s for s in fine if s.world][:1]
    if not fill:
        fill = sorted((s for s in catalogue if s.world), key=lambda s: s.cell_m)[:1]
        if fill:
            warnings.append((fill[0].name, f"no source that covers the whole world has cells of {target_m:g} m or less: {fill[0].label} ({fill[0].cell_m:g} m) "
                            f"is the finest, where nothing finer covers the map; the print will be no sharper than that there"))
    return picked + fill, warnings


def plan(points, target_m, kind, say=print, catalogue=None):
    """What to download for an area: a dict for the plan file. points(spacing) -> longitudes and latitudes that cover it (see area_points), or
    those two arrays. Sources that have no tile in the area are left out."""
    chosen, warnings = choose(target_m, kind, catalogue)
    lon, lat = points(min(s.spacing_m for s in chosen)) if callable(points) else points
    out = {"version": VERSION, "kind": kind, "target_m": round(target_m, 3), "sources": [], "tiles": [], "warnings": []}
    left = np.ones(len(lon), bool)                          # points no source before has covered
    for s in chosen:
        if not left.any():
            break
        mine = s.covers(lon, lat) & left
        if not mine.any():
            continue
        tiles = s.tiles(lon[mine], lat[mine], say)
        if not tiles:
            continue
        if not s.world:
            left &= ~(mine & covered(tiles, lon, lat, s, MARGIN_CELLS * FINER * target_m))
        out["sources"].append(s.about())
        out["tiles"] += [{"path": t.path, "url": t.url, "size": t.size, "source": s.name, **({"window": list(t.window)} if t.window else {}),
                          **({"around": [round(float(v), 5) for v in t.around]} if t.around else {})}
                         for t in tiles]
        out["warnings"] += [text for name, text in warnings if name == s.name]
    return out


PARTIAL = 0.25                     # a tile this much smaller than the source's usual one may be mostly empty (only where it can't be looked into)


def covered(tiles, lon, lat, source=None, reach=0.0):
    """The points a source's tiles have data for. 1 x 1 degree tiles are looked into (Source.has_data): one over a border or a coast is partly
    empty, whatever its size. A point within `reach` (m) of data counts, too: the area's margin lies in the sea, and a finer source would be fetched
    for nothing. Where a look isn't possible, a tile of normal size counts as full, a much smaller one as empty. Other tiles: the points inside
    their boxes, grown by `reach`; all points if a tile has no box."""
    out = np.zeros(len(lon), bool)
    if any(t.cell is None for t in tiles):
        for t in tiles:
            if not t.around:
                return np.ones(len(lon), bool)
            west, south, east, north = t.around
            up = reach / 111_320.0
            side = up / max(0.01, math.cos(math.radians(max(abs(south), abs(north)))))
            out |= (lat >= south - up) & (lat <= north + up) & ((lon - west + side) % 360 <= (east - west) % 360 + 2 * side)      # % 360: across 180, too
        return out
    with ThreadPoolExecutor(AT_ONCE) as pool:
        looks = list(pool.map(lambda t: source.has_data(t, lon, lat, reach) if source is not None else None, tiles))
    usual = np.median([t.size or 0 for t in tiles])
    full = set()
    for t, has in zip(tiles, looks):
        if has is not None:
            out |= has
        elif (t.size or 0) >= PARTIAL * usual:
            full.add(t.cell)
    if full:
        out |= np.array([c in full for c in zip(np.floor(lat).astype(int).tolist(), (((np.floor(lon).astype(int) + 180) % 360) - 180).tolist())], bool)
    return out


def write_plan(path, plan_):
    Path(path).write_text(json.dumps(plan_, indent=1, sort_keys=True), encoding="utf-8")


# ---------------------------------------------------------------- the area
def area_points(parts, crs, spacing, margin, within):
    """Longitudes and latitudes of points spread over polygons (in the map's crs), no further apart than `spacing` (m), their outlines included,
    and the land around them up to `margin`; only those inside `within` (the outermost border, grown by the margin). Every part has points, however
    small. A buffer of a long coast would take minutes; this takes seconds."""
    import shapely
    from pyproj import Transformer
    parts = [p for p in parts if not p.is_empty]
    if not parts:
        return np.zeros(0), np.zeros(0)
    area = shapely.MultiPolygon([q for p in parts for q in shapely.get_parts(p)])
    shapely.prepare(area)
    x0, y0, x1, y1 = area.bounds
    xs, ys = np.meshgrid(np.arange(x0, x1 + spacing, spacing), np.arange(y0, y1 + spacing, spacing))
    xs, ys = xs.ravel(), ys.ravel()
    inside = shapely.contains_xy(area, xs, ys)
    edge = shapely.get_coordinates(shapely.segmentize(shapely.simplify(area.boundary, spacing / 8), spacing))
    step = margin / math.sqrt(2)
    around = [(0, 0), (margin, 0), (-margin, 0), (0, margin), (0, -margin), (step, step), (step, -step), (-step, step), (-step, -step)]
    x = np.concatenate([xs[inside], *(edge[:, 0] + dx for dx, _ in around)])
    y = np.concatenate([ys[inside], *(edge[:, 1] + dy for _, dy in around)])
    keep = shapely.contains_xy(within, x, y) | shapely.intersects_xy(within, x, y)
    lon, lat = Transformer.from_crs(crs, "EPSG:4326", always_xy=True).transform(x[keep], y[keep])
    return np.asarray(lon), np.asarray(lat)


def degree_cells(lon, lat):
    """{(south, west)} of the 1 x 1 degree cells the points lie in."""
    return set(zip(np.floor(lat).astype(int).tolist(), (((np.floor(lon).astype(int) + 180) % 360) - 180).tolist()))


# ---------------------------------------------------------------- asking servers
def ask(url, method="GET", timeout=60):
    """(status, headers, body) of a request; 404 and 410 come back as statuses, other trouble raises after a few tries."""
    context = fetch._context()
    problem = ""
    for i in range(TRIES):
        try:
            request = urllib.request.Request(url, method=method, headers={"User-Agent": fetch.CLIENT})
            with urllib.request.urlopen(request, timeout=timeout, context=context if url.startswith("https") else None) as answer:
                return answer.status, answer.headers, answer.read() if method == "GET" else b""
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in (404, 410) or e.code == 403 and method == "HEAD":     # S3 says 403 to a HEAD for a file that isn't there
                return e.code, e.headers, b""
            if e.code < 500 and e.code != 429:
                raise SystemExit(f"{url}: the server says error {e.code}, {e.reason}")
            problem = f"error {e.code}"
        except (OSError, ssl.SSLError) as e:
            problem = str(getattr(e, "reason", e))
        time.sleep(PAUSE_S * 2 ** i)
    raise SystemExit(f"{url} can't be reached ({problem}); is there a connection?")


def ask_json(url):
    status, _, body = ask(url)
    if status != 200:
        raise SystemExit(f"{url}: error {status}")
    return json.loads(body)


def sizes(urls, say=print):
    """{url: bytes} of those that are there (HEAD requests side by side); missing ones are left out."""
    out = {}

    def one(url):
        status, headers, _ = ask(url, "HEAD")
        return url, int(headers.get("Content-Length") or 0) if status == 200 else None
    with ThreadPoolExecutor(AT_ONCE) as pool:
        for i, (url, size) in enumerate(pool.map(one, urls), 1):
            if size is not None:
                out[url] = size or None
            if i % 100 == 0:
                say(f"  asked about {i:,} of {len(urls):,} tiles")
    return out
