"""The Prep tab: the stages that make the tiler's input layers, with their state, settings, a run button, what they say, and a map of the result.

Stages run from a queue, each in a process of its own, several at a time: a stage starts when nothing it reads is still to be made, and nothing
that is running reads what it makes."""
import json

from PySide6.QtCore import QLocale, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap, QTextCursor
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QListWidget, QPlainTextEdit, QProgressBar, QPushButton, QRadioButton, QScrollArea, QSplitter, QStackedWidget, QStyle,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from tiler.core.print_sizes import SIZES, default_mm, on_ground
from tiler.core.sources import shared_folder
from tiler.core.take_in import take_in
from tiler.ui import neighbours
from tiler.ui.by_hand import ByHandBox, DownloadsWatch, DropPage
from tiler.core import gpkg_extent
from tiler.ui.open_file import KEY as QGIS_KEY, open_file, qgis_program
from tiler.ui.prep_process import PrepProcess
from tiler.ui.preview import Preview
from tiler.ui.project import FILES, STAGE_RESULTS, ProjectError
from tiler.ui.print_settings import VECTOR_FILTER, PathField, PrintSettings
from tiler.ui.stages import BY_NAME, CHOICES, RADIOS, STAGES, before_of, can_run, shown

RASTER_FILTER = "Rasters (*.tif *.tiff *.img *.vrt);;Packed downloads (*.zip *.tar *.gz *.tgz);;All files (*)"
MASK_FILTER = ("Vector layers or rasters (*.gpkg *.shp *.geojson *.tif *.tiff *.img *.vrt);;Packed downloads (*.zip *.tar *.gz *.tgz);;"
               "All files (*)")
COLOURS = {"current": "#2e9e4f", "outdated": "#e0a100", "new": "#e0a100", "waiting": "#e0a100", "problem": "#d03a3a", "running": "#2f7fd6"}
NOT_SAVED_YET = ("PRINT_SIZE_MM", "PRINT_SIZE_AXIS")                 # these count for the states as they are in the window, saved or not


def _dot(colour):
    """A coloured dot for the list; the words next to it say the same."""
    pixmap = QPixmap(12, 12)
    pixmap.fill(Qt.GlobalColor.transparent)
    if colour:
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colour))
        painter.drawEllipse(1, 1, 10, 10)
        painter.end()
    return QIcon(pixmap)


def capital(text):
    """With a capital first letter, unless it starts with a file name or a setting."""
    first = text.split(" ")[0].rstrip(".:,")
    return text if any(c in first for c in "._/\\") else text[:1].upper() + text[1:]


def add_text(log, text):
    """At the end of a log, without pulling the user away from what they scrolled to."""
    bar = log.verticalScrollBar()
    follow = bar.value() >= bar.maximum() - 2
    cursor = QTextCursor(log.document())
    cursor.movePosition(QTextCursor.MoveOperation.End)
    cursor.insertText(text)
    if follow:
        bar.setValue(bar.maximum())


# ---------------------------------------------------------------- fields
UNSET = -0.0001                                                     # below 0, the lowest a field with a value of its own can go


class NumberField(QDoubleSpinBox):
    def __init__(self, setting, value, unset=""):
        """unset: what to show when the setting is not set (value UNSET); without it, the field has no such state."""
        super().__init__(decimals=0 if setting.kind == "whole" else 4, maximum=setting.maximum)
        self.setLocale(QLocale.c())                                 # decimal point on every system, like the TOML files
        if unset:
            self.setMinimum(UNSET)
        self.setSpecialValueText(unset or setting.zero)
        if setting.unit:
            self.setSuffix(f" {setting.unit}")
        self.setStepType(QDoubleSpinBox.StepType.AdaptiveDecimalStepType if setting.kind == "number" else QDoubleSpinBox.StepType.DefaultStepType)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumWidth(160)
        self.setValue(value)

    def textFromValue(self, value):
        return f"{value:.4f}".rstrip("0").rstrip(".") if self.decimals() else f"{value:.0f}"

    def wheelEvent(self, event):                                    # scrolling the page must not change settings
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


class ChoiceField(QComboBox):
    def wheelEvent(self, event):                                    # as above
        event.ignore()


class RadioField(QWidget):
    """A few choices side by side, one picked; an unknown or missing value picks the first."""
    changed = Signal(str)

    def __init__(self, choices, value):
        super().__init__()
        self.group, self.buttons = QButtonGroup(self), {}
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        for v, text in choices:
            button = self.buttons[v] = QRadioButton(text)
            self.group.addButton(button)
            row.addWidget(button)
            button.toggled.connect(lambda on, v=v: on and self.changed.emit(v))
        row.addStretch(1)
        self.buttons.get(value, self.buttons[choices[0][0]]).setChecked(True)

    def value(self):
        return next(v for v, b in self.buttons.items() if b.isChecked())


class ClassesField(QWidget):
    """Class numbers, separated by commas. Only a list that can be read is taken over."""
    changed = Signal(list)

    def __init__(self, value):
        super().__init__()
        self.edit, self.note = QLineEdit(", ".join(map(str, value or []))), QLabel()
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.edit)
        column.addWidget(self.note)
        self.note.hide()
        self.edit.textChanged.connect(self._edited)

    def _edited(self, text):
        words = text.replace(",", " ").split()
        good = bool(words) and all(w.isascii() and w.isdigit() for w in words)
        self.note.setText("" if good else "Integers only, e.g. 41, 42, 43. Previous list kept.")
        self.note.setVisible(not good)
        if good:
            self.changed.emit([int(w) for w in words])


def sources_start(project):
    """Where to start looking for source data."""
    shared = shared_folder(project.folder)
    return shared if shared.is_dir() else project.folder


class FileListField(QWidget):
    """A list of source files."""
    changed = Signal(list)

    def __init__(self, title, file_filter, project, value):
        super().__init__()
        self.title, self.file_filter, self.project = title, file_filter, project
        self.list = QListWidget()
        self.list.setMaximumHeight(90)
        self.list.addItems([str(v) for v in value or []])
        column = QVBoxLayout()
        self.buttons = {}
        for text, action in (("Add...", self.browse), ("Add folder...", self.browse_folder), ("Remove", self.remove), ("Move up", self.move_up)):
            button = self.buttons[text] = QPushButton(text)
            button.clicked.connect(action)
            column.addWidget(button)
        column.addStretch(1)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.list, 1)
        row.addLayout(column)
        self.list.currentRowChanged.connect(self._enable)
        self._enable()

    def values(self):
        return [self.list.item(i).text() for i in range(self.list.count())]

    def browse(self):
        paths, _ = QFileDialog.getOpenFileNames(self, self.title, str(sources_start(self.project)), self.file_filter)
        self.add(paths)

    def browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, self.title, str(sources_start(self.project)))
        self.add([folder] if folder else [])

    def add(self, paths):
        if paths:
            self.list.addItems([self.project.to_setting(p) for p in paths])
            self._changed()

    def remove(self):
        self.list.takeItem(self.list.currentRow())
        self._changed()

    def move_up(self):
        row = self.list.currentRow()
        self.list.insertItem(row - 1, self.list.takeItem(row))
        self.list.setCurrentRow(row - 1)
        self._changed()

    def _enable(self):
        self.buttons["Remove"].setEnabled(self.list.currentRow() >= 0)
        self.buttons["Move up"].setEnabled(self.list.currentRow() > 0)

    def _changed(self):
        self._enable()
        self.changed.emit(self.values())


def size_unset(key, project):
    """What a size on the print is when it is not set, in words; "" for any other setting."""
    for stage, sizes in SIZES.items():
        for size in sizes:
            if size.print == key:
                mm = default_mm(size, float(project.get("NOZZLE_MM") or 0.4), on_ground(stage, lambda k: project.get(k, which="prep")))
                return f"from the nozzle: {mm:.2g} mm{'²' if size.power == 2 else ''}" if mm else "off"
    return ""


def _layers(text):
    names = [w.strip() for w in text.split(",") if w.strip()]
    return names if len(names) > 1 else (names[0] if names else "")


def _filters(text):
    """One filter, or a list of them (one per file; empty ones count)."""
    parts = [w.strip() for w in text.split(";")]
    return parts if len(parts) > 1 else parts[0]


def make_field(setting, project, change):
    """The field for one setting, filled in; `change` is called with every new value."""
    value = project.get(setting.key, which="project" if setting.section else "prep")
    if unset := size_unset(setting.key, project):
        field = NumberField(setting, value if isinstance(value, (int, float)) else UNSET, unset)
        field.valueChanged.connect(lambda v: change("" if v < 0 else v))
    elif setting.kind in ("number", "whole"):
        number = value if isinstance(value, (int, float)) and not isinstance(value, bool) else setting.default
        field = NumberField(setting, number)
        whole = setting.kind == "whole"
        optional = setting.key == "DEM_RES_M"                       # 0 means "not set" here
        field.valueChanged.connect(lambda v: change("" if optional and not v else int(v) if whole else v))
    elif setting.kind in ("vector", "raster", "mask", "edits"):
        field = PathField(setting.label, {"raster": RASTER_FILTER, "mask": MASK_FILTER}.get(setting.kind, VECTOR_FILTER),
                          "made by the first run" if setting.kind == "edits" else "not found",
                          start=None if setting.kind == "edits" else sources_start(project))
        field.show_setting(project, value)
        field.changed.connect(change)
    elif setting.kind == "rasters":
        field = FileListField(setting.label, RASTER_FILTER, project, value)
        field.changed.connect(change)
    elif setting.kind in ("vectors", "masks"):                      # a list in the file only if there are several
        field = FileListField(setting.label, MASK_FILTER if setting.kind == "masks" else VECTOR_FILTER, project, value if isinstance(value, list) else [value] if value else [])
        field.changed.connect(lambda paths: change(paths if len(paths) > 1 else paths[0] if paths else ""))
    elif setting.kind == "classes":
        field = ClassesField(value)
        field.changed.connect(change)
    elif setting.kind == "layers":                                  # one name, or several separated by commas (a list in the file)
        field = QLineEdit(", ".join(value) if isinstance(value, list) else str(value or ""))
        field.textChanged.connect(lambda text: change(_layers(text)))
    elif setting.kind == "filters":                                 # one filter, or one per file separated by ; (a list in the file)
        field = QLineEdit("; ".join(value) if isinstance(value, list) else str(value or ""))
        field.textChanged.connect(lambda text: change(_filters(text)))
    elif setting.kind in CHOICES:
        field = ChoiceField()
        choices = CHOICES[setting.kind]
        field.addItems(choices if value in choices else [str(value), *choices])
        field.setCurrentText(str(value))
        field.currentTextChanged.connect(change)
    elif setting.kind in RADIOS:
        field = RadioField(RADIOS[setting.kind], value)
        field.changed.connect(change)
    elif setting.kind == "toggle":
        field = QCheckBox()
        field.setChecked(value is True)
        field.toggled.connect(change)
    else:
        field = QLineEdit(str(value or ""))
        field.textChanged.connect(lambda text: change(text.strip()))
    return field


# ---------------------------------------------------------------- tab
class PrepTab(QWidget):
    changed = Signal()                                              # a setting
    ran = Signal()                                                  # stages ended, or were stopped: there may be new results

    def __init__(self, window):
        """window: the main window, for saving and for its questions and messages."""
        super().__init__()
        self.window_, self.project = window, None
        self.status = {}                                            # {stage: what the core reported}; empty = not known
        self.fields = {}                                            # {key: field} of the stage on screen
        self._check = None                                          # the process that finds out the states
        self._runs, self._queue = {}, {}                            # {stage: its process}, {stage waiting for its turn: options for the core}
        self._doing, self._lines = {}, {}                           # of the running stages: what they are at, the line they are writing
        self._finished, self._failed = [], []                       # stages of this run
        self._trouble = {}                                          # {stage: what to show after an error}, also when the run is over; see _forget_trouble
        self._asking = False                                        # a question is open: start nothing meanwhile
        self._todo = None                                           # what to put in the queue once the check is done
        self._stale = True                                          # the status on screen may be old
        self._live = {}                                             # the NOT_SAVED_YET settings it was worked out with that aren't saved
        self._by_hand_shown = None                                  # the files to get by hand the panel shows
        self.watch = DownloadsWatch(self)
        self.watch.taken.connect(self._took)

        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Stage", "Status"])
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.items = {}
        for s in STAGES:
            item = self.items[s.name] = QTreeWidgetItem([s.label, ""])
            item.setData(0, Qt.ItemDataRole.UserRole, s.name)
            self.list.addTopLevelItem(item)
        self.list.setCurrentItem(self.items["print"])
        self.list.currentItemChanged.connect(lambda: self._show_stage())

        self.run_all_button = QPushButton("Run all out of date")
        self.run_all_button.clicked.connect(lambda: self.run())
        self.stop_button = QPushButton("Stop")
        self.stop_button.clicked.connect(self.stop_clicked)
        self.check_button = QPushButton("Refresh")
        self.check_button.clicked.connect(self.check)
        window.app_tab.stages.valueChanged.connect(self._at_once_changed)
        self.note = QLabel()                                        # about the whole list: a problem, or unsaved changes
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.problem = ""

        self.panel = QScrollArea()
        self.panel.setWidgetResizable(True)
        self.panel.setFrameShape(QFrame.Shape.NoFrame)

        self.progress_text, self.progress = QLabel(), QProgressBar()
        self.log = QPlainTextEdit(readOnly=True, maximumBlockCount=10_000)
        self.log.setPlaceholderText("Log")

        buttons = QHBoxLayout()
        for b in (self.run_all_button, self.stop_button, self.check_button):
            buttons.addWidget(b)
        buttons.addStretch(1)
        upper = QWidget()
        column = QVBoxLayout(upper)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.list, 1)
        column.addWidget(self.note)
        column.addLayout(buttons)
        lower = QWidget()
        column = QVBoxLayout(lower)
        column.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(self.progress_text)
        row.addWidget(self.progress, 1)
        column.addLayout(row)
        column.addWidget(self.log, 1)
        self.preview = Preview()                                    # the Generate tab shows the same one while it is open
        self.map_place = QWidget()
        QVBoxLayout(self.map_place).setContentsMargins(0, 0, 0, 0)
        self.map_place.layout().addWidget(self.preview)
        self.preview.grid_checked.connect(self._show_status)
        left, right = QSplitter(Qt.Orientation.Vertical), QSplitter(Qt.Orientation.Vertical)
        split = QSplitter(Qt.Orientation.Horizontal)
        for splitter, parts, sizes in ((left, (upper, lower), (300, 400)), (right, (self.panel, self.map_place), (300, 400)), (split, (left, right), (400, 700))):
            for i, part in enumerate(parts):
                splitter.addWidget(part)
                splitter.setStretchFactor(i, sizes[i])
            splitter.setSizes(sizes)
            splitter.setChildrenCollapsible(False)

        missing = QWidget()                                         # for a project without a prep.toml: only the print settings
        column = QVBoxLayout(missing)
        text = QLabel("No prep.toml: input layers are external.")
        self.create_button = QPushButton("Create prep.toml")
        self.create_button.clicked.connect(self.create_prep)
        self.print_form, self.missing_place = None, QVBoxLayout()
        column.addLayout(self.missing_place)
        column.addStretch(1)
        column.addWidget(text, 0, Qt.AlignmentFlag.AlignCenter)
        column.addWidget(self.create_button, 0, Qt.AlignmentFlag.AlignCenter)
        column.addStretch(1)

        self.pages = QStackedWidget()
        self.pages.addWidget(split)
        self.pages.addWidget(missing)
        page = QVBoxLayout(self)
        page.addWidget(self.pages)
        self._show_running()

    # ---------------------------------------------------------------- project
    def show_project(self, project):
        self.stop()
        self.project, self.status, self.problem, self._stale = project, {}, "", True
        self._trouble, self._live = {}, {}
        self.watch.want(None, [])
        self.log.clear()
        self.pages.setCurrentIndex(0 if project is None or project.has("prep") else 1)
        while self.missing_place.count():
            self.missing_place.takeAt(0).widget().deleteLater()
        if project and not project.has("prep"):
            title = QLabel(BY_NAME["print"].label)
            font = title.font()
            font.setBold(True)
            title.setFont(font)
            self.missing_place.addWidget(title)
            self.missing_place.addWidget(self._print_form())
        self.list.setCurrentItem(self.items["print"])               # first, and what a new project needs first
        self._show_status()
        self._show_stage()
        self.show_saved()
        self.preview.show_project(project)
        self.refresh()

    def create_prep(self):
        try:
            self.project.add_prep()
        except ProjectError as e:
            self.window_.error("prep.toml can't be created", str(e))
            return
        self.show_project(self.project)

    @property
    def stage(self):
        return BY_NAME[self.list.currentItem().data(0, Qt.ItemDataRole.UserRole)]

    def _in_use(self, stage):
        return not stage.optional or self.project.has_stage(stage.name)

    # ---------------------------------------------------------------- the stage on screen
    def _show_stage(self):
        self.fields, self.buttons = {}, {}
        page = DropPage()
        page.dropped.connect(self._take)
        column = QVBoxLayout(page)
        self._by_hand_shown = None
        if self.project and self.project.has("prep"):
            stage, used = self.stage, self._in_use(self.stage)
            title = QLabel(stage.label)
            font = title.font()
            font.setBold(True)
            font.setPointSizeF(font.pointSizeF() * 1.2)
            title.setFont(font)
            about = QLabel(stage.about)
            about.setWordWrap(True)
            column.addWidget(title)
            column.addWidget(about)
            row = QHBoxLayout()
            actions = [("run", "Run", lambda: self.run(stage.name)), ("result", "Open result", lambda: self.open(stage.result)),
                       ("changes", "Open debug output", lambda: self.open(stage.changes))][:3 if stage.changes else 2] if used else []
            if any(s.kind == "edits" for s in stage.settings) and used:
                actions.append(("edits", "Open edits", self.open_edits))
            if stage.optional:
                actions.append(("remove", "Remove stage", self.remove_stage) if used else ("add", "Add stage", self.add_stage))
            if used and stage.name in SIZES and on_ground(stage.name, lambda k: self.project.get(k, which="prep")):
                actions.append(("print_sizes", "Use print sizes", self.use_print_sizes))
            for name, text, action in actions:
                button = self.buttons[name] = QPushButton(text)
                button.clicked.connect(lambda _=False, action=action: action())
                row.addWidget(button)
            row.addStretch(1)
            column.addLayout(row)
            self._by_hand_shown = self.status.get(stage.name, {}).get("by_hand") or [] if used else []
            if self._by_hand_shown:
                box = ByHandBox(self.project.folder, self._by_hand_shown)
                box.picked.connect(self._take)
                column.addWidget(box)
            if stage.name == "print":                               # fields that work together: picking a printer sets several settings
                column.addWidget(self._print_form())
            elif used:
                form = QFormLayout()
                form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
                for s in shown(stage, self.project):
                    field = self.fields[s.key] = make_field(s, self.project, lambda value, s=s: self._set(s.key, value, s.section))
                    label = QLabel(s.label)
                    for w in (label, field):
                        w.setToolTip(s.help)
                    form.addRow(label, field)
                column.addLayout(form)
            elif stage.own:
                column.addWidget(QLabel("Stage off: own file used. Pick it, or add the stage." if stage.own_needed
                                        else "Stage off. Add it, or pick own file."))
                field = self.fields[stage.own] = PathField(stage.label, VECTOR_FILTER)
                field.show_setting(self.project, self.project.get(stage.own))
                field.changed.connect(lambda value, key=stage.own: self._set_own(key, value))
                form = QFormLayout()
                form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
                form.addRow("Own file", field)
                column.addLayout(form)
            else:
                column.addWidget(QLabel("Not used."))
        column.addStretch(1)
        self.panel.setWidget(page)
        self._show_running()

    def _print_form(self):
        self.print_form = PrintSettings(self.project)
        self.print_form.changed.connect(self._print_changed)
        return self.print_form

    def _print_changed(self, key):
        self.changed.emit()
        if key in ("CRS", "SLICER", "BAMBU_TEMPLATE_3MF", "TARGET_PRINTER", "DUAL_W_MM", "DUAL_D_MM", "DUAL_X_MM", "BED_W_MM", "BED_D_MM"):
            self.window_.generate_tab.settings_changed()            # its colours come from the template; the map's red tiles from the plate

    def _set(self, key, value, section=""):
        """section: of project.toml, for what the tiler reads itself."""
        self.project.set(key, value, "project" if section else "prep", section or self.stage.name)
        self.changed.emit()

    def use_print_sizes(self):
        """Forget the sizes on the ground of the stage on screen: they follow the print size and the nozzle from now on."""
        if self.window_.ask(f"Switch {self.stage.label} to print sizes?",
                            "Ground sizes (m, km²) cleared; print sizes (mm) derived from nozzle. Stage reruns; tiles go out of date.", "Use print sizes"):
            for size in SIZES[self.stage.name]:
                self._set(size.ground, "")
            self._show_stage()

    def _set_own(self, key, value):
        self.project.set(key, value, section="paths")
        self.changed.emit()
        self._show_status()
        self.preview.refresh()

    def add_stage(self):
        stage = self.stage
        try:
            self.project.add_stage(stage.name)
            if stage.name == "unmapped":
                neighbours.fill_unmapped(self.project)          # the land around, as the project's template would have set it
        except (ProjectError, OSError) as e:
            self.window_.error(f"Can't add {stage.label}", str(e))
            return
        if self.project.tiler_uses(stage.name) is False and self.window_.ask(
                f"Layer set to {self.project.get(STAGE_RESULTS[stage.name][0])}.",
                "Use this stage's result?", "Use result"):
            self.project.use_result(stage.name)
        self._stage_changed()

    def remove_stage(self):
        stage = self.stage
        if not self.window_.ask(f"Remove {stage.label}?",
                                "Settings deleted from prep.toml on save; result no longer used. Its files and edits are kept.", "Remove"):
            return
        try:
            self.project.remove_stage(stage.name)
        except ProjectError as e:
            self.window_.error(f"Can't remove {stage.label}", str(e))
            return
        self._stage_changed()

    def _stage_changed(self):
        self.changed.emit()
        self._show_stage()
        self._show_status()
        self.preview.refresh()

    # ---------------------------------------------------------------- files got by hand
    def _want_files(self):
        """Look out for the files the stages wait for in the Downloads folder; show them in the panel."""
        paths = sorted({p for s in self.status.values() for p in s.get("by_hand") or []})
        self.watch.want(self.project.folder if self.project else None, paths)
        now = (self.status.get(self.stage.name, {}).get("by_hand") or []) if self.project and self.project.has("prep") else []
        if self._by_hand_shown is not None and now != self._by_hand_shown:
            self._show_stage()

    def _take(self, paths):
        """Picked or dropped by the user."""
        if self.project:
            self._took(*take_in(self.project.folder, paths))

    def _took(self, taken, problems):
        for path in taken:
            self._say(f"{path}: copied into sources\n")
        for text in problems:
            self._say(f"Rejected: {text}\n")
        if taken:
            for s in self.status.values():
                if s.get("by_hand"):
                    s["by_hand"] = [p for p in s["by_hand"] if p not in taken]
                    if not s["by_hand"]:                            # until the next check says more
                        s.update(state="new", text="the files are here")
            self._want_files()
            self._show_status()
            self.refresh()

    # ---------------------------------------------------------------- files
    def _interim(self, name):
        return self.project.to_path(self.project.get("INTERIM_FOLDER", "interim", "prep")) / name

    def _edits_path(self):
        key = next((s.key for s in self.stage.settings if s.kind == "edits"), None)
        return self.project.to_path(self.project.get(key, which="prep")) if key else None

    def open(self, name):
        self._open(self._interim(name))

    def open_edits(self):
        """With the stage's result below, to draw on; empty layers get the result's extent (without one QGIS can't place them)."""
        path, result = self._edits_path(), self._interim(self.stage.result)
        gpkg_extent.give_extent(path, gpkg_extent.extent(result))
        self._open(path, under=[result])

    def _open(self, path, under=()):
        if not open_file(path, self.window_.settings, under):
            self.window_.error("Can't open file", f"No program for {path}. File > Set QGIS path.")

    def choose_qgis(self):
        path, _ = QFileDialog.getOpenFileName(self, "QGIS path", qgis_program(self.window_.settings) or "")
        if path:
            self.window_.settings.setValue(QGIS_KEY, path)

    # ---------------------------------------------------------------- state
    def show_saved(self):
        """What the line under the list says. The stages run from the files, so the states are those of the saved project; only a new print size
        counts at once, because nearly everything depends on it."""
        unsaved = bool(self.project and self.project.modified)
        live = self.project.unsaved(NOT_SAVED_YET) if unsaved else {}
        text = "Unsaved changes: statuses show saved project" + (" (with new print size)." if live else ".")
        self.note.setText("\n".join(t for t in (self.problem, text if unsaved else "") if t))
        self.note.setVisible(bool(self.note.text()))
        if live != self._live:
            self._live = live
            self.refresh()

    def _show_status(self):
        for s in STAGES:
            item, status = self.items[s.name], self.status.get(s.name)
            if self.project is None or not self.project.has("prep"):
                state, text = None, ""
            elif not self._in_use(s):
                state, text = (None, "not used") if not s.own else (None, "your own file") if self.project.get(s.own) else (
                    ("problem", "no file picked yet") if s.own_needed else (None, "not used"))
            elif s.name in self._runs:
                state, text = "running", self._doing[s.name]
            elif s.name in self._queue:
                first = [b.label for b in STAGES if b.name in self._before()[s.name] and (b.name in self._runs or b.name in self._queue)]
                first += [b.label for b in STAGES if b.name in self._runs and s.name in self._before()[b.name]]         # they read its old result
                state, text = "waiting", f"queued pending {', '.join(first)}" if first else "queued"
            elif s.name in self._trouble:
                state, text = self._trouble[s.name]["state"], self._trouble[s.name]["text"]
            elif status is None or status["state"] == "off":
                state, text = None, "checking..." if self._check else "not known"
            else:
                state, text = ("waiting" if status.get("by_hand") else status["state"]), status["text"]
            text = capital(text)
            self._show_item(item, state, text)
            if s.name == "tile_grid" and state != "running" and s.name not in self._queue:
                self._show_grid_check(item, text)

    def _show_grid_check(self, item, text):
        """What the map found out about the tiles: a warning if some can't be printed."""
        grid = self.preview.grid
        if grid is None:
            return
        bad = [t for t in grid.tiles if t.fits is False]
        lines = [f"Tile {t.label}: {t.why_not}" for t in bad]
        if grid.unchecked:
            lines.append(f"Plate fit unchecked: {grid.unchecked}")
        if bad:
            text += f", {len(bad)} {'tile does' if len(bad) == 1 else 'tiles do'} not fit the printer"
            item.setIcon(1, self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning))
            item.setText(1, text)
        item.setToolTip(1, "\n".join([text, *lines]))

    def _show_item(self, item, state, text):
        item.setIcon(1, _dot(COLOURS.get(state)))
        item.setText(1, text)
        item.setToolTip(1, text)

    def _show_running(self):
        """Enable what can be used now."""
        ready = bool(self.project and self.project.has("prep"))
        busy = self.running or self._todo is not None
        self.run_all_button.setEnabled(ready)
        self.check_button.setEnabled(ready and not busy and self._check is None)
        self.stop_button.setEnabled(busy)
        self.progress.setVisible(busy)
        self.progress_text.setVisible(busy)
        if self.running:
            waiting = f", {len(self._queue)} waiting" if self._queue else ""
            self.progress_text.setText(f"{len(self._runs)} running{waiting}")
            self.progress.setRange(0, len(self._finished) + len(self._runs) + len(self._queue))
            self.progress.setValue(len(self._finished))
        elif busy:
            self.progress_text.setText("Checking")
            self.progress.setRange(0, 0)                            # moving: no telling how long
        if not ready:
            return
        edits = self._edits_path()
        there = {"run": self.stage.name not in self._queue, "add": not busy, "remove": not busy, "print_sizes": not busy, "result": self._interim(self.stage.result).is_file(),
                 "changes": self._interim(self.stage.changes).is_file(), "edits": bool(edits and edits.is_file())}
        for name, button in self.buttons.items():
            button.setEnabled(there[name])
        if "run" in self.buttons:
            current = self.status.get(self.stage.name, {}).get("state") == "current"
            name = self.stage.name
            self.buttons["run"].setText("Queued" if name in self._queue else "Restart" if name in self._runs else "Rerun" if current else "Run")

    def showEvent(self, event):
        super().showEvent(event)
        if self._stale:
            self.check()

    def refresh(self):
        """The saved project may have changed: check now if the tab is open, else when it is."""
        self._stale = True
        if self.isVisible():
            self.check()

    def check(self):
        """Ask the core for the state of every stage. Takes a few seconds, in a process of its own."""
        if self.running or not (self.project and self.project.has("prep")):
            return                                                  # a run ends with a check anyway
        if self._check:
            self._check.stop()
        self._stale = False
        self._check = p = PrepProcess(self.project.folder / FILES["prep"], ["--status", *(["--with", json.dumps(self._live)] if self._live else [])], self)
        p.event.connect(self._got_status)
        p.ended.connect(self._check_ended)
        self.status, self.problem = {}, ""
        self._show_status()
        self.show_saved()
        self._show_running()
        p.start()

    def _got_status(self, event):
        if event["event"] == "status":
            self.status = {s["stage"]: s for s in event["stages"]}
            changed = []
            for name, trouble in self._trouble.items():
                now = [self.status[name].get(k) for k in ("state", "text", "sig")]
                if trouble.setdefault("seen", now) != now:          # as first seen after the error; now its settings or sources are others, for instance
                    changed.append(name)
            self._forget_trouble(changed)

    def _forget_trouble(self, names):
        """An error stays in the list until the stage goes into the queue again, or something it depends on changes. Then the stages that were
        blocked by it are no longer, either."""
        for name in names:
            self._trouble.pop(name, None)
        self._trouble = {n: t for n, t in self._trouble.items() if t["because"] == n or t["because"] in self._trouble}

    def _check_ended(self, ok):
        check, self._check = self._check, None
        todo, self._todo = self._todo, None
        if not ok:
            self.status = {}
            text = check.output.strip()
            self.problem = text.splitlines()[-1] if "Traceback" in text else text
        check.deleteLater()
        self._show_status()
        self._want_files()
        self.show_saved()
        self.preview.refresh()
        for stage in todo if todo and ok else ():
            self._add(stage)
        self._show_running()

    # ---------------------------------------------------------------- run
    @property
    def running(self):
        return bool(self._runs or self._queue)

    def _at_once_changed(self):
        if self.running:
            self._next()

    def run(self, stage=None):
        """Put one stage in the queue, or (None) everything that is out of date. Before the first one the state is checked: it says what would be
        overwritten. Stages read the settings when they start, so changes are saved first."""
        if not self.window_.may_prep():
            return
        if self.project.modified and not self.window_.save():
            return
        if self.running:
            self._add(stage)
        elif self._todo is not None:
            self._todo += [stage] if stage not in self._todo else []
        else:
            self._todo = [stage]
            self.check()

    def _add(self, stage):
        self._asking = True                                         # what is running goes on behind a question, but nothing new starts
        try:
            new = self._everything() if stage is None else self._one(stage)
        finally:
            self._asking = False
        if new:
            self._queue.update(new)
            self._forget_trouble(new)
            for name in new:
                self.status[name] = {**self.status[name], "state": "outdated"}
                for done in (self._finished, self._failed):         # one that runs a second time
                    if name in done:
                        done.remove(name)
            self._mark_after(new)
            self.preview.run_starts(new)
        self._next()

    def _everything(self):
        """{stage: options} for all that is out of date and not in the queue yet."""
        stages, left_out = can_run(self.status)
        for name in left_out:
            self._say(f"{BY_NAME[name].label} is left out: {self.status[name]['text']}\n")
        for name in stages:
            if self._kept(name):
                self._say(f"{BY_NAME[name].label}: out of date, but your hand-edited {BY_NAME[name].result} is kept. Run that stage to get a new one.\n")
        will_run = [n for n in self._will_run(stages) if n not in self._queue and n not in self._runs]
        if not will_run:
            self._say("All out-of-date stages already queued.\n" if self.running else
                      "Nothing to run.\n" if left_out or any(self._kept(s) for s in stages) else "All up to date.\n")
            return {}
        replaced = [s for s in will_run if self.status[s]["edited"] and self.status[s]["state"] != "current"]
        if replaced and not self._may_replace(replaced):
            return {}
        return {name: self._overwrite(name, name in replaced) for name in will_run}

    def _one(self, name):
        """{stage: options} for this stage, and for those that were stopped because they read its result."""
        stage, options, again = BY_NAME[name], [], {}
        if name in self._queue:
            self._say(f"{stage.label} already queued.\n")
            return {}
        if name in self._runs:
            options = self._runs[name].options
            if not self.window_.ask(f"{stage.label} running.", "Restart with current settings?", "Restart"):
                return {}
            self._end(name)                                         # if it isn't finished by now
            return {name: options}
        status = self.status[name]
        coming = any(b in self._queue or b in self._runs for b in self._before()[name])
        if not self._stale and (status["state"] in ("off", "problem") or (status["state"] == "waiting" and not coming)):
            self._say(f"{stage.label} can't run: {status['text']}\n")       # with settings saved since the check, the core has to say
            return {}
        if status["state"] == "current" and not self._stale:
            options.append("--force")
        if status["edited"]:
            if not self._may_replace([name]):
                return {}
            options += self._overwrite(name, True)
        readers = {s.name: self._runs[s.name].options for s in STAGES if s.name in self._runs and name in self._before()[s.name]}
        if readers:
            names = " and ".join(BY_NAME[r].label for r in readers)
            one = len(readers) == 1
            choice = self.window_.choose(
                f"{names} running; {'reads' if one else 'read'} {stage.label}'s result.",
                f"A new {stage.label} puts {'its' if one else 'their'} result out of date.",
                [f"Stop, rerun after {stage.label}", "Let finish"])
            if choice is None:
                return {}
            if choice == 0:
                again = readers
                for r in again:
                    self._end(r)
        return {name: options, **again}

    def _may_replace(self, names):
        files = " and ".join(BY_NAME[s].result for s in names)
        return self.window_.ask(f"{files}: hand-edited.",
                                "Rerunning discards the edits." +
                                ("" if names == ["tile_grid"] else " To keep them, use the edits file."), "Overwrite")

    def _overwrite(self, name, yes):
        return ["--overwrite-edits-of", name] if yes else []

    def _kept(self, name):
        """Out of date, but a run of everything leaves the user's version alone."""
        return BY_NAME[name].meant_to_be_edited and self.status[name]["edited"] and self.status[name]["state"] != "current"

    def _will_run(self, stages):
        """Those that get a new result in a run of everything: what is out of date, and what is made from that."""
        out = []
        for name in stages:
            stage, status = BY_NAME[name], self.status[name]
            kept = status["edited"] and stage.meant_to_be_edited
            if not kept and (status["state"] != "current" or any(a in out for a in status.get("after", stage.after))):
                out.append(name)
        return out

    def _before(self):
        """{stage: every stage that has to be ready first}, as the last check said (a layer drawn on unmapped land waits for that too)."""
        return before_of(self.status)

    def _mark_after(self, names):
        """What is made from these, and up to date so far, won't be."""
        for s in STAGES:
            first = [n for n in names if n in self._before()[s.name]]
            if first and self.status[s.name]["state"] == "current":
                self.status[s.name] = {**self.status[s.name], "state": "outdated", "text": f"out of date with the new {BY_NAME[first[0]].label}"}

    def _next(self):
        """Start what can start."""
        if self._asking:
            return
        for s in STAGES:
            free = s.name in self._queue and len(self._runs) < self.window_.app_tab.stages.value()
            if free and not any(b in self._queue or b in self._runs for b in self._before()[s.name]) and not any(s.name in self._before()[r] for r in self._runs):
                self._start(s.name)
        if not self.running and (self._finished or self._failed):
            self._run_ended()
        self._show_status()
        self._show_running()

    def _start(self, name):
        options = self._queue.pop(name)
        self._runs[name] = p = PrepProcess(self.project.folder / FILES["prep"], ["--only", name, *options,
                                                                                 "--downloads-at-once", str(self.window_.app_tab.downloads.value())], self)
        p.options = options
        self._doing[name], self._lines[name] = "Running", ""
        p.text.connect(lambda text: self._heard(name, text))
        p.event.connect(lambda event: self._progress(name, event))
        p.ended.connect(lambda ok: self._stage_ended(name, ok))
        self.preview.stage_starts(name)
        p.start()

    def _end(self, name):
        """Stop one stage, without a word; nothing if it isn't running."""
        p = self._runs.pop(name, None)
        if p:
            p.stop()
            p.deleteLater()

    def _heard(self, name, text):
        """Several stages talk at once: whole lines for the log, with a name; the one that isn't finished shows in the list."""
        *lines, self._lines[name] = (self._lines[name] + text).split("\n")
        for line in lines:
            if line.strip():
                label = f"{BY_NAME[name].label}: "
                self._say(f"{label}{line.strip().removeprefix(label)}\n")
        self._show_doing(name, self._lines[name].strip().removesuffix("...").strip())

    def _progress(self, name, event):
        if event["event"] == "progress":
            # at the end something else follows that can't be measured
            share = f", {100 * event['done'] // event['total']}%" if event["done"] < event["total"] else ""
            self._show_doing(name, event["label"] + share)

    def _show_doing(self, name, text):
        self._doing[name] = f"Running: {text}" if text else "Running"
        if name in self._runs:
            self._show_item(self.items[name], "running", self._doing[name])

    def _stage_ended(self, name, ok):
        self._heard(name, "\n")                                     # a last line without an end
        self._runs.pop(name).deleteLater()
        ended = [name]
        if ok:
            self._finished.append(name)
            self.status[name] = {**self.status[name], "state": "current", "text": "done", "edited": False}
            self._mark_after_queue(name)
        else:
            self._failed.append(name)
            self.status[name] = {**self.status[name], "state": "outdated"}
            self._trouble[name] = {"state": "problem", "text": "error: see below", "because": name}
            dropped = [s.name for s in STAGES if s.name in self._queue and name in self._before()[s.name]]
            for d in dropped:
                del self._queue[d]
                self._trouble[d] = {"state": "waiting", "text": f"blocked: {BY_NAME[name].label}", "because": name}
                self._say(f"{BY_NAME[d].label} is left out: it needs {BY_NAME[name].label}\n")
            ended += dropped
        self.preview.stages_end(ended)
        self._next()

    def _mark_after_queue(self, name):
        """This one is ready, but something it is made from is to be made anew."""
        self._mark_after([s.name for s in STAGES if s.name in self._before()[name] and (s.name in self._queue or s.name in self._runs)])

    def _run_ended(self):
        if self._failed:
            self._say(f"Error: {', '.join(BY_NAME[s].label for s in self._failed)} (see log)\n")
        self._say("\n")
        self._finished, self._failed = [], []
        self.preview.run_ends()
        self.check()
        self.ran.emit()

    def stop_clicked(self):
        was_running = self.running
        self.stop()
        if was_running:
            self._say("\nStopped. Finished stages keep their results.\n\n")
        self.check()
        self.ran.emit()

    def stop(self):
        """End whatever runs, without a word."""
        if self._check:
            self._check.stop()
            self._check.deleteLater()
        self._queue.clear()
        for name in list(self._runs):
            self._end(name)
        self._check = self._todo = None
        self._finished, self._failed = [], []
        self.preview.run_ends()
        self._show_running()

    def _say(self, text):
        add_text(self.log, text)
