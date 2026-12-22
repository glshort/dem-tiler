"""The app: project files and the main window (drawn off screen)."""
import json
import os
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import geopandas as gpd
import numpy as np
import pytest
import shapely
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QMouseEvent, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import QApplication, QGraphicsScene
from shapely import affinity
from shapely.geometry import Point

from synthetic import CENTRE, CRS, EXAMPLES, ROOT, make_project, tomllib
from tiler.core import layout, prep_inputs
from tiler.core.config import load_config, read_toml
from tiler.core.prep_inputs import load_config as load_prep_config
from tiler.ui.main_window import MainWindow
from tiler.ui import preview
from tiler.ui.preview import LAYERS
from tiler.ui.printers import PRINTERS, current_printer, template_printer
from tiler.ui.project import MADE_UNLESS_GIVEN, OPTIONAL_STAGES, STAGE_RESULTS, Project, ProjectError, list_projects
from tiler.ui.stages import STAGES


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path):
    w = MainWindow(tmp_path / "projects", QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    w.errors = []
    w.error = lambda title, text: w.errors.append(text)             # a real message box would wait for a click
    w.ask_unsaved = lambda: pytest.fail("unexpected question")
    w.ask = w.choose = lambda *a: pytest.fail("unexpected question")
    yield w
    w.deleteLater()


def old_project(window, name):
    """A project of the old kind (project.toml, prep.toml), open in its tabs."""
    window._show_project(Project.create(name, window.projects_folder))


def print_form(window):
    """The settings of the stage Print and printer, as the Prep tab shows them."""
    window.show_print_settings()
    return window.prep_tab.print_form


def pick_template(window, tab, name):
    """In the stage Print and printer, then back to the Generate tab `tab`."""
    print_form(window).template.edit.setText(name)
    window.tabs.setCurrentWidget(tab)


# ---------------------------------------------------------------- project files
def test_changes_leave_the_rest_of_the_file_alone(tmp_path):
    original = (EXAMPLES / "Alaska" / "project.toml").read_bytes().replace(b"\r\n", b"\n")
    for newline in (b"\n", b"\r\n"):
        path = tmp_path / "project.toml"
        path.write_bytes(original.replace(b"\n", newline))
        p = Project(tmp_path)
        assert not p.modified and not p.has("prep")
        p.set("PRINT_SIZE_MM", p.get("PRINT_SIZE_MM"))
        assert not p.modified
        n = p.get("N_WORKERS") + 1                                  # whatever the user has there
        p.set("N_WORKERS", n)
        assert p.modified
        p.save()
        assert not p.modified
        before, after = original.split(b"\n"), path.read_bytes().split(newline)
        diff = [(a, b) for a, b in zip(before, after, strict=True) if a != b]
        assert len(diff) == 1 and diff[0][1].startswith(b"N_WORKERS = %d " % n) and diff[0][1].split(b"#")[1] == diff[0][0].split(b"#")[1]


def test_new_project_works_with_the_core(tmp_path):
    """Filled in with the synthetic map's inputs, a new project loads in both commands; its files say which project they belong to."""
    p = Project.create("Nové místo", tmp_path)
    assert [f.name for f in list_projects(tmp_path)] == ["Nové místo"]
    read_toml(p.folder / "project.toml")                            # every key is there
    text = (p.folder / "project.toml").read_text(encoding="utf-8")
    assert text.startswith("# Nové místo: Tiler configuration") and "what a new project" not in text
    make_project(tmp_path / "map")
    for key, value in (("CRS", 3338), ("PRINT_SIZE_MM", 80.0)):
        p.set(key, value)
    p.remove_stage("outer_border")
    p.set("BORDER_PATH", p.to_setting(tmp_path / "map" / "outer_border.gpkg"))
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
    shared = ROOT / "assets" / "bambu_template.3mf"
    assert p.get("OUTPUT_FOLDER") == "a_tiles" and shared.is_file() and p.get("BAMBU_TEMPLATE_3MF") == "" and p.slicer_template == shared         # built in: not named
    p.set("BAMBU_TEMPLATE_3MF", "mine.3mf")
    assert p.slicer_template == p.folder / "mine.3mf"
    assert Project(EXAMPLES / "Alaska").to_setting(shared) == "../../../assets/bambu_template.3mf"


# ---------------------------------------------------------------- window
def test_create_edit_save_reopen(window, tmp_path):
    old_project(window, "Island")
    assert window.tabs.currentWidget() is window.prep_tab and not window.isWindowModified() and not window.save_action.isEnabled()
    assert window.prep_tab.stage.name == "print"
    tab = print_form(window)
    assert tab.size.text() == "not set" and "Required" in tab.crs_note.text()
    tab.crs.setText("4326")
    assert "not projected" in tab.crs_note.text()
    tab.crs.setText("3338")
    assert "Alaska Albers" in tab.crs_note.text()
    tab.size.setValue(80)
    tab.axis.setCurrentIndex(1)
    assert window.isWindowModified()
    assert window.save() and not window.isWindowModified()
    window.close_project()
    assert window.list.count() == 1 and window.project is None

    window.open_project(tmp_path / "projects" / "Island")
    tab = print_form(window)
    assert (tab.crs.text(), tab.size.value(), tab.axis.currentData()) == ("3338", 80, "width")
    assert window.project.get("CRS") == 3338 and not window.isWindowModified()
    assert window.errors == []


def test_target_printer(window, tmp_path):
    old_project(window, "a")
    form, project = print_form(window), window.project
    box = form.printer
    assert box.currentText() == "H2D (300 x 320)" and [box.itemText(i) for i in range(box.count())] == [p.label for p in PRINTERS]
    box.setCurrentIndex(box.findText("X2D (235.5 x 256)"))
    assert [project.get(k) for k in ("TARGET_PRINTER", "BED_W_MM", "BED_D_MM", "DUAL_W_MM", "DUAL_D_MM", "DUAL_X_MM")] == ["X2D", 256, 256, 235.5, 256, 20.5]
    box.setCurrentIndex(box.findText("P1S (256 x 256)"))
    assert project.get("DUAL_X_MM") == "" and project.get("DUAL_W_MM") == 256
    assert window.save()
    read_toml(project.folder / "project.toml")
    assert form.printer_note.isHidden() and template_printer(project.slicer_template) == "P1S"          # the template goes along
    assert current_printer(Project(project.folder)).name == "P1S"                # others have the same size: the name decides
    project.set("BED_W_MM", 300.0)
    window.prep_tab._show_stage()
    box = window.prep_tab.print_form.printer
    assert box.currentText() == "None (256 × 256)"


def test_slicer(window, tmp_path):
    """Bambu Studio at first, with its printers; PrusaSlicer asks for the bed's size instead and uses no Studio template; back again, the printer returns."""
    old_project(window, "a")
    form, project = print_form(window), window.project
    assert form.slicer.currentData() == "bambu" and not form.printer_box.isHidden() and form.bed_box.isHidden()
    form.printer.setCurrentIndex(form.printer.findText("P1S (256 x 256)"))
    form.slicer.setCurrentIndex(form.slicer.findData("prusa"))
    assert form.printer_box.isHidden() and form.template.isHidden() and not form.bed_box.isHidden()
    assert project.get("SLICER") == "prusa" and project.slicer_template is None
    form.bed_x.setValue(250)
    form.bed_y.setValue(210)
    assert [project.get(k) for k in ("BED_W_MM", "BED_D_MM", "DUAL_W_MM", "DUAL_D_MM", "DUAL_X_MM")] == [250, 210, 250, 210, ""]
    assert window.save()
    cfg = read_toml(project.folder / "project.toml")
    assert cfg["SLICER"] == "prusa" and cfg["BAMBU_TEMPLATE_3MF"] is None and cfg["TEMPLATES_BAMBU_TEMPLATE_3MF"] is None
    window.prep_tab._show_stage()
    form = window.prep_tab.print_form
    assert (form.slicer.currentData(), form.bed_x.value(), form.bed_y.value()) == ("prusa", 250, 210) and form.printer_box.isHidden()
    form.slicer.setCurrentIndex(form.slicer.findData("bambu"))
    assert form.printer.currentText() == "P1S (256 x 256)" and project.get("DUAL_W_MM") == 256 and template_printer(project.slicer_template) == "P1S"
    assert not form.printer_box.isHidden() and form.bed_box.isHidden() and window.errors == []


def test_printer_of_an_older_project(window, tmp_path):
    """Without TARGET_PRINTER the Studio template tells which one it is; another choice is added to the right section, with a warning."""
    cfg, _ = make_project(tmp_path / "projects" / "old", variant="full")
    cfg.write_text("\n".join(ln for ln in cfg.read_text(encoding="utf-8").split("\n") if not ln.startswith(("TARGET_PRINTER", "DUAL_X_MM"))),
                   encoding="utf-8")
    with zipfile.ZipFile(cfg.parent / "template.3mf", "w") as z:
        z.writestr("Metadata/project_settings.config", json.dumps({"printer_model": "Bambu Lab H2D Pro"}))
    window.open_project(cfg.parent)
    tab = print_form(window)
    assert tab.printer.currentText() == "H2D Pro (300 x 320)" and not window.isWindowModified() and tab.printer_note.isHidden()
    tab.printer.setCurrentIndex(tab.printer.findText("H2C (300 x 320)"))
    assert "is for the H2D Pro" in tab.printer_note.text() and not tab.printer_note.isHidden()
    assert window.save()
    with open(cfg, "rb") as fh:
        fitting = tomllib.load(fh)["plate_fitting"]
    assert fitting["TARGET_PRINTER"] == "H2C" and fitting["DUAL_X_MM"] == 25 and fitting["BED_W_MM"] == 330


def test_opening_a_project_changes_nothing(window):
    window.open_project(EXAMPLES / "Alaska")
    assert window.project.name == "Alaska" and not window.isWindowModified() and window.errors == []


def test_unsaved_changes_are_asked_about(window, tmp_path):
    old_project(window, "a")
    print_form(window).size.setValue(80)
    window.ask_unsaved = lambda: "cancel"
    window.close_project()
    assert window.project is not None and not window.close()
    window.ask_unsaved = lambda: "discard"
    window.close_project()
    window.open_project(tmp_path / "projects" / "a")
    assert print_form(window).size.value() == 0
    print_form(window).size.setValue(90)
    window.ask_unsaved = lambda: "save"
    window.close_project()
    assert Project(tmp_path / "projects" / "a").get("PRINT_SIZE_MM") == 90


def test_changes_made_in_a_text_editor_are_not_lost(window, tmp_path):
    old_project(window, "a")
    path = tmp_path / "projects" / "a" / "project.toml"
    edited = path.read_text(encoding="utf-8") + "# my note\n"
    path.write_text(edited, encoding="utf-8")
    print_form(window).size.setValue(80)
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


# ---------------------------------------------------------------- prep stages
def test_stage_texts_match_the_core():
    """The app's own list of stages, files and settings, and the sections it adds, are those the core knows."""
    assert [(s.name, s.label, s.after) for s in STAGES] == [(s.name, s.label, s.after) for s in prep_inputs.STAGES]
    with open(ROOT / "configs" / "prep_defaults.toml", "rb") as fh:
        sections = tomllib.load(fh)
    with open(OPTIONAL_STAGES, "rb") as fh:
        sections |= tomllib.load(fh)
    with open(ROOT / "configs" / "defaults.toml", "rb") as fh:
        defaults = tomllib.load(fh)
    known = {**prep_inputs._REQUIRED, **prep_inputs._OPTIONAL_STAGES}
    for s in STAGES:
        keys = {x.key for x in s.settings if not x.section}
        assert all(x.key in defaults[x.section] for x in s.settings if x.section)          # what the tiler reads itself, in project.toml
        if not keys:                                                 # Print and printer: nothing in prep.toml
            continue
        assert set(known[s.name]) <= set(sections[s.name]) <= keys and keys <= {*known[s.name], *prep_inputs._OPTIONAL}


def test_add_and_remove_stages(tmp_path):
    for f in ("project.toml", "prep.toml"):
        (tmp_path / f).write_bytes((EXAMPLES / "Alaska" / f).read_bytes().replace(b"\r\n", b"\n"))
    p = Project(tmp_path)                                            # Alaska may be using these two or not: start with its own files
    for stage, own in (("outer_border", "outer_border.gpkg"), ("tile_grid", "alaska_tiles.gpkg")):
        if p.has_stage(stage):
            p.remove_stage(stage)
        p.set(STAGE_RESULTS[stage][0], own)
    for stage in ("bowties", "mount_points", "layout_border"):
        if not p.has_stage(stage):
            p.set(STAGE_RESULTS[stage][0], "", section="paths")
            p.add_stage(stage)
    p.save()
    original = (tmp_path / "prep.toml").read_text(encoding="utf-8")
    in_use = [s for s in STAGE_RESULTS if s not in MADE_UNLESS_GIVEN and p.has_stage(s)]
    for stage, key in ((s, STAGE_RESULTS[s][0]) for s in in_use):    # one at a time: only lines are gone, the other sections stay the same
        p = Project(tmp_path)
        p.remove_stage(stage)
        text = p._doc["prep"].as_string()
        assert not p.has_stage(stage) and p.get(key) == "" and f"[{stage}]" not in text
        rest = iter(original.splitlines())
        assert all(line in rest for line in text.splitlines())
        assert ("stages 4 and 5" in text) and (stage == "ice") == ("stage 6" not in text)
    p = Project(tmp_path)
    for stage in in_use:
        p.remove_stage(stage)
    assert "stages 4 and 5" not in p._doc["prep"].as_string()
    for stage in ("layout_border", "mount_points", "bowties", "tile_grid", "water", "forest", "outer_border", "unmapped", "ice", "crops", "all_veg"):
        p.add_stage(stage)
    p.save()
    with open(tmp_path / "prep.toml", "rb") as fh:
        saved = tomllib.load(fh)
    assert list(saved) == ["general", "outer_border", "land_mask", "unmapped", "dem", "all_veg", "forest", "crops", "ice", "water", "tile_grid", "bowties",
                           "mount_points", "layout_border"]
    assert p.get("BORDER_PATH") == "outer_border.gpkg" and not p.tiler_uses("outer_border")       # their own file stays until asked
    assert saved["water"]["WATER_SOURCE"] == "" and p.get("SURFACE_WATER_PATH") == "interim/water_mask.gpkg"
    p.set("SURFACE_ICE_PATH", "my_ice.gpkg")                         # someone's own file: not touched
    assert p.tiler_uses("ice") is False
    p.remove_stage("ice")
    assert p.get("SURFACE_ICE_PATH") == "my_ice.gpkg"


def test_unusual_prep_file_is_left_alone(tmp_path):
    make_project(tmp_path, variant="veg")
    path = tmp_path / "prep.toml"
    path.write_text(path.read_text(encoding="utf-8") + 'WATER_SOURCE_LAYER = """\n[ice]\n"""\n', encoding="utf-8")
    p = Project(tmp_path)
    with pytest.raises(ProjectError, match="text editor"):
        p.remove_stage("water")
    assert not p.modified and p.has_stage("water")


def still_waiting_for(tab):
    """For a wait that ran out (now and then on GitHub's macOS, never seen elsewhere): each process the tab still waits for, whether the system
    still has it ("ps: gone" or a zombie "Z" = Qt missed its end), and if it is alive, its Python stacks (PYTHONFAULTHANDLER: SIGABRT prints them)."""
    import signal
    said = [f"running {tab.running}, check {tab._check is not None}, todo {tab._todo}, queue {list(tab._queue)}, runs {list(tab._runs)}"]
    for name, p in ([("status check", tab._check)] if tab._check else []) + list(tab._runs.items()):
        q, before = p._process, len(p.output)
        pid = q.processId()
        line = f"{name}: Qt state {q.state().name}, pid {pid}"
        if pid and os.name != "nt":
            ps = subprocess.run(["ps", "-o", "stat=,etime=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
            line += f", ps: {ps or 'gone'}"
            if ps and not ps.startswith("Z"):
                os.kill(pid, signal.SIGABRT)
                q.waitForFinished(5000)
        rest = q.readAllStandardOutput().data().decode("utf-8", "replace")
        said.append(f"{line}\n{(p.output[:before][-800:] + p.output[before:] + p._buffer + rest)[-2500:]}")
    return "\n".join(said)


@pytest.fixture
def prep_tab(window, app, tmp_path, monkeypatch):
    """The Prep tab of a project with every kind of stage; tab.wait(condition) keeps the window going meanwhile."""
    monkeypatch.setenv("PYTHONFAULTHANDLER", "1")                    # for still_waiting_for
    make_project(tmp_path / "projects" / "isle", variant="veg")
    tab = window.prep_tab
    tab.idle = lambda: not tab.running and tab._check is None and tab._todo is None

    def wait(condition):
        end = time.time() + 120
        while not condition():
            if time.time() > end:
                pytest.fail(f"{tab.log.toPlainText()[-800:]}\n--- still waiting for ---\n{still_waiting_for(tab)}")
            app.processEvents()
            time.sleep(0.01)
    tab.wait = wait
    window.show()
    window.open_project(tmp_path / "projects" / "isle")
    assert window.tabs.currentWidget() is tab and tab._check is not None      # a project opens here, with its states
    wait(tab.idle)
    yield tab
    tab.stop()


def select(tab, stage):
    tab.list.setCurrentItem(tab.items[stage])


def test_files_got_by_hand(window, prep_tab, tmp_path):
    """A source only a browser can get: the stage waits for it and its panel says how; the file is taken from the Downloads folder once it is
    complete (a copy), and the stage can run."""
    from tiler.ui.by_hand import ByHandBox
    tab, project = prep_tab, tmp_path / "projects" / "isle"
    shared, downloads = tmp_path / "sources", tmp_path / "Downloads"
    (shared / "ice").mkdir(parents=True)
    downloads.mkdir()
    glaciers = (project / "glaciers.gpkg").read_bytes()
    (project / "SOURCES.md").write_text("## ice/glaciers.gpkg\n- page: https://example.org/glaciers (the 2020 file)\n- manual: a map's export page\n\n", encoding="utf-8")
    prep = project / "prep.toml"
    prep.write_text(prep.read_text(encoding="utf-8").replace('ICE_SOURCE = "glaciers.gpkg"', 'ICE_SOURCE = "../../sources/ice/glaciers.gpkg"'), encoding="utf-8")
    window.open_project(project)
    window.tabs.setCurrentWidget(tab)
    tab.wait(tab.idle)
    assert tab.items["ice"].text(1).startswith("Waiting: file needed, glaciers.gpkg"), tab.items["ice"].text(1)
    select(tab, "ice")
    assert tab.panel.widget().findChild(ByHandBox) is not None
    assert tab.watch.timer.isActive() and list(tab.watch.wanted) == ["ice/glaciers.gpkg"]

    tab.watch.folder = downloads
    (downloads / "glaciers.gpkg.crdownload").write_bytes(glaciers[:100])          # still coming
    tab.watch.look()
    tab.watch.look()
    assert not (shared / "ice" / "glaciers.gpkg").exists()
    (downloads / "glaciers.gpkg.crdownload").rename(downloads / "glaciers.gpkg")
    (downloads / "glaciers.gpkg").write_bytes(glaciers)
    tab.watch.look()                                                 # seen once: it might still be growing
    assert not (shared / "ice" / "glaciers.gpkg").exists()
    tab.watch.look()
    assert (shared / "ice" / "glaciers.gpkg").read_bytes() == glaciers and (downloads / "glaciers.gpkg").exists()
    assert "ice/glaciers.gpkg: copied into sources" in tab.log.toPlainText()
    tab.wait(tab.idle)
    assert tab.items["ice"].text(1) in ("Not run yet", "Waiting for Land mask"), tab.items["ice"].text(1)
    assert tab.panel.widget().findChild(ByHandBox) is None and not tab.watch.timer.isActive()

    tab._take([str(downloads / "glaciers.gpkg")])                    # dropped once more: it is there already
    assert "Rejected: glaciers.gpkg: not one of the files this project still needs" in tab.log.toPlainText()


def test_run_from_the_prep_tab(window, prep_tab, tmp_path):
    tab, interim = prep_tab, tmp_path / "projects" / "isle" / "interim"
    assert tab.items["land_mask"].text(1) == "Not run yet" and tab.items["unmapped"].text(1) == "Not used"
    assert not tab.buttons["result"].isEnabled()
    tab.run("dem")                                                   # too early: says so
    tab.wait(tab.idle)
    assert "DEM can't run: waiting for Land mask" in tab.log.toPlainText() and not interim.exists()

    labels = set()
    tab.run()
    tab.wait(lambda: labels.add(tab.progress_text.text()) or tab.idle())
    assert {tab.items[s.name].text(1) for s in STAGES} == {"Up to date", "Not used", "Your own file"} and "Done in" in tab.log.toPlainText()
    assert "\x1e" not in tab.log.toPlainText() and any("running" in x for x in labels)
    assert "Glaciers: Glacier" in tab.log.toPlainText()              # every line says whose it is
    assert tab.buttons["result"].isEnabled() and tab.buttons["run"].text() == "Rerun"
    tab.run()
    tab.wait(tab.idle)
    assert "All up to date" in tab.log.toPlainText()

    select(tab, "forest")                                            # a changed setting: saved, and only that stage runs
    tab.fields["FOREST_GROW_M"].setValue(0)
    assert "Unsaved" in tab.note.text() and window.isWindowModified()
    tab.log.clear()
    tab.run()
    tab.wait(tab.idle)
    log = tab.log.toPlainText()
    assert "Forest from" in log and "Glaciers" not in log and not window.isWindowModified() and tab.note.isHidden()
    assert window.errors == []


class FakeCore(QObject):
    """Stands in for PrepProcess: the states are those in `states`, and a stage ends when the test says so."""
    text, event, ended = Signal(str), Signal(dict), Signal(bool)
    states, edited = {}, set()

    def __init__(self, config, args, parent=None):
        super().__init__(parent)
        self.args, self.output, self.stopped = args, "", False

    def start(self):
        if self.args == ["--status"]:
            QTimer.singleShot(0, self._tell)

    def _tell(self):
        if not self.stopped:
            self.event.emit({"event": "status", "stages": [{"stage": s.name, "state": self.states[s.name], "text": self.states[s.name],
                                                            "edited": s.name in self.edited} for s in STAGES]})
            self.ended.emit(True)

    def stop(self):
        self.stopped = True


@pytest.fixture
def queue(prep_tab, window, monkeypatch):
    """The Prep tab with stages that only end when told: end("dem"). Every stage is used here."""
    tab = prep_tab
    FakeCore.states, FakeCore.edited = {s.name: "new" for s in STAGES}, set()
    monkeypatch.setattr("tiler.ui.prep_tab.PrepProcess", FakeCore)
    monkeypatch.setattr(tab, "_in_use", lambda stage: True)

    def end(name, ok=True):
        if ok:
            FakeCore.states[name] = "current"
        tab._runs[name].ended.emit(ok)
    tab.end, tab.going = end, lambda: set(tab._runs)
    tab.window_.app_tab.stages.setValue(9)
    tab.check()
    tab.wait(tab.idle)
    yield tab
    tab.stop()


def test_queue_runs_side_by_side_in_the_right_order(queue):
    tab = queue
    tab.run()
    tab.wait(lambda: tab.running)
    assert tab.going() == {"print"} and tab.items["dem"].text(1) == "Queued pending Print and printer, Outermost border, Land mask, Unmapped land, Collect source DEMs"
    tab.end("print")
    assert tab.going() == {"outer_border"}
    tab.end("outer_border")
    assert tab.going() == {"land_mask", "tile_grid", "layout_border"}
    tab.end("layout_border")
    tab.window_.app_tab.stages.setValue(3)
    tab.end("land_mask")
    assert tab.going() == {"tile_grid", "unmapped", "cover_collect"} and tab.progress_text.text() == "3 running, 11 waiting"
    tab.window_.app_tab.stages.setValue(4)                                          # takes effect at once
    assert tab.going() == {"tile_grid", "unmapped", "cover_collect", "ice"}
    tab.end("unmapped")
    assert "dem_collect" in tab.going()
    left = ["tile_grid", "cover_collect", "ice", "dem_collect", "water_collect", "water", "all_veg", "crops", "dem", "forest", "bowties", "mount_points", "info"]
    while left:                                                     # each one runs at some point; end them as they come
        assert tab.running
        name = next(n for n in left if n in tab.going())
        tab.end(name)
        left.remove(name)
    tab.wait(tab.idle)
    assert {tab.items[s.name].text(1) for s in STAGES} == {"Current"}


def test_an_error_only_stops_what_depends_on_it(queue):
    tab = queue
    tab.run()
    tab.wait(lambda: tab.running)
    for name in ("print", "outer_border", "land_mask"):
        tab.end(name)
    tab.end("unmapped", ok=False)
    assert "dem" not in tab._queue and tab.going() == {"tile_grid", "ice", "water_collect", "layout_border", "cover_collect"} and "DEM is left out" in tab.log.toPlainText()
    assert "Forest is left out" not in tab.log.toPlainText()                # land cover is collected for the land mask only
    assert tab.items["unmapped"].text(1) == "Error: see below" and tab.items["dem"].text(1) == "Blocked: Unmapped land"
    tab.run("unmapped")                                              # it can be tried again
    tab.run("dem")
    assert "unmapped" in tab.going() and set(tab._queue) == {"dem", "all_veg", "crops", "forest", "water", "bowties", "mount_points"} and tab._failed == []


def test_an_error_stays_in_the_list(queue):
    """After the run, and when the states are checked again; until the stage is tried again or what it depends on changes."""
    tab, texts = queue, lambda: [tab.items[n].text(1) for n in ("unmapped", "dem")]

    def fail():
        FakeCore.states = dict.fromkeys(FakeCore.states, "current") | {"unmapped": "outdated", "dem": "outdated"}
        tab.check()
        tab.wait(tab.idle)
        tab.run()
        tab.wait(lambda: tab.running)
        tab.end("unmapped", ok=False)
        tab.wait(tab.idle)
        assert texts() == ["Error: see below", "Blocked: Unmapped land"]
    fail()
    tab.check()
    assert texts() == ["Error: see below", "Blocked: Unmapped land"]         # also while it checks
    tab.wait(tab.idle)
    assert texts() == ["Error: see below", "Blocked: Unmapped land"]

    tab.run("unmapped")
    tab.wait(lambda: tab.running)
    assert texts() == ["Running", "Outdated"]                        # tried again: the DEM isn't blocked any more
    tab.end("unmapped")
    tab.wait(tab.idle)
    assert texts() == ["Current", "Outdated"]

    fail()
    FakeCore.states["unmapped"] = "problem"                          # its source was taken out of the settings, say
    tab.check()
    tab.wait(tab.idle)
    assert texts() == ["Problem", "Outdated"]
    fail()
    tab.show_project(tab.project)
    assert tab._trouble == {}


def test_a_stage_others_are_reading(queue):
    """Running it makes the rest out of date; what is running from its old result is stopped or allowed to finish, as the user likes."""
    tab, window, asked = queue, queue.window_, []
    FakeCore.states = dict.fromkeys(FakeCore.states, "current") | {"forest": "outdated", "ice": "outdated", "water": "outdated"}
    tab.window_.app_tab.stages.setValue(2)
    tab.run()
    tab.wait(lambda: tab.running)
    assert tab.going() == {"forest", "ice"} and set(tab._queue) == {"water", "info"}         # info tells of all the others: always last

    def answer(choice):
        window.choose = lambda *a: asked.append(a[0]) or choice
    answer(None)
    tab.run("land_mask")
    assert tab.going() == {"forest", "ice"} and set(tab._queue) == {"water", "info"} and tab.items["dem"].text(1) == "Current"
    assert asked == ["Forest and Glaciers running; read Land mask's result."]
    answer(1)                                                        # let them finish
    tab.run("land_mask")
    assert tab.going() == {"forest", "ice"} and set(tab._queue) == {"water", "land_mask", "info"}
    assert tab.items["dem"].text(1) == "Out of date with the new Land mask" and tab.items["outer_border"].text(1) == "Current"
    tab.end("ice")
    assert tab.going() == {"forest"} and tab.items["ice"].text(1) == "Out of date with the new Land mask"      # water has to wait, too
    tab.end("forest")
    assert tab.going() == {"land_mask"} and tab.going() and FakeCore.states["land_mask"] == "current" and "--force" in tab._runs["land_mask"].args
    tab.end("land_mask")
    assert tab.going() == {"water"}

    answer(0)                                                        # stop, and again afterwards
    stopped = tab._runs["water"]
    tab.run("land_mask")
    assert stopped.stopped and tab.going() == {"land_mask"} and set(tab._queue) == {"water", "info"}
    tab.run()                                                        # the rest that is out of date joins the queue
    assert set(tab._queue) == {"unmapped", "dem_collect", "dem", "cover_collect", "all_veg", "crops", "forest", "ice", "water_collect", "water", "info"}
    tab.run("water")
    assert "Surface water already queued" in tab.log.toPlainText()


def test_a_question_holds_the_queue(queue):
    """Stages can end while a question is open, but none starts that the answer may be about."""
    tab, window = queue, queue.window_
    FakeCore.states = dict.fromkeys(FakeCore.states, "current") | {"unmapped": "outdated"}
    tab.run()
    tab.wait(lambda: tab.running)
    assert tab.going() == {"unmapped"} and set(tab._queue) == {"dem_collect", "dem", "info"}

    def choose(*a):
        tab.end("unmapped")
        assert not tab.going()
        return 0
    window.choose = choose
    tab.run("land_mask")
    assert tab.going() == {"land_mask"} and set(tab._queue) == {"unmapped", "dem_collect", "dem", "info"}
    window.ask = lambda *a: True                                     # running itself: all over
    old = tab._runs["land_mask"]
    tab.run("land_mask")
    assert old.stopped and tab.going() == {"land_mask"} and tab._runs["land_mask"] is not old


def test_hand_edited_result_is_asked_about(window, prep_tab, tmp_path):
    tab, mask = prep_tab, tmp_path / "projects" / "isle" / "interim" / "ice_mask.gpkg"
    tab.run()
    tab.wait(tab.idle)
    ice = gpd.read_file(mask)
    ice.assign(geometry=ice.buffer(-50)).to_file(mask, layer="ice_mask", driver="GPKG")
    edited = mask.read_bytes()
    questions = []
    window.ask = lambda *a: questions.append(a[0])
    tab.run("ice")
    tab.wait(tab.idle)
    assert "ice_mask.gpkg" in questions[0] and mask.read_bytes() == edited and tab.items["ice"].text(1) == "Up to date, edited by hand"
    window.ask = lambda *a: True
    tab.run("ice")
    tab.wait(tab.idle)
    assert tab.items["ice"].text(1) == "Up to date" and gpd.read_file(mask).area.sum() == pytest.approx(ice.area.sum())


def test_stop(window, prep_tab, tmp_path):
    tab, interim = prep_tab, tmp_path / "projects" / "isle" / "interim"
    tab.run()
    tab.window_.app_tab.stages.setValue(1)
    tab.wait(lambda: "all_veg" in tab._runs or tab.idle())
    assert tab.running
    window.ask = lambda *a: False
    window.close_project()                                           # asked, and no
    assert window.project is not None and tab.running
    tab.stop_clicked()
    assert not tab.running and "Stopped" in tab.log.toPlainText()
    files = {f: f.stat().st_mtime_ns for f in interim.iterdir()}
    time.sleep(2)
    assert {f: f.stat().st_mtime_ns for f in interim.iterdir()} == files      # really ended, also behind a .venv's python.exe
    tab.wait(tab.idle)
    assert tab.items["dem"].text(1) == "Up to date" and tab.items["water"].text(1) == "Not run yet"
    tab.run()
    tab.wait(tab.idle)
    assert {tab.items[s.name].text(1) for s in STAGES} == {"Up to date", "Not used", "Your own file"}


def test_sizes_on_the_print(window, prep_tab):
    """Sizes on the ground are shown while the file has them; the button swaps them for sizes on the print, from the nozzle until set."""
    tab, project = prep_tab, window.project
    select(tab, "water")
    if "print_sizes" not in tab.buttons:                             # a project that has print sizes already
        project.set("WATER_GROW_M", 50.0, "prep", "water")
        tab._show_stage()
    assert "WATER_GROW_M" in tab.fields and "WATER_GROW_MM" not in tab.fields and tab.fields["WATER_MIN_WIDTH_MM"].text() == "off"
    window.ask = lambda *a: True
    tab.buttons["print_sizes"].click()
    assert "WATER_GROW_M" not in tab.fields and "print_sizes" not in tab.buttons and project.get("WATER_GROW_M", which="prep") in (None, "")
    field = tab.fields["WATER_MIN_WIDTH_MM"]
    assert field.text() == "from the nozzle: 0.25 mm"
    field.setValue(0.5)
    assert project.get("WATER_MIN_WIDTH_MM", which="prep") == 0.5
    field.setValue(0)
    assert field.text() == "0 mm" and project.get("WATER_MIN_WIDTH_MM", which="prep") == 0
    field.setValue(field.minimum())
    assert project.get("WATER_MIN_WIDTH_MM", which="prep") == ""


def test_settings_of_the_stages(window, prep_tab):
    tab, project = prep_tab, window.project
    for s in STAGES:                                                 # looking at a stage changes nothing
        select(tab, s.name)
    assert not window.isWindowModified()
    select(tab, "dem")
    assert tab.fields["DEM_RES_M"].text() == "auto"
    tab.fields["DEM_RES_M"].setValue(250)
    tab.fields["DEM_RES_M"].setValue(0)
    assert project.get("DEM_RES_M", which="prep") == ""
    tab.fields["DEM_FILL_SMOOTHING"].setValue(3)
    assert type(project.get("DEM_FILL_SMOOTHING", which="prep")) is int
    rasters = tab.fields["DEM_SOURCES"]
    rasters.add([project.folder / "sources" / "better.tif"])
    assert "Add folder..." in rasters.buttons
    rasters.list.setCurrentRow(1)
    rasters.move_up()
    assert project.get("DEM_SOURCES", which="prep") == ["sources/better.tif", "dem_source.tif"]
    select(tab, "forest")
    classes = tab.fields["FOREST_CLASSES"]
    classes.edit.setText("41, 4x")
    assert not classes.note.isHidden() and project.get("FOREST_CLASSES", which="prep") == [1]
    classes.edit.setText("41, 42")
    assert classes.note.isHidden() and project.get("FOREST_CLASSES", which="prep") == [41, 42]
    toggle = tab.fields["FOREST_IN_UNMAPPED"]                        # read by the tiler too: in project.toml
    assert not toggle.isChecked() and project.get("FOREST_IN_UNMAPPED") in (None, False)
    toggle.setChecked(True)
    assert project.get("FOREST_IN_UNMAPPED") is True and project.get("FOREST_IN_UNMAPPED", which="prep") is None
    toggle.setChecked(False)
    assert project.get("FOREST_IN_UNMAPPED") is False


def test_add_and_remove_in_the_prep_tab(window, prep_tab):
    tab, project = prep_tab, window.project
    select(tab, "unmapped")
    assert list(tab.buttons) == ["add"] and not tab.fields
    tab.add_stage()
    assert tab.fields["UNMAPPED_MIN_ISLAND_KM2"].value() == 3 and project.get("UNMAPPED_PATH") == "interim/unmapped_mask.gpkg"
    assert window.save()
    tab.wait(tab.idle)
    assert tab.items["unmapped"].text(1) == "UNMAPPED_SOURCE is not set in the prep config"
    tab.run()                                                        # the rest runs; the DEM needs it and has to wait
    tab.wait(tab.idle)
    log = tab.log.toPlainText()
    assert "Unmapped land is left out" in log and "DEM is left out" in log and tab.items["water"].text(1) == "Up to date"
    window.ask = lambda *a: True
    tab.remove_stage()
    assert tab.items["unmapped"].text(1) == "Not used" and project.get("UNMAPPED_PATH") == ""


def test_prep_of_a_new_project(window, app, tmp_path):
    """What is still missing is said in words, stage or project; a project without a prep.toml can get one."""
    window.show()
    old_project(window, "a")
    tab = window.prep_tab
    window.tabs.setCurrentWidget(tab)

    def wait():
        end = time.time() + 60
        while tab._check:
            assert time.time() < end
            app.processEvents()
            time.sleep(0.01)
    wait()
    assert tab.note.isHidden() and tab.items["print"].text(1) == "No projection picked yet" and tab.items["land_mask"].text(1) == "Waiting for Print and printer"
    make_project(tmp_path / "map")
    for key, value in (("CRS", 3338), ("PRINT_SIZE_MM", 80.0)):
        window.project.set(key, value)
    assert window.save()
    wait()
    assert tab.items["outer_border"].text(1) == "LAND_SOURCE is not set in the prep config" and tab.note.isHidden()
    assert tab.items["tile_grid"].text(1) == "Waiting for Outermost border"

    (window.project.folder / "prep.toml").unlink()
    window.open_project(window.project.folder)
    assert tab.pages.currentIndex() == 1
    tab.create_prep()
    assert tab.pages.currentIndex() == 0 and (window.project.folder / "prep.toml").is_file() and not window.isWindowModified()
    tab.stop()


def test_border_and_grid_are_made_unless_given(window, prep_tab, tmp_path):
    """A project with its own files uses them; the stages can take over, and a refined grid stays when it gets out of date."""
    tab, project = prep_tab, window.project
    assert tab.items["outer_border"].text(1) == tab.items["tile_grid"].text(1) == "Your own file"
    project.set("OVERHANG_PATH", "")
    select(tab, "tile_grid")
    assert tab.fields["GRID_PATH"].edit.text() == "tiles.gpkg"
    tab.fields["GRID_PATH"].edit.setText("")
    assert tab.items["tile_grid"].text(1) == "No file picked yet" and project.get("GRID_PATH") == ""
    tab.add_stage()
    select(tab, "outer_border")
    window.ask = lambda *a: True                                     # use the result instead of the own file
    tab.add_stage()
    assert project.get("BORDER_PATH") == "interim/outer_border.gpkg" and project.get("GRID_PATH") == "interim/tile_grid.gpkg"
    window.ask = lambda *a: pytest.fail("unexpected question")
    tab.run()
    tab.wait(tab.idle)
    assert {tab.items[s.name].text(1) for s in STAGES} == {"Up to date", "Not used"}, tab.log.toPlainText()

    path = project.folder / "interim" / "tile_grid.gpkg"
    grid = gpd.read_file(path)
    grid.assign(geometry=grid.translate(10)).to_file(path, layer="tile_grid", driver="GPKG")
    select(tab, "tile_grid")
    tab.fields["GRID_TILE_MARGIN_MM"].setValue(7)
    tab.run()                                                        # no question: kept
    tab.wait(tab.idle)
    assert "hand-edited tile_grid.gpkg is kept" in tab.log.toPlainText() and tab.items["tile_grid"].text(1) == "Out of date, edited by hand"
    assert gpd.read_file(path).total_bounds[0] == pytest.approx(grid.total_bounds[0] + 10)
    window.ask = lambda *a: True
    tab.run("tile_grid")                                             # asked for: a new one
    tab.wait(tab.idle)
    assert tab.items["tile_grid"].text(1) == "Up to date" and window.errors == []

    lines = tab.fields["GRID_LINES"]                                 # Grid layout: two radio buttons, the first one when not set
    assert lines.value() == "latlon"
    lines.buttons["rectangular"].click()
    assert project.get("GRID_LINES", which="prep") == "rectangular"
    tab.run("tile_grid")
    tab.wait(tab.idle)
    assert tab.items["tile_grid"].text(1) == "Up to date" and window.errors == []
    assert all(g.equals(g.envelope) for g in gpd.read_file(path).geometry)


def test_a_new_print_size_counts_at_once(window, prep_tab):
    """Not saved yet, and the stages that depend on it are out of date already; back to the old size, and they are not."""
    tab, project = prep_tab, window.project
    tab.run()
    tab.wait(tab.idle)
    before = {s.name: tab.items[s.name].text(1) for s in STAGES}
    assert before["dem"] == "Up to date"
    print_form(window).size.setValue(project.get("PRINT_SIZE_MM") / 2)
    tab.wait(tab.idle)
    assert window.isWindowModified() and "new print size" in tab.note.text()
    assert tab.items["dem"].text(1) == "Out of date" and tab.items["land_mask"].text(1) == before["land_mask"]
    print_form(window).size.setValue(project.get("PRINT_SIZE_MM") * 2)
    tab.wait(tab.idle)
    assert {s.name: tab.items[s.name].text(1) for s in STAGES} == before and window.errors == []


def test_preview(window, prep_tab):
    """The map shows the files the tiler will use: all of them at the start, those switched on later once read, and again when a file changes."""
    tab, view, interim = prep_tab, prep_tab.preview, window.project.folder / "interim"
    assert all(box.isChecked() for box in view.boxes.values())     # every layer is on at the start
    tab.wait(lambda: not view.busy)
    assert set(view.items) == {"outer_border", "tile_grid", "layout_border"} and not view.boxes["land_mask"].isEnabled()   # the rest isn't made yet
    assert [(t.label, t.fits) for t in view.grid.tiles] == [("1", True), ("2", True), ("3", True), ("4", True)]
    assert view.items["outer_border"].boundingRect().width() == pytest.approx(40_000, rel=0.01)
    view.boxes["all_veg"].setChecked(False)                          # switched on again below
    tab.run()
    tab.wait(lambda: tab.idle() and not view.busy)
    made = {n for n, box in view.boxes.items() if box.isEnabled()} - {"all_veg"}
    assert {"land_mask", "dem", "water", "forest"} <= made and set(view.items) == made and view.note.isHidden()
    land = view.items["land_mask"]
    assert land.boundingRect().center().y() == pytest.approx(-CENTRE[1], abs=200)         # north is up
    assert view.errors == {}
    x0, x1 = view.items["dem"].sceneTransform().mapRect(view.items["dem"].boundingRect()).getCoords()[::2]
    assert (x0 + x1) / 2 == pytest.approx(CENTRE[0], abs=500)
    size = view.view.size()
    view.boxes["all_veg"].setChecked(True)                           # what is said about it lies over the map, which stays where it is
    assert view.note.isVisible() and "Reading" in view.note.text() and view.view.rect().contains(view.note.geometry())
    QApplication.processEvents()
    assert view.view.size() == size
    tab.wait(lambda: not view.busy)
    assert view.note.isHidden() and view.view.size() == size
    view.boxes["forest"].setChecked(False)
    assert not view.items["forest"].isVisible() and not window.isWindowModified()

    path = interim / "land_mask.gpkg"                                # changed, as in QGIS
    gdf = gpd.read_file(path)
    gdf.assign(geometry=gdf.buffer(-5_000)).to_file(path, layer="land_mask", driver="GPKG")
    view.refresh()
    tab.wait(lambda: not view.busy)
    assert view.items["land_mask"].boundingRect().width() == pytest.approx(land.boundingRect().width() - 10_000, rel=0.02)

    (window.project.folder / "tiles.gpkg").write_text("not a map")
    view.refresh()
    tab.wait(lambda: not view.busy)
    assert "Tile grid can't be shown" in view.note.text() and "tile_grid" not in view.items


def test_mounting_holes(window, prep_tab, monkeypatch):
    """Not used until the stage is added; then they are placed, shown to scale, and moved ones are kept. New ones don't have the tiles' fit checked again."""
    tab, view, project = prep_tab, prep_tab.preview, window.project
    tab.wait(lambda: not view.busy)
    assert tab.items["mount_points"].text(1) == "Not used" and not view.boxes["mount_points"].isEnabled()
    select(tab, "mount_points")
    assert set(tab.buttons) == {"add"} and "MOUNT_POINTS_PATH" in tab.fields
    tab.add_stage()
    assert project.get("MOUNT_POINTS_PATH") == "interim/mount_points.gpkg" and "changes" not in tab.buttons
    tab.fields["MOUNT_EDGE_MM"].setValue(8)                          # each tile is about 40 x 30 mm
    tab.fields["MOUNT_OVERHANG_MM"].setValue(10)
    assert window.save()
    tab.wait(lambda: tab.idle() and not view.busy)
    checks, check_fit = [], layout._check_fit
    monkeypatch.setattr(layout, "_check_fit", lambda *a: checks.append(1) or check_fit(*a))
    tab.run("mount_points")
    tab.wait(lambda: tab.idle() and not view.busy)
    assert not checks and view.grid.tiles[0].fits is not None
    holes, count = view.items["mount_points"], len(gpd.read_file(project.folder / "interim" / "mount_points.gpkg"))
    assert count >= 8
    assert tab.items["mount_points"].text(1) == "Up to date" and holes.isVisible() and window.errors == []
    assert len(holes.places) == count and holes.radius == pytest.approx(2.8 * 500, rel=1e-4)        # 5.6 mm wide at 1 : 500,000
    path = project.folder / "interim" / "mount_points.gpkg"
    moved = gpd.read_file(path)
    moved.iloc[1:].to_file(path, layer="mount_points", driver="GPKG")
    tab.fields["MOUNT_EDGE_MM"].setValue(9)
    assert window.save()
    tab.run()
    tab.wait(lambda: tab.idle() and not view.busy)
    assert len(view.items["mount_points"].places) == count - 1 and "edited by hand" in tab.items["mount_points"].text(1)


def test_grid_is_checked_for_the_printer(window, prep_tab):
    """Tiles that don't fit are red, with a warning in the list; saved settings count."""
    tab, view, project = prep_tab, prep_tab.preview, window.project
    item = tab.items["tile_grid"]
    tab.wait(lambda: not view.busy)
    assert item.text(1) == "Your own file"

    project.set("DUAL_W_MM", 30.0)                                   # each tile is about 40 x 30 mm
    project.set("DUAL_D_MM", 35.0)
    assert window.save()
    tab.wait(lambda: tab.idle() and not view.busy and view.grid.tiles[0].fits is False)
    assert [t.fits for t in view.grid.tiles] == [False] * 4
    assert item.text(1) == "Your own file, 4 tiles do not fit the printer" and not item.icon(1).isNull()
    assert "Tile 3: " in item.toolTip(1) and "30 x 35 mm" in item.toolTip(1)
    view.boxes["tile_grid"].setChecked(False)                        # out of sight: still checked
    assert not view.items["tile_grid"].isVisible()
    project.set("DUAL_W_MM", 300.0)
    project.set("DUAL_D_MM", 320.0)
    assert window.save()
    tab.wait(lambda: tab.idle() and not view.busy and item.text(1) == "Your own file")
    project.set("PRINT_SIZE_MM", 0)                                  # can't be checked: shown all the same
    assert window.save()
    tab.wait(lambda: tab.idle() and not view.busy and view.grid.unchecked)
    assert {t.fits for t in view.grid.tiles} == {None} and "PRINT_SIZE_MM" in item.toolTip(1)


def test_bowties(window, prep_tab):
    """A stage like the others; depth and clearance are kept in project.toml, the rest in prep.toml."""
    tab, view, project = prep_tab, prep_tab.preview, window.project
    tab.wait(lambda: not view.busy)
    assert tab.items["bowties"].text(1) == "Not used" and not view.boxes["bowties"].isEnabled()
    select(tab, "bowties")
    tab.add_stage()
    assert project.get("BOWTIES_PATH") == "interim/bowties.gpkg" and tab.fields["BOWTIE_WIDTH_MM"].value() == 20 and tab.fields["DOVETAIL_HEIGHT_MM"].value() == 7.4
    for key, value in (("BOWTIE_WIDTH_MM", 8), ("BOWTIE_WAIST_MM", 6), ("BOWTIE_LENGTH_MM", 8), ("DOVETAIL_CLEARANCE_MM", 0.1), ("DOVETAIL_HEIGHT_MM", 6)):
        tab.fields[key].setValue(value)
    assert project.get("DOVETAIL_CLEARANCE_MM") == 0.1 and project.get("BOWTIE_WIDTH_MM", which="prep") == 8 and project.get("DOVETAIL_CLEARANCE_MM", which="prep") is None
    assert window.save()
    tab.run("bowties")
    tab.wait(lambda: tab.idle() and not view.busy)
    assert tab.items["bowties"].text(1) == "Up to date" and view.items["bowties"].isVisible() and window.errors == [], tab.log.toPlainText()
    view.boxes["bowties"].setChecked(False)
    assert not view.items["bowties"].isVisible() and view.items["tile_grid"].isVisible()
    window.ask = lambda *a: True
    tab.remove_stage()
    assert project.get("BOWTIES_PATH") == "" and "bowties" not in view.items


def test_preview_is_exact_where_it_can_be(monkeypatch):
    """Simplifying each layer by itself leaves gaps along shared edges: not done to layers with few points."""
    ring = shapely.Point(0, 0).buffer(1_000_000, quad_segs=500)
    assert preview._simplified(np.array([ring]), 2_000_000)[0].equals_exact(ring)
    monkeypatch.setattr(preview, "EXACT_POINTS", 100)
    fine = preview._simplified(np.array([ring]), 2_000_000)[0]
    assert len(fine.exterior.coords) < 2_000 and ring.symmetric_difference(fine).area < 2 * np.pi * 1e6 * 10
    monkeypatch.setattr(preview, "MAX_POINTS", 150)
    assert len(preview._simplified(np.array([ring]), 2_000_000)[0].exterior.coords) <= 150


@pytest.mark.parametrize("opacity, darkest", [(1.0, 0), (0.6, 102)])
def test_preview_blocks_show_no_cuts(app, monkeypatch, tmp_path, opacity, darkest):
    """Layers are cut into blocks to draw them quickly: the picture is the same as in one piece, holes and all, whole or zoomed in, also when
    what is below shines through."""
    rng = np.random.default_rng(1)
    land = shapely.Point(0, 0).buffer(100_000, quad_segs=2_000)
    holes = shapely.union_all([shapely.Point(*p).buffer(4_000) for p in rng.uniform(-70_000, 70_000, (60, 2))])
    path = tmp_path / "land.gpkg"
    gpd.GeoDataFrame(geometry=[land.difference(holes)], crs=CRS).to_file(path, driver="GPKG")
    monkeypatch.setattr(preview, "BLOCK_POINTS", 300)
    pen, brush = QPen(Qt.PenStyle.NoPen), QBrush(QColor("#000000"))
    items = [preview.ShapeItem(preview.read_vector(path, CRS, whole=whole), brush, pen, opacity) for whole in (True, False)]
    assert len(items[0].blocks) == 1 and len(items[1].blocks) > 50 and items[0].bounds == items[1].bounds
    for part in (items[0].bounds.adjusted(-100_000, -100_000, 100_000, 100_000), items[0].bounds, QRectF(-30_000, -30_000, 40_000, 40_000)):
        pictures = []
        for item in items:
            scene, image = QGraphicsScene(), QImage(300, 300, QImage.Format.Format_Grayscale8)
            scene.addItem(item)
            image.fill(255)
            painter = QPainter(image)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            scene.render(painter, QRectF(0, 0, 300, 300), part)
            painter.end()
            scene.removeItem(item)
            pictures.append(np.frombuffer(image.constBits(), np.uint8).reshape(300, image.bytesPerLine())[:, :300].astype(int))
        off = np.abs(pictures[0] - pictures[1])
        inside = pictures[0] <= darkest + 1
        assert abs(pictures[0].min() - darkest) <= 1 and (off > 40).mean() < 0.002 and off[inside].max() < 20      # no lines where blocks meet


def test_preview_is_dragged_by_whole_pixels(app, monkeypatch):
    view = preview.MapView()
    view.resize(400, 300)
    view.extent = QRectF(0, 0, 1_000, 1_000)
    view.fit()
    view.scale(3, 3)
    back = view.viewport()                                           # else a dark window leaves lines while dragging, on scaled screens
    assert back.palette().color(back.backgroundRole()) == view.backgroundBrush().color()
    bar = view.horizontalScrollBar()

    def drag(ratio):
        monkeypatch.setattr(view, "devicePixelRatioF", lambda: ratio)
        values = [bar.value()]
        for kind, x in [("Press", 200)] + [("Move", 200 - i) for i in range(1, 30)] + [("Release", 171)]:
            left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
            at = QPointF(x, 100)
            event = QMouseEvent(getattr(QEvent.Type, f"MouseButton{kind}" if kind != "Move" else "MouseMove"), at, at, none if kind == "Move" else left,
                                none if kind == "Release" else left, Qt.KeyboardModifier.NoModifier)
            {"Press": view.mousePressEvent, "Move": view.mouseMoveEvent, "Release": view.mouseReleaseEvent}[kind](event)
            values.append(bar.value())
        return values[-1] - values[0], {b - a for a, b in zip(values, values[1:])}
    assert drag(1.0) == (29, {0, 1}) and drag(2.0) == (29, {0, 1})
    assert drag(1.5) == (28, {0, 2}) and drag(1.25) == (28, {0, 4})


def test_preview_zooms_around_the_cursor(app):
    """The wheel zooms in and out around what is under the cursor, wherever the mouse last moved."""
    view = preview.MapView()
    view.resize(400, 300)
    view.extent = QRectF(0, 0, 1_000, 1_000)
    view.fit()
    for at, steps in ((QPointF(300, 80), 1), (QPointF(60, 250), 2), (QPointF(350, 200), -1)):
        held = view.mapToScene(at.toPoint())
        view.wheelEvent(QWheelEvent(at, at, QPoint(), QPoint(0, 120 * steps), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                    Qt.ScrollPhase.NoScrollPhase, False))
        after = view.mapToScene(at.toPoint())
        assert abs(after.x() - held.x()) < 2 / view.transform().m11() + 1e-9 and abs(after.y() - held.y()) < 2 / view.transform().m11() + 1e-9


def test_preview_follows_a_run(window, prep_tab):
    """Layers that are made anew are hidden, still ticked and marked; each one is back as soon as its stage is done."""
    tab, view = prep_tab, prep_tab.preview
    tab.run()
    tab.wait(lambda: tab.idle() and not view.busy)
    assert {"land_mask", "ice", "water"} <= set(view.items)

    def look():
        """(state of the marks, what is shown), for every moment of a run"""
        marks = {la.name: view._state(la) for la in LAYERS if view._state(la)}
        shown = {n for n, i in view.items.items() if i.isVisible()}
        assert not shown & set(marks) and all(view.boxes[n].isChecked() for n in ("land_mask", "ice", "water", "tile_grid"))
        moments.append((marks, shown))
        return tab.idle() and not view.busy
    moments = []
    select(tab, "ice")
    tab.fields["ICE_MIN_AREA_KM2"].setValue(1)                       # one layer out of date: the others stay
    tab.run()
    tab.wait(look)
    assert any(m == {"ice": "running"} for m, _ in moments) and all(set(m) <= {"ice"} for m, _ in moments)
    assert all({"land_mask", "water", "tile_grid"} <= shown for _, shown in moments) and "ice" in moments[-1][1]

    moments.clear()
    select(tab, "land_mask")
    tab.fields["LAND_CLIP_PAD_KM"].setValue(19)                      # everything depends on it; the own border and grid are never hidden
    tab.run()
    tab.wait(look)
    assert any(m.get("land_mask") == "running" and m.get("water") == "waiting" for m, _ in moments)
    assert any("land_mask" in shown and m.get("water") for m, shown in moments)       # back before the run is over
    assert all({"outer_border", "tile_grid"} <= shown for _, shown in moments) and {"land_mask", "ice", "water"} <= moments[-1][1]

    tab.run("water")
    tab.wait(lambda: view.making == {"water"})
    tab.stop_clicked()
    assert view.items["water"].isVisible() and not view.to_make and not view._spin.isActive()


def test_open_a_result(window, prep_tab, monkeypatch, tmp_path):
    opened = []
    monkeypatch.setattr("tiler.ui.open_file.find_qgis", lambda: None)
    monkeypatch.setattr("tiler.ui.open_file.QDesktopServices.openUrl", lambda url: opened.append(url.toLocalFile()))
    monkeypatch.setattr("tiler.ui.open_file.QProcess.startDetached", lambda *a: (opened.append(a) or True, 1))
    select(prep_tab, "ice")
    prep_tab.open(prep_tab.stage.result)
    assert opened[0].endswith("/interim/ice_mask.gpkg") and "Set QGIS path" in window.errors[0]
    program = tmp_path / "qgis.exe"
    program.touch()
    window.settings.setValue("qgis", str(program))
    prep_tab.open(prep_tab.stage.result)
    assert opened[1][0] == str(program) and opened[1][1][0].endswith("ice_mask.gpkg") and len(window.errors) == 1


def test_open_edits_with_the_result_below(window, prep_tab, monkeypatch, tmp_path):
    """The edits file's empty layers get the result's extent (QGIS can't place them without one), and the result opens first, below them."""
    from tiler.core import gpkg_extent
    opened = []
    monkeypatch.setattr("tiler.ui.open_file.QProcess.startDetached", lambda *a: (opened.append(a) or True, 1))
    program = tmp_path / "qgis.exe"
    program.touch()
    window.settings.setValue("qgis", str(program))
    select(prep_tab, "ice")
    edits, result = tmp_path / "ice_edits.gpkg", tmp_path / "ice_mask.gpkg"
    gpd.GeoDataFrame(geometry=[Point(CENTRE).buffer(1000)], crs=CRS).to_file(result, driver="GPKG")
    for layer in ("add", "remove"):                                 # as made before: empty, no extent
        gpd.GeoDataFrame({"note": np.array([], dtype=str)}, geometry=[], crs=CRS).to_file(edits, layer=layer, driver="GPKG",
                                                                                          geometry_type="MultiPolygon")
    monkeypatch.setattr(prep_tab, "_edits_path", lambda: edits)
    monkeypatch.setattr(prep_tab, "_interim", lambda name: result)
    assert gpkg_extent.extent(edits) is None and gpkg_extent.extent(result)
    prep_tab.open_edits()
    assert gpkg_extent.extent(edits) == gpkg_extent.extent(result)
    assert opened[0][0] == str(program) and [Path(p) for p in opened[0][1]] == [result, edits]



# ---------------------------------------------------------------- generate
@pytest.fixture
def generate(window, app, tmp_path):
    """The Generate tab of a project whose layers are ready; tab.wait as for the Prep tab."""
    _, prep = make_project(tmp_path / "projects" / "isle", n_workers=2)
    prep_inputs_run(prep)
    tab = window.generate_tab
    window.app_tab.tiles.setValue(4)
    tab.idle = lambda: not tab.running and tab._check is None and tab._asked is None

    def wait(condition):
        end = time.time() + 180
        while not condition():
            assert time.time() < end, tab.log.toPlainText()
            app.processEvents()
            time.sleep(0.01)
    tab.wait = wait
    window.show()
    window.open_project(tmp_path / "projects" / "isle")
    assert tab._check is None                                        # nothing is started before the tab is opened
    window.tabs.setCurrentWidget(tab)
    tab.seen = set()                                                 # statuses until the previews are there
    wait(lambda: tab.seen.update(tile_texts(tab)) or previews_done(tab))
    yield tab
    tab.stop()


def prep_inputs_run(prep):
    subprocess.run([sys.executable, "-m", "tiler.core.prep_inputs", str(prep)], cwd=ROOT, check=True, capture_output=True)


def tile_texts(tab):
    return [i.text(1) for tag, i in tab.items.items() if tag != "layout"]


def test_build_from_the_generate_tab(window, generate):
    """Ticked tiles are built, with their state in the list; a changed setting puts them out of date."""
    tab, folder = generate, window.project.folder / "tiles"
    assert list(tab.items) == ["tile_01", "tile_02", "tile_03", "tile_04", "layout"] and tile_texts(tab) == ["Pending: preview ready"] * 4
    assert tab.build_button.text() == "Build 4 tiles" and not window.isWindowModified()
    tab.tick(["tile_01", "tile_03"])
    seen = set()
    tab.build()
    tab.wait(lambda: seen.update(tile_texts(tab)) or tab.idle())
    assert tile_texts(tab) == ["Up to date: preview ready", "Pending: preview ready"] * 2 and tab.ticked == []
    assert sorted(p.name for p in folder.glob("*.3mf")) == ["tile_01.3mf", "tile_03.3mf"]
    assert {"Queued", "Running: Painting"} <= seen and any(t.startswith("Done: ") for t in seen), seen
    log = tab.log.toPlainText()
    assert "\x1e" not in log and "Building 2 tiles on 4 workers" in log and tab.progress.isHidden()

    tab.tick(tab.due_button.click() or tab.ticked)
    assert tab.ticked == ["tile_02", "tile_04", "layout"]
    tab.fields["VERT_EXAG"].setValue(3)
    assert "Unsaved" in tab.note.text() and window.isWindowModified()
    tab.tick(["tile_01"])
    questions = []
    window.ask = lambda *a: questions.append(a[0])
    tab.build()                                                      # saved, checked, asked, and no
    tab.wait(tab.idle)
    assert questions == ["Tile 1 is there already, built with other settings or input files."] and not window.isWindowModified()
    assert tile_texts(tab)[0].startswith("Out of date") and not tab.running and tab.ticked == ["tile_01"]
    window.ask = lambda *a: True
    tab.build()
    tab.wait(tab.idle)
    assert tile_texts(tab)[0] == "Up to date: preview ready" and tile_texts(tab)[2].startswith("Out of date") and window.errors == []


def test_what_is_up_to_date_is_asked_about(window, generate, monkeypatch):
    class Fake(QObject):
        text, event, ended = Signal(str), Signal(dict), Signal(bool)
        made = []

        def __init__(self, config, args, parent=None):
            super().__init__(parent)
            self.args, self.output = args, ""
            self.made.append(self)

        def start(self):
            pass

        def stop(self):
            pass
    tab, asked = generate, []
    monkeypatch.setattr("tiler.ui.generate_tab.BuildProcess", Fake)
    tab.tiles["tile_02"] |= {"state": "current", "text": "up to date"}
    tab.tick(["tile_01", "tile_02"])
    for answer, args in ((None, None), (0, ["--workers", "4", "--tiles", "tile_01"]), (1, ["--workers", "4", "--tiles", "tile_01", "tile_02", "--rebuild"])):
        window.choose = lambda *a, answer=answer: asked.append(a[0]) or answer
        Fake.made.clear()
        tab.build()
        assert [f.args for f in Fake.made] == ([args] if args else [])
        tab.stop()
    assert asked == ["Tile 2 is up to date."] * 3 and tab.tiles["tile_01"]["state"] == "new"

    window.choose = lambda *a: 0
    tab.build()
    window.prep_tab.run()                                            # not at the same time
    assert "Build running" in window.errors.pop() and not window.prep_tab.running
    run = tab._run
    run.event.emit({"event": "tile", "tag": "tile_01", "state": "running", "text": "Painting"})
    assert tab.progress_text.text() == "1 running, 0 queued" and tile_texts(tab)[0] == "Running: Painting"
    run.event.emit({"event": "tile", "tag": "tile_01", "state": "fail", "text": "MemoryError()", "warnings": []})
    run.ended.emit(True)
    assert tab.tiles["tile_01"]["state"] == "failed" and "tile_01" in tab.ticked
    for sig, text in (("a", "Error: see below"), ("a", "Error: see below"), ("b", "Pending: preview ready")):        # until its settings change
        if not tab._check:
            tab.check()
        tab._check.event.emit({"event": "status", "problem": "", "tiles": [{"tag": "tile_01", "label": "1", "state": "new", "text": "pending", "sig": sig}]})
        tab._check.ended.emit(True)
        assert tile_texts(tab) == [text] and tab.ticked == ["tile_01"]


def test_suggested_exaggeration(window, generate):
    """Told by the check, once there is a DEM; used only when asked for."""
    tab = generate
    tab.wait(lambda: tab._check is None)
    assert tab.heights["factor"] > 0 and tab.heights["text"] in tab.heights_text.text() and tab.fields["VERT_EXAG"].value() == 2
    tab.heights = {"factor": 12, "text": "12 (some words)"}
    tab._show_heights()
    assert "× 12" in tab.heights_text.text() and tab.heights_button.isEnabled() and not window.project.modified
    tab.heights_button.click()
    assert window.project.get("VERT_EXAG") == 12 and window.project.modified and not tab.heights_button.isEnabled()
    tab.heights = None
    tab._show_heights()
    assert "pending DEM" in tab.heights_text.text() and tab.heights_button.isHidden()


def test_new_projects_take_the_suggested_exaggeration(window, generate):
    """VERT_EXAG "" (new projects): the field follows the suggestion, unsaved, until another value is picked."""
    tab = generate
    tab.wait(lambda: tab._check is None)
    window.project.set("VERT_EXAG", "", section="terrain")
    window.project.save()
    tab.heights = {"factor": 12, "text": "12 (some words)"}
    tab._show_heights()
    assert tab.fields["VERT_EXAG"].value() == 12 and "active until changed" in tab.heights_text.text()
    assert window.project.get("VERT_EXAG") == "" and not window.project.modified and not tab.heights_button.isEnabled()
    tab.fields["VERT_EXAG"].setValue(5)
    assert window.project.get("VERT_EXAG") == 5 and "in use" not in tab.heights_text.text()


def test_layout_in_the_list(window, generate):
    """Last in the list, not ticked by itself, and not to be had without its outline, which a prep stage makes."""
    tab, project = generate, window.project
    tab.wait(lambda: not tab.preview.busy and tab.preview.grid)
    assert list(tab.items)[-1] == "layout" and "layout" not in tab.ticked and tab.tiles["layout"]["state"] == "new"
    tab.all_button.click()
    assert tab.build_button.text() == "Build 4 tiles + layout"
    tab.tick(["layout"])
    assert tab.build_button.text() == "Build layout"
    project.set("OVERHANG_PATH", "")
    assert window.save()
    tab.check()
    tab.wait(tab.idle)
    assert "layout" not in tab.items and len(tab.items) == 4 and tab.ticked == []          # not in the list without its prep stage
    tab.all_button.click()
    assert tab.build_button.text() == "Build 4 tiles"
    project.set("OVERHANG_PATH", "gone.gpkg")
    assert window.save()
    tab.check()
    tab.wait(tab.idle)
    tab._make_previews()
    assert "layout" not in {*tab.tile_view._todo, *tab.tile_view._runs}         # nothing to show without its outline
    assert tab.items["layout"].isDisabled() and "OVERHANG_PATH not found" in tab.items["layout"].text(1) and "layout" not in tab.ticked
    project.set("OVERHANG_PATH", "")
    assert window.save()

    window.tabs.setCurrentWidget(window.prep_tab)
    select(window.prep_tab, "layout_border")
    window.prep_tab.add_stage()
    window.prep_tab.fields["LAYOUT_SETBACK_MM"].setValue(2)
    assert window.save()
    window.prep_tab.run("layout_border")
    tab.wait(lambda: not window.prep_tab.running and window.prep_tab._check is None)
    window.tabs.setCurrentWidget(tab)
    tab.wait(tab.idle)
    tab.tick(["layout"])
    tab.fields["TEMPLATES_HEIGHT_MM"].setValue(3)
    tab.build()
    tab.wait(tab.idle)
    tab.wait(lambda: previews_done(tab))
    assert tab.items["layout"].text(1) == "Up to date: preview ready" and (project.folder / "tiles" / "layout.3mf").is_file() and window.errors == []
    assert tab._file("layout").name == "layout.3mf" and tab.preview.grid


def test_bowties_in_the_list(window, generate):
    """Between the tiles and the layout, ticked like the tiles, with a preview and a file of their own."""
    tab, project = generate, window.project
    key = affinity.scale(Point(CENTRE[0], CENTRE[1] + 6_000).buffer(1_500, quad_segs=1), 1, 0.8)
    gpd.GeoDataFrame(geometry=[key], crs=CRS).to_file(project.folder / "keys.gpkg", layer="bowties")
    project.set("BOWTIES_PATH", "keys.gpkg", section="paths")
    assert window.save()
    tab.check()
    tab.wait(tab.idle)
    assert list(tab.items)[-2:] == ["bowties", "layout"] and tab.items["bowties"].text(0) == "Bowties" and "bowties" in tab.ticked
    assert tab.build_button.text() == "Build 4 tiles + bowties"
    reopen(window, tab)
    tab.wait(lambda: previews_done(tab))
    assert tab.items["bowties"].text(1) == "Pending: preview ready"
    tab.list.setCurrentItem(tab.items["bowties"])
    assert tab.tile_view.text.text().startswith("Bowties: 1 for the tiles, 7.2 mm thick; 1 for the layout, 5 mm thick; 2 plates"), tab.tile_view.text.text()
    tab.tick(["bowties"])
    tab.build()
    tab.wait(tab.idle)
    assert tab.items["bowties"].text(1) == "Up to date: preview ready" and tab._file("bowties").is_file() and window.errors == []
    asked = []
    window.ask = lambda *a: asked.append(a[0])
    tab.tick(["bowties"])
    tab.build()
    assert asked == ["The bowties are up to date."] and not tab.running


def test_stop_building(window, generate):
    tab, folder = generate, window.project.folder / "tiles"
    tab.build()
    tab.wait(lambda: any(t["state"] == "running" for t in tab.tiles.values()) or tab.idle())
    assert tab.running
    window.ask = lambda *a: False
    window.close_project()                                           # asked, and no
    assert window.project is not None and tab.running
    tab.stop_clicked()
    files = {f: f.stat().st_mtime_ns for f in folder.iterdir()}
    time.sleep(2)
    assert {f: f.stat().st_mtime_ns for f in folder.iterdir()} == files and not tab.running       # the workers ended, too
    tab.wait(tab.idle)
    tab.tick(t for t in tab.tiles if t != "layout")
    window.choose = lambda *a: 0                                     # one may have been finished
    tab.build()
    tab.wait(tab.idle)
    assert tile_texts(tab) == ["Up to date: preview ready"] * 4


def test_settings_of_the_tiler(window, generate):
    """Colours come from the Studio template; a slot left out goes along with the one it stands for."""
    tab, project = generate, window.project
    assert tab.fields["FOREST_FILAMENT"].currentData() == 2 and tab.fields["FOREST_FILAMENT"].count() == 18 and not tab.colours_note.isHidden()
    assert not tab.fields["UNMAPPED_FILAMENT"].isEnabled() and not tab.fields["MARK_FILAMENT"].isEnabled()
    pick_template(window, tab, "template.3mf")
    assert tab.fields["FOREST_FILAMENT"].count() == 6 and tab.colours_note.isHidden()
    tab.fields["LAND_BASE_FILAMENT"].setCurrentIndex(4)
    assert project.get("LAND_BASE_FILAMENT") == 5 and tab.fields["UNMAPPED_FILAMENT"].currentData() == 5 and project.get("UNMAPPED_FILAMENT") is None
    tab.fields["MARK_ARROW_ENABLED"].setChecked(True)
    assert tab.fields["MARK_FILAMENT"].isEnabled() and project.get("MARK_ID_ENABLED") is False and project.get("MARK_ARROW_ENABLED") is True
    sea, lowest = tab.reference.buttons()                            # Reference altitude: one of two
    assert [b.text() for b in (sea, lowest)] == ["Sea level", "Lowest terrain"] and sea.isChecked()
    lowest.click()
    assert project.get("HEIGHTS_FROM_LOWEST_LAND") is True and not sea.isChecked()
    sea.click()
    assert project.get("HEIGHTS_FROM_LOWEST_LAND") is False and not lowest.isChecked()
    lift = tab.fields["COAST_STEP_MM"]                               # Land lift above sea: whole layers
    assert lift.value() == pytest.approx(project.get("COAST_STEP_MM"))
    lift.setValue(0.35)
    assert project.get("COAST_STEP_MM") == pytest.approx(0.32) and lift.value() == pytest.approx(0.32)
    lift.stepUp()
    assert project.get("COAST_STEP_MM") == pytest.approx(0.4)
    lift.setValue(0)                                                 # at least one layer
    assert project.get("COAST_STEP_MM") == pytest.approx(0.08)
    assert not tab.fields["MOUNT_HOLE_DIAMETER_MM"].isEnabled()
    project.set("MOUNT_POINTS_PATH", "my_holes.gpkg", section="paths")
    tab._enable_colours()
    assert tab.fields["MOUNT_HOLE_DIAMETER_MM"].isEnabled() and tab.fields["MOUNT_HOLE_DEPTH_MM"].text() == "= pocket depth"
    tab.fields["MOUNT_HOLE_DIAMETER_MM"].setValue(4)
    tab.fields["MOUNT_HOLE_DEPTH_MM"].setValue(6)
    assert (project.get("MOUNT_HOLE_DIAMETER_MM"), project.get("MOUNT_HOLE_DEPTH_MM")) == (4, 6)
    project.set("MOUNT_POINTS_PATH", "")
    assert "DOVETAIL_ENABLED" not in tab.fields                      # a prep stage
    tab.fields["OUTPUT_FOLDER"].setText("")
    assert project.get("OUTPUT_FOLDER") == "isle_tiles" == tab.fields["OUTPUT_FOLDER"].placeholderText()
    assert window.save()
    read_toml(project.folder / "project.toml")


def test_generate_says_what_is_missing(window, app, tmp_path):
    window.show()
    old_project(window, "a")
    tab = window.generate_tab
    window.tabs.setCurrentWidget(tab)
    end = time.time() + 60
    while tab._check:
        assert time.time() < end
        app.processEvents()
        time.sleep(0.01)
    assert tab.note.text() and "Traceback" not in tab.note.text() and not tab.build_button.isEnabled() and not window.isWindowModified()


def test_list_says_what_does_not_fit(window, generate):
    """The map in the Prep tab knows."""
    tab = generate
    tab.wait(lambda: tab.preview.grid)
    assert not any("fit the printer" in t for t in tile_texts(tab)) and "tile_grid" in tab.preview.items
    window.project.set("DUAL_W_MM", 20.0)
    assert window.save()
    tab.wait(lambda: tab.idle() and all("too big for plate" in t for t in tile_texts(tab)))


def previews_done(tab):
    return tab.idle() and not tab._opened and not tab.tile_view._runs and not tab.tile_view._todo


def reopen(window, tab):
    window.tabs.setCurrentWidget(window.app_tab)
    window.tabs.setCurrentWidget(tab)


def test_tile_previews(window, generate, monkeypatch):
    """Opening the tab works out all tiles, several at once; again only if files or settings changed, and only when it is opened again."""
    from tiler.ui import tile_view
    tab, view = generate, generate.tile_view
    started, most = [], []
    start = tile_view.TileView._start
    monkeypatch.setattr(tile_view.TileView, "_start", lambda v, tag: (start(v, tag), started.append(tag), most.append(len(v._runs))))
    tab.wait(lambda: previews_done(tab))
    kept = lambda tag: view._kept[view._key(tag)]
    assert tab.seen == {"Pending", "Building preview", "Pending: preview ready"} and tile_texts(tab) == ["Pending: preview ready"] * 4
    assert tab.items["layout"].text(1) == "Pending: preview ready"
    assert len(view._kept) == 5 and all(k.tile and k.state for k in view._kept.values())
    assert tab.list.currentItem() is tab.items["tile_01"] and view.tile is kept("tile_01").tile     # the first one, without a click
    assert view.text.text().startswith("Tile 1: 4") and "north up" in view.text.text() and view._item is not None
    first = view.tile

    def middle():
        image = view._item.levels[0]
        return image.pixelColor(image.width() - 3, 3).getRgb()[:3]   # the island's centre: ice
    before, text = middle(), view.text.text()
    pick_template(window, tab, "template.3mf")
    tab.wait(lambda: middle() != before)
    assert middle()[2] > middle()[0] and window.isWindowModified()   # the template's blue, without saving
    tab.fields["VERT_EXAG"].setValue(5)
    tab.wait(lambda: view.text.text() != text)
    tab.fields["HEIGHT_CURVE"].setValue(0.5)                         # bent when drawn, without reading the tile again
    tab.wait(lambda: view._drawn and view._drawn[3] == 0.5)
    assert window.project.get("HEIGHT_CURVE") == 0.5 and view._bent_tile[2].curve == 0.5 and view._bent_tile[0] is view.tile
    assert window.save()
    started.clear()
    tab.list.setCurrentItem(tab.items["tile_04"])
    assert view.tile is kept("tile_04").tile
    tab.list.setCurrentItem(tab.items["layout"])
    assert view.tile is kept("layout").tile and view.text.text().startswith("Layout: 4 sheets, 5 mm thick") and view._item is not None
    tab.fields["TEMPLATES_HEIGHT_MM"].setValue(4)                    # at once, like the colours
    tab.wait(lambda: "4 mm thick" in view.text.text())
    tab.fields["TEMPLATES_HEIGHT_MM"].setValue(5)
    assert window.save()
    tab.list.setCurrentItem(tab.items["tile_01"])
    tab.wait(tab.idle)
    reopen(window, tab)
    tab.wait(lambda: previews_done(tab))
    assert started == [] and view.tile is first                      # colours and heights are no reason

    number, arrow = tab.fields["MARK_ID_ENABLED"], tab.fields["MARK_ARROW_ENABLED"]
    assert not number.isChecked() and not arrow.isChecked()
    window.project.set("MARK_FILAMENT", 2)
    seen = []
    with monkeypatch.context() as m:
        m.setattr("tiler.ui.generate_tab.template_colours", lambda project: ["#0000ff", "#ffffff"])
        for on in (True, False):
            number.setChecked(on)
            arrow.setChecked(on)
            colours = view.look()[0]
            seen.append(colours["MARK_FILAMENT"] == colours["BAMBU_SEA_FILAMENT"])
    assert seen == [False, True]
    tab.wait(lambda: previews_done(tab))
    number.setChecked(True)                                          # at once, unsaved: each mark has its own switch
    assert len(view._runs) == 4 and window.project.get("MARK_ID_ENABLED") is True and window.project.get("MARK_ARROW_ENABLED") is False
    tab.wait(lambda: previews_done(tab))
    assert len(view.tile.marks) and view.tile is not first
    first = view.tile
    edge, runs = tab.fields["BULLNOSE_ENABLED"], []
    for on in (True, False, True):                                   # at once, without saving; each time those on their way are stopped
        edge.setChecked(on)
        assert not any(r in view._runs.values() for r in runs) and view.tile is first
        assert len(view._runs) == (4 if on else 0)                   # off again: the old ones are still good
        runs += view._runs.values()
    tab.wait(lambda: previews_done(tab))
    assert view.tile.size_mm > first.size_mm and window.isWindowModified()
    round_, _ = view.tile, started.clear()
    assert window.save()
    reopen(window, tab)
    tab.wait(lambda: previews_done(tab))
    assert started == [] and view.tile is round_                     # saving it changes nothing about them
    edge = tab.fields["BULLNOSE_ENABLED"]
    edge.setChecked(False)
    tab.wait(lambda: previews_done(tab))
    assert view.tile.size_mm == first.size_mm and window.save()
    tab.wait(tab.idle)
    started.clear()

    first = view.tile
    most.clear()
    window.project.set("SURFACE_WATER_MIN_WIDTH_MM", 4.0)
    assert window.save()
    tab.wait(lambda: previews_done(tab))
    assert started == [] and view.tile is first                      # not while the tab stays open
    reopen(window, tab)
    assert started == ["tile_01", "tile_02", "tile_03", "tile_04"] and view._todo == ["layout"] and max(most) == 4 and view.tile is first and "updating" in view.text.text()
    assert tile_texts(tab) == ["Building preview"] * 4
    assert window.may_prep() and not view._runs and not view._todo   # ended at once
    assert tile_texts(tab) == ["Pending"] * 4                        # the old pictures are still there, but out of date
    reopen(window, tab)
    tab.wait(lambda: previews_done(tab))
    assert view.tile is not first and tab.list.currentItem() is tab.items["tile_01"]

    window.project.set("FOREST_PATH", "gone.gpkg")
    assert window.save()
    reopen(window, tab)
    tab.wait(lambda: previews_done(tab) and view.error)
    assert "FOREST_PATH not found" in view.text.text() and window.errors == []
    window.close_project()
    assert view.tile is None and view.text.text() == "" and not view._runs


def test_tile_preview_queue(window, generate, monkeypatch):
    """The one picked goes first, a build goes before the others, and the cache doesn't grow past its limit."""
    from tiler.ui import tile_view
    tab, view = generate, generate.tile_view
    tab.wait(lambda: previews_done(tab))
    tile = view.tile
    size = view._kept[view._key("tile_01")].size
    assert 0 < size <= tile_view.BIGGEST
    started = []

    def start(tag):
        started.append(tag)
        view._runs[tag] = None
    monkeypatch.setattr(view, "_start", start)
    monkeypatch.setattr(view, "stop", lambda: None)
    tags = ["tile_01", "tile_02", "tile_03", "tile_04"]
    window.app_tab.tiles.setValue(1)
    view._kept.clear()
    view.update_all(tags)
    view.show_tile("tile_03", "3")
    assert started == ["tile_01"] and view._todo == ["tile_03", "tile_02", "tile_04"]

    def ends():
        tag, _ = view._runs.popitem()
        view._keep(tag, tile_view.Kept("x", tile))
        view.go_on()
    ends()
    assert started == ["tile_01", "tile_03"] and view.tile is None
    monkeypatch.setattr(view, "busy", lambda: True)                  # a build
    ends()
    assert view.tile is tile and not view._runs and view._todo == ["tile_02", "tile_04"]
    view.show_tile("tile_04", "4")
    assert started[2:] == ["tile_04"]
    monkeypatch.setattr(view, "busy", lambda: False)
    monkeypatch.setattr(tile_view, "BIGGEST", size)
    monkeypatch.setattr(tile_view, "CACHE_BYTES", 3 * size)
    ends()
    assert len(started) == 3 and view._todo == ["tile_02"]           # full: no more by itself
    view.show_tile("tile_02", "2")
    ends()
    assert [tag for _, tag in view._kept] == ["tile_03", "tile_04", "tile_02"]       # the one not used for longest went


def test_the_app_starts_without_a_console():
    """Double-clicked on Windows it has no output at all: sys.stdout and sys.stderr are None."""
    code = ("import sys; out, sys.stdout, sys.stderr = sys.stderr, None, None\n"
            "try:\n    import tiler.ui.__main__, tiler.ui.main_window\nexcept BaseException as e:\n    out.write(repr(e)); sys.exit(1)")
    run = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr


def test_show_all_layers(window, generate):
    """Every layer the project has is switched on and drawn; those it doesn't use stay off."""
    tab, view = generate, generate.preview
    window.tabs.setCurrentWidget(window.prep_tab)
    tab.wait(view.isVisible)
    off = {name for name, box in view.boxes.items() if not box.isEnabled()}
    for box in view.boxes.values():                                 # all are on at the start: switch them off first
        box.setChecked(False)
    assert "crops" in off and not view.boxes["forest"].isChecked()
    view.all_button.click()
    tab.wait(lambda: not view.busy)
    there = set(view.boxes) - off
    assert all(view.boxes[n].isChecked() and view.items[n].isVisible() for n in there) and not view.boxes["crops"].isChecked()
    fit, every = view.fit_button.geometry(), view.all_button.geometry()
    assert every.top() >= fit.bottom() and (every.left(), every.width()) == (fit.left(), fit.width())


def test_saving_while_the_file_is_being_read(tmp_path):
    """Windows doesn't replace a file that is open; the previews and checks read project.toml whenever they start."""
    project = Project.create("a", tmp_path)
    project.set("VERT_EXAG", 7)
    reader = open(project.folder / "project.toml", "rb")
    threading.Timer(0.3, reader.close).start()
    project.save()
    assert read_toml(project.folder / "project.toml")["VERT_EXAG"] == 7 and not project.modified


def test_logins_in_app_settings(window, monkeypatch):
    """Stored in the keychain (one in memory, see conftest), the password field emptied, the state said; removed again."""
    from tiler.core import accounts
    row = window.app_tab.logins["earthdata"]
    assert "Not set" in row.state.text() and not row.remove_button.isEnabled()
    monkeypatch.setattr(accounts, "check", lambda account, user, password, context=None: (True, f"{account.name} takes this login"))
    row.user.setText("someone")
    row.password.setText("secret")
    row.save()
    assert accounts.stored(accounts.ACCOUNTS["earthdata"]) == ("someone", "secret") and row.password.text() == ""
    for _ in range(100):
        app = QApplication.instance()
        app.processEvents()
        if "OK:" in row.state.text():
            break
        time.sleep(0.02)
    assert "OK:" in row.state.text() and row.remove_button.isEnabled()
    row.remove()
    assert accounts.stored(accounts.ACCOUNTS["earthdata"]) is None and "Not set" in row.state.text() and row.user.text() == ""
    row.save()                                                       # nothing typed in
    assert window.errors and accounts.stored(accounts.ACCOUNTS["earthdata"]) is None


def test_token_in_app_settings(window):
    """Stored and shown with its date; something that isn't a token is refused; removed again."""
    import base64
    import json
    from tiler.core import accounts

    def part(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    token = f"{part({'typ': 'JWT'})}.{part({'uid': 'someone', 'exp': int(time.time()) + 40 * 86400})}.c2ln"
    row = window.app_tab.logins["earthdata"]
    assert row.token_state.text().startswith("Not set") and not row.remove_token_button.isEnabled()
    row.token.setText("not a token")
    row.save_token()
    assert window.errors and accounts.token(accounts.ACCOUNTS["earthdata"]) is None
    row.token.setText(token)
    row.save_token()
    assert accounts.token(accounts.ACCOUNTS["earthdata"]) == token and row.token.text() == ""
    assert "for someone" in row.token_state.text() and "expires" in row.token_state.text()
    row.remove_token()
    assert accounts.token(accounts.ACCOUNTS["earthdata"]) is None and row.token_state.text().startswith("Not set")


def test_token_or_login_switch(window):
    """Token at first; the switch shows only its own fields, is kept, and decides what the core may use."""
    import os
    from tiler.core import accounts
    from tiler.ui.app_tab import LoginRow
    account = accounts.ACCOUNTS["earthdata"]
    row = window.app_tab.logins["earthdata"]
    assert row.use_token.isChecked() and not row.token_part.isHidden() and row.login_part.isHidden()
    assert accounts.use(account) == "token"
    accounts.store(account, "someone", "secret")
    assert not accounts.usable(account) and accounts.opener(account) is None      # a login, but the switch says token
    seen = []
    row.changed.connect(lambda: seen.append(1))
    row.use_login.setChecked(True)
    assert seen and row.token_part.isHidden() and not row.login_part.isHidden()
    assert accounts.use(account) == "login" and accounts.usable(account) and accounts.opener(account).uses == "login"
    assert LoginRow(account, window).use_login.isChecked()                        # kept in the app's settings
    del os.environ[accounts.USE_ENV + "EARTHDATA"]                                # the command line: either
    assert accounts.use(account) is None and accounts.usable(account)