"""Paint, Build Tiles, the outputs and Citations & Info in the editor: fields, order, the list of tiles, the preview, the page (drawn off screen)."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from test_graph import basics
from test_graph_layers import add
from test_graph_tab import app, on_disk, settle, shown, until, window  # noqa: F401  (fixtures)
from test_graph_tiles import tiles_graph
from synthetic import run
from tiler.ui.filaments import SlotField, colours_of


def ready(tab):
    settle(tab)
    until(lambda: not (tab._look or tab.tiles.view._runs or tab.running or tab._check), lambda: f"the tiles: {tab.tiles.note.text()} {tab.log.toPlainText()}")
    settle(tab)


def test_paint_tiles_and_page(window):  # noqa: F811
    folder = window.projects_folder / "map"
    folder.mkdir(parents=True)
    g = tiles_graph(folder, layers=("veg", "trees", "water", "ice"), vert_exag=0)
    add(g, "info", "page", {})
    g.save()
    run("tiler.core.graph", folder, "--to", "page")
    run("tiler.core.graph", folder, "--to", "keys")
    run("tiler.core.graph", folder, "--to", "holes")
    window.open_project(folder)
    tab = window.graph_tab
    settle(tab)

    boxes = [n.mapRectToScene(n.boundingRect()) for n in tab.canvas.nodes.values()]
    assert not any(a.adjusted(8, 8, -8, -8).intersects(b) for k, a in enumerate(boxes) for b in boxes[:k])        # none over another where no place is saved

    # ---- the paint: filament slots with the template's colours, layers with the top one first
    tab.canvas.pick(["paint"])
    settle(tab)
    assert all(isinstance(tab.panel.fields[k], SlotField) for k in ("sea_filament", "land_filament", "unmapped_filament"))
    assert len(colours_of(tab.graph)) >= 7 and tab.panel.fields["land_filament"].currentData() == 4
    assert tab.below.currentWidget() is tab.map and len(tab.map.items[("paint", "paint")]) == 6 and "Can't show" not in tab.map.caption.text()
    ups = [b for b in tab.panel.findChildren(QPushButton) if b.text() == "Up"]
    assert [b.isEnabled() for b in ups] == [False, True, True, True]                      # glaciers are at the top
    ups[3].click()                                                                        # vegetation over forest
    assert on_disk(tab).links("paint")["layers"] == ["trees", "veg", "water", "ice"]
    settle(tab)
    assert shown(tab)["paint"][0] == "outdated"
    tab.undo()
    settle(tab)
    assert on_disk(tab).links("paint")["layers"] == ["veg", "trees", "water", "ice"] and shown(tab)["paint"][0] == "current"

    # ---- the tiles of the output: listed, all ticked, the first one shown; only that one is worked out
    tab.canvas.pick(["out"])
    until(lambda: tab.tiles.items, lambda: f"the list: {tab.tiles.note.text()}")
    ready(tab)
    page = tab.tiles
    assert tab.below.currentWidget() is page and [i.text(0) for i in page.items.values()] == ["1", "2", "3", "4", "Connector keys", "Layout"]
    assert len(page.ticked) == 6 and page.buttons["build"].text() == "Build 4 tiles + keys + layout" and "Suggested" not in page.note.text()
    assert page.view.tile is not None and "Tile 1:" in page.view.text.text() and len(page.view._kept) == 1, page.view.text.text()
    white = page._look()[0]["ice"]
    tab._set("ice", "filament", 1)                                                        # a colour shows without a run
    assert page._look()[0]["ice"] != white and page._look()[1] == page.heights["factor"]
    tab.undo()
    ready(tab)
    assert len(page.view._kept) == 1 and page.view.tile is not None

    page.tick(["tile_02"])
    page.buttons["build"].click()
    until(lambda: tab.running, "the run")
    assert not page.buttons["build"].isEnabled()
    ready(tab)
    assert (folder / "tiles" / "tile_02.3mf").is_file() and len(list((folder / "tiles").iterdir())) == 1, tab.log.toPlainText()
    assert page.items["tile_02"].text(1) == "Up to date" and page.ticked == [] and shown(tab)["out"][0] == shown(tab)["build"][0] == "outdated"
    assert [p.name for p in (folder / "interim" / "build" / "meshes").iterdir()] == ["tile_02.npz"]
    asked = []
    window.ask = lambda *a: asked.append(a)
    page.tick(["tile_02"])
    page.buttons["build"].click()
    assert asked and asked[0][0] == "Up to date: 2." and not tab.running
    page.list.setCurrentItem(page.items["layout"])
    ready(tab)
    assert "Layout: 4 sheets" in page.view.text.text() and page.buttons["folder"].isEnabled() and not page.buttons["open"].isEnabled()
    page.list.setCurrentItem(page.items["bowties"])
    ready(tab)
    assert page.view.text.text().startswith("Connector keys: ")

    # ---- stopping a build leaves no half tile, and the rest as it was
    page.tick(["tile_01", "tile_03", "tile_04"])
    page.buttons["build"].click()
    until(lambda: any(t["state"] == "running" for t in page._tiles.values()), "a tile that is being built")
    tab.stop_clicked()
    ready(tab)
    assert page.items["tile_02"].text(1) == "Up to date" and not [p for p in (folder / "tiles").iterdir() if p.suffix != ".3mf"]
    assert not any(t["state"] == "running" for t in page._tiles.values())

    # ---- Build Tiles: its meshes, no keys or layout, nothing to open
    tab.canvas.pick(["build"])
    until(lambda: tab.tiles.node == "build" and "build" in tab.tiles.known, "the meshes")
    ready(tab)
    assert [i.text(0) for i in page.items.values()] == ["1", "2", "3", "4"] and page.items["tile_02"].text(1) == "Up to date"
    page.list.setCurrentItem(page.items["tile_02"])
    assert not page.buttons["open"].isEnabled() and "Suggested vertical exaggeration" in page.note.text()

    # ---- the page
    tab.canvas.pick(["page"])
    settle(tab)
    assert tab.below.currentWidget() is tab.text and "citations and info" in tab.text.toPlainText() and tab.panel.buttons["result"].isEnabled()
    tab.canvas.pick(["dem"])
    settle(tab)
    assert tab.below.currentWidget() is tab.map and not window.errors


def test_new_nodes_in_the_menu(window):  # noqa: F811
    folder = window.projects_folder / "fresh"
    folder.mkdir(parents=True)
    basics(folder).save()
    window.open_project(folder)
    tab = window.graph_tab
    settle(tab)
    for kind in ("paint", "build_tiles", "bambu_3mf", "info"):
        tab.add(kind, (0, 900))
        settle(tab)
        assert tab.picked == kind and shown(tab)[kind][0] == ("new" if kind == "paint" else "problem"), shown(tab)          # without layers: all bare land
    assert "not connected" in shown(tab)["build_tiles"][1] and "not connected" in shown(tab)["bambu_3mf"][1] and tab.tiles.items == {}
    tab.canvas.pick(["build_tiles"])
    until(lambda: "not connected" in tab.tiles.note.text(), "what is wrong")
    tab.canvas.pick(["info"])
    assert tab.text.toPlainText() == "No result yet" and tab.below.currentWidget().isVisibleTo(tab)
