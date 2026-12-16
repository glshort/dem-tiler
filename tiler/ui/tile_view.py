"""The tile preview in the Generate tab: one tile from above, in its filament colours and with its relief, before it is built.

The tile is worked out by a process of its own (tiler.core.tile_preview), which can be ended at once when a prep stage wants to replace the files
it reads. Colours and vertical exaggeration are put on here, so changing them shows at once, saved or not."""
import tempfile
from pathlib import Path

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QGraphicsItem, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from tiler.core import tile_preview
from tiler.core.config import PATH_KEYS, read_toml
from tiler.ui.prep_process import PrepProcess
from tiler.ui.preview import MapView, _stamp
from tiler.ui.project import FILES

KEPT = 4                           # tiles remembered, so going back to one is quick
# Settings that change nothing about what is read: put on here, or of no account from above
NOT_READ = {"VERT_EXAG", "N_WORKERS", "BAMBU_TEMPLATE_3MF", "OUTPUT_FOLDER", "MARKS_ENABLED", "MARK_FILAMENT", "MOUNT_HOLE_DIAMETER_MM", "MOUNT_HOLE_DEPTH_MM",
            "TEMPLATES_HEIGHT_MM", "MOUNT_POINTS_PATH", "BOWTIES_PATH", "OVERHANG_PATH", "TEMPLATES_BAMBU_TEMPLATE_3MF", *tile_preview.MATERIALS}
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


class TileView(QWidget):
    def __init__(self, may_read):
        """may_read(): False while the files are being replaced."""
        super().__init__()
        self.may_read = may_read
        self.project, self.tag, self.label, self.look = None, None, "", None
        self.tile, self.error = None, ""                            # what is on screen, or why nothing is
        self._kept = {}                                             # {(tag, state of what it was read from): TilePicture}
        self._key = self._run = self._folder = self._item = self._drawn = None       # _key: of the tile on screen, or of the error

        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.view = MapView()
        self.view.setBackgroundBrush(QColor(BACKGROUND))
        palette = self.view.viewport().palette()
        palette.setColor(self.view.viewport().backgroundRole(), QColor(BACKGROUND))
        self.view.viewport().setPalette(palette)
        self.fit_button = QPushButton("Zoom to fit")
        self.fit_button.clicked.connect(self.view.fit)
        line = QHBoxLayout()
        line.addWidget(self.text, 1)
        line.addWidget(self.fit_button)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.addLayout(line)
        column.addWidget(self.view, 1)
        self._soon = QTimer(self, singleShot=True, interval=30)     # one drawing for a row of changes
        self._soon.timeout.connect(self._draw)

    # ---------------------------------------------------------------- what to show
    def show_project(self, project, look):
        """look() -> ({setting of a colour: (r, g, b)}, vertical exaggeration), as they are in the window now."""
        self.stop()
        self.project, self.look, self.tag, self.label = project, look, None, ""
        self._kept.clear()
        self._clear()
        self._show_text()

    def show_tile(self, tag, label=""):
        """tag: the name of its file; None: no tile."""
        if tag != self.tag:
            self.stop()
            self.tag, self.label, self.view.fitted = tag, label, True
            self._clear()
        self.refresh()

    def refresh(self):
        """Read the tile if it isn't on screen yet, or its files or settings have changed. Cheap when nothing did."""
        if self.project and self.tag and self.isVisible() and self.may_read():
            key = self._state()
            if self._run and self._run.key != key:
                self.stop()
            if key != self._key and not self._run:
                if key in self._kept:
                    self._show(key, self._kept[key])
                else:
                    self._start(key)
            self.redraw()
        self._show_text()

    def redraw(self):
        """Colours or exaggeration may have changed."""
        if self.tile is not None and self.isVisible():
            self._soon.start()

    def _state(self):
        """Changes when the tile has to be read again: the saved settings that count, and the files."""
        try:
            settings = {k: v for k, v in read_toml(self.project.folder / FILES["project"]).items() if k not in NOT_READ}
        except SystemExit as e:                                     # how the core reports bad settings
            return self.tag, str(e)
        return self.tag, repr(sorted(settings.items())), tuple(_stamp(Path(settings[k])) for k in PATH_KEYS if settings.get(k))

    # ---------------------------------------------------------------- reading
    def _start(self, key):
        self._folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        out = Path(self._folder.name) / "tile.npz"
        self._run = p = TileProcess(self.project.folder / FILES["project"], ["--tile", self.tag, "--out", str(out)], self)
        p.key = key
        p.ended.connect(lambda ok: self._ended(ok, out))
        p.start()

    def _ended(self, ok, out):
        run, tile, error = self._run, None, ""
        try:
            tile = tile_preview.load(out) if ok else None
        except (OSError, ValueError) as e:
            error = str(e)
        if tile is None:
            error = error or (run.output.strip().splitlines() or ["it ended without a word"])[-1]
        self._end_run()
        if tile is not None:
            self._kept[run.key] = tile
            while len(self._kept) > KEPT:
                del self._kept[next(iter(self._kept))]
        self._show(run.key, tile, error)
        self.refresh()                                              # something may have changed meanwhile

    def _end_run(self):
        self._run.deleteLater()
        self._run = None
        self._folder.cleanup()

    def stop(self):
        """Leave the files alone, at once. The next refresh starts again."""
        if self._run:
            self._run.stop()
            self._end_run()

    # ---------------------------------------------------------------- drawing
    def _clear(self):
        self._key, self._drawn, self.tile, self.error = None, None, None, ""
        self._remove_item()

    def _remove_item(self):
        if self._item:
            self.view.scene().removeItem(self._item)
            self._item = None

    def _show(self, key, tile, error=""):
        self._clear()
        self._key, self.tile, self.error = key, tile, error
        if tile is not None:
            self._draw()
        self._show_text()

    def _draw(self):
        if self.tile is None:
            return
        colours, exaggeration = self.look()
        if self._drawn != (colours, exaggeration):
            self._remove_item()
            self._item = PictureItem(tile_preview.picture(self.tile, colours, exaggeration), *self.tile.size_mm)
            self.view.scene().addItem(self._item)
            self._drawn = colours, exaggeration
            if self.view.extent != self._item.bounds:
                self.view.extent = self._item.bounds
            if self.view.fitted:
                self.view.fit()
        self._show_text()

    def _show_text(self):
        if not self.project or not self.tag:
            text = "Pick a tile in the list or on the map to see what it will look like." if self.project else ""
        elif self._run:
            text = f"Working out tile {self.label}..."
        elif not self.may_read() and self.tile is None:
            text = "The prep stages are running: the tile is shown once they are done."
        elif self.error:
            text = f"Tile {self.label} can't be shown: {self.error}"
        elif self.tile is not None and self._drawn:
            w, h = self.tile.size_mm
            high = self.tile.highest_mm(self._drawn[1])
            text = f"Tile {self.label}: {w:.0f} x {h:.0f} mm, north up, " + (f"land up to {high:.1f} mm above the sea" if high else "no land")
        else:
            text = ""
        self.text.setText(text)
        self.fit_button.setEnabled(self.tile is not None)

    # ---------------------------------------------------------------- window
    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow() and self.isVisible():
            self.refresh()                                          # back from QGIS, maybe with a changed file
