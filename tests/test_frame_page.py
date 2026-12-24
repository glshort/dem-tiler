"""The Frame Picker in the editor: swapping it in, its settings, and the box on the map (drawn off screen)."""
import json
import threading

import numpy as np
import pytest
import shapely
from pyproj import Transformer
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QLabel, QMenu

from synthetic import make_project, run
from tiler.core.common import parse_crs
from tiler.core.projection import centred
from tiler.ui import frame_page
from test_graph import synthetic_graph
from test_graph_tab import app, on_disk, settle, until, window  # noqa: F401  (fixtures)


@pytest.fixture
def tab(window, tmp_path):  # noqa: F811
    folder = window.projects_folder / "Framed"
    folder.mkdir(parents=True)
    make_project(folder)
    synthetic_graph(folder)
    run("tiler.core.graph", folder, "--to", "border")
    window.open_project(folder)
    tab = window.graph_tab
    settle(tab)
    tab.canvas.pick(["border"])
    return tab


def ready(tab):
    settle(tab)
    until(lambda: not tab.frame.busy, "the region on the map")


def framed(tab, **values):
    tab.swap("border", "frame_picker")
    tab._apply("border", {"width_mm": 102.0, "height_mm": 52.0, "clearance_mm": 1.0, "backer_mm": 0.0, **values})
    ready(tab)


def pull(view, a, b, steps=4):
    """The mouse from a to b, places on the scene."""
    a, b = (QPointF(view.mapFromScene(p)) for p in (a, b))
    left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
    for kind, p, button, held in (("MouseButtonPress", a, left, left), *(("MouseMove", a + (b - a) * k / steps, none, left) for k in range(1, steps + 1)),
                                  ("MouseButtonRelease", b, left, none)):
        QApplication.sendEvent(view.viewport(), QMouseEvent(getattr(QEvent.Type, kind), p, view.viewport().mapToGlobal(p), button, held, Qt.KeyboardModifier.NoModifier))


def states(tab):
    return {i: tab._state(i)[0] for i in tab.graph.ids}


def test_swap_from_the_menu(tab, monkeypatch):
    menus = []
    monkeypatch.setattr(QMenu, "popup", lambda self, *a: menus.append(self))
    before, steps = tab.graph.text, len(tab._undo)
    tab._node_menu("border", None)
    next(a for a in menus[-1].actions() if a.text() == "Replace with Frame Picker").trigger()
    assert on_disk(tab).raw("border")["type"] == "frame_picker" and len(tab._undo) == steps + 1
    assert tab.below.currentWidget() is tab.frame and set(tab.panel.fields) >= {"width_mm", "backer_mm", "raise_mm"}
    form = tab.panel.form
    assert form.isRowVisible(tab.panel.fields["raise_mm"]) and tab.panel.fields["width_mm"].value() > 0
    tab.panel.fields["backer_mm"].setValue(0)
    assert not form.isRowVisible(tab.panel.fields["raise_mm"])
    tab._node_menu("border", None)
    next(a for a in menus[-1].actions() if a.text() == "Replace with Outer Border").trigger()
    assert on_disk(tab).raw("border")["type"] == "border" and tab.below.currentWidget() is tab.map
    for _ in range(3):
        tab.undo()
    assert tab.graph.text == before
    tab._node_menu("dem", None)
    assert not any("Replace" in a.text() for a in menus[-1].actions())
    settle(tab)


def test_print_size_comes_from_the_frame(tab):
    framed(tab, backer_mm=4.0)
    tab.canvas.pick(["print"])
    settle(tab)
    assert not tab.panel.form.isRowVisible(tab.panel.fields["size_mm"]) and not tab.panel.form.isRowVisible(tab.panel.fields["axis"])
    assert any("110 \u00d7 60 mm, set by Frame Picker" in w.text() for w in tab.panel.findChildren(QLabel))
    assert on_disk(tab).settings("print")["size_mm"] == 80
    assert tab.map.items                                            # the plate, with the frame's size on it


def test_the_box_on_the_map(tab):
    framed(tab)
    page, view = tab.frame, tab.frame.view
    x, y, wide = page.where()
    x0, y0, x1, y1 = page.land.bounds
    assert x - wide / 2 < x0 and x + wide / 2 > x1 and view.box.isVisible() and not page.buttons["apply"].isEnabled()     # around all of the land
    assert "Ground: " in page.caption.text() and "Print: 100 \u00d7 50 mm" in page.caption.text() and "tile" in page.caption.text()
    text, now, looked = tab.graph.text, states(tab), view.transform()

    r = view.box.inner
    pull(view, r.center(), r.center() + QPointF(3000, 2000))        # inside: moves it
    pixel = 1.5 / view.transform().m11()
    assert page.where()[:2] == pytest.approx((x + 3000, y - 2000), abs=2 * pixel) and page.where()[2] == pytest.approx(wide)
    assert tab.graph.text == text and states(tab) == now and page.buttons["apply"].isEnabled() and "Not applied" in page.caption.text()
    page.revert()
    assert page.where() == pytest.approx((x, y, wide)) and not page.buttons["revert"].isEnabled()

    r = view.box.inner
    pull(view, r.bottomRight(), r.bottomRight() - QPointF(r.width() / 2, 0))             # a corner: the opposite one stays, and so do the proportions
    new = view.box.inner
    assert new.width() / new.height() == pytest.approx(2) and new.topLeft().x() == pytest.approx(r.left(), abs=1) and new.topLeft().y() == pytest.approx(r.top(), abs=1)
    assert new.width() < r.width() or new.height() == pytest.approx(r.height(), rel=0.02)
    assert view.transform() == looked                               # the map itself stays where it is
    pull(view, r.bottomRight(), r.bottomRight() - QPointF(1, 1))    # no box there any more: moves the map
    kept = page.where()
    steps = len(tab._undo)
    page.apply()
    s = on_disk(tab).settings("border")
    assert s["ground_width_km"] == pytest.approx(kept[2] / 1000, abs=1e-3) and "," in s["center"] and len(tab._undo) == steps + 1
    assert page.where() == pytest.approx(kept, abs=2) and not page.buttons["apply"].isEnabled()
    ready(tab)
    assert tab._state("border")[0] in ("outdated", "new")

    page.scale.setValue(200_000)
    assert page.where()[2] == pytest.approx(20_000) and page.where()[:2] == pytest.approx(kept[:2], abs=2)
    page.fit_region()
    page.apply()
    assert "center" not in on_disk(tab).raw("border") and page.where() == pytest.approx((x, y, wide))
    page.turn()
    s = on_disk(tab).settings("border")
    assert (s["width_mm"], s["height_mm"]) == (52, 102) and view.box.inner.height() > view.box.inner.width()

    ready(tab)
    tab.run("border")
    settle(tab)
    made = json.loads((tab.graph.interim / "border/frame.json").read_text(encoding="utf-8"))
    assert tab._state("border")[0] == "current" and (made["size_mm"], made["height_mm"]) == (50, 100)


def test_a_run_applies_the_box(tab):
    framed(tab)
    page = tab.frame
    assert "Fits the whole region" in page.caption.text()
    x, y, wide = page.where()
    page._dragged(x + 2000, y - 1000, wide / 2)
    page._say()
    assert "Fits the whole region" not in page.caption.text() and "Not applied" in page.caption.text()
    tab.canvas.pick(["dem"])
    settle(tab)
    tab.canvas.pick(["border"])
    ready(tab)
    assert page.where() == pytest.approx((x + 2000, y - 1000, wide / 2)) and page.buttons["apply"].isEnabled()       # still there after another node

    tab.canvas.pick(["print"])                                      # a run from anywhere takes it
    steps = len(tab._undo)
    tab.run("border")
    settle(tab)
    s = on_disk(tab).settings("border")
    assert s["ground_width_km"] == pytest.approx(wide / 2000, abs=1e-3) and s["center"] and len(tab._undo) == steps + 1
    assert tab._state("border")[0] == "current" and "box applied" in tab.log.toPlainText()
    made = tab.graph.frame().terrain.bounds
    assert made[2] - made[0] == pytest.approx(wide / 2, rel=1e-3) and (made[0] + made[2]) / 2 == pytest.approx(x + 2000, abs=2)
    tab.canvas.pick(["border"])
    ready(tab)
    assert not page.buttons["apply"].isEnabled() and "Not applied" not in page.caption.text() and "Fits the whole region" not in page.caption.text()

    page.fit_region()                                               # from the panel's own button, which is made anew by it
    assert "Fits the whole region" in page.caption.text()
    tab.panel.run.emit(False)
    settle(tab)
    assert "center" not in on_disk(tab).raw("border") and tab._state("border")[0] == "current"


def test_a_run_leaves_a_box_that_was_overtaken(tab):
    """The position was changed after the box was drawn, while another node was picked."""
    framed(tab)
    x, y, wide = tab.frame.where()
    tab.frame._dragged(x, y, wide / 2)
    tab.canvas.pick(["print"])
    tab._apply("border", {"ground_width_km": 30.0})
    tab.run("border")
    settle(tab)
    assert on_disk(tab).settings("border")["ground_width_km"] == 30 and tab.frame.draft is None and "box applied" not in tab.log.toPlainText()


def test_neighbours_come_after_the_land(tab, monkeypatch):
    """They can be big (Canada's coast): the box and its buttons don't wait for them."""
    go = threading.Event()
    monkeypatch.setattr(frame_page, "_around", lambda *a: go.wait(60) and np.array([shapely.box(0, 0, 1000, 1000)], dtype=object))
    try:
        tab.swap("border", "frame_picker")
        assert tab.panel.centre_button.isVisible() and not tab.panel.centre_button.isEnabled()       # there before the land is
        tab._apply("border", {"width_mm": 102.0, "height_mm": 52.0})
        ready(tab)
        assert tab.frame.view.box.isVisible() and tab.panel.centre_button.isEnabled() and len(tab.frame._items) == 1
    finally:
        go.set()
    until(lambda: len(tab.frame._items) == 2, "the neighbours on the map")
    assert tab.frame._items[1].zValue() < tab.frame._items[0].zValue()


def test_projection_centred_on_the_box(tab):
    framed(tab, backer_mm=4.0)
    page = tab.frame
    x, y, wide = page.where()
    page._dragged(x + 4000, y - 3000, wide / 2)
    page._show()
    lon, lat = Transformer.from_crs(page.crs, 4326, always_xy=True).transform(x + 4000, y - 3000)
    before, steps, tilt = tab.graph.text, len(tab._undo), page._tilt(x + 4000, y - 3000)
    assert tab.panel.centre_button.isEnabled()
    page._say()
    assert "outside the region" not in page.caption.text()
    tab.panel.centre_button.click()
    ready(tab)
    g = on_disk(tab)
    assert g.settings("region")["crs"] == f"+proj=laea +lat_0={lat:.4f} +lon_0={lon:.4f} +datum=WGS84 +units=m +no_defs"
    assert tab._state("region")[0] == "current" and tab._state("border")[0] == "outdated" and len(tab._undo) == steps + 1
    assert page.where() == pytest.approx((0, 0, wide / 2), abs=10)      # the same place and width; now the middle of the map
    assert abs(page._tilt(*page.where()[:2])) < 0.001 and abs(page._tilt(*page.where()[:2])) <= abs(tilt)
    assert page.view.box.isVisible() and not tab.panel.centre_button.isEnabled() and not page.buttons["apply"].isEnabled()
    page._dragged(5000, 0, wide / 2)
    assert tab.panel.centre_button.isEnabled()                          # moved on: can be centred again
    page.revert()
    tab.run("border")
    settle(tab)
    assert tab._state("border")[0] == "current"
    tab.undo()
    assert tab.graph.text == before
    settle(tab)


@pytest.mark.parametrize("lat, lon", [(58.3, -134.4), (83.0, -40.0), (0.0, 20.0), (-45.0, 179.9)])
def test_centred_projection_is_straight_anywhere(lat, lon):
    to = Transformer.from_crs(4326, parse_crs(centred(lat, lon)), always_xy=True)
    x, y = to.transform([lon, lon], [lat, lat + 0.01])
    assert x == pytest.approx([0, 0], abs=1e-3) and y[0] == pytest.approx(0, abs=1e-3) and y[1] == pytest.approx(1113, abs=10)


def test_before_the_region_ran(window, tmp_path):  # noqa: F811
    folder = window.projects_folder / "New"
    folder.mkdir(parents=True)
    make_project(folder)
    synthetic_graph(folder)
    window.open_project(folder)
    tab = window.graph_tab
    settle(tab)
    tab.canvas.pick(["border"])
    framed(tab)
    page = tab.frame
    assert "Run Print Region" in page.caption.text() and page.go.isVisible() and not page.view.box.isVisible()
    page.go.click()
    ready(tab)
    assert page.view.box.isVisible() and not page.go.isVisible() and tab._state("region")[0] == "current"
