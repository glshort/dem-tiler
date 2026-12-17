"""Source files kept as they were downloaded: packed (.zip, .tar.gz, ...) or not.

All projects share one folder for them (`shared_folder`), so that each file is kept once. It lies next to the folder of the projects: Projects and
Sources in a folder called DEM-Tiler, wherever the user wants that, or projects and sources in the repository.

A source path can name a packed file (`sources/x.zip`) or a file inside one (`sources/x.zip/folder/y.shp`). Packed files are unpacked once, when a
stage needs them, and used again until the packed file changes: those in the shared folder into its `.unpacked` folder (once for all projects),
others into the project's interim `unpacked` folder. Reading straight out of one would
be very slow for big ones: a database or a raster needs to jump around in its file, and a packed file can only be read from the start."""
import json
import os
import shutil
import tarfile
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:          # Windows
    import msvcrt
    fcntl = None

ROOT = Path(__file__).resolve().parents[2]                     # repository folder
HOME = "DEM-Tiler"                                             # the folder with Projects and Sources in it
PACKED = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
VECTORS = {".shp", ".gpkg", ".geojson", ".json", ".fgb", ".gdb", ".kml", ".gml", ".sqlite"}
UNPACKED = ".unpacked"                                         # below the shared folder: packed sources unpacked, one copy for all projects
RASTERS = {".tif", ".tiff", ".img", ".hgt", ".dt0", ".dt1", ".dt2", ".bil", ".flt", ".asc", ".jp2", ".vrt"}


def _known(home):
    """The repository's folder the way it is written there: on Windows and macOS, dem-tiler and DEM-Tiler are the same one."""
    home = Path(home).resolve()
    try:
        return ROOT if home.samefile(ROOT) else home
    except OSError:                                            # not there yet
        return home


def home_folder(chosen):
    """The folder that holds Projects and Sources, for the place the user picked: DEM-Tiler in there, or that folder itself if it is one already."""
    chosen = _known(chosen)
    return chosen if chosen == ROOT or chosen.name.casefold() == HOME.casefold() else _known(chosen / HOME)


def projects_in(home):
    return home / ("projects" if home == ROOT else "Projects")


def sources_in(home):
    return home / ("sources" if home == ROOT else "Sources")


def home_of(project):
    """The folder of that kind a project lies in; None if it is somewhere else."""
    parent = Path(project).resolve().parent
    home = _known(parent.parent)
    return home if parent.name.casefold() == "projects" and (home == ROOT or home.name.casefold() == HOME.casefold()) else None


def shared_folder(project=None):
    """Where the downloads are: next to the project's own folder of projects, so a project finds its data whatever the app is set to. For projects
    somewhere else, and for none: in the folder DEM_TILER_STORAGE names (an environment variable the app sets, for its stages too), else in the
    repository. DEM_TILER_SOURCES goes before all that; the tests use it."""
    if fixed := os.environ.get("DEM_TILER_SOURCES"):
        return Path(fixed).resolve()
    home = project and home_of(project) or _known(os.environ.get("DEM_TILER_STORAGE") or ROOT)
    return sources_in(home).resolve()


def is_packed(path):
    return Path(path).name.lower().endswith(PACKED)


def split(path):
    """(packed file, path inside it; "" for the packed file itself), or (None, path) if the path goes through no packed file."""
    p = Path(path)
    for i in range(1, len(p.parts) + 1):
        head = Path(*p.parts[:i])
        if is_packed(head) and head.is_file():
            return head, "/".join(p.parts[i:])
    return None, p


def stamp(path):
    """(name, size, time) of what a path really depends on: the packed file it is in, named with the path inside; None if it is in none."""
    packed, inner = split(path)
    if packed is None:
        return None
    st = packed.stat()
    return packed.name + (f"/{inner}" if inner else ""), st.st_size, st.st_mtime_ns


def _members_ok(names):
    for n in names:
        p = n.replace("\\", "/")
        if p.startswith("/") or ".." in p.split("/") or ":" in p:
            raise SystemExit(f"a file in it has an odd name, so it isn't unpacked: {n}")


def _try_lock(f):
    try:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        return True
    except OSError:
        return False


@contextmanager
def try_lock(path):
    """True if nobody else has this lock: then it is ours until the end of the `with`. False right away otherwise. As for only_one, the system
    lets go of it when a process ends, and the file stays."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as f:
        yield _try_lock(f)


@contextmanager
def only_one(path, waiting):
    """One process at a time gets past this; `waiting` is called once if another one is there. The system lets go of the lock when a process ends,
    however it ends, so a stopped run blocks nobody. The (empty) file stays: deleting it could let two in."""
    with open(path, "a+b") as f:
        if not _try_lock(f):
            waiting()
            while not _try_lock(f):
                time.sleep(0.2)
        yield                                                  # closing the file lets go of the lock


def unpacked_in(packed, folder, shared=None):
    """The folder a packed file is unpacked below: for one in the shared folder, its place in the shared UNPACKED folder (one copy for all
    projects); for any other, `folder` (the project's own)."""
    if shared is not None:
        try:
            rel = Path(packed).resolve().relative_to(Path(shared).resolve())
        except ValueError:
            rel = None
        if rel and rel.parts[0] not in (UNPACKED, ".locks"):
            return Path(shared) / UNPACKED / rel.parent
    return None if folder is None else Path(folder)


def unpacked_copy(packed, shared):
    """[paths] of the shared unpacked copy of a packed file in the shared folder and its record and lock (those that are there)."""
    base = unpacked_in(packed, None, shared)
    if base is None:
        return []
    name = Path(packed).name
    return [p for p in (base / name, base / (name + ".json"), base / (name + ".lock"), base / (name + ".part")) if p.exists()]


def unpack(packed, folder, info=print, shared=None):
    """The folder `packed` is unpacked into, below `folder` (or the shared one, see `unpacked_in`); unpacked only if it isn't there yet or the
    packed file changed since. Stages that run at the same time, in any project, may need the same packed file: the first one unpacks it, the
    others wait."""
    packed, folder = Path(packed), unpacked_in(packed, folder, shared)
    target, record = folder / packed.name, folder / (packed.name + ".json")
    st = packed.stat()
    now = {"size": st.st_size, "time": st.st_mtime_ns}

    def ready():
        try:
            return target.is_dir() and json.loads(record.read_text(encoding="utf-8")) == now
        except (OSError, ValueError):
            return False

    if ready():
        return target
    folder.mkdir(parents=True, exist_ok=True)
    with only_one(folder / (packed.name + ".lock"), lambda: info(f"  waiting for another stage that is unpacking {packed.name}")):
        if not ready():
            _unpack(packed, target, st.st_size, info)
            record.write_text(json.dumps(now), encoding="utf-8")
    return target


def _unpack(packed, target, size, info):
    part, record = target.with_name(packed.name + ".part"), target.with_name(packed.name + ".json")
    record.unlink(missing_ok=True)
    shutil.rmtree(part, ignore_errors=True)
    shutil.rmtree(target, ignore_errors=True)
    part.mkdir()
    info(f"  unpacking {packed.name} ({size / 2**30:,.1f} GB), once: it is used again until it changes")
    try:
        if packed.name.lower().endswith(".zip"):
            with zipfile.ZipFile(packed) as z:
                _members_ok(z.namelist())
                z.extractall(part)
        else:
            with tarfile.open(packed) as t:
                _members_ok(t.getnames())
                t.extractall(part, filter="data")          # only plain files and folders, nothing outside `part`
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, OSError) as e:
        shutil.rmtree(part, ignore_errors=True)
        raise SystemExit(f"{packed} can't be unpacked ({e}): download it again")
    os.replace(part, target)


def data_files(folder, kinds):
    """Files of these kinds (suffixes) in a folder and its subfolders; a file geodatabase (.gdb) is a folder."""
    out = []
    for f in Path(folder).rglob("*"):
        if f.suffix.lower() in kinds and (f.is_file() or f.suffix.lower() == ".gdb") and ".gdb" not in {p.suffix.lower() for p in f.parents}:
            out.append(f)
    return sorted(out, key=lambda f: str(f).lower())


def local(path, folder, kinds=VECTORS, info=print, shared=None):
    """A path that can be opened: unpacks what it is in (into `folder`, or the shared one) where needed. A packed file named alone must hold one
    file of these kinds."""
    packed, inner = split(path)
    if packed is None:
        return str(path)
    root = unpack(packed, folder, info, shared)
    if inner:
        p = root / inner
        if not p.exists():
            raise SystemExit(f"{packed.name} holds no {inner}")
        return str(p)
    found = data_files(root, kinds)
    if len(found) == 1:
        return str(found[0])
    names = [f.relative_to(root).as_posix() for f in found]
    raise SystemExit(f"{packed.name} holds {'no' if not names else len(names)} files of the kind needed here"
                     + (f" ({', '.join(names[:6])}{', ...' if len(names) > 6 else ''}): name the one to use, as {packed.name}/{names[0]}" if names else ""))
