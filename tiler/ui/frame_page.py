"""Where a Frame Picker's box goes, on a map of the region: drag it, resize it by a corner; its proportions are those of the frame. Nothing changes in the
graph before Apply or the next run, which applies it. The land is read in a thread, from files that are there already; nothing is downloaded for it."""
import json
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import shapely
from pyproj import Transformer
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsItem, QHBoxLayout, QLabel, QPushButton, QSpinBox, QVBoxLayout, QWidget

from tiler.core.common import parse_crs
from tiler.core.graph import split
from tiler.core.nodes.frame import center_of, center_text, place, sizes
from tiler.core.prep_tools import open_path
from tiler.core.projection import centred
from tiler.ui.map_view import MapView, ShapeItem, _polygons, _stamp, blocks_of
from tiler.ui.node_map import LOOKS

NEIGHBOURS = "#dcdcdc"
ON_MAP = ("QPushButton { background: #ffffff; color: #202020; border: 1px solid #8a8a8a; border-radius: 4px; padding: 5px 12px; }"
          "QPushButton:hover { background: #e8f1fb; } QPushButton:disabled { color: #9a9a9a; border-color: #c8c8c8; }")     # the map is light in a dark window too
BOX, GRIP = "#c0392b", 9           # its colour; how near a corner the mouse has to be (pixels)
AROUND = 1.5                       # neighbours are read this many times the region's size around it
STEPS = 3000                       # the land is simplified to its longer side by this


def _around(kind, ctx, bounds, wanted=lambda: True):
    """The land around the region, from the files that are there; none if they can't be read: they are only there to aim by."""
    x0, y0, x1, y1 = bounds
    room = AROUND * max(x1 - x0, y1 - y0)
    near = shapely.box(x0 - room, y0 - room, x1 + room, y1 + room)
    out = []
    for path, where, _entry in (kind.around(ctx) or [] if hasattr(kind, "around") else []):
        try:
            if not wanted():
                break
            if not Path(str(path).split(".zip")[0] + (".zip" if ".zip" in str(path) else "")).exists():
                continue
            edge = gpd.GeoSeries([shapely.segmentize(near, room / 20)], crs=ctx.crs)
            found = gpd.read_file(open_path(ctx.base, path), bbox=edge, **({"where": where} if where else {})).to_crs(ctx.crs)
            shapes = np.asarray(found.geometry[found.geometry.notna()].values, dtype=object)
            # simplified before it is repaired: Canada's 17 million points take minutes the other way round
            shapes = shapely.make_valid(shapely.simplify(shapes, 2 * room / STEPS, preserve_topology=False))
            out.append(_polygons(shapely.clip_by_rect(shapes, *near.bounds)))
        except (Exception, SystemExit):
            continue
    return np.concatenate(out) if out else np.empty(0, dtype=object)


def read(kind, ctx):
    """(land to draw, the land as one shape, its bounds)."""
    shapes = np.asarray(kind.land(ctx).values)
    if not len(shapes):
        raise SystemExit("no land with these settings of the region")
    bounds = tuple(shapely.total_bounds(shapes))
    size = max(bounds[2] - bounds[0], bounds[3] - bounds[1])
    rough = shapely.union_all(shapely.make_valid(shapely.simplify(shapes, size / STEPS)))
    shapely.prepare(rough)
    return blocks_of(shapes, True), rough, bounds


class BoxItem(QGraphicsItem):
    """The terrain's box with grips at its corners, and the backer around it, dashed. Scene coordinates: y grows downwards."""

    def __init__(self):
        super().__init__()
        self.inner, self.outer = QRectF(), QRectF()
        self.setZValue(10)

    def put(self, inner, outer):
        self.prepareGeometryChange()
        self.inner, self.outer = inner, outer

    def boundingRect(self):
        room = 0.1 * max(self.outer.width(), self.outer.height())
        return self.outer.adjusted(-room, -room, room, room)

    def paint(self, painter, option, widget=None):
        pen = QPen(QColor(BOX), 2)
        pen.setCosmetic(True)
        if self.outer != self.inner:
            dashed = QPen(pen)
            dashed.setWidthF(1.5)
            dashed.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(dashed)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self.outer)
        painter.setPen(pen)
        painter.setBrush(QColor(192, 57, 43, 30))
        painter.drawRect(self.inner)
        r = 4 / painter.worldTransform().m11()
        painter.setBrush(QColor("#ffffff"))
        for corner in (self.inner.topLeft(), self.inner.topRight(), self.inner.bottomLeft(), self.inner.bottomRight()):
            painter.drawRect(QRectF(corner.x() - r, corner.y() - r, 2 * r, 2 * r))


class BoxView(MapView):
    moved = Signal(float, float, float)                             # the box is dragged there: x, y of its middle (map), its width
    let_go = Signal()

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.box = BoxItem()
        self.scene().addItem(self.box)
        self._drag = None                                           # (what: "move" or the corner that stays, where the mouse took it)

    def put(self, x, y, wide, size):
        """size: of terrain and whole print (sizes())."""
        def rect(two):
            w, h = (v * wide / size.terrain[0] for v in two)
            return QRectF(x - w / 2, -y - h / 2, w, h)
        self.box.put(rect(size.terrain), rect(size.whole))
        self.box.update()

    def _hit(self, pos):
        """("corner", number) or ("move", None), or None: what the mouse would take hold of."""
        r = self.box.inner
        if not self.box.isVisible() or r.isEmpty():
            return None
        for k, corner in enumerate((r.topLeft(), r.topRight(), r.bottomRight(), r.bottomLeft())):
            d = self.mapFromScene(corner) - pos.toPoint()
            if abs(d.x()) <= GRIP and abs(d.y()) <= GRIP:
                return "corner", k
        return ("move", None) if r.contains(self.mapToScene(pos.toPoint())) else None

    def mousePressEvent(self, event):
        hit = self._hit(event.position()) if event.button() == Qt.MouseButton.LeftButton else None
        if not hit:
            return super().mousePressEvent(event)
        self.fitted, r = False, self.box.inner
        what, k = hit
        self._drag = ((r.bottomRight(), r.bottomLeft(), r.topLeft(), r.topRight())[k], None) if what == "corner" else \
            (None, self.mapToScene(event.position().toPoint()) - r.center())
        event.accept()

    def mouseMoveEvent(self, event):
        if self._drag is None:
            super().mouseMoveEvent(event)
            if not event.buttons():
                hit = self._hit(event.position())
                self.viewport().setCursor(Qt.CursorShape.OpenHandCursor if not hit else Qt.CursorShape.SizeAllCursor if hit[0] == "move"
                                          else (Qt.CursorShape.SizeFDiagCursor, Qt.CursorShape.SizeBDiagCursor)[hit[1] % 2])
            return
        fixed, grip = self._drag
        at, r = self.mapToScene(event.position().toPoint()), self.box.inner
        if fixed is None:
            c = at - grip
            self.moved.emit(c.x(), -c.y(), r.width())
            return
        d, ratio = at - fixed, r.height() / r.width()
        least = 20 / self.transform().m11()                         # not smaller than can be taken hold of again
        w = max(abs(d.x()), abs(d.y()) / ratio, least)
        middle = r.center() - fixed                                 # it stays on this side of the corner that doesn't move
        self.moved.emit(fixed.x() + math.copysign(w / 2, middle.x()), -(fixed.y() + math.copysign(w * ratio / 2, middle.y())), w)

    def mouseReleaseEvent(self, event):
        if self._drag is None:
            return super().mouseReleaseEvent(event)
        self._drag = None
        self.let_go.emit()


class FramePage(QWidget):
    """What shows below the graph while a Frame Picker is picked."""
    apply_ = Signal(str, dict)                                      # node, {setting: value}
    run = Signal(str)                                               # node
    may_centre = Signal(bool)                                       # whether "Center projection here", in the node's panel, would do anything
    recentre = Signal(dict, str)                                    # {node: {setting: value}}, the region's node: to run again
    loaded = Signal(object, object, str)
    neighbours = Signal(object, object)                             # what was read, blocks to draw: after the land, they can take long

    def __init__(self):
        super().__init__()
        self.node = self.graph = self.crs = self.land = self.draft = None        # draft: (x, y, width) not applied yet; "fit": as Fit to region
        self._job, self._from, self._items = None, None, []
        self._pool = ThreadPoolExecutor(1)
        self.loaded.connect(self._loaded)
        self.neighbours.connect(self._neighbours)
        self.view = BoxView()
        self.view.moved.connect(self._dragged)
        self.view.let_go.connect(self._say)
        self.buttons, bar = {}, QHBoxLayout()
        for name, text, tip, action in (
                ("apply", "Apply", "Box position and size into the node", self.apply), ("revert", "Revert", "Back to the node's settings", self.revert),
                ("fit", "Fit to region", "Smallest box with all of the region's land", self.fit_region),
                ("turn", "Swap width / height", "Opening on its side", self.turn), ("zoom", "Zoom to fit", "", self.view.fit)):
            button = self.buttons[name] = QPushButton(text)
            button.setToolTip(tip)
            button.clicked.connect(lambda _=False, action=action: action())
            bar.addWidget(button)
        self.scale = QSpinBox(minimum=1, maximum=2_000_000_000, prefix="1 : ", keyboardTracking=False)
        self.scale.setGroupSeparatorShown(True)
        self.scale.setToolTip("Scale. Sets the ground width")
        self.scale.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.scale.valueChanged.connect(self._scaled)
        bar.addWidget(self.scale)
        bar.addStretch(1)
        self.caption = QLabel(self.view)
        self.caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.caption.setStyleSheet("background: rgba(255, 255, 255, 225); color: #202020; border: 1px solid #c8c8c8; padding: 4px 8px;")
        self.caption.move(6, 6)
        self.go = QPushButton("Run Print Region", self.view)
        self.go.clicked.connect(lambda: self.run.emit(self.region))
        self.go.setStyleSheet(ON_MAP)
        self.can_centre = False
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.addLayout(bar)
        column.addWidget(self.view, 1)
        self.region, self.error, self.busy_ = None, "", False
        self._show()

    # ---------------------------------------------------------------- which node, and its land
    def show_node(self, graph, node, busy):
        """busy: something runs, so results may be about to be replaced: nothing new is read."""
        if (node, graph.folder) != (self.node, self.graph and self.graph.folder):
            self.draft, self.view.fitted, self._from = None, True, None
        self.node, self.graph, self.busy_ = node, graph, busy
        links = graph.links(node).get("outline", [])
        self.region = split(links[0])[0] if links and split(links[0])[0] in graph.ids else None
        kind = graph.kind(self.region) if self.region else None
        path = graph.interim / self.region / kind.outputs[0].file if kind and hasattr(kind, "land") else None
        job = (str(path), _stamp(path)) if path and path.is_file() else None
        if job != self._job and not (busy and job):
            self._job = job
            self._drop_land()
            if job:
                self._pool.submit(self._read, job, kind, graph.ctx(self.region))
        self._show()

    def _drop_land(self):
        self.land, self.error = None, ""
        for item in self._items:
            self.view.scene().removeItem(item)
        self._items = []

    @property
    def busy(self):
        return self._job is not None and self.land is None and not self.error

    def _read(self, job, kind, ctx):
        result, error = None, ""
        try:
            if self._job != job:
                return
            crs = parse_crs(json.loads(Path(job[0]).read_text(encoding="utf-8"))["crs"])
            result = (*read(kind, ctx), crs)
        except (Exception, SystemExit) as e:
            error = str(e) or type(e).__name__
        try:
            self.loaded.emit(job, result, error)
            if result:
                self.neighbours.emit(job, blocks_of(_around(kind, ctx, result[2], lambda: self._job == job), True))
        except RuntimeError:                                        # the window is gone
            pass

    def _loaded(self, job, result, error):
        if job != self._job:
            return
        self._drop_land()
        self.error = error
        if result:
            land, rough, bounds, self.crs = result
            self.land = SimpleNamespace(shape=rough, bounds=bounds)
            line = QPen(QColor(LOOKS["land"][1]), 1)
            line.setCosmetic(True)
            self._draw(land, LOOKS["land"][0], line, 0)
        self._show()

    def _draw(self, blocks, fill, pen, z):
        item = ShapeItem(blocks, QBrush(QColor(fill)), pen)
        item.setZValue(z)
        self._items.append(item)
        self.view.scene().addItem(item)

    def _neighbours(self, job, blocks):
        if job == self._job and blocks:
            self._draw(blocks, NEIGHBOURS, QPen(Qt.PenStyle.NoPen), -1)

    # ---------------------------------------------------------------- the box
    @property
    def settings(self):
        """The node's, or None while they don't make a frame."""
        s = SimpleNamespace(**self.graph.settings(self.node))
        try:
            return s if s.width_mm and s.height_mm and min(sizes(s).terrain) > 0 else None
        except TypeError:                                           # a text in the file: the node says so
            return None

    def _set(self):
        """(x, y, width) as the node has it; None if that can't be worked out."""
        try:
            return place(self.settings, self.crs, self.land.bounds)
        except (Exception, SystemExit):
            return None

    def where(self):
        """(x, y, width) of the box on screen, in metres on the map."""
        if self.draft == "fit":
            return place(SimpleNamespace(**{**vars(self.settings), "center": "", "ground_width_km": 0}), self.crs, self.land.bounds)
        return self.draft or self._set()

    def _show(self):
        s = self.settings if self.graph and self.node in self.graph.ids else None
        ready = bool(s and self.land)
        if ready:
            now = (s.center, s.ground_width_km, self._job)
            if self._from is not None and now != self._from:        # typed in the panel, undone, or another region
                self.draft = None
            self._from = now
        at = self.where() if ready else None
        self.view.box.setVisible(at is not None)
        if at:
            self.view.put(*at, sizes(s))
        if self.land:
            x0, y0, x1, y1 = self.land.bounds
            extent = QRectF(x0, -y1, x1 - x0, y1 - y0)
            if at and self.view._drag is None and self.draft is None:
                extent = extent.united(self.view.box.outer)
            if extent != self.view.extent and self.draft is None:
                self.view.extent = extent
                if self.view.fitted:
                    self.view.fit()
        self._say()

    def _dragged(self, x, y, wide):
        if self.where():
            self.draft = (x, y, wide)
            self.view.put(x, y, wide, sizes(self.settings))
            self._say(moving=True)

    def _scaled(self, scale):
        at = self.where() if self.land and self.graph and self.settings else None
        if at:
            self.draft = (at[0], at[1], scale * sizes(self.settings).terrain[0] / 1000)
            self._show()

    def fit_region(self):
        self.draft = "fit"
        self.view.fitted = True
        self._show()
        self.view.fit()

    def revert(self):
        self.draft = None
        self._show()

    def apply(self):
        if self.draft is not None:
            self.apply_.emit(self.node, self._take())

    def _take(self):
        """The settings of the box on screen, which is a draft no longer."""
        values = {"center": "", "ground_width_km": 0.0} if self.draft == "fit" else self._values(self.draft)
        self.draft, self._from = None, None
        return values

    def take_draft(self, graph):
        """(node, {setting: value}) of a box not applied yet, for a run; None if there is none. Another node may be picked, so the graph may have changed
        since the box was drawn: a position typed, undone or read from the file meanwhile wins, as in _show."""
        if self.draft is None or self.graph.folder != graph.folder or self.node not in graph.ids or not getattr(graph.kind(self.node), "sizes_print", False):
            return None
        s = graph.settings(self.node)
        if self._from is not None and (s["center"], s["ground_width_km"]) != self._from[:2]:
            self.draft = None
            return None
        return self.node, self._take()

    def _values(self, at):
        x, y, wide = at
        return {"center": center_text(x, y, self.crs), "ground_width_km": round(wide / 1000, 4) or wide / 1000}

    def _centred(self, at):
        """The projection centred on the box; None if Print Region has it already."""
        crs = centred(*center_of(center_text(at[0], at[1], self.crs)))
        return crs if crs != self.graph.settings(self.region)["crs"] else None

    def centre(self):
        """The box stays on the same place, as wide on the ground: its settings are written down too, also where they were left to the region."""
        at = self.where()
        crs = at and self._centred(at)
        if crs:
            values = self._values(at)
            self.draft, self._from = None, None
            self.recentre.emit({self.region: {"crs": crs}, self.node: values}, self.region)

    def turn(self):
        s = self.graph.settings(self.node)
        self.apply_.emit(self.node, {"width_mm": s["height_mm"], "height_mm": s["width_mm"]})

    # ---------------------------------------------------------------- in words
    def _say(self, moving=False):
        s = self.settings if self.graph and self.node in self.graph.ids else None
        at = self.where() if s and self.land else None
        changed = self.draft is not None
        for name, on in (("apply", bool(at) and changed), ("revert", changed), ("fit", bool(at)), ("turn", bool(s)), ("zoom", self.land is not None)):
            self.buttons[name].setEnabled(on)
        self.can_centre = bool(at) and not self.busy_ and self._centred(at) is not None
        self.may_centre.emit(self.can_centre)
        self.scale.setEnabled(bool(at))
        self.go.setVisible(bool(self.region) and self._job is None)
        self.go.setEnabled(not self.busy_)
        if not self.region:
            text = "Connect a Print Region to place the frame"
        elif self._job is None:
            text = "Run Print Region to place the frame"
        elif self.error:
            text = f"Can't show the region: {self.error}"
        elif self.land is None:
            text = "Reading the region..."
        elif not s:
            text = "Set the frame's opening: width and height"
        elif not at:
            text = "Can't place the box: check Center"
        else:
            size = sizes(s)
            mm = at[2] / size.terrain[0]                            # metres on the ground
            self.scale.blockSignals(True)
            self.scale.setValue(min(max(round(mm * 1000), 1), self.scale.maximum()))
            self.scale.blockSignals(False)
            text = "\n".join(self._lines(s, size, at, mm, moving))
        self.caption.setText(text)
        self.caption.adjustSize()
        self.go.adjustSize()
        self.go.move(6, 12 + self.caption.height())

    def _lines(self, s, size, at, mm, moving):
        x, y, wide = at
        two = lambda a, b, f=",.1f": f"{a:{f}} \u00d7 {b:{f}}"
        high = wide * size.terrain[1] / size.terrain[0]
        yield f"Ground: {two(wide / 1000, high / 1000)} km" if wide >= 1000 else f"Ground: {two(wide, high, ',.0f')} m"
        yield f"Print: {two(*size.whole, 'g')} mm" + (f", terrain {two(*size.terrain, 'g')} mm" if size.rim else "") + self._tiles(size)
        if (tilt := self._tilt(x, y)) is not None and abs(tilt) >= 0.1:
            yield f"North tilts {abs(tilt):.1f}\u00b0 {'right' if tilt > 0 else 'left'} here"
        if self.draft == "fit" or self.draft is None and not s.ground_width_km:
            yield "Fits the whole region"
        if moving:
            return                                                  # the rest once it is let go
        if self.land.shape.intersection(shapely.box(x - wide / 2, y - high / 2, x + wide / 2, y + high / 2)).area < 1e-4 * wide * high:
            yield "No land of the region in the box"
        if self.draft is not None:
            yield "Not applied. The next run applies it"

    def _tiles(self, size):
        """How many tiles about, by the plate Print Settings made; nothing before it ran."""
        source = self.graph.source_of(self.node, "print")
        try:
            page = json.loads((self.graph.interim / source / "print.json").read_text(encoding="utf-8"))
            w, d = (v - 10 for v in page["tile_zone_mm"])           # the grid's margins
            (a, b), up = size.whole, math.ceil
            return f", about {(n := min(up(a / w) * up(b / d), up(a / d) * up(b / w)))} tile{'s' if n > 1 else ''}"
        except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError):
            return ""

    def _tilt(self, x, y):
        """Degrees true north lies clockwise of up; None where it can't be told."""
        to, back = Transformer.from_crs(self.crs, 4326, always_xy=True), Transformer.from_crs(4326, self.crs, always_xy=True)
        lon, lat = to.transform(x, y)
        x1, y1 = back.transform(lon, min(lat + 0.01, 90))
        x0, y0 = back.transform(lon, lat)
        return math.degrees(math.atan2(x1 - x0, y1 - y0)) if all(map(math.isfinite, (x0, y0, x1, y1))) and (x1, y1) != (x0, y0) else None

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.caption.move(6, 6)
