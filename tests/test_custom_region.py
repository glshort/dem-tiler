"""New projects from land polygons of the user's own: the projection from their extent, their outline the map's edge."""
import os
import subprocess
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import geopandas as gpd
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from shapely.geometry import Point, box

from synthetic import ROOT
from tiler.core import projection
from tiler.core.prep_inputs import load_config
from tiler.ui import custom_region
from tiler.ui.main_window import MainWindow
from tiler.ui.new_project import CUSTOM, EMPTY, NewProjectDialog
from tiler.ui.project import Project, ProjectError

AMES = (447_000, 4_655_000)                                         # UTM 15N (NAD83, EPSG:26915), metres


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def circle(tmp_path):
    """A circle of 2 km radius in Ames, in a layer of its own name, after a layer of points."""
    path = tmp_path / "given" / "ames_circle.gpkg"
    path.parent.mkdir()
    gpd.GeoDataFrame(geometry=[Point(AMES)], crs=26915).to_file(path, layer="towns", driver="GPKG")
    gpd.GeoDataFrame(geometry=[Point(AMES).buffer(2000)], crs=26915).to_file(path, layer="circle", driver="GPKG")
    return path


@pytest.mark.parametrize("bounds, expected", [
    ((-93.7, 42.0, -93.6, 42.1), 32615),                            # a few km of Iowa: its UTM zone
    ((151.0, -34.0, 151.5, -33.5), 32756),                          # Sydney: southern zone
    ((-187.5, 51.0, -130.0, 71.5), "+proj=aea"),                    # Alaska, across 180
    ((-73.0, 59.7, -11.4, 83.7), "+proj=laea"),                     # Greenland, near the pole
    ((10.0, -10.0, 40.0, 10.0), "+proj=laea"),                      # across the equator
])
def test_suggest(bounds, expected):
    crs = projection.suggest(bounds)
    assert crs == expected if isinstance(expected, int) else crs.startswith(expected)
    if not isinstance(crs, int):
        assert "+lon_0=" in crs and -180 <= float(crs.split("+lon_0=")[1].split()[0]) <= 180


def test_bounds_across_180():
    gdf = gpd.GeoDataFrame(geometry=[box(178, 50, 179.5, 51), box(-179.5, 50, -178, 51)], crs=4326)
    assert projection.lonlat_bounds(gdf) == pytest.approx((-182, 50, -178, 51))
    with pytest.raises(ValueError):
        projection.lonlat_bounds(gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)]))                # no CRS


def test_recipe(tmp_path, circle):
    """The file is copied in and is the land source (its polygon layer), its outline the edge; the map's border comes out as the circle."""
    project = Project.create("ames", tmp_path / "projects")
    custom_region.fill(project, circle, 300)
    copy = project.folder / circle.name
    C = load_config(project.folder / "prep.toml")
    assert copy.is_file() and C["LAND_SOURCE"] == str(copy) and C["LAND_SOURCE_LAYER"] == "circle"
    assert project.get("CRS") == 32615 and project.get("PRINT_SIZE_MM") == 300 and not project.modified
    assert C["BORDER_MARGIN_MM"] == 0 and C["BORDER_MIN_PART_PERCENT"] == 0 and project.get("REGION_TEMPLATE", which="prep") == custom_region.NAME
    assert all(project.get(k, which="prep") is not None for k in ("ALL_VEG_CLASSES", "FOREST_CLASSES"))
    done = subprocess.run([sys.executable, "-m", "tiler.core.prep_inputs", str(project.folder / "prep.toml"), "--only", "print,outer_border"],
                          cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stdout + done.stderr
    border = gpd.read_file(load_config(project.folder / "prep.toml")["BORDER_PATH"]).to_crs(26915)
    assert border.union_all().symmetric_difference(Point(AMES).buffer(2000)).area < 0.01 * Point(AMES).buffer(2000).area


def test_no_polygons(tmp_path):
    path = tmp_path / "points.gpkg"
    gpd.GeoDataFrame(geometry=[Point(AMES)], crs=26915).to_file(path, driver="GPKG")
    with pytest.raises(ProjectError, match="no polygon layer"):
        custom_region.look(path)


def test_file_saved_after_it_was_picked(app, tmp_path):
    """Picked while its layer was still empty (QGIS edits not saved yet): checked again when the dialog gets focus back."""
    path = tmp_path / "home.gpkg"
    gpd.GeoDataFrame(geometry=gpd.GeoSeries([], crs=26915), crs=26915).to_file(path, layer="home", driver="GPKG",
                                                                                     geometry_type="Polygon")
    d = NewProjectDialog(tmp_path / "projects")
    d.use_file(path)
    assert "holds no shapes" in d.problem.text() and not d.ok.isEnabled()
    gpd.GeoDataFrame(geometry=[Point(AMES).buffer(500)], crs=26915).to_file(path, layer="home", driver="GPKG")
    d.show()
    d.activateWindow()
    app.processEvents()
    d._check_file()                                                 # offscreen platforms may not send the activation event
    d._update()
    assert d.problem.text() == "" and d.ok.isEnabled()


def test_copy_keeps_what_is_in_the_wal(tmp_path):
    """A GeoPackage open in QGIS keeps new features in its -wal file; the copy into the project has them."""
    import sqlite3
    path = tmp_path / "home.gpkg"
    gpd.GeoDataFrame(geometry=[Point(AMES).buffer(500)], crs=26915).to_file(path, layer="home", driver="GPKG")
    held = sqlite3.connect(path)                                    # stands in for QGIS: WAL mode, no checkpoint while it is open
    for name in ("ST_IsEmpty", "ST_MinX", "ST_MaxX", "ST_MinY", "ST_MaxY"):     # the GPKG triggers' functions (GDAL's own, not in plain SQLite)
        held.create_function(name, 1, lambda g: 0)
    held.execute("PRAGMA journal_mode=WAL")
    held.execute("PRAGMA wal_autocheckpoint=0")
    held.execute("INSERT INTO home (geom) SELECT geom FROM home")
    held.commit()
    assert (tmp_path / "home.gpkg-wal").is_file()
    custom_region.copy_gpkg(path, tmp_path / "copy.gpkg")
    held.close()
    assert len(gpd.read_file(tmp_path / "copy.gpkg", layer="home")) == 2


def test_dialog_and_window(app, tmp_path, circle, monkeypatch):
    d = NewProjectDialog(tmp_path / "projects")
    monkeypatch.setattr("tiler.ui.new_project.QFileDialog.getOpenFileName", lambda *a: ("", ""))
    d.kind.setCurrentIndex(CUSTOM)                                  # picker cancelled: back to where it was
    assert d.kind.currentIndex() == EMPTY and d.custom is None
    d.use_file(circle)
    assert d.kind.currentIndex() == CUSTOM and d.custom == str(circle) and d.name.text() == "ames_circle" and d.ok.isEnabled()
    assert not d.map_part.isHidden() and d.places_part.isHidden() and "UTM zone 15N" in d.about.text()
    points = tmp_path / "points.gpkg"
    gpd.GeoDataFrame(geometry=[Point(AMES)], crs=26915).to_file(points, driver="GPKG")
    d.use_file(points)
    assert "no polygon layer" in d.problem.text() and not d.ok.isEnabled()
    w = MainWindow(tmp_path / "projects", QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    w.error = lambda title, text: pytest.fail(text)
    w.new_project("Ames", print_mm=250.0, custom=str(circle))
    assert w.tabs.currentWidget() is w.prep_tab and w.project.get("CRS") == 32615
    assert (w.project.folder / circle.name).is_file()
