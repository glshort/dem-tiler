"""A tiny made-up map (one island, 2 x 2 tiles, 80 mm print) with raw inputs for the prep stages and masks for the tiler.

    python tests/synthetic.py some_folder [full|veg|stl]       # write the project there, to look at it or run it by hand
"""
import json
import sys
import zipfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import transform, transform_bounds
from shapely.geometry import Point, box

try:
    import tomllib
except ModuleNotFoundError:        # Python < 3.11
    import tomli as tomllib

EXAMPLES = Path(__file__).resolve().parent / "projects"                       # settings and lists of real projects, without their data
ROOT = Path(__file__).resolve().parent.parent
CRS = 3338
NODATA = -9999.0
W_M, H_M = 40_000.0, 30_000.0      # outermost border, metres
CENTRE = (W_M / 2, H_M / 2)

BOWTIES = {"BOWTIE_WIDTH_MM": 8.0, "BOWTIE_WAIST_MM": 6.0, "BOWTIE_LENGTH_MM": 8.0, "BOWTIE_WALL_MM": 3.0}

# config changes (section -> keys) on top of the basic project
VARIANTS = {
    "basic": {},
    # every optional feature the basic project leaves off
    "full": {
        "paths": {"UNMAPPED_PATH": "interim/unmapped_mask.gpkg", "MOUNT_POINTS_PATH": "mount_points.gpkg", "BOWTIES_PATH": "interim/bowties.gpkg"},
        "bambu": {"BAMBU_TEMPLATE_3MF": "template.3mf"},
        "marks": {"MARK_ID_ENABLED": True, "MARK_ARROW_ENABLED": True, "ID_TEXT_HEIGHT_MM": 6.0, "ARROW_LENGTH_MM": 8.0, "ARROW_WIDTH_MM": 5.0},
        "top_edge": {"BULLNOSE_ENABLED": True},
        "surface_water": {"SURFACE_WATER_MIN_WIDTH_MM": 0.4},
        "mounting_templates": {"TEMPLATES_BAMBU_TEMPLATE_3MF": "template.3mf"},
        "logging": {"VERBOSE": True},
    },
    # vegetation, glaciers and water made by the prep stages instead of ready-made masks
    "veg": {"paths": {"ALL_VEG_PATH": "interim/all_veg_mask.gpkg", "FOREST_PATH": "interim/forest_mask.gpkg",
                      "SURFACE_ICE_PATH": "interim/ice_mask.gpkg", "SURFACE_WATER_PATH": "interim/water_mask.gpkg"}},
    "stl": {"colours": {"OUTPUT_FORMAT": "stl"}, "marks": {"MARK_ID_ENABLED": True, "MARK_ARROW_ENABLED": True}},
}


def _save(path, geoms, **cols):
    gpd.GeoDataFrame(cols, geometry=geoms, crs=CRS).to_file(path, driver="GPKG")


def _write_toml(path, tables):
    """Enough TOML for our configs: JSON scalars and flat lists are valid TOML values."""
    lines = []
    for section, table in tables.items():
        lines.append(f"[{section}]")
        lines += [f"{k} = {json.dumps(v)}" for k, v in table.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_studio_template(path):
    """The few settings the tiler reads from a Bambu Studio project (made up, not a usable printer profile)."""
    settings = {"printable_area": ["0x0", "350x0", "350x320", "0x320"], "enable_prime_tower": "1", "prime_tower_width": "35",
                "prime_tower_brim_width": "3", "min_layer_height": ["0.08", "0.08"], "max_layer_height": ["0.28", "0.28"],
                "filament_colour": ["#1F5FBF"] * 6, "wipe_tower_x": ["15"], "wipe_tower_y": ["220"]}
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("3D/3dmodel.model", '<model><metadata name="Application">BambuStudio-02.00.00.00</metadata></model>')
        z.writestr("Metadata/project_settings.config", json.dumps(settings))
        z.writestr("Metadata/model_settings.config",
                   '<config><plate><metadata key="filament_maps" value="1 2 1 2 1 2"/></plate></config>')


def neighbour():
    """Land that overlaps the island's east side, leaves a closed gap (3 x 0.4 km) along that overlap and an inlet open to the sea."""
    cx, cy = CENTRE
    mainland = box(cx + 9_000, 0, W_M, H_M / 2 + 4_000)
    gap = box(cx + 10_800, cy - 1_500, cx + 11_200, cy + 1_500)
    inlet = box(cx + 9_000, 2_000, cx + 12_000, 2_400)
    return [mainland.difference(gap).difference(inlet), box(2_000, 2_000, 2_500, 2_500), box(1_000, H_M - 4_000, 4_000, H_M - 1_000)]


def land_cover(path):
    """Land cover raster (30 m, another projection): 2 = scrub, 1 = forest, 9 = bare, 0 = no data. In map metres from the island's centre:
    scrub in a disc of 13 km (past the coast) with a small hole, a big hole and a narrow gap; forest inside it, plus a speck."""
    crs, res = "EPSG:32604", 30.0      # UTM zone 4, so the stage has to reproject
    x0, y0, x1, y1 = transform_bounds(CRS, crs, -5_000, -5_000, W_M + 5_000, H_M + 5_000)
    nx, ny = int((x1 - x0) / res), int((y1 - y0) / res)
    tr = from_origin(x0, y1, res, res)
    X, Y = np.meshgrid(x0 + (np.arange(nx) + 0.5) * res, y1 - (np.arange(ny) + 0.5) * res)
    X, Y = (np.reshape(v, X.shape) for v in transform(crs, CRS, X.ravel(), Y.ravel()))
    dx, dy = X - CENTRE[0], Y - CENTRE[1]
    a = np.full(X.shape, 9, dtype="uint8")
    a[np.hypot(dx, dy) < 13_000] = 2
    a[np.hypot(dx - 5_000, dy) < 700] = 9               # hole, 1.5 km2
    a[np.hypot(dx, dy - 5_000) < 2_000] = 9             # hole, 12.6 km2
    a[(np.abs(dx - 8_000) < 150) & (np.abs(dy) < 3_000)] = 9       # gap 300 m wide
    a[np.hypot(dx + 4_000, dy) < 2_500] = 1
    a[np.hypot(dx, dy + 6_000) < 150] = 1               # speck, 0.07 km2
    with rasterio.open(path, "w", driver="GTiff", dtype="uint8", count=1, width=nx, height=ny, crs=crs, transform=tr, nodata=0) as dst:
        dst.write(a, 1)


def make_project(folder, n_workers=1, variant="basic", overrides=None, fine_paint=False):
    """Write sources, masks, project.toml and prep.toml into `folder`; returns (build config, prep config).
    overrides: {section: {key: value}} on top of the variant. fine_paint: colour borders as fine as in a real project, which takes most of
    the time of a build (3 to 4 times as long); without it 0.2 mm."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    cx, cy = CENTRE

    island = Point(cx, cy).buffer(11_000.0)
    _save(folder / "land_source.gpkg", [island])
    _save(folder / "outer_border.gpkg", [box(0, 0, W_M, H_M)])
    over = 2_500.0                  # tiles reach past the outermost border, so a bullnose has room to grow
    xs, ys = (-over, W_M / 2, W_M + over), (-over, H_M / 2, H_M + over)
    _save(folder / "tiles.gpkg", [box(xs[i], ys[j], xs[i + 1], ys[j + 1]) for j in (0, 1) for i in (0, 1)], tile_id=[1, 2, 3, 4])
    _save(folder / "all_veg.gpkg", [Point(cx, cy).buffer(8_000.0)])
    _save(folder / "forest.gpkg", [Point(cx - 4_000, cy).buffer(2_500.0)])
    _save(folder / "water.gpkg", [Point(cx + 4_000, cy + 3_000).buffer(1_200.0)])
    _save(folder / "ice.gpkg", [Point(cx, cy).buffer(2_000.0)])
    # neighbouring land: mainland that overlaps the island, an islet to drop, and a feature to filter out
    _save(folder / "neighbour.gpkg", neighbour(), name=["neighbour", "neighbour", "other"])
    _save(folder / "mount_points.gpkg", [Point(6_000, 6_000), Point(W_M - 6_000, H_M - 6_000)])
    _write_studio_template(folder / "template.3mf")

    # raw DEM: a cone with ripples, plus a no-data hole inside the island for the fill stage
    res, pad = 100.0, 25_000.0
    nx, ny = int((W_M + 2 * pad) / res), int((H_M + 2 * pad) / res)
    x = -pad + (np.arange(nx) + 0.5) * res
    y = H_M + pad - (np.arange(ny) + 0.5) * res
    X, Y = np.meshgrid(x, y)
    r = np.hypot(X - cx, Y - cy)
    z = np.maximum(0.0, 1800.0 * (1.0 - r / 11_500.0) + 60.0 * np.sin(X / 900.0) * np.cos(Y / 700.0)).astype("float32")
    z[np.hypot(X - (cx - 5_000), Y - (cy - 4_000)) < 800.0] = NODATA
    with rasterio.open(folder / "dem_source.tif", "w", driver="GTiff", dtype="float32", count=1, width=nx, height=ny,
                       crs=f"EPSG:{CRS}", transform=from_origin(-pad, H_M + pad, res, res), nodata=NODATA) as dst:
        dst.write(z, 1)

    # tiler config = configs/defaults.toml with its project-specific fields filled in
    with open(ROOT / "configs" / "defaults.toml", "rb") as fh:
        cfg = tomllib.load(fh)
    cfg["paths"].update(
        DEM_PATH="interim/dem.tif", LAND_MASK_PATH="interim/land_mask.gpkg", BORDER_PATH="outer_border.gpkg",
        OVERHANG_PATH="outer_border.gpkg", GRID_PATH="tiles.gpkg", OUTPUT_FOLDER="tiles", ALL_VEG_PATH="all_veg.gpkg",
        FOREST_PATH="forest.gpkg", SURFACE_WATER_PATH="water.gpkg", SURFACE_ICE_PATH="ice.gpkg")
    cfg["print"].update(CRS=CRS, PRINT_SIZE_MM=80.0)
    cfg["performance"]["N_WORKERS"] = n_workers
    cfg["plate_fitting"]["BAMBU_TEMPLATE_3MF"] = cfg["mounting_templates"]["TEMPLATES_BAMBU_TEMPLATE_3MF"] = "none"      # a variant has one of its own
    if not fine_paint:
        cfg["paint"]["PAINT_LEAF_MM"] = 0.2
    for changes in (VARIANTS[variant], overrides or {}):
        for section, values in changes.items():
            owner = {k: s for s, table in cfg.items() for k in table}        # a key keeps the section the defaults have it in
            for k, v in values.items():
                cfg[owner.get(k, section)][k] = v
    build = folder / "project.toml"
    _write_toml(build, cfg)

    prep = folder / "prep.toml"
    tables = {
        "general": {"BUILD_CONFIG": "project.toml", "INTERIM_FOLDER": "interim", "VERBOSE": False},
        "land_mask": {"LAND_SOURCE": "land_source.gpkg", "LAND_MIN_ISLAND_KM2": 0.0, "LAND_FILL_HOLES_KM2": 0.0,
                      "LAND_CLIP_PAD_KM": 20.0},
        "dem": {"DEM_SOURCES": ["dem_source.tif"], "DEM_RESAMPLING": "average",
                "DEM_FILL_MAX_DIST_KM": 5.0, "DEM_FILL_SMOOTHING": 0},
    }
    if variant == "full":
        tables["unmapped"] = {"UNMAPPED_SOURCE": "neighbour.gpkg", "UNMAPPED_WHERE": "name = 'neighbour'", "UNMAPPED_MIN_ISLAND_KM2": 1.0}
        tables["bowties"] = BOWTIES
    if variant == "veg":
        land_cover(folder / "land_cover.tif")
        shared = {"SOURCE": "land_cover.tif", "RES_M": 100.0, "MIN_COVER": 0.5, "MIN_PATCH_KM2": 0.2, "CLOSE_GAPS_M": 200.0,
                  "FILL_HOLES_KM2": 3.0, "SMOOTH_PASSES": 2}
        for section, pre, own in (("all_veg", "ALL_VEG", {"CLASSES": [1, 2], "GROW_M": 0.0}),
                                  ("forest", "FOREST", {"CLASSES": [1], "GROW_M": 100.0, "EDITS": "forest_edits.gpkg"})):
            tables[section] = {f"{pre}_{k}": v for k, v in {**shared, **own}.items()}
        # two glaciers that overlap, one that runs into the sea, one too small
        _save(folder / "glaciers.gpkg", [box(cx - 2_000, cy - 1_000, cx + 500, cy + 1_000), box(cx, cy - 1_000, cx + 2_000, cy + 1_000),
                                         box(cx - 1_000, cy + 9_000, cx + 1_000, cy + 13_000), box(cx, cy - 5_000, cx + 100, cy - 4_900)])
        tables["ice"] = {"ICE_SOURCE": "glaciers.gpkg", "ICE_MIN_AREA_KM2": 0.1, "ICE_EDITS": "ice_edits.gpkg"}
        # a lake with a small and a big island, a river in two pieces (100 m apart) that runs into the sea, a pond, and a bay to filter out
        lake = box(cx + 3_000, cy + 2_000, cx + 7_000, cy + 6_000)
        lake = lake.difference(box(cx + 3_500, cy + 2_500, cx + 4_000, cy + 3_000)).difference(box(cx + 4_500, cy + 3_500, cx + 6_500, cy + 5_500))
        _save(folder / "lakes.gpkg", [lake, box(cx - 9_000, cy - 200, cx - 6_000, cy + 200), box(cx - 13_000, cy - 200, cx - 9_100, cy + 200),
                                      box(cx, cy - 8_000, cx + 300, cy - 7_700), box(cx - 1_000, cy - 4_000, cx + 1_000, cy - 2_000)],
              kind=["Lake", "River", "River", "Lake", "Bay"])
        tables["water"] = {"WATER_SOURCE": "lakes.gpkg", "WATER_WHERE": "kind IN ('Lake', 'River')", "WATER_MIN_SOURCE_KM2": 0.5,
                           "WATER_CLOSE_GAPS_M": 100.0, "WATER_MIN_AREA_KM2": 1.0, "WATER_FILL_HOLES_KM2": 1.0, "WATER_GROW_M": 50.0,
                           "WATER_EDITS": "water_edits.gpkg"}
    _write_toml(prep, tables)
    return build, prep


def run(module, *args):
    """python -m module args, from the repository; its output (stops the test if it fails)."""
    import subprocess
    r = subprocess.run([sys.executable, "-m", module, *map(str, args)], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


def in_main(module, *args):
    """python -m module args in the checkout of `main` that DEM_TILER_COMPARE names (it still has the prep stages and project files); the test is
    skipped without one. Returns the finished process."""
    import os
    import subprocess
    import pytest
    main = os.environ.get("DEM_TILER_COMPARE")
    if not main:
        pytest.skip("DEM_TILER_COMPARE is not set: no checkout of main to compare with")
    return subprocess.run([sys.executable, "-m", module, *map(str, args)], cwd=main, capture_output=True, text=True, encoding="utf-8", errors="replace")


def tiler_config(path, **instead):
    """The tiler's Config of a project.toml as make_project writes it (a graph's comes from its Build Tiles node: nodes/tiles.py)."""
    from tiler.core.config import make_config, read_toml
    path = Path(path).resolve()
    v = read_toml(path)
    v.update(instead)
    return make_config(v, path)


def prepare(folder, unmapped=False, connectors=False, now=True):
    """The inputs make_project's project.toml takes from interim/, made by a graph: land mask and DEM, inside the box of outer_border.gpkg;
    unmapped land (variant full) and connectors on its tile cells if asked for. Returns the graph. now=False: saved, not run."""
    from tiler.core.graph import Graph
    folder = Path(folder)
    g = Graph(folder)
    g.add("region", "frame", source="outer_border.gpkg", crs="EPSG:3338")
    g.add("region", "island", source="land_source.gpkg", crs="EPSG:3338")
    g.add("print", size_mm=80.0)
    g.add("border", margin_mm=0.0)
    g.connect("frame", "border", "outline")
    g.connect("print", "border", "print")
    g.add("land_mask", "land")
    g.connect("island", "land", "outline")
    g.add("heights_data", "heights", files=["dem_source.tif"])
    g.connect("land", "heights", "extents")
    g.add("dem", fill_max_dist_km=5.0, fill_smoothing=0)
    g.connect("heights", "dem", "data")
    g.connect("land", "dem", "extents")
    made = {"land": ("land_mask.gpkg", "land_mask.gpkg"), "dem": ("dem.tif", "dem.tif")}
    if unmapped:
        g.add("unmapped_land", "beyond", source="neighbour.gpkg", where="name = 'neighbour'", min_island_km2=1.0)
        g.connect("land", "beyond", "mapped_land")
        g.connect("beyond", "dem", "extents")
        made["beyond"] = ("unmapped_land.gpkg", "unmapped_mask.gpkg")
    if connectors:
        g.add("file", "grid", kind="grid", path="tiles.gpkg")
        g.add("connectors", "keys", **{k.removeprefix("BOWTIE_").lower(): v for k, v in BOWTIES.items()})
        g.connect("grid", "keys", "grid")
        made["keys"] = ("connectors.gpkg", "bowties.gpkg")
    g.save()
    if not now:
        return g
    run("tiler.core.graph", folder)
    for node, (name, there) in made.items():
        (folder / "interim" / there).write_bytes((folder / "interim" / node / name).read_bytes())
    return g


def project(folder, **kw):
    """make_project with its inputs prepared; returns the path of its project.toml."""
    build, _ = make_project(folder, **kw)
    prepare(folder, unmapped=kw.get("variant") == "full", connectors=kw.get("variant") == "full")
    return build


if __name__ == "__main__":
    for p in make_project(sys.argv[1], variant=sys.argv[2] if len(sys.argv) > 2 else "basic"):
        print(p)
