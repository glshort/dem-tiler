"""Height rasters for the DEM stage: single files, and folders of tiles as most agencies hand them out.

The tiles of a folder that fit together (same projection and cell size) are joined into one virtual raster first. Warped one by one, every
tile would leave a seam: a cell of the print that lies across two of them would only see one. Land cover comes in tiles too (heights=False).
Packed downloads (.zip, .tar.gz) count as folders: `unpack` turns one into the folder it was unpacked into."""
import os
from pathlib import Path
from typing import NamedTuple
from xml.sax.saxutils import escape, quoteattr

import rasterio
from rasterio.io import MemoryFile
from rasterio.warp import transform_bounds

from tiler.core.sources import is_packed, split

SUFFIXES = {".tif", ".tiff", ".img", ".hgt", ".dt0", ".dt1", ".dt2", ".bil", ".flt", ".asc", ".jp2", ".vrt"}
ESRI_GRID = "w001001.adf"              # an Esri grid is a folder; this is the file with its cells
# what comes along with the heights in some downloads: error and count layers, pictures. Masks are found by their type (bytes)
NOT_HEIGHTS = ("_hem", "_num", "_mad", "_count", "_countmt", "_datamask", "_hillshade", "_browse", "_slope", "_aspect", "_mindate", "_maxdate")


class Layer(NamedTuple):
    label: str
    path: str                          # for rasterio.open; a virtual raster in memory for tiles
    memory: object = None              # keeps that one alive


def files_in(source, unpack=None, only=None):
    """The raster files of a source, sorted by name: the file itself, or everything in a folder and its subfolders. Packed files count as
    folders; without `unpack` they are listed as they are (enough to tell whether anything changed).
    only: the files in the folder that count (paths below `source`), None = all."""
    p = Path(source)
    packed, inner = split(p)
    if packed is not None and not inner:
        return [str(p)] if unpack is None else files_in(unpack(p), unpack)
    if not p.is_dir():
        return [str(p)]                # also if it is not there: the caller says so
    every = [f for f in p.rglob("*") if (only is None or f in only) and f.is_file()]
    found = [f for f in every if f.suffix.lower() in SUFFIXES or f.name.lower() == ESRI_GRID]
    found = [f for f in found if f.suffix.lower() != ".vrt"] or found          # usually an index of the tiles next to it
    packs = [f for f in every if is_packed(f)]
    if packs and unpack is not None:
        found += [Path(g) for f in packs for g in files_in(unpack(f), unpack)]
    elif packs:
        found += packs
    if not found:
        other = sum(f.suffix.lower() in (".7z", ".rar", ".gz") for f in every)
        raise SystemExit(f"no rasters in {p}" + (f", only {other} packed files of a kind this can't unpack (.7z, .rar): unpack them first" if other else ""))
    return [str(f) for f in sorted(found, key=lambda f: (f.name.lower(), str(f)))]


def _metres(src):
    """Cell size in metres, roughly."""
    return max(src.res) * (111_320.0 if src.crs.is_geographic else src.crs.linear_units_factor[1])


def _near(src, bounds, crs):
    """Does the tile reach the map? bounds in crs."""
    try:
        x0, y0, x1, y1 = transform_bounds(crs, src.crs, *bounds, densify_pts=51)
    except rasterio.errors.RasterioError:
        return True                    # can't tell
    if not all(map(_finite, (x0, y0, x1, y1))) or x0 > x1:
        return True                    # the map lies across the edge of this projection (180 degrees)
    b, pad = src.bounds, 2 * max(src.res)
    return b.left <= x1 + pad and b.right >= x0 - pad and b.bottom <= y1 + pad and b.top >= y0 - pad


def _finite(v):
    return v == v and abs(v) != float("inf")


def _join(tiles, nodata, heights=True):
    """One virtual raster (GDAL's VRT format) of tiles with the same projection and cell size. Where they overlap, the last one wins.
    Land cover tiles (heights False) without a nodata value of their own: 0 is taken as none (no land cover source has a class 0; county
    files padded with 0 to their rectangle would otherwise cover their neighbours)."""
    rx, ry = tiles[0]["res"]
    x0, y1 = min(t["bounds"].left for t in tiles), max(t["bounds"].top for t in tiles)
    W = round((max(t["bounds"].right for t in tiles) - x0) / rx)
    H = round((y1 - min(t["bounds"].bottom for t in tiles)) / ry)
    out = [f'<VRTDataset rasterXSize="{W}" rasterYSize="{H}"><SRS>{escape(tiles[0]["crs"].to_wkt())}</SRS>',
           f"<GeoTransform>{x0!r}, {rx!r}, 0, {y1!r}, 0, {-ry!r}</GeoTransform>",
           f'<VRTRasterBand dataType="Float32" band="1"><NoDataValue>{nodata!r}</NoDataValue>']
    for t in tiles:
        w, h = t["size"]
        own = float(t["nodata"]) if t["nodata"] is not None else nodata if heights else 0.0
        out.append(f'<ComplexSource><SourceFilename relativeToVRT="0">{escape(t["path"])}</SourceFilename><SourceBand>1</SourceBand>'
                   f'<SourceProperties RasterXSize="{w}" RasterYSize="{h}" DataType={quoteattr(t["type"])} '
                   f'BlockXSize="{t["block"][1]}" BlockYSize="{t["block"][0]}"/>'
                   f'<SrcRect xOff="0" yOff="0" xSize="{w}" ySize="{h}"/>'
                   f'<DstRect xOff="{round((t["bounds"].left - x0) / rx)}" yOff="{round((y1 - t["bounds"].top) / ry)}" xSize="{w}" ySize="{h}"/>'
                   f"<NODATA>{own!r}</NODATA></ComplexSource>")
    out.append("</VRTRasterBand></VRTDataset>")
    return MemoryFile("".join(out).encode("utf-8"), ext=".vrt")


_GDAL_TYPES = {"uint8": "Byte", "int8": "Int8", "int16": "Int16", "uint16": "UInt16", "int32": "Int32", "uint32": "UInt32", "float32": "Float32", "float64": "Float64"}


def _folder_layers(folder, bounds, crs, nodata, info, unpack, heights, only):
    name, groups, off_map, left_out = os.path.basename(os.path.normpath(folder)), {}, 0, []
    files = files_in(folder, unpack, only)
    others = len(files_in(folder)) - len(files_in(folder, only=only)) if only is not None else 0
    for path in files:
        if heights and Path(path).stem.lower().endswith(NOT_HEIGHTS):
            left_out.append(path)
            continue
        try:
            src = rasterio.open(path)
        except rasterio.errors.RasterioIOError as e:
            raise SystemExit(f"{path} can't be read: {e}. Download it again, or take it out of the folder")
        with src:
            if src.count > 1 or src.dtypes[0] not in _GDAL_TYPES or (heights and src.dtypes[0] == "uint8"):     # a picture or a mask
                left_out.append(path)
                continue
            if src.crs is None:
                raise SystemExit(f"{path} has no CRS")
            if not _near(src, bounds, crs):
                off_map += 1
                continue
            t = src.transform
            plain = t.b == t.d == 0 and t.a > 0 > t.e
            # cell sizes that differ in the last digits are the same
            key = (src.crs.to_wkt(), *(f"{v:.6g}" for v in src.res)) if plain else path
            groups.setdefault(key, []).append({"path": path, "crs": src.crs, "res": src.res, "bounds": src.bounds, "size": (src.width, src.height),
                                               "nodata": src.nodata, "type": _GDAL_TYPES[src.dtypes[0]], "block": src.block_shapes[0],
                                               "metres": _metres(src)})
    used = sum(map(len, groups.values()))
    info(f"  {name}: {used:,} of {len(files):,} rasters are on the map" + (f", {off_map:,} are not" if off_map else "")
         + (f"; left out {len(left_out):,} that hold no {'heights' if heights else 'classes'} ({', '.join(os.path.basename(p) for p in left_out[:3])}{', ...' if len(left_out) > 3 else ''})"
            if left_out else "")
         + (f"; {others:,} more in this folder aren't in this project's SOURCES.md and not used" if others else ""))
    layers = []
    for tiles in sorted(groups.values(), key=lambda g: g[0]["metres"]):        # the finest first; within a group a later name (often a date) wins
        if len(tiles) == 1:
            layers.append(Layer(f"{name}/{os.path.basename(tiles[0]['path'])}", tiles[0]["path"]))
        else:
            memory = _join(tiles, nodata, heights)
            layers.append(Layer(f"{name}: {len(tiles):,} tiles of {tiles[0]['metres']:.3g} m cells", memory.name, memory))
    return layers


def dem_layers(sources, bounds, crs, nodata, info, unpack, heights=True, listed=lambda folder: None, owners=None):
    """What to read, the first with data wins. bounds: of the map, in crs. unpack(packed file) -> the folder it was unpacked into.
    listed(folder) -> `only` of files_in. owners: a list that gets, for each layer, the number of the source it comes from."""
    layers = []
    for i, s in enumerate(sources):
        mine = _source_layers(s, bounds, crs, nodata, info, unpack, heights, listed)
        layers += mine
        if owners is not None:
            owners += [i] * len(mine)
    if not layers:
        raise SystemExit("none of the height rasters in DEM_SOURCES is on this map")
    return layers


def _source_layers(s, bounds, crs, nodata, info, unpack, heights, listed):
    packed, inner = split(s)
    if packed is not None and inner:
        path = str(unpack(packed) / inner)
        if not os.path.isdir(path):
            return [Layer(f"{packed.name}/{inner}", path)]
        s = path
    if os.path.isdir(s) or packed is not None:
        return _folder_layers(s, bounds, crs, nodata, info, unpack, heights, listed(s) if packed is None else None)
    return [Layer(os.path.basename(s), s)]
