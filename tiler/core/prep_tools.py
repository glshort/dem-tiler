"""What the steps from raw sources to the tiler's inputs share: messages and progress, fingerprints and records of results, sources that are
unpacked or downloaded when needed, reading and writing polygons and rasters. Used by the nodes (tiler/core/nodes).

`C`: anything that gives C["_PROJECT"] (the project's folder), C["INTERIM_FOLDER"] and, for rasters, C["RIO_CRS"] (the map's projection): a node's
`ctx.C`."""
import hashlib
import json
import math
import os
import sys
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
import shapely
from affine import Affine
from rasterio.enums import Resampling
from rasterio.features import shapes
from rasterio.transform import from_origin
from rasterio.warp import reproject, transform_bounds
from rasterio.windows import Window, from_bounds
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon

from tiler.core import fetch, sources
from tiler.core.common import file_bytes_id
from tiler.core.dem_sources import dem_layers, files_in

VERBOSE = False
EVENTS = False                     # --events: also write lines for the app to read, see event()


def event(**what):
    """One line for the app: \\x1e (the 'record separator' of JSON text sequences), then JSON. Always starts a line of its own."""
    if EVENTS:
        print("\x1e" + json.dumps(what), flush=True)


def info(msg):
    print(msg, flush=True)


def detail(msg):
    if VERBOSE:
        print(msg, flush=True)


def warn(msg):
    print(f"WARNING: {msg}", flush=True)


def _fmt_dur(s):
    s = int(round(s))
    return f"{s}s" if s < 60 else f"{s // 60}m{s % 60:02d}s" if s < 3600 else f"{s // 3600}h{s % 3600 // 60:02d}m"


class step:
    """with step("Reading land polygons"): ...  ->  'Reading land polygons ... done (3s)'. The app is told when it starts, and gets the line in one
    piece at the end: an event has to start a line of its own."""
    def __init__(self, text):
        self.text = text

    def __enter__(self):
        self.t0 = time.time()
        event(event="step", text=self.text)
        if not EVENTS:
            print(f"  {self.text} ...", end="", flush=True)
        return self

    def __exit__(self, exc_type, *_):
        print((f"  {self.text} ..." if EVENTS else "") + (f" done ({_fmt_dur(time.time() - self.t0)})" if exc_type is None else " FAILED"), flush=True)
        return False


def chunk_progress(i, n, label):
    event(event="progress", label=label, done=i, total=n)
    if sys.stdout.isatty():
        print(f"\r  {label}: {i}/{n}", end="" if i < n else "\n", flush=True)


def _file_stamp(p, exact=False):
    """(name, size, mtime) of a file (no folder, so a project can be moved); a shapefile also counts its sidecar files (.dbf, .prj, ...),
    an ERDAS .img the .ige that holds its pixels, a gpkg the changes still in its -wal.
    Times are in whole seconds, because copying a project may round them; exact: as fine as the system keeps them."""
    p = Path(p)
    packed = sources.stamp(p)
    if packed:                                            # the packed file holds the sidecars too
        return [packed if exact else (*packed[:2], packed[2] // 10**9)]
    if p.is_dir():                                        # a folder of tiles
        return [s for f in files_in(p) for s in _file_stamp(f, exact)]
    files = sorted(p.parent.glob(p.stem + ".*"), key=lambda f: f.name) if p.suffix.lower() == ".shp" else [p]
    wal = Path(str(p) + "-wal")
    if p.suffix.lower() == ".gpkg" and wal.exists() and wal.stat().st_size:
        files.append(wal)
    if p.suffix.lower() == ".img" and p.with_suffix(".ige").exists():
        files.append(p.with_suffix(".ige"))
    out = []
    for f in files:
        if not f.exists():
            raise SystemExit(f"input not found: {f}")
        st = f.stat()
        out.append((f.name, st.st_size, st.st_mtime_ns if exact else int(st.st_mtime)))
    return out


def stage_signature(name, version, params, sources, made=()):
    """Fingerprint of everything a stage depends on. sources: raw files (can be huge: name, size and time have to do); made: results of
    earlier stages, compared by content, since a quick rerun can leave a different file with the same size and time."""
    blob = json.dumps({"stage": name, "version": version, "params": params, "inputs": [s for p in sources for s in _file_stamp(p)],
                       "made": [(Path(p).name, content_id(p)) for p in made]}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


_KNOWN_CONTENT = None              # {path: fingerprint} while --status looks around: nothing changes then, and many stages read the same files


def content_id(path):
    """Fingerprint of what a file holds. For a gpkg only the shapes of its layers count (and the numbers of tiles): opening one in QGIS
    changes the file itself."""
    if _KNOWN_CONTENT is None:
        return _content_id(path)
    if str(path) not in _KNOWN_CONTENT:
        _KNOWN_CONTENT[str(path)] = _content_id(path)
    return _KNOWN_CONTENT[str(path)]


def _content_id(path):
    if Path(path).suffix.lower() != ".gpkg":
        return file_bytes_id(path)
    h = hashlib.sha256()
    for layer in sorted(gpd.list_layers(path).name):
        h.update(layer.encode())
        gdf = gpd.read_file(path, layer=layer)
        for wkb in sorted(shapely.to_wkb(g) for g in gdf.geometry if g is not None):
            h.update(wkb)
        if "tile_id" in gdf:
            h.update(repr(sorted((str(i), shapely.to_wkb(g)) for i, g in zip(gdf.tile_id, gdf.geometry) if g is not None)).encode())
    return h.hexdigest()


def unpacked(C):
    """Where packed sources outside the shared folder are unpacked; those in it go to its own (see sources.py)."""
    return Path(C["INTERIM_FOLDER"]) / "unpacked"


def unpack(C, packed):
    return sources.unpack(packed, unpacked(C), info, sources.shared_folder(C["_PROJECT"]))


def listed(C, folder):
    """The files of a source folder that are this project's, or, for a node that knows its own (C["ONLY"]), the node's; None = all of them."""
    mine = (C.get("ONLY") or {}).get(str(folder)) if isinstance(C, dict) else None
    return fetch.only_listed(C["_PROJECT"], folder) if mine is None else mine


def wanted(C, path):
    """fetch.wanted, of a folder only the files that listed() names."""
    pairs = fetch.wanted(C["_PROJECT"], path)
    if not isinstance(C, dict) or str(path) not in (C.get("ONLY") or {}):
        return pairs
    root, mine = sources.shared_folder(C["_PROJECT"]), C["ONLY"][str(path)]
    return [(ds, f) for ds, f in pairs if root / f.path in mine]


def raster_files(C, sources):
    """The files of raster sources (files, folders of tiles), for the signature."""
    return [f for p in sources for f in files_in(p, only=listed(C, p))]


PATIENCE_S = 3.0                   # how long to wait for a file that another program is reading
DOWNLOAD = False                   # set when stages run: a source on the project's list that isn't there yet is downloaded then (never by --status)
DOWNLOADS_AT_ONCE = fetch.AT_ONCE


class Download(SystemExit):
    """Files a stage needs are on the project's list and can be downloaded: running the stage gets them."""


class ByHand(SystemExit):
    """Files a stage needs have to be got by hand (in a browser, with an account); `files`: their paths below the shared folder."""
    def __init__(self, text, files):
        super().__init__(text)
        self.files = files


def need_files(C, key, paths):
    """need_source for these paths; key: what to call them in messages."""
    gone = list({f.path: (ds, f) for p in paths for ds, f in wanted(C, p)}.values())
    if not gone:
        return
    by_hand = [f for _, f in gone if f.by_hand]
    if by_hand:
        f = by_hand[0]
        more = f" and {len(by_hand) - 1} more files" if len(by_hand) > 1 else ""
        raise ByHand(f"waiting: file needed, {Path(f.path).name}{more} ({f.by_hand})", [f.path for f in by_hand])
    if not DOWNLOAD:
        raise Download(f"{len(gone)} file{'s' if len(gone) > 1 else ''} to download")
    download(C, key, gone, paths)


def download(C, key, pairs, paths):
    """Get these (dataset, file) pairs into the shared sources folder, with progress for the app."""
    root = sources.shared_folder(C["_PROJECT"])
    tty = sys.stdout.isatty() and not EVENTS

    def say(text):
        print(("\r" if tty else "") + f"  {text}", flush=True)

    def progress(**what):
        if what["event"] != "progress":
            return
        if what["total"]:
            event(event="progress", label="Downloading", done=what["done"], total=what["total"])
        else:
            event(event="progress", label=f"Downloading, {fetch.size_text(what['done'])}", done=0, total=0)
        if tty:
            print(f"\r  Downloading: {fetch.progress_text(what)}", end="", flush=True)

    info(f"{key}: downloading {len(pairs)} file{'s' if len(pairs) > 1 else ''} into {root}")
    errors = fetch.Fetch(C["_PROJECT"], root, fetch.only_these(pairs), say, progress, DOWNLOADS_AT_ONCE).run()
    event(event="step", text="")                           # or the node would go on saying "Downloading" until its next step
    if tty:
        print(flush=True)
    if errors:
        first = next(iter(errors.values()))
        raise SystemExit(f"{key}: the download failed: {first}" + (f" (and {len(errors) - 1} more)" if len(errors) > 1 else ""))
    left = [f.path for p in paths for _, f in wanted(C, p)]
    if left:
        raise SystemExit(f"{key}: {left[0]} is still not there after the download")


def replace_file(tmp, out):
    """os.replace, with a readable message where the system doesn't allow it (Windows, while another program has the file open). The app copies a
    result to show it, which takes a moment: so it tries for a while."""
    end = time.monotonic() + PATIENCE_S
    while True:
        try:
            return os.replace(tmp, out)
        except PermissionError:
            if time.monotonic() > end:
                break
            time.sleep(0.05)
    raise SystemExit(f"{out} can't be replaced. It is probably open in another program, such as QGIS: close it there and run again.")


def polys_only(g):
    """Polygon / MultiPolygon part of any geometry (empty Polygon if none)."""
    if g is None or g.is_empty:
        return Polygon()
    if isinstance(g, (Polygon, MultiPolygon)):
        return g
    if isinstance(g, GeometryCollection):
        parts = [q for p in g.geoms for q in shapely.get_parts(polys_only(p)) if not q.is_empty]
        return MultiPolygon(parts) if parts else Polygon()
    return Polygon()


warnings.filterwarnings("ignore", category=rasterio.errors.NotGeoreferencedWarning)      # rasterio about its own helpers; it can't hush them in threads
warnings.filterwarnings("ignore", message=r".*is referenced in gpkg_contents, but does not exist", category=RuntimeWarning)  # USGS NHD gpkgs (New York) list a CLIPPOLY table they don't have; harmless, once per read
THREADS = min(8, os.cpu_count() or 1)                   # GDAL and GEOS let threads work side by side; more hardly helps, and other stages run too


def in_threads(work, items, threads=THREADS):
    """map(work, items), several at a time; the results in order."""
    with ThreadPoolExecutor(threads) as pool:
        yield from pool.map(work, items)


def union_in_blocks(geoms):
    """union_all for many polygons all over the map: neighbours first, block by block in threads, then the blocks."""
    g = np.asarray(geoms, dtype=object)
    g = g[~shapely.is_empty(g)]
    if len(g) < 1000:
        return shapely.union_all(g)
    n, blocks = 2 * math.ceil(math.sqrt(THREADS)), []
    x, y = shapely.get_coordinates(shapely.centroid(g)).T
    for column in np.array_split(np.argsort(x, kind="stable"), n):
        blocks += np.array_split(column[np.argsort(y[column], kind="stable")], n)
    return shapely.union_all(list(in_threads(lambda b: shapely.union_all(g[b]), blocks)))


LINE_TYPES = ("LineString", "MultiLineString", "LinearRing")
READ_FEATURES = 50_000             # polygons held in memory at a time while reading


def read_union(path, crs, layer=None, where=None, touching=None, min_km2=0.0, in_blocks=False, join_by=None, cut=False, layers=None):
    """All polygons of a vector file (or a list of files), reprojected, repaired and dissolved into one geometry.
    layer: one layer's name, or a list of names (their features all count); where: SQL filter on the attributes, or a list of them, one per file
    ("" = all its features); touching: only features that intersect this geometry (in crs); min_km2: only features at least
    this big; in_blocks: faster, but rings may start at another point, and the outermost border's smoothing depends on that (it moved by km).
    join_by: attribute that says which polygons belong together (a river's name or number): min_km2 counts for all of them as one.
    cut: features cut to the box around `touching` as they are read, so a province or a country is never dissolved whole (only where
    nothing is judged by its whole size). layers: one `layer` per file instead (files of different kinds side by side).
    Returns (geometry, number of features used)."""
    kept, areas, names, lines = [], [], [], 0
    paths = path if isinstance(path, list) else [path]
    wheres = where if isinstance(where, list) else [where] * len(paths)
    layers = layers if layers is not None else [layer] * len(paths)
    for path, gdf in ((p, gdf) for p, w, one in zip(paths, wheres, layers) for gdf, _ in _portions(p, one, w)):        # in portions: of a million lakes only the big ones are needed
        gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty]
        if gdf.crs is None:
            raise SystemExit(f"{path} has no CRS; set one in QGIS (Layer Properties -> Source) and save again")
        gdf = _to_map(gdf, crs, touching)
        if touching is not None:
            gdf = gdf[gdf.intersects(shapely.box(*touching.bounds))]
            if cut and len(gdf):
                # before repairing them: Nunavut whole takes 2.5 min to repair, its piece in Alaska's box a second
                gdf = gdf.set_geometry(shapely.clip_by_rect(np.array(gdf.geometry.values), *touching.bounds))
                gdf = gdf[~gdf.geometry.is_empty]
        lines += int(gdf.geom_type.isin(LINE_TYPES).sum())
        if join_by and join_by not in gdf.columns:
            raise SystemExit(f"{os.path.basename(path)} has no attribute {join_by!r}; it has {', '.join(map(str, gdf.columns.drop(gdf.geometry.name)))}")
        if min_km2 > 0 and join_by:
            areas.append(gdf.area.to_numpy())
            names += [None if v is None or v != v or v == "" else v for v in gdf[join_by].tolist()]
        elif min_km2 > 0:
            gdf = gdf[gdf.area >= min_km2 * 1e6]
        kept.append(np.array(gdf.geometry.values))
    geoms = np.concatenate(kept)
    if areas:
        area, total = np.concatenate(areas), {}
        for name, a in zip(names, area):
            total[name] = total.get(name, 0.0) + a
        # without a name: each for itself
        geoms = geoms[np.array([(a if name is None else total[name]) >= min_km2 * 1e6 for name, a in zip(names, area)], dtype=bool)]
    if lines:
        warn(f"{lines:,} lines in {os.path.basename(path)} are not used: only polygons count here"
             + (" (rivers drawn as lines have a setting of their own)" if touching is not None else ""))
    return polys_only((union_in_blocks if in_blocks else shapely.union_all)(shapely.make_valid(geoms))), len(geoms)


# Edges longer than this (degrees) get points in between before they are reprojected: a border along a parallel is one long edge in many files and a
# curve on the map (British Columbia's along 60 N was 36 km off)
LONG_EDGE_DEG = 0.1


def _to_map(gdf, crs, touching=None):
    """Features reprojected to the map. Those that come out with infinite coordinates (other continents of a world file, in a UTM zone) are cut
    to the box around `touching` in their own projection first, and reprojected again; without `touching` they are left out.
    Of a file in degrees, only what is near `touching` is reprojected at all: Antarctica comes out of a northern map's conic projection inside out,
    over all of the map."""
    if touching is not None and gdf.crs.is_geographic:
        gdf = gdf[gdf.intersects(_in_degrees(touching.bounds, crs, gdf.crs))]
    if gdf.crs.is_geographic:
        gdf = gdf.set_geometry(gdf.geometry.segmentize(LONG_EDGE_DEG))
    out = gdf.to_crs(crs)
    bad = ~np.isfinite(out.geometry.bounds.to_numpy()).all(axis=1)
    if not bad.any():
        return out
    keep = out.geometry.values.copy()
    if touching is not None:
        window = gpd.GeoSeries([shapely.segmentize(shapely.box(*touching.bounds), max(touching.bounds[2] - touching.bounds[0],
                                                                                     touching.bounds[3] - touching.bounds[1]) / 50)],
                               crs=crs).to_crs(gdf.crs).iloc[0].envelope
        again = gpd.GeoSeries(shapely.clip_by_rect(np.array(gdf.geometry.values[bad]), *window.bounds), crs=gdf.crs).to_crs(crs)
        keep[bad] = again.values
    out = out.set_geometry(keep)
    return out[np.isfinite(out.geometry.bounds.to_numpy()).all(axis=1)]          # empty ones (bounds NaN) go too


def _in_degrees(bounds, crs, degrees):
    """A box in longitude and latitude (`degrees`, a CRS) that holds the map's box `bounds`, with a little room; around the world if the map
    crosses 180 degrees or has a pole in it."""
    x0, y0, x1, y1 = bounds
    rim = shapely.segmentize(shapely.box(*bounds), max(x1 - x0, y1 - y0) / 50)
    lon, lat = shapely.get_coordinates(gpd.GeoSeries([rim], crs=crs).to_crs(degrees).iloc[0]).T
    if not (np.isfinite(lon).all() and np.isfinite(lat).all()):
        return shapely.box(-360, -90, 360, 90)
    west, south, east, north = lon.min(), lat.min(), lon.max(), lat.max()
    for pole in (-90, 90):
        x, y = shapely.get_coordinates(gpd.GeoSeries([shapely.Point(0, pole)], crs=degrees).to_crs(crs).iloc[0])[0]
        if x0 <= x <= x1 and y0 <= y <= y1:
            south, north, west, east = min(south, pole), max(north, pole), -360, 360
    if east - west > 180:
        west, east = -360, 360
    room = 0.05 * max(east - west, north - south)
    return shapely.box(west - room, south - room, east + room, north + room)


def _portions(path, layer, where):
    """(features, number read) of a vector file, READ_FEATURES at a time. layer: a name, or a list of names whose features are all read."""
    for one in (layer if isinstance(layer, list) else [layer]):
        start = 0
        while True:
            gdf = gpd.read_file(path, skip_features=start, max_features=READ_FEATURES,
                                **{k: v for k, v in (("layer", one), ("where", where)) if v})
            n, start = len(gdf), start + READ_FEATURES
            yield gdf, n
            if n < READ_FEATURES:
                break


def read_lines(path, crs, layer=None, where=None, touching=None):
    """All lines of a vector file, reprojected, as an array of single lines. layer, where, touching: as in read_union."""
    kept = []
    for gdf, n in _portions(path, layer, where):
        if gdf.crs is None:
            raise SystemExit(f"{path} has no CRS; set one in QGIS (Layer Properties -> Source) and save again")
        gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty & gdf.geom_type.isin(LINE_TYPES)].to_crs(crs)
        if touching is not None:
            gdf = gdf[gdf.intersects(shapely.box(*touching.bounds))]
        kept.append(shapely.get_parts(shapely.force_2d(np.array(gdf.geometry.values, dtype=object))))
    return np.concatenate(kept)


def as_list(setting):
    """A setting that is one path or a list of them."""
    return [setting] if isinstance(setting, str) and setting else list(setting or [])


def is_raster(path):
    """A raster source rather than polygons: a raster file (also one inside a packed file), a packed file of rasters, or a folder of tiles."""
    p = Path(path)
    packed, inner = sources.split(p)
    if packed is not None and inner:
        p = Path(inner)
    elif packed is not None:
        names = _packed_names(packed)
        return any(Path(n).suffix.lower() in sources.RASTERS for n in names) and not any(Path(n).suffix.lower() in sources.VECTORS for n in names)
    if p.is_dir():
        found = {f.suffix.lower() for f in p.rglob("*") if f.is_file()}
        return bool(found & sources.RASTERS) and not found & sources.VECTORS
    return p.suffix.lower() in sources.RASTERS


def _packed_names(packed):
    import tarfile
    import zipfile
    try:
        if zipfile.is_zipfile(packed):
            with zipfile.ZipFile(packed) as z:
                return z.namelist()
        with tarfile.open(packed) as t:
            return t.getnames()
    except (OSError, tarfile.TarError):
        return []                                         # not there yet, or damaged: the stage says so when it opens it


RASTER_CELLS_ACROSS = 2000         # the outermost border's first look at a raster: about this many cells along its longer side
FIRST_LOOK = "Reading the land raster, a first look"


def raster_box(C, paths):
    """Bounding box (map CRS) of raster sources, from their files."""
    boxes = []
    for p in paths:
        for f in files_in(p, lambda x: unpack(C, x), None if sources.split(p)[0] else listed(C, p)):
            with rasterio.open(f) as src:
                boxes.append(transform_bounds(src.crs, C["RIO_CRS"], *src.bounds, densify_pts=51))
    if not boxes:
        raise SystemExit(f"no rasters in {', '.join(map(str, paths))}")
    b = np.array(boxes)
    return b[:, 0].min(), b[:, 1].min(), b[:, 2].max(), b[:, 3].max()


def read_raster_union(C, paths, values, cell, box, doing="Reading the raster"):
    """Where raster sources hold one of `values`, as polygons: averaged onto a grid of `cell` m (never finer than the rasters' own cells)
    over `box` (x0, y0, x1, y1 in the map's CRS), a cell counting when at least half of it does, traced along cell edges, then the steps
    evened out by half a cell. paths: files, folders of tiles or packed files; where several overlap, a cell counts if it does in any.
    Returns (geometry, number of polygons)."""
    layers = dem_layers(paths, box, C["RIO_CRS"], -1.0, info, lambda f: unpack(C, f), heights=False, listed=lambda folder: listed(C, folder))
    own = []
    for layer in layers:
        with rasterio.open(layer.path) as src:
            own.append(dem_sources_metres(src))
    if min(own) > cell * 1.05 and doing != FIRST_LOOK:
        info(f"  {', '.join(l.label for l in layers)}: cells of {min(own):,.3g} m, coarser than the {cell:,.3g} m the print could show")
    cell = max(cell, min(own))
    x0, y0, x1, y1 = box
    x0, y0 = math.floor(x0 / cell) * cell, math.floor(y0 / cell) * cell
    W, H = max(1, math.ceil((x1 - x0) / cell)), max(1, math.ceil((y1 - y0) / cell))
    transform = from_origin(x0, y0 + H * cell, cell, cell)
    share, found = np.zeros((H, W), dtype=np.float32), set()
    windows = list(_windows(W, H, 1024))
    for layer in layers:
        _read_cover(C, None, layer, cell, values, transform, windows, share, found, len(layers) > 1, doing)
    if not found:
        warn(f"none of the values {', '.join(f'{v:g}' for v in values)} is in {', '.join(l.label for l in layers)} on this map")
    mask = share >= 0.5
    del share
    polys = [shapely.geometry.shape(g) for g, _ in shapes(mask.astype(np.uint8), mask=mask, transform=transform, connectivity=4)]
    if not polys:
        return Polygon(), 0
    even = shapely.make_valid(shapely.simplify(np.asarray(polys, dtype=object), cell / 2, preserve_topology=True))
    return polys_only(union_in_blocks(even)), len(polys)


def dem_sources_metres(src):
    """A raster's cell size in metres, roughly (as dem_sources counts it)."""
    return max(src.res) * (111_320.0 if src.crs.is_geographic else src.crs.linear_units_factor[1])


def part_gpkg(path):
    """Name to write a gpkg under until it is finished, without leftovers of a stopped run (SQLite would take over an old journal)."""
    tmp = str(path) + ".part.gpkg"
    for end in ("", "-journal", "-wal", "-shm"):
        if os.path.exists(tmp + end):
            os.remove(tmp + end)
    return tmp


def write_layers(path, layers, crs, put=replace_file):
    """Write {layer name: GeoDataFrame} to one gpkg (replaced as a whole; empty layers are left out)."""
    tmp = part_gpkg(path)
    n = 0
    for name, gdf in layers.items():
        if len(gdf):
            gdf.set_crs(crs, allow_override=True).to_file(tmp, layer=name, driver="GPKG")
            n += 1
    if n == 0:                         # nothing to show: still write a valid (empty) file
        gpd.GeoDataFrame({"note": []}, geometry=[], crs=crs).to_file(tmp, layer="empty", driver="GPKG")
    put(tmp, path)


def parts_gdf(geoms, crs, **cols):
    geoms = [g for g in geoms if g is not None and not g.is_empty]
    area = [g.area / 1e6 for g in geoms]
    return gpd.GeoDataFrame({**{k: v for k, v in cols.items()}, "area_km2": area}, geometry=geoms, crs=crs)


CHUNK = 2048                       # cells per side of a processing window
SAMPLES = 8                        # land cover far finer than the cell (twice this many source cells across it or more): points per side of a cell


class PerThread:
    """Open files for in_threads: GDAL wants a handle for each thread. Closed at the end of the with block."""

    def __init__(self, opener):
        self.opener, self.mine, self.all = opener, threading.local(), []

    def get(self):
        if not hasattr(self.mine, "files"):
            self.mine.files = self.opener()
            self.all.append(self.mine.files)
        return self.mine.files

    def __enter__(self):
        return self

    def __exit__(self, *_):
        for f in self.all:
            f.close()


def _windows(width, height, size=CHUNK):
    for r in range(0, height, size):
        for c in range(0, width, size):
            yield Window(c, r, min(size, width - c), min(size, height - r))


def _profile(transform, width, height, nodata, crs, dtype="float32"):
    return dict(driver="GTiff", dtype=dtype, count=1, width=width, height=height, crs=crs, transform=transform,
                nodata=nodata, tiled=True, blockxsize=512, blockysize=512, compress="deflate",
                predictor=3 if dtype == "float32" else 2, BIGTIFF="IF_SAFER")


def _mask_to_gdf(mask, transform, crs):
    """True cells of a bool array -> dissolved polygons (one feature per connected area, with area_km2)."""
    if not mask.any():
        return parts_gdf([], crs)
    geoms = [shapely.geometry.shape(g) for g, v in shapes(mask.astype(np.uint8), mask=mask, transform=transform, connectivity=8) if v]
    return parts_gdf(list(shapely.get_parts(shapely.union_all(geoms))), crs)


def _read_cover(C, pre, layer, res, classes, transform, windows, out, found, several, doing="Reading land cover"):
    """The share of the wanted classes of one group of tiles, into `out` (the higher where it has some already).
    pre: the section's prefix or the setting's name, for the warning about coarse cells; None = no warning."""
    src_path, keep = layer.path, layer.memory               # noqa: F841 (keeps the virtual raster alive)
    files = PerThread(lambda: rasterio.open(src_path))
    with rasterio.open(src_path) as src:
        if src.crs is None:
            raise SystemExit(f"{src_path} has no CRS")
        if pre and src.crs.is_projected and src.crs.linear_units in ("metre", "meter") and max(src.res) > res * 1.05:
            warn(f"{layer.label} has {max(src.res):g} m cells, coarser than {f'{pre}_RES_M' if pre.isupper() else pre} = {res:g}")
        cell_m = (max(src.res) if src.crs.linear_units in ("metre", "meter") else None) if src.crs.is_projected else src.res[1] * 111_320
        sampled = cell_m is not None and cell_m * 2 * SAMPLES <= res
        cells = (1024 * res / max(src.res)) ** 2 if src.crs.is_projected else 1e8           # of the source in a window, about 10 bytes each
    threads = THREADS if sampled else max(1, min(THREADS, int(2e9 / (10 * cells))))

    def sample(win):
        """Far finer source (10 m land cover in degrees near the pole: a window would be billions of cells): SAMPLES x SAMPLES
        points per cell, nearest, through GDAL's warper, which reads the source in pieces of its own. No overviews: those of
        WorldCover are by majority, which shrinks the rarer classes."""
        src = files.get()
        t = rasterio.windows.transform(win, transform) @ Affine.scale(1 / SAMPLES)
        a = np.zeros((win.height * SAMPLES, win.width * SAMPLES), dtype=src.dtypes[0])
        reproject(rasterio.band(src, 1), a, dst_transform=t, dst_crs=C["RIO_CRS"], resampling=Resampling.nearest,
                  src_nodata=src.nodata, dst_nodata=src.nodata, init_dest_nodata=src.nodata is not None, num_threads=1)
        hit = np.isin(a, classes)
        if not hit.any():
            return None, ()
        part = hit.reshape(win.height, SAMPLES, win.width, SAMPLES).sum(axis=(1, 3), dtype=np.uint16).astype(np.float32) / SAMPLES ** 2
        return part, [c for c in classes if (a == c).any()]

    def read(win):
        if sampled:
            return sample(win)
        src = files.get()
        t = rasterio.windows.transform(win, transform)
        b = rasterio.windows.bounds(win, transform)
        sw = from_bounds(*transform_bounds(C["RIO_CRS"], src.crs, *b, densify_pts=51), src.transform)
        m = 4 + math.ceil(res / max(src.res)) if src.crs.is_projected else 64      # source cells read around the window
        c0, r0 = max(0, math.floor(sw.col_off) - m), max(0, math.floor(sw.row_off) - m)
        c1 = min(src.width, math.ceil(sw.col_off + sw.width) + m)
        r1 = min(src.height, math.ceil(sw.row_off + sw.height) + m)
        if c1 <= c0 or r1 <= r0:
            return None, ()                               # outside the source: no vegetation
        sw = Window(c0, r0, c1 - c0, r1 - r0)
        a = src.read(1, window=sw)
        hit = np.isin(a, classes)
        if not hit.any():
            return None, ()
        part = np.zeros((win.height, win.width), dtype=np.float32)
        reproject(hit.astype(np.float32), part, src_transform=src.window_transform(sw), src_crs=src.crs, dst_transform=t,
                  dst_crs=C["RIO_CRS"], resampling=Resampling.average, tolerance=0.001)
        return part, np.unique(a[hit]).tolist()

    with files:
        for i, (win, (part, there)) in enumerate(zip(windows, in_threads(read, windows, threads)), 1):
            chunk_progress(i, len(windows), doing + (f", {layer.label}" if several else ""))
            found.update(there)
            if part is not None:
                rows, cols = slice(win.row_off, win.row_off + win.height), slice(win.col_off, win.col_off + win.width)
                out[rows, cols] = np.maximum(out[rows, cols], part)


def open_path(C, path):
    """A vector source to open, unpacked first if it is packed."""
    return sources.local(path, unpacked(C), info=info, shared=sources.shared_folder(C["_PROJECT"]))


def raw_files(C, paths):
    """The files of these sources, for a signature: of a folder of tiles only those on the project's list."""
    return [f for p in paths for f in (raster_files(C, [p]) if Path(p).is_dir() else [p])]


def read_sources(C, files, values, cell, box, where=None, **vector):
    """The polygons of these files, rasters and vector files alike: rasters where they hold one of `values`, traced on `cell` m over `box`; vector
    files with read_union and `vector` (layer, touching, ...). Returns (geometry, number of features or polygons)."""
    rasters, vectors = [p for p in files if is_raster(p)], [p for p in files if not is_raster(p)]
    found, n = [], 0
    if rasters:
        g, k = read_raster_union(C, rasters, values, cell, box, f"Reading {', '.join(Path(p).name for p in rasters)}")
        found.append(g)
        n += k
    if vectors:
        local = [open_path(C, p) for p in vectors]
        g, k = read_union(local if len(local) > 1 else local[0], C["CRS"], where=where, **vector)
        found.append(g)
        n += k
    return (found[0] if len(found) == 1 else polys_only(shapely.union_all(found))), n


CELL = "{cell}"                    # in a source path: the raster comes in several cell sizes, one folder or file each


def filled_in(path, cells, want, what="the source"):
    """A source path with {cell} in it, filled in with the coarsest of `cells` no coarser than `want` (m), or the finest there is; want None =
    the coarsest. So a map only ever downloads the one size it needs."""
    if CELL not in str(path):
        return path
    if not isinstance(cells, list) or not cells or not all(isinstance(c, (int, float)) and not isinstance(c, bool) and c > 0 for c in cells):
        raise SystemExit(f"{what} has {CELL} in it: the cell sizes it comes in are needed too, in m, e.g. [90, 30, 15]")
    cells = sorted(set(cells), reverse=True)
    pick = cells[0] if want is None else next((c for c in cells if c <= want * 1.001), cells[-1])
    return str(path).replace(CELL, f"{pick:g}")


class Record:
    """What a step wrote down about its result: its signature then, and what the files were like, so changes made by hand are noticed."""

    def __init__(self, path):
        self.path = Path(path)

    def read(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:                                      # none yet, or damaged: as if it had never run
            return {}

    def write(self, rec):
        tmp = self.path.with_name(self.path.name + ".part")
        tmp.write_text(json.dumps(rec), encoding="utf-8")
        os.replace(tmp, self.path)

    def edited(self, path):
        """True if the result was changed since the step wrote it. `unfinished` is there when the step was stopped around that moment: then the
        file can be the result before that run or the new one, and neither is an edit."""
        rec, path = self.read(), Path(path)
        made, new = rec.get("results", {}).get(path.name), rec.get("unfinished", {}).get(path.name)
        if not (made or new) or not path.exists():
            return False
        if made and made["stamp"] == [list(s[1:]) for s in _file_stamp(path, exact=True)]:
            return False
        return content_id(path) not in (made and made["content"], new)

    def put(self, tmp, out, replace=None):
        """Move a finished result to its place. The record says so first: if the run is stopped before `done`, the step runs again, and the new
        file isn't taken for one edited by hand."""
        rec = self.read()
        rec.update(sig=None, unfinished={**rec.get("unfinished", {}), Path(out).name: content_id(tmp)})
        self.write(rec)
        (replace or replace_file)(tmp, out)

    def done(self, sig, outs):
        content = self.read()["unfinished"]
        self.write({"sig": sig, "time": time.ctime(),
                    "results": {out.name: {"stamp": [s[1:] for s in _file_stamp(out, exact=True)], "content": content[out.name]} for out in outs}})
