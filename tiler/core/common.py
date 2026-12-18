"""Shared by build_tiles.py and prep_inputs.py: projection and print-scale rules, so both scripts always agree;
also text output and file fingerprints that work the same on every system."""
import hashlib
import re
import sys

from pyproj import CRS as _ProjCRS

_SIZE_AXES = ("long", "width", "height")


def utf8_output():
    """Write UTF-8 when the output goes to a file or another program, whatever the system's own encoding is (a terminal handles its own)."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="replace")


KEYS = "bowties"                   # the same for the keys of the bow-tie connectors, all in one file
LAYOUT = "layout"                  # goes by this name among the tiles: the layout templates (tiles' own file names start with tile_)


def file_bytes_id(path):
    """Fingerprint of a file's bytes."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 24), b""):
            h.update(block)
    return h.hexdigest()


def vector_id(path):
    """Fingerprint of the layer the tiler reads from a vector file: shapes, attributes and CRS. The file itself won't do: opening a gpkg
    in QGIS already changes it."""
    import geopandas as gpd
    gdf = gpd.read_file(path)
    h = hashlib.sha256((gdf.crs.to_wkt() if gdf.crs else "").encode())
    for name in gdf.columns.drop(gdf.geometry.name):
        h.update(repr((name, gdf[name].tolist())).encode("utf-8", "replace"))
    for wkb in gdf.geometry.to_wkb():
        h.update(wkb if wkb is not None else b"none")
    return h.hexdigest()


def parse_crs(value):
    """CRS from the config: an EPSG number (3338), 'EPSG:3338', a PROJ string or WKT. Must be projected, in metres,
    because every distance and size in the scripts is in metres on the map."""
    try:
        crs = _ProjCRS.from_user_input(value)
    except Exception as e:
        raise SystemExit(f"config: CRS {value!r} is not a valid coordinate reference system ({e})")
    if not crs.is_projected:
        raise SystemExit(f"config: CRS {value!r} ({crs.name}) is not projected (it is in degrees). Use a projected CRS in metres, "
                         f"e.g. a UTM zone or a Lambert / Albers projection centred on the area")
    units = {a.unit_name for a in crs.axis_info[:2]}
    if not units <= {"metre", "meter"}:
        raise SystemExit(f"config: CRS {value!r} ({crs.name}) is in {', '.join(sorted(units))}, not metres")
    return crs


def crs_label(crs):
    epsg = crs.to_epsg()
    if epsg:
        return f"EPSG:{epsg} ({crs.name})"
    return crs.name if crs.name != "unknown" else f"{crs.coordinate_operation.method_name}, made to measure"          # from a PROJ string


def tile_id_column(columns, wanted=None):
    """The column of the tile grid that names the tiles: `wanted` (TILE_ID_FIELD) or a usual name; None if there is none."""
    if wanted:
        if wanted not in columns:
            raise ValueError(f"TILE_ID_FIELD {wanted!r} not found; grid columns are {columns}")
        return wanted
    lower = {str(c).lower(): c for c in columns}
    for cand in ("tile_id", "tileid", "tile_no", "tile", "grid_id", "id", "fid"):
        if cand in lower:
            return lower[cand]
    return None


def tile_label(value, idx):
    """A tile's name from its value in that column, or else its place in the file."""
    import pandas as pd
    if pd.isna(value):
        return str(idx + 1)
    if isinstance(value, float) and value.is_integer():      # numpy's float64 is a float too
        value = int(value)
    return str(value)


def _safe_name(label):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", label).strip("._") or "x"


def tile_tags(labels):
    """({row: file stem}, [(name, how often)] of the names used more than once) from {row: tile label}: numbers get a zero in front up to 2 digits,
    repeated names their row number behind."""
    tags, seen = {}, {}
    for i, lab in labels.items():
        tags[i] = "tile_" + (f"{int(lab):02d}" if lab.isdigit() else _safe_name(lab))
        seen.setdefault(tags[i], []).append(i)
    repeated = {base: ids for base, ids in seen.items() if len(ids) > 1}
    for base, ids in repeated.items():
        for i in ids:
            tags[i] = f"{base}_r{i + 1}"
    return tags, [(base[5:], len(ids)) for base, ids in repeated.items()]


def map_extent_m(border_path, crs):
    """(width, height) in projected metres of the outermost border's bounding box (map axes: x east, y north)."""
    import geopandas as gpd
    g = gpd.read_file(border_path)
    if g.crs is None:
        raise SystemExit(f"{border_path} has no CRS")
    x0, y0, x1, y1 = g.to_crs(crs).total_bounds
    return float(x1 - x0), float(y1 - y0)


def check_print_settings(size_mm, axis, nozzle_mm, ratio):
    if not (isinstance(size_mm, (int, float)) and size_mm > 0):
        raise SystemExit("config: PRINT_SIZE_MM must be a number > 0")
    if axis not in _SIZE_AXES:
        raise SystemExit(f"config: PRINT_SIZE_AXIS must be one of {', '.join(_SIZE_AXES)}, got {axis!r}")
    if not nozzle_mm > 0:
        raise SystemExit("config: NOZZLE_MM must be > 0")
    if not 0.1 <= ratio <= 4.0:
        raise SystemExit("config: CELL_NOZZLE_RATIO must be from 0.1 to 4")


def print_scale(border_path, crs, size_mm, axis):
    """SCALE (1 : SCALE) that makes the outermost border's bounding box PRINT_SIZE_MM along `axis`:
    long = the longer of width and height, width = east-west, height = north-south."""
    w, h = map_extent_m(border_path, crs)
    real_m = {"long": max(w, h), "width": w, "height": h}[axis]
    return real_m * 1000.0 / float(size_mm)


def cell_size_m(scale, nozzle_mm, ratio):
    """Real-world size (m) of one mesh cell: CELL_NOZZLE_RATIO x NOZZLE_MM on the print, rounded to whole metres."""
    return max(1.0, round(nozzle_mm * ratio * scale / 1000.0))
