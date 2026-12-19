"""The New project dialog: an empty project, or one from a region template: a place picked in a tree of the whole world (World, continents, countries,
states / provinces, counties / districts), with its source data and settings filled in by the place's recipe (tiler/ui/regions.py). Places without a
recipe are greyed out. Parts of a place are made when it is first opened (or found by a search): the tree has about 50,000 places."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel, QLineEdit, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from tiler.core.fetch import size_text
from tiler.ui import greenland, svalbard, us_states
from tiler.ui.project import ProjectError, check_name
from tiler.ui.regions import US_STATES, find, path_to, recipe_of, recipes, world

# Recipes for one region each: modules with NAME, CODES, fill(project, print_mm), download_bytes(), bytes_here() and about(left)
REGIONS = {r.NAME: r for r in (greenland, svalbard)}
EMPTY, REGION = range(2)                                            # what the project starts with
SHOWN_AT_MOST = 500                                                 # search hits put in the tree


class PlaceItem(QTreeWidgetItem):
    """One place; its parts are made when it is first opened."""

    def __init__(self, parent, node, grey):
        code = node.get("c", "")
        super().__init__(parent, [node["n"], code])
        self.node, self.code, self.loaded = node, code, not node.get("k")
        recipe, kind = recipe_of(code), node.get("t", "")
        if recipe:
            self.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
            self.setCheckState(0, Qt.CheckState.Unchecked)
            self.setToolTip(0, f"{kind}. Recipe: {recipe.name}")
        else:
            self.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.setToolTip(0, (f"{kind}. " if kind else "") + ("No recipe for it as a whole; some of its parts have one" if node["has"]
                                                                 else "No recipe for this place yet"))
            if not node["has"]:
                for column in range(2):
                    self.setForeground(column, grey)
        if not self.loaded:
            self.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)

    @property
    def ticked(self):
        return bool(self.flags() & Qt.ItemFlag.ItemIsUserCheckable) and self.checkState(0) == Qt.CheckState.Checked


class NewProjectDialog(QDialog):
    def __init__(self, projects, parent=None):
        """projects: the folder it goes in."""
        super().__init__(parent)
        self.setWindowTitle("New project")
        self.projects = projects
        self.name = QLineEdit()
        self.name.setPlaceholderText("becomes the folder name")
        self.kind = QComboBox()
        self.kind.addItems(["Empty project", "Region template"])

        self.search = QLineEdit(placeholderText="Search by name or code (Iowa, US-IA, GL)", clearButtonEnabled=True)
        self.only = QCheckBox("Only places with a recipe")
        self.note = QLabel()
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Place", "Code"])
        self.tree.setUniformRowHeights(True)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, self.tree.header().ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, self.tree.header().ResizeMode.ResizeToContents)
        self._grey = self.palette().color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text)
        self._item_of = {}                                          # id(node): its item, for the places made so far
        self._pickable = []                                         # items made so far that have a recipe
        self.tree.itemExpanded.connect(self._load)
        self.root = self._make(self.tree.invisibleRootItem(), world())
        self._load(self.root)
        for i in range(self.root.childCount()):                     # countries are there from the start
            self._load(self.root.child(i))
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
        column.addWidget(self.note)
        column.addWidget(self.tree, 1)
        self.note.hide()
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

    def _make(self, parent, node):
        item = PlaceItem(parent, node, self._grey)
        self._item_of[id(node)] = item
        if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            self._pickable.append(item)
        return item

    def _load(self, item):
        """Makes the place's parts, the first time; hidden like the rest when only places with a recipe are shown."""
        if item.loaded:
            return
        item.loaded = True
        self.tree.blockSignals(True)
        for node in item.node["k"]:
            self._make(item, node).setHidden(self.only.isChecked() and not node["has"])
        self.tree.blockSignals(False)

    def item(self, code):
        """The item of the place with this code, made if it isn't yet (and the places above it)."""
        return self._reveal(path_to(code))

    def _reveal(self, path):
        """Makes the items down to the last node of path; returns its item."""
        item = self.root
        for node in path[1:]:
            self._load(item)
            item = self._item_of[id(node)]
        return item

    def _show(self, item):
        """Unhides the item and opens the way to it."""
        item.setHidden(False)
        while (item := item.parent()):
            item.setHidden(False)
            item.setExpanded(True)

    def _open_default(self):
        """World and the continents with a recipe somewhere are open, and the way to every ticked place; nothing else."""
        for item in self._item_of.values():
            item.setExpanded(item is self.root or (item.parent() is self.root and item.node["has"]))
        for item in self._pickable:
            if item.ticked:
                self._show(item)

    def _kind_changed(self):
        self._update()
        self.layout().activate()
        self.resize(520, 640 if self.kind.currentIndex() == REGION else self.minimumSizeHint().height())

    @property
    def codes(self):
        """ISO codes of the ticked places; none for an empty project."""
        return [i.code for i in self._pickable if i.ticked] if self.kind.currentIndex() == REGION else []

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
        """Start from a region template, and tick these places (ISO codes)."""
        self.kind.setCurrentIndex(REGION)
        for code in codes:
            item = self.item(code)
            item.setCheckState(0, Qt.CheckState.Checked)
            self._show(item)
            self.tree.scrollToItem(item)

    def _ticked(self, item):
        """Places of one recipe at a time, and only one unless the recipe takes several: ticking another unticks the others."""
        if not item.ticked:
            self._update()
            return
        recipe = recipe_of(item.code)
        self.tree.blockSignals(True)
        for other in self._pickable:
            if other is not item and other.ticked and (recipe_of(other.code) != recipe or not recipe.several):
                other.setCheckState(0, Qt.CheckState.Unchecked)
        self.tree.blockSignals(False)
        self._update()

    def _toggle(self, item):
        if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            item.setCheckState(0, Qt.CheckState.Unchecked if item.ticked else Qt.CheckState.Checked)

    def _filter(self):
        """Matches by name (part of it, accents left out) or code (whole, or the part after the dash), with the way to them open and their own
        parts closed; ticked places stay in sight."""
        text, only = self.search.text().strip(), self.only.isChecked()
        self.tree.setUpdatesEnabled(False)
        if text:
            hits = find(text, only)
            first = sorted(hits, key=lambda hit: len(hit[1]))[:SHOWN_AT_MOST]                 # bigger places first: countries, states, counties
            shown = [self._reveal(above + (node,)) for node, above in first]                 # made first: making parts shows them
            for item in self._item_of.values():
                item.setHidden(True)
                item.setExpanded(False)
            for item in shown + [i for i in self._pickable if i.ticked]:
                self._show(item)
            self.note.setText(f"{SHOWN_AT_MOST:,} of {len(hits):,} places found, the biggest: type more to narrow it down." if len(hits) > SHOWN_AT_MOST
                              else "" if hits else "Nothing found.")
        else:
            for item in self._item_of.values():
                item.setHidden(only and not item.node["has"] and not item.ticked)
            self._open_default()
            self.note.setText("")
        self.note.setVisible(bool(self.note.text()))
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
