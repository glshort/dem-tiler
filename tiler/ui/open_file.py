"""Opens layers in QGIS, or in whatever program the system uses for them."""
import os
import shutil
import sys
from pathlib import Path

from PySide6.QtCore import QProcess, QUrl
from PySide6.QtGui import QDesktopServices

KEY = "qgis"                       # the program's path in the app's settings


def find_qgis():
    """QGIS where it is usually installed (the newest one), or None."""
    if found := shutil.which("qgis"):
        return found
    places = {"win32": (os.environ.get("ProgramFiles", ""), "QGIS*/bin/qgis*.bat"), "darwin": ("/Applications", "QGIS*.app")}
    folder, pattern = places.get(sys.platform, ("", ""))
    if not folder:
        return None
    found = [p for p in Path(folder).glob(pattern) if p.stem in ("qgis", "qgis-ltr") or p.suffix == ".app"]
    return str(max(found, key=lambda p: [int(n) if n.isdigit() else 0 for n in p.as_posix().replace(".", " ").replace("/", " ").split()])) \
        if found else None


def qgis_program(settings):
    chosen = settings.value(KEY)
    return chosen if chosen and Path(chosen).exists() else find_qgis()


GEO = (".gpkg", ".tif", ".tiff", ".shp", ".geojson", ".vrt")   # what goes to QGIS; anything else (info.md, print.json) to the system's own program


def open_file(path, settings, under=()):
    """True if a program was started for it. `under`: layers QGIS opens first, below it (the first sets the project's projection);
    left out for any other program."""
    program = qgis_program(settings) if Path(path).suffix.lower() in GEO else None
    files = [str(p) for p in under if Path(p).is_file()] + [str(path)]
    if program and program.endswith(".app"):              # macOS: a folder, not a program
        return QProcess.startDetached("open", ["-a", program, *files])[0]
    if program:
        return QProcess.startDetached(program, files)[0]
    return QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
