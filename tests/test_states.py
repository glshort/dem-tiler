"""New projects for US states: the recipe, the dialog, and what the core got for them (islands joined to an outline, several water files)."""
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import geopandas as gpd
import pytest
import shapely
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication
from shapely.geometry import Point, box

from synthetic import CENTRE, CRS, make_project, prepare, run
from test_graph import synthetic_graph
from test_nodes import add, read
from tiler.core import fetch
from tiler.core.config import read_toml
from tiler.core.outline import joined_outline, with_sea
from tiler.core.prep_tools import read_union
from tiler.core.graph import Graph
from tiler.ui import us_states
from tiler.ui.main_window import MainWindow
from tiler.ui.new_project import AROUND, ONLY, NewProjectDialog


# ---------------------------------------------------------------- the recipe
def make(tmp_path, name, states, print_mm=300, sea_mm=0, around=False):
    """A new project's graph, written as the dialog writes it."""
    return Graph.load(us_states.fill(tmp_path / name, states, print_mm, sea_mm, around))


def test_every_state(tmp_path):
    """Its graph has no problems, everything on its list can be downloaded, and every source setting points at something on the list."""
    assert len(us_states.names()) == 51 and {"AK", "HI"} < set(us_states.names()) and "PR" not in us_states.names()
    for code, name in us_states.names().items():
        for around in (False, True):
            datasets = fetch.parse(us_states.sources_list("x", [code], around=around))
            files = [f for ds in datasets for f in ds.files]
            hand = {f.path.split("/")[1] for f in files if f.by_hand}            # glaciers need a login or a browser, Statistics Canada a browser
            glaciers = {"glaciers_american_west"}
            assert len(files) >= (1 if code == "HI" else 2) and hand <= glaciers | {"canada_provinces"}, name
            assert ("canada_provinces" in hand) == (around and us_states.near_canada([code])), name
            assert len(glaciers & hand) == len(us_states.listed_glaciers([code])), name
            assert sum(f.about_size or 0 for f in files) == us_states.download_bytes([code], around=around), name
            assert all(f.about_size for f in files) and len(us_states.by_hand([code], around)) == len(hand), name
        west, south, east, north = us_states.data()["states"][code]["bounds"]
        assert -190 < west < east < -60 and 18 < south < north < 72, name
    assert us_states.glaciers(["UT"]) == [] and us_states.glaciers(["MT"]) == ["west"]
    g = make(tmp_path, "x", ["IA"])
    assert {i: g.problems(i) for i in g.ids if g.problems(i)} == {}
    assert g.settings("region")["places"] == ["US-IA"] and g.settings("print")["size_mm"] == 300 and g.settings("border")["margin_mm"] == 0
    assert g.settings("water_data")["provider"] == "nhd" and g.settings("water_data")["extra"] == "automatic"      # lakes from NHD's state files
    assert g.settings("heights")["kind"] == "automatic" and g.settings("cover")["provider"] == "automatic"
    assert all(g.settings(i)["classes"] is None for i in ("crops", "veg", "forest")) and g.settings("crops")["filament"] == 6
    assert g.links("paint")["layers"] == ["crops", "veg", "forest", "water"] and "unmapped" not in g.ids and "ice" not in g.ids
    listed = {p.rstrip("/") for p in (ds.path for ds in fetch.read(g.folder))}
    for path in [g.kind("region").sources(g.ctx("region"))[0], g.ctx("water").path(g.settings("water")["rivers"])]:
        assert Path(path).relative_to(tmp_path / "sources").as_posix() in listed, path
        assert fetch.not_there(g.folder, path), path                                    # so the nodes say what to do
    assert all(g.position(i) for i in g.ids) and len({g.position(i) for i in g.ids}) == len(g.ids)     # laid out, no box on another


def test_alaska_and_hawaii(tmp_path):
    """Alaska reaches past 180 degrees, and its rivers are in two HydroRIVERS files; Hawaii's are in none. NLCD's lower-48 map isn't asked there."""
    assert us_states.projection(["AK"]) == "EPSG:3338"                       # its standard projection, Alaska Albers
    assert "+lon_0=-158.76" in us_states.projection(["AK", "HI"])             # made to measure across 180: their middle, not the world's
    assert us_states.rough_scale(["AK"], 300) == pytest.approx(13_000_000, rel=0.1)
    ak, hi = make(tmp_path, "ak", ["AK"]), make(tmp_path, "hi", ["HI"])
    shared = tmp_path / "sources"
    rivers = [ak.ctx("water").path(p) for p in ak.settings("water")["rivers"]]
    assert rivers == [str(shared / "water" / "hydrorivers" / f"HydroRIVERS_v10_{r}_shp.zip") for r in ("na", "ar")]
    assert not hi.settings("water")["rivers"] and "hydrorivers" not in (hi.folder / "SOURCES.md").read_text(encoding="utf-8")
    found = hi.kind("region").found(hi.ctx("region"))                         # Hawaii alone: its own coastline, main islands only
    assert found["files"] == ["shared:" + us_states.HAWAII_COAST] and found["where"] == "water = 0" and "+lon_0=-157.53" in found["crs"]
    listed = {f.path: f for ds in fetch.read(hi.folder) for f in ds.files}
    assert listed[us_states.HAWAII_COAST].info["service"].endswith("/Terrestrial/MapServer/3") and not listed[us_states.HAWAII_COAST].by_hand
    assert us_states.rough_scale(["HI"], 1000) == pytest.approx(580_000, rel=0.05)
    both = make(tmp_path, "hi_ca", ["HI", "CA"])                               # with another state: the Census outlines
    assert both.kind("region").found(both.ctx("region"))["files"] == ["shared:" + us_states.OUTLINES]
    from tiler.core.cover_catalog import NLCD
    assert not NLCD(2021).covers([-150.0, -157.8], [61.2, 21.3]).any()
    found = ak.kind("region").found(ak.ctx("region"))                         # Alaska alone: its own coastline and glaciers
    assert found["files"] == ["shared:" + us_states.DNR] and not found["where"] and found["crs"] == "EPSG:3338"
    assert ak.links("ice")["data"] == ["glacier_data"] and not ak.settings("ice")["source"] and "unmapped" not in ak.ids
    assert "service: https://arcgis.dnr.alaska.gov" in (ak.folder / "SOURCES.md").read_text(encoding="utf-8")
    assert ak.ctx("water_data").path(ak.settings("water_data")["files"]) == str(shared / us_states.HYDRO_3DHP)
    assert ak.settings("water_data")["layer"] == "hydro_3dhp_all_waterbody" and "water/nhd/" not in (ak.folder / "SOURCES.md").read_text(encoding="utf-8")


def test_small_glaciers_are_judged_in_groups():
    """Two specks closer than the thinnest line count as one and stay; a speck alone goes; a big glacier stays."""
    from tiler.core.nodes.ice import gap_m, groups
    gap = gap_m(0.4, 4000.0)                                             # the thinnest line, 0.25 mm, is 1 m here
    assert gap == pytest.approx(1.0)
    pair, alone, big = [box(0, 0, 1, 1), box(1.8, 0, 2.8, 1)], box(10, 0, 11, 1), box(20, 0, 22, 2)
    assert groups([*pair, alone, big], 1.5, gap).tolist() == [True, True, False, True]
    assert groups([box(0, 0, 1, 1), box(2.2, 0, 3.2, 1)], 1.5, gap).tolist() == [False, False]   # 1.2 m apart: each alone


def test_land_around_the_state(tmp_path):
    """Washington with the land around: Idaho and Oregon from the Census file, Canada from Statistics Canada, the rest from Natural Earth;
    glaciers from the West's inventory. Alaska: Canada and the rest, but no other states."""
    wa, ak = make(tmp_path, "wa", ["WA"], 300, sea_mm=10, around=True), make(tmp_path, "ak", ["AK"], 1000, around=True)
    shared = tmp_path / "sources"
    s = wa.settings("border")
    assert s["margin_mm"] == 20 and not s["sea_mm"]                                    # as new projects have it
    assert wa.settings("unmapped")["source"] == ""                                      # the land around the region
    around = wa.kind("unmapped").around(wa.ctx("unmapped"))
    assert [Path(p) for p, _, _ in around] == [shared / p for p in (us_states.OUTLINES, us_states.CANADA, us_states.COUNTRIES)]
    assert [w for _, w, _ in around] == ["STUSPS NOT IN ('WA')", "", "ADM0_A3 NOT IN ('USA', 'CAN')"]
    assert wa.ctx("ice").path(wa.settings("ice")["source"]) == str(shared / us_states.WEST_ICE)
    assert {ds.path: ds for ds in fetch.read(wa.folder)}[us_states.WEST_ICE_ZIP].files[0].by_hand
    assert wa.links("paint") == {"layers": ["crops", "veg", "forest", "water", "ice"], "unmapped": ["unmapped"]}       # painted
    assert wa.links("dem")["extents"] == ["land", "unmapped"] and wa.links("veg")["extents"] == ["land"]              # heights there, colours not
    around = ak.kind("unmapped").around(ak.ctx("unmapped"))
    assert [Path(p) for p, _, _ in around] == [shared / us_states.CANADA, shared / us_states.COUNTRIES] and around[0][1] == ""
    datasets = {ds.path: ds for ds in fetch.read(ak.folder)}
    assert datasets[us_states.CANADA].files[0].by_hand and "glacier_data" in ak.ids and not any(p.startswith("ice/") for p in datasets)
    both = make(tmp_path, "both", ["AK", "WA"])                       # two inventories: named, Alaska's downloads by itself
    assert len(both.settings("ice")["source"]) == 2 and "glacier_data" not in both.ids
    assert not {ds.path: ds for ds in fetch.read(both.folder)}["ice/alaska_glaciers_2020/"].files[0].by_hand


def test_unmapped_land_added_later(tmp_path):
    """A state-line project that gets an Unmapped Land Mask afterwards: the same land around as "around" would have given; Greenland's recipe has
    its own; a region of your own without neighbours gets nothing (its source stays to be set)."""
    from tiler.core.graph import Graph
    from tiler.ui import greenland
    ny, around = make(tmp_path, "ny", ["NY"]), make(tmp_path, "around", ["NY"], around=True)
    ny.add("unmapped_land", "unmapped")
    ny.connect("land", "unmapped", "mapped_land")
    want = around.kind("unmapped").around(around.ctx("unmapped"))
    assert ny.kind("unmapped").around(ny.ctx("unmapped")) == want and [w for _, w, _ in want] == ["STUSPS NOT IN ('NY')", "", "ADM0_A3 NOT IN ('USA', 'CAN')"]
    assert {us_states.CANADA, us_states.COUNTRIES, us_states.OUTLINES} <= {ds.path for ds in fetch.parse(ny.listing())}    # downloadable
    gl = Graph.load(greenland.fill(tmp_path / "gl", 1000))
    assert gl.settings("unmapped")["where"] == ["", "ADM0_A3 NOT IN ('GRL', 'CAN')"]
    plain = Graph(tmp_path / "plain")
    plain.add("region", "region", source="land.gpkg", crs="EPSG:3857")
    plain.add("print", "print", size_mm=300.0)
    plain.add("border", "border")
    plain.connect("region", "border", "outline")
    plain.connect("print", "border", "print")
    plain.add("land_mask", "land")
    plain.connect("region", "land", "outline")
    plain.add("unmapped_land", "unmapped")
    plain.connect("land", "unmapped", "mapped_land")
    assert "no own source, and none known for the region" in plain.problems("unmapped")


def test_a_filter_for_each_file(tmp_path):
    """Unmapped land from two files, each with its own filter (their attributes differ)."""
    make_project(tmp_path)
    cx, cy = CENTRE
    a = box(cx + 2_000, cy - 3_000, cx + 4_000, cy + 3_000)
    gpd.GeoDataFrame({"state": ["x", "y"]}, geometry=[a, box(cx + 6_000, cy, cx + 7_000, cy + 1_000)], crs=CRS).to_file(tmp_path / "one.gpkg")
    gpd.GeoDataFrame({"country": ["z"]}, geometry=[box(cx - 7_000, cy, cx - 6_000, cy + 1_000)], crs=CRS).to_file(tmp_path / "two.gpkg")
    whole, n = read_union([tmp_path / "one.gpkg", tmp_path / "two.gpkg"], CRS, where=["state = 'x'", ""])
    assert n == 2 and whole.area == pytest.approx(a.area + 1e6)
    g = prepare(tmp_path, unmapped=True, now=False)
    g.set("beyond", "source", ["one.gpkg", "two.gpkg"])
    g.set("beyond", "where", ["state = 'x'"])
    assert any("one per file" in p for p in g.problems("beyond")), g.problems("beyond")


def test_iowa_as_made_by_hand():
    """Rivers as lines: from the scale, as a project set up by hand had them (2,000 km2 at its 1 : 1.78 million)."""
    from tiler.core.nodes.water import catchment_km2
    scale = us_states.rough_scale(["IA"], 300)
    assert scale == pytest.approx(1_783_000, rel=0.05) and catchment_km2(us_states.RIVER_MM2, 1_783_000) == 2000
    assert catchment_km2(us_states.RIVER_MM2, 10_000) == 0.063


def test_several_states(tmp_path):
    """Pieces that two neighbours need are listed once; their lakes come from Surface Water Data."""
    g = make(tmp_path, "two", ["MO", "IA"], 500)
    assert g.settings("region")["places"] == ["US-IA", "US-MO"] and g.kind("region").found(g.ctx("region"))["where"] == "STUSPS IN ('IA', 'MO')"
    assert g.settings("water_data")["files"] == "" and "water/nhd/" not in (g.folder / "SOURCES.md").read_text(encoding="utf-8")
    assert us_states.download_bytes(["IA", "MO"]) < us_states.download_bytes(["IA"]) + us_states.download_bytes(["MO"])
    assert us_states.bytes_here(["IA", "MO"]) == 0
    (tmp_path / "sources" / "outlines" / "us_states").mkdir(parents=True)
    (tmp_path / "sources" / us_states.OUTLINES).write_bytes(b"x")                     # another project brought it
    assert us_states.bytes_here(["IA", "MO"]) == 3_249_332
    assert us_states.in_words(["IA", "MO", "NE"]) == "Iowa, Missouri and Nebraska"


def test_sizes_are_written_down_after_the_first_download(tmp_path):
    text = us_states.sources_list("x", ["AK"])                                   # its coastline comes with an expected size only
    for newline in ("\n", "\r\n"):
        (tmp_path / "SOURCES.md").write_bytes(text.replace("\n", newline).encode())
        path = next(f.path for ds in fetch.read(tmp_path) for f in ds.files if "about" in f.info and not f.by_hand)
        fetch.record(tmp_path, path, 123, "ab" * 32)
        files = {f.path: f for ds in fetch.read(tmp_path) for f in ds.files}
        assert files[path].size == 123 and files[path].sha256 == "ab" * 32 and "about" not in files[path].info and files[path].info["url"]
        new = (tmp_path / "SOURCES.md").read_bytes().decode()
        assert len(new.split(newline)) == len(text.split("\n")) + 2 and ("\r" in new) == (newline == "\r\n")


def test_strip_of_sea_for_coastal_states(tmp_path):
    inland = {"AR", "AZ", "CO", "DC", "IA", "ID", "KS", "KY", "MO", "MT", "ND", "NE", "NM", "NV", "OK", "SD", "TN", "UT", "VT", "WV", "WY"}
    assert {s for s in us_states.names() if not us_states.on_a_coast([s])} == inland and us_states.on_a_coast(["IA", "WI"])
    plain, sea = make(tmp_path, "plain", ["WA"]), make(tmp_path, "sea", ["WA"], 300, 10)
    assert sea.settings("border")["sea_mm"] == 10 and sea.settings("border")["margin_mm"] == 0 and plain.settings("border")["sea_mm"] == 0
    found = sea.kind("region").found(sea.ctx("region"))
    assert found["neighbours"] == "shared:" + us_states.COUNTRIES and found["neighbours_where"] == "ADM0_A3 <> 'USA'"
    paths = [{f.path for ds in fetch.read(g.folder) for f in ds.files} for g in (plain, sea)]
    assert paths[1] - paths[0] == {us_states.COUNTRIES} and us_states.download_bytes(["WA"], True) - us_states.download_bytes(["WA"]) == 5_103_737
    assert us_states.COUNTRIES in {ds.path for ds in fetch.parse(sea.listing())} and us_states.COUNTRIES not in {ds.path for ds in fetch.parse(plain.listing())}


# ---------------------------------------------------------------- the dialog
@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def tick(dialog, code):
    dialog.item(code).setCheckState(0, Qt.CheckState.Checked)


def test_dialog(app, tmp_path):
    (tmp_path / "Iowa").mkdir()
    d = NewProjectDialog(tmp_path)
    assert d.states == [] and not d.ok.isEnabled()
    d.name.setText("plain")
    assert d.ok.isEnabled()
    d.name.setText("")
    d.kind.setCurrentIndex(1)
    assert not d.ok.isEnabled()
    tick(d, "US-IA")
    assert d.name.text() == "Iowa" and "already" in d.problem.text() and not d.ok.isEnabled()
    tick(d, "US-MO")
    assert d.name.text() == "Iowa and Missouri" and d.ok.isEnabled() and "MB to download" in d.about.text() and "and lakes" in d.about.text()
    d.search.setText("new")
    d.only.setChecked(True)                                           # places without a recipe out of sight, ticked ones stay
    shown = [i.text(0) for i in d._pickable if not i.isHidden() and i.code.startswith("US-")]
    assert shown == ["Iowa", "Missouri", "New Hampshire", "New Jersey", "New Mexico", "New York"]
    d.search.setText("")
    d.only.setChecked(False)
    d.name.setText("Corn")                                            # the user's own name stays
    tick(d, "US-NE")
    assert d.name.text() == "Corn" and d.states == ["IA", "MO", "NE"]
    assert d.around and d.edge.currentText() == "Region + surroundings" and d.sea.value() == 20       # at first
    d.edge.setCurrentIndex(ONLY)
    d.sea.setValue(10)                                                # no coast yet
    assert not d.sea.isEnabled() and d.sea_mm == 0 and "offshore" not in d.about.text()
    tick(d, "US-WI")
    assert d.sea.isEnabled() and d.sea_mm == 10 and "10 mm offshore" in d.about.text()
    d.edge.setCurrentIndex(AROUND)                                         # the land around: no strip of sea, Canada by hand
    assert d.around and not d.sea.isEnabled() and d.sea_mm == 0 and "past the state line" in d.about.text() and "Statistics Canada" in d.about.text()
    d.edge.setCurrentIndex(ONLY)
    d.kind.setCurrentIndex(0)
    assert d.states == [] and d.ok.isEnabled() and d.sea_mm == 0


def test_new_state_project_in_the_window(app, tmp_path):
    w = MainWindow(tmp_path / "projects", QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    w.error = lambda title, text: pytest.fail(text)
    w.new_project("Delaware", ["DE"], 250.0)
    assert w.tabs.currentWidget() is w.graph_tab and not w.isWindowModified() and w.project.name == "Delaware"
    g = w.graph_tab.graph
    assert g.settings("print")["size_mm"] == 250 and g.settings("region")["places"] == ["US-DE"] and g.tiles_node() == "tiles"
    assert (tmp_path / "projects" / "Delaware" / "SOURCES.md").is_file()
    w.graph_tab.stop()
    w.deleteLater()


@pytest.mark.parametrize("codes", [["US-IA"], ["US-IA", "US-MO"], ["GL"], ["NO-21"], ["FR"], []])
def test_from_the_dialog_to_the_project(app, tmp_path, monkeypatch, codes):
    """File > New project, picked and accepted: what the dialog says reaches the right recipe."""
    class Accepted(NewProjectDialog):
        def exec(self):
            if codes:
                self.pick(*codes)
            self.name.setText("Mine")
            return self.ok.isEnabled()
    monkeypatch.setattr("tiler.ui.main_window.NewProjectDialog", Accepted)
    w = MainWindow(tmp_path / "projects", QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    w.error = lambda title, text: pytest.fail(text)
    w.ask_new()
    assert w.project.name == "Mine" and w.tabs.currentWidget() is w.graph_tab
    if codes and codes[0].startswith("US-"):
        assert w.graph_tab.graph.settings("region")["places"] == codes
    assert (w.project.folder / "SOURCES.md").is_file() == bool(codes)
    w.graph_tab.stop()
    w.deleteLater()


# ---------------------------------------------------------------- the core
def test_islands_are_joined_to_the_outline():
    mainland, near, far, speck = box(0, 0, 100, 100), box(103, 40, 110, 60), box(200, 0, 220, 20), box(300, 0, 302, 2)
    neighbour = box(40, 100, 60, 200)
    land = shapely.union_all([mainland, near, far, speck])
    line, dropped = joined_outline(land, shapely.Polygon(), 0, 0)
    assert line.equals(land) and dropped == []
    line, dropped = joined_outline(land, neighbour, 4, 25)
    parts = sorted(shapely.get_parts(line), key=lambda p: -p.area)
    assert len(parts) == 2 and parts[0].contains(Point(101.5, 50)) and parts[0].contains(near.centroid) and dropped[0].equals(speck)
    assert line.area == pytest.approx(land.area - speck.area, rel=0.02) and line.bounds == pytest.approx((0, 0, 220, 100))

    # a neighbour's land in a narrow bay is not covered, water behind joined islands is
    bay = box(0, 0, 100, 100) - box(48, 50, 52, 100)
    line, _ = joined_outline(bay, box(48, 80, 52, 120), 4, 0)
    assert line.contains(Point(50, 70)) and not line.intersects(Point(50, 90))
    ring = box(0, 0, 100, 100) - box(20, 20, 80, 80) - box(80, 49, 100, 51)
    line, _ = joined_outline(ring, shapely.Polygon(), 4, 0)
    assert line.contains(Point(50, 50))
    line, _ = joined_outline(ring, box(40, 40, 60, 60), 4, 0)
    assert line.contains(Point(30, 30)) and not line.contains(Point(50, 50))


def test_strip_of_sea():
    """A state with the sea in the west and north-west, a neighbour in the south and one across a strait in the north."""
    state, south, across = box(0, 0, 400, 300), box(0, -300, 400, 0), box(-100, 312, 400, 500)
    east = box(400.2, -300, 700, 500)                                 # drawn from another source: a crack along the border
    near, far = Point(-8, 150).buffer(1), Point(-100, 150).buffer(1)
    land = shapely.union_all([state, near, far])
    others = shapely.union_all([south, across, east])
    line, dropped = with_sea(land, land, others, 20, 25)
    assert line.geom_type == "Polygon" and not line.interiors and line.contains(state.buffer(-0.01)) and line.contains(near) and not line.intersects(far)
    assert [d.equals(far) for d in dropped] == [True]
    assert line.intersection(others).area < 1e-6
    assert line.bounds == pytest.approx((-20, 0, 400, 306), abs=0.7)  # as wide as asked, half way across the strait, no sea in the crack
    assert line.contains(Point(-18, 3)) and not line.intersects(box(-30, -30, -1, -2))          # straight out from where the border meets the sea
    alone, _ = with_sea(state, state, shapely.Polygon(), 20, 0)
    assert alone.area == pytest.approx(state.buffer(20).area, rel=0.01)


def test_strip_of_sea_in_the_node(tmp_path):
    """From the settings to the border: the width on the print, the print size with the sea in it, neighbours from both files."""
    make_project(tmp_path)
    cx, cy = CENTRE
    mine, theirs, abroad = box(cx - 20_000, cy - 10_000, cx, cy + 10_000), box(cx, cy - 10_000, cx + 20_000, cy + 10_000), box(cx - 60_000, cy - 40_000, cx + 60_000, cy - 10_000)
    gpd.GeoDataFrame({"name": ["mine", "theirs"]}, geometry=[mine, theirs], crs=CRS).to_file(tmp_path / "land_source.gpkg", driver="GPKG")
    world = gpd.GeoDataFrame({"name": ["home", "abroad"]}, geometry=[mine.union(theirs), abroad.segmentize(1_000)], crs=CRS).to_crs(4326)
    world.to_file(tmp_path / "world.gpkg", driver="GPKG")
    g = synthetic_graph(tmp_path, margin_mm=0, close_gaps_mm=2.0, smooth_mm=0.5, smooth_passes=3, straight_min_mm=60.0, min_part_percent=0)
    g.set("region", "where", "name = 'mine'")
    g.save()

    def border():
        out = run("tiler.core.graph", tmp_path, "--to", "border")
        return read(tmp_path, "border", "outer_border.gpkg").union_all(), out
    assert border()[0].symmetric_difference(mine).area < 1
    g.set("border", "sea_mm", 5.0)
    g.set("region", "neighbours", "world.gpkg")
    g.set("region", "neighbours_where", "name <> 'home'")
    g.save()
    shape, _ = border()
    x0, y0, x1, y1 = shape.bounds
    mm = max(x1 - x0, y1 - y0) / 80                                       # 80 mm with the sea
    assert (cx - 20_000 - x0) / mm == pytest.approx(5, abs=0.05)
    assert (y1 - cy - 10_000) / mm == pytest.approx(5, abs=0.05) and max(x1 - cx, cy - 10_000 - y0) < 0.15 * mm       # half a step of the line half way
    assert shape.intersection(theirs.union(abroad)).area < 0.01 * mm ** 2
    assert border()[1].startswith("0 of")
    (tmp_path / "world.gpkg").unlink()
    from tiler.core.runner import status
    said = {s["node"]: s for s in status(g)}
    assert "world.gpkg" in said["region"]["text"] + said["border"]["text"], said


def test_small_parts_are_judged_at_the_final_scale(tmp_path):
    """A speck far off sets the scale at first and makes a near island look too small; once the speck is left out, the island is big enough."""
    make_project(tmp_path)
    cx, cy = CENTRE
    main, near, speck = box(cx - 20_000, cy - 10_000, cx, cy + 10_000), box(cx + 5_000, cy, cx + 6_000, cy + 1_000), box(cx + 200_000, cy, cx + 200_100, cy + 100)
    gpd.GeoDataFrame({"name": ["main", "near", "speck"]}, geometry=[main, near, speck], crs=CRS).to_file(tmp_path / "land_source.gpkg", driver="GPKG")
    synthetic_graph(tmp_path, margin_mm=0, close_gaps_mm=2.0, smooth_mm=0.5, smooth_passes=3, straight_min_mm=60.0, min_part_percent=0, min_part_mm2=1.0)
    run("tiler.core.graph", tmp_path, "--to", "border")
    g = read(tmp_path, "border", "outer_border.gpkg").union_all()
    assert g.contains(near.centroid) and not g.intersects(speck) and g.bounds[2] == pytest.approx(cx + 6_000)


def water_graph(folder, **water):
    make_project(folder, variant="veg")
    g = prepare(folder, now=False)
    add(g, "water_data", "lakes", {"extents": "land"}, files="lakes.gpkg")
    add(g, "surface_water", "water", {"data": "lakes", "extents": "land"}, **water)
    g.save()
    return g


def test_several_water_files(tmp_path):
    """Lakes spread over two files, one of them in both, give what one file gives."""
    g = water_graph(tmp_path)
    run("tiler.core.graph", tmp_path, "--to", "water")
    whole = read(tmp_path, "water", "surface_water.gpkg").union_all()
    lakes = gpd.read_file(tmp_path / "lakes.gpkg")
    lakes.iloc[:2].to_file(tmp_path / "a.gpkg")
    lakes.iloc[1:].to_file(tmp_path / "b.gpkg")
    assert read_union([tmp_path / "a.gpkg", tmp_path / "b.gpkg"], CRS)[1] == len(lakes) + 1
    g.set("lakes", "files", ["a.gpkg", "b.gpkg"])
    g.save()
    out = run("tiler.core.graph", tmp_path, "--to", "water")
    assert "a.gpkg and b.gpkg" in out, out
    assert read(tmp_path, "water", "surface_water.gpkg").union_all().symmetric_difference(whole).area < 1
    assert run("tiler.core.graph", tmp_path, "--to", "water").startswith("0 of")


def test_small_rivers_are_left_out(tmp_path):
    """Rivers as lines: only those with the catchment that Min. catchment asks for at this scale, on top of the filter; lines without the attribute all stay."""
    from tiler.core.nodes.water import catchment_km2
    g = water_graph(tmp_path, rivers="rivers.gpkg", rivers_where="ok = 1 OR ok = 2", lines_width_mm=0.4)
    g.remove("lakes")
    g.save()
    run("tiler.core.graph", tmp_path, "--to", "land")
    least = catchment_km2(us_states.RIVER_MM2, g.ctx("water").frame.scale)
    lines = gpd.GeoDataFrame({"UPLAND_SKM": [least, least * 0.9, least * 2, least * 0.4], "ok": [1, 1, 3, 2]}, crs=CRS, geometry=[
        shapely.LineString([(CENTRE[0] - 3000, CENTRE[1] + d), (CENTRE[0] + 3000, CENTRE[1] + d)]) for d in (-4000, -1500, 1500, 4000)])
    lines.to_file(tmp_path / "rivers.gpkg")

    def drawn():
        out = run("tiler.core.graph", tmp_path, "--to", "water")
        water = read(tmp_path, "water", "surface_water.gpkg").union_all()
        return [water.intersects(line) for line in lines.geometry], out
    assert drawn()[0] == [True, False, False, False]
    g.set("water", "rivers_catchment_mm2", us_states.RIVER_MM2 / 2)
    g.save()
    assert drawn()[0] == [True, True, False, False]
    g.set("water", "rivers_catchment_mm2", 0)
    g.save()
    assert drawn()[0] == [True, True, False, True]
    g.set("water", "rivers_catchment_mm2", us_states.RIVER_MM2)
    g.set("water", "rivers_catchment_field", "AREA")
    g.save()
    seen, out = drawn()
    assert seen == [True, True, False, True] and "has no attribute AREA" in out, out


def test_several_files_of_rivers_as_lines(tmp_path):
    """Rivers drawn as lines spread over two files give what one file gives."""
    g = water_graph(tmp_path, rivers="rivers.gpkg", lines_width_mm=0.4)
    g.remove("lakes")
    g.save()
    lines = gpd.GeoDataFrame({"UPLAND_SKM": [5000, 5000]}, geometry=[shapely.LineString([(CENTRE[0] - 3000, CENTRE[1] + d), (CENTRE[0] + 3000, CENTRE[1] + d)])
                                                                     for d in (-2000, 2000)], crs=CRS)
    lines.to_file(tmp_path / "rivers.gpkg")
    lines.iloc[:1].to_file(tmp_path / "r1.gpkg")
    lines.iloc[1:].to_file(tmp_path / "r2.gpkg")
    run("tiler.core.graph", tmp_path, "--to", "water")
    whole = read(tmp_path, "water", "surface_water.gpkg").union_all()
    assert len(shapely.get_parts(whole)) == 2
    g.set("water", "rivers", ["r1.gpkg", "r2.gpkg"])
    g.save()
    assert "r1.gpkg and r2.gpkg" in run("tiler.core.graph", tmp_path, "--to", "water")
    assert read(tmp_path, "water", "surface_water.gpkg").union_all().symmetric_difference(whole).area < 1
