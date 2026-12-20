"""The stage "Collect surface water": which provider and files are picked, and the whole way on the synthetic map, with a server on this computer
standing in for Geofabrik."""
import io
import json
import zipfile

import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import box, mapping

from synthetic import make_project
from test_fetch import server  # noqa: F401  (a fixture)
from test_pipeline import run
from test_sources import set_line
from tiler.core import dem_catalog, water_catalog

SHP = "https://download.geofabrik.de/{}-latest-free.shp.zip"


def region(id_, geometry, parent=None, shp=True, country=None, subdivision=None):
    p = {"id": id_, "name": id_.split("/")[-1].title(), "parent": parent, "urls": {"shp": SHP.format(id_)} if shp else {}}
    if country:
        p["iso3166-1:alpha2"] = [country]
    if subdivision:
        p["iso3166-2"] = [subdivision]
    return {"type": "Feature", "properties": p, "geometry": mapping(geometry)}


# Iowa and Nebraska meet at 96 W here; Michigan and Ontario overlap (Geofabrik's outlines reach past the border); California has only parts with files
INDEX = {"type": "FeatureCollection", "features": [
    region("north-america", box(-170, 10, -50, 80), shp=False),
    region("us", box(-125, 25, -66, 49), "north-america", shp=False, country="US"),
    region("us/iowa", box(-96.1, 40.4, -90.1, 43.5), "us", subdivision="US-IA"),
    region("us/nebraska", box(-104, 40, -95.9, 43), "us", subdivision="US-NE"),
    region("us/michigan", box(-90, 41.7, -82.1, 48), "us", subdivision="US-MI"),
    region("canada", box(-141, 48, -52, 83).union(box(-83.2, 41.6, -52, 48)), "north-america", shp=False, country="CA"),
    region("canada/ontario", box(-95, 48, -74, 57).union(box(-83.2, 41.6, -74, 48)), "canada", subdivision="CA-ON"),
    region("us/california", box(-124.5, 32.5, -114, 42), "us", shp=False, subdivision="US-CA"),
    region("norcal", box(-124.5, 37, -114, 42), "us/california"),
    region("socal", box(-124.5, 32.5, -114, 37.1), "us/california"),
    region("testland", box(0, 0, 10, 10), country="TL"),
    region("testland/east", box(5, 0, 10, 10), "testland"),
]}


def pick(lon, lat, which="automatic"):
    """(NHD states, OSM wanted at each point, OSM regions for all the points)."""
    regs = water_catalog.regions(INDEX)
    within = water_catalog.inside(regs, np.asarray(lon, float), np.asarray(lat, float))
    states, osm = water_catalog.choose(which, regs, within)
    return states, osm.tolist(), [r.id for r in water_catalog.osm_regions(regs, within)[0]]


def test_the_provider_and_files():
    assert pick([-93.6, -92], [42.0, 41.5])[:2] == (["IA"], [False, False])          # Ames: one state
    assert pick([-96.5, -95.5], [41.5, 41.5])[:2] == (["IA", "NE"], [False, False])  # over the state line: both files
    assert pick([-96.0], [41.5])[:2] == (["IA", "NE"], [False])                       # in both outlines
    assert pick([-83.0], [42.3])[:2] == (["MI"], [True])                              # Detroit / Windsor: also in Ontario's outline: both
    assert pick([-80.0, -93.0], [45.0, 42.0])[:2] == (["IA"], [True, False])          # one point abroad: OSM there only
    assert pick([-120.0], [38.0])[2] == ["norcal"]                                    # the smallest region with a file
    assert pick([-120.0], [37.05])[2] == ["norcal", "socal"]                          # where two overlap, both
    assert pick([2.0, 7.0], [5.0, 5.0])[:2] == ([], [True, True])                     # no US state: OSM alone
    assert pick([2.0, 7.0], [5.0, 5.0])[2] == ["testland", "testland/east"]           # west: only the country has it; east: its part
    assert pick([-93.6], [42.0], "osm") == ([], [True], ["us/iowa"])
    assert pick([-80.0, -93.0], [45.0, 42.0], "nhd")[:2] == (["IA"], [True, False])   # nhd named: OSM beyond the US all the same
    with pytest.raises(SystemExit, match="no part of this map is in a US state"):
        pick([2.0], [5.0], "nhd")
    regs = water_catalog.regions(INDEX)
    assert water_catalog.osm_regions(regs, water_catalog.inside(regs, [100.0], [0.0]))[1] == 1.0       # nothing holds it


def test_plan(monkeypatch, server):
    monkeypatch.setenv(dem_catalog.STAND_IN, server.url)
    server.files["/download.geofabrik.de/index-v1.json"] = json.dumps(INDEX).encode()
    server.files["/prd-tnm.s3.amazonaws.com/StagedProducts/Hydrography/NHD/State/GPKG/NHD_H_Iowa_State_GPKG.zip"] = b"x" * 10
    found = water_catalog.plan((np.array([-93.6]), np.array([42.0])), "automatic", say=lambda *a: None)
    assert found["provider"] == "nhd" and found["layer"] == ["NHDWaterbody", "NHDArea"] and found["inner"] == ""
    assert [(t["path"], t["size"]) for t in found["tiles"]] == [("water/nhd/NHD_H_Iowa_State_GPKG.zip", 10)] and not found["warnings"]
    server.files["/download.geofabrik.de/us/iowa-latest-free.shp.zip"] = b"y" * 5
    found = water_catalog.plan((np.array([-93.6]), np.array([42.0])), "osm", say=lambda *a: None)
    assert found["provider"] == "osm" and found["inner"] == "gis_osm_water_a_free_1.shp" and "fclass" in found["where"]
    assert [t["path"] for t in found["tiles"]] == ["water/osm/us/iowa-latest-free.shp.zip"]


def test_plan_across_the_border(monkeypatch, server):
    """Michigan and Ontario: NHD for Michigan, Ontario's extract for the rest, Michigan's extract not at all; each with its own layer and filter."""
    monkeypatch.setenv(dem_catalog.STAND_IN, server.url)
    server.files["/download.geofabrik.de/index-v1.json"] = json.dumps(INDEX).encode()
    server.files["/prd-tnm.s3.amazonaws.com/StagedProducts/Hydrography/NHD/State/GPKG/NHD_H_Michigan_State_GPKG.zip"] = b"x" * 10
    server.files["/download.geofabrik.de/canada/ontario-latest-free.shp.zip"] = b"y" * 5
    server.files["/download.geofabrik.de/us/michigan-latest-free.shp.zip"] = b"z" * 5
    for which in ("automatic", "nhd"):
        found = water_catalog.plan((np.array([-85.0, -83.0, -80.0]), np.array([44.0, 42.3, 45.0])), which, say=lambda *a: None)
        assert found["provider"] == "nhd+osm" and not found["warnings"], found
        assert [(t["path"], t["source"]) for t in found["tiles"]] == [("water/nhd/NHD_H_Michigan_State_GPKG.zip", "nhd"),
                                                                      ("water/osm/canada/ontario-latest-free.shp.zip", "osm")]
        assert water_catalog.polygon_groups(found) == [("nhd", ["NHDWaterbody", "NHDArea"], "FType IN (390, 436, 460)", ""),
                                                       ("osm", None, "fclass IN ('water', 'reservoir', 'river')", "gis_osm_water_a_free_1.shp")]
        assert water_catalog.detail_of(found) == 12.0


def osm_zip(folder):
    """The synthetic map's lakes as a Geofabrik shapefile zip: its water layer, with OpenStreetMap's fclass."""
    lakes = gpd.read_file(folder / "lakes.gpkg")
    lakes["fclass"] = lakes["kind"].map({"Lake": "water", "River": "river", "Bay": "bay"})
    out = folder / "osm"
    out.mkdir()
    lakes[["fclass", "geometry"]].to_crs(4326).to_file(out / "gis_osm_water_a_free_1.shp")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for f in out.iterdir():
            z.write(f, f.name)
    return buffer.getvalue()


def test_two_kinds_of_file_side_by_side(tmp_path):
    """A plan with NHD and OpenStreetMap: each file read with its own layer and filter, the water of both taken."""
    _, prep = make_project(tmp_path, variant="veg")
    run("tiler.core.prep_inputs", prep)
    interim = tmp_path / "interim"
    before = area(interim / "water_mask.gpkg")
    lakes = gpd.read_file(tmp_path / "lakes.gpkg").reset_index(drop=True)
    half = lakes.index % 2 == 0
    nhd = lakes[half].assign(FType=lakes[half]["kind"].map({"Lake": 390, "River": 460, "Bay": 999}))[["FType", "geometry"]]
    folder = tmp_path / "sources" / "water"
    (folder / "nhd").mkdir(parents=True)
    nhd.to_file(folder / "nhd" / "state.gpkg", layer="NHDWaterbody")
    nhd.iloc[:0].to_file(folder / "nhd" / "state.gpkg", layer="NHDArea")
    (folder / "osm").mkdir()
    rest = tmp_path / "rest"
    rest.mkdir()
    lakes[~half].to_file(rest / "lakes.gpkg")
    (folder / "osm" / "region.shp.zip").write_bytes(osm_zip(rest))
    plan = {"version": 2, "provider": "nhd+osm", "layer": None, "where": None, "inner": "",
            "polygons": [{k: s[k] for k in ("name", "layer", "where", "inner")} for s in (water_catalog.NHD, water_catalog.OSM)],
            "sources": [{k: s[k] for k in ("name", "label", "folder", "info")} for s in (water_catalog.NHD, water_catalog.OSM)], "warnings": [],
            "tiles": [{"path": "water/nhd/state.gpkg", "url": "", "size": None, "source": "nhd"},
                      {"path": "water/osm/region.shp.zip", "url": "", "size": None, "source": "osm"}]}
    (interim / "water_plan.json").write_text(json.dumps(plan), encoding="utf-8")
    set_line(prep, "WATER_SOURCE", '""')
    set_line(prep, "WATER_WHERE", '""')
    prep.write_text(prep.read_text(encoding="utf-8") + '[water_collect]\nWATER_PROVIDER = "automatic"\n', encoding="utf-8")
    out = run("tiler.core.prep_inputs", prep, "--only", "water")
    assert "Surface water from state.gpkg and gis_osm_water_a_free_1.shp" in out, out
    assert abs(area(interim / "water_mask.gpkg") / before - 1) < 0.01          # all the lakes, the bay filtered out in either half


def area(path):
    return gpd.read_file(path).to_crs(3338).area.sum() / 1e6


def test_collected_and_used(tmp_path, server, monkeypatch):
    """The plan names the one extract that holds the island; the water comes out as from the map's own lake file."""
    monkeypatch.setenv(dem_catalog.STAND_IN, server.url)
    _, prep = make_project(tmp_path, variant="veg")
    run("tiler.core.prep_inputs", prep)
    before = area(tmp_path / "interim" / "water_mask.gpkg")
    index = {"type": "FeatureCollection", "features": [region("isle", box(-170, 40, -140, 60), country="XI")]}
    server.files["/download.geofabrik.de/index-v1.json"] = json.dumps(index).encode()
    url = "/download.geofabrik.de/isle-latest-free.shp.zip"
    server.files[url] = osm_zip(tmp_path)
    set_line(prep, "WATER_SOURCE", '""')
    set_line(prep, "WATER_WHERE", '""')
    prep.write_text(prep.read_text(encoding="utf-8") + '[water_collect]\nWATER_PROVIDER = "automatic"\n', encoding="utf-8")

    status = run("tiler.core.prep_inputs", prep, "--status")
    assert "Collect surface water: not run yet" in status and "Surface water: waiting for Collect surface water" in status and not server.asked, status
    out = run("tiler.core.prep_inputs", prep)
    assert "OpenStreetMap water (Geofabrik extracts): 1 file," in out, out
    plan = json.loads((tmp_path / "interim" / "water_plan.json").read_text(encoding="utf-8"))
    assert plan["provider"] == "osm" and [t["path"] for t in plan["tiles"]] == ["water/osm/isle-latest-free.shp.zip"]
    assert (tmp_path / "sources" / plan["tiles"][0]["path"]).read_bytes() == server.files[url]
    assert abs(area(tmp_path / "interim" / "water_mask.gpkg") / before - 1) < 0.01             # the bay is filtered out as before

    server.asked.clear()
    status = run("tiler.core.prep_inputs", prep, "--status")
    assert "Collect surface water: up to date" in status and "Surface water: up to date" in status and not server.asked, status
    set_line(prep, "WATER_SOURCE", '"lakes.gpkg"')
    assert "Collect surface water: not used: surface water has a source of its own" in run("tiler.core.prep_inputs", prep, "--status")
