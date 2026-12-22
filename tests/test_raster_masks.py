"""Land and glaciers from rasters (as GIMP hands out Greenland's ocean and ice masks) instead of polygons."""
import geopandas as gpd
import numpy as np
import pytest
import rasterio
import shapely
from rasterio.transform import from_origin
from rasterio.warp import transform, transform_bounds
from shapely.geometry import Point

from synthetic import CENTRE, CRS, H_M, W_M, make_project, prepare, run
from test_graph import synthetic_graph
from test_nodes import add, read
from test_sources import cut_into_tiles
from tiler.core.runner import status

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
    return {"land": read(folder, "land", "land_mask.gpkg").union_all(), "ice": read(folder, "ice", "glaciers.gpkg").union_all()}


def said(g, node):
    """What the editor would say about a node: its problems and its state's text."""
    return " ".join(g.problems(node)) + " " + {s["node"]: s for s in status(g)}[node]["text"]


def test_land_and_ice_from_rasters(tmp_path):
    """An ocean mask (land = 0) and an ice mask cut into tiles give the same land mask and glaciers as the polygons they were drawn from,
    to within the cells they are traced on (half the DEM's)."""
    make_project(tmp_path, variant="veg")
    g = prepare(tmp_path, now=False)
    add(g, "glaciers", "ice", {"extents": "land"}, source="glaciers.gpkg")
    g.save()
    run("tiler.core.graph", tmp_path)
    before = masks(tmp_path)
    island = gpd.read_file(tmp_path / "land_source.gpkg").union_all()
    write_mask(tmp_path / "gimp" / "ocean.tif", island, inside_value=0, outside_value=1)
    write_mask(tmp_path / "ice_whole.tif", gpd.read_file(tmp_path / "glaciers.gpkg").union_all())
    cut_into_tiles(tmp_path / "ice_whole.tif", tmp_path / "gimp" / "ice", 500)
    (tmp_path / "ice_whole.tif").unlink()
    g.set("island", "source", "gimp/ocean.tif")
    g.set("island", "values", [0])
    g.set("ice", "source", "gimp/ice")
    g.set("ice", "values", [1])
    g.save()
    out = run("tiler.core.graph", tmp_path)
    after = masks(tmp_path)
    assert after["land"].symmetric_difference(before["land"]).area < 0.01 * before["land"].area, out
    assert after["ice"].symmetric_difference(before["ice"]).area < 0.05 * before["ice"].area, out
    assert len(shapely.get_parts(after["ice"])) == len(shapely.get_parts(before["ice"]))         # the glacier too small to keep is left out here too
    assert run("tiler.core.graph", tmp_path).startswith("0 of")


def test_raster_needs_its_values(tmp_path):
    make_project(tmp_path)
    write_mask(tmp_path / "ocean.tif", Point(*CENTRE).buffer(11_000), inside_value=0, outside_value=1)
    g = prepare(tmp_path, now=False)
    g.set("island", "source", "ocean.tif")
    assert "values" in said(g, "island").lower(), said(g, "island")
    g.set("island", "values", [0])
    g.set("island", "where", "x = 1")
    assert "raster" in said(g, "island").lower(), said(g, "island")


def border_graph(folder, margin):
    g = synthetic_graph(folder, margin_mm=margin, close_gaps_mm=5.0, smooth_mm=1.0, smooth_passes=2, straight_min_mm=60.0, min_part_percent=5.0)
    g.set("region", "source", "ocean.tif")
    g.set("region", "values", [0])
    g.save()
    return g


@pytest.mark.parametrize("margin", [0, 8])
def test_border_around_a_raster(tmp_path, margin):
    """The outermost border from a raster: the land's own outline (margin 0), or a smooth line off its coast."""
    make_project(tmp_path)
    island = Point(*CENTRE).buffer(11_000)
    write_mask(tmp_path / "ocean.tif", island, inside_value=0, outside_value=1)
    border_graph(tmp_path, margin)
    out = run("tiler.core.graph", tmp_path, "--to", "border")
    border = read(tmp_path, "border", "outer_border.gpkg").union_all()
    if margin:
        assert border.contains(island.buffer(-200)) and border.area > 1.5 * island.area, out
    else:
        assert border.symmetric_difference(island).area < 0.01 * island.area, out
    assert run("tiler.core.graph", tmp_path, "--to", "border").startswith("0 of")


def test_cell_size_picked_from_the_scale(tmp_path):
    """A source in several cell sizes ({cell} in its path): the border's first look takes the coarsest, the land mask the coarsest that is at
    most half the DEM's cell (46 m here: 40), never the finest it doesn't need (not even there)."""
    make_project(tmp_path)
    island = Point(*CENTRE).buffer(11_000)
    for res in (200, 40):
        write_mask(tmp_path / "ocean" / f"{res}m" / "ocean.tif", island, res=res, inside_value=0, outside_value=1)
    g = border_graph(tmp_path, 8)
    g.set("region", "source", "ocean/{cell}m/ocean.tif")
    g.set("region", "cells", [200, 40, 20])
    g.save()
    out = run("tiler.core.graph", tmp_path, "--to", "land")
    land = read(tmp_path, "land", "land_mask.gpkg").union_all()
    assert land.symmetric_difference(island).area < 0.01 * island.area, out
    assert run("tiler.core.graph", tmp_path, "--to", "land").startswith("0 of")
    from tiler.core.prep_tools import filled_in
    assert [filled_in("a/{cell}m", [90, 15, 30], w) for w in (None, 50, 30, 10)] == ["a/90m", "a/30m", "a/30m", "a/15m"]
