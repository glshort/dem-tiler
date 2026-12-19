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
    regs = water_catalog.regions(INDEX)
    within = water_catalog.inside(regs, np.asarray(lon, float), np.asarray(lat, float))
    kind, states = water_catalog.choose(which, regs, within)
    return kind, states, [r.id for r in water_catalog.osm_regions(regs, within)[0]]


def test_the_provider_and_files():
    assert pick([-93.6, -92], [42.0, 41.5])[:2] == ("nhd", ["IA"])                    # Ames: one state
    assert pick([-96.5, -95.5], [41.5, 41.5])[:2] == ("nhd", ["IA", "NE"])           # over the state line: both files
    assert pick([-96.0], [41.5])[:2] == ("nhd", ["IA", "NE"])                         # in both outlines
    assert pick([-83.0], [42.3])[0] == "osm"                                          # Detroit / Windsor: also in Ontario's outline
    assert pick([-83.0, -93.0], [42.3, 42.0])[0] == "osm"                             # one point abroad: OSM for all
    assert pick([-120.0], [38.0])[2] == ["norcal"]                                    # the smallest region with a file
    assert pick([-120.0], [37.05])[2] == ["norcal", "socal"]                          # where two overlap, both
    assert pick([2.0, 7.0], [5.0, 5.0])[2] == ["testland", "testland/east"]           # west: only the country has it; east: its part
    assert pick([-93.6], [42.0], "osm")[:3] == ("osm", None, ["us/iowa"])
    with pytest.raises(SystemExit, match="not all in the US"):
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
    assert "OpenStreetMap water (Geofabrik extracts): 1 files" in out, out
    plan = json.loads((tmp_path / "interim" / "water_plan.json").read_text(encoding="utf-8"))
    assert plan["provider"] == "osm" and [t["path"] for t in plan["tiles"]] == ["water/osm/isle-latest-free.shp.zip"]
    assert (tmp_path / "sources" / plan["tiles"][0]["path"]).read_bytes() == server.files[url]
    assert abs(area(tmp_path / "interim" / "water_mask.gpkg") / before - 1) < 0.01             # the bay is filtered out as before

    server.asked.clear()
    status = run("tiler.core.prep_inputs", prep, "--status")
    assert "Collect surface water: up to date" in status and "Surface water: up to date" in status and not server.asked, status
    set_line(prep, "WATER_SOURCE", '"lakes.gpkg"')
    assert "Collect surface water: not used: surface water has a source of its own" in run("tiler.core.prep_inputs", prep, "--status")
