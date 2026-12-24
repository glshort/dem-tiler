"""The side panel of the Graph tab: one node with what it does, its state, its settings (made from the node type's Setting list) and its inputs.
It says what the user changes; the graph itself is changed by the tab."""
from types import SimpleNamespace

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout,
                               QWidget)

from tiler.core import us_states
from tiler.core.common import crs_label, parse_crs
from tiler.core.graph import split
from tiler.core.print_sizes import nozzle_size
from tiler.ui.by_hand import ByHandBox, DropPage
from tiler.ui.canvas import STATES, colour_of
from tiler.ui.filaments import SlotField, colours_of, print_node, swatch
from tiler.ui.fields import TEMPLATE_FILTER, UNSET, ChoiceField, NumberField, PathField, make_field

from tiler.core.templates import as_setting


class Values:
    """A node's settings, the way the fields ask a Project for them."""

    def __init__(self, folder, values, nozzle_mm=0.4, colours=()):
        """colours: of the filaments, in the order of their slots."""
        self.folder, self.values, self.nozzle_mm, self.colours = folder, values, nozzle_mm, colours

    def get(self, key, default=None, which=None):
        return self.values.get(key, default)

    def to_setting(self, path):
        return as_setting(self.folder, path)

    def to_path(self, setting):
        return self.folder / setting if setting else None


class NumbersField(QWidget):
    """Numbers, separated by commas; empty = none. Only a list that can be read is taken over."""
    changed = Signal(list)

    def __init__(self, value):
        super().__init__()
        self.edit, self.note = QLineEdit(", ".join(f"{v:g}" for v in value or [])), QLabel("Numbers only. Previous list kept.")
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.edit)
        column.addWidget(self.note)
        self.note.hide()
        self.edit.textChanged.connect(self._edited)

    def _edited(self, text):
        try:
            numbers = [float(w) for w in text.replace(",", " ").split()]
            good = all(abs(n) < 1e12 for n in numbers)
        except ValueError:
            good = False
        self.note.setVisible(not good)
        if good:
            self.changed.emit([int(n) if n == int(n) else n for n in numbers])


class ClassesField(NumbersField):
    """Land cover classes: what is there counts, nothing else. Blank with a hint only until the data's provider is known."""
    reset = Signal()

    def __init__(self, value):
        super().__init__(value)
        self.hint = "Set once Land Cover Data has run"
        self.edit.setPlaceholderText(self.hint if value is None else "None: nothing counts")
        self.defaults = QPushButton("Defaults")
        self.defaults.setToolTip("The data provider's classes for this layer")
        self.defaults.clicked.connect(self._reset)
        line = QHBoxLayout()
        self.layout().removeWidget(self.edit)
        line.addWidget(self.edit, 1)
        line.addWidget(self.defaults)
        self.layout().insertLayout(0, line)

    def _edited(self, text):
        self.edit.setPlaceholderText("None: nothing counts")
        super()._edited(text)

    def _reset(self):
        self.edit.blockSignals(True)
        self.edit.clear()
        self.edit.blockSignals(False)
        self.note.hide()
        self.edit.setPlaceholderText(self.hint)
        self.reset.emit()


class CrsField(QWidget):
    changed = Signal(str)

    def __init__(self, value):
        super().__init__()
        self.edit, self.note = QLineEdit(value or ""), QLabel()
        self.edit.setPlaceholderText("EPSG:3338, or a PROJ string")
        self.note.setWordWrap(True)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.edit)
        column.addWidget(self.note)
        self.edit.textChanged.connect(self._edited)
        self._check()

    def _edited(self, text):
        self._check()
        self.changed.emit(self.value)

    @property
    def value(self):
        text = self.edit.text().strip()
        return f"EPSG:{text}" if text.isascii() and text.isdigit() else text

    def _check(self):
        note = ""
        if self.value:
            try:
                note = crs_label(parse_crs(self.value))
            except SystemExit as e:                                 # how the core reports a bad setting
                note = str(e).removeprefix("config: ")
        self.note.setText(note)
        self.note.setVisible(bool(note))


class PlacesField(QWidget):
    """US states, ticked in a list; saved as codes."""
    changed = Signal(list)

    def __init__(self, value):
        super().__init__()
        self.search = QLineEdit(placeholderText="Search states", clearButtonEnabled=True)
        self.list = QListWidget()
        self.list.setFixedHeight(170)
        self.picked = QLabel()
        self.picked.setWordWrap(True)
        self.unknown = [v for v in value or [] if str(v).removeprefix("US-") not in us_states.names()]       # kept; the node says what is wrong
        for code, name in sorted(us_states.names().items(), key=lambda cn: cn[1]):
            item = QListWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, f"US-{code}")
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if f"US-{code}" in (value or []) else Qt.CheckState.Unchecked)
            self.list.addItem(item)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        for w in (self.search, self.list, self.picked):
            column.addWidget(w)
        self.search.textChanged.connect(self._filter)
        self.list.itemChanged.connect(self._edited)
        self._show_picked()
        if ticked := self._ticked():
            self.list.scrollToItem(ticked[0])

    def items(self):
        return [self.list.item(i) for i in range(self.list.count())]

    def _ticked(self):
        return [i for i in self.items() if i.checkState() == Qt.CheckState.Checked]

    def _show_picked(self):
        self.picked.setText(", ".join([i.text() for i in self._ticked()] + self.unknown) or "None selected")

    def _edited(self):
        self._show_picked()
        self.changed.emit([i.data(Qt.ItemDataRole.UserRole) for i in self._ticked()] + self.unknown)

    def _filter(self, text):
        for i in self.items():
            i.setHidden(text.strip().lower() not in f"{i.text()} {i.data(Qt.ItemDataRole.UserRole)}".lower())


def node_field(setting, values, change):
    """The field for one setting of a node; `change` is called with every new value."""
    value = values.get(setting.key)
    if setting.kind == "choice":
        field = ChoiceField()
        for v, text in zip(setting.choices, setting.texts or setting.choices):
            field.addItem(str(text), v)
        if value not in setting.choices:
            field.insertItem(0, str(value), value)
        field.setCurrentIndex(field.findData(value))
        field.currentIndexChanged.connect(lambda: change(field.currentData()))
        return field
    if setting.kind == "slot":
        field = SlotField(values.colours, value)
        field.currentIndexChanged.connect(lambda: change(field.currentData()))
        return field
    if setting.kind == "size":                                      # not set = from the nozzle
        mm = nozzle_size(setting, values.nozzle_mm)
        field = NumberField(setting, value if isinstance(value, (int, float)) else UNSET, f"auto ({mm:.2g} {setting.unit})" if mm else setting.zero)
        field.valueChanged.connect(lambda v: change("" if v < 0 else v))
        return field
    if setting.kind == "template":
        field = PathField(setting.label, TEMPLATE_FILTER)
        field.edit.setPlaceholderText("Built-in (target printer)")
        field.show_setting(values, value)
    elif setting.kind == "prusa_config":
        field = PathField(setting.label, "PrusaSlicer config (*.ini)")
        field.edit.setPlaceholderText("None (default wipe tower)")
        field.show_setting(values, value)
    elif setting.kind == "classes" and setting.default is None:
        field = ClassesField(value)
        field.reset.connect(lambda: change(None))
    elif setting.kind in ("classes", "crs", "places"):
        field = {"classes": NumbersField, "crs": CrsField, "places": PlacesField}[setting.kind](value)
    else:
        try:
            return make_field(setting, values, change)
        except TypeError:                                           # a value of the wrong type, typed into the file: the node says so
            return make_field(setting, Values(values.folder, {**values.values, setting.key: setting.default}, values.nozzle_mm), change)
    field.changed.connect(change)
    return field


def nozzle_of(graph):
    """The nozzle the map is printed with (mm)."""
    node = print_node(graph)
    value = graph.settings(node)["nozzle_mm"] if node else None
    return value if isinstance(value, (int, float)) and value > 0 else 0.4


def help_of(setting):
    """Its tooltip; a size's special values are said here, as the field shows only one of them."""
    return setting.help + (f"{'. ' if setting.help else ''}Auto = from the nozzle" + (f", 0 = {setting.zero}" if setting.zero else "") if setting.kind == "size" else "")


class NodePanel(DropPage):
    """One node. Made anew when another one is picked; show_state() keeps it up to date meanwhile."""
    changed = Signal(str, object)                                   # a setting, or label / keep, and its value
    run = Signal(bool)                                              # Run to here; True = only find
    open_ = Signal(str)                                             # a file of the node's folder
    stop = Signal()
    centre = Signal()                                               # a Frame Picker's "Center projection here"
    order = Signal(str, list)                                       # input, its links in their new order

    def __init__(self, graph, node_id):
        super().__init__()
        self.id, kind, raw = node_id, graph.kind(node_id), graph.raw(node_id)
        self.setting_of, self.fields, self.rows, self.box = {s.key: s for s in kind.settings} if kind else {}, {}, {}, None
        self.centre_button = None
        column = QVBoxLayout(self)
        self.name = QLineEdit(str(raw.get("label") or ""))
        self.name.setPlaceholderText(kind.label if kind else str(raw.get("type")))
        self.name.setToolTip("Name. Empty = node type")
        font = self.name.font()
        font.setBold(True)
        font.setPointSizeF(font.pointSizeF() * 1.2)
        self.name.setFont(font)
        self.name.textChanged.connect(lambda text: self.changed.emit("label", text.strip()))
        column.addWidget(self.name)
        if kind:
            about = QLabel(kind.about)
            about.setWordWrap(True)
            column.addWidget(about)

        self.buttons, lines = {}, (QHBoxLayout(), QHBoxLayout())    # two, as the panel is narrow
        self.others = [o for o in kind.others if o.endswith(".gpkg")] if kind else []
        results = [o.file for o in kind.outputs if not o.file.endswith(".json")] if kind else []
        finds = kind is not None and any(o.type.startswith("dataset.") for o in kind.outputs)
        for name, text, tip, action, there in (
                ("run", "Run to here", "This node and what it needs", lambda: self.run.emit(False), kind),
                ("stop", "Stop", "This node only. What needs it won't run", self.stop.emit, kind),
                ("find", "Find only", "List files and sizes, no download", lambda: self.run.emit(True), finds),
                ("result", "Open result", "In the default program" if kind and kind.pages else "In QGIS, if installed", lambda: self.open_.emit(results[0]), results),
                ("debug", "Open debug output", "What was dropped, filled or clipped", lambda: self.open_.emit(self.others[0]), self.others)):
            if there:
                button = self.buttons[name] = QPushButton(text)
                button.setToolTip(tip)
                button.clicked.connect(lambda _=False, action=action: action())
                lines[name in ("result", "debug")].addWidget(button)
        for line in lines:
            line.addStretch(1)
            column.addLayout(line)
        self.results = results

        self.state = QLabel()
        self.state.setWordWrap(True)
        self.state.setTextFormat(Qt.TextFormat.PlainText)
        self.state.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        column.addWidget(self.state)
        self.place = QVBoxLayout()                                  # of the box with files to get by hand
        column.addLayout(self.place)

        if kind and kind.settings:
            self.form = QFormLayout()
            self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
            self.values = Values(graph.folder, graph.settings(node_id), nozzle_of(graph), colours_of(graph))
            for s in kind.settings:
                field = self.fields[s.key] = node_field(s, self.values, lambda value, key=s.key: self._set(key, value))
                label = QLabel(s.label)
                for w in (label, field):
                    w.setToolTip(help_of(s))
                self.form.addRow(label, field)
            if kind.sizes_print:
                self.centre_button = QPushButton("Center projection here")
                self.centre_button.setToolTip("Print Region's projection centered on the box: north is up there. Applies the box and reruns Print Region; "
                                              "the nodes after it are out of date")
                self.centre_button.clicked.connect(lambda: self.centre.emit())
                self.form.addRow("", self.centre_button)
            column.addLayout(self.form)
            self._show_rows()
            if kind.type == "print" and (sizer := graph.sizer()):   # a Frame Picker sets the print size; what is here stays in the file, unused
                for key in ("size_mm", "axis"):
                    self.form.setRowVisible(self.fields[key], False)
                try:
                    size = graph.kind(sizer).print_size(SimpleNamespace(**graph.settings(sizer)))
                except TypeError:                                   # a text in the file
                    size = None
                self.form.insertRow(0, "Print size", QLabel((f"{size[0]:g} \u00d7 {size[1]:g} mm, " if size else "") + f"set by {graph.label(sizer)}"))
        if kind and (kind.inputs or kind.needs_frame):
            line = QFrame()
            line.setFrameShape(QFrame.Shape.HLine)
            column.addWidget(line)
            self._add_inputs(graph, kind, column)
        if kind and kind.may_drop:
            self.keep = QCheckBox("Keep on disk")
            self.keep.setToolTip("Off = deleted after use, rebuilt when needed")
            self.keep.setChecked(raw.get("keep", kind.keep) is True)
            self.keep.toggled.connect(lambda on: self.changed.emit("keep", on))
            column.addWidget(self.keep)
        column.addStretch(1)

    def _set(self, key, value):
        self.values.values[key] = value
        self._show_rows()
        self.changed.emit(key, value)

    def _show_rows(self):
        """Only the settings that do something with the others as they are."""
        for key, s in self.setting_of.items():
            if s.only:
                self.form.setRowVisible(self.fields[key], shown(s, self.values.get(s.only[0])))

    def _add_inputs(self, graph, kind, column):
        form = QFormLayout()
        for i in kind.inputs:
            links = graph.links(self.id).get(i.name, [])
            names = [graph.label(split(x)[0]) if split(x)[0] in graph.ids else x for x in links]
            title = QLabel(f"<span style='color:{colour_of(i.type).name()}'>&#9679;</span> {i.name.replace('_', ' ')}")
            title.setToolTip(f"{i.type}{', several' if i.many else ''}{'' if i.required else ', optional'}")
            if i.ordered and links:                                 # as they lie on the map: the last one, which wins, at the top
                form.addRow(title, self._order_of(graph, i.name, links, names))
            else:
                form.addRow(title, QLabel(", ".join(names) or ("Not connected" if i.required else "Not connected (optional)")))
        if kind.needs_frame:
            frames = graph.frames()
            title = QLabel(f"<span style='color:{colour_of('frame').name()}'>&#9632;</span> frame")
            title.setToolTip("Outline and scale; no noodle needed")
            form.addRow(title, QLabel(f"{graph.label(frames[0])} (automatic)" if frames else "No Outer Border node (or Frame Picker)"))
        column.addLayout(form)

    def _order_of(self, graph, name, links, names):
        """Layers, one over the other, with their filaments and buttons to move them."""
        rows, last, filaments = QWidget(), len(links) - 1, colours_of(graph)
        box = QVBoxLayout(rows)
        box.setContentsMargins(0, 0, 0, 0)
        rows.setToolTip("Top wins where layers overlap")
        for k in range(last, -1, -1):
            line, source, square = QHBoxLayout(), split(graph.origin(links[k]))[0], QLabel()     # through filters, to the layer's own node
            slot = graph.settings(source).get("filament") if source in graph.ids else None
            square.setPixmap(swatch(filaments[slot - 1] if isinstance(slot, int) and 0 < slot <= len(filaments) else None))
            line.addWidget(square)
            line.addWidget(QLabel(names[k]), 1)
            for text, to in (("Up", k + 1), ("Down", k - 1)):
                button = QPushButton(text)
                button.setEnabled(0 <= to <= last)
                moved = links[:k] + links[k + 1:]
                moved.insert(to, links[k])
                button.clicked.connect(lambda _=False, moved=moved: self.order.emit(name, moved))
                line.addWidget(button)
            box.addLayout(line)
        return rows

    def show_state(self, state, text, folder, busy, by_hand):
        """state, text: as on the node; folder: with its results; busy: a run is on its way; by_hand: files the user has to get."""
        colour = STATES.get(state, "#808890")
        self.state.setText(text)
        self.state.setStyleSheet(f"QLabel {{ border: 0px solid {colour}; border-left-width: 4px; padding: 5px 8px; }}")
        enabled = {"run": not busy and state not in ("problem", "off"), "find": not busy and state not in ("problem", "off", "current"),
                   "result": any((folder / f).is_file() for f in self.results), "debug": any((folder / f).is_file() for f in self.others),
                   "stop": state in ("running", "queued")}
        for name, button in self.buttons.items():
            button.setEnabled(enabled[name])
        if "run" in self.buttons:
            self.buttons["run"].setText("Rerun" if state == "current" else "Run to here")
        self.show_by_hand(folder.parent.parent, by_hand)

    def show_by_hand(self, project, paths):
        if self.box is not None and self.box.paths == paths or self.box is None and not paths:
            return
        if self.box is not None:
            self.place.removeWidget(self.box)
            self.box.deleteLater()
            self.box = None
        if paths:
            self.box = ByHandBox(project, paths)
            self.box.paths = paths
            self.box.picked.connect(self.dropped)
            self.place.addWidget(self.box)


class GroupPanel(QWidget):
    """A group: its name and its nodes. It has no settings of its own."""
    changed = Signal(str, object)                                   # label or open, and its value
    member = Signal(str)                                            # a node of it was clicked
    ungroup = Signal()
    save = Signal()                                                 # as a template

    def __init__(self, graph, group_id):
        super().__init__()
        self.id, self.graph = group_id, graph
        column = QVBoxLayout(self)
        self.name = QLineEdit(graph.group_label(group_id) if graph.doc["groups"][group_id].get("label") else "")
        self.name.setPlaceholderText("Group")
        self.name.setToolTip("Name. Empty = Group")
        font = self.name.font()
        font.setBold(True)
        font.setPointSizeF(font.pointSizeF() * 1.2)
        self.name.setFont(font)
        self.name.textChanged.connect(lambda text: self.changed.emit("label", text.strip() or "Group"))
        column.addWidget(self.name)
        about = QLabel("Nodes shown as one box. Results and states are those of its nodes.")
        about.setWordWrap(True)
        column.addWidget(about)
        line = QHBoxLayout()
        self.buttons = {}
        is_open = graph.is_open(group_id)
        for name, text, tip, action in (("open", "Collapse" if is_open else "Open", "Double-click its head", lambda: self.changed.emit("open", not is_open)),
                                        ("ungroup", "Ungroup", "Nodes stay", self.ungroup.emit),
                                        ("save", "Save as template...", "In the Add menu, under My Groups", self.save.emit)):
            button = self.buttons[name] = QPushButton(text)
            button.setToolTip(tip)
            button.clicked.connect(lambda _=False, action=action: action())
            line.addWidget(button)
        line.addStretch(1)
        column.addLayout(line)
        column.addWidget(QLabel("Nodes"))
        self.list = QListWidget()
        self.list.itemClicked.connect(lambda item: self.member.emit(item.data(Qt.ItemDataRole.UserRole)))
        column.addWidget(self.list, 1)

    def show_states(self, state_of):
        """state_of(id) -> (state, text) of each node."""
        self.list.clear()
        for i in self.graph.members(self.id):
            state, text = state_of(i)
            item = QListWidgetItem(f"{self.graph.label(i)}: {text.splitlines()[0] if text else ''}")
            item.setData(Qt.ItemDataRole.UserRole, i)
            item.setForeground(QColor(STATES.get(state, "#808890")))
            item.setToolTip(text)
            self.list.addItem(item)


def shown(setting, value):
    """Whether a setting with only = (key, value) shows while that key has this value; a value "!x": any but x; ">0": a number above 0."""
    key, wanted = setting.only
    if wanted == ">0":
        return isinstance(value, (int, float)) and value > 0
    return value != wanted[1:] if wanted.startswith("!") else value == wanted
