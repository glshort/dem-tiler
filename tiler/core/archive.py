"""What is in the shared sources folder, for all projects at once: each dataset a project lists, with the projects that use it, what is there and
what is coming, and the files no project lists. Only looks: downloads are started by the stages that need them (see prep_inputs.need_source).

Downloads under way are seen from the files alone (a .part that grew a moment ago), so every process counts, without messages between them."""
import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from tiler.core import fetch, sources
from tiler.core.sources import only_one

LIVE_S = 5                         # a .part written to this recently is still coming
NOT_OURS = (".part", ".part.from", ".taking")
CHECKED = ".checked.json"          # below the shared folder: what checking files against their sha256 found
HIDDEN = (fetch.LOCKS, sources.UNPACKED, CHECKED)
WRONG = "Error: sha256 mismatch"


@dataclass
class Entry:
    path: str                      # the heading, as in the lists; for files no project lists: their folder, ending in /
    info: dict = field(default_factory=dict)
    files: dict = field(default_factory=dict)      # {path: fetch.File}; empty for a folder whose files aren't listed one by one
    used_by: list = field(default_factory=list)    # project names
    file_users: dict = field(default_factory=dict)  # {path: [project names]} of the listed files
    listed: bool = True
    unlisted: list = field(default_factory=list)   # files in it no project lists (paths below the shared folder); all of them if listed=False

    def dataset(self):
        return fetch.Dataset(self.path, self.info, list(self.files.values()))


def project_folders(projects):
    """The projects in the app's Projects folder that have a list of sources."""
    try:
        return sorted(p for p in Path(projects).iterdir() if p.is_dir() and fetch.listed_datasets(p) is not None)
    except OSError:
        return []


def graph_projects(projects):
    """Names of the node projects in the Projects folder whose graph can't be read in full (damaged, or with nodes this version doesn't know). What
    those use isn't known, so nothing can be called unused while there is one."""
    from tiler.core.graph import Graph, GraphError         # only here: the nodes need this package's fetch
    out = []
    try:
        folders = sorted(p for p in Path(projects).iterdir() if (p / fetch.GRAPH).is_file())
    except OSError:
        return []
    for p in folders:
        try:
            if Graph.load(p).unreadable():
                out.append(p.name)
        except GraphError:
            out.append(p.name)
    return out


def inventory(root, projects):
    """[Entry] of the datasets the projects list (in the order they first come), then the folders with files no project lists."""
    root, entries = Path(root), {}
    for project in project_folders(projects):
        try:
            datasets = fetch.listed_datasets(project) or []
        except fetch.Problem:
            continue
        for ds in datasets:
            e = entries.setdefault(ds.path, Entry(ds.path, dict(ds.info)))
            for f in ds.files:
                e.files.setdefault(f.path, f)
                users = e.file_users.setdefault(f.path, [])
                if project.name not in users:
                    users.append(project.name)
            if project.name not in e.used_by:
                e.used_by.append(project.name)
    known = {p for e in entries.values() for p in e.files}
    folders = [e.path for e in entries.values() if not e.files and e.path.endswith("/")]   # anything in them is theirs
    loose = {}
    for p in sorted(_files(root)):
        if p in known or any(p.startswith(f) for f in folders):
            continue
        folder = str(PurePosixPath(p).parent)
        key = "" if folder == "." else folder + "/"
        loose.setdefault(key, []).append(p)
    out = list(entries.values())
    for key, files in loose.items():
        if key in entries:                                 # extra files in a listed dataset's folder (a shapefile's .cpg, say)
            entries[key].unlisted = files
        else:
            out.append(Entry(key or "(top of the folder)/", listed=False, unlisted=files))
    return out


def _files(root):
    """Paths below the shared folder of the files in it, without the locks, unpacked copies, records and unfinished downloads."""
    if not root.is_dir():
        return []
    out = []
    for p in root.rglob("*"):
        rel = p.relative_to(root)
        if p.is_file() and rel.parts[0] not in HIDDEN and not p.name.endswith(NOT_OURS):
            out.append(rel.as_posix())
    return out


# --- Checking files against their sha256 ---------------------------------------------------------------------------------------------------

def _stamp(path):
    st = path.stat()
    return {"size": st.st_size, "time": st.st_mtime_ns}


def checks(root):
    """{path: {size, time, sha256}} of the files checked so far; a check counts only while size and time are still the same."""
    try:
        return json.loads((Path(root) / CHECKED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def check_result(root, f, done=None):
    """What the last check of a listed file found: None (not checked since it last changed, or nothing listed to check it against),
    True (it is the listed file), False (another sha256)."""
    if not f.sha256:
        return None
    seen = (checks(root) if done is None else done).get(f.path)
    try:
        now = _stamp(Path(root) / f.path)
    except OSError:
        return None
    if not seen or {k: seen.get(k) for k in now} != now:
        return None
    return seen["sha256"] == f.sha256


def to_check(root, entries, done=None):
    """[fetch.File] of the entries that are there, have a sha256 listed and weren't checked since they last changed, biggest last."""
    root, done = Path(root), checks(root) if done is None else done
    out = {f.path: f for e in entries for f in e.files.values()
           if f.sha256 and (root / f.path).is_file() and check_result(root, f, done) is None}
    return sorted(out.values(), key=lambda f: fetch._size(root / f.path) or 0)


def check(root, files, progress=lambda done, total: None, stop=lambda: False):
    """Works out the sha256 of these files and keeps it (CHECKED). progress(bytes done, bytes in all) now and then; stop() True ends it early.
    {path: True / False} of the files checked."""
    root = Path(root)
    total, done, out = sum(fetch._size(root / f.path) or 0 for f in files), 0, {}
    for f in files:
        path = root / f.path
        try:
            before = _stamp(path)
            h = hashlib.sha256()
            with open(path, "rb") as fh:
                while block := fh.read(1 << 22):
                    if stop():
                        return out
                    h.update(block)
                    done += len(block)
                    progress(done, total)
            if _stamp(path) != before:                         # changed while being read
                continue
        except OSError:
            continue
        _keep(root, f.path, before | {"sha256": h.hexdigest()})
        out[f.path] = h.hexdigest() == f.sha256
    return out


def _keep(root, path, record):
    """One file's check into CHECKED, together with what other processes have written there meanwhile."""
    target = root / CHECKED
    with only_one(root / fetch.LOCKS / (CHECKED + ".lock"), lambda: None):
        seen = checks(root)
        seen[path] = record
        tmp = target.with_name(target.name + ".part")
        tmp.write_text(json.dumps(seen, indent=0, sort_keys=True), encoding="utf-8")
        os.replace(tmp, target)


# --- Taking files away ---------------------------------------------------------------------------------------------------------------------

def removal(root, entry, path=None, unused_only=False):
    """[Path] to take away, for a dataset (or one file of it): its files, their unfinished downloads and the shared unpacked copies of packed ones.
    A folder whose files all go is named instead of its files. unused_only: only files no project lists."""
    root = Path(root)
    if path is not None:
        paths = [path] + [p for p in entry.unlisted if goes_with(entry, p) == path]
    elif unused_only or not entry.listed:
        paths = list(entry.unlisted)
    else:
        paths = parts(root, entry) or [entry.path]
    if unused_only:
        paths = [p for p in paths if p not in entry.files and not (entry.listed and not entry.files) and not goes_with(entry, p)]
    out = []
    for p in paths:
        full = root / p
        for extra in (full, Path(str(full) + ".part"), Path(str(full) + ".part.from")):
            if extra.exists():
                out.append(extra)
        out += sources.unpacked_copy(full, root)
    return _whole_folders(root, out)


def _all_files(p):
    return {q for q in p.rglob("*") if q.is_file()} if p.is_dir() else {p}


def _whole_folders(root, paths):
    """The paths, with every folder below the shared folder (not it, nor its hidden ones) all of whose files go named once instead."""
    paths = sorted(set(Path(p) for p in paths))
    going = set().union(*(_all_files(p) for p in paths)) if paths else set()
    candidates = sorted({q for p in paths for q in p.parents if root in q.parents and q.name not in HIDDEN}, key=lambda q: len(q.parts))
    chosen = []
    for folder in candidates:
        if not any(c == folder or c in folder.parents for c in chosen) and _all_files(folder) <= going:
            chosen.append(folder)
    return chosen + [p for p in paths if not any(c in p.parents for c in chosen)]


def removal_size(paths):
    total = 0
    for p in paths:
        p = Path(p)
        total += sum(q.stat().st_size for q in p.rglob("*") if q.is_file()) if p.is_dir() else (fetch._size(p) or 0)
    return total


def unused(entries):
    """The entries that hold files no project lists (other than those that go with a listed one)."""
    return [e for e in entries if any(not goes_with(e, p) for p in e.unlisted)]


def goes_with(entry, path):
    """The listed file of the dataset that this unlisted one belongs to (a shapefile's .cpg, a raster's .aux.xml: same name up to the first dot),
    None if none."""
    p = PurePosixPath(path)
    for f in entry.files:
        q = PurePosixPath(f)
        if q.parent == p.parent and p.name.startswith(q.name.split(".")[0] + "."):
            return f
    return None


def size_on_disk(root, entry):
    root = Path(root)
    paths = entry.unlisted if not entry.listed else list(entry.files) + entry.unlisted if entry.files else None
    if paths is None:                                      # a folder of any files
        folder = root / entry.path
        return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file() and not p.name.endswith(NOT_OURS)) if folder.is_dir() else 0
    return sum(fetch._size(root / p) or 0 for p in paths)


def coming(root, entry, now=None):
    """(bytes there, bytes expected or None) of the files being downloaded right now; None if none is."""
    now, root = now or time.time(), Path(root)
    live = []
    for f in entry.files.values():
        part = fetch.part_of(root, f)
        try:
            st = part.stat()
        except OSError:
            continue
        if now - st.st_mtime < LIVE_S:
            live.append(f)
    if not live:
        return None
    files = [f for f in entry.files.values() if not (root / f.path).is_file()]
    sizes = [f.about_size for f in files]
    have = sum(fetch._size(fetch.part_of(root, f)) or 0 for f in files)
    done = sum(fetch._size(root / f.path) or 0 for f in entry.files.values() if (root / f.path).is_file())
    total = None if None in sizes else sum(sizes) + done
    return have + done, total


def parts(root, entry):
    """The rows below a dataset: [path] of its listed files, then those in its folder no project lists. For a folder that lists no files one
    by one, the files in it. Empty for a dataset of one file."""
    if entry.listed and not entry.path.endswith("/"):
        return []
    if entry.listed and not entry.files:
        folder = Path(root) / entry.path
        return sorted(p.relative_to(root).as_posix() for p in folder.rglob("*") if p.is_file() and not p.name.endswith(NOT_OURS)) if folder.is_dir() else []
    return list(entry.files) + list(entry.unlisted)


def file_status(root, entry, path, now=None, done=None):
    """{state, text} of one file of a dataset; "running" with done and total while it is being downloaded. done: checks(root), if read already."""
    root, now = Path(root), now or time.time()
    f = entry.files.get(path)
    if f is None:
        there = fetch._size(root / path)
        if path in entry.unlisted and (owner := goes_with(entry, path)):
            return {"state": "current", "text": f"Sidecar of {PurePosixPath(owner).name}", "size": there}
        return ({"state": None, "text": "No project lists it", "size": there} if path in entry.unlisted
                else {"state": "current", "text": "Ready", "size": there})
    part = fetch.part_of(root, f)
    try:
        st = part.stat()
    except OSError:
        st = None
    if st and now - st.st_mtime < LIVE_S and not (root / path).is_file():
        return {"state": "running", "text": "Downloading", "done": st.st_size, "total": f.about_size, "size": f.about_size}
    out = fetch.file_status(root, f) | {"size": fetch._size(root / path) or f.about_size}
    if out["state"] == "current":
        found = check_result(root, f, done)
        if found is False:
            out |= {"state": "problem", "text": WRONG}
        elif found:
            out["text"] = "Ready, verified"
    return out


class Rates:
    """Download speeds, from the bytes seen at each look: {key: bytes a second} over the last WINDOW_S seconds."""
    WINDOW_S = 10

    def __init__(self):
        self.seen = {}                                     # {key: [(time, bytes)]}

    def rate(self, key, done, now=None):
        now = now or time.time()
        seen = self.seen.setdefault(key, [])
        if seen and done < seen[-1][1]:                    # started again
            seen.clear()
        seen.append((now, done))
        while len(seen) > 2 and now - seen[1][0] >= self.WINDOW_S:
            seen.pop(0)
        (t0, b0), (t1, b1) = seen[0], seen[-1]
        return (b1 - b0) / (t1 - t0) if t1 - t0 >= 1 else None

    def forget(self, keep):
        for key in set(self.seen) - set(keep):
            del self.seen[key]


def progress_text(p, rate=None):
    """'Downloading, 3.1 MB of 50 MB (6%), 4.0 MB/s'."""
    done, total = p["done"], p.get("total")
    return ("Downloading, " + fetch.size_text(done) + (f" of {fetch.size_text(total)} ({min(99, 100 * done // total)}%)" if total else "")
            + (f", {fetch.size_text(int(rate))}/s" if rate else ""))


def status(root, entry, done=None):
    """{state, text} as fetch.status gives it, plus downloads seen on the disk (state "running"), files no project lists and what checking
    them against their sha256 found. done: checks(root), if read already."""
    if not entry.listed:
        n = len(entry.unlisted)
        return {"state": None, "text": f"No project lists {'it' if n == 1 else f'these {n} files'}"}
    if p := coming(root, entry):
        done, total = p
        return {"state": "running", "text": "Downloading, " + fetch.size_text(done) + (f" of {fetch.size_text(total)}" if total else ""),
                "done": done, "total": total}
    out = fetch.status(root, entry.dataset())
    if out["state"] in ("current", "new", "manual") and entry.files:     # a wrong file goes before those still to come
        done = checks(root) if done is None else done
        found = [check_result(root, f, done) for f in entry.files.values()]
        if (bad := found.count(False)):
            return out | {"state": "problem", "text": WRONG if len(found) == 1 else f"{WRONG}, {bad} of {len(found)} files"}
        if found and all(found):
            out["text"] = "Ready, verified"
    return out
