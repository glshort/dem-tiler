"""The main window: a list of the projects, then one project in the Graph tab; the settings of the app and the shared sources are tabs next to both."""
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMainWindow, QMessageBox, QPushButton, QStyle, QTabWidget, QToolButton, QVBoxLayout, QWidget)

from tiler.core.graph import GraphError, is_project
from tiler.core.templates import empty, name_problem, project_from, save_new
from tiler.ui import countries, custom_region, us_states
from tiler.ui.app_tab import AppTab
from tiler.ui.graph_tab import GraphProject, GraphTab
from tiler.ui.new_project import REGIONS, NewProjectDialog
from tiler.ui.open_file import KEY as QGIS_KEY, qgis_program
from tiler.ui.project import ProjectError, check_name, list_projects, not_a_graph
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
        self.graph_tab = GraphTab(self)
        self.tabs.addTab(self.graph_tab, "Graph")
        self.tabs.addTab(self.app_tab, "App settings")
        self.tabs.addTab(self.sources_tab, "Sources")
        self.folder_button = QToolButton(text="Project folder", autoRaise=True, toolButtonStyle=Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.folder_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DirOpenIcon))
        self.folder_button.clicked.connect(self.show_folder)
        self.tabs.setCornerWidget(self.folder_button)               # right of the tabs, whichever is in front; only with a project
        self.setCentralWidget(self.tabs)

        menu = self.menuBar().addMenu("&File")
        menu.addAction("&New project...", QKeySequence.StandardKey.New, self.ask_new)
        menu.addAction("&Open folder...", QKeySequence.StandardKey.Open, self.ask_open)
        menu.addSeparator()
        self.folder_action = menu.addAction("Show project &folder", self.show_folder)
        self.close_action = menu.addAction("&Close project", self.close_project)
        self.template_action = menu.addAction("Save as &template...", lambda: self.graph_tab.save_as_template())
        menu.addSeparator()
        menu.addAction("Set &QGIS path...", self.choose_qgis)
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
                             custom=dialog.custom, country=dialog.country, template=dialog.template)
        dialog.deleteLater()

    def new_project(self, name, states=(), print_mm=300.0, sea_mm=0, around=False, region=None, custom=None, country=None, template=None):
        """A node project with the whole chain from its region to its tiles, wired (core/templates.py). states: codes of US states to make it for;
        print_mm: how long the map's longer side gets; sea_mm: strip of sea along its coasts; around: the map goes on past the state line / border;
        region: a name in REGIONS (Greenland, Svalbard), for a map of it instead; custom: a GeoPackage of land polygons, for a map of that instead;
        country: ISO code of a country of the Countries recipe; template: one of one's own (templates.Template), copied with this print size.
        None of them: an empty project, for land of your own."""
        if not self.may_leave():
            return
        print_mm = float(print_mm or 300.0)
        try:
            check_name(name, self.projects_folder)
            folder = Path(self.projects_folder) / name
            if template:
                project_from(template, folder, print_mm)
            elif custom:
                custom_region.fill(folder, custom, print_mm)
            elif country:
                countries.fill(folder, country, print_mm, sea_mm, around)
            elif states:                                            # before region: the dialog names the US states' recipe there too
                us_states.fill(folder, states, print_mm, sea_mm, around)
            elif region:
                REGIONS[region].fill(folder, print_mm)
            else:
                save_new(empty(folder, print_mm))
            self._show_graph(folder)
        except (ProjectError, GraphError, OSError) as e:
            self.error("Can't create project", str(e))

    def ask_open(self):
        folder = QFileDialog.getExistingDirectory(self, "Open project folder (contains graph.toml)", str(self.projects_folder))
        if folder:
            self.open_project(folder)

    def open_project(self, folder):
        if not self.may_leave():
            return
        try:
            if not is_project(folder):
                raise ProjectError(not_a_graph(folder))
            self._show_graph(folder)
        except (ProjectError, GraphError) as e:
            self.error("Can't open project", str(e))

    def close_project(self):
        if self.may_leave():
            self._show_start()

    def show_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.project.folder)))

    def choose_qgis(self):
        path, _ = QFileDialog.getOpenFileName(self, "QGIS path", qgis_program(self.settings) or "")
        if path:
            self.settings.setValue(QGIS_KEY, path)

    # ---------------------------------------------------------------- what is on screen
    def _show_start(self):
        self.project = None
        self.graph_tab.show_project(None)
        self._list_projects()
        self._show_tabs(self.start)
        self._update()

    def _show_tabs(self, first):
        """Those of a project, or the list of projects, with this one in front. It comes first: hiding the tab in front would open its neighbour."""
        self.tabs.setTabVisible(self.tabs.indexOf(first), True)
        self.tabs.setCurrentWidget(first)
        for tab in (self.start, self.graph_tab):
            self.tabs.setTabVisible(self.tabs.indexOf(tab), tab is first)

    def _show_graph(self, folder):
        project = GraphProject(folder)
        self.graph_tab.show_project(project)                        # first: it may not be readable, and then all stays as it is
        self.project = project
        self._show_tabs(self.graph_tab)
        self._update()

    def _update(self):
        self.setWindowTitle(f"{self.project.name} - {APP_NAME}" if self.project else APP_NAME)
        self.folder_action.setEnabled(self.project is not None)
        self.folder_button.setVisible(self.project is not None)
        self.folder_button.setToolTip(str(self.project.folder) if self.project else "")
        self.close_action.setEnabled(self.project is not None)
        self.template_action.setEnabled(self.project is not None)

    @property
    def running(self):
        return self.graph_tab.running

    # ---------------------------------------------------------------- questions
    def may_leave(self):
        """True if the open project can be left: nothing is running any more (a graph is saved with every change)."""
        if self.graph_tab.running and not self.ask("Nodes running.", "Stop? Finished nodes are kept.", "Stop"):
            return False
        self.graph_tab.stop()
        return True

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

    def ask_template(self, kind, name):
        """Name and a line about a template to save (kind: project or group); None if cancelled."""
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Save {kind} as template")
        names, about = QLineEdit(name), QLineEdit(placeholderText="Optional")
        form = QFormLayout(dialog)
        form.addRow("Name", names)
        form.addRow("About", about)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(QLabel("New projects: File > New project > My template." if kind == "project" else "Add menu, under My Groups."))
        form.addRow(buttons)
        names.textChanged.connect(lambda text: buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(not name_problem(text)))
        buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(not name_problem(name))
        done = dialog.exec()
        dialog.deleteLater()
        return (names.text().strip(), about.text().strip()) if done else None

    def error(self, title, text):
        QMessageBox.critical(self, title, f"{title}.\n\n{text}")

    def closeEvent(self, event):
        if self.may_leave():
            self.settings.setValue("geometry", self.saveGeometry())
            self.sources_tab.stop()
            event.accept()
        else:
            event.ignore()
