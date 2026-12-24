"""New projects for states and provinces of other countries than the US: the list, the recipe, the dialog, and a run on a stand-in for GADM's file."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import zipfile

import geopandas as gpd
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from shapely.geometry import box

from synthetic import run
from test_nodes import read
from tiler.core import fetch
from tiler.core.common import parse_crs
from tiler.core.graph import Graph
from tiler.ui import countries, country_states, regions
from tiler.ui.main_window import MainWindow
from tiler.ui.new_project import ONLY, NewProjectDialog
from tiler.ui.project import check_name


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_data(tmp_path):
    """Every place is in the tree, has a usable extent, projection and name, and no GADM unit is in two places of the same level."""
    tree = {n["c"]: above for n, above, _ in regions._flat() if "c" in n}
    for code in country_states.codes():
        assert code in tree and regions.recipe_of(code).name == country_states.NAME, code
        w, s, e, n = country_states.bounds([code])
        assert -360 < w < e < 360 and -90 < s < n < 90 and e - w < 180, code
        assert parse_crs(country_states.projection([code])).is_projected, code
        check_name(country_states.in_words([code]), tmp_path)
    for country, c in country_states.data().items():
        for level in {len(tree[k]) for k in c["states"]}:
            units = [u for k, s in c["states"].items() if len(tree[k]) == level for u in s["g"]]
            assert len(units) == len(set(units)) and not set(units) & set(c.get("water", [])), country
        assert country in countries.data() and c["bytes"] > 0


def test_matched_by_hand():
    """Where GADM's codes or names lead to another place, or it has older units than ISO."""
    units = lambda code: country_states._states([code])[0]["g"]
    assert units("RU-MOW") == ["RUS.43_1"] and units("RU-MOS") == ["RUS.44_1"]         # GADM gives the region the city's code
    assert units("RU-ALT") == ["RUS.2_1"] and units("RU-AL") == ["RUS.16_1"]
    assert units("GB-ENG") == ["GBR.1_1"] and units("GB-SCT") == ["GBR.3_1", "NA"]     # with the north of Shetland
    assert len(units("NO-30")) == 3 and len(units("IE-U")) == 3 and len(units("RS-VO")) == 7
    assert country_states.box(["CL-VS"]) and country_states.bounds(["CL-VS"])[0] > -75  # Easter Island left out
    assert country_states.bounds(["RU-CHU"])[0] < -180                                  # across 180 degrees
    assert regions.recipe_of("NO-21").name == "Svalbard" and regions.recipe_of("US-IA").name == regions.US_STATES
    assert country_states.on_a_coast(["MX-YUC"]) and not country_states.on_a_coast(["DE-TH"]) and not country_states.on_a_coast(["BO-L"])
    assert country_states.has_glaciers(["CA-BC"]) and not country_states.has_glaciers(["BR-SP"])


@pytest.mark.parametrize("edge", ["line", "around", "sea"])
def test_recipe(tmp_path, edge):
    places = ["MX-YUC", "MX-CAM"]
    g = Graph.load(country_states.fill(tmp_path / "p", places, 300, sea_mm=10 if edge == "sea" else 0, around=edge == "around"))
    gadm, gisco = str(tmp_path / "sources" / country_states.gadm(places)), str(tmp_path / "sources" / countries.GISCO)
    assert {i: g.problems(i) for i in g.ids if g.problems(i)} == {}
    region = g.settings("region")
    assert g.ctx("region").path(region["source"]) == gadm and region["where"].startswith("GID_1 IN ('MEX.")
    assert g.ctx("region").path(region["neighbours"]) == gisco and region["neighbours_where"] == "CNTR_ID NOT IN ('MX')"
    assert g.settings("info")["region"] == "Yucatán and Campeche" and g.links("paint")["layers"] == ["veg", "forest", "water"]
    if edge == "around":
        assert g.settings("unmapped")["where"] == [country_states.others_where(places), "CNTR_ID NOT IN ('MX')"]
        assert [g.ctx("unmapped").path(f) for f in g.settings("unmapped")["source"]] == [gadm, gisco]
    else:
        assert "unmapped" not in g.ids and g.settings("border")["margin_mm"] == 0
    assert g.settings("border")["sea_mm"] == (10 if edge == "sea" else 0)
    files = [f for ds in fetch.read(g.folder) for f in ds.files]
    assert [f.path for f in files] == [country_states.gadm(places), countries.GISCO] and not any(f.by_hand for f in files)
    with pytest.raises(ValueError):
        country_states.graph(tmp_path / "q", ["MX-YUC", "CA-BC"], 300)


@pytest.mark.parametrize("around", [False, True])
def test_run(tmp_path, around):
    """Two states and a neighbouring country, as packed GeoJSON and GeoPackage: only the picked state is land, the others are unmapped land."""
    places = ["MX-YUC"]
    folder = country_states.fill(tmp_path / "p", places, 100, around=around)
    own = country_states._states(places)[0]["g"][0]
    gadm, gisco = tmp_path / "sources" / country_states.gadm(places), tmp_path / "sources" / countries.GISCO
    for f in (gadm, gisco):
        f.parent.mkdir(parents=True, exist_ok=True)
    plain = tmp_path / gadm.name.removesuffix(".zip")
    gpd.GeoDataFrame({"GID_1": [own, "MEX.99_1"]}, geometry=[box(-90, 20, -89, 21), box(-91, 20, -90, 21)], crs=4326).to_file(plain, driver="GeoJSON")
    with zipfile.ZipFile(gadm, "w") as z:
        z.write(plain, plain.name)
    gpd.GeoDataFrame({"CNTR_ID": ["MX", "GT"]}, geometry=[box(-91, 20, -89, 21), box(-90.02, 19, -89, 19.99)], crs=4326).to_file(gisco)
    (folder / "SOURCES.md").unlink()                                 # the stand-in has another size than listed
    run("tiler.core.graph", folder, "--to", "unmapped" if around else "land")
    crs = country_states.projection(places)
    to = lambda *b: gpd.GeoSeries([box(*b)], crs=4326).to_crs(crs).iloc[0]
    land = read(folder, "land", "land_mask.gpkg").union_all()
    assert land.symmetric_difference(to(-90, 20, -89, 21)).area < 0.01 * land.area
    if around:
        rest = read(folder, "unmapped", "unmapped_land.gpkg").union_all()
        assert rest.intersects(to(-90.2, 20.4, -90.1, 20.6)) and rest.intersects(to(-89.6, 19.8, -89.4, 19.9)) and rest.intersection(land).area < 1


def test_second_level(tmp_path):
    """Where GADM's first level is another division than the tree's, its second is used."""
    assert country_states.where(["LU-ES"]).startswith("GID_2 IN ('LUX.3.") and country_states.gadm(["LU-ES"]).endswith("gadm41_LUX_2.json.zip")
    assert country_states.others_where(["GR-M"]).startswith("GID_2 NOT IN (") and "level 2" in country_states.sources_list("p", ["GR-M"])
    assert len(country_states._states(["FI-16"])[0]["g"]) == 3 and regions.recipe_of("SI-061") and regions.recipe_of("SI-070")
    assert not regions.recipe_of("SI-050") and not regions.recipe_of("SI-213")      # Koper, which GADM has as it was before Ankaran left it
    g = Graph.load(country_states.fill(tmp_path / "p", ["GR-M"], 300))
    assert g.settings("region")["where"].startswith("GID_2 IN") and not any(g.problems(i) for i in g.ids)


def test_dialog_and_window(app, tmp_path):
    d = NewProjectDialog(tmp_path)
    d.pick("DE-BY", "DE-BW")
    assert d.codes == ["DE-BW", "DE-BY"] and d.region == country_states.NAME and d.provinces == d.codes and d.states == [] and d.country is None
    assert d.name.text() == "Baden-Württemberg and Bayern" and d.ok.isEnabled() and not d.sea.isEnabled() and "GADM" in d.about.text()
    assert d.form.isRowVisible(d.edge) and d.around
    d.edge.setCurrentIndex(ONLY)
    d.pick("CA-BC")                                                 # another country: the others are unticked
    assert d.codes == ["CA-BC"] and d.sea.isEnabled()
    d.pick("CA")                                                    # the country itself: another recipe
    assert d.codes == ["CA"] and d.provinces == [] and d.country == "CA"
    d.pick("US-IA")
    d.pick("MX-YUC")
    assert d.codes == ["MX-YUC"] and d.states == []
    w = MainWindow(tmp_path / "projects", QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    w.error = lambda title, text: pytest.fail(text)
    w.new_project("Bavaria", print_mm=400.0, around=True, provinces=["DE-BY"])
    g = w.graph_tab.graph
    assert w.tabs.currentWidget() is w.graph_tab and "GID_1 IN ('DEU." in g.settings("region")["where"] and "unmapped" in g.ids
    w.graph_tab.stop()
