"""The stage "Collect source DEMs": which sources the rule picks, and the whole way on the synthetic map, with a server on this computer standing in
for Copernicus."""
import json

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject

from synthetic import make_project
from test_fetch import server  # noqa: F401  (a fixture)
from test_pipeline import run
from test_sources import dem, set_line
from tiler.core import dem_catalog
from tiler.core.dem_catalog import BARE, SURFACE, Source, copernicus


def source(name, cell, kind, world=False):
    return Source(name, name, cell, kind, "", world=world)


CATALOGUE = [source("glo90", 90, SURFACE, True), source("glo30", 30, SURFACE, True), source("lidar1", 1, BARE), source("ned10", 10, BARE),
             source("ned30", 30, BARE), source("ifsar5", 5, SURFACE)]


def names(target, kind):
    picked, warnings = dem_catalog.choose(target, kind, CATALOGUE)
    return [s.name for s in picked], warnings


def test_the_rule():
    assert names(250, SURFACE) == (["glo90"], [])                          # the coarsest that is fine enough
    assert names(250, BARE) == (["ned30", "ned10", "lidar1", "glo90"], [])  # bare ground first, coarsest first; the world behind them
    assert names(60, SURFACE) == (["glo30"], [])                           # finer ones of the same kind: never, the world one covers all
    assert names(20, SURFACE)[0] == ["ifsar5", "glo30"]                    # where it has none, the finest world one fills, with a warning
    picked, warnings = names(20, BARE)                                     # no world one is fine enough: the finest fills, with a warning
    assert picked == ["ned10", "lidar1", "glo30"] and "glo30 (30 m) is the finest, where nothing finer covers the map" in warnings[0]
    assert names(3, SURFACE)[0] == ["glo30"] and "GLO" not in names(3, SURFACE)[1][0] and "30 m" in names(3, SURFACE)[1][0]
    assert dem_catalog.automatic_kind(700_000) == BARE and dem_catalog.automatic_kind(800_000) == SURFACE


def test_copernicus_names():
    glo90, glo30 = copernicus.SOURCES
    assert glo90.tile_name(59, -134) == "Copernicus_DSM_COG_30_N59_00_W134_00_DEM"
    assert glo30.tile_name(-1, 5) == "Copernicus_DSM_COG_10_S01_00_E005_00_DEM"
    lon, lat = np.array([179.5, -179.5, -0.2]), np.array([51.2, 51.7, -0.5])
    assert dem_catalog.degree_cells(lon, lat) == {(51, 179), (51, -180), (-1, -1)}


def tile_from(folder, south, west, cells=600):
    """A 1 x 1 degree tile of the synthetic map's heights, as Copernicus has them (latitude and longitude), only coarser."""
    with rasterio.open(folder / "dem_source.tif") as src:
        a = np.full((cells, cells), -32767.0, dtype="float32")
        transform = from_origin(west, south + 1, 1 / cells, 1 / cells)
        reproject(rasterio.band(src, 1), a, dst_transform=transform, dst_crs="EPSG:4326", dst_nodata=-32767.0, resampling=Resampling.bilinear)
    path = folder / f"tile_{south}_{west}.tif"
    with rasterio.open(path, "w", driver="GTiff", dtype="float32", count=1, width=cells, height=cells, crs="EPSG:4326", transform=transform,
                       nodata=-32767.0) as dst:
        dst.write(a, 1)
    return path.read_bytes()


def test_collected_and_used(tmp_path, server, monkeypatch):
    """The plan names the one tile the island lies in; the stage downloads it, the DEM stage uses it. --status never asks the server."""
    monkeypatch.setenv(dem_catalog.STAND_IN, server.url)
    _, prep = make_project(tmp_path)
    run("tiler.core.prep_inputs", prep)
    before = dem(tmp_path)
    name = copernicus.SOURCES[1].tile_name(50, -154)                       # 1 : 500,000: bare ground, but only Copernicus is there; 30 m
    url = f"/copernicus-dem-30m.s3.amazonaws.com/{name}/{name}.tif"
    server.files[url] = tile_from(tmp_path, 50, -154)
    set_line(prep, "DEM_SOURCES", "[]")
    prep.write_text(prep.read_text(encoding="utf-8") + '[dem_collect]\nDEM_KIND = "automatic"\n', encoding="utf-8")

    status = run("tiler.core.prep_inputs", prep, "--status")
    assert "Collect source DEMs: not run yet" in status and "DEM: waiting for Collect source DEMs" in status and not server.asked, status
    out = run("tiler.core.prep_inputs", prep)
    assert "bare ground (automatic" in out and "Copernicus DEM GLO-30 (30 m, surface): 1 tiles" in out, out
    shared = tmp_path / "sources"
    assert (shared / "elevation" / "copernicus_glo30" / f"{name}.tif").read_bytes() == server.files[url]
    plan = json.loads((tmp_path / "interim" / "dem_plan.json").read_text(encoding="utf-8"))
    assert [t["path"] for t in plan["tiles"]] == [f"elevation/copernicus_glo30/{name}.tif"] and plan["kind"] == BARE
    land = before > 0
    assert np.median(np.abs(dem(tmp_path)[land] - before[land])) < 15         # twice resampled, at another cell size

    server.asked.clear()
    status = run("tiler.core.prep_inputs", prep, "--status")
    assert "Collect source DEMs: up to date" in status and "DEM: up to date" in status and not server.asked, status
    (shared / "elevation" / "copernicus_glo30" / f"{name}.tif").unlink()     # gone: the DEM stage gets it again
    assert "DEM: out of date, 1 file to download" in run("tiler.core.prep_inputs", prep, "--status")
    run("tiler.core.prep_inputs", prep, "--only", "dem")
    assert (shared / "elevation" / "copernicus_glo30" / f"{name}.tif").exists()

    set_line(prep, "DEM_SOURCES", '["dem_source.tif"]')                     # rasters of its own: the stage is off
    status = run("tiler.core.prep_inputs", prep, "--status")
    assert "Collect source DEMs: not used: the DEM stage has height rasters of its own" in status, status
