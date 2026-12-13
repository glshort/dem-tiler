"""A tiny made-up map (one island, 2 x 2 tiles, 80 mm print) with raw inputs for the prep stages and masks for the tiler.

    python tests/synthetic.py some_folder       # write the project there, to look at it or run it by hand
"""
import json
import sys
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


def _save(path, geoms, **cols):
    gpd.GeoDataFrame(cols, geometry=geoms, crs=CRS).to_file(path, driver="GPKG")


def _write_toml(path, tables):
    """Enough TOML for our configs: JSON scalars and flat lists are valid TOML values."""
    lines = []
    for section, table in tables.items():
        lines.append(f"[{section}]")
        lines += [f"{k} = {json.dumps(v)}" for k, v in table.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def make_project(folder, n_workers=1):
    """Write sources, masks, project.toml and prep.toml into `folder`; returns (build config, prep config)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    cx, cy = CENTRE

    island = Point(cx, cy).buffer(11_000.0)
    _save(folder / "land_source.gpkg", [island])
    _save(folder / "ocean_border.gpkg", [box(0, 0, W_M, H_M)])
    cells = [box(x, y, x + W_M / 2, y + H_M / 2) for y in (0, H_M / 2) for x in (0, W_M / 2)]
    _save(folder / "tiles.gpkg", cells, tile_id=[1, 2, 3, 4])
    _save(folder / "all_veg.gpkg", [Point(cx, cy).buffer(8_000.0)])
    _save(folder / "forest.gpkg", [Point(cx - 4_000, cy).buffer(2_500.0)])
    _save(folder / "water.gpkg", [Point(cx + 4_000, cy + 3_000).buffer(1_200.0)])
    _save(folder / "ice.gpkg", [Point(cx, cy).buffer(2_000.0)])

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
    build = folder / "project.toml"
    _write_toml(build, cfg)

    prep = folder / "prep.toml"
    _write_toml(prep, {
        "general": {"BUILD_CONFIG": "project.toml", "INTERIM_FOLDER": "interim", "VERBOSE": False},
        "land_mask": {"LAND_SOURCE": "land_source.gpkg", "LAND_MIN_ISLAND_KM2": 0.0, "LAND_FILL_HOLES_KM2": 0.0,
                      "LAND_CLIP_PAD_KM": 20.0},
        "dem": {"DEM_SOURCES": ["dem_source.tif"], "DEM_RESAMPLING": "average", "DEM_PAD_KM": 20.0,
                "DEM_FILL_MAX_DIST_KM": 5.0, "DEM_FILL_SMOOTHING": 0, "DEM_FILL_MARGIN_KM": 2.0,
                "DEM_FILL_EXTRA_MASKS": []},
    })
    return build, prep


if __name__ == "__main__":
    for p in make_project(sys.argv[1]):
        print(p)
