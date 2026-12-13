"""prep_inputs.py: rebuild the tiler's input layers (land mask, unmapped land, DEM, ...) from the raw source data.

Run from the repository folder:

    python -m tiler.core.prep_inputs                              # projects/alaska/prep.toml, every stage that is out of date
    python -m tiler.core.prep_inputs projects/other/prep.toml        # another config
    python -m tiler.core.prep_inputs --only dem                   # just these stages (comma-separated)
    python -m tiler.core.prep_inputs --force                      # redo the stages even if nothing changed
    python -m tiler.core.prep_inputs --overwrite-edits            # replace results that were edited by hand

Each stage writes its result to INTERIM_FOLDER plus a *_debug.gpkg showing what it changed. A stage is skipped when its inputs,
settings and the outputs of the stages it depends on are unchanged since its last run (recorded in INTERIM_FOLDER/<stage>.sig.json).
A result you edited by hand is used as it is; a stage that would have to overwrite it stops. Better: draw changes in the edits files
(LAND_EDITS, UNMAPPED_EDITS), which are applied on every run.
"""
import argparse
import hashlib
import json
import math
import os
import sys
import time
from pathlib import Path

import numpy as np
import geopandas as gpd
import shapely
from shapely.geometry import Polygon, MultiPolygon, GeometryCollection, box
import rasterio
from rasterio.enums import Resampling
from rasterio.features import rasterize, shapes
from rasterio.fill import fillnodata
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.windows import Window
from rasterio.crs import CRS as RioCRS
try:
    import tomllib
except ModuleNotFoundError:        # Python < 3.11: pip install tomli
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[2]   # repository folder
from tiler.core.common import parse_crs, crs_label, check_print_settings, print_scale, cell_size_m, map_extent_m

_REQUIRED = {
    "general": ("BUILD_CONFIG", "INTERIM_FOLDER"),
    "land_mask": ("LAND_SOURCE", "LAND_MIN_ISLAND_KM2", "LAND_FILL_HOLES_KM2", "LAND_CLIP_PAD_KM"),
    "dem": ("DEM_SOURCES", "DEM_RESAMPLING", "DEM_FILL_MAX_DIST_KM", "DEM_FILL_SMOOTHING"),
}
_OPTIONAL_STAGES = {"unmapped": ("UNMAPPED_SOURCE", "UNMAPPED_MIN_ISLAND_KM2")}      # required only if the section is there
_OPTIONAL = ("VERBOSE", "LAND_SOURCE_LAYER", "LAND_EDITS", "UNMAPPED_SOURCE_LAYER", "UNMAPPED_WHERE", "UNMAPPED_EDITS", "DEM_RES_M")
_PATH_KEYS = ("BUILD_CONFIG", "INTERIM_FOLDER", "LAND_SOURCE", "LAND_EDITS", "UNMAPPED_SOURCE", "UNMAPPED_EDITS")
_PATH_LIST_KEYS = ("DEM_SOURCES",)


# ---------------------------------------------------------------- config
def load_config(path):
    try:
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
    except FileNotFoundError:
        raise SystemExit(f"Config file not found: {path}")
    except tomllib.TOMLDecodeError as e:
        raise SystemExit(f"Config file {path} is not valid TOML: {e}")
    C = {}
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
    missing, unknown = sorted(required - set(C)), sorted(set(C) - required - set(_OPTIONAL) - {k for k, v in C.items() if v is None})
    if missing or unknown:
        raise SystemExit(f"Config file {path}:" + (f" missing keys: {', '.join(missing)}." if missing else "")
                         + (f" unknown keys (typo?): {', '.join(unknown)}." if unknown else ""))
    for k in _OPTIONAL:
        if C.get(k) in (None, ""):
            C[k] = None
    for k in _PATH_KEYS:
        if C[k] is not None:
            C[k] = str((path.parent / C[k]).resolve())
    for k in _PATH_LIST_KEYS:
        if not isinstance(C[k], list):
            raise SystemExit(f"config: {k} must be a list, e.g. {k} = [\"a.tif\"]")
        C[k] = [str((path.parent / p).resolve()) for p in C[k]]
    if not C["DEM_SOURCES"]:
        raise SystemExit("config: DEM_SOURCES needs at least one raster")
    try:
        C["_RESAMPLING"] = Resampling[C["DEM_RESAMPLING"]]
    except KeyError:
        raise SystemExit(f"config: DEM_RESAMPLING {C['DEM_RESAMPLING']!r} is not a rasterio resampling method "
                         f"({', '.join(r.name for r in Resampling)})")
    # shared values from the tiler's config, so they are set in one place only
    bc = Path(C["BUILD_CONFIG"])
    try:
        with open(bc, "rb") as fh:
            b = {k: v for t in tomllib.load(fh).values() if isinstance(t, dict) for k, v in t.items()}
    except FileNotFoundError:
        raise SystemExit(f"BUILD_CONFIG not found: {bc}")
    for k in ("CRS", "OCEAN_PATH", "NODATA", "STEP", "PRINT_SIZE_MM", "PRINT_SIZE_AXIS", "NOZZLE_MM", "CELL_NOZZLE_RATIO"):
        if k not in b:
            raise SystemExit(f"{bc}: needs {k}")
    C["CRS"] = parse_crs(b["CRS"])
    C["CRS_WKT"] = C["CRS"].to_wkt()
    C["RIO_CRS"] = RioCRS.from_wkt(C["CRS_WKT"])
    C["NODATA"], C["STEP"] = float(b["NODATA"]), int(b["STEP"])
    C["OCEAN_PATH"] = str((bc.parent / b["OCEAN_PATH"]).resolve())
    check_print_settings(b["PRINT_SIZE_MM"], b["PRINT_SIZE_AXIS"], b["NOZZLE_MM"], b["CELL_NOZZLE_RATIO"])
    for k in ("PRINT_SIZE_MM", "PRINT_SIZE_AXIS", "NOZZLE_MM", "CELL_NOZZLE_RATIO"):
        C[k] = b[k]
    if b.get("SCALE"):
        C["SCALE"], C["SCALE_FROM"] = float(b["SCALE"]), "fixed SCALE"
    else:
        C["SCALE"] = print_scale(C["OCEAN_PATH"], C["CRS"], C["PRINT_SIZE_MM"], C["PRINT_SIZE_AXIS"])
        C["SCALE_FROM"] = f"PRINT_SIZE_MM = {C['PRINT_SIZE_MM']:g} ({C['PRINT_SIZE_AXIS']})"
    target = cell_size_m(C["SCALE"], C["NOZZLE_MM"], C["CELL_NOZZLE_RATIO"])
    if C["DEM_RES_M"]:
        C["DEM_RES_M"] = float(C["DEM_RES_M"])
        C["RES_FROM"] = f"fixed DEM_RES_M (print size and nozzle would give {target:g} m)"
    else:
        C["DEM_RES_M"] = target
        C["RES_FROM"] = f"{C['CELL_NOZZLE_RATIO']:g} x {C['NOZZLE_MM']:g} mm nozzle"
    C["VERBOSE"] = bool(C["VERBOSE"])
    return C


# ---------------------------------------------------------------- console
VERBOSE = False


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
    """with step("Reading land polygons"): ...  ->  'Reading land polygons ... done (3s)'"""
    def __init__(self, text):
        self.text = text

    def __enter__(self):
        self.t0 = time.time()
        print(f"  {self.text} ...", end="", flush=True)
        return self

    def __exit__(self, exc_type, *_):
        print(f" done ({_fmt_dur(time.time() - self.t0)})" if exc_type is None else " FAILED", flush=True)
        return False


def chunk_progress(i, n, label):
    if sys.stdout.isatty():
        print(f"\r  {label}: {i}/{n}", end="" if i < n else "\n", flush=True)


# ---------------------------------------------------------------- stage bookkeeping
def _file_stamp(p):
    """(path, size, mtime) of a file; a shapefile also counts its sidecar files (.dbf, .prj, ...), a gpkg the changes still in its -wal."""
    p = Path(p)
    files = sorted(p.parent.glob(p.stem + ".*")) if p.suffix.lower() == ".shp" else [p]
    wal = Path(str(p) + "-wal")
    if p.suffix.lower() == ".gpkg" and wal.exists() and wal.stat().st_size:
        files.append(wal)
    out = []
    for f in files:
        if not f.exists():
            raise SystemExit(f"input not found: {f}")
        st = f.stat()
        out.append((str(f), st.st_size, int(st.st_mtime)))
    return out


def stage_signature(name, version, params, inputs):
    blob = json.dumps({"stage": name, "version": version, "params": params,
                       "inputs": [s for p in inputs for s in _file_stamp(p)]}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def content_id(path):
    """Fingerprint of what a file holds. For a gpkg only the shapes of its layers count: opening one in QGIS changes the file itself."""
    h = hashlib.sha256()
    if Path(path).suffix.lower() == ".gpkg":
        for layer in sorted(gpd.list_layers(path).name):
            h.update(layer.encode())
            for wkb in sorted(shapely.to_wkb(g) for g in gpd.read_file(path, layer=layer).geometry if g is not None):
                h.update(wkb)
    else:
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 24), b""):
                h.update(block)
    return h.hexdigest()


def _stage_record(C, name):
    try:
        return json.loads((Path(C["INTERIM_FOLDER"]) / f"{name}.sig.json").read_text())
    except Exception:
        return {}


def stage_is_current(C, name, label, sig, results, others, force):
    """True if the stage can be skipped. Stops instead of letting it overwrite a result that was edited by hand since the stage
    wrote it. results: the files later steps use (protected); others: files that only have to exist."""
    rec = _stage_record(C, name)
    edited = []
    for p in results:
        made = rec.get("results", {}).get(Path(p).name)
        if made and Path(p).exists() and made["stamp"] != [list(s[1:]) for s in _file_stamp(p)] and made["content"] != content_id(p):
            edited.append(Path(p).name)
    current = rec.get("sig") == sig and all(Path(p).exists() for p in [*results, *others])
    if current and not force and not (edited and C["OVERWRITE_EDITS"]):
        info(f"{label}: up to date" + (f" (using your hand-edited {', '.join(edited)})" if edited else ""))
        return True
    if edited and not C["OVERWRITE_EDITS"]:
        key = {"land_mask": "LAND_EDITS", "unmapped": "UNMAPPED_EDITS"}.get(name)
        raise SystemExit(f"{label}: stopped. {', '.join(edited)} in {C['INTERIM_FOLDER']} was edited by hand, and this stage has to run "
                         f"again, which would overwrite it.\n"
                         + (f"  To keep the changes: draw them in the edits file ({key} in the config), which is applied on every run.\n" if key
                            else "  To keep the changes: copy the file somewhere else.\n")
                         + "  To throw them away: run again with --overwrite-edits.")
    return False


def stage_done(C, name, sig, results):
    made = {Path(p).name: {"stamp": [s[1:] for s in _file_stamp(p)], "content": content_id(p)} for p in results}
    (Path(C["INTERIM_FOLDER"]) / f"{name}.sig.json").write_text(json.dumps({"sig": sig, "time": time.ctime(), "results": made}))


# ---------------------------------------------------------------- geometry helpers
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


def read_union(path, crs, layer=None, where=None, touching=None):
    """All polygons of a vector file, reprojected, repaired and dissolved into one geometry.
    where: SQL filter on the attributes; touching: only features that intersect this geometry (in crs)."""
    gdf = gpd.read_file(path, **{k: v for k, v in (("layer", layer), ("where", where)) if v})
    gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty]
    if gdf.crs is None:
        raise SystemExit(f"{path} has no CRS; set one in QGIS (Layer Properties -> Source) and save again")
    gdf = gdf.to_crs(crs)
    if touching is not None:
        gdf = gdf[gdf.intersects(shapely.box(*touching.bounds))]
    return polys_only(shapely.union_all(shapely.make_valid(gdf.geometry.values))), len(gdf)


def write_layers(path, layers, crs):
    """Write {layer name: GeoDataFrame} to one gpkg (replaced as a whole; empty layers are left out)."""
    tmp = str(path) + ".part.gpkg"
    if os.path.exists(tmp):
        os.remove(tmp)
    n = 0
    for name, gdf in layers.items():
        if len(gdf):
            gdf.set_crs(crs, allow_override=True).to_file(tmp, layer=name, driver="GPKG")
            n += 1
    if n == 0:                         # nothing to show: still write a valid (empty) file
        gpd.GeoDataFrame({"note": []}, geometry=[], crs=crs).to_file(tmp, layer="empty", driver="GPKG")
    os.replace(tmp, path)


def parts_gdf(geoms, crs, **cols):
    geoms = [g for g in geoms if g is not None and not g.is_empty]
    area = [g.area / 1e6 for g in geoms]
    return gpd.GeoDataFrame({**{k: v for k, v in cols.items()}, "area_km2": area}, geometry=geoms, crs=crs)


_OCEAN = {}


def ocean_border(C):
    if "g" not in _OCEAN:
        _OCEAN["g"], _ = read_union(C["OCEAN_PATH"], C["CRS"])
    return _OCEAN["g"]


# ---------------------------------------------------------------- hand edits
EDIT_LAYERS = ("add", "remove")


def edits_id(C, key):
    """Fingerprint of the edits file set under `key` (None if not set). A file that doesn't exist yet is created, empty, to draw in."""
    path = C[key]
    if path is None:
        return None
    if not os.path.exists(path):
        for layer in EDIT_LAYERS:
            gpd.GeoDataFrame({"note": np.array([], dtype=str)}, geometry=[], crs=C["CRS"]).to_file(
                path, layer=layer, driver="GPKG", geometry_type="MultiPolygon")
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


# ---------------------------------------------------------------- stage 1: land mask
LAND_VERSION = "land-mask-v2"


def stage_land_mask(C, force):
    out = Path(C["INTERIM_FOLDER"]) / "land_mask.gpkg"
    dbg = Path(C["INTERIM_FOLDER"]) / "land_mask_debug.gpkg"
    params = {k: C[k] for k in ("LAND_SOURCE_LAYER", "LAND_MIN_ISLAND_KM2", "LAND_FILL_HOLES_KM2", "LAND_CLIP_PAD_KM", "CRS_WKT")}
    params["edits"] = edits_id(C, "LAND_EDITS")
    sig = stage_signature("land_mask", LAND_VERSION, params, [C["LAND_SOURCE"], C["OCEAN_PATH"]])
    if stage_is_current(C, "land_mask", "Land mask", sig, [out], [dbg], force):
        return
    info(f"Land mask from {os.path.basename(C['LAND_SOURCE'])}")
    crs = C["CRS"]
    with step("Reading and dissolving the land polygons"):
        land, n_src = read_union(C["LAND_SOURCE"], crs, C["LAND_SOURCE_LAYER"])
    with step("Clipping to the ocean border"):
        aoi = ocean_border(C).buffer(C["LAND_CLIP_PAD_KM"] * 1000.0, join_style=2)
        clipped = [p for p in shapely.get_parts(polys_only(shapely.difference(land, aoi))) if not p.is_empty]
        land = polys_only(shapely.intersection(land, aoi))
    parts = [p for p in shapely.get_parts(land) if not p.is_empty]

    min_island = C["LAND_MIN_ISLAND_KM2"] * 1e6
    kept = [p for p in parts if p.area >= min_island]
    dropped = [p for p in parts if p.area < min_island]

    min_hole = C["LAND_FILL_HOLES_KM2"] * 1e6
    filled = []
    if min_hole > 0:
        new = []
        for p in kept:
            keep_rings = []
            for r in p.interiors:
                h = Polygon(r)
                if h.area >= min_hole:
                    keep_rings.append(r)
                else:
                    filled.append(h)
            new.append(Polygon(p.exterior, keep_rings))
        kept = new

    edited, added, removed = apply_edits(C, "LAND_EDITS", MultiPolygon(kept))
    if not (added.is_empty and removed.is_empty):
        kept = [p for p in shapely.get_parts(edited) if not p.is_empty]

    with step(f"Writing {out.name}"):
        write_layers(out, {"land_mask": parts_gdf(kept, crs)}, crs)
        write_layers(dbg, {"clipped_away": parts_gdf(clipped, crs), "dropped_islands": parts_gdf(dropped, crs),
                           "filled_holes": parts_gdf(filled, crs), "edits_added": parts_gdf(shapely.get_parts(added), crs),
                           "edits_removed": parts_gdf(shapely.get_parts(removed), crs)}, crs)
    total = sum(p.area for p in kept) / 1e6
    info(f"  {n_src:,} source features -> {len(kept):,} polygons, {total:,.0f} km2 of land"
         + (f"; dropped {len(dropped):,} islands < {C['LAND_MIN_ISLAND_KM2']:g} km2" if dropped else "")
         + (f"; filled {len(filled):,} holes < {C['LAND_FILL_HOLES_KM2']:g} km2" if filled else "")
         + edits_note(added, removed))
    if clipped:
        info(f"  left out {len(clipped):,} pieces of land ({sum(p.area for p in clipped) / 1e6:,.0f} km2) more than "
             f"{C['LAND_CLIP_PAD_KM']:g} km outside the ocean border (clipped_away layer in {dbg.name})")
    stage_done(C, "land_mask", sig, [out])


# ---------------------------------------------------------------- stage 2: unmapped land (neighbouring land, e.g. Canada)
UNMAPPED_VERSION = "unmapped-v1"


def unmapped_path(C):
    """The unmapped mask this config builds, or None if it has no [unmapped] section."""
    return Path(C["INTERIM_FOLDER"]) / "unmapped_mask.gpkg" if C["UNMAPPED_SOURCE"] else None


def stage_unmapped(C, force):
    if not C["UNMAPPED_SOURCE"]:
        info("Unmapped land: none (no [unmapped] section)")
        return
    out = unmapped_path(C)
    dbg = out.with_name("unmapped_mask_debug.gpkg")
    land_path = out.with_name("land_mask.gpkg")
    if not land_path.exists():
        raise SystemExit("unmapped stage needs interim/land_mask.gpkg: run the land_mask stage first")
    params = {k: C[k] for k in ("UNMAPPED_SOURCE_LAYER", "UNMAPPED_WHERE", "UNMAPPED_MIN_ISLAND_KM2", "CRS_WKT")}
    params["edits"] = edits_id(C, "UNMAPPED_EDITS")
    sig = stage_signature("unmapped", UNMAPPED_VERSION, params, [C["UNMAPPED_SOURCE"], C["OCEAN_PATH"], str(land_path)])
    if stage_is_current(C, "unmapped", "Unmapped land", sig, [out], [dbg], force):
        return
    info(f"Unmapped land from {os.path.basename(C['UNMAPPED_SOURCE'])}")
    crs, border = C["CRS"], ocean_border(C)
    with step("Reading and dissolving the neighbouring land"):
        near, n_src = read_union(C["UNMAPPED_SOURCE"], crs, C["UNMAPPED_SOURCE_LAYER"], C["UNMAPPED_WHERE"], touching=border)
        near = polys_only(near.intersection(border))
    if near.is_empty:
        warn("no neighbouring land inside the ocean border: check UNMAPPED_SOURCE and UNMAPPED_WHERE")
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
        edited, added, removed = apply_edits(C, "UNMAPPED_EDITS", near)
        if not (added.is_empty and removed.is_empty):     # the land mask and the ocean border still win over anything drawn
            edited = polys_only(edited.intersection(border).difference(land))
            added, removed, near = polys_only(edited.difference(near)), polys_only(near.difference(edited)), edited
    final = [p for p in shapely.get_parts(near) if not p.is_empty]
    with step(f"Writing {out.name}"):
        write_layers(out, {"unmapped_mask": parts_gdf(final, crs)}, crs)
        write_layers(dbg, {"filled_gaps": parts_gdf(gaps, crs), "overlap_removed": parts_gdf(shapely.get_parts(overlap), crs),
                           "dropped_islands": parts_gdf(dropped, crs), "edits_added": parts_gdf(shapely.get_parts(added), crs),
                           "edits_removed": parts_gdf(shapely.get_parts(removed), crs)}, crs)

    def km2(geoms):
        return sum(p.area for p in geoms) / 1e6
    info(f"  {n_src:,} source features -> {len(final):,} polygons, {km2(final):,.0f} km2; removed {overlap.area / 1e6:,.1f} km2 of overlap "
         f"with the land mask, filled {len(gaps):,} gaps along the shared border ({km2(gaps):,.1f} km2)"
         + (f", dropped {len(dropped):,} islands < {C['UNMAPPED_MIN_ISLAND_KM2']:g} km2 ({km2(dropped):,.1f} km2)" if dropped else "")
         + edits_note(added, removed))
    stage_done(C, "unmapped", sig, [out])


# ---------------------------------------------------------------- stage 3: DEM
DEM_VERSION = "dem-v4"
CHUNK = 2048                       # cells per side of a processing window


def dem_grid(C):
    """(transform, width, height) of the output grid: cell edges on multiples of DEM_RES_M, covering the ocean border."""
    res = float(C["DEM_RES_M"])
    x0, y0, x1, y1 = ocean_border(C).bounds
    x0, y0 = math.floor(x0 / res) * res, math.floor(y0 / res) * res
    x1, y1 = math.ceil(x1 / res) * res, math.ceil(y1 / res) * res
    return from_origin(x0, y1, res, res), int(round((x1 - x0) / res)), int(round((y1 - y0) / res))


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


def stage_dem(C, force):
    folder = Path(C["INTERIM_FOLDER"])
    mosaic_path, out, dbg = folder / "dem_mosaic.tif", folder / "dem.tif", folder / "dem_debug.gpkg"
    land_path = folder / "land_mask.gpkg"
    if not land_path.exists():
        raise SystemExit("DEM stage needs interim/land_mask.gpkg: run the land_mask stage first")
    masks = [str(p) for p in (land_path, unmapped_path(C)) if p]       # together: what counts as land
    if not os.path.exists(masks[-1]):
        raise SystemExit("DEM stage needs interim/unmapped_mask.gpkg: run the unmapped stage first")
    params = {k: C[k] for k in ("DEM_RES_M", "DEM_RESAMPLING", "DEM_FILL_MAX_DIST_KM", "DEM_FILL_SMOOTHING", "CRS_WKT", "NODATA")}
    params["order"] = C["DEM_SOURCES"]                    # the priority order matters, not only the files
    sig = stage_signature("dem", DEM_VERSION, params,
                          C["DEM_SOURCES"] + masks + [C["OCEAN_PATH"]])
    if stage_is_current(C, "dem", "DEM", sig, [out], [mosaic_path, dbg], force):
        return
    crs, nd = C["CRS"], np.float32(C["NODATA"])
    rcrs = C["RIO_CRS"]
    transform, W, H = dem_grid(C)
    res = float(C["DEM_RES_M"])
    info(f"DEM: {W:,} x {H:,} cells at {res:g} m ({res * 1000.0 / C['SCALE']:.3f} mm on the print, {C['RES_FROM']}) "
         f"from {len(C['DEM_SOURCES'])} source(s)")

    # ---- 1) mosaic: every source warped onto the grid; the first source with data wins per cell
    windows = list(_windows(W, H))
    srcs, vrts, counts = [], [], []
    try:
        for p in C["DEM_SOURCES"]:
            s = rasterio.open(p)
            if s.crs is None:
                raise SystemExit(f"{p} has no CRS")
            srcs.append(s)
            if s.crs.is_projected and s.crs.linear_units in ("metre", "meter") and max(s.res) > res * 1.05:
                warn(f"{os.path.basename(p)} has {max(s.res):g} m cells, coarser than the {res:g} m output: the print will be "
                     f"no sharper than the source there")
            vrts.append(WarpedVRT(s, crs=rcrs, transform=transform, width=W, height=H,
                                  resampling=C["_RESAMPLING"], src_nodata=s.nodata if s.nodata is not None else nd,
                                  nodata=nd, dtype="float32",
                                  tolerance=0.001))  # cells; GDAL's default (0.125) moves the terrain by metres, differently per window
            counts.append(0)
            detail(f"    {os.path.basename(p)}: EPSG {s.crs.to_epsg()}, {s.res[0]:g} m cells, nodata {s.nodata}")
        tmp = str(mosaic_path) + ".part.tif"
        with rasterio.open(tmp, "w", **_profile(transform, W, H, float(nd), rcrs)) as dst:
            for i, win in enumerate(windows, 1):
                z = np.full((win.height, win.width), nd, dtype=np.float32)
                for k, v in enumerate(vrts):
                    hole = (z == nd)
                    if not hole.any():
                        break
                    a = v.read(1, window=win).astype(np.float32)
                    take = hole & (a != nd) & np.isfinite(a)
                    z[take] = a[take]
                    counts[k] += int(take.sum())
                dst.write(z, 1, window=win)
                chunk_progress(i, len(windows), "Mosaicking")
        os.replace(tmp, mosaic_path)
    finally:
        for v in vrts:
            v.close()
        for s in srcs:
            s.close()
    for p, n in zip(C["DEM_SOURCES"], counts):
        info(f"  {os.path.basename(p)}: {n:,} cells ({n * res * res / 1e6:,.0f} km2)")

    # ---- 2) clip to the ocean border, set everything that is not land to 0 m, then fill the holes that are left (all on land)
    def cells_in(geoms):
        """Cells with their centre inside, like the tiler. The same rule for the border and the masks: where land runs up to the
        border, a looser border would leave a rim of 0 m cells that drags the filled terrain down."""
        shps = [(g, 1) for g in geoms if not g.is_empty]
        if not shps:
            return np.zeros((H, W), dtype=bool)
        return rasterize(shps, out_shape=(H, W), transform=transform, fill=0, dtype="uint8").astype(bool)

    with step("Rasterizing the ocean border and the land masks"):
        border = cells_in(shapely.get_parts(ocean_border(C)))
        land = cells_in([g for p in masks for g in shapely.get_parts(gpd.read_file(p).to_crs(crs).geometry.values)])
    dist_px = max(1, int(math.ceil(C["DEM_FILL_MAX_DIST_KM"] * 1000.0 / res)))
    halo = dist_px + int(C["DEM_FILL_SMOOTHING"]) + 2     # a filled cell only depends on cells this close: chunks match at their seams
    filled_all = np.zeros((H, W), dtype=bool)
    empty_all = np.zeros((H, W), dtype=bool)
    tmp = str(out) + ".part.tif"
    with rasterio.open(mosaic_path) as src, rasterio.open(tmp, "w", **_profile(transform, W, H, float(nd), rcrs)) as dst:
        for i, win in enumerate(windows, 1):
            r0, c0 = max(0, win.row_off - halo), max(0, win.col_off - halo)
            r1, c1 = min(H, win.row_off + win.height + halo), min(W, win.col_off + win.width + halo)
            big = src.read(1, window=Window(c0, r0, c1 - c0, r1 - r0))
            in_border, on_land = border[r0:r1, c0:c1], land[r0:r1, c0:c1]
            big[~in_border] = nd
            big[in_border & ~on_land] = 0.0
            ir, ic = win.row_off - r0, win.col_off - c0
            inner = (slice(ir, ir + win.height), slice(ic, ic + win.width))
            whole = (slice(win.row_off, win.row_off + win.height), slice(win.col_off, win.col_off + win.width))
            z = big[inner].copy()
            hole = (z == nd) & in_border[inner]
            if hole.any():
                valid = big != nd
                if valid.any():
                    f = fillnodata(big.copy(), mask=valid.astype(np.uint8), max_search_distance=dist_px,
                                   smoothing_iterations=int(C["DEM_FILL_SMOOTHING"]))[inner]
                    got = hole & (f != nd)
                    z[got] = f[got]
                    filled_all[whole] = got
                empty_all[whole] = (z == nd) & in_border[inner]
            dst.write(z, 1, window=win)
            chunk_progress(i, len(windows), "Clipping and filling")
    os.replace(tmp, out)
    n_f, n_e = int(filled_all.sum()), int(empty_all.sum())
    info(f"  filled {n_f:,} empty cells ({n_f * res * res / 1e6:,.0f} km2) on land")

    with step(f"Writing {dbg.name}"):
        write_layers(dbg, {"filled": _mask_to_gdf(filled_all, transform, crs),
                           "still_empty": _mask_to_gdf(empty_all, transform, crs)}, crs)
    if n_e:
        warn(f"{n_e:,} cells ({n_e * res * res / 1e6:,.0f} km2) of land are still empty: farther than "
             f"DEM_FILL_MAX_DIST_KM from any data (see the still_empty layer in {dbg.name}); add a source that covers them "
             f"or raise DEM_FILL_MAX_DIST_KM")
    stage_done(C, "dem", sig, [out])


# ---------------------------------------------------------------- main
STAGES = [("land_mask", stage_land_mask), ("unmapped", stage_unmapped), ("dem", stage_dem)]


def main():
    global VERBOSE
    ap = argparse.ArgumentParser(description="Rebuild the tiler's input layers from the raw source data.")
    ap.add_argument("config", nargs="?", default=str(ROOT / "projects" / "alaska" / "prep.toml"))
    ap.add_argument("--only", help="comma-separated stages to run: " + ", ".join(n for n, _ in STAGES))
    ap.add_argument("--force", action="store_true", help="redo the stages even if nothing changed")
    ap.add_argument("--overwrite-edits", action="store_true", help="replace results that were edited by hand (normally a stage stops)")
    a = ap.parse_args()
    C = load_config(Path(a.config).resolve())
    VERBOSE = C["VERBOSE"]
    C["OVERWRITE_EDITS"] = a.overwrite_edits
    names = [n for n, _ in STAGES]
    only = [s.strip() for s in a.only.split(",")] if a.only else names
    bad = [s for s in only if s not in names]
    if bad:
        raise SystemExit(f"unknown stage(s): {', '.join(bad)} (stages: {', '.join(names)})")
    os.makedirs(C["INTERIM_FOLDER"], exist_ok=True)
    t0 = time.time()
    info(f"prep_inputs.py: {Path(a.config).name} -> {C['INTERIM_FOLDER']}")
    w, h = (v * 1000.0 / C["SCALE"] for v in map_extent_m(C["OCEAN_PATH"], C["CRS"]))
    info(f"Map: {crs_label(C['CRS'])}, scale 1 : {C['SCALE']:,.0f} from {C['SCALE_FROM']}; ocean border {w:,.0f} x {h:,.0f} mm")
    if C["STEP"] != 1:
        warn(f"STEP = {C['STEP']} in {os.path.basename(C['BUILD_CONFIG'])}: this DEM is already at the mesh cell size, so set STEP = 1 "
             f"(otherwise the tiler averages it down another {C['STEP']}x)")
    for name, fn in STAGES:          # always in pipeline order; a changed upstream output makes the later stage rerun
        if name in only:
            fn(C, a.force)
    info(f"Done in {_fmt_dur(time.time() - t0)}.")


if __name__ == "__main__":
    main()
