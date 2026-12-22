"""Glacier Data: which provider and files are picked, and what Glaciers makes of its plan."""
import json
import zipfile

import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import box

from synthetic import make_project, run
from test_accounts import EARTHDATA, jwt
from test_fetch import server  # noqa: F401  (a fixture)
from test_graph_layers import add, with_layers
from test_nodes import read
from tiler.core import accounts, cover_catalog, dem_catalog, fetch, glacier_catalog as gc
from tiler.core.graph import Graph
from tiler.core.runner import status
from tiler.ui import custom_region

ALPS, IOWA, RAINIER, DENALI, GREENLAND = ((8.0, 46.5), (-93.6, 42.0), (-121.76, 46.85), (-151.0, 63.07), (-40.0, 72.0))
RGI6 = "/cluster.klima.uni-bremen.de/~oggm/rgi/www.glims.org/RGI/rgi60_files/"


def points(*at):
    return np.array([p[0] for p in at], float), np.array([p[1] for p in at], float)


def quiet(*a):
    pass


def test_where_there_are_glaciers():
    assert list(gc.near(*points(ALPS))) == ["11"] and gc.near(*points(IOWA)) == {} and list(gc.near(*points(ALPS, RAINIER, IOWA))) == ["02", "11"]
    assert list(gc.near(*points((8.0 + 360, 46.5)))) == ["11"]                  # past 180
    assert gc.inside("west", *points(RAINIER)) == 1 and gc.inside("west", *points(ALPS, RAINIER)) == 0.5 and gc.inside("alaska", *points(DENALI)) == 1


def test_the_provider(tmp_path):
    said = []
    assert gc.choose("automatic", *points(ALPS)) == gc.choose("automatic", *points(IOWA)) == "rgi6"
    assert gc.choose("automatic", *points(RAINIER, IOWA), say=said.append) == "rgi6" and "pick Provider west_24k" in said[0]     # by hand: never waited for
    assert gc.choose("automatic", *points(RAINIER, IOWA), have=lambda p: "american_west" in p) == "west_24k"       # there already; Iowa has no ice to miss
    assert gc.choose("automatic", *points(RAINIER, (-123.0, 50.5)), have=lambda p: True) == "rgi6"                  # Canada's glaciers aren't in it
    assert gc.choose("automatic", *points(DENALI)) == gc.choose("automatic", *points(DENALI, IOWA)) == "alaska"
    assert gc.choose("automatic", *points(DENALI, (-130.0, 57.0))) == "rgi6"                                          # British Columbia's aren't in it
    assert gc.choose("automatic", *points(GREENLAND, (-49.5, 69.3), (-54.0, 69.0)), have=lambda p: True) == "gimp"    # points in fjords and bays
    assert gc.choose("automatic", *points(GREENLAND, (-75.0, 80.5)), have=lambda p: True) == "rgi6"                   # Ellesmere's aren't in it
    assert gc.choose("automatic", *points(GREENLAND), say=quiet) == "land_cover"                                   # GIMP needs a login ...
    assert gc.choose("automatic", *points(GREENLAND), have=lambda p: True) == "gimp"                               # ... or its file
    accounts.store_token(EARTHDATA, jwt())
    assert gc.choose("automatic", *points(GREENLAND)) == "gimp"
    assert gc.choose("rgi7", *points(ALPS)) == "rgi7"


def test_plan(monkeypatch, server):  # noqa: F811
    monkeypatch.setenv(dem_catalog.STAND_IN, server.url)
    server.files[RGI6 + "11_rgi60_CentralEurope.zip"] = b"x" * 10
    found = gc.plan(points(ALPS), say=quiet)
    assert [(t["path"], t["size"]) for t in found["tiles"]] == [("ice/rgi_6.0/11_rgi60_CentralEurope.zip", 10)] and found["values"] is None and not found["warnings"]
    with pytest.raises(SystemExit, match="not there any more"):
        gc.plan(points(RAINIER), "rgi6", say=quiet)
    server.asked.clear()
    empty = gc.plan(points(IOWA), say=quiet)
    assert empty["tiles"] == empty["sources"] == [] and not server.asked
    assert "ice sheets" in gc.plan(points(GREENLAND), "rgi6", say=quiet)["warnings"][0]
    assert "outside it" in gc.plan(points(ALPS), "west_24k", say=quiet)["warnings"][0]

    one = gc.plan(points(GREENLAND), "gimp", say=quiet, mask_cell=200)
    fine = gc.plan(points(GREENLAND), "gimp", say=quiet, mask_cell=40)
    assert len(one["tiles"]) == 1 and one["sources"][0]["folder"] == "ice/gimp_2020_ice/90m/" and one["values"] == [1]
    assert len(fine["tiles"]) == 36 and all("/30m/" in t["path"] for t in fine["tiles"])
    server.files["/esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/ESA_WorldCover_10m_2021_v200_N72W042_Map.tif"] = b"x"
    ice = gc.plan(points(GREENLAND), "land_cover", say=quiet)
    assert ice["values"] == [70] and ice["sources"][0]["folder"] == "land_cover/esa_worldcover_2021/" and len(ice["tiles"]) == 1
    assert set(gc.ICE_CLASSES) == set(cover_catalog.AUTOMATIC)


def test_a_server_that_takes_no_token():
    """RGI 7: a stored token isn't enough, a user name and password are; the by-hand inventories say why a program can't get them."""
    def file(key, *at):
        found = gc.plan(points(*at), key, say=quiet)
        return fetch.File(found["tiles"][0]["path"], {"url": found["tiles"][0]["url"]}, found["sources"][0]["info"])
    rgi7 = file("rgi7", ALPS)
    assert rgi7.path == "ice/rgi_7.0/RGI2000-v7.0-G-11_central_europe.zip" and "user name and password, no token" in rgi7.by_hand
    accounts.store_token(EARTHDATA, jwt())
    assert "no token" in rgi7.by_hand and not file("gimp", GREENLAND).by_hand
    accounts.store(EARTHDATA, "me", "secret")
    assert rgi7.by_hand == ""
    assert "browser" in file("west_24k", RAINIER).by_hand


def test_alaska_in_other_years(monkeypatch, server, tmp_path):  # noqa: F811
    monkeypatch.setenv(dem_catalog.STAND_IN, server.url)
    base = "/noaadata.apps.nsidc.org/NOAA/G10040/"
    for name in ("overall_area/AK_2020_overall_glacier_covered_area", "overall_area/AK_1986_overall_glacier_covered_area", "debris_free_area/AK_2020_debris_free_area"):
        for end in ("shp", "shx", "dbf", "prj"):
            server.files[f"{base}{name}.{end}"] = b"x"
    newest, first, clean = (gc.plan(points(DENALI), say=quiet, **k) for k in ({}, {"year": "1986"}, {"debris": False}))
    assert [t["path"] for t in newest["tiles"]] == [f.path for f in fetch.parse(gc.us_states.ALASKA_ICE_ENTRY)[0].files]     # the files projects have already
    assert (newest["year"], first["year"]) == (2020, 1986) and first["tiles"][0]["path"] == "ice/alaska_glaciers_1986/AK_1986_overall_glacier_covered_area.shp"
    assert clean["tiles"][0]["path"].endswith("2020/AK_2020_debris_free_area.shp") and all("/debris_free_area/" in t["url"] for t in clean["tiles"])
    for at_, which, year in ((DENALI, "automatic", "1987"), (ALPS, "automatic", "2000"), (ALPS, "rgi6", "2000"), (GREENLAND, "gimp", "2015")):
        with pytest.raises(SystemExit, match=f"has no {year}"):
            gc.plan(points(at_), which, say=quiet, year=year)
    assert gc.plan(points(IOWA), say=quiet, year="2000")["tiles"] == []
    assert gc.choose("automatic", *points(GREENLAND), have=lambda p: True, year="2021") == "land_cover"
    g = Graph(tmp_path / "x")
    g.add("glacier_data", "found", provider="alaska", year="1987")
    assert any("every second year" in p for p in g.problems("found"))


def test_a_list_from_before_the_download_was_known(tmp_path):
    """A project whose SOURCES.md still has Alaska's files as by hand: with Glacier Data they download, checked against the size and sha256 listed."""
    old = "\n".join(ln for ln in gc.us_states.ALASKA_ICE_ENTRY.splitlines() if not ln.startswith("- url")).replace("- what:", "- login: NASA Earthdata\n- what:")
    (tmp_path / "SOURCES.md").write_text(old, encoding="utf-8")
    g = Graph(tmp_path)
    g.add("glacier_data", "found")
    g.save()
    assert all(f.by_hand for ds in fetch.listed_datasets(tmp_path) for f in ds.files)
    source, files = gc.alaska(2020)
    plan = {"sources": [source], "tiles": [{"path": p, "url": gc.alaska_url(p), "size": 7, "source": source["name"]} for p in files]}
    (tmp_path / "interim" / "found").mkdir(parents=True)
    (tmp_path / "interim" / "found" / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    listed = [f for ds in fetch.listed_datasets(tmp_path) for f in ds.files]
    assert len(listed) == 4 and not any(f.by_hand for f in listed) and listed[0].size == 52101844 and listed[0].sha256.startswith("1cdc3373")


def test_the_layer(tmp_path):
    """From a plan: the same glaciers as from the file itself; from a plan without files: an empty layer; both at once: refused. A layer from a
    source of its own keeps its signature when nothing is connected."""
    make_project(tmp_path, variant="veg")
    g = with_layers(tmp_path)
    add(g, "glaciers", "own", {"extents": "land"}, source="glaciers.gpkg", min_area_mm2=0.4)
    add(g, "glacier_data", "found", {"extents": "land"})
    add(g, "glaciers", "ice", {"data": "found", "extents": "land"}, min_area_mm2=0.4)
    g.save()
    out = run("tiler.core.graph", tmp_path)                                     # in the middle of the Pacific: none, nobody is asked
    assert "no glaciers in or near this map" in out and "none on this map, an empty layer" in out, out
    assert len(read(tmp_path, "ice", "glaciers.gpkg")) == 0 and len(read(tmp_path, "own", "glaciers.gpkg")) > 0

    shape = tmp_path / "shape"
    shape.mkdir()
    gpd.read_file(tmp_path / "glaciers.gpkg").to_crs(4326).to_file(shape / "11_rgi60_CentralEurope.shp")
    target = tmp_path / "sources" / "ice" / "rgi_6.0" / "11_rgi60_CentralEurope.zip"
    target.parent.mkdir(parents=True)
    with zipfile.ZipFile(target, "w") as z:
        for f in shape.iterdir():
            z.write(f, f.name)
    plan = {"version": 1, "provider": "rgi6", "values": None, "sources": [gc.RGI6], "warnings": [],
            "tiles": [{"path": "ice/rgi_6.0/11_rgi60_CentralEurope.zip", "url": "", "size": None, "source": "rgi6"}]}
    (tmp_path / "interim" / "found" / "plan.json").write_text(json.dumps(plan), encoding="utf-8")        # as if Glacier Data had found it
    assert {s["node"]: s["state"] for s in status(Graph.load(tmp_path))}["ice"] == "outdated"
    run("tiler.core.graph", tmp_path, "--to", "ice")
    own, ice = (read(tmp_path, n, "glaciers.gpkg").union_all() for n in ("own", "ice"))
    assert own.symmetric_difference(ice).area < 1e-4 * own.area                  # there and back through degrees

    g = Graph.load(tmp_path)
    g.set("ice", "source", "glaciers.gpkg")
    assert "both input data and Source" in g.problems("ice")[0]
    g.disconnect("found", "ice", "data")
    assert g.problems("ice") == []
    g.set("ice", "source", "")
    assert "one of them is needed" in g.problems("ice")[0]


def test_tiles_of_a_map_without_glaciers(tmp_path):
    """An empty layer goes through painting and building like any other."""
    make_project(tmp_path, variant="veg")
    from test_graph import synthetic_graph
    g = synthetic_graph(tmp_path, margin_mm=4.0)
    add(g, "glacier_data", "found", {"extents": "land"})
    add(g, "glaciers", "ice", {"data": "found", "extents": "land"})
    add(g, "tile_grid", "grid", {})
    add(g, "paint", "paint", {"layers": ["ice"]})
    add(g, "build_tiles", "tiles", {"heights": "dem", "mapped_land": "land", "paint": "paint", "grid": "grid"})
    g.save()
    run("tiler.core.graph", tmp_path)
    assert list((tmp_path / "interim" / "tiles" / "meshes").glob("tile_*.npz"))


def test_custom_region(tmp_path):
    for name, (lon, lat), wanted in (("alps", ALPS, True), ("iowa", IOWA, False), ("ice_sheet", GREENLAND, True)):
        path = tmp_path / f"{name}.gpkg"
        gpd.GeoDataFrame(geometry=[box(lon - 0.1, lat - 0.1, lon + 0.1, lat + 0.1)], crs=4326).to_file(path)
        g = custom_region.graph(tmp_path / name, path, 200)
        assert ("glacier_data" in g.ids and g.links("ice")["data"] == ["glacier_data"]) == wanted
