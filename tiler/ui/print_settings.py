"""The settings of the prep stage Print and printer: projection, print size, printer, nozzle and slicer template, all in project.toml, since the
tiler reads them too. Also the file field the other tabs use."""
from PySide6.QtCore import QLocale, Signal
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QVBoxLayout, QWidget)

from tiler.core.common import crs_label, parse_crs
from tiler.core.config import SLICERS
from tiler.core.sources import split
from tiler.ui.printers import PRINTERS, current_printer, template_printer

VECTOR_FILTER = "Vector layers (*.gpkg *.shp *.geojson);;Packed downloads (*.zip *.tar *.gz *.tgz);;All files (*)"
AXES = (("long", "longer side"), ("width", "width (east-west)"), ("height", "height (north-south)"))


class PathField(QWidget):
    """A file setting: text as it is written in the TOML file, plus a button to pick the file."""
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


TEMPLATE_FILTER = "Bambu Studio projects (*.3mf);;All files (*)"


class PrintSettings(QWidget):
    """The form; made anew each time the stage is shown."""
    changed = Signal(str)                                           # the key of the setting

    def __init__(self, project, parent=None):
        super().__init__(parent)
        self.project, self._loading = None, False

        self.crs = QLineEdit()
        self.crs.setPlaceholderText("EPSG number, e.g. 3338, or a PROJ string")
        self.crs_note = QLabel()
        self.crs_note.setWordWrap(True)
        self.size = QDoubleSpinBox(decimals=1, maximum=100_000, singleStep=10, suffix=" mm")
        self.size.setSpecialValueText("not set")                    # shown for 0
        self.axis = QComboBox()
        for value, text in AXES:
            self.axis.addItem(text, value)
        self.size_note = QLabel("SCALE is set in project.toml, so the print size is not used.")
        self.nozzle = QDoubleSpinBox(decimals=2, minimum=0.05, maximum=2, singleStep=0.1, suffix=" mm")
        for box in (self.size, self.nozzle):
            box.setLocale(QLocale.c())                              # decimal point on every system, like the TOML files
        self.slicer = QComboBox()
        for value, text in SLICERS.items():
            self.slicer.addItem(text, value)
        self.slicer.setToolTip("The slicer the tile files are meant for. With Bambu Studio you pick the printer, and its settings go into every tile file;\n"
                               "with PrusaSlicer you type in the size of the bed.")
        self.bed_x, self.bed_y = (QDoubleSpinBox(decimals=1, minimum=50, maximum=2000, singleStep=10, suffix=" mm") for _ in "xy")
        for box in (self.bed_x, self.bed_y):
            box.setToolTip("The bed's printable area: every tile has to fit it, with room for the wipe tower")
            box.setLocale(QLocale.c())
        self.printer = QComboBox()
        self.printer_note = QLabel()
        self.printer_note.setWordWrap(True)
        self.template = PathField("Slicer template", TEMPLATE_FILTER)
        self.template.edit.setPlaceholderText("Built in, for the target printer")
        self.template.setToolTip("Only needed for other filament or print settings: a project saved in Bambu Studio for the target printer, with the\n"
                                 "filaments in the slots of the Generate tab. Its settings go into every tile file. Empty = the one that comes with this app.")

        size_row = QHBoxLayout()
        size_row.addWidget(self.size)
        size_row.addWidget(QLabel("along the"))
        size_row.addWidget(self.axis)
        size_row.addStretch(1)
        nozzle_row = QHBoxLayout()
        nozzle_row.addWidget(self.nozzle)
        nozzle_row.addStretch(1)
        self.printer_box, self.bed_box, slicer_box = QWidget(), QWidget(), QWidget()
        printer_row = QHBoxLayout(self.printer_box)
        printer_row.addWidget(self.printer)
        bed_row = QHBoxLayout(self.bed_box)
        bed_row.addWidget(QLabel("x"))
        bed_row.addWidget(self.bed_x)
        bed_row.addWidget(QLabel("y"))
        bed_row.addWidget(self.bed_y)
        slicer_row = QHBoxLayout(slicer_box)
        slicer_row.addWidget(self.slicer)
        for row in (printer_row, bed_row, slicer_row):
            row.setContentsMargins(0, 0, 0, 0)
            row.addStretch(1)
        self.form = form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.addRow("Projection", self.crs)
        form.addRow("", self.crs_note)
        form.addRow("Print size", size_row)
        form.addRow("", self.size_note)
        form.addRow("Slicer", slicer_box)
        form.addRow("Target printer", self.printer_box)
        form.addRow("", self.printer_note)
        form.addRow("Bed size", self.bed_box)
        form.addRow("Nozzle", nozzle_row)
        form.addRow("Slicer template", self.template)
        page = QVBoxLayout(self)
        page.setContentsMargins(0, 0, 0, 0)
        page.addLayout(form)

        self.crs.textChanged.connect(self._crs_edited)
        self.size.valueChanged.connect(lambda v: self._set("PRINT_SIZE_MM", v or "", "print"))
        self.axis.currentIndexChanged.connect(lambda: self._set("PRINT_SIZE_AXIS", self.axis.currentData(), "print"))
        self.slicer.currentIndexChanged.connect(self._slicer_picked)
        self.bed_x.valueChanged.connect(self._bed_edited)
        self.bed_y.valueChanged.connect(self._bed_edited)
        self.printer.currentIndexChanged.connect(self._printer_picked)
        self.nozzle.valueChanged.connect(lambda v: self._set("NOZZLE_MM", v, "print"))
        self.template.changed.connect(self._template_edited)
        self._show(project)

    def _show(self, project):
        self.project, self._loading = project, True                 # filling in the fields is not a change
        try:
            self.crs.setText(str(project.get("CRS", "")))
            self._check_crs()
            self.size.setValue(_number(project.get("PRINT_SIZE_MM")))
            self.axis.setCurrentIndex(max(0, self.axis.findData(project.get("PRINT_SIZE_AXIS", "long"))))
            self.size_note.setVisible(bool(project.get("SCALE")))
            self.slicer.setCurrentIndex(max(0, self.slicer.findData(project.get("SLICER") or "bambu")))
            self._list_printers()
            self._show_bed()
            self.nozzle.setValue(_number(project.get("NOZZLE_MM")) or 0.4)
            self.template.show_setting(project, project.get("BAMBU_TEMPLATE_3MF"))
            self._show_slicer()
        finally:
            self._loading = False

    @property
    def bambu(self):
        return self.slicer.currentData() == "bambu"

    def _show_slicer(self):
        """Bambu Studio: the printer and the template; another slicer: the bed's size."""
        for row in (self.printer_box, self.template):
            self.form.setRowVisible(row, self.bambu)
        self.form.setRowVisible(self.bed_box, not self.bambu)
        self._check_printer()

    def _show_bed(self):
        for box, key in ((self.bed_x, "BED_W_MM"), (self.bed_y, "BED_D_MM")):
            box.setValue(_number(self.project.get(key)) or box.minimum())

    def _slicer_picked(self):
        if self._loading:
            return
        self._set("SLICER", self.slicer.currentData(), "plate_fitting")
        if self.bambu:                                              # back to the printer named before, if it is one we know
            printer = next((p for p in PRINTERS if p.name == self.project.get("TARGET_PRINTER")), None)
            if printer:
                self._loading = True
                try:
                    self.printer.setCurrentIndex(self.printer.findText(printer.label))
                finally:
                    self._loading = False
                self._apply_printer(printer)
            else:
                self._loading = True
                try:
                    self._list_printers()
                finally:
                    self._loading = False
        else:                                                      # TARGET_PRINTER stays, unused, for a way back
            self._bed_edited()
        self._show_slicer()

    def _bed_edited(self):
        """Another slicer than Bambu Studio: the whole bed is the tiles' zone (one nozzle, or the slicer's own business)."""
        if self._loading or self.bambu:
            return
        w, d = self.bed_x.value(), self.bed_y.value()
        for key, value in (("BED_W_MM", w), ("BED_D_MM", d), ("DUAL_W_MM", w), ("DUAL_D_MM", d), ("DUAL_X_MM", "")):
            self._set(key, value, "plate_fitting")

    def _set(self, key, value, section):
        if not self._loading and self.project:
            self.project.set(key, value, section=section)
            self.changed.emit(key)

    def _template_edited(self, value):
        self._set("BAMBU_TEMPLATE_3MF", value, "plate_fitting")
        if not self._loading:
            self._check_printer()

    def _list_printers(self):
        self.printer.clear()
        current = current_printer(self.project)
        if current is None:                                         # sizes typed into the file, or shared by several printers
            w, d = (_number(self.project.get(k)) for k in ("DUAL_W_MM", "DUAL_D_MM"))
            self.printer.addItem(f"Not chosen ({w:g} x {d:g})", None)
        for p in PRINTERS:
            self.printer.addItem(p.label, p)
        self.printer.setCurrentIndex(0 if current is None else self.printer.findText(current.label))
        self._check_printer()

    def _printer_picked(self):
        printer = self.printer.currentData()
        if self._loading or printer is None:
            return
        self._apply_printer(printer)

    def _apply_printer(self, printer):
        for key, value in {**printer.settings, "TARGET_PRINTER": printer.name}.items():
            self._set(key, value, "plate_fitting")
        self._check_printer()

    def _check_printer(self):
        """The template brings its own printer settings into every tile file, so it has to be for the same printer."""
        printer, template = self.printer.currentData(), self.project.get("BAMBU_TEMPLATE_3MF")
        made_for = template_printer(self.project.slicer_template)
        wrong = self.bambu and printer is not None and made_for is not None and made_for != printer.name
        self.printer_note.setText(f"{template or 'The built-in slicer template'} was saved for the {made_for}. Save a project for the {printer.name} in Bambu "
                                  f"Studio and pick it below (Slicer template), or leave that empty: its printer settings go into every tile file." if wrong else "")
        self.printer_note.setVisible(wrong)

    def _crs_edited(self, text):
        text = text.strip()
        self._set("CRS", int(text) if text.isascii() and text.isdigit() else text, "print")
        if not self._loading:
            self._check_crs()

    def _check_crs(self):
        text = self.crs.text().strip()
        if not text:
            note = "Needed: a projected coordinate system in metres that suits the area."
        else:
            try:
                note = crs_label(parse_crs(int(text) if text.isascii() and text.isdigit() else text))
            except SystemExit as e:                                 # how the core reports a bad setting
                note = str(e).removeprefix("config: ")
        self.crs_note.setText(note)


def _number(value):
    return float(value) if isinstance(value, (int, float)) else 0.0
