"""prep_inputs.py: rebuild the tiler's input layers (land mask, unmapped land, DEM, vegetation, glaciers, surface water) from the raw source data,
and make an outermost border, a first tile grid and the places of the connectors and the mounting holes if you have none of your own.

Run from the repository folder:

    python -m tiler.core.prep_inputs <project>/prep.toml                     # every stage that is out of date
    python -m tiler.core.prep_inputs <project>/prep.toml --only dem          # just these stages (comma-separated)
    python -m tiler.core.prep_inputs <project>/prep.toml --force             # redo the stages even if nothing changed
    python -m tiler.core.prep_inputs <project>/prep.toml --overwrite-edits   # replace results that were edited by hand
    python -m tiler.core.prep_inputs <project>/prep.toml --status            # only say which stages are out of date; changes nothing

Each stage writes its result to INTERIM_FOLDER plus a *_debug.gpkg showing what it changed. A stage is skipped when its inputs,
settings and the outputs of the stages it depends on are unchanged since its last run (recorded in INTERIM_FOLDER/<stage>.sig.json).
A result you edited by hand is used as it is; a stage that would have to overwrite it stops (the outermost border, the tile grid, the
connectors and the mounting holes, which are meant to be edited, stay in use instead). Better: draw changes in the edits files
(BORDER_EDITS, LAND_EDITS, UNMAPPED_EDITS, ALL_VEG_EDITS, CROPS_EDITS, FOREST_EDITS, ICE_EDITS, WATER_EDITS), which are applied on every run.
"""
import argparse
import hashlib
import json
import math
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, NamedTuple

import numpy as np
import geopandas as gpd
import shapely
from shapely.geometry import Polygon, MultiPolygon, box
import rasterio
from rasterio.enums import Resampling
from rasterio.features import shapes, sieve
from rasterio.transform import from_origin
from rasterio.crs import CRS as RioCRS
try:
    import tomllib
except ModuleNotFoundError:        # Python < 3.11: pip install tomli
    import tomli as tomllib

from tiler.core.coast import ease_coast
from tiler.core import relief
from tiler.core.tile_grid import largest_tile_mm, make_grid
from tiler.core.config import SLICERS, check_old_names, load_config as load_tiler_config, template_file, template_printer
from tiler.core.layout import (EDGE_TOL_MM, Bowtie, bowtie_pockets, check_grid, exclude_tag, grid_clip_box, load_bowties, load_outline,
                               parse_template_settings, place_bowties, plate_check, read_template_raw, template_bed_size, tower_box)
from tiler.core.mount_holes import place_holes
from tiler.core import cover_catalog
from tiler.core import dem_catalog
from tiler.core import fetch
from tiler.core import gpkg_extent
from tiler.core import print_sizes
from tiler.core.nodes import border as border_node, dem as dem_node, heights as heights_node, land as land_node
from tiler.core.nodes.region import Outline
from tiler.core import sources
from tiler.core import water_catalog
from tiler.core.dem_sources import dem_layers
from tiler.core import prep_tools
from tiler.core.prep_tools import (  # noqa: F401  (some only for those who import them from here)
    event, info, detail, warn, _fmt_dur, step, chunk_progress, _file_stamp, stage_signature, content_id, _content_id, unpacked, unpack, listed,
    raster_files, Download, ByHand, need_files, download, replace_file, polys_only, THREADS, in_threads, union_in_blocks, LINE_TYPES,
    READ_FEATURES, read_union, _to_map, _portions, read_lines, is_raster, _packed_names, RASTER_CELLS_ACROSS, FIRST_LOOK, raster_box,
    read_raster_union, dem_sources_metres, part_gpkg, write_layers, parts_gdf, CHUNK, SAMPLES, PerThread, _windows, _profile, _mask_to_gdf,
    _read_cover, CELL, filled_in, open_path, read_sources)
from tiler.core.common import parse_crs, crs_label, check_print_settings, print_scale, cell_size_m, map_extent_m, file_bytes_id, tile_id_column, tile_label, utf8_output

_REQUIRED = {
    "general": ("BUILD_CONFIG", "INTERIM_FOLDER"),
    "land_mask": ("LAND_SOURCE", "LAND_MIN_ISLAND_KM2", "LAND_FILL_HOLES_KM2", "LAND_CLIP_PAD_KM"),
    "dem": ("DEM_SOURCES", "DEM_RESAMPLING", "DEM_FILL_MAX_DIST_KM", "DEM_FILL_SMOOTHING"),
}
_COVER_KEYS = ("SOURCE", "CLASSES", "RES_M", "MIN_COVER", "MIN_PATCH_KM2", "CLOSE_GAPS_M", "GROW_M", "FILL_HOLES_KM2", "SMOOTH_PASSES")
_COVER_NEEDED = ("SOURCE", "CLASSES", "MIN_COVER", "SMOOTH_PASSES")    # the others are sizes: see print_sizes.py
_OPTIONAL_STAGES = {"outer_border": ("BORDER_MARGIN_MM", "BORDER_CLOSE_GAPS_MM", "BORDER_SMOOTH_MM", "BORDER_SMOOTH_PASSES", "BORDER_STRAIGHT_MIN_MM",
                                     "BORDER_MIN_PART_PERCENT"),
                    "tile_grid": ("GRID_TILE_MARGIN_MM", "GRID_JOIN_BELOW_PERCENT"),
                    "bowties": ("BOWTIE_WIDTH_MM", "BOWTIE_WAIST_MM", "BOWTIE_LENGTH_MM", "BOWTIE_WALL_MM"),
                    "mount_points": ("MOUNT_EDGE_MM", "MOUNT_OVERHANG_MM"),
                    "layout_border": ("LAYOUT_SETBACK_MM",),
                    "unmapped": ("UNMAPPED_SOURCE", "UNMAPPED_MIN_ISLAND_KM2"),      # required only if the section is there
                    "dem_collect": ("DEM_KIND",),
                    "cover_collect": ("COVER_PROVIDER",),
                    "water_collect": ("WATER_PROVIDER",),
                    "all_veg": tuple(f"ALL_VEG_{k}" for k in _COVER_NEEDED),
                    "crops": tuple(f"CROPS_{k}" for k in _COVER_NEEDED),
                    "forest": tuple(f"FOREST_{k}" for k in _COVER_NEEDED),
                    "ice": ("ICE_SOURCE",),
                    "water": ("WATER_SOURCE",),
                    "info": ()}                                      # its settings are all optional: the section alone switches it on
_OPTIONAL = ("VERBOSE", "BORDER_JOIN_ISLANDS_MM", "BORDER_MIN_PART_MM2", "BORDER_SEA_MM", "BORDER_NEIGHBOURS", "BORDER_NEIGHBOURS_WHERE", "BORDER_EDITS", "LAND_SOURCE_LAYER", "LAND_SOURCE_VALUES", "LAND_SOURCE_CELLS", "LAND_WHERE", "LAND_BOX", "LAND_EDITS", "UNMAPPED_SOURCE_LAYER", "UNMAPPED_WHERE", "UNMAPPED_EASE_RATIO", "UNMAPPED_EASE_MAX_M",
             "UNMAPPED_EDITS", "DEM_RES_M", "COVER_YEAR", "WATER_EXTRA",
             "ALL_VEG_EDITS", "CROPS_EDITS", "FOREST_EDITS", "ICE_SOURCE_LAYER", "ICE_SOURCE_VALUES", "ICE_SOURCE_CELLS", "ICE_EDITS",
             "WATER_SOURCE_LAYER", "WATER_WHERE", "WATER_JOIN_BY", "WATER_EDITS",
             "WATER_LINES_SOURCE", "WATER_LINES_SOURCE_LAYER", "WATER_LINES_WHERE",
             "GRID_LINES", "BOWTIE_SMALLER_SIZES", "BOWTIE_TWO_FROM_WIDTHS", "BOWTIE_TWO_INSET", "REGION", "REGION_TEMPLATE", "REGION_CODE", *print_sizes.KEYS)
_PATH_KEYS = ("BUILD_CONFIG", "INTERIM_FOLDER", "BORDER_NEIGHBOURS", "BORDER_EDITS", "LAND_SOURCE", "LAND_EDITS", "UNMAPPED_EDITS",
              "ALL_VEG_SOURCE", "ALL_VEG_EDITS", "CROPS_SOURCE", "CROPS_EDITS", "FOREST_SOURCE", "FOREST_EDITS", "ICE_EDITS",
              "WATER_EDITS")
_PATH_LIST_KEYS = ("DEM_SOURCES",)
_ONE_OR_MORE = ("WATER_SOURCE", "WATER_LINES_SOURCE", "UNMAPPED_SOURCE", "ICE_SOURCE")       # a path, or a list of them


# ---------------------------------------------------------------- config
def load_config(path, **changes):
    """changes: values to use instead of those in the tiler's config (BUILD_CONFIG); only to find out the state of the stages."""
    try:
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
    except FileNotFoundError:
        raise SystemExit(f"Config file not found: {path}")
    except tomllib.TOMLDecodeError as e:
        raise SystemExit(f"Config file {path} is not valid TOML: {e}")
    check_old_names(path, raw)
    C = {"_PROJECT": path.parent}                       # its SOURCES.md says which of the shared sources are this project's
    for section, table in raw.items():
        if not isinstance(table, dict):
            raise SystemExit(f"{path}: '{section}' must be inside a [section] header")
        for k, v in table.items():
            if k in C:
                raise SystemExit(f"{path}: key {k} appears more than once")
            C[k] = v
    required = {k for keys in _REQUIRED.values() for k in keys}
    for section, keys in _OPTIONAL_STAGES.items():
        if section in raw:
            required |= set(keys)
        else:
            C.update({k: None for k in keys if k not in C})
    missing, unknown = sorted(required - set(C)), sorted(set(C) - {"_PROJECT"} - required - set(_OPTIONAL) - {k for k, v in C.items() if v is None})
    if missing or unknown:
        raise SystemExit(f"Config file {path}:" + (f" missing keys: {', '.join(missing)}." if missing else "")
                         + (f" unknown keys (typo?): {', '.join(unknown)}." if unknown else ""))
    for k in _OPTIONAL:
        if C.get(k) in (None, ""):
            C[k] = None
    for k, default in (("UNMAPPED_EASE_RATIO", 10.0), ("UNMAPPED_EASE_MAX_M", 1000.0)):
        v = C[k] = default if C[k] is None else C[k]
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) or v < 0 or (k == "UNMAPPED_EASE_MAX_M" and v == 0):
            raise SystemExit(f"config: {k} must be a number above 0" + (" (or 0 = off)" if k == "UNMAPPED_EASE_RATIO" else ""))
    if 0 < C["UNMAPPED_EASE_RATIO"] < 2:
        raise SystemExit("config: UNMAPPED_EASE_RATIO must be 2 or more (or 0 = off)")
    C["_INFO"] = True if "info" in raw else None          # Citations & Info: used when its section is there
    for k in ("BUILD_CONFIG", "INTERIM_FOLDER"):
        if not C[k]:
            raise SystemExit(f"config: {k} is not set")
    for k in _PATH_KEYS:
        if C[k]:                                          # an empty source stays "": only the stage that needs it stops (see need_source)
            C[k] = str((path.parent / C[k]).resolve())
    for k in _PATH_LIST_KEYS:
        if not isinstance(C[k], list):
            raise SystemExit(f"config: {k} must be a list, e.g. {k} = [\"a.tif\"]")
        C[k] = [str((path.parent / p).resolve()) for p in C[k]]
    if C["DEM_KIND"] is not None and C["DEM_KIND"] not in dem_catalog.KINDS:
        raise SystemExit(f"config: DEM_KIND must be one of {', '.join(repr(k) for k in dem_catalog.KINDS)}")
    C["DEM_FROM_PLAN"] = C["DEM_KIND"] is not None and not C["DEM_SOURCES"]      # the DEM stage uses what Collect source DEMs picked
    C["GRID_LINES"] = C["GRID_LINES"] or GRID_LATLON
    if C["GRID_LINES"] not in GRID_LINES:
        raise SystemExit(f"config: GRID_LINES must be one of {', '.join(repr(k) for k in GRID_LINES)}")
    if C["COVER_PROVIDER"] is not None and C["COVER_PROVIDER"] not in cover_catalog.PROVIDERS:
        raise SystemExit(f"config: COVER_PROVIDER must be one of {', '.join(repr(k) for k in cover_catalog.PROVIDERS)}")
    if C["COVER_YEAR"] in (None, ""):
        C["COVER_YEAR"] = cover_catalog.LATEST
    if C["WATER_PROVIDER"] is not None and C["WATER_PROVIDER"] not in water_catalog.PROVIDERS:
        raise SystemExit(f"config: WATER_PROVIDER must be one of {', '.join(repr(k) for k in water_catalog.PROVIDERS)}")
    C["WATER_EXTRA"] = C["WATER_EXTRA"] or water_catalog.EXTRA[0]
    if C["WATER_EXTRA"] not in water_catalog.EXTRA:
        raise SystemExit(f"config: WATER_EXTRA must be one of {', '.join(repr(k) for k in water_catalog.EXTRA)}")
    if str(C["COVER_YEAR"]).isdecimal():                  # the app writes its choices as text
        C["COVER_YEAR"] = int(C["COVER_YEAR"])
    if C["COVER_YEAR"] != cover_catalog.LATEST and C["COVER_YEAR"] not in cover_catalog.ALL_YEARS:
        raise SystemExit(f"config: COVER_YEAR must be \"latest\" or one of the years there is land cover for: {', '.join(map(str, cover_catalog.ALL_YEARS))}")
    for k in _ONE_OR_MORE:                                # one file, or a list of them (one per state, or per region of HydroRIVERS)
        if C[k]:
            one = isinstance(C[k], str)
            found = [str((path.parent / p).resolve()) for p in ([C[k]] if one else C[k])]
            C[k] = found[0] if one else found
    where = C["UNMAPPED_WHERE"]
    if isinstance(where, list) and (not isinstance(C["UNMAPPED_SOURCE"], list) or len(where) != len(C["UNMAPPED_SOURCE"])
                                    or not all(isinstance(w, str) for w in where)):
        raise SystemExit("config: UNMAPPED_WHERE must be one filter, or a list with one per file of UNMAPPED_SOURCE (\"\" = all of that file)")
    try:
        C["_RESAMPLING"] = Resampling[C["DEM_RESAMPLING"]]
    except KeyError:
        raise SystemExit(f"config: DEM_RESAMPLING {C['DEM_RESAMPLING']!r} is not a rasterio resampling method "
                         f"({', '.join(r.name for r in Resampling)})")
    for pre in ("ALL_VEG", "CROPS", "FOREST"):
        if C[f"{pre}_SOURCE"] is not None:
            _check_cover_settings(C, pre)
    C["SIZES_SET"] = {k: C[k] for k in print_sizes.KEYS}      # as in the file; set_scale fills in what the stages use
    for stage in print_sizes.SIZES:
        print_sizes.check(stage, C["SIZES_SET"].get)
    # shared values from the tiler's config, so they are set in one place only
    bc = Path(C["BUILD_CONFIG"])
    try:
        with open(bc, "rb") as fh:
            b = {k: v for t in tomllib.load(fh).values() if isinstance(t, dict) for k, v in t.items()}
    except FileNotFoundError:
        raise SystemExit(f"BUILD_CONFIG not found: {bc}")
    b.update(changes)
    for k in ("CRS", "BORDER_PATH", "NODATA", "STEP", "PRINT_SIZE_MM", "PRINT_SIZE_AXIS", "NOZZLE_MM", "CELL_NOZZLE_RATIO"):
        if k not in b:
            raise SystemExit(f"{bc}: needs {k}")
    if b["BORDER_PATH"] == "":
        raise SystemExit(f"BORDER_PATH is not set in {bc.name}")
    C["NODATA"], C["STEP"] = float(b["NODATA"]), int(b["STEP"])
    C["BORDER_PATH"] = str((bc.parent / b["BORDER_PATH"]).resolve())
    C["BUILD"], C["FIXED_SCALE"], C["DEM_RES_SET"] = b, float(b["SCALE"]) if b.get("SCALE") else None, C["DEM_RES_M"]
    # made by the outer_border stage, or your own file
    C["BORDER_MADE"] = C["BORDER_MARGIN_MM"] is not None and Path(C["BORDER_PATH"]) == (Path(C["INTERIM_FOLDER"]) / "outer_border.gpkg").resolve()
    if not C["BORDER_MADE"] and not os.path.isfile(C["BORDER_PATH"]):
        raise SystemExit(f"BORDER_PATH not found: {C['BORDER_PATH']}")
    for k in ("PRINT_SIZE_MM", "PRINT_SIZE_AXIS", "NOZZLE_MM", "CELL_NOZZLE_RATIO"):
        C[k] = b[k]
    # what the stage Print and printer says is wrong; the other stages wait for it (not a stop here, so it shows as that stage's problem)
    C["PRINT_PROBLEM"], C["CRS"] = print_problem(b), None
    if not C["PRINT_PROBLEM"]:
        C["CRS"] = parse_crs(b["CRS"])
    C["CRS_WKT"] = C["CRS"] and C["CRS"].to_wkt()
    C["RIO_CRS"] = C["CRS"] and RioCRS.from_wkt(C["CRS_WKT"])
    C["VERBOSE"] = bool(C["VERBOSE"])
    set_scale(C)
    return C


def print_problem(b):
    """What is wrong with the projection or the print settings of the tiler's config `b`, in words; "" if nothing."""
    if b["CRS"] == "":
        return "no projection picked yet"
    if b["PRINT_SIZE_MM"] in ("", None) and not b.get("SCALE"):
        return "no print size set yet"
    try:
        parse_crs(b["CRS"])
        check_print_settings(b["PRINT_SIZE_MM"] or 1, b["PRINT_SIZE_AXIS"], b["NOZZLE_MM"], b["CELL_NOZZLE_RATIO"])
    except SystemExit as e:
        return str(e).removeprefix("config: ")
    return ""


def set_scale(C):
    """Work out what depends on the outermost border: the scale and the DEM's cell size. Both None as long as there is no border yet."""
    _BORDER.clear()
    if C["PRINT_PROBLEM"] or not os.path.isfile(C["BORDER_PATH"]):
        C["SCALE"] = C["SCALE_FROM"] = C["DEM_RES_M"] = C["RES_FROM"] = None
        _set_sizes(C)
        return
    if C["FIXED_SCALE"]:
        C["SCALE"], C["SCALE_FROM"] = C["FIXED_SCALE"], "fixed SCALE"
    else:
        C["SCALE"] = print_scale(C["BORDER_PATH"], C["CRS"], C["PRINT_SIZE_MM"], C["PRINT_SIZE_AXIS"])
        C["SCALE_FROM"] = f"PRINT_SIZE_MM = {C['PRINT_SIZE_MM']:g} ({C['PRINT_SIZE_AXIS']})"
    target = cell_size_m(C["SCALE"], C["NOZZLE_MM"], C["CELL_NOZZLE_RATIO"])
    if C["DEM_RES_SET"]:
        C["DEM_RES_M"] = float(C["DEM_RES_SET"])
        C["RES_FROM"] = f"fixed DEM_RES_M (print size and nozzle would give {target:g} m)"
    else:
        C["DEM_RES_M"] = target
        C["RES_FROM"] = f"{C['CELL_NOZZLE_RATIO']:g} x {C['NOZZLE_MM']:g} mm nozzle"
    _set_sizes(C)


def _set_sizes(C):
    """Fill in the sizes of the painted layers in m and km2 from those on the print, or from the nozzle."""
    for stage in print_sizes.SIZES:
        C.update(print_sizes.resolve(stage, C["SIZES_SET"].get, C["NOZZLE_MM"], C["SCALE"]))


def _extra_sizes(C, stage):
    """The sizes that came later, for the signature: only those in use, so results made before them stay up to date."""
    return {s.ground: C[s.ground] for s in print_sizes.SIZES[stage] if s.extra and C[s.ground]}


def size_note(C, *keys):
    """What these sizes are on the print, for the log."""
    out = []
    for k in keys:
        power = 2 if k.endswith("_KM2") else 1
        mm = C[k] * (1e6 if power == 2 else 1.0) / (C["SCALE"] / 1000.0) ** power
        out.append(f"{k} {C[k]:g} = {mm:.2g} mm{'2' if power == 2 else ''}")
    return "  on the print: " + ", ".join(out)


def _check_cover_settings(C, pre):
    """Stop on values of a land cover section (ALL_VEG_*, CROPS_* or FOREST_*) that can't work."""
    def number(k):
        v = C[f"{pre}_{k}"]
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    cls = C[f"{pre}_CLASSES"]
    if not isinstance(cls, list) or not (cls or cover_from_plan(C, pre)) or not all(type(c) is int for c in cls):
        raise SystemExit(f"config: {pre}_CLASSES must be a list of class numbers, e.g. [41, 42, 43]"
                         + (f" (or [] with an empty {pre}_SOURCE: those of the stage Collect land cover)" if C["COVER_PROVIDER"] is not None else ""))
    if not number("MIN_COVER") or not 0 < C[f"{pre}_MIN_COVER"] <= 1:
        raise SystemExit(f"config: {pre}_MIN_COVER must be above 0 and at most 1 (0.5 = half the cell)")
    n = C[f"{pre}_SMOOTH_PASSES"]
    if type(n) is not int or not 0 <= n <= 5:
        raise SystemExit(f"config: {pre}_SMOOTH_PASSES must be a whole number from 0 to 5 (each pass doubles the points)")


# ---------------------------------------------------------------- console


# ---------------------------------------------------------------- stage bookkeeping


class Plan(NamedTuple):
    """What a stage would do now, worked out before it runs."""
    sig: str                       # fingerprint of everything it depends on
    out: Path                      # the result later steps use (protected when edited by hand)
    others: list                   # files that only have to exist


class Waiting(SystemExit):
    """The stage can't run before another one (`stage`) has."""
    def __init__(self, text, stage):
        super().__init__(text)
        self.stage = stage


def source_path(C, key, kinds=sources.VECTORS):
    """The path of a source to open, unpacked first if it is packed."""
    return sources.local(C[key], unpacked(C), kinds, info, sources.shared_folder(C["_PROJECT"]))


def need_source(C, key, want=...):
    """Stop if a source isn't set, or if files of it that are on the project's list aren't there. Those a program can get are downloaded first
    when the stage runs; --status only says how many there are. want: the cell size, for a path with {cell} in it (at_cell)."""
    if not C[key]:
        raise SystemExit(f"{key} is not set in the prep config")
    need_files(C, key, water_sources(C, key, want))


def need_result(path, label, stage):
    if not Path(path).exists():
        raise Waiting(f"{label} needs {Path(path).name}: run the {stage} stage first", stage)


def _record(C, name):
    return prep_tools.Record(Path(C["INTERIM_FOLDER"]) / f"{name}.sig.json")


def _stage_record(C, name):
    return _record(C, name).read()


def edited_by_hand(C, name, path):
    return _record(C, name).edited(path)


def is_current(C, name, plan):
    return _stage_record(C, name).get("sig") == plan.sig and all(Path(p).exists() for p in [plan.out, *plan.others])


MEANT_TO_BE_EDITED = ("outer_border", "tile_grid", "bowties", "mount_points")      # only a starting point: a hand-edited one is kept, without stopping


def stage_is_current(C, name, label, plan, force):
    """True if the stage can be skipped. Stops instead of letting it overwrite a result that was edited by hand since the stage
    wrote it."""
    edited = edited_by_hand(C, name, plan.out)
    overwrite = name in C["OVERWRITE_EDITS"]
    if is_current(C, name, plan) and not force and not (edited and overwrite):
        info(f"{label}: up to date" + (f" (using your hand-edited {plan.out.name})" if edited else ""))
        return True
    if edited and not overwrite and not force and name in MEANT_TO_BE_EDITED:
        info(f"{label}: out of date, but your hand-edited {plan.out.name} is kept as it is (--overwrite-edits-of {name} makes a new one)")
        return True
    if edited and not overwrite:
        key = {"outer_border": "BORDER_EDITS", "land_mask": "LAND_EDITS", "unmapped": "UNMAPPED_EDITS", "all_veg": "ALL_VEG_EDITS", "crops": "CROPS_EDITS",
               "forest": "FOREST_EDITS",
               "ice": "ICE_EDITS", "water": "WATER_EDITS"}.get(name)
        raise SystemExit(f"{label}: stopped. {plan.out.name} in {C['INTERIM_FOLDER']} was edited by hand, and this stage has to run "
                         f"again, which would overwrite it.\n"
                         + (f"  To keep the changes: draw them in the edits file ({key} in the config), which is applied on every run.\n" if key
                            else "  To keep the changes: copy the file somewhere else.\n")
                         + "  To throw them away: run again with --overwrite-edits.")
    for p in (plan.out, *plan.others):                    # before the work, not after it: some stages take many minutes
        if Path(p).exists():
            replace_file(p, p)
    return False


def put_result(C, name, tmp, out):
    _record(C, name).put(tmp, out, replace_file)


def stage_done(C, name, plan):
    _record(C, name).done(plan.sig, [plan.out])


# ---------------------------------------------------------------- geometry helpers


def raster_values(C, key):
    """The cell values of a raster source that count (KEY_VALUES); stops if they aren't set."""
    v = C[f"{key}_VALUES"]
    if not isinstance(v, list) or not v or not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v):
        raise SystemExit(f"config: {key} is a raster: set {key}_VALUES to the cell values that count, e.g. [1]")
    return sorted(set(v))


def mask_cell(C):
    """Cell a raster source is traced on in the stages after the border: half the DEM's, so its edge sits finer than the terrain's."""
    return C["DEM_RES_M"] / 2.0 if C["DEM_RES_M"] else None          # None: no border yet


def read_source(C, key, cell, box, where=None, **vector):
    """The polygons of a source setting (one file or a list), rasters (with KEY_VALUES) and vector files alike: see read_sources."""
    files = water_sources(C, key)
    return read_sources(C, files, raster_values(C, key) if any(is_raster(p) for p in files) else None, cell, box, where, **vector)


def source_params(C, key, cell=None, want=...):
    """For a signature: KEY_VALUES and the cell, only when the source has rasters, so the results of vector sources stay up to date."""
    if not any(is_raster(p) for p in water_sources(C, key, want)):
        return {}
    if C.get(where := key.replace("_SOURCE", "_WHERE")):
        raise SystemExit(f"config: {where} filters attributes, and {key} is a raster: leave it empty (its cells are picked with {key}_VALUES)")
    return {f"{key}_VALUES": raster_values(C, key), **({f"{key}_cell_m": round(cell, 3)} if cell else {})}


def source_files(C, key, want=...):
    """The raw files of a source setting, for a signature: of a folder of tiles only those on the project's list."""
    return [f for p in water_sources(C, key, want) for f in (raster_files(C, [p]) if is_raster(p) and Path(p).is_dir() else [p])]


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


def write_result(C, name, plan, geoms):
    write_layers(plan.out, {plan.out.stem: parts_gdf(geoms, C["CRS"])}, C["CRS"], put=lambda tmp, out: put_result(C, name, tmp, out))


_BORDER = {}


def outer_border(C):
    if "g" not in _BORDER:
        _BORDER["g"], _ = read_union(C["BORDER_PATH"], C["CRS"])
    return _BORDER["g"]


# ---------------------------------------------------------------- hand edits
EDIT_LAYERS = ("add", "remove")


def edits_id(C, key, create):
    """Fingerprint of the edits file set under `key` (None if not set). A file that doesn't exist yet is created, empty, to draw in;
    without `create` it only counts as empty."""
    path = C[key]
    if path is None:
        return None
    if not os.path.exists(path):
        if not create:
            return hashlib.sha256("".join(sorted(EDIT_LAYERS)).encode()).hexdigest()        # what content_id says of an empty one
        tmp = part_gpkg(path)
        for layer in EDIT_LAYERS:
            gpd.GeoDataFrame({"note": np.array([], dtype=str)}, geometry=[], crs=C["CRS"]).to_file(
                tmp, layer=layer, driver="GPKG", geometry_type="MultiPolygon")
        if C.get("BORDER_PATH") and os.path.exists(C["BORDER_PATH"]):     # empty layers have no extent: QGIS needs one to open them alone
            gpkg_extent.give_extent(tmp, gpkg_extent.extent(C["BORDER_PATH"]))
        os.replace(tmp, path)
        info(f"Created {path}: draw polygons in its 'add' and 'remove' layers to change the result by hand")
    missing = set(EDIT_LAYERS) - set(gpd.list_layers(path).name)
    if missing:
        raise SystemExit(f"{path} has no layer {' or '.join(repr(m) for m in sorted(missing))} (it needs both 'add' and 'remove')")
    return content_id(path)


def apply_edits(C, key, geom):
    """(geom + the 'add' polygons - the 'remove' polygons, what that added, what it removed). Where both cover a spot, it is removed."""
    if C[key] is None:
        return geom, Polygon(), Polygon()
    add, remove = (read_union(C[key], C["CRS"], layer)[0] for layer in EDIT_LAYERS)
    if add.is_empty and remove.is_empty:
        return geom, Polygon(), Polygon()
    new = polys_only(shapely.union(geom, add).difference(remove))
    return new, polys_only(new.difference(geom)), polys_only(geom.difference(new))


def edits_note(added, removed):
    return "" if added.is_empty and removed.is_empty else \
        f"; hand edits added {added.area / 1e6:,.3f} km2 and removed {removed.area / 1e6:,.3f} km2"


# ---------------------------------------------------------------- first stage: print and printer
PRINT_VERSION = "print-v1"
_PRINT_KEYS = ("PRINT_SIZE_MM", "PRINT_SIZE_AXIS", "FIXED_SCALE", "NOZZLE_MM", "CELL_NOZZLE_RATIO", "CRS_WKT")
_PRINTER_KEYS = ("TARGET_PRINTER", "BED_W_MM", "BED_D_MM", "DUAL_W_MM", "DUAL_D_MM", "DUAL_X_MM")


def slicer_template(C):
    """The Studio template the tiles get their settings from (see config.template_file); None = none."""
    b = C["BUILD"]
    return template_file("BAMBU_TEMPLATE_3MF", b.get("BAMBU_TEMPLATE_3MF"), Path(C["BUILD_CONFIG"]).parent, b.get("TARGET_PRINTER"), b.get("SLICER"))


def plan_print(C, create=False):
    """The projection, the print size, the printer and the slicer template, all set in the tiler's config. Nothing to wait for; a problem here
    makes the other stages wait (load_config)."""
    out = Path(C["INTERIM_FOLDER"]) / "print.json"
    if C["PRINT_PROBLEM"]:
        raise SystemExit(C["PRINT_PROBLEM"])
    b, tpl = C["BUILD"], slicer_template(C)
    slicer = b.get("SLICER") or "bambu"
    if slicer != "bambu":                                   # no Studio printer: the bed as typed in
        if not all(isinstance(b.get(k), (int, float)) and b[k] > 0 for k in ("BED_W_MM", "BED_D_MM")):
            raise SystemExit("the bed size is not set: x and y in mm")
        params = {k: C[k] for k in _PRINT_KEYS} | {k: b.get(k) for k in _PRINTER_KEYS if k != "TARGET_PRINTER"} | {"SLICER": slicer}
        return Plan(stage_signature("print", PRINT_VERSION, params, []), out, [])
    if tpl is not None and not tpl.is_file():
        raise SystemExit(f"the slicer template {tpl.name} is not there" + ("" if b.get("BAMBU_TEMPLATE_3MF") else
                                                                         f": none comes with this app for the {b.get('TARGET_PRINTER')}"))
    made_for, printer = tpl and template_printer(tpl), b.get("TARGET_PRINTER")
    if made_for and printer and made_for != printer:
        raise SystemExit(f"the slicer template {tpl.name} was saved for the {made_for}, not the {printer}: save a project for the {printer} in Bambu "
                         f"Studio and pick that, or leave the field empty for the one that comes with this app")
    params = {k: C[k] for k in _PRINT_KEYS} | {k: b.get(k) for k in _PRINTER_KEYS} | {"TEMPLATE": tpl and file_bytes_id(tpl)}
    return Plan(stage_signature("print", PRINT_VERSION, params, []), out, [])


def stage_print(C, force):
    """Writes what the print and the printer come to, for a look and so that the stage has a result: print.json."""
    plan = plan_print(C, create=True)
    if stage_is_current(C, "print", "Print and printer", plan, force):
        return
    b, tpl = C["BUILD"], slicer_template(C)
    settings = parse_template_settings(read_template_raw(tpl)) if tpl else {}
    try:
        tower = tower_box(SimpleNamespace(**b), settings)
    except AttributeError:                                  # an old config without the prime tower's settings
        tower = None
    zone = [b.get("DUAL_W_MM"), b.get("DUAL_D_MM")]
    slicer = b.get("SLICER") or "bambu"
    found = {**({} if slicer == "bambu" else {"slicer": SLICERS[slicer]}), "projection": crs_label(C["CRS"]), "CRS": b["CRS"],
             "print_size_mm": None if C["FIXED_SCALE"] else C["PRINT_SIZE_MM"], "along": None if C["FIXED_SCALE"] else C["PRINT_SIZE_AXIS"],
             "scale": C["FIXED_SCALE"], "nozzle_mm": C["NOZZLE_MM"], "mesh_cell_mm": round(C["NOZZLE_MM"] * C["CELL_NOZZLE_RATIO"], 4),
             "printer": None if slicer != "bambu" else b.get("TARGET_PRINTER") or template_printer(tpl) if tpl else b.get("TARGET_PRINTER"),
             "bed_mm": list(template_bed_size(settings, b.get("BED_W_MM"), b.get("BED_D_MM"))), "tile_zone_mm": zone, "tile_zone_from_left_mm": b.get("DUAL_X_MM") or None,
             "slicer_template": None if tpl is None else tpl.name if b.get("BAMBU_TEMPLATE_3MF") else f"built in ({tpl.name})",
             "template_saved_for": tpl and template_printer(tpl), "prime_tower_mm": tower and list(tower)}
    tmp = plan.out.with_name(plan.out.name + ".part")
    tmp.write_text(json.dumps(found, indent=2), encoding="utf-8")
    put_result(C, "print", tmp, plan.out)
    along = {"long": "longer side", "width": "width (east-west)", "height": "height (north-south)"}[C["PRINT_SIZE_AXIS"]]
    size = f"scale 1 : {C['FIXED_SCALE']:,.0f}" if C["FIXED_SCALE"] else f"{C['PRINT_SIZE_MM']:g} mm along the {along}"
    tiles = f", tiles up to {zone[0]:g} x {zone[1]:g} mm" if all(isinstance(v, (int, float)) for v in zone) else ""
    printer = found["printer"] or "printer not named" if slicer == "bambu" else f"{SLICERS[slicer]}, bed {b['BED_W_MM']:g} x {b['BED_D_MM']:g} mm"
    info(f"Print and printer: {found['projection']}; {size}; {C['NOZZLE_MM']:g} mm nozzle; {printer}{tiles}; "
         f"slicer template {found['slicer_template'] or 'none'}")
    stage_done(C, "print", plan)


# ---------------------------------------------------------------- stage 0: outermost border
BORDER_VERSION = "border-v3"                              # v3: smoothing held back where it would come within half the margin of the land


def border_input(C):
    """(raw files, results of earlier stages) with the outermost border in the right one."""
    return ([], [C["BORDER_PATH"]]) if C["BORDER_MADE"] else ([C["BORDER_PATH"]], [])


def need_border(C, label):
    if C["BORDER_MADE"]:
        need_result(C["BORDER_PATH"], label, "outer_border")


def need_numbers(C, keys):
    for k in keys:
        if not isinstance(C[k], (int, float)) or isinstance(C[k], bool) or not 0 <= C[k] < math.inf:
            raise SystemExit(f"config: {k} must be a number, 0 or more")


def need_own_path(C, key, out, section):
    """Stop if project.toml names another file than the one this stage makes."""
    path = C["BUILD"].get(key)
    if not path or (Path(C["BUILD_CONFIG"]).parent / path).resolve() != out.resolve():
        raise SystemExit(f"{key} in {Path(C['BUILD_CONFIG']).name} is {path or 'not set'}, not the file this stage makes: set it to {out.name} in "
                         f"the interim folder, or remove [{section}] from the prep config")


def sea_strip_mm(C):
    """Width of the strip of sea along the land's own outline; with a distance from the coast there is sea anyway."""
    return (C["BORDER_SEA_MM"] or 0) if not C["BORDER_MARGIN_MM"] else 0


def land_outline(C):
    """LAND_SOURCE and what goes with it, as the border node takes it."""
    return Outline(files=[C["LAND_SOURCE"]], layer=C["LAND_SOURCE_LAYER"], where=C["LAND_WHERE"], box=C["LAND_BOX"], values=C["LAND_SOURCE_VALUES"],
                   cells=C["LAND_SOURCE_CELLS"], neighbours=C["BORDER_NEIGHBOURS"], neighbours_where=C["BORDER_NEIGHBOURS_WHERE"])


def plan_border(C, create=False):
    out = Path(C["INTERIM_FOLDER"]) / "outer_border.gpkg"
    need_own_path(C, "BORDER_PATH", out, "outer_border")
    need_source(C, "LAND_SOURCE", None)                   # with {cell} in it: the coarsest, for a first look
    keys = _OPTIONAL_STAGES["outer_border"]
    need_numbers(C, keys)
    if type(C["BORDER_SMOOTH_PASSES"]) is not int or C["BORDER_SMOOTH_PASSES"] > 6:
        raise SystemExit("config: BORDER_SMOOTH_PASSES must be a whole number from 0 to 6 (each pass doubles the points)")
    if not C["FIXED_SCALE"] and C["PRINT_SIZE_MM"] <= 2 * C["BORDER_MARGIN_MM"]:
        raise SystemExit("config: PRINT_SIZE_MM must be more than twice BORDER_MARGIN_MM")
    params = {k: C[k] for k in (*keys, "LAND_SOURCE_LAYER", "PRINT_SIZE_MM", "PRINT_SIZE_AXIS", "FIXED_SCALE", "CRS_WKT")} | _land_where(C)
    extra = ("BORDER_JOIN_ISLANDS_MM", "BORDER_MIN_PART_MM2", "BORDER_SEA_MM")
    need_numbers(C, [k for k in extra if C[k] is not None])
    params |= {k: C[k] for k in extra if C[k] and not C["BORDER_MARGIN_MM"]}          # only when used: borders made before these came stay up to date
    if C["BORDER_MIN_PART_MM2"] and not C["BORDER_MARGIN_MM"] and not sea_strip_mm(C):
        params["small_parts"] = "at-the-final-scale"      # see stage_border; a strip of sea did this all along
    raw = source_files(C, "LAND_SOURCE", None)
    params |= source_params(C, "LAND_SOURCE", want=None)
    if sea_strip_mm(C):
        if not C["FIXED_SCALE"] and C["PRINT_SIZE_MM"] <= 2 * C["BORDER_SEA_MM"]:
            raise SystemExit("config: PRINT_SIZE_MM must be more than twice BORDER_SEA_MM")
        if C["BORDER_NEIGHBOURS"]:
            need_source(C, "BORDER_NEIGHBOURS")
            raw.append(C["BORDER_NEIGHBOURS"])
            params["BORDER_NEIGHBOURS_WHERE"] = C["BORDER_NEIGHBOURS_WHERE"]
    params["edits"] = edits_id(C, "BORDER_EDITS", create)
    return Plan(stage_signature("outer_border", BORDER_VERSION, params, raw), out, [out.with_name("outer_border_debug.gpkg")])


def stage_border(C, force):
    """Land polygons -> one smooth outline around them, see outline.py. Its sizes are millimetres on the print, and the print's scale depends
    on the outline: so the scale is worked out from the land and the margin first."""
    if C["BORDER_MARGIN_MM"] is None:
        info("Outermost border: your own file (no [outer_border] section)")
        return
    plan = plan_border(C, create=True)
    if stage_is_current(C, "outer_border", "Outermost border", plan, force):
        return
    out, (dbg,), crs, outline = plan.out, plan.others, C["CRS"], land_outline(C)
    info(f"Outermost border around the land in {outline.name}")
    sizes = SimpleNamespace(**{k[len("BORDER_"):].lower(): C[k] or 0 for k in (*_OPTIONAL_STAGES["outer_border"], "BORDER_JOIN_ISLANDS_MM", "BORDER_MIN_PART_MM2",
                                                                              "BORDER_SEA_MM")})
    page = SimpleNamespace(size_mm=C["PRINT_SIZE_MM"], axis=C["PRINT_SIZE_AXIS"], nozzle_mm=C["NOZZLE_MM"], cell_nozzle_ratio=C["CELL_NOZZLE_RATIO"],
                           scale=C["FIXED_SCALE"])
    drawn = border_node.draw(C, outline, sizes, page)
    line, added, removed = apply_edits(C, "BORDER_EDITS", drawn.line)
    with step(f"Writing {out.name}"):
        write_result(C, "outer_border", plan, border_node.parts(line))
        write_layers(dbg, {**border_node.debug_layers(drawn, crs), "edits_added": parts_gdf(shapely.get_parts(added), crs),
                           "edits_removed": parts_gdf(shapely.get_parts(removed), crs)}, crs)
    border_node.tell(drawn, line, sizes, dbg.name, edits_note(added, removed))
    stage_done(C, "outer_border", plan)


# ---------------------------------------------------------------- stage 1: land mask
LAND_VERSION = "land-mask-v2"


def _land_where(C):
    """LAND_WHERE and LAND_BOX, in a signature only when set, so projects without them stay up to date."""
    return {k: C[k] for k in ("LAND_WHERE", "LAND_BOX") if C[k]}


def plan_land_mask(C, create=False):
    need_source(C, "LAND_SOURCE")
    need_border(C, "Land mask")
    own, made = border_input(C)
    params = {k: C[k] for k in ("LAND_SOURCE_LAYER", "LAND_MIN_ISLAND_KM2", "LAND_FILL_HOLES_KM2", "LAND_CLIP_PAD_KM", "CRS_WKT")} | _land_where(C)
    params["edits"] = edits_id(C, "LAND_EDITS", create)
    params |= source_params(C, "LAND_SOURCE", mask_cell(C))
    folder = Path(C["INTERIM_FOLDER"])
    return Plan(stage_signature("land_mask", LAND_VERSION, params, [*source_files(C, "LAND_SOURCE"), *own], made),
                folder / "land_mask.gpkg", [folder / "land_mask_debug.gpkg"])


def stage_land_mask(C, force):
    plan = plan_land_mask(C, create=True)
    if stage_is_current(C, "land_mask", "Land mask", plan, force):
        return
    out, (dbg,), crs, outline = plan.out, plan.others, C["CRS"], land_outline(C)
    info(f"Land mask from {outline.name}")
    sizes = SimpleNamespace(min_island_km2=C["LAND_MIN_ISLAND_KM2"], fill_holes_km2=C["LAND_FILL_HOLES_KM2"], clip_pad_km=C["LAND_CLIP_PAD_KM"])
    made = land_node.make(C, outline, outer_border(C), mask_cell(C), sizes)
    edited, added, removed = apply_edits(C, "LAND_EDITS", MultiPolygon(made.kept))
    if not (added.is_empty and removed.is_empty):
        made.kept = [p for p in shapely.get_parts(edited) if not p.is_empty]
    with step(f"Writing {out.name}"):
        write_result(C, "land_mask", plan, made.kept)
        write_layers(dbg, {**land_node.debug_layers(made, crs), "edits_added": parts_gdf(shapely.get_parts(added), crs),
                           "edits_removed": parts_gdf(shapely.get_parts(removed), crs)}, crs)
    land_node.tell(made, sizes, dbg.name, edits_note(added, removed))
    stage_done(C, "land_mask", plan)


# ---------------------------------------------------------------- stage 2: unmapped land (neighbouring land, e.g. Canada)
UNMAPPED_VERSION = "unmapped-v2"


def unmapped_path(C):
    """The unmapped mask this config builds, or None if it has no [unmapped] section."""
    return Path(C["INTERIM_FOLDER"]) / "unmapped_mask.gpkg" if C["UNMAPPED_SOURCE"] is not None else None


def plan_unmapped(C, create=False):
    need_source(C, "UNMAPPED_SOURCE")
    out = unmapped_path(C)
    land_path = out.with_name("land_mask.gpkg")
    need_border(C, "Unmapped land")
    need_result(land_path, "Unmapped land", "land_mask")
    own, made = border_input(C)
    params = {k: C[k] for k in ("UNMAPPED_SOURCE_LAYER", "UNMAPPED_WHERE", "UNMAPPED_MIN_ISLAND_KM2", "UNMAPPED_EASE_RATIO", "UNMAPPED_EASE_MAX_M", "CRS_WKT")}
    params["edits"] = edits_id(C, "UNMAPPED_EDITS", create)
    return Plan(stage_signature("unmapped", UNMAPPED_VERSION, params, [*water_sources(C, "UNMAPPED_SOURCE"), *own], [land_path, *made]),
                out, [out.with_name("unmapped_mask_debug.gpkg")])


def stage_unmapped(C, force):
    if C["UNMAPPED_SOURCE"] is None:
        info("Unmapped land: none (no [unmapped] section)")
        return
    plan = plan_unmapped(C, create=True)
    if stage_is_current(C, "unmapped", "Unmapped land", plan, force):
        return
    out, (dbg,) = plan.out, plan.others
    land_path = out.with_name("land_mask.gpkg")
    files = water_sources(C, "UNMAPPED_SOURCE")
    info(f"Unmapped land from {' and '.join(os.path.basename(p) for p in files)}")
    crs, border, shared = C["CRS"], outer_border(C), sources.shared_folder(C["_PROJECT"])
    with step("Reading and dissolving the neighbouring land"):
        near, n_src = read_union([sources.local(p, unpacked(C), info=info, shared=shared) for p in files], crs, C["UNMAPPED_SOURCE_LAYER"],
                                 C["UNMAPPED_WHERE"], touching=border, cut=True)
        near = polys_only(near.intersection(border))
    if near.is_empty:
        warn("no neighbouring land inside the outermost border: check UNMAPPED_SOURCE and UNMAPPED_WHERE")
    with step("Fitting it to the land mask"):
        land = polys_only(gpd.read_file(land_path).to_crs(crs).geometry.union_all().intersection(border))
        # islands are judged before the land mask is cut out, so pieces of mainland cut off along the shared border stay
        min_island = C["UNMAPPED_MIN_ISLAND_KM2"] * 1e6
        parts = [p for p in shapely.get_parts(near) if not p.is_empty]
        kept = [p for p in parts if p.area >= min_island]
        dropped = [p for p in parts if p.area < min_island]
        near = shapely.union_all(kept)
        overlap = polys_only(near.intersection(land))     # the two sources draw the shared border differently: the land mask wins
        near = polys_only(near.difference(land))
        # gaps along the shared border: areas in neither mask, closed in by land all around and touching both. Water that is open
        # to the sea (a fjord on the border) is never one of them, however narrow.
        free = shapely.get_parts(polys_only(border.difference(shapely.union_all([land, near]))))
        edge = border.boundary
        for g in (land, near, edge):
            shapely.prepare(g)
        tol = 0.01                                        # metres: shared edges don't match to the last digit
        gaps = [p for p in free if shapely.dwithin(land, p, tol) and shapely.dwithin(near, p, tol) and not shapely.dwithin(edge, p, tol)]
        near = polys_only(shapely.union_all([near, *gaps]))
    with step("Easing its coast into the mapped coast"):
        near, joins = ease_coast(near, land, border, C["UNMAPPED_EASE_RATIO"], C["UNMAPPED_EASE_MAX_M"])
        near = polys_only(near)
        edited, added, removed = apply_edits(C, "UNMAPPED_EDITS", near)
        if not (added.is_empty and removed.is_empty):     # the land mask and the outermost border still win over anything drawn
            edited = polys_only(edited.intersection(border).difference(land))
            added, removed, near = polys_only(edited.difference(near)), polys_only(near.difference(edited)), edited
    final = [p for p in shapely.get_parts(near) if not p.is_empty]
    done = [r for r in joins if r["how"] != "skipped"]
    eased = parts_gdf([r["shape"] for r in done], crs, change=[r["how"] for r in done], step_m=[r["step_m"] for r in done])
    steps = gpd.GeoDataFrame({k: [r[k] for r in joins] for k in ("how", "step_m", "why")}, geometry=[r["point"] for r in joins], crs=crs)
    with step(f"Writing {out.name}"):
        write_result(C, "unmapped", plan, final)
        write_layers(dbg, {"filled_gaps": parts_gdf(gaps, crs), "overlap_removed": parts_gdf(shapely.get_parts(overlap), crs),
                           "dropped_islands": parts_gdf(dropped, crs), "coast_eased": eased, "coast_steps": steps, "edits_added": parts_gdf(shapely.get_parts(added), crs),
                           "edits_removed": parts_gdf(shapely.get_parts(removed), crs)}, crs)

    def km2(geoms):
        return sum(p.area for p in geoms) / 1e6
    info(f"  {n_src:,} source features -> {len(final):,} polygons, {km2(final):,.0f} km2; removed {overlap.area / 1e6:,.1f} km2 of overlap "
         f"with the land mask, filled {len(gaps):,} gaps along the shared border ({km2(gaps):,.1f} km2)"
         + (f", dropped {len(dropped):,} islands < {C['UNMAPPED_MIN_ISLAND_KM2']:g} km2 ({km2(dropped):,.1f} km2)" if dropped else "")
         + edits_note(added, removed))
    for r in done:
        info(f"  coast step of {r['step_m']:,.0f} m at {r['point'].x:.0f}, {r['point'].y:.0f}: "
             f"{'added' if r['how'] == 'add' else 'trimmed'} {r['shape'].area / 1e6:,.3f} km2 of unmapped land to ease it into the mapped coast")
    for where, why in {(round(r["point"].x), round(r["point"].y)): r["why"] for r in joins if r["how"] == "skipped"}.items():
        info(f"  possible coast step at {where[0]}, {where[1]} left alone: {why}")
    stage_done(C, "unmapped", plan)


# ---------------------------------------------------------------- stage 2b: collect source DEMs
COLLECT_VERSION = "collect-v1"


def collect_off(C):
    """Why the stage is not used although its section is there; "" if it is."""
    return "not used: the DEM stage has height rasters of its own (DEM_SOURCES); empty that list to use the ones found here" if C["DEM_SOURCES"] else ""


def dem_plan_path(C):
    return Path(C["INTERIM_FOLDER"]) / fetch.DEM_PLAN


def plan_collect(C, create=False):
    need_border(C, "Collect source DEMs")
    masks = dem_masks(C)
    for p, stage in zip(masks, ("land_mask", "unmapped")):
        need_result(p, "Collect source DEMs", stage)
    own, made = border_input(C)
    kind, _ = heights_node.kind_of(C["DEM_KIND"], C["SCALE"])
    target = C["DEM_RES_M"] / dem_catalog.FINER
    params = {"DEM_KIND": C["DEM_KIND"], "kind": kind, "target_m": round(target, 3), "margin_m": round(C["DEM_RES_M"] * dem_catalog.MARGIN_CELLS, 3),
              "catalogue": dem_catalog.VERSION, "CRS_WKT": C["CRS_WKT"]}
    return Plan(stage_signature("dem_collect", COLLECT_VERSION, params, own, masks + made), dem_plan_path(C), [])


def stage_collect(C, force):
    if C["DEM_KIND"] is None:
        return
    if off := collect_off(C):
        info(f"Collect source DEMs: {off}")
        return
    plan = plan_collect(C, create=True)
    if not stage_is_current(C, "dem_collect", "Collect source DEMs", plan, force):
        found = heights_node.find(C, dem_masks(C), outer_border(C), C["DEM_RES_M"], C["SCALE"], C["DEM_KIND"], "Collect source DEMs")
        tmp = plan.out.with_name(plan.out.name + ".part")
        dem_catalog.write_plan(tmp, found)
        put_result(C, "dem_collect", tmp, plan.out)
        stage_done(C, "dem_collect", plan)
        heights_node.tell(found)
    need_files(C, "Collect source DEMs", plan_folders(C))


def plan_folders(C):
    """The folders of the plan's sources in the shared folder, in their order (first = wins where they overlap)."""
    try:
        found = json.loads(dem_plan_path(C).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Waiting("DEM needs dem_plan.json: run the Collect source DEMs stage first", "dem_collect")
    root = sources.shared_folder(C["_PROJECT"])
    return [str(root / s["folder"]) for s in found["sources"]]


# ---------------------------------------------------------------- stage 3: DEM
DEM_VERSION = "dem-v4"


def dem_masks(C):
    """The masks that together say what counts as land."""
    return [str(p) for p in (Path(C["INTERIM_FOLDER"]) / "land_mask.gpkg", unmapped_path(C)) if p]


IN_UNMAPPED = {"all_veg": "ALL_VEG", "crops": "CROPS", "forest": "FOREST", "ice": "ICE", "water": "WATER"}   # stage: prefix of its *_IN_UNMAPPED
COLLECTS_FOR = {"cover_collect": ("all_veg", "crops", "forest"), "water_collect": ("water",)}


def in_unmapped(C, stage):
    """Is this layer drawn on the unmapped land too (its *_IN_UNMAPPED in project.toml, [unmapped]), and is there an Unmapped land stage?"""
    return bool(C["BUILD"].get(f"{IN_UNMAPPED[stage]}_IN_UNMAPPED")) and unmapped_path(C) is not None


def reads_unmapped(C, stage):
    """Does the stage read the unmapped land: a layer drawn there, or a collect stage for one of those."""
    if stage in COLLECTS_FOR:
        return any(in_unmapped(C, s) and C[f"{IN_UNMAPPED[s]}_SOURCE"] is not None for s in COLLECTS_FOR[stage])
    return stage in IN_UNMAPPED and in_unmapped(C, stage)


def stage_reads(C, s):
    """The stages whose results s reads: its `after`, and the unmapped land when a layer is drawn there too."""
    extra = ("unmapped",) if "unmapped" not in s.after and reads_unmapped(C, s.name) else ()
    return tuple(s.after) + extra


def cover_masks(C, stage=None):
    """Where land cover (or water, ...) is painted: the land mask, and the unmapped land too when the stage draws there (otherwise unmapped
    land is one plain colour)."""
    land = [str(Path(C["INTERIM_FOLDER"]) / "land_mask.gpkg")]
    return land + [str(unmapped_path(C))] if stage and reads_unmapped(C, stage) else land


def paint_area(C, stage, label):
    """(files that bound the layer, after need_result) and the signature param for them."""
    masks = cover_masks(C, stage)
    for p, s in zip(masks, ("land_mask", "unmapped")):
        need_result(p, label, s)
    return masks, ({"in_unmapped": True} if len(masks) > 1 else {})     # only then: other results stay up to date


def read_area(masks, crs):
    """The union of the mask files: where a layer may be drawn."""
    each = [gpd.read_file(p).to_crs(crs).geometry.union_all() for p in masks]
    return polys_only(each[0] if len(each) == 1 else shapely.union_all(each))


def dem_sources(C):
    """The height rasters in priority order: DEM_SOURCES, or the folders of the DEM plan."""
    return plan_folders(C) if C["DEM_FROM_PLAN"] else C["DEM_SOURCES"]


def plan_dem(C, create=False):
    if C["DEM_FROM_PLAN"]:
        need_result(dem_plan_path(C), "DEM", "dem_collect")
        need_files(C, "DEM", dem_sources(C))
    else:
        need_source(C, "DEM_SOURCES")
    need_border(C, "DEM")
    own, made = border_input(C)
    masks = dem_masks(C)
    for p, stage in zip(masks, ("land_mask", "unmapped")):
        need_result(p, "DEM", stage)
    params = {k: C[k] for k in ("DEM_RES_M", "DEM_RESAMPLING", "DEM_FILL_MAX_DIST_KM", "DEM_FILL_SMOOTHING", "CRS_WKT", "NODATA")}
    if len(dem_sources(C)) > 1:                           # only then: one source gives the same result as before seams were blended
        params["seams"] = (dem_node.SEAM_CELLS, dem_node.SEAM_MIN_SAMPLES)
    folder = Path(C["INTERIM_FOLDER"])
    return Plan(stage_signature("dem", DEM_VERSION, params,       # the sources in priority order: that order matters too
                                raster_files(C, dem_sources(C)) + own, masks + made),
                folder / "dem.tif", [folder / "dem_mosaic.tif", folder / "dem_debug.gpkg"])


def stage_dem(C, force):
    plan = plan_dem(C, create=True)
    if stage_is_current(C, "dem", "DEM", plan, force):
        return
    out, (mosaic_path, dbg) = plan.out, plan.others
    how = SimpleNamespace(resampling=C["DEM_RESAMPLING"], fill_max_dist_km=C["DEM_FILL_MAX_DIST_KM"], fill_smoothing=C["DEM_FILL_SMOOTHING"])
    dem_node.build(C, dem_sources(C), outer_border(C), dem_masks(C), float(C["DEM_RES_M"]), C["SCALE"], how, C["NODATA"], out, mosaic_path, dbg,
              lambda tmp, path: put_result(C, "dem", tmp, path), C["RES_FROM"])
    stage_done(C, "dem", plan)
    if found := relief.suggest(out, C["SCALE"], bool(C["BUILD"].get("HEIGHTS_FROM_LOWEST_LAND")),
                                 C["BUILD"].get("HEIGHT_CURVE") or 1.0):
        has = C["BUILD"].get("VERT_EXAG")
        info(f"  suggested VERT_EXAG: {found.text} (project.toml has {'the suggested one' if has in ('', None) else has})")


# ---------------------------------------------------------------- stages 4 and 5: vegetation (land cover classes -> smooth outlines)
COVER_VERSION = "cover-v1"         # the share-of-cell raster
VEG_VERSION = "veg-v1"             # everything after it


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


# ---------------------------------------------------------------- collect land cover
COVER_COLLECT_VERSION = "cover-collect-v1"
COVER_PRES = {"ALL_VEG": "all_veg", "CROPS": "crops", "FOREST": "forest"}      # setting prefix -> role in cover_catalog


def cover_from_plan(C, pre):
    """Does this land cover layer use what Collect land cover picked? Yes when its source is empty and that stage is there."""
    return C["COVER_PROVIDER"] is not None and C[f"{pre}_SOURCE"] == ""


def cover_collect_off(C):
    if any(cover_from_plan(C, pre) for pre in COVER_PRES):
        return ""
    return "not used: no land cover layer takes its source from here (all vegetation, forest and cropland have sources of their own, or are not used)"


def cover_plan_path(C):
    return Path(C["INTERIM_FOLDER"]) / fetch.COVER_PLAN


def cover_view(C):
    """C with the plan's folder and classes for every land cover layer that uses the plan (classes of its own win, if it has any)."""
    pres = [pre for pre in COVER_PRES if cover_from_plan(C, pre)]
    if not pres:
        return C
    try:
        found = json.loads(cover_plan_path(C).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Waiting("land cover needs cover_plan.json: run the Collect land cover stage first", "cover_collect")
    shared = sources.shared_folder(C["_PROJECT"])
    out = dict(C)
    for pre in pres:
        own = found.get(COVER_PRES[pre]) if not C[f"{pre}_CLASSES"] else None       # a finer layer for this role alone (forest: C-CAP canopy)
        out[f"{pre}_SOURCE"] = str(shared / (own["source"] if own else found["sources"][0])["folder"])
        out[f"{pre}_CLASSES"] = own["classes"] if own else C[f"{pre}_CLASSES"] or found["roles"][COVER_PRES[pre]]
    return out


def plan_cover_collect(C, create=False):
    need_border(C, "Collect land cover")
    masks, more = paint_area(C, "cover_collect", "Collect land cover")
    own, made = border_input(C)
    params = {"COVER_PROVIDER": C["COVER_PROVIDER"], "COVER_YEAR": C["COVER_YEAR"], "crops": C["CROPS_SOURCE"] is not None, "catalogue": cover_catalog.VERSION, "CRS_WKT": C["CRS_WKT"]} | more
    if C["COVER_PROVIDER"] == "automatic" and cover_catalog.fine_wanted(C["DEM_RES_M"]):
        params["fine"] = list(cover_catalog.FINE) + ["ccap_canopy"]     # only then: other plans stay up to date
    return Plan(stage_signature("cover_collect", COVER_COLLECT_VERSION, params, own, masks + made), cover_plan_path(C), [])


def stage_cover_collect(C, force):
    if C["COVER_PROVIDER"] is None:
        return
    if off := cover_collect_off(C):
        info(f"Collect land cover: {off}")
        return
    plan = plan_cover_collect(C, create=True)
    if not stage_is_current(C, "cover_collect", "Collect land cover", plan, force):
        info(f"Collect land cover: {C['COVER_PROVIDER']}, {'the most recent year' if C['COVER_YEAR'] == cover_catalog.LATEST else C['COVER_YEAR']}")
        margin = C["DEM_RES_M"] * dem_catalog.MARGIN_CELLS
        with step("Reading the land"):
            parts = [g for p in cover_masks(C, "cover_collect") for g in gpd.read_file(p).to_crs(C["CRS"]).geometry.values if g is not None]
            lon, lat = dem_catalog.area_points(parts, C["CRS"], 3000.0, margin, outer_border(C).buffer(margin))
        if not len(lon):
            raise SystemExit("Collect land cover: there is no land inside the outermost border")
        found = cover_catalog.plan((lon, lat), C["COVER_PROVIDER"], C["CROPS_SOURCE"] is not None, info, year=C["COVER_YEAR"], cell_m=C["DEM_RES_M"])
        for text in found["warnings"]:
            warn(f"  {text}")
        if not found["tiles"]:
            raise SystemExit("Collect land cover: no land cover found for this map")
        tmp = plan.out.with_name(plan.out.name + ".part")
        dem_catalog.write_plan(tmp, found)
        put_result(C, "cover_collect", tmp, plan.out)
        stage_done(C, "cover_collect", plan)
        size = sum(t["size"] or 0 for t in found["tiles"])
        info(f"  {found['sources'][0]['label']}: {len(found['tiles']):,} files, {fetch.size_text(size)}; classes "
             + "; ".join(f"{role} {', '.join(map(str, c))}" for role, c in found["roles"].items()))
    view = cover_view(C)
    need_files(C, "Collect land cover", list(dict.fromkeys(view[f"{pre}_SOURCE"] for pre in COVER_PRES if cover_from_plan(C, pre))))


# ---------------------------------------------------------------- collect surface water
WATER_COLLECT_VERSION = "water-collect-v1"


def water_from_plan(C):
    """Does the water stage use what Collect surface water picked? Yes when its WATER_SOURCE is empty and that stage is there."""
    return C["WATER_PROVIDER"] is not None and C["WATER_SOURCE"] == ""


def water_collect_off(C):
    if water_from_plan(C):
        return ""
    return "not used: surface water has a source of its own, or is not used"


def water_plan_path(C):
    return Path(C["INTERIM_FOLDER"]) / fetch.WATER_PLAN


def water_view(C):
    """C with the plan's files, layer and filter for the water stage, when it uses the plan (a layer or filter of its own wins)."""
    if not water_from_plan(C):
        return C
    try:
        found = json.loads(water_plan_path(C).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Waiting("surface water needs water_plan.json: run the Collect surface water stage first", "water_collect")
    shared = sources.shared_folder(C["_PROJECT"])
    groups = water_catalog.polygon_groups(found)
    files, layers, wheres = [], [], []
    for name, layer, where, inner in groups:
        for t in found["tiles"]:
            if t.get("source", found["provider"]) == name:
                files.append(str(shared / t["path"]) + (f"/{inner}" if inner else ""))
                layers.append(C["WATER_SOURCE_LAYER"] or layer)
                wheres.append(C["WATER_WHERE"] or where)
    out = dict(C)
    out["WATER_SOURCE"] = files[0] if len(files) == 1 else files
    out["WATER_SOURCE_LAYER"] = C["WATER_SOURCE_LAYER"] or groups[0][1]
    out["WATER_WHERE"] = C["WATER_WHERE"] or groups[0][2]
    if len(groups) > 1:                                 # providers side by side: each file is read with its own layer and filter
        out["_WATER_LAYERS"], out["_WATER_WHERES"] = layers, wheres
    if extra := found.get("extra"):
        about = next(s for s in found["sources"] if s["name"] == extra["source"])
        out["_WATER_EXTRA"] = {"paths": [str(shared / t["path"]) for t in found["tiles"] if t.get("source") == extra["source"]],
                               "values": extra["values"], "label": about["label"], "cell_m": about.get("cell_m"),
                               "detail_m": water_catalog.detail_of(found)}
    return out


def extra_paths(C):
    """The files of the extra water raster (water_view), if there is one."""
    return (C.get("_WATER_EXTRA") or {}).get("paths", [])


def plan_water_collect(C, create=False):
    need_border(C, "Collect surface water")
    masks, more = paint_area(C, "water_collect", "Collect surface water")
    own, made = border_input(C)
    params = {"WATER_PROVIDER": C["WATER_PROVIDER"], "catalogue": water_catalog.VERSION, "CRS_WKT": C["CRS_WKT"]} | more
    if any(water_catalog.extra_wanted(k, C["DEM_RES_M"], C["WATER_EXTRA"]) for k in water_catalog.DETAIL_M):
        params["extra"] = {**water_catalog.EXTRAS, "ccap_water": [1]}           # only then: other plans stay up to date
    return Plan(stage_signature("water_collect", WATER_COLLECT_VERSION, params, own, masks + made), water_plan_path(C), [])


def stage_water_collect(C, force):
    if C["WATER_PROVIDER"] is None:
        return
    if off := water_collect_off(C):
        info(f"Collect surface water: {off}")
        return
    plan = plan_water_collect(C, create=True)
    if not stage_is_current(C, "water_collect", "Collect surface water", plan, force):
        info(f"Collect surface water: {C['WATER_PROVIDER']}")
        margin = C["DEM_RES_M"] * dem_catalog.MARGIN_CELLS
        with step("Reading the land"):
            parts = [g for p in cover_masks(C, "water_collect") for g in gpd.read_file(p).to_crs(C["CRS"]).geometry.values if g is not None]
            lon, lat = dem_catalog.area_points(parts, C["CRS"], 3000.0, margin, outer_border(C).buffer(margin))
        if not len(lon):
            raise SystemExit("Collect surface water: there is no land inside the outermost border")
        found = water_catalog.plan((lon, lat), C["WATER_PROVIDER"], info, cell_m=C["DEM_RES_M"], extra=C["WATER_EXTRA"])
        for text in found["warnings"]:
            warn(f"  {text}")
        if not found["tiles"]:
            raise SystemExit("Collect surface water: no lake and river data found for this map")
        tmp = plan.out.with_name(plan.out.name + ".part")
        dem_catalog.write_plan(tmp, found)
        put_result(C, "water_collect", tmp, plan.out)
        stage_done(C, "water_collect", plan)
        for s in found["sources"]:
            mine = [t for t in found["tiles"] if t["source"] == s["name"]]
            info(f"  {s['label']}: {len(mine):,} file{'s' if len(mine) != 1 else ''}, {fetch.size_text(sum(t['size'] or 0 for t in mine))}")
    view = water_view(C)
    need_files(C, "Collect surface water", water_sources(view) + extra_paths(view))


def cover_raster(C, pre, path, force):
    """Write `path`: the share (0..1) of every RES_M cell that is covered by the wanted classes. Reused when the source, classes and grid
    are unchanged (it is the slow part), so the settings after it are quick to try. Returns (cover, transform)."""
    res, classes = float(C[f"{pre}_RES_M"]), sorted(set(C[f"{pre}_CLASSES"]))
    pad = C[f"{pre}_CLOSE_GAPS_M"] + C[f"{pre}_GROW_M"] + 2 * res      # room for the buffers, so the map edge leaves no trace inside it
    x0, y0, x1, y1 = outer_border(C).bounds
    x0, y0 = math.floor((x0 - pad) / res) * res, math.floor((y0 - pad) / res) * res
    W, H = math.ceil((x1 + pad - x0) / res), math.ceil((y1 + pad - y0) / res)
    transform = from_origin(x0, y0 + H * res, res, res)
    sig = stage_signature("cover", COVER_VERSION, {"classes": classes, "grid": [x0, y0, W, H, res], "crs": C["CRS_WKT"]},
                          raster_files(C, [C[f"{pre}_SOURCE"]]))
    if path.exists() and not force:
        try:
            with rasterio.open(path) as src:
                if src.tags().get("PREP_SIGNATURE") == sig:
                    info(f"  {path.name}: unchanged, used again")
                    return src.read(1), transform
        except rasterio.errors.RasterioIOError:
            pass                                          # damaged: made again
    # a file, or tiles (a folder, a packed file) joined into one virtual raster
    layers = dem_layers([C[f"{pre}_SOURCE"]], outer_border(C).bounds, C["RIO_CRS"], -1.0, info, lambda f: unpack(C, f),
                        heights=False, listed=lambda folder: listed(C, folder))
    out = np.zeros((H, W), dtype=np.float32)
    found = set()
    windows = list(_windows(W, H, 1024))
    for layer in layers:                                  # tiles in several projections (UTM zones): one after the other, the higher share wins
        _read_cover(C, pre, layer, res, classes, transform, windows, out, found, len(layers) > 1)
    absent = [c for c in classes if c not in found]
    if absent:
        warn(f"{pre}_CLASSES: {', '.join(map(str, absent))} not found in {', '.join(l.label for l in layers)} on this map")
    tmp = str(path) + ".part.tif"
    with rasterio.open(tmp, "w", **_profile(transform, W, H, None, C["RIO_CRS"])) as dst:
        dst.write(out, 1)
        dst.update_tags(PREP_SIGNATURE=sig)
    replace_file(tmp, path)
    return out, transform


def _cover_params(C, pre):
    return {k: C[f"{pre}_{k}"] for k in _COVER_KEYS[1:]} | {k[len(pre) + 1:]: v for k, v in _extra_sizes(C, pre.lower()).items()}


def _plan_cover(C, create, name, pre, label):
    if cover_from_plan(C, pre):
        need_result(cover_plan_path(C), label, "cover_collect")
    C = cover_view(C)
    need_source(C, f"{pre}_SOURCE")
    folder = Path(C["INTERIM_FOLDER"])
    need_border(C, label)
    masks, more = paint_area(C, name, label)
    own, made = border_input(C)
    params = _cover_params(C, pre)
    params.update(CRS_WKT=C["CRS_WKT"], cover=COVER_VERSION, edits=edits_id(C, f"{pre}_EDITS", create), **more)
    return Plan(stage_signature(name, VEG_VERSION, params, [*raster_files(C, [C[f"{pre}_SOURCE"]]), *own], [*map(Path, masks), *made]),
                folder / f"{name}_mask.gpkg", [folder / f"{name}_mask_debug.gpkg", folder / f"{name}_cover.tif"])


def _stage_cover(C, force, name, pre, label):
    """One land cover layer: classes -> share of each cell -> patches -> closed up, holes filled, smoothed, clipped to the land mask."""
    if C[f"{pre}_SOURCE"] is None:
        info(f"{label}: none (no [{name}] section)")
        return
    plan = _plan_cover(C, True, name, pre, label)
    if stage_is_current(C, name, label, plan, force):
        return
    C = cover_view(C)
    out, (dbg, cover_path), params, crs = plan.out, plan.others, _cover_params(C, pre), C["CRS"]
    masks = cover_masks(C, name)
    res, close, grow = float(params["RES_M"]), params["CLOSE_GAPS_M"], params["GROW_M"]
    info(f"{label} from {os.path.basename(C[f'{pre}_SOURCE'])}: classes {', '.join(map(str, params['CLASSES']))}, {res:g} m cells")
    info(size_note(C, *(f"{pre}_{k}" for k in ("RES_M", "MIN_PATCH_KM2", "CLOSE_GAPS_M", "GROW_M", "FILL_HOLES_KM2", "MIN_PIECE_KM2"))))
    both = set(C["CROPS_CLASSES"] or ()) & set(C["ALL_VEG_CLASSES"] or ())
    if name == "crops" and both and C["CROPS_SOURCE"] == C["ALL_VEG_SOURCE"]:
        warn(f"classes {', '.join(map(str, sorted(both)))} are in ALL_VEG_CLASSES too: all vegetation is painted over cropland, so that "
             f"cropland won't show. Take them out of ALL_VEG_CLASSES")
    cover, transform = cover_raster(C, pre, cover_path, force)

    with step("Outlining the patches"):
        mask = (cover >= params["MIN_COVER"]).astype(np.uint8)
        min_cells = int(round(params["MIN_PATCH_KM2"] * 1e6 / (res * res)))
        if min_cells > 1:                                 # patches smaller than this go, and so do gaps in the vegetation
            mask = sieve(mask, min_cells, connectivity=8)
        # traced along cell edges only (4): patches that touch at a corner stay apart here, which keeps every polygon valid
        patches = [shapely.geometry.shape(g) for g, _ in shapes(mask, mask=mask.astype(bool), transform=transform, connectivity=4)]
    if not patches:
        warn(f"no {label.lower()} on this map: check {pre}_SOURCE and {pre}_CLASSES")
    with step("Closing gaps"):
        parts = shrink_parts(buffer_parts(patches, close), close)
        parts = buffer_parts(parts, grow) if grow else _pieces(shapely.union_all(parts)) if parts else []
    with step("Filling holes and smoothing"):
        min_hole, filled, smooth = params["FILL_HOLES_KM2"] * 1e6, [], []
        for p in parts:
            holes = []
            for r in p.interiors:
                h = Polygon(r)
                if h.area < min_hole:
                    filled.append(h)
                else:
                    holes.append(smooth_ring(r, params["SMOOTH_PASSES"]))
            smooth.append(Polygon(smooth_ring(p.exterior, params["SMOOTH_PASSES"]), holes))
        valid = [q for g in shapely.make_valid(np.asarray(smooth, dtype=object)) for q in _pieces(g)] if smooth else []
        veg = join_touching(valid) if valid else Polygon()
    with step("Clipping to the land mask" + (" and the unmapped land" if len(masks) > 1 else "")):
        land = read_area(masks, crs)
        veg, dropped, min_piece = polys_only(veg.intersection(land)), [], params.get("MIN_PIECE_KM2", 0) * 1e6
        if min_piece:                                     # too small to print, also after everything that could be joined up is
            parts = _pieces(veg)
            dropped, veg = [p for p in parts if p.area < min_piece], MultiPolygon([p for p in parts if p.area >= min_piece])
        edited, added, removed = apply_edits(C, f"{pre}_EDITS", veg)
        if not (added.is_empty and removed.is_empty):     # the land mask still wins over anything drawn
            edited = polys_only(edited.intersection(land))
            added, removed, veg = polys_only(edited.difference(veg)), polys_only(veg.difference(edited)), edited
    final = [p for p in shapely.get_parts(veg) if not p.is_empty]
    with step(f"Writing {out.name}"):
        write_result(C, name, plan, final)
        write_layers(dbg, {"patches": parts_gdf(patches, crs), "filled_holes": parts_gdf(filled, crs), "dropped_small": parts_gdf(dropped, crs),
                           "edits_added": parts_gdf(shapely.get_parts(added), crs),
                           "edits_removed": parts_gdf(shapely.get_parts(removed), crs)}, crs)
    info(f"  {sum(p.area for p in patches) / 1e6:,.0f} km2 of patches -> {len(final):,} polygons, {veg.area / 1e6:,.0f} km2"
         + (f"; filled {len(filled):,} holes < {params['FILL_HOLES_KM2']:g} km2" if filled else "")
         + (f"; dropped {len(dropped):,} pieces < {params['MIN_PIECE_KM2']:g} km2" if dropped else "") + edits_note(added, removed))
    stage_done(C, name, plan)


def plan_all_veg(C, create=False):
    return _plan_cover(C, create, "all_veg", "ALL_VEG", "All vegetation")


def plan_crops(C, create=False):
    return _plan_cover(C, create, "crops", "CROPS", "Cropland")


def plan_forest(C, create=False):
    return _plan_cover(C, create, "forest", "FOREST", "Forest")


def stage_all_veg(C, force):
    _stage_cover(C, force, "all_veg", "ALL_VEG", "All vegetation")


def stage_crops(C, force):
    _stage_cover(C, force, "crops", "CROPS", "Cropland")


def stage_forest(C, force):
    _stage_cover(C, force, "forest", "FOREST", "Forest")


# ---------------------------------------------------------------- stage 6: glaciers
ICE_VERSION = "ice-v1"


def plan_ice(C, create=False):
    need_source(C, "ICE_SOURCE")
    folder = Path(C["INTERIM_FOLDER"])
    need_border(C, "Glaciers")
    masks, more = paint_area(C, "ice", "Glaciers")
    own, made = border_input(C)
    params = {k: C[k] for k in ("ICE_SOURCE_LAYER", "ICE_MIN_AREA_KM2", "CRS_WKT")}
    params.update(_extra_sizes(C, "ice"), edits=edits_id(C, "ICE_EDITS", create), **more)
    if C["ICE_MIN_AREA_KM2"]:                             # only then: glaciers kept whole (0) stay up to date
        params["small_ice_in_groups_m"] = round(ice_gap_m(C), 3)
    params |= source_params(C, "ICE_SOURCE", mask_cell(C))
    return Plan(stage_signature("ice", ICE_VERSION, params, [*source_files(C, "ICE_SOURCE"), *own], [*map(Path, masks), *made]),
                folder / "ice_mask.gpkg", [folder / "ice_mask_debug.gpkg"])


def ice_gap_m(C):
    """Glaciers closer together than this count as one for the smallest size: the thinnest line that prints, on the ground."""
    return print_sizes.THIN_PER_NOZZLE * C["NOZZLE_MM"] * C["SCALE"] / 1000.0


def ice_groups(C, parts, min_area):
    """Which glaciers to keep: those in a group of at least min_area (m2), a group being glaciers less than ice_gap_m apart. Too small one by
    one, a field of small cirque glaciers still shows as a whole. Their outlines stay as they are: nothing is joined."""
    groups = np.asarray(buffer_parts(parts, ice_gap_m(C) / 2, quad_segs=2), dtype=object)
    inside, group = shapely.STRtree(groups).query(shapely.point_on_surface(np.asarray(parts, dtype=object)), predicate="within")
    of = np.full(len(parts), -1)
    of[inside] = group
    area = np.bincount(of[of >= 0], weights=shapely.area(np.asarray(parts, dtype=object))[of >= 0], minlength=len(groups))
    return np.array([o < 0 or area[o] >= min_area for o in of])                     # one not found (never seen): kept


def stage_ice(C, force):
    """Glacier polygons -> dissolved, joined up across narrow gaps (off = the outlines stay as they are), small ones dropped, clipped to the land mask."""
    if C["ICE_SOURCE"] is None:
        info("Glaciers: none (no [ice] section)")
        return
    plan = plan_ice(C, create=True)
    if stage_is_current(C, "ice", "Glaciers", plan, force):
        return
    out, (dbg,), crs = plan.out, plan.others, C["CRS"]
    masks = cover_masks(C, "ice")
    files = water_sources(C, "ICE_SOURCE")
    info(f"Glaciers from {' and '.join(os.path.basename(p) for p in files)}")
    info(size_note(C, "ICE_CLOSE_GAPS_M", "ICE_MIN_AREA_KM2"))
    with step("Reading and dissolving the glaciers"):
        ice, n_src = read_source(C, "ICE_SOURCE", mask_cell(C), outer_border(C).bounds, layer=C["ICE_SOURCE_LAYER"], touching=outer_border(C),
                                 in_blocks=True)
    parts = [p for p in shapely.get_parts(ice) if not p.is_empty]
    if not parts:
        warn("no glaciers on this map: check ICE_SOURCE")
    if C["ICE_CLOSE_GAPS_M"] and parts:
        with step("Closing gaps"):
            parts = close_parts(parts, C["ICE_CLOSE_GAPS_M"])
    min_area = C["ICE_MIN_AREA_KM2"] * 1e6                # judged before clipping: a glacier cut by the coast is still a big glacier
    big = ice_groups(C, parts, min_area) if min_area and parts else np.ones(len(parts), bool)
    kept, dropped = [p for p, b in zip(parts, big) if b], [p for p, b in zip(parts, big) if not b]
    with step("Clipping to the land mask" + (" and the unmapped land" if len(masks) > 1 else "")):
        land = read_area(masks, crs)
        whole = MultiPolygon(kept)                        # pieces of a union: they don't overlap
        ice = polys_only(whole.intersection(land))
        off_land = polys_only(whole.difference(land))
        edited, added, removed = apply_edits(C, "ICE_EDITS", ice)
        if not (added.is_empty and removed.is_empty):     # the land mask still wins over anything drawn
            edited = polys_only(edited.intersection(land))
            added, removed, ice = polys_only(edited.difference(ice)), polys_only(ice.difference(edited)), edited
    final = [p for p in shapely.get_parts(ice) if not p.is_empty]
    with step(f"Writing {out.name}"):
        write_result(C, "ice", plan, final)
        write_layers(dbg, {"off_land": parts_gdf(shapely.get_parts(off_land), crs), "dropped_small": parts_gdf(dropped, crs),
                           "edits_added": parts_gdf(shapely.get_parts(added), crs),
                           "edits_removed": parts_gdf(shapely.get_parts(removed), crs)}, crs)
    info(f"  {n_src:,} glaciers -> {len(final):,} polygons, {ice.area / 1e6:,.0f} km2; left out {off_land.area / 1e6:,.1f} km2 outside the land mask"
         + (f"; dropped {len(dropped):,} smaller than {C['ICE_MIN_AREA_KM2']:g} km2 together with the glaciers less than {ice_gap_m(C):,.0f} m from them "
            f"({sum(p.area for p in dropped) / 1e6:,.1f} km2)" if dropped else "")
         + edits_note(added, removed))
    stage_done(C, "ice", plan)


# ---------------------------------------------------------------- stage 7: surface water (lakes and rivers)
WATER_VERSION = "water-v1"
WATER_EXTRA_VERSION = 1            # of the way extra water from a raster is added (add_extra_water)
EXTRA_GAP_CELLS = 2                # extra water within this many raster cells of the polygons is theirs (at least; or the polygons' own detail)


def add_extra_water(water, extra, cell, min_area=0.0, detail=0.0):
    """The polygons `water` plus the raster's `extra` water where they have none. Within 2 x gap of the polygons (gap: their detail on the
    ground, at least EXTRA_GAP_CELLS cells) the water is theirs: their outlines win, and a shore the raster draws a little elsewhere adds
    nothing. Of the rest, pieces of at least min_area m2 are added, grown back over that strip within the raster's water so a creek still
    reaches its lake (taking the raster's shore only right there). Returns (water, the pieces added)."""
    if extra.is_empty:
        return water, []
    reach = 2 * max(EXTRA_GAP_CELLS * cell, detail)
    own = polys_only(extra.difference(water.buffer(reach, quad_segs=4))) if not water.is_empty else extra
    pieces = np.array([p for p in shapely.get_parts(own) if p.area >= max(min_area, cell * cell)], dtype=object)
    if not len(pieces):
        return water, []
    grown = polys_only(shapely.intersection(shapely.union_all(shapely.buffer(pieces, reach + cell, quad_segs=2)), extra))
    added = polys_only(shapely.difference(grown, water)) if not water.is_empty else grown
    added = [p for p in shapely.get_parts(added) if p.intersects(shapely.union_all(pieces))]
    return polys_only(shapely.union_all([water, *added])), added


def _line_sizes():
    return [s.ground for s in print_sizes.SIZES["water"] if s.ground.startswith("WATER_LINES_")]


def water_sources(C, key="WATER_SOURCE", want=...):
    """The files of WATER_SOURCE (or another key of _ONE_OR_MORE, or one of a single path), as a list, each with {cell} filled in (at_cell)."""
    paths = [C[key]] if isinstance(C[key], str) and C[key] else C[key] or []
    return [at_cell(C, key, p, want) for p in paths]




def at_cell(C, key, path, want=...):
    """A source path with {cell} filled in from KEY_CELLS (filled_in). want: ... = the cell the stages after the border trace masks on (mask_cell);
    None = the coarsest (the border's first look, or no border yet)."""
    return filled_in(path, C.get(f"{key}_CELLS"), mask_cell(C) if want is ... else want, key) if CELL in str(path) else path


def plan_water(C, create=False):
    C = water_view(C)
    for key in [k for k in ("WATER_SOURCE", "WATER_LINES_SOURCE") if C[k]] or ["WATER_SOURCE"]:         # one of the two will do
        need_source(C, key)
    folder = Path(C["INTERIM_FOLDER"])
    need_border(C, "Surface water")
    masks, more = paint_area(C, "water", "Surface water")
    own, made = border_input(C)
    numbers = [s.ground for s in print_sizes.SIZES["water"] if not s.extra and s.ground not in _line_sizes()]
    params = {k: C[k] for k in (*numbers, "WATER_SOURCE_LAYER", "WATER_WHERE", "CRS_WKT")}
    params.update(_extra_sizes(C, "water"), edits=edits_id(C, "WATER_EDITS", create), **more)
    if C["WATER_JOIN_BY"]:                                # these came later: only there when used, so older results stay up to date
        params["WATER_JOIN_BY"] = C["WATER_JOIN_BY"]
    if C.get("_WATER_LAYERS"):                            # NHD and OpenStreetMap side by side
        params["per_file"] = {"layers": C["_WATER_LAYERS"], "wheres": C["_WATER_WHERES"]}
    if C["WATER_LINES_SOURCE"]:
        params.update({k: C[k] for k in (*_line_sizes(), "WATER_LINES_SOURCE_LAYER", "WATER_LINES_WHERE")})
    if extra := C.get("_WATER_EXTRA"):                  # only then: other results stay up to date
        params["extra"] = {"values": extra["values"], "cell_m": round(mask_cell(C), 3), "detail_m": extra["detail_m"], "version": WATER_EXTRA_VERSION}
    sources = [*water_sources(C), *water_sources(C, "WATER_LINES_SOURCE"), *extra_paths(C)]
    return Plan(stage_signature("water", WATER_VERSION, params, [*sources, *own], [*map(Path, masks), *made]),
                folder / "water_mask.gpkg", [folder / "water_mask_debug.gpkg"])


def river_lines(C, land):
    """The lines of WATER_LINES_SOURCE on land that belong to something long enough, and how many lines there were."""
    border, shared = outer_border(C), sources.shared_folder(C["_PROJECT"])
    lines = np.concatenate([read_lines(sources.local(p, unpacked(C), info=info, shared=shared), C["CRS"], C["WATER_LINES_SOURCE_LAYER"],
                                       C["WATER_LINES_WHERE"], touching=border) for p in water_sources(C, "WATER_LINES_SOURCE")])
    n = len(lines)
    # a river comes in many pieces, from one confluence to the next: what counts is the length of everything that hangs together
    group = connected(lines)
    length = np.bincount(group, weights=shapely.length(lines), minlength=1)
    lines = lines[length[group] >= C["WATER_LINES_MIN_LENGTH_M"]] if n else lines
    shapely.prepare(land)
    inside = shapely.contains_properly(land, lines)
    cut = shapely.get_parts(shapely.intersection(lines[~inside], land)) if (~inside).any() else np.array([], dtype=object)
    cut = shapely.get_parts(cut)                          # a collection can hold multi-part lines
    return np.concatenate([lines[inside], cut[shapely.length(cut) > 0]]), n


def stage_water(C, force):
    """Lake and river polygons -> the big ones, joined up, small pieces and islands dropped, widened so they show on the print."""
    if C["WATER_SOURCE"] is None and not C["WATER_LINES_SOURCE"]:
        info("Surface water: none (no [water] section)")
        return
    plan = plan_water(C, create=True)
    C = water_view(C)
    if stage_is_current(C, "water", "Surface water", plan, force):
        return
    out, (dbg,), crs = plan.out, plan.others, C["CRS"]
    masks = cover_masks(C, "water")
    info("Surface water from " + " and ".join(os.path.basename(p) for p in (*water_sources(C), *water_sources(C, "WATER_LINES_SOURCE"))))
    info(size_note(C, *(s.ground for s in print_sizes.SIZES["water"] if C["WATER_LINES_SOURCE"] or s.ground not in _line_sizes())))
    with step("Reading and dissolving the lakes and rivers"):
        water, n_src, lines, n_lines = Polygon(), 0, [], 0
        if C["WATER_SOURCE"]:
            water, n_src = read_union([sources.local(p, unpacked(C), info=info, shared=sources.shared_folder(C["_PROJECT"])) for p in water_sources(C)], crs,
                                      C["WATER_SOURCE_LAYER"], C.get("_WATER_WHERES") or C["WATER_WHERE"], touching=outer_border(C),
                                      min_km2=C["WATER_MIN_SOURCE_KM2"], in_blocks=True, join_by=C["WATER_JOIN_BY"], layers=C.get("_WATER_LAYERS"))
            water = polys_only(shapely.force_2d(water))
    if C["WATER_SOURCE"] and water.is_empty:
        warn("no lakes or rivers on this map: check WATER_SOURCE, WATER_WHERE and WATER_MIN_SOURCE_KM2")
    extra_added = []
    if extra := C.get("_WATER_EXTRA"):
        cell = mask_cell(C)
        raster, _ = read_raster_union(C, extra["paths"], extra["values"], cell, outer_border(C).bounds, f"Reading the water of {extra['label']}")
        with step(f"Adding water the polygons lack, from {extra['label']}"):
            cell = max(cell, extra["cell_m"] or 0)           # read_raster_union never traces finer than the raster
            water, extra_added = add_extra_water(water, raster, cell, C["WATER_MIN_SOURCE_KM2"] * 1e6, extra["detail_m"])
        more = sum(p.area for p in extra_added)
        info(f"  {len(extra_added):,} pieces of water added from {extra['label']}, "
             + (f"{more / 1e6:,.2f} km2" if more >= 1e5 else f"{more:,.0f} m2"))
    with step("Clipping to the land mask" + (" and the unmapped land" if len(masks) > 1 else "")):
        land = read_area(masks, crs)
        source = [p for p in shapely.get_parts(polys_only(water.intersection(land))) if not p.is_empty]
    if C["WATER_LINES_SOURCE"]:
        with step("Reading the rivers drawn as lines"):
            lines, n_lines = river_lines(C, land)
        if not len(lines):
            warn("no rivers drawn as lines on this map: check WATER_LINES_SOURCE, WATER_LINES_WHERE and WATER_LINES_MIN_LENGTH_MM")
    with step("Closing gaps"):
        parts = close_parts(source, C["WATER_CLOSE_GAPS_M"])
    with step("Dropping small pieces, filling islands and widening"):
        min_area, min_hole, filled, kept = C["WATER_MIN_AREA_KM2"] * 1e6, C["WATER_FILL_HOLES_KM2"] * 1e6, [], []
        dropped = [p for p in parts if p.area < min_area]
        for p in parts:
            if p.area >= min_area:
                holes = [Polygon(r) for r in p.interiors]
                filled += [h for h in holes if h.area < min_hole]
                kept.append(Polygon(p.exterior, [h.exterior for h in holes if h.area >= min_hole]))
        # not clipped to the land again: the tiler never paints the sea, and a river that stops exactly on the coastline would leave
        # specks of land colour along its mouth
        parts = buffer_parts(kept, C["WATER_GROW_M"], 5)
    if C["WATER_MIN_WIDTH_M"] and parts:
        with step("Widening what is too narrow to print"):
            parts = widen_narrow(parts, C["WATER_MIN_WIDTH_M"], known=2 * C["WATER_GROW_M"])
    if len(lines) and C["WATER_LINES_WIDTH_M"]:           # they have their width already: not widened with the others
        with step("Giving the lines their width"):
            drawn = shapely.buffer(lines, C["WATER_LINES_WIDTH_M"] / 2, quad_segs=5)
            parts = _pieces(union_in_blocks(np.concatenate([np.asarray(parts, dtype=object), drawn])))
    if C["WATER_MIN_LAND_M"] and parts:
        with step("Filling land too narrow to print"):        # last: widening makes the land between two channels narrower
            parts = close_parts(parts, C["WATER_MIN_LAND_M"] / 2)
    with step("Applying hand edits"):
        water = polys_only(shapely.union_all(parts))
        water, added, removed = apply_edits(C, "WATER_EDITS", water)
    if len(lines) and water.area > 0.2 * land.area:
        warn(f"{water.area / land.area:.0%} of the land is water now: too many rivers for this scale? Keep the bigger ones with WATER_LINES_WHERE, "
             "e.g. by stream order or discharge")
    final = [p for p in shapely.get_parts(water) if not p.is_empty]
    with step(f"Writing {out.name}"):
        write_result(C, "water", plan, final)
        write_layers(dbg, {"source_on_land": parts_gdf(source, crs), **({"extra_added": parts_gdf(extra_added, crs)} if extra else {}), "lines_on_land": gpd.GeoDataFrame(geometry=list(lines), crs=crs), "dropped_small": parts_gdf(dropped, crs),
                           "filled_islands": parts_gdf(filled, crs), "edits_added": parts_gdf(shapely.get_parts(added), crs),
                           "edits_removed": parts_gdf(shapely.get_parts(removed), crs)}, crs)
    if n_lines:
        info(f"  {n_lines:,} river lines, {float(shapely.length(lines).sum()) / 1e3:,.0f} km of them used")
    info(f"  {n_src:,} lakes and rivers of {C['WATER_MIN_SOURCE_KM2']:g} km2 and up ({sum(p.area for p in source) / 1e6:,.0f} km2 on land) -> "
         f"{len(final):,} polygons, {water.area / 1e6:,.0f} km2; dropped {len(dropped):,} small pieces, filled {len(filled):,} islands"
         + edits_note(added, removed))
    stage_done(C, "water", plan)


# ---------------------------------------------------------------- stage 8: tile grid
GRID_VERSION = "grid-v4"
GRID_LATLON, GRID_RECTANGULAR = "latlon", "rectangular"      # GRID_LINES: along parallels and meridians, or straight along the map's x and y
GRID_LINES = (GRID_LATLON, GRID_RECTANGULAR)
_GRID_BUILD_KEYS = ("DUAL_W_MM", "DUAL_D_MM", "PRIME_TOWER_AUTOPLACE", "PRIME_TOWER_DEPTH_MM", "PRIME_TOWER_GAP_MM", "BASE_MM")
_GRID_PLATE_KEYS = ("DUAL_X_MM", "PRIME_TOWER_CORNER", "TILE_SHIFT_FOR_TOWER", "TILE_SHIFT_STEP_MM", "ROTATE_FOR_BALANCE", "ROTATE_MIN_GAIN_MM",
                    "PLATE_MARGIN_MM", "BULLNOSE_ENABLED", "SIMPLIFY_MM")                 # how the tiler puts a tile on its plate


def _grid_template(C):
    """(settings of the Studio template, {} if there is none; the prime tower to make room for, None if there is none)"""
    tpl = parse_template_settings(read_template_raw(slicer_template(C)))
    return tpl, tower_box(SimpleNamespace(**C["BUILD"]), tpl)


def plan_grid(C, create=False):
    out = Path(C["INTERIM_FOLDER"]) / "tile_grid.gpkg"
    need_own_path(C, "GRID_PATH", out, "tile_grid")
    need_border(C, "Tile grid")
    keys = _OPTIONAL_STAGES["tile_grid"]
    need_numbers(C, keys)
    missing = [k for k in _GRID_BUILD_KEYS if k not in C["BUILD"]]
    if missing:
        raise SystemExit(f"{Path(C['BUILD_CONFIG']).name}: needs {', '.join(missing)}")
    params = {k: C[k] for k in (*keys, "SCALE", "CRS_WKT")} | {k: C["BUILD"][k] for k in _GRID_BUILD_KEYS} | {k: C["BUILD"].get(k) for k in _GRID_PLATE_KEYS}
    tpl, tower = _grid_template(C)
    params |= {"TOWER": tower, "BED": template_bed_size(tpl, C["BUILD"].get("BED_W_MM"), C["BUILD"].get("BED_D_MM"))}
    if exclude_tag(tpl):                                    # only then: grids for other printers stay up to date
        params["EXCLUDE"] = exclude_tag(tpl)
    if C["GRID_LINES"] != GRID_LATLON:                      # only then: grids along parallels and meridians stay up to date
        params["GRID_LINES"] = C["GRID_LINES"]
    own, made = border_input(C)
    return Plan(stage_signature("tile_grid", GRID_VERSION, params, own, made), out, [out.with_name("tile_grid_debug.gpkg")])


def _upright_size(g, mm):
    """(width, height) in mm of the tightest rectangle around a tile, which may lie at an angle: the width is the side nearest to the map's x."""
    a, b, c = shapely.get_coordinates(shapely.minimum_rotated_rectangle(g))[:3]
    one, two = np.abs(b - a), np.abs(c - b)
    if one[0] * two[1] < one[1] * two[0]:
        one, two = two, one
    return float(np.hypot(*one)) / mm, float(np.hypot(*two)) / mm


def stage_grid(C, force):
    """Rows and columns of tiles along parallels and meridians (or, with GRID_LINES "rectangular", straight along the map's x and y), as few as
    the printer allows, by the same rules as the tiler (layout.plate_check). A first version, to be refined by hand."""
    if C["GRID_TILE_MARGIN_MM"] is None:
        info("Tile grid: your own file (no [tile_grid] section)")
        return
    plan = plan_grid(C, create=True)
    if stage_is_current(C, "tile_grid", "Tile grid", plan, force):
        return
    out, (dbg,), crs, b, mm = plan.out, plan.others, C["CRS"], C["BUILD"], C["SCALE"] / 1000.0
    tpl, tower = _grid_template(C)
    # without a template nobody knows how big the tower is, and the tiler doesn't place it: a strip for it. With one, every tile is tried on the plate
    strip = b["PRIME_TOWER_DEPTH_MM"] + b["PRIME_TOWER_GAP_MM"] if b["PRIME_TOWER_AUTOPLACE"] and not tpl else 0.0
    sizes = largest_tile_mm(b["DUAL_W_MM"], b["DUAL_D_MM"], C["GRID_TILE_MARGIN_MM"], strip)
    if not sizes:
        raise SystemExit("config: no room for a tile on the plate: lower GRID_TILE_MARGIN_MM")
    info(f"Tile grid for a {b['DUAL_W_MM']:g} x {b['DUAL_D_MM']:g} mm plate: tiles up to {' or '.join(f'{w:g} x {d:g}' for w, d in sizes)} mm"
         + (" (the rest is for the prime tower)" if strip else f", with room for a prime tower of {tower[0]:g} x {tower[1]:g} mm" if tower else ""))
    cfg = load_tiler_config(C["BUILD_CONFIG"])
    problem = plate_check(cfg, load_outline(cfg, cfg.BORDER_PATH))
    reach = max(3.0, 0.25 * b["BASE_MM"]) * mm            # a bullnose edge grows about 0.21 x BASE_MM out of the border
    latlon = C["GRID_LINES"] == GRID_LATLON
    with step("Trying grids on the plate"):
        found = make_grid(outer_border(C), [(w * mm, d * mm) for w, d in sizes], reach, C["GRID_JOIN_BELOW_PERCENT"] / 100.0, crs if latlon else None,
                          lambda cell: not problem(cell))
    if found is None:
        raise SystemExit("No grid was found whose tiles all fit the printer: lower GRID_TILE_MARGIN_MM, or check the sizes of the printer")
    cells, held, graticule = found
    if latlon and not graticule:
        info("  meridians and parallels make no grid here (the map lies around a pole, or where its projection ends): the lines follow the map's own x and y")
    size = [_upright_size(g, mm) for g in held]
    ids = list(range(1, len(cells) + 1))
    with step(f"Writing {out.name}"):
        grid = gpd.GeoDataFrame({"tile_id": ids}, geometry=cells, crs=crs)
        write_layers(out, {"tile_grid": grid}, crs, put=lambda tmp, o: put_result(C, "tile_grid", tmp, o))
        write_layers(dbg, {"tile_shapes": gpd.GeoDataFrame({"tile_id": ids, "width_mm": [round(w, 1) for w, _ in size], "height_mm": [round(h, 1) for _, h in size]},
                                                           geometry=held, crs=crs)}, crs)
    areas = [g.area / mm ** 2 / 100 for g in held]
    info(f"  {len(cells)} tiles of {min(areas):,.0f} to {max(areas):,.0f} cm2, the widest {max(w for w, _ in size):.0f} mm, the highest {max(h for _, h in size):.0f} mm "
         f"(sizes in the tile_shapes layer of {dbg.name})")
    split = [str(i) for i, g in zip(ids, held) if len(shapely.get_parts(g)) > 1]
    if split:
        info(f"  in more than one piece: tile {', '.join(split)}")
    check = check_grid(cfg, grid, cfg.BORDER_PATH)                     # once more, as the app and the tiler do it: the grid as a whole
    for i, why in check.why.items():
        warn(f"tile {grid.at[i, 'tile_id']} does not fit the printer: {why}")
    info("  a first version: move the lines in QGIS as you like, your version is kept")
    stage_done(C, "tile_grid", plan)


def add_input(C, key, stage, used, label, own, made):
    """Put the file that project.toml names under `key` in the right list: made by a stage (which then has to have run) or the user's own."""
    if not C["BUILD"].get(key):
        raise SystemExit(f"{key} is not set in {Path(C['BUILD_CONFIG']).name}")
    path = (Path(C["BUILD_CONFIG"]).parent / C["BUILD"][key]).resolve()
    if C[used] is not None and path == (Path(C["INTERIM_FOLDER"]) / f"{stage}.gpkg").resolve():
        need_result(path, label, stage)
        made.append(str(path))
    elif not path.exists():
        raise SystemExit(f"{key} not found: {path}")
    else:
        own.append(str(path))


# ---------------------------------------------------------------- stage 9: bow-tie connectors
BOWTIES_VERSION = "bowties-v1"


def bowtie(C):
    """The settings of the connectors, checked."""
    keys = _OPTIONAL_STAGES["bowties"]
    need_numbers(C, keys)
    if not 0 < C["BOWTIE_WAIST_MM"] < C["BOWTIE_WIDTH_MM"] or not C["BOWTIE_LENGTH_MM"]:
        raise SystemExit("config: BOWTIE_WAIST_MM must be above 0 and below BOWTIE_WIDTH_MM, or the connectors don't hold; BOWTIE_LENGTH_MM must be above 0")
    smaller, two, inset = C["BOWTIE_SMALLER_SIZES"], C["BOWTIE_TWO_FROM_WIDTHS"], C["BOWTIE_TWO_INSET"]
    smaller, two, inset = [0.5, 0.25] if smaller is None else smaller, 5.0 if two is None else two, 0.25 if inset is None else inset
    if not isinstance(smaller, list) or not all(isinstance(f, (int, float)) and 0 < f < 1 for f in smaller):
        raise SystemExit("config: BOWTIE_SMALLER_SIZES must be a list of numbers between 0 and 1, e.g. [0.5, 0.25], or [] for none")
    if not isinstance(two, (int, float)) or two < 0 or not isinstance(inset, (int, float)) or not 0 < inset < 0.5:
        raise SystemExit("config: BOWTIE_TWO_FROM_WIDTHS must be 0 or more, BOWTIE_TWO_INSET between 0 and 0.5")
    return Bowtie(*(float(C[k]) for k in keys), float(C["BUILD"].get("DOVETAIL_CLEARANCE_MM") or 0), tuple(smaller), float(two), float(inset))


def plan_bowties(C, create=False):
    out = Path(C["INTERIM_FOLDER"]) / "bowties.gpkg"
    need_own_path(C, "BOWTIES_PATH", out, "bowties")
    need_border(C, "Bow-tie connectors")
    params = {"bowtie": list(bowtie(C)), "SCALE": C["SCALE"], "CRS_WKT": C["CRS_WKT"]} | {k: C["BUILD"].get(k) for k in ("SIMPLIFY_MM", "BASE_MM")}
    own, made = border_input(C)
    add_input(C, "GRID_PATH", "tile_grid", "GRID_TILE_MARGIN_MM", "Bow-tie connectors", own, made)
    return Plan(stage_signature("bowties", BOWTIES_VERSION, params, own, made), out, [])


def stage_bowties(C, force):
    """The outlines of the keys that join the tiles: one in the middle of every shared edge, two in a long one, smaller where the edge is short."""
    if C["BOWTIE_WIDTH_MM"] is None:
        info("Bow-tie connectors: " + ("your own file" if C["BUILD"].get("BOWTIES_PATH") else "none") + " (no [bowties] section)")
        return
    plan = plan_bowties(C, create=True)
    if stage_is_current(C, "bowties", "Bow-tie connectors", plan, force):
        return
    cfg, b = load_tiler_config(C["BUILD_CONFIG"]), bowtie(C)
    info(f"Bow-tie connectors, {b.width:g} mm wide ({b.waist:g} at the seam) and {b.length:g} mm long")
    grid = gpd.read_file(cfg.GRID_PATH).to_crs(C["CRS"])
    border = load_outline(cfg, cfg.BORDER_PATH, grid_clip_box(cfg, grid.total_bounds))
    with step("Placing the connectors"):
        found, unplaced, n_edges = place_bowties(cfg.MM_TO_M, b, grid, border)
    column = tile_id_column([c for c in grid.columns if c != grid.geometry.name], cfg.TILE_ID_FIELD)

    def pair(rows):
        return "/".join(tile_label(None if column is None else grid.at[i, column], i) for i in rows)
    with step(f"Writing {plan.out.name}"):
        gdf = gpd.GeoDataFrame({"size": [c.size for c in found], "tiles": [pair(c.rows) for c in found]}, geometry=[c.shape for c in found], crs=C["CRS"])
        write_layers(plan.out, {"bowties": gdf}, C["CRS"], put=lambda tmp, o: put_result(C, "bowties", tmp, o))
    small = sum(c.size != "full" for c in found)
    info(f"  {len(found)} connectors on {n_edges - len(unplaced)} of {n_edges} shared edges" + (f", {small} of them smaller: the edge is short" if small else ""))
    if unplaced:
        warn(f"no connector fits between tiles {', '.join(map(pair, unplaced))}")
    info("  move, add, resize or delete them in QGIS as you like, your version is kept")
    stage_done(C, "bowties", plan)


# ---------------------------------------------------------------- stage 10: mounting holes
MOUNT_VERSION = "mount-v2"
_MOUNT_BUILD_KEYS = ("MOUNT_HOLE_DIAMETER_MM", "TEMPLATES_MOUNT_HOLE_DIAMETER_MM", "SIMPLIFY_MM", "BASE_MM")
MOUNT_WALL_MM = 3.0                # at least this much plastic between a hole and the edge of its tile


def plan_mount(C, create=False):
    out = Path(C["INTERIM_FOLDER"]) / "mount_points.gpkg"
    need_own_path(C, "MOUNT_POINTS_PATH", out, "mount_points")
    need_border(C, "Mounting holes")
    b, keys = C["BUILD"], _OPTIONAL_STAGES["mount_points"]
    need_numbers(C, keys)
    if not C["MOUNT_EDGE_MM"] or not C["MOUNT_OVERHANG_MM"]:
        raise SystemExit("config: MOUNT_EDGE_MM and MOUNT_OVERHANG_MM must be above 0")
    own, made = border_input(C)
    add_input(C, "GRID_PATH", "tile_grid", "GRID_TILE_MARGIN_MM", "Mounting holes", own, made)
    if b.get("BOWTIES_PATH"):
        add_input(C, "BOWTIES_PATH", "bowties", "BOWTIE_WIDTH_MM", "Mounting holes", own, made)
    params = {k: C[k] for k in (*keys, "SCALE", "CRS_WKT")} | {k: b.get(k) for k in _MOUNT_BUILD_KEYS}
    if b.get("BOWTIES_PATH"):
        params |= {"DOVETAIL_CLEARANCE_MM": b.get("DOVETAIL_CLEARANCE_MM"), "BOWTIE_WALL_MM": C["BOWTIE_WALL_MM"]}
    if C["LAYOUT_SETBACK_MM"]:                                           # the layout shows the holes, too
        params["LAYOUT_SETBACK_MM"] = C["LAYOUT_SETBACK_MM"]
    return Plan(stage_signature("mount_points", MOUNT_VERSION, params, own, made), out, [])


def stage_mount(C, force):
    """A few screw holes in the back of every tile: in its corners and where it would stick out far, clear of the connectors. See mount_holes.py."""
    if C["MOUNT_EDGE_MM"] is None:
        info("Mounting holes: " + ("your own file" if C["BUILD"].get("MOUNT_POINTS_PATH") else "none") + " (no [mount_points] section)")
        return
    plan = plan_mount(C, create=True)
    if stage_is_current(C, "mount_points", "Mounting holes", plan, force):
        return
    cfg = load_tiler_config(C["BUILD_CONFIG"])
    crs, mm = C["CRS"], cfg.MM_TO_M
    info(f"Mounting holes {C['MOUNT_EDGE_MM']:g} mm from the edges, nothing more than {C['MOUNT_OVERHANG_MM']:g} mm outside the holes")
    grid = gpd.read_file(cfg.GRID_PATH).to_crs(crs)
    area = grid_clip_box(cfg, grid.total_bounds)
    border = load_outline(cfg, cfg.BORDER_PATH, area)
    edge = border.boundary.buffer(EDGE_TOL_MM * mm)
    pockets = bowtie_pockets(cfg, grid, load_bowties(cfg))[0] if cfg.BOWTIES_PATH else {i: [] for i in grid.index}
    wall = MOUNT_WALL_MM if C["BOWTIE_WALL_MM"] is None else C["BOWTIE_WALL_MM"]
    radius = max(cfg.MOUNT_HOLE_DIAMETER_MM, cfg.TEMPLATES_MOUNT_HOLE_DIAMETER_MM) / 2
    column = tile_id_column([c for c in grid.columns if c != grid.geometry.name], cfg.TILE_ID_FIELD)
    points, names, bare, loose = [], [], [], []
    with step("Placing the holes"):
        for i, cell in grid.geometry.items():
            shape = Polygon() if cell is None else polys_only(shapely.make_valid(cell).intersection(border))
            if shape.is_empty:
                continue
            name = tile_label(None if column is None else grid.at[i, column], i)
            taken = shapely.union_all(pockets[i]).buffer((radius + wall) * mm) if pockets[i] else Polygon()
            for setback in sorted({C["LAYOUT_SETBACK_MM"] or 0, 0}, reverse=True):       # clear of the edge of the layout, too, if there is room
                found, without = place_holes(shape, shape.boundary.difference(edge), taken, C["MOUNT_EDGE_MM"] * mm, C["MOUNT_OVERHANG_MM"] * mm,
                                             (radius + MOUNT_WALL_MM + setback) * mm)
                if found and not without:
                    break
            points += found
            names += [name] * len(found)
            if not found:
                bare.append(name)
            elif without:
                loose.append(name)
    with step(f"Writing {plan.out.name}"):
        write_layers(plan.out, {"mount_points": gpd.GeoDataFrame({"tile": names}, geometry=points, crs=crs)}, crs,
                     put=lambda tmp, o: put_result(C, "mount_points", tmp, o))
    info(f"  {len(points)} holes in {len(set(names))} tiles")
    if bare:
        warn(f"no room for a mounting hole in tile {', '.join(bare)}")
    if loose:
        warn(f"a separate piece without a mounting hole in tile {', '.join(loose)}")
    info("  move, add or delete points in QGIS as you like, your version is kept")
    stage_done(C, "mount_points", plan)


# ---------------------------------------------------------------- stage 11: layout border
LAYOUT_VERSION = "layout-v1"


def plan_layout(C, create=False):
    out = Path(C["INTERIM_FOLDER"]) / "layout_border.gpkg"
    need_own_path(C, "OVERHANG_PATH", out, "layout_border")
    need_border(C, "Layout border")
    keys = _OPTIONAL_STAGES["layout_border"]
    need_numbers(C, keys)
    own, made = border_input(C)
    return Plan(stage_signature("layout_border", LAYOUT_VERSION, {k: C[k] for k in (*keys, "SCALE", "CRS_WKT")}, own, made), out, [])


def stage_layout(C, force):
    """The outermost border, moved inward: the outline of the layout templates, which have to stay out of sight behind the tiles."""
    if C["LAYOUT_SETBACK_MM"] is None:
        info("Layout border: " + ("your own file" if C["BUILD"].get("OVERHANG_PATH") else "none") + " (no [layout_border] section)")
        return
    plan = plan_layout(C, create=True)
    if stage_is_current(C, "layout_border", "Layout border", plan, force):
        return
    mm = C["SCALE"] / 1000.0
    info(f"Layout border {C['LAYOUT_SETBACK_MM']:g} mm inside the outermost border")
    border = outer_border(C)
    inner = polys_only(border.buffer(-C["LAYOUT_SETBACK_MM"] * mm, quad_segs=16))
    parts = [p for p in shapely.get_parts(inner) if not p.is_empty]
    if not parts:
        raise SystemExit("config: nothing is left of the outermost border: lower LAYOUT_SETBACK_MM")
    with step(f"Writing {plan.out.name}"):
        write_result(C, "layout_border", plan, parts)
    lost = sum(not p.intersects(inner) for p in shapely.get_parts(border))
    if lost:
        warn(f"{lost} part{'s' if lost > 1 else ''} of the outermost border too narrow for it: no layout there")
    stage_done(C, "layout_border", plan)


# ---------------------------------------------------------------- last stage: citations and info
INFO_VERSION = "info-v2"                 # v2: real-world width and height


def _info_inputs(C):
    """(tiler config path, DEM, grid) as paths, for the signature and the text; None where not set."""
    b, folder = C["BUILD"], Path(C["BUILD_CONFIG"]).parent
    dem, grid = ((folder / b[k]).resolve() if b.get(k) else None for k in ("DEM_PATH", "GRID_PATH"))
    return dem, grid


def plan_info(C, create=False):
    """Citations & Info: a page about the map (see about.py). Waits for the border (the scale) and the DEM (the heights); everything else is
    used as far as it is there."""
    out = Path(C["INTERIM_FOLDER"]) / "info.md"
    need_border(C, "Citations & Info")
    if not C["SCALE"]:
        raise Waiting("Citations & Info needs the outermost border: run that stage first", "outer_border")
    dem, grid = _info_inputs(C)
    if dem is not None and not dem.exists():
        raise Waiting(f"Citations & Info needs {dem.name}: run the DEM stage first", "dem")
    plans = [(p.name, json.dumps(found, sort_keys=True)) for p, found in fetch.plan_files(C["_PROJECT"])]
    listed = Path(C["_PROJECT"]) / fetch.LIST
    tpl = slicer_template(C)
    paths = {*_PATH_KEYS, *_PATH_LIST_KEYS, *_ONE_OR_MORE, "BORDER_PATH"}

    def plain(k, v):                                      # file names, not where the project lies
        return ([Path(p).name for p in v] if isinstance(v, list) else v and Path(v).name) if k in paths else v
    simple = {k: plain(k, v) for k, v in C.items() if not k.startswith("_") and k not in ("OVERWRITE_EDITS", "VERBOSE")      # how it is run, not what
              and isinstance(v, (str, int, float, bool, list, type(None)))}
    params = {"prep": simple, "build": C["BUILD"], "plans": plans, "list": listed.read_text(encoding="utf-8-sig") if listed.is_file() else None,
              "template": tpl and tpl.is_file() and file_bytes_id(tpl)}
    own = [p for p in (dem, grid, Path(C["BORDER_PATH"])) if p is not None and p.exists()]
    return Plan(stage_signature("info", INFO_VERSION, params, own), out, [])


def stage_info(C, force):
    """Writes info.md: citations for every source the map uses, and a short description of how it was made, with its colours, scale and
    exaggeration."""
    from tiler.core import about
    plan = plan_info(C, create=True)
    if stage_is_current(C, "info", "Citations & Info", plan, force):
        return
    cfg = load_tiler_config(C["BUILD_CONFIG"])
    dem, grid = _info_inputs(C)
    heights = (relief.lowest_land(dem, cfg.SEA_THRESHOLD_M), relief.highest_land(dem, cfg.SEA_THRESHOLD_M)) if dem else None
    tiles = len(gpd.read_file(grid)) if grid and grid.exists() else None
    ground = map_extent_m(C["BORDER_PATH"], C["CRS"])
    w, h = (v * 1000.0 / C["SCALE"] for v in ground)
    tpl = slicer_template(C)
    template = parse_template_settings(read_template_raw(tpl)) if tpl and tpl.is_file() else {}
    plans, dates = {}, {}
    for path, found in fetch.plan_files(C["_PROJECT"]):
        key = {fetch.DEM_PLAN: "dem", fetch.WATER_PLAN: "water"}.get(path.name, "cover")
        plans[key], dates[key] = found, time.strftime("%Y-%m-%d", time.localtime(path.stat().st_mtime))
    C2 = {**C, "PROJECTION_LABEL": crs_label(C["CRS"]), "HAS_SEA": not (C["BORDER_MARGIN_MM"] == 0 and not C["BORDER_SEA_MM"])}
    with step("Gathering the facts"):
        found = about.facts(C2, cfg, tiles, heights, template, plans.get("dem"), plans.get("cover"), dates, (w, h), ground, plans.get("water"))
    tmp = plan.out.with_name(plan.out.name + ".part")
    tmp.write_text(about.markdown(found), encoding="utf-8", newline="\n")
    put_result(C, "info", tmp, plan.out)
    own = [e["name"] for e in found["sources"] if e.get("own")]
    info(f"Citations & Info: {len(found['sources'])} data sources, {len(found['colours'])} colours -> {plan.out.name}")
    if own:
        warn(f"no source recorded for {', '.join(own)}: add {'them' if len(own) > 1 else 'it'} to {fetch.LIST} to have {'them' if len(own) > 1 else 'it'} cited")
    stage_done(C, "info", plan)


# ---------------------------------------------------------------- main
class Stage(NamedTuple):
    name: str
    label: str
    run: Callable
    plan: Callable
    source: str                    # the setting that is None when the stage is not used
    after: tuple                   # stages whose results it reads


STAGES = [Stage("print", "Print and printer", stage_print, plan_print, "PRINT_SIZE_AXIS", ()),          # always there
          Stage("outer_border", "Outermost border", stage_border, plan_border, "BORDER_MARGIN_MM", ("print",)),
          Stage("land_mask", "Land mask", stage_land_mask, plan_land_mask, "LAND_SOURCE", ("outer_border",)),
          Stage("unmapped", "Unmapped land", stage_unmapped, plan_unmapped, "UNMAPPED_SOURCE", ("outer_border", "land_mask")),
          Stage("dem_collect", "Collect source DEMs", stage_collect, plan_collect, "DEM_KIND", ("outer_border", "land_mask", "unmapped")),
          Stage("dem", "DEM", stage_dem, plan_dem, "DEM_SOURCES", ("outer_border", "land_mask", "unmapped", "dem_collect")),
          Stage("cover_collect", "Collect land cover", stage_cover_collect, plan_cover_collect, "COVER_PROVIDER", ("outer_border", "land_mask")),
          Stage("all_veg", "All vegetation", stage_all_veg, plan_all_veg, "ALL_VEG_SOURCE", ("outer_border", "land_mask", "cover_collect")),
          Stage("crops", "Cropland", stage_crops, plan_crops, "CROPS_SOURCE", ("outer_border", "land_mask", "cover_collect")),
          Stage("forest", "Forest", stage_forest, plan_forest, "FOREST_SOURCE", ("outer_border", "land_mask", "cover_collect")),
          Stage("ice", "Glaciers", stage_ice, plan_ice, "ICE_SOURCE", ("outer_border", "land_mask")),
          Stage("water_collect", "Collect surface water", stage_water_collect, plan_water_collect, "WATER_PROVIDER", ("outer_border", "land_mask")),
          Stage("water", "Surface water", stage_water, plan_water, "WATER_SOURCE", ("outer_border", "land_mask", "water_collect")),
          Stage("tile_grid", "Tile grid", stage_grid, plan_grid, "GRID_TILE_MARGIN_MM", ("outer_border",)),
          Stage("bowties", "Bow-tie connectors", stage_bowties, plan_bowties, "BOWTIE_WIDTH_MM", ("outer_border", "tile_grid")),
          Stage("mount_points", "Mounting holes", stage_mount, plan_mount, "MOUNT_EDGE_MM", ("outer_border", "tile_grid", "bowties")),
          Stage("layout_border", "Layout border", stage_layout, plan_layout, "LAYOUT_SETBACK_MM", ("outer_border",)),
          Stage("info", "Citations & Info", stage_info, plan_info, "_INFO",                          # last, as it tells of all the others
                ("print", "outer_border", "land_mask", "unmapped", "dem_collect", "dem", "cover_collect", "all_veg", "crops", "forest", "ice",
                 "water_collect", "water", "tile_grid", "bowties", "mount_points", "layout_border"))]


def stage_status(C):
    """What a run would do, without changing anything: one dict per stage with
    state:  off (not used), problem (can't run, text says why), waiting (another stage has to run first), new (never finished),
            outdated, current
    edited: the result was edited by hand; when the stage is not current, running it stops unless the edits may be overwritten
    text:   the same in words
    sig:    fingerprint of what the stage depends on; None if it can't be told yet
    after:  the stages whose results it reads (its `after`, and the unmapped land when a layer is drawn there too)."""
    out, stale = [], set()                                # stale: stages whose result may still change
    prep_tools._KNOWN_CONTENT = {}
    try:
        for s in STAGES:
            edited, sig, after, by_hand = False, None, [x.label for x in STAGES if x.name in stale and x.name in stage_reads(C, s)], []
            off = C[s.source] is not None and {"dem_collect": collect_off, "cover_collect": cover_collect_off, "water_collect": water_collect_off}.get(s.name, lambda C: "")(C)
            if C[s.source] is None or off:
                out.append({"stage": s.name, "state": "off", "edited": False, "text": off or "not used",
                            "sig": None, "after": list(s.after)})
                continue
            try:
                if C["PRINT_PROBLEM"] and s.name != "print":
                    raise Waiting("", "print")
                plan = s.plan(C)
                sig = plan.sig
                edited = edited_by_hand(C, s.name, plan.out)
                rec = _stage_record(C, s.name)
                state = "current" if is_current(C, s.name, plan) else "outdated" if rec.get("results") else "new"
                text = {"current": "up to date", "outdated": "out of date", "new": "not finished yet" if rec else "not run yet"}[state]
                if edited:
                    text += ", edited by hand"
                if state == "current" and after:
                    text += f" for now ({' and '.join(after)} first)"
            except Waiting as e:
                state, text = "waiting", f"waiting for {next(x.label for x in STAGES if x.name == e.stage)}"
            except Download as e:                         # sources come first in the plans: what it waits for has to be found out here
                first = next((x for x in out if x["stage"] in stage_reads(C, s) and x["state"] in ("new", "waiting", "problem")), None)
                if first:
                    state, text = "waiting", f"waiting for {next(x.label for x in STAGES if x.name == first['stage'])}"
                else:
                    state = "outdated" if _stage_record(C, s.name).get("results") else "new"
                    text = f"{'out of date' if state == 'outdated' else 'not run yet'}, {e}"
            except ByHand as e:                           # can be got now, even if the stage waits for another one
                state, text, by_hand = "problem", str(e), e.files
            except SystemExit as e:
                state, text = "problem", str(e)
            if state != "current" or after:
                stale.add(s.name)
            out.append({"stage": s.name, "state": state, "edited": edited, "text": text, "sig": sig, "by_hand": by_hand,
                        "after": list(stage_reads(C, s))})
    finally:
        prep_tools._KNOWN_CONTENT = None
    return out


def main():
    utf8_output()
    ap = argparse.ArgumentParser(description="Rebuild the tiler's input layers from the raw source data.")
    ap.add_argument("config", help="the prep.toml of a project")
    ap.add_argument("--only", help="comma-separated stages to run: " + ", ".join(s.name for s in STAGES))
    ap.add_argument("--force", action="store_true", help="redo the stages even if nothing changed")
    ap.add_argument("--overwrite-edits", action="store_true", help="replace results that were edited by hand (normally a stage stops)")
    ap.add_argument("--overwrite-edits-of", metavar="STAGES", help="the same for these stages only (comma-separated)")
    ap.add_argument("--status", action="store_true", help="only say which stages are out of date; changes nothing")
    ap.add_argument("--with", dest="settings", default="{}", help="with --status: settings to use instead of those in the tiler's config, as JSON: "
                                                                  "{\"PRINT_SIZE_MM\": 800}")
    ap.add_argument("--events", action="store_true", help="also write the status and progress in a form the app can read")
    ap.add_argument("--downloads-at-once", type=int, default=fetch.AT_ONCE, metavar="N",
                    help=f"files of a missing source downloaded side by side (default {fetch.AT_ONCE})")
    a = ap.parse_args()
    if a.downloads_at_once < 1:
        ap.error("--downloads-at-once must be at least 1")
    prep_tools.EVENTS, prep_tools.DOWNLOAD, prep_tools.DOWNLOADS_AT_ONCE = a.events, not a.status, a.downloads_at_once
    changes = json.loads(a.settings)
    if changes and not a.status:
        raise SystemExit("--with only goes with --status: the stages use the settings in the files")
    C = load_config(Path(a.config).resolve(), **changes)
    prep_tools.VERBOSE = C["VERBOSE"]
    names = [s.name for s in STAGES]

    def stages(text):
        return [s.strip() for s in text.split(",")]
    only = stages(a.only) if a.only else names
    of = stages(a.overwrite_edits_of) if a.overwrite_edits_of else []
    C["OVERWRITE_EDITS"] = names if a.overwrite_edits else of
    bad = [s for s in [*only, *of] if s not in names]
    if bad:
        raise SystemExit(f"unknown stage(s): {', '.join(bad)} (stages: {', '.join(names)})")
    if a.status:
        status = stage_status(C)
        event(event="status", stages=status)
        if not a.events:
            for s, r in zip(STAGES, status):
                info(f"{s.label}: {r['text']}")
        return
    os.makedirs(C["INTERIM_FOLDER"], exist_ok=True)
    t0 = time.time()
    if not a.events:                   # the app runs every stage by itself: it would say this nine times
        info(f"prep_inputs.py: {Path(a.config).name} -> {C['INTERIM_FOLDER']}")

    def tell_map():
        w, h = (v * 1000.0 / C["SCALE"] for v in map_extent_m(C["BORDER_PATH"], C["CRS"]))
        info(f"Map: {crs_label(C['CRS'])}, scale 1 : {C['SCALE']:,.0f} from {C['SCALE_FROM']}; outermost border {w:,.0f} x {h:,.0f} mm")
    if C["STEP"] != 1 and (not a.events or "dem" in only):
        warn(f"STEP = {C['STEP']} in {os.path.basename(C['BUILD_CONFIG'])}: this DEM is already at the mesh cell size, so set STEP = 1 "
             f"(otherwise the tiler averages it down another {C['STEP']}x)")
    for s in STAGES:                 # always in pipeline order; a changed upstream output makes the later stage rerun
        if s.name in only:
            event(event="stage", stage=s.name)
            if C["PRINT_PROBLEM"] and s.name != "print":
                raise SystemExit(f"{s.label}: waiting for Print and printer ({C['PRINT_PROBLEM']})")
            s.run(C, a.force)
        if s.name == "outer_border":                      # the border is there now: so is the scale
            set_scale(C)
            if C["SCALE"] and (not a.events or "outer_border" in only):
                tell_map()
    info(f"Done in {_fmt_dur(time.time() - t0)}.")


if __name__ == "__main__":
    main()
