"""New projects for the countries of Europe, North and South America (the basic Countries recipe), and LAND_BOX, which leaves out a country's
far-off parts."""
import os
import subprocess
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import geopandas as gpd
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from shapely.geometry import Point

from synthetic import CENTRE, CRS, ROOT, make_project
from test_pipeline import run
from test_sources import set_line
from tiler.core import fetch
from tiler.core.graph import Graph
from tiler.ui import countries, regions
from tiler.ui.main_window import MainWindow
from tiler.ui.new_project import NewProjectDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_every_country_of_three_continents():
    """Every country of Europe and the Americas in the place tree has a recipe; Greenland keeps its own, Svalbard (a part of Norway) too."""
    world = regions.world()
    wanted = {k["c"] for c in world["k"] if c["n"] in ("Europe", "North America", "South America") for k in c["k"]}
    missing = {c for c in wanted if regions.recipe_of(c) is None}
    assert missing == {"UM"}                                         # a dozen specks over the Pacific
    assert regions.recipe_of("GL").name == "Greenland" and regions.recipe_of("NO-21").name == "Svalbard"
    assert regions.recipe_of("NO").name == regions.recipe_of("BR").name == countries.NAME
    assert regions.recipe_of("US-IA").name == regions.US_STATES and regions.recipe_of("JP") is None


def test_data():
    """Far-off parts are boxed out (French Guiana from France, the Canaries from Spain, Alaska from the US); places inside another country's
    feature are cut out of it; small countries get their UTM zone."""
    d = countries.data()
    assert d["FR"]["where"] == "CNTR_ID = 'FR'" and d["FR"]["box"][0] > -10 and d["FR"]["coast"]
    assert d["GF"]["where"] == "CNTR_ID = 'FR'" and d["GF"]["of"] == "FR" and d["GF"]["box"][1] < 5 < d["GF"]["box"][3]
    assert d["ES"]["box"][1] > 35 and d["US"]["box"][3] < 50 and "box" not in d["DE"]
    assert d["GR"]["where"] == "CNTR_ID = 'EL'" and d["GB"]["where"] == "CNTR_ID = 'UK'"
    assert d["GY"]["where"] == "CNTR_ID IN ('GY', 'XXY')"           # Essequibo, with the country that administers it
    assert d["LU"]["crs"] == 32632 and not d["LU"]["coast"] and not d["CH"]["coast"]
    assert countries.projection("LU") == "EPSG:32632" and countries.projection("RU").startswith("+proj=")


@pytest.mark.parametrize("edge", ["line", "around", "sea"])
def test_recipe(tmp_path, edge):
    g = Graph.load(countries.fill(tmp_path / "p", "FR", 500, sea_mm=10 if edge == "sea" else 0, around=edge == "around"))
    gisco = str(tmp_path / "sources" / countries.GISCO)
    assert {i: g.problems(i) for i in g.ids if g.problems(i)} == {}
    region = g.settings("region")
    assert g.ctx("region").path(region["source"]) == gisco and region["where"] == "CNTR_ID = 'FR'" and region["box"] == countries.data()["FR"]["box"]
    assert g.ctx("region").path(region["neighbours"]) == gisco and region["neighbours_where"] == "CNTR_ID NOT IN ('FR')"
    assert g.links("paint")["layers"] == ["veg", "forest", "water"] and "ice" not in g.ids and g.settings("info")["region"] == "France"
    border = g.settings("border")
    if edge == "around":
        assert g.settings("unmapped")["source"] == "" and border["margin_mm"] > 0
        assert [(p, w) for p, w, _ in g.kind("unmapped").around(g.ctx("unmapped"))] == [(gisco, "CNTR_ID NOT IN ('FR')")]
    else:
        assert "unmapped" not in g.ids and border["margin_mm"] == 0 and border["min_part_mm2"] == 25
    assert border["sea_mm"] == (10 if edge == "sea" else 0)
    files = [f for ds in fetch.read(g.folder) for f in ds.files]
    assert [f.path for f in files] == [countries.GISCO] and not files[0].by_hand


def test_world_file_in_a_utm_zone(tmp_path):
    """Countries on the other side of the world come out of a UTM zone with infinite coordinates: they are cut to the area first, or left out."""
    from shapely.geometry import box
    from tiler.core.prep_inputs import read_union
    path = tmp_path / "world.gpkg"
    gpd.GeoDataFrame({"CNTR_ID": ["LU", "BE", "NZ", "RU"]}, geometry=[box(5.7, 49.4, 6.5, 50.2), box(2.5, 49.5, 5.7, 51.5), box(166, -47, 178, -34),
                                                                     box(19, 41, 180, 82)], crs=4326).to_file(path)
    near = gpd.GeoSeries([box(5.5, 49.2, 6.7, 50.4)], crs=4326).to_crs(32632).iloc[0]
    g, n = read_union(str(path), "EPSG:32632", where="CNTR_ID <> 'LU'", touching=near)
    assert n == 1 and g.is_valid and not g.is_empty and g.bounds[0] > 0                     # Belgium; Russia's far side and New Zealand gone
    g, n = read_union(str(path), "EPSG:32632", where="CNTR_ID <> 'LU'", touching=near, cut=True)
    assert g.is_valid and g.within(near.envelope.buffer(1))


def test_scale_warning():
    assert countries.check_scale("VA", 300) and not countries.check_scale("FR", 300)


def test_land_box(tmp_path):
    """One feature, two parts far apart: LAND_BOX keeps only the one inside it, for the border (and so the scale) and the land mask."""
    from test_pipeline import load_config as load_build
    cfg, prep = make_project(tmp_path, overrides={"paths": {"BORDER_PATH": "interim/outer_border.gpkg", "OVERHANG_PATH": "interim/outer_border.gpkg"}})
    cx, cy = CENTRE
    main, far = Point(cx, cy).buffer(11_000), Point(cx + 300_000, cy).buffer(8_000)
    gpd.GeoDataFrame({"code": ["X"]}, geometry=[main.union(far)], crs=CRS).to_crs(4326).to_file(tmp_path / "land_source.gpkg")
    w, s, e, n = gpd.GeoSeries([main.buffer(5_000)], crs=CRS).to_crs(4326).total_bounds
    set_line(prep, "LAND_SOURCE", f'"land_source.gpkg"\nLAND_BOX = [{w}, {s}, {e}, {n}]')
    prep.write_text(prep.read_text(encoding="utf-8") + "\n[outer_border]\nBORDER_MARGIN_MM = 0\nBORDER_CLOSE_GAPS_MM = 55.0\nBORDER_SMOOTH_MM = 5.0\n"
                    "BORDER_SMOOTH_PASSES = 4\nBORDER_STRAIGHT_MIN_MM = 60.0\nBORDER_MIN_PART_PERCENT = 5.0\n", encoding="utf-8")
    run("tiler.core.prep_inputs", prep)
    border = gpd.read_file(tmp_path / "interim" / "outer_border.gpkg").union_all()
    land = gpd.read_file(tmp_path / "interim" / "land_mask.gpkg").union_all()
    assert border.symmetric_difference(main).area < 1e-3 * main.area and land.symmetric_difference(main).area < 1e-3 * main.area
    x0, _, x1, _ = border.bounds
    assert (x1 - x0) / load_build(cfg).MM_TO_M == pytest.approx(80)
    set_line(prep, "LAND_BOX", "[1, 2, 0, 3]")
    r = subprocess.run([sys.executable, "-m", "tiler.core.prep_inputs", str(prep)], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    assert r.returncode != 0 and "LAND_BOX must be" in r.stdout + r.stderr


def test_dialog_and_window(app, tmp_path):
    d = NewProjectDialog(tmp_path)
    d.pick("FR")
    assert d.name.text() == "France" and d.ok.isEnabled() and d.region == countries.NAME and d.country == "FR" and d.states == []
    assert d.form.isRowVisible(d.edge) and d.edge.itemText(0) == "Border" and d.sea.isEnabled() and "GISCO" in d.about.text()
    d.pick("CH")                                                    # one at a time; no coast
    assert d.codes == ["CH"] and not d.sea.isEnabled() and d.sea_mm == 0
    d.edge.setCurrentIndex(1)
    assert d.around and "Extends past the border" in d.about.text()
    w = MainWindow(tmp_path / "projects", QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    w.error = lambda title, text: pytest.fail(text)
    w.new_project("Switzerland", print_mm=400.0, around=True, country="CH")
    g = w.graph_tab.graph
    assert w.tabs.currentWidget() is w.graph_tab and g.settings("region")["where"] == "CNTR_ID = 'CH'" and "unmapped" in g.ids
    assert g.settings("region")["neighbours_where"] == "CNTR_ID NOT IN ('CH')"
    w.graph_tab.stop()
