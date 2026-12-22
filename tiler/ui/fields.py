"""Small pieces the tabs share: the fields of the node settings, state dots and colours, and adding to a log."""
from PySide6.QtCore import QLocale, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap, QTextCursor
from PySide6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QPushButton, QVBoxLayout, QWidget

from tiler.core.print_sizes import SIZES, default_mm, on_ground
from tiler.core.sources import shared_folder, split

VECTOR_FILTER = "Vector layers (*.gpkg *.shp *.geojson);;Packed downloads (*.zip *.tar *.gz *.tgz);;All files (*)"
RASTER_FILTER = "Rasters (*.tif *.tiff *.img *.vrt);;Packed downloads (*.zip *.tar *.gz *.tgz);;All files (*)"
MASK_FILTER = ("Vector layers or rasters (*.gpkg *.shp *.geojson *.tif *.tiff *.img *.vrt);;Packed downloads (*.zip *.tar *.gz *.tgz);;"
               "All files (*)")
TEMPLATE_FILTER = "Bambu Studio projects (*.3mf);;All files (*)"
COLOURS = {"current": "#2e9e4f", "outdated": "#e0a100", "new": "#e0a100", "waiting": "#e0a100", "problem": "#d03a3a", "running": "#2f7fd6"}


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


class PathField(QWidget):
    """A file setting: text as it is written in the settings, plus a button to pick the file."""
    changed = Signal(str)

    def __init__(self, title, file_filter, missing="not found", parent=None, start=None):
        """missing: what to say about a file that doesn't exist; start: the folder to look in first, None = the project's."""
        super().__init__(parent)
        self.title, self.file_filter, self.missing, self.project = title, file_filter, missing, None
        self.start = start
        self.edit = QLineEdit()
        button = QPushButton("Browse...")
        self.note = QLabel()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.edit, 1)
        row.addWidget(self.note)
        row.addWidget(button)
        self.edit.textChanged.connect(self._edited)
        button.clicked.connect(self.browse)

    def show_setting(self, project, value):
        self.project = project
        self.edit.setText(value or "")
        self._check()

    def browse(self):
        current = self.project.to_path(self.edit.text().strip())
        start = current if current and current.exists() else self.start or self.project.folder
        path, _ = QFileDialog.getOpenFileName(self, self.title, str(start), self.file_filter)
        if path:
            self.edit.setText(self.project.to_setting(path))

    def _edited(self, text):
        self._check()
        self.changed.emit(text.strip())

    def _check(self):
        path = self.project.to_path(self.edit.text().strip()) if self.project else None
        there = path is None or path.is_file() or path.is_dir() or split(path)[0] is not None      # a folder of tiles; a file in a packed download
        self.note.setText("" if there else self.missing)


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
    """The field for one setting, filled in; `change` is called with every new value. project: get(key, which=), folder, to_path, to_setting."""
    value = project.get(setting.key, which="project" if setting.section else "prep")
    if unset := size_unset(setting.key, project):
        field = NumberField(setting, value if isinstance(value, (int, float)) else UNSET, unset)
        field.valueChanged.connect(lambda v: change("" if v < 0 else v))
    elif setting.kind in ("number", "whole"):
        number = value if isinstance(value, (int, float)) and not isinstance(value, bool) else setting.default
        field = NumberField(setting, number)
        whole = setting.kind == "whole"
        field.valueChanged.connect(lambda v: change(int(v) if whole else v))
    elif setting.kind in ("vector", "raster", "mask"):
        field = PathField(setting.label, {"raster": RASTER_FILTER, "mask": MASK_FILTER}.get(setting.kind, VECTOR_FILTER), start=sources_start(project))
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
    elif setting.kind == "toggle":
        field = QCheckBox()
        field.setChecked(value is True)
        field.toggled.connect(change)
    else:
        field = QLineEdit(str(value or ""))
        field.textChanged.connect(lambda text: change(text.strip()))
    return field
