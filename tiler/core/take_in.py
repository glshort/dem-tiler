"""Files the user got by hand (in a browser, after signing in, from a map's export page): taken into the shared sources folder as the project's
list says, after a check that they are what the list asks for. Always copied: the file the user has stays where it is.

The app hands in what was picked, dropped onto a stage, or turned up in the Downloads folder; the rules are all here, so they are the same each way."""
import os
import re
import shutil
import tarfile
import zipfile
from pathlib import Path

from tiler.core import fetch
from tiler.core.sources import RASTERS, VECTORS, shared_folder, try_lock

UNFINISHED = (".crdownload", ".part", ".partial", ".download", ".tmp", ".opdownload")      # browsers' names for a download under way
SIDECARS = {".dbf", ".shx", ".prj", ".cpg", ".sbn", ".sbx", ".qix", ".xml", ".qmd", ".aux", ".ige", ".ovr"}
TARS = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")


def plain_name(name):
    """The name without what a browser adds when the file is there already: 'a (1).zip' -> 'a.zip'."""
    return re.sub(r"\s*\(\d+\)(?=(?:\.[^.\s()]+)*$)", "", name)


def name_of(f):
    return f.path.rsplit("/", 1)[-1]


def unfinished(path):
    """A browser is still writing it."""
    return Path(path).name.lower().endswith(UNFINISHED)


def missing(project):
    """The files on the project's list that aren't there."""
    root = shared_folder(project)
    return [f for ds in fetch.read(project) or [] for f in fetch.missing(root, ds)]


def check_content(path):
    """'' if the file can be read as what its name says it is, else why not."""
    path = Path(path)
    suffix, name = path.suffix.lower(), path.name.lower()
    try:
        if name.endswith(TARS):
            with tarfile.open(path) as t:
                t.getmembers()
        elif suffix == ".zip":
            with zipfile.ZipFile(path) as z:
                if bad := z.testzip():
                    return f"{bad} in it is damaged"
        elif suffix in VECTORS - {".gdb"}:
            import pyogrio
            layers = pyogrio.list_layers(path)
            if not len(layers):
                return "it has no layers"
            if not pyogrio.read_info(path, layer=layers[0][0]).get("crs"):
                return "it has no coordinate system (is a .prj file missing?)"
        elif suffix in RASTERS:
            import rasterio
            with rasterio.open(path) as r:
                if r.crs is None:
                    return "it has no coordinate system"
    except Exception as e:                                # whatever the reader says: the file isn't usable as it is
        return f"it can't be read ({str(e).strip() or type(e).__name__})"
    return ""


def match(path, files, since=None):
    """The File of `files` this one is, or None. By name (also as a browser renamed it), and by size and sha256 where the list has them; one with
    another name only by its sha256. A file the list has no sha256 for only if it came after `since` (a time), if given, so an old one of the same
    name isn't taken for it."""
    path, sha = Path(path), None
    try:
        st = path.stat()
    except OSError:
        return None
    name = plain_name(path.name).lower()
    for f in sorted(files, key=lambda f: name_of(f).lower() != name):           # the same name first
        same_name = name_of(f).lower() == name
        if f.size is not None and st.st_size != f.size:
            continue
        if f.sha256:
            if same_name or f.size is not None:           # else not worth reading the file for it
                sha = sha or fetch.sha256_of(path)
                if sha == f.sha256:
                    return f
        elif same_name and (since is None or st.st_mtime >= since):
            return f
    return None


def take_in(project, paths, since=None, check=check_content):
    """Copy those of these files that the project's list still needs into the shared folder. A shapefile brings the files next to it of the same
    name. since: see match(); None when the user picked or dropped them.
    Returns ([paths below the shared folder that came], [what was wrong, in words, about files that can't be taken])."""
    root, taken, problems = shared_folder(project), [], []
    files = missing(project)
    for given in map(Path, paths):
        group = [given] + (sorted(s for s in given.parent.glob(given.stem + ".*") if s != given) if given.suffix.lower() == ".shp" else [])
        came = False
        for p in group:
            if not p.is_file() or unfinished(p):
                continue
            f = match(p, [f for f in files if f.path not in taken], since)
            if f is None:
                continue
            if p.suffix.lower() not in SIDECARS and (why := check(p)):
                problems.append(f"{p.name}: {why}")
                break
            target = root / f.path
            with try_lock(root / fetch.LOCKS / (f.path + ".lock")) as mine:
                if not mine or target.exists():
                    continue                              # a download has it
                target.parent.mkdir(parents=True, exist_ok=True)
                part = target.with_name(target.name + ".taking")
                shutil.copyfile(p, part)
                os.replace(part, target)
            taken.append(f.path)
            came = True
            if not f.sha256 and not f.get("varies"):      # as a download would: the next one can be checked
                try:
                    fetch.record(project, f.path, target.stat().st_size, fetch.sha256_of(target))
                except (OSError, StopIteration):
                    pass
        if not came and since is None and given.is_file() and not any(x.startswith(given.name + ":") for x in problems):
            problems.append(f"{given.name}: not one of the files this project still needs")
    return taken, problems
