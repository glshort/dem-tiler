"""The main window: a list of the projects, then one project with its tabs; the settings of the app are a tab next to both. New projects are node
projects (the Graph tab); those with a project.toml open in the Prep and Generate tabs, until these go."""
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
                               QPushButton, QTabWidget, QVBoxLayout, QWidget)

from tiler.ui import countries, custom_region, us_states
from tiler.ui.app_tab import AppTab
from tiler.core.graph import GraphError, is_project
from tiler.ui.generate_tab import GenerateTab
from tiler.core.templates import empty, save_new
from tiler.ui.graph_tab import GraphProject, GraphTab
from tiler.ui.new_project import REGIONS, NewProjectDialog
from tiler.ui.prep_tab import PrepTab
from tiler.ui.project import Project, ProjectError, check_name, list_projects
from tiler.ui.sources_tab import SourcesTab

APP_NAME = "DEM Tiler"


class MainWindow(QMainWindow):
    def __init__(self, projects=None, settings=None):
        """projects: folder new projects go in, None = where the App settings tab says; settings: where the app keeps its settings (tests pass their own)."""
        super().__init__()
        self._projects = projects and Path(projects)
        self.settings = settings if settings is not None else QSettings()
        self.project = None

        self.list = QListWidget()
        self.list.setToolTip("Double-click to open")
        self.list.itemActivated.connect(lambda item: self.open_project(item.data(Qt.ItemDataRole.UserRole)))
        new, other = QPushButton("New project..."), QPushButton("Open folder...")
        new.clicked.connect(self.ask_new)
        other.clicked.connect(self.ask_open)
        buttons = QHBoxLayout()
        buttons.addWidget(new)
        buttons.addWidget(other)
        buttons.addStretch(1)
        self.list_title = QLabel()
        self.start = QWidget()
        column = QVBoxLayout(self.start)
        column.addWidget(self.list_title)
        column.addWidget(self.list, 1)
        column.addLayout(buttons)

        self.app_tab = AppTab(self)
        self.app_tab.moved.connect(self._storage_changed)
        self.app_tab.logins_changed.connect(self._logins_changed)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.start, "Projects")                    # this one or those of a project are there, see _show_tabs
        self.sources_tab = SourcesTab(self)                         # for all projects: last, with or without one
        self.prep_tab = PrepTab(self)
        self.prep_tab.changed.connect(self._update)
        self.tabs.addTab(self.prep_tab, "Prep")
        self.generate_tab = GenerateTab(self)
        self.generate_tab.changed.connect(self._update)
        self.prep_tab.ran.connect(self.generate_tab.refresh)
        self.tabs.addTab(self.generate_tab, "Generate")
        self.graph_tab = GraphTab(self)
        self.tabs.addTab(self.graph_tab, "Graph")
        self.tabs.addTab(self.app_tab, "App settings")
        self.tabs.addTab(self.sources_tab, "Sources")
        self.setCentralWidget(self.tabs)

        menu = self.menuBar().addMenu("&File")
        menu.addAction("&New project...", QKeySequence.StandardKey.New, self.ask_new)
        menu.addAction("&Open folder...", QKeySequence.StandardKey.Open, self.ask_open)
        self.save_action = menu.addAction("&Save", QKeySequence.StandardKey.Save, self.save)
        menu.addSeparator()
        self.folder_action = menu.addAction("Show project &folder", self.show_folder)
        self.close_action = menu.addAction("&Close project", self.close_project)
        menu.addSeparator()
        menu.addAction("Set &QGIS path...", self.prep_tab.choose_qgis)
        menu.addSeparator()
        menu.addAction("&Quit", QKeySequence.StandardKey.Quit, self.close)

        self.resize(900, 600)
        if geometry := self.settings.value("geometry"):
            self.restoreGeometry(geometry)
        self._show_start()

    # ---------------------------------------------------------------- projects
    @property
    def projects_folder(self):
        return self._projects or self.app_tab.projects_folder

    def _storage_changed(self):
        """Another place for projects and sources. An open project stays open; it uses the new sources only if it lies outside all such places."""
        self._list_projects()
        if self.sources_tab.isVisible():
            self.sources_tab.refresh()
        self._refresh_project()

    def _refresh_project(self):
        if self.project:
            self.prep_tab.refresh()
            self.graph_tab.refresh()

    def _logins_changed(self):
        """Files that needed a login may now download by themselves, or no longer."""
        if self.sources_tab.isVisible():
            self.sources_tab.refresh()
        self._refresh_project()

    def _list_projects(self):
        self.list_title.setText(f"Projects: {self.projects_folder}")
        self.list.clear()
        for folder in list_projects(self.projects_folder):
            item = QListWidgetItem(folder.name)
            item.setData(Qt.ItemDataRole.UserRole, str(folder))
            self.list.addItem(item)

    def ask_new(self):
        dialog = NewProjectDialog(self.projects_folder, self)
        if dialog.exec():
            self.new_project(dialog.name.text().strip(), dialog.states, dialog.size.value(), dialog.sea_mm, dialog.around, region=dialog.region,
                             custom=dialog.custom, country=dialog.country)
        dialog.deleteLater()

    def new_project(self, name, states=(), print_mm=300.0, sea_mm=0, around=False, region=None, custom=None, country=None):
        """A node project with the whole chain from its region to its tiles, wired (core/templates.py). states: codes of US states to make it for;
        print_mm: how long the map's longer side gets; sea_mm: strip of sea along its coasts; around: the map goes on past the state line / border;
        region: a name in REGIONS (Greenland, Svalbard), for a map of it instead; custom: a GeoPackage of land polygons, for a map of that instead;
        country: ISO code of a country of the Countries recipe. None of them: an empty project, for land of your own."""
        if not self.may_leave():
            return
        print_mm = float(print_mm or 300.0)
        try:
            check_name(name, self.projects_folder)
            folder = Path(self.projects_folder) / name
            if custom:
                custom_region.fill(folder, custom, print_mm)
            elif country:
                countries.fill(folder, country, print_mm, sea_mm, around)
            elif region:
                REGIONS[region].fill(folder, print_mm)
            elif states:
                us_states.fill(folder, states, print_mm, sea_mm, around)
            else:
                save_new(empty(folder, print_mm))
            self._show_graph(folder)
        except (ProjectError, GraphError, OSError) as e:
            self.error("Can't create project", str(e))

    def ask_open(self):
        folder = QFileDialog.getExistingDirectory(self, "Open project folder (contains graph.toml or project.toml)", str(self.projects_folder))
        if folder:
            self.open_project(folder)

    def open_project(self, folder):
        if not self.may_leave():
            return
        try:
            self._show_graph(folder) if is_project(folder) else self._show_project(Project(folder))
        except (ProjectError, GraphError) as e:
            self.error("Can't open project", str(e))

    def close_project(self):
        if self.may_leave():
            self._show_start()

    def save(self):
        """True if everything is saved."""
        if not self.project or self.graph_tab.graph:                # a graph is saved with every change
            return True
        changed = self.project.changed_on_disk()
        if changed and not self.ask(f"{' and '.join(changed)} changed on disk.",
                                    "Overwrite with this window's version?", "Overwrite"):
            return False
        try:
            self.project.save()
        except ProjectError as e:
            self.error("Can't save project", str(e))
            return False
        self._update()
        self.prep_tab.refresh()
        self.generate_tab.refresh()
        self.statusBar().showMessage("Saved", 3000)
        return True

    def show_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.project.folder)))

    # ---------------------------------------------------------------- what is on screen
    def _show_start(self):
        self.project = None
        self.prep_tab.show_project(None)
        self.generate_tab.show_project(None)
        self.graph_tab.show_project(None)
        self._list_projects()
        self._show_tabs(self.start)
        self._update()

    def _show_tabs(self, first):
        """Those of a project, or the list of projects, with this one in front. It comes first: hiding the tab in front would open its neighbour."""
        self.tabs.setTabVisible(self.tabs.indexOf(first), True)
        self.tabs.setCurrentWidget(first)
        kinds = ((self.start,), (self.prep_tab, self.generate_tab), (self.graph_tab,))
        for tabs in kinds:
            for tab in tabs:
                self.tabs.setTabVisible(self.tabs.indexOf(tab), first in tabs)

    def _show_project(self, project):
        """In the Prep tab, at Print and printer: what a new project needs first."""
        self.project = project
        self.graph_tab.show_project(None)
        self.prep_tab.show_project(project)
        self.generate_tab.show_project(project)
        self._show_tabs(self.prep_tab)
        self._update()

    def _show_graph(self, folder):
        project = GraphProject(folder)
        self.graph_tab.show_project(project)                        # first: it may not be readable, and then all stays as it is
        self.prep_tab.show_project(None)
        self.generate_tab.show_project(None)
        self.project = project
        self._show_tabs(self.graph_tab)
        self._update()

    def show_print_settings(self):
        self.tabs.setCurrentWidget(self.prep_tab)
        self.prep_tab.list.setCurrentItem(self.prep_tab.items["print"])

    def _update(self):
        self.setWindowTitle(f"{self.project.name}[*] - {APP_NAME}" if self.project else APP_NAME)
        self.setWindowModified(bool(self.project and self.project.modified))
        self.save_action.setEnabled(self.isWindowModified())
        self.folder_action.setEnabled(self.project is not None)
        self.close_action.setEnabled(self.project is not None)
        self.prep_tab.show_saved()
        self.generate_tab.show_saved()

    # ---------------------------------------------------------------- one after the other
    @property
    def running(self):
        return self.prep_tab.running or self.generate_tab.running or self.graph_tab.running

    # The tiler reads the layers the prep stages make, all the time it runs, and on Windows a file that is being read can't be replaced.
    def may_prep(self):
        if self.generate_tab.running:
            self.error("Prep blocked", "Build running (Generate tab). Wait or stop it.")
            return False
        self.generate_tab.stop_check()
        self.generate_tab.tile_view.stop()
        return True

    def may_build(self):
        if self.prep_tab.running:
            self.error("Build blocked", "Prep stages running.")
            return False
        return True

    # ---------------------------------------------------------------- questions
    def may_leave(self):
        """True if the open project can be left: nothing to save, saved now, or the changes may go; and nothing is running any more."""
        if self.project and self.project.modified:
            choice = self.ask_unsaved()
            if choice != "discard" and not (choice == "save" and self.save()):
                return False
        if self.prep_tab.running:
            if not self.ask("Prep stages running.", "Stop? Finished stages are kept.", "Stop"):
                return False
        if self.generate_tab.running:
            if not self.ask("Build running.", "Stop? Finished tiles are kept; tiles in progress restart.", "Stop"):
                return False
        if self.graph_tab.running:
            if not self.ask("Nodes running.", "Stop? Finished nodes are kept.", "Stop"):
                return False
        self.prep_tab.stop()
        self.generate_tab.stop()
        self.graph_tab.stop()
        return True

    def ask_unsaved(self):
        b = QMessageBox.StandardButton
        answer = QMessageBox.question(self, APP_NAME, f"Save the changes to {self.project.name}?", b.Save | b.Discard | b.Cancel, b.Save)
        return {b.Save: "save", b.Discard: "discard"}.get(answer, "cancel")

    def ask(self, text, question, yes):
        box = QMessageBox(QMessageBox.Icon.Warning, APP_NAME, text, QMessageBox.StandardButton.Cancel, self)
        box.setInformativeText(question)
        button = box.addButton(yes, QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        return box.clickedButton() is button

    def choose(self, text, question, options):
        """The number of the option picked, None if cancelled."""
        box = QMessageBox(QMessageBox.Icon.Question, APP_NAME, text, QMessageBox.StandardButton.Cancel, self)
        box.setInformativeText(question)
        buttons = [box.addButton(o, QMessageBox.ButtonRole.AcceptRole) for o in options]
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        return next((i for i, b in enumerate(buttons) if b is box.clickedButton()), None)

    def error(self, title, text):
        QMessageBox.critical(self, title, f"{title}.\n\n{text}")

    def closeEvent(self, event):
        if self.may_leave():
            self.settings.setValue("geometry", self.saveGeometry())
            self.sources_tab.stop()
            event.accept()
        else:
            event.ignore()
