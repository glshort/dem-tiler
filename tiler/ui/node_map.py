"""The map in the Graph tab: what the picked nodes made. Which files that is, and what is in them, the nodes say (Node.preview); it is read in a
thread, results from a copy: Windows can't replace a file that is being read."""
import json
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

import geopandas as gpd
import numpy as np
import shapely
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainterPath, QPen, QPixmap, QTransform
from PySide6.QtWidgets import QGraphicsPixmapItem, QGraphicsSimpleTextItem, QLabel, QPushButton, QVBoxLayout, QWidget

from tiler.core.common import parse_crs
from tiler.core.fetch import size_text
from tiler.ui.filaments import colours_of
from tiler.ui.map_view import Grid, GridItem, HolesItem, MapView, ShapeItem, Tile, _path, _polygons, _stamp, blocks_of, read_holes, read_terrain, read_vector

LOOKS = {"mask": ("#c9bfa5", ""), "land": ("#e4d9b8", "#8a7a4a"), "outline": ("#cfe3ee", "#1f5f99"),      # fill, line
         "connectors": ("#c0392b", "#7d1f14"), "lines": ("", "#8a8a8a")}
LAYERS = {"unmapped_land": ("#c4bfb4", ""), "all_vegetation": ("#a9c77b", ""), "cropland": ("#e3d19b", ""), "forest": ("#4c8a57", ""),      # by the node's type
          "surface_water": ("#3f7fc4", ""), "glaciers": ("#dcedf7", "#6fa8cc")}
HOLE = "#7b2d8e"
THERE, MISSING = ("#8fd0cb", "#1f8f88"), ("#f4e3bd", "#c08a1a")
PLATE = "plate"                                        # its coordinates are mm, not the map's


class Picture(NamedTuple):
    """One thing a node made, to be shown."""
    node: str
    label: str
    kind: str                      # as in Node.preview
    path: Path
    ctx: object                    # for land and tiles: the node reads those itself
    maker: object                  # the node

    @property
    def look(self):
        return LAYERS.get(self.maker.type) or LOOKS[self.kind]


def _slots(picture):
    """((node, "#RRGGBB"), ...): what the layers of a Paint node are filled with now; "" = unmapped land."""
    g, s, filaments = picture.ctx.graph, picture.ctx.s, colours_of(picture.ctx.graph)

    def colour(slot, other):
        return filaments[slot - 1] if isinstance(slot, int) and 0 < slot <= len(filaments) else other
    layers = [(x.partition(".")[0], g.layer(x)) for x in g.feeding(picture.node, "layers")]          # through filters, to the node that made it
    return (("", colour(s.unmapped_filament, LAYERS["unmapped_land"][0])),
            *((i, colour(la.filament, LAYERS.get(g.raw(la.origin)["type"], LOOKS["mask"])[0])) for i, la in layers))


def _frame_size(picture):
    """(width, height) of the print a Frame Picker sets; None: Print Settings says."""
    g = picture.ctx.graph
    try:
        return g.kind(sizer).print_size(g.ctx(sizer).s) or (0, 0) if (sizer := g.sizer()) else None
    except TypeError:                                               # a text in the file
        return 0, 0


def _painted(picture, path, crs):
    """Unmapped land, then the layers in their order. Those that aren't drawn on unmapped land end at it, so it can go first."""
    found, colours = json.loads(path.read_text(encoding="utf-8")), dict(_slots(picture))
    out = [_border(picture)]
    files = [("", found["unmapped"])] if found["unmapped"] else []
    for node, file in [*files, *((la["node"], la["file"]) for la in found["layers"])]:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            copy = shutil.copyfile(picture.ctx.project / file, Path(tmp) / Path(file).name)
            out.append(("painted", read_vector(copy, crs, False), colours.get(node, LOOKS["mask"][0]), ""))
    return out, ""


def read(picture, crs):
    """(shapes to draw, note) of a picture. Shapes: [(kind, ...)], see NodeMap._items."""
    kind = picture.kind
    if kind == "land":
        shapes = picture.maker.land(picture.ctx).to_crs(crs)
        return [("polygons", blocks_of(np.asarray(shapes.values), True), *LOOKS["land"])], ""
    if kind == "tiles":
        areas = picture.maker.areas(picture.ctx)
        out = []
        for there, look in ((True, THERE), (False, MISSING)):
            boxes = [shapely.segmentize(shapely.box(*a), 0.1) for a, t, _ in areas if t == there and a]
            if boxes:
                out.append(("polygons", [_path(gpd.GeoSeries(boxes, crs=4326).to_crs(crs).values)], *look))
        found = json.loads(picture.path.read_text(encoding="utf-8"))
        missing = sum(not t for _, t, _ in areas)
        size = sum(t["size"] or 0 for t in found["tiles"])
        lines = [f"{sum(s == label for *_, s in areas)} files: {label}" for label in dict.fromkeys(s for *_, s in areas)]
        lines += [f"{size_text(size)} in all, {missing} to download" if missing else f"{size_text(size)}, all here"] if size else []
        return out, "\n".join(lines)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        path = Path(tmp) / picture.path.name
        for p in (picture.path, Path(f"{picture.path}-wal")):
            if p.exists():
                shutil.copyfile(p, Path(tmp) / p.name)
        if kind == PLATE:
            page = json.loads(path.read_text(encoding="utf-8")) | {"print_mm": _frame_size(picture)}
            return [(PLATE, page)], _legend(page)
        if kind == "paint":
            return _painted(picture, path, crs)
        if kind == "raster":
            return [("raster", *read_terrain(path, crs))], ""
        if kind == "grid":
            return _grid(picture, path)
        if kind == "holes":
            places = read_holes(path, crs)
            radius = getattr(picture.ctx.s, "diameter_mm", 0) / 2 * picture.ctx.frame.scale / 1000
            return [_border(picture), ("holes", places, radius)], f"{len(places):,}"
        look, note = picture.look, ""
        if kind == "connectors":
            note = f"{len(gpd.read_file(path, ignore_geometry=True)):,}"
        drawn = ("polygons", read_vector(path, crs, bool(look[1])), *look)
        return [_border(picture), drawn] if kind == "connectors" else [drawn], note


def _border(picture):
    """The outermost border as a line, under the tiles and what goes with them: it says which parts of the cells are printed."""
    frame = picture.ctx.frame
    return ("polygons", read_vector(frame.path, frame.crs, True), "", LOOKS["outline"][1])


def _grid(picture, path):
    """The tiles, green or red, and in words how many there are and which don't fit."""
    grid, fits, why, names = picture.maker.fits(picture.ctx, path)
    tiles = []
    for i, g in grid.geometry.items():
        if g is not None and not g.is_empty:
            at = g.centroid if g.contains(g.centroid) else g.representative_point()
            tiles.append(Tile(_path(_polygons([g])), (at.x, -at.y), names[i], fits.get(i), why.get(i, ""), ""))
    bad = [f"Tile {names[i]} doesn't fit: {text}" for i, text in why.items()]
    more = [f"... and {len(bad) - 6} more"] if len(bad) > 7 else []
    lines = [f"{len(tiles):,} tiles" + ("" if bad else ", all fit the plate"), *(bad[:6] if more else bad), *more]
    outside = [names[i] for i, f in fits.items() if f is None]
    return [_border(picture), ("grid", Grid(tiles, ""))], "\n".join([*lines, *([f"Outside the border: {', '.join(outside)}"] if outside else [])])


def _number(v):
    return f"{v:g}"


def _legend(page):
    def size(two):
        return " \u00d7 ".join(map(_number, two)) + " mm"
    lines = [f"Plate: {size(page['bed_mm'])}", f"Green: tiles, {size(page['tile_zone_mm'])}"]
    lines += [f"Brown: prime tower, {size(page['prime_tower_mm'][:2])}"] if page["prime_tower_mm"] else []
    return "\n".join([*lines, "Dashed: print size"])


class NodeMap(QWidget):
    loaded = Signal(object, object, str)                            # (job, result, error) from the thread

    def __init__(self):
        super().__init__()
        self.pictures, self.notes, self.crs = [], {}, None          # notes: {node: why there is nothing to see, or what to know about it}
        self.jobs, self.done, self.items = {}, {}, {}               # {(node, kind): job}, {..: (job, note, error)}, {..: [items]}
        self._space = None                                          # the projection of what is on screen, or PLATE
        self._pool = ThreadPoolExecutor(1)
        self.loaded.connect(self._loaded)
        self.view = MapView()
        self.caption = QLabel(self.view)
        self.caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.caption.setStyleSheet("background: rgba(255, 255, 255, 225); color: #202020; border: 1px solid #c8c8c8; padding: 4px 8px;")
        self.caption.move(6, 6)
        self.fit_button = QPushButton("Zoom to fit", self.view)
        self.fit_button.clicked.connect(self.view.fit)
        self.view.resized.connect(self._place)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.view)

    def show_nodes(self, pictures, crs, notes):
        """pictures: of the picked nodes, without those that are being made; crs: the map's, as text; None = not known yet."""
        try:
            self.crs = parse_crs(crs).to_wkt() if crs else None
        except SystemExit:
            self.crs = None
        self.pictures, self.notes = [p for p in pictures if p.path.is_file() and (self.crs or p.kind == PLATE)], notes
        space = None if not self.pictures else PLATE if all(p.kind == PLATE for p in self.pictures) else self.crs
        if space == self.crs:
            self.pictures = [p for p in self.pictures if p.kind != PLATE]
        want = {(p.node, p.kind): (p.node, p.kind, p.path, _stamp(p.path), None if p.kind == PLATE else self.crs, self._there(p)) for p in self.pictures}
        for key in [k for k in self.jobs if k not in want]:
            self._drop(key)
        if space != self._space and space:
            self._space, self.view.fitted = space, True
        for p in self.pictures:
            key = (p.node, p.kind)
            if self.jobs.get(key) != want[key]:
                self.jobs[key] = want[key]
                self._pool.submit(self._read, want[key], p, self.crs)
        self._show_caption()

    def say(self, node, note):
        """What to know about a node, when only that has changed: progress."""
        if node in self.notes:
            self.notes[node] = (self.notes[node][0], note)
            self._show_caption()

    def _there(self, p):
        """What else a picture depends on. A list of files: how many of them have come; tiles: the border and the plate they are checked with."""
        if p.kind == "paint":
            return _slots(p)
        if p.kind == PLATE:
            return _frame_size(p)
        if p.kind not in ("tiles", "grid", "holes", "connectors"):
            return None
        try:
            if p.kind != "tiles":
                g = p.ctx.graph
                border = g.ctx(g.frames()[0])
                return tuple(_stamp(x) for x in (border.out(g.kind(border.id).outputs[0].file), border.inputs["print"])), getattr(p.ctx.s, "diameter_mm", None)
            return sum(there for _, there, _ in p.maker.areas(p.ctx))
        except (Exception, SystemExit):                             # the reading says what is wrong
            return None

    @property
    def busy(self):
        return any(key not in self.done or self.done[key][0] != job for key, job in self.jobs.items())

    def _drop(self, key):
        self.jobs.pop(key, None)
        self.done.pop(key, None)
        for item in self.items.pop(key, []):
            self.view.scene().removeItem(item)

    def _read(self, job, picture, crs):
        result, error = None, ""
        try:
            if self.jobs.get(job[:2]) != job:                       # something else was picked meanwhile
                return
            result = read(picture, crs)
        except (Exception, SystemExit) as e:                        # the core reports bad files with SystemExit
            error = str(e) or type(e).__name__
        try:
            self.loaded.emit(job, result, error)
        except RuntimeError:                                        # the window is gone
            pass

    def _loaded(self, job, result, error):
        key = job[:2]
        if self.jobs.get(key) != job:
            return
        self._drop(key)
        self.jobs[key], self.done[key] = job, (job, result[1] if result else "", error)
        self.items[key] = [i for shape in result[0] for i in self._items(*shape)] if result else []
        kinds = [p.kind for p in self.pictures]
        for item in self.items[key]:
            item.setZValue(kinds.index(key[1]) if key[1] in kinds else 0)
            self.view.scene().addItem(item)
        self._set_extent()
        self._show_caption()

    def _items(self, kind, *what):
        if kind == "raster":
            image, box = what
            item = QGraphicsPixmapItem(QPixmap.fromImage(image))
            item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
            item.setTransform(QTransform(box.width() / image.width(), 0, 0, box.height() / image.height(), box.x(), box.y()))
            return [item]
        if kind == PLATE:
            return self._plate(*what)
        if kind == "grid":
            return [GridItem(*what)]
        if kind == "holes":
            return [HolesItem(*what, HOLE)] if what[0] else []
        blocks, fill, line = what
        pen = QPen(QColor(line), 1.5) if line else QPen(Qt.PenStyle.NoPen)
        pen.setCosmetic(True)
        return [ShapeItem(blocks, QBrush(QColor(fill)) if fill else QBrush(Qt.BrushStyle.NoBrush), pen, 1.0 if kind == "painted" else 0.75)]

    def _plate(self, page):
        """The printer's plate, the part of it for tiles, the prime tower, and the print's size, to scale; in mm."""
        def rect(x, y, w, h, fill, line, dash=False):
            path = QPainterPath()
            path.addRect(QRectF(x, y, w, h))
            pen = QPen(QColor(line), 1.5, Qt.PenStyle.DashLine if dash else Qt.PenStyle.SolidLine)
            pen.setCosmetic(True)
            return ShapeItem([path], QBrush(QColor(fill)) if fill else QBrush(Qt.BrushStyle.NoBrush), pen)

        def text(x, y, words):
            item = QGraphicsSimpleTextItem(words)
            item.setFlag(QGraphicsSimpleTextItem.GraphicsItemFlag.ItemIgnoresTransformations)
            item.setPos(x, y)
            return item
        (w, d), (tw, td), size = page["bed_mm"], page["tile_zone_mm"], page["size_mm"]
        left = page["tile_zone_from_left_mm"] or (w - tw) / 2
        out = [rect(0, 0, w, d, "#e3e6ea", "#6a7078"), rect(left, (d - td) / 2, tw, td, "#cfe6d3", "#2e9e4f")]
        if tower := page["prime_tower_mm"]:
            out.append(rect(w - tower[0], 0, tower[0], tower[1], "#e9d9c4", "#c98a5e"))
        long = page.get("print_mm") or {"long": (size, size), "width": (size, d), "height": (w, size)}[page["axis"]]
        if long[0] and long[1]:
            out.append(rect(0, 0, *long, "", "#1463b8", True))
            out.append(text(0, -0.0, f" {' \u00d7 '.join(map(_number, page['print_mm'])) if page.get('print_mm') else _number(size)} mm print"))
        return out

    def _set_extent(self):
        extent = QRectF()
        for items in self.items.values():
            for item in items:
                if not isinstance(item, QGraphicsSimpleTextItem):
                    extent = extent.united(item.sceneTransform().mapRect(item.boundingRect()))
        if extent != self.view.extent:
            self.view.extent = extent
            if self.view.fitted:
                self.view.fit()

    def _show_caption(self):
        lines = []
        for node, (label, note) in self.notes.items():
            mine = {k: v for k, v in self.done.items() if k[0] == node}
            reading = any(k[0] == node and k not in mine for k in self.jobs)
            said = [t for t in (note, "Reading..." if reading else "", *(f"Can't show: {e}" if e else n for _, n, e in mine.values())) if t]
            lines.append("\n".join([label + (f": {said[0]}" if said and "\n" not in said[0] else ""), *(said[1:] if said and "\n" not in said[0] else said)]))
        self.caption.setText("\n".join(lines) or "Select a node to see its result")
        self.caption.adjustSize()
        self.fit_button.setVisible(bool(self.pictures))
        self._place()

    def _place(self):
        area = self.view.contentsRect()
        self.fit_button.adjustSize()
        self.fit_button.move(area.right() - self.fit_button.width() - 5, area.top() + 5)
