"""New projects for the countries of Europe, North and South America (the basic Countries recipe), and LAND_BOX, which leaves out a country's
far-off parts."""
import math
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import geopandas as gpd
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from shapely.geometry import Point, Polygon, box

from synthetic import CENTRE, CRS, make_project, run
from test_graph import synthetic_graph
from test_nodes import read
from tiler.core import fetch
from tiler.core.graph import Graph
from tiler.core.prep_tools import read_union
from tiler.ui import countries, regions
from tiler.ui.main_window import MainWindow
from tiler.ui.new_project import AROUND, ONLY, NewProjectDialog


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
    assert g.links("paint")["layers"] == ["veg", "forest", "water", "ice"] and g.links("ice")["data"] == ["glacier_data"] and g.settings("info")["region"] == "France"
    border = g.settings("border")
    if edge == "around":
        assert g.settings("unmapped")["source"] == "" and border["margin_mm"] > 0
        assert [(p, w) for p, w, _ in g.kind("unmapped").around(g.ctx("unmapped"))] == [(gisco, "CNTR_ID NOT IN ('FR')")]
    else:
        assert "unmapped" not in g.ids and border["margin_mm"] == 0 and border["min_part_mm2"] == 25
    assert border["sea_mm"] == (10 if edge == "sea" else 0)
    files = [f for ds in fetch.read(g.folder) for f in ds.files]
    assert [f.path for f in files] == [countries.GISCO] and not files[0].by_hand


def test_glaciers_only_where_there_are_any(tmp_path):
    ids = {c: countries.graph(tmp_path / c, c, 300).ids for c in ("CH", "NO", "BR", "GP", "DE")}
    assert [c for c, i in ids.items() if "glacier_data" in i and "ice" in i] == ["CH", "NO"]
    assert "lakes and glaciers" in countries.about("CH", 300, 0) and "glaciers" not in countries.about("BR", 300, 0)


def test_world_file_in_a_utm_zone(tmp_path):
    """Countries on the other side of the world come out of a UTM zone with infinite coordinates: they are cut to the area first, or left out."""
    from shapely.geometry import box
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
    """One feature, two parts far apart: Only within (LAND_BOX) keeps only the one inside it, for the border (and so the scale) and the land mask."""
    make_project(tmp_path)
    cx, cy = CENTRE
    main, far = Point(cx, cy).buffer(11_000), Point(cx + 300_000, cy).buffer(8_000)
    gpd.GeoDataFrame({"code": ["X"]}, geometry=[main.union(far)], crs=CRS).to_crs(4326).to_file(tmp_path / "land_source.gpkg")
    w, s, e, n = gpd.GeoSeries([main.buffer(5_000)], crs=CRS).to_crs(4326).total_bounds
    g = synthetic_graph(tmp_path, margin_mm=0, close_gaps_mm=55.0, smooth_mm=5.0, smooth_passes=4, straight_min_mm=60.0, min_part_percent=5.0)
    g.set("region", "box", [w, s, e, n])
    g.save()
    out = run("tiler.core.graph", tmp_path, "--to", "land")
    border = read(tmp_path, "border", "outer_border.gpkg").union_all()
    land = read(tmp_path, "land", "land_mask.gpkg").union_all()
    assert border.symmetric_difference(main).area < 1e-3 * main.area and land.symmetric_difference(main).area < 1e-3 * main.area
    x0, _, x1, _ = border.bounds
    assert f"1 : {(x1 - x0) / 80 * 1000:,.0f}" in out, out                       # 80 mm across the part kept
    g.set("region", "box", [1, 2, 0, 3])
    assert g.problems("region") == ["Only within must be west, south, east, north in degrees"]


def test_dialog_and_window(app, tmp_path):
    d = NewProjectDialog(tmp_path)
    d.pick("FR")
    assert d.name.text() == "France" and d.ok.isEnabled() and d.region == countries.NAME and d.country == "FR" and d.states == []
    assert d.form.isRowVisible(d.edge) and d.around and not d.sea.isEnabled() and "GISCO" in d.about.text()
    d.edge.setCurrentIndex(ONLY)
    assert d.edge.currentText() == "Region Only" and d.sea.isEnabled() and d.sea_mm == 20
    d.pick("CH")                                                    # one at a time; no coast
    assert d.codes == ["CH"] and not d.sea.isEnabled() and d.sea_mm == 0
    d.edge.setCurrentIndex(AROUND)
    assert d.around and "Extends past the border" in d.about.text()
    w = MainWindow(tmp_path / "projects", QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    w.error = lambda title, text: pytest.fail(text)
    w.new_project("Switzerland", print_mm=400.0, around=True, country="CH")
    g = w.graph_tab.graph
    assert w.tabs.currentWidget() is w.graph_tab and g.settings("region")["where"] == "CNTR_ID = 'CH'" and "unmapped" in g.ids
    assert g.settings("region")["neighbours_where"] == "CNTR_ID NOT IN ('CH')"
    w.graph_tab.stop()


def test_world_file_on_a_map_of_one_place(tmp_path):
    """Antarctica and Indonesia used to come out inside out, over all of a far-off map, and a border along a parallel as a straight line."""
    path = tmp_path / "world.gpkg"
    coast = [(lon, -70 + 5 * math.sin(lon / 9)) for lon in range(180, -181, -1)]
    world = {"AQ": Polygon([(-180, -90), (180, -90), *coast]), "parallel": box(-139, 50, -114, 60), "east": box(178, 66, 180, 67), "west": box(-180, 66, -178, 67),
             "north": box(-40, 82, -30, 84), "far side": box(95, -10, 141, 6)}
    gpd.GeoDataFrame({"CNTR_ID": list(world)}, geometry=list(world.values()), crs=4326).to_file(path)
    def near(crs, *b):
        return read_union(str(path), crs, touching=box(*b), cut=True)
    bc = "+proj=aea +lat_1=50.26 +lat_2=58.05 +lat_0=54.16 +lon_0=-126.55 +datum=WGS84 +units=m +no_defs"
    g, n = near(bc, -1_200_000, -900_000, 1_200_000, 1_000_000)
    right = gpd.GeoSeries([world["parallel"].segmentize(0.01)], crs=4326).to_crs(bc).iloc[0]
    assert n == 1 and g.symmetric_difference(right).area < 1e-4 * right.area                      # on 60 N, too
    assert near("EPSG:32717", 0, 9_400_000, 1_200_000, 10_200_000)[1] == 0                        # Ecuador, in its UTM zone: what lies on the far side of the world
    chukotka = "+proj=aea +lat_1=63 +lat_2=70 +lat_0=67 +lon_0=-180 +datum=WGS84 +units=m +no_defs"
    assert near(chukotka, -400_000, -400_000, 400_000, 400_000)[1] == 2                           # on both sides of 180 degrees
    assert near("EPSG:3413", -1_000_000, -1_000_000, 1_000_000, 1_000_000)[1] == 1                # the pole is in the map
