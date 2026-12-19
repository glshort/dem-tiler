"""New projects for Greenland: GIMP's masks as coast and glaciers, in the cell size the print needs."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from tiler.core import accounts, fetch
from tiler.core.prep_inputs import at_cell, load_config, water_sources
from tiler.ui import greenland, us_states
from tiler.ui.main_window import MainWindow
from tiler.ui.new_project import NewProjectDialog
from tiler.ui.project import Project


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_recipe(tmp_path):
    """Its settings load; the masks are listed in all three sizes, but a map wants only one; NASA's need a login, Statistics Canada a browser."""
    project = Project.create("g", tmp_path)
    greenland.fill(project, 1000)
    C = load_config(project.folder / "prep.toml")
    shared = tmp_path / "sources"
    assert C["CRS_WKT"] and "3413" in str(project.get("CRS")) and C["LAND_SOURCE_VALUES"] == [0] and C["ICE_SOURCE_VALUES"] == [1]
    assert C["LAND_SOURCE"] == str(shared / greenland.OCEAN / "{cell}m") and C["LAND_SOURCE_CELLS"] == [90, 30, 15]
    assert water_sources(C, "LAND_SOURCE") == [str(shared / greenland.OCEAN / "90m")]          # no border yet: the coarsest
    assert at_cell({**C, "DEM_RES_M": 50.0}, "ICE_SOURCE", C["ICE_SOURCE"]).endswith("15m")    # a small part of Greenland at a big scale
    assert C["UNMAPPED_WHERE"] == ["", "ADM0_A3 NOT IN ('GRL', 'CAN')"] and C["WATER_SOURCE"].endswith("gis_osm_water_a_free_1.shp")
    datasets = fetch.read(project.folder)
    files = [f for ds in datasets for f in ds.files]
    for kind in ("Ocean", "Ice"):
        assert sum(f.path.startswith(greenland.folder(kind) + "/") for f in files) == 1 + 36 + 36, kind
    wanted = fetch.not_there(project.folder, water_sources(C, "LAND_SOURCE")[0])
    assert wanted == [f"{greenland.OCEAN}/90m/GimpOceanMask_90m_2020_v1.2.tif"]                # only the size the map needs
    gimp = next(f for f in files if f.path == wanted[0])
    assert "Earthdata" in gimp.by_hand and "Howat" in gimp.get("cite")
    assert {f.path for f in files if f.by_hand and "gimp" not in f.path} == {us_states.CANADA}
    accounts.store(accounts.ACCOUNTS["earthdata"], "someone", "secret")                        # the tests' own keychain, in memory
    assert gimp.by_hand == "" and len(greenland.by_hand()) == 1
    assert greenland.download_bytes() == 9_259_960 + greenland.OSM_BYTES + us_states.COUNTRIES_BYTES
    assert project.get("REGION", which="prep") == "Greenland" and not project.modified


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
    assert w.tabs.currentWidget() is w.prep_tab and w.project.get("PRINT_SIZE_MM") == 800
    assert w.project.get("ICE_SOURCE_CELLS", which="prep") == [90, 30, 15]
