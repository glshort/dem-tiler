"""A file server for the tests, in a process of its own: GDAL, reading over the network, holds Python's lock while it waits for an answer, so a
server in a thread of the same process could never answer it. Serves the files below a folder, with pieces (Range), and writes every request
into asked.log there.

  python range_server.py <folder>        # prints its port, then serves until killed"""
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(sys.argv[1]) if __name__ == "__main__" else None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _file(self):
        path = (ROOT / self.path.lstrip("/")).resolve()
        with open(ROOT / "asked.log", "a", encoding="utf-8") as log:
            log.write(f"{self.command} {self.path} {self.headers.get('Range', '')}\n")
        return path if path.is_file() and ROOT in path.parents else None

    def do_HEAD(self):
        path = self._file()
        self.send_response(200 if path else 404)
        if path:
            self.send_header("Content-Length", str(path.stat().st_size))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", f'"{path.stat().st_mtime_ns}"')
        self.end_headers()

    def do_GET(self):
        path = self._file()
        if path is None:
            self.send_error(404)
            return
        body = path.read_bytes()
        start, end = 0, len(body)
        if m := re.match(r"bytes=(\d+)-(\d*)$", self.headers.get("Range", "")):
            start, end = int(m[1]), min(len(body), int(m[2]) + 1) if m[2] else len(body)
        piece = start or end < len(body)
        self.send_response(206 if piece else 200)
        if piece:
            self.send_header("Content-Range", f"bytes {start}-{end - 1}/{len(body)}")
        self.send_header("Content-Length", str(end - start))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", f'"{path.stat().st_mtime_ns}"')
        self.end_headers()
        self.wfile.write(body[start:end])


if __name__ == "__main__":
    ROOT = ROOT.resolve()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    print(server.server_port, flush=True)
    server.serve_forever()
