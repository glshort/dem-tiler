"""What is in the shared sources folder, for all projects at once: each dataset a project lists, with the projects that use it, what is there and
what is coming, and the files no project lists. Only looks: downloads are started by the stages that need them (see prep_inputs.need_source).

Downloads under way are seen from the files alone (a .part that grew a moment ago), so every process counts, without messages between them."""
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from tiler.core import fetch

LIVE_S = 5                         # a .part written to this recently is still coming
NOT_OURS = (".part", ".part.from", ".taking")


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
    """Paths below the shared folder of the files in it, without the locks and unfinished downloads."""
    if not root.is_dir():
        return []
    return [p.relative_to(root).as_posix() for p in root.rglob("*")
            if p.is_file() and fetch.LOCKS not in p.relative_to(root).parts and not p.name.endswith(NOT_OURS)]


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


def file_status(root, entry, path, now=None):
    """{state, text} of one file of a dataset; "running" with done and total while it is being downloaded."""
    root, now = Path(root), now or time.time()
    f = entry.files.get(path)
    if f is None:
        there = fetch._size(root / path)
        return ({"state": None, "text": "No project lists it", "size": there} if path in entry.unlisted
                else {"state": "current", "text": "Ready", "size": there})
    part = fetch.part_of(root, f)
    try:
        st = part.stat()
    except OSError:
        st = None
    if st and now - st.st_mtime < LIVE_S and not (root / path).is_file():
        return {"state": "running", "text": "Downloading", "done": st.st_size, "total": f.about_size, "size": f.about_size}
    return fetch.file_status(root, f) | {"size": fetch._size(root / path) or f.about_size}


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


def status(root, entry):
    """{state, text} as fetch.status gives it, plus downloads seen on the disk (state "running") and files no project lists."""
    if not entry.listed:
        n = len(entry.unlisted)
        return {"state": None, "text": f"No project lists {'it' if n == 1 else f'these {n} files'}"}
    if p := coming(root, entry):
        done, total = p
        return {"state": "running", "text": "Downloading, " + fetch.size_text(done) + (f" of {fetch.size_text(total)}" if total else ""),
                "done": done, "total": total}
    return fetch.status(root, entry.dataset())
