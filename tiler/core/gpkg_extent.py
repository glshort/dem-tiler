"""Extents in a GeoPackage's own table (gpkg_contents), with the standard library only (the app uses it too).

An empty layer has no extent there. QGIS then has nothing to zoom to or to work out the view from, and opened alone it complains
about the projection. An edits file starts with two empty layers, so they are given the extent of the map."""
import sqlite3
from contextlib import closing
from pathlib import Path


def extent(path):
    """(min_x, min_y, max_x, max_y) of all layers in `path` that have one, or None."""
    if not Path(path).is_file():
        return None
    try:
        with closing(sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)) as c:     # closed: Windows can't move an open file
            rows = c.execute("select min_x, min_y, max_x, max_y from gpkg_contents where min_x is not null").fetchall()
    except sqlite3.Error:
        return None
    if not rows:
        return None
    return (min(r[0] for r in rows), min(r[1] for r in rows), max(r[2] for r in rows), max(r[3] for r in rows))


def give_extent(path, bounds):
    """Writes `bounds` as the extent of every layer of `path` that has none. Only the metadata changes, never a shape. True if
    anything was written."""
    if not bounds or not Path(path).is_file():
        return False
    try:
        with closing(sqlite3.connect(str(path))) as c, c:            # closed, and committed
            n = c.execute("update gpkg_contents set min_x = ?, min_y = ?, max_x = ?, max_y = ? where min_x is null",
                          tuple(float(b) for b in bounds)).rowcount
    except sqlite3.Error:             # locked (open elsewhere) or not a GeoPackage: leave it as it is
        return False
    return n > 0
