"""A tiny made-up map (one island, 2 x 2 tiles, 80 mm print) with raw inputs for the prep stages and masks for the tiler.

    python tests/synthetic.py some_folder [full|stl]       # write the project there, to look at it or run it by hand
"""
import json
import sys
import zipfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point, box

try:
    import tomllib
except ModuleNotFoundError:        # Python < 3.11
    import tomli as tomllib

ROOT = Path(__file__).resolve().parent.parent
CRS = 3338
NODATA = -9999.0
W_M, H_M = 40_000.0, 30_000.0      # ocean border, metres
CENTRE = (W_M / 2, H_M / 2)

# config changes (section -> keys) on top of the basic project
VARIANTS = {
    "basic": {},
    # every optional feature the basic project leaves off
    "full": {
        "paths": {"UNMAPPED_PATH": "interim/unmapped_mask.gpkg", "MOUNT_POINTS_PATH": "mount_points.gpkg"},
        "bambu": {"BAMBU_TEMPLATE_3MF": "template.3mf"},
        "dovetail": {"DOVETAIL_ENABLED": True, "DOVETAIL_WIDTH_MM": 8.0, "DOVETAIL_WAIST_MM": 6.0, "DOVETAIL_LENGTH_MM": 8.0},
        "marks": {"MARKS_ENABLED": True, "ID_TEXT_HEIGHT_MM": 6.0, "ARROW_LENGTH_MM": 8.0, "ARROW_WIDTH_MM": 5.0},
        "top_edge": {"BULLNOSE_ENABLED": True},
        "surface_water": {"SURFACE_WATER_MIN_WIDTH_MM": 0.4},
        "mounting_templates": {"TEMPLATES_3MF": "layout_templates.3mf", "TEMPLATES_BAMBU_TEMPLATE_3MF": "template.3mf"},
        "logging": {"VERBOSE": True},
    },
    "stl": {"colours": {"OUTPUT_FORMAT": "stl"}, "marks": {"MARKS_ENABLED": True}},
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


def make_project(folder, n_workers=1, variant="basic", overrides=None):
    """Write sources, masks, project.toml and prep.toml into `folder`; returns (build config, prep config).
    overrides: {section: {key: value}} on top of the variant."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    cx, cy = CENTRE

    island = Point(cx, cy).buffer(11_000.0)
    _save(folder / "land_source.gpkg", [island])
    _save(folder / "ocean_border.gpkg", [box(0, 0, W_M, H_M)])
    over = 2_500.0                  # tiles reach past the ocean border, so a bullnose has room to grow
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
        DEM_PATH="interim/dem.tif", LAND_MASK_PATH="interim/land_mask.gpkg", OCEAN_PATH="ocean_border.gpkg",
        OVERHANG_PATH="ocean_border.gpkg", GRID_PATH="tiles.gpkg", OUTPUT_FOLDER="tiles", ALL_VEG_PATH="all_veg.gpkg",
        FOREST_PATH="forest.gpkg", SURFACE_WATER_PATH="water.gpkg", SURFACE_ICE_PATH="ice.gpkg")
    cfg["print"].update(CRS=CRS, PRINT_SIZE_MM=80.0)
    cfg["performance"]["N_WORKERS"] = n_workers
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
    _write_toml(prep, tables)
    return build, prep


if __name__ == "__main__":
    for p in make_project(sys.argv[1], variant=sys.argv[2] if len(sys.argv) > 2 else "basic"):
        print(p)
