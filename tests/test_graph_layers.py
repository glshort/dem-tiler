"""The nodes for unmapped land, data, layers, tile grid, connectors, holes and files, against the prep stages.

DEM_TILER_COMPARE = a checkout of `main`, which still has the stages: without it the comparisons are skipped."""
import json
import os
import subprocess
import sys
import time

import geopandas as gpd
import pytest
from shapely.geometry import LineString, box

from synthetic import CENTRE, CRS, ROOT, W_M, make_project
from test_cover_collect import worldcover_tile
from test_fetch import server  # noqa: F401  (a fixture)
from test_graph import same_raster, synthetic_graph
from synthetic import in_main, run
from test_water_collect import osm_zip, region
from tiler.core import archive, dem_catalog, fetch, prep_tools
from tiler.core.graph import Graph
from tiler.core.nodes.base import MENUS, REGISTRY
from tiler.core.nodes.cover import fill_classes
from tiler.core.runner import status

def stages(folder, tables, only, **project):
    """Runs prep stages on the map of a graph that has been run: its border, and `tables` (TOML text) as their settings."""
    interim = folder / "interim"
    (interim / "outer_border.gpkg").write_bytes((interim / "border" / "outer_border.gpkg").read_bytes())
    build = folder / "project.toml"
    lines = build.read_text(encoding="utf-8").splitlines()
    for key, value in {"BORDER_PATH": "interim/outer_border.gpkg", "OVERHANG_PATH": "", **project}.items():
        assert any(ln.startswith(f"{key} = ") for ln in lines), key
        lines = [f"{key} = {json.dumps(value)}" if ln.startswith(f"{key} = ") else ln for ln in lines]
    build.write_text("\n".join(lines) + "\n", encoding="utf-8")
    general = '[general]\nBUILD_CONFIG = "project.toml"\nINTERIM_FOLDER = "interim"\nVERBOSE = false\n' \
              '[land_mask]\nLAND_SOURCE = "land_source.gpkg"\nLAND_MIN_ISLAND_KM2 = 0.0\nLAND_FILL_HOLES_KM2 = 0.0\nLAND_CLIP_PAD_KM = 20.0\n' \
              '[dem]\nDEM_SOURCES = ["dem_source.tif"]\nDEM_RESAMPLING = "average"\nDEM_FILL_MAX_DIST_KM = 5.0\nDEM_FILL_SMOOTHING = 0\n'
    (folder / "prep.toml").write_text(general + tables, encoding="utf-8")
    away = folder / "graph.away"
    os.rename(folder / "graph.toml", away)                             # as `main` sees it
    try:
        r = in_main("tiler.core.prep_inputs", folder / "prep.toml", "--only", only)
    finally:
        os.rename(away, folder / "graph.toml")
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


def same(folder, *pairs):
    for old, new in pairs:
        old, new = folder / "interim" / old, folder / "interim" / new
        if old.suffix == ".tif":
            assert same_raster(old, new), new
        else:
            old, made = gpd.read_file(old), gpd.read_file(new)         # everything but the layer's name
            assert len(made), f"{new} is empty: nothing was compared"
            assert list(old.geometry.to_wkb()) == list(made.geometry.to_wkb()) and old.crs == made.crs, new
            assert old.drop(columns="geometry").equals(made.drop(columns="geometry")), new


def with_layers(folder, **border):
    """The basic graph without heights."""
    g = synthetic_graph(folder, **{"margin_mm": 4.0, **border})
    g.remove("dem")
    g.remove("heights")
    return g


def add(g, type_, name, links, **settings):
    g.add(type_, name, **settings)
    for name_in, sources in links.items():
        for s in [sources] if isinstance(sources, str) else sources:
            g.connect(s, name, name_in)
    return name


def toml(section, **values):
    return f"[{section}]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in values.items())


SIZES = {"res_mm": 0.2, "min_patch_mm2": 0.8, "close_gaps_mm": 0.4, "grow_mm": 0.2, "fill_holes_mm2": 12.0, "min_piece_mm2": 0.5}


# ---------------------------------------------------------------- against the stages
@pytest.mark.parametrize("sizes", [SIZES, {}], ids=["own sizes", "from the nozzle"])
def test_layers_like_the_stages(tmp_path, sizes):
    """All five layers, on the map's land and on the land beyond it (connected to some of them only)."""
    make_project(tmp_path, variant="veg")
    rivers = [LineString([(CENTRE[0] - 9_000, CENTRE[1] + 6_000), (CENTRE[0], CENTRE[1] + 7_000)]), LineString([(CENTRE[0], CENTRE[1] + 7_000), (CENTRE[0] + 5_000, CENTRE[1] + 14_000)]),
              LineString([(CENTRE[0], CENTRE[1] - 6_000), (CENTRE[0] + 300, CENTRE[1] - 6_000)])]
    gpd.GeoDataFrame({"flow": [5, 5, 5]}, geometry=rivers, crs=CRS).to_file(tmp_path / "rivers.gpkg")
    g = with_layers(tmp_path, margin_mm=8.0)
    add(g, "unmapped_land", "beyond", {"mapped_land": "land"}, source="neighbour.gpkg", where="name = 'neighbour'", min_island_km2=1.0)
    add(g, "cover_data", "cover", {"extents": "land"}, files=["land_cover.tif"])
    add(g, "water_data", "lakes", {"extents": "land"}, files="lakes.gpkg", where="kind IN ('Lake', 'River')")
    both = ["land", "beyond"]
    add(g, "all_vegetation", "veg", {"data": "cover", "extents": both}, classes=[1, 2], **sizes)
    add(g, "forest", "trees", {"data": "cover", "extents": "land"}, classes=[1], smooth_passes=2, **sizes)
    add(g, "cropland", "fields", {"data": "cover", "extents": "land"}, classes=[9], **sizes)
    ice = {"min_area_mm2": 0.4, "close_gaps_mm": 0.1} if sizes else {}
    water = {"min_source_mm2": 2.0, "close_gaps_mm": 0.2, "min_area_mm2": 4.0, "fill_holes_mm2": 4.0, "grow_mm": 0.1, "min_width_mm": 0.5, "min_land_mm": 0.3,
             "lines_width_mm": 0.4, "lines_min_length_mm": 5.0} if sizes else {}
    add(g, "glaciers", "ice", {"extents": both}, source="glaciers.gpkg", **ice)
    add(g, "surface_water", "water", {"data": "lakes", "extents": both}, rivers="rivers.gpkg", rivers_where="flow = 5", **water)
    g.save()
    out = run("tiler.core.graph", tmp_path)
    assert "12 of 12 nodes run" in out and "[water] " in out, out

    def keys(pre, own):
        return {f"{pre}_{k.upper()}": v for k, v in own.items()}
    nothing = {k: "" for k in SIZES}
    tables = toml("unmapped", UNMAPPED_SOURCE="neighbour.gpkg", UNMAPPED_WHERE="name = 'neighbour'", UNMAPPED_MIN_ISLAND_KM2=1.0)
    for section, pre, classes, passes in (("all_veg", "ALL_VEG", [1, 2], 2), ("forest", "FOREST", [1], 2), ("crops", "CROPS", [9], 2)):
        tables += toml(section, **keys(pre, {"source": "land_cover.tif", "classes": classes, "min_cover": 0.5, "smooth_passes": passes, **(sizes or nothing)}))
    tables += toml("ice", ICE_SOURCE="glaciers.gpkg", **keys("ICE", ice or {"min_area_mm2": "", "close_gaps_mm": ""}))
    tables += toml("water", WATER_SOURCE="lakes.gpkg", WATER_WHERE="kind IN ('Lake', 'River')", WATER_LINES_SOURCE="rivers.gpkg", WATER_LINES_WHERE="flow = 5",
                   **keys("WATER", water or {k: "" for k in ("min_source_mm2", "close_gaps_mm", "min_area_mm2", "fill_holes_mm2", "grow_mm", "min_width_mm",
                                                             "min_land_mm", "lines_width_mm", "lines_min_length_mm")}))
    paths = {"UNMAPPED_PATH": "interim/unmapped_mask.gpkg", "CROPS_PATH": "interim/crops_mask.gpkg", "ALL_VEG_IN_UNMAPPED": True, "ICE_IN_UNMAPPED": True,
             "WATER_IN_UNMAPPED": True}
    stages(tmp_path, tables, "land_mask,unmapped,all_veg,forest,crops,ice,water", **paths)
    same(tmp_path, ("unmapped_mask.gpkg", "beyond/unmapped_land.gpkg"), ("all_veg_mask.gpkg", "veg/all_vegetation.gpkg"), ("all_veg_cover.tif", "veg/cover.tif"),
         ("forest_mask.gpkg", "trees/forest.gpkg"), ("crops_mask.gpkg", "fields/cropland.gpkg"), ("ice_mask.gpkg", "ice/glaciers.gpkg"),
         ("water_mask.gpkg", "water/surface_water.gpkg"))
    assert "0 of 12 nodes run" in run("tiler.core.graph", tmp_path)

    # a colour is the business of what paints it: the layer needn't run again
    g = Graph.load(tmp_path)
    g.set("trees", "filament", 9)
    g.save()
    state = {s["node"]: s["state"] for s in status(g)}
    assert set(state.values()) == {"current"} and g.layer("trees").filament == 9 and g.layer("trees").path.endswith("forest.gpkg")
    g.set("trees", "grow_mm", 0.3)
    assert {s["node"]: s["state"] for s in status(g)}["trees"] == "outdated"


def test_layers_of_the_same_kind_and_joined_crops(tmp_path):
    make_project(tmp_path, variant="veg")
    g = with_layers(tmp_path)
    add(g, "cover_data", "cover", {"extents": "land"}, files=["land_cover.tif"])
    add(g, "forest", "fine", {"data": "cover", "extents": "land"}, classes=[1], res_mm=0.2)
    add(g, "forest", "coarse", {"data": "cover", "extents": "land"}, classes=[1], res_mm=2.0)
    add(g, "forest", "none", {"data": "cover", "extents": "land"})
    g.save()
    out = subprocess.run([sys.executable, "-m", "tiler.core.graph", str(tmp_path)], cwd=ROOT, capture_output=True, text=True, encoding="utf-8").stdout
    assert "say nothing about their classes: set Classes" in out, out
    interim = tmp_path / "interim"
    assert prep_tools.content_id(interim / "fine" / "forest.gpkg") != prep_tools.content_id(interim / "coarse" / "forest.gpkg")

    # a plan with roles: cropland is vegetation, unless a Cropland node on the same data takes it
    g.set("cover", "files", [])
    add(g, "all_vegetation", "veg", {"data": "cover", "extents": "land"})
    plan = {"provider": "x", "roles": {"forest": [1], "all_veg": [2], "crops": [3]}, "sources": [{"name": "x", "label": "X", "folder": "land_cover/x/"}],
            "tiles": [], "warnings": []}
    (interim / "cover" / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    g.save()

    def classes():
        ctx = g.ctx("veg")
        ctx.inputs = {"data": str(interim / "cover" / "plan.json")}
        return g.kind("veg").picked(ctx)[1]
    assert classes() == [2, 3]
    add(g, "cropland", "fields", {"extents": "land"})
    assert classes() == [2, 3]
    g.connect("cover", "fields", "data")
    assert classes() == [2]
    g.set("fields", "muted", True)
    assert classes() == [2, 3]

    # the numbers are written into the layers, and follow the data until the user changes them; an empty list stays empty: nothing counts
    def written():
        fill_classes(g)
        return {i: (g.raw(i).get("classes"), g.raw(i).get("classes_from")) for i in ("veg", "fields", "none")}
    assert written() == {"veg": ([2, 3], "x with cropland"), "fields": ([3], "x"), "none": ([1], "x")} and not fill_classes(g)
    assert g.raw("fine")["classes"] == [1] and g.problems("veg") == []
    g.set("fields", "muted", False)
    assert written()["veg"] == ([2], "x")
    g.set("none", "classes", [])
    g.set("fields", "classes", [3, 4])
    plan["sources"][0]["name"], plan["roles"] = "y", {"forest": [10], "all_veg": [20], "crops": [30]}
    (interim / "cover" / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    assert classes() == [20]                                           # at once, also before it is written
    assert written() == {"veg": ([20], "y"), "fields": ([3, 4], None), "none": ([], None)}
    assert g.kind("none").picked(g.ctx("none"))[1] == []
    g.set("none", "classes", None)
    assert written()["none"] == ([10], "y")


def test_no_classes_is_an_empty_layer(tmp_path):
    make_project(tmp_path, variant="veg")
    g = with_layers(tmp_path)
    add(g, "cover_data", "cover", {"extents": "land"}, files=["land_cover.tif"])
    add(g, "forest", "trees", {"data": "cover", "extents": "land"}, classes=[])
    g.save()
    assert "classes = []" in g.text
    run("tiler.core.graph", tmp_path)
    assert len(gpd.read_file(tmp_path / "interim" / "trees" / "forest.gpkg")) == 0


def test_data_found_and_downloaded(tmp_path, server, monkeypatch):  # noqa: F811
    """Land cover and water: the plans, downloads and layers as from the stages; the archive knows whose the files are; --status asks nobody."""
    monkeypatch.setenv(dem_catalog.STAND_IN, server.url)
    project = tmp_path / "Projects" / "map"
    make_project(project, variant="veg")
    cover_url = "/esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/ESA_WorldCover_10m_2021_v200_N48W156_Map.tif"
    server.files[cover_url] = worldcover_tile(project, 48, -156)
    index = {"type": "FeatureCollection", "features": [region("isle", box(-170, 40, -140, 60), country="XI")]}
    server.files["/download.geofabrik.de/index-v1.json"] = json.dumps(index).encode()
    water_url = "/download.geofabrik.de/isle-latest-free.shp.zip"
    server.files[water_url] = osm_zip(project)
    g = with_layers(project)
    add(g, "cover_data", "cover", {"extents": "land"})
    add(g, "water_data", "lakes", {"extents": "land"})
    add(g, "all_vegetation", "veg", {"data": "cover", "extents": "land"})
    add(g, "forest", "trees", {"data": "cover", "extents": "land"})
    add(g, "surface_water", "water", {"data": "lakes", "extents": "land"})
    g.save()
    run("tiler.core.graph", project, "--status")
    assert not server.asked
    out = run("tiler.core.graph", project)
    assert "ESA WorldCover 2021: 1 files" in out and "OpenStreetMap water (Geofabrik extracts): 1 file," in out, out
    shared, paths = tmp_path / "sources", ["land_cover/esa_worldcover_2021/ESA_WorldCover_10m_2021_v200_N48W156_Map.tif", "water/osm/isle-latest-free.shp.zip"]
    assert [(shared / p).read_bytes() for p in paths] == [server.files[cover_url], server.files[water_url]]

    size = {k: "" for k in SIZES}
    tables = toml("cover_collect", COVER_PROVIDER="automatic", COVER_YEAR="latest") + toml("water_collect", WATER_PROVIDER="automatic", WATER_EXTRA="automatic")
    for section, pre, passes in (("all_veg", "ALL_VEG", 2), ("forest", "FOREST", 3)):
        tables += toml(section, **{f"{pre}_{k.upper()}": v for k, v in {"source": "", "classes": [], "min_cover": 0.5, "smooth_passes": passes, **size}.items()})
    tables += toml("water", WATER_SOURCE="", WATER_MIN_SOURCE_MM2="", WATER_CLOSE_GAPS_MM="", WATER_MIN_AREA_MM2="", WATER_FILL_HOLES_MM2="", WATER_GROW_MM="",
                   WATER_MIN_WIDTH_MM="", WATER_MIN_LAND_MM="")
    stages(project, tables, "land_mask,cover_collect,all_veg,forest,water_collect,water")
    interim = project / "interim"
    for old, new in (("cover_plan.json", "cover/plan.json"), ("water_plan.json", "lakes/plan.json")):
        old, new = (json.loads((interim / p).read_text(encoding="utf-8")) for p in (old, new))
        assert old["tiles"] == new["tiles"] and old["sources"] == new["sources"]
    # cropland: the stage plans it into the vegetation, the node adds it there itself
    same(project, ("forest_mask.gpkg", "trees/forest.gpkg"), ("all_veg_mask.gpkg", "veg/all_vegetation.gpkg"), ("water_mask.gpkg", "water/surface_water.gpkg"))
    for f in ("prep.toml", "project.toml", "interim/cover_plan.json", "interim/water_plan.json"):
        (project / f).unlink()

    g.disconnect("cover", "veg", "data")                               # unconnected: still this project's
    g.disconnect("cover", "trees", "data")
    g.save()
    entries = archive.inventory(shared, tmp_path / "Projects")
    assert [[e.used_by for e in entries if p in e.files] for p in paths] == [[["map"]], [["map"]]] and not archive.unused(entries)
    assert {f.path for ds in fetch.listed_datasets(project) for f in ds.files} >= set(paths)
    assert [[there for _, there, _ in g.kind(i).areas(g.ctx(i))] for i in ("cover", "lakes")] == [[True], [True]]

    server.asked.clear()
    (shared / paths[1]).unlink()                                       # gone: got again, nothing searched
    seen = {s["node"]: s["text"] for s in status(g)}
    assert "1 file to download" in seen["lakes"] and not server.asked, seen
    run("tiler.core.graph", project, "--to", "water")
    assert (shared / paths[1]).is_file()


@pytest.mark.parametrize("lines", ["latlon", "rectangular"])
def test_tiles_like_the_stages(tmp_path, lines):
    """Grid, connectors, holes and layout border on a map of several plates."""
    make_project(tmp_path, overrides={"print": {"PRINT_SIZE_MM": 500.0}, "paths": {"BOWTIES_PATH": "interim/bowties.gpkg", "MOUNT_POINTS_PATH": "interim/mount_points.gpkg"}})
    g = with_layers(tmp_path)
    g.set("print", "size_mm", 500.0)
    add(g, "tile_grid", "grid", {}, lines=lines)
    add(g, "connectors", "keys", {"grid": "grid"}, width_mm=16.0, waist_mm=12.0)
    add(g, "mounting_holes", "holes", {"grid": "grid", "connectors": "keys"}, edge_mm=20.0)
    add(g, "layout_border", "sheet", {}, setback_mm=5.0)
    g.save()
    out = run("tiler.core.graph", tmp_path)
    assert "8 of 8 nodes run" in out and "does not fit" not in out, out
    tables = toml("tile_grid", GRID_LINES=lines, GRID_TILE_MARGIN_MM=5.0, GRID_JOIN_BELOW_PERCENT=10.0) \
        + toml("bowties", BOWTIE_WIDTH_MM=16.0, BOWTIE_WAIST_MM=12.0, BOWTIE_LENGTH_MM=20.0, BOWTIE_WALL_MM=3.0) \
        + toml("mount_points", MOUNT_EDGE_MM=20.0, MOUNT_OVERHANG_MM=40.0) + toml("layout_border", LAYOUT_SETBACK_MM=5.0)
    stages(tmp_path, tables, "land_mask,tile_grid,bowties,mount_points,layout_border", GRID_PATH="interim/tile_grid.gpkg",
           OVERHANG_PATH="interim/layout_border.gpkg", BAMBU_TEMPLATE_3MF="")
    same(tmp_path, ("tile_grid.gpkg", "grid/tile_grid.gpkg"), ("bowties.gpkg", "keys/connectors.gpkg"), ("mount_points.gpkg", "holes/mounting_holes.gpkg"),
         ("layout_border.gpkg", "sheet/layout_border.gpkg"))
    grid = gpd.read_file(tmp_path / "interim" / "grid" / "tile_grid.gpkg")
    assert len(grid) > 3 and "tile_id" in grid


def test_land_around_an_own_source(tmp_path):
    """The Region node's neighbours are Unmapped Land's source, too: the same result as with them set there; without any land around, nodes after it go on."""
    make_project(tmp_path, variant="veg")
    g = with_layers(tmp_path, margin_mm=8.0)
    add(g, "unmapped_land", "own", {"mapped_land": "land"}, source="neighbour.gpkg", where="name = 'neighbour'")
    add(g, "unmapped_land", "auto", {"mapped_land": "land"})
    g.save()
    assert "none known for the region" in {s["node"]: s for s in status(g)}["auto"]["text"]
    g.set("region", "neighbours", "neighbour.gpkg")
    g.set("region", "neighbours_where", "name = 'neighbour'")
    g.save()
    run("tiler.core.graph", tmp_path)
    same(tmp_path, ("own/unmapped_land.gpkg", "auto/unmapped_land.gpkg"))
    g.set("border", "margin_mm", 0.0)
    add(g, "cover_data", "cover", {"extents": ["land", "auto"]}, files=["land_cover.tif"])
    add(g, "forest", "trees", {"data": "cover", "extents": ["land", "auto"]}, classes=[1])
    g.save()
    out = run("tiler.core.graph", tmp_path)
    assert "Coast margin (0 = the map ends at its own land)" in out and {s["state"] for s in status(g)} == {"current"}, out


def test_a_grid_edited_by_hand(tmp_path):
    """What fits, for the map; another printer puts the grid out of date; an edited one is kept, and what follows is made for it."""
    make_project(tmp_path)
    g = with_layers(tmp_path)
    g.set("print", "size_mm", 400.0)
    add(g, "tile_grid", "grid", {}, lines="rectangular")
    add(g, "connectors", "keys", {"grid": "grid"})
    add(g, "mounting_holes", "holes", {"grid": "grid"})
    g.save()
    run("tiler.core.graph", tmp_path)
    path = tmp_path / "interim" / "grid" / "tile_grid.gpkg"
    grid = gpd.read_file(path)
    node, ctx = g.kind("grid"), g.ctx("grid")
    _, fits, why, names = node.fits(ctx, path)
    assert set(fits.values()) == {True} and not why and list(names.values()) == [str(i) for i in grid.tile_id]
    whole = gpd.GeoDataFrame({"tile_id": [1, 2]}, geometry=[grid.geometry.iloc[:1].union_all().envelope, box(*grid.total_bounds)], crs=grid.crs)
    whole.to_file(path, layer="tile_grid", driver="GPKG")
    os.utime(path, (time.time() + 5, time.time() + 5))
    _, fits, why, _ = node.fits(ctx, path)
    assert False in fits.values() and why
    g.set("print", "printer", "H2S")
    g.save()
    out = run("tiler.core.graph", tmp_path)
    assert "Tile Grid: out of date, but edited by hand: kept as it is" in out and "[keys] " in out and "[holes] " in out, out
    assert len(gpd.read_file(path)) == 2
    out = run("tiler.core.graph", tmp_path, "--to", "grid", "--overwrite-edits-of", "grid")
    assert "[grid]" in out and len(gpd.read_file(path)) == len(grid), out


# ---------------------------------------------------------------- files of the user's own
def test_file_node(tmp_path):
    """One output, of the kind that is picked; a copy with the file's attributes and projection; what it stands in for works from it."""
    make_project(tmp_path)
    grid = gpd.GeoDataFrame({"tile_no": ["A", "B"]}, geometry=[box(-9e4, -9e4, W_M / 2, 9e4), box(W_M / 2, -9e4, 9e4, 9e4)], crs=CRS)
    grid.to_crs(4326).to_file(tmp_path / "mine.gpkg", layer="tiles")
    before = (tmp_path / "mine.gpkg").read_bytes()
    g = with_layers(tmp_path)
    add(g, "file", "mine", {}, kind="grid", path="mine.gpkg", layer="tiles")
    assert [o.type for o in g.kind("mine").outputs] == ["grid"] and "gives" in g.refusal("mine", "land", "outline")
    add(g, "connectors", "keys", {"grid": "mine"}, width_mm=8.0, waist_mm=6.0, length_mm=8.0)
    add(g, "file", "more", {}, kind="mask", path="neighbour.gpkg")
    add(g, "file", "high", {}, kind="heights", path="dem_source.tif")
    add(g, "file", "spots", {}, kind="holes", path="mount_points.gpkg")
    g.save()
    run("tiler.core.graph", tmp_path)
    interim = tmp_path / "interim"
    made = gpd.read_file(interim / "mine" / "grid.gpkg")
    assert list(made.tile_no) == ["A", "B"] and made.crs.to_epsg() == 4326 and (tmp_path / "mine.gpkg").read_bytes() == before
    keys = gpd.read_file(interim / "keys" / "connectors.gpkg")
    assert set(keys.tiles) == {"A/B"} and keys.crs.to_epsg() == CRS
    assert (interim / "high" / "heights.tif").read_bytes() == (tmp_path / "dem_source.tif").read_bytes()
    assert len(gpd.read_file(interim / "more" / "mask.gpkg")) == 3 and len(gpd.read_file(interim / "spots" / "holes.gpkg")) == 2
    assert set(s["state"] for s in status(Graph.load(tmp_path))) == {"current"}

    grid.iloc[:1].to_file(tmp_path / "mine.gpkg", layer="tiles")       # another file: again
    os.utime(tmp_path / "mine.gpkg", (time.time() + 5, time.time() + 5))
    assert {s["node"]: s["state"] for s in status(Graph.load(tmp_path))}["mine"] == "outdated"
    g = Graph.load(tmp_path)
    g.remove("keys")
    g.save()
    for changes, why in (({"path": ""}, "no file set yet"), ({"path": "dem_source.tif"}, "a vector file is needed"), ({"kind": "heights", "path": "mine.gpkg"}, "have to be a raster")):
        for k, v in changes.items():
            g.set("mine", k, v)
        g.save()
        assert why in {s["node"]: s["text"] for s in status(g)}["mine"]
        g.set("mine", "kind", "grid")
        g.set("mine", "path", "mine.gpkg")
        g.save()


def test_what_is_missing_is_said(tmp_path):
    make_project(tmp_path, variant="veg")
    g = with_layers(tmp_path)
    add(g, "unmapped_land", "beyond", {"mapped_land": "land"})
    add(g, "glaciers", "ice", {"extents": "land"})
    add(g, "surface_water", "water", {"extents": "land"})
    add(g, "surface_water", "rivers", {"extents": "land"}, rivers="rivers.gpkg")
    add(g, "connectors", "keys", {}, waist_mm=30.0)
    add(g, "cover_data", "cover", {"extents": "land"}, provider="worldcover", year="1999")
    g.save()
    gpd.GeoDataFrame(geometry=[LineString([(CENTRE[0] - 9_000, CENTRE[1]), (CENTRE[0] + 9_000, CENTRE[1])])], crs=CRS).to_file(tmp_path / "rivers.gpkg")
    seen = {s["node"]: (s["state"], s["text"]) for s in status(g)}
    for node, why in (("beyond", "none known for the region"), ("ice", "no source set yet"), ("water", "input data is not connected"), ("keys", "input grid is not connected"),
                      ("cover", "worldcover has no 1999")):
        assert seen[node][0] == "problem" and why in seen[node][1], (node, seen[node])
    run("tiler.core.graph", tmp_path, "--to", "rivers")                # lines alone make a layer
    assert len(gpd.read_file(tmp_path / "interim" / "rivers" / "surface_water.gpkg")) == 1


def test_every_node_has_what_the_editor_shows():
    for cls in REGISTRY.values():
        assert all(w[0].isupper() or w[0].isdigit() or w == "&" for w in cls.label.split()) and cls.label and cls.about and cls.menu in MENUS, cls
        assert len({s.key for s in cls.settings}) == len(cls.settings) and set(cls.for_others) <= {s.key for s in cls.settings}
        assert all(s.label for s in cls.settings), cls
