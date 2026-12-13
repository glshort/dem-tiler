"""Shared by build_tiles.py and prep_inputs.py: projection and print-scale rules, so both scripts always agree."""
import os

from pyproj import CRS as _ProjCRS

_SIZE_AXES = ("long", "width", "height")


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
    return f"EPSG:{epsg} ({crs.name})" if epsg else crs.name


def map_extent_m(ocean_path, crs):
    """(width, height) in projected metres of the ocean border's bounding box (map axes: x east, y north)."""
    import geopandas as gpd
    g = gpd.read_file(ocean_path)
    if g.crs is None:
        raise SystemExit(f"{ocean_path} has no CRS")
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


def print_scale(ocean_path, crs, size_mm, axis, env_key=None):
    """SCALE (1 : SCALE) that makes the ocean border's bounding box PRINT_SIZE_MM along `axis`:
    long = the longer of width and height, width = east-west, height = north-south.
    env_key: cache the result in this environment variable, so worker processes (which re-import the script) reuse it."""
    if env_key and os.environ.get(env_key):
        return float(os.environ[env_key])
    w, h = map_extent_m(ocean_path, crs)
    real_m = {"long": max(w, h), "width": w, "height": h}[axis]
    scale = real_m * 1000.0 / float(size_mm)
    if env_key:
        os.environ[env_key] = repr(scale)
    return scale


def cell_size_m(scale, nozzle_mm, ratio):
    """Real-world size (m) of one mesh cell: CELL_NOZZLE_RATIO x NOZZLE_MM on the print, rounded to whole metres."""
    return max(1.0, round(nozzle_mm * ratio * scale / 1000.0))
