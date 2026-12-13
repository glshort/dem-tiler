"""The app: project files and the main window (drawn off screen)."""
import json
import os
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from synthetic import ROOT, make_project, tomllib
from tiler.core.config import load_config, read_toml
from tiler.core.prep_inputs import load_config as load_prep_config
from tiler.ui.main_window import MainWindow
from tiler.ui.printers import PRINTERS, current_printer
from tiler.ui.project import Project, ProjectError, list_projects


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path):
    w = MainWindow(tmp_path / "projects", QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    w.errors = []
    w.error = lambda title, text: w.errors.append(text)             # a real message box would wait for a click
    w.ask_unsaved = lambda: pytest.fail("unexpected question")
    w.ask = lambda *a: pytest.fail("unexpected question")
    yield w
    w.deleteLater()


# ---------------------------------------------------------------- project files
def test_changes_leave_the_rest_of_the_file_alone(tmp_path):
    original = (ROOT / "projects" / "alaska" / "project.toml").read_bytes().replace(b"\r\n", b"\n")
    for newline in (b"\n", b"\r\n"):
        path = tmp_path / "project.toml"
        path.write_bytes(original.replace(b"\n", newline))
        p = Project(tmp_path)
        assert not p.modified and not p.has("prep")
        p.set("PRINT_SIZE_MM", p.get("PRINT_SIZE_MM"))
        assert not p.modified
        p.set("N_WORKERS", 3)
        assert p.modified
        p.save()
        assert not p.modified
        before, after = original.split(b"\n"), path.read_bytes().split(newline)
        diff = [(a, b) for a, b in zip(before, after, strict=True) if a != b]
        assert len(diff) == 1 and diff[0][1].startswith(b"N_WORKERS = 3 ") and diff[0][1].split(b"#")[1] == diff[0][0].split(b"#")[1]


def test_new_project_works_with_the_core(tmp_path):
    """Filled in with the synthetic map's inputs, a new project loads in both commands; its files say which project they belong to."""
    p = Project.create("Nové místo", tmp_path)
    assert [f.name for f in list_projects(tmp_path)] == ["Nové místo"]
    read_toml(p.folder / "project.toml")                            # every key is there
    text = (p.folder / "project.toml").read_text(encoding="utf-8")
    assert text.startswith("# Nové místo: Tiler configuration") and "what a new project" not in text
    make_project(tmp_path / "map")
    for key, value in (("CRS", 3338), ("PRINT_SIZE_MM", 80.0), ("OCEAN_PATH", p.to_setting(tmp_path / "map" / "ocean_border.gpkg"))):
        p.set(key, value)
    p.set("LAND_SOURCE", "../map/land_source.gpkg", "prep")
    p.set("DEM_SOURCES", ["../map/dem_source.tif"], "prep")
    p.save()
    assert load_config(p.folder / "project.toml").SCALE == pytest.approx(500_000)
    prep = load_prep_config(p.folder / "prep.toml")
    assert prep["DEM_RES_M"] == 134 and prep["INTERIM_FOLDER"] == str(p.folder / "interim")


@pytest.mark.parametrize("name", ["", " a", "a.", ".a", "a/b", "a\\b", "a:b", "CON", "nul.x", "TAKEN"])
def test_bad_project_names(tmp_path, name):
    (tmp_path / "taken").mkdir()
    with pytest.raises(ProjectError):
        Project.create(name, tmp_path)
    assert [f.name for f in tmp_path.iterdir()] == ["taken"]


def test_paths_are_written_the_same_on_every_system(tmp_path):
    p = Project.create("a", tmp_path)
    assert p.to_setting(p.folder / "sources" / "x.gpkg") == "sources/x.gpkg"
    outside = p.to_setting(tmp_path / "x.gpkg")
    assert "\\" not in outside and p.to_path(outside) == tmp_path / "x.gpkg"


# ---------------------------------------------------------------- window
def test_create_edit_save_reopen(window, tmp_path):
    window.new_project("Island")
    assert window.pages.currentIndex() == 1 and not window.isWindowModified() and not window.save_action.isEnabled()
    tab = window.project_tab
    assert tab.size.text() == "not set" and "Needed" in tab.crs_note.text()
    tab.crs.setText("4326")
    assert "not projected" in tab.crs_note.text()
    tab.crs.setText("3338")
    assert "Alaska Albers" in tab.crs_note.text()
    tab.size.setValue(80)
    tab.axis.setCurrentIndex(1)
    tab.ocean.edit.setText("ocean.gpkg")
    assert tab.ocean.note.text() == "not found" and window.isWindowModified()
    assert window.save() and not window.isWindowModified()
    window.close_project()
    assert window.list.count() == 1 and window.project is None

    window.open_project(tmp_path / "projects" / "Island")
    assert (tab.crs.text(), tab.size.value(), tab.axis.currentData(), tab.ocean.edit.text()) == ("3338", 80, "width", "ocean.gpkg")
    assert window.project.get("CRS") == 3338 and not window.isWindowModified()
    assert window.errors == []


def test_target_printer(window, tmp_path):
    window.new_project("a")
    box, project = window.project_tab.printer, window.project
    assert box.currentText() == "H2D (300 x 320)" and [box.itemText(i) for i in range(box.count())] == [p.label for p in PRINTERS]
    box.setCurrentIndex(box.findText("X2D (235.5 x 256)"))
    assert [project.get(k) for k in ("TARGET_PRINTER", "BED_W_MM", "BED_D_MM", "DUAL_W_MM", "DUAL_D_MM", "DUAL_X_MM")] == ["X2D", 256, 256, 235.5, 256, 20.5]
    box.setCurrentIndex(box.findText("P1S (256 x 256)"))
    assert project.get("DUAL_X_MM") == "" and project.get("DUAL_W_MM") == 256
    assert window.save()
    read_toml(project.folder / "project.toml")
    assert current_printer(Project(project.folder)).name == "P1S"                # others have the same size: the name decides
    project.set("BED_W_MM", 300.0)
    window.project_tab.show_project(project)
    assert box.currentText() == "Not chosen (256 x 256)"


def test_printer_of_an_older_project(window, tmp_path):
    """Without TARGET_PRINTER the Studio template tells which one it is; another choice is added to the right section, with a warning."""
    cfg, _ = make_project(tmp_path / "projects" / "old", variant="full")
    cfg.write_text("\n".join(ln for ln in cfg.read_text(encoding="utf-8").split("\n") if not ln.startswith(("TARGET_PRINTER", "DUAL_X_MM"))),
                   encoding="utf-8")
    with zipfile.ZipFile(cfg.parent / "template.3mf", "w") as z:
        z.writestr("Metadata/project_settings.config", json.dumps({"printer_model": "Bambu Lab H2D Pro"}))
    window.open_project(cfg.parent)
    tab = window.project_tab
    assert tab.printer.currentText() == "H2D Pro (300 x 320)" and not window.isWindowModified() and tab.printer_note.isHidden()
    tab.printer.setCurrentIndex(tab.printer.findText("H2C (300 x 320)"))
    assert "saved for the H2D Pro" in tab.printer_note.text() and not tab.printer_note.isHidden()
    assert window.save()
    with open(cfg, "rb") as fh:
        fitting = tomllib.load(fh)["plate_fitting"]
    assert fitting["TARGET_PRINTER"] == "H2C" and fitting["DUAL_X_MM"] == 25 and fitting["BED_W_MM"] == 330


def test_opening_a_project_changes_nothing(window):
    window.open_project(ROOT / "projects" / "alaska")
    assert window.project.name == "alaska" and not window.isWindowModified() and window.errors == []


def test_unsaved_changes_are_asked_about(window, tmp_path):
    window.new_project("a")
    window.project_tab.size.setValue(80)
    window.ask_unsaved = lambda: "cancel"
    window.close_project()
    assert window.project is not None and not window.close()
    window.ask_unsaved = lambda: "discard"
    window.close_project()
    window.open_project(tmp_path / "projects" / "a")
    assert window.project_tab.size.value() == 0
    window.project_tab.size.setValue(90)
    window.ask_unsaved = lambda: "save"
    window.close_project()
    assert Project(tmp_path / "projects" / "a").get("PRINT_SIZE_MM") == 90


def test_changes_made_in_a_text_editor_are_not_lost(window, tmp_path):
    window.new_project("a")
    path = tmp_path / "projects" / "a" / "project.toml"
    edited = path.read_text(encoding="utf-8") + "# my note\n"
    path.write_text(edited, encoding="utf-8")
    window.project_tab.size.setValue(80)
    window.ask = lambda *a: False
    assert not window.save() and path.read_text(encoding="utf-8") == edited and window.isWindowModified()
    window.ask = lambda *a: True
    assert window.save() and "# my note" not in path.read_text(encoding="utf-8")


def test_broken_projects_give_a_message(window, tmp_path):
    folder = tmp_path / "projects" / "broken"
    folder.mkdir(parents=True)
    window.open_project(folder)
    (folder / "project.toml").write_text("[print\n", encoding="utf-8")
    window.open_project(folder)
    assert "doesn't exist" in window.errors[0] and "not valid TOML" in window.errors[1] and window.project is None
