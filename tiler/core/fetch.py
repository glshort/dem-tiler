"""Download a project's source data, as listed in its SOURCES.md, into the folder all projects share (see sources.py).

  python -m tiler.core.fetch <project>              # download what is missing; say how to get what can't be downloaded by a program
  python -m tiler.core.fetch <project> --status     # only say what is there and what isn't

SOURCES.md has one `## path` heading per file, then `- key: value` lines (explained at its top). A heading that ends in / is a folder: what it
says goes for the files listed below it, and they count as one dataset. Any other file is a dataset of its own. The paths are those in the shared
folder: a file that is there already, for whatever project, is not downloaded again.

A file being downloaded is called x.part until it is complete and checked, so a stopped download is never taken for a finished one, and the next
run goes on where it stopped. Files that are there already are never touched.

Several downloads may run at once, for the same project or for others. Each file has a lock (in .locks, in the shared folder) for as long as it is being
downloaded; a run that finds a file locked gets on with its other files and looks again until the file is there, or takes over if the other run
was stopped."""
import argparse
import errno
import hashlib
import json
import os
import re
import shutil
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from http.client import HTTPException
from pathlib import Path, PurePosixPath

from tiler.core import accounts
from tiler.core.common import utf8_output
from tiler.core.sources import only_one, shared_folder, try_lock

LIST = "SOURCES.md"
GRAPH = "graph.toml"               # the settings file of a node project
LOCKS = ".locks"                   # below the shared folder
AT_ONCE = 3                        # files downloaded side by side
LOOK_AGAIN_S = 1                   # how often to see whether another run is done with a file
TRIES, PAUSE_S, TIMEOUT_S = 5, 2, 60                      # attempts in a row that bring nothing; the pause doubles each time
CLIENT = "file-download/1.0"       # some servers turn Python's own name away
SPARE_BYTES = 500 * 2**20          # room to leave on the disk
SERVICE_PAGE = 100                 # features asked of a map service at a time
PAGE_TYPES = ("text/html", "application/xhtml", "application/xml", "text/xml", "application/json")    # an error message, if a data file was asked for


class Problem(SystemExit):
    """Something the user has to see to; the text says what."""


# ---------------------------------------------------------------- the list
@dataclass
class File:
    path: str                      # below the shared folder, always with /
    info: dict
    folder: dict                   # what its folder's heading says

    def get(self, key):
        return self.info.get(key) or self.folder.get(key) or ""

    @property
    def size(self):
        """Bytes it must have; None if not known, or if it may differ."""
        return int(self.info["size"]) if self.info.get("size") and not self.get("varies") else None

    @property
    def about_size(self):
        """Bytes to expect."""
        known = self.info.get("size") or self.info.get("about")
        return int(known) if known else None

    @property
    def sha256(self):
        return self.info.get("sha256", "").lower() if not self.get("varies") else ""

    @property
    def account(self):
        """The account (accounts.py) its `login:` names; None if it needs none, or one this program can't sign in to."""
        return accounts.of(self.get("login")) if self.get("login") else None

    @property
    def by_hand(self):
        """Why a program can't download it; "" if it can."""
        if login := self.get("login"):
            account = self.account
            if account and self.info.get("url"):
                if self.get("signin") == "password":           # its server passes a token on to the sign-in page, which takes none
                    return "" if accounts.used_login(account) else (
                        f"this server takes a {account.name} user name and password, no token: store and choose them in App settings, Logins")
                if accounts.usable(account):
                    return ""
                use = accounts.use(account)
                if use != "login" and accounts.token(account):
                    return f"the stored {account.name} token has run out: store a new one in App settings, Logins"
                what = {"token": "token", "login": "login"}.get(use, "token or login")
                return f"a {account.name} {what} is needed: store yours in App settings, Logins"
            return f"an account is needed ({login})"
        return self.get("manual") or ("" if self.info.get("url") or self.info.get("service") else "there is no direct download")


@dataclass
class Dataset:
    path: str                      # the heading
    info: dict
    files: list = field(default_factory=list)


def parse(text):
    """The datasets of a SOURCES.md, in its order."""
    entries = {}
    info = None
    for line in text.splitlines():
        if line.startswith("## "):
            path = line[3:].strip()
            parts = PurePosixPath(path).parts
            if not parts or path.startswith("/") or ".." in parts or any(c in path for c in '\\:*?"<>|'):      # nothing outside it
                raise Problem(f"{LIST}: {path!r} can't be used as a path below the sources folder")
            if path in entries:
                raise Problem(f"{LIST}: {path} is listed twice")
            info = entries[path] = {}
        elif info is not None and (m := re.match(r"- ([a-z0-9 ]+):\s+(.*\S)", line)):
            info[m[1]] = m[2]
    folders = {p: Dataset(p, i) for p, i in entries.items() if p.endswith("/")}
    out = []
    for path, info in entries.items():
        if path in folders:
            out.append(folders[path])
            continue
        for key in ("size", "about"):
            if info.get(key) and not info[key].isdecimal():
                raise Problem(f"{LIST}: the {key} of {path} has to be a number of bytes, not {info[key]!r}")
        for key in ("url", "service"):
            if info.get(key) and not re.match(r"https?://", info[key]):
                raise Problem(f"{LIST}: the {key} of {path} has to start with https:// or http://")
        if info.get("service") and not path.lower().endswith(".json"):
            raise Problem(f"{LIST}: {path} comes from a map service, so it has to be a .json file (Esri JSON)")
        home = max((f for f in folders if path.startswith(f)), key=len, default=None)
        if home is None:
            out.append(Dataset(path, info, [File(path, info, {})]))
        else:
            folders[home].files.append(File(path, info, folders[home].info))
    return out


def read(project):
    """The datasets this project lists; None if it has no list."""
    try:
        return parse((Path(project) / LIST).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        raise Problem(f"{Path(project) / LIST} can't be read: {e}")


DEM_PLAN = "dem_plan.json"         # in the interim folder: what the stage "Collect source DEMs" picked (see dem_catalog)
COVER_PLAN = "cover_plan.json"     # and what "Collect land cover" picked (see cover_catalog)
WATER_PLAN = "water_plan.json"     # and what "Collect surface water" picked (see water_catalog)


def graph_of(project):
    """The project's graph, if it is a node project with one that can be read; else None."""
    if not (Path(project) / GRAPH).is_file():
        return None
    from tiler.core.graph import Graph, GraphError         # only here: the nodes need this module
    try:
        return Graph.load(project)
    except GraphError:
        return None


def plan_files(project):
    """The project's plans that are in use: [(path, its sources and tiles)]. A plan counts if the stage that makes it is on and a stage uses it; in a
    node project those of all dataset nodes do."""
    if graph := graph_of(project):
        return graph.plans()
    try:
        import tomllib
    except ModuleNotFoundError:    # Python < 3.11
        import tomli as tomllib
    try:
        with open(Path(project) / "prep.toml", "rb") as fh:
            prep = tomllib.load(fh)
    except (OSError, ValueError):
        return []
    interim = Path(project) / (prep.get("general") or {}).get("INTERIM_FOLDER", "interim")
    used = []
    if "dem_collect" in prep and not (prep.get("dem") or {}).get("DEM_SOURCES"):
        used.append(interim / DEM_PLAN)
    if "cover_collect" in prep and any(section in prep and (prep[section].get(f"{pre}_SOURCE") == "")
                                       for section, pre in (("all_veg", "ALL_VEG"), ("crops", "CROPS"), ("forest", "FOREST"))):
        used.append(interim / COVER_PLAN)
    if "water_collect" in prep and "water" in prep and prep["water"].get("WATER_SOURCE") == "":
        used.append(interim / WATER_PLAN)
    out = []
    for path in used:
        try:
            out.append((path, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            pass
    return out


def plan_file(project):
    """The project's DEM plan, if it is in use: (path, its sources and tiles); else None."""
    return next((p for p in plan_files(project) if p[0].name == DEM_PLAN), None)


def planned(project):
    """The datasets of the project's plans: one per source, a file per tile."""
    out = []
    for _, found in plan_files(project):
        for s in found.get("sources", []):
            info = {k: v for k, v in s.get("info", {}).items() if isinstance(v, str)}
            ds = Dataset(s["folder"], info)
            ds.files = [File(t["path"], {"url": t["url"], **({"about": str(t["size"])} if t.get("size") else {}),
                                         **({"window": ",".join(map(str, t["window"]))} if t.get("window") else {})}, info)
                        for t in found.get("tiles", []) if t.get("source") == s["name"]]
            out.append(ds)
    return out


def listed_datasets(project):
    """Everything a project lists as its sources (its SOURCES.md, its plans and what its nodes know themselves); None if it has none of them."""
    listed, plan = read(project), planned(project)
    if graph := graph_of(project):
        plan = parse(graph.listing()) + plan
    if listed is None and not plan:
        return None
    out = {ds.path: ds for ds in listed or []}
    for ds in plan:
        if ds.path not in out:
            out[ds.path] = ds
            continue
        have = out[ds.path]
        known, found = {f.path for f in have.files}, {f.path: f for f in ds.files if f.info.get("url")}
        files = [f if f.info.get("url") or f.info.get("service") or f.path not in found
                 else File(f.path, {**found[f.path].info, **f.info}, found[f.path].folder)          # listed as by hand; the plan knows where it can be had
                 for f in have.files]
        out[ds.path] = Dataset(ds.path, {**ds.info, **have.info}, files + [f for f in ds.files if f.path not in known])
    return list(out.values())


def record(project, path, size, sha256):
    """Write down what a file was like when it came for the first time, so a later download can be checked."""
    file = Path(project) / LIST
    try:
        text = file.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return                                             # a tile of the DEM plan: the plan says what it is
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(nl)
    start = next((i for i, ln in enumerate(lines) if ln.startswith("## ") and ln[3:].strip() == path), None)
    if start is None:
        return
    start += 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    entry = [ln for ln in lines[start:end] if not re.match(r"- (about|size|sha256|downloaded):", ln)]
    last = max((i for i, ln in enumerate(entry) if ln.strip()), default=-1) + 1
    entry[last:last] = [f"- size: {size}", f"- sha256: {sha256}", f"- downloaded: {time.strftime('%Y-%m-%d')}"]
    part = file.with_name(LIST + ".part")
    part.write_bytes(nl.join(lines[:start] + entry + lines[end:]).encode("utf-8"))
    os.replace(part, file)


# ---------------------------------------------------------------- what is there
def part_of(root, f):
    return Path(root) / (f.path + ".part")


def to_load(root, ds):
    """Files a program can get and that aren't there."""
    return [f for f in missing(root, ds) if not f.by_hand]


def _size(path):
    try:
        return path.stat().st_size if path.is_file() else None
    except OSError:
        return None


def missing(root, ds):
    return [f for f in ds.files if not (Path(root) / f.path).is_file()]


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while block := fh.read(1 << 22):
            h.update(block)
    return h.hexdigest()


def size_text(n):
    for unit, step in (("GB", 2**30), ("MB", 2**20), ("KB", 2**10)):
        if n >= step:
            return f"{n / step:,.{0 if n >= 100 * step else 1}f} {unit}"
    return f"{n} bytes"


def status(root, ds):
    """state: current (all there), problem (a file is not what the list says), new (can be downloaded), manual (has to be got by hand)."""
    root, gone = Path(root), missing(root, ds)
    sizes = [f.about_size for f in ds.files]
    out = {"dataset": ds.path, "size": sum(sizes) if sizes and None not in sizes else None}
    if not ds.files:                                       # only a folder: anything in it will do
        there = (root / ds.path).is_dir() and any(p.is_file() and p.suffix != ".part" for p in (root / ds.path).rglob("*"))
        return out | ({"state": "current", "text": "Ready"} if there else {"state": "manual", "text": "Manual download"})
    wrong = [(f, n) for f in ds.files if f.size is not None and (n := _size(root / f.path)) not in (None, f.size)]
    if wrong:
        f, n = wrong[0]
        more = f" (and {len(wrong) - 1} more)" if len(wrong) > 1 else ""
        return out | {"state": "problem", "text": f"{PurePosixPath(f.path).name} has {n:,} bytes instead of {f.size:,}{more}"}
    if not gone:
        return out | {"state": "current", "text": "Ready"}
    count = f", {len(gone)}/{len(ds.files)} remaining" if len(ds.files) > 1 else ""
    load = [f for f in gone if not f.by_hand]
    if not load:
        return out | {"state": "manual", "text": f"Manual download{count}"}
    part = sum(_size(part_of(root, f)) or 0 for f in load)
    return out | {"state": "new", "text": f"Pending{count}" + (f", {size_text(part)} already downloaded" if part else "")}


def file_status(root, f):
    """The state of one file of a dataset, as in status()."""
    size = _size(Path(root) / f.path)
    if size is not None:
        if f.size not in (None, size):
            return {"state": "problem", "text": f"Has {size:,} bytes instead of {f.size:,}"}
        return {"state": "current", "text": "Ready"}
    if f.by_hand:
        return {"state": "manual", "text": "Manual download"}
    part = _size(part_of(root, f))
    return {"state": "new", "text": "Pending" + (f", {size_text(part)} already downloaded" if part else "")}


def split_page(page):
    """'https://... (what to look for)' -> (address, what to look for)."""
    address, _, hint = page.partition(" ")
    hint = hint.strip()
    return address, hint[1:-1] if hint.startswith("(") and hint.endswith(")") else hint


def instructions(root, ds, failed=False):
    """(why, [steps]) for getting what is missing by hand; None if there is nothing to do. failed: also what a program should have been able to get."""
    gone = missing(root, ds)
    files = gone if failed else [f for f in gone if f.by_hand]
    if not files and (ds.files or status(root, ds)["state"] == "current"):
        return None
    first = files[0] if files else File(ds.path, ds.info, ds.info)
    why = first.by_hand or "the download did not work"
    page, hint = split_page(first.get("page"))
    links = [f.info["url"] for f in files if f.info.get("url")]
    steps = []
    if page:
        steps.append(f"Open {page}" + (f" and look for: {hint}" if hint else ""))
    if links:
        steps.append(("Or open the direct link in a browser: " if page else "Open the direct link in a browser: ") + links[0]
                     + (f" (and {len(links) - 1} more, listed in {LIST})" if len(links) > 1 else ""))
    if first.get("login"):
        steps.append(f"Sign in there: {first.get('login')}")
        if first.account and first.info.get("url") and not accounts.usable(first.account):
            steps.append(f"Or store a {first.account.name} token or login in App settings (Logins): then the stage downloads it itself")
    if first.get("what"):
        steps.append(f"Download: {first.get('what')}")
    if files:
        names = [PurePosixPath(f.path).name + (f" ({size_text(f.about_size)})" if f.about_size else "") for f in files]
        folder = Path(root) / PurePosixPath(files[0].path).parent
        steps.append(f"Put {'this file' if len(names) == 1 else 'these files'}, as downloaded, into {folder}: {', '.join(names[:8])}"
                     + (f" and {len(names) - 8} more" if len(names) > 8 else ""))
    else:
        steps.append(f"Put the files, as downloaded, into {Path(root) / ds.path}")
    if note := first.get("note"):
        steps.append(f"Note: {note}")
    return why, steps


def _in_shared(project, source):
    """Where a source is below the shared folder, as in a SOURCES.md; None if it isn't there."""
    root, source = shared_folder(project), Path(source)
    return source.relative_to(root).as_posix() if root in source.parents else None


def only_listed(project, folder):
    """The files of a folder that this project lists: other projects keep theirs in the same folder. None = all there is: a folder of the user's
    own, or one the list says nothing about in detail."""
    mine = _in_shared(project, folder)
    if mine is None:
        return None
    datasets = listed_datasets(project) or []
    if any(not ds.files and (ds.path.startswith(mine + "/") or (mine + "/").startswith(ds.path)) for ds in datasets):
        return None
    return {Path(folder) / f.path[len(mine) + 1:] for ds in datasets for f in ds.files if f.path.startswith(mine + "/")} or None


def wanted(project, source):
    """[(dataset, file)] a source setting needs that are on the project's list but not there: a half-filled folder of tiles would go unnoticed."""
    root, mine = shared_folder(project), _in_shared(project, source)
    if mine is None:
        return []
    try:
        datasets = listed_datasets(project) or []
    except Problem:
        return []                                          # says so where it matters, when downloading
    stem = mine[:-4] + "." if mine.lower().endswith(".shp") else None
    return [(ds, f) for ds in datasets for f in missing(root, ds)
            if f.path == mine or f.path.startswith(mine + "/") or mine.startswith(f.path + "/") or (stem and f.path.startswith(stem))]


def not_there(project, source):
    """The paths of wanted()."""
    return [f.path for _, f in wanted(project, source)]


def only_these(pairs):
    """Datasets holding only these (dataset, file) pairs, for a Fetch of just what one setting needs."""
    out = {}
    for ds, f in pairs:
        out.setdefault(ds.path, Dataset(ds.path, ds.info)).files.append(f)
    return list(out.values())


# ---------------------------------------------------------------- download
class Failed(Exception):
    """This file can't be downloaded; trying again right away won't help."""


class Stopped(Exception):
    pass


class Busy(Exception):
    """Another run is downloading this file."""


def _context():
    ctx = ssl.create_default_context()
    try:                                                   # Python on macOS may come without certificates of its own
        import certifi
        ctx.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    return ctx


class Fetch:
    """One run. The threads only write to `have`, `active`, `checking` and `elsewhere`, one entry per file; progress is put together from those."""

    def __init__(self, project, root, datasets, say=print, event=lambda **what: None, at_once=AT_ONCE):
        """project: the folder with the list; root: where the files go."""
        self.project, self.root, self.say, self.event, self.at_once = Path(project), Path(root), say, event, at_once
        self.jobs = [(ds, f) for ds in datasets for f in to_load(root, ds)]
        self.datasets = list({id(ds): ds for ds, _ in self.jobs}.values())
        by_hand = {f.path for ds in self.datasets for f in missing(root, ds) if f.by_hand}                      # these won't come now
        self.files = {ds.path: [f for f in ds.files if f.path not in by_hand] for ds in self.datasets}
        files = [f for fs in self.files.values() for f in fs]
        self.have = {f.path: _size(self.root / f.path) or _size(part_of(root, f)) or 0 for f in files}
        self.total = {f.path: f.about_size or _size(self.root / f.path) for f in files}
        self.checking, self.errors = set(), {}
        self.active = {}                                   # {file being downloaded or checked by this run: since when}
        self.elsewhere = set()                             # files another run is downloading
        self.stopping = threading.Event()
        self.context = _context()
        self.openers, self._openers_lock = {}, threading.Lock()         # {account key: opener}: one sign-in, and its cookies, for the whole run
        self._past = deque([(time.monotonic(), dict(self.have))])

    def check_space(self):
        self.root.mkdir(parents=True, exist_ok=True)
        need = sum(max(0, (f.about_size or 0) - self.have[f.path]) for _, f in self.jobs)
        free = shutil.disk_usage(self.root).free
        if need + SPARE_BYTES > free:
            raise Problem(f"not enough room on the disk: {size_text(need)} to download, {size_text(free)} free")

    def run(self):
        """{dataset: what went wrong} of those that failed."""
        self.check_space()
        left = {ds.path: sum(d is ds for d, _ in self.jobs) for ds in self.datasets}
        with ThreadPoolExecutor(self.at_once) as pool:
            futures = {pool.submit(self._get, f): (ds, f) for ds, f in self.jobs}
            waiting, later, again = set(futures), [], 0.0  # later: files another run has, asked for again every now and then
            try:
                while waiting or later:
                    if waiting:
                        done, waiting = wait(waiting, timeout=0.3, return_when=FIRST_COMPLETED)
                    else:
                        done = ()
                        time.sleep(0.3)
                    if later and time.monotonic() >= again:
                        for ds, f in later:
                            future = pool.submit(self._get, f)
                            futures[future] = ds, f
                            waiting.add(future)
                        later, again = [], time.monotonic() + LOOK_AGAIN_S
                    for path in list(self.elsewhere):      # how far the other run is
                        self.have[path] = _size(self.root / path) or _size(self.root / (path + ".part")) or 0
                    for future in done:
                        ds, f = futures[future]
                        error = ""
                        try:
                            new = future.result()
                            if new:
                                self._record(f, new)
                        except Busy:
                            if f.path not in self.elsewhere:
                                self.say(f"{f.path}: another download is getting it already, waiting for that")
                                self.elsewhere.add(f.path)
                            later.append((ds, f))
                            continue
                        except OSError as e:               # the file is there all the same
                            self.say(f"{f.path}: done, but its size and sha256 can't be written into {LIST}: {e}")
                        except Failed as e:
                            error = str(e)
                            self.errors.setdefault(ds.path, f"{PurePosixPath(f.path).name}: {e}")
                            self.say(f"{f.path}: {e}")
                        else:
                            self.say(f"{f.path}: done ({size_text(self.have[f.path])})")
                        self.event(event="file", dataset=ds.path, file=f.path, error=error)
                        left[ds.path] -= 1
                        if not left[ds.path]:
                            self.event(event="fetched", dataset=ds.path, error=self.errors.get(ds.path, ""))
                    self.event(**self.progress())
            except BaseException:                          # Ctrl+C: what is here already stays, for the next time
                self.stopping.set()
                for future in waiting:
                    future.cancel()
                raise
        return self.errors

    def progress(self):
        """rate: bytes per second over the last few seconds; None at the very start. files: only those under way, here or in another run."""
        now, have = time.monotonic(), dict(self.have)
        if any(have[path] < before for path, before in self._past[-1][1].items()):         # a file was started all over
            self._past.clear()
        self._past.append((now, have))
        while len(self._past) > 2 and now - self._past[0][0] > 8:
            self._past.popleft()

        def done(files):
            return sum(have[f.path] for f in files)

        def rate(files, since=0):
            when, before = next((past for past in self._past if past[0] >= since), self._past[-1])
            return sum(have[f.path] - before[f.path] for f in files) / (now - when) if now - when > 1 else None

        def total(files):
            sizes = [self.total[f.path] for f in files]
            return None if None in sizes else sum(sizes)

        def only_waiting(files):
            left = [f.path for f in files if self.total[f.path] is None or self.have[f.path] < self.total[f.path]]
            return bool(left) and self.elsewhere.issuperset(left)

        def state(files, since=0):
            return {"done": done(files), "total": total(files), "rate": rate(files, since), "waiting": only_waiting(files),
                    "checking": any(f.path in self.checking for f in files)}
        active, elsewhere = dict(self.active), set(self.elsewhere)
        parts = {path: state(files) | {"files": {f.path: state([f], active.get(f.path, 0)) for f in files if f.path in active or f.path in elsewhere}}
                 for path, files in self.files.items()}
        every = [f for files in self.files.values() for f in files]
        return {"event": "progress", "datasets": parts, "done": done(every), "total": total(every), "rate": rate(every)}

    # ---------------------------------------------------------------- one file, in a thread
    def _get(self, f):
        """The sha256 if the list doesn't have one yet, else ""."""
        try:
            with try_lock(self.root / LOCKS / (f.path + ".lock")) as mine:
                if not mine:
                    raise Busy
                self.active[f.path] = time.monotonic()
                self.elsewhere.discard(f.path)
                return self._take(f) if (self.root / f.path).exists() else self._download(f)
        except OSError as e:
            raise Failed(f"can't be written: {e}")
        finally:
            self.checking.discard(f.path)
            self.active.pop(f.path, None)

    def _record(self, f, sha256):
        with only_one(self.root / LOCKS / f"{LIST} of {self.project.name}.lock", lambda: None):         # the same project may be open twice
            record(self.project, f.path, self.have[f.path], sha256)

    def _take(self, f):
        """The file came while this run was under way, most likely from another one. Checked against this project's list, like a download."""
        path = self.root / f.path
        self.have[f.path] = self.total[f.path] = size = _size(path) or 0
        sha256 = "" if f.get("varies") or (f.size is not None and size != f.size) else self._sha256(f, path)
        if (f.size is not None and size != f.size) or (f.sha256 and sha256 != f.sha256):
            raise Failed(f"there is a file of that name now, from another download, but it is not the one on this project's list. If it is the right one, "
                         f"delete the size and sha256 lines of {f.path} in {LIST}")
        return "" if f.sha256 else sha256

    def _download(self, f):
        target, part, origin = self.root / f.path, part_of(self.root, f), self.root / (f.path + ".part.from")
        target.parent.mkdir(parents=True, exist_ok=True)
        if f.info.get("window"):
            return self._cut(f, part, target)
        if f.info.get("service"):
            return self._query(f, part, target)
        resumed = bool(_size(part))
        self._load(f, part, origin)
        if resumed and f.sha256 and self._sha256(f, part) != f.sha256:
            part.unlink()                                  # the first piece may have been from an older version: all of it again
            resumed = False
            self._load(f, part, origin)
        if not resumed and f.sha256 and self._sha256(f, part) != f.sha256:
            part.unlink()
            raise Failed(f"what came is not the file on the list (another sha256). {self._renewed(f)}")
        new = "" if f.sha256 or f.get("varies") else self._sha256(f, part)
        if target.exists():                                # put there by hand meanwhile
            raise Failed("there is a file of that name now; it was left alone")
        os.replace(part, target)
        origin.unlink(missing_ok=True)
        return new

    def _cut(self, f, part, target):
        """A block of one huge cloud-optimized GeoTIFF (see dem_catalog/cog.py): only its own part is read. Not resumed: started again."""
        from tiler.core.dem_catalog import cog          # rasterio: only here, the rest of this module needs nothing but Python
        window = tuple(int(v) for v in f.info["window"].split(","))
        part.unlink(missing_ok=True)
        total = self.total[f.path] or 1

        def progress(share):
            self.have[f.path] = int(share * total)
        failures = 0
        while True:
            try:
                cog.cut(f.info["url"], window, part, progress, self.stopping)
                break
            except InterruptedError:
                part.unlink(missing_ok=True)
                raise Stopped
            except Exception as e:                         # GDAL's own errors are not OSErrors
                part.unlink(missing_ok=True)
                failures += 1
                if failures >= TRIES:
                    raise Failed(f"cutting it out of {f.info['url']} failed {TRIES} times in a row ({e})")
                if self.stopping.wait(PAUSE_S * 2 ** (failures - 1)):
                    raise Stopped
        self.have[f.path] = self.total[f.path] = _size(part)
        if target.exists():
            raise Failed("there is a file of that name now; it was left alone")
        os.replace(part, target)
        return ""

    def _query(self, f, part, target):
        """Every feature of one layer of an ArcGIS map or feature service (`service`: its address, ending in the layer's number), in its own
        projection, as one Esri JSON file, which GDAL reads. Asked for in pages of SERVICE_PAGE features; not resumed: started again."""
        layer = f.info["service"].rstrip("/")

        def ask(**query):
            failures = 0
            while True:
                if self.stopping.is_set():
                    raise Stopped
                request = urllib.request.Request(f"{layer}/query?{urllib.parse.urlencode(query | {'f': 'json'})}", headers={"User-Agent": CLIENT})
                try:
                    with urllib.request.urlopen(request, timeout=TIMEOUT_S * 3, context=self.context if layer.startswith("https") else None) as answer:
                        out = json.loads(answer.read())
                    if "error" in out:
                        raise Failed(f"the map service says: {out['error'].get('message') or out['error']}")
                    return out
                except urllib.error.HTTPError as e:
                    e.close()
                    if e.code != 429 and e.code < 500:
                        raise Failed(f"the map service says: error {e.code}, {e.reason}")
                    problem = f"error {e.code}"
                except (OSError, HTTPException, ValueError) as e:
                    problem = str(getattr(e, "reason", None) or e) or type(e).__name__
                failures += 1
                if failures >= TRIES:
                    raise Failed(f"the map service failed {TRIES} times in a row ({problem})")
                if self.stopping.wait(PAUSE_S * 2 ** (failures - 1)):
                    raise Stopped
        ids = sorted(ask(where="1=1", returnIdsOnly="true").get("objectIds") or [])
        if not ids:
            raise Failed("the map service has no features in that layer")
        whole, done = None, 0
        for start in range(0, len(ids), SERVICE_PAGE):
            page = ask(objectIds=",".join(map(str, ids[start:start + SERVICE_PAGE])), outFields="*", returnGeometry="true")
            if whole is None:
                whole = {k: v for k, v in page.items() if k != "features"} | {"features": []}
            whole["features"] += page.get("features", [])
            done += len(page.get("features", []))
            self.have[f.path] = int((f.about_size or 0) * done / len(ids))
        if len(whole["features"]) != len(ids):
            raise Failed(f"the map service sent {len(whole['features']):,} of its {len(ids):,} features")
        part.write_text(json.dumps(whole, separators=(",", ":")), encoding="utf-8")
        self.have[f.path] = self.total[f.path] = _size(part)
        if target.exists():
            raise Failed("there is a file of that name now; it was left alone")
        os.replace(part, target)
        return ""

    def _opener(self, f):
        """The opener that signs in to the file's account; None if it needs none."""
        if not f.account:
            return None
        with self._openers_lock:
            if f.account.key not in self.openers:
                self.openers[f.account.key] = accounts.opener(f.account, self.context)
            if self.openers[f.account.key] is None:
                raise Failed(f"a {f.account.name} token or login is needed: store yours in App settings, Logins")
            return self.openers[f.account.key]

    def _turned_down(self, f, how):
        a, uses = f.account, getattr(self.openers.get(f.account.key), "uses", "login")
        return (f"{a.name} did not let the download through with the stored {uses} ({how}). Check it in App settings (Logins); some data centres "
                f"also ask once, in a browser, to be allowed to use your account: open the file's address there and sign in")

    def _renewed(self, f):
        return f"Try again; if the publisher has a new version and you want it, delete the size and sha256 lines of {f.path} in {LIST}"

    def _sha256(self, f, path):
        self.checking.add(f.path)
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            while block := fh.read(1 << 22):
                h.update(block)
                if self.stopping.is_set():
                    raise Stopped
        self.checking.discard(f.path)
        return h.hexdigest()

    def _load(self, f, part, origin):
        """Bring `part` to its full length, however many connections it takes."""
        failures = 0
        while True:
            before = _size(part) or 0
            try:
                return self._connect(f, part, origin)
            except urllib.error.HTTPError as e:
                e.close()
                if e.code == 416:                          # nothing after what is here: it was another version
                    part.unlink(missing_ok=True)
                elif e.code in (401, 403) and f.account:
                    raise Failed(self._turned_down(f, f"error {e.code}"))
                elif e.code in (401, 403):
                    raise Failed(f"the server turns programs away (error {e.code}): get it by hand")
                elif e.code != 429 and e.code < 500:
                    raise Failed(f"the server says: error {e.code}, {e.reason}" + (". The address may have changed" if e.code in (404, 410) else ""))
                problem = f"error {e.code}, {e.reason}"
            except (OSError, HTTPException) as e:          # urllib's errors are OSErrors, too
                reason = getattr(e, "reason", None) or e
                if isinstance(reason, ssl.SSLCertVerificationError):
                    raise Failed(f"the server can't prove who it is ({reason.verify_message})")
                if isinstance(e, PermissionError) or getattr(e, "errno", None) in (errno.ENOSPC, errno.EROFS):
                    raise
                problem = str(reason) or type(reason).__name__
            failures = 1 if (_size(part) or 0) > before else failures + 1
            if failures >= TRIES:
                raise Failed(f"the connection failed {TRIES} times in a row ({problem}). What is here already is kept for the next time")
            if self.stopping.wait(PAUSE_S * 2 ** (failures - 1)):
                raise Stopped

    def _connect(self, f, part, origin):
        url, have = f.info["url"], _size(part) or 0
        if f.size is not None and have > f.size:
            have = 0
        if have and have == f.size:
            return
        request = urllib.request.Request(url, headers={"User-Agent": CLIENT})
        if have:
            try:
                was = json.loads(origin.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                was = {}
            if was.get("url") == url and was.get("version"):
                request.add_header("If-Range", was["version"])         # all of it again if it changed there
            elif not f.sha256:
                have = 0                                   # no telling whether the rest would fit
            if have:
                request.add_header("Range", f"bytes={have}-")
        signs_in = self._opener(f)
        with (signs_in.open(request, timeout=TIMEOUT_S) if signs_in else
              urllib.request.urlopen(request, timeout=TIMEOUT_S, context=self.context if url.startswith("https") else None)) as answer:
            if f.account and accounts.goes_to_sign_in(f.account, answer.geturl()):
                raise Failed(self._turned_down(f, "it stopped at the sign-in page"))
            start = re.match(r"bytes (\d+)-", answer.headers.get("Content-Range", "")) if answer.status == 206 else None
            if have and not (start and int(start[1]) == have):
                if answer.status == 206:
                    part.unlink()
                    raise ConnectionError("the server sent another piece than asked for")
                have = 0
            kind = answer.headers.get_content_type()
            if kind in PAGE_TYPES and not f.path.lower().endswith((".html", ".xml", ".json", ".geojson", ".gml", ".kml")):
                raise Failed(f"the server sent a page or message ({kind}) instead of the file")
            length = answer.headers.get("Content-Length")
            total = have + int(length) if length else None
            if f.size is not None and total not in (None, f.size):
                raise Failed(f"the server's file has {total:,} bytes, the one on the list {f.size:,}. {self._renewed(f)}")
            if total:
                self.total[f.path] = total
            tag = answer.headers.get("ETag", "")
            version = tag if tag.startswith('"') else answer.headers.get("Last-Modified", "")
            origin.write_text(json.dumps({"url": url, "version": version}), encoding="utf-8")
            with open(part, "ab" if have else "wb") as out:
                self.have[f.path] = have
                while block := answer.read1(1 << 18):
                    out.write(block)
                    have += len(block)
                    self.have[f.path] = have
                    if self.stopping.is_set():
                        raise Stopped
        if total is not None and have < total:
            raise ConnectionError("the connection was cut off")
        if not have or (f.size is not None and have != f.size):
            part.unlink()
            raise Failed(f"the server sent {have:,} bytes" + (f", the file on the list has {f.size:,}. {self._renewed(f)}" if f.size is not None else ""))
        self.total[f.path] = have


# ---------------------------------------------------------------- command line
def time_text(s):
    s = int(s)
    return f"{s} s" if s < 60 else f"{s // 60} min" if s < 3600 else f"{s // 3600} h {s % 3600 // 60:02d} min"


def progress_text(p):
    """'3.1 of 17.3 GB, 45 MB/s, 5 min left'"""
    out = size_text(p["done"]) + (f" of {size_text(p['total'])}" if p["total"] else "")
    if p["rate"]:
        out += f", {size_text(int(p['rate']))}/s"
        if p["total"] and p["done"] < p["total"]:
            out += f", {time_text((p['total'] - p['done']) / p['rate'])} left"
    return out


def percent(p):
    """Never 100 before it is."""
    return int(100 * p["done"] / p["total"]) if p["total"] else None


def _terminal_line(p):
    def share(d):
        return "checking" if d["checking"] else "waiting" if d["waiting"] else f"{percent(d)}%" if d["total"] else size_text(d["done"])
    busy = [f"{name.rstrip('/').rsplit('/', 1)[-1][:24]} {share(d)}" for name, d in p["datasets"].items() if not d["total"] or d["done"] < d["total"] or d["checking"]]
    return " | ".join([f"All: {progress_text(p)}" + (f" ({percent(p)}%)" if p["total"] else ""), *busy])


def project_folder(project):
    p = Path(project).resolve()
    return p.parent if p.is_file() else p


def main():
    utf8_output()
    ap = argparse.ArgumentParser(description="Download a project's source data, as listed in its SOURCES.md.")
    ap.add_argument("project", help="project folder, or a file in it")
    ap.add_argument("--only", nargs="+", metavar="DATASET", help="only these (headings in SOURCES.md)")
    ap.add_argument("--status", action="store_true", help="only say what is there; downloads nothing")
    ap.add_argument("--at-once", type=int, default=AT_ONCE, help=f"files to download side by side (default {AT_ONCE})")
    ap.add_argument("--events", action="store_true", help="also write the progress in a form the app can read")
    a = ap.parse_args()
    if a.at_once < 1:
        ap.error("--at-once must be at least 1")
    project = project_folder(a.project)
    root = shared_folder(project)
    datasets = read(project)
    if datasets is None:
        raise Problem(f"there is no list of sources: {project / LIST}")
    if a.only:
        unknown = set(a.only) - {ds.path for ds in datasets}
        if unknown:
            raise Problem(f"not in {LIST}: {', '.join(sorted(unknown))}. It has: {', '.join(ds.path for ds in datasets)}")
        datasets = [ds for ds in datasets if ds.path in a.only]
    if a.status:
        for ds in datasets:
            s = status(root, ds)
            print(f"{ds.path}: {s['text']}" + (f" ({size_text(s['size'])})" if s["size"] else ""))
        return

    tty, width = sys.stdout.isatty() and not a.events, shutil.get_terminal_size().columns - 1

    def say(text):
        print(("\r" + " " * width + "\r" if tty else "") + text, flush=True)

    def event(**what):
        if a.events:
            print("\x1e" + json.dumps(what), flush=True)   # as in prep_tools.event
        elif tty and what["event"] == "progress":
            print("\r" + _terminal_line(what)[:width].ljust(width), end="", flush=True)

    errors = {}
    fetch = Fetch(project, root, datasets, say, event, a.at_once)
    if fetch.jobs:
        say(f"Downloading {len(fetch.jobs)} file{'s' if len(fetch.jobs) > 1 else ''} into {root}")
        try:
            errors = fetch.run()
        except KeyboardInterrupt:
            say("Stopped. The next run goes on from here.")
            sys.exit(1)
    for ds in datasets:
        s = status(root, ds)
        if s["state"] == "problem":
            say(f"\n{ds.path}: {s['text']}. Move it away to have it downloaded again (other projects may use it, too), or correct {LIST}")
        elif todo := instructions(root, ds, ds.path in errors):
            why, steps = todo
            say(f"\n{ds.path}: to get by hand, because {why}" if ds.path not in errors else f"\n{ds.path}: {errors[ds.path]}\n  To get it by hand:")
            for i, step in enumerate(steps, 1):
                say(f"  {i}. {step}")
    if errors:
        sys.exit(1)
    if all(status(root, ds)["state"] == "current" for ds in read(project)):      # also those that weren't asked for
        say("All sources are ready.")


if __name__ == "__main__":
    main()
