"""Land and glaciers from rasters (as GIMP hands out Greenland's ocean and ice masks) instead of polygons."""
import geopandas as gpd
import numpy as np
import pytest
import rasterio
import shapely
from rasterio.transform import from_origin
from rasterio.warp import transform, transform_bounds
from shapely.geometry import Point

from synthetic import CENTRE, CRS, H_M, W_M, make_project
from test_pipeline import run
from test_sources import cut_into_tiles, set_line

MASK_CRS = "EPSG:3413"             # another projection than the map's, like GIMP's polar stereographic one


def write_mask(path, inside, res=30.0, inside_value=1, outside_value=0):
    """A byte raster in MASK_CRS: inside_value where the cell centre lies in `inside` (map CRS), else outside_value."""
    x0, y0, x1, y1 = transform_bounds(CRS, MASK_CRS, -5_000, -5_000, W_M + 5_000, H_M + 5_000)
    nx, ny = int((x1 - x0) / res), int((y1 - y0) / res)
    X, Y = np.meshgrid(x0 + (np.arange(nx) + 0.5) * res, y1 - (np.arange(ny) + 0.5) * res)
    mx, my = transform(MASK_CRS, CRS, X.ravel(), Y.ravel())
    a = np.where(shapely.contains_xy(inside, np.array(mx), np.array(my)).reshape(X.shape), inside_value, outside_value).astype("uint8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(path, "w", driver="GTiff", dtype="uint8", count=1, width=nx, height=ny, crs=MASK_CRS, transform=from_origin(x0, y1, res, res)) as dst:
        dst.write(a, 1)


def masks(folder):
    return {n: gpd.read_file(folder / "interim" / f"{n}_mask.gpkg").union_all() for n in ("land", "ice")}


def test_land_and_ice_from_rasters(tmp_path):
    """An ocean mask (land = 0) and an ice mask cut into tiles give the same land mask and glaciers as the polygons they were drawn from,
    to within the cells they are traced on (half the DEM's)."""
    _, prep = make_project(tmp_path, variant="veg")
    run("tiler.core.prep_inputs", prep)
    before = masks(tmp_path)
    island = gpd.read_file(tmp_path / "land_source.gpkg").union_all()
    write_mask(tmp_path / "gimp" / "ocean.tif", island, inside_value=0, outside_value=1)
    write_mask(tmp_path / "ice_whole.tif", gpd.read_file(tmp_path / "glaciers.gpkg").union_all())
    cut_into_tiles(tmp_path / "ice_whole.tif", tmp_path / "gimp" / "ice", 500)
    (tmp_path / "ice_whole.tif").unlink()
    set_line(prep, "LAND_SOURCE", '"gimp/ocean.tif"\nLAND_SOURCE_VALUES = [0]')
    set_line(prep, "ICE_SOURCE", '"gimp/ice"\nICE_SOURCE_VALUES = [1]')
    out = run("tiler.core.prep_inputs", prep)
    after = masks(tmp_path)
    assert after["land"].symmetric_difference(before["land"]).area < 0.01 * before["land"].area, out
    assert after["ice"].symmetric_difference(before["ice"]).area < 0.05 * before["ice"].area, out
    assert len(shapely.get_parts(after["ice"])) == len(shapely.get_parts(before["ice"]))         # the glacier too small to keep is left out here too
    status = run("tiler.core.prep_inputs", prep, "--status")
    assert "Land mask: up to date" in status and "Glaciers: up to date" in status, status


def test_raster_needs_its_values(tmp_path):
    _, prep = make_project(tmp_path)
    write_mask(tmp_path / "ocean.tif", Point(*CENTRE).buffer(11_000), inside_value=0, outside_value=1)
    set_line(prep, "LAND_SOURCE", '"ocean.tif"')
    assert "set LAND_SOURCE_VALUES to the cell values that count" in run("tiler.core.prep_inputs", prep, "--status")
    set_line(prep, "LAND_SOURCE", '"ocean.tif"\nLAND_SOURCE_VALUES = [0]\nLAND_WHERE = "x = 1"')
    assert "LAND_WHERE filters attributes, and LAND_SOURCE is a raster" in run("tiler.core.prep_inputs", prep, "--status")


@pytest.mark.parametrize("margin", [0, 8])
def test_border_around_a_raster(tmp_path, margin):
    """The outermost border from a raster: the land's own outline (margin 0), or a smooth line off its coast."""
    make_project(tmp_path, overrides={"paths": {"BORDER_PATH": "interim/outer_border.gpkg", "OVERHANG_PATH": "interim/outer_border.gpkg"}})
    prep = tmp_path / "prep.toml"
    island = Point(*CENTRE).buffer(11_000)
    write_mask(tmp_path / "ocean.tif", island, inside_value=0, outside_value=1)
    set_line(prep, "LAND_SOURCE", '"ocean.tif"\nLAND_SOURCE_VALUES = [0]')
    prep.write_text(prep.read_text(encoding="utf-8") + f"\n[outer_border]\nBORDER_MARGIN_MM = {margin}\nBORDER_CLOSE_GAPS_MM = 5.0\nBORDER_SMOOTH_MM = 1.0\n"
                    "BORDER_SMOOTH_PASSES = 2\nBORDER_STRAIGHT_MIN_MM = 60.0\nBORDER_MIN_PART_PERCENT = 5.0\n", encoding="utf-8")
    out = run("tiler.core.prep_inputs", prep)
    border = gpd.read_file(tmp_path / "interim" / "outer_border.gpkg").union_all()
    if margin:
        assert border.contains(island.buffer(-200)) and border.area > 1.5 * island.area, out
    else:
        assert border.symmetric_difference(island).area < 0.01 * island.area, out
    assert "Outermost border: up to date" in run("tiler.core.prep_inputs", prep, "--status")


def test_cell_size_picked_from_the_scale(tmp_path):
    """A source in several cell sizes ({cell} in its path): the border's first look takes the coarsest, the land mask the coarsest that is at
    most half the DEM's cell (46 m here: 40), never the finest it doesn't need (not even there)."""
    make_project(tmp_path, overrides={"paths": {"BORDER_PATH": "interim/outer_border.gpkg", "OVERHANG_PATH": "interim/outer_border.gpkg"}})
    prep = tmp_path / "prep.toml"
    island = Point(*CENTRE).buffer(11_000)
    for res in (200, 40):
        write_mask(tmp_path / "ocean" / f"{res}m" / "ocean.tif", island, res=res, inside_value=0, outside_value=1)
    set_line(prep, "LAND_SOURCE", '"ocean/{cell}m/ocean.tif"\nLAND_SOURCE_VALUES = [0]\nLAND_SOURCE_CELLS = [200, 40, 20]')
    prep.write_text(prep.read_text(encoding="utf-8") + "\n[outer_border]\nBORDER_MARGIN_MM = 8\nBORDER_CLOSE_GAPS_MM = 5.0\nBORDER_SMOOTH_MM = 1.0\n"
                    "BORDER_SMOOTH_PASSES = 2\nBORDER_STRAIGHT_MIN_MM = 60.0\nBORDER_MIN_PART_PERCENT = 5.0\n", encoding="utf-8")
    out = run("tiler.core.prep_inputs", prep)
    land = gpd.read_file(tmp_path / "interim" / "land_mask.gpkg").union_all()
    assert land.symmetric_difference(island).area < 0.01 * island.area, out
    assert "Land mask: up to date" in run("tiler.core.prep_inputs", prep, "--status")
    from tiler.core.prep_inputs import at_cell
    C = {"X_CELLS": [90, 15, 30], "DEM_RES_M": 100.0}
    assert [at_cell(C, "X", "a/{cell}m", w) for w in (None, 50, 30, 10, ...)] == ["a/90m", "a/30m", "a/30m", "a/15m", "a/30m"]