"""Finding heights (Elevation Data on automatic): which sources the rule picks; seams between sources in the Elevation Model. The whole way with a
stand-in server: test_graph.test_heights_found_and_downloaded."""
import json

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject

from synthetic import make_project, prepare, run
from test_sources import dem
from tiler.core import dem_catalog
from tiler.core.dem_catalog import BARE, SURFACE, Source, copernicus, usgs


def source(name, cell, kind, world=False):
    return Source(name, name, cell, kind, "", world=world)


CATALOGUE = [source("glo90", 90, SURFACE, True), source("glo30", 30, SURFACE, True), source("lidar1", 1, BARE), source("ned10", 10, BARE),
             source("ned30", 30, BARE), source("ifsar5", 5, SURFACE)]


def names(target, kind):
    picked, warnings = dem_catalog.choose(target, kind, CATALOGUE)
    return [s.name for s in picked], [text for _, text in warnings]


def test_the_rule():
    assert names(250, SURFACE) == (["glo90"], [])                          # the coarsest that is fine enough
    assert names(250, BARE) == (["ned30", "ned10", "lidar1", "glo90"], [])  # bare ground first, coarsest first; the world behind them
    assert names(60, SURFACE) == (["glo30"], [])                           # finer ones of the same kind: never, the world one covers all
    assert names(20, SURFACE)[0] == ["ifsar5", "glo30"]                    # where it has none, the finest world one fills, with a warning
    picked, warnings = names(20, BARE)                                     # no world one is fine enough: the finest fills, with a warning
    assert picked == ["ned10", "lidar1", "glo30"] and "glo30 (30 m) is the finest, where nothing finer covers the map" in warnings[0]
    assert names(3, SURFACE)[0] == ["ifsar5", "glo30"] and "ifsar5 (5 m) is the finest" in names(3, SURFACE)[1][0]   # none fine enough: the finest
    assert names(0.5, BARE)[0] == ["lidar1", "glo30"] and "lidar1 (1 m) is the finest" in names(0.5, BARE)[1][0]
    assert dem_catalog.automatic_kind(700_000) == BARE and dem_catalog.automatic_kind(800_000) == SURFACE


class Fake(Source):
    """Tiles of 1 x 1 degree where `has` says, of the given sizes; remembers what it was asked about."""
    def __init__(self, name, cell, kind, world=False, has=None):
        super().__init__(name, name, cell, kind, "", world=world)
        self.has, self.asked = has or {}, set()

    def tiles(self, lon, lat, say=print):
        cells = dem_catalog.degree_cells(lon, lat)
        self.asked |= cells
        return [dem_catalog.Tile(f"{self.folder}{c}.tif", "", self.has[c], c) for c in sorted(cells) if c in self.has]


def test_each_source_covers_what_it_can():
    """Points in a bare-ground tile are done; the world source gets the rest, and cells whose tile is much smaller than usual (a border, a coast)."""
    lon, lat = np.repeat([-95.5, -94.5, -93.5, -92.5], 10), np.repeat([41.5, 41.5, 41.5, 49.5], 10)
    ned = Fake("ned", 30, BARE, has={(41, -96): 50, (41, -95): 48, (41, -94): 5})
    glo = Fake("glo", 30, SURFACE, world=True, has={c: 40 for c in [(41, -96), (41, -95), (41, -94), (49, -93)]})
    plan = dem_catalog.plan((lon, lat), 50, BARE, catalogue=[ned, glo], say=lambda *a: None)
    assert [s["name"] for s in plan["sources"]] == ["ned", "glo"] and glo.asked == {(41, -94), (49, -93)}
    assert [t["path"] for t in plan["tiles"]] == ["elevation/ned/(41, -96).tif", "elevation/ned/(41, -95).tif", "elevation/ned/(41, -94).tif",
                                                  "elevation/glo/(41, -94).tif", "elevation/glo/(49, -93).tif"]
    glo.asked = set()
    assert [s["name"] for s in dem_catalog.plan((lon, lat), 50, SURFACE, catalogue=[ned, glo], say=lambda *a: None)["sources"]] == ["glo"]


def test_tiles_are_looked_into(tmp_path, monkeypatch):
    """A tile over a coast is partly empty because of the sea: the next source isn't fetched there. One that stops at a border is, too: there it is,
    also when it is the map's only tile (nothing to compare its size with)."""
    from tiler.core.dem_catalog import cog
    ned = usgs.ThreeDEP("13", "1/3 arc-second", 10, "ned")
    a = np.full((400, 400), -999999.0, "float32")
    a[:, :100] = 5.0                                       # data in the western quarter only: -156 to -155.75
    with rasterio.open(tmp_path / "small.tif", "w", driver="GTiff", dtype="float32", count=1, width=400, height=400, crs="EPSG:4269",
                       transform=from_origin(-156, 20, 1 / 400, 1 / 400), nodata=-999999.0) as d:
        d.write(a, 1)
    monkeypatch.setattr(cog, "remote", lambda url: str(tmp_path / url))
    sizes = {(19, -157): 100, (19, -156): 5, (19, -158): 90}
    for west in (-157, -158):
        with rasterio.open(tmp_path / f"full{west}.tif", "w", driver="GTiff", dtype="float32", count=1, width=400, height=400, crs="EPSG:4269",
                           transform=from_origin(west, 20, 1 / 400, 1 / 400), nodata=-999999.0) as d:
            d.write(np.ones((400, 400), "float32"), 1)
    monkeypatch.setattr(ned, "tiles", lambda lon, lat, say=print: [dem_catalog.Tile(f"{c}.tif", "small.tif" if c[1] == -156 else f"full{c[1]}.tif", sizes[c], c)
                                                                   for c in sorted(dem_catalog.degree_cells(lon, lat)) if c in sizes])

    def asked(lon, lat=19.5):
        lidar = Fake("lidar", 1, BARE, has={(19, -156): 9, (18, -156): 9})
        dem_catalog.plan((np.array(lon), np.full(len(lon), lat)), 29, BARE, catalogue=[ned, lidar], say=lambda *a: None)
        return lidar.asked
    coast = [-157.5, -156.5, -155.9, -155.76, -155.748]    # the last one: 200 m out at sea, in the margin (290 m)
    assert asked(coast) == set()
    assert asked([*coast, -155.5]) == {(19, -156)}         # land far from its data
    assert asked([-155.9, -155.5]) == {(19, -156)} and asked([-155.9, -155.8]) == set()        # its only tile
    monkeypatch.setattr(cog, "remote", lambda url: str(tmp_path / "gone.tif"))
    assert asked(coast) == {(19, -156)}                    # can't be read: the next source, as before
    monkeypatch.undo()


def test_listed_tiles_cover_only_their_boxes(monkeypatch):
    """Lidar in one corner of the map: the world source fills the rest (it was left without heights). Not for the margin just outside a tile."""
    lidar = usgs.Products("x", "lidar", 1, "lidar", [(-180, -90, 180, 90)])
    monkeypatch.setattr(lidar, "listed", lambda south, west: [
        {"title": "a", "downloadURL": "https://x/a.tif", "sizeInBytes": 9, "boundingBox": {"minX": -71.5, "maxX": -71.0, "minY": 45.0, "maxY": 45.5}}])

    def filled(lon):
        glo = Fake("glo", 30, SURFACE, world=True, has={(45, -72): 40, (45, -71): 40})
        plan = dem_catalog.plan((np.array(lon), np.full(len(lon), 45.2)), 29, BARE, catalogue=[lidar, glo], say=lambda *a: None)
        assert plan["sources"][0]["name"] == "lidar"
        return glo.asked
    assert filled([-71.4, -71.1]) == set() and filled([-71.4, -71.1, -70.998]) == set()       # 160 m outside: the margin
    assert filled([-71.4, -71.9]) == {(45, -72)}
    across = [dem_catalog.Tile("a", "", around=(179.9, 51, -179.9, 52))]
    assert dem_catalog.covered(across, np.array([179.95, -179.95, 179.5, 0.0]), np.full(4, 51.5)).tolist() == [True, True, False, False]


def test_looking_into_a_tile_across_180(tmp_path, monkeypatch):
    from tiler.core.dem_catalog import cog
    with rasterio.open(tmp_path / "t.tif", "w", driver="GTiff", dtype="float32", count=1, width=100, height=100, crs="EPSG:4269",
                       transform=from_origin(179, 52, 0.01, 0.01), nodata=-1.0) as d:
        d.write(np.ones((100, 100), "float32"), 1)
    monkeypatch.setattr(cog, "remote", lambda url: str(tmp_path / url))
    assert cog.tile_has_data("t.tif", [179.5, -179.999, -179.5, 179.5, 178.5], [51.5, 51.5, 51.5, 52.001, 51.5], 200).tolist() == [True, True, False, True, False]


def test_copernicus_names():
    glo90, glo30 = copernicus.SOURCES
    assert glo90.tile_name(59, -134) == "Copernicus_DSM_COG_30_N59_00_W134_00_DEM"
    assert glo30.tile_name(-1, 5) == "Copernicus_DSM_COG_10_S01_00_E005_00_DEM"
    one, third, *_ = usgs.SOURCES
    assert one.tile_name(41, -92) == "n42w092" and third.code == "13" and one.folder == "elevation/usgs_3dep_1arcsec/"
    assert list(one.covers(np.array([-93.0, 10.0, 179.0]), np.array([42.0, 50.0, 52.0]))) == [True, False, True]


def test_overlapping_survey_projects(monkeypatch):
    """The newest tile first; an older one only where the newer ones leave points; a surface model never."""
    lidar = usgs.SOURCES[3]

    def item(title, date, x0, x1):
        return {"title": title, "publicationDate": date, "downloadURL": f"https://x/{title.replace(' ', '_')}.tif", "sizeInBytes": 9,
                "boundingBox": {"minX": x0, "maxX": x1, "minY": 41.0, "maxY": 42.0}}
    found = [item("old west", "2012-01-01", -94.0, -93.5), item("new", "2020-01-01", -93.8, -93.0), item("old east", "2012-01-01", -93.5, -93.0),
             item("new DSM", "2021-01-01", -94.0, -93.0)]
    monkeypatch.setattr(lidar, "listed", lambda south, west: found)
    lon, lat = np.linspace(-93.95, -93.05, 10), np.full(10, 41.5)
    assert [t.path.rsplit("/", 1)[1] for t in lidar.tiles(lon, lat, say=lambda *a: None)] == ["new.tif", "old_west.tif"]
    lon, lat = np.array([179.5, -179.5, -0.2]), np.array([51.2, 51.7, -0.5])
    assert dem_catalog.degree_cells(lon, lat) == {(51, 179), (51, -180), (-1, -1)}


def test_seams_between_sources(tmp_path):
    """A second source, about 50 m higher (another datum) and tilted by 1 m a km, fills the east half: it is shifted down to meet the first, and
    near the seam the two are blended, so there is no step there."""
    make_project(tmp_path)
    g = prepare(tmp_path)
    before = dem(tmp_path)
    with rasterio.open(tmp_path / "dem_source.tif") as src:
        a, profile = src.read(1), src.profile
        x = src.xy(0, np.arange(src.width))[0]
    west, high = a.copy(), np.where(a != src.nodata, a + 50 + np.array(x, dtype="float32") / 1000, a)
    west[:, a.shape[1] // 2:] = src.nodata                 # the seam at x = 20 km
    for name, data in (("west.tif", west), ("high.tif", high)):
        with rasterio.open(tmp_path / name, "w", **profile) as dst:
            dst.write(data, 1)
    g.set("heights", "files", ["west.tif", "high.tif"])
    g.save()
    out = run("tiler.core.graph", tmp_path, "--to", "dem")
    shift = float(out.split("high.tif: ")[-1].split(" m to meet west.tif")[0])
    assert -59 > shift > -61, out                          # 50 m + the median tilt of the west half (x = 0 to 20 km), where both have data
    change, land = dem(tmp_path) - before, before > 0
    both = land[:, 1:] & land[:, :-1]
    steps = np.abs(np.diff(change, axis=1))[both]
    # 10 m too high at the seam, 20 m at the island's east coast (x = 31 km): the 10 m are spread over 8 cells, not a step
    assert 19 < change[land].max() < 22 and steps.max() < 2.5, (change[land].max(), steps.max())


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
