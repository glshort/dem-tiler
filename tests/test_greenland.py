"""New projects for Greenland: GIMP's masks as coast and glaciers, in the cell size the print needs."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from tiler.core import accounts, fetch
from tiler.core.graph import Graph
from tiler.core.nodes.region import Outline
from tiler.ui import greenland, us_states
from tiler.ui.main_window import MainWindow
from tiler.ui.new_project import NewProjectDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_recipe(tmp_path):
    """Its graph has no problems; the masks are listed in all three sizes, but a map wants only one; NASA's need a login, Statistics Canada a browser."""
    g = Graph.load(greenland.fill(tmp_path / "g", 1000))
    shared = tmp_path / "sources"
    assert {i: g.problems(i) for i in g.ids if g.problems(i)} == {}
    region = g.settings("region")
    assert region["crs"] == "EPSG:3413" and region["values"] == [0] and g.settings("ice")["values"] == [1]
    outline = Outline.made(g.ctx("region"), g.kind("region").found(g.ctx("region")))
    assert outline.files == [str(shared / greenland.OCEAN / "{cell}m")] and outline.cells == [90, 30, 15]
    assert outline.at(None) == [str(shared / greenland.OCEAN / "90m")]                          # no border yet: the coarsest
    assert outline.at(25.0)[0].endswith("15m") and outline.at(40.0)[0].endswith("30m")              # a mask cell of 25 m: a small part at a big scale
    assert g.settings("ice")["cells"] == [90, 30, 15] and g.settings("unmapped")["where"] == ["", "ADM0_A3 NOT IN ('GRL', 'CAN')"]
    assert g.settings("water_data")["files"].endswith("gis_osm_water_a_free_1.shp") and g.links("paint")["layers"] == ["veg", "water", "ice"]
    datasets = fetch.read(g.folder)
    files = [f for ds in datasets for f in ds.files]
    for kind in ("Ocean", "Ice"):
        assert sum(f.path.startswith(greenland.folder(kind) + "/") for f in files) == 1 + 36 + 36, kind
    wanted = fetch.not_there(g.folder, outline.at(None)[0])
    assert wanted == [f"{greenland.OCEAN}/90m/GimpOceanMask_90m_2020_v1.2.tif"]                # only the size the map needs
    gimp = next(f for f in files if f.path == wanted[0])
    assert "Earthdata" in gimp.by_hand and "Howat" in gimp.get("cite")
    assert {f.path for f in files if f.by_hand and "gimp" not in f.path} == {us_states.CANADA}
    accounts.store(accounts.ACCOUNTS["earthdata"], "someone", "secret")                        # the tests' own keychain, in memory
    assert gimp.by_hand == "" and len(greenland.by_hand()) == 1
    assert greenland.download_bytes() == 9_259_960 + greenland.OSM_BYTES + us_states.COUNTRIES_BYTES
    assert g.settings("info")["region"] == "Greenland"


def test_dialog_and_window(app, tmp_path):
    d = NewProjectDialog(tmp_path)
    d.pick("GL")
    assert d.name.text() == "Greenland" and d.ok.isEnabled() and d.region == "Greenland" and d.states == []
    assert not d.map_part.isHidden() and not d.form.isRowVisible(d.edge) and "GIMP" in d.about.text()
    d.pick("US-IA")                                                   # another recipe: Greenland is unticked
    assert d.codes == ["US-IA"] and d.form.isRowVisible(d.edge) and d.name.text() == "Iowa"
    w = MainWindow(tmp_path / "projects", QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    w.error = lambda title, text: pytest.fail(text)
    w.new_project("Greenland", print_mm=800.0, region="Greenland")
    assert w.tabs.currentWidget() is w.graph_tab and w.graph_tab.graph.settings("print")["size_mm"] == 800
    assert w.graph_tab.graph.settings("ice")["cells"] == [90, 30, 15]
    w.graph_tab.stop()
