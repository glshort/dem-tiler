"""The New project dialog: an empty project, or one for a place picked in a tree of the whole world (continents, countries, their subdivisions),
with its source data and settings filled in by the place's recipe (tiler/ui/regions.py). Places without a recipe are shown greyed out."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel, QLineEdit, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from tiler.core.fetch import size_text
from tiler.ui import greenland, svalbard, us_states
from tiler.ui.project import ProjectError, check_name
from tiler.ui.regions import US_STATES, recipe_of, recipes, world

# Recipes for one region each: modules with NAME, CODES, fill(project, print_mm), download_bytes(), bytes_here() and about(left)
REGIONS = {r.NAME: r for r in (greenland, svalbard)}
EMPTY, REGION = range(2)                                            # what the project starts with
CODE, HAS_RECIPE = Qt.ItemDataRole.UserRole, Qt.ItemDataRole.UserRole + 1   # item data: the ISO code; whether it or a part of it has a recipe
OPEN_DEPTH = 2                                                      # continents and their parts with a recipe somewhere are open at first


class NewProjectDialog(QDialog):
    def __init__(self, projects, parent=None):
        """projects: the folder it goes in."""
        super().__init__(parent)
        self.setWindowTitle("New project")
        self.projects = projects
        self.name = QLineEdit()
        self.name.setPlaceholderText("becomes the folder name")
        self.kind = QComboBox()
        self.kind.addItems(["Empty project", "A place"])

        self.search = QLineEdit(placeholderText="Search by name or code (Iowa, US-IA, GL)", clearButtonEnabled=True)
        self.only = QCheckBox("Only places with a recipe")
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Place", "Code"])
        self.tree.setUniformRowHeights(True)
        self._grey = self.palette().color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text)
        self._pickable = []                                         # items that have a recipe
        for node in world():
            self._add(self.tree.invisibleRootItem(), node)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, self.tree.header().ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, self.tree.header().ResizeMode.ResizeToContents)
        self._open_default()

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
        self.places_part = QWidget()
        column = QVBoxLayout(self.places_part)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.search)
        column.addWidget(self.only)
        column.addWidget(self.tree, 1)
        self.map_part = QWidget()                                   # what all places have in common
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
        column.addWidget(self.places_part, 1)
        column.addWidget(self.map_part)
        column.addStretch(0)
        column.addWidget(self.problem)
        column.addWidget(self.buttons)

        self._suggested = ""                                        # the name follows the places until the user types one
        self.kind.currentIndexChanged.connect(self._kind_changed)
        self.name.textChanged.connect(self._update)
        self.search.textChanged.connect(self._filter)
        self.only.toggled.connect(self._filter)
        self.tree.itemChanged.connect(self._ticked)
        self.tree.itemActivated.connect(self._toggle)
        self.size.valueChanged.connect(self._update)
        self.sea.valueChanged.connect(self._update)
        self.edge.currentIndexChanged.connect(self._update)
        self._kind_changed()

    def _add(self, parent, node):
        """The node and its parts; True if any of them has a recipe."""
        code = node.get("c", "")
        item = QTreeWidgetItem(parent, [node["n"], code])
        item.setData(0, CODE, code)
        recipe = recipe_of(code) if code else None
        has = bool(recipe)
        for kid in node.get("k", []):
            has |= self._add(item, kid)
        item.setData(0, HAS_RECIPE, has)
        kind = node.get("t", "")
        if recipe:
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
            item.setCheckState(0, Qt.CheckState.Unchecked)
            item.setToolTip(0, f"{kind}. Recipe: {recipe.name}")
            self._pickable.append(item)
        else:
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            item.setToolTip(0, (f"{kind}. " if kind else "") + ("No recipe for it as a whole; some of its parts have one" if has
                                                                 else "No recipe for this place yet"))
            if not has:
                for column in range(2):
                    item.setForeground(column, self._grey)
        return has

    def _items(self, parent=None):
        """Every item below parent, depth first."""
        parent = parent or self.tree.invisibleRootItem()
        for i in range(parent.childCount()):
            yield parent.child(i)
            yield from self._items(parent.child(i))

    def _open_default(self):
        """Continents and their parts that have a recipe somewhere are open, and the way to every ticked place."""
        def walk(item, depth):
            ticked = any([walk(item.child(i), depth + 1) for i in range(item.childCount())])
            item.setExpanded(ticked or (depth < OPEN_DEPTH and bool(item.data(0, HAS_RECIPE))))
            return ticked or self._is_ticked(item)
        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            walk(root.child(i), 0)

    @staticmethod
    def _is_ticked(item):
        return bool(item.flags() & Qt.ItemFlag.ItemIsUserCheckable) and item.checkState(0) == Qt.CheckState.Checked

    def _kind_changed(self):
        self._update()
        self.layout().activate()
        self.resize(520, 640 if self.kind.currentIndex() == REGION else self.minimumSizeHint().height())

    @property
    def codes(self):
        """ISO codes of the ticked places; none for an empty project."""
        if self.kind.currentIndex() != REGION:
            return []
        return [i.data(0, CODE) for i in self._pickable if i.checkState(0) == Qt.CheckState.Checked]

    @property
    def recipe(self):
        """The recipe of the ticked places, or None."""
        codes = self.codes
        return recipe_of(codes[0]) if codes else None

    @property
    def region(self):
        """The template the project is filled in from: "US states", a name in REGIONS, or None (an empty project, or nothing ticked yet)."""
        return self.recipe.name if self.recipe else None

    @property
    def states(self):
        """Postal codes of the ticked US states; none unless the project is for US states."""
        return [c.removeprefix("US-") for c in self.codes] if self.region == US_STATES else []

    @property
    def around(self):
        """Does the map go on past the state line?"""
        return bool(self.states) and self.edge.currentIndex() == 1

    @property
    def sea_mm(self):
        """Width of the strip of sea; 0 for states without a coast, and for a map that goes on past the state line."""
        return self.sea.value() if self.states and us_states.on_a_coast(self.states) and not self.around else 0.0

    def pick(self, *codes):
        """Start with a place, and tick these (ISO codes)."""
        self.kind.setCurrentIndex(REGION)
        for item in self._pickable:
            if item.data(0, CODE) in codes:
                item.setCheckState(0, Qt.CheckState.Checked)
                self.tree.scrollToItem(item)

    def _ticked(self, item):
        """Places of one recipe at a time, and only one unless the recipe takes several: ticking another unticks the others."""
        if not self._is_ticked(item):
            self._update()
            return
        recipe = recipe_of(item.data(0, CODE))
        self.tree.blockSignals(True)
        for other in self._pickable:
            if other is not item and self._is_ticked(other) and (recipe_of(other.data(0, CODE)) != recipe or not recipe.several):
                other.setCheckState(0, Qt.CheckState.Unchecked)
        self.tree.blockSignals(False)
        self._update()

    def _toggle(self, item):
        if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            item.setCheckState(0, Qt.CheckState.Unchecked if self._is_ticked(item) else Qt.CheckState.Checked)

    def _filter(self):
        """Matches by name (part of it) or code (whole, or the part after the dash), with the way to them open and their own parts closed;
        ticked places stay in sight."""
        text, only = self.search.text().strip().lower(), self.only.isChecked()

        def walk(item, under_hit):
            name, code = item.text(0).lower(), item.text(1).lower()
            hit = bool(text) and (text in name or (bool(code) and (code == text or code.split("-")[-1] == text)))
            below = any([walk(item.child(i), under_hit or hit) for i in range(item.childCount())])
            ticked = self._is_ticked(item)
            allowed = not only or bool(item.data(0, HAS_RECIPE))
            item.setHidden(not (ticked or below or (allowed and (not text or hit or under_hit))))
            if text:
                item.setExpanded(below)
            return hit or below or ticked

        self.tree.setUpdatesEnabled(False)
        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            walk(root.child(i), False)
        if not text:
            self._open_default()
        self.tree.setUpdatesEnabled(True)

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
        self.places_part.setVisible(kind == REGION)
        self.map_part.setVisible(kind == REGION)
        for row in (self.edge, self.sea):
            self.form.setRowVisible(row, bool(states))
        if (region := REGIONS.get(self.region)):
            self._suggest(region.NAME)
            self.about.setText(region.about(max(0, region.download_bytes() - region.bytes_here())))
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
            self.about.setText("Tick a place. Recipes so far: " + "; ".join(f"{r.name} ({len(r.codes)})" if r.several else r.name for r in recipes())
                               + ". Places in grey have none yet. US states can be ticked together.")
        problem = "No place is picked yet." if kind == REGION and not self.codes else ""
        if not problem and self.name.text().strip():
            try:
                check_name(self.name.text().strip(), self.projects)
            except ProjectError as e:
                problem = str(e)
        self.problem.setText(problem)
        self.ok.setEnabled(not problem and bool(self.name.text().strip()))
