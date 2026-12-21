"""The Sources tab: everything in the app's Sources folder, for all projects, with downloads under way seen from the files alone."""
import os
import shutil
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from test_fetch import DATA, entry, write_list
from tiler.core import archive, fetch, sources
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
    assert archive.status(shared_sources, dem)["text"] == "Pending, 1/3 remaining" and archive.size_on_disk(shared_sources, dem) == 2 * len(DATA) + 3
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


def test_file_states_and_speed(tmp_path, shared_sources):
    projects = two_projects(tmp_path, shared_sources)
    dem = {e.path: e for e in archive.inventory(shared_sources, projects)}["dem/"]
    assert dem.file_users == {"dem/1.tif": ["a"], "dem/2.tif": ["a", "b"], "dem/3.tif": ["b"]}
    assert archive.parts(shared_sources, dem) == ["dem/1.tif", "dem/2.tif", "dem/3.tif", "dem/readme.txt"]
    (shared_sources / "dem" / "3.tif.part").write_bytes(DATA[:1000])
    s = archive.file_status(shared_sources, dem, "dem/3.tif")
    assert s["state"] == "running" and s["done"] == 1000 and s["total"] == len(DATA)
    assert archive.progress_text(s, 2048) == f"Downloading, 1000 bytes of {fetch.size_text(len(DATA))} (0%), 2.0 KB/s"
    assert archive.file_status(shared_sources, dem, "dem/1.tif")["state"] == "current"

    rates = archive.Rates()
    assert rates.rate("x", 0, now=100) is None                        # one look says nothing yet
    assert rates.rate("x", 1000, now=102) == 500
    assert rates.rate("x", 5000, now=120) == 4000 / 18 and len(rates.seen["x"]) == 2      # older looks drop out
    assert rates.rate("x", 10, now=121) is None                       # started again
    rates.forget([])
    assert not rates.seen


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
    assert [tab.items["dem/"].text(c) for c in (1, 2, 3)] == ["2.0 MB", "a, b", "Pending, 1/3 remaining"]
    assert tab.items["old/"].text(3) == "No project lists it" and str(shared_sources) in tab.summary.text()
    tab.list.setCurrentItem(tab.items["ice/"])
    assert "the stage's panel in the Prep tab says how" in tab.details.toPlainText() and "Used by: b" in tab.details.toPlainText()
    tab.list.setCurrentItem(tab.items["old/"])
    assert "old/arcticdem.tif" in tab.details.toPlainText()

    dem = tab.items["dem/"]                                           # a folder opens up into its files, closed at first
    assert not dem.isExpanded() and [dem.child(i).text(0) for i in range(dem.childCount())] == ["1.tif", "2.tif", "3.tif", "readme.txt"]
    assert tab.items["water.zip"].childCount() == 0 and tab.items["old/"].child(0).text(0) == "arcticdem.tif"
    dem.setExpanded(True)
    rows = tab.rows["dem/"]
    assert [rows["dem/1.tif"].text(c) for c in (2, 3)] == ["a", "Ready"] and rows["dem/2.tif"].text(2) == ""      # 2.tif: both, like the dataset
    assert rows["dem/3.tif"].text(3) == "Pending" and rows["dem/readme.txt"].text(3) == "No project lists it"
    tab.list.setCurrentItem(rows["dem/3.tif"])
    assert "dem/3.tif: Pending" in tab.details.toPlainText() and "https://example.org/3" in tab.details.toPlainText()
    assert "Not there yet: 1/3 files remaining." in tab.details.toPlainText()

    part = shared_sources / "dem" / "3.tif.part"
    part.write_bytes(DATA[:1000])
    tab.refresh()
    assert dem.text(3).startswith("Downloading, ") and rows["dem/3.tif"].text(3).startswith("Downloading, 1000 bytes of ")
    assert tab.current_file == "dem/3.tif" and dem.isExpanded()           # still where it was
    (shared_sources / "dem" / "4.tif").write_bytes(b"w")              # a new file: the rows are made again, open stays open
    tab.refresh()
    assert tab.items["dem/"].isExpanded() and "dem/4.tif" in tab.rows["dem/"] and tab.current_file == "dem/3.tif"
    w.new_project("d")                                                # the tab stays, last, for all projects
    assert w.tabs.isTabVisible(w.tabs.indexOf(tab)) and w.tabs.indexOf(tab) == w.tabs.count() - 1
    w.deleteLater()


def test_check_sha256(tmp_path, shared_sources):
    projects = two_projects(tmp_path, shared_sources)
    entries = archive.inventory(shared_sources, projects)
    dem = {e.path: e for e in entries}["dem/"]
    todo = archive.to_check(shared_sources, entries)
    assert [f.path for f in todo] == ["dem/1.tif", "dem/2.tif"]               # there and with a sha256 listed
    (shared_sources / "dem" / "2.tif").write_bytes(DATA[::-1])                # same size, other bytes: only a check finds it
    assert archive.status(shared_sources, dem)["state"] == "new"
    seen = []
    assert archive.check(shared_sources, todo, lambda d, t: seen.append((d, t))) == {"dem/1.tif": True, "dem/2.tif": False}
    assert seen[-1] == (2 * len(DATA), 2 * len(DATA)) and archive.to_check(shared_sources, entries) == []
    assert archive.file_status(shared_sources, dem, "dem/1.tif")["text"] == "Ready, verified"
    assert archive.file_status(shared_sources, dem, "dem/2.tif")["state"] == "problem"
    (shared_sources / "dem" / "3.tif").write_bytes(DATA)
    s = archive.status(shared_sources, dem)
    assert s["state"] == "problem" and s["text"]== "Error: sha256 mismatch, 1 of 3 files"
    (shared_sources / "dem" / "2.tif").write_bytes(DATA)                      # downloaded again: no longer checked
    assert archive.file_status(shared_sources, dem, "dem/2.tif")["text"] == "Ready"
    assert [f.path for f in archive.to_check(shared_sources, entries)] == ["dem/2.tif", "dem/3.tif"]
    assert archive.check(shared_sources, archive.to_check(shared_sources, entries), stop=lambda: True) == {}
    assert "dem" not in [e.path.split("/")[0] for e in archive.inventory(shared_sources, projects) if e.path.startswith(".")]
    assert archive.CHECKED not in [p for e in archive.inventory(shared_sources, projects) for p in e.unlisted]


def test_removal(tmp_path, shared_sources):
    projects = two_projects(tmp_path, shared_sources)
    (shared_sources / "water.zip").write_bytes(DATA)
    copy = shared_sources / sources.UNPACKED / "water.zip"                    # its shared unpacked copy goes with it
    copy.mkdir(parents=True)
    (copy / "w.gpkg").write_bytes(b"g")
    (copy.parent / "water.zip.json").write_text("{}")
    entries = {e.path: e for e in archive.inventory(shared_sources, projects)}
    assert sources.UNPACKED not in str([p for e in entries.values() for p in e.unlisted])
    assert set(archive.removal(shared_sources, entries["water.zip"])) == {shared_sources / "water.zip", copy, copy.parent / "water.zip.json"}
    assert archive.removal(shared_sources, entries["old/"]) == [shared_sources / "old"]              # a folder all of whose files go
    assert archive.removal(shared_sources, entries["dem/"]) == [shared_sources / "dem"]
    (shared_sources / "dem" / "3.tif.part").write_bytes(b"p")
    assert archive.removal(shared_sources, entries["dem/"], "dem/3.tif") == [shared_sources / "dem" / "3.tif.part"]
    unused = [p for e in archive.unused(entries.values()) for p in archive.removal(shared_sources, e, unused_only=True)]
    assert sorted(unused) == sorted([shared_sources / "dem" / "readme.txt", shared_sources / "old", shared_sources / "stray.zip"])
    assert archive.removal_size(unused) == 3 + 10 + 5
    (shared_sources / "dem" / "1.cpg").write_bytes(b"UTF-8")                  # goes with 1.tif: never unused
    entries = {e.path: e for e in archive.inventory(shared_sources, projects)}
    assert archive.goes_with(entries["dem/"], "dem/1.cpg") == "dem/1.tif" and archive.goes_with(entries["dem/"], "dem/readme.txt") is None
    assert archive.removal(shared_sources, entries["dem/"], unused_only=True) == [shared_sources / "dem" / "readme.txt"]
    assert archive.file_status(shared_sources, entries["dem/"], "dem/1.cpg")["text"] == "Sidecar of 1.tif"
    assert archive.removal(shared_sources, entries["dem/"], "dem/1.tif") == [shared_sources / "dem" / "1.cpg", shared_sources / "dem" / "1.tif"]


def test_shared_unpacking(tmp_path, shared_sources):
    """A packed file in the shared folder is unpacked once, into its .unpacked folder, for every project; one elsewhere into the project's."""
    import zipfile
    z = shared_sources / "water" / "w.zip"
    z.parent.mkdir(parents=True)
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("w.gpkg", b"g")
    a = sources.local(z, tmp_path / "a" / "unpacked", shared=shared_sources)
    b = sources.local(z, tmp_path / "b" / "unpacked", shared=shared_sources)
    assert a == b == str(shared_sources / sources.UNPACKED / "water" / "w.zip" / "w.gpkg") and not (tmp_path / "a").exists()
    own = tmp_path / "own.zip"
    own.write_bytes(z.read_bytes())
    assert sources.local(own, tmp_path / "a" / "unpacked", shared=shared_sources) == str(tmp_path / "a" / "unpacked" / "own.zip" / "w.gpkg")


def test_check_and_remove_in_the_tab(tmp_path, shared_sources):
    app = QApplication.instance() or QApplication([])
    projects = two_projects(tmp_path, shared_sources)
    w = MainWindow(projects, QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    errors, asked, trashed = [], [], []
    w.error = lambda title, text: errors.append(title)
    w.ask = lambda text, question, yes: asked.append((text, question)) or True
    tab = w.sources_tab

    def trash(p):
        trashed.append(p)
        shutil.rmtree(p) if p.is_dir() else p.unlink()
        return True
    tab.trash = trash
    w.show()
    w.tabs.setCurrentWidget(tab)
    app.processEvents()
    (shared_sources / "dem" / "2.tif").write_bytes(DATA[::-1])
    tab.check(all_=True)
    tab.checker[0].wait(10_000)
    for _ in range(50):
        app.processEvents()
        if tab.checker is None:
            break
        time.sleep(0.05)
    assert tab.checker is None and errors == ["sha256 mismatch: 1 file"]
    assert tab.items["dem/"].text(3)== "Error: sha256 mismatch, 1 of 3 files"
    assert "18 bytes in files no project lists" in tab.summary.text() and tab.unused_button.isEnabled()

    tab.list.setCurrentItem(tab.items["dem/"])
    tab.items["dem/"].setExpanded(True)
    tab.list.setCurrentItem(tab.rows["dem/"]["dem/2.tif"])
    tab.remove()
    assert trashed == [shared_sources / "dem" / "2.tif"] and "a, b still use it" in asked[-1][1]
    assert tab.rows["dem/"]["dem/2.tif"].text(3) == "Pending"
    graph = projects / "nodes" / "graph.toml"                         # a node project with a node this version doesn't know: what it uses can't be told
    graph.parent.mkdir()
    graph.write_text('format = 1\n[nodes.new]\ntype = "from_the_future"\n')
    tab.remove_unused()                                               # before the button noticed
    assert len(trashed) == 1 and errors[-1] == "Can't remove unused files"
    tab.refresh()
    assert not tab.unused_button.isEnabled() and "nodes" in tab.unused_button.toolTip()
    graph.write_text("format = 1\n")                                   # one that can be read is a project like any other
    tab.refresh()
    assert tab.unused_button.isEnabled()
    tab.remove_unused()
    assert set(trashed[1:]) == {shared_sources / "dem" / "readme.txt", shared_sources / "old", shared_sources / "stray.zip"}
    assert not tab.unused_button.isEnabled() and list(tab.items) == ["dem/", "water.zip", "ice/"]
    w.close()
    w.deleteLater()