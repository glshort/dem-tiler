"""Stored logins (accounts.py) and downloads that need one: a data server that sends programs to a sign-in server, the way NASA Earthdata does."""
import base64
import hashlib
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tiler.core import accounts, fetch

DATA = bytes(range(256)) * 2000
EARTHDATA = accounts.ACCOUNTS["earthdata"]
GOOD = ("someone", "right password")


def basic(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def serve(handler):
    s = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    s.url = f"http://127.0.0.1:{s.server_port}"
    s.seen = []                                                     # (path, Authorization header)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


@pytest.fixture
def servers(monkeypatch):
    """(data, sign_in). The data server sends a request without its cookie to the sign-in server, which sends it back with a code if the
    login is right; the data server then sets the cookie. Neither ever sees a password it shouldn't."""
    class SignIn(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.server.seen.append((self.path, self.headers.get("Authorization")))
            url = urllib.parse.urlsplit(self.path)
            if self.headers.get("Authorization") != basic(*GOOD):
                self.send_error(401)
            elif url.path == "/api/users/tokens":
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"[]")
            elif url.path == "/oauth/authorize":
                back = urllib.parse.parse_qs(url.query)["redirect_uri"][0]
                self.send_response(302)
                self.send_header("Location", back + ("&" if "?" in back else "?") + "code=granted")
                self.end_headers()
            else:
                self.send_error(404)

    class Data(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            s = self.server
            s.seen.append((self.path, self.headers.get("Authorization")))
            url = urllib.parse.urlsplit(self.path)
            if "session=ok" not in (self.headers.get("Cookie") or ""):
                self.send_response(302)
                if "code=granted" in url.query:
                    self.send_header("Set-Cookie", "session=ok; Path=/")
                    self.send_header("Location", url.path)
                else:
                    self.send_header("Location", f"{sign_in.url}/oauth/authorize?" + urllib.parse.urlencode({"redirect_uri": s.url + url.path}))
                self.end_headers()
                return
            body = s.files.get(url.path)
            if body is None:
                self.send_error(404)
                return
            start = int(m[1]) if (m := re.match(r"bytes=(\d+)-", self.headers.get("Range", ""))) else 0
            self.send_response(206 if start else 200)
            if start:
                self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
            self.send_header("ETag", f'"{hashlib.md5(body).hexdigest()}"')
            self.send_header("Content-Length", str(len(body) - start))
            self.end_headers()
            self.wfile.write(body[start:])

    sign_in, data = serve(SignIn), serve(Data)
    data.files = {"/a.tif": DATA, "/b.tif": DATA[::-1]}
    monkeypatch.setenv(accounts.STAND_IN, sign_in.url)
    monkeypatch.setattr(fetch, "PAUSE_S", 0.01)
    yield data, sign_in
    for s in (data, sign_in):
        s.shutdown()
        s.server_close()


def listed(tmp_path, data, *names):
    text = "## masks/\n- login: NASA Earthdata\n- page: https://example.org\n\n" + "".join(
        f"## masks/{n}\n- url: {data.url}/{n}\n- size: {len(data.files['/' + n])}\n\n" for n in names)
    (tmp_path / "SOURCES.md").write_text(text, encoding="utf-8")
    return fetch.read(tmp_path)


def run(tmp_path, datasets):
    return fetch.Fetch(tmp_path, tmp_path / "sources", datasets, lambda text: None).run()


def test_which_account():
    assert accounts.of("NASA Earthdata") is EARTHDATA and accounts.of("an Earthdata login (free)") is EARTHDATA
    assert accounts.of("Some Agency") is None and accounts.of("") is None


def test_kept_in_the_keychain(tmp_path):
    assert accounts.stored(EARTHDATA) is None and accounts.where(EARTHDATA) is None
    accounts.store(EARTHDATA, *GOOD)
    assert accounts.stored(EARTHDATA) == GOOD and accounts.where(EARTHDATA) == "keychain"
    accounts.remove(EARTHDATA)
    accounts.remove(EARTHDATA)                                      # twice: no harm
    assert accounts.stored(EARTHDATA) is None


def test_netrc_when_nothing_is_stored(tmp_path, monkeypatch):
    (tmp_path / "no.netrc").write_text("machine urs.earthdata.nasa.gov login from_netrc password secret\n", encoding="utf-8")
    assert accounts.stored(EARTHDATA) == ("from_netrc", "secret") and accounts.where(EARTHDATA) == "netrc"
    accounts.store(EARTHDATA, *GOOD)
    assert accounts.stored(EARTHDATA) == GOOD                       # the keychain first


def test_password_only_to_the_sign_in_host_over_https():
    assert accounts.goes_to_sign_in(EARTHDATA, "https://urs.earthdata.nasa.gov/oauth/authorize?x=1")
    assert not accounts.goes_to_sign_in(EARTHDATA, "http://urs.earthdata.nasa.gov/oauth/authorize")
    assert not accounts.goes_to_sign_in(EARTHDATA, "https://urs.earthdata.nasa.gov.example.org/")
    assert not accounts.goes_to_sign_in(EARTHDATA, "https://n5eil01u.ecs.nsidc.org/MEASURES/x.tif")


def test_check(servers):
    assert accounts.check(EARTHDATA, *GOOD)[0] is True
    assert accounts.check(EARTHDATA, "someone", "wrong")[0] is False
    servers[1].shutdown()
    servers[1].server_close()
    assert accounts.check(EARTHDATA, *GOOD)[0] is None


def test_needs_a_stored_login(tmp_path, servers):
    data, _ = servers
    datasets = listed(tmp_path, data, "a.tif")
    root = tmp_path / "sources"
    assert fetch.status(root, datasets[0])["state"] == "manual"
    why, steps = fetch.instructions(root, datasets[0])
    assert "App settings" in why and any("App settings" in s for s in steps)
    accounts.store(EARTHDATA, *GOOD)
    assert fetch.status(root, datasets[0])["state"] == "new" and fetch.instructions(root, datasets[0]) is None


def test_downloads_with_it(tmp_path, servers):
    data, sign_in = servers
    accounts.store(EARTHDATA, *GOOD)
    datasets = listed(tmp_path, data, "a.tif", "b.tif")
    (tmp_path / "sources" / "masks").mkdir(parents=True)
    (tmp_path / "sources" / "masks" / "b.tif.part").write_bytes(DATA[::-1][:1000])
    assert run(tmp_path, datasets) == {}
    assert (tmp_path / "sources" / "masks" / "a.tif").read_bytes() == DATA and (tmp_path / "sources" / "masks" / "b.tif").read_bytes() == DATA[::-1]
    assert all(auth is None for _, auth in data.seen)              # the data server never sees the password
    assert {auth for _, auth in sign_in.seen} == {basic(*GOOD)}


def test_turned_down(tmp_path, servers):
    data, sign_in = servers
    accounts.store(EARTHDATA, "someone", "wrong")
    datasets = listed(tmp_path, data, "a.tif")
    errors = run(tmp_path, datasets)
    assert "did not let the download through" in errors["masks/"] and "App settings" in errors["masks/"]
    assert not list((tmp_path / "sources").rglob("*.tif"))
