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

from synthetic import CENTRE, CRS, make_project
from test_pipeline import run
from test_sources import set_line
from tiler.core import fetch
from tiler.core.config import read_toml
from tiler.core.outline import joined_outline, with_sea
from tiler.core.prep_inputs import load_config, read_union
from tiler.ui import us_states
from tiler.ui.main_window import MainWindow
from tiler.ui.new_project import NewProjectDialog
from tiler.ui.project import Project


# ---------------------------------------------------------------- the recipe
def test_every_state(tmp_path):
    """Its settings load, everything on its list can be downloaded, and every source setting points at something on the list."""
    assert len(us_states.names()) == 51 and {"AK", "HI"} < set(us_states.names()) and "PR" not in us_states.names()
    project = Project.create("x", tmp_path)
    for code, name in us_states.names().items():
        for around in (False, True):
            datasets = fetch.parse(us_states.sources_list("x", [code], around=around))
            files = [f for ds in datasets for f in ds.files]
            hand = {f.path.split("/")[1] for f in files if f.by_hand}            # glaciers need a login or a browser, Statistics Canada a browser
            glaciers = {"alaska_glaciers_2020", "glaciers_american_west"}
            assert len(files) >= (1 if code == "HI" else 2) and hand <= glaciers | {"canada_provinces"}, name
            assert ("canada_provinces" in hand) == (around and us_states.near_canada([code])), name
            assert len(glaciers & hand) == len(us_states.glaciers([code])), name
            assert sum(f.about_size or 0 for f in files) == us_states.download_bytes([code], around=around), name
            assert all(f.about_size for f in files) and len(us_states.by_hand([code], around)) == len(hand), name
        west, south, east, north = us_states.data()["states"][code]["bounds"]
        assert -190 < west < east < -60 and 18 < south < north < 72, name
    assert us_states.glaciers(["UT"]) == [] and us_states.glaciers(["MT"]) == ["west"]
    us_states.fill(project, ["IA"], 300)
    read_toml(project.folder / "project.toml")
    C = load_config(project.folder / "prep.toml")
    listed = [ds.path for ds in fetch.read(project.folder)]
    assert C["WATER_SOURCE"] == "" and C["WATER_PROVIDER"] == "nhd" and C["WATER_EXTRA"] == "automatic"      # Collect surface water: NHD
    for key in ("LAND_SOURCE", "WATER_LINES_SOURCE"):
        assert Path(C[key]).relative_to(tmp_path / "sources").as_posix() in {p.rstrip("/") for p in listed}, key
        assert fetch.not_there(project.folder, C[key]), key                           # so the stages say what to do
    assert C["DEM_SOURCES"] == [] and C["DEM_KIND"] == "automatic" and not project.modified     # heights from the stage Collect source DEMs
    assert C["COVER_PROVIDER"] == "automatic" and all(C[f"{pre}_SOURCE"] == "" and C[f"{pre}_CLASSES"] == [] for pre in ("ALL_VEG", "CROPS", "FOREST"))


def test_alaska_and_hawaii(tmp_path):
    """Alaska reaches past 180 degrees, and its rivers are in two HydroRIVERS files; Hawaii's are in none. NLCD's lower-48 map isn't asked there."""
    assert us_states.projection(["AK"]) == "EPSG:3338"                       # its standard projection, Alaska Albers
    assert "+lon_0=-158.76" in us_states.projection(["AK", "HI"])             # made to measure across 180: their middle, not the world's
    assert us_states.rough_scale(["AK"], 300) == pytest.approx(13_000_000, rel=0.1)
    ak, hi = Project.create("ak", tmp_path), Project.create("hi", tmp_path)
    us_states.fill(ak, ["AK"], 300)
    us_states.fill(hi, ["HI"], 300)
    shared = tmp_path / "sources" / "water" / "hydrorivers"
    assert load_config(ak.folder / "prep.toml")["WATER_LINES_SOURCE"] == [str(shared / f"HydroRIVERS_v10_{r}_shp.zip") for r in ("na", "ar")]
    assert not load_config(hi.folder / "prep.toml")["WATER_LINES_SOURCE"] and "hydrorivers" not in (hi.folder / "SOURCES.md").read_text(encoding="utf-8")
    from tiler.core.cover_catalog import NLCD
    assert not NLCD(2021).covers([-150.0, -157.8], [61.2, 21.3]).any()
    C = load_config(ak.folder / "prep.toml")                                 # Alaska alone: its own coastline and glaciers
    assert C["LAND_SOURCE"] == str(tmp_path / "sources" / us_states.DNR) and not C["LAND_WHERE"]
    assert C["ICE_SOURCE"] == str(tmp_path / "sources" / us_states.ALASKA_ICE) and C["UNMAPPED_SOURCE"] is None
    assert fetch.not_there(ak.folder, C["LAND_SOURCE"]) and "service: https://arcgis.dnr.alaska.gov" in (ak.folder / "SOURCES.md").read_text(encoding="utf-8")
    assert C["WATER_SOURCE"] == str(tmp_path / "sources" / us_states.HYDRO_3DHP) and C["WATER_SOURCE_LAYER"] == "hydro_3dhp_all_waterbody"
    assert "water/nhd/" not in (ak.folder / "SOURCES.md").read_text(encoding="utf-8")


def test_small_glaciers_are_judged_in_groups():
    """Two specks closer than the thinnest line count as one and stay; a speck alone goes; a big glacier stays."""
    from tiler.core.prep_inputs import ice_gap_m, ice_groups
    C = {"NOZZLE_MM": 0.4, "SCALE": 4000.0}                              # the thinnest line, 0.25 mm, is 1 m here
    assert ice_gap_m(C) == pytest.approx(1.0)
    pair, alone, big = [box(0, 0, 1, 1), box(1.8, 0, 2.8, 1)], box(10, 0, 11, 1), box(20, 0, 22, 2)
    assert ice_groups(C, [*pair, alone, big], 1.5).tolist() == [True, True, False, True]
    assert ice_groups(C, [box(0, 0, 1, 1), box(2.2, 0, 3.2, 1)], 1.5).tolist() == [False, False]   # 1.2 m apart: each alone


def test_land_around_the_state(tmp_path):
    """Washington with the land around: Idaho and Oregon from the Census file, Canada from Statistics Canada, the rest from Natural Earth;
    glaciers from the West's inventory. Alaska: Canada and the rest, but no other states."""
    wa, ak = Project.create("wa", tmp_path), Project.create("ak", tmp_path)
    us_states.fill(wa, ["WA"], 300, sea_mm=10, around=True)
    us_states.fill(ak, ["AK"], 1000, around=True)
    shared = tmp_path / "sources"
    C = load_config(wa.folder / "prep.toml")
    assert C["BORDER_MARGIN_MM"] == 20 and not C["BORDER_SEA_MM"] and not C["BORDER_MIN_PART_MM2"]          # as new projects have it
    assert C["UNMAPPED_SOURCE"] == [str(shared / p) for p in (us_states.OUTLINES, us_states.CANADA, us_states.COUNTRIES)]
    assert C["UNMAPPED_WHERE"] == ["STUSPS NOT IN ('WA')", "", "ADM0_A3 NOT IN ('USA', 'CAN')"]
    assert C["ICE_SOURCE"] == str(shared / us_states.WEST_ICE) and C["LAND_WHERE"] == "STUSPS IN ('WA')"
    assert fetch.read(wa.folder) and {ds.path: ds for ds in fetch.read(wa.folder)}[us_states.WEST_ICE_ZIP].files[0].by_hand
    assert wa.get("UNMAPPED_PATH") and wa.get("SURFACE_ICE_PATH")                   # the tiler paints them
    C = load_config(ak.folder / "prep.toml")
    assert C["UNMAPPED_SOURCE"] == [str(shared / us_states.CANADA), str(shared / us_states.COUNTRIES)] and C["UNMAPPED_WHERE"][0] == ""
    datasets = {ds.path: ds for ds in fetch.read(ak.folder)}
    assert datasets[us_states.CANADA].files[0].by_hand and datasets["ice/alaska_glaciers_2020/"].files[0].by_hand


def test_unmapped_stage_added_later(tmp_path):
    """A state-line project that gets the unmapped stage afterwards: the same land around as "around" would have given, on its list too.
    Greenland and Svalbard the same way; a project without a template gets nothing (its source stays to be set)."""
    from tiler.ui import greenland, neighbours, svalbard
    ny, around = Project.create("ny", tmp_path), Project.create("around", tmp_path)
    us_states.fill(ny, ["NY"], 300)
    us_states.fill(around, ["NY"], 300, around=True)
    assert "canada_provinces" not in (ny.folder / "SOURCES.md").read_text(encoding="utf-8")
    ny.add_stage("unmapped")
    assert neighbours.fill_unmapped(ny).startswith("Sources from the US states template")
    ny.save()
    C, want = load_config(ny.folder / "prep.toml"), load_config(around.folder / "prep.toml")
    assert C["UNMAPPED_SOURCE"] == want["UNMAPPED_SOURCE"] and C["UNMAPPED_WHERE"] == want["UNMAPPED_WHERE"] == ["STUSPS NOT IN ('NY')", "", "ADM0_A3 NOT IN ('USA', 'CAN')"]
    listed = {ds.path for ds in fetch.read(ny.folder)}
    assert {us_states.CANADA, us_states.COUNTRIES, us_states.OUTLINES} <= listed
    assert neighbours.fill_unmapped(ny) is None                           # a source of its own is kept
    text = (ny.folder / "SOURCES.md").read_text(encoding="utf-8")
    assert text.count(f"## {us_states.CANADA}\n") == 1

    ak = Project.create("ak", tmp_path)
    us_states.fill(ak, ["AK"], 300)                                         # its own coastline, no LAND_WHERE
    ak.add_stage("unmapped")
    neighbours.fill_unmapped(ak)
    assert ak.get("UNMAPPED_WHERE", which="prep") == ["", "ADM0_A3 NOT IN ('USA', 'CAN')"]

    for recipe in (greenland, svalbard):
        p = Project.create(recipe.NAME, tmp_path)
        recipe.fill(p, 1000)
        if p.has_stage("unmapped"):
            p.remove_stage("unmapped")
        p.add_stage("unmapped")
        neighbours.fill_unmapped(p)
        if recipe is greenland:
            assert p.get("UNMAPPED_WHERE", which="prep") == ["", "ADM0_A3 NOT IN ('GRL', 'CAN')"]
        assert us_states.COUNTRIES in {ds.path for ds in fetch.read(p.folder)}, recipe.NAME
    assert p.get("UNMAPPED_WHERE", which="prep") == "ADM0_A3 <> 'NOR'"

    plain = Project.create("plain", tmp_path)
    plain.add_stage("unmapped")
    assert neighbours.fill_unmapped(plain) is None and plain.get("UNMAPPED_SOURCE", which="prep") == ""


def test_a_filter_for_each_file(tmp_path):
    """Unmapped land from two files, each with its own filter (their attributes differ)."""
    _, prep = make_project(tmp_path)
    cx, cy = CENTRE
    a = box(cx + 2_000, cy - 3_000, cx + 4_000, cy + 3_000)
    gpd.GeoDataFrame({"state": ["x", "y"]}, geometry=[a, box(cx + 6_000, cy, cx + 7_000, cy + 1_000)], crs=CRS).to_file(tmp_path / "one.gpkg")
    gpd.GeoDataFrame({"country": ["z"]}, geometry=[box(cx - 7_000, cy, cx - 6_000, cy + 1_000)], crs=CRS).to_file(tmp_path / "two.gpkg")
    whole, n = read_union([tmp_path / "one.gpkg", tmp_path / "two.gpkg"], CRS, where=["state = 'x'", ""])
    assert n == 2 and whole.area == pytest.approx(a.area + 1e6)
    text = prep.read_text(encoding="utf-8")
    prep.write_text(text + '\n[unmapped]\nUNMAPPED_SOURCE = ["one.gpkg", "two.gpkg"]\nUNMAPPED_WHERE = ["state = \'x\'"]\nUNMAPPED_MIN_ISLAND_KM2 = 0.0\n',
                    encoding="utf-8")
    with pytest.raises(SystemExit, match="one per file"):
        load_config(prep)


def test_iowa_as_made_by_hand():
    """The recipe comes from a project set up by hand: the same rivers at its size."""
    scale = us_states.rough_scale(["IA"], 300)
    assert scale == pytest.approx(1_783_000, rel=0.05) and us_states.smallest_river_km2(1_783_000) == 2000
    assert us_states.smallest_river_km2(10_000) == 10


def test_several_states(tmp_path):
    """Pieces that two neighbours need are listed once; their lakes come from Collect surface water."""
    project = Project.create("two", tmp_path)
    us_states.fill(project, ["MO", "IA"], 500)
    assert project.get("LAND_WHERE", which="prep") == "STUSPS IN ('IA', 'MO')"
    assert load_config(project.folder / "prep.toml")["WATER_SOURCE"] == "" and "water/nhd/" not in (project.folder / "SOURCES.md").read_text(encoding="utf-8")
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
    plain, project = Project.create("plain", tmp_path), Project.create("sea", tmp_path)
    us_states.fill(plain, ["WA"], 300)
    us_states.fill(project, ["WA"], 300, 10)
    C = load_config(project.folder / "prep.toml")
    assert C["BORDER_SEA_MM"] == 10 and C["BORDER_MARGIN_MM"] == 0 and load_config(plain.folder / "prep.toml")["BORDER_SEA_MM"] is None
    assert fetch.not_there(project.folder, C["BORDER_NEIGHBOURS"])
    paths = [{f.path for ds in fetch.read(p.folder) for f in ds.files} for p in (plain, project)]
    assert paths[1] - paths[0] == {us_states.COUNTRIES} and us_states.download_bytes(["WA"], True) - us_states.download_bytes(["WA"]) == 5_103_737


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
    d.sea.setValue(10)                                                # no coast yet
    assert not d.sea.isEnabled() and d.sea_mm == 0 and "offshore" not in d.about.text()
    tick(d, "US-WI")
    assert d.sea.isEnabled() and d.sea_mm == 10 and "10 mm offshore" in d.about.text()
    d.edge.setCurrentIndex(1)                                         # the land around: no strip of sea, Canada by hand
    assert d.around and not d.sea.isEnabled() and d.sea_mm == 0 and "past the state line" in d.about.text() and "Statistics Canada" in d.about.text()
    d.edge.setCurrentIndex(0)
    d.kind.setCurrentIndex(0)
    assert d.states == [] and d.ok.isEnabled() and d.sea_mm == 0


def test_new_state_project_in_the_window(app, tmp_path):
    w = MainWindow(tmp_path / "projects", QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    w.error = lambda title, text: pytest.fail(text)
    w.new_project("Delaware", ["DE"], 250.0)
    assert w.tabs.currentWidget() is w.prep_tab and not w.isWindowModified()
    assert w.project.get("PRINT_SIZE_MM") == 250 and "Albers" in w.prep_tab.print_form.crs_note.text()
    tab = w.prep_tab                                                  # lakes from Collect surface water; one water file of your own or several
    tab.list.setCurrentItem(tab.items["water"])
    field = tab.fields["WATER_SOURCE"]
    assert w.project.get("WATER_SOURCE", which="prep") == "" and field.values() == [] and w.project.get("WATER_PROVIDER", which="prep") == "nhd"
    field.add([tmp_path / "projects" / "Delaware" / "one.gpkg"])
    one = w.project.get("WATER_SOURCE", which="prep")
    assert one == "one.gpkg" and field.values() == [one]
    field.add([tmp_path / "projects" / "Delaware" / "more.gpkg"])
    assert w.project.get("WATER_SOURCE", which="prep") == [one, "more.gpkg"]
    field.list.setCurrentRow(1)
    field.remove()
    assert w.project.get("WATER_SOURCE", which="prep") == one
    tab.stop()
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


def test_strip_of_sea_in_the_stage(tmp_path):
    """From the settings to the border: the width on the print, the print size with the sea in it, neighbours from both files."""
    _, prep = make_project(tmp_path, overrides={"paths": {"BORDER_PATH": "interim/outer_border.gpkg"}})
    (tmp_path / "outer_border.gpkg").unlink()
    cx, cy = CENTRE
    mine, theirs, abroad = box(cx - 20_000, cy - 10_000, cx, cy + 10_000), box(cx, cy - 10_000, cx + 20_000, cy + 10_000), box(cx - 60_000, cy - 40_000, cx + 60_000, cy - 10_000)
    gpd.GeoDataFrame({"name": ["mine", "theirs"]}, geometry=[mine, theirs], crs=CRS).to_file(tmp_path / "land_source.gpkg", driver="GPKG")
    world = gpd.GeoDataFrame({"name": ["home", "abroad"]}, geometry=[mine.union(theirs), abroad.segmentize(1_000)], crs=CRS).to_crs(4326)
    world.to_file(tmp_path / "world.gpkg", driver="GPKG")
    plain = """
[outer_border]
BORDER_MARGIN_MM = 0
BORDER_CLOSE_GAPS_MM = 2.0
BORDER_SMOOTH_MM = 0.5
BORDER_SMOOTH_PASSES = 3
BORDER_STRAIGHT_MIN_MM = 60.0
BORDER_MIN_PART_PERCENT = 0
"""
    text = prep.read_text(encoding="utf-8").replace("[land_mask]", "[land_mask]\nLAND_WHERE = \"name = 'mine'\"") + plain
    prep.write_text(text, encoding="utf-8")

    def border():
        run("tiler.core.prep_inputs", prep, "--only", "outer_border")
        return gpd.read_file(tmp_path / "interim" / "outer_border.gpkg").union_all()
    assert border().symmetric_difference(mine).area < 1
    sea = "BORDER_SEA_MM = 5.0\nBORDER_NEIGHBOURS = \"world.gpkg\"\nBORDER_NEIGHBOURS_WHERE = \"name <> 'home'\"\n"
    prep.write_text(text + sea, encoding="utf-8")
    g = border()
    mm = load_config(prep)["SCALE"] / 1000
    x0, y0, x1, y1 = g.bounds
    assert max(x1 - x0, y1 - y0) / mm == pytest.approx(80) and (cx - 20_000 - x0) / mm == pytest.approx(5, abs=0.05)
    assert (y1 - cy - 10_000) / mm == pytest.approx(5, abs=0.05) and max(x1 - cx, cy - 10_000 - y0) < 0.15 * mm       # half a step of the line half way
    assert g.intersection(theirs.union(abroad)).area < 0.01 * mm ** 2
    assert "Outermost border: up to date" in run("tiler.core.prep_inputs", prep, "--only", "outer_border")
    (tmp_path / "world.gpkg").unlink()
    assert "world.gpkg" in run("tiler.core.prep_inputs", prep, "--status").split("\n")[1]


def test_small_parts_are_judged_at_the_final_scale(tmp_path):
    """A speck far off sets the scale at first and makes a near island look too small; once the speck is left out, the island is big enough."""
    _, prep = make_project(tmp_path, overrides={"paths": {"BORDER_PATH": "interim/outer_border.gpkg"}})
    (tmp_path / "outer_border.gpkg").unlink()
    cx, cy = CENTRE
    main, near, speck = box(cx - 20_000, cy - 10_000, cx, cy + 10_000), box(cx + 5_000, cy, cx + 6_000, cy + 1_000), box(cx + 200_000, cy, cx + 200_100, cy + 100)
    gpd.GeoDataFrame({"name": ["main", "near", "speck"]}, geometry=[main, near, speck], crs=CRS).to_file(tmp_path / "land_source.gpkg", driver="GPKG")
    prep.write_text(prep.read_text(encoding="utf-8") + """
[outer_border]
BORDER_MARGIN_MM = 0
BORDER_CLOSE_GAPS_MM = 2.0
BORDER_SMOOTH_MM = 0.5
BORDER_SMOOTH_PASSES = 3
BORDER_STRAIGHT_MIN_MM = 60.0
BORDER_MIN_PART_PERCENT = 0
BORDER_MIN_PART_MM2 = 1.0
""", encoding="utf-8")
    run("tiler.core.prep_inputs", prep, "--only", "outer_border")
    g = gpd.read_file(tmp_path / "interim" / "outer_border.gpkg").union_all()
    assert g.contains(near.centroid) and not g.intersects(speck) and g.bounds[2] == pytest.approx(cx + 6_000)


def test_several_water_files(tmp_path):
    """Lakes spread over two files, one of them in both, give what one file gives."""
    _, prep = make_project(tmp_path, variant="veg")
    run("tiler.core.prep_inputs", prep, "--only", "land_mask,water")
    whole = gpd.read_file(tmp_path / "interim" / "water_mask.gpkg").union_all()
    lakes = gpd.read_file(tmp_path / "lakes.gpkg")
    lakes.iloc[:2].to_file(tmp_path / "a.gpkg")
    lakes.iloc[1:].to_file(tmp_path / "b.gpkg")
    assert read_union([tmp_path / "a.gpkg", tmp_path / "b.gpkg"], CRS)[1] == len(lakes) + 1
    set_line(prep, "WATER_SOURCE", '["a.gpkg", "b.gpkg"]')
    out = run("tiler.core.prep_inputs", prep, "--only", "water")
    assert "a.gpkg and b.gpkg" in out
    assert gpd.read_file(tmp_path / "interim" / "water_mask.gpkg").union_all().symmetric_difference(whole).area < 1
    assert "Surface water: up to date" in run("tiler.core.prep_inputs", prep, "--only", "water")


def test_several_files_of_rivers_as_lines(tmp_path):
    """Rivers drawn as lines spread over two files give what one file gives."""
    _, prep = make_project(tmp_path, variant="veg")
    lines = gpd.GeoDataFrame({"UPLAND_SKM": [5000, 5000]}, geometry=[shapely.LineString([(CENTRE[0] - 3000, CENTRE[1] + d), (CENTRE[0] + 3000, CENTRE[1] + d)])
                                                                     for d in (-2000, 2000)], crs=CRS)
    lines.to_file(tmp_path / "rivers.gpkg")
    lines.iloc[:1].to_file(tmp_path / "r1.gpkg")
    lines.iloc[1:].to_file(tmp_path / "r2.gpkg")
    set_line(prep, "WATER_SOURCE", '""\nWATER_LINES_SOURCE = "rivers.gpkg"\nWATER_LINES_WIDTH_M = 200.0')
    run("tiler.core.prep_inputs", prep, "--only", "land_mask,water")
    whole = gpd.read_file(tmp_path / "interim" / "water_mask.gpkg").union_all()
    assert len(shapely.get_parts(whole)) == 2
    set_line(prep, "WATER_LINES_SOURCE", '["r1.gpkg", "r2.gpkg"]')
    assert "r1.gpkg and r2.gpkg" in run("tiler.core.prep_inputs", prep, "--only", "water")
    assert gpd.read_file(tmp_path / "interim" / "water_mask.gpkg").union_all().symmetric_difference(whole).area < 1
