"""Downloading source data from the list in SOURCES.md, from a small server on this computer that can also misbehave."""
import hashlib
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")               # before Qt starts

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from synthetic import EXAMPLES, ROOT
from tiler.core import fetch
from tiler.ui.main_window import MainWindow

DATA = bytes(range(256)) * 4000                                      # 1 MB


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(fetch, "PAUSE_S", 0.01)


@pytest.fixture
def server():
    """.files: {path: bytes}; .how: {path: what goes wrong}; .asked: [(path, Range)]"""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            s, path = self.server, self.path
            s.asked.append((path, self.headers.get("Range")))
            how, body = s.how.get(path), s.files.get(path)
            if isinstance(how, int) or body is None:
                self.send_error(how or 404)
                return
            tag = f'"{hashlib.md5(body).hexdigest()}"'
            start = 0
            if (m := re.match(r"bytes=(\d+)-", self.headers.get("Range", ""))) and self.headers.get("If-Range", tag) == tag:
                start = int(m[1])
            self.send_response(206 if start else 200)
            if start:
                self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
            self.send_header("ETag", tag)
            self.send_header("Content-Type", "text/html" if how == "page" else "application/octet-stream")
            if how != "no length":
                self.send_header("Content-Length", str(len(body) - start))
            self.end_headers()
            body = body[start:]
            if how == "cut":                                         # drops the line halfway, but only the first time
                del s.how[path]
                body = body[:len(body) // 2]
            if how == "slow":
                for i in range(0, len(body), 20_000):
                    try:
                        self.wfile.write(body[i:i + 20_000])
                    except OSError:
                        return
                    time.sleep(0.1)
                return
            self.wfile.write(body)

    s = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    s.files, s.how, s.asked = {}, {}, []
    s.url = f"http://127.0.0.1:{s.server_port}"
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def entry(path, url=None, data=None, **more):
    lines = [f"## {path}"] + ([f"- url: {url}"] if url else [])
    if data is not None:
        lines += [f"- size: {len(data)}", f"- sha256: {hashlib.sha256(data).hexdigest()}"]
    return "\n".join([*lines, *(f"- {k.replace('_', ' ')}: {v}" for k, v in more.items())]) + "\n\n"


def write_list(root, *entries):
    root.mkdir(parents=True, exist_ok=True)
    (root / "SOURCES.md").write_text("# Sources\n\n- `url`: explained here\n\n" + "".join(entries), encoding="utf-8")
    return fetch.read(root)


def run(root, datasets, project=None):
    """project: the folder with the list, if that isn't `root`."""
    events = []
    f = fetch.Fetch(project or root, root, datasets, lambda text: None, lambda **e: events.append(e))
    return f.run(), events


def states(root, datasets):
    return {ds.path: fetch.status(root, ds)["state"] for ds in datasets}


# ---------------------------------------------------------------- the list
@pytest.mark.parametrize("name", ["Alaska", "Iowa"])
def test_lists_of_the_projects(tmp_path, name):
    """Every dataset can be downloaded, or comes with instructions."""
    datasets = fetch.read(EXAMPLES / name)
    for ds in datasets:
        assert fetch.to_load(tmp_path, ds) or fetch.instructions(tmp_path, ds), ds.path
    by_hand = {ds.path for ds in datasets if fetch.instructions(tmp_path, ds)}
    assert by_hand == ({"outlines/alaska_coast/", "outlines/canada_provinces/lpr_000b21a_e.zip", "ice/alaska_glaciers_2020/"} if name == "Alaska" else set())


@pytest.mark.parametrize("text", ["## ../x.zip", "## /x.zip", "## C:/x.zip", "## a\\..\\..\\x", "## a/../../x", "## a\n## a", "## a\n- url: file:///etc/passwd",
                                  "## a\n- size: 12 MB"])
def test_bad_lists(text):
    with pytest.raises(fetch.Problem):
        fetch.parse(text)


def test_instructions(tmp_path):
    datasets = write_list(
        tmp_path, entry("ice/", page="https://example.org/ice (the 2020 file)", login="Some Agency", what="Glaciers", note="all needed"),
        entry("ice/a.shp"), entry("ice/a.dbf"), entry("coast/", page="https://example.org/coast"),
        entry("x.zip", "https://example.org/x.zip", manual="browsers only"))
    assert states(tmp_path, datasets) == {"ice/": "manual", "coast/": "manual", "x.zip": "manual"}
    why, steps = fetch.instructions(tmp_path, datasets[0])
    assert "account" in why and "Some Agency" in why
    text = "\n".join(steps)
    for part in ("https://example.org/ice and look for: the 2020 file", "a.shp", "a.dbf", str(tmp_path / "ice"), "all needed"):
        assert part in text
    why, steps = fetch.instructions(tmp_path, datasets[2])
    assert why == "browsers only" and any("https://example.org/x.zip" in s for s in steps)

    (tmp_path / "ice").mkdir()
    (tmp_path / "ice" / "a.shp").write_bytes(b"x")
    assert "a.shp" not in "".join(fetch.instructions(tmp_path, datasets[0])[1])          # only what is still missing
    (tmp_path / "ice" / "a.dbf").write_bytes(b"x")
    (tmp_path / "coast").mkdir()
    (tmp_path / "coast" / "any.shp").write_bytes(b"x")
    (tmp_path / "x.zip").write_bytes(b"x")
    assert set(states(tmp_path, datasets).values()) == {"current"} and not any(fetch.instructions(tmp_path, ds) for ds in datasets)


def test_stages_know_what_is_missing(tmp_path):
    p, s = tmp_path / "p", tmp_path / "sources"
    write_list(p, entry("dem/", page="https://example.org"), entry("dem/1.tif"), entry("dem/2.tif"), entry("s/a.shp"), entry("s/a.dbf"), entry("z.zip"),
               entry("ice/", page="https://example.org"))
    (s / "dem").mkdir(parents=True)
    (s / "dem" / "1.tif").write_bytes(b"x")
    assert fetch.not_there(p, s / "dem") == ["dem/2.tif"] and fetch.not_there(p, s / "dem" / "1.tif") == []
    assert fetch.not_there(p, s / "s" / "a.shp") == ["s/a.shp", "s/a.dbf"] and fetch.not_there(p, s / "z.zip" / "in.shp") == ["z.zip"]
    assert fetch.not_there(p, tmp_path / "elsewhere.tif") == []

    # of a folder in the shared one, only what the project lists is its own
    assert fetch.only_listed(p, s / "dem") == {s / "dem" / "1.tif", s / "dem" / "2.tif"} and fetch.only_listed(tmp_path, s / "dem") is None
    assert fetch.only_listed(p, s / "ice") is None and fetch.only_listed(p, s / "other") is None and fetch.only_listed(p, tmp_path / "dem") is None


# ---------------------------------------------------------------- download
def test_download(tmp_path, server):
    server.files = {"/1": DATA, "/2": DATA[:5000], "/b": DATA[::-1], "/c": b"made anew"}
    server.how = {"/c": "no length"}
    u = server.url
    datasets = write_list(tmp_path, entry("dem/", what="DEM"), entry("dem/1.tif", f"{u}/1", DATA), entry("dem/2.tif", f"{u}/2", DATA[:5000]),
                          entry("b.zip", f"{u}/b", DATA[::-1]), entry("c.tif", f"{u}/c", b"as it was once", varies="made on request"),
                          entry("d.zip", manual="browsers only"))
    errors, events = run(tmp_path, datasets)
    assert errors == {}
    assert states(tmp_path, datasets) == {"dem/": "current", "b.zip": "current", "c.tif": "current", "d.zip": "manual"}
    assert (tmp_path / "dem" / "1.tif").read_bytes() == DATA and (tmp_path / "c.tif").read_bytes() == b"made anew"
    assert not list(tmp_path.rglob("*.part*"))
    last = [e for e in events if e["event"] == "progress"][-1]
    assert last["done"] == last["total"] == 2 * len(DATA) + 5009 and last["datasets"]["dem/"]["done"] == last["datasets"]["dem/"]["total"] == len(DATA) + 5000
    assert {e["dataset"] for e in events if e["event"] == "fetched"} == {"dem/", "b.zip", "c.tif"}
    assert {e["file"] for e in events if e["event"] == "file" and not e["error"]} == {"dem/1.tif", "dem/2.tif", "b.zip", "c.tif"}
    server.asked.clear()
    assert run(tmp_path, datasets)[0] == {} and server.asked == []    # nothing left to do


def test_goes_on_after_a_break(tmp_path, server):
    server.files, server.how = {"/a": DATA}, {"/a": "cut"}
    datasets = write_list(tmp_path, entry("a.zip", f"{server.url}/a", DATA))
    assert run(tmp_path, datasets)[0] == {} and (tmp_path / "a.zip").read_bytes() == DATA
    assert server.asked == [("/a", None), ("/a", f"bytes={len(DATA) // 2}-")]


def test_goes_on_in_the_next_run(tmp_path, server):
    server.files = {"/a": DATA}
    datasets = write_list(tmp_path, entry("a.zip", f"{server.url}/a", DATA))
    (tmp_path / "a.zip.part").write_bytes(DATA[:1000])
    assert fetch.status(tmp_path, datasets[0])["text"] == "Needs download, 1000 bytes already downloaded"
    assert run(tmp_path, datasets)[0] == {} and server.asked == [("/a", "bytes=1000-")]

    (tmp_path / "a.zip").unlink()
    (tmp_path / "a.zip.part").write_bytes(b"of an older version")      # the sha256 tells: all of it again
    assert run(tmp_path, datasets)[0] == {} and (tmp_path / "a.zip").read_bytes() == DATA


def test_a_newer_version_is_not_glued_to_an_older_one(tmp_path, server):
    """Without a sha256, the server's version mark decides."""
    server.files, server.how = {"/a": DATA}, {"/a": "cut"}
    datasets = write_list(tmp_path, entry("a.zip", f"{server.url}/a"))
    f = fetch.Fetch(tmp_path, tmp_path, datasets)
    with pytest.raises(ConnectionError):
        f._connect(datasets[0].files[0], tmp_path / "a.zip.part", tmp_path / "a.zip.part.from")
    server.files = {"/a": DATA[::-1]}
    assert run(tmp_path, datasets)[0] == {} and (tmp_path / "a.zip").read_bytes() == DATA[::-1]


@pytest.mark.parametrize("how, says", [(403, "by hand"), (404, "404"), (500, "5 times"), ("page", "instead of the file"), ("other size", "bytes"),
                                       ("other bytes", "sha256")])
def test_failures(tmp_path, server, how, says):
    """No wrong file is put in place, the other datasets still come, and there are instructions."""
    server.files = {"/a": {"other size": DATA + b"x", "other bytes": DATA[::-1]}.get(how, DATA), "/b": DATA}
    server.how = {"/a": how}
    datasets = write_list(tmp_path, entry("a.zip", f"{server.url}/a", DATA, page="https://example.org"), entry("b.zip", f"{server.url}/b", DATA))
    errors, _ = run(tmp_path, datasets)
    assert list(errors) == ["a.zip"] and says in errors["a.zip"]
    assert states(tmp_path, datasets) == {"a.zip": "new", "b.zip": "current"}
    assert any("https://example.org" in s for s in fetch.instructions(tmp_path, datasets[0], failed=True)[1])


def test_files_that_are_there_are_left_alone(tmp_path, server):
    datasets = write_list(tmp_path, entry("a.zip", f"{server.url}/a", DATA))
    (tmp_path / "a.zip").write_bytes(b"mine")
    assert states(tmp_path, datasets) == {"a.zip": "problem"}
    assert run(tmp_path, datasets)[0] == {} and server.asked == [] and (tmp_path / "a.zip").read_bytes() == b"mine"


def test_no_room(tmp_path, server):
    datasets = write_list(tmp_path, f"## a.zip\n- url: {server.url}/a\n- size: {10**17}\n")
    with pytest.raises(fetch.Problem, match="room"):
        run(tmp_path, datasets)


# ---------------------------------------------------------------- several at once
def in_background(project):
    return subprocess.Popen([sys.executable, "-m", "tiler.core.fetch", str(project)], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8")


def wait_for(condition):
    end = time.monotonic() + 60
    while not condition():
        assert time.monotonic() < end
        time.sleep(0.02)


def test_two_projects_need_the_same_file(tmp_path, server):
    """It comes once, the second one gets on with its other files meanwhile, shows how far it is, and checks and writes it down for itself."""
    server.files, server.how = {"/a": DATA, "/b": DATA[:7000]}, {"/a": "slow"}
    root, one, two = tmp_path / "sources", tmp_path / "one", tmp_path / "two"
    write_list(one, entry("x/a.zip", f"{server.url}/a", DATA))
    datasets = write_list(two, entry("x/a.zip", f"{server.url}/a"), entry("b.zip", f"{server.url}/b", DATA[:7000]))        # no size or sha256 known
    first = in_background(one)
    wait_for(lambda: (fetch.part_of(root, datasets[0].files[0])).exists())
    errors, events = run(root, datasets, two)
    assert first.communicate(timeout=60) and first.returncode == 0 and errors == {}
    assert [p for p, _ in server.asked] == ["/a", "/b"] and (root / "x" / "a.zip").read_bytes() == DATA
    assert [e["dataset"] for e in events if e["event"] == "fetched"] == ["b.zip", "x/a.zip"]
    shown = [e["datasets"]["x/a.zip"] for e in events if e["event"] == "progress"]
    assert any(p["waiting"] and 0 < p["done"] < len(DATA) for p in shown) and not shown[-1]["waiting"] and shown[-1]["done"] == len(DATA)
    written = fetch.read(two)[0].files[0]
    assert written.size == len(DATA) and written.sha256 == hashlib.sha256(DATA).hexdigest()


def test_taking_over_from_a_stopped_download(tmp_path, server):
    """Killed, it leaves no lock behind; the one that waited goes on where it stopped."""
    server.files, server.how = {"/a": DATA}, {"/a": "slow"}
    root, one, two = tmp_path / "sources", tmp_path / "one", tmp_path / "two"
    datasets = [write_list(p, entry("a.zip", f"{server.url}/a", DATA)) for p in (one, two)][1]
    first, second = in_background(one), None
    try:
        wait_for(lambda: (root / "a.zip.part").exists() and (root / "a.zip.part").stat().st_size > 100_000)
        done = []
        second = threading.Thread(target=lambda: done.append(run(root, datasets, two)[0]))
        second.start()
        time.sleep(0.5)
        assert [p for p, _ in server.asked] == ["/a"]
        del server.how["/a"]
    finally:
        first.kill()
        first.communicate()
    second.join(60)
    assert done == [{}] and (root / "a.zip").read_bytes() == DATA
    assert len(server.asked) == 2 and server.asked[1][1].startswith("bytes=")


def test_another_version_from_another_project(tmp_path, server):
    """The two lists don't agree on what the file is: the second project says so and leaves it alone."""
    server.files, server.how = {"/a": DATA}, {"/a": "slow"}
    root, one, two = tmp_path / "sources", tmp_path / "one", tmp_path / "two"
    write_list(one, entry("a.zip", f"{server.url}/a", DATA))
    datasets = write_list(two, entry("a.zip", f"{server.url}/a", DATA[::-1]))
    first = in_background(one)
    wait_for((root / "a.zip.part").exists)
    errors, _ = run(root, datasets, two)
    first.communicate(timeout=60)
    assert "not the one on this project's list" in errors["a.zip"] and (root / "a.zip").read_bytes() == DATA


def test_command_line(tmp_path, server):
    server.files = {"/a": DATA}
    write_list(tmp_path, entry("a.zip", f"{server.url}/a", DATA), entry("ice/", page="https://example.org/ice", login="Some Agency"))

    def command(*args):
        return subprocess.run([sys.executable, "-m", "tiler.core.fetch", str(tmp_path), *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert "a.zip: Needs download (1,000 KB)" in command("--status").stdout and server.asked == []
    done = command()
    assert done.returncode == 0 and "a.zip: done" in done.stdout and "1. Open https://example.org/ice" in done.stdout, done.stdout + done.stderr
    assert "not in SOURCES.md" in command("--only", "b").stderr


# ---------------------------------------------------------------- app
@pytest.fixture
def tab(tmp_path, server):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(tmp_path / "projects", QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    window.error = lambda title, text: pytest.fail(text)
    window.ask = window.choose = lambda *a: pytest.fail("unexpected question")
    window.new_project("isle")
    tab = window.sources_tab
    assert not tab.note.isHidden() and not tab.all_button.isEnabled()                  # no list yet

    def wait(condition):
        end = time.time() + 60
        while not condition():
            assert time.time() < end, tab.log.toPlainText()
            app.processEvents()
            time.sleep(0.01)
    tab.wait = wait
    window.show()
    window.tabs.setCurrentWidget(tab)
    yield tab
    tab.stop()
    window.prep_tab.stop()
    window.deleteLater()


def test_tab(tab, server):
    server.files, server.how = {"/1": DATA, "/2": DATA, "/b": DATA[::-1]}, {"/b": "slow", "/x": 403}
    u = server.url
    write_list(tab.project.folder, entry("ice/", page="https://example.org/ice", login="Some Agency"), entry("dem/", what="Heights"), entry("dem/1.tif", f"{u}/1", DATA),
               entry("dem/2.tif", f"{u}/2", DATA), entry("b.zip", f"{u}/b", DATA[::-1]), entry("x.zip", f"{u}/x", DATA))
    tab.refresh()
    assert tab.note.isHidden() and [i.text(3) for i in tab.items.values()] == ["Manual download", "Needs download, 2 of 2 files", "Needs download", "Needs download"]
    assert "https://example.org/ice" in tab.details.toHtml() and "Some Agency" in tab.details.toPlainText() and not tab.one_button.isEnabled()
    arrived = []
    tab.arrived.connect(lambda: arrived.append(1))

    tab.download()
    assert tab.running and not tab.all_button.isEnabled() and tab.stop_button.isEnabled()
    tab.wait(lambda: 0 < tab.bars["b.zip"].value() < 1000 and tab.total.value() > 0 and "dem/" not in tab._loading)
    assert not tab.bars["b.zip"].isHidden() and tab.bars["ice/"].isHidden() and not tab.total.isHidden()
    assert tab.items["b.zip"].text(3).startswith("Downloading, ") and tab.total_text.text().startswith("All: ")
    assert tab.items["dem/"].text(3) == "Ready"
    tab.wait(lambda: tab.items["b.zip"].text(3).endswith("/s") and "/s" in tab.total_text.text())          # how fast

    tab.stop_clicked()                                                # halfway
    assert not tab.running and "already" in tab.items["b.zip"].text(3) and (tab.root / "b.zip.part").is_file()
    del server.how["/b"]
    server.asked.clear()
    tab.download()
    tab.wait(lambda: not tab.running)
    assert next(r for p, r in server.asked if p == "/b").startswith("bytes=")          # went on from there
    assert (tab.root / "b.zip").read_bytes() == DATA[::-1] and len(arrived) == 2
    assert "403" in tab.items["x.zip"].text(3) and "by hand" in tab.log.toPlainText()

    tab.list.setCurrentItem(tab.items["x.zip"])
    assert "The download failed" in tab.details.toPlainText() and "get it by hand" in tab.details.toPlainText()
    (tab.root / "x.zip").write_bytes(DATA)                            # got it in the browser
    (tab.root / "ice").mkdir(parents=True)
    (tab.root / "ice" / "a.shp").write_bytes(b"x")
    tab.refresh()
    assert {i.text(3) for i in tab.items.values()} == {"Ready"} and not tab.all_button.isEnabled()


def test_files_of_a_dataset(tab, server):
    """A dataset of tiles opens up: each file has its own bar and status, next to the dataset's."""
    server.files, server.how = {f"/{n}": DATA for n in "1234"}, {"/2": "slow", "/3": 403, "/4": "slow"}
    u = server.url
    write_list(tab.project.folder, entry("dem/"), *(entry(f"dem/{n}.tif", f"{u}/{n}", DATA) for n in "1234"), entry("one/"), entry("one/a.tif", f"{u}/1", DATA),
               entry("b.zip", f"{u}/1", DATA))
    tab.refresh()
    rows, dem = tab.files["dem/"], tab.items["dem/"]
    assert list(tab.files) == ["dem/"] and [tab.items[p].childCount() for p in ("dem/", "one/", "b.zip")] == [4, 0, 0] and not dem.isExpanded()
    assert [(r.text(0), r.text(1), r.text(3)) for r in rows.values()] == [(f"{n}.tif", "1,000 KB", "Needs download") for n in "1234"]
    dem.setExpanded(True)
    tab.list.setCurrentItem(rows["dem/2.tif"])
    assert tab.current == "dem/" and tab.one_button.isEnabled()         # a file stands for its dataset

    tab.window_.app_tab.downloads.setValue(1)
    tab.download("dem/")
    assert {r.text(3) for r in rows.values()} == {"Queued"}
    tab.wait(lambda: "dem/2.tif" in tab.file_bars and 0 < tab.file_bars["dem/2.tif"].value() < 1000 and rows["dem/2.tif"].text(3).endswith("/s"))
    assert rows["dem/1.tif"].text(3) == "Ready" and rows["dem/4.tif"].text(3) == "Queued" and list(tab.file_bars) == ["dem/2.tif"]
    assert rows["dem/2.tif"].text(3).startswith("Downloading, ") and tab.list.itemWidget(rows["dem/2.tif"], 2).isVisible()
    assert not tab.bars["dem/"].isHidden() and "of 3.9 MB" in dem.text(3)                 # the whole dataset's, as ever
    tab.wait(lambda: "dem/4.tif" in tab.file_bars)
    assert "403" in rows["dem/3.tif"].text(3) and rows["dem/2.tif"].text(3) == "Ready"

    tab.stop_clicked()
    assert not tab.file_bars and rows["dem/4.tif"].text(3).startswith("Needs download") and tab.list.itemWidget(rows["dem/4.tif"], 2) is None
    server.how = {}
    tab.download("dem/")
    assert rows["dem/3.tif"].text(3) == "Queued"
    tab.wait(lambda: not tab.running)
    assert {r.text(3) for r in rows.values()} == {"Ready"} and not tab.file_bars and dem.isExpanded()

    write_list(tab.project.folder, entry("dem/"), *(entry(f"dem/{n}.tif", f"{u}/{n}", DATA) for n in "12345"))      # the list itself changes
    tab.refresh()
    assert list(tab.files["dem/"])[-1] == "dem/5.tif" and tab.items["dem/"].isExpanded()


def test_another_download_while_one_is_running(tab, server):
    """A second dataset can be started meanwhile; the total is that of both. The number of files at a time is remembered."""
    server.files, server.how = {"/a": DATA, "/b": DATA, "/c": DATA}, {"/a": "slow", "/b": "slow"}
    write_list(tab.project.folder, *(entry(f"{n}.zip", f"{server.url}/{n}", DATA) for n in "abc"))
    tab.refresh()
    tab.window_.app_tab.downloads.setValue(1)
    assert int(tab.window_.settings.value("downloads_at_once")) == 1
    for name in ("a.zip", "b.zip"):
        tab.list.setCurrentItem(tab.items[name])
        assert tab.one_button.isEnabled()
        tab.one_button.click()
        assert not tab.one_button.isEnabled() and tab.all_button.isEnabled()
    tab.wait(lambda: all(tab.bars[n].value() > 0 for n in ("a.zip", "b.zip")) and "of 2.0 MB" in tab.total_text.text())
    tab.download()                                                    # the rest: only c
    assert len(tab._runs) == 3 and tab._loading == {"a.zip", "b.zip", "c.zip"} and not tab.all_button.isEnabled()
    tab.wait(lambda: not tab.running)
    assert {i.text(3) for i in tab.items.values()} == {"Ready"} and sorted(p for p, _ in server.asked) == ["/a", "/b", "/c"]
    assert all(f.size == len(DATA) for ds in fetch.read(tab.project.folder) for f in ds.files) and tab.total.isHidden()


def test_leaving_stops_the_download(tab, server):
    server.files, server.how = {"/b": DATA}, {"/b": "slow"}
    write_list(tab.project.folder, entry("b.zip", f"{server.url}/b", DATA))
    tab.download()
    asked = []
    tab.window_.ask = lambda *a: asked.append(a) or len(asked) > 1
    tab.window_.close_project()
    assert tab.running and tab.window_.project
    tab.window_.close_project()
    assert not tab.running and tab.window_.project is None
