"""Source files kept as they were downloaded: packed (.zip, .tar.gz, ...) or not.

A source path can name a packed file (`sources/x.zip`) or a file inside one (`sources/x.zip/folder/y.shp`). Packed files are unpacked once, when a
stage needs them, into the interim folder's `unpacked` folder, and used again until the packed file changes. Reading straight out of one would
be very slow for big ones: a database or a raster needs to jump around in its file, and a packed file can only be read from the start."""
import json
import os
import shutil
import tarfile
import zipfile
from pathlib import Path

PACKED = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
VECTORS = {".shp", ".gpkg", ".geojson", ".json", ".fgb", ".gdb", ".kml", ".gml", ".sqlite"}
RASTERS = {".tif", ".tiff", ".img", ".hgt", ".dt0", ".dt1", ".dt2", ".bil", ".flt", ".asc", ".jp2", ".vrt"}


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


def unpack(packed, folder, info=print):
    """The folder `packed` is unpacked into, below `folder`; unpacked only if it isn't there yet or the packed file changed since."""
    packed, folder = Path(packed), Path(folder)
    target, record = folder / packed.name, folder / (packed.name + ".json")
    st = packed.stat()
    now = {"size": st.st_size, "time": st.st_mtime_ns}
    try:
        if target.is_dir() and json.loads(record.read_text(encoding="utf-8")) == now:
            return target
    except (OSError, ValueError):
        pass
    part = folder / (packed.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    shutil.rmtree(target, ignore_errors=True)
    record.unlink(missing_ok=True)
    part.mkdir(parents=True)
    info(f"  unpacking {packed.name} ({st.st_size / 2**30:,.1f} GB), once: it is used again until it changes")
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
    record.write_text(json.dumps(now), encoding="utf-8")
    return target


def data_files(folder, kinds):
    """Files of these kinds (suffixes) in a folder and its subfolders; a file geodatabase (.gdb) is a folder."""
    out = []
    for f in Path(folder).rglob("*"):
        if f.suffix.lower() in kinds and (f.is_file() or f.suffix.lower() == ".gdb") and ".gdb" not in {p.suffix.lower() for p in f.parents}:
            out.append(f)
    return sorted(out, key=lambda f: str(f).lower())


def local(path, folder, kinds=VECTORS, info=print):
    """A path that can be opened: unpacks what it is in (into `folder`) where needed. A packed file named alone must hold one file of these kinds."""
    packed, inner = split(path)
    if packed is None:
        return str(path)
    root = unpack(packed, folder, info)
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
