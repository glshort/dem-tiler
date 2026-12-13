"""The Prep tab: the stages that make the tiler's input layers, with their state, settings, a run button, what they say, and a map of the result."""
from PySide6.QtCore import QLocale, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap, QTextCursor
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QListWidget, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSplitter, QStackedWidget,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from tiler.ui.open_file import KEY as QGIS_KEY, open_file, qgis_program
from tiler.ui.prep_process import PrepProcess
from tiler.ui.preview import Preview
from tiler.ui.project import FILES, STAGE_RESULTS, ProjectError
from tiler.ui.project_tab import VECTOR_FILTER, PathField
from tiler.ui.stages import BY_NAME, CHOICES, STAGES, can_run

RASTER_FILTER = "Rasters (*.tif *.tiff *.img *.vrt);;All files (*)"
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


# ---------------------------------------------------------------- fields
class NumberField(QDoubleSpinBox):
    def __init__(self, setting, value):
        super().__init__(decimals=0 if setting.kind == "whole" else 4, maximum=setting.maximum)
        self.setLocale(QLocale.c())                                 # decimal point on every system, like the TOML files
        self.setSpecialValueText(setting.zero)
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
        self.note.setText("" if good else "Needs whole numbers, e.g. 41, 42, 43. Until then the old list stays.")
        self.note.setVisible(not good)
        if good:
            self.changed.emit([int(w) for w in words])


class FileListField(QWidget):
    """A list of files where the order counts."""
    changed = Signal(list)

    def __init__(self, title, file_filter, project, value):
        super().__init__()
        self.title, self.file_filter, self.project = title, file_filter, project
        self.list = QListWidget()
        self.list.setMaximumHeight(90)
        self.list.addItems([str(v) for v in value or []])
        column = QVBoxLayout()
        self.buttons = {}
        for text, action in (("Add...", self.browse), ("Remove", self.remove), ("Move up", self.move_up)):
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
        paths, _ = QFileDialog.getOpenFileNames(self, self.title, str(self.project.folder), self.file_filter)
        self.add(paths)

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


def make_field(setting, project, change):
    """The field for one setting, filled in; `change` is called with every new value."""
    value = project.get(setting.key, which="prep")
    if setting.kind in ("number", "whole"):
        number = value if isinstance(value, (int, float)) and not isinstance(value, bool) else setting.default
        field = NumberField(setting, number)
        whole = setting.kind == "whole"
        optional = setting.key == "DEM_RES_M"                       # 0 means "not set" here
        field.valueChanged.connect(lambda v: change("" if optional and not v else int(v) if whole else v))
    elif setting.kind in ("vector", "raster", "edits"):
        field = PathField(setting.label, RASTER_FILTER if setting.kind == "raster" else VECTOR_FILTER,
                          "made by the first run" if setting.kind == "edits" else "not found")
        field.show_setting(project, value)
        field.changed.connect(change)
    elif setting.kind == "rasters":
        field = FileListField(setting.label, RASTER_FILTER, project, value)
        field.changed.connect(change)
    elif setting.kind == "classes":
        field = ClassesField(value)
        field.changed.connect(change)
    elif setting.kind in CHOICES:
        field = ChoiceField()
        choices = CHOICES[setting.kind]
        field.addItems(choices if value in choices else [str(value), *choices])
        field.setCurrentText(str(value))
        field.currentTextChanged.connect(change)
    else:
        field = QLineEdit(str(value or ""))
        field.textChanged.connect(lambda text: change(text.strip()))
    return field


# ---------------------------------------------------------------- tab
class PrepTab(QWidget):
    changed = Signal()                                              # a setting

    def __init__(self, window):
        """window: the main window, for saving and for its questions and messages."""
        super().__init__()
        self.window_, self.project = window, None
        self.status = {}                                            # {stage: what the core reported}; empty = not known
        self.fields = {}                                            # {key: field} of the stage on screen
        self._check = self._run = None                              # the processes
        self._at = None                                             # the stage that is running
        self._todo = None                                           # what to run once the check is done
        self._stale = True                                          # the status on screen may be old

        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Stage", "State"])
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.items = {}
        for s in STAGES:
            item = self.items[s.name] = QTreeWidgetItem([s.label, ""])
            item.setData(0, Qt.ItemDataRole.UserRole, s.name)
            self.list.addTopLevelItem(item)
        self.list.setCurrentItem(self.items["land_mask"])
        self.list.currentItemChanged.connect(lambda: self._show_stage())

        self.run_all_button = QPushButton("Run everything out of date")
        self.run_all_button.clicked.connect(lambda: self.run())
        self.stop_button = QPushButton("Stop")
        self.stop_button.clicked.connect(self.stop_clicked)
        self.check_button = QPushButton("Check again")
        self.check_button.clicked.connect(self.check)
        self.note = QLabel()                                        # about the whole list: a problem, or unsaved changes
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.problem = ""

        self.panel = QScrollArea()
        self.panel.setWidgetResizable(True)
        self.panel.setFrameShape(QFrame.Shape.NoFrame)

        self.progress_text, self.progress = QLabel(), QProgressBar()
        self.log = QPlainTextEdit(readOnly=True, maximumBlockCount=10_000)
        self.log.setPlaceholderText("What the stages say appears here.")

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
        self.preview = Preview()
        left, right = QSplitter(Qt.Orientation.Vertical), QSplitter(Qt.Orientation.Vertical)
        split = QSplitter(Qt.Orientation.Horizontal)
        for splitter, parts, sizes in ((left, (upper, lower), (300, 400)), (right, (self.panel, self.preview), (300, 400)), (split, (left, right), (400, 700))):
            for i, part in enumerate(parts):
                splitter.addWidget(part)
                splitter.setStretchFactor(i, sizes[i])
            splitter.setSizes(sizes)
            splitter.setChildrenCollapsible(False)

        missing = QWidget()                                         # for a project without a prep.toml
        column = QVBoxLayout(missing)
        text = QLabel("This project has no prep.toml: its input layers were made some other way.")
        self.create_button = QPushButton("Create prep.toml")
        self.create_button.clicked.connect(self.create_prep)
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
        self.log.clear()
        self.pages.setCurrentIndex(0 if project is None or project.has("prep") else 1)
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
        page = QWidget()
        column = QVBoxLayout(page)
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
            actions = [("run", "Run this stage", lambda: self.run(stage.name)), ("result", "Open result", lambda: self.open(stage.result)),
                       ("changes", "Open what it changed", lambda: self.open(stage.changes))] if used else []
            if any(s.kind == "edits" for s in stage.settings) and used:
                actions.append(("edits", "Open hand edits", self.open_edits))
            if stage.optional:
                actions.append(("remove", "Remove stage", self.remove_stage) if used else ("add", "Add this stage", self.add_stage))
            for name, text, action in actions:
                button = self.buttons[name] = QPushButton(text)
                button.clicked.connect(lambda _=False, action=action: action())
                row.addWidget(button)
            row.addStretch(1)
            column.addLayout(row)
            if used:
                form = QFormLayout()
                form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
                for s in stage.settings:
                    field = self.fields[s.key] = make_field(s, self.project, lambda value, key=s.key: self._set(key, value))
                    label = QLabel(s.label)
                    for w in (label, field):
                        w.setToolTip(s.help)
                    form.addRow(label, field)
                column.addLayout(form)
            elif stage.own:
                column.addWidget(QLabel("Not made in this project: your own file is used. Pick it here, or add this stage to have one made."))
                field = self.fields[stage.own] = PathField(stage.label, VECTOR_FILTER)
                field.show_setting(self.project, self.project.get(stage.own))
                field.changed.connect(lambda value, key=stage.own: self._set_own(key, value))
                form = QFormLayout()
                form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
                form.addRow("Your file", field)
                column.addLayout(form)
            else:
                column.addWidget(QLabel("Not used in this project."))
        column.addStretch(1)
        self.panel.setWidget(page)
        self._show_running()

    def _set(self, key, value):
        self.project.set(key, value, "prep", self.stage.name)
        self.changed.emit()

    def _set_own(self, key, value):
        self.project.set(key, value, section="paths")
        self.changed.emit()
        self._show_status()
        self.preview.refresh()

    def add_stage(self):
        stage = self.stage
        try:
            self.project.add_stage(stage.name)
        except ProjectError as e:
            self.window_.error(f"{stage.label} can't be added", str(e))
            return
        if self.project.tiler_uses(stage.name) is False and self.window_.ask(
                f"The tiler uses another file for this layer now: {self.project.get(STAGE_RESULTS[stage.name][0])}",
                "Use the result of this stage instead?", "Use the result"):
            self.project.use_result(stage.name)
        self._stage_changed()

    def remove_stage(self):
        stage = self.stage
        if not self.window_.ask(f"Remove {stage.label} from this project?",
                                "Its settings are deleted from prep.toml when you save, and the tiler stops using its result. The files it made "
                                "and your hand edits stay.", "Remove"):
            return
        try:
            self.project.remove_stage(stage.name)
        except ProjectError as e:
            self.window_.error(f"{stage.label} can't be removed", str(e))
            return
        self._stage_changed()

    def _stage_changed(self):
        self.changed.emit()
        self._show_stage()
        self._show_status()
        self.preview.refresh()

    # ---------------------------------------------------------------- files
    def _interim(self, name):
        return self.project.to_path(self.project.get("INTERIM_FOLDER", "interim", "prep")) / name

    def _edits_path(self):
        key = next((s.key for s in self.stage.settings if s.kind == "edits"), None)
        return self.project.to_path(self.project.get(key, which="prep")) if key else None

    def open(self, name):
        self._open(self._interim(name))

    def open_edits(self):
        self._open(self._edits_path())

    def _open(self, path):
        if not open_file(path, self.window_.settings):
            self.window_.error("The file can't be opened", f"No program was found for {path}. Pick QGIS under File > Choose QGIS program.")

    def choose_qgis(self):
        path, _ = QFileDialog.getOpenFileName(self, "The QGIS program", qgis_program(self.window_.settings) or "")
        if path:
            self.window_.settings.setValue(QGIS_KEY, path)

    # ---------------------------------------------------------------- state
    def show_saved(self):
        """What the line under the list says. The stages run from the files, so the states are those of the saved project."""
        unsaved = bool(self.project and self.project.modified)
        self.note.setText("\n".join(t for t in (self.problem, "There are unsaved changes: the list shows the saved project." if unsaved else "") if t))
        self.note.setVisible(bool(self.note.text()))

    def _show_status(self):
        for s in STAGES:
            item, status = self.items[s.name], self.status.get(s.name)
            if self.project is None or not self.project.has("prep"):
                state, text = None, ""
            elif not self._in_use(s):
                state, text = (None, "not used") if not s.own else (None, "your own file") if self.project.get(s.own) else ("problem", "no file picked yet")
            elif status is None or status["state"] == "off":
                state, text = None, "checking..." if self._check else "not known"
            else:
                state, text = status["state"], status["text"]
            self._show_item(item, state, text)

    def _show_item(self, item, state, text):
        item.setIcon(1, _dot(COLOURS.get(state)))
        item.setText(1, text)
        item.setToolTip(1, text)

    def _show_running(self):
        """Enable what can be used now."""
        ready = bool(self.project and self.project.has("prep"))
        busy = self.running or self._todo is not None
        self.run_all_button.setEnabled(ready and not busy)
        self.check_button.setEnabled(ready and not busy and self._check is None)
        self.stop_button.setEnabled(busy)
        self.progress.setVisible(busy)
        self.progress_text.setVisible(busy)
        if not ready:
            return
        edits = self._edits_path()
        there = {"run": not busy, "add": not busy, "remove": not busy, "result": self._interim(self.stage.result).is_file(),
                 "changes": self._interim(self.stage.changes).is_file(), "edits": bool(edits and edits.is_file())}
        for name, button in self.buttons.items():
            button.setEnabled(there[name])
        if "run" in self.buttons:
            current = self.status.get(self.stage.name, {}).get("state") == "current"
            self.buttons["run"].setText("Run again" if current else "Run this stage")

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
        self._check = p = PrepProcess(self.project.folder / FILES["prep"], ["--status"], self)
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

    def _check_ended(self, ok):
        check, self._check = self._check, None
        todo, self._todo = self._todo, None
        if not ok:
            self.status = {}
            text = check.output.strip()
            self.problem = text.splitlines()[-1] if "Traceback" in text else text
        check.deleteLater()
        self._show_status()
        self.show_saved()
        self.preview.refresh()
        if todo and ok:
            self._start(*todo)
        self._show_running()

    # ---------------------------------------------------------------- run
    @property
    def running(self):
        return self._run is not None

    def run(self, stage=None):
        """Run one stage, or (None) everything that is out of date. The state is checked first: it says what would be overwritten."""
        if self.running or self._todo is not None:
            return
        if self.project.modified and not self.window_.save():
            return
        self._todo = (stage,)
        self.progress_text.setText("Checking")
        self.progress.setRange(0, 0)
        self.check()

    def _start(self, stage):
        args = []
        if stage is None:
            stages, left_out = can_run(self.status)
            for name in left_out:
                self._say(f"{BY_NAME[name].label} is left out: {self.status[name]['text']}\n")
            if all(self.status[s]["state"] == "current" for s in stages):
                self._say("Nothing to run.\n" if left_out else "Everything is up to date.\n")
                return
            replaced = [s for s in stages if self.status[s]["edited"] and self.status[s]["state"] != "current" and not BY_NAME[s].meant_to_be_edited]
        else:
            stages, status = [stage], self.status[stage]
            if status["state"] in ("off", "problem", "waiting"):
                self._say(f"{BY_NAME[stage].label} can't run: {status['text']}\n")
                return
            if status["state"] == "current":
                args.append("--force")
            replaced = stages if status["edited"] else []
        if replaced:
            files = " and ".join(BY_NAME[s].result for s in replaced)
            if not self.window_.ask(f"{files}: edited by hand since the stage made it.",
                                    "Running the stage again throws those changes away." +
                                    ("" if stage == "tile_grid" else " To keep them, draw them in the stage's hand edits file instead."),
                                    "Overwrite"):
                return
            args += ["--overwrite-edits-of", ",".join(replaced)]
        self._at = None
        self.preview.run_starts(stages if stage else self._will_run(stages))
        self._run = p = PrepProcess(self.project.folder / FILES["prep"], ["--only", ",".join(stages), *args], self)
        p.text.connect(self._say)
        p.event.connect(self._progress)
        p.ended.connect(self._run_ended)
        p.start()

    def _will_run(self, stages):
        """Those that get a new result in a run of everything: what is out of date, and what is made from that."""
        out = []
        for name in stages:
            stage, status = BY_NAME[name], self.status[name]
            kept = status["edited"] and stage.meant_to_be_edited
            if not kept and (status["state"] != "current" or any(a in out for a in stage.after)):
                out.append(name)
        return out

    def _progress(self, event):
        if event["event"] == "stage":
            if self._at:
                self._show_item(self.items[self._at], "current", "done")
            stage = BY_NAME[event["stage"]]
            self.preview.stage_starts(stage.name, self._at)
            self._at = stage.name
            self._show_item(self.items[stage.name], "running", "running...")
            self.progress_text.setText(stage.label)
            self.progress.setRange(0, 0)                            # moving: no telling how long
        elif event["event"] == "progress":
            self.progress_text.setText(event["label"])
            # at the end something else follows that can't be measured
            self.progress.setRange(0, event["total"] if event["done"] < event["total"] else 0)
            self.progress.setValue(event["done"])

    def _run_ended(self, ok):
        run, self._run = self._run, None
        run.deleteLater()
        if not ok:
            self._say("\nStopped by an error, see above.\n")
        self._say("\n")
        self.preview.run_ends()
        self._show_running()
        self.check()

    def stop_clicked(self):
        was_running = self.running
        self.stop()
        if was_running:
            self._say("\nStopped. Finished stages keep their results.\n\n")
        self.check()

    def stop(self):
        """End whatever runs, without a word."""
        for p in (self._check, self._run):
            if p:
                p.stop()
                p.deleteLater()
        self._check = self._run = self._todo = None
        self.preview.run_ends()
        self._show_running()

    def _say(self, text):
        bar = self.log.verticalScrollBar()
        follow = bar.value() >= bar.maximum() - 2                   # don't pull the user away from what they scrolled to
        cursor = QTextCursor(self.log.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(text)
        if follow:
            bar.setValue(bar.maximum())
