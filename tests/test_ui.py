"""The app: the main window, project folders, the map's pieces and the App settings tab (drawn off screen)."""
import os
import subprocess
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import geopandas as gpd
import numpy as np
import pytest
import shapely
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QMouseEvent, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import QApplication, QGraphicsScene

from synthetic import CRS, ROOT
from tiler.core.templates import empty, save_new
from tiler.ui import map_view
from tiler.ui.main_window import MainWindow
from tiler.ui.project import ProjectError, check_name, list_projects


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path):
    w = MainWindow(tmp_path / "projects", QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    w.errors = []
    w.error = lambda title, text: w.errors.append(text)             # a real message box would wait for a click
    w.ask = w.choose = lambda *a: pytest.fail("unexpected question")
    yield w
    w.deleteLater()


# ---------------------------------------------------------------- project folders
@pytest.mark.parametrize("name", ["", " a", "a.", ".a", "a/b", "a\\b", "a:b", "CON", "nul.x", "TAKEN"])
def test_bad_project_names(tmp_path, name):
    (tmp_path / "taken").mkdir()
    with pytest.raises(ProjectError):
        check_name(name, tmp_path)


def test_old_projects_are_listed_but_not_opened(window, tmp_path):
    """A folder with project.toml (from before the node editor) shows in the list and says why it doesn't open; nothing in it changes."""
    folders = window.projects_folder
    old = folders / "Old"
    old.mkdir(parents=True)
    (old / "project.toml").write_text("# mine\n", encoding="utf-8")
    (folders / "Loose").mkdir()
    save_new(empty(folders / "Nové místo"))
    assert [f.name for f in list_projects(folders)] == ["Nové místo", "Old"]
    window.close_project()
    assert [window.list.item(i).text() for i in range(window.list.count())] == ["Nové místo", "Old"]
    window.open_project(old)
    assert "before the node editor" in window.errors.pop() and window.project is None and sorted(p.name for p in old.iterdir()) == ["project.toml"]
    window.open_project(folders / "Loose")
    assert "no graph.toml" in window.errors.pop() and window.project is None
    window.open_project(folders / "Nové místo")
    assert not window.errors and window.project.name == "Nové místo" and window.tabs.currentWidget() is window.graph_tab
    names = [window.tabs.tabText(i) for i in range(window.tabs.count()) if window.tabs.isTabVisible(i)]
    assert names == ["Graph", "App settings", "Sources"] and window.windowTitle().startswith("Nové místo")
    window.open_project(old)                                         # the open one stays
    assert window.errors.pop() and window.project.name == "Nové místo"


# ---------------------------------------------------------------- the map's pieces
def test_map_is_exact_where_it_can_be(monkeypatch):
    """Simplifying each layer by itself leaves gaps along shared edges: not done to layers with few points."""
    ring = shapely.Point(0, 0).buffer(1_000_000, quad_segs=500)
    assert map_view._simplified(np.array([ring]), 2_000_000)[0].equals_exact(ring)
    monkeypatch.setattr(map_view, "EXACT_POINTS", 100)
    fine = map_view._simplified(np.array([ring]), 2_000_000)[0]
    assert len(fine.exterior.coords) < 2_000 and ring.symmetric_difference(fine).area < 2 * np.pi * 1e6 * 10
    monkeypatch.setattr(map_view, "MAX_POINTS", 150)
    assert len(map_view._simplified(np.array([ring]), 2_000_000)[0].exterior.coords) <= 150

@pytest.mark.parametrize("opacity, darkest", [(1.0, 0), (0.6, 102)])
def test_map_blocks_show_no_cuts(app, monkeypatch, tmp_path, opacity, darkest):
    """Layers are cut into blocks to draw them quickly: the picture is the same as in one piece, holes and all, whole or zoomed in, also when
    what is below shines through."""
    rng = np.random.default_rng(1)
    land = shapely.Point(0, 0).buffer(100_000, quad_segs=2_000)
    holes = shapely.union_all([shapely.Point(*p).buffer(4_000) for p in rng.uniform(-70_000, 70_000, (60, 2))])
    path = tmp_path / "land.gpkg"
    gpd.GeoDataFrame(geometry=[land.difference(holes)], crs=CRS).to_file(path, driver="GPKG")
    monkeypatch.setattr(map_view, "BLOCK_POINTS", 300)
    pen, brush = QPen(Qt.PenStyle.NoPen), QBrush(QColor("#000000"))
    items = [map_view.ShapeItem(map_view.read_vector(path, CRS, whole=whole), brush, pen, opacity) for whole in (True, False)]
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

def test_map_is_dragged_by_whole_pixels(app, monkeypatch):
    view = map_view.MapView()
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

def test_map_zooms_around_the_cursor(app):
    """The wheel zooms in and out around what is under the cursor, wherever the mouse last moved."""
    view = map_view.MapView()
    view.resize(400, 300)
    view.extent = QRectF(0, 0, 1_000, 1_000)
    view.fit()
    for at, steps in ((QPointF(300, 80), 1), (QPointF(60, 250), 2), (QPointF(350, 200), -1)):
        held = view.mapToScene(at.toPoint())
        view.wheelEvent(QWheelEvent(at, at, QPoint(), QPoint(0, 120 * steps), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                    Qt.ScrollPhase.NoScrollPhase, False))
        after = view.mapToScene(at.toPoint())
        assert abs(after.x() - held.x()) < 2 / view.transform().m11() + 1e-9 and abs(after.y() - held.y()) < 2 / view.transform().m11() + 1e-9


# ---------------------------------------------------------------- the app
def test_the_app_starts_without_a_console():
    """Double-clicked on Windows it has no output at all: sys.stdout and sys.stderr are None."""
    code = ("import sys; out, sys.stdout, sys.stderr = sys.stderr, None, None\n"
            "try:\n    import tiler.ui.__main__, tiler.ui.main_window\nexcept BaseException as e:\n    out.write(repr(e)); sys.exit(1)")
    run = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr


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


def test_project_folder_button(window, monkeypatch):
    opened = []
    monkeypatch.setattr("tiler.ui.main_window.QDesktopServices.openUrl", lambda url: opened.append(Path(url.toLocalFile())))
    window.show()
    assert not window.folder_button.isVisible()
    window.new_project("Mine")
    window.tabs.setCurrentWidget(window.sources_tab)                # there on every tab
    assert window.folder_button.isVisible()
    window.folder_button.click()
    assert opened == [window.project.folder]
    window.close_project()
    assert not window.folder_button.isVisible()
