"""The New project dialog: an empty project, or one for US states or for Greenland with its source data and settings filled in."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QVBoxLayout, QWidget)

from tiler.core.fetch import size_text
from tiler.ui import greenland, us_states
from tiler.ui.project import ProjectError, check_name

EMPTY, STATES, GREENLAND = range(3)                                 # what the project starts with


class NewProjectDialog(QDialog):
    def __init__(self, projects, parent=None):
        """projects: the folder it goes in."""
        super().__init__(parent)
        self.setWindowTitle("New project")
        self.projects = projects
        self.name = QLineEdit()
        self.name.setPlaceholderText("becomes the folder name")
        self.kind = QComboBox()
        self.kind.addItems(["Empty project", "US states", "Greenland"])

        self.search = QLineEdit(placeholderText="Search", clearButtonEnabled=True)
        self.list = QListWidget()
        for code, name in us_states.names().items():
            item = QListWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, code)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.list.addItem(item)
        self.size = QDoubleSpinBox(minimum=10, maximum=100_000, decimals=0, value=300, singleStep=50, suffix=" mm")
        self.size.setToolTip("Length of the map's longer side on the print. It can be changed later.")
        self.edge = QComboBox()
        self.edge.addItems(["The state line", "Around the state, with the land beyond"])
        self.edge.setToolTip("The state line: the map is the state's own outline (with a strip of sea, if you like).\n"
                             "Around the state: the map goes on past it, with the neighbouring land in one plain colour and sea all round,\n"
                             "drawn 20 mm out from the state's coast. It can be changed later, in the Prep tab (Outermost border, Unmapped land).")
        self.sea = QDoubleSpinBox(minimum=0, maximum=100, decimals=0, value=0, singleStep=5, suffix=" mm", specialValueText="none")
        self.sea.setToolTip("Width on the print. For states on the sea or a Great Lake: none = the map ends at the shore. The strip stops where a neighbour's\n"
                            "coast begins. It can be changed later, in the Prep tab (Outermost border).")
        self.about = QLabel()
        self.about.setWordWrap(True)
        self.states_part = QWidget()
        column = QVBoxLayout(self.states_part)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.search)
        column.addWidget(self.list, 1)
        self.map_part = QWidget()                                   # what US states and Greenland have in common
        column = QVBoxLayout(self.map_part)
        column.setContentsMargins(0, 0, 0, 0)
        self.form = QFormLayout()
        self.form.addRow("Print size", self.size)
        self.form.addRow("Edge of the map", self.edge)
        self.form.addRow("Strip of sea", self.sea)
        column.addLayout(self.form)
        column.addWidget(self.about)

        self.problem = QLabel()
        self.problem.setWordWrap(True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText("Create")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        column = QVBoxLayout(self)
        form = QFormLayout()
        form.addRow("Start with", self.kind)
        form.addRow("Name", self.name)
        column.addLayout(form)
        column.addWidget(self.states_part, 1)
        column.addWidget(self.map_part)
        column.addStretch(0)
        column.addWidget(self.problem)
        column.addWidget(self.buttons)

        self._suggested = ""                                        # the name follows the states until the user types one
        self.kind.currentIndexChanged.connect(self._kind_changed)
        self.name.textChanged.connect(self._update)
        self.search.textChanged.connect(self._filter)
        self.list.itemChanged.connect(self._update)
        self.list.itemActivated.connect(self._toggle)
        self.size.valueChanged.connect(self._update)
        self.sea.valueChanged.connect(self._update)
        self.edge.currentIndexChanged.connect(self._update)
        self._kind_changed()

    def _kind_changed(self):
        self._update()
        self.layout().activate()
        self.resize(460, 560 if self.kind.currentIndex() == STATES else self.minimumSizeHint().height())

    @property
    def region(self):
        """The template the project is filled in from: "US states", "Greenland", or None for an empty project."""
        return {STATES: "US states", GREENLAND: greenland.NAME}.get(self.kind.currentIndex())

    @property
    def states(self):
        """Codes of the ticked ones; none unless the project is for US states."""
        if self.kind.currentIndex() != STATES:
            return []
        items = (self.list.item(i) for i in range(self.list.count()))
        return [i.data(Qt.ItemDataRole.UserRole) for i in items if i.checkState() == Qt.CheckState.Checked]

    @property
    def around(self):
        """Does the map go on past the state line?"""
        return bool(self.states) and self.edge.currentIndex() == 1

    @property
    def sea_mm(self):
        """Width of the strip of sea; 0 for states without a coast, and for a map that goes on past the state line."""
        return self.sea.value() if self.states and us_states.on_a_coast(self.states) and not self.around else 0.0

    def _toggle(self, item):
        checked = item.checkState() == Qt.CheckState.Checked
        item.setCheckState(Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked)

    def _filter(self, text):
        """Ticked ones stay in sight."""
        for i in range(self.list.count()):
            item = self.list.item(i)
            found = text.strip().lower() in item.text().lower() or text.strip().upper() == item.data(Qt.ItemDataRole.UserRole)
            item.setHidden(not found and item.checkState() != Qt.CheckState.Checked)

    def _suggest(self, name):
        """The name follows the choice until the user types one."""
        if self.name.text() == self._suggested:
            self._suggested = name
            self.name.blockSignals(True)
            self.name.setText(name)
            self.name.blockSignals(False)

    def _update(self):
        kind, states, sea, around = self.kind.currentIndex(), self.states, self.sea_mm, self.around
        self.sea.setEnabled(bool(states) and us_states.on_a_coast(states) and not around)
        self.states_part.setVisible(kind == STATES)
        self.map_part.setVisible(kind != EMPTY)
        for row in (self.edge, self.sea):
            self.form.setRowVisible(row, kind == STATES)
        if kind == GREENLAND:
            self._suggest(greenland.NAME)
            left = max(0, greenland.download_bytes() - greenland.bytes_here())
            self.about.setText((f"About {size_text(left)} to download" if left else "Nothing to download")
                               + " besides heights and land cover, which the stages find for the map. Coast and glaciers come from GIMP's 2020 "
                               "masks, at the cell size the print needs (90 m for all of Greenland; 30 or 15 m for a small part of it, up to "
                               f"{size_text(greenland.BYTES[15])}). The map goes on past the coast, with Canada in one plain colour and sea all round. "
                               f"By hand, when its stage asks: {', '.join(greenland.by_hand())}.")
        elif states:
            self._suggest(us_states.in_words(states) if len(states) < 4 else f"{len(states)} states")
            scale = float(f"{us_states.rough_scale(states, self.size.value()):.2g}")
            here = us_states.bytes_here(states, sea > 0, around)
            left = max(0, us_states.download_bytes(states, sea > 0, around) - here)
            unknown = " (and the glacier outlines, size not known yet)" if us_states.has_unknown_sizes(states) else ""
            hand = us_states.by_hand(states, around)
            self.about.setText(f"{len(states)} picked. " + (f"About {size_text(left)} to download" if left else "Nothing to download") + unknown
                               + (f" ({size_text(here)} more is here already)" if here and left else "")
                               + f" besides heights and land cover, which the stages find for the map (scale about 1 : {scale:,.0f}). "
                               + ("The map goes on past the state line, with sea all round." if around
                                  else f"The map ends {sea:g} mm off the coast, and elsewhere at the outline." if sea else "The map ends at the outline.")
                               + (f" By hand, when its stage asks: {', '.join(hand)}." if hand else ""))
        else:
            self._suggest("")
            self.about.setText("Tick one or more: all 50 states and DC.")
        problem = "No state is picked yet." if kind == STATES and not states else ""
        if not problem and self.name.text().strip():
            try:
                check_name(self.name.text().strip(), self.projects)
            except ProjectError as e:
                problem = str(e)
        self.problem.setText(problem)
        self.ok.setEnabled(not problem and bool(self.name.text().strip()))
