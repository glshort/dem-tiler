"""The map of the Graph tab, its pieces: polygons read in blocks and simplified to what can be seen, tile grids, holes, shaded relief, and a view
to move around in. Nothing here changes a file."""
from fractions import Fraction
from pathlib import Path
from typing import NamedTuple

import geopandas as gpd
import numpy as np
import rasterio
import shapely
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QMouseEvent, QPainter, QPainterPath, QPen, QPolygonF, QTransform
from PySide6.QtWidgets import QApplication, QGraphicsItem, QGraphicsScene, QGraphicsView
from rasterio.enums import Resampling
from rasterio.vrt import WarpedVRT


# Every layer is simplified on its own, so shared edges only meet as well as this allows. Layers with few points are drawn exactly; others in the
# finest of these steps (parts of the layer's longer side) that leaves few enough points to draw quickly
EXACT_POINTS, MAX_POINTS, DETAIL = 150_000, 400_000, (200_000, 50_000, 5_000)
RASTER_PIXELS = 1600
RELIEF = 75                        # how strong light and shadow can get, of 127: the colours stay recognisable on the steepest slopes
# Filled layers are drawn in blocks: the time Qt takes grows much faster than the number of points in a shape, and blocks out of sight are skipped.
# A block is halved until it has this few points or is this small; blocks overlap a little, or hairlines would show between them (parts of the
# layer's longer side)
BLOCK_POINTS, BLOCK_MIN, BLOCK_OVERLAP = 4_000, 1 / 40, 1 / 500


TILE_PENS = {None: ("#4a4a4a", 1.5), True: ("#1f8f43", 1.5), False: ("#d32020", 3.0)}    # fits the printer: not known, yes, no. The last is on top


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
    return blocks_of(np.asarray(_features(path, crs).geometry.values), whole)


def blocks_of(shapes, whole=False):
    """read_vector for polygons that are read already."""
    if not len(shapes):
        return []
    x0, y0, x1, y1 = shapely.total_bounds(shapes)
    size = max(x1 - x0, y1 - y0)
    parts = _simplified(shapes, size)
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
    unchecked: str                 # why it isn't known what fits


def read_holes(path, crs):
    """[(x, y)] of the points of a file, y turned around."""
    points = shapely.get_parts(np.asarray(_features(path, crs).geometry.values, dtype=object))
    points = points[shapely.get_type_id(points) == 0]
    return [(x, -y) for x, y in shapely.get_coordinates(points).tolist()]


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

    def _draw(self, painter, blocks):
        seen = [(path, pen) for path, pen in self.pens if any(path is b for b in blocks)]
        painter.setBrush(self.brush)
        for path, pen in seen:
            painter.setPen(pen)
            painter.drawPath(path)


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


class MapView(QGraphicsView):
    """Drag to move, wheel to zoom."""
    resized = Signal()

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
        self.extent, self.fitted, self._grip = QRectF(), True, QPointF()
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
        # what is under the cursor stays there (Qt's AnchorUnderMouse takes the last mouse move, which without tracking is the last drag)
        at = event.position()
        held = self.mapToScene(at.toPoint())
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.scale(factor, factor)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        off = self.mapFromScene(held) - at.toPoint()
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() + off.x())
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() + off.y())

    def mousePressEvent(self, event):
        self.fitted, self._grip = False, event.position()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        """On a screen scaled to 150% the map is moved by an even number of points at a time, and so on: whole pixels. Then Qt moves the picture and
        draws only what is new; by half a pixel it would have to draw everything again."""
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
