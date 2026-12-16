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

from synthetic import CRS, make_project
from test_pipeline import run
from test_sources import set_line
from tiler.core import fetch
from tiler.core.config import read_toml
from tiler.core.outline import joined_outline
from tiler.core.prep_inputs import load_config, read_union
from tiler.ui import us_states
from tiler.ui.main_window import MainWindow
from tiler.ui.new_project import NewProjectDialog
from tiler.ui.project import Project


# ---------------------------------------------------------------- the recipe
def test_every_state(tmp_path):
    """Its settings load, everything on its list can be downloaded, and every source setting points at something on the list."""
    assert len(us_states.names()) == 49 and not {"AK", "HI", "PR"} & set(us_states.names())
    project = Project.create("x", tmp_path)
    for code, name in us_states.names().items():
        datasets = fetch.parse(us_states.sources_list("x", [code]))
        files = [f for ds in datasets for f in ds.files]
        assert len(files) > 4 and not any(f.by_hand for f in files), name
        assert sum(f.about_size for f in files) == us_states.download_bytes([code]), name
        west, south, east, north = us_states.data()["states"][code]["bounds"]
        dem = us_states.data()["states"][code]["dem"]
        assert len(dem) <= (east - west + 2.1) * (north - south + 2.1), name
    us_states.fill(project, ["IA"], 300)
    read_toml(project.folder / "project.toml")
    C = load_config(project.folder / "prep.toml")
    listed = [ds.path for ds in fetch.read(project.folder)]
    for key in ("LAND_SOURCE", "ALL_VEG_SOURCE", "CROPS_SOURCE", "FOREST_SOURCE", "WATER_SOURCE", "WATER_LINES_SOURCE"):
        assert Path(C[key]).relative_to(tmp_path / "sources").as_posix() in {p.rstrip("/") for p in listed}, key
        assert fetch.not_there(project.folder, C[key]), key                           # so the stages say what to do
    assert fetch.not_there(project.folder, C["DEM_SOURCES"][0]) and not project.modified


def test_iowa_as_made_by_hand():
    """The recipe comes from a project set up by hand: the same rivers at its size."""
    scale = us_states.rough_scale(["IA"], 300)
    assert scale == pytest.approx(1_783_000, rel=0.05) and us_states.smallest_river_km2(1_783_000) == 2000
    assert us_states.smallest_river_km2(10_000) == 10


def test_several_states(tmp_path):
    """Pieces that two neighbours need are listed once; each has its own water file."""
    project = Project.create("two", tmp_path)
    us_states.fill(project, ["MO", "IA"], 500)
    assert project.get("LAND_WHERE", which="prep") == "STUSPS IN ('IA', 'MO')"
    water = [tmp_path / "sources" / "water" / "nhd" / f"NHD_H_{name}_State_GPKG.zip" for name in ("Iowa", "Missouri")]
    assert load_config(project.folder / "prep.toml")["WATER_SOURCE"] == [str(p) for p in water]
    assert us_states.download_bytes(["IA", "MO"]) < us_states.download_bytes(["IA"]) + us_states.download_bytes(["MO"])
    assert us_states.bytes_here(["IA", "MO"]) == 0
    (tmp_path / "sources" / "outlines" / "us_states").mkdir(parents=True)
    (tmp_path / "sources" / us_states.OUTLINES).write_bytes(b"x")                     # another project brought it
    assert us_states.bytes_here(["IA", "MO"]) == 3_249_332
    assert us_states.in_words(["IA", "MO", "NE"]) == "Iowa, Missouri and Nebraska"


def test_sizes_are_written_down_after_the_first_download(tmp_path):
    text = us_states.sources_list("x", ["DC"])
    for newline in ("\n", "\r\n"):
        (tmp_path / "SOURCES.md").write_bytes(text.replace("\n", newline).encode())
        path = next(f.path for ds in fetch.read(tmp_path) for f in ds.files if f.path.startswith(us_states.HEIGHTS))
        fetch.record(tmp_path, path, 123, "ab" * 32)
        files = {f.path: f for ds in fetch.read(tmp_path) for f in ds.files}
        assert files[path].size == 123 and files[path].sha256 == "ab" * 32 and "about" not in files[path].info and files[path].info["url"]
        new = (tmp_path / "SOURCES.md").read_bytes().decode()
        assert len(new.split(newline)) == len(text.split("\n")) + 2 and ("\r" in new) == (newline == "\r\n")


# ---------------------------------------------------------------- the dialog
@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def tick(dialog, name):
    next(dialog.list.item(i) for i in range(dialog.list.count()) if dialog.list.item(i).text() == name).setCheckState(Qt.CheckState.Checked)


def test_dialog(app, tmp_path):
    (tmp_path / "Iowa").mkdir()
    d = NewProjectDialog(tmp_path)
    assert d.states == [] and not d.ok.isEnabled()
    d.name.setText("plain")
    assert d.ok.isEnabled()
    d.name.setText("")
    d.kind.setCurrentIndex(1)
    assert not d.ok.isEnabled()
    tick(d, "Iowa")
    assert d.name.text() == "Iowa" and "already" in d.problem.text() and not d.ok.isEnabled()
    tick(d, "Missouri")
    assert d.name.text() == "Iowa and Missouri" and d.ok.isEnabled() and "GB" in d.about.text()
    d.search.setText("new")
    shown = [d.list.item(i).text() for i in range(d.list.count()) if not d.list.item(i).isHidden()]
    assert shown == ["Iowa", "Missouri", "New Hampshire", "New Jersey", "New Mexico", "New York"]
    d.name.setText("Corn")                                            # the user's own name stays
    tick(d, "Nebraska")
    assert d.name.text() == "Corn" and d.states == ["IA", "MO", "NE"]
    d.kind.setCurrentIndex(0)
    assert d.states == [] and d.ok.isEnabled()


def test_new_state_project_in_the_window(app, tmp_path):
    w = MainWindow(tmp_path / "projects", QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    w.error = lambda title, text: pytest.fail(text)
    w.new_project("Delaware", ["DE"], 250.0)
    assert w.tabs.currentWidget() is w.sources_tab and w.sources_tab.all_button.isEnabled() and not w.isWindowModified()
    assert w.project.get("PRINT_SIZE_MM") == 250 and "Albers" in w.project_tab.crs_note.text()
    tab = w.prep_tab                                                  # one water file or several
    tab.list.setCurrentItem(tab.items["water"])
    field = tab.fields["WATER_SOURCE"]
    one = w.project.get("WATER_SOURCE", which="prep")
    assert isinstance(one, str) and field.values() == [one]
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
