"""The stage "Collect land cover": which provider is picked, and the whole way on the synthetic map, with a server on this computer standing in for
ESA WorldCover."""
import json

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject

from synthetic import make_project
from test_fetch import server  # noqa: F401  (a fixture)
from test_pipeline import run
from test_sources import set_line
from tiler.core import cover_catalog, dem_catalog


def test_the_provider():
    iowa = np.linspace(-96, -91, 10), np.linspace(41, 43, 10)
    over_the_border = np.array([-96.0, -96.0]), np.array([42.0, 51.0])          # Manitoba
    assert cover_catalog.choose("automatic", *iowa).name == "nlcd_2021"
    assert cover_catalog.choose("automatic", *over_the_border).name == "esa_worldcover_2021"
    assert cover_catalog.choose("worldcover", *iowa).name == "esa_worldcover_2021"
    nlcd = cover_catalog.NLCD()
    assert cover_catalog.roles(nlcd, crops_used=True)["all_veg"] == [51, 52, 71, 72, 74, 95]
    assert cover_catalog.roles(nlcd, crops_used=False)["all_veg"] == [51, 52, 71, 72, 74, 81, 82, 95]
    tiles = nlcd.tiles(*iowa, say=lambda *a: None)
    assert tiles[0].path.startswith("land_cover/nlcd_2021/nlcd_2021_") and "subset=X(" in tiles[0].url and tiles[0].size == 25_000_000
    assert cover_catalog.WorldCover.tile_name(48, -156) == "N48W156" and cover_catalog.WorldCover.tile_name(-3, 9) == "S03E009"


def worldcover_tile(folder, south, west, cells=1500):
    """The synthetic map's land cover with WorldCover's numbers (10 trees, 20 shrubs, 60 bare), in latitude and longitude like its tiles."""
    with rasterio.open(folder / "land_cover.tif") as src:
        a = np.zeros((cells, cells), dtype="uint8")
        transform = from_origin(west, south + 3, 3 / cells, 3 / cells)
        reproject(rasterio.band(src, 1), a, dst_transform=transform, dst_crs="EPSG:4326", src_nodata=0, dst_nodata=0, resampling=Resampling.nearest)
    a = np.choose(np.searchsorted([0, 1, 2, 9], a), [0, 10, 20, 60]).astype("uint8")
    path = folder / "worldcover.tif"
    with rasterio.open(path, "w", driver="GTiff", dtype="uint8", count=1, width=cells, height=cells, crs="EPSG:4326", transform=transform, nodata=0) as dst:
        dst.write(a, 1)
    return path.read_bytes()


def area(path):
    return gpd.read_file(path).to_crs(3338).area.sum() / 1e6


def test_collected_and_used(tmp_path, server, monkeypatch):
    """The plan names the one WorldCover tile the island lies in, with WorldCover's classes; forest comes out as from the map's own land cover."""
    monkeypatch.setenv(dem_catalog.STAND_IN, server.url)
    _, prep = make_project(tmp_path, variant="veg")
    run("tiler.core.prep_inputs", prep)
    forest_before = area(tmp_path / "interim" / "forest_mask.gpkg")
    url = "/esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/ESA_WorldCover_10m_2021_v200_N48W156_Map.tif"
    server.files[url] = worldcover_tile(tmp_path, 48, -156)
    for pre in ("ALL_VEG", "FOREST"):
        set_line(prep, f"{pre}_SOURCE", '""')
        set_line(prep, f"{pre}_CLASSES", "[]")
    prep.write_text(prep.read_text(encoding="utf-8") + '[cover_collect]\nCOVER_PROVIDER = "automatic"\n', encoding="utf-8")

    status = run("tiler.core.prep_inputs", prep, "--status")
    assert "Collect land cover: not run yet" in status and "Forest: waiting for Collect land cover" in status and not server.asked, status
    out = run("tiler.core.prep_inputs", prep)
    assert "ESA WorldCover 2021: 1 files" in out and "forest 10, 95" in out, out
    plan = json.loads((tmp_path / "interim" / "cover_plan.json").read_text(encoding="utf-8"))
    assert plan["provider"] == "esa_worldcover_2021" and len(plan["tiles"]) == 1
    assert (tmp_path / "sources" / plan["tiles"][0]["path"]).read_bytes() == server.files[url]
    assert abs(area(tmp_path / "interim" / "forest_mask.gpkg") / forest_before - 1) < 0.05
    assert 0 < area(tmp_path / "interim" / "all_veg_mask.gpkg")                 # shrubs only: forest is a layer of its own

    server.asked.clear()
    status = run("tiler.core.prep_inputs", prep, "--status")
    assert "Collect land cover: up to date" in status and "Forest: up to date" in status and not server.asked, status
    set_line(prep, "FOREST_SOURCE", '"land_cover.tif"')
    set_line(prep, "FOREST_CLASSES", "[1]")
    assert "Collect land cover: up to date" in run("tiler.core.prep_inputs", prep, "--status")      # all vegetation still uses it
    set_line(prep, "ALL_VEG_SOURCE", '"land_cover.tif"')
    set_line(prep, "ALL_VEG_CLASSES", "[1, 2]")
    assert "Collect land cover: not used: no land cover layer" in run("tiler.core.prep_inputs", prep, "--status")
