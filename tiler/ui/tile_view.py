"""The tile preview in the Generate tab: one tile in 3D, in its filament colours, before it is built. From above where 3D isn't possible.

All tiles are worked out when the tab is opened, a few side by side, and remembered until their files or settings change. Each has a process of its
own (tiler.core.tile_preview), which can be ended at once when a prep stage wants to replace the files it reads. Colours and vertical
exaggeration and height curve are put on here, so changing them shows at once, saved or not."""
import json
import tempfile
from pathlib import Path
from typing import NamedTuple

import numpy as np
from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QGraphicsItem, QHBoxLayout, QLabel, QPushButton, QStackedWidget, QVBoxLayout, QWidget

from tiler.core import tile_preview
from tiler.core.common import KEYS, LAYOUT
from tiler.core.config import PATH_KEYS, read_toml
from tiler.ui.prep_process import PrepProcess
from tiler.ui.preview import MapView, _stamp
from tiler.ui.project import FILES
from tiler.ui.solid import LINE_COLOUR, SHEET, SolidView

CACHE_BYTES = 2_000_000_000        # for the tiles remembered, of all projects opened; about 150 big ones
BIGGEST = tile_preview.MAX_PIXELS ** 2 * 6         # bytes of the biggest there can be
# Settings that change nothing about what is read: put on here, or not shown
NOT_READ = {"VERT_EXAG", "HEIGHT_CURVE","N_WORKERS", "BAMBU_TEMPLATE_3MF", "OUTPUT_FOLDER", "MARKS_ENABLED", "TEMPLATES_HEIGHT_MM", "OVERHANG_PATH", "TEMPLATES_BAMBU_TEMPLATE_3MF", *tile_preview.MATERIALS}
# Of those, what counts for the layout (number and arrow are cut through it) and the keys of the connectors (the templates have the size of the plates)
READ_FOR = {LAYOUT: {"OVERHANG_PATH", "MARKS_ENABLED"}, KEYS: {"OVERHANG_PATH", "BAMBU_TEMPLATE_3MF", "TEMPLATES_BAMBU_TEMPLATE_3MF"}}
# {setting that counts as it is in the window, saved or not: what it is when left out (a name: as that setting says)}
NOT_SAVED_YET = {"BULLNOSE_ENABLED": True, "MARK_ID_ENABLED": "MARKS_ENABLED", "MARK_ARROW_ENABLED": "MARKS_ENABLED", "HEIGHTS_FROM_LOWEST_LAND": False}
BACKGROUND = "#dcdcdc"             # not white, like glaciers and paper-white filament


class TileProcess(PrepProcess):
    module = "tiler.core.tile_preview"


class PictureItem(QGraphicsItem):
    """A big picture, also halved and halved again: drawn much smaller than it is, fine patterns would flicker."""

    def __init__(self, pixels, width_mm, height_mm):
        super().__init__()
        self.bounds = QRectF(0, 0, width_mm, height_mm)
        h, w = pixels.shape[:2]
        self.levels = [QImage(pixels.tobytes(), w, h, 4 * w, QImage.Format.Format_RGBA8888).convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)]
        while min(w, h) > 300:
            w, h = w // 2, h // 2
            self.levels.append(self.levels[-1].scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def boundingRect(self):
        return self.bounds

    def paint(self, painter, option, widget=None):
        on_screen = self.bounds.width() * painter.deviceTransform().m11()
        image = next((im for im in reversed(self.levels) if im.width() >= on_screen), self.levels[0])
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, image.width() > on_screen / 3)            # single pixels when zoomed far in
        painter.drawImage(self.bounds, image)


class Kept(NamedTuple):
    state: object                  # of what it was read from; None: work it out again next time
    tile: object                   # TilePicture or None
    error: str = ""

    @property
    def size(self):
        return sum(a.nbytes for a in self.tile if isinstance(a, np.ndarray)) if self.tile else 0


class TileView(QWidget):
    keys_name, waiting_text = "bowties", "Prep running: preview after it finishes."
    working = Signal()                                              # what works_on() or is_ready() says has changed

    def __init__(self, may_read, busy, at_once):
        """may_read(): False while the files are being replaced. busy(): True while tiles are being built, which needs the memory: then only the
        tile on screen is worked out. at_once(): how many tiles are worked out side by side; each takes 1 to 4 GB for some seconds."""
        super().__init__()
        self.may_read, self.busy, self.at_once = may_read, busy, at_once
        self.project, self.tag, self.label, self.look = None, None, "", None
        self.tile, self.error = None, ""                            # what is on screen, or why nothing is
        self._kept = {}                                             # {(project folder, tag): Kept}, the one used last at the end
        self._todo, self._runs = [], {}                             # tags still to do, {tag: its process}
        self._old = set()                                           # tags whose picture was out of date when the tab was opened, until the new one is there
        self._item = self._drawn = None
        self._bent_tile = None                                      # (tile, curve, the tile bent by it)

        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.view = MapView()
        self.view.setBackgroundBrush(QColor(BACKGROUND))
        palette = self.view.viewport().palette()
        palette.setColor(self.view.viewport().backgroundRole(), QColor(BACKGROUND))
        self.view.viewport().setPalette(palette)
        self.solid = SolidView(BACKGROUND)
        self.views = QStackedWidget()
        self.views.addWidget(self.view)
        self.views.addWidget(self.solid)
        self.fit_button = QPushButton("Zoom to fit")
        self.fit_button.clicked.connect(lambda: self.views.currentWidget().fit())
        line = QHBoxLayout()
        line.addWidget(self.text, 1)
        line.addWidget(self.fit_button)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.addLayout(line)
        column.addWidget(self.views, 1)
        self._soon = QTimer(self, singleShot=True, interval=30)     # one drawing for a row of changes
        self._soon.timeout.connect(self._draw)

    # ---------------------------------------------------------------- what to show
    def show_project(self, project, look):
        """look() -> ({setting of a colour: (r, g, b)}, vertical exaggeration, thickness of the layout in mm, height curve), as they are in the window now."""
        self.stop()
        self.project, self.look, self._old = project, look, set()
        self.show_tile(None)

    def show_tile(self, tag, label=""):
        """tag: the name of its file, or LAYOUT or KEYS; None: no tile. Shows what is remembered, also if that is out of date; works it out only if there is nothing."""
        if tag != self.tag:
            self.view.fitted = self.solid.fitted = True
        elif self.tile is not None or self.error:
            return
        self.tag, self.label = tag, label
        kept = self._kept.pop(self._key(tag), None) if tag else None
        if kept:
            self._kept[self._key(tag)] = kept                       # used last
        if tag in self._todo or tag and not kept and tag not in self._runs:
            self._todo = [tag] + [t for t in self._todo if t != tag]                # before the others
        self._show(kept)
        self.go_on()

    def update_all(self, tags):
        """Work out those of these tiles that aren't there yet, or whose files or settings have changed since."""
        states = {tag: self._state(tag) for tag in (None, *READ_FOR)}
        wanted = lambda tag: states[tag if tag in READ_FOR else None]
        for tag in [t for t, run in self._runs.items() if run.state != wanted(t)]:
            self._end_run(tag)
        self._todo = [t for t in tags if t not in self._runs and not ((kept := self._kept.get(self._key(t))) and kept.state == wanted(t))]
        self._todo.sort(key=lambda t: t != self.tag)                # the one on screen first
        self._old = {*self._todo, *self._runs}
        self.go_on()
        self.working.emit()

    def works_on(self, tag):
        return tag in self._runs

    def is_ready(self, tag):
        """Whether its picture is there and not waiting for a newer one."""
        kept = self._kept.get(self._key(tag)) if self.project else None
        return bool(kept and kept.tile) and tag not in self._old and tag not in self._runs

    def _key(self, tag):
        return str(self.project.folder), tag

    def redraw(self):
        """Colours or exaggeration may have changed."""
        if self.tile is not None and self.isVisible():
            self._soon.start()

    def _live(self):
        return {k: (bool(self.project.get(left_out)) if isinstance(left_out, str) else left_out) if (value := self.project.get(k)) is None else value
                for k, left_out in NOT_SAVED_YET.items()}

    def _state(self, tag):
        """Changes when the tiles have to be read again: the saved settings that count, and the files."""
        try:
            settings = read_toml(self.project.folder / FILES["project"]) | self._live()
            settings = {k: v for k, v in settings.items() if k not in NOT_READ or k in READ_FOR.get(tag, ())}
        except SystemExit as e:                                     # how the core reports bad settings
            return str(e)
        return repr(sorted(settings.items())), tuple(_stamp(Path(settings[k])) for k in PATH_KEYS if settings.get(k))

    # ---------------------------------------------------------------- reading
    def go_on(self):
        """Start the next ones, as many as may run."""
        while self._todo and len(self._runs) < self.at_once() and self.may_read():
            if self._todo[0] != self.tag and (self.busy() or not self._room()):
                break
            self._start(self._todo.pop(0))
        self._show_text()

    def _room(self):
        """Whether one more fits in next to the other tiles of this project: more would only push those out."""
        here = sum(k.size for (folder, *_), k in self._kept.items() if folder == str(self.project.folder))
        return here + (len(self._runs) + 1) * BIGGEST <= CACHE_BYTES

    def _start(self, tag):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        out = Path(folder.name) / "tile.npz"
        self._runs[tag] = p = self._process(tag, out)
        p.state, p.folder = self._state(tag), folder
        p.ended.connect(lambda ok: self._ended(tag, ok, out))
        p.start()
        self.working.emit()

    def _process(self, tag, out):
        return TileProcess(self.project.folder / FILES["project"], ["--tile", tag, "--out", str(out), "--with", json.dumps(self._live())], self)

    def _ended(self, tag, ok, out):
        run, tile, error = self._runs[tag], None, ""
        try:
            tile = tile_preview.load(out) if ok else None
        except (OSError, ValueError) as e:
            error = str(e)
        if tile is None:
            error = error or (run.output.strip().splitlines() or ["it ended without a word"])[-1]
        state = run.state if tile is not None and run.state == self._state(tag) else None        # else tried again next time: something changed meanwhile
        self._end_run(tag)
        self._keep(tag, Kept(state, tile, error))
        self.go_on()

    def _keep(self, tag, kept):
        key = self._key(tag)
        self._kept.pop(key, None)
        self._kept[key] = kept
        size = sum(k.size for k in self._kept.values())
        for old in list(self._kept):
            if size <= CACHE_BYTES:
                break
            if old not in (key, self.tag and self._key(self.tag)):
                size -= self._kept.pop(old).size
        self._old.discard(tag)
        if tag == self.tag:
            self._show(kept)
        self.working.emit()

    def _end_run(self, tag):
        run = self._runs.pop(tag)
        run.stop()
        run.deleteLater()
        run.folder.cleanup()
        self.working.emit()

    def stop(self):
        """Leave the files alone, at once. What is missing is done when the tab is opened again."""
        self._todo = []
        for tag in list(self._runs):
            self._end_run(tag)
        self._show_text()

    # ---------------------------------------------------------------- drawing
    def _remove_item(self):
        if self._item:
            self.view.scene().removeItem(self._item)
            self._item = None

    def _show(self, kept):
        self._remove_item()
        self._drawn = None
        self.tile, self.error = (kept.tile, kept.error) if kept else (None, "")
        if self.tile is None:
            self.solid.show_tile(None, None, 0)
        self._draw()
        self._show_text()

    def _draw(self):
        if self.tile is None:
            return
        look = colours, exaggeration, thickness, power = self.look()
        in_3d = self.solid.start()
        if self._drawn == look:
            pass
        elif in_3d:
            self.views.setCurrentWidget(self.solid)
            self.solid.show_tile(self._bent(power), colours, exaggeration, thickness)
            self._drawn = look
        else:
            self._remove_item()
            flat = self.tag in READ_FOR
            self._item = PictureItem(tile_preview.layout_picture(self.tile, SHEET, [round(255 * v) for v in LINE_COLOUR]) if flat else
                                     tile_preview.picture(self._bent(power), colours, exaggeration), *self.tile.size_mm)
            self.view.scene().addItem(self._item)
            self._drawn = look
            if self.view.extent != self._item.bounds:
                self.view.extent = self._item.bounds
            if self.view.fitted:
                self.view.fit()
        self._show_text()

    def _bent(self, power):
        """The tile on screen with its heights bent by HEIGHT_CURVE; the same object while the tile and the curve stay the same (a new one goes to the
        graphics card anew)."""
        if not isinstance(self.tile, tile_preview.TilePicture):
            return self.tile
        if self._bent_tile is None or self._bent_tile[0] is not self.tile or self._bent_tile[1] != power:
            self._bent_tile = self.tile, power, self.tile.bent(power)
        return self._bent_tile[2]

    def _show_text(self):
        coming = self.tag is not None and (self.tag in self._runs or self.tag in self._todo)
        name = "the layout" if self.tag == LAYOUT else f"the {self.keys_name}" if self.tag == KEYS else f"tile {self.label}"
        if not self.project or not self.tag:
            text = ""
        elif self.tile is not None and self._drawn and self.tag == KEYS:
            t = self.tile
            some = [f"{n} for the {what}, {mm:g} mm thick" for n, what, mm in ((t.tile_keys, "tiles", round(t.high_mm, 2)), (t.layout_keys, "layout", self._drawn[2])) if n]
            text = f"{self.keys_name.capitalize()}: {'; '.join(some)}; {t.plates} plate{'' if t.plates == 1 else 's'}" + (" (updating)" if coming else "")
        elif self.tile is not None and self._drawn and self.tag == LAYOUT:
            n = self.tile.sheets
            text = f"Layout: {n} sheet{'' if n == 1 else 's'}, {self._drawn[2]:g} mm thick" + ("" if self.solid.start() else ", top view, north up") + (" (updating)" if coming else "")
        elif self.tile is not None and self._drawn:
            w, h = self.tile.size_mm
            high = self._bent(self._drawn[3]).highest_mm(self._drawn[1])
            text = f"Tile {self.label}: {w:.0f} × {h:.0f} mm, " + ("" if self.solid.start() else "top view, north up, ") + (f"land ≤ {high:.1f} mm above sea" if high else "no land") + (
                " (updating)" if coming else "")
        elif not self.may_read():
            text = self.waiting_text
        elif coming:
            text = f"Rendering {name}..."
        else:
            text = f"{name[0].upper()}{name[1:]} can't be shown: {self.error}" if self.error else ""
        self.text.setText(text)
        self.fit_button.setEnabled(self.tile is not None)

    def showEvent(self, event):
        super().showEvent(event)
        self.redraw()
