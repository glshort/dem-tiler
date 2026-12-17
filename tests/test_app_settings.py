"""The App settings tab, and where projects and their sources are."""
import os
import subprocess
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from synthetic import ROOT
from tiler.core import fetch, sources
from tiler.ui import app_tab
from tiler.ui.main_window import MainWindow


@pytest.fixture(autouse=True)
def real_places(monkeypatch, tmp_path):
    """Sources where the app puts them, and a home folder of the test's own."""
    monkeypatch.delenv("DEM_TILER_SOURCES")
    monkeypatch.setattr(app_tab, "default_folder", lambda: tmp_path / "home")


@pytest.fixture
def make_window(tmp_path):
    app = QApplication.instance() or QApplication([])
    made = []

    def make():
        w = MainWindow(settings=QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
        w.errors = []
        w.error = lambda title, text: w.errors.append(title)
        w.ask = w.choose = w.ask_unsaved = lambda *a: pytest.fail("unexpected question")
        made.append(w)
        return w
    yield make
    for w in made:
        w.deleteLater()
    app.processEvents()


def test_the_folder_and_what_is_in_it(tmp_path):
    home = sources.home_folder(tmp_path)
    assert home == tmp_path / "DEM-Tiler" == sources.home_folder(home)              # picked itself: not one inside the other
    assert (sources.projects_in(home).name, sources.sources_in(home).name) == ("Projects", "Sources")
    assert sources.home_folder(ROOT) == ROOT and sources.projects_in(ROOT) == ROOT / "projects"


def test_a_project_finds_the_sources_next_to_it(tmp_path, monkeypatch):
    """Whatever the app is set to; the setting counts for projects elsewhere, and the repository without one."""
    monkeypatch.setenv("DEM_TILER_STORAGE", str(tmp_path / "a" / "DEM-Tiler"))
    other = tmp_path / "b" / "DEM-Tiler"
    assert sources.shared_folder(other / "Projects" / "x") == other / "Sources"
    assert sources.shared_folder(ROOT / "projects" / "Alaska") == ROOT / "sources"
    assert sources.shared_folder(tmp_path / "x") == sources.shared_folder() == tmp_path / "a" / "DEM-Tiler" / "Sources"
    monkeypatch.delenv("DEM_TILER_STORAGE")
    assert sources.shared_folder(tmp_path / "x") == ROOT / "sources"

    project, tiles = other / "Projects" / "x", other / "Sources" / "dem"             # so does the command line, without the app
    project.mkdir(parents=True)
    tiles.mkdir(parents=True)
    (tiles / "1.tif").write_bytes(b"x")
    (project / fetch.LIST).write_text("## dem/\n\n## dem/1.tif\n- url: https://example.com/1.tif\n", encoding="utf-8")
    assert fetch.only_listed(project, tiles) == {tiles / "1.tif"}
    out = subprocess.run([sys.executable, "-m", "tiler.core.fetch", str(project), "--status"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    assert out.strip() == "dem/: Ready"


def test_settings_tab_without_and_with_a_project(make_window, tmp_path):
    w = make_window()
    names = lambda: [w.tabs.tabText(i) for i in range(w.tabs.count()) if w.tabs.isTabVisible(i)]
    assert names() == ["Projects", "App settings", "Sources"] and w.tabs.currentWidget() is w.start
    assert not (tmp_path / "home").exists()                         # nothing is made before it is needed
    w.new_project("Delaware", ["DE"], 250.0)
    home = tmp_path / "home" / "DEM-Tiler"
    assert w.errors == [] and w.project.folder == home / "Projects" / "Delaware" and w.sources_tab.root == home / "Sources"
    assert names() == ["Project", "Prep", "Generate", "App settings", "Sources"] and w.tabs.currentWidget() is w.prep_tab
    assert w.project.get("LAND_SOURCE", which="prep").startswith("../../Sources/outlines/")          # the folder can be moved as a whole
    assert w.project.has_stage("dem_collect") and w.project.get("DEM_SOURCES", which="prep") == []
    w.close_project()
    assert names() == ["Projects", "App settings", "Sources"] and w.tabs.currentWidget() is w.start and w.list.count() == 1


def test_another_folder(make_window, tmp_path, monkeypatch):
    """Counts at once and the next time; nothing is moved, and an open project keeps its sources."""
    w, home = make_window(), tmp_path / "home" / "DEM-Tiler"
    w.new_project("a")
    w.app_tab.set_folder(tmp_path / "new")
    new = tmp_path / "new" / "DEM-Tiler"
    assert w.project.folder == home / "Projects" / "a" and sources.shared_folder(w.project.folder) == home / "Sources" and not new.exists()
    assert w.sources_tab.root == new / "Sources"                      # the tab shows the app's folder
    assert os.environ["DEM_TILER_STORAGE"] == str(new) and str(new / "Sources") in w.app_tab.places.text()
    w.close_project()
    assert w.list.count() == 0 and str(new / "Projects") in w.list_title.text()
    w.new_project("b")
    assert w.project.folder == new / "Projects" / "b"

    again = make_window()
    assert again.list.count() == 1 and again.app_tab.folder == tmp_path / "new"
    again.app_tab.default_button.click()
    assert again.projects_folder == home / "Projects" and again.list.item(0).text() == "a" and not again.app_tab.default_button.isEnabled()

    monkeypatch.setattr(type(again), "running", True)
    again.app_tab.set_folder(ROOT)
    assert again.errors == ["The folder can't be changed now"] and again.projects_folder == home / "Projects"
    monkeypatch.undo()


def test_the_repository_can_be_the_folder(make_window):
    """To go on with the projects in there."""
    w = make_window()
    w.app_tab.set_folder(ROOT)
    assert w.projects_folder == ROOT / "projects"
    assert sources.shared_folder() == ROOT / "sources"


def test_numbers_side_by_side(make_window):
    w = make_window()
    tab = w.app_tab
    assert [f.value() for f in (tab.downloads, tab.stages, tab.tiles)] == [3, 3, 3]
    for field, n in ((tab.downloads, 5), (tab.stages, 2), (tab.tiles, 6)):
        field.setValue(n)
    assert w.generate_tab.tile_view.at_once() == 6
    again = make_window().app_tab
    assert [f.value() for f in (again.downloads, again.stages, again.tiles)] == [5, 2, 6]
