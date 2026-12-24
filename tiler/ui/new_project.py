"""The New project dialog: an empty project, a custom region (land polygons of the user's own, tiler/ui/custom_region.py), or one from a region template: a place picked in a tree of the whole world (World, continents, countries,
states / provinces, counties / districts), with its source data and settings filled in by the place's recipe (tiler/ui/regions.py). Places without a
recipe are greyed out. Parts of a place are made when it is first opened (or found by a search): the tree has about 50,000 places."""
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QEvent, QFile, Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from tiler.core.common import crs_label, parse_crs
from tiler.core.fetch import size_text
from tiler.core.graph import Graph, GraphError
from tiler.core.templates import own_templates, templates_in
from tiler.ui import countries, country_states, custom_region, greenland, svalbard, us_states
from tiler.ui.project import ProjectError, check_name
from tiler.ui.regions import COUNTRIES, STATES, US_STATES, find, path_to, recipe_of, recipes, together, world

# Recipes for one region each: modules with NAME, CODES, fill(project, print_mm), download_bytes(), bytes_here() and about(left)
REGIONS = {r.NAME: r for r in (greenland, svalbard)}
EMPTY, REGION, CUSTOM, MINE = range(4)                              # what the project starts with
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
            self.setToolTip(0, (f"{kind}. " if kind else "") + ("No recipe; some subdivisions have one" if node["has"]
                                                                 else "No recipe"))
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
        self.name.setPlaceholderText("Folder name")
        self.kind = QComboBox()
        self.kind.addItems(["Empty project", "Region template", "Custom region...", "My template"])
        self.kind.setItemData(CUSTOM, "Land polygons of your own (GeoPackage): the map's edge, projection and scale come from them",
                              Qt.ItemDataRole.ToolTipRole)
        self.kind.setItemData(MINE, "A project saved with File > Save as template...", Qt.ItemDataRole.ToolTipRole)
        self.shelf = templates_in(projects)
        self.mine = QListWidget()
        self.mine.currentRowChanged.connect(self._template_picked)
        self.mine.itemActivated.connect(lambda _: self.ok.isEnabled() and self.accept())
        delete = QPushButton("Delete...")
        delete.setToolTip("To the Recycle Bin")
        delete.clicked.connect(self.delete_template)
        self.mine_part = QWidget()
        column = QVBoxLayout(self.mine_part)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.mine, 1)
        row = QHBoxLayout()
        row.addWidget(delete)
        row.addStretch(1)
        column.addLayout(row)
        self._templates = []
        self.confirm = lambda text: QMessageBox.question(self, "Delete template", text) == QMessageBox.StandardButton.Yes       # tests replace these
        self.trash = lambda path: QFile.moveToTrash(str(path))
        self.custom_path, self._custom_crs, self._custom_problem, self._last_kind = None, None, "", EMPTY
        self.file_label = QLabel()
        self.file_label.setWordWrap(True)
        change = QPushButton("Change...")
        change.clicked.connect(self.choose_file)
        self.file_part = QWidget()
        row = QHBoxLayout(self.file_part)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.file_label, 1)
        row.addWidget(change)

        self.search = QLineEdit(placeholderText="Name or code (Iowa, US-IA, GL)", clearButtonEnabled=True)
        self.only = QCheckBox("Recipes only", checked=True)                 # on at first: places without a recipe out of sight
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
        self._own_size = None                                       # of the picked template's frame (Frame Picker), which then sets the print size
        self.size.setToolTip("Longer side of the print. Changeable later: Print Settings node")
        self.edge = QComboBox()
        self.edge.addItems(["State line", "State + surroundings"])
        self.edge.setToolTip("Line / border: the place's own outline (optional sea strip).\n"
                             "+ surroundings: neighbouring land in one colour, sea all round, border 20 mm off the coast.\n"
                             "Changeable later: Outer Border, Unmapped Land Mask nodes.")
        self.sea = QDoubleSpinBox(minimum=0, maximum=100, decimals=0, value=0, singleStep=5, suffix=" mm", specialValueText="none")
        self.sea.setToolTip("Print width; coastal places only. none = map ends at the shore. Stops at neighbouring coasts.\n"
                            "Changeable later: Outer Border node.")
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
        self.form.addRow("Map edge", self.edge)
        self.form.addRow("Sea strip", self.sea)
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
        form.addRow("Land", self.file_part)
        self._top_form = form
        column.addLayout(form)
        column.addWidget(self.places_part, 1)
        column.addWidget(self.mine_part, 1)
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
        self._fill_templates()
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
        if self.kind.currentIndex() == CUSTOM and self.custom_path is None and not self.choose_file():
            self.kind.setCurrentIndex(self._last_kind)                  # no file picked: back to what it was
            return
        self._last_kind = self.kind.currentIndex()
        self._template_picked(self.mine.currentRow())
        self.layout().activate()
        self.resize(520, 640 if self.kind.currentIndex() == REGION else 480 if self.kind.currentIndex() == MINE else self.minimumSizeHint().height())

    # ---------------------------------------------------------------- templates of one's own
    def _fill_templates(self):
        self._templates = own_templates(self.shelf, "project")
        self.mine.clear()
        for t in self._templates:
            item = QListWidgetItem(f"{t.name}" + (f": {t.about}" if t.about else "") + (f"  ({t.saved})" if t.saved else ""))
            item.setToolTip(str(t.folder))
            self.mine.addItem(item)
        if self._templates:
            self.mine.setCurrentRow(0)
        self.kind.model().item(MINE).setEnabled(bool(self._templates))

    @property
    def template(self):
        """The template of one's own the project is made from, or None."""
        row = self.mine.currentRow()
        return self._templates[row] if self.kind.currentIndex() == MINE and 0 <= row < len(self._templates) else None

    def _template_picked(self, row):
        if 0 <= row < len(self._templates) and self.kind.currentIndex() == MINE:     # its print size
            t = self._templates[row]
            try:
                g = Graph.load(t.folder)
                self._own_size = g.kind(sizer).print_size(SimpleNamespace(**g.settings(sizer))) if (sizer := g.sizer()) else None
                size = max(self._own_size) if self._own_size else g.settings("print")["size_mm"]
            except (GraphError, KeyError, TypeError):
                size = None
            if size:
                self.size.setValue(size)
        self._update()

    def pick_template(self, name):
        """Start from one's own template of this name (tests)."""
        self.kind.setCurrentIndex(MINE)
        self.mine.setCurrentRow(next(k for k, t in enumerate(self._templates) if t.name == name))

    def delete_template(self):
        t = self.template
        if t and self.confirm(f"Delete template {t.name}?\n{t.folder}"):
            if not self.trash(t.folder):
                self.problem.setText(f"Can't move {t.folder} to the Recycle Bin")
                return
            self._fill_templates()
            if not self._templates:
                self.kind.setCurrentIndex(EMPTY)
            self._update()

    def choose_file(self):
        """Asks for the land polygons; True if a file was picked."""
        start = str(Path(self.custom_path).parent) if self.custom_path else ""
        path, _ = QFileDialog.getOpenFileName(self, "Land polygons", start, custom_region.FILTER)
        if path:
            self.use_file(path)
        return bool(path)

    def use_file(self, path):
        """Start from these land polygons (tests call it in place of the file dialog)."""
        self.custom_path = str(path)
        self._check_file()
        self.file_label.setText(Path(path).name)
        self.file_label.setToolTip(str(path))
        self._suggest(Path(path).stem)
        if self.kind.currentIndex() != CUSTOM:
            self.kind.setCurrentIndex(CUSTOM)
        else:
            self._update()

    def _check_file(self):
        """Reads the picked file again: it may have changed since (polygons drawn in QGIS and saved after it was picked)."""
        try:
            _, crs = custom_region.look(self.custom_path)
            self._custom_crs, self._custom_problem = crs, ""
        except custom_region.ProjectError as e:
            self._custom_crs, self._custom_problem = None, str(e)

    def changeEvent(self, event):
        """Back from another window (QGIS): the picked file is checked again."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow() and self.custom_path:
            before = (self._custom_crs, self._custom_problem)
            self._check_file()
            if (self._custom_crs, self._custom_problem) != before:
                self._update()

    @property
    def custom(self):
        """The land polygons a custom region starts from, or None."""
        return self.custom_path if self.kind.currentIndex() == CUSTOM else None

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
    def country(self):
        """ISO code of the ticked country, if the project is for one of the Countries recipe; else None."""
        return self.codes[0] if self.region == COUNTRIES else None

    @property
    def provinces(self):
        """ISO codes of the ticked states of another country than the US; none unless the project is for them."""
        return self.codes if self.region == STATES else []

    @property
    def around(self):
        """Does the map go on past the state line / the border?"""
        return bool(self.states or self.country or self.provinces) and self.edge.currentIndex() == 1

    def _coastal(self):
        return (us_states.on_a_coast(self.states) if self.states else countries.on_a_coast(self.country) if self.country
                else country_states.on_a_coast(self.provinces) if self.provinces else False)

    @property
    def sea_mm(self):
        """Width of the strip of sea; 0 for places without a coast, and for a map that goes on past the state line / the border."""
        return self.sea.value() if self._coastal() and not self.around else 0.0

    def pick(self, *codes):
        """Start from a region template, and tick these places (ISO codes)."""
        self.kind.setCurrentIndex(REGION)
        for code in codes:
            item = self.item(code)
            item.setCheckState(0, Qt.CheckState.Checked)
            self._show(item)
            self.tree.scrollToItem(item)

    def _ticked(self, item):
        """Places of one recipe at a time, and only one unless the recipe takes several of a country: ticking another unticks the others."""
        if not item.ticked:
            self._update()
            return
        self.tree.blockSignals(True)
        for other in self._pickable:
            if other is not item and other.ticked and not together(item.code, other.code):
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
            self.note.setText(f"{SHOWN_AT_MOST:,} of {len(hits):,} shown (largest). Refine search." if len(hits) > SHOWN_AT_MOST
                              else "" if hits else "No matches")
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
        self.size.setEnabled(not (self.template and self._own_size))        # a template with a Frame Picker: the frame says
        kind, states, sea, around, country = self.kind.currentIndex(), self.states, self.sea_mm, self.around, self.country
        provinces = self.provinces
        self.sea.setEnabled(self._coastal() and not around)
        self.places_part.setVisible(kind == REGION)
        self.mine_part.setVisible(kind == MINE)
        self.map_part.setVisible(kind in (REGION, CUSTOM, MINE))
        self._top_form.setRowVisible(self.file_part, kind == CUSTOM)
        for row in (self.edge, self.sea):
            self.form.setRowVisible(row, bool(states or country or provinces))
        word = "Country" if country else "Region" if provinces else "State"
        self.edge.setItemText(0, f"{word} line" if states else "Border")
        self.edge.setItemText(1, f"{word} + surroundings")
        if kind == MINE:
            t = self.template
            self._suggest(t.name if t else "")
            self.about.setText("The graph as saved, with its own files. Region: change in its Print Region node." if t else "")
            self.about.setToolTip(str(t.folder) if t else "")
        elif kind == CUSTOM:
            self.about.setText(self._custom_problem or
                               f"Copied into the project as the land source; its outline is the map's edge, every piece kept. "
                               f"Projection: {crs_label(parse_crs(self._custom_crs))} ({self._custom_crs}). Heights, land cover, lakes, rivers and "
                               f"glaciers: found by the data nodes. No river lines (to add, with a source).")
        elif country:
            self._suggest(countries.data()[country]["n"])
            left = max(0, countries.download_bytes() - countries.bytes_here())
            self.about.setText(countries.about(country, self.size.value(), left, around, sea))
        elif provinces:
            self._suggest(country_states.in_words(provinces))
            self.about.setText(country_states.about(provinces, self.size.value(), sea, around))
        elif (region := REGIONS.get(self.region)):
            self._suggest(region.NAME)
            self.about.setText(region.about(max(0, region.download_bytes() - region.bytes_here())))
        elif states:
            self._suggest(us_states.in_words(states) if len(states) < 4 else f"{len(states)} states")
            scale = float(f"{us_states.rough_scale(states, self.size.value()):.2g}")
            here = us_states.bytes_here(states, sea > 0, around)
            left = max(0, us_states.download_bytes(states, sea > 0, around) - here)
            unknown = " (+ glacier outlines, size unknown)" if us_states.has_unknown_sizes(states) else ""
            hand = us_states.by_hand(states, around)
            self.about.setText(f"{len(states)} selected, " + (f"~{size_text(left)} to download" if left else "nothing to download") + unknown
                               + (f" ({size_text(here)} already here)" if here and left else "")
                               + f", excluding heights, land cover{'' if us_states.alaska_alone(states) else ' and lakes'} (found by the data nodes). Scale ~1 : {scale:,.0f}. "
                               + ("Extends past the state line; sea all round." if around
                                  else f"Edge: {sea:g} mm offshore, else state line." if sea else "Edge: state line.")
                               + (f" Manual downloads (when its node asks): {', '.join(hand)}." if hand else ""))
        else:
            self._suggest("")
            self.about.setText("Select a place. Recipes: " + "; ".join(f"{r.name} ({len(r.codes)})" if r.several or r.name == COUNTRIES else r.name for r in recipes())
                               + ". Grey = no recipe. States and provinces: several of one country possible.")
        problem = ("No place selected" if kind == REGION and not self.codes
                   else "No template selected" if kind == MINE and not self.template
                   else self._custom_problem or ("No file selected" if not self.custom_path else "") if kind == CUSTOM else "")
        if not problem and self.name.text().strip():
            try:
                check_name(self.name.text().strip(), self.projects)
            except ProjectError as e:
                problem = str(e)
        self.problem.setText(problem)
        self.ok.setEnabled(not problem and bool(self.name.text().strip()))
