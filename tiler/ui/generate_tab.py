"""The Generate tab: which tiles are built and up to date, which ones to build now, and the settings only the tiler uses.

The tiles are ticked in the list; the one picked there is shown as it will look. What is built runs as one process, the same as on the command line, with workers of its own."""
import re
from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QPlainTextEdit, QProgressBar, QPushButton, QRadioButton, QScrollArea, QSplitter, QStyle, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from tiler.core.common import KEYS, LAYOUT
from tiler.core.config import CURVE_RANGE, FALLBACK_EXAG
from tiler.core.layout import parse_template_settings, read_template_raw
from tiler.ui.prep_process import BuildProcess
from tiler.ui.prep_tab import COLOURS, NumberField, _dot, add_text, capital
from tiler.ui.preview import LAYERS
from tiler.ui.project import FILES
from tiler.ui.print_settings import AXES
from tiler.ui.stages import Setting
from tiler.ui.tile_view import NOT_SAVED_YET, TileView

TO_BUILD = ("new", "outdated", "refit", "failed")                   # states of tiles that a build does something for
DOTS = {**COLOURS, "empty": "", "unknown": "", "unavailable": "", "refit": COLOURS["outdated"], "failed": COLOURS["problem"]}
SLOTS = 18                         # as many as the tiler can paint with; the Studio template usually has fewer


class Colour(NamedTuple):
    key: str
    label: str
    section: str                   # of project.toml
    file: str = ""                 # the layer that is painted; without it the colour isn't used
    same_as: str = ""              # the slot used when this one is left out


PAINTS = (
    Colour("BAMBU_SEA_FILAMENT", "Sea and base", "bambu"),
    Colour("LAND_BASE_FILAMENT", "Bare land", "land_modifier"),
    Colour("ALL_VEG_FILAMENT", "All vegetation", "vegetation", "ALL_VEG_PATH"),
    Colour("CROPS_FILAMENT", "Cropland", "vegetation", "CROPS_PATH"),
    Colour("FOREST_FILAMENT", "Forest", "vegetation", "FOREST_PATH"),
    Colour("SURFACE_WATER_FILAMENT", "Lakes and rivers", "surface_water", "SURFACE_WATER_PATH", "BAMBU_SEA_FILAMENT"),
    Colour("SURFACE_ICE_FILAMENT", "Glaciers", "glacier", "SURFACE_ICE_PATH"),
    Colour("UNMAPPED_FILAMENT", "Unmapped land", "unmapped", "UNMAPPED_PATH", "LAND_BASE_FILAMENT"),
    Colour("MARK_FILAMENT", "Back marks", "marks", "MARKS_ENABLED"),
)


def mark_on(project, key):
    """Whether a mark on the back (MARKS) is switched on; left out = as the older single switch says."""
    value = project.get(key)
    return bool(project.get("MARKS_ENABLED") if value is None else value)


def marks_on(project):
    return any(mark_on(project, k) for k in MARKS)
MARKS = ("MARK_ID_ENABLED", "MARK_ARROW_ENABLED")                   # each left out: as MARKS_ENABLED, the one switch of older projects
SWITCHES = (                       # (setting, section, text, help)
    ("MARK_ID_ENABLED", "marks", "Tile number (back)", "Inset, own filament"),
    ("MARK_ARROW_ENABLED", "marks", "North arrow (back)", "Inset, own filament"),
    ("BULLNOSE_ENABLED", "top_edge", "Rounded outer edge", "Extends slightly past the outermost border and grid"),
)
REFERENCE = (                      # HEIGHTS_FROM_LOWEST_LAND: (value, text, help)
    (False, "Sea level", "Heights from sea level"),
    (True, "Lowest terrain", "Map's lowest land just above the base (all tiles). Avoids a thick slab inland. Sea unchanged."),
)
EXTRAS = KEYS, LAYOUT                                               # in the list after the tiles, in this order
AT_REST = {"pending", "out of date", "up to date", "needs plate fitting"}       # statuses that also say whether the preview is ready


def template_colours(project):
    """The filament colours of the slicer template (a Bambu Studio project), in order; [] if there is no template or it doesn't say."""
    colours = parse_template_settings(read_template_raw(project.slicer_template)).get("filament_colour")
    return [str(c) for c in colours] if isinstance(colours, list) else []


def tile_colours(project):
    """{setting of a colour: (r, g, b)}: the filament in its slot, or the colour on the map if the template doesn't say."""
    filaments, on_map = template_colours(project), {la.key: la.fill for la in LAYERS} | {"": "#c9bfa5"}
    out = {}
    for c in PAINTS:
        slot = project.get(c.key) or (project.get(c.same_as) if c.same_as else None)
        known = isinstance(slot, int) and 0 < slot <= len(filaments)
        colour = QColor(filaments[slot - 1][:7] if known else on_map["BORDER_PATH"] if c.key == "BAMBU_SEA_FILAMENT" else on_map.get(c.file, "#808080"))
        out[c.key] = colour.red(), colour.green(), colour.blue()
    if not marks_on(project):                                       # then the back is plain
        out["MARK_FILAMENT"] = out["BAMBU_SEA_FILAMENT"]
    return out


def count_text(tags):
    """What the Build button builds: 3 tiles + bowties + layout"""
    n = sum(t not in EXTRAS for t in tags)
    return " + ".join(([f"{n} tile{'' if n == 1 else 's'}"] if n else []) + [t for t in EXTRAS if t in tags])


def _in_order(label):
    """2 before 10, also in names like B2 and B10."""
    return [(not part.isdigit(), int(part) if part.isdigit() else 0, part) for part in re.findall(r"[0-9]+|[^0-9]+", label)]


class SlotField(QComboBox):
    """A filament slot, with its colour in the Studio template."""

    def __init__(self, colours, value):
        super().__init__()
        slots = list(range(1, (len(colours) or SLOTS) + 1))
        for slot in slots if value in slots or value is None else [*slots, value]:
            known = slot <= len(colours)
            pixmap = QPixmap(14, 14)
            pixmap.fill(QColor("#9a9a9a") if known else Qt.GlobalColor.transparent)                # an outline, for white on white
            if known:
                painter = QPainter(pixmap)
                painter.fillRect(1, 1, 12, 12, QColor(colours[slot - 1][:7]))
                painter.end()
            self.addItem(QIcon(pixmap), f"Slot {slot}" if known or not colours else f"Slot {slot} (not in template)", slot)
        self.setCurrentIndex(self.findData(value))

    def wheelEvent(self, event):                                    # scrolling the page must not change settings
        event.ignore()


class GenerateTab(QWidget):
    changed = Signal()                                              # a setting

    def __init__(self, window):
        """window: the main window, for saving, for its questions and messages, and for the Prep tab's map, which checks what fits the printer."""
        super().__init__()
        self.window_, self.project, self.preview = window, None, window.prep_tab.preview
        self.tiles, self.items = {}, {}                             # {tag: {"label", "state", "text"}}, {tag: its line in the list}
        self._check = self._run = None                              # the processes
        self._asked = None                                          # tiles to build once the check is done
        self._stale = True                                          # the states on screen may be old
        self._filling = False                                       # ticks being set by the app
        self._opened = False                                        # the tab was opened, and the previews weren't brought up to date yet
        self.problem = ""

        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Tile", "Status"])
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.list.itemChanged.connect(self._ticked)
        self.list.itemDoubleClicked.connect(lambda item: self.open_tile())
        self.list.currentItemChanged.connect(self._current_changed)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        def button(text, action, tip=""):
            b = QPushButton(text)
            b.clicked.connect(lambda: action())
            b.setToolTip(tip)
            return b
        self.all_button = button("All", lambda: self.tick(self.tiles))
        self.none_button = button("None", lambda: self.tick(()))
        self.due_button = button("Out of date", lambda: self.tick(t for t in self.tiles if self.tiles[t]["state"] in TO_BUILD),
                                 "Not built or out of date")
        self.open_button = button("Open tile", self.open_tile, "Opens in the default 3MF app")
        self.folder_button = button("Show folder", self.open_folder)
        self.build_button = button("Build", self.build)
        self.stop_button = button("Stop", self.stop_clicked)
        self.check_button = button("Refresh", self.check)

        self.progress_text, self.progress = QLabel(), QProgressBar()
        self.log = QPlainTextEdit(readOnly=True, maximumBlockCount=10_000)
        self.log.setPlaceholderText("Log")
        self.panel = QScrollArea()
        self.panel.setWidgetResizable(True)
        self.panel.setFrameShape(QFrame.Shape.NoFrame)
        self.tile_view = TileView(lambda: not window.prep_tab.running, lambda: self.running, window.app_tab.tiles.value)
        window.app_tab.tiles.valueChanged.connect(self.tile_view.go_on)
        self.tile_view.working.connect(self._show_tiles)

        def row(*widgets):
            line = QHBoxLayout()
            for w in widgets:
                line.addWidget(w)
            line.addStretch(1)
            return line
        upper = QWidget()
        column = QVBoxLayout(upper)
        column.setContentsMargins(0, 0, 0, 0)
        column.addLayout(row(self.all_button, self.none_button, self.due_button))
        column.addWidget(self.list, 1)
        column.addWidget(self.note)
        column.addLayout(row(self.build_button, self.stop_button))
        column.addLayout(row(self.open_button, self.folder_button, self.check_button))
        lower = QWidget()
        column = QVBoxLayout(lower)
        column.setContentsMargins(0, 0, 0, 0)
        line = QHBoxLayout()
        line.addWidget(self.progress_text)
        line.addWidget(self.progress, 1)
        column.addLayout(line)
        column.addWidget(self.log, 1)
        left, right = QSplitter(Qt.Orientation.Vertical), QSplitter(Qt.Orientation.Vertical)
        split = QSplitter(Qt.Orientation.Horizontal)
        for splitter, parts, sizes in ((left, (upper, lower), (400, 300)), (right, (self.panel, self.tile_view), (300, 400)), (split, (left, right), (400, 700))):
            for i, part in enumerate(parts):
                splitter.addWidget(part)
                splitter.setStretchFactor(i, sizes[i])
            splitter.setSizes(sizes)
            splitter.setChildrenCollapsible(False)
        page = QVBoxLayout(self)
        page.addWidget(split)
        self.preview.grid_checked.connect(self._show_tiles)
        self._show_running()

    # ---------------------------------------------------------------- project
    def show_project(self, project):
        self.stop()
        self.project, self.tiles, self.problem, self._stale, self.heights = project, {}, "", True, None
        self.log.clear()
        self.tile_view.show_project(project, lambda: (tile_colours(project), self.fields["VERT_EXAG"].value(), self.fields["TEMPLATES_HEIGHT_MM"].value(),
                                                      self.fields["HEIGHT_CURVE"].value()))
        self._fill_list()
        self._show_settings()
        self.show_saved()
        self.refresh()

    def _set(self, key, value, section):
        if self.project and not self._filling:
            self.project.set(key, value, section=section)
            self.changed.emit()
            self.tile_view.redraw()

    # ---------------------------------------------------------------- settings
    def _show_settings(self):
        self.fields = {}
        page = QWidget()
        if self.project:
            p, form = self.project, QFormLayout(page)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            size, axis = p.get("PRINT_SIZE_MM"), dict(AXES).get(p.get("PRINT_SIZE_AXIS"), "")
            text = f"scale 1 : {p.get('SCALE'):,.0f}" if p.get("SCALE") else f"{size:g} mm along the {axis}" if size else "not set"
            change = QPushButton("Change...")
            change.setToolTip("Prep > Print and printer. A new size requires a prep rerun.")
            change.clicked.connect(self.window_.show_print_settings)
            self.size_text = QLabel(text)
            line = QHBoxLayout()
            for w in (self.size_text, change):
                line.addWidget(w)
            line.addStretch(1)
            form.addRow("Print size", line)

            value = p.get("VERT_EXAG")
            if value in ("", None):                                 # new projects: the suggested value until one is picked
                value = self.heights["factor"] if self.heights else FALLBACK_EXAG
            field = self.fields["VERT_EXAG"] = NumberField(Setting("VERT_EXAG", "", "number", maximum=100), value if isinstance(value, (int, float)) else 1)
            field.setMinimum(0.1)
            field.setPrefix("x ")
            field.setToolTip("Vertical / horizontal scale ratio")
            field.valueChanged.connect(lambda v: self._set("VERT_EXAG", v, "terrain"))
            form.addRow("Vertical exaggeration", field)
            self.heights_text, self.heights_button = QLabel(), QPushButton("Use")
            self.heights_text.setWordWrap(True)
            self.heights_text.setToolTip("From DEM relief and scale")
            self.heights_button.clicked.connect(lambda: self.fields["VERT_EXAG"].setValue(self.heights["factor"]))
            field.valueChanged.connect(self._show_heights)
            line = QHBoxLayout()
            line.addWidget(self.heights_text, 1)
            line.addWidget(self.heights_button)
            form.addRow("", line)
            self._show_heights()
            value = p.get("HEIGHT_CURVE")
            field = self.fields["HEIGHT_CURVE"] = NumberField(Setting("HEIGHT_CURVE", "", "number", zero="", maximum=CURVE_RANGE[1]), 1.0)
            field.setMinimum(CURVE_RANGE[0])
            field.setDecimals(2)
            field.setStepType(field.StepType.DefaultStepType)
            field.setSingleStep(0.05)
            field.setValue(value if isinstance(value, (int, float)) and not isinstance(value, bool) else 1.0)
            field.setToolTip("1 = linear. < 1 raises low ground, compresses peaks; highest point fixed.\nMap-wide (seams match). Suggestion uses the saved value.")
            field.valueChanged.connect(lambda v: self._set("HEIGHT_CURVE", v, "terrain"))
            form.addRow("Height curve", field)
            line, self.reference = QHBoxLayout(), QButtonGroup(page)
            lowest = bool(p.get("HEIGHTS_FROM_LOWEST_LAND"))
            for value, text, tip in REFERENCE:
                button = QRadioButton(text)
                button.setToolTip(tip)
                button.setChecked(value == lowest)
                self.reference.addButton(button)
                line.addWidget(button)
                if value:                                            # checked = heights from the lowest land, like a check box of its own
                    self.fields["HEIGHTS_FROM_LOWEST_LAND"] = button
                    button.toggled.connect(lambda on: self._switched("HEIGHTS_FROM_LOWEST_LAND", on, "terrain"))
            line.addStretch(1)
            form.addRow("Reference altitude", line)
            layer = p.get("LAYER_HEIGHT_ABOVE_SEA_MM") or 0.08
            value = p.get("COAST_STEP_MM")
            field = self.fields["COAST_STEP_MM"] = NumberField(Setting("COAST_STEP_MM", "", "number", unit="mm", maximum=10),
                                                               value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.24)   # defaults.toml
            field.setMinimum(layer)
            field.setStepType(field.StepType.DefaultStepType)
            field.setSingleStep(layer)
            field.setKeyboardTracking(False)                         # snapped to whole layers once typed, not on every key
            field.setToolTip(f"Added to all land. Whole layers ({layer:g} mm), so land starts on a layer boundary.")
            field.valueChanged.connect(lambda v, layer=layer: self._lift_set(v, layer))
            form.addRow("Land lift above sea", field)
            for key, section, text, tip in SWITCHES:
                value = p.get(key)
                box = self.fields[key] = QCheckBox(text)
                box.setChecked(mark_on(p, key) if key in MARKS else key == "BULLNOSE_ENABLED" if value is None else bool(value))
                box.setToolTip(tip)
                box.toggled.connect(lambda on, key=key, section=section: self._switched(key, on, section))
                form.addRow("", box)

            for key, text, tip in (("MOUNT_HOLE_DIAMETER_MM", "Mounting hole Ø", "Placement: Prep tab"),
                                   ("MOUNT_HOLE_DEPTH_MM", "Mounting hole depth", "From the back; solid up to sea level")):
                value = p.get(key)
                field = self.fields[key] = NumberField(Setting(key, "", "number", unit="mm", zero="= pocket depth" if "DEPTH" in key else "",
                                                               maximum=50), value if isinstance(value, (int, float)) else 0)
                field.setMinimum(0 if "DEPTH" in key else 0.5)
                field.tip = tip
                field.valueChanged.connect(lambda v, key=key: self._set(key, v or "", "mounting_holes"))
                form.addRow(text, field)

            value = p.get("TEMPLATES_HEIGHT_MM")
            field = self.fields["TEMPLATES_HEIGHT_MM"] = NumberField(Setting("TEMPLATES_HEIGHT_MM", "", "number", unit="mm", maximum=50),
                                                                     value if isinstance(value, (int, float)) else 5)
            field.setMinimum(0.2)
            field.setToolTip("Layout sheets. Outline: Prep tab")
            field.valueChanged.connect(lambda v: self._set("TEMPLATES_HEIGHT_MM", v, "mounting_templates"))
            form.addRow("Layout thickness", field)

            colours = template_colours(p)
            for c in PAINTS:
                field = self.fields[c.key] = SlotField(colours, p.get(c.key) or (p.get(c.same_as) if c.same_as else None))
                field.currentIndexChanged.connect(lambda _i, c=c, field=field: self._slot_picked(c, field.currentData()))
                form.addRow(c.label, field)
            self._enable_colours()
            self.colours_note = QLabel("" if colours else "Slicer template has no filament colours.")
            self.colours_note.setWordWrap(True)
            self.colours_note.setVisible(not colours)
            form.addRow("", self.colours_note)

            field = self.fields["OUTPUT_FOLDER"] = QLineEdit(str(p.get("OUTPUT_FOLDER") or ""))
            field.setToolTip("Relative to project folder. Existing tiles stay in place.")
            field.setPlaceholderText(p.default_output)
            field.textChanged.connect(lambda text: self._set("OUTPUT_FOLDER", text.strip() or p.default_output, "paths"))
            form.addRow("Output folder", field)
        self._settings_stale = False
        self.panel.setWidget(page)

    def _show_heights(self):
        """The exaggeration that suits the map, once its heights are there."""
        if self.project:
            auto = self.project.get("VERT_EXAG") in ("", None)      # the suggested value is used until another is picked
            if auto and self.heights and self.fields["VERT_EXAG"].value() != self.heights["factor"]:
                was, self._filling = self._filling, True
                self.fields["VERT_EXAG"].setValue(self.heights["factor"])
                self._filling = was
                self.tile_view.redraw()
            self.heights_text.setText((f"Suggested: × {self.heights['text']}" + (" (active until changed)" if auto else "")) if self.heights else
                                      "Suggestion pending DEM" + (f". × {FALLBACK_EXAG:g} until then." if auto else "."))
            self.heights_button.setVisible(bool(self.heights))
            self.heights_button.setEnabled(bool(self.heights) and self.fields["VERT_EXAG"].value() != self.heights["factor"])

    def _lift_set(self, value, layer):
        """COAST_STEP_MM, snapped to whole layers above sea."""
        snapped = round(max(1, round(value / layer)) * layer, 4)
        if abs(snapped - value) > 1e-6:
            self.fields["COAST_STEP_MM"].setValue(snapped)          # comes back here with the snapped value
            return
        self._set("COAST_STEP_MM", snapped, "terrain")

    def _switched(self, key, on, section):
        if key in MARKS and self.project and not self._filling:
            for other in MARKS:                                     # an older project's single switch stays, but no longer counts
                if other != key and self.project.get(other) is None:
                    self.project.set(other, mark_on(self.project, other), section=section)
        self._set(key, on, section)
        self._enable_colours()
        if key in NOT_SAVED_YET:                                    # the previews show it at once; those on their way with the old value are stopped
            self._make_previews()

    def _slot_picked(self, colour, slot):
        self._set(colour.key, slot, colour.section)
        for c in PAINTS:                                            # those that go along with this one
            if c.same_as == colour.key and not self.project.get(c.key):
                field = self.fields[c.key]
                field.blockSignals(True)
                field.setCurrentIndex(field.findData(slot))
                field.blockSignals(False)

    def _enable_colours(self):
        for key in ("MOUNT_HOLE_DIAMETER_MM", "MOUNT_HOLE_DEPTH_MM"):
            used = bool(self.project.get("MOUNT_POINTS_PATH"))
            self.fields[key].setEnabled(used)
            self.fields[key].setToolTip(self.fields[key].tip if used else "No mounting holes: add the stage in Prep")
        for c in PAINTS:
            used = not c.file or (marks_on(self.project) if c.file == "MARKS_ENABLED" else bool(self.project.get(c.file)))
            self.fields[c.key].setEnabled(used)
            self.fields[c.key].setToolTip("" if used else "Not used")

    def settings_changed(self):
        """The Prep tab changed the print size, the printer or the slicer template (whose filament colours are shown here): shown anew when
        this tab is opened."""
        self._settings_stale = True

    # ---------------------------------------------------------------- the tiles
    @property
    def ticked(self):
        return [tag for tag, item in self.items.items() if item.checkState(0) == Qt.CheckState.Checked]

    def tick(self, tags):
        tags = {t for t in tags if self.tiles[t]["state"] != "unavailable"}
        self._filling = True
        for tag, item in self.items.items():
            item.setCheckState(0, Qt.CheckState.Checked if tag in tags else Qt.CheckState.Unchecked)
        self._filling = False
        self._show_tiles()

    def _ticked(self, _item, column):
        if not self._filling and column == 0:
            self._show_tiles()

    def _current_changed(self):
        if not self._filling:
            self._show_running()
            self._show_tile()

    def _show_tile(self):
        """The current line of the list in the tile preview."""
        item = self.list.currentItem()
        tag = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        self.tile_view.show_tile(tag if tag and self.tiles[tag]["state"] != "unavailable" else None, item.text(0) if item else "")

    def _update_previews(self):
        """Once each time the tab is opened, as soon as the tiles are known and no prep stage is replacing files."""
        if self._opened and self.isVisible() and not self._check and not self._stale and not self.window_.prep_tab.running:
            self._opened = False
            self._make_previews()

    def _make_previews(self):
        """Those that are missing or out of date. The old ones stay until the new ones are there."""
        self.tile_view.update_all([tag for tag in self.items if self.tiles[tag]["state"] != "unavailable"])

    def _fill_list(self):
        """One line for each tile, then the keys of the connectors and the layout. Ticks stay; at first, what isn't built or is out of date is ticked, but not a new layout:
        not everybody wants one."""
        ticked = set(self.ticked)
        before = set(self.items)
        current = self.list.currentItem() and self.list.currentItem().data(0, Qt.ItemDataRole.UserRole)
        self._filling = True
        self.list.clear()
        self.items = {}
        for tag, t in sorted(self.tiles.items(), key=lambda x: (EXTRAS.index(x[0]) + 1 if x[0] in EXTRAS else 0, _in_order(x[1]["label"]))):
            item = self.items[tag] = QTreeWidgetItem([t["label"], ""])
            item.setData(0, Qt.ItemDataRole.UserRole, tag)
            on = tag in ticked and t["state"] != "unavailable" if tag in before else t["state"] in TO_BUILD and (tag, t["state"]) != (LAYOUT, "new")
            item.setDisabled(t["state"] == "unavailable")
            if tag == KEYS:
                item.setToolTip(0, "Tile keys, as many plates as needed. Layout keys shown too (in layout.3mf)")
            if tag == LAYOUT:
                item.setToolTip(0, "Wall templates, one plate per tile, holes and pockets cut through: marks tile and screw positions")
            item.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
            self.list.addTopLevelItem(item)
        if self.items:                                              # the first one at first
            self.list.setCurrentItem(self.items[current if current in self.items else next(iter(self.items))])
        self._filling = False
        self._show_tiles()
        self._show_tile()

    def _show_tiles(self):
        unfit = {t.tag: t.why_not for t in self.preview.grid.tiles if t.fits is False} if self.preview.grid else {}
        self._filling = True
        for tag, item in self.items.items():
            t = self.tiles[tag]
            if self.tile_view.works_on(tag) and t["state"] != "running" and not (self.running and tag in self._todo):       # building it says more
                t = {"state": "running", "text": "building preview"}
            elif t["text"] in AT_REST and self.tile_view.is_ready(tag):
                t = t | {"text": f"{t['text']}: preview ready"}
            item.setIcon(1, self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning) if t.get("warnings") or tag in unfit and t["state"] != "running"
                         else _dot(DOTS[t["state"]]))
            item.setText(1, capital(t["text"]) + (", too big for plate" if tag in unfit else ""))
            item.setToolTip(1, "\n".join([capital(t["text"]), *t.get("warnings", ()), *([unfit[tag]] if tag in unfit else [])]))
        self._filling = False
        self._show_running()

    def _file(self, tag):
        """As build_tiles.output_path: for PrusaSlicer the keys and the layout are folders, a file per plate."""
        if tag in (KEYS, LAYOUT):
            name = Path(self.project.get("DOVETAIL_KEYS_FILE") or "dovetail_keys.3mf") if tag == KEYS else Path(LAYOUT + ".3mf")
            return self._folder() / (name.stem if self.project.get("SLICER") == "prusa" else name.name)
        ending = ".stl" if self.project.get("OUTPUT_FORMAT") == "stl" else ".3mf"
        return self._folder() / (tag + ending)

    def _folder(self):
        return self.project.folder / (self.project.get("OUTPUT_FOLDER") or "")

    def open_tile(self):
        item = self.list.currentItem()
        if item is not None:
            self._open(self._file(item.data(0, Qt.ItemDataRole.UserRole)))

    def open_folder(self):
        self._open(self._folder())

    def _open(self, path):
        if path.exists() and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.window_.error("The file can't be opened", f"No program was found for {path}")

    # ---------------------------------------------------------------- state
    def show_saved(self):
        """What the line under the list says. The tiler runs from the files, so the states are those of the saved project."""
        unsaved = bool(self.project and self.project.modified)
        self.note.setText("\n".join(t for t in (self.problem, "Unsaved changes: list shows saved project." if unsaved else "") if t))
        self.note.setVisible(bool(self.note.text()))

    @property
    def running(self):
        return self._run is not None

    def _show_running(self):
        busy = self.running or self._asked is not None
        n = len(self.ticked)
        for b in (self.all_button, self.none_button, self.due_button):
            b.setEnabled(bool(self.items))
        self.build_button.setText(f"Build {count_text(self.ticked)}" if n else "Build")
        self.build_button.setEnabled(n > 0 and not busy)
        self.stop_button.setEnabled(busy)
        self.check_button.setEnabled(self.project is not None and not busy and self._check is None)
        item = self.list.currentItem()
        self.open_button.setEnabled(item is not None and self._file(item.data(0, Qt.ItemDataRole.UserRole)).exists())
        self.folder_button.setEnabled(self.project is not None and self._folder().is_dir())
        working = busy or self._check is not None
        self.progress.setVisible(working)
        self.progress_text.setVisible(working)
        if working and not self.running:
            self.progress_text.setText("Checking")
            self.progress.setRange(0, 0)                            # moving: no telling how long

    def showEvent(self, event):
        super().showEvent(event)
        if not event.spontaneous():                                 # not when the window comes back from being minimized
            self._opened = True
        if self.project:
            self._enable_colours()                                  # the Prep tab may have added or removed layers
            stale = self._settings_stale
            if not self.project.modified or stale:
                self._show_settings()                               # the print size may be another, or the template was saved again
            if stale:
                self.tile_view.redraw()                             # the template's colours, at once, saved or not
        self._show_tiles()
        if self._stale:
            self.check()
        self.preview.refresh(hidden_grid=True)
        self._update_previews()

    def refresh(self):
        """The saved project or its layers may have changed: check now if the tab is open, else when it is."""
        self._stale = True
        if self.isVisible():
            self.check()

    def check(self):
        """Ask the core what is built and up to date. Takes a few seconds, in a process of its own."""
        if self.project is None or self.running or self.window_.prep_tab.running:
            return                                                  # after a build or a prep run there is another check
        self.stop_check()
        self._stale = False
        self._check = p = BuildProcess(self.project.folder / FILES["project"], ["--status"], self)
        self.problem, self._told = "", False
        p.event.connect(self._got_status)
        p.ended.connect(self._check_ended)
        self.show_saved()
        self._show_running()
        p.start()

    def stop_check(self):
        """Not any more: the files it reads are about to be replaced."""
        if self._check:
            self._check.stop()
            self._check.deleteLater()
            self._check, self._stale = None, True
            self._show_running()

    def _got_status(self, event):
        if event["event"] == "status":
            failed = {tag: t.get("seen") for tag, t in self.tiles.items() if t["state"] == "failed"}
            kept = {tag: t.get("warnings", []) for tag, t in self.tiles.items()}
            self.tiles = {t["tag"]: {**t, "warnings": kept.get(t["tag"], []) if t["state"] == "current" else []} for t in event["tiles"]
                          if t["state"] != "off"}                   # no layout without the prep stage for its outline
            for tag in failed.keys() & self.tiles.keys():           # said until it is built, or its settings or input files change
                now = [self.tiles[tag].get(k) for k in ("state", "text", "sig")]
                if now[0] in TO_BUILD and failed[tag] in (None, now):           # None: the first check after the error
                    self.tiles[tag] |= {"state": "failed", "text": "error: see below", "seen": now}
            self.problem, self._told, self.heights = event["problem"], True, event.get("heights")
            self._show_heights()
            self._fill_list()

    def _check_ended(self, ok):
        check, self._check = self._check, None
        asked, self._asked = self._asked, None
        if not ok and not self._told:                               # it didn't get as far as the tiles
            text = check.output.strip()
            self.problem = text.splitlines()[-1] if "Traceback" in text else text
            self.tiles = {}
            self._fill_list()
        check.deleteLater()
        self.preview.refresh(hidden_grid=True)
        self.show_saved()
        self._show_running()
        if asked and ok:
            self._start([tag for tag in asked if tag in self.tiles])
        self._update_previews()                                     # last: a build goes first
        self.tile_view.go_on()                                      # those that waited for one

    # ---------------------------------------------------------------- build
    def build(self):
        """Build the ticked tiles. The state is checked first if it may be old: it says what would be replaced."""
        if self.running or self._asked is not None or not self.window_.may_build():
            return
        tags = self.ticked
        if not self.project.get("OUTPUT_FOLDER"):
            self._set("OUTPUT_FOLDER", self.project.default_output, "paths")
        if self.project.modified and not self.window_.save():
            return
        if self._stale or self._check:
            self._asked = tags
            if not self._check:
                self.check()
            self._show_running()
        else:
            self._start(tags)

    def _start(self, tags):
        if not tags:
            return
        options, by_state = [], {}
        for tag in tags:
            by_state.setdefault(self.tiles[tag]["state"], []).append(tag)

        def names(some):
            tiles, extras = [t for t in some if t not in EXTRAS], [{KEYS: "the bowties", LAYOUT: "the layout"}[t] for t in EXTRAS if t in some]
            if not tiles:
                return capital(" and ".join(extras)) + (" is" if some == [LAYOUT] else " are")
            labels = ", ".join(self.tiles[t]["label"] for t in tiles[:12]) + (", ..." if len(tiles) > 12 else "")
            return f"{' and '.join([f'Tile{'s' if len(tiles) > 1 else ''} {labels}', *extras])} {'are' if len(some) > 1 else 'is'}"
        done = by_state.get("current", []) + by_state.get("empty", [])
        if done:
            if len(done) == len(tags):
                if not self.window_.ask(f"{names(done)} up to date.", "Build again all the same?", "Build again"):
                    return
                options = ["--rebuild"]
            else:
                choice = self.window_.choose(f"{names(done)} up to date.", "Build again all the same?", ["Build only the others", "Build all of them"])
                if choice is None:
                    return
                if choice == 0:
                    tags = [t for t in tags if t not in done]
                else:
                    options = ["--rebuild"]
        old = [t for t in by_state.get("outdated", ()) if self._file(t).exists()]
        if old and not self.window_.ask(f"{names(old)} there already, built with other settings or input files.",
                                        "Replace? To keep the old ones, change the output folder first.", "Replace"):
            return
        if self.running or not self.window_.may_build():            # something may have started behind the question
            return
        self._run = p = BuildProcess(self.project.folder / FILES["project"], ["--workers", str(self.window_.app_tab.tiles.value()), "--tiles", *tags, *options], self)
        self._todo, self._line = set(tags), ""
        for tag in tags:
            self.tiles[tag] |= {"state_before": self.tiles[tag]["state"], "text_before": self.tiles[tag]["text"], "text": "queued", "warnings": []}
        p.text.connect(self._heard)
        p.event.connect(self._progress)
        p.ended.connect(self._run_ended)
        self.progress.setRange(0, len(tags))
        self.progress.setValue(0)
        self.progress_text.setText("Loading layers")
        self._show_tiles()
        p.start()

    def _heard(self, text):
        *lines, self._line = (self._line + text).split("\n")
        add_text(self.log, "".join(f"{line.rstrip()}\n" for line in lines if line.strip()))

    def _progress(self, event):
        if event["event"] == "step":
            self.progress_text.setText(event["text"])
        elif event["event"] == "progress" and event["label"] != "Tiles":
            self.progress_text.setText(event["label"])
        elif event["event"] == "tile" and event["tag"] in self.tiles:
            tag, state = event["tag"], event["state"]
            if state == "running":
                self.tiles[tag] |= {"state": "running", "text": f"running: {event['text']}" if event["text"] else "running"}
            else:
                self._todo.discard(tag)
                self.tiles[tag] |= {"ok": {"state": "current", "text": f"done: {event['text']}"},
                                    "skip": {"state": "empty", "text": f"skipped: {event['text']}"},
                                    "fail": {"state": "failed", "text": "error: see below", "seen": None}}[state] | {"warnings": event["warnings"]}
                if state != "fail":
                    self._filling = True
                    self.items[tag].setCheckState(0, Qt.CheckState.Unchecked)          # what is left ticked is what is left to do
                    self._filling = False
            self.progress.setValue(self.progress.maximum() - len(self._todo))
            going = sum(t["state"] == "running" for t in self.tiles.values())
            self.progress_text.setText(f"{going} running, {max(0, len(self._todo) - going)} queued" if self._todo else "Finishing")
            self._show_tiles()

    def _run_ended(self, ok):
        self._heard("\n\n")
        self._run.deleteLater()
        self._run = None
        for tag in self._todo:                                      # it ended before they were done: out of memory, a missing file, ...
            self.tiles[tag] |= {"state": "failed", "text": "error: see below", "seen": None}
        failed = sum(t["state"] == "failed" for t in self.tiles.values())
        add_text(self.log, "\n" if ok and not failed else "Stopped by an error, see above.\n\n" if not ok else f"{failed} failed, see above.\n\n")
        self._show_tiles()
        self.check()

    def stop_clicked(self):
        was_running = self.running
        self._stop_build()
        if was_running:
            add_text(self.log, "\nStopped. Finished tiles are kept.\n\n")
        self.check()

    def stop(self):
        """End whatever runs, without a word."""
        self._stop_build()
        self.tile_view.stop()

    def _stop_build(self):
        self._asked = None
        self.stop_check()
        if self._run:
            self._run.stop()
            self._run.deleteLater()
            self._run = None
            for tag in self._todo:
                t = self.tiles[tag]
                t |= {"state": t["state_before"], "text": t["text_before"]}
            self._show_tiles()
        self._show_running()
