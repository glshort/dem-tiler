"""The Sources tab: everything in the app's Sources folder, for all projects, with downloads under way seen from the files alone."""
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from test_fetch import DATA, entry, write_list
from tiler.core import archive, fetch
from tiler.ui.main_window import MainWindow


def two_projects(tmp_path, shared):
    """a and b share a folder of tiles; a has a dataset of its own, b one to get by hand; a file and a folder no project lists."""
    projects = tmp_path / "projects"
    write_list(projects / "a", entry("dem/", what="Heights"), entry("dem/1.tif", "https://example.org/1", DATA), entry("dem/2.tif", "https://example.org/2", DATA),
               entry("water.zip", "https://example.org/w", DATA))
    write_list(projects / "b", entry("dem/"), entry("dem/2.tif", "https://example.org/2", DATA), entry("dem/3.tif", "https://example.org/3", DATA),
               entry("ice/", page="https://example.org/ice", login="Some Agency"))
    (projects / "c").mkdir()                                          # no list: not counted
    (shared / "dem").mkdir(parents=True)
    for name in ("1", "2"):
        (shared / "dem" / f"{name}.tif").write_bytes(DATA)
    (shared / "old").mkdir()
    (shared / "old" / "arcticdem.tif").write_bytes(b"x" * 10)
    (shared / "stray.zip").write_bytes(b"y" * 5)
    (shared / "dem" / "readme.txt").write_bytes(b"z" * 3)              # in a listed folder, but not listed itself
    (shared / fetch.LOCKS).mkdir()
    (shared / fetch.LOCKS / "dem" ).mkdir()
    (shared / fetch.LOCKS / "dem" / "3.tif.lock").write_bytes(b"")
    return projects


def test_inventory(tmp_path, shared_sources):
    projects = two_projects(tmp_path, shared_sources)
    entries = {e.path: e for e in archive.inventory(shared_sources, projects)}
    assert list(entries) == ["dem/", "water.zip", "ice/", "old/", "(top of the folder)/"]
    dem = entries["dem/"]
    assert dem.used_by == ["a", "b"] and sorted(dem.files) == ["dem/1.tif", "dem/2.tif", "dem/3.tif"] and dem.info["what"] == "Heights"
    assert archive.status(shared_sources, dem)["text"] == "Needs download, 1 of 3 files" and archive.size_on_disk(shared_sources, dem) == 2 * len(DATA) + 3
    assert dem.unlisted == ["dem/readme.txt"]
    assert archive.status(shared_sources, entries["ice/"])["state"] == "manual" and entries["ice/"].used_by == ["b"]
    assert entries["old/"].unlisted == ["old/arcticdem.tif"] and not entries["old/"].listed and archive.size_on_disk(shared_sources, entries["old/"]) == 10
    assert entries["(top of the folder)/"].unlisted == ["stray.zip"]

    part = shared_sources / "dem" / "3.tif.part"                      # another process downloading it
    part.write_bytes(DATA[:1000])
    s = archive.status(shared_sources, dem)
    assert s["state"] == "running" and s["done"] == 2 * len(DATA) + 1000 and s["total"] == 3 * len(DATA)
    os.utime(part, (time.time() - 60,) * 2)                           # stopped a while ago
    assert archive.status(shared_sources, dem)["state"] == "new" and "stray.zip" not in [p for e in entries.values() for p in e.unlisted if p.endswith(".part")]


def test_tab_with_and_without_a_project(tmp_path, shared_sources):
    app = QApplication.instance() or QApplication([])
    projects = two_projects(tmp_path, shared_sources)
    w = MainWindow(projects, QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    w.error = lambda title, text: pytest.fail(text)
    tab = w.sources_tab
    w.show()
    w.tabs.setCurrentWidget(tab)
    app.processEvents()
    assert list(tab.items) == ["dem/", "water.zip", "ice/", "old/", "(top of the folder)/"] and tab.timer.isActive()
    assert [tab.items["dem/"].text(c) for c in (1, 2, 3)] == ["2.0 MB", "a, b", "Needs download, 1 of 3 files"]
    assert tab.items["old/"].text(3) == "No project lists it" and str(shared_sources) in tab.summary.text()
    tab.list.setCurrentItem(tab.items["ice/"])
    assert "the stage's panel in the Prep tab says how" in tab.details.toPlainText() and "Used by: b" in tab.details.toPlainText()
    tab.list.setCurrentItem(tab.items["old/"])
    assert "old/arcticdem.tif" in tab.details.toPlainText()

    (shared_sources / "dem" / "3.tif.part").write_bytes(DATA[:1000])
    tab.refresh()
    assert tab.items["dem/"].text(3).startswith("Downloading, ")
    w.new_project("d")                                                # the tab stays, last, for all projects
    assert w.tabs.isTabVisible(w.tabs.indexOf(tab)) and w.tabs.indexOf(tab) == w.tabs.count() - 1
    w.deleteLater()
