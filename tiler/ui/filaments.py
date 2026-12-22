"""Filament slots and their colours, as the slicer template has them."""
import re
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QComboBox

from tiler.core.config import template_file
from tiler.core.graph import split
from tiler.core.layout import parse_template_settings, read_template_raw
from tiler.core.nodes.print_ import slicer_of
from tiler.core.settings import SLOTS


def colours_in(template):
    """The filament colours of a Bambu Studio project, in order; [] if there is none or it doesn't say."""
    colours = parse_template_settings(read_template_raw(template)).get("filament_colour")
    return [str(c)[:7] for c in colours] if isinstance(colours, list) else []


@lru_cache(8)
def _known(path, changed):
    return colours_in(Path(path))


def print_node(graph):
    """The Print node its border uses, or any; None without one."""
    linked = [split(x)[0] for i in graph.frames() for x in graph.links(i).get("print", [])]
    return next((i for i in [*linked, *graph.ids] if i in graph.ids and (kind := graph.kind(i)) and kind.type == "print"), None)


def colours_of(graph):
    """The filament colours a graph's tiles are printed in; [] if its slicer template doesn't say, or there is none."""
    if (i := print_node(graph)) is None:
        return []
    s = graph.settings(i)
    try:
        path = template_file("BAMBU_TEMPLATE_3MF", s["template"], graph.folder, s["printer"], slicer_of(s["printer"]))
        return _known(str(path), Path(path).stat().st_mtime_ns) if path else []
    except (OSError, TypeError, ValueError, KeyError, SystemExit):                     # said at the Print node
        return []


def swatch(colour):
    """A small square in this colour ("#RRGGBB"), with an outline for white on white; None: see-through."""
    pixmap = QPixmap(14, 14)
    pixmap.fill(QColor("#9a9a9a") if colour else Qt.GlobalColor.transparent)
    if colour:
        painter = QPainter(pixmap)
        painter.fillRect(1, 1, 12, 12, QColor(colour))
        painter.end()
    return pixmap


def in_order(label):
    """2 before 10, also in names like B2 and B10."""
    return [(not part.isdigit(), int(part) if part.isdigit() else 0, part) for part in re.findall(r"[0-9]+|[^0-9]+", label)]


class SlotField(QComboBox):
    """A filament slot, with its colour in the Studio template."""

    def __init__(self, colours, value):
        super().__init__()
        slots = list(range(1, (len(colours) or SLOTS) + 1))
        for slot in slots if value in slots or value is None else [*slots, value]:
            known = isinstance(slot, int) and 0 < slot <= len(colours)
            text = f"Slot {slot}" if known or not colours else f"Slot {slot} (not in template)"
            self.addItem(QIcon(swatch(colours[slot - 1] if known else None)), text, slot)
        self.setCurrentIndex(self.findData(value))

    def wheelEvent(self, event):                                    # scrolling the page must not change settings
        event.ignore()
