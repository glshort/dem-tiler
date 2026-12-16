"""The map in the Prep and Generate tabs: the layers the tiler will use, each one switched on and off with a checkbox.

Layers are read in a thread, simplified to what can be seen, and only once they are switched on. Nothing here changes a file."""
import os
import shutil
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path
from typing import NamedTuple

import geopandas as gpd
import numpy as np
import rasterio
import shapely
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QMouseEvent, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import (QApplication, QCheckBox, QGraphicsItem, QGraphicsPathItem, QGraphicsPixmapItem, QGraphicsScene, QGraphicsView,
                               QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget)
from rasterio.enums import Resampling
from rasterio.vrt import WarpedVRT

from tiler.core.common import parse_crs, tile_id_column, tile_label, tile_tags
from tiler.core.config import load_config
from tiler.core.layout import check_grid
from tiler.ui.project import FILES

# Every layer is simplified on its own, so shared edges only meet as well as this allows. Layers with few points are drawn exactly; others in the
# finest of these steps (parts of the layer's longer side) that leaves few enough points to draw quickly
EXACT_POINTS, MAX_POINTS, DETAIL = 150_000, 400_000, (200_000, 50_000, 5_000)
RASTER_PIXELS = 1600
RELIEF = 75                        # how strong light and shadow can get, of 127: the colours stay recognisable on the steepest slopes
# Filled layers are drawn in blocks: the time Qt takes grows much faster than the number of points in a shape, and blocks out of sight are skipped.
# A block is halved until it has this few points or is this small; blocks overlap a little, or hairlines would show between them (parts of the
# layer's longer side)
BLOCK_POINTS, BLOCK_MIN, BLOCK_OVERLAP = 4_000, 1 / 40, 1 / 500


class Layer(NamedTuple):
    name: str                      # like the prep stage
    key: str                       # the setting in project.toml with the file the tiler uses
    label: str
    fill: str = ""
    line: str = ""
    shown: bool = False            # at the start
    opacity: float = 1.0           # so overlaps and what is below show


LAYERS = (                         # from the bottom up
    Layer("ocean_border", "OCEAN_PATH", "Ocean border", "#cfe3ee", "#1f5f99", True),
    Layer("land_mask", "LAND_MASK_PATH", "Land", "#c9bfa5", shown=True, opacity=0.75),
    Layer("unmapped", "UNMAPPED_PATH", "Unmapped land", "#a3a3a3", shown=True, opacity=0.7),
    Layer("all_veg", "ALL_VEG_PATH", "All vegetation", "#a9c98a", opacity=0.7),
    Layer("crops", "CROPS_PATH", "Cropland", "#d9c27a", opacity=0.7),
    Layer("forest", "FOREST_PATH", "Forest", "#4f8a4c", opacity=0.65),
    Layer("ice", "SURFACE_ICE_PATH", "Glaciers", "#ffffff", opacity=0.85),
    Layer("water", "SURFACE_WATER_PATH", "Surface water", "#3f8fd0", opacity=0.85),
    Layer("dem", "DEM_PATH", "Terrain"),                            # light and shadow on the colours below, see TerrainItem
    Layer("tile_grid", "GRID_PATH", "Tile grid", "", "#4a4a4a", True),
    Layer("layout_border", "OVERHANG_PATH", "Layout border", "", "#b3541e"),
    Layer("mount_points", "MOUNT_POINTS_PATH", "Mounting holes", "#c2188f", shown=True),
)
# Worked out with the tile grid, not read from a file of their own; grey while they are switched off in the Generate tab
BOWTIES, BOWTIES_OFF = Layer("bowties", "", "Bow-ties", "#000000", shown=True), "#8a8a8a"
TILE_PENS = {None: ("#4a4a4a", 1.5), True: ("#1f8f43", 1.5), False: ("#d32020", 3.0)}    # fits the printer: not known, yes, no. The last is on top
# in the Generate tab: what a tile looks like by its state, and the outline of the ticked ones
TILE_FILLS = {"current": "#2e9e4f", "empty": "#8a8a8a", "refit": "#2e9e4f", "outdated": "#e0a100", "failed": "#d32020", "running": "#2f7fd6"}
TICKED = ("#1245a8", 3.5)


# ---------------------------------------------------------------- reading (in the thread)
def _path(polygons):
    """Polygons -> one painter path. y is turned around: on screen it grows downwards."""
    out = QPainterPath()
    out.setFillRule(Qt.FillRule.WindingFill)
    for p in polygons:
        for ring in (p.exterior, *p.interiors):
            c = shapely.get_coordinates(ring)
            out.addPolygon(QPolygonF([QPointF(x, -y) for x, y in c.tolist()]))
    return out


def _polygons(shapes):
    p = shapely.get_parts(shapely.get_parts(shapes))                 # twice: a collection can hold multipolygons
    return p[(shapely.get_type_id(p) == 3) & ~shapely.is_empty(p)]


def _blocks(polygons, x, y, side, least, overlap):
    """The polygons cut into the blocks of the square at x, y: one array of polygons for each block that has any."""
    if not len(polygons):
        return
    if side / 2 < least or shapely.get_num_coordinates(polygons).sum() <= BLOCK_POINTS:
        yield polygons
        return
    half, b = side / 2, shapely.bounds(polygons)
    for x0, y0 in ((x, y), (x + half, y), (x, y + half), (x + half, y + half)):
        r = x0 - overlap, y0 - overlap, x0 + half + overlap, y0 + half + overlap
        near = (b[:, 0] < r[2]) & (b[:, 2] > r[0]) & (b[:, 1] < r[3]) & (b[:, 3] > r[1])
        yield from _blocks(_polygons(shapely.clip_by_rect(polygons[near], *r)), x0, y0, half, least, overlap)


def _simplified(shapes, size):
    points = shapely.get_num_coordinates(shapes).sum()
    if points <= EXACT_POINTS:
        return _polygons(shapes)
    for steps in DETAIL[int(points > 5 * MAX_POINTS):]:                  # a big layer never gets away with the finest one, and trying takes seconds
        out = _polygons(shapely.simplify(shapes, size / steps, preserve_topology=False))
        if shapely.get_num_coordinates(out).sum() <= MAX_POINTS:
            break
    return out


def _features(path, crs):
    gdf = gpd.read_file(path)
    if gdf.crs is None:
        raise ValueError("the file has no projection")
    gdf = gdf.to_crs(crs)
    return gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty]


def read_vector(path, crs, whole=False):
    """[painter path of each block] of a polygon file. whole: one block, for layers with an outline, which would show the cuts."""
    good = _features(path, crs)
    if good.empty:
        return []
    x0, y0, x1, y1 = good.total_bounds
    size = max(x1 - x0, y1 - y0)
    parts = _simplified(np.asarray(good.geometry.values), size)
    if whole:
        blocks = [parts]
    else:
        bad = ~shapely.is_valid(parts)                               # after simplifying; cutting needs valid ones
        blocks = _blocks(_polygons(np.where(bad, shapely.make_valid(parts), parts)), x0, y0, size, size * BLOCK_MIN, size * BLOCK_OVERLAP)
    return [_path(shapely.normalize(b)) for b in blocks]             # outer and inner rings the opposite way round, so holes stay open


class Tile(NamedTuple):
    path: QPainterPath
    at: tuple                      # where its name goes
    label: str
    fits: bool | None = None       # the printer; None = not known, or a cell the tiler leaves out
    why_not: str = ""
    tag: str = ""                  # the name of its file


class Grid(NamedTuple):
    tiles: list
    connectors: list               # painter path of each bow-tie connector, as big as it will be
    connected: bool                # they are switched on
    unconnected: list              # (label, label) of neighbours without one
    unchecked: str                 # why it isn't known what fits
    fits_why: tuple | None = None  # for the next check, see check_grid


def read_grid(path, crs, id_field=None, settings=None, ocean=None, holes=None, fits_why=None):
    """The tile grid, checked by the tiler's own rules if the project's settings file and the ocean border are given. holes: the mounting
    holes, which the connectors keep clear of. fits_why: from the last check, if only the holes have changed since."""
    good = _features(path, crs)
    column = tile_id_column([c for c in good.columns if c != good.geometry.name], id_field)
    labels = {i: tile_label(None if column is None else good.at[i, column], i) for i in good.index}
    tags, _ = tile_tags(labels)
    check, on, unchecked = None, False, "" if ocean else "there is no ocean border yet"
    if ocean and len(good):
        try:
            cfg = load_config(settings, OCEAN_PATH=str(ocean), GRID_PATH=str(path), MOUNT_POINTS_PATH=holes and str(holes))
            check, on = check_grid(cfg, good, ocean, fits_why), cfg.DOVETAIL_ENABLED
        except (Exception, SystemExit) as e:                         # the core reports bad settings with SystemExit
            unchecked = str(e) or type(e).__name__
    tiles = []
    for i, g in good.geometry.items():
        at = g.centroid if g.contains(g.centroid) else g.representative_point()
        tiles.append(Tile(_path(_polygons([g])), (at.x, -at.y), labels[i], check and check.fits[i], check.why.get(i, "") if check else "", tags[i]))
    return Grid(tiles, [_path([p]) for p in check.connectors] if check else [], on,
                [(labels[a], labels[b]) for a, b in check.unconnected] if check else [], unchecked,
                (check.fits, check.why) if check else None)


def read_holes(path, crs, settings=None, ocean=None):
    """([(x, y)], their radius on the map; 0 = not known without the project's settings and the ocean border)"""
    points = shapely.get_parts(np.asarray(_features(path, crs).geometry.values, dtype=object))
    points = points[shapely.get_type_id(points) == 0]
    radius = 0.0
    if ocean:
        try:
            cfg = load_config(settings, OCEAN_PATH=str(ocean))
            radius = cfg.MOUNT_HOLE_DIAMETER_MM / 2 * cfg.MM_TO_M
        except (Exception, SystemExit):                              # the grid's check says what is wrong
            pass
    return [(x, -y) for x, y in shapely.get_coordinates(points).tolist()], radius


def read_terrain(path, crs):
    """(shaded relief as an image, its rectangle); see-through where there is no data and at sea (0 m). Flat ground is middle grey, which leaves
    the colours below as they are; slopes are lighter or darker."""
    with rasterio.open(path) as raw, WarpedVRT(raw, crs=crs) as src:
        k = max(1.0, max(src.width, src.height) / RASTER_PIXELS)
        shape = max(1, round(src.height / k)), max(1, round(src.width / k))
        z = src.read(1, out_shape=shape, resampling=Resampling.average, masked=True)
        b = src.bounds
    known = ~np.ma.getmaskarray(z) & (z.filled(0) != 0)
    z = z.filled(0).astype("float64")
    cell_y, cell_x = (b.top - b.bottom) / shape[0], (b.right - b.left) / shape[1]
    if min(shape) < 2:
        raise ValueError("the raster is too small to show")
    dy, dx = np.gradient(z, cell_y, cell_x)                          # rows run south
    steep = np.percentile(np.hypot(dx, dy)[known], 90) if known.any() else 0
    strength = 1.0 / steep if steep > 0 else 1.0                     # the same contrast on a flat map as in the mountains
    nx, ny = -dx * strength, dy * strength
    light = (-nx + ny + 1.4) / (np.sqrt(nx ** 2 + ny ** 2 + 1) * np.sqrt(1 + 1 + 1.4 ** 2))     # from the north-west
    flat = 1.4 / np.sqrt(1 + 1 + 1.4 ** 2)
    grey = (128 + RELIEF * np.tanh(2 * (light - flat))).astype("uint8")
    rgba = np.dstack([grey, grey, grey, np.where(known, 255, 0).astype("uint8")])
    image = QImage(rgba.tobytes(), shape[1], shape[0], 4 * shape[1], QImage.Format.Format_RGBA8888).copy()
    return image, QRectF(b.left, -b.top, b.right - b.left, b.top - b.bottom)


def _stamp(path):
    """Changes when the file does; also what QGIS keeps next to a gpkg that is open there."""
    out = []
    for p in (path, Path(f"{path}-wal")):
        try:
            s = p.stat()
            out.append((s.st_mtime_ns, s.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


def _swatch(layer, state="", angle=0):
    """The square next to a layer's name: its colour; only the outline while its stage waits for its turn, a turning arc while it runs."""
    colour = QColor(layer.fill or layer.line or "#8a8a8a")
    pixmap = QPixmap(12, 12)
    pixmap.fill(Qt.GlobalColor.transparent if state else colour)
    painter = QPainter(pixmap)
    if not state:
        painter.setPen(QColor("#9a9a9a"))                           # white glaciers on a white window
        painter.drawRect(0, 0, 11, 11)
    else:
        if state == "running":
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor("#2f7fd6"), 2))
            painter.drawArc(2, 2, 8, 8, -angle * 16, 270 * 16)
        else:
            painter.setPen(QPen(colour, 2))
            painter.drawRect(1, 1, 10, 10)
    painter.end()
    return pixmap


# ---------------------------------------------------------------- map
class ShapeItem(QGraphicsItem):
    """A layer of polygons; draws only the blocks in sight."""

    def __init__(self, blocks, brush, pen, opacity=1.0):
        super().__init__()
        self.opacity_ = opacity                                     # not Qt's own: that works block by block, and their overlaps would show
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemUsesExtendedStyleOption)            # for exposedRect
        self.blocks = [(path.boundingRect(), path) for path in blocks]
        self.brush, self.pen = brush, pen
        self.bounds = QRectF()
        for rect, _path_ in self.blocks:
            self.bounds = self.bounds.united(rect)

    def boundingRect(self):
        return self.bounds

    def paint(self, painter, option, widget=None):
        edge = 2 / painter.worldTransform().m11()                   # lines and smooth edges reach a little outside
        rects = [option.exposedRect]
        if widget is not None and widget.parent().exposed:          # the strips a drag uncovers; exposedRect is the rectangle around them all
            to_item = painter.worldTransform().inverted()[0]
            rects = [to_item.mapRect(r) for r in widget.parent().exposed]
        seen = [r.adjusted(-edge, -edge, edge, edge) for r in rects]
        blocks = [path for rect, path in self.blocks if any(rect.intersects(r) for r in seen)]
        if self.opacity_ == 1:
            self._draw(painter, blocks)
        elif blocks:                                                # the whole layer in a picture first, pixel for pixel as on screen
            to_pixels = painter.deviceTransform()
            area = to_pixels.mapRect(option.exposedRect).toAlignedRect()
            image = QImage(area.size(), QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(Qt.GlobalColor.transparent)
            inner = QPainter(image)
            inner.setRenderHints(painter.renderHints())
            inner.setTransform(to_pixels * QTransform.fromTranslate(-area.x(), -area.y()))
            self._draw(inner, blocks)
            inner.end()
            rest = painter.worldTransform().inverted()[0] * to_pixels           # what Qt still does after the painter's own transform
            painter.setWorldTransform(QTransform.fromTranslate(area.x(), area.y()) * rest.inverted()[0])
            painter.setOpacity(self.opacity_)
            painter.drawImage(0, 0, image)

    def _draw(self, painter, blocks):
        painter.setBrush(self.brush)
        painter.setPen(self.pen)
        for path in blocks:
            painter.drawPath(path)


class NameItem(QGraphicsItem):
    """A tile's name: black with a white edge, to be read on any layer. The same size at every zoom, centred on its place."""

    def __init__(self, text, parent):
        super().__init__(parent)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        font = QFont(QApplication.font())
        font.setBold(True)
        self.path = QPainterPath()
        self.path.setFillRule(Qt.FillRule.WindingFill)
        self.path.addText(0, 0, font, text)
        self.path.translate(-self.path.boundingRect().center())

    def boundingRect(self):
        return self.path.boundingRect().adjusted(-3, -3, 3, 3)

    def paint(self, painter, option, widget=None):
        edge = QPen(QColor("#ffffff"), 4)
        edge.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.strokePath(self.path, edge)
        painter.fillPath(self.path, QColor("#000000"))


class GridItem(ShapeItem):
    """The tiles, each outlined by whether it fits the printer, with their names."""

    def __init__(self, grid):
        tiles = sorted(grid.tiles, key=lambda t: list(TILE_PENS).index(t.fits))            # a shared edge is red if one of the two doesn't fit
        super().__init__([t.path for t in tiles], QBrush(Qt.BrushStyle.NoBrush), None)
        self.grid, self.pens = grid, []
        for t in tiles:
            colour, width = TILE_PENS[t.fits]
            self.pens.append((t.path, QPen(QColor(colour), width)))
            self.pens[-1][1].setCosmetic(True)                      # as thick at every zoom
        for t in grid.tiles:
            label = NameItem(t.label, self)
            label.setPos(*t.at)
            label.setToolTip(t.why_not)
        self.marks = None

    def mark(self, marks):
        """marks: {tag: (state, ticked)} to show the tiles as the Generate tab needs them; None: whether they fit the printer."""
        if marks != self.marks:
            self.marks = marks
            self.update()

    def _draw(self, painter, blocks):
        seen = [(path, pen) for path, pen in self.pens if any(path is b for b in blocks)]
        if self.marks is not None:
            tag_of = {id(t.path): t.tag for t in self.grid.tiles}
            state = {id(path): self.marks.get(tag_of[id(path)], ("", False)) for path, _ in seen}
            painter.setPen(Qt.PenStyle.NoPen)
            for path, _ in seen:
                if fill := TILE_FILLS.get(state[id(path)][0]):
                    colour = QColor(fill)
                    colour.setAlphaF(0.45)
                    painter.setBrush(colour)
                    painter.drawPath(path)
            ticked = QPen(QColor(TICKED[0]), TICKED[1])
            ticked.setCosmetic(True)
            seen = [s for s in seen if not state[id(s[0])][1]] + [(path, ticked) for path, _ in seen if state[id(path)][1]]       # on top
        painter.setBrush(self.brush)
        for path, pen in seen:
            painter.setPen(pen)
            painter.drawPath(path)


class BowtiesItem(QGraphicsPathItem):
    """The connectors between the tiles, to scale."""

    def __init__(self, paths):
        super().__init__()
        self.marks = [QGraphicsPathItem(path, self) for path in paths]

    def set_used(self, used):
        """used: they are switched on, so the tiles will have them."""
        pen = QPen(QColor(BOWTIES.fill if used else BOWTIES_OFF), 1)
        pen.setCosmetic(True)
        for mark in self.marks:
            mark.setPen(pen)
            mark.setToolTip("Bow-tie connector" if used else "Bow-tie connector: switched off in the Generate tab")


class HolesItem(QGraphicsItem):
    """The mounting holes, to scale, but never too small to see."""
    LEAST = 3.0                                                     # radius on screen

    def __init__(self, places, radius, colour):
        super().__init__()
        self.places, self.radius, self.colour = [QPointF(x, y) for x, y in places], radius, QColor(colour)
        self.bounds = QPolygonF(self.places).boundingRect()
        room = radius + 0.03 * max(self.bounds.width(), self.bounds.height())           # for the small ones, on a map seen whole
        self.bounds.adjust(-room, -room, room, room)

    def boundingRect(self):
        return self.bounds

    def paint(self, painter, option, widget=None):
        radius = max(self.radius, self.LEAST / painter.worldTransform().m11())
        pen = QPen(QColor("#ffffff"), 1)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(self.colour)
        for p in self.places:
            painter.drawEllipse(p, radius, radius)


class TerrainItem(QGraphicsPixmapItem):
    """The shaded relief, laid over the other layers as light and shadow."""

    def paint(self, painter, option, widget=None):
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_HardLight)
        super().paint(painter, option, widget)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)


class MapView(QGraphicsView):
    """Drag to move, wheel to zoom."""
    resized = Signal()
    clicked = Signal(QPointF)                                       # a place on the map; not at the end of a drag

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))                         # a view doesn't keep its scene alive by itself
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setBackgroundBrush(QColor("#ffffff"))
        palette = self.viewport().palette()                         # Qt first fills with this one, and the background above can end a pixel short of it:
        palette.setColor(self.viewport().backgroundRole(), QColor("#ffffff"))                    # in the window's dark grey that left lines
        self.viewport().setPalette(palette)
        self.setMinimumHeight(140)
        self.extent, self.fitted, self._grip, self._moved = QRectF(), True, QPointF(), False
        self.exposed = []                                           # what is being painted, for the layers

    def fit(self):
        self.fitted = True
        if not self.extent.isEmpty():
            e = self.extent
            self.setSceneRect(e.adjusted(-e.width(), -e.height(), e.width(), e.height()))       # room to move around
            self.fitInView(e.adjusted(-e.width() * 0.02, -e.height() * 0.02, e.width() * 0.02, e.height() * 0.02), Qt.AspectRatioMode.KeepAspectRatio)

    def paintEvent(self, event):
        self.exposed = [QRectF(r) for r in event.region()]
        super().paintEvent(event)
        self.exposed = []

    def wheelEvent(self, event):
        steps = event.angleDelta().y() / 120
        if not steps or self.extent.isEmpty():
            return
        whole = min(self.viewport().width() / self.extent.width(), self.viewport().height() / self.extent.height())
        now = self.transform().m11()
        factor = min(max(now * 1.25 ** steps, whole / 2), whole * 200) / now
        self.fitted = False
        self.scale(factor, factor)

    def mousePressEvent(self, event):
        self.fitted, self._grip, self._moved = False, event.position(), False
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and not self._moved:
            self.clicked.emit(self.mapToScene(event.position().toPoint()))

    def mouseMoveEvent(self, event):
        """On a screen scaled to 150% the map is moved by an even number of points at a time, and so on: whole pixels. Then Qt moves the picture and
        draws only what is new; by half a pixel it would have to draw everything again."""
        if (event.position() - self._grip).manhattanLength() >= QApplication.startDragDistance():
            self._moved = True
        step = Fraction(self.devicePixelRatioF()).limit_denominator(4).denominator
        if event.buttons() & Qt.MouseButton.LeftButton and step > 1:
            d = event.position() - self._grip
            at = self._grip + QPointF(round(d.x() / step) * step, round(d.y() / step) * step)
            event = QMouseEvent(event.type(), at, event.globalPosition(), event.button(), event.buttons(), event.modifiers())
        super().mouseMoveEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resized.emit()
        if self.fitted:                                             # keeps showing everything until the user zooms or moves
            self.fit()


class Preview(QWidget):
    loaded = Signal(object, object, str)                            # (job, result, error) from the thread
    grid_checked = Signal()                                         # what `grid` says has changed
    picked = Signal(str)                                            # a tile that was clicked on, by the name of its file

    def __init__(self):
        super().__init__()
        self.project, self.crs, self.interim = None, None, None
        self.items, self.jobs, self.errors = {}, {}, {}             # by layer name; job = what the layer on screen was read from
        self.to_make, self.making = set(), set()                    # stages of the run that aren't finished; those running now
        self.bowties = None                                         # their item; comes and goes with the tile grid's
        self._angle, self._spin = 0, QTimer(self, interval=80)
        self._spin.timeout.connect(self._turn)
        self._pool = ThreadPoolExecutor(1)
        self._copying = threading.Lock()
        self._fits_why = None, None                                 # (all it depends on, what the last check of the grid found); for the thread
        self.loaded.connect(self._loaded)

        self.view = MapView()
        self.view.clicked.connect(self._clicked)
        self.marks = None                                           # see mark_tiles
        self.boxes = {}
        # two short rows: what is on at the start, then the rest
        rows = [QHBoxLayout(), QHBoxLayout()]
        for layer in sorted(LAYERS, key=lambda la: not la.shown):
            box = self.boxes[layer.name] = QCheckBox(layer.label)
            box.setIcon(_swatch(layer))
            box.setChecked(layer.shown)
            box.toggled.connect(lambda _on: self.refresh())
            rows[0 if layer.shown else 1].addWidget(box)
        box = self.boxes[BOWTIES.name] = QCheckBox(BOWTIES.label)
        box.setIcon(_swatch(BOWTIES))
        box.setChecked(BOWTIES.shown)
        box.toggled.connect(lambda _on: self._show_bowties())
        rows[0].addWidget(box)
        self.fit_button = QPushButton("Zoom to fit")
        self.fit_button.clicked.connect(self.view.fit)
        for row in rows:
            row.addStretch(1)
        rows[0].addWidget(self.fit_button)
        self.note = QLabel(self.view)                               # over the map's lower edge: below it, the map would jump whenever it comes or goes
        self.note.setWordWrap(True)
        self.note.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.note.setStyleSheet("background: rgba(255, 255, 255, 215); color: #202020; padding: 3px 6px;")
        self.note.hide()
        self.view.resized.connect(self._place_note)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        for row in rows:
            column.addLayout(row)
        column.addWidget(self.view, 1)

    # ---------------------------------------------------------------- what to show
    def show_project(self, project):
        self.project = project
        self.view.fitted = True
        self.to_make, self.making = set(), set()
        for layer in LAYERS:
            self._drop(layer.name)
        self.refresh()

    def refresh(self):
        """Read what is switched on and not on screen yet, or changed since. Cheap when nothing did."""
        if self.project is None:
            self.crs = None
        else:
            try:
                self.crs = parse_crs(self.project.get("CRS")).to_wkt() if self.project.get("CRS") else None
            except SystemExit:                                      # how the core reports a bad setting
                self.crs = None
            self.interim = self.project.to_path(self.project.get("INTERIM_FOLDER", "interim", "prep") if self.project.has("prep") else "interim").resolve()
        for layer in LAYERS:
            box, path = self.boxes[layer.name], self._file(layer)
            there = path is not None and path.is_file()
            state = self._state(layer)
            box.setEnabled(there or bool(state))
            box.setToolTip({"running": "Being made now", "waiting": "Will be made in this run"}.get(state) or
                           (str(path) if there else "Not made yet" if path else "Not used in this project"))
            box.setIcon(_swatch(layer, state, self._angle))
            if not there or self.crs is None:
                self._drop(layer.name)
                continue
            job = (layer, path, self.crs, _stamp(path), self._to_check_with() if layer.name in ("tile_grid", "mount_points") else None)
            if self.jobs.get(layer.name) != job:
                if (box.isChecked() or layer.name == "tile_grid") and self.isVisible() and not state:    # the grid: for the warning in the list
                    self.jobs[layer.name] = job
                    self.errors.pop(layer.name, None)
                    self._pool.submit(self._read, job)
            if layer.name in self.items:
                self.items[layer.name].setVisible(box.isChecked() and not state)
        self._show_bowties()
        self._show_note()

    def _show_bowties(self):
        """By their own checkbox, with or without the grid's lines. Grey if they are switched off, also when that isn't saved yet."""
        box, there = self.boxes[BOWTIES.name], self.bowties is not None and bool(self.bowties.marks)
        used = bool(self.project and self.project.get("DOVETAIL_ENABLED"))
        box.setEnabled(there)
        box.setToolTip("Nothing to show: they are worked out from the tile grid and the ocean border" if not there else
                       "Where the tiles are joined" if used else "Where they would go: they are switched off in the Generate tab")
        if self.bowties is not None:
            grid = next(la for la in LAYERS if la.name == "tile_grid")
            self.bowties.set_used(used)
            self.bowties.setVisible(box.isChecked() and not self._state(grid))

    def _remove_item(self, name):
        if name in self.items:
            self.view.scene().removeItem(self.items.pop(name))
        if name == "tile_grid" and self.bowties is not None:
            self.view.scene().removeItem(self.bowties)
            self.bowties = None

    def _file(self, layer):
        return self.project.to_path(self.project.get(layer.key)) if self.project else None

    def _to_check_with(self):
        """(settings file, ocean border, ID column, mounting holes, state of all files that count) to check the tile grid with. No border and no
        holes while they are being made."""
        ocean = LAYERS[0]
        border = self._file(ocean)
        if border is None or not border.is_file() or self._state(ocean):
            border = None
        settings = self.project.folder / FILES["project"]
        layer = next(la for la in LAYERS if la.name == "mount_points")
        holes = self._file(layer)
        if holes is not None and (not holes.is_file() or self._state(layer)):
            holes = None
        template = self.project.to_path(self.project.get("BAMBU_TEMPLATE_3MF"))
        return settings, border, self.project.get("TILE_ID_FIELD"), holes, tuple(p and _stamp(p) for p in (settings, border, template, holes))

    @property
    def grid(self):
        """The tile grid on the map with what is known about it, or None."""
        item = self.items.get("tile_grid")
        return item.grid if item else None

    def mark_tiles(self, marks):
        """{tag: (state, ticked)}: show this about the tiles; None: whether they fit the printer."""
        self.marks = marks
        if "tile_grid" in self.items:
            self.items["tile_grid"].mark(marks)

    def _clicked(self, at):
        for t in self.grid.tiles if self.grid else ():
            if t.path.contains(at):
                self.picked.emit(t.tag)
                return

    def _state(self, layer):
        """running or waiting if the run on its way will make this layer anew, else empty. A file of the user's own isn't made by any stage."""
        path = self._file(layer)
        if layer.name not in self.to_make or path is None or path.resolve().parent != self.interim:
            return ""
        return "running" if layer.name in self.making else "waiting"

    def _drop(self, name):
        self.jobs.pop(name, None)
        self.errors.pop(name, None)
        there = name in self.items
        self._remove_item(name)
        if there and name == "tile_grid":
            self.grid_checked.emit()

    def _show_note(self):
        waiting = [la.label for la in LAYERS if la.name in self.jobs and self.boxes[la.name].isChecked() and self.jobs[la.name] != self._done(la.name)]
        if self.project and self.crs is None:
            text = "Set the projection in the Project tab to see the map."
        elif waiting:
            text = f"Reading {', '.join(waiting)}..."
        else:
            text = "\n".join(f"{la.label} can't be shown: {self.errors[la.name]}" for la in LAYERS if la.name in self.errors and self.boxes[la.name].isChecked())
            if not text and not self.items and self.project:
                text = "Nothing to show yet: run the stages, or pick your own ocean border and tile grid."
        self.note.setText(text)
        self.note.setVisible(bool(text))
        self._place_note()

    def _place_note(self):
        """In the lower left corner, as wide as the text needs."""
        area = self.view.contentsRect()
        self.note.setWordWrap(False)
        width = min(self.note.sizeHint().width(), area.width())
        self.note.setWordWrap(True)
        height = max(self.note.heightForWidth(width), 0)
        self.note.setGeometry(area.left(), area.bottom() + 1 - height, width, height)

    def _done(self, name):
        """The job that ended for this layer, well or not."""
        item = self.items.get(name)
        return self.jobs[name] if name in self.errors else item.job if item else None

    @property
    def busy(self):
        return any(job != self._done(name) for name, job in self.jobs.items())

    # ---------------------------------------------------------------- around a prep run
    def run_starts(self, stages):
        """These stages are in the queue now, maybe next to others. Hide what they are going to make, and leave those files alone: on Windows a
        file that is being read can't be replaced."""
        self.to_make.update(stages)
        self.making.difference_update(stages)                       # one that is started all over
        with self._copying:                                         # at most a file being copied
            pass
        self._spin.start()
        self.refresh()

    def stage_starts(self, stage):
        self.making.add(stage)
        self.refresh()

    def stages_end(self, stages):
        """Their results are in place, or they won't run any more."""
        self.making.difference_update(stages)
        self._finish(stages)
        self.refresh()

    def run_ends(self):
        self._spin.stop()
        self.stages_end(list(self.to_make))

    def _finish(self, stages):
        for layer in LAYERS:
            if layer.name in stages and layer.name in self.to_make:
                self.to_make.remove(layer.name)
                path = self._file(layer)
                if path is not None and layer.name in self.jobs and self.jobs[layer.name][3] != _stamp(path):
                    self._drop(layer.name)                          # the old one doesn't come back while the new one is read
        self.to_make.difference_update(stages)

    def _turn(self):
        self._angle = (self._angle + 30) % 360
        for layer in LAYERS:
            if self._state(layer) == "running":
                self.boxes[layer.name].setIcon(_swatch(layer, "running", self._angle))

    # ---------------------------------------------------------------- reading
    def _read(self, job):
        layer, path_, crs, _stamp_, check = job
        result, error = None, ""
        try:
            if self.jobs.get(layer.name) == job:                    # else replaced by a newer one while it waited
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                    path = self._copy(path_, layer.name, tmp)
                    if path is None:                                # its stage is about to run: see _loaded
                        self.loaded.emit(job, None, "")
                        return
                    if layer.name == "tile_grid":
                        settings, ocean, id_field, holes, stamps = check
                        same = path_, crs, _stamp_, settings, ocean, stamps[:3]             # all but the holes
                        result = read_grid(path, crs, id_field, settings, ocean and self._copy(ocean, "ocean_border", tmp),
                                           holes and self._copy(holes, "mount_points", tmp),
                                           self._fits_why[1] if self._fits_why[0] == same else None)
                        self._fits_why = same, result.fits_why
                    elif layer.name == "mount_points":
                        settings, ocean, *_rest = check
                        result = read_holes(path, crs, settings, ocean and self._copy(ocean, "ocean_border", tmp))
                    else:
                        result = read_terrain(path, crs) if layer.name == "dem" else (read_vector(path, crs, bool(layer.line)),)
        except Exception as e:
            error = str(e) or type(e).__name__
        try:
            self.loaded.emit(job, result, error)
        except RuntimeError:                                        # the window is gone
            pass

    def _copy(self, path, stage, folder):
        """Where to read this file. Results of stages are read from a copy, so a run can replace them any time; None if that is about to happen."""
        if path.resolve().parent != self.interim:
            return path
        with self._copying:
            if stage in self.to_make:
                return None
            for p in (path, Path(f"{path}-wal")):
                if p.exists():
                    shutil.copyfile(p, os.path.join(folder, p.name))
        return Path(folder) / path.name

    def _loaded(self, job, result, error):
        layer = job[0]
        if self.jobs.get(layer.name) != job:
            return                                                  # old news
        if result is None and not error:
            self.jobs.pop(layer.name)                               # not read because of a run: again when its stage is done
            self.refresh()
            return
        self._remove_item(layer.name)
        if error:
            self.errors[layer.name] = error
        else:
            item = GridItem(result) if layer.name == "tile_grid" else self._make_item(layer, *result)
            item.job = job
            if layer.name == "tile_grid":
                item.mark(self.marks)
                self.bowties = BowtiesItem(result.connectors)
                self.bowties.setZValue(LAYERS.index(layer) - 0.5)   # below the tiles' names
                self.view.scene().addItem(self.bowties)
            item.setZValue(LAYERS.index(layer))
            item.setVisible(self.boxes[layer.name].isChecked() and not self._state(layer))
            self.view.scene().addItem(item)
            self.items[layer.name] = item
            self._set_extent()
        if layer.name == "tile_grid":
            self._show_bowties()
            self.grid_checked.emit()
        self._show_note()

    def _make_item(self, layer, shape, extra=None):
        if layer.name == "mount_points":
            return HolesItem(shape, extra, layer.fill)
        if layer.name == "dem":
            item = TerrainItem(QPixmap.fromImage(shape))
            item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
            item.setTransform(QTransform(extra.width() / shape.width(), 0, 0, extra.height() / shape.height(), extra.x(), extra.y()))
            return item
        pen = QPen(QColor(layer.line), 1.5) if layer.line else QPen(Qt.PenStyle.NoPen)
        pen.setCosmetic(True)                                       # as thick at every zoom
        return ShapeItem(shape, QBrush(QColor(layer.fill)) if layer.fill else QBrush(Qt.BrushStyle.NoBrush), pen, layer.opacity)

    def _set_extent(self):
        """Everything that was read, hidden or not, so switching a layer on or off doesn't move the map."""
        extent = QRectF()
        for item in self.items.values():
            extent = extent.united(item.sceneTransform().mapRect(item.boundingRect()))
        if extent != self.view.extent:
            self.view.extent = extent
            if self.view.fitted:
                self.view.fit()

    # ---------------------------------------------------------------- window
    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow() and self.isVisible():
            self.refresh()                                          # back from QGIS, maybe with a changed file
