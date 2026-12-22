"""New projects for Svalbard: coast, glaciers and lakes from the Norwegian Polar Institute's S100 shapefiles, every island kept."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import geopandas as gpd
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from shapely.geometry import box

from tiler.core import fetch
from tiler.core.graph import Graph
from tiler.core.prep_tools import read_union
from tiler.ui import svalbard
from tiler.ui.main_window import MainWindow
from tiler.ui.new_project import NewProjectDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_recipe(tmp_path):
    """Its graph has no problems; one zip, no login, used by three nodes; every island kept; no neighbouring land."""
    g = Graph.load(svalbard.fill(tmp_path / "s", 1000))
    zipped = tmp_path / "sources" / svalbard.S100
    assert {i: g.problems(i) for i in g.ids if g.problems(i)} == {}
    assert g.settings("region")["crs"] == "EPSG:25833" and g.settings("border")["min_part_percent"] == 0 and g.settings("border")["margin_mm"] == 20
    path = lambda node, key: g.ctx(node).path(g.settings(node)[key])
    assert path("region", "source") == str(zipped / "NP_S100_SHP" / "S100_Land_f.shp")
    assert path("ice", "source") == str(zipped / "NP_S100_SHP" / "S100_Isbreer_f.shp")
    assert path("water_data", "files") == str(zipped / "NP_S100_SHP" / "S100_Vann_f.shp") and g.settings("water_data")["where"].isascii()
    assert "unmapped" not in g.ids and "forest" not in g.ids and g.settings("veg")["classes"] is None
    files = [f for ds in fetch.read(g.folder) for f in ds.files]
    assert [f.path for f in files] == [svalbard.S100] and not files[0].by_hand and "10.21334/npolar.2014.645336c7" in files[0].get("cite")
    assert fetch.not_there(g.folder, path("region", "source")) == [svalbard.S100]
    assert svalbard.by_hand() == [] and svalbard.download_bytes() == svalbard.S100_BYTES
    assert g.settings("info")["region"] == "Svalbard"


def test_water_filter_in_ascii(tmp_path):
    """S100's .cpg says 'ISO 885910', which GDAL reads as ISO-8859-1: a filter with 'ø' in it would match nothing. The recipe's keeps lakes and
    rivers and leaves out dry lake beds."""
    path = tmp_path / "S100_Vann_f.shp"
    kinds = ["Innsjø", "ElvBekk", "TørrInnsjø"]
    gpd.GeoDataFrame({"OBJTYPE": kinds}, geometry=[box(i * 10, 0, i * 10 + 1 + i, 1) for i in range(3)], crs=svalbard.CRS).to_file(
        path, encoding="ISO-8859-1")
    path.with_suffix(".cpg").write_bytes(b"ISO 885910")
    assert list(gpd.read_file(path)["OBJTYPE"]) == kinds                                       # read right
    g, n = read_union(str(path), svalbard.CRS, where=svalbard.WATER_WHERE)
    assert n == 2 and g.area == pytest.approx(1 + 2)


def test_dialog_and_window(app, tmp_path):
    d = NewProjectDialog(tmp_path)
    d.pick("NO-21")
    assert d.name.text() == "Svalbard" and d.ok.isEnabled() and d.region == "Svalbard" and d.states == []
    assert not d.map_part.isHidden() and not d.form.isRowVisible(d.edge) and "S100" in d.about.text()
    w = MainWindow(tmp_path / "projects", QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    w.error = lambda title, text: pytest.fail(text)
    w.new_project("Svalbard", print_mm=800.0, region="Svalbard")
    assert w.tabs.currentWidget() is w.graph_tab and w.graph_tab.graph.settings("print")["size_mm"] == 800
    assert w.graph_tab.graph.settings("water_data")["where"] == svalbard.WATER_WHERE
    w.graph_tab.stop()
