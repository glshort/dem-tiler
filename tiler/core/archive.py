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
