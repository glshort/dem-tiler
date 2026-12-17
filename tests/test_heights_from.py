"""Where heights count from: sea level (the default), or the map's lowest land (HEIGHTS_FROM_LOWEST_LAND), the same for every tile."""
import numpy as np
import rasterio
from rasterio.transform import from_origin

from synthetic import make_project
from tiler.core import build_tiles, relief
from tiler.core.config import load_config


def high_dem(path):
    """200 x 200 cells of 100 m: sea (0 m) in the west quarter, land rising from 600 m to 800 m eastwards."""
    z = np.zeros((200, 200), "float32")
    z[:, 50:] = 600 + np.linspace(0, 200, 150, dtype="float32")[None, :]
    with rasterio.open(path, "w", driver="GTiff", dtype="float32", count=1, width=200, height=200, crs="EPSG:32606",
                       transform=from_origin(0, 20_000, 100, 100), nodata=-9999.0, tiled=True, blockxsize=64, blockysize=64) as d:
        d.write(z, 1)
    return z


def test_lowest_land_of_the_whole_map(tmp_path, monkeypatch):
    high_dem(tmp_path / "dem.tif")
    project, _ = make_project(tmp_path / "p")
    on = load_config(project, DEM_PATH=str(tmp_path / "dem.tif"), HEIGHTS_FROM_LOWEST_LAND=True)
    off = load_config(project, DEM_PATH=str(tmp_path / "dem.tif"))
    assert off.HEIGHTS_FROM_LOWEST_LAND is False and build_tiles.height_shift(off) == 0
    assert relief.lowest_land(tmp_path / "dem.tif") == 600 and build_tiles.height_shift(on) == 600 - on.MIN_LAND_ELEV_M

    with rasterio.open(tmp_path / "dem.tif") as src:
        east = [build_tiles.read_dem_lattice(c, src, 15_000, 5_000, 19_000, 9_000)[0] for c in (off, on)]
        west = [build_tiles.read_dem_lattice(c, src, 0, 5_000, 6_000, 9_000)[0] for c in (off, on)]
    # a tile far from the lowest land is lowered by as much as one that has it: the seams meet
    land = east[0] > 0
    assert np.allclose(east[0][land] - east[1][land], 598) and east[1][land].min() > 100
    sea = west[0] == 0
    assert sea.any() and (west[1][sea] == 0).all() and west[1][~sea].min() >= on.MIN_LAND_ELEV_M - 1e-3

    monkeypatch.setattr(build_tiles, "input_ids", lambda cfg: ())            # the prep stages haven't run: no files to fingerprint
    assert build_tiles.tile_signature(on) != build_tiles.tile_signature(off)


def test_the_suggestion_measures_from_the_same_place(tmp_path):
    high_dem(tmp_path / "dem.tif")
    sea_level, lowest = (relief.suggest(tmp_path / "dem.tif", 80_000, f) for f in (False, True))
    assert "above the sea" in sea_level.text and "above the lowest land" in lowest.text
    assert lowest.factor > sea_level.factor              # 800 m on a 600 m slab: capped by the highest point (15 mm) only from sea level
