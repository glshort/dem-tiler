"""The node editor: canvas, side panel, map, saving and undo, and real runs from the window (drawn off screen)."""
import json
import os
import shutil
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import geopandas as gpd
import pytest
from PySide6.QtCore import QEvent, QPointF, QSettings, Qt
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPalette
from PySide6.QtWidgets import QApplication
from shapely.geometry import box

from synthetic import make_project
from test_dem_collect import tile_from
from test_fetch import server  # noqa: F401  (a fixture)
from test_graph import basics, synthetic_graph
from tiler.core import dem_catalog, templates
from tiler.core.dem_catalog import copernicus
from tiler.core.graph import Graph
from tiler.core.nodes.base import REGISTRY
from tiler.ui import canvas as canvas_module
from tiler.ui.canvas import AddMenu, arrange
from tiler.ui.main_window import MainWindow
from tiler.ui.new_project import NewProjectDialog

NONE, SHIFT = Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path):
    w = MainWindow(tmp_path / "Projects", QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    w.errors = []
    w.error = lambda title, text: w.errors.append(text)
    w.ask_unsaved = lambda: pytest.fail("unexpected question")
    w.ask = w.choose = lambda *a: pytest.fail("unexpected question")
    w.resize(1500, 940)
    w.show()
    yield w
    w.graph_tab.stop()
    w.hide()
    w.deleteLater()


def until(done, what, seconds=120):
    end = time.monotonic() + seconds
    while not done():
        QApplication.processEvents()
        if time.monotonic() > end:
            pytest.fail(f"waited {seconds} s for {what() if callable(what) else what}")
        time.sleep(0.01)
    QApplication.processEvents()


def settle(tab):
    until(lambda: not (tab.running or tab._check or tab._todo or tab._soon.isActive() or tab.map.busy), lambda: f"the tab: {shown(tab)}\n{tab.log.toPlainText()}")


def shown(tab):
    return {i: (n.state, n.text) for i, n in tab.canvas.nodes.items()}


def on_disk(tab):
    return Graph.load(tab.graph.folder)


def mouse(canvas, kind, at, button=Qt.MouseButton.LeftButton, modifiers=NONE):
    """at: a place on the canvas."""
    p = QPointF(canvas.mapFromScene(at))
    held = Qt.MouseButton.NoButton if kind == "Release" else button
    event = QMouseEvent(getattr(QEvent.Type, f"MouseButton{kind}" if kind != "Move" else "MouseMove"), p, canvas.viewport().mapToGlobal(p),
                        button if kind != "Move" else Qt.MouseButton.NoButton, held, modifiers)
    QApplication.sendEvent(canvas.viewport(), event)


def drag(canvas, a, b, **kw):
    mouse(canvas, "Press", a, **kw)
    mouse(canvas, "Move", (a + b) / 2, **kw)
    mouse(canvas, "Move", b, **kw)
    mouse(canvas, "Release", b, **kw)


def click(canvas, at, **kw):
    mouse(canvas, "Press", at, **kw)
    mouse(canvas, "Release", at, **kw)


def socket(canvas, node, name, out=False):
    n = canvas.nodes[node]
    return n.mapToScene(n.socket(name, out))


def title(canvas, node):
    return canvas.nodes[node].mapToScene(QPointF(40, 12))


@pytest.fixture
def tab(window):
    """The editor with a small project: a US state's terrain."""
    folder = window.projects_folder / "Map"
    folder.mkdir(parents=True)
    basics(folder, 200).save()
    window.open_project(folder)
    assert not window.errors
    settle(window.graph_tab)
    return window.graph_tab


# ---------------------------------------------------------------- projects
def test_new_project_is_a_graph(window, tmp_path):
    d = NewProjectDialog(window.projects_folder)
    assert not d.ok.isEnabled()
    d.name.setText("Mine")
    assert d.ok.isEnabled()
    window.new_project("Mine", print_mm=500)                                           # empty project: the whole chain, land of your own
    tab = window.graph_tab
    assert [window.tabs.tabText(i) for i in range(window.tabs.count()) if window.tabs.isTabVisible(i)] == ["Graph", "App settings", "Sources"]
    assert window.windowTitle().startswith("Mine") and not window.isWindowModified() and tab.picked == "region"
    settle(tab)
    assert shown(tab)["region"][0] == "problem" and shown(tab)["print"] == ("new", "Not run yet")
    assert on_disk(tab).settings("print")["size_mm"] == 500 and "tiles" in tab.graph.ids
    d._update()
    assert "already" in d.problem.text() and not d.ok.isEnabled()
    window.new_project("Mine")                                                         # never over a project
    assert window.errors.pop() and on_disk(tab).settings("print")["size_mm"] == 500
    window.close_project()
    assert window.list.count() == 1 and tab.graph is None
    window.open_project(window.projects_folder / "Mine")
    assert tab.graph.ids == templates.empty(tmp_path, 500).ids

    window.new_project("Iowa", ["IA"], 1000.0)                                         # a recipe: its graph and its list of sources
    assert not window.errors and window.project.name == "Iowa" and (window.project.folder / "SOURCES.md").exists()
    assert on_disk(tab).settings("region")["places"] == ["US-IA"] and "water" in tab.graph.ids

    bad = window.projects_folder / "Bad"                                              # what can't be read leaves the open one alone
    bad.mkdir()
    (bad / "graph.toml").write_text("format = 9\n")
    window.open_project(bad)
    assert "has format 9" in window.errors.pop() and window.project.name == "Iowa" and tab.graph.ids


# ---------------------------------------------------------------- changing the graph
def test_every_change_is_saved_and_can_be_undone(tab):
    first = tab.graph.text
    tab.canvas.pick(["print"])
    tab.panel.fields["size_mm"].setValue(210)
    tab.panel.fields["size_mm"].setValue(215)                                          # typed on: one step
    field = tab.panel.fields["size_mm"]
    assert on_disk(tab).settings("print")["size_mm"] == 215 and tab.panel.fields["size_mm"] is field       # keeps the cursor
    printer = tab.panel.fields["printer"]
    printer.setCurrentIndex(printer.findText("Other (bed size)"))
    assert tab.panel.form.isRowVisible(tab.panel.fields["bed_w_mm"]) and not tab.panel.form.isRowVisible(tab.panel.fields["template"])
    assert "bed size is not set" in shown(tab)["print"][1]
    tab.undo()
    tab.undo()
    assert on_disk(tab).text == first and tab.panel.fields["size_mm"].value() == 200 and not tab.buttons["undo"].isEnabled()
    tab.redo()
    assert on_disk(tab).settings("print")["size_mm"] == 215 and tab.buttons["redo"].isEnabled()
    tab.panel.name.setText("Big print")
    assert tab.canvas.nodes["print"].label == "Big print" and not tab.buttons["redo"].isEnabled()


def test_the_places_field(tab):
    places = tab.panel.fields["places"]
    places.search.setText("iow")
    seen = [i for i in places.items() if not i.isHidden()]
    assert [i.text() for i in seen] == ["Iowa"]
    seen[0].setCheckState(Qt.CheckState.Checked)
    assert on_disk(tab).settings("region")["places"] == ["US-IA"] and places.picked.text() == "Iowa"
    template = tab.panel.fields["template"]
    template.setCurrentIndex(template.findText("Own land source"))
    form = tab.panel.form
    assert not form.isRowVisible(places) and form.isRowVisible(tab.panel.fields["source"])
    tab.panel.fields["crs"].edit.setText("3338")
    assert on_disk(tab).settings("region")["crs"] == "EPSG:3338" and "Alaska" in tab.panel.fields["crs"].note.text()
    tab.panel.fields["box"].edit.setText("-95.5, 41, -90, 43.5")
    tab.panel.fields["box"].edit.setText("-95.5, 41, x")                               # can't be read: the last list stays
    assert on_disk(tab).settings("region")["box"] == [-95.5, 41, -90, 43.5] and not tab.panel.fields["box"].note.isHidden()


def test_noodles(tab):
    c = tab.canvas
    drag(c, socket(c, "print", "print", True), socket(c, "land_mask", "outline"))
    assert c.bubble.text() == "Can't connect: print gives print, outline is needed" and not c.bubble.isHidden()
    assert on_disk(tab).links("land_mask") == {"outline": ["region"]} and not tab.buttons["undo"].isEnabled()

    empty = socket(c, "land_mask", "outline") + QPointF(-60, 160)
    drag(c, socket(c, "land_mask", "outline"), empty)                                  # pulled off
    assert on_disk(tab).links("land_mask") == {} and shown(tab)["land_mask"] == ("problem", "Input outline is not connected")
    drag(c, socket(c, "land_mask", "outline"), socket(c, "region", "outline", True))   # from the input, too
    assert on_disk(tab).links("land_mask") == {"outline": ["region"]}
    noodle = next(n for n in c.noodles if n.node_id == "land_mask")
    click(c, next(p for k in range(20, 80) if not c.node_at(p := noodle.path.pointAtPercent(k / 100))
                  and all(n is noodle or n.far(p) > 30 for n in c.noodles)))
    assert noodle.picked
    c.keyPressEvent(key(Qt.Key.Key_Delete))
    assert on_disk(tab).links("land_mask") == {}

    drag(c, socket(c, "dem", "data"), socket(c, "dem", "extents"))                        # onto another type: nothing happens to it
    assert "mask is needed" in c.bubble.text() and on_disk(tab).links("dem") == {"data": ["heights_data"], "extents": ["land_mask"]}
    drag(c, socket(c, "dem", "heights", True), socket(c, "dem", "heights", True) + QPointF(60, 120))
    assert [c.adding.list.item(k).text().strip() for k in range(c.adding.list.count())] == ["Tiles", "Build Tiles"]
    c.adding.close()


def test_noodles_of_other_nodes_are_faint(tab):
    c = tab.canvas

    def strong():
        return {(n.link, n.node_id) for n in c.noodles if n.opacity() == 1.0}
    everything = {(n.link, n.node_id) for n in c.noodles}
    c.pick(["print"])
    assert strong() == {("print", "border")} < everything and all(n.opacity() > 0.1 for n in c.noodles)
    c.pick(["print", "dem"])
    assert strong() == {("print", "border"), ("heights_data", "dem"), ("land_mask", "dem")}
    c.pick([])
    assert strong() == everything
    c.pick([], c.noodles[0])                                                            # a noodle alone: no node is picked
    assert strong() == everything


def key(k, modifiers=NONE):
    return QKeyEvent(QEvent.Type.KeyPress, k, modifiers)


def test_adding_and_removing(tab):
    c = tab.canvas
    c.fit()
    at = QPointF(100, 330)
    assert not c.node_at(at)
    drag(c, socket(c, "region", "outline", True), at)                                  # into the empty: what fits, connected
    assert [c.adding.list.item(k).text().strip() for k in range(c.adding.list.count())] == ["Map", "Outer Border", "Frame Picker", "Mapped Land Mask"]
    c.adding.search.setText("land")
    c.adding.search.returnPressed.emit()
    assert on_disk(tab).links("land_mask_2") == {"outline": ["region"]} and c.picked == ["land_mask_2"] and tab.panel.id == "land_mask_2"
    assert on_disk(tab).position("land_mask_2")[0] == pytest.approx(at.x(), abs=14)

    c.event(key(Qt.Key.Key_Tab))
    assert {t for t, _ in c.adding.types} == set(REGISTRY)
    c.adding.close()
    tab.add("border", (0, 400))
    assert "only one Outer Border node" in c.bubble.text() and "border_2" not in tab.graph.ids

    c.pick(["border", "land_mask_2"])
    c.keyPressEvent(key(Qt.Key.Key_Delete))
    assert "border" not in on_disk(tab).ids and "There is no Outer Border node" in tab._state("dem")[1]
    tab.undo()
    assert {"border", "land_mask_2"} <= set(on_disk(tab).ids) and on_disk(tab).links("border").keys() == {"outline", "print"}


def test_moving_puts_nothing_out_of_date(tab):
    c = tab.canvas
    tab.snap.click()
    at = lambda: on_disk(tab).position("print")
    before = at()
    near = lambda x, y: pytest.approx((before[0] + x, before[1] + y), abs=2.5)          # whole pixels of a zoomed canvas
    drag(c, title(c, "print"), title(c, "print") + QPointF(50, 30))
    once = at()
    assert once == near(50, 30) and not tab._stale and not tab._soon.isActive()
    assert tab.panel.id == "print"
    click(c, title(c, "dem"), modifiers=SHIFT)
    assert c.picked == ["print", "dem"] and tab.panel is None
    drag(c, title(c, "dem"), title(c, "dem") + QPointF(0, 40))                         # both
    assert at() == near(50, 70)
    tab.undo()
    assert at() == once
    view = c.mapToScene(0, 0)
    drag(c, QPointF(20, 420), QPointF(80, 440))                                        # the canvas itself
    assert (c.mapToScene(0, 0) - view).manhattanLength() > 40 and c.picked == ["print", "dem"]
    click(c, QPointF(20, 420))
    assert c.picked == []


def test_groups_in_the_editor(tab):
    c, first = tab.canvas, tab.graph.text
    c.pick(["heights_data", "dem"])
    c.keyPressEvent(key(Qt.Key.Key_G, Qt.KeyboardModifier.ControlModifier))
    g = on_disk(tab)
    assert g.groups == ["group"] and g.members("group") == ["heights_data", "dem"] and not g.is_open("group")
    assert "group" in c.nodes and "dem" not in c.nodes and c.picked == ["group"] and tab.panel.id == "group"
    assert not tab._stale and not tab._soon.isActive()                                     # nothing out of date by it
    box = c.nodes["group"]
    assert [s.name for s in box.inputs] == ["extents"] and [s.name for s in box.outputs] == ["Elevation Model"]
    into = [n for n in c.noodles if n.ends[2] == "group"]                                 # one noodle for the two links from the land mask
    assert len(into) == 1 and sorted(r[1] for r in into[0].real) == ["dem", "heights_data"]
    assert shown(tab)["group"] == ("waiting", "2 of 2 not up to date")
    assert [tab.panel.list.item(k).data(Qt.ItemDataRole.UserRole) for k in range(tab.panel.list.count())] == ["heights_data", "dem"]

    c.mouseDoubleClickEvent(QMouseEvent(QEvent.Type.MouseButtonDblClick, QPointF(c.mapFromScene(title(c, "group"))), QPointF(),
                                        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, NONE))
    assert on_disk(tab).is_open("group") and "dem" in c.nodes and "group" in c.frames and "group" not in c.nodes
    before = on_disk(tab).position("dem")
    head = c.frames["group"].head().center() + QPointF(40, 0)                             # its head moves its nodes
    drag(c, head, head + QPointF(48, 24))
    after = on_disk(tab).position("dem")
    assert (after[0] - before[0], after[1] - before[1]) == pytest.approx((48, 24), abs=3) and not tab._stale
    click(c, head + QPointF(48, 24))
    assert c.picked == ["group"] and tab.panel.buttons["open"].text() == "Collapse"
    tab.panel.buttons["open"].click()
    assert not on_disk(tab).is_open("group") and "group" in c.nodes
    tab.panel.name.setText("Terrain")
    assert c.nodes["group"].label.endswith("Terrain")
    tab.panel.list.itemClicked.emit(tab.panel.list.item(1))                               # a node of it: the group opens
    assert c.picked == ["dem"] and on_disk(tab).is_open("group") and tab.panel.id == "dem"
    tab.leave_group(["dem"])
    assert on_disk(tab).members("group") == ["heights_data"]
    tab.ungroup("group")
    assert on_disk(tab).groups == [] and not tab._stale
    while tab._undo:
        tab.undo()
    assert on_disk(tab).text == first


def test_templates_of_ones_own(tab, window):
    c, shelf = tab.canvas, window.projects_folder.parent / "Templates"
    tab.group(["heights_data", "dem"])
    window.ask_template = lambda kind, name: (name, "heights") if kind == "group" else ("Mine", "a map")
    tab.save_group("group")
    assert (shelf / "Group" / "graph.toml").is_file()
    window.ask = lambda *a: False                                                      # a name that is taken: not replaced
    tab.save_group("group")
    window.ask = lambda *a: pytest.fail("unexpected question")
    c.ask_add_here()
    items = [c.adding.list.item(k).text().strip() for k in range(c.adding.list.count())]
    assert items[-2:] == ["My Groups", "Group"]
    c.adding.search.setText("Group")
    c.adding.search.returnPressed.emit()
    g = on_disk(tab)
    assert g.groups == ["group", "group_2"] and g.members("group_2") == ["heights_data_2", "dem_2"] and c.picked == ["group_2"]
    assert g.links("dem_2") == {"data": ["heights_data_2"]}
    tab.undo()
    assert on_disk(tab).groups == ["group"]

    window.template_action.trigger()                                                   # File > Save as template...
    d = NewProjectDialog(window.projects_folder)
    d.pick_template("Mine")
    assert d.template.about == "a map" and d.size.value() == 200 and d.name.text() == "Mine" and d.ok.isEnabled()
    window.new_project("Copy", print_mm=250, template=d.template)
    assert not window.errors and window.project.name == "Copy" and tab.graph.ids == g.ids[:6]
    assert on_disk(tab).settings("print")["size_mm"] == 250 and on_disk(tab).groups == ["group"]
    d.confirm, d.trash = (lambda text: True), (lambda path: shutil.rmtree(path) or True)
    d.delete_template()
    assert not (shelf / "Mine").exists() and d.kind.currentIndex() == 0 and not d.kind.model().item(3).isEnabled()


def test_moving_onto_the_grid(tab):
    """The box in the bar, on at first; Ctrl while dragging is the opposite. A click with Ctrl still picks one more, or lets it go."""
    assert all(v % 24 == 0 for i in tab.graph.ids for v in on_disk(tab).position(i))            # as a new project has them
    assert tab.snap.isChecked() and tab.canvas.snap
    tab.snap.click()
    assert not tab.canvas.snap and tab.window_.settings.value("snap_to_grid", True, type=bool) is False
    c, ctrl = tab.canvas, Qt.KeyboardModifier.ControlModifier

    def on_dots(*ids):
        return [all(v % 24 == 0 for v in on_disk(tab).position(i)) for i in ids]
    drag(c, title(c, "print"), title(c, "print") + QPointF(53, 31))
    assert on_dots("print") == [False]
    c.pick(["region"])
    drag(c, title(c, "print"), title(c, "print") + QPointF(50, 30), modifiers=ctrl)              # not picked: it alone moves
    assert c.picked == ["print"] and on_dots("print") == [True] and on_disk(tab).position("region") == (0, 0)
    click(c, title(c, "dem"), modifiers=ctrl)
    assert c.picked == ["print", "dem"]
    drag(c, title(c, "dem"), title(c, "dem") + QPointF(70, 45), modifiers=ctrl)                  # picked: stays so, and all of them move
    assert c.picked == ["print", "dem"] and on_dots("print", "dem") == [True, True]
    click(c, title(c, "dem"), modifiers=ctrl)
    assert c.picked == ["print"]

    at = title(c, "land_mask")                                                                  # an ordinary drag, Ctrl pressed on the way
    mouse(c, "Press", at)
    mouse(c, "Move", at + QPointF(37, 53))
    node = c.nodes["land_mask"]
    assert node.pos().x() % 24 and c.picked == ["land_mask"]
    QApplication.sendEvent(c, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Control, ctrl))
    assert not node.pos().x() % 24 and not node.pos().y() % 24
    mouse(c, "Move", at + QPointF(80, 90), modifiers=ctrl)
    mouse(c, "Release", at + QPointF(80, 90), modifiers=ctrl)
    assert on_dots("land_mask") == [True] and c.picked == ["land_mask"]

    tab.snap.click()
    drag(c, title(c, "print"), title(c, "print") + QPointF(53, 31), modifiers=ctrl)
    assert on_dots("print") == [False]
    drag(c, title(c, "print"), title(c, "print") + QPointF(53, 31))
    assert on_dots("print") == [True]


def test_an_unknown_node_and_a_muted_one(window, tmp_path):
    folder = window.projects_folder / "Odd"
    folder.mkdir(parents=True)
    g = basics(folder)
    del g.doc["view"]                                                                  # no places: laid out from left to right
    g.save()
    (folder / "graph.toml").write_text(g.text + '\n[nodes.magic]\ntype = "from_the_future"\ninputs = { land = ["land_mask"] }\nstrength = 3\n')
    places = arrange(Graph.load(folder))
    assert places["region"][0] < places["border"][0] < places["land_mask"][0] < places["heights_data"][0] < places["dem"][0]
    window.open_project(folder)
    tab = window.graph_tab
    settle(tab)
    assert shown(tab)["magic"][0] == "problem" and tab.canvas.nodes["magic"].label == "from_the_future"
    click(tab.canvas, title(tab.canvas, "magic"))
    assert tab.panel.id == "magic" and not tab.panel.fields
    drag(tab.canvas, title(tab.canvas, "dem"), title(tab.canvas, "dem") + QPointF(40, 40))
    assert all(on_disk(tab).position(i) for i in tab.graph.ids) and on_disk(tab).raw("magic")["strength"] == 3
    path = folder / "graph.toml"                                                       # only by hand: the editor has no button for it
    path.write_text(path.read_text().replace('type = "land_mask"', 'type = "land_mask"\nmuted = true'))
    tab.look_again()
    assert shown(tab)["land_mask"] == ("off", "Muted") and "Mapped Land Mask is muted" in shown(tab)["dem"][1]


def test_changed_in_a_text_editor(tab):
    path = tab.graph.folder / "graph.toml"
    path.write_text(tab.graph.text.replace("size_mm = 200", "size_mm = 222"))
    tab.look_again()
    assert tab.graph.settings("print")["size_mm"] == 222 and "read again" in tab.log.toPlainText()
    tab.undo()
    assert on_disk(tab).settings("print")["size_mm"] == 200
    path.write_text("format = ")
    tab.look_again()
    assert "can't be read" in tab.log.toPlainText() and tab.graph.ids


def test_light_and_dark(tab):
    c, before = tab.canvas, QApplication.palette()
    assert c.colours is canvas_module.theme(c)
    c.pick(["dem"])
    try:
        QApplication.setPalette(QPalette(QColor("#303236") if c.colours is canvas_module.LIGHT else QColor("#eeeeee")))
        QApplication.processEvents()
        assert c.colours is canvas_module.theme(c) and c.nodes["dem"].colours is c.colours and c.picked == ["dem"] and shown(tab)["print"][0] == "new"
    finally:
        QApplication.setPalette(before)


def test_the_add_menu_follows_the_registry(app):
    m = AddMenu(None)
    rows = [m.list.item(k).text() for k in range(m.list.count())]
    assert [r for r in rows if not r.startswith(" ")] == ["Map", "Data Sources", "Layers", "Filters", "Terrain", "Tiles", "Outputs"] and {cls.label for cls in REGISTRY.values()} == {r.strip() for r in rows if r.startswith(" ")}
    m.search.setText("nothing like this")
    assert m.list.count() == 0
    m.close()
    assert set(canvas_module.COLOURS) >= {s.type for cls in REGISTRY.values() for s in (*cls.inputs, *cls.outputs)}


def test_sizes_from_the_nozzle(tab):
    """A size that isn't set says what it is, for the nozzle of the Print node; typed in it is a number, back at the lowest it isn't set again."""
    tab.add("forest", (900, 0))
    field = tab.panel.fields["close_gaps_mm"]
    assert field.text().startswith("auto (") and "from the nozzle" in field.toolTip() and "0 = none" in field.toolTip()
    words = field.text()
    field.setValue(0.5)
    assert on_disk(tab).settings("forest")["close_gaps_mm"] == 0.5
    field.setValue(field.minimum())
    assert "close_gaps_mm" not in on_disk(tab).raw("forest") and field.text() == words
    tab.change(lambda g: g.set("print", "nozzle_mm", 0.8))
    assert tab.panel.fields["close_gaps_mm"].text() not in ("", words)


def test_a_file_in_place_of_a_node(tab):
    """Pulled out of an input: a File node that gives just that; another kind afterwards has another result."""
    c = tab.canvas
    tab.add("connectors", (900, 0))
    tab.add("file", (600, 200), ("connectors", "grid", False))
    assert on_disk(tab).settings("file")["kind"] == "grid" and on_disk(tab).links("connectors") == {"grid": ["file"]}
    assert [o.name for o in c.nodes["file"].outputs] == ["grid"] and tab.panel.results == ["grid.gpkg"]
    kind = tab.panel.fields["kind"]
    kind.setCurrentIndex(kind.findText("Mask"))
    until(lambda: tab.panel.results == ["mask.gpkg"], "the panel")
    assert [o.name for o in c.nodes["file"].outputs] == ["mask"] and "grid is needed" in shown(tab)["connectors"][1]


# ---------------------------------------------------------------- runs
def test_run_status_and_previews(window, tmp_path):
    folder = window.projects_folder / "Made up"
    make_project(folder)
    for name in ("project.toml", "prep.toml"):
        (folder / name).unlink()
    synthetic_graph(folder, margin_mm=4.0)
    window.open_project(folder)
    tab = window.graph_tab
    settle(tab)
    assert shown(tab)["border"] == ("waiting", "Waiting for Print Region") and "no result yet" in tab.map.caption.text()
    tab.canvas.pick(["border"])
    tab.run_picked()
    until(lambda: tab.running, "the run")
    assert not tab.buttons["all"].isEnabled() and tab.buttons["stop"].isEnabled()
    settle(tab)
    assert {i for i, (state, _) in shown(tab).items() if state == "current"} == {"region", "print", "border"}, tab.log.toPlainText()
    assert "Outer Border: Map: scale 1 :" in tab.log.toPlainText() and tab.map.items

    tab.run()
    settle(tab)
    assert {s for s, _ in shown(tab).values()} == {"current"}, tab.log.toPlainText()
    for i in tab.graph.ids:                                                            # every node has something to see
        tab.canvas.pick([i])
        settle(tab)
        assert tab.map.items and all(tab.map.items.values()), i
        assert "Can't show" not in tab.map.caption.text()
        assert i != "print" or "prime tower, 60 × 60 mm\n" in tab.map.caption.text()
        picture = tab.map.view.grab().toImage()
        colours = {picture.pixelColor(x, y).name() for x in range(0, picture.width(), 9) for y in range(60, picture.height(), 9)}
        assert colours - {QColor("#ffffff").name()}, i
    tab.canvas.pick([])
    assert not tab.map.items and "Select a node" in tab.map.caption.text()
    tab.run()
    settle(tab)
    assert "All up to date." in tab.log.toPlainText()

    tab.canvas.pick(["print"])                                                         # what follows goes out of date by itself
    tab.panel.fields["size_mm"].setValue(90)
    settle(tab)
    assert shown(tab)["print"][0] == "outdated" and shown(tab)["border"] == ("outdated", "Out of date")
    tab.undo()
    settle(tab)
    assert {s for s, _ in shown(tab).values()} == {"current"}

    line = folder / "interim" / "border" / "outer_border.gpkg"                         # edited by hand: only replaced when asked
    old = gpd.read_file(line)
    x0, y0, x1, y1 = old.total_bounds
    gpd.GeoDataFrame(geometry=[box(x0 - 500, y0, x1, y1)], crs=old.crs).to_file(line, layer="outer_border", driver="GPKG")
    tab.look_again()
    settle(tab)
    assert "edited by hand" in shown(tab)["border"][1]
    asked = []
    window.ask = lambda *a: asked.append(a) or False
    tab.canvas.pick(["border"])
    assert tab.panel.buttons["run"].text() == "Rerun"
    tab.run_picked()
    settle(tab)
    assert asked[0][0] == "Outer Border: hand-edited." and gpd.read_file(line).total_bounds[0] == pytest.approx(x0 - 500)
    window.ask = lambda *a: True
    tab.run_picked()
    settle(tab)
    assert gpd.read_file(line).total_bounds[0] == pytest.approx(x0) and shown(tab)["border"] == ("current", "Up to date")


def test_errors_stopping_and_changing_during_a_run(window):
    folder = window.projects_folder / "Made up"
    make_project(folder)
    synthetic_graph(folder, margin_mm=4.0)
    window.open_project(folder)
    tab = window.graph_tab
    settle(tab)
    window.may_leave_asked = []
    tab.run()
    until(lambda: "border" in tab._doing, "the border")
    tab.canvas.pick(["dem"])
    tab.remove(["dem"])                                                                # the run goes on with the graph it started with
    until(lambda: tab.status["border"]["state"] == "current", "the border's end")
    window.ask = lambda *a: False
    assert not window.may_leave() and tab.running
    tab.stop_clicked()
    settle(tab)
    assert not tab.running and shown(tab)["border"][0] == "current" and "Stopped." in tab.log.toPlainText() and "dem" not in shown(tab)
    tab.undo()

    tab.canvas.pick(["print"])
    tab.panel.fields["size_mm"].setValue(7)                                            # less than twice the margin
    tab.run()
    settle(tab)
    assert shown(tab)["border"][1].startswith("Error: the print size must be more than twice"), tab.log.toPlainText()
    assert shown(tab)["land"][0] in ("waiting", "outdated", "new")
    tab.undo()
    settle(tab)
    assert not tab.trouble and shown(tab)["border"][0] == "outdated"                   # its print is another one now
    tab.canvas.pick(["border"])
    tab.run_picked()
    settle(tab)
    assert shown(tab)["border"] == ("current", "Up to date")


def test_a_change_puts_all_behind_it_out_of_date_at_once(window):
    """Without waiting for the check, which takes a process of its own; also during a run, when there is none."""
    folder = window.projects_folder / "Made up"
    make_project(folder)
    synthetic_graph(folder, margin_mm=4.0)
    window.open_project(folder)
    tab = window.graph_tab
    settle(tab)
    tab.run("dem")
    settle(tab)
    g = tab.graph
    done = {"dem"} | g.before("dem")
    behind = {i for i in done if i == "border" or "border" in g.before(i)}
    assert all(shown(tab)[i] == ("current", "Up to date") for i in done) and {"border", "dem"} <= behind and done - behind
    answer = {"event": "status", "nodes": [dict(s) for s in tab.status.values()]}

    def right():
        return all(shown(tab)[i][0] == ("outdated" if i in behind else "current") for i in done)
    tab._set("border", "margin_mm", 5.0)                            # no events are processed before the next line
    assert right() and shown(tab)["dem"] == ("outdated", "Out of date"), shown(tab)
    tab._got_status(answer)                                         # of a check that began before the change
    tab._show_states()
    assert right()
    settle(tab)
    assert right()                                                  # and the check says the same
    tab.undo()
    settle(tab)
    tab._set("border", "margin_mm", 5.0)
    tab.undo()
    assert all(shown(tab)[i][0] == "current" for i in done)         # as it was: at once, too
    settle(tab)

    tab.run("region")                                               # up to date: once more
    until(lambda: tab.running, "the run")
    tab._set("border", "margin_mm", 5.0)
    assert all(shown(tab)[i][0] == "outdated" for i in behind)
    seen = []
    tab.ran.connect(lambda: seen.append({i: shown(tab)[i][0] for i in behind}))
    until(lambda: seen, "the end of the run")
    assert set(seen[0].values()) == {"outdated"}
    settle(tab)
    assert right()


def test_one_node_stopped_and_progress(window):
    folder = window.projects_folder / "Made up"
    make_project(folder)
    synthetic_graph(folder, margin_mm=4.0)
    window.open_project(folder)
    tab = window.graph_tab
    settle(tab)
    tab.canvas.pick(["border"])
    assert not tab.panel.buttons["stop"].isEnabled()
    assert tab.side.width() / tab.width() == pytest.approx(0.22, abs=0.02) and tab.side.mapTo(tab, tab.side.rect().topRight()).x() < tab.canvas.x() + tab.width() / 4
    tab.run()
    until(lambda: "border" in tab._doing, "the border")
    for done in (30, 60):                                                              # shown everywhere, without picking it again
        tab._heard({"event": "progress", "node": "border", "label": "Downloading", "done": done, "total": 100})
        words = f"Running: Downloading, {done}%"
        assert words in tab.map.caption.text() and tab.panel.state.text() == words and shown(tab)["border"] == ("running", words)
    for text, words in (("", "Running"), ("Drawing the outline", "Running: Drawing the outline")):       # the download is over: no longer what it says
        tab._heard({"event": "step", "node": "border", "text": text})
        assert tab.panel.state.text() == words and shown(tab)["border"] == ("running", words)
    assert tab.panel.buttons["stop"].isEnabled()
    tab.panel.buttons["stop"].click()
    settle(tab)
    assert shown(tab)["border"] == ("new", "Not run yet") and shown(tab)["region"][0] == "current", tab.log.toPlainText()
    assert "Outer Border: Stopped." in tab.log.toPlainText() and "Error" not in tab.log.toPlainText() and not tab.panel.buttons["stop"].isEnabled()
    tab.run()
    settle(tab)
    assert {s for s, _ in shown(tab).values()} == {"current"}, tab.log.toPlainText()


def test_find_only(window, tmp_path, server, monkeypatch):  # noqa: F811
    monkeypatch.setenv(dem_catalog.STAND_IN, server.url)
    folder = window.projects_folder / "Map"
    make_project(folder)
    name = copernicus.SOURCES[1].tile_name(50, -154)
    server.files[f"/copernicus-dem-30m.s3.amazonaws.com/{name}/{name}.tif"] = tile_from(folder, 50, -154)
    synthetic_graph(folder, margin_mm=4.0).set("heights", "files", [])
    g = Graph.load(folder)
    g.set("heights", "files", [])
    g.save()
    window.open_project(folder)
    tab = window.graph_tab
    settle(tab)
    tab.canvas.pick(["heights"])
    tab.panel.run.emit(True)
    settle(tab)
    file = tmp_path / "sources" / "elevation" / "copernicus_glo30" / f"{name}.tif"
    assert shown(tab)["heights"] == ("outdated", "Found, 1 file to download"), tab.log.toPlainText()
    assert not file.exists() and "1 to download" in tab.map.caption.text() and tab.map.items["heights", "tiles"]
    assert json.loads((folder / "interim" / "heights" / "plan.json").read_text())["tiles"][0]["around"] == [-154, 50, -153, 51]
    tab.run_picked()
    settle(tab)
    assert file.is_file() and shown(tab)["heights"] == ("current", "Up to date") and "all here" in tab.map.caption.text()


def test_previews_of_layers_and_tiles(window):
    folder = window.projects_folder / "Made up"
    make_project(folder, variant="veg")
    g = synthetic_graph(folder, margin_mm=4.0)
    g.remove("dem")
    g.remove("heights")
    g.set("print", "size_mm", 500.0)
    g.add("cover_data", "cover", files=["land_cover.tif"])
    g.add("forest", classes=[1])
    g.add("glaciers", source="glaciers.gpkg")
    for a, b, name in (("land", "cover", "extents"), ("cover", "forest", "data"), ("land", "forest", "extents"), ("land", "glaciers", "extents")):
        g.connect(a, b, name)
    g.add("tile_grid", "grid", lines="rectangular")
    g.add("connectors", "keys")
    g.add("mounting_holes", "holes")
    g.add("layout_border", "sheet")
    g.connect("grid", "keys", "grid")
    g.connect("grid", "holes", "grid")
    g.save()
    window.open_project(folder)
    tab = window.graph_tab
    settle(tab)
    tab.run()
    settle(tab)
    assert {s for s, _ in shown(tab).values()} == {"current"}, tab.log.toPlainText()
    words = {}
    for i in ("cover", "forest", "glaciers", "grid", "keys", "holes", "sheet"):
        tab.canvas.pick([i])
        settle(tab)
        words[i] = tab.map.caption.text()
        assert tab.map.items and all(tab.map.items.values()) and "Can't show" not in words[i], (i, words[i])
    tiles = gpd.read_file(folder / "interim" / "grid" / "tile_grid.gpkg")
    assert f"{len(tiles)} tiles, all fit the plate" in words["grid"] and words["keys"].split(": ")[1].isdigit() and words["holes"].split(": ")[1].isdigit()
    tab.canvas.pick(["holes"])
    settle(tab)
    assert set(tab.map.items) == {("holes", "lines"), ("holes", "holes")}

    tab.canvas.pick(["grid"])                                                          # moved by hand: which one is too big, and why
    settle(tab)
    path = folder / "interim" / "grid" / "tile_grid.gpkg"
    gpd.GeoDataFrame({"tile_id": [7]}, geometry=[box(*tiles.total_bounds)], crs=tiles.crs).to_file(path, layer="tile_grid", driver="GPKG")
    os.utime(path, (time.time() + 5, time.time() + 5))
    tab.look_again()
    settle(tab)
    assert "Tile 7 doesn't fit: " in tab.map.caption.text() and "edited by hand" in shown(tab)["grid"][1].lower()


def test_stopping_a_run_puts_out_the_glow(tab):
    i = next(iter(tab.canvas.nodes))
    tab._heard({"event": "node", "node": i, "state": "running"})
    until(lambda: tab.canvas.nodes[i].glow == 1.0, "the glow")
    tab.stop_clicked()
    until(lambda: tab.canvas.nodes[i].glow == 0.0, "the glow to go")
    assert not tab.canvas._lit


def test_classes_are_written_into_the_layers(tab):
    """What the data's provider gives is in the field and the file; cleared = nothing counts, until Defaults."""
    def act(g):
        g.add("cover_data", "cover")
        g.add("forest", "trees")
        g.connect("land_mask", "cover", "extents")
        g.connect("land_mask", "trees", "extents")
        g.connect("cover", "trees", "data")
    tab.change(act)
    tab.canvas.pick(["trees"])
    assert tab.panel.fields["classes"].edit.text() == "" and "classes" not in on_disk(tab).raw("trees")
    plan = {"provider": "x", "roles": {"forest": [41, 42], "all_veg": [52], "crops": [82]}, "sources": [{"name": "x", "label": "X", "folder": "land_cover/x/"}],
            "tiles": [], "warnings": []}
    (tab.graph.interim / "cover").mkdir(parents=True)
    (tab.graph.interim / "cover" / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    steps = len(tab._undo)
    tab.check()
    settle(tab)
    assert tab.panel.fields["classes"].edit.text() == "41, 42" and on_disk(tab).settings("trees")["classes"] == [41, 42] and len(tab._undo) == steps
    tab.panel.fields["classes"].edit.setText("")
    settle(tab)
    assert on_disk(tab).raw("trees")["classes"] == [] and tab.panel.fields["classes"].edit.text() == ""
    tab.panel.fields["classes"].defaults.click()
    settle(tab)
    assert on_disk(tab).settings("trees")["classes"] == [41, 42] and tab.panel.fields["classes"].edit.text() == "41, 42"
