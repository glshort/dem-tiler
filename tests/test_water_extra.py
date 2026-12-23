"""Extra water from a raster (WATER_EXTRA): which raster the scale calls for, how its water is added to the polygons, and the water stage
reading it from the plan on the synthetic map."""
import json
import shutil

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.features import rasterize
from rasterio.transform import from_origin
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

from synthetic import CENTRE, CRS
from test_fetch import server  # noqa: F401  (a fixture)
from synthetic import run
from test_nodes import read
from test_states import water_graph
from test_water_collect import INDEX
from tiler.core import dem_catalog, water_catalog
from tiler.core.nodes.water import add_extra as add_extra_water


class Fake:
    def __init__(self, name, cell_m, share=1.0):
        self.name, self.label, self.cell_m, self.share = name, name, cell_m, share

    def covers(self, lon, lat):
        return np.arange(len(lon)) < self.share * len(lon)

    def tiles(self, lon, lat, say=print):
        return [dem_catalog.Tile(f"land_cover/{self.name}/a.zip", "https://example.org/a.zip", 7)]

    def about(self):
        return {"name": self.name, "label": self.label, "folder": f"land_cover/{self.name}/", "cell_m": self.cell_m, "info": {}}


LON, LAT = np.zeros(100), np.zeros(100)


def pick(cell_m, extra="automatic", kind="nhd", **fakes):
    found = water_catalog.choose_extra(kind, LON, LAT, cell_m, extra, {k: (f, [1]) for k, f in fakes.items()})
    return found and found[0].name


def test_the_sea_is_no_extra_water():
    """A raster whose water class has the sea in it, its shore drawn 20 m inland of the map's: nothing along the coast; a pond is added, and an
    estuary that reaches far inland, down to the sea."""
    land = box(0, 0, 2000, 2000)
    sea, pond, estuary = box(-500, -500, 20, 2500), box(1000, 1000, 1100, 1100), box(0, 400, 600, 500)
    raster = unary_union([sea, pond, estuary])
    water, added = add_extra_water(Polygon(), raster, 5.0, 100.0, 12.0, land)
    assert len(added) == 2 and water.contains(pond) and water.within(land.buffer(1e-6))
    assert water.contains(box(1, 410, 599, 490)) and water.intersection(box(0, 0, 20, 2000)).area < 0.1 * 20 * 2000
    assert not water.intersects(box(0, 800, 20, 2000))
    assert add_extra_water(Polygon(), raster, 5.0, 100.0, 12.0)[0].area > water.area + sea.area * 0.9        # without the land: the sea, too


def test_which_raster():
    one, five = Fake("one", 1.0), Fake("five", 5.0)
    assert pick(3.0, one=one, five=five) == "one"            # wants 1.5 m: only 1 m is fine enough
    assert pick(12.0, one=one, five=five) == "five"          # wants 6 m: the coarsest that is fine enough
    assert pick(1.0, one=one, five=five) == "one"            # wants 0.5 m: none is, the finest
    assert pick(30.0, one=one, five=five) is None            # coarser than twice NHD's 12 m: polygons only
    assert pick(3.0, "none", one=one) is None                # switched off
    assert pick(3.0, one=Fake("one", 1.0, share=0.9)) is None                 # doesn't cover the map
    assert pick(15.0, kind="osm", fifteen=Fake("fifteen", 15.0)) is None      # not finer than the polygons
    assert water_catalog.extra_wanted("nhd", 23.9) and not water_catalog.extra_wanted("nhd", 24.0) and not water_catalog.extra_wanted("nhd", None)


def test_plan(monkeypatch, server):
    monkeypatch.setenv(dem_catalog.STAND_IN, server.url)
    server.files["/download.geofabrik.de/index-v1.json"] = json.dumps(INDEX).encode()
    server.files["/prd-tnm.s3.amazonaws.com/StagedProducts/Hydrography/NHD/State/GPKG/NHD_H_Iowa_State_GPKG.zip"] = b"x" * 10
    ames = (np.array([-93.6]), np.array([42.0]))
    extras = {"one": (Fake("one", 1.0), [1])}
    found = water_catalog.plan(ames, "automatic", say=lambda *a: None, cell_m=3.0, extras=extras)
    assert found["extra"] == {"source": "one", "values": [1]} and [s["name"] for s in found["sources"]] == ["nhd", "one"]
    assert [(t["path"], t["source"]) for t in found["tiles"]] == [("water/nhd/NHD_H_Iowa_State_GPKG.zip", "nhd"), ("land_cover/one/a.zip", "one")]
    assert not found["warnings"]
    assert "extra" not in water_catalog.plan(ames, "automatic", say=lambda *a: None, cell_m=100.0, extras=extras)
    assert "finest" in water_catalog.plan(ames, "automatic", say=lambda *a: None, cell_m=1.0, extras=extras)["warnings"][0]


def test_extra_water_is_added_where_the_polygons_have_none():
    cell = 1.0
    lake = box(0, 0, 100, 100)
    pond = box(300, 20, 340, 60)
    creek = box(100, 48, 300, 52)                # from the lake to the pond, 4 m wide: NHD has it as a line only
    shore = box(-3, -3, 103, 103)                # the raster draws the lake 3 m bigger
    far = box(0, 300, 30, 330)
    raster = shore.union(pond).union(creek).union(far)
    water, added = add_extra_water(lake, raster, cell, min_area=100.0)
    assert water.difference(lake.union(pond).union(creek).union(far)).area < 60        # only bits of the shore where the creek leaves
    assert water.contains(pond.buffer(-0.5)) and water.contains(far.buffer(-0.5))
    assert water.contains(box(98, 49, 302, 51))                  # the creek reaches both
    assert lake.difference(water).is_empty and len(added) >= 1
    assert add_extra_water(lake, box(-3, -3, 103, 103), cell)[0].equals(lake)            # a shore alone adds nothing
    assert add_extra_water(lake, box(500, 500, 505, 505), cell, min_area=100.0)[0].equals(lake)   # too small


def test_the_node_reads_it_from_the_plan(tmp_path):
    g = water_graph(tmp_path)
    g.set("lakes", "where", "kind IN ('Lake', 'River')")                 # as the plan below has it
    g.save()
    run("tiler.core.graph", tmp_path, "--to", "water")
    interim = tmp_path / "interim"
    before = read(tmp_path, "water", "surface_water.gpkg").area.sum()

    shared = tmp_path / "sources"
    (shared / "water" / "test").mkdir(parents=True)
    (shared / "land_cover" / "test").mkdir(parents=True)
    shutil.copy(tmp_path / "lakes.gpkg", shared / "water" / "test" / "lakes.gpkg")
    cx, cy = CENTRE
    lakes = gpd.read_file(tmp_path / "lakes.gpkg")
    pond = box(cx - 6_000, cy + 6_000, cx - 4_000, cy + 7_000)                    # 2 km2, in no polygon
    shapes = [g.buffer(60) for g in lakes[lakes["kind"] == "Lake"].geometry] + [pond]        # the lakes drawn 60 m bigger: not added
    res, x0, y1 = 20.0, cx - 15_000, cy + 15_000
    cells = rasterize([(g, 1) for g in shapes], out_shape=(1500, 1500), transform=from_origin(x0, y1, res, res), dtype="uint8")
    with rasterio.open(shared / "land_cover" / "test" / "water.tif", "w", driver="GTiff", width=1500, height=1500, count=1, dtype="uint8",
                       crs=f"EPSG:{CRS}", transform=from_origin(x0, y1, res, res), nodata=0) as dst:
        dst.write(cells, 1)
    plan = {"version": 1, "provider": "test", "layer": None, "where": "kind IN ('Lake', 'River')", "inner": "",
            "sources": [{"name": "test", "label": "Test polygons", "folder": "water/test/", "info": {}},
                        {"name": "raster", "label": "Test raster", "folder": "land_cover/test/", "info": {}, "cell_m": res, "values": [1]}],
            "extra": {"source": "raster", "values": [1]}, "warnings": [],
            "tiles": [{"path": "water/test/lakes.gpkg", "url": "", "size": None, "source": "test"},
                      {"path": "land_cover/test/water.tif", "url": "", "size": None, "source": "raster"}]}
    (interim / "lakes" / "plan.json").write_text(json.dumps(plan), encoding="utf-8")          # as if Surface Water Data had found these

    out = run("tiler.core.graph", tmp_path, "--to", "water")
    assert "1 pieces of water added from Test raster" in out, out
    added = gpd.read_file(interim / "water" / "debug.gpkg", layer="extra_added")
    assert len(added) == 1 and abs(added.area.sum() / 1e6 - 2.0) < 0.1
    after = read(tmp_path, "water", "surface_water.gpkg").area.sum()
    assert 1.9e6 < after - before < 2.6e6, (after - before) / 1e6           # the pond, widened a little; the lakes as they were
