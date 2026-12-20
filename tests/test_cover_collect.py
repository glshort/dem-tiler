"""The stage "Collect land cover": which provider is picked, and the whole way on the synthetic map, with a server on this computer standing in for
ESA WorldCover."""
import json
import re

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from pyproj import Transformer
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject

from synthetic import make_project
from test_fetch import server  # noqa: F401  (a fixture)
from test_pipeline import run
from test_sources import set_line
from tiler.core import cover_catalog, dem_catalog
from tiler.core.dem_catalog import cog


def fake_coarse(url):
    """NLCD's coarse copy as the map service would send it, for the box asked for: data west of 83.03 W only (Detroit, not Windsor)."""
    if box := re.search(r"bbox=([^,]+),([^,]+),([^,]+),([^&]+)", url):             # Annual NLCD (WCS 1.0.0)
        x0, y0, x1, y1 = map(float, box.groups())
    else:
        x0, x1 = map(float, re.search(r"subset=[Xx]\(([^,]+),([^)]+)\)", url).groups())
        y0, y1 = map(float, re.search(r"subset=[Yy]\(([^,]+),([^)]+)\)", url).groups())
    n = 50
    transform = from_origin(x0, y1, (x1 - x0) / n, (y1 - y0) / n)
    cols, rows = np.meshgrid(np.arange(n) + 0.5, np.arange(n) + 0.5)
    crs = 3338 if "_AK" in url else 5070
    lon, _ = Transformer.from_crs(crs, 4326, always_xy=True).transform(*(transform @ (cols, rows)))
    return np.where(np.asarray(lon) < -83.03, 41, 0).astype("uint8"), transform


def test_the_provider_and_year(monkeypatch):
    monkeypatch.setattr(cover_catalog.NLCD, "coarse", staticmethod(fake_coarse))
    monkeypatch.setattr(cog.CogBlocks, "covers", lambda self, lon, lat: (np.asarray(lon) > -83.03) & (np.asarray(lon) < -52) & (np.asarray(lat) > 41.6))   # NRCan
    iowa = np.linspace(-96, -91, 10), np.linspace(41, 43, 10)
    over_the_border = np.array([-96.0, -96.0]), np.array([42.0, 51.0])          # Manitoba: outside every state's box, no question asked
    detroit, windsor = (np.array([-83.08]), np.array([42.36])), (np.array([-82.98]), np.array([42.29]))     # Windsor lies in Michigan's box
    nowhere = np.array([10.0]), np.array([50.0])
    assert cover_catalog.choose("automatic", *iowa).name == "annual_nlcd_2025"
    assert cover_catalog.choose("automatic", *detroit).name == "annual_nlcd_2025"
    assert cover_catalog.choose("automatic", *windsor).name == "nrcan_landcover_2020"
    assert cover_catalog.choose("automatic", *over_the_border).name == "esa_worldcover_2021"
    assert cover_catalog.choose("automatic", *nowhere).name == "esa_worldcover_2021"
    assert cover_catalog.choose("automatic", *iowa, year=2016).name == "annual_nlcd_2016"
    assert cover_catalog.choose("automatic", *iowa, year=1985).name == "annual_nlcd_1985"
    assert cover_catalog.choose("automatic", *nowhere, year=2020).name == "esa_worldcover_2020"
    assert cover_catalog.choose("automatic", np.array([-150.0]), np.array([61.2])).name == "nlcd_ak_2016"     # Anchorage (fake: west of 83 W)
    honolulu = np.array([-157.86]), np.array([21.31])
    assert cover_catalog.choose("automatic", *honolulu).name == "annual_nlcd_hi_2025"
    with pytest.raises(SystemExit, match="none of the land cover sources"):
        cover_catalog.choose("automatic", *honolulu, year=1990)                 # Hawaii's begins in 2000
    assert cover_catalog.AnnualNLCDHawaii.URL.format(2024).endswith("/Annual_NLCD_LndCov_2024_HI_C1V0.zip")
    assert cover_catalog.choose("worldcover", *iowa).name == "esa_worldcover_2021"
    assert cover_catalog.choose("esri", *iowa).name == "esri_lulc_2023"
    assert cover_catalog.choose("nrcan", *iowa, year=2015).name == "nrcan_landcover_2015"
    with pytest.raises(SystemExit, match="worldcover has 2020, 2021"):
        cover_catalog.choose("worldcover", *iowa, year=2016)
    with pytest.raises(SystemExit, match="none of the land cover sources"):
        cover_catalog.choose("automatic", *nowhere, year=2016)

    nlcd = cover_catalog.NLCD(2021)
    assert cover_catalog.roles(nlcd, crops_used=True)["all_veg"] == [51, 52, 71, 72, 74, 95]
    assert cover_catalog.roles(nlcd, crops_used=False)["all_veg"] == [51, 52, 71, 72, 74, 81, 82, 95]
    assert 100 not in cover_catalog.roles(cover_catalog.WorldCover(2021), crops_used=False)["all_veg"]    # moss and lichen: bare rock
    tiles = nlcd.tiles(*iowa, say=lambda *a: None)
    assert tiles[0].path.startswith("land_cover/nlcd_2021/nlcd_2021_") and "subset=X(" in tiles[0].url and tiles[0].size == 25_000_000
    annual = cover_catalog.AnnualNLCD(2024).tiles(*iowa, say=lambda *a: None)
    assert [t.path for t in annual] == [t.path.replace("nlcd_2021", "annual_nlcd_2024") for t in tiles]          # the same squares
    assert "&width=5000&height=5000&TIME=2024-01-01" in annual[0].url and "bbox=" in annual[0].url
    assert "NLCD_2016_Land_Cover_AK" in cover_catalog.NLCD(2016, "AK").tiles(np.array([-150.0]), np.array([61.2]), say=lambda *a: None)[0].url
    assert cover_catalog.WorldCover.tile_name(48, -156) == "N48W156" and cover_catalog.WorldCover.tile_name(-3, 9) == "S03E009"
    esri = cover_catalog.Esri(2023)
    assert esri.tile_name(-149.9, 61.2) == "06V" and esri.tile_name(-93.6, 42.0) == "15T" and esri.tile_name(151.2, -33.9) == "56H"
    blocks = cover_catalog.NRCan(2020).blocks
    assert blocks.folder == "land_cover/nrcan_landcover_2020/" and blocks.stem() == "landcover-2020-classification"


def test_iowa_at_fine_scales(monkeypatch):
    """Iowa's 1 m county files: automatic only when the map's cell is under 60 m, the whole map is in Iowa and the year allows it."""
    monkeypatch.setattr(cover_catalog.NLCD, "coarse", staticmethod(fake_coarse))
    ames = np.array([-93.65, -93.60]), np.array([42.02, 42.04])
    omaha = np.array([-95.9, -96.0]), np.array([41.25, 41.26])                 # Council Bluffs, Iowa, and Omaha, Nebraska
    assert cover_catalog.choose("automatic", *ames, cell_m=5.0).name == "iowa_hrlc_2009"
    assert cover_catalog.choose("automatic", *ames, cell_m=100.0).name == "annual_nlcd_2025"
    assert cover_catalog.choose("automatic", *ames).name == "annual_nlcd_2025"
    assert cover_catalog.choose("automatic", *ames, cell_m=5.0, year=2021).name == "annual_nlcd_2021"
    assert cover_catalog.choose("automatic", *omaha, cell_m=5.0).name == "annual_nlcd_2025"
    assert cover_catalog.choose("iowa_hrlc", *omaha).name == "iowa_hrlc_2009"
    p = cover_catalog.IowaHRLC()
    assert p.covers(*omaha).tolist() == [True, False]
    tiles = p.tiles(*ames, say=lambda *a: None)
    assert [t.path for t in tiles] == ["land_cover/iowa_hrlc_2009/HRLC_2009_85.zip"] and tiles[0].url.endswith("/HRLC_2009_85.zip")      # Story County
    assert tiles[0].size > 50_000_000
    found = cover_catalog.plan(ames, "automatic", True, say=lambda *a: None, cell_m=5.0)
    assert found["roles"] == {"forest": [3, 4, 5, 6], "all_veg": [2, 7, 8], "crops": [9, 10, 11]} and found["year"] == 2009


def test_chesapeake_and_epa_region3(monkeypatch):
    """The 1 m county files of the Chesapeake Bay watershed and EPA's for the rest of PA, WV and VA; a map across the two gets neither."""
    monkeypatch.setattr(cover_catalog.NLCD, "coarse", staticmethod(fake_coarse))
    fairfax = np.array([-77.32, -77.28]), np.array([38.84, 38.86])
    bluefield = np.array([-81.23, -81.21]), np.array([37.26, 37.28])
    assert cover_catalog.choose("automatic", *fairfax, cell_m=3.0).name == "chesapeake_lulc_2021"
    assert cover_catalog.choose("automatic", *fairfax, cell_m=3.0, year=2013).name == "chesapeake_lulc_2013"
    assert cover_catalog.choose("automatic", *bluefield, cell_m=3.0).name == "epa_region3_2021"
    both = np.concatenate([fairfax[0], bluefield[0]]), np.concatenate([fairfax[1], bluefield[1]])
    assert cover_catalog.choose("automatic", *both, cell_m=3.0).key not in cover_catalog.FINE
    tiles = cover_catalog.Chesapeake(2013).tiles(*fairfax, say=lambda *a: None)
    assert {t.path.rsplit("/", 1)[1] for t in tiles} >= {"fair_51059_lulc_2014_2024-Edition.tif"} and all(t.size > 1_000_000 for t in tiles)
    assert all(t.url.startswith("https://prod-is-usgs-sb-prod-publish.s3.amazonaws.com/") for t in tiles)
    epa = cover_catalog.EpaRegion3().tiles(*bluefield, say=lambda *a: None)
    assert [t.path for t in epa] == ["land_cover/epa_region3_2021/EnviroAtlas_PA_WV_VA_98_Counties_HighRes_LandCover_w_metadata.zip"]


def test_fine_sources_by_cell(monkeypatch):
    """Of the regional sources covering a map, the coarsest with cells at most half the map's, else the finest: Massachusetts and Connecticut
    get C-CAP 2016 (1 m), Texas its 10 m map unless the map's cell is under 20 m and a 1 m source covers it."""
    monkeypatch.setattr(cover_catalog.NLCD, "coarse", staticmethod(fake_coarse))
    monkeypatch.setattr(cover_catalog.CcapRefined, "covers", lambda self, lon, lat: np.zeros(len(lon), bool))
    boston, hartford, austin = [(np.array([x - 0.01, x + 0.01]), np.array([y - 0.01, y + 0.01]))
                                for x, y in ((-71.06, 42.36), (-72.68, 41.76), (-97.74, 30.27))]
    assert cover_catalog.choose("automatic", *boston, cell_m=3.0).name == "ccap_hires_2016"
    assert cover_catalog.choose("automatic", *hartford, cell_m=3.0).name == "ccap_hires_2016"
    assert cover_catalog.choose("automatic", *austin, cell_m=25.0).name == "texas_landcover_2021"
    assert cover_catalog.choose("automatic", *austin, cell_m=3.0).name == "texas_landcover_2021"          # the finest there is
    monkeypatch.setattr(cover_catalog.CcapRefined, "covers", lambda self, lon, lat: np.ones(len(lon), bool))
    assert cover_catalog.choose("automatic", *austin, cell_m=3.0).name == "ccap_hires_2021"               # 1 m <= 1.5 m
    assert cover_catalog.choose("automatic", *austin, cell_m=25.0).name == "texas_landcover_2021"         # 10 m <= 12.5 m: coarsest enough
    tiles = cover_catalog.Texas10m().tiles(*austin, say=lambda *a: None)
    assert [t.path for t in tiles] == ["land_cover/texas_landcover_2021/TX_10m_landcover_2021.zip"] and tiles[0].size > 1e9


def test_forest_from_a_finer_canopy_layer(tmp_path):
    """Where the provider is too coarse for the map, the forest role comes from C-CAP's 1 m canopy, if it covers the map: its own folder and
    class, its files in the plan, listed among the sources (so they count and are cited); the other roles keep the provider's."""
    from tiler.core.prep_inputs import cover_view

    class Layer(cover_catalog.Provider):
        def __init__(self, cells, there=True):
            super().__init__(f"layer_{cells:g}", "layer", "Layer", cells, {"forest": [1], "all_veg": [2], "crops": [3]}, {}, 2021)
            self.there = there

        def covers(self, lon, lat):
            return np.full(len(lon), self.there)

        def tiles(self, lon, lat, say=print):
            return [cover_catalog.Tile(f"{self.folder}t.tif", "http://x/t.tif", 10)]
    pts = np.array([0.0, 0.1]), np.array([0.0, 0.1])
    national = {"worldcover": lambda y: Layer(10), "ccap_canopy": lambda y: Layer(1)}
    found = cover_catalog.plan(pts, "automatic", True, say=lambda *a: None, catalogue=national, cell_m=3.0)
    assert found["forest"] == {"source": found["sources"][1], "classes": [1]} and found["sources"][1]["name"] == "layer_1"
    assert [t["source"] for t in found["tiles"]] == ["layer_10", "layer_1"]
    assert "forest" not in cover_catalog.plan(pts, "automatic", True, say=lambda *a: None, catalogue=national, cell_m=30.0)   # 10 m is enough
    assert "forest" not in cover_catalog.plan(pts, "worldcover", True, say=lambda *a: None, catalogue=national, cell_m=3.0)  # picked by hand
    gone = {"worldcover": lambda y: Layer(10), "ccap_canopy": lambda y: Layer(1, there=False)}
    assert "forest" not in cover_catalog.plan(pts, "automatic", True, say=lambda *a: None, catalogue=gone, cell_m=3.0)
    (tmp_path / "interim").mkdir()
    (tmp_path / "interim" / "cover_plan.json").write_text(json.dumps(found), encoding="utf-8")
    C = {"COVER_PROVIDER": "automatic", "INTERIM_FOLDER": str(tmp_path / "interim"), "_PROJECT": tmp_path,
         **{f"{p}_SOURCE": "" for p in ("ALL_VEG", "CROPS", "FOREST")}, **{f"{p}_CLASSES": [] for p in ("ALL_VEG", "CROPS", "FOREST")}}
    view = cover_view(C)
    assert view["FOREST_SOURCE"].replace("\\", "/").endswith("land_cover/layer_1") and view["FOREST_CLASSES"] == [1]
    assert view["ALL_VEG_SOURCE"].replace("\\", "/").endswith("land_cover/layer_10") and view["ALL_VEG_CLASSES"] == [2]
    assert cover_view({**C, "FOREST_CLASSES": [7]})["FOREST_SOURCE"] == view["ALL_VEG_SOURCE"]        # classes of its own: the provider's


def test_ccap_refined_asks_only_in_its_regions(monkeypatch):
    """NOAA C-CAP's refined 1 m files: a map outside their regions never asks the server; inside, one block grid per region file."""
    from tiler.core.dem_catalog import cog
    monkeypatch.setattr(cog.CogBlocks, "header", property(lambda self: (_ for _ in ()).throw(AssertionError("asked"))))
    p = cover_catalog.CcapRefined()
    assert not p.covers(np.array([-104.99]), np.array([39.74])).any()                # Denver
    assert {b.url.rsplit("/", 1)[1] for b in p.blocks} >= {"me_statewide_2021_ccap_v2_hires_landcover.tif", "ri_2021_ccap_v2_hires_landcover.tif"}
    assert all(b.empty == (0, 127) and b.folder == "land_cover/ccap_hires_2021/" for b in p.blocks)


def test_plan_names_the_year(monkeypatch, server):
    monkeypatch.setenv(dem_catalog.STAND_IN, server.url)
    url = "/esa-worldcover.s3.eu-central-1.amazonaws.com/v100/2020/map/ESA_WorldCover_10m_2020_v100_N48W156_Map.tif"
    server.files[url] = b"x" * 10
    found = cover_catalog.plan((np.array([-155.5]), np.array([48.5])), "worldcover", True, say=lambda *a: None, year=2020)
    assert found["provider"] == "esa_worldcover_2020" and found["year"] == 2020 and found["sources"][0]["year"] == 2020
    assert [t["path"] for t in found["tiles"]] == ["land_cover/esa_worldcover_2020/ESA_WorldCover_10m_2020_v100_N48W156_Map.tif"]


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


def test_tiles_in_two_projections(tmp_path):
    """Land cover in tiles of two projections (UTM zones, as Esri's): read one after the other, the same forest as from one file."""
    _, prep = make_project(tmp_path, variant="veg")
    run("tiler.core.prep_inputs", prep)
    forest_before = area(tmp_path / "interim" / "forest_mask.gpkg")
    folder = tmp_path / "two_zones"
    folder.mkdir()
    with rasterio.open(tmp_path / "land_cover.tif") as src:
        a, profile = src.read(1), src.profile
        half = a.shape[1] // 2
        west = np.where(np.arange(a.shape[1]) < half, a, 0).astype(a.dtype)
        with rasterio.open(folder / "west.tif", "w", **profile) as dst:
            dst.write(west, 1)
        east = np.where(np.arange(a.shape[1]) >= half, a, 0).astype(a.dtype)
        cells = 1500
        x0, y0, x1, y1 = rasterio.warp.transform_bounds(src.crs, "EPSG:4326", *src.bounds)
        transform = from_origin(x0, y1, (x1 - x0) / cells, (y1 - y0) / cells)
        out = np.zeros((cells, cells), dtype=a.dtype)
        reproject(east, out, src_transform=src.transform, src_crs=src.crs, dst_transform=transform, dst_crs="EPSG:4326", src_nodata=0, dst_nodata=0,
                  resampling=Resampling.nearest)
        with rasterio.open(folder / "east.tif", "w", driver="GTiff", dtype=a.dtype, count=1, width=cells, height=cells, crs="EPSG:4326",
                           transform=transform, nodata=0) as dst:
            dst.write(out, 1)
    set_line(prep, "FOREST_SOURCE", '"two_zones"')
    run("tiler.core.prep_inputs", prep)                  # stopped before: "its tiles don't fit together"
    assert abs(area(tmp_path / "interim" / "forest_mask.gpkg") / forest_before - 1) < 0.03


def test_overlapping_tiles_padded_with_zeros(tmp_path):
    """Tiles on one grid that overlap, each 0 outside its own part and without a nodata value (as Iowa's county files may be): the 0s of the
    one read last don't cover the other's classes."""
    _, prep = make_project(tmp_path, variant="veg")
    run("tiler.core.prep_inputs", prep)
    forest_before = area(tmp_path / "interim" / "forest_mask.gpkg")
    folder = tmp_path / "counties"
    folder.mkdir()
    with rasterio.open(tmp_path / "land_cover.tif") as src:
        a, profile = src.read(1), src.profile | {"nodata": None}
    half = a.shape[1] // 2
    for name, part in (("a_west", np.arange(a.shape[1]) < half), ("b_east", np.arange(a.shape[1]) >= half)):      # most forest is in the west
        with rasterio.open(folder / f"{name}.tif", "w", **profile) as dst:
            dst.write(np.where(part, a, 0).astype(a.dtype), 1)
    set_line(prep, "FOREST_SOURCE", '"counties"')
    run("tiler.core.prep_inputs", prep)
    assert abs(area(tmp_path / "interim" / "forest_mask.gpkg") / forest_before - 1) < 0.01
