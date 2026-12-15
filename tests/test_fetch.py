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

from synthetic import ROOT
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


def run(root, datasets):
    events = []
    f = fetch.Fetch(root, datasets, lambda text: None, lambda **e: events.append(e))
    return f.run(), events


def states(root, datasets):
    return {ds.path: fetch.status(root, ds)["state"] for ds in datasets}


# ---------------------------------------------------------------- the list
@pytest.mark.parametrize("name", ["Alaska", "Iowa"])
def test_lists_of_the_projects(tmp_path, name):
    """Every dataset can be downloaded, or comes with instructions."""
    datasets = fetch.read(ROOT / "projects" / name / "sources")
    for ds in datasets:
        assert fetch.to_load(tmp_path, ds) or fetch.instructions(tmp_path, ds), ds.path
    by_hand = {ds.path for ds in datasets if fetch.instructions(tmp_path, ds)}
    assert by_hand == ({"Alaska_excluding_small_islands/", "canada/lpr_000b21a_e.zip", "glaciers/"} if name == "Alaska" else set())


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
    write_list(tmp_path / "sources", entry("dem/", page="https://example.org"), entry("dem/1.tif"), entry("dem/2.tif"), entry("s/a.shp"), entry("s/a.dbf"),
               entry("z.zip"))
    s = tmp_path / "sources"
    (s / "dem").mkdir()
    (s / "dem" / "1.tif").write_bytes(b"x")
    assert fetch.not_there(s / "dem") == ["dem/2.tif"] and fetch.not_there(s / "dem" / "1.tif") == []
    assert fetch.not_there(s / "s" / "a.shp") == ["s/a.shp", "s/a.dbf"] and fetch.not_there(s / "z.zip" / "in.shp") == ["z.zip"]
    assert fetch.not_there(tmp_path / "elsewhere.tif") == []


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
    assert "already" in fetch.status(tmp_path, datasets[0])["text"]
    assert run(tmp_path, datasets)[0] == {} and server.asked == [("/a", "bytes=1000-")]

    (tmp_path / "a.zip").unlink()
    (tmp_path / "a.zip.part").write_bytes(b"of an older version")      # the sha256 tells: all of it again
    assert run(tmp_path, datasets)[0] == {} and (tmp_path / "a.zip").read_bytes() == DATA


def test_a_newer_version_is_not_glued_to_an_older_one(tmp_path, server):
    """Without a sha256, the server's version mark decides."""
    server.files, server.how = {"/a": DATA}, {"/a": "cut"}
    datasets = write_list(tmp_path, entry("a.zip", f"{server.url}/a"))
    f = fetch.Fetch(tmp_path, datasets)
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


def test_command_line(tmp_path, server):
    server.files = {"/a": DATA}
    write_list(tmp_path / "sources", entry("a.zip", f"{server.url}/a", DATA), entry("ice/", page="https://example.org/ice", login="Some Agency"))

    def command(*args):
        return subprocess.run([sys.executable, "-m", "tiler.core.fetch", str(tmp_path), *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert "a.zip: to download (1,000 KB)" in command("--status").stdout and server.asked == []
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
    write_list(tab.root, entry("ice/", page="https://example.org/ice", login="Some Agency"), entry("dem/", what="Heights"), entry("dem/1.tif", f"{u}/1", DATA),
               entry("dem/2.tif", f"{u}/2", DATA), entry("b.zip", f"{u}/b", DATA[::-1]), entry("x.zip", f"{u}/x", DATA))
    tab.refresh()
    assert tab.note.isHidden() and [i.text(3) for i in tab.items.values()] == ["to get by hand", "2 of 2 files to download", "to download", "to download"]
    assert "https://example.org/ice" in tab.details.toHtml() and "Some Agency" in tab.details.toPlainText() and not tab.one_button.isEnabled()
    arrived = []
    tab.arrived.connect(lambda: arrived.append(1))

    tab.download()
    assert tab.running and not tab.all_button.isEnabled() and tab.stop_button.isEnabled()
    tab.wait(lambda: 0 < tab.bars["b.zip"].value() < 1000 and tab.total.value() > 0 and "dem/" not in tab._loading)
    assert not tab.bars["b.zip"].isHidden() and tab.bars["ice/"].isHidden() and not tab.total.isHidden()
    assert tab.items["b.zip"].text(3).startswith("downloading, ") and tab.total_text.text().startswith("All: ")
    assert tab.items["dem/"].text(3) == "there"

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
    (tab.root / "ice").mkdir()
    (tab.root / "ice" / "a.shp").write_bytes(b"x")
    tab.refresh()
    assert {i.text(3) for i in tab.items.values()} == {"there"} and not tab.all_button.isEnabled()


def test_leaving_stops_the_download(tab, server):
    server.files, server.how = {"/b": DATA}, {"/b": "slow"}
    write_list(tab.root, entry("b.zip", f"{server.url}/b", DATA))
    tab.download()
    asked = []
    tab.window_.ask = lambda *a: asked.append(a) or len(asked) > 1
    tab.window_.close_project()
    assert tab.running and tab.window_.project
    tab.window_.close_project()
    assert not tab.running and tab.window_.project is None
